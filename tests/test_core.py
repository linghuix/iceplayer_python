"""Unit tests for the business layer (iceplayer/core), with no window at all.

What is tested
--------------
1. ``SongLibrary``         the playlist: adding (duplicates, missing files), removing
                           (the current-song index follows), clearing, the 失效 marks,
                           and the signals it sends.
2. ``audio_files_in``      scanning a folder for songs.
3. ``PlaybackController``  volume (clamping, signal), unloading, the pause fade-out.
4. ``LyricService``        local lyrics follow the position; the bar text when songs
                           change; the online search rules (only with the bar open, once
                           per song, retry after a failure, late answers ignored).
5. ``PlayerController``    the entry point: saving / restoring state, play modes at the
                           end of a song, removing the playing song, SongInfo from tags.

How it is tested
----------------
Each service is created on its own (``PlayerController`` creates the other three) and
its Qt signals are recorded into lists. Before the refactor this logic lived inside the
main window and could only be tested through it. Songs are short generated WAV/MP3
files; the online search uses the fake lrclib server from conftest (no internet).

How to run
----------
    python -m pytest tests/test_core.py -v
"""
import time
from pathlib import Path

import pytest

from conftest import make_mp3, make_wav, process, saved_state, wait_until
from iceplayer.core import lyric_service as ls
from iceplayer.core.controller import PlayerController, SongInfo, cover_file_for
from iceplayer.core.library import SongLibrary, audio_files_in
from iceplayer.core.playback import PlaybackController
from iceplayer.core.playlist import PlayMode


def record(signal):
    """Collect every emission of a Qt signal.

    Args:
        signal: A bound Qt signal.

    Returns:
        A list that receives one entry per emission (the argument, a tuple of the
        arguments, or None for signals without arguments).
    """
    got = []
    signal.connect(lambda *args: got.append(args[0] if len(args) == 1 else (args or None)))
    return got


# =============================================================== 1. SongLibrary
def test_library_add_skips_duplicates_and_marks_missing(qapp, songs, tmp_path):
    """Input: 3 songs, one of them twice, plus a missing file. Expected: 4 rows and one
    songs_added signal. The files aren't checked here (that is slow on network drives;
    the controller's background check marks missing ones)."""
    lib = SongLibrary()
    added, invalid = record(lib.songs_added), record(lib.invalid_changed)
    missing = str(tmp_path / "gone.mp3")
    assert lib.add(songs + [songs[0], missing]) == songs + [missing]
    assert lib.files == songs + [missing] and len(lib) == 4
    assert added == [(0, songs + [missing])]
    assert invalid == [] and not lib.is_invalid(3)
    assert lib.add([songs[1]]) == [] and len(added) == 1     # nothing new: no signal


def test_library_remove_keeps_current_on_the_same_song(qapp, songs):
    """Removing a row above the current song shifts the index; below leaves it; the
    current row itself makes it -1 (with a current_changed(-1) signal)."""
    lib = SongLibrary()
    lib.add(songs)
    lib.set_current(2)
    removed, current = record(lib.song_removed), record(lib.current_changed)
    assert lib.remove(0) and lib.current_index == 1 and lib.current_path() == songs[2]
    assert lib.remove(5) is False                              # out of range
    assert lib.remove(1) and lib.current_index == -1 and lib.current_path() is None
    assert removed == [0, 1] and current == [-1]


def test_library_invalid_marks_follow_their_song(qapp, songs):
    """A 失效 mark belongs to the song, not the row: after removing a row above it, the
    mark moves up with the song; clearing forgets all marks."""
    lib = SongLibrary()
    lib.add(songs)
    lib.mark_invalid(2)
    lib.remove(0)
    assert lib.is_invalid(1) and not lib.is_invalid(0)
    lib.mark_invalid(1, False)
    assert not lib.is_invalid(1)
    lib.mark_invalid(1)
    cleared = record(lib.cleared)
    lib.clear()
    assert cleared == [None] and lib.files == [] and lib.current_index == -1
    assert not lib.is_invalid(0)


def test_library_index_of(qapp, songs):
    """index_of finds a song (by normalised path) or returns -1."""
    lib = SongLibrary()
    lib.add(songs)
    assert lib.index_of(Path(songs[1])) == 1 and lib.index_of("nope.mp3") == -1


# =============================================================== 2. audio_files_in
def test_audio_files_in_folder(music_dir):
    """Only the audio files of the folder, sorted; notes.txt is skipped."""
    assert [Path(p).name for p in audio_files_in(music_dir)] == ["alpha.wav", "gamma.wav", "测试歌曲.wav"]


# =============================================================== 3. PlaybackController
def test_playback_volume(qapp):
    """Volume is clamped to 0-100, applied to the audio output, and announced once."""
    pb = PlaybackController()
    got = record(pb.volume_changed)
    pb.set_volume(40)
    pb.set_volume(40)
    pb.set_volume(150)
    assert got == [40, 100] and pb.volume() == 100
    assert abs(pb.audio.volume() - 1.0) < 0.01
    pb.set_volume(-5)
    assert pb.volume() == 0 and abs(pb.audio.volume()) < 0.01


def test_playback_starts_stopped(qapp):
    """A new player has no song: stopped, nothing loaded, duration 0; unload is safe."""
    pb = PlaybackController()
    assert pb.is_stopped() and not pb.is_playing() and not pb.has_source()
    assert pb.duration() == 0
    pb.unload()
    assert pb.is_stopped()


def test_playback_pause_fades_out_and_stays_silent(qapp, songs):
    """Playing a song, then pause_with_fade: the volume falls, playback pauses, and the
    output stays silent while paused (the user volume 80 is kept and comes back when
    playback resumes). Restoring full volume at the moment of pausing let sound still
    buffered for the speakers come out loud: the harsh click at the end of the fade."""
    pb = PlaybackController()
    pb.set_volume(80)
    playing = record(pb.playing_changed)
    pb.load(songs[1])
    assert wait_until(pb.is_playing)
    pb.pause_with_fade()
    assert pb.is_fading()
    assert wait_until(pb.is_paused)
    assert not pb.is_fading() and pb.audio.volume() == 0.0 and pb.volume() == 80
    process(200)
    assert pb.audio.volume() == 0.0                       # still silent while paused
    pb.play()
    assert abs(pb.audio.volume() - 0.8) < 0.01            # the next Play isn't silent
    assert playing[0] is True and False in playing
    pb.unload()


def test_volume_change_while_paused_applies_on_resume(qapp):
    """Moving the volume slider while paused after a fade doesn't unmute the output;
    the new volume is used when playback resumes."""
    pb = PlaybackController()
    pb.set_volume(80)
    pb._fade_elapsed_ms = lambda: 1000            # fade finished
    pb._fade_step()
    assert pb.audio.volume() == 0.0
    pb.set_volume(30)
    assert pb.volume() == 30 and pb.audio.volume() == 0.0
    pb.play()
    assert abs(pb.audio.volume() - 0.3) < 0.01
    pb.unload()


def test_fade_falls_evenly_in_decibels(qapp):
    """The fade lowers the level evenly in decibels (how ears hear loudness), from full
    volume to FADE_FLOOR_DB (-60 dB) over FADE_DURATION_MS: at 25/50/75 % of the time
    the level is -15/-30/-45 dB. Lowering the raw gain evenly instead sounds like
    nothing happens and then a sudden drop. At 100 % the output is silent and
    playback pauses; stopping the fade restores the user volume."""
    from iceplayer.core import playback as pb_mod
    pb = PlaybackController()
    pb.set_volume(100)
    pb._fade_start_db = pb_mod.gain_to_db(pb.audio.volume())
    gains = []
    for percent in range(0, 100, 5):
        pb._fade_elapsed_ms = lambda p=percent: pb_mod.FADE_DURATION_MS * p / 100
        pb._fade_step()
        gains.append(pb.audio.volume())
        expected_db = pb_mod.FADE_FLOOR_DB * percent / 100
        assert abs(pb_mod.gain_to_db(pb.audio.volume()) - expected_db) < 0.2, percent
    assert gains == sorted(gains, reverse=True) and gains[0] > 0.99
    pb._fade_elapsed_ms = lambda: pb_mod.FADE_DURATION_MS
    pb._fade_step()
    assert pb.audio.volume() == 0.0 and not pb.is_fading() and pb._silent_while_paused
    pb.unload()
    assert not pb._silent_while_paused and abs(pb.audio.volume() - 1.0) < 0.01


def test_fade_starts_from_the_user_volume(qapp):
    """At volume 50 (-6 dB) the fade starts at -6 dB and still ends at -60 dB."""
    from iceplayer.core import playback as pb_mod
    pb = PlaybackController()
    pb.set_volume(50)
    pb._fade_start_db = pb_mod.gain_to_db(pb.audio.volume())
    pb._fade_elapsed_ms = lambda: 0
    pb._fade_step()
    assert abs(pb_mod.gain_to_db(pb.audio.volume()) - pb_mod.gain_to_db(0.5)) < 0.1
    pb._fade_elapsed_ms = lambda: pb_mod.FADE_DURATION_MS * 0.999
    pb._fade_step()
    assert abs(pb_mod.gain_to_db(pb.audio.volume()) - pb_mod.FADE_FLOOR_DB) < 0.2
    pb.unload()


# =============================================================== 4. LyricService
def make_service(position=0, duration=0):
    """A LyricService whose playback position/duration are fixed numbers."""
    return ls.LyricService(lambda: position, lambda: duration)


def test_lyrics_follow_position(qapp, songs):
    """测试歌曲 has its .lrc: loading shows the file name, then positions show lines."""
    svc = make_service()
    texts = record(svc.text_changed)
    svc.load_song(songs[1])
    assert svc.lyrics and texts == ["测试歌曲"]
    svc.update_position(100)
    svc.update_position(900)
    assert texts[-2:] == ["第一行", "第二行"]


def test_lyrics_title_and_clear(qapp, songs):
    """Without lyrics the bar shows the title from the tags; clear() shows the app name."""
    svc = make_service()
    texts = record(svc.text_changed)
    svc.load_song(songs[0])
    svc.update_position(500)                      # no lyrics: nothing to show
    svc.set_tags("Alpha Song", "Band", "Alpha Song")
    svc.clear()
    assert texts == ["alpha", "Alpha Song", ls.APP_NAME_TEXT]
    assert not svc.lyrics and svc.search_online() is False   # no song any more


def test_search_only_with_a_song_and_once(qapp, songs, lrclib):
    """search_online: refused for a song with a .lrc; one search for alpha (no repeat)."""
    svc = make_service()
    texts = record(svc.text_changed)
    svc.load_song(songs[1])
    assert svc.search_online() is False           # has 测试歌曲.lrc
    svc.load_song(songs[0])
    assert svc.search_online() is True
    assert wait_until(lambda: ls.LYRIC_NOT_FOUND in texts)
    assert svc.search_online() is False           # already searched
    process(200)
    assert len(lrclib.requests) == 1              # alpha has no artist: one request only


def test_search_found_saves_and_shows_lyrics(qapp, songs, music_dir, lrclib):
    """Found: 正在搜索歌词… then the line at the current position; saved as alpha.lrc."""
    lrclib.results = [{"syncedLyrics": "[00:00.00] 网上的第一行\n"}]
    svc = make_service(position=200)
    texts = record(svc.text_changed)
    svc.load_song(songs[0])
    svc.search_online()
    assert wait_until(lambda: bool(svc.lyrics))
    assert texts[1:] == [ls.LYRIC_SEARCHING, "网上的第一行"]
    assert (music_dir / "alpha.lrc").is_file()


def test_failed_search_can_be_retried(qapp, songs, lrclib):
    """A failed search (HTTP 500) shows the failure message and may be retried."""
    lrclib.status = 500
    svc = make_service()
    texts = record(svc.text_changed)
    svc.load_song(songs[0])
    svc.search_online()
    assert wait_until(lambda: ls.LYRIC_FAILED in texts)
    lrclib.status = 200
    assert svc.search_online() is True


def test_song_change_with_open_bar_searches_after_tags(qapp, songs, lrclib):
    """Bar open: loading a song without .lrc waits for the tags, then searches with them.
    Bar closed: no search."""
    svc = make_service()
    svc.load_song(songs[0])                        # bar closed
    svc.set_tags("Alpha Song", "Band", "Alpha Song")
    process(200)
    assert lrclib.requests == []
    svc.set_bar_visible(True)
    svc.load_song(songs[2])
    assert lrclib.requests == []                   # waiting for the tags
    svc.set_tags("Gamma Song", "Band", "Gamma Song")
    # >= 1: nothing found for title + artist, so a title-only request follows at once
    assert wait_until(lambda: len(lrclib.requests) >= 1)
    assert lrclib.requests[0]["track_name"] == "Gamma Song"
    assert lrclib.requests[0]["artist_name"] == "Band"


def test_late_answer_for_another_song_is_ignored(qapp, songs):
    """An answer for a song that is no longer loaded changes nothing."""
    svc = make_service()
    texts = record(svc.text_changed)
    svc.load_song(songs[2])
    svc._on_online_lyrics(songs[0], "[00:00.00] wrong\n", "")
    assert not svc.lyrics and texts == ["gamma"]


# =============================================================== 5. PlayerController
def test_controller_saves_and_restores_state(qapp, songs, tmp_path):
    """Playlist, volume and mode are saved in the database, and a new controller
    restores them; start-up itself saves nothing, and no IceList.json is written."""
    state = tmp_path / "s.json"
    c = PlayerController(state)
    assert saved_state(state) is None               # nothing saved while starting
    c.add_files(songs)
    c.set_volume(35)
    c.set_mode(PlayMode.RANDOM)
    c.save_state()
    assert saved_state(state) == {"files": songs, "volume": 35, "mode": 3}
    assert not state.exists()
    c2 = PlayerController(state)
    assert c2.library.files == songs and c2.volume() == 35 and c2.play_mode == PlayMode.RANDOM


def test_first_start_imports_the_old_playlist_file_once(qapp, songs, tmp_path):
    """The first start fills the database from IceList.json, which stays as it is; later
    starts use the database (a changed IceList.json is ignored)."""
    import json
    state = tmp_path / "IceList.json"
    old = json.dumps({"files": songs, "volume": 40, "mode": 1})
    state.write_text(old, encoding="utf-8")
    c = PlayerController(state)
    assert c.library.files == songs and c.volume() == 40
    assert saved_state(state) == {"files": songs, "volume": 40, "mode": 1}
    assert state.read_text(encoding="utf-8") == old
    c.shutdown()
    state.write_text(json.dumps({"files": [], "volume": 5, "mode": 0}), encoding="utf-8")
    c2 = PlayerController(state)
    assert c2.library.files == songs and c2.volume() == 40
    c2.shutdown()


def test_start_up_never_waits_for_the_music_files(qapp, songs, tmp_path, monkeypatch):
    """Reading a song can take 0.3 s on a network drive: start-up doesn't read or check
    any song; the background check marks a missing one 失效 a moment later."""
    from iceplayer.core import search
    state = tmp_path / "s.json"
    c = PlayerController(state)
    gone = str(tmp_path / "gone.wav")
    c.add_files(songs + [gone])
    c.shutdown()
    real = search.read_tags
    monkeypatch.setattr(search, "read_tags", lambda path: (time.sleep(0.3), real(path))[1])
    monkeypatch.setattr(search, "_list_folder", lambda folder, real=search._list_folder:
                        (time.sleep(0.3), real(folder))[1])
    started = time.perf_counter()
    c2 = PlayerController(state)
    assert time.perf_counter() - started < 0.25
    assert c2.library.files == songs + [gone] and not c2.library.is_invalid(3)
    assert wait_until(lambda: c2.library.is_invalid(3))
    assert not any(c2.library.is_invalid(row) for row in range(3))
    c2.shutdown()


def test_playing_uses_the_stored_tags(qapp, tmp_path, monkeypatch):
    """Changing songs doesn't read the tags again when the database has them."""
    from iceplayer.core import controller as controller_mod
    song = str(make_mp3(tmp_path / "x.mp3", 1.0, title="Stored Title", artist="Stored Artist"))
    c = PlayerController(tmp_path / "s.json")
    c.add_files([song])
    c.search_index.index_all()
    monkeypatch.setattr(controller_mod, "read_tags", lambda path: pytest.fail("read the tags again"))
    infos = record(c.song_info_changed)
    assert c.play_index(0)
    assert wait_until(lambda: infos)
    assert infos[-1].title == "Stored Title" and infos[-1].artist == "Stored Artist"
    c.shutdown()


def test_controller_mode_signal(qapp, tmp_path):
    """set_mode announces the new mode."""
    c = PlayerController(tmp_path / "s.json")
    got = record(c.mode_changed)
    c.set_mode(PlayMode.SINGLE_LOOP)
    assert got == [2] and c.play_mode == PlayMode.SINGLE_LOOP


def test_controller_play_index_missing_file(qapp, tmp_path):
    """A missing file can't be played: it is marked 失效 and nothing starts."""
    c = PlayerController(tmp_path / "s.json")
    c.add_files([str(tmp_path / "gone.mp3")])
    started = record(c.song_started)
    assert c.play_index(0) is False and c.play_index(9) is False
    assert started == [] and c.library.is_invalid(0) and c.library.current_index == -1


def test_controller_play_and_remove_playing_song(qapp, songs, tmp_path):
    """Playing announces song_started; removing the playing song stops it and announces
    song_cleared."""
    c = PlayerController(tmp_path / "s.json")
    c.add_files(songs)
    started, cleared = record(c.song_started), record(c.song_cleared)
    assert c.play_index(1)
    assert started == [(1, songs[1])]
    assert wait_until(c.is_playing)
    c.remove(1)
    assert cleared == [None] and not c.is_playing() and c.library.current_index == -1
    assert c.lyrics.lyrics.entries == []


@pytest.mark.parametrize("mode, expected", [(PlayMode.SINGLE, 0), (PlayMode.LIST_LOOP, 1),
                                            (PlayMode.SINGLE_LOOP, 0)])
def test_controller_end_of_song_follows_mode(qapp, songs, tmp_path, mode, expected):
    """At the end of song 0: 单曲播放 stays, 列表循环 moves to song 1, 单曲循环 restarts."""
    c = PlayerController(tmp_path / "s.json")
    c.add_files(songs)
    c.set_mode(mode)
    c.play_index(0)
    c._on_ended()
    assert c.library.current_index == expected
    c.unload()


def test_controller_song_info_from_tags(qapp, music_dir, tmp_path):
    """Tags read with mutagen become the SongInfo; the lyric service gets the title."""
    song = make_mp3(music_dir / "tagged.mp3", 2, title="晴天", artist="周杰伦", album="叶惠美")
    c = PlayerController(tmp_path / "s.json")
    c.add_files([str(song)])
    infos, texts = record(c.song_info_changed), record(c.lyrics.text_changed)
    c.play_index(0)
    assert wait_until(lambda: infos)
    info = infos[-1]
    assert isinstance(info, SongInfo)
    assert (info.title, info.artist, info.album) == ("晴天", "周杰伦", "叶惠美")
    assert texts[-1] == "晴天"
    c.unload()


def test_controller_song_info_fallbacks(qapp, songs, tmp_path):
    """A WAV without tags: title = file name, 未知音乐家, 未知专辑."""
    c = PlayerController(tmp_path / "s.json")
    c.add_files(songs)
    infos = record(c.song_info_changed)
    c.play_index(0)
    assert wait_until(lambda: infos)
    assert (infos[-1].title, infos[-1].artist, infos[-1].album) == ("alpha", "未知音乐家", "未知专辑")
    c.unload()


def test_cover_file_for(tmp_path):
    """song.jpg next to the song is its cover file; otherwise None."""
    song = tmp_path / "a.mp3"
    assert cover_file_for(str(song)) is None
    (tmp_path / "a.jpg").write_bytes(b"jpg")
    assert cover_file_for(str(song)) == str(tmp_path / "a.jpg")


def test_controller_open_and_play_ignores_bad_paths(qapp, tmp_path):
    """open_and_play ignores "" and missing files (nothing added)."""
    c = PlayerController(tmp_path / "s.json")
    c.open_and_play("")
    c.open_and_play(str(tmp_path / "gone.mp3"))
    assert c.library.files == []
    song = tmp_path / "x.wav"
    make_wav(song, 0.5)
    c.open_and_play(str(song))
    assert c.library.files == [str(song)] and c.library.current_index == 0
    c.unload()


# =============================================================== 6. update check
from iceplayer.core import update_check  # noqa: E402


@pytest.mark.parametrize("text, expected", [
    ("2.2.1", (2, 2, 1)), ("v2.2.1", (2, 2, 1)), ("V2.10", (2, 10)), (" v3 ", (3,)),
    ("v2.3-beta", None), ("", None), ("latest", None), ("2..1", None)])
def test_parse_version(text, expected):
    """Versions and tags become comparable numbers; anything else is None."""
    assert update_check.parse_version(text) == expected


@pytest.mark.parametrize("latest, current, newer", [
    ("v2.3.0", "2.2.1", True), ("v2.2.1", "2.2.1", False), ("v2.2.0", "2.2.1", False),
    ("2.10.0", "2.9.9", True),          # numbers, not text: 10 > 9
    ("2.2", "2.2.0", False), ("2.2.0.1", "2.2", True),
    ("v3-beta", "2.2.1", False), ("2.3.0", "dev", False)])
def test_is_newer(latest, current, newer):
    """Only a release with a greater version number counts as newer."""
    assert update_check.is_newer(latest, current) is newer


def test_check_for_update_newer(github_release):
    """GitHub's latest release v99.0.0 is newer than 2.2.1: version without the "v",
    and the release page to download from."""
    info = update_check.check_for_update("2.2.1")
    assert info == update_check.UpdateInfo(
        "99.0.0", True, "https://github.com/linghuix/iceplayer_python/releases/tag/v99.0.0")
    assert github_release.requests == 1


def test_check_for_update_same_version(github_release):
    """The latest release is the running version: not newer."""
    github_release.release = {"tag_name": "v2.2.1", "html_url": "x"}
    assert update_check.check_for_update("2.2.1").newer is False


@pytest.mark.parametrize("status, release", [
    (404, {"message": "Not Found"}),          # no release published yet
    (500, {}),                                # GitHub error
    (200, {"tag_name": "nightly"}),           # not a version tag
    (200, ["not", "a", "release"])])
def test_check_for_update_errors(github_release, status, release):
    """HTTP errors raise OSError; an answer without a version tag raises ValueError."""
    github_release.status, github_release.release = status, release
    with pytest.raises((OSError, ValueError)):
        update_check.check_for_update("2.2.1")


def test_update_check_runs_in_background(qapp, github_release):
    """UpdateCheck returns at once and reports the result in the GUI thread."""
    github_release.delay = 0.3
    checker = update_check.UpdateCheck()
    results = record(checker.finished)
    checker.start("2.2.1")
    assert results == []                      # start() didn't wait for GitHub
    assert wait_until(lambda: results, 5000)
    info, error = results[0]
    assert error == "" and info.newer and info.latest_version == "99.0.0"


def test_update_check_reports_failure(qapp):
    """No server (the tests' default address is a closed port): the error is reported."""
    checker = update_check.UpdateCheck()
    results = record(checker.finished)
    checker.start("2.2.1")
    assert wait_until(lambda: results, 15000)
    info, error = results[0]
    assert info is None and error
