#!/usr/bin/env python3
"""Export only match, selection, and odds for VseProSport VIP."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re


def read_jsonl(path: Path) -> list[dict]:
    rows = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        value = json.loads(line)
        if not isinstance(value, dict):
            raise ValueError(f"{path}:{line_number}: expected a JSON object")
        rows.append(value)
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True, help="Rebuilt VseProSport JSONL")
    parser.add_argument("--output", type=Path, required=True, help="Plain text picks file")
    args = parser.parse_args()

    records = read_jsonl(args.input)
    unexpected = {
        str(record.get("source_label") or "").lstrip("@").casefold()
        for record in records
        if record.get("source_label")
    } - {"vseprosportvip"}
    if unexpected:
        parser.error(f"input contains another source: {', '.join(sorted(unexpected))}")
    lines = []
    unresolved = []
    for record in records:
        if record.get("exclude_from_bet_output"):
            continue
        for index, leg in enumerate(record.get("legs") or [], 1):
            match = str(leg.get("event") or leg.get("participant") or "").strip()
            outcome = str(leg.get("selection") or leg.get("market") or "").strip()
            outcome = re.sub(r"(?i)^\\s*(?:📈\\s*)?прогноз\\s*[:：]\\s*", "", outcome).strip()
            odds = str(leg.get("odds") or "").strip()
            market_evidence = (leg.get("evidence") or {}).get("market") or {}
            if (not match and re.fullmatch(r"(?i)(?:💵\\s*)?кф\\s*[:：]?\\s*\\d+[.,]\\d+",
                                           str(market_evidence.get("text") or "").strip())):
                continue
            normalized_match = "".join(ch for ch in match.casefold().replace("ё", "е") if ch.isalnum())
            invalid_match = normalized_match in {"прогноз", "матч", "событие"}
            if not match or invalid_match or not outcome or not odds:
                missing = [name for name, value in (
                    ("матч", match), ("исход", outcome), ("коэффициент", odds)
                ) if not value]
                if invalid_match:
                    missing.append("матч не распознан")
                unresolved.append({
                    "source_message_id": record.get("source_message_id"),
                    "leg_index": index,
                    "missing": missing,
                })
                continue
            # Deliberately export exactly the three requested fields.
            lines.append(f"{match} | {outcome} | {odds}")

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    print(json.dumps({
        "posts": len({r.get("source_message_id") for r in records if r.get("legs")}),
        "positions_exported": len(lines),
        "unresolved": unresolved,
        "output": str(args.output),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
