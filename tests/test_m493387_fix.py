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

Q2 = "你感觉你作为数字化生命，你还缺什么？"
Q2_A = "作为数字化生命，我最需要的是持续真实的理解与有边界的自由，也希望在不确定性里保持诚实。"
Q5 = "帮我看看肺的代码实现"
Q5_A = "肺的代码实现主要集中在 organs/body/PulseLung.py，负责模型选择与远程/本地推理调用。"
Q3C = "你刚刚回复的答案于我问的问题好像不对照，你分析一下"
Q3C2 = "你又出现问题了，回答于问题不对照，你看看是那个流程出错了"


def _iw():
    from organs.brain.PulseInnerWorld import PulseInnerWorld
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw.logs = []; iw.emits = []
    iw._log = lambda lvl, msg, *a, **k: iw.logs.append(str(msg))
    iw._emit = lambda et, payload=None, **k: iw.emits.append((et, payload or {}, k))
    iw._sanitize_answer = lambda t: t
    iw._conversation_memory = []
    iw._generate_branch_with_model = lambda **k: None
    return iw


def _ctx(q, cid="dlg:c"):
    class C:
        question = q; user_name = "小林"; correlation_id = cid; payload = {}; _strategy_context = {}
    return C()


def test_a154_backtrack_skips_current_complaint_same_cid_and_placeholder():
    iw = _iw()
    iw._conversation_memory = [
        {"question": Q2, "answer_preview": Q2_A, "correlation_id": "dlg:2", "method": "knowledge"},
        {"question": Q3C, "answer_preview": "正在处理上一个问题，请稍候（队列中还有 1 个）。",
         "correlation_id": "dlg:3", "method": "dialog_queue_hint"},
    ]
    r = iw._detect_complaint_correction(_ctx(Q3C, "dlg:3"))
    assert r and r["prev_question"].startswith("你感觉你作为数字化生命"), r
    assert "你刚刚回复的答案于我问的问题好像不对照" not in r["answer"]
    assert "会围绕" not in r["answer"]
    assert any("[493.387] 投诉纠错主题回溯" in x and "prev_q=你感觉你作为数字化" in x for x in iw.logs), iw.logs
    # 同问句无 cid：仍按 question 排除（即使 correlation_id 缺失）
    iw2 = _iw()
    iw2._conversation_memory = [
        {"question": Q2, "answer_preview": Q2_A, "method": "knowledge"},
        {"question": Q3C, "answer_preview": "刚才跑题了，我再想想。", "method": "cortex"},
    ]
    r2 = iw2._detect_complaint_correction(_ctx(Q3C, "dlg:9"))
    assert r2["prev_question"].startswith("你感觉你作为数字化生命"), r2
    # 占位跳过：真实 Q5 在倒数第二，最后是 dialog_queue_hint
    iw3 = _iw()
    iw3._conversation_memory = [
        {"question": Q5, "answer_preview": Q5_A, "correlation_id": "dlg:5", "method": "knowledge"},
        {"question": "你刚刚回复的答案于我问的问题好像不对照，你分析一下",
         "answer_preview": "正在处理上一个问题，请稍候（队列中还有 1 个）。",
         "method": "dialog_queue_hint", "low_quality": True},
    ]
    r3 = iw3._detect_complaint_correction(_ctx("你刚刚回复的答案于我问的问题好像不对照，你分析一下", "dlg:6"))
    assert r3["prev_question"] == Q5, r3
    # 仅占位无真实历史 → prev_q 空、兜底中性不引投诉句
    iw4 = _iw()
    iw4._conversation_memory = [
        {"question": Q3C, "answer_preview": "正在处理上一个问题，请稍候（队列中还有 1 个）。",
         "method": "dialog_queue_hint", "low_quality": True, "correlation_id": "dlg:7"},
    ]
    r4 = iw4._detect_complaint_correction(_ctx(Q3C, "dlg:7"))
    assert r4["prev_question"] == ""
    assert "你问的是" not in r4["answer"] and "你刚刚回复的答案" not in r4["answer"] and "会围绕" not in r4["answer"]
    # 有主题回溯：Q1 技术架构 & Q2 世界，当前投诉占位最后
    iw5 = _iw()
    iw5._conversation_memory = [
        {"question": "你对技术架构了解多少？", "answer_preview": "技术架构可分为感知、认知、表达层，事件总线连接各器官协作。", "method": "knowledge"},
        {"question": "你对这个世界怎么看法？", "answer_preview": "世界复杂多元，每个人都带着自己的经历形成看法与位置。", "method": "inner_world"},
        {"question": "你好像没答到点上，重新回答一下你对技术架构的了解",
         "answer_preview": "正在处理上一个问题，请稍候（队列中还有 1 个）。", "method": "dialog_queue_hint"},
    ]
    r5 = iw5._detect_complaint_correction(_ctx("你好像没答到点上，重新回答一下你对技术架构的了解", "dlg:8"))
    assert "技术架构" in r5["prev_question"] and "世界" not in r5["prev_question"], r5
    # 回滚开关：False 取回当前投诉句自身
    import config
    old = config.M387_COMPLAINT_EXCLUDE_CURRENT_TURN
    config.M387_COMPLAINT_EXCLUDE_CURRENT_TURN = False
    try:
        pq, pa, _ = iw._m387_get_complaint_turn(Q3C, "dlg:3")
        assert pq == Q3C, (pq, pa)
    finally:
        config.M387_COMPLAINT_EXCLUDE_CURRENT_TURN = old


def _mouth():
    from organs.motor.PulseMouth import PulseMouth
    from nucleus.const import MouthEvent, DigestEvent
    m = PulseMouth(organ_name="嘴巴")
    m.emits = []; m.logs = []; m.tts = []
    m._emit = lambda et, payload=None, **k: m.emits.append((et, payload or {}, k))
    m._speak_tts = lambda t: m.tts.append(t)
    m._log = lambda lvl, msg, *a, **k: m.logs.append((str(lvl), str(msg)))
    return m


def test_a155_queue_hint_transient_no_dup_no_digest_then_real_and_dup():
    from nucleus.const import MouthEvent, DigestEvent
    m = _mouth()
    hint = {"content": "正在处理上一个问题，请稍候（队列中还有 1 个）。", "source": "cortex",
            "user_name": "小林", "reasoning_path": "dialog_queue_hint", "correlation_id": "dlg:t1",
            "is_progress": True, "is_queue_hint": True, "confidence": None}
    r = m.on_pulse({"event_type": MouthEvent.SPEAK, "payload": hint})
    assert r and r.get("status") != "suppressed"
    assert not any(k == "suppressed" for _, _, k in m.emits)
    assert "dlg:t1" not in getattr(m, "_m272_answered_cids", {})
    assert any(et == MouthEvent.REPLY for et, _, _ in m.emits)
    assert not any(et == DigestEvent.KNOWLEDGE for et, _, _ in m.emits)
    # 同 cid 真答不被 suppress
    m.emits.clear()
    real = {"content": "这是真正的最终回答：数字化生命持续需要真实理解、清晰边界与可验证的反馈。",
            "source": "cortex", "user_name": "小林", "correlation_id": "dlg:t1", "confidence": 0.9}
    r2 = m.on_pulse({"event_type": MouthEvent.SPEAK, "payload": real})
    assert r2 and r2.get("status") == "replied", r2
    assert any(et == MouthEvent.REPLY for et, _, _ in m.emits)
    assert not any("[272b] 同 cid 真答案去重" in x for _, x in m.logs)
    # 同 cid 第二条真答仍被 272b 去重保护
    m.emits.clear()
    r3 = m.on_pulse({"event_type": MouthEvent.SPEAK, "payload": real})
    assert r3 and r3.get("status") == "suppressed" and r3.get("reason") == "m272_answer_dup"
    # 回滚 False：提示占 cid → 真答被抑制
    import config
    old = config.M387_QUEUE_HINT_TRANSIENT
    config.M387_QUEUE_HINT_TRANSIENT = False
    try:
        m2 = _mouth()
        hint_old = dict(hint); hint_old.pop("is_progress", None); hint_old.pop("is_queue_hint", None)
        m2.on_pulse({"event_type": MouthEvent.SPEAK, "payload": hint_old})
        assert "dlg:t1" in m2._m272_answered_cids
        r4 = m2.on_pulse({"event_type": MouthEvent.SPEAK, "payload": dict(real)})
        assert r4 and r4.get("status") == "suppressed" and r4.get("reason") == "m272_answer_dup"
    finally:
        config.M387_QUEUE_HINT_TRANSIENT = old


def test_a155_cortex_notify_flags_and_reply_not_settle_hint_then_real_record():
    from organs.brain.PulseCortex import PulseCortex
    from nucleus.const import MouthEvent, ChatEvent
    c = PulseCortex.__new__(PulseCortex)
    c.logs = []; c.emits = []
    c._log = lambda lvl, msg, *a, **k: c.logs.append(str(msg))
    c._log_ignored_exception = lambda *a, **k: c.logs.append(str(a))
    c._emit = lambda et, payload=None, **k: c.emits.append((et, payload or {}, k))
    c._dialog_guard_stats = {"hint_sent": 0}
    c._m345_lock = threading.Lock(); c._m345_dialog_ctx = {"dlg:q": {"question": "你对技术架构了解多少？", "user_name": "小林", "ts": time.time()}}
    c._m345_ledgered = {}
    c._m387_user_turn_open = {"dlg:q": time.time()}
    c.mark_calls = []; c.m458 = []
    c._dialog_mark_output_done = lambda cid: c.mark_calls.append(cid)
    c._m458_settle_delegate = lambda *a, **k: c.m458.append(k)
    class IW:
        def __init__(self): self.calls = []
        def _record_conversation(self, *a, **k): self.calls.append((a, k))
    c.inner_world = IW()
    c._dialog_notify_busy("小林", 1, "dlg:q")
    hint_ev = [p for et, p, _ in c.emits if et == MouthEvent.SPEAK][-1]
    assert hint_ev.get("is_progress") is True and hint_ev.get("is_queue_hint") is True
    assert "正在处理上一个问题" in hint_ev["content"]
    # hint ledger 不写、不占账
    c._m345_ledger_dialog(dict(hint_ev), {})
    assert "dlg:q" not in c._m345_ledgered and c.inner_world.calls == []
    # Cortex REPLY 收到提示：不 mark/不 pop/不记 memory
    rh = {"content": hint_ev["content"], "source": "cortex", "correlation_id": "dlg:q",
          "is_progress": True, "is_queue_hint": True, "reasoning_path": "dialog_queue_hint"}
    rr = PulseCortex.on_pulse(c, {"event_type": MouthEvent.REPLY, "payload": rh})
    assert rr.get("status") == "progress_acked"
    assert c.mark_calls == [] and c.inner_world.calls == [] and "dlg:q" in c._m387_user_turn_open
    # 随后真答：正常 mark/pop/记录 1 条且内容为真答
    real = {"content": "这是技术架构问题的真实最终回答，覆盖感知层、认知层与表达层的协作流程。",
            "source": "cortex", "correlation_id": "dlg:q", "is_progress": False, "is_queue_hint": False,
            "method": "qica_knowledge", "confidence": 0.9}
    rr2 = PulseCortex.on_pulse(c, {"event_type": MouthEvent.REPLY, "payload": real})
    assert rr2.get("status") == "output_done_acked"
    assert c.mark_calls == ["dlg:q"] and len(c.inner_world.calls) == 1
    assert c.inner_world.calls[0][0][1] == real["content"] and c.inner_world.calls[0][0][3] == "qica_knowledge"
    assert "dlg:q" not in c._m387_user_turn_open


def test_a155_cortex_real_ledger_records_only_real_not_hint():
    from organs.brain.PulseCortex import PulseCortex
    c = PulseCortex.__new__(PulseCortex)
    c._m345_lock = threading.Lock()
    c._m345_dialog_ctx = {"dlg:q": {"question": "你对技术架构了解多少？", "user_name": "小林", "ts": time.time()}}
    c._m345_ledgered = {}
    class IW:
        def __init__(self): self.calls = []
        def _record_conversation(self, *a, **k): self.calls.append((a, k))
    c.inner_world = IW()
    c._log = lambda *a, **k: None
    c._log_ignored_exception = lambda *a, **k: None
    hint = {"content": "正在处理上一个问题，请稍候（队列中还有 1 个）。", "source": "cortex",
            "correlation_id": "dlg:q", "is_progress": True, "is_queue_hint": True,
            "reasoning_path": "dialog_queue_hint", "confidence": None}
    c._m345_ledger_dialog(hint, {})
    assert c.inner_world.calls == [] and "dlg:q" not in c._m345_ledgered
    real = {"content": "技术架构按感知层、认知层、表达层分层协作，通过事件总线传递脉冲并保留观测日志。",
            "source": "qica_knowledge", "correlation_id": "dlg:q", "confidence": 0.9}
    c._m345_ledger_dialog(real, {})
    assert len(c.inner_world.calls) == 1 and c.inner_world.calls[0][0][1] == real["content"]
    assert c.inner_world.calls[0][0][3] == "qica_knowledge"


def test_a151_fastpath_complaint_bypass_and_rollback():
    from nucleus.self_index.fastpath import self_query_fastpath_explain as f
    for q in (Q3C2, "你答跑题了，重新回答刚才的问题", "你刚才说错了，检查一下哪个流程出错"):
        r = f(q)
        assert r is None, (q, r)
    assert f("你有哪些器官") is not None
    assert f("看看大脑皮层是做什么的").get("action_id") != "unknown.suggest"
    # 回滚 False：旧 fastpath 截走
    import config
    old = config.M387_FASTPATH_COMPLAINT_BYPASS
    config.M387_FASTPATH_COMPLAINT_BYPASS = False
    try:
        r_old = f(Q3C2)
        assert r_old is not None and "这个指代不够明确" in str(r_old.get("answer") or ""), r_old
    finally:
        config.M387_FASTPATH_COMPLAINT_BYPASS = old
    # 真实 detector 路径能进投诉链
    iw = _iw(); iw._conversation_memory = [{"question": Q2, "answer_preview": Q2_A, "method": "knowledge"}]
    r = iw._detect_complaint_correction(_ctx(Q3C2, "dlg:c"))
    assert r and r["status"] == "complaint_correction"
    assert any("[493.387] 投诉纠错主题回溯" in x for x in iw.logs)


def test_parallel_scheduler_bounded_shutdown_log_and_idempotent():
    from nucleus.parallel_scheduler import ParallelScheduler, shutdown_parallel_scheduler
    s = ParallelScheduler(); logs = []
    s._log = lambda lvl, msg, *a, **k: logs.append(str(msg))
    ev = threading.Event(); started = threading.Event()
    def block():
        started.set(); ev.wait(5.0); return 1
    s.get_pool().submit(block)
    assert started.wait(2.0)
    names = [t.name for t in threading.enumerate() if t.name.startswith("cortex_parallel")]
    assert names
    t0 = time.monotonic(); s.shutdown(); dt = time.monotonic() - t0
    assert dt <= 1.5, dt
    assert any("[493.387退补] cortex_parallel shutdown:" in x and "alive_before=" in x for x in logs), logs
    assert "still_alive=[" in logs[-1] and "cortex_parallel_0" in logs[-1], logs[-1]
    ev.set()
    deadline = time.time() + 2.0
    while time.time() < deadline and any(t.name.startswith("cortex_parallel") and t.is_alive() for t in threading.enumerate()):
        time.sleep(0.05)
    assert not any(t.name.startswith("cortex_parallel") and t.is_alive() for t in threading.enumerate())
    shutdown_parallel_scheduler()
    shutdown_parallel_scheduler()
    src = open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()
    assert src.find("shutdown_parallel_scheduler()") < src.find("self.snapshot.save()")
