"""Profile-based matching without the legacy owner's profession or salary floor."""
import re
from profiles import fold

COUNTRY_WORDS = {
    'PL': ['poland', 'polska', 'польша'], 'DE': ['germany', 'deutschland', 'германия'],
    'NL': ['netherlands', 'nederland', 'нидерланды'], 'CZ': ['czechia', 'czech republic', 'чехия'],
    'ES': ['spain', 'espana', 'испания'], 'PT': ['portugal', 'португалия'],
    'FR': ['france', 'франция'], 'GB': ['united kingdom', 'uk', 'великобритания'],
    'US': ['united states', 'usa', 'сша'], 'CA': ['canada', 'канада'],
    'UA': ['ukraine', 'украина'], 'LT': ['lithuania', 'литва'],
    'AT': ['austria', 'osterreich'], 'BE': ['belgium', 'belgie', 'belgique'],
    'BG': ['bulgaria'], 'HR': ['croatia', 'hrvatska'], 'CY': ['cyprus'],
    'DK': ['denmark', 'danmark'], 'EE': ['estonia', 'eesti'], 'FI': ['finland', 'suomi'],
    'GR': ['greece'], 'HU': ['hungary', 'magyarorszag'], 'IE': ['ireland'],
    'IT': ['italy', 'italia'], 'LV': ['latvia', 'latvija'], 'LU': ['luxembourg'],
    'MT': ['malta'], 'RO': ['romania'], 'SK': ['slovakia', 'slovensko'],
    'SI': ['slovenia', 'slovenija'], 'SE': ['sweden', 'sverige'],
    'CH': ['switzerland', 'schweiz', 'suisse'],
}
CITY_ALIASES = {'warsaw': 'warszawa', 'варшава': 'warszawa', 'cracow': 'krakow', 'краков': 'krakow',
                'берлин': 'berlin', 'прага': 'prague', 'praha': 'prague', 'lodz': 'lodz'}
CITY_COUNTRIES = {'warszawa': 'PL', 'krakow': 'PL', 'wroclaw': 'PL', 'poznan': 'PL', 'gdansk': 'PL',
                  'lodz': 'PL', 'katowice': 'PL', 'berlin': 'DE', 'munich': 'DE', 'hamburg': 'DE',
                  'amsterdam': 'NL', 'prague': 'CZ', 'lisbon': 'PT', 'madrid': 'ES', 'london': 'GB'}
EUROPE = set('PL DE NL CZ ES PT FR LT LV EE IT AT BE BG HR CY DK FI GR HU IE LU MT RO SK SI SE NO CH IS GB UA'.split())
LEVEL_WORDS = {'intern': r'intern|trainee|staz', 'junior': r'junior|entry.level',
               'mid': r'mid(?:dle)?|regular', 'senior': r'senior|sr',
               'lead': r'lead|staff|principal|head|architect|dyrektor'}

ROLE_ALIASES = {
    'operations manager': ['operations manager', 'operational manager', 'kierownik operacyjny', 'kierowniczka operacyjna', 'manager ds. operacyjnych'],
    'operations specialist': ['operations specialist', 'operational specialist', 'specjalista ds. operacyjnych', 'specjalistka ds. operacyjnych', 'specjalista operacyjny', 'specjalistka operacyjna'],
    'operations coordinator': ['operations coordinator', 'operational coordinator', 'koordynator operacyjny', 'koordynatorka operacyjna', 'koordynator ds. operacyjnych', 'koordynatorka ds. operacyjnych', 'koordynator wsparcia operacyjnego'],
    'project coordinator': ['project coordinator', 'project coordination', 'koordynator projektu', 'koordynatorka projektu', 'koordynator projektow', 'koordynatorka projektow', 'koordynator ds. projektow'],
    'change manager': ['change manager', 'change management', 'menedzer zmiany', 'zarzadzania zmiana'],
    'product manager': ['product manager', 'menedzer produktu', 'manager produktu'],
    'project manager': ['project manager', 'kierownik projektu', 'kierowniczka projektu', 'kierownik projektow'],
}
LANGUAGES = {'english': ['english', 'angielski', 'angielskiego'],
             'polish': ['polish', 'polski', 'polskiego'], 'russian': ['russian', 'rosyjski', 'rosyjskiego'],
             'german': ['german', 'niemiecki', 'niemieckiego'], 'french': ['french', 'francuski'],
             'spanish': ['spanish', 'hiszpanski']}


def detected_levels(job):
    explicit = fold(job.get('level', ''))
    title = fold(job.get('role', ''))
    title_levels = {key for key, pattern in LEVEL_WORDS.items() if re.search(r'\b(?:' + pattern + r')\b', title)}
    if title_levels:
        return title_levels
    found = {key for key, pattern in LEVEL_WORDS.items() if re.search(r'\b(?:' + pattern + r')\b', explicit)}
    if re.search(r'\b(?:manager|expert)\b', explicit):
        found.add('lead')
    # A source's structured seniority is stronger evidence than a job-family word.
    if found:
        return found
    return set()


def language_matches(wanted, text):
    aliases = LANGUAGES.get(fold(wanted), [wanted])
    return any(contains(word, text) for word in aliases)


def normalized(value):
    value = fold(value)
    value = re.sub(r'\b(koordynator|specjalista|kierownik)\s*/\s*(?:koordynatorka|specjalistka|kierowniczka)\b', r'\1', value)
    value = re.sub(r'\b(koordynator|specjalista)/-?ka\b', r'\1', value)
    return re.sub(r'front[ -]?end', 'frontend', re.sub(r'full[ -]?stack', 'fullstack', value))


def contains(needle, text):
    return bool(re.search(r'(?<!\w)' + re.escape(normalized(needle)) + r'(?!\w)', normalized(text)))


def city(value):
    value = fold(value)
    return CITY_ALIASES.get(value, value)


def mode(job):
    value = fold(job.get('format', '') + ' ' + job.get('location', ''))
    if re.search('hybrid|hybryd|гибрид', value):
        return 'hybrid'
    if re.search('remote|удален|fully_remote', value) or job.get('remote'):
        return 'remote'
    if re.search('onsite|on.site|office|stacjonarn|офис', value):
        return 'onsite'
    return None


def country_codes(job):
    codes = {c.upper() for c in job.get('country_codes', []) if len(c) == 2}
    location = job.get('location', '')
    for code, words in COUNTRY_WORDS.items():
        if any(contains(w, location) for w in words) or contains(code, location):
            codes.add(code)
    folded = fold(location)
    for name, code in CITY_COUNTRIES.items():
        if contains(name, folded) or any(city(x) == name and contains(x, folded) for x in CITY_ALIASES):
            codes.add(code)
    return codes


def contract(value):
    value = fold(value)
    aliases = [('b2b', r'b2b|business.to.business'), ('uz', r'\buz\b|zlecen|mandate'),
               ('uod', r'\buod\b|dzielo|specific.task'), ('internship', r'intern|staz'),
               ('freelance', r'freelanc|contractor'),
               ('uop', r'\buop\b|permanent|employment|umowa o prace|трудов')]
    return next((code for code, pattern in aliases if re.search(pattern, value)), None)


def offers(job):
    variants = []
    for raw in job.get('salary_ranges', []):
        variants.append(dict(low=raw.get('from'), high=raw.get('to'),
                             currency=str(raw.get('currency', '')).upper(),
                             period=str(raw.get('unit') or raw.get('period') or '').lower(),
                             contract=contract(raw.get('type', ''))))
    if variants:
        return variants
    # A missing unit/currency remains unknown. Do not invent conversions or net/gross equivalence.
    text = job.get('salary', '')
    for match in re.finditer(r'(\d[\d ,]*(?:\.\d+)?)\s*[–—-]\s*(\d[\d ,]*(?:\.\d+)?)\s*(PLN|EUR|USD|GBP)', text, re.I):
        tail = text[max(0, match.start()-30):match.end()+65]
        period = next((p for p, pattern in [('year', r'year|annual|год|rocz'), ('hour', r'hour|/h\b|час|godz'),
                                            ('day', r'/day|dzien|день'), ('month', r'month|месяц|mies')] if re.search(pattern, tail, re.I)), None)
        variants.append(dict(low=float(match[1].replace(' ', '').replace(',', '')),
                             high=float(match[2].replace(' ', '').replace(',', '')),
                             currency=match[3].upper(), period=period, contract=contract(tail)))
    return variants


def money_matches(job, p):
    variants = offers(job)
    selected = set(p['contracts'])
    declared = {v['contract'] for v in variants if v['contract']}
    for fragment in re.split(r'[/|;,]', job.get('contract', '')):
        if contract(fragment):
            declared.add(contract(fragment))
    if not declared and not p['include_unknown_contract']:
        return False
    if selected and (declared and not selected & declared or not declared and not p['include_unknown_contract']):
        return False
    if p['salary_min'] is None and p['salary_max'] is None:
        if p['include_unknown_salary']:
            return True
        return any(v['currency'] == p['currency'] and v['period'] in (p['period'], 'year' if p['period'] == 'month' else 'month' if p['period'] == 'year' else p['period']) and (v['low'] is not None or v['high'] is not None) for v in variants if not selected or not v['contract'] or v['contract'] in selected)
    known, unknown = [], False
    for v in variants:
        if selected and v['contract'] and v['contract'] not in selected:
            continue
        if selected and not v['contract'] and not p['include_unknown_contract']:
            continue
        # Annual to monthly is exact. Hourly/day assumptions and FX are intentionally not invented.
        factor = 1 if v['period'] == p['period'] else (1/12 if (v['period'], p['period']) == ('year', 'month') else 12 if (v['period'], p['period']) == ('month', 'year') else None)
        if v['currency'] != p['currency'] or factor is None:
            unknown = True
            continue
        low = v['low'] * factor if v['low'] is not None else None
        high = v['high'] * factor if v['high'] is not None else None
        if (p['salary_min'] is not None and high is not None and high < p['salary_min']) or (p['salary_max'] is not None and low is not None and low > p['salary_max']):
            continue
        if (p['salary_min'] is None or high is not None and high >= p['salary_min']) and (p['salary_max'] is None or low is not None and low <= p['salary_max']):
            known.append(True)
        elif (p['salary_min'] is not None and high is None) or (p['salary_max'] is not None and low is None):
            unknown = True
    return bool(known) or (not variants or unknown) and p['include_unknown_salary']


def role_matches(role, title):
    if normalized(role) in ('react', 'angular', 'frontend', 'fullstack'):
        value = fold(title)
        if re.search(r'\b(?:designer|recruiter|sales)\b', value) and not re.search(r'developer|engineer|programist', value):
            return False
        if re.search(r'react[ -]?native|\bios\b|\bandroid\b', value) and not re.search(r'\bweb\b|front[ -]?end|next\.?js|react\s+(?:developer|engineer)', value):
            return False
    aliases = {
        'l&d': ['L&D', 'LND', 'Learning & Development', 'Learning and Development'],
        'lnd': ['L&D', 'LND', 'Learning & Development', 'Learning and Development'],
        'lnd specialist': ['L&D Specialist', 'Learning & Development Specialist', 'Learning and Development Specialist'],
        'l&d specialist': ['L&D Specialist', 'Learning & Development Specialist', 'Learning and Development Specialist'],
    }
    for suffix in ('coordinator', 'specialist', 'manager'):
        variants = [f'{prefix} {suffix}' for prefix in ('L&D', 'LND', 'Learning & Development', 'Learning and Development')]
        for variant in variants:
            aliases[fold(variant)] = variants + (['training coordinator', 'koordynator ds. szkolen', 'koordynator szkolen', 'koordynatorka szkolen'] if suffix == 'coordinator' else [])
    key = fold(role)
    for family, variants in ROLE_ALIASES.items():
        if key == family or key in [fold(v) for v in variants]:
            return any(contains(v, title) for v in variants)
    return any(contains(v, title) for v in aliases.get(key, [role]))


def rejection_reason(job, p, preliminary=False):
    title = job.get('role', '')
    text = ' '.join([title, job.get('description', ''), job.get('stack', ''), job.get('level', '')])
    if not p['roles'] or not any(role_matches(role, title) for role in p['roles']):
        return 'role'
    if any(contains(word, job.get('company', '') + ' ' + text) for word in p['excluded']):
        return 'excluded'
    if p['levels']:
        detected = detected_levels(job)
        if detected and not detected & set(p['levels']):
            return 'level'
    if not preliminary and p['technologies']:
        hits = [contains(t, text) for t in p['technologies']]
        if not (all(hits) if p['technology_match'] == 'all' else any(hits)):
            return 'technology'
    known_languages = any(language_matches(t, text) for t in LANGUAGES)
    if not preliminary and p['languages']:
        for language, words in LANGUAGES.items():
            title_requires = any(re.search(r'\bwith\s+' + re.escape(fold(word)) + r'\b', fold(title)) for word in words)
            if title_requires and not any(language_matches(wanted, language + ' ' + ' '.join(words)) for wanted in p['languages']):
                return 'language'
    if not preliminary and p['languages'] and known_languages and not any(language_matches(t, text) for t in p['languages']):
        return 'language'
    work = mode(job)
    if p['modes'] and work not in p['modes'] and (work is not None or not preliminary):
        return 'work_mode'
    if p['countries']:
        codes = country_codes(job)
        broad_remote = work == 'remote' and p['remote_europe'] and not codes and bool(re.search(r'(?:remote.*(?:europe|\beu\b|\beea\b)|(?:europe|\beu\b|\beea\b).*remote)', fold(job.get('location', '')))) and bool(set(p['countries']) & EUROPE)
        worldwide = work == 'remote' and bool(re.search(r'worldwide|anywhere in the world|global remote', fold(job.get('location', ''))))
        if not codes & set(p['countries']) and not broad_remote and not worldwide:
            return 'country'
    if p['cities'] and work != 'remote':
        location = fold(job.get('location', ''))
        variants = [city(v.strip()) for v in re.split(r'[,/;|]+', location)]
        if not any(city(c) in variants or contains(city(c), location) or any(city(alias) == city(c) and contains(alias, location) for alias in CITY_ALIASES) for c in p['cities']):
            return 'city'
    if not preliminary and not money_matches(job, p):
        return 'salary_or_contract'
    return None


def matches(job, p, preliminary=False):
    return rejection_reason(job, p, preliminary) is None


def caveats(job, p):
    notes = []
    if p['levels'] and not detected_levels(job):
        notes.append('Уровень опыта явно не указан — проверь требования.')
    if p['languages'] and not any(language_matches(t, job.get('description', '')) for t in LANGUAGES):
        notes.append('Язык работы явно не указан — нужно уточнить.')
    if p['contracts'] and not any(v['contract'] for v in offers(job)) and not contract(job.get('contract', '')):
        notes.append('Тип договора не подтверждён.')
    if (p['salary_min'] is not None or p['salary_max'] is not None) and not any(v['currency'] == p['currency'] and v['period'] in (p['period'], 'year' if p['period'] == 'month' else 'month' if p['period'] == 'year' else p['period']) for v in offers(job)):
        notes.append('Зарплата отсутствует либо её валюта/период не сопоставимы с фильтром.')
    if p['remote_europe'] and mode(job) == 'remote' and not country_codes(job):
        notes.append('Уточни допустимую страну проживания, право работы и трансграничный договор.')
    if p['via_incubator']:
        notes.append('Работа через инкубатор не подтверждена работодателем.')
    return ' '.join(notes)
