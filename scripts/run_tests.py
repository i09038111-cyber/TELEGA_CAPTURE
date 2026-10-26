"""Run the complete suite with network access blocked and no skipped tests."""
from pathlib import Path
import socket
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def blocked(*args, **kwargs):
    raise AssertionError("Network access is forbidden in TELEGA_CAPTURE tests")


def main():
    with patch.object(socket.socket, "connect", blocked), \
         patch.object(socket.socket, "connect_ex", blocked), \
         patch.object(socket, "create_connection", blocked), \
         patch.object(socket, "getaddrinfo", blocked):
        import telethon  # Required here: optional integration tests must actually run.
        print(f"Python {sys.version.split()[0]}; Telethon {telethon.__version__}; network blocked", flush=True)
        suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"))
        result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() and not result.skipped and result.testsRun >= 18 else 1


if __name__ == "__main__":
    raise SystemExit(main())
