# -*- coding: utf-8 -*-
"""★493.205A：肾脏淘汰规则离线体检（13 条规则纯函数复刻，只读）。

用法：python tools/rule_audit/audit_rules.py
产物：data/reports/rule_audit/rule_audit_<ts>.json + 控制台摘要
红线：不 import PulseKidney、不写生产数据；R0/R9 为近似口径（见报告）。
"""
from __future__ import annotations

import glob
import json
import os
import sys
import time
from collections import Counter

import pyarrow.parquet as pq

ROOT = r"d:\xinrenlei\tongtong-pulse-v9"
sys.path.insert(0, ROOT)

import config  # noqa: E402
from nucleus._silent_except import silent_exc  # noqa: E402
from nucleus.knowledge.KnowledgeQualityScorer import get_quality_scorer  # noqa: E402
from nucleus.knowledge_noise_filter import is_path_fragment_word  # noqa: E402

K = os.path.join(ROOT, "data", "knowledge")
OUT = os.path.join(ROOT, "data", "reports", "rule_audit")
os.makedirs(OUT, exist_ok=True)

COLS = ["node_id", "value", "keywords", "importance", "created_at", "activation_count",
        "space_path", "state", "source_organ", "trust_score", "quality_flag", "ephemeral"]
RULE_NAMES = ["R0 主动遗忘", "R1 ephemeral过期", "R2 自代码L2低信", "R3 自代码L2中信",
              "R4 L1路径碎片", "R5 L1零年龄阈值", "R6 L1年龄+C", "R7 L1质量<25",
              "R8 L1年龄+低活跃", "R9 L1偏见加速", "R10 L1压力C零活", "R11 L2常规降级",
              "R12 L1占比保护"]


def _load_nodes():
    rows, seen = [], set()
    for lv in ("L1", "L2", "L3"):
        for f in sorted(glob.glob(os.path.join(K, "parquet", f"evol_level={lv}", "*.parquet"))):
            t = pq.read_table(f, columns=[c for c in COLS if c in pq.read_schema(f).names])
            for r in t.to_pylist():
                nid = str(r.get("node_id") or "")
                if not nid or nid in seen:
                    continue
                seen.add(nid)
                r["_lv"] = lv
                rows.append(r)
    for f in sorted(glob.glob(os.path.join(K, "cold", "*.parquet"))):
        t = pq.read_table(f, columns=[c for c in COLS if c in pq.read_schema(f).names])
        for r in t.to_pylist():
            nid = str(r.get("node_id") or "")
            if not nid or nid in seen:
                continue
            seen.add(nid)
            r["_lv"] = str(r.get("evol_level") or "L1")
            rows.append(r)
    return rows


def main() -> int:
    ts = time.strftime("%Y%m%d_%H%M%S")
    kcfg = getattr(config, "KIDNEY", {}) or {}
    l1_max = float(kcfg.get("l1_max_age_days", 30.0))
    l2_down = float(kcfg.get("l2_downgrade_age_days", 90.0))
    pressure_th = float(kcfg.get("pressure_threshold", 100000))
    forget_th = float(kcfg.get("forget_score_threshold", 0.6))

    rows = _load_nodes()
    total = len(rows)
    is_pressure = total > pressure_th
    eff_age = l1_max / 2 if is_pressure else l1_max
    now = time.time()
    scorer = get_quality_scorer()

    bits = [[0] * 13 for _ in range(total)]
    action = ["none"] * total
    scores = [None] * total
    dims_low = []

    for i, r in enumerate(rows):
        lv = r["_lv"]
        path = str(r.get("space_path") or "")
        trust = float(r.get("trust_score") or 50.0)
        state = str(r.get("state") or "")
        imp = str(r.get("importance") or "")
        act = int(r.get("activation_count") or 0)
        _ts = float(r.get("created_at") or 0.0)
        age_days = (now - _ts) / 86400.0 if _ts else 0.0
        age_hours = age_days * 24
        frag = 0
        if path:
            frag = sum(1 for p in path.rstrip("/").split("/") if p and is_path_fragment_word(p))
        _hit = []

        def mark(idx):
            if not bits[i][idx]:
                bits[i][idx] = 1
                _hit.append(idx)

        # R1（独立前置循环）
        if bool(r.get("ephemeral")) and lv != "L3" and state != "locked":
            if age_hours > (6.0 if trust < 30 else 24.0):
                mark(1)
        # 主循环（按代码顺序，首个命中即动作）
        if lv != "L3" and state != "locked":
            if False:  # R0 不可算
                mark(0)
            if lv == "L2" and path.startswith("/自我理解/代码"):
                if trust < 15.0 and age_hours > 1.0:
                    mark(2)
                elif trust < 30.0 and age_hours > 6.0:
                    mark(3)
            if lv == "L1" and path:
                if frag >= 2 or (frag >= 1 and trust < 30.0):
                    mark(4)
            if lv == "L1":
                if eff_age <= 0 and (imp == "C" or act < 2):
                    mark(5)
                if age_days > eff_age and imp == "C":
                    mark(6)
                if eff_age > 0 and age_days > 1:
                    try:
                        _q = scorer.score(str(r.get("value") or ""),
                                          r.get("keywords") or [],
                                          str(r.get("source_organ") or ""),
                                          path, trust)
                        scores[i] = float(_q.get("total_score", -1))
                        if scores[i] < 25:
                            mark(7)
                            if len(dims_low) < 100000:
                                dims_low.append(_q.get("dimensions") or {})
                    except Exception as _e:
                        silent_exc(_e, where="audit_rules.r7_score", level="debug")
                        scores[i] = -1.0
                if age_days > eff_age and act < 2:
                    mark(8)
                if False:  # R9 不可算
                    mark(9)
                if is_pressure and imp == "C" and act == 0:
                    mark(10)
            if lv == "L2":
                if age_days > l2_down and act < 3:
                    mark(11)
        # 最终动作：按代码优先级取首个“删除/降级”规则
        _del_order = [0, 1, 2, 4, 5, 6, 7, 8, 9, 10]
        _down_order = [3, 11]
        if any(bits[i][k] for k in _del_order):
            action[i] = "delete"
        elif any(bits[i][k] for k in _down_order):
            action[i] = "downgrade"

    # 统计
    lab = [str(r.get("quality_flag")) for r in rows]
    per_rule = []
    for j in range(13):
        idx = [i for i in range(total) if bits[i][j]]
        dist = Counter(lab[i] for i in idx)
        per_rule.append({
            "rule": RULE_NAMES[j], "hits": len(idx),
            "pct": round(100.0 * len(idx) / max(total, 1), 3),
            "label_dist": dict(dist),
            "clean_ratio": round(dist.get("clean", 0) / max(len(idx), 1), 4),
        })

    false_kill = []
    for i in range(total):
        if action[i] == "delete" and lab[i] == "clean" \
                and float(rows[i].get("trust_score") or 0) >= 50 \
                and int(rows[i].get("activation_count") or 0) >= 3:
            _rules = [RULE_NAMES[j].split(" ")[0] for j in range(13) if bits[i][j]]
            false_kill.append({
                "node_id": rows[i]["node_id"], "path": rows[i].get("space_path"),
                "rules": _rules, "trust": rows[i].get("trust_score"),
                "age_days": round((now - float(rows[i].get("created_at") or 0)) / 86400.0, 1),
                "activation": rows[i].get("activation_count"),
            })
    false_kill.sort(key=lambda x: (-float(x["trust"] or 0), -int(x["activation"] or 0)))

    overlap = [[0] * 13 for _ in range(13)]
    for i in range(total):
        for a in range(13):
            if not bits[i][a]:
                continue
            for b in range(a + 1, 13):
                if bits[i][b]:
                    overlap[a][b] += 1
                    overlap[b][a] += 1

    _valid_scores = [s for s in scores if s is not None and s >= 0]
    hist = Counter(min(9, int(s // 10)) for s in _valid_scores)
    dim_avg = {}
    if dims_low:
        for k in dims_low[0]:
            dim_avg[k] = round(sum(float(d.get(k, 0)) for d in dims_low) / len(dims_low), 2)

    l1_n = sum(1 for r in rows if r["_lv"] == "L1")
    res = {
        "generated_at": ts, "total_nodes": total, "l1_count": l1_n,
        "params_effective": {"l1_max_age_days": l1_max, "l2_downgrade_age_days": l2_down,
                             "pressure_threshold": pressure_th, "under_pressure": is_pressure,
                             "effective_max_age": eff_age, "forget_score_threshold": forget_th},
        "rules": per_rule,
        "dead_rules": [p["rule"] for p in per_rule if p["hits"] == 0],
        "action_counts": dict(Counter(action)),
        "false_kill_top20": false_kill[:20],
        "false_kill_total": len(false_kill),
        "overlap_matrix": overlap,
        "r7_low_score_dims_avg": dim_avg,
        "score_histogram_10bin": {str(k * 10): hist.get(k, 0) for k in range(10)},
        "unavailable": {"R0": "无运行时 _forget_candidates", "R9": "无运行时 _biased_branches（日志无可用路径）"},
        "r12_l1_ratio": round(l1_n / max(total, 1), 4),
    }
    out = os.path.join(OUT, f"rule_audit_{ts}.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)

    print(f"总节点={total} L1={l1_n} 压力={is_pressure} eff_age={eff_age}")
    for p in per_rule:
        print(f"  {p['rule']:<16} hits={p['hits']:<6} clean%={p['clean_ratio']:.2f} {p['label_dist']}")
    print("动作:", res["action_counts"], "| 死规则:", res["dead_rules"])
    print("误杀嫌疑:", len(false_kill), "| R7分项:", dim_avg)
    print("report:", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
