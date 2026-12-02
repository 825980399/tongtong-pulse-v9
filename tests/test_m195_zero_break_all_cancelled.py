# -*- coding: utf-8 -*-
"""★493.195B：385刀1 b-lite —— raw/active 分离的 5 条状态机用例。"""
import nucleus.evolution.zero_break_judge as zb


def _reset(monkeypatch, watch=()):
    monkeypatch.setattr(zb, "WATCH_IDS", tuple(watch))
    zb._WATCH_RUNTIME.clear()
    zb._LAST_HEAL_STATE[0] = ""


def test_1_raw_empty_is_no_pending(monkeypatch):
    _reset(monkeypatch)
    r = zb.self_heal_watch([], [], raw_pending_rows=[])
    assert r["state"] == "no_pending", r
    assert r["added"] == ""


def test_2_raw_all_cancelled(monkeypatch):
    _reset(monkeypatch)
    raw = [{"patch_id": "o3_8e68d1dee8982068", "pending_cleared": True}]
    r = zb.self_heal_watch([], [], raw_pending_rows=raw)
    assert r["state"] == "all_cancelled", r
    assert r["added"] == "", r
    assert r["raw_pending_rows"] == 1


def test_3_active_row_in_pending_is_healthy(monkeypatch):
    _reset(monkeypatch, ("o3_x",))
    row = {"patch_id": "o3_x", "status": "pending"}
    r = zb.self_heal_watch([row], [], raw_pending_rows=[row])
    assert r["state"] == "healthy", r
    assert r["added"] == ""


def test_4_non_o3_active_is_no_candidate(monkeypatch):
    _reset(monkeypatch)
    raw = [{"patch_id": "p1", "issue_type": "other"}]
    r = zb.self_heal_watch(list(raw), [], raw_pending_rows=list(raw))
    assert r["state"] == "no_candidate", r
    assert r["added"] == ""


def test_5_same_state_twice_changed_false(monkeypatch):
    _reset(monkeypatch)
    raw = [{"patch_id": "o3_8e68d1dee8982068", "pending_cleared": True}]
    r1 = zb.self_heal_watch([], [], raw_pending_rows=raw)
    r2 = zb.self_heal_watch([], [], raw_pending_rows=raw)
    assert r1["state"] == r2["state"] == "all_cancelled"
    assert r1["changed"] is True
    assert r2["changed"] is False
