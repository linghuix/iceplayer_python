"""Online lyrics from lrclib.net (used when a song has no .lrc file).

Plain Python (no Qt), part of the business layer (``iceplayer.core``). The search
blocks, so ``LyricService`` runs it in a background thread.

* ``search_terms``   title/artist for the search (from the tags, never split from the file name).
* ``search_lrclib``  ask lrclib.net for timed lyrics (title + artist, then title only).
* ``pick_lyrics``    choose the best of lrclib's results.

Future lyric sources (see exec-plans multi-source-lyric-search) plug in next to this.
"""
import json
import logging
import os
import urllib.parse
import urllib.request

from .lrc import parse_lrc

# lrclib.net: free lyric database, no API key. ICEPLAYER_LRCLIB_URL replaces it (the
# tests point it at a local fake server so they never use the internet).
LRCLIB_URL = "https://lrclib.net/api/search"
USER_AGENT = "IcePlayer-python (https://github.com/linghuix/iceplayer_python)"
UNKNOWN_ARTIST = "未知音乐家"      # the artist label when a song has no artist tag
LOG_RESULTS = 10                  # how many search results are listed in the console
# Title-only search (after title + artist found nothing): accept only results at
# most this much longer/shorter than the song, if its length is known.
TITLE_ONLY_MAX_DIFF_MS = 10_000

# Console messages about the online search ("[歌词] ..."). app.main() prints INFO
# messages to the console when there is one (python run.py, VS Code).
log = logging.getLogger("iceplayer.lyrics")


def search_terms(title: str, artist: str, file_stem: str) -> tuple[str, str]:
    """Decide what to search for.

    Args:
        title:     Title tag, or "" when the song has none.
        artist:    Artist tag, or "" / "未知音乐家" when the song has none.
        file_stem: File name without extension, e.g. "布拉格广场 - 蔡依林,周杰伦".

    Returns:
        ``(title, artist)`` from the tags. The file name is never split into title and
        artist (names are written in both orders, "Artist - Title" and "Title -
        Artist"). Only when there is no title tag is the whole file name used as the
        title. The artist is "" when there is no artist tag (then only the title is
        searched).
    """
    artist = "" if artist.strip() == UNKNOWN_ARTIST else artist.strip()
    return title.strip() or file_stem.strip(), artist


def pick_lyrics(results: list, duration_ms: int = 0, max_diff_ms: int = 0) -> str | None:
    """Choose the best lyrics from lrclib's search results.

    Args:
        results:     The decoded JSON list; each item may have ``syncedLyrics`` (LRC text
                     with time tags, or null) and ``duration`` (seconds).
        duration_ms: Length of the playing song, 0 if unknown.
        max_diff_ms: If > 0 and the song length is known, results whose length differs
                     by more than this are rejected (used for title-only searches, which
                     also find other songs with the same name). 0: no limit.

    Returns:
        The ``syncedLyrics`` of the result whose duration is closest to the song's
        (the first such result if the duration is unknown, so lrclib's own ranking
        decides), or None if no (acceptable) result has timed lyrics. Untimed
        ``plainLyrics`` are ignored: the lyric bar needs times.
    """
    timed = [result for result in results if isinstance(result, dict)
             and isinstance(result.get("syncedLyrics"), str) and parse_lrc(result["syncedLyrics"])]
    log.info("[歌词] %d 个结果，其中 %d 个带时间轴", len(results), len(timed))
    for i, result in enumerate(results[:LOG_RESULTS], 1):
        if isinstance(result, dict):
            log.info("[歌词]   %d. id=%s  %s - %s  《%s》  %s 秒  %s", i, result.get("id"),
                     result.get("artistName"), result.get("trackName"), result.get("albumName"),
                     result.get("duration"), "带时间轴" if result in timed else "无时间轴")
    if len(results) > LOG_RESULTS:
        log.info("[歌词]   ... 还有 %d 个", len(results) - LOG_RESULTS)
    if not timed:
        return None

    def distance(result):
        try:
            return abs(float(result.get("duration") or 0) * 1000 - duration_ms)
        except (TypeError, ValueError):
            return float("inf")
    if duration_ms > 0:
        timed.sort(key=distance)       # stable: equal distances keep lrclib's order
        if max_diff_ms > 0:
            close = [result for result in timed if distance(result) <= max_diff_ms]
            if len(close) < len(timed):
                log.info("[歌词] 排除 %d 个时长与歌曲 (%.0f 秒) 相差超过 %.0f 秒的结果",
                         len(timed) - len(close), duration_ms / 1000, max_diff_ms / 1000)
            timed = close
            if not timed:
                return None
    best = timed[0]
    log.info("[歌词] 选中 id=%s %s - %s (%s 秒%s)", best.get("id"), best.get("artistName"),
             best.get("trackName"), best.get("duration"),
             f"，歌曲 {duration_ms / 1000:.0f} 秒" if duration_ms > 0 else "，歌曲时长未知")
    return best["syncedLyrics"]


def search_lrclib(title: str, artist: str = "", duration_ms: int = 0,
                  timeout: float = 10.0) -> str | None:
    """Search lrclib.net for a song's timed lyrics.

    Calls ``<LRCLIB_URL>?track_name=<title>&artist_name=<artist>`` (artist left out
    when unknown). If title + artist find nothing, searches again by title only
    (the artist tag may be spelled differently, e.g. "Jay Chou" / "周杰伦"); then
    results more than ``TITLE_ONLY_MAX_DIFF_MS`` longer or shorter than the song are
    rejected, because they are probably another song with the same name. Blocks until
    the answer arrives, so call it from a background thread.

    Args:
        title:       Song title, e.g. "晴天". Nothing is searched if it is empty.
        artist:      Artist, e.g. "周杰伦", or "" if unknown.
        duration_ms: Song length, to prefer the matching version (see ``pick_lyrics``).
        timeout:     Seconds to wait for the server.

    Returns:
        LRC text (``[00:28.90] ...`` lines), or None if nothing with timed lyrics was found.

    Raises:
        OSError: no connection, timeout or an HTTP error (``urllib.error.URLError`` is
            an OSError). ``ValueError`` if the server's answer isn't JSON.
    """
    if not title.strip():
        log.info("[歌词] 没有歌名，不搜索")
        return None
    log.info("[歌词] 搜索: 歌名=%s  歌手=%s", title, artist or "(未知)")
    if artist:
        lrc = pick_lyrics(_lrclib_get({"track_name": title, "artist_name": artist}, timeout),
                          duration_ms)
        if lrc:
            return lrc
        log.info("[歌词] 歌名+歌手没有找到，改为只搜索歌名: %s", title)
        return pick_lyrics(_lrclib_get({"track_name": title}, timeout), duration_ms,
                           max_diff_ms=TITLE_ONLY_MAX_DIFF_MS)
    return pick_lyrics(_lrclib_get({"track_name": title}, timeout), duration_ms)


def _lrclib_get(params: dict, timeout: float) -> list:
    """One request to the lrclib search API.

    Args:
        params:  Query, e.g. ``{"track_name": "晴天", "artist_name": "周杰伦"}``.
        timeout: Seconds to wait.

    Returns:
        The decoded JSON results (an empty list if the answer isn't a list).

    Raises:
        OSError / ValueError: see ``search_lrclib``.
    """
    base_url = os.environ.get("ICEPLAYER_LRCLIB_URL", LRCLIB_URL)
    url = base_url + "?" + urllib.parse.urlencode(params)
    log.info("[歌词] 网址: %s",
             base_url + "?" + "&".join(f"{key}={value}" for key, value in params.items()))
    log.info("[歌词]   (编码后: %s)", url)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        log.info("[歌词] 服务器回应 HTTP %s", response.status)
        results = json.loads(response.read().decode("utf-8"))
    return results if isinstance(results, list) else []
