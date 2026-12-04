# -*- coding: utf-8 -*-
"""★493.228：合并时剥离旧正文模板 + v2 真化（只处理 L2/L3）。"""
import types

from nucleus.knowledge_noise_filter import has_template_v228, strip_template_v228
from nucleus.mnemosyne.PulseNode import PulseNode
from nucleus.mnemosyne.PulseNodePool import PulseNodePool
from organs.body.PulseLiver import PulseLiver


def _node(nid, path="/p/q", level="L2", kws=("a", "b"), val="同一段内容", sc=0, tv=""):
    n = PulseNode(value=val, keywords=list(kws), space_path=path,
                  evol_level=level, source_organ="t228")
    n.node_id = nid
    n.source_count = sc
    n.template_version = tv
    return n


def _pool(existing):
    p = PulseNodePool.__new__(PulseNodePool)
    p._hot = {existing.node_id: existing}
    p._warm, p._cold = {}, {}
    p._content_add_total = 0
    p._content_dedup_total = 0
    p._m83_dedup_log_ts = {}
    p._m227a_logged = 0
    p._m228a_logged = 0
    return p


def test_1_strip_fullwidth():
    v, b = strip_template_v228("知识正文（由12条相关知识归纳）")
    assert v == "知识正文" and b is True


def test_2_strip_halfwidth():
    v, b = strip_template_v228("正文(由8条相关知识归纳)")
    assert v == "正文" and b is True


def test_3_strip_noop():
    v, b = strip_template_v228("纯粹正文")
    assert v == "纯粹正文" and b is False


def test_4_has_template_variants():
    assert has_template_v228("正文（由12条相关知识归纳）") is True
    assert has_template_v228("正文（由若干条相关知识归纳）") is True
    assert has_template_v228("干净正文") is False


def test_5_pool_l2_strip_and_v2():
    ex = _node("node:old", val="知识正文（由12条相关知识归纳）")
    p = _pool(ex)
    new = _node("node:new", val="知识正文（由12条相关知识归纳）")
    assert p._try_merge_duplicate(new) is True
    assert ex.value == "知识正文"
    assert ex.template_version == "v2"
    _snap = ex.checksum
    ex._update_checksum()
    assert ex.checksum == _snap


def test_6_pool_l2_clean_value_untouched():
    ex = _node("node:old2", val="干净正文")
    p = _pool(ex)
    new = _node("node:new2", val="干净正文")
    assert p._try_merge_duplicate(new) is True
    assert ex.value == "干净正文"
    assert ex.template_version == "v2"


def test_7_pool_l1_not_processed():
    ex = _node("node:old3", level="L1", val="正文（由12条相关知识归纳）")
    p = _pool(ex)
    new = _node("node:new3", level="L1", val="正文（由12条相关知识归纳）")
    assert p._try_merge_duplicate(new) is True
    assert ex.value == "正文（由12条相关知识归纳）"
    assert ex.template_version == ""


def test_8_pool_non_numeric_template_no_v2():
    ex = _node("node:old4", val="正文（由若干条相关知识归纳）")
    p = _pool(ex)
    new = _node("node:new4", val="正文（由若干条相关知识归纳）")
    assert p._try_merge_duplicate(new) is True
    assert ex.value == "正文（由若干条相关知识归纳）"
    assert ex.template_version == ""


def test_9_liver_l2_strip_and_v2():
    ex = _node("node:l2old", path="/p", level="L2", kws=("ka", "kb", "kc", "kd"),
               val="旧摘要（由11条相关知识归纳）")
    pl = PulseLiver.__new__(PulseLiver)
    pl.node_pool = object()
    pl.info_field = None
    pl.pulse_core = None
    pl.snapshot = None
    pl._last_optimize_time = 0.0
    pl._m227b_logged = 0
    pl._m228b_logged = 0
    pl._log = lambda *a, **k: None
    pl._m209_note_deleted = lambda nid: None
    pl._kal = types.SimpleNamespace(query_nodes=lambda **k: [ex],
                                    remove_node=lambda *a, **k: True)
    new = _node("node:l2new", path="/p", level="L2", kws=("ka", "kb", "kc", "kx"),
                val="旧摘要（由11条相关知识归纳）")
    _batch = [new] * 11
    assert pl._try_merge_duplicate_l2("/p", _batch, ["ka", "kb", "kc", "kx"],
                                      ["内容"], "p") is True
    assert ex.value == "旧摘要"
    assert ex.template_version == "v2"


def test_10_idempotent():
    ex = _node("node:old5", val="干净正文", tv="v2")
    p = _pool(ex)
    new = _node("node:new5", val="干净正文")
    assert p._try_merge_duplicate(new) is True
    assert ex.value == "干净正文"
    assert ex.template_version == "v2"
