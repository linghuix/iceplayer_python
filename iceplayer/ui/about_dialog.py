"""The 300x400 About box, opened by clicking the logo."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QDialog

from .widgets import DraggableMixin, IceButton, pixmap


class AboutDialog(DraggableMixin, QDialog):
    """Frameless, modal 300x400 About box with a close (X) button. Draggable."""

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

    def paintEvent(self, event):
        """Qt callback: draw the about.png picture.

        Args:
            event: Qt paint event (unused).
        """
        QPainter(self).drawPixmap(0, 0, self._background)
