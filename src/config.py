"""Application paths, constants, and native DLL registration."""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_NAME = "VeloPlay"
APP_VERSION = "1.1.0"
GITHUB_REPO = "mohamed-hamdy83/VeloPlay"
GITHUB_REPO_URL = f"https://github.com/{GITHUB_REPO}"

VIDEO_EXTENSIONS = frozenset(
    {
        ".mp4",
        ".mkv",
        ".avi",
        ".mov",
        ".wmv",
        ".flv",
        ".webm",
        ".m4v",
        ".mpg",
        ".mpeg",
        ".ts",
        ".m2ts",
        ".vob",
        ".ogv",
        ".3gp",
        ".rmvb",
        ".asf",
    }
)

SUBTITLE_EXTENSIONS = frozenset({".srt", ".ass", ".ssa", ".vtt", ".sub"})

# Keep handles returned by os.add_dll_directory alive for the process lifetime.
_dll_dir_handles: list[object] = []
_registered_dll_dirs: set[str] = set()


def _norm_path_key(path: str | Path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def get_candidate_base_dirs() -> list[Path]:
    """Return candidate base directories for bundled resources and ./bin.

    In PyInstaller 6+ --onedir frozen builds, checks sys._MEIPASS (_internal)
    first and then the directory containing sys.executable.
    """
    if getattr(sys, "frozen", False):
        candidates: list[Path] = []
        seen: set[str] = set()
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            meipass_path = Path(meipass).resolve()
            key = _norm_path_key(meipass_path)
            if key not in seen:
                seen.add(key)
                candidates.append(meipass_path)
        exe_dir = Path(sys.executable).resolve().parent
        exe_key = _norm_path_key(exe_dir)
        if exe_key not in seen:
            seen.add(exe_key)
            candidates.append(exe_dir)
        return candidates
    return [Path(__file__).resolve().parent.parent]


def get_base_dir() -> Path:
    """Return the primary application base directory."""
    return get_candidate_base_dirs()[0]


def get_bin_dirs() -> list[Path]:
    """Return candidate ./bin directories (_MEIPASS/bin and exe_dir/bin when frozen)."""
    return [base / "bin" for base in get_candidate_base_dirs()]


def get_bin_dir() -> Path:
    """Return the ./bin directory containing libmpv-2.dll, ffmpeg.exe, ffprobe.exe."""
    bin_dirs = get_bin_dirs()
    for candidate in bin_dirs:
        if (candidate / "libmpv-2.dll").is_file():
            return candidate
    for candidate in bin_dirs:
        if candidate.is_dir():
            return candidate
    return bin_dirs[0]


def get_portable_base_dir() -> Path:
    """Return the directory beside VeloPlay.exe (frozen) or project root (dev mode)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def is_portable_mode(base_dir: Path | None = None) -> bool:
    """Return True when portable.flag or portable.txt exists next to the app."""
    base = Path(base_dir) if base_dir is not None else get_portable_base_dir()
    return (base / "portable.flag").is_file() or (base / "portable.txt").is_file()


def get_app_data_dir(base_dir: Path | None = None) -> Path:
    """Return ./data/ in Portable Mode, otherwise %APPDATA%/VeloPlay (created if needed)."""
    if is_portable_mode(base_dir):
        base = Path(base_dir) if base_dir is not None else get_portable_base_dir()
        path = base / "data"
    else:
        appdata = os.environ.get("APPDATA")
        base = Path(appdata) if appdata else Path.home() / ".config"
        path = base / APP_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_db_path() -> Path:
    return get_app_data_dir() / "library.db"


def get_thumbs_dir() -> Path:
    path = get_app_data_dir() / "cache" / "thumbs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_resource_path(rel_path: str | Path) -> Path:
    """Resolve a bundled resource path in both source (.venv) and PyInstaller frozen builds."""
    rel = Path(rel_path)
    if rel.is_absolute():
        return rel
    for base in get_candidate_base_dirs():
        candidate = base / rel
        if candidate.exists():
            return candidate
    return get_base_dir() / rel


def get_app_icon_path() -> Path | None:
    """Return the path to the app icon (preferring multi-res .ico on Windows)."""
    ico = get_resource_path(Path("assets") / "icon.ico")
    if sys.platform == "win32" and ico.is_file():
        return ico
    png = get_resource_path(Path("assets") / "icon.png")
    if png.is_file():
        return png
    if ico.is_file():
        return ico
    return None


def register_bin_directory() -> Path:
    """Register candidate ./bin directories on PATH and via os.add_dll_directory() before importing mpv."""
    existing_dirs = [d for d in get_bin_dirs() if d.is_dir()]
    if existing_dirs:
        current_path = os.environ.get("PATH", "")
        path_parts = current_path.split(os.pathsep) if current_path else []
        existing_keys = {_norm_path_key(p) for p in path_parts if p}
        for bin_dir in reversed(existing_dirs):
            bin_str = str(bin_dir)
            key = _norm_path_key(bin_str)
            if key not in existing_keys:
                current_path = f"{bin_str}{os.pathsep}{current_path}" if current_path else bin_str
                existing_keys.add(key)
            if hasattr(os, "add_dll_directory") and key not in _registered_dll_dirs:
                _dll_dir_handles.append(os.add_dll_directory(bin_str))
                _registered_dll_dirs.add(key)
        os.environ["PATH"] = current_path
    return get_bin_dir()


def find_media_tool(name: str) -> str | None:
    """Locate ffmpeg/ffprobe in candidate ./bin/ directories first, then on PATH."""
    import shutil

    for bin_dir in get_bin_dirs():
        bin_candidate = bin_dir / name
        if bin_candidate.is_file():
            return str(bin_candidate)
    return shutil.which(name)
