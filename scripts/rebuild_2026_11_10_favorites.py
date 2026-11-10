#!/usr/bin/env python3
"""Offline rebuild of the 2026-11-10 Ilya059 Favorites sample."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

CHANNELS = [
    ("Фактор", "faktor", {6893, 6902, 6912, 6923, 6935, 6944, 6954, 6964, 6974}),
    ("PODZEMSKIY", "podzemskiy", set()),
    ("QuickIntent", "quickintent", {8136, 8149, 8160}),
    ("VIP ROOM", "vip_room", set(range(4575, 4602)) - {4597}),
    ("10 STAVOK® | SPORT", "ten_stavok_sport", {2761, 2765, 2766, 2768, 2779, 2784, 2786, 2816, 2822, 2827, 2841}),
    ("FAMILY ROOM", "family_room", {7512, 7529, 7545, 7560, 7576, 7595, 7607, 7623, 7638}),
    ("Medvedev", "medvedev", set()),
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
    total_posts = total_bets = total_review = total_unmatched = 0
    missing_channels = []
    for source, slug, wanted in CHANNELS:
        missing_ids = wanted - collected.keys()
        if missing_ids:
            missing_channels.append(source)
        posts = [collected[mid] for mid in sorted(wanted & collected.keys())]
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
                summaries.append(f"{source}: СБОЙ")
                continue
            try:
                result = json.loads(run.stdout.strip().splitlines()[-1])
            except (json.JSONDecodeError, IndexError) as exc:
                failures.append(source)
                diagnostics.append(f"{source}: некорректный ответ пересборщика ({exc})")
                summaries.append(f"{source}: СБОЙ")
                continue
            count = int(result.get("bet_records", 0))
            review = int(result.get("records_needing_review", 0))
            unmatched = int(result.get("unmatched_outcome_updates", 0))
            total_posts += len(posts)
            total_bets += count
            total_review += review
            total_unmatched += unmatched
            summaries.append(f"{source}: постов {len(posts)}, ставок {count}, неоднозначных {review}, несвязанных {unmatched}")
        else:
            summaries.append(f"{source}: постов не найдено")
    status = "СБОЙ" if failures else ("НЕПОЛНЫЙ РЕЗУЛЬТАТ" if missing_channels else "ГОТОВО")
    if failures:
        status = "СБОЙ"
    summary = (
        f"{status} | постов {total_posts}; записей ставок {total_bets}; неоднозначных {total_review}; "
        f"несвязанных {total_unmatched}\n" + "\n".join(summaries) +
        f"\nФайлы: {output_root}"
    )
    if diagnostics:
        summary += "\nПричины: " + " | ".join(diagnostics)
        (output_root / "errors.txt").write_text("\n".join(diagnostics) + "\n", encoding="utf-8")
    (output_root / "summary.txt").write_text(summary + "\n", encoding="utf-8")
    print(summary)
    return 1 if failures or missing_channels else 0


if __name__ == "__main__":
    raise SystemExit(main())
