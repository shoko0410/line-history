import sqlite3
import unittest

from line_history_backend import CHAT_LIST_SQL


class ChatListTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''
            CREATE TABLE _chat(_id TEXT PRIMARY KEY, _unreadCount INTEGER,
                               _lastUpdatedTime INTEGER, _lastMessage TEXT);
            CREATE TABLE _contact(_mid TEXT PRIMARY KEY, _displayNameOverridden TEXT, _displayName TEXT);
            CREATE TABLE _groupChat(_chatMid TEXT PRIMARY KEY, _chatName TEXT);
            CREATE TABLE _squareChat(_squareChatMid TEXT PRIMARY KEY, _name TEXT);
            CREATE TABLE _squareThread(_threadMid TEXT PRIMARY KEY, _chatMid TEXT);
            CREATE TABLE _message(_id TEXT PRIMARY KEY, _chatId TEXT, _createdTime INTEGER, _text TEXT);
            CREATE INDEX message_chat_time ON _message(_chatId,_createdTime);
        ''')

    def tearDown(self):
        self.db.close()

    def chat(self, chat_id, time=10):
        self.db.execute('INSERT INTO _chat VALUES(?,1,?,NULL)', (chat_id, time))

    def message(self, chat_id, text=None, time=10, message_id=None):
        message_id = message_id or 'message-' + chat_id
        self.db.execute('INSERT INTO _message VALUES(?,?,?,?)', (message_id, chat_id, time, text))

    def listing(self, offset=0):
        return [dict(row) for row in self.db.execute(CHAT_LIST_SQL + ' ?', (offset,))]

    def test_empty_records_excluded_but_unnamed_and_nontext_history_retained(self):
        for chat_id in ('empty-named', 'empty-thread', 'unnamed', 'attachment', 'unsent'):
            self.chat(chat_id)
        self.db.execute("INSERT INTO _contact VALUES('empty-named',NULL,'Contact')")
        self.db.execute("INSERT INTO _squareThread VALUES('empty-thread','parent')")
        self.message('unnamed', 'actual history')
        self.message('attachment')
        self.message('unsent')
        rows = self.listing()
        self.assertEqual({r['id'] for r in rows}, {'unnamed', 'attachment', 'unsent'})
        self.assertEqual(next(r['name'] for r in rows if r['id'] == 'unnamed'), 'unnamed')
        self.assertTrue(all(r['unread'] == 1 for r in rows))

    def test_contact_group_openchat_and_thread_names(self):
        for chat_id in ('contact', 'group', 'openchat', 'thread', 'orphan-thread'):
            self.chat(chat_id)
            self.message(chat_id)
        self.db.execute("INSERT INTO _contact VALUES('contact','My label','Original name')")
        self.db.execute("INSERT INTO _groupChat VALUES('group','Group name')")
        self.db.execute("INSERT INTO _squareChat VALUES('openchat','Open chat name')")
        self.db.execute("INSERT INTO _squareThread VALUES('thread','openchat')")
        self.db.execute("INSERT INTO _squareThread VALUES('orphan-thread','unknown-parent')")
        names = {r['id']: r['name'] for r in self.listing()}
        self.assertEqual(names, {'contact': 'My label', 'group': 'Group name',
                                 'openchat': 'Open chat name', 'thread': 'Open chat name · 스레드',
                                 'orphan-thread': 'orphan-thread'})

    def test_preview_uses_latest_message_with_deterministic_ties(self):
        self.chat('chat')
        self.message('chat', 'older', 1, 'a')
        self.message('chat', 'newer', 2, 'b')
        self.message('chat', 'latest at same time', 2, 'c')
        self.assertEqual(self.listing()[0]['latestText'], 'latest at same time')

    def test_pagination_applies_after_empty_record_filter(self):
        for i in range(501):
            chat_id = f'chat-{i:04}'
            self.chat(chat_id)
            self.message(chat_id)
        self.chat('empty', time=100)
        first, second = self.listing(), self.listing(500)
        self.assertEqual(len(first), 500)
        self.assertEqual(len(second), 1)
        self.assertFalse({r['id'] for r in first} & {r['id'] for r in second})
        self.assertEqual(second[0]['id'], 'chat-0500')


if __name__ == '__main__':
    unittest.main()
