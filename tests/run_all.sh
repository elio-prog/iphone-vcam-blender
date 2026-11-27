#!/bin/bash
# Run every automated test: Python, Swift (VCamCore), Blender headless.
set -eo pipefail
cd "$(dirname "$0")/.."
BLENDER="${BLENDER:-/Applications/Blender.app/Contents/MacOS/Blender}"

echo "== pytest"
.venv/bin/python -m pytest -q

echo "== swift test (ios/VCamCore)"
(cd ios/VCamCore && swift build -q && swift test 2>&1 | grep -E "Executed [0-9]+ tests" | tail -1)

echo "== Blender headless"
"$BLENDER" --background --factory-startup --python tests/blender/test_addon_headless.py 2>&1 \
    | grep -E "^(PASS|FAIL|SKIP|TIMING)|passed, "
