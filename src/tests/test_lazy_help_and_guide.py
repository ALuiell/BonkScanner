from __future__ import annotations

import os
from concurrent.futures import Future
from threading import get_ident
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import src  # noqa: F401
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtWidgets import QApplication, QLabel, QWidget
from shiboken6 import isValid

from ui.dialogs import HelpDialog
from ui.guides import run_sample
from ui.guides.guides import QuickGuide
from app.guide_examples import RunExample


def test_example_indexes_powerups_only_when_needed_and_once_per_recording():
    vod = SimpleNamespace(powerup_history=None)
    first = RunExample("Example", 0, (), None, vod)
    second = RunExample("Other", 0, (), None, vod)
    with patch("app.guide_examples.PowerupProjection") as build:
        build.assert_not_called()
        projection = first.powerup_projection
        assert first.powerup_projection is projection
        build.assert_called_once_with(None)
        _ = second.powerup_projection
        assert build.call_count == 2


def test_help_loads_each_language_only_when_selected():
    app = QApplication.instance() or QApplication([])
    with patch.object(HelpDialog, "_load_help_text", return_value="Example help") as load:
        dialog = HelpDialog(None)
        tabs = dialog._help_tabs
        initial = tabs.currentIndex()
        assert load.call_count == 1
        for index in range(tabs.count()):
            tabs.setCurrentIndex(index)
        assert load.call_count == tabs.count()
        tabs.setCurrentIndex(initial)
        assert load.call_count == tabs.count()
        dialog.close()
    assert app is not None


def test_integration_guide_uses_saved_keys_and_routes_to_both_settings_pages():
    from app import config

    app = QApplication.instance() or QApplication([])
    owner = QWidget()
    with patch.multiple(config, HOTKEY="f8", TOGGLE_SKIP_CHEST_ANIMATION_HOTKEY="ctrl+f12"):
        guide = QuickGuide(owner, app=SimpleNamespace(), overlay_widgets=None, topic="game_hotkeys")
        actions = []
        guide.action_requested.connect(actions.append)
        assert "CTRL+F12" in {label.text() for label in guide.findChildren(QLabel)}
        guide.primary.click()
        guide.select("restart")
        guide.secondary.click()
        assert guide.topic == "background"
        labels = {label.text() for label in guide._pages["background"].findChildren(QLabel)}
        assert {"F8", "Alt+Tab"} <= labels
        guide.primary.click()
        assert actions == ["settings:hotkeys", "settings:restart"]
        guide.secondary.click()
        assert guide.topic == "access"
        guide.close()
    assert app is not None


def test_guide_builds_requested_page_first_and_reuses_it():
    app = QApplication.instance() or QApplication([])
    owner = QWidget()
    built = []

    def make_card(_dialog, topic):
        built.append(topic.key)
        return QWidget()

    with patch.object(QuickGuide, "_make_card", make_card):
        dialog = QuickGuide(owner, app=SimpleNamespace(), overlay_widgets=None, topic="restart")
        assert dialog.topic == "restart"
        assert built == ["restart"]
        dialog.select("welcome")
        dialog.select("restart")
        assert built == ["restart", "welcome"]
        dialog.close()
    owner.close()
    assert app is not None


def test_guide_shares_one_background_decode_and_prepares_timeline_only_on_demand(monkeypatch):
    monkeypatch.setattr(run_sample, "_sample", None)
    monkeypatch.setattr(run_sample, "_timeline", None)
    threads = []
    original = run_sample.load_run_example

    def read():
        threads.append(get_ident())
        return original()

    monkeypatch.setattr(run_sample, "load_run_example", read)
    sample = run_sample.request_run_example(timeline=False)
    assert run_sample.request_run_example(timeline=False) is sample
    example = sample.result(timeout=15)
    assert len(threads) == 1 and threads[0] != get_ident()
    assert example.live_snapshot.loot_actual
    assert "powerup_projection" not in vars(example)
    assert "timeline" not in vars(example)
    prepared = run_sample.request_run_example(timeline=True)
    assert prepared.result(timeout=15) is example
    assert run_sample.request_run_example(timeline=True) is prepared
    assert "powerup_projection" in vars(example)
    assert "timeline" in vars(example)
    model, axis = example.timeline
    assert model.count == len(example.snapshots) == len(axis.positions)
    assert len(threads) == 1


def test_pending_guide_preview_pauses_when_hidden_and_survives_reopening(monkeypatch):
    qt = QApplication.instance() or QApplication([])
    owner = QWidget()
    pending = Future()
    monkeypatch.setattr(run_sample, "_sample", pending)
    built = []

    def build(example, parent):
        built.append(example)
        return QWidget(parent)

    with patch("ui.guides.live_preview.LiveStatsGuidePreview", build):
        first = QuickGuide(owner, app=SimpleNamespace(), overlay_widgets=None, topic="live")
        first.setAttribute(Qt.WA_DeleteOnClose)
        first.show()
        qt.processEvents()
        preview = first.findChild(run_sample.RunPreview)
        preview._check_ready()
        assert preview._poll.isActive()
        first.close()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        assert not isValid(preview)

        dialog = QuickGuide(owner, app=SimpleNamespace(), overlay_widgets=None, topic="live")
        dialog.show()
        qt.processEvents()
        preview = dialog.findChild(run_sample.RunPreview)
        preview._check_ready()
        dialog.select("welcome")
        assert not preview._poll.isActive()
        pending.set_result("ready")
        qt.processEvents()
        assert not built
        dialog.select("live")
        qt.processEvents()
        assert built == ["ready"]
        assert not preview._poll.isActive()
        dialog.select("welcome")
        dialog.select("live")
        assert built == ["ready"]
        dialog.close()
    owner.close()
