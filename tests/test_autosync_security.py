import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "telega_autosync.sh"
SECURITY_SH = ROOT / "scripts" / "telega_sync_security.sh"
IGNORE = ROOT / ".gitignore"
WORKFLOW = ROOT / ".github" / "workflows" / "tests.yml"
GITHUB_HELPER = ROOT / "scripts" / "telega_autosync_github.py"
REPO_ID = "1yCeRR_FBtFdqo93nea79laCavm5cUq4e"
TRAINING_ID = "1H_kujUq-0UsPP6egzwgmLZgjlv4o4oY-"
PRIVATE_SVBET_TRAINING = "sv_bet_esports_2026-12-02.jsonl"
PUBLIC_SVBET_TRAINING = "sv_bet_esports_2026-11-06.jsonl"
MERGE_SHA = "a" * 40

spec = importlib.util.spec_from_file_location("telega_autosync_github", GITHUB_HELPER)
github_verifier = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(github_verifier)


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return json.dumps(self.payload).encode()


class AutosyncFunctionalTests(unittest.TestCase):
    def test_secret_path_globs_match_every_component_and_keep_normal_files(self):
        secret_paths = (
            "config.json",
            "nested/config_private.json",
            ".env",
            "nested/.env.production",
            "tls/client.key",
            "tls/client.pem",
            "nested/session.token",
            "nested/rclone.conf",
            "nested/client_secret_backup.json",
            ".git/config",
            "nested/.trashed-12345/data.json",
            "data/telegram.session",
            "nested/capture.lock",
            f"training-examples/{PRIVATE_SVBET_TRAINING}",
        )
        safe_paths = (
            "README.md",
            "tests/test_capture.py",
            "config.example.json",
            "scripts/telega_autosync.sh",
            "docs/security.md",
            f"training-examples/{PUBLIC_SVBET_TRAINING}",
        )
        for path in secret_paths:
            with self.subTest(path=path):
                result = subprocess.run(["bash", str(SECURITY_SH), "match", path])
                self.assertEqual(result.returncode, 0)
        for path in safe_paths:
            with self.subTest(path=path):
                result = subprocess.run(["bash", str(SECURITY_SH), "match", path])
                self.assertEqual(result.returncode, 1)

    def test_all_secret_patterns_are_gitignored(self):
        secret_paths = (
            "config_closed_example.json",
            "telega_favorites_login_tmp.py",
            "example.session",
            ".env.local",
            "nested/client.key",
            "nested/client.pem",
            "nested/access.token",
            "nested/rclone.conf",
            "nested/app_secret.json",
            "nested/.trashed-42/file.bin",
            f"training-examples/{PRIVATE_SVBET_TRAINING}",
            ".git/config",
        )
        for path in secret_paths:
            with self.subTest(path=path):
                result = subprocess.run(
                    ["git", "check-ignore", "--no-index", "-q", "--", path],
                    cwd=ROOT,
                )
                self.assertEqual(result.returncode, 0)

    def test_rclone_filter_arguments_cover_files_directories_and_nested_paths(self):
        result = subprocess.run(
            ["bash", str(SECURITY_SH), "filters"],
            check=True,
            stdout=subprocess.PIPE,
        )
        args = result.stdout.decode().split("\0")
        self.assertEqual(args[-1], "")
        args = args[:-1]
        self.assertEqual(args.count("--exclude"), len(args) // 2)
        patterns = set(args[1::2])
        for pattern in (".env*", "*.key", "*.pem", "*.token", "rclone.conf", "*secret*", ".git", ".trashed-*", PRIVATE_SVBET_TRAINING):
            self.assertIn(pattern, patterns)
            self.assertIn(f"**/{pattern}", patterns)
            self.assertIn(f"{pattern}/**", patterns)
            self.assertIn(f"**/{pattern}/**", patterns)

    def test_gitleaks_allowlist_is_only_exact_fingerprints(self):
        allowlist = (ROOT / ".gitleaksignore").read_text(encoding="utf-8")
        entries = [line for line in allowlist.splitlines() if line and not line.startswith("#")]
        self.assertEqual(len(entries), 6)
        self.assertTrue(all("tests/fixtures/kflg_saved_posts_2026-11-21.json:generic-api-key:" in x for x in entries))
        self.assertEqual({x.rsplit(":", 1)[1] for x in entries}, {"135", "201"})
        self.assertNotIn("tests/fixtures/kflg_saved_posts_2026-11-21.json\n", allowlist)

    def test_session_permissions_are_hardened_without_moving_existing_paths(self):
        import sys

        sys.path.insert(0, str(ROOT / "src"))
        from telega_capture.config import Config, secure_local_auth_paths

        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            config = base / "config.json"
            config.write_text(json.dumps({"sources": ["@example"], "session": "private/account"}), encoding="utf-8")
            session_file = base / "private" / "account.session"
            session_file.parent.mkdir()
            session_file.write_bytes(b"test-session-placeholder")
            session_file.parent.chmod(0o755)
            config.chmod(0o644)
            session_file.chmod(0o644)
            configured = Config.read(config)
            expected = base / "private" / "account"

            secure_local_auth_paths(config, session_file)

            self.assertEqual(configured.session, expected)
            self.assertTrue(session_file.exists())
            self.assertEqual(config.stat().st_mode & 0o777, 0o600)
            self.assertEqual(session_file.stat().st_mode & 0o777, 0o600)
            self.assertEqual(session_file.parent.stat().st_mode & 0o777, 0o700)

    def test_github_verifier_requires_merged_pr_and_all_required_checks(self):
        head = "b" * 40
        pull = [{
            "head": {"ref": "autosync/test", "sha": head},
            "base": {"ref": "main"},
            "state": "closed",
            "merged_at": "2026-11-28T12:00:00Z",
            "merge_commit_sha": MERGE_SHA,
        }]
        checks = {"check_runs": [
            {"name": name, "head_sha": head, "status": "completed", "conclusion": "success",
             "created_at": "2026-11-28T11:00:00Z", "completed_at": "2026-11-28T11:30:00Z"}
            for name in sorted(github_verifier.REQUIRED_CHECKS)
        ]}
        with patch.object(github_verifier, "get_json", side_effect=[pull, checks]):
            self.assertEqual(
                github_verifier.verified_merge("i09038111-cyber/TELEGA_CAPTURE", "autosync/test", head),
                MERGE_SHA,
            )

        failed = json.loads(json.dumps(checks))
        failed["check_runs"][0]["conclusion"] = "failure"
        with patch.object(github_verifier, "get_json", side_effect=[pull, failed]):
            with self.assertRaisesRegex(RuntimeError, "did not succeed"):
                github_verifier.verified_merge("i09038111-cyber/TELEGA_CAPTURE", "autosync/test", head)

        incomplete = {"check_runs": checks["check_runs"][:-1]}
        with patch.object(github_verifier, "get_json", side_effect=[pull, incomplete]):
            with self.assertRaisesRegex(RuntimeError, "missing or incomplete"):
                github_verifier.verified_merge("i09038111-cyber/TELEGA_CAPTURE", "autosync/test", head)

    def _git(self, cwd, *args):
        return subprocess.run(["git", *args], cwd=cwd, check=True, stdout=subprocess.PIPE, text=True).stdout.strip()

    def _make_fixture(self, temp, fail_checks=False):
        base = Path(temp)
        home = base / "home"
        root = home / "TELEGA_CAPTURE" / "TELEGA_CAPTURE_GIT"
        root.mkdir(parents=True)
        (root / "scripts").mkdir()
        (root / "src" / "telega_capture").mkdir(parents=True)
        (root / "channel_rules.json").write_text("{}\n", encoding="utf-8")
        (root / "PARSER_SPEC.md").write_text("base\n", encoding="utf-8")
        (root / "source_categories.json").write_text("{}\n", encoding="utf-8")
        (root / "scripts" / "stub.py").write_text("# fixture\n", encoding="utf-8")
        (root / "src" / "telega_capture" / "stub.py").write_text("# fixture\n", encoding="utf-8")
        self._git(root, "init", "--initial-branch=main")
        self._git(root, "config", "user.name", "Autosync Test")
        self._git(root, "config", "user.email", "autosync-test@example.invalid")
        self._git(root, "add", ".")
        self._git(root, "commit", "-m", "base")
        bare = base / "origin.git"
        subprocess.run(["git", "init", "--bare", "--initial-branch=main", str(bare)], check=True, stdout=subprocess.PIPE)
        self._git(root, "remote", "add", "origin", str(bare))
        self._git(root, "push", "-u", "origin", "main")

        phone = home / "storage" / "shared" / "Download" / "TELEGA_CAPTURE_MTPROTO"
        (phone / "channel").mkdir(parents=True)
        (phone / "channel" / "preserve.txt").write_text("local archive\n", encoding="utf-8")
        cache = home / ".cache" / "telega-capture"
        cache.mkdir(parents=True)
        (cache / "active-channel").write_text("channel\n", encoding="utf-8")

        bin_dir = base / "bin"
        bin_dir.mkdir()
        rclone_log = base / "rclone.log"
        verified_flag = base / "github-verified"
        rclone = bin_dir / "rclone"
        rclone.write_text(
            "#!/bin/sh\n"
            "printf '%s\\n' \"$*\" >>\"$RCLONE_LOG\"\n"
            f"case \"$*\" in *{TRAINING_ID}*)\n"
            "  if [ \"$1\" = copy ] && [ -n \"${FAKE_DRIVE_TRAINING_DIR:-}\" ]; then\n"
            "    dst=; for arg do dst=$arg; done; mkdir -p \"$dst\"\n"
            "    for file in \"$FAKE_DRIVE_TRAINING_DIR\"/*.jsonl; do\n"
            "      [ -f \"$file\" ] || continue; name=${file##*/}\n"
            "      case \" $* \" in *\"--exclude $name \"*) continue;; esac\n"
            "      cp -- \"$file\" \"$dst/$name\"\n"
            "    done\n"
            "  fi\n"
            "  ;; esac\n"
            f"case \"$*\" in *{REPO_ID}*) test -f \"$VERIFY_FLAG\" || exit 81;; esac\n"
            "if [ \"$1\" = check ] && [ \"${RCLONE_FAIL_CHECKS:-0}\" = 1 ]; then exit 2; fi\n"
            "exit 0\n",
            encoding="utf-8",
        )
        rclone.chmod(0o755)
        python_stub = bin_dir / "python3"
        python_stub.write_text(
            "#!/bin/sh\n"
            "case \"$1\" in\n"
            "  *telega_autosync_github.py)\n"
            "    if [ \"${MOCK_GITHUB_SUCCESS:-0}\" = 1 ]; then\n"
            "      : >\"$VERIFY_FLAG\"; printf '%s\\n' \"$MOCK_MERGE_SHA\"; exit 0\n"
            "    fi\n"
            "    echo 'verification pending' >&2; exit 1\n"
            "    ;;\n"
            "  *) exec /usr/bin/python3 \"$@\" ;;\n"
            "esac\n",
            encoding="utf-8",
        )
        python_stub.chmod(0o755)
        env = os.environ.copy()
        env.update({
            "HOME": str(home),
            "PATH": f"{bin_dir}:{env['PATH']}",
            "RCLONE_LOG": str(rclone_log),
            "VERIFY_FLAG": str(verified_flag),
            "MOCK_MERGE_SHA": "",
            "FAKE_DRIVE_TRAINING_DIR": str(base / "drive-training"),
        })
        if fail_checks:
            env["RCLONE_FAIL_CHECKS"] = "1"
        return {"base": base, "home": home, "root": root, "bare": bare, "phone": phone,
                "cache": cache, "log": rclone_log, "verified": verified_flag, "env": env}

    def test_auto_pushes_topic_branch_and_never_mirrors_pending_changes_to_drive(self):
        with tempfile.TemporaryDirectory() as temp:
            f = self._make_fixture(temp)
            root = f["root"]
            (root / "channel_rules.json").write_text('{"updated": true}\n', encoding="utf-8")
            result = subprocess.run(["bash", str(SCRIPT), "auto"], cwd=ROOT, env=f["env"],
                                    text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            self.assertEqual(result.returncode, 3, result.stdout)
            self.assertIn("INCOMPLETE:", result.stdout)
            self.assertNotIn("COMPLETE auto", result.stdout)
            branch = self._git(root, "branch", "--show-current")
            self.assertTrue(branch.startswith("autosync/"))
            self.assertTrue((f["cache"] / "pending-sync").is_file())
            log = f["log"].read_text(encoding="utf-8")
            self.assertNotIn(REPO_ID, log)
            self.assertEqual(self._git(f["bare"], "rev-parse", "refs/heads/main"),
                             self._git(root, "rev-parse", "origin/main"))

    def test_private_svbet_training_is_excluded_from_download_staging_commit_and_push(self):
        with tempfile.TemporaryDirectory() as temp:
            f = self._make_fixture(temp)
            root = f["root"]
            drive_training = Path(f["env"]["FAKE_DRIVE_TRAINING_DIR"])
            drive_training.mkdir()
            private_source = drive_training / PRIVATE_SVBET_TRAINING
            private_source.write_text('{"fixture":"private"}\n', encoding="utf-8")
            (drive_training / PUBLIC_SVBET_TRAINING).write_text('{"fixture":"public"}\n', encoding="utf-8")
            (root / "channel_rules.json").write_text('{"updated": true}\n', encoding="utf-8")

            result = subprocess.run(["bash", str(SCRIPT), "auto"], cwd=ROOT, env=f["env"],
                                    text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            self.assertEqual(result.returncode, 3, result.stdout)
            local_training = root / "training-examples"
            self.assertFalse((local_training / PRIVATE_SVBET_TRAINING).exists())
            self.assertTrue((local_training / PUBLIC_SVBET_TRAINING).is_file())
            self.assertTrue(private_source.is_file(), "Drive source must remain unchanged")

            commands = f["log"].read_text(encoding="utf-8").splitlines()
            training_ops = [line for line in commands if TRAINING_ID in line]
            self.assertEqual(len(training_ops), 2, commands)
            self.assertTrue(all(f"--exclude {PRIVATE_SVBET_TRAINING}" in line for line in training_ops))

            branch = self._git(root, "branch", "--show-current")
            committed_paths = self._git(root, "ls-tree", "-r", "--name-only", "HEAD").splitlines()
            pushed_paths = self._git(f["bare"], "ls-tree", "-r", "--name-only", f"refs/heads/{branch}").splitlines()
            private_repo_path = f"training-examples/{PRIVATE_SVBET_TRAINING}"
            public_repo_path = f"training-examples/{PUBLIC_SVBET_TRAINING}"
            self.assertNotIn(private_repo_path, committed_paths)
            self.assertNotIn(private_repo_path, pushed_paths)
            self.assertIn(public_repo_path, committed_paths)
            self.assertIn(public_repo_path, pushed_paths)

    def test_force_staged_private_training_stops_before_download_commit_or_push(self):
        with tempfile.TemporaryDirectory() as temp:
            f = self._make_fixture(temp)
            root = f["root"]
            private_path = root / "training-examples" / PRIVATE_SVBET_TRAINING
            private_path.parent.mkdir()
            private_path.write_text('{"fixture":"private"}\n', encoding="utf-8")
            subprocess.run(["git", "add", "-f", str(private_path)], cwd=root, check=True)

            result = subprocess.run(["bash", str(SCRIPT), "auto"], cwd=ROOT, env=f["env"],
                                    text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Staged edits exist; refusing to create topic branch", result.stdout)
            self.assertNotIn("COMPLETE auto", result.stdout)
            self.assertFalse((f["cache"] / "pending-sync").exists())
            self.assertEqual(self._git(root, "branch", "--show-current"), "main")
            self.assertEqual(self._git(f["bare"], "rev-parse", "refs/heads/main"),
                             self._git(root, "rev-parse", "origin/main"))
            self.assertFalse(f["log"].exists(), "rclone must not run after private data was staged")

    def test_finish_channel_waits_for_verified_pr_and_ci_without_false_complete(self):
        with tempfile.TemporaryDirectory() as temp:
            f = self._make_fixture(temp)
            root = f["root"]
            (root / "channel_rules.json").write_text('{"updated": true}\n', encoding="utf-8")
            first = subprocess.run(["bash", str(SCRIPT), "auto"], cwd=ROOT, env=f["env"],
                                   text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            self.assertEqual(first.returncode, 3, first.stdout)
            pending_branch = self._git(root, "branch", "--show-current")
            pending_sha = self._git(root, "rev-parse", "HEAD")
            pending_base = self._git(root, "rev-parse", "origin/main")

            before = subprocess.run(["bash", str(SCRIPT), "finish-channel"], cwd=ROOT, env=f["env"],
                                    text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            self.assertNotEqual(before.returncode, 0)
            self.assertNotIn("COMPLETE finish-channel", before.stdout)
            self.assertTrue((f["cache"] / "pending-sync").is_file())
            self.assertNotIn(REPO_ID, f["log"].read_text(encoding="utf-8"))

            peer = f["base"] / "merge-peer"
            subprocess.run(["git", "clone", "-q", str(f["bare"]), str(peer)], check=True)
            self._git(peer, "config", "user.name", "Autosync Test")
            self._git(peer, "config", "user.email", "autosync-test@example.invalid")
            shutil.copy2(root / "channel_rules.json", peer / "channel_rules.json")
            self._git(peer, "add", "channel_rules.json")
            self._git(peer, "commit", "-m", "simulated squash merge")
            self._git(peer, "push", "origin", "main")
            merge_sha = self._git(peer, "rev-parse", "HEAD")
            f["env"].update({"MOCK_GITHUB_SUCCESS": "1", "MOCK_MERGE_SHA": merge_sha})

            result = subprocess.run(["bash", str(SCRIPT), "finish-channel"], cwd=ROOT, env=f["env"],
                                    text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            self.assertEqual(result.returncode, 0, result.stdout)
            self.assertIn("PR_CI_VERIFIED:", result.stdout)
            self.assertIn("COMPLETE finish-channel", result.stdout)
            self.assertEqual(self._git(root, "branch", "--show-current"), "main")
            self.assertEqual(self._git(root, "rev-parse", "HEAD"), merge_sha)
            self.assertFalse((f["cache"] / "pending-sync").exists())
            self.assertFalse((f["cache"] / "active-channel").exists())
            self.assertTrue((f["phone"] / "channel" / "preserve.txt").is_file())
            self.assertTrue((f["verified"]).is_file())
            self.assertNotEqual(pending_sha, pending_base)
            self.assertEqual(self._git(f["bare"], "rev-parse", f"refs/heads/{pending_branch}"), pending_sha)
            self.assertIn(REPO_ID, f["log"].read_text(encoding="utf-8"))

    def test_integrity_failure_is_nonzero_and_does_not_report_complete(self):
        with tempfile.TemporaryDirectory() as temp:
            f = self._make_fixture(temp)
            (f["env"]["HOME"] and f["phone"] / "channel").mkdir(exist_ok=True)
            result = subprocess.run(["bash", str(SCRIPT), "fetch", "channel"], cwd=ROOT,
                                    env={**f["env"], "RCLONE_FAIL_CHECKS": "1"},
                                    text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("COMPLETE fetch", result.stdout)
            self.assertEqual((f["cache"] / "active-channel").read_text(encoding="utf-8"), "channel\n")

    def test_stale_lock_fails_closed_before_any_rclone_or_completion(self):
        with tempfile.TemporaryDirectory() as temp:
            f = self._make_fixture(temp)
            lock = f["cache"] / "autosync.lock"
            lock.mkdir()
            (lock / "pid").write_text("999999\n", encoding="utf-8")
            result = subprocess.run(["bash", str(SCRIPT), "fetch", "channel"], cwd=ROOT,
                                    env=f["env"], text=True,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("lock exists", result.stdout)
            self.assertNotIn("COMPLETE fetch", result.stdout)
            self.assertFalse(f["log"].exists())
            self.assertTrue(lock.is_dir())

    def test_drive_conflict_preserves_pending_state_and_does_not_overwrite(self):
        with tempfile.TemporaryDirectory() as temp:
            f = self._make_fixture(temp)
            root = f["root"]
            (root / "channel_rules.json").write_text('{"updated": true}\n', encoding="utf-8")
            first = subprocess.run(["bash", str(SCRIPT), "auto"], cwd=ROOT, env=f["env"],
                                   text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            self.assertEqual(first.returncode, 3, first.stdout)
            peer = f["base"] / "merge-peer"
            subprocess.run(["git", "clone", "-q", str(f["bare"]), str(peer)], check=True)
            self._git(peer, "config", "user.name", "Autosync Test")
            self._git(peer, "config", "user.email", "autosync-test@example.invalid")
            shutil.copy2(root / "channel_rules.json", peer / "channel_rules.json")
            self._git(peer, "add", "channel_rules.json")
            self._git(peer, "commit", "-m", "simulated squash merge")
            self._git(peer, "push", "origin", "main")
            merge_sha = self._git(peer, "rev-parse", "HEAD")
            f["env"].update({"MOCK_GITHUB_SUCCESS": "1", "MOCK_MERGE_SHA": merge_sha,
                             "RCLONE_FAIL_CHECKS": "1"})

            result = subprocess.run(["bash", str(SCRIPT), "finish-channel"], cwd=ROOT, env=f["env"],
                                    text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("COMPLETE finish-channel", result.stdout)
            self.assertIn("Drive conflict", result.stdout)
            self.assertTrue((f["cache"] / "pending-sync").is_file())
            self.assertTrue((f["cache"] / "active-channel").is_file())
            canonical_copies = [line for line in f["log"].read_text(encoding="utf-8").splitlines()
                                if line.startswith("copy ") and REPO_ID in line]
            self.assertEqual(canonical_copies, [])
