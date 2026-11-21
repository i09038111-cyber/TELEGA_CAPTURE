#!/usr/bin/env python3
"""Apply human OCR edits and attach reviewed transcripts without losing source OCR.

Saved user corrections become the active text and retain the previous OCR as
original_text. Parser-generated transcripts are stored separately as
reviewed_text; they never replace OCR input.
"""
import argparse, json, re
from collections import defaultdict
from pathlib import Path

ALLOWED_STATUS = {'✅','🟩','♻️','🚫','❌','❎'}

def read_jsonl(path):
    return [json.loads(line) for line in Path(path).read_text(encoding='utf-8').splitlines() if line.strip()]

def clean(value):
    if value is None:
        return ''
    return re.sub(r'\s+', ' ', str(value)).strip()

def first_date(value):
    m = re.search(r'(?<!\d)(\d{2}\.\d{2}\.\d{4})(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?', value or '')
    return m.group(1) if m else ''

def transcript(record):
    legs = record.get('legs') or []
    if not legs:
        return None
    lines = []
    is_multi = len(legs) > 1 and record.get('record_type') == 'bookmaker_slip'
    if is_multi:
        lines.append('Экспресс')
        if record.get('total_odds'):
            lines.append(f"Общий коэффициент {clean(record['total_odds'])}")
    for leg in legs:
        event = clean(leg.get('event'))
        if event:
            lines.append(event)
        comp = clean(leg.get('competition'))
        if comp:
            lines.append(comp)
        market = clean(leg.get('market'))
        selection = clean(leg.get('selection'))
        if market and selection and market != selection:
            lines.append(selection if selection.casefold().startswith(market.casefold()) else f'{market}: {selection}')
        elif market or selection:
            lines.append(market or selection)
        odds = clean(leg.get('odds'))
        if odds:
            lines.append(f'Коэффициент {odds}')
        marker = clean(leg.get('reported_status_marker') or record.get('reported_status_marker'))
        if marker in ALLOWED_STATUS:
            lines.append(marker)
        date = first_date(clean(leg.get('event_time_raw')))
        if date:
            lines.append(f'Дата матча {date}')
    stake = clean(record.get('stake')) or next((clean(leg.get('stake')) for leg in legs if leg.get('stake')), '')
    if stake:
        lines.append(f'Сумма ставки {stake} ₽')
    payout = clean(record.get('possible_payout'))
    if payout:
        lines.append(f'Возможный выигрыш {payout} ₽')
    if is_multi and len(legs) > 1:
        chunks = ['Экспресс']
        if record.get('total_odds'):
            chunks.append(f"Общий коэффициент {clean(record['total_odds'])}")
        if stake:
            chunks.append(f'Сумма ставки {stake} ₽')
        chunks.append('')
        for leg in legs:
            event = clean(leg.get('event'))
            if event: chunks.append(event)
            market, selection = clean(leg.get('market')), clean(leg.get('selection'))
            if market and selection and market != selection:
                chunks.append(selection if selection.casefold().startswith(market.casefold()) else f'{market}: {selection}')
            elif market or selection:
                chunks.append(market or selection)
            odds = clean(leg.get('odds'))
            if odds: chunks.append(f'Коэффициент {odds}')
            chunks.append('')
        lines = chunks
        if payout: lines.append(f'Возможный выигрыш {payout} ₽')
    # Normalize accidental repeated blank lines while preserving leg separation.
    return re.sub(r'\n{3,}', '\n\n', '\n'.join(lines)).strip()

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--ocr',required=True)
    ap.add_argument('--parsed',required=True)
    ap.add_argument('--corrections',required=True)
    ap.add_argument('--output',required=True)
    a=ap.parse_args()
    ocr=read_jsonl(a.ocr); parsed=read_jsonl(a.parsed)
    corrections=json.loads(Path(a.corrections).read_text(encoding='utf-8')).get('corrections',{})
    by_sha=defaultdict(list)
    for record in parsed:
        shas=set()
        for leg in record.get('legs') or []:
            for evidence in (leg.get('evidence') or {}).values():
                if evidence and evidence.get('media_sha'): shas.add(evidence['media_sha'])
        for evidence in (record.get('evidence') or {}).values():
            if evidence and evidence.get('media_sha'): shas.add(evidence['media_sha'])
        for item in record.get('ocr') or []:
            if item.get('media_sha'): shas.add(item['media_sha'])
        for sha in shas: by_sha[sha].append(record)
    changed=0; exact=0; generated=0; preserved=0; ambiguous=[]
    out=[]
    for item in ocr:
        sha=item.get('media_sha')
        text=item.get('text','')
        if sha in corrections:
            correction=corrections[sha]
            if text and text != correction:
                item.setdefault('original_text', text)
            item['text']=correction
            item['engine']='human_correction'
            item['version']='saved-user-edit'
            exact+=1; changed+=1
        elif len(by_sha.get(sha,[]))==1:
            new=transcript(by_sha[sha][0])
            if new:
                item['reviewed_text']=new
                item['reviewed_text_engine']='assistant_review'
                item['reviewed_text_version']='reviewed-fields-v1'
                generated+=1; changed+=1
            else: preserved+=1
        elif len(by_sha.get(sha,[]))>1:
            ambiguous.append(sha); preserved+=1
        else:
            preserved+=1
        out.append(item)
    Path(a.output).write_text(''.join(json.dumps(x,ensure_ascii=False,separators=(',',':'))+'\n' for x in out),encoding='utf-8')
    print(json.dumps({'ocr_rows':len(ocr),'parsed_records':len(parsed),'user_edits_kept_verbatim':exact,'transcripts_regenerated_from_reviewed_fields':generated,'unmapped_or_ambiguous_preserved':preserved,'ambiguous_sha_count':len(ambiguous),'output':a.output},ensure_ascii=False))
if __name__=='__main__': main()
