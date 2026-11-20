"""Read bookmaker odds from selected image regions in saved posts."""
from __future__ import annotations

from io import BytesIO
from pathlib import Path
import re
import subprocess
import tempfile

def orange_box_selected_odds(path: Path, executable: str, language: str) -> str | None:
    """OCR each separate orange-marked price region and accept one unique coefficient."""
    try:
        from collections import deque
        from PIL import Image, ImageOps
        image = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    except (ImportError, OSError, ValueError):
        return None

    image.thumbnail((900, 900))
    width, height = image.size
    if width < 60 or height < 40:
        return None

    pixels = image.load()
    mask = bytearray(width * height)
    for y in range(height):
        offset = y * width
        for x in range(width):
            red, green, blue = pixels[x, y]
            if red >= 190 and 45 <= green <= 185 and blue <= 125 and red > green * 1.2 and red > blue * 1.35:
                mask[offset + x] = 1

    seen = bytearray(width * height)
    prices = set()
    for start_index, marked in enumerate(mask):
        if not marked or seen[start_index]:
            continue
        queue = deque([start_index])
        seen[start_index] = 1
        min_x = max_x = start_index % width
        min_y = max_y = start_index // width
        count = 0
        while queue:
            index = queue.popleft()
            x, y = index % width, index // width
            count += 1
            min_x, max_x = min(min_x, x), max(max_x, x)
            min_y, max_y = min(min_y, y), max(max_y, y)
            for dy in (-1, 0, 1):
                ny = y + dy
                if ny < 0 or ny >= height:
                    continue
                row = ny * width
                for dx in (-1, 0, 1):
                    nx = x + dx
                    if dx == 0 and dy == 0 or nx < 0 or nx >= width:
                        continue
                    neighbor = row + nx
                    if mask[neighbor] and not seen[neighbor]:
                        seen[neighbor] = 1
                        queue.append(neighbor)

        box_width, box_height = max_x - min_x + 1, max_y - min_y + 1
        if (count < 8 or box_width < 18 or box_height < 9
                or box_width > width * 0.55 or box_height > height * 0.16
                or not 0.65 <= box_width / box_height <= 10):
            continue
        # Include the outline and a small margin; the numeric crop is enlarged
        # before OCR to preserve the narrow coefficient font.
        crop = image.crop((
            max(0, min_x - 2), max(0, min_y - 2),
            min(width, max_x + 3), min(height, max_y + 3),
        ))
        crop = crop.resize((crop.width * 7, crop.height * 7))
        with tempfile.NamedTemporaryFile(suffix=".png") as tmp:
            crop.save(tmp.name)
            result = subprocess.run(
                [executable, tmp.name, "stdout", "-l", language, "--psm", "7",
                 "-c", "tessedit_char_whitelist=0123456789.,"],
                capture_output=True, text=True,
            )
        if result.returncode:
            continue
        for raw in re.findall(r"(?<!\d)(\d{1,2}[.,]\d{1,3})(?!\d)", result.stdout):
            try:
                value = float(raw.replace(",", "."))
            except ValueError:
                continue
            if 1.01 <= value <= 100:
                prices.add(f"{value:.3f}".rstrip("0").rstrip("."))

    return next(iter(prices)) if len(prices) == 1 else None


def _caption_team_total_price(tsv_text: str, caption: str) -> str | None:
    """Match a Goodzon team-total caption to its line and price cells in bookmaker OCR."""
    caption_norm = re.sub(r"[^a-zа-я0-9.,]+", " ", caption.casefold()).strip()
    line_match = re.search(
        r"(?i)\b(?:итб|итм|тб|тм|больше|меньше|over|under|б|м)\s*(\d{1,2}[.,]\d{1,2})",
        caption,
    )
    if not line_match or not re.search(r"(?i)\b(?:итб|итм|ит\s+)", caption):
        return None
    cue = line_match.group(0).casefold()
    is_over = bool(re.search(r"(?i)\b(?:итб|тб|больше|over|б)\b", cue))
    is_under = bool(re.search(r"(?i)\b(?:итм|тм|меньше|under|м)\b", cue))
    if is_over == is_under:
        return None
    try:
        target_line = float(line_match.group(1).replace(",", "."))
    except ValueError:
        return None

    tokens = []
    for row in tsv_text.splitlines()[1:]:
        cols = row.split("\t")
        if len(cols) < 12:
            continue
        raw = cols[11].strip()
        try:
            left, top, width, height = map(int, cols[6:10])
            confidence = float(cols[10])
        except (ValueError, TypeError):
            continue
        if confidence < 15 or not raw:
            continue
        tokens.append({
            "text": raw.casefold().strip(" .,:;"),
            "left": left, "top": top, "width": width, "height": height,
        })
    if not tokens:
        return None

    # The caption uses «Аякс», while bookmaker screenshots spell the team «Ajax».
    aliases = {"аякс": "ajax", "ajax": "ajax"}
    wanted_aliases = {
        normalized for name, normalized in aliases.items()
        if name in caption_norm
    }
    team_headers = []
    for token in tokens:
        if token["text"] != "team":
            continue
        nearby_totals = [
            other for other in tokens
            if "total" in other["text"]
            and abs(other["top"] - token["top"]) <= max(30, token["height"])
            and other["left"] >= token["left"]
        ]
        if not nearby_totals:
            continue
        totals = min(nearby_totals, key=lambda other: abs(other["top"] - token["top"]))
        team_headers.append({
            "left": token["left"],
            "top": min(token["top"], totals["top"]),
        })
    team_headers.sort(key=lambda header: header["left"])
    if not team_headers:
        return None

    matched_headers = []
    for index, header in enumerate(team_headers):
        section_end = (
            team_headers[index + 1]["left"]
            if index + 1 < len(team_headers)
            else max(token["left"] + token["width"] for token in tokens)
        )
        has_caption_team = any(
            any(
                alias in token["text"]
                # Low-resolution team labels may have one mistaken leading
                # glyph (e.g. "MJAXAMSTERDAM" for "AJAX AMSTERDAM").
                or (len(alias) >= 4 and alias[-3:] in token["text"])
                for alias in wanted_aliases
            )
            and header["left"] - 10 <= token["left"] < section_end
            and header["top"] <= token["top"] <= header["top"] + max(
                65, int(max(item["top"] for item in tokens) * 0.15)
            )
            for token in tokens
        )
        if has_caption_team or (not wanted_aliases and len(team_headers) == 1):
            matched_headers.append((header, section_end))
    if len(matched_headers) != 1:
        return None

    header, section_end = matched_headers[0]
    line_tokens = []
    for token in tokens:
        raw = token["text"].replace(",", ".")
        if not re.fullmatch(r"\d{1,2}\.\d{1,2}", raw):
            continue
        try:
            value = float(raw)
        except ValueError:
            continue
        if (abs(value - target_line) < 0.001
                and header["left"] <= token["left"] < section_end
                and token["top"] > header["top"] + 10):
            line_tokens.append(token)
    if len(line_tokens) != 1:
        return None

    line = line_tokens[0]
    center_y = line["top"] + line["height"] / 2
    odds = []
    for token in tokens:
        raw = token["text"].replace(",", ".")
        if not re.fullmatch(r"\d{1,2}\.\d{2,3}", raw):
            continue
        try:
            value = float(raw)
        except ValueError:
            continue
        if (1.01 <= value <= 100
                and line["left"] + line["width"] < token["left"] < section_end
                and abs(token["top"] + token["height"] / 2 - center_y)
                    <= max(12, line["height"])):
            odds.append(token)
    odds.sort(key=lambda token: token["left"])
    if len(odds) != 2:
        return None
    return odds[0 if is_over else 1]["text"].replace(",", ".")


def _read_line(image, executable: str, chars: str) -> str:
    data = BytesIO()
    image.save(data, format="PNG")
    result = subprocess.run(
        [executable, "stdin", "stdout", "-l", "eng", "--psm", "7",
         "-c", f"tessedit_char_whitelist={chars}"],
        input=data.getvalue(), capture_output=True,
    )
    return result.stdout.decode(errors="replace").strip() if result.returncode == 0 else ""


def _numeric_region(image, executable: str, *, dark: bool = False) -> str | None:
    from PIL import Image, ImageOps
    gray = image.convert("L")
    if dark:
        gray = ImageOps.invert(gray)
    factor = max(1, min(5, 100 // max(1, gray.height)))
    gray = gray.resize((gray.width * factor, gray.height * factor), Image.Resampling.LANCZOS)
    gray = ImageOps.autocontrast(gray)
    readings = set()
    for candidate in (gray, gray.point(lambda pixel: 0 if pixel < 155 else 255)):
        raw = _read_line(ImageOps.expand(candidate, border=20, fill=255),
                         executable, "0123456789.,")
        for value in re.findall(r"(?<![\d.,])\d{1,2}[.,]\d{2,3}(?![\d.,])", raw):
            if 1.01 <= float(value.replace(",", ".")) <= 100:
                readings.add(value.replace(",", "."))
    return next(iter(readings)) if len(readings) == 1 else None


def _pinnacle_card_price(image, executable: str) -> tuple[bool, str | None]:
    from PIL import Image, ImageOps
    width, height = image.size
    if width < height * 3 or width < 350:
        return False, None
    origin_x, origin_y = int(width * .86), int(height * .34)
    logo_area = image.crop((origin_x, origin_y, int(width * .995), int(height * .70)))
    box = logo_area.convert("L").point(lambda pixel: 255 if pixel < 70 else 0).getbbox()
    if not box:
        return False, None
    left, top, right, bottom = box
    badge_width, badge_height = right - left, bottom - top
    if not (width * .06 <= badge_width <= width * .12
            and 2 <= badge_width / badge_height <= 4):
        return False, None
    logo = logo_area.crop((left + int(badge_width * .08), top + int(badge_height * .14),
                           left + int(badge_width * .94), top + int(badge_height * .67)))
    logo = ImageOps.invert(logo.convert("L")).resize(
        (logo.width * 5, logo.height * 5), Image.Resampling.LANCZOS
    )
    if _read_line(ImageOps.expand(logo, border=20, fill=255), executable,
                  "ABCDEFGHIJKLMNOPQRSTUVWXYZ") != "PINNACLE":
        return False, None
    left += origin_x
    top += origin_y
    price_cell = image.crop((left - round(badge_width * 1.30), top,
                             left - round(badge_width * .43), top + badge_height))
    return True, _numeric_region(price_cell, executable)


def _selected_price_from_filled_cells(
    path: Path, executable: str
) -> list[str]:
    """Find compact dark/vivid odds cells, then OCR only the number inside each cell."""
    try:
        from PIL import Image, ImageChops, ImageFilter, ImageOps, ImageStat
        image = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    except (ImportError, OSError, ValueError):
        return []

    width, height = image.size
    if width < 80 or height < 40:
        return []
    hsv = image.convert("HSV")
    _, saturation, value = hsv.split()
    dark = value.point(lambda pixel: 255 if pixel <= 145 else 0)
    vivid_sat = saturation.point(lambda pixel: 255 if pixel >= 70 else 0)
    vivid_value = value.point(lambda pixel: 255 if pixel >= 90 else 0)
    vivid = ImageChops.darker(vivid_sat, vivid_value)
    mask_image = ImageChops.lighter(dark, vivid)
    mask_image = mask_image.filter(ImageFilter.MaxFilter(9)).filter(ImageFilter.MinFilter(9))
    mask_pixels = mask_image.load()
    min_run = max(28, int(width * 0.015))
    row_runs = []
    for y in range(height):
        x = 0
        while x < width:
            if mask_pixels[x, y] == 0:
                x += 1
                continue
            left = x
            while x < width and mask_pixels[x, y] != 0:
                x += 1
            if x - left >= min_run:
                row_runs.append((y, left, x - 1))

    groups = []
    for y, left, right in row_runs:
        match = next(
            (group for group in reversed(groups)
             if y - group[-1][0] <= 4
             and min(right, group[0][2]) - max(left, group[0][1]) + 1
                 >= 0.55 * min(right - left + 1, group[0][2] - group[0][1] + 1)),
            None,
        )
        if match is None:
            groups.append([(y, left, right)])
        else:
            match.append((y, left, right))

    boxes = []
    for group in groups:
        top = min(run[0] for run in group)
        bottom = max(run[0] for run in group) + 1
        left = min(run[1] for run in group)
        right = max(run[2] for run in group) + 1
        box_width, box_height = right - left, bottom - top
        if (box_width > width * 0.80 or box_height > height * 0.14
                or box_height < max(8, int(height * 0.01))
                or not 1.3 <= box_width / box_height <= 18):
            continue
        density = ImageStat.Stat(mask_image.crop((left, top, right, bottom))).mean[0] / 255
        if density >= 0.45:
            boxes.append((density, left, top, right, bottom))
    boxes.sort(reverse=True)
    boxes = boxes[:12]

    found = []
    for _, left, top, right, bottom in boxes:
        crop = image.crop((left + 2, top + 2, right - 2, bottom - 2))
        if crop.width < 12 or crop.height < 8:
            continue
        # The full cell handles centered prices and wide rows with a handicap
        # on the left. Short decimal handicap lines are outside the odds grammar.
        dark_fill = ImageStat.Stat(crop.convert("L")).median[0] < 140
        value = _numeric_region(crop, executable, dark=dark_fill)
        if value:
            found.append(value)
    return found


def goodzon_image_price(
    path: Path, executable: str, language: str, caption: str = ""
) -> tuple[str | None, str | None]:
    """Return the price and the image region that establishes it."""
    try:
        from PIL import Image, ImageOps
        with Image.open(path) as original:
            image = ImageOps.exif_transpose(original).convert("RGB")
        is_pinnacle, value = _pinnacle_card_price(image, executable)
        if is_pinnacle:
            return value, "goodzon_pinnacle_odds_column"

        image.thumbnail((1500, 1500))
        with tempfile.TemporaryDirectory() as directory:
            working = Path(directory) / "image.png"
            image.save(working)
            filled = _selected_price_from_filled_cells(working, executable)
            if filled:
                if len(filled) == 1:
                    return filled[0], "goodzon_selected_market_cell"
                return None, "goodzon_multiple_selected_cells"

            working_image = image.resize((image.width * 2, image.height * 2), Image.Resampling.LANCZOS)
            working_image.save(working)
            tsv_texts = []
            for psm in ("6", "11"):
                ocr = subprocess.run(
                    [executable, str(working), "stdout", "-l", language, "--psm", psm, "tsv"],
                    capture_output=True, text=True,
                )
                if ocr.returncode:
                    continue
                tsv_texts.append(ocr.stdout)
                value = _selected_price_by_cell_contrast(working, ocr.stdout)
                if value:
                    return value, "goodzon_selected_market_cell"

        value = orange_box_selected_odds(path, executable, language)
        if value:
            return value, "goodzon_selected_market_cell"
        for tsv_text in tsv_texts:
            value = _caption_team_total_price(tsv_text, caption)
            if value:
                return value, "goodzon_caption_matched_market_cell"
    except (ImportError, OSError, ValueError, subprocess.SubprocessError):
        pass
    return None, None


def _selected_price_by_cell_contrast(path: Path, tsv_text: str) -> str | None:
    """Choose an odds token only when its surrounding cell is visibly selected."""
    try:
        from PIL import Image, ImageOps
        image = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    except (ImportError, OSError, ValueError):
        return None

    width, height = image.size
    pixels = image.load()
    scores: dict[str, float] = {}
    for row in tsv_text.splitlines()[1:]:
        cols = row.split("\t")
        if len(cols) < 12:
            continue
        raw = cols[11].strip().replace(",", ".")
        if not re.fullmatch(r"\d{1,2}\.\d{1,3}", raw):
            continue
        try:
            value = float(raw)
            confidence = float(cols[10])
            left, top, token_width, token_height = map(int, cols[6:10])
        except (ValueError, TypeError):
            continue
        if not 1.01 <= value <= 100 or confidence < 20 or token_width < 4 or token_height < 4:
            continue

        # Sample the cell fill around the odds, excluding the printed digits.
        margin_x = max(5, min(12, token_width // 3))
        margin_y = max(4, min(10, token_height // 4))
        x0, y0 = max(0, left - margin_x), max(0, top - margin_y)
        x1, y1 = min(width, left + token_width + margin_x), min(height, top + token_height + margin_y)
        excluded = (left - 1, top - 1, left + token_width + 1, top + token_height + 1)
        luminance = []
        saturation = []
        for y in range(y0, y1):
            for x in range(x0, x1):
                if excluded[0] <= x < excluded[2] and excluded[1] <= y < excluded[3]:
                    continue
                red, green, blue = pixels[x, y]
                luminance.append(0.2126 * red + 0.7152 * green + 0.0722 * blue)
                maximum, minimum = max(red, green, blue), min(red, green, blue)
                saturation.append((maximum - minimum) / maximum if maximum else 0.0)
        if not luminance:
            continue
        luminance.sort()
        saturation.sort()
        median_lum = luminance[len(luminance) // 2]
        median_sat = saturation[len(saturation) // 2]
        key = f"{value:.3f}".rstrip("0").rstrip(".")
        score = 255 - median_lum + 100 * median_sat
        scores[key] = max(scores.get(key, 0.0), score)

    if not scores:
        return None
    ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
    # A lone OCR number is not enough: require evidence of a dark or vivid
    # selected fill. With several prices, require a clearly stronger cell.
    if ranked[0][1] < 90:
        return None
    if len(ranked) == 1 or ranked[0][1] - ranked[1][1] >= 25:
        return ranked[0][0]
    return None
