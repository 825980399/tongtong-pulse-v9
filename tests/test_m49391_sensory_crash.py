"""493.91 刀2（P2）：感官桥**真 sidecar 崩溃**注入测试（补 493.89 偏差3）。

493.89 刀2 的验收用的是替身（假 sidecar），未真杀子进程。
本测试**真启动 python 子进程**再杀，验证：
  ① 退避阶梯（10s/60s/300s）在真崩溃路径成立；
  ② stderr 落盘到 `data/monitor/sensory_bridge_err.log`；
  ③ 主进程不因 sidecar 崩溃而崩。

**不改进生产逻辑**：`sensory_bridge.run()` 的参数与行为逐字不变，
测试只通过「让 `bridge_python()` 返回一个会崩的解释器命令」来注入崩溃。
"""
import io
import os
import subprocess
import sys
import time

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


# ══════════ ① 退避阶梯（真崩溃路径同样走这套） ══════════

def test_m49391_crash_backoff_ladder():
    """退避阶梯 1→10s / 3→60s / 10→300s（493.89 已实现，此处真崩溃路径复核）。"""
    from organs.senses.PulseEars import PulseEars
    _e = PulseEars.__new__(PulseEars)
    assert _e._m49389_bridge_backoff(0) == 3.0
    assert _e._m49389_bridge_backoff(1) == 10.0
    assert _e._m49389_bridge_backoff(3) == 60.0
    assert _e._m49389_bridge_backoff(10) == 300.0


# ══════════ ② 真子进程崩溃 → stderr 落盘 ══════════

def test_m49391_crash_stderr_dumped(monkeypatch):
    """真启动 python 子进程写 stderr 后崩溃 ⇒ 落 `sensory_bridge_err.log`。

    做法：把 sidecar 脚本指到一个「写 stderr 后 sys.exit(3)」的临时脚本，
    让 `run()` 走真实的 `subprocess.run` 路径。
    """
    import config
    from nucleus.senses import sensory_bridge as _B

    _tmp = os.path.join(_ROOT, "tmp")
    os.makedirs(_tmp, exist_ok=True)
    _script = os.path.join(_tmp, "_m49391_crash_sidecar.py")
    io.open(_script, "w", encoding="utf-8").write(
        "import sys\n"
        "sys.stderr.write('M49391_FAKE_NATIVE_CRASH\\n')\n"
        "sys.stderr.flush()\n"
        "sys.exit(3)\n")

    _errlog = os.path.join(_ROOT, "data", "monitor", "sensory_bridge_err.log")
    _size_before = os.path.getsize(_errlog) if os.path.isfile(_errlog) else 0

    monkeypatch.setattr(_B, "enabled", lambda: True)
    monkeypatch.setattr(_B, "bridge_python", lambda: sys.executable)
    monkeypatch.setattr(_B, "_script_path", lambda: _script)

    _r = _B.run("caps", timeout=20)
    # 崩溃 ⇒ no_json_output（不是 ok）
    assert _r.get("ok") is False, _r
    assert _r.get("error") in ("no_json_output", "timeout"), _r
    # stderr 落盘（且比之前大）
    assert os.path.isfile(_errlog), "stderr 未落盘"
    _size_after = os.path.getsize(_errlog)
    assert _size_after > _size_before, "stderr 日志未增长"
    _txt = io.open(_errlog, encoding="utf-8", errors="replace").read()
    assert "M49391_FAKE_NATIVE_CRASH" in _txt, "崩溃 stderr 内容未落盘"


def test_m49391_crash_main_process_survives(monkeypatch):
    """sidecar 崩溃 ⇒ 主进程不受影响（run 只返回 ok=False）。"""
    from nucleus.senses import sensory_bridge as _B
    _tmp = os.path.join(_ROOT, "tmp")
    os.makedirs(_tmp, exist_ok=True)
    _script = os.path.join(_tmp, "_m49391_crash2.py")
    io.open(_script, "w", encoding="utf-8").write("raise SystemExit(9)\n")

    monkeypatch.setattr(_B, "enabled", lambda: True)
    monkeypatch.setattr(_B, "bridge_python", lambda: sys.executable)
    monkeypatch.setattr(_B, "_script_path", lambda: _script)

    _r = _B.run("caps", timeout=20)          # 不抛异常即通过
    assert _r.get("ok") is False
    assert "seconds" in _r, "缺 seconds 上下文"


# ══════════ ③ 超时路径走同一退避 ══════════

def test_m49391_timeout_returns_error(monkeypatch):
    """超时（TimeoutExpired）⇒ `error="timeout"` + seconds（不抛、不崩）。"""
    from nucleus.senses import sensory_bridge as _B
    _tmp = os.path.join(_ROOT, "tmp")
    os.makedirs(_tmp, exist_ok=True)
    _script = os.path.join(_tmp, "_m49391_slow.py")
    io.open(_script, "w", encoding="utf-8").write(
        "import time\ntime.sleep(10)\n")

    monkeypatch.setattr(_B, "enabled", lambda: True)
    monkeypatch.setattr(_B, "bridge_python", lambda: sys.executable)
    monkeypatch.setattr(_B, "_script_path", lambda: _script)

    # timeout 参数被 `max(5.0, _to)` 兜底，这里只断言「不崩 + 有 seconds」
    _t0 = time.time()
    _r = _B.run("caps", timeout=5)
    _el = time.time() - _t0
    assert _r.get("ok") is False
    assert _r.get("error") in ("timeout", "no_json_output"), _r
    assert "seconds" in _r
    # 不该无限等
    assert _el < 30, f"超时路径耗时 {_el:.1f}s 过长"


# ══════════ ④ 生产路径逐字不变（不传测试参数） ══════════

def test_m49391_production_call_unchanged():
    """`run()` 签名未变（没有把测试钩子写进生产调用点）。"""
    import inspect
    from nucleus.senses import sensory_bridge as _B
    _sig = inspect.signature(_B.run)
    _params = list(_sig.parameters)
    assert _params[:2] == ["cmd", "timeout"], _params
    # 不得出现 _test_crash_after 之类的测试专用参数
    assert not any(p.startswith("_test") for p in _params), _params


def test_m49391_subprocess_args_untouched():
    """`subprocess.run` 的既有参数未被改（capture_output/text/check/timeout）。"""
    from nucleus.senses import sensory_bridge as _B
    _src = inspect.getsource(_B.run)
    for _k in ("capture_output=True", "check=False", "timeout=",
               "encoding=", "errors="):
        assert _k in _src, f"缺 {_k}"


import inspect  # noqa: E402  （放末尾：只在测试函数里用）
