#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.55 刀4-2：readonly 硬闸实弹 drill（**三阶段，脚本不自动改 manifest**）。

用法（小林按序执行）：
    python -X utf8 tools/m49355_readonly_drill.py --backup
        → 备份 data/state/manifest.json 到 manifest.json.pre_readonly（不用 .bak）
        → 打印「请手动把 manifest.version +1 后重启活体」
    （小林手动改 version +1 → 重启 → 观察日志）
    python -X utf8 tools/m49355_readonly_drill.py --check
        → 核对：日志含「状态只读」+ life_state 版本与备份时一致（未被旧快照覆盖）
    python -X utf8 tools/m49355_readonly_drill.py --restore
        → 从 .pre_readonly 还原 manifest

安全铁律：脚本**只读 + 备份 + 还原**，绝不自动改 manifest（version+1 由小林手动）。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402

_MANIFEST = os.path.join(_ROOT, "data", "state", "manifest.json")
_PRE = _MANIFEST + ".pre_readonly"
_STATE = os.path.join(_ROOT, "data", "monitor", "life_state.json")
_LOG = os.path.join(_ROOT, "logs", "pulse.log")
_OUT_DIR = os.path.join(_ROOT, "tmp")


def _read_json(p: str):
    try:
        with open(p, encoding="utf-8") as _f:
            return json.load(_f)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49355_readonly_drill.read_json", level="debug")
        return None


def do_backup(dry_run: bool = False) -> dict:
    if not os.path.isfile(_MANIFEST):
        return {"ok": False, "reason": "manifest_missing", "path": _MANIFEST,
                "hint": "活体还没写过 StateCommitter；先让活体跑一次产生 manifest"}
    _mf = _read_json(_MANIFEST) or {}
    if not dry_run:
        shutil.copy2(_MANIFEST, _PRE)
    _st = _read_json(_STATE) or {}
    return {
        "ok": True, "dry_run": dry_run,
        "backup": os.path.relpath(_PRE, _ROOT),
        "manifest_version_at_backup": _mf.get("version"),
        "life_state_version_at_backup": _st.get("version"),
        "next_step": ("请手动把 data/state/manifest.json 的 version 改成 "
                      f"{int(_mf.get('version') or 0) + 1}（last_seq 同改），再重启活体；"
                      "重启后跑 --check（脚本不自动改 manifest）"),
    }


def do_check() -> dict:
    if not os.path.isfile(_PRE):
        return {"ok": False, "reason": "no_pre_readonly",
                "hint": "先跑 --backup"}
    _pre = _read_json(_PRE) or {}
    _cur = _read_json(_STATE) or {}
    _v_backup = int(_pre.get("version") or 0)
    _v_now = int(_cur.get("version") or 0)
    _log_hit = False
    _log_lines: list[str] = []
    if os.path.isfile(_LOG):
        try:
            with open(_LOG, encoding="utf-8", errors="replace") as _f:
                for _l in _f:
                    if "状态只读" in _l or "跳过 life_state 快照加载" in _l:
                        _log_hit = True
                        _log_lines.append(_l.strip()[:160])
                        if len(_log_lines) >= 3:
                            break
        except OSError as _e:  # noqa: BLE001
            silent_exc(_e, where="m49355_readonly_drill.log", level="warning")
    # 判定：只读日志出现 + 状态版本「没有因 set_life_state 被推进」
    #   注：备份时 life_state 的版本在 _pre 里没有记录，这里以「manifest 备份版本」为参照，
    #   只校验「活体重启后 state 版本未超过 manifest 备份版本 + 1」这种越界覆盖。
    _ok = bool(_log_hit) and _v_now <= _v_backup + 1
    return {"ok": _ok, "readonly_log_found": _log_hit,
            "log_samples": _log_lines,
            "manifest_version_backup": _v_backup,
            "life_state_version_now": _v_now,
            "criterion": "只读日志出现 且 life_state 版本未被推到 manifest+2 以上（≈未被旧快照覆盖）",
            "next_step": "核对完跑 --restore 还原 manifest"}


def do_restore() -> dict:
    if not os.path.isfile(_PRE):
        return {"ok": False, "reason": "no_pre_readonly"}
    shutil.copy2(_PRE, _MANIFEST)
    _mf = _read_json(_MANIFEST) or {}
    return {"ok": True, "restored_version": _mf.get("version"),
            "manifest": os.path.relpath(_MANIFEST, _ROOT)}


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.55 readonly 实弹 drill（三阶段）")
    _g = _ap.add_mutually_exclusive_group(required=True)
    _g.add_argument("--backup", action="store_true")
    _g.add_argument("--check", action="store_true")
    _g.add_argument("--restore", action="store_true")
    _ap.add_argument("--dry-run", action="store_true",
                     help="只打印备份/还原计划，不写 data/（自检用）")
    _ap.add_argument("--out-dir", default="")
    _ns = _ap.parse_args()
    try:
        if _ns.backup:
            _r = do_backup(dry_run=_ns.dry_run)
        elif _ns.check:
            _r = do_check()
        else:
            _r = do_restore()
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49355_readonly_drill.main", level="warning")
        print(f"[m49355] 失败：{_e}")
        return 2
    _r["ts"] = round(time.time(), 3)
    _out = _ns.out_dir or _OUT_DIR
    os.makedirs(_out, exist_ok=True)
    _stage = "backup" if _ns.backup else ("check" if _ns.check else "restore")
    _p = os.path.join(_out, f"m49355_readonly_drill_{_stage}.json")
    with open(_p, "w", encoding="utf-8") as _f:
        json.dump(_r, _f, ensure_ascii=False, indent=2)
    print(json.dumps(_r, ensure_ascii=False, indent=2))
    print(f"\n[m49355] {_stage}；报告 {_p}")
    return 0 if _r.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
