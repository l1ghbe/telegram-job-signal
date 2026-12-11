import json
from pathlib import Path
import tempfile
import sqlite3
import unittest
from unittest.mock import Mock, patch

import browsing
import digest
import discovery
import product
import profiles
import ui


class UserIsolationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.sender = Mock(return_value={'message_id': 10})
        self.app = product.App(self.root, 'fake', sender=self.sender, sources=[])

    def tearDown(self):
        self.app.ack_pool.shutdown(wait=True)
        self.tmp.cleanup()

    def msg(self, uid, text=None, name='Name', username=None, **extra):
        owner = dict(id=uid, first_name=name)
        if username is not None:
            owner['username'] = username
        text = text if text is not None else ('' if 'document' in extra else '/start')
        return dict(update_id=1, message=dict(**{'from': owner}, chat=dict(id=uid, type='private'), text=text, **extra))

    def callback(self, uid, data):
        return dict(update_id=1, callback_query=dict(id='q', data=data, **{'from': {'id': uid}},
                    message=dict(message_id=10, chat=dict(id=uid, type='private'))))

    def seed(self, uid, jobs):
        self.app.store.ensure(uid)
        root = self.app.store.account_root(uid)
        digest.ingest(root, dict(id='seed', checked_at=profiles.now(), jobs=jobs, multiuser=True))
        with digest.connect(root) as db:
            return db.execute('SELECT * FROM vacancies').fetchall()

    def test_identity_updates_never_change_owner_or_preferences(self):
        self.app.handle(self.msg(101, name='Anna', username='anna_old'))
        self.app.store.update(101, roles=['Product Manager'])
        self.app.handle(self.msg(202, name='Ivan', username='ivan'))
        self.app.handle(self.msg(101, '/settings', name='Anna New', username='ivan'))
        a = self.app.store.get(101)
        self.assertEqual(a['user_id'], 101)
        self.assertEqual(a['display_name'], 'Anna New')
        self.assertEqual(a['username'], 'ivan')
        self.assertEqual(a['preferences']['roles'], ['Product Manager'])
        self.assertEqual(self.app.store.get(202)['preferences']['roles'], [])
        self.app.handle(self.msg(101, '/settings', name='Anna'))
        self.assertIsNone(self.app.store.get(101)['username'])
        self.assertEqual(len(self.app.store.users()), 2)

    def test_two_disjoint_profiles_get_only_their_own_jobs_and_recipient(self):
        for uid, roles in [(101, ['React']), (202, ['L&D'])]:
            self.app.store.ensure(uid)
            self.app.store.update(uid, roles=roles, paused=False, delivery_all_day=True)
        jobs = [dict(company='Engineering', role='React Developer', location='Poland', url='https://example.test/react'),
                dict(company='Learning', role='Learning and Development Specialist', location='Poland', url='https://example.test/ld')]
        for job in jobs:
            job['published_at'] = profiles.now()
        def result(*args):
            return jobs, dict(sources_ok=1, sources_total=1, candidates=2, detail_checked=2, matches=2,
                              detail_remaining=0, errors=[], checked_at=profiles.now())
        with patch.object(discovery, 'collect', side_effect=result):
            self.app.scan_once()
        for uid, expected in [(101, 'Engineering'), (202, 'Learning')]:
            with digest.connect(self.app.store.account_root(uid)) as db:
                records = db.execute('SELECT * FROM vacancies').fetchall()
                collections = db.execute('SELECT jobs FROM collections').fetchall()
            self.assertEqual([json.loads(r['data'])['company'] for r in records], [expected])
            self.assertEqual(len(collections), 1)
            cid = json.loads(collections[0]['jobs'])
            self.assertEqual(cid, [records[0]['id']])
        sends = [c for c in self.sender.call_args_list if c.args[1] == 'sendMessage']
        self.assertEqual(sorted(c.kwargs['chat_id'] for c in sends), [101, 202])
        for call in sends:
            uid = call.kwargs['chat_id']
            action = call.kwargs['reply_markup']['inline_keyboard'][0][0]['callback_data']
            with digest.connect(self.app.store.account_root(uid)) as db:
                self.assertIsNotNone(db.execute('SELECT jobs FROM collections WHERE id=?', (action.split(':')[2],)).fetchone())

    def test_same_public_job_id_has_separate_decisions_and_views(self):
        j = dict(company='Public', role='Developer', location='Poland', url='https://example.test/shared')
        a = self.seed(101, [j])[0]
        b = self.seed(202, [j])[0]
        self.assertEqual(a['id'], b['id'])
        digest.set_decision(self.app.store.account_root(101), a['id'], 'applied')
        with digest.connect(self.app.store.account_root(202)) as db:
            row = db.execute('SELECT * FROM vacancies').fetchone()
        self.assertEqual(row['decision'], 'new')
        self.assertIsNone(row['viewed_at'])
        self.assertIsNone(row['sent_at'])

    def test_forged_other_job_mark_and_collection_are_rejected(self):
        a = self.seed(101, [dict(company='OnlyA', role='Developer', location='Poland', url='https://example.test/a')])[0]
        self.app.store.ensure(202)
        ctx, config = self.app.context(101)
        cid = browsing.create(ctx.ROOT, [a])
        for action in ('feed:mark:' + a['id'] + ':applied', 'browse:open:' + cid + ':0'):
            with self.assertRaises(ValueError):
                self.app.handle(self.callback(202, action))
        with digest.connect(ctx.ROOT) as db:
            self.assertEqual(db.execute('SELECT decision FROM vacancies').fetchone()[0], 'new')
        self.assertFalse(any('OnlyA' in c.kwargs.get('text', '') for c in self.sender.call_args_list))

    def test_cv_limit_enforced_at_handler_and_database_model_boundary(self):
        self.app.handle(self.msg(101, document=dict(file_id='at-limit', file_name='CV.pdf', mime_type='application/pdf', file_size=200*1024)))
        self.assertEqual(self.app.store.get(101)['cv']['file_id'], 'at-limit')
        self.app.handle(self.msg(101, document=dict(file_id='too-big', file_name='CV.pdf', mime_type='application/pdf', file_size=200*1024+1)))
        self.assertEqual(self.app.store.get(101)['cv']['file_id'], 'at-limit')
        for size in (200*1024+1, 0, True):
            with self.assertRaises(ValueError):
                self.app.store.set_cv(101, dict(file_id='bad', size=size))

    def test_forged_cv_download_cannot_target_another_user(self):
        self.app.store.ensure(101)
        self.app.store.ensure(202)
        self.app.store.set_cv(101, dict(file_id='private-a', name='CV-A.pdf', size=100))
        self.app.store.set_cv(202, dict(file_id='private-b', name='CV-B.pdf', size=100))
        with self.assertRaises(ValueError):
            self.app.handle(self.callback(202, 'settings:download:101'))
        self.app.handle(self.callback(202, 'settings:download'))
        send = [c for c in self.sender.call_args_list if c.args[1] == 'sendDocument'][-1]
        self.assertEqual(send.kwargs['chat_id'], 202)
        self.assertEqual(send.kwargs['document'], 'private-b')

    def test_wrong_recipient_is_blocked_before_ui_or_collection_publish(self):
        ctx, config = self.app.context(101)
        wrong = dict(config, chat_id=202)
        with self.assertRaises(ValueError):
            ui.panel(ctx, wrong, self.sender, 'Private settings')
        with self.assertRaises(ValueError):
            browsing.publish(ctx, wrong, self.sender, [])
        ctx.ROOT = self.app.store.account_root(202)
        with self.assertRaises(ValueError):
            ui.panel(ctx, config, self.sender, 'Wrong storage')
        self.sender.assert_not_called()

    def test_pause_or_profile_change_during_preparation_cancels_delivery(self):
        self.app.store.ensure(101)
        self.app.store.update(101, roles=['React'], paused=False, delivery_all_day=True)
        self.seed(101, [dict(company='A', role='React Developer', location='Poland', url='https://example.test/a')])
        original = self.app.context
        def prepare(uid):
            ctx, config = original(uid)
            self.app.store.update(uid, roles=['L&D'])
            return ctx, config
        with patch.object(self.app, 'context', side_effect=prepare), patch.object(browsing, 'publish') as publish:
            self.app.deliver(101)
        publish.assert_not_called()

    def test_schema_upgrade_preserves_existing_profile_and_identity_is_not_auth(self):
        self.app.store.ensure(101)
        self.app.store.update(101, roles=['L&D'])
        second = profiles.Store(self.root)
        self.assertEqual(second.get(101)['preferences']['roles'], ['L&D'])
        with self.assertRaises(ValueError):
            second.record_identity(101, dict(id=202, first_name='Fake'))

    def test_old_schema_gets_identity_columns_without_losing_choices(self):
        path = self.root / 'old-schema'
        path.mkdir()
        old = sqlite3.connect(path / 'profiles.sqlite3')
        old.execute('CREATE TABLE profiles(user_id INTEGER PRIMARY KEY, preferences TEXT NOT NULL, pending TEXT, cv TEXT, revision INTEGER DEFAULT 0, updated_at TEXT NOT NULL)')
        old.execute('INSERT INTO profiles(user_id,preferences,updated_at) VALUES(?,?,?)', (101, json.dumps(dict(profiles.DEFAULT, roles=['Product Manager'], salary_min=6000)), profiles.now()))
        old.commit()
        old.close()
        upgraded = profiles.Store(path)
        row = upgraded.get(101)
        self.assertEqual(row['preferences']['roles'], ['Product Manager'])
        self.assertEqual(row['preferences']['salary_min'], 6000)
        self.assertIn('display_name', row)


if __name__ == '__main__':
    unittest.main()
