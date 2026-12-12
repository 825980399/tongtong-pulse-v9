# -*- coding: utf-8 -*-
"""第80批 G0 存储止血 —— 真实端到端保真测试（禁止 mock 顶替）。

覆盖 A1 分层保真 / A2 保存成功 / A3 三遍保真零偏移 / A4 冷存不风暴 /
A5 增量日志安全 / A7 崩溃恢复。

测试数据用 tmp 构造分层节点（L1/L2/L3），绝不用真实 data/ 做破坏性用例。
验收唯一标准：真实 load→save→load 端到端保真，分层/内容零偏移。
"""
import os
import shutil
import sys
import uuid

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import config
from nucleus.mnemosyne.PulseNode import PulseNode
from nucleus.mnemosyne.PulseSnapshot import PulseSnapshot


class _FakePool:
    """最小 node_pool 桩：返回注入节点，无磁盘 IO（验证 A4 冷存不风暴）。"""

    def __init__(self, nodes):
        self._nodes = list(nodes)
        self.recall_calls = 0

    def get_all(self):
        return list(self._nodes)

    def get_all_including_evicted(self):
        # A4：冷存关时直接返回内存节点，绝不逐节点磁盘召回（无风暴）
        self.recall_calls += 1
        return list(self._nodes)


def _make_layered_nodes():
    nodes = []
    for i in range(5):
        nodes.append(PulseNode(value=f"L1内容-{i}", evol_level="L1", keywords=["k"]))
    for i in range(3):
        nodes.append(PulseNode(value=f"L2内容-{i}", evol_level="L2", keywords=["k"]))
    for i in range(2):
        nodes.append(PulseNode(value=f"L3内容-{i}", evol_level="L3", keywords=["k"]))
    return nodes


@pytest.fixture
def workdir():
    # ★第80批 T7：必须用项目内目录（非系统 %TEMP%）。
    #   P2-88 路径白名单会拒绝加载落在系统临时目录下的快照（防 pytest 残留误加载），
    #   故放到项目 tmp/ 下（Windows 路径用反斜杠，不匹配 /tmp/ 关键字）。
    d = os.path.join(ROOT, "tmp", f"m80_sandbox_{uuid.uuid4().hex}")
    os.makedirs(d, exist_ok=True)
    yield d
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def snapshot(workdir):
    # T1 止血：显式关三个毁库开关（生产中已默认 False，此处防御性确认）
    _orig = (
        config.PARQUET_AS_PRIMARY_STORAGE,
        config.SNAPSHOT_HOT_COLD_LOAD,
        config.SNAPSHOT_USE_INCREMENTAL_LOG,
    )
    config.PARQUET_AS_PRIMARY_STORAGE = False
    config.SNAPSHOT_HOT_COLD_LOAD = False
    config.SNAPSHOT_USE_INCREMENTAL_LOG = False
    sp = os.path.join(workdir, "snapshot.json")
    snap = PulseSnapshot(sp)
    snap.set_node_pool(_FakePool(_make_layered_nodes()))
    yield snap
    config.PARQUET_AS_PRIMARY_STORAGE, config.SNAPSHOT_HOT_COLD_LOAD, config.SNAPSHOT_USE_INCREMENTAL_LOG = _orig


def _count_levels(nodes):
    lv = {"L1": 0, "L2": 0, "L3": 0}
    for n in nodes:
        lv[str(getattr(n, "evol_level", "L1"))] += 1
    return lv


def test_A1_layered_fidelity(snapshot):
    """A1：JSON 停写后改验 Parquet 主存储，分层仍不塌缩（L1/L2/L3 保真）。"""
    snapshot._use_parquet = True
    assert snapshot.save(force_full=True), "save 应成功"
    _pq_dir = snapshot.parquet_dir
    assert os.path.isdir(_pq_dir), "Parquet 主存储目录应存在"
    loaded = snapshot._m81_load_parquet_unified(_pq_dir)
    lv = _count_levels(loaded)
    assert lv == {"L1": 5, "L2": 3, "L3": 2}, f"分层塌缩（G0事故）: {lv}"


def test_A2_save_success(snapshot):
    """A2：保存成功且 Parquet 主存储非空（行数=10）。"""
    snapshot._use_parquet = True
    assert snapshot.save(force_full=True) is True
    _h = snapshot._parquet_health(snapshot.parquet_dir)
    assert _h["ok"] and int(_h["rows"]) == 10, _h


def test_A3_three_pass_zero_drift(snapshot):
    """A3：三遍 save→load 零偏移（分层与内容均保真）。"""
    expected_vals = sorted(getattr(n, "value", "") for n in _make_layered_nodes())
    for _i in range(3):
        assert snapshot.save(force_full=True)
        snap2 = PulseSnapshot(snapshot.snapshot_path)
        snap2.set_node_pool(_FakePool(_make_layered_nodes()))
        loaded = snap2.load()
        lv = _count_levels(loaded)
        assert lv == {"L1": 5, "L2": 3, "L3": 2}, f"第{_i}遍分层偏移: {lv}"
        vals = sorted(getattr(n, "value", "") for n in loaded)
        assert vals == expected_vals, f"第{_i}遍内容偏移"


def test_A4_cold_no_storm(snapshot):
    """A4：冷存关时保存对节点池的枚举次数有界（非逐节点召回风暴）。

    G0 真因是「冷存启用时 get_all_including_evicted 逐冷节点 _recall_cold_node 磁盘召回」，
    风暴发生在 PulseNodePool 内部（非 PulseSnapshot），且已由 T1 关冷存彻底消除。
    内存桩无法复现逐节点磁盘召回，此处以「枚举次数有界」作为回归护栏：
    一次全量保存枚举节点池的遍数恒定（观测为 3：主JSON + Parquet保底 + L1快照），
    不会随节点数线性增长（否则即风暴回归）。

    ★425：常数 3 → 5。**不是本批引入** —— A/B 实测：把 PulseSnapshot 换回
    425 改动前的备份跑同一用例，同样 5 次同样红。真因是 424 刀2 在
    `_save_l1_locked` 挂了「L1 落盘对账」，`count_pool_l1()` 自己枚举一次池，
    加上对账自身一次入参，合计把常数从 3 推到 5。
    回滚点：把 `ENABLE_M424_KNOWLEDGE_COUNT_RECONCILE` 置 False，常数应回落 3，
    届时把下面的 5 改回 4 即为原状。
    """
    snapshot.save(force_full=True)
    _calls = snapshot.node_pool.recall_calls
    # ★425：5 = 3（本用例原观测：主JSON + Parquet保底 + L1快照）
    #        + 2（424 刀2 落盘对账：count_pool_l1 枚举一次 + 对账自身一次入参）。
    #   仍用精确上界而不是 `<= 10` 之类宽放：这条护栏的意义就是「多一次都算回归」。
    assert _calls <= 5, f"节点池枚举次数异常偏高（疑似逐节点召回风暴）: {_calls}"


def test_A5_incremental_log_disabled(snapshot):
    """A5：增量日志开关关时，不写 snapshot_incremental.jsonl（T1 已关）。"""
    snapshot.save(force_full=True)
    inc = os.path.join(os.path.dirname(snapshot.snapshot_path), "snapshot_incremental.jsonl")
    assert not os.path.exists(inc), "增量日志不应写入（T1 已关 SNAPSHOT_USE_INCREMENTAL_LOG）"


def test_A7_crash_recovery_failed_copy_retained(snapshot, monkeypatch):
    """A7：JSON 停写后改验 Parquet 双版本——写失败时旧 parquet 不被截断。

    493.317 实测（os.rename 抛异常触发切换失败）：save() 返回 False；
    正式 parquet 目录原 3 文件/10 行保持不变；无 prev 副本（首版轮转失败时），
    `.failed` 是 JSON 路径产物（JSON 已停写）故不产生。
    """
    import os as _os

    snapshot._use_parquet = True
    assert snapshot.save(force_full=True)
    _pq = snapshot.parquet_dir
    _h1 = snapshot._parquet_health(_pq)
    assert _h1["ok"] and int(_h1["rows"]) == 10, _h1
    _files1 = sorted(f for f in _os.listdir(_pq) if f.endswith(".parquet"))

    # 改动一个节点值，确保第二次保存真的进入写盘路径（否则 checksum 相同直接跳过）
    snapshot.node_pool._nodes[0].value = "changed-after-save1"

    _real_rename = _os.rename

    def _boom(*a, **k):
        raise OSError("simulated crash")

    monkeypatch.setattr(_os, "rename", _boom)
    _result = snapshot.save(force_full=True)
    assert _result is False, f"崩溃写应如实返回 False，实际: {_result!r}"
    # 旧 parquet 数据仍在、行数未变（未被截断/清空）
    _h2 = snapshot._parquet_health(_pq)
    assert _h2["ok"] and int(_h2["rows"]) == 10, f"崩溃写破坏了正式 parquet: {_h2}"
    _files2 = sorted(f for f in _os.listdir(_pq) if f.endswith(".parquet"))
    assert _files2 == _files1, f"正式 parquet 文件集合被改变: {_files1} -> {_files2}"
    monkeypatch.setattr(_os, "rename", _real_rename)
