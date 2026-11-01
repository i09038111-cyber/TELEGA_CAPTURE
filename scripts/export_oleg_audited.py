#!/usr/bin/env python3
"""Export Oleg Solovyev's audited tickets without counting express legs as bets."""
import argparse
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re


def load(path):
    return [json.loads(line) for line in Path(path).read_text(encoding='utf-8').splitlines() if line.strip()]


def image_for(leg, record):
    for value in (leg.get('evidence') or {}).values():
        if isinstance(value, dict) and value.get('media_sha'):
            return value['media_sha']
    images = record.get('source_images') or []
    return images[0].get('media_sha', 'не привязано') if images else 'не привязано'


def status(value):
    return value if value in {'WIN', 'LOSS', 'REFUND'} else 'не указан'


def express_audit_fields(record):
    """Keep displayed coupon odds, computed leg product, and explicit bonus distinct."""
    product = Decimal('1')
    odds_found = 0
    for leg in record.get('legs') or []:
        value = leg.get('odds')
        if not value:
            return None, None
        try:
            product *= Decimal(str(value).replace(',', '.'))
        except InvalidOperation:
            return None, None
        odds_found += 1
    if not odds_found:
        return None, None

    source_text = '\n'.join(
        str(image.get('ocr_text') or '') for image in record.get('source_images') or []
    )
    bonus = re.search(r'(?i)экспресс\s+бонус\s*[:：-]?\s*(\d+[.,]\d+)', source_text)
    if not bonus:
        # OCR sometimes emits coupon labels as a column followed by a separate
        # column of values (e.g. "Express bonus / Total coefficient / Stake / 1.03 / ...").
        label = re.search(r'(?i)экспресс\s+бонус', source_text)
        if label:
            following_values = re.findall(r'\d+[.,]\d+', source_text[label.end():label.end() + 240])
            if following_values:
                return_value = following_values[0].replace(',', '.')
                try:
                    candidate = Decimal(return_value)
                except InvalidOperation:
                    candidate = Decimal('0')
                if candidate > 1:
                    bonus_value = return_value
                else:
                    bonus_value = None
            else:
                bonus_value = None
        else:
            bonus_value = None
    else:
        bonus_value = bonus.group(1).replace(',', '.')
    product_text = format(product.normalize(), 'f')
    return product_text, bonus_value


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--input', required=True)
    ap.add_argument('--output', required=True)
    args = ap.parse_args()
    records = load(args.input)
    bets = [r for r in records if r.get('legs') and r.get('record_type') not in {'recap', 'outcome_recap'}]
    singles = sum(len(r['legs']) if r.get('ticket_structure') == 'independent_singles'
                  else (1 if r.get('ticket_structure') == 'single' else 0) for r in bets)
    expresses = sum(r.get('ticket_structure') == 'express' for r in bets)
    legs_count = sum(len(r['legs']) for r in bets)
    out = [
        'Олег Соловьёв — сверенная выгрузка исходного архива @solovyev_project',
        f"{len(bets)} постов с купонами / {singles} одиночных ставок / {expresses} экспрессов / {legs_count} плеч",
        'Сумма возможного выигрыша не включена.',
        'Суммы указаны только у самостоятельных купонов; плечи экспрессов не считаются отдельными ставками.',
        'Источник-архив: сохранённые посты и изображения до ID 115626.',
        ''
    ]
    for rec in bets:
        mid = rec['source_message_id']
        url = rec.get('source_message_url', f'https://t.me/solovyev_project/{mid}')
        legs = rec['legs']
        structure = rec.get('ticket_structure')
        if structure == 'express':
            states = [status(l.get('reported_status')) for l in legs]
            unique = set(states)
            parent_status = (states[0] if len(unique) == 1 else
                             'смешанные статусы плеч: ' + ', '.join(f'{s} × {states.count(s)}' for s in sorted(unique)))
            out.append(f"{mid} | ЭКСПРЕСС | {url} | общий кф {rec.get('total_odds') or 'не указан'} | ставка {rec.get('stake') or 'не указана'} ₽ | статус купона: {parent_status}")
            product, bonus = express_audit_fields(rec)
            if product is not None:
                out.append(f"  произведение кф плеч (вычислено): {product}")
            if bonus is not None:
                out.append(f"  бонус купона (явно указан в скриншоте): ×{bonus}")
            for i, leg in enumerate(legs, 1):
                out.append(f"  плечо {i} | {leg.get('event') or 'матч не указан'} | {leg.get('selection') or leg.get('market') or 'исход не указан'} | кф {leg.get('odds') or 'не указан'} | статус {status(leg.get('reported_status'))} | изображение {image_for(leg, rec)}")
        elif structure in {'single', 'independent_singles'}:
            for i, leg in enumerate(legs, 1):
                suffix = f'/{i}' if structure == 'independent_singles' or len(legs) > 1 else ''
                out.append(f"{mid}{suffix} | {url} | {leg.get('event') or 'матч не указан'} | {leg.get('selection') or leg.get('market') or 'исход не указан'} | кф {leg.get('odds') or 'не указан'} | ставка {leg.get('stake') or rec.get('stake') or 'не указана'} ₽ | статус {status(leg.get('reported_status'))} | изображение {image_for(leg, rec)}")
        else:
            out.append(f"{mid} | ТИП КУПОНА НЕ УСТАНОВЛЕН | {url}")
            for i, leg in enumerate(legs, 1):
                out.append(f"  позиция {i} | {leg.get('event') or 'матч не указан'} | {leg.get('selection') or leg.get('market') or 'исход не указан'} | кф {leg.get('odds') or 'не указан'} | ставка {leg.get('stake') or 'не указана'} ₽ | статус {status(leg.get('reported_status'))} | изображение {image_for(leg, rec)}")
    Path(args.output).write_text('\n'.join(out) + '\n', encoding='utf-8')
    print(json.dumps({'posts': len(bets), 'singles': singles, 'expresses': expresses,
                      'legs': legs_count, 'unresolved_posts': [r['source_message_id'] for r in bets if r.get('review_needed')],
                      'output': args.output}, ensure_ascii=False))

if __name__ == '__main__':
    main()
