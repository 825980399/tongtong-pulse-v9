# -*- coding: utf-8 -*-
"""493.346 刀2(A81)：胃/肝同源入库闸（问句与 assistant 输出不入知识库）。

肝侧原有 `_m277_g1` 判据；胃侧此前零判据。抽成本模块供胃入口调用（肝保持原实现）。
"""
from __future__ import annotations

_PREFIX = ("曈曈", "瞳瞳", "童童", "小林", "爸爸", "妈妈", "爸", "妈")
_TAIL = " \t?？?！!。.～~，,、"
_QWORDS = ("什么", "怎么", "为什么", "能不能", "多少", "哪里", "哪些", "有没有")
_EXPLICIT = ("记住", "记一下", "记下", "请记住")


def should_ingest(text: str, source: str = "") -> tuple[bool, str]:
    _s = str(text or "").strip()
    if not _s:
        return False, "EMPTY"
    if str(source or "").lower() in ("assistant", "self", "cortex", "inner_world"):
        return False, "SRC"
    _q = _s
    for _p in _PREFIX:
        if _q.startswith(_p):
            _q = _q[len(_p):].lstrip("，,、 \t")
            break
    if "？" in _q or "?" in _q or _q.rstrip(_TAIL).endswith(("吗", "呢", "么")):
        return False, "Q1"
    _q = _q.rstrip(_TAIL)
    if any(_w in _q for _w in _QWORDS):
        return False, "Q2"
    # 显式记忆在问句判据之后：有问号/疑问词的「记住吗」不许越闸
    if any(_w in _s for _w in _EXPLICIT):
        return True, "EXPLICIT"
    return True, "OK"
