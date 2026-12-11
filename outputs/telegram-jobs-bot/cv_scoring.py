"""Versioned keyword-coverage cache and a pre-delivery gate for profiles with CV facts."""
import datetime as dt
import hashlib
import json
import digest
from matching import assess, source_text

METHOD = 'keyword-coverage-v2'


def fingerprints(job, facts):
    cv = source_text(facts) + '\n' + str(facts.get('source_version', '')) + '\n' + str(facts.get('source_sha256', ''))
    jd = job.get('description', '')
    return hashlib.sha256(cv.encode()).hexdigest(), hashlib.sha256(jd.encode()).hexdigest()


def score(job, facts):
    if not facts or len(job.get('description', '').strip()) < 300:
        return None
    cv_hash, jd_hash = fingerprints(job, facts)
    previous = job.get('cv_match') or {}
    if previous.get('method') == METHOD and previous.get('cv_fingerprint') == cv_hash and previous.get('jd_fingerprint') == jd_hash:
        return previous
    result = assess(job['description'], facts)
    if not result:
        return None
    return dict(result, method=METHOD, cv_fingerprint=cv_hash, jd_fingerprint=jd_hash,
                cv_version=facts.get('source_version'), scored_at=dt.datetime.now(dt.timezone.utc).isoformat())


def prepare(root, facts, rows=None, delivery=False):
    """Persist scores before returning eligible rows; never perform Telegram calls."""
    ready = []
    with digest.connect(root) as db:
        selected = rows if rows is not None else db.execute('SELECT * FROM vacancies').fetchall()
        for selected_row in selected:
            current = db.execute('SELECT * FROM vacancies WHERE id=?', (selected_row['id'],)).fetchone()
            if not current:
                continue
            job = json.loads(current['data'])
            if delivery and (current['sent_at'] is not None or current['decision'] != 'new' or job.get('description_status') == 'closed'):
                continue
            result = score(job, facts)
            if result:
                job['cv_match'] = result
                encoded = json.dumps(job, ensure_ascii=True)
                if current['data'] != encoded:
                    db.execute('UPDATE vacancies SET data=? WHERE id=?', (encoded, current['id']))
                ready.append(dict(current, data=encoded))
    return ready
