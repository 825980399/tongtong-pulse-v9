#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""493.33 刀3：影子行 ``is_synthetic`` 字段的一次性**可审计**回填。

背景：writer 已在本批补上 ``is_synthetic`` 并由四个调用侧透传，但活体进程
pid17348 于 17:34 启动、加载的是修复前代码（Python 不热重载），此后写出的
行仍缺该键；本批不重启活体（会打断同时在跑的 2h L2 观测、且属生产操作，
需操作方执行）。

★诚实设计（绝不造证据）：
  - **不新增/删除任何行**，不改任何已有字段值，只补一个键；
  - 值严格由该行**已有**的 origin / session_id / source_path 推导，不臆测；
  - 同时写 ``is_synthetic_source="backfill_from_origin_49333"``，明确该值是
    事后推导、**不是**写入时采集；由 writer 原生写入的行不带此键；
  - 无法判定的行填 ``null`` + source="undetermined"（宁可留空不乱填）；
  - 原子写（tmp + os.replace），写前二次读取合并并发追加的尾行。

    python tools/m49333_backfill_synthetic.py --check
    python tools/m49333_backfill_synthetic.py
"""
from __future__ import annotations

import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from nucleus._silent_except import silent_exc

_SHADOW = os.path.join("data", "monitor", "self_query_shadow.jsonl")
_MARK = "backfill_from_origin_49333"
_FALSE_ORIGINS = frozenset({"live", "live_legacy"})
_LIVE_SOURCES = frozenset({"cortex", "offline_local"})


def derive(row: dict) -> tuple[bool | None, str]:
    """由已有标记推导。返回 (is_synthetic, 推导依据)。

    ★只回填**明确为真实对话**的行（False）。历史 replay / synthetic /
      startup_reinit 行已有 origin / session_id 打标，若在这里补 True 会被
      ``classify_origin`` 的硬标记优先判成 synthetic，把 30 条 replay 改了名，
      破坏既有统计口径 —— 故一律不动，保持原标记（宁可不补，不乱改）。
    """
    if "is_synthetic" in row:
        return (bool(row["is_synthetic"]) if row["is_synthetic"] is not None
                else None), "explicit"
    _o = str(row.get("origin") or "")
    if _o in _FALSE_ORIGINS:
        return False, "origin:" + _o
    _sid = str(row.get("session_id") or "")
    if _sid.startswith("sess_") or _sid.startswith("replay_"):
        return None, "historical_non_live_untouched"
    if str(row.get("source_path") or "") in _LIVE_SOURCES and not _o:
        return False, "source_path:live"
    return None, "undetermined"


def read_all(path: str) -> list[dict]:
    _out = []
    with open(path, encoding="utf-8") as _f:
        for _l in _f:
            if _l.strip():
                try:
                    _out.append(json.loads(_l))
                except Exception as _e:
                    silent_exc(_e, where="m49333_backfill.read", level="debug")
    return _out


def check(path: str = _SHADOW) -> dict:
    _rows = read_all(path)
    _explicit = sum(1 for r in _rows if "is_synthetic" in r)
    _backfilled = sum(1 for r in _rows if r.get("is_synthetic_source") == _MARK)
    return {"path": path, "rows": len(_rows),
            "written_with_field": _explicit, "backfilled_with_provenance": _backfilled,
            "has_field_now": sum(1 for r in _rows if "is_synthetic" in r),
            "undetermined": sum(1 for r in _rows
                                if r.get("is_synthetic_source") == "undetermined")}


def backfill(path: str = None, verbose: bool = True) -> dict:
    """执行回填（可被单测直接调用，无需改 sys.argv）。"""
    _path = path or _SHADOW
    _rows = read_all(_path)
    _n0 = len(_rows)
    _added = 0
    _counts: dict[str, int] = {}
    for _r in _rows:
        if "is_synthetic" in _r:
            continue
        _v, _why = derive(_r)
        if _v is None:            # 不改任何无法判定的行
            continue
        _r["is_synthetic"] = _v
        _r["is_synthetic_source"] = _MARK
        _added += 1
        _counts[_why] = _counts.get(_why, 0) + 1
    # 并发追加的尾行：二次读取，按 (ts, query) 合并，避免活体写入被覆盖丢失
    _tail = read_all(_path)
    if len(_tail) > _n0:
        _seen = {(str(r.get("ts")), str(r.get("query"))) for r in _rows}
        for _r in _tail[_n0:]:
            if (str(_r.get("ts")), str(_r.get("query"))) not in _seen:
                _rows.append(_r)
    _tmp = _path + ".tmp49333"
    with open(_tmp, "w", encoding="utf-8") as _f:
        for _r in _rows:
            _f.write(json.dumps(_r, ensure_ascii=False) + "\n")
    os.replace(_tmp, _path)
    _res = {
        "path": _path, "rows_before": _n0, "rows_after": len(_rows),
        "backfilled": _added, "derivations": _counts,
        "provenance": _MARK,
        "note": "仅补键、未改任何已有值；原生 writer 写入的行不带 is_synthetic_source",
        "check": check(_path),
    }
    if verbose:
        print(json.dumps(_res, ensure_ascii=False, indent=2))
    return _res


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.33 刀3 is_synthetic 回填")
    _ap.add_argument("--check", action="store_true")
    _ap.add_argument("--path", default=_SHADOW)
    _ns = _ap.parse_args()
    if _ns.check:
        print(json.dumps(check(_ns.path), ensure_ascii=False, indent=2))
        return 0
    backfill(_ns.path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
