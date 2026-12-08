"""Check an official Devin CLI bundle and its unauthenticated ACP handshake."""

import asyncio
import hashlib
import json
import os
import platform
import re
import subprocess
import tarfile
import tempfile
import time
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path


MANIFEST_URL = "https://static.devin.ai/cli/current/manifest.json"
MODEL = "swe-2-flash"
EVIDENCE = Path("evidence-acp/acp.json")
MAX_BUNDLE_BYTES = 512 * 1024 * 1024
AUTH_REQUIRED = re.compile(r"authentication required|not logged in|not authenticated|please (?:sign|log) in", re.I)


def platform_target(system, machine):
    architectures = {"amd64": "x86_64", "x86_64": "x86_64", "arm64": "aarch64", "aarch64": "aarch64"}
    systems = {"Windows": "pc-windows", "Linux": "unknown-linux", "Darwin": "apple-darwin"}
    arch = architectures.get(machine.lower())
    if arch is None or system not in systems:
        raise ValueError(f"No native Devin CLI bundle for {system} {machine}")
    return f"{arch}-{systems[system]}"


def official_url(url):
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or parts.netloc != "static.devin.ai" or not parts.path.startswith("/cli/"):
        raise ValueError("Expected an HTTPS bundle URL on static.devin.ai/cli/")
    return url


def install_bundle(root, target, evidence):
    is_windows = target.endswith("-pc-windows")
    if not is_windows and not hasattr(tarfile, "data_filter"):
        raise ValueError("Use Python 3.12 or later to safely unpack the Devin CLI tar bundle")

    # The public installer wrappers use this manifest, then start interactive setup.
    with urllib.request.urlopen(MANIFEST_URL, timeout=15) as response:
        official_url(response.url)
        manifest = json.loads(response.read(1024 * 1024))
    bundle = manifest["platforms"][target]
    url = official_url(bundle["url"])
    expected = bundle["sha256"]
    evidence.update(bundle_version=manifest["version"], bundle_url=url, bundle_sha256=expected)

    archive = root / ("devin.zip" if is_windows else "devin.tar.gz")
    digest = hashlib.sha256()
    deadline = time.monotonic() + 150
    with urllib.request.urlopen(url, timeout=15) as response, archive.open("wb") as output:
        official_url(response.url)
        size = 0
        while chunk := response.read1(1024 * 1024):
            size += len(chunk)
            if size > MAX_BUNDLE_BYTES or time.monotonic() > deadline:
                raise ValueError("Devin CLI bundle download exceeded the time or size limit")
            digest.update(chunk)
            output.write(chunk)
    if digest.hexdigest() != expected:
        raise ValueError("Devin CLI bundle checksum differs from the official manifest")

    destination = root / "install"
    if is_windows:
        with zipfile.ZipFile(archive) as package:
            package.extractall(destination)
    else:
        with tarfile.open(archive) as package:
            # The data filter preserves executable bits and keeps links inside the install.
            package.extractall(destination, filter="data")
    executable = destination / "bin" / ("devin.exe" if is_windows else "devin")
    if not executable.is_file():
        raise ValueError("The official bundle did not contain its expected executable")
    return executable


def clean_environment(root):
    system_paths = {"PATH", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATHEXT", "LANG", "LC_ALL"}
    child = {key: value for key, value in os.environ.items() if key.upper() in system_paths}
    paths = {key: root / key.lower() for key in ("HOME", "USERPROFILE", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
                                                "XDG_CACHE_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "TEMP", "TMP", "TMPDIR")}
    # Windows resolves Known Folders below USERPROFILE even when APPDATA is set.
    windows_data = paths["USERPROFILE"] / "AppData"
    paths["APPDATA"] = windows_data / "Roaming"
    paths["LOCALAPPDATA"] = windows_data / "Local"
    for key, directory in paths.items():
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        child[key] = str(directory)
    return child


async def rpc_response(process):
    request = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": 1,
        "clientCapabilities": {},
        "clientInfo": {"name": "floorp-actions-qa-probe", "version": "1.0.0"},
    }}
    process.stdin.write((json.dumps(request) + "\n").encode("utf-8"))
    await process.stdin.drain()
    while line := await process.stdout.readline():
        response = json.loads(line)
        if isinstance(response, dict) and response.get("id") == 1 and "method" not in response:
            return response
    return None


async def initialize_process(command, environment, cwd, timeout):
    with tempfile.TemporaryFile() as stderr:
        process = await asyncio.create_subprocess_exec(
            *command, cwd=cwd, env=environment, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr
        )
        try:
            response = await asyncio.wait_for(rpc_response(process), timeout=timeout)
            failure = "ACP process closed stdout before replying to initialize"
        except TimeoutError:
            response = None
            failure = f"No ACP initialize response within {timeout} seconds"
        except (BrokenPipeError, ConnectionResetError, ValueError):
            response = None
            failure = "ACP process could not exchange a valid newline-delimited JSON-RPC message"
        finally:
            # A child can otherwise fill its stdout pipe while the parent waits for it to exit.
            process.stdin.close()
            returncode = process.returncode
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
            await asyncio.wait_for(process.communicate(), timeout=5)
            if returncode is None and response is None:
                returncode = process.returncode
        stderr.seek(0)
        diagnostic = stderr.read(8192).decode("utf-8", errors="replace")

    if response is None:
        if AUTH_REQUIRED.search(diagnostic):
            return {"status": "unavailable", "reason": "Devin CLI requires authentication to initialize ACP"}
        return {"status": "failed", "reason": failure, "process_exit_code": returncode,
                "stderr": diagnostic[-1000:].strip()}
    if response.get("jsonrpc") != "2.0":
        return {"status": "failed", "reason": "ACP initialize reply did not use JSON-RPC 2.0"}
    error = response.get("error")
    if isinstance(error, dict):
        if error.get("code") == -32000 or AUTH_REQUIRED.search(str(error.get("message", ""))):
            return {"status": "unavailable", "reason": "Devin CLI requires authentication to initialize ACP"}
        return {"status": "failed", "reason": "ACP initialize returned an error", "rpc_error_code": error.get("code")}
    result = response.get("result")
    if not isinstance(result, dict) or type(result.get("protocolVersion")) is not int or result["protocolVersion"] != 1:
        return {"status": "failed", "reason": "ACP initialize did not negotiate protocol version 1"}
    auth_methods = result.get("authMethods") or []
    return {"status": "passed", "protocol_version": 1,
            "advertised_auth_methods": [method["id"] for method in auth_methods if isinstance(method, dict) and "id" in method]}


def initialize(command, environment, cwd, timeout=25):
    return asyncio.run(initialize_process(command, environment, cwd, timeout))


def main():
    system, arch = platform.system(), platform.machine()
    evidence = {"system": system, "architecture": arch, "manifest_url": MANIFEST_URL,
                "requested_model": MODEL, "authentication_attempted": False, "model_inference": "untested",
                "stage": "install", "status": "failed"}
    try:
        with tempfile.TemporaryDirectory(prefix="floorp-acp-") as directory:
            root = Path(directory)
            target = platform_target(system, arch)
            evidence["target"] = target
            executable = install_bundle(root, target, evidence)
            environment = clean_environment(root)
            workspace = root / "workspace"
            workspace.mkdir()

            evidence["stage"] = "version"
            version = subprocess.run([executable, "--version"], cwd=workspace, env=environment,
                                     stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                                     errors="replace", timeout=15, check=True)
            evidence["cli_version"] = version.stdout.strip()
            if not evidence["cli_version"]:
                raise ValueError("Devin CLI did not print a version")

            evidence["stage"] = "initialize"
            command = [executable, "acp", "--model", MODEL, "--process-model", "in-process"]
            evidence.update(initialize(command, environment, workspace))
    except (KeyError, OSError, ValueError, TypeError, subprocess.SubprocessError, tarfile.TarError, zipfile.BadZipFile) as error:
        evidence.update(status="failed", reason=f"{type(error).__name__}: {str(error)[:350]}")

    EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
    EVIDENCE.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
    print(f"Devin ACP {evidence['stage']} {evidence['status']}. Evidence: {EVIDENCE}")
    if "reason" in evidence:
        print(evidence["reason"])
    return {"passed": 0, "failed": 1, "unavailable": 2}[evidence["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
