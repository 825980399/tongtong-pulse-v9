# -*- coding: utf-8 -*-
import json, logging, os, time
import pytest
from organs.core.PulseMetricsCollector import PulseMetricsCollector
from organs.core.PulseEmergencyHandler import PulseEmergencyHandler
from nucleus.const import SystemEvent
from organs.brain.PulseSemanticComprehension import PulseSemanticComprehension as P
import nucleus.handler_elapsed as he


def _mc():
    o = PulseMetricsCollector.__new__(PulseMetricsCollector)
    o._m396_explicit_stop = False
    o._m396_last_beat_rx_at = time.time() - 100.0
    o._cached_heartbeat = {"interval": 10.0, "beat_count": 1}
    em = []
    o._emit = lambda et, payload, **kw: em.append((et, payload, kw))
    o._log = lambda *a, **k: None
    return o, em


def test_a119_stall_alarm_dedup_and_normal():
    o, em = _mc()
    o._m364_heartbeat_alarm(); o._m364_heartbeat_alarm()
    assert len(em) == 1
    et, payload, _ = em[0]
    assert et == SystemEvent.ALARM and payload["reason"] == "heartbeat_stall"
    assert payload["gap_s"] > 20 and payload["interval"] == 10.0
    # 下游消费：PulseEmergencyHandler.on_pulse 分派 ALARM
    h = PulseEmergencyHandler.__new__(PulseEmergencyHandler)
    got = []
    h._on_alarm = lambda p: got.append(p) or {"status": "logged"}
    assert h.on_pulse({"event_type": SystemEvent.ALARM, "payload": payload}) == {"status": "logged"}
    assert got and got[0]["reason"] == "heartbeat_stall"
    # 正常搏动态不发
    o._m396_last_beat_rx_at = time.time() - 2.0
    o._m364_heartbeat_alarm()
    assert len(em) == 1


def _sem():
    o = P.__new__(P)
    o._log = lambda *a, **k: None
    o._emit = lambda *a, **k: None
    o._claim_classify_once = lambda cid: True
    o._classify_count = 0; o._confidence_threshold = 0.7
    o._low_confidence_count = 0; o._sample_counter = 0; o._sample_interval = 100; o._sample_count = 0
    o._local_classify = lambda *a, **k: {"intent_type": "知识查询",
        "suggested_method": "knowledge_retrieve", "knowledge_paths": ["/知识"]}
    o._calculate_confidence = lambda lr, c: 0.9
    o._get_intent_enum = lambda: ["知识查询", "一般对话"]
    o._call_llm_for_semantics = lambda c, u: None
    return o


def test_a65_latency_recorded(tmp_path, monkeypatch):
    import config
    from nucleus.data import write_guard as _WG
    # ★493.478 D10：PATH_RESOLVE=True 下跨盘 tmp_path（C:）相对项目根（D:）被 fail-closed
    # 判为生产 data 而拒写；本用例把临时根注入为 project_root（同盘等价夹具），断言不变。
    monkeypatch.setattr(_WG, "project_root", lambda: str(tmp_path))
    monkeypatch.setattr(config, "ENABLE_M486_DIALOG_TRACE", True)
    monkeypatch.setenv("PULSE_DIALOG_LATENCY_DIR", str(tmp_path))
    o = _sem()
    r = o._on_semantic_classify({"content": "请说明一下胃消化食物的具体过程",
                                 "user_name": "小林", "correlation_id": "cid364a"})
    assert r["status"] == "classified" and r["intent_type"] == "知识查询"
    files = list(tmp_path.glob("dialog_latency_*.jsonl"))
    assert files
    rows = [json.loads(x) for x in files[0].read_text(encoding="utf-8").splitlines() if x.strip()]
    ev = [x for x in rows if x.get("cid") == "cid364a" and x.get("event") == "semantic_classify"]
    assert [x["phase"] for x in ev] == ["start", "end"]
    assert ev[1].get("elapsed_ms", -1) >= 0


def test_a127_handler_elapsed_logs_even_on_error(caplog):
    @he.observe("test.event")
    def ok():
        time.sleep(0.02); return 1

    @he.observe("test.error")
    def bad():
        time.sleep(0.02); raise RuntimeError("boom")
    with caplog.at_level(logging.INFO, logger="pulse"):
        assert ok() == 1
        with pytest.raises(RuntimeError):
            bad()
    txt = "\n".join(x.message for x in caplog.records)
    assert "[A127观测] handler_elapsed: test.event" in txt and "elapsed=" in txt
    assert "[A127观测] handler_elapsed: test.error" in txt


def test_a127_three_handlers_decorated():
    from organs.motor.PulseController import PulseController
    from organs.body.PulseLung import PulseLung
    from organs.body.PulseHeart import PulseHeart
    assert hasattr(PulseController._on_open_url, "__wrapped__")
    assert hasattr(PulseLung._on_select_model, "__wrapped__")
    assert hasattr(PulseHeart._on_heartbeat, "__wrapped__")
