#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.65 刀1：gate4 灰度自动爬坡状态机（默认关闭，零回归）。

背景：`M49345_FASTPATH_GRAY_PERCENT` 是纯手动旋钮，放量靠人肉改 config，
无自动升/降档、无审计留痕。

本工具（**只读数 + 写 `data/monitor/gray_state.json`，不直接改 config**）：
  * 升档：人工抽检质量达标（human 17/17 + reviewed_by 独立 + 真错率 <5%）
    → 1→10→50→100 升一档；
  * 回退：真错率 ≥5%，或连续 3 次判定失败 → 回退上一档，`reason=quality_regression`；
  * **不取 live 流量**（小林裁决：真实流量只记录）；
  * 开关 `M49365_D1_GRAY_RAMP=False` 时**完全不读不写**（零回归）。

用法：
    python -X utf8 tools/m49365_gray_ramp.py            # 评估并落盘
    python -X utf8 tools/m49365_gray_ramp.py --dry-run  # 只算不写
    python -X utf8 tools/m49365_gray_ramp.py --status   # 只看当前状态
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402

_STATE = os.path.join(_ROOT, "data", "monitor", "gray_state.json")
_QUALITY = os.path.join(_ROOT, "tmp", "m49357_replay_quality.json")
_SPLIT = os.path.join(_ROOT, "tmp", "m49357_replay_17_split.jsonl")
_TIERS = (1, 10, 50, 100)
_FAIL_LIMIT = 3


def _flag(name: str, default: bool = False) -> bool:
    try:
        import config as _c
        return bool(getattr(_c, name, default))
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49365_gray_ramp.flag", level="debug")
        return default


def _read_json(p: str):
    try:
        if not os.path.isfile(p):
            return None
        with open(p, encoding="utf-8", errors="replace") as _f:
            return json.load(_f)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49365_gray_ramp.read", level="debug")
        return None


def load_state() -> dict:
    _s = _read_json(_STATE) or {}
    if not isinstance(_s, dict) or "pct" not in _s:
        return {"pct": 0, "history": [], "fail_streak": 0}
    _s.setdefault("history", [])
    _s.setdefault("fail_streak", 0)
    return _s


def save_state(st: dict) -> None:
    os.makedirs(os.path.dirname(_STATE) or ".", exist_ok=True)
    _tmp = _STATE + ".tmp"
    with open(_tmp, "w", encoding="utf-8") as _f:
        json.dump(st, _f, ensure_ascii=False, indent=2)
    os.replace(_tmp, _STATE)


def quality() -> dict:
    """复用 gate4 口径：human 17/17 + reviewed_by 独立 + 真错率（分母=replay 全集）。"""
    _q = _read_json(_QUALITY) or {}
    _rows = []
    try:
        if os.path.isfile(_SPLIT):
            _rows = [json.loads(_l) for _l in open(_SPLIT, encoding="utf-8")
                     if _l.strip()]
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49365_gray_ramp.split", level="debug")
    _labels = ("合理拒答", "真错", "口径错", "待人工复核")
    _human = [x for x in _rows if str(x.get("human_label") or "").strip() in _labels]
    _revs = {str(x.get("reviewed_by") or "").strip() for x in _human}
    _bad = {r for r in _revs if r.lower() in ("", "ludeng", "路灯", "bot", "ai", "auto")}
    _total = int(_q.get("rows") or 0) or 150
    _err = sum(1 for x in _human if str(x.get("human_label")).strip() == "真错")
    return {"total": _total, "human": len(_human), "need": len(_rows),
            "reviewers": sorted(_revs), "bad_reviewer": bool(_bad),
            "true_err": _err,
            "error_rate": round(_err / _total, 4) if _total else None,
            "pass": bool(_rows and len(_human) >= len(_rows) and not _bad
                         and _total and (_err / _total) < 0.05)}


def _next_tier(pct: int) -> int:
    for _t in _TIERS:
        if _t > pct:
            return _t
    return _TIERS[-1]


def _prev_tier(pct: int) -> int:
    _lower = [_t for _t in _TIERS if _t < pct]
    return _lower[-1] if _lower else 0


def ramp(dry_run: bool = False) -> dict:
    if not _flag("M49365_D1_GRAY_RAMP", False):
        return {"enabled": False,
                "note": "M49365_D1_GRAY_RAMP=False：纯手动旋钮，不读不写 gray_state.json"}
    _st = load_state()
    _q = quality()
    _now = round(time.time(), 3)
    _pct = int(_st.get("pct") or 0)
    _from = _pct
    _reason = ""
    if _q["pass"]:
        _to = _next_tier(_pct)
        _reason = "quality_pass"
        _st["fail_streak"] = 0
    else:
        _st["fail_streak"] = int(_st.get("fail_streak") or 0) + 1
        if (_q["error_rate"] is not None and _q["error_rate"] >= 0.05) \
                or int(_st["fail_streak"]) >= _FAIL_LIMIT:
            _to = _prev_tier(_pct)
            _reason = "quality_regression"
        else:
            _to = _pct
            _reason = "hold_until_streak"
    if _to != _from:
        _st["pct"] = _to
        _st.setdefault("history", []).append({
            "ts": _now, "from_pct": _from, "to_pct": _to,
            "reason": _reason, "error_rate": _q["error_rate"]})
    _st["last_quality"] = _q
    _st["ts"] = _now
    if not dry_run:
        save_state(_st)
    return {"enabled": True, "from_pct": _from, "to_pct": _int(_to),
            "reason": _reason, "error_rate": _q["error_rate"],
            "fail_streak": int(_st.get("fail_streak") or 0),
            "quality": _q, "dry_run": bool(dry_run),
            "note": "只写 gray_state.json，不改 config；应用需人工把 pct 同步到 M49345_FASTPATH_GRAY_PERCENT"}


def _int(v) -> int:
    try:
        return int(v)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49365_gray_ramp._int", level="debug")
        return 0


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.65 刀1 gate4 灰度自动爬坡状态机")
    _ap.add_argument("--dry-run", action="store_true")
    _ap.add_argument("--status", action="store_true")
    _ns = _ap.parse_args()
    if _ns.status:
        print(json.dumps({"state": load_state(), "quality": quality()},
                         ensure_ascii=False, indent=2))
        return 0
    try:
        _r = ramp(_ns.dry_run)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49365_gray_ramp.main", level="warning")
        print(f"[m49365] 失败：{_e}")
        return 2
    print(json.dumps(_r, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
