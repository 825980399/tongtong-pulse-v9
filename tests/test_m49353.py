"""493.53 批 · 闭环可靠性第四批（readonly 硬闸 + 灰度口径 + 切主笔门禁）—— 回归测试。"""
import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus.self_index.fastpath import (  # noqa: E402
    fastpath_gray_hit, gray_hit_rates)
from nucleus.state.recovery import RecoveryManager  # noqa: E402
from nucleus.state_committer import StateCommitter  # noqa: E402


def _mk(tmp_path):
    return StateCommitter(str(tmp_path / "lf.json"),
                          wal_path=str(tmp_path / "lf.wal"),
                          manifest_path=str(tmp_path / "manifest.json"))


# ── 刀1：readonly 硬闸 ──

def test_m49353_knife1_mark_readonly_blocks_commit(tmp_path):
    _c = _mk(tmp_path)
    _c.commit({"a": 1})
    _wal = tmp_path / "lf.wal"
    _before = _wal.read_bytes()
    _c.mark_readonly("unit_test")
    _r = _c.commit({"a": 2})
    assert _r["readonly"] is True
    assert _r["version"] is None
    assert _r["reason"] == "unit_test"
    assert _wal.read_bytes() == _before, "只读闸后不得再写 WAL"
    assert json.load(open(tmp_path / "lf.json", encoding="utf-8"))["version"] == 1


def test_m49353_knife1_manifest_ahead_blocks_write(tmp_path):
    _c = _mk(tmp_path)
    _c.commit({"a": 1})
    _mf_p = tmp_path / "manifest.json"
    _mf = json.load(open(_mf_p, encoding="utf-8"))
    _mf["version"] = 99
    _mf["last_seq"] = 99
    # ★493.60：v2 的真值在 states.life_state
    if isinstance(_mf.get("states"), dict):
        _mf["states"].setdefault("life_state", {})
        _mf["states"]["life_state"]["version"] = 99
        _mf["states"]["life_state"]["last_seq"] = 99
    with open(_mf_p, "w", encoding="utf-8") as _f:
        json.dump(_mf, _f)
    _c2 = _mk(tmp_path)
    _r = _c2.recover()
    assert _r["readonly"] is True and _r["reason"] == "manifest_ahead_readonly"
    assert _c2.readonly is True, "recover 判只读后必须置进程级闸"
    _w = _c2.commit({"b": 2})
    assert _w["version"] is None and _w["reason"] == "manifest_ahead_readonly"
    assert json.load(open(tmp_path / "lf.json", encoding="utf-8"))["version"] == 1


def test_m49353_knife1_recovery_manager_marks_committer(tmp_path):
    _c = _mk(tmp_path)
    _c.commit({"a": 1})
    _mf_p = tmp_path / "manifest.json"
    _mf = json.load(open(_mf_p, encoding="utf-8"))
    _mf["version"] = 99
    # ★493.60：v2 的真值在 states.life_state
    if isinstance(_mf.get("states"), dict):
        _mf["states"].setdefault("life_state", {})
        _mf["states"]["life_state"]["version"] = 99
    with open(_mf_p, "w", encoding="utf-8") as _f:
        json.dump(_mf, _f)
    _mgr = RecoveryManager({"life_state": _c})
    _r = _mgr.recover_all()
    assert _r["global_readonly"] is True
    assert _c.readonly is True, "RecoveryManager 必须对 readonly committer 调 mark_readonly"


# ── 刀3：启动顺序断言 ──

def test_m49353_knife3_startup_step_markers():
    with open(os.path.join(_ROOT, "main.py"), encoding="utf-8") as _f:
        _main = _f.read()
    with open(os.path.join(_ROOT, "organs", "brain", "PulseSubconscious.py"),
              encoding="utf-8") as _f:
        _sub = _f.read()
    assert "recovery: startup_step=1" in _main
    assert "startup_step=2" in _sub
    # readonly 闸必须在 set_life_state 之前定义
    _i_gate = _main.find("_readonly_gate = bool")
    _i_set = _main.find("subcon.set_life_state(life_state_info)")
    assert _i_gate != -1 and _i_set != -1 and _i_gate < _i_set


def test_m49353_knife3_readonly_skips_set_life_state():
    with open(os.path.join(_ROOT, "main.py"), encoding="utf-8") as _f:
        _src = _f.read()
    assert "and not _readonly_gate" in _src, \
        "readonly 时必须跳过 set_life_state（否则旧快照覆盖崩溃证据）"


# ── 刀4：灰度标记 + 请求级分桶 + 双指标 ──

def test_m49353_knife4_s4_marker_not_lost():
    with open(os.path.join(_ROOT, "organs", "brain", "PulseCortex.py"),
              encoding="utf-8") as _f:
        _src = _f.read()
    assert '"local_full"' in _src, "S4 全量必须有 local_full 标记（E13）"
    assert "_gray_src" in _src


def test_m49353_knife4_request_level_bucketing():
    _hits = {fastpath_gray_hit("s", "同一个问题", 50, request_id=f"r{i}")
             for i in range(30)}
    assert _hits == {True, False}, \
        f"请求级分桶应能命中/不命中都有（实得 {_hits}）"


def test_m49353_knife4_pair_level_stable():
    _v = {fastpath_gray_hit("s", "同一个问题", 50) for _ in range(20)}
    assert len(_v) == 1, "pair 级必须稳定（同 session 同 query 同桶）"


def test_m49353_knife4_dual_metrics():
    _r = gray_hit_rates([("s", "同一个问题")] * 200, 50)
    assert _r["n"] == 200
    assert _r["pair_hit_rate"] in (0.0, 100.0), "pair 级全同桶"
    assert 30.0 <= _r["request_hit_rate"] <= 70.0, \
        f"request 级应接近 50%，实得 {_r['request_hit_rate']}%"


def test_m49353_knife4_sample_gate_field():
    from tools.m49341_observation_monitor import _m49349_gray_metrics
    _d = _m49349_gray_metrics()
    assert "sample_gate" in _d
    assert _d["sample_gate"] in ("gray>=10", "shadow>=30", "insufficient")


# ── 刀2：WAL 领先 drill（临时目录） ──

def test_m49353_knife2_drill_tmp():
    from tools.m49353_wal_replay_drill import drill
    _r = drill()
    assert _r["passed"] is True, _r
    assert _r["actual"] == "wal_replay"
    assert _r["state_has_probe"] is True


# ── 刀5：故障注入默认 60s ──

def test_m49353_knife5_observe_default_60():
    import inspect

    from tools import m49351_fault_inject as _fi
    _src = inspect.getsource(_fi.main)
    assert "default=60.0" in _src, "观察窗默认值必须为 60（E6）"


# ── 刀6：manifest v2 定稿（只文档） ──

def test_m49353_knife6_v2_doc_and_v1_kept():
    _doc = os.path.join(_ROOT, "docs", "路灯与星轨对话", "设计",
                        "状态manifest_v2_schema定稿_20261117.md")
    assert os.path.isfile(_doc), "v2 schema 定稿文档必须落盘"
    with open(_doc, encoding="utf-8") as _f:
        _s = _f.read()
    assert "state_manifest/2" in _s and "迁移步骤" in _s
    with open(os.path.join(_ROOT, "nucleus", "state_committer.py"),
              encoding="utf-8") as _f:
        _src = _f.read()
    assert '"state_manifest/2"' in _src, "★493.60 刀5 已实现 v2"


# ── 刀7：切主笔门禁 8 项 ──

def test_m49353_knife7_cutover_gate_8items():
    from tools.m49353_cutover_gate import _GATES
    assert len(_GATES) == 8
    _names = [g[1] for g in _GATES]
    for _k in ("WAL 崩溃恢复", "readonly 硬闸", "盲评", "灰度", "性能", "稳定", "降级", "回滚"):
        assert any(_k in _n for _n in _names), f"缺门禁项: {_k}"
