import io
import json
from pathlib import Path
import tempfile
import time
import unittest
import urllib.error
from unittest.mock import Mock, patch
import event_log
import log_view
import product


class EventLogTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)
        self.log=event_log.Log(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def test_repeated_errors_aggregate_but_keep_user_isolation(self):
        err=urllib.error.HTTPError('https://secret-url',400,'private response',{},None)
        a=self.log.record('vacancies.open',101,'Alice',result='error',error=err)
        b=self.log.record('vacancies.open',101,'Alice',result='error',error=err)
        self.assertEqual(a,b)
        self.log.record('vacancies.open',202,'Bob',result='error',error=err)
        self.assertEqual(len(self.log.rows(errors=True)),2)
        self.assertEqual(self.log.rows(uid=101)[0]['repeats'],2)
        self.assertEqual(self.log.rows(uid=101)[0]['http_code'],400)
        self.assertNotIn('secret-url',json.dumps(self.log.rows()))
        self.assertNotIn('private response',json.dumps(self.log.rows()))

    def test_retention_14_days_for_normal_and_30_for_errors(self):
        now=time.time()
        a=self.log.record('help',101,'A')
        b=self.log.record('scan',102,'B',result='error')
        c=self.log.record('scan',103,'C',result='error')
        with self.log.db() as db:
            for eid,days in [(a,15),(b,29),(c,31)]:
                db.execute('UPDATE events SET last_at=? WHERE id=?',(now-days*86400,eid))
        self.log.prune(now)
        self.assertEqual([r['id'] for r in self.log.rows()],[b])

    def test_no_arbitrary_actions_or_payload_fields(self):
        with self.assertRaises(ValueError):
            self.log.record('private user message contents',101)
        with self.assertRaises(TypeError):
            self.log.record('help',101,message='private contents')

    def test_alert_dedup_and_claims_do_not_repeat_without_new_occurrence(self):
        self.log.record('scan',result='error',critical=True)
        claimed=self.log.claim_alerts()
        self.assertEqual(len(claimed),1)
        self.assertEqual(self.log.claim_alerts(),[])
        self.log.alerted(claimed[0]['fingerprint'])
        self.assertEqual(self.log.claim_alerts(),[])
        with patch.object(event_log.time,'time',return_value=time.time()+2*86400):
            self.assertEqual(self.log.claim_alerts(),[])

    def test_spam_limiter_is_per_user(self):
        self.assertTrue(all(self.log.allowed(101) for _ in range(20)))
        self.assertFalse(self.log.allowed(101))
        self.assertTrue(self.log.allowed(202))

    def test_export_is_private_and_never_contains_request_url(self):
        self.log.record('polling',result='error',error=RuntimeError('token-secret in error URL'),critical=True)
        p=self.root/'report.jsonl';self.log.export(p)
        self.assertNotIn('token-secret',p.read_text())
        self.assertEqual(p.stat().st_mode & 0o777,0o600)
        self.assertEqual(self.log.path.stat().st_mode & 0o777,0o600)


class IntegrationLogTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)
        self.sender=Mock(return_value={'message_id':10})
        self.app=product.App(self.root,'fake',sender=self.sender,sources=[])
        self.app.store.set_role(101,'admin')

    def tearDown(self):
        self.app.ack_pool.shutdown(wait=True)
        self.tmp.cleanup()

    def message(self,uid,text='',**extra):
        return dict(update_id=1,message=dict(**{'from':dict(id=uid,first_name='Test')},chat=dict(id=uid,type='private'),text=text,**extra))

    def callback(self,uid,data):
        return dict(update_id=1,callback_query=dict(id='q',data=data,**{'from':dict(id=uid,first_name='Test')},message=dict(message_id=10,chat=dict(id=uid,type='private'))))

    def test_logs_button_and_routes_admin_only(self):
        self.app.store.ensure(202)
        self.assertIn('Логи',json.dumps(self.app.keyboard(101),ensure_ascii=False))
        self.assertNotIn('Логи',json.dumps(self.app.keyboard(202),ensure_ascii=False))
        for update in (self.message(202,'/logs'),self.callback(202,'logs:recent:0'),self.callback(202,'logs:for:101:0'),self.callback(202,'logs:export')):
            with patch.object(log_view.urllib.request,'urlopen') as request:
                self.app.handle(update)
                request.assert_not_called()
            self.assertIn('только администратору',self.sender.call_args.kwargs['text'])
        self.assertTrue(any(r['result']=='rejected' for r in self.app.events.rows(uid=202)))

    def test_messages_cv_and_parameter_values_never_appear_in_events(self):
        self.app.handle(self.message(202,'VERY_PRIVATE_MESSAGE_CANARY'))
        self.app.handle(self.callback(202,'settings:edit:roles'))
        self.app.handle(self.message(202,'VERY_PRIVATE_ROLE_CANARY'))
        self.app.handle(self.message(202,document=dict(file_id='VERY_PRIVATE_FILE_ID_CANARY',file_name='VERY_PRIVATE_FILENAME_CANARY.pdf',mime_type='application/pdf',file_size=100)))
        data=json.dumps(self.app.events.rows(limit=100))
        path=self.root/'report.jsonl';self.app.events.export(path)
        for canary in ('VERY_PRIVATE_MESSAGE_CANARY','VERY_PRIVATE_ROLE_CANARY','VERY_PRIVATE_FILE_ID_CANARY','VERY_PRIVATE_FILENAME_CANARY'):
            self.assertNotIn(canary,data)
            self.assertNotIn(canary,path.read_text())
        self.assertTrue(any(r['action']=='unsupported_message' for r in self.app.events.rows()))
        self.assertTrue(any(r['action']=='cv.upload' for r in self.app.events.rows()))

    def test_http400_records_action_user_code_and_correlation_without_exception_text(self):
        self.app.store.ensure(202)
        error=urllib.error.HTTPError('https://api.telegram.org/botSECRET_CANARY/sendMessage',400,'BODY_SECRET_CANARY',{},io.BytesIO(b'bad request'))
        self.sender.side_effect=error
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.app.handle(self.message(202,'Вакансии'))
        self.assertTrue(caught.exception.event_id)
        rows=self.app.events.rows(uid=202)
        self.assertTrue(any(r['action']=='vacancies.open' and r['http_code']==400 and r['result']=='error' for r in rows))
        self.assertNotIn('SECRET_CANARY',json.dumps(rows))

    def test_unknown_command_not_saved_as_text(self):
        self.app.handle(self.message(202,'/VERY_PRIVATE_COMMAND_CANARY'))
        rows=self.app.events.rows(uid=202)
        self.assertEqual(rows[0]['action'],'unsupported_command')
        self.assertNotIn('VERY_PRIVATE',json.dumps(rows))

    def test_invalid_cv_has_rejected_result(self):
        self.app.handle(self.message(202,document=dict(file_id='x',file_name='cv.pdf',mime_type='application/pdf',file_size=300000)))
        row=self.app.events.rows(uid=202)[0]
        self.assertEqual(row['action'],'cv.upload')
        self.assertEqual(row['result'],'rejected')
        self.assertEqual(row['document_size'],300000)

    def test_only_admin_gets_single_notification_for_repeated_critical_error(self):
        self.app.store.ensure(202)
        for _ in range(3):self.app.log('scan',202,result='error',error=TimeoutError('PRIVATE'),critical=True)
        self.app.notify_incidents();self.app.notify_incidents()
        sends=[c for c in self.sender.call_args_list if c.args[1]=='sendMessage']
        self.assertEqual(len(sends),1)
        self.assertEqual(sends[0].kwargs['chat_id'],101)
        self.assertNotIn('PRIVATE',sends[0].kwargs['text'])

    def test_admin_export_is_deleted_after_delivery(self):
        self.app.handle(self.message(202,'Вакансии'))
        with patch.object(log_view.urllib.request,'urlopen',return_value=io.BytesIO(b'{"ok":true}')) as request:
            self.app.handle(self.callback(101,'logs:export'))
        self.assertEqual(len(list(self.root.glob('log-export-*'))),0)
        payload=request.call_args.args[0].data
        self.assertIn(b'technical-events.jsonl',payload)
        self.assertNotIn(b'file_id',payload)

    def test_admin_user_filter_does_not_open_profile_or_change_settings(self):
        self.app.handle(self.message(202,'Вакансии'))
        before=self.app.store.get(202)['preferences']
        self.app.handle(self.callback(101,'logs:user'))
        self.app.handle(self.message(101,'202'))
        self.assertIn('СОБЫТИЯ ПОЛЬЗОВАТЕЛЯ',self.sender.call_args.kwargs['text'])
        self.assertEqual(before,self.app.store.get(202)['preferences'])

    def test_journal_failures_do_not_break_user_navigation_or_polling(self):
        with patch.object(self.app.events,'record',side_effect=OSError('private disk detail')), patch.object(self.app.events,'pending',side_effect=OSError('private detail')):
            self.app.handle(self.message(202,'Вакансии'))
            self.app.handle(self.callback(202,'feed:list:0'))
        self.assertIn('ВАКАНСИИ',self.sender.call_args.kwargs['text'])
        with patch.object(self.app.events,'claim_alerts',side_effect=OSError('private detail')):
            self.app.notify_incidents()

    def test_journal_startup_failure_uses_safe_fallback(self):
        with patch.object(event_log,'Log',side_effect=OSError('private disk detail')):
            app=product.App(self.root/'fallback','fake',sender=self.sender,sources=[])
        try:
            app.handle(self.message(303,'Вакансии'))
            self.assertFalse(app.events.available)
        finally:
            app.ack_pool.shutdown(wait=True)


if __name__=='__main__':unittest.main()
