import datetime as dt
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
import diagnostics
import progress


class DiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.calls = []
        def api(token, method, **params):
            self.calls.append(params)
            return {'message_id': len(self.calls)}
        self.bot = SimpleNamespace(ROOT=self.root, api=api, formatted=lambda x: x)
        self.config = {'token': 'fake', 'chat_id': 7}

    def test_retry_same_filename_still_gets_new_final_notification(self):
        path = self.root / 'exchange/progress/old-name.json'
        stamp = progress.timestamp()
        data = {'job_id': 'job', 'company': 'Demo', 'role': 'Frontend', 'phase': 'needs_review',
                'started_at': stamp, 'finished_at': stamp, 'detail': 'Browser unavailable'}
        progress.save(path, data)
        diagnostics.notify(self.bot, self.config)
        diagnostics.notify(self.bot, self.config)
        self.assertEqual(len(self.calls), 1)
        data['started_at'] = (dt.datetime.now(progress.ZONE) + dt.timedelta(seconds=1)).isoformat()
        data['finished_at'] = data['started_at']
        progress.save(path, data)
        diagnostics.notify(self.bot, self.config)
        self.assertEqual(len(self.calls), 2)

    def test_unstarted_queue_alert(self):
        old = (dt.datetime.now(progress.ZONE) - dt.timedelta(seconds=70)).isoformat()
        progress.save(self.root / 'exchange/answers/test.json', {'status': 'queued', 'job_id': 'job',
                      'answered_at': old, 'question': {'company': 'Demo', 'role': 'Frontend'}})
        diagnostics.notify(self.bot, self.config)
        diagnostics.notify(self.bot, self.config)
        self.assertEqual(len(self.calls), 1)
        self.assertIn('НЕ ПОДТВЕРДИЛ ЗАПУСК', self.calls[0]['text'])

    def test_repeated_background_failure_is_one_incident(self):
        for _ in range(3):
            diagnostics.record(self.bot, 'Reports', 'running')
            diagnostics.record(self.bot, 'Reports', 'error', RuntimeError('private error'))
            diagnostics.notify(self.bot, self.config)
        self.assertEqual(len(self.calls), 1)
        self.assertNotIn('private error', self.calls[0]['text'])

    def test_running_updates_reuse_the_same_journal(self):
        stamp = progress.timestamp()
        path = self.root / 'exchange/progress/run.json'
        data = {'job_id': 'job', 'company': 'Demo', 'role': 'Frontend', 'phase': 'working',
                'started_at': stamp, 'heartbeat_at': stamp}
        progress.save(path, data)
        diagnostics.notify(self.bot, self.config)
        diagnostics.notify(self.bot, self.config)
        self.assertEqual(len(self.calls), 1)
        data['started_at'] = (dt.datetime.now(progress.ZONE) - dt.timedelta(seconds=130)).isoformat()
        progress.save(path, data)
        diagnostics.notify(self.bot, self.config)
        self.assertIn('Codex работает', self.calls[-1]['text'])
        self.assertIn('ЖУРНАЛ', self.calls[-1]['text'])
        self.assertEqual(self.calls[-1]['message_id'], 1)


if __name__ == '__main__':
    unittest.main()
