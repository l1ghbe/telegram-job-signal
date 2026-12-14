"""Persistent Telegram collections: one notification and one editable card."""
import datetime as dt
import json
import uuid
import digest
import publication
import ui


def create(root, rows):
    cid = uuid.uuid4().hex[:12]
    with digest.connect(root) as db:
        db.execute('INSERT INTO collections VALUES(?,?,?)', (cid, json.dumps([r['id'] for r in rows]), dt.datetime.now(digest.ZONE).isoformat()))
    return cid


def summary(rows, generic=False):
    if generic:
        return "💼 Новых для тебя вакансий: " + str(len(rows)) + "\nОткрой подборку: карточки переключаются в одном сообщении."
    counts = {'React': 0, 'Angular': 0, 'Fullstack': 0}
    for row in rows:
        job = json.loads(row['data'])
        text = (job['role'] + ' ' + job.get('stack', '')).lower()
        key = 'Fullstack' if 'full' in job['role'].lower() else 'Angular' if 'angular' in text else 'React'
        counts[key] += 1
    return '💼 Новых для тебя вакансий: ' + str(len(rows)) + '\n\n' + ' · '.join(k + ' — ' + str(v) for k, v in counts.items() if v) + '\nОткрой подборку: карточки переключаются в одном сообщении.'


def overview_buttons(cid, index=0):
    return {'inline_keyboard': [[{'text': 'Посмотреть подборку', 'callback_data': 'browse:open:' + cid + ':' + str(index)}],
                                [{'text': 'Все вакансии', 'callback_data': 'feed:list:0'}]]}


def publish(bot, config, sender, entries, message_id=None, error='', collection_id=None, open_card=False):
    ui.check_recipient(bot, config)
    cid = collection_id or create(bot.ROOT, entries)
    start_index = 0
    if collection_id:
        with digest.connect(bot.ROOT) as db:
            old = json.loads(db.execute('SELECT jobs FROM collections WHERE id=?', (cid,)).fetchone()['jobs'])
            start_index = len(old)
            combined = list(dict.fromkeys(old + [row['id'] for row in entries]))
            db.execute('UPDATE collections SET jobs=? WHERE id=?', (json.dumps(combined), cid))
    text = summary(entries, getattr(bot, 'MULTIUSER', False)) + ('\nНекоторые площадки ещё проверяются. Найденные вакансии уже доступны.' if error else '')
    if open_card:
        show(bot, config, sender, cid, start_index, message_id)
    else:
        ui.panel(bot, config, sender, text, overview_buttons(cid, start_index), message_id, key='collection-' + cid, reuse=message_id is not None)
    now = dt.datetime.now(digest.ZONE).isoformat()
    with digest.connect(bot.ROOT) as db:
        db.executemany('UPDATE vacancies SET sent_at=COALESCE(sent_at,?) WHERE id=?', [(now, row['id']) for row in entries])
    return cid


def rows(root, cid):
    with digest.connect(root) as db:
        collection = db.execute('SELECT jobs FROM collections WHERE id=?', (cid,)).fetchone()
        if not collection:
            raise ValueError('Collection not found')
        return [row for jid in json.loads(collection['jobs']) if (row := db.execute('SELECT * FROM vacancies WHERE id=?', (jid,)).fetchone()) is not None]


def action_receipt(text):
    return '━━━━━━━━━━━━━━━━━━━━\n🧾 Предыдущее действие\n' + text + '\n━━━━━━━━━━━━━━━━━━━━'


def show(bot, config, sender, cid, index, message_id, prefix=''):
    entries = rows(bot.ROOT, cid)
    if not entries:
        raise ValueError('Empty collection')
    index = min(max(index, 0), len(entries) - 1)
    row = entries[index]
    job = json.loads(row['data'])
    if getattr(bot, 'CV_REQUIRED', False):
        facts = getattr(bot, 'CV_FACTS', None)
        waiting = 'Разбираю текущую версию CV. Карточка появится после расчёта соответствия.'
        if facts:
            import cv_scoring
            ready = cv_scoring.prepare(bot.ROOT, facts, [row])
            if ready:
                row = ready[0]
                job = json.loads(row['data'])
                waiting = None
            else:
                import application_docs
                waiting = 'Для карточки ещё не удалось рассчитать соответствие текущему CV.' + application_docs.card_metrics(job, facts)
        elif getattr(bot, 'CV_STATE', '') == 'error':
            waiting = 'Не удалось разобрать текущее CV. ' + getattr(bot, 'CV_ERROR', '')
        if waiting:
            return ui.panel(bot, config, sender, waiting, {'inline_keyboard': [
                [dict(text='Обновить карточку', callback_data='browse:open:' + cid + ':' + str(index))],
                [dict(text='Моё CV', callback_data='settings:cv')],
                [dict(text='Открыть вакансию на сайте', url=job['url'])]]}, message_id, key='collection-' + cid)
    if not getattr(bot, 'IS_CURRENT', lambda: True)():
        return ui.panel(bot, config, sender, 'CV или параметры изменились во время расчёта. Открой карточку заново.',
                        {'inline_keyboard': [[dict(text='Пересчитать', callback_data='browse:open:' + cid + ':' + str(index))]]}, message_id, key='collection-' + cid)
    text = digest.card(job, row['decision'], row['decided_at'], include_metrics=True, cv_facts=(getattr(bot, 'CV_FACTS', None) or {}) if getattr(bot, 'MULTIUSER', False) else getattr(bot, 'CV_FACTS', None), cv_meta=getattr(bot, 'CV_META', None), timezone=getattr(bot, 'SEARCH_PROFILE', {}).get('timezone', 'Europe/Warsaw'))
    if prefix:
        text += '\n\n' + action_receipt(prefix)
    text += '\n\n📑 Вакансия ' + str(index + 1) + ' из ' + str(len(entries))
    base = cid + ':' + str(index)
    keys = [[{'text': '↗ Открыть вакансию', 'url': job['url']}],
            [{'text': '✅ Я откликнулся', 'callback_data': 'browse:mark:' + base + ':applied'},
             {'text': '🚫 Не интересно', 'callback_data': 'browse:mark:' + base + ':declined'}]]
    if not getattr(bot, 'MULTIUSER', False) or getattr(bot, 'OWNER_DOCUMENTS', False):
        keys.insert(1, [{'text': 'Улучшить CV', 'callback_data': 'browse:cv:' + base}])
        keys.insert(2, [{'text': 'Сгенерировать cover letter', 'callback_data': 'browse:cover:' + base}])
        keys.insert(3, [{'text': 'Почему эта компания / вакансия', 'callback_data': 'browse:why:' + base}])
    if row['decision'] != 'new':
        keys.append([{'text': 'Снять отметку', 'callback_data': 'browse:mark:' + base + ':new'}])
    nav = []
    if index:
        nav.append({'text': '← Назад', 'callback_data': 'browse:open:' + cid + ':' + str(index - 1)})
    if index + 1 < len(entries):
        nav.append({'text': 'Далее →', 'callback_data': 'browse:open:' + cid + ':' + str(index + 1)})
    if nav:
        keys.append(nav)
    order = unseen_order(bot.ROOT)
    keys.append([{'text': ('✓ ' if order == 'newest' else '') + 'Сначала новые', 'callback_data': 'unseen:sort:newest'},
                 {'text': ('✓ ' if order == 'oldest' else '') + 'Сначала старые', 'callback_data': 'unseen:sort:oldest'}])
    keys.append([{'text': '👀 Непросмотренные', 'callback_data': 'feed:unseen'}])
    if getattr(bot, 'MULTIUSER', False):
        keys.append([{'text': '⚙️ Параметры поиска', 'callback_data': 'settings:home'}])
    keys.append([{'text': 'К списку', 'callback_data': 'feed:list:0'}])
    ui.panel(bot, config, sender, text, {'inline_keyboard': keys}, message_id, key='collection-' + cid)
    with digest.connect(bot.ROOT) as db:
        now = dt.datetime.now(digest.ZONE).isoformat()
        db.execute('UPDATE vacancies SET viewed_at=COALESCE(viewed_at,?),sent_at=COALESCE(sent_at,?) WHERE id=?', (now, now, row['id']))


def callback(bot, config, sender, action, message_id):
    ui.check_recipient(bot, config)
    parts = action.split(':')
    cid, index = parts[2], int(parts[3])
    if parts[1] == 'more':
        unseen(bot, config, sender, message_id)
        return
    if parts[1] == 'open':
        show(bot, config, sender, cid, index, message_id)
        return
    entries = rows(bot.ROOT, cid)
    row = entries[index]
    if parts[1] == 'why':
        import motivation
        motivation.request(bot, config, sender, row)
        return
    if parts[1] in ('docs', 'cv', 'cover'):
        import application_docs
        application_docs.request(bot, config, sender, row, kind="cover" if parts[1]=="cover" else "cv")
        return
    decision = parts[4]
    digest.set_decision(bot.ROOT, row['id'], decision)
    if decision == 'new':
        show(bot, config, sender, cid, index, message_id)
        return
    job = json.loads(row['data'])
    prefix = ('✅ Откликнуто: ' if decision == 'applied' else '🚫 Отклонено: ') + job['company'] + ' · ' + job['role']
    entries = rows(bot.ROOT, cid)
    next_index = next((i for i in list(range(index + 1, len(entries))) + list(range(index)) if entries[i]['decision'] == 'new'), None)
    if next_index is not None:
        show(bot, config, sender, cid, next_index, message_id, prefix)
    else:
        ui.panel(bot, config, sender, action_receipt(prefix) + '\n\n🎉 Подборка разобрана. Все отметки сохранены.',
                 {'inline_keyboard': [[{'text': 'Просмотреть подборку', 'callback_data': 'browse:open:' + cid + ':0'}],
                                      [{'text': '👀 Непросмотренные', 'callback_data': 'feed:unseen'}],
                                      [{'text': 'Все вакансии', 'callback_data': 'feed:list:0'}]]}, message_id, key='collection-' + cid)


def unseen_order(root, order=None):
    with digest.connect(root) as db:
        if order in ('newest', 'oldest'):
            db.execute("INSERT OR REPLACE INTO meta VALUES('unseen-order',?)", (order,))
        saved = db.execute("SELECT value FROM meta WHERE key='unseen-order'").fetchone()
    return saved['value'] if saved and saved['value'] in ('newest', 'oldest') else 'newest'


def sort_unseen(root, entries, order=None):
    order = unseen_order(root, order)
    def key(row):
        value = json.loads(row['data']).get('published_at')
        try:
            posted = publication.parse_date(value)
            if posted is None:
                raise ValueError('Unknown publication')
            if posted.tzinfo is None:
                if len(value) != 10:
                    raise ValueError('Unconfirmed timezone')
                posted = posted.replace(tzinfo=dt.timezone.utc)
            stamp = posted.timestamp()
            return (0, -stamp if order == 'newest' else stamp, row['id'])
        except (ValueError, TypeError, AttributeError, OverflowError):
            return (1, 0, row['id'])
    return sorted(entries, key=key)


def unseen(bot, config, sender, message_id=None, order=None):
    ui.check_recipient(bot, config)
    with digest.connect(bot.ROOT) as db:
        entries = db.execute("SELECT * FROM vacancies WHERE viewed_at IS NULL AND decision='new'").fetchall()
    entries = [r for r in entries if json.loads(r['data']).get('description_status') != 'closed']
    if getattr(bot, 'SEARCH_PROFILE', None):
        import search_match
        entries = [r for r in entries if search_match.matches(json.loads(r['data']), bot.SEARCH_PROFILE)]
    entries = sort_unseen(bot.ROOT, entries, order)
    if not entries:
        return ui.panel(bot, config, sender, 'Непросмотренных вакансий пока нет. Нажми «🔎 Найти вакансии», чтобы запустить поиск.', digest.HOME, message_id, key='feed', reuse=message_id is not None)
    if getattr(bot, 'CV_REQUIRED', False) and getattr(bot, 'CV_FACTS', None):
        import cv_scoring
        ready = cv_scoring.prepare(bot.ROOT, bot.CV_FACTS, entries)
        # Keep publication order while preferring actionable scored cards.
        entries = ready or entries
    cid = create(bot.ROOT, entries)
    return show(bot, config, sender, cid, 0, message_id)
