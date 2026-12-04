# -*- coding: utf-8 -*-
"""★493.223A：源头路径折叠（肝脏 / 胃 / 代码学习）。"""
from organs.body.PulseLiver import PulseLiver
from organs.body.PulseStomach import PulseStomach
from organs.brain.PulseCodeLearner import PulseCodeLearner


def test_1_liver_zonghe_not_doubled():
    pl = PulseLiver.__new__(PulseLiver)
    pl._log = lambda *a, **k: None
    assert pl._m223_compress_path("综合") == "/综合"
    assert pl._m223_compress_path("医学") == "/医学/综合"


def test_2_stomach_adjacent_fold():
    ps = PulseStomach.__new__(PulseStomach)
    ps._classify_keyword_domain = lambda kws: ""
    ps._path_optimize_enabled = lambda: False
    ps._log = lambda *a, **k: None
    assert ps._optimize_space_path(["x"], "/a/a/b") == "/a/b"
    assert ps._optimize_space_path(["x"], "/a/a/a/b") == "/a/b"


def test_3_codelearner_code_no_append():
    cl = PulseCodeLearner.__new__(PulseCodeLearner)
    assert cl._m223_code_path("代码") == "/自我理解/代码"


def test_4_codelearner_other_appends():
    cl = PulseCodeLearner.__new__(PulseCodeLearner)
    assert cl._m223_code_path("肝脏") == "/自我理解/代码/肝脏"
