#!/usr/bin/env bash
set -euo pipefail

for _ in {1..360}; do
  [[ -s "$1" ]] && exit 0
  if [[ -s "$RUNNER_TEMP/floorp-relay-exit" ]]; then
    echo "Floorp relay exited before producing $1" >&2
    exit 1
  fi
  sleep 1
done

echo "Floorp relay timed out waiting for $1" >&2
exit 1
