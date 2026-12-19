"""Tests for the About dialog (iceplayer/ui/about_dialog.py) and the mini-mode window
(iceplayer/ui/mini_window.py).

What is tested
--------------
1. ``AboutDialog``  The 300x400 "about" box opened by clicking the logo: size, modal,
                    frameless, painting, and its close (X) button.
2. ``MiniWindow``   The 100x100 floating round button shown in mini mode:
                    - its play / pause / next buttons control the main player,
                    - its right-click menu (返回主界面, volume slider, 下一曲, 上一曲,
                      the four play modes, 桌面歌词, 退出) does what each item says,
                    - it stays in sync with the main window (play state, mode, volume),
                    - double-click returns to the main window.

How it is tested
----------------
Most tests use the ``player`` fixture (see conftest.py), because the mini window only
exists as part of a player and acts on it. Menu items are tested by calling
``action.trigger()``, which runs exactly what a click on that item runs, without
opening the real menu. Play/pause use real audio, so those tests wait with
``wait_until`` for playback to start or stop.

How to run
----------
    python -m pytest tests/test_mini.py -v
"""
from unittest.mock import patch

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QContextMenuEvent, QMouseEvent

from conftest import process, saved_state, wait_until
from iceplayer.core.playlist import PlayMode
from iceplayer.ui.about_dialog import AboutDialog
from iceplayer.ui.widgets import IceButton


# =============================================================== AboutDialog
def test_about_dialog(qapp):
    """About box: 300x400, modal (blocks the main window), frameless, paints its image."""
    d = AboutDialog()
    assert d.size().toTuple() == (300, 400)
    assert d.isModal()
    assert d.windowFlags() & Qt.FramelessWindowHint
    assert not d.grab().isNull()


def test_about_shows_version(qapp):
    """The About box shows the program version from iceplayer/__init__.py ("版本 2.2.1"),
    centred, one line below the picture's grey text (which ends at y = 266), above the
    web address (y = 340), inside the box."""
    from iceplayer import __version__
    d = AboutDialog()
    d.show()
    label = d.version_label
    assert label.text() == f"版本 {__version__}" and label.isVisible()
    assert label.alignment() & Qt.AlignHCenter
    assert label.x() == 0 and label.width() == d.width()          # centred on the box
    assert 266 < label.y() and label.y() + label.height() < 340
    d.close()


def test_about_has_no_credits_text(qapp):
    """The old web address, 冰点播放器项目组 and "© 2015 copyright" lines were removed
    from about.png: the picture is plain background there (y 335-381)."""
    from PySide6.QtGui import QColor
    from iceplayer.ui.widgets import pixmap
    image = pixmap("about.png").toImage()
    background = QColor(image.pixel(150, 300)).getRgb()
    assert all(QColor(image.pixel(x, y)).getRgb() == background
               for y in range(335, 382) for x in range(30, 270))


def test_about_update_button_up_to_date(qapp, github_release):
    """检查更新 → 正在检查… (disabled) → 已是最新版本 when GitHub has the running version."""
    from iceplayer import __version__
    from iceplayer.ui import about_dialog
    github_release.release = {"tag_name": f"v{__version__}", "html_url": "x"}
    github_release.delay = 0.3
    d = AboutDialog()
    d.show()
    assert d.update_button.text() == about_dialog.CHECK_TEXT and d.update_status.text() == ""
    d.update_button.click()
    assert d.update_button.text() == about_dialog.CHECKING_TEXT and not d.update_button.isEnabled()
    assert wait_until(lambda: d.update_status.text() == about_dialog.UP_TO_DATE_TEXT, 5000)
    assert d.update_button.isEnabled() and d.update_button.text() == about_dialog.CHECK_TEXT
    d.close()


def test_about_update_button_newer_opens_release(qapp, github_release, monkeypatch):
    """A newer release: 发现新版本 99.0.0, the button becomes 下载新版本, and clicking it
    opens the release page in the browser (no second check)."""
    from iceplayer.ui import about_dialog
    opened = []
    monkeypatch.setattr(about_dialog.QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    d = AboutDialog()
    d.show()
    d.update_button.click()
    assert wait_until(lambda: d.update_status.text() == "发现新版本 99.0.0", 5000)
    assert d.update_button.text() == about_dialog.DOWNLOAD_TEXT
    d.update_button.click()
    assert opened == ["https://github.com/linghuix/iceplayer_python/releases/tag/v99.0.0"]
    assert github_release.requests == 1
    d.close()


def test_about_update_button_failure_can_retry(qapp, github_release):
    """GitHub unreachable or erroring: 检查失败，请检查网络, and the button checks again."""
    from iceplayer.ui import about_dialog
    github_release.status = 500
    d = AboutDialog()
    d.show()
    d.update_button.click()
    assert wait_until(lambda: d.update_status.text() == about_dialog.FAILED_TEXT, 5000)
    assert d.update_button.isEnabled() and d.update_button.text() == about_dialog.CHECK_TEXT
    github_release.status = 200
    d.update_button.click()
    assert wait_until(lambda: d.update_status.text() == "发现新版本 99.0.0", 5000)
    d.close()


def test_about_reopen_clears_update_result(qapp, github_release):
    """Reported: after 已是最新版本, closing and reopening the About box still showed it.
    Each opening must start fresh: no result line, button 检查更新."""
    from iceplayer import __version__
    from iceplayer.ui import about_dialog
    github_release.release = {"tag_name": f"v{__version__}", "html_url": "x"}
    d = AboutDialog()
    d.show()
    d.update_button.click()
    assert wait_until(lambda: d.update_status.text() == about_dialog.UP_TO_DATE_TEXT, 5000)
    d.close()
    d.show()
    assert d.update_status.text() == "" and d.update_button.text() == about_dialog.CHECK_TEXT
    assert d.update_button.isEnabled()
    d.close()


def test_about_reopen_after_newer_found_checks_again(qapp, github_release, monkeypatch):
    """After 发现新版本 → close → reopen, the button is 检查更新 again and clicking it
    checks GitHub again instead of opening the old release page."""
    from iceplayer.ui import about_dialog
    opened = []
    monkeypatch.setattr(about_dialog.QDesktopServices, "openUrl", lambda url: opened.append(url))
    d = AboutDialog()
    d.show()
    d.update_button.click()
    assert wait_until(lambda: d.update_button.text() == about_dialog.DOWNLOAD_TEXT, 5000)
    d.close()
    d.show()
    assert d.update_button.text() == about_dialog.CHECK_TEXT and d.update_status.text() == ""
    d.update_button.click()
    assert wait_until(lambda: github_release.requests == 2, 5000)
    assert opened == []
    d.close()


def test_about_result_of_check_from_earlier_opening_is_ignored(qapp, github_release):
    """Closing the box while a check runs, then reopening it: the late answer doesn't
    appear in the new opening."""
    from iceplayer.ui import about_dialog
    github_release.delay = 0.5
    d = AboutDialog()
    d.show()
    d.update_button.click()
    d.close()
    d.show()
    process(1500)                         # the old check has finished by now
    assert github_release.requests == 1
    assert d.update_status.text() == "" and d.update_button.text() == about_dialog.CHECK_TEXT
    d.close()


def test_about_close_button(qapp):
    """Clicking the X button (its only IceButton) closes the About box."""
    d = AboutDialog()
    d.show()
    d.findChildren(IceButton)[0].click()
    assert d.isHidden()


# =============================================================== MiniWindow
def menu_action(mini, text):
    """Find a right-click menu item of the mini window by its label."""
    return [a for a in mini.menu.actions() if a.text() == text][0]


def test_mini_window_basics(player):
    """Mini window: 100x100, always on top, paints its round background."""
    m = player.mini_window
    assert m.size().toTuple() == (100, 100)
    assert m.windowFlags() & Qt.WindowStaysOnTopHint
    assert not m.grab().isNull()


def test_mini_menu_contents(player):
    """The right-click menu has all items in the original order (the volume slider has no label)."""
    texts = [a.text() for a in player.mini_window.menu.actions() if a.text()]
    assert texts == ["返回主界面", "下一曲", "上一曲", "单曲播放", "列表循环", "单曲循环",
                     "随机播放", "桌面歌词", "退出"]


def test_show_mini_syncs_state(player):
    """Entering mini mode copies the main window's volume, play mode and play/pause state."""
    player.set_volume(42)
    player.set_play_mode(PlayMode.SINGLE_LOOP)
    player.enter_mini_mode()
    m = player.mini_window
    assert m.volume_slider.value() == 42
    assert m.mode_group.checkedAction().text() == "单曲循环"
    assert m.play_button.isVisibleTo(m) and not m.pause_button.isVisibleTo(m)


def test_mini_follows_mode_changes_from_main(player):
    """Changing the mode in the main window ticks the same mode in the mini menu."""
    player.set_play_mode(PlayMode.RANDOM)
    assert player.mini_window.mode_group.checkedAction().text() == "随机播放"


def test_mini_mode_menu_changes_player_mode(player):
    """Choosing 列表循环 in the mini menu changes the player's mode and the main menu's tick."""
    menu_action(player.mini_window, "列表循环").trigger()
    assert player.play_mode == PlayMode.LIST_LOOP
    assert player.mode_group.checkedAction().text() == "列表循环"


def test_mini_volume_slider_sets_player_volume(player):
    """Moving the mini menu's volume slider changes the real audio volume (15 -> 0.15)."""
    player.mini_window.volume_slider.setValue(15)
    assert player.volume_button.volume() == 15
    assert abs(player.audio.volume() - 0.15) < 0.01


def test_mini_play_pause_next(player, songs):
    """Mini play starts music, pause (with fade) stops it, the small arrow plays the next song.

    How: click the real buttons and wait for the player state; also checks the mini
    window swaps its play/pause icon to match.
    """
    player.add_files(songs)
    player.set_play_mode(PlayMode.LIST_LOOP)
    player.enter_mini_mode()
    m = player.mini_window
    m.play_button.click()
    assert wait_until(player.is_playing)
    assert m.pause_button.isVisibleTo(m) and not m.play_button.isVisibleTo(m)
    m.pause_button.click()
    assert wait_until(lambda: not player.is_playing(), 3000)
    assert m.play_button.isVisibleTo(m)
    start = player.current_index
    # The third button (neither play nor pause) is the "next" arrow.
    [b for b in m.findChildren(type(m.play_button)) if b not in (m.play_button, m.pause_button)][0].click()
    assert player.current_index == (start + 1) % 3


def test_mini_menu_next_previous(player, songs):
    """下一曲 / 上一曲 in the mini menu move to the next / previous song."""
    player.add_files(songs)
    player.play_index(1)
    menu_action(player.mini_window, "下一曲").trigger()
    assert player.current_index == 2
    menu_action(player.mini_window, "上一曲").trigger()
    assert player.current_index == 1


def test_mini_menu_lyrics(player):
    """桌面歌词 shows the desktop lyric bar."""
    menu_action(player.mini_window, "桌面歌词").trigger()
    assert player.lyric_window.isVisible()


def test_mini_back_to_main(player):
    """返回主界面 shows the main window again and hides the mini window."""
    player.show()
    player.enter_mini_mode()
    menu_action(player.mini_window, "返回主界面").trigger()
    assert player.isVisible() and player.mini_window.isHidden()


def test_mini_double_click_back_to_main(player):
    """Double-clicking the mini window also returns to the main window.

    How: build a double-click mouse event and hand it to the window directly.
    """
    player.enter_mini_mode()
    ev = QMouseEvent(QEvent.MouseButtonDblClick, QPointF(50, 50), QPointF(50, 50),
                     Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
    player.mini_window.mouseDoubleClickEvent(ev)
    assert player.isVisible() and player.mini_window.isHidden()


def test_mini_exit_closes_player(player, songs):
    """退出 closes the whole player, and the playlist is saved on the way out."""
    player.add_files(songs)
    player.enter_mini_mode()
    menu_action(player.mini_window, "退出").trigger()
    assert player.mini_window.isHidden()
    assert saved_state(player.state_file)["files"] == player.files


def test_mini_context_menu_opens(player):
    """Right-clicking the mini window opens its menu.

    How: ``menu.exec`` is replaced by a mock that records the call instead of
    showing a real menu that would wait for a click.
    """
    with patch.object(player.mini_window.menu, "exec") as exec_:
        player.mini_window.contextMenuEvent(
            QContextMenuEvent(QContextMenuEvent.Mouse, QPoint(5, 5), QPoint(5, 5)))
    exec_.assert_called_once()


def test_mini_set_playing(player):
    """``set_playing(True/False)`` shows the pause or the play icon, never both."""
    m = player.mini_window
    m.set_playing(True)
    assert m.pause_button.isVisibleTo(m) and not m.play_button.isVisibleTo(m)
    m.set_playing(False)
    assert m.play_button.isVisibleTo(m) and not m.pause_button.isVisibleTo(m)
