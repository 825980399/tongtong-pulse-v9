#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.83 刀1：全量回归失败清单返工（**junitxml 结构化输出** + 单线程）。

## 为什么不用 493.82 的做法

493.82 用 `subprocess.PIPE` 抓 pytest stdout，结果汇总行与 `FAILED path::test`
清单被 `[safe-delete][SAFE_DELETE_BULK_CONFIRM_REQUIRED]` 非 TTY 提示打断
⇒ `summary.json` 的 `failures` 为空，420 条失败拿不到条目。

## 本版做法

1. **`--junitxml`**：pytest 把每个 testcase 的 pass/fail/skip + failure message
   写进 XML 文件，**完全不依赖 stdout**，不怕任何提示打断；
2. **单线程**（`--workers 1` 默认，即一次 `pytest` 调用，不分片）：避免 493.82
   并行共享 `data/`、`tmp/` 的互相干扰假失败；
3. 解析 XML → `failures[]`（`path::test` + `type` 分类 + `message` 摘要）+ 分类汇总。

## 失败分类口径（刀1 要求 4）

| type | 判据 |
|---|---|
| `import_error` | message 含 ModuleNotFoundError / ImportError / cannot import |
| `attribute_error` | 含 AttributeError / has no attribute |
| `assertion` | 含 AssertionError / assert |
| `env_dependency` | 含 FileNotFoundError / PermissionError / ConnectionError / Timeout / OSError |
| `collection_error` | testcase classname 为空或 name 含 `_ERROR` |
| `other` | 其余 |
| **`historical`** | 命中 `data/monitor/known_failures_49383.json` 白名单（人工确认的历史失败） |

用法：
    python -X utf8 tools/m49383_full_regression.py                 # 单线程全量
    python -X utf8 tools/m49383_full_regression.py --limit 30      # smoke（前 30 文件）
    python -X utf8 tools/m49383_full_regression.py --from-xml      # 只重解析已有 XML
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402

_TESTS = os.path.join(_ROOT, "tests")
_TMP = os.path.join(_ROOT, "tmp")
_XML = os.path.join(_TMP, "junit_49383.xml")
_OUT = os.path.join(_ROOT, "data", "monitor", "summary.json")
_CLASS_SUMMARY = os.path.join(_ROOT, "data", "monitor",
                              "failure_class_summary_49383.json")


def _classify(_msg: str, _name: str, _classname: str) -> str:
    _m = str(_msg or "")
    if any(_k in _m for _k in ("ModuleNotFoundError", "ImportError",
                               "cannot import", "No module named")):
        return "import_error"
    if "AttributeError" in _m or "has no attribute" in _m:
        return "attribute_error"
    if any(_k in _m for _k in ("FileNotFoundError", "PermissionError",
                               "ConnectionError", "TimeoutError",
                               "ConnectionResetError", "OSError")):
        return "env_dependency"
    if "AssertionError" in _m or "assert " in _m:
        return "assertion"
    if not _classname or "_ERROR" in str(_name):
        return "collection_error"
    return "other"


def _known() -> dict:
    _p = os.path.join(_ROOT, "data", "monitor", "known_failures_49383.json")
    try:
        if os.path.isfile(_p):
            with open(_p, encoding="utf-8") as _f:
                _d = json.load(_f)
            return {str(k): str(v) for k, v in (_d.get("known") or {}).items()}
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49383_full_regression._known", level="debug")
    return {}


def _parse_xml(_xml: str) -> dict:
    """解析 junit XML → {total, passed, failed, error, skipped, time, cases[]}"""
    _tree = ET.parse(_xml)
    _root = _tree.getroot()
    _suite = _root.find("testsuite") if _root.tag == "testsuites" else _root
    if _suite is None:
        _suite = _root
    _out = {"total": 0, "passed": 0, "failed": 0, "error": 0, "skipped": 0,
            "time_sec": 0.0, "cases": []}
    try:
        _out["time_sec"] = round(float(_suite.get("time") or 0.0), 1)
    except (TypeError, ValueError) as _e_t:  # noqa: BLE001
        silent_exc(_e_t, where="m49383_full_regression.parse_time", level="debug")
    for _tc in _suite.iter("testcase"):
        _out["total"] += 1
        _cls = _tc.get("classname") or ""
        _nm = _tc.get("name") or ""
        _file = _tc.get("file") or ""
        _fail = _tc.find("failure")
        _err = _tc.find("error")
        _skip = _tc.find("skipped")
        if _fail is not None or _err is not None:
            _node = _fail if _fail is not None else _err
            _msg = (_node.get("message") or "") + "\n" + (_node.text or "")
            # junit 的 classname 形如 `tests.test_x`/`tests.test_x.TestCls`
            _path = _file.replace("\\", "/") if _file else (
                _cls.replace(".", "/") + ".py")
            if not _path.startswith("tests/"):
                _path = "tests/" + _path.split("tests/")[-1].lstrip("/")
            _full = f"{_path}::{_nm}"
            _kind = _classify(_msg, _nm, _cls)
            if _fail is not None:
                _out["failed"] += 1
            else:
                _out["error"] += 1
            _out["cases"].append({
                "test": _full, "path": _path, "name": _nm,
                "classname": _cls, "type": _kind,
                "status": "failed" if _fail is not None else "error",
                "message": re.sub(r"\s+", " ", _msg.strip())[:300],
            })
        elif _skip is not None:
            _out["skipped"] += 1
        else:
            _out["passed"] += 1
    return _out


def _run_pytest(_files: list[str]) -> int:
    os.makedirs(_TMP, exist_ok=True)
    _cmd = [sys.executable, "-X", "utf8", "-m", "pytest", *_files,
            "-q", "--tb=no", "--no-header", "-p", "no:cacheprovider",
            f"--junitxml={_XML}"]
    print(f"[m49383] pytest 单线程启动：{len(_files)} 个文件 → {_XML}",
          flush=True)
    _t0 = time.time()
    # ★关键：stdout 直接进文件（不用 PIPE），**并且**结果以 junitxml 为准，
    #   即使 stdout 被任何提示打断也不影响清单完整性。
    _log = os.path.join(_TMP, "m49383_reg_stdout.txt")
    with open(_log, "w", encoding="utf-8") as _lf:
        _p = subprocess.run(_cmd, cwd=_ROOT, stdout=_lf,
                            stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL)
    print(f"[m49383] pytest 结束 rc={_p.returncode} "
          f"耗时 {time.time() - _t0:.0f}s", flush=True)
    return int(_p.returncode)


def main() -> int:
    _ap = argparse.ArgumentParser()
    _ap.add_argument("--from-xml", action="store_true",
                     help="只重解析已有 XML（不重跑）")
    _ap.add_argument("--limit", type=int, default=0,
                     help="只跑前 N 个测试文件（smoke 用）")
    _ns = _ap.parse_args()

    if not _ns.from_xml:
        _files = sorted(
            os.path.relpath(os.path.join(dp, f), _ROOT).replace("\\", "/")
            for dp, _dn, _fns in os.walk(_TESTS) for f in _fns
            if f.startswith("test_") and f.endswith(".py"))
        if _ns.limit:
            _files = _files[:_ns.limit]
        _run_pytest(_files)

    if not os.path.isfile(_XML):
        print(f"[m49383] ✗ 未找到 {_XML}（pytest 未产出 junitxml）")
        return 2

    _r = _parse_xml(_XML)
    _kmap = _known()
    _fails = []
    _cls_count: dict[str, int] = {}
    for _c in _r["cases"]:
        _t = _c["type"]
        if _c["test"] in _kmap:
            _t = "historical"
        _c["type"] = _t
        _cls_count[_t] = _cls_count.get(_t, 0) + 1
        _fails.append(_c)

    _prev = {}
    if os.path.isfile(_OUT):
        try:
            with open(_OUT, encoding="utf-8") as _f:
                _prev = json.load(_f)
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="m49383_full_regression.prev", level="debug")

    _doc = dict(_prev)
    _doc.update({
        "batch": "493.83",
        "ts": round(time.time(), 3),
        "mode": "single-thread + junitxml",
        "files_total": len(_files) if not _ns.from_xml else _prev.get("files_total"),
        "total": _r["total"],
        "passed": _r["passed"],
        "failed": _r["failed"],
        "error": _r["error"],
        "skipped": _r["skipped"],
        "elapsed_sec": _r["time_sec"],
        "failure_count": len(_fails),
        "failures": _fails,
        "source": "junitxml（结构化，不依赖 stdout）",
        "note": ("单线程口径；failure 条目可直接回放 "
                 "`pytest <path>::<name>`"),
    })
    os.makedirs(os.path.dirname(_OUT), exist_ok=True)
    with open(_OUT, "w", encoding="utf-8") as _f:
        json.dump(_doc, _f, ensure_ascii=False, indent=2)
    with open(_CLASS_SUMMARY, "w", encoding="utf-8") as _f:
        json.dump({"batch": "493.83", "ts": _doc["ts"],
                   "total_failures": len(_fails),
                   "by_type": _cls_count}, _f, ensure_ascii=False, indent=2)

    print("\n[m49383] SUMMARY", json.dumps(
        {k: _doc.get(k) for k in ("mode", "total", "passed", "failed",
                                  "error", "skipped", "failure_count",
                                  "elapsed_sec")}, ensure_ascii=False))
    print("[m49383] 失败分类：", json.dumps(_cls_count, ensure_ascii=False))
    for _c in _fails[:10]:
        print(f"  [{_c['type']:16s}] {_c['test']}")
    print(f"[m49383] -> {os.path.relpath(_OUT, _ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
