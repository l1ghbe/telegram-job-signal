import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, Mock
import portals
import digest
import collector


class CoverageTests(unittest.TestCase):
    def test_jj_pages_are_one_based_and_no_page_is_skipped(self):
        calls = []
        def read(url, root):
            calls.append(url)
            return url
        def listing(kind, text):
            page = 1 if 'page=' not in text else int(text.split('page=')[1])
            return [dict(slug=str(page*50+i)) for i in range(50 if page < 3 else 7)]
        with patch.object(portals, 'read', side_effect=read), patch.object(portals, 'listing', side_effect=listing):
            rows, errors = portals.listing_pages('jj', 'https://example.test/jobs', Path('.'))
        self.assertEqual(len(rows), 107)
        self.assertIn('page=2', calls[1])
        self.assertIn('page=3', calls[2])
        self.assertEqual(errors, [])

    def test_nfj_cumulative_pagination_deduplicates(self):
        def read(url, root):
            page = int(url.split('page=')[1]) if 'page=' in url else 1
            data = dict(postings=[dict(url=str(i)) for i in range(page*20)], totalPages=3)
            return '<script id="serverApp-state">'+json.dumps(data)+'</script>'
        with patch.object(portals, 'read', side_effect=read):
            rows, errors = portals.listing_pages('nfj', 'https://example.test/jobs', Path('.'))
        self.assertEqual(len(rows), 60)
        self.assertEqual(errors, [])

    def test_page_error_preserves_prior_results_and_is_reported(self):
        with patch.object(portals, 'read', side_effect=['first', TimeoutError()]), patch.object(portals, 'listing', return_value=[dict(slug=str(i)) for i in range(50)]):
            rows, errors = portals.listing_pages('jj', 'https://example.test/jobs', Path('.'))
        self.assertEqual(len(rows), 50)
        self.assertIn('TimeoutError', errors[0])

    def test_rejected_first_page_does_not_starve_other_jobs_and_changes_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            rows = [dict(company='Company'+str(i), role='Senior Frontend React', location='Warsaw', level='senior', skills=['React'], url='https://example.test/'+str(i), rank_date=str(100-i), format='remote') for i in range(5)]
            def candidate(kind, raw): return raw
            with patch.object(portals, 'PAGES', [('jj','https://example.test/jobs')]), patch.object(portals, 'listing_pages', return_value=(rows, [])), patch.object(portals, 'candidate', side_effect=candidate), patch.object(portals, 'DETAIL_LIMIT', 2), patch.object(portals, 'detail', return_value=None) as detail:
                portals.collect(root)
                portals.collect(root)
                portals.collect(root)
                self.assertEqual({call.args[1]['url'] for call in detail.call_args_list}, {r['url'] for r in rows})
                self.assertEqual(detail.call_count, 5)
                portals.collect(root)
                self.assertEqual(detail.call_count, 5)
                rows[0]['rank_date'] = 'new-publication'
                portals.collect(root)
                self.assertEqual(detail.call_count, 6)

    def test_failed_detail_is_retried_not_permanently_excluded(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            row=dict(company='Company',role='Senior Frontend React',location='Warsaw',level='senior',skills=['React'],url='https://example.test/1',rank_date='')
            with patch.object(portals, 'PAGES', [('jj','https://example.test/jobs')]), patch.object(portals, 'listing_pages', return_value=([row], [])), patch.object(portals, 'candidate', return_value=row), patch.object(portals, 'detail', side_effect=TimeoutError()):
                jobs, errors = portals.collect(root)
            self.assertTrue(errors)
            with digest.connect(root) as db:
                self.assertEqual(db.execute('SELECT outcome FROM portal_checks').fetchone()[0], 'error')
                db.execute('UPDATE portal_checks SET retry_at=0')
            with patch.object(portals, 'PAGES', [('jj','https://example.test/jobs')]), patch.object(portals, 'listing_pages', return_value=([row], [])), patch.object(portals, 'candidate', return_value=row), patch.object(portals, 'detail', return_value=row):
                jobs, errors = portals.collect(root)
            self.assertEqual(len(jobs), 1)

    def test_explicit_frontend_duties_without_magic_phrase(self):
        self.assertTrue(collector.matches('Senior Fullstack Engineer', 'Warsaw', 'Mostly React and TypeScript development, with Node.js support'))
        self.assertFalse(collector.matches('Senior Fullstack Engineer', 'Warsaw', 'Mostly Java backend development, some React'))
        self.assertTrue(collector.matches('Senior UI Engineer', 'Warsaw', 'React TypeScript'))
        self.assertFalse(collector.matches('Senior Software Engineer', 'Warsaw', 'React is useful, primarily backend Java'))

    def test_missing_morning_batch_alert_once_and_late_start_checkpoint(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sender = Mock()
            bot = SimpleNamespace(ROOT=root, api=sender)
            now = dt.datetime(2026,11,18,10,tzinfo=digest.ZONE)
            digest.ingest(root,dict(id='ats', checked_at=now.isoformat(), jobs=[]))
            digest.morning_checkpoint(bot,dict(token='fake',chat_id=1),now)
            digest.morning_checkpoint(bot,dict(token='fake',chat_id=1),now)
            self.assertEqual(sender.call_count, 2)
            self.assertIn('не означает отсутствие', sender.call_args_list[0].kwargs['text'])

    def test_fractional_expiry_precision_from_live_jj(self):
        job=dict(company='Test',role='Senior Frontend React',location='Warsaw',remote=False,level='senior',skills=['React'],salaries=[],url='https://example.test/1',format='hybrid',published_at='',rank_date='',expires=None)
        for fraction in ('85', '3388', '9999999'):
            posting=dict({'@type':'JobPosting'},title='Senior Frontend React',description='React TypeScript',validThrough='2099-12-31T22:59:59.'+fraction+'Z')
            html='<script type="application/ld+json">'+json.dumps(posting)+'</script>'
            with patch.object(portals, 'read', return_value=html):
                self.assertIsNotNone(portals.detail('jj',job,Path('.')))

    def test_fs_dotnet_and_disguised_mobile_title_are_excluded(self):
        self.assertFalse(collector.matches('FS Developer (.NET/Angular/AI)','Warsaw','Senior frontend-focused Angular and .NET'))
        self.assertFalse(collector.matches('Senior Product Engineer (React; .NET)','Warsaw','Senior frontend-focused React and .NET'))
        job=dict(role='React Developer',url='https://example.test/1')
        posting=dict({'@type':'JobPosting'},title='Senior React Native Developer')
        with patch.object(portals,'read',return_value='<script type="application/ld+json">'+json.dumps(posting)+'</script>'):
            self.assertIsNone(portals.detail('jj',job,Path('.')))

    def test_rate_limit_stops_followup_requests_for_same_host(self):
        import urllib.error
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            error = urllib.error.HTTPError('https://example.test/jobs', 429, 'rate', {'Retry-After':'3600'}, None)
            with patch.object(portals.urllib.request, 'urlopen', side_effect=error) as request:
                with self.assertRaises(urllib.error.HTTPError): portals.read('https://example.test/jobs', root)
                with self.assertRaises(urllib.error.HTTPError): portals.read('https://example.test/other', root)
                self.assertEqual(request.call_count, 1)

    def test_backlog_continues_same_hour_without_duplicate_batch_ids(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root/'job-sources.json').write_text('[]')
            bot=SimpleNamespace(ROOT=root)
            now=dt.datetime(2026,11,18,12,tzinfo=digest.ZONE)
            with patch.object(portals, 'collect', return_value=([],[])) as collect:
                collector.tick(bot,now=now)
                with digest.connect(root) as db:
                    db.execute("INSERT INTO meta VALUES('portal_stats',?)", (json.dumps(dict(remaining=10)),))
                collector.tick(bot,now=now+dt.timedelta(minutes=1))
                self.assertEqual(collect.call_count,1)
                collector.tick(bot,now=now+dt.timedelta(minutes=6))
                self.assertEqual(collect.call_count,2)
            with digest.connect(root) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM batches').fetchone()[0],2)

    def test_refreshes_after_five_minutes_even_without_backlog(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            (root/'job-sources.json').write_text('[]')
            bot=SimpleNamespace(ROOT=root)
            now=dt.datetime(2026,12,1,12,tzinfo=digest.ZONE)
            with patch.object(portals,'collect',return_value=([],[])) as collect:
                collector.tick(bot,now=now)
                collector.tick(bot,now=now+dt.timedelta(seconds=299))
                self.assertEqual(collect.call_count,1)
                collector.tick(bot,now=now+dt.timedelta(seconds=300))
                self.assertEqual(collect.call_count,2)

    def test_company_legal_suffix_deduplicates_cross_source(self):
        self.assertEqual(digest.job_key(dict(company='Box Inc.',role='Senior Fullstack Engineer, Automate')),digest.job_key(dict(company='Box',role='Senior Fullstack Engineer, Automate')))
        self.assertNotEqual(digest.job_key(dict(company='Box',role='Role')),digest.job_key(dict(company='Dropbox',role='Role')))
