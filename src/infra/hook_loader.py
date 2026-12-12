from __future__ import annotations

import ctypes
import hashlib
import os
import shutil
import tempfile
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable


class HookLoadError(Exception):
    """Raised when the native hook cannot be injected or initialized."""


class HookProcessNotFoundError(HookLoadError):
    """Raised when the target game process is not running."""


class HookProcessNotReadyError(HookLoadError):
    """Raised when the target process exists but the game runtime is not hook-safe yet."""


class HookDllAccessError(HookLoadError):
    """Raised when the native hook DLL cannot be accessed, often due to antivirus quarantine."""


class HookStaleDllError(HookDllAccessError):
    """The game's loaded helper prevents replacing an older cached DLL."""


class HookOperationPendingError(HookLoadError):
    """The operation may still be running inside the game."""


class HookExportNotFoundError(HookLoadError):
    """Raised when an older helper DLL does not provide a requested export."""


@dataclass(frozen=True)
class HookLoadResult:
    pid: int
    dll_path: Path
    initialized: bool
    skipped: bool = False


@dataclass(frozen=True)
class _RestartConnection:
    pid: int
    process: int
    remote_module: int
    remote_export: int
    local_module: int
    dll_path: Path


class NativeHookLoader:
    DEFAULT_RELATIVE_DLL = Path(
        "native",
        "BonkHook",
        "bin",
        "Release",
        "net8.0",
        "win-x64",
        "publish",
        "BonkScanner.GameIntegration.dll",
    )

    PROCESS_CREATE_THREAD = 0x0002
    PROCESS_QUERY_INFORMATION = 0x0400
    PROCESS_VM_OPERATION = 0x0008
    PROCESS_VM_WRITE = 0x0020
    PROCESS_VM_READ = 0x0010
    PROCESS_ALL_FOR_INJECTION = (
        PROCESS_CREATE_THREAD
        | PROCESS_QUERY_INFORMATION
        | PROCESS_VM_OPERATION
        | PROCESS_VM_WRITE
        | PROCESS_VM_READ
    )

    MEM_COMMIT = 0x1000
    MEM_RESERVE = 0x2000
    MEM_RELEASE = 0x8000
    MEM_IMAGE = 0x1000000
    PAGE_NOACCESS = 0x01
    PAGE_READWRITE = 0x04
    PAGE_EXECUTE = 0x10
    PAGE_EXECUTE_READ = 0x20
    PAGE_EXECUTE_READWRITE = 0x40
    PAGE_EXECUTE_WRITECOPY = 0x80
    PAGE_GUARD = 0x100
    INFINITE = 0xFFFFFFFF
    REMOTE_THREAD_TIMEOUT_MS = 5000
    WAIT_OBJECT_0 = 0
    WAIT_TIMEOUT = 0x102
    STILL_ACTIVE = 259
    TH32CS_SNAPPROCESS = 0x00000002
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
    LIST_MODULES_ALL = 0x03
    ERROR_PARTIAL_COPY = 299
    MAX_PATH = 260
    GAME_ASSEMBLY_MODULE = "GameAssembly.dll"
    SUPPORTED_GAME_SHA256 = "4350a7ae25ba7aec35677c213fdceabbb638676bb00ab59131d7d9c37b6e3d9e"
    ALWAYS_MANAGER_UPDATE_OFFSET = 0x4F7520
    ALWAYS_MANAGER_TYPE_INFO_OFFSET = 0x2F6BAA8
    CLASS_STATIC_FIELDS_OFFSET = 0xB8
    ALWAYS_MANAGER_INSTANCE_OFFSET = 0x0
    TRANSIENT_INITIALIZE_STATUSES = frozenset({12, 13})
    HOOK_NOT_INITIALIZED_STATUS = 100
    EXECUTABLE_PROTECTIONS = frozenset(
        {
            PAGE_EXECUTE,
            PAGE_EXECUTE_READ,
            PAGE_EXECUTE_READWRITE,
            PAGE_EXECUTE_WRITECOPY,
        }
    )
    EXPECTED_ALWAYS_MANAGER_UPDATE_BYTES = bytes(
        [
            0x48,
            0x89,
            0x5C,
            0x24,
            0x08,
            0x57,
            0x48,
            0x83,
            0xEC,
            0x20,
            0x80,
            0x3D,
            0x64,
            0xB8,
            0xC7,
            0x02,
        ]
    )

    def __init__(
        self,
        process_name: str,
        *,
        dll_path: str | os.PathLike[str] | None = None,
        base_path: str | os.PathLike[str] | None = None,
    ) -> None:
        self.process_name = process_name
        self.dll_path = self.resolve_dll_path(dll_path=dll_path, base_path=base_path)
        self._injected_pids: set[int] = set()
        self._engaged_pid: int | None = None
        self._restart_connection: _RestartConnection | None = None
        self._operation_lock = threading.RLock()
        # A loader is single-lifecycle. Once disconnect begins, no delayed
        # overlay/settings reader may use this instance to inject the DLL again.
        # Re-enabling the native runtime creates a fresh loader.
        self._closed = False
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._psapi = ctypes.WinDLL("psapi", use_last_error=True)
        self._configure_api()

    @classmethod
    def resolve_dll_path(
        cls,
        *,
        dll_path: str | os.PathLike[str] | None = None,
        base_path: str | os.PathLike[str] | None = None,
    ) -> Path:
        if dll_path:
            return Path(dll_path).expanduser().resolve()

        source_dll = cls._bundled_component(base_path)
        return cls._resolve_persistent_bundled_dll(source_dll)

    @classmethod
    def _bundled_component(cls, base_path: str | os.PathLike[str] | None) -> Path:
        root = (
            Path(sys._MEIPASS)
            if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS")
            else Path(base_path or Path.cwd())
        )
        return (root / cls.DEFAULT_RELATIVE_DLL).resolve()

    @classmethod
    def restore_component(cls, *, base_path: str | os.PathLike[str] | None = None) -> Path:
        """Restore the shipped component after explicit user confirmation."""
        return cls._resolve_persistent_bundled_dll(cls._bundled_component(base_path), restore=True)

    @classmethod
    def _resolve_persistent_bundled_dll(
        cls, bundled_dll: Path, *, restore: bool = False
    ) -> Path:
        if not bundled_dll.exists():
            raise HookDllAccessError(
                cls._format_dll_access_error(
                    bundled_dll,
                    "The bundled native helper DLL is missing.",
                )
            )

        from infra import data_storage

        context = data_storage.storage_context()
        cache_root = cls._persistent_hook_cache_dir()
        target_path = cache_root / bundled_dll.name
        marker = cache_root.parent / data_storage.INTEGRATION_MARKER
        separate_lock = None
        try:
            data_storage.require_profile_write(context.data_dir)
            data_storage._reject_linked_destination(cache_root.parent, target_path)
            data_storage._reject_linked_destination(cache_root.parent, marker)
            if context.mode == "legacy":
                separate_lock = data_storage._ProcessFileLock(cache_root.parent / data_storage.DATA_LOCK_NAME)
                if not separate_lock.acquire():
                    raise PermissionError("The recommended data folder is in use.")
            else:
                data_storage.require_profile_write(target_path)
            if not target_path.is_file() and not restore and (marker.exists() or cache_root.exists()):
                raise HookDllAccessError(cls._format_dll_access_error(target_path, "Game Integration is missing from its existing folder."))
            marker.parent.mkdir(parents=True, exist_ok=True)
            if not marker.exists():
                marker.touch(exist_ok=False)
            cache_root.mkdir(parents=True, exist_ok=True)
            return cls._sync_persistent_dll_copy(bundled_dll, target_path)
        except (OSError, data_storage.StorageError) as exc:
            raise HookDllAccessError(
                cls._format_dll_access_error(
                    cache_root,
                    f"Could not create the native helper runtime directory: {exc}",
                )
            ) from exc
        finally:
            if separate_lock is not None:
                separate_lock.release()

    @staticmethod
    def _persistent_hook_cache_dir() -> Path:
        from infra.data_storage import INTEGRATION_COMPONENT, storage_context
        context = storage_context()
        root = context.recommended_dir if context.mode == "legacy" else context.data_dir
        return (root or context.data_dir) / INTEGRATION_COMPONENT.parent

    @classmethod
    def _sync_persistent_dll_copy(cls, source_path: Path, target_path: Path) -> Path:
        if cls._same_file_contents(source_path, target_path):
            return target_path

        temp_target = None
        try:
            with tempfile.NamedTemporaryFile(dir=target_path.parent, suffix=".tmp", delete=False) as temporary:
                temp_target = Path(temporary.name)
            shutil.copy2(source_path, temp_target)
            temp_target.replace(target_path)
            return target_path
        except OSError as exc:
            try:
                if temp_target is not None:
                    temp_target.unlink(missing_ok=True)
            except OSError:
                pass
            if target_path.exists():
                raise HookStaleDllError(
                    f"The cached {target_path.name} differs from this build and could not be "
                    "replaced. Close and restart MegaBonk to unload the old hook, "
                    "then restart BonkScanner."
                ) from exc
            raise HookDllAccessError(
                cls._format_dll_access_error(
                    source_path,
                    "Could not copy the bundled native helper DLL.",
                )
            )

    @staticmethod
    def _same_file_contents(source_path: Path, target_path: Path) -> bool:
        if not target_path.exists():
            return False
        try:
            if source_path.stat().st_size != target_path.stat().st_size:
                return False
        except OSError:
            return False
        return NativeHookLoader._file_digest(source_path) == NativeHookLoader._file_digest(target_path)

    @staticmethod
    def _file_digest(path: Path) -> str:
        digest = hashlib.sha256()
        try:
            with path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(chunk)
        except OSError as exc:
            raise HookDllAccessError(NativeHookLoader._format_dll_access_error(path, str(exc))) from exc
        return digest.hexdigest()

    @staticmethod
    def _format_dll_access_error(path: Path, detail: str) -> str:
        return (
            f"Could not access native helper DLL '{path}'. {detail} "
            "Antivirus software may have quarantined or blocked the file."
        )

    def inject_once(self, *, expected_pid: int | None = None) -> HookLoadResult:
        with self._operation_lock:
            if getattr(self, "_closed", False):
                raise HookLoadError("Native hook loader is already disconnected.")
            self._require_component_file()

            pid = self._find_process_id()
            if pid is None:
                raise HookProcessNotFoundError(f"Waiting for process '{self.process_name}'.")

            if expected_pid is not None and expected_pid != pid:
                raise HookProcessNotReadyError("MegaBonk changed processes. Reconnect the scanner before retrying.")

            module_loaded = self._is_hook_module_loaded(pid)
            if pid in self._injected_pids and module_loaded:
                return HookLoadResult(pid=pid, dll_path=self.dll_path, initialized=True, skipped=True)

            # A PID is only a cache hint. The game can exit, Windows can reuse
            # its PID, or the DLL can be unloaded independently. Trusting the
            # set without checking the process left later export calls unable
            # to recover because injection had already been skipped.
            self._injected_pids.discard(pid)
            if module_loaded:
                self._engaged_pid = pid
                self._initialize_existing_hook(pid)
                self._injected_pids.add(pid)
                return HookLoadResult(pid=pid, dll_path=self.dll_path, initialized=True, skipped=True)

            self._ensure_ready_for_injection(pid)
            self._engaged_pid = pid
            self._inject_into_pid(pid)
            self._injected_pids.add(pid)
            return HookLoadResult(pid=pid, dll_path=self.dll_path, initialized=True)

    def _require_component_file(self) -> None:
        # A file disappearing during a session may be a security action.
        # Never regenerate it or continue via a cached connection.
        if not self.dll_path.is_file():
            raise HookDllAccessError(f"Game Integration file is unavailable: {self.dll_path}")

    def request_restart_run(self, *, expected_pid: int | None = None) -> HookLoadResult:
        with self._operation_lock:
            if getattr(self, "_closed", False):
                raise HookLoadError("Native hook loader is already disconnected.")
            connection = getattr(self, "_restart_connection", None)
            if connection is not None:
                self._require_component_file()
            if connection is not None and expected_pid is not None and connection.pid != expected_pid:
                self._clear_restart_connection()
            cached_result = self._request_cached_restart()
            if cached_result is not None:
                return cached_result
            result = self.inject_once(expected_pid=expected_pid) if expected_pid is not None else self.inject_once()
            exit_code = self._invoke_export_in_pid(result.pid, b"RequestRestartRun", 0)
            if exit_code == self.HOOK_NOT_INITIALIZED_STATUS:
                # The DLL can remain loaded after its hooks have been torn down.
                # A PID in `_injected_pids` only proves that initialization
                # succeeded earlier, so repair the native state once instead of
                # returning status 100 forever from the stale cached state.
                self._injected_pids.discard(result.pid)
                self._initialize_existing_hook(result.pid)
                self._injected_pids.add(result.pid)
                exit_code = self._invoke_export_in_pid(
                    result.pid,
                    b"RequestRestartRun",
                    0,
                )
                if exit_code == self.HOOK_NOT_INITIALIZED_STATUS:
                    self._injected_pids.discard(result.pid)
            if exit_code != 0:
                raise HookLoadError(f"BonkHook RequestRestartRun failed with status {exit_code}.")
            return result

    def _request_cached_restart(self) -> HookLoadResult | None:
        connection = getattr(self, "_restart_connection", None)
        if connection is None:
            return None
        if not self._restart_connection_is_valid(connection):
            self._clear_restart_connection()
            return None

        try:
            exit_code = self._create_remote_thread(
                connection.process, connection.remote_export, 0,
            )
        except HookLoadError:
            # A timeout may mean the command already ran. Drop the connection,
            # but let the scanner report the failure instead of sending twice.
            self._clear_restart_connection()
            raise
        if exit_code == 0:
            return HookLoadResult(
                pid=connection.pid, dll_path=connection.dll_path,
                initialized=True, skipped=True,
            )
        self._clear_restart_connection()
        if exit_code == self.HOOK_NOT_INITIALIZED_STATUS:
            # Status 100 did not enqueue a restart. The normal connection path
            # may safely initialize the still-loaded DLL and retry once.
            return None
        raise HookLoadError(f"BonkHook RequestRestartRun failed with status {exit_code}.")

    def _restart_connection_is_valid(self, connection: _RestartConnection) -> bool:
        # Keep the handle, not just the PID: it continues to identify the old
        # process even if Windows reuses its PID after the game exits.
        if not self._is_process_active(connection.process):
            return False
        if not self._same_windows_path(connection.dll_path, self.dll_path):
            return False
        buffer = ctypes.create_unicode_buffer(self.MAX_PATH)
        length = self._psapi.GetModuleFileNameExW(
            connection.process, connection.remote_module, buffer, self.MAX_PATH,
        )
        if not length or length >= self.MAX_PATH:
            return False
        if not self._same_windows_path(Path(buffer.value), connection.dll_path):
            return False
        # Do not start a thread at an unmapped/reused address after DLL unload.
        info = MEMORY_BASIC_INFORMATION()
        size = self._kernel32.VirtualQueryEx(
            connection.process, connection.remote_export,
            ctypes.byref(info), ctypes.sizeof(info),
        )
        return bool(
            size == ctypes.sizeof(info)
            and info.AllocationBase == connection.remote_module
            and info.Type == self.MEM_IMAGE
            and info.State == self.MEM_COMMIT
            and not (info.Protect & self.PAGE_GUARD)
            and (info.Protect & 0xFF) in self.EXECUTABLE_PROTECTIONS
        )

    def _clear_restart_connection(self) -> None:
        connection = getattr(self, "_restart_connection", None)
        self._restart_connection = None
        if connection is not None:
            self._injected_pids.discard(connection.pid)
            try:
                self._kernel32.FreeLibrary(connection.local_module)
            finally:
                self._kernel32.CloseHandle(connection.process)

    def request_pause(self, *, expected_pid: int | None = None) -> HookLoadResult:
        """Pause through the game UI on the hooked Unity update thread."""
        with self._operation_lock:
            result = self.inject_once(expected_pid=expected_pid) if expected_pid is not None else self.inject_once()
            try:
                exit_code = self._invoke_export_in_pid(result.pid, b"RequestPause", 0)
                if exit_code == self.HOOK_NOT_INITIALIZED_STATUS:
                    self._injected_pids.discard(result.pid)
                    self._initialize_existing_hook(result.pid)
                    self._injected_pids.add(result.pid)
                    exit_code = self._invoke_export_in_pid(result.pid, b"RequestPause", 0)
                    if exit_code == self.HOOK_NOT_INITIALIZED_STATUS:
                        self._injected_pids.discard(result.pid)
            except HookExportNotFoundError as exc:
                raise HookStaleDllError(
                    f"The loaded {self.dll_path.name} has no RequestPause export. Close and "
                    "restart MegaBonk to unload the old hook, then restart BonkScanner."
                ) from exc
            if exit_code != 0:
                details = {
                    120: "game update did not process the pause request in time",
                    121: "another native request is in progress",
                    123: "the game started the request but its result is unconfirmed",
                    130: "game pause method does not match this version",
                    131: "game pause UI is unavailable",
                    132: "game did not enter pause mode",
                    139: "native pause call failed",
                }
                detail = details.get(exit_code, f"status {exit_code}")
                raise HookLoadError(f"BonkHook RequestPause failed: {detail}.")
            return result

    def toggle_skip_chest_animation(self) -> bool:
        return self._invoke_toggle_export(b"ToggleSkipChestAnimation", "Skip Chest Animation")

    def toggle_auto_select_upgrades(self) -> bool:
        return self._invoke_toggle_export(b"ToggleAutoSelectUpgrades", "Auto Level-Up")

    def toggle_particles_opacity(self) -> bool:
        return self._invoke_toggle_export(b"ToggleParticlesOpacity", "Particles Opacity")

    def get_skip_chest_animation(self) -> bool:
        return self._invoke_get_export(b"GetSkipChestAnimation", "Skip Chest Animation")

    def get_auto_select_upgrades(self) -> bool:
        return self._invoke_get_export(b"GetAutoSelectUpgrades", "Auto Level-Up")

    def get_particles_opacity(self) -> bool:
        return self._invoke_get_export(b"GetParticlesOpacity", "Particles Opacity")

    def get_hook_settings(self) -> tuple[bool, bool, bool]:
        """Read all hook toggle states through one main-thread request.

        Older injected DLLs do not export ``GetHookSettings`` yet, so retain
        the individual-query fallback until a new hook can be injected.
        """
        try:
            with self._operation_lock:
                result = self.inject_once()
                exit_code = self._invoke_export_in_pid(result.pid, b"GetHookSettings", 0)
            if 0x100 <= exit_code <= 0x107:
                flags = exit_code & 0x7
                return bool(flags & 1), bool(flags & 2), bool(flags & 4)
            raise HookLoadError(f"BonkHook hook-settings query failed with status {exit_code}.")
        except HookExportNotFoundError:
            return (
                self.get_skip_chest_animation(),
                self.get_auto_select_upgrades(),
                self.get_particles_opacity(),
            )

    def uninitialize(self) -> HookLoadResult | None:
        with self._operation_lock:
            # Set this before probing the process. Even when the game has
            # already exited or the remote Uninitialize export fails, the owner
            # has discarded this loader and delayed background readers must not
            # turn a disconnect request into a fresh injection.
            self._closed = True
            self._clear_restart_connection()
            engaged_pid = getattr(self, "_engaged_pid", None)
            if engaged_pid is None:
                return None
            pid = self._find_process_id()
            if pid != engaged_pid:
                raise HookProcessNotFoundError("The hooked MegaBonk process has exited.")
            if not self._is_hook_module_loaded(pid):
                return None

            exit_code = self._invoke_export_in_pid(pid, b"Uninitialize", 0)
            if exit_code != 0:
                raise HookLoadError(f"BonkHook Uninitialize failed with status {exit_code}.")
            # NativeAOT leaves the inactive module mapped until MegaBonk exits.
            self._injected_pids.discard(pid)
            self._engaged_pid = None
            return HookLoadResult(pid=pid, dll_path=self.dll_path, initialized=False)

    def _invoke_toggle_export(self, export_name: bytes, label: str) -> bool:
        with self._operation_lock:
            result = self.inject_once()
            exit_code = self._invoke_export_in_pid(result.pid, export_name, 0)
            if exit_code == 1:
                return True
            if exit_code == 2:
                return False
            if exit_code == 123:
                raise HookLoadError(f"The game started the {label} toggle but has not confirmed the result.")
            raise HookLoadError(f"BonkHook {label} toggle failed with status {exit_code}.")

    def _invoke_get_export(self, export_name: bytes, label: str) -> bool:
        with self._operation_lock:
            result = self.inject_once()
            exit_code = self._invoke_export_in_pid(result.pid, export_name, 0)
            if exit_code == 1:
                return True
            if exit_code == 2:
                return False
            raise HookLoadError(f"BonkHook {label} query failed with status {exit_code}.")

    def try_inject_once(
        self,
        log: Callable[[str], None] | None = None,
    ) -> HookLoadResult | None:
        try:
            return self.inject_once()
        except HookLoadError as exc:
            if log is not None:
                log(str(exc))
            return None

    def _is_hook_module_loaded(self, pid: int) -> bool:
        process = self._open_process(pid)
        try:
            return self._find_remote_module_base(process, self.dll_path.name) is not None
        finally:
            self._kernel32.CloseHandle(process)

    def _initialize_existing_hook(self, pid: int) -> None:
        exit_code = self._invoke_export_in_pid(pid, b"Initialize", 0)
        if exit_code in self.TRANSIENT_INITIALIZE_STATUSES:
            raise HookProcessNotReadyError("BonkHook Initialize reported that the game runtime is not ready.")
        if exit_code != 0:
            raise HookLoadError(f"BonkHook Initialize failed with status {exit_code}.")

    def _inject_into_pid(self, pid: int) -> None:
        process = self._open_process(pid)
        local_module = None
        try:
            self._remote_load_library(process, self.dll_path)
            remote_module = self._find_remote_module_base(process, self.dll_path.name)
            if remote_module is None:
                raise HookLoadError(f"Injected DLL was not found in process modules: {self.dll_path.name}")

            local_module = self._kernel32.LoadLibraryW(str(self.dll_path))
            if not local_module:
                raise self._last_error("LoadLibraryW(local hook DLL) failed")

            initialize = self._kernel32.GetProcAddress(local_module, b"Initialize")
            if not initialize:
                raise self._last_error("GetProcAddress(Initialize) failed")

            initialize_offset = initialize - local_module
            remote_initialize = remote_module + initialize_offset
            exit_code = self._create_remote_thread(process, remote_initialize, 0)
            if exit_code in self.TRANSIENT_INITIALIZE_STATUSES:
                raise HookProcessNotReadyError("BonkHook Initialize reported that the game runtime is not ready.")
            if exit_code != 0:
                raise HookLoadError(f"BonkHook Initialize failed with status {exit_code}.")
        finally:
            if local_module:
                self._kernel32.FreeLibrary(local_module)
            self._kernel32.CloseHandle(process)

    def _invoke_export_in_pid(self, pid: int, export_name: bytes, parameter: int) -> int:
        process = self._open_process(pid)
        local_module = None
        retained = False
        try:
            remote = self._find_remote_module(process, self.dll_path.name)
            if remote is None:
                raise HookLoadError(f"Injected DLL was not found in process modules: {self.dll_path.name}")
            remote_module, remote_path = remote
            if not self._same_windows_path(remote_path, self.dll_path):
                raise HookLoadError(
                    f"A different {self.dll_path.name} is already loaded in the game: "
                    f"'{remote_path}'. Close the game once before switching helper builds."
                )

            local_module = self._kernel32.LoadLibraryW(str(self.dll_path))
            if not local_module:
                raise self._last_error("LoadLibraryW(local hook DLL) failed")

            export = self._kernel32.GetProcAddress(local_module, export_name)
            if not export:
                export_text = export_name.decode("ascii", errors="replace")
                error = ctypes.get_last_error()
                raise HookExportNotFoundError(
                    f"GetProcAddress({export_text}) failed. Win32 error: {error}"
                )

            export_offset = export - local_module
            remote_export = remote_module + export_offset
            exit_code = self._create_remote_thread(process, remote_export, parameter)
            if export_name == b"RequestRestartRun" and exit_code == 0:
                self._clear_restart_connection()
                self._restart_connection = _RestartConnection(
                    pid=pid, process=process, remote_module=remote_module,
                    remote_export=remote_export, local_module=local_module,
                    dll_path=self.dll_path,
                )
                # Retaining the local mapping also keeps this helper build from
                # being replaced while its export offset is cached.
                retained = True
            return exit_code
        finally:
            if not retained:
                if local_module:
                    self._kernel32.FreeLibrary(local_module)
                self._kernel32.CloseHandle(process)

    def _remote_load_library(self, process: int, dll_path: Path) -> None:
        data = (str(dll_path) + "\0").encode("utf-16-le")
        remote_buffer = self._kernel32.VirtualAllocEx(
            process,
            None,
            len(data),
            self.MEM_RESERVE | self.MEM_COMMIT,
            self.PAGE_READWRITE,
        )
        if not remote_buffer:
            raise self._last_error("VirtualAllocEx failed")

        try:
            written = ctypes.c_size_t()
            buffer = ctypes.create_string_buffer(data)
            ok = self._kernel32.WriteProcessMemory(
                process,
                remote_buffer,
                ctypes.byref(buffer),
                len(data),
                ctypes.byref(written),
            )
            if not ok or written.value != len(data):
                raise self._last_error("WriteProcessMemory failed")

            load_library = self._kernel32.GetProcAddress(
                self._kernel32.GetModuleHandleW("kernel32.dll"),
                b"LoadLibraryW",
            )
            if not load_library:
                raise self._last_error("GetProcAddress(LoadLibraryW) failed")

            self._create_remote_thread(process, load_library, remote_buffer)
        except HookOperationPendingError:
            # LoadLibrary can still be reading the path after a failed wait.
            # Windows frees this small allocation when the game exits.
            remote_buffer = None
            raise
        finally:
            if remote_buffer is not None:
                self._kernel32.VirtualFreeEx(process, remote_buffer, 0, self.MEM_RELEASE)

    def _create_remote_thread(self, process: int, start_address: int, parameter: int) -> int:
        thread = self._kernel32.CreateRemoteThread(
            process,
            None,
            0,
            start_address,
            parameter,
            0,
            None,
        )
        if not thread:
            raise self._last_error("CreateRemoteThread failed")

        try:
            wait_result = self._kernel32.WaitForSingleObject(
                thread,
                self.REMOTE_THREAD_TIMEOUT_MS,
            )
            if wait_result == self.WAIT_TIMEOUT:
                raise HookOperationPendingError("Timed out waiting for the native hook operation.")
            if wait_result != self.WAIT_OBJECT_0:
                raise HookOperationPendingError(f"WaitForSingleObject failed. Win32 error: {ctypes.get_last_error()}")

            exit_code = ctypes.c_ulong()
            if not self._kernel32.GetExitCodeThread(thread, ctypes.byref(exit_code)):
                raise self._last_error("GetExitCodeThread failed")

            return int(exit_code.value)
        finally:
            self._kernel32.CloseHandle(thread)

    def _open_process(self, pid: int) -> int:
        process = self._kernel32.OpenProcess(self.PROCESS_ALL_FOR_INJECTION, False, pid)
        if not process:
            raise self._last_error(f"OpenProcess({pid}) failed")
        return process

    def _find_process_id(self) -> int | None:
        snapshot = self._kernel32.CreateToolhelp32Snapshot(self.TH32CS_SNAPPROCESS, 0)
        if snapshot == self.INVALID_HANDLE_VALUE:
            raise self._last_error("CreateToolhelp32Snapshot failed")

        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            if not self._kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
                return None

            process_name = self.process_name.casefold()
            pid = None
            while True:
                if entry.szExeFile.casefold() == process_name:
                    if pid is not None:
                        raise HookProcessNotReadyError("More than one matching MegaBonk process is running.")
                    pid = int(entry.th32ProcessID)
                if not self._kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                    return pid
        finally:
            self._kernel32.CloseHandle(snapshot)

    def _find_remote_module_base(self, process: int, module_name: str) -> int | None:
        module = self._find_remote_module(process, module_name)
        return module[0] if module is not None else None

    def _find_remote_module(self, process: int, module_name: str) -> tuple[int, Path] | None:
        needed = ctypes.c_ulong()
        modules = (ctypes.c_void_p * 1024)()
        if not self._psapi.EnumProcessModulesEx(
            process,
            modules,
            ctypes.sizeof(modules),
            ctypes.byref(needed),
            self.LIST_MODULES_ALL,
        ):
            error = ctypes.get_last_error()
            if error == self.ERROR_PARTIAL_COPY:
                # The process snapshot can become temporarily unreadable while
                # Windows is still bringing the game up (or tearing it down).
                # The connection loop already retries HookProcessNotReadyError;
                # treating this race as a permanent hook failure stops that
                # loop at exactly the point where it is most useful.
                raise HookProcessNotReadyError(
                    "Waiting for game process module list to become available "
                    f"(Win32 error: {error})"
                )
            raise HookLoadError(f"EnumProcessModulesEx failed. Win32 error: {error}")

        count = min(needed.value // ctypes.sizeof(ctypes.c_void_p), len(modules))
        expected_name = module_name.casefold()
        for index in range(count):
            module = modules[index]
            if not module:
                continue

            buffer = ctypes.create_unicode_buffer(self.MAX_PATH)
            length = self._psapi.GetModuleFileNameExW(
                process,
                module,
                buffer,
                self.MAX_PATH,
            )
            if length == 0:
                continue

            if Path(buffer.value).name.casefold() == expected_name:
                return int(module), Path(buffer.value)

        return None

    @staticmethod
    def _same_windows_path(left: Path, right: Path) -> bool:
        return os.path.normcase(os.path.abspath(left)) == os.path.normcase(os.path.abspath(right))

    def _ensure_ready_for_injection(self, pid: int) -> None:
        process = self._open_process(pid)
        try:
            try:
                reason = self._injection_readiness_error(process)
            except HookLoadError as exc:
                reason = str(exc)
        finally:
            self._kernel32.CloseHandle(process)

        if reason is not None:
            raise HookProcessNotReadyError(f"Waiting for game runtime before native hook injection: {reason}.")

    def _injection_readiness_error(self, process: int) -> str | None:
        if not self._is_process_active(process):
            return "process exited"

        module = self._find_remote_module(process, self.GAME_ASSEMBLY_MODULE)
        if module is None:
            return f"{self.GAME_ASSEMBLY_MODULE} is not loaded"
        game_assembly, module_path = module
        if self._file_digest(module_path) != self.SUPPORTED_GAME_SHA256:
            return "this MegaBonk build is unsupported by the native hook"

        always_manager_update = game_assembly + self.ALWAYS_MANAGER_UPDATE_OFFSET
        if not self._is_committed_executable(process, always_manager_update):
            return "AlwaysManager.Update is not committed executable memory"

        actual_bytes = self._read_process_bytes(
            process,
            always_manager_update,
            len(self.EXPECTED_ALWAYS_MANAGER_UPDATE_BYTES),
        )
        if actual_bytes != self.EXPECTED_ALWAYS_MANAGER_UPDATE_BYTES:
            return "AlwaysManager.Update bytes do not match the expected signature"

        always_manager_type_info = self._read_remote_ptr(
            process,
            game_assembly + self.ALWAYS_MANAGER_TYPE_INFO_OFFSET,
        )
        if not always_manager_type_info:
            return "AlwaysManager TypeInfo is not initialized"

        always_manager_static_fields = self._read_remote_ptr(
            process,
            always_manager_type_info + self.CLASS_STATIC_FIELDS_OFFSET,
        )
        if not always_manager_static_fields:
            return "AlwaysManager static fields are not initialized"

        always_manager_instance = self._read_remote_ptr(
            process,
            always_manager_static_fields + self.ALWAYS_MANAGER_INSTANCE_OFFSET,
        )
        if not always_manager_instance:
            return "AlwaysManager.Instance is not initialized"

        return None

    def _is_process_active(self, process: int) -> bool:
        exit_code = ctypes.c_ulong()
        if not self._kernel32.GetExitCodeProcess(process, ctypes.byref(exit_code)):
            return False
        return exit_code.value == self.STILL_ACTIVE

    def _is_committed_executable(self, process: int, address: int) -> bool:
        info = MEMORY_BASIC_INFORMATION()
        result = self._kernel32.VirtualQueryEx(
            process,
            address,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        if result == 0:
            return False

        protect = int(info.Protect)
        if protect & (self.PAGE_GUARD | self.PAGE_NOACCESS):
            return False

        base_protect = protect & 0xFF
        return info.State == self.MEM_COMMIT and base_protect in self.EXECUTABLE_PROTECTIONS

    def _read_remote_ptr(self, process: int, address: int) -> int:
        return int.from_bytes(self._read_process_bytes(process, address, 8), "little")

    def _read_process_bytes(self, process: int, address: int, size: int) -> bytes:
        buffer = ctypes.create_string_buffer(size)
        read = ctypes.c_size_t()
        ok = self._kernel32.ReadProcessMemory(
            process,
            address,
            ctypes.byref(buffer),
            size,
            ctypes.byref(read),
        )
        if not ok or read.value != size:
            raise self._last_error(f"ReadProcessMemory(0x{address:X}, {size}) failed")

        return buffer.raw

    def _configure_api(self) -> None:
        self._kernel32.CreateToolhelp32Snapshot.argtypes = [ctypes.c_ulong, ctypes.c_ulong]
        self._kernel32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
        self._kernel32.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.POINTER(PROCESSENTRY32W)]
        self._kernel32.Process32FirstW.restype = ctypes.c_bool
        self._kernel32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(PROCESSENTRY32W)]
        self._kernel32.Process32NextW.restype = ctypes.c_bool
        self._kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_bool, ctypes.c_ulong]
        self._kernel32.OpenProcess.restype = ctypes.c_void_p
        self._kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        self._kernel32.GetExitCodeProcess.restype = ctypes.c_bool
        self._kernel32.VirtualQueryEx.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.POINTER(MEMORY_BASIC_INFORMATION),
            ctypes.c_size_t,
        ]
        self._kernel32.VirtualQueryEx.restype = ctypes.c_size_t
        self._kernel32.ReadProcessMemory.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.POINTER(ctypes.c_size_t),
        ]
        self._kernel32.ReadProcessMemory.restype = ctypes.c_bool
        self._kernel32.VirtualAllocEx.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_ulong,
            ctypes.c_ulong,
        ]
        self._kernel32.VirtualAllocEx.restype = ctypes.c_void_p
        self._kernel32.VirtualFreeEx.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_ulong,
        ]
        self._kernel32.VirtualFreeEx.restype = ctypes.c_bool
        self._kernel32.WriteProcessMemory.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.POINTER(ctypes.c_size_t),
        ]
        self._kernel32.WriteProcessMemory.restype = ctypes.c_bool
        self._kernel32.CreateRemoteThread.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_void_p,
        ]
        self._kernel32.CreateRemoteThread.restype = ctypes.c_void_p
        self._kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        self._kernel32.WaitForSingleObject.restype = ctypes.c_ulong
        self._kernel32.GetExitCodeThread.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        self._kernel32.GetExitCodeThread.restype = ctypes.c_bool
        self._kernel32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
        self._kernel32.GetModuleHandleW.restype = ctypes.c_void_p
        self._kernel32.LoadLibraryW.argtypes = [ctypes.c_wchar_p]
        self._kernel32.LoadLibraryW.restype = ctypes.c_void_p
        self._kernel32.FreeLibrary.argtypes = [ctypes.c_void_p]
        self._kernel32.FreeLibrary.restype = ctypes.c_bool
        self._kernel32.GetProcAddress.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        self._kernel32.GetProcAddress.restype = ctypes.c_void_p
        self._kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        self._kernel32.CloseHandle.restype = ctypes.c_bool
        self._psapi.EnumProcessModulesEx.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.c_ulong,
            ctypes.POINTER(ctypes.c_ulong),
            ctypes.c_ulong,
        ]
        self._psapi.EnumProcessModulesEx.restype = ctypes.c_bool
        self._psapi.GetModuleFileNameExW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_wchar_p,
            ctypes.c_ulong,
        ]
        self._psapi.GetModuleFileNameExW.restype = ctypes.c_ulong

    @staticmethod
    def _last_error(message: str) -> HookLoadError:
        error = ctypes.get_last_error()
        return HookLoadError(f"{message}. Win32 error: {error}")


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", ctypes.c_ulong),
        ("cntUsage", ctypes.c_ulong),
        ("th32ProcessID", ctypes.c_ulong),
        ("th32DefaultHeapID", ctypes.c_void_p),
        ("th32ModuleID", ctypes.c_ulong),
        ("cntThreads", ctypes.c_ulong),
        ("th32ParentProcessID", ctypes.c_ulong),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", ctypes.c_ulong),
        ("szExeFile", ctypes.c_wchar * 260),
    ]


class MEMORY_BASIC_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BaseAddress", ctypes.c_void_p),
        ("AllocationBase", ctypes.c_void_p),
        ("AllocationProtect", ctypes.c_ulong),
        ("PartitionId", ctypes.c_ushort),
        ("RegionSize", ctypes.c_size_t),
        ("State", ctypes.c_ulong),
        ("Protect", ctypes.c_ulong),
        ("Type", ctypes.c_ulong),
    ]
