"""Business layer: playback, song management, lyrics, tags.

Rule: nothing here imports ``PySide6.QtWidgets`` or ``iceplayer.ui``. Modules talk to
the interface only through Qt signals; the interface calls their public methods
(see ``docs/design-docs/architecture.md``). ``tests/test_architecture.py`` checks it.
"""
