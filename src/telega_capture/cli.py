import argparse
import asyncio
import getpass
import json
import os
from pathlib import Path
import sys

from .collector import Collector
from .config import Config
from .store import Store
from .parser import parse_message


def emit(value):
    print(json.dumps(value, ensure_ascii=False, indent=2))


async def online(args, config, store):
    # Import only for online commands; local checks and tests need no dependency.
    from telethon import TelegramClient, utils
    api_id = os.environ.get("TELEGRAM_API_ID")
    api_hash = os.environ.get("TELEGRAM_API_HASH")
    if not api_id or not api_hash:
        raise ValueError("Set TELEGRAM_API_ID and TELEGRAM_API_HASH locally; never send them to chat")
    config.session.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    client = TelegramClient(str(config.session), int(api_id), api_hash)
    try:
        await client.connect()
        if args.command == "login":
            await client.start(phone=lambda: input("Phone (local terminal): "),
                               code_callback=lambda: getpass.getpass("Telegram code: "),
                               password=lambda: getpass.getpass("2FA password: "))
            emit({"authorized": await client.is_user_authorized()})
            return
        if not await client.is_user_authorized():
            raise ValueError("Local session is not authorized. Run telega-capture login in Termux")
        collector = Collector(client, store, config.since)
        for source in config.sources:
            if args.command == "audit" and str(source) != args.source:
                continue
            entity = await client.get_entity(source)
            chat_id = utils.get_peer_id(entity)
            store.source(chat_id, str(source))
            if args.command == "sync":
                result = await collector.sync(entity, chat_id, config.overlap_ids)
            else:
                result = await collector.audit(entity, chat_id, args.start, args.end)
            emit({"source": str(source), "chat_id": chat_id, **result})
    finally:
        await client.disconnect()


def main(argv=None):
    os.umask(0o077)
    parser = argparse.ArgumentParser(description="TELEGA_CAPTURE: Telegram MTProto source archive")
    parser.add_argument("--config", type=Path, default=Path("config.json"))
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("login", "sync", "status", "verify", "revision-audit"):
        sub.add_parser(name)
    audit = sub.add_parser("audit", help="Re-fetch a bounded ID interval; never advances checkpoint")
    audit.add_argument("--source", required=True, help="Exact source value from config")
    audit.add_argument("--start", type=int, required=True)
    audit.add_argument("--end", type=int, required=True)
    parse_json = sub.add_parser("parse-json", help="Parse one archived Telegram JSON snapshot without changing it")
    parse_json.add_argument("--input", type=Path, required=True, help="Path to one raw Telegram JSON snapshot")
    parse_json.add_argument("--ocr-json", type=Path, help="Optional OCR JSON list or object with a blocks list")
    parse_json.add_argument("--source-chat-id")
    parse_json.add_argument("--source-revision-id")
    args = parser.parse_args(argv)
    store = None
    try:
        if args.command == "parse-json":
            message = json.loads(args.input.read_text(encoding="utf-8"))
            if not isinstance(message, dict):
                raise ValueError("Input JSON must be one Telegram message object")
            ocr_blocks = []
            if args.ocr_json:
                ocr_payload = json.loads(args.ocr_json.read_text(encoding="utf-8"))
                if isinstance(ocr_payload, dict):
                    ocr_payload = ocr_payload.get("blocks")
                if not isinstance(ocr_payload, list) or any(not isinstance(block, dict) for block in ocr_payload):
                    raise ValueError("OCR JSON must be a list of objects or an object containing a blocks list")
                ocr_blocks = ocr_payload
            emit(parse_message(
                message,
                source_chat_id=args.source_chat_id,
                source_revision_id=args.source_revision_id,
                ocr_blocks=ocr_blocks,
            ))
            return 0
        config = Config.read(args.config)
        if args.command == "audit":
            if args.source not in {str(x) for x in config.sources}:
                raise ValueError("audit source must be listed in config")
            if args.start < 1 or args.end < args.start or args.end - args.start + 1 > 10000:
                raise ValueError("audit requires 1..10000 positive IDs")
        store = Store(config.data_dir)
        store.bind_since(config.since)
        if args.command == "status":
            emit(store.report())
        elif args.command == "revision-audit":
            emit(store.revision_audit())
        elif args.command == "verify":
            errors = store.verify()
            emit({"ok": not errors, "errors": errors})
            return 1 if errors else 0
        else:
            asyncio.run(online(args, config, store))
        return 0
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        # Telegram exceptions may contain private source content or identifiers.
        # Keep details local under explicit operator control, never log credentials.
        print(f"Capture stopped ({type(exc).__name__}). Check local config, session, access and disk; rerun safely.", file=sys.stderr)
        return 1
    finally:
        if store:
            store.close()


if __name__ == "__main__":
    raise SystemExit(main())
