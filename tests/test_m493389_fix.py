# -*- coding: utf-8 -*-
import json, logging, os, sys, threading, time
import pytest
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


# ---------------- 刀1 A116 审批旁路 ----------------
def test_a116_main_reflection_scope_gate_and_trace(tmp_path):
    import main as M
    from nucleus.evolution import approval_bridge as ab
    # 不通过：风险高 → 保持 verified，有 scope 阻断 trace
    p_bad = {"id": "refl_bad_389", "file": "organs/body/PulseLung.py", "method": "m",
             "risk_level": "高", "status": "pending", "trust_score": 80}
    assert M._m389_reflection_scope_approve(p_bad, root=str(tmp_path)) is False
    assert p_bad["status"] == "verified" and p_bad.get("scope_blocked_reason")
    assert "auto_approved" not in p_bad
    tp = ab.approval_trace_path(str(tmp_path))
    rows = [json.loads(x) for x in open(tp, encoding="utf-8") if x.strip()]
    assert any(r["patch_id"] == "refl_bad_389" and r["approved"] is False and r.get("blocked") == "scope" for r in rows)
    # 通过：低风险单文件 → approved + auto 标记 + trace approved
    p_ok = {"id": "refl_ok_389", "file": "organs/body/PulseLung.py", "method": "m",
            "risk_level": "低", "status": "pending", "trust_score": 80}
    assert M._m389_reflection_scope_approve(p_ok, root=str(tmp_path)) is True
    assert p_ok["status"] == "approved" and p_ok.get("auto_approved") is True
    assert p_ok.get("approved_source") == "auto_reflection_fix"
    rows2 = [json.loads(x) for x in open(tp, encoding="utf-8") if x.strip()]
    assert any(r["patch_id"] == "refl_ok_389" and r["approved"] is True for r in rows2)
    src = open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()
    assert "_m389_reflection_scope_approve(" in src and "approval_bridge" in src


class _PMFake:
    def __init__(self, root):
        self._project_root = str(root)
        self.saved = []
    def verify_in_copy(self, p):
        return {"passed": True, "errors": []}
    def save_pending_patch(self, p):
        self.saved.append(dict(p)); return True


def _exec(tmp_path, core=False):
    from nucleus.reasoning.SafeEvolutionExecutor import SafeEvolutionExecutor
    e = SafeEvolutionExecutor.__new__(SafeEvolutionExecutor)
    e._patch_manager = _PMFake(tmp_path)
    e._dynamic_llm_min_trust = lambda issue, base: 60
    e._is_core_file = lambda f: core
    e._resolve_core_auto_apply_status = lambda c: "verified"
    e._core_auto_apply_allowed = lambda: False
    return e


def test_a116_multi_verify_scope_gate_and_trace(tmp_path, monkeypatch):
    import config
    from nucleus.evolution import approval_bridge as ab
    monkeypatch.setattr(config, "EVOLUTION_CONFIG", dict(config.EVOLUTION_CONFIG,
        auto_apply_enabled=True, auto_apply_min_trust=60))
    e = _exec(tmp_path)
    p_bad = {"id": "multi_bad_389", "file": "a.py", "files": ["a.py", "b.py"],
             "method": "m", "issue_type": "x", "diff_summary": "d",
             "repair_source": "local_rule", "trust_score": 70, "risk_level": "低",
             "original_code": "def m(): pass", "modified_code": "def m(): return 1",
             "status": "pending"}
    assert e._verify_and_save_patch(p_bad) is True
    assert p_bad["status"] == "verified" and p_bad.get("scope_blocked_reason")
    assert "auto_approved" not in p_bad
    tp = ab.approval_trace_path(str(tmp_path))
    rows = [json.loads(x) for x in open(tp, encoding="utf-8") if x.strip()]
    assert any(r["patch_id"] == "multi_bad_389" and r["approved"] is False and r["blocked"] == "scope" for r in rows)
    # 通过单文件低风险
    p_ok = dict(p_bad, id="multi_ok_389", files=["a.py"])
    assert e._verify_and_save_patch(p_ok) is True
    assert p_ok["status"] == "approved" and p_ok.get("auto_approved") is True
    assert p_ok.get("approved_source") == "auto_multi_file"
    rows2 = [json.loads(x) for x in open(tp, encoding="utf-8") if x.strip()]
    assert any(r["patch_id"] == "multi_ok_389" and r["approved"] is True for r in rows2)
    # T3 核心文件仍不可自动批准
    e_core = _exec(tmp_path, core=True)
    p_core = dict(p_bad, id="multi_core_389", files=["config.py"], file="config.py")
    e_core._verify_and_save_patch(p_core)
    assert p_core["status"] != "approved" and "auto_approved" not in p_core


# ---------------- 刀2 A152 企微重连闭环 ----------------
class _LogCap:
    def __init__(self): self.rows = []
    def __getattr__(self, lvl):
        def _f(msg, *a, **k):
            try: self.rows.append(msg % a if a else str(msg))
            except Exception: self.rows.append(str(msg))
        return _f


class _Opts:
    def __init__(self, **kw): self.kw = kw


def test_a152_connect_fail_retries_not_run_forever_and_stop(tmp_path, monkeypatch):
    import nucleus.wecom_chat_bridge as W
    logs = _LogCap(); monkeypatch.setattr(W, "_logger", logs)
    class FakeWS:
        attempts = 0; inst = None
        def __init__(self, opts): self.handlers = {}; self.disconnected = False; FakeWS.inst = self
        def on(self, ev, cb): self.handlers[ev] = cb
        async def connect(self):
            FakeWS.attempts += 1
            if FakeWS.attempts == 1:
                raise TimeoutError("timed out during opening handshake")
            self.handlers.get("connected", lambda *a: None)()
        async def disconnect(self): self.disconnected = True
    monkeypatch.setattr(W, "WSClient", FakeWS)
    monkeypatch.setattr(W, "WSClientOptions", _Opts)
    b = W.WeComChatBridge(bot_id="b", secret="s")
    b.CONNECT_BACKOFF_BASE = 0.02; b.CONNECT_BACKOFF_MAX = 0.05
    b.HEALTH_POLL_SEC = 0.02; b.RECONNECT_TIMEOUT_SEC = 0.2
    b.start()
    deadline = time.time() + 3.0
    while time.time() < deadline and (FakeWS.attempts < 2 or b._last_connected_ts <= 0):
        time.sleep(0.02)
    assert FakeWS.attempts >= 2 and b._last_connected_ts > 0
    assert any("连接失败" in x for x in logs.rows)
    assert any("重连" in x for x in logs.rows)
    assert any("长连接已建立" in x for x in logs.rows)
    t0 = time.monotonic(); b.stop(); dt = time.monotonic() - t0
    assert dt <= 2.6
    time.sleep(0.1)
    assert b._thread is None or not b._thread.is_alive()


def test_a152_disconnected_sdk_reconnect_timeout_forces_rebuild(monkeypatch):
    import nucleus.wecom_chat_bridge as W
    logs = _LogCap(); monkeypatch.setattr(W, "_logger", logs)
    class FakeWS:
        attempts = 0; insts = []
        def __init__(self, opts): self.handlers = {}; self.disconnected = False; FakeWS.insts.append(self)
        def on(self, ev, cb): self.handlers[ev] = cb
        async def connect(self):
            FakeWS.attempts += 1
            self.handlers.get("connected", lambda *a: None)()
        async def disconnect(self): self.disconnected = True
    monkeypatch.setattr(W, "WSClient", FakeWS)
    monkeypatch.setattr(W, "WSClientOptions", _Opts)
    b = W.WeComChatBridge(bot_id="b", secret="s")
    b.CONNECT_BACKOFF_BASE = 0.02; b.CONNECT_BACKOFF_MAX = 0.05
    b.HEALTH_POLL_SEC = 0.02; b.RECONNECT_TIMEOUT_SEC = 0.08
    b.start()
    deadline = time.time() + 3.0
    while time.time() < deadline and FakeWS.attempts < 1:
        time.sleep(0.02)
    assert FakeWS.attempts == 1 and FakeWS.insts[0].handlers.get("disconnected")
    c0 = FakeWS.insts[0]
    c0.handlers["disconnected"]("no close frame received or sent")
    c0.handlers["reconnecting"](1)
    deadline = time.time() + 3.0
    while time.time() < deadline and FakeWS.attempts < 2:
        time.sleep(0.02)
    assert FakeWS.attempts >= 2, (FakeWS.attempts, logs.rows)
    assert any("未恢复" in x or "重建" in x for x in logs.rows), logs.rows
    assert any("长连接已建立" in x for x in logs.rows)
    b.stop(); time.sleep(0.1)
    assert b._thread is None or not b._thread.is_alive()


# ---------------- 刀3 A153 hardware_critical ----------------
class _Info:
    def __init__(self): self.levels = []; self.fail = False
    def set_load_level(self, level):
        if self.fail: raise RuntimeError("set fail")
        self.levels.append(level)


def _eh(info=None):
    from organs.core.PulseEmergencyHandler import PulseEmergencyHandler
    e = PulseEmergencyHandler()
    e.info_field = info if info is not None else _Info()
    e.logs = []; e.emits = []
    e._log = lambda lvl, msg, *a, **k: e.logs.append(str(msg))
    e._emit = lambda et, payload=None, **k: e.emits.append((et, payload or {}, k))
    return e


def test_a153_hardware_critical_recovery_truthful_and_on_alarm():
    e = _eh()
    assert e._m473_execute_recovery("hardware_critical") is True
    assert e.info_field.levels and e.info_field.levels[-1] == "critical"
    assert any("hardware_critical" in x and "降载critical=True" in x for x in e.logs), e.logs
    assert not any("未知告警类型 hardware_critical" in x for x in e.logs)
    # _on_alarm 真链：降载成功 → attempts/success 一致
    e2 = _eh()
    r = e2._on_alarm({"type": "hardware_critical", "level": "L3"})
    assert r["status"] == "recovery_attempted" and r["success"] is True
    assert e2._recovery_attempts == 1 and e2._successful_recoveries == 1
    assert e2.info_field.levels and e2.info_field.levels[0] == "critical"
    # 降载失败 → success False 且不计成功
    class _InfoNoSet:
        pass
    e3 = _eh(object.__new__(_InfoNoSet))  # 无 set_load_level ⇒ 真降载返回 False，不抛
    r3 = e3._on_alarm({"type": "hardware_critical", "level": "L3"})
    assert r3["status"] == "recovery_attempted" and r3["success"] is False
    assert e3._recovery_attempts == 1 and e3._successful_recoveries == 0


# ---------------- 刀4 A139 无地址 ERROR 规范 ----------------
def test_a139_location_quality_line808_desc_backfill_and_only_log(caplog):
    from nucleus.audit_problem_pool import enrich_issue_location, entry_from_issue
    # T1 行 808 → AST 回填 assess_context_health
    r = enrich_issue_location({"file": "nucleus/mnemosyne/ContextSnapshot.py", "line": 808,
                               "method": "", "type": "silent_exception"})
    assert r["method"] == "assess_context_health", r
    assert r["location_quality"] == "method_at_line" and r["patchable"] is True
    ent = entry_from_issue({"file": "nucleus/mnemosyne/ContextSnapshot.py", "line": 808,
                            "method": "", "type": "silent_exception"})
    assert ent["method"] == "assess_context_health" and ent["patchable"] is True
    # T2 desc file::method@line 回填
    d = {"type": "cc_ge50_new", "file": "", "line": 0, "method": "",
         "desc": "cc_ge50_new PulseController.py::_preprocess_search_topic@1317 复杂度过高"}
    r2 = enrich_issue_location(d)
    assert r2["file"].endswith("PulseController.py") and r2["method"] == "_preprocess_search_topic"
    assert r2["line"] == 1317 and r2["location_quality"] == "method_at_line" and r2["patchable"] is True
    # T3 空 file/line0 → only_log，patchable False，消费端不进队列
    r3 = enrich_issue_location({"file": "", "line": 0, "type": "silent_exception"})
    assert r3["location_quality"] == "only_log" and r3["patchable"] is False
    ent3 = entry_from_issue({"file": "", "line": 0, "type": "silent_exception"})
    assert ent3["location_quality"] == "only_log" and ent3["patchable"] is False
    from nucleus.reasoning.SafeEvolutionExecutor import SafeEvolutionExecutor as SEE
    e = SEE.__new__(SEE); e._project_root = ROOT
    bad = {"file": "", "line": 0, "type": "silent_exception", "method": ""}
    with caplog.at_level(logging.INFO):
        kept, _non, _grp = e._m284_gate_issues([bad])
    assert kept == [] and bad.get("manual_only") is True
    # T4 旧 line=0 条目连续消费两次：只一次 [284 D4]，manual_only 只标一次
    from nucleus.reasoning import SafeEvolutionExecutor as SEEMOD
    SEEMOD._M389_MANUAL_MARKED.clear()
    old1 = {"file": "organs/body/PulseLung.py", "line": 0, "type": "silent_exception", "method": ""}
    old2 = dict(old1)
    caplog.clear()
    with caplog.at_level(logging.INFO):
        k1, _, _ = e._m284_gate_issues([old1])
        k2, _, _ = e._m284_gate_issues([old2])
    assert k1 == [] and k2 == [] and old1.get("manual_only") and old2.get("manual_only")
    msgs = [r.getMessage() for r in caplog.records if "[284 D4]" in r.getMessage() and "manual_only" in r.getMessage()]
    assert len(msgs) == 1 and "fingerprint=" in msgs[0], msgs
    # T5 _m469_align no_target manual_only 一次 / fingerprint
    from nucleus.reasoning.SafeEvolutionExecutor import _m469_align_method_patch
    pa = {"modified_code": "def f():\n    return 1\n", "file": "", "method": "",
          "type": "silent_exception"}
    o1 = _m469_align_method_patch(dict(pa))
    o2 = _m469_align_method_patch(dict(pa))
    assert o1["how"] == "no_target" and o1.get("manual_only") is True and o1.get("fingerprint")
    assert o1.get("manual_only_first") is True and o2.get("manual_only_first") is False
    # _m284_skip_report manual_only 直接抑制
    e2 = SEE.__new__(SEE); e2._project_root = ROOT
    SEEMOD._M389_MANUAL_MARKED.clear()
    caplog.clear()
    with caplog.at_level(logging.INFO):
        i1 = {"file": "x.py", "line": 0, "type": "ambig", "location_quality": "file_only"}
        rr1 = e2._m284_skip_report(i1, "manual_only", "k", "u", "w", "n")
        rr2 = e2._m284_skip_report(dict(i1), "manual_only", "k", "u", "w", "n")
    assert rr1.get("manual_only_first") is True and rr2.get("manual_only_first") is False
    d4 = [r.getMessage() for r in caplog.records if "[284 D4]" in r.getMessage()]
    assert len(d4) == 1, d4
