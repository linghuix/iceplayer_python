"""Tests for the module boundaries described in docs/design-docs/architecture.md.

What is tested
--------------
* The business layer (``iceplayer/core``) never imports the interface: no
  ``PySide6.QtWidgets`` and no ``iceplayer.ui``. Business code may only talk to the
  windows through Qt signals.
* Each window module is independent of the main window (the mini window used to call
  the main window directly).
* Every package module still imports cleanly.

How it is tested
----------------
Each source file is parsed with ``ast`` (nothing is executed) and its ``import`` /
``from ... import`` statements are checked, including relative ones (``from ..ui``).

How to run
----------
    python -m pytest tests/test_architecture.py -v
"""
import ast
import importlib

import pytest

from conftest import ROOT

PKG = ROOT / "iceplayer"
CORE = sorted((PKG / "core").glob("*.py"))
UI = sorted((PKG / "ui").glob("*.py"))


def imported_modules(path):
    """All modules a source file imports, as absolute dotted names.

    Args:
        path: A ``.py`` file inside the ``iceplayer`` package.

    Returns:
        Set of names, e.g. ``{"PySide6.QtCore", "iceplayer.core.playlist"}``; relative
        imports are resolved against the file's package.
    """
    package = ".".join(path.relative_to(ROOT).with_suffix("").parts[:-1])
    names = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package.split(".")
                base = base[:len(base) - node.level + 1]
                module = ".".join(base + ([node.module] if node.module else []))
            else:
                module = node.module
            names.add(module)
            names.update(f"{module}.{alias.name}" for alias in node.names)
    return names


def test_core_and_ui_modules_exist():
    """The refactor's layout: services in core/, one module per window in ui/."""
    assert {p.stem for p in CORE} >= {"controller", "library", "playback", "lyric_service",
                                     "lrc", "lrclib", "playlist", "tags"}
    assert {p.stem for p in UI} >= {"main_window", "mini_window", "about_dialog",
                                   "lyric_window", "widgets"}


@pytest.mark.parametrize("path", CORE, ids=lambda p: p.name)
def test_core_never_imports_the_interface(path):
    """Input: a business-layer module. Expected: no QtWidgets and no iceplayer.ui import."""
    bad = {m for m in imported_modules(path)
           if m.startswith(("PySide6.QtWidgets", "iceplayer.ui"))}
    assert not bad, f"{path.name} imports interface modules: {sorted(bad)}"


@pytest.mark.parametrize("name", ["mini_window", "about_dialog", "lyric_window", "widgets"])
def test_side_windows_do_not_depend_on_the_main_window(name):
    """The mini window, About box, lyric bar and widgets don't import the main window."""
    mods = imported_modules(PKG / "ui" / f"{name}.py")
    assert "iceplayer.ui.main_window" not in mods


def test_mini_window_talks_only_to_the_controller(qapp, tmp_path):
    """The mini window is built from a controller alone, without any main window."""
    from iceplayer.core.controller import PlayerController
    from iceplayer.ui.mini_window import MiniWindow
    controller = PlayerController(tmp_path / "s.json")
    mini = MiniWindow(controller)
    controller.set_mode(3)
    assert mini.mode_group.checkedAction().data() == 3
    mini.close()


@pytest.mark.parametrize("module", [f"iceplayer.core.{p.stem}" for p in CORE if p.stem != "__init__"]
                         + [f"iceplayer.ui.{p.stem}" for p in UI if p.stem != "__init__"]
                         + ["iceplayer.app"])
def test_every_module_imports(qapp, module):
    """Every module of the package imports without errors."""
    importlib.import_module(module)
