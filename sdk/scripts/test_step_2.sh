#!/usr/bin/env bash
# Tests step 2 (Stats and KPIs) of the SDK and saves the results to test-results/step-2.txt.
# It uses a simulated API and made-up data. It needs no token and never contacts Threads.
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 1
unset THREADS_API_KEY VIRTUAL_ENV

results="test-results/step-2.txt"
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

all_checks() {
    echo "Threads SDK, step 2 (Stats and KPIs)"
    echo "Date:   $(date '+%Y-%m-%d %H:%M:%S %Z')"
    echo "Commit: $(git rev-parse --short HEAD) on $(git branch --show-current)"
    echo "Uncommitted changes: $(git status --porcelain -- . | wc -l | tr -d ' ')"

    run "Install" uv sync --locked --quiet
    echo "Python: $(uv run --no-sync python --version 2>&1)"
    run "Step 1 features" uv run --no-sync python scripts/step_1_demo.py
    run "Step 2 features" uv run --no-sync python scripts/step_2_demo.py
    run "Tests" uv run --no-sync pytest -q --color=no
    run "Code style" uv run --no-sync ruff check --quiet .
    run "Formatting" uv run --no-sync ruff format --check --quiet .
    run "Types" uv run --no-sync mypy --no-color-output

    echo
    if [ "$failed" -eq 0 ]; then
        echo "RESULT: ALL PASSED"
    else
        echo "RESULT: $failed FAILED"
    fi
    return "$failed"
}

all_checks | tee "$results"
status=${PIPESTATUS[0]}
echo
echo "Saved to $PWD/$results"
exit "$status"
