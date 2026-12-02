# -*- coding: utf-8 -*-
"""★493.186B：把 recovery_staging_186 并入正式 parquet（默认只预演，--apply 才写）。

安全设计：
  - 默认 dry-run，只读不写；
  - --apply 前强制检查：无 python.exe 进程（曈曈必须已停）、staging∩现库 node_id 必须为 0；
  - 先整目录备份 parquet → parquet_pre186，并校验行数；
  - 只「追加文件」到 evol_level=* 分区（现库行不动），失败可删掉追加的文件回滚；
  - 强制行数校验：合并后 = 合并前 + 追加行数。
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import shutil
import subprocess
import sys
import time

import pyarrow.parquet as pq

import os as _os187
import sys as _sys187
_p187 = _os187.path.dirname(_os187.path.abspath(__file__))
while _p187 and not _os187.path.isfile(_os187.path.join(_p187, "nucleus", "_silent_except.py")):
    _np187 = _os187.path.dirname(_p187)
    if _np187 == _p187:
        break
    _p187 = _np187
if _p187 and _p187 not in _sys187.path:
    _sys187.path.insert(0, _p187)
from nucleus._silent_except import silent_exc

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
LIVE = os.path.join(ROOT, "data", "knowledge", "parquet")
PRE = os.path.join(ROOT, "data", "knowledge", "parquet_pre186")
STG = os.path.join(ROOT, "data", "knowledge", "recovery_staging_186")
REPORT = os.path.join(STG, "merge_report.json")


def _rows(d: str) -> int:
    return sum(pq.read_metadata(f).num_rows
               for f in glob.glob(os.path.join(d, "**", "*.parquet"), recursive=True))


def _level_rows(d: str) -> dict:
    out = {}
    for _p in glob.glob(os.path.join(d, "evol_level=*")):
        out[os.path.basename(_p).split("=")[-1]] = _rows(_p)
    return out


def _ids(d: str) -> set:
    _s = set()
    for _f in glob.glob(os.path.join(d, "**", "*.parquet"), recursive=True):
        _s.update(pq.read_table(_f, columns=["node_id"]).column("node_id").to_pylist())
    return _s


def _python_running() -> list:
    try:
        _o = subprocess.run(["tasklist"], capture_output=True, text=True, encoding="gbk", errors="replace", timeout=30).stdout
    except Exception as _e:
        silent_exc(_e, where="merge_recovered_186._python_running", level="debug")
        return []
    return [_l for _l in _o.splitlines() if "python.exe" in _l.lower()]


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.186B 合并 staging 到正式 parquet")
    _ap.add_argument("--apply", action="store_true", help="真正写入（默认只预演）")
    _a = _ap.parse_args()

    _procs = _python_running()
    _live_before = _rows(LIVE)
    _lv_before = _level_rows(LIVE)
    _stg_rows = _rows(STG)
    _lv_stg = _level_rows(STG)
    _overlap = _ids(STG) & _ids(LIVE)
    print(f"[186B] live={_live_before} {_lv_before}")
    print(f"[186B] staging={_stg_rows} {_lv_stg} | 与现库重叠={len(_overlap)}")
    print(f"[186B] python 进程数={len(_procs)}")

    _plan = [(_l, os.path.join(STG, f"evol_level={_l}"), os.path.join(LIVE, f"evol_level={_l}"))
             for _l in sorted(_lv_stg) if _lv_stg.get(_l)]
    print(f"[186B] 预演：将追加 {len(_plan)} 个分区文件，预计行数 {_live_before} → "
          f"{_live_before + _stg_rows - len(_overlap)}")
    for _l, _src, _dst in _plan:
        print(f"        {_l}: +{_lv_stg[_l]} 行 → {os.path.relpath(_dst, ROOT)}")

    if not _a.apply:
        print("[186B] dry-run 结束（未写任何文件）。加 --apply 执行。")
        return 0

    if _procs:
        print("[186B] 拒绝执行：检测到 python.exe 进程，曈曈可能仍在运行——必须先停框。")
        for _l in _procs[:5]:
            print("        ", _l.strip())
        return 2
    if _overlap:
        print(f"[186B] 拒绝执行：staging 与现库有 {len(_overlap)} 个相同 node_id，需先剔除。")
        return 3

    # 1) 备份
    if os.path.isdir(PRE):
        raise SystemExit(f"[186B] 备份目录已存在，拒绝覆盖: {PRE}")
    _t = time.time()
    shutil.copytree(LIVE, PRE)
    _pre_rows = _rows(PRE)
    print(f"[186B] 备份完成: {os.path.relpath(PRE, ROOT)} rows={_pre_rows} 耗时={time.time() - _t:.1f}s")
    if _pre_rows != _live_before:
        raise SystemExit(f"[186B] 备份行数不符 {_pre_rows} != {_live_before}")

    # 2) 追加（只加新文件，不动现库文件）
    _added = []
    try:
        for _l, _src, _dst in _plan:
            os.makedirs(_dst, exist_ok=True)
            for _f in glob.glob(os.path.join(_src, "*.parquet")):
                _target = os.path.join(_dst, "recovered_186_" + os.path.basename(_f))
                if os.path.exists(_target):
                    raise SystemExit(f"[186B] 目标已存在，拒绝覆盖: {_target}")
                shutil.copy2(_f, _target)
                _added.append(_target)
                print(f"[186B] 追加: {os.path.relpath(_target, ROOT)}")
    except Exception as _e:
        print(f"[186B] 追加失败，回滚已追加文件: {type(_e).__name__}: {_e}")
        for _p in _added:
            try:
                os.remove(_p)
            except Exception as _re:
                silent_exc(_re, where="merge_recovered_186.rollback_remove", level="debug")
        raise

    # 3) 校验
    _live_after = _rows(LIVE)
    _lv_after = _level_rows(LIVE)
    _expect = _live_before + _stg_rows - len(_overlap)
    print(f"[186B] 合并后 live={_live_after} {_lv_after} | 期望={_expect}")
    if _live_after != _expect:
        raise SystemExit(f"[186B] 行数校验失败 {_live_after} != {_expect}")

    _rep = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "live_before": _live_before, "live_before_by_level": _lv_before,
        "staging_rows": _stg_rows, "staging_by_level": _lv_stg,
        "overlap": len(_overlap), "added_files": [os.path.relpath(p, ROOT) for p in _added],
        "live_after": _live_after, "live_after_by_level": _lv_after,
        "expected": _expect, "backup": os.path.relpath(PRE, ROOT),
        "backup_rows": _pre_rows, "elapsed_s": round(time.time() - _t, 1),
    }
    with open(REPORT, "w", encoding="utf-8") as _f:
        json.dump(_rep, _f, ensure_ascii=False, indent=1)
    print(f"[186B] 完成，报告={os.path.relpath(REPORT, ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
