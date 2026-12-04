# Takedown

![GitHub Workflow Status](https://img.shields.io/github/actions/workflow/status/EthanC/Takedown/ci.yaml?branch=main) ![Python](https://img.shields.io/badge/python-3.15-blue)

Takedown watches GitHub's [DMCA repository](https://github.com/github/dmca) and notifies about matching takedown notices via Discord.

Each run checks for notices published since the previous run, matches them against your keywords, posts to the Discord webhooks of every matching instance, and exits. The first run records existing notices without reporting them.

![Takedown notification in Discord](.github/images/notification.png)

## Configuration

A [Discord Webhook](https://support.discord.com/hc/en-us/articles/228383668-Intro-to-Webhooks) is required to receive notifications.

### `config.toml`

Copy [`config.example.toml`](config.example.toml) to `config.toml`. Each `[[instances]]` table has its own keywords and webhooks. [`config.schema.json`](config.schema.json) enables validation and completion in editors that support it.

| Option             | Description |
| ------------------ | ----------- |
| `enabled`          | Whether this instance is checked. Default `true`. |
| `webhook_urls`     | Discord webhooks matching notices are posted to. Required. |
| `keywords`         | Words or phrases to look for, case-insensitively. Required. |
| `require_all`      | `true`: every keyword must match. `false`: any one is enough. Default `false`. |
| `match_filename`   | Look in the filename (hyphens also match spaces). Default `true`. |
| `match_body`       | Look in the text the submitter wrote. Default `true`. |
| `whole_word`       | `true`: `ea` does not match `team`. Default `false`. |
| `takedown_notices` | Report takedown notices. Default `true`. |
| `counter_notices`  | Report counter notices. Default `true`. |
| `retractions`      | Report retractions. Default `true`. |
| `reversals`        | Report reversals. Default `true`. |

```toml
[[instances]]
webhook_urls = ["https://discord.com/api/webhooks/XXXXXXXX/XXXXXXXX"]
keywords = ["take-two", "rockstar"]

[[instances]]
webhook_urls = ["https://discord.com/api/webhooks/YYYYYYYY/YYYYYYYY"]
keywords = ["nintendo", "emulator"]
require_all = true
```

### Environment Variables

Set directly, or copy [`.env.example`](.env.example) to `.env`.

| Variable                           | Description |
| ---------------------------------- | ----------- |
| `TAKEDOWN_CONFIG`                  | Path to `config.toml`. Default `config.toml`. |
| `TAKEDOWN_DATABASE_PATH`           | SQLite database location. Default `takedown.db`. |
| `TAKEDOWN_GITHUB_REPOSITORY`       | `owner/name` of the DMCA repository. Default `github/dmca`. |
| `TAKEDOWN_GITHUB_TOKEN`            | Optional GitHub token (no scopes needed). Raises the API limit from 60 to 5,000 requests per hour. |
| `TAKEDOWN_LOG_LEVEL`               | Console [log level](https://loguru.readthedocs.io/en/stable/api/logger.html). Default `INFO`. |
| `TAKEDOWN_LOG_DISCORD_WEBHOOK_URL` | Discord Webhook URL to forward log events to. |
| `TAKEDOWN_LOG_DISCORD_LEVEL`       | Minimum level forwarded to Discord. Default `WARNING`. |

## Deployment

Takedown runs once and exits; schedule it with cron or a systemd timer. Without a token, running every five minutes or less often stays within GitHub's API limit.

### Docker (Recommended)

Images for `linux/amd64` and `linux/arm64` are published to the GitHub Container Registry. Place `config.toml` in `./data`, then adapt this `compose.yaml`:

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

```cron
*/10 * * * * cd /path/to/takedown && flock -n .takedown.lock docker compose run --rm takedown
```

- Mount the directory, not the database file, and make it writable for the `user:` UID (`sudo chown -R 1000:1000 ./data`).
- Keep `takedown.db` between runs, or every run is a first run and reports nothing.
- Don't let runs overlap (`flock` above, or a systemd timer).

### Standalone

Requires [Python 3.15](https://www.python.org/) and [uv](https://github.com/astral-sh/uv).

1. `uv sync --no-dev`
2. Copy `config.example.toml` to `config.toml` and fill it in.
3. `uv run takedown`
