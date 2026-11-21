"""Conservative parsing of explicit bet outcome markers in message text."""
from __future__ import annotations

import re
from typing import Any


_RULES: tuple[tuple[str, tuple[re.Pattern[str], ...]], ...] = (
    ("WIN", (
        re.compile(r"✅"),
        re.compile(r"✔\ufe0f?"),
        re.compile(r"🟩"),
        re.compile(r"\b(?:выигрыш|выйгрыш)\b", re.IGNORECASE),
        re.compile(r"\bпроход\b", re.IGNORECASE),
        re.compile(r"\bудаление\s*:\s*было\b", re.IGNORECASE),
        re.compile(r"\bитог\s*:\s*\+\s*\d", re.IGNORECASE),
    )),
    ("REFUND", (
        re.compile(r"♻\ufe0f?"),
        re.compile(r"🔄"),
        re.compile(r"\bвозврат\b", re.IGNORECASE),
    )),
    ("LOSS", (
        re.compile(r"🚫"),
        re.compile(r"🔴"),
        re.compile(r"❌"),
        re.compile(r"❎"),
        re.compile(r"⛔\ufe0f?"),
        re.compile(r"\bпроигрыш\b", re.IGNORECASE),
        re.compile(r"\bитог\s*:\s*-\s*\d", re.IGNORECASE),
    )),
)


def parse_outcome_line(line: str) -> dict[str, Any]:
    """Return an explicit status for one line, preserving exact evidence.

    Conflicting status markers on one line return "unknown". No match returns
    None. This function does not infer a result from a match score, Telegram
    reaction, or bookmaker button.
    """
    hits: list[tuple[str, str]] = []
    for status, patterns in _RULES:
        for pattern in patterns:
            for match in pattern.finditer(line):
                if status == "WIN" and re.search(
                    r"(?i)\b(?:[вз]озможн\w*|потенциальн\w*)\s*$",
                    line[:match.start()],
                ):
                    # “Возможный выигрыш” describes a payout, not a settled result.
                    continue
                hits.append((status, match.group(0)))

    statuses = {status for status, _ in hits}
    evidence = [marker for _, marker in hits]
    if not statuses:
        return {"reported_status": None, "evidence": [], "warning": None}
    if len(statuses) > 1:
        return {
            "reported_status": "unknown",
            "evidence": evidence,
            "warning": "conflicting outcome markers on one line",
        }
    return {
        "reported_status": statuses.pop(),
        "evidence": evidence,
        "warning": None,
    }


def parse_outcome_lines(text: str) -> list[dict[str, Any]]:
    """Parse only lines with explicit outcome evidence; retain source text."""
    result = []
    for line_index, line in enumerate(text.splitlines(), start=1):
        parsed = parse_outcome_line(line)
        if parsed["reported_status"] is not None:
            result.append({"line_index": line_index, "text": line, **parsed})
    return result

