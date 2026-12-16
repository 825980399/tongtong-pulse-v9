# -*- coding: utf-8 -*-
import json, os
from organs.brain.PulseCortex import PulseCortex
from nucleus.evolution.approval_bridge import scope_ok, note_approval_trace


def test_a48_liveness_nonlocal_declared():
    src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "main.py"), encoding="utf-8").read()
    assert "nonlocal _crash_fh, exit_requested, user_quit_requested" in src
    idx = src.index("def _liveness_watchdog")
    assert "exit_requested = True" in src[idx:idx+4000]


def test_a89_already_spoken_pops_without_speak():
    o = PulseCortex.__new__(PulseCortex)
    o._pending_inner_world = {"cid365": {"timestamp": 1}}
    def _trace(*a, **k): return None
    o._m487_dialog_trace = _trace
    r = o._on_inference_result({"correlation_id": "cid365", "already_spoken": True,
                                "answer": "已由采纳即发发出"})
    assert r["status"] == "already_spoken_acked"
    assert "cid365" not in o._pending_inner_world


def test_a121_scope_block_writes_trace(tmp_path):
    p = {"id": "patch_llm_test_ec8a", "file": "organs/body/PulseKidney.py", "risk_level": "高",
         "modified_code": "x = 1", "original_code": "x = 2"}
    ok, why = scope_ok(p)
    assert ok is False and "高" in why
    r = note_approval_trace(p, {"gates": {}, "reason": "scope: " + why}, approved=False,
                            hit=why, scope=why, blocked="scope", root=str(tmp_path))
    tr = tmp_path / "data" / "patches" / "approval_trace.jsonl"
    assert r is not None and tr.exists()
    row = json.loads(tr.read_text(encoding="utf-8").splitlines()[-1])
    assert row["approved"] is False and row["blocked"] == "scope"
