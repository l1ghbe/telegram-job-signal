"""Delivery age comes from publication, never discovery, renewal or scan time."""
import datetime as dt
import re

AUTO_HOURS = 24
MANUAL_DAYS = 7


def parse_date(value):
    """ISO publication dates, including subsecond precision on Python 3.9."""
    if not isinstance(value, str):
        return None
    # datetime.fromisoformat on the macOS Python runtime accepts only 3 or 6
    # fractional digits. Portals also return 1, 5 and 7 digits.
    normalized = re.sub(r'(:\d{2})[.,](\d+)(?=Z$|[+-]\d{2}:\d{2}$|$)',
                        lambda m: m[1] + '.' + (m[2] + '000000')[:6], value)
    try:
        posted = dt.datetime.fromisoformat(normalized.replace('Z', '+00:00'))
    except ValueError:
        return None
    return posted if posted.tzinfo is not None or len(value) == 10 else None


def rejection(job, manual=False, include_unknown=True, now=None):
    now = now or dt.datetime.now(dt.timezone.utc)
    value = job.get('published_at')
    date_only = False
    posted = parse_date(value)
    date_only = isinstance(value, str) and len(value) == 10
    if posted is None or (date_only and not manual):
        return None if manual and include_unknown else 'publication_unknown'
    if date_only:
        age = (now.date() - posted.date()).days
        return None if 0 <= age <= MANUAL_DAYS else 'publication_age'
    age = (now - posted).total_seconds()
    limit = (MANUAL_DAYS * 86400) if manual else (AUTO_HOURS * 3600)
    return None if 0 <= age <= limit else 'publication_age'


def search_rejection(job, profile):
    mode = profile.get('_search_mode')
    if mode is None:
        return None
    return rejection(job, manual=mode == 'manual', include_unknown=profile.get('manual_unknown_date', True))
