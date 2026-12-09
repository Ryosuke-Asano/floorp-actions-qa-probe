"""Run one Devin ACP turn against the isolated Linux Floorp fixture."""

import asyncio
import json
import os
import platform
import re
import signal
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

from probe_acp import AUTH_REQUIRED, MODEL as MODEL_FAMILY, clean_environment, install_bundle, platform_target


SERVER = "floorp_fixture"
TOOL = "activate_floorp_fixture"
PERMITTED_TOOL = f"mcp__{SERVER}__{TOOL}"
CONTROL = Path(__file__).resolve().with_name("probe_control.py")
GUI_VARS = ("QA_WORK", "QA_EVIDENCE", "QA_WINDOW", "DISPLAY", "XAUTHORITY")
AUTH_KEY = "WINDSURF_API_KEY"
MODEL = f"{MODEL_FAMILY}-medium"
REPORTED_MODELS = (MODEL, MODEL_FAMILY, f"{MODEL_FAMILY}-high", f"{MODEL_FAMILY}-max")
AUTH_ERROR = re.compile(
    r"\b(?:auth required|unauthenticated|unauthorized|invalid (?:api key|credentials?)|HTTP(?: status)? 401)\b",
    re.I,
)
TIMEOUTS = {"initialize": 25, "session/new": 30, "session/prompt": 100}
PROMPT = (
    f"Call the {TOOL} tool from the {SERVER} MCP server once, with no arguments, "
    "to activate the open Floorp test fixture. Use only that tool. "
    "Then briefly report its result."
)


class ProbeError(Exception):
    def __init__(self, reason, *, auth=False, check_stderr=False, code=None):
        super().__init__(reason)
        self.auth = auth
        self.check_stderr = check_stderr
        self.code = code


def object_or_empty(value):
    return value if isinstance(value, dict) else {}


def is_auth_error(message):
    return bool(AUTH_REQUIRED.search(message) or AUTH_ERROR.search(message))


def result_of(response):
    error = response.get("error")
    if isinstance(error, dict):
        code = error.get("code")
        if type(code) is not int or not -(2**31) <= code < 2**31:
            code = None
        if code in (-32000, 401) or is_auth_error(str(error.get("message", ""))):
            raise ProbeError("Devin CLI authentication failed", auth=True, code=code)
        raise ProbeError("ACP returned an RPC error", check_stderr=True, code=code)
    result = response.get("result")
    if not isinstance(result, dict):
        raise ProbeError("ACP reply did not contain a result object")
    return result


def check_model(state, evidence):
    model = None
    config = state.get("configOptions")
    if isinstance(config, list):
        for option in config:
            option = object_or_empty(option)
            if option.get("category") == "model" or option.get("id") == "model":
                model = option.get("currentValue")
                break
    if model is None:
        model = object_or_empty(state.get("models")).get("currentModelId")
    if model is None:
        return
    if model in REPORTED_MODELS:
        evidence["reported_model"] = model
    else:
        evidence.pop("reported_model", None)
    if model == MODEL:
        evidence["model_verification"] = "matched"
    elif model == MODEL_FAMILY:
        evidence["model_verification"] = "family_matched"
    else:
        evidence["model_verification"] = "mismatch"
        raise ProbeError("ACP reported a different or malformed model ID")


async def send(process, message):
    process.stdin.write((json.dumps({"jsonrpc": "2.0", **message}) + "\n").encode("utf-8"))
    await process.stdin.drain()


def permission_denial(params):
    options = params.get("options")
    if isinstance(options, list):
        for kind in ("reject_once", "reject_always"):
            for option in options:
                option = object_or_empty(option)
                if option.get("kind") == kind and isinstance(option.get("optionId"), str):
                    return {"outcome": "selected", "optionId": option["optionId"]}
    return {"outcome": "cancelled"}


async def exchange(process, request_id, method, params, evidence):
    await send(process, {"id": request_id, "method": method, "params": params})
    while line := await process.stdout.readline():
        message = json.loads(line)
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            raise ProbeError("Devin CLI emitted an invalid ACP message")
        operation = message.get("method")
        incoming_id = message.get("id")
        if operation is None and type(incoming_id) is int and incoming_id == request_id:
            return result_of(message)
        if not isinstance(operation, str):
            continue
        incoming_params = object_or_empty(message.get("params"))
        if type(incoming_id) in (int, str):
            if operation == "session/request_permission":
                evidence["permission_requests_denied"] += 1
                outcome = permission_denial(incoming_params)
                await send(process, {"id": incoming_id, "result": {"outcome": outcome}})
            else:
                await send(process, {"id": incoming_id, "error": {"code": -32601, "message": "Unsupported method"}})
        elif (
            operation == "session/update" and method == "session/prompt"
            and incoming_params.get("sessionId") == params["sessionId"]
        ):
            update = object_or_empty(incoming_params.get("update"))
            if update.get("sessionUpdate") == "config_option_update":
                check_model(update, evidence)
    raise ProbeError("Devin CLI closed stdout before replying", check_stderr=True)


async def scan_stderr(stream):
    auth_error = False
    tail = ""
    while data := await stream.read(4096):
        text = tail + data.decode("utf-8", errors="replace")
        auth_error = auth_error or is_auth_error(text)
        tail = text[-128:]
    return auth_error


async def run_acp(command, environment, workspace, server, evidence):
    process = await asyncio.create_subprocess_exec(
        *command, cwd=workspace, env=environment, stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, limit=1024 * 1024,
        start_new_session=(os.name == "posix"),
    )
    stderr_task = asyncio.create_task(scan_stderr(process.stderr))

    async def request(request_id, method, params):
        evidence["stage"] = method
        return await asyncio.wait_for(
            exchange(process, request_id, method, params, evidence), TIMEOUTS[method]
        )

    failure = None
    try:
        initialized = await request(1, "initialize", {
            "protocolVersion": 1,
            "clientCapabilities": {},
            "clientInfo": {"name": "floorp-actions-qa-probe", "version": "1.0.0"},
        })
        if type(initialized.get("protocolVersion")) is not int or initialized["protocolVersion"] != 1:
            raise ProbeError("ACP did not negotiate protocol version 1")
        evidence["protocol_version"] = 1
        session = await request(2, "session/new", {"cwd": str(workspace), "mcpServers": [server]})
        session_id = session.get("sessionId")
        if not isinstance(session_id, str) or not session_id:
            raise ProbeError("ACP did not return a session ID")
        check_model(session, evidence)
        result = await request(3, "session/prompt", {
            "sessionId": session_id,
            "prompt": [{"type": "text", "text": PROMPT}],
        })
        stop_reason = result.get("stopReason")
        supported = ("end_turn", "max_tokens", "max_turn_requests", "refusal", "cancelled")
        evidence["stop_reason"] = stop_reason if stop_reason in supported else "unknown"
        if stop_reason != "end_turn":
            raise ProbeError("ACP prompt did not finish normally", check_stderr=True)
    except ProbeError as error:
        failure = error
    except TimeoutError:
        failure = ProbeError("ACP request timed out", check_stderr=True)
    except (BrokenPipeError, ConnectionResetError):
        failure = ProbeError("Devin CLI closed its ACP pipe", check_stderr=True)
    except (ValueError, RecursionError):
        failure = ProbeError("Devin CLI emitted an invalid or oversized ACP message", check_stderr=True)
    finally:
        process.stdin.close()
        try:
            if os.name == "posix":
                os.killpg(process.pid, signal.SIGKILL)
            elif process.returncode is None:
                process.kill()
        except ProcessLookupError:
            pass
        try:
            _, stderr_auth_error, _ = await asyncio.wait_for(
                asyncio.gather(process.stdout.read(), stderr_task, process.wait()), 5
            )
        except TimeoutError:
            raise ProbeError("Devin CLI pipes did not close after shutdown") from None
    if failure:
        if failure.check_stderr and stderr_auth_error:
            raise ProbeError("Devin CLI authentication failed", auth=True, code=failure.code)
        raise failure


def read_receipt(directory, name):
    path = directory / name
    if path.is_symlink() or not path.is_file():
        raise ProbeError(f"Missing {name}")
    try:
        with path.open("rb") as file:
            return object_or_empty(json.loads(file.read(8192)))
    except ValueError:
        raise ProbeError(f"Invalid {name}") from None


def main():
    evidence_path = os.environ.get("QA_EVIDENCE")
    if not evidence_path or not Path(evidence_path).is_absolute() or not Path(evidence_path).is_dir():
        print("Devin ACP setup failed. QA_EVIDENCE must name an existing absolute directory.", flush=True)
        return 1
    directory = Path(evidence_path)
    evidence = {
        "stage": "setup", "status": "failed", "requested_model": MODEL,
        "model_verification": "unreported", "permission_requests_denied": 0,
    }
    try:
        secret = os.environ.get(AUTH_KEY)
        if not secret or not secret.strip():
            raise ProbeError("WINDSURF_API_KEY is missing from the authenticated probe step", auth=True)
        gui = {name: os.environ.get(name, "") for name in GUI_VARS}
        if (
            platform.system() != "Linux" or not CONTROL.is_file()
            or not Path(gui["QA_WORK"]).is_absolute() or not Path(gui["QA_WORK"]).is_dir()
            or not Path(gui["XAUTHORITY"]).is_absolute() or not Path(gui["XAUTHORITY"]).is_file()
            or not re.fullmatch(r":[0-9]+(?:\.[0-9]+)?", gui["DISPLAY"])
            or not re.fullmatch(r"[1-9][0-9]{0,9}", gui["QA_WINDOW"])
            or int(gui["QA_WINDOW"]) > 0xFFFFFFFF
        ):
            raise ProbeError("Expected a Linux Xvfb fixture with an absolute work path and validated window ID")
        if read_receipt(directory, "page-loaded.json").get("event") != "page-loaded":
            raise ProbeError("Floorp did not report page load")
        if any(os.path.lexists(directory / name) for name in ("model-tool.json", "click.json")):
            raise ProbeError("Expected a fresh Floorp fixture without activation evidence")

        evidence["stage"] = "install"
        with tempfile.TemporaryDirectory(prefix="floorp-agent-") as name:
            root = Path(name)
            target = platform_target(platform.system(), platform.machine())
            evidence["target"] = target
            executable = install_bundle(root, target, {})
            environment = clean_environment(root)
            environment[AUTH_KEY] = secret
            config = Path(environment["XDG_CONFIG_HOME"]) / "devin" / "config.json"
            config.parent.mkdir()
            config.write_text(json.dumps({
                "permission_mode": "normal",
                "permissions": {
                    "allow": [PERMITTED_TOOL],
                    "deny": ["read", "grep", "glob", "edit", "exec"],
                    "ask": ["mcp__*"],
                },
                "subagents_enabled": False,
                "auto_update": False,
            }), encoding="utf-8")
            evidence["permitted_tool"] = PERMITTED_TOOL
            workspace = root / "workspace"
            workspace.mkdir()
            server = {
                "name": SERVER,
                "command": sys.executable,
                "args": ["-I", str(CONTROL)],
                "env": [{"name": name, "value": value} for name, value in {**gui, AUTH_KEY: ""}.items()],
            }
            evidence["stage"] = "initialize"
            asyncio.run(run_acp(
                [executable, "--config", config, "acp", "--model", MODEL, "--process-model", "in-process"],
                environment, workspace, server, evidence,
            ))

        evidence["stage"] = "evidence"
        if evidence["model_verification"] not in ("matched", "family_matched"):
            raise ProbeError("ACP did not identify the requested model in its session state")
        if read_receipt(directory, "model-tool.json") != {"tool": TOOL, "receipt": "click.json", "status": "pass"}:
            raise ProbeError("Invalid MCP fixture activation receipt")
        if read_receipt(directory, "click.json").get("event") != "click":
            raise ProbeError("Invalid browser activation receipt")
        evidence.update(status="passed", tool_receipt="model-tool.json", browser_receipt="click.json")
    except ProbeError as error:
        evidence.update(status="unavailable" if error.auth else "failed", reason=str(error))
        if error.code is not None:
            evidence["rpc_error_code"] = error.code
    except (KeyError, OSError, ValueError, TypeError, tarfile.TarError, subprocess.SubprocessError):
        evidence["reason"] = "Probe setup or process failed at the recorded stage"

    (directory / "agent.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
    print(f"Devin ACP {evidence['stage']} {evidence['status']}. Evidence is in agent.json.", flush=True)
    return {"passed": 0, "failed": 1, "unavailable": 2}[evidence["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
