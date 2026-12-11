import copy
import io
import json
from pathlib import Path
import tempfile
import unittest
import urllib.error
import urllib.request
from unittest.mock import Mock, patch

import digest
import discovery
import portals
import product
import profiles
import search_match


def preferences(**changes):
    return {**copy.deepcopy(profiles.DEFAULT), 'roles': ['Python'], **changes}


def candidate(index=1):
    return dict(company='Example', role='Python Developer', url='https://example.test/jobs/' + str(index),
                location='Remote Poland', remote=True, format='remote', country_codes=['PL'],
                level='mid', skills=['Python'], salaries=[], published_at=profiles.now(), rank_date='', expires=None)


def parsed(job):
    return dict(job, description='Python product development in English.', stack='Python', note='Verified public listing.',
                salary='Not published', contract='Not published', salary_ranges=[])


class RecallTests(unittest.TestCase):
    def test_role_family_translations_do_not_mix_product_and_project(self):
        for role, title in [('Operations specialist', 'Specjalista ds. operacyjnych'),
                            ('Operations coordinator', 'Koordynator / Koordynatorka ds. operacyjnych'),
                            ('Project coordinator', 'Koordynator projektów'),
                            ('L&D coordinator', 'Learning and Development Coordinator'),
                            ('L&D coordinator', 'Training Coordinator')]:
            self.assertTrue(search_match.role_matches(role, title), (role, title))
        self.assertFalse(search_match.role_matches('Product Manager', 'Project Manager'))
        self.assertFalse(search_match.role_matches('Project coordinator', 'Sales Coordinator'))

    def test_manager_is_not_seniority_and_unknown_is_explicitly_flagged(self):
        p = preferences(roles=['Operations manager'], levels=['junior', 'mid'])
        job = dict(candidate(), role='Operations Manager')
        self.assertTrue(search_match.matches(job, p))
        job['level'] = ''
        self.assertTrue(search_match.matches(job, p))
        self.assertIn('Уровень опыта явно не указан', search_match.caveats(job, p))
        job['level'] = 'senior'
        self.assertFalse(search_match.matches(job, p))
        job['level'] = 'manager'
        self.assertFalse(search_match.matches(job, p))
        job.update(role='Senior Operations Manager', level='mid')
        self.assertFalse(search_match.matches(job, p))

    def test_generic_web_roles_do_not_include_mobile_or_design_jobs(self):
        self.assertFalse(search_match.role_matches('React', 'React Native Developer'))
        self.assertFalse(search_match.role_matches('Fullstack', 'UX/UI Designer with Full-Stack Skills'))
        self.assertTrue(search_match.role_matches('React Native', 'React Native Developer'))
        self.assertTrue(search_match.role_matches('React', 'Senior React Developer'))

    def test_language_aliases_and_unknown_language(self):
        p = preferences(languages=['English'])
        job = parsed(candidate())
        job['description'] = 'Wymagany język angielski.'
        self.assertTrue(search_match.matches(job, p))
        job['description'] = 'German required.'
        self.assertEqual(search_match.rejection_reason(job, p), 'language')
        job['description'] = 'Python APIs and automation.'
        self.assertTrue(search_match.matches(job, p))
        self.assertIn('Язык работы явно не указан', search_match.caveats(job, p))
        job.update(role='Python Developer with German', description='English and German communication.')
        self.assertEqual(search_match.rejection_reason(job, p), 'language')

    def test_308_redirect_is_bounded_and_stays_on_public_source_host(self):
        response = io.BytesIO(b'ok')
        error = urllib.error.HTTPError('https://rocketjobs.pl/list', 308, 'Redirect', {'Location': '/list?page=2'}, None)
        with patch.object(portals.urllib.request, 'urlopen', side_effect=[error, response]) as request:
            self.assertEqual(portals.request_text(urllib.request.Request('https://rocketjobs.pl/list')), 'ok')
        self.assertEqual(request.call_args.args[0].full_url, 'https://rocketjobs.pl/list?page=2')
        error = urllib.error.HTTPError('https://rocketjobs.pl/list', 308, 'Redirect', {'Location': 'https://other.test/private'}, None)
        with patch.object(portals.urllib.request, 'urlopen', side_effect=error) as request:
            with self.assertRaises(urllib.error.HTTPError):
                portals.request_text(urllib.request.Request('https://rocketjobs.pl/list'))
            self.assertEqual(request.call_count, 1)

    def test_targeted_queries_rotate_instead_of_truncating_roles(self):
        p = preferences(roles=['Operations coordinator', 'Project coordinator', 'Change manager', 'L&D coordinator'])
        terms = discovery.query_terms(p)
        self.assertIn('operations', terms)
        self.assertIn('operacyjnych', terms)
        first = discovery.portal_queries(p, 0)
        second = discovery.portal_queries(p, discovery.QUERY_BUDGET)
        self.assertLessEqual(len(first), 3 * discovery.QUERY_BUDGET)
        self.assertNotEqual(first, second)
        self.assertTrue(all('keyword' in url for _, url in first))

    def test_pagination_resumes_and_refreshes_first_page(self):
        rows = [dict(slug=str(i)) for i in range(50)]
        def listing(kind, text, **kwargs):
            page = int(text)
            return [dict(slug=str(page) + '-' + row['slug']) for row in rows]
        def read(url, root):
            from urllib.parse import urlsplit, parse_qs
            return parse_qs(urlsplit(url).query).get('page', ['1'])[0]
        with patch.object(portals, 'read', side_effect=read) as reader, patch.object(portals, 'listing', side_effect=listing):
            _, errors, progress = portals.listing_slice('jj', 'https://example.test/jobs', Path('.'))
            self.assertFalse(errors)
            self.assertEqual(progress['cursor'], 4)
            portals.listing_slice('jj', 'https://example.test/jobs', Path('.'), progress['cursor'])
            urls = [call.args[0] for call in reader.call_args_list]
            self.assertEqual(urls, ['https://example.test/jobs', 'https://example.test/jobs?page=2',
                                   'https://example.test/jobs?page=3', 'https://example.test/jobs',
                                   'https://example.test/jobs?page=4', 'https://example.test/jobs?page=5'])

    def test_unrecognized_empty_page_is_error_not_no_jobs(self):
        with patch.object(portals, 'read', return_value='<html>broken response</html>'):
            jobs, errors, _ = portals.listing_slice('jj', 'https://example.test/jobs', Path('.'))
        self.assertEqual(jobs, [])
        self.assertTrue(errors)

    def test_unreadable_detail_is_retriable_instead_of_closed(self):
        with patch.object(portals, 'read', return_value='<html>Missing structured description</html>'):
            with self.assertRaises(ValueError):
                portals.detail('jj', candidate(), Path('.'), preferences(), parse_only=True)

    def test_one_malformed_listing_does_not_discard_the_other_jobs(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            cache = root / 'public'
            cache.mkdir()
            job = candidate()
            discovery.CACHE.clear()
            with patch.object(discovery, 'portal_queries', return_value=[('jj', 'https://example.test/list')]), \
                 patch.object(portals, 'listing_slice', return_value=([{}, job], [], dict(cursor=2, complete=True, pages=1))), \
                 patch.object(portals, 'candidate', side_effect=[ValueError(), job]), \
                 patch.object(portals, 'detail', return_value=parsed(job)):
                jobs, stats = discovery.collect(root, cache, [], preferences())
            self.assertEqual(len(jobs), 1)
            self.assertIn('jj:item:ValueError', stats['errors'])

    def test_cached_matches_count_on_repeat_search_and_are_profile_neutral(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            cache = root / 'public'
            cache.mkdir()
            a, b = root / 'a', root / 'b'
            a.mkdir(); b.mkdir()
            job = candidate()
            result = parsed(job)
            progress = dict(cursor=2, complete=True, pages=1)
            discovery.CACHE.clear()
            with patch.object(discovery, 'portal_queries', return_value=[('jj', 'https://example.test/list')]), \
                 patch.object(portals, 'listing_slice', return_value=([job], [], progress)), \
                 patch.object(portals, 'candidate', side_effect=lambda kind, raw: dict(raw)), \
                 patch.object(portals, 'detail', return_value=result) as detail:
                rejected, _ = discovery.collect(a, cache, [], preferences(technologies=['Ruby'], via_incubator=True))
                matched, first_stats = discovery.collect(b, cache, [], preferences())
                repeated, second_stats = discovery.collect(b, cache, [], preferences())
            self.assertEqual(rejected, [])
            self.assertEqual(len(matched), 1)
            self.assertEqual(len(repeated), 1)
            self.assertEqual(second_stats['matches'], 1)
            self.assertEqual(second_stats['cached_details'], 1)
            self.assertEqual(detail.call_count, 1)
            snapshot = next((cache / 'job-details').glob('*.json')).read_text()
            self.assertNotIn('Ruby', snapshot)
            self.assertNotIn('via_incubator', snapshot)
            self.assertNotIn('инкубатор', matched[0]['note'])

    def test_manual_pagination_does_not_inherit_the_automatic_cursor(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            cache = root / 'public'
            cache.mkdir()
            job = candidate()
            discovery.CACHE.clear()
            def page(kind, url, cache, cursor):
                return [job], [], dict(cursor=cursor + 2, complete=False, pages=3)
            with patch.object(discovery, 'portal_queries', return_value=[('jj', 'https://example.test/list')]), \
                 patch.object(portals, 'listing_slice', side_effect=page) as pages, \
                 patch.object(portals, 'candidate', side_effect=lambda kind, raw: dict(raw)), \
                 patch.object(portals, 'detail', return_value=parsed(job)):
                discovery.collect(root, cache, [], preferences(_search_mode='auto'))
                discovery.collect(root, cache, [], preferences(_search_mode='manual'))
                discovery.collect(root, cache, [], preferences(_search_mode='auto'))
            self.assertEqual([call.args[3] for call in pages.call_args_list], [2, 4])

    def test_replaced_owner_cv_is_parsed_before_job_delivery(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            sender = Mock(return_value=dict(message_id=7))
            app = product.App(root, 'test', sender=sender, sources=[])
            try:
                app.store.ensure(101)
                app.store.update(101, roles=['Python'], paused=False, delivery_all_day=True)
                (root / '.owner-migrated').write_text('101')
                app.store.set_cv(101, dict(file_id='private-test', name='CV.pdf', size=100))
                ctx, _ = app.context(101)
                self.assertFalse(ctx.REQUIRE_CV_SCORE)
                job = parsed(candidate())
                job['description'] *= 10
                digest.ingest(ctx.ROOT, dict(id='sample', checked_at=profiles.now(), multiuser=True, jobs=[job]))
                self.assertIsNone(app.deliver(101))
                cv = app.store.get(101)['cv']
                key = profiles.cv_ref(cv)
                facts = dict(raw_text='Python and English experience. ' * 10, source_version='new', telegram_cv_ref_hash=key)
                app.store.save_cv_analysis(101, key, dict(state='ready', facts=facts))
                self.assertEqual(app.deliver(101), 1)
            finally:
                app.ack_pool.shutdown(wait=True)

    def test_missing_keyword_score_does_not_hide_an_open_job(self):
        with tempfile.TemporaryDirectory() as d:
            app = product.App(Path(d), 'test', sender=Mock(return_value=dict(message_id=7)), sources=[])
            try:
                app.store.ensure(101)
                app.store.update(101, roles=['Python'], paused=False, delivery_all_day=True)
                ctx, config = app.context(101)
                ctx.REQUIRE_CV_SCORE = True
                ctx.CV_FACTS = {'source_version': 'test'}
                digest.ingest(ctx.ROOT, dict(id='sample', checked_at=profiles.now(), multiuser=True, jobs=[parsed(candidate())]))
                with patch.object(app, 'context', return_value=(ctx, config)), patch('cv_scoring.prepare', return_value=[]):
                    self.assertEqual(app.deliver(101), 1)
            finally:
                app.ack_pool.shutdown(wait=True)

    def test_cv_scoring_failure_does_not_stop_delivery(self):
        with tempfile.TemporaryDirectory() as d:
            app = product.App(Path(d), 'test', sender=Mock(return_value=dict(message_id=7)), sources=[])
            try:
                app.store.ensure(101)
                app.store.update(101, roles=['Python'], paused=False, delivery_all_day=True)
                ctx, config = app.context(101)
                ctx.REQUIRE_CV_SCORE = True
                ctx.CV_FACTS = {'source_version': 'test'}
                digest.ingest(ctx.ROOT, dict(id='sample', checked_at=profiles.now(), multiuser=True, jobs=[parsed(candidate())]))
                with patch.object(app, 'context', return_value=(ctx, config)), patch('cv_scoring.prepare', side_effect=ValueError):
                    self.assertEqual(app.deliver(101), 1)
            finally:
                app.ack_pool.shutdown(wait=True)

    def test_engine_upgrade_invalidates_the_automatic_scan_cooldown(self):
        with tempfile.TemporaryDirectory() as d:
            app = product.App(Path(d), 'test', sender=Mock(return_value=dict(message_id=7)), sources=[])
            try:
                app.store.ensure(101)
                app.store.update(101, roles=['Python'], paused=False, delivery_all_day=True)
                stats = dict(checked_at=profiles.now(), errors=[], sources_ok=1)
                with patch.object(discovery, 'collect', return_value=([], stats)) as collect:
                    app.scan_user(101)
                    app.scan_user(101)
                    self.assertEqual(collect.call_count, 1)
                    with patch.object(discovery, 'MATCHER_VERSION', 'next-engine'):
                        app.scan_user(101)
                    self.assertEqual(collect.call_count, 2)
            finally:
                app.ack_pool.shutdown(wait=True)


if __name__ == '__main__':
    unittest.main()
