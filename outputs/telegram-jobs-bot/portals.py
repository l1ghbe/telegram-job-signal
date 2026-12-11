"""Read public server-rendered job pages, without browser sessions or an LLM."""
import concurrent.futures
import datetime as dt
import hashlib
import json
import re
import time
import threading
import urllib.request
import urllib.error
import uuid
import http.client
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode, urljoin
from pathlib import Path
import collector
import digest

PAGES = [
    ('jj', 'https://justjoin.it/job-offers/warszawa?skills=React'),
    ('jj', 'https://justjoin.it/job-offers/warszawa?skills=Angular'),
    ('jj', 'https://justjoin.it/job-offers/remote?skills=React'),
    ('jj', 'https://justjoin.it/job-offers/remote?skills=Angular'),
    ('jj', 'https://justjoin.it/job-offers/warszawa/javascript?orderBy=DESC&sortBy=published'),
    ('jj', 'https://justjoin.it/job-offers/all-locations/javascript?workplaceTypes=remote&orderBy=DESC&sortBy=published'),
    ('nfj', 'https://nofluffjobs.com/pl/warszawa/frontend?sort=newest'),
    ('nfj', 'https://nofluffjobs.com/pl/remote/frontend?sort=newest'),
    ('nfj', 'https://nofluffjobs.com/pl/warszawa/fullstack?sort=newest'),
    ('nfj', 'https://nofluffjobs.com/pl/remote/fullstack?sort=newest')]


REQUEST_LOCK = threading.Lock()
LAST_REQUEST = {}
HOST_SLOTS = {host: threading.BoundedSemaphore(2) for host in ('justjoin.it', 'nofluffjobs.com', 'rocketjobs.pl')}

def request_text(req):
    """Retry transient transport failures; respect HTTP rate limits."""
    host = urlsplit(req.full_url).netloc
    slot = HOST_SLOTS.get(host, threading.BoundedSemaphore(2))
    for attempt, timeout in enumerate((18, 25, 30)):
        try:
            with slot:
                with urllib.request.urlopen(req, timeout=timeout) as response:
                    return response.read().decode('utf-8')
        except urllib.error.HTTPError as error:
            if error.code == 308 and attempt < 2 and error.headers:
                target = urljoin(req.full_url, error.headers.get('Location', ''))
                if target != req.full_url and urlsplit(target).scheme == 'https' and urlsplit(target).hostname == urlsplit(req.full_url).hostname:
                    req = urllib.request.Request(target, headers=dict(req.header_items()))
                    continue
            if error.code not in (408, 500, 502, 503, 504) or attempt == 2:
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.IncompleteRead):
            if attempt == 2:
                raise
        time.sleep((1, 3)[attempt])



def read(url, root):
    cache = root / 'portal-cache'
    cache.mkdir(exist_ok=True)
    file = cache / (hashlib.sha256(url.encode()).hexdigest() + '.html')
    if file.exists() and time.time() - file.stat().st_mtime < 300:
        return file.read_text()
    host = urlsplit(url).netloc
    with REQUEST_LOCK:
        with digest.connect(root) as db:
            pause = db.execute('SELECT value FROM meta WHERE key=?', ('rate-limit:' + host,)).fetchone()
        if pause and float(pause['value']) > time.time():
            raise urllib.error.HTTPError(url, 429, 'Source cooldown', {}, None)
        delay = 0.4 - (time.monotonic() - LAST_REQUEST.get(host, 0))
        if delay > 0:
            time.sleep(delay)
        LAST_REQUEST[host] = time.monotonic()
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0', 'Accept': 'text/html'})
    try:
        text = request_text(req)
    except urllib.error.HTTPError as error:
        if error.code == 429:
            retry = error.headers.get('Retry-After', '') if error.headers else ''
            seconds = max(1800, int(retry)) if retry.isdigit() else 1800
            with digest.connect(root) as db:
                db.execute('INSERT OR REPLACE INTO meta VALUES(?,?)', ('rate-limit:' + host, str(time.time() + seconds)))
        raise
    temp = file.with_name(file.name + '.' + uuid.uuid4().hex + '.tmp')
    temp.write_text(text)
    temp.replace(file)
    return text


def objects(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from objects(child)
    elif isinstance(value, list):
        for child in value:
            yield from objects(child)


def flight(text):
    parts = []
    for m in re.finditer(r'self\.__next_f\.push\((.*?)\)</script>', text, re.S):
        value = json.loads(m.group(1))
        if len(value) > 1 and isinstance(value[1], str):
            parts.append(value[1])
    for line in ''.join(parts).splitlines():
        try:
            yield json.loads(line.split(':', 1)[1])
        except (ValueError, IndexError):
            continue


def nfj_state(text):
    m = re.search(r'<script id="serverApp-state"[^>]*>(.*?)</script>', text, re.S)
    if not m:
        raise ValueError('NFJ public listing format changed')
    return json.loads(m.group(1))


def listing(kind, text, allow_empty=False):
    if kind in ('jj', 'rocket'):
        entries = [obj for value in flight(text) for obj in objects(value) if 'companyName' in obj and 'title' in obj and 'slug' in obj]
    else:
        entries = [p for obj in objects(nfj_state(text)) for p in obj.get('postings', [])]
    if not entries and not allow_empty:
        raise ValueError('No readable public job records')
    return entries


def timestamp(value):
    if isinstance(value, (int, float)):
        return dt.datetime.fromtimestamp(value / 1000, dt.timezone.utc).isoformat()
    return value or ''


def candidate(kind, raw):
    if kind in ('jj', 'rocket'):
        if not raw.get('displayOffer', True):
            return None
        places = [raw.get('city', '')] + [p.get('city', '') for p in raw.get('multilocation', [])]
        location = ' / '.join(dict.fromkeys(places))
        remote = raw.get('workplaceType') == 'remote'
        polish_location = re.search(r'warsaw|warszawa|krak[oó]w|cracow|wroc[lł]aw|pozna[nń]|gda[nń]sk|gdynia|katowice|[lł][oó]d[zź]|lublin|szczecin|bydgoszcz|bia[lł]ystok|rzesz[oó]w|toru[nń]|kielce|olsztyn|gliwice|opole|poland|polska', location, re.I)
        if remote and polish_location:
            location += ' / remote Poland'
        return dict(company=raw['companyName'], role=raw['title'], location=location, remote=remote,
                    format=raw.get('workplaceType', ''), url=('https://justjoin.it/job-offer/' if kind == 'jj' else 'https://rocketjobs.pl/oferta-pracy/') + raw['slug'],
                    level=raw.get('experienceLevel', ''), skills=raw.get('requiredSkills', []),
                    salaries=[s for s in raw.get('employmentTypes', []) if s.get('currencySource') == 'original'],
                    published_at=timestamp(raw.get('publishedAt')), rank_date=timestamp(raw.get('lastPublishedAt') or raw.get('publishedAt')),
                    expires=raw.get('expiredAt'))
    location = raw.get('location', {})
    places = location.get('places', [])
    countries = {p.get('country', {}).get('code', '').lower() for p in places}
    remote = bool(raw.get('fullyRemote') or location.get('fullyRemote'))
    loc = ' / '.join(dict.fromkeys(p.get('city', '') for p in places))
    if remote and countries & {'pl', 'pol'}:
        loc += ' / remote Poland'
    return dict(company=raw['name'], role=raw['title'], location=loc, remote=remote, country_codes=sorted(c.upper() for c in countries if len(c) == 2),
                format=location.get('type', ''), url='https://nofluffjobs.com/pl/job/' + raw['url'],
                level=' '.join(raw.get('seniority', [])), skills=[x['value'] for x in raw.get('tiles', {}).get('values', [])],
                salaries=[raw['salary']] if raw.get('salary') else [], published_at=timestamp(raw.get('posted')),
                rank_date=timestamp(raw.get('renewed') or raw.get('posted')), expires=None)


def salaries(values):
    labels, eligible = [], []
    for value in values:
        high, low = value.get('to'), value.get('from')
        if not high:
            continue
        unit = (value.get('unit') or value.get('period') or 'month').lower()
        currency = value.get('currency', 'PLN')
        contract = value.get('type', '')
        label = 'B2B + VAT' if contract == 'b2b' else 'UoP brutto' if contract in ('permanent', 'uop') else contract
        factor = {'hour': 168, 'day': 21, 'month': 1, 'year': 1 / 12}.get(unit)
        if currency == 'PLN' and factor:
            eligible.append(high * factor >= 18000)
        labels.append(f'{low or "?":}–{high} {currency} / {unit} · {label}')
    return ' | '.join(labels) or 'Вилка не опубликована', not eligible or any(eligible)


def detail(kind, job, root, profile=None, parse_only=False):
    text = read(job['url'], root)
    postings = []
    for m in re.finditer(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', text, re.S):
        for obj in objects(json.loads(m.group(1))):
            if obj.get('@type') == 'JobPosting':
                postings.append(obj)
    if not postings:
        if parse_only:
            raise ValueError('Job description could not be parsed')
        return None
    posting = postings[0]
    actual_title = collector.clean(posting.get('title') or job['role'])
    if profile is None and re.search(r'\b(junior|intern|staff|principal|lead|manager|architect)\b', actual_title, re.I):
        return None
    if profile is None and re.search(r'react[ -]?native|\b(?:ios|android)\b', actual_title, re.I) and not re.search(r'\bweb\b|next\.?js|\bhtml\b|\bbrowser\b', collector.clean(posting.get('description', '')), re.I):
        return None
    expires = posting.get('validThrough') or job.get('expires')
    if expires:
        # Python 3.9 accepts only 3/6 fractional digits; public feeds use 2–7.
        expires = re.sub(r'\.(\d+)(?=Z|[+-]\d{2}:?\d{2}|$)', lambda m: '.' + (m[1] + '000000')[:6], expires)
        until = dt.datetime.fromisoformat(expires.replace('Z', '+00:00'))
        if until.tzinfo is None:
            until = until.replace(tzinfo=dt.timezone.utc)
        if until < dt.datetime.now(dt.timezone.utc):
            return None
    description = posting.get('description', '')
    if kind == 'nfj':
        for obj in objects(nfj_state(text)):
            if 'specs' in obj and 'requirements' in obj and 'status' in obj:
                if str(obj['status']).lower() not in ('published', 'active', 'online'):
                    return None
                description += ' ' + json.dumps({k: obj[k] for k in ('specs', 'requirements')}, ensure_ascii=False)
    plain = collector.clean(description)
    match_text = plain + ' ' + job['level'] + ' ' + ' '.join(job['skills'])
    if profile is None and not collector.matches(job['role'], job['location'], match_text, job['remote']):
        return None
    money, fits = salaries(job['salaries'])
    if profile is None and not fits:
        return None
    result = {k: job[k] for k in ('company', 'role', 'url', 'location', 'format', 'published_at')} | dict(
        description=plain, salary=money, contract='См. варианты в вилке', stack=' · '.join(job['skills'][:7]),
        published_label=('Публикация: ' + job['published_at']) if job['published_at'] else 'Дата публикации не указана',
        sort_at=job['rank_date'], note='Проверено на ' + ({'jj': 'Just Join IT', 'rocket': 'RocketJobs', 'nfj': 'No Fluff Jobs'}[kind]) + '. Новая для тебя находка; объявление могло быть опубликовано раньше.')
    result['valid_through'] = until.isoformat() if expires else None
    if profile is not None:
        import search_match
        result.update(level=job['level'], salary_ranges=job['salaries'], country_codes=job.get('country_codes', []))
        if not parse_only and not search_match.matches(result, profile):
            return None
        if not parse_only:
            result['note'] += ' ' + search_match.caveats(result, profile)
    return result



MAX_PAGES = 20
DETAIL_LIMIT = 60


def listing_slice(kind, url, root, cursor=2, budget=3):
    """Refresh page one and advance a bounded, resumable sweep of older pages."""
    found, errors = {}, []
    next_page, complete, checked = cursor, False, 0
    pages = [1] + list(range(max(2, cursor), max(2, cursor) + budget - 1))
    for page in pages:
        try:
            text = read(url if page == 1 else page_url(url, page), root)
            rows = listing(kind, text, allow_empty=True)
            if not rows:
                # Empty results must still have a recognizable source response.
                empty = any(o.get('postings') == [] for o in objects(nfj_state(text))) if kind == 'nfj' else any(o.get('offers') == [] for v in flight(text) for o in objects(v))
                if empty:
                    complete, next_page = True, 2
                    break
                raise ValueError('Unrecognized listing response')
            checked += 1
            for raw in rows:
                key = raw.get('slug') or raw.get('url') or str(raw.get('id'))
                found[key] = raw
            totals = [o['totalPages'] for o in objects(nfj_state(text)) if 'postings' in o and 'totalPages' in o] if kind == 'nfj' else []
            if (totals and page >= max(totals)) or (kind in ('jj', 'rocket') and len(rows) < 50):
                complete, next_page = True, 2
                break
            if page != 1:
                next_page = page + 1
        except urllib.error.HTTPError as error:
            if error.code == 404 and page > 1:
                complete, next_page = True, 2
            else:
                errors.append(kind + ':page' + str(page) + ':HTTP' + str(error.code))
            break
        except Exception as error:
            errors.append(kind + ':page' + str(page) + ':' + type(error).__name__)
            break
    return list(found.values()), errors, dict(cursor=next_page, complete=complete, pages=checked)


def page_url(url, page):
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query))
    query['page'] = str(page)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ''))


def listing_pages(kind, url, root):
    """Follow actual public pagination; NFJ pages contain cumulative postings."""
    found, errors = {}, []
    for page in range(1, MAX_PAGES + 1):
        try:
            text = read(url if page == 1 else page_url(url, page), root)
            rows = listing(kind, text)
            before = len(found)
            for raw in rows:
                key = raw.get('slug') or raw.get('url') or str(raw.get('id'))
                found[key] = raw
            if kind == 'nfj':
                totals = [o['totalPages'] for o in objects(nfj_state(text)) if 'postings' in o and 'totalPages' in o]
                if totals and page >= max(totals):
                    break
            if len(found) == before:
                break
            if kind in ('jj', 'rocket') and len(rows) < 50:
                break
        except urllib.error.HTTPError as error:
            if error.code != 404 or page == 1:
                errors.append(kind + ':page' + str(page) + ':HTTP' + str(error.code))
            break
        except Exception as error:
            errors.append(kind + ':page' + str(page) + ':' + type(error).__name__)
            break
    else:
        errors.append(kind + ':pagination-limit')
    return list(found.values()), errors


def prefilter(job):
    probe = job['role'] + ' ' + job['level'] + ' ' + ' '.join(job['skills'])
    if not re.search(r'warsaw|warszawa|poland', job['location'], re.I):
        return False
    # UI/software engineer titles can be frontend jobs too; confirm on detail page.
    if not re.search(r'front[ -]?end|full[ -]?stack|\breact\b|\bangular\b|\bUI\b', probe, re.I):
        return False
    if re.search(r'junior|\bintern\b|\blead\b|\bstaff\b|principal|manager|architect', job['role'], re.I):
        return False
    return bool(re.search(r'\bmid\b|\bmiddle\b|\bsenior\b|regular', probe, re.I))


def collect(root):
    errors, jobs, candidates = [], [], {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        pending = {pool.submit(listing_pages, kind, url, root): kind for kind, url in PAGES}
        for future in concurrent.futures.as_completed(pending):
            kind = pending[future]
            try:
                rows, failures = future.result()
                errors.extend(failures)
                for raw in rows:
                    job = candidate(kind, raw)
                    if job and prefilter(job):
                        candidates[job['url']] = (kind, job)
            except Exception as error:
                errors.append(kind + ':' + type(error).__name__)
        now = time.time()
        with digest.connect(root) as db:
            db.execute('CREATE TABLE IF NOT EXISTS portal_checks (url TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, checked_at REAL NOT NULL, retry_at REAL NOT NULL, outcome TEXT NOT NULL)')
            seen = {digest.canonical(r['url']) for r in db.execute('SELECT url FROM vacancies WHERE sent_at IS NOT NULL')}
            seen_roles = {digest.job_key(json.loads(r['data'])) for r in db.execute('SELECT data FROM vacancies WHERE sent_at IS NOT NULL')}
            checked = {r['url']: dict(r) for r in db.execute('SELECT * FROM portal_checks')}
        selected = []
        for kind, job in candidates.values():
            url = digest.canonical(job['url'])
            if url in seen or digest.job_key(job) in seen_roles:
                continue
            fingerprint = hashlib.sha256(json.dumps(job, sort_keys=True, ensure_ascii=True).encode()).hexdigest()
            previous = checked.get(url, {})
            if previous.get('fingerprint') == fingerprint and previous.get('retry_at', 0) > now:
                continue
            # Never-checked records first; retries are ordered by oldest check.
            selected.append((previous.get('checked_at', 0), kind, job, fingerprint))
        selected.sort(key=lambda item: item[2]['rank_date'], reverse=True)
        selected.sort(key=lambda item: item[0])
        pending = {pool.submit(detail, kind, job, root): (job, fingerprint) for _, kind, job, fingerprint in selected[:DETAIL_LIMIT]}
        checks = []
        for future in concurrent.futures.as_completed(pending):
            original, fingerprint = pending[future]
            try:
                job = future.result()
                if job:
                    jobs.append(job)
                outcome, delay = ('matched', 3600) if job else ('rejected', 86400)
            except Exception as error:
                errors.append('detail:' + type(error).__name__)
                outcome, delay = 'error', 300
            checks.append((digest.canonical(original['url']), fingerprint, now, now + delay, outcome))
        with digest.connect(root) as db:
            db.executemany('INSERT OR REPLACE INTO portal_checks VALUES(?,?,?,?,?)', checks)
            stats = dict(at=dt.datetime.now(digest.ZONE).isoformat(), candidates=len(candidates), due=len(selected), checked=len(checks), remaining=max(0, len(selected)-len(checks)), matches=len(jobs), errors=errors)
            db.execute('INSERT OR REPLACE INTO meta VALUES(?,?)', ('portal_stats', json.dumps(stats)))
        print('Portal scan:', json.dumps(stats), flush=True)
    jobs.sort(key=lambda j: j.get('sort_at', ''), reverse=True)
    return jobs, errors
