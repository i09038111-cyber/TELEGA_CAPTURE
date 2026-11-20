#!/usr/bin/env python3
"""Rebuild bet records from review_saved_posts.py's saved_posts.json export."""
from __future__ import annotations

import argparse
from collections import defaultdict
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from telega_capture.parser import parse_message, prognozysegodnya_legs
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
           