import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import application_docs
import digest
import job_description
import matching
import metrics_backfill
import cv_scoring


FACTS = dict(summary='React TypeScript REST', skills=['React', 'TypeScript'], roles=[], source_version='2026-12-08')
JD = 'Requirements: React TypeScript REST GraphQL. ' + 'Build reliable web interfaces. ' * 15


class CardMetricsTests(unittest.TestCase):
    def test_numeric_result_uses_explicit_cv_and_shows_version(self):
        text = application_docs.card_metrics(dict(description=JD), FACTS)
        self.assertIn('75% (3/4)', text)
        self.assertIn('GraphQL', text)
        self.assertEqual(cv_scoring.score(dict(description=JD), FACTS)['cv_version'], '2026-12-08')

    def test_full_jd_cv_access_error_is_not_a_missing_description(self):
        with patch.object(matching, 'SOURCE', Path('/definitely-missing-cv-facts.json')):
            text = application_docs.card_metrics(dict(description=JD))
        self.assertIn('не удалось прочитать профиль CV', text)
        self.assertIn('Описание вакансии есть', text)
        self.assertNotIn('ещё не загружено', text)

    def test_no_description_does_not_try_reading_cv_or_invent_zero(self):
        with patch.object(application_docs, 'assess') as assess:
            text = application_docs.card_metrics(dict(stack='React'))
        assess.assert_not_called()
        self.assertIn('ещё не загружено', text)
        self.assertNotIn('CV: 0%', text)

    def test_short_denominator_is_labeled_as_limited(self):
        text = application_docs.card_metrics(dict(description='React TypeScript ' + 'Build applications. ' * 30), FACTS)
        self.assertIn('100% (2/2)', text)
        self.assertIn('Оценка предварительная', text)

    def test_no_dictionary_terms_is_distinct_from_no_jd(self):
        text = application_docs.card_metrics(dict(description='Manage budgets and logistics. ' * 20), FACTS)
        self.assertIn('нет терминов', text)

    def test_closed_and_unavailable_have_distinct_labels(self):
        self.assertIn('закрыто', application_docs.card_metrics(dict(description_status='closed')))
        self.assertIn('не удалось загрузить', application_docs.card_metrics(dict(description_status='unavailable')))


class DescriptionTests(unittest.TestCase):
    def test_ingest_refreshes_missing_description_without_duplicate_or_losing_decision(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            job = dict(company='Example', role='Frontend', location='Poland', url='https://example.test/1')
            digest.ingest(root, dict(id='seed', checked_at='2026-12-10T12:00:00+00:00', jobs=[job]))
            with digest.connect(root) as db:
                jid = db.execute('SELECT id FROM vacancies').fetchone()[0]
            digest.set_decision(root, jid, 'applied')
            self.assertEqual(digest.ingest(root, dict(id='refresh', checked_at='2026-12-10T12:01:00+00:00', jobs=[dict(job, description=JD)])), 0)
            with digest.connect(root) as db:
                rows = db.execute('SELECT * FROM vacancies').fetchall()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]['decision'], 'applied')
            self.assertEqual(json.loads(rows[0]['data'])['description'], JD)

    def test_greenhouse_uses_public_description_api(self):
        calls = []
        def read(url):
            calls.append(url)
            return json.dumps(dict(content='<p>' + JD + '</p>'))
        result = job_description.get(dict(url='https://job-boards.greenhouse.io/example/jobs/12345'), read)
        self.assertIn('GraphQL', result)
        self.assertEqual(calls, ['https://boards-api.greenhouse.io/v1/boards/example/jobs/12345'])

    def test_ashby_can_match_job_url_without_id_field(self):
        job = dict(url='https://jobs.ashbyhq.com/example/abc123')
        result = job_description.get(job, lambda _: json.dumps(dict(jobs=[dict(jobUrl=job['url'], descriptionPlain=JD)])))
        self.assertEqual(result, JD.strip())

    def test_structured_description_ignores_navigation(self):
        html = '<nav>' + 'Navigation testing AI Java ' * 30 + '</nav><script type="application/ld+json">' + json.dumps(dict(**{'@type': 'JobPosting'}, description=JD)) + '</script>'
        result = job_description.get(dict(url='https://example.test/job'), lambda _: html)
        self.assertNotIn('Navigation', result)
        self.assertEqual(result, JD.strip())

    def test_nfj_includes_requirements_stored_outside_company_description(self):
        page = '<script type="application/ld+json">' + json.dumps(dict(**{'@type': 'JobPosting'}, description='Company introduction. ' * 25)) + '</script>'
        page += '<script id="serverApp-state">' + json.dumps(dict(offer=dict(status='published', specs={}, requirements={'must': ['React', 'TypeScript', 'GraphQL']}))) + '</script>'
        result = job_description.get(dict(url='https://nofluffjobs.com/job/example'), lambda _: page)
        self.assertIn('React', result)
        self.assertIn('GraphQL', result)

    def test_closed_ashby_does_not_create_fake_description(self):
        with self.assertRaises(job_description.DescriptionError) as error:
            job_description.get(dict(url='https://jobs.ashbyhq.com/example/abc'), lambda _: '{"jobs":[]}')
        self.assertEqual(error.exception.status, 'closed')

    def test_backfill_only_updates_saved_job_data_not_user_decisions(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            digest.ingest(root, dict(id='seed', checked_at='2026-12-10T12:00:00+00:00', jobs=[dict(company='Example', role='Frontend', location='Poland', url='https://example.test/1')]))
            with digest.connect(root) as db:
                jid = db.execute('SELECT id FROM vacancies').fetchone()[0]
            def describe(job):
                digest.set_decision(root, jid, 'applied')
                return JD
            with patch.object(application_docs, 'description', side_effect=describe):
                stats = metrics_backfill.backfill(root, workers=1)
            with digest.connect(root) as db:
                row = db.execute('SELECT * FROM vacancies').fetchone()
            self.assertEqual(stats['restored'], 1)
            self.assertEqual(row['decision'], 'applied')
            self.assertEqual(json.loads(row['data'])['description'], JD)


class PreDeliveryScoreTests(unittest.TestCase):
    def test_cache_is_invalidated_by_cv_or_job_description_change(self):
        job = dict(description=JD)
        first = cv_scoring.score(job, FACTS)
        job['cv_match'] = first
        with patch.object(cv_scoring, 'assess', side_effect=AssertionError('Should use cache')):
            self.assertEqual(cv_scoring.score(job, FACTS), first)
        second = cv_scoring.score(job, dict(FACTS, source_version='2026-12-10', skills=['GraphQL']))
        self.assertNotEqual(second['cv_fingerprint'], first['cv_fingerprint'])
        third = cv_scoring.score(dict(job, description=JD+' Java'), FACTS)
        self.assertNotEqual(third['jd_fingerprint'], first['jd_fingerprint'])

    def test_ready_rows_have_persisted_score_and_missing_jd_stays_unsent(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            jobs = [dict(company='Ready', role='Frontend', location='Poland', url='https://example.test/1', description=JD),
                    dict(company='Pending', role='Frontend', location='Poland', url='https://example.test/2')]
            digest.ingest(root, dict(id='seed', checked_at='2026-12-10T12:00:00+00:00', jobs=jobs))
            ready = cv_scoring.prepare(root, FACTS, delivery=True)
            self.assertEqual(len(ready), 1)
            self.assertEqual(json.loads(ready[0]['data'])['cv_match']['percent'], 75)
            with digest.connect(root) as db:
                rows = db.execute('SELECT * FROM vacancies').fetchall()
            self.assertTrue(all(r['sent_at'] is None for r in rows))
            self.assertEqual(sum('cv_match' in json.loads(r['data']) for r in rows), 1)

    def test_cv_unavailable_never_creates_fake_zero_or_ready_row(self):
        self.assertIsNone(cv_scoring.score(dict(description=JD), None))


if __name__ == '__main__':
    unittest.main()
