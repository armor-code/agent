#!/bin/sh
# Run the L2 cases in the agent image. Usage: sh run_all.sh [case ...]
# T0 needs the ORIGINAL worker.py: run it with WORKER_FILE=<path of the original file>.
# Set DOCKER_CONFIG when ~/.docker/config.json is not readable.
HERE="$(cd "$(dirname "$0")" && pwd)"
WORKER_FILE="${WORKER_FILE:-$HERE/../../app/worker.py}"
IMAGE="${IMAGE:-armorcode/armorcode-web-agent:latest}"
CASES="${*:-T3 T4 T5 T5b T6 T7 T8 T8b T9 T12 T14}"
for case in $CASES; do
  echo "=== $case"
  docker run --rm --platform linux/amd64 \
    -v "$WORKER_FILE":/usr/src/app/worker.py:ro \
    -v "$HERE":/tests:ro \
    --entrypoint /usr/src/venv/bin/python3 "$IMAGE" /tests/run_case.py "$case"
done
