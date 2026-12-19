"""Notifications only: local deduplication and link buttons, never applications."""
import datetime as dt
import fcntl
import hashlib
import json
import re
import sqlite3
import threading
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode
from zoneinfo import ZoneInfo
import ui

ZONE = ZoneInfo('Europe/Warsaw')
LOCK = threading.RLock()
MORE_LOCK = threading.Lock()
KEYBOARD = {'keyboard': [[{'text': 'Вакансии'}, {'text': 'Статус'}],
                         [{'text': 'Непросмотренные'}],
                         [{'text': 'Проверить бота'}],
                         [{'text': '⚙️ Параметры поиска'}],
                         [{'text': 'Помощь'}, {'text': 'Выключить бота'}]],
            'resize_keyboard': True, 'is_persistent': True}
HOME = {'inline_keyboard': [[{'text': '⚙️ Параметры поиска', 'callback_data': 'settings:home'}],[{'text': '💼 Вакансии', 'callback_data': 'feed:list:0'},
                            {'text': '🟢 Статус', 'callback_data': 'home:status'}],
                           [{'text': '👀 Непросмотренные', 'callback_data': 'feed:unseen'}],
                           [{'text': '🛠 Проверить бота', 'callback_data': 'repair:check'}],
                           [{'text': 'Помощь', 'callback_data': 'home:help'}]]}


def enabled(root):
    path = root / '.mode.json'
    return path.exists() and json.loads(path.read_text()).get('mode') == 'notifications-only'


def enqueue(batch_path):
    """Workspace-only handoff: the scheduled agent never writes service files."""
    batch = json.loads(batch_path.read_text())
    queue = batch_path.parent / 'queue'
    queue.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(batch['id'].encode()).hexdigest()
    target = queue / (key + '.json')
    temp = target.with_suffix('.tmp')
    temp.write_text(json.dumps(batch, ensure_ascii=True))
    temp.replace(target)
    return target


def import_batches(bot):
    queue = bot.OUTBOX.parent / 'job-digests' / 'queue'
    for path in sorted(queue.glob('*.json')):
        try:
            ingest(bot.ROOT, json.loads(path.read_text()))
            path.rename(path.with_suffix('.processed'))
        except Exception as error:
            print('Queue import failed:', type(error).__name__, flush=True)


def morning_checkpoint(bot, config, now=None):
    now = (now or dt.datetime.now(ZONE)).astimezone(ZONE)
    if now.hour < 8 or (now.hour == 8 and now.minute < 2):
        return
    web_search_checkpoint(bot, config, now)
    key = 'morning:' + now.date().isoformat()
    with LOCK, connect(bot.ROOT) as db:
        if db.execute('SELECT 1 FROM meta WHERE key=?', (key,)).fetchone():
            return
        latest = db.execute('SELECT * FROM batches WHERE checked_at LIKE ? ORDER BY checked_at DESC LIMIT 1', (now.date().isoformat()+'%',)).fetchone()
        if not latest:
            return
        scan_row = db.execute("SELECT value FROM meta WHERE key='profile-scan'").fetchone()
        failure = db.execute("SELECT value FROM meta WHERE key='profile-scan-error'").fetchone()
        if scan_row:
            scan = json.loads(scan_row['value'])
            checked = dt.datetime.fromisoformat(scan['checked_at']).astimezone(ZONE)
            if checked.date() != now.date():
                return
            text = ('☀️ Утренняя проверка вакансий.\n'
                    f"Источники: {scan['sources_ok']} из {scan['sources_total']}. "
                    f"Подходящих объявлений в последней проверке: {scan['matches']}.\n"
                    f"Непросмотренных сохранённых: {scan.get('unseen_saved', 0)}. "
                    'Новые готовые карточки отправляются отдельно; уже доставленные повторно не рассылаются.')
            if failure or scan.get('errors'):
                text += '\n⚠️ Проверка завершена не полностью. Это не означает отсутствие вакансий.'
            if scan.get('awaiting_metrics'):
                text += '\nЧасть карточек ожидает описания или расчёта соответствия CV.'
        else:
            text = ('☀️ Бот на связи. Утренняя проверка подключённых источников выполнена.\n'
                    'Новые карточки отправляются по мере обнаружения. Широкий веб-поиск — отдельно; его результат может прийти позже.\n'
                    + ('⚠️ Некоторые источники недоступны.' if latest['error'] else 'Ошибок источников при последней проверке нет.'))
        bot.api(config['token'], 'sendMessage', chat_id=config['chat_id'], text=text)
        db.execute('INSERT OR REPLACE INTO meta VALUES(?,?)', (key, now.isoformat()))



def web_search_checkpoint(bot, config, now):
    if now.hour < 9:
        return
    key = 'web-missing:' + now.date().isoformat()
    with LOCK, connect(bot.ROOT) as db:
        found = db.execute('SELECT error FROM batches WHERE morning=1 AND checked_at LIKE ? ORDER BY checked_at DESC LIMIT 1', (now.date().isoformat() + '%',)).fetchone()
        if found:
            key = 'web-partial:' + now.date().isoformat()
            if not found['error']:
                return
        if db.execute('SELECT 1 FROM meta WHERE key=?', (key,)).fetchone():
            return
        bot.api(config['token'], 'sendMessage', chat_id=config['chat_id'], text=
                ('⚠️ Утренний веб-поиск завершён с ограничениями: часть страниц или дат публикации не удалось проверить. '
                 'Неподтверждённые вакансии автоматически не рассылаются. Это не означает отсутствие новых вакансий. '
                 if found else '⚠️ Утренняя веб-подборка сегодня не поступила. Это не означает отсутствие вакансий. ')
                +
                'Сбор подключённых площадок работает отдельно; статус доступен в «Проверить бота».')
        db.execute('INSERT OR REPLACE INTO meta VALUES(?,?)', (key, now.isoformat()))

def canonical(url):
    parts = urlsplit(url)
    if parts.scheme != 'https' or not parts.netloc:
        raise ValueError('HTTPS job URL required')
    query = [(k, v) for k, v in parse_qsl(parts.query) if not k.lower().startswith('utm_')
             and k.lower() not in ('source', 'ref', 'gh_src')]
    path = parts.path.rstrip('/')
    if parts.netloc.lower() == 'nofluffjobs.com':
        path = re.sub(r'^/(?:pl|en)/job/', '/job/', path)
    return urlunsplit(('https', parts.netloc.lower(), path, urlencode(sorted(query)), ''))


def connect(root):
    db = sqlite3.connect(root / 'vacancies.sqlite3', timeout=15)
    db.row_factory = sqlite3.Row
    db.executescript('''CREATE TABLE IF NOT EXISTS vacancies (
        id TEXT PRIMARY KEY, url TEXT UNIQUE, identity TEXT UNIQUE, data TEXT,
        first_seen TEXT, sent_at TEXT);
        CREATE TABLE IF NOT EXISTS batches (id TEXT PRIMARY KEY, checked_at TEXT,
        morning INTEGER, error TEXT, done INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);''')
    db.execute('CREATE TABLE IF NOT EXISTS collections (id TEXT PRIMARY KEY, jobs TEXT NOT NULL, created_at TEXT NOT NULL)')
    for name, definition in [('viewed_at', 'TEXT'), ('decision', "TEXT NOT NULL DEFAULT 'new'"), ('decided_at', 'TEXT')]:
        if name not in {row[1] for row in db.execute('PRAGMA table_info(vacancies)')}:
            try:
                db.execute('ALTER TABLE vacancies ADD COLUMN ' + name + ' ' + definition)
                db.commit()
            except sqlite3.OperationalError:
                if name not in {row[1] for row in db.execute('PRAGMA table_info(vacancies)')}:
                    raise
    db.execute('CREATE TABLE IF NOT EXISTS vacancy_events (id INTEGER PRIMARY KEY, job_id TEXT NOT NULL, decision TEXT NOT NULL, at TEXT NOT NULL)')
    if 'manual_only' not in {row[1] for row in db.execute('PRAGMA table_info(vacancies)')}:
        try:
            db.execute('ALTER TABLE vacancies ADD COLUMN manual_only INTEGER NOT NULL DEFAULT 0')
            db.commit()
        except sqlite3.OperationalError:
            if 'manual_only' not in {row[1] for row in db.execute('PRAGMA table_info(vacancies)')}:
                raise
    return db


def job_key(job):
    company = re.sub(r'\b(sp\.?\s*z\.?\s*o\.?\s*o\.?|s\.?a\.?)\b', '', job['company'].casefold())
    company = re.sub(r'(?i)\b(?:incorporated|inc|limited|ltd|llc|gmbh)\.?\s*$', '', company.strip()).strip()
    role = re.sub(r'\((?:k/m|m/f|m/f/n|f/m/x|k/m/n)\)', '', job['role'].casefold())
    return re.sub(r'\W+', '', company), re.sub(r'\W+', '', role)


def ingest(root, batch):
    """Called with a small JSON batch by scheduled search; no model in the bot."""
    checked = dt.datetime.fromisoformat(batch['checked_at'])
    if checked.tzinfo is None:
        raise ValueError('checked_at must include timezone')
    with connect(root) as db:
        if db.execute('SELECT 1 FROM batches WHERE id=?', (batch['id'],)).fetchone():
            return 0
        count = 0
        known = {job_key(json.loads(row['data'])) for row in db.execute('SELECT data FROM vacancies')}
        blocked_path = root / 'company-blocklist.json'
        blocked = {' '.join(x.casefold().split()) for x in json.loads(blocked_path.read_text())} if blocked_path.exists() else set()
        for job in batch.get('jobs', []):
            if ' '.join(job['company'].casefold().split()) in blocked or (not batch.get('multiuser') and 'sensor tower' in job['company'].casefold()):
                continue
            url = canonical(job['url'])
            existing = db.execute('SELECT id,data FROM vacancies WHERE url=?', (url,)).fetchone()
            if existing:
                saved = json.loads(existing['data'])
                # Refresh public facts from the verified posting without changing
                # decisions, viewed/sent timestamps or the original discovery time.
                fields = ('company', 'role', 'location', 'format', 'remote', 'country_codes',
                          'contract', 'salary', 'salary_ranges', 'stack', 'level', 'note',
                          'published_label', 'valid_through')
                for field in fields:
                    if field in job:
                        saved[field] = job[field]
                import publication
                if publication.parse_date(job.get('published_at')) is not None:
                    saved['published_at'] = job['published_at']
                if len(job.get('description', '').strip()) >= 300:
                    if saved.get('description') != job['description']:
                        saved.pop('cv_match', None)
                    saved.update(description=job['description'], description_status=job.get('description_status', 'ready'))
                db.execute('UPDATE vacancies SET data=? WHERE id=?', (json.dumps(saved, ensure_ascii=False), existing['id']))
                continue
            if job_key(job) in known:
                continue
            if db.execute('SELECT 1 FROM meta WHERE key=?', ('seen:' + url,)).fetchone():
                continue
            identity = ' '.join((job['company'] + ' ' + job['role'] + ' ' + job['location']).casefold().split())
            jid = hashlib.sha256(url.encode()).hexdigest()[:24]
            payload = dict(job, url=url)
            cur = db.execute('INSERT OR IGNORE INTO vacancies(id,url,identity,data,first_seen,sent_at,manual_only) VALUES(?,?,?,?,?,NULL,?)',
                             (jid, url, identity, json.dumps(payload, ensure_ascii=False), checked.isoformat(), bool(batch.get('manual'))))
            count += cur.rowcount
            known.add(job_key(job))
        db.execute('INSERT INTO batches(id,checked_at,morning,error) VALUES(?,?,?,?)',
                   (batch['id'], checked.isoformat(), bool(batch.get('morning')), batch.get('error', '')))
    return count


LABELS = {'new': '📝 Ожидает твоего решения', 'applied': '✅ Откликнулся', 'declined': '🚫 Не интересно'}


def card(job, decision='new', decided_at=None, include_metrics=True, cv_facts=None, cv_meta=None, timezone='Europe/Warsaw'):
    import presentation
    try:
        if include_metrics and cv_facts == {}:
            metrics = '\n\n📊 ATS-ориентир CV: ' + ('текущий CV ещё не разобран; процент недоступен.' if cv_meta else 'загрузи CV в параметрах поиска, чтобы оценить соответствие.')
        elif include_metrics:
            import application_docs
            metrics = application_docs.card_metrics(job, cv_facts) if cv_facts is not None else application_docs.card_metrics(job)
        else:
            metrics = ''
    except (OSError, ImportError, ValueError):
        metrics = 'ATS-ориентир временно недоступен.'
    published = presentation.publication(job, timezone)
    return ('💼 ' + job['company'] + ' · ' + job['role'] + '\n\n'
            '🕒 ' + published + '\n📍 ' + job['location'] + ' · ' + job.get('format', 'уточнить формат')
            + '\n💰 ' + job.get('salary', 'Вилка не опубликована') + ' · ' + job.get('contract', 'договор уточнить')
            + '\n🛠 ' + job.get('stack', '')
            + ('\n📌 ' + job['note'] if job.get('note') else '')
            + metrics + presentation.cv_line(cv_meta, timezone)
            + '\n\n' + LABELS[decision] + (' · ' + presentation.date(decided_at, timezone) if presentation.date(decided_at, timezone) else '')
            + '\n\n' + job['url'])


def buttons(job, jid=None, decision='new'):
    jid = jid or hashlib.sha256(canonical(job['url']).encode()).hexdigest()[:24]
    rows = [[{'text': '↗ Откликнуться на сайте', 'url': job['url']}]]
    rows.append([{'text': '✅ Я откликнулся', 'callback_data': 'feed:mark:' + jid + ':applied'},
                 {'text': '🚫 Не интересно', 'callback_data': 'feed:mark:' + jid + ':declined'}])
    if decision != 'new':
        rows.append([{'text': '↩ Снять отметку', 'callback_data': 'feed:mark:' + jid + ':new'}])
    rows.append([{'text': '← Вакансии', 'callback_data': 'feed:list:0'}])
    rows.append([{'text': '👀 Непросмотренные', 'callback_data': 'feed:unseen'}])
    return {'inline_keyboard': rows}


def set_decision(root, jid, decision):
    if decision not in LABELS:
        raise ValueError('Unknown decision')
    now = dt.datetime.now(ZONE).isoformat()
    with connect(root) as db:
        row = db.execute('SELECT * FROM vacancies WHERE id=?', (jid,)).fetchone()
        if not row:
            raise ValueError('Job not found')
        if row['decision'] != decision:
            db.execute('UPDATE vacancies SET decision=?,decided_at=?,sent_at=COALESCE(sent_at,?) WHERE id=?', (decision, now, now, jid))
            db.execute('INSERT INTO vacancy_events(job_id,decision,at) VALUES(?,?,?)', (jid, decision, now))
    return row


def mark(bot, config, sender, action, message_id):
    ui.check_recipient(bot, config)
    _, _, jid, decision = action.split(':')
    row = set_decision(bot.ROOT, jid, decision)
    job = json.loads(row['data'])
    if decision == 'new':
        show(bot, config, sender, 'feed:job:' + jid, message_id)
        return
    text = '💼 ' + job['company'] + ' · ' + job['role'] + '\n\n' + ('✅ Откликнуто' if decision == 'applied' else '🚫 Вакансия отклонена')
    markup = {'inline_keyboard': [[{'text': 'Подробнее / изменить отметку', 'callback_data': 'feed:job:' + jid}],
                                  [{'text': '← Все вакансии', 'callback_data': 'feed:list:0'}]]}
    ui.panel(bot, config, sender, text, markup, message_id, key='decision-' + jid)


def send_pending(bot, config, now=None):
    now = now or dt.datetime.now(ZONE)
    now = now.astimezone(ZONE)
    if not 8 <= now.hour < 23:
        return
    with LOCK, (bot.ROOT / '.digest.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with connect(bot.ROOT) as db:
            batches = db.execute('SELECT * FROM batches WHERE done=0 ORDER BY checked_at').fetchall()
            if not batches:
                return
            rows = db.execute("SELECT * FROM vacancies WHERE sent_at IS NULL AND manual_only=0 AND decision='new'").fetchall()
            # Exact timestamps first, then dates, then explicitly undated discoveries.
            delivered = 0
            rows = sorted(rows, key=lambda r: json.loads(r['data']).get('sort_at') or json.loads(r['data']).get('published_at') or '', reverse=True)
            latest = {}
            for batch in batches:
                latest['web' if batch['id'].startswith('web-') else 'collector'] = batch
            error = '; '.join(b['error'] for b in latest.values() if b['error'])
            warning = db.execute("SELECT value FROM meta WHERE key='source-warning-last'").fetchone()
            last_warning = dt.datetime.fromisoformat(warning['value']) if warning else None
            warn_now = not last_warning or (now - last_warning).total_seconds() >= 1800
            if rows:
                import browsing
                browsing.publish(bot, config, bot.api, rows, error=error if warn_now else '')
                if error and warn_now:
                    db.execute("INSERT OR REPLACE INTO meta VALUES('source-warning-last',?)", (now.isoformat(),))
                delivered += len(rows)
                db.commit()
            morning_key = 'morning:' + now.date().isoformat()
            morning = any(b['morning'] and b['checked_at'][:10] == now.date().isoformat() for b in batches)
            if error:
                db.execute("INSERT OR REPLACE INTO meta VALUES('source-error-current',?)", (error,))
                if not rows and warn_now:
                    bot.api(config['token'], 'sendMessage', chat_id=config['chat_id'],
                            text='Проверка некоторых площадок заняла больше времени. Найденные вакансии приходят как обычно; остальные площадки проверю повторно.')
                    db.execute("INSERT OR REPLACE INTO meta VALUES('source-warning-last',?)", (now.isoformat(),))
            else:
                db.execute("DELETE FROM meta WHERE key='source-error-current'")
            if not error and not delivered and morning and not db.execute('SELECT 1 FROM meta WHERE key=?', (morning_key,)).fetchone():
                bot.api(config['token'], 'sendMessage', chat_id=config['chat_id'],
                        text='🔎 Утренний поиск завершён: новых подходящих вакансий не найдено.')
            if morning or (now.hour == 8 and rows):
                db.execute('INSERT OR REPLACE INTO meta VALUES(?,?)', (morning_key, now.isoformat()))
            db.executemany('UPDATE batches SET done=1 WHERE id=?', [(b['id'],) for b in batches])


def recent_rows(root, now):
    with connect(root) as db:
        rows = db.execute("SELECT * FROM vacancies WHERE sent_at IS NULL AND decision='new' ORDER BY first_seen DESC").fetchall()
    eligible = sorted(rows, key=lambda r: (json.loads(r['data']).get('sort_at') or json.loads(r['data']).get('published_at') or '', r['first_seen']), reverse=True)
    return eligible[:5]


def more(bot, config, sender, message_id=None, collection_id=None):
    """One background request; command polling remains responsive."""
    if not MORE_LOCK.acquire(blocking=False):
        ui.panel(bot, config, sender, '🔎 Проверка уже идёт. Результат появится здесь.', HOME, message_id, key='more')
        return
    try:
        result = ui.panel(bot, config, sender, '🔎 Ищу ещё до 5 вакансий, которые тебе не показывал…\nПроверяю No Fluff Jobs, Just Join IT и компании. Это может занять до минуты.', HOME, message_id, key='more', reuse=message_id is not None)
        panel_id = result.get('message_id') if isinstance(result, dict) else message_id
    except Exception:
        MORE_LOCK.release()
        raise
    def run():
        try:
            # Serialize against automatic delivery, including other processes.
            with LOCK, (bot.ROOT / '.digest.lock').open('a') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                import collector
                errors = collector.tick(bot, manual=True) or []
                now = dt.datetime.now(ZONE)
                rows = recent_rows(bot.ROOT, now)
                if rows:
                    import browsing
                    browsing.publish(bot, config, sender, rows, panel_id,
                                     error=('Недоступно страниц: ' + str(len(errors))) if errors else '', collection_id=collection_id)
                else:
                    text = '🔎 Больше подходящих вакансий, которые тебе ещё не показывал, в проверенных списках не найдено.'
                    if errors:
                        text = 'Некоторые площадки пока не ответили. Повторная проверка запланирована.'
                    markup = HOME
                    if collection_id:
                        import browsing
                        markup = browsing.overview_buttons(collection_id)
                    ui.panel(bot, config, sender, text, markup, panel_id, key='more')

        except Exception as error:
            print('Manual search failed:', type(error).__name__, flush=True)
            try:
                ui.panel(bot, config, sender, '⚠️ Проверка не завершилась. Попробуй «Ещё 5 вакансий» позже.', HOME, panel_id, key='more')
            except Exception:
                pass
        finally:
            MORE_LOCK.release()
    threading.Thread(target=run, name='manual-vacancies', daemon=True).start()


def status(root):
    with connect(root) as db:
        latest = db.execute('SELECT * FROM batches ORDER BY checked_at DESC LIMIT 1').fetchone()
    last = latest['checked_at'] if latest else 'ещё не выполнялся'
    return ('🟢 БОТ НА СВЯЗИ\n\nТолько уведомления и ссылки — анкеты заполняешь самостоятельно.\n'
            'Поиск: каждый час, 08:00–22:00 · Варшава.\n'
            'Ночью 23:00–07:59 уведомлений нет.\nПоследняя проверка: ' + last
            + ('\n⚠️ Последний поиск: ' + latest['error'] if latest and latest['error'] else ''))


def show(bot, config, sender, action, message_id=None):
    ui.check_recipient(bot, config)
    markup = HOME
    if action == 'feed:unseen':
        import browsing
        return browsing.unseen(bot, config, sender, message_id)
    if action.startswith('feed:job:'):
        parts = action.split(':')
        selected = parts[3] if len(parts) > 3 else 'all'
        if selected not in ('all', 'unseen', 'applied', 'declined'):
            raise ValueError('Unknown vacancy filter')
        with connect(bot.ROOT) as db:
            history = db.execute("SELECT * FROM vacancies WHERE (? = ? OR decision=? OR (?='unseen' AND viewed_at IS NULL AND decision='new')) ORDER BY first_seen DESC,id", (selected, 'all', selected, selected)).fetchall()
        index = next((i for i, row in enumerate(history) if row['id'] == action.split(':')[2]), None)
        if index is not None:
            import browsing
            cid = browsing.create(bot.ROOT, history)
            return browsing.show(bot, config, sender, cid, index, message_id)
        text = 'Эта вакансия не найдена.'
    elif action.startswith('feed:list:'):
        with connect(bot.ROOT) as db:
            counts = dict(db.execute('SELECT decision,count(*) FROM vacancies GROUP BY decision').fetchall())
        with connect(bot.ROOT) as db:
            unseen_rows = db.execute("SELECT * FROM vacancies WHERE viewed_at IS NULL AND decision='new'").fetchall()
            if getattr(bot, 'SEARCH_PROFILE', None):
                import search_match
                unseen_rows = [r for r in unseen_rows if search_match.matches(json.loads(r['data']), bot.SEARCH_PROFILE)]
            unseen = len(unseen_rows)
        text = '💼 ВАКАНСИИ\n\nВыбери, какие вакансии показать:'
        markup = {'inline_keyboard': [
            [{'text': '👀 Непросмотренные · ' + str(unseen), 'callback_data': 'feed:unseen'}],
            [{'text': '💼 Все · ' + str(sum(counts.values())), 'callback_data': 'feed:filter:all:0'}],
            [{'text': '✅ Откликнулся · ' + str(counts.get('applied', 0)), 'callback_data': 'feed:filter:applied:0'}],
            [{'text': '🚫 Отклонил · ' + str(counts.get('declined', 0)), 'callback_data': 'feed:filter:declined:0'}]]}
        if getattr(bot, 'MULTIUSER', False):
            markup['inline_keyboard'].append([{'text': '⚙️ Параметры поиска', 'callback_data': 'settings:home'}])
    elif action.startswith('feed:filter:'):
        parts = action.split(':')
        selected, page = parts[2], max(0, int(parts[3]))
        if selected not in ('all', 'unseen', 'applied', 'declined'):
            raise ValueError('Unknown vacancy filter')
        with connect(bot.ROOT) as db:
            rows = db.execute("SELECT * FROM vacancies WHERE (? = ? OR decision=? OR (?='unseen' AND viewed_at IS NULL AND decision='new')) ORDER BY first_seen DESC,id LIMIT 9 OFFSET ?", (selected, 'all', selected, selected, page * 8)).fetchall()
        title = {'unseen': '👀 Непросмотренные', 'all': 'Все вакансии', 'applied': '✅ Откликнулся', 'declined': '🚫 Отклонил'}[selected]
        text = '💼 ВАКАНСИИ · ' + title + '\n\nВыбери карточку.'
        if not rows:
            text += '\n\nВ этом разделе пока нет вакансий.'
        keys = []
        for row in rows[:8]:
            job = json.loads(row['data'])
            badge = {'new': '🆕', 'applied': '✅', 'declined': '🚫'}[row['decision']]
            keys.append([{'text': (badge + ' ' + job['company'] + ' · ' + job['role'])[:62], 'callback_data': 'feed:job:' + row['id'] + ':' + selected}])
            text += '\n\n' + (job['company'] + ' · ' + job['role'])[:115] + '\n💰 ' + job.get('salary', 'Вилка не указана')[:150] + '\n' + LABELS[row['decision']]
        nav = []
        if page:
            nav.append({'text': '← Назад', 'callback_data': 'feed:filter:' + selected + ':' + str(page - 1)})
        if len(rows) > 8:
            nav.append({'text': 'Далее →', 'callback_data': 'feed:filter:' + selected + ':' + str(page + 1)})
        if nav:
            keys.append(nav)
        keys.append([{'text': '← Выбрать фильтр', 'callback_data': 'feed:list:0'}])
        keys.append([{'text': '🟢 Статус', 'callback_data': 'home:status'}])
        keys.append([{'text': '👀 Непросмотренные', 'callback_data': 'feed:unseen'}])
        markup = {'inline_keyboard': keys}
    elif action == 'status':
        text = status(bot.ROOT)
    else:
        text = ('🧭 ПОМОЩЬ\n\n💼 Вакансии — сохранённые карточки со ссылками.\n'
                '🟢 Статус — связь и время последнего поиска.\n'
                '👀 Непросмотренные — открыть все сохранённые вакансии, карточки которых ты ещё не видел. Просмотр учитывается после открытия карточки.\n'
                'Откликнуться на сайте — открывает вакансию, данные вводишь сам.\n\n'
                '✅ Я откликнулся / 🚫 Не интересно — сохранить твою отметку. Карточка свернётся; условия и статус доступны в «Вакансии».\n'
                'Frontend React/Angular и frontend-heavy fullstack с Java/Node.js; middle/senior.\n'
                'Подключённые площадки проверяются каждые 5 минут; найденные совпадения приходят сразу после проверки.\n'
                'Если в 08:00 новых нет, придёт короткое уведомление.\n'
                'Дата публикации и первое обнаружение — разные вещи.\n'
                'Для поиска нужны интернет и работающий Codex на ноутбуке.')
    ui.panel(bot, config, sender, text, markup, message_id, key='feed', reuse=message_id is not None)


def commands(bot, config, sender, stopper, timeout):
    import rescue
    rescue.restarted(bot, config, sender)
    control = json.loads(bot.CONTROL.read_text()) if bot.CONTROL.exists() else {}
    if control.get('menu_version') != 'links-6-unseen':
        sender(config['token'], 'setMyCommands', commands=[
            {'command': 'vacancies', 'description': 'Вакансии и ссылки'},
            {'command': 'more', 'description': 'Непросмотренные вакансии'},
            {'command': 'status', 'description': 'Связь и последний поиск'},
            {'command': 'repair', 'description': 'Диагностика и перезапуск'},
            {'command': 'help', 'description': 'Как работает бот'},
            {'command': 'stop', 'description': 'Выключить бота'}])
        sender(config['token'], 'sendMessage', chat_id=config['chat_id'],
               text='👀 «Непросмотренные» — вакансии, карточки которых ты ещё не открывал. Уведомление о подборке не считается просмотром.', reply_markup=KEYBOARD)
        control['menu_version'] = 'links-6-unseen'
        bot.save(bot.CONTROL, control)
    updates = sender(config['token'], 'getUpdates', offset=control.get('offset', 0), timeout=timeout,
                     allowed_updates=['message', 'callback_query'], limit=100)
    for update in updates:
        try:
            query = update.get('callback_query')
            message = query.get('message', {}) if query else update.get('message', {})
            owner = query.get('from', {}) if query else message.get('from', {})
            if owner.get('id') != config['chat_id'] or message.get('chat', {}).get('id') != config['chat_id']:
                continue
            if query:
                threading.Thread(target=lambda q=query: sender(config['token'], 'answerCallbackQuery', callback_query_id=q['id']), daemon=True).start()
                action = query.get('data', '')
                if action == 'repair:check':
                    rescue.check(bot, config, sender, message['message_id'])
                elif action == 'repair:restart':
                    rescue.restart(bot, config, sender, message['message_id'])
                elif action.startswith('browse:'):
                    import browsing
                    browsing.callback(bot, config, sender, action, message['message_id'])
                elif action.startswith('feed:mark:'):
                    mark(bot, config, sender, action, message['message_id'])
                elif action in ('feed:more', 'feed:unseen'):
                    show(bot, config, sender, 'feed:unseen', message['message_id'])
                elif action.startswith(('feed:list:', 'feed:job:', 'feed:filter:')):
                    # Old inline panels may be far above the visible conversation.
                    show(bot, config, sender, action, message['message_id'])
                elif action in ('home:status', 'home:help'):
                    show(bot, config, sender, action.split(':')[1], message['message_id'])
                elif action.startswith(('apply:', 'details:')):
                    # Old cards are links too; never queue an application.
                    import tracker
                    row = tracker.store(bot).get(action.split(':')[1])
                    if row:
                        ui.panel(bot, config, sender, '💼 ' + row['company'] + ' · ' + row['role'] + '\n\nОтклик заполняешь самостоятельно.\n' + row['url'], buttons(row), message['message_id'])
                else:
                    show(bot, config, sender, 'feed:list:0', message['message_id'])
            else:
                text = message.get('text', '').strip()
                command = text.split('@')[0].lower()
                if text == 'Проверить бота' or command == '/repair':
                    rescue.check(bot, config, sender)
                    continue
                if text in ('Непросмотренные', 'Ещё 5 вакансий', 'Загрузить вакансии', 'Больше вакансий') or command == '/more':
                    show(bot, config, sender, 'feed:unseen')
                    continue
                if text == 'Выключить бота' or command == '/stop':
                    control['offset'] = update['update_id'] + 1
                    control['stop_pending'] = True
                    bot.save(bot.CONTROL, control)
                    sender(config['token'], 'sendMessage', chat_id=config['chat_id'], text='⏹ Доставка отключена. Включение — через install_service.py. Расписание поиска Codex управляется отдельно.')
                    stopper()
                    return True
                action = 'feed:list:0' if text in ('Вакансии', 'Нужно моё действие', 'Мои отклики') or command in ('/vacancies', '/applications') else 'status' if text == 'Статус' or command == '/status' else 'help'
                show(bot, config, sender, action)
        except Exception as error:
            rescue.record(bot.ROOT, 'command', error)
            print('Feed UI failed:', type(error).__name__, flush=True)
            sender(config['token'], 'sendMessage', chat_id=config['chat_id'], text='⚠️ Не удалось обновить карточку. Отметка могла сохраниться. Открой «Вакансии» или «Проверить бота».', reply_markup=rescue.MENU)
        finally:
            control['offset'] = update['update_id'] + 1
            bot.save(bot.CONTROL, control)
    return False


if __name__ == '__main__':
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument('batch', type=Path)
    p.add_argument('--root', type=Path, default=None, help='Explicit direct import; default is workspace queue only')
    args = p.parse_args()
    if args.root:
        print('New records:', ingest(args.root, json.loads(args.batch.read_text())))
    else:
        print('Queued in workspace:', enqueue(args.batch))
