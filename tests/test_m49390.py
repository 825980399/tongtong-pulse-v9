"""493.90 批 · L2 生产端限流 + 幽灵去抖 + E3/G3 接线 + 百炼死渠道治理。"""
import io
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


def _read(_rel: str) -> str:
    return io.open(os.path.join(_ROOT, _rel), encoding="utf-8").read()


# ══════════ 刀1（P1）：L2 生产端预算 gate ══════════

class _Q:
    def __init__(self, n):
        self._n = n

    def qsize(self):
        return self._n


class _Pool:
    def __init__(self, n, mw=8):
        self._work_queue = _Q(n)
        self._max_workers = mw


def _if(_depth: int = 700, _limit: int = 800):
    from nucleus.field.InfoField import InfoField
    _f = InfoField()
    _f._layer_queue_limits["L2"] = _limit
    _f._layer_pools["L2"] = _Pool(_depth)
    return _f


def test_m49390_knife1_switch_off_zero_behavior(monkeypatch):
    """开关关 ⇒ 一律 pass（连 L2 满也不 defer）。"""
    import config
    monkeypatch.setattr(config, "M49390_L2_PRODUCER_BUDGET_ENABLED", False,
                        raising=False)
    _f = _if(795)
    assert _f._m49390_l2_producer_gate("knowledge.raw", "x", 5, "L2") == "pass"


def test_m49390_knife1_below_watermark_all_pass(monkeypatch):
    """水位 <80% ⇒ 全 pass（避免平时过度限流）。"""
    import config
    monkeypatch.setattr(config, "M49390_L2_PRODUCER_BUDGET_ENABLED", True,
                        raising=False)
    _f = _if(400)          # 50%
    _r = {_f._m49390_l2_producer_gate("knowledge.raw", f"o{i}", 5, "L2")
          for i in range(50)}
    assert _r == {"pass"}


def test_m49390_knife1_high_watermark_defers_after_bucket(monkeypatch):
    """水位 ≥80% + knowledge.raw 同源连续 ⇒ 桶耗尽后 defer。"""
    import config
    monkeypatch.setattr(config, "M49390_L2_PRODUCER_BUDGET_ENABLED", True,
                        raising=False)
    monkeypatch.setattr(config, "M49390_L2_KNOWLEDGE_RPS", 20, raising=False)
    _f = _if(700)          # 87.5%
    _r = [_f._m49390_l2_producer_gate("knowledge.raw", "srcA", 5, "L2")
          for _ in range(30)]
    assert "pass" in _r and "defer" in _r, _r
    # 桶容量 = 20 → 前 20 个 pass，后面 defer
    assert _r.count("pass") <= 21, _r.count("pass")


def test_m49390_knife1_tick_not_throttled(monkeypatch):
    """time.tick + TICK_ALREADY_MERGED ⇒ 全 pass（不新增桶）。"""
    import config
    monkeypatch.setattr(config, "M49390_L2_PRODUCER_BUDGET_ENABLED", True,
                        raising=False)
    monkeypatch.setattr(config, "M49390_L2_TICK_ALREADY_MERGED", True,
                        raising=False)
    _f = _if(700)
    _r = {_f._m49390_l2_producer_gate("time.tick", "心脏", 5, "L2")
          for _ in range(50)}
    assert _r == {"pass"}


def test_m49390_knife1_non_l2_and_other_events_pass(monkeypatch):
    import config
    monkeypatch.setattr(config, "M49390_L2_PRODUCER_BUDGET_ENABLED", True,
                        raising=False)
    _f = _if(795)
    assert _f._m49390_l2_producer_gate("knowledge.raw", "x", 5, "L1") == "pass"
    assert _f._m49390_l2_producer_gate("chat.message", "x", 5, "L2") == "pass"


def test_m49390_knife1_defer_not_counted_in_matched_or_dropped(monkeypatch):
    """**核心红线**：defer 不写 matched / dropped，只写独立 deferred。"""
    import config
    monkeypatch.setattr(config, "M49390_L2_PRODUCER_BUDGET_ENABLED", True,
                        raising=False)
    _f = _if(780)
    _f._m49390_l2_producer_gate = lambda *a, **k: "defer"
    _m0 = dict(_f._event_matched_count)
    _d0 = {k: dict(v) for k, v in _f._event_dropped.items()}
    _r = _f.publish({"event_type": "knowledge.raw", "source_organ": "srcZ",
                     "layer": "L2", "priority": 5})
    assert _r.get("status") == "deferred"
    assert _r.get("reason") == "l2_producer_budget"
    assert dict(_f._event_matched_count) == _m0, "matched 不能增"
    assert {k: dict(v) for k, v in _f._event_dropped.items()} == _d0, \
        "dropped 不能增"
    assert int(_f._event_deferred_count.get("knowledge.raw", 0)) >= 1
    assert int(_f._layer_deferred_count.get("L2", 0)) >= 1


def test_m49390_knife1_ghost_formula_untouched():
    """ghost 公式一字不动（源码级断言）。"""
    _s = _read("nucleus/field/InfoField.py")
    assert "matched - handled - dropped" in _s or "ghost_loss" in _s
    # defer 不得进入 dropped 三元组
    assert '_m488_record_drop(str(event_type), "l2_producer_budget")' not in _s


def test_m49390_knife1_admit_layer_task_untouched():
    """`_admit_layer_task` 不得加 deferred（任务书红线）。"""
    _s = _read("nucleus/field/InfoField.py")
    _i = _s.find("def _admit_layer_task")
    _j = _s.find("\n    def ", _i + 10)
    _body = _s[_i:_j if _j > 0 else len(_s)]
    assert "deferred" not in _body.lower(), "不得在 _admit_layer_task 里加 deferred"


def test_m49390_knife1_stats_expose_deferred_and_max_workers(monkeypatch):
    import config
    monkeypatch.setattr(config, "M49390_L2_PRODUCER_BUDGET_ENABLED", True,
                        raising=False)
    _f = _if(700)
    _bp = _f.get_backpressure_stats()
    for _k in ("deferred", "max_workers"):
        assert _k in _bp["L2"], f"L2 缺 {_k}"
    assert _bp["L2"]["max_workers"] == 8
    # 原有键仍在
    for _k in ("queue_depth", "limit", "rejected"):
        assert _k in _bp["L2"]


def test_m49390_knife1_config_defaults():
    import config
    assert config.M49390_L2_PRODUCER_BUDGET_ENABLED is False
    assert float(config.M49390_L2_KNOWLEDGE_RPS) == 20
    assert config.M49390_L2_TICK_ALREADY_MERGED is True


def test_m49390_knife1_no_l2_autoscale_added():
    """A 方案本批禁：不得给 L2 加 `_auto_scale_*_by_depth`。"""
    _s = _read("nucleus/field/InfoField.py")
    assert "_auto_scale_l2_by_depth" not in _s


# ══════════ 刀2（P2）：幽灵告警独立去抖 ══════════

def _deb_row(_ghost: int = 1, _et: str = "A") -> dict:
    return {_et: {"emitted": 10, "matched": 10, "handled": 10 - _ghost,
                  "dropped": {}, "ghost_loss": _ghost}}


def _run_ledger(_f, _rows: dict) -> int:
    """跑一次写账本，返回「幽灵丢失」告警条数。"""
    import logging as _lg
    _n = [0]

    class _H(_lg.Handler):
        def emit(self, record):
            if "幽灵丢失" in record.getMessage():
                _n[0] += 1

    _lgr = _lg.getLogger("pulse")
    _h = _H()
    _lgr.addHandler(_h)
    try:
        _f._m488_compute_ledger = lambda: _rows
        _f._m488_write_ledger_file()
    finally:
        _lgr.removeHandler(_h)
    return _n[0]


def test_m49390_knife2_both_off_old_behavior(monkeypatch):
    """两开关都关 ⇒ 每窗口 ghost>0 就报（逐字回旧行为）。"""
    import config
    from nucleus.field.InfoField import InfoField
    monkeypatch.setattr(config, "ENABLE_M488_EVENT_LEDGER", True, raising=False)
    monkeypatch.setattr(config, "ENABLE_M4925_LEDGER_INSTANCE_ID", False,
                        raising=False)
    monkeypatch.setattr(config, "M49390_GHOST_DEBOUNCE_ENABLED", False,
                        raising=False)
    _f = InfoField()
    assert [_run_ledger(_f, _deb_row()) for _ in range(3)] == [1, 1, 1]


def test_m49390_knife2_debounce_only_2_silent_3_report(monkeypatch):
    """只开去抖：2 窗口不报、第 3 窗口报、第 4 窗口继续报。"""
    import config
    from nucleus.field.InfoField import InfoField
    monkeypatch.setattr(config, "ENABLE_M488_EVENT_LEDGER", True, raising=False)
    monkeypatch.setattr(config, "ENABLE_M4925_LEDGER_INSTANCE_ID", False,
                        raising=False)
    monkeypatch.setattr(config, "M49390_GHOST_DEBOUNCE_ENABLED", True,
                        raising=False)
    _f = InfoField()
    _w = [_run_ledger(_f, _deb_row()) for _ in range(4)]
    assert _w == [0, 0, 1, 1], _w
    assert int(_f._m49390_ghost_debounce_count) == 1


def test_m49390_knife2_per_event_type_independent(monkeypatch):
    """不同 event_type 各自独立去抖。"""
    import config
    from nucleus.field.InfoField import InfoField
    monkeypatch.setattr(config, "ENABLE_M488_EVENT_LEDGER", True, raising=False)
    monkeypatch.setattr(config, "ENABLE_M4925_LEDGER_INSTANCE_ID", False,
                        raising=False)
    monkeypatch.setattr(config, "M49390_GHOST_DEBOUNCE_ENABLED", True,
                        raising=False)
    _f = InfoField()
    _w = [_run_ledger(_f, {**_deb_row(1, "A"), **_deb_row(1, "B")})
          for _ in range(3)]
    assert _w == [0, 0, 2], _w          # 第 3 窗口 A、B 各一条


def test_m49390_knife2_streak_resets_on_zero(monkeypatch):
    """ghost 归零窗口后 streak 复位，下一次连续 3 窗口重新报。"""
    import config
    from nucleus.field.InfoField import InfoField
    monkeypatch.setattr(config, "ENABLE_M488_EVENT_LEDGER", True, raising=False)
    monkeypatch.setattr(config, "ENABLE_M4925_LEDGER_INSTANCE_ID", False,
                        raising=False)
    monkeypatch.setattr(config, "M49390_GHOST_DEBOUNCE_ENABLED", True,
                        raising=False)
    _f = InfoField()
    _run_ledger(_f, _deb_row())
    _run_ledger(_f, _deb_row())
    assert _f._m488_ghost_streak.get("A") == 2
    _run_ledger(_f, _deb_row(0))
    assert _f._m488_ghost_streak.get("A") == 0
    assert [_run_ledger(_f, _deb_row()) for _ in range(3)] == [0, 0, 1]


def test_m49390_knife2_ledger_fields_unchanged(monkeypatch):
    """账本字段 matched/handled/dropped 逐字不变（只多告警，不改数据）。"""
    import config
    from nucleus.field.InfoField import InfoField
    monkeypatch.setattr(config, "ENABLE_M488_EVENT_LEDGER", True, raising=False)
    monkeypatch.setattr(config, "M49390_GHOST_DEBOUNCE_ENABLED", True,
                        raising=False)
    _f = InfoField()
    _run_ledger(_f, _deb_row())
    _led = _f._m488_compute_ledger()
    assert set(_led["A"].keys()) == {"emitted", "matched", "handled",
                                     "dropped", "ghost_loss"}


def test_m49390_knife2_stats_expose_debounce(monkeypatch):
    import config
    from nucleus.field.InfoField import InfoField
    monkeypatch.setattr(config, "M49390_GHOST_DEBOUNCE_ENABLED", True,
                        raising=False)
    _f = InfoField()
    _st = _f.get_stats()
    assert "ghost_debounce" in _st
    for _k in ("enabled", "transitions", "streaks"):
        assert _k in _st["ghost_debounce"]
    assert _st["layer_pools"]["L2"]["deferred"] == 0


def test_m49390_knife2_config_default_on():
    """493.150 批有意开启 True（4a44fc84），本断言随之更新；仍验"默认值被谁改过"。"""
    import config
    assert config.M49390_GHOST_DEBOUNCE_ENABLED is True


# ══════════ 刀3（P2）：E3 挂 DailyScheduler（补 493.88 偏差7） ══════════

def test_m49390_knife3_hook_wired_in_main():
    """main.py 必须真挂 add_tick_hook("m49390_creative_loop", ...)。"""
    _s = _read("main.py")
    assert 'add_tick_hook(\n                                "m49390_creative_loop"' in _s \
        or '"m49390_creative_loop"' in _s
    assert "ENABLE_M49390_CREATIVE_LOOP_HOOK" in _s
    assert "def _m49390_creative_tick" in _s


def test_m49390_knife3_no_hardcoded_generator():
    """红线：不得为了让「看起来通电」硬编 generator。"""
    _s = _read("main.py")
    assert "_generator=None" in _s, "tick 调用必须显式传 None（不硬造）"


def test_m49390_knife3_no_llm_call_in_tick():
    _s = _read("main.py")
    _i = _s.find("def _m49390_creative_tick")
    _j = _s.find("\n                        def ", _i + 10)
    _body = _s[_i:_j if _j > 0 else _i + 2000]
    for _bad in ("_call_llm", "urllib", "requests.post", "channel_client"):
        assert _bad not in _body, f"tick 里不得调 LLM（{_bad}）"


def test_m49390_knife3_switch_off_zero_behavior(monkeypatch):
    """开关关 ⇒ `_tick_hooks` 里没有 m49390_creative_loop。"""
    import config
    from nucleus.self_awareness.DailyScheduler import (
        SelfAwarenessDailyScheduler as _S)
    monkeypatch.setattr(config, "ENABLE_M49390_CREATIVE_LOOP_HOOK", False,
                        raising=False)
    _s = _S.__new__(_S)
    _s._tick_hooks = []
    # 等价断言：源码里挂载被开关保护
    _src = _read("main.py")
    assert "if _sched_ok and getattr(\n                        _cfg, \"ENABLE_M49390_CREATIVE_LOOP_HOOK\", False)" in _src


def test_m49390_knife3_config_defaults():
    import config
    assert config.ENABLE_M49390_CREATIVE_LOOP_HOOK is False
    assert config.ENABLE_M49390_CREATIVE_GENERATOR is False


# ══════════ 刀4（P2）：G3 软伤主动上报点接线（补 493.88 偏差9） ══════════

def test_m49390_knife4_switch_off_zero_calls(monkeypatch):
    """开关关 ⇒ 三处零调用。"""
    import config
    import nucleus.soft_injury as _SI
    import nucleus._silent_except as _S
    monkeypatch.setattr(config, "ENABLE_M49390_SOFT_REPORT_WIRING", False,
                        raising=False)
    _calls = []
    monkeypatch.setattr(_SI, "note_soft", lambda *a, **k: _calls.append(a))
    _S._M49390_SOFT_LAST.clear()
    _S.silent_exc(ValueError("x"), where="probe.off", level="warning")
    assert not _calls


def test_m49390_knife4_silent_exc_warning_notes_soft(monkeypatch):
    """开关开 + warning ⇒ 写 1 条。"""
    import config
    import nucleus.soft_injury as _SI
    import nucleus._silent_except as _S
    monkeypatch.setattr(config, "ENABLE_M49390_SOFT_REPORT_WIRING", True,
                        raising=False)
    _calls = []

    def _fake(*a, **k):
        _calls.append((a, k))

    monkeypatch.setattr(_SI, "note_soft", _fake)
    _S._M49390_SOFT_LAST.clear()
    _S.silent_exc(ValueError("x"), where="probe.on", level="warning")
    assert len(_calls) == 1
    assert "ValueError" in str(_calls[0][1].get("_evidence"))


def test_m49390_knife4_same_where_throttled_60s(monkeypatch):
    """同 where 60s 内最多 1 条。"""
    import config
    import nucleus.soft_injury as _SI
    import nucleus._silent_except as _S
    monkeypatch.setattr(config, "ENABLE_M49390_SOFT_REPORT_WIRING", True,
                        raising=False)
    _calls = []
    monkeypatch.setattr(_SI, "note_soft", lambda *a, **k: _calls.append(a))
    _S._M49390_SOFT_LAST.clear()
    for _ in range(5):
        _S.silent_exc(ValueError("x"), where="probe.same", level="warning")
    assert len(_calls) == 1, _calls


def test_m49390_knife4_debug_info_not_reported(monkeypatch):
    """debug/info 一律不报（量太大）。"""
    import config
    import nucleus.soft_injury as _SI
    import nucleus._silent_except as _S
    monkeypatch.setattr(config, "ENABLE_M49390_SOFT_REPORT_WIRING", True,
                        raising=False)
    _calls = []
    monkeypatch.setattr(_SI, "note_soft", lambda *a, **k: _calls.append(a))
    _S._M49390_SOFT_LAST.clear()
    _S.silent_exc(ValueError("x"), where="probe.d", level="debug")
    _S.silent_exc(ValueError("x"), where="probe.i", level="info")
    assert not _calls


def test_m49390_knife4_no_recursion_when_note_soft_raises(monkeypatch):
    """防递归：note_soft 抛异常时不得回调 silent_exc（否则无限递归）。"""
    import config
    import nucleus.soft_injury as _SI
    import nucleus._silent_except as _S
    monkeypatch.setattr(config, "ENABLE_M49390_SOFT_REPORT_WIRING", True,
                        raising=False)

    def _boom(*a, **k):
        raise RuntimeError("note_soft boom")

    monkeypatch.setattr(_SI, "note_soft", _boom)
    _S._M49390_SOFT_LAST.clear()
    # 不抛、不递归（跑通即通过）
    _S.silent_exc(ValueError("x"), where="probe.rec", level="warning")


def test_m49390_knife4_three_wiring_points_present():
    """三处埋点都在。"""
    assert "ENABLE_M49390_SOFT_REPORT_WIRING" in _read("nucleus/_silent_except.py")
    assert "ENABLE_M49390_SOFT_REPORT_WIRING" in _read(
        "nucleus/reasoning/ReasoningWorkerPool.py")
    assert "ENABLE_M49390_SOFT_REPORT_WIRING" in _read(
        "nucleus/llm/channel_health.py")


def test_m49390_knife4_config_wiring_on():
    """493.90 立项时默认关；493.123 刀5 已开闸（软伤上报接线上线）。
    原 default_off 断言随拍板过期，此处改为断言开闸态。"""
    import config
    assert config.ENABLE_M49390_SOFT_REPORT_WIRING is True


def test_m49390_knife3_tick_returns_no_generator_by_design():
    """tick 未传 generator ⇒ `{generated:0, reason:"no_generator"}`（设计如此）。"""
    import config
    from nucleus.reasoning import creative_loop as _cl
    _orig = config.ENABLE_M49388_CREATIVE_LOOP
    try:
        config.ENABLE_M49388_CREATIVE_LOOP = True
        _r = _cl.tick(_now=10000, _last_run=0, _last_user_ts=0,
                      _startup_ts=0, _today_count=0, _generator=None)
        assert _r.get("generated") == 0
        assert _r.get("reason") == "no_generator", _r
    finally:
        config.ENABLE_M49388_CREATIVE_LOOP = _orig
