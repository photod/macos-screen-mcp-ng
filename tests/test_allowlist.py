"""Tests for the default-deny window allowlist (pure Python, no macOS deps)."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from macos_screen_mcp.allowlist import Allowlist, Rule


def _write(tmp_path: Path, body: str) -> Path:
    cfg = tmp_path / "config.toml"
    cfg.write_text(body, encoding="utf-8")
    return cfg


def test_missing_config_denies_everything(tmp_path: Path) -> None:
    al = Allowlist.load(tmp_path / "does-not-exist.toml")
    assert al.can_capture("PICO-8", "game").allowed is False
    assert al.can_interact("PICO-8", "game").allowed is False
    assert "deny-all" in al.source


def test_empty_config_denies(tmp_path: Path) -> None:
    al = Allowlist.load(_write(tmp_path, "# nothing here\n"))
    assert al.can_capture("Safari", "x").allowed is False
    assert al.can_interact("Safari", "x").allowed is False


def test_capture_and_interact_are_independent(tmp_path: Path) -> None:
    al = Allowlist.load(_write(tmp_path, '[[capture]]\nowner = "Safari"\n'))
    assert al.can_capture("Safari", "Home").allowed is True
    assert al.can_interact("Safari", "Home").allowed is False  # not in interact tier


def test_pico8_glob_matches_variants(tmp_path: Path) -> None:
    body = (
        '[[capture]]\nowner = "pico*8"\n'
        '[[interact]]\nowner = "pico*8"\n'
        '[[capture]]\nowner = "fake*08"\n'
        '[[interact]]\nowner = "fake*08"\n'
    )
    al = Allowlist.load(_write(tmp_path, body))
    for owner in ("PICO-8", "pico8", "Pico-8"):
        assert al.can_capture(owner, "anything").allowed is True
        assert al.can_interact(owner, "anything").allowed is True
    for owner in ("FAKE08", "fake-08"):
        assert al.can_interact(owner, "x").allowed is True
    assert al.can_capture("Safari", "x").allowed is False


def test_title_glob(tmp_path: Path) -> None:
    al = Allowlist.load(_write(tmp_path, '[[capture]]\ntitle = "* — Notes"\n'))
    assert al.can_capture("Notes", "Groceries — Notes").allowed is True
    assert al.can_capture("Notes", "Groceries").allowed is False


def test_owner_and_title_both_required(tmp_path: Path) -> None:
    al = Allowlist.load(_write(tmp_path, '[[capture]]\nowner = "Code"\ntitle = "*main.py*"\n'))
    assert al.can_capture("Code", "main.py — repo").allowed is True
    assert al.can_capture("Code", "other.py").allowed is False


def test_denied_reason_is_actionable(tmp_path: Path) -> None:
    al = Allowlist.load(tmp_path / "missing.toml")
    reason = al.can_interact("Terminal", "bash").reason
    assert "Terminal" in reason
    assert "[[interact]]" in reason  # tells the user exactly what to add


def test_empty_rule_never_matches() -> None:
    assert Rule().matches("anything", "anything") is False


def test_non_string_owner_rule_ignored(tmp_path: Path) -> None:
    al = Allowlist.load(_write(tmp_path, "[[capture]]\nowner = 5\n"))
    assert al.can_capture("5", "x").allowed is False  # rule dropped, not a crash


def test_case_insensitive_owner(tmp_path: Path) -> None:
    al = Allowlist.load(_write(tmp_path, '[[interact]]\nowner = "TextEdit"\n'))
    assert al.can_interact("textedit", "Untitled").allowed is True


def test_malformed_config_fails_safe(tmp_path: Path) -> None:
    al = Allowlist.load(_write(tmp_path, "this is = not [valid toml"))
    assert al.can_capture("PICO-8", "x").allowed is False
    assert "parse error" in al.source


def test_capture_profile_fields_parsed(tmp_path: Path) -> None:
    body = '[[capture]]\nowner = "pico*8"\nnative_grid = 128\nresample = "nearest"\n'
    al = Allowlist.load(_write(tmp_path, body))
    rule = al.capture_rule("PICO-8", "celeste")
    assert rule is not None
    assert rule.native_grid == 128
    assert rule.resample == "nearest"
    assert rule.scale is None


def test_capture_profile_region_parsed(tmp_path: Path) -> None:
    body = '[[capture]]\nowner = "pico*8"\nregion = [16, 24, 128, 128]\n'
    al = Allowlist.load(_write(tmp_path, body))
    rule = al.capture_rule("PICO-8", "celeste")
    assert rule is not None
    assert rule.region == (16, 24, 128, 128)


def test_capture_profile_invalid_region_ignored(tmp_path: Path) -> None:
    al = Allowlist.load(_write(tmp_path, '[[capture]]\nowner = "x"\nregion = [1, 2, 3]\n'))
    rule = al.capture_rule("x", "y")
    assert rule is not None
    assert rule.region is None


def test_capture_profile_invalid_values_ignored(tmp_path: Path) -> None:
    body = (
        '[[capture]]\nowner = "x"\n'
        "native_grid = -5\n"  # not positive -> ignored
        "scale = 2.0\n"  # out of (0,1] -> ignored
        'resample = "bogus"\n'  # unknown -> ignored
    )
    al = Allowlist.load(_write(tmp_path, body))
    rule = al.capture_rule("x", "y")
    assert rule is not None
    assert rule.native_grid is None
    assert rule.scale is None
    assert rule.resample is None


def test_unknown_rule_key_warns_but_still_matches(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    body = '[[capture]]\nowner = "x"\ntypo_field = 1\n'
    with caplog.at_level(logging.WARNING, logger="macos_screen_mcp.allowlist"):
        al = Allowlist.load(_write(tmp_path, body))
    assert al.can_capture("x", "y").allowed is True  # unknown key doesn't break the rule
    assert any("typo_field" in r.message for r in caplog.records)
