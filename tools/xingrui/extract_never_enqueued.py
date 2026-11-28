"""★493.149 刀2：80 条「八闸过但从未入队」旧账标废工具。

## 背景（烛微 148 定性 + 星轨核验）

`PatchManager.save_pending_patch` 有多个**静默 return**（域过滤 / dedup / 形态校验），
而调用方无条件接 `_m447_try_approve` ⇒ **补丁没入队却被记 approved=true**。
星轨核验 `auto_approved.json` 里这类旧账 **80 条**（烛微误报 77，漏 3 条），
全部 11-06~11-20，八闸过但从未进 pending。

## 本脚本做什么

1. 按**可复现口径**从 `data/patches/auto_approved.json` 提取这 80 条；
2. 写到独立台账 `data/patches/never_enqueued_voided.json`
   （**不改、不删** auto_approved.json 原始 163 条 —— 审计保留）；
3. 提供 `load_voided_ids()` / `filter_approved_count()` 供统计侧排除。

## 提取口径（务必可复现）

- `patch_id` 以 `patch_llm_` 开头
- `approved == true`
- `method ∈ {_schedule_dream_timer, start, _schedule_next_exploration, _hb_schedule_next_safely}`
- `at` 落在 `[2026-11-06 00:00:00, 2026-11-21 00:00:00)`（按 `at_str` 比较；`at` 本身是 float 时间戳）

预期 80 条（dream_timer 47 / start 23 / next_exploration 9 / hb 1）。

## 用法

    python tools/xingrui/extract_never_enqueued.py            # 只核对，不写盘
    python tools/xingrui/extract_never_enqueued.py --write    # 写台账
"""
from __future__ import annotations

import json
import os
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_DATA = os.path.join(_ROOT, "data", "patches")
_SRC = os.path.join(_DATA, "auto_approved.json")
_OUT = os.path.join(_DATA, "never_enqueued_voided.json")

METHODS = frozenset({
    "_schedule_dream_timer",
    "start",
    "_schedule_next_exploration",
    "_hb_schedule_next_safely",
})
AT_FROM = "2026-11-06 00:00:00"
AT_TO = "2026-11-21 00:00:00"
VOID_REASON = "save_never_enqueued_but_approved_legacy"
EXPECTED = 80


def extract(rows: list | None = None, src: str | None = None) -> list[dict]:
    """按口径提取；返回待标废记录列表（每条形如 {patch_id, voided_reason, voided_at, approved_at}）。"""
    if rows is None:
        with open(src or _SRC, encoding="utf-8") as _f:
            rows = json.load(_f)
    _now = time.strftime("%Y-%m-%d %H:%M:%S")
    _out: list[dict] = []
    for _r in rows or []:
        if not isinstance(_r, dict):
            continue
        _pid = str(_r.get("patch_id") or "")
        if not _pid.startswith("patch_llm_"):
            continue
        if _r.get("approved") is not True:
            continue
        if str(_r.get("method") or "") not in METHODS:
            continue
        _at = str(_r.get("at_str") or "")
        if not (AT_FROM <= _at < AT_TO):
            continue
        _out.append({
            "patch_id": _pid,
            "voided_reason": VOID_REASON,
            "voided_at": _now,
            "approved_at": _at,
        })
    return _out


def load_voided_ids(path: str | None = None) -> set[str]:
    """读已标废名单（供统计侧排除；台账不存在返回空集，绝不抛）。"""
    _p = path or _OUT
    try:
        with open(_p, encoding="utf-8") as _f:
            _d = json.load(_f)
    except Exception as _e:
        # 台账不存在/损坏 ⇒ 视为"没有标废名单"，但必须留痕（不得静默）
        sys.stderr.write(f"[493.149] 读标废台账失败(视为空): "
                         f"{type(_e).__name__}: {_e}\n")
        return set()
    _rows = _d.get("voided") if isinstance(_d, dict) else _d
    if not isinstance(_rows, list):
        return set()
    return {str(_x.get("patch_id")) for _x in _rows
            if isinstance(_x, dict) and _x.get("patch_id")}


def filter_approved_count(rows: list, path: str | None = None) -> int:
    """累计 approved 数（**排除已标废**）。"""
    _void = load_voided_ids(path)
    return sum(1 for _r in (rows or [])
               if isinstance(_r, dict) and _r.get("approved") is True
               and str(_r.get("patch_id") or "") not in _void)


def main(argv: list[str]) -> int:
    _rows = extract()
    print(f"提取 {len(_rows)} 条（预期 {EXPECTED}）")
    if len(_rows) != EXPECTED:
        print(f"[STOP] 提取结果 != {EXPECTED}，按任务书要求不硬标，请报告星轨")
        return 2
    if "--write" not in argv:
        print("（未写盘；加 --write 才落台账）")
        return 0
    os.makedirs(os.path.dirname(_OUT), exist_ok=True)
    with open(_OUT, "w", encoding="utf-8") as _f:
        json.dump({"schema": "never_enqueued_voided/1",
                   "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                   "expected": EXPECTED, "voided": _rows},
                  _f, ensure_ascii=False, indent=1)
    print(f"已写：{_OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
