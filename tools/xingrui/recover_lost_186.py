# -*- coding: utf-8 -*-
"""★493.186A：从 09-23 全量快照中抽取 12-01 丢失节点，产出独立 staging。

只读源文件与 lost 清单；只写 --out 目录；绝不触碰 data/knowledge/parquet* / cold*。
用法：
    python tools/xingrui/recover_lost_186.py
    python tools/xingrui/recover_lost_186.py --out data/knowledge/recovery_staging_186
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import shutil
import sys
import time

import pyarrow as pa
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
DEFAULT_LOST = os.path.join(ROOT, "data", "knowledge", "restore_report.json")
DEFAULT_SOURCE = os.environ.get(
    "M186_SOURCE",
    os.path.join(ROOT, "data", "knowledge", "restore_backups",
                 "pulse_knowledge_snapshot.json.20260923_093831.bak"))
DEFAULT_OUT = os.path.join(ROOT, "data", "knowledge", "recovery_staging_186")
DEFAULT_SCHEMA_FROM = os.path.join(ROOT, "data", "knowledge", "parquet")


def _norm_id(raw) -> str:
    _s = str(raw or "").strip()
    if _s.startswith("node:"):
        _s = _s[5:]
    return _s


def _sha256(path: str) -> str:
    _h = hashlib.sha256()
    with open(path, "rb") as _f:
        for _chunk in iter(lambda: _f.read(4 * 1024 * 1024), b""):
            _h.update(_chunk)
    return _h.hexdigest()


def _coerce(val, typ):
    try:
        if pa.types.is_string(typ):
            return "" if val is None else str(val)
        if pa.types.is_floating(typ):
            return 0.0 if val is None else float(val)
        if pa.types.is_integer(typ):
            return 0 if val is None else int(val)
        if pa.types.is_boolean(typ):
            return bool(val)
        if pa.types.is_list(typ):
            if not isinstance(val, list):
                return []
            _vt = typ.value_type
            if pa.types.is_struct(_vt):
                _out = []
                for _it in val:
                    if isinstance(_it, dict):
                        _out.append({_n: _it.get(_n) for _n in _vt.names})
                return _out
            return [("" if _x is None else str(_x)) if pa.types.is_string(_vt) else _x for _x in val]
        return val
    except Exception as _e:
        silent_exc(_e, where="recover_lost_186._coerce", level="debug")
        if pa.types.is_string(typ):
            return ""
        if pa.types.is_floating(typ):
            return 0.0
        if pa.types.is_integer(typ):
            return 0
        if pa.types.is_boolean(typ):
            return False
        if pa.types.is_list(typ):
            return []
        return None


def _load_live_schema(schema_from: str) -> pa.Schema:
    _files = glob.glob(os.path.join(schema_from, "**", "*.parquet"), recursive=True)
    if not _files:
        raise SystemExit(f"找不到现库 parquet 用于取 schema: {schema_from}")
    return pq.read_schema(_files[0])


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.186A 丢失节点抽取")
    _ap.add_argument("--lost", default=DEFAULT_LOST)
    _ap.add_argument("--source", default=DEFAULT_SOURCE)
    _ap.add_argument("--out", default=DEFAULT_OUT)
    _ap.add_argument("--schema-from", default=DEFAULT_SCHEMA_FROM)
    _a = _ap.parse_args()

    _t0 = time.time()
    _out = os.path.abspath(_a.out)
    if not os.path.isdir(os.path.dirname(_out)):
        raise SystemExit(f"输出父目录不存在: {os.path.dirname(_out)}")

    print(f"[186A] lost={_a.lost}")
    print(f"[186A] source={_a.source}")
    _lost_doc = json.load(open(_a.lost, encoding="utf-8"))
    _lost_raw = list(_lost_doc.get("lost_ids") or [])
    _lost_set = {_norm_id(x) for x in _lost_raw if _norm_id(x)}
    print(f"[186A] lost_ids={len(_lost_raw)} 去重后={len(_lost_set)}")

    _schema = _load_live_schema(_a.schema_from)
    _cols = list(_schema.names)
    print(f"[186A] 现库列数={len(_cols)}（不含分区列 evol_level）")
    _schema_full = _schema.append(pa.field("evol_level", pa.string()))

    _size = os.path.getsize(_a.source)
    _sha = _sha256(_a.source)
    print(f"[186A] 源={_size / 1024 / 1024:.1f}MB sha256={_sha[:16]}…")
    _t_load = time.time()
    _src = json.load(open(_a.source, encoding="utf-8"))
    _nodes = _src.get("nodes") or []
    print(f"[186A] 源节点={len(_nodes)} 载入耗时={time.time() - _t_load:.1f}s")

    _fill = {c: 0 for c in _cols}
    _rows = []
    _seen = set()
    _empty = []
    _matched = 0
    _lv_count = {"L1": 0, "L2": 0, "L3": 0}
    for _n in _nodes:
        if not isinstance(_n, dict):
            continue
        _nid = _norm_id(_n.get("node_id"))
        if not _nid or _nid not in _lost_set or _nid in _seen:
            continue
        _matched += 1
        _content = _n.get("value")
        if _content is None:
            _content = _n.get("content")
        if not isinstance(_content, str) or not _content.strip():
            _empty.append(_nid)
            continue
        _seen.add(_nid)
        _row = {}
        for _c in _cols:
            if _c in _n:
                _row[_c] = _coerce(_n.get(_c), _schema.field(_c).type)
            else:
                _fill[_c] += 1
                _row[_c] = _coerce(None, _schema.field(_c).type)
        _lv = str(_n.get("evol_level") or "L2").upper()
        if _lv not in ("L1", "L2", "L3"):
            _lv = "L2"
        _row["evol_level"] = _lv
        _lv_count[_lv] += 1
        _rows.append(_row)

    print(f"[186A] 源中命中={_matched} 可恢复(content非空)={len(_rows)} 空正文={len(_empty)}")

    if os.path.isdir(_out):
        shutil.rmtree(_out, ignore_errors=True)
    os.makedirs(_out, exist_ok=True)
    _table = pa.Table.from_pylist(_rows, schema=_schema_full)
    pq.write_to_dataset(_table, root_path=_out, partition_cols=["evol_level"],
                        compression="snappy", basename_template="recovered-{i}.parquet")
    _parts = sorted(d for d in os.listdir(_out) if d.startswith("evol_level="))

    _recovered_ids = {_norm_id(_r["node_id"]) for _r in _rows}
    _unrecoverable = sorted(x for x in {_norm_id(i) for i in _lost_raw} if x not in _recovered_ids)

    _sample = [{"node_id": "node:" + _norm_id(_r["node_id"]),
                "content_head": str(_r["value"])[:80],
                "evol_level": _r["evol_level"]} for _r in _rows[:10]]

    _rep = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "batch": "493.186A",
        "lost_total": len(_lost_raw),
        "lost_unique": len(_lost_set),
        "source": {"path": _a.source, "size_bytes": _size, "sha256": _sha,
                   "version": _src.get("version"), "created_at": _src.get("created_at"),
                   "total_nodes_all": _src.get("total_nodes_all"),
                   "save_mode": _src.get("save_mode")},
        "matched_in_source": _matched,
        "recovered_total": len(_rows),
        "empty_content": {"count": len(_empty), "ids": ["node:" + x for x in _empty]},
        "unrecoverable": {"count": len(_unrecoverable),
                          "ids": ["node:" + x for x in _unrecoverable]},
        "per_level": _lv_count,
        "columns": _cols,
        "column_count": len(_cols),
        "partition_dirs": _parts,
        "filled_defaults": {k: v for k, v in _fill.items() if v},
        "sample10": _sample,
        "parquet_files": len(glob.glob(os.path.join(_out, "**", "*.parquet"), recursive=True)),
        "elapsed_s": round(time.time() - _t0, 1),
    }
    _rp = os.path.join(_out, "recovery_report.json")
    with open(_rp, "w", encoding="utf-8") as _f:
        json.dump(_rep, _f, ensure_ascii=False, indent=1)
    print(f"[186A] 写出: {_out} | 分区={_parts} | 报告={os.path.basename(_rp)}")
    print(f"[186A] recovered={len(_rows)} unrecoverable={len(_unrecoverable)} 耗时={_rep['elapsed_s']}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
