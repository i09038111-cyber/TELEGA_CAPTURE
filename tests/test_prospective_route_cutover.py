"""Exercise the actual guarded modules, not the historical fixture modules."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import Mock, patch
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from telega_capture import cli
from telega_capture.collector import Collector
import review_saved_posts_peerid as peerid
import review_saved_posts as legacy
import collect_saved_posts_accounts as batch

DENIAL = "CAPTURE_PROSPECTIVE_ROUTE_REQUIRED"


class DirectRouteTests(IsolatedAsyncioTestCase):
    async def test_reviewers_deny_before_config_or_media(self):
        for reviewer in (peerid, legacy):
            with self.subTest(reviewer=reviewer.__name__), TemporaryDirectory() as tmp:
                output = Path(tmp) / "not_created"
                with patch.object(reviewer.Config, "read", side_effect=AssertionError("config")) as read, \
                     patch.object(reviewer, "TelegramClient", side_effect=AssertionError("network")) as client:
                    with self.assertRaisesRegex(RuntimeError, DENIAL):
                        await reviewer.collect(Path(tmp) / "missing", output, "@solovyev_project")
                    read.assert_not_called()
                    client.assert_not_called()
                self.assertFalse(output.exists())

    async def test_effectful_collector_methods_deny_without_touching_dependencies(self):
        transport, store = Mock(), Mock()
        collector = Collector(transport, store, None)
        for method, args in (
            (collector.capture, (None, -1, None)),
            (collector.sync, (None, -1)),
            (collector.audit, (None, -1, 1, 2)),
        ):
            with self.subTest(method=method.__name__), self.assertRaisesRegex(RuntimeError, DENIAL):
                await method(*args)
        self.assertEqual(transport.mock_calls, [])
        self.assertEqual(store.mock_calls, [])

    async def test_cli_online_function_denies_direct_calls(self):
        with self.assertRaisesRegex(RuntimeError, DENIAL):
            await cli.online(None, None, None)


class CutoverDispatchTests(TestCase):
    def test_cli_login_sync_audit_denied_before_config_store_or_online(self):
        for args in (["login"], ["sync"], ["audit", "--source", "@test", "--start", "1", "--end", "2"]):
            with self.subTest(args=args), \
                 patch.object(cli.Config, "read", side_effect=AssertionError("config")) as read, \
                 patch.object(cli, "Store", side_effect=AssertionError("store")) as store, \
                 patch.object(cli, "online", side_effect=AssertionError("online")) as online:
                with self.assertRaisesRegex(RuntimeError, DENIAL):
                    cli.main(args)
                read.assert_not_called()
                store.assert_not_called()
                online.assert_not_called()

    def test_batch_is_closed_even_for_old_dry_run(self):
        for args in (["batch"], ["batch", "--dry-run"]):
            with self.subTest(args=args), patch.object(sys, "argv", args), \
                 patch.object(batch, "read_accounts", side_effect=AssertionError("config")) as accounts, \
                 patch.object(batch, "preflight", side_effect=AssertionError("network")) as preflight, \
                 patch.object(batch.subprocess, "run", side_effect=AssertionError("child")) as child:
                with self.assertRaisesRegex(RuntimeError, DENIAL):
                    batch.main()
                accounts.assert_not_called()
                preflight.assert_not_called()
                child.assert_not_called()

    def test_both_offline_review_modes_still_dispatch_rebuild_and_review(self):
        for reviewer in (peerid, legacy):
            with self.subTest(reviewer=reviewer.__name__), TemporaryDirectory() as tmp:
                output = Path(tmp) / "existing"
                output.mkdir()
                original = output / "saved_posts.json"
                original.write_text("[]", encoding="utf-8")
                summary = {"bet_records": 0, "records_needing_review": 0, "unmatched_outcome_updates": 0}
                with patch.object(sys, "argv", ["review", "--serve-only", "--output", str(output)]), \
                     patch.object(reviewer, "collect", side_effect=AssertionError("online")) as collect, \
                     patch.object(reviewer, "refresh_profile_image_odds", return_value=0) as refresh, \
                     patch.object(reviewer, "learned_corrections_path", return_value=Path(tmp) / "learned.jsonl"), \
                     patch.object(reviewer, "rebuild_saved_posts", return_value=summary) as rebuild, \
                     patch.object(reviewer, "backfill_verified_reviews", return_value=(0, 0)), \
                     patch.object(reviewer, "serve") as serve, redirect_stdout(StringIO()):
                    self.assertEqual(reviewer.main(), 0)
                    collect.assert_not_called()
                    refresh.assert_called_once()
                    rebuild.assert_called_once()
                    self.assertEqual(rebuild.call_args.args[0], original)
                    serve.assert_called_once()
                self.assertEqual(original.read_text(encoding="utf-8"), "[]")
