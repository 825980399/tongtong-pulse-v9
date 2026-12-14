# -*- coding: utf-8 -*-
import time
from organs.brain.pulse_inner_world_support import PulseInnerWorldSupportMixin as M
from organs.brain.PulseCortex import PulseCortex


def _sup(text):
    o = M.__new__(M); o._inference_count = 0
    o._log = lambda *a, **k: None
    o._QICA_METHOD_HANDLERS = {"health_check": "_h"}
    o._h = lambda q: text
    return o


def _cortex(iw):
    c = PulseCortex.__new__(PulseCortex); c.inner_world = iw
    c._log = lambda *a, **k: None
    return c


def test_b2_store_and_partial_returns_237():
    o = _sup("长" * 237)
    r = o._execute_qica_method("health_check", "状态如何")
    assert r and r["answer"]
    assert o._m346_b2_result["answer"] == "长" * 237
    p = _cortex(o)._m27_partial_of("状态如何")
    assert len(p.get("answer", "")) == 237 and p.get("rounds") == 1


def test_short_b2_not_stored():
    o = _sup("短" * 12)
    o._execute_qica_method("health_check", "状态如何")
    assert o.get_b2_adopted("状态如何") == {}


def test_old_partial_would_be_empty():
    class IW:
        def get_partial_deep_answer(self, q):
            return {}
    assert _cortex(IW())._m27_partial_of("状态如何") == {}


def test_no_b2_falls_back_deep_partial():
    class IW:
        def get_partial_deep_answer(self, q):
            return {"answer": "深" * 30, "rounds": 2}
    p = _cortex(IW())._m27_partial_of("x")
    assert p["rounds"] == 2


def test_no_cid_no_crash():
    assert _cortex(None)._m27_partial_of("x") == {}


def test_question_mismatch_rejected():
    o = _sup("长" * 237); o._execute_qica_method("health_check", "完全不同的问题")
    assert o.get_b2_adopted("另一个问题") == {}


def test_expired_b2_rejected():
    o = _sup("长" * 237); o._execute_qica_method("health_check", "q")
    o._m346_b2_result["ts"] = time.time() - 700
    assert o.get_b2_adopted("q") == {}


def test_dedup_same_question_returns_single():
    o = _sup("长" * 237); o._execute_qica_method("health_check", "q")
    assert o.get_b2_adopted("q")["answer"] == o.get_b2_adopted("q")["answer"]
