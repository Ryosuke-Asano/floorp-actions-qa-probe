"""Keep the relay's desktop process alive across artifact upload steps."""

import os
import subprocess
import sys
import time
from pathlib import Path


def wait_for(target, exit_file, timeout=360):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if target.is_file() and target.stat().st_size:
            return True
        if exit_file.is_file():
            break
        time.sleep(1)
    print(f"Floorp relay did not produce {target.name}", file=sys.stderr, flush=True)
    return False


def main():
    runner_temp = Path(os.environ["RUNNER_TEMP"])
    exit_file = runner_temp / "floorp-relay-exit"
    log_file = runner_temp / "floorp-relay.log"
    operation = sys.argv[1]
    if operation == "start":
        if os.name == "nt":
            options = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
        else:
            options = {"start_new_session": True}
        with log_file.open("wb") as log:
            subprocess.Popen([sys.executable, "-u", __file__, "supervise"],
                             stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, **options)
        return 0
    if operation == "supervise":
        options = {"creationflags": subprocess.CREATE_NO_WINDOW, "stdout": sys.stdout,
                   "stderr": sys.stderr} if os.name == "nt" else {}
        try:
            code = subprocess.run([sys.executable, "-u", "scripts/probe.py"], check=False, **options).returncode
        except OSError:
            code = 1
        temporary = exit_file.with_suffix(".tmp")
        temporary.write_text(str(code) + "\n", encoding="utf-8")
        temporary.replace(exit_file)
        return code
    if operation == "wait":
        stage = int(sys.argv[2])
        observation = Path("evidence") / f"relay-stage-{stage}" / "observation.json"
        return 0 if stage in (1, 2, 3) and wait_for(observation, exit_file) else 1
    if operation == "finish":
        if not log_file.is_file():
            return 0
        finished = wait_for(exit_file, exit_file)
        print(log_file.read_text(encoding="utf-8", errors="replace"), flush=True)
        if not finished:
            return 1
        code = exit_file.read_text().strip()
        print(f"Floorp relay process exit code: {code}", flush=True)
        return 0 if code == "0" else 1
    raise SystemExit("Unknown relay job operation")


if __name__ == "__main__":
    raise SystemExit(main())
