"""Allowlisted operational events: no messages, CVs, settings values or request URLs."""
from collections import defaultdict, deque
from contextlib import contextmanager
import contextvars
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import threading
import time

ACTOR = contextvars.ContextVar('event_actor', default=(None, 'system'))
OUTCOME = contextvars.ContextVar('event_outcome', default='ok')
ACTIONS = {'system', 'start', 'help', 'vacancies.open', 'vacancies.unseen', 'vacancy.open',
           'vacancy.decision', 'documents.request', 'settings.open', 'settings.change', 'settings.input',
           'cv.upload', 'cv.download', 'cv.analysis', 'subscription.pause', 'admin.status', 'admin.control',
           'logs.open', 'logs.export', 'logs.filter', 'unsupported_command', 'unsupported_message',
           'unsupported_callback', 'rate_limited', 'access_denied', 'search.request', 'scan', 'polling', 'metrics.enrichment', 'telegram'}
METHODS = {'sendMessage', 'editMessageText', 'sendDocument', 'getUpdates', 'answerCallbackQuery',
           'setMyCommands', 'getMyCommands', 'getMe', 'getFile'}
RESULTS = {'ok', 'error', 'rejected', 'warning'}


def clean_name(value):
    value = ' '.join(re.sub(r'[\x00-\x1f\x7f]', ' ', str(value)).split())
    value = re.sub(r'\b(?:\d{7,12}:[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+)\b', '[скрыто]', value)
    value = re.sub(r'\S+@\S+\.\S+', '[скрыто]', value)
    return value[:80] or 'Пользователь'


def classify(update, pending=False):
    q = update.get('callback_query')
    if q:
        value = q.get('data', '')
        if value.startswith('logs:'):
            return 'logs.export' if value == 'logs:export' else 'logs.open'
        if value.startswith(('browse:docs:', 'browse:cv:', 'browse:cover:', 'browse:why:')):
            return 'documents.request'
        if value.startswith(('browse:mark:', 'feed:mark:')):
            return 'vacancy.decision'
        if value.startswith(('browse:open:', 'feed:job:')):
            return 'vacancy.open'
        if value in ('feed:unseen', 'feed:more') or value.startswith('browse:more:'):
            return 'vacancies.unseen'
        if value.startswith(('feed:list:', 'feed:filter:')):
            return 'vacancies.open'
        if value == 'settings:download':
            return 'cv.download'
        if value.startswith('settings:'):
            return 'settings.open' if value in ('settings:home', 'settings:cv') else 'settings.change'
        if value.startswith(('admin:', 'repair:')) or value == 'home:status':
            return 'admin.status' if value in ('admin:status', 'admin:check', 'home:status', 'repair:check') else 'admin.control'
        return 'unsupported_callback'
    msg = update.get('message', {})
    if msg.get('document'):
        return 'cv.upload'
    text = msg.get('text', '').strip()
    command = text.split()[0].split('@')[0].lower() if text else ''
    mapping = {'/start': 'start', '/help': 'help', 'Помощь': 'help', '/settings': 'settings.open',
               '/search': 'search.request', '🔎 Найти вакансии': 'search.request', 'Найти вакансии': 'search.request',
               'Параметры поиска': 'settings.open', '⚙️ Параметры поиска': 'settings.open',
               '/vacancies': 'vacancies.open', 'Вакансии': 'vacancies.open', '/more': 'vacancies.unseen',
               'Непросмотренные': 'vacancies.unseen', 'Ещё 5 вакансий': 'vacancies.unseen',
               '/status': 'admin.status', 'Статус': 'admin.status', '/repair': 'admin.status', 'Проверить бота': 'admin.status',
               '/stop': 'admin.control', '/enable': 'admin.control', 'Выключить бота': 'admin.control', 'Включить бота': 'admin.control',
               '/pause': 'subscription.pause', '/logs': 'logs.open', 'Логи': 'logs.open', '📋 Логи': 'logs.open', '/cancel': 'settings.open'}
    if text in mapping or command in mapping:
        return mapping.get(text) or mapping[command]
    if command.startswith('/'):
        return 'unsupported_command'
    return 'settings.input' if pending else 'unsupported_message'


class Log:
    available = True
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = self.root / 'events.sqlite3'
        self.limiter = defaultdict(deque)
        self.lock = threading.Lock()
        self.last_prune = 0
        with self.db() as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript('''CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY, first_at REAL NOT NULL, last_at REAL NOT NULL,
                user_id INTEGER, display_name TEXT NOT NULL, action TEXT NOT NULL, result TEXT NOT NULL,
                http_code INTEGER, error_type TEXT, method TEXT, duration_ms INTEGER,
                text_length INTEGER, document_size INTEGER, repeats INTEGER NOT NULL DEFAULT 1,
                fingerprint TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS events_user_time ON events(user_id,last_at);
                CREATE INDEX IF NOT EXISTS events_result_time ON events(result,last_at);
                CREATE INDEX IF NOT EXISTS events_fingerprint ON events(fingerprint,last_at);
                CREATE TABLE IF NOT EXISTS incidents (
                fingerprint TEXT PRIMARY KEY, event_id INTEGER NOT NULL, last_at REAL NOT NULL,
                notified_at REAL, claim_until REAL NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS admin_queries (admin_id INTEGER PRIMARY KEY, expires_at REAL NOT NULL);''')
        os.chmod(self.path, 0o600)

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=2)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA secure_delete=ON')
        try:
            with db:
                yield db
        finally:
            db.close()

    def allowed(self, uid):
        with self.lock:
            queue = self.limiter[uid]
            now = time.monotonic()
            while queue and now-queue[0] >= 10:
                queue.popleft()
            if len(queue) >= 20:
                return False
            queue.append(now)
            if len(self.limiter) > 5000:
                self.limiter = defaultdict(deque, {k: v for k,v in self.limiter.items() if v and now-v[-1] < 60})
            return True

    def record(self, action, uid=None, name='', result='ok', error=None, method=None, duration_ms=None,
               text_length=None, document_size=None, critical=False):
        if action not in ACTIONS or result not in RESULTS or method is not None and method not in METHODS:
            raise ValueError('Non-allowlisted event')
        if uid is not None and (isinstance(uid, bool) or not isinstance(uid, int) or uid <= 0):
            uid = None
        code = getattr(error, 'code', None)
        code = code if isinstance(code, int) and 100 <= code <= 599 else None
        error_type = type(error).__name__ if error is not None else None
        error_type = error_type if error_type and re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,63}', error_type) else None
        number = lambda v: min(max(int(v), 0), 1000000000) if isinstance(v, (int, float)) and not isinstance(v, bool) else None
        now = time.time()
        fp = hashlib.sha256(json.dumps([uid, action, result, code, error_type, method]).encode()).hexdigest()
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT id FROM events WHERE fingerprint=? AND last_at>? ORDER BY id DESC LIMIT 1', (fp, now-600)).fetchone() if result != 'ok' else None
            if old:
                eid = old['id']
                db.execute('UPDATE events SET last_at=?,repeats=repeats+1 WHERE id=?', (now, eid))
            else:
                cur = db.execute('INSERT INTO events(first_at,last_at,user_id,display_name,action,result,http_code,error_type,method,duration_ms,text_length,document_size,fingerprint) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                                 (now, now, uid, clean_name(name), action, result, code, error_type, method, number(duration_ms), number(text_length), number(document_size), fp))
                eid = cur.lastrowid
            if critical:
                incident = hashlib.sha256(json.dumps([action, code, error_type, method]).encode()).hexdigest()
                db.execute('INSERT INTO incidents(fingerprint,event_id,last_at) VALUES(?,?,?) ON CONFLICT(fingerprint) DO UPDATE SET event_id=excluded.event_id,last_at=excluded.last_at', (incident, eid, now))
        if now-self.last_prune > 3600:
            self.prune(now)
        return eid

    def prune(self, now=None):
        now = now or time.time()
        with self.db() as db:
            db.execute("DELETE FROM events WHERE (result='error' AND last_at<?) OR (result!='error' AND last_at<?)", (now-30*86400, now-14*86400))
            db.execute('DELETE FROM incidents WHERE last_at<?', (now-30*86400,))
            db.execute('DELETE FROM admin_queries WHERE expires_at<?', (now,))
            count=db.execute('SELECT count(*) FROM events').fetchone()[0]
            if count>100000:
                db.execute("DELETE FROM events WHERE id IN (SELECT id FROM events ORDER BY (result='error'),last_at,id LIMIT ?)",(count-100000,))
        self.last_prune = now

    def rows(self, errors=False, uid=None, page=0, limit=8):
        with self.db() as db:
            return [dict(r) for r in db.execute("SELECT * FROM events WHERE (?=0 OR result IN ('error','warning')) AND (? IS NULL OR user_id=?) ORDER BY last_at DESC,id DESC LIMIT ? OFFSET ?",
                                               (int(errors), uid, uid, limit, max(0,page)*limit))]

    def pending(self, admin_id, start=False, cancel=False):
        with self.db() as db:
            if cancel:
                db.execute('DELETE FROM admin_queries WHERE admin_id=?', (admin_id,))
            if start:
                db.execute('INSERT OR REPLACE INTO admin_queries VALUES(?,?)', (admin_id,time.time()+600))
            return db.execute('SELECT 1 FROM admin_queries WHERE admin_id=? AND expires_at>?', (admin_id,time.time())).fetchone() is not None

    def claim_alerts(self):
        now = time.time()
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            rows = db.execute('SELECT * FROM incidents WHERE (notified_at IS NULL OR notified_at<?) AND last_at>COALESCE(notified_at,0) AND claim_until<? ORDER BY last_at LIMIT 3', (now-86400, now)).fetchall()
            for row in rows:
                db.execute('UPDATE incidents SET claim_until=? WHERE fingerprint=?', (now+300,row['fingerprint']))
            return [dict(r) for r in rows]

    def alerted(self, fp):
        with self.db() as db:
            db.execute('UPDATE incidents SET notified_at=?,claim_until=0 WHERE fingerprint=?', (time.time(),fp))

    def export(self, path):
        with self.db() as db, Path(path).open('w', encoding='utf-8') as stream:
            os.chmod(path, 0o600)
            for row in db.execute('SELECT * FROM events WHERE last_at>? ORDER BY last_at DESC LIMIT 1000', (time.time()-86400,)):
                value = dict(row)
                value.pop('fingerprint')
                stream.write(json.dumps(value,ensure_ascii=False)+'\n')


class DisabledLog(Log):
    available = False

    def __init__(self):
        self.limiter=defaultdict(deque)
        self.lock=threading.Lock()

    def record(self,*args,**kwargs):
        return None

    def pending(self,*args,**kwargs):
        return False

    def claim_alerts(self):
        return []

    def rows(self,*args,**kwargs):
        raise RuntimeError('Technical journal unavailable')

    def export(self,*args,**kwargs):
        raise RuntimeError('Technical journal unavailable')
