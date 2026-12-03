import json
import unittest

from line_history_backend import message_readers, receipt_ranges
from line_history_gui import read_label, transcript_html


class ReceiptTests(unittest.TestCase):
    def event(self, kind, mid, member='reader'):
        return {'type': kind, 'param2': member, 'param3': str(mid)}

    def count(self, mid, history, mine='1', metadata=None):
        row = {'id': str(mid), 'mine': mine, 'metadata': metadata or {}}
        members = message_readers(row, receipt_ranges(json.dumps(history)))
        return len(members) if members is not None else None

    def test_join_read_leave_rejoin_boundaries_with_large_ids(self):
        base = 643312077532561837
        history = {'reader': [self.event(60, base), self.event(55, base + 4),
                              self.event(61, base + 5), self.event(60, base + 9),
                              self.event(55, base + 12)]}
        for offset, expected in [(0, 0), (1, 1), (5, 1), (6, 0), (9, 0), (10, 1), (12, 1), (13, 0)]:
            with self.subTest(offset=offset):
                self.assertEqual(self.count(base + offset, history), expected)

    def test_distinct_readers_and_read_without_join(self):
        history = {'a': [self.event(55, 10, 'a')],
                   'b': [self.event(60, 2, 'b'), self.event(55, 8, 'b')],
                   'c': [self.event(60, 2, 'c')]}
        self.assertEqual(self.count(8, history), 2)
        self.assertEqual(self.count(9, history), 1)
        self.assertEqual(self.count(11, history), 0)

    def test_unavailable_receipts_are_not_zero(self):
        for raw in (None, '', '{}', 'invalid', '[]', '{"reader":[{}]}',
                    '{"reader":[{"type":999,"param2":"reader","param3":"10"}]}'):
            with self.subTest(raw=raw):
                self.assertIsNone(receipt_ranges(raw))
        self.assertIsNone(message_readers({'id': '1', 'mine': '1', 'metadata': {}}, None))

    def test_incoming_and_unsent_do_not_show_receipts(self):
        history = {'a': [self.event(55, 10)]}
        self.assertIsNone(self.count(5, history, mine='0'))
        self.assertIsNone(self.count(5, history, metadata={'UNSENT': True}))
        self.assertEqual(read_label({'mine': '0', 'metadata': {}, 'readCount': 6}), '')
        self.assertEqual(read_label({'mine': '1', 'metadata': {'UNSENT': True}, 'readCount': 6}), '')

    def test_transcript_exposes_real_or_unavailable_receipts(self):
        row = {'time': 1796276394386, 'mine': '1', 'metadata': {}, 'text': '<hello>',
               'contentType': 0, 'senderName': 'Me', 'readCount': 6}
        rendered = transcript_html([row], 'Chat')
        self.assertIn('읽음 6명', rendered)
        self.assertIn('&lt;hello&gt;', rendered)
        row['readCount'] = None
        self.assertIn('읽음 정보 없음', transcript_html([row], 'Chat'))
        row['mine'] = '0'
        self.assertNotIn('읽음 정보', transcript_html([row], 'Chat'))

    def test_reader_identity_matches_intervals_without_duplicates(self):
        history = {'a': [self.event(55, 10, 'a')],
                   'b': [self.event(60, 4, 'b'), self.event(55, 8, 'b'),
                         self.event(60, 5, 'b'), self.event(55, 9, 'b')],
                   'c': [self.event(60, 12, 'c'), self.event(55, 15, 'c')]}
        ranges = receipt_ranges(json.dumps(history))
        row = {'id': '8', 'mine': '1', 'metadata': {}}
        self.assertEqual(message_readers(row, ranges), ['a', 'b'])
        row['id'] = '13'
        self.assertEqual(message_readers(row, ranges), ['c'])
        row['id'] = '16'
        self.assertEqual(message_readers(row, ranges), [])

    def test_only_available_outgoing_receipts_are_clickable(self):
        row = {'id': '643312077532561837', 'time': 1796276394386, 'mine': '1',
               'metadata': {}, 'text': '<hello>', 'contentType': 0, 'senderName': 'Me',
               'readCount': 0, 'readers': []}
        self.assertIn('href="receipt:643312077532561837"', transcript_html([row], 'Chat'))
        row['readers'] = None
        row['readCount'] = None
        self.assertNotIn('href="receipt:', transcript_html([row], 'Chat'))
        row['readers'] = [{'id': 'reader', 'name': '<name>'}]
        row['readCount'] = 1
        row['mine'] = '0'
        self.assertNotIn('href="receipt:', transcript_html([row], 'Chat'))


if __name__ == '__main__':
    unittest.main()
