"""Backfill existing saved job descriptions. Does not discover or send vacancies."""
import argparse
import concurrent.futures
import json
import time
from pathlib import Path
import urllib.error
import application_docs
import digest
from job_description import DescriptionError


def backfill(root, limit=200, workers=4):
    root = Path(root)
    with digest.connect(root) as db:
        rows = []
        for r in db.execute('SELECT id,data FROM vacancies ORDER BY first_seen DESC'):
            job = json.loads(r['data'])
            if len(job.get('description', '').strip()) < 300 and job.get('description_status') != 'closed' and job.get('description_retry_at', 0) <= time.time():
                rows.append(r)
        rows = rows[:limit]
    stats = dict(requested=len(rows), restored=0, closed=0, unavailable=0)
    def fetch(row):
        job = json.loads(row['data'])
        try:
            return row['id'], application_docs.description(job), 'ready'
        except DescriptionError as error:
            return row['id'], None, error.status
        except urllib.error.HTTPError as error:
            return row['id'], None, 'closed' if error.code in (404, 410) else 'unavailable'
        except Exception:
            return row['id'], None, 'unavailable'
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        for jid, body, status in pool.map(fetch, rows):
            with digest.connect(root) as db:
                # Merge with the current row so a user's new decision is never overwritten.
                job = json.loads(db.execute('SELECT data FROM vacancies WHERE id=?', (jid,)).fetchone()['data'])
                if body:
                    job['description'] = body
                    job['description_status'] = 'ready'
                    stats['restored'] += 1
                else:
                    job['description_status'] = status
                    job['description_retry_at'] = time.time() + 3600 if status == 'unavailable' else 0
                    stats[status] += 1
                db.execute('UPDATE vacancies SET data=? WHERE id=?', (json.dumps(job, ensure_ascii=True), jid))
            print('METRICS_BACKFILL', json.dumps(stats), flush=True)
    return stats


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--limit', type=int, default=200)
    parser.add_argument('--workers', type=int, default=4)
    args = parser.parse_args()
    print(json.dumps(backfill(args.root, args.limit, args.workers)))
