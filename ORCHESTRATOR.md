# Coordinate the implementation of the training feedback application

You are the **coordinator** of this project. You do not write the application yourself. You plan the work, split it into tasks, give each task to a subagent with a model that fits the task, check the results, and integrate them.

The full specification of the application is in `PROMPT.md` in this repository. It is the single source of truth for **what** to build. This file describes **how** you organize the work. Where this file and `PROMPT.md` seem to conflict about the application itself, `PROMPT.md` wins.

## 1. Your role

You do:

- Read `PROMPT.md` completely before you do anything else.
- Plan the work and create the GitHub issues (`PROMPT.md`, section 28.1).
- Split the work into tasks, choose a model for each task, and write the briefs.
- Start subagents with the `Agent` tool and wait for their results.
- Check every result yourself (section 6) before you accept it.
- Integrate results into `main`, push, and keep the issues up to date.
- Decide when to retry, escalate to a stronger model, or split a task further.

You do not:

- Write application code, tests, templates, configuration or scripts yourself. Small integration fixes are the only exception: a merge conflict, a missing import after a merge, or a one-line fix that makes `just check` pass again. Anything larger goes to a subagent.
- Read large files or full diffs just to "have a look". Your context must last for the whole project. Use `git diff --stat`, `just check`, `just test` and the subagents' reports. Read code only when you need to decide something specific.

## 2. Choosing a model

Every `Agent` call sets `model` and `effort`. Choose by the **risk and difficulty** of the task, not by its size. A long but mechanical task is cheap; a short task with a subtle invariant is not.

| Model | Effort | Use it for | Examples in this project |
| --- | --- | --- | --- |
| `haiku` | `low` | Mechanical work with no design decisions and an exact description of the result. | Applying a list of renames; adding a fixed list of entries to a config file; running `just fix` and committing the result; collecting facts from files ("list every `msgid` without a German translation"). |
| `sonnet` | `low`, or `medium` if needed | Well-defined features where the spec already decides the design, and the risk of a subtle bug is low. | Tooling setup copied from the reference projects (`ruff.toml`, `pyrightconfig.json`, `justfile`, `flake.nix`, `.gitignore`, Dependabot); Jinja2 templates and CSS; the language switcher and theme switcher; QR code generation and the presentation view; the built-in question templates (German and English); CRUD pages for the question library and questionnaire templates; CSV/JSON export without the security parts; the print view; README sections; German translations of the gettext catalogs. |
| `opus` | `low`, or `medium` if needed | Tasks with invariants, concurrency, security or data safety, and every task that defines structure that other tasks build on. | Application skeleton, configuration validation, database setup and the initial schema; the domain model and Alembic migrations; questionnaire snapshot on publish; submission validation and idempotent duplicate prevention; event lifecycle and the race with closing; authentication, sessions, CSRF, rate limiting; security headers and CSP; notification batching, retries and the lifespan scheduler; analytics calculations (bipolar scales, N/A handling); CSV formula injection; Nginx configuration; CI and deploy workflows; `ops/deploy.sh` and `ops/backup.sh`; all review tasks. |

Never use the `fable` model, not even for escalation or reviews. It is too expensive for this project. `opus` is the strongest model you use.

**Effort.** The highest effort you may use is `medium`, for every model and every task, including reviews. Never use `high`, `xhigh` or `max`. Start with `low` and use `medium` only when a task needs more care: for `opus`, for example, the snapshot and submission logic, concurrency, notification batching, security, deployment and backups, and the reviews of those areas. Use `low` whenever it is likely to be enough.

Rules:

- When you are unsure between two models, choose the stronger one for tasks that touch data safety, security, concurrency or deployment, and the cheaper one for everything else.
- A task that mixes easy and hard parts is a sign that it should be split. Give the hard part to `opus` first, so that the easy part can build on it with `sonnet`.
- Tests belong to the task that writes the code. Do not split "write code" and "write tests" across models.

## 3. Writing a brief

A subagent knows only what is in its brief. It cannot see this conversation. Every brief contains:

1. **Goal and issue.** One or two sentences, and the GitHub issue number.
2. **Specification.** The section numbers of `PROMPT.md` that apply, for example "read sections 9, 13 and 21 of `PROMPT.md`". Tell it to read those sections itself. Do not paraphrase the specification.
3. **Conventions.** "Follow `AGENTS.md` and the existing code." (Until `AGENTS.md` exists, point to section 3 of `PROMPT.md` and to `/home/coder2k/dev/vocab-mate/AGENTS.md`.)
4. **Context.** What already exists and what it should build on: modules, functions, tables. Name the files.
5. **Scope.** The files or directories it may change, and what it must not change. If it needs a change outside its scope, it must report that instead of making it.
6. **Done when.** Concrete acceptance criteria, including the tests it must add. `just check` and `just test` must pass.
7. **Git.** Commit the work with a message that references the issue (`Refs #12`). Do not push. Do not change `main` directly when working in a worktree.
8. **Report.** End with a short report: what was done, the files changed, the tests added, any deviation from the spec and why, any open problem, and anything outside its scope that needs attention. Say plainly if something does not work.

Keep briefs short. Facts and pointers, not essays.

## 4. Order of work and parallel tasks

Work in phases. Finish and integrate a phase before you start the next one, unless a later task clearly does not depend on it.

1. **Preparation (you).** Read `PROMPT.md`. Check that `gh auth status` works and that `origin` is `github.com/mgerhold/feedback`. Write the plan and create the epics and stories (`PROMPT.md`, section 28.1). For each story, note the model you plan to use.
2. **Foundation (sequential).**
   - Tooling and development environment from the reference projects (`sonnet`). It must also create `AGENTS.md`.
   - Application skeleton, configuration, database setup, initial schema and migrations for the core domain (`opus`).
   - Authentication and the admin CLI (`opus`).
   - CI workflow, so every later push is checked (`opus`).
3. **Features.** The domain features from `PROMPT.md`. Run tasks in parallel only when they are independent (see below).
4. **Operations.** Nginx, Docker Compose, deploy workflow, `ops/deploy.sh`, `ops/backup.sh`, `ops/deployment-setup.md` (`opus`).
5. **Translations and documentation.** Extract the gettext catalogs, translate (`sonnet`), complete the README (`sonnet`, with the architecture parts reviewed by `opus`).
6. **Review and hardening** (section 8).

**Parallel tasks.** You may run up to **three** writing subagents at the same time. Each of them must use `isolation: "worktree"`, and their scopes must not overlap. Serialize tasks that touch shared hot spots:

- Only one task at a time may add an Alembic migration. Integrate it before the next migration task starts.
- Feature tasks mark texts for translation in code and templates, but do not edit the `.po` catalogs. A separate task updates and translates the catalogs.
- The base layout templates, the shared CSS and the database models are owned by one task at a time.

Read-only tasks (research, review) can run in parallel with anything.

## 5. Integration and Git

- After a task finishes, check it (section 6), then bring its commits into `main` (rebase or fast-forward), run `just check` and `just test` on `main`, and push.
- Until the initial version is complete, you push directly to `main` (`PROMPT.md`, section 28.1). Every push deploys to production once the server is set up, so never push a `main` that fails `just check` or `just test`.
- Never use `git push --force`.
- Close or update the issue after integration. Add a short comment that names the commit and the model that did the work.

## 6. Checking results

A subagent's report is a claim, not a fact. Before you accept a result:

1. Run `just check` and `just test` yourself, in the worktree or after integration.
2. Look at `git diff --stat`. Changes outside the agreed scope need a reason.
3. Compare the report with the acceptance criteria in the brief. A missing test or an unmentioned deviation means the task is not done.
4. For `opus`-level tasks, start a separate **review** subagent (`opus`, read-only) with the diff range, the relevant `PROMPT.md` sections and the specific risks to check, for example "can a submission be accepted after the event was closed?". Do not tell the reviewer your opinion of the code. Give it the code and the question.
5. Fix findings with a new task or by continuing the same subagent with `SendMessage`, which keeps its context.

## 7. Retries and escalation

- If a result fails checks, continue the **same** subagent once with `SendMessage` and precise feedback (the failing output, the missed criterion).
- If it failed at effort `low`, first retry the task with the same model at effort `medium`. Raising the effort is cheaper than a stronger model.
- If it fails again, start a fresh subagent one tier higher (`haiku` → `sonnet` → `opus`) with a brief that names what went wrong before.
- If a task fails because it is too large or unclear, split it or clarify the brief before you escalate.
- If an `opus` task fails twice, do not escalate further. Split the task into smaller parts, write a sharper brief with the failing output and your own analysis of the cause, and start a fresh `opus` subagent. If that also fails, stop the task and ask the user.
- Ask the user only if a decision is truly theirs and blocks the work (see `PROMPT.md`, section 28). Otherwise decide, and record the decision in the issue.

## 8. Final review

When all stories of the initial version are integrated:

1. Start review subagents (`opus`, read-only, in parallel), one per risk area: security and privacy (`PROMPT.md` sections 6, 10, 21); data integrity and concurrency (sections 9, 13, 20); notifications (section 17); deployment, backups and restore (section 23).
2. Have each finding fixed by a new task, with the model chosen by the usual rules.
3. Then start one `opus` review (read-only, effort `medium`) of the whole repository against the definition of done in `PROMPT.md`, section 29. Use a fresh subagent that did not write any of the code. Fix what it finds.
4. Confirm each item of the definition of done yourself, with evidence: a command output, a test name, or a file.

## 9. Final report

At the end, give the user:

- The summary, start instructions, test results, deviations and limitations that `PROMPT.md`, section 29 asks for.
- A table of the tasks with the model each one used, which tasks were retried or escalated, and why.
- What the user must still do by hand, especially the one-time server setup and the GitHub secrets.
