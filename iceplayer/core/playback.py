"""Audio playback: load a song, play, pause (with a short fade-out), stop, seek, volume.

``PlaybackController`` wraps Qt's ``QMediaPlayer`` + ``QAudioOutput``. It knows nothing
about playlists or windows: it plays whatever it is given and reports what happens
through Qt signals.
"""
from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer

FADE_STEP = 0.01        # volume drop per 10 ms tick when pausing (~1 s from full volume)
FADE_INTERVAL_MS = 10


class PlaybackController(QObject):
    """Plays one song at a time.

    Signals:
        playing_changed(bool):  True when playback starts, False when it pauses/stops.
        position_changed(int):  playback position in ms (several times per second).
        duration_changed(int):  song length in ms once known (0 if unknown).
        ended():                the song played to its end.
        invalid():              the file couldn't be decoded (not really audio).
        error():                Qt reported a playback error.
        metadata_changed():     the song's tags were read (see ``metadata()``).
        volume_changed(int):    the user volume 0-100 changed.

    Attributes:
        media / audio: the underlying ``QMediaPlayer`` and ``QAudioOutput``.
    """

    playing_changed = Signal(bool)
    position_changed = Signal(int)
    duration_changed = Signal(int)
    ended = Signal()
    invalid = Signal()
    error = Signal()
    metadata_changed = Signal()
    volume_changed = Signal(int)

    def __init__(self, parent=None):
        """Create the media player, the audio output and the fade timer.

        Args:
            parent: Owning QObject (normally the ``PlayerController``).
        """
        super().__init__(parent)
        self._volume = 100
        self.audio = QAudioOutput(self)
        self.media = QMediaPlayer(self)
        self.media.setAudioOutput(self.audio)
        # Qt sends these as 64-bit numbers; forward them as plain ints.
        self.media.positionChanged.connect(lambda milliseconds: self.position_changed.emit(int(milliseconds)))
        self.media.durationChanged.connect(lambda milliseconds: self.duration_changed.emit(int(milliseconds)))
        self.media.playbackStateChanged.connect(
            lambda state: self.playing_changed.emit(state == QMediaPlayer.PlayingState))
        self.media.mediaStatusChanged.connect(self._on_media_status)
        self.media.metaDataChanged.connect(self.metadata_changed)
        self.media.errorOccurred.connect(lambda *_: self.error.emit())
        self._fade_timer = QTimer(self, interval=FADE_INTERVAL_MS)
        self._fade_timer.timeout.connect(self._fade_step)

    # ------------------------------------------------------------ control
    def load(self, path: str):
        """Load a song and start playing it.

        Args:
            path: Song file path (callers check it exists).
        """
        self._stop_fade()
        self.media.setSource(QUrl.fromLocalFile(path))
        self.media.play()

    def play(self):
        """Resume / start playing the loaded song (cancels a running fade-out)."""
        self._stop_fade()
        self.media.play()

    def pause_with_fade(self):
        """Fade the volume out over ~1 s, then pause (the C++ version did this with
        Sleep()). Ignored if not playing or already fading."""
        if self.is_playing() and not self._fade_timer.isActive():
            self._fade_timer.start()

    def restart(self):
        """Play the loaded song again from the beginning (单曲循环)."""
        self.media.setPosition(0)
        self.media.play()

    def unload(self):
        """Stop playback and release the song.

        Unloads the source *before* stopping: with Qt 6.8's FFmpeg backend, calling
        stop() after seeking while paused blocks forever.
        """
        self._stop_fade()
        self.media.setSource(QUrl())
        self.media.stop()

    def seek(self, position_ms: int):
        """Jump to a position.

        Args:
            position_ms: Position in milliseconds.
        """
        self.media.setPosition(position_ms)

    def set_volume(self, value: int):
        """Set the user volume (also applied to the audio output at once).

        Args:
            value: Volume 0-100 (clamped). Emits ``volume_changed`` if it changed.
        """
        value = max(0, min(100, int(value)))
        changed = value != self._volume
        self._volume = value
        self.audio.setVolume(value / 100)
        if changed:
            self.volume_changed.emit(value)

    # ------------------------------------------------------------ state
    def volume(self) -> int:
        """Returns: the user volume, 0-100."""
        return self._volume

    def is_playing(self) -> bool:
        """Returns: True if audio is playing right now (not paused or stopped)."""
        return self.media.playbackState() == QMediaPlayer.PlayingState

    def is_paused(self) -> bool:
        """Returns: True if a song is loaded and paused."""
        return self.media.playbackState() == QMediaPlayer.PausedState

    def is_stopped(self) -> bool:
        """Returns: True if nothing is playing or paused."""
        return self.media.playbackState() == QMediaPlayer.StoppedState

    def has_source(self) -> bool:
        """Returns: True if a song is loaded."""
        return self.media.source().isValid()

    def position(self) -> int:
        """Returns: the playback position in ms."""
        return self.media.position()

    def duration(self) -> int:
        """Returns: the song length in ms (0 if unknown)."""
        return max(0, self.media.duration())

    def metadata(self):
        """Returns: Qt's ``QMediaMetaData`` of the loaded song."""
        return self.media.metaData()

    def is_fading(self) -> bool:
        """Returns: True while the pause fade-out is running."""
        return self._fade_timer.isActive()

    # ------------------------------------------------------------ internals
    def _on_media_status(self, status):
        """Qt callback: loading/ending status changed.

        Args:
            status: ``QMediaPlayer.MediaStatus``; emits ``ended`` at ``EndOfMedia`` and
                    ``invalid`` at ``InvalidMedia``.
        """
        if status == QMediaPlayer.EndOfMedia:
            self.ended.emit()
        elif status == QMediaPlayer.InvalidMedia:
            self.invalid.emit()

    def _fade_step(self):
        """Fade timer callback (every 10 ms): lower the volume a little; at zero, pause
        and restore the user's volume."""
        new_volume = self.audio.volume() - FADE_STEP
        if new_volume <= 0:
            self.media.pause()      # pause first, while silent ...
            self._stop_fade()       # ... then restore the user volume (no loud blip)
        else:
            self.audio.setVolume(new_volume)

    def _stop_fade(self):
        """Cancel a running fade and set the audio back to the user volume."""
        self._fade_timer.stop()
        self.audio.setVolume(self._volume / 100)
