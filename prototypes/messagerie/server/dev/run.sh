#!/usr/bin/env bash
# Starts the prototype homeserver on http://127.0.0.1:8008 (Ctrl-C to stop).
# Needs a Python venv with `pip install matrix-synapse`; set SYNAPSE_PY to it.
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${SYNAPSE_PY:-python3}"
mkdir -p data
[ -f data/signing.key ] || "$PY" -m synapse.app.homeserver -c dev/homeserver.yaml --generate-keys
PYTHONPATH="$PWD" exec "$PY" -m synapse.app.homeserver -c dev/homeserver.yaml
