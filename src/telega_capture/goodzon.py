"""Goodzon Bet picks, bookmaker odds and author-reported results."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from pathlib import Path
import re
import shutil
import subprocess

from .saved_image_odds import goodzon_image_price

PRIVATE_PEER = "c/3266699676"
SOURCE_LINK = "https://t.me/" + PRIVATE_PEER + "/{message_id}"
MARKERS = {"WIN": "✅", "LOSS": "❌", "REFUND": "♻️"}

_PRICE = r"(?<![\d.,])\d{1,2}[.,]\d{2,3}(?![\d.,%])"
_LABELED_ODDS = re.compile(
    r"\b(?:кф|кэф|коэф(?:ф(?:ициент)?)?|odds)\.?\s*[:：-]?\s*(\d{1,2}[.,]\d{1,3})(?![\d.,%])",
    re.IGNORECASE,
)
_PICK_PRICE = re.compile(r"\bза\s*(\d{1,2}[.,]\d{1,3})(?![\d.,%])", re.IGNORECASE)
_PICK_LINE = re.compile(
    r"^(?:[^\w\s]+\s*)?(?:прогноз|ставка|выбор|исход)\s*[:：—–-]\s*(\S.*)",
    re.IGNORECASE,
)
_MATCH = re.compile(r"([^\s].*?)\s+[-–—−]\s+([^\s].*)")
_REFERENCE = re.compile(r"(?<![\w./])(?:https?://)?(?:www\.)?t\.me/(c/\d+|[a-z0-9_]+)/(\d+)\b", re.I)
_REPORT = re.compile(
    r"(?im)(?:^\W*(?:отч[её]т|итогов(?:ая|ый|ые))\b|"
    r"\b(?:ставка|прогноз)\s+(?:прош[её]?л\w*|заш[её]?л\w*|не\s+прош[её]?л\w*|"
    r"проигра\w*|выигра\w*|возврат)\b|^\s*\d{1,2}[:–-]\d{1,2}\s*[,—–])"
)


def private_link(message_id: int) -> str:
    return SOURCE_LINK.format(message_id=message_id)


def _valid_price(raw: object) -> str | None:
    value = str(raw or "").strip().replace(",", ".")
    if re.fullmatch(r"\d{1,2}\.\d{1,3}", value) and 1.01 <= float(value) <= 100:
        return value
    return None


def _unique_prices(values: list[tuple[str, dict]]) -> list[tuple[str, dict]]:
    unique = {}
    for value, evidence in values:
        key = (Decimal(value), evidence.get("source") == "goodzon_labeled_ocr_price")
        unique.setdefault(key, (value, evidence))
    return list(unique.values())


def _evidence(source: str, value: str, media_sha: str | None = None, **fields) -> dict:
    return {"source": source, "raw": value, "media_sha": media_sha, **fields}


def _pick_fields(captions: list[str]) -> tuple[str | None, str | None]:
    picks = set()
    events = set()
    for caption in captions:
        prior_lines = []
        for line in caption.splitlines():
            line = line.strip()
            pick = _PICK_LINE.fullmatch(line)
            if pick:
                selection = _LABELED_ODDS.sub("", _PICK_PRICE.sub("", pick[1]))
                selection = re.sub(r"[✅❌⛔🔁🔄♻↩↪️]", "", selection).strip(" ,-—|")
                if selection:
                    picks.add(selection)
                    for prior in reversed(prior_lines):
                        match = _MATCH.fullmatch(prior)
                        if match:
                            sides = [re.sub(r"^[^\w]+|[^\w.)]+$", "", side) for side in match.groups()]
                            if all(re.search(r"[^\W\d_]", side) for side in sides):
                                events.add(" — ".join(sides))
                                break
            elif line:
                prior_lines.append(line)
    return (next(iter(events)) if len(events) == 1 else None,
            next(iter(picks)) if len(picks) == 1 else None)


class ImagePriceReader:
    def __init__(self, media_dir: Path):
        self.media_dir = media_dir
        self.executable = shutil.which("tesseract")
        self.language = "eng"
        if self.executable:
            try:
                languages = subprocess.run([self.executable, "--list-langs"], check=True,
                                           capture_output=True, text=True).stdout.splitlines()[1:]
            except (OSError, subprocess.SubprocessError):
                languages = []
            if "rus" in languages:
                self.language = "rus+eng" if "eng" in languages else "rus"
        self.cache = {}

    def read(self, blocks: list[dict], caption: str) -> tuple[list[tuple[str, dict]], bool]:
        prices = []
        ambiguous = False
        for block in blocks:
            filename = str(block.get("filename") or "")
            image = self.media_dir / filename
            digest = block.get("media_sha")
            key = (digest, caption)
            if self.executable and filename and Path(filename).name == filename and image.is_file():
                if key not in self.cache:
                    self.cache[key] = goodzon_image_price(image, self.executable, self.language, caption)
                value, source = self.cache[key]
                block_ambiguous = source == "goodzon_multiple_selected_cells"
                if value:
                    prices.append((value, _evidence(source, value, digest)))
                    continue
            else:
                block_ambiguous = False
            archived_value = _valid_price(block.get("highlighted_odds"))
            if archived_value:
                prices.append((
                    archived_value,
                    _evidence("goodzon_archived_selected_cell", archived_value, digest),
                ))
                continue
            ambiguous |= block_ambiguous
            if block_ambiguous:
                continue
            # Older archives can lack media. An explicit label or a unique
            # standalone price on a named Pinnacle card can still identify odds.
            text = str(block.get("text") or "")
            values = _LABELED_ODDS.findall(text)
            if not values and re.search(r"\bPINNACLE\b", text, re.I):
                values = re.findall(rf"(?m)^[ \t]*({_PRICE})[ \t]*$", text)
            for raw in values:
                value = _valid_price(raw)
                if value:
                    prices.append((value, _evidence("goodzon_labeled_ocr_price", value, digest)))
        return _unique_prices(prices), ambiguous


def apply_profile(result: dict, item: dict, reader: ImagePriceReader, rule: dict) -> None:
    captions = item["texts"]
    caption = "\n".join(captions)
    event, selection = _pick_fields(captions)
    outcomes = []
    for line in caption.splitlines():
        for marker, status in rule["status_markers"].items():
            if marker in line:
                outcomes.append({"reported_status": status, "source": "telegram_text",
                                 "text": line, "evidence": [marker]})
    for line in caption.splitlines():
        declaration = re.search(
            r"\b(?:ставка|прогноз)\s+(не\s+прош[её]?л\w*|прош[её]?л\w*|"
            r"заш[её]?л\w*|проигра\w*|выигра\w*|возврат)\b", line, re.I
        )
        if declaration:
            word = declaration[1].casefold()
            status = ("LOSS" if word.startswith(("не ", "проигра")) else
                      "REFUND" if word == "возврат" else "WIN")
            outcomes.append({"reported_status": status, "source": "telegram_text", "text": line})
    statuses = {outcome["reported_status"] for outcome in outcomes}
    status = next(iter(statuses)) if len(statuses) == 1 else None
    reference_text = "\n".join([caption, *sorted(item.get("source_links") or [])])
    references = sorted({(peer.lower(), int(post_id)) for peer, post_id in _REFERENCE.findall(reference_text)})
    caption_prices = []
    for line in caption.splitlines():
        matches = list(_LABELED_ODDS.finditer(line))
        if _PICK_LINE.fullmatch(line.strip()):
            matches.extend(_PICK_PRICE.finditer(line))
        for match in matches:
            value = _valid_price(match[1])
            if value:
                caption_prices.append((value, _evidence("goodzon_caption_price", value, text=match[0])))
    caption_prices = _unique_prices(caption_prices)

    old_legs = result.get("legs") or []
    verified_fields = {}
    verified_evidence = {}
    if len(old_legs) == 1:
        for field in ("event", "selection", "odds", "reported_status"):
            evidence = (old_legs[0].get("evidence") or {}).get(field) or {}
            if evidence.get("source") in {"manual_review_field", "goodzon_reviewed_field"}:
                verified_fields[field] = old_legs[0].get(field)
                verified_evidence[field] = evidence
    if "reported_status" in verified_fields:
        reviewed_status = verified_fields["reported_status"]
        statuses = {reviewed_status} if reviewed_status in MARKERS else set()
        status = next(iter(statuses)) if statuses else None
    reviewed_odds = _valid_price(verified_fields.get("odds"))
    event = verified_fields.get("event", event)
    selection = verified_fields.get("selection", selection)

    blocks = list(item["blocks"].values())
    image_prices, ambiguous_image = reader.read(blocks, caption) if not reviewed_odds else ([], False)
    looks_like_report = (_REPORT.search(caption) or (references and statuses and not selection)
                         or (statuses and not selection and any(
                             re.search(r"\b(?:finished|match time|матч заверш[её]н)\b",
                                       str(block.get("text") or ""), re.I)
                             for block in blocks)))
    is_report = looks_like_report and not (reviewed_odds or image_prices or caption_prices or ambiguous_image)

    result["source_message_url"] = private_link(result["source_message_id"])
    result["telegram_references"] = [{"channel": peer, "message_id": post_id} for peer, post_id in references]
    result["reported_outcomes"] = outcomes
    result["reported_status"] = status
    result["reported_status_marker"] = MARKERS.get(status)
    result["total_odds"] = None
    result["bookmaker"] = None
    result["cashout_offer"] = False
    result["evidence"] = {}
    result["warnings"] = []
    result["review_needed_fields"] = ["reported_status"] if len(statuses) > 1 else []
    if is_report:
        result.update(record_type="outcome_recap", legs=[], ticket_structure="unknown",
                      ticket_structure_evidence=None, report_event=event, report_selection=selection)
        return

    if reviewed_odds:
        prices = [(reviewed_odds, verified_evidence["odds"])]
    elif ambiguous_image:
        prices = []
    else:
        # Confirmed bookmaker regions take precedence over the author's caption.
        visual = [entry for entry in image_prices if entry[1]["source"] != "goodzon_labeled_ocr_price"]
        prices = visual or caption_prices or image_prices
    odds, evidence = prices[0] if len(prices) == 1 else (None, {})
    if odds and caption_prices and all(Decimal(value) != Decimal(odds) for value, _ in caption_prices):
        result["coefficient_discrepancy"] = True
        result["caption_odds"] = [value for value, _ in caption_prices]

    if not selection and not status and "selection" not in verified_fields:
        candidates = [leg for leg in old_legs if leg.get("event") and leg.get("selection")]
        if len(candidates) == 1:
            event = event or candidates[0]["event"]
            selection = candidates[0]["selection"]
    leg = {"event": event, "selection": selection, "odds": odds, "reported_status": status,
           "reported_status_marker": MARKERS.get(status), "evidence": {}, "warnings": []}
    if evidence:
        leg["evidence"]["odds"] = evidence
    if status:
        found = next((outcome for outcome in outcomes if outcome["reported_status"] == status), None)
        leg["evidence"]["status"] = verified_evidence.get("reported_status") or found
    if verified_fields:
        leg["reviewed"] = True
    if evidence.get("source") == "goodzon_pinnacle_odds_column":
        result["bookmaker"] = "Pinnacle"
        card_text = next((block["text"] for block in blocks
                          if block["media_sha"] == evidence["media_sha"]), "")
        if re.search(r"full\s*time", card_text, re.I):
            leg["market_period"] = "матч"
            if re.search(r"\(games\)", card_text, re.I) and re.match(r"Т[БМ]\s", selection or ""):
                leg["market"] = "Тотал геймов"
    result.update(record_type="tip_card", legs=[leg], ticket_structure="single",
                  ticket_structure_evidence="Goodzon Bet single prediction")


def _earlier(target: dict, report: dict) -> bool:
    try:
        return datetime.fromisoformat(target["source_post_date"]) < datetime.fromisoformat(
            report["source_post_date"]
        )
    except (TypeError, ValueError):
        return target["source_message_id"] < report["source_message_id"]


def _pick_key(event: str, selection: str) -> tuple[str, str]:
    return (" ".join(event.casefold().split()),
            " ".join(selection.casefold().replace(",", ".").split()))


def link_reports(records: list[dict]) -> tuple[list[dict], int, list[dict]]:
    bets = {record["source_message_id"]: record for record in records
            if record.get("legs") and record["legs"][0].get("odds")
            and not record.get("exclude_from_bet_output")}
    reports = [record for record in records if record["record_type"] == "outcome_recap"]
    proposed = {}
    for report in reports:
        refs = report["telegram_references"]
        report["link_status"] = "unmatched"
        report["link_reason"] = "нет однозначной ссылки или совпадения по матчу и исходу"
        if report["reported_status"] not in MARKERS:
            report["link_reason"] = "статус отчёта отсутствует или противоречив"
            continue
        if refs:
            if len(refs) != 1 or refs[0]["channel"] != PRIVATE_PEER:
                continue
            target = bets.get(refs[0]["message_id"])
            if not target or not _earlier(target, report):
                report["link_reason"] = "указанный более ранний прогноз с коэффициентом отсутствует"
                continue
        else:
            event, selection = report["report_event"], report["report_selection"]
            if not event or not selection:
                continue
            key = _pick_key(event, selection)
            candidates = []
            for bet in bets.values():
                leg = bet["legs"][0]
                if (leg.get("event") and leg.get("selection") and _earlier(bet, report)
                        and _pick_key(leg["event"], leg["selection"]) == key):
                    candidates.append(bet)
            if len(candidates) != 1:
                continue
            target = candidates[0]
        proposed.setdefault(target["source_message_id"], []).append(report)

    linked = 0
    for target_id, matches in proposed.items():
        target = bets[target_id]
        leg = target["legs"][0]
        statuses = {report["reported_status"] for report in matches}
        if target["reported_status"]:
            statuses.add(target["reported_status"])
        if len(statuses) != 1 or "reported_status" in target["review_needed_fields"]:
            for report in matches:
                report["link_reason"] = "противоречивые отметки результата"
            continue
        status = statuses.pop()
        target.update(reported_status=status, reported_status_marker=MARKERS[status])
        leg.update(reported_status=status, reported_status_marker=MARKERS[status])
        leg["evidence"].setdefault("status", {
            "source": "goodzon_linked_report",
            "source_message_id": matches[0]["source_message_id"],
        })
        for report in matches:
            report["link_status"] = "linked"
            report.pop("link_reason")
            report["linked_bet_source_message_id"] = target_id
            target.setdefault("linked_outcomes", []).append({
                "source_message_id": report["source_message_id"],
                "source_message_url": report["source_message_url"],
                "reported_status": status,
                "evidence": report["reported_outcomes"],
            })
            linked += 1

    unmatched = [
        {"source_message_id": report["source_message_id"],
         "references": report["telegram_references"], "reason": report["link_reason"]}
        for report in reports if report["link_status"] == "unmatched"
    ]
    return reports, linked, unmatched


def export_picks(records: list[dict]) -> str:
    lines = []
    for record in sorted(records, key=lambda row: int(row.get("source_message_id") or 0)):
        if record.get("record_type") == "outcome_recap":
            continue
        message_id = record.get("source_message_id")
        source = f"Goodzon Bet | {private_link(message_id)}" if message_id else "Goodzon Bet"
        legs = record.get("legs") or []
        if not legs and (record.get("odds") or record.get("reported_status")):
            legs = [record]
        for leg in legs:
            status = leg.get("reported_status") or record.get("reported_status")
            odds = leg.get("odds")
            odds_text = f"@{odds}" if odds else "коэффициент не распознан"
            if status in MARKERS:
                lines.append(f"{source} | {odds_text} | {status}")
                continue
            fields = [leg.get("event"), leg.get("selection"), leg.get("market"), leg.get("market_period")]
            if not all(fields[:2]):
                fields.append("\n".join(record.get("source_texts") or []) or
                              "\n".join(block["ocr_text"] for block in record.get("source_images") or []
                                        if block.get("ocr_text")))
            context = " | ".join(dict.fromkeys(field for field in fields if field))
            lines.append(" | ".join(part for part in (source, context, odds_text) if part))
    return "\n\n".join(lines) + ("\n" if lines else "")
