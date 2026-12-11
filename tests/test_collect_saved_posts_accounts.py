import asyncio
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from legacy_online_fixture import legacy_module

collector = legacy_module("batch")


class TwoAccountCollectionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config_dir = self.root / "mtproto"
        self.config_dir.mkdir()
        self.configs = {}
        for name in ("A1", "A2"):
            path = self.config_dir / f"{name}.json"
            path.write_text(json.dumps({"sources": ["@legacy"], "session": name}))
            self.configs[name] = path
            (self.config_dir / f"{name}.session").touch()
        self.output = self.root / "output"
        self.args = [
            "collector", "--a1-config", str(self.configs["A1"]),
            "--a2-config", str(self.configs["A2"]), "--output", str(self.output),
        ]
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.root)
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))

    def test_dry_run_resolves_external_configs_without_telegram_or_output(self):
        loaded = collector.read_accounts(self.configs)
        self.assertEqual([a["session_path"] for a in loaded],
                         [self.config_dir / "A1", self.config_dir / "A2"])
        with patch.object(sys, "argv", self.args + ["--dry-run"]), \
                patch.object(collector, "preflight") as preflight, \
                patch.object(collector.subprocess, "run") as run:
            self.assertEqual(collector.main(), 0)
        preflight.assert_not_called()
        run.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_rejects_missing_config_and_shared_session(self):
        with self.assertRaises(FileNotFoundError):
            collector.read_accounts({**self.configs, "A2": self.root / "absent.json"})
        with self.assertRaisesRegex(ValueError, "одну MTProto-сессию"):
            collector.read_accounts({"A1": self.configs["A1"], "A2": self.configs["A1"]})
        with patch.object(sys, "argv", ["collector"]), self.assertRaises(SystemExit):
            collector.main()

    def test_missing_session_stops_before_connecting(self):
        (self.config_dir / "A2.session").unlink()
        with patch.object(sys, "argv", self.args), \
                patch.object(collector, "preflight") as preflight, self.assertRaises(SystemExit):
            collector.main()
        preflight.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_existing_output_stops_before_preflight(self):
        self.output.mkdir()
        with patch.object(sys, "argv", self.args), \
                patch.object(collector, "preflight") as preflight, self.assertRaises(SystemExit):
            collector.main()
        preflight.assert_not_called()

    def test_child_receives_expected_ids_and_empty_results_are_valid(self):
        expected = [
            (account, name, peer) for account in collector.ACCOUNTS
            for name, peer in account["sources"]
        ]

        def child(cmd, *, check):
            account, name, peer = expected.pop(0)
            value = lambda flag: cmd[cmd.index(flag) + 1]
            self.assertEqual(value("--config"), str(self.configs[account["label"]]))
            self.assertEqual(value("--source"), name)
            self.assertEqual(value("--expected-account-id"), str(account["expected_user_id"]))
            self.assertEqual(value("--expected-peer-id"), str(peer))
            first = peer == account["sources"][0][1]
            self.assertEqual(cmd.count("--review-account-peer-id"),
                             len(account["sources"]) if first else 0)
            folder = Path(value("--output"))
            collector.atomic_json(folder / "saved_posts.json", [])
            if first:
                collector.atomic_json(folder / "review_required.json", [])
            return SimpleNamespace(returncode=0)

        with patch.object(sys, "argv", self.args), \
                patch.object(collector, "preflight", new_callable=AsyncMock), \
                patch.object(collector.subprocess, "run", side_effect=child):
            self.assertEqual(collector.main(), 0)
        self.assertEqual(expected, [])
        manifest = json.loads((self.output / "run_manifest.json").read_text())
        self.assertEqual(manifest["status"], "complete")
        self.assertEqual([len(a["sources"]) for a in manifest["accounts"]], [2, 8])
        self.assertTrue(all(s["post_count"] == 0 for a in manifest["accounts"] for s in a["sources"]))

    def test_child_failure_marks_manifest(self):
        with patch.object(sys, "argv", self.args), \
                patch.object(collector, "preflight", new_callable=AsyncMock), \
                patch.object(collector.subprocess, "run", return_value=SimpleNamespace(returncode=17)):
            self.assertEqual(collector.main(), 17)
        manifest = json.loads((self.output / "run_manifest.json").read_text())
        self.assertEqual(manifest["status"], "failed")
        self.assertEqual(manifest["current_source"]["peer_id"], collector.ACCOUNTS[0]["sources"][0][1])
        self.assertEqual(manifest["return_code"], 17)

    def test_missing_child_output_marks_manifest_failed(self):
        with patch.object(sys, "argv", self.args), \
                patch.object(collector, "preflight", new_callable=AsyncMock), \
                patch.object(collector.subprocess, "run", return_value=SimpleNamespace(returncode=0)), \
                self.assertRaises(SystemExit):
            collector.main()
        manifest = json.loads((self.output / "run_manifest.json").read_text())
        self.assertEqual(manifest["status"], "failed")

    def test_provenance_checks_all_ids_before_writing(self):
        path = self.root / "posts.json"
        account = collector.ACCOUNTS[0]
        _, peer = account["sources"][0]
        original = [{"source_peer_id": peer}, {"source_peer_id": peer - 1}]
        collector.atomic_json(path, original)
        with self.assertRaisesRegex(ValueError, "peer ID"):
            collector.add_provenance(path, account, "SV bet", peer)
        self.assertEqual(json.loads(path.read_text()), original)
        collector.atomic_json(path, original[:1])
        self.assertEqual(collector.add_provenance(path, account, "SV bet", peer), 1)
        self.assertEqual(json.loads(path.read_text())[0]["capture_source_peer_id"], peer)

    def test_preflight_accepts_stylized_title_for_expected_id(self):
        account = {
            "label": "A2", "expected_user_id": 42, "session_path": self.config_dir / "A2",
            "sources": (("10 STAVOK® | SPORT", -1003381227122),),
        }
        entity = SimpleNamespace(title="𝟏𝟎 𝐒𝐓𝐀𝐕𝐎𝐊® | 𝐒𝐏𝐎𝐑𝐓")

        async def dialogs():
            yield SimpleNamespace(entity=entity)

        client = SimpleNamespace(connect=AsyncMock(), disconnect=AsyncMock(),
                                 is_user_authorized=AsyncMock(return_value=True),
                                 get_me=AsyncMock(return_value=SimpleNamespace(id=42)),
                                 iter_dialogs=dialogs)
        with patch.dict(os.environ, TELEGRAM_API_ID="1", TELEGRAM_API_HASH="test"), \
                patch.object(collector, "TelegramClient", return_value=client), \
                patch.object(collector.utils, "get_peer_id", return_value=-1003381227122):
            asyncio.run(collector.preflight([account]))


if __name__ == "__main__":
    unittest.main()
