import copy
import datetime as dt
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import digest
import discovery
import portals
import product
import profiles
import search_match
import search_settings


def prefs(**changes):
    return dict(copy.deepcopy(profiles.DEFAULT), roles=['Developer'], **changes)


class ProfileMatchingTests(unittest.TestCase):
    def test_delivery_window_minutes_timezone_and_midnight(self):
        p = prefs(timezone='Europe/Warsaw', **profiles.parse_text('delivery_window', '9:15 - 18:30'))
        at = lambda hour, minute: dt.datetime(2026, 12, 10, hour, minute, tzinfo=dt.timezone.utc)
        self.assertFalse(profiles.delivery_open(p, at(8, 14)))
        self.assertTrue(profiles.delivery_open(p, at(8, 15)))
        self.assertFalse(profiles.delivery_open(p, at(17, 30)))
        p.update(profiles.parse_text('delivery_window', '22:00–07:00'))
        self.assertTrue(profiles.delivery_open(p, at(21, 0)))
        self.assertTrue(profiles.delivery_open(p, at(1, 0)))
        self.assertFalse(profiles.delivery_open(p, at(6, 0)))
        p['delivery_all_day'] = True
        self.assertTrue(profiles.delivery_open(p, at(12, 0)))
        for value in ('24:00–07:00', '09:00–09:00', '9–18', '12:60–13:00'):
            with self.assertRaises(ValueError):
                profiles.parse_text('delivery_window', value)

    def job(self, **changes):
        return dict(dict(company='Example', role='Senior Python Developer', location='Remote Poland',
                         format='remote', description='Python English APIs', salary='Unknown', contract='Unknown'), **changes)

    def test_other_profession_junior_country_and_below_owner_floor(self):
        p = prefs(levels=['junior'], countries=['DE'], salary_min=2000, currency='EUR', include_unknown_salary=False)
        j = self.job(role='Junior Python Developer', location='Berlin', format='onsite',
                     salary_ranges=[dict(type='permanent', currency='EUR', period='month', **{'from': 2500, 'to': 3500})])
        self.assertTrue(search_match.matches(j, p))

    def test_country_remote_is_not_cross_border(self):
        p = prefs(countries=['PL'], modes=['remote'], remote_europe=True)
        self.assertFalse(search_match.matches(self.job(location='Remote Germany'), p))
        self.assertTrue(search_match.matches(self.job(location='Remote Europe'), p))
        self.assertFalse(search_match.matches(self.job(location='Remote'), p))
        p['remote_europe'] = False
        self.assertFalse(search_match.matches(self.job(location='Remote Europe'), p))

    def test_city_only_for_office_and_hybrid(self):
        p = prefs(cities=['Warsaw'], countries=['PL'])
        self.assertTrue(search_match.matches(self.job(location='Kraków / remote Poland'), p))
        self.assertFalse(search_match.matches(self.job(location='Kraków, Poland', format='hybrid'), p))
        self.assertTrue(search_match.matches(self.job(location='Warszawa (Mazowieckie)', format='office'), p))

    def test_salary_and_contract_must_match_same_variant(self):
        p = prefs(contracts=['b2b'], salary_min=18000, include_unknown_salary=False)
        j = self.job(salary_ranges=[dict(type='b2b', currency='PLN', period='month', **{'from': 10000, 'to': 15000}),
                                   dict(type='permanent', currency='PLN', period='month', **{'from': 18000, 'to': 25000})])
        self.assertFalse(search_match.matches(j, p))
        p['contracts'] = ['uop']
        self.assertTrue(search_match.matches(j, p))

    def test_currency_and_period_not_invented(self):
        p = prefs(salary_min=18000, include_unknown_salary=False)
        self.assertFalse(search_match.matches(self.job(salary='100–200 PLN / hour'), p))
        self.assertFalse(search_match.matches(self.job(salary='80000–100000 EUR / year'), p))
        self.assertTrue(search_match.matches(self.job(salary='216000–240000 PLN / year'), p))
        self.assertFalse(search_match.matches(self.job(salary='20000–25000 PLN'), p))

    def test_salary_overlap_and_unknown_policies(self):
        p = prefs(salary_min=18000, salary_max=22000, include_unknown_salary=False)
        self.assertTrue(search_match.matches(self.job(salary='21000–25000 PLN / month'), p))
        self.assertFalse(search_match.matches(self.job(salary='23000–26000 PLN / month'), p))
        self.assertFalse(search_match.matches(self.job(), p))
        p['include_unknown_salary'] = True
        self.assertTrue(search_match.matches(self.job(), p))

    def test_known_other_contract_not_treated_as_unknown(self):
        p = prefs(contracts=['uz'], include_unknown_contract=True)
        self.assertFalse(search_match.matches(self.job(contract='B2B'), p))
        self.assertTrue(search_match.matches(self.job(contract='umowa zlecenie'), p))
        p['include_unknown_contract'] = False
        self.assertFalse(search_match.matches(self.job(), p))

    def test_multiple_roles_technologies_and_excluded_companies(self):
        p = dict(copy.deepcopy(profiles.DEFAULT), roles=['Python Developer', 'QA'], technologies=['Python', 'API'])
        self.assertTrue(search_match.matches(self.job(description='Python API'), p))
        self.assertFalse(search_match.matches(self.job(description='Python only'), p))
        p['excluded'] = ['Example']
        self.assertFalse(search_match.matches(self.job(description='Python API'), p))

    def test_profile_portal_detail_bypasses_owner_filters(self):
        p = prefs(levels=['junior'], countries=['DE'])
        j = dict(company='Test', role='Junior Python Developer', location='Berlin', remote=False,
                 format='office', level='junior', skills=['Python'], salaries=[], url='https://example.test/1',
                 published_at='', rank_date='', expires=None)
        html = '<script type="application/ld+json">' + json.dumps(dict(**{'@type': 'JobPosting'}, title=j['role'], description='Python API')) + '</script>'
        with patch.object(portals, 'read', return_value=html):
            self.assertIsNotNone(portals.detail('jj', j, Path('.'), p))
            self.assertIsNone(portals.detail('jj', j, Path('.')))

    def test_generic_ats_keeps_junior_python(self):
        raw = dict(title='Junior Python Developer', location=dict(name='Berlin, Germany'),
                   content='Python REST APIs English', absolute_url='https://example.test/job')
        j = discovery.normalize(dict(kind='greenhouse', company='Example'), raw, Path('.'), prefs(countries=['DE']))
        self.assertIsNotNone(j)
        self.assertIsNone(j['published_at'])


class ProductTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.sender = Mock(return_value={'message_id': 10})
        self.app = product.App(self.root, 'fake', sender=self.sender, sources=[])

    def tearDown(self):
        self.app.ack_pool.shutdown(wait=True)
        self.temp.cleanup()

    def message(self, uid, text=None, **extra):
        return dict(update_id=1, message=dict(**{'from': {'id': uid}}, chat=dict(id=uid, type='private'), text=text or '', **extra))

    def callback(self, uid, action):
        return dict(update_id=1, callback_query=dict(id='q', **{'from': {'id': uid}}, data=action,
                    message=dict(message_id=10, chat=dict(id=uid, type='private'))))

    def test_owner_morning_checkpoint_runs_after_scan_failure_and_respects_pause(self):
        for uid in (101, 202):
            self.app.store.ensure(uid)
            self.app.store.update(uid, roles=['Python'], paused=False)
        (self.root / '.owner-migrated').write_text('101')
        with patch.object(self.app, 'scan_user', side_effect=TimeoutError), \
                patch.object(self.app, 'deliver'), patch.object(profiles, 'delivery_open', return_value=True), \
                patch.object(digest, 'morning_checkpoint') as checkpoint:
            self.app.scan_once()
            self.assertEqual(checkpoint.call_count, 1)
            self.assertEqual(checkpoint.call_args.args[1]['chat_id'], 101)
            self.app.store.update(101, paused=True)
            self.app.scan_once()
            self.assertEqual(checkpoint.call_count, 1)

    def test_morning_summary_retries_delivery_and_reports_partial_web_search(self):
        self.app.store.ensure(101)
        ctx, config = self.app.context(101)
        now = dt.datetime(2026, 12, 15, 10, tzinfo=digest.ZONE)
        digest.ingest(ctx.ROOT, dict(id='web', checked_at=now.isoformat(), morning=True,
                                    jobs=[], error='private technical details'))
        scan = dict(checked_at=now.isoformat(), sources_ok=17, sources_total=17,
                    matches=42, unseen_saved=8, errors=[], awaiting_metrics=2)
        with digest.connect(ctx.ROOT) as db:
            db.execute("INSERT INTO meta VALUES('profile-scan',?)", (json.dumps(scan),))
        self.sender.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            digest.morning_checkpoint(ctx, config, now)
        self.sender.side_effect = None
        self.sender.reset_mock()
        digest.morning_checkpoint(ctx, config, now)
        digest.morning_checkpoint(ctx, config, now)
        texts = [call.kwargs['text'] for call in self.sender.call_args_list]
        self.assertEqual(len(texts), 2)
        self.assertIn('ограничениями', texts[0])
        self.assertNotIn('private technical', texts[0])
        self.assertIn('17 из 17', texts[1])
        self.assertIn('сохранённых: 8', texts[1])
        self.assertIn('ожидает описания', texts[1])

    def test_manual_search_guides_unconfigured_user_and_has_menu_button(self):
        self.app.handle(self.message(101, '/search'))
        self.assertFalse(self.app.search_pending(101))
        self.assertIn('Сначала укажи', self.sender.call_args.kwargs['text'])
        self.assertIn('🔎 Найти вакансии', [b['text'] for row in self.app.keyboard(101)['keyboard'] for b in row])

    def test_manual_search_while_paused_outside_hours_and_dedup(self):
        for uid in (101, 202):
            self.app.store.ensure(uid)
            self.app.store.update(uid, roles=['Python'], paused=True)
        self.app.handle(self.message(101, '🔎 Найти вакансии'))
        self.app.handle(self.message(101, '🔎 Найти вакансии'))
        jobs = [dict(company='Example', role='Python Developer', location='Remote Poland', format='remote', url='https://example.test/manual')]
        stats = dict(sources_ok=1, sources_total=1, errors=[], checked_at=profiles.now())
        with patch.object(discovery, 'collect', return_value=(jobs, stats)) as collect, patch.object(profiles, 'delivery_open', return_value=False):
            self.app.scan_once()
            self.app.scan_once()
            self.assertEqual(collect.call_count, 1)
            # A later deliberate search can recheck sources but never redeliver the same jobs.
            path = self.app.store.account_root(101) / '.manual-search.json'
            path.write_text(json.dumps(dict(state='done', requested_at=0)))
            self.app.request_search(101)
            self.app.scan_once()
        messages = [c.kwargs for c in self.sender.call_args_list if 'text' in c.kwargs]
        summaries = [m for m in messages if 'В этом проходе новых' in m['text']]
        self.assertEqual(len(summaries), 1)
        self.assertNotIn('Проверено объявлений', summaries[0]['text'])
        cards = [m for m in messages if '📑 Вакансия' in m['text']]
        self.assertEqual(len(cards), 1)
        self.assertIn('Python Developer', cards[0]['text'])
        self.assertEqual(cards[0]['reply_markup']['inline_keyboard'][0][0]['url'], jobs[0]['url'])
        self.assertTrue(all(m['chat_id'] == 101 for m in messages))
        self.assertTrue(self.app.store.get(101)['preferences']['paused'])
        with digest.connect(self.app.store.account_root(202)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM vacancies').fetchone()[0], 0)

    def test_manual_search_opens_previously_notified_but_unseen_job(self):
        self.app.store.ensure(101)
        self.app.store.update(101, roles=['Python'], paused=True)
        root = self.app.store.account_root(101)
        job = dict(company='Example', role='Python Developer', location='Remote Poland', format='remote', url='https://example.test/unread')
        digest.ingest(root, dict(id='previous', checked_at=profiles.now(), jobs=[job]))
        with digest.connect(root) as db:
            db.execute("UPDATE vacancies SET sent_at=?", (profiles.now(),))
        self.app.request_search(101)
        with patch.object(discovery, 'collect', return_value=([], dict(sources_ok=1, sources_total=1, errors=[], checked_at=profiles.now()))):
            self.app.run_requested_search(101)
        self.assertIn('📑 Вакансия 1 из 1', self.sender.call_args.kwargs['text'])
        self.assertFalse(self.app.search_pending(101))

    def test_manual_search_failure_and_partial_results_are_explicit(self):
        self.app.store.ensure(101)
        self.app.store.update(101, roles=['Python'])
        self.app.request_search(101)
        with patch.object(discovery, 'collect', side_effect=TimeoutError):
            self.app.run_requested_search(101)
        self.assertIn('Не удалось завершить поиск', self.sender.call_args.kwargs['text'])
        path = self.app.store.account_root(101) / '.manual-search.json'
        path.write_text(json.dumps(dict(state='pending', requested_at=0)))
        with patch.object(discovery, 'collect', return_value=([], dict(sources_ok=0, errors=['source'], checked_at=profiles.now()))):
            self.app.run_requested_search(101)
        self.assertIn('части источников', self.sender.call_args.kwargs['text'])
        self.assertNotIn('нет совпадений', self.sender.call_args.kwargs['text'])

    def test_search_result_notification_retries_without_scanning_again(self):
        self.app.store.ensure(101)
        self.app.store.update(101, roles=['Python'])
        self.app.request_search(101)
        with patch.object(self.app, 'scan_user', return_value=dict(matches=0, new=0, errors=[])) as scan:
            self.sender.side_effect = TimeoutError
            with self.assertRaises(TimeoutError):
                self.app.run_requested_search(101)
            self.sender.side_effect = None
            self.app.run_requested_search(101)
            self.assertEqual(scan.call_count, 1)
        self.assertFalse(self.app.search_pending(101))

    def test_custom_delivery_window_saved_per_user(self):
        self.app.store.ensure(202)
        self.app.handle(self.callback(101, 'settings:edit:delivery_window'))
        self.app.handle(self.message(101, '22:15–06:30'))
        saved = self.app.store.get(101)['preferences']
        self.assertEqual((saved['delivery_start'], saved['delivery_end']), ('22:15', '06:30'))
        self.assertFalse(saved['delivery_all_day'])
        self.assertEqual(self.app.store.get(202)['preferences']['delivery_start'], '08:00')

    def test_country_groups_custom_input_and_user_isolation(self):
        self.app.store.ensure(101)
        self.app.store.ensure(202)
        for region in ('pl', 'eu', 'gb'):
            self.app.handle(self.callback(101, 'settings:region:' + region))
        self.assertEqual(set(self.app.store.get(101)['preferences']['countries']), profiles.EU_COUNTRIES | {'GB'})
        self.app.handle(self.callback(101, 'settings:other_countries'))
        self.app.handle(self.message(101, 'США, Канада'))
        chosen = set(self.app.store.get(101)['preferences']['countries'])
        self.assertEqual(chosen, profiles.EU_COUNTRIES | {'GB', 'US', 'CA'})
        self.assertEqual(self.app.store.get(202)['preferences']['countries'], [])
        self.app.handle(self.callback(101, 'settings:region:eu'))
        self.assertEqual(set(self.app.store.get(101)['preferences']['countries']), {'PL', 'GB', 'US', 'CA'})

    def test_country_rest_of_world_and_summary(self):
        self.app.store.ensure(101)
        self.app.store.update(101, countries=['PL'])
        self.app.handle(self.callback(101, 'settings:other_countries'))
        self.app.handle(self.message(101, 'Все'))
        chosen = set(self.app.store.get(101)['preferences']['countries'])
        self.assertEqual(chosen, search_settings.OTHER_COUNTRIES | {'PL'})
        self.assertEqual(search_settings.country_summary(chosen), 'Польша, Остальной мир')
        self.app.handle(self.callback(101, 'settings:other_countries'))
        self.app.handle(self.message(101, '-'))
        self.assertEqual(self.app.store.get(101)['preferences']['countries'], ['PL'])

    def test_exclusion_removal_is_stable_and_clear_requires_confirmation(self):
        for uid in (101, 202):
            self.app.store.ensure(uid)
            self.app.store.update(uid, excluded=['Java', 'PHP'])
        remove = 'settings:excluded_remove:' + search_settings.exclusion_key('Java')
        self.app.handle(self.callback(101, remove))
        self.app.handle(self.callback(101, remove))  # A repeated old click cannot delete PHP.
        self.assertEqual(self.app.store.get(101)['preferences']['excluded'], ['PHP'])
        self.app.handle(self.callback(101, 'settings:excluded:add'))
        self.app.handle(self.message(101, 'Java, PHP'))
        self.assertEqual(self.app.store.get(101)['preferences']['excluded'], ['PHP', 'Java'])
        self.app.handle(self.callback(101, 'settings:excluded:clear'))
        self.assertEqual(self.app.store.get(101)['preferences']['excluded'], ['PHP', 'Java'])
        self.app.handle(self.callback(101, 'settings:excluded:clear_yes'))
        self.assertEqual(self.app.store.get(101)['preferences']['excluded'], [])
        self.assertEqual(self.app.store.get(202)['preferences']['excluded'], ['Java', 'PHP'])

    def test_onboarding_two_users_separate_and_persistent(self):
        self.app.handle(self.message(101, '/start'))
        self.app.handle(self.message(202, '/start'))
        self.app.handle(self.callback(101, 'settings:edit:roles'))
        self.app.handle(self.message(101, 'Python Developer, QA'))
        self.assertEqual(self.app.store.get(101)['preferences']['roles'], ['Python Developer', 'QA'])
        self.assertEqual(self.app.store.get(202)['preferences']['roles'], [])
        self.assertEqual(profiles.Store(self.root).get(101)['preferences']['roles'], ['Python Developer', 'QA'])
        self.assertTrue(self.app.store.get(101)['preferences']['paused'])

    def test_settings_multiple_contracts_and_modes(self):
        self.app.handle(self.message(101, '/start'))
        for action in ('settings:toggle:contracts:uop', 'settings:toggle:contracts:uz', 'settings:toggle:modes:remote'):
            self.app.handle(self.callback(101, action))
        p = self.app.store.get(101)['preferences']
        self.assertEqual(p['contracts'], ['uop', 'uz'])
        self.assertEqual(p['modes'], ['remote'])

    def test_invalid_range_keeps_old_value_and_pending(self):
        self.app.store.ensure(101)
        self.app.store.update(101, salary_min=18000)
        self.app.handle(self.callback(101, 'settings:edit:salary_max'))
        self.app.handle(self.message(101, '12000'))
        self.assertIsNone(self.app.store.get(101)['preferences']['salary_max'])
        self.assertEqual(self.app.store.get(101)['pending'], 'salary_max')
        self.app.handle(self.message(101, '24000'))
        self.assertEqual(self.app.store.get(101)['preferences']['salary_max'], 24000)

    def test_pause_one_user_never_stops_others(self):
        for uid in (101, 202):
            self.app.store.ensure(uid)
            self.app.store.update(uid, roles=['Developer'], paused=False)
        self.app.handle(self.message(101, '/pause'))
        self.assertTrue(self.app.store.get(101)['preferences']['paused'])
        self.assertFalse(self.app.store.get(202)['preferences']['paused'])

    def test_start_search_requires_roles(self):
        self.app.handle(self.message(101, '/start'))
        self.app.handle(self.callback(101, 'settings:pause'))
        self.assertTrue(self.app.store.get(101)['preferences']['paused'])

    def test_groups_and_spoofed_owner_rejected(self):
        update = self.message(101, '/start')
        update['message']['chat']['type'] = 'group'
        self.app.handle(update)
        self.assertEqual(self.app.store.users(), [])
        update['message']['chat']['type'] = 'private'
        update['message']['chat']['id'] = 202
        self.app.handle(update)
        self.assertEqual(self.app.store.users(), [])

    def test_cv_private_retrieval_replacement_and_no_other_user_id(self):
        doc = dict(file_id='private-101', file_name='CV.pdf', mime_type='application/pdf', file_size=100)
        self.app.handle(self.message(101, document=doc))
        self.app.handle(self.message(202, '/start'))
        self.app.handle(self.callback(202, 'settings:download'))
        self.assertFalse(any(c.args[1] == 'sendDocument' for c in self.sender.call_args_list))
        self.app.handle(self.callback(101, 'settings:download'))
        sent = [c for c in self.sender.call_args_list if c.args[1] == 'sendDocument'][-1]
        self.assertEqual(sent.kwargs['chat_id'], 101)
        self.assertEqual(sent.kwargs['document'], 'private-101')
        doc.update(file_id='new-private-101', file_name='new-CV.pdf')
        self.app.handle(self.message(101, document=doc))
        self.assertEqual(self.app.store.get(101)['cv']['file_id'], 'new-private-101')
        self.assertIsNone(self.app.store.get(202)['cv'])

    def test_bad_cv_keeps_previous(self):
        self.app.handle(self.message(101, document=dict(file_id='cv', file_name='CV.pdf', mime_type='application/pdf', file_size=100)))
        for name, size in [('CV.exe', 100), ('CV.pdf', 20*1024*1024)]:
            self.app.handle(self.message(101, document=dict(file_id='bad', file_name=name, mime_type='application/pdf', file_size=size)))
        self.assertEqual(self.app.store.get(101)['cv']['file_id'], 'cv')

    def test_user_paths_and_settings_callbacks_cannot_escape(self):
        for uid in ('../202', -1, True, 0):
            with self.assertRaises(ValueError):
                self.app.store.account_root(uid)
        self.app.store.ensure(101)
        with self.assertRaises(ValueError):
            self.app.handle(self.callback(101, 'settings:edit:202'))

    def test_collection_callback_other_user_cannot_read_card(self):
        a, config = self.app.context(101)
        b, _ = self.app.context(202)
        digest.ingest(a.ROOT, dict(id='seed', checked_at=profiles.now(), jobs=[dict(company='PrivateCompany', role='Developer', url='https://example.test/secret', location='Poland')]))
        import browsing
        with digest.connect(a.ROOT) as db:
            cid = browsing.create(a.ROOT, db.execute('SELECT * FROM vacancies').fetchall())
        with self.assertRaises(ValueError):
            self.app.handle(self.callback(202, 'browse:open:' + cid + ':0'))
        self.assertFalse(any('PrivateCompany' in c.kwargs.get('text', '') for c in self.sender.call_args_list))

    def test_old_document_button_never_uses_owner_cv(self):
        with patch('application_docs.request') as request:
            self.app.handle(self.callback(101, 'browse:cv:oldcollection:0'))
            request.assert_not_called()

    def test_scanning_profiles_changes_real_results_and_dedup_is_per_user(self):
        for uid in (101, 202):
            self.app.store.ensure(uid)
            self.app.store.update(uid, roles=['Python'], paused=False, delivery_all_day=True)
        jobs = [dict(company='Example', role='Python Developer', location='Remote Poland', format='remote', url='https://example.test/1', published_at=profiles.now())]
        def result(*args):
            return jobs, dict(sources_ok=1, sources_total=1, candidates=5, detail_checked=1, matches=1,
                              detail_remaining=0, errors=[], checked_at=profiles.now())
        with patch.object(discovery, 'collect', side_effect=result) as collect:
            self.app.scan_once()
        self.assertEqual(collect.call_count, 2)
        for uid in (101, 202):
            with digest.connect(self.app.store.account_root(uid)) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM vacancies').fetchone()[0], 1)
        notified = [c.kwargs['chat_id'] for c in self.sender.call_args_list if 'Нов' in c.kwargs.get('text', '')]
        self.assertEqual(sorted(notified), [101, 202])

    def test_changed_profile_discards_inflight_search(self):
        self.app.store.ensure(101)
        self.app.store.update(101, roles=['Python'], paused=False, delivery_all_day=True)
        def result(*args):
            self.app.store.update(101, roles=['Java'])
            return [dict(company='Example', role='Python Developer', url='https://example.test/1', location='Poland')], dict(checked_at=profiles.now())
        with patch.object(discovery, 'collect', side_effect=result):
            self.app.scan_user(101)
        with digest.connect(self.app.store.account_root(101)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM vacancies').fetchone()[0], 0)

    def test_owner_migration_once_keeps_history_and_later_settings(self):
        old = self.root / 'old'
        old.mkdir()
        digest.ingest(old, dict(id='old', checked_at=profiles.now(), jobs=[dict(company='Owner', role='React', url='https://example.test/1', location='Warsaw')]))
        self.app.migrate_owner(old, 101)
        self.app.store.update(101, roles=['Java'])
        self.app.migrate_owner(old, 101)
        self.assertEqual(self.app.store.get(101)['preferences']['roles'], ['Java'])
        with digest.connect(self.app.store.account_root(101)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM vacancies').fetchone()[0], 1)
        with digest.connect(self.app.store.account_root(202)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM vacancies').fetchone()[0], 0)


class ProfileEdgeTests(unittest.TestCase):
    def test_product_and_learning_roles_are_or_not_developer_only(self):
        p = dict(copy.deepcopy(profiles.DEFAULT), roles=['Product Manager', 'L&D'])
        for title in ['Product Manager', 'Learning & Development Specialist', 'Learning and Development Coordinator', 'LND Specialist']:
            self.assertTrue(search_match.matches(dict(company='Example', role=title, location='Warsaw'), p), title)
        for title in ['React Developer', 'Project Manager', 'Technical Support']:
            self.assertFalse(search_match.matches(dict(company='Example', role=title, location='Warsaw'), p), title)

    def test_rocket_listing_and_detail_use_correct_domain_and_no_it_gate(self):
        raw = dict(companyName='Example', title='Learning & Development Specialist', city='Warszawa',
                   workplaceType='hybrid', experienceLevel='mid', slug='example-ld-specialist', requiredSkills=['HR'])
        p = dict(copy.deepcopy(profiles.DEFAULT), roles=['L&D'])
        j = portals.candidate('rocket', raw)
        self.assertEqual(j['url'], 'https://rocketjobs.pl/oferta-pracy/example-ld-specialist')
        html = '<script type="application/ld+json">' + json.dumps(dict(**{'@type': 'JobPosting'}, title=raw['title'], description='Learning and development. HR training and onboarding.')) + '</script>'
        with patch.object(portals, 'read', return_value=html):
            result = portals.detail('rocket', j, Path('.'), p)
        self.assertIsNotNone(result)
        self.assertIn('RocketJobs', result['note'])

    def test_role_spelling_and_any_technology(self):
        p = dict(copy.deepcopy(profiles.DEFAULT), roles=['Frontend'], technologies=['React', 'Angular'], technology_match='any')
        j = dict(role='Senior Front-end Engineer', company='Example', location='Warsaw', description='React TypeScript')
        self.assertTrue(search_match.matches(j, p))
        p['technology_match'] = 'all'
        self.assertFalse(search_match.matches(j, p))

    def test_unknown_policies_without_salary_bounds(self):
        p = prefs(include_unknown_salary=False)
        j = dict(role='Developer', company='Example', location='Warsaw')
        self.assertFalse(search_match.matches(j, p))
        j['salary'] = '18000–25000 PLN / month'
        self.assertTrue(search_match.matches(j, p))
        p['include_unknown_contract'] = False
        self.assertFalse(search_match.matches(j, p))
        j['contract'] = 'UoP'
        self.assertTrue(search_match.matches(j, p))

    def test_invalid_country_and_nonfinite_salary_are_rejected(self):
        p = prefs(countries=['ZZ'])
        with self.assertRaises(ValueError):
            profiles.validate(p)
        with self.assertRaises(ValueError):
            profiles.validate(prefs(salary_min=float('nan')))
        self.assertEqual(profiles.parse_text('countries', 'Польша, DE, Poland')['countries'], ['PL', 'DE'])

    def test_known_bad_salary_not_rescued_by_unknown_other_bound(self):
        p = prefs(salary_min=18000, salary_max=25000, include_unknown_salary=True)
        j = dict(role='Developer', company='Example', location='Warsaw',
                 salary_ranges=[dict(type='b2b', currency='PLN', period='month', to=12000)])
        self.assertFalse(search_match.matches(j, p))

    def test_product_cards_do_not_read_another_persons_cv(self):
        with patch('builtins.__import__', wraps=__import__) as importer:
            text = digest.card(dict(company='Example', role='Developer', location='Poland', url='https://example.test/1'), include_metrics=False)
            self.assertFalse(any(c.args[0] == 'application_docs' for c in importer.call_args_list))
            self.assertNotIn('ATS', text)


if __name__ == '__main__':
    unittest.main()
