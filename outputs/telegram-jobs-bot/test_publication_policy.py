import datetime as dt
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import digest
import product
import profiles
import publication


class PublicationTests(unittest.TestCase):
    def setUp(self):
        self.now = dt.datetime(2026, 12, 11, 12, tzinfo=dt.timezone.utc)

    def job(self, age):
        return dict(published_at=(self.now - age).isoformat())

    def test_auto_window_is_twenty_four_hours_from_publication(self):
        for age in (dt.timedelta(), dt.timedelta(hours=3), dt.timedelta(hours=23), dt.timedelta(hours=24)):
            self.assertIsNone(publication.rejection(self.job(age), now=self.now))
        self.assertEqual(publication.rejection(self.job(dt.timedelta(hours=24, seconds=1)), now=self.now), 'publication_age')

    def test_portal_fractional_precision_is_not_an_unknown_publication(self):
        for fraction in ('1', '12', '123', '1234', '12345', '123456', '1234567', '123456789'):
            for zone in ('Z', '+00:00', '+02:00'):
                value = '2026-12-11T11:00:00.' + fraction + zone
                self.assertIsNone(publication.rejection(dict(published_at=value), now=self.now), value)
                self.assertIsNotNone(publication.parse_date(value))
        self.assertEqual(publication.rejection(dict(published_at='2026-12-10T11:59:59.9999999Z'), now=self.now), 'publication_age')
        self.assertEqual(publication.rejection(dict(published_at='2026-12-11T12:00:00.0000001'), now=self.now), 'publication_unknown')

    def test_manual_window_is_seven_days(self):
        self.assertIsNone(publication.rejection(self.job(dt.timedelta(days=7)), manual=True, now=self.now))
        self.assertEqual(publication.rejection(self.job(dt.timedelta(days=7, seconds=1)), manual=True, now=self.now), 'publication_age')

    def test_unknown_date_is_manual_only_and_can_be_disabled(self):
        for value in (None, '', 'not-a-date', '2026-12-11T11:00:00'):
            job = dict(published_at=value)
            self.assertEqual(publication.rejection(job, now=self.now), 'publication_unknown')
            self.assertIsNone(publication.rejection(job, manual=True, now=self.now))
            self.assertEqual(publication.rejection(job, manual=True, include_unknown=False, now=self.now), 'publication_unknown')

    def test_date_only_does_not_claim_hourly_freshness(self):
        job = dict(published_at='2026-12-11')
        self.assertEqual(publication.rejection(job, now=self.now), 'publication_unknown')
        self.assertIsNone(publication.rejection(job, manual=True, now=self.now))

    def test_discovery_and_renewal_do_not_reset_an_old_publication(self):
        job = self.job(dt.timedelta(days=20))
        job.update(first_seen=self.now.isoformat(), checked_at=self.now.isoformat(), sort_at=self.now.isoformat(), renewed_at=self.now.isoformat())
        self.assertEqual(publication.rejection(job, manual=True, now=self.now), 'publication_age')

    def test_offsets_are_respected_and_future_dates_are_not_fresh(self):
        self.assertIsNone(publication.rejection(dict(published_at='2026-12-11T14:00:00+03:00'), now=self.now))
        self.assertEqual(publication.rejection(dict(published_at='2026-12-12T12:00:00Z'), now=self.now), 'publication_age')

    def test_auto_deduplicates_notifications_and_manual_opens_only_unseen_in_age_window(self):
        with tempfile.TemporaryDirectory() as d:
            app = product.App(Path(d), 'test', sender=Mock(return_value=dict(message_id=7)), sources=[])
            try:
                app.store.ensure(101)
                app.store.update(101, roles=['React'], paused=False, delivery_all_day=True)
                current = dt.datetime.now(dt.timezone.utc)
                ages = (dt.timedelta(hours=2), dt.timedelta(days=5), dt.timedelta(days=9), None)
                jobs = [dict(company='Company' + str(i), role='React Developer', location='Remote Poland',
                             url='https://example.test/' + str(i), published_at=(current - age).isoformat() if age is not None else None)
                        for i, age in enumerate(ages)]
                root = app.store.account_root(101)
                digest.ingest(root, dict(id='seed', checked_at=profiles.now(), multiuser=True, jobs=jobs))
                self.assertEqual(app.deliver(101), 1)
                self.assertIsNone(app.deliver(101))
                # Auto notification is not a viewed card. Manual search opens one
                # card immediately, then subsequent requests open the remaining unseen.
                self.assertEqual(app.deliver(101, manual=True), 3)
                self.assertEqual(app.deliver(101, manual=True), 2)
                self.assertEqual(app.deliver(101, manual=True), 1)
                self.assertIsNone(app.deliver(101, manual=True))
                with digest.connect(root) as db:
                    self.assertEqual(db.execute('SELECT count(*) FROM vacancies WHERE sent_at IS NOT NULL').fetchone()[0], 3)
                    self.assertIsNone(db.execute("SELECT sent_at FROM vacancies WHERE url='https://example.test/2'").fetchone()[0])
            finally:
                app.ack_pool.shutdown(wait=True)

    def test_expiry_during_preparation_is_rechecked_before_publication(self):
        with tempfile.TemporaryDirectory() as d:
            app = product.App(Path(d), 'test', sender=Mock(return_value=dict(message_id=7)), sources=[])
            try:
                app.store.ensure(101)
                app.store.update(101, roles=['React'], paused=False, delivery_all_day=True)
                digest.ingest(app.store.account_root(101), dict(id='seed', checked_at=profiles.now(), multiuser=True, jobs=[dict(
                    company='Example', role='React Developer', location='Remote Poland', url='https://example.test/1', published_at=profiles.now())]))
                with patch.object(publication, 'rejection', side_effect=[None, 'publication_age']), patch('browsing.publish') as publish:
                    self.assertIsNone(app.deliver(101))
                    publish.assert_not_called()
            finally:
                app.ack_pool.shutdown(wait=True)


if __name__ == '__main__':
    unittest.main()
