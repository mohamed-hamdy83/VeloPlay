# VeloPlay — Technical Specification (Python + PySide6 + libmpv)

## 1. Overview & Architecture
- **Language & UI:** Python 3.12+ with PySide6 (Qt 6 Widgets + QSS).
- **Playback Engine:** `python-mpv` wrapping native `libmpv-2.dll` (in `./bin/`). Register `./bin` via `os.add_dll_directory()` and `os.environ["PATH"]` before importing `mpv`, handling `sys._MEIPASS` when frozen. Embed video via `mpv.MPV(wid=str(int(video_widget.winId())))`.
- **Player Overlay:** Render auto-hiding floating controls using a synchronized frameless translucent overlay `QWidget` (`Qt.Tool | Qt.FramelessWindowHint`) or clean toggleable dock bar so native `wid` HWNDs never clip or flicker over controls.
- **Database:** Built-in `sqlite3` at `%APPDATA%\VeloPlay\library.db`. Route all SQLite writes through the main thread via Qt signals to prevent `database is locked` errors.
- **Thumbnails & Metadata:** `ffprobe.exe` and `ffmpeg.exe` (in `./bin/` or `PATH`) running in `QThreadPool`, caching `.jpg` thumbnails in `%APPDATA%\VeloPlay\cache\thumbs\`.
- **Recycle Bin & HTTP:** `send2trash` for safe deletion; `requests` for OpenSubtitles REST API.

## 2. Visual Design (VeloPlay + Windows 11)
- **Theme:** VeloPlay dark slate (`#121418`), elevated cards (`#1C2026`), accent blue (`#0078D4` / `#1E88E5`), `1px solid #2A2F38` borders, 8px rounded corners, and native Windows 11 dark titlebar (`dwmapi.DwmSetWindowAttribute`, `DWMWA_USE_IMMERSIVE_DARK_MODE = 20`).
- **Views (`QStackedWidget`):**
  1. **Library View:** Top bar (Search, Sort, List/Grid toggle, Add Root Folder, Settings), **Continue Watching** strip, and **Folder List/Grid** showing video count, total duration, and a **Last Played** badge + Resume button.
  2. **Folder Detail View:** List/Grid of videos showing thumbnail, non-destructively formatted display title with metadata badges (original filenames/paths untouched on disk), duration, resolution badge, blue progress bar, **NEW** badge (unwatched), **checkmark + dimmed style** (≥ 90%), and highlighted border + Resume button on the folder's **Last Played** video. Right-click menu: Play, Resume, Mark Watched/Unwatched, Rename, Delete to Recycle Bin, Open in File Explorer.
  3. **Player View:** Full-window `libmpv` surface with auto-hiding top bar (Back, filename, HW/SW toggle, PiP, Screen Lock) and bottom bar (seekbar with hover thumbnail preview, play/pause, prev/next, volume up to 200%, speed, aspect ratio, audio, subtitles, EQ/video adjustments, sleep timer, fullscreen).

## 3. Database Schema (SQLite)
- `root_folders (id INTEGER PRIMARY KEY, path TEXT UNIQUE, added_at INTEGER)`
- `folders (id INTEGER PRIMARY KEY, path TEXT UNIQUE, name TEXT, is_hidden INTEGER DEFAULT 0, last_played_video_id INTEGER, last_played_at INTEGER)`
- `videos (id INTEGER PRIMARY KEY, folder_id INTEGER, path TEXT UNIQUE, filename TEXT, duration_ms INTEGER, file_size INTEGER, width INTEGER, height INTEGER, added_at INTEGER, last_position_ms INTEGER DEFAULT 0, is_watched INTEGER DEFAULT 0, last_played_at INTEGER, audio_delay_ms INTEGER DEFAULT 0, sub_delay_ms INTEGER DEFAULT 0, thumb_path TEXT)`
- `settings (key PRIMARY KEY, value TEXT)`

## 4. All 30 Required Features
- **Library (1–9):** Auto-scan root folders (`QFileSystemWatcher`); per-folder Last Played highlight + Resume; per-video resume timestamps (saved every 5s and on pause/close/switch); progress bars, NEW badges, watched checkmarks (≥90%); Continue Watching strip; List/Grid toggle; instant search + sort (Name, Date Added, Duration, Size, Resolution); hide/exclude folders; Rename, Delete to Recycle Bin, Open in Explorer.
- **Playback & Video (10–17):** GPU HW acceleration (`hwdec='auto-safe'`) + HW/SW toggle; auto-play next episode; aspect ratio/crop/zoom cycling; speed 0.25x–4.0x with pitch correction; A-B repeat & loop modes (Off/Single/Folder); timeline hover thumbnail previews; frame-by-frame stepping; brightness, contrast, saturation, gamma, Night Mode preset.
- **Audio (18–22):** 200% volume boost (`volume_max=200`); multi-track audio switching; audio delay (±50ms); multi-band Audio Equalizer (`lavfi=[equalizer=...]`) with presets (Flat, Movie, Voice Clarity, Bass Boost); background audio toggle when minimized.
- **Subtitles (23–27):** Auto-load external `.srt`/`.ass`/`.vtt` + drag-and-drop + embedded track switching; subtitle styling (font, size, color, outline/shadow, background box, vertical margin); subtitle delay (±50ms); dual subtitles (`secondary_sid`); OpenSubtitles REST API search & download.
- **Windows 11 & Extras (28–30):** Picture-in-Picture / Always-on-Top borderless mini-player; CLI args + single-instance IPC (`QLocalServer`/`QLocalSocket`) so Explorer double-clicks reuse the window and log to SQLite; Sleep Timer (15/30/45/60m, custom, or end of episode → Pause or Close).

## 5. Default Controls (VLC Defaults)
- `Space`: Play/Pause | `F` or Double-click: Fullscreen | `Esc`: Exit Fullscreen
- `Left`/`Right`: Seek ±10s (`Shift`: ±3s, `Ctrl`: ±60s)
- `Up`/`Down` or Mouse Wheel: Volume ±5% (up to 200%) | `M`: Mute
- `N`/`P`: Next/Previous video | `[`/`]` or `+`/`-`: Speed (`=`: 1.0x)
- `A`: Aspect Ratio | `C`: Crop | `V`: Primary Sub | `Shift+V`: Secondary Sub | `B`: Audio Track
- `G`/`H`: Sub delay −/+50ms | `J`/`K`: Audio delay −/+50ms
- `E`: Next frame | `L`: Loop mode | `Shift+L`: A-B Repeat
