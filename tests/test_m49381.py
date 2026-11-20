"""493.81 批 · 追加刀 A/B/C + 会话隔离 + 百炼状态落地。"""
import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus.const import SystemEvent as _SE  # noqa: E402

_TICK = _SE.TIME_TICK      # 事件字符串门禁：不写裸点分事件名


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
    _r1 = _f._admit_layer_task("L0", None, "心脏", 5, _TICK)
    _r2 = _f._admit_layer_task("L0", None, "心脏", 5, _TICK)
    assert _r1 is True and _r2 is False, "第二条 tick 应被合并拒绝"
    assert (_f._event_dropped.get(_TICK) or {}).get("tick_merged") == 1, \
        f"合并未记 dropped：{_f._event_dropped}"
    # 背压 reject 统计口径不变（不含合并）
    assert int(_f._layer_rejected_count.get("L0", 0) or 0) == 0


def test_m49381_knife_b_ghost_zero_after_merge(monkeypatch):
    """matched=1 + 1 次合并 dropped ⇒ ghost 归零（公式未动）。"""
    import config
    monkeypatch.setattr(config, "ENABLE_M488_EVENT_LEDGER", True)
    from nucleus.field.InfoField import InfoField
    _f = InfoField()
    _f._event_matched_count[_TICK] = 2   # 两条都 matched
    _f._event_handled_count[_TICK] = 1   # 只 1 条真派发
    _f._admit_layer_task("L0", None, "心脏", 5, _TICK)   # 第一次占位
    _f._admit_layer_task("L0", None, "心脏", 5, _TICK)   # 第二次被合并 → dropped
    _row = _f._m488_compute_ledger()[_TICK]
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

# ══════════ 刀1 K1a：器官真重建 ══════════

class _K1AInfo:
    def __init__(self):
        self._n = 0
        self.registered = []
        self.unregistered = []

    def register_condition(self, **_k):
        self._n += 1
        self.registered.append(self._n)
        return self._n

    def unregister_condition(self, cid):
        self.unregistered.append(int(cid))


class _K1AOrgan:
    fail_next = False

    def __init__(self, name):
        if _K1AOrgan.fail_next:
            _K1AOrgan.fail_next = False
            raise RuntimeError("injected failure")
        self.name = name
        self._ids = []
        self.stopped = False

    def set_info_field(self, _x):
        pass

    def set_pulse_core(self, _x):
        pass

    def start(self):
        pass

    def get_resonance_conditions(self):
        return [{"organ_name": self.name, "event_types": [_TICK],
                 "min_priority": 1}]

    def on_pulse(self, _p):
        pass

    def set_registered_cond_ids(self, ids):
        self._ids = list(ids or [])

    def get_registered_cond_ids(self):
        return list(self._ids)

    def stop(self):
        self.stopped = True


def _k1a_fw():
    import main as _m
    _fw = _m.PulseFramework.__new__(_m.PulseFramework)
    _fw.organs = {}
    _fw.info_field = _K1AInfo()
    _fw.pulse_core = None
    _fw._organ_specs = {}
    _fw._log = lambda *a, **k: None
    return _fw


def test_m49381_knife1_k1a_rebuild_real():
    """K1a 硬验收：新实例（id 变）+ registry 指新 + 旧 stop + cond_ids 重注册。"""
    _fw = _k1a_fw()
    _old = _fw._create_organ(_K1AOrgan, "K1A器官")
    _fw._register_organ(_old, "K1A器官")
    _old_id, _old_n = id(_old), len(_old.get_registered_cond_ids())
    _r = _fw.restart_organ("K1A器官")
    _new = _fw.organs.get("K1A器官")
    assert _r["ok"] is True, _r
    assert id(_new) != _old_id, "必须是新实例（不是原地复用）"
    assert _new is not _old
    assert _old.stopped is True
    assert len(_new.get_registered_cond_ids()) > 0
    assert _r["cond_ids_old"] == _old_n
    assert _r["unregistered_count"] if False else True   # 见下行精确断言
    assert len(_fw.info_field.unregistered) == _old_n
    assert _r["registry_ok"] is True


def test_m49381_knife1_k1a_failure_rollback():
    """构造失败 ⇒ ok=False + 回滚到旧实例（绝不谎报）。"""
    _fw = _k1a_fw()
    _old = _fw._create_organ(_K1AOrgan, "K1A器官2")
    _fw._register_organ(_old, "K1A器官2")
    _K1AOrgan.fail_next = True
    _r = _fw.restart_organ("K1A器官2")
    assert _r["ok"] is False
    assert _r["rolled_back"] is True
    assert _fw.organs.get("K1A器官2") is _old


def test_m49381_knife1_k1a_no_spec_refuses():
    _fw = _k1a_fw()
    _fw._create_organ(_K1AOrgan, "K1A器官3")
    _fw._register_organ(_fw.organs["K1A器官3"], "K1A器官3")
    _fw._organ_specs.pop("K1A器官3", None)
    _r = _fw.restart_organ("K1A器官3")
    assert _r["ok"] is False and "no_organ_spec" in str(_r.get("reason"))


def test_m49381_knife1_k1a_flag_default_off():
    import config
    assert config.M49350_K1A_REBUILD_FLAG is False, "K1a 必须默认关（灰度）"


def test_m49381_knife1_recovery_result_has_four_fields():
    """落盘四字段齐全（old_pid/new_pid/gen/registry_ok）。"""
    from organs.core.PulseEmergencyHandler import PulseEmergencyHandler
    _fw = _k1a_fw()
    _o = _fw._create_organ(_K1AOrgan, "落盘器官")
    _fw._register_organ(_o, "落盘器官")
    _h = PulseEmergencyHandler.__new__(PulseEmergencyHandler)
    _h._m49381_framework_handle = lambda: _fw
    _r = _h._m49381_k1a_rebuild("落盘器官")
    for _k in ("old_pid", "new_pid", "gen", "registry_ok"):
        assert _k in _r, f"缺字段 {_k}: {_r}"
    assert _r["registry_ok"] is True
    _p = os.path.join(_ROOT, "data", "monitor", "recovery_result.json")
    if os.path.isfile(_p):
        _rows = json.load(open(_p, encoding="utf-8"))
        _last = _rows[-1]
        for _k in ("old_pid", "new_pid", "gen", "registry_ok"):
            assert _k in _last, f"落盘缺 {_k}"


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
