# -*- coding: utf-8 -*-
import os, shutil, subprocess, threading, time
import pytest
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _mk(tmp_path):
    d = tmp_path / "bat"; (d / "data").mkdir(parents=True)
    shutil.copy(os.path.join(ROOT, "stop_tongtong.bat"), d / "stop_tongtong.bat")
    return d


def _run(d, *args):
    return subprocess.run([str(d / "stop_tongtong.bat"), *map(str, args)],
                          cwd=str(d), capture_output=True)


def test_bat_a_no_running(tmp_path):
    d = _mk(tmp_path); r = _run(d, 1); out = r.stdout.decode("utf-8", "ignore")
    assert "未检测到运行中的曈曈" in out and "已优雅退出" not in out


def test_bat_b_ack_then_exit(tmp_path):
    d = _mk(tmp_path); (d / "data" / "runtime_started.json").write_text("{}")
    def consume():
        time.sleep(1.2)
        (d / "data" / "shutdown_ack.json").write_text('{"ack_at":1}')
        time.sleep(1.0)
        (d / "data" / "runtime_started.json").unlink()
    t = threading.Thread(target=consume); t.start()
    r = _run(d, 6); t.join(); out = r.stdout.decode("utf-8", "ignore")
    assert "已收到停机确认" in out and "已优雅退出" in out


def test_bat_c_no_ack(tmp_path):
    d = _mk(tmp_path); (d / "data" / "runtime_started.json").write_text("{}")
    r = _run(d, 1); out = r.stdout.decode("utf-8", "ignore")
    assert "未收到停机确认" in out and "taskkill" in out and "已优雅退出" not in out


def test_bat_d_no_arg_no_operand(tmp_path):
    d = _mk(tmp_path); r = _run(d)
    out = r.stdout.decode("utf-8", "ignore") + r.stderr.decode("utf-8", "ignore")
    assert "Missing operand" not in out and "未检测到运行中的曈曈" in out


def test_stdin_rebind_noop_without_env(monkeypatch):
    monkeypatch.delenv("PULSE_SELF_RESTART_CHILD", raising=False)
    import main
    main._m473_rebind_restart_stdin()  # 不动 stdin、不抛
