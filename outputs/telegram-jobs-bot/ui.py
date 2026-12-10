"""Edit existing navigation panels instead of creating a message per click."""
import json
import os
import urllib.error
import threading
import copy

STATE_LOCK = threading.RLock()

HOME = {'inline_keyboard': [[{'text': '📌 Нужно моё действие', 'callback_data': 'track:list:actions:0'}],
                           [{'text': '🟢 Статус', 'callback_data': 'home:status'},
                            {'text': '📒 Мои отклики', 'callback_data': 'track:menu'}],
                           [{'text': 'Логи', 'callback_data': 'logs:open'},
                            {'text': 'Помощь', 'callback_data': 'home:help'}]]}


def check_recipient(bot, config):
    if getattr(bot, 'USER_ID', None) is not None and config.get('chat_id') != bot.USER_ID:
        raise ValueError('Private profile recipient mismatch')
    if getattr(bot, 'USER_ID', None) is not None and bot.ROOT.name != str(bot.USER_ID):
        raise ValueError('Private profile storage mismatch')


def panel(bot, config, sender, text, markup=None, message_id=None, key='dashboard', reuse=True):
    check_recipient(bot, config)
    if getattr(bot, 'MULTIUSER', False):
        markup = copy.deepcopy(markup if markup is not None else HOME)
        # Global navigation lives in the persistent keyboard. Keep contextual
        # back buttons, pagination and confirmation actions on the current panel.
        menu_labels = {'🔎 Найти вакансии', 'Найти вакансии', 'Вакансии', 'Все вакансии', 'К списку', 'Непросмотренные',
                       '👀 Непросмотренные', '⚙️ Параметры поиска', 'Параметры поиска',
                       'Статус', '🟢 Статус', 'Статус бота', 'Проверить бота',
                       'Выключить бота', 'Включить бота', 'Логи', '📋 Логи', 'Помощь'}
        markup['inline_keyboard'] = [
            kept for row in markup.get('inline_keyboard', [])
            if (kept := [button for button in row if button.get('text') not in menu_labels])]
    if getattr(bot, 'MULTIUSER', False) and not getattr(bot, 'ADMIN', False):
        markup = copy.deepcopy(markup or {'inline_keyboard': [[{'text': '⚙️ Параметры поиска', 'callback_data': 'settings:home'}], [{'text': 'Вакансии', 'callback_data': 'feed:list:0'}]]})
        for field in ('inline_keyboard', 'keyboard'):
            if field in markup:
                markup[field] = [[b for b in row if not b.get('callback_data', '').startswith(('home:status', 'repair:', 'logs:', 'admin:')) and b.get('text') not in ('Статус', 'Проверить бота', 'Выключить бота')] for row in markup[field]]
                markup[field] = [row for row in markup[field] if row]
    path = bot.ROOT / '.ui.json'
    with STATE_LOCK:
        state = json.loads(path.read_text()) if path.exists() else {}
    message_id = message_id or (state.get(key) if reuse else None)
    params = {'chat_id': config['chat_id'], 'text': bot.formatted(text),
              'parse_mode': 'HTML', 'reply_markup': markup or HOME,
              'link_preview_options': {'is_disabled': True}}
    result = None
    if message_id:
        try:
            result = sender(config['token'], 'editMessageText', message_id=message_id, **params)
        except urllib.error.HTTPError as error:
            detail = error.read().decode('utf-8', errors='replace').lower()
            if error.code == 400 and 'message is not modified' in detail:
                return
            if error.code != 400 or not any(s in detail for s in
                    ["message can't be edited", 'message to edit not found', 'message_id_invalid']):
                import rescue
                reason = next((code for phrase, code in [("can't parse", 'parse_error'), ('too long', 'message_too_long'), ('button', 'invalid_button')] if phrase in detail), 'telegram_edit_error')
                rescue.record(bot.ROOT, 'editMessageText', error, reason)
                raise
            message_id = None
        except Exception as error:
            import rescue
            rescue.record(bot.ROOT, 'editMessageText', error)
            raise
    if not message_id:
        result = sender(config['token'], 'sendMessage', **params)
    if isinstance(result, dict) and result.get('message_id'):
        with STATE_LOCK:
            state = json.loads(path.read_text()) if path.exists() else {}
            state[key] = result['message_id']
            temp = path.with_suffix('.tmp')
            temp.write_text(json.dumps(state))
            os.chmod(temp, 0o600)
            temp.replace(path)
    return result
