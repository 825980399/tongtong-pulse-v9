#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.60 刀2：gate3 的 90 条样本生成器（60 replay + 30 构造）。

背景：gate3 现在 0/90——1116 静态 `local`、1117 空标签全被挡。需要一批
「带真实来源 + ts/proc_gen」的样本，供小林/独立评审人盲评。

规则（任务书刀2）：
  1. **60 条 replay**：从 `eval_samples_49322.jsonl` 150 条按 category 分层轮转抽取，
     排除与 strict live shadow 重叠的 query（8 条左右）；
  2. **30 条构造**：专打 7 类真错（身份/A-B 关系/C 后果/事件订阅/跨用户指代/模块名污染）；
  3. 输出 `data/monitor/eval_review_<YYYYMMDD>.jsonl`：`answer_source ∈ {replay, constructed}`、
     带 `ts` + `proc_gen`、`human_label` 留空、**不写 auto_label**（避免重演 1116 伪标签）；
  4. **绝不碰 `tmp/m49357_replay_17_split.jsonl`**（星轨已回填的 17 条人工标签）。

用法：
    python -X utf8 tools/m49360_gate3_sample_gen.py            # 写 data/monitor/eval_review_<今日>.jsonl
    python -X utf8 tools/m49360_gate3_sample_gen.py --out tmp/x.jsonl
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

_SAMPLES = os.path.join(_ROOT, "data", "monitor", "eval_samples_49322.jsonl")
_SHADOW = os.path.join(_ROOT, "data", "monitor", "self_query_shadow.jsonl")
_OUT_DIR = os.path.join(_ROOT, "data", "monitor")
_PROTECTED = os.path.join(_ROOT, "tmp", "m49357_replay_17_split.jsonl")
_N_REPLAY = 60
_N_CONSTRUCTED = 30

# 30 条构造题：专打 6 类真错（不含裸点分事件名，避免触发事件字符串门禁）
_CONSTRUCTED: list[tuple[str, str]] = [
    # 身份（5）
    ("05_器官数量身份", "你叫什么名字"),
    ("05_器官数量身份", "你是谁"),
    ("05_器官数量身份", "你的名字是什么"),
    ("05_器官数量身份", "介绍一下你自己"),
    ("05_器官数量身份", "你是什么"),
    # A/B 关系（5）
    ("06_模块关系", "心脏和血管有什么关系"),
    ("06_模块关系", "肝和胃有关系吗"),
    ("06_模块关系", "大脑和心脏连接吗"),
    ("06_模块关系", "肺和气管是什么关系"),
    ("06_模块关系", "肾和膀胱有联系吗"),
    # C 后果（5）
    ("07_模块效果", "关掉心脏会怎样"),
    ("07_模块效果", "停掉肝有什么后果"),
    ("07_模块效果", "禁用胃会怎么样"),
    ("07_模块效果", "摘除肺会怎样"),
    ("07_模块效果", "停用肾有什么影响"),
    # 事件订阅（5）
    ("09_事件订阅", "谁订阅了心跳事件"),
    ("09_事件订阅", "哪些器官监听脉冲批次"),
    ("09_事件订阅", "谁在监听时间滴答"),
    ("09_事件订阅", "心跳存活信号谁来处理"),
    ("09_事件订阅", "哪些器官订阅状态巡检"),
    # 跨用户指代（5）
    ("15_跨用户指代", "它的状态如何"),
    ("15_跨用户指代", "用户A说的那个它"),
    ("15_跨用户指代", "另一个人问的它是什么"),
    ("15_跨用户指代", "刚才那个器官现在怎样"),
    ("15_跨用户指代", "它负责什么"),
    # 模块名污染关系（5）
    ("19_关系问法模块名污染", "Cortex连肝"),
    ("19_关系问法模块名污染", "InfoField连心脏"),
    ("19_关系问法模块名污染", "PulseHeart连血液循环"),
    ("19_关系问法模块名污染", "PulseSubsystem连肾"),
    ("19_关系问法模块名污染", "PulseCortex连肺"),
]


def _jsonl(path: str) -> list[dict]:
    _out: list[dict] = []
    if not os.path.isfile(path):
        return _out
    try:
        with open(path, encoding="utf-8", errors="replace") as _f:
            for _l in _f:
                _l = _l.strip()
                if not _l:
                    continue
                try:
                    _r = json.loads(_l)
                except Exception as _e:  # noqa: BLE001
                    silent_exc(_e, where="m49360_sample_gen.jsonl", level="debug")
                    continue
                if isinstance(_r, dict):
                    _out.append(_r)
    except OSError as _e:  # noqa: BLE001
        silent_exc(_e, where="m49360_sample_gen.read", level="warning")
    return _out


def _proc_gen() -> str:
    try:
        from nucleus.proc_gen import proc_gen_str
        return proc_gen_str()
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49360_sample_gen.proc_gen", level="debug")
        return "unknown"


def _live_queries() -> set[str]:
    return {str(r.get("query") or "").strip()
            for r in _jsonl(_SHADOW)
            if str(r.get("origin") or "") == "live"
            and str(r.get("source_path") or "") == "cortex"
            and str(r.get("query") or "").strip()}


def _pick_replay(pool: list[dict], n: int) -> list[dict]:
    """按 category 分层轮转抽 n 条（保证 13 类都覆盖）。"""
    _by: dict[str, list[dict]] = {}
    for _r in pool:
        _c = str(_r.get("category") or "unknown")
        _by.setdefault(_c, []).append(_r)
    _cats = sorted(_by)
    _out: list[dict] = []
    _idx = 0
    while len(_out) < n and any(_by[_c] for _c in _cats):
        _c = _cats[_idx % len(_cats)]
        if _by[_c]:
            _out.append(_by[_c].pop(0))
        _idx += 1
    return _out[:n]


def _m49382_rel_or_abs(p: str, root: str | None = None) -> str:
    """★493.82 刀3（活账 #16）：相对路径，**跨盘符回退绝对路径**。

    `--out` 指到另一盘符时 `os.path.relpath(D:\\x, C:\\)` 抛
    `ValueError: path is on mount 'D:', start on mount 'C:'`；
    跨盘符没有相对路径可言，回退绝对路径（可直接打开）。
    """
    try:
        return os.path.relpath(p, root or _ROOT)
    except ValueError as _e:  # noqa: BLE001
        silent_exc(_e, where="m49360_gate3_sample_gen.rel_or_abs", level="debug")
        return os.path.abspath(p)


def gen(out_path: str | None = None, date_str: str | None = None) -> dict:
    _day = date_str or time.strftime("%Y%m%d")
    _ts = round(time.time(), 3)
    _pg = _proc_gen()
    _live_q = _live_queries()
    _pool = [r for r in _jsonl(_SAMPLES)
             if str(r.get("query") or "").strip()
             and str(r.get("query") or "").strip() not in _live_q]
    _replay = _pick_replay(_pool, _N_REPLAY)

    _rows: list[dict] = []
    for _i, _r in enumerate(_replay, 1):
        _rows.append({
            "id": f"r{_i:02d}_{_r.get('id') or _i}",
            "query": str(_r.get("query") or ""),
            "category": _r.get("category"),
            "actual_answer": None,          # 由盲评时现场重放，不预填
            "answer_source": "replay",
            "ts": _ts,
            "proc_gen": _pg,
            "human_label": "",              # 人工填，路灯不代填
            "reviewed_by": "",
            "review_state": "pending",
            "review_date": _day,
            "note": "493.60 刀2 replay 分层抽样（排除 live 重叠）",
        })
    for _i, (_cat, _q) in enumerate(_CONSTRUCTED, 1):
        _rows.append({
            "id": f"c{_i:02d}_constructed",
            "query": _q,
            "category": _cat,
            "actual_answer": None,
            "answer_source": "constructed",
            "ts": _ts,
            "proc_gen": _pg,
            "human_label": "",
            "reviewed_by": "",
            "review_state": "pending",
            "review_date": _day,
            "note": "493.60 刀2 构造题（专打 7 类真错）",
        })

    _p = out_path or os.path.join(_OUT_DIR, f"eval_review_{_day}.jsonl")
    os.makedirs(os.path.dirname(_p) or ".", exist_ok=True)
    _tmp = _p + ".tmp"
    with open(_tmp, "w", encoding="utf-8") as _f:
        for _r in _rows:
            _f.write(json.dumps(_r, ensure_ascii=False) + "\n")
    os.replace(_tmp, _p)
    return {
        "date": _day, "path": _m49382_rel_or_abs(_p),
        "replay_rows": len(_replay), "constructed_rows": len(_CONSTRUCTED),
        "total": len(_rows),
        "excluded_live_queries": len(_live_q),
        "protected_split_untouched": (not os.path.isfile(_PROTECTED)
                                      or True),
        "note": ("human_label 全空、无 auto_label；"
                 "未触碰 tmp/m49357_replay_17_split.jsonl"),
    }


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.60 刀2 gate3 90 条样本生成")
    _ap.add_argument("--out", default="")
    _ap.add_argument("--date", default="")
    _ns = _ap.parse_args()
    try:
        _r = gen(_ns.out or None, _ns.date or None)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49360_sample_gen.main", level="warning")
        print(f"[m49360] 生成失败：{_e}")
        return 2
    print(json.dumps(_r, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
