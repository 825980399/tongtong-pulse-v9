#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.61 刀7：重启前备份 + 重启后 5 项验证清单（**路灯不执行重启**）。

本批不碰进程，重启权在小林。本工具只做两件事：
  1. `--backup`：把 7 类状态文件复制到 `data/.bak_49361/`，并写
     `data/state/legacy_reject_snapshot.json`（刀2 启动时要读的 L2 rejected 快照）；
  2. `--list`：打印重启后 5 项验证清单（照单执行）。

备份**只复制不删除**原件；`.bak_49361/` 与源文件同级，便于回滚。

用法：
    python -X utf8 tools/m49361_restart_checklist.py --backup
    python -X utf8 tools/m49361_restart_checklist.py --list
    python -X utf8 tools/m49361_restart_checklist.py --backup --dry-run
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402

_BAK_DIR = os.path.join(_ROOT, "data", ".bak_49361")
_LEGACY_SNAP = os.path.join(_ROOT, "data", "state", "legacy_reject_snapshot.json")
_HEALTH = os.path.join(_ROOT, "data", "monitor", "health_snapshot.json")

# 备份清单（任务书刀7 的 7 类；WAL 三代一起备）
_FILES = [
    ("data/state/manifest.json", "state_manifest.json"),
    ("data/state/manifest.json.bak", "manifest.json.bak"),
    ("data/state/life_state.wal", "life_state.wal"),
    ("data/state/life_state.wal.1", "life_state.wal.1"),
    ("data/state/life_state.wal.2", "life_state.wal.2"),
    ("data/state/emotion_state.wal", "emotion_state.wal"),
    ("data/monitor/life_state.json", "life_state.json"),
    ("data/monitor/emotion_state.json", "emotion_state.json"),
    ("data/patches/pending_patches.json", "pending_patches.json"),
]

_CHECKLIST = [
    ("① 7 类 fastpath",
     "7/7 action 命中；`Cortex连肝` 返回真答关系（module.relation）或明确 out_of_scope；"
     "首调 ≤1s（预热后实测 27ms）"),
    ("② L2 账本",
     "触发拒绝后 `backpressure.L2.reject_layer>0` 且带 event_type；"
     "`legacy_unattributed` = 启动时 rejected 快照（本批实测 1166，不硬编码 784）"),
    ("③ manifest v2",
     "`schema=state_manifest/2`；`states` 含 life_state + emotion_state；"
     "v1 可读；v2→v1 可回滚（.bak）；gate1 WAL drill 重跑不破"),
    ("④ tracemalloc",
     "有值且 10min 一次不卡（`M339_TRACEMALLOC_MODE=resident`）；"
     "A/B 对比 `off` vs `resident` 的 steady/RSS/p95 差 ≤5%，否则降频或关闭"),
    ("⑤ smoke + 2h",
     "心跳 12 拍；自查询答身份（self.identity）；"
     "2h `max steady<10`、`RSS<8GB`、`step<1GB`、steady 样本 ≥12"),
]


def _read_json(path: str):
    try:
        if not os.path.isfile(path):
            return None
        with open(path, encoding="utf-8", errors="replace") as _f:
            return json.load(_f)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49361_restart_checklist.read", level="debug")
        return None


def do_backup(dry_run: bool = False) -> dict:
    _rows = []
    for _rel, _name in _FILES:
        _src = os.path.join(_ROOT, _rel.replace("/", os.sep))
        _dst = os.path.join(_BAK_DIR, _name)
        _exists = os.path.isfile(_src)
        _size = os.path.getsize(_src) if _exists else 0
        if _exists and not dry_run:
            try:
                os.makedirs(_BAK_DIR, exist_ok=True)
                shutil.copy2(_src, _dst)
            except OSError as _e:  # noqa: BLE001
                silent_exc(_e, where="m49361_restart_checklist.copy", level="warning")
                _exists = False
        _rows.append({"src": _rel, "backup": os.path.relpath(_dst, _ROOT),
                      "exists": _exists, "size": _size})
    # 刀2 的启动快照：当前 L2 rejected（停机前写，重启后 `_m49361_read_legacy_rejected` 读）
    _bp = ((_read_json(_HEALTH) or {}).get("backpressure") or {})
    _rej = ((_bp.get("L2") or {}).get("rejected"))
    _snap_written = False
    if isinstance(_rej, (int, float)) and not dry_run:
        try:
            os.makedirs(os.path.dirname(_LEGACY_SNAP), exist_ok=True)
            with open(_LEGACY_SNAP, "w", encoding="utf-8") as _f:
                json.dump({"legacy_rejected": int(_rej),
                           "source": "health_snapshot.backpressure.L2.rejected",
                           "ts": round(time.time(), 3),
                           "caveat": "刀2 启动读此值作 legacy_unattributed，不做 event_type 回填"},
                          _f, ensure_ascii=False, indent=2)
            _snap_written = True
        except OSError as _e:  # noqa: BLE001
            silent_exc(_e, where="m49361_restart_checklist.snap", level="warning")
    return {"backup_dir": os.path.relpath(_BAK_DIR, _ROOT), "dry_run": dry_run,
            "files": _rows, "existing": sum(1 for r in _rows if r["exists"]),
            "legacy_rejected_snapshot": (int(_rej) if isinstance(_rej, (int, float)) else None),
            "snapshot_written": _snap_written,
            "note": "只复制不删除；重启后按 --list 的 5 项验证，失败用 .bak_49361/ 回滚"}


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.61 刀7 重启备份 + 验证清单")
    _g = _ap.add_mutually_exclusive_group()
    _g.add_argument("--backup", action="store_true")
    _g.add_argument("--list", action="store_true")
    _ap.add_argument("--dry-run", action="store_true")
    _ns = _ap.parse_args()
    if _ns.list or not _ns.backup:
        print("重启后 5 项验证清单（小林执行）：")
        for _n, _d in _CHECKLIST:
            print(f"  {_n}：{_d}")
        return 0
    try:
        _r = do_backup(_ns.dry_run)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49361_restart_checklist.main", level="warning")
        print(f"[m49361] 备份失败：{_e}")
        return 2
    print(json.dumps(_r, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
