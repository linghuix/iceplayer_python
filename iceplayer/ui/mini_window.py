"""The 100x100 mini-mode window.

It has no playback logic of its own: its buttons and menu items call the
``PlayerController``, and it listens to the controller's signals to keep its
play/pause icon and mode tick in sync. Actions that concern other windows (return to
the main window, toggle the lyric bar, quit) are announced with signals, so this
window doesn't depend on the main window.
"""
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QActionGroup, QPainter
from PySide6.QtWidgets import QMenu, QSlider, QWidget, QWidgetAction

from ..core.playlist import MODE_NAMES, PlayMode
from .widgets import MENU_STYLE, SLIDER_STYLE, DraggableMixin, IceButton, pixmap


class MiniWindow(DraggableMixin, QWidget):
    """100x100 always-on-top mini player: play/pause and next buttons plus a right-click
    menu (返回主界面, volume, 下一曲, 上一曲, play modes, 桌面歌词, 退出).
    Double-click returns to the main window.

    Signals:
        back_requested():   返回主界面 / double-click (this window hides itself).
        lyrics_requested(): 桌面歌词 (show/hide the lyric bar).
        quit_requested():   退出.
    """

    back_requested = Signal()
    lyrics_requested = Signal()
    quit_requested = Signal()

    def __init__(self, controller):
        """Create the (hidden) mini window and connect it to the controller.

        Args:
            controller: The ``PlayerController``. Its methods are called for every
                        playback action, and its ``playing_changed`` / ``mode_changed``
                        signals keep this window in sync.
        """
        super().__init__(None, Qt.FramelessWindowHint | Qt.Tool | Qt.WindowStaysOnTopHint)
        self.controller = controller
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setWindowOpacity(0.9)
        self.setFixedSize(100, 100)
        self._background = pixmap("mini.png")

        self.play_button = IceButton(self, "mini_play.png", None, (34, 34))
        self.play_button.setGeometry(29, 29, 34, 34)
        self.pause_button = IceButton(self, "mini_pause.png", None, (34, 34))
        self.pause_button.setGeometry(24, 29, 34, 34)
        self.pause_button.hide()
        next_button = IceButton(self, "mini_next.png", None, (9, 15))
        next_button.setGeometry(61, 48, 34, 34)

        self.play_button.clicked.connect(controller.play)
        self.pause_button.clicked.connect(controller.pause)
        next_button.clicked.connect(controller.next)
        controller.playing_changed.connect(self.set_playing)
        controller.mode_changed.connect(self._sync_mode)

        self._build_menu()

    def _build_menu(self):
        """Create the right-click menu and its volume slider and play-mode items.
        Takes no inputs; stores ``self.menu``, ``self.volume_slider`` and ``self.mode_group``."""
        controller = self.controller
        self.menu = QMenu(self)
        self.menu.setStyleSheet(MENU_STYLE)
        self.menu.addAction("返回主界面", self.back_to_main)
        self.menu.addSeparator()

        self.volume_slider = QSlider(Qt.Horizontal)
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setFixedSize(120, 25)
        self.volume_slider.setStyleSheet(SLIDER_STYLE)
        self.volume_slider.valueChanged.connect(controller.set_volume)
        volume_action = QWidgetAction(self.menu)
        volume_action.setDefaultWidget(self.volume_slider)
        self.menu.addAction(volume_action)
        self.menu.addSeparator()

        self.menu.addAction("下一曲", controller.next)
        self.menu.addAction("上一曲", controller.previous)
        self.menu.addSeparator()

        self.mode_group = QActionGroup(self)
        for mode in PlayMode:
            action = self.mode_group.addAction(MODE_NAMES[mode])
            action.setCheckable(True)
            action.setData(int(mode))
        self.mode_group.triggered.connect(lambda action: controller.set_mode(PlayMode(action.data())))
        self.menu.addActions(self.mode_group.actions())
        self.menu.addSeparator()

        self.menu.addAction("桌面歌词", self.lyrics_requested.emit)
        self.menu.addSeparator()
        self.menu.addAction("退出", self.quit_requested.emit)

    def _sync_mode(self, mode: int):
        """Tick the menu item for a play mode (called when the mode changes anywhere).

        Args:
            mode: ``PlayMode`` value 0-3.
        """
        self.mode_group.actions()[mode].setChecked(True)

    def set_playing(self, playing: bool):
        """Show the pause icon while playing, otherwise the play icon.

        Args:
            playing: True if music is playing.
        """
        self.play_button.setVisible(not playing)
        self.pause_button.setVisible(playing)

    def show_mini(self):
        """Copy the current mode, play state and volume into this window, then show it.
        Takes no inputs. The volume slider is updated without emitting, so opening mini
        mode doesn't change the volume."""
        controller = self.controller
        self._sync_mode(controller.play_mode)
        self.set_playing(controller.is_playing())
        self.volume_slider.blockSignals(True)
        self.volume_slider.setValue(controller.volume())
        self.volume_slider.blockSignals(False)
        self.show()

    def back_to_main(self):
        """Ask for the main window (``back_requested``) and hide this mini window."""
        self.back_requested.emit()
        self.hide()

    def mouseDoubleClickEvent(self, event):
        """Qt callback: a double-click returns to the main window.

        Args:
            event: Qt mouse event (unused).
        """
        self.back_to_main()

    def paintEvent(self, event):
        """Qt callback: draw the round mini.png background.

        Args:
            event: Qt paint event (unused).
        """
        QPainter(self).drawPixmap(0, 0, self._background)

    def contextMenuEvent(self, event):
        """Qt callback on right-click: open the mini menu at the mouse.

        Args:
            event: Qt context-menu event; its ``globalPos()`` places the menu.
        """
        self.menu.exec(event.globalPos())
