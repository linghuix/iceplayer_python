"""``PlayerController``: the one object the windows talk to.

It owns and coordinates the business services:

* ``library``  (``SongLibrary``)        the playlist and the current song;
* ``playback`` (``PlaybackController``) audio;
* ``lyrics``   (``LyricService``)       lyrics and the online search;
* ``search_index`` (``SearchIndex``)  what is known about each song (tags, lyrics,
  missing files), checked in the background, and searching it;
* ``database`` (``SongDatabase``)       the local file all of this is saved in;

plus the play mode. Windows call its methods Windows call its methods (``play_index``,
``play_path``, ``next``, ``toggle`` ...) and redraw themselves from its signals and those of
``library`` / ``lyrics``. Nothing here knows about windows or widgets.
"""
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QImage
from PySide6.QtMultimedia import QMediaMetaData

from .database import SongDatabase, database_path_for
from .library import SongLibrary, audio_files_in
from .lyric_service import LyricService
from .playback import PlaybackController
from .playlist import PlayMode, load_state, next_index, previous_index
from .search import SearchIndex, SearchResults
from .tags import Tags, read_tags

UNKNOWN_ARTIST = "未知音乐家"
UNKNOWN_ALBUM = "未知专辑"


@dataclass
class SongInfo:
    """What the windows show about the current song once its tags are read.

    Attributes:
        path:   Song file.
        title:  Title tag, or the file name without extension.
        artist: Artist (or album artist), or "未知音乐家".
        album:  Album, or "未知专辑".
        cover:  Embedded cover picture, or None (then ``song.jpg`` / the default cover
                shown at ``song_started`` stays).
    """
    path: str
    title: str
    artist: str
    album: str
    cover: QImage | None = None


def cover_file_for(path: str) -> str | None:
    """The cover picture stored next to a song.

    Args:
        path: Song path.

    Returns:
        ``song.jpg`` next to it if that file exists, else None.
    """
    cover_path = Path(path).with_suffix(".jpg")
    return str(cover_path) if cover_path.is_file() else None


class PlayerController(QObject):
    """Playback, playlist and lyrics, as one interface for the windows.

    Signals:
        song_started(int, str): a song was loaded and started (row, path). Windows show
                                its file name and ``cover_file_for(path)`` until tags arrive.
        song_info_changed(object): the current song's ``SongInfo`` (tags were read).
        song_cleared():         no current song any more (removed / list cleared).
        playing_changed(bool):  playing (True) or paused/stopped (False).
        position_changed(int):  playback position in ms.
        duration_changed(int):  song length in ms.
        mode_changed(int):      new ``PlayMode`` value.
        volume_changed(int):    new volume 0-100.

    Attributes:
        library / playback / lyrics / search_index: the services (windows may read them and connect
                                     to their signals, but change them only through
                                     this controller's methods).
        play_mode (PlayMode):   active play mode.
        state_file (Path):      the old ``IceList.json``: read once, the first time,
                                to fill the database; never written.
        database (SongDatabase): where playlist, volume, mode and song information
                                are saved (``IceList.db`` next to ``state_file``).
    """

    song_started = Signal(int, str)
    song_info_changed = Signal(object)
    song_cleared = Signal()
    playing_changed = Signal(bool)
    position_changed = Signal(int)
    duration_changed = Signal(int)
    mode_changed = Signal(int)
    volume_changed = Signal(int)

    def __init__(self, state_file: Path, parent=None):
        """Create the services and restore the saved playlist, volume and mode.

        Args:
            state_file: The old playlist file (normally IceList.json). The database is
                        the same path with ``.db``; if it has no playlist yet, the one in
                        ``state_file`` is imported (``state_file`` stays as it is).
                        Starting up never checks the music files: the songs are checked
                        in the background (missing ones are then marked 失效).
            parent:     Owning QObject (optional).
        """
        super().__init__(parent)
        self.state_file = Path(state_file)
        self.play_mode = PlayMode.SINGLE
        self._ready = False
        self._file_tags = Tags()     # current song's tags read by mutagen
        self._pending_seek = None    # play_path's start position, until the song is loaded

        self.database = SongDatabase(database_path_for(self.state_file))
        self.library = SongLibrary(self)
        self.playback = PlaybackController(self)
        self.lyrics = LyricService(self.playback.position, self.playback.duration, self)
        self.search_index = SearchIndex(self.library, self.database, self)
        self.search_index.missing_found.connect(self._on_missing)
        self.library.songs_added.connect(lambda _row, _paths: self.search_index.refresh())

        playback = self.playback
        playback.playing_changed.connect(self.playing_changed)
        playback.position_changed.connect(self.position_changed)
        playback.position_changed.connect(self.lyrics.update_position)
        playback.duration_changed.connect(self.duration_changed)
        playback.loaded.connect(self._apply_pending_seek)
        playback.volume_changed.connect(self.volume_changed)
        playback.ended.connect(self._on_ended)
        playback.invalid.connect(lambda: self.library.mark_invalid(self.library.current_index))
        playback.error.connect(lambda: self.library.mark_invalid(self.library.current_index))
        playback.metadata_changed.connect(self._on_metadata)

        imported = not self.database.has_state()
        state = load_state(self.state_file) if imported else self.database.load_state()
        self.set_volume(state["volume"])
        self.set_mode(PlayMode(state["mode"]))
        self.add_files(state["files"], save=False)
        self._ready = True   # from now on, changes are saved (see save_state)
        if imported and self.state_file.exists():
            self.save_state()   # first start with the database: keep the old playlist

    # ------------------------------------------------------------ playlist
    def add_files(self, paths, save: bool = True):
        """Append songs to the playlist (duplicates skipped, missing files marked 失效).

        Args:
            paths: Iterable of file paths.
            save:  Save the playlist afterwards (False while loading at start-up).
        """
        self.library.add(paths)
        if save:
            self.save_state()

    def add_folder(self, folder):
        """Add the audio files directly inside a folder, sorted by name.

        Args:
            folder: Folder path; sub-folders are not searched.
        """
        self.add_files(audio_files_in(folder))

    def remove(self, row: int):
        """Remove one song (移除本曲) and save.

        Args:
            row: Playlist row; out-of-range values are ignored. Removing the playing
                 song stops playback.
        """
        if not 0 <= row < len(self.library):
            return
        playing = row == self.library.current_index
        if playing:
            self.playback.unload()
        self.library.remove(row)
        if playing:
            self._clear_song()
        self.save_state()

    def clear(self):
        """Stop playback, remove every song (移除所有) and save."""
        self.playback.unload()
        self.library.clear()
        self._clear_song()
        self.save_state()

    def open_and_play(self, path: str):
        """Add a song (if new) and play it at once (command line, "Open with", a second
        launch).

        Args:
            path: Song path; empty strings and non-existent files are ignored.
        """
        if not path or not Path(path).is_file():
            return
        self.add_files([path])
        self.play_index(self.library.index_of(path))

    # ------------------------------------------------------------ playback
    def play_index(self, row: int) -> bool:
        """Load and play the song in a playlist row.

        Args:
            row: Playlist row.

        Returns:
            True if playback was started. False if the row is out of range or the file
            is missing (the row is then marked 失效 and nothing changes).
        """
        if not 0 <= row < len(self.library):
            return False
        path = self.library.files[row]
        if not Path(path).is_file():
            self.library.mark_invalid(row)
            return False
        self._pending_seek = None
        self.library.mark_invalid(row, False)
        self.library.set_current(row)
        self.playback.load(path)
        # title/artist/album: stored ones (no file access), else via mutagen
        self._file_tags = self.search_index.tags_for(path) or read_tags(path)
        self.lyrics.load_song(path)
        self.song_started.emit(row, path)
        return True

    def play_path(self, path: str, position_ms: int | None = None) -> bool:
        """Play a song of the playlist chosen by path (a search result).

        The song becomes the current playlist row, exactly as if its row had been
        double-clicked, so previous / next / the automatic next song continue through
        the whole playlist from there.

        Args:
            path:        Song path; it must be in the playlist.
            position_ms: Start here instead of at the beginning (a lyric line). If the
                         song is already loaded it just jumps there (and plays).

        Returns:
            True if the song is playing. False if the path isn't in the playlist or the
            file is missing (then the row is marked 失效 and nothing changes).
        """
        row = self.library.index_of(path)
        if row < 0:
            return False
        if (position_ms is not None and row == self.library.current_index
                and self.playback.has_source() and Path(path).is_file()):
            self.seek(position_ms, resume=True)
            return True
        if not self.play_index(row):
            return False
        if position_ms is not None:
            self._pending_seek = position_ms     # applied once the song has loaded
        return True

    def _apply_pending_seek(self):
        """The new song has loaded: jump to the position ``play_path`` asked for (a seek
        before this point is lost when loading completes)."""
        if self._pending_seek is not None:
            position, self._pending_seek = self._pending_seek, None
            self.playback.seek(position)

    def search(self, query: str) -> SearchResults:
        """Search the playlist (see ``SearchIndex.search``); playback is not affected.

        Args:
            query: Text typed in the search box.

        Returns:
            ``SearchResults`` with matching songs and lyric lines, by path.
        """
        return self.search_index.search(query)

    def _play_from(self, choose_row):
        """Play the first playable song chosen by ``choose_row``, skipping missing files.

        Args:
            choose_row: Function ``(current_row) -> next_row or None``. It is called
                      repeatedly from the last candidate until a song plays, it returns
                      None, or a row repeats (so a list of only missing files can't
                      loop forever).
        """
        tried = set()
        row = choose_row(self.library.current_index)
        while row is not None and row not in tried:
            tried.add(row)
            if self.play_index(row):
                return
            row = choose_row(row)

    def next(self):
        """Next: play the next song (a random one in 随机播放), wrapping around."""
        self._play_from(lambda current_row: next_index(current_row, len(self.library), self.play_mode, auto=False))

    def previous(self):
        """Previous: play the previous song (random in 随机播放), wrapping around. With
        nothing played yet it starts the last song."""
        self._play_from(lambda current_row: previous_index(max(current_row, 0), len(self.library), self.play_mode))

    def play(self):
        """Play: resume if paused; replay the loaded song if stopped; otherwise start the
        first playable song. Does nothing with an empty playlist."""
        if self.playback.is_paused():
            self.playback.play()
        elif self.playback.is_stopped():
            if self.library.current_index >= 0 and self.playback.has_source():
                self.playback.play()
            elif len(self.library):
                self._play_from(lambda current_row: next_index(current_row, len(self.library), PlayMode.LIST_LOOP, False))

    def pause(self):
        """Pause with a short fade-out (ignored if not playing or already fading)."""
        self.playback.pause_with_fade()

    def toggle(self):
        """Pause if playing, otherwise play."""
        if self.is_playing():
            self.pause()
        else:
            self.play()

    def is_playing(self) -> bool:
        """Returns: True if audio is playing right now."""
        return self.playback.is_playing()

    def seek(self, position_ms: int, resume: bool = False):
        """Jump to a position.

        Args:
            position_ms: Position in ms.
            resume:      Also start playing if not playing (the progress bar does this).
        """
        self.playback.seek(position_ms)
        if resume and not self.is_playing():
            self.play()

    def unload(self):
        """Stop playback and release the song (the playlist is kept)."""
        self.playback.unload()

    # ------------------------------------------------------------ settings
    def set_mode(self, mode: PlayMode):
        """Change the play mode, announce it and save.

        Args:
            mode: A ``PlayMode`` or its int value 0-3.
        """
        self.play_mode = PlayMode(mode)
        self.mode_changed.emit(int(self.play_mode))
        self.save_state()

    def set_volume(self, value: int):
        """Set the volume 0-100 (emits ``volume_changed`` if it changed)."""
        self.playback.set_volume(value)

    def volume(self) -> int:
        """Returns: the volume, 0-100."""
        return self.playback.volume()

    def save_state(self):
        """Save playlist, volume and play mode in the database. Does nothing until
        start-up has finished, so loading never overwrites what was saved; a failed
        write is ignored (the player keeps running)."""
        if self._ready:
            try:
                self.database.save_state(self.library.files, self.volume(), int(self.play_mode))
            except Exception:
                pass

    def shutdown(self):
        """Save and stop (called when the main window closes)."""
        self.save_state()
        self.search_index.stop()
        self.unload()

    def _on_missing(self, paths: list):
        """The background check didn't find these songs: mark them 失效."""
        rows = {path: row for row, path in enumerate(self.library.files)}
        for path in paths:
            row = rows.get(path)
            if row is not None and not self.library.is_invalid(row):
                self.library.mark_invalid(row)

    # ------------------------------------------------------------ media events
    def _clear_song(self):
        """No current song: forget its tags and lyrics, tell the windows."""
        self._file_tags = Tags()
        self.lyrics.clear()
        self.song_cleared.emit()

    def _on_ended(self):
        """The song finished: the play mode chooses what's next (单曲循环 restarts it)."""
        if self.play_mode == PlayMode.SINGLE_LOOP:
            self.playback.restart()
        else:
            self._play_from(lambda current_row: next_index(current_row, len(self.library), self.play_mode, auto=True))

    def _on_metadata(self):
        """The song's tags were read: build its ``SongInfo`` and pass the tags on to the
        lyric service. Ignored when no song is selected.

        The texts come from mutagen (``read_tags``, read when the song was loaded),
        which repairs old Chinese/Japanese tags that Qt shows garbled; Qt's own values
        are only used for files mutagen can't read. The embedded cover is used only if
        there is no ``song.jpg``."""
        path = self.library.current_path()
        if path is None:
            return
        metadata = self.playback.metadata()
        tags = self._file_tags
        title_tag = tags.title or metadata.stringValue(QMediaMetaData.Key.Title)
        title = title_tag or Path(path).stem
        artist = (tags.artist or metadata.stringValue(QMediaMetaData.Key.ContributingArtist)
                  or metadata.stringValue(QMediaMetaData.Key.AlbumArtist) or UNKNOWN_ARTIST)
        album = tags.album or metadata.stringValue(QMediaMetaData.Key.AlbumTitle) or UNKNOWN_ALBUM
        cover = None
        if cover_file_for(path) is None:
            for key in (QMediaMetaData.Key.CoverArtImage, QMediaMetaData.Key.ThumbnailImage):
                image = metadata.value(key)
                if image is not None and hasattr(image, "isNull") and not image.isNull():
                    cover = image
                    break
        self.song_info_changed.emit(SongInfo(path, title, artist, album, cover))
        self.lyrics.set_tags(title_tag, artist, title)
