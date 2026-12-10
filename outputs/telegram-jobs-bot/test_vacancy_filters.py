import collector
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import digest
import browsing


class VacancyFiltersTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)
        self.bot=SimpleNamespace(ROOT=self.root,formatted=lambda s:s)
        self.config=dict(token='fake',chat_id=1)
        self.sender=Mock(return_value={'message_id':5})
        jobs=[dict(company='Example',role='Role '+str(i),location='Warsaw',url='https://example.com/'+str(i)) for i in range(12)]
        digest.ingest(self.root,dict(id='seed',checked_at='2026-11-03T20:00:00+01:00',jobs=jobs))
        with digest.connect(self.root) as db:
            ids=[r[0] for r in db.execute('SELECT id FROM vacancies ORDER BY url')]
            db.executemany("UPDATE vacancies SET decision='applied' WHERE id=?",[(jid,) for jid in ids[:9]])
            db.execute("UPDATE vacancies SET decision='declined' WHERE id=?",(ids[9],))

    def tearDown(self):
        self.tmp.cleanup()

    def buttons(self):
        return [b for row in self.sender.call_args.kwargs['reply_markup']['inline_keyboard'] for b in row]

    def test_root_three_filters_counts_and_no_schema_changes(self):
        with digest.connect(self.root) as db:
            before=db.execute('SELECT sql FROM sqlite_master ORDER BY name').fetchall()
            before=[tuple(r) for r in before]
        digest.show(self.bot,self.config,self.sender,'feed:list:0')
        buttons=self.buttons()
        self.assertEqual(len(buttons),4)
        self.assertIn('2',buttons[0]['text'])
        self.assertIn('12',buttons[1]['text'])
        self.assertIn('9',buttons[2]['text'])
        self.assertIn('1',buttons[3]['text'])
        with digest.connect(self.root) as db:
            self.assertEqual(before,[tuple(r) for r in db.execute('SELECT sql FROM sqlite_master ORDER BY name')])

    def test_applied_pagination_and_filtered_card_navigation(self):
        digest.show(self.bot,self.config,self.sender,'feed:filter:applied:0',5)
        keys=self.buttons()
        job_actions=[b['callback_data'] for b in keys if b.get('callback_data','').startswith('feed:job:')]
        self.assertEqual(len(job_actions),8)
        self.assertTrue(all(a.endswith(':applied') for a in job_actions))
        self.assertTrue(any(b.get('callback_data')=='feed:filter:applied:1' for b in keys))
        digest.show(self.bot,self.config,self.sender,job_actions[0],5)
        self.assertIn('1 из 9',self.sender.call_args.kwargs['text'])
        with digest.connect(self.root) as db:
            cid=db.execute('SELECT id FROM collections ORDER BY created_at DESC LIMIT 1').fetchone()[0]
        self.assertTrue(all(r['decision']=='applied' for r in browsing.rows(self.root,cid)))
        digest.show(self.bot,self.config,self.sender,'feed:filter:applied:1',5)
        self.assertEqual(len([b for b in self.buttons() if b.get('callback_data','').startswith('feed:job:')]),1)

    def test_declined_and_empty_result(self):
        digest.show(self.bot,self.config,self.sender,'feed:filter:declined:0',5)
        self.assertEqual(len([b for b in self.buttons() if b.get('callback_data','').startswith('feed:job:')]),1)
        with digest.connect(self.root) as db:
            db.execute("UPDATE vacancies SET decision='new' WHERE decision='declined'")
        digest.show(self.bot,self.config,self.sender,'feed:filter:declined:0',5)
        self.assertIn('пока нет',self.sender.call_args.kwargs['text'])

class RecentAuditFixes(unittest.TestCase):
 def test_ai_native_frontend_is_not_mobile_only(self):
  self.assertTrue(collector.matches('Senior AI-Native Frontend Developer','Warsaw','React TypeScript web applications'))
 def test_github_actions_requirement_is_not_public_portfolio(self):
  self.assertTrue(collector.matches('Senior Frontend Engineer','Warsaw','React web applications. GitHub Actions required for CI/CD.'))
  self.assertFalse(collector.matches('Senior Frontend Engineer','Warsaw','React web applications. Public GitHub portfolio required.'))

 def test_backend_titles_with_react_are_not_frontend_jobs(self):
  self.assertFalse(collector.matches('React Developer (PHP/Symfony)','Warsaw','Senior React PHP Symfony Node.js. Build full-stack services.'))
  self.assertFalse(collector.matches('C++ Engineer with Angular','Warsaw','Senior C++ enterprise systems. Angular frontend experience.'))
  self.assertFalse(collector.matches('Senior Frontend Developer (TS/Vue.js)','Warsaw','Vue.js frontend. Similar React or Angular experience accepted.'))

 def test_backend_percentage_cannot_be_read_as_frontend_percentage(self):
  self.assertFalse(collector.matches('Senior Java Developer Fullstack Java + React','Warsaw','Backend-first fullstack: 70% backend, 30% frontend in React. Java Spring Boot.'))
 def test_mobile_role_cannot_pass_on_incidental_web_mention(self):
  self.assertFalse(collector.matches('Senior React Native Product Engineer','Warsaw','Senior React Native iOS Android mobile applications. Prior web experience is a plus.'))

 def test_frontend_title_does_not_hide_explicit_dotnet_fullstack_role(self):
  self.assertFalse(collector.matches('Senior Front-end Developer (React)','Warsaw',"We are looking for a Full stack Developer. 90% frontend React, 10% backend .NET and C#. Senior."))
