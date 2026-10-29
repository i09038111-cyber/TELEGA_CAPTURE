"""Serve an interactive local gallery for archived Telegram screenshots."""
from __future__ import annotations

import argparse
import hmac
from collections import defaultdict
from html import escape
import json
import mimetypes
import os
import re
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit


def read_jsonl(path: Path) -> list[dict]:
    records = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        value = json.loads(line)
        if not isinstance(value, dict):
            raise ValueError(f"{path}: line {number} must be a JSON object")
        records.append(value)
    return records


def valid_sha(value) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(char in "0123456789abcdef" for char in value)
    )


def safe_media_path(digest: str, value) -> bool:
    return value == f"blobs/{digest[:2]}/{digest}"



def load_exclusions(path: Path, known_sha: set[str]) -> set[str]:
    if path.is_symlink():
        raise ValueError(f"Exclusion file must not be a symlink: {path}")
    if not path.exists():
        return set()
    payload = json.loads(path.read_text(encoding="utf-8"))
    values = payload.get("excluded_media_sha") if isinstance(payload, dict) else None
    if not isinstance(values, list) or any(not valid_sha(value) for value in values):
        raise ValueError("Exclusion file must contain an excluded_media_sha list of SHA-256 values")
    return set(values) & known_sha


def save_exclusions(path: Path, excluded: set[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise ValueError(f"Exclusion file must not be a symlink: {path}")
    fd, temp_name = tempfile.mkstemp(prefix=".telega-excluded-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump({"excluded_media_sha": sorted(excluded)}, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, path)
    finally:
        Path(temp_name).unlink(missing_ok=True)


def load_corrections(path: Path, known_sha: set[str]) -> dict[str, str]:
    if path.is_symlink():
        raise ValueError(f"Correction file must not be a symlink: {path}")
    if not path.exists():
        return {}
    payload = json.loads(path.read_text(encoding="utf-8"))
    values = payload.get("corrections") if isinstance(payload, dict) else None
    if not isinstance(values, dict) or any(
        not valid_sha(digest) or not isinstance(text, str) or len(text) > 200000
        for digest, text in values.items()
    ):
        raise ValueError("Correction file must contain a corrections object keyed by media SHA-256")
    return {digest: text for digest, text in values.items() if digest in known_sha}


def save_corrections(path: Path, corrections: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise ValueError(f"Correction file must not be a symlink: {path}")
    fd, temp_name = tempfile.mkstemp(prefix=".telega-corrections-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump({"corrections": corrections}, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, path)
    finally:
        Path(temp_name).unlink(missing_ok=True)

def evidence_shas(record: dict) -> set[str]:
    found = set()
    for item in record.get("ocr", []):
        if isinstance(item, dict) and valid_sha(item.get("media_sha")):
            found.add(item["media_sha"])
    for leg in record.get("legs", []):
        if not isinstance(leg, dict):
            continue
        evidence = leg.get("evidence", {})
        if not isinstance(evidence, dict):
            continue
        for item in evidence.values():
            if isinstance(item, dict) and valid_sha(item.get("media_sha")):
                found.add(item["media_sha"])
    return found


def make_page(items: list[dict], ocr_by_sha: dict, records_by_sha: dict, excluded: set[str], corrections: dict[str, str], token: str, source_name: str) -> bytes:
    cards = []
    for item in items:
        digest = item["media_sha"]
        ocr_text = corrections.get(digest)
        if ocr_text is None:
            ocr_text = "\n\n".join(
                block["text"] for block in ocr_by_sha.get(digest, [])
                if isinstance(block.get("text"), str)
            )
        chat_lines = []
        seen = set()
        for record in records_by_sha.get(digest, []):
            legs = [leg for leg in record.get("legs", []) if isinstance(leg, dict)]
            for leg in legs:
                title = str(leg.get("event") or "").strip()
                selection = str(leg.get("selection") or leg.get("market") or "").strip()
                odds = str(leg.get("odds") or "").strip()
                status = str(leg.get("reported_status_marker") or record.get("reported_status_marker") or "").strip()
                if status not in {"✅", "🟩", "♻️", "🚫", "❌", "❎"}:
                    status = ""
                stake = leg.get("stake")
                if stake is None and len(legs) == 1:
                    stake = record.get("stake")
                stake_text = str(stake or "").strip()
                if stake_text:
                    try:
                        amount = float(stake_text.replace(" ", "").replace(",", "."))
                        if amount.is_integer():
                            stake_text = f"{int(amount):,}".replace(",", " ")
                    except ValueError:
                        pass
                event_time = str(leg.get("event_time_raw") or "")
                date_match = re.search(r"(?<!\d)(\d{2}\.\d{2}\.\d{4})", event_time)
                date_text = date_match.group(1) if date_match else ""
                parts = [part for part in (source_name, title, selection, status) if part]
                if odds:
                    parts.append(f"[{odds}]")
                if stake_text:
                    parts.append(f"ставка {stake_text} ₽")
                if date_text:
                    parts.append(f"дата матча {date_text}")
                line = " • ".join(parts)
                if line and line not in seen:
                    seen.add(line)
                    chat_lines.append(line)
        links = []
        for record in records_by_sha.get(digest, []):
            url = record.get("source_message_url")
            if isinstance(url, str) and url.startswith("https://t.me/"):
                label = record.get("source_message_id")
                link = (url, str(label or "сообщение"))
                if link not in links:
                    links.append(link)
        link_html = " ".join(
            f'<a rel="noopener" target="_blank" href="{escape(url, quote=True)}">'
            f"Открыть пост {escape(label)}</a>"
            for url, label in links
        )
        ocr_html = escape(ocr_text) if ocr_text else "Для этого изображения OCR-текст не найден."
        output_text = "\n\n".join(chat_lines)
        records_html = (
            '<details class="chat-output" open><summary>Формат для чата</summary>'
            f'<pre class="bet-output">{escape(output_text)}</pre></details>'
            if output_text else ""
        )
        button_label = "Вернуть в OCR" if digest in excluded else "Не распознавать OCR"
        excluded_attr = "true" if digest in excluded else "false"
        cards.append(
            f'<article class="card" data-search="{escape((ocr_text + " " + str(item)).casefold(), quote=True)}">'
            f'<header><code>{digest[:12]}</code>{link_html}</header>'
            f'<button class="exclude" data-sha="{digest}" data-excluded="{excluded_attr}" '
            f'onclick="setExcluded(this)">{button_label}</button>'
            f'<a class="image-link" href="/media/{digest}" target="_blank" rel="noopener">'
            f'<img loading="lazy" src="/media/{digest}" alt="Скриншот {digest[:12]}"></a>'
            f'<details open><summary>OCR-текст — можно исправить</summary>'
            f'<textarea class="ocr-edit" data-sha="{digest}" rows="8">{ocr_html}</textarea>'
            f'<button class="save-correction" data-sha="{digest}" onclick="saveCorrection(this)">Сохранить исправление</button>'
            f'<span class="save-state">{("Ручная правка сохранена" if digest in corrections else "")}</span></details>'
            f'{records_html}</article>'
        )
    document = """<!doctype html>
<html lang="ru"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>TELEGA_CAPTURE — проверка скриншотов</title>
<style>
:root{color-scheme:light dark;font:16px system-ui,sans-serif}
body{margin:0 auto;padding:16px;max-width:1100px}
h1{font-size:1.35rem}#filter{width:100%;box-sizing:border-box;padding:12px;font-size:1rem}
#count{opacity:.7}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:14px;margin-top:16px}
.card{border:1px solid #8885;border-radius:12px;padding:12px;overflow:hidden}
.card header{display:flex;justify-content:space-between;gap:10px;align-items:center;margin-bottom:8px}
.card img{width:100%;height:auto;max-height:75vh;object-fit:contain;background:#7772}
.image-link{display:block;text-align:center}.card pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:.85rem}
.ocr-edit{display:block;width:100%;box-sizing:border-box;min-height:8em;margin:8px 0;padding:8px;font: .88rem ui-monospace,monospace}
.save-state{display:inline-block;margin-left:8px;font-size:.85rem;opacity:.75}
.card ul{padding-left:20px;font-size:.9rem}.card li{margin:.5em 0}
.bet-output{white-space:pre-wrap;overflow-wrap:anywhere;padding:10px;border:1px solid #8885;border-radius:8px;user-select:text}
a{color:#1673d1}summary{cursor:pointer;margin-top:8px}
</style>
<h1>Проверка скриншотов TELEGA_CAPTURE</h1>
<p>Нажмите изображение для полного размера или ссылку, чтобы открыть исходный пост Telegram.</p>
<input id="filter" type="search" placeholder="Фильтр по тексту, матчу или сумме">
<p id="count"></p><main class="grid">__CARDS__</main>
<script>
const input=document.querySelector('#filter'),cards=[...document.querySelectorAll('.card')],count=document.querySelector('#count');
function update(){const q=input.value.trim().toLocaleLowerCase();let n=0;for(const c of cards){const show=!q||c.dataset.search.includes(q);c.hidden=!show;if(show)n++}count.textContent=n+' из '+cards.length+' изображений'}
input.addEventListener('input',update);update();
async function setExcluded(button){
 const excluded=button.dataset.excluded!=='true';
 try{
  const response=await fetch('/exclude/'+button.dataset.sha,{method:'POST',
   headers:{'Content-Type':'application/json','X-Gallery-Token':'__TOKEN__'},
   body:JSON.stringify({excluded})});
  if(!response.ok)throw new Error('HTTP '+response.status);
  button.dataset.excluded=String(excluded);
  button.textContent=excluded?'Вернуть в OCR':'Не распознавать OCR';
 }catch(error){alert('Не удалось сохранить отметку: '+error.message)}
}
async function saveCorrection(button){
 const card=button.closest('.card'),editor=card.querySelector('.ocr-edit'),state=card.querySelector('.save-state');
 try{
  const response=await fetch('/correction/'+button.dataset.sha,{method:'POST',
   headers:{'Content-Type':'application/json','X-Gallery-Token':'__TOKEN__'},
   body:JSON.stringify({text:editor.value})});
  if(!response.ok)throw new Error('HTTP '+response.status);
  state.textContent='Сохранено';
 }catch(error){state.textContent='Ошибка сохранения';alert('Не удалось сохранить исправление: '+error.message)}
}
</script></html>"""
    document=document.replace("__CARDS__", "".join(cards)).replace("__TOKEN__", token)
    return document.encode("utf-8")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Open archived channel screenshots and OCR side by side in a local browser"
    )
    parser.add_argument("--data-dir", type=Path, required=True, help="Capture archive directory")
    parser.add_argument("--manifest", type=Path, required=True, help="JSONL from media-manifest")
    parser.add_argument("--ocr-json", type=Path, help="OCR JSONL from run_ocr_manifest.py")
    parser.add_argument("--parsed", type=Path, help="JSONL from parse-archive")
    parser.add_argument("--port", type=int, default=8765, help="Local browser port (default: 8765)")
    parser.add_argument("--source-name", default="Олег Соловьев", help="Channel/source label used in chat-ready bet lines")
    parser.add_argument("--open", action="store_true", help="Open the gallery using termux-open-url")
    parser.add_argument(
        "--exclude-file",
        type=Path,
        default=Path.home() / "storage/shared/Download/TELEGA_CAPTURE_MTPROTO/ocr-excluded.json",
        help="Persistent OCR exclusion list (default: phone Downloads)",
    )
    parser.add_argument(
        "--corrections-file",
        type=Path,
        default=Path.home() / "storage/shared/Download/TELEGA_CAPTURE_MTPROTO/ocr-corrections.json",
        help="Persistent manual OCR corrections (default: phone Downloads)",
    )
    args = parser.parse_args(argv)

    if not 1 <= args.port <= 65535:
        raise ValueError("--port must be between 1 and 65535")
    root = args.data_dir.expanduser().resolve(strict=True)
    items = read_jsonl(args.manifest.expanduser())
    if not items:
        raise ValueError("Media manifest is empty")
    manifest_by_sha = {}
    for number, item in enumerate(items, 1):
        digest, rel_path = item.get("media_sha"), item.get("media_path")
        if not valid_sha(digest) or not safe_media_path(digest, rel_path):
            raise ValueError(f"Manifest entry {number} has unsafe media fields")
        if digest in manifest_by_sha:
            continue
        path = root / rel_path
        if any(part.is_symlink() for part in (root / "blobs", root / "blobs" / digest[:2], path)):
            raise ValueError(f"Unsafe media symlink: {digest}")
        if not path.is_file():
            raise ValueError(f"Media file is missing: {digest}")
        with path.open("rb") as stream:
            signature = stream.read(16)
        is_image = (
            signature.startswith(b"\x89PNG\r\n\x1a\n")
            or signature.startswith(b"\xff\xd8\xff")
            or signature.startswith((b"GIF87a", b"GIF89a"))
            or signature.startswith(b"BM")
            or signature.startswith((b"II*\x00", b"MM\x00*"))
            or (signature.startswith(b"RIFF") and signature[8:12] == b"WEBP")
            or signature[:2] in (b"P1", b"P2", b"P3", b"P4", b"P5", b"P6")
        )
        if not is_image:
            continue
        manifest_by_sha[digest] = {"media_sha": digest, "media_path": rel_path}

    if not manifest_by_sha:
        raise ValueError("No supported images found in the media manifest")

    ocr_by_sha = defaultdict(list)
    if args.ocr_json:
        for block in read_jsonl(args.ocr_json.expanduser()):
            digest = block.get("media_sha")
            if valid_sha(digest) and isinstance(block.get("text"), str):
                ocr_by_sha[digest].append(block)

    records_by_sha = defaultdict(list)
    if args.parsed:
        for record in read_jsonl(args.parsed.expanduser()):
            for digest in evidence_shas(record):
                if digest in manifest_by_sha:
                    records_by_sha[digest].append(record)

    exclude_path_arg = args.exclude_file.expanduser()
    if exclude_path_arg.is_symlink():
        raise ValueError("Exclusion file must not be a symlink")
    exclude_path = exclude_path_arg.resolve()
    if exclude_path == root or root in exclude_path.parents:
        raise ValueError("Exclusion file must be outside the capture archive")
    excluded = load_exclusions(exclude_path, set(manifest_by_sha))
    corrections_arg = args.corrections_file.expanduser()
    if corrections_arg.is_symlink():
        raise ValueError("Correction file must not be a symlink")
    corrections_path = corrections_arg.resolve()
    if corrections_path == root or root in corrections_path.parents:
        raise ValueError("Correction file must be outside the capture archive")
    corrections = load_corrections(corrections_path, set(manifest_by_sha))
    token = secrets.token_urlsafe(24)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path = unquote(urlsplit(self.path).path)
            if path == "/":
                payload = make_page(list(manifest_by_sha.values()), ocr_by_sha, records_by_sha, excluded, corrections, token, args.source_name)
                content_type = "text/html; charset=utf-8"
            elif path.startswith("/media/"):
                digest = path.removeprefix("/media/")
                item = manifest_by_sha.get(digest)
                if item is None:
                    self.send_error(404)
                    return
                media_path = root / item["media_path"]
                if sha256(media_path.read_bytes()).hexdigest() != digest:
                    self.send_error(409, "Archived media hash mismatch")
                    return
                payload = media_path.read_bytes()
                with media_path.open("rb") as stream:
                    signature = stream.read(16)
                if signature.startswith(b"\xff\xd8\xff"):
                    content_type = "image/jpeg"
                elif signature.startswith(b"\x89PNG\r\n\x1a\n"):
                    content_type = "image/png"
                elif signature.startswith(b"RIFF") and signature[8:12] == b"WEBP":
                    content_type = "image/webp"
                elif signature.startswith((b"GIF87a", b"GIF89a")):
                    content_type = "image/gif"
                elif signature.startswith(b"BM"):
                    content_type = "image/bmp"
                elif signature.startswith((b"II*\x00", b"MM\x00*")):
                    content_type = "image/tiff"
                elif signature[:2] in (b"P1", b"P2", b"P3", b"P4", b"P5", b"P6"):
                    content_type = "image/x-portable-pixmap"
                else:
                    content_type = mimetypes.guess_type(item["media_path"])[0] or "application/octet-stream"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(payload)

        def do_POST(self):
            path = unquote(urlsplit(self.path).path)
            if not hmac.compare_digest(self.headers.get("X-Gallery-Token", ""), token):
                self.send_error(403)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length < 1 or length > 250000:
                    raise ValueError("invalid request size")
                payload = json.loads(self.rfile.read(length))
                if not isinstance(payload, dict):
                    raise ValueError("request body must be an object")
                if path.startswith("/exclude/"):
                    digest = path.removeprefix("/exclude/")
                    if digest not in manifest_by_sha:
                        self.send_error(404)
                        return
                    if type(payload.get("excluded")) is not bool:
                        raise ValueError("excluded must be a boolean")
                    if payload["excluded"]:
                        excluded.add(digest)
                    else:
                        excluded.discard(digest)
                    save_exclusions(exclude_path, excluded)
                    response_obj = {"excluded_media_sha": sorted(excluded)}
                elif path.startswith("/correction/"):
                    digest = path.removeprefix("/correction/")
                    if digest not in manifest_by_sha:
                        self.send_error(404)
                        return
                    text = payload.get("text")
                    if not isinstance(text, str) or len(text) > 200000:
                        raise ValueError("text must be a string of at most 200000 characters")
                    corrections[digest] = text
                    save_corrections(corrections_path, corrections)
                    response_obj = {"saved": True, "media_sha": digest}
                else:
                    self.send_error(404)
                    return
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                self.send_error(400, str(exc))
                return
            response = json.dumps(response_obj, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(response)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(response)

        def log_message(self, fmt, *values):
            return

    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    url = f"http://127.0.0.1:{args.port}/"
    print(f"Скриншоты и OCR: {url}", flush=True)
    if args.open:
        opener = shutil.which("termux-open-url")
        if opener:
            subprocess.Popen([opener, url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            print("termux-open-url не найден; откройте URL вручную.", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        return 130
    finally:
        server.server_close()


if __name__ == "__main__":
    raise SystemExit(main())
