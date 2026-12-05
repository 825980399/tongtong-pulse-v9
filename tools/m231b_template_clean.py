# -*- coding: utf-8 -*-
"""★493.231B：存量模板安全清洗 + 全量 checksum 校准 + WAL 归档。

默认 --dry-run；--apply 需曈曈停止。
只改 value / checksum / template_version(仅 2 条)；原子写。
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import sys
import time

import pyarrow as pa
import pyarrow.parquet as pq

ROOT = r"d:\xinrenlei\tongtong-pulse-v9"
sys.path.insert(0, ROOT)
from nucleus.knowledge_noise_filter import strip_template_v231  # noqa: E402
from nucleus._silent_except import silent_exc  # noqa: E402

K = os.path.join(ROOT, "data", "knowledge")
WL = os.path.join(ROOT, "data", "reports", "m231b_unresolved_109.json")
DRY = os.path.join(ROOT, "data", "reports", "m231b_clean_dryrun.json")
AUDIT = os.path.join(ROOT, "data", "reports", "m231b_clean_audit.json")
WAL = os.path.join(K, "snapshot_incremental_m183.jsonl")
DEMOTE = ("node:7ab4257d45d9888d", "node:651df8eac90eebee")
EXPECT = {"L1": (1365, 439, 0), "L2": (10718, 4731, 95), "L3": (997, 932, 14)}


def _files():
    return {lv: glob.glob(os.path.join(K, "parquet", f"evol_level={lv}", "*.parquet"))[0]
            for lv in ("L1", "L2", "L3")}


def _wl_ids():
    d = json.load(open(WL, encoding="utf-8"))
    return {x["node_id"] for x in d}


def _checksum(nid, value, lv, importance, version):
    return hashlib.sha256(
        f"{nid}:{value}:{lv}:{importance}:{version}".encode()).hexdigest()[:16]


def _plan(files, wl):
    out = {}
    for lv, f in files.items():
        t = pq.read_table(f)
        rows = t.to_pylist()
        plan = []
        for r in rows:
            nid = str(r["node_id"])
            old = str(r.get("value") or "")
            if nid in wl:
                plan.append({"node_id": nid, "old_len": len(old), "new_len": len(old),
                             "rollback": True, "reason": "whitelist"})
                continue
            nv, ch, still = strip_template_v231(old)
            if old and (not nv or still):
                plan.append({"node_id": nid, "old_len": len(old), "new_len": len(old),
                             "rollback": True, "reason": "still_has"})
            elif ch:
                plan.append({"node_id": nid, "old_len": len(old), "new_len": len(nv),
                             "rollback": False, "reason": ""})
            else:
                plan.append({"node_id": nid, "old_len": len(old), "new_len": len(old),
                             "rollback": False, "reason": "no_change"})
        out[lv] = {"table": t, "rows": rows, "plan": plan}
    return out


def _dry(plan):
    res = {"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"), "layers": {}, "samples": []}
    for lv, p in plan.items():
        rows, pl = p["rows"], p["plan"]
        clean = sum(1 for x in pl if x["reason"] == "")
        wl = sum(1 for x in pl if x["reason"] == "whitelist")
        empty = sum(1 for x in pl if x["reason"] == "empty")
        res["layers"][lv] = {"rows": len(rows), "clean": clean, "whitelist": wl,
                             "empty": empty,
                             "rollback_other": sum(1 for x in pl if x["reason"] == "still_has")}
        res["details"] = res.get("details", {})
        res["details"][lv] = [dict(x, level=lv) for x in pl
                              if x["reason"] in ("", "still_has", "whitelist")]
        _c = [(x, r) for x, r in zip(pl, rows) if x["reason"] == ""]
        if _c:
            _s = sorted(_c, key=lambda z: z[0]["new_len"])
            _pick = _s[:2] + _s[-2:] + _s[len(_s)//2-1:len(_s)//2+1]
            _multi = [z for z in _c if str(z[1]["value"]).count("（由") >= 2][:2]
            _pick += _multi
            _pick += _s[::max(1, len(_s)//2)][:4]
            _seen = set()
            for _x, _r in _pick:
                if _x["node_id"] in _seen or len(_seen) >= 10:
                    continue
                _seen.add(_x["node_id"])
                res["samples"].append({"level": lv, "node_id": _x["node_id"],
                                       "old_len": _x["old_len"], "new_len": _x["new_len"],
                                       "head": str(_r["value"])[:60]})
            _have = sum(1 for z in res["samples"] if z["level"] == lv)
            for _x, _r in _s:
                if _have >= 10:
                    break
                if _x["node_id"] in _seen:
                    continue
                _seen.add(_x["node_id"])
                _have += 1
                res["samples"].append({"level": lv, "node_id": _x["node_id"],
                                       "old_len": _x["old_len"], "new_len": _x["new_len"],
                                       "head": str(_r["value"])[:60]})
    return res


def _write_layer(lv, p, new_values, new_checks, demote_ids, meta_checksum, apply):
    t = p["table"]
    n = t.num_rows
    if "value" in t.column_names:
        t = t.set_column(t.column_names.index("value"),
                         pa.field("value", t.schema.field("value").type), pa.array(new_values))
    t = t.set_column(t.column_names.index("checksum"),
                     pa.field("checksum", pa.string()), pa.array(new_checks))
    tv = ["" if str(r["node_id"]) in demote_ids else str(r.get("template_version") or "")
          for r in p["rows"]]
    t = t.set_column(t.column_names.index("template_version"),
                     pa.field("template_version", pa.string()), pa.array(tv))
    _md = dict(t.schema.metadata or {})
    _md.update({b"node_list_checksum": meta_checksum.encode(),
                b"write_time": time.strftime("%Y-%m-%dT%H:%M:%S").encode()})
    t = t.replace_schema_metadata(_md)
    f = _files()[lv]
    tmp = f + ".m231btmp"
    pq.write_table(t, tmp)
    chk = pq.read_table(tmp)
    assert chk.num_rows == n
    assert [str(x) for x in chk.column("node_id").to_pylist()] == \
           [str(r["node_id"]) for r in p["rows"]]
    # ★V6：除 value/checksum/template_version 外逐列一致
    _skip = {"value", "checksum", "template_version"}
    for _c in t.column_names:
        if _c in _skip:
            continue
        if chk.column(_c).to_pylist() != t.column(_c).to_pylist():
            raise AssertionError(f"[231B] V6 差异列: {lv}/{_c}")
    os.replace(tmp, f)
    return True


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args(argv)
    wl = _wl_ids()
    files = _files()
    plan = _plan(files, wl)
    dry = _dry(plan)
    for lv, p in plan.items():
        d = dry["layers"][lv]
        exp = dict(zip(("rows", "clean", "whitelist"), EXPECT[lv]))
        if (d["rows"], d["clean"], d["whitelist"]) != tuple(EXPECT[lv]):
            print(f"[231B] {lv} 不符: {d} vs {EXPECT[lv]} ⇒ 停止")
            return 2
        if d["empty"] or d["rollback_other"]:
            print(f"[231B] {lv} 异常: empty={d['empty']} rollback_other={d['rollback_other']}")
            return 2
    if len(wl) != 109:
        print(f"[231B] 白名单 {len(wl)} ≠ 109 ⇒ 停止")
        return 2
    json.dump(dry, open(DRY, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"[231B] dry-run: " + " | ".join(
        f"{lv} clean={dry['layers'][lv]['clean']} wl={dry['layers'][lv]['whitelist']}"
        for lv in ("L1", "L2", "L3")) + f" wl_total={len(wl)}")
    if not args.apply:
        print("[231B] dry-run only（--apply 才写盘）")
        return 0

    # 全库新值/新 checksum
    new_vals, new_chks = {}, {}
    all_triplets = []
    for lv, p in plan.items():
        vals, chks = [], []
        for r, x in zip(p["rows"], p["plan"]):
            v = str(r["value"] or "")
            if x["reason"] == "":
                v = strip_template_v231(v)[0]
            c = _checksum(str(r["node_id"]), v, lv, r.get("importance"), r.get("version"))
            vals.append(v)
            chks.append(c)
            all_triplets.append(f"{r['node_id']}:{c}:{int(r.get('activation_count') or 0)}")
        new_vals[lv] = vals
        new_chks[lv] = chks
    meta_cs = hashlib.sha256("|".join(sorted(all_triplets)).encode()).hexdigest()[:16]

    def _sha(fp):
        return hashlib.sha256(open(fp, 'rb').read()).hexdigest()
    t0 = time.time()
    sha_before = {lv: _sha(f) for lv, f in files.items()}
    written = {}
    for lv, p in plan.items():
        written[lv] = _write_layer(lv, p, new_vals[lv], new_chks[lv],
                                   set(DEMOTE), meta_cs, True)
    sha_after = {lv: _sha(f) for lv, f in _files().items()}
    # 自检
    checks = {"rows": {}, "wl_left": 0, "v2tpl": 0, "checksum_ok": 0, "checksum_total": 0}
    for lv, f in _files().items():
        t = pq.read_table(f)
        rows = t.to_pylist()
        checks["rows"][lv] = len(rows)
        for r in rows:
            _c = _checksum(str(r["node_id"]), str(r.get("value") or ""), lv,
                           r.get("importance"), r.get("version"))
            checks["checksum_total"] += 1
            checks["checksum_ok"] += (_c == str(r.get("checksum") or ""))
            if str(r["node_id"]) in wl and strip_template_v231(str(r.get("value") or ""))[2]:
                checks["wl_left"] += 1
            if str(r.get("template_version") or "") == "v2" and \
                    strip_template_v231(str(r.get("value") or ""))[2]:
                checks["v2tpl"] += 1
    print(f"[231B] apply checks: {checks}")

    # WAL manifest + 归档
    cur = set()
    for lv, f in _files().items():
        cur.update(str(x) for x in pq.read_table(f, columns=["node_id"]).column("node_id").to_pylist())
    wl_rows = []
    for line in open(WAL, encoding="utf-8", errors="ignore") if os.path.isfile(WAL) else []:
        try:
            wl_rows.append(json.loads(line))
        except Exception as _e:
            silent_exc(_e, where="m231b_template_clean.wal[json]", level="debug")
    uniq = {str(d.get("node_id") or (d.get("node") or {}).get("node_id") or "") for d in wl_rows}
    uniq.discard("")
    miss_u = [i for i in uniq if i not in cur]
    miss_rows = []
    for d in wl_rows:
        nid = str(d.get("node_id") or (d.get("node") or {}).get("node_id") or "")
        if nid and nid not in cur:
            miss_rows.append(nid)
    def _tpl(v):
        s = str(v or "")
        return ("条相关知识归纳" in s), ("（由" in s or "(由" in s)
    man = {"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
           "lines": len(wl_rows),
           "upserts": sum(1 for d in wl_rows if str(d.get("op") or "") == "upsert"),
           "unique_ids": len(uniq),
           "unique_missing": len(miss_u),
           "rows_missing": len(miss_rows),
           "unique_missing_ids": miss_u,
           "unique_missing_narrow_tpl": sum(1 for d in wl_rows
                                             if str(d.get("node_id") or "") in miss_u
                                             and _tpl((d.get("node") or {}).get("value"))[0]),
           "unique_missing_generic_tpl": sum(1 for d in wl_rows
                                             if str(d.get("node_id") or "") in miss_u
                                             and _tpl((d.get("node") or {}).get("value"))[1]),
           "rows_missing_narrow_tpl": sum(1 for d in wl_rows
                                          if str(d.get("node_id") or "") in set(miss_rows)
                                          and _tpl((d.get("node") or {}).get("value"))[0]),
           "rows_missing_generic_tpl": sum(1 for d in wl_rows
                                           if str(d.get("node_id") or "") in set(miss_rows)
                                           and _tpl((d.get("node") or {}).get("value"))[1])}
    json.dump(man, open(os.path.join(ROOT, "data", "reports", "m231b_wal_manifest.json"),
                        "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    arch_dir = os.path.join(K, "archive")
    os.makedirs(arch_dir, exist_ok=True)
    arch = os.path.join(arch_dir, "snapshot_incremental_m183_archived_m231b_20261205.jsonl")
    if os.path.isfile(WAL):
        os.replace(WAL, arch)
    audit = {"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
             "elapsed_sec": round(time.time() - t0, 2),
             "dry": dry["layers"], "checks": checks,
             "sha_before": sha_before, "sha_after": sha_after,
             "meta_checksum": meta_cs, "wal": man, "archive": arch}
    json.dump(audit, open(AUDIT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    _all = []
    for lv, f in _files().items():
        for r in pq.read_table(f, columns=["node_id", "checksum", "activation_count"]).to_pylist():
            _all.append(f"{r['node_id']}:{r['checksum']}:{int(r.get('activation_count') or 0)}")
    _indep = hashlib.sha256("|".join(sorted(_all)).encode()).hexdigest()[:16]
    _md = {lv: dict(pq.read_schema(f).metadata or {}) for lv, f in _files().items()}
    checks["meta_independent"] = _indep
    checks["meta_in_files"] = {lv: _md[lv].get(b"node_list_checksum", b"").decode() for lv in _md}
    print(f"[231B] apply 完成: {checks} elapsed={audit['elapsed_sec']}s")
    return 0 if (checks["checksum_ok"] == checks["checksum_total"] and checks["v2tpl"] == 0
                 and checks["wl_left"] == 109) else 3


if __name__ == "__main__":
    sys.exit(main())
