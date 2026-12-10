# Telegram: вакансии и отклики

Локальный отправитель готовых отчётов. Python 3.9+, без pip-пакетов.
Поиск и отклики выполняет существующая задача Codex в 08:00.
Бот доставляет её отчёт с 08:00 Europe/Warsaw. Если поиск завершается позже,
отправка произойдёт после появления отчёта. Сам бот не ищет и не отправляет заявки.

## Подключение

1. В Telegram откройте https://t.me/BotFather, выполните `/newbot`, получите токен.
2. В Terminal перейдите в каталог с этим файлом и выполните `python3 bot.py setup`.
3. Введите токен в скрытом вводе Terminal. Не отправляйте его в чат.
4. Откройте ссылку бота и отправьте показанную команду `/start КОД`.
   Бот привяжется только к личному чату с этим кодом; chat ID определяется автоматически.
5. Выполните `python3 install_service.py`: macOS запустит фоновый процесс с long polling. После установки Terminal можно закрыть.

Если системный Python отсутствует, доступен установленный в Codex:
`/Users/lighbe/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/bin/python3`

Остановить: Ctrl+C. Посмотреть локальные отчёты: `python3 bot.py preview`.
Проверить очередь однократно с реальной отправкой: `python3 bot.py once`.
Токен хранится в `.config.json` с правами 0600. Не публикуйте этот файл.

## Работа

Компьютер должен быть включён и подключён к интернету; запланированная задача
Codex должна иметь возможность выполнить поиск и сохранить результат локально.
После сна или перезапуска готовые неотправленные отчёты догоняются.
Автозапуск при входе в macOS устанавливается отдельной командой `python3 install_service.py`.
Перед этим завершите ручной `run` (Ctrl+C), если запускали его, и выполните setup. Повторный запуск установщика обновит существующую службу. Фоновый процесс ждёт ответ Telegram до 25 секунд: сообщение возвращается сразу при поступлении. Между запросами нет активного опроса. При сетевом сбое повтор с задержкой от 1 до 30 секунд.

Задача пишет UTF-8 файл `work/telegram-outbox/YYYY-MM-DD.txt` относительно
корня этого рабочего каталога, сначала во временный файл, затем атомарно переименовывает.
Дата — по Варшаве. Внутри: новые вакансии, ссылки, вилка и договор;
подтверждённые отклики с запрошенной зарплатой и sponsorship; ошибки/нужные уточнения.
Даже при отсутствии вакансий нужен отчёт. При сбое поиска это явно указывается.
Готовый файл после публикации не изменяется. Только подтверждённые сайтом заявки
обозначаются как отправленные. Успешно отправленные части сохраняются в `.state.json`.
Если Telegram принял сообщение, но соединение оборвалось до ответа, повтор возможен:
Bot API не обеспечивает ключ идемпотентности для sendMessage.

Автозапуск: `~/Library/LaunchAgents/local.frontend-jobs.telegram.plist`.
Удалить автозапуск: `launchctl bootout gui/$(id -u)/local.frontend-jobs.telegram`,
затем удалить указанный plist. Логи — `bot.log` рядом с кодом.

## Telegram commands

/status: delivery status and response time; does not verify Codex search.
/stop: disable worker and autostart, including after login.
/help: command help. Only the paired owner private chat is authorized.
Commands appear in the menu after the next successful worker run.
Commands use long polling and usually receive a reply within 1–2 seconds while awake and online.
After /stop, run install_service.py again from Terminal to enable the service.
/start cannot start a disabled local process. Codex search is managed separately.

## Local runtime

The installer copies code and private state into ~/Library/Application Support/FrontendJobsBot to avoid cloud-placeholder file errors in Documents. LaunchAgent runs this local copy. Reports still come from the original workspace via FRONTEND_JOBS_OUTBOX. Re-run install_service.py after code updates. Logs: ~/Library/Application Support/FrontendJobsBot/bot.log. Keyboard buttons: Status, Help, Stop (Russian labels).

## Message design and application audit

Commands and report cards use escaped Telegram HTML. /demo or the example button shows a clearly fictional unsubmitted application. Re-run install_service.py to deploy source changes into the local runtime. During the first two actual application days, Codex records field names, entered values, attachments, consents, salary and submission result in work/frontend-application-audit.json; contacts are masked in Telegram.

## Scoped Telegram answers and Codex CLI

The scheduled agent writes question JSON files into work/telegram-questions.
The bot sends each question with ForceReply and binds the Telegram message ID to the question ID.
Only an owner reply to that exact message queues an answer in work/telegram-answers.
The local worker launches the installed Codex CLI in workspace-write mode with the current login.
It runs separately from Telegram polling; /status remains responsive.
The answer applies only to that application. No arbitrary Telegram chat forwarding is enabled.
Result cards use YYYY-MM-DD--answer-ID.txt and may be delivered at any hour.
The CLI must have suitable browser tools to complete real applications; otherwise it reports a blocker.
A failed or interrupted run is marked needs_review and is not retried automatically.
Re-run install_service.py to deploy both bot.py and worker.py and register required environment paths.
Tests use a mocked CLI; real employer submission has not been tested.

## Review before applying

Morning search creates JSON cards in work/telegram-jobs and never submits applications.
Bot shows up to 10 cards, with Apply / Skip / Details / More inline buttons.
Only an owner Apply callback persists approval and queues Codex work. Duplicate clicks do not requeue.
Skip reasons apply to one job. A separate Block company action updates work/telegram-company-blocklist.json.
Unapproved legacy answers are moved to awaiting_approval by the worker without launching Codex.
Re-run install_service.py to deploy review.py and restart the service; no token entry is needed.
Tests: python3 -m unittest discover -s outputs/telegram-jobs-bot -p test_review.py -v (from workspace root).

## SQLite applications tracker

Database: ~/Library/Application Support/FrontendJobsBot/applications.sqlite3.
No database server or packages are required. Keep this file when moving or reinstalling the bot.
The installer initializes the schema and imports existing job cards and decisions idempotently.
Legacy processed answers are marked needs_review, never assumed submitted. Unknown historical
submission dates are not invented. JSON remains the interchange format for the scheduled agent.

Telegram: My applications button or /applications opens filters for submitted applications,
questions, interviews/offers, and all jobs. Each record supports manual status changes with history.
Manual edits are labeled manual and never authorize a submission. CSV export is sent as a file
with UTF-8 BOM, semicolon separators, and formula-injection protection for Excel.

Worker uses structured Codex output: report, status, evidence, salary, contract. A submitted
status requires site confirmation evidence. CLI success alone is not evidence of an application.
Email integration is not enabled. The CLI's ability to submit through browser tools is not yet
verified against a real employer. Re-run install_service.py to deploy the new modules and database.

## Quiet navigation

Tracker filters, pagination, record details, and status changes edit the clicked message.
A page contains up to 10 compact records with buttons rather than 10 separate messages.
Status, help, and demo reuse a dashboard message tracked in .ui.json.
Inline navigation buttons do not create user command messages.
Deleted/uneditable panels fall back to a new panel; unchanged edits are ignored.
Question prompts, final reports, and requested CSV files remain separate messages.
Old chat messages are not automatically deleted. Re-run install_service.py to deploy ui.py.

Explicit typed/reply-keyboard commands open a fresh panel at the bottom of the chat. Inline buttons edit the clicked panel only. This avoids silently updating an old off-screen message.

## Local callback data

Sent cards are read from SQLite snapshots, not hydrated from Documents on button clicks. Questions, answers, worker results, and candidate rules live in the local runtime exchange/ directory. Morning search still imports new card JSON from work/telegram-jobs. Tracker menus query SQLite only. Company exclusions are runtime company-blocklist.json. CLI writes only exchange/ via --add-dir; Telegram credentials remain outside that directory.

## Persistent vacancy inbox

Vacancies reply-keyboard button or /vacancies opens all saved, not-yet-decided jobs.
The main inline panel also has a Vacancies button, so users can return after Status or Help.
Each saved record opens with Apply / Skip / Details and Back to list.
All records and skipped jobs remain available separately. The scheduled batch is one compact
list of up to 10 jobs with record buttons, rather than 10 separate messages.
A click approving a job removes it from the undecided inbox, not from the database.
Re-run install_service.py to install this UI and refresh Telegram commands/keyboard.

## Responsive UI and card layout

The main thread receives and processes Telegram commands only. A daemon background thread
checks report files, new job cards, questions and CLI work every 5 seconds. Cloud file hydration
or report delivery cannot block command polling. Popup acknowledgements are sent asynchronously;
actual screen edits do not wait for them. Network timeouts: callback ack 2s, screen calls 8s.
Logs contain per-operation elapsed_ms and UI handled_ms, with no tokens or message contents.
A startup record includes the active PID and build=fast-ui-1.

Question mappings are separate from command offsets in .question-state.json; the installer
migrates existing mappings. Review and panel state writes merge under locks to preserve concurrent
user decisions. SQLite Store initialization is cached; connections are still closed after each query.

Vacancies show six short sections: compensation/contract, location, stack/level, responsibilities,
match and caveats. Further description remains behind Details and the original source link.
Deploy by running install_service.py; Telegram network latency is not a guaranteed response time.

## Current menu (version 6)

Example/demo commands and buttons have been removed. Status, Vacancies, My applications,
Help and Stop remain. Old demo inline buttons open Help without performing any application.
Vacancies contains only discovered and skipped jobs; My applications contains approved,
processing, waiting-for-owner, submitted and later outcomes. Their lists and exports do not overlap.
Submitted means waiting for employer response; waiting means a question needs the owner's reply.
Existing interview records remain under My applications. Reinstall to refresh the Telegram keyboard.

## Observed application progress

Worker starts Codex with --json and stores only event type, timestamps and process metadata
in local exchange/progress. Full stdout/tool arguments are not copied into status cards.
A heartbeat is refreshed every 10 seconds while the process is alive; this is not proof that
a form is being filled. No signal for 90 seconds is displayed as uncertain/interrupted, not success.
The background bot updates one progress panel per job approximately every 30 seconds or on a phase
change, and the owner can use Refresh status or Processing status inside an application record.
CLI start, working/tool activity, result validation, waiting, confirmation and errors are distinct.
Final submission still requires site evidence. A 30-minute timeout kills only the managed CLI
process group and requires review, without automatic resubmission. Private diagnostic stderr logs
remain in exchange/progress and are not sent to Telegram. The installer backfills completed results.

Refresh status now acknowledges unchanged final outcomes explicitly, with an alert for needs_review. Already delivered reports are skipped before digest checks; a changed partial report is quarantined without aborting all background tasks. Browser-host availability is a separate executor dependency; restarting Telegram cannot supply a browser connection to a standalone Codex CLI.

## Simplified menu version 7

Two user-facing sections: Needs my action (found, approved, processing, waiting, needs_review)
and My applications (submitted, interview, rejected, offer). Skipped items are excluded from
both and remain stored in SQLite. My applications opens its list immediately, with only All,
Rejected and CSV controls. Old New/Skipped callback buttons redirect to the action list.
Waiting records can resend an unanswered field prompt with ForceReply and retain scoped mapping.
Browser-host failures belong in Needs my action, never among sent applications.
Website access through this desktop chat is distinct from a standalone background Codex executor.

## Telegram client diagnostics (menu 8)

Every approval creates a unique attempt ID and queue filename. Final notifications are keyed
by job, attempt and start/finish timestamps, not a reusable daily report filename. The worker
stores structured outcomes; the main polling loop delivers fresh final notifications independently
of background file discovery. A start notification and continuing-work notices every 2 minutes
are sent while an active executor heartbeat is fresh. A queue with no launch after 60 seconds
or an executor heartbeat older than 90 seconds generates an alert, without automatic resubmission.

Logs button or /logs shows local bot health, current background stage, recent sanitized errors,
latest run timestamps and known outcome. Background stages are isolated so one exception does
not cancel all later stages. Repeated errors in one incident are deduplicated.
If the laptop itself is asleep, offline, or the entire bot is stopped, it cannot send an alert;
that needs an external monitor. Install once to enable these new callbacks in the running process.

## Standalone background browser

The application worker uses Microsoft @playwright/mcp 0.0.84 with a separate headless, isolated
Chrome session and browser sandboxing enabled. Personal Chrome profiles and desktop-session
access tokens are not reused. The server's workspace is exchange/, where candidate.pdf is staged.
Desktop CUA/node browser hosts are disabled only for these worker invocations. Codex uses its
standard --approve-for-me review mode (which implies workspace-write); it is not combined with
--sandbox because this CLI version rejects that flag combination. No approval bypass flag is used.

A browser_preflight queue item is strictly read-only: navigate to the public job, open Application,
read labels, report visibility of Submit, and close the browser. It does not fill or upload anything.
It is run by the actual launchd-backed worker to avoid a false positive from the desktop chat.
On 2026-11-02, two standalone read-only tests succeeded on Sensor Tower's application form.
That verifies browser connectivity and form discovery, not a successful employer submission.
The installer retains the pinned tool dependency and copies the worker adapter for future updates.

## Cancellation and quiet journal (menu 9)

Cancel application is available on selected job/progress cards and question cards. A persistent
exchange/cancellations marker revokes future continuation, closes questions, marks queued items
cancelled, and causes the running managed CLI process group to stop on its next monitor tick.
Cancelled questions/replies cannot requeue an application. The worker checks cancellation before
starting and before committing a result. Already confirmed submissions cannot be withdrawn locally;
if a confirmation races with cancellation it is recorded truthfully as submitted.

Phase notifications now update one journal panel per job with timestamped transitions; no separate
started/running/completed message is sent for every phase. Explicit field questions remain interactive.
Previous chat history is retained. Install once to register cancellation callbacks in the live bot.
Sensor Tower was cancelled before any fields were filled or CV uploaded. Required GitHub profile
or repository links are excluded by the scheduled search; optional GitHub fields remain blank.
