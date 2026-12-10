"""Retrieve public job requirements, never application fields or CV data."""
import html
from html.parser import HTMLParser
import json
import re
from urllib.parse import urlsplit


class DescriptionError(ValueError):
    def __init__(self, status='unavailable'):
        self.status = status
        super().__init__('Full job description unavailable')


class Plain(HTMLParser):
    def __init__(self):
        super().__init__()
        self.skip = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style', 'nav', 'header', 'footer'):
            self.skip += 1

    def handle_endtag(self, tag):
        if tag in ('script', 'style', 'nav', 'header', 'footer'):
            self.skip = max(0, self.skip - 1)

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def plain(text):
    parser = Plain()
    parser.feed(html.unescape(str(text)))
    return ' '.join(' '.join(parser.parts).split())


def objects(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from objects(child)
    elif isinstance(value, list):
        for child in value:
            yield from objects(child)


def get(job, read):
    if len(job.get('description', '').strip()) >= 300:
        return job['description']
    url = job['url']
    parsed = urlsplit(url)
    host = parsed.hostname
    bits = parsed.path.strip('/').split('/')
    structured = False
    if host == 'jobs.lever.co' and len(bits) >= 2:
        company, jid = bits[:2]
        value = json.loads(read('https://api.lever.co/v0/postings/' + company + '/' + jid + '?mode=json'))
        text = value.get('descriptionPlain', '') + ' ' + ' '.join(x.get('content', '') for x in value.get('lists', []))
        structured = True
    elif host == 'jobs.ashbyhq.com' and len(bits) >= 2:
        board, jid = bits[:2]
        value = json.loads(read('https://api.ashbyhq.com/posting-api/job-board/' + board))
        entry = next((x for x in value['jobs'] if x.get('id') == jid or urlsplit(x.get('jobUrl', '')).path.rstrip('/').endswith('/' + jid)), None)
        if not entry:
            raise DescriptionError('closed')
        text = entry.get('descriptionPlain') or entry.get('descriptionHtml', '')
        structured = True
    elif host in ('job-boards.greenhouse.io', 'boards.greenhouse.io') and len(bits) >= 3 and bits[1] == 'jobs' and bits[2].isdigit():
        value = json.loads(read('https://boards-api.greenhouse.io/v1/boards/' + bits[0] + '/jobs/' + bits[2]))
        text = value.get('content', '')
        structured = True
    elif host == 'jobs.smartrecruiters.com' and len(bits) >= 2:
        jid = re.match(r'\d+', bits[1])
        if not jid:
            raise DescriptionError()
        value = json.loads(read('https://api.smartrecruiters.com/v1/companies/' + bits[0] + '/postings/' + jid[0]))
        text = ' '.join(x.get('text', '') for x in value.get('jobAd', {}).get('sections', {}).values() if isinstance(x, dict))
        structured = True
    else:
        text = read(url)
        additions = []
        if host == 'nofluffjobs.com':
            state = re.search(r'<script[^>]*id=[\"\']serverApp-state[\"\'][^>]*>(.*?)</script>', text, re.S)
            if state:
                try:
                    for entry in objects(json.loads(state[1])):
                        if all(key in entry for key in ('specs', 'requirements', 'status')):
                            if str(entry['status']).lower() not in ('published', 'active', 'online'):
                                raise DescriptionError('closed')
                            additions.append(json.dumps(dict(requirements=entry['requirements'], specs=entry['specs']), ensure_ascii=False))
                except json.JSONDecodeError:
                    pass
        if host in ('justjoin.it', 'rocketjobs.pl'):
            import portals
            for value in portals.flight(text):
                entry = next((v for v in portals.objects(value) if v.get('slug') == bits[-1] and 'companyName' in v and 'requiredSkills' in v), None)
                if entry:
                    additions.append(str(entry.get('body') or ''))
                    additions.append('Requirements: ' + json.dumps(entry['requiredSkills'], ensure_ascii=False))
                    break
        for match in re.finditer(r'<script[^>]*type=[\"\']application/ld\+json[\"\'][^>]*>(.*?)</script>', text, re.S | re.I):
            try:
                values = list(objects(json.loads(match[1])))
            except ValueError:
                continue
            entry = next((v for v in values if v.get('@type') == 'JobPosting' and v.get('description')), None)
            if entry:
                text = entry['description']
                structured = True
                break
        text += ' ' + ' '.join(additions)
    result = plain(text)
    if any(v in result.lower() for v in ('job not found', 'no longer accepting applications', 'offer expired', 'position has been filled')):
        raise DescriptionError('closed')
    if len(result) < 300:
        raise DescriptionError()
    if not structured and not re.search(r'responsibil|requirement|obowiązk|wymaga|oczekujemy|qualifications|ideal candidate|what you.ll', result, re.I):
        raise DescriptionError()
    return result[:50000]
