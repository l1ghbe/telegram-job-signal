"""Shared public source cache; matching, retry queues and histories remain per user."""
import concurrent.futures
from collections import Counter
import datetime as dt
import hashlib
import json
import threading
import time
from urllib.parse import urlsplit, urlencode
import collector
import digest
import portals
import search_match
import publication

PAGES = [('jj', 'https://justjoin.it/job-offers/all-locations'), ('nfj', 'https://nofluffjobs.com/pl'),
         ('rocket', 'https://rocketjobs.pl/oferty-pracy/wszystkie-lokalizacje')]
TTL = 300
LOCK = threading.RLock()
CACHE = {}
MATCHER_VERSION = 'recall-v3-publication'
QUERY_BUDGET = 6


def query_terms(p):
    terms = []
    for role in p['roles']:
        value = search_match.fold(role)
        if any(x in value for x in ('operations', 'operational', 'operacyjn')):
            terms += ['operations', 'operacyjnych']
        elif any(x in value for x in ('project', 'projekt')):
            terms += ['project', 'projekt']
        elif any(x in value for x in ('product', 'produktu')):
            terms += ['product', 'produktu']
        elif any(x in value for x in ('change', 'zmian')):
            terms += ['change', 'zmiana']
        elif any(x in value for x in ('l&d', 'lnd', 'learning', 'szkolen')):
            terms += ['learning', 'szkolen', 'training']
        else:
            terms.append(role)
    return list(dict.fromkeys(terms))


def portal_queries(p, offset=0):
    terms = query_terms(p)
    if not terms:
        return PAGES
    chosen = (terms[offset:] + terms[:offset])[:QUERY_BUDGET]
    return [(kind, ('https://nofluffjobs.com/pl/jobs?' + urlencode({'criteria': 'keyword=' + term, 'sort': 'newest'})) if kind == 'nfj' else base + '?' + urlencode({'keyword': term, 'orderBy': 'DESC', 'sortBy': 'published'}))
            for term in chosen for kind, base in PAGES]


def snapshot_path(cache_root, url):
    directory = cache_root / 'job-details'
    directory.mkdir(exist_ok=True)
    return directory / (hashlib.sha256(url.encode()).hexdigest() + '.json')


def load_snapshot(cache_root, url, fingerprint):
    path = snapshot_path(cache_root, url)
    try:
        record = json.loads(path.read_text())
        expiry = record['job'].get('valid_through')
        if expiry and dt.datetime.fromisoformat(expiry).timestamp() <= time.time():
            return None
        if record['fingerprint'] == fingerprint and time.time() - record['checked_at'] < 3600:
            return record['job']
    except (OSError, ValueError, KeyError):
        pass
    return None


def save_snapshot(cache_root, url, fingerprint, job):
    # Public posting only: never store the user's preferences or profile caveats.
    path = snapshot_path(cache_root, url)
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(dict(fingerprint=fingerprint, checked_at=time.time(), job=job)))
    temp.replace(path)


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


def normalize(source, raw, cache_root, p, rejections=None):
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
    job['published_at'] = raw.get('releasedDate') if kind == 'smartrecruiters' else raw.get('publishedAt') if kind == 'ashby' else None
    age_reason = publication.search_rejection(job, p)
    if age_reason:
        if rejections is not None:
            rejections[age_reason] += 1
        return None
    reason = search_match.rejection_reason(job, p, preliminary=True)
    if reason:
        if rejections is not None:
            rejections[reason] += 1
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
    reason = search_match.rejection_reason(job, p)
    if reason:
        if rejections is not None:
            rejections[reason] += 1
        return None
    job['note'] = 'Открытая позиция в публичном ATS работодателя. ' + search_match.caveats(job, p)
    return job


def collect(root, cache_root, sources, p):
    jobs, errors, checks = [], [], []
    rejects, details_rejected = Counter(), Counter()
    stats = dict(sources_total=len(sources) + len(PAGES), sources_ok=0, candidates=0, detail_checked=0, cached_details=0, queries=0, pages_checked=0, listing_sweep_pending=0)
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
                    try:
                        result = normalize(source, raw, cache_root, p, rejects)
                        if result:
                            jobs.append(result)
                    except Exception as error:
                        errors.append(source['company'] + ':item:' + type(error).__name__)
                stats['sources_ok'] += 1
            except Exception as error:
                errors.append(source['company'] + ':' + type(error).__name__)
    with digest.connect(root) as db:
        db.execute('CREATE TABLE IF NOT EXISTS profile_checks (url TEXT PRIMARY KEY, fingerprint TEXT, retry_at REAL)')
        previous = {r['url']: dict(r) for r in db.execute('SELECT * FROM profile_checks')}
        cursors = {r['key']: r['value'] for r in db.execute("SELECT key,value FROM meta WHERE key LIKE 'listing-cursor:%' OR key LIKE 'listing-query-offset%'")}
        delivered = {r['url'] for r in db.execute('SELECT url FROM vacancies WHERE sent_at IS NOT NULL')}
    terms = query_terms(p)
    mode = p.get('_search_mode', 'all')
    offset_key = 'listing-query-offset:' + mode
    offset = int(cursors.get(offset_key, 0)) % max(1, len(terms))
    queries = portal_queries(p, offset)
    stats['query_variants_deferred'] = max(0, len(terms) - QUERY_BUDGET)
    with digest.connect(root) as db:
        db.execute('INSERT OR REPLACE INTO meta VALUES(?,?)', (offset_key, str((offset + QUERY_BUDGET) % max(1, len(terms)))))
    selected = {}
    portal_ok, portal_failed, unique = set(), set(), set()
    def fetch_listing(kind, url):
        key = 'listing-cursor:' + mode + ':' + hashlib.sha256(url.encode()).hexdigest()
        cursor = int(cursors.get(key, 2))
        raw, failures, progress = cached('listing:' + url + ':' + str(cursor), lambda: portals.listing_slice(kind, url, cache_root, cursor))
        return key, raw, failures, progress
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        pending = {pool.submit(fetch_listing, kind, url): kind for kind, url in queries}
        for future in concurrent.futures.as_completed(pending):
            kind = pending[future]
            stats['queries'] += 1
            try:
                key, raw, failures, progress = future.result()
                stats['pages_checked'] += progress['pages']
                stats['listing_sweep_pending'] += int(not progress['complete'])
                with digest.connect(root) as db:
                    db.execute('INSERT OR REPLACE INTO meta VALUES(?,?)', (key, str(progress['cursor'])))
                errors.extend(failures)
                (portal_failed if failures else portal_ok).add(kind)
                for entry in raw:
                    try:
                        job = portals.candidate(kind, entry)
                    except Exception as error:
                        portal_failed.add(kind)
                        errors.append(kind + ':item:' + type(error).__name__)
                        continue
                    if not job or job['url'] in unique:
                        continue
                    unique.add(job['url'])
                    stats['candidates'] += 1
                    age_reason = publication.search_rejection(job, p)
                    if age_reason:
                        rejects[age_reason] += 1
                        continue
                    job['stack'] = ' '.join(job['skills'])
                    reason = search_match.rejection_reason(job, p, preliminary=True)
                    if reason:
                        rejects[reason] += 1
                        continue
                    fingerprint = hashlib.sha256((MATCHER_VERSION + json.dumps(job, sort_keys=True)).encode()).hexdigest()
                    saved = load_snapshot(cache_root, job['url'], fingerprint)
                    if saved:
                        stats['cached_details'] += 1
                        reason = search_match.rejection_reason(saved, p)
                        if reason:
                            details_rejected[reason] += 1
                        else:
                            result = dict(saved)
                            result['note'] += ' ' + search_match.caveats(result, p)
                            jobs.append(result)
                        continue
                    old = previous.get(job['url'], {})
                    if old.get('fingerprint') != fingerprint or old.get('retry_at', 0) <= time.time():
                        selected[job['url']] = (kind, job, fingerprint)
            except Exception as error:
                portal_failed.add(kind)
                errors.append(kind + ':' + type(error).__name__)
    stats['sources_ok'] += len(portal_ok - portal_failed)
    # Fair queue: never-checked entries first; a rejected first page cannot starve the rest.
    queue = sorted(selected.values(), key=lambda row: (row[1]['url'] in delivered, previous.get(row[1]['url'], {}).get('retry_at', 0)))
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        pending = {pool.submit(portals.detail, kind, job, cache_root, p, parse_only=True): (job, fingerprint) for kind, job, fingerprint in queue[:60]}
        for future in concurrent.futures.as_completed(pending):
            job, fingerprint = pending[future]
            try:
                result = future.result()
                if result:
                    save_snapshot(cache_root, job['url'], fingerprint, result)
                    reason = search_match.rejection_reason(result, p)
                    if reason:
                        details_rejected[reason] += 1
                    else:
                        result = dict(result)
                        result['note'] += ' ' + search_match.caveats(result, p)
                        jobs.append(result)
                delay = 3600 if result else 86400
            except Exception as error:
                errors.append('detail:' + type(error).__name__)
                delay = 300
            stats['detail_checked'] += 1
            checks.append((job['url'], fingerprint, time.time() + delay))
    with digest.connect(root) as db:
        db.executemany('INSERT OR REPLACE INTO profile_checks VALUES(?,?,?)', checks)
    jobs = list({digest.canonical(job['url']): job for job in jobs}.values())
    stats.update(matches=len(jobs), detail_remaining=max(0, len(queue)-60), errors=list(dict.fromkeys(errors)), prefilter_rejections=dict(rejects), detail_rejections=dict(details_rejected),
                 checked_at=dt.datetime.now(dt.timezone.utc).isoformat())
    return jobs, stats
