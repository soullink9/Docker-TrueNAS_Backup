#!/usr/bin/env python3
"""
The version rules, in one place, and the release notes.

    python3 scripts/release_notes.py --version
        Prints the repo's version after checking that VERSION and the newest
        CHANGELOG.md heading agree. Workflows that build without releasing
        use it for --build-arg VERSION.

    python3 scripts/release_notes.py <tag> <owner/repo> <out.md>
        Refuses a tag that is not a date version or does not match the code
        and the changelog, writes the release notes to <out.md> and prints
        `version=...` and `title=V...` lines for $GITHUB_OUTPUT.

Versions are release dates, YYYY.M.D without leading zeros, with a fourth
number from 2 for another release on the same day (2026.11.30.2). Tags are
v<version>. Standard library only. tools/check.py imports this module, so the
rules are never written twice.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# The date-version pattern, matched whole (CONTRIBUTING.md, "Versions").
VERSION_PATTERN = r"[0-9]{4}\.(1[0-2]|[1-9])\.(3[01]|[12][0-9]|[1-9])(\.([2-9]|[1-9][0-9]+))?"
VERSION_RE = re.compile(VERSION_PATTERN)
TAG_RE = re.compile(r"[vV]" + VERSION_PATTERN)

# Changelog headings: "## 2026.11.30" now; "## [0.5.0] - 2026-11-29" before
# date versions. Both are read, so old sections keep their form.
HEADING_RE = re.compile(r"^## \[?([0-9][0-9.]*)\]?(?: - [0-9-]+)?\s*$")
UNRELEASED = "## Unreleased"

# The short local name of the image: the release file is <LOCAL_IMAGE>-<version>.tar.gz
# and loads as <LOCAL_IMAGE>:<version>.
LOCAL_IMAGE = "truenas-backup"


class VersionError(Exception):
    """A version, tag or changelog that breaks the rules; the message says which."""


def is_version(text: str) -> bool:
    return VERSION_RE.fullmatch(text) is not None


def version_from_tag(tag: str) -> str:
    """'v2026.11.30' -> '2026.11.30'; anything else is refused before it reaches a file name or an API."""

    if not TAG_RE.fullmatch(tag):
        raise VersionError(f"'{tag}' is not a release tag (v + a date version such as v2026.11.30)")
    return tag[1:]


def changelog_versions(text: str) -> list[str]:
    """Every released version heading in CHANGELOG.md, newest first."""
    return [m.group(1) for line in text.splitlines() if (m := HEADING_RE.match(line))]


def changelog_section(text: str, version: str) -> str:
    """The body of one version's section, without its heading, trimmed."""

    lines: list[str] = []
    inside = False

    for line in text.splitlines():
        if line.startswith("## "):
            match = HEADING_RE.match(line)
            inside = bool(match and match.group(1) == version)
            continue
        if inside:
            lines.append(line)

    body = "\n".join(lines).strip()

    if not body:
        raise VersionError(f"CHANGELOG.md has no section for {version} (add '## {version}')")

    return body


def repo_version(root: Path = ROOT) -> str:
    """The version in VERSION, checked against the newest CHANGELOG.md heading."""

    version = (root / "VERSION").read_text().strip()

    if not is_version(version):
        raise VersionError(f"VERSION is '{version}', not a date version such as 2026.11.30")

    released = changelog_versions((root / "CHANGELOG.md").read_text())

    if not released or released[0] != version:
        newest = released[0] if released else "none"
        raise VersionError(f"VERSION is {version} but the newest CHANGELOG.md heading is {newest}")

    return version


def absolute_links(markdown: str, repo: str, tag: str) -> str:
    """Relative links such as (docs/Configuration.md) point at GitHub at the tag."""

    base = f"https://github.com/{repo}/blob/{tag}/"

    def fix(match: re.Match) -> str:
        target = match.group(1)
        if re.match(r"[a-z]+:|#", target):
            return match.group(0)
        return f"]({base}{target.removeprefix('./').removeprefix('../')})"

    return re.sub(r"\]\(([^)\s]+)\)", fix, markdown)


def release_notes(version: str, repo: str, root: Path = ROOT) -> str:
    """How to get this release, then its changelog section."""

    tag = f"v{version}"
    section = changelog_section((root / "CHANGELOG.md").read_text(), version)
    image = f"ghcr.io/{repo.lower()}:{version}"

    return (
        f"Pull this release:\n\n```sh\ndocker pull {image}\n```\n\n"
        f"Or, without a registry, download `{LOCAL_IMAGE}-{version}.tar.gz` below (linux/amd64) and run "
        f"`docker load -i {LOCAL_IMAGE}-{version}.tar.gz`; it loads as `{LOCAL_IMAGE}:{version}`.\n\n"
        f"Set up and settings: [Getting Started](https://github.com/{repo}/blob/{tag}/docs/Getting-Started.md).\n\n"
        f"## What changed\n\n{absolute_links(section, repo, tag)}\n"
    )


def main(argv: list[str]) -> int:

    try:
        if argv == ["--version"]:
            print(repo_version())
            return 0

        if len(argv) != 3:
            print(__doc__.strip(), file=sys.stderr)
            return 2

        tag, repo, out = argv
        version = version_from_tag(tag)
        code = repo_version()

        if version != code:
            raise VersionError(f"tag {tag} does not match the code's version {code}")

        Path(out).write_text(release_notes(version, repo))
        print(f"version={version}")
        print(f"title=V{version}")
        return 0

    except VersionError as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
