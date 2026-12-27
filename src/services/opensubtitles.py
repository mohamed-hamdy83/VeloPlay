"""OpenSubtitles REST API v1 client and async QThread workers."""

from __future__ import annotations

import logging
import re
import socket
import struct
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests
import urllib3.util.connection as _urllib3_conn
from PySide6.QtCore import QThread, Signal

log = logging.getLogger(__name__)

API_BASE_URL = "https://api.opensubtitles.com/api/v1"
USER_AGENT = "VeloPlay v1.0"
DEFAULT_TIMEOUT: tuple[float, float] = (6.0, 12.0)  # (connect_sec, read_sec)
IPV4_FALLBACK_TIMEOUT: tuple[float, float] = (4.0, 8.0)
_THREAD_LOCAL = threading.local()
_GAI_PATCH_LOCK = threading.Lock()
_ORIG_ALLOWED_GAI_FAMILY = None
HASH_BLOCK_SIZE = 65536
_MASK_64 = 0xFFFFFFFFFFFFFFFF
_SPACE_RE = re.compile(r"\s+")

# TV episode patterns: S06E01 / s6e1 / 6x01
_SXXEXX_RE = re.compile(r"(?:^|[\s._\-\[\(])S(?P<season>\d{1,2})[.\-_ ]*E(?P<episode>\d{1,3})(?:$|[\s._\-\]\)])", re.IGNORECASE)
_NXNN_RE = re.compile(r"(?:^|[\s._\-\[\(])(?P<season>\d{1,2})x(?P<episode>\d{2,3})(?:$|[\s._\-\]\)])", re.IGNORECASE)
_YEAR_PAREN_RE = re.compile(r"\(\s*(?:19|20)\d{2}\s*\)")
_RELEASE_NOISE_RE = re.compile(
    r"\b(?:2160p|1080p|720p|480p|4k|uhd|hdr10\+?|hdr|dv|x264|x265|h\.?264|h\.?265|hevc|av1|"
    r"10bit|8bit|web[- ]?dl|webrip|bluray|bdrip|brrip|hdtv|dvdrip|remux|aac|ac3|eac3|dts|"
    r"truehd|atmos|flac|ddp?\d(?:\.\d)?|proper|repack|extended|unrated|subbed|dubbed)\b.*$",
    re.IGNORECASE,
)


def _log_stderr(msg: str) -> None:
    """Log OpenSubtitles diagnostics reliably to stderr."""
    log.warning("[OpenSubtitles] %s", msg)
    try:
        print(f"[OpenSubtitles] {msg}", file=sys.stderr, flush=True)
    except Exception:
        pass


def _ensure_thread_local_gai_hook() -> None:
    """Lazily wrap urllib3's allowed_gai_family so IPv4 fallback is thread-local."""
    global _ORIG_ALLOWED_GAI_FAMILY
    with _GAI_PATCH_LOCK:
        if _ORIG_ALLOWED_GAI_FAMILY is not None:
            return
        _ORIG_ALLOWED_GAI_FAMILY = _urllib3_conn.allowed_gai_family

        def _thread_aware_allowed_gai_family() -> socket.AddressFamily:
            if getattr(_THREAD_LOCAL, "force_ipv4", False):
                return socket.AF_INET
            return _ORIG_ALLOWED_GAI_FAMILY()

        _urllib3_conn.allowed_gai_family = _thread_aware_allowed_gai_family


def _request_with_ipv4_fallback(method: str, url: str, **kwargs: Any) -> requests.Response:
    """Execute a requests call, retrying once forced to IPv4 on connect/network failure."""
    req_fn = requests.get if method.upper() == "GET" else requests.post
    try:
        return req_fn(url, **kwargs)
    except (requests.exceptions.ConnectTimeout, requests.exceptions.ConnectionError) as exc:
        _log_stderr(
            f"{method.upper()} {url} failed ({type(exc).__name__}: {exc}); retrying with IPv4 only."
        )
        _ensure_thread_local_gai_hook()
        retry_kwargs = dict(kwargs)
        retry_kwargs["timeout"] = IPV4_FALLBACK_TIMEOUT
        prev = getattr(_THREAD_LOCAL, "force_ipv4", False)
        _THREAD_LOCAL.force_ipv4 = True
        try:
            return req_fn(url, **retry_kwargs)
        finally:
            _THREAD_LOCAL.force_ipv4 = prev


class OpenSubtitlesError(RuntimeError):
    """User-facing error raised on OpenSubtitles API or network failures."""


@dataclass(slots=True)
class OpenSubtitlesResult:
    file_id: int
    release: str
    language: str
    file_name: str
    download_count: int = 0
    fps: float = 0.0
    hearing_impaired: bool = False
    moviehash_match: bool = False
    ratings: float = 0.0
    uploader: str = ""


def parse_episode_query(raw_text: str | Path) -> tuple[str, int | None, int | None]:
    """Parse a filename or query string into (clean_title, season_number, episode_number).

    Examples:
        'The Mentalist (2008) - S06E01 - The Desert Rose' -> ('The Mentalist', 6, 1)
        'Show.2020.1x05.1080p.x265.mkv' -> ('Show', 1, 5)
        'Inception (2010) 1080p BluRay' -> ('Inception', None, None)
    """
    text = Path(raw_text).stem if isinstance(raw_text, Path) else str(raw_text or "")
    # Strip trailing video extension if user left it in the query text
    text = re.sub(r"\.(?:mkv|mp4|avi|mov|wmv|flv|webm|m4v|ts|m2ts)$", "", text.strip(), flags=re.IGNORECASE)
    spaced = text.replace(".", " ").replace("_", " ")

    match = _SXXEXX_RE.search(spaced) or _NXNN_RE.search(spaced)
    season: int | None = None
    episode: int | None = None
    title_part = spaced
    if match is not None:
        season = int(match.group("season"))
        episode = int(match.group("episode"))
        prefix = spaced[: match.start()].strip()
        if prefix:
            title_part = prefix

    # Remove parenthesized year like "(2008)" and trailing release noise / dashes
    title_part = _YEAR_PAREN_RE.sub(" ", title_part)
    title_part = _RELEASE_NOISE_RE.sub(" ", title_part)
    title_part = re.sub(r"[\s\-–—]+$", "", title_part)
    title_part = _SPACE_RE.sub(" ", title_part).strip(" -–—")
    # If stripping noise left empty text, fall back to readable original text
    if not title_part:
        title_part = _SPACE_RE.sub(" ", spaced).strip()
    return title_part, season, episode


def clean_search_query(video_path: str | Path) -> str:
    """Turn a video filename stem into a readable default search query."""
    stem = Path(video_path).stem
    spaced = stem.replace(".", " ").replace("_", " ")
    return _SPACE_RE.sub(" ", spaced).strip()


def compute_moviehash(file_path: str | Path) -> str | None:
    """Compute the standard OpenSubtitles 64-bit moviehash (16 hex chars)."""
    path = Path(file_path)
    try:
        file_size = path.stat().st_size
        if file_size < HASH_BLOCK_SIZE * 2:
            return None
        total = file_size
        fmt = f"<{HASH_BLOCK_SIZE // 8}Q"
        with path.open("rb") as fh:
            for chunk in struct.unpack(fmt, fh.read(HASH_BLOCK_SIZE)):
                total = (total + chunk) & _MASK_64
            fh.seek(max(0, file_size - HASH_BLOCK_SIZE))
            for chunk in struct.unpack(fmt, fh.read(HASH_BLOCK_SIZE)):
                total = (total + chunk) & _MASK_64
        return f"{total:016x}"
    except OSError as exc:
        log.debug("Could not compute moviehash for %s: %s", path, exc)
        return None


def _format_http_error(resp: requests.Response, context: str) -> str:
    detail = ""
    try:
        body = resp.json()
        if isinstance(body, dict):
            detail = str(body.get("message") or body.get("error") or "").strip()
    except ValueError:
        detail = ""

    code = resp.status_code
    reason = str(getattr(resp, "reason", "") or "").strip()
    status_label = f"HTTP {code} {reason}".strip()
    if detail:
        return f"{context} ({status_label}): {detail}"
    if code == 401:
        return f"{context} ({status_label}): Unauthorized — check your OpenSubtitles API key or credentials."
    if code == 403:
        return f"{context} ({status_label}): Forbidden — API key rejected or invalid User-Agent."
    if code == 406:
        return f"{context} ({status_label}): Daily download limit reached on OpenSubtitles."
    if code == 429:
        return f"{context} ({status_label}): Rate limited by OpenSubtitles. Please wait a moment and retry."
    return f"{context} failed ({status_label})."


class OpenSubtitlesClient:
    """Thin client for https://api.opensubtitles.com/api/v1."""

    def __init__(self, api_key: str, timeout: tuple[float, float] | float = DEFAULT_TIMEOUT) -> None:
        self._api_key = api_key.strip()
        self._timeout = timeout
        if not self._api_key:
            raise OpenSubtitlesError(
                "OpenSubtitles API key is not configured. Open Settings to add your API key."
            )

    def _headers(self, token: str | None = None, json_body: bool = False) -> dict[str, str]:
        headers = {
            "Api-Key": self._api_key,
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        }
        if json_body:
            headers["Content-Type"] = "application/json"
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def _execute_search(self, params: dict[str, Any]) -> list[OpenSubtitlesResult]:
        url = f"{API_BASE_URL}/subtitles"
        try:
            resp = _request_with_ipv4_fallback(
                "GET",
                url,
                headers=self._headers(),
                params=params,
                timeout=self._timeout,
            )
        except requests.RequestException as exc:
            _log_stderr(f"Search request error ({params}): {type(exc).__name__}: {exc}")
            raise OpenSubtitlesError(f"Network error while searching OpenSubtitles: {exc}") from exc

        if resp.status_code != 200:
            msg = _format_http_error(resp, "Search")
            _log_stderr(f"Search failed ({params}): {msg}")
            raise OpenSubtitlesError(msg)

        try:
            payload = resp.json()
        except ValueError as exc:
            _log_stderr(f"Search returned invalid JSON (HTTP {resp.status_code}): {exc}")
            raise OpenSubtitlesError("Invalid JSON response received from OpenSubtitles.") from exc

        items = payload.get("data") or []
        results: list[OpenSubtitlesResult] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            attrs = item.get("attributes") or {}
            files = attrs.get("files") or []
            if not files or not isinstance(files[0], dict):
                continue
            file_id = files[0].get("file_id")
            if not file_id:
                continue
            uploader_obj = attrs.get("uploader") or {}
            uploader_name = str(uploader_obj.get("name") or "") if isinstance(uploader_obj, dict) else ""
            results.append(
                OpenSubtitlesResult(
                    file_id=int(file_id),
                    release=str(attrs.get("release") or files[0].get("file_name") or f"Subtitle {file_id}"),
                    language=str(attrs.get("language") or params.get("languages") or "en"),
                    file_name=str(files[0].get("file_name") or ""),
                    download_count=int(attrs.get("download_count") or 0),
                    fps=float(attrs.get("fps") or 0.0),
                    hearing_impaired=bool(attrs.get("hearing_impaired")),
                    moviehash_match=bool(attrs.get("moviehash_match")),
                    ratings=float(attrs.get("ratings") or 0.0),
                    uploader=uploader_name,
                )
            )
        return results

    def search(
        self,
        query: str = "",
        languages: str = "en",
        moviehash: str | None = None,
        season_number: int | None = None,
        episode_number: int | None = None,
        page: int = 1,
        fallback_without_hash: bool = True,
    ) -> list[OpenSubtitlesResult]:
        params: dict[str, Any] = {"page": max(1, int(page))}
        raw_query = query.strip()
        clean_title = raw_query
        if raw_query and (season_number is None or episode_number is None):
            parsed_title, parsed_season, parsed_ep = parse_episode_query(raw_query)
            if parsed_season is not None and parsed_ep is not None:
                clean_title = parsed_title
                if season_number is None:
                    season_number = parsed_season
                if episode_number is None:
                    episode_number = parsed_ep

        clean_langs = ",".join(
            part.strip().lower() for part in str(languages or "").split(",") if part.strip()
        )
        if clean_title:
            params["query"] = clean_title
        if season_number is not None:
            params["season_number"] = int(season_number)
        if episode_number is not None:
            params["episode_number"] = int(episode_number)
        if clean_langs:
            params["languages"] = clean_langs
        if moviehash:
            params["moviehash"] = moviehash.strip().lower()
        if "query" not in params and "moviehash" not in params:
            raise OpenSubtitlesError("Enter a search query or enable moviehash matching.")

        results = self._execute_search(params)
        if not results and fallback_without_hash and "moviehash" in params and "query" in params:
            _log_stderr(
                f"0 results with moviehash={params['moviehash']}; retrying title search "
                f"(query={params['query']!r}, season={season_number}, episode={episode_number})."
            )
            fallback_params = {k: v for k, v in params.items() if k != "moviehash"}
            results = self._execute_search(fallback_params)
        return results

    def login(self, username: str, password: str) -> str:
        try:
            resp = _request_with_ipv4_fallback(
                "POST",
                f"{API_BASE_URL}/login",
                headers=self._headers(json_body=True),
                json={"username": username.strip(), "password": password},
                timeout=self._timeout,
            )
        except requests.RequestException as exc:
            _log_stderr(f"Login request error: {type(exc).__name__}: {exc}")
            raise OpenSubtitlesError(f"Network error during OpenSubtitles login: {exc}") from exc

        if resp.status_code != 200:
            msg = _format_http_error(resp, "Login")
            _log_stderr(f"Login failed: {msg}")
            raise OpenSubtitlesError(msg)
        try:
            data = resp.json()
        except ValueError as exc:
            _log_stderr(f"Login invalid JSON: {exc}")
            raise OpenSubtitlesError("Invalid JSON response during OpenSubtitles login.") from exc
        token = str(data.get("token") or "").strip()
        if not token:
            raise OpenSubtitlesError("OpenSubtitles login response did not include a token.")
        return token

    def download_subtitle(
        self,
        file_id: int,
        dest_path: Path,
        username: str = "",
        password: str = "",
    ) -> tuple[Path, int | None]:
        token: str | None = None
        if username.strip() and password:
            token = self.login(username, password)

        try:
            resp = _request_with_ipv4_fallback(
                "POST",
                f"{API_BASE_URL}/download",
                headers=self._headers(token=token, json_body=True),
                json={"file_id": int(file_id)},
                timeout=self._timeout,
            )
        except requests.RequestException as exc:
            _log_stderr(f"Download-link request error (file_id={file_id}): {type(exc).__name__}: {exc}")
            raise OpenSubtitlesError(f"Network error requesting download link: {exc}") from exc

        if resp.status_code != 200:
            msg = _format_http_error(resp, "Download")
            _log_stderr(f"Download link failed (file_id={file_id}): {msg}")
            raise OpenSubtitlesError(msg)

        try:
            data = resp.json()
        except ValueError as exc:
            _log_stderr(f"Download link invalid JSON: {exc}")
            raise OpenSubtitlesError("Invalid JSON response from OpenSubtitles download.") from exc

        link = str(data.get("link") or "").strip()
        if not link:
            raise OpenSubtitlesError("OpenSubtitles did not return a download link.")
        remaining = data.get("remaining")
        remaining_int = int(remaining) if isinstance(remaining, (int, float)) else None

        try:
            file_resp = _request_with_ipv4_fallback(
                "GET",
                link,
                headers={"User-Agent": USER_AGENT, "Accept": "*/*"},
                timeout=self._timeout,
            )
        except requests.RequestException as exc:
            _log_stderr(f"Subtitle file fetch error: {type(exc).__name__}: {exc}")
            raise OpenSubtitlesError(f"Network error downloading subtitle file: {exc}") from exc

        if file_resp.status_code != 200:
            msg = _format_http_error(file_resp, "Subtitle file download")
            _log_stderr(f"Subtitle file download failed: {msg}")
            raise OpenSubtitlesError(msg)

        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(file_resp.content)
        return dest_path, remaining_int


class OpenSubtitlesSearchWorker(QThread):
    """Background worker executing OpenSubtitles search without blocking UI."""

    results_ready = Signal(int, list)  # request_id, list[OpenSubtitlesResult]
    failed = Signal(int, str)  # request_id, error_message

    def __init__(
        self,
        request_id: int,
        api_key: str,
        query: str,
        languages: str,
        moviehash: str | None = None,
        season_number: int | None = None,
        episode_number: int | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.request_id = int(request_id)
        self._api_key = api_key
        self._query = query
        self._languages = languages
        self._moviehash = moviehash
        self._season_number = season_number
        self._episode_number = episode_number

    def run(self) -> None:
        emitted = False
        try:
            client = OpenSubtitlesClient(self._api_key)
            results = client.search(
                query=self._query,
                languages=self._languages,
                moviehash=self._moviehash,
                season_number=self._season_number,
                episode_number=self._episode_number,
            )
            emitted = True
            self.results_ready.emit(self.request_id, results)
        except OpenSubtitlesError as exc:
            emitted = True
            self.failed.emit(self.request_id, str(exc))
        except Exception as exc:
            _log_stderr(f"Unexpected search worker error: {type(exc).__name__}: {exc}")
            emitted = True
            self.failed.emit(self.request_id, f"Search failed: {exc}")
        finally:
            if not emitted:
                self.failed.emit(self.request_id, "Search aborted unexpectedly. Please retry.")


class OpenSubtitlesDownloadWorker(QThread):
    """Background worker downloading a subtitle file next to the video."""

    download_ready = Signal(int, str, object)  # request_id, saved_path, remaining (int | None)
    failed = Signal(int, str)  # request_id, error_message

    def __init__(
        self,
        request_id: int,
        api_key: str,
        file_id: int,
        dest_path: Path,
        username: str = "",
        password: str = "",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.request_id = int(request_id)
        self._api_key = api_key
        self._file_id = file_id
        self._dest_path = dest_path
        self._username = username
        self._password = password

    def run(self) -> None:
        emitted = False
        try:
            client = OpenSubtitlesClient(self._api_key)
            saved, remaining = client.download_subtitle(
                file_id=self._file_id,
                dest_path=self._dest_path,
                username=self._username,
                password=self._password,
            )
            emitted = True
            self.download_ready.emit(self.request_id, str(saved), remaining)
        except OpenSubtitlesError as exc:
            emitted = True
            self.failed.emit(self.request_id, str(exc))
        except Exception as exc:
            _log_stderr(f"Unexpected download worker error: {type(exc).__name__}: {exc}")
            emitted = True
            self.failed.emit(self.request_id, f"Download failed: {exc}")
        finally:
            if not emitted:
                self.failed.emit(self.request_id, "Download aborted unexpectedly. Please retry.")
