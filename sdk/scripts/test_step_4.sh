#!/usr/bin/env bash
# Tests step 4 (Ready for others) of the SDK and saves the results to test-results/step-4.txt.
# It uses a simulated API and made-up data. It needs no token and never contacts Threads.
# The installation check downloads the libraries from PyPI.
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 1
unset THREADS_API_KEY VIRTUAL_ENV

results="test-results/step-4.txt"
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
    echo "Threads SDK, step 4 (Ready for others)"
    echo "Date:   $(date '+%Y-%m-%d %H:%M:%S %Z')"
    echo "Commit: $(git rev-parse --short HEAD) on $(git branch --show-current)"
    echo "Uncommitted changes: $(git status --porcelain -- . | wc -l | tr -d ' ')"

    run "Install" uv sync --locked --quiet
    echo "Python: $(uv run --no-sync python --version 2>&1)"
    run "Guide examples and token safety" uv run --no-sync pytest -q --color=no \
        tests/test_guide.py tests/test_token.py tests/test_doctor.py
    run "Clean installation" bash scripts/check_install.sh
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
