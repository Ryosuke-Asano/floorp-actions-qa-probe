"""Serve two successive keyboard challenges inside one Floorp tab."""

import json
import secrets
import threading
from http.server import BaseHTTPRequestHandler


PAGE = """<!doctype html>
<meta charset="utf-8">
<title>Floorp runner probe</title>
<style>body{margin:10vh auto;max-width:36rem;font:24px system-ui}button{font:inherit;padding:1rem}</style>
<h1>Floorp runner probe</h1>
<button type="button" id="instruction" autofocus></button>
<script>
const keys = __KEYS__;
const session = __SESSION__;
let stage = 1;
let busy = true;
const instruction = document.querySelector('#instruction');
function publish(previousKey) {
  const key = keys[stage - 1] ?? null;
  instruction.textContent = key ? `Stage ${stage}: press ${key}` : 'PASS';
  document.title = `Floorp runner probe - ${instruction.textContent}`;
  return fetch('/observation', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({session, stage, key, previous_key: previousKey})
  });
}
window.addEventListener('load', async () => { busy = !(await publish(null)).ok; });
document.addEventListener('keydown', async (event) => {
  if (!event.isTrusted || busy || stage > 2 || event.repeat) return;
  const actual = {ArrowLeft: 'Left', ArrowRight: 'Right'}[event.key];
  if (!actual) return;
  event.preventDefault();
  busy = true;
  if (actual !== keys[stage - 1]) {
    instruction.textContent = `FAIL: received ${actual}`;
    return;
  }
  stage++;
  busy = !(await publish(actual)).ok;
});
</script>
"""


def fixture_handler(evidence):
    keys = [secrets.choice(("Left", "Right")) for _ in range(2)]
    session = secrets.token_hex(16)
    page = PAGE.replace("__KEYS__", json.dumps(keys)).replace("__SESSION__", json.dumps(session)).encode()
    lock = threading.Lock()
    stage = 1

    def record(name, value):
        path = evidence / name
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(value) + "\n", encoding="utf-8")
        temp.replace(path)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != "/":
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(page)

        def do_POST(self):
            nonlocal stage
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if self.path != "/observation" or not 0 < size <= 512:
                    raise ValueError
                observed = json.loads(self.rfile.read(size))
                with lock:
                    if stage > 3:
                        raise ValueError
                    expected = {
                        "session": session, "stage": stage,
                        "key": keys[stage - 1] if stage < 3 else None,
                        "previous_key": keys[stage - 2] if stage > 1 else None,
                    }
                    if observed != expected:
                        raise ValueError
                    record(f"fixture-{stage}.json", observed)
                    if stage == 1:
                        record("page-loaded.json", {"event": "page-loaded"})
                    stage += 1
            except (ValueError, UnicodeError):
                self.send_error(400)
                return
            self.send_response(204)
            self.end_headers()

    return Handler
