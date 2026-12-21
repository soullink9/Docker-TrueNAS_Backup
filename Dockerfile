# syntax=docker/dockerfile:1
# TrueNAS Backup: powers a backup TrueNAS on, runs the replication through the
# primary's API, scrubs and checks its pools, powers it off, and tells Home
# Assistant and/or Matrix how it went. No compilers or build tools are needed:
# the app is plain Python with one pure-Python package, so there is no
# separate build stage.

# ---------------------------------------------------------------------------
# 1. runtime: everything the backup cycle needs, and nothing else.
#    The tag is for people, the digest for builds (tools/check.py checks it).
# ---------------------------------------------------------------------------
FROM python:3.15.3-alpine3.25@sha256:f45f653bdb4fe612ace86462b88f185fbcd54d2a000bff80be87fc09e1605732 AS runtime

# Set by the workflows (scripts/build_image.sh); a local build says "dev".
ARG VERSION=dev

LABEL org.opencontainers.image.title="TrueNAS Backup" \
      org.opencontainers.image.source="https://github.com/soullink9/Docker-TrueNAS_Backup" \
      org.opencontainers.image.version="$VERSION" \
      org.opencontainers.image.description="TrueNAS Backup: weekly power-on, ZFS replication, scrub and shutdown of a backup TrueNAS" \
      org.opencontainers.image.licenses="MIT"

# tzdata: the schedules run in the container's TZ.
# ipmitool: powers the backup box on and off through its BMC.
RUN apk add --no-cache tzdata ipmitool

WORKDIR /opt/truenas-backup

# Packages first, so a code change doesn't refetch them. No pip version check:
# it would ask PyPI for newer pips (telemetry rule, tools/check.py).
COPY requirements.txt .
RUN pip install --no-cache-dir --disable-pip-version-check -r requirements.txt

COPY VERSION .
COPY app/ ./

# A fixed unprivileged user. /data is the one writable place (the journal of
# the run in progress, the run history); /tmp is a tmpfs in compose. Everything else is
# read-only at run time, so the image runs with read_only: true.
RUN adduser -S -D -H -u 10001 -G nogroup -s /sbin/nologin backup \
    && mkdir -p /data \
    && chown backup:nogroup /data \
    && printf '#!/bin/sh\nexec python /opt/truenas-backup/backup.py "$@"\n' > /usr/local/bin/backup \
    && chmod 0755 /usr/local/bin/backup
VOLUME /data

# Log lines appear as they are written; no .pyc files (the root is read-only).
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

USER backup

# Unhealthy when the scheduler has stopped or the settings are wrong (see
# healthcheck.py; it uses the image's own Python, there is no curl). A failed
# backup is reported to Home Assistant instead.
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "/opt/truenas-backup/healthcheck.py"]

# Exec form: the scheduler is PID 1 and gets docker stop's SIGTERM.
CMD ["python", "/opt/truenas-backup/scheduler.py"]

# ---------------------------------------------------------------------------
# 2. app-checks: the unit tests, inside the real runtime (same Python, same
#    packages). Not part of the published image; CI runs
#      docker build --target app-checks .
# ---------------------------------------------------------------------------
FROM runtime AS app-checks

COPY tests/ ./tests/
RUN python -m unittest discover -s tests -v

# ---------------------------------------------------------------------------
# 3. The published image (the last stage is the default build target).
# ---------------------------------------------------------------------------
FROM runtime
