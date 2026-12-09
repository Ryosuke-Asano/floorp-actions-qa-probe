"""Expose one desktop operation for the disposable Linux test fixture."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path


TOOL = "activate_floorp_fixture"


def activate():
    window = os.environ["QA_WINDOW"]
    if not window.isascii() or not window.isdecimal():
        raise ValueError("Invalid X11 probe window")
    evidence = Path(os.environ["QA_EVIDENCE"])
    receipt = evidence / "click.json"
    if not (evidence / "page-loaded.json").is_file() or receipt.exists():
        raise RuntimeError("Expected a freshly loaded fixture without an activation receipt")

    title = subprocess.check_output(["xdotool", "getwindowname", window], text=True, timeout=3)
    if not title.startswith("Floorp runner probe"):
        raise RuntimeError("The supplied window is not the Floorp fixture")
    subprocess.run(["xdotool", "windowactivate", "--sync", window], check=True, timeout=5)
    subprocess.run(["xdotool", "key", "--clearmodifiers", "Return"], check=True, timeout=3)
    for attempt in range(24):
        if receipt.is_file():
            click = json.loads(receipt.read_text(encoding="utf-8"))
            if click.get("event") != "click":
                raise RuntimeError("Unexpected browser receipt")
            (evidence / "model-tool.json").write_text(
                json.dumps({"tool": TOOL, "receipt": receipt.name, "status": "pass"}) + "\n",
                encoding="utf-8",
            )
            return "Floorp reported activation from trusted keyboard input."
        if attempt == 8:
            subprocess.run(["xdotool", "key", "--clearmodifiers", "Tab", "Return"], check=True, timeout=3)
        time.sleep(0.25)
    raise RuntimeError("No trusted browser activation was observed")


def reply(method, params):
    if method == "initialize":
        return {
            "protocolVersion": params["protocolVersion"],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "floorp-fixture", "version": "1.0.0"},
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": [{
            "name": TOOL,
            "description": "Activate the test button in the already-open Floorp fixture and check its trusted receipt.",
            "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        }]}
    if method == "tools/call" and params.get("name") == TOOL and not params.get("arguments"):
        try:
            return {"content": [{"type": "text", "text": activate()}]}
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            return {"isError": True, "content": [{"type": "text", "text": "Floorp fixture activation failed."}]}
    raise ValueError("Unknown method or tool")


def main():
    for line in sys.stdin:
        request = json.loads(line)
        if "id" not in request:
            continue
        response = {"jsonrpc": "2.0", "id": request["id"]}
        try:
            response["result"] = reply(request.get("method"), request.get("params", {}))
        except (KeyError, ValueError):
            response["error"] = {"code": -32601, "message": "Unsupported fixture request"}
        print(json.dumps(response), flush=True)


if __name__ == "__main__":
    main()
