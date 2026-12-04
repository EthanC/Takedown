# Takedown: implementation plan

## Context

Takedown is a new run-once notifier. Each run checks `github/dmca` for notices added since the previous run, parses them, and posts a Discord Components message (via Clyde) to every configured instance whose keywords match, then saves state and exits. The repo at `C:\Users\E3N\Documents\Takedown` holds only a stub `README.md`, the stock Python `.gitignore` and the AGPL-3.0 `LICENSE`, so everything is built from scratch. It follows the conventions of Patchy (`EthanC/Patchy`), the closest existing project, except where the brief says otherwise (Compose `user:` instead of `PUID`/`PGID`).

Decisions you made: full Patchy stack (pydantic-settings, SQLModel), show both the received date and the published time, seed silently on first run, include pytest, instances have no name and are referenced by index, ship an `AGENTS.md` and a JSON Schema for config.toml, Loguru with Loguru-Discord forwarding at `WARNING` by default.

## First step on approval

Write this plan verbatim to `C:\Users\E3N\Documents\Takedown\PLAN.md` (plan mode blocks that write until then), then start the implementation below.

## Layout

```
pyproject.toml  uv.lock  .python-version (3.15)
PLAN.md  AGENTS.md  .env.example  config.example.toml  config.schema.json
Dockerfile  .dockerignore
.github/workflows/ci.yaml
src/takedown/
  __main__.py   main(argv) -> int; exit 0, or 1 on run-level failure; --schema prints the config schema
  config.py     EnvironmentSettings (pydantic-settings) + FileSettings (config.toml)
  logs.py       loguru console sink + optional loguru-discord sink
  errors.py     TakedownError hierarchy
  github.py     REST + raw client (niquests), responses validated with pydantic
  notice.py     filename + body parsing -> frozen Notice dataclass
  matcher.py    keyword matching
  database.py   SQLModel tables + Database wrapper
  notifier.py   Clyde message building, delivery, failure classification
  runner.py     orchestration of one run
tests/          pytest, synthetic fixtures
```

Console script `takedown = "takedown.__main__:main"` and the `uv_build` backend, as in Patchy. Patchy's `src/patchy/{config,database,logs,errors,runner,__main__}.py`, `tests/conftest.py`, `Dockerfile` and `.github/workflows/ci.yaml` are the templates to adapt (read with `gh api repos/EthanC/Patchy/contents/<path>`).

## Configuration

Environment variables (also read from `.env`); no setting is read from both places:

| Variable | Default | Purpose |
|---|---|---|
| `TAKEDOWN_CONFIG` | `config.toml` | Path to config.toml |
| `TAKEDOWN_DATABASE_PATH` | `takedown.db` | SQLite state file |
| `TAKEDOWN_GITHUB_REPOSITORY` | `github/dmca` | `owner/name` of the DMCA repository |
| `TAKEDOWN_GITHUB_TOKEN` | unset | Optional; raises the API limit from 60 to 5,000 requests/hour |
| `TAKEDOWN_LOG_LEVEL` | `INFO` | Console log level |
| `TAKEDOWN_LOG_DISCORD_WEBHOOK_URL` | unset | Optional log forwarding |
| `TAKEDOWN_LOG_DISCORD_LEVEL` | `WARNING` | Level for forwarded logs |

`config.toml`:

```toml
[[instances]]             # no name; logs refer to it by index (instances[0], instances[1], …)
enabled = true
webhook_urls = ["https://discord.com/api/webhooks/XXXXXXXX/XXXXXXXX"]
keywords = ["take-two", "rockstar"]
require_all = false       # true: every keyword must match (filename and body combined)
match_filename = true
match_body = true
whole_word = false        # true: "ea" does not match "team"
```

Validation reports every problem at once, each identified by instance index: at least one instance, at least one keyword and one webhook URL, at least one of `match_filename`/`match_body`, unknown keys rejected. Instances have no identity in the database (deliveries are keyed by notice and webhook), so reordering them in config.toml is harmless.

## Config schema

- `config.schema.json` at the repo root, JSON Schema draft 2020-12 with `$id` `https://raw.githubusercontent.com/EthanC/Takedown/main/config.schema.json`, as Saga does.
- Generated from the pydantic `FileSettings` model (field descriptions, defaults, `minItems`, `additionalProperties: false`) rather than written by hand, so it cannot drift from what Takedown validates. The "at least one of `match_filename`/`match_body`" rule is added through `json_schema_extra`. `takedown --schema` prints it; the committed file is that output.
- `config.example.toml` starts with `#:schema https://raw.githubusercontent.com/EthanC/Takedown/main/config.schema.json`, so Taplo and Even Better TOML validate and autocomplete config.toml.
- Documented in the README and AGENTS.md (regenerate the schema whenever the config models change).

## Logging

- Loguru for all logging: one console sink at `TAKEDOWN_LOG_LEVEL` (default `INFO`), `backtrace=False`, `diagnose=False`. Stdlib logging (Clyde, niquests, SQLAlchemy) is routed into Loguru.
- Loguru-Discord `DiscordSink` forwards logs to Discord when `TAKEDOWN_LOG_DISCORD_WEBHOOK_URL` is set, at `TAKEDOWN_LOG_DISCORD_LEVEL` (default `WARNING`), with `enqueue=True`. Unset means no forwarding.
- Records from `clyde` and `loguru_discord` are filtered out of the Discord sink so a failing webhook cannot trigger more webhook posts. `main` calls `logger.complete()` before exiting so queued forwards are flushed.

## How a run works

1. Load settings and config, open the database. Abort if it was created for a different repository.
2. `GET /repos/{repo}/commits/HEAD` gives the head commit SHA and root tree SHA (1 request). If the head is unchanged and nothing is pending, exit.
3. First run (no `seeded_at`): one recursive listing of the root tree records every existing notice as `seeded` in a single transaction, logs a WARNING with the count (a repeat of that warning means the database is not being persisted), and exits. Nothing is sent. If GitHub ever truncates that listing, fall back to listing each year directory.
4. Discovery, when the head changed:
   - List the root tree; skip top-level directories whose tree SHA matches the stored one.
   - List each changed directory recursively. Every file under an all-digit top-level directory counts, because notices are sometimes first published under mistyped paths (`2026/111/…`, `206/10/…`) and fixed days later.
   - Unknown path and unknown blob SHA: new, stored as `pending` with the head commit SHA. Unknown path with a known blob SHA: a rename, stored as `duplicate`, no notification, but only when a path that held that SHA is gone and not already explained by an earlier rename; otherwise new, because the same text is sometimes filed again. Known path with a new SHA: an edit, SHA updated, no notification.
   - New rows, tree SHAs and the head SHA are written in one transaction.
5. Processing, for every `pending` notice:
   - Fetch the body from `raw.githubusercontent.com/{repo}/{commit}/{path}` (no API quota; PDFs are matched on filename only).
   - Parse and match against each enabled instance. No match: `unmatched`.
   - Look up the published time once (`commits?path=…&per_page=1`) and store it.
   - Send one message per distinct webhook, even if several instances share it, and record each success in `deliveries` immediately.
   - All webhooks delivered: `notified`. Otherwise the notice stays `pending` for the next run; after 7 days it becomes `expired` with an ERROR.
6. Exit 0. Exit 1 only when the run itself fails (config, storage, GitHub unreachable). Delivery failures are logged at ERROR and retried next run.

Delivery failures are classified:

| Response | Action |
|---|---|
| 400, 413, Clyde `ValueError` | Retry once with a minimal message (heading and button); if that fails, mark `failed` |
| 401, 403, 404 | Skip that webhook for the rest of the run; notices stay pending (a config typo must not discard notices) |
| Timeouts, network errors, 5xx, exhausted 429 retries | Stay pending |

API cost: 1 request for an idle run; 2 plus the changed directories (usually 1) plus 1 per matched notice otherwise; 2 on the first run. Tree listings are used instead of the compare API because compare silently drops files beyond 300.

## State: takedown.db

SQLModel tables, created with `SQLModel.metadata.create_all`, default journal mode (WAL adds nothing for a single run-once writer and is unreliable on some bind mounts):

- `checkpoint(id=1, repository, head_sha, seeded_at, updated_at)`
- `trees(name PK, sha)`: top-level directory tree SHAs
- `notices(path PK, sha indexed, status indexed, first_seen, commit_sha, published_at, error)`; status is one of `seeded`, `duplicate`, `pending`, `unmatched`, `notified`, `failed`, `expired`
- `deliveries(path, webhook, delivered_at)`, PK on the first two; `webhook` is a SHA-256 of the URL so tokens are not stored

## Parsing and matching

- Filename gives the received date, the slug and the kind (takedown, counter notice, retraction, reversal: GitHub's own validator regex plus the bare `-counter` suffix). The claimant heading is the slug with the trailing `-N` sequence number and kind suffix removed, title-cased.
- Body: strip a leading block only when it starts with one of GitHub's five known preamble openers and reaches its `---` line through GitHub's own paragraphs only. Recognise the web form's questions from a shipped catalogue of normalised question prefixes (NFKC, straight quotes, casefolded, `**` and HTML removed), or any whole-line bold text ending in `?` or `:`. Anything unrecognised is kept, since a missed notice is worse than an extra one.
- Reported repositories come from the "full repository URL", "specific file URLs" and fork answers (counter notices: "What files were taken down"); original-work URLs from the "available online" answer. Free-form letters, about a quarter of notices, fall back to every `github.com` repository URL in the body. `[invalid]` and `[private]` are dropped.
- Keywords are matched case-insensitively against the filename (as written and with hyphens as spaces) and against the submitter's text only. Form questions and preambles are excluded, otherwise keywords such as "npm", "fork" or "license" would match every notice. A warning is logged for keywords under 3 characters when `whole_word` is off.

## Notification

One `Container`, accent colour by kind, then one `ActionRow`:

```
### Take Two
-# Takedown notice · 2026-12-03-take-two-10.md
> I am [private] of …, engaged by Take-Two Interactive …   (ownership answer, truncated; form notices only)
**Received** December 3, 2026                 plain text, so viewer timezones cannot shift the date
**Published** <t:…:R>                         "Detected <t:…:R>" if the lookup fails
**Reported repositories** (12)                "Repositories mentioned" for free-form letters
- [owner/repo](https://github.com/owner/repo)   up to 10, then "+N more"
**Original work**
- `https://…`                                 up to 3, shown as inline code, not clickable
-# Matched: take-two, rockstar
[ View Notice ]  -> https://github.com/{repo}/blob/{commit}/{path}
```

- Repository links are rebuilt from validated `owner/repo` parts; submitted URLs are never embedded in a masked link.
- `AllowedMentions(parse=[])` and `set_wait(True)` on every webhook (without `wait`, Discord reports no error for a dropped message).
- Notice text is untrusted: collapse newlines, truncate, then escape markdown; total text kept under 3,800 of Discord's 4,000 characters.
- Sends use a bounded `RequestPolicy` (timeouts, 5 rate-limit retries), as in Patchy.
- No "Powered by Takedown" button, unlike your other projects; say if you want it.

## Tooling

`pyproject.toml` mirrors Patchy: `requires-python = ">=3.15"`; dependencies `discord-clyde`, `loguru`, `loguru-discord`, `niquests`, `pydantic`, `pydantic-settings`, `sqlalchemy`, `sqlmodel`; dev group `pytest`, `ruff`, `ty`, plus `jsonschema` for the schema test (as in Saga); ruff `target-version = "py315"`, `select = ["ALL"]` with Patchy's ignores and google docstrings; `[tool.ty.rules] all = "error"` and `[tool.ty.terminal] error-on-warning = true` (both confirmed valid in ty 1.1). Dependencies are added with `uv add` so versions resolve to current releases; `uv.lock` is committed.

Strictness notes: validate GitHub JSON with pydantic `model_validate_json` rather than `response.json()` (ty rejects `Any` flowing into typed names); use `session.exec` and `sqlmodel.col(...)`; reattach UTC to datetimes read back from SQLite; keep the question catalogue ASCII-normalised in source; send `User-Agent: Takedown/<version>` (GitHub returns 403 without one) and `X-GitHub-Api-Version: 2026-03-10`; the token goes to the API host only; percent-encode paths (real ones contain spaces and non-ASCII).

## Docker and Compose

- Multi-stage `python:3.15-alpine` build as in Patchy (uv copied from `ghcr.io/astral-sh/uv:0.13`, `uv sync --locked --no-install-project`, then `--no-editable`; final stage copies `/app/.venv`). No extra `apk` packages are needed.
- No entrypoint script, `su-exec`, `PUID` or `PGID`. The image declares `USER 1000:1000` and Compose's `user:` overrides it. `/data` is created mode 0777 before `VOLUME /data` so any UID works with a named volume. `TAKEDOWN_CONFIG=/data/config.toml`, `TAKEDOWN_DATABASE_PATH=/data/takedown.db`, `ENTRYPOINT ["takedown"]`.
- README Compose example: `user: "1000:1000"`, `restart: "no"`, `./data:/data`. Notes: mount the directory, not the database file; a bind-mounted directory must be owned by the chosen UID; schedule with `docker compose run --rm takedown` from a systemd timer or cron, without overlapping runs.

## CI

`.github/workflows/ci.yaml`, Patchy's shape, on every push: `check` job (`uv sync --locked`, `ruff format --check`, `ruff check`, `ty check`, `pytest`), then `image` job (QEMU, Buildx, GHCR login, tags `latest`/branch/sha, `linux/amd64,linux/arm64`, GHA cache). Action versions as Patchy pins them, with `astral-sh/setup-uv` at `v10.4.2` (it has no floating major tag).

## Other files

`AGENTS.md`, in the style of the ones in Patchy, Bluebird and Saga: what Takedown does, the check commands (`uv sync`, `ruff format`, `ruff check`, `ty check`, `pytest`), the module layout, and the conventions an agent must keep (Python 3.15 only, ruff `ALL` and ty `all = "error"` with no blanket ignores, env vars for runtime settings and config.toml for instances with no setting in both, instances referenced by index, Clyde's `Seperator` spelling is intentional, lowercase Conventional Commits, work on the checked-out branch).

`.env.example`, `config.example.toml`, `README.md` (replaces the TODO stub: description, both config tables, Docker, standalone, development commands, and a note that broad keywords such as "github" match almost every notice through reported URLs), `.gitignore` gains `config.toml`, `takedown.db`, `takedown.db-*`.

## Tests

Synthetic fixtures only (no copied notices), no network:

| Module | Covers |
|---|---|
| `test_config.py` | Env variables, unknown TOML keys, errors reported by instance index |
| `test_config_schema.py` | Committed `config.schema.json` equals the schema generated from the models; `config.example.toml` validates against it; invalid samples are rejected |
| `test_logs.py` | Discord sink added only when the webhook env var is set, default levels, Clyde records filtered |
| `test_notice.py` | Filename kinds and odd names, preamble and question stripping, URL extraction per format |
| `test_matcher.py` | Any/all, filename and body switches, whole word, normalisation, question text excluded |
| `test_github.py` | Loopback HTTP server: headers, token not sent to the raw host, truncated-listing fallback, path encoding |
| `test_database.py` | Atomic seed, repository mismatch, new/duplicate/edited classification, deliveries |
| `test_runner.py` | Silent seed, idle run, rename, new year directory, partial failure then retry, shared webhook, expiry |
| `test_notifier.py` | Payload shape, hostile text within limits, failure classification via loopback server |
| `test_main.py` | Exit codes |

## Verification

1. `uv sync --locked`, `uv run ruff format --check`, `uv run ruff check`, `uv run ty check`, `uv run pytest`.
2. Live run against `github/dmca` with a scratch database: the first run seeds with 2 API requests and sends nothing; the second makes 1 request and finds nothing new.
3. End to end without Discord: point an instance at a local stub HTTP server (kept in the scratchpad, not the repo), delete a day's rows from the scratch database and reset the stored SHAs, run, and inspect the captured payloads (`wait` and `with_components` in the query, empty `allowed_mentions.parse`, text under 4,000, button URL). Rerun to confirm nothing is sent twice. Make the stub return 500, then 404, to confirm retry and webhook-skip behaviour.
4. `docker build`, then run the image as `1000:1000` and as another UID, on a named volume and on a bind mount.
5. Optional: one real send if you provide a test webhook URL.

Work happens on `main`; nothing is committed or pushed until you ask.
