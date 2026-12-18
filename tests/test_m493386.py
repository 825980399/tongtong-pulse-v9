# -*- coding: utf-8 -*-
import ast, io, json, logging, os, sys, threading, time
import pytest
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


@pytest.fixture(autouse=True)
def _clear_rh386():
    from nucleus import reply_history as rh
    rh.clear_for_tests()
    yield
    rh.clear_for_tests()


# ---------------- 刀1 A61 ----------------
class _IWRec:
    def __init__(self): self.calls = []
    def _record_conversation(self, *a, **k): self.calls.append((a, k))


def _cortex_min():
    from organs.brain.PulseCortex import PulseCortex
    c = PulseCortex.__new__(PulseCortex)
    c._m345_lock = threading.Lock(); c._m345_dialog_ctx = {}
    c.inner_world = _IWRec()
    c.ignored = []
    c._log_ignored_exception = lambda *a, **k: c.ignored.append(a)
    c._m458_settle_delegate = lambda *a, **k: None
    c._dialog_mark_output_done = lambda *a, **k: None
    return c


def test_a61_three_missing_question_no_record_no_exception():
    from organs.brain.PulseCortex import PulseCortex
    from nucleus.const import MouthEvent
    c = _cortex_min()
    r = PulseCortex.on_pulse(c, {"event_type": MouthEvent.REPLY, "payload": {
        "content": "这是没有 question 上下文的终答正文。", "source": "lung",
        "correlation_id": "dlg:noq", "user_name": "小林"}})
    assert r.get("status") == "output_done_acked"
    assert c.inner_world.calls == []
    assert c.ignored == []
    src = open(os.path.join(ROOT, "organs", "brain", "PulseCortex.py"), encoding="utf-8").read()
    assert "_m383_get_question_385" not in src


def test_a61_fourth_fallback_reply_history_get_question_records():
    from organs.brain.PulseCortex import PulseCortex
    from nucleus.const import MouthEvent
    from nucleus import reply_history as rh
    c = _cortex_min()
    cid = "dlg:fallback4"
    rh.record_final_reply(cid, "小林", "", "终答正文来自 canonical。", "lung",
                          "remote_model_generation", False)
    rh.register_question(cid, "你对技术架构了解多少？", "小林")
    r = PulseCortex.on_pulse(c, {"event_type": MouthEvent.REPLY, "payload": {
        "content": "终答正文来自 canonical。", "source": "lung",
        "correlation_id": cid, "user_name": "小林"}})
    assert r.get("status") == "output_done_acked"
    assert c.ignored == []
    assert len(c.inner_world.calls) == 1
    a, k = c.inner_world.calls[0]
    assert a[0] == "你对技术架构了解多少？" and a[1] == "终答正文来自 canonical。"
    assert k.get("correlation_id") == cid


# ---------------- 刀2 A146 ----------------
def test_a146_fastpath_negatives_and_positives(caplog):
    from nucleus.self_index.fastpath import self_query_fastpath_explain as f
    negs = ["看看肺的代码", "肺的代码写得好不好", "帮我看看肝的代码实现",
            "你能扫描自己全身的代码，那你了解了多少呢？",
            "肺的文件里写了什么功能？", "胃的代码里有哪些逻辑？",
            "PulseLung 文件里负责什么？",
            "那你如果能够彻底了解自己，不是方便你查看自己不足的时候，自己进行优化自己",
            "查看一下日志在哪"]
    with caplog.at_level(logging.INFO):
        for q in negs:
            r = f(q)
            assert r.get("action_id") != "code.need_name", (q, r)
            assert "请给具体类名" not in str(r.get("answer") or ""), (q, r)
            assert r.get("action_id") != "organ.location", (q, r)
    assert any("[493.386][A146][SHADOW]" in rec.getMessage() for rec in caplog.records)
    for q in ("SelfIndexStore 在哪个文件", "SelfIndexStore 的代码路径"):
        r = f(q)
        assert r.get("action_id") == "code.reference" and "nucleus/self_index/store.py" in r.get("answer", ""), (q, r)
    for q in ("这个类的代码路径在哪", "类名是什么？"):
        assert f(q).get("action_id") == "code.need_name", q
    for q, organ in (("肝在哪个文件", "肝"), ("眼睛在哪里", "眼睛"),
                     ("负责消化的器官在哪", "胃"), ("肺的代码路径是什么", "肺")):
        r = f(q)
        assert r.get("action_id") == "organ.location" and r.get("organ") == organ, (q, r)


def test_a146_rollback_switch_restores_old_and_shadow_off(monkeypatch, caplog):
    import config
    from nucleus.self_index.fastpath import self_query_fastpath_explain as f
    monkeypatch.setattr(config, "A146_FASTPATH_NEED_NAME_TIGHTEN", False)
    r = f("看看肺的代码")
    assert r.get("action_id") == "code.need_name"
    monkeypatch.setattr(config, "A146_FASTPATH_NEED_NAME_TIGHTEN", True)
    monkeypatch.setattr(config, "A146_FASTPATH_NEED_NAME_SHADOW", False)
    caplog.clear()
    with caplog.at_level(logging.INFO):
        r2 = f("看看肺的代码")
    assert r2.get("action_id") != "code.need_name"
    assert not any("[493.386][A146][SHADOW]" in rec.getMessage() for rec in caplog.records)


# ---------------- 刀3 用户过滤 ----------------
def test_a146_user_filter_reply_history_and_fastpath_user_name():
    from nucleus import reply_history as rh
    from nucleus.self_index.fastpath import _answer_repeat, self_query_fastpath_explain as f
    rh.record_final_reply("dlg:a", "小林", "小林问", "小林的话", "lung", "remote_model_generation", False)
    rh.record_final_reply("dlg:b", "星轨", "星轨问", "星轨的话", "lung", "remote_model_generation", False)
    assert rh.get_last_final_reply("小林")["text"] == "小林的话"
    assert rh.get_last_final_reply("星轨")["text"] == "星轨的话"
    assert rh.get_last_final_reply("路人甲") is None
    assert rh.get_last_final_reply()["text"] == "星轨的话"
    assert rh.get_last_final_reply(None)["text"] == "星轨的话"
    assert _answer_repeat("路人甲") is None
    assert "星轨的话" in _answer_repeat("星轨")
    assert f("再说一遍你刚才的话", user_name="路人甲").get("action_id") != "repeat"
    r = f("再说一遍你刚才的话", user_name="星轨")
    assert r.get("action_id") == "repeat" and r.get("answer") == "刚才我说的是：「星轨的话」"
    r_any = f("再说一遍你刚才的话")
    assert r_any.get("action_id") == "repeat" and "星轨的话" in r_any.get("answer", "")
    src = open(os.path.join(ROOT, "organs", "brain", "PulseCortex.py"), encoding="utf-8").read()
    assert "self_query_fastpath_explain(content, user_name=user_name)" in src


# ---------------- 刀4 A147 ----------------
def _method_src(rel, name):
    p = os.path.join(ROOT, rel)
    src = open(p, encoding="utf-8").read()
    t = ast.parse(src)
    for n in ast.walk(t):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name:
            return ast.get_source_segment(src, n), n
    raise AssertionError(name)


def test_a147_real_method_bodies_no_indentation_error(monkeypatch):
    import nucleus.self_inspector as SI
    calls = []
    monkeypatch.setattr(SI, "silent_exc", lambda e, **k: calls.append((type(e).__name__, str(e), k)))
    si = SI.SelfInspector.__new__(SI.SelfInspector)
    si._generate_fix_suggestion = lambda *a, **k: "sug"
    for rel, name in (("organs/brain/PulseSubconscious.py", "_on_curiosity_tick"),
                      ("organs/brain/PulseInnerWorld.py", "_handle_search_stage_feedback")):
        body, node = _method_src(rel, name)
        issues = []
        si._check_lock_with_emit(body, rel, "o", name, node.lineno, issues)
        assert not any("IndentationError" in c[0] or "IndentationError" in c[1] for c in calls), calls


def _si():
    import nucleus.self_inspector as SI
    si = SI.SelfInspector.__new__(SI.SelfInspector)
    si._generate_fix_suggestion = lambda *a, **k: "sug"
    return si


def test_a147_synthetic_line_number_and_lock_scope():
    si = _si()
    body = ("def f(self):\n"
            "       # 7空注释行\n"
            "    with self._lock:\n"
            "        self._emit('x', {})\n")
    iss = []
    si._check_lock_with_emit(body, "x.py", "o", "f", 100, iss)
    assert len(iss) == 1 and iss[0]["type"] == "lock_with_emit" and iss[0]["line"] == 103, iss
    body_out = ("def f(self):\n"
                "    with self._lock:\n"
                "        x = 1\n"
                "    self._emit('x', {})\n")
    iss2 = []
    si._check_lock_with_emit(body_out, "x.py", "o", "f", 100, iss2)
    assert iss2 == []
    iss3 = []
    si._check_lock_with_emit("def f(self):\n    pass\n", "x.py", "o", "f", 1, iss3)
    assert iss3 == []


# ---------------- 刀5 A148 ----------------
def test_a148_pytest_import_main_no_prod_faulthandler_and_explicit_ok(tmp_path, monkeypatch):
    prod = os.path.join(ROOT, "logs", "faulthandler.log")
    st0 = os.stat(prod) if os.path.exists(prod) else None
    # 真 import main（pytest 进程内不得启用默认 faulthandler-watch）
    import main  # noqa: F401
    import nucleus.faulthandler_watch as fw
    assert not any(t.name == "faulthandler-hb" and t.is_alive() for t in threading.enumerate())
    st1 = os.stat(prod) if os.path.exists(prod) else None
    if st0 is not None:
        assert st1.st_size == st0.st_size and st1.st_mtime == st0.st_mtime
    # 无参 enable 在 pytest 下直接 False（不建文件/不起线程/不写启用行）
    assert fw.enable() is False
    assert not any(t.name == "faulthandler-hb" and t.is_alive() for t in threading.enumerate())
    st2 = os.stat(prod) if os.path.exists(prod) else None
    if st0 is not None:
        assert st2.st_size == st0.st_size and st2.st_mtime == st0.st_mtime
    # 显式 tmp 路径不受影响
    logp = tmp_path / "fh386.log"
    try:
        assert fw.enable(str(logp), heartbeat_sec=3600) is True
        assert "[A67] faulthandler 已启用" in logp.read_text(encoding="utf-8")
    finally:
        import contextlib
        with contextlib.suppress(Exception):
            import faulthandler as _fh
            _fh.disable()
        fw._started = False
        with contextlib.suppress(Exception):
            if fw._fh:
                fw._fh.close()
        fw._fh = None
