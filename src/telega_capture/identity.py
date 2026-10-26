"""Versioned content identity; retain full TL JSON separately, never normalize it in place."""
from hashlib import sha256
import json


IDENTITY_VERSION = "telegram-content-v2"
MESSAGE_METRICS = frozenset({"views", "forwards", "reactions"})
FILE_TYPES = frozenset({"Photo", "Document", "InputPhoto", "InputDocument"})
REPLY_METRICS = frozenset({"replies", "replies_pts", "recent_repliers", "max_id", "read_max_id"})


def canonical(raw):
    return json.dumps(raw, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def content(raw):
    """Exclude only known telemetry/transport fields; unknown fields remain significant."""
    def normalize(value, root=False):
        if isinstance(value, list):
            return [normalize(item) for item in value]
        if not isinstance(value, dict):
            return value
        ignored = set()
        if root and value.get("_") in ("Message", "MessageService"):
            ignored.update(MESSAGE_METRICS)
        if value.get("_") in FILE_TYPES:
            ignored.update({"file_reference", "access_hash"})
        if value.get("_") == "MessageReplies":
            ignored.update(REPLY_METRICS)
        if value.get("_") == "PollResults":
            # Poll turnout is a live counter, not a change to the poll itself.
            ignored.add("total_voters")
        result = {key: normalize(item) for key, item in value.items() if key not in ignored}
        # A counter-only reply object may appear after the first comment.
        if root and result.get("_") in ("Message", "MessageService"):
            replies = result.get("replies")
            if isinstance(replies, dict) and replies.get("_") == "MessageReplies":
                if (not replies.get("comments") and replies.get("channel_id") is None
                        and replies.keys() <= {"_", "comments", "channel_id"}):
                    result["replies"] = None
            # Absent and null optional telemetry have the same identity.
            if result.get("replies") is None:
                result.pop("replies", None)
        return result

    return normalize(raw, root=True)


def fingerprint(raw):
    return sha256(IDENTITY_VERSION.encode() + b"\0" + canonical(content(raw))).hexdigest()


def changed_paths(left, right, prefix=""):
    """Report field paths, never text, file references or other field values."""
    if isinstance(left, dict) and isinstance(right, dict):
        paths = []
        for key in sorted(left.keys() | right.keys()):
            path = f"{prefix}.{key}" if prefix else key
            if key not in left or key not in right:
                paths.append(path)
            else:
                paths.extend(changed_paths(left[key], right[key], path))
        return paths
    if isinstance(left, list) and isinstance(right, list) and len(left) == len(right):
        return [path for i, (a, b) in enumerate(zip(left, right))
                for path in changed_paths(a, b, f"{prefix}[{i}]")]
    return [] if left == right else [prefix or "$"]
