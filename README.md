# Training feedback

A self-hosted application that collects anonymous feedback for training
events. Administrators build questionnaires, publish events, and share a
public link or QR code. Participants answer on their phones without an
account. Administrators then look at charts, statistics, and written
feedback, and export the data.

It is a FastAPI + Jinja2 + SQLite application that runs as one container,
next to an Nginx container, with one persistent volume. No other
infrastructure is needed.

## Contents

- [Features](#features)
- [Architecture](#architecture)
- [Local development](#local-development)
- [Dependencies](#dependencies)
- [Database migrations](#database-migrations)
- [Administrator accounts](#administrator-accounts)
- [Docker Compose deployment](#docker-compose-deployment)
- [Automatic deployment](#automatic-deployment-on-every-push-to-main)
- [Nginx and HTTPS](#nginx-and-https)
- [Behind an existing reverse proxy](#behind-an-existing-reverse-proxy)
- [SMTP and email notifications](#smtp-and-email-notifications)
- [Internationalization](#internationalization)
- [Running tests](#running-tests)
- [Backups and restoration](#backups-and-restoration)
- [Updating the application](#updating-the-application)
- [Privacy considerations](#privacy-considerations)
- [Known limitations](#known-limitations)

## Features

- Administrator accounts (Argon2id password hashes, server-side sessions,
  login rate limiting, CSRF protection on every form).
- A question library and reusable questionnaire templates. Question types:
  rating scale, bipolar scale, single choice, multiple choice, free text,
  rating matrix, plus section headings and information blocks.
- Training events with a lifecycle: draft, published, closed (and reopened).
  Publishing creates a permanent, unguessable public URL.
- QR code for the public link, shown and downloadable (generated locally).
- A mobile-friendly public feedback form, no registration.
- Analytics per event: response statistics, rating distributions, choice
  charts, matrices, and written feedback.
- CSV and JSON export of an event’s feedback (with protection against CSV
  formula injection).
- Optional, batched email notifications with global defaults and
  per-event overrides, and a test email in the settings page.
- German and English interface; the browser language is respected.
- All frontend assets are served locally. No trackers, no external services.

## Architecture

### Overview

```text
browser -> (host reverse proxy, TLS) -> nginx container -> app container (Uvicorn, one worker)
                                                              |
                                                              +-> SQLite file on the volume `data`
```

The `app` container runs FastAPI with server-rendered Jinja2 pages. The
`nginx` container adds rate limits, security headers, and an anonymized
access log. See [compose.yaml](compose.yaml).

### Modules

| Path | Purpose |
| --- | --- |
| `app/main.py` | `create_app()`: lifespan (migration check, notification scheduler), middleware, routers |
| `app/config.py` | Settings from environment variables, validated at startup |
| `app/database.py` | SQLite engine (WAL, foreign keys, busy timeout), `write_transaction()` |
| `app/models/`, `app/schemas/` | SQLAlchemy models; Pydantic schemas for questionnaires and answers |
| `app/routers/` | HTTP routes, one module per area (admin, public, ...) |
| `app/services/` | Business logic: authentication, events, submissions, analytics-related code, exports, notifications, email, localization |
| `app/security.py`, `app/logging_setup.py` | Security headers, body limit, rate limit; log filtering |
| `app/templates/`, `app/static/`, `app/locales/` | Templates, assets, gettext catalogs |
| `app/cli.py` | Command-line interface (`training-feedback`) |
| `migrations/` | Alembic migrations |
| `ops/` | Deployment, backup, restore scripts and Nginx configuration |
| `tests/` | pytest suite |

[AGENTS.md](AGENTS.md) documents the modules and conventions in detail.

### Request flow

1. A request reaches Nginx, which applies rate limits and forwards it to
   the app.
2. Middleware sets security headers, limits the body size, and rate limits
   public pages (`/e/...`). The client address is derived with
   `TRUSTED_PROXY_COUNT`.
3. A router handles the request. Admin routes require a session
   (`AdminDep`) and a CSRF token. Plain `def` handlers run in FastAPI’s
   thread pool with the synchronous SQLAlchemy API.
4. Changes happen inside `write_transaction()`, which starts with
   `BEGIN IMMEDIATE`. Checking an event’s status and storing a submission
   are therefore atomic against a concurrent close.
5. Forms use Post/Redirect/Get.

### Key decisions

**Why SQLite is enough.** The workload is small: a few administrators and
bursts of participants (for example 100 people submitting after a class).
A submission is one short write. With WAL mode, a busy timeout, short write
transactions, and no network I/O inside them, SQLite handles this easily. It
also keeps the deployment simple: one file, backed up with SQLite’s backup
API.

**Why one Uvicorn worker.** The rate limiters and the notification
scheduler keep state in memory and assume a single process. A second worker
would double the limits and run two schedulers. One worker is enough for the
workload above. The Dockerfile starts Uvicorn with `--workers 1`.

**Immutable questionnaire snapshot.** Questions and questionnaires are edited
in the library and templates. When an event is published, its draft is copied
into a self-contained snapshot (`published_questionnaire`): all texts,
options, scales, element ids, and question keys and versions. Submissions
are validated and evaluated only against this snapshot, so later changes to
templates never affect published events. Database triggers enforce it: the
snapshot and the public token cannot change once set, and the
`published_questions` rows are immutable. Changing a library question’s
meaning or scale creates a new version, because answers of different
versions are not directly comparable. Only metadata (title, dates, and so on)
stays editable.

**Satisfaction scales versus bipolar scales.** On a rating scale, a higher
number is better, so averages and an optional overall satisfaction metric
make sense. On a bipolar scale the desired answer is the midpoint (for
example “much too slow” to “much too fast”, with “just right” in the
middle). Analytics therefore show the distribution and the share of the
midpoint, and never treat the highest value as the best one. An overall
satisfaction score is shown only for a question explicitly marked as the
overall satisfaction question; unrelated questions are never averaged.

**Notification guarantees.** Notifications are batched per event, persisted
in SQLite, and survive restarts. A batch is marked delivered only after the
SMTP server accepted the message. Failures are retried with a backoff.
SMTP has no exactly-once guarantee: see
[SMTP and email notifications](#smtp-and-email-notifications).

**Duplicate-prevention limits.** See [Known limitations](#known-limitations).

## Local development

### Environment

The development environment is a Nix flake. With
[direnv](https://direnv.net/) it activates automatically; otherwise run
`nix develop`. The shell provides Python, uv, just, and the other tools.

[git-hooks.nix](https://github.com/cachix/git-hooks.nix) installs pre-commit
hooks (ruff on Python) that run on `git commit`. They are defined in
`flake.nix`. `.pre-commit-config.yaml` is generated: do not edit or commit it.

```sh
nix develop            # or let direnv do it
just init-dev          # install dependencies, create .env, apply migrations
just run               # run on http://localhost:8080 with hot reload
```

`just init-dev` creates `.env` from [.env.example](.env.example) with a new
session secret. Every setting is documented in that file.

### `just` recipes

| Recipe | What it does |
| --- | --- |
| `just` | List all recipes |
| `just init-dev` | Install dependencies, create `.env`, apply migrations |
| `just run` | Apply migrations, run the app with hot reload (port 8080) |
| `just up` / `just down` | Build and start / stop the Docker Compose stack locally (database volume is kept) |
| `just check` | Ruff format and lint check, Pyright (no changes) |
| `just fix` | Same, with automatic fixes |
| `just test` | Test suite with branch coverage |
| `just migrate` | Apply database migrations |
| `just migration "<message>"` | Create an autogenerated migration (review it) |
| `just i18n-extract` | Extract texts into `app/locales/messages.pot` |
| `just i18n-update` | Update the `de` and `en` catalogs |
| `just i18n-check` | Fail if catalogs miss texts or German translations |
| `just nginx-check` | Check the Nginx configuration with `nginx -t` (needs Docker) |
| `just smoke` | Smoke test of the real Docker stack (app + Nginx) over HTTP, in its own Compose project on port 18080 (`SMOKE_PORT`); needs Docker |
| `just init-ci` | Install locked dependencies in CI |

## Dependencies

Python 3.13 and [uv](https://docs.astral.sh/uv/). Dependencies are declared
in [pyproject.toml](pyproject.toml) and locked in `uv.lock`.

```sh
uv sync --dev          # install runtime and development dependencies
uv add <package>       # add a runtime dependency
uv add --dev <package> # add a development dependency
```

`just init-dev` runs `uv sync --dev` for you. Dependabot updates
dependencies quarterly. The production image installs only the locked
runtime dependencies (see [Dockerfile](Dockerfile)).

## Database migrations

Schema changes use Alembic only (never `create_all()`). The app refuses to
start when the database is not migrated.

```sh
just migrate                       # alembic upgrade head
just migration "add a column"      # create and then review a migration
```

Migrations run in one transaction with foreign keys off, and a foreign key
check must pass before the commit. The database triggers that protect
published data need special handling when a table is rebuilt: read the
“Migrations” notes in [AGENTS.md](AGENTS.md) before writing one. In
production, the deployment applies migrations automatically after a backup.

## Administrator accounts

There are no default credentials. Passwords are never command-line
arguments: the commands ask for the password twice. With `--password-stdin`
they read it from the first line of standard input instead.

Locally:

```sh
uv run training-feedback create-admin <username> [--language de]
uv run training-feedback reset-password <username>
```

In Docker Compose (on the server, in the deployment directory, with
`IMAGE_TAG` set to the deployed commit, see
[ops/deployment-setup.md](ops/deployment-setup.md#create-the-first-administrator)):

```sh
export IMAGE_TAG="$(git rev-parse HEAD)"
docker compose run --rm app training-feedback create-admin <username> --language de
docker compose run --rm app training-feedback reset-password <username>
```

Resetting a password ends all sessions of that administrator. Usernames are
case-insensitive. Then sign in at `/admin`.

## Docker Compose deployment

[compose.yaml](compose.yaml) defines exactly two services: `app` (image
`ghcr.io/mgerhold/feedback`, Uvicorn on port 8080 inside the network, not
published) and `nginx` (published on `NGINX_BIND_ADDRESS:NGINX_PORT`,
default `127.0.0.1:8080`). The SQLite database is on the named volume
`data`.

Locally, build and start everything with `just up` (uses
[compose.dev.yaml](compose.dev.yaml)); stop with `just down`.

On a server, configure `.env` (at least `PUBLIC_BASE_URL` and
`SESSION_SECRET`), then:

```sh
export IMAGE_TAG="$(git rev-parse HEAD)"
docker compose run --rm app alembic upgrade head
docker compose up --detach --wait --remove-orphans
```

The full server setup is in [ops/deployment-setup.md](ops/deployment-setup.md).
Both services have health checks (`/healthz`).

## Automatic deployment on every push to main

Every push to `main` is checked, built into an image tagged with the commit
SHA, pushed to GHCR, and deployed over SSH to exactly that commit. The
server runs a fixed, restricted script that takes a backup, runs the
migrations, and starts the stack. The database is never reset; at startup
only missing built-in templates are added and nothing is overwritten.
Markdown-only pushes do not deploy.

A first job checks that the deploy secrets exist. Until the server is set up
and the secrets are configured, all other jobs are skipped, so pushes stay
green. Pull requests are checked by `ci.yml` in any case.

See [ops/deployment-setup.md](ops/deployment-setup.md) for the one-time
setup, the first deployment, and rolling back. The workflows are in
[.github/workflows/](.github/workflows/).

## Nginx and HTTPS

The bundled Nginx never obtains certificates itself. Either terminate TLS at
a reverse proxy on the host (default) or let the bundled Nginx do it with a
certificate you obtain, for example with certbot. Set `PUBLIC_BASE_URL` to
the `https://` address: cookies then get the `Secure` flag and the app sends
HSTS. Details, rate limits, log anonymization, and both options are in
[ops/nginx/README.md](ops/nginx/README.md).

## Behind an existing reverse proxy

With a proxy on the host in front of the bundled Nginx, the client address
passes two proxies: set `TRUSTED_PROXY_COUNT=2` (the default in
`compose.yaml`). With only the bundled Nginx, use `1`. Without it, using
your own proxy alone, start only the `app` service, publish its port on the
loopback interface, and set `TRUSTED_PROXY_COUNT=1`. A value that is too
high lets clients choose the address that rate limits count. See
[ops/nginx/README.md](ops/nginx/README.md#without-the-bundled-nginx) for the
requirements for your proxy.

## SMTP and email notifications

Email is optional. Without `SMTP_HOST`, nothing is batched and no scheduler
runs. Configure these in `.env` (see [.env.example](.env.example)):

| Variable | Meaning |
| --- | --- |
| `SMTP_HOST`, `SMTP_PORT` | Server; port defaults to 587 (starttls), 465 (tls), 25 (none) |
| `SMTP_ENCRYPTION` | `starttls` (default), `tls`, or `none` |
| `SMTP_USERNAME`, `SMTP_PASSWORD` | Set both or neither |
| `SMTP_FROM` | Sender address, required with `SMTP_HOST` |
| `NOTIFICATION_RECIPIENTS` | Default recipients, comma-separated |
| `NOTIFICATION_INTERVAL_MINUTES` | Default batching window (120) |
| `NOTIFICATION_POLL_SECONDS` | How often due batches are checked (30) |

Administrators can change the defaults on the settings page, send a test
email there, and override enabled state, interval, and recipients per event.
A per-event value wins over the settings page, which wins over `.env`.

### Batching behavior

Batching uses a fixed window per event. The first submission opens a window
whose deadline is the submission time plus the interval. Later submissions
before the deadline join it, and never move the deadline. At the deadline
(plus up to the poll interval), one email is sent. A submission after the
deadline opens a new window. Example with 120 minutes: submissions at 14:00,
14:15, 14:30, and 15:15 produce one email at about 16:00.

Emails contain the event title, new and total submission counts, the
response rate if the expected participant count is set, and the link to the
protected analytics page. They never contain answers or comments.

### Delivery guarantees and limits

- State is stored in SQLite, so pending batches survive restarts. Submitting
  never waits for email, and no database transaction is open during SMTP.
- A batch is marked delivered only after the SMTP server accepted it.
- Failures are retried after 1, 5, and 15 minutes, then every 60 minutes.
- Delivery is at least once, not exactly once: if the app crashes after the
  server accepted a message but before it was recorded, the message is sent
  again (with the same `Message-ID`). Mail servers may also deliver or
  drop messages after accepting them.
- A batch is skipped if notifications became inactive for the event (turned off, no recipients, or SMTP removed).
- On shutdown, a running delivery gets 5 seconds before it is cancelled.

## Internationalization

The interface is available in German and English. The language is chosen
from the `language` cookie, then the browser’s `Accept-Language`, then
`DEFAULT_LANGUAGE`. Administrator-created content (questions, titles) holds
both languages.

Mark texts with `_()` in Python and `_()` or `{% trans %}` in templates. Then:

```sh
just i18n-update       # extract texts, update app/locales/{de,en}
# translate the new entries in the .po files
just i18n-check        # fails if texts or German translations are missing
```

Only the `.po` files are committed. There are no compiled `.mo` files; the
catalogs are compiled in memory. Missing texts fall back to English.

## Running tests

```sh
just test              # pytest with branch coverage
just check             # format, lint, Pyright strict
just i18n-check        # translation completeness
```

Tests use a fresh copy of a migrated database and a manual clock, and never
read `.env`. CI runs `just check` and `just test` on every pull request.

## Backups and restoration

The database is one SQLite file in WAL mode. Never copy `feedback.db` while
the app runs: recent changes may still be in the WAL file. Use the backup
command, which uses SQLite’s backup API:

```sh
uv run training-feedback backup <path>
```

On a server, `ops/backup.sh` runs daily (systemd timer) and before every
deployment. It creates a verified, checksummed `.tar.zst` archive, removes
archives older than `BACKUP_KEEP_DAYS` (14), and can copy them off-site with
rclone. `ops/restore.sh` replaces the live database from an archive (it
requires `--yes-replace-the-database`), makes a safety backup first, and
migrates an older backup to the current schema:

```sh
ops/restore.sh --deploy-dir /opt/feedback --archive <file> \
  --yes-replace-the-database
```

See
[ops/backup-restore.md](ops/backup-restore.md) for installation, settings,
and the restore procedure.

## Updating the application

On a server with automatic deployment, merge a pull request into `main`: the
new version is deployed with a backup and migrations. Without it, set
`IMAGE_TAG` to the new image tag and run the commands from
[Docker Compose deployment](#docker-compose-deployment): migrations first,
then `docker compose up --detach --wait`. Take a backup before updating. To
go back, see “Rolling back” in
[ops/deployment-setup.md](ops/deployment-setup.md#rolling-back).

## Privacy considerations

- No participant accounts or email addresses are collected; the built-in questionnaires only ask for a name as an optional question that can stay empty.
- Stored with a submission: the answers, the event, the submission time, and
  a random submission id from the browser. Not stored: IP address, user
  agent, or the public token.
- Application logs do not contain client addresses, user agents, or public
  tokens. The client address is kept in memory only, for rate limiting.
  Short-lived technical Nginx error logs may contain the client address and
  request line when the app is unavailable.
- No analytics, trackers, third-party cookies, or external frontend
  services. Cookies: language, CSRF, flash messages, and for
  administrators the session and `login_device` (180 days, login
  protection). Local storage: the submission id per event
  and the color theme.
- Public pages send `X-Robots-Tag` and `no-store`.
- Anonymity is not guaranteed: participants can write identifying details
  into free text, and answers in small groups can point to a person.
- Emails never contain answers.
- Administrators can permanently delete an event with all its feedback after
  confirmation.
- The page `/privacy` describes this behavior. Set `PRIVACY_TEXT_FILE_EN` and
  `PRIVACY_TEXT_FILE_DE` to show your own text instead (see
  [.env.example](.env.example)).

## Known limitations

- **Duplicate prevention is best effort.** A random submission id in local
  storage and a unique `(event, submission id)` database constraint prevent
  accidental duplicates: reloads, double clicks, and network retries are
  handled idempotently. They cannot stop deliberate repeat submissions from
  other browsers or devices, private windows, or cleared browser storage.
  There is no fingerprinting and no authentication of participants. The
  notice “You have already given feedback” has a “Submit another response”
  button for shared devices (for example several people using one tablet): it
  clears the stored state of that event in the browser and starts a new
  submission, so the mechanism is deliberately easy to bypass.
- No editing of submitted feedback.
- Single instance: one Uvicorn worker and one SQLite file. Rate limits are in
  memory and reset on restart. The app is not designed for horizontal
  scaling.
- Email is at least once, not exactly once (see above).
- Participant anonymity cannot be guaranteed (see above).
- The login rate limit and public rate limits depend on a correct
  `TRUSTED_PROXY_COUNT`.
