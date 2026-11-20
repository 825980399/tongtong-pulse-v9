"""493.81 批 · 追加刀 A/B/C + 会话隔离 + 百炼状态落地。"""
import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


# ══════════ 追加刀 A：控制台硬验证 ══════════

def test_m49381_knife_a_console_ready_exists():
    """静态：必须有三条件硬验证函数 + AllocConsole 兜底，且不再靠 getppid 判归属。"""
    _src = open(os.path.join(_ROOT, "main.py"), encoding="utf-8").read()
    assert "_m49381_console_ready" in _src
    for _need in ("GetConsoleWindow", "CONOUT$", "SetConsoleTitleW", "AllocConsole"):
        assert _need in _src, f"缺 {_need}"
    # rebind 里不能再把 `_m49372_console_is_own()` 当唯一判据
    _i = _src.index("def _m473_rebind_restart_stdout")
    _body = _src[_i:_i + 2600]
    assert "_m49381_console_ready()" in _body, "rebind 未使用硬验证"


def test_m49381_knife_a_console_ready_runs():
    """真实调用（当前进程有控制台 ⇒ 应回 ok）。"""
    from main import _m49381_console_ready
    _ok, _why = _m49381_console_ready()
    assert isinstance(_ok, bool) and _why


# ══════════ 追加刀 B：tick 合并必须记 dropped ══════════

def test_m49381_knife_b_tick_merge_records_drop(monkeypatch):
    import config
    monkeypatch.setattr(config, "ENABLE_M488_EVENT_LEDGER", True)
    from nucleus.field.InfoField import InfoField
    _f = InfoField()
    _r1 = _f._admit_layer_task("L0", None, "心脏", 5, "time.tick")
    _r2 = _f._admit_layer_task("L0", None, "心脏", 5, "time.tick")
    assert _r1 is True and _r2 is False, "第二条 tick 应被合并拒绝"
    assert (_f._event_dropped.get("time.tick") or {}).get("tick_merged") == 1, \
        f"合并未记 dropped：{_f._event_dropped}"
    # 背压 reject 统计口径不变（不含合并）
    assert int(_f._layer_rejected_count.get("L0", 0) or 0) == 0


def test_m49381_knife_b_ghost_zero_after_merge(monkeypatch):
    """matched=1 + 1 次合并 dropped ⇒ ghost 归零（公式未动）。"""
    import config
    monkeypatch.setattr(config, "ENABLE_M488_EVENT_LEDGER", True)
    from nucleus.field.InfoField import InfoField
    _f = InfoField()
    _f._event_matched_count["time.tick"] = 2   # 两条都 matched
    _f._event_handled_count["time.tick"] = 1   # 只 1 条真派发
    _f._admit_layer_task("L0", None, "心脏", 5, "time.tick")   # 第一次占位
    _f._admit_layer_task("L0", None, "心脏", 5, "time.tick")   # 第二次被合并 → dropped
    _row = _f._m488_compute_ledger()["time.tick"]
    assert _row["ghost_loss"] == 0, _row


# ══════════ 追加刀 C：_in_progress 运行时自愈 ══════════

def test_m49381_knife_c_purge_in_progress():
    from organs.body.PulseHeart import PulseHeart
    _h = PulseHeart.__new__(PulseHeart)
    _h._in_progress = True
    _h._logs = []
    _h._log = lambda level, msg, **kw: _h._logs.append(msg)
    assert _h._m49381_purge_in_progress() is True
    assert not hasattr(_h, "_in_progress")
    assert _h._m49381_purge_in_progress() is False     # 幂等
    # 生产代码里必须真的在 _schedule_next_beat 入口调用
    _src = open(os.path.join(_ROOT, "organs", "body", "PulseHeart.py"),
                encoding="utf-8").read()
    _i = _src.index("def _schedule_next_beat")
    assert "_m49381_purge_in_progress()" in _src[_i:_i + 1200]


# ══════════ 刀2：会话隔离转正 ══════════

def test_m49381_knife2_session_isolation_on():
    import config
    assert config.ENABLE_M49311_SESSION_ISOLATION is True


# ══════════ 刀3：百炼状态加载归一化 ══════════

def test_m49381_knife3_smoke_ok_map():
    from nucleus.llm import channel_state_store as _s
    _s._M49381_SMOKE_CACHE = None
    _m = _s._m49381_smoke_ok_map()
    if not _m:
        import pytest
        pytest.skip("无 smoke 文件")
    for _n in ("bailian-qwen36-flash", "bailian-qwen35-flash",
               "bailian-glm53", "bailian-deepseek-v4-pro"):
        assert _n in _m, f"{_n} 未在 smoke ok 名单"


def test_m49381_knife3_load_normalizes_to_ok_and_keeps_exhausted():
    from nucleus.llm import channel_state_store as _s
    _s._M49381_SMOKE_CACHE = None
    _s._LOADED = False
    _s._STATES.clear()
    _s._load_locked()
    _ok4 = ("bailian-qwen36-flash", "bailian-qwen35-flash",
            "bailian-glm53", "bailian-deepseek-v4-pro")
    for _n in _ok4:
        _r = _s._STATES.get(_n) or {}
        if not _r:
            import pytest
            pytest.skip("状态文件无该渠道")
        assert _r.get("state") == "ok", f"{_n} 未归一为 ok：{_r}"
        assert int(_r.get("fail_count") or 0) == 0
        assert float(_r.get("next_revive_at") or 0) == 0.0
    for _n in ("bailian-deepseek-v41-flash", "qianfan-ernie51"):
        _r = _s._STATES.get(_n) or {}
        if _r:
            assert _r.get("state") == "exhausted", f"{_n} 误标 ok：{_r}"
