# -*- coding: utf-8 -*-
"""★493.108 刀3（烛微 493.106 §5 #3）：**生成层 dedup 闸**（纯只读 + 返回判定）。

## 要解决的问题

同一个 `(file, method, issue_type, code_hash)` 已经有 final-apply 或 wont_fix，
隔几天又入队一次：浪费日限额、污染 pending、让 O3 池看起来一直有货。

## 判据

- key = `(file, method, issue_type, code_hash)` 的稳定指纹（`sha256[:16]`）；
- `code_hash` 优先取 patch 已有字段（`diff_hash` / `code_hash` / `original_code_hash`），
  否则 `sha256(original_code)[:12]`；
- 查 `patch_history.json`：同 key 且 `status ∈ {approved, runtime_verified, wont_fix}`
  且终态时间（`applied_at` / `wont_fix_at` 等）在窗口内 ⇒ **拒入队**。

## 纪律

- **纯只读**：不写任何盘（判定结果由调用方决定是否入队）；
- **O3 候选豁免**：`o3_*` / `o3_auto_dispatch_ready` / `o3_dead_code` 一律放行（任务书红线）；
- **没有 `code_hash` 就不拦**：宁可漏判，不许退化成「只看 file+method」误封合法重开；
- **代码变更自动重开**：key 含 `code_hash` ⇒ 代码改了 hash 就变 ⇒ 自然放行；
- 开关 `M493108_GEN_DEDUP_ENABLED=False` ⇒ 逐条入队（恢复改前行为）。
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from typing import Any

from nucleus._silent_except import silent_exc

_HISTORY_REL = os.path.join("data", "patches", "patch_history.json")

#: 视为「终态」的 history status（任务书：approved / runtime_verified / wont_fix）
FINAL_STATUS = ("approved", "runtime_verified", "wont_fix")

_DEFAULT_WINDOW_SEC = 604800.0   # 7 天

#: 终态时间字段（按优先级；任一可解析即用）
_TS_KEYS = ("applied_at", "wont_fix_at", "runtime_verified_at",
            "approved_at", "updated_at", "saved_at")


def _cfg(name: str, default: Any) -> Any:
    """读 config：只有 None 才算缺省（0 是有效值）。"""
    try:
        import config as _c
        _v = getattr(_c, name, None)
        return default if _v is None else _v
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="evolution.patch_dedup_gen:_cfg.%s" % name, level="debug")
        return default


def enabled() -> bool:
    """开关 `M493108_GEN_DEDUP_ENABLED`（默认 True；False ⇒ 逐条入队）。"""
    return bool(_cfg("M493108_GEN_DEDUP_ENABLED", True))


def window_sec() -> float:
    """窗口秒数 `M493108_GEN_DEDUP_WINDOW_SEC`（默认 604800 = 7 天；<=0 ⇒ 全放行）。"""
    try:
        return float(_cfg("M493108_GEN_DEDUP_WINDOW_SEC", _DEFAULT_WINDOW_SEC))
    except (TypeError, ValueError) as _e:
        silent_exc(_e, where="evolution.patch_dedup_gen:window_sec", level="debug")
        return float(_DEFAULT_WINDOW_SEC)


def _root(root: str | None = None) -> str:
    if root:
        return str(root)
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def history_path(root: str | None = None) -> str:
    return os.path.join(_root(root), _HISTORY_REL)


def _norm_path(path: Any, root: str | None = None) -> str:
    """路径归一：`\\`→`/`、小写、去项目根前缀（兼容相对/绝对两种存法）。"""
    _s = str(path or "").strip().replace("\\", "/").lower()
    _r = _root(root).replace("\\", "/").lower().rstrip("/")
    if _r and _s.startswith(_r):
        _s = _s[len(_r):]
    return _s.lstrip("/")


def _code_hash(patch: dict, root: str | None = None) -> str:
    """代码指纹：优先现成摘要字段，否则 `sha256(original_code)[:12]`。"""
    for _k in ("diff_hash", "code_hash", "original_code_hash"):
        _v = (patch or {}).get(_k)
        if _v:
            return str(_v).strip()[:64]
    _code = str((patch or {}).get("original_code") or "")
    if not _code:
        return ""
    return hashlib.sha256(_code.encode("utf-8")).hexdigest()[:12]


def gen_dedup_key(patch: Any, root: str | None = None) -> str:
    """`(file, method, issue_type, code_hash)` 的稳定指纹（纯函数，不写对象）。"""
    _p = patch if isinstance(patch, dict) else {}
    _parts = (
        _norm_path(_p.get("file"), root=root),
        str(_p.get("method") or "").strip().lower(),
        str(_p.get("issue_type") or "").strip().lower(),
        _code_hash(_p, root=root),
    )
    return hashlib.sha256("|".join(_parts).encode("utf-8")).hexdigest()[:16]


def _final_ts(row: dict) -> float | None:
    for _k in _TS_KEYS:
        _v = (row or {}).get(_k)
        if _v is None or _v == "":
            continue
        try:
            return float(_v)
        except (TypeError, ValueError) as _e_ts:  # noqa: BLE001
            silent_exc(_e_ts, where="evolution.patch_dedup_gen:_final_ts",
                       level="debug")
            continue
    return None


def _read_history(root: str | None = None) -> list:
    _p = history_path(root)
    if not os.path.isfile(_p):
        return []
    try:
        with open(_p, encoding="utf-8") as _f:
            _doc = json.load(_f)
    except (OSError, ValueError) as _e:
        silent_exc(_e, where="evolution.patch_dedup_gen:_read_history", level="warning")
        return []
    if isinstance(_doc, list):
        return _doc
    if isinstance(_doc, dict):
        for _k in ("patches", "pending", "items"):
            if isinstance(_doc.get(_k), list):
                return _doc[_k]
    return []


def _is_o3(patch: dict) -> bool:
    """O3 候选豁免（任务书红线：不许 dedup 掉 `o3_*`）。"""
    _pid = str((patch or {}).get("id") or "")
    return (_pid.startswith("o3_")
            or bool((patch or {}).get("o3_auto_dispatch_ready"))
            or bool((patch or {}).get("o3_dead_code")))


def check_patch(patch: Any, *, history: list | None = None,
                root: str | None = None,
                now: float | None = None) -> dict:
    """判定一条**待入队**补丁是否与窗口内终态重复。

    Args:
        patch: 待入队补丁（dict）。命中时会把 `gen_dedup_key` **写回**该对象
            （任务书要求：便于日后追溯）。
        history: 可选，显式历史列表（隔离验证用）；None ⇒ 读 `patch_history.json`。
        root: 项目根（隔离验证用）。
        now: 判定时刻（默认 `time.time()`，便于单测）。

    Returns:
        ``{"dedup": bool, "why": str, "key": str, "orig_id": str,
           "orig_status": str, "orig_ts": float|None, "window_sec": float}``
    """
    _p = patch if isinstance(patch, dict) else {}
    _win = window_sec()
    _base = {"dedup": False, "why": "", "key": "", "orig_id": "",
             "orig_status": "", "orig_ts": None, "window_sec": _win}
    if not isinstance(patch, dict) or not patch:
        return {**_base, "why": "not_a_dict"}
    if not enabled():
        return {**_base, "why": "switch_off"}
    if _is_o3(_p):
        return {**_base, "why": "o3_exempt", "key": gen_dedup_key(_p, root=root)}
    _key = gen_dedup_key(_p, root=root)
    # 任务书要求：key 写回 patch 对象，便于日后追溯
    _p["gen_dedup_key"] = _key
    if not _code_hash(_p, root=root):
        # 没有 code_hash ⇒ **不拦**（宁可漏判，不许退化成只看 file+method）
        return {**_base, "why": "no_code_hash", "key": _key}
    if _win <= 0:
        return {**_base, "why": "window_zero", "key": _key}
    _rows = history if isinstance(history, list) else _read_history(root)
    _now = float(now if now is not None else time.time())
    for _r in _rows:
        if not isinstance(_r, dict):
            continue
        if str(_r.get("status") or "") not in FINAL_STATUS:
            continue
        if gen_dedup_key(_r, root=root) != _key:
            continue
        _ts = _final_ts(_r)
        if _ts is None:
            continue
        if _now - _ts > _win:
            continue
        return {"dedup": True, "why": "same_key_final_in_window", "key": _key,
                "orig_id": str(_r.get("id") or ""),
                "orig_status": str(_r.get("status") or ""),
                "orig_ts": _ts, "window_sec": _win}
    return {**_base, "why": "no_final_in_window", "key": _key}
