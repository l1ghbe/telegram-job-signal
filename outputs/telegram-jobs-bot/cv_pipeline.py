"""Private, version-bound CV parsing for every authenticated account."""
import hashlib
import json
import os
import shutil
from pathlib import Path, PurePosixPath
import subprocess
import sys
import tempfile
import time
import urllib.request
from urllib.parse import quote
import profiles

ERRORS = {
    'no_text': 'В файле нет читаемого текста. Пришли текстовый PDF или DOCX вместо скана.',
    'encrypted': 'PDF защищён паролем. Пришли незашифрованный файл.',
    'too_complex': 'Документ слишком сложный для безопасного разбора. Пришли упрощённый PDF или DOCX.',
    'too_large': 'Файл превышает лимит 200 КБ.',
    'unsupported': 'Поддерживаются только PDF и DOCX.',
    'unreadable': 'Не удалось прочитать документ. Попробуй экспортировать его заново.',
    'download': 'Не удалось получить файл из Telegram. Бот повторит попытку.',
    'timeout': 'Разбор занял слишком много времени. Попробуй упрощённый PDF или DOCX.',
}


class ParseError(Exception):
    def __init__(self, code):
        self.code = code if code in ERRORS else 'unreadable'


def cleanup(store):
    for record in store.users():
        for path in store.account_root(record['user_id']).glob('.cv-parse-*'):
            if not path.is_symlink() and path.is_dir() and time.time() - path.stat().st_mtime > 120:
                shutil.rmtree(path)


def download(app, cv):
    result = app.sender(app.token, 'getFile', file_id=cv['file_id'])
    path = result.get('file_path', '')
    if not path or '..' in PurePosixPath(path).parts or PurePosixPath(path).is_absolute():
        raise ParseError('download')
    if result.get('file_size', 0) > profiles.MAX_CV_BYTES:
        raise ParseError('too_large')
    url = 'https://api.telegram.org/file/bot' + app.token + '/' + quote(path, safe='/')
    with urllib.request.urlopen(url, timeout=25) as response:
        data = response.read(profiles.MAX_CV_BYTES + 1)
    if not data or len(data) > profiles.MAX_CV_BYTES:
        raise ParseError('too_large')
    return data


def parse(data, name, private_root):
    suffix = Path(name).suffix.lower()
    if suffix not in ('.pdf', '.docx'):
        raise ParseError('unsupported')
    with tempfile.TemporaryDirectory(prefix='.cv-parse-', dir=private_root) as directory:
        path = Path(directory) / ('source' + suffix)
        path.write_bytes(data)
        os.chmod(path, 0o600)
        try:
            result = subprocess.run([sys.executable, str(Path(__file__).with_name('cv_extract.py')), str(path)],
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30, check=False)
        except subprocess.TimeoutExpired:
            raise ParseError('timeout')
        try:
            payload = json.loads(result.stdout)
        except (ValueError, UnicodeError):
            raise ParseError('unreadable')
        if result.returncode or payload.get('error'):
            raise ParseError(payload.get('error', 'unreadable'))
        text = payload.get('raw_text')
        if not isinstance(text, str) or not 80 <= len(text) <= 200000:
            raise ParseError('no_text')
        return text


def process(app, uid):
    record = app.store.get(uid)
    cv = record['cv']
    if not cv:
        return False
    key = profiles.cv_ref(cv)
    previous = app.store.cv_analysis(uid, cv)
    if previous['state'] == 'ready' or previous.get('retry_at', 0) > time.time():
        return False
    if not app.store.save_cv_analysis(uid, key, dict(state='processing', started_at=profiles.now())):
        return False
    code = 'download'
    try:
        data = download(app, cv)
        code = 'unreadable'
        text = parse(data, cv['name'], app.store.account_root(uid))
        facts = dict(raw_text=text, source_sha256=hashlib.sha256(data).hexdigest(),
                     source_version=cv.get('version') or key, telegram_cv_ref_hash=key)
        saved = app.store.save_cv_analysis(uid, key, dict(state='ready', facts=facts, parsed_at=profiles.now()))
        if saved:
            app.scan_wakeup.set()
        return saved
    except Exception as error:
        if isinstance(error, ParseError):
            code = error.code
        saved = app.store.save_cv_analysis(uid, key, dict(state='error', error=code, retry_at=time.time() + 300,
                                                        notified=previous.get('notified', False)))
        app.log('cv.analysis', uid, result='warning', error=error)
        if saved and not previous.get('notified'):
            # Only the owner of the uploaded file receives this action-required response.
            app.sender(app.token, 'sendMessage', chat_id=uid, text='Не удалось разобрать текущее CV. ' + ERRORS[code],
                       reply_markup={'inline_keyboard': [[dict(text='Моё CV', callback_data='settings:cv')],
                                                         [dict(text='Повторить разбор', callback_data='settings:cv_retry')]]})
            app.store.save_cv_analysis(uid, key, dict(state='error', error=code, retry_at=time.time() + 300, notified=True))
        return False
