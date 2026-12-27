# -*- coding: utf-8 -*-
"""493.458 N1：最小静态常识事实表（纯数据/纯函数，无 IO、无外部依赖、不调 LLM）。

供内在世界在本地知识检索未命中后兜底查询；当前覆盖标准大气压下水/冰的相变温度，
以表驱动方式匹配（同一表/同一机制，不为单个问句写死整句）。
"""
from __future__ import annotations

import re

_STD_PRESSURE = ("标准大气压", "一个标准大气压", "1个标准大气压", "常压")

_FACTS = (
    {
        "id": "water_boiling_point_std",
        "subject": "水",
        "asks": ("沸腾", "沸点"),
        "value": "100",
        "unit": "℃",
        "answer": "在标准大气压下，水的沸点是 100℃（100 摄氏度）。",
    },
    {
        "id": "ice_melting_point_std",
        "subject": "冰",
        "asks": ("融化", "熔化", "熔点"),
        "value": "0",
        "unit": "℃",
        "answer": "在标准大气压下，冰的熔点是 0℃（0 摄氏度）。",
    },
)


def lookup(question: str) -> dict | None:
    """匹配最小静态常识表；命中返回 {answer, fact_id, confidence}，否则 None。"""
    _s = re.sub(r"\s+", "", str(question or ""))
    if not _s:
        return None
    if not any(_p in _s for _p in _STD_PRESSURE):
        return None
    for _fact in _FACTS:
        if _fact["subject"] not in _s:
            continue
        if not any(_ask in _s for _ask in _fact["asks"]):
            continue
        return {
            "answer": _fact["answer"],
            "fact_id": _fact["id"],
            "confidence": 0.95,
        }
    return None
