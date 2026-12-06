"""Synthetic unit tests for learned layout; no private posts or network."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from hashlib import sha256
import builtins
import json
import runpy
import sys
import unittest
from unittest.mock import patch
from PIL import Image,ImageDraw

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))
sys.path.insert(0,str(ROOT/'scripts'))
from telega_capture import dodep_layout as m
from telega_capture.dodep_digit_model import PROTOTYPES,SUPPORT


def digit_image(value,dark=True):
    """Synthetic composition of aggregate shapes, not a training photograph."""
    bg=38 if dark else 255;fg=235 if dark else 25
    im=Image.new('RGB',(len(value)*22,24),(bg,)*3);x=0
    for ch in value:
        if ch=='.':ImageDraw.Draw(im).ellipse((x+1,19,x+5,23),fill=(fg,)*3);x+=9;continue
        vec=next((v for t,d,v in PROTOTYPES if t==dark and d==ch),None)
        if vec is None:vec=next(v for _,d,v in PROTOTYPES if d==ch)
        mask=Image.frombytes('L',(16,24),vec).point(lambda v:255 if v>=128 else 0)
        glyph=Image.new('RGB',(16,24),(fg,)*3);im.paste(glyph,(x,0),mask);x+=21
    return im.crop((0,0,x,24))


def group(im,*prices):
    return [{'pass':i,'value':value,'box':[0,0,*im.size],'confidence':95.0} for i,value in enumerate(prices)]


class DodepLayoutUnitTests(unittest.TestCase):
    def test_missing_pillow_does_not_break_import_and_layout_fails_closed(self):
        real_import = builtins.__import__
        def without_pillow(name, *args, **kwargs):
            if name == "PIL" or name.startswith("PIL."):
                raise ModuleNotFoundError("No module named 'PIL'")
            return real_import(name, *args, **kwargs)
        with patch("builtins.__import__", side_effect=without_pillow):
            namespace = runpy.run_path(str(ROOT / "src/telega_capture/dodep_layout.py"))
        self.assertEqual(namespace["METHOD"], m.METHOD)
        self.assertIsNone(namespace["Image"])
        self.assertIn("Не для TRACK", namespace["render_layout_txt"]([]))
        with self.assertRaisesRegex(RuntimeError, "DODEP_LAYOUT_DEPENDENCY_MISSING"):
            namespace["read_layouts"]([], Path("."), PROTOTYPES)

    def test_model_has_all_digits_and_aggregate_support(self):
        self.assertEqual(set(d for _,d,_ in PROTOTYPES),set('0123456789'))
        self.assertTrue(all(len(v)==384 for _,_,v in PROTOTYPES))
        self.assertTrue(all(cards>=3 for cards,glyphs in SUPPORT.values()))

    def test_unseen_price_and_precision(self):
        for value in ('1.97','12.345','2.05'):
            with self.subTest(value=value):
                im=digit_image(value)
                result=m.recognize_price(im,group(im,value,value),True,PROTOTYPES)
                self.assertEqual(result['value'],value)

    def test_model_requires_observed_price_and_fails_closed(self):
        im=digit_image('3.05')
        self.assertIsNone(m.recognize_price(im,group(im,'5.05','8.05'),True,PROTOTYPES)['value'])
        self.assertEqual(m.recognize_price(im,group(im,'5.05','3.05'),True,PROTOTYPES)['value'],'3.05')
        blank=Image.new('RGB',(80,24),(38,)*3)
        self.assertIsNone(m.recognize_price(blank,group(blank,'2.10'),True,PROTOTYPES)['value'])

    def test_caption_ladder_scope_and_conflict(self):
        self.assertEqual(m.caption_status('Кэф 2.10❌\n✅ Лесенка\n1000₽ 🔐 2100₽ ✅')[0],'LOSS')
        self.assertEqual(m.caption_status('Уже пора с лесенкой\nДоброй ночи ❌')[0],'LOSS')
        self.assertIsNone(m.caption_status('✅ Лесенка\n1000₽ 🔐 2000₽ ✅')[0])
        self.assertIsNone(m.caption_status('✅ Прогноз дня')[0])
        self.assertIsNone(m.caption_status('2.10✅❌')[0])
        self.assertIn('caption_marker_unqualified',m.caption_status('2.10🔄')[1])

    def test_dark_wrapped_event_market(self):
        event,selection,flags=m.parse_leg_text('Экспресс х 2\n№ 98765432101\nСегодня, 12:00\nКоманда А -\nКоманда Б\nКоманда А\n> 2.5',True)
        self.assertEqual((event,selection,flags),('Команда А – Команда Б','Команда А > 2.5',[]))
        event,selection,flags=m.parse_leg_text('Счет 2:2\nКоманда А - Команда Б\nПобеда с учетом ОТ и\nбуллитов - Команда Б',True)
        self.assertEqual(selection,'Победа с учетом ОТ и буллитов - Команда Б')
        event,selection,flags=m.parse_leg_text('Команда А - Команда Б\nКоманда А победа и инд. тотал >\n2.5 - да',True)
        self.assertEqual(selection,'Команда А победа и инд. тотал > 2.5 - да')

    def test_light_layout_and_period(self):
        self.assertEqual(m.parse_leg_text('Поб 2\nовертайм Команда А - Команда Б\n61:21 СЧЕТ 0:0',False)[:2],('Команда А – Команда Б','Поб 2 (овертайм)'))
        self.assertEqual(m.parse_leg_text('Каждая команда больше 1.5 - нет\nКоманда А - Команда Б\n24.11 17:00',False)[:2],('Команда А – Команда Б','Каждая команда больше 1.5 - нет'))

    def test_comparator_only_from_actual_source_text(self):
        event,selection,flags=m.parse_leg_text('Сегодня, 15:00\nКоманда А - Команда Б\n5.5',True)
        self.assertIsNone(selection)
        r=m.reconcile_full_ocr(event,selection,flags,'Команда А - Команда Б\n> 5.5 1.43\n1000 > 1430 1.43',True,'1.43')
        self.assertEqual(r[:2],('Команда А – Команда Б','> 5.5'))
        r=m.reconcile_full_ocr(event,selection,flags,'Другая А - Другая Б\n> 5.5 1.43',True,'1.43')
        self.assertIsNone(r[1])

    def test_age_no_guess_without_matching_ocr_pixel(self):
        crop=Image.new('L',(1000,100),255)
        jobs=[(0,0,crop,'Команда А U19 – Команда Б 419')]
        row={'text':'419','left':'500','top':'20','width':'40','height':'20'}
        def mock(images,**kwargs):return [[row]] if kwargs.get('tsv') else ['419']
        self.assertEqual(m.reread_age_tokens(jobs,mock,'tesseract'),{})
        def mock2(images,**kwargs):return [[row]] if kwargs.get('tsv') else ['U19']
        self.assertEqual(m.reread_age_tokens(jobs,mock2,'tesseract')[(0,0)][0]['observed'],'U19')
        def dup(images,**kwargs):return [[row,row]] if kwargs.get('tsv') else ['U19']
        self.assertEqual(m.reread_age_tokens(jobs,dup,'tesseract'),{})

    def test_footer_not_market_or_inferred_price(self):
        self.assertFalse(m.footer_confirmed('> 147.5'))
        self.assertFalse(m.footer_confirmed('> 100'))
        self.assertFalse(m.footer_confirmed('1 000',False))
        self.assertTrue(m.footer_confirmed('1 000',True))
        self.assertTrue(m.footer_confirmed('1 000 > 2 345'))
        self.assertTrue(m.footer_confirmed('100032345',False,'Команда А - Команда Б\n1 000 > 2 345 2.345','2.345'))
        self.assertFalse(m.footer_confirmed('100032345',False,'Команда А > 2.5','2.345'))

    def test_peer_media_and_duplicates_fail_closed(self):
        with TemporaryDirectory() as td:
            root=Path(td);image=root/'fixture.png';Image.new('RGB',(400,400),'white').save(image)
            post={'source_peer_id':m.PEER,'source_message_id':991001,'attachments':[{'filename':image.name,'sha256':sha256(image.read_bytes()).hexdigest(),'mime':'image/png'}]}
            bad=deepcopy(post);bad['source_peer_id']=-1000000000000
            bad2=deepcopy(post);bad2['attachments'][0]['sha256']='0'*64
            bad3=deepcopy(post);bad3['attachments'][0]['filename']='../fixture.png'
            def no_images(images,**kwargs):self.assertFalse(images);return []
            for v in (bad,bad2,bad3):
                r=m.read_layouts([v],root,PROTOTYPES,ocr=no_images)[0]
                self.assertTrue(r['review_needed']);self.assertIsNone(r['total_odds']);self.assertTrue(m.as_rebuild_record(r)['exclude_from_bet_output'])
            with self.assertRaises(ValueError):m.read_layouts_batched([post,post],root,PROTOTYPES,ocr=no_images)

    def test_links_do_not_create_extra_positions_or_settle(self):
        rows=[{'source_message_id':991001,'ticket_number':'98765432101','reported_status':None,'flags':[]}, {'source_message_id':991002,'ticket_number':'98765432102','embedded_ticket_numbers':['98765432101'],'flags':[]}]
        out=m.link_candidates(rows)
        self.assertEqual(len(out),2);self.assertEqual(out[1]['embedded_ticket_links'][0]['source_message_id'],991001);self.assertIsNone(out[0]['reported_status'])
        out=m.link_candidates(rows+[{'source_message_id':991003,'ticket_number':'98765432101','flags':[]}])
        self.assertTrue(out[0]['review_needed']);self.assertTrue(out[2]['review_needed']);self.assertEqual(out[1]['embedded_ticket_links'],[])

    def test_unreadable_candidate_kept_in_diagnostics_not_bet(self):
        row={'source_message_id':991001,'method':m.METHOD,'flags':['no_price_rows'],'review_needed':True,'legs':[],'reported_status':None,'total_odds':None}
        record=m.as_rebuild_record(row);self.assertTrue(record['exclude_from_bet_output']);self.assertFalse(record['reviewed']);self.assertTrue(record['layout_candidate_only']);self.assertIsNone(record['source_message_url'])
        self.assertIn('Не для TRACK',m.render_layout_txt([row]))

class DodepLayoutIntegrationTests(unittest.TestCase):
    def test_default_dispatch_retains_candidates_and_blocks_compact_export(self):
        from rebuild_saved_posts import rebuild
        with TemporaryDirectory() as td:
            root=Path(td); inp=root/'saved_posts.json'; out=root/'result.jsonl'
            posts=[{'source_message_id':991001,'source_peer_id':m.PEER,'text':'✅','attachments':[]},
                   {'source_message_id':991002,'source_peer_id':m.PEER,'text':'','attachments':[]}]
            inp.write_text(json.dumps(posts),encoding='utf-8')
            price={'value':'1.565','box':[0,0,20,20]}
            valid={'source_message_id':991001,'source_peer_id':m.PEER,'media_sha256':'a'*64,
                   'method':m.METHOD,'flags':[],'review_needed':False,'reviewed':False,
                   'ticket_number':'98765432101','ticket_structure':'single','total_odds':'1.565',
                   'reported_status':'WIN','status_source':'telegram_caption','price_rows':[price],
                   'footer_confirmed':True,'legs':[{'leg_index':1,'event':'Команда А – Команда Б',
                   'selection':'Поб 1','odds':'1.565','reported_status':'WIN','ocr_text':'synthetic',
                   'price_evidence':price,'flags':[]}]}
            unresolved={'source_message_id':991002,'method':m.METHOD,'flags':['media_identity_mismatch'],
                        'review_needed':True,'reviewed':False,'legs':[],'total_odds':None,'reported_status':None}
            with patch.object(m,'read_layouts_batched',return_value=[valid,unresolved]) as reader:
                stats=rebuild(inp,out,None,None,'-1003975677988')
            reader.assert_called_once()
            self.assertEqual(stats['dodep_layout_candidates'],2)
            self.assertEqual(stats['dodep_bound_records_applied'],0)
            self.assertEqual(stats['dodep_unresolved_source_posts'],1)
            rows=[json.loads(line) for line in out.read_text().splitlines()]
            self.assertEqual(len(rows),1);self.assertEqual(rows[0]['total_odds'],'1.565')
            self.assertTrue(rows[0]['layout_candidate_only']);self.assertFalse(rows[0]['reviewed'])
            self.assertIn('Не для TRACK',(root/'DODEP_LAYOUT_REVIEW.txt').read_text())
            self.assertNotIn('991001',(root/'STATUS_ODDS_SOURCE.txt').read_text())
            coverage=[json.loads(line) for line in (root/'DODEP_COVERAGE.jsonl').read_text().splitlines()]
            self.assertEqual([r['state'] for r in coverage],['EXPORTED','UNRESOLVED_NOT_EXPORTED'])

if __name__=='__main__':unittest.main()
