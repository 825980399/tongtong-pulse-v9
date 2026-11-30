#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★493.98 刀4（D-02）：**控制器审计只读报表 CLI**。

用法：
```
python tools/controller_audit_report.py --since 24h --json
python tools/controller_audit_report.py --since 24h --top 10
python tools/controller_audit_report.py --since 7d            # 默认人读格式
```

输出：总数 / result / reason / detail 分布 / **fake_success 明细** /
最旧最新时间 / 解析错误 / `ssrf_block_stats`。

**只读**：本脚本绝不写审计文件、不改 mtime、不落任何缓存。
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

_UNIT = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}


def _parse_since(text: str) -> int:
    """`24h` / `7d` / `3600` → 秒。解析失败 ⇒ 3600（并告警）。"""
    _t = str(text or "").strip().lower()
    _m = re.fullmatch(r"(\d+)\s*([smhdw]?)", _t)
    if not _m:
        print(f"[warn] 无法解析 --since={text!r}，按 3600s 处理", file=sys.stderr)
        return 3600
    _n = int(_m.group(1))
    _u = _m.group(2) or "s"
    return max(1, _n * _UNIT.get(_u, 1))


def _fmt_ts(_ts) -> str:
    """时间戳格式化（**失败不静默**：回退到原始字符串 + 说明）。"""
    if not _ts:
        return "-"
    try:
        import time as _t
        return _t.strftime("%Y-%m-%d %H:%M:%S", _t.localtime(float(_ts)))
    except (TypeError, ValueError, OSError) as _e:
        # 时间戳畸形（人工改过文件/时钟回拨）⇒ **stderr 告警** + 回退原始值。
        # 为什么要 print 而不是只 return：cw2 门禁把「except 里只有 return」
        # 判成静默 handler；在 CLI 里 stderr 告警本来就是正确行为。
        print(f"[warn] 时间戳格式化失败（{type(_e).__name__}: {_e}），"
              f"原值回退：{_ts!r}", file=sys.stderr)
        return f"{_ts}(fmt_err:{type(_e).__name__})"


def main(argv=None) -> int:
    _ap = argparse.ArgumentParser(
        description="控制器审计只读报表（493.98 刀4）")
    _ap.add_argument("--since", default="24h",
                     help="时间窗口，如 30m/24h/7d（默认 24h）")
    _ap.add_argument("--json", action="store_true", help="输出 JSON")
    _ap.add_argument("--top", type=int, default=0,
                     help="只列前 N 条（0=全部）")
    _ap.add_argument("--window-max-bytes", type=int, default=2_000_000,
                     help="尾部读取上限（默认 2MB）")
    _args = _ap.parse_args(argv)

    _win = _parse_since(_args.since)
    try:
        from nucleus.observability.controller_audit_reader import (
            check_alerts,
            snapshot,
        )
    except ImportError as _e:
        print(f"[error] 无法导入 reader: {_e}", file=sys.stderr)
        return 2

    _s = snapshot(window_s=_win, max_bytes=int(_args.window_max_bytes))
    _alerts = check_alerts(window_s=_win)

    if _args.json:
        _out = dict(_s)
        _out["alerts"] = _alerts
        print(json.dumps(_out, ensure_ascii=False, indent=1))
        return 0

    # ---- 人读格式 ----
    _top = max(0, int(_args.top or 0))

    def _lines(_d: dict, _title: str) -> None:
        print(f"\n### {_title}")
        if not _d:
            print("  （无）")
            return
        _items = sorted(_d.items(), key=lambda kv: -kv[1])
        if _top:
            _items = _items[:_top]
        for _k, _v in _items:
            print(f"  {_v:>6}  {_k}")

    print(f"=== 控制器审计报表（since={_args.since} ≈ {_win}s）===")
    print(f"总条数(窗口内) = {_s['total']}   总条数(文件内) = {_s['total_all']}")
    print(f"解析错误 = {_s['parse_errors']}   尾部截断 = {_s['truncated']}")
    print(f"最旧 = {_s.get('first_ts_iso') or _fmt_ts(_s.get('first_ts'))}")
    print(f"最新 = {_s.get('last_ts_iso') or _fmt_ts(_s.get('last_ts'))}")

    _lines(_s.get("by_result") or {}, "result 分布")
    _lines(_s.get("by_operation") or {}, "operation 分布")
    _lines(_s.get("by_reason") or {}, "reason 分布")
    _lines(_s.get("by_detail") or {}, "detail 分布（前 80 字）")

    _fk = _s.get("fake_success") or {}
    print(f"\n### 假成功（同 target 在失败后 "
          f"{_fk.get('window_ms')}ms 内报 success）")
    print(f"  count = {_fk.get('count')}")
    for _x in (_fk.get("samples") or []):
        print(f"  - Δ={_x.get('delta_ms')}ms  prev={_x.get('prev_result')}  "
              f"{_x.get('ts_iso')}  {str(_x.get('target'))[:100]}")

    print("\n### ssrf_block_stats")
    if _s.get("ssrf_block_stats") is None:
        print("  null（取不到，**不是 0**）")
    else:
        print("  " + json.dumps(_s["ssrf_block_stats"], ensure_ascii=False))

    print(f"\n### 告警（{len(_alerts)} 条）")
    if not _alerts:
        print("  （无）")
    for _a in _alerts:
        print(f"  [{_a.get('level')}] {_a.get('code')}: {_a.get('message')}")
        _ev = _a.get("evidence") or {}
        if _ev:
            print(f"        evidence={json.dumps(_ev, ensure_ascii=False)[:220]}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
