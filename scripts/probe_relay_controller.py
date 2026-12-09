"""Use local Devin ACP to control one live Floorp fixture in GitHub Actions."""

import argparse
import asyncio
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path


REPOSITORY = "Ryosuke-Asano/floorp-actions-qa-probe"
WORKFLOW_NAME = "Floorp runner probe"
WORKFLOW_FILE = "runner-probe.yml"
STATUS_CREATOR = "ryosuke-asano"
HOSTED_STATUS_CREATOR = "github-actions[bot]"
HOSTED_TOKEN = "QA_RELAY_GH_TOKEN"
SERVER = "floorp_fixture"
OBSERVE = "observe_floorp_fixture"
PRESS = "press_floorp_key"
KEYS = ("Left", "Right")
PERMITTED_TOOLS = [f"mcp__{SERVER}__{tool}" for tool in (OBSERVE, PRESS)]
SECRET_VARS = {"WINDSURF_API_KEY", "DEVIN_API_KEY", "GH_TOKEN", "GITHUB_TOKEN", HOSTED_TOKEN}
START_WAIT = 360
STAGE_WAIT = 26
ID_PATTERN = r"[1-9][0-9]{0,19}"
SESSION_PATTERN = r"[a-f0-9]{32}"
SHA_PATTERN = r"[a-f0-9]{40}"
PROMPT = (
    f"Use only the {OBSERVE} and {PRESS} tools from the {SERVER} MCP server. "
    f"First call {OBSERVE} once with no arguments. Read the returned observation's key. "
    f"Choose that key as the argument to {PRESS}. Read the next requested key in that tool's response, "
    f"then call {PRESS} once more with the newly requested key. "
    "Stop after receiving stage 3, or stop if any tool reports an error. Briefly report the result."
)


class RelayError(Exception):
    """An error whose message is safe to put in local evidence and tool replies."""


@dataclass(frozen=True)
class Run:
    run_id: str
    attempt: str
    sha: str
    creator: str = STATUS_CREATOR
    gh_config_dir: Path | None = None

    def __post_init__(self):
        if not (re.fullmatch(ID_PATTERN, self.run_id) and re.fullmatch(ID_PATTERN, self.attempt)
                and re.fullmatch(SHA_PATTERN, self.sha)
                and self.creator in (STATUS_CREATOR, HOSTED_STATUS_CREATOR)):
            raise RelayError("Invalid run identity")

    @property
    def url(self):
        return f"https://github.com/{REPOSITORY}/actions/runs/{self.run_id}"

    def context(self, stage):
        return f"floorp-qa-relay/{self.run_id}/{self.attempt}/{stage}"


def resident_environment():
    return {name: value for name, value in os.environ.items() if name.upper() not in SECRET_VARS}


@contextmanager
def session_directory():
    base = Path(tempfile.gettempdir()).resolve()
    root = Path(tempfile.mkdtemp(prefix="floorp-relay-", dir=base))
    try:
        yield root
    finally:
        # A Windows MCP child can still hold its working directory during shutdown.
        if root.resolve().parent == base:
            shutil.rmtree(root, ignore_errors=True)


def gh(*args, timeout=8, config_dir=None):
    environment = resident_environment()
    environment.update(GH_HOST="github.com", GH_PROMPT_DISABLED="1")
    if config_dir is not None:
        environment["GH_CONFIG_DIR"] = str(config_dir)
    return subprocess.run(
        ["gh", *args], env=environment, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout,
    )


def github_json(result, reason):
    if result.returncode:
        raise RelayError(reason)
    return json.loads(result.stdout)


def hosted_github_config(run_id, root):
    if (os.environ.get("GITHUB_ACTIONS") != "true"
            or os.environ.get("GITHUB_REPOSITORY") != REPOSITORY
            or os.environ.get("GITHUB_RUN_ID") != run_id
            or os.environ.get("GITHUB_REF") != "refs/heads/main"
            or os.environ.get("GITHUB_EVENT_NAME") != "workflow_dispatch"):
        raise RelayError("Expected the probe's hosted main-branch workflow")
    token = os.environ.get(HOSTED_TOKEN, "")
    if not token:
        raise RelayError("The hosted controller requires its job GitHub token")
    config_dir = root / "github"
    config_dir.mkdir(mode=0o700)
    with (config_dir / "hosts.yml").open("x", encoding="utf-8") as config:
        json.dump({"github.com": {"oauth_token": token, "user": HOSTED_STATUS_CREATOR}}, config)
    (config_dir / "hosts.yml").chmod(0o600)
    return config_dir


def verify_run(run_id, config_dir=None):
    data = github_json(gh(
        "run", "view", run_id, "-R", REPOSITORY, "--json",
        "attempt,databaseId,event,headBranch,headSha,status,url,workflowDatabaseId,workflowName",
        config_dir=config_dir,
    ), "GitHub could not read the selected run")
    if (data.get("databaseId") != int(run_id) or data.get("event") != "workflow_dispatch"
            or data.get("headBranch") != "main" or data.get("workflowName") != WORKFLOW_NAME
            or data.get("status") not in ("queued", "in_progress", "pending", "requested", "waiting")
            or type(data.get("attempt")) is not int):
        raise RelayError("Expected an active main-branch dispatch of the Floorp runner probe")
    creator = HOSTED_STATUS_CREATOR if config_dir is not None else STATUS_CREATOR
    run = Run(run_id, str(data["attempt"]), data["headSha"], creator, config_dir)
    if config_dir is not None and (run.sha != os.environ.get("GITHUB_SHA")
                                   or run.attempt != os.environ.get("GITHUB_RUN_ATTEMPT")):
        raise RelayError("The run attempt or commit did not match the hosted job")
    workflow_id = github_json(gh(
        "api", "--hostname", "github.com", f"repos/{REPOSITORY}/actions/workflows/{WORKFLOW_FILE}", "--jq", ".id",
        config_dir=config_dir,
    ), "GitHub could not identify the relay workflow")
    if data.get("url") != run.url or data.get("workflowDatabaseId") != workflow_id or type(workflow_id) is not int:
        raise RelayError("GitHub returned a different run or workflow identity")
    return run


def validate_observation(document, run, stage, previous_key, session=None):
    fields = ("run_id", "attempt", "sha", "session", "stage", "status", "key", "previous_key")
    if not isinstance(document, dict) or not all(field in document for field in fields):
        raise RelayError(f"Stage {stage} artifact is missing observation fields")
    observation = {field: document[field] for field in fields}
    observed_session = observation["session"]
    if (observation["run_id"] != run.run_id or observation["attempt"] != run.attempt or observation["sha"] != run.sha
            or type(observation["stage"]) is not int or observation["stage"] != stage
            or not isinstance(observed_session, str) or not re.fullmatch(SESSION_PATTERN, observed_session)
            or (session is not None and observed_session != session)):
        raise RelayError(f"Stage {stage} does not identify the expected run, attempt, and fixture session")
    status = "passed" if stage == 3 else "ready"
    valid_key = observation["key"] is None if stage == 3 else observation["key"] in KEYS
    if observation["status"] != status or not valid_key or observation["previous_key"] != previous_key:
        raise RelayError(f"Stage {stage} is missing the expected challenge or trusted key receipt")
    return observation


def read_bounded(path, limit):
    if path.is_symlink() or not path.is_file():
        raise RelayError(f"Artifact is missing {path.name}")
    with path.open("rb") as file:
        data = file.read(limit + 1)
    if len(data) > limit:
        raise RelayError(f"Artifact file {path.name} exceeds its size limit")
    return data


def wait_observation(run, stage, previous_key, session, root, timeout):
    deadline = time.monotonic() + timeout
    while (remaining := deadline - time.monotonic()) > 0:
        with tempfile.TemporaryDirectory(prefix=f"stage-{stage}-", dir=root) as name:
            try:
                result = gh(
                    "run", "download", run.run_id, "-R", REPOSITORY,
                    "--name", f"relay-stage-{stage}", "--dir", name, timeout=min(8, remaining),
                    config_dir=run.gh_config_dir,
                )
            except subprocess.TimeoutExpired:
                result = None
            if result is not None and result.returncode == 0:
                directory = Path(name)
                observation = validate_observation(
                    json.loads(read_bounded(directory / "observation.json", 8192)),
                    run, stage, previous_key, session,
                )
                image = read_bounded(directory / "desktop.png", 8 * 1024 * 1024)
                if len(image) < 33 or image[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR":
                    raise RelayError(f"Stage {stage} desktop.png is invalid")
                return observation, hashlib.sha256(image).hexdigest()
        time.sleep(max(0, min(2, deadline - time.monotonic())))
    raise RelayError(f"Timed out waiting for relay-stage-{stage}")


def publish_key(run, stage, key):
    context = run.context(stage)
    result = github_json(gh(
        "api", "--hostname", "github.com", "--method", "POST", f"repos/{REPOSITORY}/statuses/{run.sha}",
        "-f", "state=success", "-f", f"context={context}", "-f", f"description={key}",
        "-f", f"target_url={run.url}",
        config_dir=run.gh_config_dir,
    ), "GitHub rejected the relay key status")
    creator = result.get("creator")
    if (result.get("context") != context or result.get("state") != "success"
            or result.get("description") != key or result.get("target_url") != run.url
            or not isinstance(creator, dict) or str(creator.get("login", "")).casefold() != run.creator
            or type(result.get("id")) is not int or result["id"] <= 0):
        raise RelayError("GitHub returned an unexpected relay key status")
    return result["id"]


def write_json(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


class Relay:
    def __init__(self, run, session, journal):
        self.run = run
        self.session = session
        self.journal = journal
        self.observations = []
        self.actions = []

    def record(self, error=None):
        proof = {"observations": self.observations, "actions": self.actions}
        if error:
            proof["tool_error"] = error
        write_json(self.journal, proof)

    def next_observation(self, stage, previous_key, timeout):
        observation, image_sha256 = wait_observation(
            self.run, stage, previous_key, self.session, self.journal.parent, timeout,
        )
        self.observations.append({**observation, "desktop_sha256": image_sha256})
        self.record()
        return observation

    def observe(self):
        if self.observations:
            raise RelayError("The initial observation has already been delivered")
        return self.next_observation(1, None, 8)

    def press(self, key):
        stage = len(self.observations)
        if stage not in (1, 2) or len(self.actions) != stage - 1:
            raise RelayError("A new fixture observation must precede each key selection")
        if self.observations[-1]["session"] != self.session:
            raise RelayError("The fixture session changed before key selection")
        action = {"stage": stage, "key": key, "context": self.run.context(stage)}
        # Record the selection before posting. A lost response must not send the key twice.
        self.actions.append(action)
        self.record()
        action["status_id"] = publish_key(self.run, stage, key)
        self.record()
        return self.next_observation(stage + 1, key, STAGE_WAIT)

    def reply(self, method, params):
        if method == "initialize":
            return {
                "protocolVersion": params["protocolVersion"], "capabilities": {"tools": {}},
                "serverInfo": {"name": "floorp-relay", "version": "1.0.0"},
            }
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": [
                {"name": OBSERVE, "description": "Read the initial observation of this Floorp fixture.",
                 "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
                {"name": PRESS, "description": "Press one selected key in this Floorp fixture and read its next observation.",
                 "inputSchema": {"type": "object", "properties": {"key": {"type": "string", "enum": list(KEYS)}},
                                 "required": ["key"], "additionalProperties": False}},
            ]}
        if method != "tools/call":
            raise ValueError("Unsupported method")
        try:
            name = params.get("name")
            arguments = params.get("arguments", {})
            if name == OBSERVE and arguments == {}:
                result = self.observe()
            elif (name == PRESS and isinstance(arguments, dict) and set(arguments) == {"key"}
                    and arguments["key"] in KEYS):
                result = self.press(arguments["key"])
            else:
                raise RelayError("Unsupported relay tool or arguments")
            return {"content": [{"type": "text", "text": json.dumps(result)}]}
        except (OSError, ValueError, TypeError, subprocess.SubprocessError, RelayError) as error:
            reason = str(error) if isinstance(error, RelayError) else "Relay artifact or GitHub operation failed"
            self.record(reason)
            return {"isError": True, "content": [{"type": "text", "text": reason}]}


def serve(run, session, journal):
    if not re.fullmatch(SESSION_PATTERN, session) or not journal.is_absolute() or not journal.parent.is_dir():
        raise RelayError("Invalid relay server setup")
    relay = Relay(run, session, journal)
    for line in sys.stdin:
        try:
            request = json.loads(line)
        except ValueError:
            continue
        if not isinstance(request, dict) or request.get("jsonrpc") != "2.0" or "id" not in request:
            continue
        response = {"jsonrpc": "2.0", "id": request["id"]}
        try:
            response["result"] = relay.reply(request.get("method"), request.get("params", {}))
        except (KeyError, TypeError, AttributeError, ValueError):
            response["error"] = {"code": -32601, "message": "Unsupported relay request"}
        print(json.dumps(response), flush=True)


def verify_proof(run, session, proof):
    observations = proof.get("observations", [])
    actions = proof.get("actions", [])
    if len(observations) != 3 or len(actions) != 2:
        raise RelayError("Expected three fixture observations and two completed key selections")
    previous_key = None
    statuses = set()
    for stage, observation in enumerate(observations, 1):
        validate_observation(observation, run, stage, previous_key, session)
        if not re.fullmatch(r"[0-9a-f]{64}", observation.get("desktop_sha256", "")):
            raise RelayError(f"Stage {stage} is missing desktop screenshot evidence")
        if stage <= 2:
            action = actions[stage - 1]
            status_id = action.get("status_id")
            if (action.get("stage") != stage or action.get("context") != run.context(stage)
                    or action.get("key") != observation["key"] or type(status_id) is not int
                    or status_id <= 0 or status_id in statuses):
                raise RelayError(f"Stage {stage} key selection does not match the completed browser receipt")
            statuses.add(status_id)
            previous_key = action["key"]


def prepare_devin(root, hosted, evidence):
    if hosted:
        import probe_acp

        key = os.environ.get("WINDSURF_API_KEY", "")
        if not key.strip():
            raise RelayError("The hosted ACP controller requires its Devin API key")
        bundle = root / "cli"
        bundle.mkdir()
        target = probe_acp.platform_target(platform.system(), platform.machine())
        executable = probe_acp.install_bundle(bundle, target, evidence)
        environment = probe_acp.clean_environment(root)
        environment["WINDSURF_API_KEY"] = key
        return executable, environment

    executable = shutil.which("devin")
    if not executable:
        raise RelayError("The resident Devin CLI was not found on PATH")
    return executable, resident_environment()


def controller(run_id, *, hosted=False, scripted=False):
    import probe_agent

    evidence = {
        "run_id": run_id, "repository": REPOSITORY, "status": "failed", "stage": "run",
        "controller": "hosted" if hosted else "local",
        "controller_system": platform.system(), "controller_architecture": platform.machine(),
        "operator": "scripted" if scripted else "devin",
        "requested_model": probe_agent.MODEL, "model_verification": "unreported", "permission_requests_denied": 0,
    }
    output = Path(__file__).resolve().parent.parent / "evidence" / f"relay-{run_id}" / "controller.json"
    try:
        with session_directory() as root:
            github_config = hosted_github_config(run_id, root) if hosted else None
            run = verify_run(run_id, github_config)
            evidence.update(attempt=run.attempt, sha=run.sha, run_url=run.url, stage="setup")
            if hosted:
                evidence["controller_job"] = os.environ.get("GITHUB_JOB", "")
            if not scripted:
                devin, devin_env = prepare_devin(root, hosted, evidence)
            workspace = root / "workspace"
            workspace.mkdir()
            config = root / "config.json"
            write_json(config, {
                "permission_mode": "normal",
                "permissions": {
                    "allow": PERMITTED_TOOLS,
                    "deny": ["read", "grep", "glob", "edit", "exec"],
                    "ask": ["mcp__*"],
                },
                "subagents_enabled": False,
                "auto_update": False,
            })
            evidence["stage"] = "stage-1"
            print(f"Waiting for relay stage 1 in run {run_id}, attempt {run.attempt}.", flush=True)
            initial, _ = wait_observation(run, 1, None, None, root, START_WAIT)
            session = initial["session"]
            evidence["session"] = session
            journal = root / "proof.json"
            mcp_env = []
            if github_config is not None:
                mcp_env = [
                    {"name": "GH_CONFIG_DIR", "value": str(github_config)},
                    {"name": "WINDSURF_API_KEY", "value": ""},
                ]
            server = {
                "name": SERVER, "command": sys.executable,
                "args": ["-I", "-B", str(Path(__file__).resolve()), "--mcp", run.run_id, run.attempt, run.sha,
                         session, str(journal), run.creator],
                "env": mcp_env,
            }
            try:
                if scripted:
                    print("Stage 1 is available. Exercising the two-action transport.", flush=True)
                    relay = Relay(run, session, journal)
                    observation = relay.observe()
                    observation = relay.press(observation["key"])
                    relay.press(observation["key"])
                else:
                    print("Stage 1 is available. Starting Devin ACP.", flush=True)
                    probe_agent.PROMPT = PROMPT
                    asyncio.run(probe_agent.run_acp(
                        [devin, "--config", str(config), "acp", "--model", probe_agent.MODEL,
                         "--process-model", "in-process"],
                        devin_env, workspace, server, evidence,
                    ))
            finally:
                if journal.is_file():
                    evidence.update(json.loads(journal.read_text(encoding="utf-8")))
            evidence["stage"] = "proof"
            if not scripted and evidence["model_verification"] != "matched":
                raise RelayError("ACP did not identify the exact requested model in its session state")
            verify_proof(run, session, evidence)
            evidence["status"] = "passed"
    except probe_agent.ProbeError as error:
        evidence.update(status="unavailable" if error.auth else "failed", reason=str(error))
        if error.code is not None:
            evidence["rpc_error_code"] = error.code
    except RelayError as error:
        evidence["reason"] = str(error)
    except (AttributeError, KeyError, OSError, TypeError, ValueError, subprocess.SubprocessError):
        evidence["reason"] = "Relay setup, GitHub command, or evidence processing failed at the recorded stage"

    output.parent.mkdir(parents=True, exist_ok=True)
    write_json(output, evidence)
    print(f"Relay {evidence['status']}. Evidence is in evidence/relay-{run_id}/controller.json.", flush=True)
    return {"passed": 0, "failed": 1, "unavailable": 2}[evidence["status"]]


def main():
    if len(sys.argv) == 8 and sys.argv[1] == "--mcp":
        run_id, attempt, sha, session, journal, creator = sys.argv[2:]
        try:
            config_dir = Path(os.environ["GH_CONFIG_DIR"]) if creator == HOSTED_STATUS_CREATOR else None
            serve(Run(run_id, attempt, sha, creator, config_dir), session, Path(journal))
        except (KeyError, RelayError):
            return 1
        return 0
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id", metavar="RUN_ID", help="GitHub Actions run ID of an existing relay dispatch")
    parser.add_argument("--hosted", action="store_true", help="Use the hosted controller job's credentials")
    parser.add_argument("--scripted", action="store_true", help="Check hosted relay transport without Devin")
    args = parser.parse_args()
    if not re.fullmatch(ID_PATTERN, args.run_id):
        parser.error("RUN_ID must be a positive decimal integer")
    if args.scripted and not args.hosted:
        parser.error("--scripted requires --hosted")
    return controller(args.run_id, hosted=args.hosted, scripted=args.scripted)


if __name__ == "__main__":
    raise SystemExit(main())
