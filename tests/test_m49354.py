"""493.54 批 · 闭环可靠性第五批（心跳修复 + 09 M488 + 回滚演练）—— 回归测试。"""
import os
import sys
import time

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from organs.body.PulseHeart import PulseHeart, _m396_timer_alive  # noqa: E402

_MG = os.path.join(_ROOT, "data", "self_index", "module_graph.json")


# ── 刀1：is_self_fire 修复（P0） ──

def test_m49354_knife1_self_fire_allows_reschedule():
    """Timer 回调跑在**新线程**里：修复后必须续排（skipped=0、created+1）。

    旧实现比较 `_trigger_thread_ident == current_thread.ident` 恒 False，
    `is_alive()` 又 True ⇒ 拒绝续排（skipped+1、created 不变）。
    """
    _h = PulseHeart("心脏")
    _h.is_running = True
    _h.current_interval = 0.5
    _res = {}

    def _cb():
        _res["created_before"] = int(getattr(_h, "_m396_sched_created", 0))
        _h._schedule_next_beat()
        _res["skipped_after"] = int(getattr(_h, "_m396_sched_skipped", 0))
        _res["created_after"] = int(getattr(_h, "_m396_sched_created", 0))

    _h._trigger_heartbeat = _cb
    _h._schedule_next_beat()          # 建第一拍（created=1）
    time.sleep(1.2)                   # 等 Timer 线程回调
    assert _res, "Timer 回调未执行"
    assert _res["skipped_after"] == 0, "修复后不得再拒绝续排"
    assert _res["created_after"] == _res["created_before"] + 1, \
        f"应新建下一拍 Timer，实得 created {_res}"


def test_m49354_knife1_source_uses_identity():
    with open(os.path.join(_ROOT, "organs", "body", "PulseHeart.py"),
              encoding="utf-8") as _f:
        _src = _f.read()
    assert "current_timer is current_thread" in _src, \
        "is_self_fire 必须用对象同一性判断（不得再用 _trigger_thread_ident 比较）"


# ── 刀2：_m396_timer_alive 传 _me + beat 5 段耗时 ──

def test_m49354_knife2_timer_alive_me_passthrough():
    class _T:
        def is_alive(self):
            return False

    _t = _T()
    assert _m396_timer_alive(_t) is False
    assert _m396_timer_alive(_t, _me=_t) is True, \
        "正在跑的那一拍（_me is timer）必须放行"


def test_m49354_knife2_beat_segments_logged():
    with open(os.path.join(_ROOT, "organs", "body", "PulseHeart.py"),
              encoding="utf-8") as _f:
        _src = _f.read()
    for _seg in ("publish=", "status=", "rate=", "emit=", "log=", "total="):
        assert _seg in _src, f"beat 分段耗时缺 {_seg}"


# ── 刀4：09 过滤 M488（真实订阅者排第一） ──

def test_m49354_knife4_m488_sorted_last():
    if not os.path.isfile(_MG):
        pytest.skip("module_graph.json 缺失（data gitignored）")
    from nucleus.self_index.exporters import export_event_subscribers
    _d = export_event_subscribers()
    _subs = ((_d.get("events") or {}).get("heart.beat") or [])
    if not _subs:
        pytest.skip("heart.beat 订阅表为空")
    _srcs = [str(s.get("source") or "") for s in _subs]
    if "InfoField.event_ledger(M488)" in _srcs:
        assert _srcs.index("InfoField.event_ledger(M488)") == len(_srcs) - 1, \
            "M488 账本源必须排最后"
    assert str(_subs[0].get("organ") or "") != "InfoField"


def test_m49354_knife4_answer_bloodvessel_first():
    if not os.path.isfile(_MG):
        pytest.skip("module_graph.json 缺失（data gitignored）")
    from nucleus.self_index.fastpath import self_query_fastpath_explain as _f
    _a = str(_f("哪个器官订阅heart.beat").get("answer") or "")
    assert "PulseBloodVessel" in _a
    _i_if = _a.find("InfoField")
    assert _i_if == -1 or _a.find("PulseBloodVessel") < _i_if, \
        f"血管应排在 InfoField 之前：{_a}"


# ── 刀5：回滚演练 ──

def test_m49354_knife5_rollback_drill():
    from tools.m49354_rollback_drill import drill
    _r = drill()
    assert _r["passed"] is True, _r
    assert _r["local_before"] > 0, "pct=1 时应有 local_* 标记"
    assert _r["local_after"] == 0, "pct=0 后不得再有 local_*"


# ── 刀6：切主笔门禁（8 项 + 证据来源） ──

def test_m49354_knife6_gate_evidence():
    from tools.m49353_cutover_gate import _EVIDENCE, _GATES
    assert len(_GATES) == 8
    assert set(_EVIDENCE) == set(range(1, 9)), "每项都要有证据来源"


# ── 刀7：情绪写入频率 ──

def test_m49354_knife7_hormone_freq():
    from tools.m49354_hormone_freq import measure
    _r = measure()
    assert _r["assignments"], "必须找出情绪赋值点"
    assert any(a["func"] == "_on_detect" for a in _r["assignments"])
    assert _r["recommendation"]
    assert _r["estimated_events_per_minute"] >= 0
