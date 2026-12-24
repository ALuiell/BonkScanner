"""Focused press-to-record editor for shortcut strings."""
import keyboard
from PySide6.QtCore import QEvent, Qt, Signal, QTimer, QVariantAnimation
from PySide6.QtGui import QColor, QKeySequence, QPainter
from PySide6.QtWidgets import QApplication, QWidget, QPushButton, QHBoxLayout, QGraphicsOpacityEffect

from core.shortcut_state import begin_capture, end_capture
from ui.i18n import tr


class _CaptureButton(QPushButton):
    def __init__(self, parent):
        super().__init__(parent)
        self.pulse = QVariantAnimation(self)
        self.pulse.setDuration(1100)
        self.pulse.setLoopCount(-1)
        self.pulse.setStartValue(1.0)
        self.pulse.setKeyValueAt(0.5, 0.35)
        self.pulse.setEndValue(1.0)
        self.pulse.valueChanged.connect(lambda _: self.update())

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.pulse.state() == QVariantAnimation.Running:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setOpacity(self.pulse.currentValue())
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor('#ffca62'))
            painter.drawEllipse(8 if self.text() else self.width() // 2 - 4,
                                self.height() // 2 - 4, 8, 8)


class ShortcutRecorder(QWidget):
    textChanged = Signal(str)
    editingFinished = Signal()

    def __init__(self, text='', parent=None):
        super().__init__(parent)
        self._text = text
        self._recording = False
        self._parts = []
        self._message = None
        self.accept_change = None
        self._held = set()
        self._finish = QTimer(self)
        self._finish.setSingleShot(True)
        self._finish.setInterval(150)
        self._finish.timeout.connect(self._commit)
        self.button = _CaptureButton(self)
        self.clear_button = QPushButton('×', self)
        self.clear_button.setFixedSize(22, 28)
        self.clear_button.setStyleSheet(
            'QPushButton { background: transparent; padding: 0; border: none; font-size: 16px; }'
            'QPushButton:hover, QPushButton:focus { color: #ffca62; }')
        self.button.setFixedSize(74, 30)
        self.button.setStyleSheet('padding: 0 3px;')
        self.setFixedSize(98, 30)
        self.button.setAutoDefault(False)
        self.clear_button.setAutoDefault(False)
        self.button.setAccessibleName(str(tr('Record shortcut')))
        self.clear_button.setAccessibleName(str(tr('Clear shortcut')))
        self.clear_button.setToolTip(str(tr('Clear shortcut')))
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        layout.addWidget(self.button, 1)
        layout.addWidget(self.clear_button)
        self.button.clicked.connect(self._toggle)
        self.clear_button.clicked.connect(self._clear)
        self._refresh()

    def text(self):
        return self._text

    def setText(self, text):
        self._stop()
        self._text = text
        self._refresh()

    def _refresh(self):
        label = ', '.join(self._parts) if self._recording else self._text
        label = label.upper() if label else ('' if self._recording else '—')
        hint = self._message or str(tr('Press a shortcut. Pause to finish or Esc to cancel.'))
        self.button.setToolTip((label + '\n' if label else '') + hint)
        self.button.setAccessibleDescription(self.button.toolTip())
        width = self.button.width() - (26 if self._recording else 10)
        self.button.setText('!' if self._message else
                            self.button.fontMetrics().elidedText(label, Qt.ElideMiddle, width))

    def _highlight(self, active):
        if active:
            self.button.setStyleSheet(
                'padding: 0 3px 0 18px; border: 1px solid #ffca62;'
                'background: #30281d; color: #ffdf99; border-radius: 6px;')
            self.button.pulse.start()
        else:
            self.button.pulse.stop()
            self.button.setStyleSheet('padding: 0 3px;')
        for peer in self.window().findChildren(ShortcutRecorder):
            if peer is self:
                continue
            if active:
                effect = QGraphicsOpacityEffect(peer)
                effect.setOpacity(0.48)
                peer.setGraphicsEffect(effect)
            else:
                peer.setGraphicsEffect(None)

    def _stop(self):
        if self._recording:
            QApplication.instance().removeEventFilter(self)
            self._finish.stop()
            self._held.clear()
            self._recording = False
            end_capture()
            self._highlight(False)
        self._parts = []
        self._message = None
        self._refresh()

    def _commit(self):
        if self._recording and self._parts and not self._message:
            self._apply(', '.join(self._parts))

    def _apply(self, value):
        if self.accept_change is not None and not self.accept_change(value):
            return False
        changed = value != self._text
        self._text = value
        self._stop()
        if changed:
            self.textChanged.emit(value)
        self.editingFinished.emit()
        return True

    def _toggle(self):
        if self._recording:
            if self._parts and not self._message:
                self._commit()
            else:
                self._stop()
            return
        self.button.setFocus()
        begin_capture()
        QApplication.instance().installEventFilter(self)
        self._highlight(True)
        self._recording = True
        self._parts = []
        self._refresh()

    def _clear(self):
        self._apply('')

    @staticmethod
    def _modifiers(mods):
        return [name for flag, name in ((Qt.ControlModifier, 'ctrl'), (Qt.AltModifier, 'alt'), (Qt.ShiftModifier, 'shift'), (Qt.MetaModifier, 'windows')) if mods & flag]

    def _append(self, base, mods):
        # keyboard.parse_hotkey uses these characters as structural separators.
        if base in ('+', ','):
            self._message = str(tr('Unsupported key — try another input'))
        else:
            self._message = None
            self._parts.append('+'.join(self._modifiers(mods) + [base]))
        self._refresh()

    def eventFilter(self, obj, event):
        if event.type() == QEvent.MouseButtonPress and obj is not self.button:
            self._stop()
            return False
        if obj is self.button and self._recording:
            if event.type() == QEvent.ShortcutOverride:
                event.accept()
                return True
            if event.type() == QEvent.FocusOut:
                self._stop()
            elif event.type() == QEvent.KeyPress:
                if event.isAutoRepeat():
                    return True
                self._finish.stop()
                key = event.key()
                self._held.add(key)
                if key == Qt.Key_Escape:
                    self._stop()
                    return True
                if key in (Qt.Key_Control, Qt.Key_Shift, Qt.Key_Alt, Qt.Key_Meta):
                    return True
                base = QKeySequence(key).toString(QKeySequence.PortableText).lower()
                if base:
                    self._append(keyboard.normalize_name(base), event.modifiers())
                else:
                    self._message = str(tr('Unsupported key — try another input'))
                    self._refresh()
                return True
            elif event.type() in (QEvent.KeyRelease, QEvent.MouseButtonRelease):
                if event.type() == QEvent.KeyRelease and event.isAutoRepeat():
                    return True
                token = event.key() if event.type() == QEvent.KeyRelease else event.button()
                if token in self._held:
                    self._held.remove(token)
                    if not self._held and self._parts and not self._message:
                        self._finish.start()
                    return True
            elif event.type() in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick):
                token = {Qt.MiddleButton: 'mouse_middle', Qt.BackButton: 'mouse4', Qt.ForwardButton: 'mouse5'}.get(event.button())
                if token:
                    self._finish.stop()
                    self._held.add(event.button())
                    self._append(token, event.modifiers())
                    return True
        return super().eventFilter(obj, event)

    def hideEvent(self, event):
        self._stop()
        super().hideEvent(event)
