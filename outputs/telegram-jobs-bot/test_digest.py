import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import digest
import collector

class DigestTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
  self.sender=Mock(return_value={'message_id':1})
  self.bot=SimpleNamespace(ROOT=self.root,api=self.sender,formatted=lambda x:x)
  self.config={'token':'fake','chat_id':123}
  self.now=dt.datetime(2026,11,2,8,tzinfo=digest.ZONE)
 def tearDown(self):self.tmp.cleanup()
 def batch(self,id='a',morning=True,jobs=None):
  return {'id':id,'checked_at':self.now.isoformat(),'morning':morning,'jobs':jobs or []}
 def job(self):return dict(company='Company',role='Senior Frontend React',url='https://example.com/jobs/1',location='Warsaw')
 def test_dedupe_url_and_role_across_batches(self):
  digest.ingest(self.root,self.batch(jobs=[self.job()]))
  copy=dict(self.job(),url='https://example.com/jobs/1?utm_source=test')
  digest.ingest(self.root,self.batch('b',jobs=[copy]))
  digest.send_pending(self.bot,self.config,self.now)
  digest.send_pending(self.bot,self.config,self.now)
  self.assertEqual(self.sender.call_count,1)
  button=self.sender.call_args.kwargs['reply_markup']['inline_keyboard'][0][0]
  self.assertTrue(button['callback_data'].startswith('browse:open:'))
 def test_refresh_updates_publication_but_preserves_delivery_and_decision(self):
  old=dict(self.job(),published_at='2026-12-01T10:00:00Z')
  digest.ingest(self.root,self.batch(jobs=[old]))
  with digest.connect(self.root) as db:
   db.execute("UPDATE vacancies SET sent_at='sent',viewed_at='viewed',decision='applied'")
   before=dict(db.execute('SELECT * FROM vacancies').fetchone())
  fresh=dict(old,published_at='2026-12-14T18:10:06.5242222Z',description='React TypeScript REST testing ' * 20)
  self.assertEqual(digest.ingest(self.root,self.batch('refresh',jobs=[fresh])),0)
  with digest.connect(self.root) as db:after=dict(db.execute('SELECT * FROM vacancies').fetchone())
  self.assertEqual(json.loads(after['data'])['published_at'],fresh['published_at'])
  for field in ('id','url','first_seen','sent_at','viewed_at','decision'):
   self.assertEqual(before[field],after[field])
  digest.ingest(self.root,self.batch('unknown',jobs=[dict(old,published_at=None)]))
  with digest.connect(self.root) as db:
   self.assertEqual(json.loads(db.execute('SELECT data FROM vacancies').fetchone()[0])['published_at'],fresh['published_at'])

 def test_delivers_all_matches_without_hourly_quota(self):
  jobs=[dict(self.job(),company='Company'+str(i),url='https://example.com/jobs/'+str(i)) for i in range(13)]
  digest.ingest(self.root,self.batch(jobs=jobs))
  digest.send_pending(self.bot,self.config,self.now)
  with digest.connect(self.root) as db:
   self.assertEqual(db.execute('SELECT count(*) FROM vacancies WHERE sent_at IS NOT NULL').fetchone()[0],13)
  extra=dict(self.job(),company='Extra',url='https://example.com/jobs/extra')
  digest.ingest(self.root,self.batch('next',False,[extra]))
  digest.send_pending(self.bot,self.config,self.now.replace(minute=5))
  with digest.connect(self.root) as db:
   self.assertEqual(db.execute('SELECT count(*) FROM vacancies WHERE sent_at IS NOT NULL').fetchone()[0],14)
 def test_night_queued_until_morning(self):
  digest.ingest(self.root,self.batch(jobs=[self.job()]))
  digest.send_pending(self.bot,self.config,self.now.replace(hour=23))
  self.sender.assert_not_called()
  digest.send_pending(self.bot,self.config,self.now)
  self.assertEqual(self.sender.call_count,1)
 def test_empty_only_morning_once(self):
  digest.ingest(self.root,self.batch('hour',False))
  digest.send_pending(self.bot,self.config,self.now.replace(hour=12))
  self.sender.assert_not_called()
  digest.ingest(self.root,self.batch('morning'))
  digest.send_pending(self.bot,self.config,self.now)
  digest.ingest(self.root,self.batch('morning-again'))
  digest.send_pending(self.bot,self.config,self.now)
  self.assertEqual(self.sender.call_count,1)
 def test_error_not_reported_as_no_jobs(self):
  b=self.batch();b['error']='search unavailable';digest.ingest(self.root,b)
  digest.send_pending(self.bot,self.config,self.now)
  self.assertIn('провер',self.sender.call_args.kwargs['text'])
  with digest.connect(self.root) as db:
   self.assertIn('search unavailable', db.execute("SELECT value FROM meta WHERE key='source-error-current'").fetchone()[0])
 def test_network_errors_are_throttled_but_persisted(self):
  for n in range(3):
   b=self.batch('error'+str(n),False);b['error']='jj:TimeoutError'
   digest.ingest(self.root,b)
   digest.send_pending(self.bot,self.config,self.now+dt.timedelta(minutes=5*n))
  self.assertEqual(self.sender.call_count,1)
  with digest.connect(self.root) as db:
   self.assertEqual(db.execute("SELECT value FROM meta WHERE key='source-error-current'").fetchone()[0],'jj:TimeoutError')
  b=self.batch('later',False);b['error']='jj:TimeoutError';digest.ingest(self.root,b)
  digest.send_pending(self.bot,self.config,self.now+dt.timedelta(minutes=31))
  self.assertEqual(self.sender.call_count,2)
 def test_successful_retry_replaces_stale_error(self):
  b=self.batch('failed',False);b['error']='nfj:RemoteDisconnected';digest.ingest(self.root,b)
  b=self.batch('success',False);b['checked_at']=(self.now+dt.timedelta(minutes=1)).isoformat();digest.ingest(self.root,b)
  digest.send_pending(self.bot,self.config,self.now+dt.timedelta(minutes=1))
  self.sender.assert_not_called()
 def test_error_throttle_does_not_delay_jobs(self):
  b=self.batch('first',False);b['error']='TimeoutError';digest.ingest(self.root,b)
  digest.send_pending(self.bot,self.config,self.now)
  b=self.batch('second',False,[self.job()]);b['error']='TimeoutError';digest.ingest(self.root,b)
  digest.send_pending(self.bot,self.config,self.now+dt.timedelta(minutes=5))
  self.assertEqual(self.sender.call_count,2)
  with digest.connect(self.root) as db:
   self.assertIsNotNone(db.execute('SELECT sent_at FROM vacancies').fetchone()[0])
 def test_filters_fullstack_and_location(self):
  good='Senior React Node.js frontend-focused engineer'
  self.assertTrue(collector.matches('Senior Fullstack Engineer','Warsaw',good))
  self.assertFalse(collector.matches('Senior Fullstack Engineer','Warsaw','React Java backend focus'))
  self.assertFalse(collector.matches('Senior Frontend Engineer','Berlin','React 5 years'))
  self.assertFalse(collector.matches('Junior React Developer','Warsaw','React 5 years'))
 def test_greenhouse_update_not_publication(self):
  r=dict(title='Senior Frontend Engineer',location={'name':'Warsaw'},content='React TypeScript 5 years',absolute_url='https://example.com/1',updated_at='2026-11-02')
  job=collector.normalized({'kind':'greenhouse','company':'Test'},r)
  self.assertIsNone(job['published_at'])
 def test_salary_floor(self):
  self.assertTrue(collector.salary_info('B2B 18 000 - 21 000 PLN per month')[0])
  self.assertFalse(collector.salary_info('B2B 16 000 - 17 999 PLN per month')[0])
  self.assertTrue(collector.salary_info('UoP 18 000 - 25 000 PLN per month')[0])
 def test_workspace_handoff_imported_once(self):
  p=self.root/'work/job-digests/morning.json';p.parent.mkdir(parents=True)
  p.write_text(json.dumps(self.batch(jobs=[self.job()])))
  queued=digest.enqueue(p)
  self.assertTrue(queued.exists())
  self.assertFalse((self.root/'vacancies.sqlite3').exists())
  self.bot.OUTBOX=self.root/'work/telegram-outbox'
  digest.import_batches(self.bot);digest.import_batches(self.bot)
  self.assertFalse(queued.exists())
  with digest.connect(self.root) as db:self.assertEqual(db.execute('SELECT count(*) FROM vacancies').fetchone()[0],1)
 def test_inline_list_edits_clicked_visible_panel(self):
  import bot
  fake=SimpleNamespace(ROOT=self.root,CONTROL=self.root/'.control.json',formatted=lambda x:x,save=bot.save)
  bot.save(fake.CONTROL,{'menu_version':'links-6-unseen'})
  q={'update_id':2,'callback_query':{'id':'q','from':{'id':123},'message':{'message_id':1,'chat':{'id':123}},'data':'feed:list:0'}}
  calls=[]
  def sender(token,method,**kw):
   calls.append(method)
   return [q] if method=='getUpdates' else {'message_id':2}
  digest.commands(fake,self.config,sender,Mock(),0)
  self.assertIn('editMessageText',calls)
  self.assertNotIn('sendMessage',calls)
 def test_newly_seen_unknown_dates_and_pagination(self):
  now=dt.datetime(2026,11,3,18,tzinfo=digest.ZONE)
  jobs=[dict(self.job(),role='React '+str(i),url='https://example.com/'+str(i),published_at=None) for i in range(11)]
  b=dict(self.batch('manual',False,jobs),manual=True,checked_at=now.isoformat())
  digest.ingest(self.root,b)
  rows=digest.recent_rows(self.root,now)
  self.assertEqual(len(rows),5)
  with digest.connect(self.root) as db:
   db.executemany('UPDATE vacancies SET sent_at=? WHERE id=?',[(now.isoformat(),r['id']) for r in rows])
  self.assertEqual(len(digest.recent_rows(self.root,now)),5)
  self.assertEqual(len(digest.recent_rows(self.root,now-dt.timedelta(hours=1))),5)
 def test_manual_refresh_rechecks_known_ids_without_polluting_hourly_baseline(self):
  now=dt.datetime.now(digest.ZONE)
  (self.root/'job-sources.json').write_text(json.dumps([dict(kind='smartrecruiters',slug='Test',company='Test')]))
  with digest.connect(self.root) as db:
   db.execute('INSERT INTO meta VALUES(?,?)',('baseline:smartrecruiters:Test','["known"]'))
  raw=dict(id='known',title='Senior Frontend Engineer',location='Warsaw',content='React TypeScript 5 years',publishedAt=(now-dt.timedelta(hours=1)).isoformat(),absolute_url='https://example.com/known')
  with patch.object(collector,'fetch',return_value=[raw]), patch('portals.collect',return_value=([],[])):collector.tick(self.bot,now=now,manual=True)
  self.assertEqual(len(digest.recent_rows(self.root,now)),1)
  with digest.connect(self.root) as db:
   self.assertFalse(db.execute("SELECT 1 FROM meta WHERE key LIKE 'poll:%'").fetchone())
 def test_legacy_apply_cannot_queue(self):
  import bot,tracker
  db=tracker.Store(self.root/'applications.sqlite3');jid=db.upsert(self.job())
  fake=SimpleNamespace(ROOT=self.root,CONTROL=self.root/'.control.json',formatted=lambda x:x,save=bot.save)
  bot.save(fake.CONTROL,{'menu_version':'links-1'})
  q={'update_id':1,'callback_query':{'id':'q','from':{'id':123},'message':{'message_id':4,'chat':{'id':123}},'data':'apply:'+jid}}
  def sender(token,method,**kw):return [q] if method=='getUpdates' else {'message_id':4}
  with patch.object(tracker,'store',return_value=db):digest.commands(fake,self.config,sender,Mock(),0)
  self.assertFalse((self.root/'exchange/answers').exists())
