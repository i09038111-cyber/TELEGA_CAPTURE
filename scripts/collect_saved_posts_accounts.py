#!/usr/bin/env python3
"""Run the Saved Messages collector for the reviewed A1/A2 source inventory.

This is an explicit, one-shot command. It never runs in the background.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from telega_capture.config import Config
from telethon import TelegramClient, utils


REPO_ROOT = Path(__file__).resolve().parents[1]
REVIEWER = REPO_ROOT / "scripts" / "review_saved_posts_peerid.py"

ACCOUNTS = (
    {
        "label": "A1",
        "expected_user_id": 7596287797,
        "config": Path("config.json"),
        "sources": (
            ("SV bet", -1002442890395),
            ("Ameneli Bets", -1001711631706),
        ),
    },
    {
        "label": "A2",
        "expected_user_id": 415347578,
        "config": Path("config_account2.json"),
        "sources": (
            ("10 STAVOK® | SPORT", -1003381227122),
            ("FAMILY ROOM", -1002552760015),
            ("QuickIntent", -1002336142909),
            ("VIP ROOM", -1002295132322),
            ("Фактор", -1002282158065),
            ("Medvedev", -1002059967080),
            ("STATIST", -1001444054755),
            ("PODZEMSKIY", -1001325735474),
        ),
    },
)


def normalize_name(value: object) -> str:
    return re.sub(r"[^a-z0-9а-я]", "", str(value or "").casefold().lstrip("@"))


def atomic_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(prefix=".two-account-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_name, path)
    finally:
        Path(temporary_name).unlink(missing_ok=True)


def read_accounts(config_paths: dict[str, Path]) -> list[dict]:
    loaded = []
    seen_sessions: set[Path] = set()
    for account in ACCOUNTS:
        config_path = config_paths[account["label"]].expanduser().resolve()
        config = Config.read(config_path)
        if config.session in seen_sessions:
            raise ValueError(f"{account['label']}: конфиги указывают на одну MTProto-сессию")
        seen_sessions.add(config.session)
        loaded.append({**account, "config_path": config_path, "session_path": config.session})
    return loaded


async def preflight(accounts: list[dict]) -> None:
    api_id = os.environ.get("TELEGRAM_API_ID")
    api_hash = os.environ.get("TELEGRAM_API_HASH")
    if not api_id or not api_hash:
        raise RuntimeError("TELEGRAM_API_ID / TELEGRAM_API_HASH не заданы в этом окне Termux")

    for account in accounts:
        client = TelegramClient(str(account["session_path"]), int(api_id), api_hash)
        try:
            await client.connect()
            if not await client.is_user_authorized():
                raise RuntimeError(f"{account['label']}: Telegram-сессия не авторизована")
            me = await client.get_me()
            actual_id = int(getattr(me, "id", 0) or 0)
            if actual_id != account["expected_user_id"]:
                raise RuntimeError(
                    f"{account['label']}: ожидался user_id {account['expected_user_id']}, "
                    f"сессия вернула {actual_id}; сбор остановлен"
                )

            dialogs_by_peer: dict[int, list[str]] = {}
            async for dialog in client.iter_dialogs():
                entity = dialog.entity
                peer = utils.get_peer_id(entity)
                title = str(
                    getattr(entity, "title", None)
                    or getattr(entity, "username", None)
                    or getattr(dialog, "name", None)
                    or ""
                )
                dialogs_by_peer.setdefault(peer, []).append(title)

            for source_name, expected_peer_id in account["sources"]:
                names = dialogs_by_peer.get(expected_peer_id, [])
                if not names or not any(normalize_name(name) == normalize_name(source_name) for name in names):
                    raise RuntimeError(
                        f"{account['label']}: peer_id {expected_peer_id} не совпал с чатом "
                        f"«{source_name}» в этой сессии; сбор остановлен"
                    )
        finally:
            await client.disconnect()


def add_provenance(path: Path, account: dict, source_name: str, source_peer_id: int) -> int:
    posts = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(posts, list) or not all(isinstance(post, dict) for post in posts):
        raise ValueError(f"Неожиданный формат файла сбора: {path}")
    for post in posts:
        post["capture_account"] = account["label"]
        post["capture_account_user_id"] = account["expected_user_id"]
        post["capture_source_name"] = source_name
        post["capture_source_peer_id"] = source_peer_id
    atomic_json(path, posts)
    return len(posts)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Однократный сбор пересланных постов из Избранного аккаунтов A1 и A2"
    )
    parser.add_argument("--a1-config", type=Path, default=Path("config.json"))
    parser.add_argument("--a2-config", type=Path, default=Path("config_account2.json"))
    parser.add_argument(
        "--output",
        type=Path,
        help="Новая пустая папка результата; по умолчанию создаётся уникальная папка в Download",
    )
    parser.add_argument("--dry-run", action="store_true", help="Показать список источников без Telegram")
    args = parser.parse_args()

    try:
        accounts = read_accounts({"A1": args.a1_config, "A2": args.a2_config})
        print("Источники для однократного запуска:")
        for account in accounts:
            print(f"  {account['label']} ({account['expected_user_id']}):")
            for name, peer_id in account["sources"]:
                print(f"    {name} [{peer_id}]")
        if args.dry_run:
            return 0

        asyncio.run(preflight(accounts))

        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        if args.output:
            output_root = args.output.expanduser().resolve()
        else:
            output_root = Path.home() / "storage/shared/Download/TELEGA_CAPTURE_MTPROTO" / f"two-account-{stamp}"
        if output_root.exists():
            raise FileExistsError(f"Папка уже существует, выбери новую: {output_root}")
        output_root.mkdir(parents=True, mode=0o700)

        manifest = {
            "started_at": datetime.now(timezone.utc).isoformat(),
            "status": "running",
            "accounts": [],
        }
        manifest_path = output_root / "run_manifest.json"
        atomic_json(manifest_path, manifest)

        for account in accounts:
            account_result = {
                "label": account["label"],
                "user_id": account["expected_user_id"],
                "config": str(account["config_path"]),
                "sources": [],
            }
            manifest["accounts"].append(account_result)
            for source_name, source_peer_id in account["sources"]:
                slug = normalize_name(source_name) or str(abs(source_peer_id))
                source_output = output_root / account["label"] / f"{slug}-{abs(source_peer_id)}"
                command = [
                    sys.executable,
                    str(REVIEWER),
                    "--config", str(account["config_path"]),
                    "--source", source_name,
                    "--output", str(source_output),
                    "--collect-only",
                ]
                print(f"Собираю {account['label']}: {source_name}", flush=True)
                completed = subprocess.run(command, check=False)
                if completed.returncode:
                    manifest["status"] = "failed"
                    manifest["failed_source"] = {
                        "account": account["label"],
                        "source": source_name,
                        "return_code": completed.returncode,
                    }
                    atomic_json(manifest_path, manifest)
                    return completed.returncode
                posts_path = source_output / "saved_posts.json"
                count = add_provenance(posts_path, account, source_name, source_peer_id)
                account_result["sources"].append({
                    "name": source_name,
                    "peer_id": source_peer_id,
                    "output": str(source_output),
                    "post_count": count,
                })
                atomic_json(manifest_path, manifest)

        manifest["status"] = "complete"
        manifest["completed_at"] = datetime.now(timezone.utc).isoformat()
        atomic_json(manifest_path, manifest)
        print(f"Готово. Результаты: {output_root}", flush=True)
        return 0
    except Exception as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
