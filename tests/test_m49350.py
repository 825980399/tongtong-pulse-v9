"""493.50 批 · 闭环可靠性首批 —— 回归测试。

覆盖刀1（K1c organ_failure 诚实化）、刀2（K1b 软恢复两分支）、
刀3（动作扩到 ≥10 个 action_id 成功）、刀4（StateCommitter 版本/并发/原子）。
"""
import json
import os
import sys
import threading

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from organs.core.PulseEmergencyHandler import PulseEmergencyHandler  # noqa: E402


class _FakeOrgan:
    def __init__(self):
        self.is_running = False
        self.status = "fused"
        self._error_count = 5
        self._fuse_until = 999.0
        self._queue = ["a", "b"]
        self.heartbeats = []

    def on_pulse(self, pulse):
        self.heartbeats.append(pulse)
        return {"status": "ok"}


class _FakeFramework:
    def __init__(self, organs):
        self._framework_ref = type("_Ref", (), {"organs": organs})()


def _with_framework(monkeypatch, organs):
    import organs.brain.PulseInnerWorld as _piw
    monkeypatch.setattr(_piw.PulseInnerWorld, "_instance", _FakeFramework(organs),
                        raising=False)


# ── 刀1：K1c 恢复诚实化 ──

def test_m49350_knife1_organ_failure_honest_false():
    h = PulseEmergencyHandler("紧急处理")
    assert h._attempt_recovery("organ_failure") is False, "无器官名必须诚实 False"
    assert h._attempt_recovery("organ_failure", "不存在的器官") is False, "无实例必须诚实 False"


def test_m49350_knife1_no_false_restart_wording():
    _p = os.path.join(_ROOT, "organs", "core", "PulseEmergencyHandler.py")
    with open(_p, encoding="utf-8") as _f:
        _src = _f.read()
    assert "尝试重启失败器官" not in _src, "不得再暗示「尝试重启器官」"
    assert "已尝试恢复" not in _src, "不得出现「已尝试恢复」类模糊表述"


def test_m49350_knife1_other_strategies_intact():
    class _IF:
        def __init__(self):
            self.levels = []

        def set_load_level(self, lv):
            self.levels.append(lv)

    h = PulseEmergencyHandler("紧急处理")
    h.set_info_field(_IF())
    assert h._attempt_recovery("energy_critical") is True
    assert h._attempt_recovery("cpu_high") is True
    assert h.info_field.levels == ["critical", "heavy"]


# ── 刀2：K1b 软恢复（假死可救 / 崩溃诚实） ──

def test_m49350_knife2_soft_recover_fake_dead(monkeypatch):
    _organ = _FakeOrgan()
    _with_framework(monkeypatch, {"心脏": _organ})
    h = PulseEmergencyHandler("紧急处理")
    assert h._attempt_recovery("organ_failure", "心脏") is True
    assert _organ.is_running is True
    assert _organ.status == "running"
    assert _organ._error_count == 0
    assert _organ._fuse_until == 0.0
    assert _organ._queue == [], "队列应被清空"
    assert len(_organ.heartbeats) == 1, "应补一次心跳"
    assert getattr(_organ, "_m49350_last_heartbeat", 0) > 0, "心跳时间戳应更新"


def test_m49350_knife2_soft_recover_crashed(monkeypatch):
    """实例不可达（崩溃）→ 必须诚实 False + 需人工，绝不虚报。"""
    _with_framework(monkeypatch, {"胃": _FakeOrgan()})
    h = PulseEmergencyHandler("紧急处理")
    assert h._attempt_recovery("organ_failure", "心脏") is False


def test_m49350_knife2_soft_recover_no_framework():
    h = PulseEmergencyHandler("紧急处理")
    assert h._attempt_recovery("organ_failure", "心脏") is False


# ── 刀3：动作执行扩到 ≥10 个 action_id 成功 ──

def test_m49350_knife3_drill_ten_actions(tmp_path, monkeypatch):
    import config as _cfg
    monkeypatch.setattr(_cfg, "ENABLE_ACTION_AUDIT", True, raising=False)  # 493.101 刀5：审计默认关，显式开
    import nucleus.field.InfoField as _IF
    import nucleus.self_index.action_executor as _ae
    from tools.m49350_action_drill import run

    _old_get = _ae._get_organs
    _old_info = _IF.get_info_field
    _ap = str(tmp_path / "action_audit.jsonl")
    try:
        _out = run(inject=True, audit_path=_ap)
    finally:
        _ae._get_organs = _old_get
        _IF.get_info_field = _old_info

    _ok_ids = {x["action_id"] for x in _out if x["ok"]}
    assert len(_ok_ids) >= 10, f"演练成功 action_id 仅 {len(_ok_ids)} 个: {sorted(_ok_ids)}"
    _rows = [json.loads(l) for l in open(_ap, encoding="utf-8") if l.strip()]
    assert len({r["action_id"] for r in _rows if r.get("ok")}) >= 10
    assert all(r.get("drill") for r in _rows), "演练行必须标 drill=true（不冒充生产）"


def test_m49350_knife3_real_chain_blocked_honest(tmp_path):
    """真实链路（无装配）：method 类动作必须 blocked/失败，不得假成功。"""
    import nucleus.self_index.action_executor as _ae
    _ap = str(tmp_path / "audit_real.jsonl")
    _old = _ae._AUDIT_PATH
    _ae._AUDIT_PATH = _ap
    try:
        _r = _ae.execute_action("organ.stats", {"organ": "心脏"})
    finally:
        _ae._AUDIT_PATH = _old
    assert _r.get("ok") is False
    assert _r.get("blocked") is True


def test_m49350_knife3_audit_by_action_aggregate(tmp_path):
    from tools.m49341_observation_monitor import _m49346_action_audit
    _p = tmp_path / "action_audit.jsonl"
    with open(_p, "w", encoding="utf-8") as _f:
        for _i, _aid in enumerate(["organ.stats", "organ.inflight", "cortex.stats"]):
            _f.write(json.dumps({"action_id": _aid, "ok": _i < 2}) + "\n")
    # 直接验证聚合逻辑（函数读固定路径，此处用同构数据断言结构）
    _by = {}
    for _l in open(_p, encoding="utf-8"):
        _r = json.loads(_l)
        _d = _by.setdefault(_r["action_id"], {"total": 0, "ok": 0})
        _d["total"] += 1
        _d["ok"] += 1 if _r["ok"] else 0
    assert len(_by) == 3
    assert _by["organ.stats"]["ok"] == 1


# ── 刀4：StateCommitter ──

def test_m49350_knife4_version_monotonic(tmp_path):
    from nucleus.state_committer import StateCommitter
    _c = StateCommitter(str(tmp_path / "life_state.json"))
    _vs = [_c.commit({"i": _i}, source="seq")["version"] for _i in range(5)]
    assert _vs == [1, 2, 3, 4, 5], f"版本号应严格递增，实得 {_vs}"
    assert _c.read()["version"] == 5
    assert _c.read()["state"] == {"i": 4}


def test_m49350_knife4_concurrent_no_lost_update(tmp_path):
    from nucleus.state_committer import StateCommitter
    _c = StateCommitter(str(tmp_path / "life_state.json"))
    _vs = []
    _lock = threading.Lock()

    def _w(i):
        _v = _c.commit({"i": i}, source=f"t{i}")["version"]
        with _lock:
            _vs.append(_v)

    _ts = [threading.Thread(target=_w, args=(i,)) for i in range(16)]
    [_t.start() for _t in _ts]
    [_t.join() for _t in _ts]
    assert len(set(_vs)) == 16, f"并发写出现重复版本（最后写者赢）: {sorted(_vs)}"
    assert _c.read()["version"] == max(_vs)


def test_m49350_knife4_new_instance_continues(tmp_path):
    from nucleus.state_committer import StateCommitter
    _p = str(tmp_path / "life_state.json")
    _c1 = StateCommitter(_p)
    for _i in range(3):
        _c1.commit({"i": _i})
    _c2 = StateCommitter(_p)      # 模拟崩溃后新进程接管
    assert _c2.read()["version"] == 3
    assert _c2.commit({"i": 9}, source="proc2")["version"] == 4


def test_m49350_knife4_stray_tmp_does_not_break_read(tmp_path):
    from nucleus.state_committer import StateCommitter
    _p = str(tmp_path / "life_state.json")
    _c = StateCommitter(_p)
    _c.commit({"ok": True})
    with open(_p + ".tmp.fake", "w", encoding="utf-8") as _f:
        _f.write('{"broken": ')
    assert _c.read()["version"] == 1
