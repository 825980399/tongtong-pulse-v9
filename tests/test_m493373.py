# -*- coding: utf-8 -*-
import time
import pytest
from organs.brain.PulseInnerWorld import PulseInnerWorld
from nucleus.evolution.patch_risk_downgrade import can_downgrade_patch, effective_patch


class _Ctx:
    question = "你的胃是怎么消化食物的？"
    user_name = "小林"
    correlation_id = "cid_493373_exp"
    _question_complexity = 0.4
    _reasoning_start_time = time.time() - 1.2
    empathetic_note = ""
    _memory_context = []
    payload = {"strategy_context": {}}


class _Fake(PulseInnerWorld):
    def __init__(self):
        self._inference_count = 0
        self.logs = []; self.trace_kw = []; self.emits = []; self.cached = []
    def _m456_intent_shadow(self, ctx): return None
    def _log(self, *a, **k): self.logs.append(str(a))
    def _emit(self, et, payload, **kw): self.emits.append((et, payload))
    def _enhance_answer(self, answer, **kw): return answer
    def _cache_inference(self, *a, **k): self.cached.append(a)
    def _trace_inference(self, *a, **k): self.trace_kw.append(k)
    def _m269_lookup_experience(self, q): return self._exp
    def _ir_try_explicit_search(self, ctx): return None
    def _ir_run_detectors(self, ctx): return None
    def _meta_dialog_answer(self, q): return self._meta
    def _contemplative_reason(self, q, direct_only=True): return self._direct


@pytest.mark.parametrize("branch,status", [
    ("experience", "experience_replay"),
    ("meta", "meta_dialog"),
    ("direct", "direct_answer"),
])
def test_m456_three_branches_trace_corr_id(monkeypatch, branch, status):
    import config
    monkeypatch.setattr(config, "ENABLE_M49311_MULTIROUTE", False)
    o = _Fake()
    o._exp = "你的胃是怎么消化食物的→胃通过胃酸和胃蛋白酶分解食物。" if branch == "experience" else None
    o._meta = "我先把问题拆开来看：胃消化依赖胃酸和胃蛋白酶。" if branch == "meta" else None
    o._direct = "胃负责消化，主要通过胃酸与胃蛋白酶分解食物。" if branch == "direct" else None
    ctx = _Ctx()
    r = o._m456_request_core(ctx, {})
    assert r["status"] == status and r["answer"]
    assert o.trace_kw, f"未走到 _trace_inference: {branch}"
    assert o.trace_kw[-1].get("correlation_id") == "cid_493373_exp"


def _code(lines):
    return chr(10).join(lines) + chr(10)


PLAIN_ORIG = _code(["import json", "", "def load(p):", "    return json.load(open(p))"])
CLS_ORIG = _code(["import json", "", "def load(p):", "    return json.load(open(p), cls=CustomParser)"])


def _with_code(load_args):
    return _code(["import json", "", "def load(p):", "    with open(p) as f:",
                  f"        v = json.load(f{load_args})", "    return v"])


def _patch(orig, mod):
    return {"file": "tests/test_m493373_target.py", "original_code": orig, "modified_code": mod}


def test_s11_a_plain_to_cls_rejected():
    mod = _with_code(", cls=CustomParser")
    ok, why = can_downgrade_patch(_patch(PLAIN_ORIG, mod))
    assert ok is False, why
    p, dd, _ = effective_patch(_patch(PLAIN_ORIG, mod))
    assert dd is False and p.get("risk_level") != "低"


def test_s11_b_plain_to_object_pairs_hook_rejected():
    mod = _with_code(", object_pairs_hook=dict")
    ok, why = can_downgrade_patch(_patch(PLAIN_ORIG, mod))
    assert ok is False, why


def test_s11_c_keyword_value_changed_rejected():
    mod = _with_code(", cls=EvilParser")
    ok, why = can_downgrade_patch(_patch(CLS_ORIG, mod))
    assert ok is False, why


def test_s11_d_same_keyword_true_and_plain_positive():
    mod = _with_code(", cls=CustomParser")
    ok, why = can_downgrade_patch(_patch(CLS_ORIG, mod))
    assert ok is True, why
    plain_mod = _with_code("")
    ok2, why2 = can_downgrade_patch(_patch(PLAIN_ORIG, plain_mod))
    assert ok2 is True, why2


def test_s11_read_with_keyword_not_recognized():
    orig = _code(["import io", 'p = open("f")', "v = p.read()"])
    mod = _code(["import io", 'with open("f") as f:', "    v = f.read(10)"])
    ok, why = can_downgrade_patch(_patch(orig, mod))
    assert ok is False, why
