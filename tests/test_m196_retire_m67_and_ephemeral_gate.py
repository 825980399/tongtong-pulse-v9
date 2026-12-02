# -*- coding: utf-8 -*-
"""★493.196：m67 退役门 + 首存 ephemeral 门 + 183 WAL 隔离 + 队列溢出回灌。"""
import json
import os
import queue

import config
import nucleus.mnemosyne.PulseSnapshot as ps_mod
from nucleus.mnemosyne.PulseNode import PulseNode
from nucleus.mnemosyne.PulseSnapshot import PulseSnapshot
from nucleus.semantic import AsyncEncodeQueue as aeq_mod
from nucleus.semantic.AsyncEncodeQueue import AsyncEncodeQueue

ps_mod._snapshot_path_whitelist_enabled = lambda: False


class _Pool:
    def __init__(self, nodes):
        self.n = list(nodes)

    def get_all(self):
        return list(self.n)

    def get_all_including_evicted(self):
        return list(self.n)


def _snap(tmp_path):
    s = PulseSnapshot(str(tmp_path / "snap.json"))
    s._use_parquet = False
    return s


def test_1_json_off_reason(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "SNAPSHOT_SAVE_JSON_BACKUP", False)
    ok, why = ps_mod._m67_incremental_supported(str(tmp_path / "absent.json"))
    assert (ok, why) == (False, "json_backup_off")


def test_2_json_on_ok(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "SNAPSHOT_SAVE_JSON_BACKUP", True)
    p = tmp_path / "snap.json"
    p.write_text("{}", encoding="utf-8")
    assert ps_mod._m67_incremental_supported(str(p)) == (True, "ok")


def test_3_save_logs_skip_reason(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(config, "SNAPSHOT_SAVE_JSON_BACKUP", False)
    ps_mod._M196_LAST_M67_SKIP_STATE[0] = ""
    s = _snap(tmp_path)
    s.node_pool = _Pool([PulseNode(value="v", keywords=["k"], source_organ="t196",
                                  evol_level="L1")])
    logs = []
    s._log = lambda lv, msg: logs.append(str(msg))
    assert s._save_locked() is True
    assert any("skip_reason=json_backup_off" in m for m in logs), logs


def test_4_loaded_l1_not_ephemeral(tmp_path):
    s = _snap(tmp_path)
    n = PulseNode(value="遗留L1正文", keywords=["k"], source_organ="t196", evol_level="L1")
    n.ephemeral = True
    s.l1_snapshot_path = str(tmp_path / "l1.json")
    with open(s.l1_snapshot_path, "w", encoding="utf-8") as f:
        json.dump({"nodes": [n.to_dict()]}, f, ensure_ascii=False)
    got = s.load_l1()
    assert len(got) == 1
    assert got[0].ephemeral is False


def test_5_m183_wal_untouched_by_m67_clear(tmp_path):
    s = _snap(tmp_path)
    m67 = tmp_path / "snapshot_incremental.jsonl"
    m183 = tmp_path / "snapshot_incremental_m183.jsonl"
    m67.write_text("x\n", encoding="utf-8")
    m183.write_text("keep-me\n", encoding="utf-8")
    s._m67_incremental_log_path = lambda: str(m67)
    s._m67_clear_incremental_log()
    assert m183.read_text(encoding="utf-8") == "keep-me\n"


def test_6_skip_reason_logged_once(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "SNAPSHOT_SAVE_JSON_BACKUP", False)
    ps_mod._M196_LAST_M67_SKIP_STATE[0] = ""
    s = _snap(tmp_path)
    s.node_pool = _Pool([PulseNode(value="v", keywords=["k"], source_organ="t196",
                                  evol_level="L1")])
    logs = []
    s._log = lambda lv, msg: logs.append(str(msg))
    s._save_locked()
    s._last_saved_checksum = ""          # 强制第二拍继续走保存分支
    s._last_write_time = 0.0
    s._save_locked()
    assert sum(1 for m in logs if "493.196A" in m) == 1, logs


def _queue_stub(full=True):
    q = AsyncEncodeQueue.__new__(AsyncEncodeQueue)
    q._queued_ids = set()
    q._stats = {"submitted": 0, "deduplicated": 0, "rejected_full": 0,
                "encoded": 0, "failed": 0, "batches": 0,
                "last_error": "", "started_at": 0.0}
    import threading
    from collections import deque
    q._lock = threading.RLock()
    q._thread = None
    q._overflow = deque(maxlen=aeq_mod.ASYNC_ENCODE_OVERFLOW_SIZE)
    q._m196_refill_total = 0
    q._m194_drop_cnt = 0
    q._warn_backlog = 10 ** 9
    q._stats = dict(q._stats)

    class _Q:
        maxsize = 3
        full = True

        def qsize(self):
            return 3 if self.full else 0

        def put_nowait(self, item):
            if self.full:
                raise queue.Full
            self.stored = item

        def get(self, timeout=None):
            return None
    qq = _Q()
    q._q = qq
    return q, qq


def test_7_full_goes_to_overflow():
    q, _ = _queue_stub()
    ok = q.submit("node:aaa", "text")
    assert ok is True
    assert q.stats()["overflow_pending"] == 1
    assert q.stats()["dropped_total"] == 0


def test_8_overflow_refilled_when_space():
    q, qq = _queue_stub()
    q.submit("node:aaa", "text")
    assert q.stats()["overflow_pending"] == 1
    qq.full = False
    moved = q._m196_refill_overflow()
    assert moved == 1
    assert q.stats()["overflow_pending"] == 0
