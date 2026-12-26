#!/usr/bin/env bash
# Tests step 3 (Live check) of the SDK and saves the results to test-results/step-3.txt.
#
# It needs THREADS_API_KEY, your 60-day Threads user token. The token is sent only to Threads
# (graph.threads.com), only to read, and is never shown or saved. It is not refreshed or changed.
# The results hold your username and stats, and git ignores them.
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 1
unset VIRTUAL_ENV

if [ -z "${THREADS_API_KEY:-}" ]; then
    echo "THREADS_API_KEY is not set in this terminal. Set it to your Threads token and try again."
    exit 1
fi

results="test-results/step-3.txt"
mkdir -p test-results
failed=0

run() {
    local name="$1"
    shift
    printf '\n=== %s\n' "$name"
    if "$@" 2>&1; then
        printf -- '--- PASS: %s\n' "$name"
    else
        printf -- '--- FAIL: %s\n' "$name"
        failed=$((failed + 1))
    fi
}

# Runs without the token, so these parts can't reach your account.
offline() {
    env -u THREADS_API_KEY uv run --no-sync "$@"
}

token_not_saved() {
    uv run --no-sync python - "$results" <<'PYTHON'
import os
import sys
from pathlib import Path
from urllib.parse import quote

token = os.environ["THREADS_API_KEY"].strip()
text = Path(sys.argv[1]).read_text()
found = token in text or quote(token, safe="") in text
print("The token is in the results!" if found else "The token is not in the results.")
sys.exit(found)
PYTHON
}

all_checks() {
    echo "Threads SDK, step 3 (Live check)"
    echo "Date:   $(date '+%Y-%m-%d %H:%M:%S %Z')"
    echo "Commit: $(git rev-parse --short HEAD) on $(git branch --show-current)"
    echo "Uncommitted changes: $(git status --porcelain -- . | wc -l | tr -d ' ')"

    run "Install" uv sync --locked --quiet
    echo "Python: $(uv run --no-sync python --version 2>&1)"
    run "Setup checks on your account" uv run --no-sync threads-analytics doctor
    run "SDK against the notebooks, on your account" \
        uv run --no-sync python scripts/compare_with_notebooks.py
    run "Token refresh, simulated" offline pytest -q --color=no tests/test_doctor.py -k refresh
    run "Step 1 features, simulated" offline python scripts/step_1_demo.py
    run "Step 2 features, simulated" offline python scripts/step_2_demo.py
    run "Tests" offline pytest -q --color=no
    run "Code style" offline ruff check --quiet .
    run "Formatting" offline ruff format --check --quiet .
    run "Types" offline mypy --no-color-output
    return "$failed"
}

all_checks | tee "$results"
failed=${PIPESTATUS[0]}
{
    run "Token stays out of the results" token_not_saved
    echo
    if [ "$failed" -eq 0 ]; then
        echo "RESULT: ALL PASSED"
    else
        echo "RESULT: $failed FAILED"
    fi
} >>"$results"
tail -n 6 "$results"
echo
echo "Saved to $PWD/$results"
exit "$failed"
