"""Reusable multi-selection state manager for Library View and Folder Detail View."""

from __future__ import annotations

from collections.abc import Iterable

from PySide6.QtCore import Qt


class SelectionState:
    """Tracks selected item IDs, Shift+Click range anchor, and Selection Mode."""

    def __init__(self) -> None:
        self.selected_ids: set[int] = set()
        self.anchor_id: int | None = None
        self.selection_mode: bool = False

    @property
    def count(self) -> int:
        return len(self.selected_ids)

    @property
    def has_selection(self) -> bool:
        return bool(self.selected_ids)

    def is_selected(self, item_id: int) -> bool:
        return int(item_id) in self.selected_ids

    def handle_click(
        self,
        item_id: int,
        visible_ids: list[int],
        modifiers: Qt.KeyboardModifier | int,
    ) -> bool:
        """Apply Ctrl+Click, Shift+Click range, or plain Selection-Mode toggle.

        Returns True if the selection state changed.
        """
        iid = int(item_id)
        mod = Qt.KeyboardModifier(modifiers)
        ctrl = bool(mod & Qt.KeyboardModifier.ControlModifier)
        shift = bool(mod & Qt.KeyboardModifier.ShiftModifier)

        if shift and self.anchor_id is not None and self.anchor_id in visible_ids and iid in visible_ids:
            a_idx = visible_ids.index(self.anchor_id)
            b_idx = visible_ids.index(iid)
            lo, hi = (a_idx, b_idx) if a_idx <= b_idx else (b_idx, a_idx)
            range_ids = set(visible_ids[lo : hi + 1])
            if ctrl:
                self.selected_ids |= range_ids
            else:
                self.selected_ids = range_ids
            return True

        if ctrl or self.selection_mode:
            if iid in self.selected_ids:
                self.selected_ids.remove(iid)
            else:
                self.selected_ids.add(iid)
            self.anchor_id = iid
            return True

        return False

    def select_all(self, visible_ids: Iterable[int]) -> bool:
        target = {int(i) for i in visible_ids}
        changed = target != self.selected_ids
        self.selected_ids = target
        if target and (self.anchor_id is None or self.anchor_id not in target):
            self.anchor_id = next(iter(visible_ids), None)
        return changed

    def clear(self) -> bool:
        changed = bool(self.selected_ids) or self.selection_mode or (self.anchor_id is not None)
        self.selected_ids.clear()
        self.anchor_id = None
        self.selection_mode = False
        return changed

    def prune(self, valid_ids: Iterable[int]) -> bool:
        valid = {int(i) for i in valid_ids}
        before = len(self.selected_ids)
        self.selected_ids &= valid
        if self.anchor_id is not None and self.anchor_id not in valid:
            self.anchor_id = None
        return len(self.selected_ids) != before

    def ordered_selected_ids(self, visible_ids: list[int]) -> list[int]:
        return [int(i) for i in visible_ids if int(i) in self.selected_ids]
