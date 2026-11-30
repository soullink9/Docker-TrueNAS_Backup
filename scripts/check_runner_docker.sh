#!/bin/sh
# Gitea image jobs: fail fast, with the fix, when the job has no Docker.
#
#   scripts/check_runner_docker.sh
#
# The image jobs use the runner's docker:dind through its socket, mounted by
# the job's `container: volumes:`. A runner that doesn't allow that mount
# starts the job anyway, and every docker command then fails with a vague
# error, so this says what to set instead. Plain sh: it can run before bash
# is installed.
set -eu

if docker version >/dev/null 2>&1; then
  echo "Docker is reachable: $(docker version --format '{{.Server.Version}}' 2>/dev/null || echo unknown)"
  exit 0
fi

echo "::error::No Docker in this job. The image jobs mount /var/run/docker.sock; the runner must allow it: in the act_runner config.yaml, set 'container: valid_volumes: [/var/run/docker.sock]' and restart the runner (CONTRIBUTING.md, 'Runner setup')."
docker version 2>&1 | tail -n 3 || true
exit 1
