# IcePlayer — notes for developers

How to run IcePlayer from source, how it is built, tested and released.
For what the player does, see the [README](README.md).

## Run from source

```bash
pip install -r requirements.txt
python run.py                       # or: python -m iceplayer
python run.py "D:/Music/song.mp3"   # open and play a song
```

> **Use PySide6 6.10.2** (pinned in `requirements.txt`; the `qtapp` conda env has it).
> - **Not 6.8.x:** it can't play MP3s that have both an embedded cover and a LAME header (most store/iTunes files): the song "plays" at 0:00 with no sound.
> - **Not 6.12 on Miniconda base:** it fails with *"DLL load failed while importing QtCore"* because that Python's MSVC runtime is too old.

## How it works

```text
            ┌────────────── iceplayer/ui ──────────────┐
            │ main window · mini window · lyric bar ·  │   display + forwarding only
            │ about box · search box & results page    │
            └───────▲───────────────────────┬──────────┘
          Qt signals│                       │ method calls
            ┌───────┴──── iceplayer/core ───▼──────────┐
            │            PlayerController              │   the one entry point
            │  SongLibrary · PlaybackController ·      │
            │  LyricService · SearchIndex              │
            └───────┬───────────────────────┬──────────┘
                    │                       │
              IceList.db (SQLite)      music files, .lrc, lrclib.net
```

At start-up:

1. **Open the database** `IceList.db` and show the saved playlist, volume and play mode at once (on the very first start an old `IceList.json` is imported and kept as a backup).
2. **Fill the search index** with every song's stored tags and lyrics, so searching works immediately, without touching the music files.
3. **Check in the background**: one folder listing per folder (one request, however many songs) gives every file's size and modification time.
   - songs not in the listing are marked **失效**;
   - only new or changed songs have their tags read again;
   - new, changed or deleted `.lrc` files update the lyrics;
   - the results are saved back to the database.
4. **When a song starts**, its title, artist and album come from the database; the audio, the `.lrc` for the lyric bar and the cover are read from the song's folder.

| File in the database folder | Where |
|---|---|
| `IceList.db` | next to `run.py` or the portable exe; `%LOCALAPPDATA%\IcePlayer\` when installed (survives updates and uninstalling) |
| `IceList.db.broken` | a damaged database, set aside (a new one is started) |

More detail: [`docs/design-docs/architecture.md`](docs/design-docs/architecture.md).

## Repository structure

```text
run.py                    launcher
iceplayer/
├── app.py                start-up: controller, then main window; single instance
├── core/                 business layer (no widgets; talks to windows through signals)
│   ├── controller.py     PlayerController: the one entry point the windows call
│   ├── library.py        SongLibrary: playlist, current song, 失效 marks
│   ├── playback.py       PlaybackController: QMediaPlayer, fade-out pause, seek, volume
│   ├── lyric_service.py  LyricService: local lyrics, online search, lyric bar text
│   ├── search.py         SearchIndex: song tags/lyrics, background check, searching
│   ├── database.py       SongDatabase: the local SQLite file
│   ├── lrc.py            LRC parsing, reading and writing
│   ├── lrclib.py         lrclib.net search
│   ├── tags.py           title/artist/album via mutagen, repairs old GBK/Shift-JIS tags
│   ├── playlist.py       play-mode logic, reading the old IceList.json
│   └── update_check.py   latest GitHub release (About box)
├── ui/                   interface layer: one module per window
│   ├── main_window.py    main window
│   ├── mini_window.py    mini window
│   ├── lyric_window.py   desktop lyric bar
│   ├── about_dialog.py   about box
│   ├── search_page.py    search box next to the logo + results page
│   └── widgets.py        hover buttons, scrolling label, seek slider, volume button
└── resources/            skin images (from the original IcePlayer)
tests/                    599 tests (see below)
build.py                  build, test and smoke-test the exe (PyInstaller)
msi.py                    turn dist/IcePlayer into the .msi installer
IcePlayer.spec            PyInstaller recipe: folder version (used by the MSI)
IcePlayer-onefile.spec    PyInstaller recipe: single-file portable exe
.github/workflows/release.yml   build and publish a GitHub Release on tag push
docs/                     screenshot (make_screenshot.py) and architecture notes
```

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest                            # 599 tests, about 110 s
python -m pytest tests/test_lyrics.py -v    # one file, verbose
```

Qt runs on the `offscreen` platform, so no windows appear. The tests play short generated WAV files, so an audio output device is needed. They never touch your real playlist (`IceList.db` / `IceList.json`) and never talk to a player you have open.

| File | Covers |
|---|---|
| `test_lyrics.py` | LRC encoding detection, time tags, lyric lookup, desktop lyric window, online lyric search (title/artist, choosing a result, saving .lrc) |
| `test_playlist.py` | audio file types, next/previous in every play mode, reading the old IceList.json |
| `test_database.py` | the local database: playlist and settings, song tags and lyrics, damaged file set aside, unwritable folder, two threads |
| `test_widgets.py` | every skin image, hover buttons, scrolling title, volume popup, window dragging |
| `test_player.py` | playlist editing, dialogs, menus, play/pause/fade, next/prev, end of song per mode, progress slider, real-world MP3s (ID3, garbled GBK tags, embedded cover, LAME header), lyrics, online lyrics, covers, drag & drop, saving on close |
| `test_tags.py` | GBK / Shift-JIS / UTF-8 tags marked Latin-1, real Latin-1 names untouched, Big5 fallback, several artists, files without tags |
| `test_core.py` | the business layer without windows: SongLibrary, PlaybackController, LyricService, PlayerController (database, importing IceList.json, start-up never waits for music files), update check |
| `test_search.py` | matching, the search index and background check, `play_path`, the box lining up with the logo at 100/125/150 % scaling, the results page |
| `test_architecture.py` | module boundaries: `core/` never imports the interface; side windows don't depend on the main window |
| `test_mini.py` | about box, mini window buttons and menu, syncing with the main window |
| `test_app.py` | single-instance handoff, where the playlist is saved, the real `run.py` / `python -m iceplayer` |
| `test_build.py` | MSI contents, shortcuts, upgrade rules, every wizard dialog and button; `build.py` helpers; the release workflow |

## Build & release

```bash
pip install -r requirements-dev.txt     # PyInstaller + pytest (once)
python build.py                         # check, test, build, smoke-test (~1.5 min)
python build.py --onefile               # ...and dist/IcePlayer-<version>-portable.exe
python build.py --msi                   # ...and the installer dist/IcePlayer-<version>.msi
python build.py --zip                   # ...and zip the folder version (rarely needed)
python build.py --skip-tests --no-clean # quick rebuild
```

| Output | Size | Notes |
|---|---|---|
| `dist/IcePlayer/IcePlayer.exe` | ~130 MB folder | needs the `_internal` folder next to it; this is what the MSI installs |
| `dist/IcePlayer-<version>.msi` | ~50 MB | made by `msi.py` with Python's built-in `msilib` (Python ≤ 3.12, i.e. the `qtapp` env) |
| `dist/IcePlayer-<version>-portable.exe` | ~52 MB | one file; unpacks itself to `%TEMP%\_MEI…` at each start |

`build.py` stops (exit code 1) if PySide6 is older than 6.9, PyInstaller is missing, a test fails, a foreign `icuuc.dll` got bundled, or a built exe doesn't start. PyInstaller runs with a clean PATH, so the result is the same from PowerShell, Git Bash or VS Code. The self-check starts each exe off-screen with a short test song and waits until it is saved in the playlist, then prints the start-up time. In VS Code, **Ctrl+Shift+B** builds; **Terminal → Run Task… → "Build: installer (.msi)"** makes the MSI. Builds from uncommitted changes get `-dirty` in the file name.

<details>
<summary><b>The MSI installer</b></summary>

Double-clicking it opens a setup wizard: **Welcome** → **install folder** (defaults to the folder IcePlayer is already installed in, else `C:\Program Files\IcePlayer`) → **Install** → **Setup is complete** with a ticked **Launch IcePlayer now** box. Cancel asks "Are you sure?" and changes nothing; opening the MSI again offers **Repair** or **Remove**.

It installs for all users (one admin prompt), adds Start-menu and desktop shortcuts, appears in **Settings → Apps**, replaces an older version and refuses to install over a newer one. It records its folder in `HKLM\Software\IcePlayer\InstallDir` (removed on uninstall) so the next update offers the same folder; versions up to 2.2.1 didn't, so updating one installed elsewhere needs the folder chosen once.

The version comes from `__version__` in `iceplayer/__init__.py` (now 2.2.2). **Raise it for every installer you hand out**, otherwise Windows can't tell the new MSI is an upgrade.

Silent install / uninstall (admin terminal):

```bash
msiexec /i dist\IcePlayer-2.2.2.msi /qn
msiexec /x dist\IcePlayer-2.2.2.msi /qn
```

</details>

<details>
<summary><b>The portable exe</b></summary>

Everything (Python, Qt, skin images) is packed inside. At each start it unpacks itself into a `_MEI…` folder in `%TEMP%` (~130 MB) and runs from there; closing IcePlayer deletes it again. So it **starts a few seconds slower** (about 5–7 s here, against 1–5 s for the folder version). If it is force-killed, the `_MEI…` folder stays behind and can be deleted by hand. Self-unpacking exes are flagged by antivirus programs more often. The playlist is saved as `IceList.db` next to the exe; delete both to remove it. (`--zip` still packs the folder version as `IcePlayer-<version>-portable.zip`.)

</details>

### Publishing a release

`.github/workflows/release.yml` builds and publishes automatically. For version 2.2.2:

1. Set `__version__ = "2.2.2"` in `iceplayer/__init__.py`, run `python -m pytest` locally (GitHub's build machines have no sound card, so the audio tests only run on your PC), and commit.
2. Push the commit and a matching tag:

   ```bash
   git push origin master
   ```
   ```bash
   git tag -a v2.2.2 -m "IcePlayer 2.2.2: <what changed>"
   ```
   ```bash
   git push origin v2.2.2
   ```

3. GitHub Actions then, on Windows: checks that the tag matches `__version__`, runs the tests that need no sound card, runs `python build.py --skip-tests --onefile --msi`, and creates the Release **v2.2.2** (notes from the tag message) with the MSI and portable exe attached (replacing them if the release exists).

**Actions → Release → Run workflow** (enter a tag) re-runs it by hand, but only for tags whose commit already contains this workflow and the current `build.py`. For `v2.1.2`, which is older, attach `dist/IcePlayer-2.1.2.msi` by hand on its Release page.
