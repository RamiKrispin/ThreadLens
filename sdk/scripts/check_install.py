"""Checks an installed package as a new user has it. Run by check_install.sh, not by uv run."""

from __future__ import annotations

import subprocess
import sys
import tempfile
from importlib import metadata, resources, util
from pathlib import Path

import threads_analytics

results: list[bool] = []


def check(name: str, passed: bool, shown: object) -> None:
    results.append(passed)
    print(f"  {'PASS' if passed else 'FAIL'}  {name}: {shown}")


def main(version: str, with_pandas: bool) -> None:
    package = Path(threads_analytics.__file__)
    check("installed copy is used", "site-packages" in package.parts, package.parent.name)
    about = metadata.metadata("threads-analytics")
    check("version", about["Version"] == version, about["Version"])
    check("license", about["License-Expression"] == "MIT", about["License-Expression"])
    check("types included", resources.files(threads_analytics).joinpath("py.typed").is_file(), "ok")
    has_pandas = util.find_spec("pandas") is not None
    check("pandas only when asked for", has_pandas == with_pandas, has_pandas)

    command = str(Path(sys.executable).parent / "threads-analytics")
    doctor = subprocess.run([command, "doctor"], capture_output=True, text=True, check=False)  # noqa: S603
    lines = doctor.stdout.strip().splitlines() or [doctor.stderr]
    check("doctor explains a missing token", doctor.returncode == 1 and "not set" in lines[0], "ok")

    # The simulated API and the guide's examples come from the repository, the SDK does not.
    sys.path.insert(0, str(Path(__file__).parents[1] / "tests"))
    from guide import README, REFERENCE, SETUP, recent_account, run_examples

    for document in (SETUP, README, REFERENCE):
        print(f"\n  Examples in {document.name}:")
        with tempfile.TemporaryDirectory() as home:
            run_examples(document, Path(home))
        check(f"examples in {document.name}", True, "all ran")

    with recent_account().client() as client:
        posts = list(client.iter_posts())
    try:
        found = f"{len(threads_analytics.to_dataframe(posts))} rows"
    except ImportError as err:
        found = str(err)
    check("table", ("rows" if with_pandas else "pip install") in found, found)


if __name__ == "__main__":
    main(sys.argv[1], with_pandas="pandas" in sys.argv[2:])
    print(f"\n{sum(results)} of {len(results)} checks passed")
    sys.exit(0 if all(results) else 1)
