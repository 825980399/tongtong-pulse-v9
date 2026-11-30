"""493.82 批 · 追加刀C 触发源根治 + relpath 跨盘符 + A0/订阅者口径。"""
import ast
import io
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


# ══════════ 刀1：触发源（等价守卫识别）══════════

def _detect(src: str):
    # ★注意：`detect_periodic_task_no_reentry` 接收的是**源码字符串**
    #   （内部 `parse_snippet` 自己 parse）。传 AST 会静默返回 []（我曾因此误判为已修好）。
    from nucleus.evolution.patch_active_reprobe import (
        detect_periodic_task_no_reentry as _d)
    return _d(src)


def test_m49382_knife1_pulseheart_no_longer_reported():
    """真实 PulseHeart：用锁 + Timer 同一性做守卫 ⇒ 不得再被报「缺重入守卫」。"""
    _src = io.open(os.path.join(_ROOT, "organs", "body", "PulseHeart.py"),
                   encoding="utf-8").read()
    assert _detect(_src) == [], "PulseHeart 仍被误报 periodic_task_no_reentry"


def test_m49382_knife1_real_no_guard_still_reported():
    """反向验证：真的无守卫的周期方法**必须**仍被报（不能把检测器改坏）。"""
    _bad = (
        "import threading\n"
        "class X:\n"
        "    def _schedule_next_beat(self):\n"
        "        threading.Timer(1.0, self._beat).start()\n"
    )
    _hits = _detect(_bad)
    assert len(_hits) == 1, _hits
    assert "无重入守卫" in _hits[0]["why"]


def test_m49382_knife1_equivalent_guards_recognized():
    """五种等价守卫各自都应被认。"""
    _tpl = (
        "import threading\n"
        "class X:\n"
        "    def _schedule_tick(self):\n"
        "        {guard}\n"
        "        threading.Timer(1.0, self._go).start()\n"
    )
    for _g in ("with self._timer_lock: pass",
               "if self._next_timer is not None: return",
               "if self._m396_timer_alive(): return",
               "if self._t.is_alive(): return",
               "self._lk.acquire()\n        self._lk.release()"):
        assert _detect(_tpl.format(guard=_g)) == [], f"未识别等价守卫：{_g}"


def test_m49382_knife1_wrapper_methods_not_reported():
    """**第二层误报源**：只调用 `_schedule_next_beat` 的包装方法不算周期任务。"""
    _wrap = (
        "class X:\n"
        "    def _m374_schedule_ahead(self):\n"
        "        self._schedule_next_beat()\n"
    )
    assert _detect(_wrap) == [], "包装方法被误判成周期任务"


def test_m49382_knife1_diagnostic_side_aligned():
    """诊断侧（self_inspector）与 AST 侧必须**同源同判**。"""
    from nucleus import self_inspector as _si
    import inspect
    _cls = [v for v in vars(_si).values()
            if inspect.isclass(v) and hasattr(v, "_check_periodic_task_no_reentry")][0]
    _obj = _cls.__new__(_cls)
    _ph = io.open(os.path.join(_ROOT, "organs", "body", "PulseHeart.py"),
                  encoding="utf-8").read()
    _i = _ph.find("def _schedule_next_beat")
    _j = _ph.find("\n    def ", _i + 10)
    _body = _ph[_i:_j if _j > 0 else len(_ph)]
    _iss: list = []
    _cls._check_periodic_task_no_reentry(
        _obj, _body, "organs/body/PulseHeart.py", "心脏",
        "_schedule_next_beat", 487, _iss)
    assert _iss == [], f"诊断侧仍误报：{_iss}"
    _iss2: list = []
    _cls._check_periodic_task_no_reentry(
        _obj, "def _schedule_next_beat(self):\n"
              "    threading.Timer(1, self._go).start()\n",
        "x.py", "x", "_schedule_next_beat", 1, _iss2)
    assert len(_iss2) == 1, "诊断侧把真问题也放过了"


# ══════════ 刀3：relpath 跨盘符 ══════════

def test_m49382_knife3_rel_or_abs_cross_drive():
    """跨盘符（ValueError）⇒ 回退绝对路径。"""
    from tools.m49360_gate3_sample_gen import _m49382_rel_or_abs as _f
    _real = os.path.relpath

    def _fake(p, start=None):
        raise ValueError("path is on mount 'D:', start on mount 'C:'")

    os.path.relpath = _fake          # type: ignore[assignment]
    try:
        _p = "C:\\__m49382_probe__\\x.jsonl" if os.name == "nt" else "/tmp/x.jsonl"
        _got = _f(_p)
    finally:
        os.path.relpath = _real      # type: ignore[assignment]
    assert os.path.isabs(_got), _got
    assert _got == os.path.abspath(_p)


def test_m49382_knife3_rel_or_abs_same_drive():
    """同盘仍返回相对路径（不破坏既有行为）。"""
    from tools.m49360_gate3_sample_gen import _m49382_rel_or_abs as _f
    _p = os.path.join(_ROOT, "tmp", "_m49382_probe.jsonl")
    _got = _f(_p)
    assert not os.path.isabs(_got), _got


# ══════════ 刀7：渠道熔断 10 次 / 次日 0 点恢复 ══════════

def test_m49382_knife7_break_at_10():
    """连续失败 10 次 → 熔断（9 次不熔断）。"""
    from nucleus.llm.channel_health import ChannelHealthTracker as _T
    _t = _T(circuit_break_threshold=10)
    for _ in range(9):
        _t.record("c", False)
    assert _t.is_available("c") is True, "9 次就熔断了（阈值没生效）"
    _t.record("c", False)
    assert _t.is_available("c") is False, "10 次未熔断"


def test_m49382_knife7_success_resets_counter():
    """中间成功 1 次 → 计数清零、不熔断。"""
    from nucleus.llm.channel_health import ChannelHealthTracker as _T
    _t = _T(circuit_break_threshold=10)
    for _ in range(9):
        _t.record("c", False)
    _t.record("c", True)
    assert _t.consecutive_fails("c") == 0
    _t.record("c", False)
    assert _t.is_available("c") is True
    assert _t.consecutive_fails("c") == 1


def test_m49382_knife7_open_until_next_day_zero():
    """`open_until` 必须落在**次日 00:00**，不是 now+300。"""
    import time as _tm
    from nucleus.llm.channel_health import (
        ChannelHealthTracker as _T, _m49382_next_day_zero_ts as _nd)
    _t = _T(circuit_break_threshold=10)
    for _ in range(10):
        _t.record("c", False)
    _ou = _t.snapshot()["c"]["open_until"]
    assert abs(_ou - _nd()) < 3.0, f"open_until={_ou} 不等于次日 0 点 {_nd()}"
    _lt = _tm.localtime(_ou)
    assert (_lt.tm_hour, _lt.tm_min, _lt.tm_sec) == (0, 0, 0), _lt


def test_m49382_knife7_next_day_recovers():
    """昨天熔断 → 今天视为已恢复（按日判定）。"""
    import time as _tm
    from nucleus.llm.channel_health import ChannelHealthTracker as _T
    _t = _T(circuit_break_threshold=10)
    for _ in range(10):
        _t.record("c", False)
    _t._stats["c"]["open_until"] = _tm.time() - 86400   # 拨到昨天
    assert _t.is_available("c") is True


def test_m49382_knife7_config_threshold_10():
    import config
    _h = config.REMOTE_API_CHANNELS["health"]
    assert int(_h.get("circuit_break_threshold")) == 10
    assert bool(_h.get("circuit_break_until_next_day")) is True
    # 同轮熔断保持 3（两层各司其职）
    assert int(config.M465_LLM_FAIL_STREAK_BREAK) == 3


# ══════════ 刀4 / 刀6：口径落盘 ══════════

def test_m49382_knife4_a0_report_exists():
    _p = os.path.join(_ROOT, "data", "monitor", "a0_report_49382.json")
    if not os.path.isfile(_p):
        import pytest
        pytest.skip("A0 报告缺失（data/ 不入库，属运行时产物）")
    import json
    _d = json.load(io.open(_p, encoding="utf-8"))
    assert _d.get("criteria") == "494.a0.v1"
    assert "raw" in _d


def test_m49382_knife6_no_fake_subscribers():
    """刀6 红线：不得为了 gate3 编造 handler。"""
    _p = os.path.join(_ROOT, "docs", "架构说明", "事件消费者现状_49382.md")
    assert os.path.isfile(_p), "缺消费者现状声明"
    _s = io.open(_p, encoding="utf-8").read()
    for _ev in ("heart.alive", "mouth.reply", "spinal.inspect"):
        assert _ev in _s
    assert "无消费者" in _s
