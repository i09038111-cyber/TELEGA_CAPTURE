from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest import mock

from telethon import types

import rebuild_saved_posts
from legacy_online_fixture import legacy_module


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "kflg_saved_posts_2026-11-21.json"
EXPECTED = {
    1325: ("1.90", "WIN", "✅"),
    1326: ("2.23", "REFUND", "🔄"),
    1327: ("1.70", "LOSS", "❌"),
    1328: ("1.77", "WIN", "✅"),
    1329: ("1.86", "REFUND", "🔄"),
    1330: ("1.78", "WIN", "✅"),
    1331: ("1.71", "REFUND", "🔄"),
    1332: ("1.80", "WIN", "✅"),
    1333: ("1.93", "LOSS", "❌"),
    1334: ("2.29", "LOSS", "❌"),
    1335: ("1.74", "LOSS", "❌"),
}


class KflgReviewRegressionTests(unittest.TestCase):
    def test_eleven_reviewed_singles_odds_statuses_links_and_export(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            posts_path = root / "saved_posts.json"
            output = root / "recheck" / "rebuilt_trained.jsonl"
            posts_path.write_text(FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")

            summary = rebuild_saved_posts.rebuild(
                posts_path, output, None, None, "@kefolog"
            )
            self.assertEqual(summary["reviewed_training_records_applied"], 11)

            records = [
                json.loads(line)
                for line in output.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            self.assertEqual(len(records), 11)
            by_id = {record["source_message_id"]: record for record in records}
            self.assertEqual(set(by_id), set(EXPECTED))
            for message_id, (odds, status, marker) in EXPECTED.items():
                record = by_id[message_id]
                self.assertEqual(record["ticket_structure"], "single")
                self.assertEqual(len(record["legs"]), 1)
                self.assertEqual(record["legs"][0]["odds"], odds)
                self.assertEqual(record["legs"][0]["reported_status"], status)
                self.assertEqual(record["legs"][0]["reported_status_marker"], marker)
                self.assertFalse(record["review_needed"])
                self.assertEqual(
                    record["source_message_url"],
                    f"https://t.me/kefolog/{message_id}",
                )

            export = output.with_name("KFLG_KEFOLOGY_STATUS_ODDS.txt").read_text(
                encoding="utf-8"
            )
            export_lines = [line for line in export.splitlines() if line.strip()]
            self.assertEqual(len(export_lines), 11)
            self.assertTrue(all("https://t.me/kefolog/" in line for line in export_lines))
            self.assertTrue(all("| @" in line for line in export_lines))
            for message_id, (odds, status, _) in EXPECTED.items():
                displayed = rebuild_saved_posts._format_odds_for_display(odds)
                exact = f" [точный кэф {odds}]" if odds != displayed else ""
                self.assertIn(
                    f"https://t.me/kefolog/{message_id} | @{displayed}{exact} | {status}",
                    export_lines,
                )
            self.assertNotIn("флэт", export.casefold())
            self.assertNotIn("0.5", export)
            self.assertNotIn("+0.4", export)

    def test_unprefixed_flat_caption_coefficient_is_parsed(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            posts_path = root / "saved_posts.json"
            output = root / "result.jsonl"
            post = {
                "key": "untrained-kflg-post",
                "source_username": "c/2221674905",
                "source_name": "KFLG | Кэфология",
                "saved_message_ids": [19001],
                "source_message_id": 19001,
                "source_date": "2026-11-21T00:00:00+00:00",
                "date": "2026-11-21T00:00:00+00:00",
                "text": "⚽️ 0.5 флэта. 1.93\n\n❌ -0.5 фл.",
                "attachments": [],
            }
            posts_path.write_text(json.dumps([post], ensure_ascii=False), encoding="utf-8")

            rebuild_saved_posts.rebuild(posts_path, output, None, None, "@kefolog")

            record = json.loads(output.read_text(encoding="utf-8").splitlines()[0])
            self.assertEqual(record["legs"][0]["odds"], "1.93")
            self.assertEqual(record["legs"][0]["reported_status"], "LOSS")
            self.assertFalse(record["review_needed"])

    def test_unsettled_pick_keeps_market_price_source_and_calculation_note(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            posts_path = root / "saved_posts.json"
            output = root / "result.jsonl"
            export = root / "KFLG_KEFOLOGY_STATUS_ODDS.txt"
            post = {
                "key": "unsettled-kflg-post",
                "source_username": "kefolog",
                "source_message_id": 19003,
                "saved_message_ids": [29003],
                "source_date": "2026-11-21T00:00:00+00:00",
                "text": "Альфа — Бета\nТБ 2.5\nКф: 1.930",
                "attachments": [],
            }
            posts_path.write_text(json.dumps([post]), encoding="utf-8")

            rebuild_saved_posts.rebuild(posts_path, output, None, None, "@kefolog")
            first_output = output.read_bytes()
            first_export = export.read_bytes()
            record = json.loads(first_output)
            self.assertEqual(record["source_message_id"], 19003)
            self.assertEqual(len(record["legs"]), 1)
            (leg,) = record["legs"]
            self.assertEqual(leg["market"], "ТБ 2.5")
            self.assertEqual(leg["selection"], "ТБ 2.5")
            self.assertEqual(leg["odds"], "1.930")
            self.assertIsNone(leg.get("reported_status"))
            self.assertIsNone(leg.get("event_date"))
            self.assertEqual(
                export.read_text(encoding="utf-8").splitlines(),
                ["https://t.me/kefolog/19003 | Альфа - Бета | ТБ 2.5 | период:  | "
                 "дата матча:  | @1.93 [точный кэф 1.930] | Расчет для чата телега"],
            )

            duplicate = dict(post, key="saved-again", saved_message_ids=[29004])
            posts_path.write_text(json.dumps([post, duplicate]), encoding="utf-8")
            summary = rebuild_saved_posts.rebuild(posts_path, output, output, None, "@kefolog")
            self.assertEqual(summary["bet_records"], 1)
            self.assertEqual(export.read_bytes(), first_export)
            self.assertEqual(json.loads(output.read_bytes())["legs"], record["legs"])
            repeated_output = output.read_bytes()
            rebuild_saved_posts.rebuild(posts_path, output, output, None, "@kefolog")
            self.assertEqual(output.read_bytes(), repeated_output)
            self.assertEqual(export.read_bytes(), first_export)

            post["text"] += "\nДата матча: 23.11"
            posts_path.write_text(json.dumps([post]), encoding="utf-8")
            rebuild_saved_posts.rebuild(posts_path, output, None, None, "@kefolog")
            self.assertEqual(json.loads(output.read_bytes())["legs"][0]["event_date"], "23.11")
            self.assertIn("дата матча: 23.11 | @1.93 [точный кэф 1.930]", export.read_text(encoding="utf-8"))

    def test_decimal_market_lines_and_prices_are_not_match_dates(self):
        extract = rebuild_saved_posts._extract_explicit_match_date
        for line in (
            "ТБ 2.5", "Ф1(-2.5)", "Фора 1 (+2.05)", "Кф: 2.05", "Коэффициент 2.05 18:00",
            "@ 2.05", "2.05", "⚽️ 0.5 флэта. 1.05",
        ):
            with self.subTest(line=line):
                self.assertIsNone(extract([line], []))
                self.assertIsNone(extract([], [{"text": line}]))

    def test_explicit_match_dates_in_text_and_ocr(self):
        extract = rebuild_saved_posts._extract_explicit_match_date
        cases = {
            "Матч состоится 2.5\nТБ 2.5": "02.05",
            "Дата публикации: 22.11.2026 | Дата матча: 23.11": "23.11",
            "Дата матча:\n23/11/2026\nФ2 (-1.5)": "23.11.2026",
            "Альфа — Бета | 23.11, 18:00": "23.11",
            "Матч 23 ноября 2026\nКэф 1.05": "23.11.2026",
            "Опубликовано 22.11.2026\nТБ 2.5": None,
            "22.11.2026 (дата публикации)\nТБ 2.5": None,
        }
        for body, expected in cases.items():
            with self.subTest(body=body):
                self.assertEqual(extract([body], []), expected)
                self.assertEqual(extract([], [{"text": body}]), expected)

    def test_collection_filters_saved_forwards_by_peer_id_without_resolving_channel(self):
        legacy_reviewer = legacy_module("legacy_reviewer")
        message = SimpleNamespace(
            id=19002,
            fwd_from=SimpleNamespace(
                from_id=types.PeerChannel(channel_id=2221674905),
                channel_post=1334,
                from_name=None,
                date=datetime(2026, 11, 21, tzinfo=timezone.utc),
            ),
            saved_peer_id=None,
            saved_from_peer=None,
            saved_from_msg_id=None,
            post_author=None,
            grouped_id=None,
            message="⚽️ 0.5 флэта. 2.29\n\n❌ -0.5 фл.",
            date=datetime(2026, 11, 21, tzinfo=timezone.utc),
            media=None,
        )

        class FakeClient:
            def __init__(self, *args, **kwargs):
                pass

            async def connect(self):
                return None

            async def is_user_authorized(self):
                return True

            async def iter_messages(self, peer, reverse=False):
                self.peer = peer
                self.reverse = reverse
                yield message

            async def disconnect(self):
                return None

        with TemporaryDirectory() as temporary:
            output = Path(temporary) / "review"
            env = {"TELEGRAM_API_ID": "12345", "TELEGRAM_API_HASH": "test"}
            with (
                mock.patch.dict(os.environ, env),
                mock.patch.object(
                    legacy_reviewer.Config,
                    "read",
                    return_value=SimpleNamespace(session=Path("unused-session")),
                ),
                mock.patch.object(legacy_reviewer, "TelegramClient", FakeClient),
                mock.patch.object(
                    legacy_reviewer,
                    "resolve_source",
                    side_effect=AssertionError("KFLG should not resolve the source channel"),
                ),
            ):
                records, _ = asyncio.run(
                    legacy_reviewer.collect(Path("unused-config.json"), output, "@kefolog")
                )

        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["source_message_id"], 1334)
        self.assertEqual(records[0]["source_username"], "kefolog")
        self.assertEqual(records[0]["source_name"], "KFLG | Кэфология")


if __name__ == "__main__":
    unittest.main()
