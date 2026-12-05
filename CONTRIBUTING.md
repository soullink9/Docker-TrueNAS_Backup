# Contributing

This is a personal project: issues and ideas are welcome, but updates aren't guaranteed.

## Reporting a problem

Open an issue on [GitHub](https://github.com/soullink9/Docker-TrueNAS_Backup/issues) with:

- which part: the container, the Home Assistant blueprint, or the docs;
- versions: the image version (first line of `docker logs truenas-backup`), TrueNAS SCALE on both boxes, Home Assistant;
- what you did and what happened;
- the relevant `docker logs truenas-backup` lines, **with API keys, passwords and webhook IDs removed**.

Security problems go through GitHub's private **Report a vulnerability** instead.

## Development rules

### Versions

- One version for the whole repo, a release date: `YYYY.M.D`, US Eastern time, no leading zeros (`2026.1.5`). A second release on the same day adds `.2`, `.3`, ... Never a suffix such as `-R2`.
- It is written in `VERSION` and as the newest `## <VERSION>` heading in `CHANGELOG.md`; `tools/check.py` fails if they differ. The image gets it only through `--build-arg VERSION` (`scripts/build_image.sh`). The rules live once, in `scripts/release_notes.py`.
- Every change to something that ships or runs (app, Dockerfile, compose example, blueprint, tests, scripts, workflows, pins) is a release. A change to documentation only (`README.md`, `docs/`, the other root `.md` files) is not.
- The blueprint's version, in its `name:` and description, is the release in which it last changed.
- Breaking changes (a renamed setting, a changed volume, a removed feature) need Soul's approval and open the changelog entry with a bold **Breaking:** bullet saying what to do.

### Code and documentation

- Readable over clever; every function, script, workflow step and Dockerfile stage says *why* in a comment.
- The same words for the same things everywhere; the list of what must stay in step is in [docs/Development.md](docs/Development.md#what-must-stay-in-step).
- Docs, comments and `CHANGELOG.md` change in the same commit as the code. Every bug fix adds a test for the situation that caused it.
- Supported: TrueNAS SCALE 25.10+ and Home Assistant 2026.11+ only. No code for older versions.
- Public links point at GitHub (`https://github.com/soullink9/Docker-TrueNAS_Backup`), never at Gitea.

### Privacy and security

- **No telemetry, ever**, direct or transitive, including tools whose telemetry is on by default. A dependency update that brings some in is held back.
- **No new dependency without Soul's approval**: packages, Alpine packages, base or CI images, actions, tools. The approved list is in `tools/check.py`.
- **Pin everything:** images by `tag@sha256:<index digest>`, Python packages with `==`, GitHub actions by commit SHA with the tag in a comment.
- **No secrets** in the repo, the image, a build argument or the logs: environment variables or `*_FILE` at run time only.
- The image runs as uid 10001, read-only, with no capabilities; `/data` is the only writable folder.

### Workflow

- Gitea is the main copy and push-mirrors to GitHub. Work is committed directly on `main`.
- Commit messages are [Conventional Commits](https://www.conventionalcommits.org/): `type(scope): summary` in lower case, imperative, then a short body on what changed and why. Types: `feat fix perf refactor docs test build ci chore`. One logical change per commit.
- No AI attribution trailers (`Co-Authored-By: Claude`, `Claude-Session:`, "Generated with") and no model names. The only trailer is `Co-authored-by:` for a human contributor whose work is applied.
- Turn on the commit-message check in every clone: `git config core.hooksPath tools/git-hooks`.
- GitHub pull requests can't be merged (the mirror would overwrite `main`): a good one is applied on Gitea crediting its author, and the PR closed with thanks.

## Changing things

### Layout

See [docs/Development.md](docs/Development.md#layout).

### Checking a change

All of these must pass before a release. They are exactly the CI steps.

```sh
python3 tools/check.py                                    # offline checks, incl. tests/test_release.py
python3 -m unittest discover -s tests -v                  # unit tests (needs websocket-client), or:
docker build --target app-checks .                        # the unit tests in the image's own Python
scripts/build_image.sh truenas-backup:check               # the platform and version label as in CI
python3 scripts/check_image.py truenas-backup:check "$(python3 scripts/release_notes.py --version)"
scripts/run_smoke_test.sh truenas-backup:check smoke      # read-only, no network, must turn healthy
docker rm -f smoke
```

## Releasing

### The flow

1. Make the change, with its docs, tests and a bullet under `## Unreleased` in `CHANGELOG.md`, and commit it.
2. Run every check above.
3. Set today's date version in `VERSION`, rename `## Unreleased` to `## <VERSION>`, update the pinned example in the docs if any, and commit as `chore: set version to <VERSION>`.
4. Tag: `git tag -a v<VERSION> -m "TrueNAS Backup <VERSION>" -m "<one-sentence summary>"`.
5. Push to Gitea, `main` first or together: `git push origin main v<VERSION>`.

Never move or delete a pushed tag: the mirror would delete it on GitHub too and orphan the published image. Fix forward with a new release. Never create tags or releases on GitHub directly; a GitHub-side Run workflow release (when Gitea is down) must have its tag pushed to Gitea too.

### What each registry gets

| Where | What | When |
|-------|------|------|
| Gitea registry `<gitea>/soullink9/docker-truenas_backup` | `:latest`, `:sha-<commit>` | every push to `main` that passes (`test.yml`) |
| Gitea registry | `:<VERSION>`, `:latest` | each release (`release.yml`) |
| Gitea release `V<VERSION>` | notes + `truenas-backup-<VERSION>.tar.gz` (`docker load`, linux/amd64) | each release |
| `ghcr.io/soullink9/docker-truenas_backup` | the same tags, from the mirrored pushes (`ci.yml`, `release.yml`) | mirror |
| GitHub release `V<VERSION>` | the same notes and file | the mirrored tag |

Release notes come from the version's `CHANGELOG.md` section (`scripts/release_notes.py`). A doc-only push to `main` still runs CI and republishes `:latest` from unchanged code; that is harmless.

### Runner setup

Set once on Gitea:

| What | Where | Why |
|------|-------|-----|
| Docker socket | act_runner `config.yaml`: `container: valid_volumes: [/var/run/docker.sock]` | The image jobs build on the runner's `docker:dind` through its socket. Without it `scripts/check_runner_docker.sh` stops the job with this fix. |
| `REGISTRY_TOKEN` | Actions secret on the repository or on its owner (not another user's account) | A personal access token with **package: Read and Write** and **repository: Read and Write**. Gitea's registry refuses the job's own token. |
| Insecure registry | dind service: `command: ["--insecure-registry=<gitea host>"]` | Only when Gitea is plain HTTP; Docker only talks HTTPS otherwise ("HTTP response to HTTPS client"). |
| `GITEA_INTERNAL_URL` | Actions variable, e.g. `http://gitea-server:3000` | Only when the runner can't reach Gitea's public address; used for fetching code and the release API. The registry push always goes to the public address (Gitea sends Docker there for the sign-in token), so dind must reach it. |
| `REGISTRY_HOST` | Actions variable, optional | The registry host to push to, when it differs from the host of Gitea's own URL. |
| Push mirror | Repository settings > Mirror | "Sync when commits are pushed" on, tags included. |

On GitHub nothing needs setting up: the workflows use the job's own token. Set once by hand: Issues on, Private vulnerability reporting on, Actions with "Read repository contents", Dependabot off, Wiki and Projects off, and the ghcr.io package's visibility to match the repository.
