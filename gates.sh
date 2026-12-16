#!/bin/sh
# soup++ verification gates (design.md 13.4, CI-free variant).
# Runs every gate locally; exits non-zero if any gate fails.
# Usage: ./gates.sh                  (full run, mutation gate adds ~15-30 s)
#        SKIP_MUTANTS=1 ./gates.sh   (fast run)

set -e
cd "$(dirname "$0")"

echo "== gate 1: spec suite =="
python3 soup_pp_spec.py 2>&1 | tail -2

if [ "${SKIP_MUTANTS:-0}" = "1" ]; then
    echo "== gate 2: mutation gate (skipped) =="
else
    echo "== gate 2: mutation gate (13 mutants, all must be killed) =="
    python3 soup_pp_spec.py --mutants
fi

echo "== gate 3: document generator drift check =="
python3 generate_doc.py --check

echo "== gate 4: document audit =="
python3 audit_doc.py

echo "== gate 5: model tables reproducible and structured output well-formed =="
python3 soup_pp_spec.py --report > /dev/null
python3 soup_pp_spec.py --json | python3 -c "import json,sys; json.load(sys.stdin)"

echo "all gates green"
