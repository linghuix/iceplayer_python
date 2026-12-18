"""The 300x400 About box, opened by clicking the logo. Shows the program version and a
button that checks GitHub for a newer release."""
from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QFont, QPainter, QPalette
from PySide6.QtWidgets import QDialog, QLabel, QPushButton

from .. import __version__
from ..core.update_check import UpdateCheck, UpdateInfo
from .widgets import FONT_FAMILY, DraggableMixin, IceButton, pixmap

# The version line continues the picture's grey text block (冰点播放器 / 简洁 舒适 /
# 享受纯正的音乐, at y = 205, 229, 253 in about.png), one line below it, in its colour.
VERSION_TEXT = f"版本 {__version__}"
VERSION_GEOMETRY = (0, 282, 300, 18)          # x, y, width, height (centred horizontally)
VERSION_COLOR = QColor(150, 150, 150)

# The update button and its result line, below the version (where the picture is empty).
UPDATE_BUTTON_GEOMETRY = (95, 318, 110, 28)
UPDATE_STATUS_GEOMETRY = (0, 352, 300, 18)
CHECK_TEXT = "检查更新"
CHECKING_TEXT = "正在检查…"
DOWNLOAD_TEXT = "下载新版本"
UP_TO_DATE_TEXT = "已是最新版本"
NEW_VERSION_TEXT = "发现新版本 {version}"
FAILED_TEXT = "检查失败，请检查网络"
UPDATE_BUTTON_STYLE = (
    "QPushButton{color:rgb(1,149,255);background:transparent;border:1px solid rgb(1,149,255);"
    "border-radius:14px;}"
    "QPushButton:hover{background:rgba(1,149,255,30);}"
    "QPushButton:disabled{color:rgb(150,150,150);border-color:rgb(170,170,170);}")


def _grey_label(text, geometry, parent):
    """A centred grey 9-pt label, like the picture's text."""
    label = QLabel(text, parent)
    label.setGeometry(*geometry)
    label.setAlignment(Qt.AlignCenter)
    label.setFont(QFont(FONT_FAMILY, 9))
    palette = label.palette()
    palette.setColor(QPalette.WindowText, VERSION_COLOR)
    label.setPalette(palette)
    return label


class AboutDialog(DraggableMixin, QDialog):
    """Frameless, modal 300x400 About box with a close (X) button, the program version
    (``version_label``) and an update check (``update_button``, ``update_status``).
    Draggable."""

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

        self.version_label = _grey_label(VERSION_TEXT, VERSION_GEOMETRY, self)

        self.update_button = QPushButton(CHECK_TEXT, self)
        self.update_button.setGeometry(*UPDATE_BUTTON_GEOMETRY)
        self.update_button.setFont(QFont(FONT_FAMILY, 9))
        self.update_button.setCursor(Qt.PointingHandCursor)
        self.update_button.setFocusPolicy(Qt.NoFocus)
        self.update_button.setStyleSheet(UPDATE_BUTTON_STYLE)
        self.update_button.clicked.connect(self._on_update_clicked)
        self.update_status = _grey_label("", UPDATE_STATUS_GEOMETRY, self)

        self.update_check = UpdateCheck(self)
        self.update_check.finished.connect(self._on_update_result)
        self._release_url = ""         # set when a newer release was found
        self._checking = False         # a check started in this opening is running

    def showEvent(self, event):
        """Qt callback: every time the box opens, the update area starts fresh (no old
        result, button reads 检查更新).

        Args:
            event: Qt show event (passed on).
        """
        self._reset_update_area()
        super().showEvent(event)

    def _reset_update_area(self):
        """Back to the start: 检查更新, no result line. A check still running from an
        earlier opening is ignored when it finishes."""
        self._checking = False
        self._release_url = ""
        self.update_button.setEnabled(True)
        self.update_button.setText(CHECK_TEXT)
        self.update_status.setText("")
        self.update_status.setToolTip("")

    def _on_update_clicked(self):
        """Update button: open the newer release's page if one was found; otherwise
        start checking GitHub in the background."""
        if self._release_url:
            QDesktopServices.openUrl(QUrl(self._release_url))
            return
        self._checking = True
        self.update_button.setEnabled(False)
        self.update_button.setText(CHECKING_TEXT)
        self.update_status.setText("")
        self.update_check.start(__version__)

    def _on_update_result(self, info: UpdateInfo | None, error: str):
        """Check finished (GUI thread): show the result, unless the box was closed and
        reopened since the check started (then it is ignored).

        Args:
            info:  The latest release, or None if the check failed.
            error: "" or why it failed (no internet, GitHub error...).
        """
        if not self._checking:
            return
        self._checking = False
        self.update_button.setEnabled(True)
        if info is None:
            self.update_button.setText(CHECK_TEXT)
            self.update_status.setText(FAILED_TEXT)
            self.update_status.setToolTip(error)
        elif info.newer:
            self._release_url = info.url
            self.update_button.setText(DOWNLOAD_TEXT)
            self.update_status.setText(NEW_VERSION_TEXT.format(version=info.latest_version))
            self.update_status.setToolTip(info.url)
        else:
            self.update_button.setText(CHECK_TEXT)
            self.update_status.setText(UP_TO_DATE_TEXT)
            self.update_status.setToolTip("")

    def paintEvent(self, event):
        """Qt callback: draw the about.png picture (labels and the button draw themselves).

        Args:
            event: Qt paint event (unused).
        """
        QPainter(self).drawPixmap(0, 0, self._background)
