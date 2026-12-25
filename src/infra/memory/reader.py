from __future__ import annotations

import ctypes
import struct
from ctypes import wintypes
from threading import Lock
from time import monotonic
from typing import Any

import pymem
import pymem.exception
import pymem.memory
import pymem.process
from pymem.ressources.structure import PROCESS


class ProcessNotFoundError(Exception):
    """Raised when the target process cannot be opened."""


class ModuleNotFoundError(Exception):
    """Raised when the target module is not loaded in the process."""


class MemoryReadError(Exception):
    """Raised when memory cannot be read or interpreted."""


_process_lookup_lock = Lock()
_known_processes: dict[str, tuple[int, int]] = {}
_missing_processes: dict[str, float] = {}
MISSING_PROCESS_RETRY_SECONDS = 0.5


def _process_times(backend: Any) -> tuple[int, int] | None:
    """Return the creation and exit ticks for this opened process handle."""
    creation = wintypes.FILETIME()
    exit_time = wintypes.FILETIME()
    kernel = wintypes.FILETIME()
    user = wintypes.FILETIME()
    try:
        handle = wintypes.HANDLE(int(backend.process_handle))
        if ctypes.windll.kernel32.GetProcessTimes(
            handle, ctypes.byref(creation), ctypes.byref(exit_time),
            ctypes.byref(kernel), ctypes.byref(user),
        ):
            return (
                (creation.dwHighDateTime << 32) | creation.dwLowDateTime,
                (exit_time.dwHighDateTime << 32) | exit_time.dwLowDateTime,
            )
    except (AttributeError, OSError, TypeError, ValueError):
        pass
    return None


class _ReadOnlyProcess:
    def __init__(self, process: int | str) -> None:
        if isinstance(process, str):
            entry = pymem.process.process_from_name(process, exact_match=True)
            if entry is None:
                raise pymem.exception.ProcessNotFound(process)
            process = entry.th32ProcessID
        self.process_id = process
        # PSAPI module discovery needs both query and read access.
        rights = PROCESS.PROCESS_QUERY_INFORMATION.value | PROCESS.PROCESS_VM_READ.value
        self.process_handle = pymem.process.open(process, debug=False, process_access=rights)
        if not self.process_handle:
            raise pymem.exception.CouldNotOpenProcess(process)

    def read_bytes(self, address: int, size: int) -> bytes:
        return pymem.memory.read_bytes(self.process_handle, address, size)

    def close_process(self) -> None:
        if self.process_handle:
            pymem.process.close_handle(self.process_handle)
            self.process_handle = None
            self.process_id = None


def _open_process(process_name: str) -> _ReadOnlyProcess:
    # Each client still owns its own handle. Share only the identity resolved
    # by the first client, and validate it against the newly opened handle.
    key = process_name.casefold()
    with _process_lookup_lock:
        retry_at = _missing_processes.get(key)
        if retry_at is not None:
            if monotonic() < retry_at:
                raise pymem.exception.ProcessNotFound(process_name)
            del _missing_processes[key]

        known = _known_processes.get(key)
        if known is not None:
            process_id, creation_ticks = known
            try:
                backend = _ReadOnlyProcess(process_id)
            except (pymem.exception.ProcessNotFound, pymem.exception.CouldNotOpenProcess):
                pass
            else:
                if _process_times(backend) == (creation_ticks, 0):
                    return backend
                backend.close_process()
            del _known_processes[key]

        try:
            backend = _ReadOnlyProcess(process_name)
        except pymem.exception.ProcessNotFound:
            _missing_processes[key] = monotonic() + MISSING_PROCESS_RETRY_SECONDS
            raise
        times = _process_times(backend)
        if times is not None and times[0] and not times[1]:
            _known_processes[key] = (backend.process_id, times[0])
        return backend


class ProcessMemory:
    """Thin wrapper around process memory access for the game."""

    # IL2CPP System.String object layout. Keep these named so the recovery
    # inventory can account for every game-memory layout dependency.
    MONO_STRING_LENGTH_OFFSET = 0x10
    MONO_STRING_DATA_OFFSET = 0x14

    def __init__(
        self,
        process_name: str,
        *,
        _pm: Any | None = None,
        _module_from_name: Any | None = None,
    ) -> None:
        self.process_name = process_name
        self._pm: Any | None = None
        self._module_from_name = _module_from_name
        # -- the module base cache -------------------------------------
        #
        # `module_from_name` enumerates every loaded module in the target
        # process; measured live it costs ~3.4 ms, against ~0.004 ms for one
        # `ReadProcessMemory`. The fast combat pair resolved the base twice per
        # tick and spent essentially its whole budget there.
        #
        # A module's base is fixed for the life of a process image: ASLR
        # re-bases it per launch, not per read, and GameAssembly.dll is the
        # IL2CPP core, never unloaded mid-run. So the base can only change
        # across a process restart -- and a restart invalidates the handle we
        # cached it against, which is exactly what `_base_cache_handle` below
        # keys on. A stale entry can therefore never be served: either the
        # handle still names the same live process (base unchanged), or it does
        # not (cache dropped).
        self._base_cache: dict[str, int] = {}
        self._base_cache_handle: Any = None
        self._handle_lock = Lock()

        if _pm is not None:
            self._pm = _pm
            self._module_from_name = _module_from_name or self._missing_module_lookup
            return

        try:
            self._pm = _open_process(process_name)
        except (
            pymem.exception.ProcessNotFound,
            pymem.exception.CouldNotOpenProcess,
        ) as exc:
            raise ProcessNotFoundError(
                f"Could not open process '{process_name}'."
            ) from exc
        except Exception as exc:
            raise MemoryReadError(
                f"Failed to initialize memory access for '{process_name}'."
            ) from exc

        self._module_from_name = pymem.process.module_from_name

    def close(self) -> None:
        with self._handle_lock:
            # A numeric handle may be reused after close. Keep the cache and
            # any module lookup under the same ownership lock.
            self._base_cache = {}
            self._base_cache_handle = None

            close_process = getattr(self._pm, "close_process", None)
            if callable(close_process):
                try:
                    close_process()
                except Exception:
                    pass

    def process_identity(self) -> str:
        """Return an identity stable for one game process, including reattach."""

        with self._handle_lock:
            if self._pm is None:
                raise MemoryReadError("Process memory is not initialized.")
            process_id = int(getattr(self._pm, "process_id", 0) or 0)
            if process_id <= 0:
                raise MemoryReadError("Process identity is unavailable.")
            times = _process_times(self._pm)
        creation_ticks = times[0] if times is not None else 0
        return f"{process_id}:{creation_ticks}"

    def __enter__(self) -> "ProcessMemory":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def module_base_address(self, module_name: str) -> int:
        with self._handle_lock:
            return self._module_base_address(module_name)

    def _module_base_address(self, module_name: str) -> int:
        if self._pm is None:
            raise MemoryReadError("Process memory is not initialized.")

        handle = self._pm.process_handle
        if handle != self._base_cache_handle:
            self._base_cache = {}
            self._base_cache_handle = handle

        cached = self._base_cache.get(module_name)
        if cached is not None:
            return cached

        try:
            module = self._module_from_name(handle, module_name)
        except Exception as exc:
            raise ModuleNotFoundError(
                f"Could not resolve module '{module_name}'."
            ) from exc

        base_address = getattr(module, "lpBaseOfDll", 0)
        if not base_address:
            raise ModuleNotFoundError(f"Module '{module_name}' is not loaded.")

        base_address = int(base_address)
        self._base_cache[module_name] = base_address
        return base_address

    def module_offset(self, module_name: str, offset: int) -> int:
        return self.module_base_address(module_name) + offset

    def read_bytes(self, address: int, size: int) -> bytes:
        with self._handle_lock:
            if self._pm is None:
                raise MemoryReadError("Process memory is not initialized.")

            try:
                data = self._pm.read_bytes(address, size)
            except Exception as exc:
                raise MemoryReadError(
                    f"Failed to read {size} bytes at 0x{address:X}."
                ) from exc

            if len(data) != size:
                raise MemoryReadError(
                    f"Short read at 0x{address:X}: expected {size}, got {len(data)}."
                )

            return data

    def read_ptr(self, address: int) -> int:
        return struct.unpack("<Q", self.read_bytes(address, 8))[0]

    def read_i32(self, address: int) -> int:
        return struct.unpack("<i", self.read_bytes(address, 4))[0]

    def read_float(self, address: int) -> float:
        return struct.unpack("<f", self.read_bytes(address, 4))[0]

    def read_u8(self, address: int) -> int:
        return self.read_bytes(address, 1)[0]

    def read_mono_string(self, address: int, max_length: int = 512) -> str | None:
        if not address:
            return None

        try:
            length = self.read_i32(address + self.MONO_STRING_LENGTH_OFFSET)
        except MemoryReadError:
            return None

        if length < 0 or length > max_length:
            return None

        if length == 0:
            return ""

        try:
            raw = self.read_bytes(address + self.MONO_STRING_DATA_OFFSET, length * 2)
        except MemoryReadError:
            return None

        try:
            return raw.decode("utf-16-le")
        except UnicodeDecodeError:
            return None

    def read_ascii_string(self, address: int, max_length: int = 128) -> str | None:
        if not address:
            return None

        try:
            raw = self.read_bytes(address, max_length)
        except MemoryReadError:
            return None

        raw = raw.split(b"\x00", 1)[0]
        if not raw:
            return ""

        try:
            return raw.decode("ascii")
        except UnicodeDecodeError:
            return None

    @staticmethod
    def _missing_module_lookup(_handle: Any, module_name: str) -> Any:
        raise ModuleNotFoundError(f"Module lookup is not configured for '{module_name}'.")
