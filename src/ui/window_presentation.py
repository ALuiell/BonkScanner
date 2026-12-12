"""Keep an opaque Windows top-level hidden until Qt has painted its contents."""
from PySide6.QtCore import QEvent, QTimer, Qt
from PySide6.QtWidgets import QApplication, QColorDialog, QFileDialog, QWidget


class _FirstPaintReveal(QTimer):
    """One native show cycle, including an early close or a missing paint."""

    def __init__(self, window: QWidget):
        super().__init__(window)
        self.setSingleShot(True)
        self.timeout.connect(self._finish)
        window.installEventFilter(self)
        # A minimized or occluded window may get no paint at all. Never
        # leave the user behind an invisible modal dialog in that case.
        self.start(350)
        window.setWindowOpacity(0.0)

    def eventFilter(self, watched, event):  # noqa: N802
        if event.type() == QEvent.Paint and self.interval() != 0:
            # Paint is delivered *before* the widget paints. Reveal on the
            # next turn, after Qt has also drawn the children.
            self.start(0)
        elif event.type() == QEvent.Hide:
            self._finish()
        return False

    def _finish(self):
        self.stop()
        window = self.parent()
        window.removeEventFilter(self)
        if window.windowOpacity() == 0.0:
            window.setWindowOpacity(1.0)
        self.deleteLater()


def reveal_after_paint(window: QWidget) -> None:
    """Called on non-spontaneous Show, before Qt maps the native window."""
    if (QApplication.platformName() != "windows" or not window.isWindow()
            or isinstance(window, (QFileDialog, QColorDialog))
            or window.testAttribute(Qt.WA_TranslucentBackground)
            or window.testAttribute(Qt.WA_DontShowOnScreen)
            or window.isMinimized() or window.windowOpacity() != 1.0):
        return
    _FirstPaintReveal(window)
