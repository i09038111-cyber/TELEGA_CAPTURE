"""Run Tesseract over a media-manifest and write parser-compatible OCR JSON."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from hashlib import sha256


def file_sha256(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def is_supported_image(path: Path) -> bool:
    with path.open("rb") as stream:
        head = stream.read(16)
    return (
        head.startswith(b"\x89PNG\r\n\x1a\n")
        or head.startswith(b"\xff\xd8\xff")
        or head.startswith((b"GIF87a", b"GIF89a"))
        or head.startswith(b"BM")
        or head.startswith((b"II*\x00", b"MM\x00*"))
        or (head.startswith(b"RIFF") and head[8:12] == b"WEBP")
        or head[:2] in (b"P1", b"P2", b"P3", b"P4", b"P5", b"P6")
    )


def load_manifest(path: Path) -> list[dict]:
    items = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        item = json.loads(line)
        if not isinstance(item, dict):
            raise ValueError(f"Manifest line {line_number} must be an object")
        digest = item.get("media_sha")
        rel_path = item.get("media_path")
        if not isinstance(digest, str) or len(digest) != 64 or not isinstance(rel_path, str):
            raise ValueError(f"Manifest line {line_number} has invalid media fields")
        if any(char not in "0123456789abcdef" for char in digest):
            raise ValueError(f"Manifest line {line_number} has invalid media_sha")
        if rel_path != f"blobs/{digest[:2]}/{digest}":
            raise ValueError(f"Manifest line {line_number} has an unsafe media_path")
        items.append(item)
    return items



def load_exclusions(path: Path | None) -> set[str]:
    if path is None:
        return set()
    payload = json.loads(path.expanduser().read_text(encoding="utf-8"))
    values = payload.get("excluded_media_sha") if isinstance(payload, dict) else None
    if not isinstance(values, list) or any(
        not isinstance(value, str)
        or len(value) != 64
        or any(char not in "0123456789abcdef" for char in value)
        for value in values
    ):
        raise ValueError("Exclusion JSON must contain an excluded_media_sha list of SHA-256 values")
    return set(values)


def load_corrections(path: Path | None) -> dict[str, str]:
    if path is None:
        return {}
    payload = json.loads(path.expanduser().read_text(encoding="utf-8"))
    values = payload.get("corrections") if isinstance(payload, dict) else None
    if not isinstance(values, dict) or any(
        not isinstance(digest, str)
        or len(digest) != 64
        or any(char not in "0123456789abcdef" for char in digest)
        or not isinstance(text, str)
        for digest, text in values.items()
    ):
        raise ValueError("Correction JSON must contain a corrections object keyed by media SHA-256")
    return values

def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Create OCR sidecar JSON for TELEGA_CAPTURE")
    parser.add_argument("--data-dir", type=Path, required=True, help="Capture data directory")
    parser.add_argument("--manifest", type=Path, required=True, help="JSONL from telega-capture media-manifest")
    parser.add_argument("--output", type=Path, required=True, help="New OCR JSON path outside data-dir")
    parser.add_argument("--language", default="rus+eng", help="Installed Tesseract languages (default: rus+eng)")
    parser.add_argument("--limit", type=int, help="Process only the first N manifest entries")
    parser.add_argument("--exclude-json", type=Path, help="Skip media hashes in the gallery exclusion file")
    parser.add_argument("--corrections-json", type=Path, help="Use manual OCR text saved from the gallery")
    args = parser.parse_args(argv)

    root = args.data_dir.expanduser().resolve()
    output = args.output.expanduser().resolve()
    if output == root or root in output.parents:
        raise ValueError("OCR output must be outside the capture data directory")
    if args.limit is not None and args.limit < 1:
        raise ValueError("--limit must be positive")

    executable = shutil.which("tesseract")
    if executable is None:
        raise RuntimeError("Tesseract is not installed; install it in Termux first")
    lang_result = subprocess.run(
        [executable, "--list-langs"],
        capture_output=True,
        text=True,
        check=True,
    )
    available = set(lang_result.stdout.splitlines()[1:])
    requested = set(args.language.split("+"))
    missing = requested - available
    if missing:
        raise RuntimeError("Missing Tesseract language data: " + ", ".join(sorted(missing)))
    version_result = subprocess.run(
        [executable, "--version"],
        capture_output=True,
        text=True,
        check=True,
    )
    version = version_result.stdout.splitlines()[0] if version_result.stdout else "unknown"

    manifest = load_manifest(args.manifest.expanduser())
    if not manifest:
        raise ValueError("Media manifest is empty")
    excluded = load_exclusions(args.exclude_json)
    corrections = load_corrections(args.corrections_json)

    output.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=".telega-ocr-", dir=output.parent)
    temp_path = Path(temp_name)
    processed = skipped = empty = excluded_count = manual_count = 0
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            for index, item in enumerate(manifest, start=1):
                if index == 1 or index % 10 == 0 or index == len(manifest):
                    print(f"OCR progress: {index}/{len(manifest)} media files", file=sys.stderr, flush=True)
                digest = item["media_sha"]
                if digest in excluded:
                    excluded_count += 1
                    continue
                path = root / item["media_path"]
                if any(part.is_symlink() for part in (root / "blobs", root / "blobs" / digest[:2], path)):
                    raise ValueError(f"Unsafe archived media path: {digest}")
                if file_sha256(path) != digest:
                    raise ValueError(f"Archived media hash mismatch: {digest}")
                if not is_supported_image(path):
                    skipped += 1
                    continue
                if digest in corrections:
                    block = {
                        "media_sha": digest,
                        "text": corrections[digest],
                        "engine": "manual",
                        "version": "gallery",
                    }
                    stream.write(json.dumps(block, ensure_ascii=False, separators=(",", ":")) + "\n")
                    manual_count += 1
                    if args.limit is not None and processed + manual_count >= args.limit:
                        break
                    continue
                result = subprocess.run(
                    [executable, str(path), "stdout", "-l", args.language],
                    capture_output=True,
                    text=True,
                )
                if result.returncode:
                    raise RuntimeError(f"Tesseract failed for media {digest}")
                text = result.stdout.strip()
                processed += 1
                if not text:
                    empty += 1
                    if args.limit is not None and processed + manual_count >= args.limit:
                        break
                    continue
                block = {
                    "media_sha": digest,
                    "text": text,
                    "engine": "tesseract",
                    "version": version,
                }
                stream.write(json.dumps(block, ensure_ascii=False, separators=(",", ":")) + "\n")
                if args.limit is not None and processed >= args.limit:
                    break
            if processed == 0 and manual_count == 0 and excluded_count == 0:
                raise ValueError("No supported image files found in the manifest")
            stream.flush()
            os.fsync(stream.fileno())

        fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as destination, temp_path.open("rb") as source:
                shutil.copyfileobj(source, destination)
                destination.flush()
                os.fsync(destination.fileno())
        except BaseException:
            output.unlink(missing_ok=True)
            raise
        dir_fd = os.open(output.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
        print(json.dumps({
            "images_processed": processed,
            "non_images_skipped": skipped,
            "empty_ocr": empty,
            "excluded_images": excluded_count,
            "manual_corrections": manual_count,
            "ocr_blocks": processed - empty + manual_count,
            "output": str(output),
        }, ensure_ascii=False, indent=2))
        return 0
    finally:
        temp_path.unlink(missing_ok=True)


if __name__ == "__main__":
    raise SystemExit(main())
