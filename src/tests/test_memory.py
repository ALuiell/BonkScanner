from __future__ import annotations

import src

import struct
import types
import unittest
from unittest.mock import Mock, call, patch

from infra.memory import reader as memory_reader
from infra.memory.reader import MemoryReadError, ProcessMemory, ProcessNotFoundError


class FakePymem:
    def __init__(self, payload: dict[int, bytes]) -> None:
        self.payload = payload
        self.process_handle = object()
        self.process_id = 4321

    def read_bytes(self, address: int, size: int) -> bytes:
        data = self.payload.get(address)
        if data is None or len(data) < size:
            raise RuntimeError(f"missing bytes at 0x{address:X}")
        return data[:size]


class ProcessMemoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.enterContext(patch.dict(memory_reader._missing_processes, clear=True))

    def create_reader(self, payload: dict[int, bytes]) -> ProcessMemory:
        return ProcessMemory(
            "fake.exe",
            _pm=FakePymem(payload),
            _module_from_name=lambda _handle, _name: types.SimpleNamespace(lpBaseOfDll=0x10000000),
        )

    def test_read_mono_string_decodes_utf16(self) -> None:
        string_address = 0x2000
        payload = {
            string_address + 0x10: struct.pack("<i", 5),
            string_address + 0x14: "Moais".encode("utf-16-le"),
        }
        reader = self.create_reader(payload)

        self.assertEqual(reader.read_mono_string(string_address), "Moais")

    def test_read_mono_string_rejects_invalid_length(self) -> None:
        string_address = 0x3000
        payload = {
            string_address + 0x10: struct.pack("<i", 1024),
        }
        reader = self.create_reader(payload)

        self.assertIsNone(reader.read_mono_string(string_address))

    def test_module_offset_uses_module_base(self) -> None:
        reader = self.create_reader({})

        self.assertEqual(reader.module_offset("GameAssembly.dll", 0x1234), 0x10001234)

    def test_handle_diagnostics_identify_first_operations_without_game_data(self) -> None:
        backend = FakePymem({0x1234: b"\1"})
        backend.process_handle = 36
        backend.handle_generation = 7

        def resolve_module(_handle, _name):
            return types.SimpleNamespace(lpBaseOfDll=0x10000000)

        with (
            patch.object(memory_reader, "_TRACE_GAME_HANDLES", True),
            patch.object(memory_reader, "_process_times", return_value=(123456, 0)),
            patch.object(memory_reader, "perf_counter_ns", side_effect=[10, 11, 20, 21]),
            patch.object(memory_reader, "trace") as trace,
        ):
            reader = ProcessMemory("MegaBonk.exe", _pm=backend, _module_from_name=resolve_module)
            for _ in range(2):
                self.assertEqual(reader.module_base_address("GameAssembly.dll"), 0x10000000)
                self.assertEqual(reader.read_bytes(0x1234, 1), b"\1")

        self.assertEqual(trace.call_args_list, [
            call("scanner_game_handle_operation", operation="module_lookup", target_pid=4321,
                 target_creation_filetime="123456", handle=36, handle_generation=7, started_qpc_ns=10, ended_qpc_ns=11),
            call("scanner_game_handle_operation", operation="memory_read", target_pid=4321,
                 target_creation_filetime="123456", handle=36, handle_generation=7, started_qpc_ns=20, ended_qpc_ns=21),
        ])

    def test_process_identity_has_a_stable_pid_fallback(self) -> None:
        reader = self.create_reader({})

        self.assertEqual(reader.process_identity(), "4321:0")

    def test_named_open_requests_only_query_and_read_without_debug(self) -> None:
        with (
            patch.object(memory_reader.pymem.process, "process_from_name", return_value=types.SimpleNamespace(
                th32ProcessID=4321)) as lookup,
            patch.object(memory_reader.pymem.process, "open", side_effect=[36, 0]) as open_handle,
            patch.object(memory_reader.pymem.process, "close_handle") as close_handle,
        ):
            backend = memory_reader._ReadOnlyProcess("MegaBonk.exe")
            backend.close_process()
            backend.close_process()
            with self.assertRaises(memory_reader.pymem.exception.CouldNotOpenProcess):
                memory_reader._ReadOnlyProcess(4321)

        lookup.assert_called_once_with("MegaBonk.exe", exact_match=True)
        self.assertEqual(open_handle.call_args_list, [call(4321, debug=False, process_access=0x410)] * 2)
        close_handle.assert_called_once_with(36)

    def test_reopened_numeric_handle_gets_a_new_generation(self) -> None:
        with (
            patch.object(memory_reader.pymem.process, "open", return_value=36),
            patch.object(memory_reader.pymem.process, "close_handle"),
        ):
            first = memory_reader._ReadOnlyProcess(4321)
            generation = first.handle_generation
            first.close_process()
            second = memory_reader._ReadOnlyProcess(4321)

        self.assertEqual(second.process_handle, 36)
        self.assertLess(generation, second.handle_generation)

    def test_snapshot_retires_closed_generation_before_native_close(self) -> None:
        with (
            patch.dict(memory_reader._game_handles, clear=True),
            patch.object(memory_reader, "_TRACK_GAME_HANDLES", True),
            patch.object(memory_reader, "_process_times", return_value=(123456, 0)),
            patch.object(memory_reader, "_module_clock_sample", return_value=(100, 1000, 101)),
            patch.object(memory_reader.pymem.process, "process_from_name", return_value=types.SimpleNamespace(
                th32ProcessID=4321)),
            patch.object(memory_reader.pymem.process, "open", return_value=36),
            patch.object(memory_reader.pymem.process, "close_handle") as close_handle,
        ):
            first = memory_reader._open_process("MegaBonk.exe")
            snapshot = memory_reader.game_read_handle_snapshot
            self.assertEqual(snapshot(), {"anchor": [100, 1000, 101],
                                          "handles": [[4321, "123456", 36, first.handle_generation]]})
            with memory_reader._game_handles_lock:
                self.assertIsNone(snapshot())

            close_handle.side_effect = lambda _: self.assertEqual(snapshot()["handles"], [])
            first.close_process()
            replacement = memory_reader._open_process("MegaBonk.exe")
            self.assertEqual(snapshot()["handles"], [[4321, "123456", 36, replacement.handle_generation]])
            self.assertNotEqual(first.handle_generation, replacement.handle_generation)
            replacement.close_process()

    def test_reads_and_module_queries_hold_the_same_handle_lock(self) -> None:
        backend = FakePymem({0x1234: b"\1"})

        def resolve_module(_handle, _name):
            self.assertTrue(reader._handle_lock.locked())
            return types.SimpleNamespace(lpBaseOfDll=0x10000000)

        native_read = backend.read_bytes

        def read_bytes(address, size):
            self.assertTrue(reader._handle_lock.locked())
            return native_read(address, size)

        backend.read_bytes = read_bytes
        reader = ProcessMemory("MegaBonk.exe", _pm=backend, _module_from_name=resolve_module)
        self.assertEqual(reader.module_base_address("GameAssembly.dll"), 0x10000000)
        self.assertEqual(reader.read_bytes(0x1234, 1), b"\1")

    def test_module_lookup_receipt_requires_same_live_handle_lifetime(self) -> None:
        for after in ((123456, 0), (123457, 0), (123456, 800)):
            with self.subTest(after=after):
                backend = FakePymem({})
                backend.process_handle = 36
                receiver = Mock()
                before_anchor, after_anchor = (1, 1001, 2), (7, 1007, 8)
                detach = memory_reader.set_game_module_lookup_receiver(receiver)
                try:
                    with (
                        patch.object(memory_reader, "_TRACE_GAME_HANDLES", False),
                        patch.object(memory_reader, "_process_times", side_effect=[(123456, 0), after]),
                        patch.object(memory_reader, "_module_clock_sample", side_effect=[before_anchor, after_anchor]),
                        patch.object(memory_reader, "perf_counter_ns", side_effect=[3, 6]),
                    ):
                        reader = ProcessMemory("MegaBonk.exe", _pm=backend, _module_from_name=Mock(
                            return_value=types.SimpleNamespace(lpBaseOfDll=0x10000000)))
                        self.assertEqual(reader.module_base_address("GameAssembly.dll"), 0x10000000)
                        self.assertEqual(reader.module_base_address("GameAssembly.dll"), 0x10000000)
                finally:
                    detach()
                if after == (123456, 0):
                    receiver.assert_called_once_with(4321, "123456", 36, 3, 6, before_anchor, after_anchor)
                else:
                    receiver.assert_not_called()

    def test_clients_reuse_a_live_target_with_independent_handles(self) -> None:
        first = Mock(process_id=4321)
        second = Mock(process_id=4321)
        with (
            patch.dict(memory_reader._known_processes, clear=True),
            patch.object(memory_reader, "_process_times", return_value=(100, 0)),
            patch.object(memory_reader, "_ReadOnlyProcess", side_effect=[first, second]) as open_process,
        ):
            with ProcessMemory("MegaBonk.exe") as scan_reader:
                with ProcessMemory("megabonk.exe") as stats_reader:
                    self.assertEqual(scan_reader.process_identity(), stats_reader.process_identity())
                second.close_process.assert_called_once()
                first.close_process.assert_not_called()
            first.close_process.assert_called_once()

        self.assertEqual(open_process.call_args_list, [call("MegaBonk.exe"), call(4321)])

    def test_pid_reuse_or_exit_triggers_rediscovery(self) -> None:
        for stale_times in ((200, 0), (100, 150)):
            with self.subTest(stale_times=stale_times):
                stale = Mock(process_id=4321)
                replacement = Mock(process_id=5678)
                next_reader = Mock(process_id=5678)
                with (
                    patch.dict(memory_reader._known_processes, {"megabonk.exe": (4321, 100)}, clear=True),
                    patch.object(memory_reader, "_process_times", side_effect=[stale_times, (300, 0), (300, 0)]),
                    patch.object(memory_reader, "_ReadOnlyProcess", side_effect=[stale, replacement, next_reader]) as open_process,
                ):
                    with ProcessMemory("MegaBonk.exe"), ProcessMemory("MegaBonk.exe"):
                        stale.close_process.assert_called_once()
                self.assertEqual(open_process.call_args_list, [call(4321), call("MegaBonk.exe"), call(5678)])

    def test_failed_cached_open_falls_back_and_preserves_process_not_found(self) -> None:
        failures = [
            memory_reader.pymem.exception.CouldNotOpenProcess(4321),
            memory_reader.pymem.exception.ProcessNotFound("MegaBonk.exe"),
        ]
        with (
            patch.dict(memory_reader._known_processes, {"megabonk.exe": (4321, 100)}, clear=True),
            patch.object(memory_reader, "_ReadOnlyProcess", side_effect=failures) as open_process,
        ):
            with self.assertRaises(ProcessNotFoundError):
                ProcessMemory("MegaBonk.exe")
            self.assertNotIn("megabonk.exe", memory_reader._known_processes)
        self.assertEqual(open_process.call_args_list, [call(4321), call("MegaBonk.exe")])

    def test_missing_process_search_is_shared_until_retry(self) -> None:
        replacement = Mock(process_id=4321)
        missing = memory_reader.pymem.exception.ProcessNotFound("MegaBonk.exe")
        now = 10.0
        with (
            patch.dict(memory_reader._known_processes, clear=True),
            patch.object(memory_reader, "monotonic", side_effect=lambda: now),
            patch.object(memory_reader, "_process_times", return_value=(100, 0)),
            patch.object(memory_reader, "_ReadOnlyProcess", side_effect=[missing, replacement, replacement]) as open_process,
        ):
            with self.assertRaises(ProcessNotFoundError):
                ProcessMemory("MegaBonk.exe")
            now += 0.25
            with self.assertRaises(ProcessNotFoundError):
                ProcessMemory("megabonk.exe")
            now += 0.25
            with ProcessMemory("MegaBonk.exe"), ProcessMemory("megabonk.exe"):
                pass
        self.assertEqual(open_process.call_args_list, [call("MegaBonk.exe"), call("MegaBonk.exe"), call(4321)])

    def test_module_base_is_resolved_once_per_module(self) -> None:
        # `module_from_name` enumerates the whole module list -- ~3.4 ms live,
        # against ~0.004 ms for a read -- so the fast combat pair must not pay
        # it per call. Distinct names must still each resolve.
        calls: list[str] = []

        def lookup(_handle, name):
            calls.append(name)
            return types.SimpleNamespace(lpBaseOfDll=0x10000000 + len(calls))

        reader = ProcessMemory("fake.exe", _pm=FakePymem({}), _module_from_name=lookup)

        first = reader.module_base_address("GameAssembly.dll")
        self.assertEqual(reader.module_base_address("GameAssembly.dll"), first)
        self.assertEqual(reader.module_offset("GameAssembly.dll", 0x10), first + 0x10)
        self.assertEqual(calls, ["GameAssembly.dll"])

        self.assertNotEqual(reader.module_base_address("UnityPlayer.dll"), first)
        self.assertEqual(calls, ["GameAssembly.dll", "UnityPlayer.dll"])

    def test_module_base_cache_is_dropped_when_the_handle_changes(self) -> None:
        # ASLR re-bases per launch, so a cached base must never outlive the
        # handle it was resolved against.
        bases = iter([0x10000000, 0x20000000])
        reader = ProcessMemory(
            "fake.exe",
            _pm=FakePymem({}),
            _module_from_name=lambda _handle, _name: types.SimpleNamespace(
                lpBaseOfDll=next(bases)
            ),
        )

        self.assertEqual(reader.module_base_address("GameAssembly.dll"), 0x10000000)

        reader._pm.process_handle = object()  # a reattach to a restarted process

        self.assertEqual(reader.module_base_address("GameAssembly.dll"), 0x20000000)

    def test_close_drops_the_module_base_cache(self) -> None:
        reader = self.create_reader({})
        reader.module_base_address("GameAssembly.dll")

        reader.close()

        self.assertEqual(reader._base_cache, {})

    def test_read_float_decodes_little_endian_float(self) -> None:
        reader = self.create_reader({0x4000: struct.pack("<f", 1.25)})

        self.assertAlmostEqual(reader.read_float(0x4000), 1.25)

    def test_read_bytes_raises_memory_error_on_missing_data(self) -> None:
        reader = self.create_reader({})

        with self.assertRaises(MemoryReadError):
            reader.read_bytes(0x9999, 4)


if __name__ == "__main__":
    unittest.main()
