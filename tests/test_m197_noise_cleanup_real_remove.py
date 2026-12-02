# -*- coding: utf-8 -*-
"""★493.197：旧噪音节点清理 —— 真删接线 / 标记兜底 / 日志口径。"""
import types

import main as main_mod
from nucleus.mnemosyne.PulseNode import PulseNode
from nucleus.mnemosyne.PulseNodePool import PulseNodePool

_cleanup = main_mod.PulseFramework._cleanup_legacy_noise_nodes


def _node(val, path, nid=None):
    n = PulseNode(value=val, keywords=["k"], space_path=path, evol_level="L1",
                  source_organ="t197")
    if nid:
        n.node_id = nid
    return n


def _real_pool(nodes):
    p = PulseNodePool()
    p._cold_storage_enabled = False
    p.load_batch(nodes)
    return p


def _ns(pool, logs):
    return types.SimpleNamespace(node_pool=pool,
                                 _log=lambda lv, m: logs.append(str(m)))


def _noise_set():
    return [
        _node("普通内容1", "/日常/视频(拼音)"),      # 片段：含 (
        _node("普通内容2", "/A/A"),                  # 重复段
        _node("汉字笔顺说明", "/日常/其他"),          # 搜索噪音
    ]


def test_1_real_remove_cleans_pool_and_indexes():
    noise = _noise_set()
    normal = _node("正常作息知识", "/日常/作息")
    pool = _real_pool(noise + [normal])
    logs = []
    _cleanup(_ns(pool, logs))

    for n in noise:
        assert pool.get(n.node_id) is None, n.node_id
        assert n.node_id not in pool._level_index.get("L1", set())
        _pids = pool._path_index.get(n.space_path)
        assert not _pids or n.node_id not in _pids
    assert pool.get(normal.node_id) is not None


def test_2_log_reports_removed_and_marked():
    pool = _real_pool(_noise_set())
    logs = []
    _cleanup(_ns(pool, logs))
    assert any("真删3个L1节点（标记0个）" in m for m in logs), logs


def test_3_stub_without_remove_marks():
    noise = _node("汉字笔顺", "/x")
    _trust0 = noise.trust_score
    pool = types.SimpleNamespace(query=lambda **kw: [noise],
                                 get=lambda nid: noise)
    pool.__dict__.pop("remove", None)
    logs = []
    _cleanup(_ns(pool, logs))
    assert noise.ephemeral is True
    assert noise.state == "dormant"
    assert noise.trust_score == max(5.0, _trust0 - 30.0)
    assert any("标记1个" in m for m in logs), logs


def test_4_remove_false_marks_and_counts():
    noise = _node("汉字笔顺", "/x")
    pool = types.SimpleNamespace(query=lambda **kw: [noise],
                                 get=lambda nid: noise,
                                 remove=lambda nid: False)
    logs = []
    _cleanup(_ns(pool, logs))
    assert noise.ephemeral is True
    assert any("真删0个L1节点（标记1个）" in m for m in logs), logs


def test_5_no_noise_no_log():
    pool = _real_pool([_node("正常知识", "/日常/作息")])
    logs = []
    _cleanup(_ns(pool, logs))
    assert not any("旧噪音节点清理" in m for m in logs), logs
