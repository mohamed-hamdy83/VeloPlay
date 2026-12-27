"""Repeatable PyInstaller build script for VeloPlay (Windows 11 --onedir)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
APP_NAME = "VeloPlay"
ENTRYPOINT = ROOT / "main.py"
BIN_DIR = ROOT / "bin"
ASSETS_DIR = ROOT / "assets"
ICON_PATH = ASSETS_DIR / "icon.ico"
DIST_APP_DIR = ROOT / "dist" / APP_NAME
DEFAULT_INSTALL_EXE = r"C:\\Apps\\VeloPlay\\VeloPlay.exe"
DEFAULT_INSTALL_DIR = r"C:\\Apps\\VeloPlay"

REQUIRED_BINARIES = (
    BIN_DIR / "libmpv-2.dll",
    BIN_DIR / "ffmpeg.exe",
    BIN_DIR / "ffprobe.exe",
)

REQUIRED_ASSETS = (
    ASSETS_DIR / "icon.ico",
    ASSETS_DIR / "icon.png",
)

VIDEO_EXTENSIONS = (".mkv", ".mp4", ".avi", ".webm", ".mov", ".m4v", ".wmv")

HIDDEN_IMPORTS = (
    "mpv",
    "winrt",
    "winrt.runtime",
    "winrt._winrt",
    "winrt.windows.foundation",
    "winrt.windows.foundation.collections",
    "winrt.windows.storage.streams",
    "winrt.windows.media",
    "winrt.windows.media.playback",
)

EXCLUDED_MODULES = (
    # Testing & developer packages
    "pytest",
    "pytestqt",
    "pytest_qt",
    "_pytest",
    "pluggy",
    "iniconfig",
    "py",
    "colorama",
    "Pygments",
    "PIL",
    # Unused stdlib modules
    "tkinter",
    "_tkinter",
    "turtle",
    "unittest",
    "pydoc",
    "doctest",
    # Unused PySide6 / Qt6 modules
    "PySide6.QtWebEngine",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebEngineQuick",
    "PySide6.QtWebChannel",
    "PySide6.QtWebSockets",
    "PySide6.QtWebView",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DRender",
    "PySide6.Qt3DInput",
    "PySide6.Qt3DLogic",
    "PySide6.Qt3DExtras",
    "PySide6.Qt3DAnimation",
    "PySide6.QtQml",
    "PySide6.QtQuick",
    "PySide6.QtQuickWidgets",
    "PySide6.QtQuickControls2",
    "PySide6.QtQuick3D",
    "PySide6.QtQuickDialogs2",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtSpatialAudio",
    "PySide6.QtCharts",
    "PySide6.QtDataVisualization",
    "PySide6.QtGraphs",
    "PySide6.QtGraphsWidgets",
    "PySide6.QtDesigner",
    "PySide6.QtUiTools",
    "PySide6.QtHelp",
    "PySide6.QtTest",
    "PySide6.QtSql",
    "PySide6.QtSvg",
    "PySide6.QtSvgWidgets",
    "PySide6.QtOpenGL",
    "PySide6.QtOpenGLWidgets",
    "PySide6.QtPrintSupport",
    "PySide6.QtBluetooth",
    "PySide6.QtNfc",
    "PySide6.QtPositioning",
    "PySide6.QtLocation",
    "PySide6.QtSensors",
    "PySide6.QtSerialPort",
    "PySide6.QtSerialBus",
    "PySide6.QtDBus",
    "PySide6.QtRemoteObjects",
    "PySide6.QtScxml",
    "PySide6.QtStateMachine",
    "PySide6.QtTextToSpeech",
    "PySide6.QtHttpServer",
    "PySide6.QtXml",
    "PySide6.QtConcurrent",
    "PySide6.QtNetworkAuth",
)


# Qt plugins and orphaned DLLs pulled in transitively by PySide6's QtGui hook
# even though their Python modules are excluded and unused by VeloPlay.
UNUSED_PYSIDE6_FILES = (
    "opengl32sw.dll",
    "Qt6OpenGL.dll",
    "Qt6Pdf.dll",
    "Qt6Qml.dll",
    "Qt6QmlMeta.dll",
    "Qt6QmlModels.dll",
    "Qt6QmlWorkerScript.dll",
    "Qt6Quick.dll",
    "Qt6Svg.dll",
    "Qt6VirtualKeyboard.dll",
    "plugins/iconengines/qsvgicon.dll",
    "plugins/imageformats/qpdf.dll",
    "plugins/imageformats/qsvg.dll",
    "plugins/platforminputcontexts/qtvirtualkeyboardplugin.dll",
)


def _prune_unused_pyside6_files(app_dir: Path) -> int:
    """Remove unused transitive Qt plugin DLLs from _internal/PySide6 to keep the bundle lean."""
    pyside_dir = app_dir / "_internal" / "PySide6"
    removed = 0
    for rel in UNUSED_PYSIDE6_FILES:
        target = pyside_dir / rel
        if target.is_file():
            target.unlink()
            removed += 1
            parent = target.parent
            if parent != pyside_dir and parent.is_dir() and not any(parent.iterdir()):
                parent.rmdir()
    return removed


def _validate_inputs() -> None:
    missing: list[Path] = []
    if not ENTRYPOINT.is_file():
        missing.append(ENTRYPOINT)
    for path in (*REQUIRED_BINARIES, *REQUIRED_ASSETS):
        if not path.is_file():
            missing.append(path)
    if missing:
        lines = "\n".join(f"  - {p}" for p in missing)
        raise FileNotFoundError(f"Missing required build inputs:\n{lines}")


def _build_pyinstaller_command() -> list[str]:
    sep = os.pathsep  # ';' on Windows
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--onedir",
        "--noconsole",
        "--name",
        APP_NAME,
        f"--icon={ICON_PATH}",
        "--clean",
        "--noconfirm",
        "--contents-directory=_internal",
    ]
    for mod in HIDDEN_IMPORTS:
        cmd.append(f"--hidden-import={mod}")
    for bin_file in REQUIRED_BINARIES:
        cmd.append(f"--add-binary={bin_file}{sep}bin")
    cmd.append(f"--add-data={ASSETS_DIR}{sep}assets")
    for mod in EXCLUDED_MODULES:
        cmd.append(f"--exclude-module={mod}")
    cmd.append(str(ENTRYPOINT))
    return cmd


def _render_register_reg() -> str:
    lines = [
        "Windows Registry Editor Version 5.00",
        "",
        "; ==============================================================================",
        "; VeloPlay - Windows 11 User-Level (HKCU) File Association Registration",
        "; No administrator privileges required.",
        ";",
        "; HOW TO UPDATE THE INSTALL PATH:",
        "; If you place the VeloPlay folder somewhere other than C:\\Apps\\VeloPlay,",
        "; replace every occurrence of:",
        ";   C:\\\\Apps\\\\VeloPlay\\\\VeloPlay.exe",
        "; and:",
        ";   C:\\\\Apps\\\\VeloPlay",
        "; in this file (keeping DOUBLE backslashes \\\\!) with your chosen folder path",
        "; BEFORE double-clicking this file to import it.",
        ";",
        "; After importing, open Windows 11 Settings -> Apps -> Default apps -> VeloPlay",
        "; to assign defaults, or use right-click -> Open with -> VeloPlay.",
        "; Run unregister_file_types.reg to cleanly undo these HKCU entries.",
        "; ==============================================================================",
        "",
        r"[HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\App Paths\VeloPlay.exe]",
        f'@="{DEFAULT_INSTALL_EXE}"',
        f'"Path"="{DEFAULT_INSTALL_DIR}"',
        "",
        r"[HKEY_CURRENT_USER\Software\RegisteredApplications]",
        r'"VeloPlay"="Software\\VeloPlay\\Capabilities"',
        "",
        r"[HKEY_CURRENT_USER\Software\VeloPlay\Capabilities]",
        '"ApplicationName"="VeloPlay"',
        '"ApplicationDescription"="VeloPlay - Desktop Video Player"',
        f'"ApplicationIcon"="{DEFAULT_INSTALL_EXE},0"',
        "",
        r"[HKEY_CURRENT_USER\Software\VeloPlay\Capabilities\FileAssociations]",
    ]
    for ext in VIDEO_EXTENSIONS:
        lines.append(f'"{ext}"="VeloPlay.Video"')

    lines.extend(
        [
            "",
            r"[HKEY_CURRENT_USER\Software\Classes\VeloPlay.Video]",
            '@="VeloPlay Video"',
            '"FriendlyTypeName"="VeloPlay Video"',
            "",
            r"[HKEY_CURRENT_USER\Software\Classes\VeloPlay.Video\Application]",
            '"ApplicationName"="VeloPlay"',
            '"ApplicationDescription"="VeloPlay - Desktop Video Player"',
            f'"ApplicationIcon"="{DEFAULT_INSTALL_EXE},0"',
            "",
            r"[HKEY_CURRENT_USER\Software\Classes\VeloPlay.Video\DefaultIcon]",
            f'@="{DEFAULT_INSTALL_EXE},0"',
            "",
            r"[HKEY_CURRENT_USER\Software\Classes\VeloPlay.Video\shell\open]",
            '"FriendlyAppName"="VeloPlay"',
            "",
            r"[HKEY_CURRENT_USER\Software\Classes\VeloPlay.Video\shell\open\command]",
            f'@="\\"{DEFAULT_INSTALL_EXE}\\" \\"%1\\""',
            "",
            r"[HKEY_CURRENT_USER\Software\Classes\Applications\VeloPlay.exe]",
            '"FriendlyAppName"="VeloPlay"',
            "",
            r"[HKEY_CURRENT_USER\Software\Classes\Applications\VeloPlay.exe\Application]",
            '"ApplicationName"="VeloPlay"',
            '"ApplicationDescription"="VeloPlay - Desktop Video Player"',
            f'"ApplicationIcon"="{DEFAULT_INSTALL_EXE},0"',
            "",
            r"[HKEY_CURRENT_USER\Software\Classes\Applications\VeloPlay.exe\DefaultIcon]",
            f'@="{DEFAULT_INSTALL_EXE},0"',
            "",
            r"[HKEY_CURRENT_USER\Software\Classes\Applications\VeloPlay.exe\shell\open]",
            '"FriendlyAppName"="VeloPlay"',
            "",
            r"[HKEY_CURRENT_USER\Software\Classes\Applications\VeloPlay.exe\shell\open\command]",
            f'@="\\"{DEFAULT_INSTALL_EXE}\\" \\"%1\\""',
            "",
            r"[HKEY_CURRENT_USER\Software\Classes\Applications\VeloPlay.exe\SupportedTypes]",
        ]
    )
    for ext in VIDEO_EXTENSIONS:
        lines.append(f'"{ext}"=""')

    for ext in VIDEO_EXTENSIONS:
        lines.extend(
            [
                "",
                rf"[HKEY_CURRENT_USER\Software\Classes\{ext}\OpenWithProgids]",
                '"VeloPlay.Video"=""',
            ]
        )

    lines.append("")
    return "\r\n".join(lines)


def _render_unregister_reg() -> str:
    lines = [
        "Windows Registry Editor Version 5.00",
        "",
        "; ==============================================================================",
        "; VeloPlay - Remove User-Level (HKCU) File Association Registration",
        "; No administrator privileges required.",
        "; Cleanly removes only the entries created by register_file_types.reg.",
        "; ==============================================================================",
        "",
        r"[HKEY_CURRENT_USER\Software\RegisteredApplications]",
        '"VeloPlay"=-',
        "",
        r"[-HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\App Paths\VeloPlay.exe]",
        "",
        r"[-HKEY_CURRENT_USER\Software\VeloPlay]",
        "",
        r"[-HKEY_CURRENT_USER\Software\Classes\VeloPlay.Video]",
        "",
        r"[-HKEY_CURRENT_USER\Software\Classes\Applications\VeloPlay.exe]",
    ]
    for ext in VIDEO_EXTENSIONS:
        lines.extend(
            [
                "",
                rf"[HKEY_CURRENT_USER\Software\Classes\{ext}\OpenWithProgids]",
                '"VeloPlay.Video"=-',
            ]
        )
    lines.append("")
    return "\r\n".join(lines)


def write_registry_scripts(output_dir: Path) -> tuple[Path, Path]:
    """Write HKCU file association .reg files without executing them."""
    output_dir.mkdir(parents=True, exist_ok=True)
    reg_path = output_dir / "register_file_types.reg"
    unreg_path = output_dir / "unregister_file_types.reg"
    reg_path.write_bytes(_render_register_reg().encode("ascii"))
    unreg_path.write_bytes(_render_unregister_reg().encode("ascii"))
    return reg_path, unreg_path


def _dir_size_mb(path: Path) -> float:
    total = 0
    for root, _dirs, files in os.walk(path):
        for fname in files:
            try:
                total += (Path(root) / fname).stat().st_size
            except OSError:
                pass
    return total / (1024 * 1024)


def main() -> int:
    _validate_inputs()
    cmd = _build_pyinstaller_command()
    print("Running PyInstaller:")
    print("  " + " ".join(cmd))
    result = subprocess.run(cmd, cwd=str(ROOT))
    if result.returncode != 0:
        print(f"PyInstaller failed with exit code {result.returncode}", file=sys.stderr)
        return result.returncode

    exe_path = DIST_APP_DIR / f"{APP_NAME}.exe"
    if not exe_path.is_file():
        print(f"Expected output executable not found: {exe_path}", file=sys.stderr)
        return 1

    removed_count = _prune_unused_pyside6_files(DIST_APP_DIR)
    reg_path, unreg_path = write_registry_scripts(DIST_APP_DIR)
    size_mb = _dir_size_mb(DIST_APP_DIR)
    print(f"\nBuild succeeded: {exe_path}")
    print(f"Pruned {removed_count} unused transitive Qt DLL/plugin file(s)")
    print(f"Bundle size: {size_mb:.1f} MiB")
    print(f"Generated (not executed): {reg_path}")
    print(f"Generated (not executed): {unreg_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
