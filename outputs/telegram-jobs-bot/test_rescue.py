import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import digest
import rescue


class RescueTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)
        self.bot=SimpleNamespace(ROOT=self.root,OUTBOX=self.root/'work/telegram-outbox',formatted=lambda s:s)
        self.config=dict(token='secret-should-never-be-in-report',chat_id=123)
        self.sender=Mock(return_value={'message_id':9})

    def tearDown(self):
        self.tmp.cleanup()

    def test_report_without_secret_and_restart_confirmation(self):
        rescue.record(self.root,'test',ValueError(self.config['token']))
        rescue.check(self.bot,self.config,self.sender)
        files=list((self.root/'work/service-diagnostics').glob('*.json'))
        self.assertEqual(len(files),1)
        self.assertNotIn(self.config['token'],files[0].read_text())
        self.assertEqual(json.loads(files[0].read_text())['database'],'ok')
        rescue.restart(self.bot,self.config,self.sender,9)
        self.assertTrue((self.root/'.reload-request').exists())
        rescue.restarted(self.bot,self.config,self.sender)
        self.assertFalse((self.root/'.restart-notify').exists())
        self.assertIn('перезапущен',self.sender.call_args.kwargs['text'])

    def test_history_card_has_next_and_previous_in_same_panel(self):
        jobs=[dict(company='Accenture',role='React '+str(i),location='Warsaw',url='https://example.com/'+str(i)) for i in range(3)]
        digest.ingest(self.root,dict(id='test',checked_at='2026-11-03T20:00:00+01:00',jobs=jobs))
        with digest.connect(self.root) as db:
            rows=db.execute('SELECT * FROM vacancies ORDER BY first_seen DESC,id').fetchall()
        digest.show(self.bot,self.config,self.sender,'feed:job:'+rows[1]['id'],9)
        self.assertEqual(self.sender.call_args.args[1],'editMessageText')
        text=self.sender.call_args.kwargs['text']
        self.assertIn('2 из 3',text)
        buttons=[b['text'] for row in self.sender.call_args.kwargs['reply_markup']['inline_keyboard'] for b in row]
        self.assertIn('← Назад',buttons)
        self.assertIn('Далее →',buttons)
