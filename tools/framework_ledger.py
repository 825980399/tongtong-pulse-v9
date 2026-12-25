#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""framework_ledger.py —— 曈曈框架总台账生成器（只读，不改任何代码/数据）

目标：把"曈曈有哪些功能、哪些代码调用、逻辑闭环"落成可实时更新的机器账，
防止分析漏项 / 施工漏项 / 功能漏项。

用法：
    python tools\\framework_ledger.py --root . --out data\\reports\\framework_ledger\\ledger.json

输出 JSON 含五张客观表：
  organs   器官文件 vs main.py 装配机制（_create_organ + load_organs_from_dir + 离线黑名单 + 未映射）
  switches config.py ENABLE_* 开关 + 全仓读取点（0 读取 = 死开关候选）
  events   nucleus/const.py Event 常量 + 全仓 _emit 发射点（近似 emit 计数）
  data     data/ 各子目录文件数/大小 + 全仓字符串引用计数
  modules  核心目录（organs/nucleus/functions）import 图 + 行数

只读：不写任何业务文件，输出仅落 --out 指定路径。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from collections import Counter, defaultdict

EXCLUDE_DIRS = {
    "tmp", "_archive", "docs", ".git", "__pycache__", "logs", "data",
    "models", "backups", ".aionclaw-tmp", "venv", ".venv", ".temp", "temp",
}
CORE_DIRS = ("organs", "nucleus", "functions")

_SW_RE = re.compile(r"^(\s*)(ENABLE_[A-Z0-9_]+)\s*=\s*(True|False)", re.M)
_EV_CLS_RE = re.compile(r"^class\s+(\w*Event)\s*[:\(]", re.M)
_EV_CONST_RE = re.compile(r"^(\s{4})([A-Z][A-Z0-9_]*)\s*=", re.M)
_EMIT_RE = re.compile(r"_emit\(\s*([A-Za-z]+Event\.[A-Za-z0-9_]+)")
_CREATE_RE = re.compile(r"self\.(\w+)\s*=\s*self\._create_organ\(\s*(\w+)\s*,\s*[\"']([^\"']+)[\"']")
_DIR_LOAD_RE = re.compile(r"load_organs_from_dir\(\s*[\"']([\w]+)[\"']\s*\)")

# ★organ_loader.py::load_organs_from_dir 内的「已下线器官黑名单」：功能被 PulseInnerWorld
# 推理链路替代，_simulate_inference 为假实现；跳过自动加载以消除幽灵监听。按**文件名**判。
# 来源锚点：nucleus/organ_loader.py `_OFFLINE_ORGANS = {"PulseInferenceEngine", "PulseInferenceCache"}`。
_OFFLINE_ORGANS = {"PulseInferenceEngine", "PulseInferenceCache"}


def _log(msg: str) -> None:
    sys.stderr.write(msg.rstrip() + "\n")


def _iter_py(root: str):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in EXCLUDE_DIRS]
        for fn in filenames:
            if fn.endswith(".py"):
                yield os.path.join(dirpath, fn)


def _read(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as fh:
            return fh.read()
    except OSError as _e:
        _log(f"[ledger] 读取失败 {path}: {_e}")
        return ""


def _line_count(path: str) -> int:
    try:
        with open(path, "rb") as fh:
            return sum(1 for _ in fh)
    except OSError as _e:
        _log(f"[ledger] 行数失败 {path}: {_e}")
        return 0


def scan_organs(root: str) -> dict:
    """organs/ 下器官文件 vs main.py 装配机制（_create_organ + load_organs_from_dir）。

    装配机制四类：
      1) create_organ  —— main.py 硬编码 `self.x = self._create_organ(类, 名)`
      2) dir:<子目录>  —— main.py `self.organ_loader.load_organs_from_dir("子目录")` 按文件名动态装配
      3) offline       —— organ_loader 黑名单（有意下线，跳过装配）
      4) unmapped      —— 未命中上述机制（多为已注册器官内部实例化/mixin/契约数据类/视觉引擎实现，
                          需人工核实；机器账只负责客观标出，不做主观归类）
    """
    organ_dir = os.path.join(root, "organs")
    files = []
    if os.path.isdir(organ_dir):
        for dp, _dn, fns in os.walk(organ_dir):
            for fn in fns:
                if fn.endswith(".py") and not fn.startswith("__"):
                    p = os.path.join(dp, fn)
                    files.append({
                        "rel": os.path.relpath(p, root).replace(os.sep, "/"),
                        "lines": _line_count(p),
                    })
    main_src = _read(os.path.join(root, "main.py"))
    instances = []
    by_class = defaultdict(int)
    for m in _CREATE_RE.finditer(main_src):
        var, cls, name = m.group(1), m.group(2), m.group(3)
        instances.append({"var": var, "class": cls, "name": name})
        by_class[cls] += 1

    # 目录动态装配：解析 load_organs_from_dir("xxx") 调用到的子目录名
    dir_loaded = sorted(set(_DIR_LOAD_RE.findall(main_src)))

    # 为每个器官文件打 register 标签（按文件名/路径客观判定）
    created_classes = set(by_class.keys())
    for f in files:
        rel = f["rel"]
        base = os.path.basename(rel)[:-3]  # 文件名去掉 .py = 装配时用的键/类名
        parts = rel.split("/")
        subdir = parts[1] if len(parts) >= 3 and parts[0] == "organs" else ""
        if base in created_classes:
            f["register"] = "create_organ"
        elif subdir in dir_loaded:
            f["register"] = "offline" if base in _OFFLINE_ORGANS else f"dir:{subdir}"
        else:
            f["register"] = "unmapped"
    return {
        "organ_files": sorted(files, key=lambda x: x["rel"]),
        "instances": instances,
        "instance_count": len(instances),
        "unique_class_count": len(by_class),
        "file_count": len(files),
        "dir_loaded": dir_loaded,
        "offline_organs": sorted(_OFFLINE_ORGANS),
    }


def scan_switches(root: str) -> dict:
    """config.py ENABLE_* 开关 + 全仓读取点。"""
    cfg = _read(os.path.join(root, "config.py"))
    sw = {}
    for m in _SW_RE.finditer(cfg):
        sw[m.group(2)] = m.group(3)
    # 全仓读取点（排除 config.py 自身定义）
    reads = defaultdict(set)
    read_re = re.compile(r"\b(ENABLE_[A-Z0-9_]+)\b")
    for path in _iter_py(root):
        rel = os.path.relpath(path, root).replace(os.sep, "/")
        if rel in ("config.py",):
            continue
        src = _read(path)
        for m in read_re.finditer(src):
            name = m.group(1)
            if name in sw:
                reads[name].add(rel)
    dead = sorted([k for k in sw if k not in reads])
    return {
        "total": len(sw),
        "true": sum(1 for v in sw.values() if v == "True"),
        "false": sum(1 for v in sw.values() if v == "False"),
        "dead_candidates": dead,
        "switches": {k: {"default": v, "read_by": sorted(reads.get(k, set()))[:30]} for k, v in sorted(sw.items())},
    }


def scan_events(root: str) -> dict:
    """nucleus/const.py Event 常量 + 全仓 _emit 发射点。"""
    const = _read(os.path.join(root, "nucleus", "const.py"))
    classes = []
    consts = {}
    cur_cls = None
    for line in const.splitlines():
        cm = _EV_CLS_RE.match(line)
        if cm:
            cur_cls = cm.group(1)
            classes.append(cur_cls)
            continue
        if cur_cls:
            mm = _EV_CONST_RE.match(line)
            if mm:
                consts[f"{cur_cls}.{mm.group(2)}"] = cur_cls
    emits = Counter()
    for path in _iter_py(root):
        src = _read(path)
        for m in _EMIT_RE.finditer(src):
            emits[m.group(1)] += 1
    dead = sorted([k for k in consts if k not in emits])
    return {
        "event_classes": len(classes),
        "event_consts": len(consts),
        "emit_zero_candidates": dead,
        "emit_counts": dict(sorted(emits.items(), key=lambda kv: -kv[1])),
    }


def scan_data(root: str) -> dict:
    """data/ 子目录文件数 + 总大小 + 全仓字符串引用。"""
    data_dir = os.path.join(root, "data")
    dirs = []
    if os.path.isdir(data_dir):
        for d in sorted(os.listdir(data_dir)):
            p = os.path.join(data_dir, d)
            if os.path.isdir(p):
                fc = sum(len(f) for _r, _d, f in os.walk(p))
                sz = sum(os.path.getsize(os.path.join(r, f)) for r, _d, f in os.walk(p) for f in f)
                dirs.append({"name": d, "files": fc, "bytes": sz})
    # 全仓引用 data/<dir> 的字符串出现次数（粗略）
    ref = Counter()
    all_src = []
    for path in _iter_py(root):
        rel = os.path.relpath(path, root).replace(os.sep, "/")
        src = _read(path)
        all_src.append((rel, src))
    for d in dirs:
        needle = d["name"]
        cnt = 0
        for _rel, src in all_src:
            cnt += src.count(needle)
        ref[d["name"]] = cnt
    return {"dirs": dirs, "ref_counts": dict(ref)}


def scan_modules(root: str) -> dict:
    """核心目录模块 import 图（简版，复用 framework_map 思路）。"""
    mods = []
    for path in _iter_py(root):
        rel = os.path.relpath(path, root).replace(os.sep, "/")
        top = rel.split("/")[0]
        if top not in CORE_DIRS:
            continue
        src = _read(path)
        imports = sorted(set(re.findall(r"^\s*(?:from|import)\s+([a-zA-Z_][\w\.]*)", src, re.M)))
        mods.append({
            "rel": rel,
            "lines": _line_count(path),
            "imports_local": [i for i in imports if i.split(".")[0] in CORE_DIRS],
        })
    return {"modules": mods, "count": len(mods)}


def build(root: str) -> dict:
    t0 = time.time()
    data = {
        "meta": {
            "root": os.path.basename(root),
            "generated": time.strftime("%Y-%m-%d %H:%M:%S"),
        },
        "organs": scan_organs(root),
        "switches": scan_switches(root),
        "events": scan_events(root),
        "data": scan_data(root),
        "modules": scan_modules(root),
    }
    data["meta"]["elapsed_sec"] = round(time.time() - t0, 1)
    return data


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=os.getcwd())
    ap.add_argument("--out", default="data/reports/framework_ledger/ledger.json")
    args = ap.parse_args()
    root = os.path.abspath(args.root)
    data = build(root)
    out = os.path.abspath(args.out)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(data, fh, ensure_ascii=False)
    m = data["meta"]
    o = data["organs"]
    s = data["switches"]
    e = data["events"]
    d = data["data"]
    unmapped = sum(1 for f in o["organ_files"] if f["register"] == "unmapped")
    offline = sum(1 for f in o["organ_files"] if f["register"] == "offline")
    sys.stdout.write(f"[ledger] organs={o['file_count']}files/{o['instance_count']}create_instances/{o['unique_class_count']}classes/"
          f"dir_loaded{o['dir_loaded']}/unmapped{unmapped}/offline{offline} | "
          f"switches={s['total']}(True{s['true']}/False{s['false']}/dead{len(s['dead_candidates'])}) | "
          f"events={e['event_consts']}consts/{e['event_classes']}classes/zeroemit{len(e['emit_zero_candidates'])} | "
          f"data_dirs={len(d['dirs'])} | modules={data['modules']['count']} | {m['elapsed_sec']}s\n")
    sys.stdout.write(f"[ledger] out={out}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
