"""The always-on-top desktop lyric bar (view only: it shows the text it is given)."""
from PySide6.QtCore import QRect, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter
from PySide6.QtWidgets import QMenu, QWidget

from .widgets import FONT_FAMILY, DraggableMixin, pixmap


class LyricWindow(DraggableMixin, QWidget):
    """800x80 frameless, always-on-top desktop lyric bar (ICE_Lrc in the C++ version).

    Drag it with the left mouse button; right-click → 隐藏 hides it.

    Signals:
        visibility_changed(bool): the bar was shown (True) or hidden (False), however
                                  that happened (lyric button, its own 隐藏 menu...).
    """

    visibility_changed = Signal(bool)

    def __init__(self):
        """Create the (hidden) bar showing the app name 冰点播放器. Takes no inputs."""
        super().__init__(None, Qt.Window | Qt.FramelessWindowHint | Qt.Tool | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFixedSize(800, 80)
        self._background = pixmap("lrc_background.png")
        self._font = QFont(FONT_FAMILY, 25)
        self._text = "冰点播放器"
        self.menu = QMenu(self)
        self.menu.addAction("隐藏", self.hide)

    def text(self) -> str:
        """Returns: the lyric text currently set (before the "Music..." substitution)."""
        return self._text

    def set_text(self, text: str):
        """Show a new lyric line.

        Args:
            text: The line to display. Repainting happens only if it changed.
        """
        if text != self._text:
            self._text = text
            self.update()

    def paintEvent(self, event):
        """Qt callback: draw the background and the centred blue text with a grey shadow.

        Args:
            event: Qt paint event (unused). Text shorter than 2 characters is drawn
                   as "Music..." like the original.
        """
        painter = QPainter(self)
        painter.setRenderHint(QPainter.TextAntialiasing)
        painter.drawPixmap(0, 0, self._background)
        painter.setFont(self._font)
        text = self._text if len(self._text) >= 2 else "Music..."
        rect = QRect(0, 6, 800, 60)
        painter.setPen(QColor(90, 105, 115, 200))  # shadow
        painter.drawText(rect.translated(1, 1), Qt.AlignCenter, text)
        painter.setPen(QColor(1, 150, 255))
        painter.drawText(rect, Qt.AlignCenter, text)

    def showEvent(self, event):
        """Qt callback: announce that the bar is now shown.

        Args:
            event: Qt show event (passed on).
        """
        super().showEvent(event)
        self.visibility_changed.emit(True)

    def hideEvent(self, event):
        """Qt callback: announce that the bar is now hidden.

        Args:
            event: Qt hide event (passed on).
        """
        super().hideEvent(event)
        self.visibility_changed.emit(False)

    def contextMenuEvent(self, event):
        """Qt callback on right-click: open the menu with 隐藏 (hide).

        Args:
            event: Qt context-menu event; its ``globalPos()`` places the menu.
        """
        self.menu.exec(event.globalPos())
