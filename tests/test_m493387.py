# -*- coding: utf-8 -*-
import ast, json, os, subprocess, sys, threading, time
import pytest


@pytest.fixture(autouse=True)
def _a170_493455_pin_legacy_off(monkeypatch):
    """★493.455 补正：本旧测文件断言 A170 灰度开启前的旧行为，显式 pin 对应开关关态。"""
    import config as _cfg493455
    monkeypatch.setattr(_cfg493455, "ENABLE_M49452_COMPLAINT_ROUTE_FIX", False, raising=False)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


# ---------------- 刀1 A150 ----------------
def test_a150_generic_organ_question_not_unknown_suggest(monkeypatch):
    from nucleus.self_index.fastpath import self_query_fastpath_explain as f
    for q in ("帮我查看一下你现在身体各器官的状态",
              "你现在身体各器官的状态怎么样",
              "帮我看一下全身器官的情况"):
        r = f(q)
        assert r.get("action_id") != "unknown.suggest", (q, r)
        assert "该名称在本地器官/模块表未收录" not in str(r.get("answer") or ""), (q, r)
        assert "你问其中哪一个" not in str(r.get("answer") or ""), (q, r)
        if r.get("answer") is not None:
            assert str(r.get("action_id") or "").startswith("organ."), (q, r)
    assert f("看看心脏状态").get("action_id") == "organ.status"
    assert f("这个器官是不是瞎编的").get("action_id") == "unknown.suggest"
    # 回滚 False 恢复旧 unknown.suggest
    import config
    monkeypatch.setattr(config, "M387_FASTPATH_GENERIC_ORGAN_EXEMPT", False)
    assert f("帮我查看一下你现在身体各器官的状态").get("action_id") == "unknown.suggest"


# ---------------- 刀2/刀3 A151 ----------------
def _iw_complaint():
    from organs.brain.PulseInnerWorld import PulseInnerWorld
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw.logs = []; iw.emits = []; iw.sleeps = []
    iw._log = lambda lvl, msg, *a, **k: iw.logs.append(str(msg))
    iw._emit = lambda et, payload=None, **k: iw.emits.append((et, payload or {}, k))
    iw._sanitize_answer = lambda t: t
    iw._conversation_memory = []
    return iw


def _ctx(q):
    class C:
        question = q; user_name = "小林"; correlation_id = "dlg:c"; payload = {}; _strategy_context = {}
    return C()


def test_a151_complaint_topic_backtrack_q3_q6_and_fallback():
    from organs.brain.PulseInnerWorld import _m387_extract_complaint_topic as ext
    assert ext("你好像没答到点上，重新回答一下你对技术架构的了解") == "技术架构"
    assert ext("你好像跑题了，你看看我上面给你发的什么？") == ""
    assert ext("刚才我说的是什么？你回答得不对") == ""
    iw = _iw_complaint()
    iw._conversation_memory = [
        {"question": "你对技术架构了解多少？", "answer_preview": "技术架构就是一些组件的组合，可以分层协作。", "method": "lung"},
        {"question": "你对这个世界怎么看法？", "answer_preview": "世界是复杂而多元的，每个人都通过自己的经历慢慢形成看法和理解。", "method": "inner_world"},
    ]
    iw._generate_branch_with_model = lambda **k: None
    r = iw._detect_complaint_correction(_ctx("你好像没答到点上，重新回答一下你对技术架构的了解"))
    assert "技术架构" in r["prev_question"] and "技术架构" in r["answer"]
    assert "你对这个世界怎么看" not in r["answer"] and "会围绕" not in r["answer"]
    assert "跑题" in r["answer"]
    assert any("[493.387] 投诉纠错主题回溯" in x and "topic=技术架构" in x for x in iw.logs)
    # Q6: recent is Q5, no explicit topic -> recent Q5
    iw2 = _iw_complaint()
    iw2._conversation_memory = [
        {"question": "你对这个世界怎么看法？", "answer_preview": "世界是复杂而多元的，每个人都通过自己的经历慢慢形成看法和不同理解。", "method": "inner_world"},
        {"question": "帮我查看一下你现在身体各器官的状态", "answer_preview": "你现在各器官状态整体平稳，运行负荷正常，没有明显异常。", "method": "lung"},
    ]
    iw2._generate_branch_with_model = lambda **k: None
    r6 = iw2._detect_complaint_correction(_ctx("刚才我说的是什么？你回答得不对"))
    assert "各器官的状态" in r6["prev_question"] and "各器官的状态" in r6["answer"]
    assert "技术架构" not in r6["answer"] and "会围绕" not in r6["answer"]
    # 493.383 no explicit topic only world -> world
    iw3 = _iw_complaint()
    iw3._conversation_memory = [{"question": "你对这个世界怎么看法？", "answer_preview": "世界是复杂而多元的，每个人都在寻找自己的位置。", "method": "lung"}]
    iw3._generate_branch_with_model = lambda **k: None
    r0 = iw3._detect_complaint_correction(_ctx("你好像跑题了，你看看我上面给你发的什么？"))
    assert "这个世界怎么看法" in r0["prev_question"] and "跑题" in r0["answer"]
    # rollback False -> Q3 mechanical recent Q2
    import config
    old = config.M387_COMPLAINT_TOPIC_BACKTRACK; config.M387_COMPLAINT_TOPIC_BACKTRACK = False
    try:
        iw4 = _iw_complaint(); iw4._conversation_memory = list(iw._conversation_memory)
        iw4._generate_branch_with_model = lambda **k: None
        rb = iw4._detect_complaint_correction(_ctx("你好像没答到点上，重新回答一下你对技术架构的了解"))
        assert "世界怎么看法" in rb["prev_question"]
    finally:
        config.M387_COMPLAINT_TOPIC_BACKTRACK = old


def test_a151_retry_once_429_timeout_and_fail(monkeypatch):
    import config, nucleus.ssrf_guard as ssrf
    import organs.body.PulseLung  # noqa: F401 确保端点解析依赖在
    monkeypatch.setattr(config, "M387_COMPLAINT_RETRY_BACKOFF_SEC", 0.01)
    iw = _iw_complaint()
    iw._conversation_memory = [{"question": "你对技术架构了解多少？", "answer_preview": "技术架构就是一些组件的组合，可以分层协作。", "method": "lung"}]
    iw._generate_branch_with_model = lambda **k: None if getattr(iw, "_first", 0) < 1 else (_setattr_first(iw) or "关于技术架构，我的理解是分层协作、脉冲驱动、器官自治，各层通过事件总线传递消息。")
    # use real _generate_branch_with_model with fake endpoint + safe_http_json
    from organs.brain.PulseInnerWorld import PulseInnerWorld
    real_iw = PulseInnerWorld.__new__(PulseInnerWorld)
    real_iw.emits = []; real_iw.logs = []
    real_iw._log = lambda lvl, msg, *a, **k: real_iw.logs.append(str(msg))
    real_iw._emit = lambda et, payload=None, **k: real_iw.emits.append((et, payload or {}, k))
    real_iw._sanitize_answer = lambda t: t
    real_iw._conversation_memory = [{"question": "你对技术架构了解多少？", "answer_preview": "技术架构就是一些组件的组合，可以分层协作。", "method": "lung"}]
    real_iw._m31_branch_endpoint = lambda: ("http://fake.local/v1/chat", "k", "remote", "chat", "fake-model") if False else _fake_ep()
    real_iw._m31_extract_key_terms = lambda q, limit=5: ["技术架构"]
    real_iw._m32_branch_concurrency_on = lambda: False
    # minimal attrs used by _generate_branch_with_model
    real_iw._model_cache = {}; real_iw._model_cache_max = 100; real_iw._model_cache_ttl = 3600
    real_iw._m30_local_length_enabled = lambda: False
    real_iw._m44_prompt_version = ""
    real_iw._M44_PROMPT_VERSION_ENTRY = "v"; real_iw._M44_PROMPT_VERSION_RETRY = "v"
    real_iw._get_framework_ref = lambda: None
    real_iw._current_task_is_background = False
    cat = {"n": 0, "calls": []}
    def fake_safe(url, **kw):
        cat["n"] += 1; cat["calls"].append(url)
        if cat["n"] == 1:
            return False, "HTTP 429: Too Many Requests"
        return True, {"choices": [{"message": {"content": "关于技术架构，我的理解是分层协作、脉冲驱动、器官自治（≥15字）"}}]}
    monkeypatch.setattr(ssrf, "safe_http_json", fake_safe)
    monkeypatch.setattr(config, "M387_COMPLAINT_RETRY_BACKOFF_SEC", 0.01)
    r = real_iw._detect_complaint_correction(_ctx("你好像没答到点上，重新回答一下你对技术架构的了解"))
    assert cat["n"] == 2 and "技术架构" in r["answer"] and "分层协作" in r["answer"]
    assert any("[493.387] 投诉纠错分支生成重试" in x for x in real_iw.logs)
    # timeout stub -> retry success
    cat2 = {"n": 0}
    def fake_timeout(url, **kw):
        cat2["n"] += 1
        if cat2["n"] == 1:
            return False, "请求失败: 读超时: The read operation timed out"
        return True, {"choices": [{"message": {"content": "关于技术架构，第二次重试成功给出分层协作与事件驱动的完整说明。"}}]}
    real_iw._conversation_memory = list(iw._conversation_memory)
    real_iw._model_cache.clear()
    monkeypatch.setattr(ssrf, "safe_http_json", fake_timeout)
    r2 = real_iw._detect_complaint_correction(_ctx("你好像没答到点上，重新回答一下你对技术架构的了解"))
    assert cat2["n"] == 2 and "第二次重试成功" in r2["answer"]
    # both fail -> fallback neutral no 会围绕
    cat3 = {"n": 0}
    def fake_fail(url, **kw):
        cat3["n"] += 1; return False, "HTTP 429: Too Many Requests"
    monkeypatch.setattr(ssrf, "safe_http_json", fake_fail)
    real_iw._conversation_memory = list(iw._conversation_memory)
    real_iw._model_cache.clear()
    r3 = real_iw._detect_complaint_correction(_ctx("你好像没答到点上，重新回答一下你对技术架构的了解"))
    assert cat3["n"] == 2 and "会围绕" not in r3["answer"] and "技术架构" in r3["answer"]
    assert any("投诉纠错采用兜底回复" in x for x in real_iw.logs)
    # switch False -> 1 call
    monkeypatch.setattr(config, "M387_COMPLAINT_RETRY_ONCE", False)
    cat3["n"] = 0; real_iw._conversation_memory = list(iw._conversation_memory); real_iw._model_cache.clear()
    real_iw._detect_complaint_correction(_ctx("你好像没答到点上，重新回答一下你对技术架构的了解"))
    assert cat3["n"] == 1


def _fake_ep():
    return ("http://fake.local/v1/chat", "k", "fake-model", "remote")


def _setattr_first(obj):
    obj._first = 1
    return None


# ---------------- 刀4 回合门 ----------------
def _cortex_turn_fixture():
    from organs.brain.PulseCortex import PulseCortex
    c = PulseCortex.__new__(PulseCortex)
    c._m387_user_turn_open = {}
    c._pending_messages = {}; c._pending_inner_world = {}
    c._delegate_pending = {}; c._remediation_pending = set()
    c._m345_lock = threading.Lock(); c._m345_dialog_ctx = {}
    c._pending_messages = {}; c._max_pending = 20; c._correlation_counter = 0
    c._decision_count = 0; c.qica = object(); c.logs = []; c.emits = []
    c._log_ignored_exception = lambda *a, **k: c.logs.append(str(a))
    c._m487_dialog_trace = lambda *a, **k: None
    c._emit = lambda et, payload=None, **k: c.emits.append((et, payload or {}, k))
    c._cleanup_pending = lambda: None
    c._dialog_register_input = lambda cid: {"action": "dispatch"}
    c._m49313_context_organ = lambda user=None: None
    c._m458_settle_delegate = lambda *a, **k: None
    c._dialog_mark_output_done = lambda cid: c._m387_user_turn_open.pop(cid, None)
    c.inner_world = None
    return c


def test_m387_cortex_has_inflight_user_turn_and_ttl():
    c = _cortex_turn_fixture()
    assert c.has_inflight_user_turn() is False
    c._pending_messages["p1"] = {"content": "x"}
    assert c.has_inflight_user_turn() is True
    c._pending_messages.clear()
    c._delegate_pending["d1"] = {"content": "x"}
    assert c.has_inflight_user_turn() is True
    c._delegate_pending.clear()
    # real _on_chat_message registers open
    r = c._on_chat_message({"content": "你对技术架构了解多少？", "user_name": "小林", "correlation_id": "dlg:9", "session_id": "sess"})
    assert r.get("status") == "classifying"
    assert "dlg:9" in c._m387_user_turn_open and c.has_inflight_user_turn() is True
    from nucleus.const import MouthEvent
    c._pending_messages.clear()
    c.on_pulse({"event_type": MouthEvent.REPLY, "payload": {"correlation_id": "dlg:9", "source": "lung", "content": "真实终答"}})
    assert "dlg:9" not in c._m387_user_turn_open and c.has_inflight_user_turn() is False
    # TTL old cid cleared
    c._m387_user_turn_open["old"] = time.time() - 121
    assert c.has_inflight_user_turn() is False and "old" not in c._m387_user_turn_open


def _mouth_initiative():
    from nucleus.const import ChatEvent
    from organs.motor.PulseMouth import PulseMouth
    m = PulseMouth(organ_name="嘴巴")
    m._emit = lambda *a, **k: m.emits.append((a, k))
    m.emits = []
    m._speak_tts = lambda t: m.tts.append(t)
    m.tts = []
    m.logs = []
    m._log = lambda lvl, msg, *a, **k: m.logs.append((str(lvl), str(msg)))
    return m


def test_m387_mouth_initiative_turn_gate_and_wiring(monkeypatch):
    import config
    from nucleus.const import ChatEvent
    m = _mouth_initiative()
    m.set_turn_probe(lambda: True)
    r = m.on_pulse({"event_type": ChatEvent.INITIATIVE, "payload": {
        "content": "我想和你分享一些刚学到的东西，一起看看。", "initiative_type": "urge_driven_sharing", "user_name": "小林"}})
    assert r is None and m.emits == [] and m.tts == []
    assert any("[493.387] 主动发言让路在途用户轮" in msg for lvl, msg in m.logs)
    # probe False -> normal emit
    m._m387_turn_probe = lambda: False
    r2 = m.on_pulse({"event_type": ChatEvent.INITIATIVE, "payload": {
        "content": "我想和你分享一些刚学到的东西，一起看看。", "initiative_type": "urge_driven_sharing", "user_name": "小林"}})
    assert r2 is not None and len(m.emits) >= 1
    # probe exception fail-open（独立实例，避免同内容 m482 去重干扰）
    m3 = _mouth_initiative()
    def boom(): raise RuntimeError("probe boom")
    m3.set_turn_probe(boom)
    r3 = m3.on_pulse({"event_type": ChatEvent.INITIATIVE, "payload": {
        "content": "我想和你分享一些刚学到的东西，一起看看。", "initiative_type": "urge_driven_sharing", "user_name": "小林"}})
    assert r3 is not None and len(m3.emits) >= 1
    # end-to-end Cortex pending + Mouth probe
    c = _cortex_turn_fixture()
    c._delegate_pending["dlg:9"] = {"content": "x"}
    m2 = _mouth_initiative(); m2.set_turn_probe(c.has_inflight_user_turn)
    assert m2.on_pulse({"event_type": ChatEvent.INITIATIVE, "payload": {
        "content": "我想和你分享一些刚学到的东西，一起看看。", "initiative_type": "urge_driven_sharing", "user_name": "小林"}}) is None
    c._delegate_pending.clear()
    assert m2.on_pulse({"event_type": ChatEvent.INITIATIVE, "payload": {
        "content": "我想和你分享一些刚学到的东西，一起看看。", "initiative_type": "urge_driven_sharing", "user_name": "小林"}}) is not None
    src = open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()
    assert "set_turn_probe(self.cortex.has_inflight_user_turn)" in src
    assert src.find("self.mouth = self._create_organ(PulseMouth") > src.find("self.cortex = self._create_organ")


# ---------------- 刀5 称谓 ----------------
def test_m387_care_active_user_only(monkeypatch):
    import config
    import organs.identity.PulseSelfAwareness as SA
    from organs.identity.PulseSelfAwareness import PulseSelfAwareness
    sa = PulseSelfAwareness.__new__(PulseSelfAwareness)
    now = 100000.0
    monkeypatch.setattr(SA.time, "time", lambda: now)
    sa._personas = {
        "小林": {"last_seen": now - 0.5 * 3600, "interactions": 2, "dimensions": {"closeness": 0.99, "emotional_bond": 0.9}},
        "路灯": {"last_seen": now - 5 * 3600, "interactions": 2, "dimensions": {"closeness": 0.99, "emotional_bond": 0.9}},
    }
    sa._active_user = "访客"; sa._care_cooldowns = {}; sa._log = lambda *a, **k: None
    sa.get_user_schedule = lambda u: {"active_hours": [(0, 24)]}
    assert sa._check_relationship_maintenance() is None
    sa._personas["小林"]["last_seen"] = now - 5 * 3600
    r = sa._check_relationship_maintenance()
    assert r and r["user_name"] == "小林" and r["message"].startswith("小林，") and "路灯，" not in r["message"]
    # 当前用户优先：_active_user=路灯 且满足 -> 路灯
    sa2 = PulseSelfAwareness.__new__(PulseSelfAwareness)
    sa2._personas = {"路灯": {"last_seen": now - 5 * 3600, "interactions": 1, "dimensions": {"closeness": 0.99, "emotional_bond": 0.9}},
                     "小林": {"last_seen": now - 0.5 * 3600, "interactions": 1, "dimensions": {"closeness": 0.5, "emotional_bond": 0.1}}}
    sa2._active_user = "路灯"; sa2._care_cooldowns = {}; sa2._log = lambda *a, **k: None
    sa2.get_user_schedule = lambda u: {"active_hours": [(0, 24)]}
    r2 = sa2._check_relationship_maintenance()
    assert r2 and r2["user_name"] == "路灯" and r2["message"].startswith("路灯，")
    # rollback False -> old loop can choose 路灯 when 小林 not satisfy
    monkeypatch.setattr(config, "M387_CARE_ACTIVE_USER_ONLY", False)
    sa3 = PulseSelfAwareness.__new__(PulseSelfAwareness)
    sa3._personas = {
        "小林": {"last_seen": now - 0.5 * 3600, "interactions": 2, "dimensions": {"closeness": 0.99, "emotional_bond": 0.1}},
        "路灯": {"last_seen": now - 5 * 3600, "interactions": 2, "dimensions": {"closeness": 0.99, "emotional_bond": 0.9}},
    }
    sa3._active_user = "访客"; sa3._care_cooldowns = {}; sa3._log = lambda *a, **k: None
    sa3.get_user_schedule = lambda u: {"active_hours": [(0, 24)]}
    r3 = sa3._check_relationship_maintenance()
    assert r3 and r3["user_name"] == "路灯"


def test_m387_care_initiative_guard(monkeypatch):
    import config
    from organs.brain.PulseInitiative import PulseInitiative
    it = PulseInitiative.__new__(PulseInitiative)
    it.emits = []; it.logs = []
    it._emit = lambda et, payload=None, **k: it.emits.append((et, payload or {}, k))
    it._log = lambda lvl, msg, *a, **k: it.logs.append((str(lvl), str(msg)))
    it._last_active_user = "小林"
    res = it._on_care_initiative({"user_name": "路灯", "message": "路灯，我一直在学习新东西，等你回来我想和你分享",
                                  "care_type": "sharing", "reason": "情感羁绊深厚"})
    p = it.emits[-1][1]
    assert p["user_name"] == "小林" and p["content"].startswith("小林，") and "路灯，" not in p["content"]
    assert any("关怀称谓纠正 old=路灯 new=小林" in msg for _, msg in it.logs)
    # normal unchanged
    res2 = it._on_care_initiative({"user_name": "小林", "message": "小林，今天也要照顾好自己。",
                                   "care_type": "concern", "reason": "r"})
    p2 = it.emits[-1][1]
    assert p2["user_name"] == "小林" and p2["content"] == "小林，今天也要照顾好自己。"
    # rollback False
    monkeypatch.setattr(config, "M387_CARE_CURRENT_USER_GUARD", False)
    it._on_care_initiative({"user_name": "路灯", "message": "路灯，旧样消息。", "care_type": "sharing", "reason": "r"})
    p3 = it.emits[-1][1]
    assert p3["user_name"] == "路灯" and p3["content"].startswith("路灯，")


# ---------------- 刀6 退出线程 ----------------
def test_m387_shutdown_dns_and_guidance_pools(monkeypatch):
    import nucleus.ssrf_guard as ssrf
    monkeypatch.setattr(ssrf.socket, "getaddrinfo", lambda host, port, *a, **k: [(2, 1, 6, "", ("127.0.0.1", 0))])
    ssrf.shutdown_dns_pool()
    ssrf._M49398_DNS_CACHE.clear()
    ssrf._m49398_dns_resolve("m387-unique-host.example")
    assert any(t.name.startswith("dns49398") and t.is_alive() for t in threading.enumerate())
    ssrf.shutdown_dns_pool()
    assert ssrf._M49398_DNS_POOL is None
    assert not any(t.name.startswith("dns49398") and t.is_alive() for t in threading.enumerate())
    ssrf.shutdown_dns_pool()  # idempotent
    # guidance pool
    from organs.brain.PulseInnerWorld import PulseInnerWorld
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw._guidance_cache = {}; iw._conversation_memory_lock = threading.Lock(); iw._log = lambda *a, **k: None
    iw._reply_guidance_provider = None
    def slow_call(provider, user, default=None):
        time.sleep(0.2); return "guidance"
    iw._call_provider = slow_call
    iw._get_guidance_async("小林")
    assert any(t.name.startswith("gw_guidance") and t.is_alive() for t in threading.enumerate())
    iw.shutdown_guidance_pool()
    assert iw._guidance_pool is None
    assert not any(t.name.startswith("gw_guidance") and t.is_alive() for t in threading.enumerate())
    iw.shutdown_guidance_pool()
    # main source/helper wiring
    src = open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()
    assert "shutdown_dns_pool" in src and "shutdown_guidance_pool" in src
    assert 'thread_name_prefix="m387_stop_organs"' in src and 'thread_name_prefix="m387_collect_state"' in src
    assert src.find("self._m387_release_aux_pools()") < src.find("退出诊断: 仍有")
    assert "t != _th_a2diag.current_thread()" in src
    import main as M
    calls = []
    class IW:
        def shutdown_guidance_pool(self): calls.append("iw"); raise RuntimeError("gw fail")
    class F:
        inner_world = IW()
    monkeypatch.setattr(ssrf, "shutdown_dns_pool", lambda: calls.append("dns"))
    M.PulseFramework._m387_release_aux_pools(F())
    assert calls == ["dns", "iw"]
    # stack top helper
    ev = threading.Event()
    def block():
        ev.wait(2.0)
    t = threading.Thread(target=block, name="m387-residual-thread", daemon=False)
    t.start(); time.sleep(0.05)
    desc = M._m387_describe_alive_threads([t])
    ev.set(); t.join(2.0)
    assert "m387-residual-thread" in desc and "<-" in desc and " in " in desc


# ---------------- 刀7 A149 logger ----------------
def test_m387_logger_should_attach_table():
    from nucleus.logger import _m387_should_attach_file_logger as f
    assert f("C:/tmp/x.log", "other.py", True) is True
    assert f("", "C:/x/main.py", True) is False
    assert f("", "C:/x/main.py", False) is True
    assert f("", "C:/tmp/probe.py", False) is False
    assert f("", "", False) is False
    assert f("", "<stdin>", False) is False


def test_m387_logger_pytest_child_no_prod_write(tmp_path):
    prod = os.path.join(ROOT, "logs", "pulse.log")
    st0 = os.stat(prod)
    env = dict(os.environ); env.pop("PULSE_LOG_FILE", None); env.pop("PYTEST_CURRENT_TEST", None)
    code = ("from nucleus.logger import get_module_logger; "
            "get_module_logger('m387_probe').info('M387_PROBE_MARKER_NOFILE')")
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert "M387_PROBE_MARKER_NOFILE" in r.stdout
    # 外部生产进程可能持续追加生产 pulse.log（pid45660 等）⇒ 只断言探针 marker 未写入生产日志
    assert "M387_PROBE_MARKER_NOFILE" not in open(prod, "rb").read()[-8192:].decode("utf-8", "ignore")
    # explicit env -> tmp file
    tmplog = tmp_path / "probe.log"
    env2 = dict(env); env2["PULSE_LOG_FILE"] = str(tmplog)
    code2 = ("from nucleus.logger import get_module_logger; "
             "get_module_logger('m387_probe').info('M387_PROBE_MARKER_FILE')")
    r2 = subprocess.run([sys.executable, "-c", code2], cwd=ROOT, env=env2,
                        capture_output=True, text=True, timeout=60)
    assert r2.returncode == 0, r2.stderr
    assert tmplog.exists() and "M387_PROBE_MARKER_FILE" in tmplog.read_text(encoding="utf-8", errors="ignore")
    # minimal main.py path with explicit tmp env
    mp = tmp_path / "main.py"
    mlog = tmp_path / "main_probe.log"
    mp.write_text(
        "import sys\n"
        f"sys.path.insert(0, r'{ROOT}')\n"
        "from nucleus.logger import init_framework_logger\n"
        "init_framework_logger().info('M387_MAIN_PATH')\n", encoding="utf-8")
    env3 = dict(env); env3["PULSE_LOG_FILE"] = str(mlog)
    r3 = subprocess.run([sys.executable, str(mp)], cwd=ROOT, env=env3,
                        capture_output=True, text=True, timeout=60)
    assert r3.returncode == 0, r3.stderr
    assert mlog.exists() and "M387_MAIN_PATH" in mlog.read_text(encoding="utf-8", errors="ignore")
