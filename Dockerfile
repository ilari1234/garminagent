# syntax=docker/dockerfile:1

# Base images are pinned by digest (tags can be moved); Dependabot keeps them current.
# The uv version must equal `required-version` in pyproject.toml, or the build fails.
FROM ghcr.io/astral-sh/uv:0.13.10@sha256:a3ea1357342c1a4bf9a0c53a3deb1b55379aefa037338d8113d5771efa01774f AS uv

# --- build: resolve the locked environment with uv ---
FROM python:3.15-slim@sha256:65a65fc7b30b06cb6df4930fd4650697cb23f4c2698ab81fc87e4b031bc36928 AS builder
COPY --from=uv /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /app

# Dependencies first, so code changes don't invalidate this layer.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-dev --no-install-project

COPY pyproject.toml uv.lock README.md ./
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable

# --- runtime: just Python and the virtualenv, running as non-root ---
FROM python:3.15-slim@sha256:65a65fc7b30b06cb6df4930fd4650697cb23f4c2698ab81fc87e4b031bc36928
# The app never installs packages at runtime, so drop the base image's pip and its bundled
# wheel: less attack surface, and they carry vendored libraries (urllib3, msgpack, ...) that
# Trivy flags and we can't patch.
# zlib1g comes from trixie-security until the base image ships it: CVE-2026-76844 and
# CVE-2026-85091 are fixed in 1:1.3.dfsg+really1.3.1-1+deb13u1, and the newest
# python:3.15-slim digest (2026-11-05) still has +b1. Drop the apt lines once Dependabot
# bumps the digest to one that has deb13u1 (`dpkg-query -W zlib1g` in the image).
RUN apt-get update \
    && apt-get install --yes --no-install-recommends --only-upgrade zlib1g \
    && rm -rf /var/lib/apt/lists/* \
    && python -m pip uninstall --yes --quiet pip \
    && rm -rf /usr/local/lib/python3.*/ensurepip \
    && groupadd --system app && useradd --system --gid app --home-dir /app app \
    && mkdir /data && chown app:app /data \
    && mkdir -p /app/certs
WORKDIR /app
COPY --from=builder --chown=app:app /app/.venv /app/.venv
# AWS's RDS CA bundle (source and SHA-256 in SECURITY.md), read-only and owned by root. libpq
# uses it through PGSSLROOTCERT for sslmode=verify-full; local compose (no TLS) never reads it.
# /app/certs is made above: COPY --chmod would give a directory it creates the file's mode too.
COPY --chmod=0444 docker/certs/rds-global-bundle.pem /app/certs/rds-global-bundle.pem
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/data \
    LOG_FORMAT=json \
    PGSSLROOTCERT=/app/certs/rds-global-bundle.pem
USER app
VOLUME ["/data"]
ENTRYPOINT ["garminagent"]
CMD ["--help"]
