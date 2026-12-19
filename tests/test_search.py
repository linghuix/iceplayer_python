"""Searching the playlist (core/search.py, PlayerController.play_path) and the search
box / results page (ui/search_page.py).

What is checked:

* matching: case, several words, tags vs file name, highlight ranges, lyric snippets;
* ``SearchIndex``: ranking, playlist order, lyrics (also ones downloaded later),
  removed songs, the background check (one listing per folder: missing files, only
  changed files read again, lyrics added / changed / deleted), the song database
  (filled from it without reading files, changes saved to it);
* ``play_path``: plays the playlist row (next/previous continue through the playlist),
  missing files, starting at a lyric line;
* the box: lined up with the logo's bar, tucked under the logo;
* the page: typing shows results without touching playback; Enter / double-click play;
  the page stays open and the focus leaves the box; Esc restores the playlist exactly;
  "返回歌单" after playing scrolls to and selects the playing song; results follow
  playlist changes; 失效 songs; mini mode closes the page; Ctrl+F.
"""
import os
import time
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from conftest import make_mp3, process, wait_until
from iceplayer.core.database import SongDatabase
from iceplayer.core.search import (SearchIndex, SongEntry, find_spans, lyric_snippet,
                                   match_lyrics, match_song, terms_of)
from iceplayer.core.library import SongLibrary
from iceplayer.ui.search_page import (INVALID, PLAYING, SEARCH_DELAY_MS, logo_bar_edges,
                                      MARK_ROLE, SEGMENTS_ROLE)


# ---------------------------------------------------------------- matching
def test_terms_are_lower_cased_words():
    assert terms_of("  Blue  HORIZON ") == ["blue", "horizon"]
    assert terms_of("   ") == []


def test_spans_ignore_case_and_merge():
    assert find_spans("Blue BLUE blue", ["blue"]) == [(0, 4), (5, 9), (10, 14)]
    assert find_spans("abcdef", ["bc", "cd"]) == [(1, 4)]
    assert find_spans("abc", []) == []


def entry(name="夏夜晚风 - 示例歌手", title="夏夜晚风", artist="示例歌手", album="夏日专辑", lyrics=()):
    return SongEntry("x.mp3", name, title, artist, album, list(lyrics))


def test_song_matches_its_file_name_with_highlight():
    hit = match_song(entry(), terms_of("晚风"))
    assert hit.text == "夏夜晚风 - 示例歌手"
    assert hit.spans == [(2, 4)]


def test_tag_only_match_is_shown_after_the_name():
    hit = match_song(entry(), terms_of("夏日"))
    assert hit.text == "夏夜晚风 - 示例歌手  ·  专辑：夏日专辑"
    assert hit.spans == [(len(hit.text) - 4, len(hit.text) - 2)]


def test_every_word_must_match_somewhere():
    assert match_song(entry(), terms_of("晚风 夏日")) is not None   # name + album
    assert match_song(entry(), terms_of("晚风 冬天")) is None
    assert match_song(entry(name="BLUE sky", title="", artist="", album=""), terms_of("blue")) is not None


def test_lyric_snippet_is_cut_around_the_match():
    line = "一二三四五六七八九十晚风吹过安静的海岸留下一整夜的星光和月光照亮回家的路"
    snippet, spans = lyric_snippet(line, "晚风")
    assert snippet.startswith("…") and snippet.endswith("…")
    assert snippet[spans[0][0]:spans[0][1]] == "晚风"
    short, short_spans = lyric_snippet("晚风来了", "晚风")
    assert short == "晚风来了" and short_spans == [(0, 2)]


def test_first_matching_lyric_line_and_its_time():
    song = entry(lyrics=[(1000, "第一行"), (72000, "晚风吹过"), (90000, "又是晚风")])
    hit = match_lyrics(song, "晚风")
    assert (hit.time_ms, hit.snippet, hit.name) == (72000, "晚风吹过", "夏夜晚风 - 示例歌手")
    assert match_lyrics(song, "没有") is None


# ---------------------------------------------------------------- index
@pytest.fixture
def tagged(tmp_path):
    """Four tagged MP3s, one with lyrics; returns their paths in playlist order."""
    specs = [("Morning Light - Demo Band", "Morning Light", "Demo Band", "Sunrise"),
             ("夏夜晚风 - 示例歌手", "夏夜晚风", "示例歌手", "夏日专辑"),
             ("Evening - Light Orchestra", "Evening", "Light Orchestra", "Dusk"),
             ("海边的旋律 - 演示乐队", "海边的旋律", "演示乐队", "海风")]
    paths = [str(make_mp3(tmp_path / f"{name}.mp3", 1.0, title=t, artist=a, album=al))
             for name, t, a, al in specs]
    (tmp_path / "海边的旋律 - 演示乐队.lrc").write_text("[00:01.00]潮水\n[01:12.00]晚风吹过海岸\n", encoding="utf-8")
    return paths


def library_with(paths):
    library = SongLibrary()
    library.add(paths)
    return library


def indexed(paths):
    index = SearchIndex(library_with(paths))
    index.index_all()
    return index


def test_search_ranks_name_start_first_then_playlist_order(qapp, tagged):
    index = indexed(tagged)
    results = index.search("light")
    # "Morning Light" (inside the name) and "Light Orchestra" (artist, also inside the
    # name "Evening - Light Orchestra") keep playlist order; a name start would go first
    assert [Path(hit.path).stem for hit in results.songs] == ["Morning Light - Demo Band",
                                                              "Evening - Light Orchestra"]
    results = index.search("evening")
    assert Path(results.songs[0].path).stem.startswith("Evening")


def test_search_finds_lyrics_and_tags(qapp, tagged):
    index = indexed(tagged)
    results = index.search("晚风")
    assert [Path(hit.path).stem for hit in results.songs] == ["夏夜晚风 - 示例歌手"]
    assert [(Path(hit.path).stem, hit.time_ms) for hit in results.lyrics] == [("海边的旋律 - 演示乐队", 72000)]
    assert index.search("Dusk").songs[0].text.endswith("专辑：Dusk")
    assert index.search("  ").songs == [] and index.search("").lyrics == []


def test_search_never_reads_files(qapp, tagged, monkeypatch):
    """Files can be very slow (network drives): searching uses only what was read in the
    background; songs not read yet are matched by file name."""
    from iceplayer.core import search

    def no_disk(*_args):
        raise AssertionError("search touched the disk")
    for name in ("read_tags", "load_lrc_for", "_list_folder"):
        monkeypatch.setattr(search, name, no_disk)
    index = SearchIndex(library_with(tagged))
    assert [Path(hit.path).stem for hit in index.search("晚风").songs] == ["夏夜晚风 - 示例歌手"]
    assert index.search("Dusk").songs == []          # album tag not read yet


def test_background_reader_fills_the_index(qapp, tagged):
    index = SearchIndex(library_with(tagged))
    updates = []
    index.updated.connect(lambda: updates.append(1))
    index.refresh()
    assert wait_until(lambda: updates and not index.is_reading())
    assert index.search("Dusk").songs                 # tags arrived
    assert index.search("晚风").lyrics                # lyrics too


def test_slow_files_do_not_block_the_window(qapp, tagged, monkeypatch):
    """With 0.2 s per song (like the reported network drive) refresh() returns at once."""
    from iceplayer.core import search
    real = search.read_tags
    monkeypatch.setattr(search, "read_tags", lambda path: (time.sleep(0.2), real(path))[1])
    index = SearchIndex(library_with(tagged))
    started = time.monotonic()
    index.refresh()
    assert time.monotonic() - started < 0.05
    assert index.is_reading()
    index.search("light")                             # and searching meanwhile is instant
    assert time.monotonic() - started < 0.1
    assert wait_until(lambda: not index.is_reading(), 5000)


def test_lyrics_downloaded_later_are_found(qapp, tagged):
    index = indexed(tagged)
    assert index.search("星光").lyrics == []
    lrc = Path(tagged[0]).with_suffix(".lrc")
    lrc.write_text("[00:05.00]满天星光\n", encoding="utf-8")
    later = time.time() + 5
    os.utime(lrc, (later, later))
    index.refresh()                                   # the results page does this when it opens
    assert wait_until(lambda: not index.is_reading())
    assert [hit.time_ms for hit in index.search("星光").lyrics] == [5000]


def test_removed_songs_are_not_found(qapp, tagged):
    library = library_with(tagged)
    index = SearchIndex(library)
    assert index.search("夏夜").songs
    library.remove(1)
    assert index.search("夏夜").songs == []


def test_stop_ends_the_reader(qapp, tagged, monkeypatch):
    from iceplayer.core import search
    real = search.read_tags
    monkeypatch.setattr(search, "read_tags", lambda path: (time.sleep(0.2), real(path))[1])
    index = SearchIndex(library_with(tagged))
    index.refresh()
    index.stop()
    assert wait_until(lambda: not index.is_reading(), 1000)


def count_reads(monkeypatch):
    """Count the songs whose tags are read (the slow part on a network drive)."""
    from iceplayer.core import search
    real, reads = search.read_tags, []
    monkeypatch.setattr(search, "read_tags", lambda path: (reads.append(path), real(path))[1])
    return reads


def test_unchanged_songs_are_not_read_again(qapp, tagged, monkeypatch):
    index = indexed(tagged)
    reads = count_reads(monkeypatch)
    index.index_all()
    assert reads == []


def test_changed_song_is_read_again(qapp, tagged, monkeypatch):
    from conftest import make_mp3
    index = indexed(tagged)
    reads = count_reads(monkeypatch)
    make_mp3(Path(tagged[2]), 1.5, title="Evening", artist="Light Orchestra", album="Twilight")
    later = time.time() + 5
    os.utime(tagged[2], (later, later))
    index.index_all()
    assert reads == [tagged[2]]
    assert index.search("Twilight").songs and not index.search("Dusk").songs


def test_deleted_lyrics_are_forgotten(qapp, tagged):
    index = indexed(tagged)
    assert index.search("潮水").lyrics
    Path(tagged[3]).with_suffix(".lrc").unlink()
    index.index_all()
    assert index.search("潮水").lyrics == []


def test_missing_songs_are_reported_once_per_folder(qapp, tagged, tmp_path):
    gone = [str(tmp_path / "gone 1.mp3"), str(tmp_path / "elsewhere" / "gone 2.mp3")]
    index = SearchIndex(library_with(tagged + gone))
    found = []
    index.missing_found.connect(found.append)
    index.index_all()
    assert found == [[gone[0]], [gone[1]]]        # its folder doesn't exist at all


def test_one_listing_per_folder(qapp, tagged, monkeypatch):
    """The check asks the drive once per folder, not once per song."""
    from iceplayer.core import search
    real, listed = search._list_folder, []
    monkeypatch.setattr(search, "_list_folder", lambda folder: (listed.append(folder), real(folder))[1])
    indexed(tagged)
    assert listed == [str(Path(tagged[0]).parent)]


def test_database_fills_the_index_without_reading_files(qapp, tagged, tmp_path, monkeypatch):
    """The next start finds tags and lyrics at once, from the database."""
    database = SongDatabase(tmp_path / "IceList.db")
    first = SearchIndex(library_with(tagged), database)
    first.index_all()
    from iceplayer.core import search

    def no_disk(*_args):
        raise AssertionError("read a file")
    for name in ("read_tags", "load_lrc_for", "_list_folder"):
        monkeypatch.setattr(search, name, no_disk)
    again = SearchIndex(library_with(tagged), SongDatabase(tmp_path / "IceList.db"))
    assert again.search("Dusk").songs                  # album tag
    assert [hit.time_ms for hit in again.search("晚风吹").lyrics] == [72_000]
    assert again.tags_for(tagged[1]).artist == "示例歌手"
    assert again.tags_for(str(tmp_path / "never read.mp3")) is None


def test_database_entries_are_checked_too(qapp, tagged, tmp_path, monkeypatch):
    """Stored information is used, but a song changed since is still read again."""
    database = SongDatabase(tmp_path / "IceList.db")
    SearchIndex(library_with(tagged), database).index_all()
    later = time.time() + 5
    os.utime(tagged[0], (later, later))
    reads = count_reads(monkeypatch)
    SearchIndex(library_with(tagged), database).index_all()
    assert reads == [tagged[0]]


def test_missing_file_is_still_found_by_name(qapp, tmp_path):
    index = SearchIndex(library_with([str(tmp_path / "gone - nobody.mp3")]))
    assert [hit.text for hit in index.search("gone").songs] == ["gone - nobody"]


# ---------------------------------------------------------------- play_path
def test_play_path_plays_the_row_and_next_follows_the_playlist(player, songs):
    player.add_files(songs)
    controller = player.controller
    assert controller.play_path(songs[1])
    assert player.current_index == 1
    player.next_clicked()
    assert player.current_index == 2          # the playlist order, not the results


def test_play_path_rejects_unknown_and_missing_songs(player, songs, tmp_path):
    player.add_files(songs)
    controller = player.controller
    assert not controller.play_path(str(tmp_path / "not-in-list.wav"))
    missing = str(tmp_path / "missing.wav")
    player.add_files([missing])
    assert controller.play_path(songs[0])
    assert not controller.play_path(missing)
    assert player.current_index == 0          # the playing song is kept
    assert controller.library.is_invalid(3)


def test_play_path_starts_at_a_lyric_line(player, tmp_path):
    song = str(make_mp3(tmp_path / "long.mp3", 6.0))
    player.add_files([song])
    controller = player.controller
    assert controller.play_path(song, 3000)
    # within 1.5 s: normal playback can't get there, only the jump
    assert wait_until(lambda: player.media.position() >= 2900, 1500)
    # the same song again: just jump (no reload)
    assert controller.play_path(song, 500)
    assert wait_until(lambda: 400 <= player.media.position() < 2500)


# ---------------------------------------------------------------- search box
def test_box_lines_up_with_the_logo_bar(player):
    from iceplayer.ui.search_page import BOX_GROW
    box = player.search_panel.box
    right, bar_top, bar_bottom = logo_bar_edges(player.logo_button)
    assert 17 <= bar_top <= 18.5 and 35 <= bar_bottom <= 36.5    # the bar of the 100 % logo
    top, bottom = bar_top - BOX_GROW, bar_bottom + BOX_GROW
    assert abs(box.y() + box.top_edge - top) < 0.01
    assert abs(box.y() + box.bottom_edge - bottom) < 0.01
    assert box.x() < right < box.x() + 8                        # starts under the logo's end
    assert box.geometry().right() < player.minimize_button.x()
    children = player.children()
    assert children.index(box) < children.index(player.logo_button)   # drawn below the logo


def test_box_placeholder_and_grey_text(player):
    edit = player.search_panel.edit
    assert edit.placeholderText() == "搜索歌曲、歌手、歌词"
    assert edit.palette().text().color().getRgb()[:3] == (128, 128, 128)


# ---------------------------------------------------------------- results page
def type_query(player, text):
    """Type ``text`` in the search box and press Enter (the search runs on Enter)."""
    panel = player.search_panel
    panel.edit.setText(text)
    QTest.keyClick(panel.edit, Qt.Key_Return)
    return panel


def row_texts(page):
    return ["".join(t for t, _k in page.list.item(row, 0).data(SEGMENTS_ROLE))
            for row in range(page.list.rowCount())]


def test_typing_alone_does_not_search(player, songs, monkeypatch):
    """Searching waits for Enter, so typing costs nothing per key."""
    player.add_files(songs)
    panel = player.search_panel
    calls = []
    real = player.controller.search
    monkeypatch.setattr(player.controller, "search", lambda q: (calls.append(q), real(q))[1])
    for text in ("g", "ga", "gam"):
        panel.edit.setText(text)
    process(SEARCH_DELAY_MS + 100)
    assert calls == [] and not panel.is_open()
    QTest.keyClick(panel.edit, Qt.Key_Return)
    assert calls == ["gam"] and panel.is_open()


def test_enter_shows_results_without_touching_playback(player, songs):
    player.add_files(songs)
    assert player.play_index(0)
    panel = type_query(player, "GAM")
    assert panel.is_open()
    assert row_texts(panel.page) == ["gamma"]
    assert panel.page.tabs[0].text() == "歌曲 1"
    assert player.current_index == 0          # still the same song
    assert player.search_panel.page.geometry() == player.table.geometry()


def test_no_results_message(player, songs):
    player.add_files(songs)
    panel = type_query(player, "zzz")
    assert panel.page.list.rowCount() == 0
    assert wait_until(lambda: panel.page.empty_label.text() == "没有找到“zzz”")   # after reading


def test_enter_plays_keeps_page_and_leaves_the_box(player, songs):
    player.add_files(songs)
    player.show()
    panel = type_query(player, "a")             # alpha, gamma (and 测试歌曲? no)
    panel.edit.setFocus()
    process(20)
    QTest.keyClick(panel.edit, Qt.Key_Down)     # second result
    QTest.keyClick(panel.edit, Qt.Key_Return)   # Enter again (same text): play
    assert player.current_index == 2            # gamma
    assert panel.is_open()
    assert not panel.edit.hasFocus()            # Space is play/pause again
    assert panel.page.list.item(1, 1).data(MARK_ROLE)[0] == PLAYING
    assert panel.edit.text() == "a"
    player.next_clicked()                       # playlist order: gamma -> alpha (wraps)
    assert player.current_index == 0


def test_enter_after_changing_the_text_searches_again(player, songs):
    player.add_files(songs)
    panel = type_query(player, "alpha")
    assert row_texts(panel.page) == ["alpha"]
    panel.edit.setText("gamma")
    assert row_texts(panel.page) == ["alpha"]   # old results until Enter
    QTest.keyClick(panel.edit, Qt.Key_Return)
    assert row_texts(panel.page) == ["gamma"]
    assert player.current_index == -1           # that Enter searched, it didn't play


def test_double_click_plays_the_result(player, songs):
    player.add_files(songs)
    panel = type_query(player, "测试")
    page = panel.page
    page.list.selectRow(0)
    page.list.cellDoubleClicked.emit(0, 0)
    assert player.current_index == 1


def test_lyric_result_starts_at_its_line(player, songs, tmp_path):
    song = make_mp3(tmp_path / "long song.mp3", 8.0)
    song.with_suffix(".lrc").write_text("[00:01.00]开头\n[00:04.00]第二段的歌词\n", encoding="utf-8")
    player.add_files(songs + [str(song)])
    panel = type_query(player, "第二段")
    page = panel.page
    assert wait_until(lambda: page.list.rowCount() == 1)   # lyrics arrive from the background
    assert page.tab == 1                        # no song matches: the 歌词 tab opens
    assert page.list.item(0, 1).data(MARK_ROLE)[0] == "00:04"
    assert panel.play_selected()
    assert player.current_index == 3
    assert wait_until(lambda: player.media.position() >= 3900, 2000)   # jumped, not played there


def test_escape_restores_the_playlist_exactly(player, tmp_path):
    paths = [str(tmp_path / f"song{i:02d}.wav") for i in range(30)]
    from conftest import make_wav
    for path in paths:
        make_wav(Path(path), 0.2)
    player.add_files(paths)
    player.show()
    player.table.selectRow(20)
    player.table.verticalScrollBar().setValue(12)
    panel = type_query(player, "song0")
    player.play_index(29)                       # the playlist moves while the page is open
    assert player.table.verticalScrollBar().value() != 12
    panel.edit.setFocus()
    QTest.keyClick(panel.edit, Qt.Key_Escape)
    assert not panel.is_open()
    assert panel.edit.text() == ""
    assert player.table.verticalScrollBar().value() == 12
    assert [index.row() for index in player.table.selectionModel().selectedRows()] == [20]
    assert player.current_index == 29           # (played from the playlist, not the results)


def test_back_after_playing_shows_the_playing_song(player, tmp_path):
    from conftest import make_wav
    paths = [str(tmp_path / f"song{i:02d}.wav") for i in range(30)]
    for path in paths:
        make_wav(Path(path), 0.2)
    player.add_files(paths)
    player.show()
    player.table.verticalScrollBar().setValue(0)
    panel = type_query(player, "song25")
    assert panel.play_selected()
    panel.page.back_button.click()
    assert not panel.is_open()
    assert [index.row() for index in player.table.selectionModel().selectedRows()] == [25]
    assert player.table.verticalScrollBar().value() > 0      # scrolled to it


def test_emptying_the_box_closes_the_page(player, songs):
    player.add_files(songs)
    panel = type_query(player, "alpha")
    panel.edit.setText("")
    assert not panel.is_open()


def test_results_follow_playlist_changes(player, songs):
    player.add_files(songs)
    panel = type_query(player, "a")
    before = row_texts(panel.page)
    assert "alpha" in before
    player.remove_row(0)
    process(SEARCH_DELAY_MS + 80)
    assert "alpha" not in row_texts(panel.page)


def test_missing_song_result_is_marked_and_does_not_stop_the_song(player, songs, tmp_path):
    player.add_files(songs)
    assert player.play_index(0)
    missing = tmp_path / "missing - song.wav"
    player.add_files([str(missing)])
    assert wait_until(lambda: player.controller.library.is_invalid(3))   # background check
    panel = type_query(player, "missing")
    assert panel.page.list.item(0, 1).data(MARK_ROLE)[0] == INVALID
    assert not panel.play_selected()
    assert player.current_index == 0


def test_mini_mode_closes_the_page(player, songs):
    player.add_files(songs)
    panel = type_query(player, "alpha")
    player.enter_mini_mode()
    assert not panel.is_open() and panel.edit.text() == ""
    player.mini_window.hide()


def test_ctrl_f_focuses_the_box(player):
    player.show()
    player.activateWindow()
    panel = player.search_panel
    panel.edit.setText("old")
    panel.focus_box()
    process(20)
    assert panel.edit.selectedText() == "old"
    panel.close()


def test_page_draws(player, songs):
    player.add_files(songs)
    type_query(player, "测试")
    image = player.search_panel.page.grab()
    assert not image.isNull()


MEASURE_DRAWN_EDGES = r'''
import sys, tempfile
from pathlib import Path
sys.path[:0] = [sys.argv[1]]
from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QColor
app = QApplication([])
from iceplayer.core.controller import PlayerController
from iceplayer.ui.main_window import IcePlayer
from iceplayer.ui.search_page import BOX_FILL
player = IcePlayer(PlayerController(Path(tempfile.mkdtemp()) / "s.json"))
image = player.grab().toImage()
ratio = image.devicePixelRatio()
background = QColor(image.pixel(int(200 * ratio), int(8 * ratio)))   # window colour above the box

def edges(x, color):
    """Top and bottom edge (logical px) of a bar of ``color`` in the drawn column at x."""
    channel = max(range(3), key=lambda i: abs(color.getRgb()[i] - background.getRgb()[i]))
    def cover(y):
        value = QColor(image.pixel(int(x * ratio), y)).getRgb()[channel]
        span = color.getRgb()[channel] - background.getRgb()[channel]
        return min(1.0, max(0.0, (value - background.getRgb()[channel]) / span))
    column = [cover(y) for y in range(int(12 * ratio), int(42 * ratio))]   # below the window edge, above the cover
    first = next(i for i, c in enumerate(column) if c > 0.03)
    last = max(i for i, c in enumerate(column) if c > 0.03)
    start = int(12 * ratio)
    return (start + first + 1 - column[first]) / ratio, (start + last + column[last]) / ratio

logo_color = QColor(image.pixel(int(118 * ratio), int(26 * ratio)))   # plain bar, past "Player"
print(ratio, *edges(118, logo_color), *edges(220, BOX_FILL))
'''


@pytest.mark.parametrize("scale", ["1", "1.25", "1.5"])
def test_drawn_box_lines_up_with_the_drawn_logo_at_every_scaling(scale, tmp_path):
    """Render the real window at 100 %, 125 % and 150 % and measure, from the pixels,
    the top and bottom edge of the logo's bar and of the box: the box must reach exactly
    ``BOX_GROW`` px above and below the bar (centred on it)."""
    import subprocess
    import sys
    script = tmp_path / "measure.py"
    script.write_text(MEASURE_DRAWN_EDGES, encoding="utf-8")
    env = dict(os.environ, QT_SCALE_FACTOR=scale, QT_QPA_PLATFORM="offscreen")
    root = str(Path(__file__).resolve().parent.parent)
    out = subprocess.run([sys.executable, str(script), root], capture_output=True, text=True,
                         env=env, timeout=60)
    ratio, logo_top, logo_bottom, box_top, box_bottom = map(float, out.stdout.split()[-5:])
    assert ratio == pytest.approx(float(scale))
    from iceplayer.ui.search_page import BOX_GROW      # the box is this much taller each side
    assert abs(box_top - (logo_top - BOX_GROW)) <= 0.1, out.stdout
    assert abs(box_bottom - (logo_bottom + BOX_GROW)) <= 0.1, out.stdout
