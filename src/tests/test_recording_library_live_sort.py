"""Recording chooser sorting must survive the active recording lifecycle."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import textwrap
import unittest


class RecordingLibraryLiveSortTests(unittest.TestCase):
    def test_sort_changes_and_refreshes_with_live_recording(self):
        script = textwrap.dedent('''
            import os
            import src
            from dataclasses import replace
            from pathlib import Path
            from PySide6.QtCore import Qt
            from PySide6.QtWidgets import QApplication, QMainWindow, QTabWidget, QWidget
            from app import config
            from app.active_recording_feed import ActiveRecordingState, RECORDING, FINALIZED
            from app.vod_library import VodLibrary, RECORDING_SORT_CONFIG_KEY
            from infra.vod_storage import VodMetadata
            from projections.recording_sort import sort_recordings
            from ui.tabs.player_stats.recordings import RecordingsTab
            from ui.tabs.compare_runs.tab import CompareRunsTab

            app = QApplication([])
            config.save_config = lambda *_a, **_kw: True
            config.update_config = lambda *_a, **_kw: True
            config.user_config[RECORDING_SORT_CONFIG_KEY] = 'newest'
            vods = tuple(
                VodMetadata(Path(f'fake-run-{i}.jsonl').resolve(), f'Run {i}',
                            f'2026-10-2{i}T12:00:00', 10, duration, count)
                for i, (duration, count) in enumerate(((30, 1), (10, 8), (20, 4)))
            )
            library = VodLibrary(load_cached=lambda: vods, refresh_index=lambda: vods)
            disk_refreshes = []
            library.ensure_refresh = lambda: disk_refreshes.append(True)
            window = QMainWindow()
            tabs = QTabWidget(); tabs.addTab(QWidget(), 'Home'); window.setCentralWidget(tabs)
            rec = RecordingsTab(tabview=tabs, vod_library=library, window=lambda: window,
                                vod_recorder=lambda: None, is_active=lambda: True,
                                log=lambda *_a, **_kw: None)
            comp = CompareRunsTab(tabview=tabs, vod_library=library, is_active=lambda: True)
            rec.build(); comp.build(); rec.build_now(); comp.build_now()
            window.show()
            views = (rec, comp)
            frames = (rec._list_frame, comp._run_a_list_frame, comp._run_b_list_frame)
            refreshes = (rec.refresh_vods_list, comp.refresh_compare_runs_list)
            library.subscribe(invalidate=rec.invalidate_vods_list,
                              repaint=rec.refresh_vods_list,
                              live_repaint=lambda: rec.refresh_vods_list(refresh_index=False))
            library.subscribe(invalidate=comp.invalidate_compare_runs_list,
                              repaint=comp.refresh_compare_runs_list,
                              live_repaint=lambda: comp.refresh_compare_runs_list(refresh_index=False))

            def settle():
                for view in views:
                    tabs.setCurrentWidget(view._tab)
                    for _ in range(10000):
                        app.processEvents()
                        job = view._list_rows_job
                        if job is None or job._steps is None:
                            break
                    else:
                        raise AssertionError('refresh did not settle')

            def order(frame):
                return tuple(frame.item(i).data(Qt.UserRole) for i in range(frame.count())
                             if frame.item(i).data(Qt.UserRole))

            def expected(mode):
                return tuple(str(v.path) for v in sort_recordings(library.index, mode))

            def assert_order(paths):
                for frame in frames:
                    assert order(frame) == paths, (order(frame), paths)
                    assert not frame.signalsBlocked()

            def choose(mode):
                for view in views:
                    view._sort_combo.setCurrentIndex(view._sort_combo.findData(mode))
                settle()
                assert_order(expected(mode))
                for view in views:
                    assert view._list_signature[0] == mode

            settle()
            choose('oldest')
            choose('newest')
            original_rows = (dict(rec._list_rows_by_path),
                             dict(comp._list_rows['a']), dict(comp._list_rows['b']))
            selected = []
            for frame in frames:
                item = frame.item(1)
                blocked = frame.blockSignals(True)
                frame.setCurrentItem(item)
                frame.blockSignals(blocked)
                selected.append(item)

            live = ActiveRecordingState(vods[-1].path, vods[-1], (), 1, RECORDING)
            library._on_active_state(live)
            settle()
            for mode in ('oldest', 'longest', 'snapshots', 'newest', 'longest'):
                before = len(disk_refreshes)
                choose(mode)
                assert len(disk_refreshes) == before, 'sort rescanned disk'
                for _ in range(2):
                    for refresh in refreshes:
                        refresh()
                    settle()
                    assert_order(expected(mode))

            # Live updates deliberately keep the current order stable.
            frozen = expected('longest')
            live = replace(live, metadata=replace(live.metadata, duration_seconds=60),
                           revision=2)
            library._on_active_state(live)
            settle()
            assert_order(frozen)
            assert rec._list_rows_by_path[str(live.path)].metadata.duration_seconds == 60
            for side in ('a', 'b'):
                assert comp._list_rows[side][str(live.path)].metadata.duration_seconds == 60

            # Even when the last metadata did not change, finalization must
            # release the frozen ordering and remove the LIVE indicator.
            library._on_active_state(replace(live, status=FINALIZED, revision=3))
            settle()
            assert_order(expected('longest'))
            assert rec._list_rows_by_path == original_rows[0]
            assert comp._list_rows['a'] == original_rows[1]
            assert comp._list_rows['b'] == original_rows[2]
            for frame, item in zip(frames, selected):
                assert frame.currentItem() is item
            library._index = library.index
            library._active_state = None
            choose('snapshots')
            choose('oldest')
            os._exit(0)
        ''')
        environment = os.environ.copy()
        environment['QT_QPA_PLATFORM'] = 'offscreen'
        environment['BONKSCANNER_IGNORE_SHARED_STORAGE'] = '1'
        environment['PYTHONDONTWRITEBYTECODE'] = '1'
        root = Path(__file__).resolve().parents[2]
        environment['PYTHONPATH'] = os.pathsep.join((str(root.parent), str(root)))
        result = subprocess.run([sys.executable, '-B', '-c', script], cwd=root.parent,
                                env=environment, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
