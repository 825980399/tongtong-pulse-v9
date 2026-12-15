# -*- coding: utf-8 -*-
"""493.345 刀3(A88) / ★493.349 刀2(A100)：Cortex/support 共用入池闸。

判据：问题去停用词后的连续二字组（bigram）在答案中的覆盖率；不可判 ⇒ None（放行）。
dry_run=True 时只打日志、一律放行（A100d）。
"""
from __future__ import annotations

_STOP = set("的了是在和与及就都也很不我你他她它这那有吗呢啊呀什么怎为么样吧哪")


def _cfg(key, default):
    try:
        import config as _c
        return getattr(_c, key, default)
    except Exception as _e:
        __import__("nucleus._silent_except", fromlist=["silent_exc"]).silent_exc(
            _e, "pool_gate._cfg", level="debug")
        return default


def should_pool(answer, min_len, confidence, min_conf, rel, min_rel,
                question: str = "") -> bool:
    if bool(_cfg("CONVERSATION_POOL_DRY_RUN", True)):
        try:
            from nucleus.logger import get_module_logger as _g
            _g("pool_gate").info(
                "[A100][dry] rel=%s/%s 会%s q=%s",
                "None" if rel is None else f"{float(rel):.3f}", float(min_rel),
                "过" if (rel is None or float(rel) >= float(min_rel)) else "拦",
                str(question or "")[:30])
        except Exception as _e:
            __import__("nucleus._silent_except", fromlist=["silent_exc"]).silent_exc(
                _e, "pool_gate.should_pool.dry_log", level="debug")
        # ★493.349B 刀4：dry_run 只跳相关性，长度/置信度照判
        return (bool(answer) and len(answer) >= int(min_len)
                and float(confidence) >= float(min_conf))
    return (bool(answer) and len(answer) >= int(min_len)
            and float(confidence) >= float(min_conf)
            and (rel is None or float(rel) >= float(min_rel)))


# TODO(A100b): 语义相关性应走向量余弦（sidecar 稳定后实现），字面重叠只能当粗筛
def local_relevance(question: str, answer: str) -> float | None:
    """★493.349 A100a：bigram 覆盖率；不可判返回 None（放行，不拦）。"""
    try:
        import re as _re
        _a = str(answer or "")
        if not _a or len(_a) < 10:
            return None
        _q = _re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", str(question or "")).lower()
        _q_valid = "".join(c for c in _q if c not in _STOP)
        if len(_q_valid) <= 4:
            return None
        # 保留原文相邻关系；只过滤两个都是停用字的 bigram
        _bgs = {_q[i:i + 2] for i in range(len(_q) - 1)
                if not (_q[i] in _STOP and _q[i + 1] in _STOP)}
        if not _bgs:
            return None
        _aa = _a.lower()
        return sum(1 for b in _bgs if b in _aa) / len(_bgs)
    except Exception as _e:
        __import__("nucleus._silent_except", fromlist=["silent_exc"]).silent_exc(
            _e, "pool_gate.local_relevance", level="debug")
        return None
