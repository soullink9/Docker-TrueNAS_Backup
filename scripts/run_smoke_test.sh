#!/usr/bin/env bash
# Starts the image the way docker-compose.yml does (read-only, /tmp in
# memory, no capabilities, no new privileges), runs smoke_test.py inside it,
# then waits for Docker's own health check to say healthy.
#
#   scripts/run_smoke_test.sh <image> <container name>
#
# The test runs inside the container (docker exec -i ... python -) with the
# image's own Python, so it works whatever network the CI job is on. The
# container gets no network at all: with these settings it must start, be
# healthy and contact nothing. The caller removes the container
# (docker rm -f <name>), also when this fails.
set -euo pipefail

image="${1:?usage: run_smoke_test.sh <image> <container name>}"
name="${2:?usage: run_smoke_test.sh <image> <container name>}"
here="$(dirname "$0")"

# Settings that pass every check but point at nothing (192.0.2.x is a range
# reserved for documentation), and schedules that never come due soon. The
# quoted password checks that one pair of outer quotes is removed.
docker run -d --name "$name" \
  --read-only --tmpfs /tmp \
  --cap-drop ALL --security-opt no-new-privileges:true \
  --network none \
  -e BACKUP_HOST=192.0.2.20 \
  -e IPMI_HOST=192.0.2.21 -e IPMI_USER=smoke -e 'IPMI_PASSWORD="smoke pass"' \
  -e TRUENAS_URL=wss://192.0.2.10/api/current -e TRUENAS_API_KEY=smoke-key \
  -e REPLICATION_TASKS="Smoke task" \
  -e BACKUP_SCHEDULE="0 1 1 1 *" \
  "$image" >/dev/null

fail() {
  echo "::error::$1" >&2
  echo "--- docker logs $name ---" >&2
  docker logs "$name" >&2 || true
  exit 1
}

docker exec -i "$name" python - < "$here/smoke_test.py" || fail "smoke_test.py failed inside $name"

# The Dockerfile's HEALTHCHECK must leave "starting" and say "healthy".
for _ in $(seq 1 45); do
  health="$(docker inspect --format '{{.State.Health.Status}}' "$name")"
  [ "$health" != "starting" ] && break
  sleep 1
done

[ "$health" = "healthy" ] || fail "the health check says '$health', not healthy"
echo "PASS health check: healthy"
