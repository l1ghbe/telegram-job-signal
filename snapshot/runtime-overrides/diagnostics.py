"""User-readable local health, per-attempt alerts, and a Telegram log screen."""
import datetime as dt
import hashlib
import json
import threading
import ui
import progress

LOCK = threading.RLock()


def read(path, default):
    return json.loads(path.read_text()) if path.exists() else default


def record(bot, stage, state, error=None):
    path = bot.ROOT / '.health.json'
    with LOCK:
        data = read(path, {'errors': []})
        stages = data.setdefault('stages', {})
        previous = stages.get(stage, {})
        stages[stage] = {'state': state, 'at': progress.timestamp()}
        if state == 'running' and previous.get('incident'):
            stages[stage]['incident'] = previous['incident']
        data.update(heartbeat_at=progress.timestamp(), stage=stage, state=state)
        if error:
            stages[stage].update(error=type(error).__name__, incident=previous.get('incident') or progress.timestamp())
            data['errors'].append({'at': progress.timestamp(), 'stage': stage,
                'type': type(error).__name__, 'errno': getattr(error, 'errno', None)})
            data['errors'] = data['errors'][-10:]
        progress.save(path, data)


def latest_runs(bot):
    latest = {}
    for path in (bot.ROOT / 'exchange/progress').glob('*.json'):
        data = read(path, {})
        jid = data.get('job_id')
        if jid and data.get('started_at', '') >= latest.get(jid, {}).get('started_at', ''):
            data['_attempt'] = data.get('attempt_id') or path.stem
            latest[jid] = data
    return latest


def notification_key(data, kind):
    identity = [data.get('job_id'), data.get('_attempt'), data.get('started_at'),
                data.get('finished_at') if kind == 'final' else None, kind]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def notify(bot, config, sender=None):
    """Runs on command polling as well as maintenance; one final alert per attempt."""
    sender = sender or bot.api
    path = bot.ROOT / '.notifications.json'
    # The command thread owns delivery, so a delayed background scan cannot suppress it.
    state = read(path, {})
    for jid, data in latest_runs(bot).items():
        if data.get('finished_at'):
            kind = 'final'
            text = '📬 РЕЗУЛЬТАТ ОБРАБОТКИ\n\n' + progress.render(data)
        else:
            heartbeat = data.get('heartbeat_at') or data.get('started_at')
            if not heartbeat:
                continue
            age = (dt.datetime.now(progress.ZONE) - dt.datetime.fromisoformat(heartbeat)).total_seconds()
            if age >= 90:
                kind = 'stale'
                text = ('⚠️ НЕТ СИГНАЛА ИСПОЛНИТЕЛЯ\n\n' + data.get('company', '') + ' · ' + data.get('role', '')
                        + '\nБолее 90 секунд без обновления. Выполнение могло прерваться. '
                        'Отправка не подтверждена; повторную заявку автоматически не запускаю.')
            else:
                elapsed = (dt.datetime.now(progress.ZONE) - dt.datetime.fromisoformat(data['started_at'])).total_seconds()
                kind = 'started' if elapsed < 120 else 'running-' + str(int(elapsed // 120))
                text = ('🚀 ОБРАБОТКА НАЧАЛАСЬ' if kind == 'started' else '⏳ ОБРАБОТКА ПРОДОЛЖАЕТСЯ')
                text += '\n\n' + progress.render(data)
        key = notification_key(data, kind)
        if state.get(key):
            continue
        sender(config['token'], 'sendMessage', chat_id=config['chat_id'],
               text=bot.formatted(text[:3500]), parse_mode='HTML',
               reply_markup={'inline_keyboard': [[{'text': 'Логи и диагностика', 'callback_data': 'logs:open'}],
                              [{'text': 'Открыть заявку', 'callback_data': 'track:job:' + jid}]]})
        state[key] = progress.timestamp()
        progress.save(path, state)
    health = read(bot.ROOT / '.health.json', {})
    runs = latest_runs(bot)
    for answer_path in (bot.ROOT / 'exchange/answers').glob('*.json'):
        answer = read(answer_path, {})
        if answer.get('status') not in ('queued', 'running'):
            continue
        since = answer.get('started_at') or answer.get('answered_at')
        if not since or (dt.datetime.now(progress.ZONE) - dt.datetime.fromisoformat(since)).total_seconds() < 60:
            continue
        jid = answer.get('job_id')
        if jid in runs and runs[jid].get('_attempt') == answer_path.stem:
            continue
        key = 'no-executor:' + answer_path.stem + ':' + since
        if state.get(key):
            continue
        question = answer.get('question', {})
        sender(config['token'], 'sendMessage', chat_id=config['chat_id'],
               text=bot.formatted('⚠️ ИСПОЛНИТЕЛЬ НЕ ПОДТВЕРДИЛ ЗАПУСК\n\n'
                   + question.get('company', '') + ' · ' + question.get('role', '')
                   + '\nЗапрос сохранён более минуты назад, но событий запуска нет. '
                   'Заявка не считается отправленной. Подробности доступны в «Логи».'), parse_mode='HTML',
               reply_markup={'inline_keyboard': [[{'text': 'Логи', 'callback_data': 'logs:open'}]]})
        state[key] = progress.timestamp()
        progress.save(path, state)
    for stage, incident in health.get('stages', {}).items():
        if incident.get('state') != 'error':
            continue
        key = 'health:' + stage + ':' + str(incident.get('incident'))
        if state.get(key):
            continue
        sender(config['token'], 'sendMessage', chat_id=config['chat_id'],
               text=bot.formatted('⚠️ СБОЙ В БОТЕ\n\nЭтап: ' + stage + '\nОшибка: '
                    + incident.get('error', 'Неизвестна') + '\nОстальные этапы продолжают работать. Подробности — в «Логи».'),
               parse_mode='HTML', reply_markup={'inline_keyboard': [[{'text': 'Логи', 'callback_data': 'logs:open'}]]})
        state[key] = progress.timestamp()
        progress.save(path, state)


def screen(bot):
    health = read(bot.ROOT / '.health.json', {})
    text = '🧾 ЛОГИ И ДИАГНОСТИКА\n\nБот отвечает: ' + progress.timestamp()[11:19] + ' · Варшава'
    text += '\nФоновый этап: ' + health.get('stage', 'Ещё нет данных')
    text += '\nПоследний сигнал фона: ' + str(health.get('heartbeat_at', 'Не получен'))
    runs = sorted(latest_runs(bot).values(), key=lambda d: d.get('started_at', ''), reverse=True)
    for data in runs[:3]:
        text += '\n\n' + progress.render(data)[:850]
    errors = health.get('errors', [])[-3:]
    if errors:
        text += '\n\n⚠️ ПОСЛЕДНИЕ ОШИБКИ БОТА'
        for error in errors:
            text += '\n' + error['at'][11:19] + ' · ' + error['stage'] + ' · ' + error['type']
    if not runs:
        text += '\n\nЗарегистрированных запусков пока нет.'
    text += '\n\nЕсли ноутбук спит или без интернета, бот не сможет доставлять сообщения до восстановления связи.'
    return text[:3500]


def show(bot, config, sender, message_id=None):
    ui.panel(bot, config, sender, screen(bot), {'inline_keyboard': [
        [{'text': 'Обновить логи', 'callback_data': 'logs:open'}],
        [{'text': 'Нужно моё действие', 'callback_data': 'track:list:actions:0'}]]},
        message_id=message_id, reuse=message_id is not None)


def callback(bot, config, query, sender):
    if (query.get('from', {}).get('id') != config['chat_id']
        or query.get('message', {}).get('chat', {}).get('id') != config['chat_id']
        or query.get('message', {}).get('chat', {}).get('type') != 'private'):
        return
    sender(config['token'], 'answerCallbackQuery', callback_query_id=query['id'], text='Диагностика обновлена')
    show(bot, config, sender, query.get('message', {}).get('message_id'))
