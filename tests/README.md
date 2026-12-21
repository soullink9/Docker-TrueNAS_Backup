# Tests

| Suite | Run it | What it checks | What it can't prove |
|-------|--------|----------------|---------------------|
| Unit tests (`test_*.py` except `test_release.py`) | `python -m unittest discover -s tests -v` (needs `websocket-client`), or in the image's own Python: `docker build --target app-checks .` | Settings (including `_FILE` and quotes), the cron parser, the scheduler's queue, resume, UPS retries and `!wake` timer, a whole backup/scrub cycle against fake TrueNAS (with verification, UPS check, history and BMC), power and notify objects, health report, verification and trend sums, BMC output parsing, the Matrix command listener against a fake homeserver, the API client against a fake WebSocket | That a real TrueNAS, BMC, homeserver or Home Assistant answers the way the fakes do: those are only tested on real hardware |
| Release scripts (`test_release.py`) | `python3 tests/test_release.py` (run by `tools/check.py`) | The version rules, changelog parsing, release notes, `check_image.py` against a sample `docker inspect` and a fake release file, `build_image.sh` and `push_image.sh` against a fake `docker`, `publish_gitea_release.py` against a fake Gitea | Real registries and a real Gitea: only CI on Soul's runner and GitHub shows those |
| Offline checks | `python3 tools/check.py` | Version, pins, approved dependencies, telemetry, workflow rules, compose hardening, docs layout, the HEAD commit message | Anything that needs the network or Docker |
| Image check | `python3 scripts/check_image.py <image> <version>` | Platform, user, volume, health check, no ports, labels, no baked-in secrets | How the app behaves |
| Smoke test | `scripts/run_smoke_test.sh <image> <name>` | The image starts read-only with no capabilities and no network, runs as uid 10001, has no setting problems, reads quoted values, and Docker's health check says healthy | A real backup cycle |

`support.py` makes the app's modules importable both from a checkout (`app/`) and inside the image's `app-checks` stage. `test_release.py` is left out of the image (`.dockerignore`), since it tests `scripts/`.
