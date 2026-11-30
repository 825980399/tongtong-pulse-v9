#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.82 刀2（#30 全量回归闸）：一次跑完 tests/ 全量，产出 summary.json。

字段（任务书硬要求）：`total / passed / failed / skipped / elapsed_sec / failures[]`。

并行说明（诚实）：
  * 本项目有大量共享 `data/`、`tmp/`、多进程用例，**并行有互相打架风险**（星轨 493.77 提醒）；
  * 本 runner 默认 `--workers 4` 只作「一次跑完 + 落 summary」的工程手段，
    **summary 里的失败项必须在单线程复跑确认**后才可判定为「真失败」；
  * `--workers 1` 即单线程全量（慢，但口径最硬）。

用法：
    python -X utf8 tools/m49382_full_regression.py --workers 4
    python -X utf8 tools/m49382_full_regression.py --workers 1
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

_TESTS = os.path.join(_ROOT, "tests")
_TMP = os.path.join(_ROOT, "tmp")
_OUT = os.path.join(_ROOT, "data", "monitor", "summary.json")

_FILES = sorted(
    os.path.relpath(os.path.join(_dp, _f), _ROOT).replace("\\", "/")
    for _dp, _dn, _fns in os.walk(_TESTS)
    for _f in _fns
    if _f.startswith("test_") and _f.endswith(".py"))

_COUNT_RE = re.compile(r"(\d+)\s+(passed|failed|errors?|skipped|xfailed|xpassed|warnings?)")


def _parse_tail(_txt: str) -> dict:
    """从 pytest 尾部汇总行解析计数（多行取最后一次）。"""
    _out = {"passed": 0, "failed": 0, "error": 0, "skipped": 0,
            "xfailed": 0, "xpassed": 0}
    for _ln in _txt.splitlines()[::-1][:40]:
        _hit = False
        for _n, _k in _COUNT_RE.findall(_ln):
            _kk = "error" if _k.startswith("error") else _k
            if _kk in _out:
                _out[_kk] += int(_n)
                _hit = True
        if _hit and ("passed" in _ln or "failed" in _ln or "error" in _ln):
            break
    return _out


def _run_chunk(_files: list[str], _idx: int) -> dict:
    _logp = os.path.join(_TMP, f"_m49382_rc_{_idx}.txt")
    os.makedirs(_TMP, exist_ok=True)
    with open(_logp, "w", encoding="utf-8") as _lf:
        _t0 = time.time()
        _p = subprocess.run(
            [sys.executable, "-X", "utf8", "-m", "pytest", *_files,
             "-q", "--tb=line", "-rf", "--no-header", "-p", "no:cacheprovider"],
            cwd=_ROOT, stdout=_lf, stderr=subprocess.STDOUT,
            # ★493.82 刀2 补强：`stdin=DEVNULL` —— 运行环境的 safe-delete 保护会打
            #   `[safe-delete][SAFE_DELETE_BULK_CONFIRM_REQUIRED]` 交互提示（不在本仓库代码里），
            #   若继承了 TTY 会打断 pytest 的汇总行与 `-rf` 失败清单（实测 4 片全被截断）。
            #   关掉 stdin 后它读不到输入，就不会再吐出打断输出的提示。
            stdin=subprocess.DEVNULL)
        _el = round(time.time() - _t0, 1)
    _txt = ""
    try:
        with open(_logp, encoding="utf-8", errors="replace") as _f:
            _txt = _f.read()
    except OSError as _e:  # noqa: BLE001
        from nucleus._silent_except import silent_exc
        silent_exc(_e, where="m49382_full_regression.read_log", level="debug")
    _fails = [_ln.strip() for _ln in _txt.splitlines()
              if _ln.startswith("FAILED ") or _ln.startswith("ERROR ")]
    return {"idx": _idx, "files": len(_files), "returncode": _p.returncode,
            "elapsed_sec": _el, "log": os.path.relpath(_logp, _ROOT),
            "counts": _parse_tail(_txt), "failures": _fails}


def main() -> int:
    _ap = argparse.ArgumentParser()
    _ap.add_argument("--workers", type=int, default=4)
    _ap.add_argument("--limit", type=int, default=0,
                     help="只跑前 N 个文件（0=全量；仅用于 smoke）")
    _ns = _ap.parse_args()
    _w = max(1, int(_ns.workers))
    _files = _FILES[:_ns.limit] if _ns.limit else _FILES
    if not _files:
        print("[m49382] 未找到测试文件")
        return 2
    print(f"[m49382] files={len(_files)} workers={_w}", flush=True)

    _t0 = time.time()
    _chunks = [_files[i::_w] for i in range(_w)]
    _procs = []
    if _w == 1:
        _results = [_run_chunk(_files, 0)]
    else:
        for _i, _c in enumerate(_chunks):
            if not _c:
                continue
            _logp = os.path.join(_TMP, f"_m49382_rc_{_i}.txt")
            os.makedirs(_TMP, exist_ok=True)
            _lf = open(_logp, "w", encoding="utf-8")
            _p = subprocess.Popen(
                [sys.executable, "-X", "utf8", "-m", "pytest", *_c,
                 "-q", "--tb=line", "-rf", "--no-header", "-p", "no:cacheprovider"],
                cwd=_ROOT, stdout=_lf, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL)
            _procs.append({"i": _i, "p": _p, "log": _lf, "path": _logp,
                           "files": len(_c), "t0": time.time()})
            print(f"[m49382] started worker {_i} ({len(_c)} files)", flush=True)
        _results = []
        while len(_results) < len(_procs):
            _results = []
            for _x in _procs:
                if _x["p"].poll() is None:
                    continue
                _x["log"].close()
                _txt = ""
                try:
                    with open(_x["path"], encoding="utf-8", errors="replace") as _f:
                        _txt = _f.read()
                except OSError as _e:  # noqa: BLE001
                    from nucleus._silent_except import silent_exc
                    silent_exc(_e, where="m49382_full_regression.read",
                               level="debug")
                _results.append({
                    "idx": _x["i"], "files": _x["files"],
                    "returncode": _x["p"].returncode,
                    "elapsed_sec": round(time.time() - _x["t0"], 1),
                    "log": os.path.relpath(_x["path"], _ROOT),
                    "counts": _parse_tail(_txt),
                    "failures": [_ln.strip() for _ln in _txt.splitlines()
                                 if _ln.startswith("FAILED ")
                                 or _ln.startswith("ERROR ")]})
            _done = len(_results)
            print(f"[m49382] {_done}/{len(_procs)} done, "
                  f"{time.time() - _t0:.0f}s", flush=True)
            if _done < len(_procs):
                time.sleep(20)

    _tot = {"passed": 0, "failed": 0, "error": 0, "skipped": 0,
            "xfailed": 0, "xpassed": 0}
    _fails: list[str] = []
    for _r in _results:
        for _k in _tot:
            _tot[_k] += int((_r.get("counts") or {}).get(_k, 0))
        _fails.extend(_r.get("failures") or [])

    _summary = {
        "batch": "493.82",
        "ts": round(time.time(), 3),
        "mode": ("single" if _w == 1 else f"parallel-{_w}"),
        "note": ("并行口径仅用于一次跑完；failure 项需单线程复跑确认"
                 if _w > 1 else "单线程口径（最硬）"),
        "files_total": len(_files),
        "total": _tot["passed"] + _tot["failed"] + _tot["error"] + _tot["skipped"],
        **({k: _tot[k] for k in _tot}),
        "elapsed_sec": round(time.time() - _t0, 1),
        "failure_count": len(_fails),
        "failures": _fails,
        "chunks": _results,
    }
    os.makedirs(os.path.dirname(_OUT), exist_ok=True)
    with open(_OUT, "w", encoding="utf-8") as _f:
        json.dump(_summary, _f, ensure_ascii=False, indent=2)
    print("\n[m49382] SUMMARY", json.dumps(
        {k: _summary[k] for k in ("mode", "files_total", "total", "passed",
                                  "failed", "error", "skipped",
                                  "failure_count", "elapsed_sec")},
        ensure_ascii=False))
    print(f"[m49382] -> {os.path.relpath(_OUT, _ROOT)}")
    return 0 if _summary["failure_count"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
