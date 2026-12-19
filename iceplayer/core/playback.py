"""Audio playback: load a song, play, pause (with a smooth fade-out), stop, seek, volume.

``PlaybackController`` wraps Qt's ``QMediaPlayer`` + ``QAudioOutput``. It knows nothing
about playlists or windows: it plays whatever it is given and reports what happens
through Qt signals.
"""
import math

from PySide6.QtCore import QElapsedTimer, QObject, QTimer, QUrl, Signal
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer

FADE_DURATION_MS = 1000  # pause fade-out length
FADE_INTERVAL_MS = 10    # how often the fade lowers the volume
# The fade lowers the level evenly in decibels, from the current volume down to
# FADE_FLOOR_DB (practically inaudible), then goes silent. Ears hear loudness on a
# logarithmic (dB) scale, so this sounds like an even fade; lowering the gain
# (amplitude) evenly sounds like nothing happens for most of the fade and then a sudden
# drop at the end.
FADE_FLOOR_DB = -60.0


def gain_to_db(gain: float) -> float:
    """Audio output gain 0-1 -> level in dB (0 dB = full volume; silence = FADE_FLOOR_DB)."""
    return 20 * math.log10(gain) if gain > 10 ** (FADE_FLOOR_DB / 20) else FADE_FLOOR_DB


def db_to_gain(db: float) -> float:
    """Level in dB -> audio output gain 0-1."""
    return 10 ** (db / 20)


class PlaybackController(QObject):
    """Plays one song at a time.

    Signals:
        playing_changed(bool):  True when playback starts, False when it pauses/stops.
        position_changed(int):  playback position in ms (several times per second).
        duration_changed(int):  song length in ms once known (0 if unknown).
        loaded():               a new song finished loading; from now on a seek works (one
                                made earlier is lost when loading completes).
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
    loaded = Signal()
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
        self._fade_clock = QElapsedTimer()
        self._fade_start_db = 0.0
        # After a fade-out the output stays silent until playback resumes: Qt pauses in
        # its playback thread a moment later, and sound still buffered for the speakers
        # must not come out at full volume (that was the harsh click at the end).
        self._silent_while_paused = False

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
        """Fade out over ``FADE_DURATION_MS`` (~1 s), lowering the level evenly in dB, then
        pause and stay silent until playback resumes (the C++ version did this with
        Sleep()). Ignored if not playing or already fading."""
        if self.is_playing() and not self._fade_timer.isActive():
            self._fade_start_db = gain_to_db(self.audio.volume())
            self._fade_clock.start()
            self._fade_timer.start()

    def restart(self):
        """Play the loaded song again from the beginning (单曲循环)."""
        self._stop_fade()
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
        """Set the user volume (applied to the audio output at once, except while paused
        after a fade-out: then it is applied when playback resumes).

        Args:
            value: Volume 0-100 (clamped). Emits ``volume_changed`` if it changed.
        """
        value = max(0, min(100, int(value)))
        changed = value != self._volume
        self._volume = value
        if not self._silent_while_paused:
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
            status: ``QMediaPlayer.MediaStatus``; emits ``loaded`` at ``LoadedMedia``,
                    ``ended`` at ``EndOfMedia`` and ``invalid`` at ``InvalidMedia``.
        """
        if status == QMediaPlayer.LoadedMedia:
            self.loaded.emit()
        elif status == QMediaPlayer.EndOfMedia:
            self.ended.emit()
        elif status == QMediaPlayer.InvalidMedia:
            self.invalid.emit()

    def _fade_elapsed_ms(self) -> int:
        """Returns: milliseconds since the fade started (a method so tests can fake it)."""
        return self._fade_clock.elapsed()

    def _fade_step(self):
        """Fade timer callback (every 10 ms): set the level for the time elapsed, so it
        falls evenly in dB from the starting level to ``FADE_FLOOR_DB`` over ``FADE_DURATION_MS``
        (timer hiccups don't change the length). At the end: silence, then pause, and
        the output stays silent until playback resumes (``_stop_fade``)."""
        progress = self._fade_elapsed_ms() / FADE_DURATION_MS
        if progress >= 1.0:
            self._fade_timer.stop()
            self.audio.setVolume(0.0)
            self._silent_while_paused = True
            self.media.pause()
        else:
            level_db = self._fade_start_db + (FADE_FLOOR_DB - self._fade_start_db) * progress
            self.audio.setVolume(db_to_gain(level_db))

    def _stop_fade(self):
        """Cancel a running fade, end the silence after a fade-out, and set the audio
        back to the user volume. Called whenever playback (re)starts or stops."""
        self._fade_timer.stop()
        self._silent_while_paused = False
        self.audio.setVolume(self._volume / 100)
