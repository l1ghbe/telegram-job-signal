#!/usr/bin/env python3
"""Local Telegram delivery worker. Python 3.9+, no external packages."""
import argparse
import datetime as dt
import fcntl
import getpass
import hashlib
import html
import json
import os
import subprocess
import tempfile
import re
import sys
import review
import tracker
import ui
import progress
import diagnostics
import cancellation
import digest
from pathlib import Path
import time
import urllib.request
import urllib.error
import threading
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
CONFIG = ROOT / '.config.json'
STATE = ROOT / '.state.json'
OUTBOX = Path(os.environ.get('FRONTEND_JOBS_OUTBOX', str(ROOT.parent.parent / 'work' / 'telegram-outbox')))
WARSAW = ZoneInfo('Europe/Warsaw')
CONTROL = ROOT / '.control.json'
SERVICE = 'gui/' + str(os.getuid()) + '/local.frontend-jobs.telegram'
EXCHANGE = ROOT / 'exchange'
QUESTIONS = EXCHANGE / 'questions'
ANSWERS = EXCHANGE / 'answers'
LOCAL_OUTBOX = EXCHANGE / 'outbox'
QUESTION_STATE = ROOT / '.question-state.json'
QUESTION_LOCK = threading.RLock()
KEYBOARD = {'keyboard': [[{'text': 'Статус'}],
                         [{'text': 'Нужно моё действие'}],
                         [{'text': 'Мои отклики'}],
                         [{'text': 'Логи'}],
                         [{'text': 'Помощь'}, {'text': 'Выключить бота'}]],
            'resize_keyboard': True, 'is_persistent': True}

def formatted(text):
    """Escape arbitrary report data; bold title and section headings only."""
    lines = []
    for index, line in enumerate(text.splitlines()):
        safe = html.escape(line)
        if line and (index == 0 or line.startswith(('📝 ', '⚠️ ', '✅ ', '🔎 ', '📌 ', '📨 ', '💰 ', '📍 ', '🛠 ', '🎯 '))):
            safe = '<b>' + safe + '</b>'
        lines.append(safe)
    return '\n'.join(lines)


def stop_service():
    # Disable first so it stays off after login; bootout may terminate this process.
    subprocess.run(['launchctl', 'disable', SERVICE], check=True)
    subprocess.run(['launchctl', 'bootout', SERVICE], check=True)


def commands(config, sender=None, stopper=None, timeout=0):
    sender = sender or api
    stopper = stopper or stop_service
    if digest.enabled(ROOT):
        return digest.commands(sys.modules[__name__], config, sender, stopper, timeout)
    def callback_sender(token, method, **params):
        if sender is api and method == 'answerCallbackQuery':
            # The popup acknowledgement is cosmetic. Render the actual screen
            # without waiting for this second network round trip.
            def acknowledge():
                try:
                    api(token, method, **params)
                except Exception:
                    pass
            threading.Thread(target=acknowledge, name='button-ack', daemon=True).start()
            return True
        return sender(token, method, **params)
    control = json.loads(CONTROL.read_text()) if CONTROL.exists() else {}
    if control.get('menu_version') != 9:
        sender(config['token'], 'setMyCommands', commands=[
            {'command': 'status', 'description': 'Проверить работу бота'},
            {'command': 'stop', 'description': 'Отключить бота до запуска из Terminal'},
            {'command': 'applications', 'description': 'Мои отклики и статусы'},
            {'command': 'vacancies', 'description': 'Нужно моё действие'},
            {'command': 'logs', 'description': 'Диагностика и последние ошибки'},
            {'command': 'help', 'description': 'Помощь'}])
        sender(config['token'], 'sendMessage', chat_id=config['chat_id'],
               text=formatted('🟢 БОТ ПОДКЛЮЧЁН\n\n📌 Нужно моё действие — выбор, вопросы и ошибки до отправки.\n📒 Мои отклики — отправленные заявки и результаты.\nВыбери действие ниже.'),
               parse_mode='HTML', reply_markup=KEYBOARD)
        control['menu_version'] = 9
        save(CONTROL, control)
    updates = sender(config['token'], 'getUpdates',
                     offset=control.get('offset', 0), timeout=timeout,
                     allowed_updates=['message', 'callback_query'], limit=100)
    for update in updates:
        started = time.monotonic()
        try:
            target_message_id = None
            query = update.get('callback_query', {})
            if query.get('data', '').startswith('home:'):
                if (query.get('from', {}).get('id') != config['chat_id']
                    or query.get('message', {}).get('chat', {}).get('id') != config['chat_id']):
                    continue
                action = query['data'].split(':', 1)[1]
                if action == 'demo':
                    action = 'help'
                if action not in ('status', 'help'):
                    continue
                callback_sender(config['token'], 'answerCallbackQuery', callback_query_id=query['id'])
                target_message_id = query.get('message', {}).get('message_id')
                update = dict(update)
                update.pop('callback_query')
                update['message'] = {'from': query['from'], 'chat': query['message']['chat'], 'text': '/' + action}
            if 'callback_query' in update:
                callback_data = update['callback_query'].get('data', '')
                handler = (tracker.callback if callback_data.startswith('track:') else
                           progress.callback if callback_data.startswith('progress:') else
                           cancellation.callback if callback_data.startswith('cancel:') else
                           diagnostics.callback if callback_data.startswith('logs:') else review.callback)
                handler(sys.modules[__name__], config, update['callback_query'], callback_sender)
                control['offset'] = update['update_id'] + 1
                save(CONTROL, control)
                continue
            message = update.get('message', {})
            chat = message.get('chat', {})
            authorized = (chat.get('type') == 'private'
                          and chat.get('id') == config['chat_id']
                          and message.get('from', {}).get('id') == config['chat_id'])
            text = message.get('text', '').split()
            command = text[0].split('@')[0].lower() if text else ''
            command = {'Статус': '/status', 'Помощь': '/help',
                       'Вакансии': '/vacancies',
                       'Нужно моё действие': '/vacancies',
                       'Логи': '/logs',
                       'Мои отклики': '/applications',
                       'Выключить бота': '/stop'}.get(message.get('text', '').strip(), command)
            stopping = False
            if authorized:
                reply_id = str(message.get('reply_to_message', {}).get('message_id', ''))
                question_state = review.read(QUESTION_STATE, {})
                question_id = question_state.get('question_messages', {}).get(reply_id)
                if command == '/logs':
                    diagnostics.show(sys.modules[__name__], config, sender)
                    control['offset'] = update['update_id'] + 1
                    save(CONTROL, control)
                    continue
                elif command == '/vacancies':
                    tracker.callback(sys.modules[__name__], config,
                                     {'from': message['from'], 'message': {'chat': message['chat']},
                                      'data': 'track:list:actions:0'}, sender)
                    control['offset'] = update['update_id'] + 1
                    save(CONTROL, control)
                    continue
                elif command == '/applications':
                    tracker.show_menu(sys.modules[__name__], config, sender)
                    control['offset'] = update['update_id'] + 1
                    save(CONTROL, control)
                    continue
                elif question_id and not command.startswith('/'):
                    question_path = QUESTIONS / (question_id + '.json')
                    answer_path = ANSWERS / (question_id + '.json')
                    if answer_path.exists():
                        reply = '📌 ОТВЕТ УЖЕ СОХРАНЁН\n\nДля изменения ответа дождись результата или уточни здесь в Codex.'
                    elif question_path.exists() and message.get('text', '').strip():
                        question = json.loads(question_path.read_text())
                        if question.get('cancelled') or cancellation.blocked(ROOT, url=question.get('url')):
                            sender(config['token'], 'sendMessage', chat_id=config['chat_id'],
                                   text='⏹ Отклик отменён. Этот ответ не будет использован и не возобновит заявку.')
                            control['offset'] = update['update_id'] + 1
                            save(CONTROL, control)
                            continue
                        ANSWERS.mkdir(parents=True, exist_ok=True)
                        save(answer_path, {'id': question_id, 'question': question,
                                          'answer': message['text'].strip(),
                                          'answered_at': dt.datetime.now(WARSAW).isoformat(),
                                          'status': 'queued'})
                        reply = ('✅ ОТВЕТ СОХРАНЁН\n\nВакансия: ' + question['company'] + ' · ' + question['role']
                                 + '\nПоле: ' + question['field'] + '\nТвой ответ: ' + message['text'].strip()
                                 + '\n\nПередаю Codex. Этот ответ действует только для этой заявки.\n'
                                 'Результат придёт отдельным сообщением.')
                    else:
                        reply = '⚠️ Ответ не сохранён. Нужен текстовый ответ на действующий вопрос.'
                elif command == '/status':
                    now = dt.datetime.now(WARSAW).strftime('%d.%m.%Y %H:%M:%S')
                    reply = ('🟢 НА СВЯЗИ\n\n'
                             'Проверено: ' + now + ' · Варшава\n'
                             'Ноутбук: онлайн\nБот: принимает команды\n\n'
                             '📌 УТРЕННИЙ ОТЧЁТ\nПоиск по расписанию: 08:00\n'
                             'Доставка: после готовности отчёта\n\n'
                             'Статус поиска и откликов этой командой не проверяется.')
                elif command == '/stop':
                    reply = ('⏹ ОТКЛЮЧЕНИЕ БОТА\n\nОтключаю доставку и автозапуск.\n'
                             'Включить снова: install_service.py в Terminal.\n\n'
                             '📌 Поиск и отклики Codex продолжат работать отдельно.')
                    stopping = True
                elif command in ('/help', '/start'):
                    reply = ('🧭 ПОМОЩЬ\n\n/status · Статус — проверить связь\n'
                             '/applications · Мои отклики — журнал и статусы\n'
                             '/vacancies · Нужно моё действие — выбрать вакансию, ответить или проверить ошибку\n'
                             '/logs · Логи — исполнитель, последние события и ошибки\n'
                             '/stop · Выключить бота — отключить доставку\n\n'
                             'На вопрос по анкете отвечай через «Ответить» на само сообщение с вопросом.\n\n'
                             '📌 КАК ЭТО РАБОТАЕТ\nПоиск React / Angular, middle / senior — в 08:00 по Варшаве.\n'
                             'В карточке выбери «Откликнуться» или «Пропустить». Без выбора заявка не отправляется.\n'
                             '«Подробнее» — условия; «Ещё вакансии» — следующая подборка.\n'
                             'Обычно отвечаю за секунду-две. Во время сна ноутбука или без интернета ответ задержится.')
                else:
                    reply = '🧭 ВЫБЕРИ ДЕЙСТВИЕ\n\nИспользуй кнопки ниже или /help.'
                if command in ('/status', '/help', '/start'):
                    ui.panel(sys.modules[__name__], config, sender, reply, ui.HOME, target_message_id,
                             reuse=target_message_id is not None)
                else:
                    sender(config['token'], 'sendMessage', chat_id=config['chat_id'], text=formatted(reply),
                           parse_mode='HTML', reply_markup=KEYBOARD)
            control['offset'] = update['update_id'] + 1
            # Persist before stopping to prevent replay of /stop on the next start.
            if stopping:
                control['stop_pending'] = True
            save(CONTROL, control)
            if stopping:
                stopper()
                return True
        except Exception as error:
            print(dt.datetime.now(WARSAW).isoformat(timespec='seconds'),
                  'Update failed:', update.get('update_id'), type(error).__name__,
                  'errno=' + str(getattr(error, 'errno', None)), flush=True)
            # Move past a bad update so it cannot disable every subsequent command.
            control['offset'] = update['update_id'] + 1
            save(CONTROL, control)
            try:
                sender(config['token'], 'sendMessage', chat_id=config['chat_id'],
                       text='⚠️ Не удалось обработать действие. Попробуй ещё раз. Остальные команды продолжают работать.')
            except Exception:
                pass
        finally:
            print('UI update', update.get('update_id'),
                  'handled_ms=' + str(round((time.monotonic() - started) * 1000)), flush=True)
    return False


def send_questions(config):
    control = review.read(QUESTION_STATE, {})
    sent = control.setdefault('sent_questions', [])
    mapping = control.setdefault('question_messages', {})
    for path in sorted(QUESTIONS.glob('*.json')):
        qid = path.stem
        if qid in sent or not re.fullmatch(r'[a-zA-Z0-9_-]{1,80}', qid):
            continue
        question = json.loads(path.read_text())
        if question.get('cancelled'):
            continue
        if not all(isinstance(question.get(k), str) and question[k].strip()
                   for k in ['company', 'role', 'field', 'question', 'url']):
            continue
        decisions = review.read(ROOT / '.review.json', {}).get('decisions', {})
        approved_urls = set()
        for jid, decision in decisions.items():
            row = tracker.store(sys.modules[__name__]).get(jid)
            if decision == 'approved' and row:
                approved_urls.add(row['url'])
        if question['url'] not in approved_urls:
            continue
        text = ('⚠️ НУЖЕН ТВОЙ ОТВЕТ\n\n' + question['company'] + ' · ' + question['role']
                + '\n' + question['url'] + '\n\nПоле: ' + question['field']
                + '\nВопрос: ' + question['question']
                + '\n\nВарианты / контекст: ' + str(question.get('context', 'Не указаны'))
                + '\n\nОтветь текстом на это сообщение. Ответ относится только к этой заявке.')
        result = api(config['token'], 'sendMessage', chat_id=config['chat_id'],
                     text=formatted(text[:3000]), parse_mode='HTML',
                     reply_markup={'inline_keyboard': [[
                         {'text': 'Ответить', 'callback_data': 'track:question:' + tracker.store(sys.modules[__name__]).upsert(question)},
                         {'text': 'Отменить отклик', 'callback_data': 'cancel:' + tracker.store(sys.modules[__name__]).upsert(question)}]]})
        mapping[str(result['message_id'])] = qid
        db = tracker.store(sys.modules[__name__])
        jid = db.upsert(question)
        db.status(jid, 'waiting', 'bot', 'Вопрос по полю: ' + question['field'])
        with QUESTION_LOCK:
            latest = review.read(QUESTION_STATE, {})
            latest.setdefault('question_messages', {})[str(result['message_id'])] = qid
            latest_sent = latest.setdefault('sent_questions', [])
            if qid not in latest_sent:
                latest_sent.append(qid)
            save(QUESTION_STATE, latest)


def start_worker():
    if digest.enabled(ROOT):
        return None
    worker = ROOT / 'worker.py'
    pending = any(json.loads(p.read_text()).get('status') in ('queued', 'running')
                  for p in ANSWERS.glob('*.json'))
    if worker.exists() and pending:
        return subprocess.Popen([sys.executable, str(worker)],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def save(path, value):
    temp = path.with_suffix('.tmp')
    with temp.open('w', encoding='utf-8') as stream:
        os.chmod(temp, 0o600)
        json.dump(value, stream, ensure_ascii=False, indent=2)
    temp.replace(path)


def api(token, method, **params):
    request = urllib.request.Request(
        'https://api.telegram.org/bot' + token + '/' + method,
        data=json.dumps(params).encode(),
        headers={'Content-Type': 'application/json'})
    # Never log request URLs: they contain the token.
    timeout = params.get('timeout', 0) + 10 if method == 'getUpdates' else (2 if method == 'answerCallbackQuery' else 8)
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            result = json.load(response)
    except Exception as error:
        print(dt.datetime.now(WARSAW).isoformat(timespec='seconds'),
              'Telegram', method, type(error).__name__,
              'HTTP=' + str(getattr(error, 'code', 'n/a')), flush=True)
        # Telegram expires callback acknowledgements quickly. A stale button
        # acknowledgement must not poison the update queue or block /status.
        if method == 'answerCallbackQuery' and isinstance(error, urllib.error.HTTPError) and error.code == 400:
            return False
        raise
    if not result.get('ok'):
        raise RuntimeError('Telegram API rejected request')
    if method != 'getUpdates':
        print('Telegram', method, 'elapsed_ms=' + str(round((time.monotonic() - started) * 1000)), flush=True)
    return result['result']


def send_document(config, filename, content):
    boundary = 'telegram-' + os.urandom(16).hex()
    body = ('--' + boundary + '\r\nContent-Disposition: form-data; name="chat_id"\r\n\r\n'
            + str(config['chat_id']) + '\r\n--' + boundary
            + '\r\nContent-Disposition: form-data; name="document"; filename="' + filename
            + '"\r\nContent-Type: text/csv; charset=utf-8\r\n\r\n').encode() + content
    body += ('\r\n--' + boundary + '--\r\n').encode()
    request = urllib.request.Request('https://api.telegram.org/bot' + config['token'] + '/sendDocument',
                                     data=body, headers={'Content-Type': 'multipart/form-data; boundary=' + boundary})
    with urllib.request.urlopen(request, timeout=40) as response:
        result = json.load(response)
    if not result.get('ok'):
        raise RuntimeError('Telegram rejected document')


def chunks(text, limit=1800):
    # 1800 Unicode codepoints also fit the 4096 UTF-16 unit limit.
    while text:
        end = min(len(text), limit)
        if end < len(text):
            newline = text.rfind('\n', 0, end)
            if newline > end // 2:
                end = newline + 1
        yield text[:end]
        text = text[end:]


def setup():
    token = getpass.getpass('BotFather token (hidden): ').strip()
    me = api(token, 'getMe')
    code = os.urandom(6).hex()
    print('Open https://t.me/' + me['username'])
    print('Send this message to the bot: /start ' + code)
    print('Waiting up to 5 minutes. No chat ID entry needed.')
    deadline = time.monotonic() + 300
    offset = 0
    while time.monotonic() < deadline:
        updates = api(token, 'getUpdates', offset=offset, timeout=20,
                      allowed_updates=['message'])
        for update in updates:
            offset = update['update_id'] + 1
            message = update.get('message', {})
            if (message.get('text') == '/start ' + code
                    and message.get('chat', {}).get('type') == 'private'):
                chat_id = message['chat']['id']
                save(CONFIG, {'token': token, 'chat_id': chat_id})
                api(token, 'sendMessage', chat_id=chat_id,
                    text='Подключено. Отчёты о вакансиях будут приходить с 08:00 по Варшаве после завершения поиска.')
                print('Connected. Config saved locally with mode 0600.')
                return
    raise RuntimeError('Pairing timed out; run setup again')


def deliver(config, state, now, sender=api):
    """Send completed dated reports after 08:00; resume acknowledged chunks."""
    count = 0
    for report in sorted([*OUTBOX.glob('*.txt'), *LOCAL_OUTBOX.glob('*.txt')]):
        try:
            date = dt.date.fromisoformat(report.stem[:10])
        except ValueError:
            continue
        if date > now.date():
            continue
        if '--answer-' not in report.stem and (now.hour, now.minute) < (8, 0):
            continue
        text = report.read_text(encoding='utf-8').strip()
        if not text:
            continue
        digest = hashlib.sha256(text.encode()).hexdigest()
        key = report.name
        entry = state.setdefault(key, {'digest': digest, 'next': 0, 'done': False})
        if entry['done']:
            continue
        if entry['digest'] != digest:
            # Quarantine one changed partial report, not the entire background loop.
            print('Changed partial report requires review:', key, flush=True)
            continue
        parts = list(chunks('💼 ВАКАНСИИ И ОТКЛИКИ · ' + date.isoformat() + '\n\n' + text, limit=1100))
        for index in range(entry['next'], len(parts)):
            sender(config['token'], 'sendMessage', chat_id=config['chat_id'],
                   text=formatted(parts[index]), parse_mode='HTML',
                   link_preview_options={'is_disabled': True})
            entry['next'] = index + 1
            save(STATE, state)
            time.sleep(0.15)
        entry['done'] = True
        save(STATE, state)
        count += 1
    return count


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('command', choices=['setup', 'run', 'once', 'preview'])
    args = parser.parse_args()
    multiuser = ROOT / '.multiuser.json'
    if args.command in ('run', 'once') and multiuser.exists():
        options = json.loads(multiuser.read_text())
        if options.get('enabled'):
            import product
            return product.main([args.command] + (['--migrate-owner'] if options.get('migrate_owner') else []), service_root=ROOT)
    OUTBOX.mkdir(parents=True, exist_ok=True)
    if args.command == 'preview':
        for report in sorted(OUTBOX.glob('????-??-??.txt')):
            print(report.name + '\n' + report.read_text())
        return
    # Only one worker/setup instance may use this bot at a time.
    lock_id = hashlib.sha256(str(ROOT).encode()).hexdigest()[:16]
    lock_path = Path(tempfile.gettempdir()) / ('telegram-jobs-' + str(os.getuid()) + '-' + lock_id + '.lock')
    with lock_path.open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit('Another bot instance is running')
        if args.command == 'setup':
            setup()
            return
        if not CONFIG.exists():
            raise SystemExit('Run python3 bot.py setup first')
        config = json.loads(CONFIG.read_text())
        print(dt.datetime.now(WARSAW).isoformat(timespec='seconds'),
              'Bot started', 'pid=' + str(os.getpid()), 'build=links-1', flush=True)
        tracker.store(sys.modules[__name__])
        state = json.loads(STATE.read_text()) if STATE.exists() else {}
        backoff = 1
        stopped = threading.Event()
        def maintenance():
            worker_process = None
            def worker_tick():
                nonlocal worker_process
                if worker_process is None or worker_process.poll() is not None:
                    worker_process = start_worker()
            while not stopped.is_set():
                stages = [('Запуск исполнителя', worker_tick),
                          ('Статусы заявок', lambda: progress.publish(sys.modules[__name__], config)),
                          ('Вопросы по анкетам', lambda: send_questions(config)),
                          ('Доставка отчётов', lambda: deliver(config, state, dt.datetime.now(WARSAW))),
                          ('Новые вакансии', lambda: review.send_cards(sys.modules[__name__], config))]
                if digest.enabled(ROOT):
                    import collector
                    stages = [('Приём подборки', lambda: digest.import_batches(sys.modules[__name__])),
                              ('Проверка свежих вакансий', lambda: collector.tick(sys.modules[__name__])),
                              ('Доставка вакансий', lambda: digest.send_pending(sys.modules[__name__], config)),
                              ('Утренняя связь', lambda: digest.morning_checkpoint(sys.modules[__name__], config))]
                for stage, action in stages:
                    diagnostics.record(sys.modules[__name__], stage, 'running')
                    try:
                        action()
                    except Exception as error:
                        diagnostics.record(sys.modules[__name__], stage, 'error', error)
                        print('Background stage failed:', stage, type(error).__name__, flush=True)
                    else:
                        diagnostics.record(sys.modules[__name__], stage, 'ok')
                if args.command == 'once':
                    return
                stopped.wait(5)
        if args.command == 'run':
            threading.Thread(target=maintenance, name='job-delivery', daemon=True).start()
        while True:
            try:
                if digest.enabled(ROOT) and (ROOT / '.reload-request').exists():
                    (ROOT / '.reload-request').unlink()
                    print('Reloading updated notifications service', flush=True)
                    os.execv(sys.executable, [sys.executable, str(ROOT / 'bot.py'), 'run'])
                if CONTROL.exists() and json.loads(CONTROL.read_text()).get('stop_pending'):
                    stop_service()
                    return
                if commands(config, timeout=25 if args.command == 'run' else 0):
                    stopped.set()
                    return
                if args.command == 'once':
                    maintenance()
                backoff = 1
            except Exception as error:
                # Exception messages may contain API URLs; log type only.
                print('Delivery failed:', type(error).__name__, flush=True)
                if args.command == 'once':
                    raise SystemExit(1)
                time.sleep(backoff)
                backoff = min(backoff * 2, 30)
            try:
                if not digest.enabled(ROOT):
                    diagnostics.notify(sys.modules[__name__], config)
            except Exception as error:
                print('Notification check failed:', type(error).__name__, flush=True)
            if args.command == 'once':
                return


if __name__ == '__main__':
    main()
