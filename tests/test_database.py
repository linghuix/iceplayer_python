"""Tests for ``iceplayer.core.database``: the local SQLite file that keeps the playlist,
volume, play mode and each song's tags and lyrics.

Covers: a new database, saving and reading the playlist (order, duplicates of stored
songs, Chinese paths), settings limits, song information (tags, file stamps, lyrics),
keeping a removed song's information, upgrades of the version number, a damaged file
(put aside, new one started), a folder that can't be written (database in memory), and
use from two threads.
"""
import sqlite3
import threading

from iceplayer.core.database import SCHEMA_VERSION, SongDatabase, database_path_for

SONGS = [r"Z:\音乐\晚风.mp3", r"Z:\音乐\Sunrise.flac", r"D:\Music\a.wav"]


def test_database_lives_next_to_the_old_playlist_file(tmp_path):
    assert database_path_for(tmp_path / "IceList.json") == tmp_path / "IceList.db"


def test_new_database_is_empty_with_defaults(tmp_path):
    db = SongDatabase(tmp_path / "IceList.db")
    assert not db.has_state()
    assert db.load_state() == {"files": [], "volume": 100, "mode": 0}
    assert db.load_songs() == {}
    assert not db.in_memory and (tmp_path / "IceList.db").exists()


def test_playlist_volume_and_mode_are_kept(tmp_path):
    db = SongDatabase(tmp_path / "IceList.db")
    db.save_state(SONGS, 35, 3)
    db.close()
    again = SongDatabase(tmp_path / "IceList.db")
    assert again.has_state()
    assert again.load_state() == {"files": SONGS, "volume": 35, "mode": 3}


def test_saving_again_replaces_the_order(tmp_path):
    db = SongDatabase(tmp_path / "IceList.db")
    db.save_state(SONGS, 50, 0)
    db.save_state([SONGS[2], SONGS[0]], 50, 0)
    assert db.load_state()["files"] == [SONGS[2], SONGS[0]]
    db.save_state([], 50, 0)
    assert db.load_state()["files"] == []
    assert db.has_state()                     # an emptied playlist is still "saved"


def test_bad_settings_fall_back(tmp_path):
    db = SongDatabase(tmp_path / "IceList.db")
    db.save_state([], 50, 1)
    with db._conn:
        db._conn.execute("UPDATE settings SET value = '250' WHERE key = 'volume'")
        db._conn.execute("UPDATE settings SET value = 'x' WHERE key = 'mode'")
    assert db.load_state()["volume"] == 100 and db.load_state()["mode"] == 0


def test_song_information_round_trip(tmp_path):
    db = SongDatabase(tmp_path / "IceList.db")
    info = {"title": "晚风", "artist": "歌手A/歌手B", "album": "夏日", "size": 5_400_000,
            "mtime_ns": 1_700_000_000_123_456_789, "lrc_mtime_ns": 1_700_000_001_000_000_000,
            "lyrics": [(0, "前奏"), (72_340, "晚风吹过安静的海岸")]}
    db.save_songs({SONGS[0]: info})
    assert db.load_songs() == {SONGS[0]: info}
    db.save_songs({SONGS[0]: dict(info, title="晚风（新版）", lyrics=[])})
    stored = db.load_songs()[SONGS[0]]
    assert stored["title"] == "晚风（新版）" and stored["lyrics"] == []


def test_songs_in_the_playlist_without_information_yet(tmp_path):
    db = SongDatabase(tmp_path / "IceList.db")
    db.save_state(SONGS[:1], 100, 0)
    assert db.load_songs()[SONGS[0]]["size"] is None       # not read yet


def test_information_is_kept_when_a_song_leaves_the_playlist(tmp_path):
    """Taking a song off and adding it back doesn't need its tags read again."""
    db = SongDatabase(tmp_path / "IceList.db")
    db.save_songs({SONGS[0]: {"title": "晚风", "size": 1, "mtime_ns": 2}})
    db.save_state(SONGS, 100, 0)
    db.save_state(SONGS[1:], 100, 0)
    assert db.load_songs()[SONGS[0]]["title"] == "晚风"
    db.save_state(SONGS, 100, 0)
    assert db.load_state()["files"] == SONGS


def test_version_number_is_set(tmp_path):
    db = SongDatabase(tmp_path / "IceList.db")
    assert db._conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION


def test_damaged_file_is_put_aside(tmp_path):
    path = tmp_path / "IceList.db"
    path.write_bytes(b"this is not a database" * 100)
    db = SongDatabase(path)
    assert db.set_aside == tmp_path / "IceList.db.broken"
    assert db.set_aside.read_bytes().startswith(b"this is not")   # kept, not deleted
    assert not db.in_memory and not db.has_state()
    db.save_state(SONGS, 100, 0)
    assert SongDatabase(path).load_state()["files"] == SONGS


def test_damaged_twice_keeps_both_copies(tmp_path):
    path = tmp_path / "IceList.db"
    (tmp_path / "IceList.db.broken").write_bytes(b"older")
    path.write_bytes(b"garbage" * 100)
    db = SongDatabase(path)
    assert db.set_aside.name.startswith("IceList.db.broken-")
    assert (tmp_path / "IceList.db.broken").read_bytes() == b"older"


def test_unwritable_place_gives_a_database_in_memory(tmp_path):
    db = SongDatabase(tmp_path / "missing folder" / "IceList.db")
    assert db.in_memory
    db.save_state(SONGS, 20, 2)               # still works while the player runs
    assert db.load_state()["files"] == SONGS


def test_use_from_two_threads(tmp_path):
    """The background reader saves song information while the window saves the playlist."""
    db = SongDatabase(tmp_path / "IceList.db")
    errors = []

    def writer(start):
        try:
            for i in range(50):
                db.save_songs({f"Z:\\{start}-{i}.mp3": {"title": str(i), "size": i, "mtime_ns": i}})
        except sqlite3.Error as error:       # pragma: no cover - reported below
            errors.append(error)
    threads = [threading.Thread(target=writer, args=(n,)) for n in range(2)]
    for thread in threads:
        thread.start()
    for _ in range(50):
        db.save_state(SONGS, 100, 0)
    for thread in threads:
        thread.join()
    assert errors == []
    assert len(db.load_songs()) == 100 + len(SONGS)
