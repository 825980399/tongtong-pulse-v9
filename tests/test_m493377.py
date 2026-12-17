# -*- coding: utf-8 -*-
import ast, json, logging, os, sys, threading, time
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


# ---------------- 刀1 T1-T6 ----------------
class _FakeHeart:
    def __init__(self):
        from organs.body.PulseHeart import PulseHeart
        self._timer_lock = threading.Lock()
        self._timer_lock_owner = None
        self._timer_lock_since = 0.0
        self._timer_gen = 0
        self._next_timer = None
        self.current_interval = 10.0
        self._beat_count = 0
        self._m396_sched_created = 0
        self._m396_sched_skipped = 0
        self.logs = []
        self._log = lambda lvl, msg, *a, **k: self.logs.append(str(msg))
        self._m49381_purge_in_progress = lambda: None
        self.fired = threading.Event()
    def _m377_fire_timer(self, gen):
        if int(getattr(self, "_timer_gen", 0) or 0) == int(gen):
            self._trigger_heartbeat()
    def _trigger_heartbeat(self):
        self.fired.set()


def test_t1_schedule_does_not_hold_lock_during_start(monkeypatch):
    from organs.body.PulseHeart import PulseHeart
    h = _FakeHeart()
    gate = threading.Event(); started = threading.Event()
    orig_start = threading.Timer.start
    first = [True]
    def fake_start(self_t):
        if first[0]:
            first[0] = False; started.set(); gate.wait(2.0)
            return
        return orig_start(self_t)
    monkeypatch.setattr(threading.Timer, "start", fake_start)
    t1 = threading.Thread(target=lambda: PulseHeart._schedule_next_beat(h)); t1.start()
    assert started.wait(2.0)
    t0 = time.time()
    r2 = PulseHeart._schedule_next_beat(h)
    dt = time.time() - t0
    assert dt <= 2.0 and r2 is True
    gate.set(); t1.join(2.0)
    # 旧线程迟到返回不得破坏新 Timer
    assert h._next_timer is not None and getattr(h._next_timer, "_m377_gen", None) == h._timer_gen
    PulseHeart._cancel_timer(h)


def test_t2_guard_token_after_watchdog_force_reset():
    from organs.body.PulseHeart import PulseHeart
    h = PulseHeart.__new__(PulseHeart)
    h._heartbeat_in_progress = False; h._heartbeat_started_at = 0.0
    h._m374_beat_seq = 0; h._m374_takeover = 0; h._m374_takeover_streak = 0
    h._m374_dump_stall = lambda held: None
    h._m374_guard_lease = lambda: 1.0
    h._log = lambda *a, **k: None
    old_token = h._hb_acquire_guard()
    assert old_token is not None and h._heartbeat_in_progress
    # 模拟看门狗强制复位
    h._heartbeat_in_progress = True; h._heartbeat_started_at = time.time() - 99.0
    h.is_running = True; h.current_interval = 1.0; h._last_beat_time = time.time() - 99.0
    h._beat_count = 5
    h._m396_confirm_rescue = lambda *a, **k: None
    h._schedule_next_beat = lambda *a, **k: False
    r = h.m365_beat_watchdog()
    assert not h._heartbeat_in_progress and h._m374_beat_seq > old_token
    h._hb_release_guard(old_token)
    assert not h._heartbeat_in_progress
    new_token = h._hb_acquire_guard()
    assert new_token != old_token and h._heartbeat_in_progress
    h._hb_release_guard(old_token)
    assert h._heartbeat_in_progress  # 旧令牌不能清新拍守卫
    h._hb_release_guard(new_token)
    assert not h._heartbeat_in_progress


def test_t3_watchdog_lock_timeout_bounded_logs():
    from organs.body.PulseHeart import PulseHeart
    h = PulseHeart.__new__(PulseHeart)
    h._timer_lock = threading.Lock(); h._timer_lock_owner = None; h._timer_lock_since = 0.0
    h._timer_gen = 0; h._next_timer = None; h.current_interval = 1.0; h._beat_count = 1
    h._m49381_purge_in_progress = lambda: None
    logs = []
    h._log = lambda lvl, msg, *a, **k: logs.append(str(msg))
    hold = threading.Event(); done = threading.Event()
    def holder():
        h._timer_lock.acquire(); hold.set(); time.sleep(3.0); h._timer_lock.release(); done.set()
    t = threading.Thread(target=holder, daemon=True); t.start(); assert hold.wait(1.0)
    t0 = time.time()
    r = PulseHeart._schedule_next_beat(h, timeout=0.8)
    dt = time.time() - t0
    assert r is False and dt <= 1.8
    assert any("heartbeat_timer_lock_timeout" in x for x in logs)
    assert "owner" in logs[-1] and "since" in logs[-1]


def test_t4_timer_fire_and_cancel_cleanup():
    from organs.body.PulseHeart import PulseHeart
    h = _FakeHeart(); h.current_interval = 0.5
    assert PulseHeart._schedule_next_beat(h) is True
    assert h.fired.wait(1.5), "新 Timer 未 fire"
    PulseHeart._cancel_timer(h)
    h.fired.clear()
    time.sleep(0.7)
    assert not h.fired.is_set(), "cancel 后仍触发"


def test_t5_dump_all_thread_stacks_and_heart_dump(tmp_path, monkeypatch):
    from nucleus.faulthandler_watch import dump_all_thread_stacks
    ev = threading.Event()
    def _named_worker_377():
        ev.wait(3.0)
    t = threading.Thread(target=_named_worker_377, name="NamedWorker377", daemon=True); t.start()
    f = tmp_path / "dump.txt"
    with open(f, "w", encoding="utf-8") as fh:
        dump_all_thread_stacks(fh)
    txt = f.read_text(encoding="utf-8")
    assert "MainThread" in txt or "Main" in txt
    assert "NamedWorker377" in txt and "threading.py" in txt
    ev.set(); t.join(1.0)
    from organs.body.PulseHeart import PulseHeart
    import organs.body.PulseHeart as PH
    monkeypatch.setattr(PH, "_M374_STALL_DIR", str(tmp_path / "stall"))
    h = PulseHeart.__new__(PulseHeart)
    h._beat_count = 3; h.current_interval = 2.0; h._log = lambda *a, **k: None
    p = PulseHeart._m374_dump_stall(h, 12.3)
    assert p and os.path.getsize(p) > 0
    assert "NamedWorker377" in open(p, encoding="utf-8").read() or "MainThread" in open(p, encoding="utf-8").read()


# ---------------- 刀2 T7-T10 ----------------
_SRC_377 = '''class Demo:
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


def test_t7_self_inspector_nested_async(tmp_path):
    from nucleus.self_inspector import SelfInspector
    fp = tmp_path / "demo377.py"; fp.write_text(_SRC_377, encoding="utf-8")
    insp = SelfInspector()
    methods = insp.parse_methods(str(fp))
    names = {m["name"] for m in methods}
    assert len(methods) == 7, names
    assert names == {"class_m", "module_f", "module_f.outer", "module_f.outer.inner",
                     "async_f", "parse", "parse.visit_FunctionDef"}
    # 真调 get_method_body（patch scan 返回真实 parse 结果）
    insp._scan_all_organs = lambda: {"demo377": {
        "file_path": str(fp), "directory": "tmp", "classes": [], "methods": methods,
        "method_count": len(methods)}}
    for nm in ("class_m", "module_f", "async_f", "module_f.outer.inner", "parse.visit_FunctionDef"):
        d = insp.get_method_body("demo377", nm)
        assert d and d["body"] and d["line_number"] > 0, nm
    assert "return w" in insp.get_method_body("demo377", "module_f.outer.inner")["body"]
    assert "return w" in insp.get_method_body("demo377", "inner")["body"]
    assert "return x + 1" in insp.get_method_body("demo377", "class_m")["body"]


def _learner():
    from organs.brain.PulseCodeLearner import PulseCodeLearner
    o = PulseCodeLearner.__new__(PulseCodeLearner)
    o.logs = []
    o._log = lambda lvl, msg, *a, **k: o.logs.append(str(msg))
    return o


def test_t8_t9_normalize_dedup_restore(tmp_path):
    o = _learner()
    f1 = tmp_path / "f1.py"; f2 = tmp_path / "f2.py"
    f1.write_text("x=1", encoding="utf-8"); f2.write_text("x=2", encoding="utf-8")
    prog = {"pending": [], "total_methods": 0}
    base = {"organ": "Mod", "has_doc": True, "understood": False, "file_mtime": 1.0}
    assert o._enqueue_pending_entry(prog, {**base, "method": "class_m", "file_path": str(f1)}) is True
    assert o._enqueue_pending_entry(prog, {**base, "method": "module_f", "file_path": str(f1)}) is True
    assert o._enqueue_pending_entry(prog, {**base, "method": "outer.inner", "file_path": str(f1)}) is True
    assert o._enqueue_pending_entry(prog, {**base, "method": "class_m", "file_path": str(f1)}) is False
    assert len(prog["pending"]) == 3
    assert all(p["attempt_count"] == 0 and p["last_error"] == "" for p in prog["pending"])
    # 跨文件同 organ+method 歧义拒绝
    assert o._enqueue_pending_entry(prog, {**base, "organ": "Mod", "method": "class_m", "file_path": str(f2)}) is False
    assert getattr(o, "_m377_ambiguous_rejected", 0) >= 1
    assert any("[493.377 P0-2]" in x for x in o.logs)
    # T9 旧格式恢复/规范化：重复 + understood 合并 + 字段补齐
    old = [
        {"organ": "Mod", "method": "class_m", "file_path": str(f1), "understood": True, "doc": "旧文档"},
        {"organ": "Mod", "method": "class_m", "file_path": str(f1), "understood": False},
        {"organ": "Mod", "method": "outer.inner", "file_path": str(f1), "has_doc": False},
    ]
    out = o._m377_normalize_pending_list(old)
    assert len(out) == 2
    cm = [p for p in out if p["method"] == "class_m"][0]
    assert cm["understood"] is True and cm["doc"] == "旧文档"
    assert all("attempt_count" in p and "last_error" in p for p in out)


def test_t10_nofetch_attempt_schema_and_nodoc_filter():
    o = _learner()
    prog = {"pending": [], "total_methods": 0}
    p = {"organ": "Mod", "method": "missing.inner", "file_path": "/tmp/x.py",
         "has_doc": True, "understood": False}
    assert o._enqueue_pending_entry(prog, p) is True
    cur = prog["pending"][0]
    for i in range(1, 4):
        _att, _stop = o._m377_handle_nofetch(cur, "Mod", "missing.inner")
        assert _att == i and cur["last_error"] == "nofetch:method_body_unavailable"
        if _stop:
            cur["m292_nodoc"] = True
    assert cur["attempt_count"] == 3 and cur["m292_nodoc"] is True and cur.get("m308_nofetch") is True
    pending_view = [x for x in prog["pending"] if not x.get("m292_nodoc")]
    assert cur not in pending_view
    assert o._enqueue_pending_entry(prog, {**p, "m292_nodoc": True}) is False


# ---------------- 刀3 T11-T12 ----------------
def test_t11_t12_decode_heuristics_and_quiet(caplog):
    from nucleus.mnemosyne.PulseSnapshot import PulseSnapshot
    dec = PulseSnapshot._decode_parquet_value
    s = '这是中文句子，含"引号"与\\反斜杠'
    assert dec(json.dumps(s, ensure_ascii=False)) == s
    assert dec(json.dumps("A")) == "A"
    assert dec("这是新格式中文值") == "这是新格式中文值"
    assert dec(None) == "" and dec("") == "" and dec(123) == "123"
    bad = ['"未闭合句子', '"abc" trailing', '{"k":1}', '[坏数组', '{坏对象',
           '"x" y', '["a"]', '{"k": "v"}', '[1,2', '{a:1}', '"只有开头',
           '""x', '"a" "b"', '"尾" extra', '"broken', '{"k":1',
           '[null]', '{ }', '[]', '"unc', '"x\\q"']
    with caplog.at_level(logging.DEBUG, logger="pulse"):
        for b in bad:
            assert dec(b) == b
    msg = "\n".join(r.getMessage() for r in caplog.records)
    assert "JSONDecodeError" not in msg
    # _parquet_row_to_dict 真调（假 row）
    from nucleus.mnemosyne.PulseNode import PulseNode
    # fake self 需 _decode 为静态方法
    row = {"node_id": "n_x", "value": bad[0], "keywords": [], "evol_level": "L1",
           "importance": "C", "abstraction": 0.1, "created_at": 1.0, "last_activated": 1.0,
           "activation_count": 1, "space_path": "/", "state": "active", "source_organ": "test",
           "trigger_reason": "t", "version": 1, "checksum": "c", "ephemeral": False,
           "created_at": 1.0}
    out = PulseSnapshot._parquet_row_to_dict(PulseSnapshot.__new__(PulseSnapshot), row)
    assert out["value"] == bad[0]


# ---------------- 刀4 T13/T14 ----------------
def test_t13_t14_corrected_answer_removed_and_contract():
    src = open(os.path.join(ROOT, "organs", "brain", "PulseCortex.py"), encoding="utf-8").read()
    assert "_corrected_answer" not in src
    assert "self_correction_success" not in src or "record_remediation_success" not in src
    tree = ast.parse(src)
    assert not any(isinstance(n, ast.Constant) and n.value == "self_corrected" for n in ast.walk(tree))
    from nucleus.reasoning.SelfCorrector import SelfCorrector
    sc = SelfCorrector()
    r = sc.generate_correction({"reason": "low_relevance", "relevance_score": 0.2},
                               context={"method": "rule", "question": "你的胃怎么消化食物"})
    assert isinstance(r, dict) and "corrected_answer" not in r and "strategy" in r
