#!/usr/bin/env python3
"""Inspect Saved Messages forward metadata without downloading message content or media."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from collections import defaultdict
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from telega_capture.config import Config
from telethon import TelegramClient, utils

EXPECTED_USERNAME = "ilya0591984"
KNOWN_PEERS = {-1001325735474, -1002059967080}


def marked_peer_id(peer):
    if peer is None:
        return None
    try:
        return int(utils.get_peer_id(peer))
    except (TypeError, ValueError):
        return None


async def inspect(config_path: Path, output_path: Path, session_override: Path | None = None) -> None:
    api_id = os.environ.get("TELEGRAM_API_ID")
    api_hash = os.environ.get("TELEGRAM_API_HASH")
    if not api_id or not api_hash:
        raise RuntimeError("TELEGRAM_API_ID / TELEGRAM_API_HASH не заданы")
    config = Config.read(config_path.expanduser())
    session_path = session_override.expanduser().resolve() if session_override else config.session
    if session_override and not session_path.is_file():
        raise FileNotFoundError(f"Account2 session file not found: {session_path}")
    client = TelegramClient(str(session_path), int(api_id), api_hash)
    try:
        await client.connect()
        if not await client.is_user_authorized():
            raise RuntimeError("Telegram-сессия не авторизована")
        me = await client.get_me()
        username = str(getattr(me, "username", None) or "")
        if username.casefold() != EXPECTED_USERNAME:
            display_name = " ".join(
                str(value or "").strip()
                for value in (
                    getattr(me, "first_name", None),
                    getattr(me, "last_name", None),
                )
                if str(value or "").strip()
            )
            raise RuntimeError(
                "Конфиг открыл не ожидаемый аккаунт: username="
                + (username or "нет")
                + "; имя="
                + (display_name or "нет")
                + "; сбор остановлен"
            )

        grouped = {}
        entity_cache = {}
        total = 0
        with_origin = 0
        async for message in client.iter_messages("me", reverse=True):
            total += 1
            forward = getattr(message, "fwd_from", None)
            origin_peer = getattr(forward, "from_id", None) if forward else None
            saved_peer = getattr(message, "saved_peer_id", None)
            if saved_peer is None:
                saved_peer = getattr(message, "saved_from_peer", None)
            peer = origin_peer or saved_peer
            pid = marked_peer_id(peer)
            from_name = str(getattr(forward, "from_name", None) or "").strip() if forward else ""
            username_name = ""
            title = ""
            if peer is not None and pid is not None:
                entity = entity_cache.get(pid)
                if entity is None:
                    try:
                        entity = await client.get_entity(peer)
                    except Exception:
                        entity = None
                    entity_cache[pid] = entity
                if entity is not None:
                    title = str(getattr(entity, "title", None) or "").strip()
                    username_name = str(getattr(entity, "username", None) or "").strip()
            label = from_name or title or (("@" + username_name) if username_name else "") or "Источник скрыт/не распознан"
            if peer is not None or from_name:
                with_origin += 1
            key = (pid, label.casefold())
            row = grouped.setdefault(key, {
                "peer_id": pid,
                "label": label,
                "username": username_name or None,
                "message_count": 0,
                "known_peer_match": pid in KNOWN_PEERS,
                "sample_saved_message_ids": [],
                "sample_source_message_ids": [],
            })
            row["message_count"] += 1
            if len(row["sample_saved_message_ids"]) < 8:
                row["sample_saved_message_ids"].append(int(message.id))
            src_id = (
                getattr(forward, "channel_post", None) if forward else None
            ) or getattr(message, "saved_from_msg_id", None)
            if src_id is not None and len(row["sample_source_message_ids"]) < 8:
                row["sample_source_message_ids"].append(int(src_id))

        rows = sorted(grouped.values(), key=lambda item: (-item["message_count"], item["label"].casefold()))
        likely = [
            row for row in rows
            if row["known_peer_match"] or any(
                token in row["label"].casefold() or token in str(row.get("username") or "").casefold()
                for token in ("podzemski", "morskoy", "medvedev")
            )
        ]
        result = {
            "account_username": username,
            "total_saved_messages": total,
            "messages_with_source_metadata": with_origin,
            "source_groups": len(rows),
            "likely_target_sources": likely,
            "sources": rows,
        }
        output_path = output_path.expanduser()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        output_path.chmod(0o600)
        print(f"ГОТОВО | аккаунт @{username}; сообщений: {total}; групп источников: {len(rows)}; файл: {output_path}")
    finally:
        await client.disconnect()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--session", type=Path, help="Explicit authorized session file; leaves config untouched")
    args = parser.parse_args()
    asyncio.run(inspect(args.config, args.output, args.session))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
