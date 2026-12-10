import json
from pathlib import Path
import sys
import tempfile
import unittest
import cancellation
import progress
import tracker


class CancellationTests(unittest.TestCase):
    def test_waiting_application_and_questions_are_cancelled(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            db = tracker.Store(root / 'applications.sqlite3')
            job = {'company': 'Demo', 'role': 'Frontend', 'url': 'https://example.com/job'}
            jid = db.upsert(job)
            db.status(jid, 'waiting', 'worker', 'Question')
            progress.save(root / '.review.json', {'decisions': {jid: 'approved'}})
            answer = root / 'exchange/answers/queued.json'
            question = root / 'exchange/questions/q.json'
            progress.save(answer, {'status': 'queued', 'job_id': jid, 'question': job})
            progress.save(question, dict(job, question='GitHub?', field='GitHub'))
            result = cancellation.request(root, jid)
            self.assertIn('не отправлена', result)
            self.assertEqual(db.get(jid)['status'], 'cancelled')
            self.assertIsNone(db.get(jid)['submitted_at'])
            self.assertEqual(json.loads(answer.read_text())['status'], 'cancelled')
            self.assertTrue(json.loads(question.read_text())['cancelled'])
            self.assertTrue(cancellation.blocked(root, url=job['url']))
            self.assertEqual(json.loads((root / '.review.json').read_text())['decisions'][jid], 'cancelled')
            db.result(jid, {'status': 'waiting', 'report': 'Late result'})
            self.assertEqual(db.get(jid)['status'], 'cancelled')

    def test_submitted_application_cannot_be_withdrawn_by_cancel(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            db = tracker.Store(root / 'applications.sqlite3')
            jid = db.upsert({'company': 'Demo', 'role': 'Frontend', 'url': 'https://example.com'})
            db.status(jid, 'submitted', 'agent', 'Site confirmed application')
            self.assertIn('нельзя', cancellation.request(root, jid))
            self.assertEqual(db.get(jid)['status'], 'submitted')
            self.assertFalse(cancellation.blocked(root, jid))

    def test_cancellation_stops_only_the_managed_child(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            jid = 'a' * 24
            progress.save(root / 'cancellations' / (jid + '.json'), {'job_id': jid})
            script = 'import sys,time;sys.stdin.read();time.sleep(30)'
            with self.assertRaises(progress.Cancelled):
                progress.run([sys.executable, '-c', script], 'test', root / 'progress/run.json',
                             {'job_id': jid, 'company': 'Demo', 'role': 'Frontend'})


if __name__ == '__main__':
    unittest.main()
