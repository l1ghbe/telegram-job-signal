import json
from pathlib import Path
import tempfile
import unittest
import urllib.error
import datetime as dt
import hashlib
from unittest.mock import patch

import bot


class CommandTests(unittest.TestCase):
    def test_changed_already_delivered_report_does_not_block_other_reports(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            outbox = root / 'outbox'
            outbox.mkdir()
            (outbox / '2026-11-02--answer-old.txt').write_text('Updated after delivery')
            (outbox / '2026-11-02--answer-new.txt').write_text('New result')
            state = {'2026-11-02--answer-old.txt': {'digest': hashlib.sha256(b'Old').hexdigest(), 'done': True, 'next': 1}}
            calls = []
            def sender(*args, **params):
                calls.append(params['text'])
            with patch.object(bot, 'OUTBOX', outbox), patch.object(bot, 'LOCAL_OUTBOX', root / 'other'), \
                 patch.object(bot, 'STATE', root / 'state.json'), patch.object(bot.time, 'sleep'):
                count = bot.deliver({'token': 'fake', 'chat_id': 7}, state,
                                    dt.datetime(2026, 11, 2, 15, 0), sender)
            self.assertEqual(count, 1)
            self.assertEqual(len(calls), 1)
    def test_field_reply_uses_separate_background_question_state(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            control = root / '.control.json'
            control.write_text(json.dumps({'menu_version': 9}))
            qstate = root / '.question-state.json'
            qstate.write_text(json.dumps({'question_messages': {'99': 'salary'}}))
            questions, answers = root / 'questions', root / 'answers'
            questions.mkdir()
            (questions / 'salary.json').write_text(json.dumps({'company': 'Demo', 'role': 'Frontend', 'field': 'Salary'}))
            def sender(token, method, **params):
                if method == 'getUpdates':
                    return [{'update_id': 9, 'message': {'from': {'id': 7}, 'chat': {'id': 7, 'type': 'private'},
                             'text': '26000 PLN', 'reply_to_message': {'message_id': 99}}}]
                return True
            with patch.object(bot, 'ROOT', root), patch.object(bot, 'CONTROL', control), \
                 patch.object(bot, 'QUESTION_STATE', qstate), patch.object(bot, 'QUESTIONS', questions), \
                 patch.object(bot, 'ANSWERS', answers):
                bot.commands({'token': 'fake', 'chat_id': 7}, sender=sender)
            self.assertEqual(json.loads((answers / 'salary.json').read_text())['answer'], '26000 PLN')
            self.assertEqual(json.loads(qstate.read_text())['question_messages'], {'99': 'salary'})
    def test_expired_callback_ack_does_not_raise(self):
        expired = urllib.error.HTTPError('https://example.invalid', 400, 'Expired query', {}, None)
        with patch.object(bot.urllib.request, 'urlopen', side_effect=expired):
            self.assertFalse(bot.api('fake', 'answerCallbackQuery', callback_query_id='expired'))

    def test_applications_and_status_survive_one_failed_action(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            control = root / '.control.json'
            control.write_text(json.dumps({'menu_version': 9}))
            updates = [{'update_id': i, 'message': {'from': {'id': 7},
                        'chat': {'id': 7, 'type': 'private'}, 'text': command}}
                       for i, command in enumerate(['Мои отклики', '/status'], 1)]
            replies = []
            def sender(token, method, **params):
                if method == 'getUpdates':
                    return updates
                if method == 'sendMessage':
                    replies.append(params['text'])
                return True
            with patch.object(bot, 'ROOT', root), patch.object(bot, 'CONTROL', control), \
                    patch.object(bot.tracker, 'show_menu', side_effect=TimeoutError):
                bot.commands({'token': 'fake', 'chat_id': 7}, sender=sender)
            self.assertTrue(any('НА СВЯЗИ' in text for text in replies))
            self.assertEqual(json.loads(control.read_text())['offset'], 3)

    def test_actual_applications_button_empty_database(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            control = root / '.control.json'
            control.write_text(json.dumps({'menu_version': 9}))
            replies = []
            def sender(token, method, **params):
                if method == 'getUpdates':
                    return [{'update_id': 5, 'message': {'from': {'id': 7},
                             'chat': {'id': 7, 'type': 'private'}, 'text': 'Мои отклики'}}]
                replies.append(params)
                return True
            with patch.object(bot, 'ROOT', root), patch.object(bot, 'CONTROL', control), \
                    patch.object(bot, 'OUTBOX', root / 'work' / 'telegram-outbox'):
                bot.commands({'token': 'fake', 'chat_id': 7}, sender=sender)
            self.assertIn('Всего: 0', replies[0]['text'])
            self.assertIn('inline_keyboard', replies[0]['reply_markup'])


if __name__ == '__main__':
    unittest.main()
