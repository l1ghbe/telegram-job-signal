"""User-facing Russian dates; never invent publication or upload timestamps."""
import datetime as dt
import re
from pathlib import PurePath
from zoneinfo import ZoneInfo

MONTHS = ('января', 'февраля', 'марта', 'апреля', 'мая', 'июня', 'июля', 'августа', 'сентября', 'октября', 'ноября', 'декабря')


def date(value, timezone='Europe/Warsaw'):
    if not value:
        return None
    text = str(value).strip()
    try:
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}', text):
            parsed = dt.date.fromisoformat(text)
            clock = ''
        else:
            parsed = dt.datetime.fromisoformat(text.replace('Z', '+00:00'))
            if parsed.tzinfo:
                parsed = parsed.astimezone(ZoneInfo(timezone))
            clock = ' в ' + parsed.strftime('%H:%M:%S')
        return str(parsed.day) + ' ' + MONTHS[parsed.month-1] + ' ' + str(parsed.year) + ' года' + clock
    except (ValueError, TypeError):
        return None


def publication(job, timezone='Europe/Warsaw'):
    value = date(job.get('published_at'), timezone)
    if not value and not re.search(r'впервые|обнаруж|замеч|неизвест|unknown', job.get('published_label', ''), re.I):
        match = re.search(r'\d{4}-\d{2}-\d{2}(?:T[\d:.]+(?:Z|[+-]\d{2}:\d{2})?)?', job.get('published_label', ''))
        value = date(match[0], timezone) if match else None
    return 'Опубликовано: ' + value if value else 'Дата публикации неизвестна'


def cv_line(meta, timezone='Europe/Warsaw'):
    if not meta or not meta.get('name'):
        return ''
    uploaded = date(meta.get('uploaded_at'), timezone)
    return '\n\n📄 CV: ' + PurePath(meta['name']).name + '\n' + ('Загружено: ' + uploaded if uploaded else 'Дата загрузки не зафиксирована')
