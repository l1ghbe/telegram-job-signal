"""Shared public source cache; matching, retry queues and histories remain per user."""
import concurrent.futures
import datetime as dt
import hashlib
import json
import threading
import time
from urllib.parse import urlsplit
import collector
import digest
import portals
import search_match

PAGES = [('jj', 'https://justjoin.it/job-offers/all-locations'), ('nfj', 'https://nofluffjobs.com/pl'),
         ('rocket', 'https://rocketjobs.pl/oferty-pracy/wszystkie-lokalizacje')]
TTL = 300
LOCK = threading.RLock()
CACHE = {}


def cached(key, operation):
    # One scanner owns discovery; cache never contains user profiles or CVs.
    with LOCK:
        value = CACHE.get(key)
        if value and time.monotonic() - value[0] < TTL:
            return value[1]
    result = operation()
    with LOCK:
        if len(CACHE) >= 500:
            CACHE.clear()
        CACHE[key] = (time.monotonic(), result)
    return result


def read_json(url, cache_root):
    return cached(url, lambda: json.loads(portals.read(url, cache_root)))


def board(source, cache_root):
    kind, slug = source['kind'], source['slug']
    if kind == 'greenhouse':
        return read_json('https://boards-api.greenhouse.io/v1/boards/' + slug + '/jobs?content=true', cache_root)['jobs']
    if kind == 'ashby':
        return read_json('https://api.ashbyhq.com/posting-api/job-board/' + slug, cache_root)['jobs']
    if kind != 'smartrecruiters':
        raise ValueError('Unsupported public source')
    result = []
    for offset in range(0, 2500, 100):
        page = read_json('https://api.smartrecruiters.com/v1/companies/' + slug + '/postings?limit=100&offset=' + str(offset), cache_root)
        result.extend(page.get('content', []))
        if not page.get('content') or len(result) >= page.get('totalFound', 0):
            return result
    raise ValueError('Source pagination limit')


def normalize(source, raw, cache_root, p):
    kind = source['kind']
    loc = raw.get('location') or ''
    codes = []
    if isinstance(loc, dict):
        code = loc.get('country') or ''
        if len(code) == 2:
            codes = [code.upper()]
        loc = loc.get('name') or loc.get('fullLocation') or ', '.join(filter(None, [loc.get('city'), loc.get('country')]))
    remote = bool(raw.get('isRemote') or (raw.get('location', {}).get('remote') if isinstance(raw.get('location'), dict) else False))
    location_type = str(raw.get('workplaceType') or raw.get('workplace_type') or '')
    job = dict(company=source['company'], role=raw.get('title') or raw.get('name', ''), location=loc,
               country_codes=codes, remote=remote, format=location_type or ('Remote' if remote else 'Не указан'),
               contract='Не указан', salary='Вилка не опубликована', stack='', level='', description='')
    if not search_match.matches(job, p, preliminary=True):
        return None
    if kind == 'smartrecruiters':
        ref = raw.get('ref', '')
        if urlsplit(ref).hostname != 'api.smartrecruiters.com':
            raise ValueError('Unexpected public detail URL')
        full = read_json(ref, cache_root)
        sections = full.get('jobAd', {}).get('sections', {})
        description = collector.clean(' '.join(s.get('text', '') for s in sections.values() if isinstance(s, dict)))
        job['level'] = full.get('experienceLevel', {}).get('label', '')
        job['contract'] = full.get('typeOfEmployment', {}).get('label', '') or 'Не указан'
        url = 'https://jobs.smartrecruiters.com/' + source['slug'] + '/' + raw['id']
        published = raw.get('releasedDate')
    else:
        description = collector.clean(raw.get('descriptionPlain') or raw.get('descriptionHtml') or raw.get('content'))
        url = raw.get('jobUrl') or raw.get('absolute_url')
        published = raw.get('publishedAt') if kind == 'ashby' else None
        job['contract'] = raw.get('employmentType') or 'Не указан'
        compensation = raw.get('compensation') or {}
        if isinstance(compensation, dict):
            tiers = compensation.get('compensationTierSummary', '')
            if isinstance(tiers, str) and tiers:
                job['salary'] = collector.clean(tiers)
    if not url or not description or urlsplit(url).scheme != 'https':
        return None
    job.update(url=url, description=description, published_at=published,
               published_label=('Опубликовано: ' + published) if published else 'Дата публикации неизвестна')
    if job['salary'] == 'Вилка не опубликована':
        ranges = search_match.offers(dict(salary=description))
        if ranges:
            job['salary_ranges'] = [dict(**{'from': x['low'], 'to': x['high']}, currency=x['currency'], period=x['period'], type=x['contract'] or '') for x in ranges]
            job['salary'] = ' | '.join(str(x['low']) + '–' + str(x['high']) + ' ' + x['currency'] + ' / ' + str(x['period'] or '?') for x in ranges)
    if not search_match.matches(job, p):
        return None
    job['note'] = 'Открытая позиция в публичном ATS работодателя. ' + search_match.caveats(job, p)
    return job


def collect(root, cache_root, sources, p):
    jobs, errors, checks = [], [], []
    stats = dict(sources_total=len(sources) + len(PAGES), sources_ok=0, candidates=0, detail_checked=0)
    def fetch_source(source):
        return source, board(source, cache_root)
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        pending = {pool.submit(fetch_source, s): s for s in sources}
        for future in concurrent.futures.as_completed(pending):
            source = pending[future]
            try:
                _, raw_jobs = future.result()
                stats['candidates'] += len(raw_jobs)
                for raw in raw_jobs:
                    result = normalize(source, raw, cache_root, p)
                    if result:
                        jobs.append(result)
                stats['sources_ok'] += 1
            except Exception as error:
                errors.append(source['company'] + ':' + type(error).__name__)
    with digest.connect(root) as db:
        db.execute('CREATE TABLE IF NOT EXISTS profile_checks (url TEXT PRIMARY KEY, fingerprint TEXT, retry_at REAL)')
        previous = {r['url']: dict(r) for r in db.execute('SELECT * FROM profile_checks')}
    selected = {}
    for kind, url in PAGES:
        try:
            raw, failures = cached('listing:' + url, lambda k=kind, u=url: portals.listing_pages(k, u, cache_root))
            stats['candidates'] += len(raw)
            errors.extend(failures)
            if not failures:
                stats['sources_ok'] += 1
            for entry in raw:
                job = portals.candidate(kind, entry)
                if not job:
                    continue
                job['stack'] = ' '.join(job['skills'])
                if search_match.matches(job, p, preliminary=True):
                    fingerprint = hashlib.sha256(json.dumps(job, sort_keys=True).encode()).hexdigest()
                    old = previous.get(job['url'], {})
                    if old.get('fingerprint') != fingerprint or old.get('retry_at', 0) <= time.time():
                        selected[job['url']] = (kind, job, fingerprint)
        except Exception as error:
            errors.append(kind + ':' + type(error).__name__)
    # Fair queue: never-checked entries first; a rejected first page cannot starve the rest.
    queue = sorted(selected.values(), key=lambda row: previous.get(row[1]['url'], {}).get('retry_at', 0))
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        pending = {pool.submit(portals.detail, kind, job, cache_root, p): (job, fingerprint) for kind, job, fingerprint in queue[:60]}
        for future in concurrent.futures.as_completed(pending):
            job, fingerprint = pending[future]
            try:
                result = future.result()
                if result:
                    jobs.append(result)
                delay = 3600 if result else 86400
            except Exception as error:
                errors.append('detail:' + type(error).__name__)
                delay = 300
            stats['detail_checked'] += 1
            checks.append((job['url'], fingerprint, time.time() + delay))
    with digest.connect(root) as db:
        db.executemany('INSERT OR REPLACE INTO profile_checks VALUES(?,?,?)', checks)
    stats.update(matches=len(jobs), detail_remaining=max(0, len(queue)-60), errors=errors,
                 checked_at=dt.datetime.now(dt.timezone.utc).isoformat())
    if stats['detail_remaining']:
        stats['errors'].append('detail:queue-pending')
    return jobs, stats
