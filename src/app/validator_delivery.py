"""Resume an enrolled, completed run without starting the observer."""
import os
from pathlib import Path
import threading

from app import config
from app.validator import local_receiver_consented


def create_delivery(base, allow_loopback):
    if (os.environ.get('BONKSCANNER_VALIDATOR_DELIVERY_TEST') != '1'
            or not local_receiver_consented(base, allow_loopback=allow_loopback)
            or config.profile_read_only_reason()):
        return None
    try:
        from bonkscanner_validator.delivery_store import (
            CompletedRunDelivery, CompletedRunStore, existing_transport_sender,
        )
        directory = Path(config.config_path).parent / 'validator-delivery'
        if not directory.is_absolute():
            return None
        directory.mkdir(mode=0o700, exist_ok=True)
        return DeliveryBridge(base, CompletedRunStore(directory), CompletedRunDelivery,
                              existing_transport_sender())
    except (ImportError, OSError, ValueError):
        return None


class DeliveryBridge:
    """Keep network and protected storage off Qt, and report writes on Qt."""
    def __init__(self, base, store, delivery_type, sender):
        self.base = base
        self.store = store
        self._revoked = threading.Event()
        self._stopped = threading.Event()
        self._worker = None
        self._confirmed = None
        self._pending = None
        self._diagnostic_lock = threading.Lock()
        self._witness_diagnostics = {}
        self._witness_diagnostics_omitted = 0
        self._delivery = delivery_type(store, receiver_url=base, consent=self.consented,
                                       sender=sender, restore_finish=self._restore,
                                       record_unconfirmed=self._unconfirmed)

    def consented(self, receiver):
        return (receiver == self.base and not self._revoked.is_set()
                and os.environ.get('BONKSCANNER_VALIDATOR_DELIVERY_TEST') == '1'
                and local_receiver_consented(receiver, allow_loopback=True))

    def revoke(self):
        self._revoked.set()
        self.stop()

    def stop(self):
        # Scanner shutdown stops background sends. The observer can still
        # hand off the tail during its bounded close if consent is current.
        self._stopped.set()

    def _restore(self, receiver, session, accepted_at, *, started=None, reason=None):
        key = (receiver, session, accepted_at, started, reason)
        if key == self._confirmed:
            return True
        self._pending = key
        return False

    def _unconfirmed(self, receiver, session, *, started, reason):
        return self._restore(receiver, session, None, started=started, reason=reason)

    def poll(self, reports):
        if self._stopped.is_set() or not self.consented(self.base):
            return
        if self._worker is not None and self._worker.is_alive():
            return
        if self._pending is not None:
            receiver, session, accepted_at, started, reason = self._pending
            saved = (reports.restore_unconfirmed(receiver, session, started=started, reason=reason)
                     if accepted_at is None else
                     reports.restore_finish(receiver, session, accepted_at, started=started))
            if not saved:
                return
            self._confirmed, self._pending = self._pending, None
        self._worker = threading.Thread(target=self._run, name='ValidatorDelivery', daemon=True)
        self._worker.start()

    def _run(self):
        while not self._stopped.is_set() and self.consented(self.base):
            result = self._delivery.step()
            # Consume optional outcomes before the next step can replace the
            # progress result. They never participate in history/queue ACKs.
            self._consume_witness(result)
            status = result['status']
            if status == 'history_pending' or self._pending is not None:
                return
            if status in ('idle', 'consent_required', 'receiver_changed'):
                self.stop()
                return
            if status == 'delivered' or result.get('history_restored'):
                self._confirmed = None
            if status not in ('progress', 'finish_confirmed', 'delivered', 'expired'):
                self._stopped.wait(2)

    def _consume_witness(self, result):
        outcome=result.get('census_witness')
        if outcome is None:return
        from bonkscanner_validator.witness_transport import DeliveryDiagnostics
        session=result.get('session');context=outcome.get('context') or {}
        if (result.get('receiver','').rstrip('/')!=self.base.rstrip('/')
                or not session or context.get('session')!=session):
            with self._diagnostic_lock:self._witness_diagnostics_omitted+=1
            return
        with self._diagnostic_lock:
            if session not in self._witness_diagnostics and len(self._witness_diagnostics)>=32:
                del self._witness_diagnostics[next(iter(self._witness_diagnostics))]
                self._witness_diagnostics_omitted+=1
            self._witness_diagnostics.setdefault(session,DeliveryDiagnostics()).add(outcome)

    def diagnostics(self):
        """Current delivery only; Receiver owns retained per-check assessment."""
        with self._diagnostic_lock:
            return {'census_witness':{key:value.snapshot() for key,value in self._witness_diagnostics.items()},
                    'sessions_omitted':self._witness_diagnostics_omitted}
