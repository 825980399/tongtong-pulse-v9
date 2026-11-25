#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★493.109 刀2（烛微 #5）：**事件账导出**（只读工具，零写 info_field）。

## 用法

```
python tools/m493109_export_event_ledger.py [--out data/reports/event_ledger_493109.json] [--csv]
```

## 三段输出

1. **事件类型发射账**：`event_type / emitted_total / narrow_subscribers /
   universal_only / zero / source`；
2. **幽灵监听者**：原样转出 `cond_id / organ / event_types / universal_only`；
3. **死事件**：原样转出 `event_type / published / unmatched / universal_only`。

## 数据源（全部现算，不写死任何数字）

- `data/monitor/infofield_dead_events.json`（dead_events / ghost_listeners / total_*）；
- `data/monitor/event_ledger_YYYYMMDD.jsonl`（**最后一行**的 `ledger[ev].emitted`，最新累计）；
- `data/self_index/self_index.json` 的 `events`（订阅表，算 `narrow_subscribers`）。

`emitted_total` 优先取活体 `PulseCore.get_stats()["event_emitted"]`（同进程），
否则取账本最后窗口，`source` 字段**如实标注**（离线/在线可分）。

红线：只读；不改 `infofield_dead_events.json`；无数据源 ⇒ `None`/`undefined`，**不编 0**。
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from nucleus._silent_except import silent_exc  # noqa: E402

SCHEMA = "event_ledger_493109.v1"

#: 「万能器官」——订阅 `event_types=["*"]` 的全局兜底器官（不算"窄订阅"）
UNIVERSAL_ORGANS = {"血管", "PulseBloodVessel", "血液"}


def _p(rel: str) -> str:
    return str(_ROOT / rel)


def _load_json(path: str):
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as _f:
            return json.load(_f)
    except (OSError, ValueError) as _e:  # noqa: BLE001
        silent_exc(_e, where="m493109_export_event_ledger:_load_json", level="warning")
        return None


def _last_ledger_window(path: str) -> tuple[dict, float | None]:
    """读 jsonl **最后一行**（最近 60s 窗口）的 `ledger` 字典。

    为什么取最后一行而不是求和：账本每行是**累计快照**（`emitted` 单调增），
    求和会把同一份历史重复累加。
    """
    if not os.path.isfile(path):
        return {}, None
    try:
        with open(path, "rb") as _f:
            _f.seek(0, 2)
            _size = _f.tell()
            _back = min(_size, 1 << 20)
            _f.seek(_size - _back)
            _chunk = _f.read().decode("utf-8", errors="replace")
        _lines = [x for x in _chunk.splitlines() if x.strip()]
        for _line in reversed(_lines):
            try:
                _row = json.loads(_line)
            except ValueError as _e_line:  # noqa: BLE001
                silent_exc(_e_line,
                           where="m493109_export_event_ledger:_last_ledger_window:line",
                           level="debug")
                continue  # 截断的首行/坏行：跳过
            _led = _row.get("ledger")
            if isinstance(_led, dict):
                return _led, _row.get("ts")
    except OSError as _e:  # noqa: BLE001
        silent_exc(_e, where="m493109_export_event_ledger:_last_ledger_window",
                   level="warning")
    return {}, None


def _collect_emitted(ledger: dict, ts) -> tuple[dict, str]:
    """返回 `({event_type: 次数}, source)`；优先活体 `pulse_core`，其次账本最后窗口。"""
    try:
        from nucleus.field.InfoField import get_info_field
        _if = get_info_field()
        _pc = getattr(_if, "pulse_core", None) if _if is not None else None
        if _pc is not None:
            _m = dict((_pc.get_stats() or {}).get("event_emitted") or {})
            if _m:
                return _m, "pulse_core.get_stats()"
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m493109_export_event_ledger:_collect_emitted:live",
                   level="debug")
    _m: dict = {}
    for _et, _row in (ledger or {}).items():
        if isinstance(_row, dict) and isinstance(_row.get("emitted"), (int, float)):
            _m[str(_et)] = int(_row["emitted"])
    if ledger:
        return _m, "event_ledger_last_window@%s" % (ts,)
    return {}, "unavailable"


def _collect_subscribers(self_index) -> dict:
    """`{event_type: [organ,...]}`（来自 `self_index.json` 的 `events` 段）。"""
    _out: dict = {}
    _ev = (self_index or {}).get("events") if isinstance(self_index, dict) else {}
    if not isinstance(_ev, dict):
        return _out
    for _et, _subs in _ev.items():
        _orgs = []
        for _s in (_subs or ()):
            if isinstance(_s, dict):
                _o = str(_s.get("organ") or "").strip()
                if _o:
                    _orgs.append(_o)
        _out[str(_et)] = _orgs
    return _out


def build(out_path: str | None = None) -> dict:
    _dead_path = _p("data/monitor/infofield_dead_events.json")
    _si_path = _p("data/self_index/self_index.json")
    _today = time.strftime("%Y%m%d")
    _ledger_path = _p("data/monitor/event_ledger_%s.jsonl" % _today)

    _dead = _load_json(_dead_path) or {}
    _si = _load_json(_si_path) or {}
    _ledger, _ledger_ts = _last_ledger_window(_ledger_path)
    _emitted, _emit_src = _collect_emitted(_ledger, _ledger_ts)
    _subs = _collect_subscribers(_si)

    _dead_events = [_d for _d in (_dead.get("dead_events") or []) if isinstance(_d, dict)]
    _ghosts = [_g for _g in (_dead.get("ghost_listeners") or []) if isinstance(_g, dict)]

    _evs: set = set()
    for _d in _dead_events:
        if _d.get("event_type"):
            _evs.add(str(_d["event_type"]))
    for _g in _ghosts:
        for _et in (_g.get("event_types") or []):
            _evs.add(str(_et))
    _evs |= set(_emitted.keys())
    _evs |= set(_subs.keys())

    _rows = []
    for _et in sorted(_evs):
        _em = _emitted.get(_et)
        _sub = _subs.get(_et) or []
        _narrow = [o for o in _sub if o not in UNIVERSAL_ORGANS]
        _universal_only = bool(_sub) and not _narrow
        for _d in _dead_events:
            if str(_d.get("event_type")) == _et and _d.get("universal_only") is True:
                _universal_only = True
        _rows.append({
            "event_type": _et,
            "emitted_total": _em,
            "narrow_subscribers": (len(_narrow) if _sub else None),
            "universal_only": bool(_universal_only),
            "zero": (True if _em == 0 else (False if isinstance(_em, int) else None)),
            "source": (_emit_src if _em is not None else "unavailable"),
        })

    _sa_key = "snapshot.auto_save"
    if _sa_key in _emitted:
        _sa = {"status": "counted", "emitted_total": _emitted[_sa_key],
               "source": _emit_src}
    elif _sa_key in _ledger:
        _sa = {"status": "counted",
               "emitted_total": int((_ledger[_sa_key] or {}).get("emitted") or 0),
               "source": _emit_src}
    else:
        _sa = {"status": "undefined", "reason": "未在任何数据源出现"}

    _doc = {
        "schema": SCHEMA,
        "generated_at": time.time(),
        "source": {
            "dead_events_file": _dead_path,
            "ledger_file": _ledger_path,
            "ledger_window_ts": _ledger_ts,
            "subscribers_file": _si_path,
            "emitted_source": _emit_src,
            "mode": ("live" if _emit_src.startswith("pulse_core") else "offline"),
        },
        "summary": {
            "event_types": len(_rows),
            "emitted_known": sum(1 for _r in _rows if _r["emitted_total"] is not None),
            "emitted_zero": sum(1 for _r in _rows if _r["zero"] is True),
            "narrow_subscribers_known": sum(
                1 for _r in _rows if _r["narrow_subscribers"] is not None),
            "ghost_listeners": len(_ghosts),
            "dead_events": len(_dead_events),
            "dead_events_total_conditions": _dead.get("total_conditions"),
            "dead_events_total_event_types": _dead.get("total_event_types"),
        },
        "events": _rows,
        "ghost_listeners": _ghosts,
        "dead_events": _dead_events,
        "snapshot.auto_save": _sa,
    }
    if out_path:
        _dir = os.path.dirname(os.path.abspath(out_path))
        if _dir:
            os.makedirs(_dir, exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as _f:
            json.dump(_doc, _f, ensure_ascii=False, indent=1)
    return _doc


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.109 刀2：事件账导出（只读）")
    _ap.add_argument("--out", default=os.path.join(
        "data", "reports", "event_ledger_493109.json"), help="输出 JSON 路径")
    _ap.add_argument("--csv", action="store_true", help="同时输出 events 段的 CSV")
    _args = _ap.parse_args()

    _doc = build(_args.out)
    if _args.csv:
        _csv = os.path.splitext(_args.out)[0] + ".csv"
        with open(_csv, "w", encoding="utf-8", newline="") as _f:
            _w = csv.DictWriter(
                _f, fieldnames=["event_type", "emitted_total",
                                "narrow_subscribers", "universal_only",
                                "zero", "source"])
            _w.writeheader()
            _w.writerows(_doc["events"])
        print("[csv]", _csv)
    print(json.dumps({k: _doc[k] for k in
                      ("schema", "generated_at", "source", "summary",
                       "snapshot.auto_save")},
                     ensure_ascii=False, indent=1))
    print("[out]", os.path.abspath(_args.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
