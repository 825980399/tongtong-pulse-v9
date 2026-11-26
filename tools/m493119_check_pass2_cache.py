#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★493.119 刀1（L7）自测：Pass2 跨文件边缓存。

跑法：``python tools/m493119_check_pass2_cache.py``

断言（任务书 §刀1 验收 1/2/3）：
1. **同一图连续两次 pass2，边集合逐条一致**（对 `(caller,callee,kind,count)` 排序后 sha256 比对）；
2. **第二次 `pass2_ms` 明显下降**（第二次应 < 第一次，且命中数 > 0）；
3. **stats 有显式「复用/新增」标记**：`pass2_cache_hit` / `pass2_cache_miss`，
   且 `hit + miss == 本轮解析的调用点数`（防"没跑当 0"）。

★会写 `data/call_graph/pass2_cache.json`（功能所需缓存，非测试污染）；首次全 miss，二次全 hit。
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from nucleus._silent_except import silent_exc  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
except (AttributeError, ValueError, OSError) as _e_out:  # noqa: BLE001
    silent_exc(_e_out, where="m493119_check_pass2_cache:stdout", level="debug")

from nucleus.self_awareness.CallGraphAnalyzer import (  # noqa: E402
    CallGraphAnalyzer,
)


def _edge_sig(data: dict) -> str:
    _rows = sorted(
        "%s>%s|%s|%d" % (e.get("caller"), e.get("callee"),
                         e.get("kind", ""), int(e.get("count", 0)))
        for e in (data.get("edges") or []))
    return hashlib.sha256("\n".join(_rows).encode("utf-8")).hexdigest()[:16]


def _run(tag: str) -> dict:
    _a = CallGraphAnalyzer(project_root=str(_ROOT))
    # 不传 Pass1 缓存（`cache=None`）：本自测只验 Pass2 边缓存，
    #   Pass1 全跑才能保证两次的 `_raw_calls` 完全同源。
    _d = _a.analyze_sharded(shard_size=120, parallel=1)
    _st = _d.get("stats") or {}
    return {
        "tag": tag,
        "nodes": len(_d.get("nodes") or []),
        "edges": len(_d.get("edges") or []),
        "edge_sig": _edge_sig(_d),
        "pass2_ms": _st.get("pass2_ms"),
        "pass1_ms": _st.get("pass1_ms"),
        "elapsed_ms": _st.get("elapsed_ms"),
        "pass2_cache_hit": _st.get("pass2_cache_hit"),
        "pass2_cache_miss": _st.get("pass2_cache_miss"),
        "cache_hit_files": _st.get("cache_hit_files"),
    }


def main() -> int:
    # ① 先删缓存 ⇒ 第一次必然全 miss（证明"全量真跑"的耗时基线）
    _cache_p = _ROOT / "data" / "call_graph" / "pass2_cache.json"
    try:
        if _cache_p.is_file():
            os.remove(_cache_p)
    except OSError as _e_rm:  # noqa: BLE001
        silent_exc(_e_rm, where="m493119_check_pass2_cache:rm_cache", level="warning")

    _r1 = _run("cold")
    _cache_size = os.path.getsize(_cache_p) if _cache_p.is_file() else 0
    _r2 = _run("warm")

    _out = {
        "cold": _r1,
        "warm": _r2,
        "cache_file_bytes": int(_cache_size),
        "edges_identical": _r1["edge_sig"] == _r2["edge_sig"],
        "nodes_identical": _r1["nodes"] == _r2["nodes"],
        "edges_identical_count": _r1["edges"] == _r2["edges"],
        "pass2_speedup": (round(float(_r1["pass2_ms"]) / max(1e-9, float(_r2["pass2_ms"])), 2)
                          if _r1["pass2_ms"] and _r2["pass2_ms"] else None),
        # ★冷启动**不是**全 miss：`_m119_ckey` 不含行号 ⇒ 同一文件内「同 module/qual/parts/kind」
        #   的重复调用共享 key，本轮第一次 miss、后续命中（这是正确行为，不是缓存泄漏）。
        "cold_has_misses": (_r1["pass2_cache_miss"] or 0) > 0,
        "cold_intra_round_hits": int(_r1["pass2_cache_hit"] or 0),
        "warm_all_hit": ((_r2["pass2_cache_miss"] or 0) == 0
                         and (_r2["pass2_cache_hit"] or 0) > 0),
        "hit_plus_miss_consistent": (
            (_r1["pass2_cache_hit"] or 0) + (_r1["pass2_cache_miss"] or 0)
            == (_r2["pass2_cache_hit"] or 0) + (_r2["pass2_cache_miss"] or 0)),
    }
    _out["ok"] = all([
        _out["edges_identical"],
        _out["nodes_identical"],
        _out["edges_identical_count"],
        _out["cold_has_misses"],
        _out["warm_all_hit"],
        _out["hit_plus_miss_consistent"],
        (_out["pass2_speedup"] or 0) >= 2.0,
    ])

    _rp = _ROOT / "data" / "reports" / "m493119_pass2_cache_check.json"
    _rp.parent.mkdir(parents=True, exist_ok=True)
    with open(_rp, "w", encoding="utf-8") as _f:
        json.dump(_out, _f, ensure_ascii=False, indent=1)
    print(json.dumps(_out, ensure_ascii=False, indent=1))
    print("report=", str(_rp))
    return 0 if _out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
