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
import os
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from .lrc import load_lrc_for
from .tags import Tags, read_tags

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
        lrc_stamp: Modification time (ns) of that ``.lrc`` when it was read (None
                   without one), to notice lyrics downloaded or changed later.
        size / mtime_ns: The song file when its tags were read, to notice a changed file.
    """
    path: str
    name: str
    title: str = ""
    artist: str = ""
    album: str = ""
    lyrics: list = field(default_factory=list)
    lrc_stamp: int | None = None
    size: int | None = None
    mtime_ns: int | None = None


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


def _list_folder(folder: str) -> dict[str, tuple[int, int]] | None:
    """One listing of a folder: every file's size and modification time.

    On Windows the listing already carries both, so this is **one** request to the
    drive however many songs the folder has (checking songs one by one would be one
    request each, which on a network drive is 25-35 ms per song).

    Args:
        folder: Folder path.

    Returns:
        ``{file name casefolded: (size, mtime_ns)}``, or None if the folder can't be
        read (missing, drive not connected).
    """
    try:
        with os.scandir(folder) as entries:
            listing = {}
            for entry in entries:
                try:
                    stat = entry.stat()
                except OSError:
                    continue
                listing[entry.name.casefold()] = (stat.st_size, stat.st_mtime_ns)
            return listing
    except OSError:
        return None


def _by_folder(paths) -> dict[str, list[str]]:
    """Group song paths by their folder, keeping playlist order inside each group."""
    groups: dict[str, list[str]] = {}
    for path in paths:
        groups.setdefault(str(Path(path).parent), []).append(path)
    return groups


class SearchIndex(QObject):
    """What is known about the playlist's songs (tags, lyrics, whether the file is
    there), kept for searching and saved in the song database.

    Reading the music files can be very slow (on a network drive one song's tags can
    take a quarter of a second), so:

    * at start the index is filled from the database at once (no file access);
    * ``refresh`` checks the songs in a background thread: one listing per folder
      tells which files are missing, which changed since their tags were read and
      which ``.lrc`` files are new or changed; only those are read again, and the
      results are saved in the database;
    * ``search`` never touches the disk: a song never read yet matches by file name.

    ``index_all`` does the same work as ``refresh`` at once, in the calling thread.

    Signals:
        updated():          songs were read or changed, or a check finished (sent to
                            the main thread).
        missing_found(list): paths a check didn't find (their folder listing doesn't
                            have them, or the folder can't be read).
    """

    updated = Signal()
    missing_found = Signal(list)

    def __init__(self, library, database=None, parent=None):
        """Create the index, filled with what the database knows.

        Args:
            library:  The ``SongLibrary`` whose songs are searched (read only).
            database: ``SongDatabase`` to load from and save to (None: memory only).
            parent:   Owning QObject (optional).
        """
        super().__init__(parent)
        self.library = library
        self.database = database
        self._entries: dict[str, SongEntry] = {}
        if database is not None:
            for path, info in database.load_songs().items():
                if info["size"] is not None:
                    self._entries[path] = SongEntry(
                        path, Path(path).stem, info["title"], info["artist"], info["album"],
                        info["lyrics"], info["lrc_mtime_ns"], info["size"], info["mtime_ns"])
        self._lock = threading.Lock()
        self._thread = None
        self._job = None                  # paths waiting for the background check
        self._stop = threading.Event()

    def tags_for(self, path: str) -> Tags | None:
        """The stored tags of a song (no file access).

        Returns:
            Its ``Tags``, or None if it was never read.
        """
        entry = self._entries.get(path)
        return Tags(entry.title, entry.artist, entry.album) if entry is not None else None

    # ------------------------------------------------------------ checking
    def _check_song(self, path: str, listing: dict) -> SongEntry | None:
        """Bring one song up to date with its folder listing.

        Returns:
            The new entry if anything changed (tags read again, lyrics new / changed /
            gone), else None.
        """
        stamp = listing[Path(path).name.casefold()]
        entry = self._entries.get(path)
        changed = None
        if entry is None or (entry.size, entry.mtime_ns) != stamp:
            tags = read_tags(path)
            changed = SongEntry(path, Path(path).stem, tags.title, tags.artist, tags.album,
                                entry.lyrics if entry else [], entry.lrc_stamp if entry else None,
                                stamp[0], stamp[1])
        lrc = listing.get((Path(path).stem + ".lrc").casefold())
        lrc_stamp = lrc[1] if lrc else None
        if lrc_stamp != (changed or entry).lrc_stamp:
            changed = replace(changed or entry, lyrics=load_lrc_for(path) if lrc else [],
                              lrc_stamp=lrc_stamp)
        return changed

    def _run(self, paths: list[str], report_every: float | None) -> bool:
        """Check ``paths`` folder by folder (see the class docstring).

        Args:
            paths:        Songs to check.
            report_every: Seconds between ``updated`` signals while working (None: no
                          signals until the end).

        Returns:
            True if it finished (False if stopped).
        """
        last_report = time.monotonic()
        dirty = False
        for folder, group in _by_folder(paths).items():
            if self._stop.is_set():
                return False
            listing = _list_folder(folder) or {}
            missing, changed = [], {}
            for path in group:
                if self._stop.is_set():
                    break
                if Path(path).name.casefold() not in listing:
                    missing.append(path)
                    continue
                try:
                    entry = self._check_song(path, listing)
                except Exception:        # an unreadable file must not end the check
                    continue
                if entry is not None:
                    with self._lock:
                        self._entries[path] = entry
                    changed[path] = entry
                    dirty = True
                if report_every is not None and dirty and time.monotonic() - last_report > report_every:
                    self._save(changed)
                    changed = {}
                    self._emit(self.updated)
                    dirty, last_report = False, time.monotonic()
            self._save(changed)
            if missing:
                self._emit(self.missing_found, missing)
        return not self._stop.is_set()

    def _save(self, entries: dict):
        """Store changed entries in the database (if there is one)."""
        if self.database is None or not entries:
            return
        try:
            self.database.save_songs({path: {
                "title": e.title, "artist": e.artist, "album": e.album, "size": e.size,
                "mtime_ns": e.mtime_ns, "lrc_mtime_ns": e.lrc_stamp, "lyrics": e.lyrics}
                for path, e in entries.items()})
        except Exception:                # the index still works without saving
            pass

    def index_all(self):
        """Check every song of the playlist now, in this thread (tests)."""
        self._stop.clear()
        self._run(list(self.library.files), None)

    def refresh(self):
        """Check the playlist's songs in the background (new / changed / missing files,
        new / changed ``.lrc``). Returns at once; ``updated`` is emitted as results
        come in and when the check is done, ``missing_found`` for missing songs."""
        with self._lock:       # the checker decides to finish under the same lock
            self._job = list(self.library.files)
            if self._thread is None:
                self._stop.clear()
                self._thread = threading.Thread(target=self._work, name="search-index", daemon=True)
                self._thread.start()

    def is_reading(self) -> bool:
        """Returns: True while the background check is working."""
        return self._thread is not None

    def stop(self):
        """Ask the background check to stop (when the player closes)."""
        self._stop.set()

    def _work(self):
        """Background thread: do the waiting job (and any job queued meanwhile)."""
        while True:
            with self._lock:
                job, self._job = self._job, None
                if job is None or self._stop.is_set():
                    self._thread = None   # finished: the next refresh() starts a new one
                    break
            self._run(job, report_every=0.5)
        if not self._stop.is_set():
            self._emit(self.updated)      # always: the window stops showing "reading…"

    @staticmethod
    def _emit(signal, *args):
        """Emit a signal (queued to the main thread); ignored once the index is gone."""
        try:
            signal.emit(*args)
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
