#!/usr/bin/env bash
# Signs in to a registry, tags the local image there, pushes each tag and
# removes the local registry tags again.
#
#   scripts/push_image.sh gitea|github <local image> <tag>...
#
#   gitea   <REGISTRY_HOST or the host of GITHUB_SERVER_URL>/<owner>/<repo>
#   github  ghcr.io/<owner>/<repo>
#
# Needs REGISTRY_TOKEN (Gitea: the REGISTRY_TOKEN Actions secret, a personal access
# token; GitHub: the job's GITHUB_TOKEN) and GITHUB_REPOSITORY. The user is
# REGISTRY_USER, else GITHUB_ACTOR. Prints the fix for the usual failures: a
# missing token, a refused token, and a plain-HTTP Gitea.
set -euo pipefail

forge="${1:?usage: push_image.sh gitea|github <local image> <tag>...}"
local_image="${2:?usage: push_image.sh gitea|github <local image> <tag>...}"
shift 2
[ "$#" -gt 0 ] || { echo "::error::push_image.sh needs at least one tag" >&2; exit 2; }

: "${GITHUB_REPOSITORY:?GITHUB_REPOSITORY is not set}"
repository="${GITHUB_REPOSITORY,,}"          # registries refuse upper case

case "$forge" in
  github)
    registry="ghcr.io"
    ;;
  gitea)
    # Gitea's registry lives on its public address: Gitea sends Docker there
    # for the sign-in token whatever address is used, so GITEA_INTERNAL_URL
    # is no use here.
    registry="${REGISTRY_HOST:-${GITHUB_SERVER_URL:?GITHUB_SERVER_URL is not set}}"
    registry="${registry#*://}"
    registry="${registry%%/*}"
    ;;
  *)
    echo "::error::push_image.sh: the forge is gitea or github, not '$forge'" >&2
    exit 2
    ;;
esac

if [ -z "${REGISTRY_TOKEN:-}" ]; then
  if [ "$forge" = gitea ]; then
    echo "::error::No REGISTRY_TOKEN. Add a Gitea personal access token (package: Read and Write, repository: Read and Write) as the Actions secret REGISTRY_TOKEN on this repository or on its owner (not on another user's account). Gitea's registry refuses the job's own token." >&2
  else
    echo "::error::No REGISTRY_TOKEN: the workflow must pass secrets.GITHUB_TOKEN with packages: write." >&2
  fi
  exit 1
fi

user="${REGISTRY_USER:-${GITHUB_ACTOR:-}}"
target="$registry/$repository"

# --password-stdin keeps the token out of the process list and the log.
if ! login="$(printf '%s' "$REGISTRY_TOKEN" | docker login "$registry" -u "$user" --password-stdin 2>&1)"; then
  echo "$login" >&2
  case "$login" in
    *"HTTP response to HTTPS client"*)
      echo "::error::$registry speaks plain HTTP. Start the runner's docker:dind with command: [\"--insecure-registry=$registry\"] (CONTRIBUTING.md, 'Runner setup')." >&2 ;;
    *unauthorized*|*denied*|*401*|*403*)
      echo "::error::$registry refused the token. For Gitea, REGISTRY_TOKEN must be a personal access token with package Read and Write; the job's own token is always refused." >&2 ;;
    *)
      echo "::error::Signing in to $registry failed; see the message above." >&2 ;;
  esac
  exit 1
fi

status=0
for tag in "$@"; do
  docker tag "$local_image" "$target:$tag"
  if docker push "$target:$tag"; then
    echo "Pushed $target:$tag"
  else
    echo "::error::Pushing $target:$tag failed." >&2
    status=1
  fi
  # Jobs on one runner share its Docker: leave no registry tags behind.
  docker rmi "$target:$tag" >/dev/null 2>&1 || true
done

docker logout "$registry" >/dev/null 2>&1 || true
exit "$status"
