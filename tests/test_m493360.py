# -*- coding: utf-8 -*-
import main


def test_a48_close_sets_flag_and_logs(monkeypatch):
    logs = []
    monkeypatch.setattr(main, "_m340_sync_log", lambda l: logs.append(l))
    main._M357_CLOSE_EXIT_FLAG.clear(); main._M357_CLOSE_DONE.clear()
    old = main._M357_CLOSE_MAIN_ACTIVE; main._M357_CLOSE_MAIN_ACTIVE = False
    try:
        assert main._m357_ctrl_handler(2) is True
        assert main._M357_CLOSE_EXIT_FLAG.is_set() is True
        assert any("CTRL_CLOSE_EVENT" in x for x in logs)
    finally:
        main._M357_CLOSE_MAIN_ACTIVE = old; main._M357_CLOSE_EXIT_FLAG.clear()


def test_a48_ctrl_c_still_false():
    logs = []
    old = main._m340_sync_log; main._m340_sync_log = lambda l: logs.append(l)
    try:
        assert main._m357_ctrl_handler(0) is False and logs == []
    finally:
        main._m340_sync_log = old


def test_a48_finalize_sets_done(tmp_path, monkeypatch):
    main._M357_CLOSE_DONE.clear()
    monkeypatch.setenv("PULSE_RUNTIME_STARTED_PATH", str(tmp_path / "m.json"))
    monkeypatch.setenv("PULSE_ALIVE_PATH", str(tmp_path / "a.json"))
    main._finalize_exit("normal_exit", logs_dir=str(tmp_path), data_dir=str(tmp_path))
    assert main._M357_CLOSE_DONE.is_set()
