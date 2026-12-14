import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import digest
import browsing


class BrowsingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.sender = Mock(return_value={'message_id': 42})
        self.bot = SimpleNamespace(ROOT=self.root, api=self.sender, formatted=lambda s:s)
        self.config = dict(token='fake',chat_id=123)
        jobs = [dict(company='Company',role='Senior React '+str(i),location='Warsaw',url='https://example.com/'+str(i)) for i in range(7)]
        digest.ingest(self.root,dict(id='jobs',checked_at='2026-11-03T20:00:00+01:00',jobs=jobs))
        with digest.connect(self.root) as db:
            self.rows = db.execute('SELECT * FROM vacancies ORDER BY url').fetchall()

    def tearDown(self):
        self.tmp.cleanup()

    def test_ten_rows_one_notification_and_in_place_navigation(self):
        now=dt.datetime(2026,11,3,20,tzinfo=digest.ZONE)
        digest.send_pending(self.bot,self.config,now)
        self.assertEqual(self.sender.call_count,1)
        self.assertIn('7',self.sender.call_args.kwargs['text'])
        action=self.sender.call_args.kwargs['reply_markup']['inline_keyboard'][0][0]['callback_data']
        browsing.callback(self.bot,self.config,self.sender,action,42)
        self.assertEqual(self.sender.call_args.args[1],'editMessageText')
        self.assertIn('1 из 7',self.sender.call_args.kwargs['text'])
        cid=action.split(':')[2]
        browsing.callback(self.bot,self.config,self.sender,'browse:open:'+cid+':1',42)
        self.assertIn('2 из 7',self.sender.call_args.kwargs['text'])
        sends=[call for call in self.sender.call_args_list if call.args[1]=='sendMessage']
        self.assertEqual(len(sends),1)

    def test_manual_publish_opens_card_and_keeps_remaining_unseen(self):
        cid = browsing.publish(self.bot, self.config, self.sender, self.rows[:2], open_card=True)
        self.assertEqual(self.sender.call_count, 1)
        self.assertIn('📑 Вакансия 1 из 2', self.sender.call_args.kwargs['text'])
        self.assertEqual(self.sender.call_args.kwargs['reply_markup']['inline_keyboard'][0][0]['url'], 'https://example.com/0')
        saved = browsing.rows(self.root, cid)
        self.assertIsNotNone(saved[0]['viewed_at'])
        self.assertIsNone(saved[1]['viewed_at'])
        self.assertTrue(all(row['sent_at'] for row in saved))

    def test_unseen_sort_uses_publication_date_unknown_last_and_is_per_account(self):
        with digest.connect(self.root) as db:
            for row, date in zip(self.rows, ['2026-12-10', None, '2026-12-12T10:00:00Z', 'invalid', '2026-12-11T12:00:00+02:00']):
                job = json.loads(row['data'])
                job['published_at'] = date
                db.execute('UPDATE vacancies SET data=? WHERE id=?', (json.dumps(job), row['id']))
            entries = db.execute('SELECT * FROM vacancies').fetchall()
        newest = browsing.sort_unseen(self.root, entries)
        self.assertEqual([r['id'] for r in newest[:3]], [self.rows[2]['id'], self.rows[4]['id'], self.rows[0]['id']])
        oldest = browsing.sort_unseen(self.root, entries, 'oldest')
        self.assertEqual([r['id'] for r in oldest[:3]], [self.rows[0]['id'], self.rows[4]['id'], self.rows[2]['id']])
        self.assertEqual(browsing.unseen_order(self.root), 'oldest')
        (self.root / 'another-account').mkdir()
        self.assertEqual(browsing.unseen_order(self.root / 'another-account'), 'newest')
        browsing.unseen(self.bot, self.config, self.sender)
        self.assertIn('Senior React 0', self.sender.call_args.kwargs['text'])
        buttons = self.sender.call_args.kwargs['reply_markup']['inline_keyboard']
        self.assertTrue(any(b.get('callback_data') == 'unseen:sort:newest' for row in buttons for b in row))

    def test_mark_advances_with_one_edit_and_persists(self):
        cid=browsing.publish(self.bot,self.config,self.sender,self.rows[:2])
        self.sender.reset_mock()
        browsing.callback(self.bot,self.config,self.sender,'browse:mark:'+cid+':0:applied',42)
        self.assertEqual(self.sender.call_count,1)
        self.assertEqual(self.sender.call_args.args[1],'editMessageText')
        self.assertIn('2 из 2',self.sender.call_args.kwargs['text'])
        self.assertIn('Откликнуто',self.sender.call_args.kwargs['text'])
        browsing.callback(self.bot,self.config,self.sender,'browse:mark:'+cid+':1:declined',42)
        self.assertIn('Подборка разобрана',self.sender.call_args.kwargs['text'])
        self.assertEqual([row['decision'] for row in browsing.rows(self.root,cid)],['applied','declined'])

    def test_append_five_keeps_collection_and_old_decisions(self):
        cid=browsing.publish(self.bot,self.config,self.sender,self.rows[:2])
        digest.set_decision(self.root,self.rows[0]['id'],'declined')
        self.sender.reset_mock()
        browsing.publish(self.bot,self.config,self.sender,self.rows[2:],42,collection_id=cid)
        self.assertEqual(self.sender.call_count,1)
        self.assertEqual(self.sender.call_args.args[1],'editMessageText')
        self.assertEqual(len(browsing.rows(self.root,cid)),7)
        self.assertEqual(browsing.rows(self.root,cid)[0]['decision'],'declined')
        action=self.sender.call_args.kwargs['reply_markup']['inline_keyboard'][0][0]['callback_data']
        self.assertTrue(action.endswith(':2'))

    def test_manual_more_edits_same_message_without_card_spam(self):
        with patch('collector.tick',return_value=[]):
            digest.more(self.bot,self.config,self.sender,message_id=42)
            self.assertTrue(digest.MORE_LOCK.acquire(timeout=3))
            digest.MORE_LOCK.release()
        self.assertEqual([c.args[1] for c in self.sender.call_args_list],['editMessageText','editMessageText'])
        self.assertIn('5',self.sender.call_args.kwargs['text'])
        with digest.connect(self.root) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM vacancies WHERE sent_at IS NOT NULL').fetchone()[0],5)

    def test_notification_does_not_count_as_view_and_unseen_advances(self):
        browsing.publish(self.bot,self.config,self.sender,self.rows)
        with digest.connect(self.root) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM vacancies WHERE viewed_at IS NOT NULL').fetchone()[0],0)
        browsing.unseen(self.bot,self.config,self.sender,42)
        first=self.sender.call_args.kwargs['text']
        browsing.unseen(self.bot,self.config,self.sender,42)
        self.assertNotEqual(first,self.sender.call_args.kwargs['text'])
        with digest.connect(self.root) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM vacancies WHERE viewed_at IS NOT NULL').fetchone()[0],2)

    def test_failed_card_is_still_unseen(self):
        self.sender.side_effect=OSError('offline')
        with self.assertRaises(OSError):
            browsing.unseen(self.bot,self.config,self.sender,42)
        with digest.connect(self.root) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM vacancies WHERE viewed_at IS NOT NULL').fetchone()[0],0)

    def test_metrics_import_failure_does_not_break_card(self):
        import builtins
        real_import=builtins.__import__
        def unavailable(name,*args,**kwargs):
            if name=='application_docs': raise OSError('unavailable module')
            return real_import(name,*args,**kwargs)
        with patch('builtins.__import__',side_effect=unavailable):
            browsing.unseen(self.bot,self.config,self.sender,42)
        self.assertIn('ATS-ориентир временно недоступен',self.sender.call_args.kwargs['text'])
