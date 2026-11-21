#!/usr/bin/env python3
"""Export only unresolved records from the 2026-11-10 offline Favorites rebuild."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path.home() / "storage/shared/Download/TELEGA_CAPTURE_MTPROTO/2026-11-10_Ilya059_REBUILT"
CHANNELS = {
    "faktor": "Фактор",
    "podzemskiy": "PODZEMSKIY",
    "quickintent": "QuickIntent",
    "vip_room": "VIP ROOM",
    "ten_stavok_sport": "10 STAVOK® | SPORT",
    "family_room": "FAMILY ROOM",
    "medvedev": "Medvedev",
    "statist": "STATIST",
}


def render_record(channel: str, record: dict) -> list[str]:
    out = [
        f"--- {channel} | пост {record.get('source_message_id')} | {record.get('record_type')} ---",
        f"Поля на проверку: {', '.join(record.get('review_needed_fields') or []) or 'не указаны'}",
        f"Предупреждения: {'; '.join(record.get('warnings') or []) or 'нет'}",
        f"Статус записи: {record.get('reported_status')}",
    ]
    for index, leg in enumerate(record.get("legs") or [], 1):
        out.append(
            f"Ставка {index}: event={leg.get('event')}; participant={leg.get('participant')}; "
            f"selection={leg.get('selection')}; odds={leg.get('odds')}; "
            f"status={leg.get('reported_status')}; warnings={leg.get('warnings') or []}"
        )
    for text in record.get("source_texts") or []:
        out.append(f"ТЕКСТ: {text}")
    for image in record.get("source_images") or []:
        if image.get("ocr_text"):
            out.append(f"OCR [{image.get('media_sha')}]: {image['ocr_text']}")
    return out


def main() -> int:
    files = sorted(ROOT.glob("*_rebuilt.jsonl"))
    report = ["TELEGA_CAPTURE | НЕОДНОЗНАЧНЫЕ ПОСТЫ | 10.11.2026", ""]
    total = unresolved = 0
    summaries = []
    sections = []
    for path in files:
        slug = path.name.removesuffix("_rebuilt.jsonl")
        channel = CHANNELS.get(slug, slug)
        records = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            item = json.loads(line)
            total += 1
            if item.get("review_needed") or item.get("review_needed_fields") or item.get("warnings"):
                unresolved += 1
                records.append(item)
        summaries.append(f"{channel}: записей {sum(1 for _ in path.read_text(encoding='utf-8').splitlines() if _.strip())}, неоднозначных {len(records)}")
        for record in records:
            sections.extend(render_record(channel, record))
            sections.append("")
    report.extend([f"Всего записей: {total}; неоднозначных: {unresolved}", *summaries, "", *sections])
    target = ROOT / "review_required.txt"
    target.write_text("\n".join(report).rstrip() + "\n", encoding="utf-8")
    print(f"ГОТОВО | неоднозначных {unresolved}/{total} | {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
