#!/usr/bin/env python3
"""Read-only verification that an autosync topic PR merged with required CI."""
from __future__ import annotations

import json
import re
import sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

API = "https://api.github.com"
REQUIRED_CHECKS = {
    f"Python {version} / offline tests" for version in ("3.11", "3.12", "3.13", "3.14")
}


def get_json(url: str):
    request = Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "TELEGA-autosync-readonly-verifier",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    with urlopen(request, timeout=20) as response:
        return json.load(response)


def verified_merge(repo: str, branch: str, head_sha: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        raise ValueError("invalid repository name")
    if not re.fullmatch(r"[A-Za-z0-9._/-]+", branch) or branch in {"main", ""}:
        raise ValueError("invalid topic branch")
    if not re.fullmatch(r"[0-9a-f]{40}", head_sha):
        raise ValueError("invalid topic commit")

    pulls = get_json(f"{API}/repos/{repo}/commits/{head_sha}/pulls")
    matched = [
        item for item in pulls
        if item.get("head", {}).get("ref") == branch
        and item.get("head", {}).get("sha") == head_sha
        and item.get("base", {}).get("ref") == "main"
        and item.get("state") == "closed"
        and item.get("merged_at")
        and item.get("merge_commit_sha")
    ]
    if len(matched) != 1:
        raise RuntimeError("no unique merged PR for the pending branch commit")

    runs_payload = get_json(
        f"{API}/repos/{repo}/commits/{head_sha}/check-runs?per_page=100"
    )
    runs = [
        run for run in runs_payload.get("check_runs", [])
        if run.get("head_sha") == head_sha and run.get("name") in REQUIRED_CHECKS
    ]
    latest = {}
    for run in runs:
        name = run["name"]
        stamp = run.get("completed_at") or run.get("started_at") or run.get("created_at") or ""
        if name not in latest or stamp > latest[name][0]:
            latest[name] = (stamp, run)
    if set(latest) != REQUIRED_CHECKS:
        raise RuntimeError("required CI checks are missing or incomplete")
    if any(run.get("status") != "completed" or run.get("conclusion") != "success"
           for _, run in latest.values()):
        raise RuntimeError("one or more required CI checks did not succeed")
    return matched[0]["merge_commit_sha"]


def main() -> int:
    if len(sys.argv) != 4:
        print("Usage: telega_autosync_github.py REPOSITORY BRANCH HEAD_SHA", file=sys.stderr)
        return 2
    try:
        print(verified_merge(*sys.argv[1:]))
        return 0
    except (HTTPError, URLError, TimeoutError, ValueError, RuntimeError, KeyError, json.JSONDecodeError):
        # Do not relay API bodies or match data to the terminal/log.
        print("GitHub PR/CI verification failed; synchronization remains pending", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
