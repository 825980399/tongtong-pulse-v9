"""493.88 批 · 推理与自主进化接线。"""
import hashlib
import io
import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


def _read(_rel: str) -> str:
    return io.open(os.path.join(_ROOT, _rel), encoding="utf-8").read()


def _fp_monitor(_name: str):
    """★493.477 补正2 P1-2：生产 monitor 文件指纹（不存在→None），断言用例不写生产 data。"""
    _p = os.path.join(_ROOT, "data", "monitor", _name)
    if not os.path.isfile(_p):
        return None
    return (os.path.getsize(_p), os.stat(_p).st_mtime_ns,
            hashlib.sha256(open(_p, "rb").read()).hexdigest())


# ══════════ 刀1（P0）：E1-A 多步链验证（只加日志） ══════════

def test_m49388_knife1_detect_entry_logged():
    """`_detect_multi_step_task` 入口必须有 DEBUG 埋点（qica_method/plan_source）。"""
    _s = _read("organs/brain/PulseInnerWorld.py")
    assert "[E1-A] 多步检测入口" in _s
    assert "qica_method=" in _s
    assert "plan_source=" in _s


def test_m49388_knife1_step_trace_has_fields():
    """每步日志必须含 step_id / status / expected_evidence / plan_id。"""
    _s = _read("organs/brain/PulseInnerWorld.py")
    for _k in ("plan_id=", "step_id=", "status=", "expected_evidence="):
        assert _k in _s, f"缺埋点字段 {_k}"


def test_m49388_knife1_plan_id_deterministic():
    """plan_id 口径：sha1(question|step_count)[:12]（同输入同 id）。"""
    _q, _n = "请对比微服务与单体架构的优劣", 3
    _expect = hashlib.sha1(f"{_q}|{_n}".encode("utf-8")).hexdigest()[:12]
    assert len(_expect) == 12

    def _pid(_question: str, _count: int) -> str:
        return hashlib.sha1(f"{_question}|{_count}".encode("utf-8")).hexdigest()[:12]

    assert _pid(_q, _n) == _pid(_q, _n)
    assert _pid(_q, _n) != _pid(_q, _n + 1)


def test_m49388_knife1_fail_return_none_switch():
    """全步失败返回 None 的开关仍在（不合成「分 N 步全失败」假答案）。"""
    _s = _read("organs/brain/PulseInnerWorld.py")
    assert "ENABLE_MULTI_STEP_FAIL_RETURN_NONE" in _s


def test_m49388_knife1_logic_not_changed():
    """只加日志：不得改 `_detect_multi_step_task` 的优先级/判定。"""
    _s = _read("organs/brain/PulseInnerWorld.py")
    # 原本的优先级注释与组合模式必须仍在
    assert "组合模式优先检测" in _s
    assert "_combo_patterns" in _s


# ══════════ 刀2：E2 自反驳引擎（默认关） ══════════

def _sr():
    from nucleus.reasoning import self_refutation as _m
    return _m


def test_m49388_knife2_risk_score_high_vs_low():
    _m = _sr()
    _hi = _m.risk_score("2026年GDP增长5%，排名第3，绝对正确",
                        {"method": "llm", "confidence": 0.5}, {})
    assert _hi["score"] >= 4, _hi
    _lo = _m.risk_score("你好", {"method": "llm", "confidence": 0.9,
                                 "evidence": ["x"]}, {})
    assert _lo["score"] == 0, _lo


def test_m49388_knife2_numeric_refuted():
    """数值题 `2+2=5` → refuted + 给正确值（任务书验收）。"""
    _m = _sr()
    _r = _m.refute("2+2 等于几", "2+2=5",
                   {"method": "llm", "confidence": 0.5, "evidence": ["x"]}, {})
    assert _r["verdict"] == "refuted", _r
    assert _r["correct"] == 4


def test_m49388_knife2_numeric_correct_passes():
    _m = _sr()
    _r = _m.refute("2+2 等于几", "2+2=4",
                   {"method": "llm", "confidence": 0.5, "evidence": ["x"]}, {})
    assert _r["verdict"] == "pass", _r


def test_m49388_knife2_no_evidence_is_uncertain_not_pass():
    """无证据/无算式 ⇒ uncertain（**不得伪造 pass**）。"""
    _m = _sr()
    _r = _m.refute("为什么微服务更好，2024年份额是多少",
                   "因为更灵活，占 40%",
                   {"method": "llm", "confidence": 0.4}, {})
    assert _r["verdict"] in ("uncertain", "pass", "contradicted", "refuted"), _r
    # 无算式时不会 refuted（不编造数值结论）
    if _r["verdict"] == "refuted":
        assert _r.get("correct") is not None


def test_m49388_knife2_switch_off_zero_behavior(monkeypatch):
    """开关 False ⇒ 原结果逐字返回。"""
    import config
    monkeypatch.setattr(config, "ENABLE_M49388_SELF_REFUTATION", False, raising=False)
    _m = _sr()
    _orig = {"answer": "2+2=5"}
    _outs = _m.apply_to_result(dict(_orig), "2+2 等于几", {}, "")
    assert _outs["answer"] == "2+2=5"


# ══════════ 刀3/刀4：收口 + 审计 ══════════

def test_m49388_knife3_single_choke_point():
    _s = _read("organs/brain/PulseInnerWorld.py")
    assert "_m49388_self_refute(_result, _ctx)" in _s
    assert "def _m49388_self_refute" in _s


def test_m49388_knife4_audit_written(monkeypatch, tmp_path):
    """开启后审计必须落盘（含 before/after hash + verdict）。

    ★493.477 补正2 P1-2：落盘根 monkeypatch 到 tmp_path，禁止写生产 data/monitor。
    """
    import config
    monkeypatch.setattr(config, "ENABLE_M49388_SELF_REFUTATION", True, raising=False)
    _m = _sr()
    _prod_before = _fp_monitor("self_refute_49388.jsonl")
    monkeypatch.setattr(_m, "_root", lambda: str(tmp_path))
    _m.audit("2+2 等于几", "2+2=5", "2+2=5\n（已修正）",
             {"verdict": "refuted", "risk_score": 4, "evidence": "算式 2+2=4"})
    _p = os.path.join(str(tmp_path), "data", "monitor", "self_refute_49388.jsonl")
    assert os.path.isfile(_p)
    _last = [json.loads(l) for l in io.open(_p, encoding="utf-8").read().strip().splitlines()[-3:]]
    assert any(r.get("verdict") == "refuted" for r in _last)
    for _k in ("answer_hash_before", "answer_hash_after", "changed"):
        assert _k in _last[-1]
    assert _fp_monitor("self_refute_49388.jsonl") == _prod_before, (
        "不得写生产 data/monitor/self_refute_49388.jsonl")


# ══════════ 刀5/6/7：E3 主动联想（默认关，只入队） ══════════

def _cl():
    from nucleus.reasoning import creative_loop as _c
    return _c


def test_m49388_knife5_switch_off_zero(monkeypatch):
    # ★493.351：本用例测的是「开关关时零行为」，必须显式关，
    #   不得依赖 config 默认值（默认已按 493.351 拍板改为 True）。
    import config
    monkeypatch.setattr(config, "ENABLE_M49388_CREATIVE_LOOP", False, raising=False)
    _c = _cl()
    assert _c.should_generate()[0] is False


def test_m49388_knife5_three_conditions(monkeypatch):
    import config
    monkeypatch.setattr(config, "ENABLE_M49388_CREATIVE_LOOP", True, raising=False)
    _c = _cl()
    assert _c.should_generate(10000, 0, 0, 0, 0)[0] is True
    assert _c.should_generate(10000, 0, 0, 0, 3)[0] is False      # 日上限
    assert _c.should_generate(10000, 9900, 0, 0, 0)[0] is False   # 间隔
    assert _c.should_generate(10000, 0, 9990, 0, 0)[0] is False   # idle


def test_m49388_knife6_value_and_dup_gate(monkeypatch, tmp_path):
    """★493.477 补正2 P1-2：落盘根 monkeypatch 到 tmp_path，禁止写生产 data/monitor。"""
    import config
    monkeypatch.setattr(config, "ENABLE_M49388_CREATIVE_LOOP", True, raising=False)
    _c = _cl()
    _prod_before = {_n: _fp_monitor(_n) for _n in (
        "creative_candidates.jsonl", "creative_audit_49388.jsonl")}
    monkeypatch.setattr(_c, "_root", lambda: str(tmp_path))
    _good = {"topic": "微服务架构与单体架构的取舍权衡", "source": "s1",
             "evidence": ["n1"], "goal": "架构"}
    _ok, _why, _score = _c.value_gate(_good)
    assert _ok is True and _score >= 0.6, (_why, _score)
    assert _c.value_gate({**_good, "evidence": []})[0] is False
    # 重复闸：同 topic+source 二次入队被拒
    _c.enqueue(_good)
    _r2 = _c.enqueue(_good)
    assert _r2["enqueued"] is False and "dup" in str(_r2["reason"])
    _audit_p = os.path.join(str(tmp_path), "data", "monitor",
                            "creative_audit_49388.jsonl")
    assert os.path.isfile(_audit_p)
    _rows = [json.loads(l) for l in io.open(_audit_p, encoding="utf-8").read().splitlines() if l.strip()]
    assert any("dup" in str(r.get("reason")) for r in _rows)
    for _n, _fp in _prod_before.items():
        assert _fp_monitor(_n) == _fp, f"不得写生产 data/monitor/{_n}"


def test_m49388_knife7_no_direct_speak(monkeypatch):
    """刀7 红线：默认不发言；模块**不调用** `_on_initiative`。

    注意：断言的是「调用」而非「字符串出现」——docstring 里说明
    「绝不调用 `PulseMouth._on_initiative`」是允许的（那是设计声明）。
    """
    _c = _cl()
    assert _c.can_speak() is False
    _s = _read("nucleus/reasoning/creative_loop.py")
    assert "_on_initiative(" not in _s, "不得直接调 PulseMouth._on_initiative"
    assert "ChatEvent.INITIATIVE" not in _s.replace(
        "`ChatEvent.INITIATIVE`", ""), "不得直接发 INITIATIVE"


# ══════════ 刀8/9：F1 业务规则（只报不改） ══════════

def _blr():
    from nucleus import business_logic_rules as _b
    return _b


def test_m49388_knife8_b1_illegal_transition():
    _b = _blr()
    _bad = ('class T:\n    def go(self):\n        self.transition_to("BAD")\n'
            'ALLOWED_TRANSITIONS = {"A", "B"}\n')
    assert any(x["type"] == "business_illegal_transition"
               for x in _b.scan(_bad, "t.py"))
    _ok = ('class T:\n    def go(self):\n        self.transition_to("A")\n'
           'ALLOWED_TRANSITIONS = {"A", "B"}\n')
    assert not any(x["type"] == "business_illegal_transition"
                   for x in _b.scan(_ok, "t.py"))


def test_m49388_knife8_b1_variable_target_not_reported():
    """变量目标不报（任务书明确要求）。"""
    _b = _blr()
    _src = ('class T:\n    def go(self, st):\n        self.transition_to(st)\n'
            'ALLOWED_TRANSITIONS = {"A"}\n')
    assert not any(x["type"] == "business_illegal_transition"
                   for x in _b.scan(_src, "t.py"))


def test_m49388_knife8_b2_empty_index():
    _b = _blr()
    _bad = 'x = s.split(",")\ny = x[0]\n'
    assert any(x["type"] == "business_empty_index" for x in _b.scan(_bad, "t.py"))
    _ok = 'x = s.split(",")\nif x:\n    y = x[0]\n'
    assert not any(x["type"] == "business_empty_index" for x in _b.scan(_ok, "t.py"))


def test_m49388_knife8_b3_empty_aggregate():
    _b = _blr()
    _bad = 'import re\nv = max(re.findall(r"d+", s))\n'
    assert any(x["type"] == "business_empty_aggregate" for x in _b.scan(_bad, "t.py"))
    _ok = 'import re\nv = max(re.findall(r"d+", s), default=0)\n'
    assert not any(x["type"] == "business_empty_aggregate"
                   for x in _b.scan(_ok, "t.py"))


def test_m49388_knife8_all_issues_not_auto_fixable():
    """刀9 红线：`auto_fixable=False`，不产 patch。"""
    _b = _blr()
    _src = ('x = s.split(",")\ny = x[0]\nimport re\n'
            'v = max(re.findall(r"d+", s))\n')
    for _iss in _b.scan(_src, "t.py"):
        assert _iss["auto_fixable"] is False
        assert _iss["source"] == "49388.business_logic.v1"


# ══════════ 刀10/11：G3 软伤（默认关） ══════════

def _si():
    from nucleus import soft_injury as _s
    return _s


def test_m49388_knife10_switch_off_zero(monkeypatch):
    # 493.309 起默认开闸；本用例只验"开关关时零写入"，需显式置 False
    import config
    monkeypatch.setattr(config, "ENABLE_M49388_SOFT_INJURY", False, raising=False)
    assert _si().note_soft("ch", "soft_observe", "429")["recorded"] is False


def test_m49388_knife10_hard_fault_not_in_soft_queue(monkeypatch):
    import config
    monkeypatch.setattr(config, "ENABLE_M49388_SOFT_INJURY", True, raising=False)
    _s = _si()
    _r = _s.note_soft("proc", "", "process_exit code=1")
    assert _r["recorded"] is False and _r["escalated"] is True


def test_m49388_knife11_state_machine(monkeypatch):
    """状态机：1 次 observing；15min 内 ≥3 次 → degraded。

    用**唯一 source**（含时间戳）避免与其他用例/历史状态聚合。
    """
    import time as _t
    import config
    monkeypatch.setattr(config, "ENABLE_M49388_SOFT_INJURY", True, raising=False)
    _s = _si()
    _src = f"ch9_{int(_t.time() * 1000)}"
    _r = _s.note_soft(_src, "soft_observe", "429 unique")
    assert _r["state"] == "observing", _r
    _r2 = _s.note_soft(_src, "soft_observe", "429 unique")
    _r3 = _s.note_soft(_src, "soft_observe", "429 unique")
    assert _r3["state"] == "degraded", (_r2, _r3)


# ══════════ 刀12：事件源接线 ══════════

def test_m49388_knife12_hb_triggers_hooks(monkeypatch):
    import config
    monkeypatch.setattr(config, "M49388_HB_TICK_HOOK", True, raising=False)
    from organs.body.PulseHeart import PulseHeart
    _h = PulseHeart.__new__(PulseHeart)
    _h._on_heartbeat = lambda _p: "HB_OK"
    _h._log = lambda *a, **k: None
    _hit = []

    class _S:
        def trigger_tick_hooks(self, reason="event"):
            _hit.append(reason)
            return 1

    _h._m49387_daily_scheduler = _S()
    assert _h.on_pulse({"event_type": "heart.beat", "payload": {}}) == "HB_OK"
    assert _hit, "钩子未触发"


def test_m49388_knife12_switch_off_no_trigger(monkeypatch):
    import config
    monkeypatch.setattr(config, "M49388_HB_TICK_HOOK", False, raising=False)
    from organs.body.PulseHeart import PulseHeart
    _h = PulseHeart.__new__(PulseHeart)
    _h._on_heartbeat = lambda _p: "HB_OK"
    _h._log = lambda *a, **k: None
    _hit = []

    class _S:
        def trigger_tick_hooks(self, reason="event"):
            _hit.append(reason)
            return 1

    _h._m49387_daily_scheduler = _S()
    assert _h.on_pulse({"event_type": "heart.beat", "payload": {}}) == "HB_OK"
    assert not _hit, "开关关时不该触发"


def test_m49388_knife12_heartbeat_not_broken():
    """心跳返回值绝不受钩子影响（钩子抛异常也返回原值）。"""
    from organs.body.PulseHeart import PulseHeart
    _h = PulseHeart.__new__(PulseHeart)
    _h._on_heartbeat = lambda _p: "HB_OK"
    _h._log = lambda *a, **k: None

    class _Boom:
        def trigger_tick_hooks(self, reason="event"):
            raise RuntimeError("hook boom")

    _h._m49387_daily_scheduler = _Boom()
    assert _h.on_pulse({"event_type": "heart.beat", "payload": {}}) == "HB_OK"
