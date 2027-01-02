#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★493.92 刀2（P1）：**写盘失败不丢数据** —— 重试 + 落 failed 备份。

## 背景（星轨实测 WinError 5）

`data/verification_learning.json`（2 次）、`data/evolution/lesson_strategies.json`（1 次）
在 11-22 夜里报 `WinError 5 拒绝访问`（`PermissionError`）。原实现失败后：
  · `_m335_persist_batch` 只打一条 WARNING 就 `return {"ok": False, "reason": "write_failed"}`
    ⇒ **本批吸收结果只在内存**，进程一退就丢；
  · 另一处连 WARNING 都没有（静默）。

## 本模块做什么

`save_json_with_retry(path, obj, ...)`：
  1. **重试 3 次**（退避 0.5 / 1 / 2 秒，总约 3.5s）；
  2. 仍失败 ⇒ **append** 到 `data/<name>.failed_YYYYMMDD.jsonl`（**不覆盖、不删除原文件**），
     每条含 `{ts, path, error, error_type, payload}`，便于事后补账；
  3. 打一条 **WARNING**（失败原因 + 落盘位置）；
  4. 返回 `{ok, attempts, failed_path, error}`，调用方可据此降级但**不静默**。

## 红线

  · **不删/不覆盖原文件**（只 append 到 failed 文件）；
  · 开关 `ENABLE_M49392_PERSIST_RETRY=True`（**默认开**，数据安全兜底）；
    关 ⇒ 退化为「单次尝试 + 失败返回 False」（与旧行为等价，不写 failed 文件）。

## 为什么不做「跨卷/占用探测」

WinError 5 的直接成因无法在进程内可靠区分（并发写冲突 / 目标被占用 / ACL），
**重试 + 备份**是唯一能保证「数据不丢」的做法；根因结论见交付文档
`docs/架构说明/WinError5写盘失败归因_49392.md`（只读排查）。
"""
from __future__ import annotations

import json
import os
import time

from nucleus._silent_except import silent_exc

#: 重试退避（秒）—— 任务书要求 0.5 / 1 / 2
_RETRY_BACKOFF = (0.5, 1.0, 2.0)


def _on() -> bool:
    """★493.92 刀2：兜底开关（默认 True = 数据安全优先）。"""
    try:
        import config
        return bool(getattr(config, "ENABLE_M49392_PERSIST_RETRY", True))
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="persist_retry::_on", level="debug")
        return True


def _failed_path(path: str) -> str:
    """`data/verification_learning.json` → `data/verification_learning.json.failed_YYYYMMDD.jsonl`"""
    _day = time.strftime("%Y%m%d")
    return f"{path}.failed_{_day}.jsonl"


def _append_failed(path: str, obj, err: BaseException) -> str | None:
    """把失败载荷 append 到 `.failed_YYYYMMDD.jsonl`（**不覆盖原文件**）。"""
    _fp = _failed_path(path)
    try:
        _dir = os.path.dirname(_fp)
        if _dir:
            os.makedirs(_dir, exist_ok=True)
        _row = {
            "ts": time.time(),
            "path": path,
            "error_type": type(err).__name__,
            "error": str(err)[:500],
            "payload": obj,
        }
        with open(_fp, "a", encoding="utf-8", newline="\n") as _f:
            _f.write(json.dumps(_row, ensure_ascii=False, default=str) + "\n")
        return _fp
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="persist_retry::_append_failed", level="warning")
        return None


def _warn(_msg: str, *args) -> None:
    """打一条 WARNING（走 `pulse` 命名空间，确保落盘）。"""
    try:
        import logging
        logging.getLogger("pulse").getChild("persist_retry").warning(_msg, *args)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="persist_retry::_warn", level="debug")


def save_json_with_retry(path: str, obj, *, indent: int | None = 2,
                         ensure_ascii: bool = False,
                         who: str = "") -> dict:
    """★493.92 刀2：**JSON 落盘（重试 + failed 备份）**。

    参数：
      · `path`：目标文件（目录不存在会自动建）；
      · `obj`：可 JSON 序列化对象；
      · `indent` / `ensure_ascii`：透传给 `json.dump`；
      · `who`：调用方标识（进日志，便于定位是哪个组件写失败）。

    返回：
      `{"ok": bool, "attempts": n, "failed_path": str|None, "error": str}`

    **语义保证**：
      · 成功 ⇒ 目标文件是完整 JSON（走 tmp + `os.replace` 原子写）；
      · 失败 ⇒ 目标文件**不被破坏**（原样保留），载荷 append 到 failed 文件；
      · 开关关 ⇒ 单次尝试，失败不写 failed 文件（旧行为）。
    """
    _who = str(who or "unknown")
    _attempts = 0
    _last_err: BaseException | None = None
    _backoff = _RETRY_BACKOFF if _on() else ()
    _tries = 1 + len(_backoff)
    _tmp: str | None = None

    for _i in range(_tries):
        _attempts += 1
        try:
            _dir = os.path.dirname(path)
            if _dir:
                os.makedirs(_dir, exist_ok=True)
            _tmp = f"{path}.tmp.{os.getpid()}.{int(time.time() * 1000)}"
            with open(_tmp, "w", encoding="utf-8", newline="\n") as _f:
                json.dump(obj, _f, ensure_ascii=ensure_ascii, indent=indent,
                          default=str)
                _f.flush()
                try:
                    os.fsync(_f.fileno())
                except OSError as _e_fs:  # noqa: BLE001
                    # fsync 失败不致命（某些文件系统/网络盘不支持）
                    silent_exc(_e_fs, where="persist_retry::save_json.fsync",
                               level="debug")
            os.replace(_tmp, path)       # 原子替换
            return {"ok": True, "attempts": _attempts, "failed_path": None,
                    "error": ""}
        except (OSError, PermissionError, ValueError) as _e:
            _last_err = _e
            # 清理可能残留的 tmp（失败路径，尽力而为）
            try:
                if _tmp and os.path.isfile(_tmp):
                    os.remove(_tmp)
            except OSError as _e_rm:  # noqa: BLE001
                silent_exc(_e_rm, where="persist_retry::save_json.cleanup_tmp",
                           level="debug")
            if _i < len(_backoff):
                time.sleep(_backoff[_i])
            continue

    # 全部尝试失败
    _failed = _append_failed(path, obj, _last_err) if _on() else None
    _err_txt = f"{type(_last_err).__name__}: {_last_err}" if _last_err else "unknown"
    _warn(
        "[493.92 刀2][写盘兜底] %s 写 %s 失败（尝试 %d 次）：%s ⇒ 载荷已落 %s",
        _who, path, _attempts, _err_txt, _failed or "<未落（开关关）>")
    return {"ok": False, "attempts": _attempts, "failed_path": _failed,
            "error": _err_txt}


def get_stats() -> dict:
    """★493.92 刀2：只读状态（供 health 查看兜底是否生效）。"""
    return {
        "enabled": _on(),
        "retry_backoff_sec": list(_RETRY_BACKOFF),
        "failed_suffix": ".failed_YYYYMMDD.jsonl",
        "note": ("失败只 append 到 failed 文件，**不覆盖/不删除原文件**；"
                 "开关关 ⇒ 单次尝试（旧行为）"),
    }
