# -*- coding: utf-8 -*-
"""★493.445 A169：搜索 query 清洗残留「一下」修复（帮我查一下X / 帮我找一下X）。"""
from __future__ import annotations

import os
import re
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus import iw_text_guard as G


def _topic(q: str) -> str:
    _pat = G._search_prefix_pattern()
    return re.sub(rf"^({_pat})\s*", "", str(q).strip()).strip()


def _matched_prefix(q: str) -> str:
    _pat = G._search_prefix_pattern()
    _m = re.match(rf"^({_pat})\s*", str(q).strip())
    return _m.group(1) if _m else ""


# ================================================================ T01
def test_t01_required_table_and_switch_on_default(monkeypatch):
    assert getattr(config, "ENABLE_SEARCH_TOPIC_GUARD", None) is True
    assert G._search_topic_guard_enabled() is True
    monkeypatch.setattr(config, "ENABLE_SEARCH_TOPIC_GUARD", True, raising=False)
    _cases = (
        ("帮我查一下配网定额", "配网定额"),
        ("帮我找一下配网定额", "配网定额"),
        ("帮我查配网定额", "配网定额"),
        ("帮我找配网定额", "配网定额"),
        ("搜索一下许昌天气", "许昌天气"),
        ("查一下下一步怎么做", "下一步怎么做"),
        ("帮我查一下下一步", "下一步"),
    )
    for _q, _exp in _cases:
        assert _topic(_q) == _exp, (_q, _topic(_q), _exp)
    # 防误伤：下一步/下一步怎么做 首字不丢
    assert _topic("查一下下一步怎么做").startswith("下一步")
    assert _topic("帮我查一下下一步") == "下一步"
    # 缺陷样例不再残留前导「一下」
    assert not _topic("帮我查一下配网定额的取费标准").startswith("一下")
    assert _topic("帮我查一下配网定额的取费标准") == "配网定额的取费标准"
    assert _topic("帮我找一下配网定额") == "配网定额"


# ================================================================ T02
def test_t02_bangwo_chazhao_combo_no_single_char_residual(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_SEARCH_TOPIC_GUARD", True, raising=False)
    assert _matched_prefix("帮我查找一下配网定额") == "帮我查找一下"
    assert _topic("帮我查找一下配网定额") == "配网定额"
    assert _topic("帮我查找配网定额") == "配网定额"
    assert _topic("帮我查找一下下一步") == "下一步"
    # 长分支在前：不得被 帮我[找查] 先吃成「找一下…」
    assert not _topic("帮我查找一下配网定额").startswith(("找", "一下"))


# ================================================================ T03
def test_t03_switch_off_uses_old_pattern_verbatim(monkeypatch):
    _old_before = G._SEARCH_PREFIX_ALT_OLD
    monkeypatch.setattr(config, "ENABLE_SEARCH_TOPIC_GUARD", False, raising=False)
    assert G._search_prefix_pattern() == G._SEARCH_PREFIX_ALT_OLD == _old_before
    assert "帮我[找查](?:一下|下)?" not in G._SEARCH_PREFIX_ALT_OLD
    assert "[一下]?" in G._SEARCH_PREFIX_ALT_OLD
    # 旧正则行为逐字同改前基线：帮我查一下 → 残留「一下…」
    assert _topic("帮我查一下配网定额") == "一下配网定额"
    assert _topic("帮我找一下配网定额") == "一下配网定额"
    assert _topic("查一下人工智能最新进展") == "下人工智能最新进展"


# ================================================================ T04
def test_t04_new_pattern_fix_and_old_untouched():
    assert "帮我[找查](?:一下|下)?" in G._SEARCH_PREFIX_ALT_NEW
    assert "帮我[找查]" not in G._SEARCH_PREFIX_ALT_NEW.replace(
        "帮我[找查](?:一下|下)?", "")
    assert "帮我查找(?:一下|下)?" in G._SEARCH_PREFIX_ALT_NEW
    assert G._SEARCH_PREFIX_ALT_NEW.index("帮我查找(?:一下|下)?") < \
        G._SEARCH_PREFIX_ALT_NEW.index("帮我[找查](?:一下|下)?")
    assert G._SEARCH_PREFIX_ALT_OLD == (
        "搜索[一下]?|查[一下]?|帮我[找查]|查找[一下]?|搜一下|百度[一下]?|谷歌[一下]?|上网查")
