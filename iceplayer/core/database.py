"""The local song database: one SQLite file (``IceList.db``, next to ``IceList.json``).

It keeps everything the player needs to start and to search without touching the
music files, which can be very slow to reach (a network drive needs a round trip of
25-35 ms per file operation):

* the playlist (song order), the volume and the play mode;
* for every song: its tags (title / artist / album), the size and modification time
  of the file when they were read (to notice changed files), and the lyric lines of
  its ``.lrc`` with that file's modification time.

The ``.lrc`` files next to the songs stay the real lyrics (other players use them too);
the database only keeps a copy of their text for searching.

The first time, the playlist is imported from the old ``IceList.json``, which is never
changed or deleted (it stays as a backup). A damaged database file is put aside as
``IceList.db.broken`` and a new one is started; a folder that can't be written gives a
database in memory, so the player always runs.

Plain Python (``sqlite3``), no Qt. Safe to use from several threads: every call takes a
lock, and every change is one transaction (a crash never leaves half a change).
"""
import json
import sqlite3
import threading
import time
from pathlib import Path

#: Version of the tables below, kept in ``PRAGMA user_version``. Raise it and add an
#: entry to ``_UPGRADES`` when the tables change.
SCHEMA_VERSION = 1

#: The playlist the player shows (more playlists can be added later).
DEFAULT_PLAYLIST = 1

_SCHEMA = """
CREATE TABLE settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE songs (
    id           INTEGER PRIMARY KEY,
    path         TEXT NOT NULL UNIQUE,
    title        TEXT NOT NULL DEFAULT '',
    artist       TEXT NOT NULL DEFAULT '',
    album        TEXT NOT NULL DEFAULT '',
    size         INTEGER,            -- the file when its tags were read (NULL: not read)
    mtime_ns     INTEGER,
    lrc_mtime_ns INTEGER,            -- its .lrc when the lyrics were read (NULL: none)
    lyrics       TEXT NOT NULL DEFAULT '[]',   -- JSON [[milliseconds, line], ...]
    added_at     REAL NOT NULL
);
CREATE TABLE playlists (
    id   INTEGER PRIMARY KEY,
    name TEXT NOT NULL
);
CREATE TABLE playlist_items (
    playlist_id INTEGER NOT NULL REFERENCES playlists(id) ON DELETE CASCADE,
    position    INTEGER NOT NULL,
    song_id     INTEGER NOT NULL REFERENCES songs(id),
    PRIMARY KEY (playlist_id, position)
);
INSERT INTO playlists (id, name) VALUES (1, '默认歌单');
"""

#: ``{old version: SQL that upgrades it to old version + 1}`` (none yet).
_UPGRADES: dict[int, str] = {}

#: Song fields stored by ``save_songs`` / returned by ``load_songs``.
SONG_FIELDS = ("title", "artist", "album", "size", "mtime_ns", "lrc_mtime_ns", "lyrics")


def database_path_for(state_file) -> Path:
    """Where the database lives for a given ``IceList.json``.

    Args:
        state_file: The old playlist file (normally ``IceList.json``).

    Returns:
        The same path with ``.db`` instead (``IceList.db``).
    """
    return Path(state_file).with_suffix(".db")


class SongDatabase:
    """The open database file (see the module docstring).

    Attributes:
        path (Path):        The database file.
        in_memory (bool):   True if the file couldn't be opened or created (nothing
                            is kept after the player closes).
        set_aside (Path | None): Where a damaged file was moved, if one was.
    """

    def __init__(self, path):
        """Open the database, creating or upgrading its tables if needed.

        Args:
            path: The database file (created if missing).
        """
        self.path = Path(path)
        self.in_memory = False
        self.set_aside = None
        self._lock = threading.RLock()
        try:
            self._conn = self._open(self.path)
        except sqlite3.OperationalError:          # can't open/create the file at all
            self._conn = self._open(":memory:")
            self.in_memory = True
        except sqlite3.DatabaseError:             # not a database / damaged
            self.set_aside = self._move_aside()
            try:
                self._conn = self._open(self.path)
            except sqlite3.DatabaseError:
                self._conn = self._open(":memory:")
                self.in_memory = True

    @staticmethod
    def _open(target) -> sqlite3.Connection:
        """Connect and make sure the tables exist at the current version."""
        conn = sqlite3.connect(str(target), check_same_thread=False, timeout=5)
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            # Write-ahead log: a save costs ~1 ms instead of ~10 ms, and a crash of the
            # player still never loses or damages a finished save.
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:      # new file: all tables in one transaction
                conn.executescript(f"BEGIN; {_SCHEMA} PRAGMA user_version = {SCHEMA_VERSION}; COMMIT;")
            while version in _UPGRADES:
                conn.executescript(f"BEGIN; {_UPGRADES[version]}"
                                   f" PRAGMA user_version = {version + 1}; COMMIT;")
                version += 1
            conn.execute("SELECT 1 FROM songs LIMIT 1").fetchall()   # really readable
        except sqlite3.DatabaseError:
            conn.close()
            raise
        return conn

    def _move_aside(self) -> Path | None:
        """Rename a damaged database file so a new one can be started."""
        target = self.path.with_name(self.path.name + ".broken")
        try:
            if target.exists():
                target = self.path.with_name(f"{self.path.name}.broken-{int(time.time())}")
            self.path.replace(target)
            return target
        except OSError:
            return None

    def close(self):
        """Close the file (further calls fail)."""
        with self._lock:
            self._conn.close()

    # ------------------------------------------------------------ playlist + settings
    def has_state(self) -> bool:
        """Returns: True once a playlist has been saved (False for a new database)."""
        with self._lock:
            return self._conn.execute(
                "SELECT 1 FROM settings WHERE key = 'saved'").fetchone() is not None

    def load_state(self) -> dict:
        """Read the playlist, volume and play mode.

        Returns:
            ``{"files": list[str], "volume": int 0-100, "mode": int 0-3}`` (the same
            shape as ``playlist.load_state``); defaults ``[]``, 100, 0.
        """
        with self._lock:
            files = [row[0] for row in self._conn.execute(
                "SELECT s.path FROM playlist_items i JOIN songs s ON s.id = i.song_id"
                " WHERE i.playlist_id = ? ORDER BY i.position", (DEFAULT_PLAYLIST,))]
            settings = dict(self._conn.execute("SELECT key, value FROM settings"))
        volume = _int(settings.get("volume"), 100)
        mode = _int(settings.get("mode"), 0)
        return {"files": files, "volume": max(0, min(100, volume)),
                "mode": mode if 0 <= mode <= 3 else 0}

    def save_state(self, files: list[str], volume: int, mode: int):
        """Replace the playlist and save the volume and play mode (one transaction).

        Args:
            files:  Song paths in playlist order (new songs are added to ``songs``;
                    songs taken off the playlist keep their stored information).
            volume: Volume 0-100.
            mode:   ``PlayMode`` value 0-3.
        """
        now = time.time()
        with self._lock, self._conn:
            self._conn.executemany("INSERT OR IGNORE INTO songs (path, added_at) VALUES (?, ?)",
                                   [(path, now) for path in files])
            ids = dict(self._conn.execute("SELECT path, id FROM songs"))
            self._conn.execute("DELETE FROM playlist_items WHERE playlist_id = ?",
                               (DEFAULT_PLAYLIST,))
            self._conn.executemany(
                "INSERT INTO playlist_items (playlist_id, position, song_id) VALUES (?, ?, ?)",
                [(DEFAULT_PLAYLIST, position, ids[path]) for position, path in enumerate(files)])
            self._conn.executemany(
                "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                [("volume", str(int(volume))), ("mode", str(int(mode))), ("saved", "1")])

    # ------------------------------------------------------------ song information
    def load_songs(self) -> dict[str, dict]:
        """Everything stored about the songs.

        Returns:
            ``{path: {"title", "artist", "album", "size", "mtime_ns", "lrc_mtime_ns",
            "lyrics"}}``; ``lyrics`` is a list of ``(milliseconds, line)``, ``size`` /
            ``mtime_ns`` are None for a song whose tags were never read.
        """
        with self._lock:
            rows = self._conn.execute(
                "SELECT path, title, artist, album, size, mtime_ns, lrc_mtime_ns, lyrics"
                " FROM songs").fetchall()
        songs = {}
        for path, *values in rows:
            info = dict(zip(SONG_FIELDS, values))
            info["lyrics"] = _lyrics_from_json(info["lyrics"])
            songs[path] = info
        return songs

    def save_songs(self, songs: dict[str, dict]):
        """Store the information of some songs (one transaction).

        Args:
            songs: ``{path: {field: value}}`` with the fields of ``load_songs``.
        """
        if not songs:
            return
        now = time.time()
        rows = [(path, info.get("title", ""), info.get("artist", ""), info.get("album", ""),
                 info.get("size"), info.get("mtime_ns"), info.get("lrc_mtime_ns"),
                 json.dumps([list(line) for line in info.get("lyrics", [])], ensure_ascii=False),
                 now)
                for path, info in songs.items()]
        with self._lock, self._conn:
            self._conn.executemany(
                "INSERT INTO songs (path, title, artist, album, size, mtime_ns, lrc_mtime_ns,"
                " lyrics, added_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(path) DO UPDATE SET title = excluded.title,"
                " artist = excluded.artist, album = excluded.album, size = excluded.size,"
                " mtime_ns = excluded.mtime_ns, lrc_mtime_ns = excluded.lrc_mtime_ns,"
                " lyrics = excluded.lyrics", rows)


def _int(text, default: int) -> int:
    """``int(text)``, or ``default`` if it isn't a number."""
    try:
        return int(text)
    except (TypeError, ValueError):
        return default


def _lyrics_from_json(text: str) -> list[tuple[int, str]]:
    """Stored lyric lines back as ``(milliseconds, line)``; [] if unreadable."""
    try:
        return [(int(ms), str(line)) for ms, line in json.loads(text)]
    except (TypeError, ValueError):
        return []
