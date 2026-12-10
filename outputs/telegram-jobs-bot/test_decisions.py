import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import digest


class DecisionsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.job = dict(company='Example', role='Senior Frontend', location='Warsaw', salary='25000 PLN', url='https://example.com/job')
        digest.ingest(self.root,dict(id='batch',checked_at='2026-11-03T20:00:00+01:00',jobs=[self.job]))
        with digest.connect(self.root) as db:
            self.jid = db.execute('SELECT id FROM vacancies').fetchone()[0]
        self.bot = SimpleNamespace(ROOT=self.root, formatted=lambda s:s)
        self.config = dict(token='fake',chat_id=123)
        self.sender = Mock(return_value=dict(message_id=9))

    def tearDown(self):
        self.tmp.cleanup()

    def test_mark_persist_compact_edit_and_full_history(self):
        action='feed:mark:'+self.jid+':applied'
        digest.mark(self.bot,self.config,self.sender,action,9)
        self.assertEqual(self.sender.call_args.args[1],'editMessageText')
        self.assertIn('Откликнуто',self.sender.call_args.kwargs['text'])
        self.assertNotIn('25000',self.sender.call_args.kwargs['text'])
        digest.mark(self.bot,self.config,self.sender,action,9)
        with digest.connect(self.root) as db:
            row=db.execute('SELECT * FROM vacancies').fetchone()
            self.assertEqual(row['decision'],'applied')
            self.assertIsNotNone(row['sent_at'])
            self.assertEqual(json.loads(row['data'])['salary'],'25000 PLN')
            self.assertEqual(db.execute('SELECT count(*) FROM vacancy_events').fetchone()[0],1)
        digest.show(self.bot,self.config,self.sender,'feed:job:'+self.jid)
        self.assertIn('25000',self.sender.call_args.kwargs['text'])
        self.assertIn('Откликнулся',self.sender.call_args.kwargs['text'])
        digest.show(self.bot,self.config,self.sender,'feed:filter:all:0')
        self.assertIn('25000',self.sender.call_args.kwargs['text'])
        self.assertIn('Откликнулся',self.sender.call_args.kwargs['text'])

    def test_decline_and_correction(self):
        digest.mark(self.bot,self.config,self.sender,'feed:mark:'+self.jid+':declined',9)
        self.assertIn('отклонена',self.sender.call_args.kwargs['text'])
        self.assertEqual(digest.recent_rows(self.root,None),[])
        digest.mark(self.bot,self.config,self.sender,'feed:mark:'+self.jid+':new',9)
        with digest.connect(self.root) as db:
            row=db.execute('SELECT * FROM vacancies').fetchone()
            self.assertEqual(row['decision'],'new')
            # Removing a mark never re-sends an already shown job.
            self.assertIsNotNone(row['sent_at'])
        self.assertFalse((self.root/'exchange/answers').exists())

    def test_unknown_decision_leaves_database_unchanged(self):
        with self.assertRaises(ValueError):
            digest.mark(self.bot,self.config,self.sender,'feed:mark:'+self.jid+':submitted',9)
        with digest.connect(self.root) as db:
            self.assertEqual(db.execute('SELECT decision FROM vacancies').fetchone()[0],'new')
