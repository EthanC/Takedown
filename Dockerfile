# syntax=docker/dockerfile:1

FROM python:3.15-alpine AS builder

COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_DEV=1 \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /app

# Install dependencies first so they are cached independently of source changes.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-install-project

COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src

RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-editable


FROM python:3.15-alpine

LABEL org.opencontainers.image.title="Takedown" \
      org.opencontainers.image.description="Watch GitHub's DMCA repository and notify about matching takedown notices via Discord." \
      org.opencontainers.image.source="https://github.com/EthanC/Takedown" \
      org.opencontainers.image.licenses="AGPL-3.0-only"

COPY --from=builder /app/.venv /app/.venv

# Any user may write to /data, so Compose's `user:` works with a named volume.
# A bind-mounted directory must be owned by (or writable for) the chosen UID.
RUN mkdir -p /data && chmod 0777 /data

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    TAKEDOWN_CONFIG=/data/config.toml \
    TAKEDOWN_DATABASE_PATH=/data/takedown.db

USER 1000:1000
WORKDIR /data
VOLUME /data

ENTRYPOINT ["takedown"]
