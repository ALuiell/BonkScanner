import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import unittest
from PySide6.QtCore import Qt, QEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QFocusEvent
from core.shortcut_state import capture_active
from ui.shortcut_recorder import ShortcutRecorder

def setUpModule():
    global app
    app = QApplication.instance() or QApplication([])

class ShortcutRecorderTests(unittest.TestCase):
    def setUp(self):
        self.widget = ShortcutRecorder('old')
        self.widget.show()
        self.widget.activateWindow()
        app.processEvents()

    def tearDown(self):
        self.widget.close()
        app.processEvents()
        self.assertFalse(capture_active())

    def start(self):
        self.widget.button.click()
        self.assertTrue(capture_active())

    def test_sequence_and_cancel(self):
        self.start()
        QTest.keyClick(self.widget.button, Qt.Key_PageUp, Qt.ControlModifier)
        QTest.keyClick(self.widget.button, Qt.Key_Tab)
        self.widget.button.click()
        self.assertEqual(self.widget.text(), 'ctrl+page up, tab')
        self.start()
        QTest.keyClick(self.widget.button, Qt.Key_Escape)
        self.assertEqual(self.widget.text(), 'ctrl+page up, tab')
        self.assertFalse(capture_active())

    def test_mouse_and_rejection(self):
        self.start()
        QTest.mouseClick(self.widget.button, Qt.BackButton, Qt.ShiftModifier)
        self.widget.accept_change = lambda value: False
        self.widget.button.click()
        self.assertEqual(self.widget.text(), 'old')
        self.widget.accept_change = lambda value: True
        self.widget.button.click()
        self.assertEqual(self.widget.text(), 'shift+mouse4')
        self.widget.clear_button.click()
        self.assertEqual(self.widget.text(), '')

    def test_focus_loss_and_unsupported_key(self):
        self.start()
        QTest.keyClick(self.widget.button, Qt.Key_Comma)
        self.assertEqual(self.widget._parts, [])
        QApplication.sendEvent(self.widget.button, QFocusEvent(QEvent.FocusOut))
        self.assertEqual(self.widget.text(), 'old')
        self.assertFalse(capture_active())

    def test_hide_cancels(self):
        self.start()
        self.widget.hide()
        self.assertEqual(self.widget.text(), 'old')
        self.assertFalse(capture_active())

if __name__ == '__main__':
    unittest.main()
