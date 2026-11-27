"""Optional integration with the independently maintained Validator package."""

import os
from urllib.parse import urlsplit

from infra.scenario_trace import trace


def is_loopback_url(url):
    try:
        return urlsplit(url).hostname in ('127.0.0.1', 'localhost', '::1')
    except ValueError:
        return False


def enable_validator(controller, base, *, allow_loopback, detach_receipts=None):
    trace('validator_enable_requested')
    options = {}
    module_receiver = None
    local = allow_loopback and is_loopback_url(base)
    current_requested = local and os.environ.get('BONKSCANNER_VALIDATOR_CATALOGUE_READ_TEST') == '1'
    if current_requested:
        # The final pilot is one indivisible profile, not a request to
        # fall back to an older assessor if any prerequisite is absent.
        required = ('BONKSCANNER_VALIDATOR_CONTINUOUS_TEST',
                    'BONKSCANNER_VALIDATOR_SCANNER_MODULE_READ_TEST',
                    'BONKSCANNER_VALIDATOR_SCANNER_HANDLE_TEST')
        module_receiver = getattr(controller, 'note_scanner_module_lookup', None)
        if not all(os.environ.get(flag) == '1' for flag in required) or not callable(module_receiver):
            trace('validator_enable_incompatible_profile')
            return False, detach_receipts
        from infra.memory.reader import game_read_handle_snapshot
        options.update(audit_period=True, audit_period_expected_reads=True, audit_period_explorer_read_use=True,
                       audit_period_defender_read_use=True, audit_period_wmi_read_use=True, continuous_etw=True,
                       audit_period_scanner_module_read_use=True, scanner_handle_snapshot=game_read_handle_snapshot,
                       audit_period_catalogue_read_use=True)
    elif (local and os.environ.get('BONKSCANNER_VALIDATOR_CONTINUOUS_TEST') == '1'):
        options.update(audit_period=True, audit_period_expected_reads=True, audit_period_explorer_read_use=True,
                       audit_period_defender_read_use=True, audit_period_wmi_read_use=True, continuous_etw=True)
        if os.environ.get('BONKSCANNER_VALIDATOR_SCANNER_MODULE_READ_TEST') == '1':
            module_receiver = getattr(controller, 'note_scanner_module_lookup', None)
            if callable(module_receiver):
                options['audit_period_scanner_module_read_use'] = True
        if (options.get('audit_period_scanner_module_read_use')
                and os.environ.get('BONKSCANNER_VALIDATOR_SCANNER_HANDLE_TEST') == '1'):
            from infra.memory.reader import game_read_handle_snapshot
            options['scanner_handle_snapshot'] = game_read_handle_snapshot
    if not controller.enable(base, allow_loopback=allow_loopback, protocol_version='3', **options):
        return False, detach_receipts

    if detach_receipts is not None:
        detach_receipts()
    detach_receipts = None
    if 'audit_period_scanner_module_read_use' in options:
        from infra.memory.reader import set_game_module_lookup_receiver
        detach_receipts = set_game_module_lookup_receiver(module_receiver)
    trace('validator_enable_accepted')
    return True, detach_receipts


def create_validator_controller():
    try:
        from bonkscanner_validator.controller import ValidatorController
    except ModuleNotFoundError as exc:
        # A missing optional package is supported. A broken installation or
        # missing transitive dependency must remain visible, not be disguised.
        if exc.name == 'bonkscanner_validator':
            return None
        raise
    from app.version import CURRENT_VERSION
    return ValidatorController(scanner_version=CURRENT_VERSION)
