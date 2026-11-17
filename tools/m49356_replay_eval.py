#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.56 刀3-1：离线 replay 质量基线（**只读 eval**，不写 `data/`）。

背景（烛微 E10）：灰度 pct=1 时线上 shadow 每天只有个位数样本，`gray>=10` 门槛
一周都凑不满。本工具用**既有 eval 样本**离线跑 fastpath，产出「质量基线」：
  * 五分类分布（substantive / none / code_path / code_path_expected / out_of_scope / graceful）
  * substantive_rate、error_like_rate（none+code_path 占比）
  * 耗时 p95
  * **明确标注「这是离线基线，不是线上暴露」**——灰度命中率仍只能看线上 shadow。

数据源优先级：
  1. ``data/monitor/eval_samples_49322.jsonl``（150 条原始 eval）
  2. ``data/monitor/eval_samples_49344_answered.jsonl``（重采后）

用法：
    python -X utf8 tools/m49356_replay_eval.py
    python -X utf8 tools/m49356_replay_eval.py --source <path> --limit 150
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402

_SOURCES = [
    os.path.join(_ROOT, "data", "monitor", "eval_samples_49322.jsonl"),
    os.path.join(_ROOT, "data", "monitor", "eval_samples_49344_answered.jsonl"),
]
_OUT_DIR = os.path.join(_ROOT, "tmp")


def _load(path: str, limit: int) -> list[dict]:
    _rows: list[dict] = []
    if not os.path.isfile(path):
        return _rows
    try:
        with open(path, encoding="utf-8", errors="replace") as _f:
            for _l in _f:
                _l = _l.strip()
                if not _l:
                    continue
                try:
                    _r = json.loads(_l)
                except Exception as _e:  # noqa: BLE001
                    silent_exc(_e, where="m49356_replay_eval.load", level="debug")
                    continue
                if isinstance(_r, dict) and str(_r.get("query") or "").strip():
                    _rows.append(_r)
                if limit and len(_rows) >= limit:
                    break
    except OSError as _e:  # noqa: BLE001
        silent_exc(_e, where="m49356_replay_eval.read", level="warning")
    return _rows


def _p95(vals: list) -> float | None:
    if not vals:
        return None
    _v = sorted(vals)
    return float(_v[min(len(_v) - 1, int(len(_v) * 0.95))])


def replay(source: str | None = None, limit: int = 150) -> dict:
    from nucleus.self_index.fastpath import self_query_fastpath_explain
    from tools.m49345_fourway import classify

    _src = source or next((p for p in _SOURCES if os.path.isfile(p)), "")
    if not _src or not os.path.isfile(_src):
        return {"error": "no_source", "tried": [os.path.relpath(p, _ROOT)
                                                for p in (_SOURCES + [source] if source else _SOURCES)]}
    _rows = _load(_src, limit)
    _classes: dict[str, int] = {}
    _lat: list[float] = []
    for _r in _rows:
        _q = str(_r.get("query") or "")
        try:
            _ex = self_query_fastpath_explain(_q) or {}
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="m49356_replay_eval.explain", level="debug")
            _ex = {}
        _ans = str(_ex.get("answer") or "")
        _cls = classify(_ans, _r.get("category"))
        _classes[_cls] = _classes.get(_cls, 0) + 1
        if isinstance(_ex.get("elapsed_ms"), (int, float)):
            _lat.append(float(_ex["elapsed_ms"]))
    _n = len(_rows) or 1
    _sub = _classes.get("substantive", 0)
    _err_like = _classes.get("none", 0) + _classes.get("code_path", 0)
    return {
        "source": os.path.relpath(_src, _ROOT),
        "rows": len(_rows),
        "classes": dict(sorted(_classes.items(), key=lambda kv: -kv[1])),
        "substantive_rate_pct": round(_sub / _n * 100, 2),
        "error_like_rate_pct": round(_err_like / _n * 100, 2),
        "latency_p95_ms": _p95(_lat),
        "latency_samples": len(_lat),
        "note": ("离线质量基线（用 eval 样本重放 fastpath），**不是线上暴露率**；"
                 "灰度命中率仍以 self_query_shadow.jsonl 的 local_gray 行为准"),
    }


# ══════════════════════════════════════════════════════════════════
# 493.57 刀1：error_like（none+code_path）逐条拆分 + 三分类 + 质量线重判
# ══════════════════════════════════════════════════════════════════

# ★493.58 刀1（烛微 E5-E8）：事件订阅语义（guard 假阴性的高风险区）
_SUBSCRIBE_HINT = re.compile(r"订阅|监听|谁听|事件|publish|emit")


def _split_label(row: dict, cls: str, guard_reason) -> tuple[str, str]:
    """四分类：合理拒答 / 真错 / 口径错 / 待人工复核（规则可解释，人工可覆盖）。

    ★493.58 刀1 修正 493.57 的两个方向性错误：
      1. **因果题**（`guard=causal_or_judgment_word`）被误判「真错」——guard 的本意就是
         跳过这类问法，fastpath 不答属设计行为，应算「口径错」；
      2. **事件订阅题**（`谁监听mouth`/`订阅了哪些事件`）被洗成「合理拒答」——这类题
         本是 self-index 该答的（`_has_organ_ref` 判不到模块名 → guard 假阴性），
         必须标「待人工复核」，**不得一刀切放行**。

    规则顺序：
      A. 答 code_path 但问的就是代码路径（08_/10_）→ 口径错；
      B. guard=causal_or_judgment_word → 口径错（guard 主动跳过，非 fastpath 答错）；
      C. guard=no_self_reference 且含订阅语义 → **待人工复核**（guard 假阴性）；
      D. guard=no_self_reference 其余 → 合理拒答；
      E. 其余 → 真错。
    """
    _cat = str(row.get("category") or "")
    _q = str(row.get("query") or "")
    if cls == "code_path" and _cat.startswith(("08_", "10_")):
        return "口径错", "问的就是代码路径，分类器把正确答判成 code_path"
    if guard_reason == "causal_or_judgment_word":
        return "口径错", "因果/判断词触发 guard 主动跳过，不算 fastpath 答错"
    if guard_reason == "no_self_reference":
        if _SUBSCRIBE_HINT.search(_q):
            return "待人工复核", "事件订阅语义被 no_self_reference 挡（guard 假阴性）"
        return "合理拒答", "无自我指涉，fastpath 本就不该答"
    if cls == "none":
        return "真错", "自我指涉问法但 fastpath 未给出答案"
    return "真错", "答了代码路径但不是问代码路径的类"


def split_17(source: str | None = None, limit: int = 150,
             out_dir: str | None = None) -> dict:
    """把 error_like（none+code_path）导出成可人工标注清单 + 质量线重判。

    质量线（任务书刀1）：`真错 / 总样本 < 5%` 才判「replay 质量通过」。
    """
    from nucleus.self_index.fastpath import _guard_reason, self_query_fastpath_explain
    from tools.m49345_fourway import classify

    _src = source or next((p for p in _SOURCES if os.path.isfile(p)), "")
    if not _src or not os.path.isfile(_src):
        return {"error": "no_source"}
    _rows = _load(_src, limit)
    _items: list[dict] = []
    for _r in _rows:
        _q = str(_r.get("query") or "")
        try:
            _ex = self_query_fastpath_explain(_q) or {}
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="m49357_split.explain", level="debug")
            _ex = {}
        _ans = str(_ex.get("answer") or "")
        _cls = classify(_ans, _r.get("category"))
        if _cls not in ("none", "code_path"):
            continue
        _guard = None
        try:
            _guard = _guard_reason(_q)
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="m49357_split.guard", level="debug")
        _label, _why = _split_label(_r, _cls, _guard)
        _items.append({
            "id": _r.get("id"), "query": _q, "category": _r.get("category"),
            "answer_class": _cls, "answer": _ans[:300],
            "guard_reason": _guard,
            "auto_label": _label, "auto_reason": _why,
            "human_label": "", "review_note": "",
            # ★493.58 刀2：复核者字段（人工填；路灯不代填，gate4 校验非实现者）
            "reviewed_by": "",
            "proc_gen": str(_r.get("proc_gen") or ""),
            "answer_source": str(_r.get("answer_source") or ""),
        })

    _n = len(_rows) or 1
    _cnt = {"合理拒答": 0, "真错": 0, "口径错": 0, "待人工复核": 0}
    for _x in _items:
        _cnt[_x["auto_label"]] = _cnt.get(_x["auto_label"], 0) + 1
    _true_err_rate = _cnt["真错"] / _n
    # ★493.58 刀1：auto 初判**不得作为最终结论**；human_label 覆盖 <17/17 时
    #   只报 auto 值，`human_verdict="pending"`，门禁不得据此放行。
    _human_n = sum(1 for _x in _items
                   if str(_x.get("human_label") or "").strip() in
                   ("合理拒答", "真错", "口径错", "待人工复核"))
    _ok = _true_err_rate < 0.05
    _out = out_dir or _OUT_DIR
    os.makedirs(_out, exist_ok=True)
    _split_p = os.path.join(_out, "m49357_replay_17_split.jsonl")
    with open(_split_p, "w", encoding="utf-8") as _f:
        for _x in _items:
            _f.write(json.dumps(_x, ensure_ascii=False) + "\n")
    return {
        "source": os.path.relpath(_src, _ROOT), "rows": len(_rows),
        "error_like_rows": len(_items), "split_counts": _cnt,
        "true_error_rate_pct": round(_true_err_rate * 100, 2),
        "quality_line_pct": 5.0, "passed": bool(_ok),
        # ★493.58 刀1：auto 是「初判」，human 覆盖 17/17 才算定论（门禁禁用 auto passed）
        "human_labeled": _human_n, "human_total": len(_items),
        "human_verdict": ("decided" if _items and _human_n >= len(_items)
                          else "pending"),
        "split_path": _split_p,
        "detail": (f"error_like {len(_items)} 条：合理拒答 {_cnt['合理拒答']} / "
                   f"真错 {_cnt['真错']} / 口径错 {_cnt['口径错']} / "
                   f"待人工复核 {_cnt['待人工复核']}；"
                   f"auto 真错率 {_true_err_rate:.2%}（<5% 才通过，**非最终结论**）；"
                   f"human 已标 {_human_n}/{len(_items)}"),
        "note": ("auto_label 为规则初判（493.58 已修因果题/订阅题），"
                 "human_label 留空供人工复核（路灯不代填）；gate4 只认 human"),
    }


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.56/493.57 离线 replay 质量基线 + 17 条拆分")
    _ap.add_argument("--source", default="", help="eval jsonl 路径（缺省自动选）")
    _ap.add_argument("--limit", type=int, default=150)
    _ap.add_argument("--split-17", action="store_true",
                     help="★493.57 刀1：导出 error_like 逐条清单 + 三分类 + 质量线重判")
    _ap.add_argument("--out-dir", default="")
    _ns = _ap.parse_args()
    try:
        if _ns.split_17:
            _sp = split_17(_ns.source or None, _ns.limit, _ns.out_dir or None)
            print(json.dumps(_sp, ensure_ascii=False, indent=2))
            if _sp.get("error"):
                return 1
            _qp = os.path.join(_ns.out_dir or _OUT_DIR, "m49357_replay_quality.json")
            with open(_qp, "w", encoding="utf-8") as _f:
                json.dump(_sp, _f, ensure_ascii=False, indent=2)
            print(f"\n[m49357] {'PASS' if _sp['passed'] else 'FAIL'}；清单 {_sp['split_path']}；判定 {_qp}")
            return 0
        _r = replay(_ns.source or None, _ns.limit)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49356_replay_eval.main", level="warning")
        print(f"[m49356] replay 失败：{_e}")
        return 2
    if _r.get("error"):
        print(json.dumps(_r, ensure_ascii=False, indent=2))
        return 1
    _out = _ns.out_dir or _OUT_DIR
    os.makedirs(_out, exist_ok=True)
    _p = os.path.join(_out, "m49356_replay_eval.json")
    with open(_p, "w", encoding="utf-8") as _f:
        json.dump(_r, _f, ensure_ascii=False, indent=2)
    print(json.dumps(_r, ensure_ascii=False, indent=2))
    print(f"\n[m49356] 报告 {_p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
