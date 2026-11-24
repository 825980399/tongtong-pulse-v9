#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.83 刀1 → 493.101 刀6（G-16）：全量回归 runner（junitxml 结构化 + 单线程）。

## 为什么不用 493.82 的做法

493.82 用 `subprocess.PIPE` 抓 pytest stdout，结果汇总行与 `FAILED path::test`
清单被 `[safe-delete][SAFE_DELETE_BULK_CONFIRM_REQUIRED]` 非 TTY 提示打断
⇒ `summary.json` 的 `failures` 为空，420 条失败拿不到条目。

## 本版做法

1. **`--junitxml`**：pytest 把每个 testcase 的 pass/fail/skip + failure message
   写进 XML 文件，**完全不依赖 stdout**，不怕任何提示打断；
2. **单线程**（一次 `pytest` 调用，不分片）：避免并行共享 `data/`、`tmp/` 的互相干扰假失败；
3. 解析 XML → `failures[]`（`path::test` + `type` 分类 + `message` 摘要）+ 分类汇总。

## 493.101 刀6（G-16）升级

- 文件选择：`--files`（显式）> `--tag`（批次）> `--scope changed`（git 变更映射）> 全量；
- `--scope changed` 无匹配 → 回退全量并标 `scope_fallback=true`，绝不静默 0 测试；
- `--known` 指定 known_failures 白名单（默认 `known_failures_49383.json`）；
- summary 追加 `head_sha/scope/scope_files/command/returncode/known_failures_version`；
- 失败分 `new/historical` 两层，`new_failure_count` 独立；
- 落盘用 `tmp + os.replace` 原子写；并按 batch 额外写 `summary_<batch>.json` 快照。

## 失败分类口径（刀1 要求 4）

| type | 判据 |
|---|---|
| `import_error` | message 含 ModuleNotFoundError / ImportError / cannot import |
| `attribute_error` | 含 AttributeError / has no attribute |
| `assertion` | 含 AssertionError / assert |
| `env_dependency` | 含 FileNotFoundError / PermissionError / ConnectionError / Timeout / OSError |
| `collection_error` | testcase classname 为空或 name 含 `_ERROR` |
| `other` | 其余 |
| **`historical`** | 命中 known_failures 白名单（人工确认的历史失败） |

用法：
    python -X utf8 tools/m49383_full_regression.py                     # 单线程全量
    python -X utf8 tools/m49383_full_regression.py --limit 30          # smoke（前 30 文件）
    python -X utf8 tools/m49383_full_regression.py --from-xml          # 只重解析已有 XML
    python -X utf8 tools/m49383_full_regression.py --files tests/test_m49399.py
    python -X utf8 tools/m49383_full_regression.py --tag 493.100
    python -X utf8 tools/m49383_full_regression.py --scope changed --scope-base HEAD~1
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
_KNOWN_DEFAULT = os.path.join(_ROOT, "data", "monitor",
                              "known_failures_49383.json")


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


def _known(_path: str) -> tuple[dict, str]:
    """读 known_failures 白名单 → (test→原因 map, version)。"""
    try:
        if os.path.isfile(_path):
            with open(_path, encoding="utf-8") as _f:
                _d = json.load(_f)
            _m = {str(k): str(v) for k, v in (_d.get("known") or {}).items()}
            return _m, str(_d.get("version") or _d.get("ts") or "unknown")
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49383_full_regression._known", level="debug")
    return {}, "none"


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
            _path = _file.replace("\\", "/") if _file else (
                _cls.replace(".", "/") + ".py")
            # 规范化为相对 _ROOT 的路径（file 可能是绝对路径或相对路径）
            try:
                _path = os.path.relpath(_path, _ROOT).replace("\\", "/")
            except ValueError as _e:
                # 跨盘符（如 C: 盘标准库）relpath 抛 ValueError，保留原路径；
                # 仅影响展示路径，不影响失败分类。
                silent_exc(_e, where="m49383._parse_xml.relpath_guard", level="debug")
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


def _run_pytest(_files: list[str]) -> tuple[int, str]:
    os.makedirs(_TMP, exist_ok=True)
    _cmd = [sys.executable, "-X", "utf8", "-m", "pytest", *_files,
            "-q", "--tb=no", "--no-header", "-p", "no:cacheprovider",
            f"--junitxml={_XML}"]
    print(f"[m49383] pytest 单线程启动：{len(_files)} 个文件 → {_XML}",
          flush=True)
    _t0 = time.time()
    _log = os.path.join(_TMP, "m49383_reg_stdout.txt")
    with open(_log, "w", encoding="utf-8") as _lf:
        _p = subprocess.run(_cmd, cwd=_ROOT, stdout=_lf,
                            stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL)
    print(f"[m49383] pytest 结束 rc={_p.returncode} "
          f"耗时 {time.time() - _t0:.0f}s", flush=True)
    return int(_p.returncode), " ".join(_cmd)


def _git_head_sha() -> str:
    try:
        _p = subprocess.run(["git", "rev-parse", "HEAD"], cwd=_ROOT,
                            capture_output=True, text=True, timeout=15)
        return _p.stdout.strip() if _p.returncode == 0 else ""
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49383_full_regression._git_head_sha", level="debug")
        return ""


def _git_changed_py(_base: str) -> list[str]:
    try:
        _p = subprocess.run(["git", "diff", "--name-only", _base, "--", "*.py"],
                            cwd=_ROOT, capture_output=True, text=True, timeout=30)
        if _p.returncode != 0:
            return []
        return [l.strip().replace("\\", "/") for l in _p.stdout.splitlines()
                if l.strip()]
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49383_full_regression._git_changed_py", level="debug")
        return []


def _all_test_files() -> list[str]:
    return sorted(
        os.path.relpath(os.path.join(dp, f), _ROOT).replace("\\", "/")
        for dp, _dn, _fns in os.walk(_TESTS) for f in _fns
        if f.startswith("test_") and f.endswith(".py"))


def _map_py_to_tests(_changed: list[str]) -> list[str]:
    """变更 py 文件 → 相关 tests 文件（best-effort，不静默 0）。

    规则：变更文件本身是 tests/ 下的 → 直接加入；否则取 basename + 父目录名
    作为关键词，匹配 tests 文件名。"""
    _all = _all_test_files()
    _hit: set[str] = set()
    _keys: set[str] = set()
    for _f in _changed:
        _f = _f.replace("\\", "/")
        if _f.startswith("tests/") and _f.endswith(".py"):
            _hit.add(_f)
            continue
        _base = os.path.splitext(os.path.basename(_f))[0]
        _keys.add(_base)
        _parts = _f.split("/")
        for _i in range(len(_parts) - 2, max(len(_parts) - 4, -1), -1):
            if _i >= 0 and _parts[_i] not in ("nucleus", "organs", "tools",
                                              "config", "data", "tests"):
                _keys.add(_parts[_i])
    for _k in _keys:
        if len(_k) < 3:
            continue
        for _t in _all:
            if _k.lower() in os.path.basename(_t).lower():
                _hit.add(_t)
    return sorted(_hit)


def _select_files(_ns) -> tuple[list[str], str, list[str], bool]:
    """返回 (files, scope_desc, scope_files, scope_fallback)。"""
    if _ns.files:
        _files = [f.strip().replace("\\", "/")
                  for f in _ns.files.split(",") if f.strip()]
        return _files, "files", _files, False
    if _ns.tag:
        _digits = re.sub(r"\D", "", _ns.tag)
        _all = _all_test_files()
        _files = [f for f in _all if _digits and _digits in os.path.basename(f)]
        if not _files:
            print(f"[m49383] ✗ --tag {_ns.tag} 无匹配测试文件", flush=True)
            return [], f"tag:{_ns.tag}", [], False
        return _files, f"tag:{_ns.tag}", _files, False
    if _ns.scope == "changed":
        _base = _ns.scope_base or "HEAD~1"
        _changed = _git_changed_py(_base)
        _mapped = _map_py_to_tests(_changed)
        if _mapped:
            return _mapped, f"changed:{_base}", _mapped, False
        _all = _all_test_files()
        print(f"[m49383] ⚠ --scope changed 无匹配（{len(_changed)} 个 py 变更），"
              f"回退全量 {len(_all)} 个文件", flush=True)
        return _all, f"changed:{_base}", [], True
    _all = _all_test_files()
    return _all, "full", [], False


def _atomic_write_json(_path: str, _doc: dict) -> None:
    os.makedirs(os.path.dirname(_path), exist_ok=True)
    _tmp = _path + ".tmp"
    with open(_tmp, "w", encoding="utf-8") as _f:
        json.dump(_doc, _f, ensure_ascii=False, indent=2)
        _f.flush()
        os.fsync(_f.fileno())
    os.replace(_tmp, _path)


def main() -> int:
    _ap = argparse.ArgumentParser()
    _ap.add_argument("--from-xml", action="store_true",
                     help="只重解析已有 XML（不重跑）")
    _ap.add_argument("--limit", type=int, default=0,
                     help="只跑前 N 个测试文件（smoke 用）")
    _ap.add_argument("--files", default="",
                     help="逗号分隔的显式测试文件（tests/test_a.py,...）")
    _ap.add_argument("--scope", choices=["changed"], default="",
                     help="changed = 按 git 变更映射测试")
    _ap.add_argument("--scope-base", default="HEAD~1",
                     help="--scope changed 的变更基线")
    _ap.add_argument("--tag", default="",
                     help="批次标签（如 493.100，匹配 test_m493100*.py）")
    _ap.add_argument("--known", default="",
                     help="known_failures 白名单路径（覆盖默认）")
    _ns = _ap.parse_args()

    _files, _scope, _scope_files, _scope_fallback = _select_files(_ns)
    _cmd_str = ""
    _rc = None

    if not _ns.from_xml:
        if _ns.limit:
            _files = _files[:_ns.limit]
        if not _files:
            print("[m49383] ✗ 无测试文件可跑", flush=True)
            return 2
        _rc, _cmd_str = _run_pytest(_files)

    if not os.path.isfile(_XML):
        print(f"[m49383] ✗ 未找到 {_XML}（pytest 未产出 junitxml）")
        return 2

    _r = _parse_xml(_XML)
    _known_path = _ns.known or _KNOWN_DEFAULT
    _kmap, _kver = _known(_known_path)
    _fails = []
    _new = []
    _hist = []
    _cls_count: dict[str, int] = {}
    for _c in _r["cases"]:
        _t = _c["type"]
        if _c["test"] in _kmap:
            _t = "historical"
            _hist.append(_c)
        else:
            _new.append(_c)
        _c["type"] = _t
        _cls_count[_t] = _cls_count.get(_t, 0) + 1
        _fails.append(_c)

    _batch = _ns.tag or "493.83"
    _head = _git_head_sha()

    _doc = {
        "batch": _batch,
        "ts": round(time.time(), 3),
        "head_sha": _head,
        "mode": "single-thread + junitxml",
        "scope": _scope,
        "scope_files": _scope_files,
        "scope_fallback": _scope_fallback,
        "command": _cmd_str,
        "returncode": _rc,
        "known_failures_version": _kver,
        "files_total": len(_files) if not _ns.from_xml else None,
        "total": _r["total"],
        "passed": _r["passed"],
        "failed": _r["failed"],
        "error": _r["error"],
        "skipped": _r["skipped"],
        "elapsed_sec": _r["time_sec"],
        "failure_count": len(_fails),
        "new_failure_count": len(_new),
        "historical_failure_count": len(_hist),
        "failures": _fails,
        "source": "junitxml（结构化，不依赖 stdout）",
        "note": ("单线程口径；failure 条目可直接回放 "
                 "`pytest <path>::<name>`；new/historical 按 known_failures 白名单分层"),
    }
    _atomic_write_json(_OUT, _doc)
    _atomic_write_json(_CLASS_SUMMARY, {"batch": _batch, "ts": _doc["ts"],
                                        "total_failures": len(_fails),
                                        "new_failure_count": len(_new),
                                        "historical_failure_count": len(_hist),
                                        "by_type": _cls_count})
    # 按 batch 写快照，保留多次重跑结果（493.99 / 493.100）
    _snap = os.path.join(os.path.dirname(_OUT), f"summary_{_batch}.json")
    _atomic_write_json(_snap, _doc)

    print("\n[m49383] SUMMARY", json.dumps(
        {k: _doc.get(k) for k in ("batch", "mode", "scope", "total", "passed",
                                  "failed", "error", "skipped",
                                  "failure_count", "new_failure_count",
                                  "elapsed_sec", "head_sha")},
        ensure_ascii=False))
    print("[m49383] 失败分类：", json.dumps(_cls_count, ensure_ascii=False))
    for _c in _fails[:10]:
        print(f"  [{_c['type']:16s}] {_c['test']}")
    print(f"[m49383] -> {os.path.relpath(_OUT, _ROOT)}")
    print(f"[m49383] -> {os.path.relpath(_snap, _ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
