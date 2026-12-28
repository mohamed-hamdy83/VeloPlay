"""Application update checker using Velopack with GitHub Releases fallback."""

from __future__ import annotations

import json
import logging
import re
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import QThread, Signal

from src.config import APP_VERSION, GITHUB_REPO, GITHUB_REPO_URL, is_portable_mode

logger = logging.getLogger(__name__)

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
    source: str = "github"  # "velopack" or "github"
    can_in_app_update: bool = False
    velopack_update: object | None = None
    velopack_manager: object | None = None
    package_size: int = 0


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


def create_velopack_update_manager(
    repo_url: str = GITHUB_REPO_URL,
    *,
    portable_check: Callable[[], bool] | None = None,
    source_factory: Callable[[str], object] | None = None,
    manager_factory: Callable[[object], object] | None = None,
) -> object | None:
    """Return a Velopack UpdateManager when installed and not portable, else None."""
    check_portable = portable_check or is_portable_mode
    try:
        if check_portable():
            return None
        if source_factory is None or manager_factory is None:
            import velopack  # noqa: PLC0415

            src_cls = source_factory or velopack.GithubSource
            mgr_cls = manager_factory or velopack.UpdateManager
        else:
            src_cls = source_factory
            mgr_cls = manager_factory
        source = src_cls(repo_url)
        manager = mgr_cls(source)
        if manager is None or bool(manager.get_is_portable()):  # type: ignore[attr-defined]
            return None
        return manager
    except Exception as exc:
        logger.debug("Velopack UpdateManager unavailable (falling back to GitHub Releases): %s", exc)
        return None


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
            source="github",
            can_in_app_update=False,
        )
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ValueError, KeyError):
        return None


def _build_velopack_update_info(
    manager: object,
    vp_info: object | None,
    *,
    repo: str = GITHUB_REPO,
    fallback_version: str = APP_VERSION,
) -> UpdateInfo:
    current_version = str(
        manager.get_current_version() or fallback_version  # type: ignore[attr-defined]
    ).lstrip("vV")
    if vp_info is None:
        return UpdateInfo(
            current_version=current_version,
            latest_version=current_version,
            release_url=f"https://github.com/{repo}/releases",
            release_name=f"VeloPlay v{current_version}",
            is_update_available=False,
            source="velopack",
            can_in_app_update=False,
            velopack_manager=manager,
        )

    target = getattr(vp_info, "TargetFullRelease", None)
    latest_version = str(getattr(target, "Version", "") or "").lstrip("vV")
    notes = str(getattr(target, "NotesMarkdown", "") or "").strip()
    deltas = list(getattr(vp_info, "DeltasToTarget", None) or [])
    if deltas:
        package_size = sum(int(getattr(d, "Size", 0) or 0) for d in deltas)
    else:
        package_size = int(getattr(target, "Size", 0) or 0)
    is_downgrade = bool(getattr(vp_info, "IsDowngrade", False))
    available = bool(latest_version) and not is_downgrade and is_newer_version(
        latest_version, current_version
    )
    release_url = (
        f"https://github.com/{repo}/releases/tag/v{latest_version}"
        if latest_version
        else f"https://github.com/{repo}/releases"
    )
    return UpdateInfo(
        current_version=current_version,
        latest_version=latest_version or current_version,
        release_url=release_url,
        release_name=f"VeloPlay v{latest_version}" if latest_version else f"VeloPlay v{current_version}",
        notes=notes,
        is_update_available=available,
        source="velopack",
        can_in_app_update=available,
        velopack_update=vp_info if available else None,
        velopack_manager=manager,
        package_size=package_size if available else 0,
    )


def check_for_updates(
    repo: str = GITHUB_REPO,
    current_version: str = APP_VERSION,
    *,
    timeout: tuple[float, float] = (4.0, 6.0),
    portable_check: Callable[[], bool] | None = None,
    source_factory: Callable[[str], object] | None = None,
    manager_factory: Callable[[object], object] | None = None,
    opener: Callable[..., object] | None = None,
) -> UpdateInfo | None:
    """Check for updates via Velopack when installed, falling back to GitHub Releases."""
    repo_url = f"https://github.com/{repo}"
    manager = create_velopack_update_manager(
        repo_url=repo_url,
        portable_check=portable_check,
        source_factory=source_factory,
        manager_factory=manager_factory,
    )
    if manager is not None:
        try:
            vp_info = manager.check_for_updates()  # type: ignore[attr-defined]
            return _build_velopack_update_info(
                manager,
                vp_info,
                repo=repo,
                fallback_version=current_version,
            )
        except Exception as exc:
            logger.warning(
                "Velopack update check failed; falling back to GitHub Releases: %s",
                exc,
            )
    return check_github_latest_release(
        repo=repo,
        current_version=current_version,
        timeout=timeout,
        opener=opener,
    )


def download_velopack_update(
    info: UpdateInfo,
    *,
    progress_callback: Callable[[int], None] | None = None,
    manager: object | None = None,
) -> bool:
    """Download a pending Velopack update package using the given UpdateInfo."""
    vp_info = info.velopack_update
    mgr = manager or info.velopack_manager
    if vp_info is None or mgr is None:
        raise ValueError("UpdateInfo does not contain a downloadable Velopack update.")

    def _on_progress(pct: int) -> None:
        if progress_callback is not None:
            clamped = max(0, min(100, int(pct)))
            progress_callback(clamped)

    mgr.download_updates(vp_info, _on_progress)  # type: ignore[attr-defined]
    return True


def apply_velopack_update(
    info: UpdateInfo,
    *,
    manager: object | None = None,
) -> bool:
    """Apply a downloaded Velopack update and restart the application."""
    vp_info = info.velopack_update
    mgr = manager or info.velopack_manager
    if vp_info is None or mgr is None:
        return False
    try:
        mgr.apply_updates_and_restart(vp_info)  # type: ignore[attr-defined]
        return True
    except Exception as exc:
        logger.warning("Failed to apply Velopack update: %s", exc)
        return False


class UpdateCheckWorker(QThread):
    """Background QThread checking Velopack (or GitHub Releases fallback) off the UI thread."""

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
        info = check_for_updates(
            repo=self._repo,
            current_version=self._current_version,
            timeout=(4.0, 6.0),
        )
        self.update_checked.emit(info, self._is_manual)


class UpdateDownloadWorker(QThread):
    """Background QThread downloading a Velopack update with progress reporting."""

    progress = Signal(int)  # 0..100
    download_finished = Signal(bool, object, str)  # success, UpdateInfo, error_message

    def __init__(
        self,
        info: UpdateInfo,
        *,
        manager: object | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._info = info
        self._manager = manager

    def run(self) -> None:
        try:
            download_velopack_update(
                self._info,
                progress_callback=self.progress.emit,
                manager=self._manager,
            )
            self.download_finished.emit(True, self._info, "")
        except Exception as exc:
            logger.warning("Velopack update download failed: %s", exc)
            self.download_finished.emit(False, self._info, str(exc))
