#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""deadlink_patrol.py —— GSB-4 死链巡检影子工具（只读，不重扫代码）

目标：把 493.447 的四张机器账（data/reports/framework_ledger/ledger.json）
接成可反复跑的影子巡检，产出四类死链报告 + 「账本过期」告警，先影子只报告。

四类巡检：
  events   事件死链：dead_events / emit_zero_candidates / ref_zero_candidates /
           emit_no_ref_events / ref_no_emit_events 计数与明细
  switches 开关死链：dead_candidates（逐个名+默认+config 行）+
           d2_marks（dead_switch / pending_implement）分类
  organs   器官死链：counts_by_register 的 unmapped 清单 + 未独立注册总数
  ledger_stale 账本过期：docs/00_总索引/曈曈框架总台账_v1.md 人工口径数字
           vs ledger.json 实测，7 项偏差 >10% 记 stale

用法：
    python tools\\deadlink_patrol.py --root .
    python tools\\deadlink_patrol.py --root . --ledger data\\reports\\framework_ledger\\ledger.json \\
        --out data\\reports\\deadlink\\patrol.json

只读边界：不 import 任何生产模块、不重扫 .py、不改任何业务/文档/CI 文件；
输出仅落 --out（默认 data/reports/deadlink/patrol.json）。不提供四张机器账 MD
过期比对（--ledger-md-optional 禁用，避免自引）。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time

SCHEMA_VERSION = "493.450-gsb4-deadlink-patrol"
STALE_THRESHOLD_PCT = 10.0
LEDGER_REL = os.path.join("data", "reports", "framework_ledger", "ledger.json")
OUT_REL = os.path.join("data", "reports", "deadlink", "patrol.json")
LEDGER_DOC_REL = os.path.join("docs", "00_总索引", "曈曈框架总台账_v1.md")

#: 7 项账本过期比对规格：(name, 中文标签, 概览段正则列表, 全文兜底正则列表)
_STALE_SPECS = [
    ("switches_total", "开关总数",
     [r"ENABLE_[^\n|]*\|\s*\**(\d+)"],
     [r"开关总表（\s*(\d+)\s*个"]),
    ("event_consts", "事件常量数",
     [r"事件类型[^\n|]*\|[^\n|]*?(\d+)\s*常量"],
     [r"事件总表（\s*(\d+)\s*常量"]),
    ("events_zero_emit", "零发射数",
     [r"零发射\s*(\d+)"],
     [r"tokenize\s*口径\s*(\d+)\s*个"]),
    ("switches_zero_read", "零读取候选数",
     [r"(\d+)\s*个零读取候选", r"零读取候选\s*(\d+)"],
     [r"零读取候选\s*(\d+)\s*个"]),
    ("organ_files", "器官文件数",
     [r"器官文件[^\n|]*\|[^\n|]*?(\d+)"],
     [r"器官文件\s*/\s*装配方式[^\n]*?(\d+)\s*文件"]),
    ("data_dirs", "data 子目录数",
     [r"data\s*子目录[^\n|]*\|\s*\**(\d+)"],
     [r"数据存储总表（\s*(\d+)\s*目录"]),
    ("modules_total", "模块数",
     [r"核心模块[^\n|]*\|\s*\**(\d+)"],
     [r"功能模块总表（\s*(\d+)\s*核心模块"]),
]


def _log(msg: str) -> None:
    sys.stderr.write(msg.rstrip() + "\n")


def _read_json(path: str):
    """读 JSON；缺失/坏 JSON 返回 (None, 错误消息)。"""
    if not os.path.isfile(path):
        return None, f"ledger 不存在: {path}；请先跑 tools\\framework_ledger.py"
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except OSError as _e:
        _log(f"[deadlink] 读取 ledger 失败: {path}: {_e}")
        return None, f"ledger 读取失败: {path}；请先跑 tools\\framework_ledger.py"
    try:
        data = json.loads(text)
    except (ValueError, json.JSONDecodeError) as _e:
        _log(f"[deadlink] ledger JSON 无效: {path}: {_e}")
        return None, f"ledger JSON 无效: {path}: {_e}；请先跑 tools\\framework_ledger.py"
    if not isinstance(data, dict):
        _log(f"[deadlink] ledger JSON 根不是对象: {path}")
        return None, f"ledger JSON 根不是对象: {path}；请先跑 tools\\framework_ledger.py"
    return data, None


def _read_doc(path: str):
    """读人工总台账文本；失败返回 (None, 警告串)。"""
    if not os.path.isfile(path):
        return None, f"ledger_doc_missing:{path}"
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as fh:
            return fh.read(), None
    except OSError as _e:
        _log(f"[deadlink] 读取总台账失败: {path}: {_e}")
        return None, f"ledger_doc_read_failed:{path}"


def _as_int(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value.replace(",", "").strip())
        except ValueError as _e:
            _log(f"[deadlink] 整数解析失败: {value!r}: {_e}")
            return None
    return None


def _len_or(value, container, default=None):
    n = _as_int(value)
    if n is not None:
        return n
    if isinstance(container, (list, tuple, set, dict)):
        return len(container)
    return default if isinstance(default, int) else 0


def _measured_values(ledger: dict, warnings: list) -> dict:
    """从 ledger.json 取 7 项实测值；缺字段记 warning 而非静默跳过。"""
    events = ledger.get("events") if isinstance(ledger.get("events"), dict) else {}
    switches = ledger.get("switches") if isinstance(ledger.get("switches"), dict) else {}
    organs = ledger.get("organs") if isinstance(ledger.get("organs"), dict) else {}
    data = ledger.get("data") if isinstance(ledger.get("data"), dict) else {}
    modules = ledger.get("modules") if isinstance(ledger.get("modules"), dict) else {}
    for key, obj in (("events", events), ("switches", switches), ("organs", organs),
                     ("data", data), ("modules", modules)):
        if not isinstance(ledger.get(key), dict):
            warnings.append(f"ledger_missing:{key}")
    if "dead_candidates" not in switches:
        warnings.append("ledger_missing:switches.dead_candidates")
    if "emit_zero_candidates" not in events:
        warnings.append("ledger_missing:events.emit_zero_candidates")
    if "total" not in switches and "switches" not in switches:
        warnings.append("ledger_missing:switches.total")
    if "file_count" not in organs and "organ_files" not in organs:
        warnings.append("ledger_missing:organs.file_count")
    if "dir_count" not in data and "dirs" not in data:
        warnings.append("ledger_missing:data.dir_count")
    if "count" not in modules and "modules" not in modules:
        warnings.append("ledger_missing:modules.count")
    if "event_consts" not in events:
        warnings.append("ledger_missing:events.event_consts")
    return {
        "switches_total": _len_or(switches.get("total"), switches.get("switches")),
        "event_consts": _as_int(events.get("event_consts"))
        if _as_int(events.get("event_consts")) is not None
        else _len_or(None, events.get("matrix")),
        "events_zero_emit": _len_or(None, events.get("emit_zero_candidates")),
        "switches_zero_read": _len_or(None, switches.get("dead_candidates")),
        "organ_files": _len_or(organs.get("file_count"), organs.get("organ_files")),
        "data_dirs": _len_or(data.get("dir_count"), data.get("dirs")),
        "modules_total": _len_or(modules.get("count"), modules.get("modules")),
    }


def _overview_section(doc_text: str) -> str:
    """取「## 一、」规模总览段，避免与后文旧口径数字（如 144/4 个）混淆。"""
    m = re.search(r"(?ms)^##\s*一、.*?(?=^##\s|\Z)", doc_text)
    return m.group(0) if m else ""


def _parse_doc_value(name: str, label: str, doc_text: str, overview: str, warnings: list):
    if not doc_text:
        warnings.append(f"parse_failed:{name}")
        return None
    for spec_name, spec_label, ov_pats, doc_pats in _STALE_SPECS:
        if spec_name != name:
            continue
        for pat in ov_pats:
            m = re.search(pat, overview) if overview else None
            if m:
                val = _as_int(m.group(1))
                if val is not None:
                    return val
        for pat in doc_pats:
            m = re.search(pat, doc_text)
            if m:
                val = _as_int(m.group(1))
                if val is not None:
                    return val
    warnings.append(f"parse_failed:{name}")
    return None


def _stale_report(doc_path: str, ledger: dict, warnings: list) -> dict:
    doc_text, doc_warn = _read_doc(doc_path)
    if doc_warn:
        warnings.append(doc_warn)
        doc_text = doc_text or ""
    overview = _overview_section(doc_text)
    measured = _measured_values(ledger, warnings)
    items = []
    for name, label, _ov, _doc in _STALE_SPECS:
        doc_value = _parse_doc_value(name, label, doc_text, overview, warnings)
        meas = measured.get(name, 0)
        if doc_value is None:
            items.append({
                "name": name,
                "label": label,
                "doc_value": None,
                "measured": meas,
                "delta_pct": None,
                "stale": False,
                "parse_failed": True,
            })
            continue
        if meas:
            delta_pct = round(abs(doc_value - meas) / float(meas) * 100.0, 2)
        else:
            delta_pct = 0.0 if doc_value == 0 else 100.0
        items.append({
            "name": name,
            "label": label,
            "doc_value": doc_value,
            "measured": meas,
            "delta_pct": delta_pct,
            "stale": bool(delta_pct > STALE_THRESHOLD_PCT),
            "parse_failed": False,
        })
    stale_items = [it for it in items if it["stale"]]
    parse_failed_items = [it["name"] for it in items if it["parse_failed"]]
    return {
        "source_doc": LEDGER_DOC_REL.replace(os.sep, "/"),
        "threshold_pct": STALE_THRESHOLD_PCT,
        "stale_count": len(stale_items),
        "parse_failed_count": len(parse_failed_items),
        "parse_failed_items": parse_failed_items,
        "stale_items": [it["name"] for it in stale_items],
        "items": items,
    }


def _events_category(events: dict) -> dict:
    key_defs = [
        ("dead_events", "dead_events"),
        ("emit_zero_candidates", "emit_zero_candidates"),
        ("ref_zero_candidates", "ref_zero_candidates"),
        ("emit_no_ref_events", "emit_no_ref_events"),
        ("ref_no_emit_events", "ref_no_emit_events"),
    ]
    cat = {}
    for out_key, ledger_key in key_defs:
        val = events.get(ledger_key)
        cat[out_key] = list(val) if isinstance(val, (list, tuple)) else []
    by_class = events.get("dead_by_class")
    cat["dead_by_class"] = dict(sorted(by_class.items())) if isinstance(by_class, dict) else {}
    return cat


def _switches_category(switches: dict) -> dict:
    raw_dead = switches.get("dead_candidates")
    dead_names = list(raw_dead) if isinstance(raw_dead, (list, tuple)) else []
    details = switches.get("switches") if isinstance(switches.get("switches"), dict) else {}
    dead_records = []
    for nm in dead_names:
        rec = details.get(nm) if isinstance(details.get(nm), dict) else {}
        dead_records.append({
            "name": nm,
            "default": rec.get("default"),
            "line": rec.get("line"),
            "related_batch": rec.get("related_batch"),
            "comment": rec.get("comment", ""),
            "zero_read": rec.get("zero_read", True),
        })
    raw_d2 = switches.get("d2_marks")
    d2_records = []
    if isinstance(raw_d2, (list, tuple)):
        for r in raw_d2:
            if not isinstance(r, dict):
                continue
            d2_records.append({
                "name": r.get("name"),
                "line": r.get("line"),
                "category": r.get("category"),
                "comment": r.get("comment", ""),
                "zero_read": r.get("zero_read"),
            })
    d2_dead = switches.get("d2_dead_switches")
    d2_pending = switches.get("d2_pending_implement")
    if not isinstance(d2_dead, (list, tuple)):
        d2_dead = [r["name"] for r in d2_records if r.get("category") == "dead_switch"]
    if not isinstance(d2_pending, (list, tuple)):
        d2_pending = [r["name"] for r in d2_records if r.get("category") == "pending_implement"]
    return {
        "dead_candidates": dead_records,
        "dead_candidate_names": dead_names,
        "dead_marks": d2_records,
        "d2_marks": d2_records,
        "d2_dead_switch": list(d2_dead),
        "d2_pending_implement": list(d2_pending),
    }


def _organs_category(organs: dict) -> dict:
    objs = organs.get("organ_files") if isinstance(organs.get("organ_files"), list) else []
    unmapped_files = [
        f.get("rel") for f in objs
        if isinstance(f, dict) and f.get("register") == "unmapped"
    ]
    offline_files = [
        f.get("rel") for f in objs
        if isinstance(f, dict) and f.get("register") == "offline"
    ]
    unreg_raw = organs.get("unregistered_files")
    unreg_files = []
    if isinstance(unreg_raw, (list, tuple)):
        for u in unreg_raw:
            if isinstance(u, dict):
                unreg_files.append({
                    "rel": u.get("rel"),
                    "file_key": u.get("file_key"),
                    "category": u.get("category"),
                    "reason": u.get("reason"),
                })
    cat_counts = organs.get("counts_by_register")
    cat_counts = dict(sorted(cat_counts.items())) if isinstance(cat_counts, dict) else {}
    by_cat = {}
    for u in unreg_files:
        c = u.get("category") or "unknown"
        by_cat[c] = by_cat.get(c, 0) + 1
    unreg_total = _as_int(organs.get("unregistered_total"))
    if unreg_total is None:
        unreg_total = len(unmapped_files) + len(offline_files)
    return {
        "counts_by_register": cat_counts,
        "unmapped_files": unmapped_files,
        "offline_files": offline_files,
        "unregistered_categories": dict(sorted(by_cat.items())),
        "unregistered_files": unreg_files,
        "unregistered_total": unreg_total,
    }


def patrol(root: str, ledger_path: str, out_path: str, doc_path: str | None = None) -> int:
    """执行四类影子巡检并写 --out；返回进程退出码。"""
    root = os.path.abspath(root)
    ledger, err = _read_json(ledger_path)
    if err:
        sys.stderr.write(f"[deadlink] {err}\n")
        return 1
    meta = ledger.get("meta") if isinstance(ledger.get("meta"), dict) else {}
    warnings = []
    if not meta:
        warnings.append("ledger_missing:meta")
    events = ledger.get("events") if isinstance(ledger.get("events"), dict) else {}
    switches = ledger.get("switches") if isinstance(ledger.get("switches"), dict) else {}
    organs = ledger.get("organs") if isinstance(ledger.get("organs"), dict) else {}
    data = ledger.get("data") if isinstance(ledger.get("data"), dict) else {}
    modules = ledger.get("modules") if isinstance(ledger.get("modules"), dict) else {}

    cat_events = _events_category(events)
    cat_switches = _switches_category(switches)
    cat_organs = _organs_category(organs)
    doc_file = doc_path or os.path.join(root, LEDGER_DOC_REL)
    cat_stale = _stale_report(doc_file, ledger, warnings)

    unmapped_n = len(cat_organs["unmapped_files"])
    offline_n = len(cat_organs["offline_files"])
    unreg_total = cat_organs["unregistered_total"]
    registered_total = _as_int(organs.get("registered_total"))
    if registered_total is None:
        file_count = _len_or(organs.get("file_count"), organs.get("organ_files"))
        registered_total = max(0, file_count - unreg_total)
    result = {
        "schema_version": SCHEMA_VERSION,
        "generated": time.strftime("%Y-%m-%d %H:%M:%S"),
        "ledger_generated": meta.get("generated"),
        "ledger_schema": meta.get("schema_version"),
        "counts": {
            "events": {
                "event_consts": _as_int(events.get("event_consts")) or 0,
                "event_classes": _as_int(events.get("event_classes")) or 0,
                "dead_events": len(cat_events["dead_events"]),
                "emit_zero_candidates": len(cat_events["emit_zero_candidates"]),
                "ref_zero_candidates": len(cat_events["ref_zero_candidates"]),
                "emit_no_ref_events": len(cat_events["emit_no_ref_events"]),
                "ref_no_emit_events": len(cat_events["ref_no_emit_events"]),
            },
            "switches": {
                "total": _len_or(switches.get("total"), switches.get("switches")),
                "true": _as_int(switches.get("true")) or 0,
                "false": _as_int(switches.get("false")) or 0,
                "dead_candidates": len(cat_switches["dead_candidates"]),
                "d2_marks": len(cat_switches["d2_marks"]),
                "d2_dead_switch": len(cat_switches["d2_dead_switch"]),
                "d2_pending_implement": len(cat_switches["d2_pending_implement"]),
            },
            "organs": {
                "file_count": _len_or(organs.get("file_count"), organs.get("organ_files")),
                "unmapped": unmapped_n,
                "offline": offline_n,
                "unregistered_total": unreg_total,
                "registered_total": registered_total,
            },
            "ledger_stale": {
                "items": len(cat_stale["items"]),
                "stale_count": cat_stale["stale_count"],
                "parse_failed": cat_stale["parse_failed_count"],
            },
        },
        "categories": {
            "events": cat_events,
            "switches": cat_switches,
            "organs": cat_organs,
            "ledger_stale": cat_stale,
        },
        "warnings": sorted(set(warnings)),
    }
    try:
        out_abs = os.path.abspath(out_path)
        os.makedirs(os.path.dirname(out_abs), exist_ok=True)
        with open(out_abs, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(result, fh, ensure_ascii=False, indent=2)
    except OSError as _e:
        _log(f"[deadlink] 写出失败: {out_path}: {_e}")
        return 1
    c = result["counts"]
    sys.stdout.write(
        f"[deadlink] ledger={os.path.abspath(ledger_path)} | "
        f"events dead={c['events']['dead_events']} zero_emit={c['events']['emit_zero_candidates']} "
        f"zero_ref={c['events']['ref_zero_candidates']} | "
        f"switches dead={c['switches']['dead_candidates']} d2={c['switches']['d2_marks']} | "
        f"organs unmapped={c['organs']['unmapped']} unregistered={c['organs']['unregistered_total']} | "
        f"stale={c['ledger_stale']['stale_count']}/{c['ledger_stale']['items']} "
        f"parse_failed={c['ledger_stale']['parse_failed']} | "
        f"warnings={len(result['warnings'])} | out={out_abs}\n"
    )
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=os.getcwd())
    ap.add_argument("--ledger", default=None,
                    help="机器账 JSON 路径（默认 <root>/data/reports/framework_ledger/ledger.json）")
    ap.add_argument("--out", default=None,
                    help="巡检输出路径（默认 <root>/data/reports/deadlink/patrol.json）")
    args = ap.parse_args()
    root = os.path.abspath(args.root)
    if not os.path.isdir(root):
        _log(f"[deadlink] --root 不存在: {root}")
        return 2
    ledger_path = args.ledger if args.ledger else os.path.join(root, LEDGER_REL)
    out_path = args.out if args.out else os.path.join(root, OUT_REL)
    return patrol(root, ledger_path, out_path)


if __name__ == "__main__":
    raise SystemExit(main())
