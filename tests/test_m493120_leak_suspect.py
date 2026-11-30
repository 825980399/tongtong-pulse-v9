# -*- coding: utf-8 -*-
"""★493.120 批单测：判据假闭环 / GC 谷底序列 / Pass2 缓存签名·指纹·上限。

跑法：``python -m pytest tests/test_m493120_leak_suspect.py -q``

对应任务书 §一~§五 的验收：
- 刀1：step 命中时 `leak_suspect` / `leak_steady` 如实写、`why` 不再出现"非泄漏"；
        覆盖不足时 `leak_suspect=False`（护栏仍生效）。
- 刀2：GC 谷底 jsonl 追加、字段齐、`trigger` 可区分、连跑 3 次 3 行。
- 刀3：`_defs` 数量相同但 id 集合不同 ⇒ 签名不同；两者都相同 ⇒ 签名相同。
- 刀4：`recv_type` 不同 ⇒ ckey 不同；都为空 ⇒ ckey 与改前**逐字相同**。
- 刀5：条目数超限 ⇒ 落盘空 entries、不抛；正常规模 ⇒ 内容完整。
"""
from __future__ import annotations

import io
import json
import os
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus.self_awareness.CallGraphAnalyzer import CallGraphAnalyzer  # noqa: E402


# ====================== 刀1：判据假闭环 ======================

def _bare_rm(*, inst: float, steady: float, cov_s: float, step: float):
    """裸 `RuntimeMetrics`：mock 增长报告 + 造阶跃历史点。"""
    import time as _t

    from nucleus.runtime_metrics import RuntimeMetrics

    _rm = object.__new__(RuntimeMetrics)
    _now = _t.time()
    _rm._history = [
        {"ts": _now - 100.0, "mem_rss_mb": 6000.0},
        {"ts": _now - 1.0, "mem_rss_mb": 6000.0 + float(step)},
    ]
    _rm._m449_spike_since = None

    def _report(window_sec=None):
        # 稳态窗（>=1000s）返回单调参数；瞬时窗返回 inst
        if float(window_sec or 0.0) >= 1000.0:
            return {"growth_mb_per_min": float(steady), "phase": "steady",
                    "steady_window_sec": float(cov_s)}
        return {"growth_mb_per_min": float(inst), "phase": "steady"}

    _rm.get_memory_growth_report = _report  # type: ignore[assignment]
    return _rm


def test_d1_step_with_leak_writes_suspect():
    """稳态 76 ≥ 阈值 50 且阶跃 2000 ≥ 1024 ⇒ step 仍在前，但必须如实标 leak_suspect。"""
    _rm = _bare_rm(inst=76.0, steady=76.0, cov_s=1800.0, step=2000.0)
    _v = _rm._m449_growth_verdict(now=None)
    assert _v["mode"] == "step"
    assert _v["leak_suspect"] is True
    assert 75.0 <= float(_v["leak_steady"]) <= 77.0
    assert "非泄漏" not in _v["why"], "step 命中时不许把结论写死成「非泄漏」"
    assert "leak_suspect=true" in _v["why"]
    assert float(_v["step_delta"]) >= 1024.0


def test_d1_step_without_leak_not_flagged():
    """稳态 10 < 阈值 50 且阶跃 1500 ⇒ 正常加载组件，不误标。"""
    _rm = _bare_rm(inst=10.0, steady=10.0, cov_s=1800.0, step=1500.0)
    _v = _rm._m449_growth_verdict(now=None)
    assert _v["mode"] == "step"
    assert _v["leak_suspect"] is False
    assert "非泄漏" not in _v["why"]


def test_d1_cover_short_keeps_guard():
    """稳态窗覆盖不足（600s < 1800*0.9）⇒ `_leak_cond` 仍为 False（护栏不放宽）。"""
    _rm = _bare_rm(inst=76.0, steady=76.0, cov_s=600.0, step=2000.0)
    _v = _rm._m449_growth_verdict(now=None)
    assert _v["mode"] == "step"
    assert _v["steady_cover_ok"] is False
    assert _v["leak_suspect"] is False
    # 文案不许撒谎：斜率 76 是 **≥** 阈值的，原因必须写"覆盖不足"而不是"< 阈值"
    assert "覆盖" in _v["why"], _v["why"]
    assert "< 阈值" not in _v["why"], "斜率超阈值时不得写成「< 阈值」"
    assert "非泄漏" not in _v["why"]


def test_d1b_steady_leak_sets_suspect():
    """★493.120b 刀1（N1）：`steady_leak` 分支必须 `leak_suspect=True`。

    旧实现只在 `step` 分支赋值 ⇒ `mode="steady_leak"` 却落盘 `leak_suspect=false`，
    自相矛盾，会让读 JSON 的人被带偏。
    """
    _rm = _bare_rm(inst=76.0, steady=76.0, cov_s=1800.0, step=0.0)
    _v = _rm._m449_growth_verdict(now=None)
    assert _v["mode"] == "steady_leak"
    assert _v["leak_suspect"] is True
    assert 75.0 <= float(_v["leak_steady"]) <= 77.0


def test_d1b_not_triggered_not_suspect():
    """未达条件 ⇒ 统一赋值不得误标。"""
    _rm = _bare_rm(inst=10.0, steady=10.0, cov_s=1800.0, step=0.0)
    _v = _rm._m449_growth_verdict(now=None)
    assert _v["mode"] == ""
    assert _v["leak_suspect"] is False


# ====================== 刀2：GC 谷底序列 ======================

def test_d2_gc_trough_append_three_rows(tmp_path):
    """★493.120b 授权改写：适配「GC 前 / GC 后」双字段（旧单体 `rss_mb` 已删）。"""
    from nucleus.runtime_metrics import RuntimeMetrics

    _rm = object.__new__(RuntimeMetrics)
    _rm._m493120_root = str(tmp_path)
    for _i, _trg in enumerate((["rss"], ["growth"], ["rss", "growth"]), 1):
        _rm._m493120_append_gc_trough(
            rss_before=7000.0 + _i, rss_after=6900.0 + _i,
            triggers=_trg, objects=100 * _i, pause_ms=10.0 * _i)

    _p = tmp_path / "data" / "reports" / "memory" / "m2_gc_troughs.jsonl"
    assert _p.is_file()
    _rows = [json.loads(x) for x in
             io.open(_p, encoding="utf-8").read().splitlines() if x.strip()]
    assert len(_rows) == 3, "连跑 3 次必须 3 行（append 不覆盖）"
    for _r in _rows:
        for _k in ("ts", "pid", "gen", "rss_before", "rss_after",
                   "trigger", "objects", "pause_ms"):
            assert _k in _r, _k
        assert "rss_mb" not in _r, "493.120b 起删掉单体 rss_mb（避免两套口径并存）"
    assert [r["trigger"] for r in _rows] == ["rss", "growth", "rss,growth"]
    assert _rows[2]["rss_before"] == 7003.0
    assert _rows[2]["rss_after"] == 6903.0
    assert _rows[2]["objects"] == 300


def test_d2_gc_trough_wired_rss_after(tmp_path, monkeypatch):
    """★接线级：走**真实** `check_memory_alarm_detailed` ⇒ 自动 GC ⇒ jsonl 落 before/after。

    旧用例直接调函数、自己喂参数，**绕过调用点** —— 120 的「采 GC 前值」错它测不出来。
    """
    import time as _t

    import config as _cfg

    from nucleus import runtime_metrics as _rmmod
    from nucleus.runtime_metrics import RuntimeMetrics

    monkeypatch.setattr(_cfg, "ENABLE_MEMORY_AUTO_GC", True, raising=False)
    _orig_last = list(_rmmod._last_auto_gc)
    try:
        _rm = object.__new__(RuntimeMetrics)
        _now = _t.time()
        _rm._history = [{"ts": _now - 100.0, "mem_rss_mb": 6000.0},
                        {"ts": _now - 1.0, "mem_rss_mb": 8200.0}]   # 造阶跃
        _rm._m449_spike_since = None
        _rm._m493120_root = str(tmp_path)
        _rm._sample_interval = 5.0
        _rm.get_memory_growth_report = lambda window_sec=None: {
            "growth_mb_per_min": 76.0, "phase": "steady",
            "steady_window_sec": 1800.0}
        _seq = iter([8700.0, 6800.0])          # ① GC 前  ② GC 后
        _rm.get_memory_usage = lambda: {"rss_mb": next(_seq),
                                        "percent": 95.0, "vms_mb": 0.0}
        _rm._m403_alarm_transition = lambda *a, **k: None
        _rm._m449_note = lambda v: None

        _res = _rm.check_memory_alarm_detailed(threshold_percent=80.0,
                                              auto_gc=True)
        assert _res["gc_triggered"] is True
        # `_last_auto_gc` / 日志里的 `RSS=` 语义仍是「触发时（GC 前）」——本批**未改**
        assert _res["auto_gc_last"]["rss_mb"] == 8700.0
    finally:
        _rmmod._last_auto_gc[:] = _orig_last   # 模块级 list 清理，避免跨用例污染

    _p = tmp_path / "data" / "reports" / "memory" / "m2_gc_troughs.jsonl"
    _rows = [json.loads(x) for x in
             io.open(_p, encoding="utf-8").read().splitlines() if x.strip()]
    assert _rows, "接线级必须真的落一行"
    _r = _rows[-1]
    assert _r["rss_before"] == 8700.0, "rss_before 必须是 GC 前那次读数"
    assert _r["rss_after"] == 6800.0, "rss_after 必须是 **GC 之后**重新读的数"
    assert "rss_mb" not in _r
    assert "percent" in _r["trigger"] and "rss" in _r["trigger"]


# ====================== 刀3：签名数身份 ======================

def _bare_cga(defs: dict, raw_calls: list):
    _a = object.__new__(CallGraphAnalyzer)
    _a._defs = defs
    _a._raw_calls = raw_calls
    _a.project_root = "."
    return _a


def test_d3_sig_uses_def_identity_not_count():
    """数量相同、id 集合不同 ⇒ 签名必须不同（旧实现只数数量，会漏）。"""
    _a1 = _bare_cga({"m:a": [], "m:b": []}, [{"x": 1}])
    _a2 = _bare_cga({"m:a": [], "m:c": []}, [{"x": 1}])
    _s1 = _a1._m119_sig({"m"})
    _s2 = _a2._m119_sig({"m"})
    assert len(_a1._defs) == len(_a2._defs) == 2
    assert _s1 != _s2, "同一数量不同 id 集合，签名不得相同"


def test_d3_sig_same_when_identity_same():
    _a1 = _bare_cga({"m:a": [], "m:b": []}, [{"x": 1}])
    _a2 = _bare_cga({"m:b": [], "m:a": []}, [{"x": 2}])   # 顺序不同、调用数相同
    assert _a1._m119_sig({"m"}) == _a2._m119_sig({"m"})


# ====================== 刀4：ckey 补 recv_type ======================

def test_d4_ckey_distinguishes_recv_type():
    _base = {"module": "m", "caller_qual": "f", "parts": ["x", "m"],
             "kind": "static", "in_class": "A"}
    _k1 = CallGraphAnalyzer._m119_ckey(dict(_base, recv_type="C1"), "h")
    _k2 = CallGraphAnalyzer._m119_ckey(dict(_base, recv_type="C2"), "h")
    assert _k1 != _k2


def test_d4_ckey_unchanged_when_recv_type_empty():
    """`TT_TYPED_INFER=0`（默认）⇒ recv_type 恒空 ⇒ ckey 与 493.119 **逐字相同**。"""
    _rc = {"module": "m", "caller_qual": "f", "parts": ["x", "m"],
           "kind": "static", "in_class": "A"}
    _expect = "h|m|f|x.m|static|A"          # 493.119 的六段格式
    assert CallGraphAnalyzer._m119_ckey(_rc, "h") == _expect
    assert CallGraphAnalyzer._m119_ckey(dict(_rc, recv_type=""), "h") == _expect
    assert CallGraphAnalyzer._m119_ckey(dict(_rc, recv_type=None), "h") == _expect


# ====================== 刀5：缓存体积上限 ======================

def test_d5_cache_oversize_drops_entries(tmp_path, monkeypatch):
    import config as _cfg

    monkeypatch.setattr(_cfg, "M493120_PASS2_CACHE_MAX_ENTRIES", 100)
    _a = _bare_cga({}, [])
    _a.project_root = str(tmp_path)
    _a._m119_save_resolve_cache("sig-x", {"k%d" % i: ["c", "kind"]
                                         for i in range(150)})
    _p = tmp_path / "data" / "call_graph" / "pass2_cache.json"
    _d = json.loads(io.open(_p, encoding="utf-8").read())
    assert _d["sig"] == "sig-x"
    assert _d["entries"] == {}, "超限必须整表丢弃（落空 entries）"


def test_d5_cache_normal_kept(tmp_path, monkeypatch):
    import config as _cfg

    monkeypatch.setattr(_cfg, "M493120_PASS2_CACHE_MAX_ENTRIES", 100)
    _a = _bare_cga({}, [])
    _a.project_root = str(tmp_path)
    _a._m119_save_resolve_cache("sig-y", {"k%d" % i: ["c", "kind"]
                                         for i in range(10)})
    _p = tmp_path / "data" / "call_graph" / "pass2_cache.json"
    _d = json.loads(io.open(_p, encoding="utf-8").read())
    assert len(_d["entries"]) == 10


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
