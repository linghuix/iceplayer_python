"""Lyrics of the current song: the local ``song.lrc`` and the online search (lrclib.net).

``LyricService`` decides which text the desktop lyric bar should show and announces it
with ``text_changed``; it never touches the bar itself. The interface tells it whether
the bar is open (``set_bar_visible``) and asks it to search (``search_online``).

Search rules (unchanged from before the refactor):

* only for a loaded song without lyrics and without a ``song.lrc`` file;
* each song is searched once; a *failed* search (no internet) may be retried;
* while the bar is open, a song change searches automatically once the song's tags are
  known (``set_tags``), or after ``AUTO_LYRIC_WAIT_MS`` if they never arrive;
* found lyrics are saved as ``song.lrc`` (if the folder is writable) and shown at once;
* an answer that arrives after the song changed is ignored.
"""
import threading
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QObject, QTimer, Signal

from .lrc import Lyrics, load_lrc_for, parse_lrc, save_lrc_for
from .lrclib import log, search_lrclib, search_terms

APP_NAME_TEXT = "冰点播放器"          # lyric bar text when nothing is loaded
LYRIC_SEARCHING = "正在搜索歌词…"
LYRIC_NOT_FOUND = "没有找到歌词"
LYRIC_FAILED = "歌词搜索失败，请检查网络"
# Song changed while the lyric bar is open: search once its tags (title/artist) are
# read, or after this many ms if they never arrive.
AUTO_LYRIC_WAIT_MS = 2000


class LyricSearch(QObject):
    """Runs ``search_lrclib`` in a background thread so the window never freezes.

    Signals:
        finished(path, lrc, error): emitted in the GUI thread when a search ends.
            ``path`` is the song searched for, ``lrc`` the LRC text or None if nothing
            was found, ``error`` "" or the reason the search failed (no internet...).
    """

    finished = Signal(str, object, str)

    def start(self, path: str, title: str, artist: str, duration_ms: int):
        """Start one search and return immediately.

        Args:
            path:        The song (only passed back in ``finished``).
            title:       Title to search for.
            artist:      Artist to search for, "" if unknown.
            duration_ms: Song length (0 if unknown), to pick the matching version.
        """
        threading.Thread(target=self._run, args=(path, title, artist, duration_ms),
                         daemon=True).start()

    def _run(self, path, title, artist, duration_ms):
        """Background thread: search and report through ``finished``. Takes the same
        arguments as ``start``. Never raises."""
        try:
            lrc, error = search_lrclib(title, artist, duration_ms), ""
        except (OSError, ValueError) as failure:
            lrc, error = None, str(failure) or type(failure).__name__
        try:
            self.finished.emit(path, lrc, error)    # queued to the GUI thread by Qt
        except RuntimeError:
            pass                                    # the player was closed meanwhile


class LyricService(QObject):
    """Lyrics of the current song and the online search.

    Signals:
        text_changed(str): the text the lyric bar should show now (a lyric line, the song
                           title, a search message or the app name).

    Attributes:
        lyrics (Lyrics): the current song's timeline (empty if it has none).
        search (LyricSearch): the background searcher.
    """

    text_changed = Signal(str)

    def __init__(self, position: Callable[[], int], duration: Callable[[], int], parent=None):
        """Create the service.

        Args:
            position: Function returning the playback position in ms (to show the right
                      line as soon as downloaded lyrics arrive).
            duration: Function returning the song length in ms, 0 if unknown (sent with
                      the search to pick the matching version).
            parent:   Owning QObject (normally the ``PlayerController``).
        """
        super().__init__(parent)
        self._position = position
        self._duration = duration
        self.lyrics = Lyrics()
        self._path = None             # current song, None if nothing is loaded
        self._title_tag = ""          # title / artist tags of the current song ("" if none)
        self._artist = ""
        self._searched_for = None     # song already searched online (no repeat)
        self._message_shown = False   # bar shows a search message, not the title
        self._bar_visible = False
        self._auto_pending = False    # new song + open bar: search when tags arrive
        self._auto_timer = QTimer(self, singleShot=True, interval=AUTO_LYRIC_WAIT_MS)
        self._auto_timer.timeout.connect(self._auto_search)
        self.search = LyricSearch(self)
        self.search.finished.connect(self._on_online_lyrics)

    # ------------------------------------------------------------ song changes
    def load_song(self, path: str):
        """A new song was loaded: read its ``song.lrc`` and show its file name.

        Args:
            path: Song path. If the bar is open and there is no lyric file, an online
                  search is scheduled (once the tags arrive, see ``set_tags``).
        """
        self._path = path
        self.lyrics = Lyrics(load_lrc_for(path))
        self._title_tag = self._artist = ""
        self._searched_for = None
        self._message_shown = False
        self.text_changed.emit(Path(path).stem)
        self._auto_pending = False
        self._auto_timer.stop()
        if self._bar_visible:
            if self.lyrics:
                log.info("[歌词] 换歌: %s，已有歌词文件 %s", Path(path).name,
                         Path(path).with_suffix(".lrc").name)
            else:
                log.info("[歌词] 换歌: %s，歌词栏开着但没有歌词文件，读取标签后在线搜索",
                         Path(path).name)
                self._auto_pending = True
                self._auto_timer.start()

    def clear(self):
        """No song any more: no lyrics, the bar shows the app name."""
        self._path = None
        self.lyrics = Lyrics()
        self._title_tag = self._artist = ""
        self._message_shown = False
        self._auto_pending = False
        self._auto_timer.stop()
        self.text_changed.emit(APP_NAME_TEXT)

    def set_tags(self, title_tag: str, artist: str, display_title: str):
        """The song's tags are known.

        Args:
            title_tag:     Title tag ("" if none); used for the search.
            artist:        Artist (or "未知音乐家"); used for the search.
            display_title: Title shown on the bar while there are no lyrics (unless a
                           search message is showing).

        Runs a search scheduled by ``load_song``.
        """
        self._title_tag = title_tag
        self._artist = artist
        if not self.lyrics and not self._message_shown:
            self.text_changed.emit(display_title)
        self._auto_search()

    def update_position(self, position_ms: int):
        """Playback moved: show the lyric line for this position (if there are lyrics).

        Args:
            position_ms: Playback position in ms.
        """
        if self.lyrics:
            line = self.lyrics.line_at(position_ms)
            if line is not None:
                self.text_changed.emit(line)

    # ------------------------------------------------------------ the lyric bar
    def set_bar_visible(self, visible: bool):
        """The interface reports whether the lyric bar is open (no search by itself).

        Args:
            visible: True if the bar is shown.
        """
        self._bar_visible = bool(visible)

    def is_bar_visible(self) -> bool:
        """Returns: what the interface last reported with ``set_bar_visible``."""
        return self._bar_visible

    # ------------------------------------------------------------ online search
    def search_online(self) -> bool:
        """Search lrclib.net for the current song's lyrics, in the background.

        Searches only when a song is loaded, it has no lyrics yet, there is no
        ``song.lrc`` next to it, and it wasn't already searched for (a failed search,
        e.g. without internet, may be retried). Title and artist come from the tags
        (the whole file name is the title only if there is no title tag; see
        ``search_terms``). The bar shows 正在搜索歌词… until the answer arrives.

        Returns:
            True if a search was started.
        """
        if self._path is None:
            log.info("[歌词] 没有选中歌曲，不搜索")
            return False
        path = self._path
        lrc = Path(path).with_suffix(".lrc")
        if self.lyrics:
            log.info("[歌词] %s 已有歌词 (%s)，不搜索", Path(path).name, lrc.name)
            return False
        if lrc.is_file():
            log.info("[歌词] 已有歌词文件 %s，但里面没有带时间的歌词行，不搜索", lrc)
            return False
        if path == self._searched_for:
            log.info("[歌词] %s 已经搜索过，不再搜索", Path(path).name)
            return False
        self._searched_for = path
        title, artist = search_terms(self._title_tag, self._artist, Path(path).stem)
        log.info("[歌词] %s 没有歌词文件，开始在线搜索 (标签: 歌名=%r 歌手=%r)", Path(path).name,
                 self._title_tag, self._artist)
        self.text_changed.emit(LYRIC_SEARCHING)
        self._message_shown = True
        self.search.start(path, title, artist, max(0, self._duration()))
        return True

    def _auto_search(self):
        """Run the search a song change asked for (see ``load_song``).

        Called when the tags arrive and by the backup timer; whichever comes first
        searches, the other does nothing. Nothing happens if the bar was closed in the
        meantime.
        """
        if not self._auto_pending:
            return
        self._auto_pending = False
        self._auto_timer.stop()
        if self._bar_visible:
            self.search_online()

    def _on_online_lyrics(self, path: str, lrc, error: str):
        """Search callback (GUI thread): use the downloaded lyrics.

        Args:
            path:  The song that was searched for. If another song is loaded by now,
                   the answer is ignored.
            lrc:   LRC text, or None if nothing was found.
            error: "" or why the search failed.

        Found: saved as ``song.lrc`` next to the song (if that folder is writable) and
        shown at once. Not found: 没有找到歌词. Failed: 歌词搜索失败，请检查网络, and the
        next search request tries again.
        """
        if self._path != path:
            log.info("[歌词] 已换歌，忽略 %s 的搜索结果", Path(path).name)
            return
        if lrc:
            target = Path(path).with_suffix(".lrc")
            if save_lrc_for(path, lrc):
                log.info("[歌词] 已保存到 %s", target)
            else:
                log.info("[歌词] 无法保存 %s (文件夹不可写或文件已存在)，只显示不保存", target)
            self.lyrics = Lyrics(parse_lrc(lrc))
            log.info("[歌词] 显示 %d 行歌词", len(self.lyrics.entries))
            line = self.lyrics.line_at(self._position())
            self.text_changed.emit(line if line is not None else
                                   (self._title_tag or Path(path).stem))
        elif error:
            log.info("[歌词] 搜索失败: %s (下次显示歌词栏时重试)", error)
            self._searched_for = None
            self.text_changed.emit(LYRIC_FAILED)
        else:
            log.info("[歌词] 没有找到带时间轴的歌词")
            self.text_changed.emit(LYRIC_NOT_FOUND)
