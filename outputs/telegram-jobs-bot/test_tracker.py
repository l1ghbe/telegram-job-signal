import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace

import tracker


class TrackerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db = tracker.Store(self.root / 'applications.sqlite3')
        self.job = {'company': 'Demo', 'role': 'Frontend', 'url': 'https://example.com/job',
                    'contract': 'B2B', 'salary': '23–32k', 'expectations': '26k'}
        self.jid = self.db.upsert(self.job)

    def test_url_dedup_and_status_history(self):
        self.assertEqual(self.db.upsert(self.job, 'different'), self.jid)
        self.assertEqual(self.db.rows()[1], 1)
        self.db.status(self.jid, 'approved', 'bot', 'clicked')
        self.assertIsNone(self.db.get(self.jid)['submitted_at'])
        with self.assertRaises(ValueError):
            self.db.result(self.jid, {'status': 'submitted', 'evidence': ''})
        self.db.result(self.jid, {'status': 'submitted', 'evidence': 'Site showed Application received',
                                 'salary': '26000 PLN + VAT', 'contract': 'B2B'})
        self.assertIsNotNone(self.db.get(self.jid)['submitted_at'])
        self.assertEqual(self.db.rows('sent')[1], 1)
        self.assertEqual(len(self.db.history(self.jid)), 2)

    def test_manual_status_protected_from_late_agent(self):
        self.db.status(self.jid, 'rejected', 'manual', 'User recorded rejection')
        self.db.result(self.jid, {'status': 'waiting', 'report': 'stale run'})
        self.assertEqual(self.db.get(self.jid)['status'], 'rejected')

    def test_migration_never_treats_processed_as_sent(self):
        work = self.root / 'work'
        (work / 'telegram-jobs').mkdir(parents=True)
        (work / 'telegram-answers').mkdir()
        (work / 'telegram-jobs' / (self.jid + '.json')).write_text(json.dumps(self.job))
        (self.root / '.review.json').write_text(json.dumps({'decisions': {self.jid: 'approved'}}))
        (work / 'telegram-answers' / 'legacy.json').write_text(json.dumps(
            {'question': self.job, 'status': 'processed'}))
        self.db.migrate(work, self.root)
        self.assertEqual(self.db.get(self.jid)['status'], 'needs_review')
        self.assertIsNone(self.db.get(self.jid)['submitted_at'])
        self.assertIsNone(self.db.get(self.jid)['approved_at'])
        count = len(self.db.history(self.jid))
        self.db.migrate(work, self.root)
        self.assertEqual(len(self.db.history(self.jid)), count)

    def test_csv_encoding_and_formula_injection(self):
        self.db.upsert(dict(self.job, url='https://example.com/other', company='=HYPERLINK("bad")'))
        data = self.db.export()
        self.assertTrue(data.startswith(b'\xef\xbb\xbf'))
        self.assertIn("'=HYPERLINK", data.decode('utf-8-sig'))

    def test_pagination(self):
        for i in range(22):
            self.db.upsert(dict(self.job, url='https://example.com/' + str(i)))
        rows, total = self.db.rows('all', 0)
        self.assertEqual((len(rows), total), (10, 23))
        self.assertEqual(len(self.db.rows('all', 2)[0]), 3)

    def test_telegram_owner_only_manual_status_and_export(self):
        calls = []
        documents = []
        bot = SimpleNamespace(ROOT=self.root, OUTBOX=self.root / 'work' / 'telegram-outbox',
                              formatted=lambda text: text,
                              send_document=lambda config, name, content: documents.append((name, content)))
        def sender(token, method, **kw):
            calls.append((method, kw))
        def query(action, user=7):
            return {'id': 'q', 'from': {'id': user}, 'message': {'chat': {'id': 7, 'type': 'private'}}, 'data': action}
        config = {'token': 'fake', 'chat_id': 7}
        tracker.callback(bot, config, query('track:set:' + self.jid + ':rejected', user=99), sender)
        self.assertEqual(self.db.get(self.jid)['status'], 'found')
        tracker.callback(bot, config, query('track:set:' + self.jid + ':interview'), sender)
        self.assertEqual(self.db.get(self.jid)['status'], 'interview')
        self.assertEqual(self.db.get(self.jid)['source'], 'manual')
        tracker.callback(bot, config, query('track:export'), sender)
        self.assertEqual(documents[0][0], 'applications.csv')

    def test_all_menu_filters_on_empty_database(self):
        empty = self.root / 'empty'
        empty.mkdir()
        messages = []
        documents = []
        bot = SimpleNamespace(ROOT=empty, OUTBOX=empty / 'work' / 'telegram-outbox',
                              formatted=lambda text: text,
                              send_document=lambda config, name, data: documents.append((name, data)))
        def sender(token, method, **params):
            if method == 'sendMessage':
                messages.append(params['text'])
        config = {'token': 'fake', 'chat_id': 7}
        for group in tracker.FILTERS:
            query = {'id': 'q', 'from': {'id': 7}, 'message': {'chat': {'id': 7, 'type': 'private'}},
                     'data': 'track:list:' + group + ':0'}
            tracker.callback(bot, config, query, sender)
            self.assertIn('В этом разделе пока нет записей', messages[-1])
        query['data'] = 'track:export'
        tracker.callback(bot, config, query, sender)
        self.assertEqual(len(documents), 1)
        self.assertIn('Компания', documents[0][1].decode('utf-8-sig'))

    def test_saved_vacancy_reachable_with_apply_and_skip(self):
        calls = []
        bot = SimpleNamespace(ROOT=self.root, OUTBOX=self.root / 'work' / 'telegram-outbox',
                              formatted=lambda text: text)
        def sender(token, method, **params):
            calls.append((method, params))
            return {'message_id': 123}
        config = {'token': 'fake', 'chat_id': 7}
        query = {'id': 'q', 'from': {'id': 7}, 'message': {'message_id': 123,
                 'chat': {'id': 7, 'type': 'private'}}, 'data': 'track:list:inbox:0'}
        tracker.callback(bot, config, query, sender)
        self.assertIn('Demo', calls[-1][1]['text'])
        query['data'] = 'track:job:' + self.jid
        tracker.callback(bot, config, query, sender)
        data = [button['callback_data'] for row in calls[-1][1]['reply_markup']['inline_keyboard'] for button in row]
        self.assertIn('apply:' + self.jid, data)
        self.assertIn('skip:' + self.jid, data)
        self.assertIn('track:list:actions:0', data)
        self.db.status(self.jid, 'approved', 'bot', 'User chose apply')
        self.assertEqual(self.db.rows('inbox')[1], 0)
        self.assertEqual(self.db.rows('all')[1], 1)

    def test_catalog_and_applications_do_not_overlap(self):
        skipped = self.db.upsert(dict(self.job, url='https://example.com/skipped'))
        chosen = self.db.upsert(dict(self.job, url='https://example.com/chosen'))
        self.db.status(skipped, 'skipped', 'bot', 'Skip')
        self.db.status(chosen, 'approved', 'bot', 'Apply')
        catalog = {r['id'] for r in self.db.rows('catalog')[0]}
        applications = {r['id'] for r in self.db.rows('applications')[0]}
        self.assertEqual(catalog, {self.jid, skipped})
        self.assertEqual(applications, set())
        self.assertEqual({r['id'] for r in self.db.rows('actions')[0]}, {self.jid, chosen})
        self.assertFalse(catalog & applications)
        self.assertNotIn('https://example.com/skipped', self.db.export('applications').decode('utf-8-sig'))

    def test_two_main_lists_separate_unsent_from_sent_outcomes(self):
        expected_actions = {self.jid}
        expected_applications = set()
        for status in ['approved', 'processing', 'waiting', 'needs_review', 'submitted', 'interview', 'rejected', 'offer', 'skipped']:
            jid = self.db.upsert(dict(self.job, url='https://example.com/' + status))
            self.db.status(jid, status, 'manual', 'Test record')
            if status in ['approved', 'processing', 'waiting', 'needs_review']:
                expected_actions.add(jid)
            elif status != 'skipped':
                expected_applications.add(jid)
        actions = {r['id'] for r in self.db.rows('actions')[0]}
        applications = {r['id'] for r in self.db.rows('applications')[0]}
        self.assertEqual(actions, expected_actions)
        self.assertEqual(applications, expected_applications)
        self.assertFalse(actions & applications)


if __name__ == '__main__':
    unittest.main()
