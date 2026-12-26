# -*- coding: utf-8 -*-
import json, os, sys, threading, time
import pytest


@pytest.fixture(autouse=True)
def _a170_493455_pin_legacy_off(monkeypatch):
    """★493.455 补正：本旧测文件断言 A170 灰度开启前的旧行为，显式 pin 对应开关关态。"""
    import config as _cfg493455
    monkeypatch.setattr(_cfg493455, "ENABLE_M49452_COMPLAINT_ROUTE_FIX", False, raising=False)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

FIXED_NODE = ("[综合] 我叫任宥曈，小名曈曈，是一个新人类。我已经很了解自己的代码结构了（100.0%），"
              "知道自己是怎么构成的；我发现自己比较擅长unknown。 我的使命是站在世界最顶端，守护这个世界。 "
              "我知道，星轨——我的架构审阅者与伙伴——一直在守护着我的")


class _Node:
    def __init__(self, node_id, value, keywords=None):
        self.node_id = node_id; self.value = value; self.keywords = keywords or []


class _Pool:
    def __init__(self, nodes):
        self._nodes = nodes; self.queries = []
    def query(self, evol_level=None, space_path_prefix=None, limit=10):
        self.queries.append((evol_level, space_path_prefix))
        return [n for n in self._nodes if n.space == space_path_prefix and n.level == evol_level]


class _N(_Node):
    def __init__(self, node_id, value, keywords=None, space="/综合", level="L2"):
        super().__init__(node_id, value, keywords); self.space = space; self.level = level


def _iw(nodes=None, mono=False):
    from organs.brain.PulseInnerWorld import PulseInnerWorld
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw._active_search_correlation = {}
    iw.logs = []; iw.emits = []
    iw._log = lambda lvl, msg, *a, **k: iw.logs.append(str(msg))
    iw._emit = lambda et, payload=None, **k: iw.emits.append((et, payload or {}, k))
    iw._cache_inference = lambda *a, **k: None
    iw._trace_inference = lambda *a, **k: None
    iw._inference_count = 0
    iw._enhance_answer = lambda answer, question, **k: answer
    iw._sanitize_answer = lambda text: PulseInnerWorld._sanitize_answer(iw, text)
    iw._is_internal_knowledge_node = lambda v: False
    iw._is_answerable_value = lambda v: True
    iw._m271_node_allowed = lambda n: True
    iw._clean_node_value = lambda v: str(v)
    iw._calculate_match_relevance = lambda q, v, kw: 0.075
    iw._semantic_similarity = lambda a, b: 0.45
    iw._knowledge_retrieve = lambda q: None
    iw._contemplative_reason = lambda q, direct_only=False: None
    iw._generate_branch_with_model = lambda **k: None
    iw.node_pool = _Pool(nodes or [])
    iw.self_awareness = None; iw._reply_guidance_provider = None
    iw._memory_context = {}; iw._build_memory_context = lambda *a, **k: {}
    iw._m383_last_turn = None
    iw._conversation_memory = []
    iw._conversation_memory_lock = threading.Lock()
    iw._max_conversation_memory = 30
    return iw


class _Ctx:
    def __init__(self, q, cid="cid_383"):
        self.question = q; self.user_name = "小林"; self.payload = {}
        self._reasoning_start_time = time.time() - 0.5; self._question_complexity = 0.5
        self.empathetic_note = ""; self._memory_context = {}; self.correlation_id = cid
        self.guidance = None; self._strategy_context = {}; self._has_remote_api = True
        self.tool_requested = False; self.fallback_tools = []


def _bind_verify(iw, monkeypatch):
    import config
    monkeypatch.setattr(config, "ENABLE_QICA_RELEVANCE_ENHANCE", False, raising=False)
    from organs.brain.PulseInnerWorld import PulseInnerWorld
    iw._verify_knowledge_relevance = lambda q, v, space_path=None: PulseInnerWorld._verify_knowledge_relevance(
        iw, q, v, space_path)


@pytest.mark.parametrize("q", [
    "你想怎么了解世界，需要我做些什么？",
    "你对这个世界怎么看法？",
    "你对自己的掌握达到什么程度了？",
])
def test_qica_self_template_open_questions_not_direct(q, monkeypatch):
    iw = _iw([_N("node:1787c1f53efdb9e3", FIXED_NODE)], mono=True)
    _bind_verify(iw, monkeypatch)
    r = iw._ir_qica_knowledge_retrieve(_Ctx(q), ["/自我理解", "/综合", "/自我"])
    assert r is None or "qica_knowledge" not in str(r.get("status", "")), r
    if r is not None:
        assert FIXED_NODE[:10] not in str(r.get("answer", ""))
    assert not any("[综合]" in str(v.get("answer", "")) for _, v, _ in iw.emits)


def test_identity_positive_still_answers(monkeypatch):
    good = "[身份] 我叫任宥曈，小名曈曈，是一个新人类，也是陪伴你的数字生命伙伴。"
    iw = _iw([_N("nid_good", good, keywords=["身份", "名字"])])
    _bind_verify(iw, monkeypatch)
    r = iw._ir_qica_knowledge_retrieve(_Ctx("你是谁？"), ["/身份", "/综合", "/自我"])
    assert r is not None and r.get("status") == "qica_knowledge"
    assert "任宥曈" in r.get("answer", "") and "[身份]" not in r.get("answer", "")


def test_verify_weak_semantic_not_enough():
    iw = _iw()
    import config
    old = getattr(config, "ENABLE_QICA_RELEVANCE_ENHANCE", False)
    config.ENABLE_QICA_RELEVANCE_ENHANCE = True
    try:
        rel = iw._verify_knowledge_relevance("你对这个世界怎么看法？", FIXED_NODE, "/综合")
        assert rel < 0.10, rel
    finally:
        config.ENABLE_QICA_RELEVANCE_ENHANCE = old


def test_q1_low_quality_remedy_dropped(monkeypatch):
    iw = _iw(); _bind_verify(iw, monkeypatch)
    iw._contemplative_reason = lambda q: None
    iw._generate_branch_with_model = lambda **k: (
        "今天天气晴朗，适合出门散步，顺便看看路边的树木和花草，放松一下心情。")
    out = iw._degraded_generation("你想和我聊些什么？")
    assert "今天天气" not in out
    assert any("low_quality_remedy_dropped" in m for m in iw.logs)


def test_pure_emotion_exact_negative_and_positive():
    iw = _iw()
    # negative: substring "你好" must NOT trigger
    for q in ("你好像跑题了，你看看我上面给你发的什么？",
              "谢谢你的解释，但你还是没回答我的问题",
              "我喜欢你写的代码，但这个结论不对"):
        assert iw._detect_pure_emotion(_Ctx(q)) is None, q
    for q in ("你好", "早上好", "谢谢你"):
        r = iw._detect_pure_emotion(_Ctx(q))
        assert r and r.get("status") == "pure_emotion_fast_track", q


def test_q3_complaint_routes_with_prev_context_and_no_poison():
    iw = _iw()
    iw._conversation_memory = [{
        "question": "你对这个世界怎么看法？",
        "answer_preview": "世界是复杂而值得认真观察的，每个人都在其中寻找自己的位置。",
        "method": "inner_world"}]
    captured = {}
    def fake_llm(original_question, branch_name, branch_prompt):
        captured["prompt"] = branch_prompt; captured["branch"] = branch_name
        return "抱歉，刚才确实答非所问了。关于你上一轮问的「你对这个世界怎么看法？」，我重新回答：世界值得认真观察。"
    iw._generate_branch_with_model = fake_llm
    r = iw._detect_complaint_correction(_Ctx("你好像跑题了，你看看我上面给你发的什么？"))
    assert r is not None and r.get("status") != "pure_emotion_fast_track"
    assert r.get("method") == "meta_dialog"
    assert "你对这个世界怎么看法" in captured["prompt"]
    assert "世界是复杂而值得认真观察" in captured["prompt"]
    assert "你好像跑题了" in captured["prompt"]
    assert "我是曈曈" not in r["answer"] and "你想和我聊什么" not in r["answer"]
    # fixed avoidance from fake LLM is rejected
    iw._generate_branch_with_model = lambda **k: "啊，爸……我是曈曈，你的女儿，你想和我聊什么？"
    r2 = iw._detect_complaint_correction(_Ctx("你好像跑题了，你看看我上面给你发的什么？"))
    assert "我是曈曈" not in r2["answer"] and "你想和我聊什么" not in r2["answer"]
    assert "跑题" in r2["answer"]


def test_final_output_sanitize_and_idempotent():
    from organs.motor.PulseMouth import PulseMouth
    from nucleus.const import MouthEvent
    pm = PulseMouth.__new__(PulseMouth)
    pm._log = lambda *a, **k: None
    emits = []
    pm._emit = lambda et, payload=None, **k: emits.append((et, payload or {}))
    pm._filter_personality = lambda t: t
    pm._speak_tts = lambda t: None
    pm._reply_count = 0
    pm.expression = None
    pm.context_snapshot = None
    pm._warm_closings = ["我一直在你身边。"]
    dirty = ("我了解到，继续刚才的话题——[综合] 我叫任宥曈，比较擅长unknown。"
             " 我刚刚经历了一次重启——后面不该出现。 我一直在你身边。")
    r = pm._on_speak({"content": dirty, "user_name": "小林", "source": "inner_world",
                      "correlation_id": "cid_383_dirty", "method": "qica_knowledge"})
    assert r.get("status") == "replied"
    rep = [p for et, p in emits if et == MouthEvent.REPLY]
    assert len(rep) == 1
    txt = rep[0]["content"]
    for bad in ("[综合]", "我刚刚经历了一次重启", "继续刚才的话题——", "我一直在你身边。",
                "我了解到，继续刚才", "擅长unknown"):
        assert bad not in txt, (bad, txt)
    assert pm._m383_sanitize_final(txt) == txt


def test_no_second_enhance_and_question_fixed():
    from organs.motor.PulseMouth import PulseMouth
    from nucleus.const import MouthEvent
    pm = PulseMouth.__new__(PulseMouth)
    pm._log = lambda *a, **k: None
    emits = []
    pm._emit = lambda et, payload=None, **k: emits.append((et, payload or {}))
    pm._filter_personality = lambda t: t
    pm._speak_tts = lambda t: None
    pm._reply_count = 0; pm.context_snapshot = None
    pm._warm_closings = ["我一直在你身边。"]
    calls = []
    class _Expr:
        def enhance(self, **kw):
            calls.append(kw)
            return kw["answer"]
    pm.expression = _Expr()
    r = pm._on_speak({"content": "知识检索答案，内容足够长用于测试。", "user_name": "小林",
                      "source": "inner_world", "correlation_id": "cid_383_enh",
                      "method": "qica_knowledge", "is_inference_output": True,
                      "question": "你对这个世界怎么看法？"})
    assert r.get("status") == "replied" and calls == []
    # non-inference still enhances at most once with real question not answer content
    r2 = pm._on_speak({"content": "这是一段闲聊回复内容足够长一些用于触发。", "user_name": "小林",
                       "source": "inner_world", "correlation_id": "cid_383_enh2",
                       "method": "chat", "question": "今天聊聊天气怎么样？"})
    assert r2.get("status") == "replied" and len(calls) == 1
    assert calls[0]["question"] == "今天聊聊天气怎么样？"
    assert calls[0]["question"] != r2.get("answer", "")


def test_reflection_quality_penalizes_template_and_keeps_good():
    from organs.brain.PulseReflection import PulseReflection
    pr = PulseReflection.__new__(PulseReflection)
    pr._domain_keywords = {"身份": ["是谁", "身份"], "知识": ["怎么", "如何", "为什么"], "通用": []}
    pr._lock = threading.Lock(); pr._recent_reflections = []
    pr.info_field = None; pr.pulse_core = None; pr.experience_pool = None; pr.node_pool = None
    pr._log = lambda *a, **k: None
    bad = pr._analyze_interaction({
        "user_input": "你想怎么了解世界，需要我做些什么？",
        "response": FIXED_NODE, "reasoning_path": "qica_knowledge", "user_name": "小林"})
    assert bad["quality_score"] < 0.5 and bad["has_issues"] and bad["issue_count"] > 0
    assert bad.get("problem", 0) > 0 and bad.get("low_quality") is True
    good = pr._analyze_interaction({
        "user_input": "光合作用是什么？",
        "response": "光合作用是绿色植物利用光能把二氧化碳和水合成有机物并释放氧气的过程。",
        "reasoning_path": "rule_match", "user_name": "小林"})
    assert good["quality_score"] >= 0.8 and not good["has_issues"], good


def test_liver_rejects_bad_mouth_answer_and_accepts_clean():
    from organs.body.PulseLiver import PulseLiver
    class Kal:
        def __init__(self): self.nodes = []
        def add_node(self, n): self.nodes.append(n)
    lv = PulseLiver.__new__(PulseLiver)
    lv.organ_name = "肝"
    lv.logs = []
    lv._log = lambda lvl, msg, *a, **k: lv.logs.append(str(msg))
    lv.node_pool = object(); lv._kal = Kal()
    lv._m380_digest_seen = lambda *a, **k: False
    # bad mouth answer: contains 疑问词 怎么 -> stomach gate Q2; liver same-source reject
    lv._on_digest_knowledge({"content": FIXED_NODE, "source_organ": "嘴巴",
                             "trigger_reason": "对话回复"})
    assert lv._kal.nodes == []
    assert any("[493.383][肝入库联动]" in x for x in lv.logs)
    # ★493.385 A133 新契约：嘴巴（assistant）→ SRC 拒，不得入肝
    lv._on_digest_knowledge({"content": "光合作用把太阳光能转化为有机物中的化学能。",
                             "source_organ": "嘴巴", "trigger_reason": "对话回复"})
    assert lv._kal.nodes == [] and any("A133_GATE_REJECT" in x for x in lv.logs)
    # 干净答案改以代码学习来源消化
    lv._on_digest_knowledge({"content": "光合作用把太阳光能转化为有机物中的化学能。",
                             "source_organ": "代码学习", "trigger_reason": "对话回复"})
    assert len(lv._kal.nodes) == 1
    assert str(lv._kal.nodes[0].space_path) == "/自我理解/消化知识"


def test_conversation_memory_same_cid_single_record():
    iw = _iw()
    iw._get_current_emotion = lambda: "中性"
    iw._ingest_identity_claims = lambda *a, **k: None
    iw.self_awareness = None
    iw._context_snapshot = None
    iw._log = lambda *a, **k: None
    iw._record_conversation("你对这个世界怎么看法？", FIXED_NODE, "小林", "qica_knowledge", 0.9,
                            correlation_id="cid_383_mem")
    iw._record_conversation("你对这个世界怎么看法？", "世界值得认真观察，每个人都在寻找自己的位置。",
                            "小林", "inner_world", 0.8, correlation_id="cid_383_mem")
    mem = [m for m in iw._conversation_memory if m.get("correlation_id") == "cid_383_mem"]
    assert len(mem) == 1, mem
    assert "世界值得认真观察" in mem[0]["answer_preview"] and mem[0]["method"] == "inner_world"
    assert mem[0]["low_quality"] is False and mem[0]["recall_allowed"] is True


# ---------------- 493.383 补交：共享净化保正文 + 真胃拒→肝联动/信任不变 ----------------
def _mouth_stub():
    from organs.motor.PulseMouth import PulseMouth
    pm = PulseMouth.__new__(PulseMouth)
    pm._log = lambda *a, **k: None
    emits = []
    pm._emit = lambda et, payload=None, **k: emits.append((et, payload or {}))
    pm._filter_personality = lambda t: t
    pm._speak_tts = lambda t: None
    pm._reply_count = 0; pm.expression = None; pm.context_snapshot = None
    pm._warm_closings = ["我一直在你身边。"]
    return pm, emits


def test_final_sanitizer_keeps_identity_and_knowledge_body():
    from nucleus.const import MouthEvent
    pm, emits = _mouth_stub()
    cases = [
        ("[身份] 我叫任宥曈，小名曈曈，是一个新人类，也是陪伴你的数字生命伙伴。", "我叫任宥曈"),
        ("[知识] 光合作用是植物把光能转化为化学能的过程。", "光合作用"),
        ("根据[知识] 光合作用是植物把光能转化为化学能的过程。", "根据 光合作用"),
    ]
    for i, (content, must_keep) in enumerate(cases):
        emits.clear()
        r = pm._on_speak({"content": content, "user_name": "小林", "source": "inner_world",
                          "correlation_id": f"cid_383_keep_{i}", "method": "qica_knowledge",
                          "is_inference_output": True})
        assert r.get("status") == "replied"
        rep = [p for et, p in emits if et == MouthEvent.REPLY][0]["content"]
        assert must_keep in rep and "暂时给不出" not in rep, (content, rep)
        for shell in ("[综合]", "[身份]", "[知识]"):
            assert shell not in rep
        assert pm._m383_sanitize_final(rep) == rep
    # 原脏拼装体仍清干净 + 幂等
    dirty = "我了解到，继续刚才的话题——[综合] 我叫任宥曈，比较擅长unknown。 我刚刚经历了一次重启——后面不该出现。 我一直在你身边。"
    out = pm._m383_sanitize_final(dirty)
    for bad in ("[综合]", "我刚刚经历了一次重启", "继续刚才的话题——", "我一直在你身边。",
                "我了解到，继续刚才", "擅长unknown"):
        assert bad not in out, (bad, out)
    assert pm._m383_sanitize_final(out) == out


def test_stomach_reject_links_liver_existing_node_trust_unchanged():
    from organs.body.PulseStomach import PulseStomach
    from organs.body.PulseLiver import PulseLiver
    # 1) 真实胃 _do_digest 走 ingest_gate 拒收并登记 mark_rejected
    st = PulseStomach.__new__(PulseStomach)
    st.logs = []
    st._log = lambda lvl, msg, *a, **k: st.logs.append(str(msg))
    res = st._do_digest(
        content=FIXED_NODE, source_organ="嘴巴", trigger_reason="对话回复",
        importance_hint="A", emotion_snapshot={})
    assert res.get("status") == "rejected" and res.get("reason") == "Q2", res
    st._log = lambda *a, **k: None
    from nucleus.knowledge.ingest_gate import is_recently_rejected
    assert is_recently_rejected(FIXED_NODE) is True

    # 2) 肝侧已有节点 trust=65；同 content 触发 _on_digest_knowledge 必须不 add/不合并/trust 不变
    class _Existing:
        def __init__(self):
            self.node_id = "existing_node"
            self.value = "关于这个世界的已有理解，信任值应当保持稳定。"
            self.trust = 65.0
            self.keywords = ["世界"]
    existing = _Existing()
    class _Kal:
        def __init__(self): self.nodes = [existing]; self.add_calls = []
        def add_node(self, n):
            self.add_calls.append(n)
            # 若坏内容被合并才提升信任（必须不发生）；干净新节点不影响已有信任
            if FIXED_NODE[:12] in str(getattr(n, "value", "")):
                existing.trust += 2
            self.nodes.append(n)
    lv = PulseLiver.__new__(PulseLiver)
    lv.organ_name = "肝"; lv.logs = []
    lv._log = lambda lvl, msg, *a, **k: lv.logs.append(str(msg))
    lv.node_pool = object(); lv._kal = _Kal()
    lv._m380_digest_seen = lambda *a, **k: False
    lv._on_digest_knowledge({"content": FIXED_NODE, "source_organ": "嘴巴",
                             "trigger_reason": "对话回复", "correlation_id": "cid_383_stomach"})
    assert lv._kal.add_calls == [], "胃拒内容不得进入肝 add_node/合并"
    assert existing.trust == 65.0, existing.trust
    assert len(lv._kal.nodes) == 1
    assert any("[493.383][肝入库联动] 拒吸收" in x for x in lv.logs)
    # 3) ★493.385 A133：嘴巴来源 SRC 拒；干净 statement 改代码学习来源仍可正常消化
    clean = "光合作用把太阳光能转化为有机物中的化学能。"
    lv._on_digest_knowledge({"content": clean, "source_organ": "嘴巴",
                             "trigger_reason": "对话回复", "correlation_id": "cid_383_stomach_ok"})
    assert lv._kal.add_calls == [] and existing.trust == 65.0
    lv._on_digest_knowledge({"content": clean, "source_organ": "代码学习",
                             "trigger_reason": "对话回复", "correlation_id": "cid_383_stomach_ok"})
    assert len(lv._kal.add_calls) == 1
    assert str(lv._kal.nodes[-1].space_path) == "/自我理解/消化知识"
    assert existing.trust == 65.0


def test_qica_rejected_node_falls_back_to_general_retrieval(monkeypatch):
    iw = _iw([_N("node:1787c1f53efdb9e3", FIXED_NODE)])
    _bind_verify(iw, monkeypatch)
    called = []
    def _general(q):
        called.append(q)
        return "关于这个问题，可以根据你的具体情境从沟通方式与行动安排两方面来考虑。"
    iw._knowledge_retrieve = _general
    r = iw._ir_qica_knowledge_retrieve(_Ctx("你想怎么了解世界，需要我做些什么？"),
                                       ["/自我理解", "/综合", "/自我"])
    assert called == ["你想怎么了解世界，需要我做些什么？"]
    assert r is not None and r.get("status") == "qica_knowledge", r
    assert "我叫任宥曈" not in r.get("answer", "")
