"""Delivery age comes from publication, never discovery, renewal or scan time."""
import datetime as dt

AUTO_HOURS = 3
MANUAL_DAYS = 7


def rejection(job, manual=False, include_unknown=True, now=None):
    now = now or dt.datetime.now(dt.timezone.utc)
    value = job.get('published_at')
    date_only = False
    posted = None
    if isinstance(value, str):
        try:
            date_only = len(value) == 10
            posted = dt.datetime.fromisoformat(value.replace('Z', '+00:00'))
            if posted.tzinfo is None and not date_only:
                posted = None
        except ValueError:
            pass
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
