import datetime as dt
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

import progress


class ProgressTests(unittest.TestCase):
    def test_observes_real_child_events_without_storing_contents(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'run.json'
            code = ('import sys,json; sys.stdin.read(); '
                    'print(json.dumps({"type":"item.started","item":{"type":"mcp_tool_call","arguments":"PRIVATE"}}),flush=True); '
                    'print(json.dumps({"type":"turn.completed"}),flush=True)')
            result = progress.run([sys.executable, '-c', code], 'Test only', path,
                                  {'job_id': 'abc', 'company': 'Demo', 'role': 'Frontend'})
            self.assertEqual(result.returncode, 0)
            data = json.loads(path.read_text())
            self.assertEqual(data['phase'], 'checking')
            self.assertEqual(data['last_event'], 'turn.completed')
            self.assertNotIn('PRIVATE', path.read_text())
            progress.finish(path, 'needs_review', 'Browser unavailable; not submitted')
            data = json.loads(path.read_text())
            self.assertEqual(data['phase'], 'needs_review')
            self.assertIn('finished_at', data)

    def test_stale_signal_is_not_claimed_as_success(self):
        old = (dt.datetime.now(progress.ZONE) - dt.timedelta(seconds=120)).isoformat()
        text = progress.render({'company': 'Demo', 'role': 'Frontend', 'phase': 'working',
                                'started_at': old, 'heartbeat_at': old})
        self.assertIn('Нет свежего сигнала', text)
        self.assertIn('статус отправки неизвестен', text)

    def test_publish_reuses_one_panel_and_deduplicates(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            calls = []
            def api(token, method, **params):
                calls.append(method)
                return {'message_id': 10}
            bot = SimpleNamespace(ROOT=root, api=api, formatted=lambda x: x)
            path = root / 'exchange/progress/run.json'
            stamp = progress.timestamp()
            data = {'job_id': 'abc', 'company': 'Demo', 'role': 'Frontend',
                    'phase': 'waiting', 'started_at': stamp, 'finished_at': stamp, 'detail': 'Question'}
            progress.save(path, data)
            config = {'token': 'fake', 'chat_id': 7}
            progress.publish(bot, config)
            progress.publish(bot, config)
            self.assertEqual(calls, ['sendMessage'])
            data.update(phase='needs_review', detail='Browser unavailable')
            progress.save(path, data)
            progress.publish(bot, config)
            self.assertEqual(calls, ['sendMessage', 'editMessageText'])

    def test_refresh_final_error_shows_explicit_alert(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            calls = []
            bot = SimpleNamespace(ROOT=root, formatted=lambda x: x)
            stamp = progress.timestamp()
            progress.save(root / 'exchange/progress/test.json', {'job_id': 'abc', 'phase': 'needs_review',
                          'started_at': stamp, 'finished_at': stamp, 'company': 'Demo', 'role': 'Frontend',
                          'detail': 'Browser host unavailable'})
            def sender(token, method, **params):
                calls.append((method, params))
                return {'message_id': 10}
            query = {'id': 'q', 'from': {'id': 7}, 'message': {'message_id': 10,
                     'chat': {'id': 7, 'type': 'private'}}, 'data': 'progress:abc'}
            progress.callback(bot, {'token': 'fake', 'chat_id': 7}, query, sender)
            self.assertTrue(calls[0][1]['show_alert'])
            self.assertIn('Отправка не подтверждена', calls[0][1]['text'])
            self.assertIn('Browser host unavailable', calls[1][1]['text'])


if __name__ == '__main__':
    unittest.main()
