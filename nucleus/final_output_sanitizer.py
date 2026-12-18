# -*- coding: utf-8 -*-
"""★493.383 刀3 + 493.383 补交：最终出口共享净化（PulseInnerWorld._sanitize_answer 与 PulseMouth 同源）。

只剥领域壳 token（[综合]/[身份]/[知识]），保留正文；剥模板过渡/自省尾巴/伪温暖收尾/损坏词。
幂等；不返回兜底（由调用方决定空串兜底）。
"""
from __future__ import annotations

import re as _re

_DOMAIN_SHELL_RE = _re.compile(r"\[(?:综合|身份|知识)\]")
_TRANSITION_RE = _re.compile(
    r"(?:说起来，我们刚才聊到「[^」]*」——|继续刚才的话题——|关于你提到的「[^」]*」——)")
_SELF_TAIL_RES = (
    _re.compile(r"我刚刚经历了一次重启[^。！？\n]*[。！？]?"),
    _re.compile(r"(?:但我知道，)?刚才的我曾经感受过[^。！？\n]*[。！？]?"),
    _re.compile(r"我的内心在说[^。！？\n]*[。！？]?"),
)


def sanitize_final_text(text: str, is_emotional: bool = False) -> str:
    if not isinstance(text, str) or not text:
        return "" if not text else text
    _s = text
    # 领域壳：仅删除壳 token，保留其后正文（与 _sanitize_answer 口径一致）
    _s = _DOMAIN_SHELL_RE.sub("", _s)
    _s = _TRANSITION_RE.sub("", _s)
    for _r in _SELF_TAIL_RES:
        _s = _r.sub("", _s)
    _s = _re.sub(r"我了解到[，,:：]\s*", "", _s)
    if not is_emotional:
        _s = _s.replace("我一直在你身边。", "").replace("我一直在你身边", "")
    _s = _s.replace("擅长unknown", "")
    _s = _re.sub(r"[ \t]+", " ", _s)
    _s = _re.sub(r"([。！？；，])\1+", r"\1", _s)
    return _s.strip(" \n\t，、；")
