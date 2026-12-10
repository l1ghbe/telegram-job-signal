"""Observed Codex process progress, never inferred application success."""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import queue
import subprocess
import threading
import time
from types import SimpleNamespace
from zoneinfo import ZoneInfo
import ui

PUBLISH_LOCK = threading.Lock()


class Cancelled(RuntimeError):
    pass

ZONE = ZoneInfo('Europe/Warsaw')
PHASES = {'starting': '🚀 Запускаю Codex', 'working': '⏳ Codex работает',
          'tool': '🛠 Codex выполняет инструмент', 'submitted': '✅ Заявка отправлена',
          'waiting': '❓ Нужен твой ответ', 'needs_review': '⚠️ Нужна проверка',
          'checking': '🔎 Проверяю результат запуска'}
PHASES.update(queued='📥 В очереди', cancelled='⏹ Отклик отменён', cancelling='⏹ Останавливаю отклик')


def timestamp():
    return dt.datetime.now(ZONE).isoformat(timespec='seconds')


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(data, ensure_ascii=False))
    os.chmod(temp, 0o600)
    temp.replace(path)


def run(command, prompt, path, metadata, timeout=1800):
    previous = json.loads(path.read_text()) if path.exists() else {}
    record = dict(metadata, phase='starting', started_at=timestamp(), heartbeat_at=timestamp(),
                  last_event_at=None, last_event=None, history=previous.get('history', []))
    record['history'].append({'at': timestamp(), 'phase': 'starting'})
    save(path, record)
    events = queue.Queue()
    with path.with_suffix('.stderr.log').open('w') as error_log:
        os.chmod(path.with_suffix('.stderr.log'), 0o600)
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=error_log, text=True, start_new_session=True)
        record.update(pid=process.pid, phase='working')
        record['history'].append({'at': timestamp(), 'phase': 'working'})
        save(path, record)
        def reader():
            for line in process.stdout:
                try:
                    event = json.loads(line)
                    kind = event.get('type', '')
                    if isinstance(kind, str):
                        item_type = event.get('item', {}).get('type', '') if isinstance(event.get('item'), dict) else ''
                        events.put((kind, item_type))
                except (ValueError, TypeError):
                    continue
        reader_thread = threading.Thread(target=reader, name='codex-events', daemon=True)
        reader_thread.start()
        process.stdin.write(prompt)
        process.stdin.close()
        started = time.monotonic()
        last_save = started
        while True:
            marker = path.parent.parent / 'cancellations' / (metadata.get('job_id', '') + '.json')
            if metadata.get('job_id') and marker.exists() and process.poll() is None:
                import signal
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
                reader_thread.join(timeout=1)
                process.stdout.close()
                raise Cancelled('Cancelled by owner')
            changed = False
            while not events.empty():
                kind, item_type = events.get_nowait()
                record.update(last_event=kind[:80], last_event_at=timestamp())
                new_phase = 'tool' if kind == 'item.started' and item_type in (
                    'command_execution', 'mcp_tool_call', 'web_search') else 'working'
                if new_phase != record['phase']:
                    record['history'].append({'at': timestamp(), 'phase': new_phase})
                record['history'] = record['history'][-30:]
                record['phase'] = new_phase
                changed = True
            code = process.poll()
            if changed or time.monotonic() - last_save >= 10 or code is not None:
                record['heartbeat_at'] = timestamp()
                if code is not None:
                    record.update(phase='checking', returncode=code)
                save(path, record)
                last_save = time.monotonic()
            if code is not None:
                reader_thread.join(timeout=1)
                process.stdout.close()
                return SimpleNamespace(returncode=code)
            if time.monotonic() - started >= timeout:
                # Kill the managed Codex process group, never retry the application.
                import signal
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
                reader_thread.join(timeout=1)
                process.stdout.close()
                record.update(phase='needs_review', detail='Превышен предел 30 минут. Отправка не подтверждена.',
                              heartbeat_at=timestamp())
                save(path, record)
                raise subprocess.TimeoutExpired(command, timeout)
            time.sleep(1)


def finish(path, phase, detail):
    data = json.loads(path.read_text()) if path.exists() else {}
    data.update(phase=phase, detail=detail, finished_at=timestamp(), heartbeat_at=timestamp())
    data.setdefault('history', []).append({'at': timestamp(), 'phase': phase})
    save(path, data)


def render(data):
    phase = data.get('phase', 'needs_review')
    text = PHASES.get(phase, PHASES['needs_review']) + '\n\n' + data.get('company', '') + ' · ' + data.get('role', '')
    if data.get('started_at'):
        start = dt.datetime.fromisoformat(data['started_at'])
        end = dt.datetime.fromisoformat(data['finished_at']) if data.get('finished_at') else dt.datetime.now(ZONE)
        seconds = max(0, int((end - start).total_seconds()))
        seconds = seconds if data.get('finished_at') else seconds // 30 * 30
        text += '\nВремя: ' + str(seconds // 60) + ' мин ' + str(seconds % 60) + ' сек'
    if not data.get('finished_at'):
        heartbeat = dt.datetime.fromisoformat(data.get('heartbeat_at') or data['started_at'])
        stale = (dt.datetime.now(ZONE) - heartbeat).total_seconds()
        if stale > 90:
            text += '\n⚠️ Нет свежего сигнала исполнителя. Работа могла прерваться; статус отправки неизвестен.'
        else:
            text += '\nИсполнитель отвечает. Это ещё не подтверждение отправки.'
        event = data.get('last_event_at')
        text += '\nПоследнее событие Codex: ' + (event[11:19] if event else 'ещё не получено')
    if data.get('detail'):
        text += '\n\n' + data['detail'][:1800]
    history = data.get('journal') or data.get('history', [])
    if history:
        text += '\n\n🧾 ЖУРНАЛ'
        for event in history[-10:]:
            text += '\n' + event['at'][11:19] + ' · ' + PHASES.get(event['phase'], event['phase'])
    return text


def publish(bot, config):
    if not PUBLISH_LOCK.acquire(blocking=False):
        return
    try:
        _publish(bot, config)
    finally:
        PUBLISH_LOCK.release()


def journal(root, jid):
    events = []
    for path in (root / 'exchange/progress').glob('*.json'):
        data = json.loads(path.read_text())
        if data.get('job_id') != jid or not data.get('phase'):
            continue
        if data.get('history'):
            events.extend(data['history'])
        else:
            if data.get('started_at'):
                events.append({'at': data['started_at'], 'phase': 'starting'})
            if data.get('finished_at'):
                events.append({'at': data['finished_at'], 'phase': data['phase']})
    unique = {(e['at'], e['phase']): e for e in events}
    return sorted(unique.values(), key=lambda e: e['at'])[-30:]


def _publish(bot, config):
    state_path = bot.ROOT / '.progress-ui.json'
    state = json.loads(state_path.read_text()) if state_path.exists() else {}
    latest = {}
    for path in (bot.ROOT / 'exchange/progress').glob('*.json'):
        data = json.loads(path.read_text())
        jid = data.get('job_id')
        if jid and data.get('started_at', '') >= latest.get(jid, {}).get('started_at', ''):
            latest[jid] = data
    for jid, data in latest.items():
        data['journal'] = journal(bot.ROOT, jid)
        text = render(data)
        digest = hashlib.sha256(text.encode()).hexdigest()
        if state.get(jid) == digest:
            continue
        markup = {'inline_keyboard': [[{'text': 'Обновить статус', 'callback_data': 'progress:' + data['job_id']}],
                                      [{'text': 'Мои отклики', 'callback_data': 'track:menu'}]]}
        if data.get('phase') not in ('submitted', 'cancelled'):
            markup['inline_keyboard'].insert(1, [{'text': '⏹ Отменить отклик', 'callback_data': 'cancel:' + jid}])
        ui.panel(bot, config, bot.api, text, markup, key='progress-' + jid)
        state[jid] = digest
        save(state_path, state)


def callback(bot, config, query, sender):
    if (query.get('from', {}).get('id') != config['chat_id']
        or query.get('message', {}).get('chat', {}).get('id') != config['chat_id']
        or query.get('message', {}).get('chat', {}).get('type') != 'private'):
        return
    jid = query.get('data', '').split(':', 1)[-1]
    candidates = []
    for path in (bot.ROOT / 'exchange/progress').glob('*.json'):
        data = json.loads(path.read_text())
        if data.get('job_id') == jid:
            candidates.append(data)
    current = max(candidates, key=lambda d: d.get('started_at', '')) if candidates else None
    if current:
        current['journal'] = journal(bot.ROOT, jid)
    phase = current.get('phase') if current else None
    note = ('Нужна проверка. Отправка не подтверждена. Причина указана в карточке.'
            if phase == 'needs_review' else 'Статус проверен: ' + PHASES.get(phase, 'Нет подробных событий'))
    sender(config['token'], 'answerCallbackQuery', callback_query_id=query['id'],
           text=note, show_alert=phase == 'needs_review')
    text = render(current) if current else '📌 Подробных событий для этого запуска нет. Текущий итог смотри в записи отклика.'
    markup = {'inline_keyboard': [
        [{'text': 'Обновить статус', 'callback_data': 'progress:' + jid}],
        [{'text': 'Открыть отклик', 'callback_data': 'track:job:' + jid}]]}
    if phase not in ('submitted', 'cancelled'):
        markup['inline_keyboard'].insert(1, [{'text': '⏹ Отменить отклик', 'callback_data': 'cancel:' + jid}])
    ui.panel(bot, config, sender, text, markup,
        query.get('message', {}).get('message_id'))
