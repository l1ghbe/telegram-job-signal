import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
import urllib.error

import tracker
import ui
import review


class PanelTests(unittest.TestCase):
    def test_vacancy_has_short_scannable_sections(self):
        job = {'company': 'Demo', 'role': 'Senior React', 'url': 'https://example.com',
               'salary': '23–32k PLN + VAT', 'expectations': '26k PLN + VAT',
               'responsibilities': 'Long responsibility. ' * 100}
        text = review.card(job)
        for title in ['💰 ДЕНЬГИ И ДОГОВОР', '📍 ФОРМАТ РАБОТЫ', '🛠 СТЕК И УРОВЕНЬ',
                      '🎯 ЧЕМ ЗАНИМАТЬСЯ', '✅ ПОЧЕМУ ПОДХОДИТ', '⚠️ УТОЧНИТЬ']:
            self.assertIn(title, text)
        self.assertLess(len(text), 2000)
        self.assertIn('26k PLN + VAT', text)
    def test_explicit_open_does_not_silently_edit_old_panel(self):
        with tempfile.TemporaryDirectory() as d:
            bot = SimpleNamespace(ROOT=Path(d), formatted=lambda x: x)
            (bot.ROOT / '.ui.json').write_text(json.dumps({'dashboard': 39}))
            calls = []
            def sender(token, method, **params):
                calls.append(method)
                return {'message_id': 100}
            ui.panel(bot, {'token': 'fake', 'chat_id': 7}, sender, 'Open menu', reuse=False)
            self.assertEqual(calls, ['sendMessage'])
            ui.panel(bot, {'token': 'fake', 'chat_id': 7}, sender, 'Filter', message_id=100)
            self.assertEqual(calls, ['sendMessage', 'editMessageText'])
    def test_repeat_navigation_edits_same_message(self):
        with tempfile.TemporaryDirectory() as d:
            bot = SimpleNamespace(ROOT=Path(d), formatted=lambda x: x)
            calls = []
            def sender(token, method, **params):
                calls.append((method, params))
                return {'message_id': 123}
            config = {'token': 'fake', 'chat_id': 7}
            ui.panel(bot, config, sender, 'First')
            ui.panel(bot, config, sender, 'Second')
            self.assertEqual([m for m, _ in calls], ['sendMessage', 'editMessageText'])
            self.assertEqual(calls[1][1]['message_id'], 123)

    def test_unchanged_edit_creates_no_new_message(self):
        with tempfile.TemporaryDirectory() as d:
            bot = SimpleNamespace(ROOT=Path(d), formatted=lambda x: x)
            calls = []
            def sender(token, method, **params):
                calls.append(method)
                raise urllib.error.HTTPError('https://example.invalid', 400, 'bad', {},
                    io.BytesIO(b'{"description":"Bad Request: message is not modified"}'))
            ui.panel(bot, {'token': 'fake', 'chat_id': 7}, sender, 'Same', message_id=123)
            self.assertEqual(calls, ['editMessageText'])

    def test_ten_records_render_one_edited_message(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            bot = SimpleNamespace(ROOT=root, OUTBOX=root / 'work' / 'telegram-outbox', formatted=lambda x: x)
            db = tracker.store(bot)
            for i in range(12):
                db.upsert({'company': 'Company ' + str(i), 'role': 'Frontend', 'url': 'https://example.com/' + str(i)})
            calls = []
            def sender(token, method, **params):
                calls.append((method, params))
                return {'message_id': 123}
            query = {'id': 'q', 'from': {'id': 7}, 'message': {'message_id': 123, 'chat': {'id': 7, 'type': 'private'}},
                     'data': 'track:list:all:0'}
            tracker.callback(bot, {'token': 'fake', 'chat_id': 7}, query, sender)
            self.assertEqual([m for m, _ in calls], ['answerCallbackQuery', 'editMessageText'])
            self.assertEqual(len(calls[1][1]['reply_markup']['inline_keyboard']), 14)


if __name__ == '__main__':
    unittest.main()
