import os
import threading
import time
import unittest
from unittest.mock import Mock, patch

import frida
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from line_history_backend import LineHistory
from line_history_gui import HistoryWindow
from line_history_lifecycle import TargetLease, process_image_path, reject_existing_agent


class BackendShutdownTests(unittest.TestCase):
    def test_script_unloads_before_session_and_lease_release(self):
        events = []
        backend = LineHistory()
        backend.agent = Mock()
        backend.session = Mock()
        backend.lease = Mock()
        backend.agent.unload.side_effect = lambda: events.append('unload')
        backend.session.detach.side_effect = lambda: events.append('detach')
        backend.lease.close.side_effect = lambda: events.append('release')
        backend.close()
        backend.close()
        self.assertEqual(events, ['unload', 'detach', 'release'])
        self.assertIsNone(backend.agent)
        self.assertIsNone(backend.session)

    def test_cleanup_failure_does_not_forget_live_session(self):
        backend = LineHistory()
        backend.agent = Mock()
        backend.session = Mock()
        backend.lease = Mock()
        backend.agent.unload.side_effect = RuntimeError('unload failed')
        with self.assertRaisesRegex(RuntimeError, 'unload failed'):
            backend.close()
        backend.session.detach.assert_not_called()
        backend.lease.close.assert_not_called()
        self.assertIsNotNone(backend.agent)

    def test_already_gone_script_and_target_can_close(self):
        backend = LineHistory()
        backend.agent = Mock()
        backend.session = Mock()
        backend.agent.unload.side_effect = frida.InvalidOperationError('gone')
        backend.session.detach.side_effect = frida.InvalidOperationError('gone')
        backend.close()
        self.assertIsNone(backend.session)

    def test_duplicate_target_reader_rejected_and_lease_reusable(self):
        first = TargetLease(os.getpid())
        try:
            with self.assertRaisesRegex(RuntimeError, '중복 연결'):
                TargetLease(os.getpid())
        finally:
            first.close()
        second = TargetLease(os.getpid())
        second.close()

    def test_nonexistent_process_fails_before_injection(self):
        with self.assertRaises(OSError):
            reject_existing_agent(0)

    def test_target_image_path_is_resolved_without_injection(self):
        from pathlib import Path
        self.assertTrue(Path(process_image_path(os.getpid())).is_file())
        with self.assertRaises(OSError):
            process_image_path(0)

    def test_old_runtime_rejected_before_attach(self):
        backend = LineHistory()
        with patch('line_history_backend.frida.__version__', '17.9.10'), \
             patch('line_history_backend.frida.get_local_device') as device:
            with self.assertRaisesRegex(RuntimeError, '17.30.1'):
                backend.connect()
            device.assert_not_called()

    def test_lightweight_process_lookup_still_rejects_unsupported_image(self):
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / 'LINE.exe'
            image.write_bytes(b'unsupported executable')
            device = Mock()
            device.enumerate_processes.return_value = [SimpleNamespace(name='LINE.exe', pid=123)]
            with patch('line_history_backend.frida.get_local_device', return_value=device), \
                 patch('line_history_backend.frida.__version__', '17.30.1'), \
                 patch('line_history_backend.process_image_path', return_value=str(image)):
                with self.assertRaisesRegex(RuntimeError, '지원되지 않는 LINE 버전'):
                    LineHistory().connect()
            device.enumerate_processes.assert_called_once_with()
            device.attach.assert_not_called()


class WindowShutdownTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def make_window(self):
        with patch.object(HistoryWindow, 'connect_line', lambda _: None):
            window = HistoryWindow()
        window.show()
        QTest.qWait(30)
        return window

    def wait_for(self, check):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            self.app.processEvents()
            if check():
                return
            QTest.qWait(10)
        self.fail('Window shutdown did not settle')

    def test_close_waits_for_pending_query_then_cleans_on_same_thread(self):
        window = self.make_window()
        entered, release = threading.Event(), threading.Event()
        events = []
        def query():
            entered.set()
            release.wait(2)
            events.append(('query', threading.get_ident()))
        def close():
            events.append(('close', threading.get_ident()))
        window.backend.close = close
        window.submit(query, lambda _: self.fail('Result callback during close'))
        self.assertTrue(entered.wait(1))
        window.close()
        self.assertFalse(window.allow_close)
        release.set()
        self.wait_for(lambda: window.allow_close)
        self.assertEqual([name for name, _ in events], ['query', 'close'])
        self.assertEqual(events[0][1], events[1][1])

    def test_close_error_keeps_window_alive_for_retry(self):
        window = self.make_window()
        window.backend.close = Mock(side_effect=RuntimeError('detach failed'))
        window.close()
        self.wait_for(lambda: not window.closing)
        self.assertFalse(window.allow_close)
        self.assertTrue(window.isVisible())
        self.assertIn('detach failed', window.error_label.text())
        window.backend.close = Mock()
        window.close()
        self.wait_for(lambda: window.allow_close)


if __name__ == '__main__':
    unittest.main()
