# -*- coding: utf-8 -*-
"""493.345 刀3(A88)：Cortex 出口入池闸（与 344 support 判定逐字对齐）。

support 侧仍保有 `_m344_should_pool` / `_m344_local_relevance`；本模块**不改它**，
两份逻辑由一致性用例守住（改一侧另一侧不变即红）。
"""
from __future__ import annotations


def should_pool(answer, min_len, confidence, min_conf, rel, min_rel) -> bool:
    return (bool(answer) and len(answer) >= int(min_len)
            and float(confidence) >= float(min_conf)
            and (rel is None or float(rel) >= float(min_rel)))


def local_relevance(question: str, answer: str) -> float | None:
    import re as _re
    _q = _re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", str(question or "")).lower()
    _a = str(answer or "").lower()
    _stop = set("的了是在和与及就都也很不我你他她它这那有吗呢啊呀什么怎为么样")
    _chars = {c for c in _q if c not in _stop}
    if len(_chars) <= 2:
        return None
    return sum(1 for c in _chars if c in _a) / len(_chars)
