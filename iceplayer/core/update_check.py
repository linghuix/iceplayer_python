"""Check GitHub for a newer IcePlayer release.

The release workflow publishes each version as a GitHub Release tagged ``v<version>``
(e.g. ``v2.2.1``). This module asks GitHub for the latest published release and
compares its version with the running one.

* ``parse_version``     "v2.2.1" -> (2, 2, 1).
* ``is_newer``          compare two version strings.
* ``check_for_update``  ask GitHub (blocking) and return an ``UpdateInfo``.
* ``UpdateCheck``       runs ``check_for_update`` in a background thread and reports the
                        result with a Qt signal, so the window never freezes.

Only a request to GitHub's public API is made; nothing about the user is sent.
``ICEPLAYER_UPDATE_URL`` replaces the address (the tests point it at a local fake server
so they never use the internet).
"""
import json
import os
import threading
import urllib.request
from dataclasses import dataclass

from PySide6.QtCore import QObject, Signal

LATEST_RELEASE_URL = "https://api.github.com/repos/linghuix/iceplayer_python/releases/latest"
USER_AGENT = "IcePlayer-python update check (https://github.com/linghuix/iceplayer_python)"


@dataclass
class UpdateInfo:
    """Result of an update check.

    Attributes:
        latest_version: Version of the latest release, e.g. "2.3.0" (without the "v").
        newer:          True if it is newer than the running version.
        url:            The release's web page (where the installer and portable exe are).
    """
    latest_version: str
    newer: bool
    url: str


def parse_version(text: str) -> tuple[int, ...] | None:
    """Turn a version or tag into comparable numbers.

    Args:
        text: e.g. "2.2.1", "v2.2.1" or "V2.10".

    Returns:
        ``(2, 2, 1)``; None if it isn't dot-separated numbers (e.g. "v2.3-beta").
    """
    text = text.strip()
    if text[:1] in ("v", "V"):
        text = text[1:]
    parts = text.split(".")
    if not parts or not all(part.isdigit() for part in parts):
        return None
    return tuple(int(part) for part in parts)


def is_newer(latest: str, current: str) -> bool:
    """Tell whether ``latest`` is a newer version than ``current``.

    Args:
        latest:  e.g. "v2.3.0".
        current: e.g. "2.2.1".

    Returns:
        True only if both parse and ``latest`` is greater ("2.10" > "2.9"; "2.2" == "2.2.0").
    """
    new, old = parse_version(latest), parse_version(current)
    if new is None or old is None:
        return False
    width = max(len(new), len(old))
    return new + (0,) * (width - len(new)) > old + (0,) * (width - len(old))


def check_for_update(current_version: str, timeout: float = 10.0) -> UpdateInfo:
    """Ask GitHub for the latest release and compare it with ``current_version``.

    Blocks until GitHub answers, so call it from a background thread (``UpdateCheck``).

    Args:
        current_version: The running version, e.g. ``iceplayer.__version__``.
        timeout:         Seconds to wait for GitHub.

    Returns:
        ``UpdateInfo`` for the latest release.

    Raises:
        OSError:    no connection, timeout, or an HTTP error (e.g. 404 when there is no
                    release yet; ``urllib.error.URLError`` is an OSError).
        ValueError: the answer isn't a release (not JSON, or no usable tag).
    """
    url = os.environ.get("ICEPLAYER_UPDATE_URL", LATEST_RELEASE_URL)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT,
                                                   "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        release = json.loads(response.read().decode("utf-8"))
    tag = release.get("tag_name") if isinstance(release, dict) else None
    if not isinstance(tag, str) or parse_version(tag) is None:
        raise ValueError(f"unexpected release tag: {tag!r}")
    latest = tag.strip().lstrip("vV")
    return UpdateInfo(latest, is_newer(latest, current_version), str(release.get("html_url", "")))


class UpdateCheck(QObject):
    """Runs ``check_for_update`` in a background thread.

    Signals:
        finished(info, error): emitted in the GUI thread when the check ends. ``info``
            is an ``UpdateInfo`` or None; ``error`` is "" or why the check failed.
    """

    finished = Signal(object, str)

    def start(self, current_version: str):
        """Start one check and return immediately.

        Args:
            current_version: The running version.
        """
        threading.Thread(target=self._run, args=(current_version,), daemon=True).start()

    def _run(self, current_version: str):
        """Background thread: check and report through ``finished``. Never raises."""
        try:
            info, error = check_for_update(current_version), ""
        except (OSError, ValueError) as failure:
            info, error = None, str(failure) or type(failure).__name__
        try:
            self.finished.emit(info, error)     # queued to the GUI thread by Qt
        except RuntimeError:
            pass                                # the window was closed meanwhile
