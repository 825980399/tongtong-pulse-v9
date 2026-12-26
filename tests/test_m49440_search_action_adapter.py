# -*- coding: utf-8 -*-
"""★493.440 A164 WP-3：SearchActionAdapter 搜索动作适配（默认开关关；只 shadow 不接终答）。

覆盖：开关关 external_search 仍 blocked；开关开 real flow → KAR/Controller 且无日期直答抢答；
KAR 空/异常/证据空不得 ok；external_unverified 不被当已验证；tool_execute 仍 blocked；
不新造 HTTP/浏览器/不接回下线源（domestic 队列 baidu/bing）。
"""
from __future__ import annotations

import ast
import inspect
import io
import json
import os
import sys
import time
from types import SimpleNamespace

import pytest


@pytest.fixture(autouse=True)
def _a170_493455_pin_legacy_off(monkeypatch):
    """★493.455 补正：本旧测文件断言 A170 灰度开启前的旧行为，显式 pin 对应开关关态。"""
    import config as _cfg493455
    monkeypatch.setattr(_cfg493455, "ENABLE_M49454_SEARCH_FINAL_NOTICE", False, raising=False)

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus import action_dispatcher as AD
from nucleus import capability_plan as CP
from nucleus import dialogue_process_trace as TR
from nucleus import search_action_adapter as SA
from nucleus import semantic_frame_v2 as SF
from nucleus.const import Event, InferenceEvent
from organs.brain.PulseInnerWorld import PulseInnerWorld


def _frame(goal_action="external_search", cap=None, *,
           intent="搜索获取", suggested_method="knowledge_retrieve",
           raw_text="帮我搜索一下郑州今天的天气怎么样", cid="cid-440"):
    _cap = cap or goal_action
    _prov = CP.PROVIDERS.get(_cap, "multi_step:plan")
    _mode = ("search" if _cap == "external_search"
             else ("action" if _cap == "tool_execute" else "read"))
    _ro = _cap not in ("external_search", "tool_execute")
    return SF.build_semantic_frame(
        raw_text=raw_text, cid=cid,
        classification={"intent_type": intent, "suggested_method": suggested_method,
                        "knowledge_paths": ["/知识"], "confidence": 0.8,
                        "semantic_mapping_version": "v2_1_20261224"},
        now=1790000000.0, schema_version=SF.SCHEMA_VERSION_V21,
        goal_action=goal_action, slots={k: "" for k in SF.SLOT_KEYS},
        intent={"qica_raw": intent, "mapped": "知识", "route_key_8": "知识",
                "source": "local"},
        executor={"capability_id": _cap, "provider": _prov, "mode": _mode,
                  "read_only": bool(_ro)},
        confidences={"intent_confidence": 0.8, "evidence_confidence": 0.0,
                     "execution_confidence": 0.6},
        uncertainties=[],
    )


def _plan(frame, cap=None):
    _cap = cap or frame["executor"]["capability_id"]
    _p = CP.build_shadow_plan(frame)
    if not isinstance(_p, dict):
        _p = {"schema_version": CP.SCHEMA_VERSION,
              "plan_id": "cp_" + frame["frame_id"], "frame_id": frame["frame_id"],
              "status": "shadow_ready", "steps": []}
    if not any(isinstance(s, dict) and s.get("capability_id") == _cap
               for s in _p["steps"]):
        _step = {"step_id": "s0", "goal_id": frame["goals"][0]["goal_id"],
                 "capability_id": _cap, "provider": frame["executor"]["provider"],
                 "params": {}, "preconditions": [], "read_only": True,
                 "timeout_ms": 2000, "expected_evidence": _cap,
                 "on_failure": "fallback_truthful_gap", "max_attempts": 1}
        _p = dict(_p)
        _p["steps"] = [_step] + list(_p["steps"])
    return _p


def _trace_rows(cid):
    _p = TR.out_path()
    if not os.path.isfile(_p):
        return []
    with open(_p, encoding="utf-8") as _f:
        return [json.loads(_l) for _l in _f
                if _l.strip() and json.loads(_l).get("correlation_id") == cid]


# ================================================================ T01
def test_t01_switch_off_external_search_still_blocked():
    assert config.ENABLE_M49432_SEARCH_ACTION is False
    _f = _frame()
    _p = _plan(_f)
    _calls = []

    def _poison():
        _calls.append("called")
        return [{"id": "should_not", "summary": "x"}]

    _res = AD.dispatch(_f, _p, "cid-440-off",
                       providers={"external_search": _poison})
    assert _calls == []
    assert _res["status"] == "blocked"
    assert _res["gap"] == "blocked_readonly_only:external_search"
    assert _res["evidence"] == []
    assert _res["provider"] == CP.PROVIDERS["external_search"]
    assert AD.validate_action_result(_res) == (True, "")


# ================================================================ T02
def test_t02_switch_on_real_flow_kar_controller_and_no_date_direct(
        tmp_path, monkeypatch):
    monkeypatch.setenv("M426_TRACE_ROOT", str(tmp_path))
    monkeypatch.setattr(config, "ENABLE_M426_DIALOGUE_TRACE", True, raising=False)
    monkeypatch.setattr(config, "ENABLE_M49432_SEARCH_ACTION", True, raising=False)
    monkeypatch.setattr(config, "ENABLE_M49432_FRAME_SINGLE_SOURCE", True, raising=False)
    # 真实问题流：帮我搜索郑州今天的天气（含“今天/天气”，易被 G14 日期直答抢答）
    _q = "帮我搜索一下郑州今天的天气怎么样"
    _f = _frame(raw_text=_q, cid="cid-440-flow")
    _kar_calls = []
    _ctrl_calls = []

    def _fake_kar(query, log_fn=None):
        _kar_calls.append(query)
        return {"channel": "wiki", "payload": None, "delegate_browser": True}

    def _fake_ctrl(query, emit_fn=None, **kw):
        _ctrl_calls.append(query)
        return [{"id": "ctrl:zz:weather", "summary": "郑州今天多云 20度 MARKER_440_X"}]

    monkeypatch.setattr(SA, "default_kar_acquire", _fake_kar)
    monkeypatch.setattr(SA, "default_controller_deep_search", _fake_ctrl)
    _emitted = []
    _logs = []
    _iw = PulseInnerWorld.__new__(PulseInnerWorld)
    _iw._log = lambda lvl, msg, *a, **k: _logs.append(str(msg))
    _iw._emit = lambda et, payload=None, **k: _emitted.append((et, dict(payload or {})))
    _iw._get_self_inspector = lambda: None
    _iw._ir_build_context = lambda payload: SimpleNamespace(
        question=_q, correlation_id="cid-440-flow", user_name="小林",
        payload=payload, _reasoning_start_time=time.time(),
        _question_complexity=0.5)
    _iw._m422_is_test_turn = lambda payload, cid="": True
    _iw._m424_note_test_cid = lambda cid: None
    _iw._m456_reset_pending = lambda: None
    _iw._m457_begin_request = lambda ctx: None
    _iw._m456_attach_hypotheses = lambda res, ctx: res
    _iw._m49388_self_refute = lambda res, ctx: res
    from nucleus import dialog_latency_trace as _dlt
    monkeypatch.setattr(_dlt, "record", lambda *a, **k: None)
    _cid = "cid-440-flow"
    TR._pending.clear()
    TR.begin(_cid, _q, "小林")
    _payload = {"question": _q, "correlation_id": _cid, "user_name": "小林",
                "semantic_frame": _f, "frame_id": _f["frame_id"]}
    _res = _iw._on_inference_request(_payload)
    # 走 KAR → Controller（复用既有链路）
    assert _kar_calls and "郑州" in _kar_calls[0] and "天气" in _kar_calls[0]
    assert _ctrl_calls and "郑州" in _ctrl_calls[0] and "天气" in _ctrl_calls[0]
    # 无日期直答抢答；shadow 证据不进终答（不接终答）
    _ans = str(_res.get("answer") or "")
    assert _res.get("status") == "search_action_shadow"
    assert "现在是" not in _ans
    assert "MARKER_440_X" not in _ans and "多云" not in _ans
    assert str(time.localtime().tm_year) not in _ans
    _results = [pl for et, pl in _emitted if et == InferenceEvent.RESULT]
    assert _results and _results[-1].get("method") == "search_action_shadow"
    assert "MARKER_440_X" not in str(_results[-1].get("answer") or "")
    assert any("[493.440][WP-3]" in x for x in _logs), _logs
    # trace 对账：action_status=ok/provider/evidence_ids 落盘（shadow 只落对账）
    _fin = TR.finish(_cid, method="search_action_shadow", answer_preview=_ans)
    _row = _trace_rows(_cid)[-1] if _trace_rows(_cid) else _fin
    assert _row.get("frame_id") == _f["frame_id"]
    assert _row.get("action_status") == "ok"
    assert _row.get("provider") == SA.PROVIDER_ALIAS
    assert _row.get("evidence_ids") == ["ctrl:zz:weather"]
    assert _row.get("plan_id") == "cp_" + _f["frame_id"]


# ================================================================ T03
@pytest.mark.parametrize("kar_kind,expect_sub", [
    ("none", "kar_no_result"),
    ("empty", "kar_no_result"),
    ("delegate", "kar_no_result"),
    ("raise", "kar_error:RuntimeError"),
])
def test_t03_kar_empty_or_error_states_not_ok(monkeypatch, kar_kind, expect_sub):
    monkeypatch.setattr(config, "ENABLE_M49432_SEARCH_ACTION", True, raising=False)
    _f = _frame()
    _p = _plan(_f)
    _calls = []

    def _kar(q):
        _calls.append(q)
        if kar_kind == "none":
            return None
        if kar_kind == "empty":
            return []
        if kar_kind == "delegate":
            return {"channel": None, "payload": None, "delegate_browser": True}
        raise RuntimeError("kar_down")

    _res = AD.dispatch(_f, _p, "cid-440-t03", context={
        "question": _f["raw_text"],
        "kar_acquire": _kar,
        "controller_deep_search": lambda q: None,
    })
    assert _calls
    assert AD.validate_action_result(_res) == (True, "")
    assert _res["status"] == "truthful_gap"
    assert _res["status"] != "ok"
    assert _res["evidence"] == []
    assert _res["external_unverified"] is False
    assert expect_sub in _res["gap"], _res


def test_t03b_kar_hit_evidence_unverified_and_controller_not_called(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_M49432_SEARCH_ACTION", True, raising=False)
    _f = _frame()
    _p = _plan(_f)
    _ctrl_calls = []

    def _kar(q):
        return {"channel": "wiki",
                "payload": SimpleNamespace(summary="郑州今天多云 20度",
                                           title="郑州天气", url="https://baike.example/zz")}

    def _ctrl(q):
        _ctrl_calls.append(q)
        return [{"id": "should_not", "summary": "x"}]

    _res = AD.dispatch(_f, _p, "cid-440-hit", context={
        "question": _f["raw_text"], "kar_acquire": _kar,
        "controller_deep_search": _ctrl})
    assert _ctrl_calls == []
    assert AD.validate_action_result(_res) == (True, "")
    assert _res["status"] == "ok" and _res["evidence"]
    assert _res["external_unverified"] is True
    assert all(_x.get("unverified") is True for _x in _res["evidence"])
    assert _res["evidence"][0]["summary"] == "郑州今天多云 20度"


# ================================================================ T04
def test_t04_tool_execute_still_blocked_and_readonly_plan_blocks(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_M49432_SEARCH_ACTION", True, raising=False)
    _f_tool = _frame("tool_execute", cap="tool_execute", intent="系统命令",
                     suggested_method="rule_reason", raw_text="帮我运行一下")
    _p_tool = _plan(_f_tool)
    _calls = []

    def _poison():
        _calls.append("tool")
        return [{"id": "x", "summary": "x"}]

    _res = AD.dispatch(_f_tool, _p_tool, "cid-440-tool",
                       providers={"tool_execute": _poison})
    assert _calls == []
    assert _res["status"] == "blocked"
    assert _res["gap"] == "blocked_readonly_only:tool_execute"
    assert AD.validate_action_result(_res) == (True, "")
    # goal_action=external_search 但 executor=tool_execute：不得放行
    _f_mix = _frame("external_search", cap="tool_execute")
    _res_mix = AD.dispatch(_f_mix, _plan(_f_mix), "cid-440-mix", providers={
        "tool_execute": _poison})
    assert _res_mix["status"] == "blocked"
    assert _res_mix["gap"] == "blocked_readonly_only:tool_execute"
    assert _calls == []
    # execute_readonly_plan 继续阻断 tool_execute（且 external_search 仍只能走预期路径）
    _plan_ro = {
        "schema_version": CP.SCHEMA_VERSION, "plan_id": "cp_sf_440_ro",
        "frame_id": "sf_440_ro", "status": "shadow_ready",
        "steps": [
            {"step_id": "s1", "goal_id": "g1", "capability_id": "tool_execute",
             "read_only": True, "on_failure": "skip_step"},
            {"step_id": "s2", "goal_id": "g1", "capability_id": "external_search",
             "read_only": True, "on_failure": "skip_step"},
        ],
    }
    _ro = CP.execute_readonly_plan(_plan_ro, providers={
        "tool_execute": _poison, "external_search": _poison}, context={})
    assert _calls == []
    assert [s["status"] for s in _ro["steps"]] == ["blocked_not_allowed",
                                                   "blocked_not_allowed"]
    assert _ro["status"] == "all_gap"


# ================================================================ T05
def test_t05_no_new_http_browser_no_legacy_offline_source(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_M49432_SEARCH_ACTION", True, raising=False)
    _src = inspect.getsource(SA)
    _low = _src.lower()
    for _bad in ("requests", "httpx", "aiohttp", "playwright", "selenium",
                 "urllib.request", "duckduckgo"):
        assert _bad not in _low, _bad
    _tree = ast.parse(_src)
    _imports = []
    for _n in ast.walk(_tree):
        if isinstance(_n, ast.Import):
            _imports.extend(a.name for a in _n.names)
        elif isinstance(_n, ast.ImportFrom) and _n.module:
            _imports.append(_n.module)
    assert all(not any(_b in m.lower() for _b in (
        "requests", "httpx", "aiohttp", "playwright", "selenium", "urllib.request"))
        for m in _imports), _imports
    # domestic 队列：baidu/bing 生成 URL，下线源被过滤
    _url = SA.build_domestic_search_url("郑州今天天气")
    assert _url.startswith(("https://www.baidu.com/", "https://www.bing.com/",
                            "https://cn.bing.com/")), _url
    assert "duck" not in _url.lower()
    _perm = dict(getattr(config, "CONTROLLER_PERMISSION", {}))
    _perm["search_urls_domestic"] = ["https://duckduckgo.com/?q={query}"]
    monkeypatch.setattr(config, "CONTROLLER_PERMISSION", _perm, raising=False)
    assert SA.build_domestic_search_url("郑州今天天气") == ""
    _perm2 = dict(_perm)
    _perm2["search_urls_domestic"] = ["https://www.baidu.com/s?wd={query}"]
    monkeypatch.setattr(config, "CONTROLLER_PERMISSION", _perm2, raising=False)
    _emits = []
    _ret = SA.default_controller_deep_search(
        "郑州今天天气", emit_fn=lambda payload: _emits.append(payload))
    assert _ret and _ret.get("status") == "delegated"
    assert _emits and _emits[-1]["url"].startswith("https://www.baidu.com/")
    assert _emits[-1]["deep_search"] is True
    assert _emits[-1]["search_topic"] and "郑州" in _emits[-1]["search_topic"]
    # 默认 Controller 委派路径：无同步证据 → truthful_gap（不 ok）
    _f = _frame()
    _res = AD.dispatch(_f, _plan(_f), "cid-440-deleg", context={
        "question": _f["raw_text"],
        "kar_acquire": lambda q: None,
        "controller_deep_search": lambda q: None,
    })
    assert _res["status"] == "truthful_gap"
    assert _res["evidence"] == []
    # 默认链路（use_default_search_deps）：KAR 无结果 + Controller emit 委派 → truthful_gap
    _f2 = _frame(cid="cid-440-default")
    _res2 = AD.dispatch(_f2, _plan(_f2), "cid-440-default", context={
        "question": _f2["raw_text"],
        "kar_acquire": lambda q: None,
        "emit_open_url": lambda payload: _emits.append(payload),
        "use_default_search_deps": True,
        "controller_deep_search": lambda q, emit_fn=None: (
            SA.default_controller_deep_search(q, emit_fn=emit_fn)),
    })
    assert _res2["status"] == "truthful_gap"
    assert "controller_search_delegated" in _res2["gap"]
    assert _res2["evidence"] == []


def test_t05b_old_stopgap_gives_way_when_frame_external_search(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_M49432_SEARCH_ACTION", True, raising=False)
    _iw = PulseInnerWorld.__new__(PulseInnerWorld)
    _logs = []
    _iw._log = lambda lvl, msg, *a, **k: _logs.append(str(msg))
    _f = _frame()
    _ctx = SimpleNamespace(question=_f["raw_text"], payload={"semantic_frame": _f})
    assert _iw._ir_try_explicit_search(_ctx) is None
    assert any("旧 explicit-search stopgap 让路" in x for x in _logs), _logs
    # 开关关：旧路径不被本批改变（不因帧而跳过）
    monkeypatch.setattr(config, "ENABLE_M49432_SEARCH_ACTION", False, raising=False)
    assert _iw._m49440_search_frame_goal(_ctx) == ""
