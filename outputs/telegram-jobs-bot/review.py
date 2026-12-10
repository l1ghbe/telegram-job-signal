"""Owner-only per-job approval buttons. No model or network calls at import time."""
import datetime as dt
import json
import re
from pathlib import Path
import tracker
import ui
import threading
import uuid
import cancellation

STATE_LOCK = threading.RLock()


def read(path, default):
    return json.loads(path.read_text()) if path.exists() else default


def normalize(company):
    return ' '.join(company.casefold().split())


def card(job, details=False):
    def short(key, fallback, limit=190):
        value = ' '.join(str(job.get(key) or fallback).split())
        return value if len(value) <= limit else value[:limit - 1].rsplit(' ', 1)[0] + '…'
    text = ('💼 ' + job['company'] + ' · ' + job['role'] + '\n\n'
            + '💰 ДЕНЬГИ И ДОГОВОР\n'
            + 'Вилка: ' + short('salary', 'Не опубликована') + '\n'
            + 'Ожидания: ' + short('expectations', 'Уточнить') + '\n'
            + 'Договор: ' + short('contract', 'Не указан', 110) + '\n\n'
            + '📍 ФОРМАТ РАБОТЫ\n'
            + short('location', 'Уточнить локацию', 100) + '\n'
            + short('format', 'Формат не указан', 150) + '\n\n'
            + '🛠 СТЕК И УРОВЕНЬ\n'
            + short('stack', 'См. описание', 120) + ' · ' + short('level', 'Уточнить', 100) + '\n\n'
            + '🎯 ЧЕМ ЗАНИМАТЬСЯ\n' + short('responsibilities', 'См. описание', 220) + '\n\n'
            + '✅ ПОЧЕМУ ПОДХОДИТ\n' + short('match', 'См. описание', 220) + '\n\n'
            + '⚠️ УТОЧНИТЬ\n' + short('caveats', 'Нет подтверждённых замечаний', 250))
    if details:
        text += '\n\n📌 ПОДРОБНОСТИ\n' + job.get('details', 'Все проверенные условия приведены выше; полное описание по ссылке.')
    return text[:2900] + '\n\n' + job['url'][:500]


def buttons(job_id):
    return {'inline_keyboard': [[
        {'text': '✅ Откликнуться', 'callback_data': 'apply:' + job_id},
        {'text': 'Пропустить', 'callback_data': 'skip:' + job_id}], [
        {'text': 'Подробнее', 'callback_data': 'details:' + job_id},
        {'text': 'Ещё вакансии', 'callback_data': 'more:' + job_id}],
        [{'text': '← Список вакансий', 'callback_data': 'track:list:inbox:0'}]]}


def send_cards(bot, config):
    state_path = bot.ROOT / '.review.json'
    with STATE_LOCK:
        state = read(state_path, {})
    today = dt.datetime.now(bot.WARSAW).date().isoformat()
    if state.get('batch_date') == today and not state.get('more'):
        return
    directory = bot.OUTBOX.parent / 'telegram-jobs'
    blocked = read(bot.ROOT / 'company-blocklist.json', [])
    sent = state.setdefault('sent', [])
    jobs = []
    for path in directory.glob('*.json'):
        if not re.fullmatch(r'[a-f0-9]{24}', path.stem) or path.stem in sent:
            continue
        job = read(path, {})
        if not all(isinstance(job.get(k), str) and job[k] for k in ['company', 'role', 'url']):
            continue
        tracker.store(bot).upsert(job, path.stem)
        if normalize(job['company']) in blocked:
            continue
        if job.get('date', today) > today:
            continue
        jobs.append((path.stem, job))
    jobs.sort(key=lambda item: (item[1].get('rank', 9999), item[0]))
    # Don't consume today's batch before the search produces any cards.
    if not jobs:
        if state.get('more'):
            bot.api(config['token'], 'sendMessage', chat_id=config['chat_id'], text='📌 Других новых карточек пока нет.')
            with STATE_LOCK:
                latest = read(state_path, {})
                latest['more'] = False
                bot.save(state_path, latest)
        return
    batch = jobs[:10]
    text = '💼 ПОДБОРКА ВАКАНСИЙ · ' + today + '\n\nВыбери вакансию. Этот список доступен через кнопку «Вакансии».'
    keyboard = []
    for number, (jid, job) in enumerate(batch, 1):
        text += ('\n\n' + str(number) + '. ' + job['company'][:50] + ' · ' + job['role'][:65]
                 + '\n' + job.get('salary', 'Зарплата не указана')[:80])
        keyboard.append([{'text': str(number) + '. ' + job['company'][:40], 'callback_data': 'track:job:' + jid}])
    keyboard.append([{'text': 'Все непросмотренные', 'callback_data': 'track:list:inbox:0'}])
    if len(jobs) > 10:
        keyboard.append([{'text': 'Следующие 10 →', 'callback_data': 'more:' + batch[-1][0]}])
    ui.panel(bot, config, bot.api, text, {'inline_keyboard': keyboard},
             state.pop('batch_message_id', None), key='daily-' + today, reuse=False)
    with STATE_LOCK:
        latest = read(state_path, {})
        latest_sent = latest.setdefault('sent', [])
        latest_sent.extend(jid for jid, _ in batch if jid not in latest_sent)
        latest.update(batch_date=today, more=False)
        latest.pop('batch_message_id', None)
        bot.save(state_path, latest)


def callback(bot, config, query, sender):
    with STATE_LOCK:
        return _callback(bot, config, query, sender)


def _callback(bot, config, query, sender):
    message = query.get('message', {})
    authorized = (query.get('from', {}).get('id') == config['chat_id']
                  and message.get('chat', {}).get('id') == config['chat_id']
                  and message.get('chat', {}).get('type') == 'private')
    if not authorized:
        sender(config['token'], 'answerCallbackQuery', callback_query_id=query['id'], text='Недоступно')
        return
    parts = query.get('data', '').split(':')
    if len(parts) < 2 or not re.fullmatch(r'[a-f0-9]{24}', parts[1]):
        return
    action, jid = parts[:2]
    state_path = bot.ROOT / '.review.json'
    state = read(state_path, {})
    # A sent card already has a durable local snapshot. Never hydrate a cloud
    # Documents file in response to a button press.
    row = tracker.store(bot).get(jid)
    job = json.loads(row['details']) if row else None
    if not job:
        job_path = bot.OUTBOX.parent / 'telegram-jobs' / (jid + '.json')
        job = read(job_path, None)
    if not job:
        sender(config['token'], 'answerCallbackQuery', callback_query_id=query['id'], text='Карточка недоступна')
        return
    decisions = state.setdefault('decisions', {})
    current = decisions.get(jid)
    markup = None
    if action == 'details':
        reply = card(job, details=True)
    elif action == 'more':
        state['more'] = True
        if message.get('message_id'):
            state['batch_message_id'] = message['message_id']
        reply = '🔎 Покажу следующую подборку.'
    elif action == 'apply':
        if cancellation.blocked(bot.ROOT, jid, job['url']):
            reply = '⏹ Отклик отменён. Старые кнопки не возобновят подачу.'
        elif current:
            reply = '📌 Выбор уже сохранён: ' + current + '. Повторную заявку не создаю.'
        elif normalize(job['company']) in read(bot.ROOT / 'company-blocklist.json', []):
            reply = '📌 Компания исключена. Для отклика сначала измени правило в Codex.'
        else:
            decisions[jid] = 'approved'
            # Persist authorization before queueing the job.
            bot.save(state_path, state)
            bot.ANSWERS.mkdir(parents=True, exist_ok=True)
            attempt = 'apply-' + jid + '-' + uuid.uuid4().hex[:8]
            bot.save(bot.ANSWERS / (attempt + '.json'), {
                'id': attempt, 'attempt_id': attempt, 'job_id': jid, 'type': 'apply', 'approved': True,
                'question': dict(job, field='application', question='User approved this job'),
                'answer': 'Apply to this job using the confirmed profile; ask about unknown fields.',
                'answered_at': dt.datetime.now(bot.WARSAW).isoformat(), 'status': 'queued'})
            db = tracker.store(bot)
            db.status(db.upsert(job, jid), 'approved', 'bot', 'Нажата кнопка Откликнуться')
            reply = ('✅ ВЫБОР СОХРАНЁН\n\n' + job['company'] + ' · ' + job['role']
                     + '\nПередаю Codex. Это ещё не отправленная заявка.\nЕсли нужны уточнения, спрошу отдельно.'
                     + '\n\nНомер попытки: ' + attempt[-8:] + '\nХод работы доступен через кнопку «Логи».')
    elif action == 'skip':
        if current:
            reply = '📌 Выбор уже сохранён: ' + current + '. Для изменения обратись в Codex.'
        else:
            decisions[jid] = 'skipped'
            db = tracker.store(bot)
            db.status(db.upsert(job, jid), 'skipped', 'bot', 'Вакансия пропущена пользователем')
            reply = '⏭ ВАКАНСИЯ ПРОПУЩЕНА\n\nПричина необязательна. Компания не исключается автоматически.'
            markup = {'inline_keyboard': [
                [{'text': label, 'callback_data': 'reason:' + jid + ':' + key} for label, key in
                 [('Компания', 'company'), ('Продукт', 'product')]],
                [{'text': label, 'callback_data': 'reason:' + jid + ':' + key} for label, key in
                 [('Зарплата', 'salary'), ('Обязанности', 'duties')]],
                [{'text': 'Не показывать эту компанию', 'callback_data': 'block:' + jid}]]}
    elif action == 'reason' and len(parts) == 3 and current == 'skipped':
        if parts[2] not in ('company', 'product', 'salary', 'duties'):
            return
        state.setdefault('reasons', {})[jid] = parts[2]
        reply = '✅ Причина сохранена для этой вакансии. Глобальные фильтры не менялись.'
    elif action == 'block' and current == 'skipped':
        block_path = bot.ROOT / 'company-blocklist.json'
        blocked = read(block_path, [])
        company = normalize(job['company'])
        if company not in blocked:
            blocked.append(company)
            bot.save(block_path, blocked)
        reply = '🚫 Компания ' + job['company'] + ' исключена из следующих подборок.'
    else:
        reply = '📌 Действие недоступно.'
    bot.save(state_path, state)
    sender(config['token'], 'answerCallbackQuery', callback_query_id=query['id'], text='Готово')
    if action == 'details':
        markup = buttons(jid)
    elif action == 'apply' and decisions.get(jid) == 'approved':
        markup = {'inline_keyboard': [
            [{'text': 'Ход обработки', 'callback_data': 'progress:' + jid}],
            [{'text': '⏹ Отменить отклик', 'callback_data': 'cancel:' + jid}]]}
    ui.panel(bot, config, sender, reply, markup or {'inline_keyboard': [
             [{'text': 'К списку вакансий', 'callback_data': 'track:list:inbox:0'}],
             [{'text': 'Логи', 'callback_data': 'logs:open'}],
             [{'text': 'Мои отклики', 'callback_data': 'track:menu'}]]},
             message.get('message_id'), key='vacancy-' + jid)
