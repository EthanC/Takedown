# Takedown

![GitHub Workflow Status](https://img.shields.io/github/actions/workflow/status/EthanC/Takedown/ci.yaml?branch=main) ![Python](https://img.shields.io/badge/python-3.15-blue)

Takedown watches GitHub's [DMCA repository](https://github.com/github/dmca) and notifies about matching takedown notices via Discord.

Each run checks for notices published since the previous run, looks for your keywords in each one, posts a message to the Discord webhooks of every instance that matches, saves its progress, and exits. Run it on a schedule with cron or a systemd timer.

The first run records every notice already published without reporting any, so only notices published afterwards are reported.

## What a notification shows

- The claimant (from the filename) and the kind of notice: takedown notice, counter notice, retraction, or reversal.
- The date GitHub received the notice and when it was published.
- The repositories reported (or, for free-form letters, every repository mentioned).
- Where the original work is available online.
- The keywords that matched, and a button to the notice on GitHub.

Notice text is shown as plain text: links in it are never made clickable under another name, and it cannot mention anyone.

## Setup

A [Discord Webhook](https://support.discord.com/hc/en-us/articles/228383668-Intro-to-Webhooks) is required to receive notifications.

Takedown reads each setting from exactly one place.

**`config.toml`** holds what to look for and where to report it. Copy [`config.example.toml`](config.example.toml) to `config.toml` and edit it. Each `[[instances]]` table is one instance with its own keywords and webhooks. Instances have no names: logs refer to them by position, starting at 0 (`instances[0]`, `instances[1]`, …).

| Instance option    | Description |
| ------------------ | ----------- |
| `enabled`          | Whether this instance is checked. Default `true`. |
| `webhook_urls`     | Discord webhooks matching notices are posted to. Required. A webhook listed by several instances receives each notice once. |
| `keywords`         | Words or phrases to look for, case-insensitively. Required. |
| `require_all`      | `true`: every keyword must match, in the filename or the body. `false`: any one is enough. Default `false`. |
| `match_filename`   | Look in the filename, as written and with hyphens as spaces, so `take-two` and `take two` both match `2026-12-03-take-two.md`. Default `true`. |
| `match_body`       | Look in the text the submitter wrote, including the URLs they reported. GitHub's form questions and its own notes above a notice are never matched. Default `true`. |
| `whole_word`       | `true`: `ea` does not match `team`. Default `false`. |
| `takedown_notices` | Report takedown notices. Default `true`. |
| `counter_notices`  | Report counter notices, which dispute a takedown notice. Default `true`. |
| `retractions`      | Report retractions, which withdraw an earlier notice. Default `true`. |
| `reversals`        | Report reversals, which undo an earlier notice. Default `true`. |

```toml
[[instances]]
webhook_urls = ["https://discord.com/api/webhooks/XXXXXXXX/XXXXXXXX"]
keywords = ["take-two", "rockstar"]

[[instances]]
webhook_urls = ["https://discord.com/api/webhooks/YYYYYYYY/YYYYYYYY"]
keywords = ["nintendo", "emulator"]
require_all = true
```

Broad keywords such as `github` match almost every notice, because most notices quote github.com URLs. Keywords shorter than three characters match inside other words unless `whole_word` is on, and Takedown warns about them.

[`config.schema.json`](config.schema.json) describes `config.toml`. `config.example.toml` starts with a `#:schema` line, so editors using [Taplo](https://taplo.tamasfe.dev/) or Even Better TOML validate and complete `config.toml` as you type. `takedown --schema` prints the same schema.

**Environment variables** hold runtime settings. Set them directly, or copy [`.env.example`](.env.example) to `.env`.

| Variable                           | Description |
| ---------------------------------- | ----------- |
| `TAKEDOWN_CONFIG`                  | Path to `config.toml`. Default `config.toml`. |
| `TAKEDOWN_DATABASE_PATH`           | SQLite database location. Default `takedown.db`. |
| `TAKEDOWN_GITHUB_REPOSITORY`       | `owner/name` of the DMCA repository. Default `github/dmca`. |
| `TAKEDOWN_GITHUB_TOKEN`            | Optional GitHub token (no scopes needed). Raises the API limit from 60 to 5,000 requests per hour. |
| `TAKEDOWN_LOG_LEVEL`               | Console [log level](https://loguru.readthedocs.io/en/stable/api/logger.html). Default `INFO`. |
| `TAKEDOWN_LOG_DISCORD_WEBHOOK_URL` | Discord Webhook URL to forward log events to. |
| `TAKEDOWN_LOG_DISCORD_LEVEL`       | Minimum level forwarded to Discord. Default `WARNING`. |

A variable set to an empty string counts as unset.

A run with nothing new makes one GitHub API request. Otherwise it makes two, plus one per changed year directory (usually one), plus one per matching notice. Notice contents come from `raw.githubusercontent.com`, which does not count against the limit. Without a token, running every five minutes or less often stays within 60 requests per hour.

### Delivery and failures

Takedown exits with status 0 when a run completes, even if some messages could not be delivered, and 1 when the run itself fails (invalid configuration, an unusable database, a GitHub error, or GitHub unavailable).

GitHub being down, unreachable, or rate limiting Takedown counts as unavailable:

- Timeouts, connection failures, and server errors are retried 3 times with a growing delay (at most about 30 seconds each) before a request fails.
- When GitHub asks Takedown to slow down for a minute or less (a secondary rate limit), it waits and tries again, up to twice. A longer wait, or the hourly limit being used up, fails the request; set `TAKEDOWN_GITHUB_TOKEN` to raise the hourly limit.
- Once GitHub is unavailable, the run stops and leaves everything it had not done, including notices it had not processed, for the next run. If only looking up when a notice was published fails, the notice is still sent and shows when Takedown detected it instead.
- Outages are logged to the console only, until 3 runs in a row have found GitHub unavailable. That run logs an error, which is forwarded to Discord, and the first run after GitHub is back logs a warning saying so.

A notice is delivered to each matching webhook once. Messages that fail to send are retried on the next run:

- Discord unreachable, a server error, or rate limiting: the notice stays pending.
- A webhook that is invalid or was deleted (HTTP 401, 403, or 404) is skipped for the rest of the run, and its notices stay pending, so a typo in `config.toml` loses nothing once fixed.
- A message Discord rejects (HTTP 400 or 413) is sent again with only the heading and button. If that is rejected too, the notice is marked failed.

A notice still undelivered a week after it was found is given up with an error. Errors are logged, and forwarded to Discord when `TAKEDOWN_LOG_DISCORD_WEBHOOK_URL` is set.

### Docker (Recommended)

Images are published to the GitHub Container Registry for `linux/amd64` and `linux/arm64`. Takedown reads `config.toml` from, and stores `takedown.db` in, the `/data` volume. The image runs as UID and GID 1000; set `user:` to run as another.

Place your `config.toml` in `./data`, then adapt this `compose.yaml`:

```yaml
services:
  takedown:
    container_name: takedown
    image: ghcr.io/ethanc/takedown:latest
    user: 1000:1000
    environment:
      TAKEDOWN_LOG_LEVEL: INFO
      # TAKEDOWN_GITHUB_TOKEN: github_pat_XXXXXXXX
    volumes:
      - ./data:/data
```

Takedown runs once and exits, so schedule it, for example every 10 minutes with cron:

```cron
*/10 * * * * cd /path/to/takedown && flock -n .takedown.lock docker compose run --rm takedown
```

- Mount the directory, not the database file: SQLite writes a journal file next to it.
- A bind-mounted directory must be owned by, or writable for, the UID in `user:` (`sudo chown -R 1000:1000 ./data`). A named volume works with any UID.
- Don't let runs overlap (`flock` above, or a systemd timer, which never starts a service that is still running).
- Keep `takedown.db` between runs. Without it, every run is a first run and reports nothing; Takedown logs a warning each time this happens.

### Standalone

Takedown requires [Python 3.15](https://www.python.org/) and [uv](https://github.com/astral-sh/uv).

1. Install dependencies: `uv sync --no-dev`
2. Copy `config.example.toml` to `config.toml` and fill it in. Optionally copy `.env.example` to `.env` to change runtime settings.
3. Run Takedown: `uv run takedown`

## Development

See [AGENTS.md](AGENTS.md) for the project layout and conventions.

```sh
uv sync
uv run ruff format && uv run ruff check && uv run ty check && uv run pytest
```

After changing the configuration models, regenerate the schema with `uv run takedown --schema > config.schema.json`; a test fails while it is stale.
