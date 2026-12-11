"""Private search profiles. No user-controlled filesystem paths or shared inboxes."""
import copy
import hashlib
from contextlib import contextmanager
import datetime as dt
import json
import os
import re
import sqlite3
import unicodedata
import uuid
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from pathlib import Path

CONTRACTS = {'uop': 'UoP — трудовой', 'b2b': 'B2B', 'uz': 'UZ — umowa zlecenie',
             'uod': 'UoD — umowa o dzieło', 'freelance': 'Freelance', 'internship': 'Стажировка'}
MODES = {'remote': 'Удалённо', 'hybrid': 'Гибрид', 'onsite': 'Офис'}
LEVELS = {'intern': 'Стажёр', 'junior': 'Junior', 'mid': 'Middle', 'senior': 'Senior', 'lead': 'Lead / Manager'}
MAX_CV_BYTES = 200 * 1024
EU_COUNTRIES = set('AT BE BG HR CY CZ DK EE FI FR DE GR HU IE IT LV LT LU MT NL PL PT RO SK SI ES SE'.split())
COUNTRIES = {'PL': 'Польша', 'DE': 'Германия', 'NL': 'Нидерланды', 'CZ': 'Чехия',
             'ES': 'Испания', 'PT': 'Португалия', 'FR': 'Франция', 'GB': 'Великобритания',
             'US': 'США', 'CA': 'Канада', 'UA': 'Украина', 'LT': 'Литва'}
ISO_COUNTRIES = set('AD AE AF AG AI AL AM AO AQ AR AS AT AU AW AX AZ BA BB BD BE BF BG BH BI BJ BL BM BN BO BQ BR BS BT BV BW BY BZ CA CC CD CF CG CH CI CK CL CM CN CO CR CU CV CW CX CY CZ DE DJ DK DM DO DZ EC EE EG EH ER ES ET FI FJ FK FM FO FR GA GB GD GE GF GG GH GI GL GM GN GP GQ GR GS GT GU GW GY HK HM HN HR HT HU ID IE IL IM IN IO IQ IR IS IT JE JM JO JP KE KG KH KI KM KN KP KR KW KY KZ LA LB LC LI LK LR LS LT LU LV LY MA MC MD ME MF MG MH MK ML MM MN MO MP MQ MR MS MT MU MV MW MX MY MZ NA NC NE NF NG NI NL NO NP NR NU NZ OM PA PE PF PG PH PK PL PM PN PR PS PT PW PY QA RE RO RS RU RW SA SB SC SD SE SG SH SI SJ SK SL SM SN SO SR SS ST SV SX SY SZ TC TD TF TG TH TJ TK TL TM TN TO TR TT TV TW TZ UA UG UM US UY UZ VA VC VE VG VI VN VU WF WS YE YT ZA ZM ZW'.split())
DEFAULT = dict(roles=[], technologies=[], contracts=[], modes=[], countries=[], cities=[],
               levels=[], languages=[], excluded=[], salary_min=None, salary_max=None,
               currency='PLN', period='month', technology_match='all', include_unknown_salary=True,
               include_unknown_contract=True, remote_europe=False, via_incubator=False, delivery_all_day=False,
               delivery_start='08:00', delivery_end='23:00', timezone='Europe/Warsaw', paused=True, manual_unknown_date=True)


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def user_id(value):
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError('Invalid private user ID')
    return value


def cv_ref(document):
    if not document:
        return None
    identity = document.get('unique_id') or document['file_id']
    version = document.get('version') or document.get('uploaded_at') or ''
    return hashlib.sha256((identity + '\n' + version).encode()).hexdigest()


class Store:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.root, 0o700)
        with self.connect() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS profiles (
                user_id INTEGER PRIMARY KEY, preferences TEXT NOT NULL, pending TEXT,
                cv TEXT, revision INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL)''')
            columns = {row[1] for row in db.execute('PRAGMA table_info(profiles)')}
            if 'role' not in columns:
                db.execute("ALTER TABLE profiles ADD COLUMN role TEXT NOT NULL DEFAULT 'user'")
            if 'cv_generation' not in columns:
                db.execute('ALTER TABLE profiles ADD COLUMN cv_generation INTEGER NOT NULL DEFAULT 0')
                db.execute('UPDATE profiles SET cv_generation=1 WHERE cv IS NOT NULL')
            for name in ('first_name', 'last_name', 'username', 'display_name', 'last_seen_at'):
                if name not in columns:
                    db.execute('ALTER TABLE profiles ADD COLUMN ' + name + ' TEXT')
        os.chmod(self.root / 'profiles.sqlite3', 0o600)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.root / 'profiles.sqlite3', timeout=15)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def ensure(self, uid):
        user_id(uid)
        with self.connect() as db:
            db.execute('INSERT OR IGNORE INTO profiles(user_id,preferences,updated_at) VALUES(?,?,?)',
                       (uid, json.dumps(DEFAULT), now()))
        return self.get(uid)

    def get(self, uid):
        user_id(uid)
        with self.connect() as db:
            row = db.execute('SELECT * FROM profiles WHERE user_id=?', (uid,)).fetchone()
        if not row:
            raise KeyError('Profile not found')
        result = dict(row)
        result['preferences'] = dict(copy.deepcopy(DEFAULT), **json.loads(row['preferences']))
        result['cv'] = json.loads(row['cv']) if row['cv'] else None
        return result

    def set_pending(self, uid, field):
        self.ensure(uid)
        with self.connect() as db:
            db.execute('UPDATE profiles SET pending=? WHERE user_id=?', (field, uid))

    def set_role(self, uid, role):
        if role not in ('user', 'admin'):
            raise ValueError('Invalid account role')
        self.ensure(uid)
        with self.connect() as db:
            db.execute('UPDATE profiles SET role=? WHERE user_id=?', (role, uid))

    def is_admin(self, uid):
        return self.ensure(uid)['role'] == 'admin'

    def record_identity(self, uid, telegram_user):
        """Mutable labels from Telegram; only numeric uid is used for ownership."""
        if telegram_user.get('id') != user_id(uid):
            raise ValueError('Identity owner mismatch')
        self.ensure(uid)
        names = {key: str(telegram_user.get(key) or '')[:128] for key in ('first_name', 'last_name', 'username')}
        display = ' '.join(filter(None, (names['first_name'], names['last_name']))) or names['username'] or 'Пользователь'
        with self.connect() as db:
            db.execute('UPDATE profiles SET first_name=?,last_name=?,username=?,display_name=?,last_seen_at=? WHERE user_id=?',
                       (names['first_name'], names['last_name'], names['username'] or None, display, now(), uid))

    def update(self, uid, **changes):
        user_id(uid)
        if set(changes) - set(DEFAULT):
            raise ValueError('Unknown profile setting')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT preferences FROM profiles WHERE user_id=?', (uid,)).fetchone()
            if not row:
                raise KeyError('Profile not found')
            prefs = {**copy.deepcopy(DEFAULT), **json.loads(row['preferences']), **changes}
            validate(prefs)
            db.execute('UPDATE profiles SET preferences=?,revision=revision+1,updated_at=? WHERE user_id=?',
                       (json.dumps(prefs, ensure_ascii=True), now(), uid))
        return self.get(uid)

    def toggle(self, uid, field, value):
        options = {'contracts': CONTRACTS, 'modes': MODES, 'levels': LEVELS}
        if field not in options or value not in options[field]:
            raise ValueError('Unknown option')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT preferences FROM profiles WHERE user_id=?', (user_id(uid),)).fetchone()
            prefs = dict(copy.deepcopy(DEFAULT), **json.loads(row['preferences']))
            items = prefs[field]
            prefs[field] = [v for v in items if v != value] if value in items else items + [value]
            db.execute('UPDATE profiles SET preferences=?,revision=revision+1,updated_at=? WHERE user_id=?',
                       (json.dumps(prefs), now(), uid))

    def set_cv(self, uid, document):
        # Telegram already stores the uploaded document. Keep only the owning user's file reference.
        if document is not None:
            size = document.get('size')
            if isinstance(size, bool) or not isinstance(size, int) or not 0 < size <= MAX_CV_BYTES:
                raise ValueError('CV должно быть не больше 200 КБ.')
            if not isinstance(document.get('file_id'), str) or not document['file_id']:
                raise ValueError('Требуется ссылка на документ Telegram.')
            document = dict(document, version=uuid.uuid4().hex)
        self.ensure(uid)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('UPDATE profiles SET cv=?,pending=NULL,cv_generation=cv_generation+1,revision=revision+1,updated_at=? WHERE user_id=?',
                       (json.dumps(document) if document else None, now(), uid))
            (self.account_root(uid) / '.cv-analysis.json').unlink(missing_ok=True)

    def cv_analysis(self, uid, document):
        if not document:
            return dict(state='missing')
        key = cv_ref(document)
        try:
            data = json.loads((self.account_root(uid) / '.cv-analysis.json').read_text())
            if isinstance(data, dict) and data.get('user_id') == uid and data.get('source_key') == key:
                if data.get('state') not in ('pending', 'processing', 'ready', 'error'):
                    return dict(state='pending', source_key=key)
                if data['state'] == 'ready':
                    facts = data.get('facts')
                    if not isinstance(facts, dict) or facts.get('telegram_cv_ref_hash') != key or not isinstance(facts.get('raw_text'), str) or not 80 <= len(facts['raw_text']) <= 200000:
                        return dict(state='pending', source_key=key)
                return data
        except (OSError, ValueError, TypeError):
            pass
        return dict(state='pending', source_key=key)

    def save_cv_analysis(self, uid, key, data):
        """Publish analysis only while this exact upload still belongs to this user."""
        user_id(uid)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT cv FROM profiles WHERE user_id=?', (uid,)).fetchone()
            current = json.loads(row['cv']) if row and row['cv'] else None
            if not current or cv_ref(current) != key:
                return False
            path = self.account_root(uid) / '.cv-analysis.json'
            temp = path.with_suffix('.tmp')
            temp.write_text(json.dumps(dict(data, source_key=key, user_id=uid), ensure_ascii=True))
            os.chmod(temp, 0o600)
            temp.replace(path)
        return True

    def users(self):
        with self.connect() as db:
            ids = [row[0] for row in db.execute('SELECT user_id FROM profiles')]
        return [self.get(uid) for uid in ids]

    def account_root(self, uid):
        path = self.root / 'accounts' / str(user_id(uid))
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(path, 0o700)
        return path


def fold(value):
    return ''.join(c for c in unicodedata.normalize('NFKD', str(value).casefold()) if not unicodedata.combining(c))


def items(text, limit=20):
    values = list(dict.fromkeys(x.strip() for x in re.split(r'[,;\n]+', text) if x.strip()))
    if len(values) > limit or any(len(x) > 80 for x in values):
        raise ValueError('Не больше 20 значений, каждое до 80 символов.')
    return values


def validate(p):
    for key in ('delivery_start', 'delivery_end'):
        if not isinstance(p[key], str) or not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', p[key]):
            raise ValueError('Время доставки: ЧЧ:ММ, от 00:00 до 23:59.')
    if p['delivery_start'] == p['delivery_end']:
        raise ValueError('Начало и конец должны отличаться. Для доставки весь день выбери «Круглосуточно».')
    for field in ('roles', 'technologies', 'cities', 'countries', 'languages', 'excluded'):
        if not isinstance(p[field], list) or len(p[field]) > (250 if field == 'countries' else 20) or any(not isinstance(x, str) or not x.strip() or len(x) > 80 for x in p[field]):
            raise ValueError('Некорректный список параметров.')
    for field, options in [('contracts', CONTRACTS), ('modes', MODES), ('levels', LEVELS)]:
        if not isinstance(p[field], list) or set(p[field]) - set(options):
            raise ValueError('Неизвестный вариант настройки.')
    if any(c not in ISO_COUNTRIES for c in p['countries']):
        raise ValueError('Страна: код из двух букв, например PL, DE, NL.')
    for key in ('salary_min', 'salary_max'):
        if p[key] is not None and (isinstance(p[key], bool) or not isinstance(p[key], (int, float)) or not 0 <= p[key] <= 100000000):
            raise ValueError('Зарплата должна быть числом от 0 до 100 000 000.')
    if p['salary_min'] is not None and p['salary_max'] is not None and p['salary_min'] > p['salary_max']:
        raise ValueError('«От» не может быть больше «до».')
    try:
        ZoneInfo(p['timezone'])
    except (ZoneInfoNotFoundError, TypeError, ValueError):
        raise ValueError('Укажи часовой пояс IANA, например Europe/Warsaw или UTC.')
    if p['technology_match'] not in ('all', 'any'):
        raise ValueError('Unknown technology matching mode')
    if p['currency'] not in ('PLN', 'EUR', 'USD', 'GBP') or p['period'] not in ('month', 'year', 'hour'):
        raise ValueError('Неизвестная валюта или период.')
    for field in ('include_unknown_salary', 'include_unknown_contract', 'remote_europe', 'via_incubator', 'delivery_all_day', 'paused', 'manual_unknown_date'):
        if not isinstance(p[field], bool):
            raise ValueError('Ожидалось да/нет.')


def ready(p):
    return bool(p['roles'])


def delivery_open(p, now=None):
    if p['delivery_all_day']:
        return True
    now = now or dt.datetime.now(dt.timezone.utc)
    clock = now.astimezone(ZoneInfo(p['timezone'])).strftime('%H:%M')
    start, end = p.get('delivery_start', '08:00'), p.get('delivery_end', '23:00')
    return start <= clock < end if start < end else clock >= start or clock < end


def parse_text(field, text):
    text = text.strip()
    if field == 'delivery_window':
        match = re.fullmatch(r'\s*((?:[01]?\d|2[0-3]):[0-5]\d)\s*[-–—]\s*((?:[01]?\d|2[0-3]):[0-5]\d)\s*', text)
        if not match:
            raise ValueError('Введи интервал, например 09:00–18:30. Время от 00:00 до 23:59.')
        start, end = (value.zfill(5) for value in match.groups())
        if start == end:
            raise ValueError('Начало и конец должны отличаться. Для всего дня выбери «Круглосуточно».')
        return dict(delivery_start=start, delivery_end=end, delivery_all_day=False)
    if field in ('roles', 'technologies', 'cities', 'countries', 'languages', 'excluded'):
        result = [] if text in ('-', '—') else items(text)
        if field == 'countries':
            aliases = {'poland': 'PL', 'polska': 'PL', 'польша': 'PL', 'germany': 'DE', 'германия': 'DE',
                       'netherlands': 'NL', 'нидерланды': 'NL', 'czechia': 'CZ', 'чехия': 'CZ',
                       'spain': 'ES', 'испания': 'ES', 'portugal': 'PT', 'португалия': 'PT',
                       'france': 'FR', 'франция': 'FR', 'uk': 'GB', 'британия': 'GB', 'великобритания': 'GB',
                       'usa': 'US', 'сша': 'US', 'canada': 'CA', 'канада': 'CA',
                       'switzerland': 'CH', 'швейцария': 'CH'}
            result = list(dict.fromkeys(aliases.get(fold(v), v.upper()) for v in result))
        return {field: result}
    if field == 'timezone':
        return {'timezone': text}
    if field in ('salary_min', 'salary_max'):
        value = None if text in ('-', '—') else text.replace(' ', '').replace('\u00a0', '').replace(',', '.')
        if value is not None and not re.fullmatch(r'\d+(?:\.\d{1,2})?', value):
            raise ValueError('Введи число, например 18000 или 120.50. «-» — без ограничения.')
        return {field: float(value) if value is not None else None}
    raise ValueError('Неизвестное поле.')
