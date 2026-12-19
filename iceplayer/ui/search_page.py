"""Search: the box joined to the logo, and the results page that covers the playlist.

* ``SearchBox``    light-blue box that continues the logo's blue bar (same top and
                   bottom edge, measured from the drawn logo so it lines up at any
                   display scaling), with a faint magnifier and grey text.
* ``SearchPage``   results page in the playlist's place: "‹ 返回歌单", the tabs 歌曲 / 歌词,
                   and one-line rows in the playlist's own colours.
* ``SearchPanel``  connects them to the main window and the ``PlayerController``.

How it behaves (see ``exec-plans/active/搜索框界面方案.md``):

* Typing does nothing by itself (no work per key); **Enter searches** and shows the page.
  Enter again plays the selected result; after changing the text, Enter searches again.
  Searching never touches playback or the disk: tags and lyrics are read in a background
  thread (from the moment the box gets the focus) and the results are refreshed as
  they arrive.
* Playing a result (double-click / Enter) plays that playlist row (``play_path``); the
  page stays open with the song marked 正在播放 and the keyboard focus leaves the box, so
  Space is play/pause again. A lyric result starts at its line.
* "‹ 返回歌单", Esc or emptying the box closes the page. If a result was played the
  playlist scrolls to the playing song and flashes it; otherwise the playlist's scroll
  position and selection are exactly as before the search.
"""
import math

from PySide6.QtCore import QObject, QPoint, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (QColor, QFont, QFontMetricsF, QImage, QKeySequence, QPainter,
                           QPainterPath, QPalette, QPen, QShortcut)
from PySide6.QtWidgets import (QAbstractItemView, QFrame, QLabel, QLineEdit, QPushButton, QStyle,
                               QStyledItemDelegate, QTableWidgetItem, QWidget)

from .widgets import FONT_FAMILY, PlaylistTable

# --- Search box (S-2, lighter; chosen 2026-12-19) -------------------------------------
BOX_FILL = QColor(203, 231, 255)
BOX_ICON = QColor(160, 198, 232)          # only a few shades darker than the fill
BOX_TEXT = QColor(128, 128, 128)          # typed text: grey
BOX_PLACEHOLDER = QColor(160, 172, 184)
PLACEHOLDER = "搜索歌曲、歌手、歌词"
BOX_RIGHT = 305                           # the window buttons start at x = 307
BOX_GROW = 2                              # px the box reaches above and below the logo's bar (H-2: 22 px)
BOX_FONT_PX = 13                          # same size as "Ice Player" in the logo (measured)
TUCK_UNDER_LOGO = 4                       # px the box starts under the logo's round end
# Fallback when the logo can't be measured: its bar at 100 % scaling.
DEFAULT_BAR = (127.0, 17.5, 35.6)

# --- Results page (M-1: the playlist's colours) ---------------------------------------
TEXT = QColor(0, 0, 0)
SUB_TEXT = QColor(150, 150, 150)          # lyric snippets, tag hints, missing songs
HIT = QColor(0, 150, 255)                 # matched characters (bold)
MARK = QColor(0, 150, 255)                # 正在播放 and lyric times
INVALID_MARK = QColor(200, 80, 80)        # 失效, as in the playlist
SELECTION = QColor(159, 210, 255)
ROW_EVEN = QColor(213, 228, 242)
ROW_ODD = QColor(255, 255, 255)
PLAYING = "正在播放"
READING = "正在读取歌曲信息…"
INVALID = "失效"
SEARCH_DELAY_MS = 150      # results are refreshed this long after the playlist / index changed
FLASH_MS = 900
HEADER_HEIGHT = 30

PATH_ROLE = Qt.UserRole            # song path of a row
TIME_ROLE = Qt.UserRole + 1        # lyric time (ms) or None
SEGMENTS_ROLE = Qt.UserRole + 2    # [(text, "text" | "sub" | "hit")]
MARK_ROLE = Qt.UserRole + 3        # (text, QColor) of the right-hand column


def format_time(milliseconds: int) -> str:
    """Returns: ``mm:ss`` for a time in ms."""
    seconds = max(0, milliseconds) // 1000
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def logo_bar_edges(logo) -> tuple[float, float, float]:
    """Where the logo's blue bar ends, measured from the logo as it is drawn.

    The logo image is scaled to the button and to the display scaling (e.g. 125 %), so
    its edges fall between pixels; the anti-aliased edge pixels say by how much.

    Args:
        logo: The logo button (its icon has a solid bar on the right half).

    Returns:
        ``(right, top, bottom)`` of the bar in window coordinates (floats), or
        ``DEFAULT_BAR`` if the drawn logo has no bar to measure.
    """
    # Draw the logo at its real place in the window: at 150 % its y = 3 is 4.5 device
    # pixels, so the edges' anti-aliasing differs from a logo drawn at (0, 0).
    ratio = logo.devicePixelRatioF() or 1.0
    x0, y0 = logo.x(), logo.y()
    image = QImage(math.ceil((x0 + logo.width()) * ratio), math.ceil((y0 + logo.height()) * ratio),
                   QImage.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(ratio)
    image.fill(Qt.transparent)
    logo.render(image, QPoint(x0, y0))
    image = image.convertToFormat(QImage.Format_ARGB32)
    width, height = image.width(), image.height()

    column = int((x0 + logo.width() * 0.92) * ratio)  # inside the bar, past the text
    peak = max(QColor.fromRgba(image.pixel(column, y)).alphaF() for y in range(height))
    if peak <= 0:
        return DEFAULT_BAR

    def alpha(x, y):
        """Coverage 0-1 of a pixel (the button draws the logo slightly see-through,
        so full coverage is the bar's own opacity, not 1)."""
        return min(1.0, QColor.fromRgba(image.pixel(x, y)).alphaF() / peak)

    rows = [alpha(column, y) for y in range(height)]
    solid = [y for y, a in enumerate(rows) if a > 0.98]
    if not solid:
        return DEFAULT_BAR
    first, last = solid[0], solid[-1]
    # the bar is the solid run that contains its middle; stop at the first gap
    middle = (first + last) // 2
    top = middle
    while top > 0 and rows[top - 1] > 0.02:
        top -= 1
    bottom = middle
    while bottom < height - 1 and rows[bottom + 1] > 0.02:
        bottom += 1
    top_edge = top + 1 - rows[top]                  # partly covered edge pixels
    bottom_edge = bottom + rows[bottom]
    y_middle = int((top_edge + bottom_edge) / 2)
    right = column
    while right < width - 1 and alpha(right + 1, y_middle) > 0.02:
        right += 1
    right_edge = right + alpha(right, y_middle)
    return right_edge / ratio, top_edge / ratio, bottom_edge / ratio


class SearchEdit(QLineEdit):
    """The text field: Up/Down move through the results, Enter plays, Esc closes."""

    moved = Signal(int)          # -1 up, +1 down
    accepted = Signal()
    cancelled = Signal()
    focused = Signal()

    def keyPressEvent(self, event):
        """Qt callback: handle the result keys, everything else types."""
        key = event.key()
        if key in (Qt.Key_Up, Qt.Key_Down):
            self.moved.emit(-1 if key == Qt.Key_Up else 1)
        elif key in (Qt.Key_Return, Qt.Key_Enter):
            self.accepted.emit()
        elif key == Qt.Key_Escape:
            self.cancelled.emit()
        else:
            super().keyPressEvent(event)

    def focusInEvent(self, event):
        """Qt callback: tell the panel (it starts reading the songs' tags)."""
        super().focusInEvent(event)
        self.focused.emit()


class SearchBox(QWidget):
    """Light-blue box continuing the logo's bar: square left end tucked under the logo,
    round right end, same top and bottom edge as the bar (to the sub-pixel)."""

    def __init__(self, parent, logo):
        """Create the box next to ``logo`` and line it up.

        Args:
            parent: The main window.
            logo:   The logo button (the box goes under its right end).
        """
        super().__init__(parent)
        self.logo = logo
        self.top_edge = self.bottom_edge = 0.0
        self.edit = SearchEdit(self)
        self.edit.setPlaceholderText(PLACEHOLDER)
        font = QFont(FONT_FAMILY)
        font.setPixelSize(BOX_FONT_PX)
        self.edit.setFont(font)
        self.edit.setFrame(False)
        palette = self.edit.palette()
        for group in (QPalette.Active, QPalette.Inactive, QPalette.Disabled):
            palette.setColor(group, QPalette.Text, BOX_TEXT)
            palette.setColor(group, QPalette.PlaceholderText, BOX_PLACEHOLDER)
            palette.setColor(group, QPalette.Base, Qt.transparent)
        self.edit.setPalette(palette)
        self.edit.setStyleSheet("QLineEdit{background:transparent;border:none;padding:0px;}")
        self.align()

    def align(self):
        """Measure the logo's bar and place the box flush against it (``BOX_GROW`` px
        taller above and below)."""
        right, top, bottom = logo_bar_edges(self.logo)
        top, bottom = top - BOX_GROW, bottom + BOX_GROW
        y = int(top) - 1
        x = int(right) - TUCK_UNDER_LOGO
        self.setGeometry(x, y, BOX_RIGHT - x, int(bottom) + 2 - y)
        self.top_edge, self.bottom_edge = top - y, bottom - y
        height = self.bottom_edge - self.top_edge
        left = TUCK_UNDER_LOGO + height + 2
        self.edit.setGeometry(int(left), int(self.top_edge), int(self.width() - left - height / 2),
                              max(1, round(height)))
        self.stackUnder(self.logo)
        self.update()

    def event(self, event):
        """Qt callback: line up again when the window moves to a screen with another
        scaling (the logo's edges move by fractions of a pixel)."""
        if event.type() == event.Type.DevicePixelRatioChange:
            QTimer.singleShot(0, self.align)
        return super().event(event)

    def mousePressEvent(self, event):
        """Qt callback: a click anywhere on the box puts the cursor in the field."""
        self.edit.setFocus()

    def paintEvent(self, event):
        """Qt callback: draw the light-blue shape and the faint magnifier."""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        top, bottom, width = self.top_edge, self.bottom_edge, self.width()
        radius = (bottom - top) / 2
        path = QPainterPath()
        path.moveTo(0, top)
        path.lineTo(width - radius, top)
        path.arcTo(QRectF(width - 2 * radius, top, 2 * radius, 2 * radius), 90, -180)
        path.lineTo(0, bottom)
        path.closeSubpath()
        painter.fillPath(path, BOX_FILL)
        painter.setPen(QPen(BOX_ICON, 1.5, Qt.SolidLine, Qt.RoundCap))
        size = (bottom - top) * 0.42
        cx, cy = TUCK_UNDER_LOGO + 4 + size / 2 + 1, (top + bottom) / 2 - 1.2
        painter.drawEllipse(QPointF(cx, cy), size / 2, size / 2)
        painter.drawLine(QPointF(cx + size * 0.36, cy + size * 0.36),
                         QPointF(cx + size * 0.72, cy + size * 0.72))


class ResultDelegate(QStyledItemDelegate):
    """Draws a result row like a playlist row: one line of text (matched characters in
    blue bold, lyric snippets and tag hints in grey) and a mark on the right."""

    def paint(self, painter, option, index):
        """Qt callback: draw one cell (no focus rectangle, like the playlist)."""
        painter.save()
        rect = option.rect
        if option.state & QStyle.State_Selected:
            painter.fillRect(rect, SELECTION)
        bold = bool(index.data(Qt.FontRole) and index.data(Qt.FontRole).bold())
        base = QFont(FONT_FAMILY, 10)
        base.setBold(bold)
        hit_font = QFont(base)
        hit_font.setBold(True)
        if index.column() == 1:
            mark = index.data(MARK_ROLE)
            if mark:
                text, color = mark
                font = QFont(FONT_FAMILY, 9)
                painter.setFont(font)
                painter.setPen(color)
                painter.drawText(rect.adjusted(0, 0, -8, 0), Qt.AlignRight | Qt.AlignVCenter, text)
            painter.restore()
            return
        x, right = rect.x() + 4.0, rect.right() - 2.0
        for text, kind in index.data(SEGMENTS_ROLE) or []:
            font = hit_font if kind == "hit" else base
            color = HIT if kind == "hit" else SUB_TEXT if kind == "sub" else TEXT
            metrics = QFontMetricsF(font)
            width = metrics.horizontalAdvance(text)
            painter.setFont(font)
            painter.setPen(color)
            if x + width > right:
                elided = metrics.elidedText(text, Qt.ElideRight, right - x)
                painter.drawText(QRectF(x, rect.y(), right - x, rect.height()), Qt.AlignVCenter, elided)
                break
            painter.drawText(QRectF(x, rect.y(), width + 1, rect.height()), Qt.AlignVCenter, text)
            x += width
        painter.restore()


def _segments(text: str, spans, plain_kind: str = "text", sub_from: int | None = None):
    """Split ``text`` into drawing segments: highlighted spans are "hit", the rest is
    ``plain_kind`` ("sub" from index ``sub_from`` on)."""
    kinds = [plain_kind] * len(text)
    if sub_from is not None:
        for i in range(sub_from, len(text)):
            kinds[i] = "sub"
    for start, end in spans:
        for i in range(start, min(end, len(text))):
            kinds[i] = "hit"
    segments = []
    for char, kind in zip(text, kinds):
        if segments and segments[-1][1] == kind:
            segments[-1] = (segments[-1][0] + char, kind)
        else:
            segments.append((char, kind))
    return segments


class SearchPage(QFrame):
    """The results page, in the playlist's place and colours.

    Signals:
        back_clicked():   "‹ 返回歌单".
        play_requested(): a result was double-clicked or Enter was pressed on it.
        cancelled():      Esc in the result list.
    """

    back_clicked = Signal()
    play_requested = Signal()
    cancelled = Signal()

    def __init__(self, parent, geometry):
        """Create the (hidden) page.

        Args:
            parent:   The main window.
            geometry: The playlist's ``QRect`` (the page covers it exactly).
        """
        super().__init__(parent)
        self.setObjectName("searchPage")
        self.setGeometry(geometry)
        self.setStyleSheet("QFrame#searchPage{background:white;}")
        self.hide()

        header = QFrame(self)
        header.setObjectName("searchHeader")
        header.setGeometry(0, 0, self.width(), HEADER_HEIGHT)
        header.setStyleSheet("QFrame#searchHeader{background:white;border-bottom:1px solid rgba(0,0,0,22);}")
        self.back_button = QPushButton("‹ 返回歌单", header)
        self.back_button.setGeometry(4, 4, 84, 22)
        self.back_button.setFont(QFont(FONT_FAMILY, 9))
        self.back_button.setCursor(Qt.PointingHandCursor)
        self.back_button.setFocusPolicy(Qt.NoFocus)
        self.back_button.setStyleSheet("QPushButton{color:rgb(0,150,255);background:transparent;border:none;"
                                       "text-align:left;padding-left:4px;}"
                                       "QPushButton:hover{color:rgb(0,110,200);}")
        self.back_button.clicked.connect(self.back_clicked)

        self.tabs = []
        for i, x in enumerate((206, 276)):
            tab = QPushButton(header)
            tab.setGeometry(x, 4, 64, 24)
            tab.setCheckable(True)
            tab.setFont(QFont(FONT_FAMILY, 9))
            tab.setCursor(Qt.PointingHandCursor)
            tab.setFocusPolicy(Qt.NoFocus)
            tab.setStyleSheet("QPushButton{color:#555;background:transparent;border:none;}"
                              "QPushButton:checked{color:rgb(0,150,255);border-bottom:2px solid rgb(0,150,255);}")
            tab.clicked.connect(lambda _checked=False, i=i: self.show_tab(i))
            self.tabs.append(tab)
        self.tab = 0

        self.list = PlaylistTable(0, 2, self)
        self.list.setGeometry(0, HEADER_HEIGHT, self.width(), self.height() - HEADER_HEIGHT)
        self.list.set_row_colors(ROW_ODD, ROW_EVEN)
        self.list.setItemDelegate(ResultDelegate(self.list))
        self.list.setColumnWidth(0, self.width() - 66)
        self.list.setColumnWidth(1, 60)
        self.list.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.list.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollPerItem)
        self.list.horizontalHeader().hide()
        self.list.verticalHeader().hide()
        self.list.verticalHeader().setDefaultSectionSize(26)
        self.list.setFrameShape(QFrame.NoFrame)
        self.list.setShowGrid(False)
        self.list.setStyleSheet(
            "QTableWidget{background-color:transparent;border:none;}"
            "QScrollBar{background:transparent;width:5px;}"
            "QScrollBar::handle{background:lightgray;border-radius:2px;}"
            "QScrollBar::handle:hover{background:gray;}"
            "QScrollBar::sub-line,QScrollBar::add-line{background:transparent;height:0px;}")
        self.list.cellDoubleClicked.connect(lambda _row, _column: self.play_requested.emit())
        self.list.installEventFilter(self)

        self.empty_label = QLabel(self.list.viewport())
        self.empty_label.setGeometry(0, 40, self.width(), 24)
        self.empty_label.setAlignment(Qt.AlignCenter)
        self.empty_label.setFont(QFont(FONT_FAMILY, 9))
        self.empty_label.setStyleSheet(f"color:rgb({SUB_TEXT.red()},{SUB_TEXT.green()},{SUB_TEXT.blue()});")
        self.empty_label.hide()

        self.results = None
        self._library = None
        self._reading = False

    # -------------------------------------------------------------- content
    def set_results(self, results, library, reading: bool = False):
        """Show new results (keeps the tab if it still has results, else switches to the
        one that has).

        Args:
            results: ``SearchResults`` from the controller.
            library: The ``SongLibrary`` (for 正在播放 / 失效 marks).
            reading: Song details are still being read (shown instead of "not found").
        """
        self.results, self._library, self._reading = results, library, reading
        counts = (len(results.songs), len(results.lyrics))
        self.tabs[0].setText(f"歌曲 {counts[0]}")
        self.tabs[1].setText(f"歌词 {counts[1]}")
        tab = self.tab
        if counts[tab] == 0 and counts[1 - tab] > 0:
            tab = 1 - tab
        self.show_tab(tab, keep_selection=True)

    def show_tab(self, tab: int, keep_selection: bool = False):
        """Show the song results (0) or the lyric results (1).

        Args:
            tab:            0 or 1.
            keep_selection: Keep the selected song selected if it is still listed.
        """
        selected = self.selected() if keep_selection and tab == self.tab else None
        self.tab = tab
        for i, button in enumerate(self.tabs):
            button.setChecked(i == tab)
        hits = [] if self.results is None else (self.results.songs if tab == 0 else self.results.lyrics)
        self.list.setRowCount(0)
        self.list.setRowCount(len(hits))
        for row, hit in enumerate(hits):
            self._fill_row(row, hit)
        if hits:
            self.empty_label.hide()
            rows = [row for row in range(len(hits)) if selected and self._row_key(row) == selected]
            self.list.selectRow(rows[0] if rows else 0)
        else:
            query = self.results.query.strip() if self.results else ""
            text = READING if self._reading else f"没有找到“{query}”"
            self.empty_label.setText(text if query else "")
            self.empty_label.setVisible(bool(query))

    def refresh_marks(self):
        """Redraw 正在播放 / 失效 and the bold playing row (the current song changed)."""
        for row in range(self.list.rowCount()):
            self._mark_row(row)

    def _fill_row(self, row: int, hit):
        """Put one result in a list row."""
        name_item, mark_item = QTableWidgetItem(), QTableWidgetItem()
        if hasattr(hit, "time_ms"):              # LyricHit
            text = f"{hit.name}　{hit.snippet}"
            offset = len(hit.name) + 1
            spans = [(start + offset, end + offset) for start, end in hit.spans]
            segments = _segments(text, spans, sub_from=offset)
            name_item.setData(TIME_ROLE, hit.time_ms)
        else:                                    # SongHit
            hint = hit.text.find("  ·  ")
            segments = _segments(hit.text, hit.spans, sub_from=hint if hint >= 0 else None)
            name_item.setData(TIME_ROLE, None)
        name_item.setData(PATH_ROLE, hit.path)
        name_item.setData(SEGMENTS_ROLE, segments)
        name_item.setToolTip("".join(text for text, _kind in segments))
        self.list.setItem(row, 0, name_item)
        self.list.setItem(row, 1, mark_item)
        self._mark_row(row)

    def _mark_row(self, row: int):
        """Set the bold state and the right-hand mark of a row."""
        item, mark_item = self.list.item(row, 0), self.list.item(row, 1)
        if item is None or self._library is None:
            return
        path, time_ms = item.data(PATH_ROLE), item.data(TIME_ROLE)
        library_row = self._library.index_of(path)
        playing = library_row >= 0 and library_row == self._library.current_index
        font = QFont(FONT_FAMILY, 10)
        font.setBold(playing)
        item.setData(Qt.FontRole, font)
        if self._library.is_invalid(library_row):
            mark = (INVALID, INVALID_MARK)
        elif time_ms is not None:
            mark = (format_time(time_ms), MARK)
        elif playing:
            mark = (PLAYING, MARK)
        else:
            mark = None
        mark_item.setData(MARK_ROLE, mark)

    # -------------------------------------------------------------- selection
    def _row_key(self, row: int):
        """Returns: ``(path, time)`` of a row."""
        item = self.list.item(row, 0)
        return (item.data(PATH_ROLE), item.data(TIME_ROLE)) if item else None

    def selected(self):
        """Returns: ``(path, time_ms or None)`` of the selected result, or None."""
        rows = self.list.selectionModel().selectedRows() if self.list.selectionModel() else []
        return self._row_key(rows[0].row()) if rows else None

    def move_selection(self, step: int):
        """Select the previous (-1) or next (+1) result, staying inside the list."""
        count = self.list.rowCount()
        if not count:
            return
        rows = self.list.selectionModel().selectedRows()
        row = rows[0].row() + step if rows else 0
        row = max(0, min(count - 1, row))
        self.list.selectRow(row)
        self.list.scrollToItem(self.list.item(row, 0))

    def eventFilter(self, watched, event):
        """Enter plays the selected result, Esc closes the page (keys in the list)."""
        if watched is self.list and event.type() == event.Type.KeyPress:
            if event.key() in (Qt.Key_Return, Qt.Key_Enter):
                self.play_requested.emit()
                return True
            if event.key() == Qt.Key_Escape:
                self.cancelled.emit()
                return True
        return super().eventFilter(watched, event)


class SearchPanel(QObject):
    """Connects the search box and page to the main window, its playlist and the
    controller (see the module docstring for the behaviour)."""

    def __init__(self, window):
        """Create the box and the page in the main window.

        Args:
            window: The ``IcePlayer`` main window (needs ``logo_button``, ``table`` and
                    ``controller``).
        """
        super().__init__(window)
        self.window = window
        self.controller = window.controller
        self.table = window.table
        self.box = SearchBox(window, window.logo_button)
        self.edit = self.box.edit
        self.page = SearchPage(window, self.table.geometry())
        self._saved = None           # playlist (scroll, selected rows) before the search
        self._played = False         # a result was played while the page was open
        self._query = None           # the text the shown results are for

        self._timer = QTimer(self)   # refresh the results after playlist / index changes
        self._timer.setSingleShot(True)
        self._timer.setInterval(SEARCH_DELAY_MS)
        self._timer.timeout.connect(self._refresh_results)

        self.edit.textChanged.connect(self._on_text_changed)
        self.edit.moved.connect(self._on_moved)
        self.edit.accepted.connect(self._on_enter)
        self.edit.cancelled.connect(self.close)
        self.edit.focused.connect(self.controller.search_index.refresh)   # read tags in the background
        self.controller.search_index.updated.connect(self._on_index_updated)
        self.page.back_clicked.connect(self.close)
        self.page.cancelled.connect(self.close)
        self.page.play_requested.connect(self.play_selected)

        library = self.controller.library
        for signal in (library.songs_added, library.song_removed, library.cleared):
            signal.connect(self._on_playlist_changed)
        library.current_changed.connect(lambda _row: self.page.refresh_marks())
        library.invalid_changed.connect(lambda _row, _invalid: self.page.refresh_marks())

        QShortcut(QKeySequence("Ctrl+F"), window, self.focus_box)

    # -------------------------------------------------------------- actions
    def is_open(self) -> bool:
        """Returns: True while the results page is shown."""
        return not self.page.isHidden()

    def focus_box(self):
        """Ctrl+F: put the cursor in the search box with its text selected."""
        self.edit.setFocus(Qt.ShortcutFocusReason)
        self.edit.selectAll()

    def search_now(self):
        """Search for the box's text (Enter): show (or update) the page, or close it
        when the box is empty."""
        query = self.edit.text()
        if not query.strip():
            self.close()
            return
        if not self.is_open():
            self._open()
        self._query = query
        self._show_results()

    def _show_results(self):
        """Run the search for the shown text and put the results on the page."""
        self._timer.stop()
        self.page.set_results(self.controller.search(self._query), self.controller.library,
                              self.controller.search_index.is_reading())

    def _refresh_results(self):
        """The playlist or the index changed: search the shown text again."""
        if self.is_open() and self._query:
            self._show_results()

    def play_selected(self) -> bool:
        """Play the selected result (the first one if none is selected). The page stays
        open; the keyboard focus moves to the result list, so Space is play/pause again.

        Returns:
            True if a song started (False if the page isn't open).
        """
        if not self.is_open():
            return False
        if self.page.selected() is None:
            self.page.move_selection(1)
        chosen = self.page.selected()
        if chosen is None:
            return False
        path, time_ms = chosen
        played = self.controller.play_path(path, time_ms)
        if played:
            self._played = True
            self.page.list.setFocus(Qt.OtherFocusReason)
        self.page.refresh_marks()
        return played

    def close(self):
        """Close the page and empty the box ("‹ 返回歌单", Esc, emptied box).

        After playing a result the playlist scrolls to the playing song and flashes it;
        otherwise it is put back exactly as it was before the search.
        """
        self._timer.stop()
        self._query = None
        was_open = self.is_open()
        self.page.hide()
        if self.edit.text():
            self.edit.blockSignals(True)
            self.edit.clear()
            self.edit.blockSignals(False)
        if self.edit.hasFocus() or self.page.list.hasFocus():
            self.table.setFocus(Qt.OtherFocusReason)
        if not was_open:
            return
        if self._played:
            self._show_current_song()
        else:
            self._restore_playlist()
        self._played = False

    # -------------------------------------------------------------- helpers
    def _open(self):
        """Remember the playlist's scroll position and selection, then show the page."""
        self._saved = (self.table.verticalScrollBar().value(),
                       [index.row() for index in self.table.selectionModel().selectedRows()])
        self._played = False
        self.controller.search_index.refresh(check_lyrics=True)   # lyrics may have been downloaded
        self.page.tab = 0
        self.page.show()
        self.page.raise_()

    def _restore_playlist(self):
        """Put the playlist's scroll position and selection back as before the search."""
        if self._saved is None:
            return
        scroll, rows = self._saved
        self.table.clearSelection()
        for row in rows:
            if row < self.table.rowCount():
                self.table.selectRow(row)
        self.table.verticalScrollBar().setValue(scroll)

    def _show_current_song(self):
        """Scroll the playlist to the playing song and flash it (select it briefly)."""
        row = self.controller.library.current_index
        if not 0 <= row < self.table.rowCount():
            return
        self.table.scrollToItem(self.table.item(row, 0), QAbstractItemView.PositionAtCenter)
        self.table.selectRow(row)

        def unflash():
            rows = [index.row() for index in self.table.selectionModel().selectedRows()]
            if rows == [row]:
                self.table.clearSelection()
        QTimer.singleShot(FLASH_MS, unflash)

    def _on_text_changed(self, text: str):
        """Typing does no work (searching waits for Enter); emptying the box closes the
        page."""
        if not text.strip():
            self.close()

    def _on_enter(self):
        """Enter in the box: search if the text is new (or nothing is shown yet),
        otherwise play the selected result."""
        if not self.is_open() or self.edit.text() != self._query:
            self.search_now()
        else:
            self.play_selected()

    def _on_moved(self, step: int):
        """Up/Down in the box: move through the shown results."""
        if self.is_open():
            self.page.move_selection(step)

    def _on_playlist_changed(self, *_args):
        """Songs were added or removed: search again so the results stay right."""
        if self.is_open():
            self._timer.start()

    def _on_index_updated(self):
        """More tags / lyrics were read in the background: search again (if open)."""
        if self.is_open():
            self._timer.start()
