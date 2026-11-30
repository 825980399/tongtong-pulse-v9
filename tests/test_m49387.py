"""493.87 批 · 40 项综合优化 P2 接线（刀1-刀7）。"""
import io
import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


def _read(_rel: str) -> str:
    return io.open(os.path.join(_ROOT, _rel), encoding="utf-8").read()


# ══════════ 刀1：资源预算快照 ══════════

def test_m49387_knife1_snapshot_fields():
    from nucleus.ResourceBudget import ResourceBudget
    _b = ResourceBudget()
    _b.register_consumer("act", 10.0, "desc")
    _s = _b.get_budget_report()["snapshot"]
    for _k in ("load", "limit", "in_use", "utilization", "denied",
               "denied_total", "is_high_load"):
        assert _k in _s, f"缺字段 {_k}"


def test_m49387_knife1_denied_recorded_on_high_load():
    """heavy 档高耗动作被拒 + denied 有记录。"""
    from nucleus.ResourceBudget import ResourceBudget
    _b = ResourceBudget(load_probe=lambda: "heavy")
    _b.register_consumer("a", 50.0)
    _b.register_consumer("b", 50.0)
    _b.acquire("a")
    _b.acquire("b")
    _s = _b.get_budget_report()["snapshot"]
    assert _s["denied_total"] >= 1
    assert _s["is_high_load"] is True


def test_m49387_knife1_behavior_unchanged():
    """light 档 acquire 行为不变。"""
    from nucleus.ResourceBudget import ResourceBudget
    _b = ResourceBudget()
    _b.register_consumer("x", 1.0)
    assert _b.acquire("x") is True
    _b.release("x")


# ══════════ 刀2：事件驱动 + 兜底 ══════════

def test_m49387_knife2_event_trigger_and_throttle(monkeypatch):
    import time as _t
    from nucleus.self_awareness.DailyScheduler import (
        SelfAwarenessDailyScheduler as _S)
    _s = _S.__new__(_S)
    _hit = []
    _s._tick_hooks = [("h", lambda: _hit.append(1))]
    assert _s.trigger_tick_hooks("heart.beat") == 1
    _t.sleep(0.2)
    assert _s.trigger_tick_hooks("heart.beat") == 0, "节流失效"
    for _ in range(30):
        if _hit:
            break
        _t.sleep(0.05)
    assert _hit, "钩子未执行"


def test_m49387_knife2_fallback_poll_preserved():
    """60s 轮询兜底必须仍在（不停 tick 时兜底可触发）。"""
    _src = _read("nucleus/self_awareness/DailyScheduler.py")
    assert "DEFAULT_CHECK_INTERVAL_SEC = 60.0" in _src
    assert "fallback_poll" in _src
    assert "_run_tick_hooks()" in _src


def test_m49387_knife2_trigger_stats():
    from nucleus.self_awareness.DailyScheduler import (
        SelfAwarenessDailyScheduler as _S)
    _s = _S.__new__(_S)
    _s._tick_hooks = [("h", lambda: None)]
    _s.trigger_tick_hooks("x")
    assert int(_s._m49387_trigger_stats.get("event") or 0) == 1


# ══════════ 刀3：锁等待直方图 ══════════

def test_m49387_knife3_histogram_buckets():
    import nucleus.field.InfoField as _M
    _M._LOCK_WAIT_HIST.clear()
    for _ms in (0.5, 0.5, 3, 8, 50, 200):
        _M._accumulate_lock_wait_by_name({"probe.lock": _ms})
    _h = _M.get_lock_wait_histogram()
    assert _h["buckets"] == {"<1ms": 2, "1-5ms": 1, "5-20ms": 1,
                             "20-100ms": 1, ">100ms": 1}
    assert _h["total"] == 6
    assert _h["p50"] is not None and _h["p95"] is not None
    assert _h["p95"] > _h["p50"]


def test_m49387_knife3_accumulator_unchanged():
    """原有按名累计器语义未变（直方图是纯旁路）。"""
    import nucleus.field.InfoField as _M
    _M._LOCK_WAIT_BY_NAME.clear()
    _M._accumulate_lock_wait_by_name({"k": 3.0})
    _M._accumulate_lock_wait_by_name({"k": 4.0})
    assert abs(_M.get_lock_wait_by_name()["k"] - 7.0) < 1e-9


# ══════════ 刀4：heart.beat 流量预算 ══════════

def test_m49387_knife4_hb_not_dropped():
    """**心跳不丢**：超预算只记账，raw_total 含全部。"""
    from nucleus.world_model.periodic_profile import (
        note_heartbeat, get_hb_budget_report)
    for _ in range(250):
        note_heartbeat("心脏", "L1")
    _r = get_hb_budget_report()
    assert _r["raw_total"] >= 250
    assert _r["dropped"] == 0, "预算不得丢心跳（生命线）"
    assert _r["per_organ"].get("心脏", 0) >= 250


def test_m49387_knife4_over_budget_recorded():
    from nucleus.world_model import periodic_profile as _P
    _P._M49387_HB["over_budget_events"] = 0
    _P._M49387_HB["over_budget_organ"] = {}
    for _ in range(0, 0):
        pass
    for _ in range(_P._M49387_HB_BUDGET_PER_ORGAN + 5):
        _P.note_heartbeat("X器官", "L2")
    _r = _P.get_hb_budget_report()
    assert _r["over_budget_events"] >= 5
    assert "X器官" in _r["over_budget_organ"]


def test_m49387_knife4_layers_counted():
    from nucleus.world_model import periodic_profile as _P
    _P._M49387_HB["window_start"] = 0.0
    _P.note_heartbeat("A", "L0")
    _P.note_heartbeat("A", "L1")
    _r = _P.get_hb_budget_report()
    assert isinstance(_r["per_layer"], dict)


# ══════════ 刀5：发射点注册表（只读） ══════════

def test_m49387_knife5_registry_generated():
    import subprocess
    _p = subprocess.run(
        [sys.executable, "-X", "utf8", "tools/m49387_emit_registry.py"],
        cwd=_ROOT, capture_output=True, text=True, timeout=300,
        encoding="utf-8", errors="replace", check=False)
    assert _p.returncode == 0, (_p.stderr or "")[-300:]
    _f = os.path.join(_ROOT, "data", "monitor", "emit_registry_49387.json")
    assert os.path.isfile(_f)
    _d = json.load(io.open(_f, encoding="utf-8"))
    assert _d["total"] > 100, _d["total"]
    assert "fingerprint" in _d
    for _row in _d["rows"][:3]:
        for _k in ("source", "event", "layer", "priority"):
            assert _k in _row


def test_m49387_knife5_check_idempotent():
    import subprocess
    _p = subprocess.run(
        [sys.executable, "-X", "utf8", "tools/m49387_emit_registry.py", "--check"],
        cwd=_ROOT, capture_output=True, text=True, timeout=300,
        encoding="utf-8", errors="replace", check=False)
    assert _p.returncode == 0, (_p.stdout or "")[-300:]


def test_m49387_knife5_emit_behavior_unchanged():
    """本刀只读：不得改任何 emit 行为（扫的是 tools/，不在生产路径）。

    注意：`m49387` 前缀在刀3/刀4 也用（锁直方图/heartbeat 预算），
    所以这里只断言**与 emit 相关的标识**没被侵入。
    """
    for _rel in ("nucleus/field/InfoField.py",
                 "nucleus/cognitive/organ_emits.py",
                 "nucleus/field/PulseCore.py"):
        _p = os.path.join(_ROOT, _rel)
        if not os.path.isfile(_p):
            continue
        _s = _read(_rel)
        assert "_m49387_emit" not in _s, f"{_rel} 被 emit 注册表侵入"
        assert "emit_registry" not in _s, f"{_rel} 嵌入了注册表逻辑"


# ══════════ 刀6：红基线过期 ══════════

def test_m49387_knife6_baseline_age_and_expiry():
    import sys as _s
    _s.path.insert(0, os.path.join(_ROOT, "tools", "ci"))
    import check_red_baseline_gate as _G
    _b = _G.load_baseline(_G.BASELINE_PATH)
    assert _b["age_days"] is not None
    assert _b["max_age_days"] == _G.M49387_BASELINE_MAX_AGE_DAYS
    try:
        _G.load_baseline(_G.BASELINE_PATH, max_age_days=0.0001)
        raise AssertionError("过期基线未被拒")
    except SystemExit:
        pass


# ══════════ 刀7：RSS 报表 ══════════

def test_m49387_knife7_report_readonly():
    import subprocess
    _p = subprocess.run(
        [sys.executable, "-X", "utf8", "tools/m49387_rss_idle_report.py"],
        cwd=_ROOT, capture_output=True, text=True, timeout=180,
        encoding="utf-8", errors="replace", check=False)
    assert _p.returncode == 0, (_p.stderr or "")[-300:]
    _f = os.path.join(_ROOT, "data", "monitor", "rss_idle_report_49387.json")
    assert os.path.isfile(_f)
    _d = json.load(io.open(_f, encoding="utf-8"))
    for _k in ("rss_mb", "level", "release_enabled", "idle_explainable",
               "advice"):
        assert _k in _d
    assert "只读" in str(_d.get("mode"))


def test_m49387_knife7_release_flag_not_changed():
    """本刀**不改开关**。"""
    import config
    assert getattr(config, "ENABLE_MEMORY_RELEASE_TREE", False) is False
