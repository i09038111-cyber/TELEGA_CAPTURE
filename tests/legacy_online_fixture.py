"""Pinned legacy component fixtures; never a supported acquisition route.

The current production modules stay guarded. Earlier fake-transport regression
cases exercise the historical component bodies, from local Git objects only.
Only the socket-blocked test runner may load these modules. No production
flag, guard override, network fetch, session, or installed runtime is used.
"""
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
import os
import socket
import subprocess
import sys
import types

ROOT = Path(__file__).resolve().parents[1]
BASE = "c86e1e1daeeaa5e3f745056221245e5637761e1d"
PINS = {
    "collector": ("src/telega_capture/collector.py", "4314608593f7f8672bdc5aaa6a837e0fefdc0c39ac60407b875cda01e8082768", "telega_capture"),
    "cli": ("src/telega_capture/cli.py", "0bf7502dcff028380ec43c305634988b9fe92af2f492d31d96eee457df0ebcaa", "telega_capture"),
    "reviewer": ("scripts/review_saved_posts_peerid.py", "deb55c6089145b4bddcad43cae4372071bfdfe621e0bd9fcae792fbad62fa655", ""),
    "legacy_reviewer": ("scripts/review_saved_posts.py", "4de011156dad81159053b1b038e929ee312df0cc196d11976be4924ca2f05814", ""),
    "batch": ("scripts/collect_saved_posts_accounts.py", "4f60a2069783c0783ce7c9aa5a82f6b3d2441b65e4e93f43bc7373e853ec449a", ""),
}


def legacy_module(kind):
    blocked = socket.create_connection
    if not (socket.socket.connect is blocked and socket.socket.connect_ex is blocked
            and socket.getaddrinfo is blocked and getattr(blocked, "__name__", "") == "blocked"):
        raise RuntimeError("LEGACY_FIXTURE_REQUIRES_OFFLINE_TEST_RUNNER")
    return _load(kind)


@lru_cache(maxsize=5)
def _load(kind):
    path, digest, package = PINS[kind]
    env = dict(os.environ, GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0")
    raw = subprocess.run(
        ["git", "-C", str(ROOT), "show", f"{BASE}:{path}"],
        check=True, capture_output=True, timeout=15, env=env,
    ).stdout
    if sha256(raw).hexdigest() != digest:
        raise RuntimeError("LEGACY_FIXTURE_PIN_MISMATCH")
    name = "_telega_test_legacy_" + kind
    module = types.ModuleType(name)
    module.__file__ = str(ROOT / path)
    module.__package__ = package
    sys.modules[name] = module
    try:
        exec(compile(raw, str(ROOT / path), "exec"), module.__dict__)
    finally:
        sys.modules.pop(name, None)
    return module
