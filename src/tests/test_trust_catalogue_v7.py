"""Scanner opt-in propagation with a fake controller and memory hook."""
from types import SimpleNamespace
from unittest.mock import Mock
import sys
import pytest
from app import validator


@pytest.mark.parametrize("flag", [None, "0", "1"])
def test_trust_opt_in_requires_existing_local_consent(monkeypatch, flag):
    if flag is None:
        monkeypatch.delenv("BONKSCANNER_VALIDATOR_TRUST_CATALOGUE_V7_TEST", raising=False)
    else:
        monkeypatch.setenv("BONKSCANNER_VALIDATOR_TRUST_CATALOGUE_V7_TEST", flag)
    monkeypatch.delenv("BONKSCANNER_VALIDATOR_CATALOGUE_READ_TEST", raising=False)
    monkeypatch.setattr(validator, "trace", Mock())
    hook = Mock(return_value=Mock())
    monkeypatch.setitem(sys.modules, "infra.memory.reader", SimpleNamespace(
        game_read_handle_snapshot=lambda: None, set_game_module_lookup_receiver=hook))
    controller = SimpleNamespace(enable=Mock(return_value=True), note_scanner_module_lookup=Mock())
    base = "http://127.0.0.1:18270"
    assert validator.enable_validator(controller, base, allow_loopback=True)[0] is False
    controller.enable.assert_not_called()
    monkeypatch.setenv("BONKSCANNER_VALIDATOR_CATALOGUE_READ_TEST", "1")
    assert validator.enable_validator(controller, base, allow_loopback=True)[0] is True
    assert controller.enable.call_args.kwargs.get("trust_catalogue_v7", False) is (flag == "1")
    hook.assert_called_once_with(controller.note_scanner_module_lookup)


@pytest.mark.parametrize("base,allow", [
    ("https://example.com", True),
    ("http://192.0.2.1:18270", True),
    ("http://127.0.0.1:18270", False),
    ("https://127.0.0.1:18270", True),
])
def test_catalogue_flags_do_not_authorize_remote_or_unconsented_transport(monkeypatch, base, allow):
    monkeypatch.setenv("BONKSCANNER_VALIDATOR_TRUST_CATALOGUE_V7_TEST", "1")
    monkeypatch.setenv("BONKSCANNER_VALIDATOR_CATALOGUE_READ_TEST", "1")
    monkeypatch.setattr(validator, "trace", Mock())
    controller = SimpleNamespace(enable=Mock(), note_scanner_module_lookup=Mock())
    assert validator.enable_validator(controller, base, allow_loopback=allow)[0] is False
    controller.enable.assert_not_called()
