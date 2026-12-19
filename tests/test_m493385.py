# -*- coding: utf-8 -*-
import json, os, sys, threading, time
import pytest
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

Q5 = "那你如果能够彻底了解自己，不是方便你查看自己不足的时候，自己进行优化自己"
Q6 = "你刚刚的回复于我问的问题又不对照了"
Q3 = "那你能给我讲一讲你的：基础逻辑层、经验积累层和动态更新层吗？"


@pytest.fixture(autouse=True)
def _clear_reply_history():
    from nucleus import reply_history as rh
    rh.clear_for_tests()
    yield
    rh.clear_for_tests()


class _ExprSpy:
    def __init__(self): self.calls = []
    def enhance(self, **kw):
        self.calls.append(kw)
        return kw.get("answer", "")


def _mouth(tmp_path):
    from organs.motor.PulseMouth import PulseMouth
    from nucleus.mnemosyne.ContextSnapshot import ContextSnapshot
    m = PulseMouth.__new__(PulseMouth)
    m._log = lambda *a, **k: None
    m.emits = []
    m._emit = lambda et, payload=None, **k: m.emits.append((et, payload or {}))
    m._filter_personality = lambda t: t
    m._speak_tts = lambda t: None
    m._reply_count = 0
    m.context_snapshot = ContextSnapshot(str(tmp_path / "ctx"))
    m.expression = _ExprSpy()
    m._warm_closings = ["我一直在你身边。"]
    return m


def _long_answer():
    body = []
    for i in range(24):
        seg = (f"第{i+1}段说明，曈曈正在梳理自己的运行机理与协作方式，"
               f"这里的描述保持完整且不省略任何关键细节，用来说明推理链路的连续性。")
        body.append(seg)
    body[4] = "第五段讲基础逻辑层：它负责把输入转成可检验的推理步骤，包含若干核心模块与边界条件。"
    body[5] = "第六段讲经验积累层：它把每次对话的得失沉淀为可复用的经验与校准记录。"
    body[6] = "第七段讲动态更新层：它根据反馈调整策略参数，使后续回答持续改进。"
    txt = "。".join(body) + "。"
    assert len(txt) >= 1154, len(txt)
    return txt


def test_knife1_lung_long_reply_no_enhance_no_truncate_and_sanitized(tmp_path):
    from nucleus.const import MouthEvent
    m = _mouth(tmp_path)
    txt = _long_answer()
    from nucleus import reply_history as rh
    rh.register_question("dlg:3", Q3, "小林")
    r = m._on_speak({"content": "[综合] " + txt, "source": "lung", "user_name": "小林",
                     "correlation_id": "dlg:3", "reasoning_path": "remote_model_generation"})
    assert r.get("status") == "replied"
    assert m.expression.calls == [], "肺直出不得进表达增强"
    rep = [p for et, p in m.emits if et == MouthEvent.REPLY][0]["content"]
    assert len(rep) >= 1100, len(rep)
    assert "基础逻辑层" in rep and "经验积累层" in rep and "动态更新层" in rep
    assert "它包含几个核心模块：。当你说" not in rep
    assert "[综合]" not in rep
    last = rh.get_last_final_reply("小林")
    assert last and last["text"] == rep and last["method"] == "remote_model_generation"


def test_knife2_fastpath_q5_not_eyes_and_positive_location_preserved():
    from nucleus.self_index.fastpath import self_query_fastpath_explain
    r = self_query_fastpath_explain(Q5)
    assert r.get("action_id") != "organ.location", r
    assert r.get("organ") != "眼睛" and "眼睛" not in str(r.get("answer") or "")
    assert not r.get("answer"), r
    # 复合动词不得误入位置/别名
    for q in ("查看一下日志在哪", "检查肝是否正常", "查询肺部状态", "怎么优化自己",
              "肺的文件里写了什么功能？", "胃的代码里有哪些逻辑？", "PulseLung 文件里负责什么？"):
        rr = self_query_fastpath_explain(q)
        assert rr.get("action_id") != "organ.location", (q, rr)
        assert rr.get("organ") != "眼睛", (q, rr)
    # 正例保留
    for q, organ in (("肝在哪个文件", "肝"), ("眼睛在哪里", "眼睛"), ("负责消化的器官在哪", "胃")):
        rr = self_query_fastpath_explain(q)
        assert rr.get("action_id") == "organ.location" and rr.get("organ") == organ, (q, rr)
    assert self_query_fastpath_explain("肺的代码路径是什么").get("action_id") == "organ.location"


def test_knife2_q6_not_repeat_and_canonical_repeat_exact(tmp_path):
    from nucleus.self_index.fastpath import self_query_fastpath_explain, _answer_repeat
    from nucleus import reply_history as rh
    # 若注册表为空：不得回退猜旧答
    assert _answer_repeat() is None
    q6 = self_query_fastpath_explain(Q6)
    # ★493.387退补：投诉句 now bypass fastpath 返回 None；仍不得为 repeat/复读旧答
    assert q6 is None or (q6.get("action_id") != "repeat" and "刚才我说的是" not in str(q6.get("answer") or ""))
    # 录入 Q5 最终 REPLY（模拟嘴最终发出），显式复读必须精确复述它
    q5_final = "我理解你想让我先看清自己的不足，再有针对性地优化；我会先把需要改进的环节列出来。"
    rh.record_final_reply("dlg:5", "小林", Q5, q5_final, "lung", "remote_model_generation", False)
    rep = self_query_fastpath_explain("再说一遍你刚才的话")
    assert rep.get("action_id") == "repeat"
    assert q5_final in rep.get("answer", "") and rep.get("answer") == f"刚才我说的是：「{q5_final}」"


def test_knife3_context_snapshot_cid_upsert(tmp_path):
    from nucleus.mnemosyne.ContextSnapshot import ContextSnapshot
    cs = ContextSnapshot(str(tmp_path / "ctx"))
    base = {"user_name": "小林", "correlation_id": "dlg:9", "timestamp": time.time(),
            "keywords": [], "confidence": 0.8, "summary": "q"}
    cs.append_conversation_memory(dict(base, question="你对这个世界怎么看法？",
                                       answer_preview="旧的简介答案", method="qica_knowledge"))
    cs.append_conversation_memory(dict(base, question="你对这个世界怎么看法？",
                                       answer_preview="最终实际发出的切题回答", method="inner_world",
                                       timestamp=time.time() + 1))
    # 其他用户不受影响
    cs.append_conversation_memory(dict(base, user_name="星轨", correlation_id="other:1",
                                       question="光合作用是什么？", answer_preview="其他用户记忆",
                                       method="rule"))
    data = json.load(open(cs._conversation_path, encoding="utf-8"))
    mem = [m for m in data["users"]["小林"]["memories"] if m.get("correlation_id") == "dlg:9"]
    assert len(mem) == 1 and mem[0]["answer_preview"] == "最终实际发出的切题回答"
    assert mem[0]["method"] == "inner_world"
    assert len(data["users"]["星轨"]["memories"]) == 1
    # 历史已有同 cid 多条 → 写入后合并为 1 条
    data["users"]["小林"]["memories"].extend([
        {"question": "q", "correlation_id": "dlg:10", "answer_preview": "旧1", "timestamp": 1, "user_name": "小林"},
        {"question": "q", "correlation_id": "dlg:10", "answer_preview": "旧2", "timestamp": 2, "user_name": "小林"},
    ])
    json.dump(data, open(cs._conversation_path, "w", encoding="utf-8"), ensure_ascii=False)
    cs.append_conversation_memory(dict(base, correlation_id="dlg:10", question="q",
                                       answer_preview="最终3", method="lung", timestamp=3))
    data2 = json.load(open(cs._conversation_path, encoding="utf-8"))
    m10 = [m for m in data2["users"]["小林"]["memories"] if m.get("correlation_id") == "dlg:10"]
    assert len(m10) == 1 and m10[0]["answer_preview"] == "最终3"


def _iw_with_snapshot(tmp_path):
    from organs.brain.PulseInnerWorld import PulseInnerWorld
    from nucleus.mnemosyne.ContextSnapshot import ContextSnapshot
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw._log = lambda *a, **k: None
    iw._conversation_memory = []
    iw._conversation_memory_lock = threading.Lock()
    iw._max_conversation_memory = 30
    iw._context_snapshot = ContextSnapshot(str(tmp_path / "ctx"))
    iw._get_current_emotion = lambda: "中性"
    iw._ingest_identity_claims = lambda *a, **k: None
    iw.self_awareness = None
    return iw


def test_knife3_record_conversation_single_cid_and_quality(tmp_path):
    iw = _iw_with_snapshot(tmp_path)
    iw._record_conversation("你对这个世界怎么看法？", "世界值得认真观察。", "小林",
                            "qica_knowledge", 0.9, correlation_id="dlg:9")
    iw._record_conversation("你对这个世界怎么看法？", "世界是复杂而值得认真观察的，每个人都在寻找自己的位置。",
                            "小林", "inner_world", 0.8, correlation_id="dlg:9")
    mem = [m for m in iw._conversation_memory if m.get("correlation_id") == "dlg:9"]
    assert len(mem) == 1 and mem[0]["method"] == "inner_world"
    disk = json.load(open(iw._context_snapshot._conversation_path, encoding="utf-8"))
    dm = [m for m in disk["users"]["小林"]["memories"] if m.get("correlation_id") == "dlg:9"]
    assert len(dm) == 1 and dm[0]["answer_preview"].startswith("世界是复杂")
    # Q5 眼球错答 → 低质量不可召回；正常切题答 → 可召回
    iw._record_conversation(Q5, "眼睛 在代码路径 organs/senses/PulseEyes.py，主要负责 感知层类、非核心器官。",
                            "小林", "cortex", 0.9, correlation_id="dlg:5")
    m5 = [m for m in iw._conversation_memory if m.get("correlation_id") == "dlg:5"][0]
    assert m5["low_quality"] is True and m5["recall_allowed"] is False and m5["success_experience"] is False
    iw._record_conversation("光合作用是什么？", "光合作用是植物利用光能合成有机物并释放氧气的过程。",
                            "小林", "rule", 0.9, correlation_id="dlg:ok")
    ok = [m for m in iw._conversation_memory if m.get("correlation_id") == "dlg:ok"][0]
    assert ok["low_quality"] is False and ok["recall_allowed"] is True


def test_knife3_mouth_final_single_ledger_interim_then_lung(tmp_path):
    from nucleus.const import MouthEvent
    from nucleus import reply_history as rh
    from organs.brain.PulseCortex import PulseCortex
    m = _mouth(tmp_path)
    iw = _iw_with_snapshot(tmp_path)
    rh.register_question("dlg:3", "你对技术架构了解多少？", "小林")
    # 模拟 Cortex 先写 interim 记忆（contemplation/cortex_watchdog）
    iw._record_conversation("你对技术架构了解多少？", "interim 占位旧答", "小林",
                            "cortex_watchdog", 0.5, correlation_id="dlg:3")
    final = "技术架构可以分成感知层、认知层与表达层，各层通过事件总线协作并保留观测日志。"
    m._on_speak({"content": final, "source": "lung", "user_name": "小林",
                 "correlation_id": "dlg:3", "question": "你对技术架构了解多少？",
                 "reasoning_path": "remote_model_generation",
                 "method": "remote_model_generation", "is_inference_output": True})
    rep_payload = [p for et, p in m.emits if et == MouthEvent.REPLY][-1]
    assert rep_payload.get("method") == "remote_model_generation" and rep_payload.get("source") == "lung"
    # Mouth 不直接落盘记忆；终答唯一落账点是 Cortex.on_pulse(REPLY)
    c = PulseCortex.__new__(PulseCortex)
    c._m345_lock = threading.Lock(); c.inner_world = iw
    c._m345_dialog_ctx = {"dlg:3": {"question": "你对技术架构了解多少？", "user_name": "小林", "ts": time.time()}}
    c._m458_settle_delegate = lambda *a, **k: None
    c._dialog_mark_output_done = lambda *a, **k: None
    c._log_ignored_exception = lambda *a, **k: None
    PulseCortex.on_pulse(c, {"event_type": MouthEvent.REPLY, "payload": rep_payload})
    disk = json.load(open(m.context_snapshot._conversation_path, encoding="utf-8"))
    rows = [x for x in disk["users"]["小林"]["memories"] if x.get("correlation_id") == "dlg:3"]
    assert len(rows) == 1 and rows[0]["answer_preview"] == final[:120]
    assert rows[0]["method"] == "remote_model_generation" and rows[0]["source"] == "lung"
    assert rows[0]["low_quality"] is False and rows[0]["recall_allowed"] is True
    # 坏终答 Q5 眼睛经同一 Mouth→Cortex 链落盘 low_quality=True 不可召回
    m._on_speak({"content": "眼睛 在代码路径 organs/senses/PulseEyes.py，主要负责 感知层类、非核心器官。",
                 "source": "cortex", "user_name": "小林", "correlation_id": "dlg:5",
                 "method": "cortex", "question": Q5})
    rep5 = [p for et, p in m.emits if et == MouthEvent.REPLY][-1]
    c._m345_dialog_ctx["dlg:5"] = {"question": Q5, "user_name": "小林", "ts": time.time()}
    PulseCortex.on_pulse(c, {"event_type": MouthEvent.REPLY, "payload": rep5})
    disk2 = json.load(open(m.context_snapshot._conversation_path, encoding="utf-8"))
    r5 = [x for x in disk2["users"]["小林"]["memories"] if x.get("correlation_id") == "dlg:5"][0]
    assert r5["low_quality"] is True and r5["recall_allowed"] is False and r5["success_experience"] is False


def test_knife3_cortex_reply_final_updates_inner_world(tmp_path):
    from organs.brain.PulseCortex import PulseCortex
    from nucleus.const import MouthEvent
    class IW:
        def __init__(self): self.calls = []
        def _record_conversation(self, *a, **k): self.calls.append((a, k))
    c = PulseCortex.__new__(PulseCortex)
    c._m345_lock = threading.Lock()
    c._m345_dialog_ctx = {"dlg:6": {"question": "你对这个世界怎么看法？", "user_name": "小林", "ts": time.time()}}
    c.inner_world = IW()
    c._m458_settle_delegate = lambda *a, **k: None
    c._dialog_mark_output_done = lambda *a, **k: None
    final = "世界是复杂而多元的，每个人都在通过自己的经历形成看法。"
    PulseCortex.on_pulse(c, {"event_type": MouthEvent.REPLY, "payload": {
        "content": final, "source": "lung", "user_name": "小林", "correlation_id": "dlg:6",
        "method": "remote_model_generation"}})
    assert c.inner_world.calls and c.inner_world.calls[-1][0][0] == "你对这个世界怎么看法？"
    assert c.inner_world.calls[-1][0][1] == final
    assert c.inner_world.calls[-1][1].get("correlation_id") == "dlg:6"


# ---------------- 刀4 A133 肝来源门 ----------------
def _liver():
    from organs.body.PulseLiver import PulseLiver
    class Kal:
        def __init__(self): self.nodes = []
        def add_node(self, n): self.nodes.append(n)
    lv = PulseLiver.__new__(PulseLiver)
    lv.organ_name = "肝"; lv.logs = []
    lv._log = lambda lvl, msg, *a, **k: lv.logs.append(str(msg))
    lv.node_pool = object(); lv._kal = Kal()
    lv._m380_digest_seen = lambda *a, **k: False
    return lv


def test_a133_ears_mouth_inner_world_rejected_src():
    for src, content in (("耳朵", Q5), ("嘴巴", "这是一句来自嘴巴的陈述性内容。"),
                         ("内在世界", "内在世界产出的自我理解内容。")):
        lv = _liver()
        lv._on_digest_knowledge({"content": content, "source_organ": src, "trigger_reason": "x"})
        assert lv._kal.nodes == [], (src, lv.logs)
        assert any("[A133_GATE_REJECT]" in x and "canonical=" in x for x in lv.logs), lv.logs
    # 493.383 胃拒联动门仍生效
    lv = _liver()
    lv._on_digest_knowledge({"content": "今天天气不错适合散步。", "source_organ": "嘴巴", "stomach_rejected": True})
    assert lv._kal.nodes == [] and any("[493.383][肝入库联动]" in x for x in lv.logs)


def test_a133_code_learning_quality_gate():
    lv = _liver()
    lv._on_digest_knowledge({"content": "光合作用是一种把光能转化为化学能的过程。",
                             "source_organ": "代码学习", "has_doc": True, "quality_flag": "clean"})
    assert len(lv._kal.nodes) == 1 and str(lv._kal.nodes[0].space_path) == "/自我理解/消化知识"
    for payload in (
        {"content": "功能: (待大模型分析)", "source_organ": "代码学习", "has_doc": True},
        {"content": "功能: Args: (self)", "source_organ": "代码学习", "has_doc": True},
        {"content": "光合作用是一种把光能转化为化学能的过程。", "source_organ": "代码学习", "m292_nodoc": True},
        {"content": "光合作用是一种把光能转化为化学能的过程。", "source_organ": "代码学习", "has_doc": False},
        {"content": "[自我理解·某方法] 尚未完成", "source_organ": "代码学习", "has_doc": False},
    ):
        lv2 = _liver()
        lv2._on_digest_knowledge(payload)
        assert lv2._kal.nodes == [], (payload, lv2.logs)
        assert any("[A133_GATE_REJECT]" in x for x in lv2.logs)


def test_a133_external_rate_limit_and_unknown(monkeypatch):
    import organs.body.PulseLiver as PLmod
    clock = {"t": 1000.0}
    monkeypatch.setattr(PLmod.time, "time", lambda: clock["t"])
    lv = _liver()
    for i in range(4):
        lv._on_digest_knowledge({"content": f"第{i}条来自双腿的外部资料表明某项事实。", "source_organ": "双腿"})
    assert len(lv._kal.nodes) == 4
    assert [str(n.space_path) for n in lv._kal.nodes[:3]] == ["/自我理解/消化知识"] * 3
    assert str(lv._kal.nodes[3].space_path) == "/外部参考/" and lv._kal.nodes[3].source == "llm_unverified"
    # 肺/控制器仅落外部参考
    for i, src in enumerate(("肺", "控制器")):
        lv._on_digest_knowledge({"content": f"来自{src}的外部参考资料说明。", "source_organ": src})
        assert str(lv._kal.nodes[-1].space_path) == "/外部参考/"
        assert lv._kal.nodes[-1].source == "llm_unverified"
    # 未登记来源 → external + unknown 计数
    _lv_unknown = _liver()
    _lv_unknown._on_digest_knowledge({"content": "来自神秘源的一段外部陈述内容。", "source_organ": "神秘源"})
    assert len(_lv_unknown._kal.nodes) == 1 and str(_lv_unknown._kal.nodes[0].space_path) == "/外部参考/"
    assert _lv_unknown._m369_src_counts.get("unknown", 0) == 1
    # 时间推进 301s 后窗口重置
    clock["t"] += 301.0
    lv._on_digest_knowledge({"content": "新的时间窗内双腿来源说明内容。", "source_organ": "双腿"})
    assert str(lv._kal.nodes[-1].space_path) == "/自我理解/消化知识"


def test_a133_rollback_and_shadow(monkeypatch):
    import config
    monkeypatch.setattr(config, "ENABLE_A133_LIVER_SOURCE_GATE", False, raising=False)
    lv = _liver()
    lv._on_digest_knowledge({"content": "耳朵来源在新旧门之间的陈述性内容。", "source_organ": "耳朵"})
    assert len(lv._kal.nodes) == 1 and str(lv._kal.nodes[0].space_path) == "/自我理解/消化知识"
    monkeypatch.setattr(config, "ENABLE_A133_LIVER_SOURCE_GATE", True, raising=False)
    monkeypatch.setattr(config, "A133_LIVER_GATE_SHADOW", True, raising=False)
    lv2 = _liver()
    lv2._on_digest_knowledge({"content": "耳朵来源在影子模式下的陈述性内容。", "source_organ": "耳朵"})
    assert len(lv2._kal.nodes) == 1
    assert any("[A133_GATE_SHADOW]" in x and "would_reject=True" in x for x in lv2.logs)
    assert not any("[A133_GATE_REJECT]" in x for x in lv2.logs)
    assert getattr(lv2, "_a133_would_reject", 0) >= 1

def test_blocker_q5_q6_full_chat_message_chain_and_complaint_prompt(tmp_path, monkeypatch):
    """★493.385 补：真调 Cortex._on_chat_message Q5/Q6 + complaint 上下文 fake LLM 捕获。"""
    import config as _cfg
    monkeypatch.setattr(_cfg, "ENABLE_M4937_SELF_QUERY_SHADOW", False, raising=False)
    monkeypatch.setattr(_cfg, "ENABLE_M493_SELF_QUERY_FASTPATH", True, raising=False)
    from organs.brain.PulseCortex import PulseCortex
    from nucleus.const import MouthEvent, InferenceEvent
    c = PulseCortex.__new__(PulseCortex)
    c._m345_lock = threading.Lock(); c._m345_dialog_ctx = {}
    c._pending_messages = {}; c._max_pending = 20; c._correlation_counter = 0
    c._decision_count = 0; c.qica = object()
    c.logs = []; c.emits = []
    c._log_ignored_exception = lambda *a, **k: c.logs.append(str(a))
    c._m487_dialog_trace = lambda *a, **k: None
    c._emit = lambda et, payload=None, **k: c.emits.append((et, payload or {}, k))
    c._cleanup_pending = lambda: None
    c._dialog_register_input = lambda cid: {"action": "dispatch"}
    c._m49313_context_organ = lambda user=None: None
    # Q5 真调 _on_chat_message：不得快速直出眼睛；应进分类/正常链路
    r5 = c._on_chat_message({"content": Q5, "user_name": "小林",
                             "correlation_id": "dlg:5", "session_id": "sess385"})
    assert r5.get("status") == "classifying", r5
    assert not any(et == MouthEvent.SPEAK and "眼睛" in str(p or {})
                   for et, p, _ in c.emits)
    assert any(et == InferenceEvent.REQUEST or "classify" in str(et).lower() for et, _, _ in c.emits) or r5["status"] == "classifying"
    # Q5 最终 REPLY 经 Mouth→Cortex(REPLY) 唯一落账（canonical + 对话记忆 + _m383_last_turn）
    from nucleus import reply_history as rh
    m5 = _mouth(tmp_path)
    iw = _iw_with_snapshot(tmp_path)
    q5_answer = "我会先梳理自己不足的地方，再按优先级逐项优化，而不是停留在口号上。"
    m5._on_speak({"content": q5_answer, "source": "lung", "user_name": "小林",
                  "correlation_id": "dlg:5", "question": Q5,
                  "method": "remote_model_generation", "reasoning_path": "remote_model_generation"})
    rep5 = [p for et, p in m5.emits if et == MouthEvent.REPLY][-1]
    assert rep5.get("method") == "remote_model_generation" and rep5.get("question") == Q5
    c._m345_dialog_ctx["dlg:5"] = {"question": Q5, "user_name": "小林", "ts": time.time()}
    c.inner_world = iw
    c._log_ignored_exception = lambda *a, **k: None
    c._m458_settle_delegate = lambda *a, **k: None
    c._dialog_mark_output_done = lambda *a, **k: None
    PulseCortex.on_pulse(c, {"event_type": MouthEvent.REPLY, "payload": rep5})
    assert rh.get_final_reply("dlg:5")["text"] == q5_answer
    assert iw._m383_last_turn.get("question") == Q5 and iw._m383_last_turn.get("answer") == q5_answer
    # Q6 真调同一 Cortex._on_chat_message：不得复读 Q4/旧答，应进正常分类/投诉链
    r6 = c._on_chat_message({"content": Q6, "user_name": "小林",
                             "correlation_id": "dlg:6", "session_id": "sess385"})
    assert r6.get("status") == "classifying", r6
    assert not any(et == MouthEvent.SPEAK and ("刚才我说的是" in str(p or {}) or Q4_OLD in str(p or {}))
                   for et, p, _ in c.emits)
    # 投诉链 fake LLM 捕获真实上下文（Q5 问 + Q5 终答 + Q6 投诉）
    captured = {}
    def fake_llm(original_question, branch_name, branch_prompt):
        captured.update(q=original_question, name=branch_name, prompt=branch_prompt)
        return "抱歉，上一条确实没对照你的问题。你问的是如何了解自己不足并优化，我会围绕它重新回答。"
    iw._generate_branch_with_model = fake_llm
    iw._sanitize_answer = lambda t: t
    iw._emit = lambda *a, **k: None
    class _Ctx:
        question = Q6; user_name = "小林"; correlation_id = "dlg:6"
        payload = {}; _strategy_context = {}
    res = iw._detect_complaint_correction(_Ctx())
    assert res and res.get("status") == "complaint_correction"
    assert Q5 in captured["prompt"] and q5_answer in captured["prompt"] and Q6 in captured["prompt"]
    assert "我是曈曈" not in res["answer"]


Q4_OLD = "刚才我说的是：「这是一个触及我核心本质的好问题，我们可以从很多方面来讨论。」"


def test_blocker_cortex_reply_uses_canonical_method_source_single_disk_row(tmp_path):
    """★退补1：Mouth 只发 canonical；Cortex REPLY 是唯一终答落点，真实 method/source 单写单条。"""
    from nucleus.const import MouthEvent
    from organs.brain.PulseCortex import PulseCortex
    m = _mouth(tmp_path)
    iw = _iw_with_snapshot(tmp_path)
    q = "你对技术架构了解多少？"
    final = "技术架构由感知层、认知层和表达层组成，各层通过事件总线协作并保留观测日志。"
    m._on_speak({"content": final, "source": "lung", "user_name": "小林",
                 "correlation_id": "dlg:7", "method": "remote_model_generation",
                 "reasoning_path": "remote_model_generation", "question": q})
    rep = [p for et, p in m.emits if et == MouthEvent.REPLY][-1]
    # Mouth 不直接写对话记忆；此时磁盘尚无 dlg:7
    assert iw._conversation_memory == []
    c = PulseCortex.__new__(PulseCortex)
    c._m345_lock = threading.Lock()
    c._m345_dialog_ctx = {"dlg:7": {"question": q, "user_name": "小林", "ts": time.time()}}
    c._m458_settle_delegate = lambda *a, **k: None
    c._dialog_mark_output_done = lambda *a, **k: None
    c._log_ignored_exception = lambda *a, **k: None
    c.inner_world = iw
    calls = {"append": 0}
    orig_append = iw._context_snapshot.append_conversation_memory
    def spy_append(*a, **k):
        calls["append"] += 1
        return orig_append(*a, **k)
    iw._context_snapshot.append_conversation_memory = spy_append
    PulseCortex.on_pulse(c, {"event_type": MouthEvent.REPLY, "payload": rep})
    assert calls["append"] == 1, "终答落盘必须唯一一次（不得 Mouth+Cortex 双写）"
    disk = json.load(open(m.context_snapshot._conversation_path, encoding="utf-8"))
    rows = [x for x in disk["users"]["小林"]["memories"] if x.get("correlation_id") == "dlg:7"]
    assert len(rows) == 1 and rows[0]["method"] == "remote_model_generation" and rows[0]["source"] == "lung"
    assert rows[0]["answer_preview"] == final[:120]
    memiw = [x for x in iw._conversation_memory if x.get("correlation_id") == "dlg:7"]
    assert len(memiw) == 1 and memiw[0]["method"] == "remote_model_generation" and memiw[0]["source"] == "lung"


def test_blocker_fastpath_short_reply_mouth_then_repeat_end_to_end(tmp_path):
    """★退补3.3：fastpath 位置短答经 Mouth 最终发出后，显式复读逐字等于实际 REPLY。"""
    from nucleus.self_index.fastpath import self_query_fastpath_explain
    from nucleus.const import MouthEvent
    ex = self_query_fastpath_explain("肝在哪个文件")
    assert ex.get("action_id") == "organ.location" and ex.get("answer")
    m = _mouth(tmp_path)
    m._on_speak({"content": ex["answer"], "source": "cortex", "user_name": "小林",
                 "correlation_id": "dlg:fp", "reasoning_path": "self_query_fastpath"})
    rep = [p for et, p in m.emits if et == MouthEvent.REPLY][-1]["content"]
    from nucleus import reply_history as rh
    assert rh.get_final_reply("dlg:fp")["method"] == "self_query_fastpath"
    assert rh.get_final_reply("dlg:fp")["source"] == "cortex"
    rr = self_query_fastpath_explain("再说一遍你刚才的话")
    assert rr.get("action_id") == "repeat"
    assert rr.get("answer") == f"刚才我说的是：「{rep}」"
