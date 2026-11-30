"""
Smoke test, run INSIDE the started container by run_smoke_test.sh:

    docker exec -i <name> python - < scripts/smoke_test.py

Uses only the image's own Python and standard library. With the settings
run_smoke_test.sh passes (valid, pointing at nothing), it checks that the
container runs as its unprivileged user, cannot write outside /data and
/tmp, started its scheduler with no setting problems, reads settings the
forgiving way, and that the healthcheck and the manual `backup` command work.
Prints PASS/FAIL per check and exits 1 if any failed.
"""

import json
import os
import subprocess
import sys
import time

APP = "/opt/truenas-backup"
sys.path.insert(0, APP)

failures = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + (f": {detail}" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def writable(path):
    try:
        with open(path, "w") as fh:
            fh.write("x")
        os.remove(path)
        return True
    except OSError:
        return False


# The scheduler writes its first status at once; allow a slow start.
status_file = "/tmp/truenas-backup/health.json"
for _ in range(20):
    if os.path.exists(status_file):
        break
    time.sleep(1)

check("runs as uid 10001, not root", os.getuid() == 10001, f"uid {os.getuid()}")
check("the image's files are read-only", not writable(f"{APP}/smoke"))
check("/data is writable", writable("/data/smoke"))
check("/tmp is writable", writable("/tmp/smoke"))

try:
    with open(status_file) as fh:
        status = json.load(fh)
except (OSError, ValueError) as exc:
    status = {}
    check("the scheduler writes its status", False, str(exc))

with open(f"{APP}/VERSION") as fh:
    version = fh.read().strip()

check("the scheduler reports the image's version", status.get("version") == version,
      f"{status.get('version')} != {version}")
check("no setting problems", status.get("problems") == [], str(status.get("problems")))
check("a backup is scheduled", bool(status.get("next_run")))

import settings  # noqa: E402  (the app's own module, from APP)

s, problems = settings.load()
check("outer quotes are removed from values", s.ipmi_password == "smoke pass", repr(s.ipmi_password))
check("the data folder is /data", s.data_dir == "/data", s.data_dir)

health = subprocess.run(["python", f"{APP}/healthcheck.py"], capture_output=True, text=True)
check("healthcheck.py says healthy", health.returncode == 0, health.stdout.strip())

manual = subprocess.run(["backup", "--help"], capture_output=True, text=True)
check("`backup --help` works", manual.returncode == 0, manual.stderr.strip())

check("no .pyc files are written", not any(
    name.endswith(".pyc") for _, _, files in os.walk(APP) for name in files))

sys.exit(1 if failures else 0)
