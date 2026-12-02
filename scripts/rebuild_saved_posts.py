Warning: truncated output (original token count: 83821)
Total output lines: 6571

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
from telega_capture import goodzon
from telega_capture.channel_rules import get_channel_rule, normalize_source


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
        r"(?m)^[^\S\n]*([✅❌♻])\ufe0f?[^\S\n]+(\d{2}:\d{2})[^\S\n]+"
        r"([^\n]+?)\s*·\s*(Т[БМ]\s+\d+(?:[.,]\d+)?)\s*@\s*(\d+[.,]\d+)[^\S\n]*$"
    )
    statuses = {"✅": "WIN", "❌": "LOSS", "♻": "REFUND"}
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
        warnings = ["TT Elite report row count differs from summary"] if summary and int(summary[1]) != len(matches) else []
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
        if lowered.startswith("money line") or lowered.startswith("map ") or lowered.startswith("match "):
            market = "Money Line"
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
            if market:
                current_market = {"market": market, "market_period": period}
                continue
            pick_match = pick_pattern.match(line)
            if pick_match:
                marker = pick_match.group("marker")
                selection = re.sub(r"\s+", " ", pick_match.group("selection")).strip(" :-–—")
                if not selection:
                    continue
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
                    "market": (current_market or {}).get("market"),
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
            resu…43821 tokens truncated…tial_return", "amount", "amount_raw"):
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

    bets = []
    record_type_counts: dict[str, int] = defaultdict(int)
    records_without_bets = []
    for item in results:
        record_type_counts[str(item.get("record_type") or "unclassified")] += 1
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

    output.parent.mkdir(parents=True, exist_ok=True)
    temp = output.with_suffix(output.suffix + ".tmp")
    with temp.open("w", encoding="utf-8") as stream:
        for item in bets:
            stream.write(json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n")
        stream.flush()
    temp.replace(output)

    def source_for_export(item: dict) -> str:
        if is_kflg_kefology:
            return item.get("source_message_url") or f"https://t.me/kefolog/{item.get('source_message_id')}"
        if is_svbet_esports:
            return f"Пост Telegram №{item.get('source_message_id')}"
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
    )
    if not channel_has_status_txt:
        compact_status_lines = []
        for item in bets:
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
        "reviewed_training_records_applied": solovyev_examples_applied + sum(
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
    args = parser.parse_args()
    print(json.dumps(rebuild(args.input, args.output, args.previous, args.corrections, args.source, args.review_state), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


