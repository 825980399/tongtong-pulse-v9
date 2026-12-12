# -*- coding: utf-8 -*-
"""493.324 刀1：文件口径唯一入口。

`file` 归一全仓只允许有这一份实现（六个历史实现全部转调本模块）。
只做**纯文本**处理：不碰文件系统（禁用 realpath/exists/relpath），
这样 worktree / 符号链接 / 跨机路径下结果稳定。

语义（写死）：
  · 绝对 Windows / 绝对 POSIX / 相对正斜杠 / 相对反斜杠 → 项目内相对 POSIX
  · 项目外绝对路径 / 空 / None / 非 str → 原样返回（None→None，不转空串）
  · 锚点（项目目录名）大小写不敏感匹配，保留尾部原始大小写
  · 多同名目录取**第一个**锚点（与既有 #1/#2 口径一致）
  · 幂等：对输出再调一次结果不变
"""
from __future__ import annotations

PROJ_DIRNAME = "tongtong-pulse-v9"


def _anchor(root) -> str:
    """从 root 取项目目录名（纯文本；取不到用常量）。"""
    _r = str(root or "").replace("\\", "/").rstrip("/")
    _b = _r.rsplit("/", 1)[-1] if _r else ""
    return _b or PROJ_DIRNAME


def _is_abs_like(s: str) -> bool:
    return bool(s) and (s.startswith("/") or (len(s) > 1 and s[1] == ":"))


def norm_file(value, root=None, *, lower: bool = False):
    """项目内相对 POSIX 路径（仅用于比较/记账，不用于读文件）。"""
    if not isinstance(value, str) or not value:
        return value
    _proj = _anchor(root)
    _s = value.replace("\\", "/").strip()
    if not _s:
        return value
    _low = _s.lower()
    _mark = "/" + _proj.lower() + "/"
    _i = _low.find(_mark)
    if _i >= 0:
        _s = _s[_i + len(_mark):]
    elif _low.startswith(_proj.lower() + "/"):
        _s = _s[len(_proj) + 1:]
    elif not _is_abs_like(_s):
        while _s.startswith("./"):
            _s = _s[2:]
    else:
        # 项目外绝对路径：不剥根，但保留全仓既有"统一为正斜杠"的口径
        #  （349 批测试即按此断言；N1 的硬要求是"不许剥成 x.py"，本分支不剥）
        return _s.lower() if lower else _s
    _s = _s.lstrip("/")
    return _s.lower() if lower else _s


def norm_file_or_keep(value):
    """便捷别名：等价 norm_file(value)。"""
    return norm_file(value)
