"""Repeatable PyInstaller build & packaging script for VeloPlay (Windows 11 --onedir)."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.config import APP_NAME, APP_VERSION, GITHUB_REPO_URL  # noqa: E402

ENTRYPOINT = ROOT / "main.py"
BIN_DIR = ROOT / "bin"
ASSETS_DIR = ROOT / "assets"
ICON_PATH = ASSETS_DIR / "icon.ico"
DIST_DIR = ROOT / "dist"
DIST_APP_DIR = DIST_DIR / APP_NAME
VELOPACK_DIR = DIST_DIR / "velopack"
VELOPACK_PACK_ID = "VeloPlay"  # Permanent ID — never change after v1.1.0.
VELOPACK_AUTHORS = "Mohamed Hamdy Hawas"
INSTALLER_SCRIPT = ROOT / "installer" / "VeloPlay.iss"
PORTABLE_ZIP_PATH = DIST_DIR / f"{APP_NAME}-{APP_VERSION}-Portable-win64.zip"
SETUP_EXE_PATH = DIST_DIR / f"{APP_NAME}-Setup-{APP_VERSION}.exe"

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

DOC_FILES = (
    ROOT / "LICENSE",
    ROOT / "README.md",
    ROOT / "THIRD_PARTY_NOTICES.txt",
)

# Paths/extensions that must NEVER appear inside dist/VeloPlay or release archives.
FORBIDDEN_DIR_NAMES = frozenset({"docs", "tests", "data", ".git", ".pytest_cache"})
FORBIDDEN_FILE_NAMES = frozenset({"portable.flag", "portable.txt", "setup.exe", "update.exe"})
FORBIDDEN_SUFFIXES = frozenset({".db", ".sqlite", ".sqlite3", ".log"})

VIDEO_EXTENSIONS = (".mkv", ".mp4", ".avi", ".webm", ".mov", ".m4v", ".wmv")

HIDDEN_IMPORTS = (
    "mpv",
    "velopack",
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
    for path in (*REQUIRED_BINARIES, *REQUIRED_ASSETS, *DOC_FILES):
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


def _copy_doc_files(app_dir: Path) -> list[Path]:
    """Copy LICENSE, README.md, and THIRD_PARTY_NOTICES.txt beside VeloPlay.exe."""
    copied: list[Path] = []
    for src in DOC_FILES:
        dst = app_dir / src.name
        shutil.copy2(src, dst)
        copied.append(dst)
    return copied


def _is_forbidden_rel_path(rel: Path, *, allow_portable_flag: bool = False) -> bool:
    """Return True if a relative bundle path contains forbidden dev/personal data."""
    parts_lower = [part.lower() for part in rel.parts]
    # Only flag top-level repo/user directories or explicit portable data/cache roots.
    if parts_lower and parts_lower[0] in FORBIDDEN_DIR_NAMES:
        return True
    name_lower = rel.name.lower()
    if name_lower in FORBIDDEN_FILE_NAMES and not allow_portable_flag:
        return True
    if rel.suffix.lower() in FORBIDDEN_SUFFIXES:
        return True
    return False


def _validate_bundle_dir(app_dir: Path) -> None:
    """Verify required files are present and no forbidden files leaked into dist/VeloPlay."""
    required_in_bundle = (
        app_dir / f"{APP_NAME}.exe",
        app_dir / "_internal" / "bin" / "libmpv-2.dll",
        app_dir / "_internal" / "bin" / "ffmpeg.exe",
        app_dir / "_internal" / "bin" / "ffprobe.exe",
        app_dir / "_internal" / "assets" / "icon.ico",
        app_dir / "_internal" / "assets" / "icon.png",
        app_dir / "LICENSE",
        app_dir / "README.md",
        app_dir / "THIRD_PARTY_NOTICES.txt",
    )
    missing = [p for p in required_in_bundle if not p.is_file()]
    if missing:
        lines = "\n".join(f"  - {p}" for p in missing)
        raise FileNotFoundError(f"Built bundle is missing required files:\n{lines}")

    velopack_dir = app_dir / "_internal" / "velopack"
    velopack_ext = list(velopack_dir.glob("velopack*.pyd")) if velopack_dir.is_dir() else []
    if not velopack_ext:
        raise FileNotFoundError(
            f"Bundled Velopack native extension missing under {velopack_dir}"
        )

    forbidden_found: list[Path] = []
    for item in app_dir.rglob("*"):
        if not item.is_file():
            continue
        rel = item.relative_to(app_dir)
        if _is_forbidden_rel_path(rel):
            forbidden_found.append(rel)
    if forbidden_found:
        lines = "\n".join(f"  - {p}" for p in forbidden_found)
        raise RuntimeError(f"Forbidden files found in bundle:\n{lines}")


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


def build_portable_zip(app_dir: Path, zip_path: Path) -> Path:
    """Create a self-contained Portable ZIP containing dist/VeloPlay + empty portable.flag."""
    _validate_bundle_dir(app_dir)
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    if zip_path.exists():
        zip_path.unlink()

    files = sorted(p for p in app_dir.rglob("*") if p.is_file())
    with zipfile.ZipFile(zip_path, mode="w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for file_path in files:
            rel = file_path.relative_to(app_dir)
            if _is_forbidden_rel_path(rel):
                raise RuntimeError(f"Refusing to package forbidden file into portable ZIP: {rel}")
            arcname = f"{APP_NAME}/{rel.as_posix()}"
            zf.write(file_path, arcname=arcname)
        # Include an empty portable.flag beside VeloPlay.exe so data stays in ./data/
        flag_info = zipfile.ZipInfo(f"{APP_NAME}/portable.flag")
        flag_info.external_attr = 0o644 << 16
        zf.writestr(flag_info, b"")

    # Sanity-verify archive contents
    with zipfile.ZipFile(zip_path, mode="r") as zf:
        names = zf.namelist()
        if f"{APP_NAME}/portable.flag" not in names:
            raise RuntimeError("portable.flag missing from generated portable ZIP")
        for name in names:
            rel = Path(*Path(name).parts[1:]) if len(Path(name).parts) > 1 else Path(name)
            if _is_forbidden_rel_path(rel, allow_portable_flag=(rel.as_posix() == "portable.flag")):
                raise RuntimeError(f"Forbidden entry detected in portable ZIP: {name}")

    return zip_path


def find_vpk() -> Path | None:
    """Locate Velopack CLI (vpk / vpk.exe) on PATH or in %USERPROFILE%\\.dotnet\\tools."""
    on_path = shutil.which("vpk.exe") or shutil.which("vpk")
    if on_path:
        return Path(on_path)
    candidates = (
        Path.home() / ".dotnet" / "tools" / "vpk.exe",
        Path.home() / ".dotnet" / "tools" / "vpk",
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def build_vpk_download_command(
    vpk_path: Path,
    *,
    repo_url: str = GITHUB_REPO_URL,
    output_dir: Path = VELOPACK_DIR,
) -> list[str]:
    """Build the `vpk download github` command used to fetch the previous release for deltas."""
    return [
        str(vpk_path),
        "download",
        "github",
        "--repoUrl",
        repo_url,
        "--outputDir",
        str(output_dir),
    ]


def build_vpk_pack_command(
    vpk_path: Path,
    *,
    pack_id: str = VELOPACK_PACK_ID,
    pack_version: str = APP_VERSION,
    pack_dir: Path = DIST_APP_DIR,
    main_exe: str = f"{APP_NAME}.exe",
    icon_path: Path = ICON_PATH,
    pack_title: str = APP_NAME,
    pack_authors: str = VELOPACK_AUTHORS,
    output_dir: Path = VELOPACK_DIR,
    release_notes: Path | None = None,
    skip_velo_app_check: bool = False,
) -> list[str]:
    """Build the `vpk pack` command for Windows Velopack packaging."""
    cmd = [
        str(vpk_path),
        "pack",
        "--packId",
        pack_id,
        "--packVersion",
        pack_version,
        "--packDir",
        str(pack_dir),
        "--mainExe",
        main_exe,
        "--icon",
        str(icon_path),
        "--packTitle",
        pack_title,
        "--packAuthors",
        pack_authors,
        "--outputDir",
        str(output_dir),
        "--noPortable",
    ]
    if release_notes is not None:
        cmd.extend(["--releaseNotes", str(release_notes)])
    if skip_velo_app_check:
        cmd.append("--skipVeloAppCheck")
    return cmd


def build_velopack_release(
    vpk_path: Path,
    *,
    download_previous: bool = False,
    release_notes: Path | None = None,
    output_dir: Path = VELOPACK_DIR,
    skip_velo_app_check: bool = False,
) -> Path:
    """Package dist/VeloPlay into dist/velopack using Velopack CLI."""
    _validate_bundle_dir(DIST_APP_DIR)
    output_dir.mkdir(parents=True, exist_ok=True)

    if download_previous:
        dl_cmd = build_vpk_download_command(vpk_path, output_dir=output_dir)
        print("\nDownloading previous Velopack release for delta generation:")
        print("  " + " ".join(dl_cmd))
        dl_res = subprocess.run(dl_cmd, cwd=str(ROOT))
        if dl_res.returncode != 0:
            raise RuntimeError(f"vpk download github failed with exit code {dl_res.returncode}")

    pack_cmd = build_vpk_pack_command(
        vpk_path,
        output_dir=output_dir,
        release_notes=release_notes,
        skip_velo_app_check=skip_velo_app_check,
    )
    print("\nRunning Velopack pack:")
    print("  " + " ".join(pack_cmd))
    pack_res = subprocess.run(pack_cmd, cwd=str(ROOT))
    if pack_res.returncode != 0:
        raise RuntimeError(f"vpk pack failed with exit code {pack_res.returncode}")
    return output_dir


def find_inno_setup() -> Path | None:
    """Locate Inno Setup compiler (ISCC.exe) on PATH or standard Windows install locations."""
    on_path = shutil.which("ISCC.exe") or shutil.which("iscc")
    if on_path:
        return Path(on_path)
    candidates = (
        Path(r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe"),
        Path(r"C:\Program Files\Inno Setup 6\ISCC.exe"),
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Inno Setup 6" / "ISCC.exe",
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def build_installer(iscc_path: Path, script_path: Path) -> Path:
    """Compile the Inno Setup installer script into dist/VeloPlay-Setup-<version>.exe."""
    cmd = [str(iscc_path), f"/DMyAppVersion={APP_VERSION}", str(script_path)]
    print("Running Inno Setup:")
    print("  " + " ".join(cmd))
    result = subprocess.run(cmd, cwd=str(ROOT))
    if result.returncode != 0:
        raise RuntimeError(f"Inno Setup failed with exit code {result.returncode}")
    if not SETUP_EXE_PATH.is_file():
        raise FileNotFoundError(f"Expected installer not found: {SETUP_EXE_PATH}")
    return SETUP_EXE_PATH


def _dir_size_mb(path: Path) -> float:
    total = 0
    for root, _dirs, files in os.walk(path):
        for fname in files:
            try:
                total += (Path(root) / fname).stat().st_size
            except OSError:
                pass
    return total / (1024 * 1024)


def _file_size_mb(path: Path) -> float:
    return path.stat().st_size / (1024 * 1024)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=f"Build & package {APP_NAME} v{APP_VERSION}")
    parser.add_argument("--skip-pyinstaller", action="store_true", help="Reuse existing dist/VeloPlay bundle")
    parser.add_argument("--skip-zip", action="store_true", help="Skip generating Portable ZIP")
    parser.add_argument("--skip-velopack", action="store_true", help="Skip running Velopack `vpk pack`")
    parser.add_argument(
        "--download-previous",
        action="store_true",
        help="Download previous GitHub release via `vpk download github` before packing so delta .nupkg files are generated (use for v1.1.1+)",
    )
    parser.add_argument(
        "--release-notes",
        type=Path,
        default=None,
        help="Optional Markdown file passed to `vpk pack --releaseNotes`",
    )
    parser.add_argument(
        "--inno",
        action="store_true",
        help="Compile legacy Inno Setup installer (installer/VeloPlay.iss) if ISCC.exe is installed",
    )
    parser.add_argument(
        "--skip-installer",
        action="store_true",
        help="Deprecated no-op (Inno Setup is skipped by default; use --inno to build it)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    _validate_inputs()

    if not args.skip_pyinstaller:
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
    copied_docs = _copy_doc_files(DIST_APP_DIR)
    reg_path, unreg_path = write_registry_scripts(DIST_APP_DIR)
    _validate_bundle_dir(DIST_APP_DIR)

    bundle_mb = _dir_size_mb(DIST_APP_DIR)
    print(f"\nBundle ready: {exe_path}")
    print(f"Pruned {removed_count} unused transitive Qt DLL/plugin file(s)")
    print(f"Copied docs: {', '.join(p.name for p in copied_docs)}")
    print(f"Bundle size: {bundle_mb:.1f} MiB")
    print(f"Generated (not executed): {reg_path}")
    print(f"Generated (not executed): {unreg_path}")

    if not args.skip_zip:
        print(f"\nCreating portable ZIP: {PORTABLE_ZIP_PATH} ...")
        zip_path = build_portable_zip(DIST_APP_DIR, PORTABLE_ZIP_PATH)
        print(f"Portable ZIP ready: {zip_path} ({_file_size_mb(zip_path):.1f} MiB)")

    if not args.skip_velopack:
        vpk = find_vpk()
        if vpk is None:
            print(
                "\n[ERROR] Velopack CLI (vpk.exe) not found on PATH or in ~\\.dotnet\\tools.\n"
                "  Install with: dotnet tool install -g vpk",
                file=sys.stderr,
            )
            return 1
        release_notes = args.release_notes
        if release_notes is not None and not release_notes.is_file():
            print(f"[ERROR] Release notes file not found: {release_notes}", file=sys.stderr)
            return 1
        vp_dir = build_velopack_release(
            vpk,
            download_previous=bool(args.download_previous),
            release_notes=release_notes,
            output_dir=VELOPACK_DIR,
        )
        print(f"\nVelopack artifacts ready in: {vp_dir}")
        for item in sorted(vp_dir.iterdir()):
            if item.is_file():
                print(f"  - {item.name} ({_file_size_mb(item):.2f} MiB)")

    if args.inno and not args.skip_installer:
        iscc = find_inno_setup()
        if iscc is None:
            print(
                "\n[WARNING] Inno Setup (ISCC.exe) not found — skipping legacy installer build.\n"
                "  Install with: winget install JRSoftware.InnoSetup"
            )
        elif not INSTALLER_SCRIPT.is_file():
            print(f"\n[WARNING] Installer script missing: {INSTALLER_SCRIPT}", file=sys.stderr)
        else:
            setup_path = build_installer(iscc, INSTALLER_SCRIPT)
            print(f"Legacy Inno Setup installer ready: {setup_path} ({_file_size_mb(setup_path):.1f} MiB)")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
