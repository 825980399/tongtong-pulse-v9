# -*- coding: utf-8 -*-
"""★493.210：核心文档保护 + 压缩链删除穿透（purge_cold_index）。"""
import types

from nucleus.mnemosyne.PulseNode import PulseNode
from organs.body.PulseLiver import PulseLiver


class _KAL:
    def __init__(self, l2_nodes=None):
        self.calls = []
        self.added = []
        self.l2_nodes = list(l2_nodes or [])

    def query_nodes(self, evol_level=None, space_path_prefix=None, limit=10):
        return list(self.l2_nodes)

    def add_node(self, node):
        self.added.append(node)

    def remove_node(self, nid, **kw):
        self.calls.append((nid, kw))
        return True


def _liver(kal=None):
    pl = PulseLiver.__new__(PulseLiver)
    pl._kal = kal or _KAL()
    pl.node_pool = types.SimpleNamespace(remove=lambda *a, **k: True)
    pl.knowledge_tree = None
    pl.info_field = None
    pl.pulse_core = None
    pl.snapshot = None
    pl.LOGS = []
    pl._log = lambda lv, msg: pl.LOGS.append(str(msg))
    pl._m209_note_deleted = lambda nid: None
    return pl


def _l1(nid, path):
    n = PulseNode(value="正文", keywords=["k"], space_path=path, evol_level="L1",
                  source_organ="肝")
    n.node_id = nid
    return n


def test_1_core_doc_predicate():
    pl = _liver()
    for p in ("/自我/架构/BLUEPRINT_CONSTITUTION", "/x/LESSONS_LEARNED",
              "/x/框架调用关系全景图", "/x/CODE_STYLE"):
        assert pl._m210_is_core_doc(types.SimpleNamespace(space_path=p))
    assert not pl._m210_is_core_doc(types.SimpleNamespace(space_path="/自我理解/消化"))


def test_2_split_core_docs_filters():
    pl = _liver()
    nodes = [_l1("node:core", "/自我/架构/BLUEPRINT_CONSTITUTION"),
             _l1("node:a", "/自我理解/消化"),
             _l1("node:b", "/自我/架构/器官")]
    keep, core = pl._m210_split_core_docs(nodes)
    assert [n.node_id for n in keep] == ["node:a", "node:b"]
    assert [n.node_id for n in core] == ["node:core"]


def test_3_merged_branch_purges():
    existing = PulseNode(value="已有L2正文", keywords=["ka", "kb", "kc", "kd"], space_path="/p",
                         evol_level="L2", source_organ="肝")
    existing.node_id = "node:l2"
    existing.ephemeral = False
    existing.abstraction = 0.5
    existing.trust_score = 60.0
    kal = _KAL(l2_nodes=[existing])
    pl = _liver(kal)
    pl._last_optimize_time = 0.0
    assert pl._try_merge_duplicate_l2("/p", [_l1("node:s1", "/p")],
                                      ["ka", "kb", "kc", "kx"], ["内容"], "p") is True
    assert any(kw.get("purge_cold_index") is True for _n, kw in kal.calls), kal.calls


def test_4_cleanup_purge_param():
    kal = _KAL()
    pl = _liver(kal)
    n = pl._cleanup_source_l1([_l1("node:c1", "/x"), _l1("node:c2", "/x")],
                              tag="test", purge=True)
    assert n == 2
    assert all(kw.get("purge_cold_index") is True for _i, kw in kal.calls)


def test_5_persist_purges_even_when_ephemeral():
    pl = _liver()
    got = {}
    pl._cleanup_source_l1 = lambda nodes, tag, quiet=False, purge=False: got.update(purge=purge)
    l2 = PulseNode(value="低质摘要", keywords=["k"], evol_level="L2")
    l2.ephemeral = True
    pl._persist_l2_and_cleanup("/p", [_l1("node:x", "/p")], l2)
    # ★493.212A：低质摘要也穿死（否则每轮召回-压缩空转）
    assert got["purge"] is True


def test_6_persist_purges_when_quality_ok():
    pl = _liver()
    got = {}
    pl._cleanup_source_l1 = lambda nodes, tag, quiet=False, purge=False: got.update(purge=purge)
    l2 = PulseNode(value="合格摘要", keywords=["k"], evol_level="L2")
    l2.ephemeral = False
    pl._persist_l2_and_cleanup("/p", [_l1("node:y", "/p")], l2)
    assert got["purge"] is True
