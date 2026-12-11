import argparse
import asyncio
import getpass
import json
import os
import re
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import time
from hashlib import sha256

from .collector import Collector
from .config import Config, secure_local_auth_paths
from .store import Store
from .channel_rules import get_channel_rule
from .parser import parse_message


def emit(value):
    print(json.dumps(value, ensure_ascii=False, indent=2))


async def online(args, config, store):
    # Omit excluded channels from multi-source sync without blocking other sources.
    raise RuntimeError("CAPTURE_PROSPECTIVE_ROUTE_REQUIRED")
    if args.command == "login":
        allowed_sources = []
    else:
        candidates = [
            source for source in config.sources
            if args.command != "audit" or str(source) == args.source
        ]
        excluded_sources = [
            source for source in candidates
            if get_channel_rule(source).get("excluded_from_processing")
        ]
        if args.command == "audit" and excluded_sources:
            raise ValueError(f"Source is excluded from audit: {args.source}")
        for source in excluded_sources:
            emit({"source": str(source), "skipped": "excluded_from_processing"})
        allowed_sources = [
            source for source in candidates if source not in excluded_sources
        ]
        if not allowed_sources:
            return
    # Import only for online commands; local checks and tests need no dependency.
    from telethon import TelegramClient, utils
    api_id = os.environ.get("TELEGRAM_API_ID")
    api_hash = os.environ.get("TELEGRAM_API_HASH")
    if not api_id or not api_hash:
        raise ValueError("Set TELEGRAM_API_ID and TELEGRAM_API_HASH locally; never send them to chat")
    session_file = config.session if str(config.session).endswith(".session") else Path(f"{config.session}.session")
    secure_local_auth_paths(args.config, session_file)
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
        for source in allowed_sources:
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


def _load_ocr_index(path):
    if path is None:
        return {}
    raw = path.read_text(encoding="utf-8")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        try:
            payload = [json.loads(line) for line in raw.splitlines() if line.strip()]
        except json.JSONDecodeError as exc:
            raise ValueError("OCR input must be a JSON list/object or JSONL blocks") from exc
    if isinstance(payload, dict):
        payload = payload.get("blocks")
    if not isinstance(payload, list) or any(not isinstance(block, dict) for block in payload):
        raise ValueError("OCR JSON must be a list of blocks or an object containing a blocks list")
    index = {}
    for block in payload:
        media_sha = block.get("media_sha")
        if (
            not isinstance(media_sha, str)
            or len(media_sha) != 64
            or any(char not in "0123456789abcdef" for char in media_sha)
            or not isinstance(block.get("text"), str)
        ):
            raise ValueError("Every OCR block requires a 64-character media_sha and text")
        index.setdefault(media_sha, []).append(block)
    return index



def _load_media_exclusions(path):
    if path is None:
        return set()
    raw = path.expanduser().read_text(encoding="utf-8")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("Exclusion input must be a JSON object or JSON list") from exc
    values = payload.get("excluded_media_sha") if isinstance(payload, dict) else None
    if not isinstance(values, list) or any(
        not isinstance(value, str)
        or len(value) != 64
        or any(char not in "0123456789abcdef" for char in value)
        for value in values
    ):
        raise ValueError("Exclusion JSON must contain an excluded_media_sha list of SHA-256 values")
    return set(values)


def _load_ocr_corrections(path):
    if path is None:
        return {}
    try:
        payload = json.loads(path.expanduser().read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError("Correction input must be a JSON object") from exc
    values = payload.get("corrections") if isinstance(payload, dict) else None
    if not isinstance(values, dict) or any(
        not isinstance(media_sha, str)
        or len(media_sha) != 64
        or any(char not in "0123456789abcdef" for char in media_sha)
        or not isinstance(text, str)
        for media_sha, text in values.items()
    ):
        raise ValueError("Correction JSON must contain a corrections object keyed by media SHA-256")
    return {
        media_sha: [{
            "media_sha": media_sha,
            "text": text,
            "engine": "manual",
            "version": "gallery",
        }]
        for media_sha, text in values.items()
    }

def _load_reviewed_records(path):
    if path is None:
        return {}
    records_by_message = {}
    for number, line in enumerate(path.expanduser().read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        record = json.loads(line)
        if not isinstance(record, dict):
            raise ValueError(f"Reviewed JSONL line {number} must be an object")
        message_id = record.get("source_message_id")
        if message_id is not None:
            records_by_message.setdefault(str(message_id), []).append(record)
    return records_by_message


def _record_has_media(record, media_sha):
    if media_sha in (record.get("media_sha256") or []):
        return True
    for item in record.get("ocr", []):
        if isinstance(item, dict) and item.get("media_sha") == media_sha:
            return True
    for leg in record.get("legs", []):
        if not isinstance(leg, dict):
            continue
        for item in (leg.get("evidence") or {}).values():
            if isinstance(item, dict) and item.get("media_sha") == media_sha:
                return True
    return False


def _file_sha256(path):
    digest = sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _output_path(requested, prefix):
    if requested is not None:
        return requested.expanduser().resolve()
    shared_downloads = Path.home() / "storage" / "shared" / "Download"
    if not shared_downloads.is_dir():
        raise ValueError("Android Download storage is unavailable; run termux-setup-storage or pass --output")
    output_dir = shared_downloads / "TELEGA_CAPTURE_MTPROTO"
    output_dir.mkdir(parents=True, exist_ok=True)
    return output_dir / f"{prefix}-{time.time_ns()}.jsonl"


def export_media_manifest(args):
    root = args.data_dir.expanduser().resolve()
    output = _output_path(args.output, "media-manifest")
    if output == root or root in output.parents:
        raise ValueError("Manifest output must be outside the capture data directory")
    database = root / "capture.sqlite3"
    if database.is_symlink() or not database.is_file():
        raise ValueError("Capture database is missing or unsafe")
    connection = sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)
    temp_path = None
    try:
        if connection.execute("PRAGMA user_version").fetchone()[0] < 2:
            raise ValueError("Run the normal status or sync command first to migrate this archive to schema 2")
        rows = connection.execute(
            "SELECT media_sha,MIN(media_path) FROM revisions "
            "WHERE chat_id=? AND media_sha IS NOT NULL AND media_path IS NOT NULL "
            "GROUP BY media_sha ORDER BY media_sha",
            (args.chat_id,),
        )
        output.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix=".telega-media-", dir=output.parent)
        temp_path = Path(temp_name)
        count = 0
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            for digest, rel_path in rows:
                expected = f"blobs/{digest[:2]}/{digest}" if isinstance(digest, str) else ""
                if (
                    not isinstance(digest, str)
                    or len(digest) != 64
                    or any(char not in "0123456789abcdef" for char in digest)
                    or rel_path != expected
                ):
                    raise ValueError("Unsafe archived media path")
                media_path = root / expected
                if any(part.is_symlink() for part in (root / "blobs", root / "blobs" / digest[:2], media_path)):
                    raise ValueError("Unsafe archived media symlink")
                if _file_sha256(media_path) != digest:
                    raise ValueError(f"Archived media hash mismatch: {digest}")
                stream.write(json.dumps({"media_sha": digest, "media_path": rel_path}, separators=(",", ":")) + "\n")
                count += 1
            if count == 0:
                raise ValueError(f"No archived media found for chat {args.chat_id}")
            stream.flush()
            os.fsync(stream.fileno())
        fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as destination, temp_path.open("rb") as source:
                shutil.copyfileobj(source, destination)
                destination.flush()
                os.fsync(destination.fileno())
        except BaseException:
            output.unlink(missing_ok=True)
            raise
        dir_fd = os.open(output.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
        emit({"chat_id": args.chat_id, "media_files": count, "output": str(output)})
        return 0
    finally:
        connection.close()
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def _antigol_fon_archive_bets(messages, source_label):
    """Extract one bet per Alpinbet forecast, preferring its individual result."""
    records = {}
    markers = {"✅": "WIN", "✖": "LOSS", "❌": "LOSS", "♻": "REFUND"}
    for message in messages:
        body = (message.get("message") or "").strip()
        header = re.match(r"(Рассылка )?(FonaT|Foritm)[ \t]*\n", body)
        start = re.search(r"(\d{2}\.\d{2}\.\d{4}), (\d{2}:\d{2}) \[GMT\+3\]", body)
        bot = re.search(r"Бот (\w+)", body)
        price = re.search(r"Коэффициент\s+(\d+[.,]\d+)", body)
        if not all((header, start, bot, price)):
            continue
        result_post = bool(header[1])
        if result_post:
            pick = re.search(r"(?m)^([^\n]+)\n([^\n]+)\nИтоговый счет игры[ \t]*(.*)$", body)
            if not pick:
                continue
            event, selection, score = (value.strip() for value in pick.groups())
        else:
            event_line = re.search(r"(?m)^⚔️?([^\n]+)", body)
            pick_line = re.search(r"(?m)^🌟([^\n]+)", body)
            if not event_line or not pick_line:
                continue
            event, selection, score = event_line[1].strip(), pick_line[1].strip(), ""
        outcome = re.search(r"(?m)^Прибыль:[^\n]*?([✅✖❌♻])", body) if result_post else None
        status = markers[outcome[1]] if outcome else None
        post_id = message["id"]
        forecast = next(
            (match[1] for entity in message.get("entities") or []
             if (match := re.search(r"/forecast/[^/]+/(\d+)", entity.get("url") or ""))),
            None,
        )
        market = selection.partition(". ")[0]
        odds = price[1].replace(",", ".")
        key = ("forecast", forecast) if forecast else ("post", post_id)
        if key in records and (not result_post or records[key]["reported_status"] and not status):
            continue
        fields = [] if status else ["reported_status"]
        records[key] = {
            "source_chat_id": -1001988779690, "source_message_id": post_id,
            "source_message_date": message.get("date"), "source_label": source_label,
            "source_message_url": f"https://t.me/{source_label}/{post_id}",
            "channel_rule_profile": "antigol_fon", "record_type": "tip_card",
            "ticket_structure": "single", "report_date": start[1], "series": header[2],
            "bot": bot[1], "forecast_id": forecast, "reported_status": status,
            "review_needed": bool(fields), "review_needed_fields": fields,
            "legs": [{
                "event": event, "market": market, "selection": selection,
                "event_time_raw": f"{start[2]} GMT+3", "odds": odds,
                "score_raw": score or None, "reported_status": status,
            }],
        }
    return list(records.values())


def _antigol_fon_summary_gaps(messages):
    """Audit daily totals without turning a summary into a bet or an outcome."""
    summaries = {}
    forecasts = {}
    labels = ("WIN", "LOSS", "REFUND")
    markers = {"✅": "WIN", "✖": "LOSS", "❌": "LOSS", "♻": "REFUND"}
    for message in messages:
        body = (message.get("message") or "").strip()
        summary = re.match(
            r"Статистика рассылки (\w+) за (\d{2}\.\d{2}\.\d{4})\s+"
            r"(\d+)\s*✅\s*/\s*(\d+)\s*[✖❌]\ufe0f?\s*/\s*(\d+)\s*♻", body,
        )
        if summary:
            series, day, *totals = summary.groups()
            summaries[day, series] = (message["id"], tuple(map(int, totals)))
            continue
        series = re.match(r"(?:Рассылка )?(FonaT|Foritm)[ \t]*\n", body)
        day = re.search(r"(\d{2}\.\d{2}\.\d{4}), \d{2}:\d{2} \[GMT\+3\]", body)
        if not series or not day or not re.search(r"Коэффициент\s+\d+[.,]\d+", body):
            continue
        forecast = next(
            (match[1] for entity in message.get("entities") or []
             if (match := re.search(r"/forecast/[^/]+/(\d+)", entity.get("url") or ""))),
            str(message["id"]),
        )
        key = (day[1], series[1], forecast)
        marker = re.search(r"(?m)^Прибыль:[^\n]*?([✅✖❌♻])", body)
        status = markers[marker[1]] if marker else None
        if key not in forecasts or status:
            forecasts[key] = (message["id"], status)

    gaps = []
    for (day, series), (post_id, totals) in summaries.items():
        entries = [value for (date, feed, _), value in forecasts.items()
                   if (date, feed) == (day, series)]
        unknown = [message_id for message_id, status in entries if status is None]
        actual = tuple(sum(status == label for _, status in entries) for label in labels)
        if totals != actual or unknown:
            gaps.append({
                "summary_post_id": post_id, "report_date": day, "series": series,
                "missing_forecasts": max(0, sum(totals) - len(entries)),
                "unconfirmed_post_ids": unknown,
                "summary_minus_confirmed": dict(zip(
                    labels, (expected - confirmed for expected, confirmed in zip(totals, actual)),
                )),
            })
    return gaps


def parse_archive(args):
    root = args.data_dir.expanduser().resolve()
    output = _output_path(args.output, "parsed")
    if output == root or root in output.parents:
        raise ValueError("Parser output must be outside the capture data directory")
    database = root / "capture.sqlite3"
    if database.is_symlink() or not database.is_file():
        raise ValueError("Capture database is missing or unsafe")
    ocr_index = _load_ocr_index(args.ocr_json)
    excluded_media = _load_media_exclusions(args.exclude_json)
    ocr_index.update(_load_ocr_corrections(args.corrections_json))
    reviewed_by_message = _load_reviewed_records(args.reviewed_json)
    connection = sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    if connection.execute("PRAGMA user_version").fetchone()[0] < 2:
        connection.close()
        raise ValueError("Run the normal status or sync command first to migrate this archive to schema 2")
    temp_path = None
    count = 0
    bet_count = 0
    bet_revision_count = 0
    used_ocr_media = set()
    try:
        rows = connection.execute(
            "SELECT r.chat_id,r.message_id,r.id,r.raw_sha,r.raw_path,r.media_sha,r.message_date "
            "FROM revisions r WHERE r.chat_id=? AND r.content_sha IS NOT NULL "
            "AND r.id=(SELECT MAX(r2.id) FROM revisions r2 "
            "WHERE r2.chat_id=r.chat_id AND r2.message_id=r.message_id "
            "AND r2.content_sha=r.content_sha) "
            "ORDER BY r.message_id,r.id",
            (args.chat_id,),
        )
        output.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix=".telega-parse-", dir=output.parent)
        temp_path = Path(temp_name)
        source_row = connection.execute(
            "SELECT label FROM sources WHERE chat_id=?", (args.chat_id,)
        ).fetchone()
        if source_row is None:
            raise ValueError(f"Unknown chat ID {args.chat_id}")
        source_label = source_row["label"].lstrip("@").casefold()
        channel_rule = get_channel_rule(source_row["label"] or args.chat_id)
        if channel_rule.get("excluded_from_processing"):
            raise ValueError(f"Source is excluded from archive parsing: {source_row['label']}")
        parsed_bets = []
        outcome_recaps = []
        fon_messages = {} if args.chat_id == -1001988779690 else None
        for row in rows:
            digest = row["raw_sha"]
            expected = f"raw/{digest[:2]}/{digest}"
            if (
                not isinstance(digest, str)
                or len(digest) != 64
                or any(char not in "0123456789abcdef" for char in digest)
                or row["raw_path"] != expected
            ):
                raise ValueError(f"Unsafe archived object for message {row['message_id']}")
            raw_path = root / expected
            if any(part.is_symlink() for part in (root / "raw", root / "raw" / digest[:2], raw_path)):
                raise ValueError(f"Unsafe archived object for message {row['message_id']}")
            payload = raw_path.read_bytes()
            if sha256(payload).hexdigest() != digest:
                raise ValueError(f"Archived JSON hash mismatch for message {row['message_id']}")
            message = json.loads(payload)
            if not isinstance(message, dict) or message.get("id") != row["message_id"]:
                raise ValueError(f"Invalid archived JSON identity for message {row['message_id']}")
            if fon_messages is not None:
                fon_messages[message["id"]] = message
                count += 1
                continue
            media_sha = row["media_sha"]
            blocks = () if media_sha in excluded_media else ocr_index.get(media_sha, ())
            if blocks:
                used_ocr_media.add(media_sha)
            result = parse_message(
                message,
                source_chat_id=row["chat_id"],
                source_label=source_row["label"],
                source_revision_id=row["id"],
                ocr_blocks=blocks,
            )
            # A saved OCR edit may omit a visible event name. Reuse only
            # previously reviewed fields for this exact message/media, and only
            # when the fresh parse left that field empty. Never carry outcomes.
            reviewed_matches = [
                item for item in reviewed_by_message.get(str(row["message_id"]), [])
                if media_sha not in excluded_media and _record_has_media(item, media_sha)
            ]
            manual_override = next(
                (item for item in reviewed_matches
                 if item.get("reviewed_override") and item.get("record_type") != "single"),
                None,
            )
            manual_singles = []
            if manual_override:
                result = json.loads(json.dumps(manual_override))
                result["source_chat_id"] = row["chat_id"]
                result["source_revision_id"] = row["id"]
                result["channel_rule_profile"] = manual_override.get("channel_rule_profile") or result.get("channel_rule_profile")
                manual_singles = [
                    json.loads(json.dumps(item)) for item in reviewed_matches
                    if item.get("record_type") == "single"
                    and item.get("express_parent_message_id") == row["message_id"]
                ]
            else:
                previous = next(
                    (item for item in reviewed_matches
                     if not item.get("reviewed_override")),
                    None,
                )
                if previous:
                    previous_legs = previous.get("legs") or []
                    for leg_index, leg in enumerate(result.get("legs", [])):
                        if leg_index >= len(previous_legs):
                            break
                        old_leg = previous_legs[leg_index]
                        if not isinstance(old_leg, dict):
                            continue
                        for field in ("event", "odds", "stake", "event_time_raw"):
                            if not leg.get(field) and old_leg.get(field):
                                leg[field] = old_leg[field]
                                leg.setdefault("evidence", {})[field] = {
                                    "source": "previous_manual_review",
                                    "media_sha": media_sha,
                                    "text": str(old_leg[field]),
                                }
                    if not result.get("stake") and previous.get("stake"):
                        result["stake"] = previous["stake"]
            result["source_label"] = source_row["label"]
            result["source_message_date"] = row["message_date"]
            result["source_message_url"] = (
                f"https://t.me/c/2005850194/{row['message_id']}"
                if row["chat_id"] == -1002005850194
                else f"https://t.me/{source_label}/{row['message_id']}"
            )
            count += 1
            if result.get("record_type") == "outcome_recap":
                outcome_recaps.append(result)
            elif result.get("legs") and result.get("record_type") != "recap":
                # Plain text recap posts are reports, not new bets. Keep
                # bookmaker slips with visible status as bet records.
                bet_revision_count += 1
                parsed_bets.append(result)
                generated_singles = result.pop("express_singles", [])
                single_records = manual_singles or generated_singles
                for single in single_records:
                    single["source_chat_id"] = row["chat_id"]
                    single["source_revision_id"] = row["id"]
                    single["channel_rule_profile"] = manual_override.get("channel_rule_profile") or result.get("channel_rule_profile")
                    single["source_label"] = source_row["label"]
                    single["source_message_date"] = row["message_date"]
                    single["source_message_url"] = result["source_message_url"]
                    parsed_bets.append(single)

        if count == 0:
            raise ValueError(f"No content revisions found for chat {args.chat_id}")

        # Resolve only explicit same-channel post links with one unambiguous outcome.
        by_message_id = {}
        for bet in parsed_bets:
            if bet.get("record_type") != "single":
                by_message_id[bet["source_message_id"]] = bet
        linked_updates = unmatched_updates = 0
        marker_for = {"WIN": "✅", "REFUND": "♻️", "LOSS": "❌"}
        for recap in (outcome_recaps if args.link_outcomes else ()):
            references = recap.get("telegram_references", [])
            outcomes = recap.get("reported_outcomes", [])
            statuses = {item.get("reported_status") for item in outcomes}
            if (
                len(references) != 1
                or references[0].get("channel") != source_label
                or len(statuses) != 1
                or next(iter(statuses)) not in marker_for
            ):
                unmatched_updates += 1
                continue
            target = by_message_id.get(references[0]["message_id"])
            if target is None:
                unmatched_updates += 1
                continue
            status = next(iter(statuses))
            target.setdefault("linked_outcomes", []).append({
                "reported_status": status,
                "reported_status_marker": marker_for[status],
                "source_message_id": recap.get("source_message_id"),
                "source_message_url": f"https://t.me/{source_label}/{recap.get('source_message_id')}",
                "reference": references[0],
                "evidence": outcomes,
            })
            direct_statuses = {
                leg.get("reported_status") for leg in target.get("legs", [])
                if leg.get("reported_status") in marker_for
            }
            if any(existing != status for existing in direct_statuses):
                target["reported_status"] = "unknown"
                target["reported_status_marker"] = None
                target.setdefault("warnings", []).append("conflicting linked and leg outcome evidence")
            else:
                target["reported_status"] = status
                target["reported_status_marker"] = marker_for[status]
            linked_updates += 1

        if fon_messages is not None:
            parsed_bets = _antigol_fon_archive_bets(fon_messages.values(), source_label)
            bet_revision_count = len(parsed_bets)
        bet_count = len(parsed_bets)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            for result in parsed_bets:
                stream.write(json.dumps(result, ensure_ascii=False, separators=(",", ":")) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as destination, temp_path.open("rb") as source:
                shutil.copyfileobj(source, destination)
                destination.flush()
                os.fsync(destination.fileno())
        except BaseException:
            output.unlink(missing_ok=True)
            raise
        dir_fd = os.open(output.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
        emit({
            "chat_id": args.chat_id,
            "parsed_revisions": count,
            "bet_records": bet_count,
            "non_bet_revisions_skipped": count - bet_revision_count,
            "additional_single_records": bet_count - bet_revision_count,
            "ocr_blocks_used": sum(len(ocr_index[media_sha]) for media_sha in used_ocr_media),
            "excluded_ocr_media": len(set(ocr_index) & excluded_media),
            "unmatched_ocr_media": len(set(ocr_index) - used_ocr_media - excluded_media),
            "outcome_recap_posts": len(outcome_recaps),
            "linked_outcome_updates": linked_updates,
            "unmatched_outcome_updates": unmatched_updates,
            **({"daily_summary_gaps": _antigol_fon_summary_gaps(fon_messages.values())}
               if fon_messages is not None else {}),
            "output": str(output),
        })
        return 0
    finally:
        connection.close()
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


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
    parse_json.add_argument("--source-label", help="Optional configured channel label for channel-specific parsing rules")
    parse_json.add_argument("--source-revision-id")
    parse_archive_args = sub.add_parser("parse-archive", help="Parse distinct content revisions from a capture database into JSONL")
    parse_archive_args.add_argument("--data-dir", type=Path, required=True, help="Capture data directory")
    parse_archive_args.add_argument("--chat-id", type=int, required=True, help="Numeric Telegram chat ID")
    parse_archive_args.add_argument("--output", type=Path, help="JSONL output path; defaults to Android Download/TELEGA_CAPTURE_MTPROTO")
    parse_archive_args.add_argument("--ocr-json", type=Path, help="OCR block list keyed by media_sha")
    parse_archive_args.add_argument("--exclude-json", type=Path, help="Skip OCR blocks listed by the screenshot gallery")
    parse_archive_args.add_argument("--corrections-json", type=Path, help="Override OCR text using gallery corrections")
    parse_archive_args.add_argument("--reviewed-json", type=Path, help="Use reviewed field fills; rows marked reviewed_override replace the parse for the matching source message and media")
    parse_archive_args.add_argument("--link-outcomes", action="store_true", help="Apply explicit linked outcomes from recap posts; disabled by default")
    media_args = sub.add_parser("media-manifest", help="List verified archived media for external OCR")
    media_args.add_argument("--data-dir", type=Path, required=True, help="Capture data directory")
    media_args.add_argument("--chat-id", type=int, required=True, help="Numeric Telegram chat ID")
    media_args.add_argument("--output", type=Path, help="JSONL manifest path; defaults to Android Download/TELEGA_CAPTURE_MTPROTO")
    args = parser.parse_args(argv)
    if args.command in {"login", "sync", "audit"}:
        raise RuntimeError("CAPTURE_PROSPECTIVE_ROUTE_REQUIRED")
    store = None
    try:
        if args.command == "parse-archive":
            return parse_archive(args)
        if args.command == "media-manifest":
            return export_media_manifest(args)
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
                source_label=args.source_label,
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
