"""Hourly ATS polling without an LLM. Public board endpoints only."""
import concurrent.futures
import datetime as dt
import html
import json
import re
import urllib.request
import urllib.error
import http.client
import time
import digest


def clean(value):
    return ' '.join(re.sub('<[^>]+>', ' ', html.unescape(value or '')).split())


def salary_info(text):
    pattern = r'(\d{2,3}(?:[ ,\u00a0]\d{3})|\d{4,6})\s*[–—-]\s*(\d{2,3}(?:[ ,\u00a0]\d{3})|\d{4,6})\s*(?:PLN|zł)'
    match = re.search(pattern, text, re.I)
    if not match:
        return None
    low, high = [int(re.sub(r'\D', '', n)) for n in match.groups()]
    context = text[max(0, match.start() - 50):match.end() + 65].lower()
    annual = bool(re.search(r'annual|per year|rocz|/year', context)) or low >= 100000
    if annual:
        low, high = low / 12, high / 12
    b2b = 'b2b' in context and not re.search(r'uop|employment|umowa o prac', context)
    minimum = 18000
    return high >= minimum, match.group(0) + (' / год' if annual else ' / месяц')


def matches(title, location, text, remote=False):
    title, location, text = title.lower(), location.lower(), text.lower()
    if re.search(r'\b(junior|intern|staff|principal|lead|manager|architect)\b', title):
        return False
    if re.search(r'react[ -]?native|\b(?:ios|android)\b', title) and (not re.search(r'\bweb\b|front[ -]?end', title) or not re.search(r'\bweb\b|next\.?js|\bhtml\b|\bbrowser\b', text)):
        return False
    frontend = bool(re.search(r'front[ -]?end|\breact\b|\bangular\b|\bui\b', title))
    fullstack = bool(re.search(r'full[ -]?stack|\bfs\b', title)) or (bool(re.search(r'\.net|c#', title)) and not bool(re.search(r'front[ -]?end', title)))
    if re.search(r'\bvue(?:\.js)?\b|\bsvelte\b', title) and not re.search(r'\breact\b|\bangular\b', title):
        return False
    if re.search(r'\bjava\b|\bc\+\+|\bphp\b|\bsymfony\b|\bpython\b', title) and not re.search(r'front[ -]?end', title):
        fullstack = True
    if re.search(r'(?:looking for|seeking|poszukujemy)\s+(?:(?:a|an|the|senior)\s+)*full[ -]?stack', text):
        fullstack = True
    if fullstack:
        if re.search(r'backend[ -]?first|(?:[6-9]\d|100)\s*%\s*(?:backend|back[ -]?end)', text):
            return False
        frontend = bool(re.search(r'front[ -]?end[ -]?(?:heavy|focused|leaning)|primarily.{0,30}front[ -]?end|focus.{0,25}front[ -]?end|front[ -]?end.{0,25}(?:focus|primarily|majority|głównie|dominuj)|(?:mainly|mostly|predominantly|głównie)\s+(?:(?:developing|building|using|working on|praca z)\s+)?(?:react|angular|front[ -]?end)|(?:[6-9]\d|100)\s*%.{0,30}(?:react|angular|front[ -]?end)', text))
        if not re.search(r'\bjava\b|node\.?js|\bnode\b', text):
            return False
    if not frontend or not re.search(r'\breact\b|\bangular\b', text):
        return False
    if not re.search(r'\bsenior\b|\bmid\b|\bmiddle\b|\bregular\b|[3-9]\+? years', title + ' ' + text):
        return False
    warsaw = bool(re.search(r'warsaw|warszawa', location))
    poland_remote = 'poland' in location and (remote or 'remote' in location)
    if not warsaw and not poland_remote:
        return False
    if re.search(r'(?:public (?:github|repositori)|github (?:profile|portfolio|repositor)).{0,70}(?:required|mandatory)|(?:required|mandatory).{0,70}(?:public (?:github|repositori)|github (?:profile|portfolio|repositor))', text):
        return False
    return True


def fetch(source):
    for attempt in range(3):
        try:
            return fetch_once(source)
        except urllib.error.HTTPError as error:
            if error.code not in (408, 500, 502, 503, 504) or attempt == 2:
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.IncompleteRead):
            if attempt == 2:
                raise
        time.sleep((1, 3)[attempt])


def fetch_once(source):
    kind, slug = source['kind'], source['slug']
    if kind == 'smartrecruiters':
        jobs, offset = [], 0
        while True:
            with urllib.request.urlopen('https://api.smartrecruiters.com/v1/companies/' + slug + '/postings?limit=100&offset=' + str(offset), timeout=18) as response:
                page = json.load(response)
            for raw in page.get('content', []):
                title = raw['name']
                loc = raw.get('location', {})
                location = loc.get('fullLocation') or loc.get('city', '')
                if loc.get('remote') and loc.get('country', '').lower() == 'pl':
                    location += ' / remote Poland'
                if not re.search(r'front[ -]?end|full[ -]?stack|\breact\b|\bangular\b', title, re.I):
                    continue
                if not re.search(r'warsaw|warszawa', location, re.I) and not (loc.get('remote') and loc.get('country') == 'pl'):
                    continue
                with urllib.request.urlopen(raw['ref'], timeout=18) as response:
                    detail = json.load(response)
                sections = detail.get('jobAd', {}).get('sections', {})
                text = ' '.join(s.get('text', '') for s in sections.values() if isinstance(s, dict))
                jobs.append({'id': raw['id'], 'title': title, 'location': location,
                             'content': text, 'publishedAt': raw.get('releasedDate'),
                             'absolute_url': 'https://jobs.smartrecruiters.com/' + slug + '/' + raw['id'],
                             'isRemote': loc.get('remote', False)})
            offset += len(page.get('content', []))
            if offset >= page.get('totalFound', 0) or not page.get('content'):
                return jobs
    url = ('https://boards-api.greenhouse.io/v1/boards/' + slug + '/jobs?content=true'
           if kind == 'greenhouse' else 'https://api.ashbyhq.com/posting-api/job-board/' + slug)
    request = urllib.request.Request(url, headers={'User-Agent': 'PersonalJobNotifier/1.0', 'Accept': 'application/json'})
    with urllib.request.urlopen(request, timeout=18) as response:
        return json.load(response)['jobs']


def normalized(source, raw):
    title = raw['title']
    location = raw.get('location', '')
    if isinstance(location, dict):
        location = location.get('name', '')
    description = clean(raw.get('descriptionPlain') or raw.get('descriptionHtml') or raw.get('content'))
    if not matches(title, location, description, raw.get('isRemote', False)):
        return None
    salary = salary_info(description)
    if salary and not salary[0]:
        return None
    # Greenhouse updated_at is an edit time, never a publication timestamp.
    published = raw.get('publishedAt') if source['kind'] in ('ashby', 'smartrecruiters') else None
    stack = [v for v in ['React', 'Angular', 'TypeScript', 'Java', 'Node.js'] if re.search(r'\b' + re.escape(v) + r'\b', description, re.I)]
    return {'company': source['company'], 'role': title, 'url': raw.get('jobUrl') or raw['absolute_url'],
            'location': location, 'format': 'Remote' if raw.get('isRemote') else 'См. условия на сайте',
            'contract': 'Уточнить на сайте', 'salary': salary[1] if salary else 'Вилка не подтверждена; проверь на сайте',
            'stack': ' · '.join(stack), 'description': description, 'published_at': published,
            'published_label': 'Опубликовано: ' + published if published else 'Дата публикации не указана; впервые замечена при проверке',
            'note': 'Предварительное совпадение: зарплату и тип договора проверь на сайте.'}


def tick(bot, now=None, force=False, manual=False):
    now = (now or dt.datetime.now(digest.ZONE)).astimezone(digest.ZONE)
    if not manual and not 8 <= now.hour < 23:
        return
    slot = now.strftime('%Y-%m-%dT%H')
    with digest.connect(bot.ROOT) as db:
        previous_poll = db.execute('SELECT value FROM meta WHERE key=?', ('poll:' + slot,)).fetchone()
        version = db.execute("SELECT value FROM meta WHERE key='collector-version'").fetchone()
        if not manual and not force and previous_poll and version and version['value'] == '2026-11-18-v2':
            age = (now - dt.datetime.fromisoformat(previous_poll['value'])).total_seconds()
            if age < 300:
                return
    sources = json.loads((bot.ROOT / 'job-sources.json').read_text())
    jobs, errors = [], []
    import portals
    portal_jobs, portal_errors = portals.collect(bot.ROOT)
    jobs.extend(portal_jobs)
    errors.extend(portal_errors)
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futures = {pool.submit(fetch, s): s for s in sources}
        for future in concurrent.futures.as_completed(futures):
            source = futures[future]
            key = 'baseline:' + source['kind'] + ':' + source['slug']
            try:
                raw_jobs = future.result()
                with digest.connect(bot.ROOT) as db:
                    old = db.execute('SELECT value FROM meta WHERE key=?', (key,)).fetchone()
                    previous = set(json.loads(old['value'])) if old else None
                    ids = [str(r['id']) for r in raw_jobs]
                    for raw in raw_jobs:
                        job = normalized(source, raw)
                        if not job:
                            continue
                        jobs.append(job)
                    # Preserve known IDs across temporary removal/reappearance.
                    db.execute('INSERT OR REPLACE INTO meta VALUES(?,?)', (key, json.dumps(sorted(set(ids) | (previous or set())))))
            except Exception as error:
                errors.append(source['company'] + ' (' + type(error).__name__ + ')')
    batch_id = 'manual-' + now.isoformat() if manual else 'ats-' + now.isoformat()
    digest.ingest(bot.ROOT, {'id': batch_id, 'checked_at': now.isoformat(), 'manual': manual,
                          'morning': False, 'jobs': jobs,
                          'error': ('Не удалось проверить страниц/источников: ' + str(len(errors)) + ' · ' + ', '.join(errors[:8])) if errors else ''})
    with digest.connect(bot.ROOT) as db:
        if manual:
            db.execute('UPDATE batches SET done=1 WHERE id=?', (batch_id,))
        else:
            db.execute('INSERT OR REPLACE INTO meta VALUES(?,?)', ('poll:' + slot, now.isoformat()))
            db.execute("INSERT OR REPLACE INTO meta VALUES('collector-version','2026-11-18-v2')")
    print('ATS poll:', slot, 'sources', len(sources), 'matches', len(jobs), 'errors', len(errors), flush=True)
    return errors
