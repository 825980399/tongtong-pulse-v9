"""493.52 批 · 闭环可靠性第三批（RecoveryManager + WAL 硬化 + 启动接线）—— 回归测试。"""
import json
import os
import sys
import tempfile

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus.state.recovery import RecoveryManager  # noqa: E402
from nucleus.state_committer import StateCommitter  # noqa: E402


def _mk(tmp_path):
    return StateCommitter(str(tmp_path / "lf.json"),
                          wal_path=str(tmp_path / "lf.wal"),
                          manifest_path=str(tmp_path / "manifest.json"))


# ── 刀1：RecoveryManager（薄编排） ──

class _FakeCommitter:
    def __init__(self, result):
        self._result = result
        self.calls = 0

    def recover(self):
        self.calls += 1
        if isinstance(self._result, Exception):
            raise self._result
        return dict(self._result)


def test_m49352_knife1_recover_all_ok():
    _mgr = RecoveryManager({
        "a": _FakeCommitter({"recovered": True, "version": 2, "reason": "wal_replay"}),
        "b": _FakeCommitter({"recovered": False, "version": 1, "reason": "already_current"}),
    })
    _r = _mgr.recover_all()
    assert _r["status"] == "ok"
    assert _r["global_readonly"] is False and _r["readonly"] == []
    assert _r["errors"] == {}
    assert _r["states"]["a"]["reason"] == "wal_replay"


def test_m49352_knife1_readonly_aggregate():
    _mgr = RecoveryManager({
        "a": _FakeCommitter({"recovered": False, "version": 1,
                             "reason": "manifest_ahead_readonly", "readonly": True}),
        "b": _FakeCommitter({"recovered": False, "version": 1, "reason": "already_current"}),
    })
    _r = _mgr.recover_all()
    assert _r["global_readonly"] is True
    assert _r["status"] == "readonly"
    assert _r["readonly"] == ["a"]


def test_m49352_knife1_errors_aggregate():
    _mgr = RecoveryManager({
        "a": _FakeCommitter(RuntimeError("boom")),
        "b": _FakeCommitter({"recovered": False, "version": 1}),
    })
    _r = _mgr.recover_all()
    assert _r["status"] == "degraded"
    assert "a" in _r["errors"] and "boom" in _r["errors"]["a"]
    assert _r["states"]["b"]["version"] == 1


# ── 刀2：启动接线（recover 在 set_life_state 之前） ──

def test_m49352_knife2_startup_order():
    _p = os.path.join(_ROOT, "main.py")
    with open(_p, encoding="utf-8") as _f:
        _src = _f.read()
    # ★493.60：参数从 {"life_state": _sc} 变成 _committers（含 life+emotion）
    _i_rec = _src.find("RecoveryManager(_committers)")
    if _i_rec == -1:
        _i_rec = _src.find("RecoveryManager({")
    _i_set = _src.find("subcon.set_life_state(life_state_info)")
    assert _i_rec != -1, "main.py 未接线 RecoveryManager"
    assert _i_set != -1, "main.py 未找到 set_life_state"
    assert _i_rec < _i_set, "必须先 recover_all 再 set_life_state（D1 顺序）"
    assert "recovery:" in _src, "启动日志必须有 recovery: 前缀"


def test_m49352_knife2_recovered_state_overrides_snapshot():
    """回放态优先：main.py 必须用 _recovered_state 覆盖旧快照。"""
    _p = os.path.join(_ROOT, "main.py")
    with open(_p, encoding="utf-8") as _f:
        _src = _f.read()
    assert "_recovered_state" in _src
    assert "{**(life_state_info or {}), **_recovered_state}" in _src


# ── 刀3：D4 manifest 版本护栏 ──

def test_m49352_knife3_manifest_ahead_readonly(tmp_path):
    _c = _mk(tmp_path)
    for _i in range(9):
        _c.commit({"i": _i})
    _mf_p = tmp_path / "manifest.json"
    _mf = json.load(open(_mf_p, encoding="utf-8"))
    _mf["version"] = 10
    _mf["last_seq"] = 10
    # ★493.60：v2 的真值在 states.life_state
    if isinstance(_mf.get("states"), dict):
        _mf["states"].setdefault("life_state", {})
        _mf["states"]["life_state"]["version"] = 10
        _mf["states"]["life_state"]["last_seq"] = 10
    with open(_mf_p, "w", encoding="utf-8") as _f:
        json.dump(_mf, _f)
    _r = _mk(tmp_path).recover()
    assert _r["readonly"] is True
    assert _r["reason"] == "manifest_ahead_readonly"
    assert _r["version"] == 9
    # 不重建 manifest（重建会把「丢数据」掩盖成「已恢复」）
    assert json.load(open(_mf_p, encoding="utf-8"))["version"] == 10


# ── 刀4：D5 扫滚动 WAL 三代 ──

def test_m49352_knife4_scan_gen1(tmp_path):
    _c = _mk(tmp_path)
    for _i in range(3):
        _c.commit({"i": _i})
    _wal = tmp_path / "lf.wal"
    os.replace(_wal, str(_wal) + ".1")
    with open(_wal, "w", encoding="utf-8"):
        pass
    _r = _mk(tmp_path).recover()
    assert _r["version"] == 3, f"应扫 .1 代回放到 v3，实得 {_r['version']}"


def test_m49352_knife4_scan_gen2(tmp_path):
    _c = _mk(tmp_path)
    for _i in range(2):
        _c.commit({"i": _i})
    _wal = tmp_path / "lf.wal"
    os.replace(_wal, str(_wal) + ".2")
    with open(_wal, "w", encoding="utf-8"):
        pass
    assert _mk(tmp_path).recover()["version"] == 2


# ── 刀5：D3 降级只读（不再直写同 version） ──

def test_m49352_knife5_lock_unavailable_readonly(tmp_path, monkeypatch):
    import nucleus.state_committer as _sc
    _c = _mk(tmp_path)
    _c.commit({"a": 1})

    def _boom(*a, **kw):
        raise TimeoutError("inject lock timeout")

    monkeypatch.setattr(_sc, "_file_lock", _boom)
    _r = _c.commit({"a": 2})
    assert _r["readonly"] is True
    assert _r["version"] is None
    assert _r["reason"] == "lock_unavailable_readonly"
    # 未写入 → 版本不变
    assert json.load(open(tmp_path / "lf.json", encoding="utf-8"))["version"] == 1


# ── 刀6：D6 坏行落盘 + D8 版本缓存 ──

def test_m49352_knife6_bad_line_to_bad_file(tmp_path):
    _c = _mk(tmp_path)
    _c.commit({"a": 1})
    with open(tmp_path / "lf.wal", "a", encoding="utf-8") as _f:
        _f.write('{"broken": \n')
    _r = _mk(tmp_path).recover()
    assert _r["bad_wal_lines"] >= 1
    assert (tmp_path / "lf.wal.bad").is_file(), "坏行必须落 .bad"
    assert (tmp_path / "dead_letter.jsonl").is_file(), "必须有 dead_letter 摘要"


def test_m49352_knife6_next_version_cached(tmp_path):
    _c = _mk(tmp_path)
    _c.commit({"a": 1})
    _calls = {"n": 0}
    _orig = _c._wal_scan

    def _count():
        _calls["n"] += 1
        return _orig()

    _c._wal_scan = _count
    _c.commit({"a": 2})
    _c.commit({"a": 3})
    assert _calls["n"] == 0, "缓存就绪后 _next_version 不应再全量扫 WAL"
    assert _c.read()["version"] == 3


# ── 刀7：8 崩溃窗口（快窗口）+ 崩溃循环（3 次） ──

def test_m49352_knife7_windows_fast(tmp_path):
    from tools.m49351_fault_inject import _window_1, _window_2, _window_4, _window_8
    for _fn in (_window_1, _window_2, _window_4, _window_8):
        _t = tempfile.mkdtemp(dir=str(tmp_path))
        _r = _fn(_t)
        assert _r["passed"] is True, f"{_fn.__name__}: {_r}"


def test_m49352_knife7_crash_loop_3(tmp_path):
    from tools.m49351_fault_inject import crash_loop
    _r = crash_loop(3, str(tmp_path))
    assert _r["passed"] is True, _r
    assert _r["monotonic"] is True and _r["duplicates"] == 0
    assert _r["final_version"] == 3


# ── 刀8：死代码已删 ──

def test_m49352_knife8_get_refresh_report_removed():
    _p = os.path.join(_ROOT, "nucleus", "ContextFreshener.py")
    with open(_p, encoding="utf-8") as _f:
        _src = _f.read()
    assert "get_refresh_report" not in _src, "493.51 遗留死代码应已删除"
