import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import application_docs
import digest
import presentation
import product
import profiles
import ui


class PresentationTests(unittest.TestCase):
    def test_datetime_in_user_timezone_without_iso_noise(self):
        self.assertEqual(presentation.date('2026-12-10T13:45:11.123456Z'), '10 декабря 2026 года в 14:45:11')
        self.assertEqual(presentation.date('2026-12-10'), '10 декабря 2026 года')

    def test_unknown_date_is_not_replaced_by_discovery_date(self):
        self.assertEqual(presentation.publication(dict(published_at=None, published_label='Дата публикации неизвестна; впервые замечена 2026-12-10')), 'Дата публикации неизвестна')

    def test_card_has_clean_date_cv_filename_upload_date_and_clear_status(self):
        text = digest.card(dict(company='Example', role='Frontend', location='Warsaw', format='Hybrid', url='https://example.test/1', published_at='2026-12-10T13:45:11Z'), include_metrics=False,
                           cv_meta=dict(name='Ivan Talkachou - CV.pdf', uploaded_at='2026-12-09T15:36:00Z'))
        self.assertIn('10 декабря 2026 года в 14:45:11', text)
        self.assertIn('Ivan Talkachou - CV.pdf', text)
        self.assertIn('9 декабря 2026 года в 16:36:00', text)
        self.assertIn('Ожидает твоего решения', text)
        self.assertNotIn('Не отмечено', text)

    def test_legacy_cv_does_not_invent_upload_date(self):
        self.assertIn('Дата загрузки не зафиксирована', presentation.cv_line(dict(name='CV.pdf')))

    def test_metrics_does_not_include_removed_boilerplate(self):
        facts = dict(summary='React TypeScript REST', skills=[], roles=[])
        text = application_docs.card_metrics(dict(description='Requirements React TypeScript REST. ' * 20), facts)
        self.assertIn('ATS-ориентир CV:', text)
        self.assertNotIn('Локальное покрытие', text)
        self.assertNotIn('не оценка ATS работодателя', text)


class AdminTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.sender = Mock(return_value={'message_id': 10})
        self.app = product.App(self.root, 'fake', sender=self.sender, sources=[])
        self.app.store.set_role(101, 'admin')
        self.app.store.ensure(202)

    def tearDown(self):
        self.app.ack_pool.shutdown(wait=True)
        self.tmp.cleanup()

    def msg(self, uid, text):
        return dict(update_id=1, message=dict(**{'from': dict(id=uid, first_name='Same', username='same')}, chat=dict(id=uid, type='private'), text=text))

    def callback(self, uid, data):
        return dict(update_id=1, callback_query=dict(id='q', data=data, **{'from': dict(id=uid)}, message=dict(message_id=10, chat=dict(id=uid, type='private'))))

    def test_keyboard_admin_only_and_parameters_for_everyone(self):
        admin = json.dumps(self.app.keyboard(101), ensure_ascii=False)
        user = json.dumps(self.app.keyboard(202), ensure_ascii=False)
        for label in ('Статус', 'Проверить бота', 'Выключить бота'):
            self.assertIn(label, admin)
            self.assertNotIn(label, user)
        self.assertIn('Параметры поиска', user)

    def test_non_admin_cannot_use_admin_commands_or_old_buttons(self):
        for command in ('/status', '/repair', '/stop', '/enable', 'Проверить бота', 'Выключить бота'):
            self.app.handle(self.msg(202, command))
            self.assertIn('только администратору', self.sender.call_args.kwargs['text'])
        for action in ('home:status', 'repair:check', 'repair:restart', 'admin:stop_confirm', 'admin:enable'):
            self.app.handle(self.callback(202, action))
            self.assertIn('только администратору', self.sender.call_args.kwargs['text'])
        self.assertTrue(self.app.service_enabled)

    def test_same_username_never_grants_admin(self):
        self.app.handle(self.msg(101, '/settings'))
        self.app.handle(self.msg(202, '/settings'))
        self.assertTrue(self.app.store.is_admin(101))
        self.assertFalse(self.app.store.is_admin(202))
        with self.assertRaises(ValueError):
            self.app.store.update(202, role='admin')

    def test_user_inline_markup_removes_admin_actions(self):
        ctx, config = self.app.context(202)
        ui.panel(ctx, config, self.sender, 'User menu', digest.HOME)
        self.assertNotIn('home:status', json.dumps(self.sender.call_args.kwargs['reply_markup']))

    def test_admin_stop_needs_confirmation_and_blocks_background_delivery(self):
        self.app.handle(self.msg(101, '/stop'))
        self.assertTrue(self.app.service_enabled)
        self.app.handle(self.callback(101, 'admin:stop_confirm'))
        self.assertFalse(self.app.service_enabled)
        with patch('discovery.collect') as collect, patch('browsing.publish') as publish:
            self.app.scan_once()
            self.app.deliver(202)
            collect.assert_not_called()
            publish.assert_not_called()
        self.app.handle(self.callback(101, 'admin:enable'))
        self.assertTrue(self.app.service_enabled)

    def test_user_pause_affects_only_own_subscription(self):
        for uid in (101, 202):
            self.app.store.update(uid, roles=['Developer'], paused=False)
        self.app.handle(self.msg(202, '/pause'))
        self.assertTrue(self.app.store.get(202)['preferences']['paused'])
        self.assertFalse(self.app.store.get(101)['preferences']['paused'])
        self.assertTrue(self.app.service_enabled)


if __name__ == '__main__':
    unittest.main()
