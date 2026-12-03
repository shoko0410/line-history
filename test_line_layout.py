import unittest
from unittest.mock import patch

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from line_history_gui import HistoryWindow


def page(start, count=30):
    return {'rows': [
        {'id': str(i), 'time': 1796276394000 + i * 1000, 'mine': str(i % 2),
         'metadata': {}, 'text': f'Message {i}\n' + '長い日本語のメッセージ 내용 ' * 18,
         'senderName': 'Sender', 'contentType': 0, 'readCount': None, 'readers': None}
        for i in range(start, start + count)
    ], 'total': 100, 'unread': 1}


class LayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        with patch.object(HistoryWindow, 'connect_line', lambda _: None):
            self.window = HistoryWindow()
        self.window.show()
        QTest.qWait(60)

    def tearDown(self):
        self.window.close()
        for _ in range(100):
            self.app.processEvents()
            if self.window.allow_close:
                break
            QTest.qWait(10)
        self.assertTrue(self.window.allow_close)

    def render(self, chat_id='a', result=None, older=False):
        self.window.selected_id = chat_id
        self.window.show_history(chat_id, result or page(30), older)
        QTest.qWait(60)

    def test_new_document_and_refresh_start_at_latest_message(self):
        self.render()
        bar = self.window.transcript.verticalScrollBar()
        self.assertGreater(bar.maximum(), 0)
        self.assertEqual(bar.value(), bar.maximum())
        bar.setValue(bar.maximum() // 3)
        self.render(result=page(60))
        self.assertEqual(bar.value(), bar.maximum())
        self.assertTrue(self.window.transcript.textCursor().atEnd())

    def test_long_title_and_status_do_not_move_user_resized_splitter(self):
        self.window.splitter.setSizes([290, 890])
        QTest.qWait(30)
        original = self.window.splitter.sizes()
        self.window.title_label.setText('非常に長いチャット名 ' * 40)
        self.window.subtitle.setText('長い状態表示 ' * 40)
        self.window.connection_label.setText('connected ' * 50)
        self.render()
        self.assertEqual(self.window.splitter.sizes(), original)
        self.window.title_label.setText('Short')
        self.render('b', page(80))
        self.assertEqual(self.window.splitter.sizes(), original)
        self.window.resize(1300, 850)
        QTest.qWait(40)
        self.assertAlmostEqual(self.window.splitter.sizes()[0], original[0], delta=2)

    def test_older_page_keeps_existing_message_at_same_viewport_position(self):
        self.render(result=page(30))
        bar = self.window.transcript.verticalScrollBar()
        before = self.window.transcript.document().find('Message 40')
        self.window.transcript.setTextCursor(before)
        self.window.transcript.ensureCursorVisible()
        y = self.window.transcript.cursorRect(before).y()
        self.render(result=page(0), older=True)
        cursor = self.window.transcript.document().find('Message 40')
        self.assertFalse(cursor.isNull())
        self.assertAlmostEqual(self.window.transcript.cursorRect(cursor).y(), y, delta=3)

    def test_switching_chat_clears_search_and_stale_scroll_requests(self):
        self.render()
        self.window.open_find()
        self.window.find_input.setText('Message 30')
        self.window.model.replace([
            {'id': 'a', 'name': 'A', 'preview': '', 'unread': 1, 'updated': 0},
            {'id': 'b', 'name': 'B', 'preview': '', 'unread': 0, 'updated': 0},
        ])
        with patch.object(self.window, 'load_selected'):
            self.window.selection_changed(self.window.proxy.index(1, 0))
        self.assertFalse(self.window.find_bar.isVisible())
        self.window.show_history('b', page(60))
        self.window.show_history('b', page(90))
        QTest.qWait(80)
        self.assertEqual(self.window.messages[0]['id'], '90')
        bar = self.window.transcript.verticalScrollBar()
        self.assertEqual(bar.value(), bar.maximum())


if __name__ == '__main__':
    unittest.main()
