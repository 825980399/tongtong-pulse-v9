# -*- coding: utf-8 -*-
"""493.468 A193：长期记忆链 + 本地知识召回 + 内部知识 view_mode。"""
from __future__ import annotations

import json
import os
import sys
import threading
import time

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus.const import Event, KnowledgeEvent
from nucleus.mnemosyne.ContextSnapshot import ContextSnapshot
from organs.brain.PulseInnerWorld import PulseInnerWorld
from organs.body.PulseStomach import PulseStomach


class _Node:
    def __init__(self, node_id, value, keywords, evol_level="L3",
                 space_path="/知识/测试", created_at=0.0):
        self.node_id = node_id
        self.value = value
        self.keywords = list(keywords)
        self.evol_level = evol_level
        self.space_path = space_path
        self.created_at = created_at
        self.importance = "B"
        self.trust = 50.0

    def get_value_str(self):
        return self.value


class _FakePool:
    """严格真实签名 query(evol_level, importance, source_organ, space_path_prefix, limit)。"""

    def __init__(self, nodes):
        self.nodes = list(nodes)

    def query(self, evol_level=None, importance=None, source_organ=None,
              space_path_prefix=None, limit=100):
        out = []
        for n in self.nodes:
            if evol_level and getattr(n, "evol_level", None) != evol_level:
                continue
            if importance and getattr(n, "importance", None) != importance:
                continue
            if source_organ and getattr(n, "source_organ", None) != source_organ:
                continue
            if space_path_prefix and not getattr(n, "space_path", "").startswith(space_path_prefix):
                continue
            out.append(n)
            if len(out) >= limit:
                break
        return out

    def get_stats(self):
        return {"total_nodes": len(self.nodes)}

    def get_instincts(self):
        return []


@pytest.fixture(autouse=True)
def _iso_env(monkeypatch):
    """隔离 _build_memory_context 依赖的时间/重启/经验观测，避免读生产数据。"""
    import nucleus.chronos.time_context as _tc
    import nucleus.cognitive.restart_continuity as _rc
    import nucleus.observability.experience_hits as _eh
    monkeypatch.setattr(_tc, "context_time",
                        lambda: {"text": "2026-12-28 12:00:00", "ts": time.time(), "source": "test"})
    monkeypatch.setattr(_rc, "collect_restart_context",
                        lambda: {"total": 0, "state": "fresh"})
    monkeypatch.setattr(_eh, "observe", lambda q: {"hits": [], "n": 0})


def _mk_iw(node_pool=None, snapshot=None):
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw.organ_name = "内在世界"
    iw.node_pool = node_pool
    iw.hormones = None
    iw._search_experience = {}
    iw._insight_board = None
    iw._conversation_memory = []
    iw._conversation_memory_lock = threading.Lock()
    iw._max_conversation_memory = 30
    iw._memory_relevance_threshold = 0.3
    iw._context_snapshot = snapshot
    iw._direct_to_lung_questions = set()
    iw._log = lambda *a, **k: None
    return iw


def _write_snapshot(tmp_path, users):
    data = {"users": {}}
    for uname, mems in users.items():
        data["users"][uname] = {
            "relationship_type": "family",
            "memories": list(mems),
            "total_count": len(mems),
            "last_updated": time.time(),
        }
    (tmp_path / "conversation_memory.json").write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return ContextSnapshot(str(tmp_path))


def _mem(question, answer, keywords, ts, **extra):
    d = {"question": question, "answer_preview": answer, "keywords": list(keywords),
         "timestamp": ts, "method": "knowledge", "confidence": 0.8,
         "user_name": "小林", "summary": question[:40]}
    d.update(extra)
    return d


# ================================================================ A193-1
def test_t01_cold_start_persisted_recall_and_restart(tmp_path):
    old = time.time() - 3600
    snap = _write_snapshot(tmp_path, {
        "小林": [_mem("我喜欢什么颜色", "喜欢蓝色", ["喜欢", "颜色"], old)],
        "小王": [_mem("我喜欢什么颜色", "喜欢绿色", ["喜欢", "颜色"], old)],
    })
    iw = _mk_iw(snapshot=snap)
    res = iw._query_conversation_memory("请问喜欢什么颜色", "小林")
    assert res["has_memory"] is True, res
    assert res["best_match"]["answer_preview"] == "喜欢蓝色", res
    assert all(m.get("user_name") == "小林" for m in res["matched_memories"])

    # 新建实例（模拟重启）：内存空、快照同文件仍可召回
    snap2 = ContextSnapshot(str(tmp_path))
    iw2 = _mk_iw(snapshot=snap2)
    res2 = iw2._query_conversation_memory("请问喜欢什么颜色", "小林")
    assert res2["has_memory"] is True and res2["best_match"]["answer_preview"] == "喜欢蓝色"

    # 内存已有其他用户条目时，回退不覆盖内存
    iw._conversation_memory = [{"user_name": "小王", "question": "别的话题",
                                "keywords": ["别"], "timestamp": old}]
    before = list(iw._conversation_memory)
    res3 = iw._query_conversation_memory("请问喜欢什么颜色", "小林")
    assert res3["has_memory"] is True
    assert iw._conversation_memory == before, "持久化回退不得覆盖内存其他用户条目"


def test_t02_filters_recall_disallowed_low_quality_and_too_close(tmp_path):
    old = time.time() - 3600
    recent = time.time() - 5
    snap = _write_snapshot(tmp_path, {"小林": [
        _mem("我喜欢什么颜色", "禁止召回", ["喜欢", "颜色"], old, recall_allowed=False),
        _mem("我喜欢什么颜色", "低质1", ["喜欢", "颜色"], old, is_low_quality=True),
        _mem("我喜欢什么颜色", "低质2", ["喜欢", "颜色"], old, low_quality=True),
        _mem("我喜欢什么颜色", "低质3", ["喜欢", "颜色"], old, quality="low"),
        _mem("我喜欢什么颜色", "喜欢蓝色", ["喜欢", "颜色"], old),
    ]})
    iw = _mk_iw(snapshot=snap)
    res = iw._query_conversation_memory("请问喜欢什么颜色", "小林")
    assert res["has_memory"] is True
    assert [m["answer_preview"] for m in res["matched_memories"]] == ["喜欢蓝色"], res

    # 30 秒内过近重复不冒充长期记忆（has_memory=False）
    tmp2 = tmp_path / "close"
    tmp2.mkdir()
    snap_close = _write_snapshot(tmp2, {"小林": [
        _mem("我喜欢什么颜色", "刚聊过", ["喜欢", "颜色"], recent),
    ]})
    iw_close = _mk_iw(snapshot=snap_close)
    res_close = iw_close._query_conversation_memory("请问喜欢什么颜色", "小林")
    assert res_close["has_memory"] is False, res_close
    assert res_close["best_match"] and res_close["best_match"]["answer_preview"] == "刚聊过"


def test_t03_snapshot_missing_or_exception_safe(tmp_path):
    iw = _mk_iw(snapshot=None)
    assert iw._query_conversation_memory("请问喜欢什么颜色", "小林")["has_memory"] is False

    class _BoomSnap:
        def query_conversation(self, **kwargs):
            raise RuntimeError("snapshot broken")

    iw2 = _mk_iw(snapshot=_BoomSnap())
    res = iw2._query_conversation_memory("请问喜欢什么颜色", "小林")
    assert res["has_memory"] is False and res["best_match"] is None


def test_t04_build_memory_context_merges_memory_fields_and_keeps_keys(tmp_path):
    old = time.time() - 3600
    snap = _write_snapshot(tmp_path, {"小林": [
        _mem("我喜欢什么颜色", "喜欢蓝色", ["喜欢", "颜色"], old),
    ]})
    nodes = [
        _Node("n_color", "颜色是物体反射光形成的视觉属性，喜欢颜色与偏好有关。",
              ["颜色", "喜欢"], evol_level="L3"),
        _Node("n_other", "量子计算利用量子比特进行并行计算。", ["量子", "计算"], evol_level="L2"),
    ]
    iw = _mk_iw(node_pool=_FakePool(nodes), snapshot=snap)
    mc = iw._build_memory_context(
        "请问喜欢什么颜色", "小林",
        guidance={"composite_closeness": 0.6, "relationship_type": "family"})
    for k in ("user_name", "relationship", "closeness", "emotion", "knowledge_snippets",
              "search_experience", "ctx_time", "ctx_restart", "experience_hits"):
        assert k in mc, f"既有键丢失: {k}"
    assert mc["relationship"] == "家人"
    assert mc["has_memory"] is True, mc
    assert mc["best_match"] and mc["best_match"]["question"] == "我喜欢什么颜色"
    assert 1 <= len(mc["matched_memories"]) <= 5
    assert mc["knowledge_snippets"], mc
    # 下游连续性增强能因 has_memory=True 真正执行
    iw._generate_memory_continuity = lambda memory_context, q: "CONT"
    out = iw._ea_memory_continuity("答案", mc, "请问喜欢什么颜色", "cortex")
    assert out.startswith("CONT\n\n"), out


# ================================================================ A193-2
def test_t05_plan_tools_local_knowledge_real_signature_and_dict_merge(monkeypatch):
    monkeypatch.setattr(config, "REMOTE_API_CONFIG", {"enabled": True, "api_key": "test"}, raising=False)
    nodes = [
        _Node("n1", "量子计算利用量子比特并行处理信息，是前沿计算范式。",
              ["量子计算", "应用"], evol_level="L3"),
        _Node("n2", "量子计算在材料模拟和密码学中有重要应用。",
              ["量子计算", "应用"], evol_level="L2"),
        _Node("n3", "量子计算应用包括优化与搜索。", ["量子计算", "应用"], evol_level="L2"),
        _Node("n4", "def f(): return 1", ["量子计算", "应用"], evol_level="L2"),
        _Node("n5", "量子计算应用包括优化与搜索。", ["量子计算", "应用"], evol_level="L2"),
    ]
    iw = _mk_iw(node_pool=_FakePool(nodes))
    emits = []
    iw._emit = lambda et, payload=None, **k: emits.append((et, dict(payload or {}), k))
    ctx = PulseInnerWorld.InferenceContext(
        "量子计算的应用有哪些", "小林", "cid_a193_2", {"strategy_context": {}})
    ctx._question_complexity = 0.8
    ctx._memory_context = {"ctx_time": "NOW", "has_memory": True, "best_match": {"q": "旧"},
                           "knowledge_snippets": []}
    r = iw._ir_plan_tools(ctx)
    assert r["status"] == "direct_to_lung", r
    res_events = [p for et, p, _ in emits if str(et).endswith("result") or et == "inference.result"]
    assert res_events, emits
    mc = res_events[-1]["memory_context"]
    assert isinstance(mc, dict), mc
    assert mc["ctx_time"] == "NOW" and mc["has_memory"] is True and mc["best_match"] == {"q": "旧"}
    snips = mc["knowledge_snippets"]
    assert 1 <= len(snips) <= 3, snips
    assert any("量子计算" in s for s in snips)
    assert not any("def f" in s for s in snips), "代码型 value 不得进上下文"
    assert len(snips) == len(set(snips)), "本地知识须去重"


def test_t06_plan_tools_background_reuses_context_no_double_build(monkeypatch):
    monkeypatch.setattr(config, "REMOTE_API_CONFIG", {"enabled": True, "api_key": "test"}, raising=False)
    nodes = [_Node("n1", "量子计算利用量子比特并行处理信息，是前沿计算范式。",
                   ["量子计算", "应用"], evol_level="L3")]
    iw = _mk_iw(node_pool=_FakePool(nodes))
    calls = []
    orig_build = iw._build_memory_context

    def _counting_build(q, u, g=None):
        calls.append((q, u))
        return orig_build(q, u, g)

    iw._build_memory_context = _counting_build
    emits = []
    iw._emit = lambda et, payload=None, **k: emits.append((et, dict(payload or {}), k))
    ctx = PulseInnerWorld.InferenceContext(
        "量子计算的应用有哪些", "小林", "", {"strategy_context": {}})
    ctx._question_complexity = 0.8
    ctx._memory_context = None
    r = iw._ir_plan_tools(ctx)
    assert r["status"] == "background_learning", r
    assert len(calls) == 1, calls
    bg = [p for et, p, _ in emits if et == Event.LUNGS_SELECT_MODEL]
    assert bg and isinstance(bg[-1]["memory_context"], dict)
    assert any("量子计算" in s for s in bg[-1]["memory_context"]["knowledge_snippets"])


# ================================================================ A193-3
def test_t07_deterministic_rank_dedup_and_ensure_single_build():
    n_a = _Node("n_a", "A内容颜色说明", ["颜色"], evol_level="L3", created_at=1.0)
    n_b = _Node("n_b", "B内容颜色说明", ["颜色"], evol_level="L3", created_at=1.0)
    n_hi = _Node("n_hi", "高相关内容喜欢颜色", ["颜色", "喜欢"], evol_level="L3", created_at=1.0)
    n_dup_id = _Node("n_a", "重复ID节点", ["颜色"], evol_level="L3", created_at=1.0)
    n_dup_text = _Node("n_dup_text", "A内容颜色说明", ["颜色"], evol_level="L3", created_at=1.0)
    iw1 = _mk_iw(node_pool=_FakePool([n_b, n_a, n_dup_id, n_dup_text, n_hi]))
    iw2 = _mk_iw(node_pool=_FakePool([n_hi, n_dup_text, n_dup_id, n_a, n_b]))
    r1 = iw1._m49468_ranked_knowledge_nodes("请问喜欢什么颜色")
    r2 = iw2._m49468_ranked_knowledge_nodes("请问喜欢什么颜色")
    assert [x[2] for x in r1] == [x[2] for x in r2], (r1, r2)
    assert r1[0][2].startswith("高相关"), r1
    ids = [getattr(x[0], "node_id", "") for x in r1]
    previews = [x[2] for x in r1]
    assert len(ids) == len(set(ids)) and len(previews) == len(set(previews))
    # 同分 tie-break 按 node_id 稳定
    assert [getattr(x[0], "node_id", "") for x in r1] == ["n_hi", "n_a", "n_b"]

    # 同轮复用：同一 ctx 连调两次构建计数=1，新 ctx 重建
    iw = _mk_iw()
    build_calls = []
    iw._build_memory_context = lambda q, u, g=None: (build_calls.append((q, u)),
                                                       {"question": q, "has_memory": False})[1]

    class _Ctx:
        def __init__(self, q):
            self.question = q
            self.user_name = "小林"
            self.guidance = None
            self._memory_context = None

    c1 = _Ctx("问题一")
    assert iw._ensure_memory_context(c1) is iw._ensure_memory_context(c1)
    assert len(build_calls) == 1
    c2 = _Ctx("问题二")
    assert iw._ensure_memory_context(c2)["question"] == "问题二"
    assert len(build_calls) == 2


# ================================================================ A193-4
def test_t08_bias_challenge_raw_has_inner_view_and_inner_generated():
    branch = _Node("b1", "颜色是视觉属性", ["颜色"], space_path="/知识/颜色")
    opposing = _Node("b2", "颜色也可由波长定义", ["颜色"], space_path="/其他/物理")
    iw = _mk_iw(node_pool=_FakePool([branch, opposing]))
    emits = []
    iw._emit = lambda et, payload=None, **k: emits.append((et, dict(payload or {}), k))
    r = iw._handle_bias_challenge({"space_path": "/知识/颜色"})
    assert r["status"] == "challenged", r
    raws = [p for et, p, _ in emits if et == KnowledgeEvent.RAW]
    assert raws, emits
    assert raws[0]["view_mode"] == "INNER_VIEW"
    assert raws[0]["source"] == "inner_generated"


def test_t09_pattern_discovery_raw_has_inner_view_and_inner_generated(monkeypatch):
    import nucleus.a170_guards as _g
    monkeypatch.setattr(_g, "is_complete_concept_text", lambda c, q="": True)
    node = _Node("p1", "量子计算利用量子比特并行计算。", ["量子计算"], evol_level="L3")
    iw = _mk_iw(node_pool=_FakePool([node]))
    emits = []
    iw._emit = lambda et, payload=None, **k: emits.append((et, dict(payload or {}), k))
    iw._meta_dialog_answer = lambda q: None
    iw._fallback_answer = lambda q: "fallback"
    iw._is_question_fragment = lambda k: False
    iw._is_clean_concept = lambda k: True
    iw._detect_pattern_in_nodes = lambda top: "量子计算与量子通信存在关联"
    iw._infer_causal_chain = lambda *a: ""
    iw._log = lambda *a, **k: None
    iw._contemplative_reason("量子计算和量子通信有什么联系")
    raws = [p for et, p, _ in emits if et == KnowledgeEvent.RAW]
    assert raws, emits
    assert raws[0]["view_mode"] == "INNER_VIEW"
    assert raws[0]["source"] == "inner_generated"


def test_t10_stomach_raw_passthrough_view_mode_source_and_a190_gate(monkeypatch):
    class _Ctrl:
        def register(self, *a, **k):
            return None

        def should_execute(self, *a, **k):
            return True

    import nucleus.runtime_metrics as _rm
    monkeypatch.setattr(_rm, "get_adaptive_controller", lambda: _Ctrl())

    st = PulseStomach("胃")
    st._log = lambda *a, **k: None
    st.info_field = None
    st.pulse_core = None
    captured = []

    def _fake_do_digest(**kwargs):
        captured.append(kwargs)
        return {"status": "queued"}

    st._do_digest = _fake_do_digest
    payload = {
        "content": "规律发现：A193测试规律陈述。",
        "source_organ": "内在世界",
        "trigger_reason": "pattern_discovery",
        "view_mode": "INNER_VIEW",
        "source": "inner_generated",
        "source_url": "https://example.invalid/x",
        "verification_status": "verified",
        "untrusted": True,
        "external_unverified": True,
    }
    r = st.on_pulse({"event_type": KnowledgeEvent.RAW, "payload": payload})
    assert r and r.get("status") == "queued", r
    assert captured, "RAW 未进入 _do_digest"
    kw = captured[-1]
    assert kw["view_mode_override"] == "INNER_VIEW"
    assert kw["source"] == "inner_generated"
    assert kw["source_url"] == "https://example.invalid/x"
    assert kw["verification_status"] == "verified"
    assert kw["untrusted"] is True
    assert kw["external_unverified"] is True

    # 普通外部 RAW 仍默认 OUTER_VIEW，且缺失字段不报错
    st2 = PulseStomach("胃")
    st2._log = lambda *a, **k: None
    st2.info_field = None
    st2.pulse_core = None
    cap2 = []
    st2._do_digest = lambda **kwargs: (cap2.append(kwargs), {"status": "queued"})[1]
    r2 = st2.on_pulse({"event_type": KnowledgeEvent.RAW, "payload": {
        "content": "外部知识：光合作用把太阳光能转化为化学能。", "source_organ": "耳朵"}})
    assert r2 and r2.get("status") == "queued", r2
    assert cap2[-1]["view_mode_override"] == "OUTER_VIEW"
    assert cap2[-1]["source"] == ""

    # A190 入库闸仍拒绝 source_organ=嘴巴
    st3 = PulseStomach("胃")
    st3._log = lambda *a, **k: None
    st3.info_field = None
    st3.pulse_core = None
    bad_content = "A193专用嘴巴拒收陈述：光合作用把太阳光能转化为化学能。"
    r3 = st3.on_pulse({"event_type": KnowledgeEvent.RAW, "payload": {
        "content": bad_content, "source_organ": "嘴巴", "source": "assistant"}})
    assert r3 == {"status": "rejected", "reason": "SRC"}, r3
    import nucleus.knowledge.ingest_gate as _IG
    _IG._REJECTED_CONTENT.pop(bad_content[:500], None)
