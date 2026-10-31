from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import json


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
