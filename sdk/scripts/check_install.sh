#!/usr/bin/env bash
# Builds the package and installs it in new, empty environments outside this folder.
# Needs no token and never contacts Threads. Installing downloads the libraries from PyPI.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
sdk="$PWD"
unset THREADS_API_KEY VIRTUAL_ENV PYTHONPATH

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
uv build --quiet --out-dir "$work/dist"
version="$(uv version --short)"
wheel="$work/dist/threads_analytics-$version-py3-none-any.whl"
source="$work/dist/threads_analytics-$version.tar.gz"

check() {
    local name="$1" package="$2"
    shift 2
    uv venv --quiet --python "${UV_PYTHON:-3.13}" "$work/$name"
    uv pip install --quiet --python "$work/$name" "$package"
    (cd "$work" && "$work/$name/bin/python" -W ignore "$sdk/scripts/check_install.py" "$version" "$@")
}

echo "Wheel, without pandas"
check plain "$wheel"
echo
echo "Source package, with pandas"
check pandas "$source[pandas]" pandas
