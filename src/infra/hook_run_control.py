from __future__ import annotations

from collections.abc import Callable

from core.run_control import RunControlError
from infra.hook_loader import HookLoadError, NativeHookLoader

__all__ = ["HookRunControlProvider"]


class HookRunControlProvider:
    """Restart the run through the native helper's main-thread dispatcher.

    Map readiness belongs to ``GameDataClient.wait_for_map_ready`` in the
    scanner loop.  Keeping a second, unused snapshot protocol here previously
    required an additional native detour without affecting production.
    """

    def __init__(
        self,
        loader: NativeHookLoader,
        *,
        expected_pid: Callable[[], int | None] | None = None,
    ) -> None:
        self.loader = loader
        self._expected_pid = expected_pid

    def _target(self) -> dict[str, int]:
        if self._expected_pid is None:
            return {}
        pid = self._expected_pid()
        if pid is None:
            raise RunControlError("The scanner is disconnected from MegaBonk.")
        return {"expected_pid": pid}

    def restart_run(self) -> None:
        try:
            self.loader.request_restart_run(**self._target())
        except (HookLoadError, OSError) as exc:
            raise RunControlError(f"Game Integration restart failed: {exc}") from exc

    def pause_game(self) -> None:
        try:
            self.loader.request_pause(**self._target())
        except (HookLoadError, OSError) as exc:
            raise RunControlError(f"Game Integration pause failed: {exc}") from exc
