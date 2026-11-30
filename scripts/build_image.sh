#!/usr/bin/env bash
# Builds the image for the published platform, with its version label.
#
#   scripts/build_image.sh <name:tag> [version]
#
# The version defaults to the repo's (release_notes.py --version), so a build
# outside CI is labelled like the release it would become. Every workflow
# calls this, so Gitea, GitHub and a local check build the same way.
set -euo pipefail

# The one platform this image is published for. check_image.py checks the
# same value, and tools/check.py checks that the two agree.
PLATFORM="linux/amd64"

image="${1:?usage: build_image.sh <name:tag> [version]}"
version="${2:-$(python3 "$(dirname "$0")/release_notes.py" --version)}"

docker build \
  --platform "$PLATFORM" \
  --build-arg VERSION="$version" \
  --tag "$image" \
  "$(dirname "$0")/.."
