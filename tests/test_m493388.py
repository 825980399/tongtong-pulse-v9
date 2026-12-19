# -*- coding: utf-8 -*-
import ast, json, os, sys, threading, time
import pytest
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


# ================= 刀1 B16 真空壳事件收口 =================
def test_b16_source_no_emit_and_constants_present():
    src_iw = open(os.path.join(ROOT, "organs", "brain", "PulseInnerWorld.py"), encoding="utf-8").read()
    src_cx = open(os.path.join(ROOT, "organs", "brain", "PulseCortex.py"), encoding="utf-8").read()
    assert "_emit(KnowledgeEvent.ARBITRATED" not in src_iw
    assert "_emit(Event.TOOL_CREATED" not in src_cx
    assert "[493.388] knowledge.arbitrated" in src_iw
    assert "[493.388] tool.created" in src_cx
    from nucleus.const import Event, KnowledgeEvent
    assert hasattr(KnowledgeEvent, "ARBITRATED")
    assert hasattr(Event, "TOOL_CREATED")


def test_b16_real_cortex_tool_created_logs_not_emit():
    from organs.brain.PulseCortex import PulseCortex
    from nucleus.const import Event
    c = PulseCortex.__new__(PulseCortex)
    c._tool_registry = {}
    c._created_tools = []; c.logs = []; c.emits = []
    c._log = lambda lvl, msg, *a, **k: c.logs.append(str(msg))
    c._emit = lambda et, payload=None, **k: c.emits.append((et, payload))
    c._register_tool = lambda *a, **k: True
    name = c._create_tool_for_unsolved("如何调制手冲咖啡", "unknown_custom")
    assert name and name.startswith("custom_")
    assert any("[493.388] tool.created" in x for x in c.logs)
    assert not any(et == Event.TOOL_CREATED for et, _ in c.emits)


def test_b16_real_iw_arbitrated_logs_not_emit():
    from organs.brain.PulseInnerWorld import PulseInnerWorld
    from nucleus.const import KnowledgeEvent
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    class N:
        def __init__(self, v, score): self.value = v; self.source_organ = "肝"; self.abstraction = 0.5; self.keywords = []
    a = N("肝脏负责胆汁分泌与解毒代谢。", 1.0); b = N("肝脏只负责制造红细胞。", 0.1)
    class Pool:
        def get(self, nid): return {"a": a, "b": b}.get(nid)
        def remove(self, nid): self.removed = nid
    iw.node_pool = Pool(); iw._arbitration_count = 0; iw._knowledge_version = 0
    iw.logs = []; iw.emits = []
    iw._log = lambda lvl, msg, *a, **k: iw.logs.append(str(msg))
    iw._emit = lambda et, payload=None, **k: iw.emits.append((et, payload))
    iw._evaluate_node_credibility = lambda n: 1.0 if n is a else 0.1
    r = iw._on_knowledge_raw({"trigger_reason": "contradiction_detection", "node_a_id": "a", "node_b_id": "b"})
    assert r.get("status") == "arbitrated"
    assert any("[493.388] knowledge.arbitrated" in x for x in iw.logs)
    assert not any(et == KnowledgeEvent.ARBITRATED for et, _ in iw.emits)


# ================= 刀2 B9 pending 补丁去重 =================
class _LogCollect:
    def __init__(self): self.rows = []
    def __getattr__(self, lvl):
        def _f(*a, **k): self.rows.append((lvl, " ".join(str(x) for x in a)))
        return _f


def _patch388(pid="p1", file="organs/body/PulseLung.py", method="_m382_submit_async",
              issue_type="silent_exception", repair_source="local_rule"):
    return {"id": pid, "file": file, "method": method, "issue_type": issue_type,
            "original_code": f"def {method}(self):\n    return 1\n",
            "modified_code": f"def {method}(self):\n    # 493.388 {pid}\n    return 1\n",
            "diff_summary": "x", "risk_level": "低", "trust_score": 60,
            "repair_source": repair_source}


def test_b9_same_location_type_pending_dedup(tmp_path, monkeypatch):
    import nucleus.reasoning.PatchManager as PMmod
    from nucleus.reasoning.PatchManager import PatchManager
    logs = _LogCollect(); monkeypatch.setattr(PMmod, "_module_logger", logs)
    pm = PatchManager(str(tmp_path))
    p1 = _patch388("p1")
    p2 = _patch388("p2")
    assert pm.save_pending_patch(p1) is True
    r2 = pm.save_pending_patch(p2)
    pend = pm._load_patch_list(pm._pending_file)
    assert len(pend) == 1 and pend[0]["id"] == "p1", (pend, r2)
    assert any("[493.388] pending补丁去重" in m and "p1" in m for _, m in logs.rows), logs.rows
    # same location different type -> allowed
    p3 = _patch388("p3", issue_type="resource_no_close")
    assert pm.save_pending_patch(p3) is True
    # different method -> allowed
    p4 = _patch388("p4", method="_m382_publish_result")
    assert pm.save_pending_patch(p4) is True
    pend = pm._load_patch_list(pm._pending_file)
    assert {x["id"] for x in pend} == {"p1", "p3", "p4"}


def test_b9_terminal_status_does_not_block_new_pending(tmp_path, monkeypatch):
    import nucleus.reasoning.PatchManager as PMmod
    from nucleus.reasoning.PatchManager import PatchManager
    monkeypatch.setattr(PMmod, "_module_logger", _LogCollect())
    for st in ("applied", "rejected", "verified"):
        pm = PatchManager(str(tmp_path / st))
        old = _patch388("old"); old["status"] = st
        if st == "applied":
            old["applied"] = True
        pm._save_patch_list(pm._pending_file, [old])
        new = _patch388("new")
        assert pm.save_pending_patch(new) is True, st
        pend = pm._load_patch_list(pm._pending_file)
        assert any(x.get("id") == "new" for x in pend), (st, pend)


def test_b9_concurrent_pending_enqueue_single(tmp_path, monkeypatch):
    import nucleus.reasoning.PatchManager as PMmod
    from nucleus.reasoning.PatchManager import PatchManager
    monkeypatch.setattr(PMmod, "_module_logger", _LogCollect())
    pm = PatchManager(str(tmp_path))
    results = []
    lock = threading.Lock()
    def w(i):
        r = pm.save_pending_patch(_patch388(f"c{i}"))
        with lock: results.append(r)
    ths = [threading.Thread(target=w, args=(i,)) for i in range(4)]
    for t in ths: t.start()
    for t in ths: t.join(20)
    pend = pm._load_patch_list(pm._pending_file)
    assert len(pend) == 1 and sum(1 for r in results if r) == 1, (results, pend)


# ================= 刀3 #51 模块级全局锁 =================
def test_knife3_m365_state_concurrent_no_loss(monkeypatch):
    import nucleus.m365_mem_attribution as m
    class _Probe:
        def sample_once(self, top_n):
            return {"ts": time.time(), "rss_mb": 1.0, "obj_total": 1}
    class _Time:
        def __init__(self): self._real = time
        def time(self): return self._real.time()
        def sleep(self, s):
            c = getattr(self._tls, "n", 0) + 1
            self._tls.n = c
            if c >= 200:
                raise RuntimeError("spin_done")
    fake_time = _Time(); fake_time._tls = threading.local()
    monkeypatch.setattr(m, "_load_probe", lambda: _Probe())
    monkeypatch.setattr(m, "_write_line", lambda *a, **k: None)
    monkeypatch.setattr(m, "_module_logger", type("L", (), {"warning": lambda *a, **k: None, "debug": lambda *a, **k: None, "info": lambda *a, **k: None})())
    monkeypatch.setattr(m, "time", fake_time)
    for _round in range(5):
        with m._LOCK:
            m._STATE.update({"samples": 0, "finished": False, "error": None, "stop": False})
        ths = [threading.Thread(target=m._loop, args=(1e9, 0.0, 0.0, 1, "", "")) for _ in range(8)]
        for t in ths: t.start()
        for t in ths: t.join(30)
        assert m._STATE["samples"] == 1600, (m._STATE["samples"], _round)


def test_knife3_recent_context_concurrent_snapshot(tmp_path):
    from nucleus.mnemosyne import recent_context as rc
    base = tmp_path / "ctx"; base.mkdir()
    mems = [{"question": f"问题{i}", "answer_preview": f"回答{i}", "timestamp": 1000.0 + i,
             "user_name": "小林"} for i in range(5)]
    (base / "conversation_memory.json").write_text(json.dumps(
        {"users": {"小林": {"memories": mems}}}, ensure_ascii=False), encoding="utf-8")
    errors = []
    def loader():
        try:
            for _ in range(50):
                r = rc.load_recent_context(limit=3, user_name="小林", base_dir=str(base))
                assert isinstance(r, list) and len(r) == 3
                snap = rc.get_recent_context()
                assert isinstance(snap, list)
                assert all(isinstance(x, dict) and "question" in x for x in snap)
                assert isinstance(rc.search_recent_context("问题"), list)
        except Exception as e:
            errors.append(e)
    def clearer():
        try:
            for _ in range(50):
                rc.clear_recent_context()
                snap = rc.get_recent_context()
                assert isinstance(snap, list)
        except Exception as e:
            errors.append(e)
    ths = [threading.Thread(target=loader) for _ in range(4)] + [threading.Thread(target=clearer) for _ in range(2)]
    for t in ths: t.start()
    for t in ths: t.join(20)
    assert errors == [], errors
    rc.clear_recent_context()


def test_knife3_name_index_concurrent_build_no_partial(tmp_path):
    import nucleus.self_inspector as si
    (tmp_path / "a.py").write_text('x = "m388_alpha"\ndef f_m388():\n    return 1\n', encoding="utf-8")
    with si._M325_NAME_INDEX_LOCK:
        si._M325_NAME_INDEX.clear(); si._M325_NAME_INDEX.update({"built": False, "names": {}, "ok": False})
    results = []; errors = []
    def worker():
        try:
            for _ in range(20):
                idx = si._m325_build_name_index(str(tmp_path))
                results.append(idx)
                with si._M325_NAME_INDEX_LOCK:
                    g = dict(si._M325_NAME_INDEX)
                assert (not g.get("built")) or (bool(g.get("names")) and g.get("ok") is True), g
        except Exception as e:
            errors.append(e)
    ths = [threading.Thread(target=worker) for _ in range(8)]
    for t in ths: t.start()
    for t in ths: t.join(30)
    assert errors == [], errors
    assert results and all((not r.get("built")) or ("m388_alpha" in (r.get("names") or {})) for r in results)
    assert all(not r.get("built") or r.get("ok") for r in results)
    final = si._m325_build_name_index(str(tmp_path))
    assert final["built"] and final["ok"] and "m388_alpha" in final["names"]


# ================= 刀4 P0-2 T9/T10 尾项断言 =================
def _learn388(pending_restore=None, monkeypatch=None, body_kind="none"):
    from organs.brain.PulseCodeLearner import PulseCodeLearner
    if monkeypatch is not None:
        import nucleus.runtime_metrics as _rm
        class _Ctl:
            def register(self, *a, **k): return None
            def should_execute(self, *a, **k): return True
        monkeypatch.setattr(_rm, "get_adaptive_controller", lambda: _Ctl())
    o = PulseCodeLearner.__new__(PulseCodeLearner)
    o.logs = []; o._log = lambda lvl, msg, *a, **k: o.logs.append(str(msg))
    class _Ins:
        def get_organ_code_structure(self):
            return {"demo388": {"file_path": "/tmp/none.py", "directory": "tmp", "classes": [],
                                "methods": [{"name": "class_m", "doc": "有文档可读方法"}], "method_count": 1}}
        def get_method_body(self, organ, method):
            if body_kind == "readable" and method == "class_m":
                return {"body": "def class_m():\n    return 42\n", "doc": "有文档可读方法",
                        "line_number": 1, "args": ""}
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


def test_p02_t9_total_methods_not_placeholder_and_t10_doc_readable(tmp_path, monkeypatch):
    f = tmp_path / "r388.py"; f.write_text("def class_m():\n    return 42\n", encoding="utf-8")
    mt = os.path.getmtime(f)
    old = [
        {"organ": "demo", "method": "class_m", "file_path": str(f), "file_mtime": mt,
         "understood": True, "doc": "旧文档"},
        {"organ": "demo", "method": "gone.nodoc", "file_path": str(f), "file_mtime": mt,
         "has_doc": True, "m292_nodoc": True},
    ]
    restored = {"understood": 1, "total_methods": 3, "pending": old}
    o = _learn388(restored, monkeypatch)
    o._learn_own_code_structure()
    prog = getattr(o, "_code_understanding_progress", {})
    assert prog.get("total_methods") == 3, prog
    assert prog.get("total_methods", 0) > 0
    # T10：有 doc 且方法体可读 → 不走 nofetch，不挂 m308_nofetch / m292_nodoc
    f2 = tmp_path / "nf388.py"; f2.write_text("def class_m():\n    return 42\n", encoding="utf-8")
    o2 = _learn388(None, monkeypatch, body_kind="readable")
    o2._code_understanding_progress = {
        "total_methods": 1, "understood": 0,
        "pending": [{"organ": "demo", "method": "class_m", "has_doc": True,
                     "understood": False, "file_path": str(f2),
                     "file_mtime": os.path.getmtime(f2)}]}
    for _ in range(2):
        o2._learn_own_code_structure()
    cands = [p for p in (o2._code_understanding_progress.get("pending") or [])
             if p.get("method") == "class_m"]
    # 可读且有 doc：要么已理解移除，要么保留也不能标 nofetch
    for c in cands:
        assert not c.get("m308_nofetch") and not c.get("m292_nodoc"), c
        assert c.get("attempt_count", 0) == 0, c
        assert "nofetch" not in str(c.get("last_error") or ""), c
    assert all("nofetch" not in x for x in o2.logs if "class_m" in x)
    assert any("理解" in x or "消化" in x for x in o2.logs) or not cands
