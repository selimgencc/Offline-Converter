"""QLocalServer/QLocalSocket argv forwarding between two launches (Section 6.10)."""
from __future__ import annotations

import os

import pytest

pytestmark = pytest.mark.gui


@pytest.fixture
def server_name() -> str:
    """A unique socket name so a real running Offline Converter is never touched."""
    return f"OfflineConverterTest-{os.getpid()}"


@pytest.fixture
def primary(qapp, server_name):
    from offconv.gui.single_instance import SingleInstance

    instance = SingleInstance(server_name)
    assert instance.listen()
    try:
        yield instance
    finally:
        instance.close()


def test_server_name_is_per_user():
    from offconv.gui.single_instance import APP_KEY, server_name

    name = server_name()
    assert name.startswith(f"{APP_KEY}-")
    assert " " not in name


def test_frames_round_trip():
    from offconv.gui.single_instance import decode, encode

    payload = {"files": ["C:/tmp/ünïcode dosya.pptx"], "to": "pdf", "preset": None, "start": True}
    frame = encode(payload)
    assert len(frame) == 4 + int.from_bytes(frame[:4], "big")
    assert decode(frame[4:]) == payload


def test_a_malformed_frame_is_ignored():
    from offconv.gui.single_instance import decode

    assert decode(b"not json") is None
    assert decode(b'"a string, not an object"') is None


def test_a_second_launch_cannot_take_the_name(primary, server_name):
    from offconv.gui.single_instance import SingleInstance

    second = SingleInstance(server_name)
    assert second.listen() is False
    assert second.is_primary() is False
    assert second.probe() is True


def test_argv_is_forwarded_to_the_running_instance(primary, server_name, qtbot, tmp_path):
    from offconv.gui.single_instance import SingleInstance

    received: list[dict] = []
    primary.messageReceived.connect(received.append)

    second = SingleInstance(server_name)
    payload = {"files": [str(tmp_path / "a.pptx")], "to": "pdf", "preset": "lecture-pdf", "start": True}
    with qtbot.waitSignal(primary.messageReceived, timeout=3000):
        assert second.send(payload) is True

    assert received == [payload]


def test_two_messages_arrive_in_order(primary, server_name, qtbot):
    from offconv.gui.single_instance import SingleInstance

    received: list[dict] = []
    primary.messageReceived.connect(received.append)
    for index in range(2):
        with qtbot.waitSignal(primary.messageReceived, timeout=3000):
            SingleInstance(server_name).send({"files": [], "to": None, "preset": None,
                                              "start": False, "n": index})
    assert [m["n"] for m in received] == [0, 1]


def test_sending_without_a_listener_returns_false(qapp):
    from offconv.gui.single_instance import SingleInstance

    lonely = SingleInstance(f"OfflineConverterTest-nobody-{os.getpid()}")
    assert lonely.probe() is False
    assert lonely.send({"files": []}) is False


def test_raise_window_never_raises(qapp, qtbot):
    from PySide6.QtWidgets import QWidget

    from offconv.gui.single_instance import raise_window

    widget = QWidget()
    qtbot.addWidget(widget)
    raise_window(widget)          # must not raise on any platform
    raise_window(object())        # not even for something that is not a widget
