"""Run the two GitHub status handoffs in the live desktop probe."""

import json
import os
import platform
import re
import subprocess
import sys
import time
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener


OWNER = "Ryosuke-Asano"
ACTIONS_BOT = "github-actions[bot]"
REPOSITORY = f"{OWNER}/floorp-actions-qa-probe"
STATUS_WAIT_SECONDS = 150
STATUS_POLL_SECONDS = 6
FIXTURE_WAIT_SECONDS = 15
KEYS = ("Left", "Right")


class RelayError(Exception):
    """A relay failure that can be reported without response or environment data."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Never forward the optional commit-status credential to another URL.
        return None


GITHUB_OPENER = build_opener(NoRedirect())


def required_env(name, pattern):
    value = os.environ.get(name, "")
    if not re.fullmatch(pattern, value):
        raise RelayError(f"Missing or invalid {name}")
    return value


def wait_for_fixture(evidence, stage, session, previous_key):
    path = evidence / f"fixture-{stage}.json"
    deadline = time.monotonic() + FIXTURE_WAIT_SECONDS
    while True:
        try:
            fixture = json.loads(path.read_text(encoding="utf-8"))
            break
        except FileNotFoundError:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RelayError(f"Timed out waiting for the browser to report stage {stage}") from None
            time.sleep(min(0.25, remaining))
        except (OSError, ValueError):
            raise RelayError(f"Could not read browser fixture for stage {stage}") from None

    if not isinstance(fixture, dict) or type(fixture.get("stage")) is not int or fixture["stage"] != stage:
        raise RelayError(f"Invalid browser fixture stage {stage}")
    fixture_session = fixture.get("session")
    if not isinstance(fixture_session, str) or not re.fullmatch(r"[a-f0-9]{32}", fixture_session):
        raise RelayError(f"Invalid browser session at stage {stage}")
    if session is not None and fixture_session != session:
        raise RelayError(f"Browser session changed at stage {stage}")
    if "previous_key" not in fixture or fixture["previous_key"] != previous_key:
        raise RelayError(f"Unexpected previous key in browser fixture at stage {stage}")
    if "key" not in fixture or fixture["key"] not in (KEYS if stage < 3 else (None,)):
        raise RelayError(f"Invalid browser key in fixture at stage {stage}")
    return fixture


def read_statuses(request, timeout):
    try:
        with GITHUB_OPENER.open(request, timeout=timeout) as response:
            statuses = json.load(response)
    except HTTPError as error:
        status = error.code
        rate_limited = status == 429 or (status == 403 and error.headers.get("X-RateLimit-Remaining") == "0")
        error.close()
        if rate_limited:
            raise RelayError("GitHub commit status API rate limit reached") from None
        if 500 <= status <= 599:
            return None
        raise RelayError(f"GitHub commit status API returned HTTP {status}") from None
    except (OSError, HTTPException):
        return None
    except ValueError:
        raise RelayError("Invalid GitHub commit status API response") from None
    if not isinstance(statuses, list):
        raise RelayError("Invalid GitHub commit status API response")
    return statuses


def status_key(statuses, context, target_url, expected_creator):
    # The list endpoint returns newest first. Only consider statuses from the configured writer.
    for status in statuses:
        if not isinstance(status, dict) or status.get("context") != context:
            continue
        creator = status.get("creator")
        login = creator.get("login") if isinstance(creator, dict) else None
        if not isinstance(login, str) or login.casefold() != expected_creator.casefold():
            continue
        if status.get("target_url") != target_url:
            continue
        key = status.get("description")
        if status.get("state") == "success" and key in KEYS:
            return key
        return None
    return None


def wait_for_status(identity, stage, token, expected_creator):
    run_id = identity["run_id"]
    context = f"floorp-qa-relay/{run_id}/{identity['attempt']}/{stage}"
    target_url = f"https://github.com/{REPOSITORY}/actions/runs/{run_id}"
    request = Request(
        f"https://api.github.com/repos/{REPOSITORY}/commits/{identity['sha']}/statuses?per_page=100",
        headers={
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2026-03-10",
            "User-Agent": "floorp-actions-qa-probe",
        },
    )
    if token:
        request.add_header("Authorization", f"Bearer {token}")

    deadline = time.monotonic() + STATUS_WAIT_SECONDS
    reached_api = False
    while (remaining := deadline - time.monotonic()) > 0:
        statuses = read_statuses(request, timeout=min(8, remaining))
        if statuses is not None:
            reached_api = True
            key = status_key(statuses, context, target_url, expected_creator)
            if key is not None:
                return key
        remaining = deadline - time.monotonic()
        if remaining > 0:
            time.sleep(min(STATUS_POLL_SECONDS, remaining))
    if not reached_api:
        raise RelayError(f"GitHub commit status API unavailable during stage {stage}")
    raise RelayError(f"Timed out waiting for a matching GitHub commit status for stage {stage}")


def run_desktop(command, stage):
    env = os.environ.copy()
    env.pop("QA_STATUS_TOKEN", None)
    options = {"creationflags": subprocess.CREATE_NO_WINDOW, "stdout": sys.stdout,
               "stderr": sys.stderr} if os.name == "nt" else {}
    try:
        subprocess.run(command, check=True, timeout=15, env=env, **options)
    except (OSError, subprocess.SubprocessError):
        raise RelayError(f"{command[0]} failed during stage {stage}") from None


def desktop_command(system, operation, window, value):
    if system == "Windows":
        return ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                "scripts/probe-windows.ps1", "-Operation", operation, "-WindowHandle", window, "-Value", str(value)]
    if system == "Darwin":
        return ["bash", "scripts/probe-macos.sh", f"--relay-{operation.lower()}", window, str(value)]
    if system == "Linux":
        if operation == "Capture":
            return ["scrot", str(value)]
        return ["xdotool", "windowactivate", "--sync", window, "key", "--clearmodifiers", value]
    raise RelayError("Unsupported desktop system")


def publish_observation(evidence, identity, fixture, window):
    stage = fixture["stage"]
    folder = evidence / f"relay-stage-{stage}"
    screenshot = folder / "desktop.png"
    try:
        folder.mkdir()
        time.sleep(0.25)  # Allow X11 to paint the stage after the browser reports it.
        run_desktop(desktop_command(identity["system"], "Capture", window, screenshot), stage)
        if screenshot.stat().st_size == 0:
            raise RelayError(f"Empty screenshot for stage {stage}")
        report = {
            **identity,
            "session": fixture["session"],
            "stage": stage,
            "status": "ready" if stage < 3 else "passed",
            "key": fixture["key"],
            "previous_key": fixture["previous_key"],
        }
        temporary = folder / "observation.json.tmp"
        temporary.write_text(json.dumps(report) + "\n", encoding="utf-8")
        temporary.replace(folder / "observation.json")
    except OSError:
        raise RelayError(f"Could not publish evidence for stage {stage}") from None
    print(f"Published relay stage {stage} ({report['status']})", flush=True)


def main():
    try:
        evidence = Path(os.environ.get("QA_EVIDENCE", ""))
        if not evidence.is_absolute() or not evidence.is_dir():
            raise RelayError("QA_EVIDENCE must be an absolute path to an existing directory")
        window = required_env("QA_WINDOW", r"[1-9][0-9]*")
        if os.environ.get("GITHUB_REPOSITORY", "").casefold() != REPOSITORY.casefold():
            raise RelayError("Wrong GitHub repository for the hosted relay probe")
        expected_creator = os.environ.get("QA_RELAY_STATUS_CREATOR", OWNER)
        if expected_creator.casefold() not in (OWNER.casefold(), ACTIONS_BOT):
            raise RelayError("Invalid relay status writer")
        identity = {
            "run_id": required_env("GITHUB_RUN_ID", r"[1-9][0-9]*"),
            "attempt": required_env("GITHUB_RUN_ATTEMPT", r"[1-9][0-9]*"),
            "sha": required_env("GITHUB_SHA", r"[a-f0-9]{40}"),
            "target": required_env("QA_TARGET", r"linux-x64|windows-x64|macos-intel|macos-arm64"),
            "system": platform.system(),
            "architecture": platform.machine(),
        }
        token = os.environ.get("QA_STATUS_TOKEN")
        session = previous_key = None
        for stage in (1, 2, 3):
            fixture = wait_for_fixture(evidence, stage, session, previous_key)
            publish_observation(evidence, identity, fixture, window)
            session = fixture["session"]
            if stage < 3:
                previous_key = wait_for_status(identity, stage, token, expected_creator)
                run_desktop(desktop_command(identity["system"], "Key", window, previous_key), stage)
    except RelayError as error:
        print(f"Relay worker failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
