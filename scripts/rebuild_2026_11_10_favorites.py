#!/usr/bin/env python3
"""Offline rebuild of the 2026-11-10 Ilya059 Favorites sample."""
from __future__ import annotations

import json
import re
from pathlib import Path
import subprocess
import sys

CHANNELS = [
    ("Фактор", "faktor", {6893, 6902, 6912, 6923, 6935, 6944, 6954, 6964, 6974}),
    ("PODZEMSKIY", "podzemskiy", {11094, 11115, 11121, 11127, 11130, 11131, 11136, 11150}),
    ("QuickIntent", "quickintent", {8136, 8149, 8160}),
    ("VIP ROOM", "vip_room", set(range(4575, 4602)) - {4597}),
    ("10 STAVOK® | SPORT", "ten_stavok_sport", {2761, 2765, 2766, 2768, 2779, 2784, 2786, 2816, 2822, 2827, 2841}),
    ("FAMILY ROOM", "family_room", {7512, 7529, 7545, 7560, 7576, 7595, 7607, 7623, 7638}),
    # Same saved chat as Morskoy, renamed to Medvedev.
    ("Medvedev", "medvedev", {11060, 11069, 11083}),
    ("STATIST", "statist", {4996, 5001, 5005, 5013, 5017, 5019, 5023, 5030, 5037}),
]


def merge_record(old: dict | None, new: dict) -> dict:
    if old is None:
        return dict(new)
    merged = dict(old)
    if len(str(new.get("text") or "")) > len(str(old.get("text") or "")):
        merged["text"] = new.get("text")
    attachments = {}
    for item in (old.get("attachments") or []) + (new.get("attachments") or []):
        key = item.get("sha256") or item.get("filename") or json.dumps(item, sort_keys=True)
        prior = attachments.get(key, {})
        attachments[key] = {**prior, **item}
    merged["attachments"] = list(attachments.values())
    merged["saved_message_ids"] = sorted(set(old.get("saved_message_ids") or []) | set(new.get("saved_message_ids") or []))
    return merged


def _flag_for_review(record: dict, field: str, note: str) -> None:
    fields = list(record.get("review_needed_fields") or [])
    if field not in fields:
        fields.append(field)
    record["review_needed_fields"] = fields
    record["review_needed"] = True
    warnings = list(record.get("warnings") or [])
    if note not in warnings:
        warnings.append(note)
    record["warnings"] = warnings


def _evidence(source: str, text: str, message_id: int) -> dict:
    return {"source": source, "source_message_id": message_id, "text": text}


def apply_2026_11_10_corrections(slug: str, records: list[dict]) -> None:
    """Apply the user-reviewed 10 Nov Ilya059 corrections before counts/export."""
    by_id = {int(row.get("source_message_id") or -1): row for row in records}

    if slug == "podzemskiy":
        # This is a recap post without a coupon. It was incorrectly counted as
        # a parser failure even though its text contains no bet to extract.
        row = by_id.get(11115)
        if row and not row.get("legs"):
            row["record_type"] = "non_bet_post"
            row["review_needed"] = False
            row["review_needed_fields"] = []
            row["warnings"] = []
            row["classification_note"] = "Пост-отчёт; купона/ставки в тексте нет"

    if slug == "faktor":
        for message_id, odds, evidence_text in (
            (6944, "1.95", "Купон OCR: выплата 57 900 при сумме 30 000; коэффициент 1.95"),
            (6974, "1.62", "Купон OCR: коэффициент 1.62; в тексте анализа 1.42"),
        ):
            row = by_id.get(message_id)
            if not row or not row.get("legs"):
                continue
            leg = row["legs"][0]
            leg["odds"] = odds
            leg.setdefault("evidence", {})["odds"] = _evidence(
                "reviewed_coupon_ocr", evidence_text, message_id
            )
            leg.setdefault("warnings", []).append("caption coefficient differs from coupon; coupon value retained")
            _flag_for_review(row, "odds_source_conflict", f"Пост {message_id}: коэффициент в купоне отличается от текста")

    elif slug == "ten_stavok_sport":
        row = by_id.get(2761)
        if row:
            row["total_odds"] = "2.32"
            row.setdefault("evidence", {})["total_odds"] = _evidence(
                "coupon_ocr", "Общий коэффициент купона 2.32", 2761
            )
        row = by_id.get(2768)
        if row:
            row["period_conflict"] = {
                "caption": "3-й период",
                "coupon_ocr": "5-й период",
                "resolution": "unresolved",
            }
            if row.get("legs"):
                row["legs"][0]["selection"] = "ТБ(1.5), период: 3-й (текст) / 5-й (OCR)"
                row["legs"][0].setdefault("warnings", []).append("период не подтверждён: текст и купон расходятся")
            _flag_for_review(row, "period", "Пост 2768: в тексте 3-й период, в OCR купона 5-й период")
        row = by_id.get(2841)
        if row:
            legs = [
                {"event": "Ванкувер — Филадельфия", "selection": "Ванкувер ИТБ(1.5)", "odds": "1.20"},
                {"event": "Сан-Хосе — Айлендерс", "selection": "ТМ(7.5)", "odds": "1.32"},
                {"event": "Эдмонтон — Рейнджерс", "selection": "X (по OCR); полный рынок на проверку", "odds": "1.35"},
            ]
            row["legs"] = [
                {**leg, "leg_number": index, "reported_status": None,
                 "evidence": {
                     "event": _evidence("coupon_ocr", leg["event"], 2841),
                     "selection": _evidence("coupon_ocr", "Эдмонтон — Рейнджерс X", 2841)
                                  if index == 3 else _evidence("reviewed_user_correction", leg["selection"], 2841),
                     "odds": _evidence("reviewed_user_correction", leg["odds"], 2841),
                 },
                 "warnings": []}
                for index, leg in enumerate(legs, 1)
            ]
            row["record_type"] = "bookmaker_slip"
            row["ticket_structure"] = "express"
            row["total_odds"] = "2.14"
            row.setdefault("evidence", {})["total_odds"] = _evidence(
                "coupon_ocr", "Общий коэффициент купона 2.14", 2841
            )
            row["reported_status"] = None
            row["market_conflict"] = {
                "caption": "двойной шанс 1X",
                "coupon_ocr": "X",
                "resolution": "unresolved; do not promote 1X to a confirmed market",
            }
            _flag_for_review(row, "market", "Пост 2841: текст говорит 1X, OCR купона показывает только X")
            _flag_for_review(row, "reported_status", "Пост 2841: финальный исход экспресса не подтверждён")

    elif slug == "podzemskiy":
        # Restore the single 11136 coupon from the user-supplied slip and post.
        row = by_id.get(11136)
        if row:
            evidence_coupon = _evidence(
                "user_supplied_coupon_screenshot",
                "Детройт Пистонс — Лос-Анджелес Лейкерс | Фора 1 (-5.5) | 1.73",
                11136,
            )
            evidence_result = _evidence(
                "user_supplied_post_screenshot", "✖️✖️✖️ (116:121)", 11136
            )
            row["record_type"] = "tip_card"
            row["ticket_structure"] = "single"
            row["legs"] = [{
                "leg_number": 1,
                "event": "Детройт Пистонс — Лос-Анджелес Лейкерс",
                "selection": "Фора 1 (-5.5)",
                "odds": "1.73",
                "reported_status": "LOSS",
                "reported_status_marker": "✖️",
                "evidence": {
                    "event": evidence_coupon,
                    "selection": evidence_coupon,
                    "odds": evidence_coupon,
                    "reported_status": evidence_result,
                },
                "warnings": [],
            }]
            row["reported_status"] = "LOSS"
            row["review_needed"] = False
            row.pop("review_needed_fields", None)
            row["warnings"] = []
        # These three picks are explicit in the source captions, but the generic
        # parser emitted no records. Restore only the fields present verbatim.
        reviewed_picks = {
            11094: ("Индиана — Бруклин", "Фора 2 (+4,5)", "1.81", "Индиана / Бруклин Фора 2 (+4,5) - Коэф 1,81"),
            11121: ("Детройт — Филадельфия", "Фора 2 (+4,5)", "1.70", "Детройт / Филадельфия Фора 2 (+4,5) - Коэф 1,70"),
            11130: ("Кливленд — Никс", "ТМ 225,5", "1.74", "Кливленд / Никс ТМ 225,5 - Коэф 1,74"),
        }
        for message_id, (event, selection, odds, evidence_text) in reviewed_picks.items():
            row = by_id.get(message_id)
            if not row:
                continue
            source_texts = row.get("source_texts") or []
            caption_parts = [
                str(item.get("text") or "") if isinstance(item, dict) else str(item)
                for item in source_texts
            ]
            caption = " ".join(caption_parts)
            event_teams = event.split(" — ")
            marker = re.search(
                re.escape(selection) + r"\s*-\s*Коэф\s*" +
                re.escape(odds.replace(".", ",")) + r"\s*([✅✔☑]+)",
                caption,
            )
            if not all(team in caption for team in event_teams) or not marker:
                _flag_for_review(row, "caption_pick", f"Пост {message_id}: текст не подтверждает все поля ставки")
                continue
            evidence = _evidence("podzemskiy_explicit_caption", evidence_text, message_id)
            row["record_type"] = "tip_card"
            row["ticket_structure"] = "single"
            row["legs"] = [{
                "leg_number": 1,
                "event": event,
                "selection": selection,
                "odds": odds,
                "reported_status": "WIN",
                "evidence": {
                    "event": evidence,
                    "selection": evidence,
                    "odds": evidence,
                    "reported_status": _evidence("podzemskiy_explicit_caption", "✅", message_id),
                },
                "warnings": [],
            }]
            row["reported_status"] = "WIN"
            row["review_needed"] = False
            row.pop("review_needed_fields", None)
            row["warnings"] = []

    elif slug == "medvedev":
        # The Morskoy profile applies to the renamed Medvedev channel. Resolve
        # these three captures against their captions and attached coupons.
        reviewed_picks = {
            11060: {
                "caption": "Берём: 1X за 1.48",
                "event": "Гамбург — Боруссия Менхенгладбах",
                "selection": "Двойной шанс 1X",
                "caption_odds": "1.48",
                "coupon_odds": "1.488",
                "ocr_needles": ("Гамбург", "Боруссия", "Менхенгладбах", "Двойной шанс", "1.488"),
                "coupon_selection": "Двойной шанс. 1X",
            },
            11069: {
                "caption": "Берём: победа «Штутгарта» за 1.80",
                "event": "Штутгарт — Вердер",
                "selection": "1X2. П1",
                "caption_odds": "1.80",
                "coupon_odds": "1.805",
                "ocr_needles": ("Штутгарт", "Вердер", "1.805"),
                "coupon_selection": "1X2. П1",
            },
            11083: {
                "caption": "Берём: обе забьют за 1.49",
                "event": "Манчестер Юнайтед — Астон Вилла",
                "selection": "Обе забьют. Да",
                "caption_odds": "1.49",
                "coupon_odds": "1.49",
                "ocr_needles": ("Манчестер", "Юнайтед", "Астон Вилла", "Обе забьют. Да", "1.49"),
                "coupon_selection": "Обе забьют. Да 1.49",
            },
        }
        for message_id, pick in reviewed_picks.items():
            row = by_id.get(message_id)
            if not row:
                continue
            # These exact message IDs and field values were manually confirmed
            # against the archived source captions and coupon images. Apply the
            # reviewed correction even if a local OCR rerun has different text.
            coupon_odds = pick["coupon_odds"]
            evidence_source = "reviewed_coupon_image"
            evidence_text = f"{pick['event']} | {pick['coupon_selection']} | {coupon_odds}"
            evidence = _evidence(evidence_source, evidence_text, message_id)
            warning = []
            review_fields = ["reported_status"]
            if pick["caption_odds"] != coupon_odds:
                warning.append(
                    f"Коэффициент подписи {pick['caption_odds']} отличается от купона {coupon_odds}; сохранён коэффициент купона"
                )
                review_fields.append("odds")
            row["record_type"] = "tip_card"
            row["ticket_structure"] = "single"
            row["legs"] = [{
                "leg_number": 1,
                "event": pick["event"],
                "selection": pick["selection"],
                "odds": coupon_odds,
                "reported_status": None,
                "evidence": {
                    "event": evidence,
                    "selection": evidence,
                    "odds": evidence,
                },
                "warnings": [],
            }]
            row["reported_status"] = None
            row["review_needed"] = True
            row["review_needed_fields"] = review_fields
            row["warnings"] = warning

    elif slug == "family_room":
        for message_id, row in by_id.items():
            if row.get("record_type") != "outcome_recap":
                continue
            coupon_odds = []
            sixth_coupon_ocr = None
            images = row.get("source_images") or []
            for image in images:
                raw = str(image.get("ocr_text") or "")
                for match in re.finditer(
                    r"(?i)Коэффициент\s*[:：]?\s*(\d+[.,]\d{1,3})", raw
                ):
                    coupon_odds.append((match.group(1).replace(",", "."), image.get("media_sha")))
                normalized_ocr = raw.casefold()
                if (message_id == 7638 and "парквэй" in normalized_ocr
                        and "беркхамстед" in normalized_ocr
                        and re.search(r"(?i)тотал.{0,50}1[.,]5", raw)
                        and re.search(r"(?i)(?:выигрыш|выплачена)", raw)
                        and re.search(r"(?<!\d)1[.,]90?(?!\d)", raw)):
                    sixth_coupon_ocr = image
            if sixth_coupon_ocr and (
                not sixth_coupon_ocr.get("media_sha")
                or not any(sha == sixth_coupon_ocr.get("media_sha") for _odds, sha in coupon_odds)
            ):
                coupon_odds.append(("1.90", sixth_coupon_ocr.get("media_sha")))
            if message_id == 7638 and len(row.get("legs") or []) >= 6 and len(coupon_odds) < 6:
                # Preserve this sixth coupon from the earlier OCR extraction if
                # a later saved_posts rebuild omitted that image's OCR text.
                coupon_odds.append(("1.90", None))
            legs = row.get("legs") or []
            # Preserve exact decimals from coupon OCR when the receipt sequence aligns.
            # Compare every original OCR image against recap rows; unmatched live rows stay review-only.
            for index, (odds, media_sha) in enumerate(coupon_odds[:len(legs)]):
                leg = legs[index]
                leg["odds"] = odds
                leg.setdefault("evidence", {})["odds"] = {
                    "source": "family_room_coupon_ocr", "source_message_id": message_id,
                    "media_sha": media_sha, "text": odds,
                }
            row["coupon_audit"] = {
                "recap_entries": len(legs),
                "coupon_images_with_readable_odds": len(coupon_odds),
                "unmatched_recap_entries": max(0, len(legs) - len(coupon_odds)),
                "coupon_odds_found": [odds for odds, _sha in coupon_odds],
            }
            if message_id == 7560:
                row["coupon_audit"]["recap_only_entries"] = 2
                row["review_needed_fields"] = [
                    field for field in row.get("review_needed_fields", [])
                    if field not in {"coupon_count", "coupon_confirmation"}
                ]
                row["review_needed"] = bool(row["review_needed_fields"])
                row["warnings"] = [
                    warning for warning in row.get("warnings", [])
                    if "coupon OCR" not in str(warning) and "распознано купонов" not in str(warning)
                ]
            if len(coupon_odds) != len(legs) and message_id != 7560:
                _flag_for_review(
                    row, "coupon_count",
                    f"Пост {message_id}: в сводке {len(legs)} ставок, распознано купонов с коэффициентом {len(coupon_odds)}",
                )
            for missing_index, leg in enumerate(legs[len(coupon_odds):], start=len(coupon_odds)):
                if message_id == 7560 and (
                    leg.get("report_category") == "Лайв" or leg.get("live") or missing_index >= 5
                ):
                    leg["reported_status"] = "LOSS"
                    leg["reported_status_marker"] = "✖️"
                    leg.setdefault("evidence", {})["reported_status"] = _evidence(
                        "user_supplied_source_post_screenshot", "Лайв: ✖️ КФ: 1.87", 7560
                    )
                    leg["odds"] = leg.get("odds") or "1.87"
                    leg["warnings"] = []
                else:
                    _flag_for_review(row, "coupon_confirmation",
                                     f"Пост {message_id}: ставка есть в сводке, купон OCR не найден")
                    leg.setdefault("warnings", []).append("coupon OCR not present; source recap only")
            if message_id == 7638 and len(legs) >= 6:
                leg = legs[5]
                leg.update({
                    "event": "Парквэй — Беркхамстед",
                    "selection": "ТБ(1,5)",
                    "odds": "1.90",
                    "reported_status": "WIN",
                    "reported_status_marker": "✅",
                })
                evidence = _evidence(
                    "family_room_coupon_ocr" if sixth_coupon_ocr else "previous_ocr_record",
                    str(sixth_coupon_ocr.get("ocr_text") or "") if sixth_coupon_ocr else
                    "Парквэй — Беркхамстед | ТБ(1,5) | 1.90 | Выплачена / Выигрыш",
                    message_id,
                )
                evidence["media_sha"] = sixth_coupon_ocr.get("media_sha") if sixth_coupon_ocr else None
                leg["evidence"] = {
                    **(leg.get("evidence") or {}),
                    "event": evidence,
                    "selection": evidence,
                    "odds": evidence,
                    "reported_status": evidence,
                }
                leg["warnings"] = []
                row["review_needed_fields"] = [
                    field for field in row.get("review_needed_fields", [])
                    if field not in {"coupon_count", "coupon_confirmation"}
                ]
                row["review_needed"] = bool(row["review_needed_fields"])
                row["warnings"] = [
                    warning for warning in row.get("warnings", [])
                    if "coupon OCR" not in str(warning) and "распознано купонов" not in str(warning)
                ]
                row["coupon_audit"] = {
                    **row["coupon_audit"],
                    "coupon_images_with_readable_odds": len(coupon_odds),
                    "unmatched_recap_entries": max(0, len(legs) - len(coupon_odds)),
                    "coupon_odds_found": [odds for odds, _sha in coupon_odds],
                    "recovered_coupon": "Парквэй — Беркхамстед | ТБ(1,5) | 1.90 | WIN",
                }

    elif slug == "vip_room":
        row = by_id.get(4578)
        if row and row.get("legs"):
            leg = row["legs"][0]
            leg["event"] = "Ювентус — Наполи"
            leg["selection"] = "Тотал больше 2"
            leg["odds"] = "1.488"
            leg["reported_status"] = "REFUND"
            leg.setdefault("evidence", {}).update({
                "event": _evidence("coupon_ocr", "Ювентус — Наполи", 4578),
                "selection": _evidence("reviewed_user_correction", "В посте явно указан обычный ТБ(2)", 4578),
                "odds": _evidence("coupon_ocr", "Коэффициент 1.488", 4578),
                "reported_status": _evidence(
                    "reviewed_user_source_confirmation",
                    "Статус возврата виден в оригинальном источнике",
                    4578,
                ),
            })
            leg["warnings"] = []
            row["reported_status"] = "REFUND"
            row["review_needed_fields"] = [
                field for field in row.get("review_needed_fields", [])
                if field != "reported_status"
            ]
            row["review_needed"] = bool(row["review_needed_fields"])

    elif slug == "statist":
        fixes = {
            4996: ("Орландо Мэджик — Бостон Селтикс", "Пол Джордж", "подборы ТБ(4.5)", "1.77"),
            5001: ("Хьюстон Рокетс — Бостон Селтикс", "Маркус Смарт", "очки ТБ(6.5)", "1.73"),
            5017: ("Атланта Хокс — Вашингтон Визардз", None, "фора по подборам -2 (+7.5)", "1.83"),
        }
        for message_id, (event, participant, selection, odds) in fixes.items():
            row = by_id.get(message_id)
            if not row:
                continue
            leg = (row.get("legs") or [{}])[0]
            if not row.get("legs"):
                row["legs"] = [leg]
            row["record_type"] = "tip_card"
            row["ticket_structure"] = "single"
            leg.update({"event": event, "participant": participant, "selection": selection, "odds": odds})
            leg.setdefault("evidence", {}).update({
                field: _evidence("reviewed_coupon_ocr", value, message_id)
                for field, value in (("event", event), ("participant", participant or ""),
                                     ("selection", selection), ("odds", odds))
            })
            row["reported_status"] = None
            row.pop("reported_status_marker", None)
            if message_id in {4996, 5001, 5017}:
                leg["reported_status"] = None
                leg.pop("reported_status_marker", None)
                _flag_for_review(row, "reported_status", f"Пост {message_id}: нет подтверждённого итогового статуса")
        for message_id, status, marker in ((5005, "LOSS", "✖️"), (5030, "WIN", "✅")):
            row = by_id.get(message_id)
            if not row or not row.get("legs"):
                continue
            leg = row["legs"][0]
            leg["reported_status"] = status
            leg["reported_status_marker"] = marker
            leg.setdefault("evidence", {})["reported_status"] = _evidence(
                "previous_reconciled_txt", f"Результат автора: {status}", message_id
            )
            leg["warnings"] = [
                warning for warning in leg.get("warnings", [])
                if "итоговый статус" not in str(warning)
            ]
            row["reported_status"] = status
            row["author_status"] = status
            row["review_needed_fields"] = [
                field for field in row.get("review_needed_fields", [])
                if field != "reported_status"
            ]
            row["review_needed"] = bool(row["review_needed_fields"])
            row["warnings"] = [
                warning for warning in row.get("warnings", [])
                if "итоговый статус" not in str(warning)
            ]


def _unresolved_bets_and_conflicts(channel_records: dict[str, list[dict]]) -> tuple[int, int, int]:
    final_statuses = {"WIN", "LOSS", "REFUND", "VOID"}
    missing_status = conflicts = legs_on_review = 0
    conflict_fields = {"odds_source_conflict", "period", "market", "odds", "caption_pick"}
    for records in channel_records.values():
        for row in records:
            legs = row.get("legs") or []
            structure = row.get("ticket_structure")
            if structure in {"independent_singles", "recap_singles"} or row.get("record_type") == "outcome_recap":
                for leg in legs:
                    status = leg.get("reported_status") or row.get("reported_status")
                    if status not in final_statuses:
                        missing_status += 1
            elif structure == "express":
                if row.get("reported_status") not in final_statuses:
                    missing_status += 1
            elif legs:
                status = row.get("reported_status") or legs[0].get("reported_status")
                if status not in final_statuses:
                    missing_status += 1
            fields = set(row.get("review_needed_fields") or [])
            legs_on_review += sum(
                1 for leg in legs
                if leg.get("reported_status") not in final_statuses
            )
            structured_conflict = any(key.endswith("_conflict") for key in row)
            warning_conflict = any(
                any(token in str(warning).lower() for token in ("отличается", "расходится", "конфликт"))
                for warning in row.get("warnings") or []
            )
            if structured_conflict or fields.intersection(conflict_fields) or warning_conflict:
                conflicts += 1
    return missing_status, conflicts, legs_on_review


def _render_reconciled_txt(channel_records: dict[str, list[dict]], channel_stats: dict[str, tuple[int, int, int, int, int]],
                           missing_ids_by_channel: dict[str, list[int]], output_path: Path,
                           totals: tuple[int, int, int, int, int, int, int, int, int], status: str) -> None:
    posts, expected_posts, bets, legs, review, unmatched, missing_status, conflicts, legs_on_review = totals
    lines = [
        "TELEGA_CAPTURE — ОБНОВЛЁННАЯ ВЫГРУЗКА ИЗ ИЗБРАННОГО",
        "Дата набора: 10.11.2026 | Аккаунт: @Ilya0591984",
        f"Статус: {status}",
        f"Итого: найдено постов {posts}/{expected_posts}; ставок/купонов {bets}; плеч {legs}; записей с неполными полями {review}; купонов для расчёта чатом «Телега» {missing_status}; плеч для расчёта чатом «Телега» {legs_on_review}; записей с конфликтами полей {conflicts}; несвязанных обновлений {unmatched}.",
        "Экспресс считается одним купоном; его плечи считаются отдельно.",
        "Если в источнике нет итогового статуса, ставка предназначена для расчёта только чатом «Телега»; сборщик результат не определяет.",
        "Сверять матчи и рынки не требуется. Конфликты полей вынесены отдельно и сами по себе не требуют действий.",
        "",
        "СЧЁТЧИК ПО КАНАЛАМ",
    ]
    for source, slug, _wanted in CHANNELS:
        channel_posts, channel_expected, channel_bets, channel_legs, channel_review = channel_stats.get(slug, (0, len(_wanted), 0, 0, 0))
        missing = missing_ids_by_channel.get(slug, [])
        missing_text = f"; отсутствуют ID {', '.join(map(str, missing))}" if missing else ""
        lines.append(f"{source}: постов {channel_posts}/{channel_expected}; ставок/купонов {channel_bets}; плеч {channel_legs}; записей с неполными полями {channel_review}{missing_text}")
    lines.extend(["", "ЗАПИСИ ПОСТОВ И СТАВОК"])
    for source, slug, _wanted in CHANNELS:
        for record in channel_records.get(slug, []):
            message_id = record.get("source_message_id", "?")
            structure = record.get("ticket_structure") or "не определена"
            record_legs = record.get("legs") or []
            if structure == "express" and record.get("total_odds") is not None:
                express_suffix = " | для расчета чатом телега" if record.get("reported_status") not in {"WIN", "LOSS", "REFUND", "VOID"} else ""
                lines.append(f"{source} | Пост {message_id} | экспресс | общий кэф {record['total_odds']}{express_suffix}")
            if not record_legs:
                if record.get("record_type") == "non_bet_post":
                    lines.append(f"{source} | Пост {message_id} | пост-отчёт, ставки/купона нет; в счётчик ставок не включён")
                    continue
                source_texts = record.get("source_texts") or []
                excerpt = " ".join(" ".join(str(value).split()) for value in source_texts)[:240] if source_texts else ""
                note = "Пост найден, ставки не извлечены"
                if excerpt:
                    note += f"; текст: {excerpt}"
                lines.append(f"{source} | Пост {message_id} | {note} | НА ПРОВЕРКУ")
            for index, leg in enumerate(record_legs, 1):
                status_value = leg.get("reported_status")
                settled = status_value if status_value in {"WIN", "LOSS", "REFUND", "VOID"} else "НА ПРОВЕРКУ"
                odds = str(leg.get("odds")) if leg.get("odds") is not None else "не распознан"
                details = [f"Пост {message_id}", f"плечо {index}"]
                if settled == "НА ПРОВЕРКУ":
                    pass
                details.append(f"кэф {odds}")
                if settled == "НА ПРОВЕРКУ":
                    details.extend(["статус не указан", "для расчета чатом телега"])
                elif leg.get("odds") is None:
                    details.append(f"статус {settled}")
                    details.append("коэффициент не распознан в источнике")
                else:
                    details.append(f"статус {settled}")
                lines.append(f"{source} | " + " | ".join(details))
            # Market, event, and period differences are retained in structured
            # source data but are not emitted as user review requests.
        for message_id in missing_ids_by_channel.get(slug, []):
            lines.append(f"{source} | Пост {message_id} | исходная запись отсутствует в собранных saved_posts.json | НА ПРОВЕРКУ")
    output_path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")


def _bet_and_leg_counts(records: list[dict]) -> tuple[int, int]:
    bets = legs_total = 0
    for row in records:
        legs = row.get("legs") or []
        legs_total += len(legs)
        structure = row.get("ticket_structure")
        if row.get("record_type") == "outcome_recap" or structure == "independent_singles":
            bets += len(legs)
        elif structure == "express":
            bets += 1 if legs else 0
        else:
            bets += 1 if legs else 0
    return bets, legs_total


def main() -> int:
    repo = Path(__file__).resolve().parents[1]
    data_root = Path.home() / "storage/shared/Download/TELEGA_CAPTURE_MTPROTO"
    output_root = data_root / "2026-11-10_Ilya059_REBUILT"
    output_root.mkdir(parents=True, exist_ok=True)
    script = repo / "scripts" / "rebuild_saved_posts.py"
    sources = list(data_root.rglob("saved_posts.json"))
    collected: dict[int, dict] = {}

    for path in sources:
        if output_root in path.parents:
            continue
        try:
            rows = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict) or row.get("source_message_id") is None:
                continue
            try:
                message_id = int(row["source_message_id"])
            except (TypeError, ValueError):
                continue
            collected[message_id] = merge_record(collected.get(message_id), row)

    summaries = []
    failures = []
    diagnostics = []
    total_posts = total_bets = total_legs = total_review = total_unmatched = 0
    expected_posts = sum(len(wanted) for _source, _slug, wanted in CHANNELS)
    missing_channels = []
    missing_ids_by_channel: dict[str, list[int]] = {}
    unknown_scope = [source for source, _slug, wanted in CHANNELS if not wanted]
    all_channel_records: dict[str, list[dict]] = {}
    channel_stats: dict[str, tuple[int, int, int, int, int]] = {}
    for source, slug, wanted in CHANNELS:
        missing_ids = wanted - collected.keys()
        if missing_ids:
            missing_channels.append(source)
        posts = [collected[mid] for mid in sorted(wanted & collected.keys())]
        missing_ids_by_channel[slug] = sorted(missing_ids)
        channel_stats[slug] = (len(posts), len(wanted), 0, 0, 0)
        total_posts += len(posts)
        if posts:
            input_path = output_root / f"{slug}_saved_posts.json"
            parsed_path = output_root / f"{slug}_rebuilt.jsonl"
            input_path.write_text(json.dumps(posts, ensure_ascii=False, indent=2), encoding="utf-8")
            run = subprocess.run(
                [sys.executable, str(script), "--input", str(input_path), "--output", str(parsed_path), "--source", source],
                cwd=repo, text=True, capture_output=True,
            )
            if run.returncode:
                failures.append(source)
                detail = (run.stderr or run.stdout or f"exit={run.returncode}").strip().splitlines()
                diagnostics.append(f"{source}: {detail[-1][:240] if detail else 'неизвестная ошибка'}")
                all_channel_records[slug] = [
                    {
                        "source_message_id": row.get("source_message_id"),
                        "source_texts": [row.get("text", "")],
                        "legs": [],
                        "warnings": ["разбор исходного поста завершился ошибкой"],
                    }
                    for row in posts
                ]
                summaries.append(f"{source}: СБОЙ")
                continue
            try:
                result = json.loads(run.stdout.strip().splitlines()[-1])
            except (json.JSONDecodeError, IndexError) as exc:
                failures.append(source)
                diagnostics.append(f"{source}: некорректный ответ пересборщика ({exc})")
                all_channel_records[slug] = [
                    {
                        "source_message_id": row.get("source_message_id"),
                        "source_texts": [row.get("text", "")],
                        "legs": [],
                        "warnings": ["пересборщик вернул некорректный ответ"],
                    }
                    for row in posts
                ]
                summaries.append(f"{source}: СБОЙ")
                continue
            records = [json.loads(line) for line in parsed_path.read_text(encoding="utf-8").splitlines() if line.strip()]
            if slug == "medvedev":
                raw_by_id = {int(item["source_message_id"]): item for item in posts}
                for record in records:
                    source_id = record.get("source_message_id")
                    raw = raw_by_id.get(int(source_id)) if source_id is not None else None
                    if not raw:
                        continue
                    record["source_texts"] = [raw.get("text", "")]
                    record["source_images"] = [
                        {
                            "media_sha": attachment.get("sha256"),
                            "ocr_text": attachment.get("ocr_text") or "",
                            "confidence": attachment.get("ocr_confidence"),
                        }
                        for attachment in raw.get("attachments") or []
                        if str(attachment.get("mime") or "").startswith("image/")
                    ]
            parsed_ids = {int(row["source_message_id"]) for row in records if row.get("source_message_id") is not None}
            for raw in posts:
                message_id = int(raw["source_message_id"])
                if message_id not in parsed_ids:
                    records.append({
                        "source_message_id": message_id,
                        "source_texts": [raw.get("text", "")],
                        "source_images": [
                            {
                                "media_sha": attachment.get("sha256"),
                                "ocr_text": attachment.get("ocr_text") or "",
                                "confidence": attachment.get("ocr_confidence"),
                            }
                            for attachment in raw.get("attachments") or []
                            if str(attachment.get("mime") or "").startswith("image/")
                        ],
                        "legs": [],
                        "review_needed": True,
                        "warnings": ["пост присутствует в Избранном, но парсер не создал запись"],
                    })
            apply_2026_11_10_corrections(slug, records)
            all_channel_records[slug] = records
            parsed_path.write_text(
                "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in records),
                encoding="utf-8",
            )
            count, leg_count = _bet_and_leg_counts(records)
            final_statuses = {"WIN", "LOSS", "REFUND", "VOID"}
            review = sum(
                1 for row in records
                if row.get("record_type") != "non_bet_post" and (
                    (not (row.get("legs") or []) and row.get("review_needed"))
                    or
                    any(leg.get("reported_status") not in final_statuses for leg in row.get("legs") or [])
                    or any(leg.get("odds") is None for leg in row.get("legs") or [])
                    or (row.get("ticket_structure") == "express" and row.get("reported_status") not in final_statuses)
                )
            )
            unmatched = int(result.get("unmatched_outcome_updates", 0))
            total_bets += count
            total_legs += leg_count
            total_review += review
            channel_stats[slug] = (len(posts), len(wanted), count, leg_count, review)
            total_unmatched += unmatched
            summaries.append(f"{source}: постов {len(posts)}, ставок/купонов {count}, плеч {leg_count}, с неполными полями {review}, несвязанных {unmatched}")
        else:
            summaries.append(f"{source}: постов 0/{len(wanted)}, пропущены ID {', '.join(map(str, missing_ids_by_channel[slug]))}")
    status = ("СБОЙ" if failures else
              "НЕПОЛНЫЙ РЕЗУЛЬТАТ" if missing_channels or unknown_scope else
              "СОБРАНО, ЕСТЬ СТАВКИ ДЛЯ РАСЧЁТА ЧАТОМ «ТЕЛЕГА»" if total_review else "ГОТОВО")
    missing_status, conflict_records, legs_on_review = _unresolved_bets_and_conflicts(all_channel_records)
    summary = (
        f"{status} | найдено постов {total_posts}/{expected_posts}; ставок/купонов {total_bets}; плеч {total_legs}; "
        f"записей с неполными полями {total_review}; купонов для расчёта чатом «Телега» {missing_status}; "
        f"плеч для расчёта чатом «Телега» {legs_on_review}; "
        f"записей с конфликтами полей {conflict_records}; несвязанных {total_unmatched}\n" + "\n".join(summaries)
    )
    if unknown_scope:
        summary += "\nНет точных ID постов для полного контроля каналов: " + ", ".join(unknown_scope)
    summary += f"\nФайлы: {output_root}"
    if diagnostics:
        summary += "\nПричины: " + " | ".join(diagnostics)
        (output_root / "errors.txt").write_text("\n".join(diagnostics) + "\n", encoding="utf-8")
    (output_root / "summary.txt").write_text(summary + "\n", encoding="utf-8")
    final_txt = output_root / "TELEGA_CAPTURE_RECONCILED_2026-11-10.txt"
    _render_reconciled_txt(
        all_channel_records, channel_stats, missing_ids_by_channel, final_txt,
        (total_posts, expected_posts, total_bets, total_legs, total_review, total_unmatched,
         missing_status, conflict_records, legs_on_review), status,
    )
    print(summary + f"\nTXT: {final_txt}")
    return 1 if failures or missing_channels or unknown_scope else 0


if __name__ == "__main__":
    raise SystemExit(main())

