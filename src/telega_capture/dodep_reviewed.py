"""Dodep-specific, evidence-bound reviewed coupon overlay. No OCR inference.

Private examples stay outside GitHub. Missing or altered evidence never falls
back to a stale reviewed record. Other profiles and legacy examples are unchanged.
"""
from collections import Counter, defaultdict
from copy import deepcopy
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
import json
from pathlib import Path
import re

PEER = -1003975677988
HEX = re.compile(r"[0-9a-f]{64}")
PRICE = re.compile(r"[0-9]+\.[0-9]+")
STATUS = {None, "WIN", "LOSS"}
MARKERS = {"WIN": "✅", "LOSS": "❌", "REFUND": "♻️"}
PARENT_EVIDENCE = {"telegram_caption", "image_final_card"}
LEG_EVIDENCE = {"visual_settlement_color", "single_ticket_status"}


def require(condition, reason):
    if not condition:
        raise ValueError(f"DODEP reviewed: {reason}")


def exact_price(value):
    require(isinstance(value, str) and PRICE.fullmatch(value) and Decimal(value) > 1,
            "invalid exact odds")


def digest(value):
    return sha256(value).hexdigest()


def valid_digest(value):
    return isinstance(value, str) and HEX.fullmatch(value) is not None


def validate_example(row):
    require(row.get("reviewed") is True and row.get("candidate_only") is False,
            "unapproved candidate")
    require(row.get("candidate_schema") == "dodep_review_candidate_v1", "wrong schema")
    require(row.get("source_peer_id") == row.get("source_chat_id") == PEER and
            row.get("channel_rule_profile") == "dodep_bet", "wrong profile or peer")
    require(type(row.get("source_message_id")) is int and row["source_message_id"] > 0 and
            type(row.get("position_index")) is int and row["position_index"] == 1,
            "invalid post or position")
    media = row.get("media_sha256")
    require(isinstance(media, list) and len(media) == 1 and valid_digest(media[0]) and
            valid_digest(row.get("source_text_sha256")) and valid_digest(row.get("audit_sha256")),
            "invalid evidence digest")
    require(row.get("record_type") == "bookmaker_slip", "wrong record type")
    require(isinstance(row.get("source_post_date"), str) and row["source_post_date"], "missing date")
    flags = row.get("unresolved_source_flags")
    require(isinstance(flags, list) and all(isinstance(x, str) for x in flags), "invalid flags")
    number = row.get("ticket_number")
    require((isinstance(number, str) and number.isascii() and number.isdigit()) or
            (number is None and "TICKET_NUMBER_NOT_VISIBLE" in flags), "invalid ticket number")
    legs = row.get("legs")
    kind = row.get("ticket_structure")
    require(isinstance(legs, list) and bool(legs) and kind in ("single", "express") and
            ((len(legs) == 1) == (kind == "single")), "invalid coupon structure")
    exact_price(row.get("total_odds"))
    status = row.get("reported_status")
    evidence = row.get("reported_status_source")
    require(status in STATUS and ((status is None and evidence is None) or
            (status is not None and evidence in PARENT_EVIDENCE)), "invalid parent status evidence")
    require((status is None) == ("TICKET_STATUS_UNCONFIRMED" in flags), "unknown status flag mismatch")
    marker = row.get("reported_status_marker_raw")
    if evidence == "telegram_caption":
        require(marker == MARKERS[status], "caption marker/status conflict")
    elif evidence == "image_final_card":
        require(marker == {"WIN": "green_final_card", "LOSS": "red_final_card"}[status],
                "final card/status conflict")
    for index, leg in enumerate(legs, 1):
        require(isinstance(leg, dict) and leg.get("leg_index") == index and
                all(isinstance(leg.get(k), str) and leg[k].strip() for k in
                    ("event", "market", "selection", "market_details")), "invalid leg")
        exact_price(leg.get("odds"))
        ls, ev = leg.get("reported_status"), leg.get("reported_status_source")
        require(ls in STATUS and ((ls is None and ev is None) or
                (ls is not None and ev in LEG_EVIDENCE)), "invalid leg status evidence")
        if ev == "single_ticket_status":
            require(kind == "single" and ls == status, "single status conflict")
    if kind == "single":
        require(Decimal(legs[0]["odds"]) == Decimal(row["total_odds"]) and
                legs[0].get("reported_status") == status, "single total/status conflict")
    if status == "WIN":
        require(not any(l.get("reported_status") == "LOSS" for l in legs), "WIN with LOSS leg")
    if status == "LOSS":
        require(not all(l.get("reported_status") == "WIN" for l in legs), "LOSS with all WIN legs")


def bind(row, post, media_dir):
    require(post.get("source_peer_id") == PEER and
            post.get("source_message_id") == row["source_message_id"], "source identity mismatch")
    require(post.get("source_date") == row["source_post_date"], "source date mismatch")
    caption = post.get("text")
    require(isinstance(caption, str) and digest(caption.encode("utf-8")) == row["source_text_sha256"],
            "caption mismatch")
    if row.get("reported_status_source") == "telegram_caption":
        marker = row["reported_status_marker_raw"]
        require(marker in caption and not ({"✅", "❌"} <= set(caption)), "ambiguous caption status")
    attachments = post.get("attachments")
    require(isinstance(attachments, list) and len(attachments) == 1, "attachment count mismatch")
    a = attachments[0]
    filename = a.get("filename")
    require(isinstance(filename, str) and filename == Path(filename).name and
            filename == row.get("media_filename") and a.get("sha256") == row["media_sha256"][0] and
            str(a.get("mime") or "").startswith("image/"), "attachment identity mismatch")
    root = Path(media_dir).resolve()
    image = root / filename
    require(image.is_file() and image.resolve().parent == root, "media missing or unsafe path")
    require(digest(image.read_bytes()) == row["media_sha256"][0], "media bytes mismatch")
    return a, caption


def build_record(row, post, media_dir):
    validate_example(row)
    a, caption = bind(row, post, media_dir)
    record = {k: deepcopy(row[k]) for k in (
        "source_chat_id", "source_peer_id", "source_message_id", "position_index", "source_post_date",
        "source_text_sha256", "media_sha256", "audit_sha256", "channel_rule_profile", "record_type",
        "ticket_number", "ticket_structure", "total_odds", "reported_status", "reported_status_source",
        "reported_status_marker_raw", "legs", "unresolved_source_flags")}
    record.update(reviewed=True, source_label="@D0DEP_BET",
                  source_message_url=f"https://t.me/D0DEP_BET/{row['source_message_id']}",
                  source_texts=[caption] if caption else [],
                  source_message_count=len(set(post.get("saved_message_ids") or [])),
                  source_images=[{"media_sha": a["sha256"], "ocr_text": a.get("ocr_text"),
                                  "confidence": a.get("ocr_confidence")}],
                  training={"source": "dodep_evidence_bound_review", "audit_sha256": row["audit_sha256"]})
    if row.get("embedded_duplicate_evidence"):
        record["embedded_duplicate_evidence"] = deepcopy(row["embedded_duplicate_evidence"])
    if row.get("audit_note"):
        record["audit_note"] = row["audit_note"]
    evidence = {"source": "reviewed_channel_training_example", "media_sha": a["sha256"],
                "source_message_id": row["source_message_id"], "audit_sha256": row["audit_sha256"]}
    record["evidence"] = {"total_odds": {**evidence, "raw": row["total_odds"]}}
    if record["reported_status"]:
        record["reported_status_marker"] = MARKERS[record["reported_status"]]
        record["evidence"]["status"] = {**evidence, "basis": row["reported_status_source"]}
    for leg in record["legs"]:
        leg["reviewed"] = True
        leg["evidence"] = {k: {**evidence, "raw": leg[k]} for k in ("event", "market", "odds")}
        if leg["reported_status"]:
            leg["reported_status_marker"] = MARKERS[leg["reported_status"]]
            leg["evidence"]["status"] = {**evidence, "basis": leg["reported_status_source"]}
    blocking_flags = {
        "TICKET_NUMBER_NOT_VISIBLE": "ticket_number",
        "GROUP_SECOND_TICKET_NOT_VISIBLE": "additional_coupon",
        "CAPTION_MARKER_UNQUALIFIED": "reported_status_evidence",
        "GREY_LEG_REFUND_UNCONFIRMED": "leg_status_evidence",
        "LADDER_LINK_NOT_FULLY_CONFIRMED": "report_link_evidence",
    }
    record["review_needed_fields"] = sorted({blocking_flags[f] for f in record["unresolved_source_flags"]
                                            if f in blocking_flags})
    record["review_needed"] = bool(record["review_needed_fields"])
    return record


def apply_bound_reviews(posts, results, examples, media_dir, *, require_all=False):
    """Return a new list; every applicable reviewed row is validated before replacement.

    Examples outside the input archive are not applied. Known-ID conflicts abort
    the rebuild before output. Unreviewed posts remain in the legacy pipeline.
    """
    indexed = defaultdict(list)
    for post in posts:
        if isinstance(post, dict) and type(post.get("source_message_id")) is int:
            indexed[post["source_message_id"]].append(post)
    seen, numbers, bound = set(), set(), {}
    for row in examples:
        validate_example(row)
        pid, number = row["source_message_id"], row["ticket_number"]
        require(pid not in seen, "duplicate reviewed post")
        seen.add(pid)
        if number is not None:
            require(number not in numbers, "duplicate reviewed ticket")
            numbers.add(number)
        if pid not in indexed:
            continue
        require(len(indexed[pid]) == 1, "ambiguous source post")
        bound[pid] = build_record(row, indexed[pid][0], media_dir)
    if require_all:
        require(bool(seen) and seen == set(indexed) == set(bound) and len(posts) == len(indexed),
                "explicit reviewed package does not cover exactly the input posts")
    kept = [r for r in results if r.get("source_message_id") not in bound]
    used = {r.get("ticket_number") for r in kept if r.get("ticket_number")}
    require(not used.intersection(r["ticket_number"] for r in bound.values() if r["ticket_number"]),
            "reviewed ticket collides with existing result")
    return sorted(kept + list(bound.values()), key=lambda r: r.get("source_message_id") or 0), len(bound)


def coverage(grouped_ids, results, bets):
    """Explicit coverage, including suppressed historical duplicate/recap rows."""
    by_id = defaultdict(list)
    for row in results:
        by_id[row.get("source_message_id")].append(row)
    counts = Counter(r.get("source_message_id") for r in bets)
    duplicate_map = defaultdict(list)
    for row in bets:
        for pid in row.get("duplicate_source_message_ids") or []:
            duplicate_map[pid].append(row.get("source_message_id"))
    out = []
    for pid in sorted(grouped_ids):
        if counts[pid] == 1:
            state = "EXPORTED"
        elif counts[pid] > 1:
            state = "MULTIPLE_EXPORTED_POSITIONS_REVIEW"
        elif len(duplicate_map[pid]) == 1:
            state = "LINKED_DUPLICATE"
        else:
            state = "UNRESOLVED_NOT_EXPORTED"
        out.append({"source_message_id": pid, "state": state, "exported_positions": counts[pid],
                    "linked_to": duplicate_map[pid], "parser_candidates": [
                        {"record_type": r.get("record_type"), "leg_count": len(r.get("legs") or []),
                         "excluded": bool(r.get("exclude_from_bet_output"))} for r in by_id[pid]]})
    return out


def display_price(value):
    if value is None:
        return "кэф не указан"
    exact_price(value)
    rounded = format(Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), "f").rstrip("0").rstrip(".")
    return rounded + (f" (точный: {value})" if Decimal(rounded) != Decimal(value) else "")


def render_bound_txt(records):
    lines = ["Додеп BET — проверенные купоны; плечи не являются отдельными позициями."]
    for r in records:
        if (r.get("training") or {}).get("source") != "dodep_evidence_bound_review":
            continue
        lines.append(f"\n{r['source_message_url']} | {r['ticket_structure'].upper()} | купон {r['ticket_number'] or 'не виден'} | "
                     f"{display_price(r['total_odds'])} | {r['reported_status'] or 'Расчет для чата телега'}")
        for l in r["legs"]:
            lines.append(f"  {l['leg_index']}. {l['event']} — {l['selection']} | {display_price(l['odds'])} | "
                         f"{l['reported_status'] or 'статус не подтверждён'}")
        if r["unresolved_source_flags"]:
            lines.append("  Источник: " + ", ".join(r["unresolved_source_flags"]))
    return "\n".join(lines) + "\n"
