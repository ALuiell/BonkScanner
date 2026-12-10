"""Minimal process bootstrap for BonkScanner.

Qt and optional dependencies are loaded only after the crash journal is active.
"""

from __future__ import annotations

import os
import sys

from infra.crash_journal import (
    install_crash_journal,
    log_runtime_event,
    mark_clean_exit,
)


_UNLOADED = object()
keyboard = _UNLOADED
MegabonkApp = _UNLOADED
_config_initialized = False


def _load_keyboard_dependency():
    global keyboard
    if keyboard is not _UNLOADED:
        return keyboard
    try:
        import keyboard as loaded_keyboard
    except ImportError:
        loaded_keyboard = None
    keyboard = loaded_keyboard
    if keyboard is not None:
        from infra.windows_keyboard import install_windows_keyboard_runtime

        install_windows_keyboard_runtime(keyboard)
    return keyboard


def _load_gui_application():
    global MegabonkApp
    if MegabonkApp is _UNLOADED:
        _initialize_configuration()
        from gui_app import MegabonkApp as loaded_app

        MegabonkApp = loaded_app
    return MegabonkApp


def _initialize_configuration() -> None:
    global _config_initialized
    if _config_initialized:
        return
    from app.config import initialize_config

    initialize_config()
    _config_initialized = True


def _terminate_process(exit_code: int) -> None:
    os._exit(int(exit_code))


def _show_startup_storage_error(message: str) -> None:
    text = f"BonkScanner could not open its data folder.\n\n{message}"
    print(f"[CRITICAL ERROR] {text}", file=sys.stderr)
    if os.name != "nt":
        return
    try:
        import ctypes

        ctypes.windll.user32.MessageBoxW(0, text, "BonkScanner", 0x10)
    except Exception:
        pass


def main() -> int:
    from infra.app_restart import launch_restart, wait_for_previous_instance
    from infra.data_storage import (
        StorageError,
        initialize_storage,
        release_storage_lock,
    )

    try:
        wait_for_previous_instance()
        initialize_storage()
    except (StorageError, OSError) as exc:
        _show_startup_storage_error(str(exc))
        return 1
    from infra.data_storage import profile_read_only_reason
    if not profile_read_only_reason():
        install_crash_journal()
    restart_requested = False
    try:
        _initialize_configuration()
        if _load_keyboard_dependency() is None:
            mark_clean_exit()
            print("[CRITICAL ERROR] Missing dependency: keyboard.")
            print("Install it with: pip install keyboard")
            return 1

        app_type = _load_gui_application()
        log_runtime_event("application.constructing")
        app = app_type(terminate_process=_terminate_process)
        event_loop_failed = False
        try:
            app.protocol("WM_DELETE_WINDOW", app.on_closing)
            log_runtime_event("application.mainloop_enter")
            app.mainloop()
        except BaseException:
            event_loop_failed = True
            raise
        finally:
            # A normal window close already runs this through ``closeEvent``.  The
            # idempotent second call also covers QApplication.quit(), event-loop
            # termination by the OS, and an exception escaping ``exec()``.
            clean_shutdown = app.on_closing()
        log_runtime_event("application.mainloop_return")
        if not event_loop_failed and clean_shutdown is not False:
            mark_clean_exit()
            restart_requested = getattr(app, "_restart_requested", False) is True
    finally:
        release_storage_lock()
    if restart_requested:
        try:
            launch_restart()
        except OSError as exc:
            _show_startup_storage_error(
                f"Automatic restart failed: {exc}\n\n"
                "Start BonkScanner manually to perform the scheduled migration."
            )
            return 1

    if clean_shutdown is False:
        from app.shutdown import FORCED_SHUTDOWN_EXIT_CODE
        return FORCED_SHUTDOWN_EXIT_CODE
    return 0


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    sys.exit(main())
