"""Exercise the Windows process check without modifying any real profile."""
from contextlib import ExitStack
import ctypes
import multiprocessing
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from infra import data_storage


def _wait_for_exit(stop):
    stop.wait(20)


@unittest.skipUnless(os.name == 'nt', 'Windows process enumeration')
class StorageProcessGuardTests(unittest.TestCase):
    def check(self, rows, *, children=(43,), discovery_error=None, snapshot=900):
        """Rows are (PID, parent PID, executable path, inspection failure)."""
        position = -1

        def advance(handle, pointer):
            nonlocal position
            position += 1
            if position >= len(rows):
                return False
            pid, parent, path, _ = rows[position]
            pointer._obj.th32ProcessID = pid
            pointer._obj.th32ParentProcessID = parent
            pointer._obj.szExeFile = Path(path).name
            return True

        by_pid = {row[0]: row for row in rows}

        def open_process(access, inherit, pid):
            return 0 if by_pid[pid][3] == 'open' else pid

        def query_path(handle, flags, buffer, size):
            if by_pid[handle][3] == 'query':
                return False
            buffer.value = by_pid[handle][2]
            return True

        kernel = SimpleNamespace(
            CreateToolhelp32Snapshot=Mock(return_value=snapshot),
            Process32FirstW=Mock(side_effect=advance),
            Process32NextW=Mock(side_effect=advance),
            OpenProcess=Mock(side_effect=open_process),
            QueryFullProcessImageNameW=Mock(side_effect=query_path),
            CloseHandle=Mock(return_value=True),
        )
        with ExitStack() as stack:
            stack.enter_context(patch.object(ctypes, 'WinDLL', return_value=kernel))
            stack.enter_context(patch.object(data_storage.os, 'getpid', return_value=42))
            stack.enter_context(patch.object(data_storage.os, 'getppid', return_value=41))
            stack.enter_context(patch.object(multiprocessing, 'active_children',
                return_value=[SimpleNamespace(pid=pid) for pid in children],
                side_effect=discovery_error))
            result = data_storage._running_process_from_installation(Path('C:/scanner'))
        return result, kernel

    def test_launcher_gui_sampler_and_disk_worker_are_own_processes(self):
        path = 'C:/scanner/BonkScanner.exe'
        rows = [(41, 1, path, None), (42, 41, path, None),
                (43, 42, path, None), (44, 42, path, None)]
        result, kernel = self.check(rows, children=(43, 44))
        self.assertIs(result, False)
        kernel.OpenProcess.assert_not_called()
        kernel.CloseHandle.assert_called_once_with(900)

    def test_own_worker_does_not_hide_a_competing_instance(self):
        path = 'C:/scanner/BonkScanner.exe'
        result, kernel = self.check([(43, 42, path, None), (80, 1, path, None)])
        self.assertIs(result, True)
        kernel.OpenProcess.assert_called_once_with(0x1000, False, 80)
        self.assertEqual(kernel.CloseHandle.call_count, 2)

    def test_unregistered_child_of_gui_still_counts_as_a_competing_instance(self):
        result, kernel = self.check([(80, 42, 'C:/scanner/BonkScanner.exe', None)])
        self.assertIs(result, True)
        kernel.OpenProcess.assert_called_once_with(0x1000, False, 80)

    def test_another_installation_does_not_block(self):
        result, _ = self.check([(80, 1, 'C:/different/BonkScanner.exe', None)])
        self.assertIs(result, False)

    def test_cannot_inspect_unowned_process_is_unknown(self):
        for failure in ('open', 'query'):
            with self.subTest(failure=failure):
                result, kernel = self.check([(80, 1, 'C:/scanner/BonkScanner.exe', failure)])
                self.assertIsNone(result)
                kernel.CloseHandle.assert_any_call(900)

    def test_child_discovery_failure_is_unknown(self):
        result, kernel = self.check([], discovery_error=OSError('cannot inspect children'))
        self.assertIsNone(result)
        kernel.OpenProcess.assert_not_called()
        kernel.CloseHandle.assert_called_once_with(900)

    def test_snapshot_failure_is_unknown(self):
        result, kernel = self.check([], snapshot=ctypes.c_void_p(-1).value)
        self.assertIsNone(result)
        kernel.CloseHandle.assert_not_called()

    def test_real_spawn_workers_are_registered_until_they_exit(self):
        context = multiprocessing.get_context('spawn')
        stop = context.Event()
        workers = [context.Process(target=_wait_for_exit, args=(stop,), daemon=True)
                   for _ in range(2)]
        try:
            for worker in workers:
                worker.start()
            pids = {worker.pid for worker in workers}
            self.assertTrue(pids <= data_storage._current_instance_process_ids())
            stop.set()
            for worker in workers:
                worker.join(10)
                self.assertEqual(worker.exitcode, 0)
            self.assertTrue(pids.isdisjoint(data_storage._current_instance_process_ids()))
        finally:
            stop.set()
            for worker in workers:
                if worker.pid is not None:
                    if worker.is_alive():
                        worker.terminate()
                        worker.join(5)
                    worker.close()


if __name__ == '__main__':
    unittest.main()
