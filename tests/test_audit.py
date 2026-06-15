"""Tests for the JSON-lines audit log + size-based rotation."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from macos_screen_mcp import audit


def test_record_writes_jsonl(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log = tmp_path / "audit.log"
    monkeypatch.setenv("MACOS_SCREEN_MCP_AUDIT_LOG", str(log))
    audit.record("press_key", allowed=True, owner="PICO-8", window="celeste", detail={"key": "z"})
    entry = json.loads(log.read_text().splitlines()[-1])
    assert entry["tool"] == "press_key"
    assert entry["allowed"] is True
    assert entry["key"] == "z"


def test_audit_rotates_when_over_size(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log = tmp_path / "audit.log"
    monkeypatch.setenv("MACOS_SCREEN_MCP_AUDIT_LOG", str(log))
    monkeypatch.setenv("MACOS_SCREEN_MCP_AUDIT_MAX_BYTES", "300")
    monkeypatch.setenv("MACOS_SCREEN_MCP_AUDIT_BACKUPS", "2")
    for i in range(60):
        audit.record("press_key", allowed=True, owner="X", window="w", detail={"key": "z", "n": i})

    assert log.exists()
    assert log.stat().st_size < 600  # current file stays bounded near the cap
    assert (tmp_path / "audit.log.1").exists()  # rotated at least once
    # No more than `backups` rollover files are kept.
    assert not (tmp_path / "audit.log.3").exists()


def test_rotation_creates_each_backup_in_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log = tmp_path / "audit.log"
    monkeypatch.setenv("MACOS_SCREEN_MCP_AUDIT_LOG", str(log))
    monkeypatch.setenv("MACOS_SCREEN_MCP_AUDIT_MAX_BYTES", "200")
    monkeypatch.setenv("MACOS_SCREEN_MCP_AUDIT_BACKUPS", "2")
    for i in range(80):
        audit.record("press_key", allowed=True, owner="X", window="w", detail={"key": "z", "n": i})
    assert (tmp_path / "audit.log.1").exists()
    assert (tmp_path / "audit.log.2").exists()  # the shift-by-N is fully exercised
    assert not (tmp_path / "audit.log.3").exists()  # backups capped at 2


def test_rotation_backups_zero_truncates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log = tmp_path / "audit.log"
    monkeypatch.setenv("MACOS_SCREEN_MCP_AUDIT_LOG", str(log))
    monkeypatch.setenv("MACOS_SCREEN_MCP_AUDIT_MAX_BYTES", "200")
    monkeypatch.setenv("MACOS_SCREEN_MCP_AUDIT_BACKUPS", "0")
    for i in range(30):
        audit.record("click", allowed=True, owner="X", window="w", detail={"n": i})
    assert log.exists()  # a fresh file after each truncation
    assert not (tmp_path / "audit.log.1").exists()  # no history kept


def test_rotation_disabled_when_max_zero(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log = tmp_path / "audit.log"
    monkeypatch.setenv("MACOS_SCREEN_MCP_AUDIT_LOG", str(log))
    monkeypatch.setenv("MACOS_SCREEN_MCP_AUDIT_MAX_BYTES", "0")
    for i in range(50):
        audit.record("click", allowed=True, owner="X", window="w", detail={"n": i})
    assert not (tmp_path / "audit.log.1").exists()  # never rotates
    assert len(log.read_text().splitlines()) == 50
