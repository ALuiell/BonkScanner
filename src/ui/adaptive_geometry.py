"""Geometry primitives for dense, width-constrained application controls.

Layouts negotiate from their allocated width. They never resize a parent,
restart a timer, or rebuild control widgets in response to a data update.
"""
from __future__ import annotations

from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtGui import QPainter, QTextDocument
from PySide6.QtWidgets import (
    QFrame, QLabel, QLayout, QPushButton, QScrollArea, QSizePolicy, QSpacerItem,
    QStyle, QStyleOptionButton, QWidget,
)


class AdaptiveRow(QLayout):
    """One row when it fits; wrap intact controls when the viewport is narrower.

    A stretch is local to its line. Widget stretch is useful for a search
    field or an eliding title; other controls keep their natural width.
    """
    def __init__(self, parent=None, *, spacing=6):
        super().__init__(parent)
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(spacing)
        self._items = []
        self._stretch = {}

    def addItem(self, item):
        self._items.append(item)

    def addWidget(self, widget, stretch=0, alignment=Qt.Alignment()):
        super().addWidget(widget)
        item = self._items[-1]
        self._stretch[id(item)] = max(0, stretch)
        if alignment:
            item.setAlignment(alignment)

    def addStretch(self, stretch=1):
        item = QSpacerItem(0, 0, QSizePolicy.Expanding, QSizePolicy.Minimum)
        self.addItem(item)
        self._stretch[id(item)] = max(1, stretch)

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index):
        if not 0 <= index < len(self._items):
            return None
        item = self._items.pop(index)
        self._stretch.pop(id(item), None)
        return item

    def expandingDirections(self):
        return Qt.Horizontal

    def hasHeightForWidth(self):
        return True

    def _visible(self):
        return [i for i in self._items if i.spacerItem() is not None or not i.isEmpty()]

    def minimumSize(self):
        size = QSize(0, 0)
        for item in self._visible():
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        return size + QSize(m.left() + m.right(), m.top() + m.bottom())

    def sizeHint(self):
        items = [i for i in self._visible() if i.spacerItem() is None]
        m = self.contentsMargins()
        return QSize(
            sum(i.sizeHint().width() for i in items)
            + self.spacing() * max(0, len(items) - 1) + m.left() + m.right(),
            max((i.sizeHint().height() for i in items), default=0) + m.top() + m.bottom(),
        )

    def heightForWidth(self, width):
        return self._layout(QRect(0, 0, width, 0), apply=False)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._layout(rect, apply=True)

    def _layout(self, rect, *, apply):
        m = self.contentsMargins()
        width = max(0, rect.width() - m.left() - m.right())
        spacing = max(0, self.spacing())
        rows = []
        row = []
        used = 0
        for item in self._visible():
            spacer = item.spacerItem() is not None
            flex = self._stretch.get(id(item), 0)
            if spacer:
                natural = 0
            else:
                # A flexible control starts at its minimum and receives free
                # space on the line, rather than driving wrap via its text.
                natural = item.minimumSize().width() if flex else item.sizeHint().width()
                natural = max(item.minimumSize().width(), min(width, natural))
            gap = spacing if row and not spacer and row[-1][0].spacerItem() is None else 0
            if row and not spacer and used + gap + natural > width:
                rows.append((row, used))
                row, used, gap = [], 0, 0
            row.append((item, natural, gap, flex))
            used += gap + natural
        if row:
            rows.append((row, used))
        y = rect.y() + m.top()
        for row, used in rows:
            available = max(0, width - used)
            weights = sum(entry[3] for entry in row)
            entries = []
            for item, natural, gap, flex in row:
                extra = available * flex // weights if weights else 0
                if item.spacerItem() is None:
                    extra = min(extra, max(0, item.maximumSize().width() - natural))
                w = natural + extra
                h = item.heightForWidth(w) if item.hasHeightForWidth() else item.sizeHint().height()
                h = max(item.minimumSize().height(), h)
                entries.append((item, w, h, gap))
            height = max((entry[2] for entry in entries), default=0)
            x = rect.x() + m.left()
            # A flexible field may reach its maximum before using its share.
            # Keep trailing actions at the right edge, including on wrapped rows.
            remaining = width - sum(w + gap for _, w, _, gap in entries)
            for item, w, h, gap in entries:
                x += gap
                if remaining > 0 and item.alignment() & Qt.AlignRight:
                    x += remaining
                    remaining = 0
                if apply:
                    item.setGeometry(QRect(x, y + (height - h) // 2, w, h))
                x += w
            y += height + spacing
        return max(0, y - rect.y() - (spacing if rows else 0) + m.bottom())


class AdaptiveToolbarViewport(QScrollArea):
    """A wrapped toolbar which scrolls only when even its rows cannot fit.

    The ordinary layout owns height-for-width. At tiny window heights the
    viewport may shrink, while the contents retain their usable row heights.
    """
    def __init__(self, layout, parent=None):
        super().__init__(parent)
        self.setFrameShape(QFrame.NoFrame)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        content = QWidget()
        content.setLayout(layout)
        self.setWidget(content)
        policy = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # A scrollbar left over from a narrow pane can itself force a second
        # row. Let Qt retry at full width when both bars could disappear.
        if (self.verticalScrollBarPolicy() == Qt.ScrollBarAsNeeded
                and self.verticalScrollBar().maximum() and self.widget() is not None):
            space = self.maximumViewportSize()
            if (space.width() >= self.widget().minimumWidth()
                    and self.heightForWidth(space.width()) <= space.height()):
                self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
                self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self.widget().layout().heightForWidth(max(0, width))

    def minimumSizeHint(self):
        # A single row remains usable, and the document can keep its own
        # minimum height even when the window has no room for the whole bar.
        return QSize(0, self.widget().layout().minimumSize().height())

    def sizeHint(self):
        return self.widget().layout().sizeHint()


class StableReadout(QLabel):
    """A single-line numeric/time readout with data-independent size hints."""
    def __init__(self, text, sample, *, padding=16):
        super().__init__(text)
        self._samples = sample if isinstance(sample, tuple) else (sample,)
        self._padding = padding
        self.setToolTip(text)

    def sizeHint(self):
        self.ensurePolished()
        base = super().sizeHint()
        samples = getattr(self, "_samples", ("",))
        margins = self.contentsMargins()
        metrics = self.fontMetrics()
        # QLabel reserves an automatic indent for framed labels (including
        # QSS padding). Font advance alone does not include that allowance.
        indent = self.indent()
        if indent < 0:
            indent = metrics.horizontalAdvance("x") if self.frameWidth() else 0
        padding = max(getattr(self, "_padding", 16),
                      margins.left() + margins.right() + 2 * self.margin() + indent + 2)
        width = max(metrics.size(Qt.TextSingleLine, str(s)).width() for s in samples)
        return QSize(width + padding, base.height())

    def minimumSizeHint(self):
        return self.sizeHint()

    def setText(self, text):
        super().setText(text)
        self.setToolTip(text)

    def paintEvent(self, event):
        # Keep the normal QLabel rendering (including rich A/B colours) for
        # values inside the envelope. An exceptional longer value must not
        # present a clipped number as if it were the complete value.
        if QLabel.sizeHint(self).width() <= self.width():
            super().paintEvent(event)
            return
        QFrame.paintEvent(self, event)
        text = self.text()
        if self.textFormat() == Qt.RichText:
            document = QTextDocument()
            document.setHtml(text)
            text = document.toPlainText()
        rect = self.contentsRect().adjusted(self.margin(), 0, -self.margin(), 0)
        painter = QPainter(self)
        try:
            painter.setFont(self.font())
            painter.setPen(self.palette().color(self.foregroundRole()))
            shown = self.fontMetrics().elidedText(text, Qt.ElideRight, max(0, rect.width()))
            painter.drawText(rect, self.alignment() | Qt.TextSingleLine, shown)
        finally:
            if painter.isActive():
                painter.end()


class StableButton(QPushButton):
    """Reserve the widest supported caption, including style-provided padding."""
    def __init__(self, text, samples):
        super().__init__(text)
        self._samples = tuple(samples)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)

    def sizeHint(self):
        self.ensurePolished()
        option = QStyleOptionButton()
        self.initStyleOption(option)
        fm = self.fontMetrics()
        samples = getattr(self, "_samples", (self.text(),))
        content = QSize(max(fm.horizontalAdvance(str(s)) for s in samples), fm.height())
        return self.style().sizeFromContents(QStyle.CT_PushButton, option, content, self)

    def minimumSizeHint(self):
        return self.sizeHint()


def retain_hidden_size(widget):
    policy = widget.sizePolicy()
    policy.setRetainSizeWhenHidden(True)
    widget.setSizePolicy(policy)


class ElidingValueLabel(QLabel):
    """Keep the exact value in text()/tooltip; never paint a clipped digit."""
    def __init__(self, text):
        super().__init__(text)
        self.setTextFormat(Qt.PlainText)
        self.setToolTip(text)

    def setText(self, text):
        super().setText(text)
        self.setToolTip(text)

    def minimumSizeHint(self):
        return QSize(0, super().minimumSizeHint().height())

    def sizeHint(self):
        # Resolve inherited stylesheet font before measuring either component.
        # QLabel may otherwise polish itself during the height query, making
        # the first width differ from every subsequent width.
        self.ensurePolished()
        return QSize(self.fontMetrics().horizontalAdvance("999,999"), super().sizeHint().height())

    def paintEvent(self, event):
        painter = QPainter(self)
        try:
            painter.setFont(self.font())
            painter.setPen(self.palette().color(self.foregroundRole()))
            rect = self.contentsRect()
            text = self.fontMetrics().elidedText(self.text(), Qt.ElideRight, rect.width())
            painter.drawText(rect, self.alignment() | Qt.TextSingleLine, text)
        finally:
            if painter.isActive():
                painter.end()
