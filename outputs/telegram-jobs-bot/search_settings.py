"""Telegram settings conversation. Every operation uses the authenticated private user."""
import datetime as dt
import hashlib
from pathlib import PurePath
import profiles
import ui
import event_log

MAX_CV_BYTES = profiles.MAX_CV_BYTES
FIELDS = {
    'delivery_window': ('Часы доставки', 'Введи интервал, например 09:00–18:30. Можно через полночь: 22:00–07:00. Используется часовой пояс профиля. Ручной поиск доступен в любое время.'),
    'timezone': ('Часовой пояс', 'Введи IANA-пояс: Europe/Warsaw, Europe/Berlin, Asia/Tbilisi, UTC. Он задаёт часы доставки.'),
    'roles': ('Названия вакансий', 'Введи одно или несколько названий через запятую. Достаточно совпадения одного названия в заголовке. Например: Product Manager, L&D, Learning and Development, Training Specialist. Можно смешать IT и другие направления.'),
    'technologies': ('Обязательные технологии', 'Введи технологии через запятую. Режим «все / любая» переключается отдельно в параметрах. «-» — без ограничения.'),
    'countries': ('Страны', 'Введи коды стран через запятую: PL, DE, NL, CZ, ES. Можно Польша, Germany. «-» — без ограничения. Remote Germany не считается доступным из Польши.'),
    'cities': ('Города', 'Введи города через запятую: Warsaw, Kraków, Berlin. Для удалёнки фильтр города не применяется, но фильтр страны действует. «-» — любой город.'),
    'salary_min': ('Зарплата от', 'Введи нижнюю границу числом, например 18000. «-» — без нижней границы.'),
    'salary_max': ('Зарплата до', 'Введи верхнюю границу числом, например 25000. «-» — без верхней границы.'),
    'languages': ('Язык работы', 'Введи слова, указанные в подходящих описаниях: English, Polish, German. Подойдёт одно из выбранных. «-» — без ограничения.'),
    'excluded': ('Исключающие слова / компании', 'Введи слова или компании через запятую. Совпадение в названии, описании или компании исключит вакансию. «-» — очистить.'),
}
PERIODS = {'month': 'месяц', 'year': 'год', 'hour': 'час'}
BACK = {'inline_keyboard': [[{'text': '← Параметры поиска', 'callback_data': 'settings:home'}]]}
COUNTRY_GROUPS = {'pl': ('Польша', {'PL'}),
                  'eu': ('Евросоюз', profiles.EU_COUNTRIES - {'PL'}),
                  'gb': ('Британия', {'GB'})}
OTHER_COUNTRIES = profiles.ISO_COUNTRIES - profiles.EU_COUNTRIES - {'GB'}


def exclusion_key(word):
    return hashlib.sha256(word.encode('utf-8')).hexdigest()[:16]


def exclusions(bot, config, sender, store, uid, message_id=None):
    words = store.get(uid)['preferences']['excluded']
    keys = [[dict(text='✕ ' + word, callback_data='settings:excluded_remove:' + exclusion_key(word))] for word in words]
    keys.append([dict(text='＋ Добавить слова', callback_data='settings:excluded:add')])
    if words:
        keys.append([dict(text='🗑 Очистить список', callback_data='settings:excluded:clear')])
    return send(bot, config, sender, 'Исключённые слова / компании\n\n' +
                ('Нажми на слово, чтобы убрать его из исключений.' if words else 'Список пуст — исключений нет.'),
                {'inline_keyboard': keys + BACK['inline_keyboard']}, message_id)


def country_summary(countries):
    remaining = set(countries)
    labels = []
    for label, codes in COUNTRY_GROUPS.values():
        if codes <= remaining:
            labels.append(label)
            remaining -= codes
    if OTHER_COUNTRIES <= remaining:
        labels.append('Остальной мир')
        remaining -= OTHER_COUNTRIES
    labels += [profiles.COUNTRIES.get(code, code) for code in sorted(remaining)]
    return ', '.join(labels) or 'Любые'


def check_owner(bot, config, uid):
    ui.check_recipient(bot, config)
    if config.get('chat_id') != uid:
        raise ValueError('Private settings owner mismatch')


def send(bot, config, sender, text, markup=BACK, message_id=None):
    return ui.panel(bot, config, sender, text, markup, message_id, key='settings', reuse=message_id is not None)


def summary(record):
    p = record['preferences']
    joined = lambda field, names={}: (', '.join(names.get(v, v) for v in p[field])[:220] or 'Любые')
    amount = lambda x: f'{x:g}' if x is not None else '—'
    return ('⚙️ ПАРАМЕТРЫ ПОИСКА\n\n'
            + '👤 ' + str(record.get('display_name') or 'Ваш профиль') + ' · ID ' + str(record['user_id']) + '\n'
            + ('⏸ Рассылка на паузе' if p['paused'] else '▶️ Рассылка включена')
            + '\nДоставка: ' + ('круглосуточно' if p['delivery_all_day'] else p['delivery_start'] + '–' + p['delivery_end']) + ' · ' + p['timezone']
            + '\nСвежесть: авто — до 3 часов; ручной поиск — до 7 дней'
            + '\nБез даты при ручном поиске: ' + ('показывать с пометкой' if p['manual_unknown_date'] else 'скрывать')
            + '\nВакансии: ' + joined('roles')
            + '\nДоговор: ' + joined('contracts', profiles.CONTRACTS)
            + '\nФормат: ' + joined('modes', profiles.MODES)
            + '\nСтраны: ' + country_summary(p['countries'])
            + '\nГорода (офис/гибрид): ' + joined('cities')
            + '\nУровень: ' + joined('levels', profiles.LEVELS)
            + '\nЗарплата: ' + amount(p['salary_min']) + ' – ' + amount(p['salary_max']) + ' ' + p['currency'] + ' / ' + PERIODS[p['period']]
            + '\nБез указанной/сопоставимой вилки: ' + ('показывать' if p['include_unknown_salary'] else 'скрывать')
            + '\nНеизвестный договор: ' + ('показывать' if p['include_unknown_contract'] else 'скрывать')
            + '\nОбщие Europe/EU remote: ' + ('показывать с оговоркой' if p['remote_europe'] else 'скрывать при выбранной стране')
            + '\nТехнологии (' + ('все' if p['technology_match'] == 'all' else 'любая') + '): ' + joined('technologies')
            + '\nЯзык (любой): ' + joined('languages')
            + '\nИсключить: ' + joined('excluded')
            + '\nCV: ' + (record['cv']['name'] if record['cv'] else 'не загружено')
            + '\n\nЧтобы получить первые результаты, нажми «🔎 Найти вакансии» в меню под строкой ввода. Автоматическую рассылку можно включить отдельно.'
            + '\n\nНазвания можно задавать любые; охват зависит от подключённых источников (ATS работодателей, IT-порталы и RocketJobs). Изменения применяются к следующей проверке, сохранённая история остаётся.'
            + '\nСуммы сравниваются внутри типа договора: UoP — gross, B2B — netto + VAT. Курсы валют и количество рабочих часов не предполагаются.')


def show(bot, config, sender, store, uid, message_id=None):
    check_owner(bot, config, uid)
    r = store.ensure(uid)
    if not r['cv'] and getattr(bot, 'CV_META', None):
        r = dict(r, cv=bot.CV_META)
    p = r['preferences']
    buttons = [
        [('Названия вакансий', 'edit:roles')],
        [('Тип договора', 'choose:contracts'), ('Формат работы', 'choose:modes')],
        [('Страны', 'countries'), ('Города', 'edit:cities')],
        [('Зарплата от', 'edit:salary_min'), ('Зарплата до', 'edit:salary_max')],
        [('Валюта / период', 'money')],
        [('Уровень опыта', 'choose:levels'), ('Технологии', 'edit:technologies')],
        [('Технологии: ' + ('все' if p['technology_match'] == 'all' else 'любая'), 'tech_mode')],
        [('Язык работы', 'edit:languages'), ('Исключить слова', 'edit:excluded')],
        [('Неизвестные условия / EU remote', 'unknown')],
        [('📄 Моё CV', 'cv')],
        [('Часы доставки', 'delivery'), ('Часовой пояс', 'edit:timezone')],
        [('▶️ Включить рассылку' if p['paused'] else '⏸ Приостановить рассылку', 'pause')],
    ]
    keys = [[dict(text=label, callback_data='settings:' + action) for label, action in row] for row in buttons]
    keys.append([dict(text='👀 Непросмотренные', callback_data='feed:unseen'), dict(text='Вакансии', callback_data='feed:list:0')])
    return send(bot, config, sender, summary(r), {'inline_keyboard': keys}, message_id)


def callback(bot, config, sender, store, uid, action, message_id=None):
    check_owner(bot, config, uid)
    store.ensure(uid)
    parts = action.split(':')
    sub = parts[1] if len(parts) > 1 else 'home'
    expected = {'home': 2, 'edit': 3, 'choose': 3, 'toggle': 4, 'money': 2, 'currency': 3,
                'period': 3, 'unknown': 2, 'flag': 3, 'tech_mode': 2, 'delivery': 2,
                'pause': 2, 'cv': 2, 'download': 2, 'remove_cv': 2,
                'countries': 2, 'region': 3, 'other_countries': 2,
                'excluded': 3, 'excluded_remove': 3, 'delivery_all_day': 2, 'cv_retry': 2}
    if sub not in expected or len(parts) != expected[sub]:
        raise ValueError('Invalid settings action')
    if sub == 'cv_retry':
        current = store.get(uid)['cv']
        if current:
            state = store.cv_analysis(uid, current)
            if state['state'] != 'ready':
                store.save_cv_analysis(uid, profiles.cv_ref(current), dict(state='pending'))
        return send(bot, config, sender, 'Повторю разбор текущего CV. Карточки используют только его актуальную версию.', message_id=message_id)
    if (sub == 'edit' and parts[2] == 'excluded') or sub in ('excluded', 'excluded_remove'):
        store.set_pending(uid, None)
        operation = parts[2] if sub == 'excluded' else 'home'
        if sub == 'excluded_remove':
            words = store.get(uid)['preferences']['excluded']
            kept = [word for word in words if exclusion_key(word) != parts[2]]
            if kept != words:
                store.update(uid, excluded=kept)
        if operation == 'add':
            store.set_pending(uid, 'excluded_add')
            return send(bot, config, sender, 'Введи слова или компании через запятую. Они добавятся к текущему списку. /cancel — отменить.', message_id=message_id)
        if operation == 'clear':
            return send(bot, config, sender, 'Очистить весь список исключённых слов?', {'inline_keyboard': [
                [dict(text='Да, очистить', callback_data='settings:excluded:clear_yes'),
                 dict(text='Отмена', callback_data='settings:excluded:home')]]}, message_id)
        if operation == 'clear_yes':
            store.update(uid, excluded=[])
        elif operation not in ('home', 'clear_yes'):
            raise ValueError('Unknown exclusions action')
        return exclusions(bot, config, sender, store, uid, message_id)
    if sub == 'edit' and parts[2] == 'countries':
        sub = 'countries'  # Older settings cards open the new selector too.
    if sub == 'other_countries':
        store.set_pending(uid, 'countries_other')
        return send(bot, config, sender, 'Остальной мир\n\nУкажи страны через запятую, например США, Канада, CH. «Все» — все страны вне ЕС и Британии; «-» — убрать их. Польша, ЕС и Британия сохранятся. /cancel — отменить.', message_id=message_id)
    if sub in ('countries', 'region'):
        store.set_pending(uid, None)
        chosen = set(store.get(uid)['preferences']['countries'])
        if sub == 'region':
            if parts[2] not in COUNTRY_GROUPS:
                raise ValueError('Unknown country group')
            codes = COUNTRY_GROUPS[parts[2]][1]
            chosen = chosen - codes if codes <= chosen else chosen | codes
            store.update(uid, countries=sorted(chosen))
        keys = [[dict(text=('✓ ' if codes <= chosen else '◐ ' if codes & chosen else '○ ') + label,
                      callback_data='settings:region:' + key)] for key, (label, codes) in COUNTRY_GROUPS.items()]
        keys.append([dict(text=('✓ ' if chosen & OTHER_COUNTRIES else '○ ') + 'Остальной мир (указать)', callback_data='settings:other_countries')])
        return send(bot, config, sender, 'Страны\n\nМожно выбрать несколько вариантов. Польша выбирается отдельно; «Евросоюз» — остальные страны ЕС. Пустой выбор — любые страны.\nУдалёнка только внутри другой страны не подтверждает возможность работать из Польши.\n\nСейчас: ' + country_summary(chosen), {'inline_keyboard': keys + BACK['inline_keyboard']}, message_id)
    if sub == 'edit':
        field = parts[2]
        if field not in FIELDS:
            raise ValueError('Unknown settings field')
        store.set_pending(uid, field)
        return send(bot, config, sender, FIELDS[field][0] + '\n\n' + FIELDS[field][1] + '\n\nОтветь следующим сообщением. /cancel — отменить.', message_id=message_id)
    store.set_pending(uid, None)
    if sub in ('choose', 'toggle'):
        field = parts[2]
        options = {'contracts': profiles.CONTRACTS, 'modes': profiles.MODES, 'levels': profiles.LEVELS}
        if field not in options:
            raise ValueError('Unknown settings group')
        if sub == 'toggle':
            store.toggle(uid, field, parts[3])
        chosen = store.get(uid)['preferences'][field]
        keys = [[dict(text=('✓ ' if key in chosen else '○ ') + label, callback_data='settings:toggle:' + field + ':' + key)] for key, label in options[field].items()]
        keys += BACK['inline_keyboard']
        return send(bot, config, sender, 'Выбери один или несколько вариантов.\nПустой выбор — любые. Изменения сохраняются сразу.', {'inline_keyboard': keys}, message_id)
    if sub == 'money':
        p = store.get(uid)['preferences']
        keys = [[dict(text=('✓ ' if p['currency'] == c else '') + c, callback_data='settings:currency:' + c) for c in ('PLN', 'EUR', 'USD', 'GBP')],
                [dict(text=('✓ ' if p['period'] == k else '') + v, callback_data='settings:period:' + k) for k, v in PERIODS.items()]] + BACK['inline_keyboard']
        return send(bot, config, sender, 'Валюта и период желаемой зарплаты.\nГраницы «от» и «до» задаются отдельно.\nБез выдуманного пересчёта валют или часов. Разные валюты/неизвестный период считаются несопоставимой вилкой.', {'inline_keyboard': keys}, message_id)
    if sub in ('currency', 'period'):
        store.update(uid, **{sub: parts[2]})
        return callback(bot, config, sender, store, uid, 'settings:money', message_id)
    if sub in ('unknown', 'flag'):
        if sub == 'flag':
            field = parts[2]
            if field not in ('include_unknown_salary', 'include_unknown_contract', 'remote_europe', 'via_incubator', 'manual_unknown_date'):
                raise ValueError('Unknown setting')
            store.update(uid, **{field: not store.get(uid)['preferences'][field]})
        p = store.get(uid)['preferences']
        names = [('include_unknown_salary', 'Без сопоставимой зарплаты'), ('include_unknown_contract', 'Договор не указан'), ('remote_europe', 'Общие EU / Europe remote'), ('via_incubator', 'B2B через инкубатор'), ('manual_unknown_date', 'Дата неизвестна: ручной поиск')]
        keys = [[dict(text=('✓ ' if p[k] else '○ ') + title, callback_data='settings:flag:' + k)] for k, title in names] + BACK['inline_keyboard']
        return send(bot, config, sender, 'Неизвестные условия\n\nВключённые варианты показываются с предупреждением. Remote только в Германии не подходит для Польши. Общая удалёнка по Европе не подтверждает право работы или B2B через инкубатор.', {'inline_keyboard': keys}, message_id)
    if sub in ('delivery', 'delivery_all_day'):
        p = store.get(uid)['preferences']
        if sub == 'delivery_all_day':
            store.update(uid, delivery_all_day=not p['delivery_all_day'])
            p = store.get(uid)['preferences']
        keys = [[dict(text='Изменить интервал', callback_data='settings:edit:delivery_window')],
                [dict(text=('✓ ' if p['delivery_all_day'] else '○ ') + 'Круглосуточно', callback_data='settings:delivery_all_day')]]
        return send(bot, config, sender, 'Часы доставки\n\nСейчас: ' + ('круглосуточно' if p['delivery_all_day'] else p['delivery_start'] + '–' + p['delivery_end']) + ' · ' + p['timezone'] + '\nРасписание управляет автоматической рассылкой. «Найти вакансии» работает в любое время. Можно задать интервал через полночь.', {'inline_keyboard': keys + BACK['inline_keyboard']}, message_id)
    if sub == 'tech_mode':
        p = store.get(uid)['preferences']
        store.update(uid, technology_match='any' if p['technology_match'] == 'all' else 'all')
        return show(bot, config, sender, store, uid, message_id)
    if sub == 'pause':
        p = store.get(uid)['preferences']
        if p['paused'] and not profiles.ready(p):
            return send(bot, config, sender, 'Сначала укажи хотя бы одно название вакансии.', message_id=message_id)
        store.update(uid, paused=not p['paused'])
    elif sub == 'cv':
        r = store.get(uid)
        display_cv = r['cv'] or getattr(bot, 'CV_META', None)
        store.set_pending(uid, 'cv')
        keys = []
        if r['cv']:
            keys.append([dict(text='📥 Посмотреть / скачать CV', callback_data='settings:download')])
            keys.append([dict(text='Убрать CV из профиля', callback_data='settings:remove_cv')])
        keys += BACK['inline_keyboard']
        import presentation
        cv_date = presentation.date((display_cv or {}).get('uploaded_at'), r['preferences']['timezone'])
        cv_stamp = ('\nЗагружено: ' + cv_date) if cv_date else ''
        origin = '\nCV добавлено вне Telegram. Дата загрузки не зафиксирована; для скачивания в боте нужно загрузить сюда исходный файл.' if display_cv and not r['cv'] else ''
        state = store.cv_analysis(uid, r['cv'])
        labels = dict(ready='Разбор готов; используется для метрик карточек.', processing='CV разбирается.', pending='CV ожидает разбора.', error='Разбор не выполнен; можно повторить или загрузить другой файл.', missing='')
        if r['cv'] and state['state'] != 'ready':
            keys.insert(0, [dict(text='Повторить разбор', callback_data='settings:cv_retry')])
        return send(bot, config, sender, '📄 МОЁ CV\n\n' + (display_cv['name'] if display_cv else 'Файл ещё не загружен.') + cv_stamp + origin + '\n' + labels.get(state['state'], '') + '\nОтправь документ PDF или DOCX до 200 КБ. Новый файл заменит предыдущую версию и отменит прежние оценки.\nБот хранит ссылку на документ Telegram и извлечённый текст в приватном профиле для расчёта соответствия вакансиям. Другие пользователи не имеют к нему доступа.', {'inline_keyboard': keys}, message_id)
    elif sub == 'download':
        cv = store.get(uid)['cv']
        if not cv:
            return send(bot, config, sender, 'В профиле пока нет CV.', message_id=message_id)
        return sender(config['token'], 'sendDocument', chat_id=uid, document=cv['file_id'], caption='Твоё текущее CV')
    elif sub == 'remove_cv':
        store.set_cv(uid, None)
        return send(bot, config, sender, 'CV убрано из профиля. Исходный документ в переписке Telegram не удаляется.', message_id=message_id)
    elif sub != 'home':
        if sub != 'pause':
            raise ValueError('Unknown settings action')
    return show(bot, config, sender, store, uid, message_id)


def message(bot, config, sender, store, uid, msg):
    check_owner(bot, config, uid)
    record = store.ensure(uid)
    text = msg.get('text', '').strip()
    if text == '/cancel':
        store.set_pending(uid, None)
        show(bot, config, sender, store, uid)
        return True
    doc = msg.get('document')
    if doc:
        name = PurePath(doc.get('file_name', 'CV')).name.replace('\\', '_')[:255]
        suffix = PurePath(name).suffix.lower()
        mime = doc.get('mime_type', '')
        if suffix not in ('.pdf', '.docx') or mime not in ('application/pdf', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', 'application/octet-stream'):
            event_log.OUTCOME.set('rejected')
            send(bot, config, sender, 'Пришли CV документом PDF или DOCX. Текущий файл сохранён без изменений.')
            return True
        size = doc.get('file_size')
        if isinstance(size, bool) or not isinstance(size, int) or not 0 < size <= MAX_CV_BYTES or not doc.get('file_id'):
            event_log.OUTCOME.set('rejected')
            send(bot, config, sender, 'Допустим PDF/DOCX до 200 КБ с известным размером. Текущий файл сохранён без изменений.')
            return True
        store.set_cv(uid, dict(file_id=doc['file_id'], unique_id=doc.get('file_unique_id'), name=name,
                              size=size, uploaded_at=(dt.datetime.fromtimestamp(msg['date'], dt.timezone.utc).isoformat() if isinstance(msg.get('date'), int) else dt.datetime.now(dt.timezone.utc).isoformat())))
        send(bot, config, sender, '✅ Новое CV стало текущим. Разбираю текст и пересчитываю соответствие вакансиям. Прежние оценки больше не используются.\nПолучить файл обратно можно в «Параметры поиска → Моё CV».')
        return True
    field = record['pending']
    if field and field != 'cv' and text and not text.startswith('/'):
        try:
            if field == 'excluded_add':
                added = profiles.parse_text('excluded', text)['excluded']
                changes = {'excluded': list(dict.fromkeys(record['preferences']['excluded'] + added))}
            elif field == 'countries_other':
                extra = OTHER_COUNTRIES if text.casefold() in ('все', 'all') else set(profiles.parse_text('countries', text)['countries'])
                if extra - OTHER_COUNTRIES:
                    raise ValueError('Польшу, Евросоюз и Британию выбирай кнопками. Здесь укажи другие страны.')
                changes = {'countries': sorted((set(record['preferences']['countries']) - OTHER_COUNTRIES) | extra)}
            else:
                changes = profiles.parse_text(field, text)
            store.update(uid, **changes)
        except ValueError as error:
            event_log.OUTCOME.set('rejected')
            send(bot, config, sender, str(error) + '\nПопробуй ещё раз или /cancel.')
            return True
        store.set_pending(uid, None)
        if field == 'excluded_add':
            exclusions(bot, config, sender, store, uid)
            return True
        show(bot, config, sender, store, uid)
        return True
    return False
