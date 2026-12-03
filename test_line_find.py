import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from line_history_gui import HistoryWindow


class FindTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        with patch.object(HistoryWindow, 'connect_line', lambda self: None):
            self.window = HistoryWindow()
        self.window.show()
        self.window.activateWindow()
        self.window.transcript.setPlainText('Alpha 日本語 alpha\n다음 메시지 Alpha')
        self.window.transcript.setFocus()
        QTest.qWait(60)

    def tearDown(self):
        self.window.close()
        for _ in range(100):
            self.app.processEvents()
            if self.window.allow_close:
                break
            QTest.qWait(10)
        self.assertTrue(self.window.allow_close)

    def test_keyboard_navigation_wraps_in_both_directions(self):
        QTest.keySequence(self.window, QKeySequence('Ctrl+F'))
        self.assertTrue(self.window.find_bar.isVisible())
        self.window.find_input.setText('alpha')
        self.assertEqual(self.window.find_count.text(), '1 / 3')
        QTest.keyClick(self.window.find_input, Qt.Key.Key_Return)
        self.assertEqual(self.window.find_count.text(), '2 / 3')
        QTest.keyClick(self.window.find_input, Qt.Key.Key_Return)
        QTest.keyClick(self.window.find_input, Qt.Key.Key_Return)
        self.assertEqual(self.window.find_count.text(), '1 / 3')
        QTest.keyClick(self.window.find_input, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual(self.window.find_count.text(), '3 / 3')
        self.assertEqual(self.window.transcript.textCursor().selectedText(), 'Alpha')

    def test_unicode_no_match_clear_and_escape(self):
        self.window.open_find()
        self.window.find_input.setText('日本語')
        self.assertEqual(self.window.find_count.text(), '1 / 1')
        self.assertEqual(self.window.transcript.textCursor().selectedText(), '日本語')
        self.window.find_input.setText('없는검색결과')
        self.assertEqual(self.window.find_count.text(), '0 / 0')
        self.assertFalse(self.window.find_next.isEnabled())
        self.assertFalse(self.window.transcript.textCursor().hasSelection())
        self.window.find_input.clear()
        self.assertEqual(self.window.transcript.extraSelections(), [])
        QTest.keyClick(self.window.find_input, Qt.Key.Key_Escape)
        self.assertFalse(self.window.find_bar.isVisible())

    def test_refresh_recomputes_matches_in_new_document(self):
        self.window.open_find()
        self.window.find_input.setText('needle')
        self.window.selected_id = 'chat'
        row = {'id': '123', 'time': 1796276394386, 'mine': '0', 'metadata': {},
               'text': 'needle needle', 'senderName': 'Sender', 'contentType': 0,
               'readCount': None, 'readers': None}
        self.window.show_history('chat', {'rows': [row], 'total': 1, 'unread': 1})
        self.assertEqual(self.window.find_count.text(), '1 / 2')
        self.window.move_find(-1)
        self.assertEqual(self.window.find_count.text(), '2 / 2')
        self.assertEqual(self.window.transcript.textCursor().selectedText(), 'needle')


if __name__ == '__main__':
    unittest.main()
