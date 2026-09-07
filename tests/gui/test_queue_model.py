"""The queue model reflects engine events and groups by (category, target, op)."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

pytestmark = pytest.mark.gui

_SPEC = importlib.util.spec_from_file_location(
    "offconv_gui_shell_support", Path(__file__).resolve().parent / "shell_support.py")
support = importlib.util.module_from_spec(_SPEC)
assert _SPEC.loader is not None
_SPEC.loader.exec_module(support)


@pytest.fixture
def stack(qapp, tmp_path, settings_path, app_settings, fake_backends, fake_converters):
    """``(session, bridge, model)`` on the fake converter stack."""
    from offconv.gui.bridge import EngineBridge
    from offconv.gui.models.queue_model import QueueModel

    bridge = EngineBridge()
    session = support.build_session(fake_converters, fake_backends, app_settings, bridge.sink,
                                    tmp_path, settings_path)
    model = QueueModel(session)
    bridge.jobAdded.connect(model.add_job)
    bridge.jobChanged.connect(model.update_job)
    bridge.jobRemoved.connect(model.remove_job)
    try:
        yield session, bridge, model
    finally:
        support.close_session(session)


def submit(session, bridge, files, target, op=None):
    snapshots = session.engine.submit(files, target, op=op)
    support.drain(bridge)
    return snapshots


def test_engine_events_reach_the_model(stack, tmp_path):
    session, bridge, model = stack
    files = support.make_files(tmp_path / "in", ["a.pptx", "b.pptx"])
    submit(session, bridge, files, "pdf")

    assert model.rowCount() == 1                       # one group
    group = model.group_at(0)
    assert group.key == ("presentation", "pdf", None)
    assert len(group.job_ids) == 2
    parent = model.group_index(group)
    assert model.rowCount(parent) == 2


def test_groups_are_keyed_by_category_target_and_op(stack, tmp_path):
    session, bridge, model = stack
    submit(session, bridge, support.make_files(tmp_path / "a", ["deck.pptx"]), "pdf")
    submit(session, bridge, support.make_files(tmp_path / "b", ["photo.png"]), "jpg")
    submit(session, bridge, support.make_files(tmp_path / "c", ["memo.docx"]), "pdf")

    keys = [g.key for g in model.groups()]
    assert ("presentation", "pdf", None) in keys
    assert ("document", "pdf", None) in keys
    assert ("image", "jpg", None) in keys
    # Category order of Section 6.2: presentations before documents before images.
    assert keys.index(("presentation", "pdf", None)) < keys.index(("document", "pdf", None))
    assert keys.index(("document", "pdf", None)) < keys.index(("image", "jpg", None))
    assert model.counts()["files"] == 3
    assert model.counts()["groups"] == 3


def test_two_targets_of_one_category_are_two_groups(stack, tmp_path):
    session, bridge, model = stack
    submit(session, bridge, support.make_files(tmp_path / "a", ["one.png"]), "jpg")
    submit(session, bridge, support.make_files(tmp_path / "b", ["two.png"]), "pdf")
    keys = {g.key for g in model.groups()}
    assert keys == {("image", "jpg", None), ("image", "pdf", None)}


def test_retargeting_a_group_retargets_every_job(stack, tmp_path):
    session, bridge, model = stack
    files = support.make_files(tmp_path / "in", ["a.png", "b.png"])
    submit(session, bridge, files, "jpg")
    group = model.group_at(0)
    assert group.key == ("image", "jpg", None)

    model.set_group_target(group.key, "pdf", None)

    assert model.rowCount() == 1
    assert model.group_at(0).key == ("image", "pdf", None)
    assert {s.target for s in model.snapshots()} == {"pdf"}


def test_retargeting_one_job_moves_it_to_the_matching_group(stack, tmp_path):
    session, bridge, model = stack
    files = support.make_files(tmp_path / "in", ["a.png", "b.png"])
    snapshots = submit(session, bridge, files, "jpg")

    model.set_job_targets([snapshots[0].id], "pdf", None)

    keys = {g.key for g in model.groups()}
    assert keys == {("image", "jpg", None), ("image", "pdf", None)}
    assert len(model.group_by_key(("image", "pdf", None)).job_ids) == 1


def test_removing_the_last_job_removes_its_group(stack, tmp_path):
    session, bridge, model = stack
    snapshots = submit(session, bridge, support.make_files(tmp_path / "in", ["a.png"]), "jpg")
    assert model.rowCount() == 1

    session.engine.remove(snapshots[0].id)
    support.drain(bridge)

    assert model.rowCount() == 0
    assert model.is_empty()


def test_columns_carry_name_size_output_status_and_time(stack, tmp_path):
    from PySide6.QtCore import Qt

    from offconv.gui.models.queue_model import (
        COL_NAME,
        COL_OUTPUT,
        COL_SIZE,
        COL_STATUS,
        COL_TIME,
        COLUMN_COUNT,
        Roles,
    )

    session, bridge, model = stack
    submit(session, bridge, support.make_files(tmp_path / "in", ["deck.pptx"]), "pdf")
    group = model.group_at(0)
    index = model.index(0, COL_NAME, model.group_index(group))

    assert model.columnCount() == COLUMN_COUNT == 5
    assert index.data(Qt.ItemDataRole.DisplayRole) == "deck.pptx"
    assert index.siblingAtColumn(COL_SIZE).data().endswith("B")
    assert index.siblingAtColumn(COL_OUTPUT).data() == "deck.pdf"
    assert index.siblingAtColumn(COL_STATUS).data()
    assert index.siblingAtColumn(COL_TIME).data() == ""
    assert index.data(Roles.IS_GROUP) is False
    assert index.data(Roles.JOB).id == model.job_ids()[0]
    assert model.group_index(group).data(Roles.IS_GROUP) is True


def test_headers_follow_the_language(stack):
    from PySide6.QtCore import Qt

    from offconv import i18n

    _session, _bridge, model = stack
    i18n.set_language("tr")
    tr = model.headerData(0, Qt.Orientation.Horizontal, Qt.ItemDataRole.DisplayRole)
    i18n.set_language("en")
    en = model.headerData(0, Qt.Orientation.Horizontal, Qt.ItemDataRole.DisplayRole)
    i18n.set_language("tr")
    assert tr == "Ad"
    assert en == "Name"


def test_a_skipped_job_still_appears_with_its_reason(stack, tmp_path):
    """No fake converter reaches ``ttf``; the job is queued as SKIPPED, never dropped."""
    from offconv.core.jobs import JobState

    session, bridge, model = stack
    submit(session, bridge, support.make_files(tmp_path / "in", ["a.png"]), "ttf")
    snapshots = model.snapshots()
    assert len(snapshots) == 1
    assert snapshots[0].state is JobState.SKIPPED
    assert snapshots[0].message


def test_the_output_cell_is_read_only_until_the_engine_can_rename(stack, tmp_path):
    """F2 must not swallow what the user types while ``engine.set_output_name`` does not exist."""
    from PySide6.QtCore import Qt

    from offconv.gui.models.queue_model import COL_OUTPUT

    session, bridge, model = stack
    submit(session, bridge, support.make_files(tmp_path / "in", ["a.pptx"]), "pdf")
    index = model.job_index(model.job_ids()[0], COL_OUTPUT)

    assert model.can_rename() is False
    assert not (model.flags(index) & Qt.ItemFlag.ItemIsEditable)
    assert model.setData(index, "yeni.pdf") is False

    renamed: list[tuple[str, str]] = []

    def set_output_name(job_id, name):
        renamed.append((job_id, name))
        return session.engine.get(job_id)

    session.engine.set_output_name = set_output_name
    assert model.can_rename() is True
    assert model.flags(index) & Qt.ItemFlag.ItemIsEditable
    assert model.setData(index, "yeni.pdf") is True
    assert renamed == [(model.job_ids()[0], "yeni.pdf")]


def test_human_size_and_elapsed_formatting():
    from offconv.gui.models.queue_model import format_elapsed, human_size

    assert human_size(0).startswith("0")
    assert human_size(1536).split()[1] == "KB"
    assert human_size(5 * 1024 * 1024).split()[1] == "MB"
    assert format_elapsed(12) == "0:12"
    assert format_elapsed(64) == "1:04"
    assert format_elapsed(3729) == "1:02:09"
