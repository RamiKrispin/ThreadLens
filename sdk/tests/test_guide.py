"""The examples that new users copy have to work."""

from __future__ import annotations

from pathlib import Path

import pytest
from fake_api import NEW_TOKEN, TOKEN
from guide import README, REFERENCE, SETUP, examples, run_examples


def test_readme(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert len(examples(README)) == 1
    run_examples(README, tmp_path)
    shown = capsys.readouterr().out
    assert "Views: " in shown
    assert "Followers: " in shown
    assert "None" not in shown
    assert "18000000000000001 1000 0.01" in shown
    assert TOKEN not in shown
    assert NEW_TOKEN not in shown


def test_reference(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert len(examples(REFERENCE)) == 1
    run_examples(REFERENCE, tmp_path)
    assert "Change in views:" in capsys.readouterr().out


def test_setup_guide(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert len(examples(SETUP)) == 3
    run_examples(SETUP, tmp_path)
    shown = capsys.readouterr().out
    assert "works for 59 days" in shown
    assert "18000000000000001 1000 views, 1.00% engagement" in shown
    assert "The token works until" in shown
    assert TOKEN not in shown
    assert NEW_TOKEN not in shown
    saved = tmp_path / ".threads-token"
    assert saved.read_text() == NEW_TOKEN
    assert saved.stat().st_mode & 0o777 == 0o600


def test_refused_exchange_hides_the_token(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as stopped:
        run_examples(SETUP, tmp_path, secret="wrong")
    assert "Wrong secret for [token]" in str(stopped.value)
    assert not (tmp_path / ".threads-token").exists()
