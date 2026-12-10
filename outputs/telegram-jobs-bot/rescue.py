"""Owner-only health report and controlled restart; no model or arbitrary shell."""
import datetime as dt
import json
import sqlite3
import traceback
import uuid
from pathlib import Path
import digest
import ui

MENU = {'inline_keyboard': [[{'text': '🔄 Перезапустить бота', 'callback_data': 'repair:restart'}],
                            [{'text': 'Проверить снова', 'callback_data': 'repair:check'},
                             {'text': 'Вакансии', 'callback_data': 'feed:list:0'}]]}


def record(root, where, error, reason=''):
    # Never store exception strings, request URLs, token, message text or locals.
    item = dict(at=dt.datetime.now(digest.ZONE).isoformat(), where=where, type=type(error).__name__,
                http=getattr(error, 'code', None), reason=reason,
                frames=[Path(frame.filename).name + ':' + str(frame.lineno) for frame in traceback.extract_tb(error.__traceback__)[-4:]])
    try:
        with digest.connect(root) as db:
            previous = db.execute("SELECT value FROM meta WHERE key='ui_errors'").fetchone()
            items = json.loads(previous['value']) if previous else []
            db.execute("INSERT OR REPLACE INTO meta VALUES('ui_errors',?)", (json.dumps((items + [item])[-10:]),))
    except Exception:
        print('Could not persist safe error metadata', flush=True)


def snapshot(bot):
    result = dict(at=dt.datetime.now(digest.ZONE).isoformat(), automatic_code_repair=False)
    try:
        with digest.connect(bot.ROOT) as db:
            result['database'] = db.execute('PRAGMA quick_check').fetchone()[0]
            result['jobs'] = db.execute('SELECT count(*) FROM vacancies').fetchone()[0]
            result['collections'] = db.execute('SELECT count(*) FROM collections').fetchone()[0]
            latest = db.execute('SELECT checked_at,error FROM batches ORDER BY checked_at DESC LIMIT 1').fetchone()
            stats = db.execute("SELECT value FROM meta WHERE key='portal_stats'").fetchone()
            result['portal_scan'] = json.loads(stats['value']) if stats else None
            result['last_search'] = dict(latest) if latest else None
            errors = db.execute("SELECT value FROM meta WHERE key='ui_errors'").fetchone()
            result['ui_errors'] = json.loads(errors['value']) if errors else []
    except Exception as error:
        result['database'] = type(error).__name__
    path = bot.ROOT / '.health.json'
    if path.exists():
        health = json.loads(path.read_text())
        result['heartbeat'] = health.get('heartbeat_at')
        result['stage'] = health.get('stage')
    return result


def check(bot, config, sender, message_id=None):
    report = snapshot(bot)
    directory = bot.OUTBOX.parent / 'service-diagnostics'
    directory.mkdir(parents=True, exist_ok=True)
    rid = dt.datetime.now(digest.ZONE).strftime('%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex[:6]
    path = directory / (rid + '.json')
    path.write_text(json.dumps(report, ensure_ascii=True, indent=2))
    latest = report.get('last_search') or {}
    scan = report.get('portal_scan') or {}
    text = ('🛠 ДИАГНОСТИКА\n\nБот принимает команды.\nSQLite: ' + report['database']
            + '\nПоследний поиск: ' + latest.get('checked_at', 'ещё не запускался')
            + '\nКандидатов / проверено / в очереди: ' + str(scan.get('candidates', '?')) + ' / ' + str(scan.get('checked', '?')) + ' / ' + str(scan.get('remaining', '?'))
            + '\nПоследние ошибки интерфейса: ' + str(len(report.get('ui_errors', [])))
            + ('\n⚠️ Поиск неполный: ' + latest['error'] if latest.get('error') else '')
            + '\n\nОтчёт для Codex сохранён: ' + rid
            + '\nМожно перезапустить бот кнопкой ниже. Отметки и история сохранятся.\n'
            'Это диагностика и перезапуск, а не автоматическое исправление кода.')
    ui.panel(bot, config, sender, text, MENU, message_id, key='repair', reuse=message_id is not None)


def restart(bot, config, sender, message_id):
    ui.panel(bot, config, sender, '🔄 Перезапускаю бот…\nПосле запуска пришлю подтверждение. История сохранена.',
             MENU, message_id, key='repair')
    (bot.ROOT / '.restart-notify').touch()
    (bot.ROOT / '.reload-request').touch()


def restarted(bot, config, sender):
    path = bot.ROOT / '.restart-notify'
    if path.exists():
        sender(config['token'], 'sendMessage', chat_id=config['chat_id'],
               text='✅ Бот перезапущен и принимает команды. История вакансий и отметки сохранены.', reply_markup=digest.KEYBOARD)
        path.unlink()
