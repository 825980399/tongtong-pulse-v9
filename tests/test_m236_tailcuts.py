# -*- coding: utf-8 -*-
"""★493.236：v231 运行期切换 / 空路径兜底 / checksum 联动 / 授权失效释放。"""
import hashlib
import json
import os
import threading
import time

from nucleus.knowledge_noise_filter import has_template_compat, strip_template_compat
from nucleus.mnemosyne.PulseNode import PulseNode
from nucleus.mnemosyne.PulseNodePool import PulseNodePool
from nucleus.mnemosyne.PulseSnapshot import PulseSnapshot


def test_v231_compat_does_not_swallow_unclosed():
    src = "正文（由32条相关知识归纳...后续实质正文"
    new, changed = strip_template_compat(src)
    assert new == src and changed is False
    assert has_template_compat(src) is True


def test_v231_compat_strips_closed():
    new, changed = strip_template_compat("正文（由23条相关知识归纳）")
    assert new == "正文" and changed is True


def test_empty_path_fallback_on_index_add():
    p = PulseNodePool.__new__(PulseNodePool)
    p._lock = threading.RLock()
    p._level_index = {"L1": set(), "L2": set(), "L3": set()}
    p._path_index = {}
    p._index_store = None
    p._total_added = 0
    n = PulseNode(value="v", keywords=["k"], evol_level="L2", space_path="")
    p._update_index_on_add(n)
    assert n.space_path == "/未分类"
    assert "/未分类" in p._path_index


def test_checksum_recompute_matches_formula():
    n = PulseNode(value="旧", keywords=["k"], evol_level="L2")
    n.value = "新"
    n._update_checksum()
    exp = hashlib.sha256(f"{n.node_id}:新:L2:{n.importance}:{n.version}".encode()).hexdigest()[:16]
    assert n.checksum == exp


def test_auth_expired_is_released(tmp_path):
    sp = os.path.join(str(tmp_path), "l1.json")
    with open(sp, "w", encoding="utf-8") as f:
        json.dump({"nodes": [{"node_id": "node:a"}, {"node_id": "node:b"}]}, f)
    s = PulseSnapshot(os.path.join(str(tmp_path), "snap.json"))
    s.l1_snapshot_path = sp
    s._use_parquet = False
    s._log = lambda *a, **k: None
    s._m231c_l1_guard_ids = {"node:a", "node:b"}
    s._m231c_auth_nonce = "N"
    ap = s._m231c_auth_path()
    with open(ap, "w", encoding="utf-8") as f:
        json.dump({"nonce": "N", "created_at": 1.0, "expires_at": 2.0,
                   "base_l1": 2, "expected_l1": 1, "deleted_ids": ["node:b"],
                   "reason": "m198_purge", "consumed_at": None}, f)
    ok, why = s._m231c_authorized_shrink({"node:b"}, {"node:a"})
    assert ok is False and why == "expired"
    _a = json.load(open(ap, encoding="utf-8"))
    assert _a.get("consumed_at") is not None and _a.get("invalidated_reason") == "expired"


# ===== ★493.295 刀6：授权消费回执（不依赖 expected_l1 == 当前 L1 行数）=====
def _m295_make_auth_snap(tmp_path, deleted_ids, expires_at):
    sp = os.path.join(str(tmp_path), "l1.json")
    with open(sp, "w", encoding="utf-8") as f:
        json.dump({"nodes": []}, f)
    s = PulseSnapshot(os.path.join(str(tmp_path), "snap.json"))
    s.l1_snapshot_path = sp
    s._log = lambda *a, **k: None
    s._m231c_auth_nonce = "N"
    ap = s._m231c_auth_path()
    with open(ap, "w", encoding="utf-8") as f:
        json.dump({"nonce": "N", "created_at": time.time() - 10,
                   "expires_at": expires_at, "base_l1": 10, "expected_l1": 7,
                   "deleted_ids": list(deleted_ids),
                   "reason": "m198_purge", "consumed_at": None}, f)
    return s, ap


def test_m295_consume_when_deleted_all_absent(tmp_path):
    s, ap = _m295_make_auth_snap(tmp_path, ["node:a", "node:b"], time.time() + 170)
    s._m295_try_consume_auth({"node:x", "node:y"})
    assert json.load(open(ap, encoding="utf-8")).get("consumed_at") is not None


def test_m295_no_early_consume_when_one_still_in_l1(tmp_path):
    s, ap = _m295_make_auth_snap(tmp_path, ["node:a", "node:b"], time.time() + 170)
    s._m295_try_consume_auth({"node:a", "node:x"})
    assert json.load(open(ap, encoding="utf-8")).get("consumed_at") is None


def test_m295_expired_but_done_is_consumed(tmp_path):
    """★493.297 刀3：做成了就记 consumed，过期与否不再单方面决定语义。"""
    s, ap = _m295_make_auth_snap(tmp_path, ["node:a"], time.time() - 1)
    s._m295_try_consume_auth({"node:x"})
    _a = json.load(open(ap, encoding="utf-8"))
    assert _a.get("consumed_at") is not None and _a.get("invalidated_reason") is None


def test_m295_expired_not_done_archived_with_invalidated_at(tmp_path):
    s, ap = _m295_make_auth_snap(tmp_path, ["node:a"], time.time() - 1)
    s._m295_try_consume_auth({"node:a"})
    with open(ap, encoding="utf-8") as f:
        _a = json.load(f)
    assert _a.get("invalidated_reason") == "expired"
    assert _a.get("invalidated_at") is not None
