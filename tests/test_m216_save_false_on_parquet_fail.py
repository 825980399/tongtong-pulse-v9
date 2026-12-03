# -*- coding: utf-8 -*-
"""★493.216B：Parquet 失败时 save() 返回 False（如实上报）。"""
import os
import tempfile

import config
import nucleus.mnemosyne.PulseSnapshot as PSMOD
from nucleus.mnemosyne.PulseNode import PulseNode
from nucleus.mnemosyne.PulseSnapshot import PulseSnapshot

PSMOD._snapshot_path_whitelist_enabled = lambda: False


class _Pool:
    def __init__(self, nodes):
        self.n = list(nodes)

    def get_all(self):
        return list(self.n)

    def get_all_including_evicted(self):
        return list(self.n)


def _snap(use_parquet=True):
    T = tempfile.mkdtemp(prefix="m216_")
    s = PulseSnapshot(os.path.join(T, "snap.json"))
    s._use_parquet = use_parquet
    s.LOGS = []
    s._log = lambda lv, msg, *a: s.LOGS.append((lv, (msg % a) if a else msg))
    s.node_pool = _Pool([PulseNode(value="v%d" % i, keywords=["k"],
                                   source_organ="t216", evol_level="L1")
                         for i in range(5)])
    return s


def test_1_parquet_fail_returns_false():
    s = _snap()
    s.save_parquet = lambda nodes=None: False
    assert s.save(force_full=True) is False


def test_2_error_log_present():
    s = _snap()
    s.save_parquet = lambda nodes=None: False
    s.save(force_full=True)
    assert any("[493.216C]" in str(m) for _lv, m in s.LOGS), s.LOGS


def test_3_jsonl_not_cleared(monkeypatch):
    monkeypatch.setattr(config, "SNAPSHOT_USE_INCREMENTAL_LOG", True)
    s = _snap()
    _p = s._m67_incremental_log_path()
    os.makedirs(os.path.dirname(_p), exist_ok=True)
    with open(_p, "w", encoding="utf-8") as f:
        f.write('{"keep":1}\n')
    s.save_parquet = lambda nodes=None: False
    assert s.save(force_full=True) is False
    assert os.path.exists(_p), "Parquet 失败必须保留 jsonl（零丢失）"


def test_4_json_only_mode_still_true():
    s = _snap(use_parquet=False)
    assert s.save(force_full=True) is True


def test_5_no_full_save_completed_log():
    s = _snap()
    s.save_parquet = lambda nodes=None: False
    s.save(force_full=True)
    assert not any("全量保存完成" in str(m) for _lv, m in s.LOGS), s.LOGS
