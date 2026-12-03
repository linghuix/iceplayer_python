"""The 300x400 About box, opened by clicking the logo. Shows the program version."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPalette
from PySide6.QtWidgets import QDialog, QLabel

from .. import __version__
from .widgets import FONT_FAMILY, DraggableMixin, IceButton, pixmap

# The version line continues the picture's grey text block (冰点播放器 / 简洁 舒适 /
# 享受纯正的音乐, at y = 205, 229, 253 in about.png), one line below it, in its colour.
VERSION_TEXT = f"版本 {__version__}"
VERSION_GEOMETRY = (0, 282, 300, 18)          # x, y, width, height (centred horizontally)
VERSION_COLOR = QColor(150, 150, 150)


class AboutDialog(DraggableMixin, QDialog):
    """Frameless, modal 300x400 About box with a close (X) button and the program
    version (``version_label``). Draggable."""

    def __init__(self, parent=None):
        """Create the (hidden) dialog; call ``show()`` to open it.

        Args:
            parent: Window it belongs to (the main player); modal over it.
        """
        super().__init__(parent, Qt.FramelessWindowHint | Qt.Dialog)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setWindowOpacity(0.9)
        self.setFixedSize(300, 400)
        self.setModal(True)
        self._background = pixmap("about.png")
        close = IceButton(self, "close.png", "close_hover.png", (20, 20))
        close.setGeometry(255, 12, 30, 30)
        close.clicked.connect(self.close)

        self.version_label = QLabel(VERSION_TEXT, self)
        self.version_label.setGeometry(*VERSION_GEOMETRY)
        self.version_label.setAlignment(Qt.AlignCenter)
        self.version_label.setFont(QFont(FONT_FAMILY, 9))
        palette = self.version_label.palette()
        palette.setColor(QPalette.WindowText, VERSION_COLOR)
        self.version_label.setPalette(palette)

    def paintEvent(self, event):
        """Qt callback: draw the about.png picture (the version label draws itself on top).

        Args:
            event: Qt paint event (unused).
        """
        QPainter(self).drawPixmap(0, 0, self._background)
