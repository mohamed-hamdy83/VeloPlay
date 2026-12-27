"""SQLite library database layer.

All write operations are owned by this QObject on the main GUI thread.
Background workers emit Qt signals wired to the slots below to prevent
'database is locked' errors.
"""

from __future__ import annotations

import logging
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, Signal, Slot

from src.config import get_db_path
from src.library.models import (
    WATCHED_THRESHOLD,
    FolderRecord,
    RootFolderRecord,
    VideoRecord,
    normalize_fs_path,
)

log = logging.getLogger(__name__)

_NATURAL_SPLIT_RE = re.compile(r"(\d+)")


def _natural_key(text: str) -> list[Any]:
    parts = _NATURAL_SPLIT_RE.split(text.casefold())
    return [int(p) if p.isdigit() else p for p in parts]


def _is_under_root(candidate: str, root: str) -> bool:
    """Return True if candidate path is inside (or equal to) root on Windows."""
    try:
        cand_norm = os.path.normcase(os.path.normpath(candidate))
        root_norm = os.path.normcase(os.path.normpath(root))
        return os.path.commonpath([cand_norm, root_norm]) == root_norm
    except ValueError:
        return False


class LibraryDatabase(QObject):
    """Main-thread SQLite repository with signal/slot write routing."""

    library_changed = Signal()
    folders_changed = Signal()
    video_updated = Signal(int)  # video_id
    roots_changed = Signal()
    metadata_needed = Signal(list)  # list[tuple[path, need_probe, need_thumb]]

    def __init__(self, db_path: Path | str | None = None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._db_path = Path(db_path) if db_path is not None else get_db_path()
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self._db_path), check_same_thread=True)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA busy_timeout = 5000")
        self._init_schema()

    @property
    def db_path(self) -> Path:
        return self._db_path

    def _init_schema(self) -> None:
        with self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS root_folders (
                    id INTEGER PRIMARY KEY,
                    path TEXT UNIQUE,
                    added_at INTEGER
                );

                CREATE TABLE IF NOT EXISTS folders (
                    id INTEGER PRIMARY KEY,
                    path TEXT UNIQUE,
                    name TEXT,
                    is_hidden INTEGER DEFAULT 0,
                    last_played_video_id INTEGER,
                    last_played_at INTEGER
                );

                CREATE TABLE IF NOT EXISTS videos (
                    id INTEGER PRIMARY KEY,
                    folder_id INTEGER,
                    path TEXT UNIQUE,
                    filename TEXT,
                    duration_ms INTEGER,
                    file_size INTEGER,
                    width INTEGER,
                    height INTEGER,
                    added_at INTEGER,
                    last_position_ms INTEGER DEFAULT 0,
                    is_watched INTEGER DEFAULT 0,
                    last_played_at INTEGER,
                    audio_delay_ms INTEGER DEFAULT 0,
                    sub_delay_ms INTEGER DEFAULT 0,
                    thumb_path TEXT,
                    FOREIGN KEY (folder_id) REFERENCES folders(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS settings (
                    key PRIMARY KEY,
                    value TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_videos_folder_id
                    ON videos(folder_id);
                CREATE INDEX IF NOT EXISTS idx_videos_last_played_at
                    ON videos(last_played_at);
                CREATE INDEX IF NOT EXISTS idx_folders_last_played_at
                    ON folders(last_played_at);
                """
            )

    # ------------------------------------------------------------------
    # Settings
    # ------------------------------------------------------------------
    def get_setting(self, key: str, default: str = "") -> str:
        row = self._conn.execute(
            "SELECT value FROM settings WHERE key = ?",
            (key,),
        ).fetchone()
        return str(row["value"]) if row and row["value"] is not None else default

    @Slot(str, str)
    def set_setting(self, key: str, value: str) -> None:
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO settings (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, value),
            )

    # ------------------------------------------------------------------
    # Root Folders
    # ------------------------------------------------------------------
    def get_root_folders(self) -> list[RootFolderRecord]:
        rows = self._conn.execute(
            "SELECT id, path, added_at FROM root_folders ORDER BY path COLLATE NOCASE ASC"
        ).fetchall()
        return [
            RootFolderRecord(id=int(r["id"]), path=str(r["path"]), added_at=int(r["added_at"] or 0))
            for r in rows
        ]

    def add_root_folder(self, path: str) -> int | None:
        norm = normalize_fs_path(path)
        now = int(time.time())
        existing = self._conn.execute(
            "SELECT id FROM root_folders WHERE path = ? COLLATE NOCASE",
            (norm,),
        ).fetchone()
        if existing:
            return int(existing["id"])
        with self._conn:
            cur = self._conn.execute(
                "INSERT INTO root_folders (path, added_at) VALUES (?, ?)",
                (norm, now),
            )
            root_id = int(cur.lastrowid)
        self.roots_changed.emit()
        return root_id

    def remove_root_folder(self, root_id: int) -> None:
        row = self._conn.execute(
            "SELECT path FROM root_folders WHERE id = ?",
            (root_id,),
        ).fetchone()
        if not row:
            return
        removed_path = str(row["path"])
        with self._conn:
            self._conn.execute("DELETE FROM root_folders WHERE id = ?", (root_id,))
            remaining_roots = [
                str(r["path"])
                for r in self._conn.execute("SELECT path FROM root_folders").fetchall()
            ]
            folder_rows = self._conn.execute("SELECT id, path FROM folders").fetchall()
            for frow in folder_rows:
                fpath = str(frow["path"])
                if _is_under_root(fpath, removed_path) and not any(
                    _is_under_root(fpath, other) for other in remaining_roots
                ):
                    self._conn.execute("DELETE FROM folders WHERE id = ?", (int(frow["id"]),))
        self.roots_changed.emit()
        self.library_changed.emit()

    def is_path_under_any_root(self, path: str) -> bool:
        return any(_is_under_root(path, root.path) for root in self.get_root_folders())

    # ------------------------------------------------------------------
    # Scan & Background Worker Write Slots (Main Thread)
    # ------------------------------------------------------------------
    @Slot(str, list)
    def apply_scan_results(self, root_path: str, discovered_videos: list[dict[str, Any]]) -> None:
        """Upsert discovered folders/videos for a root and prune deleted entries."""
        norm_root = normalize_fs_path(root_path)
        now = int(time.time())
        changed = False
        needs_meta: list[tuple[str, bool, bool]] = []

        discovered_by_key: dict[str, dict[str, Any]] = {}
        for item in discovered_videos:
            vpath = normalize_fs_path(item["path"])
            discovered_by_key[os.path.normcase(vpath)] = {
                "path": vpath,
                "folder_path": normalize_fs_path(item["folder_path"]),
                "folder_name": str(item["folder_name"]),
                "filename": str(item["filename"]),
                "file_size": int(item.get("file_size", 0)),
                "added_at": int(item.get("added_at", now)),
            }

        with self._conn:
            # Build folder map keyed case-insensitively
            existing_folders = {
                os.path.normcase(str(r["path"])): int(r["id"])
                for r in self._conn.execute("SELECT id, path FROM folders").fetchall()
            }

            folder_ids_needed: dict[str, int] = {}
            for item in discovered_by_key.values():
                fkey = os.path.normcase(item["folder_path"])
                if fkey in folder_ids_needed:
                    continue
                if fkey in existing_folders:
                    folder_ids_needed[fkey] = existing_folders[fkey]
                else:
                    cur = self._conn.execute(
                        """
                        INSERT INTO folders (path, name, is_hidden)
                        VALUES (?, ?, 0)
                        """,
                        (item["folder_path"], item["folder_name"]),
                    )
                    fid = int(cur.lastrowid)
                    existing_folders[fkey] = fid
                    folder_ids_needed[fkey] = fid
                    changed = True

            existing_videos = self._conn.execute(
                """
                SELECT id, folder_id, path, filename, file_size,
                       duration_ms, width, height, thumb_path
                FROM videos
                """
            ).fetchall()
            existing_by_key: dict[str, sqlite3.Row] = {
                os.path.normcase(str(r["path"])): r for r in existing_videos
            }

            # Upsert discovered videos
            for vkey, item in discovered_by_key.items():
                fid = folder_ids_needed[os.path.normcase(item["folder_path"])]
                prev = existing_by_key.get(vkey)
                if prev is None:
                    self._conn.execute(
                        """
                        INSERT INTO videos (
                            folder_id, path, filename, duration_ms, file_size,
                            width, height, added_at, last_position_ms, is_watched
                        )
                        VALUES (?, ?, ?, 0, ?, 0, 0, ?, 0, 0)
                        """,
                        (fid, item["path"], item["filename"], item["file_size"], item["added_at"]),
                    )
                    needs_meta.append((item["path"], True, True))
                    changed = True
                else:
                    size_changed = int(prev["file_size"] or 0) != item["file_size"]
                    if (
                        int(prev["folder_id"] or 0) != fid
                        or str(prev["filename"] or "") != item["filename"]
                        or size_changed
                        or str(prev["path"] or "") != item["path"]
                    ):
                        self._conn.execute(
                            """
                            UPDATE videos
                            SET folder_id = ?, path = ?, filename = ?, file_size = ?
                            WHERE id = ?
                            """,
                            (fid, item["path"], item["filename"], item["file_size"], int(prev["id"])),
                        )
                        changed = True

                    need_probe = size_changed or not prev["duration_ms"] or not prev["width"]
                    thumb_path = prev["thumb_path"]
                    need_thumb = not thumb_path or not Path(str(thumb_path)).is_file()
                    if need_probe or need_thumb:
                        needs_meta.append((item["path"], need_probe, need_thumb))

            # Prune missing videos strictly under this root
            affected_folder_ids: set[int] = set()
            for vkey, prev in existing_by_key.items():
                vpath = str(prev["path"])
                if _is_under_root(vpath, norm_root) and vkey not in discovered_by_key:
                    affected_folder_ids.add(int(prev["folder_id"]))
                    self._conn.execute("DELETE FROM videos WHERE id = ?", (int(prev["id"]),))
                    changed = True

            # Refresh last_played_video_id / drop empty folders under this root
            for fid in affected_folder_ids:
                self._repair_folder_last_played(fid)

            empty_rows = self._conn.execute(
                """
                SELECT f.id, f.path
                FROM folders f
                LEFT JOIN videos v ON v.folder_id = f.id
                WHERE v.id IS NULL
                """
            ).fetchall()
            for erow in empty_rows:
                if _is_under_root(str(erow["path"]), norm_root):
                    self._conn.execute("DELETE FROM folders WHERE id = ?", (int(erow["id"]),))
                    changed = True

        if changed:
            self.library_changed.emit()
        if needs_meta:
            self.metadata_needed.emit(needs_meta)

    @Slot(str)
    def register_external_video(self, video_path: str) -> VideoRecord | None:
        """Immediately ensure an external video and its parent folder exist in SQLite.

        Safe for File Explorer / CLI / IPC launches: guarantees Last Played and
        exact resume timestamps can be persisted before background scanning completes.
        """
        target = Path(video_path)
        if not target.is_file():
            return None
        norm_video = normalize_fs_path(target)
        norm_folder = normalize_fs_path(target.parent)
        folder_name = Path(norm_folder).name or norm_folder
        filename = Path(norm_video).name
        try:
            st = os.stat(norm_video)
            file_size = int(st.st_size)
            added_at = int(st.st_ctime or st.st_mtime)
        except OSError:
            return None

        changed = False
        needs_meta: list[tuple[str, bool, bool]] = []
        with self._conn:
            frow = self._conn.execute(
                "SELECT id FROM folders WHERE path = ? COLLATE NOCASE",
                (norm_folder,),
            ).fetchone()
            if frow:
                folder_id = int(frow["id"])
            else:
                cur = self._conn.execute(
                    "INSERT INTO folders (path, name, is_hidden) VALUES (?, ?, 0)",
                    (norm_folder, folder_name),
                )
                folder_id = int(cur.lastrowid)
                changed = True

            vrow = self._conn.execute(
                """
                SELECT id, duration_ms, width, thumb_path, file_size
                FROM videos
                WHERE path = ? COLLATE NOCASE
                """,
                (norm_video,),
            ).fetchone()
            if vrow is None:
                self._conn.execute(
                    """
                    INSERT INTO videos (
                        folder_id, path, filename, duration_ms, file_size,
                        width, height, added_at, last_position_ms, is_watched
                    )
                    VALUES (?, ?, ?, 0, ?, 0, 0, ?, 0, 0)
                    """,
                    (folder_id, norm_video, filename, file_size, added_at),
                )
                needs_meta.append((norm_video, True, True))
                changed = True
            else:
                size_changed = int(vrow["file_size"] or 0) != file_size
                if size_changed:
                    self._conn.execute(
                        "UPDATE videos SET file_size = ? WHERE id = ?",
                        (file_size, int(vrow["id"])),
                    )
                    changed = True
                need_probe = size_changed or not vrow["duration_ms"] or not vrow["width"]
                thumb_path = vrow["thumb_path"]
                need_thumb = not thumb_path or not Path(str(thumb_path)).is_file()
                if need_probe or need_thumb:
                    needs_meta.append((norm_video, need_probe, need_thumb))

        if changed:
            self.library_changed.emit()
        if needs_meta:
            self.metadata_needed.emit(needs_meta)
        return self.get_video_by_path(norm_video)

    @Slot(str, list)
    def apply_single_folder_results(
        self, folder_path: str, discovered_videos: list[dict[str, Any]]
    ) -> None:
        """Upsert videos discovered in one immediate folder (non-recursive) without touching subfolders."""
        norm_folder = normalize_fs_path(folder_path)
        folder_name = Path(norm_folder).name or norm_folder
        now = int(time.time())
        changed = False
        needs_meta: list[tuple[str, bool, bool]] = []

        discovered_by_key: dict[str, dict[str, Any]] = {}
        for item in discovered_videos:
            vpath = normalize_fs_path(item["path"])
            discovered_by_key[os.path.normcase(vpath)] = {
                "path": vpath,
                "filename": str(item["filename"]),
                "file_size": int(item.get("file_size", 0)),
                "added_at": int(item.get("added_at", now)),
            }

        if not discovered_by_key:
            return

        with self._conn:
            frow = self._conn.execute(
                "SELECT id FROM folders WHERE path = ? COLLATE NOCASE",
                (norm_folder,),
            ).fetchone()
            if frow:
                folder_id = int(frow["id"])
            else:
                cur = self._conn.execute(
                    "INSERT INTO folders (path, name, is_hidden) VALUES (?, ?, 0)",
                    (norm_folder, folder_name),
                )
                folder_id = int(cur.lastrowid)
                changed = True

            existing_rows = self._conn.execute(
                """
                SELECT id, path, filename, file_size, duration_ms, width, thumb_path
                FROM videos
                WHERE folder_id = ?
                """,
                (folder_id,),
            ).fetchall()
            existing_by_key = {
                os.path.normcase(str(r["path"])): r for r in existing_rows
            }

            for vkey, item in discovered_by_key.items():
                prev = existing_by_key.get(vkey)
                if prev is None:
                    self._conn.execute(
                        """
                        INSERT INTO videos (
                            folder_id, path, filename, duration_ms, file_size,
                            width, height, added_at, last_position_ms, is_watched
                        )
                        VALUES (?, ?, ?, 0, ?, 0, 0, ?, 0, 0)
                        """,
                        (folder_id, item["path"], item["filename"], item["file_size"], item["added_at"]),
                    )
                    needs_meta.append((item["path"], True, True))
                    changed = True
                else:
                    size_changed = int(prev["file_size"] or 0) != item["file_size"]
                    if (
                        str(prev["filename"] or "") != item["filename"]
                        or size_changed
                        or str(prev["path"] or "") != item["path"]
                    ):
                        self._conn.execute(
                            "UPDATE videos SET path = ?, filename = ?, file_size = ? WHERE id = ?",
                            (item["path"], item["filename"], item["file_size"], int(prev["id"])),
                        )
                        changed = True
                    need_probe = size_changed or not prev["duration_ms"] or not prev["width"]
                    thumb_path = prev["thumb_path"]
                    need_thumb = not thumb_path or not Path(str(thumb_path)).is_file()
                    if need_probe or need_thumb:
                        needs_meta.append((item["path"], need_probe, need_thumb))

        if changed:
            self.library_changed.emit()
        if needs_meta:
            self.metadata_needed.emit(needs_meta)

    @Slot(str, int, int, int, int)
    def on_metadata_ready(
        self, path: str, duration_ms: int, width: int, height: int, file_size: int
    ) -> None:
        norm = normalize_fs_path(path)
        row = self._conn.execute(
            "SELECT id, duration_ms, width, height, file_size FROM videos WHERE path = ? COLLATE NOCASE",
            (norm,),
        ).fetchone()
        if not row:
            return
        new_dur = int(duration_ms) if duration_ms > 0 else int(row["duration_ms"] or 0)
        new_w = int(width) if width > 0 else int(row["width"] or 0)
        new_h = int(height) if height > 0 else int(row["height"] or 0)
        new_size = int(file_size) if file_size > 0 else int(row["file_size"] or 0)
        with self._conn:
            self._conn.execute(
                """
                UPDATE videos
                SET duration_ms = ?, width = ?, height = ?, file_size = ?
                WHERE id = ?
                """,
                (new_dur, new_w, new_h, new_size, int(row["id"])),
            )
        self.video_updated.emit(int(row["id"]))

    @Slot(str, str)
    def on_thumbnail_ready(self, path: str, thumb_path: str) -> None:
        norm = normalize_fs_path(path)
        row = self._conn.execute(
            "SELECT id FROM videos WHERE path = ? COLLATE NOCASE",
            (norm,),
        ).fetchone()
        if not row:
            return
        with self._conn:
            self._conn.execute(
                "UPDATE videos SET thumb_path = ? WHERE id = ?",
                (thumb_path, int(row["id"])),
            )
        self.video_updated.emit(int(row["id"]))

    # ------------------------------------------------------------------
    # Playback Progress & Watched State
    # ------------------------------------------------------------------
    @Slot(str, int, int)
    def on_playback_progress(self, path: str, position_ms: int, duration_ms: int) -> None:
        """Persist resume timestamp, watched flag (>=90%), and folder Last Played."""
        if not path:
            return
        norm = normalize_fs_path(path)
        row = self._conn.execute(
            """
            SELECT id, folder_id, duration_ms, is_watched
            FROM videos
            WHERE path = ? COLLATE NOCASE
            """,
            (norm,),
        ).fetchone()
        if not row:
            return

        video_id = int(row["id"])
        folder_id = int(row["folder_id"])
        eff_duration = int(duration_ms) if duration_ms > 0 else int(row["duration_ms"] or 0)
        pos_ms = max(0, int(position_ms))
        if eff_duration > 0:
            pos_ms = min(pos_ms, eff_duration)

        is_watched = int(row["is_watched"] or 0)
        if eff_duration > 0 and (pos_ms / eff_duration) >= WATCHED_THRESHOLD:
            is_watched = 1

        now = int(time.time())
        with self._conn:
            self._conn.execute(
                """
                UPDATE videos
                SET last_position_ms = ?,
                    duration_ms = CASE WHEN ? > 0 THEN ? ELSE duration_ms END,
                    is_watched = ?,
                    last_played_at = ?
                WHERE id = ?
                """,
                (pos_ms, eff_duration, eff_duration, is_watched, now, video_id),
            )
            self._conn.execute(
                """
                UPDATE folders
                SET last_played_video_id = ?, last_played_at = ?
                WHERE id = ?
                """,
                (video_id, now, folder_id),
            )
        self.video_updated.emit(video_id)
        self.folders_changed.emit()

    def mark_video_played(self, path: str) -> None:
        """Immediately record a video as the folder's Last Played item."""
        norm = normalize_fs_path(path)
        row = self._conn.execute(
            "SELECT id, folder_id FROM videos WHERE path = ? COLLATE NOCASE",
            (norm,),
        ).fetchone()
        if not row:
            return
        now = int(time.time())
        with self._conn:
            self._conn.execute(
                "UPDATE videos SET last_played_at = ? WHERE id = ?",
                (now, int(row["id"])),
            )
            self._conn.execute(
                "UPDATE folders SET last_played_video_id = ?, last_played_at = ? WHERE id = ?",
                (int(row["id"]), now, int(row["folder_id"])),
            )
        self.folders_changed.emit()

    @Slot(str, int)
    def on_audio_delay_changed(self, path: str, delay_ms: int) -> None:
        """Persist per-video audio sync delay in milliseconds."""
        if not path:
            return
        norm = normalize_fs_path(path)
        row = self._conn.execute(
            "SELECT id FROM videos WHERE path = ? COLLATE NOCASE",
            (norm,),
        ).fetchone()
        if not row:
            return
        with self._conn:
            self._conn.execute(
                "UPDATE videos SET audio_delay_ms = ? WHERE id = ?",
                (int(delay_ms), int(row["id"])),
            )
        self.video_updated.emit(int(row["id"]))

    @Slot(str, int)
    def on_sub_delay_changed(self, path: str, delay_ms: int) -> None:
        """Persist per-video subtitle sync delay in milliseconds."""
        if not path:
            return
        norm = normalize_fs_path(path)
        row = self._conn.execute(
            "SELECT id FROM videos WHERE path = ? COLLATE NOCASE",
            (norm,),
        ).fetchone()
        if not row:
            return
        with self._conn:
            self._conn.execute(
                "UPDATE videos SET sub_delay_ms = ? WHERE id = ?",
                (int(delay_ms), int(row["id"])),
            )
        self.video_updated.emit(int(row["id"]))

    @Slot(int, bool)
    def set_video_watched(self, video_id: int, watched: bool) -> None:
        with self._conn:
            if watched:
                self._conn.execute(
                    """
                    UPDATE videos
                    SET is_watched = 1,
                        last_position_ms = CASE WHEN duration_ms > 0 THEN duration_ms ELSE last_position_ms END
                    WHERE id = ?
                    """,
                    (video_id,),
                )
            else:
                self._conn.execute(
                    "UPDATE videos SET is_watched = 0, last_position_ms = 0 WHERE id = ?",
                    (video_id,),
                )
        self.video_updated.emit(video_id)
        self.folders_changed.emit()

    @Slot(int, bool)
    def set_folder_all_watched(self, folder_id: int, watched: bool) -> None:
        with self._conn:
            if watched:
                self._conn.execute(
                    """
                    UPDATE videos
                    SET is_watched = 1,
                        last_position_ms = CASE WHEN duration_ms > 0 THEN duration_ms ELSE last_position_ms END
                    WHERE folder_id = ?
                    """,
                    (folder_id,),
                )
            else:
                self._conn.execute(
                    "UPDATE videos SET is_watched = 0, last_position_ms = 0 WHERE folder_id = ?",
                    (folder_id,),
                )
        self.library_changed.emit()

    @Slot(int, bool)
    def set_folder_hidden(self, folder_id: int, hidden: bool) -> None:
        with self._conn:
            self._conn.execute(
                "UPDATE folders SET is_hidden = ? WHERE id = ?",
                (1 if hidden else 0, folder_id),
            )
        self.library_changed.emit()

    # ------------------------------------------------------------------
    # Rename / Delete Mutations
    # ------------------------------------------------------------------
    @Slot(int, str, str)
    def rename_video(self, video_id: int, new_path: str, new_filename: str) -> None:
        norm = normalize_fs_path(new_path)
        with self._conn:
            self._conn.execute(
                "UPDATE videos SET path = ?, filename = ? WHERE id = ?",
                (norm, new_filename, video_id),
            )
        self.video_updated.emit(video_id)
        self.folders_changed.emit()

    @Slot(int)
    def delete_video_record(self, video_id: int) -> None:
        row = self._conn.execute(
            "SELECT folder_id FROM videos WHERE id = ?",
            (video_id,),
        ).fetchone()
        if not row:
            return
        folder_id = int(row["folder_id"])
        with self._conn:
            self._conn.execute("DELETE FROM videos WHERE id = ?", (video_id,))
            self._repair_folder_last_played(folder_id)
            remaining = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM videos WHERE folder_id = ?",
                (folder_id,),
            ).fetchone()
            if remaining and int(remaining["cnt"]) == 0:
                self._conn.execute("DELETE FROM folders WHERE id = ?", (folder_id,))
        self.library_changed.emit()

    def _repair_folder_last_played(self, folder_id: int) -> None:
        frow = self._conn.execute(
            "SELECT last_played_video_id FROM folders WHERE id = ?",
            (folder_id,),
        ).fetchone()
        if not frow or frow["last_played_video_id"] is None:
            return
        exists = self._conn.execute(
            "SELECT 1 FROM videos WHERE id = ? AND folder_id = ?",
            (int(frow["last_played_video_id"]), folder_id),
        ).fetchone()
        if exists:
            return
        fallback = self._conn.execute(
            """
            SELECT id, last_played_at
            FROM videos
            WHERE folder_id = ? AND last_played_at IS NOT NULL
            ORDER BY last_played_at DESC
            LIMIT 1
            """,
            (folder_id,),
        ).fetchone()
        if fallback:
            self._conn.execute(
                "UPDATE folders SET last_played_video_id = ?, last_played_at = ? WHERE id = ?",
                (int(fallback["id"]), int(fallback["last_played_at"]), folder_id),
            )
        else:
            self._conn.execute(
                "UPDATE folders SET last_played_video_id = NULL, last_played_at = NULL WHERE id = ?",
                (folder_id,),
            )

    # ------------------------------------------------------------------
    # Queries
    # ------------------------------------------------------------------
    def _row_to_video(self, row: sqlite3.Row) -> VideoRecord:
        keys = row.keys()
        return VideoRecord(
            id=int(row["id"]),
            folder_id=int(row["folder_id"]),
            path=str(row["path"]),
            filename=str(row["filename"]),
            duration_ms=int(row["duration_ms"] or 0),
            file_size=int(row["file_size"] or 0),
            width=int(row["width"] or 0),
            height=int(row["height"] or 0),
            added_at=int(row["added_at"] or 0),
            last_position_ms=int(row["last_position_ms"] or 0),
            is_watched=bool(row["is_watched"]),
            last_played_at=int(row["last_played_at"]) if row["last_played_at"] is not None else None,
            audio_delay_ms=int(row["audio_delay_ms"] or 0),
            sub_delay_ms=int(row["sub_delay_ms"] or 0),
            thumb_path=str(row["thumb_path"]) if row["thumb_path"] else None,
            folder_name=str(row["folder_name"]) if "folder_name" in keys and row["folder_name"] else "",
            folder_path=str(row["folder_path"]) if "folder_path" in keys and row["folder_path"] else "",
        )

    def get_most_recent_folder_id(self, include_hidden: bool = False) -> int | None:
        where_clause = "" if include_hidden else "WHERE is_hidden = 0"
        row = self._conn.execute(
            f"""
            SELECT id FROM folders
            {where_clause}
            {"AND" if where_clause else "WHERE"} last_played_at IS NOT NULL
            ORDER BY last_played_at DESC
            LIMIT 1
            """
        ).fetchone()
        return int(row["id"]) if row else None

    def get_hidden_folders(self) -> list[FolderRecord]:
        """Return all folders currently marked is_hidden = 1 (including empty folders)."""
        rows = self._conn.execute(
            """
            SELECT
                f.id, f.path, f.name, f.is_hidden, f.last_played_video_id, f.last_played_at,
                COUNT(v.id) AS video_count
            FROM folders f
            LEFT JOIN videos v ON v.folder_id = f.id
            WHERE f.is_hidden = 1
            GROUP BY f.id
            ORDER BY f.name COLLATE NOCASE ASC
            """
        ).fetchall()
        return [
            FolderRecord(
                id=int(r["id"]),
                path=str(r["path"]),
                name=str(r["name"]),
                is_hidden=True,
                last_played_video_id=(
                    int(r["last_played_video_id"]) if r["last_played_video_id"] is not None else None
                ),
                last_played_at=int(r["last_played_at"]) if r["last_played_at"] is not None else None,
                video_count=int(r["video_count"] or 0),
            )
            for r in rows
        ]

    def get_folders(
        self,
        include_hidden: bool = False,
        search: str = "",
        sort_field: str = "name",
        sort_desc: bool = False,
    ) -> list[FolderRecord]:
        where_parts: list[str] = []
        params: list[Any] = []
        if not include_hidden:
            where_parts.append("f.is_hidden = 0")

        where_sql = f"WHERE {' AND '.join(where_parts)}" if where_parts else ""
        rows = self._conn.execute(
            f"""
            SELECT
                f.id, f.path, f.name, f.is_hidden, f.last_played_video_id, f.last_played_at,
                COUNT(v.id) AS video_count,
                COALESCE(SUM(CASE WHEN v.is_watched = 1 THEN 1 ELSE 0 END), 0) AS watched_count,
                COALESCE(SUM(COALESCE(v.duration_ms, 0)), 0) AS total_duration_ms,
                COALESCE(SUM(COALESCE(v.file_size, 0)), 0) AS total_size,
                COALESCE(MAX(COALESCE(v.added_at, 0)), 0) AS latest_added_at,
                lp.filename AS lp_filename,
                lp.last_position_ms AS lp_pos_ms,
                lp.duration_ms AS lp_dur_ms,
                lp.is_watched AS lp_watched,
                COALESCE(
                    lp.thumb_path,
                    (SELECT v2.thumb_path FROM videos v2
                     WHERE v2.folder_id = f.id AND v2.thumb_path IS NOT NULL AND v2.thumb_path != ''
                     ORDER BY v2.filename COLLATE NOCASE ASC LIMIT 1)
                ) AS preview_thumb_path
            FROM folders f
            LEFT JOIN videos v ON v.folder_id = f.id
            LEFT JOIN videos lp ON lp.id = f.last_played_video_id
            {where_sql}
            GROUP BY f.id
            HAVING video_count > 0
            """,
            params,
        ).fetchall()

        folders = [
            FolderRecord(
                id=int(r["id"]),
                path=str(r["path"]),
                name=str(r["name"]),
                is_hidden=bool(r["is_hidden"]),
                last_played_video_id=(
                    int(r["last_played_video_id"]) if r["last_played_video_id"] is not None else None
                ),
                last_played_at=int(r["last_played_at"]) if r["last_played_at"] is not None else None,
                video_count=int(r["video_count"] or 0),
                watched_count=int(r["watched_count"] or 0),
                total_duration_ms=int(r["total_duration_ms"] or 0),
                total_size=int(r["total_size"] or 0),
                latest_added_at=int(r["latest_added_at"] or 0),
                preview_thumb_path=str(r["preview_thumb_path"]) if r["preview_thumb_path"] else None,
                last_played_video_name=str(r["lp_filename"]) if r["lp_filename"] else None,
                last_played_position_ms=int(r["lp_pos_ms"] or 0),
                last_played_duration_ms=int(r["lp_dur_ms"] or 0),
                last_played_is_watched=bool(r["lp_watched"]),
            )
            for r in rows
        ]

        query = search.strip().casefold()
        if query:
            matching_folder_ids = {
                int(r["folder_id"])
                for r in self._conn.execute(
                    "SELECT DISTINCT folder_id FROM videos WHERE LOWER(filename) LIKE ?",
                    (f"%{query}%",),
                ).fetchall()
            }
            folders = [
                f
                for f in folders
                if query in f.name.casefold()
                or query in f.path.casefold()
                or f.id in matching_folder_ids
            ]

        if sort_field == "date_added":
            folders.sort(key=lambda f: f.latest_added_at, reverse=sort_desc)
        elif sort_field == "duration":
            folders.sort(key=lambda f: f.total_duration_ms, reverse=sort_desc)
        elif sort_field == "size":
            folders.sort(key=lambda f: f.total_size, reverse=sort_desc)
        elif sort_field == "last_played":
            folders.sort(key=lambda f: (f.last_played_at or 0, _natural_key(f.name)), reverse=sort_desc)
        else:
            folders.sort(key=lambda f: _natural_key(f.name), reverse=sort_desc)
        return folders

    def get_folder_by_id(self, folder_id: int) -> FolderRecord | None:
        row = self._conn.execute(
            """
            SELECT
                f.id, f.path, f.name, f.is_hidden, f.last_played_video_id, f.last_played_at,
                COUNT(v.id) AS video_count,
                COALESCE(SUM(CASE WHEN v.is_watched = 1 THEN 1 ELSE 0 END), 0) AS watched_count,
                COALESCE(SUM(COALESCE(v.duration_ms, 0)), 0) AS total_duration_ms,
                COALESCE(SUM(COALESCE(v.file_size, 0)), 0) AS total_size,
                COALESCE(MAX(COALESCE(v.added_at, 0)), 0) AS latest_added_at,
                lp.filename AS lp_filename,
                lp.last_position_ms AS lp_pos_ms,
                lp.duration_ms AS lp_dur_ms,
                lp.is_watched AS lp_watched,
                lp.thumb_path AS preview_thumb_path
            FROM folders f
            LEFT JOIN videos v ON v.folder_id = f.id
            LEFT JOIN videos lp ON lp.id = f.last_played_video_id
            WHERE f.id = ?
            GROUP BY f.id
            """,
            (folder_id,),
        ).fetchone()
        if not row:
            return None
        return FolderRecord(
            id=int(row["id"]),
            path=str(row["path"]),
            name=str(row["name"]),
            is_hidden=bool(row["is_hidden"]),
            last_played_video_id=(
                int(row["last_played_video_id"]) if row["last_played_video_id"] is not None else None
            ),
            last_played_at=int(row["last_played_at"]) if row["last_played_at"] is not None else None,
            video_count=int(row["video_count"] or 0),
            watched_count=int(row["watched_count"] or 0),
            total_duration_ms=int(row["total_duration_ms"] or 0),
            total_size=int(row["total_size"] or 0),
            latest_added_at=int(row["latest_added_at"] or 0),
            preview_thumb_path=str(row["preview_thumb_path"]) if row["preview_thumb_path"] else None,
            last_played_video_name=str(row["lp_filename"]) if row["lp_filename"] else None,
            last_played_position_ms=int(row["lp_pos_ms"] or 0),
            last_played_duration_ms=int(row["lp_dur_ms"] or 0),
            last_played_is_watched=bool(row["lp_watched"]),
        )

    def get_videos_in_folder(
        self,
        folder_id: int,
        search: str = "",
        sort_field: str = "name",
        sort_desc: bool = False,
    ) -> list[VideoRecord]:
        rows = self._conn.execute(
            """
            SELECT v.*, f.name AS folder_name, f.path AS folder_path
            FROM videos v
            JOIN folders f ON f.id = v.folder_id
            WHERE v.folder_id = ?
            """,
            (folder_id,),
        ).fetchall()
        videos = [self._row_to_video(r) for r in rows]

        query = search.strip().casefold()
        if query:
            videos = [v for v in videos if query in v.filename.casefold()]

        return self._sort_videos(videos, sort_field, sort_desc)

    def get_continue_watching(self, limit: int = 20, include_hidden: bool = False) -> list[VideoRecord]:
        hidden_clause = "" if include_hidden else "AND f.is_hidden = 0"
        rows = self._conn.execute(
            f"""
            SELECT v.*, f.name AS folder_name, f.path AS folder_path
            FROM videos v
            JOIN folders f ON f.id = v.folder_id
            WHERE v.is_watched = 0
              AND v.last_position_ms > 0
              AND v.last_played_at IS NOT NULL
              {hidden_clause}
            ORDER BY v.last_played_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [self._row_to_video(r) for r in rows]

    def get_video_by_path(self, path: str) -> VideoRecord | None:
        norm = normalize_fs_path(path)
        row = self._conn.execute(
            """
            SELECT v.*, f.name AS folder_name, f.path AS folder_path
            FROM videos v
            JOIN folders f ON f.id = v.folder_id
            WHERE v.path = ? COLLATE NOCASE
            """,
            (norm,),
        ).fetchone()
        return self._row_to_video(row) if row else None

    def get_video_by_id(self, video_id: int) -> VideoRecord | None:
        row = self._conn.execute(
            """
            SELECT v.*, f.name AS folder_name, f.path AS folder_path
            FROM videos v
            JOIN folders f ON f.id = v.folder_id
            WHERE v.id = ?
            """,
            (video_id,),
        ).fetchone()
        return self._row_to_video(row) if row else None

    def get_all_watched_folder_paths(self) -> list[str]:
        rows = self._conn.execute("SELECT path FROM folders").fetchall()
        return [str(r["path"]) for r in rows]

    def _sort_videos(
        self, videos: list[VideoRecord], sort_field: str, sort_desc: bool
    ) -> list[VideoRecord]:
        if sort_field == "date_added":
            videos.sort(key=lambda v: (v.added_at, _natural_key(v.filename)), reverse=sort_desc)
        elif sort_field == "duration":
            videos.sort(key=lambda v: (v.duration_ms, _natural_key(v.filename)), reverse=sort_desc)
        elif sort_field == "size":
            videos.sort(key=lambda v: (v.file_size, _natural_key(v.filename)), reverse=sort_desc)
        elif sort_field == "resolution":
            videos.sort(
                key=lambda v: (v.resolution_pixels, v.width, _natural_key(v.filename)),
                reverse=sort_desc,
            )
        else:
            videos.sort(key=lambda v: _natural_key(v.filename), reverse=sort_desc)
        return videos

    def close(self) -> None:
        try:
            self._conn.close()
        except Exception as exc:
            log.debug("SQLite close error: %s", exc)
