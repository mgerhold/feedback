# Implement a self-hosted training feedback application

## 1. Objective

Build a complete, production-ready, self-hosted web application for collecting and evaluating anonymous feedback from training participants.

Administrators should be able to create reusable feedback questionnaires, organize training events, distribute feedback forms through public links and QR codes, and evaluate submitted feedback using charts and qualitative analysis.

Participants must be able to provide feedback without creating an account or logging in.

Prioritize:

- Simplicity
- Maintainability
- Self-hostability
- Minimal infrastructure
- Data privacy
- Excellent mobile usability
- A clean and professional user experience

Avoid unnecessary abstractions, dependencies, infrastructure and architectural complexity. Prefer conventional, well-understood solutions over sophisticated architectures.

## 2. Technology stack

Use the following technology stack:

- **Python** as the application language
- **FastAPI** as the web framework
- **Jinja2** for server-side HTML rendering
- **Vanilla JavaScript** for client-side interactivity
- **CSS** for styling
- **Chart.js** for data visualization
- **SQLite** as the database
- **SQLAlchemy 2** for database access, using modern typed models
- **Alembic** for database migrations
- **gettext and Babel** for internationalization
- **SMTP** for email delivery
- **Nginx** as the reverse proxy
- **Docker Compose** for deployment
- **uv** for Python dependency and project management
- **pytest** with **pytest-cov** for automated testing and coverage
- **Ruff** for linting and formatting
- **Pyright** in strict mode for static type checking
- **poethepoet** for the Python task runner (`check`, `fix`, `test`, `run`)
- **just** as the top-level command runner
- **Nix flake** with **direnv** for the development shell, and **git-hooks.nix** for pre-commit hooks
- **GitHub Actions** for CI and automatic deployment
- **GitHub Container Registry (GHCR)** for the application image

Use Python 3.13 or newer. Use current stable, mutually compatible versions of all dependencies.

Do not introduce:

- A separate frontend application
- A JavaScript framework
- Node.js or a frontend build pipeline
- PostgreSQL or another external database service
- Redis
- Celery
- A message broker
- A separate background worker service
- Microservices

Serve all frontend assets locally. The deployed application must not depend on external CDNs, web fonts, analytics services or other third-party frontend resources.

## 3. Reference projects and conventions

This project must follow the conventions of existing projects by the same author. Before you plan or write any code, read the reference projects below and copy their conventions. Do not invent different settings where a reference project already has an answer.

These reference projects are much larger and more complex than this application. Copy their **conventions and settings**, not their **size**. Take only what fits a single-container FastAPI app with SQLite. If a convention only exists because of something this project does not have, leave it out.

### 3.1 Where to look

| Project | Path | What to use it for |
| --- | --- | --- |
| VocabMate | `/home/coder2k/dev/vocab-mate` | **Primary reference** for Python tooling, code style, CI and deployment. FastAPI backend, uv, Ruff, Pyright, just, Nix. |
| Test Conf Website | `/home/coder2k/dev/test-conf-website` | Second reference for Python tooling. Uses nearly the same Ruff, Pyright and pytest setup. |
| Rust Lifetime Challenges | `/home/coder2k/dev/rust-lifetime-challenges` | Reference for a **simple, single-image** deployment: one container, one environment, SSH forced-command deploy. Not a Python project. |
| Test Conf backups | `/home/coder2k/dev/test-conf-website/ops/scripts/backup_test_conf.sh` | Reference for **backups**. This script backs up the production server of the older `/home/coder2k/dev/website-docker` project (MySQL and uploads). The repositories do not document how it is scheduled. It runs on the host, for example from cron. |

When VocabMate and Test Conf Website differ, follow VocabMate.

### 3.2 Python project settings

Read these files and reuse their settings:

- `vocab-mate/backend/ruff.toml`: Copy the Ruff configuration (line length, preview mode, selected and ignored rules, single-line isort imports, `flake8-implicit-str-concat` settings). Adjust the `per-file-ignores` glob to the test directory of this project, so that tests may still use `assert`, temporary paths and hard-coded test passwords.
- `vocab-mate/backend/pyrightconfig.json` and `test-conf-website/backend/pyrightconfig.json`: Use strict type checking with the same extra `report*` options, including `reportUnnecessaryTypeIgnoreComment`. Exclude the Alembic `versions` directory.
- `vocab-mate/backend/pyproject.toml`: Use the same structure. Use `uv_build` (as in VocabMate) or `hatchling` (as in Test Conf Website) as the build backend, a `dev` dependency group, poethepoet tasks named `check`, `fix`, `test` and `run`, and `[tool.pytest.ini_options]`. Only add dependencies that this project actually needs. Use pytest-asyncio only if the code really is async.
- `vocab-mate/backend/scripts/check.py`: Use the same check script. Without flags it runs `ruff format --check`, `ruff check` and `pyright`. `--fix` applies fixes. `--test` also runs pytest with branch coverage and an HTML coverage report.
- `vocab-mate/backend/.coveragerc`: Use the same coverage settings. Leave out development seed code.
- `vocab-mate/backend/Dockerfile`: Base the image on the official `ghcr.io/astral-sh/uv` Python image, install with `uv sync --frozen --no-dev`, and install the dependencies in their own layer first so Docker can cache them. In addition, run as a non-root user and add a health check.

### 3.3 Development environment

- `vocab-mate/flake.nix` and `.envrc`: Provide a Nix flake dev shell, activated with direnv (`use flake`). It contains `uv`, `just`, `git` and the pre-commit tooling. It does **not** need Node.js or pnpm, because this project has no frontend build.
- Define pre-commit hooks for `ruff format` and `ruff check --fix` in the flake with git-hooks.nix, as in VocabMate. `.pre-commit-config.yaml` is generated, and it must be listed in `.gitignore` and never committed.
- `vocab-mate/justfile`: Provide a `justfile` with the same style of commented recipes, for example `default` (lists the recipes), `up`, `down`, `init-dev`, `run`, `check`, `fix`, `test`, `migrate`, `migration <message>` and `init-ci` (`uv sync --dev --locked --exact`). Leave out the frontend, API client generation, e2e and Postgres recipes.
- `vocab-mate/.gitignore`: Follow its structure.
- `vocab-mate/.github/dependabot.yml`: Add Dependabot with a quarterly schedule for `uv`, `github-actions`, `docker-compose` and `nix`.

### 3.4 Code style and repository guidance

- Read the **Code style** section of `vocab-mate/AGENTS.md` and follow it. For example: uppercase module-level constants, `Final` for locals and attributes that are never re-assigned, `@final` for classes without subclasses, `Optional[T]`, a small hierarchy of domain exception types, trailing commas in split lists and calls, and its docstring rules.
- Read its **Git safety** and **GitHub issue style** sections as well. Section 28.1 explains how they apply to this project.
- Create an `AGENTS.md` for this project in the same style. It lists the common `just` commands and the code style rules.

### 3.5 CI and deployment

- `vocab-mate/.github/workflows/ci.yml` and `vocab-mate/.github/actions/setup/`: Run CI on every pull request. Use the Nix dev shell in CI and call the same `just` recipes that developers use locally (`just check`, `just test`). Do not duplicate the tool commands in the workflow.
- `vocab-mate/.github/workflows/commit-policy.yml`: Add the same check that rejects `fixup!`, `squash!` and `amend!` commits in pull requests.
- `rust-lifetime-challenges/.github/workflows/release-docker.yml`, `rust-lifetime-challenges/ops/deploy.sh` and `rust-lifetime-challenges/ops/deployment-setup.md`: This is the closest model for the deployment of this project (one image, one environment). `vocab-mate/.github/workflows/deploy.yml` and `vocab-mate/ops/deploy.sh` show the same mechanism with database migrations. See section 23 for the details.
- `test-conf-website/ops/scripts/backup_test_conf.sh`: Base the backup script of this project on this one. See section 23.3.

### 3.6 What not to copy

Do not copy any of the following, because this project does not need it:

- The split into `backend/` and `frontend/` directories. This project is one Python project, so `pyproject.toml` lives at the repository root.
- SvelteKit, pnpm, Paraglide, the generated TypeScript API client, and the workflows that validate generated files
- PostgreSQL and testcontainers
- Separate staging and production environments, release-based production deployments
- The observability stack (Loki, Grafana, Alloy), Zitadel, oauth2-proxy
- Playwright end-to-end tests and test sharding
- The Test Conf staging script that wipes and re-seeds the database. A deployment of this project must **never** reset or seed the database.

## 4. Application architecture

Implement the application as a modular monolith.

FastAPI should handle:

- Server-side page rendering
- Authentication and authorization
- Form processing
- Business logic
- Database access
- Analytics
- QR code generation
- Internationalization
- Background notification processing

Use traditional server-rendered HTML pages and forms wherever practical. Introduce JSON endpoints only where client-side interactivity benefits from them.

Use the Post/Redirect/Get pattern where appropriate.

Organize the code into meaningful modules with clear responsibilities, but avoid excessive abstraction, generic repository frameworks or unnecessary architectural layers.

Use strict Python type annotations throughout the project.

## 5. Domain model

Distinguish between the following domain concepts.

### 5.1 Question templates

A question template is a reusable definition of a feedback question.

Question templates should have stable identities so that feedback collected across different training events can eventually be compared.

Provide a predefined collection of useful training-related question templates. Administrators must also be able to create their own templates.

### 5.2 Questionnaire templates

A questionnaire template defines a reusable feedback form consisting of an ordered collection of questions, sections and informational elements.

Administrators must be able to:

- Create questionnaire templates.
- Edit existing questionnaire templates.
- Duplicate questionnaire templates.
- Delete unused questionnaire templates.
- Add questions from the question template library.
- Add custom questions.
- Reorder elements.
- Configure individual questions.
- Preview questionnaires.

Changes to reusable questionnaire templates must never affect questionnaires that have already been published as part of a training event.

### 5.3 Training events

A training event represents a particular training session for which feedback is collected.

Each event should support:

- Internal unique identifier
- Title
- Optional description
- Optional start date
- Optional end date
- Optional customer or organization name
- Optional expected number of participants
- Optional internal notes
- Questionnaire configuration
- Public access token
- Creation timestamp
- Publication timestamp
- Lifecycle status
- Notification configuration

Administrators should be able to create an event from an existing questionnaire template or configure its questionnaire independently.

Allow existing events to be duplicated without copying their feedback submissions or public access tokens.

### 5.4 Feedback submissions

A feedback submission represents one anonymous response to a training event's published questionnaire.

Store:

- Internal unique identifier
- Associated training event
- Submission timestamp
- Client-generated anonymous submission identifier
- Answers to the published questions

Do not require participant names, email addresses or other identifying information.

Do not intentionally persist participant IP addresses, browser fingerprints or user-agent strings.

## 6. Administrator authentication

The administration interface must require authentication using locally managed credentials.

Implement:

- Login page
- Logout functionality
- Secure password hashing using Argon2id
- Session-based authentication
- Secure, HTTP-only session cookies
- Appropriate SameSite cookie settings
- Session expiration
- CSRF protection
- Login rate limiting

Do not provide public account registration.

Provide a documented CLI command for creating an administrator account and resetting administrator passwords.

Supporting one administrator is sufficient initially, although the database schema may support multiple administrator accounts.

Do not implement roles, permissions management, SSO or external identity providers.

Never ship default administrator credentials.

## 7. Feedback questionnaire builder

Implement a user-friendly questionnaire builder using server-rendered HTML and JavaScript.

Support the following building blocks:

### Rating scale

An ordered numeric rating scale with configurable minimum and maximum values.

Examples:

- 1–5 satisfaction scale
- 1–10 recommendation scale

Support descriptive labels for the scale endpoints and, optionally, intermediate values.

### Bipolar scale

A scale where the midpoint represents the desired answer.

Example:

- Much too slow
- Slightly too slow
- Just right
- Slightly too fast
- Much too fast

Do not treat bipolar scales as conventional satisfaction ratings in analytics.

### Single choice

The participant selects exactly one answer from a configurable list of options.

### Multiple choice

The participant selects multiple answers from a configurable list of options.

### Free text

The participant provides a written response.

Support configurable maximum lengths and both short and multiline answers.

### Rating matrix

Multiple related items are evaluated using the same rating scale.

For example, participants could evaluate different training topics, training days or trainers.

Ensure that rating matrices remain usable on small smartphone screens. Do not require horizontal scrolling.

### Section

A visual and semantic grouping of related questions.

Support an optional heading and description.

### Information block

A non-interactive element containing explanatory text or instructions.

### General question configuration

Where applicable, support:

- Question text
- Optional description
- Required or optional answers
- Configurable answer options
- Optional additional comment field
- Optional "Not applicable" answer
- German and English translations
- Stable question identity

Allow questions and sections to be reordered using drag and drop, but provide an accessible alternative using explicit move-up and move-down controls.

Validate all questionnaire configurations on the server.

Keep the builder focused and intuitive. Do not implement arbitrary conditional logic, scripting, branching questionnaires or nested sections.

## 8. Built-in questionnaire content

Ship the application with a collection of bilingual, reusable question templates suitable for professional technical training.

Include questions covering:

- Overall satisfaction
- Training content
- Trainer competence
- Trainer communication
- Clarity of explanations
- Training pace
- Difficulty level
- Balance between theory and practice
- Quality of training materials
- Quality of practical exercises
- Relevance to everyday work
- Achievement of learning objectives
- Confidence in applying the acquired knowledge
- Recommendation of the training
- Particularly useful topics
- Topics requiring more explanation
- Suggestions for improvement
- Additional comments

Provide at least one complete, ready-to-use general training evaluation questionnaire in German and English.

Built-in content must be initialized idempotently and must not overwrite administrator-created or customized content during application updates.

## 9. Event lifecycle

Implement the following event states:

### Draft

- The event and its questionnaire can be edited freely.
- Public feedback submissions are not accepted.
- The administrator can preview the questionnaire.

### Published

- The public feedback form is accessible.
- Participants can submit feedback.
- The published questionnaire is immutable.
- Analytics are available as soon as feedback is submitted.

### Closed

- New feedback submissions are rejected.
- Previously submitted feedback remains accessible.
- The public URL displays a message explaining that feedback is no longer being accepted.
- The event can be reopened.

When publishing an event, create an immutable snapshot of the questionnaire, including its questions, translations, answer options, scale definitions and ordering.

Submissions must reference the published question definitions, not mutable reusable templates.

An event's internal metadata may remain editable after publication, provided that these changes do not alter the published questionnaire or invalidate collected feedback.

## 10. Public links

Every training event must receive a permanent, unguessable public feedback URL.

Use a combination of:

- A human-readable slug derived from the training title.
- A cryptographically secure random access token.

For example:

`https://feedback.example.com/e/rust-embedded-linux/7km4-9w3d-x8nf-2j6r-p5tc`

Generate tokens using 20 uniformly distributed Crockford Base32 characters, providing 100 bits of entropy.

Group the characters into blocks of four for readability.

Use Python's cryptographically secure random number generation facilities.

Requirements:

- Tokens must be unique.
- Enforce token uniqueness in the database.
- Tokens must not be derived from sequential IDs, event titles or timestamps.
- Tokens must remain unchanged throughout the event's lifecycle.
- The slug must not be used as a security mechanism.
- Changes to the event title must not invalidate previously distributed links.
- Previously distributed URLs must continue working.
- Invalid tokens must not expose internal event information.
- There must be no public directory or listing of training events.

Construct public URLs using a configured canonical public base URL rather than trusting arbitrary incoming Host headers.

Treat the token as a bearer capability that grants access to the feedback form, but not to submitted feedback or administration functionality.

Prevent search engine indexing and implement appropriate rate limiting.

Use an appropriate Referrer-Policy to prevent public access tokens from leaking through referrer headers.

Avoid recording public access tokens in application and reverse proxy logs.

## 11. QR code generation

Generate QR codes locally using a Python library.

For each event, allow administrators to:

- Copy the public feedback URL.
- Display the QR code.
- Download the QR code as PNG.
- Download the QR code as SVG.
- Open a dedicated presentation view.

The presentation view should display:

- Training title
- Large, high-contrast QR code
- Human-readable feedback URL
- Short instructions encouraging participants to provide feedback

Optimize this view for projection at the end of a training session.

Make the QR code sufficiently large and preserve its required quiet zone.

Do not require external QR code generation services.

## 12. Public feedback interface

The participant-facing interface is particularly important.

Design it to be:

- Mobile-first
- Fast
- Accessible
- Visually clean
- Easy to understand
- Comfortable to use on a smartphone
- Free from unnecessary distractions

Participants should be able to open the form by scanning a QR code or following a link.

They must not need to register, authenticate or provide personal information.

The feedback form should display:

- Training title
- Optional introduction
- Questionnaire sections and questions
- Clear indications of required questions
- Submit button
- A brief explanation of how feedback is collected and handled

Do not preselect rating answers or other answers that might bias feedback.

Allow participants to skip optional questions.

Provide accessible validation messages and preserve entered answers when server-side validation fails.

After successful submission, display a clear confirmation and thank-you message.

Prevent accidental duplicate submissions caused by refreshing the confirmation page or retrying a request.

## 13. Anonymous duplicate prevention

Implement best-effort duplicate prevention without introducing participant authentication or invasive tracking.

Generate a cryptographically random submission identifier in the participant's browser.

Persist it in local storage, scoped to the training event.

Include it with the feedback submission.

Enforce a database-level uniqueness constraint on the combination of training event and anonymous submission identifier.

Requirements:

- Network retries must not create duplicate submissions.
- Repeated requests using an already accepted identifier must be handled idempotently.
- Returning to an event after successfully submitting feedback should display an appropriate confirmation.
- Do not mark feedback as successfully submitted in local storage until the server confirms acceptance.
- Handle unavailable or disabled local storage gracefully.
- Do not store the submitted answers themselves in local storage.

Document that this mechanism prevents accidental duplicate submissions but cannot prevent deliberate submissions from different browsers, devices or cleared browser storage.

Do not implement browser fingerprinting.

Editing previously submitted feedback is outside the initial scope.

## 14. Administration interface

Implement a responsive administration interface with clear navigation.

Provide the following primary areas:

### Dashboard

Display:

- Total number of training events
- Number of currently published events
- Total feedback submissions
- Recent feedback activity
- Events awaiting feedback
- Direct access to recent events

### Training events

Provide a searchable and filterable list of training events.

Display relevant information such as:

- Title
- Date
- Status
- Number of responses
- Expected participants, if configured
- Response rate, if available

### Event details

Provide access to:

- Event metadata
- Questionnaire preview
- Publication and closing controls
- Public URL
- QR code
- Presentation view
- Analytics
- Individual submissions
- Notification settings
- Data exports

### Questionnaire templates

Provide management functionality for reusable questionnaires and access to the questionnaire builder.

### Question library

Provide management functionality for reusable question templates.

### Settings

Provide relevant administrator settings, including email notification preferences.

## 15. Analytics

Generate analytics for each training event based on the actual question types and published questionnaire.

### General statistics

Display:

- Total number of responses
- Expected number of participants, if configured
- Response rate, if calculable
- First and most recent submission timestamps

Do not fabricate an overall satisfaction score by averaging unrelated questions.

Only display an overall satisfaction metric if the questionnaire contains an explicitly designated overall satisfaction question.

### Numeric rating scales

Display:

- Number of answers
- Arithmetic mean
- Median
- Rating distribution
- Number or percentage of answers per rating value

Show the complete rating distribution rather than relying exclusively on averages.

### Bipolar scales

Display:

- Distribution across the available answer options
- Percentage of participants selecting the desired midpoint, where applicable

Do not interpret the highest numeric value as the best possible result.

### Single-choice questions

Display answer counts and percentages.

### Multiple-choice questions

Display the number and percentage of respondents selecting each option.

Clearly communicate that percentages may add up to more than 100%.

### Rating matrices

Display statistics and rating distributions for each evaluated item.

Provide a compact comparison between items.

### Free-text questions

Group written feedback by question.

Display all non-empty responses in a readable format.

### Additional comments

Display comments alongside their associated questions.

### General analytics requirements

- Use Chart.js for visualizations.
- Serve Chart.js locally.
- Prefer meaningful bar charts and rating distributions over decorative charts.
- Use accessible colors and labels.
- Provide accessible textual alternatives to charts.
- Distinguish missing answers from explicit "Not applicable" answers.
- Exclude missing and non-applicable answers from numeric calculations.
- Display the relevant number of answers for every question.
- Handle questionnaires with no responses gracefully.
- Support both light and dark themes.

Provide an individual-submission view for inspecting complete anonymous responses.

Do not publicly expose analytics or individual submissions.

Cross-event comparisons are a future feature. Preserve stable question identities and version information to facilitate their eventual implementation.

## 16. Data export

Allow administrators to export event feedback as:

- CSV
- JSON

Exports should include the published questionnaire definitions or sufficient descriptive information to interpret the answers.

Use stable internal identifiers where appropriate.

Ensure that exports correctly represent multiple-choice answers, rating matrices, optional answers and free-text responses.

Prevent CSV formula injection when exporting user-provided content.

Provide a print-friendly analytics page that can be printed or saved as PDF using the browser.

Do not introduce server-side PDF generation infrastructure.

## 17. Email notifications

Support optional email notifications when new feedback is submitted.

Do not send a separate email for every submission.

Implement fixed-window notification batching per training event.

### Example behavior

With a notification interval of two hours:

- The first new submission arrives at 14:00.
- Additional submissions arrive at 14:15, 14:30 and 15:15.
- At approximately 16:00, one email is sent summarizing all four submissions.
- Submissions arriving after the batch cutoff belong to a subsequent batch.

The notification deadline must not be continuously postponed by additional submissions.

### Notification content

Include:

- Training event title
- Number of new submissions
- Total number of submissions
- Expected participant count and response rate, if available
- Link to the authenticated event analytics page

Do not include individual written feedback or sensitive response details in emails.

### Implementation

Implement notification processing as a periodic background task managed by the FastAPI application lifespan.

Do not create a separate worker service.

Persist all notification state in SQLite.

Requirements:

- Notification batches survive application restarts.
- Application shutdown must not corrupt pending notification state.
- Feedback submission must not wait for email delivery.
- Failed email deliveries are retried with a reasonable backoff.
- New submissions arriving during email delivery must not be lost.
- Notifications must only be marked as delivered after successful SMTP delivery.
- Avoid duplicate notifications wherever reasonably possible.
- Document that SMTP does not provide strict exactly-once delivery guarantees.

Do not hold database write transactions open during SMTP network operations.

Use non-blocking email delivery or move blocking SMTP operations outside the asynchronous event loop.

Support globally configurable defaults and per-event notification overrides.

The default batching interval should be 120 minutes.

Email functionality must be optional. The application must work normally without SMTP configuration.

Provide a test-email functionality accessible to the administrator.

## 18. Internationalization

The entire application must be available in:

- English (`en`)
- German (`de`)

Use gettext translation catalogs and Babel.

Translate all user-facing application content, including:

- Navigation
- Buttons
- Headings
- Form labels
- Validation messages
- Error pages
- Empty states
- Confirmation messages
- Analytics labels
- Built-in questionnaire content
- Email notifications

Resolve the preferred interface language using the following priority:

1. An explicitly selected language stored in a cookie.
2. The browser's `Accept-Language` header, respecting preference weights and regional variants.
3. English as the default fallback.

For example, `de-DE`, `de-AT` and `de-CH` should resolve to German.

Provide an unobtrusive language switcher on both public and administration pages.

Set appropriate HTML language attributes.

Use locale-aware formatting for dates, times, numbers and percentages.

### Administrator-created content

Distinguish application translations from administrator-created questionnaire content.

Allow questionnaire titles, questions, descriptions, answer labels and informational blocks to have German and English variants.

Only one language variant is required for custom content. When the requested variant is unavailable, display the available variant instead.

Answer identities and analytics must remain independent of displayed translations.

Changing the interface language must not change the meaning or internal identity of an answer option.

Do not implement automatic machine translation.

Use the administrator's configured preferred language for email notifications because browser language preferences are unavailable during background processing.

## 19. Visual design

Create a modern, professional, visually consistent interface.

The application should feel like a polished product rather than a collection of default HTML forms.

Use:

- A restrained, neutral color palette with one primary accent color
- Clear visual hierarchy
- Generous but efficient spacing
- Consistent typography
- Reusable components
- Subtle borders
- Readable tables
- Meaningful empty states
- Consistent form controls
- Accessible status indicators

Support light and dark themes, initially following the browser's `prefers-color-scheme` preference.

Allow an explicit theme override.

The public feedback interface and administration interface should share a visual identity but have different layouts appropriate to their use cases.

Optimize the public interface for smartphones and the administration interface for both desktop and tablet use.

Ensure adequate color contrast, visible keyboard focus indicators, semantic HTML and accessible form labels.

Do not use external font or icon services.

Use a temporary, configurable application name. Do not make naming or branding unnecessarily difficult to change later.

## 20. Database

Use SQLite stored in a persistent local filesystem volume.

Configure:

- Write-ahead logging (WAL)
- Foreign key enforcement on every database connection
- A reasonable busy timeout
- Appropriate indexes
- Short write transactions
- Database-level integrity constraints

Use Alembic for all schema migrations.

Do not rely on SQLAlchemy's `create_all()` as a replacement for migrations.

Store timestamps consistently in UTC and convert them for display.

Use an appropriate representation for structured questionnaire definitions and submitted answers. JSON columns are acceptable for immutable questionnaire snapshots and suitable structured data.

Maintain referential integrity for relationships between events, submissions, templates and published questions.

Preserve stable semantic question identifiers and version information.

Do not assume that two versions of a question are directly comparable if their meaning or answer scale has changed.

Create consistent backups using SQLite's backup API. Section 23.3 describes the automated backups.

Do not recommend copying only the main database file while the application is running in WAL mode.

## 21. Security and privacy

Treat security and privacy as first-class requirements.

Implement appropriate protection against:

- Cross-site scripting
- Cross-site request forgery
- SQL injection
- Session fixation
- Brute-force login attempts
- Malformed questionnaire submissions
- Duplicate submissions
- Excessively large requests
- Unauthorized access to administrator functionality
- Unauthorized access to analytics and exports
- Public token enumeration
- CSV formula injection

Validate all incoming data server-side.

Never trust client-provided question definitions, answer scales, event statuses or validation constraints.

Validate submissions against the immutable published questionnaire.

Ensure that checking an event's publication status and accepting a submission are performed consistently with concurrent closing operations.

Use Jinja2 autoescaping and never render administrator- or participant-provided content as trusted HTML.

Set appropriate security headers, including a restrictive Content Security Policy where practical.

Prevent indexing of public feedback pages using appropriate HTTP headers.

Do not use analytics trackers, browser fingerprinting, third-party cookies or external frontend services.

Do not intentionally retain participant IP addresses, user-agent strings or public access tokens in logs.

Ensure Nginx and application access logging are configured accordingly.

Implement reasonable public request rate limits without unfairly blocking ordinary training participants who share a corporate network or public IP address.

Do not claim that feedback is guaranteed to be anonymous: participants may voluntarily provide identifying information in free-text responses.

Provide a configurable privacy information page and document the application's actual data processing behavior.

Allow administrators to permanently delete training events and their associated submissions after explicit confirmation.

## 22. Configuration

Use environment variables for deployment-specific configuration.

Provide a documented `.env.example`.

Include configuration options for at least:

- Application name
- Canonical public base URL
- Session secret
- Database location
- Default language
- Display timezone
- Session lifetime
- SMTP host
- SMTP port
- SMTP username
- SMTP password
- SMTP encryption mode
- Sender email address
- Notification recipient addresses
- Default notification interval
- Logging level

Validate configuration at startup.

Fail with clear error messages for invalid mandatory configuration.

Do not commit secrets or production credentials to version control.

Email configuration must remain optional.

## 23. Deployment

### 23.1 Containers

Provide a Dockerfile and Docker Compose configuration.

The default deployment should consist of exactly two services:

1. `app`: The FastAPI application.
2. `nginx`: The Nginx reverse proxy.

SQLite must reside in a persistent Docker volume. It must not be a separate service.

Use a single Uvicorn worker because the application also manages its notification scheduler.

The application should run as a non-root user where practical.

Provide health checks and appropriate restart policies.

Run database migrations as part of a documented, reliable startup or deployment procedure.

Nginx should be the only exposed service.

In the reference projects, a TLS-terminating reverse proxy on the host (for example Plesk) forwards requests to a container port that is bound to `127.0.0.1` only. Make this the default for the deployed setup: bind the Nginx port to the loopback interface, make the port configurable, and make the number of trusted proxies configurable, because both the host proxy and the Nginx container append to `X-Forwarded-For` (see `TRUSTED_PROXY_COUNT` in `vocab-mate/ops/backend.compose.yaml`).

Provide a complete Nginx configuration covering:

- Reverse proxying
- Trusted forwarded headers
- Appropriate request body limits
- Request timeouts
- Rate limiting where appropriate
- Privacy-conscious access logging
- Security headers
- HTTPS deployment

Do not assume that Nginx automatically obtains TLS certificates.

Document how to configure HTTPS using externally provisioned certificates, including certificates obtained through Let's Encrypt, without requiring an additional permanent Compose service.

The application must also support deployment behind an existing external reverse proxy without requiring the bundled Nginx service.

Keep the deployment suitable for a small self-hosted server.

### 23.2 Automatic deployment on every merge to `main`

Every push to `main` (in practice, every merged pull request) must deploy the application automatically. Nobody should have to log in to the server for a normal update.

Use the same mechanism as `rust-lifetime-challenges` and `vocab-mate`. The difference: `rust-lifetime-challenges` deploys on a published release, but this project deploys on every push to `main`. There is only one environment, and it is production. Do not add a staging environment or a separate release workflow.

The repository is `github.com/mgerhold/feedback`, so the image is `ghcr.io/mgerhold/feedback`.

Because every push to `main` goes to production, `main` must always pass `just check` and `just test`. Do not push commits that break them.

The server may not be set up yet when you start. If the deploy secrets are not configured, the deploy job must skip with a clear notice instead of failing, so that pushes to `main` stay green until the server is ready.

Implement it as follows:

1. **Workflow trigger.** `.github/workflows/deploy.yml` runs on `push` to `main` and on `workflow_dispatch`. Use a `concurrency` group with `cancel-in-progress: false`, so that a newer deployment waits for the running one and never stops it halfway.
2. **Checks first.** The workflow runs `just check` and `just test` (with the same setup action as CI) before it builds anything. If a check fails, nothing is deployed.
3. **Build and push.** Build the application image with `docker/build-push-action` and the GitHub Actions cache. Push it to GHCR with two tags: the full commit SHA and `latest`. Set the labels `org.opencontainers.image.source` and `org.opencontainers.image.revision`. Give each job only the permissions it needs (`contents: read`, `packages: write` for the build, `packages: read` for the deploy).
4. **Trigger over SSH.** The deploy job connects to the server with a dedicated deploy key and a pinned `known_hosts` entry (`StrictHostKeyChecking=yes`, `BatchMode=yes`, `IdentitiesOnly=yes`). It sends the commit SHA as the SSH command and the short-lived `GITHUB_TOKEN` on stdin. Use the secrets `DEPLOY_HOST`, `DEPLOY_USER`, `DEPLOY_SSH_KEY` and `DEPLOY_KNOWN_HOSTS`.
5. **Server-side script.** `ops/deploy.sh` is installed as the SSH **forced command** of a restricted deploy user (`command="...",no-port-forwarding,no-agent-forwarding,no-X11-forwarding,no-pty`). Base it on `rust-lifetime-challenges/ops/deploy.sh`. The script:
   - checks that the SSH command is a full 40-character commit SHA,
   - reads the GitHub token from stdin and uses it only through a Git credential helper and `docker login --password-stdin`, so the token never appears on a command line or on disk,
   - takes a `flock` lock, so that two deployments cannot run at the same time,
   - fetches the Compose and Nginx files of exactly that commit into the deployment directory (for example `/opt/<project-name>`, outside of any web server document root),
   - sets `IMAGE_TAG` to the commit SHA and runs `docker compose pull`,
   - creates a backup with the backup script from section 23.3 **before** it runs the migrations, and stops the deployment if the backup fails,
   - runs the Alembic migrations in a one-off container (`docker compose run --rm app alembic upgrade head`),
   - runs `docker compose up --detach --wait --remove-orphans`,
   - removes old images of this project, filtered by the `org.opencontainers.image.source` label,
   - logs out of the registry on exit.
   It must **never** delete the database volume or seed the database.
6. **Image tag in Compose.** The `app` service uses `image: ghcr.io/<owner>/<repository>:${IMAGE_TAG:-latest}`, so the server always runs the exact image that CI built from the deployed commit. Docker Compose for local development builds the image locally instead.
7. **Server configuration.** The deployment directory contains a `.env` file that is created once by hand and is never overwritten by a deployment. The script refuses to run if it is missing.

Provide `ops/deployment-setup.md`, modeled on `rust-lifetime-challenges/ops/deployment-setup.md`, with the complete one-time setup: create the deploy user, the deployment directory and the `.env` file, install the script, create and restrict the SSH key, record the host key, configure the GitHub secrets, configure the host reverse proxy, install the backup schedule, and run and check the first deployment. Also explain how to roll back to an earlier commit, including restoring the pre-deployment backup if a migration has already run.

### 23.3 Backups

Back up the database regularly **and** before every deployment.

Provide `ops/backup.sh`, based on `test-conf-website/ops/scripts/backup_test_conf.sh`. Keep its structure and its safety measures, but back up SQLite instead of MySQL:

- Create the database copy with SQLite's backup API, for example with a CLI command of the application that runs in the `app` container. Never copy the database file directly while the application runs in WAL mode.
- Run `PRAGMA integrity_check` on the copy before archiving it.
- As in the reference script: use `umask 077`, a `flock` lock against overlapping runs, a `trap` that removes temporary files, a UTC timestamp in the file name, a zstd-compressed archive with a small manifest without secrets, and a check that the archive can be read.
- Delete old backups after a configurable number of days (the reference uses 14).
- Optionally copy each archive off the server with `rclone`, as the reference does. Make the remote configurable and keep it disabled when it is not configured.
- Take the paths and settings from the server's `.env` file or from script arguments. Do not hard-code them in the script. Never `source` the `.env` file; parse it as safely as the reference script does.
- Accept a label, so that the deploy script can mark its backups (for example `pre-deploy-<commit>`) and they are easy to find for a rollback.

Run regular backups at least once a day on the host, for example from a cron job or a systemd timer. Document the installation in `ops/deployment-setup.md`.

Document the restore procedure in the README, and test it: a test or a documented manual check must show that a backup can be restored and the application starts with it.

## 24. Project structure

Use a structure similar to the following, adjusting it where appropriate:

```text
training-feedback/
├── app/
│   ├── main.py
│   ├── config.py
│   ├── database.py
│   ├── cli.py
│   ├── models/
│   ├── schemas/
│   ├── routers/
│   ├── services/
│   │   ├── authentication.py
│   │   ├── questionnaires.py
│   │   ├── submissions.py
│   │   ├── analytics.py
│   │   ├── notifications.py
│   │   ├── localization.py
│   │   └── qr_codes.py
│   ├── templates/
│   │   ├── admin/
│   │   ├── public/
│   │   ├── components/
│   │   ├── emails/
│   │   └── errors/
│   ├── static/
│   │   ├── css/
│   │   ├── js/
│   │   └── vendor/
│   └── locales/
│       ├── de/
│       └── en/
├── migrations/
├── tests/
├── scripts/
│   └── check.py
├── ops/
│   ├── backup.sh
│   ├── deploy.sh
│   ├── deployment-setup.md
│   └── nginx/
├── .github/
│   ├── actions/setup/
│   ├── workflows/
│   │   ├── ci.yml
│   │   ├── commit-policy.yml
│   │   └── deploy.yml
│   └── dependabot.yml
├── pyproject.toml
├── uv.lock
├── ruff.toml
├── pyrightconfig.json
├── .coveragerc
├── alembic.ini
├── Dockerfile
├── compose.yaml
├── justfile
├── flake.nix
├── flake.lock
├── .envrc
├── .env.example
├── .gitignore
├── AGENTS.md
└── README.md
```

This structure is illustrative rather than mandatory. Where the reference projects use a different layout for the same thing (for example a `src/` layout, or the location of the test directory), you may follow the reference projects instead. Keep the Ruff `per-file-ignores` glob and the check script consistent with the layout you choose.

## 25. Testing and code quality

Provide meaningful automated tests.

Cover at least:

- Administrator authentication
- Administrator authorization
- CSRF protection
- Public access token generation
- Public access token validation
- Questionnaire configuration validation
- Event lifecycle transitions
- Questionnaire snapshot immutability
- Submission validation
- Optional and required questions
- Duplicate submission prevention
- Concurrent duplicate submissions
- Rejection of submissions for closed events
- Analytics calculations
- Missing and non-applicable answers
- Multiple-choice analytics
- Notification batching
- Notification retry behavior
- Persistence of pending notifications
- Submissions arriving during notification delivery
- Language negotiation
- Translation fallback behavior
- Data exports
- CSV injection protection
- Database migrations

Use isolated test databases and mocked SMTP delivery.

Use controllable clocks for time-dependent tests rather than waiting for actual notification deadlines.

Use the tool configuration from section 3.2: Ruff with the reference rule set, Pyright in strict mode, and pytest with branch coverage. Run everything through the same entry points as the reference projects: `just check`, `just fix` and `just test`, which call the poethepoet tasks and `scripts/check.py`. CI must call the same recipes.

Run tests, linting, formatting checks and strict static type checking before considering the implementation complete. All of them must pass without errors.

Avoid unnecessary uses of `Any`, unchecked casts or blanket suppression of type-checking errors.

Prefer clear domain-specific functions and explicit types over speculative general-purpose abstractions.

## 26. Documentation

Provide a comprehensive but practical README covering:

- Application overview
- Features
- Architecture
- Local development
- Dependency installation
- Database migrations
- Creating administrator accounts
- Resetting administrator passwords
- Docker Compose deployment
- Automatic deployment on every merge to `main`, with a link to `ops/deployment-setup.md`
- Development environment (Nix flake, direnv, pre-commit hooks) and the available `just` recipes
- Nginx and HTTPS configuration
- Deployment behind an existing reverse proxy
- SMTP configuration
- Notification batching behavior
- Internationalization workflow
- Running tests
- Database backups and restoration
- Updating the application
- Privacy considerations
- Known limitations

Document the application's key architectural decisions and their rationale.

Explicitly document:

- Why SQLite is sufficient for the intended workload.
- Why a single Uvicorn worker is used.
- The limitations of anonymous duplicate prevention.
- The immutable questionnaire snapshot mechanism.
- The distinction between satisfaction scales and bipolar scales.
- The notification delivery guarantees and limitations.

## 27. Explicitly out of scope

Do not implement the following features unless they become strictly necessary for the requirements above:

- Participant accounts
- Public account registration
- Multiple tenants
- Complex administrator roles
- SSO or external identity providers
- AI-generated feedback summaries
- Automatic translation
- Individual invitation tokens
- Participant fingerprinting
- Editing submitted feedback
- Cross-event analytics dashboards
- Conditional questionnaire branching
- Generic workflow engines
- External integrations other than SMTP
- Billing
- Native mobile applications
- Offline feedback submission
- Separate frontend applications
- Separate worker services

Design the application so that reasonable future extensions remain possible, but do not implement infrastructure for hypothetical future requirements.

## 28. Implementation process

Work autonomously and implement the complete application.

Before implementation:

1. Inspect the existing repository, if any.
2. Read the reference projects listed in section 3. At least read the files named in sections 3.2 to 3.5. Write down which conventions you take over and which you leave out because this project is simpler.
3. Identify existing conventions and constraints.
4. Produce a concise implementation plan.
5. Identify important domain invariants and architectural decisions.
6. Establish the initial database schema and application structure.

Then implement the application incrementally, testing each major subsystem.

Do not stop after creating a project skeleton, writing a specification or implementing mock interfaces.

All functionality must be connected to the actual database and business logic.

Do not use placeholder analytics, fictional dashboard data, non-functional buttons or simulated submissions in the production interface.

Development seed data may be provided through a separate, explicitly invoked command.

Make reasonable implementation decisions independently. Only request clarification when a decision is genuinely blocking and cannot reasonably be resolved from these requirements.

If a requirement conflicts with security, accessibility, correctness or maintainability, choose a reasonable solution and document the deviation.

### 28.1 Working with GitHub

The local repository has a GitHub remote (`origin`, `github.com/mgerhold/feedback`). Work through GitHub, and use the `gh` CLI for all GitHub operations.

**Track all work in GitHub issues.**

- Before you start implementing, create the issues for the planned work. Follow the **GitHub issue style** section of `vocab-mate/AGENTS.md`: only epics and stories, labels `epic` and `story` (create the labels if they do not exist), stories as sub-issues of their epic, dependencies written as `Depends on #123`, and short bodies in simple American English.
- Every piece of work belongs to an issue. If you find work that no issue covers, create a story for it first.
- Reference the issue in each commit message. Close a story with a closing keyword (for example `Closes #12`) in the commit that finishes it, or close it with `gh issue close` and a short comment that names the commit. Close an epic when all its stories are closed.
- Keep the issues up to date. If the plan changes, edit or close the affected issues instead of leaving them stale.

**Pushing to `main`.**

- Until the initial version is complete (the definition of done in section 29 is met), you may commit and push directly to `main`. You do not need pull requests in this phase.
- Push small, coherent commits regularly, not one huge commit at the end. Each push must pass `just check` and `just test`, because every push to `main` triggers a production deployment (section 23.2).
- Follow the **Git safety** section of `vocab-mate/AGENTS.md`. Never use `git push --force`; use `--force-with-lease` only if a force push is really necessary.
- After the initial version, use pull requests unless the user says otherwise.

## 29. Definition of done

The application is complete when:

- An administrator can start the application using Docker Compose.
- An administrator can create credentials using the documented CLI.
- An administrator can log in.
- An administrator can create and reuse questionnaire templates.
- An administrator can create and publish a training event.
- A permanent, unguessable public feedback URL is generated.
- A QR code can be displayed and downloaded.
- A participant can scan the QR code and complete the questionnaire on a smartphone.
- No participant registration is necessary.
- Accidental duplicate submissions are prevented.
- Submitted feedback is persisted across application restarts.
- The administrator can inspect charts, statistics and written feedback.
- Feedback can be exported.
- Published questionnaires remain unaffected by subsequent template changes.
- Events can be closed and reopened.
- Email notifications are correctly batched when SMTP is configured.
- The complete interface works in German and English.
- Browser language preferences are respected.
- All production frontend assets are served locally.
- The application requires no infrastructure beyond the FastAPI and Nginx containers and persistent storage.
- Security and privacy requirements are implemented.
- Automated tests pass.
- `just check` and `just test` pass with the Ruff, Pyright and pytest settings taken from the reference projects.
- CI runs the checks and tests on every pull request.
- Every push to `main` automatically builds the image, pushes it to GHCR and deploys exactly that commit to the server, including database migrations and a backup before them, without resetting data.
- The one-time server setup for automatic deployment is documented.
- Backups run daily and before every deployment, old backups are removed, and the restore procedure is documented and checked.
- All work is tracked in GitHub issues, and the issues for the initial version are closed.
- Deployment and maintenance are documented.

At the end, provide a concise implementation summary, instructions for starting the application, test results, and a list of any deviations or remaining limitations.
