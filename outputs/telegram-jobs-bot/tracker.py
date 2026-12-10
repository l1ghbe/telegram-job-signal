"""SQLite job tracker; owner commands are routed through the bot's authorization."""
import csv
import datetime as dt
import hashlib
import io
import json
import os
import sqlite3
import ui
from contextlib import contextmanager
from zoneinfo import ZoneInfo

LABELS = {'found': 'Найдена', 'approved': 'Выбрана для отклика',
          'processing': 'Заполняется', 'waiting': 'Нужен мой ответ',
          'submitted': 'Отправлена', 'skipped': 'Пропущена',
          'interview': 'Интервью', 'rejected': 'Отказ', 'offer': 'Оффер',
          'needs_review': 'Нужна проверка'}
LABELS.update(cancelled='Отменена', cancelling='Останавливается')
FILTERS = {'all': ('Все вакансии', None),
           'catalog': ('Каталог вакансий', ['found', 'skipped']),
           'applications': ('Мои отклики', ['submitted', 'interview', 'rejected', 'offer']),
           'actions': ('Нужно моё действие', ['found', 'approved', 'processing', 'waiting', 'needs_review', 'cancelling']),
           'active': ('В работе', ['approved', 'processing', 'waiting', 'needs_review']),
           'rejected': ('Отказы', ['rejected']),
           'inbox': ('Вакансии · ещё не просмотрены', ['found']),
           'skipped': ('Пропущенные вакансии', ['skipped']),
           'sent': ('Отправленные · ожидают ответа', ['submitted']),
           'waiting': ('Нужен мой ответ', ['waiting']),
           'progress': ('Интервью и офферы', ['interview', 'offer'])}
_STORES = {}


def now():
    return dt.datetime.now(ZoneInfo('Europe/Warsaw')).isoformat(timespec='seconds')


class Store:
    def __init__(self, path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS jobs (
              id TEXT PRIMARY KEY, url TEXT UNIQUE NOT NULL, company TEXT NOT NULL,
              role TEXT NOT NULL, contract TEXT, salary TEXT, expectations TEXT,
              location TEXT, format TEXT, found_at TEXT, approved_at TEXT,
              submitted_at TEXT, updated_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'found',
              source TEXT NOT NULL DEFAULT 'discovery', evidence TEXT NOT NULL DEFAULT '',
              details TEXT NOT NULL DEFAULT '{}');
            CREATE TABLE IF NOT EXISTS events (
              id INTEGER PRIMARY KEY, job_id TEXT NOT NULL, at TEXT NOT NULL,
              status TEXT NOT NULL, source TEXT NOT NULL, note TEXT NOT NULL,
              FOREIGN KEY(job_id) REFERENCES jobs(id));
            CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status,updated_at);
            CREATE TABLE IF NOT EXISTS imports (key TEXT PRIMARY KEY);
            ''')
        os.chmod(path, 0o600)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        try:
            with db:
                yield db
        finally:
            db.close()

    def upsert(self, job, job_id=None):
        job_id = job_id or hashlib.sha256(job['url'].encode()).hexdigest()[:24]
        timestamp = now()
        values = [job_id, job['url'], job['company'], job['role']]
        values += [job.get(k, '') for k in ['contract', 'salary', 'expectations', 'location', 'format']]
        values += [job.get('date', timestamp), timestamp, json.dumps(job, ensure_ascii=False)]
        with self.connect() as db:
            db.execute('''INSERT INTO jobs
                (id,url,company,role,contract,salary,expectations,location,format,found_at,updated_at,details)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(url) DO NOTHING''', values)
            row = db.execute('SELECT id FROM jobs WHERE url=?', (job['url'],)).fetchone()
        return row['id']

    def get(self, job_id):
        with self.connect() as db:
            row = db.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
        return dict(row) if row else None

    def status(self, job_id, status, source, note='', at=None):
        if status not in LABELS:
            raise ValueError('Unknown status')
        if status == 'submitted' and source != 'manual' and not note.strip():
            raise ValueError('Submission confirmation is required')
        timestamp = at or now()
        with self.connect() as db:
            row = db.execute('SELECT status,source FROM jobs WHERE id=?', (job_id,)).fetchone()
            if not row:
                raise ValueError('Unknown job')
            if row['status'] == status:
                return
            # A late agent/import must not overwrite the user's decision or a final outcome.
            if source != 'manual' and (row['source'] == 'manual' or row['status'] in ('interview', 'rejected', 'offer')):
                return
            if source != 'manual' and row['status'] == 'submitted':
                return
            if source == 'migration' and row['status'] != 'found':
                return
            db.execute('''UPDATE jobs SET status=?,source=?,evidence=?,updated_at=?,
                approved_at=CASE WHEN ?='approved' THEN COALESCE(approved_at,?) ELSE approved_at END,
                submitted_at=CASE WHEN ?='submitted' THEN COALESCE(submitted_at,?) ELSE submitted_at END
                WHERE id=?''', (status, source, note, timestamp, status,
                               timestamp if source != 'migration' else None, status, timestamp, job_id))
            db.execute('INSERT INTO events(job_id,at,status,source,note) VALUES (?,?,?,?,?)',
                       (job_id, timestamp, status, source, note))

    def result(self, job_id, result, at=None):
        status = result.get('status')
        if status not in ('submitted', 'waiting', 'needs_review'):
            raise ValueError('Invalid agent result status')
        evidence = result.get('evidence', '')
        if status == 'submitted' and not evidence.strip():
            raise ValueError('No submission evidence')
        existing = self.get(job_id)
        if existing and (existing['source'] == 'manual' or existing['status'] in ('submitted', 'interview', 'rejected', 'offer')):
            return
        with self.connect() as db:
            db.execute('UPDATE jobs SET expectations=COALESCE(NULLIF(?,\'\'),expectations), '
                       'contract=COALESCE(NULLIF(?,\'\'),contract) WHERE id=?',
                       (result.get('salary', ''), result.get('contract', ''), job_id))
        self.status(job_id, status, 'agent', evidence or result.get('report', ''), at=at)

    def rows(self, group='all', page=0):
        if group not in FILTERS or page < 0:
            raise ValueError('Invalid filter')
        statuses = FILTERS[group][1]
        where = ' WHERE status IN (' + ','.join('?' for _ in statuses) + ')' if statuses else ''
        args = list(statuses or [])
        with self.connect() as db:
            total = db.execute('SELECT COUNT(*) FROM jobs' + where, args).fetchone()[0]
            rows = db.execute('SELECT * FROM jobs' + where + ' ORDER BY updated_at DESC,id LIMIT 10 OFFSET ?',
                              args + [page * 10]).fetchall()
        return [dict(r) for r in rows], total

    def history(self, job_id):
        with self.connect() as db:
            return [dict(r) for r in db.execute('SELECT * FROM events WHERE job_id=? ORDER BY id DESC LIMIT 10', (job_id,))]

    def export(self, group='all'):
        statuses = FILTERS[group][1]
        where = ' WHERE status IN (' + ','.join('?' for _ in statuses) + ')' if statuses else ''
        with self.connect() as db:
            rows = db.execute('SELECT company,role,url,status,contract,salary,expectations,found_at,approved_at,submitted_at,updated_at,source FROM jobs'
                              + where + ' ORDER BY updated_at DESC', statuses or []).fetchall()
        output = io.StringIO(newline='')
        writer = csv.writer(output, delimiter=';')
        writer.writerow(['Компания', 'Позиция', 'Ссылка', 'Статус', 'Договор', 'Вилка',
                         'Ожидания', 'Найдена', 'Выбрана', 'Отправлена', 'Обновлена', 'Источник статуса'])
        for row in rows:
            values = list(row)
            values[3] = LABELS[values[3]]
            # Prevent formula execution when opened in a spreadsheet.
            writer.writerow(["'" + str(v) if str(v or '').lstrip().startswith(('=', '+', '-', '@')) else v for v in values])
        return output.getvalue().encode('utf-8-sig')

    def migrate(self, work, runtime):
        """Idempotent import: no prose-based guesses about historical submissions."""
        review_path = runtime / '.review.json'
        review = json.loads(review_path.read_text()) if review_path.exists() else {}
        decisions = review.get('decisions', {})
        for path in (work / 'telegram-jobs').glob('*.json'):
            try:
                job = json.loads(path.read_text())
                jid = self.upsert(job, path.stem)
                key = 'decision:' + path.stem
                with self.connect() as db:
                    imported = db.execute('SELECT 1 FROM imports WHERE key=?', (key,)).fetchone()
                if not imported and path.stem in decisions:
                    self.status(jid, 'approved' if decisions[path.stem] == 'approved' else 'skipped',
                                'migration', 'Выбор импортирован; точная дата выбора неизвестна')
                    with self.connect() as db:
                        db.execute('INSERT OR IGNORE INTO imports(key) VALUES (?)', (key,))
            except (ValueError, KeyError, TypeError):
                continue
        for path in (work / 'telegram-answers').glob('*.json'):
            key = 'answer:' + path.name
            with self.connect() as db:
                imported = db.execute('SELECT 1 FROM imports WHERE key=?', (key,)).fetchone()
            if imported:
                continue
            try:
                answer = json.loads(path.read_text())
                question = answer['question']
                jid = self.upsert(question, answer.get('job_id'))
                status = answer.get('status')
                if status == 'processed':
                    if isinstance(answer.get('result'), dict):
                        if answer['result'].get('status') == 'submitted' and not answer.get('completed_at'):
                            # Don't invent a historical application date when the DB is rebuilt.
                            if not self.get(jid)['submitted_at']:
                                self.status(jid, 'needs_review', 'legacy', 'Есть результат отправки, но точная дата неизвестна')
                        else:
                            self.result(jid, answer['result'], at=answer.get('completed_at'))
                    else:
                        # Legacy processed means a CLI run ended, not that an application was sent.
                        self.status(jid, 'needs_review', 'legacy', 'Старая обработка завершена; отправка не подтверждена')
                elif status == 'needs_review':
                    self.status(jid, 'needs_review', 'legacy', 'Нужно проверить результат старого запуска')
                else:
                    continue
                with self.connect() as db:
                    db.execute('INSERT OR IGNORE INTO imports(key) VALUES (?)', (key,))
            except (ValueError, KeyError, TypeError):
                continue


def store(bot):
    path = bot.ROOT / 'applications.sqlite3'
    if path not in _STORES:
        _STORES[path] = Store(path)
    return _STORES[path]


def actions_for_vacancy(jid):
    return [[{'text': '✅ Откликнуться', 'callback_data': 'apply:' + jid},
             {'text': 'Пропустить', 'callback_data': 'skip:' + jid}],
            [{'text': 'Подробнее', 'callback_data': 'details:' + jid}],
            [{'text': '← Нужно моё действие', 'callback_data': 'track:list:actions:0'}]]


def menu():
    return {'inline_keyboard': [
        [{'text': 'Нужно моё действие', 'callback_data': 'track:list:actions:0'}],
        [{'text': 'Мои отклики', 'callback_data': 'track:list:applications:0'}],
        [{'text': 'Главное меню', 'callback_data': 'home:help'}]]}


def show_menu(bot, config, sender, message_id=None):
    callback(bot, config, {'from': {'id': config['chat_id']},
             'message': {'message_id': message_id, 'chat': {'id': config['chat_id'], 'type': 'private'}},
             'data': 'track:list:applications:0'}, sender)


def callback(bot, config, query, sender):
    if (query.get('from', {}).get('id') != config['chat_id']
        or query.get('message', {}).get('chat', {}).get('id') != config['chat_id']
        or query.get('message', {}).get('chat', {}).get('type') != 'private'):
        sender(config['token'], 'answerCallbackQuery', callback_query_id=query['id'], text='Недоступно')
        return
    if query.get('id'):
        sender(config['token'], 'answerCallbackQuery', callback_query_id=query['id'], text='Готово')
    parts = query.get('data', '').split(':')
    db = store(bot)
    def send(text, markup=None):
        ui.panel(bot, config, sender, text[:3500], markup or menu(),
                 query.get('message', {}).get('message_id'),
                 reuse=query.get('message', {}).get('message_id') is not None)
    if parts == ['track', 'menu']:
        show_menu(bot, config, sender, query.get('message', {}).get('message_id'))
    elif parts == ['track', 'export']:
        bot.send_document(config, 'applications.csv', db.export('applications'))
    elif len(parts) == 3 and parts[1] == 'question':
        row = db.get(parts[2])
        if not row or row['status'] in ('cancelled', 'cancelling'):
            send('⏹ Этот отклик отменён. Вопросы закрыты.')
            return
        for path in (bot.ROOT / 'exchange/questions').glob('*.json'):
            question = json.loads(path.read_text())
            if question.get('url') != row['url'] or (bot.ROOT / 'exchange/answers' / path.name).exists():
                continue
            result = sender(config['token'], 'sendMessage', chat_id=config['chat_id'],
                text=bot.formatted('❓ НУЖЕН ТВОЙ ОТВЕТ\n\n' + row['company'] + ' · ' + row['role']
                    + '\n\n' + question['question'] + '\n\nОтветь на это сообщение; ответ только для этой заявки.'),
                parse_mode='HTML', reply_markup={'force_reply': True, 'selective': True})
            with bot.QUESTION_LOCK:
                state_path = bot.QUESTION_STATE
                state = json.loads(state_path.read_text()) if state_path.exists() else {}
                state.setdefault('question_messages', {})[str(result['message_id'])] = path.stem
                bot.save(state_path, state)
            return
        send('📌 Неотвеченных вопросов больше нет. Текущий этап можно проверить в «Ход обработки».')
    elif len(parts) == 4 and parts[1] == 'list':
        group = {'all': 'actions', 'catalog': 'actions', 'inbox': 'actions',
                 'active': 'actions', 'skipped': 'actions'}.get(parts[2], parts[2])
        try:
            page = int(parts[3])
            rows, total = db.rows(group, page)
        except ValueError:
            return
        text = ('📒 ' + FILTERS[group][0].upper() + '\n\nВсего: ' + str(total)
                + ' · Страница ' + str(page + 1)
                + ('\n\nВ этом разделе пока нет записей.' if not rows else ''))
        if group == 'actions':
            text += '\n\nЗдесь всё до отправки: выбрать вакансию, ответить на вопрос или проверить ошибку.'
        else:
            text += '\n\nЗдесь отправленные заявки и дальнейшие результаты. Неотправленные — в «Нужно моё действие».'
        keyboard = []
        for number, row in enumerate(rows, page * 10 + 1):
            text += ('\n\n' + str(number) + '. ' + row['company'][:55] + ' · ' + row['role'][:65]
                     + '\n' + LABELS[row['status']] + ' · '
                     + (row['expectations'] or row['salary'] or 'Зарплата не указана')[:70])
            keyboard.append([{'text': str(number) + '. ' + row['company'][:35],
                              'callback_data': 'track:job:' + row['id']}])
        navigation = []
        if page:
            navigation.append({'text': '← Назад', 'callback_data': 'track:list:' + group + ':' + str(page - 1)})
        if (page + 1) * 10 < total:
            navigation.append({'text': 'Далее →', 'callback_data': 'track:list:' + group + ':' + str(page + 1)})
        if navigation:
            keyboard.append(navigation)
        if group == 'actions':
            keyboard += [[{'text': 'Обновить список', 'callback_data': 'track:list:actions:0'}],
                         [{'text': 'Мои отклики', 'callback_data': 'track:list:applications:0'}]]
        else:
            keyboard += [[{'text': 'Все отклики', 'callback_data': 'track:list:applications:0'},
                          {'text': 'Только отказы', 'callback_data': 'track:list:rejected:0'}],
                         [{'text': 'Скачать CSV', 'callback_data': 'track:export'}],
                         [{'text': 'Нужно моё действие', 'callback_data': 'track:list:actions:0'}]]
        keyboard.append([{'text': 'Главное меню', 'callback_data': 'home:help'}])
        send(text, {'inline_keyboard': keyboard})
    elif len(parts) >= 3 and parts[1] in ('job', 'change', 'set'):
        jid = parts[2]
        row = db.get(jid)
        if not row:
            send('Запись не найдена.')
            return
        if parts[1] == 'set' and len(parts) == 4:
            # Manual status is record keeping, never permission to apply or resend.
            status = parts[3]
            if status not in ('submitted', 'interview', 'rejected', 'offer', 'needs_review'):
                return
            db.status(jid, status, 'manual', 'Пользователь изменил статус через Telegram')
            send('✅ СТАТУС ОБНОВЛЁН\n\n' + row['company'] + ' · ' + row['role']
                 + '\n' + LABELS[status] + '\nИсточник: вручную. Никакие заявки этим действием не отправляются.',
                 {'inline_keyboard': [[{'text': '← К записи', 'callback_data': 'track:job:' + jid}]]})
        elif parts[1] == 'change':
            send('📝 ИЗМЕНИТЬ СТАТУС\n\n' + row['company'] + ' · ' + row['role']
                 + '\nВыбери фактический статус. Это только запись в журнале.',
                 {'inline_keyboard': [[{'text': LABELS[s], 'callback_data': 'track:set:' + jid + ':' + s}]
                                      for s in ['submitted', 'interview', 'rejected', 'offer', 'needs_review']]
                                      + [[{'text': '← К записи', 'callback_data': 'track:job:' + jid}]]})
        else:
            if row['status'] == 'found':
                import review
                job = json.loads(row['details'])
                send(review.card(job), {'inline_keyboard': actions_for_vacancy(jid)})
                return
            history = '\n'.join(e['at'][:16] + ' · ' + LABELS[e['status']] + ' · ' + e['source']
                                for e in db.history(jid)[:5])
            actions = []
            if row['status'] in ('approved', 'processing', 'waiting', 'needs_review'):
                actions.append([{'text': '⏹ Отменить отклик', 'callback_data': 'cancel:' + jid}])
            if row['status'] == 'waiting':
                actions.append([{'text': '❓ Ответить на вопрос', 'callback_data': 'track:question:' + jid}])
            if row['status'] == 'needs_review':
                actions.append([{'text': 'Открыть исходную форму', 'url': row['url']}])
            if row['status'] == 'found':
                actions.append([{'text': '✅ Откликнуться', 'callback_data': 'apply:' + jid},
                                {'text': 'Пропустить', 'callback_data': 'skip:' + jid}])
                actions.append([{'text': 'Описание и условия', 'callback_data': 'details:' + jid}])
            actions += [[{'text': '← Нужно моё действие', 'callback_data': 'track:list:actions:0'}],
                        [{'text': '⏱ Ход обработки', 'callback_data': 'progress:' + jid}],
                        [{'text': 'Изменить статус', 'callback_data': 'track:change:' + jid}],
                        [{'text': 'Мои отклики', 'callback_data': 'track:menu'}]]
            send('💼 ' + row['company'] + ' · ' + row['role'] + '\n\n'
                 + 'Статус: ' + LABELS[row['status']] + '\nИсточник: ' + row['source']
                 + '\nДоговор: ' + (row['contract'] or 'Не указан')
                 + '\nВилка: ' + (row['salary'] or 'Не указана')
                 + '\nОжидания: ' + (row['expectations'] or 'Не указаны')
                 + '\nНайдена: ' + (row['found_at'] or 'Неизвестно')
                 + '\nОтправлена: ' + (row['submitted_at'] or 'Не подтверждено')
                 + '\nОснование: ' + (row['evidence'][:700] or '—')
                 + '\n\n📌 ИСТОРИЯ\n' + (history or 'Нет изменений') + '\n\n' + row['url'],
                 {'inline_keyboard': actions})


RESULT_SCHEMA = {'type': 'object', 'additionalProperties': False,
                 'required': ['report', 'status', 'evidence', 'salary', 'contract'],
                 'properties': {'report': {'type': 'string'},
                                'status': {'type': 'string', 'enum': ['submitted', 'waiting', 'needs_review']},
                                'evidence': {'type': 'string'}, 'salary': {'type': 'string'},
                                'contract': {'type': 'string'}}}
