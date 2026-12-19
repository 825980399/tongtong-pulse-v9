# -*- coding: utf-8 -*-
import ast, builtins, io, os, sys, threading, time, types
import pytest
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


# ---------------- 刀1 A144a: main stdio ----------------
def test_console_ready_no_nameerror_true_false(monkeypatch):
    import main
    calls = {"title": []}
    class _K:
        @staticmethod
        def GetConsoleWindow(): return 0 if calls.get("none") else 123
        @staticmethod
        def SetConsoleTitleW(t): calls["title"].append(t); return 1
    monkeypatch.setattr(__import__("ctypes"), "windll", types.SimpleNamespace(kernel32=_K))
    orig_open = builtins.open
    def fake_open(file, mode="r", *a, **k):
        if str(file) == "CONOUT$":
            return io.StringIO()
        return orig_open(file, mode, *a, **k)
    monkeypatch.setattr(builtins, "open", fake_open)
    calls["none"] = False
    ok, why = main._m49381_console_ready()
    assert ok is True and why == "ok" and calls["title"]
    assert not str(why).startswith("error_NameError")
    calls["none"] = True
    ok2, why2 = main._m49381_console_ready()
    assert ok2 is False and why2 == "no_hwnd"


def test_rebind_restart_stdin_direct_text_stream_no_textiowrapper(monkeypatch):
    import main
    monkeypatch.setenv("PULSE_SELF_RESTART_CHILD", "1")
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "stdin", sys.stdin)
    monkeypatch.setattr(os, "dup2", lambda a, b: None)
    class _ConIn:
        def __init__(self): self.closed = False; self._data = "你好\n"
        def fileno(self): return 999
        def readline(self): return self._data
    fake = _ConIn()
    orig_open = builtins.open
    opened = []
    def fake_open(file, mode="r", *a, **k):
        if str(file) == "CONIN$":
            opened.append((file, mode)); return fake
        return orig_open(file, mode, *a, **k)
    monkeypatch.setattr(builtins, "open", fake_open)
    # 若仍构造 TextIOWrapper(FileIO(0)) 直接失败
    monkeypatch.setattr(io, "TextIOWrapper", lambda *a, **k: (_ for _ in ()).throw(AssertionError("TextIOWrapper used")))
    monkeypatch.setattr(io, "FileIO", lambda *a, **k: (_ for _ in ()).throw(AssertionError("FileIO(0) used")))
    main._m473_rebind_restart_stdin()
    assert sys.stdin is fake and opened and main._M473_RESTART_STDIN_OK is True
    assert sys.stdin.readline() == "你好\n"


def test_rebind_restart_stdin_open_fail_degrades(monkeypatch, caplog):
    import main
    monkeypatch.setenv("PULSE_SELF_RESTART_CHILD", "1")
    monkeypatch.setattr(sys, "platform", "win32")
    orig_stdin = sys.stdin
    def boom(file, *a, **k):
        if str(file) == "CONIN$":
            raise OSError(22, "Invalid argument")
        raise AssertionError("unexpected open")
    monkeypatch.setattr(builtins, "open", boom)
    main._m473_rebind_restart_stdin()
    assert main._M473_RESTART_STDIN_OK is False
    assert sys.stdin is orig_stdin


# ---------------- 刀2 A144b: chat loop + boot crash log ----------------
def _chat_stub():
    from functions.chat.chat_service import ChatService
    cs = ChatService.__new__(ChatService)
    cs._running = True
    cs.logs = []
    cs._log = lambda lvl, msg, *a, **k: cs.logs.append((str(lvl), str(msg)))
    cs._process_message = lambda msg: None
    cs._handle_system_command = lambda msg: False
    return cs


def test_chat_loop_stdin_oserror_exits_once(monkeypatch):
    import functions.chat.chat_service as CS
    cs = _chat_stub()
    calls = {"input": 0, "print": 0, "sleep": 0}
    def bad_input(*a, **k):
        calls["input"] += 1
        raise OSError(22, "Invalid argument")
    monkeypatch.setattr(builtins, "input", bad_input)
    monkeypatch.setattr(CS, "_m188_safe_print", lambda *a, **k: calls.__setitem__("print", calls["print"] + 1))
    monkeypatch.setattr(CS.time, "sleep", lambda s: calls.__setitem__("sleep", calls["sleep"] + 1))
    cs._chat_loop()
    assert calls["input"] <= 2 and calls["input"] == 1
    assert calls["print"] == 0 and calls["sleep"] == 0
    assert cs._m384_stdin_disabled is True
    errs = [m for lvl, m in cs.logs if "[493.384]" in m and "stdin" in m and "ERROR" in lvl]
    assert len(errs) == 1


def test_chat_loop_unexpected_exception_backoff_cap_and_reset(monkeypatch):
    import functions.chat.chat_service as CS
    # 连续 RuntimeError 10 次：阈值处熔断退出，sleep 有调用
    cs = _chat_stub(); calls = {"input": 0, "sleep": []}
    def bad(*a, **k):
        calls["input"] += 1
        raise RuntimeError("boom")
    monkeypatch.setattr(builtins, "input", bad)
    monkeypatch.setattr(CS, "_m188_safe_print", lambda *a, **k: None)
    monkeypatch.setattr(CS.time, "sleep", lambda s: calls["sleep"].append(s))
    cs._chat_loop()
    assert calls["input"] == CS._M384_MAX_CONSECUTIVE_ERR
    assert len(calls["sleep"]) == CS._M384_MAX_CONSECUTIVE_ERR - 1
    assert any(lvl == "CRITICAL" and "熔断" in m for lvl, m in cs.logs)
    # 成功 input 后清零：err, success, err, err, err -> 在 5 次 input 后熔断
    cs2 = _chat_stub(); seq = {"n": 0}; sleeps2 = []
    def mixed(*a, **k):
        seq["n"] += 1
        if seq["n"] == 2:
            return "这是一个正常的问题输入"
        raise RuntimeError("boom")
    monkeypatch.setattr(builtins, "input", mixed)
    monkeypatch.setattr(CS.time, "sleep", lambda s: sleeps2.append(s))
    cs2._chat_loop()
    assert seq["n"] == 5, seq
    assert len(sleeps2) == 3  # err1; success reset; err1/err2 sleep; 第3次err熔断
    err_logs = [m for lvl, m in cs2.logs if "对话循环异常" in m]
    assert len(err_logs) == 4 and "连续 1/" in err_logs[1]


def test_boot_crash_log_rotation_and_limit(tmp_path):
    from main import _m384_prepare_boot_crash_log
    p = tmp_path / "boot_crash.log"
    old = "旧崩溃日志" * 50
    p.write_text(old, encoding="utf-8")
    _m384_prepare_boot_crash_log(str(p), max_bytes=100)
    bak = tmp_path / "boot_crash.log.1"
    assert bak.exists() and bak.read_text(encoding="utf-8") == old
    assert p.exists() and p.stat().st_size == 0
    with open(p, "a", encoding="utf-8") as f:
        f.write("新日志")
    # 低于上限不轮转
    p.write_text("短日志", encoding="utf-8")
    _m384_prepare_boot_crash_log(str(p), max_bytes=100)
    assert p.read_text(encoding="utf-8") == "短日志"
    assert bak.read_text(encoding="utf-8") == old


# ---------------- 刀3 A145a: auto patch gate ----------------
def _patch_incident(tmp_path):
    tgt = tmp_path / "organs" / "body" / "PulseLung.py"
    tgt.parent.mkdir(parents=True, exist_ok=True)
    tgt.write_text("def f():\n    return 1\n", encoding="utf-8")
    return tgt, {
        "id": "patch_multi_1797521772_65e3",
        "file": str(tgt),
        "method": "f",
        "original_code": "def f():\n    return 1\n",
        "modified_code": "def f():\n    # _in_progress\n    return 2\n",
        "diff_summary": "第2行: 1→2",
        "repair_source": "llm_multi_file",
        "risk_level": "中",
        "trust_score": 60,
        "status": "approved",
        "auto_approved": True,
        "approved_source": "auto_multi_file",
        "m406_risk": {"eligible": False, "reason": "not_low_risk"},
        "unit_tests_green": False,
        "reprobe_verdict": "ineffective",
        "problem_fixed": False,
        "applied": False,
    }


def test_incident_machine_patch_blocked_not_applied(tmp_path, monkeypatch):
    import config
    from nucleus.reasoning.PatchManager import PatchManager
    old_evo = config.EVOLUTION_CONFIG
    evo = dict(old_evo)
    evo.update({"auto_apply_enabled": True, "auto_apply_max_risk": 2,
                "auto_apply_min_trust": 50, "auto_apply_cooldown": 0})
    monkeypatch.setattr(config, "EVOLUTION_CONFIG", evo)
    tgt, patch = _patch_incident(tmp_path)
    before = tgt.read_text(encoding="utf-8")
    pm = PatchManager(str(tmp_path))
    pm._last_apply_time = 0.0
    r = pm._check_patch_safety(patch)
    assert r["safe"] is False and r.get("reason"), r
    pm._save_patch_list(pm._pending_file, [patch])
    res = pm.apply_all_pending(only_approved=True)
    assert res.get("applied", 0) == 0
    assert tgt.read_text(encoding="utf-8") == before
    assert res.get("safety_blocked", 0) >= 1 or res.get("failed", 0) >= 1
    saved = pm._load_patch_list(pm._pending_file)
    if saved:
        assert saved[0].get("applied") is not True
        assert saved[0].get("safety_blocked_reason") or saved[0].get("reject_reason") or saved[0].get("apply_error")


def _qualified_machine_patch(tmp_path):
    tgt = tmp_path / "organs" / "senses" / "PulseTouch.py"
    tgt.parent.mkdir(parents=True, exist_ok=True)
    orig = "def _on_touch(self):\n    # 旧注释\n    return 1\n"
    modi = "def _on_touch(self):\n    # 新注释\n    return 1\n"
    tgt.write_text(orig, encoding="utf-8")
    return tgt, {
        "id": "patch_auto_qualified", "file": str(tgt), "method": "_on_touch",
        "original_code": orig, "modified_code": modi,
        "verification": {"passed": True}, "no_regression": True,
        "post_apply_errors": None, "verified": True,
        "risk_level": "低", "trust_score": 95,
        "status": "approved", "auto_approved": True,
        "approved_source": "auto_single_file", "repair_source": "llm",
        "m406_risk": {"eligible": True, "checks": {"unit_tests_green": True}},
        "reprobe_verdict": "true_pass", "reprobe_baseline_hits": 2,
        "reprobe_after_hits": 0,
    }


def test_machine_gate_matrix(tmp_path, monkeypatch):
    import config
    from nucleus.reasoning.PatchManager import PatchManager
    monkeypatch.setattr(config, "EVOLUTION_CONFIG", dict(config.EVOLUTION_CONFIG,
        auto_apply_enabled=True, auto_apply_max_risk=2, auto_apply_min_trust=50,
        auto_apply_cooldown=0))
    tgt, base = _patch_incident(tmp_path)
    _, qbase = _qualified_machine_patch(tmp_path)
    pm = PatchManager(str(tmp_path)); pm._last_apply_time = 0.0
    # human approval (no auto markers / approved_by) bypasses
    hp = {"status": "approved", "trust_score": 10, "risk_level": "高", "file": str(tgt)}
    assert pm._check_patch_safety(hp)["safe"] is True
    hp2 = dict(hp, approved_by="星轨", repair_source="llm_multi_file")
    assert pm._check_patch_safety(hp2)["safe"] is True
    # eligible False even if high trust/low risk
    bad = dict(qbase, m406_risk={"eligible": False, "checks": {"unit_tests_green": True}})
    r = pm._check_patch_safety(bad)
    assert r["safe"] is False and "M406" in r["reason"], r
    # missing M406 fail-closed
    miss = dict(qbase); miss.pop("m406_risk")
    assert pm._check_patch_safety(miss)["safe"] is False
    # production shape: unit_tests_green only nested in m406_risk.checks; no top fields -> passes
    r_ok = pm._check_patch_safety(dict(qbase))
    assert r_ok["safe"] is True, r_ok
    # tests not green (nested false)
    unt = dict(qbase, m406_risk={"eligible": True, "checks": {"unit_tests_green": False}})
    assert pm._check_patch_safety(unt)["safe"] is False
    # ineffective / reprobe fail
    ineff = dict(qbase, reprobe_verdict="ineffective", reprobe_after_hits=2)
    assert pm._check_patch_safety(ineff)["safe"] is False
    # machine strict: after_hits missing or >0 not accepted
    noafter = dict(qbase); noafter.pop("reprobe_after_hits")
    assert pm._check_patch_safety(noafter)["safe"] is False
    after1 = dict(qbase, reprobe_after_hits=1)
    assert pm._check_patch_safety(after1)["safe"] is False
    # forged eligible=True with real logic diff -> real narrow gate rejects
    forged = dict(qbase,
        original_code="def _on_touch(self):\n    return 1\n",
        modified_code="def _on_touch(self):\n    # _in_progress\n    return 2\n",
        m406_risk={"eligible": True, "checks": {"unit_tests_green": True}},
        verified=True)
    gate_ok, gate_why = PatchManager._m406_narrow_gate(forged)
    assert gate_ok is False and "logic" in str(gate_why), (gate_ok, gate_why)
    r_forged = pm._check_patch_safety(forged)
    assert r_forged["safe"] is False and "窄闸" in r_forged["reason"], r_forged


def test_annotate_rows_real_qualified_machine_patch_passes(tmp_path, monkeypatch):
    import config
    from nucleus.reasoning.PatchManager import PatchManager
    from nucleus.evolution.patch_risk_gate import annotate_rows
    monkeypatch.setattr(config, "EVOLUTION_CONFIG", dict(config.EVOLUTION_CONFIG,
        auto_apply_enabled=True, auto_apply_max_risk=2, auto_apply_min_trust=50,
        auto_apply_cooldown=0))
    _, patch = _qualified_machine_patch(tmp_path)
    patch.pop("m406_risk", None)
    # use status recognized as verified while annotating, then machine-approved
    ann_patch = dict(patch, status="verified")
    ar = annotate_rows([ann_patch])
    assert ar["changed"] >= 1 and ann_patch.get("m406_risk", {}).get("eligible") is True, ann_patch.get("m406_risk")
    assert ann_patch["m406_risk"]["checks"]["unit_tests_green"] is True
    # now real machine-approved row (production shape: no top unit_tests_green/problem_fixed)
    ann_patch["status"] = "approved"
    pm = PatchManager(str(tmp_path)); pm._last_apply_time = 0.0
    r = pm._check_patch_safety(ann_patch)
    assert r["safe"] is True, r


def test_verify_and_save_multi_marks_auto_approved(monkeypatch):
    import config
    from nucleus.reasoning.SafeEvolutionExecutor import SafeEvolutionExecutor
    monkeypatch.setattr(config, "EVOLUTION_CONFIG", dict(config.EVOLUTION_CONFIG,
        auto_apply_enabled=True, auto_apply_min_trust=60))
    class PM:
        def __init__(self): self.saved = []
        def verify_in_copy(self, p): return {"passed": True, "errors": []}
        def save_pending_patch(self, p): self.saved.append(dict(p)); return True
    exe = SafeEvolutionExecutor.__new__(SafeEvolutionExecutor)
    exe._patch_manager = PM()
    exe._dynamic_llm_min_trust = lambda issue, base: 60
    exe._is_core_file = lambda f: False
    exe._resolve_core_auto_apply_status = lambda core: "verified"
    exe._core_auto_apply_allowed = lambda: False
    patch = {"id": "patch_multi_test_65e3", "file": "organs/body/PulseLung.py",
             "method": "f", "issue_type": "x", "diff_summary": "d",
             "risk_level": "低",  # ★493.389 A116：自动批准前须过 scope（低风险单文件）
             "repair_source": "llm_multi_file", "trust_score": 70,
             "original_code": "def f(): pass", "modified_code": "def f(): return 1",
             "status": "pending"}
    assert exe._verify_and_save_patch(patch) is True
    assert patch.get("auto_approved") is True and patch.get("approved_source")
    assert patch.get("status") == "approved" and exe._patch_manager.saved


# ---------------- 刀4 A145b: self_inspector + reprobe ----------------
def _insp():
    from nucleus.self_inspector import SelfInspector
    i = object.__new__(SelfInspector)
    i._generate_fix_suggestion = lambda *a, **k: "sug"
    return i


def _method_src(path, name):
    src = open(path, encoding="utf-8").read()
    t = ast.parse(src)
    for n in ast.walk(t):
        if isinstance(n, ast.FunctionDef) and n.name == name:
            return ast.get_source_segment(src, n)
    raise AssertionError(name)


def test_periodic_check_no_false_positive_pulselung_and_real_periodic():
    insp = _insp()
    body = _method_src(os.path.join(ROOT, "organs", "body", "PulseLung.py"), "_m382_submit_async")
    issues = []
    insp._check_periodic_task_no_reentry(body, "organs/body/PulseLung.py", "肺", "_m382_submit_async", 1, issues)
    assert issues == [], issues
    # real periodic self-scheduling Timer without guard -> must report
    per = "def _tick(self):\n    self._t = threading.Timer(5, self._tick)\n    self._t.start()\n"
    iss2 = []
    insp._check_periodic_task_no_reentry(per, "x.py", "x", "_tick", 1, iss2)
    assert len(iss2) == 1 and iss2[0]["type"] == "periodic_task_no_reentry"
    # real guard fields still pass
    guarded = ("def _tick(self):\n    with self._timer_lock:\n"
               "        if self._next_timer is not None and self._next_timer.is_alive():\n"
               "            return\n")
    iss3 = []
    insp._check_periodic_task_no_reentry(guarded, "x.py", "x", "_tick", 1, iss3)
    assert iss3 == []
    # comment / unrelated identifier substring must NOT count as guard
    fake_guard = ("def _tick(self):\n    # _in_progress and _timer_lock in comment\n"
                  "    self._m382_submit_in_progress = True\n"
                  "    self._t = threading.Timer(5, self._tick)\n    self._t.start()\n")
    iss4 = []
    insp._check_periodic_task_no_reentry(fake_guard, "x.py", "x", "_tick", 1, iss4)
    assert len(iss4) == 1, iss4


def test_reprobe_true_pass_requires_full_after_zero_and_derive():
    from nucleus.evolution.patch_active_reprobe import active_reprobe
    from nucleus.evolution.patch_verification_split import derive_problem_fixed
    # 修复前 2 个 silent exception，修复后只改第一个，第二个仍保留（即使 diff 有 _in_progress 字样）
    orig = ("def f():\n    try:\n        a()\n    except Exception:\n        pass\n"
            "    try:\n        b()\n    except Exception:\n        pass\n")
    modi = ("def f():\n    # _in_progress\n    try:\n        a()\n    except Exception as e:\n        log(e)\n"
            "    try:\n        b()\n    except Exception:\n        pass\n")
    r = active_reprobe({"issue_type": "silent_exception", "original_code": orig, "modified_code": modi})
    assert r["reprobe_verdict"] != "true_pass", r
    p = {"reprobe_verdict": r["reprobe_verdict"], "reprobe_baseline_hits": r["reprobe_baseline_hits"],
         "reprobe_after_hits": r["reprobe_after_hits"]}
    assert derive_problem_fixed(p)[0] is not True
    # genuine fix: baseline 2 hits -> after 0 => true_pass / problem_fixed True
    good_modi = ("def f():\n    try:\n        a()\n    except Exception as e:\n        log(e)\n"
                 "    try:\n        b()\n    except Exception as e:\n        log(e)\n")
    r2 = active_reprobe({"issue_type": "silent_exception", "original_code": orig, "modified_code": good_modi})
    assert r2["reprobe_verdict"] == "true_pass" and r2["reprobe_baseline_hits"] == 2 and r2["reprobe_after_hits"] == 0
    assert derive_problem_fixed({"reprobe_verdict": "true_pass", "reprobe_baseline_hits": 2, "reprobe_after_hits": 0}) == (True, "reprobe_true_pass")
    # ineffective / after hits >0 never True
    assert derive_problem_fixed({"reprobe_verdict": "ineffective", "reprobe_baseline_hits": 2})[0] is not True
    assert derive_problem_fixed({"reprobe_verdict": "true_pass", "reprobe_baseline_hits": 2, "reprobe_after_hits": 1})[0] is not True


def test_historical_unmarked_machine_shape_rejected_still(tmp_path, monkeypatch):
    """★493.384 补交：事故历史形状（无 auto_approved/approved_source，仅 repair_source=llm_multi_file）按来源识别为机器并拒绝。"""
    import config
    from nucleus.reasoning.PatchManager import PatchManager
    monkeypatch.setattr(config, "EVOLUTION_CONFIG", dict(config.EVOLUTION_CONFIG,
        auto_apply_enabled=True, auto_apply_max_risk=2, auto_apply_min_trust=60,
        auto_apply_cooldown=0))
    tgt, p = _patch_incident(tmp_path)
    p.pop("auto_approved", None); p.pop("approved_source", None)
    p.update({"trust_score": 50, "risk_level": "中", "repair_source": "llm_multi_file",
              "m406_risk": {"eligible": False}, "unit_tests_green": False,
              "reprobe_verdict": "ineffective", "problem_fixed": False})
    assert PatchManager._m384_is_machine_approval(p) is True
    pm = PatchManager(str(tmp_path)); pm._last_apply_time = 0.0
    r = pm._check_patch_safety(p)
    assert r["safe"] is False, r
