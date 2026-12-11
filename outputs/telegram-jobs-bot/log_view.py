"""Admin-only operational log screens and short-lived, sanitized JSONL export."""
import datetime as dt
import json
from pathlib import Path
import tempfile
import urllib.request
import uuid
import presentation
import ui

TITLES = {'cv.analysis':'Разбор CV','search.request':'Запросил поиск','start':'Запустил бота','help':'Открыл помощь','vacancies.open':'Открыл вакансии',
          'vacancies.unseen':'Открыл непросмотренные','vacancy.open':'Открыл карточку',
          'vacancy.decision':'Сохранил решение','documents.request':'Запросил документ',
          'settings.open':'Открыл параметры','settings.change':'Изменил параметр','settings.input':'Ввёл параметр',
          'cv.upload':'Загрузил CV','cv.download':'Запросил своё CV','subscription.pause':'Приостановил подписку',
          'unsupported_command':'Неизвестная команда','unsupported_message':'Сообщение без подходящей команды',
          'unsupported_callback':'Неизвестная кнопка','rate_limited':'Превышение частоты запросов',
          'access_denied':'Отказ в доступе','telegram':'Запрос Telegram','scan':'Проверка источников',
          'polling':'Получение обновлений','metrics.enrichment':'Обновление описаний',
          'admin.status':'Проверка состояния','admin.control':'Управление ботом',
          'logs.open':'Просмотр журнала','logs.export':'Выгрузка отчёта','logs.filter':'Фильтр журнала','system':'Служба'}
RESULTS = {'ok':'Успешно','error':'Ошибка','warning':'Предупреждение','rejected':'Отклонено'}


def item(row, timezone):
    stamp = presentation.date(dt.datetime.fromtimestamp(row['last_at'],dt.timezone.utc).isoformat(),timezone)
    who = row['display_name'] + (' · ID '+str(row['user_id']) if row['user_id'] else ' · Служба')
    result = RESULTS[row['result']] + (' · HTTP '+str(row['http_code']) if row['http_code'] else '')
    detail = (' · '+row['error_type']) if row['error_type'] else ''
    method = (' · '+row['method']) if row['method'] else ''
    duration = (' · '+str(row['duration_ms'])+' мс') if row['duration_ms'] is not None else ''
    repeats = ('\nПовторений: '+str(row['repeats'])) if row['repeats']>1 else ''
    return 'EVT-'+str(row['id'])+' · '+stamp+'\n'+who+'\n'+TITLES[row['action']]+method+'\n'+result+detail+duration+repeats


def home(app, uid, message_id=None):
    if not app.store.is_admin(uid):
        return app.denied(uid,message_id)
    ctx, config = app.context(uid)
    if not app.events.available:
        return ui.panel(ctx,config,app.sender,'Технический журнал временно недоступен. Основные функции бота продолжают работать.',dict(inline_keyboard=[[dict(text='Проверить снова',callback_data='logs:home')]]),message_id,key='logs',reuse=message_id is not None)
    keys = [[dict(text='🔴 Ошибки',callback_data='logs:errors:0')],
            [dict(text='🕒 Последние события',callback_data='logs:recent:0')],
            [dict(text='👤 Найти по user ID',callback_data='logs:user')],
            [dict(text='📥 Отчёт за 24 часа',callback_data='logs:export')],
            [dict(text='Статус бота',callback_data='admin:status')]]
    return ui.panel(ctx,config,app.sender,'📋 ТЕХНИЧЕСКИЙ ЖУРНАЛ\n\nДействия и результаты без текста переписки, CV, параметров поиска и токенов.\nОбычные события — 14 дней; ошибки — 30 дней.\nВсего до 100 000 записей; отчёт — до 1000 событий за сутки.',dict(inline_keyboard=keys),message_id,key='logs',reuse=message_id is not None)


def send_report(app, uid):
    if not app.store.is_admin(uid):
        return app.denied(uid)
    with tempfile.TemporaryDirectory(prefix='log-export-',dir=app.root) as directory:
        path=Path(directory)/'technical-events.jsonl'
        app.events.export(path)
        boundary='report-'+uuid.uuid4().hex
        data=('--'+boundary+'\r\nContent-Disposition: form-data; name="chat_id"\r\n\r\n'+str(uid)+'\r\n--'+boundary+'\r\nContent-Disposition: form-data; name="document"; filename="technical-events.jsonl"\r\nContent-Type: application/x-ndjson\r\n\r\n').encode()+path.read_bytes()+('\r\n--'+boundary+'--\r\n').encode()
        req=urllib.request.Request('https://api.telegram.org/bot'+app.token+'/sendDocument',data=data,headers={'Content-Type':'multipart/form-data; boundary='+boundary})
        with urllib.request.urlopen(req,timeout=20) as response:
            result=json.load(response)
        if not result.get('ok'):
            raise RuntimeError('Technical report delivery rejected')


def callback(app, uid, action, message_id=None):
    if not app.store.is_admin(uid):
        return app.denied(uid,message_id)
    ctx, config=app.context(uid)
    parts=action.split(':')
    if action in ('logs:home','logs:open'):
        return home(app,uid,message_id)
    if action=='logs:export':
        return send_report(app,uid)
    if action=='logs:user':
        app.events.pending(uid,start=True)
        return ui.panel(ctx,config,app.sender,'Введи числовой user ID.\nБудут показаны только технические события, без содержимого профиля. /cancel — отменить.',dict(inline_keyboard=[[dict(text='← Логи',callback_data='logs:home')]]),message_id,key='logs')
    if len(parts)==3 and parts[1] in ('recent','errors'):
        kind=parts[1];page=int(parts[2]);target=None
    elif len(parts)==4 and parts[1]=='for':
        kind='for';target=int(parts[2]);page=int(parts[3])
        if target<=0:raise ValueError('Invalid log user filter')
    else:
        raise ValueError('Invalid log action')
    if not 0<=page<=100000:raise ValueError('Invalid log page')
    rows=app.events.rows(errors=kind=='errors',uid=target,page=page,limit=5)
    text='📋 '+('ОШИБКИ' if kind=='errors' else 'СОБЫТИЯ ПОЛЬЗОВАТЕЛЯ' if target else 'ПОСЛЕДНИЕ СОБЫТИЯ')
    text+='\n\n'+('\n\n────────────\n\n'.join(item(r,ctx.SEARCH_PROFILE['timezone']) for r in rows) if rows else 'Событий пока нет.')
    base='logs:for:'+str(target) if target else 'logs:'+kind
    nav=[]
    if page:nav.append(dict(text='← Назад',callback_data=base+':'+str(page-1)))
    if len(rows)==5:nav.append(dict(text='Далее →',callback_data=base+':'+str(page+1)))
    keys=([nav] if nav else [])+[[dict(text='← Логи',callback_data='logs:home')]]
    return ui.panel(ctx,config,app.sender,text,dict(inline_keyboard=keys),message_id,key='logs',reuse=message_id is not None)
