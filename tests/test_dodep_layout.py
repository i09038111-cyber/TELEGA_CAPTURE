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

    def test_archived_market_correction_requires_unique_event_and_agreement(self):
        event='Команда А – Команда Б'; price={'value':'1.42'}
        primary='Команда А - Команда Б.\n> 2.5 1.42'
        alternate='Команда А - Команда Б\n> 2.5\n1.42'
        for bad in ('>.2.5','> 25'):
            e,s,f,ev=m.reconcile_source_fields(event+' £',bad,[],primary,[alternate],True,dict(price))
            self.assertEqual((e,s),(event,'> 2.5')); self.assertTrue(ev)
        for raw,alts in ((primary,[]),(primary,[alternate.replace('2.5','25')]),
                         (primary.replace('Команда Б','Другая Б'),[alternate]),
                         (primary+'\nСегодня, 15:00\n'+primary,[alternate])):
            self.assertEqual(m.reconcile_source_fields(event,'> 25',[],raw,alts,True,dict(price))[1],'> 25')
        self.assertEqual(m.reconcile_source_fields(event,'< 25',[],primary,[alternate],True,dict(price))[1],'< 25')
        self.assertEqual(m.reconcile_source_fields(event,'> 2.5',[],primary.replace('2.5','25'),[alternate.replace('2.5','25')],True,dict(price))[1],'> 2.5')
        self.assertEqual(m.reconcile_source_fields(event,'> 25.0',[],primary.replace('2.5','2.50'),[alternate.replace('2.5','2.50')],True,dict(price))[1],'> 25.0')
        full='Команда А - Команда Б\nПоб 2 (осн. время)'
        self.assertEqual(m.reconcile_source_fields(event,'Поб 2 (осн. время) -',[],full,[full],True,dict(price))[1],'Поб 2 (осн. время)')

    def test_price_conflict_requires_strong_model_and_same_event_market_line(self):
        e='Команда А – Команда Б'; market='Команда А > 0.5'
        raw='Команда А - Команда Б\nКоманда А > 0.5 1.57'
        p={'value':None,'learned_candidate':'1.57','flags':['odds_conflict_or_unreadable'],
           'digit_distances':[{'distance':.02,'margin':.15}]*4}
        good=deepcopy(p)
        m.reconcile_source_fields(e,market,[],raw,[],True,good)
        self.assertEqual(good['value'],'1.57');self.assertIn('archived_ocr_confirmation',good)
        for text in (raw.replace('1.57','1.97'),raw.replace('Команда Б','Другая Б'),
                     raw.replace('0.5','1.5'),raw+'\nКоманда А > 0.5 1.97',
                     raw.replace(' 1.57','\n1.57')):
            bad=deepcopy(p);m.reconcile_source_fields(e,market,[],text,[],True,bad);self.assertIsNone(bad['value'])
        bad=deepcopy(p);bad['digit_distances'][0]={'distance':.02,'margin':.08}
        m.reconcile_source_fields(e,market,[],raw,[],True,bad);self.assertIsNone(bad['value'])

    def test_age_shape_and_distinct_geometry(self):
        # Synthetic black U-shaped glyph followed by two digit-shaped glyphs.
        def token(u=True):
            im=Image.new('L',(90,40),255);d=ImageDraw.Draw(im)
            if u:
                d.rectangle((3,4,7,27),fill=0);d.rectangle((23,4,27,27),fill=0)
                d.rectangle((5,26,25,32),fill=0);d.rectangle((8,31,22,35),fill=0)
            else:
                d.line((4,25,18,4,18,35),fill=0,width=5);d.line((3,25,27,25),fill=0,width=5)
            d.rectangle((37,4,41,35),fill=0);d.rectangle((55,4,73,35),outline=0,width=4)
            return im
        self.assertTrue(m._age_u_shape(token()));self.assertFalse(m._age_u_shape(token(False)))
        crop=Image.new('L',(320,70),255);crop.paste(token(),(10,10));crop.paste(token(),(180,10))
        def row(text,x,w):return {'text':text,'left':str(x),'top':'10','width':str(w),'height':'40','block_num':'1','par_num':'1','line_num':'1'}
        words=[row('U19',10,90),row('-',130,15),row('119',180,90)]
        def fake(images,**kw):return [words for _ in images] if kw.get('tsv') else ['119']*len(images)
        out=m.reread_age_tokens([(0,0,crop,'A 119 – B 419')],fake,'tesseract')[(0,0)]
        self.assertEqual({v['original'] for v in out},{'119','419'})
        self.assertEqual(len({tuple(v['body_crop_box']) for v in out}),2)
        crop.paste(token(False),(180,10))
        out=m.reread_age_tokens([(0,0,crop,'A 119 – B 419')],fake,'tesseract')[(0,0)]
        self.assertEqual([v['original'] for v in out],['119'])

    def test_age_event_line_fallback_requires_two_unique_aligned_reads(self):
        crop=Image.new('L',(400,90),255)
        d=ImageDraw.Draw(crop)
        d.rectangle((15,20,280,32),fill=0)
        jobs=[(0,0,crop,'Команда А 119 – Команда Б 419')]
        corrected='Команда А U19 - Команда Б U19'
        def fake(images,**kw):
            self.assertEqual(kw['psm'],7)
            return [corrected]*len(images)
        out=m.reread_age_event_lines(jobs,{},fake,'tesseract')[(0,0)]
        self.assertEqual([(v['original'],v['observed'],v['token_position']) for v in out],
                         [('119','U19',0),('419','U19',1)])
        self.assertEqual(out[0]['source'],'localized_event_line_two_preparations')
        for bad in ('Команда А U19 - Другая Б U19','Команда А U18 - Команда Б U19',
                    'Команда А 119 - Команда Б 419'):
            self.assertEqual(m.reread_age_event_lines(jobs,{},lambda images,**kw:[bad]*len(images),'tesseract'),{})
        calls=[]
        def disagree(images,**kw):
            calls.append(1)
            return [corrected if len(calls)==1 else 'Команда А 119 - Команда Б U19']*len(images)
        self.assertEqual(m.reread_age_event_lines(jobs,{},disagree,'tesseract'),{})
        d.rectangle((15,55,280,67),fill=0)
        self.assertEqual(m.reread_age_event_lines(jobs,{},fake,'tesseract'),{})
        resolved={(0,0):[{'original':'119','observed':'U19'},{'original':'419','observed':'U19'}]}
        def no_ocr(images,**kw):self.fail('resolved tokens must not be reread')
        self.assertEqual(m.reread_age_event_lines(jobs,resolved,no_ocr,'tesseract'),resolved)

    def test_age_prefix_consensus_replays_noisy_ocr(self):
        # Synthetic team names; replay the observed token-level OCR failure modes.
        crop=Image.new('L',(1000,232),255)
        def line(words,block='1'):
            return [dict(text=word,left=str(x),top='94',width=str(w),height='22',
                         block_num=block,par_num='1',line_num='2',conf='70')
                    for word,x,w in words]
        primary1=line([('Альфа',12,97),('U19',208,59),('-',280,15),('Бета',309,173),('419',497,59)])
        primary2=line([('Гамма',12,121),('119',282,59),('-',354,15),('Дельта',381,201),('419',596,59)])
        alt1=line([('Alpha',12,97),('U19',208,59),('-',280,15),('Beta',309,173),('U19',497,59)],'2')
        alt2=line([('Gamma',12,121),('U1l9',282,59),('-',354,15),('Delta',381,201),('U19',596,59)],'2')
        jobs=[(0,0,crop,'Альфа U19 – Бета 419'),(1,0,crop,'Гамма 119 – Дельта 419')]
        calls=[]
        def fake(images,**kw):
            calls.append((kw['language'],kw['psm'],len(images)))
            if kw.get('tsv'):
                return [alt1,alt2] if kw['language']=='eng' else [primary1,primary2]
            return ['UleQ','UlQ','UlQ']
        out=m.reread_age_tokens(jobs,fake,'tesseract')
        self.assertEqual([(v['original'],v['observed']) for v in out[(0,0)]],[('419','U19')])
        self.assertEqual([(v['original'],v['observed']) for v in out[(1,0)]],[('119','U19'),('419','U19')])
        self.assertTrue(all(v['source']=='same_geometry_age_prefix_consensus' for vs in out.values() for v in vs))
        self.assertEqual(len({tuple(v['word_box_xywh']) for vs in out.values() for v in vs}),3)
        self.assertEqual(calls,[('rus+eng',6,2),('eng',7,3),('eng',11,2)])
        for raw,eng,isolated in [('119','U18','UlQ'),('119','U1l8','UlQ'),
                                 ('119','U1l9','U99'),('119','U19','419'),
                                 ('419','Ull9','UlQ'),('119','U1ll9','UlQ')]:
            self.assertFalse(m._age_prefix_evidence(raw,eng,isolated))
        shifted=deepcopy(alt2);shifted[-1]['left']='597'
        self.assertIsNone(m._age_same_geometry_line(shifted,primary2))
        duplicate=deepcopy(alt2)
        for w in duplicate:w['block_num']='3'
        self.assertIsNone(m._age_same_geometry_line(alt2+duplicate,primary2))
        self.assertIsNone(m._age_exact_event_line(primary2,'Гамма 119 – Другая 419'))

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
