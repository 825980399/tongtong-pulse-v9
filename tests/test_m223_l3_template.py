# -*- coding: utf-8 -*-
"""★493.223C：L3 模板生成端（无「由N条」后缀 / source_count / 双重模板剥离）。"""
import inspect

from organs.body.PulseLiver import PulseLiver


def _pl():
    pl = PulseLiver.__new__(PulseLiver)
    pl._log = lambda *a, **k: None
    return pl


def test_1_no_count_suffix():
    c = _pl()._m223_build_concept("路径", "实质内容", "kw")
    assert "（由" not in c and "条认知融合而成" not in c
    assert c.startswith("[路径] 实质内容")


def test_2_fallback_no_template():
    c = _pl()._m223_build_concept("路径", "", "kw")
    assert "由" not in c and "条" not in c


def test_3_double_template_stripped():
    c = _pl()._m223_build_concept("路径", "正文（由 12 条认知融合而成）", "kw")
    assert c.count("由") == 0
    assert c.startswith("[路径] 正文")


def test_4_source_count_written():
    src = inspect.getsource(PulseLiver._fuse_group)
    assert "source_count" in src and "template_version" in src
