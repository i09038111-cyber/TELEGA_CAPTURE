from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import json


def secure_local_auth_paths(config_path: Path | None, session_file: Path) -> None:
    """Restrict local config/session permissions without relocating either path."""
    session_file = session_file.expanduser().resolve()
    if config_path is not None:
        config_path = config_path.expanduser().resolve()
        if config_path.is_file():
            config_path.chmod(0o600)
    session_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    session_file.parent.chmod(0o700)
    if session_file.exists():
        session_file.chmod(0o600)


@dataclass(frozen=True)
class Config:
    sources: tuple[str | int, ...]
    since: datetime
    data_dir: Path
    session: Path
    overlap_ids: int = 200

    @classmethod
    def read(cls, path: Path):
        data = json.loads(path.read_text(encoding="utf-8"))
        sources = data["sources"]
        if not isinstance(sources, list) or not sources or not all(
            (isinstance(x, str) and bool(x.strip())) or (type(x) is int)
            for x in sources
        ):
            raise ValueError("sources must contain channel usernames or numeric peer IDs")
        start = datetime.fromisoformat(data.get("since", "2026-10-19"))
        if start.tzinfo is None:
            start = start.replace(tzinfo=ZoneInfo(data.get("timezone", "Asia/Yekaterinburg")))
        overlap = data.get("overlap_ids", 200)
        if type(overlap) is not int or not 0 <= overlap <= 100000:
            raise ValueError("overlap_ids must be between 0 and 100000")
        base = path.resolve().parent
        return cls(tuple(sources), start.astimezone(timezone.utc),
                   (base / data.get("data_dir", "data")).resolve(),
                   (base / data.get("session", "data/telegram")).resolve(), overlap)
