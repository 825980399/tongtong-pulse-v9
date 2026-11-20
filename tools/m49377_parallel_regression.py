# -*- coding: utf-8 -*-
"""493.77 全量回归并行 runner（不装 xdist，用 6 个子进程分片）。

用法：
    python -X utf8 tools/m49377_parallel_regression.py [--workers 6]

产物：tmp/_rc_<i>.txt（每片原始输出）+ tmp/_m49377_regression_summary.json
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import subprocess
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_TESTS = os.path.join(_ROOT, "tests")

if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
from nucleus._silent_except import silent_exc  # noqa: E402
_TMP = os.path.join(_ROOT, "tmp")


def main() -> int:
    _ap = argparse.ArgumentParser()
    _ap.add_argument("--workers", type=int, default=6)
    _ap.add_argument("--pattern", default="test_*.py")
    _ns = _ap.parse_args()
    _w = max(1, int(_ns.workers))

    _files = sorted(glob.glob(os.path.join(_TESTS, _ns.pattern)))
    if not _files:
        print("[reg] no test files")
        return 2
    os.makedirs(_TMP, exist_ok=True)
    _rels = [os.path.relpath(_f, _ROOT).replace("\\", "/") for _f in _files]
    _batches = [_rels[i::_w] for i in range(_w)]
    print(f"[reg] files={len(_rels)} workers={_w} "
          f"batch_sizes={[len(b) for b in _batches]}", flush=True)

    _procs = []
    for _i, _b in enumerate(_batches):
        if not _b:
            continue
        _logp = os.path.join(_TMP, f"_rc_{_i}.txt")
        _log = open(_logp, "w", encoding="utf-8")
        _p = subprocess.Popen(
            [sys.executable, "-X", "utf8", "-m", "pytest", *_b,
             "-q", "--tb=line", "--no-header", "-p", "no:cacheprovider"],
            cwd=_ROOT, stdout=_log, stderr=subprocess.STDOUT)
        _procs.append({"i": _i, "p": _p, "log": _log, "path": _logp,
                       "files": len(_b)})
        print(f"[reg] started worker {_i} ({len(_b)} files)", flush=True)

    _t0 = time.time()
    _done = 0
    while _done < len(_procs):
        _done = sum(1 for _x in _procs if _x["p"].poll() is not None)
        _alive = len(_procs) - _done
        print(f"[reg] {_done}/{len(_procs)} done, {_alive} running, "
              f"{time.time() - _t0:.0f}s", flush=True)
        if _done >= len(_procs):
            break
        time.sleep(20)

    _summary = {"workers": _w, "files": len(_rels), "elapsed_sec": round(time.time() - _t0, 1),
                "batches": []}
    _tot = {"passed": 0, "failed": 0, "error": 0, "skipped": 0, "xfailed": 0}
    _failed_lines: list[str] = []
    for _x in _procs:
        _x["log"].close()
        _txt = ""
        try:
            with open(_x["path"], encoding="utf-8", errors="replace") as _f:
                _txt = _f.read()
        except OSError as _e:  # noqa: BLE001
            silent_exc(_e, where="m49377_parallel_regression.read_log", level="debug")
        _tail = _txt.strip().splitlines()[-1] if _txt.strip() else "(empty)"
        _row = {"worker": _x["i"], "files": _x["files"],
                "returncode": _x["p"].returncode, "tail": _tail,
                "log": os.path.relpath(_x["path"], _ROOT)}
        _summary["batches"].append(_row)
        for _ln in _txt.splitlines():
            if _ln.startswith("FAILED ") or _ln.startswith("ERROR "):
                _failed_lines.append(_ln.strip())
        # 粗解析计数
        import re
        for _k in ("passed", "failed", "error", "skipped", "xfailed"):
            _m = re.search(rf"(\d+) {_k}", _tail)
            if _m:
                _tot[_k] += int(_m.group(1))
    _summary["totals"] = _tot
    _summary["failed_lines"] = _failed_lines[:120]
    _summary["failed_count"] = len(_failed_lines)
    _out = os.path.join(_TMP, "_m49377_regression_summary.json")
    with open(_out, "w", encoding="utf-8") as _f:
        json.dump(_summary, _f, ensure_ascii=False, indent=2)

    print("\n=== SUMMARY ===")
    print(json.dumps(_tot, ensure_ascii=False))
    print(f"failed_lines={len(_failed_lines)}  report={os.path.relpath(_out, _ROOT)}")
    for _ln in _failed_lines[:30]:
        print("  " + _ln)
    return 0 if (len(_failed_lines) == 0) else 1


if __name__ == "__main__":
    raise SystemExit(main())
