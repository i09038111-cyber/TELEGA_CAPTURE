#!/usr/bin/env python3
"""Rebuild bet records from review_saved_posts.py's saved_posts.json export."""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from telega_capture.parser import ameneli_bets_legs, parse_message, prognozysegodnya_legs
from telega_capture.masterdraw import apply_coupon as apply_masterdraw_coupon
from telega_capture import goodzon, dodep_reviewed, dodep_layout
from telega_capture.dodep_digit_model import PROTOTYPES as DODEP_DIGIT_PROTOTYPES
from telega_capture.tt_elite_selected import METHOD as TT_ELITE_ODDS_METHOD
from telega_capture.channel_rules import get_channel_rule, normalize_source, source_message_link


MARKERS = {"WIN": "✅", "REFUND": "♻️", "LOSS": "❌", "VOID": "🔄"}


def _tokarev_caption_status(captions: list[str], status_markers: dict[str, str]) -> tuple[str, str] | None:
    """Return one explicit TOKAREV caption marker/status; conflicts stay unresolved."""
    found = {
        marker: status for marker, status in status_markers.items()
        if any(marker in str(caption or "") for caption in captions)
    }
    return next(iter(found.items())) if len(found) == 1 else None


def _count_missing_or_ambiguous_fields(records: list[dict]) -> int:
    """Count unresolved fields for every profile, not only profiles with custom counters."""
    total = 0
    for record in records:
        explicit = record.get("missing_or_ambiguous_field_count")
        explicit_count = max(0, int(explicit or 0))
        review_count = len(set(record.get("review_needed_fields") or []))
        total += max(explicit_count, review_count)
    return total

def _apply_lucky_bets_coupon_schema(parent: dict) -> None:
    """Represent one Lucky Bets publication as one express parent with linked virtual legs."""
    legs = parent.get("legs") or []
    if not legs:
        return
    parent["source_record_type"] = parent.get("record_type")
    parent["record_type"] = "EXPRESS_PARENT"
    parent["ticket_structure"] = "express"
    parent["coupon_number"] = (
        parent.get("coupon_number") or parent.get("ticket_number") or parent.get("ticket_id")
    )
    parent["source_post_id"] = parent.get("source_message_id")
    parent["published_at"] = parent.get("source_post_date")
    parent["publication_date"] = parent.get("source_post_date")
    parent["leg_count"] = len(legs)
    coupon_key = str(parent.get("coupon_number") or "unlabeled")
    parent["record_key"] = f"lucky_bets_parovoziki:{parent.get('source_message_id')}:coupon:{coupon_key}"

    odds_values = []
    for leg in legs:
        leg.setdefault("current_odds", leg.get("odds"))
        if "previous_odds" not in leg:
            leg["previous_odds"] = leg.get("prior_odds") or leg.get("odds_previous")
        try:
            odds = Decimal(str(leg.get("current_odds") or leg.get("odds")).replace(",", "."))
        except (InvalidOperation, TypeError, ValueError):
            odds = None
        if odds is None or odds <= 0:
            odds_values = []
            break
        odds_values.append(odds)
    if odds_values:
        product = Decimal("1")
        for odds in odds_values:
            product *= odds
        parent["leg_odds_product"] = format(product, "f")
        total_raw = parent.get("total_odds")
        try:
            visible_total = Decimal(str(total_raw).replace(",", ".")) if total_raw not in (None, "") else None
        except (InvalidOperation, TypeError, ValueError):
            visible_total = None
        if visible_total is not None:
            quantum = Decimal("1").scaleb(visible_total.as_tuple().exponent)
            displayed_product = product.quantize(quantum)
            parent["coefficient_discrepancy"] = displayed_product != visible_total
            parent["coefficient_discrepancy_details"] = {
                "visible_coupon_total": str(total_raw),
                "leg_odds_product": format(product, "f"),
                "product_at_coupon_precision": format(displayed_product, "f"),
                "precision": abs(visible_total.as_tuple().exponent),
            }
        else:
            parent["coefficient_discrepancy"] = None
            parent["coefficient_discrepancy_details"] = None
    else:
        parent["leg_odds_product"] = None
        parent["coefficient_discrepancy"] = None
        parent["coefficient_discrepancy_details"] = None

    child_records = []
    all_missing = set()
    for index, leg in enumerate(legs, 1):
        market = leg.get("market") or leg.get("market_interpretation")
        selection_side = (
            leg.get("selection_side") or leg.get("selected_team")
            or leg.get("chosen_side") or leg.get("side")
        )
        line_value = leg.get("line") or leg.get("handicap_line") or leg.get("total_line")
        event_date = leg.get("event_date") or leg.get("match_date")
        tournament = leg.get("tournament") or leg.get("competition")
        current_odds = leg.get("current_odds") or leg.get("odds")
        previous_odds = (
            leg.get("previous_odds") or leg.get("prior_odds") or leg.get("odds_previous")
        )
        needs_side = bool(re.search(
            r"(?i)(?:\bфора\b|\bф\s*[+-]?\s*\d|handicap|"
            r"индивидуальн\w*\s+тотал|\bит[бм]\s*\d*)",
            " ".join(str(value or "") for value in (
                market, leg.get("selection"), leg.get("selection_display")
            ))
        ))
        missing = [
            field for field, value in (
                ("event", leg.get("event")),
                ("event_date", event_date),
                ("sport", leg.get("sport")),
                ("tournament", tournament),
                ("market", market),
                ("market_period", leg.get("market_period")),
                ("selection", leg.get("selection") or leg.get("selection_display")),
                ("odds", current_odds),
            ) if value in (None, "")
        ]
        if needs_side and not selection_side:
            missing.append("selection_side")
        if needs_side and line_value in (None, ""):
            missing.append("line")
        missing = sorted(set(missing))
        all_missing.update(missing)
        child_records.append({
            "record_type": "EXPRESS_LEG",
            "ticket_structure": "virtual_single",
            "calculation_mode": "virtual_single",
            "origin": "express_leg",
            "source_message_id": parent.get("source_message_id"),
            "source_post_id": parent.get("source_message_id"),
            "source_message_url": parent.get("source_message_url"),
            "source_post_date": parent.get("source_post_date"),
            "published_at": parent.get("source_post_date"),
            "publication_date": parent.get("source_post_date"),
            "parent_record_type": "EXPRESS_PARENT",
            "parent_record_key": parent["record_key"],
            "parent_source_message_id": parent.get("source_message_id"),
            "parent_ticket_id": parent.get("ticket_id"),
            "coupon_number": parent.get("coupon_number"),
            "expected_leg_count": len(legs),
            "leg_index": index,
            "leg_number": index,
            "record_key": f"{parent['record_key']}:leg:{index}",
            "event": leg.get("event"),
            "event_date": event_date,
            "sport": leg.get("sport"),
            "tournament": tournament,
            "competition": leg.get("competition"),
            "market": market,
            "market_period": leg.get("market_period"),
            "market_period_evidence": leg.get("market_period_evidence"),
            "match_date": leg.get("match_date"),
            "selection": leg.get("selection"),
            "selection_display": leg.get("selection_display"),
            "selection_side": selection_side,
            "selected_team": selection_side,
            "line": line_value,
            "handicap_line": leg.get("handicap_line"),
            "total_line": leg.get("total_line"),
            "odds": current_odds,
            "current_odds": current_odds,
            "previous_odds": previous_odds,
            "alternate_odds": leg.get("alternate_odds"),
            "reported_status": leg.get("reported_status"),
            "reported_status_marker": leg.get("reported_status_marker"),
            "author_status": leg.get("author_status"),
            "verified_outcome": leg.get("verified_outcome"),
            "verified_score": leg.get("verified_score"),
            "evidence": leg.get("evidence") or {},
            "review_needed_fields": missing,
            "review_needed": bool(missing),
            "review_flag": "NEEDS_REVIEW" if missing else None,
        })

    parent["express_leg_records"] = child_records
    parent["missing_or_ambiguous_fields"] = sorted(all_missing)
    parent["review_needed_fields"] = sorted(set(parent.get("review_needed_fields") or []) | all_missing)
    if parent.get("coupon_number") in (None, ""):
        all_missing.add("coupon_number")
        parent["review_needed_fields"] = sorted(set(parent["review_needed_fields"]) | {"coupon_number"})
    parent["missing_or_ambiguous_fields"] = sorted(all_missing)
    parent["missing_or_ambiguous_field_count"] = (
        sum(len(child["review_needed_fields"]) for child in child_records)
        + int(parent.get("coupon_number") in (None, ""))
    )
    parent["review_needed"] = bool(parent["review_needed_fields"])
    parent["review_flag"] = "NEEDS_REVIEW" if parent["review_needed"] else None


_MONTH_NUMBERS = {
    "января": "01", "февраля": "02", "марта": "03", "апреля": "04",
    "мая": "05", "июня": "06", "июля": "07", "августа": "08",
    "сентября": "09", "октября": "10", "ноября": "11", "декабря": "12",
}

_BET_LINE_PREFIX = (
    r"(?:(?<!\w)(?:[тt][бм]|[иi][тt][бм]\s*[12]?|ф(?:ора)?\s*[12]?|"
    r"больше|меньше|over|under)|[<>])"
)


def _extract_explicit_match_date(texts: list[str], blocks: list[dict]) -> str | None:
    """Return a match date stated in post text or OCR."""
    candidates: list[tuple[str, int]] = []
    sources = [str(text) for text in texts]
    sources.extend(str(block.get("text") or "") for block in blocks)
    numeric = re.compile(
        r"(?<![\w./@+−-])(\d{1,2})[./](\d{1,2})(?:[./](20\d{2}))?"
        r"(?![\w/]|[.,]\d)"
    )
    month_names = "|".join(_MONTH_NUMBERS)
    russian = re.compile(rf"(?i)(?<!\w)(\d{{1,2}})\s+({month_names})(?:\s+(20\d{{2}}))?\b")
    publish_context = re.compile(r"(?i)\b(?:публикаци[яи]|опубликован[оа]?|выложен[оа]?|posted)\b")
    match_context = re.compile(
        r"(?i)\b(?:дата(?:\s+(?:матча|игры|встречи|события))?|"
        r"(?:матч|игра|встреча)\s+(?:состоится|назначен[ао]?(?:\s+на)?|пройд[её]т)|"
        r"начало\s+(?:матча|игры|встречи))\s*[:：–—-]?\s*$"
    )
    publish_suffix = re.compile(r"(?i)^[ \t]*[,–—(-]?[ \t]*дата\s+публикации\b")
    match_time = re.compile(r"(?i)^[ \t]*(?:[,|–—-][ \t]*|в[ \t]+)?(?:[01]?\d|2[0-3]):[0-5]\d\b")
    bet_context = re.compile(
        rf"(?i)(?:{_BET_LINE_PREFIX}|\b(?:кф|кэф|коэф(?:ф(?:ициент)?)?|odds)|@)"
        r"\s*[:：=]?[ \t]*\(?[ \t]*[+−-]?[ \t]*$"
    )
    for source in sources:
        for pattern, russian_month in ((numeric, False), (russian, True)):
            for found in pattern.finditer(source):
                before, after = found.groups()[:2]
                year = found.group(3)
                prefix = source[max(0, found.start() - 65):found.start()]
                suffix = source[found.end():]
                has_match_label = bool(match_context.search(prefix))
                if not has_match_label and (
                    publish_context.search(prefix.rstrip().rsplit("\n", 1)[-1])
                    or publish_suffix.match(suffix)
                ):
                    continue
                if not russian_month:
                    if bet_context.search(prefix):
                        continue
                    # A short numeric date shares its format with odds and market lines.
                    if not year and not has_match_label and not match_time.match(suffix):
                        continue
                if russian_month:
                    day, month = int(before), _MONTH_NUMBERS[after.casefold()]
                else:
                    day, month = int(before), int(after)
                    if month > 12 and day <= 12:
                        day, month = month, day
                    month = f"{month:02d}"
                if not (1 <= day <= 31 and 1 <= int(month) <= 12):
                    continue
                value = f"{day:02d}.{month}" + (f".{year}" if year else "")
                candidates.append((value, 2 if has_match_label else 1))
    if not candidates:
        return None
    strong = {value for value, weight in candidates if weight == 2}
    values = strong if strong else {value for value, _ in candidates}
    return next(iter(values)) if len(values) == 1 else None


def _restore_kflg_market_line(leg: dict) -> None:
    """Restore a KFLG threshold that the generic parser interpreted as trailing odds."""
    evidence = leg.get("evidence") or {}
    market_text = (evidence.get("market") or {}).get("text")
    odds = evidence.get("odds") or {}
    if not market_text or odds.get("text") != market_text:
        return
    threshold = re.search(
        rf"(?i){_BET_LINE_PREFIX}\s*(?P<line>[+−-]?\d+[.,]\d+)\s*$",
        market_text,
    )
    if threshold and threshold["line"].lstrip("+−-") == odds.get("raw"):
        selection = f"{(leg.get('selection') or '').rstrip(' +−-')} {threshold['line']}".strip()
        leg["selection"] = leg["market"] = selection
        leg["odds"] = None
        evidence.pop("odds", None)


def _explicit_market_period(leg: dict) -> str | None:
    """Read a period only from the leg's own visible market/selection evidence."""
    evidence = leg.get("evidence") or {}
    selection_evidence = evidence.get("selection") or {}
    market_evidence = evidence.get("market") or {}
    if not isinstance(selection_evidence, dict):
        selection_evidence = {}
    if not isinstance(market_evidence, dict):
        market_evidence = {}
    parts = [
        str(leg.get("market") or ""),
        str(leg.get("selection") or ""),
        str(selection_evidence.get("text") or ""),
        str(selection_evidence.get("raw") or ""),
        str(market_evidence.get("text") or ""),
        str(market_evidence.get("raw") or ""),
    ]
    text = " ".join(parts)
    patterns = (
        (r"(?i)\b(?:1-й|перв(?:ый|ого))\s+тайм\b", "1-й тайм"),
        (r"(?i)\b(?:2-й|втор(?:ой|ого))\s+тайм\b", "2-й тайм"),
        (r"(?i)\b(?:1-й|перв(?:ый|ого))\s+период\b", "1-й период"),
        (r"(?i)\b(?:2-й|втор(?:ой|ого))\s+период\b", "2-й период"),
        (r"(?i)\b(?:3-й|треть(?:ий|его))\s+период\b", "3-й период"),
        (r"(?i)\b(?:[1-4]-я|[1-4]|перв(?:ая|ой)|втор(?:ая|ой)|третья|четвертая)\s+четверть\b", "четверть"),
        (r"(?i)\bосновное\s+время\b", "основное время"),
        (r"(?i)\bдополнительное\s+время\b", "дополнительное время"),
    )
    for pattern, label in patterns:
        if re.search(pattern, text):
            return label
    return None

def _draw_master_singles(results: list[dict], grouped: dict[int, dict]) -> list[dict]:
    """Read each numbered selection independently from the channel's post text."""
    event_line = re.compile(r"^\W*(.+?)\s+vs\.?\s+(.+?)\W*$", re.I)
    bet_block = re.compile(
        r"(?im)^[ \t]*пари[ \t]*№[ \t]*(\d+)[ \t]*\n"
        r"[ \t]*тайм/матч[ \t]*:[ \t]*([12XХ])\s*/\s*([12XХ])([^\n]*)\n"
        r"[ \t]*кф[ \t]*\|[ \t]*(\d+[.,]\d+)\b"
    )
    output = []
    for record in results:
        message_id = record.get("source_message_id")
        body = "\n".join((grouped.get(message_id) or {}).get("texts") or [])
        events = [(line.start(), match.groups())
                  for line in re.finditer(r"(?m)^.+$", body)
                  if (match := event_line.fullmatch(line[0]))]
        for index, match in enumerate(bet_block.finditer(body), 1):
            teams = next((teams for offset, teams in reversed(events) if offset < match.start()), None)
            if not teams:
                continue
            number, first, second, tail, odds = match.groups()
            markers = set(re.findall(r"[❌✅]", tail))
            status = {"✅": "WIN", "❌": "LOSS"}.get(next(iter(markers))) if len(markers) == 1 else None
            selection = f"{first}/{second}".upper().replace("X", "Х")
            output.append({
                **{key: record.get(key) for key in (
                    "source_chat_id", "source_message_id", "source_post_date", "source_label",
                )},
                "source_message_url": f"https://t.me/dmfdp/{message_id}",
                "channel_rule_profile": "draw_master_dmfdp",
                "record_type": "tip_card", "ticket_structure": "single",
                "leg_number": index, "source_bet_number": int(number),
                "reported_status": status,
                "legs": [{
                    "event": " — ".join(team.strip() for team in teams),
                    "market": "Тайм/матч", "selection": selection,
                    "odds": odds.replace(",", "."), "reported_status": status,
                }],
                "review_needed_fields": [] if status else ["reported_status"],
            })
    return output


def _antigol_nastolka_tt_singles(results: list[dict], grouped: dict[int, dict]) -> list[dict]:
    """Read each timestamped TT Elite result as a separate single."""
    header = re.compile(r"(?mi)^[^\S\n]*📊\s*TT Elite\s*·\s*итог дня\s+(\d{2}\.\d{2})(?:\.(\d{4}))?[^\S\n]*$")
    row = re.compile(
        r"(?m)^[^\S\n]*([✅❌♻➖])\ufe0f?[^\S\n]+(\d{2}:\d{2})[^\S\n]+"
        r"([^\n]+?)\s*·\s*(Т[БМ]\s+\d+(?:[.,]\d+)?)\s*@\s*(\d+[.,]\d+)[^\S\n]*$"
    )
    statuses = {"✅": "WIN", "❌": "LOSS", "♻": "REFUND", "➖": "REFUND"}
    output = []
    for record in results:
        message_id = record.get("source_message_id")
        body = "\n".join((grouped.get(message_id) or {}).get("texts") or [])
        report = header.search(body)
        matches = list(row.finditer(body))
        if not report or not matches:
            output.append(record)
            continue
        post_date = str(record.get("source_post_date") or "")
        year = report[2] or post_date[:4]
        day, month = report[1].split(".")
        report_date = f"{year}-{month}-{day}" if year.isdecimal() else report[1]
        summary = re.search(r"(?mi)^ИТОГО:\s*(\d+)\b", body)
        # The author may exclude explicit ➖ returns from the daily count.
        # Keep every row and retain warnings for other count discrepancies.
        counted_without_minus = sum(match[1] != "➖" for match in matches)
        warnings = ["TT Elite report row count differs from summary"] if summary and int(summary[1]) not in {len(matches), counted_without_minus} else []
        for number, match in enumerate(matches, 1):
            marker, time, event, selection, odds = match.groups()
            status = statuses[marker]
            leg = {
                "event": event.strip(), "market": "Тотал очков матча",
                "selection": selection, "odds": odds.replace(",", "."),
                "event_time_raw": time, "reported_status": status,
                "reported_status_marker": marker, "warnings": warnings,
            }
            output.append({
                **{key: record.get(key) for key in (
                    "source_message_id", "source_post_date", "source_label",
                )},
                "source_chat_id": -1004366525923,
                "source_message_url": f"https://t.me/c/4366525923/{message_id}",
                "channel_rule_profile": "antigol_nastolka_tt",
                "record_type": "tip_card", "ticket_structure": "single",
                "report_date": report_date, "report_row_number": number,
                "reported_status": status, "legs": [leg],
            })
    return output


def _haos_controll_singles(grouped: dict[int, dict], channel_rule: dict) -> list[dict]:
    """Keep screenshot prices and the author’s row-specific outcome markers."""
    examples = Path(__file__).resolve().parents[1] / channel_rule["training_examples"]
    reviewed = {int(row["source_message_id"]): row for row in read_jsonl(examples)}
    event_line = re.compile(r"(?m)^(?:\d+[.)]\s*)?([^\n]+?\s+[-–—]\s+[^\n]+)[ \t]*$")
    odds_line = re.compile(r"(?i)(?<!\d)([2-9][.,]\d{2,3})(?!\d)")
    statuses = {"✅": "WIN", "❌": "LOSS", "✖": "LOSS", "♻": "REFUND"}
    output = []
    for message_id, post in sorted(grouped.items()):
        caption = "\n".join(post["texts"])
        events = list(event_line.finditer(caption))
        prices = []
        for media_sha, block in post["blocks"].items():
            for line in block["text"].splitlines():
                if "ничья" not in line.casefold():
                    continue
                price = odds_line.search(line)
                prices.append((price[1].replace(",", ".") if price else None, media_sha))
        example = reviewed.get(message_id)
        if example and example["media_sha256"] in post["blocks"] and len(example["odds"]) == len(events):
            prices = [(price, example["media_sha256"]) for price in example["odds"]]
        if len(prices) != len(events):
            prices = [(None, None)] * len(events)
        for index, (event, (price, media_sha)) in enumerate(zip(events, prices)):
            end = events[index + 1].start() if index + 1 < len(events) else len(caption)
            markers = set(re.findall(r"[✅❌✖♻]", caption[event.end():end]))
            status = statuses[next(iter(markers))] if len(markers) == 1 else None
            name = re.sub(r"\s+[-–—]\s+", " — ", event[1].strip())
            output.append({
                "source_chat_id": channel_rule["peer_id"], "source_message_id": message_id,
                "source_message_url": channel_rule["source_link_template"].format(message_id=message_id),
                "source_post_date": next(iter(post["source_dates"]), None),
                "source_bet_number": index + 1, "channel_rule_profile": "haos_controll",
                "record_type": "tip_card", "ticket_structure": "single", "reported_status": status,
                "legs": [{
                    "event": name, "market": "Исход матча", "selection": "Ничья",
                    "odds": price, "reported_status": status,
                    "evidence": {"odds": {"source": "screenshot", "media_sha": media_sha}} if price else {},
                }],
            })
    return output


def _expand_explicit_express_singles(
    results: list[dict], grouped: dict[int, dict], channel_rule: dict
) -> list[dict]:
    """Keep a parlay and the singles explicitly recommended in its caption."""
    singles_instruction = re.compile(
        r"(?im)^\s*(?:[«\"])?(?:[оа]р?динарами\b|по\s+фл[эе]ту\s+каждое\s+событие\b)"
        r"|\b(?:играем|играть|бер[её]м|брать|ставим|ставить|можете\s+забрать)"
        r"\s+(?:также\s+|и\s+)?[оа]р?динарами\b"
    )
    aggregate_markers = re.compile(r"^\s*((?:[✅❌]\ufe0f?\s*)+)(?:$|\+)")
    configured_phrases = [
        str(phrase).casefold()
        for phrase in (channel_rule.get("express_single_override") or {}).get("trigger_phrases", [])
        if phrase
    ]

    def leg_key(leg: dict) -> tuple[str, ...]:
        return tuple(norm(leg.get(field)) for field in ("event", "selection", "odds"))

    existing_singles: dict[int, set[tuple[str, ...]]] = defaultdict(set)
    for item in results:
        if item.get("ticket_structure") == "single" and len(item.get("legs") or []) == 1:
            existing_singles[item.get("source_message_id")].add(leg_key(item["legs"][0]))

    expanded = []
    for parent in results:
        expanded.append(parent)
        legs = parent.get("legs") or []
        if (parent.get("ticket_structure") != "express" or len(legs) < 2
                or parent.get("exclude_from_bet_output")):
            continue
        if any(not leg.get("event") or not leg.get("selection") for leg in legs):
            continue
        message_id = parent.get("source_message_id")
        caption = "\n".join((grouped.get(message_id) or {}).get("texts") or [])
        if re.search(r"(?i)\bне\s+(?:\w+\s+){0,2}[оа]р?динарами\b", caption):
            continue
        if not (singles_instruction.search(caption)
                or any(phrase in caption.casefold() for phrase in configured_phrases)):
            continue

        # A count-matched standalone sequence can settle the parent as LOSS
        # without identifying any individual losing leg.
        summaries = []
        for line in caption.splitlines():
            match = aggregate_markers.match(line)
            if match:
                markers = re.findall(r"[✅❌]", match[1])
                if len(markers) == len(legs):
                    summaries.append(markers)
        if len(summaries) == 1 and not channel_rule.get("masterdraw_coupon_layout"):
            markers = summaries[0]
            parent["author_leg_status_counts"] = {
                "WIN": markers.count("✅"), "LOSS": markers.count("❌")
            }
            if "❌" in markers and parent.get("reported_status") in (None, "", "unknown"):
                parent["reported_status"] = "LOSS"
                parent["reported_status_marker"] = "❌"
                parent.setdefault("evidence", {})["reported_status"] = {
                    "source": "author_aggregate_leg_markers",
                    "source_message_id": message_id,
                    "text": "".join(markers),
                }

        # Profiles with their own child export keep that representation.
        if (parent.get("express_leg_singles") or channel_rule.get("express_legs_as_singles")
                or channel_rule.get("express_leg_records_field")):
            continue
        for index, leg in enumerate(legs, 1):
            key = leg_key(leg)
            if key in existing_singles[message_id]:
                continue
            child_leg = {field: leg.get(field) for field in (
                "event", "market", "selection", "odds", "participant", "competition",
                "live", "match_date", "market_period"
            )}
            child_leg["leg_number"] = index
            child_leg["reported_status"] = None
            expanded.append({
                **{field: parent.get(field) for field in (
                    "source_chat_id", "source_message_id", "source_revision_id",
                    "source_message_url", "source_post_date", "source_label", "channel_rule_profile"
                )},
                "record_type": "tip_card",
                "ticket_structure": "single",
                "origin": "express_leg_single",
                "parent_source_message_id": message_id,
                "leg_number": index,
                "legs": [child_leg],
                "reported_status": None,
                "review_needed_fields": ["reported_status"],
            })
            existing_singles[message_id].add(key)
    return expanded


def _apply_solovyev_reviewed_examples(
    results: list[dict], examples_path: str | None, archived_ids: set[int] | None = None,
) -> tuple[list[dict], int]:
    """Apply exact, fully reviewed Solovyev records by Telegram message ID."""
    if not examples_path:
        return results, 0
    path = Path(__file__).resolve().parents[1] / examples_path
    if not path.is_file():
        return results, 0
    examples: dict[int, list[dict]] = defaultdict(list)
    for row in read_jsonl(path):
        if row.get("source_message_id") is None:
            continue
        examples[int(row["source_message_id"])].append(row)
    source_ids = {int(row["source_message_id"]) for row in results
                  if row.get("source_message_id") is not None}
    applicable = (source_ids | (archived_ids or set())) & set(examples)
    if not applicable:
        return results, 0
    rebuilt: list[dict] = []
    emitted: set[int] = set()
    for row in results:
        message_id = int(row.get("source_message_id") or -1)
        if message_id not in applicable:
            rebuilt.append(row)
        elif message_id not in emitted:
            rebuilt.extend(json.loads(json.dumps(example, ensure_ascii=False))
                           for example in examples[message_id])
            emitted.add(message_id)
    for message_id in sorted(applicable - emitted):
        rebuilt.extend(examples[message_id])
    return rebuilt, sum(len(examples[message_id]) for message_id in applicable)


def _prefer_highest_duplicate_express_odds(results: list[dict]) -> list[dict]:
    """Keep the higher-priced complete quote for the same picks in one post."""
    selected: dict[tuple, tuple[int, Decimal]] = {}
    output = []
    for record in results:
        legs = record.get("legs") or []
        post_id = record.get("source_message_id")
        picks = [
            tuple(" ".join(str(leg.get(field) or "").casefold().split())
                  for field in ("event", "market", "selection", "market_period"))
            for leg in legs
        ]
        odds = _decimal(record.get("total_odds"))
        if (record.get("ticket_structure") != "express" or post_id is None
                or len(picks) < 2 or not odds
                or any(not all(pick[:3]) for pick in picks)):
            output.append(record)
            continue
        key = (post_id, tuple(sorted(picks)))
        price = Decimal(odds)
        if key not in selected:
            selected[key] = (len(output), price)
            output.append(record)
        else:
            index, previous_price = selected[key]
            if price > previous_price:
                selected[key] = (index, price)
                output[index] = record
    return output


def _apply_faktor_caption_pick(result: dict, texts: list[str]) -> bool:
    """Keep only the explicit final pick in Faktor long-form articles."""
    pattern = re.compile(r"(?im)^\s*Ставлю\s*[:：]\s*(.+?)\s+за\s+(\d+[.,]\d{1,3})\s*[.!]?", re.UNICODE)
    for text in texts:
        matches = list(pattern.finditer(text))
        if not matches:
            continue
        raw = matches[-1].group(1).strip().rstrip(".")
        odds = matches[-1].group(2).replace(",", ".")
        if "," in raw:
            event, selection = raw.rsplit(",", 1)
            event, selection = event.strip(), selection.strip()
        else:
            event, selection = None, raw
        leg = {
            "event": event,
            "selection": selection,
            "odds": odds,
            "reported_status": "unknown",
            "evidence": {
                "selection": {"source": "faktor_explicit_stavlyu_line", "text": raw},
                "odds": {"source": "faktor_explicit_stavlyu_line", "text": odds},
            },
            "warnings": [],
        }
        total = re.search(r"(?i)\b(ТМ|ТБ)\s*\(\s*(\d+(?:[.,]\d+)?)\s*\)", selection)
        if total:
            line = Decimal(total.group(2).replace(",", "."))
            if line == line.to_integral_value():
                leg["market"] = "Азиатский тотал матча"
                leg["market_details"] = (
                    f"Возврат при ровно {line:g} голах; выигрыш ниже"
                    if total.group(1).upper() == "ТМ"
                    else f"Возврат при ровно {line:g} голах; выигрыш выше"
                )
            else:
                leg["market"] = "Тотал матча"
                leg["market_details"] = f"{total.group(1).upper()} {line:g}; полуторная линия без возврата"
        result["legs"] = [leg]
        result["record_type"] = "tip_card"
        result["ticket_structure"] = "single"
        result["reported_status"] = "unknown"
        return True
    return False


def _apply_quickintent_caption(result: dict, texts: list[str]) -> bool:
    """Use the explicit QuickIntent pick line; bookmaker acceptance is not settlement."""
    pick_re = re.compile(r"(?im)^\s*(?:☑️?\s*)?Ставка\s*[:：]\s*(.+?)\s+[-–—]\s+(\d+[.,]\d{1,3})")
    for text in texts:
        matches = list(pick_re.finditer(text))
        if not matches:
            continue
        match = matches[-1]
        selection = match.group(1).strip().rstrip(".")
        odds = match.group(2).replace(",", ".")
        event = None
        pair = re.search(r"[«“\"]([^»”\"]+)[»”\"]\s*[-–—]\s*[«“\"]([^»”\"]+)[»”\"]", text)
        if not pair:
            pair = re.search(r"[«“\"]([^»”\"]+)[»”\"]\s+и\s+[«“\"]([^»”\"]+)[»”\"]", text)
        if pair:
            event = f"{pair.group(1).strip()} — {pair.group(2).strip()}"
        result["legs"] = [{
            "event": event,
            "selection": selection,
            "market": selection,
            "market_details": selection,
            "odds": odds,
            "reported_status": "unknown",
            "evidence": {
                "selection": {"source": "quickintent_explicit_pick_line", "text": match.group(0)},
                "odds": {"source": "quickintent_explicit_pick_line", "text": odds},
            },
            "warnings": [],
        }]
        result["record_type"] = "tip_card"
        result["ticket_structure"] = "single"
        result["reported_status"] = "unknown"
        return True
    return False


def _apply_family_room_recap(result: dict, texts: list[str]) -> bool:
    """Parse recap rows, or one explicit pick in a non-recap post."""
    joined = "\n".join(texts)
    heading = re.search(r"(?i)Итоги\s+за\s+(\d{2}\.\d{2})", joined)
    if not heading:
        # Some FAMILY ROOM posts are direct tips rather than daily recaps.
        pick = re.search(r"(?im)^\s*(.+?\s+ФОРА\s+[+-]?\d+[.,]?\d*)\s*(✅|❌)\s*$", joined)
        if not pick:
            return False
        event_match = re.search(r"(?im)^\s*🏀?\s*WNBA[.]\s*(.+?)[.]\s*$", joined)
        event = event_match.group(1).strip() if event_match else None
        marker = pick.group(2)
        status = "WIN" if marker == "✅" else "LOSS"
        selection = pick.group(1).strip()
        result["legs"] = [{
            "event": event,
            "selection": selection,
            "odds": None,
            "reported_status": status,
            "reported_status_marker": MARKERS[status],
            "evidence": {
                "event": {"source": "family_room_caption", "text": event or ""},
                "selection": {"source": "family_room_caption", "text": pick.group(0)},
                "status": {"source": "family_room_caption", "text": marker},
            },
            "warnings": [],
        }]
        result["record_type"] = "tip_card"
        result["ticket_structure"] = "single"
        result["reported_status"] = status
        result["review_needed_fields"] = ["odds"]
        result["review_needed"] = True
        result["warnings"] = []
        return True

    date = heading.group(1)
    line_match = re.search(r"(?is)Линия\s*[:：](.*?)(?=Лайв\s*[:：]|$)", joined)
    live_match = re.search(r"(?is)Лайв\s*[:：](.*)$", joined)
    rows = []
    for category, match in (("line", line_match), ("live", live_match)):
        if not match:
            continue
        for item in re.finditer(r"([✅✖❌♻️]+)\s*КФ\s*[:：]\s*(\d+[.,]\d{1,3})", match.group(1)):
            marker = item.group(1)
            if "✅" in marker:
                status = "WIN"
            elif "✖" in marker or "❌" in marker:
                status = "LOSS"
            elif "♻" in marker:
                status = "REFUND"
            else:
                continue
            odds = item.group(2).replace(",", ".")
            rows.append({
                "event": None,
                "selection": None,
                "odds": odds,
                "reported_status": status,
                "reported_status_marker": MARKERS[status],
                "evidence": {
                    "status": {"source": "family_room_recap_caption", "text": marker},
                    "odds": {"source": "family_room_recap_caption", "text": odds},
                },
                "report_category": category,
                "report_date": date,
                "warnings": [],
            })
    if not rows:
        return False
    result["legs"] = rows
    result["record_type"] = "outcome_recap"
    result["ticket_structure"] = "recap_singles"
    statuses = {row["reported_status"] for row in rows}
    result["reported_status"] = next(iter(statuses)) if len(statuses) == 1 else "unknown"
    result["report_date"] = date
    result["review_needed_fields"] = []
    result["review_needed"] = False
    result["warnings"] = []
    return True


REUSABLE_FIELDS = ("event", "selection", "odds", "stake", "event_time_raw")


def _apply_svbet_caption_structure(result: dict, texts: list[str]) -> None:
    """Parse all coefficient-backed picks and keep parent/leg data separate."""
    marker_status = {"✅": "WIN", "❌": "LOSS", "🔄": "REFUND", "♻️": "REFUND"}
    parent_pattern = re.compile(
        r"(?i)^\s*\d+[.)]?\s*экспресс\s+(?P<odds>\d+[.,]\d{3})\s*"
        r"\[\s*\d+(?:[.,]\d+)?\s+флет(?:а|ов)\s*\]\s*"
        r"(?P<marker>✅|❌|🔄|♻️)?"
    )
    pick_pattern = re.compile(
        r"(?i)^\s*(?P<selection>.*?)\s+(?P<odds>\d+[.,]\d{3})\s*"
        r"(?:\[\s*\d+(?:[.,]\d+)?\s+флет(?:а|ов)\s*\]\s*)?"
        r"(?P<marker>✅|❌|🔄|♻️)?"
    )
    event_pattern = re.compile(r"^\s*(?:\d+[.)]\s*)?(?P<event>.+?\s[-–—]\s.+?)\s*$")
    market_prefixes = ("money line", "handicap", "total", "map ", "match ")
    legs = []
    current_event = None
    current_market = None
    parent = None

    def market_fields(line: str) -> tuple[str | None, str | None]:
        value = re.sub(r"\s+", " ", line.strip())
        lowered = value.casefold()
        if lowered.startswith("money line"):
            market = "Money Line"
        elif lowered.startswith("map ") or lowered.startswith("match "):
            # Map/match identifies the period or event scope, not the market.
            market = None
        elif lowered.startswith("handicap"):
            market = "Handicap"
        elif lowered.startswith("total"):
            market = "Total"
        else:
            return None, None
        period_match = re.search(r"(?i)\b(map\s*\d+|regulation time|ot included|match)\b", value)
        period = re.sub(r"\s+", " ", period_match.group(1)) if period_match else None
        return market, period

    for text in texts:
        for raw_line in str(text or "").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            parent_match = parent_pattern.match(line)
            if parent_match:
                marker = parent_match.group("marker")
                parent = {
                    "total_odds": parent_match.group("odds").replace(",", "."),
                    "reported_status": marker_status.get(marker),
                    "reported_status_marker": marker,
                    "evidence": {"total_odds": {
                        "source": "svbet_caption_coefficient", "raw": parent_match.group("odds"),
                        "text": line,
                    }},
                }
                if marker:
                    parent["evidence"]["reported_status"] = {
                        "source": "telegram_text", "text": line, "markers": [marker],
                    }
                current_event = current_market = None
                continue
            market, period = market_fields(line)
            if market or period:
                current_market = {"market": market, "market_period": period}
                continue
            pick_match = pick_pattern.match(line)
            if pick_match:
                marker = pick_match.group("marker")
                selection = re.sub(r"\s+", " ", pick_match.group("selection")).strip(" :-–—")
                if not selection:
                    continue
                market_name = (current_market or {}).get("market")
                if not market_name:
                    if re.match(r"(?i)^(?:over|under)\b", selection):
                        market_name = "Total"
                    elif re.search(r"(?:^|\s)[+-]\s*\d+(?:[.,]\d+)?(?:\b|$)", selection):
                        market_name = "Handicap"
                    else:
                        market_name = "Money Line"
                status = marker_status.get(marker)
                evidence = {"odds": {
                    "source": "svbet_caption_coefficient", "raw": pick_match.group("odds"),
                    "text": line,
                }}
                if marker:
                    evidence["reported_status"] = {
                        "source": "telegram_text", "text": line, "markers": [marker],
                    }
                legs.append({
                    "event": current_event,
                    "selection": selection,
                    "market": market_name,
                    "market_period": (current_market or {}).get("market_period"),
                    "odds": pick_match.group("odds").replace(",", "."),
                    "reported_status": status,
                    "reported_status_marker": marker,
                    "author_status": status,
                    "status_absence_confirmed": marker is None,
                    "leg_number": len(legs) + 1,
                    "evidence": evidence,
                    "warnings": [],
                })
                current_market = None
                continue
            if any(prefix in line.casefold() for prefix in market_prefixes):
                continue
            event_match = event_pattern.match(line)
            if event_match:
                candidate = re.sub(r"\s+", " ", event_match.group("event")).strip()
                if not re.match(r"(?i)^(?:экспресс|money line|handicap|total|map\s+\d+|match)\b", candidate):
                    current_event = re.sub(r"\s+(?:-|–|—)\s+", " — ", candidate)

    if not legs:
        return
    result["legs"] = legs
    if parent:
        result.update({
            "ticket_structure": "express",
            "ticket_structure_evidence": "SV bet caption explicitly labels one express with ordered pick lines",
            "total_odds": parent["total_odds"],
            "reported_status": parent["reported_status"],
            "reported_status_marker": parent["reported_status_marker"],
            "reported_status_scope": "express_coupon",
        })
        result.setdefault("evidence", {}).update(parent.get("evidence") or {})
    elif len(legs) > 1:
        result.update({
            "ticket_structure": "independent_singles",
            "ticket_structure_evidence": "SV bet caption contains multiple independent coefficient-backed pick lines",
            "total_odds": None,
            "reported_status": None,
        })
        result.pop("reported_status_marker", None)
    else:
        result.update({
            "ticket_structure": "single",
            "ticket_structure_evidence": "SV bet caption contains one coefficient-backed pick line",
            "total_odds": None,
            "reported_status": legs[0]["reported_status"],
        })
        if legs[0]["reported_status_marker"]:
            result["reported_status_marker"] = legs[0]["reported_status_marker"]
        else:
            result.pop("reported_status_marker", None)
    result["record_type"] = "tip_card"
    result["stake"] = None
    missing = sorted({field for leg in legs for field in ("event", "selection", "odds")
                      if not leg.get(field)})
    result["review_needed_fields"] = missing
    result["review_needed"] = bool(missing)

def _apply_svbet_reviewed_examples(
    result: dict, message_id: int, examples_path: str | None,
    additional_examples_path: str | None = None,
) -> None:
    """Apply exact reviewed SV bet picks without collapsing coupon structure."""
    paths = [examples_path or "training-examples/sv_bet_esports_2026-11-06.jsonl"]
    if additional_examples_path:
        paths.append(additional_examples_path)
    rows = []
    for raw_path in paths:
        path = Path(raw_path)
        if not path.is_absolute():
            path = Path(__file__).resolve().parents[1] / path
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            example = json.loads(line)
            if int(example.get("source_message_id", -1)) == int(message_id):
                rows.append(example)
    if not rows:
        return
    rows.sort(key=lambda row: int(row.get("leg_index", 0)))
    source_odds_evidence = {}
    for index, leg in enumerate(result.get("legs") or []):
        evidence = (leg.get("evidence") or {}).get("odds") or {}
        if evidence.get("source") == "svbet_caption_coefficient" and leg.get("odds") is not None:
            source_odds_evidence[index] = (str(leg["odds"]), evidence)
    legs = []
    for index, row in enumerate(rows):
        fields = row.get("fields") or {}
        status = fields.get("reported_status")
        if status not in {"WIN", "LOSS", "REFUND", "VOID"}:
            status = None
        row_evidence = row.get("evidence") or {}
        evidence_text = row_evidence.get("text", "Reviewed SV bet caption and screenshot")
        evidence = {
            name: {"source": "reviewed_channel_training_example", "source_message_id": message_id,
                   "text": evidence_text, "media_sha": row_evidence.get("media_sha")}
            for name in ("event", "selection", "odds")
        }
        for field in ("market", "market_period", "status_absence_confirmed"):
            if field in fields:
                evidence[field] = {"source": "reviewed_channel_training_example",
                                   "source_message_id": message_id, "text": evidence_text,
                                   "media_sha": row_evidence.get("media_sha")}
        reviewed_odds = str(fields.get("odds")) if fields.get("odds") is not None else None
        caption_odds = source_odds_evidence.get(index)
        if caption_odds and reviewed_odds == caption_odds[0]:
            # Keep direct Telegram-caption provenance when a reviewed example
            # agrees with the coefficient parsed from the caption.
            evidence["odds"] = caption_odds[1]
        leg = {
            "event": fields.get("event"),
            "selection": fields.get("selection"),
            "odds": str(fields.get("odds")) if fields.get("odds") is not None else None,
            "reported_status": status,
            "reported_status_marker": MARKERS.get(status) if status else None,
            "author_status": status,
            "stake": None,
            "leg_number": index,
            "series_score": fields.get("series_score"),
            "verification_note": fields.get("verification_note"),
            "evidence": evidence,
            "warnings": [],
            "reviewed": True,
        }
        for field in ("market", "market_period", "status_absence_confirmed"):
            if field in fields:
                leg[field] = fields[field]
        if status:
            leg["evidence"]["reported_status"] = {
                "source": "reviewed_channel_training_example",
                "source_message_id": message_id,
                "text": evidence_text,
            }
        legs.append(leg)
    result["legs"] = legs
    record_fields = rows[0].get("record") or {}
    result["ticket_structure"] = record_fields.get(
        "ticket_structure", "independent_singles" if len(legs) > 1 else "single"
    )
    result["ticket_structure_evidence"] = record_fields.get(
        "ticket_structure_evidence", "Reviewed SV bet examples; each numbered pick is a separate single"
    )
    result["record_type"] = record_fields.get("record_type", "tip_card")
    result["stake"] = None
    result["total_odds"] = (str(record_fields["total_odds"])
                             if record_fields.get("total_odds") is not None else None)
    result["reported_status"] = record_fields.get("reported_status")
    if result["reported_status"] is None and len(legs) == 1:
        result["reported_status"] = legs[0].get("reported_status")
    if result["reported_status"]:
        result["reported_status_marker"] = MARKERS.get(result["reported_status"])
        result["reported_status_scope"] = record_fields.get("reported_status_scope", "express_coupon")
    else:
        result.pop("reported_status_marker", None)
        result.pop("reported_status_scope", None)
    result["review_needed_fields"] = []
    missing = sorted({field for leg in legs for field in ("event", "selection", "odds")
                      if not leg.get(field)})
    result["review_needed_fields"] = missing
    result["review_needed"] = bool(missing)
    if any(row.get("training_batch") == "2026-12-02" for row in rows):
        result["training"] = {
            "source": "svbet_esports_2026-12-02_reviewed_training_example",
            "example_count": len(rows),
        }
    (result.get("evidence") or {}).pop("stake", None)



def _apply_midasbet_status_odds(result: dict, texts: list[str]) -> None:
    """Apply MIDAS caption conventions without treating intermediate score marks as settlements."""
    legs = result.get("legs") or []
    if not legs:
        return
    full_text = "\n".join(texts)

    # Explicit coefficient labels outrank market thresholds such as 59.5 in "ТМ 59.5".
    labeled = list(re.finditer(r"(?i)\bкоэффициент\s*[:：-]?\s*(\d+[.,]\d{1,3})\b", full_text))
    if len(legs) == 1 and len(labeled) == 1:
        match = labeled[0]
        leg = legs[0]
        leg["odds"] = match.group(1).replace(",", ".")
        leg.setdefault("evidence", {})["odds"] = {
            "source": "midasbet_explicit_coefficient", "media_sha": None,
            "text": match.group(0), "raw": match.group(1),
        }
    elif len(labeled) == len(legs):
        for leg, match in zip(legs, labeled):
            leg["odds"] = match.group(1).replace(",", ".")
            leg.setdefault("evidence", {})["odds"] = {
                "source": "midasbet_explicit_coefficient", "media_sha": None,
                "text": match.group(0), "raw": match.group(1),
            }

    # Narrative picks state the price as "за 1.90".
    price_lines = []
    for line in full_text.splitlines():
        if re.search(r"(?i)(?:тотал|итб|итм|тб|тм|фора|побед|поб\s*[12]|\b[12]\s*\()", line):
            match = re.search(r"(?i)\bза\s+(\d+[.,]\d{1,3})\b", line)
            if match:
                price_lines.append(match)
    if len(price_lines) == len(legs):
        for leg, match in zip(legs, price_lines):
            leg["odds"] = match.group(1).replace(",", ".")
            leg.setdefault("evidence", {})["odds"] = {
                "source": "midasbet_caption_price", "media_sha": None,
                "text": match.group(0), "raw": match.group(1),
            }

    # Only a final line made solely of result icons is the post-level settlement sequence.
    nonempty = [line.strip() for line in full_text.splitlines() if line.strip()]
    if not nonempty:
        return
    terminal = nonempty[-1]
    marker_matches = list(re.finditer(r"✅|⛔\ufe0f?|❌|🚫|🛑", terminal))
    residue = re.sub(r"(?:✅|⛔\ufe0f?|❌|🚫|🛑|\ufe0f|\s)+", "", terminal)
    if marker_matches and not residue and len(marker_matches) <= len(legs):
        for leg, match in zip(legs, marker_matches):
            marker = match.group(0)
            leg["reported_status"] = "WIN" if marker == "✅" else "LOSS"
            leg["reported_status_marker"] = marker
            leg.setdefault("evidence", {})["reported_status"] = {
                "source": "midasbet_terminal_status_sequence", "media_sha": None,
                "text": terminal, "raw": marker,
            }
            leg["warnings"] = [
                warning for warning in leg.get("warnings") or []
                if warning != "conflicting outcome markers on one line"
            ]
            if not leg["warnings"]:
                leg.pop("warnings", None)
        for leg in legs[len(marker_matches):]:
            leg["reported_status"] = None
            leg.pop("reported_status_marker", None)


def _apply_midasbet_examples(result: dict, source_message_id: int) -> None:
    """Reuse manually reviewed MIDAS picks for the same Telegram message on every rebuild."""
    path = Path(__file__).resolve().parents[1] / "training-examples" / "midasbet_2026-11-03.jsonl"
    if not path.is_file():
        return
    examples = []
    try:
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if int(item.get("source_message_id", -1)) == int(source_message_id):
                    examples.append(item)
    except (OSError, TypeError, ValueError):
        return
    if not examples:
        return
    if any(item.get("exclude_from_bet_output") for item in examples):
        result["legs"] = []
        result["exclude_from_bet_output"] = True
        result.setdefault("training", {})["source"] = "midasbet_reviewed_training_example"
        return

    legs = []
    for item in examples:
        event = str(item.get("event") or "").strip() or None
        selection = str(item.get("selection") or "").strip() or None
        odds = _decimal(item.get("odds"))
        stake = _decimal(item.get("stake"))
        status = item.get("reported_status")
        if status not in {"WIN", "LOSS", "REFUND"}:
            status = None
        marker = item.get("status_marker") if status else None
        evidence = {
            "source": "midasbet_reviewed_training_example",
            "media_sha": None,
            "text": f'{event or ""} | {selection or ""} | {odds or ""} | {status or "unknown"}',
            "source_message_id": int(source_message_id),
        }
        legs.append({
            "event": event,
            "participant": None,
            "competition": "Esports",
            "market": selection,
            "selection": selection,
            "odds": odds,
            "live": False,
            "event_time_raw": None,
            "score_raw": None,
            "reported_status": status,
            "reported_status_marker": marker,
            "stake": None,
            "evidence": {
                "event": evidence,
                "market": evidence,
                "odds": evidence,
                "reported_status": evidence,
            },
            "warnings": [],
        })
    if legs:
        result["legs"] = legs
        result["stake"] = legs[0].get("stake") if len(legs) == 1 else None
        result["evidence"] = result.get("evidence") or {}
        result.setdefault("training", {})["source"] = "midasbet_reviewed_training_example"


def _winstreak_selection_candidate(line: str) -> bool:
    value = str(line or "").strip()
    if not value or re.search(r"(?i)(?:начало|сегодня|завтра|сч[её]т матча|одинар|возврат|пари принято)", value):
        return False
    if re.search(r"(?i)\b(?:поб\.?|победа|фора|тотал|ит[бм]|индивидуальн|обе забьют|не проиграет|1x|x2)\b", value):
        return True
    return bool(re.search(r"(?:^|\s)[<>]\s*\d+(?:[.,]\d+)?", value))


def _normalize_winstreak_selection(value: str) -> str:
    """Normalize common coupon labels without replacing the raw OCR evidence."""
    text = re.sub(r"\s+", " ", str(value or "")).strip(" \t|>")
    text = re.sub(r"(?i)^поб\.?\s*([12xх])", lambda m: "Победа " + m.group(1).upper().replace("Х", "X"), text)
    text = re.sub(r"(?i)^фора\s*([12])\s*", r"Фора \1 ", text)
    text = re.sub(r"(?i)^фора\s*\(([-+]?\d+(?:[.,]\d+)?)\)", r"Фора (\1)", text)
    text = re.sub(r"(?i)^обе забьют\s*[-—:]\s*", "Обе забьют — ", text)
    text = re.sub(r"(?i)^<\s*(\d+(?:[.,]\d+)?)$", r"ТМ \1", text)
    text = re.sub(r"(?i)^>\s*(\d+(?:[.,]\d+)?)$", r"ТБ \1", text)
    text = re.sub(r"(?i)(?<=\d)\s*([<>])\s*(\d)", r" \1 \2", text)
    return text


def _winstreak_ticket(ocr_blocks: list[dict], source_post_date: str | None = None) -> dict:
    """Read coupon fields by role; placement dates and match dates stay separate."""
    tickets = []
    for block in ocr_blocks:
        raw = str(block.get("text") or "")
        if not re.search(r"(?i)\bодинар\b", raw):
            continue
        # Keep leading `<`/`>` market operators; they are part of the selection.
        lines = [re.sub(r"\s+", " ", line).strip(" \t|") for line in raw.splitlines()]
        lines = [line for line in lines if line]
        number = re.search(r"№\s*(\d{8,12})", raw, re.IGNORECASE)
        event_index = next((i for i, line in enumerate(lines)
                            if re.search(r"\s[—–-]\s", line)
                            and not re.search(r"(?i)(?:сч[её]т|сегодня|завтра|начало|https?://)", line)
                            and not re.fullmatch(r"\d{1,2}\s*[:—-]\s*\d{1,2}", line)), None)
        event = lines[event_index] if event_index is not None else None
        raw_selection = None
        if event_index is not None:
            tail = lines[event_index + 1:]
            candidates = [(i, line) for i, line in enumerate(tail) if _winstreak_selection_candidate(line)]
            if len(candidates) == 1:
                index, raw_selection = candidates[0]
                # Coupon OCR may wrap one combined market at a comparison sign.
                if raw_selection.rstrip().endswith((">", "<", "+")) and index + 1 < len(tail):
                    raw_selection += " " + tail[index + 1]
        header = next((line for line in lines if number and number.group(1) in line), "")
        placed = re.search(r"(?<!\d)(\d{1,2})[./](\d{1,2})\s+(\d{1,2}:\d{2}:\d{2})", header)
        relative = next((re.search(r"(?i)\b(сегодня|завтра)\s*,?\s*(\d{1,2}:\d{2})\b", line)
                         for line in lines if re.search(r"(?i)\b(?:сегодня|завтра)\s*,?\s*\d{1,2}:\d{2}", line)), None)
        score_match = re.search(r"(?i)сч[её]т\s*матча\s*[:：]?\s*(\d{1,2})\s*[:|]\s*(\d{1,2})", raw)
        price_match = re.search(r"(?<!\d)(\d{1,2}[.,]\d{1,3})\s*$", raw)
        settlement = price_match.group(1).replace(",", ".") if price_match else None
        ticket = {
            "ticket_number": number.group(1) if number else None,
            "event_raw": event,
            "selection_raw": raw_selection,
            "ticket_placed_at_raw": placed.group(0) if placed else None,
            "event_date_raw": relative.group(0) if relative else None,
            "event_time_raw": relative.group(2) if relative else None,
            "score_raw": f"{score_match.group(1)}:{score_match.group(2)}" if score_match else None,
            "settlement_odds": settlement if settlement and Decimal(settlement) == Decimal("1.00") else None,
            "media_sha256": block.get("media_sha"),
            "ocr_text": raw,
        }
        if relative and placed and source_post_date:
            try:
                published_year = datetime.fromisoformat(source_post_date.replace("Z", "+00:00")).year
                day, month = int(placed.group(1)), int(placed.group(2))
                placed_date = datetime(published_year, month, day)
                match_date = placed_date + (timedelta(days=1) if relative.group(1).casefold() == "завтра" else timedelta())
                ticket["event_date"] = match_date.strftime("%Y-%m-%d")
            except (ValueError, TypeError):
                pass
        tickets.append(ticket)
    return tickets[0] if len(tickets) == 1 else {}


def _apply_winstreak(result: dict, texts: list[str], source_message_id: int,
                     ocr_blocks: list[dict], example: dict | None,
                     status_markers: dict[str, str], source_post_date: str | None = None,
                     source_peer_id: int | None = None) -> None:
    """Parse one free-pick result, using a unique attached coupon as market authority."""
    full_text = "\n".join(texts)
    lines = [re.sub(r"^[\s\u200b\ufeff🍀]+", "", line).strip() for line in full_text.splitlines()]
    match_index = next((i for i, line in enumerate(lines)
                        if re.search(r"\s[—–-]\s", line) and len(line) < 100
                        and not re.search(r"(?i)(?:начало|сегодня|завтра|итоговый сч[её]т)", line)), None)
    caption_event = None
    caption_selection = None
    header = ""
    if match_index is not None:
        caption_event = re.sub(r"[\U0001F1E6-\U0001F1FF\uFE0F]+", "", lines[match_index]).strip()
        caption_selection = next((line for line in lines[match_index + 1:]
                                  if line and _winstreak_selection_candidate(line)
                                  and not re.search(r"(?i)\b(?:итоговый сч[её]т|начало|сегодня|завтра)\b", line)), None)
        header = next((line for line in lines[:match_index] if line), "")

    ticket = _winstreak_ticket(ocr_blocks, source_post_date)
    if example is not None:
        item = example
        training_source = "winstreak_reviewed_training_example"
        # A reviewed record is applicable only to its source post and exact attached media.
        expected_peer = item.get("source_peer_id")
        if expected_peer is not None and (source_peer_id is None or int(expected_peer) != int(source_peer_id)):
            item = None
        if item and expected_peer is not None:
            expected_sha = item.get("media_sha256")
            actual_sha = {block.get("media_sha") for block in ocr_blocks}
            if not expected_sha or expected_sha not in actual_sha:
                item = None
        if item is None:
            return _apply_winstreak(result, texts, source_message_id, ocr_blocks, None,
                                    status_markers, source_post_date, source_peer_id)
    else:
        # Keep author status tied to the result header, never to coupon checkmarks or prose later.
        marker = next((symbol for symbol in status_markers if symbol in header), None)
        statuses = {value for symbol, value in status_markers.items() if symbol in header}
        for phrase, value in (
            (r"ПРОСАДКА ПО БЕСПЛАТКЕ", "LOSS"),
            (r"ВОЗВРАТ (?:БЕСПЛАТКИ|БЕСПЛАТНОГО ПРОГНОЗА)", "REFUND"),
            (r"ПОБЕДА БЕСПЛАТНОГО ПРОГНОЗА", "WIN"),
        ):
            if any(re.search(phrase, line, re.IGNORECASE) for line in lines[:match_index or 0]):
                statuses.add(value)
        status = next(iter(statuses)) if len(statuses) == 1 else None
        odds_match = re.search(r"(?i)\bКФ\s*([0-9]+[.,][0-9]{1,3})", full_text)
        odds = _decimal(odds_match.group(1)) if odds_match else None
        odds_source = "winstreak_caption_KF" if odds else None
        ticket_prices = []
        for block in ocr_blocks:
            ocr_text = str(block.get("text") or "")
            if not re.search(r"(?i)\bОдинар\b", ocr_text):
                continue
            price_match = re.search(r"(?<!\d)(\d{1,2}[.,]\d{1,3})\s*$", ocr_text)
            if price_match:
                price = price_match.group(1).replace(",", ".")
                if Decimal(price) > Decimal("1.00"):
                    ticket_prices.append(price)
        if odds is None and len(set(ticket_prices)) == 1:
            odds = ticket_prices[0]
            odds_source = "winstreak_unique_ticket_price"
        event = ticket.get("event_raw") or caption_event
        event = re.sub(r"[\U0001F1E6-\U0001F1FF\uFE0F]+", "", event or "").strip() or None
        market_raw = ticket.get("selection_raw")
        selection = _normalize_winstreak_selection(market_raw) if market_raw else caption_selection
        event_conflict = bool(ticket.get("event_raw") and caption_event and
                              re.sub(r"[^\wа-я]+", "", ticket["event_raw"].casefold()) !=
                              re.sub(r"[^\wа-я]+", "", caption_event.casefold()))
        selection_conflict = bool(market_raw and caption_selection and
                                  re.sub(r"[^\wа-я0-9]+", "", _normalize_winstreak_selection(market_raw).casefold()) !=
                                  re.sub(r"[^\wа-я0-9]+", "", caption_selection.casefold()))
        caption_score_match = next((re.search(r"(?i)итоговый сч[её]т[^\d]*(\d)[^\d]+(\d)", line)
                                    for line in lines if re.search(r"(?i)итоговый сч[её]т", line)), None)
        caption_score = f"{caption_score_match.group(1)}:{caption_score_match.group(2)}" if caption_score_match else None
        item = {
            "event": event,
            "selection": selection,
            "market_raw_ticket": market_raw,
            "caption_selection": caption_selection,
            "caption_selection_raw": caption_selection,
            "caption_event": caption_event,
            "caption_event_raw": caption_event,
            "event_raw_ticket": ticket.get("event_raw"),
            "event_conflict": event_conflict,
            "selection_conflict": selection_conflict,
            "score_conflict": bool(ticket.get("score_raw") and caption_score and ticket["score_raw"] != caption_score),
            "caption_score_raw": caption_score,
            "score_raw": ticket.get("score_raw"),
            "odds": odds,
            "reported_status": status,
            "status_marker": marker,
            "odds_evidence_source": odds_source,
            "media_sha256": ticket.get("media_sha256"),
            "ticket_number": ticket.get("ticket_number"),
            "ticket_placed_at_raw": ticket.get("ticket_placed_at_raw"),
            "event_date_raw": ticket.get("event_date_raw"),
            "event_date": ticket.get("event_date"),
            "event_time_raw": ticket.get("event_time_raw"),
            "settlement_odds": ticket.get("settlement_odds"),
            "ocr_text": ticket.get("ocr_text"),
            "caption_evidence": header,
        }
        training_source = "winstreak_ticket_or_caption_parser"

    if item is None:
        return
    event = str(item.get("event") or "").strip() or None
    selection = str(item.get("selection") or "").strip() or None
    odds = _decimal(item.get("odds"))
    stake = _decimal(item.get("stake"))
    status = item.get("reported_status")
    if status not in {"WIN", "LOSS", "REFUND"}:
        status = None
    marker = item.get("status_marker") if status else None
    media_sha = item.get("media_sha256") or ticket.get("media_sha256")
    ticket_score = item.get("score_raw") or item.get("ticket_score_raw")
    settlement_odds = item.get("settlement_odds") or item.get("settlement_multiplier")
    source = item.get("odds_evidence_source") or training_source
    evidence = {
        "source": source,
        "media_sha": media_sha,
        "text": item.get("caption_evidence") or item.get("market_raw_ticket") or "{} | {} | {} | {}".format(
            event or "", selection or "", odds or "", status or "unknown"
        ),
        "ocr_text": item.get("ocr_text") or ticket.get("ocr_text"),
        "source_message_id": int(source_message_id),
    }
    odds_absence_confirmed = example is not None and odds is None
    warnings = []
    if odds is None and not odds_absence_confirmed:
        warnings.append("odds not stated in post or uniquely readable ticket")
    leg = {
        "event": event,
        "participant": None,
        "competition": item.get("competition"),
        "market": item.get("market_raw_ticket") or selection,
        "selection": selection,
        "odds": odds,
        "live": False,
        "event_time_raw": item.get("event_time_raw"),
        "score_raw": ticket_score,
        "reported_status": status,
        "reported_status_marker": marker,
        "stake": stake,
        "evidence": {
            "event": {**evidence, "source": "winstreak_ticket_ocr" if item.get("market_raw_ticket") else source,
                      "text": item.get("event_raw_ticket") or event},
            "market": {**evidence, "source": "winstreak_ticket_ocr" if item.get("market_raw_ticket") else source,
                       "text": item.get("market_raw_ticket") or selection},
            "selection": {**evidence, "source": "winstreak_ticket_ocr" if item.get("market_raw_ticket") else source,
                          "text": item.get("market_raw_ticket") or selection},
            "odds": evidence,
            "reported_status": {**evidence, "source": "telegram_caption"},
        },
        "warnings": warnings,
    }
    if stake is not None:
        leg.setdefault("evidence", {})["stake"] = {
            **evidence, "source": "user_confirmed_gallery_field", "text": stake
        }
    for field in ("event_date", "market_period"):
        if item.get(field):
            leg[field] = item[field]
    if ticket_score:
        leg["score_raw"] = ticket_score
    if item.get("event_date_raw"):
        leg["event_date_evidence"] = {"source": "ticket_relative_match_time", "text": item["event_date_raw"]}
    if settlement_odds:
        leg["settlement_multiplier"] = str(settlement_odds)
        leg.setdefault("evidence", {})["settlement_multiplier"] = {
            **evidence, "source": "coupon_refund_settlement", "text": str(settlement_odds)
        }
    conflicts = {}
    for key in ("event_conflict", "selection_conflict", "score_conflict"):
        if item.get(key):
            conflicts[key] = True
    if item.get("caption_event") and item.get("event_conflict"):
        conflicts["caption_event"] = item["caption_event"]
    if item.get("caption_selection") and item.get("selection_conflict"):
        conflicts["caption_selection"] = item["caption_selection"]
    if item.get("caption_score_raw") and item.get("score_conflict"):
        conflicts["caption_score_raw"] = item["caption_score_raw"]
    if conflicts:
        leg["source_conflicts"] = conflicts
    if odds_absence_confirmed:
        leg["odds_absence_confirmed"] = True
    if item.get("ticket_number"):
        result["ticket_number"] = str(item["ticket_number"])
        result["coupon_number"] = str(item["ticket_number"])
    if media_sha:
        result["ticket_media_sha256"] = media_sha
    if item.get("ticket_placed_at_raw"):
        result["ticket_placed_at_raw"] = item["ticket_placed_at_raw"]
    if item.get("score_evidence"):
        result["score_evidence"] = item["score_evidence"]
    elif item.get("score_conflict"):
        result["score_evidence"] = [
            {"source": "bookmaker_ticket", "media_sha": media_sha, "score": ticket_score},
            {"source": "telegram_caption", "score": item.get("caption_score_raw")},
        ]
    caption_ticket_evidence = {}
    if item.get("event_raw_ticket") or item.get("caption_event_raw"):
        caption_ticket_evidence["event"] = {
            "ticket": item.get("event_raw_ticket"), "caption": item.get("caption_event_raw")
        }
    if item.get("market_raw_ticket") or item.get("caption_selection_raw"):
        caption_ticket_evidence["selection"] = {
            "ticket": item.get("market_raw_ticket"), "caption": item.get("caption_selection_raw")
        }
    if item.get("score_evidence") or item.get("score_conflict"):
        caption_ticket_evidence["score"] = item.get("score_evidence") or [
            {"source": "bookmaker_ticket", "media_sha256": media_sha, "score": ticket_score},
            {"source": "telegram_caption", "score": item.get("caption_score_raw")},
        ]
    if caption_ticket_evidence:
        result["caption_ticket_evidence"] = caption_ticket_evidence
    if source_peer_id is not None:
        result["source_peer_id"] = int(source_peer_id)
    if source_post_date:
        result["source_post_date"] = source_post_date
    result["record_key"] = f"winstreak:{source_peer_id or 'unknown'}:{source_message_id}:coupon:{item.get('ticket_number') or 'unlabeled'}"
    result["legs"] = [leg]
    result["stake"] = stake
    result["total_odds"] = None
    result["reported_status_marker"] = marker
    result.setdefault("training", {})["source"] = training_source


def _apply_antigol_daily_report(result: dict, texts: list[str], source_message_id: int,
                                training_examples: str) -> None:
    """Parse AntiGol daily result lines without inventing match or selection fields."""
    full_text = "\n\n".join(text for text in texts if text)
    header = re.search(
        r"(?im)^\s*Отчет за день\s*\[([^\]\r\n]+)\]\s*[:：]\s*(\d{2})\.(\d{2})\.(\d{4})\s*$",
        full_text,
    )
    if not header:
        return
    category, day, month, year = header.groups()
    report_date = f"{year}-{month}-{day}"
    marker_status = {"✅": "WIN", "💥": "LOSS", "♻": "REFUND"}
    examples_path = Path(__file__).resolve().parents[1] / training_examples
    examples = []
    try:
        with examples_path.open(encoding="utf-8") as handle:
            for line in handle:
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if int(item.get("source_message_id", -1)) == int(source_message_id):
                    examples.append(item)
    except (OSError, TypeError, ValueError):
        examples = []

    legs = []
    if examples:
        rows = [
            (
                item.get("source_bet_id"),
                item.get("reported_status"),
                item.get("status_marker"),
                _decimal(item.get("odds")),
                item.get("category") or category,
                item.get("report_date") or report_date,
            )
            for item in examples
        ]
        training_source = "antigol_reviewed_training_example"
    else:
        row_pattern = re.compile(
            r"(?m)^\s*#(?P<bet_id>\d+)\s*(?P<marker>✅{1,3}|💥{1,3}|♻️)?"
            r"(?P<body>.*?)\((?P<odds>\d+[.,]\d{1,3})\)\s*$"
        )
        rows = []
        for match in row_pattern.finditer(full_text):
            marker = match.group("marker")
            rows.append((
                match.group("bet_id"),
                marker_status.get(marker[0]) if marker else None,
                marker,
                match.group("odds").replace(",", "."),
                category,
                report_date,
            ))
        training_source = "antigol_daily_report_row"

    for bet_id, status, marker, odds, row_category, row_date in rows:
        if status not in {"WIN", "LOSS", "REFUND"}:
            status = None
        odds = _decimal(odds)
        raw_marker = str(marker or "")
        leg = {
            "event": None,
            "participant": None,
            "competition": None,
            "market": None,
            "selection": None,
            "odds": odds,
            "live": False,
            "event_time_raw": None,
            "score_raw": None,
            "reported_status": status,
            "reported_status_marker": raw_marker or None,
            "stake": None,
            "source_bet_id": str(bet_id) if bet_id is not None else None,
            "category": str(row_category),
            "report_date": str(row_date),
            "evidence": {
                "source_bet_id": {
                    "source": training_source,
                    "media_sha": None,
                    "text": f"#{bet_id}",
                    "raw": str(bet_id),
                },
                "odds": {
                    "source": training_source,
                    "media_sha": None,
                    "text": f"({odds})" if odds else "",
                    "raw": str(odds or ""),
                },
                "reported_status": {
                    "source": training_source,
                    "media_sha": None,
                    "text": raw_marker,
                    "raw": raw_marker,
                },
            },
            "warnings": [],
        }
        legs.append(leg)

    summary = re.search(
        r"(?m)^\s*(\d+)\s*✅\s*/\s*(\d+)\s*💥\s*/\s*(\d+)\s*♻️\s*$",
        full_text,
    )
    if summary and legs:
        expected = tuple(map(int, summary.groups()))
        actual = (
            sum(leg.get("reported_status") == "WIN" for leg in legs),
            sum(leg.get("reported_status") == "LOSS" for leg in legs),
            sum(leg.get("reported_status") == "REFUND" for leg in legs),
        )
        if expected != actual:
            for leg in legs:
                leg["warnings"].append("daily report status totals conflict with row markers")

    result["legs"] = legs
    result["record_type"] = "outcome_recap"
    result["ticket_structure"] = "daily_report"
    result["report_date"] = report_date
    result["report_category"] = category
    result["training"] = {"source": training_source}



def _apply_na_step_ahead_status_sequence(result: dict, texts: list[str], source_message_id: int,
                                           review_keys: set[str], review_state: dict) -> None:
    """Apply Na Step Ahead's single-ticket and ordered express marker rules."""
    legs = result.get("legs") or []
    if not legs:
        return
    manually_reviewed = any(
        isinstance(fields, dict) and "reported_status" in fields
        for key in review_keys
        for fields in (review_state.get(key, {}).get("field_corrections") or {}).values()
    )
    if manually_reviewed:
        return
    lines = [line.strip() for line in "\n".join(texts).splitlines() if line.strip()]
    marker_pattern = re.compile(r"✅|❌|⛔️?|♻️?|🔄️?")
    terminal = next((line for line in reversed(lines) if marker_pattern.search(line)), None)
    if terminal is None:
        return
    marker_sequence = [match.group(0) for match in marker_pattern.finditer(terminal)]
    status_by_marker = {
        "✅": "WIN", "❌": "LOSS", "⛔": "LOSS", "⛔️": "LOSS",
        "♻": "REFUND", "♻️": "REFUND", "🔄": "REFUND", "🔄️": "REFUND",
    }
    statuses = [status_by_marker.get(marker) for marker in marker_sequence]
    result["raw_status_markers"] = "".join(marker_sequence)

    if result.get("ticket_structure") != "express":
        if len(legs) != 1:
            return
        if statuses and all(status and status == statuses[0] for status in statuses):
            status = statuses[0]
            leg = legs[0]
            result["reported_status"] = status
            result["reported_status_marker"] = "".join(marker_sequence)
            result["reported_status_scope"] = "single_coupon"
            leg["reported_status"] = status
            leg["reported_status_marker"] = marker_sequence[0]
            leg.setdefault("evidence", {})["reported_status"] = {
                "source": "na_step_ahead_single_coupon_markers",
                "source_message_id": int(source_message_id),
                "media_sha": None, "text": terminal, "raw": "".join(marker_sequence),
            }
            fields = list(result.get("review_needed_fields") or [])
            result["review_needed_fields"] = [field for field in fields
                                              if field not in {"reported_status", "status_alignment"}]
            result["review_needed"] = bool(result["review_needed_fields"])
        else:
            result["reported_status"] = "unknown"
            result["reported_status_marker"] = "".join(marker_sequence)
            result["reported_status_scope"] = "conflicting_single_coupon_markers"
            fields = list(result.get("review_needed_fields") or [])
            if "status_alignment" not in fields:
                fields.append("status_alignment")
            result["review_needed_fields"] = fields
            result["review_needed"] = True
        return

    if len(marker_sequence) > len(legs):
        return
    if len(marker_sequence) == 1:
        marker = marker_sequence[0]
        result["reported_status"] = status_by_marker.get(marker, "unknown")
        result["reported_status_marker"] = marker
        result["reported_status_scope"] = "parent_ticket"
        return
    if len(marker_sequence) != len(legs):
        result["reported_status"] = result.get("reported_status") or "unknown"
        result["reported_status_marker"] = "".join(marker_sequence)
        result["reported_status_scope"] = "unresolved_partial_sequence"
        verified = all(leg.get("verified_outcome") in {"WIN", "LOSS", "REFUND"} for leg in legs)
        result["review_needed_fields"] = [] if verified else ["status_alignment"]
        result["review_needed"] = not verified
        return
    for index, marker in enumerate(marker_sequence):
        leg = legs[index]
        status = status_by_marker.get(marker)
        if not status:
            continue
        leg["reported_status"] = status
        leg["reported_status_marker"] = marker
        leg.setdefault("evidence", {})["reported_status"] = {
            "source": "na_step_ahead_ordered_status_sequence",
            "source_message_id": int(source_message_id),
            "media_sha": None, "text": terminal, "raw": marker,
        }
    if "LOSS" in statuses:
        result["reported_status"] = "LOSS"
    elif all(status == "WIN" for status in statuses):
        result["reported_status"] = "WIN"
    elif all(status == "REFUND" for status in statuses):
        result["reported_status"] = "REFUND"
    else:
        result["reported_status"] = "unknown"
    result["reported_status_marker"] = "".join(marker_sequence)
    result["reported_status_scope"] = "ordered_leg_sequence"
    result["review_needed_fields"] = []
    result["review_needed"] = False

def _validate_express_leg_count(result: dict, blocks: list[dict], texts: list[str] | None = None) -> None:
    """Flag when a visible Express(N) count differs from the extracted legs."""
    image_text = "\n".join(str(block.get("text") or "") for block in blocks)
    all_text = "\n".join([*(texts or []), image_text])
    # The multiplication sign (×) and Cyrillic х are common in Telegram screenshots.
    match = re.search(
        r"(?i)экспресс\s*(?:\(\s*(\d+)\s*\)|[xх×*]\s*(\d+)|(?:из|на)\s*(\d+))",
        all_text,
    )
    if not match:
        return
    declared = int(next(group for group in match.groups() if group is not None))
    actual = len(result.get("legs") or [])
    result["declared_leg_count"] = declared
    if actual != declared:
        fields = list(result.get("review_needed_fields") or [])
        if "express_leg_count" not in fields:
            fields.append("express_leg_count")
        result["review_needed_fields"] = fields
        result["review_needed"] = True
        warning = f"visible express count {declared} differs from extracted leg count {actual}"
        warnings = result.setdefault("warnings", [])
        if warning not in warnings:
            warnings.append(warning)


def _apply_masterdraw_status_sequence(result: dict, texts: list[str], source_message_id: int,
                                      *, coupon_layout: bool = False) -> None:
    """Map only a clear source-caption marker sequence to ordered coupon legs."""
    marker_re = re.compile(r"(?:✅|☑️?|✔️?|❌|⛔️?|♻️?|🔁)")
    marker_status = {
        "✅": "WIN", "☑": "WIN", "☑️": "WIN", "✔": "WIN", "✔️": "WIN",
        "❌": "LOSS", "⛔": "LOSS", "⛔️": "LOSS",
        "♻": "REFUND", "♻️": "REFUND", "🔁": "REFUND",
    }
    markers = []
    marker_lines = []
    caption_sequences = set()
    for text in texts:
        caption_markers = []
        for line in str(text).splitlines():
            found = marker_re.findall(line)
            if found and not marker_re.sub("", line).strip():
                caption_markers.extend(found)
                if line.strip() not in marker_lines or not coupon_layout:
                    marker_lines.append(line.strip())
        markers.extend(caption_markers)
        if caption_markers:
            caption_sequences.add(tuple(caption_markers))
    if coupon_layout and len(caption_sequences) == 1:
        markers = next(iter(caption_sequences))
    legs = result.get("legs") or []
    for leg in legs:
        leg["reported_status"] = None
        leg["reported_status_marker"] = None
        leg["author_status"] = None
    reliable_order = not coupon_layout or (
        len(caption_sequences) == 1 and "coupon_layout" not in result.get("review_needed_fields", [])
    )
    if markers and reliable_order and len(markers) == len(legs):
        source_line = " ".join(marker_lines)
        for leg, marker in zip(legs, markers):
            status = marker_status.get(marker)
            if status is None:
                continue
            leg["reported_status"] = status
            leg["reported_status_marker"] = marker
            leg["author_status"] = status
            leg.setdefault("evidence", {})["reported_status"] = {
                "source": "masterdraw_ordered_caption_markers",
                "source_message_id": int(source_message_id),
                "text": source_line,
                "raw": marker,
            }
        result["reported_status_scope"] = "ordered_leg_sequence"
    elif markers:
        fields = list(result.get("review_needed_fields") or [])
        if "status_alignment" not in fields:
            fields.append("status_alignment")
        result["review_needed_fields"] = fields
        result["review_needed"] = True
        result.setdefault("warnings", []).append(
            f"cannot align {len(markers)} caption markers to {len(legs)} extracted legs"
            if coupon_layout else f"caption has {len(markers)} status markers for {len(legs)} extracted legs"
        )
    # Only a separately labeled express marker can settle the parent.
    result["reported_status"] = None
    result["reported_status_marker"] = None
    result["author_status"] = None
    if coupon_layout:
        parent_markers = {
            match.group(1)
            for text in texts for line in text.splitlines()
            if (match := re.fullmatch(
                r"\s*экспресс\s*(?:[:—-]\s*)?(" + marker_re.pattern + r")\s*", line, re.I
            ))
        }
        if len(parent_markers) == 1:
            marker = next(iter(parent_markers))
            result["reported_status"] = result["author_status"] = marker_status[marker]
            result["reported_status_marker"] = marker
            result.setdefault("evidence", {})["reported_status"] = {
                "source": "masterdraw_explicit_parent_caption_marker",
                "source_message_id": source_message_id,
                "raw": marker,
            }
        elif parent_markers:
            result.setdefault("review_needed_fields", []).append("parent_status_alignment")


def _apply_panpopan_three_draw_express(result: dict, texts: list[str], blocks: list[dict], source_message_id: int) -> None:
    """Parse Panpopan's single express of three draws; do not emit its legs as singles."""
    full_text = "\n".join(str(text) for text in texts)
    legs = []
    current_date = None
    current_event = None
    for line in full_text.splitlines():
        date_match = re.search(r"(?i)\bДата:\s*(\d{2}\.\d{2}\.\d{4})", line)
        if date_match:
            current_date = date_match.group(1)
        event_match = re.search(r"(?i)\bМатч:\s*(.+?)\s*$", line)
        if event_match:
            current_event = event_match.group(1).strip()
        outcome_match = re.search(r"(?i)\bИсход:\s*ничья\s*([➕➖])?\s*(\d{1,2}:\d{1,2})?", line)
        if outcome_match and current_event:
            marker, score = outcome_match.groups()
            leg_status = {"➕": "WIN", "➖": "LOSS"}.get(marker)
            legs.append({
                "leg_number": len(legs) + 1,
                "event": current_event,
                "selection": "Ничья",
                "market_period": "основное время",
                "event_date": current_date,
                "odds": None,
                "reported_status": leg_status,
                "author_status": leg_status,
                "reported_status_marker": marker,
                "score_as_posted": score,
                "evidence": {
                    "event": {"source": "panpopan_post_text", "media_sha": None, "text": current_event, "raw": current_event},
                    "selection": {"source": "panpopan_post_text", "media_sha": None, "text": line.strip(), "raw": "ничья"},
                    "reported_status": {"source": "panpopan_leg_marker", "media_sha": None, "text": line.strip(), "raw": marker},
                } if marker else {},
                "warnings": [],
            })
            current_event = None

    primary_match = re.search(r"(?i)📀\s*Кэф\s*(\d+(?:[.,]\d+)?)\s*\(БК\s*Олимп\)", full_text)
    status_match = re.search(r"(?m)^\s*(✅|❌)(?:\s*(\d+)\s*из\s*3)?\s*$", full_text)
    primary_leg_odds = []
    for block in blocks:
        block_text = str(block.get("text") or "")
        candidate = re.findall(r"(?i)Основные\.\s*Ничья\s*(\d+(?:[.,]\d+)?)", block_text)
        if len(candidate) == 3:
            primary_leg_odds = candidate
            break
    if len(legs) == 3 and len(primary_leg_odds) == 3:
        for leg, odds in zip(legs, primary_leg_odds):
            leg["odds"] = odds.replace(",", ".").rstrip(".")
            leg.setdefault("evidence", {})["odds"] = {
                "source": "panpopan_attached_coupon",
                "media_sha": None,
                "text": "Основные. Ничья " + odds,
                "raw": odds,
            }

    result["legs"] = legs
    result["record_type"] = "tip_card"
    result["ticket_structure"] = "express"
    ticket_match = re.search(r"#(\d+)\s+СТАВКА", full_text, re.I)
    result["ticket_number"] = ticket_match.group(1) if ticket_match else None
    result["total_odds"] = primary_match.group(1).replace(",", ".") if primary_match else None
    result["odds"] = result["total_odds"]
    result["total_odds_bookmaker"] = "Олимп" if primary_match else None
    result.pop("alternate_total_odds", None)
    result.pop("alternate_total_odds_bookmaker", None)
    result["stake"] = None
    result["reported_status"] = {"✅": "WIN", "❌": "LOSS"}.get(status_match.group(1)) if status_match else None
    result["author_status"] = result["reported_status"]
    result["reported_status_marker"] = status_match.group(1) if status_match else None
    result["status_detail"] = f"{status_match.group(2)} из 3" if status_match and status_match.group(2) else None
    result["raw_status_markers"] = status_match.group(0).strip() if status_match else None
    result["ticket_policy_note"] = "Only the three-leg express is counted; channel says singles are not included in statistics."
    result["review_needed_fields"] = []
    result["review_needed"] = False
    result.pop("unresolved_coupon_count", None)
    result.pop("unresolved_mentioned_selection", None)
    result.pop("warnings", None)
    if len(legs) != 3:
        result["review_needed_fields"].append("express_leg_count")
    if not primary_match:
        result["review_needed_fields"].append("total_odds")
    if len(primary_leg_odds) != 3:
        result["review_needed_fields"].append("leg_odds")
    result["review_needed"] = bool(result["review_needed_fields"])
    result.setdefault("evidence", {})["total_odds"] = {
        "source": "panpopan_caption", "media_sha": None,
        "text": primary_match.group(0) if primary_match else "",
        "raw": primary_match.group(1) if primary_match else None,
    }

    training_path = Path(__file__).resolve().parents[1] / "training-examples" / "panpopan_2026-11-04.jsonl"
    try:
        for training_line in training_path.read_text(encoding="utf-8").splitlines():
            training_row = json.loads(training_line)
            if int(training_row.get("source_message_id", -1)) != int(source_message_id):
                continue
            for field in (
                "record_type", "ticket_structure", "ticket_number", "total_odds",
                "total_odds_bookmaker",
                "stake", "reported_status", "author_status", "reported_status_marker",
                "status_detail", "raw_status_markers", "ticket_policy_note",
            ):
                if field in training_row:
                    result[field] = training_row[field]
            result["legs"] = json.loads(json.dumps(training_row.get("legs") or []))
            result["review_needed_fields"] = list(training_row.get("review_needed_fields") or [])
            result["review_needed"] = bool(result["review_needed_fields"])
            break
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        pass
    result.pop("alternate_total_odds", None)
    result.pop("alternate_total_odds_bookmaker", None)


def _ameneli_status_tokens(value: str) -> list[str]:
    return re.findall(r"(?:🐵✅|🐵❌|✅|❌|♻️?)", value)


def _apply_ameneli_text_picks(
    result: dict, texts: list[str], source_message_id: int,
    ocr_blocks: list[dict] | None = None,
) -> None:
    """Read Ameneli picks using strict event/date boundaries and saved OCR."""
    legs = ameneli_bets_legs(
        "\\n\\n".join(str(text) for text in texts),
        source_message_id,
        ocr_blocks or (),
    )
    for index, leg in enumerate(legs, start=1):
        leg["leg_number"] = index
        leg["author_status"] = leg.get("reported_status")
    if legs:
        result["legs"] = legs
        result["record_type"] = "tip_card" if len(legs) == 1 else "text_list"
        result["ticket_structure"] = "independent_singles"
        result["stake"] = None
        result["possible_payout"] = None
        result["total_odds"] = None
        result["reported_status"] = None
        result["reported_status_marker"] = None
        result["author_status"] = None
        _apply_ameneli_status_markers(result, texts, source_message_id)


def _apply_ameneli_status_markers(result: dict, texts: list[str], source_message_id: int) -> None:
    """Assign only explicit pick-line or count-matched ordered status markers."""
    legs = result.get("legs") or []
    if not legs:
        return
    marker_map = {
        "✅": "WIN", "🐵✅": "WIN", "❌": "LOSS", "🐵❌": "LOSS",
        "♻": "REFUND", "♻️": "REFUND",
    }
    pick_lines = []
    detached = []
    for text in texts:
        for line in str(text).splitlines():
            # Count only an actual pick line with an explicit decimal price.
            # Free prose such as "плюса за 2026 год" is not a nineteenth pick.
            if re.match(r"(?i)^\s*(?:➡️|•)\s*.+?\s+за\s+\d{1,3}[.,]\d{1,3}(?:\D|$)", line):
                tokens = _ameneli_status_tokens(line)
                pick_lines.append((tokens[-1] if tokens else None, line.strip()))
                continue
            tokens = _ameneli_status_tokens(line)
            if tokens and not re.sub(r"(?:🐵|✅|❌|♻️?)", "", line).strip():
                detached.extend(tokens)
    for leg in legs:
        leg["reported_status"] = None
        leg["reported_status_marker"] = None
        leg["author_status"] = None
    repeated_single_statuses = [marker_map.get(marker) for marker in detached]
    if (len(legs) == 1 and detached and None not in repeated_single_statuses
            and len(set(repeated_single_statuses)) == 1):
        # Repeated identical markers can summarize one coupon. Use the same
        # rule for repeated checkmarks and crosses, without reading payout.
        leg = legs[0]
        status = repeated_single_statuses[0]
        marker = "✅" if status == "WIN" else "❌" if status == "LOSS" else "♻️"
        leg["reported_status"] = status
        leg["reported_status_marker"] = marker
        leg["author_status"] = status
        leg.setdefault("evidence", {})["reported_status"] = {
            "source": "ameneli_repeated_markers_single_pick",
            "source_message_id": int(source_message_id),
            "text": "".join(detached),
            "raw": marker,
        }
    elif len(pick_lines) == len(legs):
        for leg, (marker, raw_line) in zip(legs, pick_lines):
            status = marker_map.get(marker)
            if status:
                leg["reported_status"] = status
                leg["reported_status_marker"] = marker
                leg["author_status"] = status
                leg.setdefault("evidence", {})["reported_status"] = {
                    "source": "ameneli_explicit_pick_line",
                    "source_message_id": int(source_message_id),
                    "text": raw_line,
                    "raw": marker,
                }
        if detached and len(detached) != len(legs):
            _ameneli_flag_status_review(result, len(detached), len(legs), source_message_id)
        elif detached and len(detached) == len(legs) and not any(marker for marker, _ in pick_lines):
            for leg, marker in zip(legs, detached):
                status = marker_map.get(marker)
                if status:
                    leg["reported_status"] = status
                    leg["reported_status_marker"] = marker
                    leg["author_status"] = status
    elif detached and len(detached) == len(legs):
        for leg, marker in zip(legs, detached):
            status = marker_map.get(marker)
            if status:
                leg["reported_status"] = status
                leg["reported_status_marker"] = marker
                leg["author_status"] = status
                leg.setdefault("evidence", {})["reported_status"] = {
                    "source": "ameneli_ordered_status_sequence",
                    "source_message_id": int(source_message_id),
                    "text": "".join(detached),
                    "raw": marker,
                }
    elif pick_lines or detached:
        _ameneli_flag_status_review(result, len(pick_lines) or len(detached), len(legs), source_message_id)
    # These posts can contain many independent picks, not a post-level bet.
    result["reported_status"] = None
    result["reported_status_marker"] = None
    result["author_status"] = None


def _ameneli_flag_status_review(result: dict, marker_count: int, leg_count: int, source_message_id: int) -> None:
    fields = list(result.get("review_needed_fields") or [])
    if "status_alignment" not in fields:
        fields.append("status_alignment")
    result["review_needed_fields"] = fields
    result["review_needed"] = True
    result.setdefault("warnings", []).append(
        f"Ameneli post {source_message_id}: {marker_count} detached statuses for {leg_count} picks"
    )


def _ameneli_training_example_paths(channel_rule: dict) -> list[str]:
    """Keep the established Ameneli examples active and append this reviewed batch."""
    configured = channel_rule.get("training_examples") or "training-examples/ameneli_bets_2026-11-04.jsonl"
    paths = list(configured) if isinstance(configured, list) else [str(configured)]
    latest = "training-examples/ameneli_bets_2026-12-02.jsonl"
    if latest not in paths:
        paths.append(latest)
    return paths


def _apply_na_step_ahead_examples(result: dict, source_message_id: int, blocks: list[dict],
                                  training_examples: str | list[str] = "training-examples/na_step_ahead_2026-11-03.jsonl") -> None:
    """Reuse reviewed channel examples by Telegram source message ID."""
    filenames = training_examples if isinstance(training_examples, list) else [training_examples]
    examples = []
    for filename in filenames:
        path = Path(__file__).resolve().parents[1] / str(filename)
        try:
            with path.open(encoding="utf-8") as handle:
                for line in handle:
                    try:
                        item = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if int(item.get("source_message_id", -1)) == int(source_message_id):
                        examples.append(item)
        except (OSError, TypeError, ValueError):
            continue
    if not examples:
        return
    # Later-listed files are the latest reviewed source when IDs overlap.
    example = examples[-1]
    block_by_sha = {str(block.get("media_sha")): block for block in blocks if block.get("media_sha")}
    source_sha = (example.get("media_sha256") or [None])[0]
    if source_sha and source_sha not in block_by_sha:
        return
    legs = []
    for row in example.get("legs") or []:
        status = row.get("reported_status")
        if status not in {"WIN", "LOSS", "REFUND"}:
            status = None
        evidence = {
            "source": "reviewed_channel_training_example",
            "source_message_id": int(source_message_id),
            "media_sha": source_sha,
            "text": f'{row.get("event") or ""} | {row.get("selection") or ""} | {row.get("odds") or ""}',
        }
        if source_sha in block_by_sha:
            evidence["ocr_text"] = block_by_sha[source_sha].get("text")
        leg = {
            "event": row.get("event"), "participant": None, "competition": None,
            "market": row.get("market") or row.get("selection"), "selection": row.get("selection"),
            "odds": _decimal(row.get("odds")), "live": False,
            "event_time_raw": None, "score_raw": None,
            "reported_status": status, "reported_status_marker": row.get("status_marker") if status else None,
            "stake": _decimal(row.get("stake")),
            "evidence": {key: dict(evidence) for key in ("event", "market", "odds")},
            "warnings": [],
        }
        for field in ("leg_number", "ticket_id", "ticket_structure", "stake", "alternate_odds", "previous_odds", "odds_change_evidence", "event_date", "live", "verified_outcome",
                      "verified_score", "match_date", "market_period", "participant", "competition",
                      "report_date", "report_category", "market_period_evidence", "verification_note",
                      "verification_source", "verification_source_url", "review_flag", "odds_optional",
                      "status_absence_confirmed"):
            if field in row:
                leg[field] = row[field]
        leg["author_status"] = status
        if status:
            leg["evidence"]["reported_status"] = dict(evidence)
        legs.append(leg)
    if not legs:
        return
    result["legs"] = legs
    result["ticket_structure"] = example.get("ticket_structure") or ("single" if len(legs) == 1 else "express")
    result["record_type"] = (example.get("record_type_override") or example.get("record_type")
                             or ("tip_card" if len(legs) == 1 else "bookmaker_slip"))
    result["stake"] = _decimal(example.get("stake"))
    total_odds = example.get("total_odds")
    if (example.get("channel") == "TOKAREV"
            and example.get("ticket_structure") == "express" and not total_odds):
        total_odds = example.get("odds")
    result["total_odds"] = _decimal(total_odds)
    result["reported_status"] = example.get("reported_status")
    if result["reported_status"] is None and example.get("author_status") is not None:
        result["reported_status"] = example.get("author_status")
    elif (result["reported_status"] is None and "author_status" not in example
          and example.get("channel") != "TOKAREV"):
        result["reported_status"] = "unknown"
    result["reported_status_marker"] = example.get("raw_status_markers")
    result["review_needed_fields"] = list(example.get("review_needed_fields") or [])
    result["review_needed"] = bool(result["review_needed_fields"])
    # The reviewed example supersedes generic OCR warnings for this same post.
    result["warnings"] = []
    for field in ("author_status", "verified_ticket_status", "raw_status_markers",
                  "reported_status_scope", "ticket_id", "calculated_total_odds",
                  "total_odds_type", "outcome_update_source_message_id",
                  "linked_bet_source_message_ids", "exclude_from_bet_output",
                  "bonus_multiplier", "initial_bonus_multiplier",
                  "settlement_bonus_multiplier", "calculated_base_total_odds",
                  "settlement_total_odds", "settlement_total_odds_type",
                  "bonus_evidence", "settlement_source_message_id", "ticket_ids", "coupon_number",
                  "coupon_count", "record_key_template", "review_flag", "note"):
        if field in example:
            result[field] = example[field]
    result["ticket_structure_evidence"] = example.get(
        "ticket_structure_evidence", "Reviewed channel training example"
    )
    for field in ("report_date", "report_category", "ticket_number", "ticket_id", "bonus_multiplier"):
        if field in example:
            result[field] = example[field]
    result.setdefault("training", {})["source"] = f"{result.get('channel') or 'channel'}_reviewed_training_example"


def _apply_vip5_flats_examples(result: dict, source_message_id: int, blocks: list[dict],
                              training_examples: str) -> None:
    """Apply reviewed VIP5 cards and suppress reviewed recap/commentary false positives."""
    path = Path(__file__).resolve().parents[1] / training_examples
    try:
        example = next((row for row in read_jsonl(path)
                        if int(row.get("source_message_id", -1)) == int(source_message_id)), None)
    except (OSError, TypeError, ValueError):
        return
    if not example:
        return
    record_type = str(example.get("record_type") or "")
    if record_type != "bookmaker_slip":
        result["legs"] = []
        result["ticket_structure"] = None
        result["record_type"] = record_type or "commentary"
        result["reported_status"] = None
        result["reported_status_marker"] = None
        result["author_status"] = None
        result["total_odds"] = None
        result["review_needed_fields"] = list(example.get("review_needed_fields") or [])
        result["review_needed"] = bool(result["review_needed_fields"])
        result["exclude_from_bet_output"] = True
        result.setdefault("training", {})["source"] = "vip5_flats_reviewed_training_example"
        return
    _apply_na_step_ahead_examples(result, source_message_id, blocks, training_examples)
    if example.get("raw_status_markers") is not None:
        result["reported_status_marker"] = example["raw_status_markers"]
    result["author_status"] = example.get("author_status")
    result["reported_status_scope"] = example.get("reported_status_scope")
    if example.get("calculated_base_total_odds") is not None:
        result["calculated_base_total_odds"] = _decimal(example["calculated_base_total_odds"])
    if example.get("bonus_multiplier") is not None:
        result["bonus_multiplier"] = _decimal(example["bonus_multiplier"])
    if example.get("bonus_percent") is not None:
        result["bonus_percent"] = example["bonus_percent"]
    result["exclude_from_bet_output"] = False
    result.setdefault("training", {})["source"] = "vip5_flats_reviewed_training_example"


def _apply_remaining_favorites_examples(results: list[dict], grouped: dict[int, dict],
                                        channel_rule: dict, source: str) -> list[dict]:
    """Replace generic OCR guesses with reviewed records for the five Favorites channels."""
    training_rel = str(channel_rule.get("training_examples") or "")
    training_path = Path(__file__).resolve().parents[1] / training_rel
    try:
        examples = read_jsonl(training_path)
    except OSError:
        return results
    ids = list(dict.fromkeys(int(example["source_message_id"]) for example in examples if int(example["source_message_id"]) in grouped))
    by_id = {int(record["source_message_id"]): record for record in results
             if record.get("source_message_id") is not None}
    for message_id in ids:
        record = by_id.get(message_id)
        if record is None:
            record = {
                "source_chat_id": source, "source_message_id": message_id,
                "source_revision_id": None, "legs": [], "evidence": {}, "warnings": [],
            }
            by_id[message_id] = record
        item = grouped.get(message_id, {})
        blocks = list((item.get("blocks") or {}).values())
        _apply_na_step_ahead_examples(record, message_id, blocks, training_rel)
        record.setdefault("training", {})["source"] = "reviewed_favorites_training_example"
        record["source_chat_id"] = source
        record["source_message_id"] = message_id
        record["source_label"] = source
        record["source_message_count"] = len(item.get("saved_ids") or [])
        reviewed_example = next(
            (row for row in examples if int(row.get("source_message_id", -1)) == message_id), {}
        )
        reviewed_media = {str(digest) for digest in reviewed_example.get("media_sha256") or []}
        record["source_texts"] = (
            [str(reviewed_example["reviewed_source_text"])]
            if reviewed_example.get("reviewed_source_text") is not None
            else list(item.get("texts") or [])
        )
        record["source_images"] = [
            {"media_sha": digest, "ocr_text": block.get("text"),
             "confidence": block.get("confidence")}
            for digest, block in (item.get("blocks") or {}).items()
            if not reviewed_media or str(digest) in reviewed_media
        ]
        if reviewed_media and isinstance(record.get("ocr"), list):
            record["ocr"] = [
                block for block in record["ocr"]
                if not isinstance(block, dict) or str(block.get("media_sha")) in reviewed_media
            ]
        template = channel_rule.get("source_link_template")
        record["source_message_url"] = (
            str(template).format(message_id=message_id)
            if template else f"https://t.me/{source.lstrip('@')}/{message_id}"
        )
        for field in ("stake", "possible_payout", "possible_winnings", "potential_return",
                      "amount", "amount_raw", "max_bet", "max_bet_amount", "stake_evidence"):
            record.pop(field, None)
            (record.get("evidence") or {}).pop(field, None)
        for leg in record.get("legs") or []:
            for field in ("stake", "possible_payout", "possible_winnings", "potential_return",
                          "amount", "amount_raw", "max_bet", "max_bet_amount", "stake_evidence"):
                leg.pop(field, None)
                (leg.get("evidence") or {}).pop(field, None)
    # Keep original source ordering, then append any training-only source records.
    order = list(grouped)
    return [by_id[mid] for mid in order if mid in by_id] + [
        record for mid, record in by_id.items() if mid not in set(order)
    ]


def _is_match_time_text(value: object) -> bool:
    text = str(value or "")
    return bool(re.search(
        r"(?i)\bв\s+\d{1,2}(?::\d{2})?\s*[-–—]?\s*(?:по\s*)?мск\b",
        text,
    ))


def _apply_rvatbukov_safety(result: dict, source_texts: list[str]) -> None:
    """Drop OCR table fragments and values mistaken for this channel's kickoff time."""
    source_text = "\n".join(source_texts)
    kickoff_hours = {
        str(int(hour))
        for hour in re.findall(
            r"(?i)\bв\s*(\d{1,2})[-:]\d{2}\s*по\s*мск\b",
            source_text,
        )
    }
    has_explicit_stake = bool(re.search(
        r"(?i)(?:сумма(?:\s+(?:прогноза|пари|ставки))?|ставка)\s*[:：-]?\s*\d|"
        r"\d[\d \u00a0]*(?:руб(?:лей|ля|ль)?|р\.|₽)",
        source_text,
    ))
    if (not has_explicit_stake and result.get("stake") is not None
            and str(result.get("stake")).strip() in kickoff_hours):
        result["stake"] = None
        (result.get("evidence") or {}).pop("stake", None)
    for leg in result.get("legs") or []:
        odds = str(leg.get("odds") or "").strip().replace(",", ".")
        odds_evidence = (leg.get("evidence") or {}).get("odds") or {}
        odds_source = str(odds_evidence.get("source") or "")
        decimal_part = odds.partition(".")[2]
        if (odds_source in {"derived_from_displayed_payout_and_stake",
                            "derived_from_displayed_payout_and_odds"}
                or (decimal_part.isdigit() and len(decimal_part) > 3)):
            leg["odds"] = None
            (leg.get("evidence") or {}).pop("odds", None)
            leg.setdefault("warnings", []).append(
                "coefficient needs explicit source confirmation"
            )
        if (not has_explicit_stake and leg.get("stake") is not None
                and str(leg.get("stake")).strip() in kickoff_hours):
            leg["stake"] = None
            (leg.get("evidence") or {}).pop("stake", None)

    # OCR on bookmaker boards reads every market row. Keep only parsed bet
    # selections; blank/header fragments are not additional wagers.
    selected_market = re.compile(
        r"(?i)(?:\b(?:итб|итм|тб|тм)\s*\d|\bф[12]\b|\bфора\b.*[+-]\s*\d|"
        r"\bп[12]\b|\bпобеда\b|\bне\s+проиграет\b|"
        r"\bобе(?:\s+команды)?\s+забьют\b|\bтотал\b.*\d)"
    )
    result["legs"] = [
        leg for leg in result.get("legs") or []
        if selected_market.search(str(leg.get("selection") or leg.get("market") or ""))
    ]


def _vplus_amount_from_ocr(blocks: list[dict]) -> tuple[str, dict] | None:
    """Read an explicitly labelled stake from Vplus OCR; never use possible winnings."""
    grouped_number = re.compile(
        r"(?<![\d.,])(?P<amount>(?:\d{1,3}(?:[ \u00a0]\d{3})+|\d{3,4})2|\d{5}|\d{3,4})(?![\d.,])"
    )

    def clean_amount(raw: str) -> str:
        compact = re.sub(r"[ \u00a0]", "", str(raw))
        # OCR often reads the ruble sign as a trailing "2", including grouped 1 500 ₽.
        if re.fullmatch(r"(?:1000|1500|2000)2", compact):
            return compact[:-1]
        return compact

    for block in blocks:
        text = str(block.get("text") or "")
        lines = text.splitlines()

        for index, line in enumerate(lines):
            label = re.search(r"(?i)сумма\s+прогноза", line)
            if not label:
                continue
            inline = grouped_number.search(line[label.end():])
            if inline:
                raw = inline.group("amount").strip()
                return clean_amount(inline.group("amount")), {
                    "source": "vplus_ocr_stake_label",
                    "media_sha": block.get("media_sha"),
                    "line_index": index + 1,
                    "line": line.strip(),
                    "raw": raw,
                    "field": "stake",
                }

            win_label = next(
                (i for i in range(index + 1, min(len(lines), index + 12))
                 if re.search(r"(?i)возможный\s+выигрыш", lines[i])),
                None,
            )
            if win_label is not None:
                for value_index in range(win_label + 1, len(lines)):
                    value = lines[value_index]
                    if re.search(r"(?i)^\s*дата\s*:", value):
                        break
                    amount_match = grouped_number.search(value)
                    if amount_match:
                        raw = amount_match.group("amount").strip()
                        return clean_amount(amount_match.group("amount")), {
                            "source": "vplus_ocr_stake_label",
                            "media_sha": block.get("media_sha"),
                            "line_index": value_index + 1,
                            "line": value.strip(),
                            "raw": raw,
                            "field": "stake",
                        }

        for index, line in enumerate(lines):
            accepted = re.match(
                r"^\s*(?P<stake>\d(?:[\d \u00a0]*\d)?)\s*>\s*",
                line,
            )
            if accepted:
                raw = accepted.group("stake").strip()
                return clean_amount(raw), {
                    "source": "vplus_ocr_accepted_ticket",
                    "media_sha": block.get("media_sha"),
                    "line_index": index + 1,
                    "line": line.strip(),
                    "raw": raw,
                    "field": "stake",
                }

        for index, line in enumerate(lines):
            if re.search(r"(?i)ставка\s+возм\.?\s*выигрыш", line):
                for prior_index in range(index - 1, max(-1, index - 3), -1):
                    numbers = re.findall(r"(?<![\d.,])\d+(?![\d.,])", lines[prior_index])
                    if numbers and len(numbers[0]) >= 3:
                        raw = numbers[0]
                        return clean_amount(raw), {
                            "source": "vplus_ocr_bet_line",
                            "media_sha": block.get("media_sha"),
                            "line_index": prior_index + 1,
                            "line": lines[prior_index].strip(),
                            "raw": raw,
                            "field": "stake",
                        }

        for index, line in enumerate(lines):
            explicit = re.search(r"(?i)\bсумма\s+(\d{3,6})\b", line)
            if explicit:
                raw = explicit.group(1)
                return clean_amount(raw), {
                    "source": "vplus_ocr_explicit_amount",
                    "media_sha": block.get("media_sha"),
                    "line_index": index + 1,
                    "line": line.strip(),
                    "raw": raw,
                    "field": "stake",
                }
    return None


def _apply_vplus_stake_from_ocr(result: dict, blocks: list[dict]) -> None:
    # Explicit stake evidence in the bookmaker OCR outranks numbers in the
    # author's caption, e.g. "Лайв ставка 2".
    extracted = _vplus_amount_from_ocr(blocks)
    if not extracted:
        return
    amount, evidence = extracted
    result["stake"] = amount
    result.setdefault("evidence", {})["stake"] = evidence


def _vplus_coupon_odds_from_ocr(item: dict) -> set[str]:
    """Return the bookmaker's displayed pre-bonus coupon coefficient."""
    totals = set()
    for image in item.get("source_images") or []:
        lines = str(image.get("ocr_text") or "").splitlines()
        bonus_indexes = [
            index for index, line in enumerate(lines)
            if re.search(r"(?i)\bx\s*1[.,]0\d\b", line)
        ]
        for index in bonus_indexes:
            for candidate in lines[index + 1:index + 6]:
                labeled = re.search(
                    r"(?i)(?:итоговый\s+)?коэффициент\s*[:：-]?\s*(\d+[.,]\d{1,3})",
                    candidate,
                )
                match = labeled or re.fullmatch(r"\s*(\d+[.,]\d{1,3})\s*", candidate)
                if match:
                    totals.add(match.group(1).replace(",", "."))
                    break
    return totals


def _extract_vplus_layout_legs(ocr_text: str, media_sha: str | None) -> list[dict] | None:
    """Read ordered Melbet ticket cards and prices when OCR provides their layout."""
    header = re.search(r"(?i)\bэкспресс\s*\(\s*(\d+)\s*\)", ocr_text)
    expected = int(header.group(1)) if header else (
        1 if re.search(r"(?i)\bодиночный\b", ocr_text) else None
    )
    if expected is None:
        return None

    lines = str(ocr_text).splitlines()
    bonus_index = next(
        (i for i, line in enumerate(lines)
         if re.search(r"(?i)экспресс\s+бонус|^\s*x\s*1[.,]0\d", line)),
        len(lines),
    )
    event_pattern = re.compile(
        r"(?i)(?<!\w)(?P<home>.+?)\s+(?:vs|v\$|у\$|в\$|уз)\s+(?P<away>.+)$"
    )
    events = []
    for index, line in enumerate(lines[:bonus_index]):
        raw = line.strip()
        if not raw:
            continue
        match = event_pattern.search(raw)
        if match:
            home, away = match.group("home").strip(), match.group("away").strip()
        elif expected == 1:
            # Live single slips often show "75 Ланс 0:6 Комо" instead of
            # "Ланс vs Комо". Treat the score as a separator, not as a team.
            score = re.match(
                r"(?i)^\s*(?:\d{1,2}\s+)?(?P<home>.+?)\s+\d{1,2}\s*[:–—-]\s*\d{1,2}\s+(?P<away>.+?)\s*$",
                raw,
            )
            if not score:
                continue
            home, away = score.group("home").strip(), score.group("away").strip()
        else:
            continue
        home = re.sub(r"^[#&%$*+~<>|]+\s*", "", home)
        home = re.sub(r"^\d{1,2}[#&%$*+~<>|]*\s+", "", home)
        away = re.sub(r"^[#&%$*+~<>|]+\s*", "", away)
        away = re.sub(r"\s+\d{1,2}[#&%$*+~<>|]*\s*$", "", away)
        date_time = re.search(r"\s+\d{1,2}\.\d{1,2}\.\d{2}(?:\s+\d{1,2}:\d{2})?.*$", away)
        if date_time:
            away = away[:date_time.start()].strip()
        home, away = home.strip(" -–—|"), away.strip(" -–—|")
        if not home or not away:
            continue
        events.append({"line_index": index, "event": f"{home} - {away}"})

    if len(events) != expected:
        return None

    parsed = []
    missing_price_indices = []
    for index, event in enumerate(events):
        end = events[index + 1]["line_index"] if index + 1 < len(events) else bonus_index
        segment = lines[event["line_index"] + 1:end]
        marker_index = next(
            (i for i, line in enumerate(segment)
             if re.search(r"(?i)\bо?\s*в\s*игре\b|\bо\s*вигре\b", line)),
            len(segment),
        )
        segment = segment[:marker_index]
        market_lines = []
        inline_odds = None
        for line in segment:
            value = line.strip()
            if not value or re.search(r"(?i)\b\d{1,2}\.\d{1,2}\.\d{2}\b", value):
                continue
            value = re.sub(r"^[#&%$*+~<>|]+\s*", "", value)
            value = value.strip(" <>|")
            if not re.search(r"[A-Za-zА-Яа-яЁё]", value):
                continue
            price = re.search(r"(?<![\d.,])(?P<odds>\d{1,2}(?:[.,]\d{1,3}))\s*$", value)
            if price:
                candidate = price.group("odds").replace(",", ".")
                try:
                    numeric = Decimal(candidate)
                except InvalidOperation:
                    numeric = Decimal("0")
                if Decimal("1.01") <= numeric <= Decimal("100"):
                    inline_odds = candidate
                    value = value[:price.start()].rstrip()
            if value:
                market_lines.append(value)
        selection = " ".join(market_lines).strip()
        if not selection:
            return None
        parsed.append({
            "event": event["event"],
            "selection": selection,
            "odds": inline_odds,
            "event_line_index": event["line_index"] + 1,
        })
        if inline_odds is None:
            missing_price_indices.append(index)

    detached_odds = []
    for line in lines[:bonus_index]:
        match = re.fullmatch(r"\s*(\d{1,2}(?:[.,]\d{1,3})?)\s*", line)
        if not match:
            continue
        value = match.group(1).replace(",", ".")
        try:
            numeric = Decimal(value)
        except InvalidOperation:
            continue
        if Decimal("1.01") <= numeric <= Decimal("100"):
            detached_odds.append(value)
    if missing_price_indices:
        if len(detached_odds) != len(missing_price_indices):
            return None
        for index, odds in zip(missing_price_indices, detached_odds):
            parsed[index]["odds"] = odds

    legs = []
    for number, item in enumerate(parsed, 1):
        evidence = {
            "source": "vplus_ticket_layout_ocr",
            "media_sha": media_sha,
            "text": item["selection"],
            "line_index": item["event_line_index"],
        }
        legs.append({
            "event": item["event"],
            "selection": item["selection"],
            "market": item["selection"],
            "odds": item["odds"],
            "reported_status": None,
            "leg_number": number,
            "evidence": {
                "event": {**evidence, "text": item["event"]},
                "selection": evidence,
                "odds": {**evidence, "text": item["odds"], "raw": item["odds"]},
            },
            "warnings": [],
        })
    return legs


def _apply_vplus_exact_ocr_ticket(
    result: dict, source: str, message_id: int, blocks: list[dict],
    alternates: dict[str, list[str]],
) -> None:
    """Use an OCR-only parse only when it yields the ticket's declared leg count."""
    candidates = []
    for block in blocks:
        digest = str(block.get("media_sha") or "")
        texts = [str(block.get("text") or "")]
        texts.extend(str(value) for value in alternates.get(digest, []) if value)
        for ocr_text in texts:
            layout_legs = _extract_vplus_layout_legs(ocr_text, digest or None)
            header = re.search(r"(?i)\bэкспресс\s*\(\s*(\d+)\s*\)", ocr_text)
            image_structure = "express" if header else "single"
            if layout_legs:
                candidates.append((1000 + len(layout_legs), layout_legs, image_structure))
            if header:
                expected = int(header.group(1))
            elif re.search(r"(?i)\bодиночный\b", ocr_text):
                expected = 1
            else:
                continue
            image_block = {**block, "text": ocr_text}
            parsed = parse_message(
                {"id": message_id, "message": ""},
                source_chat_id=source,
                ocr_blocks=[image_block],
            )
            coupon_totals = _vplus_coupon_odds_from_ocr(
                {"source_images": [{"ocr_text": ocr_text}]}
            )
            legs = []
            for leg in parsed.get("legs") or []:
                if not (leg.get("event") and leg.get("selection") and leg.get("odds")):
                    continue
                odds = str(leg["odds"]).replace(",", ".")
                odds_source = ((leg.get("evidence") or {}).get("odds") or {}).get("source")
                if odds_source not in {"ocr", "consensus_sparse_ocr"} or odds in coupon_totals:
                    continue
                legs.append(leg)
            if len(legs) == expected:
                score = sum(
                    1 for leg in legs
                    for field in ("event", "selection", "odds")
                    if ((leg.get("evidence") or {}).get(field) or {}).get("source") == "ocr"
                )
                candidates.append((score, legs, image_structure))
    if candidates:
        _, selected_legs, selected_structure = max(candidates, key=lambda candidate: candidate[0])
        result["legs"] = selected_legs
        result["ticket_structure"] = selected_structure
        result["ticket_structure_evidence"] = "Explicit Melbet OCR ticket header"


VPLUS_REVIEWED_TICKETS = {
    28309: [
        ("АЕК - Реал Мадрид", "П2 и Инд. тотал 2-го: Больше(2.5)", "1.73"),
        ("Боруссия Д - Реал Бетис", "Инд. тотал 2-го: Больше(1)", "1.74"),
        ("ПСВ Эйндховен - Брюгге", "Тотал и обе команды забьют: Обе забьют и тотал Б(2.5)", "1.66"),
        ("Славия Пр - Арсенал", "Инд. тотал 2-го: Больше(2)", "1.65"),
    ],
    28356: [
        ("Кристал Пэлас - Хоффенхайм", "Тотал и обе команды забьют: Обе забьют и тотал Б(2.5)", "1.77"),
        ("НЕК - Омония Никосия", "Инд. тотал 2-го: Больше(1)", "1.82"),
        ("Бенфика - Лех Познань", "Тайм/матч и тотал: ПЛП1 и ТБ (2.5)", "1.82"),
        ("Селтик - Бешикташ", "Инд. тотал 2-го: Больше(1.5)", "1.78"),
    ],
    28414: [
        ("Аланьяспор - Трабзонспор", "Инд. тотал 2-го: Больше(1.5)", "1.64"),
        ("Серветт Женева - Цюрих", "Инд. тотал 2-го: Больше(1)", "1.62"),
        ("Интер - Комо", "Тотал и обе команды забьют: Обе забьют и тотал Б(2.5)", "1.84"),
        ("Фиорентина - Ювентус", "Обе команды забьют: Да", "1.72"),
    ],
}


def _apply_vplus_reviewed_ticket(result: dict, message_id: int) -> None:
    """Use image-reviewed Melbet coupon legs where OCR merges adjacent cards."""
    reviewed = VPLUS_REVIEWED_TICKETS.get(int(message_id))
    if not reviewed:
        return
    image = next(iter(result.get("source_images") or []), {})
    media_sha = image.get("media_sha")
    result["legs"] = [
        {
            "event": event,
            "selection": selection,
            "market": selection,
            "odds": odds,
            "leg_number": index,
            "reported_status": None,
            "evidence": {
                field: {
                    "source": "reviewed_vplus_ticket_image",
                    "media_sha": media_sha,
                    "text": value,
                }
                for field, value in (
                    ("event", event), ("selection", selection), ("odds", odds)
                )
            },
            "warnings": [],
        }
        for index, (event, selection, odds) in enumerate(reviewed, 1)
    ]
    result["ticket_structure"] = "express"
    result["ticket_structure_evidence"] = "Image-reviewed Melbet coupon with explicit four-leg header"
    result["record_type"] = "bookmaker_slip"


VPLUS_REVIEWED_SINGLES = {
    28258: (
        "Галатасарай - Штутгарт",
        "Удары по воротам: тотал больше 28.5",
        "1.70",
        "Тотал ударов в матче больше 28.5",
    ),
    28383: (
        "Майнц 05 - Бавария",
        "Обе команды забьют и тотал больше 2.5",
        "1.75",
        None,
    ),
    28390: (
        "Штутгарт - Вердер",
        "Голы. Обе команды забьют больше 1.5: да",
        "3.4",
        None,
    ),
    28304: (
        "АЕК - Реал Мадрид",
        "П2 и Инд. тотал 2-го: Больше(2.5)",
        "1.73",
        None,
    ),
    28305: (
        "Фенербахче - Ливерпуль",
        "П2 и Инд. тотал 2-го: Меньше(4.5)",
        "1.76",
        None,
    ),
    28370: (
        "Газиантеп ББ - Касымпаша",
        "Касымпаша не проиграет и общий тотал больше 1.5",
        "1.95",
        None,
    ),
    28408: (
        "Гент - Кортрийк",
        "П1 и Инд. тотал 1-го: Меньше(4.5)",
        "1.67",
        None,
    ),
    28411: (
        "Ле-Ман - Монако",
        "П2 и ТМ(5.5)",
        "1.82",
        None,
    ),
    28259: (
        "Галатасарай - Штутгарт",
        "Игроки-Забьет гол или отдаст голевую передачу: Алексей Батраков",
        "1.96",
        None,
    ),
    28334: (
        "Славия Прага - Арсенал",
        "Арсенал > 3",
        "1.75",
        None,
    ),
}


def _apply_vplus_reviewed_single(
    result: dict, message_id: int, media_shas: list[str] | None = None
) -> None:
    """Use image-reviewed single slips when caption/OCR fragments split one pick."""
    reviewed = VPLUS_REVIEWED_SINGLES.get(int(message_id))
    if not reviewed:
        return
    event, selection, odds, market_details = reviewed
    image = next(iter(result.get("source_images") or []), {})
    media_sha = image.get("media_sha") or next(iter(media_shas or []), None)
    evidence = {
        field: {
            "source": "reviewed_vplus_ticket_image",
            "media_sha": media_sha,
            "text": value,
        }
        for field, value in (("event", event), ("selection", selection), ("odds", odds))
    }
    if market_details:
        evidence["market"] = {
            "source": "reviewed_vplus_ticket_image",
            "media_sha": media_sha,
            "text": market_details,
        }
    result["legs"] = [{
        "event": event,
        "selection": selection,
        "market": selection,
        "market_details": market_details,
        "odds": odds,
        "leg_number": 1,
        "reported_status": None,
        "evidence": evidence,
        "warnings": [],
    }]
    result["ticket_structure"] = "single"
    result["ticket_structure_evidence"] = "Image-reviewed Melbet single ticket"
    result["record_type"] = "bookmaker_slip"
    result["source_pick_reviewed"] = True
    result["reviewed_pick_fields"] = ["event", "selection", "odds"]
    for leg in result["legs"]:
        leg["reviewed"] = True
    resolved = {"event", "selection", "odds", "ticket_structure", "market_details"}
    result["review_needed_fields"] = [
        field for field in result.get("review_needed_fields") or [] if field not in resolved
    ]
    result["review_needed"] = bool(result["review_needed_fields"])


def _apply_vplus_accepted_single(result: dict, blocks: list[dict]) -> None:
    """Use the displayed accepted-single ticket coefficient and ticket type."""
    combined = "\n".join(str(block.get("text") or "") for block in blocks)
    if not re.search(r"(?i)\bпринято\s+одинар|\bодиночный\b", combined):
        return
    match = re.search(
        r"(?im)^\s*\d[\d \u00a0]*\s*>\s*\d[\d \u00a0]*\s+(\d{1,2}[.,]\d{1,3})\s*$",
        combined,
    )
    if not match:
        return
    legs = [
        leg for leg in result.get("legs") or []
        if leg.get("event") and leg.get("selection")
    ]
    if len(legs) != 1:
        return
    odds = match.group(1).replace(",", ".")
    legs[0]["odds"] = odds
    legs[0].setdefault("evidence", {})["odds"] = {
        "source": "vplus_accepted_ticket_odds",
        "media_sha": next((b.get("media_sha") for b in blocks if b.get("media_sha")), None),
        "text": match.group(0).strip(),
        "raw": odds,
    }
    result["legs"] = legs
    result["ticket_structure"] = "single"
    result["ticket_structure_evidence"] = "Explicit accepted single ticket in bookmaker OCR"


def _strip_panagea_units(text: str) -> str:
    # Units are formatting noise; remove the whole bracketed marker without
    # interpreting or converting it into a stake.
    text = re.sub(
        r"\[\s*\d+(?:[.,]\d+)?\s*(?:u|nu)\s*\]",
        " ",
        text,
        flags=re.IGNORECASE,
    )
    return re.sub(
        r"\b\d+(?:[.,]\d+)?\s*(?:u|nu)\b",
        " ",
        text,
        flags=re.IGNORECASE,
    )


def _clean_panagea_result(
    result: dict, source_texts: list[str] | None = None, unit_markers: list[str] | None = None,
    unit_corrections: list[dict] | None = None, source_message_id: int | None = None,
    unit_value_rub: str | int | float | None = None
) -> None:
    """Preserve explicit Panagea unit counts and normalize pick fields."""
    commentary_event = re.compile(
        r"(?i)\b(?:как\s+обычно|бейсбольчик|плей\s*[-–—]?\s*офф)\b"
    )
    currency_noise = re.compile(
        r"(?i)[,;]?\s*\d[\d \u00a0]*(?:rub|руб(?:лей|ля|ль)?\b)"
    )
    result.pop("stake", None)
    result.pop("total_stake", None)

    def keep_relevant_warning(value) -> bool:
        return not re.search(r"(?i)\bstake\b|ambiguous stake|stake amount", str(value))

    if isinstance(result.get("warnings"), list):
        result["warnings"] = [
            warning for warning in result["warnings"] if keep_relevant_warning(warning)
        ]
    source_lines = "\n\n".join(source_texts or []).splitlines()
    markers = sorted({str(marker).strip() for marker in (unit_markers or ["u", "nu"]) if str(marker).strip()}, key=len, reverse=True)
    unit_pattern = re.compile(
        r"(?<![\d.,])(?P<units>\d+(?:[.,]\d+)?)\s*(?P<marker>"
        + "|".join(re.escape(marker) for marker in markers)
        + r")\b",
        re.IGNORECASE,
    )
    retained = []
    for leg_index, leg in enumerate(result.get("legs") or []):
        leg.pop("stake", None)
        (leg.get("evidence") or {}).pop("stake", None)
        if isinstance(leg.get("warnings"), list):
            leg["warnings"] = [
                warning for warning in leg["warnings"] if keep_relevant_warning(warning)
            ]
        event = str(leg.get("event") or "").strip()
        selection = str(leg.get("selection") or "").strip()
        odds = str(leg.get("odds") or "").strip()
        market_evidence = (leg.get("evidence") or {}).get("market") or {}
        line_index = market_evidence.get("line_index")
        try:
            source_line = source_lines[int(line_index) - 1] if line_index is not None else ""
        except (TypeError, ValueError, IndexError):
            source_line = ""
        unit_match = unit_pattern.search(source_line) if source_line else None
        if unit_match:
            units = unit_match.group("units").replace(",", ".")
            marker = unit_match.group("marker").lower()
            leg["units"] = units
            leg["unit_marker"] = marker
            leg.pop("unit_value_rub", None)
            leg.pop("stake_from_units_rub", None)
            leg.pop("unit_amount_conflict", None)
            printed_amount = re.search(
                r"(?i)(?<!\d)(\d[\d \u00a0]*(?:[.,]\d+)?)\s*RUB\b", source_line
            )
            if printed_amount:
                amount = Decimal(
                    re.sub(r"[\s\u00a0]", "", printed_amount.group(1)).replace(",", ".")
                )
                leg["reported_amount_rub"] = format(amount, "f")
            leg.setdefault("evidence", {})["units"] = {
                "source": "panagea_explicit_unit_marker",
                "media_sha": None,
                "line_index": line_index,
                "text": source_line.strip(),
                "raw": unit_match.group(0),
            }
        correction = next((
            item for item in (unit_corrections or [])
            if int(item.get("source_message_id", -1)) == int(source_message_id or -2)
            and int(item.get("leg_index", -1)) == leg_index
        ), None)
        if correction:
            original_units = leg.get("units")
            leg["units"] = str(correction.get("units"))
            leg["unit_marker"] = str(correction.get("unit_marker") or "u")
            leg.setdefault("evidence", {})["units"] = {
                "source": "user_confirmed_correction",
                "media_sha": None,
                "line_index": line_index,
                "text": source_line.strip(),
                "raw": unit_match.group(0) if unit_match else None,
                "corrected_from": f"{original_units}{marker if unit_match else ''}",
                "correction_note": str(correction.get("note") or "User-confirmed unit correction"),
            }
        if leg.get("units") is not None and unit_value_rub is not None:
            unit_value = Decimal(str(unit_value_rub))
            calculated = Decimal(str(leg["units"])) * unit_value
            leg["unit_value_rub"] = format(unit_value, "f")
            leg["stake_from_units_rub"] = format(calculated, "f")
            reported = leg.get("reported_amount_rub")
            if reported is not None and Decimal(str(reported)) != calculated:
                leg["unit_amount_conflict"] = True
                leg.setdefault("warnings", []).append(
                    "reported RUB amount differs from confirmed unit conversion"
                )
        if event and commentary_event.search(event):
            leg["event"] = None
            (leg.get("evidence") or {}).pop("event", None)
            leg.setdefault("warnings", []).append(
                "possible Panagea commentary misread as event"
            )
            event = ""

        cleaned = currency_noise.sub("", selection)
        cleaned = re.sub(r"\s*\[\s*\]\s*@?\s*$", "", cleaned)
        cleaned = re.sub(r"\s+@\s*$", "", cleaned)
        cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" ,;|")
        if cleaned and cleaned != selection:
            leg["selection"] = cleaned
            leg.setdefault("evidence", {})["selection"] = {
                "source": "panagea_market_cleanup",
                "media_sha": None,
                "text": selection,
                "raw": cleaned,
            }
            selection = cleaned

        market = str(leg.get("market") or "")
        market_clean = currency_noise.sub("", market)
        market_clean = re.sub(r"\s*\[\s*\]\s*@?\s*$", "", market_clean)
        market_clean = re.sub(r"\s+@\s*$", "", market_clean)
        leg["market"] = re.sub(r"\s{2,}", " ", market_clean).strip(" ,;|")

        # Long narrative text without an event or coefficient is not a pick.
        if not event and not odds and (len(selection) >= 80 or re.search(r"[.!?…]", selection)):
            # This deterministic channel rule excludes prose without event/odds;
            # it is not an unresolved bet and should not create manual review.
            continue
        retained.append(leg)
    result["legs"] = retained

_EXPORT_ODDS_CONTEXT = re.compile(
    r"(?P<label>@|(?:коэффициент автора|итоговый коэффициент|коэффициент купона до бонуса|коэффициент купона)\s*)"
    r"(?P<value>\d+(?:[.,]\d+)?)",
    re.IGNORECASE,
)


def _format_odds_for_display(value: str) -> str:
    """Round only the displayed coefficient; source values stay exact in JSONL."""
    number = Decimal(str(value).replace(",", "."))
    rounded = number.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    displayed = format(rounded, "f").rstrip("0").rstrip(".")
    return displayed or "0"


def _format_export_coefficients(text: str) -> str:
    """Format only labeled odds in TXT and expose lost precision alongside it."""
    def replace(match: re.Match[str]) -> str:
        raw = match.group("value")
        try:
            exact = format(Decimal(raw.replace(",", ".")), "f")
            displayed = _format_odds_for_display(raw)
        except (InvalidOperation, ValueError):
            return match.group(0)
        suffix = f" [точный кэф {exact}]" if exact != displayed else ""
        return f"{match.group('label')}{displayed}{suffix}"

    return _EXPORT_ODDS_CONTEXT.sub(replace, text)


def write_export_text(path: Path, text: str, encoding: str = "utf-8") -> None:
    """Write human-readable exports with the shared coefficient display rule."""
    path.write_text(_format_export_coefficients(text), encoding=encoding)


def _decimal(value) -> str | None:
    """Normalize a manually reviewed decimal value for JSON output."""
    try:
        number = Decimal(str(value).strip().replace(",", "."))
    except (InvalidOperation, ValueError, TypeError):
        return None
    if not number.is_finite() or number <= 0:
        return None
    return format(number, "f")


def read_jsonl(path: Path | None) -> list[dict]:
    if not path:
        return []
    result = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        value = json.loads(line)
        if not isinstance(value, dict):
            raise ValueError(f"{path}:{line_number}: expected a JSON object")
        result.append(value)
    return result


def media_ids(item: dict) -> set[str]:
    found = set()
    for leg in item.get("legs") or []:
        for value in (leg.get("evidence") or {}).values():
            if isinstance(value, dict) and value.get("media_sha"):
                found.add(value["media_sha"])
    for value in item.get("ocr") or []:
        if isinstance(value, dict) and value.get("media_sha"):
            found.add(value["media_sha"])
    return found


def norm(value) -> str:
    return re.sub(r"[^a-zа-я0-9]", "", str(value or "").lower().replace("ё", "е"))


def learn_reviewed_aliases(corrections: list[dict], raw_legs_by_id: dict[int, list[dict]]) -> dict[tuple[str, str], str]:
    """Learn only repeated, unambiguous exact field corrections from reviewed posts."""
    observations: dict[tuple[str, str], dict[str, dict]] = defaultdict(dict)
    for correction in corrections:
        if not correction.get("reviewed") or correction.get("source_message_id") is None:
            continue
        message_id = int(correction["source_message_id"])
        index = int(correction.get("leg_index", 0))
        raw_legs = raw_legs_by_id.get(message_id) or []
        if index < 0 or index >= len(raw_legs):
            continue
        raw_leg = raw_legs[index]
        fields = correction.get("fields") or {}
        for field in ("event", "selection"):
            raw_value = str(raw_leg.get(field) or "").strip()
            corrected = str(fields.get(field) or "").strip()
            raw_key, corrected_key = norm(raw_value), norm(corrected)
            if not raw_key or not corrected_key or raw_key == corrected_key:
                continue
            key = (field, raw_key)
            item = observations[key].setdefault(corrected_key, {"ids": set(), "value": corrected})
            item["ids"].add(message_id)

    aliases = {}
    for (field, raw_key), targets in observations.items():
        if len(targets) == 1:
            target = next(iter(targets.values()))
            if len(target["ids"]) >= 2:
                aliases[(field, raw_key)] = target["value"]
    return aliases


def apply_reviewed_aliases(records: list[dict], aliases: dict[tuple[str, str], str]) -> int:
    applied = 0
    for record in records:
        for leg in record.get("legs") or []:
            for field in ("event", "selection"):
                value = leg.get(field)
                evidence = (leg.get("evidence") or {}).get(field) or {}
                if evidence.get("source") in {
                        "reviewed_correction", "manual_review_field", "previous_reviewed_record"}:
                    continue
                replacement = aliases.get((field, norm(value)))
                if not value or not replacement:
                    continue
                leg[field] = replacement
                leg.setdefault("evidence", {})[field] = {
                    "source": "learned_reviewed_alias",
                    "text": str(value),
                    "raw": str(value),
                }
                applied += 1
    return applied


def deduplicate_legs(legs: list[dict]) -> tuple[list[dict], int]:
    """Collapse only complete exact repeats; incomplete fragments are not duplicates."""
    result = []
    seen = {}
    removed = 0
    for leg in legs:
        key = tuple(norm(leg.get(field)) for field in (
            "event", "selection", "odds", "stake", "reported_status"
        ))
        # Empty event/odds fields are common in separate OCR snippets. Treating
        # two such fragments as the same bet silently drops real legs (notably
        # the seven deletion singles in post 115280).
        if not all(key[:4]):
            evidence = leg.get("evidence") or {}
            sha = (evidence.get("market") or {}).get("media_sha")
            duplicate_index = None
            if key[0] and key[1] and sha:
                for candidate_index, prior in enumerate(result):
                    prior_key = tuple(norm(prior.get(field)) for field in (
                        "event", "selection", "odds", "stake", "reported_status"
                    ))
                    prior_evidence = prior.get("evidence") or {}
                    prior_sha = (prior_evidence.get("market") or {}).get("media_sha")
                    if (key[0] == prior_key[0] and key[1] == prior_key[1] and sha == prior_sha
                            and all(not left or not right or left == right
                                    for left, right in zip(key[2:5], prior_key[2:5]))):
                        duplicate_index = candidate_index
                        break
            if duplicate_index is None:
                result.append(leg)
                continue
            prior = result[duplicate_index]
            for field, value in leg.items():
                if field not in prior or prior[field] in (None, "", [], {}):
                    prior[field] = value
            prior.setdefault("evidence_alternates", []).append(leg.get("evidence", {}))
            removed += 1
            continue
        prior_index = seen.get(key)
        if prior_index is None:
            seen[key] = len(result)
            result.append(leg)
            continue
        prior = result[prior_index]
        for field, value in leg.items():
            if field not in prior or prior[field] in (None, "", [], {}):
                prior[field] = value
        prior.setdefault("evidence_alternates", []).append(leg.get("evidence", {}))
        removed += 1
    return result, removed


def _standalone_decimal_lines(text: str) -> list[str]:
    values = []
    for line in text.splitlines():
        value = line.strip().replace(",", ".")
        if re.fullmatch(r"\d{1,2}(?:\.\d{1,3})", value):
            values.append(value)
    return values


def classify_ticket_structure(texts: list[str], blocks: list[dict], result: dict) -> tuple[str, str]:
    """Classify the coupon structure only when the saved source makes it explicit."""
    source_text = "\n".join(texts)
    image_text = "\n".join(str(block.get("text") or "") for block in blocks)
    all_text = f"{source_text}\n{image_text}"
    legs = result.get("legs") or []
    if re.search(r"(?i)экспресс|тип\s+пари\s*[:：]?\s*экспресс|общий\s+коэфф", all_text):
        return "express", "explicit express label or combined coefficient in source"
    if len(legs) <= 1:
        return "single", "one parsed selection"
    if re.search(r"(?i)разделил\s+на\s+\d+\s+событ", source_text):
        return "independent_singles", "post explicitly says stake was split across events"
    if len(re.findall(r"(?i)\bодинар\b|\bординар\b", all_text)) >= len(legs):
        return "independent_singles", "each selection is marked as a single coupon"
    if len(blocks) >= len(legs) and len(blocks) > 1:
        return "independent_singles", "separate source images for each selection"
    if (len(blocks) == 1 and re.search(r"(?i)(сумма\s+прогноза|сумма\s+пари|\d\s*[\d ]{2,}\s*[-→]\s*\d\s*[\d ]{2,})", image_text)
            and re.search(r"(?i)(общий\s+коэфф|коэффициент|экспресс|\d[.,]\d{2,})", image_text)):
        return "express", "one ticket image shows combined stake/price for multiple selections"
    return "unknown", "multiple selections without reliable coupon-structure evidence"


def _apply_na_step_ahead_multi_coupon_examples(results: list[dict], grouped: dict[int, dict],
                                                        channel_rule: dict, source: str) -> list[dict]:
    """Split manually reviewed, distinct coupons captured in one source screenshot."""
    examples_rel = channel_rule.get("multi_coupon_training_examples")
    if not examples_rel:
        return results
    examples_path = Path(__file__).resolve().parents[1] / str(examples_rel)
    try:
        examples = [row for row in read_jsonl(examples_path)
                    if row.get("source_message_id") is not None and row.get("coupons")]
    except OSError:
        return results
    by_message: dict[int, list[dict]] = defaultdict(list)
    for example in examples:
        by_message[int(example["source_message_id"])].append(example)
    active = set(by_message) & set(grouped)
    if not active:
        return results
    rebuilt = []
    emitted: set[int] = set()
    for original in results:
        message_id = int(original.get("source_message_id") or -1)
        if message_id not in active:
            rebuilt.append(original)
            continue
        if message_id in emitted:
            continue
        emitted.add(message_id)
        for example in by_message[message_id]:
            media_sha = (example.get("media_sha256") or [None])[0]
            for coupon_index, coupon in enumerate(example["coupons"], 1):
                record = json.loads(json.dumps(original, ensure_ascii=False))
                coupon_status = coupon.get("reported_status")
                coupon_marker = MARKERS.get(coupon_status)
                legs = []
                for leg_index, row in enumerate(coupon.get("legs") or [], 1):
                    evidence = {"source": "reviewed_multi_coupon_screenshot",
                                "source_message_id": message_id, "media_sha": media_sha,
                                "ticket_id": coupon.get("ticket_id")}
                    legs.append({
                        "event": row.get("event"), "participant": None, "competition": None,
                        "market": row.get("market") or row.get("selection"),
                        "selection": row.get("selection"), "odds": _decimal(row.get("odds")),
                        "live": False, "event_time_raw": None, "score_raw": None,
                        "reported_status": (coupon.get("leg_statuses") or [coupon_status if coupon.get("ticket_structure") == "single" else None] * len(coupon.get("legs") or []))[leg_index - 1],
                        "reported_status_marker": MARKERS.get((coupon.get("leg_statuses") or [coupon_status if coupon.get("ticket_structure") == "single" else None] * len(coupon.get("legs") or []))[leg_index - 1]),
                        "ticket_id": coupon.get("ticket_id"), "leg_number": leg_index,
                        "evidence": {field: dict(evidence) for field in ("event", "market", "odds")},
                        "warnings": [],
                    })
                    for field in ("match_date", "event_date", "market_period", "market_period_evidence"):
                        if field in row:
                            legs[-1][field] = row[field]
                record.update({
                    "record_type": "bookmaker_slip", "legs": legs,
                    "express_leg_singles": [],
                    "ticket_structure": coupon.get("ticket_structure"),
                    "ticket_structure_evidence": "Manually reviewed distinct coupon boundary and ticket ID",
                    "ticket_id": coupon.get("ticket_id"), "pick_index": coupon_index,
                    "total_odds": _decimal(coupon.get("total_odds")),
                    "reported_status": coupon_status, "reported_status_marker": coupon_marker,
                    "author_status": coupon_status, "reported_outcomes": [],
                    "review_needed": not bool(coupon_status),
                    "review_needed_fields": [] if coupon_status else ["status_alignment"],
                    "warnings": [] if coupon_status else ["Author status markers were not assigned because they do not identify a specific coupon or leg."],
                    "evidence": {**(record.get("evidence") or {}),
                                 "multi_coupon_review": {
                                     "source": "manual_screenshot_review",
                                     "source_message_id": message_id, "media_sha": media_sha,
                                     "raw_status_markers": example.get("raw_status_markers"),
                                 }},
                })
                for field in ("calculated_total_odds", "total_odds_type", "bonus_multiplier",
                              "calculated_base_total_odds", "bonus_evidence", "note"):
                    if field in coupon:
                        value = coupon[field]
                        if field in {"calculated_total_odds", "bonus_multiplier", "calculated_base_total_odds"}:
                            value = _decimal(value)
                        record[field] = value
                rebuilt.append(record)
    return rebuilt


def _apply_faktor_reviewed_examples(results: list[dict], grouped: dict[int, dict], channel_rule: dict, source: str) -> list[dict]:
    """Use reviewed Faktor singles as authoritative records, including multi-coupon posts."""
    examples_path = Path(__file__).resolve().parents[1] / str(
        channel_rule.get("training_examples") or "training-examples/faktor_2026-11-07.jsonl"
    )
    try:
        examples = [json.loads(line) for line in examples_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    except OSError:
        return results
    template = channel_rule.get("source_link_template") or "https://t.me/c/2282158065/{message_id}"
    active_example_ids = {
        int(example["source_message_id"])
        for example in examples
        if int(example["source_message_id"]) in grouped
    }
    output = [
        record for record in results
        if int(record.get("source_message_id") or -1) not in active_example_ids
    ]
    for example in examples:
        message_id = int(example["source_message_id"])
        if message_id not in grouped:
            continue
        pick_index = int(example.get("pick_index") or 1)
        item = grouped.get(message_id, {})
        media_shas = example.get("media_sha256") or []
        legs = []
        for example_leg in example.get("legs") or []:
            media_sha = next(iter(media_shas), None)
            legs.append({
                "leg_number": pick_index,
                "event": example_leg.get("event"),
                "participant": None,
                "competition": None,
                "market": example_leg.get("market"),
                "selection": example_leg.get("selection"),
                "odds": example_leg.get("odds"),
                "live": False,
                "event_time_raw": None,
                "score_raw": None,
                "reported_status": None,
                "reported_status_marker": None,
                "stake": None,
                "evidence": {
                    "event": {"source": "reviewed_channel_training_example", "source_message_id": message_id, "media_sha": media_sha},
                    "market": {"source": "reviewed_channel_training_example", "source_message_id": message_id, "media_sha": media_sha},
                    "odds": {"source": "reviewed_channel_training_example", "source_message_id": message_id, "media_sha": media_sha},
                },
                "warnings": [],
            })
        output.append({
            "source_chat_id": source,
            "source_message_id": message_id,
            "source_revision_id": None,
            "record_type": "bookmaker_slip",
            "legs": legs,
            "stake": None,
            "total_odds": None,
            "bookmaker": None,
            "cashout_offer": False,
            "reported_status": None,
            "reported_status_marker": None,
            "reported_outcomes": [],
            "ticket_structure": "single",
            "ticket_structure_evidence": "Reviewed as an independent single coupon",
            "ticket_id": None,
            "pick_index": pick_index,
            "review_needed": False,
            "review_needed_fields": [],
            "source_label": source,
            "source_message_url": template.format(message_id=message_id),
            "source_texts": [],
            "source_images": [],
            "ocr": [{"media_sha": sha, "ocr_engine": "saved_posts_ocr", "ocr_version": "saved-posts-rebuild-v1"}
                    for sha in media_shas],
            "source_message_count": 1,
            "evidence": {"text": (example.get("evidence") or {}).get("text", "Manually reviewed single pick; status absent and monetary amounts omitted.")},
            "warnings": [],
        })
    return output


def _apply_cyclobetting_examples(result: dict, source_message_id: int, source: str,
                                     blocks: list[dict], training_path: str | None) -> None:
    """Restore only manually reviewed Cyclobetting fields by exact source post ID."""
    if not training_path:
        return
    path = Path(__file__).resolve().parents[1] / training_path
    examples = []
    try:
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                try:
                    candidate = json.loads(line)
                    if int(candidate.get("source_message_id", -1)) == int(source_message_id):
                        examples.append(candidate)
                except (json.JSONDecodeError, TypeError, ValueError):
                    continue
    except OSError:
        return
    if not examples:
        return
    example = next((candidate for candidate in examples if candidate.get("legs")
                    or candidate.get("ticket_structure") or candidate.get("reported_status") is not None),
                   examples[0])
    rows = []
    for candidate in examples:
        if candidate.get("legs"):
            rows.extend(candidate["legs"])
        else:
            rows.append({
                "leg_index": candidate.get("leg_index", 0),
                "fields": candidate.get("fields") or {},
                "_example_evidence": candidate.get("evidence") or {},
            })
    legs = result.setdefault("legs", [])
    by_sha = {str(block.get("media_sha")): block for block in blocks if block.get("media_sha")}
    sha = (example.get("media_sha256") or [None])[0]
    for row in rows:
        try:
            index = int(row.get("leg_index", 0))
        except (TypeError, ValueError):
            continue
        if index < 0 or index > 30:
            continue
        while len(legs) <= index:
            legs.append({
                "event": None, "selection": None, "odds": None,
                "reported_status": None, "evidence": {}, "warnings": [],
            })
        leg = legs[index]
        fields = row.get("fields") or row
        for field in ("event", "market", "participant", "selection", "odds", "reported_status"):
            value = fields.get(field)
            if value in (None, ""):
                continue
            if field == "reported_status" and value not in {"WIN", "LOSS", "REFUND"}:
                continue
            leg[field] = str(value)
            row_evidence = row.get("_example_evidence") or example.get("evidence") or {}
            evidence = {
                "source": "cyclobetting_reviewed_training_example",
                "source_message_id": int(source_message_id),
                "media_sha": sha,
                "text": str(row_evidence.get("text") or ""),
                "raw": str(value),
            }
            if sha in by_sha:
                evidence["ocr_text"] = by_sha[sha].get("text")
            leg.setdefault("evidence", {})[field] = evidence
            if field == "reported_status":
                leg["reported_status_marker"] = {
                    "WIN": "✅", "LOSS": "✖️", "REFUND": "♻️"
                }[value]
    if legs:
        structure = example.get("ticket_structure")
        if not structure and len(legs) > 1:
            structure = "text_list"
        if structure:
            result["_cyclobetting_reviewed_ticket_structure"] = structure
            result["ticket_structure"] = structure
        if result.get("ticket_structure") == "express":
            result["record_type"] = "bookmaker_slip"
        else:
            result["record_type"] = "tip_card" if len(legs) == 1 else "text_list"
            if len(legs) == 1:
                result["ticket_structure"] = "single"
        total_odds = example.get("total_odds")
        if total_odds not in (None, ""):
            result["total_odds"] = str(total_odds)
        parent_status = example.get("reported_status")
        if parent_status in {"WIN", "LOSS", "REFUND"} and result.get("ticket_structure") == "express":
            result["_cyclobetting_reviewed_parent_status"] = parent_status
            result["reported_status"] = parent_status
            result["reported_status_marker"] = {"WIN": "✅", "LOSS": "✖️", "REFUND": "♻️"}[parent_status]
            result["reported_status_scope"] = "express_coupon"
            result["author_status"] = parent_status
        result["review_needed_fields"] = sorted({
            field for leg in legs for field in ("event", "selection", "odds")
            if not leg.get(field)
        })
        result["review_needed"] = bool(result["review_needed_fields"])


_CYCLOBETTING_UNIT_LINE = re.compile(
    r"^\s*\d+(?:[.,]\d+)?\s*(?P<marker>✅|✖️?|❌|♻️?|🔄|🔁)?\s*$"
)
_CYCLOBETTING_UNIT_NOTE_LINE = re.compile(
    r"(?i)^\s*\d+(?:[.,]\d+)?\s+(?P<note>уш[её]л\s+к[эе]ф)\s*(?P<marker>♻️?|🔄|🔁)?\s*$"
)
_CYCLOBETTING_MARKER_STATUS = {
    "✅": "WIN",
    "✖": "LOSS", "✖️": "LOSS", "❌": "LOSS",
    "♻": "REFUND", "♻️": "REFUND",
    "🔄": "REFUND", "🔁": "REFUND",
}


def _strip_cyclobetting_units(text: str) -> str:
    """Remove numeric stake-unit-only caption lines while retaining result markers."""
    cleaned = []
    for line in str(text or "").splitlines():
        match = _CYCLOBETTING_UNIT_LINE.fullmatch(line.strip())
        note = _CYCLOBETTING_UNIT_NOTE_LINE.fullmatch(line.strip())
        cleaned.append(
            match.group("marker") if match and match.group("marker")
            else ("" if match else (
                f"{note.group('note')} {note.group('marker') or ''}".strip() if note else line
            ))
        )
    return "\n".join(cleaned)



def _apply_cyclobetting_right_arrow_odds(result: dict, message_id: int,
                                           blocks: list[dict]) -> None:
    """Use only the right-hand price when a selected coupon shows an odds change."""
    arrow_odds = re.compile(
        r"(?<![\d.,])(?P<left>\d{1,2}[.,]\d{2,4})\s*(?:→|->|➜|>)\s*"
        r"(?P<right>\d{1,2}[.,]\d{2,4})(?![\d.,])"
    )

    def words(value: str) -> list[str]:
        return [word.casefold() for word in re.findall(r"[A-Za-zА-Яа-яЁё]{3,}", value)]

    for block in blocks:
        lines = str(block.get("text") or "").splitlines()
        for line_index, line in enumerate(lines):
            matches = list(arrow_odds.finditer(line))
            if not matches:
                continue
            context = " ".join(lines[max(0, line_index - 5):line_index + 1])
            context_words = words(context)
            matched_legs = []
            for leg in result.get("legs") or []:
                event = str(leg.get("event") or "")
                teams = re.split(r"\s+[-—–]\s+", event, maxsplit=1)
                if len(teams) != 2:
                    continue
                side_hits = []
                for team in teams:
                    tokens = [token for token in words(team) if token not in {"team", "stud", "студ"}]
                    side_hits.append(any(
                        token in context_words or any(word.startswith(token) or token.startswith(word)
                                                      for word in context_words)
                        for token in tokens
                    ))
                if all(side_hits):
                    matched_legs.append(leg)
            if len(matched_legs) != 1:
                continue
            leg = matched_legs[0]
            match = matches[-1]
            right = match.group("right").replace(",", ".")
            previous = str(leg.get("odds") or "")
            leg["odds"] = right
            leg.setdefault("evidence", {})["odds"] = {
                "source": "cyclobetting_right_hand_arrow_odds",
                "source_message_id": int(message_id),
                "media_sha": block.get("media_sha"),
                "text": line.strip(),
                "raw": right,
            }


def _apply_cyclobetting_caption_statuses(result: dict, texts: list[str], message_id: int) -> None:
    """Attach ordered caption statuses only when their count matches parsed selections."""
    markers = []
    for text in texts:
        for line in str(text or "").splitlines():
            unit_line = _CYCLOBETTING_UNIT_LINE.fullmatch(line.strip())
            note_line = _CYCLOBETTING_UNIT_NOTE_LINE.fullmatch(line.strip())
            marker = (
                unit_line.group("marker") if unit_line else
                note_line.group("marker") if note_line else line.strip()
            )
            if marker in _CYCLOBETTING_MARKER_STATUS:
                markers.append(marker)
    legs = result.get("legs") or []
    if not markers:
        return
    for leg in legs:
        leg["reported_status"] = None
        leg.pop("reported_status_marker", None)
        leg.pop("author_status", None)
    result["reported_status"] = None
    result["reported_status_marker"] = None
    result["reported_outcomes"] = []
    reviewed_parent_status = result.get("_cyclobetting_reviewed_parent_status")
    if result.get("ticket_structure") == "express" and reviewed_parent_status in {"WIN", "LOSS", "REFUND"}:
        result["reported_status"] = reviewed_parent_status
        result["reported_status_marker"] = {"WIN": "✅", "LOSS": "✖️", "REFUND": "♻️"}[reviewed_parent_status]
        result["reported_status_scope"] = "express_coupon"
        result["author_status"] = reviewed_parent_status
        return
    if len(markers) != len(legs) or not legs:
        fields = list(result.get("review_needed_fields") or [])
        if "status_alignment" not in fields:
            fields.append("status_alignment")
        result["review_needed_fields"] = fields
        result["review_needed"] = True
        result.setdefault("warnings", []).append(
            f"Cyclobetting post {message_id}: {len(markers)} caption statuses for {len(legs)} parsed selections"
        )
        return
    source_text = "\n".join(str(text or "") for text in texts)
    for leg, marker in zip(legs, markers):
        status = _CYCLOBETTING_MARKER_STATUS[marker]
        leg["reported_status"] = status
        leg["reported_status_marker"] = marker
        leg["author_status"] = status
        leg.setdefault("evidence", {})["reported_status"] = {
            "source": "cyclobetting_ordered_caption_status",
            "source_message_id": int(message_id),
            "text": source_text,
            "raw": marker,
        }


def _cyclobetting_event_from_ocr(text: str, pick: str | None = None) -> str | None:
    """Read a matchup from the V5 coupon's event line without guessing names."""
    separators = re.compile(r"(?i)\s+(?:ША|М7|M7|ФА|ФЕЯ|МАШ|МАЯ|МАМ|МА|МР|№\d+|ШАЯ|ШРАМ|ТА|РАЯ|ГАЯ|ФАЯ)\s+")
    for raw in str(text or "").splitlines():
        line = re.sub(r"\s+", " ", raw).strip(" .|>")
        line = re.sub(r"(?i)^.*?\b\d+(?:-я)?\s+(?:карта|четверть)\s+", "", line)
        line = re.sub(r"^\s*(?:#\d+\s*)?\(?\d{1,3}:\d{1,3}\)?\s*[|\]]\s*", "", line)
        line = re.sub(r"^\s*#?\d+\s*\(\d{1,3}:\d{1,3}\)\s*", "", line)
        line = re.sub(r"^\s*\d{1,3}:\d{1,3}\s*\|\s*", "", line)
        line = re.sub(r"^\s*.*?\d{1,3}:\d{1,3}\s*\|\s*", "", line)
        line = re.sub(r"^\s*5\}\s*:\s*", "", line)
        line = re.sub(r"^\s*[&©$]+\s*", "", line)
        line = re.sub(r"(?i)^г\s+(?=Астерас)", "", line)
        line = re.sub(r"(?i):\s*кто выше\s*$", "", line)
        if not line or "@" in line or len(line) < 5:
            continue
        pair = re.split(r"(?i)\s*-?vs\.?-?\s*", line, maxsplit=1)
        if len(pair) == 2:
            left, right = (part.strip(" -—–") for part in pair)
            if left and right:
                return f"{left} — {right}"
        pair = separators.split(line, maxsplit=1)
        if len(pair) == 2:
            left, right = (part.strip(" -—–") for part in pair)
            left = re.sub(r"(?i)^№\s*м\s+", "New ", left)
            left = re.sub(r"(?i)^\$1\.\s*", "St. ", left)
            left = re.sub(r"(?i)^зап\s+", "San ", left)
            right = re.sub(r"(?i)^газ\s+", "Las ", right)
            if left and right and len(left) > 2 and len(right) > 2:
                return f"{left} — {right}"
        pair = re.split(r"\s+[-—–]\s+", line, maxsplit=1)
        if len(pair) == 2 and len(pair[0]) > 2 and len(pair[1]) > 2:
            return f"{pair[0].strip()} — {pair[1].strip()}"
    if pick:
        selected_team = re.sub(r"\s*[-+]\s*\d+(?:[.,]\d+)?\s*$", "", pick.strip())
        selected_team = re.sub(r"(?i)\s+under\s+\d+(?:[.,]\d+)?\s*$", "", selected_team)
        selected_team = re.sub(r"(?i)\s+over\s+\d+(?:[.,]\d+)?\s*$", "", selected_team)
        if len(selected_team) > 3 and not re.search(r"(?i)\b(?:under|over|total|points|rebounds|assists)\b", selected_team):
            for raw in str(text or "").splitlines():
                line = re.sub(r"\s+", " ", raw).strip()
                if selected_team.casefold() not in line.casefold() or "@" in line:
                    continue
                before, sep, after = line.partition(selected_team)
                if sep:
                    before = before.strip(" -—–")
                    after = after.strip(" -—–")
                    if before and not after:
                        return f"{before} — {selected_team}"
                    if after and not before:
                        return f"{selected_team} — {after}"
    return None


def _apply_cyclobetting_simple_receipts(result: dict, source_message_id: int,
                                        blocks: list[dict]) -> None:
    """Read one clear bookmaker receipt or explicit corner pick from OCR."""
    if result.get("legs") and result.get("record_type") not in {
        "commentary", "recap", "outcome_recap", "unknown"
    }:
        return
    legs = []
    win_pick = re.compile(
        r"(?i)\b(?P<pick>поб(?:еда)?\s*[12xх]|mo6\s*[12xх]|1x|x2)\s*(?:\([^)]*\))?\s+(?P<odds>\d+[.,]\d{2,4})\b"
    )
    total_pick = re.compile(r"(?i)(?P<side><|>)\s*(?P<line>\d+(?:[.,]\d+)?)\s+(?P<odds>\d+[.,]\d{2,4})\b")
    corner_line = re.compile(
        r"(?i)^(?P<pick>.*?)\s*(?P<side><|>)\s*(?P<line>\d+(?:[.,]\d+)?)\s+(?P<odds>\d+[.,]\d{2,4})\s*$"
    )
    for block in blocks:
        text = str(block.get("text") or "")
        sha = block.get("media_sha")
        if re.search(r"(?i)\bОдинар\b", text):
            found = list(win_pick.finditer(text))
            if len(found) == 1 and not re.search(r"(?i)\bЭкспресс\b", text):
                match = found[0]
                pick = re.sub(r"\s+", "", match.group("pick")).upper().replace("Х", "X")
                if pick.startswith("MO6"):
                    pick = "ПОБ" + pick[-1]
                if pick.startswith("ПОБЕДА") or pick.startswith("ПОБ"):
                    side = re.search(r"[12X]$", pick)
                    pick = f"Победа {side.group(0)}" if side else pick
                event = _cyclobetting_event_from_ocr(text)
                evidence = {
                    "source": "cyclobetting_single_receipt_ocr",
                    "source_message_id": int(source_message_id),
                    "media_sha": sha,
                    "text": match.group(0).strip(),
                }
                legs.append({
                    "event": event, "participant": None, "competition": None,
                    "market": None, "selection": pick,
                    "odds": match.group("odds").replace(",", "."),
                    "live": False, "event_time_raw": None, "score_raw": None,
                    "reported_status": None,
                    "evidence": {
                        "selection": {**evidence, "raw": pick},
                        "odds": {**evidence, "raw": match.group("odds")},
                        **({"event": {**evidence, "raw": event}} if event else {}),
                    },
                    "warnings": [] if event else ["event not resolved from screenshot"],
                })
                continue
        if re.search(r"(?i)угловые", text):
            active_event = None
            for raw in text.splitlines():
                line = re.sub(r"\s+", " ", raw).strip(" .|>")
                line = re.sub(r"^[^\wА-Яа-я]+", "", line)
                if re.match(r"(?i)^угловые\b", line):
                    active_event = _cyclobetting_event_from_ocr(re.sub(r"(?i)^угловые\s*", "", line))
                    continue
                match = corner_line.fullmatch(line)
                if not match or not active_event:
                    continue
                side = "ТМ" if match.group("side") == "<" else "ТБ"
                pick = f"{match.group('pick').strip()} {side} {match.group('line')} угловых".strip()
                evidence = {
                    "source": "cyclobetting_corner_pick_ocr",
                    "source_message_id": int(source_message_id),
                    "media_sha": sha,
                    "text": line,
                }
                legs.append({
                    "event": active_event, "participant": None,
                    "competition": None, "market": "Угловые",
                    "selection": pick,
                    "odds": match.group("odds").replace(",", "."),
                    "live": False, "event_time_raw": None, "score_raw": None,
                    "reported_status": None,
                    "evidence": {
                        "event": {**evidence, "raw": active_event},
                        "selection": {**evidence, "raw": pick},
                        "odds": {**evidence, "raw": match.group("odds")},
                    },
                    "warnings": [],
                })
            continue
        if re.search(r"(?i)\bОдинар\b", text) and re.search(r"(?i)кто выше", text):
            lines = [line.strip() for line in text.splitlines()]
            for index, line in enumerate(lines):
                if not re.search(r"(?i)кто выше", line):
                    continue
                next_line = next((value for value in lines[index + 1:] if value), "")
                choice = re.search(r"(?i)^(?P<pick>[^\d\n]+?)\s+(?P<odds>\d+[.,]\d{2,4})\s*$", next_line)
                if not choice:
                    continue
                event = _cyclobetting_event_from_ocr(line)
                pick = choice.group("pick").strip(" .,:—–")
                evidence = {
                    "source": "cyclobetting_single_receipt_ocr",
                    "source_message_id": int(source_message_id),
                    "media_sha": sha,
                    "text": next_line,
                }
                legs.append({
                    "event": event, "participant": None, "competition": None,
                    "market": "Кто выше", "selection": pick,
                    "odds": choice.group("odds").replace(",", "."),
                    "live": False, "event_time_raw": None, "score_raw": None,
                    "reported_status": None,
                    "evidence": {
                        "selection": {**evidence, "raw": pick},
                        "odds": {**evidence, "raw": choice.group("odds")},
                        **({"event": {**evidence, "raw": event}} if event else {}),
                    },
                    "warnings": [] if event else ["event not resolved from screenshot"],
                })
                break
            if legs:
                continue
        if re.search(r"(?i)\bОдинар\b", text):
            found = list(total_pick.finditer(text))
            if len(found) == 1 and not re.search(r"(?i)\bЭкспресс\b", text):
                match = found[0]
                side = "ТМ" if match.group("side") == "<" else "ТБ"
                pick = f"{side} {match.group('line')}"
                event = _cyclobetting_event_from_ocr(text)
                evidence = {
                    "source": "cyclobetting_single_receipt_ocr",
                    "source_message_id": int(source_message_id),
                    "media_sha": sha,
                    "text": match.group(0).strip(),
                }
                legs.append({
                    "event": event, "participant": None, "competition": None,
                    "market": "Тотал", "selection": pick,
                    "odds": match.group("odds").replace(",", "."),
                    "live": False, "event_time_raw": None, "score_raw": None,
                    "reported_status": None,
                    "evidence": {
                        "selection": {**evidence, "raw": pick},
                        "odds": {**evidence, "raw": match.group("odds")},
                        **({"event": {**evidence, "raw": event}} if event else {}),
                    },
                    "warnings": [] if event else ["event not resolved from screenshot"],
                })
    if not legs:
        return
    result["legs"] = legs
    result["record_type"] = "tip_card" if len(legs) == 1 else "text_list"
    result["ticket_structure"] = "single" if len(legs) == 1 else "unknown"
    result["ticket_structure_evidence"] = (
        "One explicit bookmaker single" if len(legs) == 1
        else "Multiple source selections; relationship not inferred"
    )
    result["review_needed_fields"] = sorted({
        field for leg in legs for field in ("event", "selection", "odds")
        if not leg.get(field)
    })
    result["review_needed"] = bool(result["review_needed_fields"])


def _apply_cyclobetting_ocr_cards(result: dict, source_message_id: int,
                                   blocks: list[dict]) -> None:
    """Recover clearly selected V5 coupon lines when the generic parser missed them."""
    if result.get("legs") and result.get("record_type") not in {
        "commentary", "recap", "outcome_recap", "unknown"
    }:
        return
    odds_line = re.compile(
        r"(?im)^\s*(?P<pick>[^\n@]{1,100}?)\s*@\s*(?P<odds>\d{1,2}[.,]\d{2,4})\s*\(D\)\s*$"
    )
    legs = []
    for block in blocks:
        text = str(block.get("text") or "")
        matches = list(odds_line.finditer(text))
        if not matches:
            continue
        btts = bool(re.search(r"(?i)both\s+teams\s+to\s+score", text))
        player = None
        player_market = None
        for raw in text.splitlines():
            prop = re.search(
                r"(?i)^\s*(.+?)\s+Total\s+(Points|Rebounds|Assists|Touchdowns|Rushing Yards|Passing Yards)\s*$",
                raw.strip(),
            )
            if prop:
                player = prop.group(1).strip()
                player_market = f"Total {prop.group(2)}"
                break
        for match in matches:
            pick = re.sub(r"\s+", " ", match.group("pick")).strip(" .,:-—–")
            if pick.casefold() in {"no", "№", "#"} and btts:
                pick = "Обе забьют: нет"
            elif pick.casefold() == "yes" and btts:
                pick = "Обе забьют: да"
            pick = re.sub(r"\s*\[\s*\d+\s*[-:]\s*\d+\s*\]\s*$", "", pick).strip()
            if not pick:
                continue
            event = _cyclobetting_event_from_ocr(text, pick)
            sha = block.get("media_sha")
            text_evidence = match.group(0).strip()
            evidence = {
                "source": "cyclobetting_v5_coupon_ocr",
                "source_message_id": int(source_message_id),
                "media_sha": sha,
                "text": text_evidence,
            }
            leg = {
                "event": event,
                "participant": player,
                "competition": None,
                "market": player_market,
                "selection": pick,
                "odds": match.group("odds").replace(",", "."),
                "live": False,
                "event_time_raw": None,
                "score_raw": None,
                "reported_status": None,
                "evidence": {
                    "selection": {**evidence, "raw": pick},
                    "odds": {**evidence, "raw": match.group("odds")},
                },
                "warnings": [] if event else ["event not resolved from screenshot"],
            }
            if event:
                leg["evidence"]["event"] = {**evidence, "raw": event}
            legs.append(leg)
    if not legs:
        return
    result["legs"] = legs
    result["record_type"] = "tip_card" if len(legs) == 1 else "text_list"
    result["ticket_structure"] = "single" if len(legs) == 1 else "unknown"
    result["ticket_structure_evidence"] = (
        "One explicit V5 selected coupon line" if len(legs) == 1
        else "Multiple selected V5 coupon lines; relationship not inferred"
    )
    result["review_needed_fields"] = sorted({
        field for leg in legs for field in ("event", "selection", "odds")
        if not leg.get(field)
    })
    result["review_needed"] = bool(
        result["review_needed_fields"] or any(leg["warnings"] for leg in legs)
    )


def rebuild(posts_path: Path, output: Path, previous_path: Path | None,
            corrections_path: Path | list[Path] | None, source: str,
            review_state_path: Path | None = None, *,
            dodep_reviewed_path: Path | None = None) -> dict:
    channel_rule = get_channel_rule(source)
    if channel_rule.get("excluded_from_processing"):
        raise ValueError(f"Channel is excluded from parsing and review: {source}")
    posts = json.loads(posts_path.read_text(encoding="utf-8"))
    if not isinstance(posts, list):
        raise ValueError("saved_posts.json must contain a list")

    parser_profile = str(channel_rule.get("parser_profile") or "")
    bound_dodep_examples = []
    if dodep_reviewed_path is not None:
        if parser_profile != "dodep_bet":
            raise ValueError("--dodep-reviewed is restricted to the dodep_bet profile")
        if output.with_name("STATUS_ODDS_SOURCE.txt").exists():
            raise ValueError("Use a fresh output directory for an evidence-bound Dodep rebuild")
        bound_dodep_examples = read_jsonl(dodep_reviewed_path)
        legacy_path = Path(__file__).resolve().parents[1] / channel_rule["training_examples"]
        legacy_ids = {row.get("source_message_id") for row in read_jsonl(legacy_path)}
        if legacy_ids.intersection(row.get("source_message_id") for row in bound_dodep_examples):
            raise ValueError("New Dodep review package overlaps historical training IDs")
    is_family_room_results = parser_profile == "family_room_results"
    is_remaining_favorites_profile = parser_profile in {
        "ten_stavok_sport", "statist_nba", "family_room_results",
        "parovoz_podzemskiy", "quickintent", "threewayhandikap", "istorik_stavit"
    }
    is_vseprosport = parser_profile == "vseprosport"
    is_vplus = parser_profile == "vplus"
    is_rvatbukov = parser_profile == "rvatbukov"
    is_panagea = parser_profile == "panagea"
    is_cupis = parser_profile == "cupis"
    is_goodzon = parser_profile == "goodzonbet"
    goodzon_reader = goodzon.ImagePriceReader(posts_path.parent / "media") if is_goodzon else None
    is_best_sports_witch = parser_profile == "best_sports_witch"
    is_infinity = parser_profile == "infinitybets"
    is_tt_elite = parser_profile == "tt_elite"
    is_midasbet = parser_profile == "midasbet_esports"
    is_antigol = parser_profile == "antigol_daily_report"
    is_winstreak = parser_profile == "winstreak_results"
    is_na_step_ahead = parser_profile == "na_step_ahead"
    is_lucky_bets = parser_profile == "lucky_bets_parovoziki"
    is_masterdraw = parser_profile == "masterdraw_express_legs"
    use_masterdraw_coupon = bool(channel_rule.get("masterdraw_coupon_layout"))
    masterdraw_examples = {}
    masterdraw_price_cache = {}
    if use_masterdraw_coupon:
        for filename in channel_rule["masterdraw_coupon_layout"]:
            training_path = Path(__file__).resolve().parents[1] / filename
            for example in read_jsonl(training_path):
                if example.get("reviewed") and example.get("media_sha256"):
                    masterdraw_examples[(example["source_message_id"], tuple(example["media_sha256"]))] = example
    is_hockey_bomond = parser_profile == "hockey_bomond"
    is_ameneli = parser_profile == "ameneli_bets"
    is_panpopan = parser_profile == "panpopan_three_draw_express"
    is_tokarev = parser_profile == "tokarev_coupon"
    is_makson_plussuet = parser_profile == "makson_plussuet"
    is_kedikiim = parser_profile == "kedikiim"
    is_faktor_article_singles = parser_profile == "faktor_article_singles"
    is_prognozysegodnya = parser_profile == "prognozysegodnya_match_date"
    is_svbet_esports = parser_profile == "svbet_esports"
    is_vip_room_account2_single = parser_profile == "vip_room_account2_single"
    is_vip5_flats = parser_profile == "vip5_flats"
    is_cyclobetting = parser_profile == "cyclobetting"
    is_podzemskiy_nba_single = parser_profile == "podzemskiy_nba_single"
    is_morskoy_forecast = parser_profile == "morskoy_forecast"
    is_kflg_kefology = parser_profile == "kflg_kefology"
    is_status_odds_only = "status_odds_only" in str(channel_rule.get("result_mode") or "")
    grouped: dict[int, dict] = {}
    review_state_path = review_state_path or posts_path.with_name("review_state.json")
    review_state = {}
    if review_state_path and review_state_path.exists():
        review_state = json.loads(review_state_path.read_text(encoding="utf-8")).get("reviews", {})
    saved_message_total = 0
    image_hashes = set()
    for post in posts:
        if not isinstance(post, dict) or not post.get("source_message_id"):
            continue
        message_id = int(post["source_message_id"])
        target = grouped.setdefault(message_id, {"texts": [], "blocks": {}, "saved_ids": set(), "dates": [], "source_dates": [], "source_peer_ids": set(), "review_keys": set(), "ocr_alternates": {}})
        if post.get("source_peer_id") is not None:
            try:
                target["source_peer_ids"].add(int(post["source_peer_id"]))
            except (TypeError, ValueError):
                target.setdefault("source_peer_id_errors", []).append(str(post.get("source_peer_id")))
        if post.get("key"):
            target["review_keys"].add(post["key"])
        target["saved_ids"].update(post.get("saved_message_ids") or [])
        saved_message_total += len(post.get("saved_message_ids") or [])
        if post.get("date"):
            target["dates"].append(post["date"])
        if post.get("source_date"):
            target["source_dates"].append(post["source_date"])
        body = str(post.get("text") or "").strip()
        if body and body not in target["texts"]:
            target["texts"].append(body)
        if is_goodzon:
            target.setdefault("source_links", set()).update(
                link for link in post.get("source_links") or [] if isinstance(link, str)
            )
        for attachment in post.get("attachments") or []:
            digest = attachment.get("sha256")
            ocr_text = str(attachment.get("ocr_text") or "").strip()
            for review_key in target["review_keys"]:
                corrected = (review_state.get(review_key, {}).get("ocr_corrections") or {}).get(digest)
                if isinstance(corrected, str) and corrected.strip():
                    ocr_text = corrected.strip()
                    break
            is_image = str(attachment.get("mime") or "").startswith("image/")
            usable_image = ((use_masterdraw_coupon or is_goodzon or is_tt_elite) and is_image
                            or is_goodzon and attachment.get("highlighted_odds"))
            if not digest or not (ocr_text or usable_image):
                continue
            image_hashes.add(digest)
            target["blocks"].setdefault(digest, {
                **({"filename": attachment.get("filename")} if use_masterdraw_coupon or is_goodzon else {}),
                "text": ocr_text,
                "media_sha": digest,
                "engine": "saved_posts_ocr",
                "version": "saved-posts-rebuild-v1",
                "confidence": attachment.get("ocr_confidence"),
                "highlighted_odds": (
                    attachment.get("highlighted_odds")
                    if not is_tt_elite or attachment.get("highlighted_odds_method") == TT_ELITE_ODDS_METHOD
                    else None
                ),
            })
            if attachment.get("ocr_alternates"):
                target["ocr_alternates"].setdefault(digest, []).extend(
                    str(alt.get("text") or "") for alt in attachment["ocr_alternates"]
                    if isinstance(alt, dict) and alt.get("text")
                )

    correction_paths = corrections_path if isinstance(corrections_path, list) else [corrections_path]
    witch_training_ids = set()
    if is_best_sports_witch and channel_rule.get("training_examples"):
        training_path = Path(__file__).resolve().parents[1] / channel_rule["training_examples"]
        witch_training = read_jsonl(training_path)
        witch_training_ids = {int(row["source_message_id"]) for row in witch_training if row.get("reviewed")}
    else:
        witch_training = []
    winstreak_examples = {}
    if is_winstreak:
        for filename in channel_rule["reviewed_examples"]:
            path = Path(__file__).resolve().parents[1] / filename
            for example in read_jsonl(path):
                winstreak_examples[int(example["source_message_id"])] = example
    corrections = witch_training + [correction for path in correction_paths for correction in read_jsonl(path)]
    previous = {int(item["source_message_id"]): item for item in read_jsonl(previous_path)
                if item.get("source_message_id") is not None}
    reviewed_legs: dict[int, set[int]] = defaultdict(set)
    for correction in corrections:
        if correction.get("reviewed") and correction.get("source_message_id") is not None:
            reviewed_legs[int(correction["source_message_id"])].add(int(correction.get("leg_index", 0)))
    results = []
    raw_legs_by_id: dict[int, list[dict]] = {}
    for message_id, item in sorted(grouped.items()):
        if channel_rule.get("ignore_empty_posts") and not any(str(text).strip() for text in item["texts"]) and not item["blocks"]:
            continue
        parse_texts = item["texts"]
        parse_blocks = list(item["blocks"].values())
        if is_cyclobetting:
            parse_texts = [_strip_cyclobetting_units(text) for text in item["texts"]]
        if is_panagea:
            parse_texts = [_strip_panagea_units(text) for text in item["texts"]]
            parse_blocks = [
                {**block, "text": _strip_panagea_units(str(block.get("text") or ""))}
                for block in parse_blocks
            ]
        result = parse_message(
            {"id": message_id, "message": "\n\n".join(parse_texts)},
            source_chat_id=source,
            ocr_blocks=parse_blocks,
        )
        if is_kflg_kefology:
            for leg in result.get("legs") or []:
                _restore_kflg_market_line(leg)
        if is_cyclobetting:
            result["source_texts"] = list(item["texts"])
            _apply_cyclobetting_ocr_cards(result, message_id, parse_blocks)
            _apply_cyclobetting_simple_receipts(result, message_id, parse_blocks)
            _apply_cyclobetting_examples(
                result, message_id, source, parse_blocks, channel_rule.get("training_examples")
            )
            _apply_cyclobetting_right_arrow_odds(result, message_id, parse_blocks)
            _apply_cyclobetting_caption_statuses(result, item["texts"], message_id)
        if is_vplus:
            _apply_vplus_stake_from_ocr(result, parse_blocks)
            _apply_vplus_exact_ocr_ticket(
                result, source, message_id, parse_blocks, item["ocr_alternates"]
            )
            _apply_vplus_reviewed_ticket(result, message_id)
            _apply_vplus_reviewed_single(
                result, message_id, list(item["blocks"].keys())
            )
            _apply_vplus_accepted_single(result, parse_blocks)
        if is_faktor_article_singles:
            _apply_faktor_caption_pick(result, item["texts"])
        if parser_profile == "family_room_results":
            _apply_family_room_recap(result, item["texts"])
        if parser_profile == "quickintent":
            _apply_quickintent_caption(result, item["texts"])
        if is_midasbet:
            _apply_midasbet_status_odds(result, item["texts"])
            _apply_midasbet_examples(result, message_id)
        if is_antigol:
            _apply_antigol_daily_report(
                result, item["texts"], message_id,
                channel_rule.get("training_examples") or "training-examples/antigol_2026-11-03.jsonl",
            )
        if is_winstreak:
            peer_ids = item.get("source_peer_ids") or set()
            source_peer_id = next(iter(peer_ids)) if len(peer_ids) == 1 else None
            source_post_date = next((str(value) for value in item.get("source_dates") or [] if value), None)
            _apply_winstreak(
                result, item["texts"], message_id, parse_blocks, winstreak_examples.get(message_id),
                channel_rule["status_markers"], source_post_date, source_peer_id,
            )
        if is_ameneli:
            _apply_ameneli_text_picks(result, item["texts"], message_id, parse_blocks)
        if is_panpopan:
            _apply_panpopan_three_draw_express(result, item["texts"], parse_blocks, message_id)
        if use_masterdraw_coupon:
            example = masterdraw_examples.get((message_id, tuple(item["blocks"])))
            apply_masterdraw_coupon(
                result, item, example, posts_path.parent / "media", masterdraw_price_cache
            )
        if is_na_step_ahead or is_makson_plussuet or is_lucky_bets or (
                is_masterdraw and not use_masterdraw_coupon) or is_tokarev:
            _apply_na_step_ahead_examples(
                result, message_id, parse_blocks,
                _ameneli_training_example_paths(channel_rule) if is_ameneli else (
                    channel_rule.get("training_examples") or "training-examples/na_step_ahead_2026-11-03.jsonl"
                ),
            )
        if is_tokarev:
            # TOKAREV's stake/payout fields are never collected or exported.
            for field in ("stake", "possible_payout", "possible_winnings", "potential_return", "amount", "amount_raw"):
                result.pop(field, None)
                (result.get("evidence") or {}).pop(field, None)
            (result.get("evidence") or {}).pop("stake_payout_arrow", None)
            for tokarev_leg in result.get("legs") or []:
                for field in ("stake", "possible_payout", "possible_winnings", "potential_return", "amount", "amount_raw"):
                    tokarev_leg.pop(field, None)
                    (tokarev_leg.get("evidence") or {}).pop(field, None)
                (tokarev_leg.get("evidence") or {}).pop("stake_payout_arrow", None)
        if is_panpopan:
            # Bookmaker screenshots show limits and empty stake forms, not channel stake amounts.
            for field in ("stake", "possible_payout", "possible_winnings", "potential_return",
                          "max_bet", "max_bet_amount", "amount", "amount_raw", "stake_evidence",
                          "express_leg_singles"):
                result.pop(field, None)
                (result.get("evidence") or {}).pop(field, None)
            for leg in result.get("legs") or []:
                for field in ("stake", "possible_payout", "possible_winnings", "potential_return",
                              "max_bet", "max_bet_amount", "amount", "amount_raw", "stake_evidence"):
                    leg.pop(field, None)
                    (leg.get("evidence") or {}).pop(field, None)
        if is_ameneli:
            _apply_ameneli_status_markers(result, item["texts"], message_id)
            # Reviewed corrections must run after generic status alignment;
            # otherwise a text-only recount can erase exact OCR/status evidence.
            _apply_na_step_ahead_examples(
                result, message_id, parse_blocks, _ameneli_training_example_paths(channel_rule)
            )
            # Ameneli exports picks, odds and author-visible status only; no monetary amounts.
            amount_fields = ("stake", "possible_payout", "possible_winnings", "potential_return",
                             "max_bet", "max_bet_amount", "amount", "amount_raw", "stake_evidence")
            for field in amount_fields:
                result.pop(field, None)
                (result.get("evidence") or {}).pop(field, None)
            for leg in result.get("legs") or []:
                for field in amount_fields:
                    leg.pop(field, None)
                    (leg.get("evidence") or {}).pop(field, None)
        if is_masterdraw:
            _apply_masterdraw_status_sequence(
                result, item["texts"], message_id, coupon_layout=use_masterdraw_coupon
            )
            _validate_express_leg_count(result, parse_blocks)
        elif is_lucky_bets:
            _validate_express_leg_count(result, parse_blocks)
            # LUCKY BETS excludes stakes and payout amounts in every view.
            for field in ("stake", "possible_payout", "possible_winnings", "potential_return"):
                result.pop(field, None)
                (result.get("evidence") or {}).pop(field, None)
            for channel_leg in result.get("legs") or []:
                channel_leg["stake"] = None
                (channel_leg.get("evidence") or {}).pop("stake", None)

        if is_makson_plussuet:
            # Keep only statuses explicitly reported by this channel; never attach checked outcomes.
            for field in ("verified_ticket_status", "verified_status_source", "verified_outcome",
                          "verified_score", "match_date", "verification_source", "verification_source_url",
                          "verification_note", "linked_outcomes", "outcome_update_source_message_id"):
                result.pop(field, None)
            result["review_needed_fields"] = [
                field for field in result.get("review_needed_fields", [])
                if field not in ("reported_status", "reported_status_marker", "author_status")
            ]
            result["review_needed"] = bool(result["review_needed_fields"])
            # This channel's export never includes stakes, limits, or payout amounts.
            amount_fields = ("stake", "possible_payout", "possible_winnings", "potential_return",
                             "max_bet", "max_bet_amount", "amount", "amount_raw", "stake_evidence")
            for field in amount_fields:
                result.pop(field, None)
                (result.get("evidence") or {}).pop(field, None)
            result.pop("express_leg_singles", None)
            for leg in result.get("legs") or []:
                for field in ("verified_outcome", "verified_score", "match_date",
                              "verification_source", "verification_source_url", "verification_note",
                              *amount_fields):
                    leg.pop(field, None)
                for field in amount_fields:
                    (leg.get("evidence") or {}).pop(field, None)
        # VseProSport exports visible picks; result markers are outside its requested schema.
        if is_vseprosport and result.get("legs"):
            cleaned_legs = []
            for leg in result["legs"]:
                market_text = str(((leg.get("evidence") or {}).get("market") or {}).get("text") or "").strip()
                if (not leg.get("event") and not leg.get("participant")
                        and re.fullmatch(r"(?i)(?:💵\s*)?кф\s*[:：]?\s*\d+[.,]\d+", market_text)):
                    continue
                cleaned_legs.append(leg)
            result["legs"] = cleaned_legs

            # Some posts put the selection and its explicit coefficient on separate lines.
            if len(cleaned_legs) == 1 and not cleaned_legs[0].get("odds"):
                coefficient_lines = item["texts"] + [
                    str(block.get("text") or "") for block in item["blocks"].values()
                ]
                found = []
                for text in coefficient_lines:
                    for match in re.finditer(r"(?i)\bкф\s*[:：]?\s*(\d+[.,]\d+)\b", text):
                        found.append((match.group(1).replace(",", "."), match.group(0), text))
                values = {value for value, _, _ in found}
                if len(values) == 1:
                    value, raw, source_text = next(item for item in found if item[0] in values)
                    cleaned_legs[0]["odds"] = value
                    cleaned_legs[0].setdefault("evidence", {})["odds"] = {
                        "source": "vseprosport_explicit_coefficient",
                        "media_sha": None,
                        "text": raw,
                        "raw": value,
                    }

            if result.get("record_type") in ("recap", "outcome_recap"):
                result["record_type"] = "tip_card" if len(result["legs"]) == 1 else "text_list"
            for leg in result["legs"]:
                leg["warnings"] = [
                    warning for warning in leg.get("warnings") or []
                    if warning != "conflicting outcome markers on one line"
                ]
                if not leg["warnings"]:
                    leg.pop("warnings", None)
        raw_legs_by_id[message_id] = [dict(leg) for leg in result.get("legs") or []]
        # Apply only field edits explicitly changed and saved in the review gallery.
        status_markers = {"WIN": "✅", "LOSS": "❌", "REFUND": "♻️"}
        for review_key in sorted(item["review_keys"]):
            field_corrections = (review_state.get(review_key, {}).get("field_corrections") or {})
            for raw_index, fields in field_corrections.items():
                try:
                    leg_index = int(raw_index)
                except (TypeError, ValueError):
                    continue
                legs = result.setdefault("legs", [])
                if not isinstance(fields, dict) or leg_index < 0 or leg_index > len(legs):
                    continue
                while len(legs) <= leg_index:
                    legs.append({
                        "event": None, "selection": None, "odds": None, "stake": None,
                        "reported_status": "unknown", "evidence": {}, "warnings": [],
                    })
                leg = legs[leg_index]
                for field in ("event", "selection", "odds", "stake", "reported_status"):
                    if field not in fields:
                        continue
                    raw_value = str(fields[field] or "").strip()
                    if field == "reported_status":
                        value = raw_value if raw_value in status_markers else "unknown"
                        leg["reported_status"] = value
                        if value in status_markers:
                            leg["reported_status_marker"] = status_markers[value]
                        else:
                            leg.pop("reported_status_marker", None)
                    elif field == "odds" and raw_value:
                        value = _decimal(raw_value)
                        if value is None:
                            leg.setdefault("warnings", []).append("invalid manually reviewed odds")
                            continue
                        leg[field] = value
                    else:
                        value = raw_value or None
                        leg[field] = value
                    leg.setdefault("evidence", {})[field] = {
                        "source": "manual_review_field",
                        "media_sha": None,
                        "text": raw_value,
                        "raw": raw_value,
                    }
        if result.get("legs") and result.get("record_type") in {"unknown", "commentary"}:
            result["record_type"] = "tip_card" if len(result["legs"]) == 1 else "text_list"
        explicit_statuses = {leg.get("reported_status") for leg in result.get("legs") or []}
        computed_status = (
            next(iter(explicit_statuses))
            if len(explicit_statuses) == 1 and next(iter(explicit_statuses)) in status_markers
            else "unknown"
        )
        if is_na_step_ahead and result.get("reported_status") in status_markers.values():
            # A lone source marker can settle the express parent while its legs remain unknown.
            has_reviewed_status = any(
                isinstance(fields, dict) and "reported_status" in fields
                for review_key in item["review_keys"]
                for fields in (review_state.get(review_key, {}).get("field_corrections") or {}).values()
            )
            if not has_reviewed_status:
                computed_status = result["reported_status"]
        elif is_makson_plussuet and result.get("reported_status") in status_markers.values():
            # Preserve the explicit source-caption status for a reviewed Makson coupon.
            computed_status = result["reported_status"]
        if ((is_lucky_bets or is_masterdraw) and not any(status in status_markers for status in explicit_statuses)
                and result.get("reported_status") not in status_markers):
            computed_status = None
        if is_tokarev:
            # TOKAREV places explicit outcomes in the Telegram caption, separately
            # from the Fonbet coupon image. Accepted-ticket text in OCR is not a result.
            tokarev_markers = channel_rule.get("status_markers") or MARKERS
            caption_outcome = _tokarev_caption_status(item["texts"], tokarev_markers)
            if caption_outcome:
                marker, caption_status = caption_outcome
                result["reported_status_marker"] = marker
                result["reported_status_evidence"] = {
                    "source": "telegram_caption",
                    "source_message_id": message_id,
                    "raw_status_marker": marker,
                }
                computed_status = caption_status
            elif any(marker in str(caption or "") for marker in tokarev_markers
                     for caption in item["texts"]):
                computed_status = None
                result.setdefault("warnings", []).append("conflicting TOKAREV caption status markers")
            else:
                computed_status = result.get("reported_status") if result.get("reported_status") in status_markers.values() else None
        if is_panpopan:
            # Keep the express status only when it is explicitly printed on the post.
            computed_status = result.get("reported_status")
        if is_masterdraw or is_ameneli:
            computed_status = result.get("author_status") if use_masterdraw_coupon else None
        reviewed_parent_status = result.get("_cyclobetting_reviewed_parent_status")
        if is_cyclobetting and reviewed_parent_status in status_markers:
            computed_status = reviewed_parent_status
        result["reported_status"] = computed_status
        result.pop("_cyclobetting_reviewed_parent_status", None)

        result["source_message_count"] = len(item["saved_ids"])
        result["source_label"] = source
        peer_ids = item.get("source_peer_ids") or set()
        link_peer_id = next(iter(peer_ids)) if len(peer_ids) == 1 else None
        result["source_message_url"] = source_message_link(
            source, message_id, source_username=source.lstrip("@"),
            source_peer_id=link_peer_id,
        ) or f"#{message_id}"
        result["source_post_date"] = next(
            (str(value) for value in item.get("source_dates") or [] if value), None
        )
        if len(peer_ids) == 1:
            result["source_peer_id"] = next(iter(peer_ids))
        elif len(peer_ids) > 1:
            result.setdefault("warnings", []).append("multiple source peer IDs for one Telegram message ID")
            if is_winstreak:
                result["review_needed_fields"] = sorted(set(result.get("review_needed_fields") or []) | {"source_peer_id"})
                result["review_needed"] = True
        result["source_texts"] = item["texts"]
        result["source_images"] = [
            {"media_sha": digest, "ocr_text": block.get("text"), "confidence": block.get("confidence")}
            for digest, block in item["blocks"].items()
        ]

        # Sparse-text OCR frequently isolates a clipped price correctly even
        # when it cannot read Cyrillic. Prefer an exact primary-OCR sequence;
        # use alternate OCR only when every alternate agrees and existing
        # primary prices confirm the same leg order.
        for digest, alternates in (() if use_masterdraw_coupon or is_winstreak else item["ocr_alternates"].items()):
            image_legs = [leg for leg in result.get("legs") or []
                          if (leg.get("evidence", {}).get("market") or {}).get("media_sha") == digest]
            image_legs.sort(key=lambda leg: (leg.get("evidence", {}).get("market", {}).get("line_index", 0)))
            if not image_legs:
                continue
            if is_lucky_bets and all(
                ((leg.get("evidence") or {}).get("odds") or {}).get("source")
                == "reviewed_channel_training_example"
                for leg in image_legs
            ):
                # Reviewed coupon prices supersede sparse OCR, which may mistake a market line for a price.
                continue
            primary_text = (item["blocks"].get(digest) or {}).get("text", "")
            all_text = "\n".join([primary_text, *alternates])
            bonus_match = re.search(r"(?i)экспресс\s+бонус\s*[:：-]?\s*(\d+[.,]\d+)", all_text)
            excluded = {norm(result.get("total_odds"))}
            if bonus_match:
                excluded.add(norm(bonus_match.group(1)))
            if result.get("stake") and result.get("possible_payout"):
                try:
                    gross_ratio = Decimal(str(result["possible_payout"])) / Decimal(str(result["stake"]))
                    excluded.add(norm(format(gross_ratio.quantize(Decimal("0.01")), "f")))
                except (InvalidOperation, ValueError, TypeError, ZeroDivisionError):
                    pass
            # Some slips expose the stake/return pair only as a bare OCR row
            # (for example "2000 - 16 100"). Its quotient is the combined
            # ticket price and must not be assigned to the final leg.
            for amount_row in all_text.splitlines():
                pair = re.search(
                    r"(?<!\d)(\d[\d ]{2,})\s*(?:→|->|[-–—]{1,2})\s*(\d[\d ]{2,})(?!\d)",
                    amount_row,
                )
                if not pair:
                    continue
                try:
                    stake_amount = Decimal(re.sub(r"\s", "", pair.group(1)))
                    return_amount = Decimal(re.sub(r"\s", "", pair.group(2)))
                    ratio = return_amount / stake_amount
                    if Decimal("1.10") <= ratio <= Decimal("100"):
                        excluded.add(norm(format(ratio.quantize(Decimal("0.01")), "f")))
                except (InvalidOperation, ValueError, ZeroDivisionError):
                    continue

            def prices(text: str) -> list[Decimal]:
                values = []
                for raw in _standalone_decimal_lines(text):
                    if norm(raw) in excluded:
                        continue
                    try:
                        value = Decimal(raw)
                    except InvalidOperation:
                        continue
                    if value < Decimal("1.10"):
                        continue
                    values.append(value)
                return values

            primary_prices = prices(primary_text)
            alternate_prices = [prices(alt) for alt in alternates]
            consensus = (alternate_prices[0] if alternate_prices
                         and all(values == alternate_prices[0] for values in alternate_prices)
                         and len(alternate_prices[0]) == len(image_legs) else None)
            single_price_conflict = (
                len(image_legs) == 1
                and len(primary_prices) == 1
                and consensus is not None
                and primary_prices[0] != consensus[0]
            )
            if single_price_conflict:
                # For one-leg slips, a consensus between alternate OCR modes
                # can still be wrong (e.g. 3.85 misread twice as 5.85). Keep
                # the primary reading, but require a reviewed correction.
                image_legs[0].setdefault("warnings", []).append(
                    f"conflicting primary/alternate OCR odds: {primary_prices[0]} vs {consensus[0]}"
                )
            chosen_prices = (
                primary_prices if single_price_conflict
                else consensus or (primary_prices if len(primary_prices) == len(image_legs) else None)
            )
            if chosen_prices is not None:
                evidence_source = "consensus_sparse_ocr" if consensus is not None else "ordered_primary_ocr_prices"
                for leg, value in zip(image_legs, chosen_prices):
                    if norm(leg.get("odds")) != norm(value):
                        leg["odds"] = format(value.normalize(), "f")
                        leg.setdefault("evidence", {})["odds"] = {
                            "source": evidence_source,
                            "media_sha": digest,
                            "text": str(value),
                            "raw": str(value),
                        }
                continue
            missing_indexes = [index for index, leg in enumerate(image_legs) if not leg.get("odds")]
            if (missing_indexes and missing_indexes == list(range(len(missing_indexes)))
                    and len(primary_prices) == len(missing_indexes)):
                for leg, value in zip(image_legs, primary_prices):
                    leg["odds"] = format(value.normalize(), "f")
                    leg.setdefault("evidence", {})["odds"] = {
                        "source": "ordered_primary_ocr_prices",
                        "media_sha": digest,
                        "text": str(value),
                        "raw": str(value),
                    }
                continue

            if (alternate_prices and all(values == alternate_prices[0] for values in alternate_prices)
                    and len(alternate_prices[0]) == len(image_legs)
                    and all(not leg.get("odds") or norm(leg["odds"]) == norm(value)
                            for leg, value in zip(image_legs, alternate_prices[0]))):
                for leg, value in zip(image_legs, alternate_prices[0]):
                    if not leg.get("odds"):
                        leg["odds"] = format(value.normalize(), "f")
                        leg.setdefault("evidence", {})["odds"] = {
                            "source": "consensus_sparse_ocr",
                            "media_sha": digest,
                            "text": str(value),
                            "raw": str(value),
                        }

        # Reuse prior parsed field values only for leg indices that have an
        # explicit reviewed correction and whose original image is present in
        # this rebuild. This preserves vetted human review without importing
        # stale rows or unreviewed parser guesses.
        old = previous.get(message_id)
        current_media_ids = {block.get("media_sha") for block in item["blocks"].values() if block.get("media_sha")}
        if not is_goodzon and old and reviewed_legs.get(message_id) and media_ids(old) & current_media_ids:
            old_legs = old.get("legs") or []
            for index, leg in enumerate(result.get("legs") or []):
                if index not in reviewed_legs[message_id] or index >= len(old_legs):
                    continue
                old_leg = old_legs[index]
                if not isinstance(old_leg, dict):
                    continue
                for field in REUSABLE_FIELDS:
                    if old_leg.get(field):
                        leg[field] = old_leg[field]
                        leg.setdefault("evidence", {})[field] = {
                            "source": "previous_reviewed_record",
                            "text": str(old_leg[field]),
                        }
            if not result.get("stake") and old.get("stake"):
                result["stake"] = old["stake"]

        for correction in corrections:
            if int(correction.get("source_message_id", -1)) != message_id:
                continue
            index = int(correction.get("leg_index", 0))
            legs = result.get("legs") or []
            if index >= len(legs):
                fields = correction.get("fields") or {}
                # A reviewed correction can add a leg the OCR parser missed.
                # Requiring its full identity prevents incomplete guesses from
                # silently becoming bet records.
                if (correction.get("reviewed") and (
                        (fields.get("event") and fields.get("selection") and fields.get("odds"))
                        or (is_status_odds_only and fields.get("odds"))
                )):
                    while len(legs) <= index:
                        legs.append({})
                    leg = {
                        "event": fields.get("event"),
                        "selection": fields.get("selection"),
                        "odds": str(fields["odds"]),
                        "evidence": {
                            "source": "reviewed_correction",
                            "text": (correction.get("evidence") or {}).get(
                                "text", "Explicit reviewed correction for a leg not detected by OCR."
                            ),
                            "media_sha": (correction.get("evidence") or {}).get("media_sha"),
                        },
                    }
                    if fields.get("reported_status"):
                        leg["reported_status"] = fields["reported_status"]
                    legs[index] = leg
                    result["legs"] = legs
                    if not is_status_odds_only:
                        result["record_type"] = "bookmaker_slip"
                else:
                    result.setdefault("warnings", []).append(
                        f"correction leg index {index} not found"
                    )
                    continue
            leg = legs[index]
            fields = correction.get("fields") or {}
            for field, value in fields.items():
                if field == "exclude_from_bet_output":
                    result[field] = bool(value)
                elif field == "ticket_stake":
                    result["stake"] = str(value) if value is not None else None
                elif field == "ticket_total_odds":
                    result["total_odds"] = str(value) if value is not None else None
                elif field == "linked_bet_source_message_id":
                    result.setdefault("linked_bet_source_message_ids", []).append(value)
                elif field in {"record_type"}:
                    result[field] = value
                else:
                    leg[field] = value
                    if is_goodzon and correction.get("reviewed"):
                        leg.setdefault("evidence", {})[field] = {
                            "source": "goodzon_reviewed_field",
                            "raw": value,
                            "media_sha": (correction.get("evidence") or {}).get("media_sha"),
                            "text": (correction.get("evidence") or {}).get("text"),
                        }
            if correction.get("reviewed"):
                leg["reviewed"] = True
                if correction.get("fields", {}).get("odds"):
                    leg["warnings"] = [
                        warning for warning in leg.get("warnings", [])
                        if not warning.startswith("conflicting primary/alternate OCR odds:")
                    ]

        if is_svbet_esports:
            _apply_svbet_reviewed_examples(
                result, message_id, channel_rule.get("training_examples")
            )
        if is_tokarev:
            # Apply the reviewed TOKAREV example last so previous rebuilds and archived gallery edits
            # cannot restore stale markets or drop a manually restored coupon leg.
            _apply_na_step_ahead_examples(
                result, message_id, parse_blocks,
                channel_rule.get("training_examples") or "training-examples/tokarev_2026-11-04.jsonl",
            )

        if is_hockey_bomond:
            _apply_na_step_ahead_examples(
                result, message_id, parse_blocks,
                channel_rule.get("training_examples") or "training-examples/hockey_bomond_2026-11-05.jsonl",
            )
            # Exact reviewed cards replace parser ambiguity for this source post.
            if result.get("training", {}).get("source") == "Хоккейный Бомонд_reviewed_training_example":
                result["missing_or_ambiguous_field_count"] = len(
                    set(result.get("review_needed_fields") or [])
                )

        # Event date comes only from post text/OCR; Telegram publication date stays separate.
        date_blocks = list(item["blocks"].values())
        if parser_profile == "iz_gryazi_v_knyazi":
            date_blocks = [
                block for block in date_blocks
                if not re.search(r"(?im)^\s*(?:сегодня|завтра)\s*,?\s*\d{1,2}:\d{2}",
                                 str(block.get("text") or ""))
            ]
        # A WinStreak coupon's printed timestamp is a placement date. Match dates
        # are populated only by the profile's separately parsed kickoff evidence.
        explicit_match_date = None if is_winstreak else _extract_explicit_match_date(item["texts"], date_blocks)
        if explicit_match_date:
            for leg in result.get("legs") or []:
                if not leg.get("event_date") and not leg.get("match_date"):
                    leg["event_date"] = explicit_match_date
        for leg in result.get("legs") or []:
            if not leg.get("market_period"):
                explicit_period = _explicit_market_period(leg)
                if explicit_period:
                    leg["market_period"] = explicit_period

        # Never infer a selection coefficient from stake and payout.
        if is_rvatbukov:
            _apply_rvatbukov_safety(result, item["texts"])
            _apply_na_step_ahead_examples(
                result, message_id, parse_blocks,
                channel_rule.get("training_examples") or "training-examples/rvatbukov_2026-11-13.jsonl",
            )

        if is_panagea:
            _clean_panagea_result(
                result, item["texts"], channel_rule.get("unit_markers"),
                channel_rule.get("unit_corrections"), message_id,
                channel_rule.get("unit_value_rub")
            )

        result["legs"], duplicate_count = deduplicate_legs(result.get("legs") or [])
        if duplicate_count:
            result.setdefault("warnings", []).append(
                f"collapsed {duplicate_count} repeated OCR leg(s) within this source post"
            )
        if is_na_step_ahead:
            _validate_express_leg_count(result, list(item["blocks"].values()), item["texts"])
        structure, structure_evidence = classify_ticket_structure(
            item["texts"], list(item["blocks"].values()), result
        )
        if is_prognozysegodnya:
            # Keep this editorial profile authoritative after generic review and OCR handling.
            result["legs"] = prognozysegodnya_legs(
                "\n\n".join(item["texts"]), message_id, allow_multiple=True
            )
            leg_count = len(result["legs"])
            result["record_type"] = "tip_card" if leg_count == 1 else ("text_list" if leg_count else "recap")
            result["reported_status"] = None
            result.pop("reported_status_marker", None)
            structure = "single" if leg_count <= 1 else "independent_singles"
            structure_evidence = "Channel profile: explicit recommendations in an editorial post"
        if (is_winstreak and len(result.get("legs") or []) == 1
                and (result.get("training") or {}).get("source", "").startswith("winstreak_")):
            structure, structure_evidence = "single", "WinStreak: one free pick"
            if result.get("record_type") in {"recap", "outcome_recap"}:
                result["record_type"] = "tip_card"
        if is_lucky_bets and result.get("legs"):
            # The channel rule defines every saved post as one express coupon,
            # even when the screenshot omits an explicit "Экспресс" label.
            structure = "express"
            structure_evidence = "LUCKY BETS channel rule: one source post is one express with ordered legs"
        if is_panagea and result.get("legs"):
            structure = "independent_singles" if len(result["legs"]) > 1 else "single"
            structure_evidence = (
                "Panagea rule from 16 reviewed text-list examples: each matchup-pick line is an independent single"
            )
        if use_masterdraw_coupon and result.get("ticket_structure") == "express":
            structure = "express"
            structure_evidence = "@masterdraw coupon with ordered regulation-time draw rows"
        elif is_masterdraw and len(result.get("legs") or []) > 1:
            structure = "express"
            structure_evidence = "DrawXMaster channel rule: reviewed posts contain ordered express legs"
        reviewed_structure = result.pop("_cyclobetting_reviewed_ticket_structure", None)
        if is_cyclobetting and reviewed_structure:
            structure = reviewed_structure
            structure_evidence = "Structure confirmed by reviewed Cyclobetting screenshot examples"
        if is_lucky_bets and result.get("legs"):
            structure = "express"
            structure_evidence = "LUCKY BETS rule: every published coupon is one express parent with linked legs"
        result["ticket_structure"] = structure
        result["ticket_structure_evidence"] = structure_evidence
        if is_ameneli:
            structure = "independent_singles"
            result["ticket_structure"] = structure
            result["ticket_structure_evidence"] = "Ameneli lists each pick as an independent single"
        if structure == "express":
            # Coupon stake and total odds belong to the parent ticket. The legs
            # are selections and must never become separately staked bets.
            for leg in result.get("legs") or []:
                leg.pop("stake", None)
        elif structure == "independent_singles":
            result["stake"] = None
            result["total_odds"] = None
        elif structure == "single" and len(result.get("legs") or []) == 1:
            if not result.get("stake") and result["legs"][0].get("stake"):
                result["stake"] = result["legs"][0]["stake"]
        elif structure == "unknown" and not is_status_odds_only:
            result.setdefault("warnings", []).append("coupon structure is unresolved")

        if is_kedikiim:
            reviewed_corrections = [
                correction for correction in corrections
                if int(correction.get("source_message_id", -1)) == message_id
                and correction.get("reviewed")
            ]
            single_correction = next(
                (correction for correction in reviewed_corrections
                 if correction.get("ticket_structure") == "single"),
                None,
            )
            if single_correction and single_correction.get("keep_only_corrected_legs"):
                kept_indexes = {
                    int(correction.get("leg_index", 0))
                    for correction in reviewed_corrections
                }
                result["legs"] = [
                    leg for index, leg in enumerate(result.get("legs") or [])
                    if index in kept_indexes
                ]
                result["ticket_structure"] = "single"
                result["ticket_structure_evidence"] = "Reviewed single-pick correction"
                result["warnings"] = [
                    warning for warning in result.get("warnings") or []
                    if warning != "coupon structure is unresolved"
                ]

        reviewed_witch_legs = [
            leg for leg in result.get("legs") or []
            if leg.get("reviewed") and all(leg.get(field) for field in ("event", "selection", "odds"))
        ] if message_id in witch_training_ids else []
        if reviewed_witch_legs:
            legs = result["legs"] = reviewed_witch_legs
            result["record_type"] = "bookmaker_slip"
            result["ticket_structure"] = "single" if len(legs) == 1 else "independent_singles"
            result["ticket_structure_evidence"] = "Reviewed Best Sports Witch coupons"
            result["total_odds"] = None
            result["reported_status"] = legs[0].get("reported_status") if len(legs) == 1 else None
            result["reported_status_marker"] = legs[0].get("reported_status_marker") if len(legs) == 1 else None
        if is_goodzon:
            goodzon.apply_profile(result, item, goodzon_reader, channel_rule)
        elif (is_status_odds_only and not reviewed_witch_legs and not is_midasbet and not is_antigol
                and not is_tokarev and not is_family_room_results):
            # These sources export only their marked status and coefficient.
            # Bookmaker-market OCR is not a prediction coefficient.
            all_texts = list(item["texts"]) + [
                str(block.get("text") or "") for block in item["blocks"].values()
            ]
            def find_explicit_coefficients(texts: list[str]) -> list[tuple[str, str]]:
                found = []
                for text in texts:
                    found.extend(
                        (match.group(1).replace(",", "."), match.group(0))
                        for match in re.finditer(
                            r"(?i)\b(?:кф|кэф|коэффициент)\s*[:：]?\s*(\d+[.,]\d+)\b",
                            text,
                        )
                    )
                return found

            def find_svbet_caption_coefficients(texts: list[str]) -> list[tuple[str, str]]:
                if not is_svbet_esports:
                    return []
                pattern = re.compile(
                    r"(?im)^.*?(?P<odds>\d+[.,]\d{1,3})\s*"
                    r"\[\s*\d+\s+флет(?:а|ов)\s*\]\s*(?:✅|❌|🔄|♻️)"
                )
                return [
                    (match.group("odds").replace(",", "."), match.group(0))
                    for text in texts for match in pattern.finditer(text)
                ]

            # The channel post carries the publisher's coefficient. OCR on the
            # attached bookmaker screen can contain unrelated market prices.
            explicit_coefficients = [] if is_tt_elite else find_explicit_coefficients(item["texts"])
            svbet_caption_coefficients = find_svbet_caption_coefficients(item["texts"])
            if svbet_caption_coefficients:
                explicit_coefficients = svbet_caption_coefficients
            kflg_caption_match = None
            if is_kflg_kefology and not explicit_coefficients:
                # KFLG occasionally places its coefficient after the flat amount
                # without a "Кф" prefix. Restrict this to the first, flat-labeled
                # caption line so the unit and settled profit cannot be mistaken for odds.
                kflg_caption_odds = re.compile(
                    r"(?im)^\s*(?:⚽️?\s*)?\d+[.,]\d+\s*фл[еэ]т(?:а|ов)?"
                    r"\s*[.:：-]\s*(?P<odds>\d+[.,]\d{1,3})\s*$"
                )
                for caption_text in item["texts"]:
                    match = kflg_caption_odds.search(caption_text)
                    if match:
                        raw = match.group("odds")
                        normalized = raw.replace(",", ".")
                        if len(normalized.rsplit(".", 1)[-1]) == 1:
                            normalized += "0"
                        kflg_caption_match = (normalized, match.group(0))
                        explicit_coefficients = [kflg_caption_match]
                        break
            if is_infinity:
                caption_coefficients = []
                for text in item["texts"]:
                    caption_coefficients.extend(
                        (match.group(1).replace(",", "."), match.group(0))
                        for match in re.finditer(r"(?i)\bза\s*(\d+[.,]\d{2,3})\b", text)
                    )
                if caption_coefficients:
                    explicit_coefficients = caption_coefficients
            if not is_tt_elite and not explicit_coefficients:
                explicit_coefficients = find_explicit_coefficients([
                    str(block.get("text") or "") for block in item["blocks"].values()
                ])
            cupis_announced_odds = None
            cupis_credit_evidence = None
            if is_cupis:
                credit_pattern = re.compile(
                    r"(?i)(?:кф|кэф|коэффициент)\s*[:：]?\s*(\d+[.,]\d+)"
                    r"(?:(?!\d+[.,]\d+).){0,32}?\bв\s+зач[её]т\b"
                )
                credit_matches = [
                    (match.group(1).replace(",", "."), match.group(0))
                    for text in item["texts"] for match in credit_pattern.finditer(text)
                ]
                credit_values = {value for value, _ in credit_matches}
                if len(credit_values) == 1:
                    coefficient = next(iter(credit_values))
                    cupis_credit_evidence = credit_matches[0][1]
                    cupis_announced_odds = next(
                        (value for value, _ in explicit_coefficients if value != coefficient),
                        None,
                    )
                    explicit_coefficients = [(coefficient, cupis_credit_evidence)]
            coefficient_values = {value for value, _ in explicit_coefficients}
            coefficient = next(iter(coefficient_values)) if len(coefficient_values) == 1 else None
            highlighted_odds_values = {
                str(block.get("highlighted_odds")).replace(",", ".")
                for block in item["blocks"].values()
                if block.get("highlighted_odds")
            }
            if is_tt_elite:
                # A TT Elite card must contain exactly one price-bearing image.
                highlighted_odds_values = {
                    v for v in highlighted_odds_values
                    if re.fullmatch(r"\d{1,2}\.\d{1,3}", v)
                    and Decimal("1.01") <= Decimal(v) <= Decimal("100")
                } if len(item["blocks"]) == 1 else set()
            used_highlighted_odds = False
            if (channel_rule.get("odds_strategy") and not coefficient and not explicit_coefficients
                    and len(highlighted_odds_values) == 1):
                coefficient = next(iter(highlighted_odds_values))
                coefficient_values = {coefficient}
                used_highlighted_odds = True

            reported_outcomes = result.get("reported_outcomes") or []
            caption_outcomes = [
                outcome for outcome in reported_outcomes
                if outcome.get("source") == "telegram_text"
            ]
            status_evidence = caption_outcomes if is_tt_elite else (caption_outcomes or reported_outcomes)
            statuses = {
                outcome.get("reported_status")
                for outcome in status_evidence
                if outcome.get("reported_status") in MARKERS
            }
            if channel_rule.get("status_markers"):
                # Channel-specific result markers are reusable profile rules.
                for text in (item["texts"] if is_tt_elite else all_texts):
                    for marker, outcome in channel_rule["status_markers"].items():
                        if marker not in text:
                            continue
                        statuses.add(outcome)
                        status_evidence.append({
                            "reported_status": outcome,
                            "source": "channel_profile_status_marker",
                            "text": marker,
                            "evidence": [marker],
                        })
            # Repeating/return arrows denote a refunded pick.
            caption = "\n".join(item["texts"])
            if re.search(r"(?:🔁|🔄|↩️?|↪️?)", caption):
                statuses.add("REFUND")
            status = next(iter(statuses)) if len(statuses) == 1 else None
            status_item = next(
                (outcome for outcome in status_evidence
                 if outcome.get("reported_status") == status),
                {},
            )

            if is_tt_elite:
                _apply_na_step_ahead_examples(
                    result, message_id, list(item["blocks"].values()),
                    channel_rule.get("training_examples") or "training-examples/tt_elite_analytics_2026-11-01_2026-11-09.jsonl",
                )
            source_legs = result.get("legs") or []
            candidate_legs = [
                leg for leg in source_legs
                if leg.get("event") and leg.get("selection")
            ]
            if is_tt_elite or is_status_odds_only:
                # A manually confirmed coefficient must override OCR and survive
                # status-only compaction even when event/selection were not read.
                reviewed_odds = {}
                for leg in source_legs:
                    value = str(leg.get("odds") or "").strip().replace(",", ".")
                    evidence = (leg.get("evidence") or {}).get("odds") or {}
                    if value and (leg.get("reviewed") or evidence.get("source") in {
                            "manual_review_field", "reviewed_correction",
                            "previous_reviewed_record", "reviewed_channel_training_example"}):
                        try:
                            reviewed_odds.setdefault(
                                format(Decimal(value).normalize(), "f"), value
                            )
                        except (InvalidOperation, ValueError):
                            continue
                if len(reviewed_odds) == 1 and not (is_svbet_esports and svbet_caption_coefficients):
                    coefficient = next(iter(reviewed_odds.values()))
                    coefficient_values = {coefficient}
                    used_highlighted_odds = False
            selected_leg = next(
                (leg for leg in candidate_legs
                 if coefficient and norm(leg.get("odds")) == norm(coefficient)),
                candidate_legs[0] if candidate_legs else {},
            )
            # Some channel profiles publish the coefficient only in the
            # attached bookmaker screenshot. Reuse OCR only when it yields one
            # distinct parsed coefficient, avoiding unrelated board prices.
            if not is_tt_elite and channel_rule.get("odds_strategy") and not coefficient:
                odds_legs = [leg for leg in (candidate_legs or source_legs) if leg.get("odds")]
                parsed_coefficients = {
                    str(leg.get("odds")).replace(",", ".")
                    for leg in odds_legs
                }
                if len(parsed_coefficients) == 1:
                    coefficient = next(iter(parsed_coefficients))
                    selected_leg = next(
                        (leg for leg in odds_legs
                         if norm(leg.get("odds")) == norm(coefficient)),
                        selected_leg,
                    )
            caption_selection = None
            for text in item["texts"]:
                match = re.search(
                    r"(?im)^.*?(?:ставка|прогноз)\s*[:：]\s*(.+?)\s*$", text
                )
                if match:
                    caption_selection = match.group(1).strip()
                    break
            full_event = selected_leg.get("event")
            full_selection = caption_selection or selected_leg.get("selection")

            compact_leg = {
                "odds": coefficient,
                "reported_status": status,
                "reported_status_marker": MARKERS.get(status),
                "evidence": {},
                "warnings": [],
            }
            for metadata_field in ("event_date", "market_period"):
                if selected_leg.get(metadata_field):
                    compact_leg[metadata_field] = selected_leg[metadata_field]
            if coefficient:
                source_match = next(
                    (match for text in all_texts
                     for match in re.finditer(
                         r"(?i)\b(?:кф|кэф|коэффициент)\s*[:：]?\s*(\d+[.,]\d+)\b",
                         text,
                     )
                     if match.group(1).replace(",", ".") == coefficient),
                    None,
                )
                if is_svbet_esports:
                    source_match = next(
                        (match.group(0) for text in item["texts"]
                         for match in re.finditer(
                             r"(?im)^.*?\d+[.,]\d{1,3}\s*\[\s*\d+\s+флет(?:а|ов)\s*\]\s*(?:✅|❌|🔄|♻️).*?$",
                             text,
                         )
                         if coefficient in match.group(0).replace(",", ".")),
                        source_match,
                    )
                if is_infinity:
                    source_match = next(
                        (match for text in item["texts"]
                         for match in re.finditer(r"(?i)\bза\s*(\d+[.,]\d{2,3})\b", text)
                         if match.group(1).replace(",", ".") == coefficient),
                        source_match,
                    )
                if is_kflg_kefology and kflg_caption_match:
                    source_match = kflg_caption_match[1]
                compact_leg["evidence"]["odds"] = {
                    "source": ("cupis_credit_coefficient" if cupis_credit_evidence else
                               "svbet_caption_coefficient" if is_svbet_esports and svbet_caption_coefficients else
                               "kflg_caption_coefficient" if is_kflg_kefology and kflg_caption_match else
                               "tt_elite_selected_market_cell" if used_highlighted_odds else
                               "infinity_caption_coefficient" if is_infinity else
                               "tt_elite_screenshot_or_caption_coefficient" if is_tt_elite else
                               "kedikiim_explicit_coefficient" if is_kedikiim else
                               "reviewed_channel_training_example"
                               if (((selected_leg.get("evidence") or {}).get("odds") or {}).get("source")
                                   == "reviewed_channel_training_example")
                               else "cupis_explicit_coefficient"),
                    "media_sha": (
                        ((selected_leg.get("evidence") or {}).get("odds") or {}).get("media_sha")
                        if (((selected_leg.get("evidence") or {}).get("odds") or {}).get("source")
                            == "reviewed_channel_training_example")
                        else next(
                            (digest for digest, block in item["blocks"].items()
                             if used_highlighted_odds
                             and str(block.get("highlighted_odds") or "").replace(",", ".") == coefficient),
                            None,
                        )
                    ),
                    "text": (f"Зачётный коэффициент из подписи: {cupis_credit_evidence}" if cupis_credit_evidence else
                             f"Коэффициент из подписи: {source_match}" if (is_svbet_esports and svbet_caption_coefficients) or (is_kflg_kefology and kflg_caption_match) else
                             f"Выбранное светлое поле рынка на скриншоте: {coefficient}" if is_tt_elite and used_highlighted_odds else
                             f"Выделенное значение коэффициента на скриншоте: {coefficient}" if used_highlighted_odds else
                             f"Единственный коэффициент в OCR скриншота: {coefficient}"
                             if channel_rule.get("odds_strategy") else
                             source_match.group(0) if source_match else f"Кф: {coefficient}"),
                    "raw": coefficient,
                }
                if is_tt_elite:
                    verified_evidence = (selected_leg.get("evidence") or {}).get("odds") or {}
                    if verified_evidence.get("source") in {"reviewed_channel_training_example", "manual_review_field",
                                                          "reviewed_correction", "previous_reviewed_record"}:
                        compact_leg["evidence"]["odds"] = {**verified_evidence, "raw": coefficient}
                        for field in ("event", "selection", "market", "event_date", "market_period"):
                            if selected_leg.get(field):
                                compact_leg[field] = selected_leg[field]
                if cupis_announced_odds:
                    compact_leg["announced_odds"] = cupis_announced_odds
                    compact_leg["credited_odds"] = coefficient
            if status:
                compact_leg["evidence"]["status"] = {
                    "source": status_item.get("source", "cupis_post_status"),
                    "media_sha": status_item.get("media_sha"),
                    "line_index": status_item.get("line_index"),
                    "text": status_item.get("text"),
                    "markers": status_item.get("evidence") or [],
                }
            if len(coefficient_values) > 1:
                compact_leg["warnings"].append("conflicting explicit status-only channel coefficients")
            if len(statuses) > 1:
                compact_leg["warnings"].append("conflicting status markers")
            if status not in MARKERS and not is_infinity:
                fallback_fields = channel_rule.get("unsettled_fields") or ["event", "selection"]
                if "event" in fallback_fields:
                    compact_leg["event"] = full_event
                if "selection" in fallback_fields:
                    compact_leg["selection"] = full_selection
                if selected_leg.get("market"):
                    compact_leg["market"] = selected_leg["market"]
            result["legs"] = [compact_leg]
            result["reported_status"] = status if status in MARKERS else "unknown"
            if status in MARKERS:
                result["reported_status_marker"] = MARKERS[status]
            else:
                result.pop("reported_status_marker", None)
            result["record_type"] = "tip_card"
            result["ticket_structure"] = "single"
            result["ticket_structure_evidence"] = "Status-only channel export: explicit status and coefficient"
        if is_na_step_ahead:
            _apply_na_step_ahead_status_sequence(
                result, item["texts"], message_id, item["review_keys"], review_state
            )
            # This channel's stake amounts are intentionally excluded from all outputs.
            result["stake"] = None
            (result.get("evidence") or {}).pop("stake", None)
            for channel_leg in result.get("legs") or []:
                channel_leg["stake"] = None
                (channel_leg.get("evidence") or {}).pop("stake", None)

        if channel_rule.get("express_legs_as_singles") and result.get("ticket_structure") == "express":
            # Keep each express leg available as its own single selection without
            # copying the combined express stake or parent-only settlement.
            result["express_leg_singles"] = [
                {
                    "record_type": "tip_card",
                    "ticket_structure": "single",
                    "origin": "express_leg",
                    "parent_source_message_id": message_id,
                    "leg_index": index,
                    "leg_number": index,
                    "ticket_id": leg.get("ticket_id") or result.get("ticket_id"),
                    "parent_ticket_id": result.get("ticket_id"),
                    "event": leg.get("event"),
                    "selection": leg.get("selection"),
                    "selection_display": leg.get("selection_display"),
                    "market_interpretation": leg.get("market_interpretation"),
                    "market_period_evidence": leg.get("market_period_evidence"),
                    "odds": leg.get("odds"),
                    "stake": None,
                    "reported_status": leg.get("reported_status"),
                    "reported_status_marker": leg.get("reported_status_marker"),
                    "author_status": leg.get("author_status"),
                    "verified_outcome": leg.get("verified_outcome"),
                    "verified_score": leg.get("verified_score"),
                    "match_date": leg.get("match_date"),
                    "market_period": leg.get("market_period"),
                    "verification_source": leg.get("verification_source"),
                }
                for index, leg in enumerate(result.get("legs") or [], 1)
            ]
        if is_svbet_esports:
            # Apply reviewed picks last so generic OCR/status inference cannot
            # turn 🔄 into REFUND or collapse two picks from one source post.
            _apply_svbet_caption_structure(result, item["texts"])
            _apply_svbet_reviewed_examples(
                result, message_id, channel_rule.get("training_examples"),
                channel_rule.get("reviewed_training_examples"),
            )
        if is_morskoy_forecast:
            _apply_na_step_ahead_examples(
                result, message_id, parse_blocks,
                channel_rule.get("training_examples") or "training-examples/morskoy_2026-11-07.jsonl",
            )
            ignored_money_fields = ("stake", "possible_payout", "possible_winnings", "potential_return", "amount", "amount_raw")
            for field in ignored_money_fields:
                result.pop(field, None)
                (result.get("evidence") or {}).pop(field, None)
            for trained_leg in result.get("legs") or []:
                for field in ignored_money_fields:
                    trained_leg.pop(field, None)
                    (trained_leg.get("evidence") or {}).pop(field, None)
        if is_podzemskiy_nba_single:
            _apply_na_step_ahead_examples(
                result, message_id, parse_blocks,
                channel_rule.get("training_examples") or "training-examples/podzemskiy_2026-11-07.jsonl",
            )
            ignored_money_fields = ("stake", "possible_payout", "possible_winnings", "potential_return", "amount", "amount_raw")
            for field in ignored_money_fields:
                result.pop(field, None)
                (result.get("evidence") or {}).pop(field, None)
            for trained_leg in result.get("legs") or []:
                for field in ignored_money_fields:
                    trained_leg.pop(field, None)
                    (trained_leg.get("evidence") or {}).pop(field, None)
        if is_vip5_flats:
            _apply_vip5_flats_examples(
                result, message_id, parse_blocks,
                channel_rule.get("training_examples") or "training-examples/vip5_flats_2026-11-08.jsonl",
            )
            for money_field in ("stake", "possible_payout", "possible_winnings", "potential_return", "amount", "amount_raw"):
                result.pop(money_field, None)
                (result.get("evidence") or {}).pop(money_field, None)
            for leg in result.get("legs") or []:
                for money_field in ("stake", "possible_payout", "possible_winnings", "potential_return", "amount", "amount_raw"):
                    leg.pop(money_field, None)
                    (leg.get("evidence") or {}).pop(money_field, None)
        if is_vip_room_account2_single:
            _apply_na_step_ahead_examples(
                result, message_id, parse_blocks,
                channel_rule.get("training_examples") or "training-examples/vip_room_2026-11-07.jsonl",
            )
            for money_field in ("stake", "possible_payout", "possible_winnings", "potential_return", "amount", "amount_raw"):
                result.pop(money_field, None)
                (result.get("evidence") or {}).pop(money_field, None)
            for leg in result.get("legs") or []:
                for money_field in ("stake", "possible_payout", "possible_winnings", "potential_return", "amount", "amount_raw"):
                    leg.pop(money_field, None)
                    (leg.get("evidence") or {}).pop(money_field, None)
        results.append(result)

    if is_na_step_ahead:
        results = _apply_na_step_ahead_multi_coupon_examples(results, grouped, channel_rule, source)

    if is_faktor_article_singles:
        results = _apply_faktor_reviewed_examples(results, grouped, channel_rule, source)
    if is_remaining_favorites_profile:
        results = _apply_remaining_favorites_examples(results, grouped, channel_rule, source)

    # Reapply text-authoritative profiles after historical examples so the current
    # saved caption remains the source of truth for this batch.
    if is_faktor_article_singles or parser_profile == "quickintent":
        for record in results:
            message_id = int(record.get("source_message_id") or -1)
            texts = (grouped.get(message_id) or {}).get("texts") or []
            if is_faktor_article_singles:
                _apply_faktor_caption_pick(record, texts)
            else:
                _apply_quickintent_caption(record, texts)
    if is_family_room_results:
        for record in results:
            message_id = int(record.get("source_message_id") or -1)
            texts = record.get("source_texts") or (grouped.get(message_id) or {}).get("texts") or []
            _apply_family_room_recap(record, texts)
    if is_vip_room_account2_single:
        for record in results:
            message_id = int(record.get("source_message_id") or -1)
            texts = (grouped.get(message_id) or {}).get("texts") or []
            caption_marker = next((text.strip() for text in texts
                                   if re.fullmatch(r"(?:✅+|❌+)", text.strip())), None)
            if caption_marker:
                status = "WIN" if caption_marker.startswith("✅") else "LOSS"
                record["reported_status"] = status
                record["reported_status_marker"] = "✅" if status == "WIN" else "❌"
                for leg in record.get("legs") or []:
                    leg["reported_status"] = status
                    leg["reported_status_marker"] = record["reported_status_marker"]

    learned_aliases = learn_reviewed_aliases(corrections, raw_legs_by_id)
    learned_aliases_applied = apply_reviewed_aliases(results, learned_aliases)

    by_id = {item["source_message_id"]: item for item in results}
    linked = 0
    unmatched_updates = []
    if is_goodzon:
        goodzon_reports, linked, unmatched_updates = goodzon.link_reports(results)
    for recap in ([] if is_goodzon else results):
        references = recap.get("telegram_references") or []
        outcomes = recap.get("reported_outcomes") or []
        # Unlinked receipt posts are handled below by exact event+market+odds
        # settlement matching. Only Telegram-linked updates belong here.
        if references and outcomes:
            statuses = {item.get("reported_status") for item in outcomes}
            if (len(references) != 1 or references[0].get("channel") != source.lstrip("@").casefold()
                    or len(statuses) != 1 or next(iter(statuses)) not in MARKERS):
                unmatched_updates.append({
                    "source_message_id": recap["source_message_id"],
                    "references": references,
                    "outcomes": outcomes,
                    "reason": "reference/channel/status is not uniquely attributable",
                })
                continue
            target = by_id.get(int(references[0]["message_id"]))
            if not target or not target.get("legs") or target.get("record_type") in ("recap", "outcome_recap"):
                unmatched_updates.append({
                    "source_message_id": recap["source_message_id"],
                    "references": references,
                    "outcomes": outcomes,
                    "reason": "referenced source post has no parsed bet legs",
                })
                continue
            status = next(iter(statuses))
            direct = {leg.get("reported_status") for leg in target["legs"]
                      if leg.get("reported_status") in MARKERS}
            if any(existing != status for existing in direct):
                target["reported_status"] = "unknown"
                target.setdefault("warnings", []).append("conflicting direct and linked outcome evidence")
            else:
                target["reported_status"] = status
                target["reported_status_marker"] = MARKERS[status]
                for leg in target["legs"]:
                    if leg.get("reported_status") not in MARKERS:
                        leg["reported_status"] = status
                        leg["reported_status_marker"] = MARKERS[status]
            target.setdefault("linked_outcomes", []).append({
                "reported_status": status,
                "reported_status_marker": MARKERS[status],
                "source_message_id": recap["source_message_id"],
                "reference": references[0],
                "evidence": outcomes,
            })
            linked += 1

    # Settlement posts with an attached winning ticket may have no Telegram
    # link. Transfer only when event, odds, and market identify one unique leg.
    cross_linked = 0
    bet_targets = [r for r in results if r.get("legs") and r.get("record_type") not in ("recap", "outcome_recap")]
    for recap in ([] if is_goodzon else results):
        if recap.get("record_type") not in ("recap", "outcome_recap"):
            continue
        for result_leg in recap.get("legs") or []:
            status = result_leg.get("reported_status")
            event, odds = result_leg.get("event"), result_leg.get("odds")
            if status not in MARKERS or not event or not odds:
                continue
            market = result_leg.get("market") or result_leg.get("selection")
            candidates = []
            for target in bet_targets:
                for index, leg in enumerate(target.get("legs") or []):
                    if (norm(leg.get("event")) == norm(event)
                            and norm(leg.get("odds")) == norm(odds)
                            and norm(leg.get("market") or leg.get("selection")) == norm(market)):
                        candidates.append((target, index))
            if len(candidates) != 1:
                continue
            target, index = candidates[0]
            leg = target["legs"][index]
            if leg.get("reported_status") not in (None, status):
                target.setdefault("warnings", []).append("conflicting settlement evidence across posts")
                continue
            leg["reported_status"] = status
            leg["reported_status_marker"] = MARKERS[status]
            target.setdefault("linked_outcomes", []).append({
                "reported_status": status,
                "reported_status_marker": MARKERS[status],
                "source_message_id": recap["source_message_id"],
                "matched_leg_index": index,
                "match": {"event": event, "market": market, "odds": odds},
                "evidence": result_leg.get("evidence", {}).get("status"),
            })
            cross_linked += 1

    solovyev_examples_applied = 0
    if parser_profile in {"solovyev_project", "bmb_big", "lucky_bets_main", "nenazavode", "timeofsnooker", "dvoynik", "dodep_bet", "iz_gryazi_v_knyazi"}:
        results, solovyev_examples_applied = _apply_solovyev_reviewed_examples(
            results, channel_rule.get("training_examples"),
            set(grouped) if parser_profile in {"dodep_bet", "iz_gryazi_v_knyazi"} else None,
        )

    if parser_profile == "dodep_bet":
        replaced_ids = {post_id for record in results if record.get("reviewed")
                        for post_id in record.get("duplicate_source_message_ids", [])}
        results = sorted(
            (record for record in results if record.get("source_message_id") not in replaced_ids),
            key=lambda record: record.get("source_message_id") or 0,
        )

    if parser_profile == "bmb_big":
        change_pattern = re.compile(
            r"(?<![\d.,])(\d+[.,]\d+)\s*(?:→|->|>)\s*(\d+[.,]\d+)(?![\d.,])"
        )
        for record in results:
            legs = record.get("legs") or []
            blocks = (grouped.get(record.get("source_message_id")) or {}).get("blocks") or {}
            if record.get("ticket_structure") != "single" or len(legs) != 1 or len(blocks) != 1:
                continue
            text = str(next(iter(blocks.values())).get("text") or "")
            changes = set(change_pattern.findall(text))
            if len(changes) != 1:
                continue
            before, after = (value.replace(",", ".") for value in changes.pop())
            leg = legs[0]
            current = str(leg.get("odds") or "").replace(",", ".")
            if current and current not in {before, after}:
                continue
            leg.update(odds=after, accepted_odds=after, alternate_odds=before,
                       odds_before=before, odds_after=after)
            record["review_needed_fields"] = [
                field for field in record.get("review_needed_fields") or []
                if field not in {"odds_acceptance", "odds"}
            ]

    if parser_profile == "draw_master_dmfdp":
        results = _draw_master_singles(results, grouped)
    elif parser_profile == "antigol_nastolka_tt":
        results = _antigol_nastolka_tt_singles(results, grouped)
    elif parser_profile == "haos_controll":
        results = _haos_controll_singles(grouped, channel_rule)

    if channel_rule.get("prefer_highest_duplicate_express_odds"):
        results = _prefer_highest_duplicate_express_odds(results)

    results = _expand_explicit_express_singles(results, grouped, channel_rule)

    # Rebuild express-leg singles after aliases and linked updates so both views use the same final leg objects.
    if (is_na_step_ahead or is_lucky_bets or is_masterdraw) and channel_rule.get("express_legs_as_singles"):
        copied_leg_fields = (
            "event", "selection", "selection_display", "market_interpretation", "odds",
            "reported_status", "reported_status_marker", "author_status", "verified_outcome",
            "verified_score", "match_date", "market_period", "market_period_evidence",
            "verification_source", "verification_source_url", "verification_note",
        )
        for parent in results:
            if parent.get("ticket_structure") != "express":
                continue
            parent["express_leg_singles"] = [
                {
                    "record_type": "tip_card",
                    "ticket_structure": "single",
                    "origin": "express_leg",
                    "parent_source_message_id": parent.get("source_message_id"),
                    "leg_index": index,
                    "leg_number": index,
                    "ticket_id": leg.get("ticket_id") or parent.get("ticket_id"),
                    "parent_ticket_id": parent.get("ticket_id"),
                    **({"coupon_number": parent.get("coupon_number")} if use_masterdraw_coupon else {}),
                    "stake": leg.get("stake") if is_masterdraw and (leg.get("evidence") or {}).get("stake") else None,
                    **{field: leg.get(field) for field in copied_leg_fields},
                }
                for index, leg in enumerate(parent.get("legs") or [], 1)
            ]

    if is_lucky_bets and channel_rule.get("express_leg_records_field"):
        for parent in results:
            _apply_lucky_bets_coupon_schema(parent)

    if is_kflg_kefology:
        training_files = [
            channel_rule.get("training_examples"),
            *(channel_rule.get("historical_training_examples") or []),
        ]
        reviewed_examples = {}
        repository_root = Path(__file__).resolve().parents[1]
        for relative in training_files:
            if not relative:
                continue
            training_path = repository_root / str(relative)
            for example in read_jsonl(training_path):
                if example.get("reviewed") and example.get("source_message_id") is not None:
                    reviewed_examples[int(example["source_message_id"])] = example
        for record in results:
            message_id = int(record.get("source_message_id") or -1)
            example = reviewed_examples.get(message_id)
            if not example:
                continue
            expected_media = {str(value) for value in (
                example.get("media_sha256") if isinstance(example.get("media_sha256"), list)
                else [example.get("media_sha256")]
            ) if value}
            actual_media = {
                str(image.get("media_sha")) for image in record.get("source_images") or []
                if image.get("media_sha")
            }
            if expected_media and not expected_media.intersection(actual_media):
                continue
            fields = example.get("fields") or {}
            legs = record.get("legs") or []
            if len(legs) != 1 or example.get("leg_index", 0) != 0:
                continue
            leg = legs[0]
            for field in ("odds", "reported_status"):
                if fields.get(field) is not None:
                    leg[field] = str(fields[field])
            if fields.get("reported_status") in MARKERS:
                marker = fields.get("reported_status_marker") or MARKERS[fields["reported_status"]]
                leg["reported_status_marker"] = marker
                record["reported_status"] = fields["reported_status"]
                record["reported_status_marker"] = marker
            if fields.get("odds") is not None:
                evidence = {
                    "source": "reviewed_channel_training_example",
                    "text": example.get("caption") or "Verified KFLG caption and saved-post image.",
                    "raw": str(fields["odds"]),
                    "media_sha": next(iter(expected_media.intersection(actual_media)), None),
                }
                leg.setdefault("evidence", {})["odds"] = evidence
                leg["reviewed"] = True
            if fields.get("reported_status") is not None:
                leg.setdefault("evidence", {})["status"] = {
                    "source": "reviewed_channel_training_example",
                    "text": example.get("caption") or "Verified KFLG caption marker.",
                    "markers": [fields.get("reported_status_marker") or MARKERS[fields["reported_status"]]],
                }
            record["ticket_structure"] = example.get("ticket_structure") or "single"
            record["record_type"] = example.get("record_type") or "tip_card"
            record["reviewed"] = True
            record["training"] = {"source": "reviewed_favorites_training_example"}
            record["review_needed_fields"] = [
                field for field in record.get("review_needed_fields") or []
                if field != "odds"
            ]
            record["review_needed"] = bool(
                record["review_needed_fields"] or record.get("warnings")
                or any(leg.get("warnings") for leg in legs)
            )

    dodep_bound_records_applied = 0
    dodep_layout_rows = []
    if dodep_reviewed_path is not None:
        results, dodep_bound_records_applied = dodep_reviewed.apply_bound_reviews(
            posts, results, bound_dodep_examples, posts_path.parent / "media", require_all=True,
        )
    elif parser_profile == "dodep_bet":
        # Do not overwrite historical exact reviews, explicitly suppressed
        # historical duplicates, or an operator's current gallery corrections.
        legacy_path = Path(__file__).resolve().parents[1] / channel_rule["training_examples"]
        legacy_ids = {row.get("source_message_id") for row in read_jsonl(legacy_path)}
        manual_ids = {int(row["source_message_id"]) for row in corrections
                      if row.get("source_message_id") is not None}
        manual_ids.update(pid for pid, group in grouped.items() if any(
            (review_state.get(key, {}).get("ocr_corrections") or
             review_state.get(key, {}).get("field_corrections"))
            for key in group["review_keys"]))
        protected_ids = legacy_ids | replaced_ids | manual_ids
        pending = [post for post in posts if post.get("source_message_id") not in protected_ids]
        if pending:
            # The trained model runs on actual image bytes and never opens a
            # reviewed coupon answer file. OCR failures cannot fall back to a
            # plausible-looking generic result. The old exact archive path is
            # available only via the already accepted --dodep-reviewed option.
            dodep_layout_rows = dodep_layout.read_layouts_batched(
                pending, posts_path.parent / "media", DODEP_DIGIT_PROTOTYPES,
            )
            layout_ids = {row["source_message_id"] for row in dodep_layout_rows}
            if layout_ids != {row["source_message_id"] for row in pending}:
                raise ValueError("Incomplete Dodep learned layout coverage")
            results = sorted(
                [r for r in results if r.get("source_message_id") not in layout_ids]
                + [dodep_layout.as_rebuild_record(row) for row in dodep_layout_rows],
                key=lambda r: r.get("source_message_id") or 0,
            )
            # Generic recap inference was superseded for these posts; count
            # retained links only, and keep new embedded/report evidence separate.
            linked = sum("reference" in link for r in results for link in r.get("linked_outcomes", []))
            cross_linked = sum("matched_leg_index" in link for r in results for link in r.get("linked_outcomes", []))

    bets = []
    record_type_counts: dict[str, int] = defaultdict(int)
    records_without_bets = []
    for item in results:
        record_type_counts[str(item.get("record_type") or "unclassified")] += 1
        if parser_profile == "dodep_bet" and (
                item.get("training") or {}).get("source") == "dodep_evidence_bound_review":
            # Fully reviewed source fields and unresolved source flags supersede
            # generic OCR heuristics; do not reinterpret a visible coupon.
            bets.append(item)
            continue
        if parser_profile == "dodep_bet" and item.get("layout_method") == dodep_layout.METHOD:
            if item.get("exclude_from_bet_output"):
                records_without_bets.append({"source_message_id": item["source_message_id"],
                                             "record_type": item["record_type"]})
            else:
                bets.append(item)
            continue
        if is_makson_plussuet:
            if item.get("record_type") in ("recap", "outcome_recap", "outcome_update", "settlement_update"):
                item["exclude_from_bet_output"] = True
            # Keep explicit author-reported status markers; remove only externally verified outcomes.
            for field in ("verified_ticket_status", "verified_status_source", "verified_outcome",
                          "verified_score", "match_date", "verification_source",
                          "verification_source_url", "verification_note", "linked_outcomes",
                          "outcome_update_source_message_id"):
                item.pop(field, None)
            for leg in item.get("legs") or []:
                for field in ("verified_outcome", "verified_score", "match_date",
                              "verification_source", "verification_source_url", "verification_note"):
                    leg.pop(field, None)
        # Potential winnings are not part of the requested bet record. They
        # remain available during parsing for coefficient recovery, then are
        # removed along with message-level conflicts caused by multiple
        # independent bets in one Telegram post.
        item.pop("possible_payout", None)
        item_evidence = item.get("evidence") or {}
        item_evidence.pop("possible_payout", None)
        item["warnings"] = [
            warning for warning in item.get("warnings", [])
            if not warning.startswith("ambiguous possible_payout:")
        ]
        if parser_profile == "quickintent":
            item["warnings"] = [
                warning for warning in item["warnings"]
                if not re.search(r"(?i)(?:stake|ставк|payout|выплат)", warning)
            ]
        if not item["warnings"]:
            item.pop("warnings", None)
        for leg in item.get("legs") or []:
            leg.pop("possible_payout", None)
            (leg.get("evidence") or {}).pop("possible_payout", None)
        if is_winstreak:
            total_odds = _decimal(item.get("total_odds"))
            if total_odds and Decimal(total_odds) <= Decimal("1.00"):
                item["total_odds"] = None
            for leg in item.get("legs") or []:
                odds = _decimal(leg.get("odds"))
                if odds and Decimal(odds) > Decimal("1.00"):
                    leg.pop("odds_absence_confirmed", None)
                    leg["warnings"] = [
                        warning for warning in leg.get("warnings") or []
                        if warning != "odds not stated in post or uniquely readable ticket"
                    ]
                else:
                    leg["odds"] = None
        if is_kedikiim:
            item["legs"] = [
                leg for leg in item.get("legs") or []
                if any(leg.get(field) for field in ("event", "selection", "odds", "reported_status"))
            ]
        if item.get("exclude_from_bet_output"):
            continue
        if use_masterdraw_coupon and item.get("ticket_structure") == "express":
            if not item.get("total_odds"):
                item["review_needed_fields"] = sorted(set(item.get("review_needed_fields") or []) | {"total_odds"})
            if not item.get("legs"):
                bets.append(item)
                continue
        if item.get("legs") and (
                is_status_odds_only or is_vseprosport or item.get("record_type") not in ("recap", "outcome_recap")):
            if is_status_odds_only:
                missing = []
                for leg in item["legs"]:
                    if not leg.get("odds"):
                        missing.append("odds")
                    if leg.get("reported_status") not in MARKERS:
                        if is_infinity:
                            missing.append("reported_status")
                        elif is_antigol and leg.get("source_bet_id") is not None:
                            missing.append("reported_status")
                        else:
                            if not leg.get("event"):
                                missing.append("event")
                            if not leg.get("selection"):
                                missing.append("selection")
                relevant_warnings = any(
                    re.search(r"(?i)(?:odds|коэф|коэффициент|outcome marker|статус|результат)",
                              str(warning))
                    for leg in item["legs"]
                    for warning in leg.get("warnings") or []
                )
                if is_tokarev or is_goodzon:
                    reviewed_tokarev = is_tokarev and all(
                        all((leg.get("evidence", {}).get(field) or {}).get("source")
                            == "reviewed_channel_training_example"
                            for field in ("event", "market", "odds"))
                        for leg in item["legs"]
                    )
                    if reviewed_tokarev:
                        missing.extend(
                            field for leg in item["legs"]
                            for field in ("event", "market", "selection", "odds")
                            if not leg.get(field)
                        )
                    else:
                        missing.extend(item.get("review_needed_fields") or [])
                item["review_needed"] = bool(missing or relevant_warnings)
                if any("conflicting status markers" in warning.casefold()
                       for leg in item["legs"] for warning in (leg.get("warnings") or [])):
                    missing.append("reported_status")
                item["review_needed_fields"] = sorted(set(missing))
                bets.append(item)
                continue
            missing = sorted({field for leg in item["legs"] for field in ("event", "selection", "odds")
                              if not leg.get(field) and not (field == "odds" and (
                                  leg.get("odds_optional")
                                  or (is_winstreak and leg.get("odds_absence_confirmed"))
                              ))})
            for leg in item["legs"]:
                leg.pop("odds_optional", None)
            if not (is_vseprosport or is_kedikiim) and item.get("ticket_structure") == "unknown":
                missing.append("ticket_structure")
            if is_prognozysegodnya:
                missing.extend(field for field in ("event_date", "event_time_raw")
                               if any(not leg.get(field) for leg in item["legs"]))
            if item.get("unresolved_coupon_count"):
                missing.append("additional_coupon")
            if item.get("unresolved_mentioned_selection"):
                missing.append("unpictured_selection")
            if any("не указан" in str(leg.get("selection") or "").casefold()
                   for leg in item["legs"]):
                missing.append("market_details")
            if any(re.search(r"(?i)(?:^ол\s|поЖ\s|\s-$|\s(?:©9?|9|ме|па|г\s*ще)$)",
                             str(leg.get("event") or "").strip()) for leg in item["legs"]):
                missing.append("event_name")
            if any(not leg.get("market_details") and
                   re.fullmatch(r"(?i)(?:>\s*\d+(?:[.,]\d+)?|т[бм]\s*\([\d.,]+\))",
                                str(leg.get("selection") or "").strip())
                   for leg in item["legs"]):
                missing.append("market_details")
            if is_vseprosport and any(norm(leg.get("event")) in {"прогноз", "матч", "событие"}
                                      for leg in item["legs"]):
                missing.append("event_name")
            # Message-level amount warnings often concern combined possible
            # payouts, which are not required to export a bet. Only missing
            # core fields or leg-local conflicts block a candidate.
            if is_na_step_ahead or is_masterdraw or is_ameneli:
                missing.extend(item.get("review_needed_fields") or [])
            leg_warnings = any(
                warning
                for leg in item["legs"]
                for warning in leg.get("warnings") or []
                if not (is_vseprosport and warning == "conflicting outcome markers on one line")
            )
            item["review_needed"] = bool(missing or leg_warnings)
            item["review_needed_fields"] = sorted(set(missing))
            bets.append(item)
        else:
            records_without_bets.append({
                "source_message_id": item["source_message_id"],
                "record_type": item.get("record_type"),
            })

    def normalize_export_record(record: dict) -> None:
        allowed_statuses = {"WIN", "LOSS", "REFUND"}
        if parser_profile == "svbet_esports":
            allowed_statuses.add("VOID")
        confirmed_winstreak_stake = None
        if is_winstreak and len(record.get("legs") or []) == 1:
            (leg,) = record["legs"]
            stake_evidence = (leg.get("evidence") or {}).get("stake") or {}
            if stake_evidence.get("source") == "user_confirmed_gallery_field":
                confirmed_winstreak_stake = stake_evidence["text"]
        amount_fields = {
            "stake", "possible_payout", "payout", "possible_winnings",
            "potential_payout", "return_amount", "winnings"
        }
        if is_vplus:
            amount_fields.discard("stake")

        def clean_nested(value: object) -> None:
            if isinstance(value, dict):
                for field in amount_fields:
                    value.pop(field, None)
                for field in ("reported_status", "author_status"):
                    if field in value and not (isinstance(value[field], str) and value[field] in allowed_statuses):
                        value[field] = None
                        value.pop("reported_status_marker", None)
                for nested in value.values():
                    clean_nested(nested)
            elif isinstance(value, list):
                for nested in value:
                    clean_nested(nested)

        clean_nested(record)
        legs = record.get("legs") or []
        if confirmed_winstreak_stake is not None:
            record["stake"] = legs[0]["stake"] = confirmed_winstreak_stake
        fields = set(record.get("review_needed_fields") or [])
        if not is_vplus:
            fields.discard("stake")
        if not is_goodzon and legs and any(leg.get("reported_status") is None for leg in legs):
            if (is_ameneli and all(leg.get("reported_status") is not None
                                   or leg.get("status_absence_confirmed") is True for leg in legs)):
                fields.discard("reported_status")
            elif parser_profile == "lucky_bets_parovoziki":
                fields.discard("reported_status")
            elif not (parser_profile in {"na_step_ahead", "timeofsnooker", "dvoynik", "dodep_bet", "cyclobetting"}
                    and record.get("ticket_structure") == "express"
                    and record.get("reported_status") in allowed_statuses):
                fields.add("reported_status")
        elif not is_goodzon and not legs and record.get("reported_status") is None:
            fields.add("reported_status")
        if parser_profile in {"faktor_article_singles", "quickintent", "vip_room_account2_single",
                              "ten_stavok_sport", "statist_nba", "vseprosport", "rvatbukov", "panagea",
                              "istorik_stavit", "makson_plussuet", "lucky_bets_parovoziki",
                              "midasbet_esports", "best_sports_witch", "prognozysegodnya_match_date",
                              "hockey_bomond", "winstreak_results", "svbet_esports"}:
            # These profiles explicitly permit unresolved author result status.
            fields.discard("reported_status")
        if parser_profile == "quickintent" and any(
                leg.get("selection") and leg.get("odds") for leg in legs):
            fields.discard("market_details")
        record["review_needed_fields"] = sorted(fields)
        record["review_needed"] = bool(fields) or bool(record.get("warnings")) or any(
            leg.get("warnings") for leg in legs
        )

    for record in bets:
        if parser_profile == "dodep_bet" and (
                (record.get("training") or {}).get("source") == "dodep_evidence_bound_review"
                or record.get("layout_method") == dodep_layout.METHOD):
            continue
        normalize_export_record(record)
        if is_tokarev and record.get("legs") and all(
            all((leg.get("evidence", {}).get(field) or {}).get("source")
                == "reviewed_channel_training_example"
                for field in ("event", "market", "odds"))
            for leg in record["legs"]
        ):
            missing = [field for leg in record["legs"]
                       for field in ("event", "market", "selection", "odds")
                       if not leg.get(field)]
            record["review_needed_fields"] = sorted(set(missing))
            record["review_needed"] = bool(missing)
        if use_masterdraw_coupon:
            missing = set(record["review_needed_fields"])
            leg_fields = {"event", "selection", "odds", "reported_status"}
            record["missing_or_ambiguous_field_count"] = len(missing - leg_fields) + sum(
                not leg.get(field)
                for leg in record.get("legs") or [] for field in missing & leg_fields
            )
            # A coupon without decoded legs can still have unresolved prices and statuses.
            if not record.get("legs"):
                record["missing_or_ambiguous_field_count"] += len(missing & leg_fields)

    dodep_coverage = []
    if parser_profile == "dodep_bet":
        dodep_coverage = dodep_reviewed.coverage(grouped, results, bets)
        if dodep_layout_rows:
            layout_by_id = {row["source_message_id"]: row for row in dodep_layout_rows}
            for row in dodep_coverage:
                if row["source_message_id"] in layout_by_id:
                    candidate = layout_by_id[row["source_message_id"]]
                    row.update(layout_candidate_only=True, review_needed=candidate["review_needed"],
                               layout_flags=candidate["flags"])
        if dodep_reviewed_path is not None and (
                len(bets) != dodep_bound_records_applied or
                len(dodep_coverage) != dodep_bound_records_applied or
                any(row["state"] != "EXPORTED" for row in dodep_coverage)):
            raise ValueError("Evidence-bound Dodep output coverage mismatch")

    output.parent.mkdir(parents=True, exist_ok=True)
    temp = output.with_suffix(output.suffix + ".tmp")
    with temp.open("w", encoding="utf-8") as stream:
        for item in bets:
            stream.write(json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n")
        stream.flush()
    temp.replace(output)
    if parser_profile == "dodep_bet":
        coverage_path = output.with_name("DODEP_COVERAGE.jsonl")
        coverage_tmp = coverage_path.with_suffix(".jsonl.tmp")
        coverage_tmp.write_text(
            "".join(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n"
                    for row in dodep_coverage), encoding="utf-8",
        )
        coverage_tmp.replace(coverage_path)
        if dodep_reviewed_path is not None:
            output.with_name("DODEP_BET_REVIEW.txt").write_text(
                dodep_reviewed.render_bound_txt(bets), encoding="utf-8",
            )
        else:
            diagnostic = output.with_name("DODEP_LAYOUT_CANDIDATES.jsonl")
            staged = diagnostic.with_suffix(".jsonl.tmp")
            staged.write_text("".join(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n"
                                      for row in dodep_layout_rows), encoding="utf-8")
            staged.replace(diagnostic)
            output.with_name("DODEP_LAYOUT_REVIEW.txt").write_text(
                dodep_layout.render_layout_txt(dodep_layout_rows), encoding="utf-8",
            )

    def source_for_export(item: dict) -> str:
        if is_kflg_kefology:
            return item.get("source_message_url") or f"https://t.me/kefolog/{item.get('source_message_id')}"
        if is_svbet_esports:
            message_id = item.get("source_message_id")
            return item.get("source_message_url") or (
                f"https://t.me/SVBet_Esports/{message_id}" if message_id is not None
                else "ссылка на пост не найдена"
            )
        return item.get("source_message_url") or f"#{item.get('source_message_id') or 'source unknown'}"

    def market_selection_text(leg: dict) -> str:
        market = leg.get("market")
        if isinstance(market, dict):
            market = market.get("name") or market.get("value") or market.get("text")
        market_text = str(market or "").strip()
        selection_text = str(leg.get("selection") or "").strip()
        if market_text and selection_text:
            return selection_text if market_text.casefold() in selection_text.casefold() else f"{market_text}: {selection_text}"
        return selection_text or market_text or "рынок не распознан"

    def no_status_export_line(item: dict, leg: dict, odds: str | None = None) -> str:
        """Without a visible status, preserve the matchup, market, period and explicit match date."""
        source = source_for_export(item)
        event = leg.get("event") or "матч не распознан"
        market = market_selection_text(leg)
        period = leg.get("market_period") or ""
        event_date = leg.get("event_date") or leg.get("match_date") or ""
        rendered_odds = odds if odds is not None else (leg.get("odds") or "")
        if is_svbet_esports:
            fields = [source, event, market, f"период: {period}"]
            if event_date:
                fields.append(f"дата матча: {event_date}")
            fields.extend((f"@{rendered_odds}", "Расчет для чата телега"))
            return " | ".join(fields)
        line = (
            f"{source} | {event} | {market} | период: {period} | "
            f"дата матча: {event_date} | @{rendered_odds}"
        )
        if is_kflg_kefology:
            line += " | Расчет для чата телега"
        return line

    def status_export_line(item: dict, leg: dict, status: str | None = None,
                           odds: str | None = None, detail: str | None = None) -> str:
        """Visible outcomes stay compact; missing outcomes retain the pick details."""
        source = source_for_export(item)
        effective_status = status or leg.get("reported_status") or leg.get("author_status")
        status_aliases = {"WIN ✅": "WIN", "LOSS ❌": "LOSS"}
        normalized_status = status_aliases.get(effective_status, effective_status)
        allowed_statuses = {"WIN", "LOSS", "REFUND", "VOID"}
        if normalized_status not in allowed_statuses:
            return no_status_export_line(item, leg, odds)
        if detail:
            source = f"{source} ({detail})"
        rendered_odds = odds if odds is not None else (leg.get("odds") or "не распознан")
        line = f"{source} | @{rendered_odds} | {normalized_status}"
        if is_na_step_ahead and detail == "экспресс":
            formula = []
            if item.get("calculated_base_total_odds") is not None:
                formula.append(f"произведение плеч {item['calculated_base_total_odds']}")
            if item.get("bonus_multiplier") is not None:
                formula.append(f"бонус ×{item['bonus_multiplier']}")
            if item.get("calculated_total_odds") is not None:
                formula.append(f"итог расчёта {item['calculated_total_odds']}")
            if formula:
                line += " | " + "; ".join(formula)
        return line

    if is_prognozysegodnya:
        export_lines = [
            " | ".join((
                source_for_export(item),
                str(leg.get("event") or ""),
                str(leg.get("selection") or ""),
                f"дата матча: {leg.get('event_date') or ''}",
                f"время: {leg.get('event_time_raw') or ''}",
                f"@{leg.get('odds') or ''}",
            ))
            for item in bets for leg in item.get("legs") or []
        ]
        write_export_text(output.with_name(channel_rule["export_filename"]), 
            "\n".join(export_lines) + ("\n" if export_lines else ""), encoding="utf-8"
        )

    if is_panpopan:
        export_lines = [
            "ПАН ИЛИ ПОПАН — экспрессы",
            f"Всего: {sum(1 for item in bets if item.get('ticket_structure') == 'express')} экспрессов из трёх исходов «Ничья».",
            "Одиночные ставки, суммы и букмекерские лимиты не включены.",
            "Коэффициент в TXT — авторский кэф БК Олимп; коэффициент Pinnacle хранится отдельно.",
            "",
        ]
        for item in bets:
            if item.get("ticket_structure") != "express":
                continue
            status = item.get("reported_status") or item.get("author_status")
            status_label = {"WIN": "WIN ✅", "LOSS": "LOSS ❌"}.get(status, "статус не указан")
            if item.get("status_detail"):
                status_label += f" ({item['status_detail']})"
            export_lines.append(status_export_line(item, item, status_label, item.get("total_odds")))
        write_export_text(output.with_name("PANPOPAN_PICKS.txt"), 
            "\n".join(export_lines).rstrip() + "\n", encoding="utf-8"
        )

    if is_goodzon:
        write_export_text(output.with_name(channel_rule["export_filename"]), goodzon.export_picks(bets), encoding="utf-8")
        reports_path = output.with_name(channel_rule["report_filename"])
        reports_temp = reports_path.with_suffix(".jsonl.tmp")
        with reports_temp.open("w", encoding="utf-8") as stream:
            for report in goodzon_reports:
                stream.write(json.dumps(report, ensure_ascii=False) + "\n")
        reports_temp.replace(reports_path)
    elif is_winstreak:
        export_lines = []
        for item in bets:
            for leg in item.get("legs") or []:
                status, odds = leg.get("reported_status"), leg.get("odds")
                fields = [source_for_export(item), leg.get("event") or "матч не распознан",
                          market_selection_text(leg)]
                if item.get("source_post_date"):
                    fields.append(f"дата публикации {item['source_post_date']}")
                if item.get("ticket_placed_at_raw"):
                    fields.append(f"дата купона {item['ticket_placed_at_raw']}")
                for label, value in (
                    ("турнир", leg.get("competition")),
                    ("период", leg.get("market_period")),
                    ("дата матча", leg.get("event_date") or leg.get("match_date")),
                    ("время матча", leg.get("event_time_raw")),
                    ("счёт", leg.get("score_raw")),
                    ("купон №", item.get("ticket_number")),
                    ("сумма", leg.get("stake")),
                ):
                    if value:
                        fields.append(f"{label} {value}")
                conflicts = leg.get("source_conflicts") or {}
                if conflicts.get("score_conflict"):
                    caption_score = conflicts.get("caption_score_raw")
                    ticket_score = leg.get("score_raw")
                    fields.append(f"конфликт счёта: купон {ticket_score}; подпись {caption_score}")
                odds_label = "КФ не указан" if leg.get("odds_absence_confirmed") else "КФ не распознан"
                if odds:
                    displayed_odds = format(
                        Decimal(str(odds)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP).normalize(), "f"
                    )
                    exact_odds = f" [точный кэф {odds}]" if str(odds) != displayed_odds else ""
                    fields.append(f"@{displayed_odds}{exact_odds}")
                else:
                    fields.append(odds_label)
                fields.append(status or "статус не указан")
                export_lines.append(" | ".join(fields))
        write_export_text(output.with_name(channel_rule["export_filename"]), 
            "\n".join(export_lines) + ("\n" if export_lines else ""), encoding="utf-8"
        )
    elif is_hockey_bomond:
        # Hockey Bomond publishes one bookmaker coupon per post. Settled records
        # stay compact; an unmarked coupon keeps the full pick details.
        export_lines = []
        for item in bets:
            for leg in item.get("legs") or []:
                status = leg.get("reported_status") or leg.get("author_status")
                if status in {"WIN", "LOSS", "REFUND", "VOID"}:
                    export_lines.append(status_export_line(item, leg, status, leg.get("odds")))
                else:
                    export_lines.append(no_status_export_line(item, leg, leg.get("odds")))
        export_name = Path(channel_rule.get("export_filename") or "HOCKEY_BOMOND_STATUS_ODDS.txt").name
        write_export_text(output.with_name(export_name), 
            "\n\n".join(export_lines) + ("\n" if export_lines else ""),
            encoding="utf-8",
        )

    elif is_status_odds_only:
        export_lines = []
        status_labels = {"WIN": "WIN", "LOSS": "LOSS", "REFUND": "REFUND", "VOID": "VOID"}
        if is_tokarev:
            def tokarev_market_selection(leg: dict) -> str:
                market = leg.get("market")
                selection = leg.get("selection")
                if isinstance(market, dict):
                    market = market.get("name") or market.get("value") or market.get("text")
                market_text = str(market or "").strip()
                selection_text = str(selection or "").strip()
                if market_text and selection_text:
                    if market_text.casefold() not in selection_text.casefold():
                        return f"{market_text}: {selection_text}"
                    return selection_text
                return selection_text or market_text or "исход не распознан"

            for item in bets:
                legs = item.get("legs") or []
                status = item.get("reported_status")
                source_url = item.get("source_message_url") or f"#{item.get('source_message_id') or 'source unknown'}"
                if status in status_labels:
                    odds = item.get("total_odds") or (legs[0].get("odds") if len(legs) == 1 else None)
                    export_lines.append(status_export_line(item, item, status, odds))
                elif item.get("ticket_structure") == "express":
                    legs_text = "; ".join(
                        f"{leg.get('event') or 'матч не распознан'}: "
                        f"{tokarev_market_selection(leg)} "
                        f"@{leg.get('odds') or 'кэф не распознан'}"
                        for leg in legs
                    )
                    total = item.get("total_odds")
                    total_label = f" @{total}" if total else ""
                    export_lines.append(
                        f"{source_url} | Экспресс{total_label} | {legs_text}"
                    )
                else:
                    for leg in legs:
                        export_lines.append(
                            f"{source_url} | {leg.get('event') or 'матч не распознан'} | "
                            f"{tokarev_market_selection(leg)} | "
                            f"{leg.get('odds') or 'кэф не распознан'}"
                        )
            export_name = "TOKAREV_STATUS_ODDS.txt"
        else:
            for item in bets:
                if is_svbet_esports and item.get("ticket_structure") == "express":
                    status = item.get("reported_status")
                    parent_odds = item.get("total_odds") or "не распознан"
                    leg_details = "; ".join(
                        f"{index}. {leg.get('event') or 'матч не распознан'}: "
                        f"{leg.get('selection') or 'исход не распознан'} @{leg.get('odds') or 'не распознан'} "
                        f"{leg.get('reported_status') or 'статус не указан'}"
                        for index, leg in enumerate(item.get("legs") or [], 1)
                    )
                    export_lines.append(
                        f"{source_for_export(item)} | Экспресс @{parent_odds} | "
                        f"{status or 'статус не указан'} | плечи: {leg_details}"
                        f"{' | Расчет для чата телега' if is_svbet_esports and not status else ''}"
                    )
                    continue
                for leg in item.get("legs") or []:
                    status = leg.get("reported_status")
                    odds_label = leg.get("odds") or "не распознан"
                    if status in status_labels:
                        export_lines.append(status_export_line(item, leg, status, odds_label))
                    elif is_antigol and leg.get("source_bet_id") is not None:
                        export_lines.append(
                            f"{leg.get('report_date') or item.get('report_date') or 'дата не указана'} | "
                            f"{leg.get('category') or item.get('report_category') or 'раздел не указан'} | "
                            f"#{leg.get('source_bet_id')} | статус не указан | {odds_label}"
                        )
                    else:
                        export_lines.append(no_status_export_line(item, leg, odds_label))
            export_name = (
                Path(channel_rule.get("export_file") or "ANTI_GOL_STATUS_ODDS.txt").name if is_antigol else
                "INFINITY_BETS_STATUS_ODDS.txt" if is_infinity else
                "TT_ELITE_STATUS_ODDS.txt" if is_tt_elite else
                "KEDIKIM_STATUS_ODDS.txt" if is_kedikiim else
                "KFLG_KEFOLOGY_STATUS_ODDS.txt" if is_kflg_kefology else
                "SV_BET_STATUS_ODDS.txt" if is_svbet_esports else
                "FAMILY_ROOM_STATUS_ODDS.txt" if is_family_room_results else
                "RVATBUKOV_STATUS_ODDS.txt" if is_rvatbukov else
                Path(channel_rule.get("export_file") or "CUPIS_TRADE_STATUS_ODDS.txt").name
            )
        export_path = output.with_name(export_name)
        write_export_text(export_path, 
            "\n\n".join(export_lines) + ("\n" if export_lines else ""),
            encoding="utf-8",
        )

    if is_na_step_ahead or is_makson_plussuet or is_masterdraw or is_lucky_bets:
        single_lines = []
        express_blocks = []
        status_names = {"WIN": "WIN", "LOSS": "LOSS", "REFUND": "REFUND"}

        def status_text(record: dict) -> str:
            if is_na_step_ahead:
                author = record.get("author_status") or record.get("reported_status")
                verified = record.get("verified_outcome") or record.get("verified_ticket_status")
                parts = [f"авторский: {author}" if author else "Расчет для чата телега"]
                if verified:
                    parts.append(f"проверенный: {verified}")
                if record.get("verified_score"):
                    parts.append(f"счёт {record['verified_score']}")
                if record.get("match_date"):
                    date_text = str(record["match_date"])
                    date_match = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", date_text)
                    if date_match:
                        date_text = f"{date_match.group(3)}.{date_match.group(2)}.{date_match.group(1)}"
                    parts.append(f"дата матча {date_text}")
                if record.get("market_period"):
                    parts.append(f"период {record['market_period']}")
                elif record.get("market_period_evidence"):
                    parts.append("период не указан")
                return "; ".join(parts)
            status = record.get("reported_status") or record.get("author_status")
            return status_names.get(status, "")

        def leg_signature(leg: dict) -> tuple[str, ...]:
            return tuple(str(leg.get(field) or "") for field in (
                "event", "selection_display", "selection", "odds", "reported_status",
                "author_status", "verified_outcome", "verified_score", "match_date",
                "market_period", "market_period_evidence",
            ))

        def render_leg(leg: dict, item: dict | None = None, detail: str | None = None) -> str:
            author_status = leg.get("reported_status") or leg.get("author_status")
            if author_status in status_names:
                return status_export_line(item or {}, leg, author_status, leg.get("odds"), detail)
            selection = leg.get("selection_display") or leg.get("selection") or "исход не указан"
            line = (
                f"{leg.get('event') or 'матч не указан'} — {selection} @ "
                f"{leg.get('odds') or 'кэф не указан'}"
            )
            details = status_text(leg)
            return line + (f" — {details}" if details else "")

        for item in bets:
            if item.get("exclude_from_bet_output") or item.get("record_type") in (
                    "recap", "outcome_recap", "outcome_update", "settlement_update"):
                continue
            legs = item.get("legs") or []
            if not legs:
                continue
            source_id = item.get("source_message_id")
            if item.get("ticket_structure") == "express":
                express_parts = []
                children = (item.get("express_leg_records") or []) if is_lucky_bets else (item.get("express_leg_singles") or [])
                if is_na_step_ahead or is_masterdraw or is_lucky_bets:
                    if len(children) != len(legs):
                        raise RuntimeError(
                            f"Экспресс #{source_id}: число одиночных плеч не совпадает с числом плеч купона"
                        )
                    for index, (leg, child) in enumerate(zip(legs, children), 1):
                        if leg_signature(leg) != leg_signature(child):
                            raise RuntimeError(
                                f"Экспресс #{source_id}, плечо {index}: расхождение между одиночной и экспресс-записью"
                            )
                        rendered = render_leg(leg, item, f"плечо {index}")
                        if rendered != render_leg(child, item, f"плечо {index}"):
                            raise RuntimeError(
                                f"Экспресс #{source_id}, плечо {index}: экспортные строки расходятся"
                            )
                        has_status = (leg.get("reported_status") or leg.get("author_status")) in status_names
                        source_url = item.get("source_message_url") or f"#{source_id}"
                        single_lines.append(
                            rendered if has_status else f"{source_url} (плечо {index}) — {rendered}"
                        )
                        express_parts.append(
                            rendered if has_status else f"  Плечо {index}: {rendered}"
                        )
                else:
                    for index, leg in enumerate(legs, 1):
                        rendered = render_leg(leg, item, f"плечо {index}")
                        express_parts.append(f"  Плечо {index}: {rendered}")
                parent_status = status_text(item)
                parent_author_status = item.get("reported_status") or item.get("author_status")
                express_meta = []
                if item.get("total_odds"):
                    express_meta.append(f"коэффициент автора {item['total_odds']}")
                initial_bonus = item.get("initial_bonus_multiplier")
                settlement_bonus = item.get("settlement_bonus_multiplier") or item.get("bonus_multiplier")
                if initial_bonus and settlement_bonus and str(initial_bonus) != str(settlement_bonus):
                    express_meta.extend([
                        f"начальный бонус ×{initial_bonus}",
                        f"бонус расчёта ×{settlement_bonus}",
                    ])
                elif settlement_bonus:
                    express_meta.append(f"бонус ×{settlement_bonus} отдельно")
                if item.get("settlement_total_odds"):
                    express_meta.append(f"итоговый коэффициент {item['settlement_total_odds']}")
                if item.get("settlement_source_message_id"):
                    express_meta.append(f"обновление #{item['settlement_source_message_id']}")
                parent_odds = item.get("total_odds")
                if (not is_lucky_bets and parent_odds is None
                        and item.get("calculated_total_odds") is not None):
                    parent_odds = f"{item['calculated_total_odds']} (расчётный)"
                title = (
                    status_export_line(item, item, parent_author_status, parent_odds, "экспресс")
                    if parent_author_status in status_names else f"Экспресс #{source_id}"
                )
                if item.get("ticket_id") and parent_author_status not in status_names:
                    title += f", купон {item['ticket_id']}"
                if parent_author_status in status_names:
                    express_blocks.append(
                        title + ("\n" + "\n".join(express_parts) if express_parts else "")
                    )
                else:
                    express_blocks.append(
                        title + (" — " + " | ".join(express_meta) if express_meta else "")
                        + (f" — {parent_status}" if parent_status else "")
                        + ("\n" + "\n".join(express_parts) if express_parts else "")
                    )
            else:
                for leg_index, leg in enumerate(legs, 1):
                    if (leg.get("reported_status") or leg.get("author_status")) in status_names:
                        single_lines.append(status_export_line(item, leg, detail=f"плечо {leg_index}" if item.get("ticket_structure") == "express" else None))
                        continue
                    rendered = render_leg(leg, item, f"плечо {leg_index}")
                    suffix = f" — {status_text(leg)}" if not is_na_step_ahead and status_text(leg) else ""
                    if is_na_step_ahead:
                        source_url = item.get("source_message_url") or f"#{source_id}"
                        single_lines.append(f"{source_url} — {rendered}")
                    else:
                        single_lines.append(
                            f"Пост #{source_id}"
                            + (f", купон {leg.get('ticket_id')}" if leg.get("ticket_id") else "")
                            + f" — {leg.get('event') or 'матч не указан'} — "
                            + f"{leg.get('selection_display') or leg.get('selection') or 'исход не указан'} @ "
                            + f"{leg.get('odds') or 'кэф не указан'}{suffix}"
                        )

        if is_masterdraw and channel_rule.get("status_odds_only_export"):
            compact_singles = []
            compact_expresses = []
            for item in bets:
                source_url = item.get("source_message_url") or (
                    f"https://t.me/{str(source).lstrip('@')}/{item.get('source_message_id')}"
                )
                coupon_number = item.get("coupon_number")
                coupon_label = f"Купон №{coupon_number}" if coupon_number not in (None, "") else "Номер купона не указан"
                post_label = f"Пост Telegram №{item.get('source_message_id')}"
                if item.get("ticket_structure") == "express":
                    total_odds = item.get("total_odds")
                    parent_status = item.get("author_status") if use_masterdraw_coupon else None
                    compact_expresses.append(
                        f"{source_url} | {coupon_label} | {post_label} | Экспресс | "
                        f"@{total_odds or 'кэф не указан'} | {parent_status or 'статус не указан'}"
                    )
                    for index, child in enumerate(item.get("express_leg_singles") or [], 1):
                        odds = child.get("odds")
                        if not odds and not use_masterdraw_coupon:
                            continue
                        status = child.get("reported_status") or child.get("author_status")
                        detail = f"плечо {child.get('leg_number') or index}"
                        line = f"{source_url} | {coupon_label} | {post_label} | {detail} | @{odds or 'кэф не указан'}"
                        if status:
                            line += f" | {status}"
                        if use_masterdraw_coupon and (not odds or not status or not child.get("event")):
                            event = child.get("event") or "матч не указан"
                            line += f" | {event} | {child.get('selection') or 'исход не указан'}"
                        compact_singles.append(line)
                else:
                    for index, leg in enumerate(item.get("legs") or [], 1):
                        odds = leg.get("odds")
                        if not odds:
                            continue
                        detail = f"плечо {index}" if item.get("ticket_structure") == "express" else "одиночная ставка"
                        line = f"{source_url} | {detail} | @{odds}"
                        status = leg.get("reported_status") or leg.get("author_status")
                        if status:
                            line += f" | {status}"
                        compact_singles.append(line)
            single_lines = compact_singles
            express_blocks = compact_expresses
        singles_header = (
            "ВИРТУАЛЬНЫЕ ОДИНОЧКИ (плечи экспрессов)" if is_lucky_bets else
            ("ОДИНОЧКИ (включая плечи экспрессов)" if is_na_step_ahead or is_masterdraw
             else "ОДИНОЧНЫЕ СТАВКИ")
        )
        export_lines = [singles_header, *single_lines, "", "ЭКСПРЕССЫ", *express_blocks]
        if is_lucky_bets:
            missing_field_count = sum(int(item.get("missing_or_ambiguous_field_count") or 0) for item in bets)
            discrepancy_count = sum(item.get("coefficient_discrepancy") is True for item in bets)
            export_lines.extend([
                "", "СВОДКА СБОРА",
                f"Купонов: {len(bets)}",
                f"Плеч: {sum(len(item.get('legs') or []) for item in bets)}",
                f"Пропущенных/неоднозначных полей: {missing_field_count}",
                f"Купонов с расхождением коэффициентов: {discrepancy_count}",
            ])
        export_filename = channel_rule.get("export_filename")
        if not export_filename:
            export_filename = ("LUCKY_BETS_PAROVOZIKI_PICKS.txt" if is_lucky_bets else
                ("MASTERDRAW_PICKS.txt" if is_masterdraw else (
                    "MAKSON_PLUSUET_PICKS.txt" if is_makson_plussuet else "NA_STEP_AHEAD_PICKS.txt"
                )))
        write_export_text(output.with_name(str(export_filename)), 
            "\n\n".join(export_lines).rstrip() + "\n", encoding="utf-8"
        )

    if is_ameneli:
        export_lines = [
            "AMENELI BETS — проверенные ставки",
            f"Всего: {sum(len(item.get('legs') or []) for item in bets)}",
            "Коэффициент после «за» — основной; альтернативный коэффициент указан отдельно.",
            "Статус записан только при видимом маркере; отсутствующий статус не рассчитывается.",
            "",
        ]
        status_labels = {"WIN": "WIN ✅", "LOSS": "LOSS ❌", "REFUND": "REFUND ♻️"}
        for item in bets:
            source_id = item.get("source_message_id")
            for leg in item.get("legs") or []:
                status = leg.get("reported_status")
                if status in status_labels:
                    export_lines.append(status_export_line(
                        item, leg, status_labels[status], leg.get("odds")
                    ))
                    continue
                parts = [f"Пост #{source_id}"]
                if leg.get("event_date"):
                    parts.append(str(leg["event_date"]))
                parts.extend([
                    str(leg.get("event") or "матч не указан"),
                    str(leg.get("selection") or "исход не указан"),
                    f"@{leg.get('odds') or 'кэф не указан'}",
                ])
                if leg.get("alternate_odds"):
                    parts.append(f"альтернативный кэф {leg['alternate_odds']}")
                parts.append("статус не указан")
                export_lines.append(" | ".join(parts))
            if "status_alignment" in (item.get("review_needed_fields") or []):
                export_lines.append(
                    f"ПРОВЕРИТЬ пост #{source_id}: маркеры {item.get('raw_status_markers') or 'есть'} "
                    "не сопоставлены ставкам."
                )
        write_export_text(output.with_name("AMENELI_BETS.txt"), 
            "\n".join(export_lines).rstrip() + "\n", encoding="utf-8"
        )

    if is_vplus:
        single_lines = []
        express_blocks = []
        express_review_lines = []
        express_number = 0
        for item in bets:
            legs = item.get("legs") or []
            if not legs:
                continue
            if item.get("ticket_structure") == "express":
                formatted_legs = []
                for index, leg in enumerate(legs, 1):
                    if not (leg.get("event") and leg.get("selection") and leg.get("odds")):
                        continue
                    odds_source = ((leg.get("evidence") or {}).get("odds") or {}).get("source")
                    if odds_source not in {"ocr", "consensus_sparse_ocr", "vplus_ticket_layout_ocr", "reviewed_vplus_ticket_image"}:
                        continue
                    coupon_odds = _vplus_coupon_odds_from_ocr(item)
                    if str(leg.get("odds")).replace(",", ".") in coupon_odds:
                        continue
                    event = re.sub(
                        r"\s+\d{1,2}\.\d{1,2}\.\d{2}\s+\d{1,2}(?::\d{2})?$",
                        "",
                        str(leg.get("event")),
                    ).strip()
                    event = re.sub(r"(?i)^\\s*(?:[#&%$*+~<>|]+\\s*)?\\d{1,2}\\s+", "", str(leg.get("event")))
                    event = re.sub(r"^\\s*[#&%$*+~<>|]+\\s*", "", event)
                    event = re.sub(r"\\s+\\d{1,2}\\.\\d{1,2}\\.\\d{2}(?:\\s+\\d{1,2}:\\d{2})?$", "", event)
                    line = f"Плечо {index}: {event} | {leg.get('selection')} | {leg.get('odds')}"
                    if leg.get("stake") is not None:
                        line += f" | сумма ставки: {leg['stake']} ₽"
                    formatted_legs.append(line)
                express_number += 1
                total_odds = item.get("total_odds") or "не указан"
                try:
                    leg_product = Decimal("1")
                    for leg in legs:
                        leg_product *= Decimal(str(leg["odds"]).replace(",", "."))
                    product_label = format(leg_product.quantize(Decimal("0.0001")), "f")
                except (InvalidOperation, ValueError, TypeError, KeyError):
                    product_label = "не рассчитан"
                image_text = "\n".join(
                    str(image.get("ocr_text") or "")
                    for image in item.get("source_images") or []
                )
                bonus_match = re.search(r"(?i)\bx\s*(1[.,]0\d)\b", image_text)
                bonus_label = bonus_match.group(1).replace(",", ".") if bonus_match else None
                coupon_odds = _vplus_coupon_odds_from_ocr(item)
                coupon_odds_label = sorted(coupon_odds)[0] if len(coupon_odds) == 1 else None
                source_id = item.get("source_message_id")
                coefficient_parts = []
                if coupon_odds_label:
                    coefficient_parts.append(
                        f"коэффициент купона до бонуса {coupon_odds_label} (приоритетный)"
                    )
                if bonus_label:
                    coefficient_parts.append(f"бонус купона ×{bonus_label}")
                if coupon_odds_label and bonus_label:
                    try:
                        coupon_final = (
                            Decimal(coupon_odds_label) * Decimal(bonus_label)
                        ).quantize(Decimal("0.01"))
                        coefficient_parts.append(
                            f"коэффициент купона с бонусом {format(coupon_final, 'f')}"
                        )
                    except (InvalidOperation, ValueError, TypeError):
                        pass
                coefficient_parts.append(
                    f"произведение отображённых плеч {product_label} (справочно; приоритет у купона)"
                )
                coefficient_parts.append(f"коэффициент из подписи автора {total_odds}")
                ticket_stake = item.get("stake")
                stake_suffix = f" | сумма ставки купона: {ticket_stake} ₽" if ticket_stake is not None else ""
                source_id = item.get("source_message_id")
                expected_match = re.search(
                    r"(?i)\bэкспресс\s*\(\s*(\d+)\s*\)",
                    "\n".join(str(image.get("ocr_text") or "") for image in item.get("source_images") or []),
                )
                expected_legs = int(expected_match.group(1)) if expected_match else len(legs)
                complete_ticket = len(formatted_legs) == expected_legs
                incomplete_note = (
                    " | OCR не подтвердил все плечи; сверить купон по изображению"
                    if not complete_ticket else ""
                )
                header = (
                    f"ЭКСПРЕСС {express_number} | пост Telegram №{source_id} — "
                    + "; ".join(coefficient_parts)
                    + f"{stake_suffix}{incomplete_note}"
                )
                # Partial parses can mix caption text, live commentary, and
                # coupon-total odds. Export legs only when the full declared
                # ticket is represented.
                body = (
                    "\n".join(formatted_legs)
                    if complete_ticket
                    else "Плечи не выведены: распознан неполный состав купона."
                )
                express_blocks.append(header + "\n\n" + body)
            else:
                for leg in legs:
                    if leg.get("event") and leg.get("selection") and leg.get("odds"):
                        event = str(leg["event"])
                        event = re.sub(r"(?i)^\\s*(?:[#&%$*+~<>|]+\\s*)?\\d{1,2}\\s+", "", event)
                        event = re.sub(r"^\\s*[#&%$*+~<>|]+\\s*", "", event)
                        event = re.sub(r"\\s+\\d{1,2}\\.\\d{1,2}\\.\\d{2}(?:\\s+\\d{1,2}:\\d{2})?$", "", event)
                        source_id = item.get("source_message_id")
                        source_url = item.get("source_message_url") or f"https://t.me/vplyuse_alexpigarev/{source_id}"
                        raw_date = str(item.get("source_post_date") or "")[:10]
                        date_label = (
                            f"{raw_date[8:10]}.{raw_date[5:7]}.{raw_date[:4]}"
                            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw_date)
                            else "дата не указана"
                        )
                        line = (
                            f"Пост Telegram №{source_id} | {date_label} | {source_url} | "
                            f"{event} | {leg['selection']} | {leg['odds']}"
                        )
                        if source_id == 28259:
                            line += " | сверено по купону"
                        elif source_id == 28334:
                            line += " | рынок по купону; подпись автора — опечатка"
                        stake = leg.get("stake") if leg.get("stake") is not None else item.get("stake")
                        if stake is not None:
                            line += f" | сумма ставки: {stake} ₽"
                        status = leg.get("reported_status") or leg.get("author_status")
                        if status:
                            line += f" | {status}"
                        single_lines.append(line)
        sections = []
        if single_lines:
            sections.append("ОДИНАРЫ\n\n" + "\n\n".join(single_lines))
        if express_blocks:
            sections.append("ЭКСПРЕССЫ\n\n" + "\n\n".join(express_blocks))
        write_export_text(output.with_name("VPLYUSE_ALEXPIGAREV_PICKS.txt"), 
            "\n\n".join(sections) + ("\n" if sections else ""),
            encoding="utf-8",
        )

        stake_lines = ["СУММЫ СТАВОК ПО ПОСТАМ", ""]
        staked_items = [item for item in bets if item.get("stake") is not None]
        total_stake = sum((Decimal(str(item["stake"])) for item in staked_items), Decimal("0"))
        for item in staked_items:
            stake_lines.append(
                f"Пост Telegram №{item.get('source_message_id')} | ставка: {item['stake']} ₽"
            )
        stake_lines.extend([
            "",
            f"Распознано постов со ставкой: {len(staked_items)} из {len(bets)}",
            f"Сумма ставок: {format(total_stake, ',.2f').replace(',', ' ').rstrip('0').rstrip('.')} ₽",
        ])
        write_export_text(output.with_name("VPLYUSE_ALEXPIGAREV_STAKES.txt"), 
            "\n".join(stake_lines).rstrip() + "\n",
            encoding="utf-8",
        )

    if is_kedikiim:
        export_lines = []
        status_markers = {"WIN": "✅", "LOSS": "❌", "REFUND": "♻️"}
        for item in bets:
            for leg in item.get("legs") or []:
                event = leg.get("event")
                selection = leg.get("selection")
                odds = leg.get("odds")
                if not event or not selection or not odds:
                    continue
                if leg.get("reported_status") in status_markers:
                    export_lines.append(status_export_line(
                        item, leg, f"{leg['reported_status']} {status_markers[leg['reported_status']]}", odds
                    ))
                else:
                    export_lines.append(f"«{event}» • {selection} • [{odds}]")
        export_path = output.with_name("KEDIKIM_PICKS.txt")
        write_export_text(export_path, 
            "\n\n".join(export_lines) + ("\n" if export_lines else ""),
            encoding="utf-8",
        )

    if is_panagea:
        export_lines = []
        for item in bets:
            for leg in item.get("legs") or []:
                event = leg.get("event")
                selection = leg.get("selection")
                odds = leg.get("odds")
                if not event or not selection or not odds:
                    continue
                status = leg.get("reported_status") or leg.get("author_status")
                status_text = status if status in {"WIN", "LOSS", "REFUND", "VOID"} else "Расчет для чата телега"
                source = source_for_export(item)
                units_text = ""
                if leg.get("units") is not None:
                    units_text = f" | {leg['units']}{leg.get('unit_marker') or 'u'}"
                if leg.get("stake_from_units_rub") is not None:
                    amount = Decimal(str(leg["stake_from_units_rub"]))
                    if amount == amount.to_integral():
                        amount_text = f"{int(amount):,}".replace(",", " ")
                    else:
                        amount_text = format(amount, "f").replace(".", ",")
                    units_text += f" | расчёт: {amount_text} RUB"
                if leg.get("reported_amount_rub") is not None:
                    reported = Decimal(str(leg["reported_amount_rub"]))
                    if reported == reported.to_integral():
                        reported_text = f"{int(reported):,}".replace(",", " ")
                    else:
                        reported_text = format(reported, "f").replace(".", ",")
                    units_text += f" | в посте: {reported_text} RUB"
                export_lines.append(
                    f"{source} | «{event}» • {selection} • [{odds}]"
                    f"{units_text} | {status_text}"
                )
        unit_value = Decimal(str(channel_rule.get("unit_value_rub") or 0))
        converted_total = sum(
            (Decimal(str(leg.get("stake_from_units_rub") or "0"))
             for item in bets for leg in item.get("legs") or []),
            Decimal("0"),
        )
        reported_total = sum(
            (Decimal(str(leg.get("reported_amount_rub") or "0"))
             for item in bets for leg in item.get("legs") or []),
            Decimal("0"),
        )
        header = (
            f"Учётный курс подтверждён: 1u = {format(unit_value, 'f')} RUB. "
            f"Сумма по юнитам: {format(converted_total, ',.0f').replace(',', ' ')} RUB. "
            f"Сумма, указанная в постах: {format(reported_total, ',.0f').replace(',', ' ')} RUB. "
            "В расхождениях применён подтверждённый курс; суммы из постов приведены отдельно."
        )
        export_path = output.with_name("PANAGEA_BETS.txt")
        write_export_text(export_path, 
            header + "\n\n" + "\n\n".join(export_lines) + ("\n" if export_lines else ""),
            encoding="utf-8",
        )

    if is_rvatbukov:
        export_lines = []
        status_markers = {"WIN": "✅", "LOSS": "❌", "REFUND": "♻️"}
        for item in bets:
            for leg in item.get("legs") or []:
                event = leg.get("event")
                selection = leg.get("selection")
                if not event or not selection:
                    continue
                if leg.get("reported_status") in status_markers:
                    export_lines.append(status_export_line(
                        item, leg, f"{leg['reported_status']} {status_markers[leg['reported_status']]}", leg.get("odds")
                    ))
                else:
                    line = f"Рвать буков! Анализ • «{event}» • {selection}"
                    if leg.get("odds"):
                        line += f" • [{leg['odds']}]"
                    export_lines.append(line)
        export_path = output.with_name("RVATBUKOV_PICKS.txt")
        write_export_text(export_path, 
            "\n\n".join(export_lines) + ("\n" if export_lines else ""),
            encoding="utf-8",
        )

    channel_has_status_txt = (
        is_status_odds_only or is_na_step_ahead or is_makson_plussuet or is_masterdraw
        or is_ameneli or is_panpopan or is_vplus or is_kedikiim or is_panagea or is_rvatbukov
        or (parser_profile == "dodep_bet" and dodep_reviewed_path is not None)
    )
    if not channel_has_status_txt:
        compact_status_lines = []
        if dodep_layout_rows:
            compact_status_lines.append("Автоматические кандидаты исключены. Не для TRACK до технической приёмки.")
        for item in bets:
            if item.get("layout_candidate_only"):
                continue
            for index, leg in enumerate(item.get("legs") or [], 1):
                if leg.get("reported_status") or leg.get("author_status"):
                    detail = f"плечо {index}" if item.get("ticket_structure") == "express" else None
                    compact_status_lines.append(status_export_line(item, leg, detail=detail))
            parent_status = item.get("reported_status") or item.get("author_status")
            if item.get("ticket_structure") == "express" and parent_status:
                compact_status_lines.append(status_export_line(
                    item, item, parent_status, item.get("total_odds"), "экспресс"
                ))
        if compact_status_lines:
            write_export_text(output.with_name("STATUS_ODDS_SOURCE.txt"), 
                "\n".join(compact_status_lines) + "\n", encoding="utf-8"
            )

    if is_tokarev:
        # Final reviewed-coupon records are complete even when the explicitly
        # visible ticket outcome is absent; absence of a marker is not an error.
        for item in bets:
            trusted = bool(item.get("legs")) and all(
                all((leg.get("evidence", {}).get(field) or {}).get("source")
                    == "reviewed_channel_training_example"
                    for field in ("event", "market", "odds"))
                for leg in item["legs"]
            )
            if trusted:
                missing = [field for leg in item["legs"]
                           for field in ("event", "market", "selection", "odds")
                           if not leg.get(field)]
                item["review_needed_fields"] = sorted(set(missing))
                item["review_needed"] = bool(missing)

    coupon_bet_records = (
        sum(int(item.get("coupon_count") or 1) for item in bets)
        if is_makson_plussuet else len(bets)
    )
    express_parent_records = sum(item.get("ticket_structure") == "express" for item in bets)
    express_leg_single_records = sum(len(item.get("express_leg_singles") or []) for item in bets)
    express_leg_records = sum(len(item.get("express_leg_records") or []) for item in bets)
    logical_bet_records = (
        sum(len(item.get("legs") or []) for item in bets) if is_ameneli else
        coupon_bet_records + (express_leg_single_records if is_masterdraw else 0)
    )
    return {
        "saved_posts_cards": len(posts),
        "saved_messages": saved_message_total,
        "unique_source_posts": len(grouped),
        "unique_ocr_images": len(image_hashes),
        "source_post_records": len(bets),
        "bet_records": logical_bet_records,
        "bet_legs": sum(len(item["legs"]) for item in bets),
        "express_parent_records": express_parent_records,
        "express_leg_single_records": express_leg_single_records,
        "express_leg_records": express_leg_records,
        "coefficient_discrepancies": sum(item.get("coefficient_discrepancy") is True for item in bets),
        "missing_or_ambiguous_fields": _count_missing_or_ambiguous_fields(bets),
        "linked_outcome_updates": linked,
        "cross_post_settlements": cross_linked,
        "unmatched_outcome_updates": len(unmatched_updates),
        "unmatched_outcome_details": unmatched_updates,
        "classified_source_posts": len(results),
        "record_type_counts": dict(sorted(record_type_counts.items())),
        "source_posts_without_bets": len(records_without_bets),
        "records_needing_review": sum(item["review_needed"] for item in bets),
        "unresolved_bet_fields": sum(len(item["review_needed_fields"]) for item in bets),
        "output": str(output),
        "learned_aliases": len(learned_aliases),
        "learned_aliases_applied": learned_aliases_applied,
        **({"confirmed_missing_odds": sum(
            bool(leg.get("odds_absence_confirmed")) and not leg.get("odds")
            for item in bets for leg in item.get("legs") or []
        )} if is_winstreak else {}),
        **({
            "dodep_bound_records_applied": dodep_bound_records_applied,
            "dodep_layout_candidates": len(dodep_layout_rows),
            "dodep_layout_review_required": sum(row["review_needed"] for row in dodep_layout_rows),
            "dodep_layout_embedded_links": sum(len(row.get("embedded_ticket_links", [])) for row in dodep_layout_rows),
            "dodep_layout_unlinked_report_lines": sum(len(row.get("report_lines_unlinked", [])) for row in dodep_layout_rows),
            "dodep_unresolved_source_posts": sum(
                row["state"] not in {"EXPORTED", "LINKED_DUPLICATE"} for row in dodep_coverage),
            "dodep_coverage_rows": len(dodep_coverage),
        } if parser_profile == "dodep_bet" else {}),
        "reviewed_training_records_applied": solovyev_examples_applied + dodep_bound_records_applied + sum(
            1 for item in bets
            if (item.get("training") or {}).get("source") in {
                "reviewed_favorites_training_example", "winstreak_reviewed_training_example",
                "svbet_esports_2026-12-02_reviewed_training_example",
            }
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True, help="saved_posts.json from review_saved_posts.py")
    parser.add_argument("--output", type=Path, required=True, help="Fresh JSONL destination outside the source folder")
    parser.add_argument("--previous", type=Path, help="Prior parsed JSONL; only reviewed values for matching media fill blanks")
    parser.add_argument("--corrections", type=Path, action="append", help="Correction JSONL; repeat to combine user and reviewed archive corrections")
    parser.add_argument("--review-state", type=Path, help="Saved review_state.json; corrected OCR is used before parsing")
    parser.add_argument("--source", default="@solovyev_project")
    parser.add_argument("--dodep-reviewed", type=Path,
                        help="Private, fully reviewed Dodep package for exactly this input archive")
    args = parser.parse_args()
    print(json.dumps(rebuild(args.input, args.output, args.previous, args.corrections,
                             args.source, args.review_state, dodep_reviewed_path=args.dodep_reviewed),
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


