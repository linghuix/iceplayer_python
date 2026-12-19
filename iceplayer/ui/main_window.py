"""Main 400x600 player window (IcePlayer in the C++ version).

View only: it builds the widgets, forwards every user action to the
``PlayerController`` (``iceplayer.core.controller``) and redraws itself from the
controller's signals. It keeps no playback, playlist or lyric state of its own.

Sections:

* setup               build widgets and menus, connect them to the controller
                      (the search box and results page: ``search_page.SearchPanel``)
* operation interface methods other code (and the tests) call: add_files, play_index...
* controller events   redraw on playlist / song / playback changes
* windows etc.        lyric bar, mini mode, painting, drag & drop, closing
"""
from pathlib import Path

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtGui import (QActionGroup, QColor, QCursor, QFont, QKeySequence, QPainter,
                           QPalette, QPixmap, QShortcut)
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QFileDialog, QFrame,
                               QLabel, QMenu, QSlider, QTableWidgetItem, QWidget)

from ..core.controller import PlayerController, SongInfo, cover_file_for
from ..core.library import audio_files_in
from ..core.lrclib import log
from ..core.playlist import AUDIO_EXTENSIONS, MODE_NAMES, PlayMode, is_audio
from .about_dialog import AboutDialog
from .lyric_window import LyricWindow
from .mini_window import MiniWindow
from .search_page import SearchPanel
from .widgets import (FONT_FAMILY, MENU_STYLE, SLIDER_STYLE, DraggableMixin, IceButton,
                      NoFocusDelegate, PlaylistTable, ScrollingLabel, SeekSlider, VolumeButton,
                      pixmap)

SCROLL_THRESHOLD = 28   # titles longer than this marquee-scroll
TEXT_SPEED = 500        # ms per scroll step
INVALID = "失效"                    # status shown for missing or unplayable files

# --- Playlist colours --------------------------------------------------------------
# Every colour of the playlist is set explicitly (backgrounds WITH their opacity, and
# text), so it looks the same on every computer whatever the Windows theme
# (light/dark mode) or Qt style. Change PLAYLIST_ALPHA to make the list see-through:
# 255 = fully opaque, 0 = fully transparent. (The whole window additionally has
# setWindowOpacity(0.9), like the original.)
PLAYLIST_ALPHA = 255
ROW_EVEN = QColor(213, 228, 242, PLAYLIST_ALPHA)   # light blue stripe for rows 0, 2, 4...
ROW_ODD = QColor(255, 255, 255, PLAYLIST_ALPHA)    # white for rows 1, 3, 5... and empty area
PLAYLIST_TEXT = QColor(0, 0, 0)                    # song names
INVALID_TEXT = QColor(200, 80, 80)                 # the 失效 marker
SELECTION_BG = QColor(159, 210, 255)               # selected row (#9fd2ff)


def _with_alpha(color: QColor, alpha: int) -> QColor:
    """Copy of ``color`` with opacity ``alpha`` (0-255)."""
    copy = QColor(color)
    copy.setAlpha(alpha)
    return copy


def _css_rgba(color: QColor) -> str:
    """``color`` as a style-sheet value with its opacity, e.g. ``rgba(255, 255, 255, 255)``."""
    return f"rgba({color.red()}, {color.green()}, {color.blue()}, {color.alpha()})"


def format_time(milliseconds: int) -> str:
    """Format a time for the time label.

    Args:
        milliseconds: Time in milliseconds (negative values count as 0).

    Returns:
        ``"mm:ss"``, e.g. 65000 -> ``"01:05"``. Partial seconds are dropped.
    """
    seconds = max(0, milliseconds) // 1000
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


class IcePlayer(DraggableMixin, QWidget):
    """The main window.

    Signals (forwarded from the controller, for code that only knows the window):
        playing_changed(bool): True when playback starts, False when it pauses/stops.
        mode_changed(int):     new ``PlayMode`` value after the play mode changes.

    Attributes:
        controller (PlayerController): the business layer this window drives.
        lyric_window / mini_window / about_dialog: the side windows it owns.
    """

    playing_changed = Signal(bool)
    mode_changed = Signal(int)

    def __init__(self, controller: PlayerController):
        """Build the window and show the controller's current playlist, volume and mode.

        Args:
            controller: The ``PlayerController`` (it has already restored the saved
                        state; see ``iceplayer.app.main``).
        """
        super().__init__(None, Qt.FramelessWindowHint | Qt.Window)
        self.controller = controller
        self._background = pixmap("background.png")
        self._default_cover = pixmap("default_album.jpg")

        self._init_ui()
        self._init_menus()
        self.search_panel = SearchPanel(self)    # search box next to the logo + results page
        self.lyric_window = LyricWindow()
        self.mini_window = MiniWindow(controller)
        self.about_dialog = AboutDialog(self)
        self._connect_controller()

        # Show what the controller already holds (restored at start-up).
        library = controller.library
        self._on_songs_added(0, list(library.files))
        for row in range(len(library)):
            if library.is_invalid(row):
                self._on_invalid_changed(row, True)
        self.volume_button.set_volume(controller.volume())
        self._on_mode_changed(int(controller.play_mode))
        self._show_no_song()

    # ------------------------------------------------------------------ setup
    def _init_ui(self):
        """Create every widget at the same position/size as the C++ version, connect the
        buttons, set up the playlist table, and bind the Space key to play/pause."""
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setWindowOpacity(0.9)
        self.setFixedSize(400, 600)
        self.setWindowTitle("冰点播放器")
        self.setAcceptDrops(True)

        self.cover = QLabel(self)
        self.cover.setGeometry(40, 45, 100, 100)
        self.cover.setScaledContents(True)

        blue_palette = QPalette()
        blue_palette.setColor(QPalette.WindowText, QColor(1, 149, 255))
        small_font = QFont(FONT_FAMILY, 9)
        self.name_label = ScrollingLabel(self)
        self.name_label.setGeometry(150, 55, 220, 22)
        self.name_label.setFont(QFont(FONT_FAMILY, 12))
        self.artist_label = QLabel(self)
        self.artist_label.setGeometry(150, 85, 220, 16)
        self.album_label = QLabel(self)
        self.album_label.setGeometry(150, 115, 220, 16)
        for label in (self.name_label, self.artist_label, self.album_label):
            label.setPalette(blue_palette)
        self.artist_label.setFont(small_font)
        self.album_label.setFont(small_font)

        # SeekSlider: a click on the bar moves the knob straight to the mouse and grabs it.
        self.progress = SeekSlider(Qt.Horizontal, self)
        self.progress.setGeometry(40, 150, 290, 20)
        self.progress.setStyleSheet(SLIDER_STYLE)
        self.progress.setEnabled(False)
        # Only seek on release (of a click or a drag), so dragging doesn't stutter the sound.
        self.progress.sliderReleased.connect(self._seek_to_slider)
        self.progress.actionTriggered.connect(self._on_slider_click)

        self.time_label = QLabel("00:00", self)
        self.time_label.setGeometry(340, 150, 51, 16)
        self.time_label.setFont(small_font)
        time_palette = QPalette()
        time_palette.setColor(QPalette.WindowText, QColor(106, 182, 240))
        self.time_label.setPalette(time_palette)

        def button(icon, geometry, size):
            """Make an IceButton.

            Args:
                icon: image base name; ``icon.png`` normal, ``icon_hover.png`` on hover.
                geometry: ``(x, y, width, height)`` inside the window.
                size: image size ``(width, height)``.

            Returns:
                The new IceButton.
            """
            new_button = IceButton(self, f"{icon}.png", f"{icon}_hover.png", size)
            new_button.setGeometry(*geometry)
            return new_button

        self.add_button = button("add", (40, 190, 31, 31), (25, 25))
        self.lyric_button = button("lyric_btn", (80, 190, 31, 31), (25, 25))
        self.previous_button = button("prev", (120, 185, 41, 41), (40, 40))
        self.play_button = button("play", (170, 175, 61, 61), (60, 60))
        self.pause_button = button("pause", (170, 175, 61, 61), (60, 60))
        self.pause_button.hide()
        self.next_button = button("next", (240, 185, 41, 41), (40, 40))
        self.mode_button = button("mode", (290, 190, 31, 31), (25, 25))
        self.minimize_button = button("minimize", (307, 3, 29, 31), (20, 20))
        self.mini_mode_button = button("mini_mode", (337, 3, 29, 31), (20, 20))
        self.close_button = button("close", (364, 3, 29, 31), (20, 20))
        self.logo_button = button("logo", (8, 3, 120, 48), (120, 48))

        self.volume_button = VolumeButton(self)
        self.volume_button.setGeometry(333, 193, 31, 31)

        self.add_button.clicked.connect(self.open_files)
        self.lyric_button.clicked.connect(self.toggle_lyrics)
        self.previous_button.clicked.connect(self.previous_clicked)
        self.play_button.clicked.connect(self.play_clicked)
        self.pause_button.clicked.connect(self.pause_clicked)
        self.next_button.clicked.connect(self.next_clicked)
        self.mode_button.clicked.connect(lambda: self.mode_menu.exec(QCursor.pos()))
        self.minimize_button.clicked.connect(self.showMinimized)
        self.mini_mode_button.clicked.connect(self.enter_mini_mode)
        self.close_button.clicked.connect(self.close)
        self.logo_button.clicked.connect(lambda: self.about_dialog.show())

        self.table = PlaylistTable(0, 2, self)   # paints its own background (see set_playlist_alpha)
        self.table.setGeometry(25, 240, 350, 320)
        self.table.setItemDelegate(NoFocusDelegate(self.table))
        self.table.setColumnWidth(0, 300)
        self.table.setColumnWidth(1, 45)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollPerItem)
        self.table.horizontalHeader().hide()
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(26)
        self.table.setFrameShape(QFrame.NoFrame)
        self.table.setShowGrid(False)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._table_menu)
        self.table.cellDoubleClicked.connect(lambda row, _column: self.play_index(row))
        self.set_playlist_alpha(PLAYLIST_ALPHA)

        QShortcut(QKeySequence(Qt.Key_Space), self, self.toggle_play)

    def set_playlist_alpha(self, alpha: int):
        """Fix the playlist's colours and background opacity explicitly.

        Nothing is left to the system palette or Qt style, which differ between
        computers (e.g. Windows dark mode makes the default text light and the
        background dark or see-through):

        * the background (empty area and row stripes) is painted once by
          ``PlaylistTable`` with exactly this opacity — no other layer (widget fill,
          style sheet, row brushes) paints under or over it, so opacities can't stack;
        * all palette groups (active, inactive, disabled) get the same text and
          selection colours, and the style sheet repeats them;
        * every row gets an explicit text colour (black; 失效 in red).

        Args:
            alpha: Background opacity, 0 (transparent) to 255 (opaque). Applies to the
                   empty area and every row; text and the selected row stay opaque.
        """
        alpha = max(0, min(255, int(alpha)))
        self.playlist_alpha = alpha
        self.table.set_row_colors(_with_alpha(ROW_ODD, alpha), _with_alpha(ROW_EVEN, alpha))

        palette = QPalette(self.table.palette())
        for group in (QPalette.Active, QPalette.Inactive, QPalette.Disabled):
            for role, color in ((QPalette.Base, Qt.transparent), (QPalette.Window, Qt.transparent),
                                (QPalette.AlternateBase, Qt.transparent),
                                (QPalette.Text, PLAYLIST_TEXT), (QPalette.WindowText, PLAYLIST_TEXT),
                                (QPalette.Highlight, SELECTION_BG),
                                (QPalette.HighlightedText, PLAYLIST_TEXT)):
                palette.setColor(group, role, QColor(color))
        self.table.setPalette(palette)
        self.table.viewport().setPalette(palette)

        self.table.setStyleSheet(
            # background: transparent — PlaylistTable.paintEvent paints it (exact opacity)
            f"QTableWidget{{background-color:transparent;color:{_css_rgba(PLAYLIST_TEXT)};"
            f"selection-background-color:{_css_rgba(SELECTION_BG)};selection-color:{_css_rgba(PLAYLIST_TEXT)};"
            "border:none;}"
            "QScrollBar{background:transparent;width:5px;}"
            "QScrollBar::handle{background:lightgray;border-radius:2px;}"
            "QScrollBar::handle:hover{background:gray;}"
            "QScrollBar::sub-line,QScrollBar::add-line{background:transparent;height:0px;}")
        self._color_table()

    def _init_menus(self):
        """Create the play-mode menu (4 checkable items, one ticked at a time) and the
        playlist's right-click menu (filled each time it opens, see ``_table_menu``)."""
        self.mode_menu = QMenu(self)
        self.mode_menu.setStyleSheet(MENU_STYLE)
        self.mode_group = QActionGroup(self)
        for mode in PlayMode:
            action = self.mode_group.addAction(MODE_NAMES[mode])
            action.setCheckable(True)
            action.setData(int(mode))
        self.mode_group.triggered.connect(lambda action: self.set_play_mode(PlayMode(action.data())))
        self.mode_menu.addActions(self.mode_group.actions())

        self.table_menu = QMenu(self)
        self.table_menu.setStyleSheet(MENU_STYLE)

    def _connect_controller(self):
        """Redraw from the business layer's signals, and send widget changes to it."""
        controller = self.controller
        library = controller.library
        library.songs_added.connect(self._on_songs_added)
        library.song_removed.connect(self._on_song_removed)
        library.cleared.connect(self._on_cleared)
        library.current_changed.connect(self._on_current_changed)
        library.invalid_changed.connect(self._on_invalid_changed)
        controller.song_started.connect(self._on_song_started)
        controller.song_info_changed.connect(self._on_song_info)
        controller.song_cleared.connect(self._show_no_song)
        controller.playing_changed.connect(self._on_playing_changed)
        controller.position_changed.connect(self._on_position)
        controller.duration_changed.connect(self._on_duration)
        controller.mode_changed.connect(self._on_mode_changed)
        controller.volume_changed.connect(self.volume_button.set_volume)
        self.volume_button.volume_changed.connect(controller.set_volume)
        controller.lyrics.text_changed.connect(self.lyric_window.set_text)
        self.lyric_window.visibility_changed.connect(controller.lyrics.set_bar_visible)
        self.mini_window.back_requested.connect(self._back_from_mini)
        self.mini_window.lyrics_requested.connect(self.toggle_lyrics)
        self.mini_window.quit_requested.connect(self.close)

    # ------------------------------------------------- operation interface
    # Read-only views of the controller's state (for code that only knows the window).
    @property
    def files(self) -> list[str]:
        """Song paths in playlist order (the controller's library)."""
        return self.controller.library.files

    @property
    def current_index(self) -> int:
        """Row of the loaded song, -1 if none."""
        return self.controller.library.current_index

    @property
    def play_mode(self) -> PlayMode:
        """The active play mode."""
        return self.controller.play_mode

    @property
    def lyrics(self):
        """The current song's lyric timeline (``Lyrics``)."""
        return self.controller.lyrics.lyrics

    @property
    def media(self):
        """The ``QMediaPlayer`` playing the songs."""
        return self.controller.playback.media

    @property
    def audio(self):
        """The ``QAudioOutput`` of the media player."""
        return self.controller.playback.audio

    @property
    def state_file(self) -> Path:
        """Where the playlist, volume and mode are saved."""
        return self.controller.state_file

    def add_files(self, paths, save=True):
        """Append songs to the playlist (duplicates skipped, missing files shown 失效).

        Args:
            paths: Iterable of file paths (str or Path).
            save:  Write the playlist file afterwards.
        """
        self.controller.add_files(paths, save)

    def remove_row(self, row: int):
        """Remove one song (移除本曲); removing the playing song stops playback.

        Args:
            row: Playlist row; out-of-range values are ignored.
        """
        self.controller.remove(row)

    def clear_list(self):
        """Stop playback and remove every song (移除所有)."""
        self.controller.clear()

    def open_files(self):
        """Ask the user for audio files (添加歌曲 dialog) and add them. Cancel adds nothing."""
        patterns = " ".join(f"*{extension}" for extension in sorted(AUDIO_EXTENSIONS))
        files, _ = QFileDialog.getOpenFileNames(self, "添加音乐", "", f"音频文件 ({patterns});;MP3 (*.mp3)")
        self.add_files(files)

    def open_dir(self):
        """Ask the user for a folder (添加目录) and add its audio files, sorted by name.
        Sub-folders are not searched; Cancel adds nothing."""
        directory = QFileDialog.getExistingDirectory(self, "选择目录")
        if directory:
            self.controller.add_folder(directory)

    def open_and_play(self, path: str):
        """Add a song (if new) and play it at once (command line / "Open with" / a second
        launch).

        Args:
            path: Song path; empty strings and non-existent files are ignored.
        """
        self.controller.open_and_play(path)

    def play_index(self, row: int) -> bool:
        """Play the song in a playlist row.

        Args:
            row: Playlist row.

        Returns:
            True if playback was started (False: out of range, or the file is missing
            and the row is marked 失效).
        """
        return self.controller.play_index(row)

    def next_clicked(self):
        """Next button."""
        self.controller.next()

    def previous_clicked(self):
        """Previous button."""
        self.controller.previous()

    def play_clicked(self):
        """Play button: resume, replay, or start the first playable song."""
        self.controller.play()

    def pause_clicked(self):
        """Pause button: fade out over ~1 s, then pause."""
        self.controller.pause()

    def toggle_play(self):
        """Space key: pause if playing, otherwise play."""
        self.controller.toggle()

    def is_playing(self) -> bool:
        """Returns: True if audio is playing right now."""
        return self.controller.is_playing()

    def unload(self):
        """Stop playback and release the song."""
        self.controller.unload()

    def set_play_mode(self, mode: PlayMode):
        """Change the play mode (ticked in the menus and saved).

        Args:
            mode: A ``PlayMode`` or its int value 0-3.
        """
        self.controller.set_mode(mode)

    def set_volume(self, value: int):
        """Set the volume 0-100 (moves the volume slider too)."""
        self.controller.set_volume(value)

    def save_state(self):
        """Write playlist, volume and play mode to the state file."""
        self.controller.save_state()

    # ------------------------------------------------- playlist view
    def _table_menu(self, position):
        """Show the playlist's right-click menu.

        Args:
            position: Click position inside the table viewport. On a song the menu also
                 offers 移除本曲 for that row; on empty space it doesn't.
        """
        self.table_menu.clear()
        self.table_menu.addAction("添加歌曲", self.open_files)
        self.table_menu.addAction("添加目录", self.open_dir)
        self.table_menu.addSeparator()
        item = self.table.itemAt(position)
        if item is not None:
            row = item.row()
            self.table_menu.addAction("移除本曲", lambda: self.remove_row(row))
        self.table_menu.addAction("移除所有", self.clear_list)
        self.table_menu.exec(self.table.viewport().mapToGlobal(position))

    def _color_table(self):
        """Make the playing row bold (the row stripes are painted by PlaylistTable, so
        rows get no background brush of their own that could stack on top)."""
        current = self.controller.library.current_index
        for row in range(self.table.rowCount()):
            playing = row == current
            for column in range(self.table.columnCount()):
                item = self.table.item(row, column)
                if item:
                    font = item.font()
                    font.setBold(playing)
                    item.setFont(font)

    def _on_songs_added(self, first: int, paths: list):
        """Library event: append rows for new songs.

        Args:
            first: Row of the first new song (= the table's row count).
            paths: The new song paths.
        """
        for path in paths:
            row = self.table.rowCount()
            self.table.insertRow(row)
            for column, text in enumerate((Path(path).stem, "")):
                item = QTableWidgetItem(text)
                item.setFont(QFont(FONT_FAMILY, 10))
                item.setForeground(INVALID_TEXT if column == 1 else PLAYLIST_TEXT)
                self.table.setItem(row, column, item)
        self._color_table()

    def _on_song_removed(self, row: int):
        """Library event: remove a row."""
        self.table.removeRow(row)
        self._color_table()

    def _on_cleared(self):
        """Library event: remove every row."""
        self.table.setRowCount(0)

    def _on_current_changed(self, row: int):
        """Library event: bold the current row and scroll to it.

        Args:
            row: New current row, -1 for none.
        """
        self._color_table()
        if 0 <= row < self.table.rowCount():
            self.table.scrollToItem(self.table.item(row, 0))

    def _on_invalid_changed(self, row: int, invalid: bool):
        """Library event: show or clear the 失效 marker of a row."""
        if 0 <= row < self.table.rowCount():
            self.table.item(row, 1).setText(INVALID if invalid else "")

    # ------------------------------------------------- song and playback view
    def _on_song_started(self, row: int, path: str):
        """Controller event: a song was loaded. Show its file name (until the tags are
        read) and ``song.jpg`` or the default cover.

        Args:
            row:  Playlist row (unused; the library event already bolded it).
            path: Song path.
        """
        self._set_title(Path(path).stem)
        self.artist_label.setText("")
        self.album_label.setText("")
        cover_file = cover_file_for(path)
        cover = QPixmap(cover_file) if cover_file else QPixmap()
        self.cover.setPixmap(cover if not cover.isNull() else self._default_cover)

    def _on_song_info(self, info: SongInfo):
        """Controller event: the song's tags were read. Show title, artist, album and the
        embedded cover (if there is one and no ``song.jpg``)."""
        self._set_title(info.title)
        self.artist_label.setText(info.artist)
        self.album_label.setText(info.album)
        if info.cover is not None:
            self.cover.setPixmap(QPixmap.fromImage(info.cover))

    def _show_no_song(self):
        """Back to the "nothing loaded" look: placeholder labels, 00:00, default cover,
        disabled progress bar."""
        self.name_label.stop()
        self.name_label.setText("Name")
        self.artist_label.setText("Musician")
        self.album_label.setText("Album")
        self.time_label.setText("00:00")
        self.cover.setPixmap(self._default_cover)
        self.progress.setValue(0)
        self.progress.setEnabled(False)

    def _set_title(self, title: str):
        """Show the song title; titles longer than 28 characters scroll.

        Args:
            title: Text for the name label.
        """
        if len(title) > SCROLL_THRESHOLD:
            self.name_label.set_scrolling_text(title, TEXT_SPEED)
        else:
            self.name_label.stop()
            self.name_label.setText(title)

    def _on_playing_changed(self, playing: bool):
        """Controller event: show the pause button while playing, else the play button."""
        self.play_button.setVisible(not playing)
        self.pause_button.setVisible(playing)
        self.playing_changed.emit(playing)

    def _on_mode_changed(self, mode: int):
        """Controller event: tick the play mode in the menu."""
        self.mode_group.actions()[mode].setChecked(True)
        self.mode_changed.emit(mode)

    def _on_duration(self, duration: int):
        """Controller event: song length known.

        Args:
            duration: Length in ms. Sets the progress bar range (disabled for 0) and
                      makes a page step jump 1/10 of the song.
        """
        self.progress.setRange(0, duration)
        self.progress.setEnabled(duration > 0)
        self.progress.setPageStep(max(1, duration // 10))

    def _on_position(self, position: int):
        """Controller event: playback moved. Updates the progress bar (unless the user is
        dragging it) and the time label.

        Args:
            position: Position in ms.
        """
        if not self.progress.isSliderDown():
            self.progress.setValue(position)
        self.time_label.setText(format_time(position))

    def _seek_to_slider(self):
        """Progress bar released after a click or a drag: jump to the slider position, and
        resume if not playing. (A click first moves the knob to the mouse — see SeekSlider.)"""
        self.controller.seek(self.progress.value(), resume=True)

    def _on_slider_click(self, action):
        """Progress bar page step: seek at once by 1/10 of the song.

        Mouse clicks no longer cause page steps (SeekSlider moves the knob to the mouse
        and the seek happens on release); this still handles the Page Up / Page Down
        keys when the slider has keyboard focus.

        Args:
            action: QSlider action as a plain int (``SliderPageStepAdd/Sub`` for page
                    steps; drags and other actions are ignored here).
        """
        # actionTriggered passes a plain int, which never equals the enum member itself.
        if action in (QSlider.SliderAction.SliderPageStepAdd.value,
                      QSlider.SliderAction.SliderPageStepSub.value):
            QTimer.singleShot(0, lambda: self.controller.seek(self.progress.sliderPosition()))

    # ---------------------------------------------------------- windows etc.
    def toggle_lyrics(self):
        """Lyric button: show or hide the desktop lyric bar. The first time it is shown
        it is placed centred near the bottom of the screen. When it is shown, the lyric
        service searches online if the song has no lyric file."""
        self.lyric_window.setVisible(self.lyric_window.isHidden())
        visible = self.lyric_window.isVisible()
        log.info("[歌词] 歌词按钮: %s歌词栏", "显示" if visible else "隐藏")
        if visible and not getattr(self, "_lyric_placed", False):
            screen = self.screen().availableGeometry()
            self.lyric_window.move(screen.center().x() - 400, screen.bottom() - 140)
            self._lyric_placed = True
        self.controller.lyrics.set_bar_visible(visible)
        if visible:
            self.controller.lyrics.search_online()

    def enter_mini_mode(self):
        """Mini-mode button: hide this window and show the mini window (top-right of the
        screen the first time), synced with the current state."""
        if not getattr(self, "_mini_placed", False):
            screen = self.screen().availableGeometry()
            self.mini_window.move(screen.right() - 160, screen.top() + 60)
            self._mini_placed = True
        self.search_panel.close()
        self.mini_window.show_mini()
        self.hide()

    def _back_from_mini(self):
        """Mini window asked for the main window: show and focus it."""
        self.show()
        self.activateWindow()

    def bring_to_front(self):
        """Leave mini mode / un-minimise and bring this window to the front with focus
        (used when the app is launched a second time)."""
        self.mini_window.hide()
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def paintEvent(self, event):
        """Qt callback: draw the window's background image.

        Args:
            event: Qt paint event (unused).
        """
        QPainter(self).drawPixmap(0, 0, self._background)

    def dragEnterEvent(self, event):
        """Qt callback: accept a drag only if it carries files/URLs.

        Args:
            event: Qt drag-enter event.
        """
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        """Qt callback: add dropped audio files, plus the audio files of dropped folders
        (sorted, not recursive). Other files are ignored.

        Args:
            event: Qt drop event with the dropped file URLs.
        """
        paths = []
        for url in event.mimeData().urls():
            dropped = Path(url.toLocalFile())
            if dropped.is_dir():
                paths += audio_files_in(dropped)
            elif dropped.is_file() and is_audio(str(dropped)):
                paths.append(str(dropped))
        self.add_files(paths)

    def closeEvent(self, event):
        """Qt callback when the window closes: save, stop playback, close the lyric and
        mini windows, and quit the application.

        Args:
            event: Qt close event (accepted).
        """
        self.controller.shutdown()
        self.lyric_window.close()
        self.mini_window.close()
        event.accept()
        QApplication.quit()
