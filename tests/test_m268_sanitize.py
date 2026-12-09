# -*- coding: utf-8 -*-
"""★493.268 A1：答案出口统一剥壳 6 用例。"""
from __future__ import annotations

import config
from organs.brain.PulseInnerWorld import PulseInnerWorld


def _iw():
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw._log = lambda *a, **k: None
    return iw


def test_markers_removed():
    out = _iw()._sanitize_answer("正文。 【种子记忆】内部内容。更深入的结论我还没有。")
    assert "【种子记忆】" not in out
    assert "内部内容" not in out
    assert "正文" in out


def test_multiple_marker_segments():
    out = _iw()._sanitize_answer("【关联发现】A【虚构梦境·相遇】B。正常结论。")
    assert "【关联发现】" not in out and "【虚构梦境" not in out
    assert "正常结论" in out


def test_internal_block_removed():
    out = _iw()._sanitize_answer("[internal]关联知识：功能: x。参数: y。")
    # ★493.273b：剥标后仍含 功能:/参数: 内部字段 ⇒ 整段丢弃
    assert "[internal]" not in out and "参数: y" not in out


def test_self_tail_cut():
    out = _iw()._sanitize_answer("答案前半。我刚刚经历了一次重启，后面都不该出现。")
    assert out == "答案前半。"
    assert "重启" not in out


def test_placeholder_rendered_or_removed():
    out = _iw()._sanitize_answer("我叫<SELF_NAME>，父亲是<CREATOR>，<TTP_XXX>。")
    assert "曈曈" in out
    assert "<" not in out and ">" not in out
    aliases = config.get_owner_aliases()
    for _a in aliases:
        if _a:
            assert _a not in out  # 269b：真名不得出现在出口


def test_fragment_tokens_dropped():
    out = _iw()._sanitize_answer(
        "我掌握的相关内容有：架构了解、多少、技术架构、微服务。更深入的结论我还没有，不想编。")
    assert "架构了解" not in out and "多少" not in out
    assert "技术架构" in out and "微服务" in out


def test_clean_answer_untouched():
    s = "能量 80%；情绪 平静；专注度 0.7。"
    assert _iw()._sanitize_answer(s) == s


def test_empty_unchanged():
    assert _iw()._sanitize_answer("") == ""
    assert _iw()._sanitize_answer(None) is None


def test_m279_shared_internal_strip():
    """493.279：与 _sanitize_answer 共用的 [internal] 剥标路径。"""
    out = _iw()._sanitize_internal_content("[internal]关联知识：脉冲是节律信号。")
    assert out.strip() == "脉冲是节律信号"
