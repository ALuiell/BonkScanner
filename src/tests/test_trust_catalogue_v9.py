"""Offline checks for the Scanner's experimental catalogue selection."""
from types import SimpleNamespace
from unittest.mock import Mock
import sys

import pytest

from app import validator


@pytest.fixture
def setup_controller(monkeypatch):
    for version in (7, 8, 9):
        monkeypatch.delenv(f"BONKSCANNER_VALIDATOR_TRUST_CATALOGUE_V{version}_TEST", raising=False)
    monkeypatch.setenv("BONKSCANNER_VALIDATOR_CATALOGUE_READ_TEST", "1")
    monkeypatch.setattr(validator, "trace", Mock())
    hook = Mock(return_value=Mock())
    monkeypatch.setitem(sys.modules, "infra.memory.reader", SimpleNamespace(
        game_read_handle_snapshot=lambda: None, set_game_module_lookup_receiver=hook))
    return SimpleNamespace(enable=Mock(return_value=True), note_scanner_module_lookup=Mock()), hook


@pytest.mark.parametrize("flag", [None, "0", "1", "true"])
def test_v9_requires_explicit_flag_and_local_consent(monkeypatch, setup_controller, flag):
    controller, hook = setup_controller
    if flag is not None:
        monkeypatch.setenv("BONKSCANNER_VALIDATOR_TRUST_CATALOGUE_V9_TEST", flag)
    monkeypatch.delenv("BONKSCANNER_VALIDATOR_CATALOGUE_READ_TEST")
    args = (controller, "http://127.0.0.1:18270")
    assert validator.enable_validator(*args, allow_loopback=True)[0] is False
    controller.enable.assert_not_called()
    monkeypatch.setenv("BONKSCANNER_VALIDATOR_CATALOGUE_READ_TEST", "1")
    assert validator.enable_validator(*args, allow_loopback=True)[0] is True
    assert controller.enable.call_args.kwargs.get("trust_catalogue_v9", False) is (flag == "1")
    hook.assert_called_once()


@pytest.mark.parametrize("other", [7, 8])
def test_v9_rejects_another_catalogue(monkeypatch, setup_controller, other):
    controller, hook = setup_controller
    monkeypatch.setenv("BONKSCANNER_VALIDATOR_TRUST_CATALOGUE_V9_TEST", "1")
    monkeypatch.setenv(f"BONKSCANNER_VALIDATOR_TRUST_CATALOGUE_V{other}_TEST", "1")
    result = validator.enable_validator(controller, "http://127.0.0.1:18270", allow_loopback=True)
    assert result == (False, None, "incompatible_profile")
    controller.enable.assert_not_called()
    hook.assert_not_called()


def test_v9_fails_closed_with_old_controller(monkeypatch, setup_controller):
    controller, hook = setup_controller
    monkeypatch.setenv("BONKSCANNER_VALIDATOR_TRUST_CATALOGUE_V9_TEST", "1")
    def old_enable(base):
        pytest.fail("incompatible controller must not be invoked")
    controller.enable = old_enable
    assert validator.enable_validator(controller, "http://127.0.0.1:18270", allow_loopback=True) == (
        False, None, "incompatible_profile")
    hook.assert_not_called()
