from __future__ import annotations

import src  # noqa: F401  -- path bootstrap, as in the rest of the suite

import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from infra.hook_loader import (
    HookDllAccessError,
    HookExportNotFoundError,
    HookLoadError,
    HookLoadResult,
    HookProcessNotReadyError,
    HookStaleDllError,
    NativeHookLoader,
)


_MISSING = object()


def restore_sys_attr(name: str, value: object) -> None:
    if value is _MISSING:
        delattr(sys, name)
    else:
        setattr(sys, name, value)


class FakeNativeHookLoader(NativeHookLoader):
    def __init__(
        self,
        *,
        dll_path: Path,
        pid: int | None = 1234,
        uninitialize_status: int = 0,
        readiness_error: str | None = None,
        remote_hook_loaded: bool = False,
        initialize_status: int = 0,
        hook_settings_status: int = 0x105,
        restart_run_results: list[int] | None = None,
        pause_results: list[int] | None = None,
    ) -> None:
        self.process_name = "Megabonk.exe"
        self.dll_path = dll_path
        self._injected_pids: set[int] = set()
        self._operation_lock = threading.RLock()
        self._closed = False
        self.pid = pid
        self.uninitialize_status = uninitialize_status
        self.readiness_error = readiness_error
        self.remote_hook_loaded = remote_hook_loaded
        self.initialize_status = initialize_status
        self.hook_settings_status = hook_settings_status
        self.restart_run_results = (
            list(restart_run_results) if restart_run_results is not None else None
        )
        self.pause_results = list(pause_results) if pause_results is not None else None
        self.injected: list[int] = []
        self.remote_exports: list[tuple[int, bytes, int]] = []

    def _find_process_id(self) -> int | None:
        return self.pid

    def _inject_into_pid(self, pid: int) -> None:
        self.injected.append(pid)
        self.remote_hook_loaded = True

    def _ensure_ready_for_injection(self, pid: int) -> None:
        if self.readiness_error is not None:
            raise HookProcessNotReadyError(self.readiness_error)

    def _is_hook_module_loaded(self, pid: int) -> bool:
        del pid
        return self.remote_hook_loaded

    def _invoke_export_in_pid(self, pid: int, export_name: bytes, parameter: int) -> int:
        self.remote_exports.append((pid, export_name, parameter))
        if export_name == b"Initialize":
            return self.initialize_status
        if export_name == b"Uninitialize":
            return self.uninitialize_status
        if export_name == b"GetHookSettings":
            return self.hook_settings_status
        if export_name == b"RequestRestartRun" and self.restart_run_results is not None:
            if len(self.restart_run_results) > 1:
                return self.restart_run_results.pop(0)
            return self.restart_run_results[0]
        if export_name == b"RequestPause" and self.pause_results is not None:
            if len(self.pause_results) > 1:
                return self.pause_results.pop(0)
            return self.pause_results[0]
        return 0


class FailingNativeHookLoader(FakeNativeHookLoader):
    def _inject_into_pid(self, pid: int) -> None:
        del pid
        raise HookLoadError("boom")


class NativeHookLoaderTests(unittest.TestCase):
    def setUp(self) -> None:
        from types import SimpleNamespace

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        context = SimpleNamespace(data_dir=Path(temporary.name), mode="source", recommended_dir=None)
        patcher = patch("infra.data_storage.storage_context", return_value=context)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_partial_module_enumeration_is_treated_as_transient_startup(self) -> None:
        class _ModuleEnumerationLoader(NativeHookLoader):
            def __init__(self) -> None:
                self._psapi = SimpleNamespace(
                    EnumProcessModulesEx=lambda *_args: False,
                )

        loader = _ModuleEnumerationLoader()

        with patch("infra.hook_loader.ctypes.get_last_error", return_value=299):
            with self.assertRaisesRegex(HookProcessNotReadyError, "module list"):
                loader._find_remote_module_base(123, "BonkHook.dll")

    def test_remote_hook_operation_times_out_instead_of_waiting_forever(self) -> None:
        wait_timeouts: list[int] = []
        closed_handles: list[int] = []
        # A subclass rather than `object.__new__(NativeHookLoader)`, which is
        # what this test used on `main`. `test_componentization_inventory.py`
        # counts every `object.__new__` double and requires them confined to one
        # module and aimed at the app class; a loader double aimed at neither
        # trips three of its assertions. `_create_remote_thread` reads only
        # `_kernel32`, so a constructor supplying exactly that is a stricter
        # double anyway.
        class _KernelOnlyLoader(NativeHookLoader):
            def __init__(self, kernel32) -> None:
                self._kernel32 = kernel32

        loader = _KernelOnlyLoader(
            SimpleNamespace(
                CreateRemoteThread=lambda *_args: 456,
                WaitForSingleObject=lambda _thread, timeout: (
                    wait_timeouts.append(timeout) or NativeHookLoader.WAIT_TIMEOUT
                ),
                CloseHandle=lambda handle: closed_handles.append(handle),
            )
        )

        with self.assertRaisesRegex(HookLoadError, "Timed out"):
            loader._create_remote_thread(123, 0xABC, 0)

        self.assertEqual(wait_timeouts, [NativeHookLoader.REMOTE_THREAD_TIMEOUT_MS])
        self.assertEqual(closed_handles, [456])

    def test_export_call_refuses_a_different_loaded_helper_build(self) -> None:
        closed_handles: list[int] = []

        class _PathCheckingLoader(NativeHookLoader):
            def __init__(self, dll_path: Path, remote_path: Path) -> None:
                self.dll_path = dll_path
                self.remote_path = remote_path
                self._kernel32 = SimpleNamespace(
                    CloseHandle=lambda handle: closed_handles.append(handle),
                )

            def _open_process(self, _pid: int) -> int:
                return 456

            def _find_remote_module(self, _process: int, _module_name: str):
                return 0x1000, self.remote_path

        loader = _PathCheckingLoader(
            Path("C:/BonkScanner/runtime/BonkHook.dll"),
            Path("C:/BonkScanner/old-build/BonkHook.dll"),
        )

        with self.assertRaisesRegex(HookLoadError, "different BonkHook.dll"):
            loader._invoke_export_in_pid(1234, b"Initialize", 0)

        self.assertEqual(closed_handles, [456])

    def test_get_hook_settings_uses_single_batched_export(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            dll_path = Path(temp_dir) / "BonkHook.dll"
            dll_path.write_bytes(b"placeholder")
            loader = FakeNativeHookLoader(dll_path=dll_path, hook_settings_status=0x105)

            settings = loader.get_hook_settings()

        self.assertEqual(settings, (True, False, True))
        self.assertEqual(
            [export for _, export, _ in loader.remote_exports],
            [b"GetHookSettings"],
        )

    def test_get_hook_settings_only_falls_back_when_export_is_missing(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            dll_path = Path(temp_dir) / "BonkHook.dll"
            dll_path.write_bytes(b"placeholder")
            loader = FakeNativeHookLoader(dll_path=dll_path, hook_settings_status=120)

            with self.assertRaisesRegex(HookLoadError, "status 120"):
                loader.get_hook_settings()

        self.assertEqual(
            [export for _, export, _ in loader.remote_exports],
            [b"GetHookSettings"],
        )

    def test_get_hook_settings_supports_a_legacy_dll_without_batch_export(self) -> None:
        class LegacyLoader(FakeNativeHookLoader):
            def _invoke_export_in_pid(self, pid: int, export_name: bytes, parameter: int) -> int:
                self.remote_exports.append((pid, export_name, parameter))
                if export_name == b"GetHookSettings":
                    raise HookExportNotFoundError("missing")
                return {
                    b"GetSkipChestAnimation": 1,
                    b"GetAutoSelectUpgrades": 2,
                    b"GetParticlesOpacity": 1,
                }.get(export_name, 0)

        with tempfile.TemporaryDirectory() as temp_dir:
            dll_path = Path(temp_dir) / "BonkHook.dll"
            dll_path.write_bytes(b"placeholder")
            loader = LegacyLoader(dll_path=dll_path)

            settings = loader.get_hook_settings()

        self.assertEqual(settings, (True, False, True))
        self.assertEqual(
            [export for _, export, _ in loader.remote_exports],
            [
                b"GetHookSettings",
                b"GetSkipChestAnimation",
                b"GetAutoSelectUpgrades",
                b"GetParticlesOpacity",
            ],
        )

    def test_resolve_default_dll_path_uses_base_path(self) -> None:
        base = Path("C:/BonkScanner")

        with self.assertRaisesRegex(HookDllAccessError, "bundled native helper DLL is missing"):
            NativeHookLoader.resolve_dll_path(base_path=base)

    def test_source_build_uses_a_runtime_copy_instead_of_locking_publish_output(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source_root = root / "source"
            source_dll = source_root / NativeHookLoader.DEFAULT_RELATIVE_DLL
            source_dll.parent.mkdir(parents=True)
            source_dll.write_bytes(b"source hook")
            cache_dir = root / "runtime-cache"

            with patch.object(NativeHookLoader, "_persistent_hook_cache_dir", return_value=cache_dir):
                path = NativeHookLoader.resolve_dll_path(base_path=source_root)

            self.assertEqual(path, cache_dir / "BonkScanner.GameIntegration.dll")
            self.assertEqual(path.read_bytes(), b"source hook")
            self.assertNotEqual(path, source_dll)

    def test_unwritable_runtime_cache_is_reported_as_hook_access_error(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            source_dll = Path(temp_dir) / "BonkHook.dll"
            source_dll.write_bytes(b"source hook")
            cache_dir = Path(temp_dir) / "blocked-cache"

            with (
                patch.object(
                    NativeHookLoader,
                    "_persistent_hook_cache_dir",
                    return_value=cache_dir,
                ),
                patch.object(
                    Path,
                    "mkdir",
                    side_effect=PermissionError("access denied"),
                ),
            ):
                with self.assertRaisesRegex(
                    HookDllAccessError,
                    "Could not create the native helper runtime directory",
                ):
                    NativeHookLoader._resolve_persistent_bundled_dll(source_dll)

    def test_locked_old_runtime_copy_is_never_used_for_a_new_build(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source_dll = root / "bundle" / "BonkHook.dll"
            target_dll = root / "cache" / "BonkHook.dll"
            source_dll.parent.mkdir()
            target_dll.parent.mkdir()
            source_dll.write_bytes(b"new hook")
            target_dll.write_bytes(b"old hook")

            with patch.object(Path, "replace", side_effect=PermissionError("in use")):
                with self.assertRaisesRegex(HookStaleDllError, "restart MegaBonk"):
                    NativeHookLoader._sync_persistent_dll_copy(source_dll, target_dll)

            self.assertEqual(target_dll.read_bytes(), b"old hook")
            self.assertFalse((target_dll.parent / "BonkHook.dll.tmp").exists())

    def test_resolve_default_dll_path_uses_meipass_when_frozen(self) -> None:
        old_frozen = getattr(sys, "frozen", _MISSING)
        old_meipass = getattr(sys, "_MEIPASS", _MISSING)
        old_executable = sys.executable

        with tempfile.TemporaryDirectory() as temp_dir:
            bundle_root = Path(temp_dir) / "bundle"
            bundled_dll = bundle_root / NativeHookLoader.DEFAULT_RELATIVE_DLL
            bundled_dll.parent.mkdir(parents=True, exist_ok=True)
            bundled_dll.write_bytes(b"bundled hook")
            executable_dir = Path(temp_dir) / "installed-app"
            try:
                sys.frozen = True
                sys._MEIPASS = str(bundle_root)
                sys.executable = str(executable_dir / "BonkScanner.exe")

                cache_dir = Path(temp_dir) / "profile" / "game_integration"
                with patch.object(NativeHookLoader, "_persistent_hook_cache_dir", return_value=cache_dir):
                    path = NativeHookLoader.resolve_dll_path(base_path=Path("C:/BonkScanner"))

                expected = cache_dir / "BonkScanner.GameIntegration.dll"
                self.assertEqual(path, expected)
                self.assertTrue(path.exists())
                self.assertEqual(path.read_bytes(), b"bundled hook")
            finally:
                sys.executable = old_executable
                restore_sys_attr("frozen", old_frozen)
                restore_sys_attr("_MEIPASS", old_meipass)

    def test_resolve_explicit_dll_path_overrides_meipass(self) -> None:
        old_frozen = getattr(sys, "frozen", _MISSING)
        old_meipass = getattr(sys, "_MEIPASS", _MISSING)

        with tempfile.TemporaryDirectory() as temp_dir:
            explicit_path = Path(temp_dir) / "custom" / "BonkHook.dll"
            try:
                sys.frozen = True
                sys._MEIPASS = str(Path(temp_dir) / "bundle")

                path = NativeHookLoader.resolve_dll_path(dll_path=explicit_path, base_path=Path("C:/BonkScanner"))

                self.assertEqual(path, explicit_path.resolve())
            finally:
                restore_sys_attr("frozen", old_frozen)
                restore_sys_attr("_MEIPASS", old_meipass)

    def test_removed_folder_requires_explicit_restore(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            bundle = root / "bundle"
            component = bundle / NativeHookLoader.DEFAULT_RELATIVE_DLL
            component.parent.mkdir(parents=True)
            component.write_bytes(b"trusted component")
            folder = root / "profile" / "game_integration"
            with patch.object(NativeHookLoader, "_persistent_hook_cache_dir", return_value=folder):
                target = NativeHookLoader.resolve_dll_path(base_path=bundle)
                target.unlink()
                folder.rmdir()
                with self.assertRaises(HookDllAccessError):
                    NativeHookLoader.resolve_dll_path(base_path=bundle)
                self.assertFalse(folder.exists())
                self.assertEqual(NativeHookLoader.restore_component(base_path=bundle), target)
                self.assertEqual(target.read_bytes(), b"trusted component")

    def test_restore_respects_profile_write_block(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            component = root / NativeHookLoader.DEFAULT_RELATIVE_DLL
            component.parent.mkdir(parents=True)
            component.write_bytes(b"trusted component")
            folder = root / "profile" / "game_integration"
            with patch.object(NativeHookLoader, "_persistent_hook_cache_dir", return_value=folder), patch(
                "infra.data_storage.require_profile_write", side_effect=PermissionError("read-only")
            ):
                with self.assertRaises(HookDllAccessError):
                    NativeHookLoader.restore_component(base_path=root)
            self.assertFalse(folder.exists())

    def test_component_directory_follows_profile_selection(self) -> None:
        from types import SimpleNamespace

        legacy = Path("legacy")
        recommended = Path("recommended")
        selected = Path("selected")
        with patch("infra.data_storage.storage_context", return_value=SimpleNamespace(
            mode="legacy", data_dir=legacy, recommended_dir=recommended
        )):
            self.assertEqual(NativeHookLoader._persistent_hook_cache_dir(), recommended / "game_integration")
        with patch("infra.data_storage.storage_context", return_value=SimpleNamespace(
            mode="local", data_dir=selected, recommended_dir=recommended
        )):
            self.assertEqual(NativeHookLoader._persistent_hook_cache_dir(), selected / "game_integration")

    def test_file_digest_raises_hook_dll_access_error_for_missing_file(self) -> None:
        missing_path = Path("C:/definitely-missing/BonkHook.dll")

        with self.assertRaises(HookDllAccessError):
            NativeHookLoader._file_digest(missing_path)

    def test_inject_once_skips_pid_that_was_already_injected(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            dll_path = Path(temp_dir) / "BonkHook.dll"
            dll_path.write_bytes(b"placeholder")
            loader = FakeNativeHookLoader(dll_path=dll_path)

            first = loader.inject_once()
            second = loader.inject_once()

        self.assertEqual(first, HookLoadResult(pid=1234, dll_path=dll_path, initialized=True))
        self.assertTrue(second.skipped)
        self.assertEqual(loader.injected, [1234])

    def test_inject_once_repairs_a_cached_pid_when_the_module_disappeared(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            dll_path = Path(temp_dir) / "BonkHook.dll"
            dll_path.write_bytes(b"placeholder")
            loader = FakeNativeHookLoader(dll_path=dll_path, remote_hook_loaded=False)
            loader._injected_pids.add(1234)

            result = loader.inject_once()

        self.assertFalse(result.skipped)
        self.assertEqual(loader.injected, [1234])
        self.assertEqual(loader._injected_pids, {1234})

    def test_try_inject_once_logs_winapi_failure(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            dll_path = Path(temp_dir) / "BonkHook.dll"
            dll_path.write_bytes(b"placeholder")
            loader = FailingNativeHookLoader(dll_path=dll_path)
            messages: list[str] = []

            result = loader.try_inject_once(messages.append)

        self.assertIsNone(result)
        self.assertEqual(messages, ["boom"])

    def test_inject_once_raises_not_ready_without_injecting(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            dll_path = Path(temp_dir) / "BonkHook.dll"
            dll_path.write_bytes(b"placeholder")
            loader = FakeNativeHookLoader(dll_path=dll_path, readiness_error="runtime not ready")

            with self.assertRaisesRegex(HookProcessNotReadyError, "runtime not ready"):
                loader.inject_once()

        self.assertEqual(loader.injected, [])
        self.assertEqual(loader._injected_pids, set())

    def test_missing_component_is_not_recreated_during_session(self) -> None:
        old_frozen = getattr(sys, "frozen", _MISSING)
        old_meipass = getattr(sys, "_MEIPASS", _MISSING)
        old_executable = sys.executable

        with tempfile.TemporaryDirectory() as temp_dir:
            bundle_root = Path(temp_dir) / "bundle"
            bundled_dll = bundle_root / NativeHookLoader.DEFAULT_RELATIVE_DLL
            bundled_dll.parent.mkdir(parents=True, exist_ok=True)
            bundled_dll.write_bytes(b"bundled hook")
            executable_dir = Path(temp_dir) / "installed-app"
            try:
                sys.frozen = True
                sys._MEIPASS = str(bundle_root)
                sys.executable = str(executable_dir / "BonkScanner.exe")
                cache_patch = patch.object(NativeHookLoader, "_persistent_hook_cache_dir", return_value=Path(temp_dir) / "profile" / "game_integration")
                cache_patch.start()
                self.addCleanup(cache_patch.stop)
                cached_dll = NativeHookLoader.resolve_dll_path()
                cached_dll.unlink()
                loader = FakeNativeHookLoader(dll_path=cached_dll)

                with self.assertRaises(HookDllAccessError):
                    loader.inject_once()
                self.assertFalse(cached_dll.exists())
                self.assertEqual(loader.injected, [])
                # A new scanner instance sees the existing directory. It
                # must not interpret a missing file as a first installation.
                with patch.object(NativeHookLoader, "_sync_persistent_dll_copy") as copy:
                    for _ in range(2):
                        with self.assertRaises(HookDllAccessError) as error:
                            NativeHookLoader.resolve_dll_path()
                        self.assertIn(str(cached_dll), str(error.exception))
                    copy.assert_not_called()
                self.assertFalse(cached_dll.exists())
            finally:
                sys.executable = old_executable
                restore_sys_attr("frozen", old_frozen)
                restore_sys_attr("_MEIPASS", old_meipass)

    def test_inject_once_reuses_remote_hook_module_before_signature_check(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            dll_path = Path(temp_dir) / "BonkHook.dll"
            dll_path.write_bytes(b"placeholder")
            loader = FakeNativeHookLoader(
                dll_path=dll_path,
                readiness_error="AlwaysManager.Update bytes do not match the expected signature",
                remote_hook_loaded=True,
            )

            result = loader.inject_once()

        self.assertTrue(result.skipped)
        self.assertEqual(loader.injected, [])
        self.assertEqual(loader.remote_exports, [(1234, b"Initialize", 0)])
        self.assertEqual(loader._injected_pids, {1234})

    def test_request_restart_run_reuses_remote_hook_module_and_signals_export(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            dll_path = Path(temp_dir) / "BonkHook.dll"
            dll_path.write_bytes(b"placeholder")
            loader = FakeNativeHookLoader(
                dll_path=dll_path,
                readiness_error="AlwaysManager.Update bytes do not match the expected signature",
                remote_hook_loaded=True,
            )

            result = loader.request_restart_run()

        self.assertTrue(result.skipped)
        self.assertEqual(loader.injected, [])
        self.assertEqual(
            loader.remote_exports,
            [
                (1234, b"Initialize", 0),
                (1234, b"RequestRestartRun", 0),
            ],
        )

    def test_request_restart_run_reinitializes_an_uninstalled_loaded_hook(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            dll_path = Path(temp_dir) / "BonkHook.dll"
            dll_path.write_bytes(b"placeholder")
            loader = FakeNativeHookLoader(
                dll_path=dll_path,
                remote_hook_loaded=True,
                restart_run_results=[100, 0],
            )
            loader._injected_pids.add(1234)

            result = loader.request_restart_run()

        self.assertTrue(result.skipped)
        self.assertEqual(
            loader.remote_exports,
            [
                (1234, b"RequestRestartRun", 0),
                (1234, b"Initialize", 0),
                (1234, b"RequestRestartRun", 0),
            ],
        )
        self.assertEqual(loader._injected_pids, {1234})

    def test_existing_remote_hook_module_reports_transient_initialize_status(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            dll_path = Path(temp_dir) / "BonkHook.dll"
            dll_path.write_bytes(b"placeholder")
            loader = FakeNativeHookLoader(
                dll_path=dll_path,
                remote_hook_loaded=True,
                initialize_status=12,
            )

            with self.assertRaisesRegex(HookProcessNotReadyError, "runtime is not ready"):
                loader.inject_once()

        self.assertEqual(loader.injected, [])
        self.assertEqual(loader._injected_pids, set())

    def test_request_restart_run_injects_and_signals_remote_export(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            dll_path = Path(temp_dir) / "BonkHook.dll"
            dll_path.write_bytes(b"placeholder")
            loader = FakeNativeHookLoader(dll_path=dll_path)

            result = loader.request_restart_run()

        self.assertEqual(result, HookLoadResult(pid=1234, dll_path=dll_path, initialized=True))
        self.assertEqual(loader.injected, [1234])
        self.assertEqual(loader.remote_exports, [(1234, b"RequestRestartRun", 0)])

    def test_request_restart_run_reuses_existing_injection(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            dll_path = Path(temp_dir) / "BonkHook.dll"
            dll_path.write_bytes(b"placeholder")
            loader = FakeNativeHookLoader(dll_path=dll_path)

            loader.inject_once()
            result = loader.request_restart_run()

        self.assertTrue(result.skipped)
        self.assertEqual(loader.injected, [1234])
        self.assertEqual(loader.remote_exports, [(1234, b"RequestRestartRun", 0)])

    def test_request_pause_uses_native_export_and_reports_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            dll_path = Path(temp_dir) / "BonkHook.dll"
            dll_path.write_bytes(b"placeholder")
            loader = FakeNativeHookLoader(dll_path=dll_path)
            self.assertEqual(loader.request_pause().pid, 1234)
            self.assertEqual(loader.remote_exports, [(1234, b"RequestPause", 0)])

            rejected = FakeNativeHookLoader(dll_path=dll_path, pause_results=[132])
            with self.assertRaisesRegex(HookLoadError, "game did not enter pause mode"):
                rejected.request_pause()

    def test_request_pause_repairs_loaded_but_uninitialized_hook(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            dll_path = Path(temp_dir) / "BonkHook.dll"
            dll_path.write_bytes(b"placeholder")
            loader = FakeNativeHookLoader(
                dll_path=dll_path,
                remote_hook_loaded=True,
                pause_results=[100, 0],
            )
            self.assertEqual(loader.request_pause().pid, 1234)
            self.assertEqual(
                loader.remote_exports,
                [
                    (1234, b"Initialize", 0),
                    (1234, b"RequestPause", 0),
                    (1234, b"Initialize", 0),
                    (1234, b"RequestPause", 0),
                ],
            )

    def test_request_pause_explains_missing_export_in_old_loaded_hook(self) -> None:
        class OldHookLoader(FakeNativeHookLoader):
            def _invoke_export_in_pid(self, pid: int, export_name: bytes, parameter: int) -> int:
                if export_name == b"RequestPause":
                    raise HookExportNotFoundError("Win32 error: 127")
                return super()._invoke_export_in_pid(pid, export_name, parameter)

        with tempfile.TemporaryDirectory() as temp_dir:
            dll_path = Path(temp_dir) / "BonkHook.dll"
            dll_path.write_bytes(b"placeholder")
            loader = OldHookLoader(dll_path=dll_path)
            with self.assertRaisesRegex(HookStaleDllError, "restart MegaBonk"):
                loader.request_pause()

    def test_uninitialize_invokes_remote_export_and_clears_injected_pid(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            dll_path = Path(temp_dir) / "BonkHook.dll"
            dll_path.write_bytes(b"placeholder")
            loader = FakeNativeHookLoader(dll_path=dll_path)
            loader.inject_once()

            result = loader.uninitialize()

            with self.assertRaisesRegex(HookLoadError, "already disconnected"):
                loader.inject_once()

        self.assertEqual(result, HookLoadResult(pid=1234, dll_path=dll_path, initialized=False))
        self.assertEqual(loader.remote_exports, [(1234, b"Uninitialize", 0)])
        self.assertTrue(loader.remote_hook_loaded)
        self.assertEqual(loader._injected_pids, set())

    def test_uninitialize_raises_for_remote_error_status(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            dll_path = Path(temp_dir) / "BonkHook.dll"
            dll_path.write_bytes(b"placeholder")
            loader = FakeNativeHookLoader(dll_path=dll_path, uninitialize_status=17)
            loader.inject_once()

            with self.assertRaisesRegex(HookLoadError, "status 17"):
                loader.uninitialize()


if __name__ == "__main__":
    unittest.main()
