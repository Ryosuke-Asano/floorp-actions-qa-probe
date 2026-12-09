#!/bin/bash
set -euo pipefail

status_token=${QA_STATUS_TOKEN:-}
export -n status_token
unset QA_STATUS_TOKEN

fail() {
  printf 'macOS probe failed: %s\n' "$1" >&2
  exit 1
}

capture_desktop() {
  /usr/sbin/screencapture -m -x -t png "$1" && [[ -s "$1" ]]
}

focus_window() {
  /usr/bin/osascript - "$@" <<'APPLESCRIPT'
on run argv
  set browserPID to (item 1 of argv) as integer
  with timeout of 5 seconds
    tell application "System Events"
      set browserProcess to first application process whose unix id is browserPID
      set frontmost of browserProcess to true
      repeat 20 times
        if frontmost of browserProcess then exit repeat
        delay 0.1
      end repeat
      if not (frontmost of browserProcess) then error "Floorp could not become the frontmost application"
      if (count of windows of browserProcess) is 0 then error "No visible Floorp window was available"

      if (count of argv) is greater than 1 then
        repeat with keyArgument in (items 2 thru -1 of argv)
          set scanCode to keyArgument as integer
          key code scanCode
          delay 0.2
        end repeat
      end if
    end tell
  end timeout
end run
APPLESCRIPT
}

case "${1:-}" in
  --relay-key|--relay-capture)
    [[ $# -eq 3 && $2 =~ ^[1-9][0-9]*$ ]] || fail "$1 requires a positive decimal PID and one argument."
    if [[ $1 == --relay-key ]]; then
      case "$3" in
        Left) focus_window "$2" 123 ;;
        Right) focus_window "$2" 124 ;;
        *) fail '--relay-key requires Left or Right.' ;;
      esac
    else
      [[ $3 == /*.[pP][nN][gG] ]] || fail '--relay-capture requires an absolute PNG path.'
      focus_window "$2"
      capture_desktop "$3"
    fi
    exit 0
    ;;
esac

: "${QA_INSTALLER:?Missing Floorp DMG path}"
: "${QA_URL:?Missing local fixture URL}"
: "${QA_EVIDENCE:?Missing evidence directory}"
: "${QA_WORK:?Missing work directory}"

mkdir -p "$QA_EVIDENCE" "$QA_WORK/profile"
work=$(mktemp -d "$QA_WORK/macos.XXXXXX")
mount_point="$work/dmg"
app="$work/Floorp.app"
mounted=0
browser_pid=

cleanup() {
  local status=$?
  trap - EXIT
  if [[ -n "$browser_pid" ]]; then
    if (( status != 0 )); then
      capture_desktop "$QA_EVIDENCE/desktop-failure.png" ||
        printf 'Diagnostic desktop capture also failed.\n' >&2
    fi

    if kill -TERM "$browser_pid" 2>/dev/null; then
      for delay in 1 2 3 4 5; do
        kill -0 "$browser_pid" 2>/dev/null || break
        sleep 0.2
      done
      kill -KILL "$browser_pid" 2>/dev/null || true
    fi
    wait "$browser_pid" 2>/dev/null || true
  fi

  if (( mounted )); then
    hdiutil detach "$mount_point" || status=1
  fi
  rm -rf -- "$app" || status=1
  if [[ -d "$mount_point" ]]; then
    rmdir "$mount_point" || status=1
  fi
  rmdir "$work" || status=1
  exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

wait_for_receipt() {
  local deadline=$((SECONDS + $2))
  while (( SECONDS < deadline )); do
    [[ -s "$1" ]] && return 0
    kill -0 "$browser_pid" 2>/dev/null || fail 'Floorp exited. See floorp.log.'
    sleep 0.25
  done
  [[ -s "$1" ]]
}

printf 'macOS %s (%s), console user %s, process user %s\n' \
  "$(sw_vers -productVersion)" "$(uname -m)" "$(stat -f '%Su' /dev/console)" "$(id -un)"

[[ -f "$QA_INSTALLER" ]] || fail 'The Floorp DMG is missing.'
mkdir "$mount_point"
hdiutil attach -readonly -nobrowse -mountpoint "$mount_point" "$QA_INSTALLER" </dev/null ||
  fail 'Could not mount the Floorp DMG read-only.'
mounted=1
[[ -d "$mount_point/Floorp.app" ]] || fail 'Floorp.app was missing from the mounted DMG.'
ditto "$mount_point/Floorp.app" "$app" || fail 'Could not copy Floorp.app from the DMG.'
hdiutil detach "$mount_point" || fail 'Could not detach the Floorp DMG.'
mounted=0

executable=$(/usr/libexec/PlistBuddy -c 'Print :CFBundleExecutable' "$app/Contents/Info.plist") ||
  fail 'Could not read the Floorp bundle executable.'
binary="$app/Contents/MacOS/$executable"
[[ -x "$binary" ]] || fail 'The Floorp bundle executable was missing or not executable.'

unset MOZ_HEADLESS
"$binary" -no-remote -profile "$QA_WORK/profile" "$QA_URL" >"$QA_EVIDENCE/floorp.log" 2>&1 &
browser_pid=$!
printf 'Launched Floorp with PID %s. Waiting for the fixture JavaScript receipt.\n' "$browser_pid"
wait_for_receipt "$QA_EVIDENCE/page-loaded.json" 60 ||
  fail 'The fixture did not report page load. See floorp.log and the diagnostic screenshot if present.'

if [[ ${QA_AGENT:-} == relay ]]; then
  QA_STATUS_TOKEN="$status_token" QA_WINDOW="$browser_pid" python scripts/probe_relay_worker.py
  exit 0
fi

[[ ! -e "$QA_EVIDENCE/click.json" ]] || fail 'An activation receipt already existed before OS input.'

printf 'Fixture loaded. Sending Return to the foreground Floorp window.\n'
focus_window "$browser_pid" 36 || fail 'System Events could not send Return. Check the console session and the Accessibility or Apple Events TCC error above.'
if ! wait_for_receipt "$QA_EVIDENCE/click.json" 4; then
  printf 'No activation after Return. Sending Tab, then Return.\n'
  focus_window "$browser_pid" 48 36 || fail 'System Events could not send Tab and Return. See its diagnostic above.'
  wait_for_receipt "$QA_EVIDENCE/click.json" 8 ||
    fail 'The fixture did not receive a trusted button activation after macOS keyboard input.'
fi

printf 'Trusted activation received. Capturing the macOS desktop.\n'
sleep 0.5
capture_desktop "$QA_EVIDENCE/desktop.png" ||
  fail 'screencapture could not produce a desktop PNG. Check the GUI session and Screen Recording permission.'
