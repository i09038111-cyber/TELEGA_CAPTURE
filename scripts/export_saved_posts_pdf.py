#!/usr/bin/env python3
"""Build one searchable PDF from saved-post images without browser printing."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--review-dir",
        type=Path,
        default=Path.home() / "storage/shared/Download/TELEGA_CAPTURE_MTPROTO/saved-review",
        help="Folder containing saved_posts.json and media/",
    )
    args = parser.parse_args()
    root = args.review_dir.expanduser().resolve(strict=True)
    posts_path = root / "saved_posts.json"
    posts = json.loads(posts_path.read_text(encoding="utf-8"))
    if not isinstance(posts, list) or not posts:
        raise ValueError("saved_posts.json is empty or invalid")

    tesseract = shutil.which("tesseract")
    pdfunite = shutil.which("pdfunite")
    if not tesseract:
        raise RuntimeError("Tesseract не найден. Установи его в Termux: pkg install tesseract")
    if not pdfunite:
        raise RuntimeError("Для объединения нужен pdfunite. Установи его в Termux: pkg install poppler")
    lang_result = subprocess.run([tesseract, "--list-langs"], capture_output=True, text=True, check=True)
    available = set(lang_result.stdout.splitlines()[1:])
    language = "rus+eng" if {"rus", "eng"} <= available else ("rus" if "rus" in available else "eng" if "eng" in available else None)
    if not language:
        raise RuntimeError("Нет языковых данных Tesseract для русского или английского")

    pages = []
    page_map = []
    media_root = (root / "media").resolve(strict=True)
    for post_no, post in enumerate(posts, 1):
        if not isinstance(post, dict):
            raise ValueError(f"Post {post_no} is not an object")
        image_no = 0
        for attachment_no, item in enumerate(post.get("attachments", []), 1):
            if not isinstance(item, dict) or not str(item.get("mime", "")).startswith("image/"):
                continue
            digest = item.get("sha256")
            filename = item.get("filename")
            if (
                not isinstance(digest, str) or len(digest) != 64
                or any(c not in "0123456789abcdef" for c in digest)
                or not isinstance(filename, str) or Path(filename).name != filename
            ):
                raise ValueError(f"Invalid image reference in post {post_no}")
            image_path = root / "media" / filename
            if image_path.resolve(strict=True).parent != media_root:
                raise ValueError(f"Image path escapes media folder in post {post_no}")
            actual = hashlib.sha256(image_path.read_bytes()).hexdigest()
            if actual != digest:
                raise ValueError(f"Image hash mismatch in post {post_no}")
            image_no += 1
            pages.append((image_path, post_no, attachment_no, post))
    if not pages:
        raise ValueError("No image attachments found")

    output_pdf = root / "DEEPSEEK_OLEG_SOLOVYEV.pdf"
    map_path = root / "DEEPSEEK_OLEG_SOLOVYEV_page_map.txt"
    temp_dir = Path(tempfile.mkdtemp(prefix=".deepseek-pdf-", dir=root))
    pdf_pages = []
    try:
        for page_no, (image_path, post_no, attachment_no, post) in enumerate(pages, 1):
            if page_no == 1 or page_no % 10 == 0 or page_no == len(pages):
                print(f"PDF pages: {page_no}/{len(pages)}", flush=True)
            outbase = temp_dir / f"page-{page_no:04d}"
            result = subprocess.run(
                [tesseract, str(image_path), str(outbase), "-l", language, "pdf"],
                capture_output=True,
                text=True,
            )
            page_pdf = outbase.with_suffix(".pdf")
            if result.returncode or not page_pdf.is_file() or page_pdf.stat().st_size < 100:
                raise RuntimeError(f"Tesseract PDF creation failed at image {page_no}")
            pdf_pages.append(str(page_pdf))
            saved_ids = ",".join(map(str, post.get("saved_message_ids", [])))
            source_id = post.get("source_message_id") or "unknown"
            page_map.append(
                f"PDF page {page_no}: gallery post {post_no}, image {attachment_no}; "
                f"source_message_id={source_id}; saved_message_ids={saved_ids}"
            )

        output_pdf.unlink(missing_ok=True)
        merged = subprocess.run([pdfunite, *pdf_pages, str(output_pdf)], capture_output=True, text=True)
        if merged.returncode or not output_pdf.is_file() or output_pdf.stat().st_size < 1000:
            output_pdf.unlink(missing_ok=True)
            raise RuntimeError("pdfunite не смог собрать PDF")
        map_path.write_text("\n".join(page_map) + "\n", encoding="utf-8")
        print(json.dumps({
            "gallery_posts": len(posts),
            "pdf_pages_images": len(pages),
            "pdf_bytes": output_pdf.stat().st_size,
            "pdf": str(output_pdf),
            "page_map": str(map_path),
        }, ensure_ascii=False, indent=2))
        return 0
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("Остановлено", file=sys.stderr)
        raise SystemExit(130)
    except Exception as exc:
        print(f"Экспорт не завершён: {type(exc).__name__}: {exc}", file=sys.stderr)
        raise SystemExit(1)
