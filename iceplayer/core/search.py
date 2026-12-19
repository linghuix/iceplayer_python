"""Searching the playlist: by title, artist, album and file name, and inside the lyrics.

Nothing here knows about windows. The search page (``ui/search_page.py``) asks
``SearchIndex.search`` for results and only draws them.

Results name songs by **path**, never by row: rows shift when songs are added or removed
while the results are open, so the row is looked up only when a result is played
(``PlayerController.play_path``).

Matching is case-insensitive "contains". A query with several words (separated by
spaces) matches a song when every word is found in one of its fields; a lyric line must
contain the whole query.
"""
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from .lrc import load_lrc_for
from .tags import read_tags

SNIPPET_BEFORE = 6        # characters of lyric shown before the match
SNIPPET_LENGTH = 22       # characters of lyric shown in all (about one result row)


@dataclass
class SongEntry:
    """What the index knows about one song.

    Attributes:
        path:   Song file.
        name:   File name without extension (what the playlist shows).
        title / artist / album: Tags ("" when missing).
        lyrics: ``(milliseconds, line)`` from the song's ``.lrc`` ([] without one).
        lrc_stamp: Modification time of that ``.lrc`` (None without one), to notice
                   lyrics downloaded after the song was indexed.
    """
    path: str
    name: str
    title: str = ""
    artist: str = ""
    album: str = ""
    lyrics: list = field(default_factory=list)
    lrc_stamp: float | None = None


@dataclass
class SongHit:
    """A song whose name or tags match.

    Attributes:
        path:  Song file.
        text:  Text to show: the file name as in the playlist, plus
               "  ·  歌手：…" / "专辑：…" when the match is only in a tag.
        spans: ``(start, end)`` character ranges of ``text`` to highlight.
    """
    path: str
    text: str
    spans: list


@dataclass
class LyricHit:
    """A lyric line that contains the query.

    Attributes:
        path:    Song file.
        name:    The song's file name without extension.
        snippet: Part of the line around the match ("…" where it was cut).
        spans:   ``(start, end)`` ranges of ``snippet`` to highlight.
        time_ms: When the line starts (play the song from here).
    """
    path: str
    name: str
    snippet: str
    spans: list
    time_ms: int


@dataclass
class SearchResults:
    """Everything one query found, each list in playlist order (songs: best first)."""
    query: str
    songs: list = field(default_factory=list)
    lyrics: list = field(default_factory=list)


def terms_of(query: str) -> list[str]:
    """The words of a query, lower-cased for matching.

    Args:
        query: Text typed in the search box.

    Returns:
        Non-empty words, e.g. ``"Blue  HORIZON "`` -> ``["blue", "horizon"]``.
    """
    return [word.casefold() for word in query.split()]


def find_spans(text: str, terms) -> list[tuple[int, int]]:
    """Where the search words appear in a text.

    Args:
        text:  Text to search in.
        terms: Lower-cased words (see ``terms_of``).

    Returns:
        Sorted, non-overlapping ``(start, end)`` ranges of every occurrence of every
        word (overlapping or touching ranges are merged).
    """
    folded = text.casefold()
    if len(folded) != len(text):          # rare letters whose case-fold changes length
        folded = text.lower()
    ranges = []
    for term in terms:
        start = folded.find(term)
        while term and start >= 0:
            ranges.append((start, start + len(term)))
            start = folded.find(term, start + 1)
    merged = []
    for start, end in sorted(ranges):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def _contains(text: str, term: str) -> bool:
    """Returns: True if ``term`` (lower-cased) is in ``text``, ignoring case."""
    return term in text.casefold()


def _song_rank(entry: SongEntry, query: str) -> int:
    """How well a matching song fits (lower is better): the whole query at the start of
    the name or title 0, inside them 1, in the artist 2, in the album 3, otherwise 4."""
    name, title = entry.name.casefold(), entry.title.casefold()
    if name.startswith(query) or (title and title.startswith(query)):
        return 0
    if query in name or query in title:
        return 1
    if query in entry.artist.casefold():
        return 2
    if query in entry.album.casefold():
        return 3
    return 4


def match_song(entry: SongEntry, terms) -> SongHit | None:
    """Check one song against the search words.

    Args:
        entry: The song.
        terms: Lower-cased words (see ``terms_of``); every one must be in the name,
               title, artist or album.

    Returns:
        A ``SongHit`` or None. The text is the file name; a tag that contains a word
        missing from the file name is added after it so the match can be seen.
    """
    fields = (entry.name, entry.title, entry.artist, entry.album)
    if not terms or not all(any(_contains(text, term) for text in fields) for term in terms):
        return None
    text = entry.name
    missing = [term for term in terms if not _contains(entry.name, term)]
    for label, value in (("歌名", entry.title), ("歌手", entry.artist), ("专辑", entry.album)):
        if missing and value and any(_contains(value, term) for term in missing):
            text += f"  ·  {label}：{value}"
            missing = [term for term in missing if not _contains(value, term)]
    return SongHit(entry.path, text, find_spans(text, terms))


def lyric_snippet(line: str, query: str) -> tuple[str, list]:
    """Cut a lyric line down to the part around the match.

    Args:
        line:  The whole lyric line.
        query: Lower-cased query that the line contains.

    Returns:
        ``(snippet, spans)``: up to ``SNIPPET_LENGTH`` characters starting
        ``SNIPPET_BEFORE`` characters before the match, with "…" where text was cut,
        and the highlighted ranges inside the snippet.
    """
    at = line.casefold().find(query)
    start = max(0, at - SNIPPET_BEFORE)
    end = min(len(line), max(start + SNIPPET_LENGTH, at + len(query)))
    snippet = ("…" if start > 0 else "") + line[start:end] + ("…" if end < len(line) else "")
    return snippet, find_spans(snippet, [query])


def match_lyrics(entry: SongEntry, query: str) -> LyricHit | None:
    """The first lyric line of a song that contains the query.

    Args:
        entry: The song.
        query: Lower-cased query (the whole text, spaces inside kept).

    Returns:
        A ``LyricHit`` or None.
    """
    if not query:
        return None
    for time_ms, line in entry.lyrics:
        if query in line.casefold():
            snippet, spans = lyric_snippet(line, query)
            return LyricHit(entry.path, entry.name, snippet, spans, time_ms)
    return None


def _lrc_stamp(path: str) -> float | None:
    """Returns: modification time of the song's ``.lrc``, or None if there is none."""
    try:
        return Path(path).with_suffix(".lrc").stat().st_mtime
    except OSError:
        return None


class SearchIndex(QObject):
    """Tags and lyrics of the playlist's songs, read in a background thread and kept for
    searching.

    Reading files can be very slow (on a network drive one song's tags can take a
    quarter of a second), so ``search`` never touches the disk: it uses what has been
    read so far, and a song that hasn't been read yet is matched by its file name only.
    ``refresh`` starts the background reader; ``updated`` tells the window to search
    again when more has been read. ``index_all`` does the same work at once (tests).

    Signals:
        updated(): the background reader added or changed songs, or finished (sent to the
                   main thread).
    """

    updated = Signal()

    def __init__(self, library, parent=None):
        """Create an empty index.

        Args:
            library: The ``SongLibrary`` whose songs are searched (read only).
            parent:  Owning QObject (optional).
        """
        super().__init__(parent)
        self.library = library
        self._entries: dict[str, SongEntry] = {}
        self._lock = threading.Lock()
        self._thread = None
        self._job = None                  # (paths, check_lyrics) waiting for the reader
        self._stop = threading.Event()

    # ------------------------------------------------------------ reading
    def _read(self, path: str, check_lyrics: bool) -> bool:
        """Read one song (tags once; its ``.lrc`` again if ``check_lyrics`` and it changed).

        Returns:
            True if the index changed.
        """
        entry = self._entries.get(path)
        if entry is not None and not check_lyrics:
            return False
        stamp = _lrc_stamp(path)
        changed = False
        if entry is None:
            tags = read_tags(path) if Path(path).is_file() else None
            entry = SongEntry(path, Path(path).stem, tags.title if tags else "",
                              tags.artist if tags else "", tags.album if tags else "")
            changed = True
        if stamp != entry.lrc_stamp:
            entry.lyrics = load_lrc_for(path) if stamp is not None else []
            entry.lrc_stamp = stamp
            changed = True
        with self._lock:
            self._entries[path] = entry
        return changed

    def index_all(self, check_lyrics: bool = False):
        """Read every song not read yet, now, in this thread (and their ``.lrc`` files
        again if ``check_lyrics``)."""
        for path in list(self.library.files):
            self._read(path, check_lyrics)

    def refresh(self, check_lyrics: bool = False):
        """Read the songs not read yet in the background (and look for new or changed
        ``.lrc`` files if ``check_lyrics``, e.g. lyrics downloaded since). Returns at
        once; ``updated`` is emitted as results come in.

        Args:
            check_lyrics: Also re-check every song's ``.lrc`` file.
        """
        with self._lock:       # the reader decides to finish under the same lock
            old = self._job
            self._job = (list(self.library.files), check_lyrics or bool(old and old[1]))
            if self._thread is None:
                self._stop.clear()
                self._thread = threading.Thread(target=self._work, name="search-index", daemon=True)
                self._thread.start()

    def is_reading(self) -> bool:
        """Returns: True while the background reader is working."""
        return self._thread is not None

    def stop(self):
        """Ask the background reader to stop (when the player closes)."""
        self._stop.set()

    def _work(self):
        """Background thread: do the waiting job (and any job queued meanwhile), telling
        the window every half second when something changed, and always at the end."""
        last_report = time.monotonic()
        dirty = False
        while True:
            with self._lock:
                job, self._job = self._job, None
                if job is None or self._stop.is_set():
                    self._thread = None   # finished: the next refresh() starts a new reader
                    break
            paths, check_lyrics = job
            for path in paths:
                if self._stop.is_set():
                    break
                try:
                    dirty = self._read(path, check_lyrics) or dirty
                except Exception:        # an unreadable file must not end the reader
                    continue
                if dirty and time.monotonic() - last_report > 0.5:
                    self._report()
                    dirty, last_report = False, time.monotonic()
        if not self._stop.is_set():
            self._report()                # always: the window stops showing "reading…"

    def _report(self):
        """Emit ``updated`` (queued to the main thread); ignored once the index is gone."""
        try:
            self.updated.emit()
        except RuntimeError:
            pass

    # ------------------------------------------------------------ searching
    def search(self, query: str) -> SearchResults:
        """Search the playlist using what has been read so far (no file access).

        Args:
            query: Text typed in the search box.

        Returns:
            ``SearchResults``: matching songs (best match first, then playlist order)
            and songs with a matching lyric line (playlist order). Empty for a blank
            query. Songs not read yet match by file name only.
        """
        terms = terms_of(query)
        results = SearchResults(query)
        if not terms:
            return results
        whole = " ".join(query.split()).casefold()
        ranked = []
        for order, path in enumerate(list(self.library.files)):
            entry = self._entries.get(path) or SongEntry(path, Path(path).stem)
            hit = match_song(entry, terms)
            if hit is not None:
                ranked.append((_song_rank(entry, whole), order, hit))
            lyric = match_lyrics(entry, whole)
            if lyric is not None:
                results.lyrics.append(lyric)
        results.songs = [hit for _rank, _order, hit in sorted(ranked, key=lambda item: item[:2])]
        return results
