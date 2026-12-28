"""Portable JSON export & non-destructive merge import for VeloPlay watch history."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from src.config import APP_VERSION
from src.database.db import LibraryDatabase

BACKUP_SCHEMA_VERSION = 1


def _norm_key(path: str | None) -> str:
    if not path:
        return ""
    return os.path.normcase(os.path.normpath(str(path)))


def export_watch_history(db: LibraryDatabase, out_path: str | Path) -> dict[str, Any]:
    """Export roots, folder prefs/pins, video progress/delays, bookmarks, and Watch Later to JSON."""
    conn = db._conn
    roots = [
        {"path": str(r["path"]), "added_at": r["added_at"]}
        for r in conn.execute("SELECT path, added_at FROM root_folders ORDER BY id ASC").fetchall()
    ]
    folders = [
        {
            "path": str(r["path"]),
            "name": str(r["name"] or ""),
            "is_hidden": bool(r["is_hidden"]),
            "is_pinned": bool(r["is_pinned"]),
            "pref_audio_lang": r["pref_audio_lang"],
            "pref_sub_lang": r["pref_sub_lang"],
            "pref_speed": r["pref_speed"],
        }
        for r in conn.execute(
            """
            SELECT path, name, is_hidden, is_pinned,
                   pref_audio_lang, pref_sub_lang, pref_speed
            FROM folders
            ORDER BY id ASC
            """
        ).fetchall()
    ]
    videos = [
        {
            "path": str(r["path"]),
            "filename": str(r["filename"] or Path(str(r["path"])).name),
            "file_size": int(r["file_size"] or 0),
            "duration_ms": int(r["duration_ms"] or 0),
            "last_position_ms": int(r["last_position_ms"] or 0),
            "is_watched": bool(r["is_watched"]),
            "last_played_at": r["last_played_at"],
            "audio_delay_ms": int(r["audio_delay_ms"] or 0),
            "sub_delay_ms": int(r["sub_delay_ms"] or 0),
        }
        for r in conn.execute(
            """
            SELECT path, filename, file_size, duration_ms, last_position_ms,
                   is_watched, last_played_at, audio_delay_ms, sub_delay_ms
            FROM videos
            ORDER BY id ASC
            """
        ).fetchall()
    ]
    bookmarks = [
        {
            "video_path": str(r["path"]),
            "filename": str(r["filename"] or ""),
            "file_size": int(r["file_size"] or 0),
            "position_ms": int(r["position_ms"] or 0),
            "label": str(r["label"] or ""),
            "created_at": int(r["created_at"] or 0),
        }
        for r in conn.execute(
            """
            SELECT v.path, v.filename, v.file_size, b.position_ms, b.label, b.created_at
            FROM bookmarks b
            JOIN videos v ON v.id = b.video_id
            ORDER BY b.video_id ASC, b.position_ms ASC
            """
        ).fetchall()
    ]
    watch_later = [
        {
            "video_path": str(r["path"]),
            "filename": str(r["filename"] or ""),
            "file_size": int(r["file_size"] or 0),
            "position": int(r["position"] or 0),
            "added_at": int(r["added_at"] or 0),
        }
        for r in conn.execute(
            """
            SELECT v.path, v.filename, v.file_size, w.position, w.added_at
            FROM watch_later w
            JOIN videos v ON v.id = w.video_id
            ORDER BY w.position ASC
            """
        ).fetchall()
    ]

    payload: dict[str, Any] = {
        "schema_version": BACKUP_SCHEMA_VERSION,
        "app_version": APP_VERSION,
        "exported_at": int(time.time()),
        "root_folders": roots,
        "folders": folders,
        "videos": videos,
        "bookmarks": bookmarks,
        "watch_later": watch_later,
    }
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return payload


def _build_video_lookup(db: LibraryDatabase) -> tuple[dict[str, int], dict[tuple[str, int], int]]:
    by_path: dict[str, int] = {}
    by_name_size: dict[tuple[str, int], int] = {}
    for row in db._conn.execute("SELECT id, path, filename, file_size FROM videos").fetchall():
        vid = int(row["id"])
        p = str(row["path"] or "")
        if p:
            by_path[_norm_key(p)] = vid
        fn = str(row["filename"] or Path(p).name).strip().lower()
        sz = int(row["file_size"] or 0)
        if fn and sz > 0:
            by_name_size[(fn, sz)] = vid
    return by_path, by_name_size


def _match_video_id(
    item: dict[str, Any],
    by_path: dict[str, int],
    by_name_size: dict[tuple[str, int], int],
    *,
    path_field: str = "path",
) -> int | None:
    raw_path = str(item.get(path_field) or "")
    if raw_path:
        match = by_path.get(_norm_key(raw_path))
        if match is not None:
            return match
    fn = str(item.get("filename") or (Path(raw_path).name if raw_path else "")).strip().lower()
    sz = int(item.get("file_size") or 0)
    if fn and sz > 0:
        return by_name_size.get((fn, sz))
    return None


def import_watch_history(db: LibraryDatabase, in_path: str | Path) -> dict[str, int]:
    """Safely merge exported watch history JSON into db without wiping unrelated entries."""
    source = Path(in_path)
    payload = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("Invalid watch history backup file.")

    stats = {
        "roots_added": 0,
        "folders_updated": 0,
        "videos_updated": 0,
        "bookmarks_added": 0,
        "queue_added": 0,
    }

    conn = db._conn
    with conn:
        # 1. Root folders (additive merge)
        existing_roots = {
            _norm_key(str(r["path"]))
            for r in conn.execute("SELECT path FROM root_folders").fetchall()
        }
        for root in payload.get("root_folders", []) or []:
            if not isinstance(root, dict):
                continue
            rpath = str(root.get("path") or "").strip()
            if not rpath:
                continue
            rk = _norm_key(rpath)
            if rk in existing_roots:
                continue
            conn.execute(
                "INSERT OR IGNORE INTO root_folders (path, added_at) VALUES (?, ?)",
                (rpath, int(root.get("added_at") or time.time())),
            )
            existing_roots.add(rk)
            stats["roots_added"] += 1

        # 2. Folder preferences & pins (merge onto existing matching folders)
        folder_by_path = {
            _norm_key(str(r["path"])): int(r["id"])
            for r in conn.execute("SELECT id, path FROM folders").fetchall()
        }
        for fitem in payload.get("folders", []) or []:
            if not isinstance(fitem, dict):
                continue
            fid = folder_by_path.get(_norm_key(str(fitem.get("path") or "")))
            if fid is None:
                continue
            conn.execute(
                """
                UPDATE folders
                SET is_hidden = ?,
                    is_pinned = ?,
                    pref_audio_lang = COALESCE(?, pref_audio_lang),
                    pref_sub_lang = COALESCE(?, pref_sub_lang),
                    pref_speed = COALESCE(?, pref_speed)
                WHERE id = ?
                """,
                (
                    1 if fitem.get("is_hidden") else 0,
                    1 if fitem.get("is_pinned") else 0,
                    fitem.get("pref_audio_lang"),
                    fitem.get("pref_sub_lang"),
                    fitem.get("pref_speed"),
                    fid,
                ),
            )
            stats["folders_updated"] += 1

        # 3. Video resume positions, watched state, and sync delays (path -> filename+size fallback)
        by_path, by_name_size = _build_video_lookup(db)
        for vitem in payload.get("videos", []) or []:
            if not isinstance(vitem, dict):
                continue
            vid = _match_video_id(vitem, by_path, by_name_size, path_field="path")
            if vid is None:
                continue
            cur_row = conn.execute(
                """
                SELECT last_position_ms, is_watched, last_played_at, audio_delay_ms, sub_delay_ms
                FROM videos WHERE id = ?
                """,
                (vid,),
            ).fetchone()
            if cur_row is None:
                continue
            imp_pos = max(0, int(vitem.get("last_position_ms") or 0))
            imp_watched = 1 if vitem.get("is_watched") else 0
            imp_played = vitem.get("last_played_at")
            cur_played = cur_row["last_played_at"]

            # Prefer the newer play timestamp if both exist; preserve watched=1 safely
            use_imp = (
                imp_played is not None
                and (cur_played is None or int(imp_played) >= int(cur_played))
            ) or (imp_pos > 0 and int(cur_row["last_position_ms"] or 0) == 0)

            new_pos = imp_pos if use_imp else int(cur_row["last_position_ms"] or 0)
            new_watched = 1 if (cur_row["is_watched"] or imp_watched) else 0
            new_played = (
                max(int(cur_played or 0), int(imp_played or 0))
                if (cur_played is not None or imp_played is not None)
                else None
            )
            new_a_delay = (
                int(vitem.get("audio_delay_ms") or 0)
                if (int(vitem.get("audio_delay_ms") or 0) != 0)
                else int(cur_row["audio_delay_ms"] or 0)
            )
            new_s_delay = (
                int(vitem.get("sub_delay_ms") or 0)
                if (int(vitem.get("sub_delay_ms") or 0) != 0)
                else int(cur_row["sub_delay_ms"] or 0)
            )
            conn.execute(
                """
                UPDATE videos
                SET last_position_ms = ?,
                    is_watched = ?,
                    last_played_at = ?,
                    audio_delay_ms = ?,
                    sub_delay_ms = ?
                WHERE id = ?
                """,
                (new_pos, new_watched, new_played, new_a_delay, new_s_delay, vid),
            )
            stats["videos_updated"] += 1

        # 4. Bookmarks (additive merge deduplicated on (video_id, position_ms, label))
        existing_bm = {
            (int(r["video_id"]), int(r["position_ms"]), str(r["label"] or ""))
            for r in conn.execute("SELECT video_id, position_ms, label FROM bookmarks").fetchall()
        }
        for bitem in payload.get("bookmarks", []) or []:
            if not isinstance(bitem, dict):
                continue
            vid = _match_video_id(bitem, by_path, by_name_size, path_field="video_path")
            if vid is None:
                continue
            pos_ms = max(0, int(bitem.get("position_ms") or 0))
            label = str(bitem.get("label") or "")
            sig = (vid, pos_ms, label)
            if sig in existing_bm:
                continue
            conn.execute(
                "INSERT INTO bookmarks (video_id, position_ms, label, created_at) VALUES (?, ?, ?, ?)",
                (vid, pos_ms, label, int(bitem.get("created_at") or time.time())),
            )
            existing_bm.add(sig)
            stats["bookmarks_added"] += 1

        # 5. Watch Later queue (additive merge preserving existing order)
        existing_q = {
            int(r["video_id"])
            for r in conn.execute("SELECT video_id FROM watch_later").fetchall()
        }
        max_pos_row = conn.execute("SELECT COALESCE(MAX(position), -1) AS m FROM watch_later").fetchone()
        next_pos = int(max_pos_row["m"]) + 1 if max_pos_row is not None else 0
        for qitem in payload.get("watch_later", []) or []:
            if not isinstance(qitem, dict):
                continue
            vid = _match_video_id(qitem, by_path, by_name_size, path_field="video_path")
            if vid is None or vid in existing_q:
                continue
            conn.execute(
                "INSERT INTO watch_later (video_id, position, added_at) VALUES (?, ?, ?)",
                (vid, next_pos, int(qitem.get("added_at") or time.time())),
            )
            existing_q.add(vid)
            next_pos += 1
            stats["queue_added"] += 1

    db.library_changed.emit()
    return stats
