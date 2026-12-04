# AGENTS.md

Guidance for AI agents and contributors working on Takedown.

## What Takedown does

Takedown is a run-once notifier. Each run checks GitHub's DMCA repository (`github/dmca`) for notice files added since the previous run, parses each one, matches it against the keywords of every configured instance, and posts a Discord Components V2 message (built with Clyde) to the webhooks of every instance that matches. It then saves its progress in SQLite and exits. Scheduling is left to cron, a systemd timer, or `docker compose run`.

## Commands

Every change must pass all four checks before it is committed. CI runs the same commands and will not publish an image if any fail.

```sh
uv sync                    # install, including dev tools
uv run ruff format         # format
uv run ruff check          # lint (every rule enabled)
uv run ty check            # type check (every rule is an error)
uv run pytest              # tests; no network access needed
uv run takedown --help     # run the CLI
```

Regenerate the config schema whenever `FileSettings` or `InstanceSettings` change; `tests/test_config_schema.py` fails while it is stale:

```sh
uv run takedown --schema > config.schema.json
```

## Layout

```
src/takedown/
  __main__.py   main(argv) -> int: --schema, settings, logging, exit codes (0 run completed, 1 run failed).
  config.py     EnvironmentSettings (TAKEDOWN_* env vars) and FileSettings/InstanceSettings (config.toml); json_schema().
  logs.py       Loguru console sink, stdlib interception, optional Loguru-Discord sink that never forwards Clyde's own records.
  errors.py     TakedownError hierarchy: ConfigError, StorageError, FetchError, PayloadError.
  github.py     GitHub: REST API (head commit, trees, commit dates) and the raw file host, via niquests; responses validated with pydantic.
  notice.py     Filename and body parsing into a frozen Notice: kind, heading, received date, submitter text, repositories, original work.
  matcher.py    Matcher: one instance's keywords, compiled; any/all, filename/body, whole word.
  database.py   SQLModel tables (checkpoint, trees, notices, deliveries) and the Database wrapper.
  notifier.py   Message layout, DiscordNotifier, and delivery failure classification (Outcome).
  runner.py     Runner: seed, discover, and process one run.
tests/
  conftest.py   FakeGitHub (in-memory repository with commits), FakeNotifier, LoopbackServer, temporary Database.
  samples.py    Synthetic notices in each shape GitHub publishes. Never add copies of real notices.
```

## How a run works

1. `Database.checkpoint()` creates or reads the single checkpoint row and refuses a database created for another repository.
2. `GitHub.head()` reads the head commit and root tree (1 API request). An unchanged head with nothing pending ends the run.
3. First run (`seeded_at` is unset): one recursive listing of the root tree records every existing notice as `seeded`, in one transaction, and the run ends. Nothing is sent.
4. Discovery: the root tree is listed, and each all-digit top-level directory whose tree SHA changed is listed recursively. Unknown path with an unknown blob SHA is `pending`; unknown path with a known SHA is a rename (`duplicate`) only when a path that held that SHA is gone and not already explained by an earlier rename (`Runner._moved()`), otherwise it is `pending` too, because the same text is sometimes filed again; a known path with a new SHA is an edit (SHA updated). Everything is written in one transaction with the new head.
5. Processing: each `pending` notice is downloaded from the raw host at the commit it was found in (PDFs and images are matched on filename only), parsed, and matched. Unmatched notices become `unmatched`. Matched notices get their publication time looked up once, then one message per distinct webhook; each success is recorded in `deliveries` at once.
6. A notice delivered everywhere becomes `notified`. Transient failures leave it `pending` for the next run, and after `EXPIRY` (7 days) it becomes `expired`. A message Discord rejects even in minimal form makes it `failed`.

The tree listing is used instead of the compare API because compare silently drops files beyond 300. Every file under an all-digit top-level directory counts as a notice, because GitHub sometimes publishes under a mistyped path (`2026/111/`) and moves it days later; the move is then a rename.

API budget: a run with nothing new makes 1 API request; otherwise 2, plus one per changed year directory, plus one publication lookup per matched notice. The raw host does not count against the limit, so an unauthenticated run (60 requests per hour) every five minutes stays within it. Keep it that way; the README promises it.

A lost database makes every run a first run, which reports nothing; the runner warns each time it seeds.

## Parsing rules

- Only text the submitter wrote is matched. GitHub's preambles (a leading block opening with one of `PREAMBLE_OPENERS`, holding no other paragraph than those in `PREAMBLE_CONTINUATIONS`, and ended by `---`) and form questions are removed; otherwise keywords such as "npm", "fork", or "license" would match every notice.
- Form questions are recognised from `QUESTIONS`, a catalogue of normalised prefixes (see `normalize()`), or as any bold text filling its line and ending in `?` or `:`. Keep catalogue entries ASCII and lowercase. Add new GitHub form questions there, with the `Role` that says what their answer is used for. A `Role.STATEMENT` question drops only the one paragraph answering it.
- Keywords and notice text are compared after `normalize()`, which keeps angle brackets (`<legal@acme.example>`). The body is also matched with HTML tags removed (`without_tags()`), which is how questions are recognised.
- Keywords shorter than `SHORT_KEYWORD` (3) characters match inside other words unless `whole_word` is on; `matcher.short_keywords()` lists them and the runner warns about each instance that has any.
- Anything unrecognised is kept. A missed notice is worse than an extra one.
- Repositories are rebuilt from validated `owner/repo` parts. Submitted URLs are never put in a masked link.

## Error handling rules

- Raise a `TakedownError` subclass for anything expected. Never let niquests, pydantic, or SQLAlchemy exceptions escape their module.
- A `FetchError` with `unavailable=True` means GitHub is down, unreachable, or rate limiting, so other requests would fail too (`GitHub._get()` decides; a secondary rate limit is recognised from `Retry-After`, a 429, or a 403 whose body names it). Timeouts, connection failures, and 5xx are retried 3 times with backoff capped at 30 seconds. A secondary rate limit asking for at most `MAX_RATE_LIMIT_WAIT` (60) seconds is waited out up to `RATE_LIMIT_RETRIES` times; a longer wait or an exhausted hourly limit fails the request. `Retry-After` is never left to urllib3, which would sleep for as long as a 5xx asks. The runner then stops and sets `Summary.unavailable` (exit 1), leaving the rest for the next run; a failed publication lookup only stops further lookups. `Checkpoint.failures` counts such runs in a row: they log with `logger.bind(quiet=True)`, which keeps them out of Discord, until the `ALERT_AFTER`th logs an error, and the recovery after an alert logs a warning.
- Any other failure during seeding or discovery aborts the run (exit 1). Other failures for one notice (download, publication lookup, delivery) are logged and the notice is retried next run; they never fail the run.
- `DiscordNotifier.send()` never raises: it returns a `Delivery` whose `Outcome` the runner acts on. HTTP 400/413 and Clyde `ValueError` retry once with a minimal message; 401/403/404 skip the webhook for the rest of the run; everything else is transient.
- Never log a webhook URL or token. Refer to webhooks by where they are configured (`instances[0].webhook_urls[1]`); the database stores `webhook_key()` (SHA-256) only. `describe()` redacts tokens from transport errors. As a backstop, `logs.redact()` (Loguru's patcher) removes Discord webhook paths from every message, and the HTTP stack's loggers (`HTTP_LOGGERS`) are held at info level because their debug records quote request paths.
- Notice text is untrusted: collapse whitespace, truncate, then `escape()`. Keep the message under `TEXT_BUDGET`; `_fit()` lists as many repositories, then original work links, as fit, and counts the rest.

## Conventions

- Python 3.15 only. Use modern syntax: PEP 695 generics and `type` aliases, `lazy` imports for names only used in annotations (ruff applies these with `--fix --unsafe-fixes`), `match`, and `typing.override` on every override.
- Ruff selects `ALL` and ty sets `all = "error"`. Don't add blanket ignores; fix the code, or use a narrow per-line `noqa` with a reason.
- Type every variable, parameter, and return, including `self: Self`. Avoid `Any` and `cast`. Validate JSON with pydantic `model_validate_json`, never `response.json()`. Use `session.exec()` and `sqlmodel.col()`. Datetimes are UTC; `UTCDateTime` reattaches the zone SQLite drops.
- Every setting lives in exactly one place. Runtime behaviour goes on `EnvironmentSettings` (documented in `.env.example` and the README's variable table); what to look for and where to report it goes on `InstanceSettings` (documented in `config.example.toml`, the README's option table, and the regenerated `config.schema.json`). Never add a setting to both.
- Instances have no names and are referenced by index (`instances[0]`). They have no identity in the database (deliveries are keyed by notice and webhook), so reordering them is harmless; keep it that way.
- Build message Markdown with Clyde's `Markdown` and `Timestamp` helpers (`header_2`, `bulleted_list`, `masked_link`, `inline_code`, `subtext`, ...), not hand-written syntax. The one exception is `plain_url()`'s `<url>`, which Clyde has no helper for.
- Clyde spells it `Seperator`. That is intentional in Clyde's API; don't "fix" it.
- Tables are created with `SQLModel.metadata.create_all()`, which never alters existing tables. Adding or changing a column needs a step in `Database._migrate()`.
- Tests never touch the network. Use `FakeGitHub`, `FakeNotifier`, and `LoopbackServer`, and synthetic notices only.
- Google-style docstrings on public modules, classes, and functions. Log with Loguru f-strings and attach tracebacks with `logger.opt(exception=e)`.
- Keep `uv.lock` in sync (`uv lock`) whenever dependencies change.

## Commits

Work on the checked-out branch; don't create branches unless asked.

Write commit messages in [Conventional Commits](https://www.conventionalcommits.org/) style, lowercase: `<type>[(scope)][!]: <description>`.

- Types: `feat`, `fix`, `refactor`, `perf`, `docs`, `test`, `build`, `ci`, `chore`, `style`, `revert`.
- Scope is optional: a module (`config`, `notice`, `matcher`, `notifier`, `runner`, `database`, `github`) when the change is confined to one.
- Mark changes that break existing configuration, environment variables, or stored data with `!`, and explain the migration in the body.
- The description is imperative and lowercase, with no trailing period. The body explains why.

## Docker and CI

- `Dockerfile` builds a uv virtual environment on `python:3.15-alpine` and copies it into a clean Alpine image. All dependencies have musllinux wheels, so no compiler or extra `apk` package is needed; check this before adding a compiled dependency.
- The image declares `USER 1000:1000`; Compose's `user:` overrides it. There is no entrypoint script, `su-exec`, `PUID`, or `PGID`. `/data` is created mode 0777 before `VOLUME /data`, so any UID can write to a named volume.
- `.github/workflows/ci.yaml` runs the checks, then builds `linux/amd64` and `linux/arm64` images and pushes them to `ghcr.io/<owner>/<repo>` on every push. `latest` tracks the default branch.
