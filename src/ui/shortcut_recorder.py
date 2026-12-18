"""Focused press-to-record editor for shortcut strings."""
import keyboard
from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QWidget, QPushButton, QHBoxLayout, QSizePolicy

from core.shortcut_state import begin_capture, end_capture
from ui.i18n import tr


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
        self.button = QPushButton(self)
        self.clear_button = QPushButton('×', self)
        self.clear_button.setFixedWidth(30)
        self.button.setMinimumWidth(80)
        self.button.setAutoDefault(False)
        self.clear_button.setAutoDefault(False)
        self.button.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.button.setAccessibleName(str(tr('Record shortcut')))
        self.clear_button.setAccessibleName(str(tr('Clear shortcut')))
        self.clear_button.setToolTip(str(tr('Clear shortcut')))
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addWidget(self.button, 1)
        layout.addWidget(self.clear_button)
        self.button.clicked.connect(self._toggle)
        self.clear_button.clicked.connect(self._clear)
        self.button.installEventFilter(self)
        self._refresh()

    def text(self):
        return self._text

    def setText(self, text):
        self._stop()
        self._text = text
        self._refresh()

    def _refresh(self):
        if self._recording:
            label = self._message or (str(tr('Done:')) + ' ' + ', '.join(self._parts))
        else:
            label = self._text.upper() if self._text else str(tr('Not assigned'))
        self.button.setToolTip(label + '\n' + str(tr('Click to record; click Done to finish. Escape cancels.')))
        self.button.setText(self.button.fontMetrics().elidedText(label, Qt.ElideMiddle, max(40, self.button.width() - 20)))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._refresh()

    def _stop(self):
        if self._recording:
            self._recording = False
            end_capture()
        self._parts = []
        self._message = None
        self._refresh()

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
            if self._parts:
                self._apply(', '.join(self._parts))
            else:
                self._stop()
            return
        begin_capture()
        self._recording = True
        self._parts = []
        self._refresh()
        self.button.setFocus()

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
        if obj is self.button and self._recording:
            if event.type() == QEvent.ShortcutOverride:
                event.accept()
                return True
            if event.type() == QEvent.FocusOut:
                self._stop()
            elif event.type() == QEvent.KeyPress:
                if event.isAutoRepeat():
                    return True
                key = event.key()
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
            elif event.type() == QEvent.MouseButtonPress:
                token = {Qt.MiddleButton: 'mouse_middle', Qt.BackButton: 'mouse4', Qt.ForwardButton: 'mouse5'}.get(event.button())
                if token:
                    self._append(token, event.modifiers())
                    return True
        return super().eventFilter(obj, event)

    def hideEvent(self, event):
        self._stop()
        super().hideEvent(event)
