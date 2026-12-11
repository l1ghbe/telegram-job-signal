"""Multi-user polling runtime. One token, private per-user settings and inboxes."""
import argparse
import concurrent.futures
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
from types import SimpleNamespace

import bot as legacy
import browsing
import digest
import discovery
import profiles
import search_match
import search_settings
import ui
import event_log
import log_view
import cv_pipeline
import publication
from zoneinfo import ZoneInfo

KEYBOARD = {'keyboard': [[{'text': '🔎 Найти вакансии'}], [{'text': 'Вакансии'}, {'text': 'Непросмотренные'}],
                         [{'text': '⚙️ Параметры поиска'}], [{'text': 'Помощь'}]],
            'resize_keyboard': True, 'is_persistent': True}


class App:
    def __init__(self, root, token, sender=legacy.api, sources=None):
        self.store = profiles.Store(root)
        self.root = Path(root)
        self.token = token
        self.raw_sender = sender
        try:
            self.events = event_log.Log(self.root)
        except Exception as error:
            print('Technical journal startup failed:',type(error).__name__,flush=True)
            self.events = event_log.DisabledLog()
        self.sender = self.send
        self.sources = sources if sources is not None else json.loads((Path(__file__).parent / 'job-sources.json').read_text())
        self.scan_lock = threading.Lock()
        self.cache_root = self.root / 'public-cache'
        self.cache_root.mkdir(exist_ok=True, mode=0o700)
        self.scan_wakeup = threading.Event()
        self.cv_wakeup = threading.Event()
        self.request_lock = threading.Lock()
        self.ack_pool = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix='callback-ack')
        marker = self.root / '.owner-migrated'
        if marker.exists():
            self.store.set_role(int(marker.read_text()), 'admin')

    @property
    def service_enabled(self):
        path = self.root / '.service-control.json'
        return not path.exists() or json.loads(path.read_text()).get('enabled') is True

    def keyboard(self, uid):
        result = json.loads(json.dumps(KEYBOARD))
        if self.store.is_admin(uid):
            result['keyboard'] += [[{'text': 'Статус'}, {'text': 'Проверить бота'}],
                                   [{'text': '📋 Логи'}],
                                   [{'text': 'Выключить бота' if self.service_enabled else 'Включить бота'}]]
        return result

    def request_search(self, uid):
        self.store.set_pending(uid, None)
        record = self.store.get(uid)
        ctx, config = self.context(uid)
        if not profiles.ready(record['preferences']):
            return ui.panel(ctx, config, self.sender, 'Сначала укажи, какие вакансии искать. Затем нажми «🔎 Найти вакансии».',
                            {'inline_keyboard': [[dict(text='Указать названия вакансий', callback_data='settings:edit:roles')]]}, key='search')
        if not self.service_enabled:
            return self.sender(self.token, 'sendMessage', chat_id=uid, text='Поиск временно остановлен администратором.', reply_markup=self.keyboard(uid))
        path = ctx.ROOT / '.manual-search.json'
        with self.request_lock:
            previous = json.loads(path.read_text()) if path.exists() else {}
            if previous.get('state') in ('pending', 'reporting'):
                text = 'Твой поиск уже в очереди или выполняется. Пришлю результат, когда проверка завершится.'
            elif time.time() - previous.get('requested_at', 0) < 60:
                text = 'Повторный поиск доступен через минуту после предыдущего запуска.'
            else:
                legacy.save(path, dict(state='pending', requested_at=time.time()))
                text = '🔎 Поиск поставлен в очередь: вакансии за последние 7 дней и открытые позиции без даты с явной пометкой, если они разрешены в параметрах. Проверю текущее CV перед карточками. Это не включает автоматическую рассылку, если она на паузе.'
        result = self.sender(self.token, 'sendMessage', chat_id=uid, text=text, reply_markup=self.keyboard(uid))
        self.scan_wakeup.set()
        return result

    def run_requested_search(self, uid):
        path = self.store.account_root(uid) / '.manual-search.json'
        if not path.exists():
            return False
        with self.request_lock:
            request = json.loads(path.read_text())
        if request.get('state') not in ('pending', 'reporting'):
            return False
        if request['state'] == 'reporting':
            self.sender(self.token, 'sendMessage', chat_id=uid, text=request['result'], reply_markup=self.keyboard(uid))
            with self.request_lock:
                legacy.save(path, dict(request, state='done'))
            return True
        record = self.store.get(uid)
        if record['cv'] and self.store.cv_analysis(uid, record['cv'])['state'] != 'ready':
            self.cv_wakeup.set()
            return True
        try:
            stats = self.scan_user(uid, manual=True)
            if stats and stats.get('delivered'):
                # The actionable card is the search result; do not bury it under a report.
                with self.request_lock:
                    legacy.save(path, dict(request, state='done'))
                return True
            if stats is None:
                text = 'Параметры изменились во время проверки или профиль ещё не настроен. Нажми «🔎 Найти вакансии», чтобы повторить поиск.'
            else:
                text = ('🔎 Поиск выполнен частично.' if stats.get('errors') else '🔎 Поиск завершён.') + ' Подходящих вакансий: ' + str(stats['matches']) + '. Ранее не сохранённых: ' + str(stats['new']) + '. Отправлено сейчас: ' + str(stats.get('delivered', 0)) + '.'
                text += '\nПроверено объявлений в этом проходе: ' + str(stats.get('candidates', 0)) + '; источников без ошибок: ' + str(stats.get('sources_ok', 0)) + '/' + str(stats.get('sources_total', 0)) + '.'
                text += '\nУже сохранено по текущим параметрам: ' + str(stats.get('saved_matches', 0)) + '; непросмотренных: ' + str(stats.get('unseen_saved', 0)) + '.'
                if stats.get('awaiting_metrics'):
                    text += '\nЕщё ожидают полного описания или расчёта по текущему CV: ' + str(stats['awaiting_metrics']) + '.'
                if stats.get('listing_sweep_pending') or stats.get('detail_remaining') or stats.get('query_variants_deferred'):
                    text += '\nОбход ещё не полный. Повторный ручной поиск продолжит оставшиеся страницы, запросы и описания с сохранённой позиции.'
                reasons = {}
                for group in ('prefilter_rejections', 'detail_rejections'):
                    for reason, count in stats.get(group, {}).items():
                        reasons[reason] = reasons.get(reason, 0) + count
                names = dict(role='название', level='уровень', country='страна', city='город', work_mode='формат', technology='технологии', language='язык', salary_or_contract='зарплата/договор', excluded='исключения', publication_age='старше окна поиска', publication_unknown='нет точной даты публикации')
                if reasons:
                    text += '\nОсновные причины отсева: ' + ', '.join(names.get(reason, reason) + ' — ' + str(count) for reason, count in sorted(reasons.items(), key=lambda item: -item[1])[:4]) + '.'
                if stats.get('errors'):
                    text += '\nЧасть источников пока не ответила; результаты неполные. Автоматическая проверка повторится, если рассылка включена.'
                if stats['matches']:
                    text += '\nСохранённые результаты — в «Вакансии» и «Непросмотренные».'
                elif not stats.get('errors') and not stats.get('saved_matches'):
                    text += '\nВ просмотренной части источников совпадений пока нет. Это не означает, что весь рынок проверен.'
        except Exception as error:
            self.log('scan', uid, result='error', error=error, critical=True)
            text = 'Не удалось завершить поиск. Попробуй ещё раз немного позже; сохранённые вакансии остались доступны.'
        with self.request_lock:
            legacy.save(path, dict(request, state='reporting', result=text))
        self.sender(self.token, 'sendMessage', chat_id=uid, text=text, reply_markup=self.keyboard(uid))
        with self.request_lock:
            legacy.save(path, dict(request, state='done'))
        return True

    def search_pending(self, uid):
        path = self.store.account_root(uid) / '.manual-search.json'
        return path.exists() and json.loads(path.read_text()).get('state') in ('pending', 'reporting')

    def denied(self, uid, message_id=None):
        event_log.OUTCOME.set('rejected')
        ctx, config = self.context(uid)
        return ui.panel(ctx, config, self.sender, 'Эта функция доступна только администратору.', search_settings.BACK, message_id, key='access', reuse=message_id is not None)

    def log(self, action, uid=None, **data):
        try:
            name = self.store.get(uid).get('display_name') if uid else 'Служба'
            eid=self.events.record(action, uid=uid, name=name or 'Пользователь', **data)
            if eid is not None:self.events.available=True
            return eid
        except Exception as error:
            self.events.available=False
            print('Technical journal unavailable:',type(error).__name__,flush=True)
            return None

    def log_pending(self,uid,**data):
        try:
            return self.events.pending(uid,**data)
        except Exception as error:
            self.events.available=False
            print('Technical journal query unavailable:',type(error).__name__,flush=True)
            return False

    def send(self, token, method, **params):
        started = time.monotonic()
        try:
            return self.raw_sender(token,method,**params)
        except Exception as error:
            actor,_ = event_log.ACTOR.get()
            uid = params.get('chat_id') if isinstance(params.get('chat_id'),int) else actor
            self.log('telegram',uid,result='warning',error=error,method=method if method in event_log.METHODS else None,duration_ms=(time.monotonic()-started)*1000)
            raise

    def notify_incidents(self):
        admins = [r['user_id'] for r in self.store.users() if r['role']=='admin']
        if not admins:
            return
        try:
            incidents=self.events.claim_alerts()
        except Exception as error:
            self.events.available=False
            print('Technical journal alerts unavailable:',type(error).__name__,flush=True)
            return
        for incident in incidents:
            try:
                for uid in admins:
                    self.raw_sender(self.token,'sendMessage',chat_id=uid,
                                    text='🔴 Новая ошибка бота · EVT-'+str(incident['event_id'])+'\nПодробности доступны в «Логи». Повторяющиеся сбои объединяются.',
                                    reply_markup={'inline_keyboard':[[dict(text='Открыть ошибки',callback_data='logs:errors:0')]]})
                self.events.alerted(incident['fingerprint'])
            except Exception as error:
                print('Admin incident notification unavailable:',type(error).__name__,flush=True)

    def admin(self, uid, action, message_id=None):
        if not self.store.is_admin(uid):
            return self.denied(uid, message_id)
        ctx, config = self.context(uid)
        if action in ('status', 'check'):
            return self.status(uid, message_id)
        if action == 'stop':
            return ui.panel(ctx, config, self.sender, 'Остановить поиск и рассылку для всех пользователей?\nНастройки и команды останутся доступны, чтобы можно было включить бота обратно.',
                            {'inline_keyboard': [[{'text': 'Остановить', 'callback_data': 'admin:stop_confirm'}, {'text': 'Отмена', 'callback_data': 'admin:status'}]]}, message_id, key='admin')
        if action in ('stop_confirm', 'enable'):
            legacy.save(self.root / '.service-control.json', dict(enabled=action == 'enable', changed_at=profiles.now()))
            self.scan_wakeup.set()
            return self.sender(self.token, 'sendMessage', chat_id=uid, text='Поиск и рассылка включены.' if action == 'enable' else 'Поиск и рассылка остановлены. Команды и настройки доступны.', reply_markup=self.keyboard(uid))
        return self.denied(uid, message_id)

    def context(self, uid):
        record = self.store.ensure(uid)
        root = self.store.account_root(uid)
        context = SimpleNamespace(ROOT=root, api=self.sender, formatted=legacy.formatted,
                                  USER_ID=uid,
                                  ADMIN=record['role'] == 'admin', CV_META=record['cv'],
                                  SEARCH_PROFILE=record['preferences'], MULTIUSER=True,
                                  CONTROL=root / '.control.json', OUTBOX=root / 'work/telegram-outbox',
                                  CV_REQUIRED=bool(record['cv']), CV_STATE='missing', REQUIRE_CV_SCORE=False,
                                  IS_CURRENT=lambda: self.store.get(uid)['revision'] == record['revision'])
        marker = self.root / '.owner-migrated'
        if marker.exists() and marker.read_text().strip() == str(uid):
            context.OUTBOX = legacy.OUTBOX
            context.REQUIRE_CV_SCORE = False
            context.OWNER_DOCUMENTS = record['cv'] is None and record['cv_generation'] == 0
            facts_path = root / 'cv-facts.json'
            if context.OWNER_DOCUMENTS and facts_path.exists():
                try:
                    facts = json.loads(facts_path.read_text())
                    context.CV_FACTS = facts
                    if not context.CV_META and context.CV_FACTS.get('source_pdf'):
                        context.CV_META = dict(name=Path(context.CV_FACTS['source_pdf']).name, uploaded_at=context.CV_FACTS.get('uploaded_at'))
                except (OSError, ValueError):
                    pass
            context.REQUIRE_CV_SCORE = bool(getattr(context, 'CV_FACTS', None))
        if record['cv']:
            analysis = self.store.cv_analysis(uid, record['cv'])
            context.CV_STATE = analysis['state']
            context.CV_ERROR = cv_pipeline.ERRORS.get(analysis.get('error'), '')
            if analysis['state'] == 'ready' and analysis.get('facts', {}).get('telegram_cv_ref_hash') == profiles.cv_ref(record['cv']):
                context.CV_FACTS = analysis['facts']
                context.REQUIRE_CV_SCORE = True
        return context, dict(token=self.token, chat_id=uid)

    def safe_ack(self, query_id):
        try:
            self.sender(self.token, 'answerCallbackQuery', callback_query_id=query_id)
        except Exception:
            pass

    def status(self, uid, message_id=None):
        if not self.store.is_admin(uid):
            return self.denied(uid, message_id)
        ctx, config = self.context(uid)
        record = self.store.get(uid)
        with digest.connect(ctx.ROOT) as db:
            row = db.execute("SELECT value FROM meta WHERE key='profile-scan'").fetchone()
            stats = json.loads(row['value']) if row else None
            attempt_error = db.execute("SELECT value FROM meta WHERE key='profile-scan-error'").fetchone()
            last_new = db.execute("SELECT value FROM meta WHERE key='profile-last-new'").fetchone()
            complete = db.execute("SELECT value FROM meta WHERE key='profile-last-complete'").fetchone()
            total = db.execute('SELECT count(*) FROM vacancies').fetchone()[0]
        text = '🟢 БОТ НА СВЯЗИ\n\n' + ('Рассылка на паузе.' if record['preferences']['paused'] else 'Рассылка включена. Проверки примерно каждые 5 минут; длительная проверка может занять больше времени.')
        if stats:
            text += '\nПоследняя проверка (UTC): ' + stats['checked_at'][:19].replace('T', ' ')
            text += '\nИсточники: ' + str(stats['sources_ok']) + '/' + str(stats['sources_total'])
            text += '\nНайдено объявлений: ' + str(stats['candidates']) + '\nПодошло: ' + str(stats['matches']) + '\nНовых для тебя: ' + str(stats.get('new', 0))
            text += '\nОжидают подробной проверки: ' + str(stats['detail_remaining'])
            text += '\n' + ('Некоторые источники ещё не проверены полностью. Повторю автоматически.' if stats['errors'] else 'Проверка подключённых источников завершена без ошибок.')
        else:
            text += '\nПо этому профилю проверка ещё не завершалась.'
        if attempt_error:
            text += '\nПоследняя попытка прервана; повторю проверку. Предыдущий результат выше не доказывает отсутствие новых вакансий.'
        if complete:
            text += '\nПоследняя полная проверка (UTC): ' + complete['value'][:19].replace('T', ' ')
        if last_new:
            text += '\nПоследняя новая вакансия (UTC): ' + last_new['value'][:19].replace('T', ' ')
        cv_health_path = ctx.ROOT / '.cv-health.json'
        if cv_health_path.exists():
            cv_health = json.loads(cv_health_path.read_text())
            if cv_health.get('ready'):
                text += '\nОценка CV рассчитана для карточек: ' + str(cv_health.get('numeric_scores', 0))
                text += '\nОжидают описания / оценки перед доставкой: ' + str(cv_health.get('awaiting_score', 0))
        text += '\nВсего сохранено: ' + str(total)
        text += '\n\nИсточники: настроенные ATS работодателей, Just Join IT, No Fluff Jobs, RocketJobs. Это не весь рынок. Для фоновой работы сервер должен быть включён и подключён к интернету.'
        text += '\nПоиск и рассылка: ' + ('включены' if self.service_enabled else 'остановлены администратором')
        text += '\nТехнический журнал: ' + ('доступен' if self.events.available else 'временно недоступен')
        keys = dict(inline_keyboard=[[dict(text='Проверить бота', callback_data='admin:check')],
                                    [dict(text='Выключить бота' if self.service_enabled else 'Включить бота', callback_data='admin:stop' if self.service_enabled else 'admin:enable')],
                                    [dict(text='⚙️ Параметры поиска', callback_data='settings:home')]])
        return ui.panel(ctx, config, self.sender, text, keys, message_id, key='status', reuse=message_id is not None)

    def handle(self, update):
        q=update.get('callback_query')
        msg=q.get('message',{}) if q else update.get('message',{})
        owner=q.get('from',{}) if q else msg.get('from',{})
        uid=owner.get('id')
        if msg.get('chat',{}).get('type')!='private' or msg['chat'].get('id')!=uid:
            return
        profiles.user_id(uid)
        record=self.store.ensure(uid)
        if not self.events.allowed(uid):
            self.log('rate_limited',uid,result='warning')
            return
        action=event_log.classify(update, bool(record['pending']))
        if action=='unsupported_message' and self.store.is_admin(uid) and self.log_pending(uid):
            action='logs.filter'
        actor=event_log.ACTOR.set((uid,action))
        outcome=event_log.OUTCOME.set('warning' if action.startswith('unsupported_') else 'ok')
        started=time.monotonic()
        error=None
        try:
            return self._handle(update)
        except Exception as caught:
            error=caught
            event_log.OUTCOME.set('rejected' if isinstance(caught,ValueError) else 'error')
            raise
        finally:
            eid=self.log(action,uid,result=event_log.OUTCOME.get(),error=error,duration_ms=(time.monotonic()-started)*1000,
                         text_length=len(msg.get('text','')) if not q else None,document_size=msg.get('document',{}).get('file_size') if not q else None,
                         critical=error is not None and not isinstance(error,ValueError))
            if error is not None:
                try:error.event_id=eid
                except Exception:pass
            event_log.OUTCOME.reset(outcome)
            event_log.ACTOR.reset(actor)

    def _handle(self, update):
        query = update.get('callback_query')
        msg = query.get('message', {}) if query else update.get('message', {})
        owner = query.get('from', {}) if query else msg.get('from', {})
        uid = owner.get('id')
        # No group profiles, forwarded author IDs or callback-provided user IDs.
        if msg.get('chat', {}).get('type') != 'private' or msg['chat'].get('id') != uid:
            return
        profiles.user_id(uid)
        self.store.record_identity(uid, owner)
        ctx, config = self.context(uid)
        mid = msg.get('message_id') if query else None
        if query:
            self.ack_pool.submit(self.safe_ack, query['id'])
            action = query.get('data', '')
            self.log_pending(uid,cancel=action!='logs:user')
            if action.startswith('logs:'):
                return log_view.callback(self,uid,action,mid)
            if action.startswith('admin:'):
                return self.admin(uid, action.split(':', 1)[1], mid)
            if action.startswith('settings:'):
                result = search_settings.callback(ctx, config, self.sender, self.store, uid, action, mid)
                self.scan_wakeup.set()
                self.cv_wakeup.set()
                return result
            if action.startswith(('browse:docs:', 'browse:cv:', 'browse:cover:', 'browse:why:')):
                # Only the migrated owner may use their own historical facts until uploading a new CV.
                if getattr(ctx, 'OWNER_DOCUMENTS', False):
                    return browsing.callback(ctx, config, self.sender, action, mid)
                return ui.panel(ctx, config, self.sender, 'Соответствие текущего CV рассчитывается в карточках. Генерация адаптированных файлов из новой загрузки пока не подключена. Загрузить или скачать исходное CV можно в параметрах поиска.', search_settings.BACK, mid, key='feed')
            if action.startswith('browse:'):
                return browsing.callback(ctx, config, self.sender, action, mid)
            if action.startswith('feed:mark:'):
                return digest.mark(ctx, config, self.sender, action, mid)
            if action.startswith(('feed:list:', 'feed:job:', 'feed:filter:')) or action == 'feed:unseen':
                return digest.show(ctx, config, self.sender, action, mid)
            if action == 'feed:more':
                return browsing.unseen(ctx, config, self.sender, mid)
            if action in ('home:status', 'repair:check', 'repair:restart'):
                return self.admin(uid, 'check', mid)
            return search_settings.show(ctx, config, self.sender, self.store, uid, mid)
        text = msg.get('text', '').strip()
        command = text.split()[0].split('@')[0].lower() if text else ''
        if command=='/logs' or text in ('Логи','📋 Логи'):
            self.log_pending(uid,cancel=True)
            return log_view.home(self,uid)
        if self.store.is_admin(uid) and self.log_pending(uid):
            if text=='/cancel':
                self.log_pending(uid,cancel=True)
                return log_view.home(self,uid)
            if command.startswith('/') or text in ('🔎 Найти вакансии','Найти вакансии','Вакансии','Непросмотренные','Статус','Помощь','⚙️ Параметры поиска','Параметры поиска'):
                self.log_pending(uid,cancel=True)
            else:
                if not text.isascii() or not text.isdigit() or not 0<int(text)<2**63:
                    event_log.OUTCOME.set('rejected')
                    return self.sender(self.token,'sendMessage',chat_id=uid,text='Нужен числовой user ID. /cancel — отменить.')
                self.log_pending(uid,cancel=True)
                return log_view.callback(self,uid,'logs:for:'+str(int(text))+':0')
        if command == '/search' or text in ('🔎 Найти вакансии', 'Найти вакансии'):
            return self.request_search(uid)
        if command in ('/start', '/settings') or text in ('Параметры поиска', '⚙️ Параметры поиска'):
            self.store.set_pending(uid, None)
            if command == '/start':
                first_name = ' '.join((owner.get('first_name') or '').split())[:80]
                greeting = 'Привет, ' + first_name + '!' if first_name else 'Привет!'
                self.sender(self.token, 'sendMessage', chat_id=uid,
                            text=greeting + '\n\nУкажи названия вакансий и параметры поиска, затем нажми «🔎 Найти вакансии». Для автоматической доставки включи рассылку в параметрах. Твой профиль и история отделены от других пользователей.\nДля диагностики сохраняются технические события: кнопки, результаты и ошибки. Текст переписки, CV и значения параметров в журнал не записываются.', reply_markup=self.keyboard(uid))
            return search_settings.show(ctx, config, self.sender, self.store, uid)
        if command in ('/stop', '/repair', '/enable') or text in ('Выключить бота', 'Проверить бота', 'Включить бота'):
            return self.admin(uid, 'stop' if command == '/stop' or text == 'Выключить бота' else 'enable' if command == '/enable' or text == 'Включить бота' else 'check')
        if command == '/pause':
            self.store.update(uid, paused=True)
            self.store.set_pending(uid, None)
            return self.sender(self.token, 'sendMessage', chat_id=uid, text='Твоя рассылка приостановлена. Включить снова можно в параметрах поиска.', reply_markup=self.keyboard(uid))
        if text in ('Вакансии', 'Непросмотренные', 'Статус', 'Помощь') or command in ('/vacancies', '/more', '/status', '/help'):
            self.store.set_pending(uid, None)
        elif search_settings.message(ctx, config, self.sender, self.store, uid, msg):
            self.scan_wakeup.set()
            self.cv_wakeup.set()
            return
        if command == '/status' or text == 'Статус':
            return self.status(uid)
        if command == '/vacancies' or text == 'Вакансии':
            return digest.show(ctx, config, self.sender, 'feed:list:0')
        if command == '/more' or text in ('Непросмотренные', 'Ещё 5 вакансий'):
            return browsing.unseen(ctx, config, self.sender)
        if text not in ('Помощь',) and command!='/help':
            return self.sender(self.token,'sendMessage',chat_id=uid,text='Не понял сообщение. Выбери кнопку меню или /help.',reply_markup=self.keyboard(uid))
        return self.sender(self.token, 'sendMessage', chat_id=uid, text='«🔎 Найти вакансии» /search — запустить поиск по твоим параметрам, даже если рассылка на паузе.\n«Параметры поиска» — твои роли, договор, география, зарплата, CV и часы автоматической доставки.\n«Непросмотренные» — карточки, которые ты ещё не открывал.\n/pause приостанавливает только твою рассылку. /cancel отменяет ввод.\nОтклики отправляешь самостоятельно. Технические события хранятся для диагностики, без текста сообщений и содержимого CV.', reply_markup=self.keyboard(uid))

    def scan_user(self, uid, manual=False):
        r = self.store.get(uid)
        p = r['preferences']
        if (p['paused'] and not manual) or not profiles.ready(p):
            return
        ctx, config = self.context(uid)
        with digest.connect(ctx.ROOT) as db:
            previous = db.execute("SELECT value FROM meta WHERE key='scan-revision'").fetchone()
            if not previous or int(previous['value']) != r['revision']:
                db.execute('CREATE TABLE IF NOT EXISTS profile_checks (url TEXT PRIMARY KEY, fingerprint TEXT, retry_at REAL)')
                db.execute('DELETE FROM profile_checks')
                db.execute("INSERT OR REPLACE INTO meta VALUES('scan-revision',?)", (str(r['revision']),))
            latest = db.execute("SELECT value FROM meta WHERE key='scan-at'").fetchone()
            engine = db.execute("SELECT value FROM meta WHERE key='scan-engine-version'").fetchone()
            if not manual and engine and engine['value'] == discovery.MATCHER_VERSION and previous and int(previous['value']) == r['revision'] and latest and time.time() - float(latest['value']) < 300:
                return
            # Bound failing scans too; a chat message must not trigger a retry storm.
            db.execute("INSERT OR REPLACE INTO meta VALUES('scan-at',?)", (str(time.time()),))
            db.execute("INSERT OR REPLACE INTO meta VALUES('scan-engine-version',?)", (discovery.MATCHER_VERSION,))
        search_profile = dict(p, _search_mode='manual' if manual else 'auto')
        jobs, stats = discovery.collect(ctx.ROOT, self.cache_root, self.sources, search_profile)
        self.log('scan',uid,result='error' if stats.get('errors') and not stats.get('sources_ok') else 'warning' if stats.get('errors') else 'ok',critical=bool(stats.get('errors') and not stats.get('sources_ok')))
        current = self.store.get(uid)
        if current['revision'] != r['revision'] or (current['preferences']['paused'] and not manual):
            return
        jobs = [job for job in jobs if search_match.matches(job, p) and not publication.search_rejection(job, search_profile)]
        stats['matches'] = len(jobs)
        new = digest.ingest(ctx.ROOT, dict(id='profile-' + stats['checked_at'], checked_at=stats['checked_at'], jobs=jobs, morning=False, error='', multiuser=True))
        stats.update(new=new, revision=r['revision'])
        with digest.connect(ctx.ROOT) as db:
            stored = db.execute("SELECT data,viewed_at FROM vacancies WHERE decision='new'").fetchall()
        eligible = [row for row in stored if search_match.matches(json.loads(row['data']), p) and json.loads(row['data']).get('description_status') != 'closed' and not publication.search_rejection(json.loads(row['data']), search_profile)]
        stats.update(saved_matches=len(eligible), unseen_saved=sum(row['viewed_at'] is None for row in eligible))
        with digest.connect(ctx.ROOT) as db:
            db.execute("INSERT OR REPLACE INTO meta VALUES('profile-scan',?)", (json.dumps(stats),))
            db.execute("DELETE FROM meta WHERE key='profile-scan-error'")
            if new:
                db.execute("INSERT OR REPLACE INTO meta VALUES('profile-last-new',?)", (stats['checked_at'],))
            if not stats['errors']:
                db.execute("INSERT OR REPLACE INTO meta VALUES('profile-last-complete',?)", (stats['checked_at'],))
        stats['delivered'] = self.deliver(uid, r['revision'], manual=manual) or 0
        if r['cv']:
            import cv_scoring
            with digest.connect(ctx.ROOT) as db:
                pending = db.execute("SELECT data FROM vacancies WHERE sent_at IS NULL AND decision='new'").fetchall()
            current_ctx, _ = self.context(uid)
            facts = getattr(current_ctx, 'CV_FACTS', None)
            count = 0
            for row in pending:
                job = json.loads(row['data'])
                if search_match.matches(job, p) and not publication.search_rejection(job, search_profile) and job.get('description_status') != 'closed':
                    try:
                        count += cv_scoring.score(job, facts) is None
                    except (ValueError, KeyError, TypeError):
                        count += 1
            stats['awaiting_metrics'] = count
        with digest.connect(ctx.ROOT) as db:
            db.execute("INSERT OR REPLACE INTO meta VALUES('profile-scan',?)", (json.dumps(stats),))
        return stats

    def deliver(self, uid, revision=None, manual=False):
        if not self.service_enabled:
            return
        record = self.store.get(uid)
        if (record['preferences']['paused'] and not manual) or revision is not None and record['revision'] != revision:
            return
        p = record['preferences']
        if not manual and not profiles.delivery_open(p):
            return
        ctx, config = self.context(uid)
        if record['cv'] and not getattr(ctx, 'CV_FACTS', None):
            self.cv_wakeup.set()
            return
        with digest.connect(ctx.ROOT) as db:
            condition = "viewed_at IS NULL" if manual else "sent_at IS NULL"
            entries = db.execute("SELECT * FROM vacancies WHERE " + condition + " AND decision='new' ORDER BY first_seen DESC,id").fetchall()
        entries = [r for r in entries if search_match.matches(json.loads(r['data']), record['preferences']) and json.loads(r['data']).get('description_status') != 'closed' and not publication.rejection(json.loads(r['data']), manual=manual, include_unknown=p['manual_unknown_date'])]
        if entries:
            if getattr(ctx, 'REQUIRE_CV_SCORE', False):
                import cv_scoring
                try:
                    scored = cv_scoring.prepare(ctx.ROOT, getattr(ctx, 'CV_FACTS', None), entries, delivery=True)
                    scored_by_id = {row['id']: row for row in scored}
                    entries = scored if record['cv'] else [scored_by_id.get(row['id'], row) for row in entries]
                except Exception as error:
                    self.log('metrics.enrichment', uid, result='warning', error=error)
                    if record['cv']:
                        return
            if not entries:
                return
            latest = self.store.get(uid)
            if not self.service_enabled or (latest['preferences']['paused'] and not manual) or latest['revision'] != record['revision']:
                return
            if not manual and not profiles.delivery_open(latest['preferences']):
                return
            entries = [row for row in entries if not publication.rejection(json.loads(row['data']), manual=manual, include_unknown=latest['preferences']['manual_unknown_date'])]
            if not entries:
                return
            browsing.publish(ctx, config, self.sender, entries, open_card=manual)
            return len(entries)

    def scan_once(self):
        if not self.service_enabled:
            return
        if not self.scan_lock.acquire(blocking=False):
            return
        try:
            records = sorted(self.store.users(), key=lambda r: not self.search_pending(r['user_id']))
            for record in records:
                try:
                    # Retry outstanding delivery even if discovery failed last time.
                    marker = self.root / '.owner-migrated'
                    if marker.exists() and marker.read_text().strip() == str(record['user_id']):
                        ctx, _ = self.context(record['user_id'])
                        try:
                            digest.import_batches(ctx)
                        except Exception as error:
                            print('Owner web queue unavailable:', type(error).__name__, flush=True)
                    if self.run_requested_search(record['user_id']):
                        continue
                    self.deliver(record['user_id'])
                    self.scan_user(record['user_id'])
                except Exception as error:
                    # Logs contain types only, never Telegram tokens, CV references or profiles.
                    print('Profile scan failed:', type(error).__name__, flush=True)
                    self.log('scan',record['user_id'],result='error',error=error,critical=True)
                    with digest.connect(self.store.account_root(record['user_id'])) as db:
                        db.execute("INSERT OR REPLACE INTO meta VALUES('profile-scan-error',?)", (json.dumps(dict(at=profiles.now(), type=type(error).__name__)),))
        finally:
            self.scan_lock.release()

    def record_cv_health(self):
        """Run in the actual background process; no Telegram messages or raw CV in diagnostics."""
        marker = self.root / '.owner-migrated'
        if not marker.exists():
            return
        uid = int(marker.read_text())
        ctx, _ = self.context(uid)
        report = dict(checked_at=profiles.now(), ready=False)
        try:
            facts = getattr(ctx, 'CV_FACTS', None)
            if not facts:
                report['reason'] = 'current_cv_not_ready'
            else:
                import cv_scoring
                scored = cv_scoring.prepare(ctx.ROOT, facts)
                with digest.connect(ctx.ROOT) as db:
                    rows = db.execute('SELECT * FROM vacancies').fetchall()
                    jobs = [json.loads(r['data']) for r in rows]
                full = [j for j in jobs if len(j.get('description', '').strip()) >= 300]
                scored_ids = {row['id'] for row in scored}
                report.update(ready=True, source_version=facts.get('source_version'),
                              full_descriptions=len(full),
                              numeric_scores=len(scored),
                              awaiting_score=sum(row['sent_at'] is None and row['decision'] == 'new' and row['id'] not in scored_ids for row in rows))
        except Exception as error:
            report.update(ready=False, reason=type(error).__name__)
        legacy.save(ctx.ROOT / '.cv-health.json', report)

    def migrate_owner(self, legacy_root, uid):
        """Idempotent local migration. Never put the old inbox in a shared database."""
        marker = self.root / '.owner-migrated'
        if marker.exists():
            return
        self.store.ensure(uid)
        self.store.update(uid, roles=['Frontend', 'React', 'Angular', 'Fullstack'], countries=['PL'], cities=['Warsaw'],
                          levels=['mid', 'senior'], technologies=['React', 'Angular'], technology_match='any', excluded=['Sensor Tower'], salary_min=18000, remote_europe=True, via_incubator=True, paused=False)
        target = self.store.account_root(uid)
        old = Path(legacy_root) / 'vacancies.sqlite3'
        if old.exists() and not (target / 'vacancies.sqlite3').exists():
            source = sqlite3.connect('file:' + str(old) + '?mode=ro', uri=True)
            destination = sqlite3.connect(target / 'vacancies.sqlite3')
            try:
                source.backup(destination)
            finally:
                source.close()
                destination.close()
        control = Path(legacy_root) / '.control.json'
        if control.exists() and not (self.root / '.polling.json').exists():
            offset = json.loads(control.read_text()).get('offset', 0)
            legacy.save(self.root / '.polling.json', {'offset': offset})
        marker.write_text(str(uid))
        os.chmod(marker, 0o600)
        self.store.set_role(uid, 'admin')


def main(argv=None, service_root=None):
    parser = argparse.ArgumentParser(description='Multi-user Telegram Job Signal')
    parser.add_argument('command', choices=['run', 'once'], nargs='?', default='run')
    parser.add_argument('--data-dir', type=Path, default=None)
    parser.add_argument('--migrate-owner', action='store_true')
    parser.add_argument('--admin-id', type=int, default=None, help='Private numeric Telegram user ID for the administrator')
    args = parser.parse_args(argv)
    service_root = Path(service_root or Path(__file__).parent)
    config_path = service_root / '.config.json'
    config = json.loads(config_path.read_text()) if config_path.exists() else {}
    token = os.environ.get('TELEGRAM_BOT_TOKEN') or config.get('token')
    if not token:
        raise SystemExit('Set TELEGRAM_BOT_TOKEN or run bot.py setup locally first')
    root = args.data_dir or Path(os.environ.get('TELEGRAM_JOB_SIGNAL_DATA', str(service_root / 'users-state')))
    # Lock by bot identity, not user: only one getUpdates consumer for this runtime.
    lock_path = Path(tempfile.gettempdir()) / ('job-signal-' + str(os.getuid()) + '-' + hashlib.sha256(token.encode()).hexdigest()[:16] + '.lock')
    with lock_path.open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit('Another multi-user polling process uses this token')
        app = App(root, token)
        admin_id = args.admin_id or (int(os.environ['TELEGRAM_ADMIN_ID']) if os.environ.get('TELEGRAM_ADMIN_ID') else config.get('chat_id'))
        if admin_id is not None:
            app.store.set_role(profiles.user_id(admin_id),'admin')
        if args.migrate_owner and config.get('chat_id'):
            app.migrate_owner(service_root, config['chat_id'])
        app.record_cv_health()
        app.log('system')
        if args.command == 'once':
            app.scan_once()
            return
        base_commands = [dict(command=k, description=v) for k, v in [('search', 'Найти новые вакансии'), ('settings', 'Параметры поиска и CV'), ('vacancies', 'Сохранённые вакансии'), ('more', 'Непросмотренные'), ('pause', 'Приостановить мою рассылку'), ('help', 'Помощь')]]
        try:
            app.sender(token, 'setMyCommands', commands=base_commands)
            for admin_record in app.store.users():
                if admin_record['role'] == 'admin':
                    app.sender(token, 'setMyCommands', scope=dict(type='chat', chat_id=admin_record['user_id']), commands=base_commands + [dict(command=k, description=v) for k, v in [('status','Статус бота'),('repair','Проверить бота'),('stop','Остановить поиск и рассылку'),('enable','Включить поиск и рассылку'),('logs','Технический журнал')]])
        except Exception as error:
            app.log('system',result='error',error=error,critical=True)
            raise
        def maintenance():
            while True:
                app.scan_once()
                app.scan_wakeup.wait(30)
                app.scan_wakeup.clear()
        threading.Thread(target=maintenance, name='profile-discovery', daemon=True).start()
        def cv_maintenance():
            while True:
                try:
                    cv_pipeline.cleanup(app.store)
                except OSError:
                    pass
                for record in app.store.users():
                    try:
                        cv_pipeline.process(app, record['user_id'])
                    except Exception as error:
                        app.log('cv.analysis', record['user_id'], result='warning', error=error)
                app.cv_wakeup.wait(5)
                app.cv_wakeup.clear()
        threading.Thread(target=cv_maintenance, name='private-cv-analysis', daemon=True).start()
        def metrics_maintenance():
            import metrics_backfill
            import cv_scoring
            while True:
                for record in app.store.users():
                    try:
                        ctx, _ = app.context(record['user_id'])
                        if app.service_enabled and getattr(ctx, 'CV_FACTS', None):
                            metrics_backfill.backfill(ctx.ROOT, limit=5, workers=2)
                            cv_scoring.prepare(ctx.ROOT, ctx.CV_FACTS)
                            app.scan_wakeup.set()
                    except Exception as error:
                        app.log('metrics.enrichment', record['user_id'], result='warning', error=error)
                app.record_cv_health()
                time.sleep(30)
        threading.Thread(target=metrics_maintenance, name='cv-description-cache', daemon=True).start()
        state_path = root / '.polling.json'
        state = json.loads(state_path.read_text()) if state_path.exists() else {}
        backoff = 1
        while True:
            try:
                if (service_root / '.reload-request').exists():
                    (service_root / '.reload-request').unlink()
                    os.execv(os.sys.executable, [os.sys.executable, str(service_root / 'bot.py'), 'run'])
                updates = app.sender(token, 'getUpdates', offset=state.get('offset', 0), timeout=25,
                                     allowed_updates=['message', 'callback_query'], limit=100)
                for update in updates:
                    try:
                        app.handle(update)
                    except Exception as error:
                        print('User command failed:', type(error).__name__, flush=True)
                        query = update.get('callback_query')
                        msg = query.get('message', {}) if query else update.get('message', {})
                        owner = query.get('from', {}) if query else msg.get('from', {})
                        uid = owner.get('id')
                        if msg.get('chat', {}).get('type') == 'private' and uid == msg['chat'].get('id'):
                            app.sender(token, 'sendMessage', chat_id=uid, text='Не удалось открыть этот экран. Попробуй /settings или /vacancies; сохранённые данные останутся в профиле.' + ('\nКод события: EVT-'+str(error.event_id) if getattr(error,'event_id',None) else ''), reply_markup=app.keyboard(uid))
                    finally:
                        state['offset'] = update['update_id'] + 1
                        legacy.save(state_path, state)
                legacy.save(root / '.health.json', dict(state='ok', heartbeat_at=profiles.now()))
                app.notify_incidents()
                backoff = 1
            except Exception as error:
                print('Polling failed:', type(error).__name__, flush=True)
                app.log('polling',result='error',error=error,critical=True)
                time.sleep(backoff)
                backoff = min(backoff*2, 30)


if __name__ == '__main__':
    main()
