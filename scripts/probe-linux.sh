#!/usr/bin/env bash
set -euo pipefail

devin_key=${WINDSURF_API_KEY:-}
status_token=${QA_STATUS_TOKEN:-}
unset WINDSURF_API_KEY QA_STATUS_TOKEN

mkdir -p "$QA_WORK/package"
tar -xJf "$QA_INSTALLER" -C "$QA_WORK/package"
binary=$(find "$QA_WORK/package" -type f -name floorp -print -quit)
test -n "$binary"
file "$binary"

browser_pid=
openbox >"$QA_WORK/openbox.log" 2>&1 &
wm_pid=$!
cleanup() {
  if [[ -n "$browser_pid" ]]; then
    kill "$browser_pid" 2>/dev/null || true
    for _ in {1..20}; do
      kill -0 "$browser_pid" 2>/dev/null || break
      sleep 0.25
    done
    kill -KILL "$browser_pid" 2>/dev/null || true
    wait "$browser_pid" 2>/dev/null || true
  fi
  kill "$wm_pid" 2>/dev/null || true
  wait "$wm_pid" 2>/dev/null || true
}
trap cleanup EXIT

MOZ_ENABLE_WAYLAND=0 "$binary" -no-remote -new-instance -profile "$QA_WORK/profile" "$QA_URL" \
  >"$QA_WORK/floorp.log" 2>&1 &
browser_pid=$!

for _ in {1..90}; do
  [[ -s "$QA_EVIDENCE/page-loaded.json" ]] && break
  kill -0 "$browser_pid" 2>/dev/null || break
  sleep 1
done
if [[ ! -s "$QA_EVIDENCE/page-loaded.json" ]]; then
  tail -n 25 "$QA_WORK/floorp.log" >&2
  scrot -o "$QA_EVIDENCE/desktop.png" || true
  echo 'Floorp did not load the test fixture' >&2
  exit 1
fi

windows=$(timeout 10 xdotool search --sync --onlyvisible --name 'Floorp runner probe')
window=${windows%%$'\n'*}
timeout 10 xdotool windowactivate --sync "$window"
if [[ ${QA_AGENT:-} == relay ]]; then
  QA_STATUS_TOKEN="$status_token" QA_WINDOW="$window" python scripts/probe_relay_worker.py
  exit 0
fi
if [[ ${QA_AGENT:-} == devin ]]; then
  if ! WINDSURF_API_KEY="$devin_key" QA_WINDOW="$window" python scripts/probe_agent.py; then
    scrot -o "$QA_EVIDENCE/desktop.png" || true
    exit 1
  fi
else
  xdotool key --clearmodifiers Return
  for attempt in {1..12}; do
    [[ -s "$QA_EVIDENCE/click.json" ]] && break
    if [[ "$attempt" == 3 ]]; then
      xdotool key --clearmodifiers Tab Return
    fi
    sleep 1
  done
fi
sleep 0.5
scrot -o "$QA_EVIDENCE/desktop.png"
if [[ ! -s "$QA_EVIDENCE/click.json" ]]; then
  echo 'The fixture did not receive a trusted activation' >&2
  exit 1
fi
