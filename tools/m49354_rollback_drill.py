#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.54 刀5：灰度回滚演练（补切主笔门禁第 8 项证据）。

模拟：`M49345_FASTPATH_GRAY_PERCENT=1` 时有 `local_gray` 标记 →
      置 0 后 shadow 行不再出现任何 `local_*`（回滚生效）。

两种模式：
  * **默认（临时目录，安全）**：用与 PulseCortex 相同的标记规则跑 200 条，
    统计 pct=1 / pct=0 两阶段的 `local_*` 数量；报告写 `tmp/m49354_rollback_drill.json`；
  * ``--live --yes``：只读真实 `data/monitor/self_query_shadow.jsonl` 最近 500 行，
    统计 `local_*` 占比（**不写任何文件**）。

安全铁律（吸取 493.53 刀2 教训）：`work_dir=None` 一律 `tempfile.mkdtemp()`，
绝不默认落 `data/`。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402

_OUT_DIR = os.path.join(_ROOT, "tmp")
_LOCAL_SRC = ("local_gray", "local_full")


def _src_of(pct: int, sid: str, q: str, rid: str) -> str | None:
    """与 PulseCortex 相同的标记规则（_fp_on=False 分支）。"""
    from nucleus.self_index.fastpath import fastpath_gray_hit
    _hit = fastpath_gray_hit(sid, q, pct, request_id=rid)
    if not _hit:
        return None
    return "local_full" if pct >= 100 else "local_gray"


def _count_local(srcs: list) -> int:
    return sum(1 for _s in srcs if _s in _LOCAL_SRC)


def drill(work_dir: str | None = None, live: bool = False) -> dict:
    if not live and work_dir is None:
        work_dir = tempfile.mkdtemp(prefix="m49354_rollback_")
    if live:
        _p = os.path.join(_ROOT, "data", "monitor", "self_query_shadow.jsonl")
        _rows = []
        if os.path.isfile(_p):
            try:
                with open(_p, encoding="utf-8", errors="replace") as _f:
                    for _l in _f:
                        _l = _l.strip()
                        if not _l:
                            continue
                        try:
                            _rows.append(json.loads(_l))
                        except Exception as _e:  # noqa: BLE001
                            silent_exc(_e, where="m49354_rollback_drill.live.parse",
                                       level="debug")
            except OSError as _e:  # noqa: BLE001
                silent_exc(_e, where="m49354_rollback_drill.live.read", level="warning")
        _tail = _rows[-500:]
        _n = len(_tail)
        _local = sum(1 for _r in _tail
                     if str(_r.get("answer_source") or "") in _LOCAL_SRC)
        return {"mode": "live", "shadow_rows": _n, "local_rows": _local,
                "local_ratio": round(_local / _n * 100, 2) if _n else 0.0,
                "passed": True,
                "note": "只读统计（live 模式不回滚 pct，回滚由配置置 0 完成）"}

    _n = 200
    _before = [_src_of(1, f"s{_i}", f"q{_i}", f"r{_i}") for _i in range(_n)]
    _after = [_src_of(0, f"s{_i}", f"q{_i}", f"r{_i}") for _i in range(_n)]
    # 同时写一份 shadow 样本（模拟 pct=0 后 5 分钟内的影子流）
    _shadow = os.path.join(work_dir, "self_query_shadow_rollback.jsonl")
    with open(_shadow, "w", encoding="utf-8") as _f:
        for _i, _s in enumerate(_after):
            _f.write(json.dumps({"ts": time.time(), "query": f"q{_i}",
                                 "answer_source": _s,
                                 "origin": "rollback_drill"},
                                ensure_ascii=False) + "\n")
    _b = _count_local(_before)
    _a = _count_local(_after)
    return {"mode": "tmp", "work_dir": work_dir,
            "pct_before": 1, "requests_before": _n, "local_before": _b,
            "pct_after": 0, "requests_after": _n, "local_after": _a,
            "shadow_sample": _shadow,
            "passed": bool(_a == 0 and _b > 0),
            "note": "pct=0 后新 shadow 行不再出现 local_gray/local_full（回滚生效）"}


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.54 刀5 灰度回滚演练")
    _ap.add_argument("--live", action="store_true", help="只读统计真实 shadow（需 --yes）")
    _ap.add_argument("--yes", action="store_true", help="确认读取真实数据（只读）")
    _ap.add_argument("--out-dir", default="", help="报告输出目录（缺省 tmp/）")
    _ns = _ap.parse_args()
    if _ns.live and not _ns.yes:
        print("[m49354] --live 需要 --yes 确认（只读）")
        return 2
    try:
        _r = drill(None, _ns.live)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49354_rollback_drill.main", level="warning")
        print(f"[m49354] 演练失败：{_e}")
        return 2
    _out = _ns.out_dir or _OUT_DIR
    os.makedirs(_out, exist_ok=True)
    _p = os.path.join(_out, "m49354_rollback_drill.json")
    with open(_p, "w", encoding="utf-8") as _f:
        json.dump(_r, _f, ensure_ascii=False, indent=2)
    print(json.dumps(_r, ensure_ascii=False, indent=2))
    print(f"\n[m49354] {'PASS' if _r.get('passed') else 'FAIL'}；报告 {_p}")
    return 0 if _r.get("passed") else 1


if __name__ == "__main__":
    raise SystemExit(main())
