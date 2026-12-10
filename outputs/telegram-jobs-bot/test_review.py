import datetime as dt
import importlib.util
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

import review


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.work = self.root / 'work'
        self.jobs = self.work / 'telegram-jobs'
        self.jobs.mkdir(parents=True)
        self.calls = []
        def save(path, value):
            path.write_text(json.dumps(value))
        def api(token, method, **kw):
            self.calls.append((method, kw))
            return {'message_id': len(self.calls)}
        self.bot = SimpleNamespace(ROOT=self.root, OUTBOX=self.work / 'telegram-outbox',
                                   ANSWERS=self.work / 'telegram-answers',
                                   WARSAW=ZoneInfo('Europe/Warsaw'), save=save,
                                   api=api, formatted=lambda x: x)
        self.config = {'token': 'fake', 'chat_id': 7}
        for i in range(12):
            jid = format(i, '024x')
            save(self.jobs / (jid + '.json'), {'company': 'Company ' + str(i),
                 'role': 'Frontend', 'url': 'https://example.com/' + str(i), 'rank': i})

    def callback(self, action, user=7):
        review.callback(self.bot, self.config, {'id': 'query', 'from': {'id': user},
                        'message': {'chat': {'id': 7, 'type': 'private'}}, 'data': action}, self.bot.api)

    def test_batch_and_more(self):
        review.send_cards(self.bot, self.config)
        self.assertEqual(len(self.calls), 1)
        review.send_cards(self.bot, self.config)
        self.assertEqual(len(self.calls), 1)
        self.callback('more:' + '0' * 24)
        review.send_cards(self.bot, self.config)
        self.assertEqual(len(review.read(self.root / '.review.json', {})['sent']), 12)

    def test_approval_deduplicated_and_owner_only(self):
        review.send_cards(self.bot, self.config)
        jid = '0' * 24
        self.callback('apply:' + jid, user=99)
        self.assertFalse(self.bot.ANSWERS.exists())
        self.callback('details:' + jid)
        self.assertFalse(self.bot.ANSWERS.exists())
        self.callback('apply:' + jid)
        self.callback('apply:' + jid)
        self.assertEqual(len(list(self.bot.ANSWERS.glob('*.json'))), 1)
        self.assertTrue(review.read(next(self.bot.ANSWERS.glob('apply-' + jid + '-*.json')), {})['approved'])

    def test_skip_reason_and_company_block_are_separate(self):
        review.send_cards(self.bot, self.config)
        jid = '0' * 24
        self.callback('skip:' + jid)
        self.assertFalse((self.root / 'company-blocklist.json').exists())
        self.callback('reason:' + jid + ':salary')
        self.assertFalse((self.root / 'company-blocklist.json').exists())
        self.callback('block:' + jid)
        self.assertEqual(review.read(self.root / 'company-blocklist.json', []), ['company 0'])
        self.callback('apply:' + jid)
        self.assertFalse(self.bot.ANSWERS.exists())

    def test_worker_refuses_legacy_unapproved_answer(self):
        self.bot.ANSWERS.mkdir()
        answer = self.bot.ANSWERS / 'old.json'
        self.bot.save(answer, {'status': 'queued', 'question': {'url': 'https://example.com/0'}})
        with patch.dict(os.environ, FRONTEND_JOBS_WORKSPACE=str(self.root), FRONTEND_JOBS_CODEX='fake'):
            spec = importlib.util.spec_from_file_location('review_test_worker', Path(__file__).with_name('worker.py'))
            worker = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(worker)
        worker.ROOT = self.root
        worker.WORK = self.work
        worker.ANSWERS = self.bot.ANSWERS
        with patch.object(worker.subprocess, 'run', side_effect=AssertionError('Must not start Codex')):
            worker.main()
        self.assertEqual(review.read(answer, {})['status'], 'awaiting_approval')

    def test_buttons_use_local_database_when_cloud_card_cannot_be_read(self):
        review.send_cards(self.bot, self.config)
        jid = '0' * 24
        original = review.read
        def unavailable(path, default):
            if path.parent == self.jobs:
                raise OSError(11, 'Cloud file unavailable')
            return original(path, default)
        with patch.object(review, 'read', side_effect=unavailable):
            self.callback('details:' + jid)
            self.callback('apply:' + jid)
        self.assertTrue((next(self.bot.ANSWERS.glob('apply-' + jid + '-*.json'))).exists())


if __name__ == '__main__':
    unittest.main()
