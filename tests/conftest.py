"""Shared pytest fixtures generating temporary 5s multi-track MKV & external SRT media."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.config import register_bin_directory

register_bin_directory()

from src.theme import APP_QSS

FFMPEG = ROOT / "bin" / "ffmpeg.exe"


def _run_ffmpeg(args: list[str]) -> None:
    cmd = [str(FFMPEG), "-y", "-loglevel", "error", *args]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed ({' '.join(cmd)}):\n{proc.stderr}")


def _write_srt(path: Path, text_prefix: str) -> None:
    lines = [
        f"1\n00:00:00,000 --> 00:00:02,400\n{text_prefix} Line One\n",
        f"2\n00:00:02,500 --> 00:00:05,000\n{text_prefix} Line Two\n",
    ]
    path.write_text("\n".join(lines), encoding="utf-8")


@pytest.fixture(scope="session")
def app_appdata(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Redirect APPDATA to a temp directory for the entire test session."""
    fake = tmp_path_factory.mktemp("veloplay_appdata")
    old = os.environ.get("APPDATA")
    os.environ["APPDATA"] = str(fake)
    yield fake
    if old is None:
        os.environ.pop("APPDATA", None)
    else:
        os.environ["APPDATA"] = old


@pytest.fixture(scope="session", autouse=True)
def apply_app_qss(qapp) -> None:
    qapp.setStyleSheet(APP_QSS)


@pytest.fixture(scope="session")
def media_bundle(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """Generate temporary 5-second multi-track MKV (2 audio + 2 sub), external SRT, and library clips."""
    assert FFMPEG.is_file(), f"Missing ffmpeg binary at {FFMPEG}"
    base = tmp_path_factory.mktemp("veloplay_media")
    lib_root = base / "library_root"
    show_dir = lib_root / "show_season"
    hidden_dir = lib_root / "hidden_dir"
    ext_dir = base / "explorer_ext"
    nested_dir = ext_dir / "nested_sub"
    for d in (show_dir, hidden_dir, ext_dir, nested_dir):
        d.mkdir(parents=True, exist_ok=True)

    # Embedded SRT sources (deleted after muxing so only the explicit external SRT sits next to the MKV)
    sub_eng = base / "emb_eng.srt"
    sub_spa = base / "emb_spa.srt"
    _write_srt(sub_eng, "Embedded EN")
    _write_srt(sub_spa, "Embedded ES")

    # 5-second multi-track MKV: color changes every second (red/green/blue/yellow/cyan)
    # 2 audio tracks (440Hz eng, 880Hz jpn), 2 embedded subtitle tracks (eng, spa)
    multi_mkv = show_dir / "multi_track.mkv"
    vf_colors = (
        "geq="
        "r='if(lt(T,1),220,if(lt(T,2),20,if(lt(T,3),20,if(lt(T,4),220,20))))':"
        "g='if(lt(T,1),25,if(lt(T,2),205,if(lt(T,3),30,if(lt(T,4),210,200))))':"
        "b='if(lt(T,1),25,if(lt(T,2),25,if(lt(T,3),220,if(lt(T,4),25,220))))'"
    )
    _run_ffmpeg([
        "-f", "lavfi", "-i", "color=c=black:s=320x180:r=25:d=5",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=5",
        "-f", "lavfi", "-i", "sine=frequency=880:sample_rate=48000:duration=5",
        "-i", str(sub_eng),
        "-i", str(sub_spa),
        "-map", "0:v:0", "-map", "1:a:0", "-map", "2:a:0", "-map", "3:s:0", "-map", "4:s:0",
        "-vf", vf_colors,
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "15", "-preset", "ultrafast",
        "-c:a", "aac", "-ac", "2", "-ar", "48000",
        "-c:s", "srt",
        "-metadata:s:a:0", "language=eng", "-metadata:s:a:0", "title=English Tone",
        "-metadata:s:a:1", "language=jpn", "-metadata:s:a:1", "title=Japanese Tone",
        "-metadata:s:s:0", "language=eng", "-metadata:s:s:0", "title=Embedded English",
        "-metadata:s:s:1", "language=spa", "-metadata:s:s:1", "title=Embedded Spanish",
        "-shortest",
        str(multi_mkv),
    ])

    # External matching .srt file alongside multi_track.mkv
    ext_srt = show_dir / "multi_track.eng.srt"
    _write_srt(ext_srt, "External EN")

    # Additional episodes with distinct durations, resolutions, and file sizes for sort tests
    ep02_mkv = show_dir / "ep02_720p.mkv"
    _run_ffmpeg([
        "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=25:duration=7",
        "-f", "lavfi", "-i", "sine=frequency=523:sample_rate=48000:duration=7",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "15", "-preset", "ultrafast",
        "-c:a", "aac", "-ac", "2", "-ar", "48000",
        "-shortest", str(ep02_mkv),
    ])

    ep03_mp4 = show_dir / "ep03_480p.mp4"
    _run_ffmpeg([
        "-f", "lavfi", "-i", "color=c=purple:s=854x480:r=25:d=3",
        "-f", "lavfi", "-i", "sine=frequency=330:sample_rate=48000:duration=3",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "15", "-preset", "ultrafast",
        "-c:a", "aac", "-ac", "2", "-ar", "48000",
        "-shortest", str(ep03_mp4),
    ])

    hidden_mp4 = hidden_dir / "secret.mp4"
    shutil.copyfile(ep03_mp4, hidden_mp4)

    # External Explorer/IPC test folder (2 siblings + 1 nested subfolder clip that must NOT be crawled)
    ext_ep1 = ext_dir / "ext_ep1.mp4"
    ext_ep2 = ext_dir / "ext_ep2.mp4"
    ext_nested = nested_dir / "ignored.mp4"
    shutil.copyfile(ep03_mp4, ext_ep1)
    shutil.copyfile(ep03_mp4, ext_ep2)
    shutil.copyfile(ep03_mp4, ext_nested)

    # Clean up intermediate subtitle files used for muxing
    sub_eng.unlink(missing_ok=True)
    sub_spa.unlink(missing_ok=True)

    yield {
        "base": base,
        "library_root": lib_root,
        "show_dir": show_dir,
        "hidden_dir": hidden_dir,
        "multi_mkv": multi_mkv,
        "ext_srt": ext_srt,
        "ep02_mkv": ep02_mkv,
        "ep03_mp4": ep03_mp4,
        "hidden_mp4": hidden_mp4,
        "ext_dir": ext_dir,
        "ext_ep1": ext_ep1,
        "ext_ep2": ext_ep2,
        "ext_nested": ext_nested,
    }

    # Explicit cleanup so no temporary test videos remain
    shutil.rmtree(base, ignore_errors=True)
