# -*- coding: utf-8 -*-
"""★493.444 A165：搜索源 HTTP 熔断 + 健康检查 + 降级本地检索（默认开关关，零行为变化）。"""
from __future__ import annotations

import logging
import os
import sys
import time
from types import SimpleNamespace

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus import action_dispatcher as AD
from nucleus import capability_plan as CP
from nucleus import search_action_adapter as SA
from nucleus import semantic_frame_v2 as SF
from nucleus import ssrf_guard as SG

_HOST = "www.baidu.com"
_URL = f"https://{_HOST}/s?wd=test"


class _Resp:
    def __init__(self, code: int, headers: dict | None = None):
        self.status_code = code
        self.headers = headers or {}


class _Session:
    def __init__(self, seq):
        self.seq = list(seq)
        self.calls = []

    def get(self, url, **kw):
        self.calls.append((url, kw))
        item = self.seq.pop(0) if self.seq else _Resp(200)
        if isinstance(item, Exception):
            raise item
        return item


@pytest.fixture(autouse=True)
def _reset_444(monkeypatch):
    SG.reset_m49444_search_circuit_for_tests()
    monkeypatch.setattr(SG, "validate_outbound_url",
                        lambda *a, **k: (True, ""), raising=False)
    monkeypatch.setattr(SG, "is_safe_http_url",
                        lambda *a, **k: (True, ""), raising=False)
    yield
    SG.reset_m49444_search_circuit_for_tests()


def _on(monkeypatch, *, thr=3, cd=30.0, mx=600.0):
    monkeypatch.setattr(config, "ENABLE_M49444_SEARCH_SOURCE_CIRCUIT", True,
                        raising=False)
    monkeypatch.setattr(config, "M49444_SEARCH_CIRCUIT_FAIL_THRESHOLD", thr,
                        raising=False)
    monkeypatch.setattr(config, "M49444_SEARCH_CIRCUIT_COOLDOWN_S", cd,
                        raising=False)
    monkeypatch.setattr(config, "M49444_SEARCH_CIRCUIT_MAX_S", mx, raising=False)


def _frame():
    return SF.build_semantic_frame(
        raw_text="帮我搜索一下郑州今天的天气怎么样", cid="cid-444",
        classification={"intent_type": "搜索获取",
                        "suggested_method": "knowledge_retrieve",
                        "knowledge_paths": ["/知识"], "confidence": 0.8,
                        "semantic_mapping_version": "v2_1_20261224"},
        now=1790000000.0, schema_version=SF.SCHEMA_VERSION_V21,
        goal_action="external_search", slots={k: "" for k in SF.SLOT_KEYS},
        intent={"qica_raw": "搜索获取", "mapped": "知识", "route_key_8": "知识",
                "source": "local"},
        executor={"capability_id": "external_search",
                  "provider": CP.PROVIDERS["external_search"],
                  "mode": "search", "read_only": False},
        confidences={"intent_confidence": 0.8, "evidence_confidence": 0.0,
                     "execution_confidence": 0.6},
        uncertainties=[],
    )


# ================================================================ T01
def test_t01_switch_defaults_off_and_zero_behavior(monkeypatch):
    assert config.ENABLE_M49444_SEARCH_SOURCE_CIRCUIT is False
    assert config.M49444_SEARCH_CIRCUIT_FAIL_THRESHOLD == 3
    assert config.M49444_SEARCH_CIRCUIT_COOLDOWN_S == 30
    assert config.M49444_SEARCH_CIRCUIT_MAX_S == 600
    _st0 = SG.m49444_search_circuit_stats()
    assert _st0["enabled"] is False and _st0["hosts"] == {}
    _ses = _Session([_Resp(429), TimeoutError("t"), _Resp(500), _Resp(200)])
    _r1 = SG.safe_get_with_hops(_ses, _URL)
    assert _r1[0].status_code == 429 and _r1[2] == ""
    assert SG.safe_get_with_hops(_ses, _URL)[2].startswith("request_error")
    assert SG.safe_get_with_hops(_ses, _URL)[0].status_code == 500
    assert SG.safe_get_with_hops(_ses, _URL)[0].status_code == 200
    assert len(_ses.calls) == 4
    _st = SG.m49444_search_circuit_stats()
    assert _st["enabled"] is False and _st["hosts"] == {}
    assert _st["circuit_blocked_total"] == 0
    assert "search_circuit" not in SG.ssrf_block_stats()
    # 关时 SearchActionAdapter 不降级（旧 truthful_gap 原样）
    _ctx = {"kar_acquire": lambda q: None,
            "controller_deep_search": lambda q: None,
            "knowledge_retrieve": lambda q: "本地知识命中"}
    _res = SA.SearchActionAdapter("帮我搜索郑州天气", context=_ctx).run()
    assert _res["status"] == "truthful_gap" and _res["evidence"] == []
    assert "外搜暂不可用，已降级本地检索" not in _res["gap"]
    # 关时旧 HTTP 失败不收任何熔断状态/不产生新日志
    assert not [r for r in SG.ssrf_block_stats().keys() if "search" in r]


# ================================================================ T02
def test_t02_three_http_failures_open_circuit_and_block_request(monkeypatch, caplog):
    _on(monkeypatch)
    SG.reset_m49444_search_circuit_for_tests()
    _ses = _Session([_Resp(429), TimeoutError("t"), _Resp(500), _Resp(200)])
    with caplog.at_level(logging.WARNING, logger="pulse.nucleus.ssrf_guard"):
        _r1 = SG.safe_get_with_hops(_ses, _URL)
        assert _r1[0].status_code == 429 and _r1[2] == ""
        _st1 = SG.m49444_search_circuit_stats()
        assert _st1["hosts"][_HOST]["fail_streak"] == 1
        assert _st1["hosts"][_HOST]["state"] == "closed"
        _r2 = SG.safe_get_with_hops(_ses, _URL)
        assert _r2[2].startswith("request_error")
        _r3 = SG.safe_get_with_hops(_ses, _URL)
        assert _r3[0].status_code == 500
        _st3 = SG.m49444_search_circuit_stats()
        assert _st3["enabled"] is True
        assert _st3["fail_threshold"] == 3 and _st3["cooldown_s"] == 30.0
        assert _st3["max_s"] == 600.0
        assert _st3["hosts"][_HOST]["state"] == "open"
        assert _st3["hosts"][_HOST]["fail_streak"] == 3
        assert _st3["hosts"][_HOST]["remaining_s"] > 0
        assert _HOST in _st3["circuit_open_hosts"]
        assert _st3["circuit_open_events"] == 1
        assert any("circuit_open" in r.getMessage() for r in caplog.records)
        # 第 4 次：冷却期内不再发起请求
        _r4 = SG.safe_get_with_hops(_ses, _URL)
        assert _r4[0] is None
        assert "circuit_open" in _r4[2] and "源熔断" in _r4[2]
        assert len(_ses.calls) == 3
        _st4 = SG.m49444_search_circuit_stats()
        assert _st4["circuit_blocked_total"] == 1
        assert _st4["hosts"][_HOST]["state"] == "open"
    # 健康查询别名同形态
    assert SG.m49444_search_circuit_health()["circuit_open_hosts"] == [_HOST]


# ================================================================ T03
def test_t03_half_open_probe_success_restores(monkeypatch):
    _on(monkeypatch, thr=3, cd=0.05, mx=0.2)
    SG.reset_m49444_search_circuit_for_tests()
    _ses = _Session([_Resp(429), _Resp(429), _Resp(429), _Resp(200), _Resp(200)])
    for _ in range(3):
        SG.safe_get_with_hops(_ses, _URL)
    assert SG.m49444_search_circuit_stats()["hosts"][_HOST]["state"] == "open"
    time.sleep(0.07)
    _st_half = SG.m49444_search_circuit_stats()
    assert _st_half["hosts"][_HOST]["state"] == "half_open"
    assert _st_half["hosts"][_HOST]["half_open"] is True
    assert _st_half["hosts"][_HOST]["remaining_s"] == 0.0
    assert _HOST in _st_half["half_open_hosts"]
    _r4 = SG.safe_get_with_hops(_ses, _URL)
    assert _r4[0].status_code == 200 and _r4[2] == ""
    _st_ok = SG.m49444_search_circuit_stats()
    assert _st_ok["circuit_open_hosts"] == [] and _st_ok["half_open_hosts"] == []
    assert _st_ok["fail_streaks"] == {}
    assert _st_ok["half_open_probe_success"] == 1
    # 恢复后下一次直接放行
    _r5 = SG.safe_get_with_hops(_ses, _URL)
    assert _r5[0].status_code == 200 and len(_ses.calls) == 5


# ================================================================ T04
def test_t04_half_open_probe_fail_doubles_cooldown_capped(monkeypatch):
    _on(monkeypatch, thr=3, cd=0.05, mx=0.2)
    SG.reset_m49444_search_circuit_for_tests()
    _ses = _Session([_Resp(429), _Resp(429), _Resp(429),
                     _Resp(429), _Resp(500), _Resp(429)])
    for _ in range(3):
        SG.safe_get_with_hops(_ses, _URL)
    time.sleep(0.07)                    # 进入 half-open
    _r4 = SG.safe_get_with_hops(_ses, _URL)   # 试探失败 → 冷却翻倍 0.1
    assert _r4[0].status_code == 429
    _st4 = SG.m49444_search_circuit_stats()
    assert _st4["hosts"][_HOST]["state"] == "open"
    assert _st4["hosts"][_HOST]["cooldown_s"] == pytest.approx(0.1, abs=0.01)
    assert _st4["half_open_probe_fail"] == 1
    _r5 = SG.safe_get_with_hops(_ses, _URL)   # 冷却期内 → 拒
    assert "circuit_open" in _r5[2] and len(_ses.calls) == 4
    time.sleep(0.12)                    # 冷却到期 → 再试探失败 → 0.2（上限）
    _r6 = SG.safe_get_with_hops(_ses, _URL)
    assert _r6[0].status_code == 500
    _st6 = SG.m49444_search_circuit_stats()
    assert _st6["hosts"][_HOST]["cooldown_s"] == pytest.approx(0.2, abs=0.01)
    assert _st6["half_open_probe_fail"] == 2
    time.sleep(0.07)                    # <0.2 仍拒
    _r7 = SG.safe_get_with_hops(_ses, _URL)
    assert "circuit_open" in _r7[2] and len(_ses.calls) == 5
    time.sleep(0.16)                    # 到期再失败 → cap 0.2 不超上限
    _r8 = SG.safe_get_with_hops(_ses, _URL)
    assert _r8[0].status_code == 429
    _st8 = SG.m49444_search_circuit_stats()
    assert _st8["hosts"][_HOST]["cooldown_s"] == pytest.approx(0.2, abs=0.01)
    assert _st8["hosts"][_HOST]["cooldown_s"] <= _st8["max_s"] + 1e-9
    assert _st8["half_open_probe_fail"] == 3
    assert _st8["circuit_blocked_total"] == 2


# ================================================================ T05
def test_t05_degrade_local_on_external_failure_and_no_fabrication(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_M49444_SEARCH_SOURCE_CIRCUIT", True,
                        raising=False)
    _kar = lambda q: None
    _ctrl = lambda q: None
    # 1) 外搜全失败 → 降级本地检索（本地证据仍 unverified=True + gap 标注）
    _ctx = {"kar_acquire": _kar, "controller_deep_search": _ctrl,
            "knowledge_retrieve": lambda q: "本地知识：郑州今天多云 20 度"}
    _res = SA.SearchActionAdapter("帮我搜索一下郑州今天的天气怎么样", context=_ctx).run()
    assert _res["status"] == "ok" and _res["evidence"]
    assert _res["evidence"][0]["source"] == "local_knowledge_retrieve"
    assert all(e.get("unverified") is True for e in _res["evidence"])
    assert _res["external_unverified"] is True
    assert "外搜暂不可用，已降级本地检索" in _res["gap"]
    # 2) 降级后仍无本地结果 → truthful_gap，不编答案
    _res0 = SA.SearchActionAdapter("帮我搜索郑州天气", context={
        "kar_acquire": _kar, "controller_deep_search": _ctrl}).run()
    assert _res0["status"] == "truthful_gap" and _res0["evidence"] == []
    assert _res0["gap"].startswith("外搜暂不可用，已降级本地检索;local_no_result")
    # 3) 搜索源全部熔断 → 直接跳过外搜调用，降级本地
    _poison_calls = []
    def _poison(q):
        _poison_calls.append(q)
        raise AssertionError("external must not run when all sources open")

    _hosts = SA._m49444_search_source_hosts()
    assert _hosts, "domestic search hosts required"
    monkeypatch.setattr(SG, "m49444_search_circuit_stats",
                        lambda: {"enabled": True,
                                 "circuit_open_hosts": sorted(_hosts)})
    _res2 = SA.SearchActionAdapter("帮我搜索郑州天气", context={
        "kar_acquire": _poison, "controller_deep_search": _poison,
        "knowledge_retrieve": lambda q: "本地检索：郑州多云"}).run()
    assert _poison_calls == []
    assert _res2["status"] == "ok" and _res2["evidence"]
    assert "外搜暂不可用，已降级本地检索" in _res2["gap"]
    # 4) PulseKnowledgeRetriever 复用路径（fake 实例方法只读）
    _fake_kr = SimpleNamespace(retrieve_by_path_fuzzy_match=lambda q: "检索器本地命中内容")
    _res3 = SA.SearchActionAdapter("帮我搜索郑州天气", context={
        "kar_acquire": _kar, "controller_deep_search": _ctrl,
        "knowledge_retriever": _fake_kr}).run()
    assert _res3["status"] == "ok" and _res3["evidence"][0]["summary"] == "检索器本地命中内容"
    # 5) ActionDispatcher 集成：external_search 降级本地（WP-3+W4 开关）
    monkeypatch.setattr(SG, "m49444_search_circuit_stats",
                        lambda: {"enabled": True, "circuit_open_hosts": []})
    monkeypatch.setattr(config, "ENABLE_M49432_SEARCH_ACTION", True, raising=False)
    _f = _frame()
    _p = CP.build_shadow_plan(_f)
    _ad = AD.dispatch(_f, _p, "cid-444-deg", context={
        "question": "帮我搜索一下郑州今天的天气怎么样",
        "kar_acquire": _kar, "controller_deep_search": _ctrl,
        "knowledge_retrieve": lambda q: "本地知识：郑州多云",
    })
    assert AD.validate_action_result(_ad) == (True, "")
    assert _ad["status"] == "ok" and _ad["evidence"]
    assert _ad["evidence"][0]["source"] == "local_knowledge_retrieve"
    assert _ad["external_unverified"] is True
    assert "外搜暂不可用，已降级本地检索" in _ad["gap"]
