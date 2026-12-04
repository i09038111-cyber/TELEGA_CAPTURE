"""Conservative selected-price cell reader for the TT Elite dark board."""
import re
import subprocess
import tempfile
from pathlib import Path
from decimal import Decimal

METHOD = "tt_elite_selected_cell_v2"


def selected_price_crop(path: Path):
    try:
        from PIL import Image, ImageOps, ImageFilter, ImageStat
        image = ImageOps.exif_transpose(Image.open(path)).convert('RGB')
    except (ImportError, OSError, ValueError):
        return None
    image.thumbnail((1000, 1000))
    w, h = image.size
    if w < 160 or h < 120:
        return None
    gray = image.convert('L')
    mask = gray.point(lambda v: 255 if v >= 215 else 0)
    mask = mask.filter(ImageFilter.MaxFilter(13)).filter(ImageFilter.MinFilter(13))
    pix = mask.load()
    groups = []
    for y in range(int(h * .55), h):
        x = 0
        while x < w:
            if not pix[x, y]:
                x += 1
                continue
            left = x
            while x < w and pix[x, y]:
                x += 1
            right = x
            if not .25 * w <= right-left <= .53 * w:
                continue
            group = next((g for g in reversed(groups)
                          if 0 < y-g[-1][0] <= 3
                          and abs(left-g[-1][1]) <= .04*w
                          and abs(right-g[-1][2]) <= .04*w), None)
            if group is None:
                groups.append([(y,left,right)])
            else:
                group.append((y,left,right))
    cells = []
    for g in groups:
        top,bottom = g[0][0],g[-1][0]+1
        left,right = min(r[1] for r in g),max(r[2] for r in g)
        cw,ch = right-left,bottom-top
        if not (.055*w <= ch <= .13*w and 2.5 <= cw/ch <= 8
                and len(g) >= .9*ch):
            continue
        # Dark surrounding board, not a white page or a tab.
        side = max(3,int(w*.025))
        neighbors = [gray.crop((a,top+ch//4,b,bottom-ch//4))
                     for a,b in [(max(0,left-side*3),max(0,left-side)),
                                 (min(w,right+side),min(w,right+side*3))]
                     if b-a >= side]
        if not any(ImageStat.Stat(n).mean[0] < 105 for n in neighbors):
            continue
        cells.append((left,top,right,bottom))
    if len(cells) != 1:
        return None
    l,t,r,b = cells[0]
    cw,ch = r-l,b-t
    # The number is right aligned; keep all digits and exclude the label.
    crop = gray.crop((l+int(cw*.65),t+int(ch*.12),r-1,b-1))
    crop = crop.resize((crop.width*4,crop.height*4),Image.Resampling.LANCZOS)
    return ImageOps.expand(crop,border=12,fill=255)


def selected_odds(path: Path, executable: str, language: str) -> str | None:
    crop = selected_price_crop(path)
    if crop is None:
        return None
    try:
        with tempfile.NamedTemporaryFile(suffix='.png') as tmp:
            crop.save(tmp.name)
            result = subprocess.run([executable,tmp.name,'stdout','-l',language,'--psm','7',
                                     '-c','tessedit_char_whitelist=0123456789.,'],
                                    capture_output=True,text=True)
    except (OSError, subprocess.SubprocessError):
        return None
    raw = result.stdout.strip().replace(',','.')
    if result.returncode or not re.fullmatch(r'\d{1,2}\.\d{1,3}',raw):
        return None
    return raw if Decimal('1.01') <= Decimal(raw) <= Decimal('100') else None
