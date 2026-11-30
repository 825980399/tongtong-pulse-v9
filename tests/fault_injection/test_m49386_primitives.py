"""493.86 刀6：故障注入五类原语（延迟/异常/取消/队列满/半写）。

放在 `tests/fault_injection/` 下（与生产代码隔离；`tools/fault_inject.py`
本身带生产态 import 守卫）。
"""
import io
import os
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
if os.path.join(_ROOT, "tools") not in sys.path:
    sys.path.insert(0, os.path.join(_ROOT, "tools"))


def test_49386_fault_delay():
    from fault_inject import inject_delay
    with inject_delay(0.05) as _d:
        _t0 = time.time()
        _d["fn"]()
        assert time.time() - _t0 >= 0.04


def test_49386_fault_exception():
    from fault_inject import inject_exception
    with inject_exception(ValueError("boom")) as _f:
        try:
            _f()
            raise AssertionError("应当抛异常")
        except ValueError as _e:
            assert "boom" in str(_e)


def test_49386_fault_cancel():
    from fault_inject import inject_cancel
    with inject_cancel() as _c:
        assert _c["cancelled"] is True
        assert _c["fn"]() is None


def test_49386_fault_queue_full():
    from fault_inject import inject_queue_full
    with inject_queue_full(2) as _q:
        assert _q["put"]("a") is True
        assert _q["put"]("b") is True
        assert _q["put"]("c") is False, "满队列应拒绝"
        assert _q["is_full"]() is True
        assert _q["qsize"]() == 2


def test_49386_fault_half_write():
    from fault_inject import inject_half_write
    with inject_half_write(4) as _w:
        try:
            _w.write(b"0123456789")
            raise AssertionError("应当抛半写异常")
        except OSError as _e:
            assert "half-write" in str(_e)
        assert bytes(_w.data) == b"0123", f"实际写入：{_w.data!r}"


def test_49386_fault_primitives_registry():
    from fault_inject import M49386_PRIMITIVES
    assert set(M49386_PRIMITIVES) == {"delay", "exception", "cancel",
                                      "queue_full", "half_write"}


def test_49386_fault_production_import_blocked():
    """生产态（PULSE_FRAMEWORK_RUNNING=1）import 必须失败。"""
    import subprocess
    _env = dict(os.environ)
    _env["PULSE_FRAMEWORK_RUNNING"] = "1"
    _p = subprocess.run(
        [sys.executable, "-X", "utf8", "-c",
         "import sys; sys.path.insert(0,'tools'); import fault_inject"],
        cwd=_ROOT, capture_output=True, text=True, timeout=120,
        encoding="utf-8", errors="replace", env=_env, check=False)
    assert _p.returncode != 0, "生产态仍可 import（守卫失效）"
    assert "生产运行态禁止" in (_p.stderr or ""), (_p.stderr or "")[-300:]
