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
from telega_capture.config import Config, secure_local_auth_paths
from telethon import TelegramClient, utils


REPO_ROOT = Path(__file__).resolve().parents[1]
REVIEWER = REPO_ROOT / "scripts" / "review_saved_posts_peerid.py"

ACCOUNTS = (
    {
        "label": "A1",
        "expected_user_id": 7596287797,
        "sources": (
            ("SV bet", -1002442890395),
            ("Ameneli Bets", -1001711631706),
        ),
    },
    {
        "label": "A2",
        "expected_user_id": 415347578,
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
        session_name = config.session.name
        if not session_name.endswith(".session"):
            session_name += ".session"
        session_file = config.session.with_name(session_name).resolve()
        if session_file in seen_sessions:
            raise ValueError(f"{account['label']}: конфиги указывают на одну MTProto-сессию")
        seen_sessions.add(session_file)
        loaded.append({
            **account, "config_path": config_path, "session_path": config.session,
            "session_file": session_file,
        })
    return loaded


async def preflight(accounts: list[dict]) -> None:
    api_id = os.environ.get("TELEGRAM_API_ID")
    api_hash = os.environ.get("TELEGRAM_API_HASH")
    if not api_id or not api_hash:
        raise RuntimeError("TELEGRAM_API_ID / TELEGRAM_API_HASH не заданы в этом окне Termux")

    for account in accounts:
        session_file = account.get("session_file")
        if session_file is None:
            session_path = Path(account["session_path"])
            session_file = session_path if session_path.name.endswith(".session") else Path(f"{session_path}.session")
        secure_local_auth_paths(account.get("config_path"), session_file)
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

            dialog_ids = {utils.get_peer_id(dialog.entity) async for dialog in client.iter_dialogs()}
            for source_name, expected_peer_id in account["sources"]:
                if expected_peer_id not in dialog_ids:
                    raise RuntimeError(
                        f"{account['label']}: канал «{source_name}» с peer_id "
                        f"{expected_peer_id} не найден в этой сессии"
                    )
        finally:
            await client.disconnect()


def add_provenance(path: Path, account: dict, source_name: str, source_peer_id: int) -> int:
    posts = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(posts, list) or not all(isinstance(post, dict) for post in posts):
        raise ValueError(f"Неожиданный формат файла сбора: {path}")
    if any(post.get("source_peer_id") != source_peer_id for post in posts):
        raise ValueError(f"peer ID в выгрузке не совпадает с {source_peer_id}: {path}")
    for post in posts:
        post["capture_account"] = account["label"]
        post["capture_account_user_id"] = account["expected_user_id"]
        post["capture_source_name"] = source_name
        post["capture_source_peer_id"] = source_peer_id
    atomic_json(path, posts)
    return len(posts)


def main() -> int:
    raise RuntimeError("CAPTURE_PROSPECTIVE_ROUTE_REQUIRED")
    os.umask(0o077)
    parser = argparse.ArgumentParser(
        description="Однократный сбор пересланных постов из Избранного аккаунтов A1 и A2"
    )
    parser.add_argument("--a1-config", type=Path, required=True)
    parser.add_argument("--a2-config", type=Path, required=True)
    parser.add_argument(
        "--output",
        type=Path,
        help="Новая пустая папка результата; по умолчанию создаётся уникальная папка в Download",
    )
    parser.add_argument("--dry-run", action="store_true", help="Показать список источников без Telegram")
    args = parser.parse_args()

    manifest_path = None
    manifest = None
    try:
        accounts = read_accounts({"A1": args.a1_config, "A2": args.a2_config})
        print("Источники для однократного запуска:")
        for account in accounts:
            print(f"  {account['label']} ({account['expected_user_id']}):")
            for name, peer_id in account["sources"]:
                print(f"    {name} [{peer_id}]")
        if args.dry_run:
            return 0

        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        if args.output:
            output_root = args.output.expanduser().resolve()
        else:
            output_root = Path.home() / "storage/shared/Download/TELEGA_CAPTURE_MTPROTO" / f"two-account-{stamp}"
        if output_root.exists():
            raise FileExistsError(f"Папка уже существует, выбери новую: {output_root}")
        for account in accounts:
            if not account["session_file"].is_file():
                raise FileNotFoundError(f"{account['label']}: файл MTProto-сессии отсутствует")
        asyncio.run(preflight(accounts))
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
            for index, (source_name, source_peer_id) in enumerate(account["sources"]):
                slug = normalize_name(source_name) or str(abs(source_peer_id))
                source_output = output_root / account["label"] / f"{slug}-{abs(source_peer_id)}"
                command = [
                    sys.executable,
                    str(REVIEWER),
                    "--config", str(account["config_path"]),
                    "--source", source_name,
                    "--expected-peer-id", str(source_peer_id),
                    "--expected-account-id", str(account["expected_user_id"]),
                    "--output", str(source_output),
                    "--collect-only",
                ]
                if index == 0:
                    account_result["review_required"] = str(source_output / "review_required.json")
                    for _, peer in account["sources"]:
                        command.extend(("--review-account-peer-id", str(peer)))
                manifest["current_source"] = {
                    "account": account["label"], "name": source_name, "peer_id": source_peer_id,
                }
                atomic_json(manifest_path, manifest)
                print(f"Собираю {account['label']}: {source_name}", flush=True)
                completed = subprocess.run(command, check=False)
                if completed.returncode:
                    manifest["status"] = "failed"
                    manifest["return_code"] = completed.returncode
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
                manifest.pop("current_source")
                atomic_json(manifest_path, manifest)

        manifest["status"] = "complete"
        manifest["completed_at"] = datetime.now(timezone.utc).isoformat()
        atomic_json(manifest_path, manifest)
        print(f"Готово. Результаты: {output_root}", flush=True)
        return 0
    except Exception as exc:
        if manifest_path is not None and manifest is not None:
            manifest["status"] = "failed"
            try:
                atomic_json(manifest_path, manifest)
            except OSError as manifest_error:
                parser.exit(2, f"{exc} (ошибка записи отчёта: {manifest_error})\n")
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
