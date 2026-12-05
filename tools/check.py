#!/usr/bin/env python3
"""
Offline checks for the whole repository: the rules a reviewer would otherwise
have to remember. Standard library only, no network, so it runs anywhere.

    python3 tools/check.py                    every check, then the release-script tests
    python3 tools/check.py --commit-msg FILE  one commit message (the commit-msg hook)

Checks: the version (VERSION = newest CHANGELOG.md heading, a date version);
pins (base and job images by digest, GitHub actions by commit SHA, no actions
in Gitea workflows); the approved dependency list; the platform; no
telemetry; workflow rules; the compose hardening; docs layout; files that
must or must not exist; the HEAD commit message. Prints PASS/FAIL per check
and exits 1 if any failed. What must stay in step: docs/Development.md.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import check_image  # noqa: E402
import release_notes  # noqa: E402

# ---- What is approved (rule: no new dependency without Soul's approval) ----

APPROVED_PACKAGES = {"websocket-client"}           # requirements.txt, pinned with ==
APPROVED_APK = {"tzdata", "ipmitool"}               # the runtime's Alpine packages
APPROVED_IMAGES = {"python", "docker"}              # base image and CI job images
APPROVED_ACTIONS = {"actions/checkout"}             # GitHub only; Gitea uses none

# Packages that report usage or ship telemetry, even as an inert API.
TELEMETRY_PACKAGES = re.compile(
    r"^(opentelemetry|sentry|posthog|mixpanel|segment|analytics|amplitude|datadog|ddtrace|newrelic|"
    r"bugsnag|rollbar|honeybadger|logfire)", re.IGNORECASE)

# Hosts the app must never name: trackers, CDNs, anything outside the user's network.
BANNED_HOSTS = re.compile(
    r"google-analytics|googletagmanager|doubleclick|sentry\.io|segment\.(io|com)|mixpanel|amplitude|"
    r"posthog|datadoghq|newrelic|cdn\.|cdnjs|jsdelivr|unpkg|fonts\.googleapis|fonts\.gstatic",
    re.IGNORECASE)

# The only hosts app code may write into a URL: the local machine, and
# placeholders in examples. Everything else comes from the user's settings.
ALLOWED_URL_HOSTS = {"127.0.0.1", "localhost"}

TELEMETRY_ENV = ('GH_TELEMETRY: "false"', 'DO_NOT_TRACK: "1"')

WORKFLOWS = sorted((ROOT / ".gitea/workflows").glob("*.yml")) + sorted((ROOT / ".github/workflows").glob("*.yml"))

REQUIRED_FILES = [
    "README.md", "ARCHITECTURE.md", "CHANGELOG.md", "CONTRIBUTING.md", "CLAUDE.md", "LICENSE",
    "THIRD_PARTY_NOTICES.md", "Dockerfile", ".dockerignore", "docker-compose.yml", ".env.example",
    ".gitignore", "VERSION", "requirements.txt", "tests/README.md", "tests/test_release.py",
    "tools/git-hooks/commit-msg", ".gitea/workflows/test.yml", ".gitea/workflows/release.yml",
    ".github/workflows/ci.yml", ".github/workflows/release.yml",
    "scripts/release_notes.py", "scripts/build_image.sh", "scripts/check_image.py",
    "scripts/run_smoke_test.sh", "scripts/smoke_test.py", "scripts/push_image.sh",
    "scripts/check_runner_docker.sh", "scripts/publish_gitea_release.py",
]
FORBIDDEN_FILES = [".github/dependabot.yml", ".github/dependabot.yaml", "renovate.json", ".devcontainer", ".vscode"]
DOCKERIGNORE_NEEDS = [".git", ".github", ".gitea", "scripts", "tests/test_release.py", "docs", ".env", "*.env",
                      "**/__pycache__", ".venv"]

COMMIT_HEADER = re.compile(r"^(feat|fix|perf|refactor|docs|test|build|ci|chore)(\([a-z0-9-]+\))?!?: [a-z0-9`].*$")
FORBIDDEN_IN_COMMITS = re.compile(
    r"^(co-authored-by:.*(claude|anthropic)|claude-session:)|generated with|\b(claude-[a-z0-9.-]+|opus|sonnet|haiku)\b",
    re.IGNORECASE | re.MULTILINE)

DIGEST = re.compile(r"@sha256:[0-9a-f]{64}\b")


def read(path: str | Path) -> str:
    return (ROOT / path).read_text()


# ---- the checks: each returns a list of problems ([] = PASS) ---------------

def check_version() -> list[str]:
    try:
        release_notes.repo_version()
    except release_notes.VersionError as exc:
        return [str(exc)]
    return []


def check_blueprint_version() -> list[str]:
    """The blueprint's version is in its name and its description, and they agree."""
    text = read("homeassistant/truenas-backup.yaml")
    name = re.search(r"^  name: .* v([0-9.]+)$", text, re.MULTILINE)
    described = re.search(r"Version ([0-9.]+)\.", text)
    if not name or not described or name.group(1) != described.group(1):
        return ["the blueprint's name and description must carry the same version"]
    return []


def check_pins() -> list[str]:
    problems: list[str] = []
    stages: set[str] = set()

    for line in read("Dockerfile").splitlines():
        match = re.match(r"FROM\s+(?:--platform=\S+\s+)?(\S+)(?:\s+AS\s+(\S+))?", line, re.IGNORECASE)
        if not match:
            continue
        image, stage = match.groups()
        if image not in stages and not DIGEST.search(image):
            problems.append(f"Dockerfile: {image} is not pinned by digest")
        if stage:
            stages.add(stage)

    for path in WORKFLOWS:
        rel = path.relative_to(ROOT)
        for line in path.read_text().splitlines():
            stripped = line.strip()
            if re.match(r"image:[ \t]*\S", stripped) and not DIGEST.search(stripped):
                problems.append(f"{rel}: job image '{stripped[6:].strip()}' is not pinned by digest")
            if re.match(r"-?\s*uses:", stripped):
                if ".gitea/" in str(rel):
                    problems.append(f"{rel}: Gitea workflows use no actions ('{stripped}')")
                elif not re.search(r"@[0-9a-f]{40} # v[0-9.]+$", stripped):
                    problems.append(f"{rel}: '{stripped}' is not pinned by commit SHA with its tag in a comment")
    return problems


def check_approved() -> list[str]:
    problems: list[str] = []

    for line in read("requirements.txt").splitlines():
        line = line.split("#")[0].strip()
        if not line:
            continue
        name = re.split(r"[=<>!~\[ ]", line)[0].lower()
        if name not in APPROVED_PACKAGES:
            problems.append(f"requirements.txt: {name} is not on the approved list")
        if not re.fullmatch(r"[A-Za-z0-9_.-]+==[0-9][0-9A-Za-z.]*", line):
            problems.append(f"requirements.txt: '{line}' is not an exact == pin")

    for match in re.finditer(r"apk add --no-cache ([^\n&\\]+)", read("Dockerfile")):
        for package in match.group(1).split():
            if package not in APPROVED_APK:
                problems.append(f"Dockerfile: apk package {package} is not on the approved list")

    images = re.findall(r"FROM\s+(?:--platform=\S+\s+)?([a-z0-9./-]+):", read("Dockerfile"))
    for path in WORKFLOWS:
        images += re.findall(r"^\s*image:[ \t]*([a-z0-9./-]+):", path.read_text(), re.MULTILINE)
        for action in re.findall(r"uses:\s*([^@\s]+)@", path.read_text()):
            if action not in APPROVED_ACTIONS:
                problems.append(f"{path.relative_to(ROOT)}: action {action} is not on the approved list")
    for image in images:
        if image not in APPROVED_IMAGES:
            problems.append(f"image {image} is not on the approved list")
    return problems


def check_platform() -> list[str]:
    match = re.search(r'^PLATFORM="([^"]+)"', read("scripts/build_image.sh"), re.MULTILINE)
    built = match.group(1) if match else None
    if built != check_image.PLATFORM:
        return [f"build_image.sh builds {built}, check_image.py expects {check_image.PLATFORM}"]
    return []


def check_python_version() -> list[str]:
    """CI's check jobs run the Python the image runs."""
    image = re.search(r"FROM python:([0-9.]+)-", read("Dockerfile"))
    problems = []
    for path in WORKFLOWS:
        for version in re.findall(r"image:\s*python:([0-9.]+)-", path.read_text()):
            if not image or version != image.group(1):
                problems.append(f"{path.relative_to(ROOT)} runs Python {version}, the image {image and image.group(1)}")
    return problems


def check_no_telemetry() -> list[str]:
    problems: list[str] = []

    for path in WORKFLOWS:
        text = path.read_text()
        top_env = re.search(r"^env:\n((?:  .*\n|\s*\n)+)", text, re.MULTILINE)
        for line in TELEMETRY_ENV:
            if not top_env or line not in top_env.group(1):
                problems.append(f"{path.relative_to(ROOT)}: top-level env lacks {line}")

    for line in read("Dockerfile").splitlines():
        if "pip install" in line and "--disable-pip-version-check" not in line:
            problems.append("Dockerfile: pip install without --disable-pip-version-check")

    for line in read("requirements.txt").splitlines():
        if TELEMETRY_PACKAGES.match(line.strip()):
            problems.append(f"requirements.txt: {line.strip()} is a telemetry package")

    for path in sorted((ROOT / "app").glob("*.py")):
        text = path.read_text()
        if BANNED_HOSTS.search(text):
            problems.append(f"{path.relative_to(ROOT)} names a tracking or CDN host")
        for host in re.findall(r"\b(?:https?|wss?)://([A-Za-z0-9][A-Za-z0-9.-]*)", text):
            if host not in ALLOWED_URL_HOSTS:
                problems.append(f"{path.relative_to(ROOT)} names the outside host {host}")
    return problems


def check_workflows() -> list[str]:
    problems: list[str] = []

    for path in WORKFLOWS:
        rel = path.relative_to(ROOT)
        text = path.read_text()
        if not re.search(r"^defaults:\n  run:\n    shell: bash$", text, re.MULTILINE):
            problems.append(f"{rel}: no top-level 'defaults: run: shell: bash'")
        runs_on_prs = re.search(r"^  pull_request", text, re.MULTILINE)
        if runs_on_prs and re.search(r"uses:\s*actions/checkout@", text):
            problems.append(f"{rel}: runs on pull requests, so it fetches with plain git, not actions/checkout")
        if re.search(r"uses:\s*actions/checkout@", text) and "persist-credentials: false" not in text:
            problems.append(f"{rel}: actions/checkout without persist-credentials: false")
        fetches = text.count("git init -q .")
        if text.count('git config --global --add safe.directory "$PWD"') != fetches:
            problems.append(f"{rel}: every plain-git fetch must mark the workspace safe.directory first "
                            "(job containers run as another user: 'dubious ownership')")
        if ".github/" in str(rel) and not re.search(r"^permissions:", text, re.MULTILINE):
            problems.append(f"{rel}: no top-level permissions")
    return problems


# The one Gitea secret the workflows read: Soul's runner already has it under
# this name (2026-12-05). The scripts read it from the same-named variable.
GITEA_SECRET = "REGISTRY_TOKEN"


def check_gitea_secret() -> list[str]:
    """Every Gitea workflow passes secrets.REGISTRY_TOKEN and no other secret."""
    problems = []
    for path in sorted((ROOT / ".gitea/workflows").glob("*.yml")):
        names = set(re.findall(r"secrets\.([A-Z0-9_]+)", path.read_text()))
        if names != {GITEA_SECRET}:
            problems.append(f"{path.relative_to(ROOT)} reads secrets {sorted(names)}, expected only {GITEA_SECRET}")
    return problems


def check_compose() -> list[str]:
    text = read("docker-compose.yml")
    needed = ["read_only: true", "tmpfs: [/tmp]", "cap_drop: [ALL]", 'no-new-privileges:true', ":/data",
              "ghcr.io/soullink9/docker-truenas_backup:latest", "pull_policy: always"]
    return [f"docker-compose.yml lacks '{item}'" for item in needed if item not in text]


def check_docs() -> list[str]:
    problems: list[str] = []
    readme = read("README.md")

    if not readme.startswith("# Disclosure\n"):
        problems.append("README.md must start with '# Disclosure'")

    for page in sorted((ROOT / "docs").glob("*.md")):
        if not re.fullmatch(r"[A-Z][A-Za-z0-9]*(-[A-Za-z0-9]+)*\.md", page.name):
            problems.append(f"docs/{page.name}: file names are Title-Case-With-Hyphens.md")
        if not page.read_text().startswith("# "):
            problems.append(f"docs/{page.name} does not start with '# Title'")
        if f"docs/{page.name}" not in readme:
            problems.append(f"docs/{page.name} is not linked from README.md")

    for text_file in ["README.md", "CONTRIBUTING.md", "ARCHITECTURE.md", *[f"docs/{p.name}" for p in (ROOT / "docs").glob("*.md")]]:
        if re.search(r"https?://[^)\s]*gitea\.[a-z]", read(text_file)):
            problems.append(f"{text_file} links to Gitea; public links point at GitHub")
    return problems


def check_files() -> list[str]:
    problems = [f"{name} is missing" for name in REQUIRED_FILES if not (ROOT / name).exists()]
    problems += [f"{name} must not be in the repo" for name in FORBIDDEN_FILES if (ROOT / name).exists()]
    ignored = set(read(".dockerignore").split())
    problems += [f".dockerignore lacks {entry}" for entry in DOCKERIGNORE_NEEDS if entry not in ignored]
    return problems


def commit_message_problems(message: str) -> list[str]:
    """A Conventional Commits header, and no AI attribution or model names."""

    lines = [line for line in message.splitlines() if not line.startswith("#")]
    header = lines[0] if lines else ""
    problems = []

    if not COMMIT_HEADER.match(header):
        problems.append(f"'{header}' is not '<type>(<scope>): <lower-case summary>' "
                        "(types: feat fix perf refactor docs test build ci chore)")
    if FORBIDDEN_IN_COMMITS.search("\n".join(lines)):
        problems.append("no AI attribution trailers or model names in commits (CONTRIBUTING.md)")
    return problems


def check_head_commit() -> list[str]:
    result = subprocess.run(["git", "-C", str(ROOT), "log", "-1", "--format=%B"], capture_output=True, text=True)
    if result.returncode != 0:
        return []          # not a git checkout (e.g. a source archive): nothing to check
    return commit_message_problems(result.stdout)


def check_release_scripts() -> list[str]:
    result = subprocess.run([sys.executable, str(ROOT / "tests/test_release.py")], capture_output=True, text=True)
    print(result.stdout.rstrip())
    return [] if result.returncode == 0 else ["tests/test_release.py failed:\n" + result.stderr[-2000:]]


CHECKS = [check_version, check_blueprint_version, check_pins, check_approved, check_platform,
          check_python_version, check_no_telemetry, check_workflows, check_gitea_secret, check_compose, check_docs,
          check_files, check_head_commit, check_release_scripts]


def main(argv: list[str]) -> int:

    if len(argv) == 2 and argv[0] == "--commit-msg":
        problems = commit_message_problems(Path(argv[1]).read_text())
        for problem in problems:
            print(f"commit-msg: {problem}", file=sys.stderr)
        return 1 if problems else 0

    failed = 0
    for check in CHECKS:
        problems = check()
        print(("PASS " if not problems else "FAIL ") + check.__name__)
        for problem in problems:
            print(f"  ::error::{problem}")
        failed += bool(problems)

    print(f"{len(CHECKS) - failed} of {len(CHECKS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
