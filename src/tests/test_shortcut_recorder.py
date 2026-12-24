import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import unittest
from PySide6.QtCore import Qt, QEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget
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

    def test_compact_capture_commits_once_after_release(self):
        finished = []
        self.widget.editingFinished.connect(lambda: finished.append(self.widget.text()))
        self.widget.clear_button.click()
        self.assertEqual(self.widget.button.text(), '—')
        self.assertLessEqual(self.widget.button.width(), 75)
        self.assertLessEqual(self.widget.button.height(), 30)
        self.start()
        self.assertEqual(self.widget.button.text(), '')
        QTest.keyPress(self.widget.button, Qt.Key_F6)
        self.assertFalse(self.widget._finish.isActive())
        QTest.keyRelease(self.widget.button, Qt.Key_F6)
        self.assertTrue(self.widget._finish.isActive())
        QTest.qWait(300)
        self.assertEqual(finished, ['', 'f6'])
        self.assertEqual(self.widget.button.text(), 'F6')
        self.assertFalse(capture_active())

    def test_next_step_pauses_timer_and_mouse_release_finishes(self):
        self.start()
        QTest.keyClick(self.widget.button, Qt.Key_F7, Qt.ControlModifier)
        self.assertTrue(self.widget._finish.isActive())
        QTest.mousePress(self.widget.button, Qt.MiddleButton)
        self.assertFalse(self.widget._finish.isActive())
        QTest.mouseRelease(self.widget.button, Qt.MiddleButton)
        QTest.qWait(300)
        self.assertEqual(self.widget.text(), 'ctrl+f7, mouse_middle')
        self.assertFalse(capture_active())

    def test_outside_click_and_escape_cancel_pending_commit(self):
        outside = QWidget()
        for cancel in ('click', 'escape'):
            self.start()
            QTest.keyClick(self.widget.button, Qt.Key_F9)
            if cancel == 'click':
                QTest.mouseClick(outside, Qt.LeftButton)
            else:
                QTest.keyClick(self.widget.button, Qt.Key_Escape)
            self.assertFalse(capture_active())
            self.assertFalse(self.widget._finish.isActive())
            self.assertEqual(self.widget.text(), 'old')

    def test_other_fields_dim_only_during_capture(self):
        peer = ShortcutRecorder('f8', self.widget)
        self.start()
        self.assertLess(peer.graphicsEffect().opacity(), 1.0)
        QTest.keyClick(self.widget.button, Qt.Key_Escape)
        self.assertIsNone(peer.graphicsEffect())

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
