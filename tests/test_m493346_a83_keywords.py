# -*- coding: utf-8 -*-
from organs.brain.PulseInnerWorld import _m346_clean_keywords


def test_drop_mixed():
    assert _m346_clean_keywords("问题", "答案开头文字",
                                ["你进行自 作为我的", "胃消化", "→ 答案开头片段"]) == ["胃消化"]


def test_samples_vanish():
    assert "→" not in "".join(_m346_clean_keywords("q", "a", ["你进行自 作为我的"]))


def test_normal_kept():
    assert _m346_clean_keywords("q", "a", ["胃消化", "消化系统", "胃酸"]) == [
        "胃消化", "消化系统", "胃酸"]


def test_answer_prefix_drop():
    assert _m346_clean_keywords("q", "作为我的开头", ["作为我的开头片段"]) == []
