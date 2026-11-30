#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""493.31 刀0 验收脚本：**真实 data/** 上模拟重启两次，跑任务书验证锚点。

为什么单独成脚本而不放进 pytest：
  * 刀0 明确要求「不能再用 tmp_path 合成 sidecar 验证——必须用真实 data/」；
  * 刀2 又要求「跑全量 pytest 后生产 data mtime 零变化」——由 pytest 去写真实
    data/ 会同时违反两条。故把「真实数据验收」与「隔离回归测试」分开：
      本脚本（运维验收，写真实 data/，是修复动作本身）
      tests/test_m49331.py（pytest 回归，tmp_path 隔离，零写生产）
  * 「重启」等价语义：``VerificationLearningHub()`` 新建实例会 ``_load()`` 从磁盘
    重新加载 —— 与进程重启后单例重建完全一致。每轮新建实例 = 一次冷启动。

用法：
    python tools/m49331_verify_restart.py            # 连续两轮冷启动 + 锚点
    python tools/m49331_verify_restart.py --check    # 只读核对当前锚点
"""
from __future__ import annotations

import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from nucleus.mnemosyne.ledger_selfheal import diagnose, selfheal_on_startup
from nucleus.mnemosyne.verification_learning_hub import VerificationLearningHub

_VL = os.path.join("data", "verification_learning.json")
_REC = os.path.join("data", "self_index", "ledger_recovery_links.json")


def anchor() -> dict:
    """任务书验证锚点（逐字）：主账 applied≥1 且 sidecar 每条 vl_id 可在主账解析。"""
    _entries = json.load(open(_VL, encoding="utf-8")).get("entries", [])
    _applied = [e for e in _entries if e.get("applied")]
    _main = {e.get("id") for e in _entries}
    _chains = json.load(open(_REC, encoding="utf-8")).get("chains", {})
    _dangling = [(rid, c.get("vl_id", "")) for rid, c in _chains.items()
                 if not any(e.get("id") == c.get("vl_id", "") for e in _entries)]
    return {
        "main_entries": len(_entries),
        "main_applied": len(_applied),
        "applied_ids": [e.get("id") for e in _applied],
        "chains": len(_chains),
        "dangling": _dangling,
        "anchor_applied_ge_1": len(_applied) >= 1,
        "anchor_vl_ids_resolvable": not _dangling,
        "PASS": len(_applied) >= 1 and not _dangling,
    }


def simulate_restart(n: int) -> dict:
    """第 n 次冷启动：新建 hub（从磁盘 _load）→ 启动钩子自愈 → 锚点。"""
    _hub = VerificationLearningHub()       # = 重启：新进程单例，_load() 读真实盘
    _before = diagnose()
    _res = selfheal_on_startup(hub=_hub)  # main.start 启动钩子的等价调用
    _after = _res.get("after") or {}
    return {
        "restart": n,
        "hub_entries_in_memory": len(_hub._entries),
        "before_applied": _before.get("main_applied"),
        "before_dangling": len(_before.get("dangling", [])),
        "selfheal_status": _res.get("status"),
        "replayed": len(_res.get("replayed", [])),
        "after_applied": _after.get("main_applied"),
        "after_dangling": len(_after.get("dangling", [])),
        "anchor": anchor(),
    }


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.31 刀0 真实 data 两轮重启验收")
    _ap.add_argument("--check", action="store_true", help="只读核对，不做自愈")
    _ns = _ap.parse_args()
    if _ns.check:
        _a = anchor()
        print(json.dumps(_a, ensure_ascii=False, indent=2))
        return 0 if _a["PASS"] else 1
    print("=" * 72)
    print("重启前诊断:", json.dumps(
        {k: v for k, v in diagnose().items()
         if k in ("main_entries", "main_applied", "applied_rules",
                  "chains", "dangling", "healthy")},
        ensure_ascii=False, default=str))
    _out = []
    for _n in (1, 2):
        _r = simulate_restart(_n)
        _out.append(_r)
        print(f"冷启动 #{_n}: status={_r['selfheal_status']} "
              f"重放={_r['replayed']} "
              f"applied {_r['before_applied']}→{_r['after_applied']} "
              f"悬空链 {_r['before_dangling']}→{_r['after_dangling']} "
              f"锚点PASS={_r['anchor']['PASS']}")
    print("=" * 72)
    _final = anchor()
    print(json.dumps(_final, ensure_ascii=False, indent=2))
    _ok = all(r["anchor"]["PASS"] for r in _out)
    # 幂等：第 2 轮应零重放
    _idempotent = _out[1]["replayed"] == 0 and _out[1]["selfheal_status"] == "healthy"
    print(f"两轮锚点全通过={_ok} | 第二轮幂等(零重放)={_idempotent}")
    return 0 if _ok and _idempotent else 1


if __name__ == "__main__":
    raise SystemExit(main())
