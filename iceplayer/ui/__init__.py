"""Interface layer: one module per window, plus shared widgets.

Windows only display state and forward user actions to ``PlayerController``
(``iceplayer.core.controller``); they react to its Qt signals and keep no playback,
playlist or lyric state of their own.
"""
