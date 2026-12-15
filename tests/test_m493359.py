# -*- coding: utf-8 -*-
import main


def test_ctrl_c_event_released(monkeypatch):
    logs = []
    monkeypatch.setattr(main, "_m340_sync_log", lambda line: logs.append(line))
    assert main._m357_ctrl_handler(0) is False
    assert logs == []


def test_close_and_break_logged(monkeypatch):
    logs = []
    monkeypatch.setattr(main, "_m340_sync_log", lambda line: logs.append(line))
    assert main._m357_ctrl_handler(2) is True
    assert main._m357_ctrl_handler(1) is True
    assert len(logs) == 2
    assert "CTRL_CLOSE_EVENT" in logs[0] and "CTRL_BREAK_EVENT" in logs[1]
    assert "CTRL_C_EVENT" not in logs[0]


def test_install_keeps_callback_ref():
    old = main._CTRL_HANDLER_REF
    try:
        main._m340_install_ctrl_handlers()
        if main.os.name == "nt":
            assert main._CTRL_HANDLER_REF is not None
    finally:
        main._CTRL_HANDLER_REF = old
