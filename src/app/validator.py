"""Optional integration with the independently maintained Validator package."""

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


def enable_validator(controller, base, *, allow_loopback):
    """Return whether observation was started and why not."""
    trace('validator_enable_requested')
    if not local_receiver_consented(base, allow_loopback=allow_loopback):
        trace('validator_enable_local_opt_in_required')
        return False, 'local_opt_in_required'
    if not controller.enable(base, allow_loopback=allow_loopback):
        return False, None
    trace('validator_enable_accepted')
    return True, None


def create_validator_controller():
    try:
        from bonkscanner_validator.client import ValidatorClient
    except ModuleNotFoundError as exc:
        # A missing optional package is supported. A broken installation or
        # missing transitive dependency must remain visible, not be disguised.
        if exc.name == 'bonkscanner_validator':
            return None
        raise
    from app.version import CURRENT_VERSION
    return ValidatorClient(scanner_version=CURRENT_VERSION)
