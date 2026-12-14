"""Exercises the atomic usage snapshot writer and its wiring into the
claude_code and antigravity adapters. Snapshot failures must never break
a statusline render, and one harness's entry must never clobber the
other's.
"""
import io
import json
import os
import re
import sys
from datetime import datetime

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.realpath(__file__))))

from omniline import snapshot  # noqa: E402
from omniline.adapters import antigravity, claude_code  # noqa: E402


def _set_snapshot_env(tmp_path, monkeypatch):
    target = tmp_path / "snapshot" / "usage.json"
    monkeypatch.setenv("OMNILINE_SNAPSHOT_PATH", str(target))
    monkeypatch.setenv("OMNILINE_TEST_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    return target


def _mock_common(monkeypatch):
    monkeypatch.setattr(claude_code.clauth, "get_account", lambda: "personal")
    monkeypatch.setattr(claude_code.git, "get_branch", lambda cwd: "main")
    monkeypatch.setattr(antigravity.clauth, "get_account", lambda: "personal")
    monkeypatch.setattr(antigravity.git, "get_branch", lambda cwd: "main")


def _strip_ansi(text):
    return re.sub(r"\x1b\[[0-9;]*m", "", text)


def _run_adapter(monkeypatch, adapter, payload):
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    adapter.main()


# --- snapshot_path() ------------------------------------------------------

def test_snapshot_path_prefers_override_then_xdg(tmp_path, monkeypatch):
    monkeypatch.setenv("OMNILINE_SNAPSHOT_PATH", "~/custom/usage.json")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    assert snapshot.snapshot_path() == os.path.expanduser("~/custom/usage.json")

    monkeypatch.delenv("OMNILINE_SNAPSHOT_PATH")
    assert snapshot.snapshot_path() == str(tmp_path / "state" / "omniline" / "usage.json")


# --- record() -------------------------------------------------------------

def test_record_creates_parents_and_merges_harnesses(tmp_path, monkeypatch):
    target = _set_snapshot_env(tmp_path, monkeypatch)

    assert snapshot.record("claude_code", {"model": "sonnet"}, now=100.0) is True
    assert target.is_file(), "missing parent directories must be created"
    assert snapshot.record("antigravity", {"model": "gemini"}, now=200.0) is True

    data = json.loads(target.read_text())
    assert data["version"] == 1
    assert data["updated_at"] == 200.0
    assert data["harnesses"]["claude_code"] == {"model": "sonnet", "updated_at": 100.0}
    assert data["harnesses"]["antigravity"] == {"model": "gemini", "updated_at": 200.0}


@pytest.mark.parametrize("existing", ["{ not valid json", "[1, 2, 3]"])
def test_record_recovers_from_corrupt_or_non_object_json(
    tmp_path, monkeypatch, existing
):
    target = _set_snapshot_env(tmp_path, monkeypatch)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(existing)

    assert snapshot.record("claude_code", {"model": "sonnet"}, now=1.0) is True

    data = json.loads(target.read_text())
    assert data["version"] == 1
    assert data["harnesses"] == {"claude_code": {"model": "sonnet", "updated_at": 1.0}}


def test_record_returns_false_when_target_unwritable(tmp_path, monkeypatch):
    parent_file = tmp_path / "not-a-dir"
    parent_file.write_text("i am a regular file")
    target = parent_file / "usage.json"
    monkeypatch.setenv("OMNILINE_SNAPSHOT_PATH", str(target))

    assert snapshot.record("claude_code", {"model": "sonnet"}) is False
    assert not target.exists()


# --- adapter end-to-end ---------------------------------------------------

def test_claude_code_main_records_snapshot_and_still_renders(
    tmp_path, monkeypatch, capsys
):
    target = _set_snapshot_env(tmp_path, monkeypatch)
    _mock_common(monkeypatch)
    payload = {
        "cwd": "/tmp/demo",
        "model": {"display_name": "Claude Sonnet 4.5 (high)"},
        "context_window": {"used_percentage": 42},
        "rate_limits": {
            "five_hour": {"used_percentage": 12.5, "resets_at": 1700000000},
            "seven_day": {"used_percentage": 30, "resets_at": 1700003600},
        },
    }

    _run_adapter(monkeypatch, claude_code, payload)

    out = capsys.readouterr().out
    out = _strip_ansi(out)
    assert "Claude Sonnet 4.5" in out
    assert "demo:main" in out

    entry = json.loads(target.read_text())["harnesses"]["claude_code"]
    assert entry["account"] == "personal"
    assert entry["model"] == "Claude Sonnet 4.5"
    assert entry["context_used_pct"] == 42
    assert entry["rate_limits"] == {
        "five_hour": {"used_percentage": 12.5, "resets_at": 1700000000},
        "seven_day": {"used_percentage": 30.0, "resets_at": 1700003600},
    }


def test_antigravity_main_records_quota_without_erasing_claude(
    tmp_path, monkeypatch, capsys
):
    target = _set_snapshot_env(tmp_path, monkeypatch)
    _mock_common(monkeypatch)
    fixed_now = 1_700_000_000.0
    monkeypatch.setattr(
        antigravity,
        "time",
        type("FakeTime", (), {"time": staticmethod(lambda: fixed_now)}),
    )

    # Seed a claude_code entry first to prove antigravity merges, not clobbers.
    _run_adapter(
        monkeypatch,
        claude_code,
        {
            "model": {"display_name": "Claude Sonnet 4.5"},
            "context_window": {"used_percentage": 10},
        },
    )
    capsys.readouterr()

    payload = {
        "cwd": "/tmp/demo",
        "model": {"display_name": "Gemini 3 Pro"},
        "context_window": {"used_percentage": 18},
        "quota": {
            "gemini/5h": {"remaining_fraction": 0.75, "reset_in_seconds": 120},
            "third-party/weekly": {
                "remaining_fraction": 0.5,
                "reset_time": "2026-01-01T00:00:00Z",
            },
            "ignored": {"remaining_fraction": None},
        },
    }

    _run_adapter(monkeypatch, antigravity, payload)

    out = capsys.readouterr().out
    out = _strip_ansi(out)
    assert "Gemini 3 Pro" in out
    assert "demo:main" in out

    data = json.loads(target.read_text())
    assert set(data["harnesses"]) == {"claude_code", "antigravity"}

    entry = data["harnesses"]["antigravity"]
    assert entry["account"] == "personal"
    assert entry["model"] == "Gemini 3 Pro"
    assert entry["context_used_pct"] == 18
    assert entry["quota"] == {
        "gemini/5h": {
            "used_percentage": 25.0,
            "remaining_fraction": 0.75,
            "resets_at": fixed_now + 120,
            "reset_in_seconds": 120,
        },
        "third-party/weekly": {
            "used_percentage": 50.0,
            "remaining_fraction": 0.5,
            "resets_at": datetime.fromisoformat(
                "2026-01-01T00:00:00+00:00"
            ).timestamp(),
            "reset_in_seconds": None,
        },
    }


def test_empty_payload_does_not_create_snapshot(tmp_path, monkeypatch, capsys):
    target = _set_snapshot_env(tmp_path, monkeypatch)
    _mock_common(monkeypatch)

    _run_adapter(monkeypatch, claude_code, {})
    assert "AGY" in capsys.readouterr().out
    assert not target.exists()

    _run_adapter(monkeypatch, antigravity, {})
    assert "AGY" in capsys.readouterr().out
    assert not target.exists()