#!/usr/bin/env bash
# Quickstart smoke test: what a new user types, in a clean environment (e.g. ubuntu:24.04 + uv).
#   uv tool install . && memkeep doctor && memkeep serve --detach && memkeep search "teste"
# Uses only the synthetic dataset and the hash embedder, so it needs no network once uv has the wheels.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
WORK="$(mktemp -d)"
trap 'memkeep stop --data-dir "$WORK/data" >/dev/null 2>&1 || true; rm -rf "$WORK"' EXIT

export HF_HUB_OFFLINE=1 ANONYMIZED_TELEMETRY=False PYTHONUTF8=1
HOMES="$ROOT/datasets/synthetic/v1/homes"
DATA="$WORK/data"
PORT="${MEMKEEP_QUICKSTART_PORT:-18765}"

uv tool install --force --from "$ROOT" memkeep >/dev/null
memkeep doctor --homes "$HOMES" >/dev/null
memkeep serve --data-dir "$DATA" --homes "$HOMES" --embedder fake --port "$PORT" --no-watch --detach

# the daemon ingests by itself; wait for the first hits
for _ in $(seq 1 60); do
  out="$(memkeep search "banco vetorial" --data-dir "$DATA" --repo acme-billing --json 2>/dev/null || true)"
  if echo "$out" | grep -q '"id"'; then break; fi
  sleep 1
done
echo "${out:-}" | grep -q '"id"' || { echo "quickstart: no hits for 'banco vetorial'" >&2; exit 1; }
echo "quickstart OK"
