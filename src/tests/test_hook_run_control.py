"""`HookRunControlProvider`, the native-hook half of run control."""
from __future__ import annotations

import src  # noqa: F401  -- path bootstrap, as in the rest of the suite

import unittest

from core.run_control import RunControlError
from infra.hook_loader import HookLoadError
from infra.hook_run_control import HookRunControlProvider


class FakeHookLoader:
    def __init__(
        self,
        *,
        restart_error: Exception | None = None,
        pause_error: Exception | None = None,
    ) -> None:
        self.restart_error = restart_error
        self.pause_error = pause_error
        self.restart_calls = 0
        self.pause_calls = 0

    def request_restart_run(self) -> None:
        self.restart_calls += 1
        if self.restart_error is not None:
            raise self.restart_error

    def request_pause(self) -> None:
        self.pause_calls += 1
        if self.pause_error is not None:
            raise self.pause_error

class HookRunControlProviderTests(unittest.TestCase):
    def test_hook_provider_delegates_restart(self) -> None:
        loader = FakeHookLoader()
        provider = HookRunControlProvider(loader)

        provider.restart_run()

        self.assertEqual(loader.restart_calls, 1)

    def test_hook_provider_raises_run_control_error_for_restart_failure(self) -> None:
        provider = HookRunControlProvider(
            FakeHookLoader(restart_error=HookLoadError("boom")),
        )

        with self.assertRaisesRegex(RunControlError, "Game Integration restart failed: boom"):
            provider.restart_run()

    def test_hook_provider_delegates_pause_and_reports_failure(self) -> None:
        loader = FakeHookLoader()
        provider = HookRunControlProvider(loader)
        provider.pause_game()
        self.assertEqual(loader.pause_calls, 1)

        failed = HookRunControlProvider(FakeHookLoader(pause_error=HookLoadError("blocked")))
        with self.assertRaisesRegex(RunControlError, "Game Integration pause failed: blocked"):
            failed.pause_game()


if __name__ == "__main__":
    unittest.main()
