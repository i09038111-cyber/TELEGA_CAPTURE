#!/usr/bin/env python3
"""Export Goodzon Bet picks using the same format as the saved-post rebuild."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from telega_capture.goodzon import export_picks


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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path, help="Rebuilt JSONL file")
    parser.add_argument("--output", required=True, type=Path, help="Destination TXT file")
    args = parser.parse_args()
    text = export_picks(load_jsonl(args.input))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(text, encoding="utf-8")
    print(f"Exported {text.count('Goodzon Bet • ')} entries to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
