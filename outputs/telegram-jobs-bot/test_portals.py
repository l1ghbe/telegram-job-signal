import datetime as dt
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
import portals
import digest

FIXTURES = Path(__file__).parent / 'fixtures'


class PortalTests(unittest.TestCase):
    def test_public_jj_flight_and_original_currency(self):
        rows = portals.listing('jj', (FIXTURES/'jj-list.html').read_text())
        job = portals.candidate('jj', rows[0])
        self.assertEqual(job['company'], 'ASTEK Polska')
        self.assertEqual(job['level'], 'senior')
        self.assertEqual(len(job['salaries']), 1)
        self.assertEqual(job['salaries'][0]['currency'], 'PLN')

    def test_nfj_original_publication_is_not_renewal(self):
        rows = portals.listing('nfj', (FIXTURES/'nfj-list.html').read_text())
        job = portals.candidate('nfj', rows[1])
        self.assertNotEqual(job['published_at'], job['rank_date'])
        self.assertIn('Scalo', job['company'])

    def test_live_page_shape_detail_checks_without_network(self):
        rows = portals.listing('jj', (FIXTURES/'jj-list.html').read_text())
        job = portals.candidate('jj', rows[0])
        clock = Mock(wraps=dt.datetime)
        clock.now.return_value = dt.datetime(2026,11,3,tzinfo=dt.timezone.utc)
        with patch.object(portals, 'read', return_value=(FIXTURES/'jj-detail.html').read_text()), patch.object(portals.dt, 'datetime', clock):
            result = portals.detail('jj', job, Path('.'))
        self.assertIsNotNone(result)
        self.assertIn('Angular', result['stack'])

    def test_salary_limit_and_site_language_canonicalization(self):
        self.assertFalse(portals.salaries([dict(type='b2b',currency='PLN',period='Month',to=17999)])[1])
        self.assertTrue(portals.salaries([dict(type='b2b',currency='PLN',unit='day',to=1360)])[1])
        self.assertEqual(digest.canonical('https://nofluffjobs.com/pl/job/test'), digest.canonical('https://nofluffjobs.com/job/test'))

    def test_same_role_other_site_or_city_is_not_sent_twice(self):
        with tempfile.TemporaryDirectory() as root:
            jobs = [dict(company='Scalo',role='Senior Frontend (k/m)',location='Warsaw',url='https://example.com/a'),
                    dict(company='Scalo',role='Senior Frontend',location='Remote Poland',url='https://another.example/b')]
            self.assertEqual(digest.ingest(Path(root), dict(id='test',checked_at='2026-11-03T19:00:00+01:00',jobs=jobs)), 1)

    def test_layout_change_is_failure_not_empty_success(self):
        with self.assertRaises(ValueError):
            portals.listing('nfj', '<html>unexpected page</html>')

    def test_foreign_remote_location_is_not_relabelled_poland(self):
        raw = portals.listing('jj', (FIXTURES/'jj-list.html').read_text())[0]
        raw.update(city='London', multilocation=[], workplaceType='remote')
        self.assertNotIn('Poland', portals.candidate('jj', raw)['location'])
