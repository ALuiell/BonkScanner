"""Snowman and frozen goblin beside the Christmas tabs."""
from random import uniform

from PySide6.QtCore import QEvent, QRect, QSize, Qt
from PySide6.QtGui import QPainter, QPixmap
from PySide6.QtWidgets import QWidget


class SnowballPrank(QWidget):
    WIDTH, HEIGHT = 126, 50
    FRAME_COUNT = 34
    DURATION = 1.1
    THROW_INTERVAL = (20, 40)

    def __init__(self, tabs, decorations, sheet_path):
        super().__init__(tabs)
        self.setObjectName("christmasSnowballPrank")
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_NoSystemBackground)
        self.resize(self.WIDTH, self.HEIGHT)
        self.tabs = tabs
        self.bar = tabs.tabBar()
        self.decorations = decorations
        self.clock = decorations.animation
        self.sheet = QPixmap(str(sheet_path))
        if self.sheet.size() != QSize(1512, 600):
            raise ValueError("Expected a 6×6 snowball frame sheet with 252×100-pixel cells")
        self.frame = 0
        self.started = None
        self.due = self.clock.time + uniform(*self.THROW_INTERVAL)
        tabs.installEventFilter(self)
        self.bar.installEventFilter(self)
        self.hide()

    def place(self):
        bar = self.bar.geometry()
        right = self.tabs.width() - 16
        left = right - self.WIDTH
        room = max(bar.right() + 1, bar.left() + self.bar.sizeHint().width())
        self.setVisible(self.decorations.enabled and left >= room + 8 and self.bar.isVisible())
        if not self.isHidden():
            self.move(left, bar.center().y() - self.HEIGHT // 2 + 1)
            self.raise_()

    def eventFilter(self, watched, event):  # noqa: N802
        if event.type() in (QEvent.Resize, QEvent.Move, QEvent.Show, QEvent.Hide, QEvent.LayoutRequest):
            self.place()
        return super().eventFilter(watched, event)

    def throw(self):
        if self.isVisible():
            self._start_throw(self.clock.time)
            self.advance(self.started)

    def _start_throw(self, elapsed):
        self.started = elapsed
        self.due = elapsed + uniform(*self.THROW_INTERVAL)

    def advance(self, elapsed):
        if not self.isVisible():
            return
        if self.started is None and elapsed >= self.due:
            cycle = self.decorations.snow_cycle
            progress, _route = cycle.aurora(elapsed)
            trail = self.decorations.snow.aurora
            quiet_after = getattr(trail, "end", 1.5)
            if progress is None or progress >= quiet_after:
                self._start_throw(elapsed)
        frame = 0
        if self.started is not None:
            age = (elapsed - self.started) / self.DURATION
            if age < 1:
                frame = 1 + min(self.FRAME_COUNT - 2, int(max(0, age) * (self.FRAME_COUNT - 1)))
            else:
                self.started = None
        if frame != self.frame:
            self.frame = frame
            self.update()

    def paintEvent(self, _event):  # noqa: N802
        tile = QRect((self.frame % 6) * 252, (self.frame // 6) * 100, 252, 100)
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.SmoothPixmapTransform)
            painter.drawPixmap(self.rect(), self.sheet, tile)
