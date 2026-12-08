"""Dodep coupon layout OCR candidate. No post-ID lookup or settlement inference.

This module is deliberately isolated from collection, reviewed overrides and TRACK.
Input images are read only. Pixel coordinates and OCR alternatives are retained;
unknown or conflicting fields are flagged instead of being filled from old coupons.
"""
from __future__ import annotations

from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
from pathlib import Path
import csv
import io
import os
import re
import subprocess
import tempfile
import unicodedata
# Keep the existing non-layout rebuild paths usable without Pillow.
# A learned layout rebuild must fail before inference if the dependency is missing.
try:
    from PIL import Image, ImageDraw, ImageOps, ImageStat
except ImportError as exc:
    Image = ImageDraw = ImageOps = ImageStat = None
    _PIL_IMPORT_ERROR = exc
else:
    _PIL_IMPORT_ERROR = None

METHOD = "dodep_layout_digit_prototypes_v1"
PEER = -1003975677988
PRICE = re.compile(r"[0-9]{1,3}\.[0-9]{1,3}\Z")
HEADER = re.compile(r"(?i)\b(одинар|экспресс)\b(?:\s*[xх×]\s*(\d{1,2}))?")
TICKET = re.compile(r"(?i)(?:№|\bN[2eoº])\s*(\d{8,14})(?!\d)")
MARKET = re.compile(r"(?i)(?:\bпоб(?:еда)?\b|\bфора\b|\b[хx]2\b|\b1[хx]\b|[<>]|\bтотал\b|\bобе забьют\b|\bкаждая команда\b)")
EVENT_DASH = re.compile(r"\s+[-–—]{1,2}(?:\s+|$)")


def valid_price(s):
    return isinstance(s,str) and PRICE.fullmatch(s) is not None and Decimal('1') < Decimal(s) <= Decimal('1000')


def dark_theme(image):
    w,h=image.size
    return ImageStat.Stat(image.convert('L').crop((int(w*.79),0,w,h))).median[0]<128


def numeric_crop(image, dark, variant):
    w,h=image.size
    l=int(w*(.79 if variant==0 else .80)); r=w if variant==0 else int(w*.965)
    im=image.convert('L').crop((l,0,r,h))
    if dark: im=ImageOps.invert(im)
    im=ImageOps.autocontrast(im)
    scale=2 if variant==0 else 3
    im=im.resize((max(300,im.width*scale),im.height*scale),Image.Resampling.BICUBIC if variant==0 else Image.Resampling.LANCZOS)
    if variant: im=im.point(lambda x:255 if x>155 else 0)
    return im,(l,r)


def ocr_batch(images, *, executable='tesseract', language='eng', psm=11, numeric=False, tsv=False):
    """One Tesseract batch, no network; raises on missing/incomplete output."""
    if not images: return []
    with tempfile.TemporaryDirectory(prefix='dodep_layout_') as td:
        root=Path(td); paths=[]
        for i,im in enumerate(images):
            path=root/f'{i:05d}.png'; im.save(path); paths.append(str(path))
        lst=root/'images.txt';lst.write_text('\n'.join(paths)+'\n',encoding='utf-8')
        cmd=[executable,str(lst),'stdout','-l',language,'--psm',str(psm)]
        if numeric:cmd+=['-c','tessedit_char_whitelist=0123456789.']
        if tsv:cmd+=['tsv']
        result=subprocess.run(cmd,capture_output=True,text=True,encoding='utf-8',timeout=max(60,12*len(images)),env={**os.environ,'OMP_THREAD_LIMIT':os.environ.get('OMP_THREAD_LIMIT','1')})
        if result.returncode:raise ValueError('Tesseract failed')
        if tsv:
            pages=[[] for _ in images]
            for row in csv.DictReader(io.StringIO(result.stdout),delimiter='\t'):
                if row.get('level')=='5':
                    page=int(row['page_num'])-1
                    if not 0<=page<len(pages):raise ValueError('Unexpected OCR page')
                    pages[page].append(row)
            return pages
        pages=result.stdout.split('\f')
        if len(pages)==len(images)+1 and not pages[-1].strip():pages.pop()
        if len(pages)!=len(images):raise ValueError('Incomplete OCR pages')
        return pages


def price_groups(image, dark, crops, pages):
    w,h=image.size; candidates=[]
    for variant,((crop,(left,right)),rows) in enumerate(zip(crops,pages)):
        for row in rows:
            raw=row['text'].strip()
            if not valid_price(raw):continue
            y=int(row['top'])*h/crop.height; bh=int(row['height'])*h/crop.height
            x=left+int(row['left'])*(right-left)/crop.width; bw=int(row['width'])*(right-left)/crop.width
            if not (.012*w<=bh<=.07*w and x+bw>=.88*w and x>=.76*w):continue
            candidates.append({'pass':variant,'value':raw,'box':[round(x),round(y),round(x+bw),round(y+bh)],'confidence':float(row['conf'])})
    groups=[]
    for c in sorted(candidates,key=lambda v:v['box'][1]):
        g=next((g for g in groups if abs(g[0]['box'][1]-c['box'][1])<.018*w),None)
        if g is None:groups.append([c])
        else:g.append(c)
    return groups


def union_box(group):
    return [min(c['box'][0] for c in group),min(c['box'][1] for c in group),max(c['box'][2] for c in group),max(c['box'][3] for c in group)]


def glyphs(image,box,dark):
    """Isolate white/neutral or dark glyphs; colored status bars are excluded."""
    c=image.crop(box).convert('RGB');mask=Image.new('L',c.size)
    mask.putdata([255 if ((min(v)>135 and max(v)-min(v)<65) if dark else max(v)<155) else 0 for v in c.getdata()])
    b=mask.getbbox()
    if not b:return []
    mask=mask.crop(b);w,h=mask.size;pix=mask.load();xs=[any(pix[x,y] for y in range(h)) for x in range(w)];out=[];x=0
    while x<w:
        if not xs[x]:x+=1;continue
        left=x
        while x<w and xs[x]:x+=1
        g=mask.crop((left,0,x,h));b=g.getbbox()
        if not b:continue
        g=g.crop(b);gw,gh=g.size
        if gh<h*.32 and gw<h*.4:out.append(('.',None));continue
        if gh<h*.65 or gw>gh*1.1:return []
        g=g.resize((16,24),Image.Resampling.LANCZOS);out.append(('?',g.tobytes()))
    return out


def classify(g,dark,prototypes):
    if g is None:return '.',0.,1.
    distances={}
    for theme,digit,vector in prototypes:
        n=sum(abs(i-j) for i,j in zip(g,vector))/(255*len(g))+(.025 if theme!=dark else 0.)
        distances[digit]=min(n,distances.get(digit,2.))
    if set(distances)!=set('0123456789'):raise ValueError('Incomplete digit model')
    a=sorted(distances.items(),key=lambda x:x[1]);return a[0][0],a[0][1],a[1][1]-a[0][1]


def recognize_price(image,group,dark,prototypes):
    box=union_box(group);parts=glyphs(image,box,dark)
    ds=[classify(v,dark,prototypes) for _,v in parts]
    learned=''.join(d[0] for d in ds);readings={v['value'] for v in group}
    strong=bool(ds) and valid_price(learned) and all(d[1]<=.22 and d[2]>=.045 for d in ds)
    # Agreement with an actual OCR observation is required; a model is not a
    # license to construct a coefficient from stake, product or old records.
    agreed=valid_price(learned) and learned in readings
    price=learned if agreed and (strong or len(readings)==1) else None
    flags=[]
    if price is None:flags.append('odds_conflict_or_unreadable')
    elif not strong:flags.append('weak_digit_model')
    return {'value':price,'box':box,'ocr':group,'learned_candidate':learned,
            'digit_distances':[{'digit':d[0],'distance':round(d[1],5),'margin':round(d[2],5)} for d in ds],
            'flags':flags}


def _clean(s):
    s=unicodedata.normalize('NFKC',s);s=re.sub(r'\s+',' ',s).strip(' |`/,')
    s=re.sub(r'^\d{1,3}:\d{1,3}\s+','',s)
    s=re.sub(r'(?i)^(?:®opa|dopa|фора)\s*(?=\d\s*\()', 'Фора ',s)
    s=re.sub(r'(?i)\b[хx]2\b','X2',s);s=re.sub(r'(?i)\b1[хx]\b','1X',s)
    s=re.sub(r'([<>])\s*(\d)',r'\1 \2',s)
    s=re.sub(r'(?<!\w)XK(?=\s+[А-Яа-яЁё])','ХК',s)
    return s


def _market(s):
    return bool(MARKET.search(s))


def _event(s):
    return bool(EVENT_DASH.search(s) and re.search(r'[A-Za-zА-Яа-яЁё]',s) and not _market(re.sub(r'\s[<>]$','',s)))


def _skip(s):
    return bool(HEADER.search(s) or TICKET.search(s) or re.search(r'(?i)(?:сч[её]т|cuet|сегодня|вчера|завтра|свернуть|сверну|свepн|ноябр|декабр)',s) or re.match(r'^\d{1,2}[.]\d{1,2}\s+\d{1,2}[:.]\d{2}',s) or re.fullmatch(r'(?i)CBepHyTb',s) or not re.search(r'[A-Za-zА-Яа-яЁё<>\d]',s))


def norm(s):
    return re.sub(r'\s+',' ',str(s or '').replace('—','-').replace('–','-')).strip().casefold()


def parse_leg_text(text,dark):
    lines=[_clean(l) for l in text.splitlines() if l.strip()];lines=[l for l in lines if l and not _skip(l)]
    indexes=[i for i,l in enumerate(lines) if _event(l)]
    if not indexes or (not dark and len(indexes)!=1):return None,None,['event_ambiguous']
    i=indexes[0];event=re.sub(r'\s[<>]$','',lines[i]);flags=[];selection=None
    if dark:
        after=lines[i+1:];idx=next((j for j,s in enumerate(after) if _market(s)),None)
        if idx is not None:
            # A multiline selection may begin with an exact participant name.
            if idx>0 and after[idx].startswith(('>','<')):
                teams=re.split(r'\s+[-–—]{1,2}\s+',' '.join([event]+after[:idx-1]))
                if len(teams)==2 and norm(after[idx-1]) in {norm(t) for t in teams}:idx-=1
            if any(k < i+1+idx for k in indexes[1:]):return None,None,['event_ambiguous']
            event=' '.join([event]+after[:idx]);selection=' '.join(after[idx:])
        else:flags.append('selection_unreadable')
    else:
        before=lines[:i];idx=next((j for j,s in enumerate(before) if _market(s)),None)
        if idx is not None:selection=' '.join(before[idx:])
        else:flags.append('selection_unreadable')
        period=re.match(r'(?i)^(овертайм|буллиты)\s+(.+)$',event)
        if period:
            event=period[2]
            if selection:selection+=f' ({period[1].lower()})'
        after=lines[i+1:]
        if after and all(not _market(l) and not re.search(r'\d|[©&]',l) for l in after):event+=' '+' '.join(after)
    event=EVENT_DASH.sub(' – ',event).strip(' |`/.,')
    if not re.search(r'\S\s+–\s+\S',event):flags.append('event_unreadable');event=None
    if selection:
        selection=_clean(selection)
        if not _market(selection):selection=None;flags.append('selection_unreadable')
    return event,selection,flags



def reconcile_full_ocr(event,selection,flags,raw,dark,price):
    """Repair crop UI noise or an omitted comparator only from source OCR."""
    if event is None:return event,selection,flags
    lines=[_clean(l) for l in raw.splitlines() if l.strip()]
    candidates=[]
    for i,line in enumerate(lines):
        if _skip(line) or not _event(line):continue
        e=EVENT_DASH.sub(' – ',re.sub(r'\s[<>]$','',line)).strip(' |`/.,')
        ce,fe=norm(event),norm(e)
        suffix=ce[len(fe):].strip() if ce.startswith(fe+' ') else None
        if ce==fe or (suffix is not None and re.fullmatch(r'[a-zа-яё0-9£¢”’\"]{1,2}',suffix)):
            candidates.append((i,e))
    if len(candidates)!=1:return event,selection,flags
    index,e=candidates[0]
    if norm(event)!=norm(e):event=e
    if dark and selection is None:
        after=[]
        for l in lines[index+1:]:
            if _skip(l) or (_event(l) and not after) or re.match(r'^\W*\d[\d ]{2,}\s*(?:[>~-]|$)',l):break
            if _market(l) or after:
                value=l
                if price and value.endswith(' '+price):
                    shortened=value[:-len(price)].strip()
                    if _market(shortened) and not shortened.endswith(('>','<')):value=shortened
                after.append(value)
                if _market(value) and re.search(r'\d|да|нет',value) and not value.endswith(('>','<')):break
        if after:
            possible=_clean(' '.join(after))
            if _market(possible) and not possible.endswith(('>','<')):
                selection=possible;flags=[f for f in flags if f!='selection_unreadable']
    return event,selection,flags



# A missing decimal point or punctuation is repaired only when two archived
# OCR observations agree on the market of the uniquely matched event.
def reconcile_source_fields(event, selection, flags, raw, alternates, dark, price):
    evidence = []
    primary_event, primary_selection, primary_flags = reconcile_full_ocr(
        event, selection, flags, raw, dark, price.get('value'))
    if event != primary_event or selection != primary_selection:
        evidence.append({'source': 'aligned_full_ocr', 'event': primary_event,
                         'selection': primary_selection})
    if not dark or primary_event is None:
        return primary_event, primary_selection, primary_flags, evidence
    aligned = []
    for index, text in enumerate([raw, *alternates]):
        e, market, _ = reconcile_full_ocr(primary_event, None, ['selection_unreadable'],
                                           text, True, price.get('value'))
        if e and norm(e) == norm(primary_event) and market:
            aligned.append((index, market))
    # Never choose between conflicting aligned markets. Ignore failed reads.
    values = {norm(market) for _, market in aligned}
    if len(values) == 1 and len(aligned) >= 2 and aligned[0][0] == 0:
        observed = aligned[0][1]
        cur = primary_selection or ''
        def comparator(value):
            return re.fullmatch(r'([<>])\s*([0-9.]+)', value)
        a, b = comparator(cur), comparator(observed)
        same_digits = (a and b and a[1] == b[1] and
                       a[2].replace('.', '') == b[2].replace('.', '') and
                       re.fullmatch(r'\d+\.\d+', b[2]) and
                       not re.fullmatch(r'\d+\.\d+', a[2]))
        trailing_dash = (cur.endswith((' -', ' –', ' —')) and
                         norm(cur[:-2]) == norm(observed))
        if cur != observed and (not cur or same_digits or trailing_dash):
            primary_selection = observed
            primary_flags = [f for f in primary_flags if f != 'selection_unreadable']
            evidence.append({'source': 'aligned_archived_ocr_market', 'before': cur,
                             'observations': [{'pass': i, 'market': m} for i,m in aligned]})
    # A model/OCR disagreement is not a license to trust the model alone.
    # Require exceptionally distinct glyphs plus the identical event/market
    # and coefficient on one explicit line in the original archived OCR.
    learned = price.get('learned_candidate'); ds = price.get('digit_distances') or []
    if (price.get('value') is None and valid_price(learned) and primary_selection and
        len(ds) == len(learned) and all(d['distance'] <= .04 and d['margin'] >= .10 for d in ds)):
        lines = [_clean(l) for l in raw.splitlines() if l.strip()]
        matches = [i for i,l in enumerate(lines) if _event(l) and
                   norm(EVENT_DASH.sub(' – ', l).strip(' |`/.,')) == norm(primary_event)]
        if len(matches) == 1:
            index = matches[0]; observations = []
            for line in lines[index+1:]:
                if _skip(line) or _event(line): break
                match = re.fullmatch(r'(.+?)\s+([0-9]+\.[0-9]+)', line)
                if match and _market(match[1]) and norm(match[1]) == norm(primary_selection):
                    observations.append((line, match[2]))
            if len(observations) == 1 and observations[0][1] == learned:
                price['value'] = learned
                price['flags'] = [f for f in price['flags'] if f != 'odds_conflict_or_unreadable']
                price['archived_ocr_confirmation'] = {'event': primary_event,
                    'market_and_price_line': observations[0][0], 'value': learned}
                evidence.append({'source': 'aligned_archived_ocr_price', **price['archived_ocr_confirmation']})
    return primary_event, primary_selection, primary_flags, evidence


AGE_SUSPECT = re.compile(r'\b[14I]([12][0-9])\b')


def _age_u_shape(crop):
    """Strict open-top two-stem U shape on the first of three isolated glyphs."""
    mask = ImageOps.autocontrast(crop.convert('L')).point(lambda v: 255 if v < 140 else 0)
    box = mask.getbbox()
    if not box: return False
    mask = mask.crop(box); w,h = mask.size
    xs = [any(mask.getpixel((x,y)) for y in range(h)) for x in range(w)]
    runs = []; x = 0
    while x < w:
        if not xs[x]: x += 1; continue
        left = x
        while x < w and xs[x]: x += 1
        runs.append((left,x))
    if len(runs) != 3: return False
    parts = [mask.crop((l,0,r,h)) for l,r in runs]
    parts = [g.crop(g.getbbox()) for g in parts]
    if any(g.height < .75*h for g in parts) or not .55 <= parts[0].width/parts[0].height <= 1.05:
        return False
    g = parts[0].resize((16,24), Image.Resampling.LANCZOS)
    def ink(x,y): return g.getpixel((x,y)) >= 128
    # No top crossbar or mid-stroke; both outer stems present for upper 2/3.
    for y in (2,5,8,11,14):
        if not any(ink(x,y) for x in range(4)) or not any(ink(x,y) for x in range(12,16)):
            return False
        if any(ink(x,y) for x in range(5,11)): return False
    return sum(all(ink(x,y) for x in range(5,11)) for y in range(19,24)) >= 2



def _age_exact_event_line(words,event):
    """Anchor a unique TSV event line to the primary body OCR, not team names guessed in English."""
    lines=defaultdict(list)
    for word in words:
        lines[tuple(word.get(k) for k in ('block_num','par_num','line_num'))].append(word)
    candidates=[]
    for line in lines.values():
        line=sorted(line,key=lambda r:int(r['left']))
        if norm(_clean(' '.join(w['text'].strip() for w in line)))==norm(event):
            if sum(w['text'].strip() in ('-','–','—') for w in line)==1:
                candidates.append(line)
    return candidates[0] if len(candidates)==1 else None


def _age_word_box(row):
    return tuple(int(row[k]) for k in ('left','top','width','height'))


def _age_same_geometry_line(words,primary):
    """Match the entire line's ordered word boxes, including the separator."""
    lines=defaultdict(list)
    for word in words:
        lines[tuple(word.get(k) for k in ('block_num','par_num','line_num'))].append(word)
    boxes=[_age_word_box(w) for w in primary]
    candidates=[]
    for line in lines.values():
        line=sorted(line,key=lambda r:int(r['left']))
        if [_age_word_box(w) for w in line]!=boxes:continue
        if [k for k,w in enumerate(line) if w['text'].strip() in ('-','–','—')]!=[
            k for k,w in enumerate(primary) if w['text'].strip() in ('-','–','—')]:continue
        candidates.append(line)
    return candidates[0] if len(candidates)==1 else None


def _age_prefix_evidence(raw,english,isolated):
    """Only recover the prefix. The unchanged digits must also be present in English TSV.

    A single spurious I/l among the two digits is allowed only as insertion,
    not as substitution. The isolated reading must explicitly contain U,
    and must not contain a contradictory digit sequence.
    """
    suspect=AGE_SUSPECT.fullmatch(raw)
    if not suspect:return False
    suffix=suspect[1]
    if english!='U'+suffix:
        if not re.fullmatch(r'U(?:[Il]\d{2}|\d[Il]\d|\d{2}[Il])',english):return False
        if re.sub(r'[Il]','',english[1:])!=suffix:return False
    if not re.fullmatch(r'U[A-Za-z0-9]{2,3}',isolated):return False
    digits=re.sub(r'[^0-9]','',isolated[1:])
    return digits in ('',suffix)


def reread_age_tokens(jobs,ocr,executable):
    """Resolve ambiguous age glyphs by actual localized pixels, not context."""
    if not jobs:return {}
    result=defaultdict(list)
    age_word = re.compile(r'[14IU]([12][0-9])\Z')
    primary_lines={}; primary_reads={}
    for language,psm in (('rus+eng',6), ('eng',11), ('rus+eng',11)):
        remaining = [(i,j,c,e) for i,j,c,e in jobs if
                     any(m[0] not in {v['original'] for v in result[(i,j)]} for m in AGE_SUSPECT.finditer(e))]
        if not remaining: break
        rows=ocr([j[2] for j in remaining],executable=executable,language=language,psm=psm,tsv=True)
        token_jobs=[]
        for (i,j,crop,event),words in zip(remaining,rows):
            tokens=list(re.finditer(r'\b[14IU]([12][0-9])\b',event))
            done={v['original'] for v in result[(i,j)]}
            if language=='rus+eng' and psm==6:
                line=_age_exact_event_line(words,event)
                if line is not None:primary_lines[(i,j)]=line
            if language=='eng' and psm==11 and (i,j) in primary_lines:
                primary=primary_lines[(i,j)]
                alternative=_age_same_geometry_line(words,primary)
                if alternative is not None:
                    for pos,row in enumerate(primary):
                        raw=row['text'].strip()
                        if raw in done or not AGE_SUSPECT.fullmatch(raw):continue
                        if sum(t[0]==raw for t in tokens)!=1:continue
                        saved=primary_reads.get((i,j,raw))
                        if saved is None:continue
                        observed,box,word_box=saved
                        other=alternative[pos]
                        if word_box!=_age_word_box(row):continue
                        if not _age_prefix_evidence(raw,other['text'].strip(),observed):continue
                        result[(i,j)].append({
                            'original':raw,'observed':'U'+AGE_SUSPECT.fullmatch(raw)[1],
                            'source':'same_geometry_age_prefix_consensus',
                            'body_crop_box':list(box),'word_box_xywh':list(word_box),
                            'primary_tsv_token':raw,'english_tsv_token':other['text'].strip(),
                            'token_ocr':observed,'token_position':pos,
                            'primary_tsv_conf':row.get('conf'),'english_tsv_conf':other.get('conf'),
                            'localization_language':'eng','localization_psm':11})
                        done.add(raw)
            # If a second OCR pass changes the first glyph, identify the token
            # by its ordinal within a uniquely matched event line and suffixes.
            lines=defaultdict(list)
            for word in words:
                key=tuple(word.get(k) for k in ('block_num','par_num','line_num'))
                lines[key].append(word)
            aligned=[]
            for line in lines.values():
                line=sorted(line,key=lambda r:int(r['left']))
                if not any(w.get('text','').strip() in ('-','–','—') for w in line):continue
                candidates=[w for w in line if age_word.fullmatch(w.get('text','').strip())]
                if [age_word.fullmatch(w['text'].strip())[1] for w in candidates]==[m[1] for m in tokens]:
                    aligned.append(candidates)
            for pos,match in enumerate(tokens):
                raw=match[0]
                if not AGE_SUSPECT.fullmatch(raw) or raw in done:continue
                if sum(t[0]==raw for t in tokens)!=1:continue
                matches=[word for word in words if word.get('text','').strip()==raw]
                if len(aligned)==1: row=aligned[0][pos]
                elif len(tokens)==1 and len(matches)==1: row=matches[0]
                elif len(tokens)>1 and len(matches)==1 and len(aligned)==0 and len(words)==1:
                    # No row-level geometry: do not bind one token to two teams.
                    # A unique exact token is usable only with one suspect.
                    if len(list(AGE_SUSPECT.finditer(event)))!=1:continue
                    row=matches[0]
                else:continue
                x,y,w,h=[int(row[k]) for k in ('left','top','width','height')]
                if not (w>0 and h>0 and 0<=x<x+w<=crop.width and 0<=y<y+h<=crop.height):continue
                pad=max(3,round(crop.width*.005));box=(max(0,x-pad),max(0,y-pad),min(crop.width,x+w+pad),min(crop.height,y+h+pad))
                c=crop.crop(box);c=c.resize((c.width*3,c.height*3),Image.Resampling.LANCZOS);c=ImageOps.expand(c,border=20,fill=255)
                token_jobs.append((i,j,raw,box,c,(x,y,w,h)))
        if not token_jobs:continue
        reread=ocr([j[4] for j in token_jobs],executable=executable,language='eng',psm=7)
        for (i,j,raw,box,c,word_box),value in zip(token_jobs,reread):
            observed=value.strip();suspect=AGE_SUSPECT.fullmatch(raw);expected='U'+suspect[1]
            if language=='rus+eng' and psm==6:
                primary_reads[(i,j,raw)]=(observed,box,word_box)
            source=None
            if observed==expected:source='english_token_crop'
            elif observed in (raw, suspect[1], '4'+suspect[1], '1'+suspect[1], 'I'+suspect[1]) and _age_u_shape(c):
                source='localized_open_top_u_glyph'
            if source and raw not in {v['original'] for v in result[(i,j)]}:
                result[(i,j)].append({'original':raw,'observed':expected,'body_crop_box':list(box),
                    'source':source,'token_ocr':observed,'localization_language':language,'localization_psm':psm})
    return {k:v for k,v in result.items() if v}


def reread_age_event_lines(jobs, evidence, ocr, executable):
    """Fallback independent of TSV word segmentation; only unresolved age tokens.

    Find physical text bands in the body crop. Read each band with two
    different image preparations. Require the exact event (except the
    age-prefix glyph), the same band, and agreement on the corrected token.
    Never accept an unaligned or conflicting line.
    """
    age = re.compile(r'\b[14IU]([12][0-9])\b', re.I)
    def signature(text):
        return norm(age.sub(lambda m: '@AGE'+m[1], text))
    pending = []
    for i,j,crop,event in jobs:
        done = {v['original'] for v in evidence.get((i,j), [])}
        tokens = list(age.finditer(event))
        if not any(AGE_SUSPECT.fullmatch(m[0]) and m[0] not in done for m in tokens):
            continue
        if not tokens or not EVENT_DASH.search(event):
            continue
        gray = ImageOps.autocontrast(crop.convert('L'))
        mask = gray.point(lambda v: 255 if v < 170 else 0)
        # Horizontal ink projection; ignore sparse isolated specks.
        rows = [y for y in range(mask.height)
                if mask.crop((0,y,mask.width,y+1)).histogram()[255] >= max(3,round(mask.width*.008))]
        bands = []
        for y in rows:
            if bands and y-bands[-1][1] <= 3:
                bands[-1][1] = y
            else:
                bands.append([y,y])
        for top,bottom in bands:
            if not 6 <= bottom-top+1 <= max(12,round(gray.width*.09)):
                continue
            pad = max(3,round((bottom-top+1)*.15))
            box = (0,max(0,top-pad),gray.width,min(gray.height,bottom+1+pad))
            line = gray.crop(box)
            scaled = line.resize((line.width*2,line.height*2),Image.Resampling.LANCZOS)
            a = ImageOps.expand(scaled,border=20,fill=255)
            scaled = line.resize((line.width*3,line.height*3),Image.Resampling.BICUBIC)
            b = ImageOps.expand(scaled.point(lambda v: 255 if v>=160 else 0),border=30,fill=255)
            pending.append((i,j,event,box,a,b))
    if not pending:
        return evidence
    reads = [ocr([p[k] for p in pending],executable=executable,language='rus+eng',psm=7)
             for k in (4,5)]
    aligned = defaultdict(list)
    for (i,j,event,box,_,_), a,b in zip(pending,*reads):
        lines = []
        for value in (a,b):
            cleaned = _clean(value.strip())
            if EVENT_DASH.search(cleaned) and signature(cleaned)==signature(event):
                lines.append(cleaned)
            else:
                lines.append(None)
        if any(lines):
            aligned[(i,j)].append((event,box,lines))
    for key, candidates in aligned.items():
        if len(candidates)!=1:
            continue
        event,box,lines=candidates[0]
        if not all(lines):
            continue
        tokens=list(age.finditer(event))
        observed=[list(age.finditer(line)) for line in lines]
        if any(len(v)!=len(tokens) for v in observed):
            continue
        # The complete line must agree, including already correct age tokens.
        if norm(lines[0])!=norm(lines[1]):
            continue
        existing=evidence.get(key,[])
        done={v['original'] for v in existing}
        for pos,match in enumerate(tokens):
            raw=match[0]
            if not AGE_SUSPECT.fullmatch(raw) or raw in done:
                continue
            if sum(t[0]==raw for t in tokens)!=1:
                continue
            expected='U'+match[1]
            if any(v[pos][0]!=expected for v in observed):
                continue
            evidence.setdefault(key,[]).append({
                'original':raw,'observed':expected,'body_crop_box':list(box),
                'source':'localized_event_line_two_preparations',
                'token_position':pos,'event_line_ocr':lines})
    return evidence


def light_leg_color(image,box,next_box):
    """Require colored result text in the score band, not the sport icon."""
    w,h=image.size;y0=box[3]+round(w*.04);y1=min(h,next_box[1]-round(w*.035))
    if y1<=y0:return None
    crop=image.crop((round(w*.29),y0,round(w*.73),y1)).convert('RGB')
    pixels=list(crop.getdata())
    # Olive/green score text is saturated; pale background alone is insufficient.
    green=sum(1 for r,g,b in pixels if 85<=g<=210 and g-b>=42 and g>=r-8 and r-b>=12)
    red=sum(1 for r,g,b in pixels if r>=120 and r-g>=45 and r-b>=35)
    threshold=max(18,round(w*w*.000045))
    if green>=threshold and red<threshold:return 'WIN'
    if red>=threshold and green<threshold:return 'LOSS'
    return None

def crop_body(image,dark,groups,j,single):
    w,h=image.size;box=union_box(groups[j]);top,bottom=box[1],box[3]
    if single:y0=max(0,top-round(w*.45));y1=max(y0+1,top-round(w*.025))
    elif dark:
        y0=max(0,top-round(w*.37)) if j==0 else union_box(groups[j-1])[3]+round(w*.018)
        y1=min(h,bottom+round(w*.012))
    else:
        y0=max(0,top-round(w*.023));y1=min(h,union_box(groups[j+1])[1]-round(w*.035))
    if not 0<=y0<y1<=h:raise ValueError('Invalid leg geometry')
    left=round(w*(.145 if dark else .055));right=round(w*.965)
    crop=image.crop((left,y0,right,y1)).convert('L')
    if not single:
        d=ImageDraw.Draw(crop);xx=max(0,box[0]-left-round(.008*w));yy=max(0,top-y0-round(.006*w));bb=min(crop.height,bottom-y0+round(.006*w));d.rectangle((xx,yy,crop.width-1,bb),fill=38 if dark else 255)
    if dark:crop=ImageOps.invert(crop)
    crop=ImageOps.autocontrast(crop);scale=max(1,1000/crop.width)
    return crop.resize((round(crop.width*scale),round(crop.height*scale)),Image.Resampling.LANCZOS)


def caption_status(text):
    selected=[];ladder=False
    for line in text.splitlines():
        if re.fullmatch(r'(?i)\s*(?:✅|❌|🪜|\s)*лесенка(?:\s|🪜|[:：])*',line) or re.search(r'₽.*🔐|🔐.*₽',line):ladder=True;continue
        if ladder or re.search(r'₽|🔐|руб',line):continue
        markers=[c for c in line if c in '✅❌']
        if markers and re.search(r'[✅❌]\ufe0f?\s*$',line):selected.extend(markers)
    markers=set(selected)
    if len(markers)==1:return {'✅':'WIN','❌':'LOSS'}[next(iter(markers))],[]
    return None,['caption_status_conflict'] if len(markers)>1 else ([] if '🔄' not in text else ['caption_marker_unqualified'])


def color_mask(rgb,status):
    r,g,b=rgb
    if status=='WIN':return g>100 and g-r>24 and g-b>15
    return r>115 and r-g>40 and r-b>30


def header_color(image,first_y,header_present):
    if not header_present:return None
    w,h=image.size;im=image.crop((0,0,round(w*.15),max(1,min(h,first_y-round(w*.06))))).convert('RGB')
    scale=min(1.,400/w);im=im.resize((max(1,round(im.width*scale)),max(1,round(im.height*scale))))
    iw,ih=im.size;pix=im.load();detected=[]
    for status in ('WIN','LOSS'):
        points={(x,y) for y in range(ih) for x in range(iw) if color_mask(pix[x,y],status)}
        while points:
            seed=points.pop();stack=[seed];component=[seed]
            while stack:
                x,y=stack.pop()
                for n in ((x+1,y),(x-1,y),(x,y+1),(x,y-1)):
                    if n in points:points.remove(n);stack.append(n);component.append(n)
            xs=[p[0] for p in component];ys=[p[1] for p in component];cw=max(xs)-min(xs)+1;ch=max(ys)-min(ys)+1
            if .04*w*scale<=cw<=.09*w*scale and .04*w*scale<=ch<=.09*w*scale and .75<=cw/ch<=1.3 and len(component)/(cw*ch)>=.70:
                detected.append(status)
    return detected[0] if len(detected)==1 else None


def leg_color(image,box):
    w,h=image.size;y=(box[1]+box[3])//2
    im=image.crop((round(w*.94),max(0,y-round(w*.07)),round(w*.995),min(h,y+round(w*.025)))).convert('RGB')
    pix=list(im.getdata());counts={s:sum(color_mask(p,s) for p in pix) for s in ('WIN','LOSS')}
    strong=[s for s,n in counts.items() if n>=max(8,len(pix)*.08)]
    return strong[0] if len(strong)==1 else None


def footer_crop(image,dark,box):
    w,h=image.size;l=round(w*.04);r=round(w*.72);t=max(0,box[1]-round(w*.015));b=min(h,box[3]+round(w*.015));im=image.crop((l,t,r,b)).convert('L')
    if dark:im=ImageOps.invert(im)
    im=ImageOps.autocontrast(im);return im.resize((im.width*2,im.height*2),Image.Resampling.LANCZOS)


def footer_confirmed(text, final_loss=False, full_ocr="", total=None):
    # A numeric amount row is evidence for location, never a source of odds.
    # Reject a market decimal or time even if it lies at the bottom of a crop.
    if re.search(r'\d[.,:]\d|[А-Яа-яЁё]{3,}|[A-Za-z]{3,}',text):return False
    amounts=re.findall(r'(?<!\d)(?:\d{1,3}(?:[ \u00a0]\d{3})+|\d{3,})(?!\d)',text)
    if len(amounts)>=2 or (final_loss and len(amounts)==1 and not re.search(r'[<>]',text)):return True
    # The tiny crop may lose the arrow between two amount fields. Require
    # a numeric-only amount row in the independent full OCR and both digit
    # groups in their original order in the crop. Never derive the price.
    digits=re.sub(r'\D','',text)
    if len(digits)<6:return False
    for line in full_ocr.splitlines():
        line=line.strip()
        if total and line.endswith(' '+total):line=line[:-len(total)].strip()
        if re.search(r'\d[.,:]\d|[А-Яа-яЁё]{2,}|[A-Za-z]{2,}',line):continue
        match=re.search(r'(\d[\d ]{2,})\s*[>→~\-]\s*(\d[\d ]{2,})',line)
        if not match:continue
        left,right=(re.sub(r'\D','',v) for v in match.groups())
        if len(left)>=3 and len(right)>=3:
            pos=digits.find(left[-3:])
            if pos>=0 and digits.find(right[-3:],pos+3)>=0:return True
    return False


def read_layouts(posts,media_dir,prototypes,*,ocr=ocr_batch,executable='tesseract'):
    """Batch OCR on raw archived images, independent of reviewed answer files."""
    if _PIL_IMPORT_ERROR is not None:
        raise RuntimeError("DODEP_LAYOUT_DEPENDENCY_MISSING: Pillow is required for learned OCR") from _PIL_IMPORT_ERROR
    media_dir=Path(media_dir).resolve();prepared=[];invalid={};ids=set()
    for post in posts:
        if not isinstance(post,dict):raise ValueError('Invalid source post')
        pid=post.get('source_message_id');flags=[]
        if type(pid)is not int or pid<=0 or pid in ids:raise ValueError('Invalid or duplicate post ID')
        ids.add(pid)
        at=post.get('attachments') or []
        if post.get('source_peer_id')!=PEER or len(at)!=1:invalid[pid]=['source_identity_or_attachment_count'];continue
        a=at[0]
        if not isinstance(a,dict):invalid[pid]=['invalid_attachment'];continue
        fn=a.get('filename');dg=a.get('sha256');path=media_dir/str(fn)
        if not isinstance(fn,str) or Path(fn).name!=fn or not str(a.get('mime') or '').startswith('image/') or not path.is_file() or path.resolve().parent!=media_dir or not re.fullmatch(r'[0-9a-f]{64}',str(dg)) or sha256(path.read_bytes()).hexdigest()!=dg:
            invalid[pid]=['media_identity_mismatch'];continue
        try:
            with Image.open(path) as raw:
                if raw.width<160 or raw.height<100 or raw.width*raw.height>20_000_000:raise ValueError('Unsupported image size')
                image=ImageOps.exif_transpose(raw).convert('RGB')
        except (OSError,ValueError):invalid[pid]=['unreadable_image'];continue
        dark=dark_theme(image);prepared.append({'post':post,'image':image,'dark':dark,'crops':[numeric_crop(image,dark,i) for i in range(2)]})
    pages=[ocr([r['crops'][v][0] for r in prepared],executable=executable,psm=(11,6)[v],numeric=True,tsv=True) for v in range(2)]
    body_jobs=[];footer_jobs=[]
    for i,r in enumerate(prepared):
        post,image,dark=r['post'],r['image'],r['dark'];a=post['attachments'][0];raw=str(a.get('ocr_text') or '');headers=list(HEADER.finditer(raw));first=headers[0] if headers else None
        groups=price_groups(image,dark,r['crops'],[pages[v][i] for v in range(2)])
        r.update(raw=raw,headers=headers,groups=groups,prices=[recognize_price(image,g,dark,prototypes) for g in groups],body=[],flags=[])
        if not groups:r['flags'].append('no_price_rows');continue
        single=bool(first and first[1].casefold()=='одинар');expected=1 if single else (int(first[2]) if first and first[2] else None)
        n=1 if single else len(groups)-1;r.update(single=single,expected=expected,n=n)
        if (single and len(groups)!=1) or n<1 or (not single and n<2) or (expected is not None and n!=expected):r['flags'].append('leg_count_conflict');continue
        if expected is None and not dark:
            primary_events=[line for line in raw.splitlines() if not _skip(_clean(line)) and _event(_clean(line))]
            if len(primary_events)!=n:r['flags'].append('leg_count_full_ocr_conflict');continue
        if not first:r['flags'].append('header_not_visible')
        if len(headers)>1:r['flags'].append('additional_coupon_review')
        for j in range(n):body_jobs.append((i,j,crop_body(image,dark,groups,j,single)))
        footer_jobs.append((i,footer_crop(image,dark,union_box(groups[-1]))))
    body_pages=ocr([r[2] for r in body_jobs],executable=executable,language='rus+eng',psm=6)
    age_jobs=[]
    for (i,j,crop),text in zip(body_jobs,body_pages):
        prepared[i]['body'].append(text)
        event,_,_=parse_leg_text(text,prepared[i]['dark'])
        if event and AGE_SUSPECT.search(event):age_jobs.append((i,j,crop,event))
    age_evidence=reread_age_tokens(age_jobs,ocr,executable)
    age_evidence=reread_age_event_lines(age_jobs,age_evidence,ocr,executable)
    footer_pages=ocr([r[1] for r in footer_jobs],executable=executable,language='rus+eng',psm=7)
    for (i,_),text in zip(footer_jobs,footer_pages):prepared[i]['footer_ocr']=text
    out=[]
    for i,r in enumerate(prepared):
        p=r['post'];pid=p['source_message_id'];a=p['attachments'][0];image=r['image'];dark=r['dark'];groups=r['groups'];flags=r['flags'];prices=r['prices'];first=r['headers'][0] if r['headers'] else None
        ticket=TICKET.search(r['raw'][first.end():] if first else '')
        ticket_no=ticket[1] if ticket else None
        if not ticket_no:flags.append('ticket_number_unreadable')
        if not p.get('source_date'):flags.append('source_date_unconfirmed')
        caption,cap_flags=caption_status(str(p.get('text') or ''));flags.extend(cap_flags)
        visual=header_color(image,groups[0][0]['box'][1],bool(first)) if dark and groups else None
        if not dark and first:
            head=r['raw'][:first.end()]
            if re.search(r'(?i)выигрышный\s+прогноз',head):visual='WIN'
            elif re.search(r'(?i)проигрышный\s+прогноз',head):visual='LOSS'
        main_ocr=r['raw'][:r['headers'][1].start()] if len(r['headers'])>1 else r['raw']
        r['footer_confirmed']=footer_confirmed(r.get('footer_ocr',''),visual=='LOSS',main_ocr,prices[-1]['value'] if prices else None)
        if not r['footer_confirmed']:flags.append('footer_unconfirmed')
        status=visual or caption
        if visual and caption and visual!=caption:status=None;flags.append('status_conflict')
        legs=[]
        for j,body in enumerate(r['body']):
            ev,selection,lf=parse_leg_text(body,dark);pr=prices[j]
            alternates=[str(v.get('text') or '') for v in a.get('ocr_alternates',[]) if isinstance(v,dict)]
            ev,selection,lf,source_evidence=reconcile_source_fields(ev,selection,lf,main_ocr,alternates,dark,pr)
            age=age_evidence.get((i,j),[])
            for item in age:
                if ev:ev=re.sub(r'(?<!\w)'+re.escape(item['original'])+r'(?!\w)',item['observed'],ev,count=1)
            if ev and AGE_SUSPECT.search(ev):lf.append('age_group_ocr_unconfirmed')
            ls=status if r.get('single') else ((leg_color(image,pr['box']) if dark else light_leg_color(image,pr['box'],prices[j+1]['box'])) if visual else None)
            lf+=pr['flags'];legs.append({'leg_index':j+1,'event':ev,'selection':selection,'market':selection,'odds':pr['value'],'reported_status':ls,'ocr_text':body,'price_evidence':pr,'age_token_evidence':age,'source_ocr_evidence':source_evidence,'flags':lf})
        if len(legs)!=r.get('n') or any(l['flags'] for l in legs):flags.append('leg_review_required')
        total=prices[-1]['value'] if prices and r.get('footer_confirmed') and legs else None
        if prices:flags.extend(prices[-1]['flags'])
        if total is None:flags.append('total_odds_unconfirmed')
        if not status:flags.append('ticket_status_unconfirmed')
        if re.search(r'(?im)^.*(?:₽|🔐).*?[✅❌].*$',str(p.get('text') or '')):flags.append('ladder_report_link_review')
        if re.search(r'(?i)прогноз на событие',r['raw']):flags.append('group_coupon_count_review')
        if visual and not r.get('single') and any(l['reported_status'] is None for l in legs):flags.append('leg_status_evidence_review')
        if visual=='WIN' and any(l['reported_status']=='LOSS' for l in legs):flags.append('status_conflict');status=None
        if status=='LOSS' and legs and all(l['reported_status']=='WIN' for l in legs):flags.append('status_conflict');status=None
        # Preserve embedded card identities and ladder/report evidence, without
        # guessing a historical coupon from similar amounts.
        embedded=[]
        for k,header in enumerate(r['headers'][1:],1):
            end=r['headers'][k+1].start() if k+1<len(r['headers']) else len(r['raw'])
            match=TICKET.search(r['raw'][header.end():end])
            if match:embedded.append(match[1])
        report_lines=[line.strip() for line in str(p.get('text') or '').splitlines() if ('₽' in line or '🔐' in line) and any(c in line for c in '✅❌')]
        # A cropped group or unknown status never authorizes financial use.
        out.append({'source_peer_id':PEER,'source_message_id':pid,'media_sha256':a['sha256'],'source_text_sha256':sha256(str(p.get('text') or '').encode()).hexdigest(),'source_post_date':p.get('source_date'),'ticket_number':ticket_no,'ticket_structure':('single' if r.get('single') else 'express') if legs else None,'total_odds':total,'reported_status':status,'status_source':'image_final_card' if visual and status==visual else ('telegram_caption' if caption and status==caption else None),'legs':legs,'price_rows':prices,'footer_ocr':r.get('footer_ocr'),'footer_confirmed':r['footer_confirmed'],'embedded_ticket_numbers':embedded,'report_lines_unlinked':report_lines,'method':METHOD,'review_needed':bool(flags),'flags':sorted(set(flags)),'reviewed':False})
    for pid,flags in invalid.items():out.append({'source_message_id':pid,'method':METHOD,'review_needed':True,'reviewed':False,'flags':flags,'legs':[],'total_odds':None,'reported_status':None})
    return link_candidates(out)


def link_candidates(out):
    tickets=defaultdict(list)
    for row in out:
        if row.get('ticket_number'):tickets[row['ticket_number']].append(row)
    for row in out:
        row['embedded_ticket_links']=[{'ticket_number':number,'source_message_id':tickets[number][0]['source_message_id'],'relation':'visible_embedded_coupon'} for number in row.get('embedded_ticket_numbers',[]) if len(tickets.get(number,[]))==1 and tickets[number][0] is not row]
    for duplicates in tickets.values():
        if len(duplicates)>1:
            for row in duplicates:
                row['flags']=sorted(set(row['flags'])|{'duplicate_ticket_link_review'});row['review_needed']=True
    return sorted(out,key=lambda r:r['source_message_id'])


def read_layouts_batched(posts,media_dir,prototypes,*,batch_size=8,ocr=ocr_batch,executable='tesseract'):
    if not 1<=batch_size<=16:raise ValueError('Unsafe OCR batch size')
    ids=[post.get('source_message_id') if isinstance(post,dict) else None for post in posts]
    if any(type(pid)is not int or pid<=0 for pid in ids) or len(set(ids))!=len(ids):raise ValueError('Invalid or duplicate post ID')
    out=[]
    for start in range(0,len(posts),batch_size):
        out.extend(read_layouts(posts[start:start+batch_size],media_dir,prototypes,ocr=ocr,executable=executable))
    if {r['source_message_id'] for r in out}!=set(ids) or len(out)!=len(ids):raise ValueError('Incomplete Dodep layout coverage')
    return link_candidates(out)


def as_rebuild_record(row):
    """Export candidate fields with provenance; no financial acceptance marker."""
    pid=row['source_message_id'];digest=row.get('media_sha256');flags=list(row.get('flags') or [])
    legs=[]
    for item in row.get('legs',[]):
        lf=item.get('flags') or [];event=item.get('event');selection=item.get('selection')
        if any(f.startswith('event_') or f=='age_group_ocr_unconfirmed' for f in lf):event=None
        if any(f.startswith('selection_') for f in lf):selection=None
        price=item.get('odds');status=item.get('reported_status')
        evidence={'source':METHOD,'media_sha':digest,'source_message_id':pid}
        leg={'leg_index':item['leg_index'],'leg_number':item['leg_index'],'event':event,'selection':selection,'market':selection,'market_details':selection,'odds':price,'reported_status':status,'reviewed':False,'review_needed':bool(lf),'review_needed_fields':list(lf),'evidence':{}}
        for field in ('event','selection','market'):
            if leg[field] is not None:leg['evidence'][field]={**evidence,'raw':leg[field],'ocr_text':item['ocr_text'],'age_token_evidence':item.get('age_token_evidence',[]),'source_ocr_evidence':item.get('source_ocr_evidence',[])}
        if price is not None:leg['evidence']['odds']={**evidence,'raw':price,'price_evidence':item['price_evidence']}
        if status is not None:leg['evidence']['reported_status']={**evidence,'raw':status,'basis':'single_ticket_status' if row.get('ticket_structure')=='single' else 'image_settlement_color','price_box':item['price_evidence']['box']}
        legs.append(leg)
    total=row.get('total_odds');structure=row.get('ticket_structure');status=row.get('reported_status')
    exportable=bool(legs and valid_price(total) and structure in ('single','express'))
    fields=sorted(set(flags)|{f'leg_{l["leg_index"]}_{f}' for l in legs for f in l['review_needed_fields']})
    if not exportable:fields=sorted(set(fields)|{'coupon_layout_unresolved'})
    # Invalid peer/media never receives an authoritative source link.
    source_ok=row.get('source_peer_id')==PEER and bool(digest)
    record={'source_chat_id':PEER if source_ok else None,'source_peer_id':PEER if source_ok else None,'source_message_id':pid,'position_index':1,'source_message_url':f'https://t.me/D0DEP_BET/{pid}' if source_ok else None,'source_post_date':row.get('source_post_date'),'source_label':'@D0DEP_BET','channel_rule_profile':'dodep_bet','record_type':'bookmaker_slip' if exportable else 'unresolved_dodep_layout','ticket_number':row.get('ticket_number'),'ticket_structure':structure,'total_odds':total,'reported_status':status,'legs':legs,'reviewed':False,'layout_candidate_only':True,'layout_method':METHOD,'review_needed':bool(fields),'review_needed_fields':fields,'exclude_from_bet_output':not exportable,'training':{'source':METHOD},'media_sha256':[digest] if digest else [],'source_text_sha256':row.get('source_text_sha256'),'embedded_ticket_links':row.get('embedded_ticket_links',[]),'report_lines_unlinked':row.get('report_lines_unlinked',[]),'layout_flags':flags,'evidence':{}}
    if total is not None:record['evidence']['total_odds']={'source':METHOD,'raw':total,'media_sha':digest,'price_evidence':row['price_rows'][-1],'footer_confirmed':row.get('footer_confirmed')}
    if status:record['evidence']['reported_status']={'source':row.get('status_source'),'raw':status,'media_sha':digest}
    return record


def render_layout_txt(rows):
    def price(value):
        return format(Decimal(value).quantize(Decimal('0.01'),rounding=ROUND_HALF_UP),'f').rstrip('0').rstrip('.') if valid_price(value) else 'кэф не подтверждён'
    lines=['Додеп BET — автоматическое распознавание; кандидаты до технической приёмки. Не для TRACK.']
    for row in rows:
        link=f'https://t.me/D0DEP_BET/{row["source_message_id"]}' if row.get('source_peer_id')==PEER else f'ID {row["source_message_id"]} (источник не подтверждён)'
        lines.append(f'\n{link} | {str(row.get("ticket_structure") or "не определено").upper()} | купон {row.get("ticket_number") or "не виден"} | {price(row.get("total_odds"))} | {row.get("reported_status") or "Расчет для чата телега"}')
        for leg in row.get('legs',[]):
            lines.append(f'  {leg["leg_index"]}. {leg.get("event") or "событие не подтверждено"} — {leg.get("selection") or "рынок не подтверждён"} | {price(leg.get("odds"))} | {leg.get("reported_status") or "статус не подтверждён"}')
        if row.get('flags'):lines.append('  Проверка: '+', '.join(row['flags']))
    return '\n'.join(lines)+'\n'
