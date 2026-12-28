# VeloPlay

[![Version](https://img.shields.io/badge/version-1.1.0-0078D4)](https://github.com/mohamed-hamdy83/VeloPlay/releases/latest)
![Platform](https://img.shields.io/badge/platform-Windows%2011-0078D4)
![License](https://img.shields.io/badge/license-MIT-2ECC71)
![Stack](https://img.shields.io/badge/stack-Python%20%7C%20PySide6%20%7C%20libmpv%20%7C%20FFmpeg%20%7C%20SQLite-1C2026)

VeloPlay is a fast, modern, folder-centric desktop video player and local media library for Windows 11. Built with Python, PySide6, libmpv, FFmpeg, and SQLite, it combines zero-clutter library browsing, hardware-accelerated playback, unified Picture-in-Picture, and deep customization in a native dark UI.

## Screenshots

| Library View | Folder Detail View |
| :---: | :---: |
| ![Library View](docs/screenshots/library.png) | ![Folder Detail View](docs/screenshots/folder.png) |
| **Player View** | **Audio Equalizer** |
| ![Player View](docs/screenshots/player.png) | ![Audio Equalizer](docs/screenshots/player-eq.png) |
| **Picture Adjustments & Night Mode** | **Real-Time Playback Stats** |
| ![Picture Adjustments & Night Mode](docs/screenshots/pic-adjust.png) | ![Real-Time Playback Stats](docs/screenshots/stats.png) |
| **AMOLED Black & List View** | **Unified Picture-in-Picture** |
| ![AMOLED Black & List View](docs/screenshots/theme-amoled.png) | ![Unified Picture-in-Picture](docs/screenshots/pip.png) |
| **Library Watch Stats** | **Subtitles, Shortcuts, Portable & Updates** |
| ![Library Watch Stats](docs/screenshots/watch-stats.png) | ![Subtitles, Shortcuts, Portable & Updates](docs/screenshots/settings-bottom.png) |

## Features

### Library & Folder Management
- **Folder-centric browsing** backed by a local SQLite database with fast root-folder scanning and thumbnail caching.
- **Clean filename parsing** that turns release filenames into readable titles and structured metadata pills.
- **Single-card Continue Watching** shelf so resuming a series or movie stays uncluttered.
- **Organization tools:** pin favorite folders, toggle hidden folders, queue items in **Watch Later**, and open local files or folders via drag-and-drop.
- **Watch stats modal** summarizing local playback progress and activity.
- **Grid / List views** with live search and sorting, plus decluttered `⋮` overflow menus across the Home, Folder, and Player toolbars.

### Multi-Selection & Batch Actions
- **Familiar selection controls:** `Ctrl+Click`, `Shift+Click`, `Ctrl+A` (guarded while typing in search boxes), `Esc` to clear, and a dedicated **Select Mode** toggle.
- **Batch video and folder actions** executed inside atomic SQLite transactions.
- **Safe Windows Recycle Bin deletion** (`send2trash`) with automatic active-player unload before removing a playing file.

### Playback & Audio/Video Controls
- **Hardware-accelerated playback** via libmpv with a live **Stats for Nerds** overlay (`I`).
- **Live remaining-time display** right beside the elapsed/total timestamp in the Player bottom bar (`MM:SS / MM:SS  (-MM:SS)` or `(-H:MM:SS)`), clamped to `-00:00` and cleanly hidden when duration is unknown or `<= 0`.
- **Embedded chapters:** top-bar **Chapters** menu, seekbar chapter ticks, and `PgUp` / `PgDown` navigation.
- **Chapter-only Skip Intro / Credits pill** (`Tab`) driven exclusively by embedded chapters with no fixed-second fallback duration.
- **Dedicated Picture Night Mode button** synced two-way with the **Picture Adjustments** popup.
- **MX Player-style cycling Aspect Ratio icon** rotating through `Fit to Screen`, `Stretch`, `Crop`, and `100%`, plus a full fixed-ratio submenu.
- **Independent audio DSP:** live multi-band `@velo_eq` equalizer kept separate from `@velo_norm` loudness normalization.
- **Power playback features:** **Hold Space** for temporary `2.0x` speed (tap for Play/Pause), scene **Bookmarks**, **Loop** modes, **A-B Repeat**, variable speed with pitch correction, primary & dual **Subtitles** (with styling, delay, and OpenSubtitles support), **Audio Track** switching inside the bottom `⋮` menu, **Auto-Next**, **Sleep Timer**, and **Screen Lock**.

### Unified Picture-in-Picture
- **Shared compact single-bar design** across both Auto In-App PiP (owned via `GWLP_HWNDPARENT`) and Manual always-on-top PiP.
- **Cursor-polling hover controls** for responsive play/pause, expand, and close actions without visual clutter (no timestamps inside the compact PiP bar).
- **DPI-aware 8-direction resizing** with aspect-ratio locking and remembered window size/position.

### Customization, Portability & Updates
- **Themes & accents:** **Dark Slate** and **AMOLED Black** base themes paired with 4 accent presets (Velo Blue / Cyan, Emerald, Violet, Amber), applied live.
- **Shortcut presets & remapping:** switch between **VLC (Default)**, **YouTube**, and **mpv** presets, click-to-rebind any action, and get live duplicate-key conflict warnings.
- **Portable Mode:** drop an empty `portable.flag` or `portable.txt` file beside `VeloPlay.exe` (or the project root when running from source) to store all settings, database, and cache under `./data/` instead of `%APPDATA%\VeloPlay` (the Portable ZIP ships with `portable.flag` already included).
- **Watch-history backup:** export and import watch progress, delays, folder preferences, bookmarks, and Watch Later queue as JSON.
- **Velopack in-app updates:** performs a background check once per launch on startup (toggleable) plus manual **Check for Updates** in Settings, shows a download progress dialog, and saves playback progress, volume, EQ, and video adjustments before restarting to apply. Subsequent releases deliver compact delta updates, while Portable Mode, dev builds, and offline or error cases gracefully fall back to a notify-and-link dialog pointing to GitHub Releases.

## Shortcut Presets

> **Always active:** **Hold Space** switches temporarily to `2.0x` speed (tap `Space` for Play/Pause). The chapter-only **Skip Intro / Credits** pill responds to `Tab`. All playback shortcuts are automatically disabled while typing in search bars or dialogs.

| Action | VLC (Default) | YouTube | mpv |
| --- | :---: | :---: | :---: |
| Toggle Fullscreen | `F` | `F` | `F` |
| Toggle Picture-in-Picture | `Alt+P` | `Alt+P` | `Alt+P` |
| Toggle Screen Lock | — | — | — |
| Play / Pause (alt key; Space tap/hold stays active) | — | `K` | `P` |
| Seek Backward (Short) | `Left` | `J` | `Left` |
| Seek Forward (Short) | `Right` | `L` | `Right` |
| Seek Backward (Fine) | `Shift+Left` | `Left` | `Shift+Left` |
| Seek Forward (Fine) | `Shift+Right` | `Right` | `Shift+Right` |
| Seek Backward (Long) | `Ctrl+Left` | `Ctrl+Left` | `Down` |
| Seek Forward (Long) | `Ctrl+Right` | `Ctrl+Right` | `Up` |
| Previous Chapter | `PgUp` | `PgUp` | `PgUp` |
| Next Chapter | `PgDown` | `PgDown` | `PgDown` |
| Previous Video in Playlist | `P` | `Shift+P` | `<` |
| Next Video in Playlist | `N` | `Shift+N` | `>` |
| Volume Up | `Up` | `Up` | `0` |
| Volume Down | `Down` | `Down` | `9` |
| Mute / Unmute | `M` | `M` | `M` |
| Toggle Picture Night Mode | — | — | — |
| Cycle Aspect Ratio | `A` | `A` | `A` |
| Cycle Crop Mode | `C` | — | `C` |
| Decrease Speed | `[` | `Shift+,` | `[` |
| Increase Speed | `]` | `Shift+.` | `]` |
| Reset Speed (1.0x) | `=` | `0` | `Backspace` |
| Cycle Audio Track | `B` | `B` | `#` |
| Cycle Primary Subtitles | `V` | `C` | `J` |
| Cycle Secondary Subtitles | `Shift+V` | `Shift+C` | `Shift+J` |
| Subtitle Delay -50 ms | `G` | `G` | `Z` |
| Subtitle Delay +50 ms | `H` | `H` | `X` |
| Audio Delay -50 ms | `J` | — | `Ctrl+-` |
| Audio Delay +50 ms | `K` | — | `Ctrl+=` |
| Add Scene Bookmark | `Ctrl+B` | `Ctrl+B` | `Ctrl+B` |
| Toggle Stats for Nerds HUD | `I` | `I` | `I` |
| Next Frame | `E` | `.` | `.` |
| Cycle Loop Mode | `L` | `Shift+L` | `L` |
| A-B Repeat | `Shift+L` | — | `Shift+L` |

## Supported Media Formats

- **Video:** `.mp4`, `.mkv`, `.avi`, `.mov`, `.wmv`, `.flv`, `.webm`, `.m4v`, `.mpg`, `.mpeg`, `.ts`, `.m2ts`, `.vob`, `.ogv`, `.3gp`, `.rmvb`, `.asf`
- **Subtitles:** `.srt`, `.ass`, `.ssa`, `.vtt`, `.sub`

## Installation

Prebuilt 64-bit Windows 11 releases are published on [GitHub Releases](https://github.com/mohamed-hamdy83/VeloPlay/releases/latest):

- **Installer:** `VeloPlay-win-Setup.exe` — Windows installer with automatic in-app updates (installs to `%LOCALAPPDATA%\VeloPlay`; user data stays in `%APPDATA%\VeloPlay`).
  - *Upgrading from v1.0.0 (Inno Setup):* uninstall v1.0.0 via **Settings → Apps → Installed apps** first; your library and settings in `%APPDATA%\VeloPlay` are preserved.
  - *SmartScreen notice:* because the installer is unsigned, Windows SmartScreen may prompt you to click **More info → Run anyway**.
- **Portable ZIP:** `VeloPlay-1.1.0-Portable-win64.zip` — extract anywhere; ships pre-configured with an empty `portable.flag` so all data stays in `./data/`, and uses notify-and-link updates instead of overwriting the portable folder.

## Running From Source

### Prerequisites
- Windows 11 (64-bit)
- Python 3.11+ with a virtual environment at `.venv/` and dependencies from `requirements.txt` (`PySide6`, `python-mpv`, `send2trash`, `requests`, `velopack==1.2.161`, `winrt-Windows.Media`, `winrt-Windows.Media.Playback`)
- Local native binaries placed in `./bin/` (gitignored):
  - `bin/libmpv-2.dll`
  - `bin/ffmpeg.exe`
  - `bin/ffprobe.exe`
- **Packaging only:** .NET 8 SDK or later and Velopack `vpk` CLI `1.2.161` (`dotnet tool install --global vpk --version 1.2.161`) to produce Windows releases with `build.py`; add `--download-previous` on subsequent releases to download the prior GitHub release and generate compact delta `.nupkg` packages.
- **Dev & packaging tools (not in `requirements.txt`):** install `pytest` to run the test suite and `pyinstaller` to build executables via `build.py`.

### Commands (PowerShell)

```powershell
# Clone and set up virtual environment
git clone https://github.com/mohamed-hamdy83/VeloPlay.git
Set-Location VeloPlay
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt

# Launch VeloPlay
.\.venv\Scripts\python.exe main.py

# Run test suite (requires pytest installed in .venv)
.\.venv\Scripts\pytest.exe -q --tb=short -p no:faulthandler tests/

# Build packaged executable, Portable ZIP, and Velopack installer (requires pyinstaller, .NET 8+, and vpk)
.\.venv\Scripts\python.exe build.py

# Subsequent releases: also download previous release for delta .nupkg generation
.\.venv\Scripts\python.exe build.py --download-previous
```

## Project Structure

```text
VeloPlay/
├── assets/                   # App icons (icon.ico, icon.png, icon.jpeg)
├── bin/                      # Untracked local binaries (libmpv-2.dll, ffmpeg.exe, ffprobe.exe)
├── docs/
│   └── screenshots/          # README screenshots (12 files: 11 UI PNGs + app icon; 10 displayed)
├── installer/                # Legacy Inno Setup script (VeloPlay.iss)
├── src/
│   ├── config.py             # App constants, media extensions, paths, DLL registration
│   ├── theme.py              # Dark Slate / AMOLED Black themes & accent QSS generator
│   ├── update_checker.py     # Velopack updater with GitHub Releases fallback
│   ├── win32_utils.py        # Windows titlebar, z-order & HWND helpers
│   ├── database/
│   │   ├── db.py             # SQLite schema, migrations & atomic library operations
│   │   └── backup.py         # Watch-history JSON export/import
│   ├── library/
│   │   ├── models.py         # Library dataclasses & filename parser
│   │   └── scanner.py        # Folder scanner & metadata/thumbnail helpers
│   ├── player/
│   │   ├── adjustments.py    # Video adjustments, @velo_eq & @velo_norm helpers
│   │   ├── controls.py       # Seek/volume sliders, hover previews & vector icons
│   │   ├── intro_detector.py # Chapter-based intro/credits skip window parsing
│   │   ├── mpv_widget.py     # Embedded libmpv surface, controller & time formatters
│   │   ├── pip_window.py     # Unified PiP window, resizing & hit-test logic
│   │   ├── player_view.py    # Player view, floating OSD bars & overflow menus
│   │   ├── popups.py         # Video adjustments, EQ & sleep timer popups
│   │   ├── shortcuts.py      # Shortcut presets, remapping dialog & conflict detection
│   │   ├── smtc.py           # Windows SMTC / media key integration
│   │   ├── stats_overlay.py  # Stats for Nerds & floating OSD pills
│   │   └── subtitles.py      # Subtitle styling & language helpers
│   ├── services/
│   │   ├── opensubtitles.py  # OpenSubtitles integration
│   │   └── single_instance.py # Single-instance launcher guard
│   └── ui/
│       ├── dialogs.py        # Queue, stats & root-folder dialogs
│       ├── folder_detail_view.py
│       ├── library_cards.py
│       ├── library_view.py
│       ├── main_window.py
│       ├── selection.py      # Multi-selection state & batch action bar
│       └── subtitle_dialogs.py
├── tests/                    # Automated pytest suite
├── build.py                  # Packaging script
├── main.py                   # Application entry point
├── requirements.txt
├── LICENSE
├── README.md
├── SPEC.md
├── THIRD_PARTY_NOTICES.txt
└── VeloPlay.spec
```

## Third-Party Licenses & Credits

- **[PySide6 (Qt for Python)](https://doc.qt.io/qtforpython-6/)** — LGPLv3 / GPLv3 (see Qt licensing for distribution options).
- **[Velopack (`1.2.161`)](https://velopack.io/)** — MIT License.
- **[mpv / libmpv](https://mpv.io/)** (`bin/libmpv-2.dll`, version `v0.42.0-269-gafd386480`, loaded via [`python-mpv`](https://github.com/jaseg/python-mpv)) — No separate license or README file accompanies the bundled `bin/libmpv-2.dll` binary; depending on its compile configuration (GPLv2+/GPLv3+ or LGPLv2.1+), redistribution carries the corresponding license and source-offer obligations.
- **[FFmpeg / ffprobe](https://ffmpeg.org/)** (`bin/ffmpeg.exe`, `bin/ffprobe.exe`) — The bundled build (`9.1-essentials_build-www.gyan.dev`) is configured with `--enable-gpl --enable-version3` (no `--enable-nonfree`), which places it under the **GNU General Public License v3.0 or later (GPLv3+)**.

> Note: Because the bundled FFmpeg/ffprobe build is GPLv3+ (and prebuilt `libmpv-2.dll` builds are commonly GPL-licensed), redistributing those binaries together with VeloPlay carries GPL notice and source-offer obligations even though VeloPlay's own source code is MIT-licensed. See [THIRD_PARTY_NOTICES.txt](THIRD_PARTY_NOTICES.txt) for full component notices and licensing details.

## License

VeloPlay's source code is licensed under the [MIT License](LICENSE).
