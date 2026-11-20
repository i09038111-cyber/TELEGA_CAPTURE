"""Read @masterdraw coupon rows and the separately printed express price."""
from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
from io import BytesIO
from math import prod
from pathlib import Path
import re
import shutil
import subprocess


MARKET = "Ничья (осн. время)"
MARKET_ROW = re.compile(r"^\s*ничья\s*\(?\s*осн\.?\s*время\b", re.I | re.M)
MATCH_ROW = re.compile(r"^([^\W\d_].+?)\s+[–—-]\s+([^\W\d_].+?)$", re.UNICODE)
ODDS = re.compile(r"[1-9]\d{0,2}[.,]\d{2}")
CAPTION_NUMBER = re.compile(r"(?:[0-9]\ufe0f?\u20e3|🅾\ufe0f?){1,6}")
EXPRESS_CAPTION = re.compile(r"\bэкспресс(?:ом|а)?\b", re.I)


def caption_coupon_number(texts: list[str]) -> set[str]:
    values = set()
    for text in texts:
        for line in text.splitlines():
            bare = line.strip()
            if CAPTION_NUMBER.fullmatch(bare):
                values.add(re.sub(r"[^0-9]", "", bare.replace("🅾", "0")))
            elif numbered := re.fullmatch(r"купон\s*№\s*(\d{1,6})", bare, re.I):
                values.add(numbered[1])
    return values


def _match_rows(text: str) -> list[str | None]:
    """Associate the team line with its own market row before looking at prices."""
    headers = list(MARKET_ROW.finditer(text))
    rows = []
    for index, header in enumerate(headers):
        end = headers[index + 1].start() if index + 1 < len(headers) else len(text)
        events = set()
        for line in text[header.end():end].splitlines():
            line = re.sub(r"\s+[xх×]\s*$", "", line.strip(), flags=re.I)
            match = MATCH_ROW.fullmatch(line)
            if match:
                events.add(" - ".join(" ".join(part.split()) for part in match.groups()))
        rows.append(next(iter(events)) if len(events) == 1 else None)
    return rows


def _price_bands(mask: bytes, width: int, height: int) -> list[tuple[int, int]]:
    groups: list[tuple[int, int]] = []
    for y in range(height):
        if mask[y * width:(y + 1) * width].count(0) < max(5, width // 14):
            continue
        if groups and y - groups[-1][1] <= 3:
            groups[-1] = (groups[-1][0], y)
        else:
            groups.append((y, y))
    return [(top, bottom) for top, bottom in groups if bottom - top >= height * .012]


def _read_price(image, band: tuple[int, int], executable: str) -> str | None:
    from PIL import ImageOps

    top, bottom = band
    region = image.crop((0, max(0, top - 3), image.width, min(image.height, bottom + 4)))
    png = BytesIO()
    ImageOps.expand(region, border=12, fill=255).save(png, format="PNG")
    result = subprocess.run(
        [executable, "stdin", "stdout", "-l", "eng", "--psm", "7",
         "-c", "tessedit_char_whitelist=0123456789.,"],
        input=png.getvalue(), capture_output=True, timeout=10,
    )
    text = result.stdout.decode("ascii", errors="replace").strip()
    return text.replace(",", ".") if result.returncode == 0 and ODDS.fullmatch(text) else None


def read_coupon_prices(path: Path, digest: str) -> tuple[list[str | None], str | None]:
    """Read navy leg digits and the blue footer from separate image regions."""
    executable = shutil.which("tesseract")
    if not executable:
        return [], None
    try:
        from PIL import Image
    except ImportError:
        return [], None
    try:
        data = path.read_bytes()
        if sha256(data).hexdigest() != digest:
            return [], None
        with Image.open(BytesIO(data)) as source:
            width, height = source.size
            if width < 200 or height < 150:
                return [], None
            column = source.crop((round(width * .76), 0, round(width * .89), height)).convert("RGB")
        navy = bytearray()
        blue = bytearray()
        for r, g, b in zip(*[channel.tobytes() for channel in column.split()]):
            navy.append(0 if max(r, g, b) < 145 and b - r > 6 else 255)
            blue.append(0 if b > 95 and b - r > 57 and b - g > 42 else 255)
        leg_bands = _price_bands(bytes(navy), *column.size)
        footer_bands = _price_bands(bytes(blue), *column.size)
        if not 2 <= len(leg_bands) <= 12 or len(footer_bands) != 1:
            return [], None
        footer = footer_bands[0]
        if footer[0] <= leg_bands[-1][1] or footer[0] < height * .65:
            return [], None
        leg_image = Image.frombytes("L", column.size, bytes(navy))
        total_image = Image.frombytes("L", column.size, bytes(blue))
        return ([_read_price(leg_image, band, executable) for band in leg_bands],
                _read_price(total_image, footer, executable))
    except (OSError, ValueError, subprocess.SubprocessError, Image.DecompressionBombError):
        return [], None


def apply_coupon(result: dict, item: dict, example: dict | None,
                 media_dir: Path, price_cache: dict) -> None:
    """Replace generic OCR fragments with one ordered coupon for this channel."""
    blocks = item["blocks"]
    texts = item["texts"]
    numbers = caption_coupon_number(texts)
    if example:
        digest = example["media_sha256"][0]
        rows = [leg["event"] for leg in example["legs"]]
        prices = [leg["odds"] for leg in example["legs"]]
        total = example.get("total_odds")
        evidence_source = "reviewed_channel_training_example"
        fields = set()
        discrepancy = False
    else:
        candidates = {}
        for digest, block in blocks.items():
            variants = [block["text"], *item["ocr_alternates"].get(digest, [])]
            rows_by_variant = [_match_rows(text) for text in variants]
            if any(rows_by_variant):
                candidates[digest] = rows_by_variant
        has_express_caption = any(EXPRESS_CAPTION.search(text) for text in texts)
        if not candidates and not (has_express_caption and (blocks or numbers)):
            if not blocks or len(result.get("legs") or []) < 2:
                return
        fields = set()
        discrepancy = False
        digest = next(iter(candidates or blocks)) if len(blocks) == 1 else None
        rows = []
        prices = []
        total = None
        if digest:
            filename = blocks[digest].get("filename")
            if filename and Path(filename).name == filename and digest not in price_cache:
                price_cache[digest] = read_coupon_prices(media_dir / filename, digest)
            prices, total = price_cache.get(digest, ([], None))
            variants = candidates.get(digest, [])
            count = len(prices) or max(map(len, variants), default=0)
            aligned = [variant for variant in variants if len(variant) == count]
            for index in range(count):
                events = {variant[index] for variant in aligned if variant[index]}
                rows.append(next(iter(events)) if len(events) == 1 else None)
            duplicates = {event for event in rows if event and rows.count(event) > 1}
            rows = [None if event in duplicates else event for event in rows]
        if len(rows) < 2 or any(event is None for event in rows):
            fields.add("coupon_layout")
        if not total:
            fields.add("total_odds")
        if len(prices) != len(rows) or not prices or any(price is None for price in prices) or not total:
            fields.add("odds")
            prices = [None] * len(rows)
        elif prod(map(Decimal, prices)).quantize(Decimal(".01"), rounding=ROUND_HALF_UP) != Decimal(total):
            fields.add("odds")
            discrepancy = True
            prices = [None] * len(rows)
        evidence_source = "masterdraw_coupon_image"

    message_id = result["source_message_id"]
    coupon_number = next(iter(numbers)) if len(numbers) == 1 else None
    if not coupon_number and (not example or numbers):
        fields.add("coupon_number")
    evidence = {"source": evidence_source, "media_sha": digest, "source_message_id": message_id}
    result["reported_outcomes"] = []
    ticket_id = f"masterdraw-{message_id}"
    result.update(
        record_type="bookmaker_slip", ticket_structure="express", ticket_id=ticket_id,
        coupon_number=coupon_number, total_odds=total, legs=[],
        review_needed_fields=sorted(fields), warnings=[], coefficient_discrepancy=discrepancy,
    )
    result["evidence"] = {"total_odds": {**evidence, "raw": total}} if total else {}
    if coupon_number:
        result["evidence"]["coupon_number"] = {
            "source": "masterdraw_caption_coupon_number", "source_message_id": message_id, "raw": coupon_number,
        }
    if example:
        result["training"] = {"source": "reviewed_favorites_training_example"}
    for index, (event, odds) in enumerate(zip(rows, prices), 1):
        leg_evidence = {"market": {**evidence, "raw": MARKET}}
        for field, value in (("event", event), ("odds", odds)):
            if value:
                leg_evidence[field] = {**evidence, "raw": value}
        result["legs"].append({
            "leg_number": index, "ticket_id": ticket_id, "event": event, "market": MARKET,
            "selection": MARKET, "odds": odds, "evidence": leg_evidence, "warnings": [],
        })
