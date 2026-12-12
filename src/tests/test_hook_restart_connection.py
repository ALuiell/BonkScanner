from __future__ import annotations

import src  # noqa: F401 -- path bootstrap

import ctypes
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from infra.hook_loader import (
    HookDllAccessError,
    HookLoadError,
    HookProcessNotFoundError,
    HookProcessNotReadyError,
    MEMORY_BASIC_INFORMATION,
    NativeHookLoader,
    _RestartConnection,
)
from src.tests.test_hook_loader import FakeNativeHookLoader


class ConnectedLoader(FakeNativeHookLoader):
    """Exercise the real export resolver/cache with simulated Windows handles."""

    def __init__(self, dll_path: Path) -> None:
        super().__init__(dll_path=dll_path)
        self._restart_connection = None
        self.remote_path = dll_path
        self.remote_module = 0x200000
        self.local_module = 0x100000
        self.region_allocation_base = self.remote_module
        self.region_protect = self.PAGE_EXECUTE_READ
        self.region_type = self.MEM_IMAGE
        self.region_state = self.MEM_COMMIT
        self.opened: list[int] = []
        self.closed: list[int] = []
        self.dead_handles: set[int] = set()
        self.local_loads: list[str] = []
        self.local_frees: list[int] = []
        self.module_lookups = 0
        self.requests: list[tuple[int, int, int]] = []
        self.command_results: list[int | Exception] = []
        self._kernel32 = SimpleNamespace(
            CloseHandle=lambda handle: self.closed.append(handle),
            LoadLibraryW=self._load_library,
            FreeLibrary=lambda module: self.local_frees.append(module),
            GetProcAddress=lambda module, name: module + {
                b"Initialize": 0x100,
                b"RequestRestartRun": 0x200,
                b"Uninitialize": 0x300,
            }[name],
            VirtualQueryEx=self._query_region,
        )
        self._psapi = SimpleNamespace(GetModuleFileNameExW=self._module_path)

    def _load_library(self, path: str) -> int:
        self.local_loads.append(path)
        return self.local_module

    def _open_process(self, _pid: int) -> int:
        handle = 100 + len(self.opened)
        self.opened.append(handle)
        return handle

    def _is_process_active(self, process: int) -> bool:
        return process not in self.dead_handles

    def _find_remote_module(self, _process: int, _name: str):
        self.module_lookups += 1
        if self.remote_hook_loaded:
            return self.remote_module, self.remote_path
        return None

    def _module_path(self, _process, module, buffer, _capacity) -> int:
        if not self.remote_hook_loaded or module != self.remote_module:
            return 0
        buffer.value = str(self.remote_path)
        return len(buffer.value)

    def _query_region(self, _process, _address, info_pointer, size) -> int:
        info = ctypes.cast(
            info_pointer, ctypes.POINTER(MEMORY_BASIC_INFORMATION),
        ).contents
        info.AllocationBase = self.region_allocation_base
        info.Type = self.region_type
        info.State = self.region_state
        info.Protect = self.region_protect
        return size

    def _create_remote_thread(self, process, address, parameter) -> int:
        self.requests.append((process, address, parameter))
        result = self.command_results.pop(0) if self.command_results else 0
        if isinstance(result, Exception):
            raise result
        return result

    def _invoke_export_in_pid(self, pid, export_name, parameter) -> int:
        self.remote_exports.append((pid, export_name, parameter))
        return NativeHookLoader._invoke_export_in_pid(self, pid, export_name, parameter)


class RestartConnectionTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        dll_path = Path(directory.name) / "BonkHook.dll"
        dll_path.write_bytes(b"test helper")
        self.loader = ConnectedLoader(dll_path)
        self.addCleanup(self.loader._clear_restart_connection)

    def test_cached_restart_stops_if_component_disappears(self) -> None:
        loader = self.loader
        loader.request_restart_run()
        requests = list(loader.requests)
        loader.dll_path.unlink()
        with self.assertRaises(HookDllAccessError):
            loader.request_restart_run()
        self.assertEqual(loader.requests, requests)
        self.assertFalse(loader.dll_path.exists())

    def test_connected_restarts_skip_discovery_resolution_and_reopening(self) -> None:
        loader = self.loader
        with (
            patch.object(loader, "_find_process_id", wraps=loader._find_process_id) as find,
            patch.object(loader, "_is_hook_module_loaded", wraps=loader._is_hook_module_loaded) as modules,
        ):
            loader.request_restart_run()
            for _ in range(5):
                result = loader.request_restart_run()
                self.assertTrue(result.skipped)
            self.assertEqual(find.call_count, 1)
            self.assertEqual(modules.call_count, 1)

        self.assertEqual(loader.module_lookups, 1)
        self.assertEqual(len(loader.opened), 1)
        self.assertEqual(len(loader.local_loads), 1)
        self.assertEqual(loader.local_frees, [])
        self.assertEqual(loader.closed, [])
        self.assertEqual(loader.requests, [(100, 0x200200, 0)] * 6)

    def test_game_exit_discards_old_handle_even_when_pid_is_reused(self) -> None:
        loader = self.loader
        loader.request_restart_run()
        loader.dead_handles.add(100)
        # A process handle identifies a lifetime; the numeric PID stays 1234.
        result = loader.request_restart_run()
        self.assertEqual(result.pid, 1234)
        self.assertEqual(loader.closed.count(100), 1)
        self.assertEqual(loader._restart_connection.process, 102)
        self.assertEqual(loader.requests[-1], (102, 0x200200, 0))


    def test_stale_scanner_pid_does_not_dispatch_into_a_new_process(self) -> None:
        loader = self.loader
        loader.request_restart_run(expected_pid=1234)
        loader.dead_handles.add(100)
        loader.pid = 5678

        with self.assertRaises(HookProcessNotReadyError):
            loader.request_restart_run(expected_pid=1234)

        self.assertIsNone(loader._restart_connection)
        self.assertEqual(len(loader.requests), 1)
        self.assertEqual(loader.injected, [1234])

    def test_game_exit_without_replacement_reports_not_found_and_releases_cache(self) -> None:
        loader = self.loader
        loader.request_restart_run()
        loader.dead_handles.add(100)
        loader.pid = None
        with self.assertRaises(HookProcessNotFoundError):
            loader.request_restart_run()
        self.assertIsNone(loader._restart_connection)
        self.assertEqual(loader.closed, [100])
        self.assertEqual(loader.local_frees, [loader.local_module])
        self.assertEqual(len(loader.requests), 1)

    def test_relaunched_game_connects_to_the_new_pid(self) -> None:
        loader = self.loader
        loader.request_restart_run()
        loader.dead_handles.add(100)
        loader.pid = 5678
        result = loader.request_restart_run()
        self.assertEqual(result.pid, 5678)
        self.assertEqual(loader._injected_pids, {5678})
        self.assertEqual(loader._restart_connection.pid, 5678)
        self.assertEqual(loader.closed.count(100), 1)

    def test_unloaded_dll_is_reinjected_and_resolved_at_its_new_address(self) -> None:
        loader = self.loader
        loader.request_restart_run()
        loader.remote_hook_loaded = False
        loader.remote_module = 0x300000
        loader.region_allocation_base = loader.remote_module
        loader.request_restart_run()
        loader.request_restart_run()
        self.assertEqual(loader.injected, [1234, 1234])
        self.assertEqual(loader.requests[-1][1], 0x300200)
        self.assertEqual(loader.closed, [100])

    def test_cached_address_cannot_call_a_different_helper_build(self) -> None:
        loader = self.loader
        loader.request_restart_run()
        loader.remote_path = loader.dll_path.parent / "old-build" / "BonkHook.dll"
        with self.assertRaisesRegex(HookLoadError, "different BonkHook.dll"):
            loader.request_restart_run()
        self.assertIsNone(loader._restart_connection)
        self.assertEqual(len(loader.requests), 1)
        self.assertEqual(loader.closed, [100, 101])

    def test_cached_export_requires_executable_memory_in_the_same_image(self) -> None:
        loader = self.loader
        loader.request_restart_run()
        connection = loader._restart_connection
        for attribute, bad_value in (
            ("region_allocation_base", 0x400000),
            ("region_type", 0x20000),
            ("region_state", 0),
            ("region_protect", loader.PAGE_READWRITE),
            ("region_protect", loader.PAGE_EXECUTE_READ | loader.PAGE_GUARD),
        ):
            with self.subTest(attribute=attribute, value=bad_value):
                old_value = getattr(loader, attribute)
                setattr(loader, attribute, bad_value)
                try:
                    self.assertFalse(loader._restart_connection_is_valid(connection))
                finally:
                    setattr(loader, attribute, old_value)

    def test_uninitialized_cached_hook_is_repaired_before_retrying(self) -> None:
        loader = self.loader
        loader.request_restart_run()
        loader.command_results = [100, 0, 0]
        loader.request_restart_run()
        self.assertEqual(
            [export for _, export, _ in loader.remote_exports],
            [b"RequestRestartRun", b"Initialize", b"RequestRestartRun"],
        )
        self.assertEqual(len(loader.requests), 4)
        self.assertIsNotNone(loader._restart_connection)
        # The repaired connection also uses the fast path.
        loader.request_restart_run()
        self.assertEqual(loader.module_lookups, 3)

    def test_ambiguous_failure_never_automatically_sends_a_second_restart(self) -> None:
        loader = self.loader
        loader.request_restart_run()
        loader.command_results = [HookLoadError("Timed out waiting")]
        with self.assertRaisesRegex(HookLoadError, "Timed out"):
            loader.request_restart_run()
        self.assertEqual(len(loader.requests), 2)
        self.assertIsNone(loader._restart_connection)
        self.assertEqual(loader.closed, [100])
        # An explicit subsequent request can discover and repair the connection.
        loader.request_restart_run()
        self.assertIsNotNone(loader._restart_connection)

    def test_unexpected_status_invalidates_cache_without_retry(self) -> None:
        loader = self.loader
        loader.request_restart_run()
        loader.command_results = [17]
        with self.assertRaisesRegex(HookLoadError, "status 17"):
            loader.request_restart_run()
        self.assertEqual(len(loader.requests), 2)
        self.assertIsNone(loader._restart_connection)

    def test_disconnect_releases_cache_and_blocks_delayed_restarts(self) -> None:
        loader = self.loader
        loader.request_restart_run()
        loader.uninitialize()
        self.assertIsNone(loader._restart_connection)
        self.assertEqual(loader.closed.count(100), 1)
        self.assertEqual(len(loader.local_loads), len(loader.local_frees))
        with self.assertRaisesRegex(HookLoadError, "already disconnected"):
            loader.request_restart_run()

    def test_failed_disconnect_still_releases_cache(self) -> None:
        loader = self.loader
        loader.request_restart_run()
        loader.pid = None
        with self.assertRaises(HookProcessNotFoundError):
            loader.uninitialize()
        self.assertIsNone(loader._restart_connection)
        self.assertEqual(loader.closed, [100])
        self.assertEqual(len(loader.local_loads), len(loader.local_frees))

    def test_rejected_cold_request_does_not_retain_handles(self) -> None:
        loader = self.loader
        loader.command_results = [17]
        with self.assertRaisesRegex(HookLoadError, "status 17"):
            loader.request_restart_run()
        self.assertIsNone(loader._restart_connection)
        self.assertEqual(loader.closed, [100])
        self.assertEqual(loader.local_frees, [loader.local_module])

    @unittest.skipUnless(os.name == "nt", "Windows memory/module APIs")
    def test_address_validation_with_real_windows_apis_in_our_own_process(self) -> None:
        # Verify the ctypes signatures and MEMORY_BASIC_INFORMATION layout
        # without injecting into a game or executing any remote command.
        class LocalLoader(NativeHookLoader):
            def __init__(self) -> None:
                self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                self._psapi = ctypes.WinDLL("psapi", use_last_error=True)
                self._configure_api()
                self._injected_pids = set()
                self._restart_connection = None

        loader = LocalLoader()
        module = loader._kernel32.LoadLibraryW("ntdll.dll")
        self.assertTrue(module)
        self.addCleanup(loader._kernel32.FreeLibrary, module)
        process = loader._open_process(os.getpid())
        self.addCleanup(loader._kernel32.CloseHandle, process)
        buffer = ctypes.create_unicode_buffer(loader.MAX_PATH)
        self.assertTrue(loader._psapi.GetModuleFileNameExW(
            process, module, buffer, loader.MAX_PATH,
        ))
        loader.dll_path = Path(buffer.value)
        export = loader._kernel32.GetProcAddress(module, b"NtClose")
        self.assertTrue(export)
        connection = _RestartConnection(
            pid=os.getpid(), process=process, remote_module=module,
            remote_export=export, local_module=module, dll_path=loader.dll_path,
        )
        self.assertTrue(loader._restart_connection_is_valid(connection))


if __name__ == "__main__":
    unittest.main()
