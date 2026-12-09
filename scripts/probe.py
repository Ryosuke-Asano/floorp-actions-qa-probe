import hashlib
import json
import os
import platform
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import relay_fixture


TAG = "v12.21.4"
RELEASE_URL = f"https://github.com/Floorp-Projects/Floorp/releases/download/{TAG}"
ASSETS = {
    "windows-x64": "floorp-windows-x86_64.installer.exe",
    "linux-x64": "floorp-linux-x86_64.tar.xz",
    "linux-arm64": "floorp-linux-aarch64.tar.xz",
    "macos-intel": "floorp-macOS-universal.dmg",
    "macos-arm64": "floorp-macOS-universal.dmg",
}
DRIVERS = {
    "Windows": ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "scripts/probe-windows.ps1"],
    "Linux": ["xvfb-run", "-a", "-s", "-screen 0 1280x800x24", "bash", "scripts/probe-linux.sh"],
    "Darwin": ["bash", "scripts/probe-macos.sh"],
}
PAGE = b"""<!doctype html>
<meta charset="utf-8">
<title>Floorp runner probe</title>
<style>body{margin:10vh auto;max-width:36rem;font:24px system-ui}button{font:inherit;padding:1rem}</style>
<h1>Floorp runner probe</h1>
<button type="button" autofocus>Activate probe</button>
<script>
const button = document.querySelector('button');
window.addEventListener('load', () => fetch('/loaded', {method: 'POST'}));
button.addEventListener('click', async (event) => {
  if (!event.isTrusted) return;
  const result = await fetch('/click', {method: 'POST'});
  if (result.ok) {
    button.textContent = 'PASS';
    document.title = 'Floorp runner probe - PASS';
  }
});
</script>
"""


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def fixture_handler(evidence):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != "/":
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(PAGE)

        def do_POST(self):
            if self.path not in ("/loaded", "/click") or not self.headers.get("User-Agent"):
                self.send_error(400)
                return
            name = "page-loaded" if self.path == "/loaded" else "click"
            write_json(evidence / f"{name}.json", {"event": name, "user_agent": self.headers["User-Agent"]})
            self.send_response(204)
            self.end_headers()

    return Handler


def write_profile(profile):
    profile.mkdir()
    preferences = {
        "app.update.auto": False,
        "browser.aboutwelcome.enabled": False,
        "browser.shell.checkDefaultBrowser": False,
        "browser.startup.firstrunSkipsHomepage": True,
        "browser.startup.homepage_override.mstone": "ignore",
        "datareporting.policy.dataSubmissionPolicyBypassNotification": True,
        "toolkit.telemetry.reportingpolicy.firstRun": False,
    }
    lines = [f"user_pref({json.dumps(key)}, {json.dumps(value)});" for key, value in preferences.items()]
    (profile / "user.js").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    relay = os.environ.get("QA_AGENT") == "relay"
    target = os.environ["QA_TARGET"]
    asset = ASSETS[target]
    evidence = Path("evidence").resolve()
    evidence.mkdir()
    result = {
        "target": target,
        "runner": os.environ["QA_RUNNER"],
        "os": platform.system(),
        "architecture": platform.machine(),
        "floorp_release": TAG,
        "asset": asset,
        "status": "fail",
    }
    try:
        with tempfile.TemporaryDirectory(prefix="floorp-runner-probe-", dir=os.environ.get("RUNNER_TEMP")) as directory:
            work = Path(directory)
            installer = work / asset
            result["stage"] = "download"
            subprocess.run(
                ["curl", "--fail", "--silent", "--show-error", "--location", "--retry", "2",
                 "--max-time", "180", "--output", str(installer), f"{RELEASE_URL}/{asset}"],
                check=True,
                timeout=220,
                env={key: value for key, value in os.environ.items()
                     if key not in ("WINDSURF_API_KEY", "QA_STATUS_TOKEN")},
            )
            with installer.open("rb") as file:
                result["asset_sha256"] = hashlib.file_digest(file, "sha256").hexdigest()
            write_profile(work / "profile")

            result["stage"] = "desktop"
            handler = (relay_fixture.fixture_handler if relay else fixture_handler)(evidence)
            options = {"creationflags": subprocess.CREATE_NO_WINDOW, "stdout": sys.stdout,
                       "stderr": sys.stderr} if relay and os.name == "nt" else {}
            with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
                worker = threading.Thread(target=server.serve_forever, daemon=True)
                worker.start()
                try:
                    subprocess.run(
                        DRIVERS[platform.system()],
                        check=True,
                        timeout=540,
                        env={
                            **os.environ,
                            "QA_INSTALLER": str(installer),
                            "QA_URL": f"http://127.0.0.1:{server.server_port}/",
                            "QA_WORK": str(work),
                            "QA_EVIDENCE": str(evidence),
                            "QA_PYTHON": sys.executable,
                        },
                        **options,
                    )
                finally:
                    server.shutdown()
                    worker.join()

            result["stage"] = "evidence"
            expected = ("page-loaded.json", "relay-stage-3/observation.json", "relay-stage-3/desktop.png") if relay else (
                "page-loaded.json", "click.json", "desktop.png",
            )
            for name in expected:
                if not (evidence / name).is_file() or not (evidence / name).stat().st_size:
                    raise RuntimeError(f"Missing evidence: {name}")
        result["status"] = "pass"
    except Exception as error:
        result["error"] = str(error)
        raise
    finally:
        write_json(evidence / "result.json", result)
        print(json.dumps(result, indent=2), flush=True)


if __name__ == "__main__":
    main()
