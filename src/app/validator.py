"""Optional integration with the independently maintained Validator package."""

import inspect
import os
from urllib.parse import urlsplit

from infra.scenario_trace import trace


def is_loopback_url(url):
    try:
        endpoint = urlsplit(url)
        return endpoint.scheme == 'http' and endpoint.hostname in ('127.0.0.1', 'localhost', '::1')
    except ValueError:
        return False


def local_receiver_consented(base, *, allow_loopback):
    return (allow_loopback is True and is_loopback_url(base)
            and os.environ.get('BONKSCANNER_VALIDATOR_CATALOGUE_READ_TEST') == '1')


def permitted_operations_preview():
    return os.environ.get('BONKSCANNER_VALIDATOR_PERMITTED_OPERATIONS_TEST') == '1'


def enable_validator(controller, base, *, allow_loopback, detach_receipts=None, delivery=None):
    trace('validator_enable_requested')
    if not local_receiver_consented(base, allow_loopback=allow_loopback):
        trace('validator_enable_local_opt_in_required')
        return False, detach_receipts, 'local_opt_in_required'

    from infra.memory.reader import game_read_handle_snapshot, set_game_module_lookup_receiver

    module_receiver = getattr(controller, 'note_scanner_module_lookup', None)
    options = dict(
        allow_loopback=allow_loopback, protocol_version='3',
        audit_period=True, audit_period_expected_reads=True, audit_period_explorer_read_use=True,
        audit_period_defender_read_use=True, audit_period_wmi_read_use=True, continuous_etw=True,
        audit_period_scanner_module_read_use=True, scanner_handle_snapshot=game_read_handle_snapshot,
        audit_period_catalogue_read_use=True,
    )
    if os.environ.get('BONKSCANNER_VALIDATOR_PROCESS_EVIDENCE_TEST') == '1':
        options['audit_period_process_evidence'] = True
        if os.environ.get('BONKSCANNER_VALIDATOR_SCANNER_LIFETIME_CUSTODY_TEST') == '1':
            options['audit_period_scanner_lifetime'] = True
    # An old receiver rejects an unknown seventeenth Create feature. Require
    # separate consent for a coordinated, schema-compatible local test pair.
    if os.environ.get('BONKSCANNER_VALIDATOR_PRE_START_CARRY_TEST') == '1':
        options['audit_period_pre_start_carry'] = True
    if permitted_operations_preview():
        options['audit_period_permitted_operations'] = True
        if os.environ.get('BONKSCANNER_VALIDATOR_OPERATION_EVIDENCE_V2_TEST') == '1':
            options['audit_period_operation_evidence_v2'] = True
            if os.environ.get('BONKSCANNER_VALIDATOR_SCANNER_LIFETIME_CUSTODY_TEST') == '1':
                options['audit_period_scanner_lifetime'] = True
    if os.environ.get('BONKSCANNER_VALIDATOR_TRUST_CATALOGUE_V7_TEST') == '1':
        options['trust_catalogue_v7'] = True
    if os.environ.get('BONKSCANNER_VALIDATOR_TRUST_CATALOGUE_V8_TEST') == '1':
        if options.get('trust_catalogue_v7'):
            return False, detach_receipts, 'incompatible_profile'
        options['trust_catalogue_v8'] = True
    if os.environ.get('BONKSCANNER_VALIDATOR_TRUST_CATALOGUE_V9_TEST') == '1':
        if options.get('trust_catalogue_v7') or options.get('trust_catalogue_v8'):
            return False, detach_receipts, 'incompatible_profile'
        options['trust_catalogue_v9'] = True
    if delivery is not None and delivery.consented(base):
        options.update(delivery_store=delivery.store, delivery_consent=delivery.consented)
    try:
        inspect.signature(controller.enable).bind(base, **options)
    except (TypeError, ValueError):
        module_receiver = None
    if not callable(module_receiver):
        trace('validator_enable_incompatible_profile')
        return False, detach_receipts, 'incompatible_profile'
    if not controller.enable(base, **options):
        return False, detach_receipts, None

    if detach_receipts is not None:
        detach_receipts()
    detach_receipts = set_game_module_lookup_receiver(module_receiver)
    trace('validator_enable_accepted')
    return True, detach_receipts, None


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
