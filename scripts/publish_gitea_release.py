#!/usr/bin/env python3
"""
Creates or updates a Gitea release and replaces its files, through Gitea's API.

    python3 scripts/publish_gitea_release.py <tag> <commit> <title> <notes.md> <file>...

Environment: REGISTRY_TOKEN (a personal access token with repository Read and
Write), GITHUB_REPOSITORY (owner/repo) and GITEA_INTERNAL_URL, falling back
to GITHUB_SERVER_URL, for runners that can't reach Gitea's public address.

A release that already exists (made by hand, or by an earlier run of the
same version) is updated rather than failing, and a file with the same name
is replaced, so re-running the release workflow is safe. Standard library only.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from release_notes import VersionError, version_from_tag  # noqa: E402

TIMEOUT = 300  # seconds; the image file is tens of megabytes


class Gitea:
    """The few release endpoints this needs, with the token in a header."""

    def __init__(self, base_url: str, repo: str, token: str):
        self.api = f"{base_url.rstrip('/')}/api/v1/repos/{repo}"
        self.token = token

    def call(self, method: str, path: str, body: bytes | None = None,
             content_type: str = "application/json") -> dict | list | None:

        request = urllib.request.Request(self.api + path, data=body, method=method)
        request.add_header("Authorization", f"token {self.token}")
        request.add_header("Accept", "application/json")
        if body is not None:
            request.add_header("Content-Type", content_type)

        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            raw = response.read()
        return json.loads(raw) if raw else None

    def json(self, method: str, path: str, data: dict) -> dict:
        return self.call(method, path, json.dumps(data).encode())

    def release(self, tag: str, commit: str, title: str, notes: str) -> dict:
        """The release for `tag`, created or brought up to date."""

        try:
            existing = self.call("GET", f"/releases/tags/{urllib.parse.quote(tag)}")
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
            print(f"Creating release {title}")
            return self.json("POST", "/releases", {
                "tag_name": tag, "target_commitish": commit, "name": title, "body": notes,
            })

        print(f"Updating release {title}")
        return self.json("PATCH", f"/releases/{existing['id']}", {"name": title, "body": notes})

    def replace_file(self, release_id: int, path: Path) -> None:
        """Uploads `path`, removing an earlier file of the same name first."""

        for asset in self.call("GET", f"/releases/{release_id}/assets") or []:
            if asset.get("name") == path.name:
                self.call("DELETE", f"/releases/{release_id}/assets/{asset['id']}")

        boundary = uuid.uuid4().hex
        body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="attachment"; filename="{path.name}"\r\n'
            "Content-Type: application/octet-stream\r\n\r\n"
        ).encode() + path.read_bytes() + f"\r\n--{boundary}--\r\n".encode()

        self.call("POST", f"/releases/{release_id}/assets?name={urllib.parse.quote(path.name)}",
                  body, f"multipart/form-data; boundary={boundary}")
        print(f"Uploaded {path.name}")


def main(argv: list[str]) -> int:

    if len(argv) < 4:
        print(__doc__.strip(), file=sys.stderr)
        return 2

    tag, commit, title, notes_file, *files = argv

    try:
        version_from_tag(tag)
    except VersionError as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1

    token = os.environ.get("REGISTRY_TOKEN", "")
    if not token:
        print("::error::No REGISTRY_TOKEN: add a Gitea personal access token (repository: Read and Write) "
              "as an Actions secret on this repository or its owner.", file=sys.stderr)
        return 1

    base = os.environ.get("GITEA_INTERNAL_URL") or os.environ.get("GITHUB_SERVER_URL", "")
    gitea = Gitea(base, os.environ["GITHUB_REPOSITORY"], token)

    try:
        release = gitea.release(tag, commit, title, Path(notes_file).read_text())
        for name in files:
            gitea.replace_file(release["id"], Path(name))
    except urllib.error.HTTPError as exc:
        print(f"::error::Gitea answered HTTP {exc.code} for {exc.url}. 401/403: check REGISTRY_TOKEN's "
              "repository permission. 404: check GITEA_INTERNAL_URL.", file=sys.stderr)
        return 1
    except urllib.error.URLError as exc:
        print(f"::error::Gitea not reached at {base}: {exc.reason}. Set the GITEA_INTERNAL_URL "
              "Actions variable to an address the runner can reach.", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
