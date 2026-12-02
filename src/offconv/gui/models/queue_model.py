"""The queue model: group rows keyed by ``(category, target, op)`` with job rows beneath (Section 6.2).

Groups are *derived* from the jobs, never stored by the engine: two jobs share a group when their
category, target and op match.  Re-targeting a group therefore means re-targeting every job in it
(``engine.set_target``), after which the jobs land in the group of the new target - which is exactly
what :meth:`QueueModel.update_job` does when a snapshot's group key changed.

The model is fed by :class:`offconv.gui.bridge.EngineBridge` signals and owns no threads.
"""
from __future__ import annotations

import bisect
import logging
from dataclasses import dataclass, field
from enum import IntEnum
from pathlib import Path
from typing import Any

from PySide6.QtCore import QAbstractItemModel, QModelIndex, QObject, Qt

from offconv.core import formats as F
from offconv.core.formats import CATEGORY_ORDER, Category
from offconv.core.jobs import JobSnapshot, JobState
from offconv.i18n import t

log = logging.getLogger("offconv.gui.queue")

COL_NAME = 0
COL_SIZE = 1
COL_OUTPUT = 2
COL_STATUS = 3
COL_TIME = 4
COLUMN_COUNT = 5
COLUMN_KEYS = ("gui.col.name", "gui.col.size", "gui.col.output", "gui.col.status", "gui.col.time")
SORT_KEYS: tuple[str, ...] = ("name", "date", "size")

CATEGORY_ICONS: dict[Category, str] = {
    Category.PRESENTATION: "file", Category.DOCUMENT: "file", Category.SPREADSHEET: "file",
    Category.PDF: "file", Category.EBOOK: "file", Category.IMAGE: "file", Category.AUDIO: "file",
    Category.VIDEO: "file", Category.SUBTITLE: "file", Category.DATA: "file",
    Category.ARCHIVE: "folder", Category.FONT: "file",
}
_CATEGORY_RANK = {category: i for i, category in enumerate(CATEGORY_ORDER)}


class Roles(IntEnum):
    """Custom item roles the view and its delegates read."""

    JOB = int(Qt.ItemDataRole.UserRole) + 1        # JobSnapshot | None
    GROUP = int(Qt.ItemDataRole.UserRole) + 2      # GroupNode | None
    PROGRESS = int(Qt.ItemDataRole.UserRole) + 3   # float | None
    STATE = int(Qt.ItemDataRole.UserRole) + 4      # JobState value (str)
    IS_GROUP = int(Qt.ItemDataRole.UserRole) + 5   # bool
    JOB_ID = int(Qt.ItemDataRole.UserRole) + 6     # str
    GROUP_KEY = int(Qt.ItemDataRole.UserRole) + 7  # tuple[str, str, str | None]


def human_size(size: int | float) -> str:
    """``1,4 MB`` style size using the translated unit names."""
    value = float(size or 0)
    for unit in ("gui.unit.b", "gui.unit.kb", "gui.unit.mb", "gui.unit.gb"):
        if value < 1024 or unit == "gui.unit.gb":
            digits = 0 if unit == "gui.unit.b" or value >= 100 else 1
            return f"{value:.{digits}f} {t(unit)}"
        value /= 1024
    return f"{value:.1f} {t('gui.unit.gb')}"  # pragma: no cover - unreachable


def format_elapsed(seconds: float) -> str:
    """``0:12`` / ``1:04:09``."""
    total = int(max(0.0, seconds))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def target_label(target: str, op: str | None) -> str:
    """``PDF`` / ``PDF · birleştir`` for a group's target column."""
    base = F.label_of(target) if F.is_known(target) else target.upper()
    return f"{base} · {t(f'op.{op}')}" if op else base


@dataclass(eq=False)
class GroupNode:
    """One group row: every queued job with the same category, target and op."""

    category: Category
    target: str
    op: str | None
    job_ids: list[str] = field(default_factory=list)

    @property
    def key(self) -> tuple[str, str, str | None]:
        return (self.category.value, self.target, self.op)

    @property
    def sort_key(self) -> tuple[int, str, str, str]:
        return (_CATEGORY_RANK.get(self.category, len(_CATEGORY_RANK)), self.category.value,
                self.target, self.op or "")

    def __len__(self) -> int:
        return len(self.job_ids)


class QueueModel(QAbstractItemModel):
    """Two-level model over the engine's job snapshots."""

    def __init__(self, session: Any | None = None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._session = session
        self._groups: list[GroupNode] = []
        self._jobs: dict[str, JobSnapshot] = {}
        self._group_of: dict[str, GroupNode] = {}
        # A QModelIndex keeps a raw pointer to the GroupNode it was created with; retiring the
        # Python object while a stale index still exists would crash Qt, so removed nodes are
        # kept alive until the model is reset.
        self._retired: list[GroupNode] = []

    # ------------------------------------------------------------- plumbing
    def set_session(self, session: Any) -> None:
        self._session = session

    @staticmethod
    def key_for(snapshot: JobSnapshot) -> tuple[str, str, str | None]:
        return (snapshot.category.value, snapshot.target, snapshot.op)

    def _find_group(self, key: tuple[str, str, str | None]) -> GroupNode | None:
        return next((g for g in self._groups if g.key == key), None)

    # --------------------------------------------------------- Qt interface
    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: B008
        return COLUMN_COUNT

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: B008
        if not parent.isValid():
            return len(self._groups)
        if parent.column() != 0 or parent.internalPointer() is not None:
            return 0
        node = self._groups[parent.row()] if parent.row() < len(self._groups) else None
        return len(node.job_ids) if node is not None else 0

    def index(self, row: int, column: int, parent: QModelIndex = QModelIndex()) -> QModelIndex:  # noqa: B008
        if not self.hasIndex(row, column, parent):
            return QModelIndex()
        if not parent.isValid():
            return self.createIndex(row, column, None)
        node = self._groups[parent.row()]
        return self.createIndex(row, column, node)

    def parent(self, child: QModelIndex = QModelIndex()) -> QModelIndex:  # noqa: B008
        if not child.isValid():
            return QModelIndex()
        node = child.internalPointer()
        if node is None:
            return QModelIndex()
        try:
            row = self._groups.index(node)
        except ValueError:  # pragma: no cover - a stale index
            return QModelIndex()
        return self.createIndex(row, 0, None)

    def headerData(self, section: int, orientation: Qt.Orientation,
                   role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if orientation is not Qt.Orientation.Horizontal or not 0 <= section < COLUMN_COUNT:
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            return t(COLUMN_KEYS[section])
        if role == Qt.ItemDataRole.TextAlignmentRole:
            # Sizes are right-aligned numbers; their header sits over them.
            horizontal = (Qt.AlignmentFlag.AlignRight if section == COL_SIZE
                          else Qt.AlignmentFlag.AlignLeft)
            return int(horizontal | Qt.AlignmentFlag.AlignVCenter)
        return None

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if index.internalPointer() is not None:
            flags |= Qt.ItemFlag.ItemIsDragEnabled
            if index.column() == COL_OUTPUT and self.can_rename():
                flags |= Qt.ItemFlag.ItemIsEditable
        return flags

    def can_rename(self) -> bool:
        """True when the engine offers a way to rename a queued job's output (F2, Section 6.2).

        ``ConversionEngine`` has no such method today (there is ``set_target`` and ``set_options``
        but nothing for the output policy), so the Output cell stays read-only rather than swallowing
        what the user types.  The cell becomes editable by itself once the engine grows
        ``set_output_name(job_id, name)``.
        """
        engine = getattr(self._session, "engine", None)
        return callable(getattr(engine, "set_output_name", None))

    def setData(self, index: QModelIndex, value: Any,
                role: int = Qt.ItemDataRole.EditRole) -> bool:
        """F2 rename of the Output cell; ``False`` (edit reverted) when the engine cannot do it."""
        if role != Qt.ItemDataRole.EditRole or index.column() != COL_OUTPUT:
            return False
        snapshot = self.job_at(index)
        name = str(value or "").strip()
        if snapshot is None or not name or not self.can_rename():
            return False
        renamed = self._session.engine.set_output_name(snapshot.id, name)
        if renamed is None:
            return False
        self.update_job(renamed if hasattr(renamed, "id") else snapshot)
        return True

    # ------------------------------------------------------------------ data
    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        node = index.internalPointer()
        if node is None:
            return self._group_data(self._groups[index.row()], index.column(), role)
        if index.row() >= len(node.job_ids):
            return None
        snapshot = self._jobs.get(node.job_ids[index.row()])
        if snapshot is None:
            return None
        return self._job_data(snapshot, index.column(), role)

    def _group_data(self, node: GroupNode, column: int, role: int) -> Any:
        if role == Roles.IS_GROUP:
            return True
        if role == Roles.GROUP:
            return node
        if role == Roles.GROUP_KEY:
            return node.key
        if role == Roles.PROGRESS:
            return self.group_progress(node)
        if role == Qt.ItemDataRole.DisplayRole:
            if column == COL_NAME:
                return t("gui.group.label", label=t(node.category.label_key), count=len(node.job_ids))
            if column == COL_SIZE:
                return human_size(sum(self._jobs[j].size_in for j in node.job_ids if j in self._jobs))
            if column == COL_OUTPUT:
                return target_label(node.target, node.op)
            if column == COL_STATUS:
                return self.group_status(node)
        return None

    def _job_data(self, snapshot: JobSnapshot, column: int, role: int) -> Any:
        if role == Roles.IS_GROUP:
            return False
        if role == Roles.JOB:
            return snapshot
        if role == Roles.JOB_ID:
            return snapshot.id
        if role == Roles.STATE:
            return snapshot.state.value
        if role == Roles.PROGRESS:
            return snapshot.progress
        if role == Qt.ItemDataRole.DisplayRole:
            return self._job_text(snapshot, column)
        if role == Qt.ItemDataRole.ToolTipRole:
            return self._job_tooltip(snapshot, column)
        if role == Qt.ItemDataRole.EditRole and column == COL_OUTPUT:
            return self.output_name(snapshot)
        if role == Qt.ItemDataRole.TextAlignmentRole and column in (COL_SIZE, COL_TIME):
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        return None

    def _job_text(self, snapshot: JobSnapshot, column: int) -> str:
        if column == COL_NAME:
            return snapshot.display_name
        if column == COL_SIZE:
            return human_size(snapshot.size_in)
        if column == COL_OUTPUT:
            return self.output_name(snapshot)
        if column == COL_STATUS:
            return self.status_text(snapshot)
        if column == COL_TIME:
            return format_elapsed(snapshot.elapsed) if snapshot.started_at else ""
        return ""

    def _job_tooltip(self, snapshot: JobSnapshot, column: int) -> str:
        if column == COL_NAME:
            lines = [str(p) for p in snapshot.inputs]
            if self.has_mismatch(snapshot):
                lines.append(t("gui.mismatch_tip", detected=snapshot.source_format.upper()))
            return "\n".join(lines)
        if column == COL_OUTPUT:
            targets = snapshot.outputs or snapshot.planned_outputs
            return "\n".join(str(p) for p in targets)
        if column == COL_STATUS:
            if snapshot.error is not None:
                return "\n".join(x for x in (snapshot.error.message, snapshot.error.hint) if x)
            return snapshot.message or self.status_text(snapshot)
        return ""

    # ------------------------------------------------------------- rendering
    @staticmethod
    def has_mismatch(snapshot: JobSnapshot) -> bool:
        """True when the engine flagged an extension/content mismatch (the ``⚠PNG`` chip)."""
        return "warn.extension_mismatch" in snapshot.warnings

    @staticmethod
    def output_name(snapshot: JobSnapshot) -> str:
        """The planned (or produced) output file name."""
        outputs = snapshot.outputs or snapshot.planned_outputs
        if not outputs:
            return ""
        if len(outputs) == 1:
            return Path(outputs[0]).name
        return f"{Path(outputs[0]).name} (+{len(outputs) - 1})"

    @staticmethod
    def status_text(snapshot: JobSnapshot) -> str:
        """Chip text: the state label, or the error/stage message when there is one."""
        if snapshot.state is JobState.FAILED and snapshot.error is not None:
            return snapshot.error.message
        if snapshot.state is JobState.SKIPPED and snapshot.message:
            return snapshot.message
        if snapshot.state in (JobState.RUNNING, JobState.PREPARING) and snapshot.message:
            return snapshot.message
        return t(snapshot.state.label_key)

    def group_status(self, node: GroupNode) -> str:
        """``2/3 bitti`` style aggregate for the group's status column."""
        snapshots = [self._jobs[j] for j in node.job_ids if j in self._jobs]
        if not snapshots:
            return ""
        done = sum(1 for s in snapshots if s.state is JobState.DONE)
        failed = sum(1 for s in snapshots if s.state is JobState.FAILED)
        running = sum(1 for s in snapshots if s.state.active)
        return t("gui.status.counts", done=done, total=len(snapshots), running=running, failed=failed)

    def group_counts(self, node: GroupNode) -> dict[str, Any]:
        """Per-state counts of a group plus its size and mean progress (the group card's summary)."""
        snapshots = [self._jobs[j] for j in node.job_ids if j in self._jobs]
        counts: dict[str, Any] = {"total": len(snapshots), "done": 0, "failed": 0, "running": 0,
                                  "queued": 0, "cancelled": 0, "skipped": 0,
                                  "size": sum(s.size_in for s in snapshots),
                                  "fraction": self.group_progress(node) or 0.0}
        for snapshot in snapshots:
            if snapshot.state is JobState.DONE:
                counts["done"] += 1
            elif snapshot.state is JobState.FAILED:
                counts["failed"] += 1
            elif snapshot.state is JobState.CANCELLED:
                counts["cancelled"] += 1
            elif snapshot.state is JobState.SKIPPED:
                counts["skipped"] += 1
            elif snapshot.state.active:
                counts["running"] += 1
            else:
                counts["queued"] += 1
        return counts

    def pending_count(self) -> int:
        """Jobs that a press of *Dönüştür* would run (queued or waiting)."""
        return sum(1 for s in self._jobs.values() if s.state in (JobState.QUEUED, JobState.WAITING))

    def group_progress(self, node: GroupNode) -> float | None:
        """Mean progress of the group's jobs (terminal jobs count as 1.0)."""
        snapshots = [self._jobs[j] for j in node.job_ids if j in self._jobs]
        if not snapshots:
            return None
        total = 0.0
        for snapshot in snapshots:
            if snapshot.state.terminal:
                total += 1.0
            else:
                total += snapshot.progress or 0.0
        return total / len(snapshots)

    # ------------------------------------------------------------- mutations
    def add_job(self, snapshot: JobSnapshot) -> None:
        """Insert (or replace) a job, creating its group row when needed."""
        if snapshot.id in self._jobs:
            self.update_job(snapshot)
            return
        key = self.key_for(snapshot)
        node = self._find_group(key)
        self._jobs[snapshot.id] = snapshot
        if node is None:
            node = GroupNode(snapshot.category, snapshot.target, snapshot.op)
            row = bisect.bisect_left([g.sort_key for g in self._groups], node.sort_key)
            self.beginInsertRows(QModelIndex(), row, row)
            self._groups.insert(row, node)
            node.job_ids.append(snapshot.id)
            self._group_of[snapshot.id] = node
            self.endInsertRows()
            return
        parent = self.group_index(node)
        row = len(node.job_ids)
        self.beginInsertRows(parent, row, row)
        node.job_ids.append(snapshot.id)
        self._group_of[snapshot.id] = node
        self.endInsertRows()
        self._touch_group(node)

    def update_job(self, snapshot: JobSnapshot) -> None:
        """Apply a new snapshot; a changed group key moves the row to its new group."""
        if snapshot.id not in self._jobs:
            self.add_job(snapshot)
            return
        node = self._group_of[snapshot.id]
        self._jobs[snapshot.id] = snapshot
        if node.key != self.key_for(snapshot):
            self._rebuild()
            return
        row = node.job_ids.index(snapshot.id)
        parent = self.group_index(node)
        self.dataChanged.emit(self.index(row, 0, parent), self.index(row, COLUMN_COUNT - 1, parent))
        self._touch_group(node)

    def remove_job(self, job_id: str) -> bool:
        """Drop one job; an emptied group row disappears with it."""
        node = self._group_of.get(job_id)
        if node is None:
            return False
        row = node.job_ids.index(job_id)
        parent = self.group_index(node)
        self.beginRemoveRows(parent, row, row)
        node.job_ids.pop(row)
        self._group_of.pop(job_id, None)
        self._jobs.pop(job_id, None)
        self.endRemoveRows()
        if not node.job_ids:
            group_row = self._groups.index(node)
            self.beginRemoveRows(QModelIndex(), group_row, group_row)
            self._retired.append(self._groups.pop(group_row))
            self.endRemoveRows()
        else:
            self._touch_group(node)
        return True

    def clear(self) -> None:
        self.beginResetModel()
        self._retired.extend(self._groups)
        self._groups.clear()
        self._jobs.clear()
        self._group_of.clear()
        self.endResetModel()

    def reset_jobs(self, snapshots: list[JobSnapshot]) -> None:
        """Replace the whole queue (used after a language switch or an engine-side rebuild)."""
        self.beginResetModel()
        self._jobs = {s.id: s for s in snapshots}
        self._regroup()
        self.endResetModel()

    def _rebuild(self) -> None:
        self.beginResetModel()
        self._regroup()
        self.endResetModel()

    def _regroup(self) -> None:
        self._retired.extend(self._groups)
        self._groups = []
        self._group_of = {}
        for snapshot in self._jobs.values():
            key = self.key_for(snapshot)
            node = self._find_group(key)
            if node is None:
                node = GroupNode(snapshot.category, snapshot.target, snapshot.op)
                self._groups.append(node)
            node.job_ids.append(snapshot.id)
            self._group_of[snapshot.id] = node
        self._groups.sort(key=lambda g: g.sort_key)

    def _touch_group(self, node: GroupNode) -> None:
        index = self.group_index(node)
        if index.isValid():
            self.dataChanged.emit(index, self.index(index.row(), COLUMN_COUNT - 1))

    def sort_jobs(self, key: str = "name") -> None:
        """Reorder the job rows inside every group (the "Sırala" menu of Section 6.2)."""
        if key not in SORT_KEYS:
            return

        def sort_key(job_id: str) -> tuple:
            snapshot = self._jobs[job_id]
            name = snapshot.display_name.lower()
            if key == "size":
                return (snapshot.size_in, name)
            if key == "date":
                try:
                    stamp = snapshot.inputs[0].stat().st_mtime if snapshot.inputs else 0.0
                except OSError:
                    stamp = 0.0
                return (stamp, name)
            return (name,)

        self.beginResetModel()
        for node in self._groups:
            node.job_ids.sort(key=sort_key)
        self.endResetModel()

    def retranslate(self) -> None:
        """Re-emit every header and cell after a language switch."""
        self.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, COLUMN_COUNT - 1)
        if self._groups:
            self.layoutChanged.emit()

    # --------------------------------------------------------------- lookups
    def group_index(self, node: GroupNode, column: int = 0) -> QModelIndex:
        try:
            row = self._groups.index(node)
        except ValueError:
            return QModelIndex()
        return self.createIndex(row, column, None)

    def job_index(self, job_id: str, column: int = 0) -> QModelIndex:
        node = self._group_of.get(job_id)
        if node is None:
            return QModelIndex()
        return self.index(node.job_ids.index(job_id), column, self.group_index(node))

    def groups(self) -> list[GroupNode]:
        return list(self._groups)

    def group_at(self, row: int) -> GroupNode | None:
        return self._groups[row] if 0 <= row < len(self._groups) else None

    def group_by_key(self, key: tuple[str, str, str | None]) -> GroupNode | None:
        return self._find_group(key)

    def job(self, job_id: str) -> JobSnapshot | None:
        return self._jobs.get(job_id)

    def job_at(self, index: QModelIndex) -> JobSnapshot | None:
        """The snapshot behind *index*, or ``None`` for a group row."""
        if not index.isValid() or index.internalPointer() is None:
            return None
        node = index.internalPointer()
        if index.row() >= len(node.job_ids):
            return None
        return self._jobs.get(node.job_ids[index.row()])

    def group_at_index(self, index: QModelIndex) -> GroupNode | None:
        """The group behind *index* (the group itself, or the parent of a job row)."""
        if not index.isValid():
            return None
        node = index.internalPointer()
        if node is not None:
            return node
        return self.group_at(index.row())

    def job_ids(self) -> list[str]:
        return [jid for node in self._groups for jid in node.job_ids]

    def snapshots(self) -> list[JobSnapshot]:
        return [self._jobs[j] for j in self.job_ids() if j in self._jobs]

    def is_empty(self) -> bool:
        return not self._jobs

    def counts(self) -> dict[str, int]:
        """``{"files": n, "groups": n, "size": bytes, "<state>": n}``."""
        result: dict[str, int] = {"files": len(self._jobs), "groups": len(self._groups), "size": 0}
        for state in JobState:
            result[state.value] = 0
        for snapshot in self._jobs.values():
            result["size"] += snapshot.size_in
            result[snapshot.state.value] += 1
        return result

    def source_formats(self, node: GroupNode) -> list[str]:
        """Distinct source formats inside a group (input of ``registry.common_targets``)."""
        seen: list[str] = []
        for jid in node.job_ids:
            snapshot = self._jobs.get(jid)
            if snapshot is not None and snapshot.source_format and snapshot.source_format not in seen:
                seen.append(snapshot.source_format)
        return seen

    # ------------------------------------------------------------ retargeting
    def set_group_target(self, key: tuple[str, str, str | None], target: str, op: str | None) -> list[Any]:
        """Re-target every job of a group (Section 6.2); returns the engine's snapshots."""
        node = self._find_group(key)
        if node is None or self._session is None:
            return []
        return self.set_job_targets(list(node.job_ids), target, op)

    def set_job_targets(self, job_ids: list[str], target: str, op: str | None) -> list[Any]:
        """Re-target individual jobs and apply the results (rows move to the matching group)."""
        if self._session is None or not job_ids:
            return []
        snapshots = self._session.engine.set_target(job_ids, target, op)
        for snapshot in snapshots:
            if snapshot.id in self._jobs:
                self._jobs[snapshot.id] = snapshot
        if snapshots:
            self._rebuild()
        return snapshots
