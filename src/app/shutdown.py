"""Shared application shutdown deadline and result contracts."""

from __future__ import annotations

from dataclasses import dataclass, field
import time
import math
from typing import Callable


DEFAULT_SHUTDOWN_TIMEOUT_SECONDS = 15.0
FORCED_SHUTDOWN_EXIT_CODE = 3
VALIDATOR_SHUTDOWN_RESERVE_SECONDS = 3.0


@dataclass(frozen=True)
class ShutdownDeadline:
    """One monotonic budget shared by every runtime owner."""

    started_at: float
    expires_at: float
    _clock: Callable[[], float] = field(repr=False, compare=False)

    @classmethod
    def after(
        cls,
        seconds: float = DEFAULT_SHUTDOWN_TIMEOUT_SECONDS,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> "ShutdownDeadline":
        started_at = clock()
        return cls(
            started_at=started_at,
            expires_at=started_at + max(0.0, float(seconds)),
            _clock=clock,
        )

    def remaining_seconds(self) -> float:
        return max(0.0, self.expires_at - self._clock())

    def remaining_ms(self) -> int:
        return max(0, int(self.remaining_seconds() * 1000))

    def elapsed_ms(self) -> int:
        return max(0, round((self._clock() - self.started_at) * 1000))

    def expired(self) -> bool:
        return self.remaining_seconds() <= 0.0


def _validator_budget(validator):
    # Keep the optional package boundary and normal no-Validator shutdown.
    budget = getattr(validator, "close_budget_seconds", None)
    if type(budget) in (float, int) and math.isfinite(budget) and 0 < budget <= 60:
        return float(budget)
    return None


def application_shutdown_deadline(validator, *, clock=time.monotonic):
    budget = _validator_budget(validator)
    seconds = DEFAULT_SHUTDOWN_TIMEOUT_SECONDS
    if budget is not None:
        seconds = max(seconds, budget + VALIDATOR_SHUTDOWN_RESERVE_SECONDS)
    return ShutdownDeadline.after(seconds, clock=clock)


def validator_shutdown_deadline(validator, deadline):
    budget = _validator_budget(validator)
    if budget is None:
        expires = min(deadline.expires_at, deadline.started_at + 5.0)
    else:
        expires = min(deadline.started_at + budget,
                      max(deadline.started_at, deadline.expires_at - VALIDATOR_SHUTDOWN_RESERVE_SECONDS))
    return ShutdownDeadline(deadline.started_at, expires, deadline._clock)


def close_validator(validator, deadline, *, timeout=None):
    close_deadline = validator_shutdown_deadline(validator, deadline)
    remaining = close_deadline.remaining_seconds()
    wait = remaining if timeout is None else min(remaining, max(0.0, timeout))
    if _validator_budget(validator) is not None:
        return validator.close(timeout=wait, deadline=close_deadline.expires_at)
    return validator.close(timeout=wait)


@dataclass(frozen=True)
class ShutdownReport:
    """The complete, serialisable outcome of application teardown."""

    errors: tuple[tuple[str, str], ...] = ()
    timed_out_resources: tuple[str, ...] = ()
    elapsed_ms: int = 0

    @property
    def completed(self) -> bool:
        return not self.errors and not self.timed_out_resources
