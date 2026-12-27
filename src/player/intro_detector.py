"""Embedded labeled chapter matching for Smart Skip Intro / Skip Credits."""

from __future__ import annotations

import re
from typing import Any

# ------------------------------------------------------------------
# Chapter-Title Matching (Priority: Embedded Labeled Chapters Only)
# ------------------------------------------------------------------
_GENERIC_CHAPTER_RE = re.compile(
    r"^\s*(?:(?:chapter|ch\.?|part|scene|title|act|segment|track)\s*#?\d+|episode\s*\d+|\d+)\s*$",
    re.IGNORECASE,
)
_INTRO_CHAPTER_RE = re.compile(
    r"\b(?:intro|opening(?:\s+theme|\s+credits|\s+sequence)?|main\s+theme|theme(?:\s+song)?|"
    r"recap|previously\s+on|title\s+sequence)\b|\bop(?:\s*\d+)?\b",
    re.IGNORECASE,
)
_CREDITS_CHAPTER_RE = re.compile(
    r"\b(?:end\s+credits?|credits?|ending(?:\s+theme)?|outro|closing(?:\s+theme|\s+credits)?|"
    r"end\s+theme)\b|\bed(?:\s*\d+)?\b",
    re.IGNORECASE,
)


def classify_chapter_title(title: str | None) -> str | None:
    """Return 'intro', 'credits', or None for a chapter title.

    Strictly ignores generic titles like 'Chapter 1', 'Chapter 02', 'Part 1', 'Scene 3',
    or bare numbers.
    """
    clean = str(title or "").strip()
    if not clean:
        return None
    if _GENERIC_CHAPTER_RE.match(clean):
        return None
    if _CREDITS_CHAPTER_RE.search(clean):
        return "credits"
    if _INTRO_CHAPTER_RE.search(clean):
        return "intro"
    return None


def extract_skip_windows_from_chapters(
    chapters: list[dict[str, Any]],
    duration_sec: float,
) -> list[dict[str, Any]]:
    """Build ordered skip windows (`intro` / `credits`) from labeled embedded chapters."""
    if not chapters:
        return []
    windows: list[dict[str, Any]] = []
    count = len(chapters)
    for idx, ch in enumerate(chapters):
        title = str(ch.get("title") or "").strip()
        kind = classify_chapter_title(title)
        if kind is None:
            continue
        start_s = max(0.0, float(ch.get("time") or 0.0))
        if idx + 1 < count:
            end_s = max(start_s, float(chapters[idx + 1].get("time") or 0.0))
        elif duration_sec > start_s:
            end_s = float(duration_sec)
        else:
            continue
        start_ms = int(round(start_s * 1000.0))
        end_ms = int(round(end_s * 1000.0))
        span_ms = end_ms - start_ms
        if span_ms < 2000:
            continue
        if kind == "intro" and span_ms > 300_000:
            continue
        windows.append(
            {
                "kind": kind,
                "label": "Skip Credits" if kind == "credits" else "Skip Intro",
                "start_ms": start_ms,
                "end_ms": end_ms,
                "title": title,
                "source": "chapter",
            }
        )
    return windows


def resolve_active_chapter_skip_window(
    pos_ms: int,
    chapter_windows: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Return the active labeled-chapter skip window at `pos_ms`, or None.

    Active condition: start_ms <= pos_ms < end_ms - 1000.
    """
    for w in chapter_windows:
        if int(w["start_ms"]) <= pos_ms < int(w["end_ms"]) - 1000:
            return w
    return None
