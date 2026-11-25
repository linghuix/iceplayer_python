"""LRC lyric files: decoding, parsing, reading/writing, and the lyric timeline.

Plain Python (no Qt), part of the business layer (``iceplayer.core``):

* ``_decode``       raw .lrc bytes -> text (guesses UTF-8 / UTF-16 / GBK).
* ``parse_lrc``     text -> sorted list of (milliseconds, lyric line).
* ``load_lrc_for``  find and read ``song.lrc`` next to ``song.mp3``.
* ``save_lrc_for``  write downloaded lyrics as ``song.lrc`` (never overwrites).
* ``Lyrics``        answers "which line should show at this playback position?".
"""
import bisect
import re
from pathlib import Path

# One time tag: [mm:ss], [mm:ss.x], [mm:ss.xx], [mm:ss.xxx] or [mm:ss:xx].
_TAG = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")
# Common Chinese characters (CJK Unified Ideographs).
_CJK = re.compile(r"[\u4e00-\u9fff]")
# Anything outside: ASCII/Latin, general punctuation, CJK symbols + kana, CJK, hangul, full-width forms.
_UNUSUAL = re.compile(r"[^\x00-\u024f\u2000-\u206f\u3000-\u30ff\u4e00-\u9fff\uac00-\ud7af\uff00-\uffef]")


def _decode(raw: bytes) -> str:
    """Turn the bytes of a lyric file into text, guessing the encoding.

    Args:
        raw: The whole file content.

    Returns:
        The decoded text. Order of checks:
        1. UTF-16 or UTF-8 byte-order mark (BOM) -> that encoding.
        2. NUL bytes (written by the old C++ IcePlayer) are removed.
        3. Try UTF-8 and GB18030 (a superset of GBK). If both work, prefer GBK when
           the UTF-8 reading contains unusual scripts but the GBK reading is Chinese
           (short GBK text such as "一" is also valid UTF-8 Cyrillic).
        4. Otherwise UTF-8, then GBK, then UTF-8 with bad bytes replaced. Never raises.
    """
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig", errors="replace")
    raw = raw.replace(b"\x00", b"")  # files written by the old C++ version via QDataStream
    try:
        utf8 = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        utf8 = None
    try:
        gbk = raw.decode("gb18030")
    except UnicodeDecodeError:
        gbk = None
    # Some short GBK byte sequences are also valid UTF-8 (e.g. "一" = D2 BB = Cyrillic "һ").
    # If the UTF-8 reading has characters from outside the scripts lyrics normally use
    # (Latin, CJK, kana, hangul) while the GBK reading is Chinese, the GBK reading wins.
    if utf8 is not None and gbk is not None and _UNUSUAL.search(utf8) and _CJK.search(gbk):
        return gbk
    if utf8 is not None:
        return utf8
    if gbk is not None:
        return gbk
    return raw.decode("utf-8", errors="replace")


def parse_lrc(text: str) -> list[tuple[int, str]]:
    """Read LRC lyric text into a timeline.

    Args:
        text: Lyric file content, e.g. ``"[00:05.54]hello\\n[00:08.00][01:10.00]chorus"``.

    Returns:
        A list of ``(milliseconds, line)`` sorted by time, e.g.
        ``[(5540, "hello"), (8000, "chorus"), (70000, "chorus")]``.
        A line with several time tags appears once per tag. Lines without a time tag
        (including ``[ti:...]`` / ``[ar:...]`` headers) are skipped; text is trimmed.
    """
    entries = []
    for line in text.splitlines():
        tags = list(_TAG.finditer(line))
        if not tags:
            continue
        lyric = _TAG.sub("", line).strip()
        for match in tags:
            minutes, seconds, fraction = int(match[1]), int(match[2]), match[3] or "0"
            milliseconds = int(fraction.ljust(3, "0")[:3])  # ".5" -> 500, ".54" -> 540, ".543" -> 543
            entries.append((minutes * 60000 + seconds * 1000 + milliseconds, lyric))
    entries.sort(key=lambda entry: entry[0])
    return entries


def load_lrc_for(audio_path: str) -> list[tuple[int, str]]:
    """Load the lyrics that belong to a song.

    Args:
        audio_path: Path of the song, e.g. ``"D:/Music/song.mp3"``.

    Returns:
        The parsed timeline from ``D:/Music/song.lrc`` (see ``parse_lrc``), or an
        empty list if that file doesn't exist or can't be read.
    """
    lrc = Path(audio_path).with_suffix(".lrc")
    if not lrc.is_file():
        return []
    try:
        return parse_lrc(_decode(lrc.read_bytes()))
    except OSError:
        return []



def save_lrc_for(audio_path: str, text: str) -> bool:
    """Save downloaded lyrics next to the song as ``song.lrc`` (UTF-8).

    Args:
        audio_path: Path of the song, e.g. ``"D:/Music/song.mp3"``.
        text:       LRC text.

    Returns:
        True if written. False if the folder isn't writable (e.g. a CD or a read-only
        share): the lyrics are still shown, just downloaded again next time. An
        existing ``song.lrc`` is never overwritten.
    """
    lrc = Path(audio_path).with_suffix(".lrc")
    try:
        with open(lrc, "x", encoding="utf-8", newline="\n") as lrc_file:
            lrc_file.write(text)
        return True
    except OSError:
        return False


class Lyrics:
    """A song's lyric timeline with fast "current line" lookup.

    ``bool(lyrics)`` is False when the song has no lyrics.
    """

    def __init__(self, entries=()):
        """Store the timeline.

        Args:
            entries: Time-sorted ``(milliseconds, line)`` pairs from ``parse_lrc``;
                     empty (the default) means "no lyrics".
        """
        self.entries = list(entries)
        self._times = [time_ms for time_ms, _ in self.entries]

    def __bool__(self):
        """Returns: True if there is at least one lyric line."""
        return bool(self.entries)

    def line_at(self, position_ms: int) -> str | None:
        """Find the line to display at a playback position.

        Args:
            position_ms: Playback position in milliseconds.

        Returns:
            The last line whose time is <= ``position_ms`` (it stays shown until the
            next line starts), or None before the first line / when there are no lyrics.
        """
        i = bisect.bisect_right(self._times, position_ms) - 1
        return self.entries[i][1] if i >= 0 else None
