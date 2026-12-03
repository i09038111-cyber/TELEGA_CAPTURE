"""Persistent channel parsing rules shared by collection and rebuild."""
from __future__ import annotations

from functools import lru_cache
import json
from pathlib import Path
import re
import sys


def normalize_source(value: object) -> str:
    return re.sub(r"[^a-z0-9а-я]", "", str(value or "").casefold().lstrip("@"))


@lru_cache(maxsize=1)
def _load_rules() -> dict:
    candidates = (
        Path(__file__).resolve().parents[2] / "channel_rules.json",
        Path(sys.prefix) / "share" / "telega_capture" / "channel_rules.json",
        Path(__file__).with_name("channel_rules.json"),
    )
    for path in candidates:
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(value, dict):
            return value
    return {"version": 1, "channels": {}}


def get_channel_rule(source: object) -> dict:
    key = normalize_source(source)
    channels = _load_rules().get("channels") or {}
    for name, rule in channels.items():
        if not isinstance(rule, dict):
            continue
        keys = {normalize_source(name), normalize_source(rule.get("source"))}
        keys.update(normalize_source(alias) for alias in rule.get("aliases") or [])
        if key in keys:
            return dict(rule)
    return {}


def source_message_link(source: object, message_id: int | None, *,
                        source_username: str | None = None,
                        source_peer_id: int | str | None = None) -> str:
    """Build a post URL from the channel rule and verified source identity."""
    if not message_id:
        return ""
    rule = get_channel_rule(source)
    template = rule.get("source_link_template")
    if template:
        return str(template).format(message_id=int(message_id))
    if rule.get("source_link_strategy") == "peer_id" or rule.get("parser_profile") == "cupis":
        try:
            peer = int(source_peer_id)
        except (TypeError, ValueError):
            return ""
        compact_peer = str(abs(peer))
        if peer >= 0 or not compact_peer.startswith("100"):
            return ""
        return f"https://t.me/c/{compact_peer[3:]}/{int(message_id)}"
    username = str(source_username or str(source or "").lstrip("@"))
    return f"https://t.me/{username}/{int(message_id)}" if username else ""
