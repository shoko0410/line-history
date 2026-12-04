"""Native, selectable, read-only LINE history viewer."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from html import escape
import sys
from time import perf_counter
from urllib.parse import quote, unquote

import frida

from PySide6.QtCore import QAbstractListModel, QDir, QLockFile, QModelIndex, QPoint, QRect, QSize, QSortFilterProxyModel, QStandardPaths, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QIcon, QImage, QKeySequence, QPainter, QPixmap, QShortcut, QTextCursor, QTextDocument
from PySide6.QtWidgets import (
    QApplication, QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QListView, QMainWindow,
    QMessageBox, QPushButton, QSizePolicy, QSplitter, QStyledItemDelegate,
    QStyle, QTextBrowser, QTextEdit, QVBoxLayout, QWidget,
)

from line_history_backend import LineHistory


def message_body(row):
    if row["metadata"].get("UNSENT"):
        return "전송 취소된 메시지"
    if row["text"]:
        return row["text"]
    return {1: "[사진]", 2: "[동영상]", 3: "[음성 메시지]", 7: "[스티커]", 14: "[파일]"}.get(
        row["contentType"], "[본문 텍스트가 저장되지 않은 메시지]"
    )


def read_label(row):
    if str(row["mine"]) != "1" or row["metadata"].get("UNSENT"):
        return ""
    count = row.get("readCount")
    return f"읽음 {count}명" if count is not None else "읽음 정보 없음"


def transcript_html(rows, chat_name):
    """One document lets the user select across bubbles, dates and sender names."""
    parts = ['<html><body style="font-family:\'Malgun Gothic\'; font-size:11pt; color:#253345;">']
    day = None
    for row in rows:
        stamp = datetime.fromtimestamp(row["time"] / 1000)
        date = f"{stamp.year:04d}년 {stamp.month:02d}월 {stamp.day:02d}일"
        if day != date:
            parts.append(f'<p align="center" style="color:#84929f;font-size:9pt;margin-top:24px;margin-bottom:20px;">{date}</p>')
            day = date
        mine = str(row["mine"]) == "1"
        sender = "나" if mine else (row["senderName"] or chat_name)
        body = escape(message_body(row)).replace("\n", "<br>")
        if row["metadata"].get("UNSENT"):
            body = f'<i style="color:#8996a3;">{body}</i>'
        color = "#d9f4e8" if mine else "#ffffff"
        alignment = "right" if mine else "left"
        info = escape(read_label(row))
        if info and row.get('readers') is not None:
            target = 'receipt:' + quote(row['id'], safe='')
            info = f'<a href="{escape(target, quote=True)}" style="color:#16845d;text-decoration:underline;">{info}</a>'
        meta = stamp.strftime("%H:%M") + (" &nbsp;·&nbsp; " + info if info else "")
        # One two-column table per message, not a table inside another table.
        # The blank column spans all rows so sender, bubble and receipt align.
        gap = '<td rowspan="3" width="20%"></td>'
        sender_cell = (f'<td width="80%" align="{alignment}" '
                       f'style="color:#687d8a;font-size:9pt;padding-bottom:6px;">{escape(sender)}</td>')
        parts.append('<table width="100%" cellspacing="0" cellpadding="0"><tr>'
                     + (gap + sender_cell if mine else sender_cell + gap)
                     + f'</tr><tr><td bgcolor="{color}" style="padding:15px;">{body}</td></tr>'
                     + f'<tr><td align="{alignment}" style="font-size:8pt;color:#8394a0;padding-top:6px;padding-bottom:18px;">{meta}</td></tr>'
                     + '</table>')
    if not rows:
        parts.append('<p align="center" style="color:#84929f;">이 PC에 저장된 메시지가 없습니다.</p>')
    parts.append('</body></html>')
    return ''.join(parts)


class ChatModel(QAbstractListModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.chats = []

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.chats)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        chat = self.chats[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return chat["name"] + " " + chat["preview"]
        if role == Qt.ItemDataRole.UserRole:
            return chat
        return None

    def replace(self, chats):
        self.beginResetModel()
        self.chats = chats
        self.endResetModel()


class ChatDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return QSize(300, 88)

    def paint(self, painter, option, index):
        chat = index.data(Qt.ItemDataRole.UserRole)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = option.rect.adjusted(7, 3, -7, -3)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#e6f5ed" if selected else "#f5f8fa" if hovered else "#ffffff"))
        painter.drawRoundedRect(r, 12, 12)
        avatar = QRect(r.left() + 12, r.top() + 17, 44, 44)
        palette = ("#e4edf9", "#f2e8f7", "#e1f2ec", "#f8eddf")
        painter.setBrush(QColor(palette[sum(map(ord, chat['id'])) % len(palette)]))
        painter.drawRoundedRect(avatar, 16, 16)
        painter.setPen(QColor("#61768b"))
        painter.setFont(QFont("Malgun Gothic", 14, QFont.Weight.DemiBold))
        initials = chat["name"].lstrip("【[ ")[:1]
        painter.drawText(avatar, Qt.AlignmentFlag.AlignCenter, initials)
        x, width = avatar.right() + 12, r.width() - 86
        painter.setFont(QFont("Malgun Gothic", 10, QFont.Weight.DemiBold))
        painter.setPen(QColor("#203648"))
        name = painter.fontMetrics().elidedText(chat["name"], Qt.TextElideMode.ElideRight, max(10, width - 48))
        painter.drawText(QRect(x, r.top() + 16, width - 40, 24), Qt.AlignmentFlag.AlignVCenter, name)
        painter.setFont(QFont("Malgun Gothic", 8))
        painter.setPen(QColor("#8b9aa6"))
        date = datetime.fromtimestamp(chat["updated"] / 1000).strftime("%m/%d") if chat["updated"] else ""
        painter.drawText(QRect(r.right() - 50, r.top() + 17, 40, 20), Qt.AlignmentFlag.AlignRight, date)
        painter.setFont(QFont("Malgun Gothic", 9))
        preview = chat["preview"].replace("\n", " ") or "저장된 대화 보기"
        painter.setPen(QColor("#7a8d9b"))
        painter.drawText(QRect(x, r.top() + 44, max(10, width - 38), 22), Qt.AlignmentFlag.AlignVCenter,
                         painter.fontMetrics().elidedText(preview, Qt.TextElideMode.ElideRight, max(10, width - 38)))
        if chat["unread"]:
            badge = QRect(r.right() - 42, r.top() + 44, 32, 22)
            painter.setBrush(QColor("#159765"))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(badge, 10, 10)
            painter.setPen(QColor("#ffffff"))
            painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, str(chat["unread"]) if chat["unread"] < 100 else "99+")
        painter.restore()


STYLE = """
QMainWindow { background:#f3f6f9; }
QWidget { color:#25384a; font-family:'Malgun Gothic'; font-size:10pt; }
QFrame#sidebar, QFrame#header { background:white; border:none; }
QLabel#brand { font-size:19pt; font-weight:700; color:#183f32; }
QLabel#eyebrow { color:#149462; font-size:8pt; font-weight:700; letter-spacing:2px; }
QLabel#title { font-size:17pt; font-weight:700; }
QLabel#muted { color:#8394a0; font-size:9pt; }
QLabel#chip { background:#e6f5ed; color:#16845d; padding:5px 11px; border-radius:10px; font-size:9pt; }
QLabel#error { background:#fff0ed; color:#a24436; padding:12px; border-radius:8px; }
QLineEdit { background:#f1f5f7; border:1px solid #edf1f4; padding:11px 13px; border-radius:10px; selection-background-color:#b4e7d0; }
QLineEdit:focus { border:1px solid #52ad87; }
QListView { background:white; border:none; outline:none; }
QPushButton { background:white; border:1px solid #dce5ea; border-radius:9px; padding:8px 14px; color:#476072; }
QPushButton:hover { background:#edf7f2; border-color:#b1d7c5; }
QPushButton:disabled { color:#b3bec7; border-color:#e6ecf0; }
QTextBrowser { background:#f1f5f8; border:none; padding:16px 25px; selection-background-color:#a8dcc5; selection-color:#163b2c; }
QSplitter::handle { background:#e7edf1; width:1px; }
QScrollBar:vertical { background:transparent; width:9px; margin:3px; }
QScrollBar::handle:vertical { background:#c8d4dc; border-radius:3px; min-height:28px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height:0px; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background:transparent; }
"""


def app_icon():
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.GlobalColor.transparent)
    p = QPainter(pixmap)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#159765"))
    p.drawRoundedRect(2, 2, 60, 60, 18, 18)
    p.setBrush(QColor("white"))
    p.drawRoundedRect(14, 16, 36, 27, 9, 9)
    p.drawPolygon([QPoint(22, 40), QPoint(22, 51), QPoint(34, 40)])
    p.end()
    return QIcon(pixmap)


class ReadersDialog(QDialog):
    def __init__(self, row, parent):
        super().__init__(parent)
        self.setWindowTitle('메시지를 읽은 사람')
        self.resize(460, 490)
        self.setMinimumSize(360, 320)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 18)
        layout.setSpacing(12)
        readers = row['readers']
        layout.addWidget(QLabel(f'읽은 사람 {len(readers)}명', objectName='title'))
        stamp = datetime.fromtimestamp(row['time'] / 1000).strftime('%Y-%m-%d %H:%M')
        note = QLabel(f'{stamp}에 보낸 메시지 · 로컬 읽음 기록 기준', objectName='muted')
        note.setWordWrap(True)
        layout.addWidget(note)
        self.reader_list = QTextBrowser()
        self.reader_list.setAccessibleName('메시지를 읽은 사람 목록')
        self.reader_list.setOpenLinks(False)
        self.reader_list.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse |
                                               Qt.TextInteractionFlag.TextSelectableByKeyboard)
        entries = []
        for reader in readers:
            name = reader['name'] or '이름 정보 없음'
            entries.append(f'<p style="margin-bottom:18px;"><b>{escape(name)}</b><br>'
                           f'<span style="font-size:8pt;color:#8394a0;">{escape(reader["id"])}</span></p>')
        self.reader_list.setHtml(''.join(entries) if entries else '<p>이 메시지의 읽음 기록이 없습니다.</p>')
        layout.addWidget(self.reader_list, 1)
        footer = QLabel('연락처에 저장된 이름이며, 현재 그룹 참여자와 다를 수 있습니다.', objectName='muted')
        footer.setWordWrap(True)
        layout.addWidget(footer)
        close_button = QPushButton('닫기')
        close_button.clicked.connect(self.accept)
        layout.addWidget(close_button, alignment=Qt.AlignmentFlag.AlignRight)


class HistoryWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("LINE History · 읽기 전용")
        self.setWindowIcon(app_icon())
        self.resize(1180, 810)
        self.setMinimumSize(820, 520)
        self.setStyleSheet(STYLE)
        self.backend = LineHistory()
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="line-reader")
        self.pending = None
        self.done_callback = None
        self.busy = False
        self.closing = False
        self.allow_close = False
        self.selected_id = None
        self.messages = []
        self.total = 0
        self.reader_dialog = None
        self.find_matches = []
        self.find_index = -1
        self.document_generation = 0
        self.fonts_warmed = False
        self.font_warmup_ms = None
        self.model = ChatModel(self)
        self.proxy = QSortFilterProxyModel(self)
        self.proxy.setSourceModel(self.model)
        self.proxy.setFilterCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.build_ui()
        self.timer = QTimer(self)
        self.timer.setInterval(40)
        self.timer.timeout.connect(self.poll)
        self.timer.start()
        QTimer.singleShot(100, self.connect_line)

    def build_ui(self):
        split = QSplitter()
        self.splitter = split
        split.setChildrenCollapsible(False)
        self.setCentralWidget(split)
        sidebar = QFrame(objectName="sidebar")
        sidebar.setMinimumWidth(240)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(18, 24, 18, 14)
        side.setSpacing(9)
        side.addWidget(QLabel("LOCAL / READ ONLY", objectName="eyebrow"))
        side.addWidget(QLabel("LINE History", objectName="brand"))
        side.addWidget(QLabel("대화는 그대로, 읽음 상태도 그대로", objectName="muted"))
        self.search = QLineEdit()
        self.search.setPlaceholderText("대화 이름 또는 내용 검색")
        self.search.setClearButtonEnabled(True)
        self.search.setAccessibleName("대화 검색")
        side.addSpacing(12)
        side.addWidget(self.search)
        self.chat_list = QListView()
        self.chat_list.setModel(self.proxy)
        self.chat_list.setItemDelegate(ChatDelegate(self.chat_list))
        self.chat_list.setUniformItemSizes(True)
        self.chat_list.setMouseTracking(True)
        self.chat_list.setVerticalScrollMode(QListView.ScrollMode.ScrollPerPixel)
        self.chat_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.chat_list.setAccessibleName("저장된 대화 목록")
        side.addWidget(self.chat_list, 1)
        self.connection_label = QLabel("LINE 연결 확인 중", objectName="muted")
        side.addWidget(self.connection_label)
        split.addWidget(sidebar)
        right = QWidget()
        right.setMinimumWidth(0)
        layout = QVBoxLayout(right)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        header = QFrame(objectName="header")
        h = QVBoxLayout(header)
        h.setContentsMargins(28, 23, 28, 18)
        top = QHBoxLayout()
        self.title_label = QLabel("대화를 선택하세요", objectName="title")
        self.title_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.title_label.setMinimumWidth(0)
        top.addWidget(self.title_label, 1)
        top.addWidget(QLabel("읽기 전용", objectName="chip"))
        self.refresh_button = QPushButton("새로고침")
        self.reconnect_button = QPushButton("다시 연결")
        top.addWidget(self.refresh_button)
        top.addWidget(self.reconnect_button)
        h.addLayout(top)
        self.subtitle = QLabel("PC에 저장된 기록만 표시합니다", objectName="muted")
        h.addWidget(self.subtitle)
        layout.addWidget(header)
        self.error_label = QLabel(objectName="error")
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        layout.addWidget(self.error_label)
        toolbar = QHBoxLayout()
        toolbar.setContentsMargins(20, 12, 20, 4)
        self.older_button = QPushButton("이전 메시지 100개 더 보기")
        toolbar.addStretch()
        toolbar.addWidget(self.older_button)
        toolbar.addStretch()
        layout.addLayout(toolbar)
        self.find_bar = QFrame(objectName="header")
        find_layout = QHBoxLayout(self.find_bar)
        find_layout.setContentsMargins(24, 8, 24, 8)
        self.find_input = QLineEdit()
        self.find_input.setPlaceholderText("현재 불러온 대화에서 찾기")
        self.find_input.setAccessibleName("대화 내용 찾기")
        self.find_input.setClearButtonEnabled(True)
        self.find_count = QLabel("0 / 0", objectName="muted")
        self.find_previous = QPushButton("이전")
        self.find_next = QPushButton("다음")
        self.find_close = QPushButton("닫기")
        find_layout.addWidget(self.find_input, 1)
        for widget in (self.find_count, self.find_previous, self.find_next, self.find_close):
            find_layout.addWidget(widget)
        layout.addWidget(self.find_bar)
        self.find_bar.hide()
        self.transcript = QTextBrowser()
        self.transcript.setReadOnly(True)
        self.transcript.setOpenLinks(False)
        self.transcript.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse |
                                                Qt.TextInteractionFlag.TextSelectableByKeyboard |
                                                Qt.TextInteractionFlag.LinksAccessibleByMouse |
                                                Qt.TextInteractionFlag.LinksAccessibleByKeyboard)
        self.transcript.setAccessibleName("선택해서 복사할 수 있는 대화 이력")
        self.transcript.anchorClicked.connect(self.show_readers)
        layout.addWidget(self.transcript, 1)
        self.status = QLabel("연결 중…", objectName="muted")
        self.status.setContentsMargins(24, 10, 24, 12)
        layout.addWidget(self.status)
        for label in (self.subtitle, self.status, self.connection_label):
            label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            label.setMinimumWidth(0)
        split.addWidget(right)
        split.setSizes([340, 840])
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        self.search.textChanged.connect(self.proxy.setFilterFixedString)
        self.chat_list.selectionModel().currentChanged.connect(self.selection_changed)
        self.refresh_button.clicked.connect(self.refresh)
        self.reconnect_button.clicked.connect(self.connect_line)
        self.older_button.clicked.connect(self.load_older)
        self.find_input.textChanged.connect(self.update_find)
        self.find_previous.clicked.connect(lambda: self.move_find(-1))
        self.find_next.clicked.connect(lambda: self.move_find(1))
        self.find_close.clicked.connect(self.close_find)
        self.find_shortcuts = []
        for key, handler in ((QKeySequence.StandardKey.Find, self.open_find),
                             ("F3", lambda: self.move_find(1)),
                             ("Shift+F3", lambda: self.move_find(-1))):
            shortcut = QShortcut(QKeySequence(key), self)
            shortcut.activated.connect(handler)
            self.find_shortcuts.append(shortcut)
        for key, handler in (("Return", lambda: self.move_find(1)),
                             ("Shift+Return", lambda: self.move_find(-1)),
                             ("Escape", self.close_find)):
            shortcut = QShortcut(QKeySequence(key), self.find_bar)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(handler)
            self.find_shortcuts.append(shortcut)
        self.update_find()
        self.set_busy(False)

    def set_busy(self, busy):
        self.busy = busy
        for button in (self.refresh_button, self.reconnect_button):
            button.setEnabled(not busy)
        self.older_button.setEnabled(not busy and len(self.messages) < self.total)

    def submit(self, job, done):
        if self.busy or self.closing:
            return
        self.error_label.hide()
        self.set_busy(True)
        self.done_callback = done
        self.pending = self.executor.submit(job)

    def poll(self):
        if self.pending is None or not self.pending.done():
            return
        future, callback = self.pending, self.done_callback
        self.pending = None
        self.done_callback = None
        self.set_busy(False)
        if self.closing:
            try:
                future.result()
            except Exception as exc:
                self.closing = False
                self.show()
                self.error_label.setText(f'LINE 연결 정리에 실패해 앱을 종료하지 않았습니다: {exc}')
                self.error_label.show()
                return
            self.finish_close()
            return
        try:
            callback(future.result())
        except Exception as exc:
            self.error_label.setText(str(exc))
            self.error_label.show()
            self.status.setText("조회 실패 · 다시 연결하거나 새로고침하세요")
        current = self.chat_list.currentIndex()
        if not self.busy and current.isValid():
            self.selection_changed(current)

    def connect_line(self):
        self.status.setText("LINE의 로컬 데이터베이스에 연결하는 중…")
        def job():
            self.backend.connect()
            return self.backend.chats()
        def done(chats):
            self.model.replace(chats)
            self.connection_label.setText(f"연결됨 · 저장 기록이 있는 대화 {len(chats):,}개")
            preferred = next((c for c in chats if c['id'] == self.selected_id), None)
            if preferred is None:
                preferred = chats[0] if chats else None
            self.selected_id = None
            if preferred:
                self.choose_chat(preferred['id'])
            else:
                self.messages = []
                self.total = 0
                self.transcript.setPlainText("저장된 대화가 없습니다.")
        self.submit(job, done)
        if self.busy and not self.fonts_warmed:
            # The connection is already on the worker. Let the first window
            # paint finish, then prepare fonts on the GUI thread, not in SQL's
            # worker or by altering the visible transcript.
            QTimer.singleShot(0, self.warm_transcript_fonts)

    def warm_transcript_fonts(self):
        if self.fonts_warmed or self.closing:
            return
        started = perf_counter()
        document = QTextDocument()
        document.setDefaultFont(QFont('Malgun Gothic', 11))
        document.setTextWidth(600)
        document.setHtml(
            '<p>한글 대화 내용 日本語の会話 漢字かなカナ ABC 0123 🙌</p>'
            '<p style="font-size:9pt;">발신자 名前</p>'
            '<p style="font-size:8pt;">읽음 1명 既読 12:34</p>'
            '<p style="font-style:italic;">전송 취소 送信取消</p>'
        )
        scale = self.devicePixelRatioF()
        image = QImage(int(640 * scale), int(220 * scale), QImage.Format.Format_ARGB32_Premultiplied)
        image.setDevicePixelRatio(scale)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        try:
            document.drawContents(painter)
        finally:
            painter.end()
        self.font_warmup_ms = (perf_counter() - started) * 1000
        self.fonts_warmed = True

    def choose_chat(self, chat_id):
        for row, chat in enumerate(self.model.chats):
            if chat['id'] == chat_id:
                index = self.proxy.mapFromSource(self.model.index(row))
                if not index.isValid():
                    self.search.clear()
                    index = self.proxy.mapFromSource(self.model.index(row))
                self.chat_list.setCurrentIndex(index)
                self.chat_list.scrollTo(index)
                return

    def selection_changed(self, current, _previous=QModelIndex()):
        if not current.isValid() or self.busy or self.closing:
            return
        chat = current.data(Qt.ItemDataRole.UserRole)
        if chat['id'] == self.selected_id:
            return
        self.selected_id = chat['id']
        self.title_label.setText(chat['name'])
        self.title_label.setToolTip(chat['name'])
        self.close_find()
        self.load_selected()

    def load_selected(self):
        selected = self.selected_id
        self.status.setText("저장된 대화 조회 중…")
        self.submit(lambda: self.backend.history(selected), lambda value: self.show_history(selected, value))

    def open_find(self):
        selection = self.transcript.textCursor().selectedText()
        self.find_bar.show()
        if selection and len(selection) <= 200 and '\u2029' not in selection:
            self.find_input.setText(selection)
        self.update_find()
        self.find_input.setFocus()
        self.find_input.selectAll()

    def close_find(self):
        self.find_bar.hide()
        self.transcript.setExtraSelections([])
        self.find_matches = []
        self.find_index = -1
        cursor = self.transcript.textCursor()
        cursor.clearSelection()
        self.transcript.setTextCursor(cursor)
        self.transcript.setFocus()

    def update_find(self, _text=None):
        self.find_matches = []
        self.find_index = -1
        query = self.find_input.text()
        if self.find_bar.isVisible() and query:
            document = self.transcript.document()
            cursor = document.find(query, 0)
            while not cursor.isNull():
                self.find_matches.append(cursor)
                cursor = document.find(query, cursor)
        if self.find_matches:
            self.find_index = 0
        self.paint_find()

    def move_find(self, step):
        if not self.find_bar.isVisible():
            self.open_find()
            return
        if self.find_matches:
            self.find_index = (self.find_index + step) % len(self.find_matches)
            self.paint_find()

    def paint_find(self):
        count = len(self.find_matches)
        self.find_count.setText(f"{self.find_index + 1 if count else 0} / {count}")
        self.find_count.setToolTip("현재 불러온 메시지와 발신자·날짜·읽음 표시에 대해 검색합니다.")
        self.find_previous.setEnabled(bool(count))
        self.find_next.setEnabled(bool(count))
        highlights = []
        for index, cursor in enumerate(self.find_matches):
            highlight = QTextEdit.ExtraSelection()
            highlight.cursor = cursor
            highlight.format.setBackground(QColor("#f5bb62" if index == self.find_index else "#fff0b3"))
            highlight.format.setForeground(QColor("#263647"))
            highlights.append(highlight)
        self.transcript.setExtraSelections(highlights)
        if count:
            self.transcript.setTextCursor(self.find_matches[self.find_index])
            self.transcript.ensureCursorVisible()
        elif self.transcript.textCursor().hasSelection():
            cursor = self.transcript.textCursor()
            cursor.clearSelection()
            self.transcript.setTextCursor(cursor)

    def show_readers(self, url):
        if url.scheme() != 'receipt':
            return
        message_id = unquote(url.toString().split(':', 1)[1])
        row = next((r for r in self.messages if r['id'] == message_id), None)
        if row is None or not read_label(row) or row.get('readers') is None:
            return
        if self.reader_dialog is not None:
            self.reader_dialog.close()
        self.reader_dialog = ReadersDialog(row, self)
        self.reader_dialog.open()

    def show_history(self, selected, result, older=False):
        if selected != self.selected_id:
            return
        bar = self.transcript.verticalScrollBar()
        distance_from_bottom = bar.maximum() - bar.value()
        if older:
            old_document_size = self.transcript.document().characterCount()
            anchor = self.transcript.cursorForPosition(QPoint(20, 20))
            anchor_position = anchor.position()
            anchor_y = self.transcript.cursorRect(anchor).y()
        self.document_generation += 1
        generation = self.document_generation
        self.messages = result['rows'] + self.messages if older else result['rows']
        self.total = result['total']
        self.subtitle.setText(f"저장 기록 {len(self.messages):,} / {self.total:,}건   ·   미확인 {result['unread']}   ·   읽음 위치 유지 확인")
        self.status.setText("읽음 N명 클릭 → 읽은 사람 목록 · 드래그 / Ctrl+C 복사 · 로컬 읽음 기록 기준")
        chat_name = self.title_label.text()
        self.transcript.setHtml(transcript_html(self.messages, chat_name))
        self.older_button.setEnabled(len(self.messages) < self.total)
        # setHtml invalidates the document layout. Position only after Qt has
        # processed new geometry; moving a stale cursor can otherwise jump up.
        self.update_find()
        def settle_position():
            if self.closing or generation != self.document_generation:
                return
            self.transcript.document().documentLayout().documentSize()
            if self.find_bar.isVisible() and self.find_matches:
                self.transcript.ensureCursorVisible()
            elif older:
                document = self.transcript.document()
                anchor = QTextCursor(document)
                position = anchor_position + document.characterCount() - old_document_size
                anchor.setPosition(max(0, min(position, document.characterCount() - 1)))
                bar.setValue(bar.maximum() - distance_from_bottom)
                bar.setValue(bar.value() + self.transcript.cursorRect(anchor).y() - anchor_y)
            else:
                self.transcript.moveCursor(QTextCursor.MoveOperation.End)
                bar.setValue(bar.maximum())
        QTimer.singleShot(0, settle_position)
        for chat in self.model.chats:
            if chat['id'] == selected:
                chat['unread'] = result['unread']
                break
        self.chat_list.viewport().update()

    def load_older(self):
        if not self.messages:
            return
        first = self.messages[0]
        selected = self.selected_id
        self.submit(lambda: self.backend.history(selected, (first['time'], first['id'])),
                    lambda value: self.show_history(selected, value, older=True))

    def refresh(self):
        selected = self.selected_id
        def job():
            return self.backend.chats(), self.backend.history(selected) if selected else None
        def done(value):
            chats, history = value
            self.model.replace(chats)
            self.connection_label.setText(f"연결됨 · 저장 기록이 있는 대화 {len(chats):,}개")
            if selected:
                self.choose_chat(selected)
            if history:
                self.show_history(selected, history)
        self.submit(job, done)

    def closeEvent(self, event):
        if self.allow_close:
            event.accept()
            return
        event.ignore()
        if self.closing:
            return
        self.closing = True
        self.hide()
        # Serial cleanup runs after any outstanding query on the same worker.
        self.pending = self.executor.submit(self.backend.close)
        self.done_callback = self.finish_close

    def finish_close(self, _value=None):
        self.executor.shutdown(wait=False)
        self.timer.stop()
        self.allow_close = True
        self.close()
        app = QApplication.instance()
        if app.quitOnLastWindowClosed():
            app.quit()


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("LINE History")
    app.setStyle("Fusion")
    app.setFont(QFont("Malgun Gothic", 10))
    app.setWindowIcon(app_icon())
    directory = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation)
    QDir().mkpath(directory)
    instance_lock = QLockFile(directory + '/viewer.lock')
    instance_lock.setStaleLockTime(0)
    if not instance_lock.tryLock(0):
        QMessageBox.information(None, 'LINE History', '이미 실행 중인 LINE History 창을 사용하세요.')
        return 0
    window = HistoryWindow()
    window.show()
    try:
        return app.exec()
    finally:
        # Detach is complete before the last window closes. Release Frida's
        # host device manager as well, so packaged host threads cannot linger.
        frida.shutdown()
        instance_lock.unlock()


if __name__ == '__main__':
    sys.exit(main())
