#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★493.99 刀3（G-05）：**有头浏览器候选探测**（纯只读）。

## 要解决什么

493.98 刀6 把 `browser_path` 从 Chrome 硬改成 Edge —— 那是**单路径硬编码**：
换机器、换版本、装到非默认目录就又失效，而且失败形态是
「`no_browser_path` → 每调用刷一条审计 + 一条 WARNING」。

本模块把「找浏览器」变成**候选列表 + 只读探测**：

```
① CONTROLLER_PERMISSION.preferred_browser_path（人工 override，最高优先）
② config.BROWSER_CANDIDATES 按顺序第一个「存在且非空且可读」的
③ 都没有 ⇒ selected=None
```

## 硬约束（逐条）

| 约束 | 实现 |
|---|---|
| **不执行、不打开** | 只 `os.path.isfile` / `getsize` / `os.access(R_OK)`，**从不** `Popen`/`subprocess` |
| **不写盘** | 结果只在**进程内存**里缓存（`_CACHE`），不落文件 |
| **不 import 浏览器相关重模块** | 只 `os` + `time` |
| **缓存 60s** | `BROWSER_PROBE_CACHE_S`，`force=True` 绕过 |
| **health 不露完整路径** | `snapshot()` 只给 basename / 候选名 / 布尔 |

## 与 `_open_browser_url` 的分工

本模块**只回答「哪个浏览器可用」**；「怎么打开、失败怎么写审计」仍由
`PulseController._open_browser_url` 负责（刀4 接进来）。
"""
from __future__ import annotations

import os
import sys
import time

#: 进程内探测缓存：`{"at": ts, "data": {...}}`
_CACHE: dict = {}

#: 默认缓存 TTL（config 不可用时兜底）
_DEFAULT_TTL = 60


def _cfg(key: str, default):
    """读 config 值（失败用默认，**不静默**：记 debug）。"""
    try:
        import config as _c
        return getattr(_c, key, default)
    except Exception as _e_cfg:  # noqa: BLE001
        sys.stderr.write(
            f"[browser_probe] config 读取失败 {key}（用默认 {default!r}）: "
            f"{type(_e_cfg).__name__}: {_e_cfg}\n")
        return default


def _probe_one(item: dict) -> dict:
    """★493.99 刀3：**只读**检查单个候选（不执行、不打开）。"""
    _name = str((item or {}).get("name") or "")
    _path = str((item or {}).get("path_hint") or "")
    _out = {
        "name": _name,
        # `path_hint` 给内部用（含盘符）；snapshot() 会脱敏
        "path_hint": _path,
        # 只露 basename，避免 health 泄漏完整路径
        "basename": os.path.basename(_path) if _path else "",
        "exists": False,
        "size_ok": False,
        "readable": False,
    }
    if not _path:
        return _out
    try:
        _out["exists"] = bool(os.path.isfile(_path))
    except OSError as _e_ex:
        # 探测失败（权限/路径畸形）⇒ 记 debug，不当成「存在」
        sys.stderr.write(
            f"[browser_probe] isfile 失败 {_name}: "
            f"{type(_e_ex).__name__}: {_e_ex}\n")
        _out["exists"] = False
    if _out["exists"]:
        try:
            _out["size_ok"] = int(os.path.getsize(_path)) > 0
        except OSError as _e_sz:
            sys.stderr.write(
                f"[browser_probe] getsize 失败 {_name}: "
                f"{type(_e_sz).__name__}: {_e_sz}\n")
            _out["size_ok"] = False
        try:
            _out["readable"] = bool(os.access(_path, os.R_OK))
        except OSError as _e_rd:
            sys.stderr.write(
                f"[browser_probe] access 失败 {_name}: "
                f"{type(_e_rd).__name__}: {_e_rd}\n")
            _out["readable"] = False
    return _out


def _preferred_valid() -> tuple:
    """★493.99 刀3：检查 `preferred_browser_path`（override）是否可用。

    返回 `(name, path)`；不可用 ⇒ `("", "")`。
    """
    try:
        import config as _c
        _p = str((getattr(_c, "CONTROLLER_PERMISSION", {}) or {})
                 .get("preferred_browser_path") or "")
    except Exception as _e_pv:  # noqa: BLE001
        sys.stderr.write(
            f"[browser_probe] preferred 读取失败（视为未配置）: "
            f"{type(_e_pv).__name__}: {_e_pv}\n")
        _p = ""
    if not _p:
        return "", ""
    try:
        if os.path.isfile(_p) and os.path.getsize(_p) > 0 \
                and os.access(_p, os.R_OK):
            return "preferred", _p
    except OSError as _e_os:
        sys.stderr.write(
            f"[browser_probe] preferred stat 失败: "
            f"{type(_e_os).__name__}: {_e_os}\n")
    return "", ""


def probe(force: bool = False, skip_preferred: bool = False) -> dict:
    """★493.99 刀3（G-05）：探测可用的有头浏览器。

    返回：

    ```python
    {
      "available": bool,
      "selected": "edge" | "preferred" | None,
      "selected_path": "<完整路径>" | "",
      "candidates": [{"name","path_hint","basename","exists","size_ok","readable"}],
      "checked_at": 1795...,
      "cache_ttl_s": 60,
      "cached": bool,          # 本次是否命中缓存
      "preferred_present": bool,  # override 是否存在（存在但不可用也算 False）
    }
    ```

    **`force=True` 绕过缓存**（供 health 手动刷新 / 单测用）。
    """
    _ttl = int(_cfg("BROWSER_PROBE_CACHE_S", _DEFAULT_TTL) or _DEFAULT_TTL)
    _now = time.time()

    if not force:
        _c = _CACHE.get("v1")
        if _c and (_now - float(_c.get("at") or 0)) < _ttl:
            _d = dict(_c.get("data") or {})
            _d["cached"] = True
            return _d

    _cands = list(_cfg("BROWSER_CANDIDATES", ()) or ())
    _rows = [_probe_one(_c) for _c in _cands]

    # ★493.99 刀4 修正：`skip_preferred=True` ⇒ **只探候选**（调用方已判过 override）
    _sel_name, _sel_path = ("", "") if skip_preferred else _preferred_valid()
    if not _sel_name:
        for _r in _rows:
            if _r["exists"] and _r["size_ok"] and _r["readable"]:
                _sel_name, _sel_path = _r["name"], _r["path_hint"]
                break

    _data = {
        "available": bool(_sel_name),
        "selected": _sel_name or None,
        "selected_path": _sel_path or "",
        "candidates": _rows,
        "checked_at": _now,
        "cache_ttl_s": _ttl,
        "cached": False,
        "preferred_present": bool(_sel_name == "preferred"),
    }
    _CACHE["v1"] = {"at": _now, "data": _data}
    return dict(_data)


def snapshot() -> dict:
    """★493.99 刀3/刀5（G-05）：**health 用的瘦身快照**（不含完整路径）。

    只给：`available / selected / candidates[{name,basename,exists}] / checked_at`。
    体积目标 **< 1KB**（任务书 §刀5）。
    """
    _d = probe()
    return {
        "available": bool(_d.get("available")),
        "selected": _d.get("selected"),
        "candidates": [
            {"name": _r.get("name"), "basename": _r.get("basename"),
             "exists": bool(_r.get("exists")),
             "ok": bool(_r.get("exists") and _r.get("size_ok")
                        and _r.get("readable"))}
            for _r in (_d.get("candidates") or ())
        ],
        "checked_at": _d.get("checked_at"),
        "cache_ttl_s": _d.get("cache_ttl_s"),
    }


def reset_cache_for_tests() -> None:
    """单测用清空（不动活体）。"""
    _CACHE.clear()


def get_stats() -> dict:
    """★493.99 刀3：模块自述（供诊断）。"""
    _c = _CACHE.get("v1")
    return {
        "cache_present": bool(_c),
        "cache_at": float((_c or {}).get("at") or 0.0),
        "ttl_s": int(_cfg("BROWSER_PROBE_CACHE_S", _DEFAULT_TTL) or _DEFAULT_TTL),
        "candidates_n": len(list(_cfg("BROWSER_CANDIDATES", ()) or ())),
        "note": "只读探测（isfile/getsize/access），不执行不打开不写盘",
    }
