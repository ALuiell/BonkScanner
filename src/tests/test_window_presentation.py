"""Exercise the native reveal lifecycle without mapping a desktop window."""
from unittest.mock import patch

import src  # noqa: F401
from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QApplication, QDialog

from ui.themes import _ThemeController
from ui.window_presentation import _FirstPaintReveal, reveal_after_paint


class Dialog(QDialog):
    opacity = 1.0

    def windowOpacity(self):
        return self.opacity

    def setWindowOpacity(self, value):
        self.opacity = value


def test_reveal_waits_for_paint_and_next_turn(qapp, qtbot):
    dialog = Dialog()
    controller = _ThemeController(qapp)
    try:
        with patch.object(QApplication, "platformName", return_value="windows"):
            controller.eventFilter(dialog, QEvent(QEvent.Show))
            controller.eventFilter(dialog, QEvent(QEvent.Show))
        assert dialog.opacity == 0.0
        gate, = dialog.findChildren(_FirstPaintReveal)
        assert gate.isActive() and gate.interval() > 0
        gate.eventFilter(dialog, QEvent(QEvent.Paint))
        assert dialog.opacity == 0.0
        qtbot.waitUntil(lambda: dialog.opacity == 1.0)
    finally:
        qapp.removeEventFilter(controller)
        controller.deleteLater()


def test_hide_cancels_old_reveal_and_missing_paint_fails_open(qtbot):
    dialog = Dialog()
    old = _FirstPaintReveal(dialog)
    old.eventFilter(dialog, QEvent(QEvent.Paint))
    old.eventFilter(dialog, QEvent(QEvent.Hide))
    assert not old.isActive() and dialog.opacity == 1.0
    new = _FirstPaintReveal(dialog)
    QApplication.processEvents()
    assert dialog.opacity == 0.0
    new.setInterval(1)
    qtbot.waitUntil(lambda: dialog.opacity == 1.0)


def test_reveal_preserves_custom_opacity_and_transparent_windows(qapp):
    dialog = Dialog()
    with patch.object(QApplication, "platformName", return_value="windows"):
        dialog.opacity = .7
        reveal_after_paint(dialog)
        assert dialog.opacity == .7
        dialog.opacity = 1.0
        dialog.setAttribute(Qt.WA_TranslucentBackground)
        reveal_after_paint(dialog)
        assert dialog.opacity == 1.0
        assert not dialog.findChildren(_FirstPaintReveal)
