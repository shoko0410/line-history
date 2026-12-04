import unittest
import threading
from datetime import datetime
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QTextCursor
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

    def test_korean_date_renders_with_restrictive_locale(self):
        class RestrictedDatetime(datetime):
            def strftime(self, format):
                format.encode('ascii')
                return super().strftime(format)

        result = page(0, 1)
        result['rows'][0]['time'] = int(datetime(2026, 1, 2, 13, 45).timestamp() * 1000)
        with patch('line_history_gui.datetime', RestrictedDatetime):
            self.render(result=result)
        text = self.window.transcript.toPlainText()
        self.assertIn('2026년 01월 02일', text)
        self.assertIn('13:45', text)
        self.assertIn('Message 0', text)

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

    def test_flat_transcript_keeps_cross_message_copy_and_receipt_clicks(self):
        result = page(0, 2)
        row = result['rows'][1]
        row['readCount'] = 1
        row['readers'] = [{'id': 'test-reader', 'name': 'Reader name'}]
        self.render(result=result)
        transcript = self.window.transcript
        first = transcript.document().find('Message 0')
        second = transcript.document().find('Message 1')
        cursor = QTextCursor(first)
        cursor.setPosition(second.selectionEnd(), QTextCursor.MoveMode.KeepAnchor)
        transcript.setTextCursor(cursor)
        transcript.setFocus()
        QTest.keySequence(transcript, QKeySequence(QKeySequence.StandardKey.Copy))
        copied = self.app.clipboard().text()
        self.assertIn('Message 0', copied)
        self.assertIn('Message 1', copied)
        self.app.clipboard().clear()
        receipt = transcript.document().find('읽음 1명')
        self.assertFalse(receipt.isNull())
        transcript.setTextCursor(receipt)
        transcript.ensureCursorVisible()
        self.app.processEvents()
        receipt.setPosition(receipt.selectionStart() + 2)
        point = transcript.cursorRect(receipt).center()
        self.assertEqual(transcript.anchorAt(point), 'receipt:1')
        QTest.mouseClick(transcript.viewport(), Qt.MouseButton.LeftButton,
                         Qt.KeyboardModifier.NoModifier, point)
        self.app.processEvents()
        dialog = self.window.reader_dialog
        self.assertIsNotNone(dialog)
        self.assertTrue(dialog.isVisible())
        self.assertIn('Reader name', dialog.reader_list.toPlainText())
        dialog.accept()

    def test_font_warmup_overlaps_connection_without_changing_visible_history(self):
        entered, release = threading.Event(), threading.Event()
        transcript = self.window.transcript
        transcript.setPlainText('Keep selected history')
        cursor = transcript.document().find('selected')
        transcript.setTextCursor(cursor)
        original = transcript.toHtml()
        def connect():
            entered.set()
            release.wait(3)
        self.window.backend.connect = connect
        self.window.backend.chats = lambda: []
        try:
            self.window.connect_line()
            self.assertTrue(entered.wait(1))
            for _ in range(100):
                self.app.processEvents()
                if self.window.fonts_warmed:
                    break
                QTest.qWait(10)
            self.assertTrue(self.window.fonts_warmed)
            self.assertTrue(self.window.busy)
            self.assertEqual(transcript.toHtml(), original)
            self.assertEqual(transcript.textCursor().selectedText(), 'selected')
            elapsed = self.window.font_warmup_ms
            self.window.warm_transcript_fonts()
            self.assertEqual(self.window.font_warmup_ms, elapsed)
        finally:
            release.set()
        for _ in range(100):
            self.app.processEvents()
            if not self.window.busy:
                break
            QTest.qWait(10)
        self.assertFalse(self.window.busy)

    def test_font_warmup_is_skipped_during_shutdown(self):
        self.window.closing = True
        try:
            self.window.warm_transcript_fonts()
            self.assertFalse(self.window.fonts_warmed)
            self.assertIsNone(self.window.font_warmup_ms)
        finally:
            self.window.closing = False


if __name__ == '__main__':
    unittest.main()
