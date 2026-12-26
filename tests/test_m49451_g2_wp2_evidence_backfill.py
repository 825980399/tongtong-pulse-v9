# -*- coding: utf-8 -*-
"""493.451 A164 G2-WP2：证据置信度回填纯函数 + 同步接线单测。"""
from __future__ import annotations

import ast
import copy
import json
import os
import sys
from types import SimpleNamespace

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus import capability_plan as CP
from nucleus import confidence_backfill as CB
from nucleus import dialogue_process_trace as TR
from nucleus import semantic_frame_v2 as SF
from organs.brain.PulseInnerWorld import PulseInnerWorld

_MODULE = os.path.join(_ROOT, "nucleus", "confidence_backfill.py")


def _mk_frame(exec_conf=1.0, uncertainties=(), *, evidence_needs=None,
              intent_conf=0.8, goal_action="local_knowledge_retrieve",
              capability_id="local_knowledge_retrieve", cid="cid-451",
              now=1790000000.0):
    f = SF.build_semantic_frame(
        raw_text="最近成长学习记录", cid=cid,
        classification={"intent_type": "知识查询",
                        "suggested_method": "knowledge_retrieve",
                        "knowledge_paths": ["/知识"], "confidence": intent_conf,
                        "semantic_mapping_version": "v2_1_20261224"},
        now=now, schema_version=SF.SCHEMA_VERSION_V21,
        goal_action=goal_action,
        slots={k: "" for k in SF.SLOT_KEYS},
        intent={"qica_raw": "知识查询", "mapped": "知识",
                "route_key_8": "知识", "source": "local"},
        executor={"capability_id": capability_id,
                  "provider": CP.PROVIDERS.get(capability_id, "multi_step:plan"),
                  "mode": "read", "read_only": True},
        confidences={"intent_confidence": intent_conf,
                     "evidence_confidence": 0.0,
                     "execution_confidence": float(exec_conf)},
        uncertainties=list(uncertainties),
    )
    if evidence_needs is not None:
        f["evidence_needs"] = copy.deepcopy(evidence_needs)
    assert SF.validate_semantic_frame(f) == (True, ""), SF.validate_semantic_frame(f)
    return f


def _ev(eid, unverified=False, source="local_knowledge_retrieve"):
    return {"id": eid, "source": source, "summary": f"证据 {eid}",
            "unverified": bool(unverified)}


def _ar(frame, status="ok", gap="", evidence=None, *, external_unverified=False,
        plan_id=None, goal_id=None, frame_id=None):
    return {
        "schema_version": "action_result_v1",
        "frame_id": frame["frame_id"] if frame_id is None else frame_id,
        "plan_id": ("cp_" + frame["frame_id"]) if plan_id is None else plan_id,
        "goal_id": (frame["goals"][0]["goal_id"] if goal_id is None else goal_id),
        "capability_id": "local_knowledge_retrieve",
        "provider": "pulse_knowledge_retriever:retrieve",
        "status": status,
        "evidence": list(evidence or []),
        "gap": gap,
        "external_unverified": bool(external_unverified),
        "elapsed_ms": 0.0,
    }


# ================================================================ T01
def test_t01_switches_defaults_and_module_purity():
    assert config.ENABLE_M49448_EVIDENCE_BACKFILL is False
    assert config.M49448_EVIDENCE_VERIFIED_WEIGHT == 1.0
    assert config.M49448_EVIDENCE_UNVERIFIED_WEIGHT == 0.0
    assert not hasattr(config, "M49448_EVIDENCE_MIN")
    assert CB.DEFAULT_VERIFIED_WEIGHT == 1.0
    assert CB.DEFAULT_UNVERIFIED_WEIGHT == 0.0
    src = open(_MODULE, encoding="utf-8").read()
    tree = ast.parse(src)
    roots = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(a.name.split(".", 1)[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            roots.add(node.module.split(".", 1)[0])
    assert roots == {"__future__", "copy", "hashlib", "math", "nucleus"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert node.module in ("__future__", "nucleus.semantic_frame_v2")
    assert "open(" not in src and "config" not in roots
    assert "print(" not in src
    assert not any(isinstance(n, ast.ExceptHandler) for n in ast.walk(tree))
    raw = open(_MODULE, "rb").read()
    assert raw.count(b"\n") == raw.count(b"\r\n")


# ================================================================ T02
def test_t02_bad_input_and_reconcile_mismatch_copy_only():
    for f, r in ((None, {"frame_id": "sf_x"}), (["x"], {"frame_id": "sf_x"}),
                 ({"frame_id": "sf_x"}, None), ({"frame_id": "sf_x"}, ["y"])):
        out, meta = CB.backfill_frame_confidence(f, r, now=1.0)
        assert out == f
        assert meta == {"gap": "bad_input", "changed": False}
        if isinstance(f, dict):
            assert out is not f
    # frame_id 不一致 / 双方或任一方为空
    base = _mk_frame()
    inputs = [base, _ar(base, evidence=[_ev("k1")])]
    snap = copy.deepcopy(inputs)
    for rfid in ("sf_other00000", ""):
        out, meta = CB.backfill_frame_confidence(
            base, _ar(base, evidence=[_ev("k1")], frame_id=rfid), now=12.0)
        assert out == base and out is not base
        assert meta["gap"] == "frame_mismatch" and meta["changed"] is False
        assert meta["plan_id"] == "cp_" + base["frame_id"]
        assert meta["goal_id"] == base["goals"][0]["goal_id"]
        assert meta["evidence_count"] == 1
        assert meta["backfilled_at"] == 12.0
    # frame 侧 frame_id 为空 → mismatch
    nofid = copy.deepcopy(base)
    nofid["frame_id"] = ""
    out2, meta2 = CB.backfill_frame_confidence(nofid, _ar(base, frame_id=""), now=1.0)
    assert out2 == nofid and meta2["gap"] == "frame_mismatch"
    assert meta2["changed"] is False
    # 入参未被修改
    assert inputs == snap


# ================================================================ T03
def test_t03_evidence_scoring_matrix_and_policy():
    f = _mk_frame(exec_conf=1.0, uncertainties=(), evidence_needs=[])
    cases = [
        ([], None, 0.0, (0, 0)),
        ([_ev("v1")], None, 1.0, (1, 0)),
        ([_ev("u1", unverified=True)], None, 0.0, (0, 1)),
        ([_ev("v1"), _ev("u1", unverified=True)], None, 0.5, (1, 1)),
        ([_ev("v1"), _ev("u1", unverified=True)],
         {"verified_weight": 0.7, "unverified_weight": 0.2}, 0.45, (1, 1)),
        ([_ev("v1"), _ev("u1", unverified=True)],
         {"verified_weight": 0.4}, 0.2, (1, 1)),
        ([{"id": "v2", "source": "s", "summary": "缺 unverified 字段"}],
         None, 1.0, (1, 0)),
    ]
    for evidence, policy, exp_ev, (exp_v, exp_u) in cases:
        out, meta = CB.backfill_frame_confidence(
            f, _ar(f, status="ok", evidence=evidence), policy=policy, now=3.0)
        assert out["confidences"]["evidence_confidence"] == exp_ev, (
            len(evidence), policy, out["confidences"])
        assert meta["evidence_confidence"] == exp_ev
        assert meta["evidence_count"] == len(evidence)
        assert meta["verified_count"] == exp_v
        assert meta["unverified_count"] == exp_u
        assert meta["evidence_ids"] == [e["id"] for e in evidence]
        assert meta["policy_used"] == {
            "verified_weight": (0.7 if policy and "verified_weight" in policy
                                and policy["verified_weight"] == 0.7
                                else (0.4 if policy and "verified_weight" in policy
                                      and policy["verified_weight"] == 0.4 else 1.0)),
            "unverified_weight": (0.2 if policy and policy.get("unverified_weight") == 0.2
                                  else 0.0),
        }
        assert SF.validate_semantic_frame(out) == (True, "")
    # external_unverified 不影响权重（看每条 evidence 的 unverified 布尔）
    out, meta = CB.backfill_frame_confidence(
        f, _ar(f, evidence=[_ev("v1", unverified=False)],
               external_unverified=True), now=1.0)
    assert out["confidences"]["evidence_confidence"] == 1.0
    assert meta["verified_count"] == 1 and meta["unverified_count"] == 0
    # 入参不可变
    assert f["confidences"]["evidence_confidence"] == 0.0


# ================================================================ T04
def test_t04_status_matrix_execution_and_uncertainties():
    # ok 原 0.0 → 1.0 + corrected + 移 executor_unavailable（其它不确定保留）
    f0 = _mk_frame(0.0, ["low_intent_conf", "executor_unavailable"], evidence_needs=[])
    out, meta = CB.backfill_frame_confidence(
        f0, _ar(f0, status="ok", evidence=[_ev("v1")]), now=1.0)
    assert out["confidences"]["execution_confidence"] == 1.0
    assert meta["execution_corrected"] is True
    assert "executor_unavailable" not in out["uncertainties"]
    assert out["uncertainties"] == ["low_intent_conf"]
    # ok 原 1.0 保持
    f1 = _mk_frame(1.0, [], evidence_needs=[])
    out, meta = CB.backfill_frame_confidence(
        f1, _ar(f1, status="ok", evidence=[_ev("v1")]), now=1.0)
    assert out["confidences"]["execution_confidence"] == 1.0
    assert meta["execution_corrected"] is False
    # blocked + blocked_readonly_only（含真实 dispatcher 的 :cap 前缀）→ 0 + executor_unavailable
    for gap in ("blocked_readonly_only", "blocked_readonly_only:external_search"):
        fb = _mk_frame(1.0, [], evidence_needs=[])
        out, meta = CB.backfill_frame_confidence(
            fb, _ar(fb, status="blocked", gap=gap, evidence=[]), now=1.0)
        assert out["confidences"]["execution_confidence"] == 0.0
        assert "executor_unavailable" in out["uncertainties"]
        assert meta["execution_corrected"] is False
        assert SF.validate_semantic_frame(out) == (True, "")
    # unsupported + provider_missing / executor_unavailable → 0 + executor_unavailable
    for gap in ("provider_missing", "executor_unavailable"):
        fu = _mk_frame(1.0, [], evidence_needs=[])
        out, _m = CB.backfill_frame_confidence(
            fu, _ar(fu, status="unsupported", gap=gap, evidence=[]), now=1.0)
        assert out["confidences"]["execution_confidence"] == 0.0
        assert "executor_unavailable" in out["uncertainties"]
        assert SF.validate_semantic_frame(out) == (True, "")
    # truthful_gap → exec 不变、ev 0、加 evidence_insufficient（即使 evidence 非空）
    ft = _mk_frame(1.0, [], evidence_needs=[])
    out, meta = CB.backfill_frame_confidence(
        ft, _ar(ft, status="truthful_gap", gap="empty_evidence",
                evidence=[_ev("v1")]), now=1.0)
    assert out["confidences"]["execution_confidence"] == 1.0
    assert out["confidences"]["evidence_confidence"] == 0.0
    assert out["uncertainties"] == ["evidence_insufficient"]
    assert meta["execution_corrected"] is False
    # needs_clarify：exec 不动、不加 evidence_insufficient（即使 needs 非空且空证据）
    fc = _mk_frame(1.0, [], evidence_needs=None)
    out, meta = CB.backfill_frame_confidence(
        fc, _ar(fc, status="needs_clarify", gap="clarify_required", evidence=[]),
        now=1.0)
    assert out["confidences"]["execution_confidence"] == 1.0
    assert out["uncertainties"] == []
    assert meta["changed"] is False and "evidence_insufficient" not in out["uncertainties"]
    # error：exec 不动、不加 evidence_insufficient
    fe = _mk_frame(1.0, [], evidence_needs=None)
    out, meta = CB.backfill_frame_confidence(
        fe, _ar(fe, status="error", gap="dispatch_error:RuntimeError", evidence=[]),
        now=1.0)
    assert out["confidences"]["execution_confidence"] == 1.0
    assert out["uncertainties"] == [] and meta["changed"] is False
    # 空 evidence 且 evidence_needs 非空 → evidence_insufficient；空 needs 且非 truth → 不加
    fn = _mk_frame(1.0, [], evidence_needs=None)
    assert fn["evidence_needs"], fn["evidence_needs"]
    out, meta = CB.backfill_frame_confidence(
        fn, _ar(fn, status="unsupported", gap="adapter_missing:x", evidence=[]), now=1.0)
    assert "evidence_insufficient" in out["uncertainties"]
    assert meta["changed"] is True
    fn2 = _mk_frame(1.0, [], evidence_needs=[])
    out2, meta2 = CB.backfill_frame_confidence(
        fn2, _ar(fn2, status="unsupported", gap="adapter_missing:x", evidence=[]),
        now=1.0)
    assert "evidence_insufficient" not in out2["uncertainties"]
    assert meta2["changed"] is False
    # 有 evidence 保留旧 evidence_insufficient（不删）
    fp = _mk_frame(1.0, ["evidence_insufficient"], evidence_needs=[])
    out, _m = CB.backfill_frame_confidence(
        fp, _ar(fp, status="ok", evidence=[_ev("v1")]), now=1.0)
    assert out["uncertainties"] == ["evidence_insufficient"]
    assert out["confidences"]["evidence_confidence"] == 1.0


# ================================================================ T05
def test_t05_iff_relation_and_schema_preserved():
    cases = [
        ("ok", "", [_ev("v1")]),
        ("blocked", "blocked_readonly_only:external_search", []),
        ("unsupported", "provider_missing", []),
        ("truthful_gap", "empty_evidence", []),
        ("needs_clarify", "clarify_required", []),
        ("error", "dispatch_error:ValueError", []),
        ("unsupported", "adapter_missing:legs_learn_log", []),
    ]
    for status, gap, evidence in cases:
        for old_exec, old_unc in ((0.0, ["executor_unavailable"]), (1.0, [])):
            f = _mk_frame(old_exec, old_unc, evidence_needs=[])
            out, meta = CB.backfill_frame_confidence(
                f, _ar(f, status=status, gap=gap, evidence=evidence), now=5.0)
            assert SF.validate_semantic_frame(out) == (True, ""), (status, gap, out)
            assert out["schema_version"] == SF.SCHEMA_VERSION_V21
            assert out["schema_version"] == f["schema_version"]
            confs = out["confidences"]
            assert set(confs) == {
                "intent_confidence", "evidence_confidence", "execution_confidence"}
            assert all(isinstance(v, float) and 0.0 <= v <= 1.0
                       for v in confs.values())
            assert confs["intent_confidence"] == f["confidences"]["intent_confidence"]
            for k in ("frame_id", "goal_action", "intent", "executor",
                      "evidence_needs", "compat", "raw_text", "cid"):
                assert out.get(k) == f.get(k), (status, k)
            assert meta["backfill_key"] and len(meta["backfill_key"]) == 16
            # 充要关系：execution_confidence == 0.0 ⇔ executor_unavailable ∈ uncertainties
            assert (confs["execution_confidence"] == 0.0) == (
                "executor_unavailable" in out["uncertainties"]), (status, old_exec, out)


# ================================================================ T06
def test_t06_idempotent_key_and_meta_contract():
    f = _mk_frame(0.0, ["executor_unavailable"], evidence_needs=[])
    r = _ar(f, status="ok", evidence=[_ev("k1")], external_unverified=False)
    snap_f, snap_r = copy.deepcopy(f), copy.deepcopy(r)
    f1, m1 = CB.backfill_frame_confidence(f, r, now=99.0)
    f2, m2 = CB.backfill_frame_confidence(f, r, now=99.0)
    assert f1 == f2 and m1 == m2
    assert f == snap_f and r == snap_r
    keys = {
        "changed", "backfill_key", "frame_id", "plan_id", "goal_id", "status",
        "gap", "evidence_count", "verified_count", "unverified_count",
        "evidence_ids", "evidence_confidence", "execution_confidence",
        "execution_corrected", "policy_used", "backfilled_at",
    }
    assert set(m1) == keys
    assert m1["changed"] is True and m1["execution_corrected"] is True
    assert m1["status"] == "ok" and m1["gap"] == ""
    assert m1["evidence_ids"] == ["k1"]
    assert m1["backfilled_at"] == 99.0
    assert m1["policy_used"] == {"verified_weight": 1.0, "unverified_weight": 0.0}
    # key 对 status/evidence_ids/external_unverified 敏感且 16 位 hex
    import hashlib
    _src = "|".join([f["frame_id"], r["plan_id"], r["goal_id"], "ok", "k1", "False"])
    assert m1["backfill_key"] == hashlib.sha256(_src.encode()).hexdigest()[:16]
    _f3, m3 = CB.backfill_frame_confidence(
        f, _ar(f, status="ok", evidence=[_ev("k1")], external_unverified=True), now=99.0)
    assert m3["backfill_key"] != m1["backfill_key"]
    _f4, m4 = CB.backfill_frame_confidence(
        f, _ar(f, status="truthful_gap", gap="empty_evidence", evidence=[]), now=99.0)
    assert m4["backfill_key"] != m1["backfill_key"]


# ================================================================ T07
def _trace_rows(cid):
    path = TR.out_path()
    if not os.path.isfile(path):
        return []
    rows = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                row = json.loads(line)
                if row.get("correlation_id") == cid:
                    rows.append(row)
    return rows


def _mk_iw():
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw.logs = []
    iw._log = lambda lvl, msg, *a, **k: iw.logs.append(str(msg))
    iw._knowledge_retrieve = lambda _q: "成长记录：已学习 3 条知识"
    iw._get_self_inspector = lambda: None
    iw.node_pool = None
    return iw


def test_t07_observe_wiring_switch_on_payload_and_trace(tmp_path, monkeypatch):
    monkeypatch.setenv("M426_TRACE_ROOT", str(tmp_path))
    monkeypatch.setattr(config, "ENABLE_M426_DIALOGUE_TRACE", True, raising=False)
    monkeypatch.setattr(config, "ENABLE_M49432_ACTION_DISPATCH", True, raising=False)
    monkeypatch.setattr(config, "ENABLE_M49448_EVIDENCE_BACKFILL", True, raising=False)
    assert config.M49448_EVIDENCE_VERIFIED_WEIGHT == 1.0
    assert config.M49448_EVIDENCE_UNVERIFIED_WEIGHT == 0.0
    iw = _mk_iw()
    f = _mk_frame(0.0, ["executor_unavailable"], evidence_needs=[])
    cid = "cid-451-on"
    payload = {"correlation_id": cid, "semantic_frame": f}
    TR._pending.clear()
    TR.begin(cid, "最近成长学习记录", "小林")
    ctx = SimpleNamespace(correlation_id=cid, question="最近成长学习记录",
                          payload=payload)
    iw._m49437_action_observe(ctx, payload)
    fin = TR.finish(cid, method="knowledge_retrieve", answer_preview="答")
    assert fin is not None
    # payload 帧被回填后副本替换；原帧不变
    pf = payload["semantic_frame"]
    assert isinstance(pf, dict) and pf is not f and pf != f
    assert f["confidences"]["execution_confidence"] == 0.0
    assert f["uncertainties"] == ["executor_unavailable"]
    assert pf["confidences"]["evidence_confidence"] == 1.0
    assert pf["confidences"]["execution_confidence"] == 1.0
    assert "executor_unavailable" not in pf["uncertainties"]
    assert SF.validate_semantic_frame(pf) == (True, "")
    # trace 三键（上游有值 + 下游收到）
    row = _trace_rows(cid)[-1]
    assert row["action_status"] == "ok"
    assert row["evidence_confidence"] == 1.0
    assert row["execution_confidence"] == 1.0
    assert row["evidence_count"] == 1
    assert row["frame_id"] == f["frame_id"]
    assert row["evidence_ids"] and row["evidence_ids"][0].startswith("knowledge:")
    # DEBUG log 一行 [493.451][G2-WP2]
    assert any("[493.451][G2-WP2] backfill" in x and f["frame_id"] in x
               and "status=ok" in x and "n=1" in x for x in iw.logs), iw.logs


def test_t08_observe_wiring_switch_off_zero_change(tmp_path, monkeypatch):
    monkeypatch.setenv("M426_TRACE_ROOT", str(tmp_path))
    monkeypatch.setattr(config, "ENABLE_M426_DIALOGUE_TRACE", True, raising=False)
    monkeypatch.setattr(config, "ENABLE_M49432_ACTION_DISPATCH", True, raising=False)
    monkeypatch.setattr(config, "ENABLE_M49448_EVIDENCE_BACKFILL", False, raising=False)
    iw = _mk_iw()
    f = _mk_frame(0.0, ["executor_unavailable"], evidence_needs=[])
    cid = "cid-451-off"
    payload = {"correlation_id": cid, "semantic_frame": f}
    TR._pending.clear()
    TR.begin(cid, "最近成长学习记录", "小林")
    ctx = SimpleNamespace(correlation_id=cid, question="最近成长学习记录",
                          payload=payload)
    iw._m49437_action_observe(ctx, payload)
    fin = TR.finish(cid, method="knowledge_retrieve", answer_preview="答")
    assert fin is not None
    # 开关关：payload 帧原物不变、原帧未被回填、trace 无新 key、无 493.451 log
    assert payload["semantic_frame"] is f
    assert f["confidences"]["evidence_confidence"] == 0.0
    assert f["confidences"]["execution_confidence"] == 0.0
    assert f["uncertainties"] == ["executor_unavailable"]
    row = _trace_rows(cid)[-1]
    assert row["action_status"] == "ok"
    assert "evidence_confidence" not in row
    assert "execution_confidence" not in row
    assert row.get("evidence_count") is None
    assert not any("[493.451]" in x for x in iw.logs)
