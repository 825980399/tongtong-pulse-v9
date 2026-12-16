# -*- coding: utf-8 -*-
"""★493.297 刀3：授权消费"先判做成、再判过期"。"""
from __future__ import annotations

import json
import os
import time

from nucleus.mnemosyne.PulseSnapshot import PulseSnapshot


def _auth_snap(tmp_path, deleted, expires_at):
    sp = os.path.join(str(tmp_path), "l1.json")
    with open(sp, "w", encoding="utf-8") as f:
        json.dump({"nodes": []}, f)
    s = PulseSnapshot(os.path.join(str(tmp_path), "snap.json"))
    s.l1_snapshot_path = sp
    s._log = lambda *a, **k: None
    ap = s._m231c_auth_path()
    with open(ap, "w", encoding="utf-8") as f:
        json.dump({"nonce": "N", "created_at": time.time() - 10,
                   "expires_at": expires_at, "base_l1": 10, "expected_l1": 7,
                   "deleted_ids": list(deleted),
                   "reason": "m198_purge", "consumed_at": None}, f)
    return s, ap


def test_297_done_and_expired_is_consumed(tmp_path):
    s, ap = _auth_snap(tmp_path, ["node:a"], time.time() - 1)
    s._m295_try_consume_auth({"node:x"})
    _a = json.load(open(ap, encoding="utf-8"))
    assert _a.get("consumed_at") is not None and _a.get("invalidated_reason") is None


def test_297_notdone_and_expired_is_archived(tmp_path):
    s, ap = _auth_snap(tmp_path, ["node:a"], time.time() - 1)
    s._m295_try_consume_auth({"node:a"})
    _a = json.load(open(ap, encoding="utf-8"))
    assert _a.get("invalidated_reason") == "expired" and _a.get("consumed_at") is not None


def test_297_notdone_notexpired_no_action(tmp_path):
    s, ap = _auth_snap(tmp_path, ["node:a"], time.time() + 100)
    s._m295_try_consume_auth({"node:a"})
    assert json.load(open(ap, encoding="utf-8")).get("consumed_at") is None


def test_297_done_notexpired_is_consumed(tmp_path):
    s, ap = _auth_snap(tmp_path, ["node:a"], time.time() + 100)
    s._m295_try_consume_auth({"node:x"})
    with open(ap, encoding="utf-8") as f:
        data = json.load(f)
    assert data.get("consumed_at") is not None
