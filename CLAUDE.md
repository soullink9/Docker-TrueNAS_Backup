# Rules for AI assistants

Read [CONTRIBUTING.md](CONTRIBUTING.md) first; it is the full rulebook. The short version:

- Gitea is the main copy and GitHub its mirror. Deliver changes as a git bundle (`Docker-TrueNAS_Backup.bundle`, `main` plus tags); never push, open PRs, or call Gitea/GitHub/registry APIs that write.
- Commit directly on `main` as `Soullink <344372660+soullink9@users.noreply.github.com>`, unsigned, Conventional Commits, **no AI trailers** (`Co-Authored-By`, `Claude-Session`, "Generated with") and no model names anywhere in the repo. Enable the hook: `git config core.hooksPath tools/git-hooks`.
- Every code change is a release: date version `YYYY.M.D` (US Eastern, no leading zeros, `.2` for a second release that day) in `VERSION` and the newest `CHANGELOG.md` heading, a `chore: set version to <VERSION>` commit and an annotated tag `v<VERSION>`. Doc-only changes are a plain `docs:` commit, no version.
- No telemetry, ever. No new dependency (package, image, action, tool) without Soul's approval. Pin everything by digest, exact version or commit SHA.
- Image: unprivileged uid 10001, read-only root, no capabilities, `/data` the only writable folder; secrets from env or `*_FILE` only.
- Gitea workflows use no `uses:`; shared steps live in `scripts/` (stdlib Python or bash).
- Supported: TrueNAS SCALE 25.10+ and Home Assistant 2026.11+ only; no legacy code.
- Before delivering: `python3 tools/check.py`, the unit tests, `docker build --target app-checks .`, the image build, `scripts/check_image.py` and `scripts/run_smoke_test.sh`.
- Docs, comments and the changelog change in the same commit as the code. Public links point at https://github.com/soullink9/Docker-TrueNAS_Backup.
