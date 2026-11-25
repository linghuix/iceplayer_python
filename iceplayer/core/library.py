"""Song management: the playlist (song paths in order), the current song and which songs
are missing or unplayable ("失效").

``SongLibrary`` only holds data and announces changes with Qt signals; it never touches
a window. ``PlayerController`` decides what to do (e.g. stop playback before removing the
playing song), and the playlist view redraws itself from the signals.
"""
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from .playlist import is_audio


def audio_files_in(folder) -> list[str]:
    """The playable songs directly inside a folder.

    Args:
        folder: Folder path (str or Path). Sub-folders are not searched.

    Returns:
        Paths of the audio files (by extension, see ``is_audio``), sorted by name.
    """
    return sorted(str(entry) for entry in Path(folder).iterdir()
                  if entry.is_file() and is_audio(str(entry)))


class SongLibrary(QObject):
    """The playlist and the current song.

    Signals:
        songs_added(int, list):   first new row, and the new paths (in order).
        song_removed(int):        the row that was removed.
        cleared():                every song was removed.
        current_changed(int):     row of the current song, -1 for none.
        invalid_changed(int, bool): a row was marked missing/unplayable (True) or OK.

    Attributes:
        files (list[str]): song paths in playlist order (row i = files[i]). Read it;
                           change it only through the methods below.
        current_index (int): row of the loaded song, -1 if none.
    """

    songs_added = Signal(int, list)
    song_removed = Signal(int)
    cleared = Signal()
    current_changed = Signal(int)
    invalid_changed = Signal(int, bool)

    def __init__(self, parent=None):
        """Create an empty library.

        Args:
            parent: Owning QObject (normally the ``PlayerController``).
        """
        super().__init__(parent)
        self.files: list[str] = []
        self.current_index = -1
        self._invalid: set[str] = set()   # paths marked missing/unplayable

    def __len__(self):
        """Returns: the number of songs."""
        return len(self.files)

    def add(self, paths) -> list[str]:
        """Append songs to the end of the playlist.

        Args:
            paths: Iterable of file paths (str or Path). Paths already in the list are
                   skipped; files that don't exist are added and marked missing.

        Returns:
            The paths actually added (normalised). ``songs_added`` is emitted once if
            any were added, then ``invalid_changed`` for each one that doesn't exist.
        """
        first = len(self.files)
        added = []
        for path in paths:
            path = str(Path(path))
            if path in self.files or path in added:
                continue
            added.append(path)
        if added:
            self.files.extend(added)
            self.songs_added.emit(first, list(added))
            for i, path in enumerate(added):
                if not Path(path).exists():
                    self.mark_invalid(first + i)
        return added

    def remove(self, row: int) -> bool:
        """Remove one song.

        Args:
            row: Playlist row; out-of-range values are ignored. Removing a row above the
                 current song keeps ``current_index`` on the same song; removing the
                 current song itself makes it -1 (callers stop playback first).

        Returns:
            True if a song was removed.
        """
        if not 0 <= row < len(self.files):
            return False
        if row == self.current_index:
            self.set_current(-1)
        elif row < self.current_index:
            self.current_index -= 1
        self._invalid.discard(self.files[row])
        del self.files[row]
        self.song_removed.emit(row)
        return True

    def clear(self):
        """Remove every song; there is no current song afterwards."""
        self.files.clear()
        self._invalid.clear()
        self.current_index = -1
        self.cleared.emit()

    def set_current(self, row: int):
        """Make a row the current song (or -1 for none) and emit ``current_changed``.

        Args:
            row: Playlist row or -1.
        """
        self.current_index = row
        self.current_changed.emit(row)

    def current_path(self) -> str | None:
        """Returns: the path of the current song, or None if there is none."""
        if 0 <= self.current_index < len(self.files):
            return self.files[self.current_index]
        return None

    def index_of(self, path) -> int:
        """Row of a song.

        Args:
            path: Song path (str or Path).

        Returns:
            Its row, or -1 if it isn't in the playlist.
        """
        try:
            return self.files.index(str(Path(path)))
        except ValueError:
            return -1

    def mark_invalid(self, row: int, invalid: bool = True):
        """Mark a row as missing/unplayable ("失效") or as fine again.

        Args:
            row:     Playlist row; ignored if out of range (e.g. -1).
            invalid: True to mark it, False to clear the mark.
        """
        if 0 <= row < len(self.files):
            (self._invalid.add if invalid else self._invalid.discard)(self.files[row])
            self.invalid_changed.emit(row, invalid)

    def is_invalid(self, row: int) -> bool:
        """Returns: True if a row is marked missing/unplayable (False if out of range)."""
        return 0 <= row < len(self.files) and self.files[row] in self._invalid
