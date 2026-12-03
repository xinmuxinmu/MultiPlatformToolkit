"""Account saves survive transient locks without destroying prior data."""
from pathlib import Path
import sys
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from app import file_io


def locked_file_error():
    error = PermissionError("file temporarily open")
    error.winerror = 32
    return error


def test_transient_windows_lock_preserves_old_data_until_atomic_replace(tmp_path, monkeypatch):
    destination = tmp_path / "accounts.json"
    source = tmp_path / "accounts.tmp"
    destination.write_text("previous accounts")
    source.write_text("updated accounts")
    real_replace = file_io.os.replace
    attempts = []

    def replace(src, dst):
        attempts.append(True)
        if len(attempts) < 3:
            raise locked_file_error()
        return real_replace(src, dst)

    def wait(_delay):
        assert destination.read_text() == "previous accounts"
        assert source.read_text() == "updated accounts"

    monkeypatch.setattr(file_io.os, "replace", replace)
    monkeypatch.setattr(file_io.time, "sleep", wait)
    file_io.replace_file(source, destination)
    assert destination.read_text() == "updated accounts"
    assert not source.exists()


def test_persistent_lock_reports_failure_and_keeps_previous_accounts(tmp_path, monkeypatch):
    destination = tmp_path / "accounts.json"
    destination.write_text("previous accounts")
    replace = Mock(side_effect=locked_file_error())
    monkeypatch.setattr(file_io.os, "replace", replace)
    monkeypatch.setattr(file_io.time, "sleep", lambda _: None)
    with pytest.raises(PermissionError):
        file_io.replace_file(tmp_path / "accounts.tmp", destination)
    assert replace.call_count == 5
    assert destination.read_text() == "previous accounts"


def test_other_permission_failures_are_reported_without_retry(monkeypatch):
    replace = Mock(side_effect=PermissionError("read-only directory"))
    monkeypatch.setattr(file_io.os, "replace", replace)
    wait = Mock()
    monkeypatch.setattr(file_io.time, "sleep", wait)
    with pytest.raises(PermissionError):
        file_io.replace_file("source", "destination")
    replace.assert_called_once()
    wait.assert_not_called()
