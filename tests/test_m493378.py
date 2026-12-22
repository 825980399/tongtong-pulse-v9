# -*- coding: utf-8 -*-
import json, os, subprocess, sys, threading, time
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

_SRC = '''class Demo:
    def class_m(self, x):
        """类方法文档"""
        return x + 1

def module_f(y):
    """模块函数文档"""
    def outer(z):
        """外部嵌套"""
        def inner(w):
            return w * 2
        return inner(z)
    return outer(y)

async def async_f(q):
    """异步函数"""
    return q

class Parser:
    def parse(self, tree):
        def visit_FunctionDef(node):
            return node
        return visit_FunctionDef(tree)
'''


def test_t7_inspector_378_deep_direct_doc(tmp_path):
    from nucleus.self_inspector import SelfInspector
    fp = tmp_path / "demo378.py"; fp.write_text(_SRC, encoding="utf-8")
    insp = SelfInspector()
    methods = insp.parse_methods(str(fp))
    names = {m["name"] for m in methods}
    assert len(methods) == 7 and names == {
        "class_m", "module_f", "module_f.outer", "module_f.outer.inner",
        "async_f", "parse", "parse.visit_FunctionDef"}
    insp._scan_all_organs = lambda: {"demo378": {
        "file_path": str(fp), "directory": "tmp", "classes": [], "methods": methods,
        "method_count": len(methods)}}
    for nm in ("class_m", "module_f", "module_f.outer.inner", "parse.visit_FunctionDef"):
        d = insp.get_method_body("demo378", nm)
        assert d and d["body"] and d["line_number"] > 0, nm
    assert "return w" in insp.get_method_body("demo378", "inner")["body"]
    assert "return node" in insp.get_method_body("demo378", "visit_FunctionDef")["body"]
    # 深嵌套 a.b.c 完整链
    deep = tmp_path / "deep378.py"
    deep.write_text('def a():\n    """a"""\n    def b():\n        def c():\n            return "deep377"\n        return c()\n    return b()\n', encoding="utf-8")
    dm = insp.parse_methods(str(deep))
    assert {m["name"] for m in dm} == {"a", "a.b", "a.b.c"}
    # 同名嵌套不同外层
    dup = tmp_path / "dup378.py"
    dup.write_text('def x():\n    def inner():\n        return "x1"\n    return inner()\ndef y():\n    def inner():\n        return "y2"\n    return inner()\n', encoding="utf-8")
    dp = insp.parse_methods(str(dup))
    dn = {m["name"] for m in dp}
    assert {"x.inner", "y.inner"} <= dn
    insp._scan_all_organs = lambda: {"deep378": {"file_path": str(deep), "directory": "tmp",
        "classes": [], "methods": dm, "method_count": len(dm)}}
    assert "deep377" in insp.get_method_body("deep378", "a.b.c")["body"]
    # 空/纯空白 docstring 不炸无噪音
    blank = tmp_path / "blank378.py"
    blank.write_text('def f1():\n    """   """\n    return 1\ndef f2():\n    """\n       \n    """\n    return 2\n', encoding="utf-8")
    bm = insp.parse_methods(str(blank))
    assert all(m["doc"] == "" for m in bm)


def test_t8_enqueue_real_parse_and_nofetch_helper(tmp_path):
    from nucleus.self_inspector import SelfInspector
    from organs.brain.PulseCodeLearner import PulseCodeLearner
    fp = tmp_path / "demo378b.py"; fp.write_text(_SRC, encoding="utf-8")
    methods = SelfInspector().parse_methods(str(fp))
    o = PulseCodeLearner.__new__(PulseCodeLearner)
    logs = []; o._log = lambda lvl, msg, *a, **k: logs.append(str(msg))
    prog = {"pending": [], "total_methods": 0}
    for m in methods:
        o._enqueue_pending_entry(prog, {"organ": "demo378b", "method": m["name"],
            "has_doc": bool(m["doc"]), "file_path": str(fp), "understood": False})
    assert len(prog["pending"]) == 7
    assert prog["total_methods"] == 7
    # 重复入队不增
    o._enqueue_pending_entry(prog, {"organ": "demo378b", "method": "class_m",
        "has_doc": True, "file_path": str(fp), "understood": False})
    assert len(prog["pending"]) == 7
    # nofetch helper 真调 3 次
    cur = prog["pending"][0]
    for i in (1, 2, 3):
        att, stop = o._m377_handle_nofetch(cur, "demo378b", cur["method"])
        assert att == i and stop == (i == 3)
    assert cur["m308_nofetch"] is True and cur["last_error"] == "nofetch:method_body_unavailable"


class _FakeInfo:
    def __getattr__(self, name):
        return lambda *a, **k: None


def _real_heart_378():
    from organs.body.PulseHeart import PulseHeart
    h = PulseHeart.__new__(PulseHeart)
    h._timer_lock = threading.Lock(); h._timer_lock_owner = None; h._timer_lock_since = 0.0
    h._timer_gen = 0; h._next_timer = None
    h.current_interval = 0.5; h._beat_count = 0
    h._m396_sched_created = 0; h._m396_sched_skipped = 0
    h.is_running = True; h._last_beat_time = time.time() - 99.0
    h._heartbeat_in_progress = False; h._heartbeat_started_at = 0.0
    h._m374_beat_seq = 0; h._m374_takeover = 0; h._m374_takeover_streak = 0
    h.info_field = _FakeInfo()
    h.logs = []
    h._log = lambda lvl, msg, *a, **k: h.logs.append(str(msg))
    h._m49381_purge_in_progress = lambda: None
    h._m396_trace_enter = lambda: None
    h._m374_dump_stall = lambda held: None
    h._m374_schedule_ahead = lambda: PulseHeart._schedule_next_beat(h)
    h._hb_schedule_next_safely = lambda early_exit=False: None
    h._m374_guard_lease = lambda: 0.5
    h._m396_confirm_rescue = lambda *a, **k: None
    h._m396_beat_status = lambda: "搏动中"
    h.fired = threading.Event()
    def _beat(status):
        h._beat_count += 1; h.fired.set()
    h._hb_execute_beat = _beat
    return h


def test_t4_start_blocked_watchdog_rescues_new_timer(monkeypatch):
    from organs.body.PulseHeart import PulseHeart
    h = _real_heart_378()
    gate = threading.Event(); started = threading.Event()
    orig_start = threading.Timer.start
    state = {"first": True}
    def fake_start(self_t):
        if state["first"]:
            state["first"] = False; started.set(); gate.wait(5.0); return
        return orig_start(self_t)
    monkeypatch.setattr(threading.Timer, "start", fake_start)
    t1 = threading.Thread(target=lambda: PulseHeart._schedule_next_beat(h)); t1.start()
    assert started.wait(2.0)
    # 模拟守卫卡死 + 看门狗强制复位救援
    h._heartbeat_in_progress = True; h._heartbeat_started_at = time.time() - 100.0
    r = h.m365_beat_watchdog()
    assert h.fired.wait(3.0), f"新 Timer 未 fire: {r} {h.logs}"
    assert h._beat_count >= 1
    gate.set(); t1.join(2.0)
    # 旧线程迟到返回不得破坏新 Timer
    assert h._next_timer is not None
    PulseHeart._cancel_timer(h)


def test_start_failure_clears_slot(monkeypatch):
    from organs.body.PulseHeart import PulseHeart
    h = _real_heart_378()
    calls = {"n": 0}
    orig_start = threading.Timer.start
    def fail_once(self_t):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("boom_start")
        return orig_start(self_t)
    monkeypatch.setattr(threading.Timer, "start", fail_once)
    with pytest.raises(RuntimeError):
        PulseHeart._schedule_next_beat(h)
    assert h._next_timer is None
    assert PulseHeart._schedule_next_beat(h) is True
    assert h.fired.wait(2.0)
    PulseHeart._cancel_timer(h)


def test_a140_spawn_child_does_not_enable(tmp_path, monkeypatch):
    from nucleus import faulthandler_watch as fw
    class _CP:
        name = "SpawnProcess-9"
    monkeypatch.setattr(fw.os, "environ", os.environ)
    import multiprocessing as mp
    monkeypatch.setattr(mp, "current_process", lambda: _CP())
    logp = tmp_path / "nope.log"
    assert fw.enable(str(logp)) is False
    assert not logp.exists()
    script = tmp_path / "spawn378.py"
    log2 = tmp_path / "spawn378.log"
    out = tmp_path / "spawn378.json"
    script.write_text(
        "import json,multiprocessing,os,sys,threading\n"
        f"sys.path.insert(0, r'{ROOT}')\n"
        "from nucleus import faulthandler_watch as fw\n"
        f"LOG = r'{log2}'\n"
        "TOP = fw.enable(LOG)\n"
        "def child(q):\n"
        "    r = fw.enable(LOG)\n"
        "    q.put((bool(r), multiprocessing.current_process().name, [t.name for t in threading.enumerate()]))\n"
        "if __name__ == '__main__':\n"
        "    ctx = multiprocessing.get_context('spawn')\n"
        "    q = ctx.Queue(); p = ctx.Process(target=child, args=(q,)); p.start()\n"
        "    cr = q.get(timeout=30); p.join(10)\n"
        "    json.dump({'top': bool(TOP), 'child': cr}, open(r'" + str(out) + "', 'w'))\n",
        encoding="utf-8")
    r = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    d = json.loads(out.read_text(encoding="utf-8"))
    assert d["top"] is True
    assert d["child"][0] is False and d["child"][1] != "MainProcess"
    assert "faulthandler-hb" not in d["child"][2]
    lines = log2.read_text(encoding="utf-8").splitlines()
    assert sum(1 for x in lines if "[A67] faulthandler 已启用" in x) == 1


# ---------------- 378 退补行为用例 ----------------
def _learn_fixture(pending_restore=None, monkeypatch=None):
    from organs.brain.PulseCodeLearner import PulseCodeLearner
    if monkeypatch is not None:
        import nucleus.runtime_metrics as _rm
        class _Ctl:
            def register(self, *a, **k): return None
            def should_execute(self, *a, **k): return True
        monkeypatch.setattr(_rm, "get_adaptive_controller", lambda: _Ctl())
    o = PulseCodeLearner.__new__(PulseCodeLearner)
    logs = []; o._log = lambda lvl, msg, *a, **k: logs.append(str(msg))
    o.logs = logs
    class _Ins:
        def get_organ_code_structure(self):
            return {"demo378b": {"file_path": "/tmp/none.py", "directory": "tmp",
                                 "classes": [], "methods": [], "method_count": 1}}
        def get_method_body(self, organ, method):
            return None
    o._get_inspector = lambda: _Ins()
    o._cached_organ_structure = _Ins().get_organ_code_structure()
    o._m484_begin_round = lambda: None
    o._trace_entry = lambda *a, **k: None
    o._is_valid_structure = lambda x: True
    o._is_error_structure = lambda x: False
    o._m300_ensure_organ_coverage = lambda *a, **k: {}
    o._m301_dedup_pending = lambda p: None
    o._m301_thin_nodoc_queue = lambda p: None
    o._m301_finalize_total = lambda p: None
    o._m297_backfill_pending_understood = lambda p: 0
    o._m307_sample_batch = lambda pend, bs: (pend[:bs], {"hasdoc": len(pend), "with_doc_text": 0, "nodoc": 0})
    o._m65_code_learning_adaptive_enabled = lambda: False
    o._m65_get_load_level = lambda: "light"
    o.get_stats = lambda: {"understood": 0, "total_methods": 1}
    o._restore_code_progress_from_snapshot = lambda: pending_restore
    o._inference_trace = []
    return o


def test_t9_public_restore_entry(tmp_path, monkeypatch):
    f = tmp_path / "r378.py"; f.write_text("def class_m():\n    return 1\n", encoding="utf-8")
    _mt = os.path.getmtime(f)
    old = [
        {"organ": "demo", "method": "class_m", "file_path": str(f), "file_mtime": _mt, "understood": True, "doc": "旧文档"},
        {"organ": "demo", "method": "class_m", "file_path": str(f), "file_mtime": _mt, "understood": False},
        {"organ": "demo", "method": "gone.nodoc", "file_path": str(f), "file_mtime": _mt, "has_doc": True, "m292_nodoc": True},
    ]
    restored = {"understood": 1, "total_methods": 3, "pending": old}
    o = _learn_fixture(restored, monkeypatch)
    o._learn_own_code_structure()
    prog = getattr(o, "_code_understanding_progress", {})
    pend = prog.get("pending") or []
    assert len(pend) == 2, pend
    cm = [p for p in pend if p["method"] == "class_m"][0]
    assert cm["understood"] is True and cm["doc"] == "旧文档"
    assert all("attempt_count" in p and "last_error" in p for p in pend)
    nod = [p for p in pend if p["method"] == "gone.nodoc"][0]
    assert nod.get("m292_nodoc") is True
    assert o._enqueue_pending_entry(prog, {"organ": "demo", "method": "class_m",
                                           "file_path": str(f), "understood": False}) is False
    assert o._enqueue_pending_entry(prog, {"organ": "demo", "method": "gone.nodoc",
                                           "file_path": str(f), "understood": False}) is False


def test_t10_learn_main_three_nofetch_rounds(tmp_path, monkeypatch):
    f = tmp_path / "nf378.py"; f.write_text("def missing():\n    return 1\n", encoding="utf-8")
    o = _learn_fixture(None, monkeypatch)
    o._code_understanding_progress = {"total_methods": 1, "understood": 0,
        "pending": [{"organ": "demo", "method": "missing.inner", "has_doc": True,
                     "understood": False, "file_path": str(f), "file_mtime": os.path.getmtime(f)}]}
    for i in (1, 2, 3):
        o._learn_own_code_structure()
        cur = o._code_understanding_progress["pending"][0]
        assert cur.get("attempt_count") == i, (i, cur)
        assert cur["last_error"] == "nofetch:method_body_unavailable"
        if i == 3:
            assert cur.get("m292_nodoc") is True and cur.get("m308_nofetch") is True
    o._learn_own_code_structure()
    cur = o._code_understanding_progress["pending"][0]
    assert cur.get("attempt_count") == 3, cur
    cur["file_mtime"] = 0.0
    o._learn_own_code_structure()
    cur2 = o._code_understanding_progress["pending"][0]
    assert not cur2.get("m292_nodoc") and not cur2.get("m308_nofetch")


def test_t3_watchdog_loop_timeout_still_snapshots_and_traces(tmp_path, monkeypatch):
    from organs.body.PulseHeart import PulseHeart
    import organs.body.PulseHeart as PH
    h = PulseHeart.__new__(PulseHeart)
    h._timer_lock = threading.Lock(); h._timer_lock_owner = None; h._timer_lock_since = 0.0
    h._timer_gen = 0; h._next_timer = None; h.current_interval = 1.0
    h.is_running = True; h._last_beat_time = time.time() - 20.0; h._beat_count = 3
    h._heartbeat_in_progress = False; h._heartbeat_started_at = 0.0
    h._m374_beat_seq = 0; h._m374_takeover = 0; h._m374_takeover_streak = 0
    h._m365_wd_running = True; h._m365_wd_gap_warn = 0
    h._m374_wd_trace_at = 0.0; h._m396_stall_snap_at = 0.0
    h.logs = []; h._log = lambda lvl, msg, *a, **k: h.logs.append((str(lvl), str(msg), k))
    h._m49381_purge_in_progress = lambda: None
    h._m396_confirm_rescue = lambda *a, **k: None
    h._m374_dump_stall = lambda held: None
    h.info_field = _FakeInfo(); h._trigger_heartbeat = lambda: None
    h._m396_stall_snapshot_path = lambda: str(tmp_path / "hs.json")
    calls = []
    orig_snap = PulseHeart._m396_stall_snapshot
    orig_trace = PulseHeart._m374_wd_trace
    def spy_snap():
        calls.append("snap"); return orig_snap(h)
    def spy_trace():
        calls.append("trace"); return orig_trace(h)
    h._m396_stall_snapshot = spy_snap
    h._m374_wd_trace = spy_trace
    hold = threading.Event(); done = threading.Event()
    def holder():
        h._timer_lock.acquire(); hold.set(); time.sleep(3.0); h._timer_lock.release(); done.set()
    t = threading.Thread(target=holder, daemon=True); t.start(); assert hold.wait(1.0)
    orig_sleep = PH.time.sleep
    def fake_sleep(_s):
        h._m365_wd_running = False
    monkeypatch.setattr(PH.time, "sleep", fake_sleep)
    t0 = time.time()
    h._m365_watchdog_loop()
    dt = time.time() - t0
    monkeypatch.setattr(PH.time, "sleep", orig_sleep)
    assert dt <= 3.0, dt
    assert "snap" in calls and "trace" in calls
    assert any("heartbeat_timer_lock_timeout" in m for _, m, _ in h.logs), h.logs
    h._m365_wd_running = True
    monkeypatch.setattr(PH.time, "sleep", fake_sleep)
    h._m365_watchdog_loop()
    monkeypatch.setattr(PH.time, "sleep", orig_sleep)
    assert calls.count("snap") >= 2 and calls.count("trace") >= 2
    PulseHeart._cancel_timer(h)


def test_t6_real_heartbeat_start_stop():
    from organs.body.PulseHeart import PulseHeart
    from nucleus.const import SystemEvent
    h = PulseHeart()
    class IF:
        def publish(self, p): pass
    h.info_field = IF(); h.current_interval = 0.5
    h._m365_start_watchdog = lambda: None
    before = {id(t) for t in threading.enumerate()}
    try:
        h.start()
        h.on_pulse({"event_type": SystemEvent.BOOT, "payload": {}, "priority": 3, "layer": "L0"})
        time.sleep(2.2)
        b1 = h._beat_count
        assert b1 >= 2, b1
        h.stop()
        time.sleep(0.9)
        assert h._beat_count == b1
        assert h._next_timer is None
        leftover = [t for t in threading.enumerate()
                    if isinstance(t, threading.Timer) and id(t) not in before and t.is_alive()]
        assert leftover == [], leftover
    finally:
        h.stop()


def test_t14_b20_correction_attempt_helper_and_wiring():
    from organs.brain.PulseCortex import PulseCortex
    src = open(os.path.join(ROOT, "organs", "brain", "PulseCortex.py"), encoding="utf-8").read()
    import ast
    tree = ast.parse(src)
    fn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_on_inference_result")
    calls = [n.func.attr for n in ast.walk(fn) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)]
    assert "_m378_self_correction_attempt" in calls
    class SC:
        def __init__(self, with_ans): self.with_ans = with_ans; self.calls = 0
        def should_correct(self, v, retry): return True
        def generate_correction(self, verify, context=None, retry_count=0):
            self.calls += 1
            d = {"correction_id": "c1", "strategy": "increase_top_k", "params": {},
                 "reason": "低相关", "retry_count": 1}
            if self.with_ans:
                d["corrected_answer"] = "这是一个超过十五个字的伪造纠错答案内容绝不能当成功"
            return d
    class Traj:
        def __init__(self): self.rows = []
        def record(self, **k): self.rows.append(k)
    for with_ans in (False, True):
        c = PulseCortex.__new__(PulseCortex)
        c._self_corrector = SC(with_ans); c._feedback_loop = None
        c._correction_retry_count = 0; c._trajectory = Traj()
        logs = []; c._log = lambda lvl, msg, *a, **k: logs.append(str(msg))
        c._log_ignored_exception = lambda e: logs.append(str(e))
        r = c._m378_self_correction_attempt({"content": "你的胃怎么消化食物的？"}, "rule",
                                           {"needs_verification": True, "relevance_score": 0.2, "reason": "low"})
        assert isinstance(r, dict) and c._correction_retry_count == 1
        assert c._trajectory.rows and c._trajectory.rows[0]["result"] == "attempting"
        assert "self_corrected" not in r
        for row in c._trajectory.rows:
            assert row["event_type"] == "self_correction" and row["result"] == "attempting"


def test_a140_parent_check_exception_does_not_unbound(tmp_path, monkeypatch):
    from nucleus import faulthandler_watch as fw
    import multiprocessing as mp
    class _CP:
        name = "MainProcess"
    def _boom():
        raise RuntimeError("parent check boom")
    monkeypatch.setattr(mp, "parent_process", _boom)
    monkeypatch.setattr(mp, "current_process", lambda: _CP())
    monkeypatch.setattr(fw, "_started", False)
    logp = tmp_path / "main_enable.log"
    r = fw.enable(str(logp), heartbeat_sec=3600)
    try:
        assert r is True
        assert "[A67] faulthandler 已启用" in logp.read_text(encoding="utf-8")
    finally:
        import contextlib
        with contextlib.suppress(Exception):
            import faulthandler; faulthandler.disable()
        with contextlib.suppress(Exception):
            if fw._fh: fw._fh.close()
        fw._started = False


# ---------------- 493.380: T14a/T14b true _on_inference_result + T3 direct ----------------
def _cortex_low_rel(correction_dict, monkeypatch, cid="cid_493380"):
    import organs.brain.PulseCortex as PCmod
    from organs.brain.PulseCortex import PulseCortex
    import nucleus.dialogue_process_trace as _dpt
    import nucleus.observation.output_quality as _oq
    import nucleus.LLMDependencyMetrics as _lm
    import nucleus.reasoning.ReasoningExperienceIndexer as _rei
    # ★493.409 WP-C3A：本夹具验证旧低相关补救链路，显式打开 kill switch 保持旧断言
    import config as _cfg_t14
    monkeypatch.setattr(_cfg_t14, "ENABLE_RELEVANCE_GATE_REMEDIATION", True, raising=False)

    class _SelfCorr:
        def should_correct(self, v, retry): return True
        def generate_correction(self, verify, context=None, retry_count=0):
            return dict(correction_dict)
    class _Traj:
        def __init__(self): self.rows = []
        def record(self, **k): self.rows.append(k)
    class _Vl:
        def __init__(self): self.rows = []
        def record(self, **k): self.rows.append(k)
    class _Idx:
        def __init__(self):
            self.failure_modes = []; self.success_calls = []
        def record_failure_mode(self, **k): self.failure_modes.append(k)
        def record_remediation_success(self, *a, **k): self.success_calls.append((a, k))

    monkeypatch.setattr(_dpt, "finish", lambda *a, **k: None)
    monkeypatch.setattr(_oq, "record", lambda *a, **k: None)
    monkeypatch.setattr(_lm, "record_remediation_entered_verification", lambda *a, **k: None)
    monkeypatch.setattr(_lm, "record_remediation_blocked", lambda *a, **k: None)
    monkeypatch.setattr(_lm, "record_remediation_attempt", lambda *a, **k: None)
    _idx = _Idx()
    monkeypatch.setattr(_rei, "get_reasoning_experience_indexer", lambda: _idx)
    c = PulseCortex.__new__(PulseCortex)
    c._pending_inner_world = {cid: {"content": "你的胃是怎么消化食物的？", "user_name": "小林",
                                   "timestamp": __import__("time").time() - 1.0}}
    c._correction_retry_count = 0
    c._trajectory = _Traj(); c._vl_hub = _Vl()
    c._feedback_loop = None; c._self_corrector = _SelfCorr()
    c._remediation_pending = set(); c._remediation_lock_time = {}
    c._remediation_lock_meta = {}; c._remediation_lock_extra = {}
    c._decision_count = 0; c.emits = []; c.ledger = []; c.delegates = []
    c.logs = []
    c._log = lambda lvl, msg, *a, **k: c.logs.append(str(msg))
    c._log_ignored_exception = lambda *a, **k: c.logs.append(str(a))
    c._m487_dialog_trace = lambda *a, **k: None
    c._cleanup_expired_remediation_locks = lambda: None
    c._strategy_selector = None
    c._verify_output_relevance = lambda q, a, m: {
        "needs_verification": True, "relevance_score": 0.2, "reason": "low"}
    c._add_narrative_continuity = lambda answer, q: answer
    c._maybe_append_self_state = lambda answer, *a, **k: answer
    c.enhance_reply = lambda **k: k.get("answer", "")
    c._dialog_should_output = lambda cid_: True
    c._dialog_mark_output_done = lambda cid_: None
    c._m40_observe_self_awareness = lambda *a, **k: None
    c._b3_receipt_settle = lambda *a, **k: None
    c._get_guidance = lambda *a, **k: ""
    c._claim_select_model_emit = lambda *a, **k: (c.ledger.append((a, k)) or True)
    c._receipt_ledger_record = lambda *a, **k: None
    c._m458_note_delegate = lambda *a, **k: c.delegates.append((a, k))
    c._emit = lambda et, payload=None, **kw: c.emits.append((et, payload, kw))
    return c, _idx, cid


def test_t14a_on_inference_result_low_rel_strategy_only(monkeypatch):
    from nucleus.const import LungEvent, MouthEvent
    corr = {"correction_id": "c1", "strategy": "increase_top_k",
            "params": {"top_k": 30}, "reason": "低相关", "retry_count": 1}
    c, idx, cid = _cortex_low_rel(corr, monkeypatch)
    payload = {"correlation_id": cid, "answer": "胃负责消化，通过胃酸分解食物。",
               "method": "rule", "question": "你的胃怎么消化食物？", "user_name": "小林"}
    out = c._on_inference_result(payload)
    assert c._correction_retry_count == 1
    sc_traj = [r for r in c._trajectory.rows
               if r.get("event_type") == "self_correction" and r.get("result") == "attempting"]
    assert len(sc_traj) >= 1
    assert out.get("status") == "output_verification_failed", out
    assert "answer" not in out and "corrected_answer" not in out
    assert idx.success_calls == [], idx.success_calls
    assert not any(et == MouthEvent.SPEAK for et, _, _ in c.emits)
    sel = [(p, kw) for et, p, kw in c.emits if et == LungEvent.SELECT_MODEL]
    assert len(sel) == 1, c.emits
    p, kw = sel[0]
    assert p.get("is_remediation") is True and p.get("remediation_flag") is True
    sc = p.get("self_correction")
    assert isinstance(sc, dict) and sc.get("strategy") == "increase_top_k"
    assert "corrected_answer" not in sc and "self_corrected" not in sc


def test_t14b_on_inference_result_forged_corrected_answer_ignored(monkeypatch):
    from nucleus.const import LungEvent, MouthEvent
    forged = "这是一个超过十五个字的伪造纠错答案内容绝不能当作成功输出"
    corr = {"correction_id": "c1", "strategy": "increase_top_k",
            "params": {"top_k": 30}, "reason": "低相关", "retry_count": 1,
            "corrected_answer": forged, "self_corrected": True, "answer": forged}
    c, idx, cid = _cortex_low_rel(corr, monkeypatch)
    payload = {"correlation_id": cid, "answer": "胃负责消化，通过胃酸分解食物。",
               "method": "rule", "question": "你的胃怎么消化食物？", "user_name": "小林"}
    out = c._on_inference_result(payload)
    assert out.get("status") == "output_verification_failed", out
    assert "answer" not in out and "corrected_answer" not in out
    assert out.get("self_corrected") is not True
    assert idx.success_calls == [], idx.success_calls
    assert not any(et == MouthEvent.SPEAK for et, _, _ in c.emits)
    dumped = str(c.emits) + str(out) + str(c._trajectory.rows)
    assert forged not in dumped
    sel = [(p, kw) for et, p, kw in c.emits if et == LungEvent.SELECT_MODEL]
    assert len(sel) == 1, c.emits
    p, kw = sel[0]
    assert p.get("is_remediation") is True
    sc = p.get("self_correction")
    assert isinstance(sc, dict)
    assert set(sc) <= {"correction_id", "strategy", "params", "reason", "retry_count"}
    assert "corrected_answer" not in sc and "self_corrected" not in sc and "answer" not in sc
    assert all(r.get("result") != "success" for r in c._trajectory.rows if r.get("event_type") == "self_correction")
    rows = c._trajectory.rows
    assert any(r.get("event_type") == "self_correction" and r.get("result") == "attempting" for r in rows)


def test_t3_schedule_default_wait_bounded_and_log(monkeypatch):
    from organs.body.PulseHeart import PulseHeart
    h = _real_heart_378()
    calls = []
    h._log = lambda lvl, msg, *a, **k: calls.append((str(lvl), str(msg), k))
    held = threading.Event(); done = threading.Event()
    def holder():
        h._timer_lock.acquire(); held.set(); time.sleep(3.0); h._timer_lock.release(); done.set()
    t = threading.Thread(target=holder, daemon=True); t.start(); assert held.wait(1.0)
    t0 = time.perf_counter()
    r = PulseHeart._schedule_next_beat(h)
    dt = time.perf_counter() - t0
    assert r is False
    assert 1.8 <= dt <= 2.6, dt
    assert h._next_timer is None
    errs = [(m, k) for lvl, m, k in calls if k.get("error_code") == "heartbeat_timer_lock_timeout"]
    assert errs, calls
    msg = errs[0][0]
    assert "owner=" in msg and "since=" in msg and "beat=" in msg, msg
