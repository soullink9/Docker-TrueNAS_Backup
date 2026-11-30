#!/usr/bin/env python3
"""
Checks a built image, or a saved release file, against the rules every
release must meet. Lists every problem, then exits 1 if there were any.

    python3 scripts/check_image.py <image> <version>
    python3 scripts/check_image.py --file <release.tar.gz> <version>

The image: built for PLATFORM; runs as the unprivileged user; declares the
/data volume, a health check and no ports (the app serves nothing); carries
the version and the GitHub source label; no secret-looking environment
variable has a value. The file: a gzipped `docker save` that loads as
truenas-backup:<version>. Standard library only (plus the docker CLI).
"""

from __future__ import annotations

import gzip
import json
import re
import subprocess
import sys
import tarfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from release_notes import LOCAL_IMAGE  # noqa: E402

# Same value as build_image.sh; tools/check.py checks they agree.
PLATFORM = "linux/amd64"

USER_NAMES = {"backup", "10001"}
SOURCE = "https://github.com/soullink9/Docker-TrueNAS_Backup"
SECRET_NAME = re.compile(r"KEY|PASSWORD|TOKEN|SECRET", re.IGNORECASE)

# Public values the base image sets under secret-looking names, with why
# they are fine. (python:3.15 no longer sets GPG_KEY; add it here if a base
# image brings it back.)
PUBLIC_ENV: dict[str, str] = {}


def problems(inspect: dict, version: str) -> list[str]:
    """Everything wrong with one `docker image inspect` entry ([] = good)."""

    found: list[str] = []
    config = inspect.get("Config") or {}
    labels = config.get("Labels") or {}

    platform = f"{inspect.get('Os')}/{inspect.get('Architecture')}"
    if platform != PLATFORM:
        found.append(f"built for {platform}, not {PLATFORM}")

    user = (config.get("User") or "root").split(":")[0]
    if user not in USER_NAMES:
        found.append(f"runs as '{user}', not the unprivileged user backup (10001)")

    if config.get("ExposedPorts"):
        found.append(f"exposes {sorted(config['ExposedPorts'])}; the app serves nothing")

    if "/data" not in (config.get("Volumes") or {}):
        found.append("does not declare the /data volume")

    if not (config.get("Healthcheck") or {}).get("Test"):
        found.append("has no health check")

    if labels.get("org.opencontainers.image.version") != version:
        found.append(f"version label is {labels.get('org.opencontainers.image.version')!r}, not {version!r}")

    if labels.get("org.opencontainers.image.source") != SOURCE:
        found.append(f"source label is {labels.get('org.opencontainers.image.source')!r}, not {SOURCE}")

    for entry in config.get("Env") or []:
        name, _, value = entry.partition("=")
        if SECRET_NAME.search(name) and value and name not in PUBLIC_ENV:
            found.append(f"environment variable {name} has a value baked into the image")

    return found


def file_problems(path: Path, version: str) -> list[str]:
    """Everything wrong with a saved release file ([] = good)."""

    wanted = f"{LOCAL_IMAGE}:{version}"

    try:
        with gzip.open(path) as raw, tarfile.open(fileobj=raw) as tar:
            manifest = json.load(tar.extractfile("manifest.json"))
    except (OSError, tarfile.TarError, KeyError, ValueError) as exc:
        return [f"{path} is not a gzipped docker save: {exc}"]

    tags = [tag for image in manifest for tag in image.get("RepoTags") or []]
    if tags != [wanted]:
        return [f"{path} loads as {tags}, not [{wanted!r}]"]
    return []


def main(argv: list[str]) -> int:

    if len(argv) == 3 and argv[0] == "--file":
        found = file_problems(Path(argv[1]), argv[2])
        what = argv[1]
    elif len(argv) == 2:
        image, version = argv
        result = subprocess.run(["docker", "image", "inspect", image], capture_output=True, text=True)
        if result.returncode != 0:
            print(f"::error::cannot inspect {image}: {result.stderr.strip()}", file=sys.stderr)
            return 1
        found = problems(json.loads(result.stdout)[0], version)
        what = image
    else:
        print(__doc__.strip(), file=sys.stderr)
        return 2

    for problem in found:
        print(f"::error::{what}: {problem}", file=sys.stderr)

    if not found:
        print(f"PASS {what}")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
