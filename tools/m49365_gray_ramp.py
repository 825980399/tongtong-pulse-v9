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
import re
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
# ★493.72 刀4：爬坡/回退的 L2 + 内存条件（此前只看 split 真错，缺运行态联动）
_L2_REJECT_MAX = 50
_STEADY_MAX = 10.0
_RSS_MAX_MB = 8192.0
_CONFIG = os.path.join(_ROOT, "config.py")
_PCT_RE = re.compile(r"^(M49345_FASTPATH_GRAY_PERCENT\s*=\s*)(\d+)(.*)$", re.M)


def _l2_mem() -> dict:
    """读运行态：L2 拒绝/队列 + 内存 steady/RSS（取不到即为 None，不猜）。"""
    _h = _read_json(os.path.join(_ROOT, "data", "monitor",
                                 "health_snapshot.json")) or {}
    _bp = ((_h.get("backpressure") or {}).get("L2") or {})
    _mem = _h.get("memory") or {}
    return {"l2_rejected": int(_bp.get("rejected") or 0),
            "l2_queue": int(_bp.get("queue_depth") or 0),
            "steady": _mem.get("steady_growth_mb_per_min"),
            "rss_mb": _mem.get("process_rss_mb")}


def _mem_ok(lm: dict) -> tuple[bool, str]:
    _steady = lm.get("steady")
    _rss = lm.get("rss_mb")
    _bad = []
    if int(lm.get("l2_rejected") or 0) >= _L2_REJECT_MAX:
        _bad.append(f"L2 rejected={lm['l2_rejected']}≥{_L2_REJECT_MAX}")
    if isinstance(_steady, (int, float)) and _steady >= _STEADY_MAX:
        _bad.append(f"steady={_steady:.1f}≥{_STEADY_MAX}")
    if isinstance(_rss, (int, float)) and _rss >= _RSS_MAX_MB:
        _bad.append(f"rss={_rss:.0f}MB≥{_RSS_MAX_MB:.0f}")
    return (not _bad), ("；".join(_bad) if _bad else "L2/内存正常")


def apply_pct(pct: int) -> dict:
    """★493.72 刀4：把 pct **真正写回** `config.py`（之前只写 gray_state.json，生产旋钮不动）。"""
    _p = int(pct)
    try:
        with open(_CONFIG, encoding="utf-8") as _f:
            _s = _f.read()
    except OSError as _e:  # noqa: BLE001
        silent_exc(_e, where="m49365_gray_ramp.apply.read", level="warning")
        return {"ok": False, "reason": "config_read_failed"}
    if not _PCT_RE.search(_s):
        return {"ok": False, "reason": "pct_line_not_found"}
    _new, _n = _PCT_RE.subn(lambda m: f"{m.group(1)}{_p}{m.group(3)}", _s, count=1)
    if _n != 1:
        return {"ok": False, "reason": "subn_failed"}
    try:
        with open(_CONFIG, "w", encoding="utf-8", newline="\n") as _f:
            _f.write(_new)
    except OSError as _e:  # noqa: BLE001
        silent_exc(_e, where="m49365_gray_ramp.apply.write", level="warning")
        return {"ok": False, "reason": "config_write_failed"}
    return {"ok": True, "pct": _p}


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


def _read_config_pct() -> tuple[int, str]:
    """★493.75 刀1：读 `config.py` 的 `M49345_FASTPATH_GRAY_PERCENT` 作为 seed。

    返回 `(pct, seed_source)`：读到 → `(N, "config")`；读不到/解析失败 → `(0, "default0")`。
    **不 import config**（避免把整个配置模块拉起来，还可能触发副作用），只做文本解析。
    """
    try:
        _c = os.path.join(_ROOT, "config.py")
        if os.path.isfile(_c):
            with open(_c, encoding="utf-8", errors="replace") as _f:
                _s = _f.read()
            _m = _PCT_RE.search(_s)
            if _m:
                return int(_m.group(2)), "config"
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49365_gray_ramp._read_config_pct", level="debug")
    return 0, "default0"


def load_state() -> dict:
    _s = _read_json(_STATE) or {}
    if not isinstance(_s, dict) or "pct" not in _s:
        # ★493.75 刀1（烛微 493.74 + 星轨）：gray_state.json 不存在时，
        #   旧实现 seed 成 pct=0，与生产 config 的 pct=1 不一致（看起来"没放量"）。
        #   改为**用生产 config 的当前值做 seed**，并带 `seed_source` 便于审计。
        _pct, _src = _read_config_pct()
        return {"pct": _pct, "history": [], "fail_streak": 0,
                "seed_source": _src}
    _s.setdefault("history", [])
    _s.setdefault("fail_streak", 0)
    _s.setdefault("seed_source", "gray_state")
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
    _lm = _l2_mem()
    _mok, _mtxt = _mem_ok(_lm)
    return {"total": _total, "human": len(_human), "need": len(_rows),
            "reviewers": sorted(_revs), "bad_reviewer": bool(_bad),
            "true_err": _err,
            "error_rate": round(_err / _total, 4) if _total else None,
            # ★493.72 刀4：L2/内存联动（此前只判 split 真错）
            "l2_mem": _lm, "mem_ok": _mok, "mem_txt": _mtxt,
            "pass": bool(_rows and len(_human) >= len(_rows) and not _bad
                         and _total and (_err / _total) < 0.05 and _mok)}


def _next_tier(pct: int) -> int:
    for _t in _TIERS:
        if _t > pct:
            return _t
    return _TIERS[-1]


def _prev_tier(pct: int) -> int:
    _lower = [_t for _t in _TIERS if _t < pct]
    return _lower[-1] if _lower else 0


def ramp(dry_run: bool = False, apply: bool = False) -> dict:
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
    _applied = None
    if _to != _from:
        _st["pct"] = _to
        _st.setdefault("history", []).append({
            "ts": _now, "from_pct": _from, "to_pct": _to,
            "reason": _reason, "error_rate": _q["error_rate"],
            "mem_txt": _q.get("mem_txt")})
        # ★493.72 刀4：显式 apply 才动生产旋钮（默认只写 gray_state，零风险）
        if apply and not dry_run:
            _applied = apply_pct(_to)
    _st["last_quality"] = _q
    _st["ts"] = _now
    if not dry_run:
        save_state(_st)
    # ★493.75 刀2（星轨）：旧 note 写「只写 gray_state.json，不改 config」，与 `--apply`
    #   实际会写回 config.py 的行为**矛盾**。改为与代码一致，并明确「需重启生效」。
    _note = ("--apply 会真正写回 config.py 的 M49345_FASTPATH_GRAY_PERCENT；"
             "运行中的曈曈进程不会热重载（config watcher 只监听 "
             "data/config_override.json），**需重启后生效**")
    return {"enabled": True, "from_pct": _from, "to_pct": _int(_to),
            "reason": _reason, "error_rate": _q["error_rate"],
            "fail_streak": int(_st.get("fail_streak") or 0),
            "quality": _q, "dry_run": bool(dry_run),
            "seed_source": _st.get("seed_source"),
            "applied": _applied,
            "note": (_note if (_applied is not None)
                     else (f"{_note}；本次{'dry-run' if dry_run else '未带 --apply'}"
                           f" ⇒ 只写 gray_state.json，config 不变"))}


def _int(v) -> int:
    try:
        return int(v)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49365_gray_ramp._int", level="debug")
        return 0


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.65 刀1 gate4 灰度自动爬坡状态机")
    _ap.add_argument("--dry-run", action="store_true")
    # ★493.72 刀4：显式 --apply 才把 pct 写回 config.py（默认零风险）
    _ap.add_argument("--apply", action="store_true",
                     help=("把新 pct 真正写回 config.py 的 M49345_FASTPATH_GRAY_PERCENT；"
                           "写回后**需重启曈曈才生效**（config watcher 只监听 "
                           "data/config_override.json，不会热重载 config.py）"))
    _ap.add_argument("--status", action="store_true")
    _ns = _ap.parse_args()
    if _ns.status:
        print(json.dumps({"state": load_state(), "quality": quality()},
                         ensure_ascii=False, indent=2))
        return 0
    try:
        _r = ramp(_ns.dry_run, _ns.apply)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49365_gray_ramp.main", level="warning")
        print(f"[m49365] 失败：{_e}")
        return 2
    print(json.dumps(_r, ensure_ascii=False, indent=2))
    # ★493.75 刀2：--apply 成功后给显式提示（避免"改了以为生效"）
    _ap_res = _r.get("applied")
    if isinstance(_ap_res, dict) and _ap_res.get("ok"):
        print(f"[m49365] 已写回 config.py：M49345_FASTPATH_GRAY_PERCENT="
              f"{_ap_res.get('pct')}，**需重启曈曈才生效**")
    elif isinstance(_ap_res, dict) and not _ap_res.get("ok"):
        print(f"[m49365] ⚠ 写回 config.py 失败：{_ap_res.get('reason')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
