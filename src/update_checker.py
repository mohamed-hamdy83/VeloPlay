"""Optional asynchronous GitHub Releases update checker (stdlib only)."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import QThread, Signal

from src.config import APP_VERSION, GITHUB_REPO

CHECK_UPDATES_SETTING_KEY = "check_updates_on_startup"
_SEMVER_RE = re.compile(r"^\s*[vV]?(\d+)(?:\.(\d+))?(?:\.(\d+))?")


@dataclass(frozen=True, slots=True)
class UpdateInfo:
    current_version: str
    latest_version: str
    release_url: str
    release_name: str
    notes: str = ""
    is_update_available: bool = False


def parse_semver(version: str) -> tuple[int, int, int]:
    """Parse a semantic version string (e.g. 'v1.2.3-beta.1' -> (1, 2, 3))."""
    m = _SEMVER_RE.match(str(version or ""))
    if not m:
        return (0, 0, 0)
    return (
        int(m.group(1) or 0),
        int(m.group(2) or 0),
        int(m.group(3) or 0),
    )


def is_newer_version(latest: str, current: str) -> bool:
    """Return True strictly when latest > current by semantic version tuple."""
    return parse_semver(latest) > parse_semver(current)


def check_github_latest_release(
    repo: str = GITHUB_REPO,
    current_version: str = APP_VERSION,
    *,
    timeout: tuple[float, float] = (4.0, 6.0),
    opener: Callable[..., object] | None = None,
) -> UpdateInfo | None:
    """Query GitHub latest release API safely. Returns None on network/404/parse errors."""
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"VeloPlay/{current_version}",
        },
    )
    read_timeout = max(1.0, float(timeout[1] if isinstance(timeout, tuple) else timeout))
    open_fn = opener or urllib.request.urlopen
    try:
        with open_fn(req, timeout=read_timeout) as resp:  # type: ignore[union-attr]
            status = getattr(resp, "status", 200)
            if status != 200:
                return None
            raw = resp.read()
        payload = json.loads(raw.decode("utf-8"))
        if not isinstance(payload, dict):
            return None
        tag = str(payload.get("tag_name") or "").strip()
        if not tag:
            return None
        html_url = str(
            payload.get("html_url") or f"https://github.com/{repo}/releases"
        ).strip()
        name = str(payload.get("name") or tag).strip()
        notes = str(payload.get("body") or "").strip()
        newer = is_newer_version(tag, current_version)
        return UpdateInfo(
            current_version=current_version,
            latest_version=tag.lstrip("vV"),
            release_url=html_url,
            release_name=name,
            notes=notes,
            is_update_available=newer,
        )
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ValueError, KeyError):
        return None


class UpdateCheckWorker(QThread):
    """Background QThread checking GitHub Releases without blocking UI/playback."""

    update_checked = Signal(object, bool)  # UpdateInfo | None, is_manual

    def __init__(
        self,
        *,
        is_manual: bool = False,
        repo: str = GITHUB_REPO,
        current_version: str = APP_VERSION,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._is_manual = bool(is_manual)
        self._repo = repo
        self._current_version = current_version

    def run(self) -> None:
        info = check_github_latest_release(
            repo=self._repo,
            current_version=self._current_version,
            timeout=(4.0, 6.0),
        )
        self.update_checked.emit(info, self._is_manual)
