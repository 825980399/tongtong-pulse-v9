# -*- coding: utf-8 -*-
"""★493.230：新建/合并 L2 v2 口径统一 + stripped 计数 + R-229-1 首条日志不丢。"""
from nucleus.mnemosyne.PulseNode import PulseNode
from organs.body.PulseLiver import PulseLiver

TPL_OK = "正文中段（由8条相关知识归纳）后续"
TPL_NO = "正文（由若干条相关知识归纳）"


def _nodes(n=3):
    return [PulseNode(value="v%d" % i, keywords=["k1", "k2"], evol_level="L1",
                      source_organ="t230") for i in range(n)]


def _new_liver(summary, logs=None, set_counters=True):
    pl = PulseLiver.__new__(PulseLiver)
    pl.organ_name = "肝"
    pl._log = (lambda level, msg, **k: logs.append(msg)) if logs is not None else (lambda *a, **k: None)
    pl._m226_l2_count = 0
    pl._m229a_total = 0
    pl._m229a_logged = 0
    pl._m229a_stripped = 0
    if set_counters:
        pl._m229a_v2 = 0
        pl._m229a_skip = 0
    pl._collect_group_features = lambda nodes: {
        "all_keywords": ["k1", "k2"], "all_values": ["v"], "total_abstraction": 0.6,
        "quality_nodes": list(nodes)}
    pl._build_l2_summary = lambda *a, **k: summary
    return pl


class _FakeKAL:
    def __init__(self, existing):
        self.existing = existing

    def query_nodes(self, **kwargs):
        return [self.existing]


def _merge_liver(existing_value):
    pl = PulseLiver.__new__(PulseLiver)
    pl.organ_name = "肝"
    pl._log = lambda *a, **k: None
    pl.node_pool = object()
    pl.info_field = None
    pl.pulse_core = None
    pl.snapshot = None
    pl._m209_note_deleted = lambda *a, **k: None
    existing = PulseNode(value=existing_value, keywords=["a", "b", "c", "d"],
                         evol_level="L2", source_organ="t230")
    existing.source_count = 1
    pl._kal = _FakeKAL(existing)
    return pl, existing


def _do_merge(pl):
    return pl._try_merge_duplicate_l2(
        "/p/q", _nodes(), ["a", "b", "c", "x"],
        ["这是一段超过十五个字符的新增实质内容片段"], "q")


def test_new_l2_strippable_gets_v2_and_stripped_count():
    logs = []
    pl = _new_liver(TPL_OK, logs=logs)
    c = pl._build_compress_context("/p/q", _nodes())
    assert c["l2_node"].template_version == "v2"
    assert pl._m229a_stripped == 1
    assert any("stripped=1" in m for m in logs)


def test_new_l2_unstrippable_stays_empty():
    pl = _new_liver(TPL_NO)
    c = pl._build_compress_context("/p/q", _nodes())
    assert c["l2_node"].template_version == ""
    assert pl._m229a_stripped == 0


def test_merge_l2_strippable_gets_v2():
    pl, existing = _merge_liver(TPL_OK)
    assert _do_merge(pl) is True
    assert existing.template_version == "v2"


def test_merge_l2_unstrippable_stays_empty():
    pl, existing = _merge_liver(TPL_NO)
    assert _do_merge(pl) is True
    assert existing.template_version == ""


def test_first_log_without_v2_attr_no_crash():
    logs = []
    pl = _new_liver(TPL_NO, logs=logs, set_counters=False)
    pl._build_compress_context("/p/q", _nodes())
    assert any("total=1 v2=0 skip=1" in m for m in logs)
