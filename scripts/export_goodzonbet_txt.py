#!/usr/bin/env python3
"""Export Goodzon Bet reviewed records as status-and-odds text."""
import argparse
import json
from pathlib import Path


STATUS_MARKERS = {
    "WIN": "✅",
    "LOSS": "❌",
    "REFUND": "🔁",
    "PUSH": "↩️",
}


def load_jsonl(path: Path) -> list[dict]:
    records = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise SystemExit(f"Invalid JSON on line {line_number}: {exc}") from exc
    return records


def export(records: list[dict]) -> str:
    rows = []
    for record in sorted(
        records, key=lambda item: int(item.get("source_message_id") or 0)
    ):
        legs = record.get("legs") or []
        if not legs and (record.get("odds") or record.get("reported_status")):
            legs = [record]
        for leg in legs:
            odds = str(leg.get("odds") or "кэф не распознан").strip().replace(",", ".")
            status = str(
                leg.get("reported_status") or record.get("reported_status") or ""
            ).upper()
            marker = STATUS_MARKERS.get(status, "статус не указан")
            rows.append(f"Goodzon Bet • [{odds}] • {marker}")
    return "\n\n".join(rows) + ("\n" if rows else "")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path, help="Rebuilt JSONL file")
    parser.add_argument("--output", required=True, type=Path, help="Destination TXT file")
    args = parser.parse_args()
    text = export(load_jsonl(args.input))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(text, encoding="utf-8")
    print(f"Exported {text.count('Goodzon Bet • ')} entries to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
