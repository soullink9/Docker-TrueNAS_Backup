#!/usr/bin/env python3
"""
Tests for the release and image scripts in scripts/, without Docker or Gitea:
a fake `docker` on PATH records what the shell scripts run, and a fake Gitea
server answers publish_gitea_release.py.

    python3 tests/test_release.py

Prints PASS/FAIL per check. tools/check.py runs it. Standard library only.
"""

from __future__ import annotations

import gzip
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import check_image  # noqa: E402
import release_notes as rn  # noqa: E402

VERSION = "2026.11.30"


# ---- release_notes.py ------------------------------------------------------

class VersionRules(unittest.TestCase):

    def test_date_versions(self):
        for good in ("2026.11.30", "2026.1.5", "2026.11.30.2", "2026.12.31.10"):
            self.assertTrue(rn.is_version(good), good)
        for bad in ("2026.01.05", "2026.11.30.1", "2026.11.30-R2", "0.5.0", "2026.13.1", "2026.11.32", "v2026.11.30"):
            self.assertFalse(rn.is_version(bad), bad)

    def test_tags(self):
        self.assertEqual(rn.version_from_tag("v2026.11.30.2"), "2026.11.30.2")
        self.assertEqual(rn.version_from_tag("V2026.1.5"), "2026.1.5")
        for bad in ("2026.11.30", "v0.5.0", "v2026.11.30;rm", "v2026.11.30-rc1"):
            with self.assertRaises(rn.VersionError):
                rn.version_from_tag(bad)

    def test_changelog_reads_both_heading_forms(self):
        text = "# Changelog\n\n## Unreleased\n\n- soon\n\n## 2026.11.30\n\n- new\n\n## [0.5.0] - 2026-11-29\n\n- old\n"
        self.assertEqual(rn.changelog_versions(text), ["2026.11.30", "0.5.0"])
        self.assertEqual(rn.changelog_section(text, "2026.11.30"), "- new")
        self.assertEqual(rn.changelog_section(text, "0.5.0"), "- old")
        with self.assertRaises(rn.VersionError):
            rn.changelog_section(text, "2026.12.1")

    def test_version_must_match_changelog(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "CHANGELOG.md").write_text("## 2026.11.30\n\n- x\n")
            (root / "VERSION").write_text("2026.11.30\n")
            self.assertEqual(rn.repo_version(root), "2026.11.30")
            (root / "VERSION").write_text("2026.12.1\n")
            with self.assertRaises(rn.VersionError):
                rn.repo_version(root)
            (root / "VERSION").write_text("2026.01.05\n")
            with self.assertRaises(rn.VersionError):
                rn.repo_version(root)

    def test_links_point_at_github_at_the_tag(self):
        text = rn.absolute_links("[a](docs/X.md) [b](https://x.org) [c](#here)", "soullink9/R", "v1")
        self.assertEqual(text, "[a](https://github.com/soullink9/R/blob/v1/docs/X.md) [b](https://x.org) [c](#here)")

    def test_notes_name_the_image_and_file(self):
        notes = rn.release_notes(rn.repo_version(), "soullink9/Docker-TrueNAS_Backup")
        version = rn.repo_version()
        self.assertIn(f"ghcr.io/soullink9/docker-truenas_backup:{version}", notes)
        self.assertIn(f"truenas-backup-{version}.tar.gz", notes)


# ---- check_image.py ----------------------------------------------------------

def sample_inspect(**config) -> dict:
    """A `docker image inspect` entry shaped like the real image's, with the
    public variables the python:3.15-alpine base image sets."""

    base = {
        "User": "backup",
        "Env": ["PATH=/usr/local/bin:/usr/bin:/bin", "LANG=C.UTF-8", "PYTHON_VERSION=3.15.2",
                "PYTHON_SHA256=8b5536d280142ecf6cdfe15d12a21ba1c65e300bbf7b28a8d0cdb849575797de"],
        "Volumes": {"/data": {}},
        "Healthcheck": {"Test": ["CMD", "python", "/opt/truenas-backup/healthcheck.py"]},
        "Labels": {"org.opencontainers.image.version": VERSION,
                   "org.opencontainers.image.source": check_image.SOURCE},
    }
    base.update(config)
    return {"Os": "linux", "Architecture": "amd64", "Config": base}


class ImageCheck(unittest.TestCase):

    def test_good_image(self):
        self.assertEqual(check_image.problems(sample_inspect(), VERSION), [])

    def test_every_problem_is_listed(self):
        bad = sample_inspect(User="", ExposedPorts={"8080/tcp": {}}, Volumes={}, Healthcheck=None,
                             Env=["API_TOKEN=abc"], Labels={})
        bad["Architecture"] = "arm64"
        text = " ".join(check_image.problems(bad, VERSION))
        for part in ("linux/arm64", "root", "exposes", "/data", "health check", "version label",
                     "source label", "API_TOKEN"):
            self.assertIn(part, text)

    def test_release_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "image.tar.gz"

            def save(tags):
                data = json.dumps([{"RepoTags": tags}]).encode()
                raw = io.BytesIO()
                with tarfile.open(fileobj=raw, mode="w") as tar:
                    info = tarfile.TarInfo("manifest.json")
                    info.size = len(data)
                    tar.addfile(info, io.BytesIO(data))
                path.write_bytes(gzip.compress(raw.getvalue()))

            save([f"truenas-backup:{VERSION}"])
            self.assertEqual(check_image.file_problems(path, VERSION), [])
            save(["truenas-backup:latest"])
            self.assertTrue(check_image.file_problems(path, VERSION))
            path.write_bytes(b"not a tar")
            self.assertTrue(check_image.file_problems(path, VERSION))


# ---- the shell scripts, with a fake docker -------------------------------------

FAKE_DOCKER = """#!/bin/sh
echo "$*" >> "$DOCKER_LOG"
case "$1" in
  login) cat >/dev/null; [ -n "$LOGIN_ERROR" ] && { echo "$LOGIN_ERROR"; exit 1; } ;;
  version) [ -n "$NO_DOCKER" ] && { echo "Cannot connect to the Docker daemon"; exit 1; } ;;
esac
exit 0
"""


class ShellScripts(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        folder = Path(self.dir.name)
        (folder / "docker").write_text(FAKE_DOCKER)
        (folder / "docker").chmod(0o755)
        self.log = folder / "docker.log"
        self.env = dict(os.environ, PATH=f"{folder}:{os.environ['PATH']}", DOCKER_LOG=str(self.log),
                        GITHUB_REPOSITORY="Soullink9/Docker-TrueNAS_Backup",
                        GITHUB_SERVER_URL="https://gitea.example", GITHUB_ACTOR="soullink9")

    def tearDown(self):
        self.dir.cleanup()

    def run_script(self, *args, **env):
        return subprocess.run([str(SCRIPTS / args[0]), *args[1:]], capture_output=True, text=True,
                              env=dict(self.env, **env))

    def calls(self) -> str:
        return self.log.read_text() if self.log.exists() else ""

    def test_build_uses_the_platform_and_version(self):
        result = self.run_script("build_image.sh", "truenas-backup:check", VERSION)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"build --platform linux/amd64 --build-arg VERSION={VERSION} --tag truenas-backup:check",
                      self.calls())

    def test_push_lower_cases_and_cleans_up(self):
        result = self.run_script("push_image.sh", "gitea", "truenas-backup:1", "latest", VERSION,
                                 REGISTRY_TOKEN="t")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.calls()
        self.assertIn("login gitea.example -u soullink9 --password-stdin", calls)
        self.assertIn(f"push gitea.example/soullink9/docker-truenas_backup:{VERSION}", calls)
        self.assertIn("rmi gitea.example/soullink9/docker-truenas_backup:latest", calls)

    def test_push_to_github(self):
        result = self.run_script("push_image.sh", "github", "img", "latest", REGISTRY_TOKEN="t")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("push ghcr.io/soullink9/docker-truenas_backup:latest", self.calls())

    def test_push_explains_a_missing_token(self):
        result = self.run_script("push_image.sh", "gitea", "img", "latest", REGISTRY_TOKEN="")
        self.assertEqual(result.returncode, 1)
        self.assertIn("No REGISTRY_TOKEN", result.stderr)

    def test_push_explains_plain_http(self):
        result = self.run_script("push_image.sh", "gitea", "img", "latest", REGISTRY_TOKEN="t",
                                 LOGIN_ERROR="http: server gave HTTP response to HTTPS client")
        self.assertEqual(result.returncode, 1)
        self.assertIn("--insecure-registry=gitea.example", result.stderr)

    def test_push_explains_a_refused_token(self):
        result = self.run_script("push_image.sh", "gitea", "img", "latest", REGISTRY_TOKEN="t",
                                 LOGIN_ERROR="unauthorized: authentication required")
        self.assertEqual(result.returncode, 1)
        self.assertIn("personal access token", result.stderr)

    def test_runner_without_docker_gets_the_fix(self):
        result = self.run_script("check_runner_docker.sh", NO_DOCKER="1")
        self.assertEqual(result.returncode, 1)
        self.assertIn("valid_volumes", result.stdout)
        self.assertEqual(self.run_script("check_runner_docker.sh").returncode, 0)


# ---- publish_gitea_release.py, against a fake Gitea ----------------------------

class FakeGitea(BaseHTTPRequestHandler):
    """Just enough of Gitea's release API: one repo, releases, assets."""

    releases: dict = {}
    requests: list = []

    def log_message(self, *args):
        pass

    def reply(self, code, data=None):
        body = json.dumps(data).encode() if data is not None else b""
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def handle_any(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        self.requests.append((self.command, self.path, self.headers.get("Authorization")))
        prefix = "/api/v1/repos/soullink9/Docker-TrueNAS_Backup/releases"
        path = self.path.split("?")[0]

        if self.headers.get("Authorization") != "token good":
            return self.reply(401, {"message": "token"})
        if self.command == "GET" and path.startswith(prefix + "/tags/"):
            tag = path.rsplit("/", 1)[1]
            found = [r for r in self.releases.values() if r["tag_name"] == tag]
            return self.reply(200, found[0]) if found else self.reply(404, {})
        if self.command == "POST" and path == prefix:
            data = json.loads(body)
            release = dict(data, id=len(self.releases) + 1, assets=[])
            self.releases[release["id"]] = release
            return self.reply(201, release)

        parts = path[len(prefix) + 1:].split("/")
        release = self.releases[int(parts[0])]
        if self.command == "PATCH":
            release.update(json.loads(body))
            return self.reply(200, release)
        if self.command == "GET" and parts[1:] == ["assets"]:
            return self.reply(200, release["assets"])
        if self.command == "DELETE":
            release["assets"] = [a for a in release["assets"] if str(a["id"]) != parts[2]]
            return self.reply(204)
        if self.command == "POST" and parts[1:] == ["assets"]:
            name = self.path.split("name=")[1]
            release["assets"].append({"id": len(self.requests), "name": name, "size": len(body)})
            return self.reply(201, release["assets"][-1])
        return self.reply(404, {})

    do_GET = do_POST = do_PATCH = do_DELETE = handle_any


class PublishRelease(unittest.TestCase):

    def setUp(self):
        FakeGitea.releases, FakeGitea.requests = {}, []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeGitea)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.dir = tempfile.TemporaryDirectory()
        folder = Path(self.dir.name)
        self.notes = folder / "notes.md"
        self.notes.write_text("notes v1")
        self.file = folder / f"truenas-backup-{VERSION}.tar.gz"
        self.file.write_bytes(b"image")

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.dir.cleanup()

    def publish(self, token="good", tag=f"v{VERSION}"):
        env = dict(os.environ, REGISTRY_TOKEN=token, GITHUB_REPOSITORY="soullink9/Docker-TrueNAS_Backup",
                   GITHUB_SERVER_URL="http://unreachable.invalid",
                   GITEA_INTERNAL_URL=f"http://127.0.0.1:{self.server.server_port}")
        return subprocess.run([sys.executable, str(SCRIPTS / "publish_gitea_release.py"), tag, "abc1234",
                               f"V{VERSION}", str(self.notes), str(self.file)],
                              capture_output=True, text=True, env=env)

    def test_create_then_rerun_updates_and_replaces_the_file(self):
        self.assertEqual(self.publish().returncode, 0)
        self.notes.write_text("notes v2")
        self.file.write_bytes(b"image, rebuilt")
        result = self.publish()
        self.assertEqual(result.returncode, 0, result.stderr)

        (release,) = FakeGitea.releases.values()
        self.assertEqual((release["name"], release["body"], release["target_commitish"]),
                         (f"V{VERSION}", "notes v2", "abc1234"))
        self.assertEqual([(a["name"]) for a in release["assets"]], [self.file.name])
        self.assertGreater(release["assets"][0]["size"], len(b"image, rebuilt"))  # the multipart body

    def test_refused_token_says_what_to_check(self):
        result = self.publish(token="bad")
        self.assertEqual(result.returncode, 1)
        self.assertIn("REGISTRY_TOKEN", result.stderr)

    def test_bad_tag_never_reaches_the_api(self):
        result = self.publish(tag="v1.2.3")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(FakeGitea.requests, [])


# ---- PASS/FAIL per check ----------------------------------------------------------

class PassFail(unittest.TextTestResult):

    def addSuccess(self, test):
        super().addSuccess(test)
        self.stream.writeln(f"PASS {test.id().split('.', 1)[1]}")

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self.stream.writeln(f"FAIL {test.id().split('.', 1)[1]}")

    def addError(self, test, err):
        super().addError(test, err)
        self.stream.writeln(f"FAIL {test.id().split('.', 1)[1]} (error)")


if __name__ == "__main__":
    runner = unittest.TextTestRunner(resultclass=PassFail, verbosity=0, stream=sys.stdout)
    result = runner.run(unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__]))
    sys.exit(0 if result.wasSuccessful() else 1)
