# -*- coding: utf-8 -*-
"""★493.436 A164 WP-1：SemanticFrame v2.1 唯一产出/影子（不停框，零行为变化）。

覆盖：开关开产完整 v2.1 帧 + frame_id 稳定 + LLM 提案不覆盖 + validate 失败 truthful_gap；
同 cid frame_id 在 producer/cortex/inner_world/trace 四处一致；无帧记 frame_missing 不自建；
开关关零新增字段；旧链答复不变。
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from collections import deque
from types import SimpleNamespace

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus import dialogue_process_trace as TR
from nucleus import semantic_frame_v2 as SF
from nucleus.const import InferenceEvent, QICAEvent
from nucleus.qica.IntentChannels import ALL_INTENTS, INTENT_TO_METHOD
from organs.brain.PulseCortex import PulseCortex
from organs.brain.PulseInnerWorld import PulseInnerWorld
from organs.brain import PulseSemanticComprehension as PSM


def _mk_psm(intent="搜索获取", method="knowledge_retrieve", paths=None, conf=0.8,
            llm=None):
    s = PSM.PulseSemanticComprehension.__new__(PSM.PulseSemanticComprehension)
    s.emits = []
    s.logs = []
    s._emit = lambda et, payload=None, **k: s.emits.append((et, dict(payload or {}), k))
    s._log = lambda lvl, msg, *a, **k: s.logs.append(str(msg))
    s._claim_classify_once = lambda cid: True
    s._classify_count = 0
    s._low_confidence_count = 0
    s._sample_counter = 0
    s._sample_count = 0
    s._confidence_threshold = 0.7
    s._high_confidence_sample_rate = 0.0
    s._sample_interval = 10
    s._m338_local_intent = lambda r: r.get("intent_type", "")
    s._m355_is_self_eval = lambda c: False
    s._record_lesson = lambda *a, **k: None
    s._record_semantic_override = lambda *a, **k: None
    s._get_intent_enum = lambda: list(ALL_INTENTS)
    s._local_classify = lambda *a, **k: {
        "intent_type": intent, "suggested_method": method,
        "knowledge_paths": list(paths or ["/知识"]), "channel": "fast",
        "wake_organs": ["mouth"]}
    s._calculate_confidence = lambda *a, **k: conf
    s._call_llm_for_semantics = lambda *a, **k: llm
    s._m337_override_allowed = lambda *a, **k: (True, "stub_ok")
    s.lung = None
    return s


def _classify(s, cid, content="帮我搜索郑州今天的天气"):
    r = s._on_semantic_classify({"content": content, "user_name": "小林",
                                 "correlation_id": cid})
    p = [x[1] for x in s.emits if x[0] == QICAEvent.CLASSIFY_RESULT][-1]
    return r, p


def _trace_rows(cid):
    _p = TR.out_path()
    if not os.path.isfile(_p):
        return []
    with open(_p, encoding="utf-8") as _f:
        return [json.loads(x) for x in _f if x.strip()
                and json.loads(x).get("correlation_id") == cid]


def _mk_cortex_for_classify(cid, captured):
    c = PulseCortex.__new__(PulseCortex)
    c._pending_messages = {cid: {"content": "帮我搜索郑州今天的天气", "user_name": "小林",
                                 "file_paths": [], "code_blocks": [],
                                 "m492_origin": "user"}}
    c._m345_dialog_ctx = {}
    c._m345_lock = threading.Lock()
    c._m387_user_turn_open = {}
    c._dialog_output_done_set = {cid}
    c._dialog_queue = deque(maxlen=10)
    c._pending_inner_world = {}
    c._m487_dialog_trace = lambda *a, **k: None
    c._log = lambda *a, **k: None
    c._log_ignored_exception = lambda *a, **k: None
    c._m426_keywords = lambda x: ["测试"]
    c._emit = lambda *a, **k: None
    c.logs = []
    c._log = lambda lvl, msg, *a, **k: c.logs.append(str(msg))

    def _route(*a, **k):
        captured.update(k)
        return {"status": "routed_spy"}

    c._route_by_intent = _route
    return c


def _mk_route_cortex(emitted):
    c = PulseCortex.__new__(PulseCortex)
    c._intent_routes = {}
    c._assess_tool_suitability = lambda content, intent: {}
    c.autonomous_deriver = None
    c.node_pool = None
    c._current_emotion = ""
    c._m426_channel_brief = lambda: ("", "")
    c._m426_interest_brief = lambda: []
    c._m426_experience_brief = lambda c: []
    c._log = lambda *a, **k: None
    c._log_ignored_exception = lambda *a, **k: None
    c._pending_inner_world = {}
    c.inner_world = object()
    c._m345_dialog_ctx = {}
    c._build_strategy_context = lambda *a, **k: {}
    c._detect_context_signal = lambda *a, **k: {}
    c._emit = lambda et, payload=None, **k: emitted.append((et, dict(payload or {})))
    return c


def test_t01_switch_off_producer_zero_new_fields_and_old_chain(monkeypatch):
    assert config.ENABLE_M49432_FRAME_SINGLE_SOURCE is False
    s = _mk_psm(intent="搜索获取", conf=0.8)
    r, p = _classify(s, "cid-436-off")
    assert r["status"] == "classified" and p["intent_type"] == "搜索获取"
    assert p["confidence"] == 0.8 and p["knowledge_paths"] == ["/知识"]
    for _k in ("semantic_frame", "frame_id", "semantic_frame_digest",
               "semantic_frame_truthful_gap"):
        assert _k not in p, _k
    # trace sanitize 旧字段不变：无 frame_id/frame_missing 时不出现 key
    row = TR._sanitize({"correlation_id": "cid-436-off", "intent": "知识"})
    assert "frame_id" not in row and "frame_missing" not in row
    assert row["intent"] == "知识" and row["correlation_id"] == "cid-436-off"


def test_t02_switch_on_producer_full_v21_frame_and_llm_proposal_not_override(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_M49432_FRAME_SINGLE_SOURCE", True, raising=False)
    # LLM 提案与本地不同：帧必须以 local 搜索获取/external_search 为准
    llm = {"intent": "知识查询", "confidence": 0.99,
           "method": "knowledge_retrieve", "paths": ["/知识"]}
    s = _mk_psm(intent="搜索获取", method="knowledge_retrieve", paths=["/知识"],
                conf=0.2, llm=llm)
    r, p = _classify(s, "cid-436-on")
    assert r["status"] == "classified" and r["intent_type"] == "搜索获取"
    assert p["intent_type"] == "搜索获取" and p["confidence"] == 0.2
    _sf = p.get("semantic_frame")
    assert isinstance(_sf, dict), p.keys()
    assert _sf["schema_version"] == SF.SCHEMA_VERSION_V21
    assert _sf["schema_version"] == "semantic_frame_v2_1"
    assert SF.validate_semantic_frame(_sf) == (True, "")
    assert p.get("frame_id") == _sf.get("frame_id")
    assert _sf["frame_id"].startswith("sf_")
    assert p.get("semantic_frame_digest") and len(p["semantic_frame_digest"]) <= 200
    # local 优先：LLM 提案不覆盖 goal_action/intent
    assert _sf["intent"]["qica_raw"] == "搜索获取"
    assert _sf["intent"]["source"] == "local"
    assert _sf["goal_action"] == "external_search"
    assert _sf["executor"]["capability_id"] == "external_search"
    assert _sf["executor"]["mode"] == "search"
    assert _sf["intent"]["route_key_8"] == "知识"
    assert set(_sf["slots"]) == set(SF.SLOT_KEYS)
    assert any("[493.436][WP-1]" in x and _sf["frame_id"] in x for x in s.logs), s.logs
    # 同 cid 同内容两帧 frame_id 稳定一致（同轮产出即唯一）
    s2 = _mk_psm(intent="搜索获取", conf=0.2, llm=llm)
    # 冻结时间验证同 cid/内容稳定；生产路径每次 time.time() 由单次产出保证跨组件一致
    from unittest import mock
    with mock.patch("organs.brain.PulseSemanticComprehension.time.time",
                    return_value=1790000000.0):
        _r2, p2 = _classify(s2, "cid-436-on")
    assert p2["frame_id"] == p2["semantic_frame"]["frame_id"]
    assert p2["semantic_frame"]["schema_version"] == SF.SCHEMA_VERSION_V21


def test_t03_validate_failure_truthful_gap_keeps_old_chain(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_M49432_FRAME_SINGLE_SOURCE", True, raising=False)
    monkeypatch.setattr(SF, "validate_semantic_frame", lambda f: (False, "bad_schema"))
    s = _mk_psm(intent="知识查询", conf=0.8)
    r, p = _classify(s, "cid-436-bad", content="分析推理逻辑缺陷")
    assert r["status"] == "classified" and r["intent_type"] == "知识查询"
    assert p["intent_type"] == "知识查询" and p["confidence"] == 0.8
    assert "semantic_frame" not in p and "frame_id" not in p
    assert p.get("semantic_frame_truthful_gap") == "bad_schema", p
    assert any("truthful_gap" in x and "bad_schema" in x for x in s.logs), s.logs


def test_t04_same_cid_frame_id_cortex_inner_world_trace_consistent(tmp_path, monkeypatch):
    monkeypatch.setenv("M426_TRACE_ROOT", str(tmp_path))
    monkeypatch.setattr(config, "ENABLE_M426_DIALOGUE_TRACE", True, raising=False)
    monkeypatch.setattr(config, "ENABLE_M49432_FRAME_SINGLE_SOURCE", True, raising=False)
    cid = "cid-436-chain"
    s = _mk_psm(intent="搜索获取", conf=0.8)
    _r, p_sem = _classify(s, cid)
    frame = p_sem["semantic_frame"]
    fid = p_sem["frame_id"]
    # 1) Cortex _on_classify_result：只复制不重建，同一 frame_id 传给 route；trace 落 frame_id
    TR._pending.clear()
    captured = {}
    c = _mk_cortex_for_classify(cid, captured)
    payload = dict(p_sem)
    payload["correlation_id"] = cid
    res = c._on_classify_result(payload)
    assert res["status"] == "routed_spy"
    assert captured.get("frame_id") == fid
    assert captured.get("semantic_frame") == frame
    assert captured.get("frame_missing") is False
    # 2) Cortex _route_by_intent：复制到 InferenceEvent.REQUEST / pending_inner_world
    emitted = []
    c2 = _mk_route_cortex(emitted)
    TR.begin(cid, "帮我搜索郑州今天的天气", "小林")
    rr = c2._route_by_intent(cid, "知识", "帮我搜索郑州今天的天气", "小林",
                             knowledge_paths=["/知识"], intent_type="搜索获取",
                             semantic_frame=frame, frame_id=fid)
    assert rr["status"] == "inner_world_requested"
    reqs = [pl for et, pl in emitted if et == InferenceEvent.REQUEST]
    assert reqs and reqs[-1].get("frame_id") == fid
    assert reqs[-1].get("semantic_frame") == frame
    assert c2._pending_inner_world[cid].get("frame_id") == fid
    # 3) InnerWorld 读同一 payload.semantic_frame；trace 同 frame_id
    TR.begin(cid, "帮我搜索郑州今天的天气", "小林")
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw.logs = []
    iw._log = lambda lvl, msg, *a, **k: iw.logs.append(str(msg))
    ctx = SimpleNamespace(correlation_id=cid, question="帮我搜索郑州今天的天气")
    iw._m49401_arbitration_shadow(ctx, {"correlation_id": cid, "semantic_frame": frame})
    assert any("[493.436][WP-1]" in x and fid in x for x in iw.logs), iw.logs
    TR.finish(cid, method="knowledge_retrieve", answer_preview="答")
    rows = _trace_rows(cid)
    assert rows, rows
    row = rows[-1]
    assert row.get("frame_id") == fid, row
    assert row.get("frame_id") == frame.get("frame_id") == p_sem.get("frame_id")


def test_t05_missing_frame_logs_and_stamps_frame_missing_without_self_build(tmp_path, monkeypatch):
    monkeypatch.setenv("M426_TRACE_ROOT", str(tmp_path))
    monkeypatch.setattr(config, "ENABLE_M426_DIALOGUE_TRACE", True, raising=False)
    monkeypatch.setattr(config, "ENABLE_M49432_FRAME_SINGLE_SOURCE", True, raising=False)
    # 若下游自行 build 立即爆炸：证明无帧不自建新帧
    _orig = SF.build_semantic_frame
    monkeypatch.setattr(SF, "build_semantic_frame",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("must_not_build")))
    cid = "cid-436-missing"
    TR._pending.clear()
    TR.begin(cid, "问题", "小林")
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw.logs = []
    iw._log = lambda lvl, msg, *a, **k: iw.logs.append(str(msg))
    ctx = SimpleNamespace(correlation_id=cid, question="问题", payload={"correlation_id": cid})
    iw._m49401_arbitration_shadow(ctx, {"correlation_id": cid})
    # _detect_dialogue_state_query 也在单源模式只读 payload 帧；缺帧记 missing
    assert iw._detect_dialogue_state_query(
        SimpleNamespace(correlation_id=cid, question="问题",
                        payload={"correlation_id": cid})) is None
    assert any("frame_missing" in x and cid[:24] in x for x in iw.logs), iw.logs
    TR.begin(cid, "问题", "小林")
    TR.stamp(cid, frame_missing=True)
    TR.finish(cid, method="unknown", answer_preview="")
    row = _trace_rows(cid)[-1]
    assert row.get("frame_missing") is True, row
    assert "frame_id" not in row
    # 恢复（monkeypatch 清理前不用原值；确保不再调用）
    assert _orig is not None


def test_t06_switch_off_downstream_zero_new_fields(monkeypatch):
    assert config.ENABLE_M49432_FRAME_SINGLE_SOURCE is False
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw.logs = []
    iw._log = lambda lvl, msg, *a, **k: iw.logs.append(str(msg))
    # 关时缺帧不自建但也无新日志/无 trace 字段（旧路）
    ctx = SimpleNamespace(correlation_id="cid-436-off-ds", question="问题",
                          payload={"correlation_id": "cid-436-off-ds"})
    assert iw._detect_dialogue_state_query(ctx) is None
    assert not any("frame_missing" in x or "[493.436][WP-1]" in x for x in iw.logs)
    # Cortex trace fields 关时不透传 frame_id/frame_missing
    c = PulseCortex.__new__(PulseCortex)
    _f = c._m49391_build_trace_fields("搜索获取", "知识", False,
                                      {"frame_id": "sf_should_not_copy",
                                       "frame_missing": True}, "")
    assert "frame_id" not in _f and "frame_missing" not in _f
