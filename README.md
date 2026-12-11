# Telegram Job Signal

**A self-hosted Telegram bot that turns multiple job sources into a personal, actionable job feed.**

[![Tests](https://github.com/l1ghbe/telegram-job-signal/actions/workflows/tests.yml/badge.svg)](https://github.com/l1ghbe/telegram-job-signal/actions/workflows/tests.yml)
![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B-3776AB?logo=python&logoColor=white)
![Docker Compose](https://img.shields.io/badge/Deployment-Docker_Compose-2496ED?logo=docker&logoColor=white)

Search by role, location, contract and salary. Receive matching vacancies in Telegram, keep track of what you have viewed, and record application decisions without a spreadsheet.

This project grew from a personal job-search tool into a multi-user application. Its engineering focus is reliable collection, explicit handling of incomplete data, private user state, and an interface that supports the next action.

[Features](#what-it-does) · [Architecture](#how-it-works) · [Quick start](#quick-start) · [Engineering](#engineering-decisions) · [Tests](#tests) · [Limitations](#current-scope)

## What it does

| Capability | User experience |
| --- | --- |
| **Personal search profiles** | Set job titles, seniority, technologies, languages, contracts, remote/hybrid/onsite preferences, countries and cities. Different users can search for different professions. |
| **Manual and automatic discovery** | Request a search with `/search`, or enable scheduled delivery. Manual search also works while a personal subscription is paused. |
| **Salary-aware matching** | Filter ranges by currency, period and contract type. Choose whether to include jobs with missing or incomparable salary information. |
| **A manageable inbox** | Browse collections in one editable message, open unseen vacancies, and mark jobs as applied or declined. Previously delivered jobs are not sent again as new. |
| **Flexible delivery** | Set a timezone and a delivery window, including overnight intervals, or receive jobs around the clock. |
| **Editable exclusions** | Add excluded words or companies, remove individual entries, or clear the list with confirmation. |
| **Personal CV storage** | Upload and retrieve a PDF or DOCX up to 200 KB through your own profile. |
| **Operational visibility** | Administrators can inspect source coverage, service health, errors and a filtered technical event journal. |

**Sources:** configured employer boards on Greenhouse, Ashby and SmartRecruiters, plus public listings from No Fluff Jobs, Just Join IT and RocketJobs. RocketJobs extends coverage beyond software development to business, HR and learning & development roles.

The bot sends job links and tracks decisions. Applying remains a user action.

## How it works

```mermaid
flowchart TD
    Sources[Employer ATS boards and job portals] --> Discovery[Collect and normalize public listings]
    Discovery --> Cache[Shared public-source cache]
    Cache --> Match[Match each user's search preferences]
    Match --> Inbox[Per-user inbox and delivery deduplication]
    Inbox --> Schedule[Check subscription and delivery window]
    Schedule --> Telegram[Telegram collections and vacancy cards]
    Telegram --> Decisions[Viewed, applied or declined]
    Decisions --> Inbox
    User[Telegram user] --> Settings[Private profile and search requests]
    Settings --> Match
    Operations[Technical events and failures] --> Journal[Separate operational SQLite journal]
    Journal --> Admin[Admin-only diagnostics and reports]
```

Public source responses can be shared across searches. Profiles, inboxes, decisions, collections and CV references belong to individual Telegram user IDs. The background worker collects listings, stores matches and delivers them when the user's schedule permits. A manual request explicitly allows immediate delivery outside that window.

An optional morning web-search workflow hands results to a local queue. It is separate from the self-hosted collector and is not required to run the bot.

## Quick start

Create a bot through Telegram's **@BotFather**, then clone the project:

```sh
git clone https://github.com/l1ghbe/telegram-job-signal.git
cd telegram-job-signal
cp .env.example .env
```

Edit `.env` locally:

```dotenv
TELEGRAM_BOT_TOKEN=your-bot-token
TELEGRAM_ADMIN_ID=your-numeric-telegram-user-id
```

The admin ID is optional for startup, but is needed to assign an administrator on a fresh deployment. Use a numeric user ID, not a username. Keep `.env` out of version control.

```sh
docker compose up -d --build
```

The container runs as a non-root user and persists application data in the `user-data` Docker volume. It includes a heartbeat-based health check and a restart policy.

### Find your first jobs

1. Open your bot and send `/start`.
2. Open **Search settings**, enter the job titles you want, and choose your filters.
3. Use **Find jobs** or `/search` to request your first search.
4. Enable automatic delivery and set delivery hours if you want ongoing notifications.

New profiles start with automatic delivery paused. The current Telegram interface is in Russian; these commands work independently of button labels:

| Command | Purpose |
| --- | --- |
| `/search` | Request a search using your own profile |
| `/settings` | Edit filters, delivery hours and CV |
| `/vacancies` | Open saved vacancies |
| `/more` | Open vacancies you have not viewed |
| `/pause` | Pause your automatic delivery |
| `/cancel` | Cancel a settings input |
| `/help` | Show help and refresh the menu |

Run only one long-polling process per bot token. For delivery while your laptop is asleep or switched off, run the container on an always-on server.

<details>
<summary>Run locally without Docker</summary>

Requires Python 3.9 or later. Set `TELEGRAM_BOT_TOKEN` and, optionally, `TELEGRAM_ADMIN_ID` in your shell environment. The local process does not automatically load `.env`.

```sh
python3 -m pip install -r requirements-runtime.txt
python3 outputs/telegram-jobs-bot/product.py run --data-dir ./users-state
```

The runtime uses Python's standard library for HTTP, SQLite, concurrency and scheduling; `tzdata` supplies timezone data where the operating system does not provide it. PDF generation has separate optional dependencies in `requirements-documents.txt`.

</details>

## Engineering decisions

**User isolation at storage and delivery boundaries.** Authentication uses the sender's numeric Telegram ID in a matching private chat. Each account has its own inbox database and private state directory. Callback handling and outgoing messages validate the recipient; profile revisions are checked again before publication to avoid sending results prepared for outdated settings. See [profiles](outputs/telegram-jobs-bot/profiles.py) and [isolation tests](outputs/telegram-jobs-bot/test_user_isolation.py).

**Deduplication follows delivery, not discovery alone.** Finding a listing, showing it and recording a decision are distinct events. A listing is not discarded merely because a collector has encountered it before. See [inbox and delivery state](outputs/telegram-jobs-bot/digest.py).

**Uncertainty stays visible.** Missing salary, unknown publication dates and cross-border remote eligibility are not replaced with guesses. Currency conversion and assumed working hours are avoided. A partial source failure is reported as an incomplete search, rather than as evidence that no jobs exist. See [matching rules](outputs/telegram-jobs-bot/search_match.py).

**Background work survives ordinary interruptions.** Manual requests are persisted per account, repeat clicks are coalesced, and failed result notifications can be retried without collecting sources again. Shared public caching and bounded concurrent source requests reduce repeated network work. See [runtime orchestration](outputs/telegram-jobs-bot/product.py) and [discovery](outputs/telegram-jobs-bot/discovery.py).

**Diagnostics use an allowlist of fields.** The separate SQLite journal records action types, outcomes, timings, error classes and correlation IDs. It excludes message bodies, CV contents, search values, tokens, request URLs and exception messages. Ordinary events are retained for 14 days and errors for 30 days, subject to a storage cap. Repeated incidents are grouped; journal failures do not interrupt normal bot navigation. See [event journal](outputs/telegram-jobs-bot/event_log.py) and [privacy tests](outputs/telegram-jobs-bot/test_event_log.py).

**Administration uses roles, not mutable usernames.** Status, global controls and log exports are checked in both menus and handlers. A user's pause only affects their own subscription. Feature announcements are not broadcast automatically.

## Tests

The suite currently contains **203 tests**, covering profile isolation, forged callbacks, matching, delivery deduplication, CV upload limits, source fixtures, manual requests, notification retries, timezone boundaries and operational log privacy.

```sh
python3 -m unittest discover -s outputs/telegram-jobs-bot -q
```

Tests run on pushes and pull requests in [GitHub Actions](https://github.com/l1ghbe/telegram-job-signal/actions/workflows/tests.yml), using Python 3.11 on Ubuntu. The unit suite uses temporary state and mocks; it does not require a live Telegram token.

## Current scope

- **An evolving multi-user product.** Profiles are processed sequentially by one background worker. Discovery normally runs on a five-minute cadence, but source latency and queued users can extend it. Public responses may be cached for up to five minutes; this is not an instant, market-wide feed.
- **Defined source coverage.** LinkedIn and Pracuj.pl are not connected. Matching supports arbitrary role titles, but available jobs depend on configured employers and portals, with bounded pagination and detail checks.
- **CV assistance is a limited integration.** The original owner's workflow includes tailored CVs, cover letters, short motivation drafts and a local CV-to-job keyword coverage indicator. General CV parsing and generation for newly registered users are not yet connected. Keyword coverage is not an employer's ATS score or a hiring probability.
- **Private within the bot, accessible to the operator.** User data is separated between accounts, but the server operator can access server-side storage. CV storage keeps Telegram file references; it does not provide end-to-end encryption.
- **A mixed-generation codebase.** The multi-user entry point is `product.py`. Legacy personal-mode scripts and a runtime snapshot remain for recovery; some document-generation paths still depend on the original environment.

## Explore the code

| Area | Entry point |
| --- | --- |
| Multi-user runtime, search queue and delivery | [`product.py`](outputs/telegram-jobs-bot/product.py) |
| Profiles, preferences and validation | [`profiles.py`](outputs/telegram-jobs-bot/profiles.py) |
| Telegram settings conversation | [`search_settings.py`](outputs/telegram-jobs-bot/search_settings.py) |
| Source collection and normalization | [`discovery.py`](outputs/telegram-jobs-bot/discovery.py), [`portals.py`](outputs/telegram-jobs-bot/portals.py) |
| Matching and eligibility caveats | [`search_match.py`](outputs/telegram-jobs-bot/search_match.py) |
| Inbox, collections and card navigation | [`digest.py`](outputs/telegram-jobs-bot/digest.py), [`browsing.py`](outputs/telegram-jobs-bot/browsing.py) |
| Admin event journal and report UI | [`event_log.py`](outputs/telegram-jobs-bot/event_log.py), [`log_view.py`](outputs/telegram-jobs-bot/log_view.py) |

For detailed settings and migration notes, see the [operations guide](docs/USER-SETTINGS.md) (Russian). The original code baseline is tagged `baseline-2026-12-10`; [recovery instructions](docs/RESTORE.md) (Russian) explain its limits. A code rollback does not roll back a live database or Telegram messages.
