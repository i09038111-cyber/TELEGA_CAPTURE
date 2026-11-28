import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "telega_autosync.sh"
IGNORE = ROOT / ".gitignore"
WORKFLOW = ROOT / ".github" / "workflows" / "tests.yml"


class AutosyncSecurityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.script = SCRIPT.read_text(encoding="utf-8")
        cls.ignore = IGNORE.read_text(encoding="utf-8")
        cls.workflow = WORKFLOW.read_text(encoding="utf-8")

    def test_sensitive_configs_and_login_helper_are_gitignored(self):
        for name in (
            "config_closed_parovoz_podzemskiy_2026-11-01.json",
            "config_favorites_account2.json",
            "telega_favorites_login_tmp.py",
            "example.session",
        ):
            with self.subTest(name=name):
                result = subprocess.run(
                    ["git", "check-ignore", "--no-index", "-q", "--", name],
                    cwd=ROOT,
                )
                self.assertEqual(result.returncode, 0, name)

    def test_secret_filter_is_shared_by_all_rclone_operations(self):
        self.assertIn("SECRET_EXCLUDES=(", self.script)
        self.assertEqual(self.script.count("rclone copy "), 1)
        self.assertEqual(self.script.count("rclone check "), 1)
        self.assertIn("RCLONE_FILTER_ARGS", self.script)
        self.assertIn("is_secret_path", self.script)
        for path in ("config.json", "config_*.json", "*.session*", "telega_favorites_login_tmp.py"):
            self.assertIn(path, self.script)

    def test_autosync_refuses_main_and_pushes_only_topic_ref(self):
        self.assertIn('"$branch" != main', self.script)
        self.assertIn('"HEAD:refs/heads/$branch"', self.script)
        self.assertNotRegex(self.script, r"git\s+-C\s+[^\n]*\s+push[^\n]*\s+main(?:\s|$)")

    def test_conflicting_drive_files_are_not_overwritten(self):
        self.assertIn("--ignore-existing", self.script)
        self.assertNotIn("--update", self.script)
        self.assertIn("both copies preserved", self.script)

    def test_pending_pr_never_reports_complete(self):
        self.assertIn("SYNC_STATUS: AWAITING_PULL_REQUEST_AND_CI", self.script)
        self.assertIn("INCOMPLETE: Pull request and CI", self.script)
        self.assertIn('if [[ "$SYNC_PENDING_PR" -eq 1 ]]; then', self.script)

    def test_ci_runs_for_pull_requests_and_pushes_to_main(self):
        self.assertRegex(self.workflow, r"(?ms)^on:\s*\n\s+push:\s*\n\s+branches:\s*\[main\]")
        self.assertRegex(self.workflow, r"(?ms)^on:\s*\n.*?pull_request:\s*\n\s+branches:\s*\[main\]")
        self.assertIn("bash -n scripts/telega_autosync.sh", self.workflow)

    def test_stale_lock_fails_closed_without_complete(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            checkout = home / "TELEGA_CAPTURE" / "TELEGA_CAPTURE_GIT"
            (checkout / ".git").mkdir(parents=True)
            lock = home / ".cache" / "telega-capture" / "autosync.lock"
            lock.mkdir(parents=True)
            (lock / "pid").write_text("999999", encoding="utf-8")
            bin_dir = home / "bin"
            bin_dir.mkdir()
            stub = bin_dir / "rclone"
            stub.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            stub.chmod(0o755)
            env = os.environ.copy()
            env["HOME"] = str(home)
            env["PATH"] = f"{bin_dir}:{env['PATH']}"
            result = subprocess.run(
                ["bash", str(SCRIPT), "fetch", "channel"],
                cwd=ROOT,
                env=env,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("lock exists", result.stdout)
            self.assertNotIn("COMPLETE", result.stdout)
            self.assertTrue(lock.exists())
            self.assertFalse((home / "storage").exists())


if __name__ == "__main__":
    unittest.main()
