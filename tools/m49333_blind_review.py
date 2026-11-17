#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""493.33 刀1：独立盲评工具（人工填对/错 → 回填 human_label）。

★为什么需要独立工具：493.31/493.32 的「人工复核」是假的 ——
``human_label`` 由 ``machine_labeled_correct`` 直接复制、``reviewed_by`` 是
脚本名 ``m49331_daily_review``、每天固定同 10 个 id。本批把「抽样」与「复核」
彻底分开：``m49331_daily_review.py`` 只抽样并留空；本工具由**独立身份**持有者
运行，盲评时**不显示**机器标签与期望答案，只打印 question + actual_answer。

用法：
    # 1) 打印盲评题面（不显示机器标签/期望答案）
    python tools/m49333_blind_review.py --date 20261114 --show
    # 2) 人工按序填 对/错，写回（reviewer 必须是独立来源，禁用工具名）
    python tools/m49333_blind_review.py --date 20261114 \
        --reviewer manual_20261114 --labels "对,错,对,对,对,对,对,对,对,对"
    # 3) 从 json 标签文件写回（id → true/false/partial）
    python tools/m49333_blind_review.py --date 20261114 \
        --reviewer manual_20261114 --labels-file tmp/labels.json
    # 4) 只读检查某日独立复核状态
    python tools/m49333_blind_review.py --date 20261114 --status

纪律：
- 绝不从 machine_labeled_correct 推断/回填人工标签；
- 标签必须覆盖该日全部行、取值仅 对/错/部分；缺一个就整批拒写（不半写）；
- ``--reviewer`` 必须显式给出且不含工具名/machine/auto/pending 等字样；
- 只改 human_label / reviewed / reviewed_by / review_state / reviewed_at /
  human_error_note，其余字段（尤其 machine_labeled_correct、actual_answer、
  rotation_index、review_date）原样保留；
- 原子写（tmp + os.replace），失败不破坏原文件。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from nucleus._silent_except import silent_exc

import tools.m49331_daily_review as dr

_LABEL_ALIASES = {
    "对": "true", "正确": "true", "true": "true", "y": "true", "yes": "true", "1": "true",
    "错": "false", "错误": "false", "false": "false", "n": "false", "no": "false",
    "0": "false", "部分": "partial", "partial": "partial",
}


def normalize_label(v) -> str | None:
    return _LABEL_ALIASES.get(str(v or "").strip().lower())


def validate_reviewer(reviewer: str) -> tuple[bool, str]:
    _r = str(reviewer or "").strip()
    if len(_r) < 4:
        return False, "reviewer 太短（需 ≥4 字符的独立身份）"
    if any(_t in _r.lower() for _t in dr.FORBIDDEN_REVIEWER_TOKENS):
        return False, f"reviewer 含工具名/自动字样，不是独立来源: {_r}"
    if _r == dr.REVIEW_PENDING:
        return False, "reviewer 不能是待复核占位符"
    return True, _r


def show_sheet(rows: list[dict]) -> str:
    """盲评题面：**刻意不显示**机器标签、期望答案、expected_* 字段。"""
    _lines = [f"盲评题面：共 {len(rows)} 条（只看问题与系统回答，判断回答是否正确）",
              "填答格式：按序 10 个标签，逗号分隔：对 / 错 / 部分", ""]
    for _i, _r in enumerate(rows, 1):
        _lines.append(f"[{_i:02d}] id={_r.get('id')}")
        _lines.append(f"    问：{_r.get('query')}")
        _lines.append(f"    答：{_r.get('actual_answer') or '(空)'}")
        _lines.append("")
    return "\n".join(_lines)


def apply_labels(rows: list[dict], labels: list[str], reviewer: str,
                 date_str: str) -> tuple[list[dict] | None, dict]:
    """校验并回填。返回 (新行列表 or None, 结果字典)。"""
    _ok, _msg = validate_reviewer(reviewer)
    if not _ok:
        return None, {"error": "invalid_reviewer", "note": _msg}
    if len(labels) != len(rows):
        return None, {"error": "label_count_mismatch",
                      "expected": len(rows), "got": len(labels)}
    _norm = [normalize_label(_l) for _l in labels]
    if any(_v is None for _v in _norm):
        return None, {"error": "invalid_label",
                      "bad_positions": [i + 1 for i, v in enumerate(_norm) if v is None]}
    _now = time.strftime("%Y-%m-%dT%H:%M:%S")
    _out = []
    for _r, _lab in zip(rows, _norm):
        _n = dict(_r)
        _n["human_label"] = _lab
        _n["reviewed"] = True
        _n["reviewed_by"] = _msg
        _n["review_state"] = "done"
        _n["reviewed_at"] = _now
        _n["review_source"] = "blind_review"
        _out.append(_n)
    # ★493.49 刀1（烛微漏洞①）：partial 按 0.5 错计入分子。
    #   旧实现 partial 只进分母、不进分子 ⇒ 全填「部分」时 human_error_rate=0%，
    #   三天全过，是无意识软造假漏洞。现：error=(false + 0.5*partial)/分母。
    _false_n = sum(1 for _r in _out if _r["human_label"] == "false")
    _partial_n = sum(1 for _r in _out if _r["human_label"] == "partial")
    _wrong = _false_n + 0.5 * _partial_n
    return _out, {
        "date": date_str, "reviewer": _msg, "rows": len(_out),
        "labels": {k: sum(1 for r in _out if r["human_label"] == k)
                   for k in dr.HUMAN_LABELS},
        "partial_count": _partial_n,
        "degrade_rate": round(_partial_n / len(_out), 4) if _out else None,
        "human_error_rate": round(_wrong / len(_out), 4) if _out else None,
        "independent_review": True,
        # 人机差异（仅作观察，不覆盖人工判定）
        "machine_human_disagreements": sum(
            1 for _r in _out
            if (_r["human_label"] == "true") != bool(_r.get("machine_labeled_correct"))),
    }


def write_back(path: str, rows: list[dict]) -> None:
    _tmp = path + ".tmp"
    with open(_tmp, "w", encoding="utf-8") as _f:
        for _r in rows:
            _f.write(json.dumps(_r, ensure_ascii=False) + "\n")
    os.replace(_tmp, path)


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.33 刀1 独立盲评工具")
    _ap.add_argument("--date", default="", help="YYYYMMDD，缺省当日")
    _ap.add_argument("--monitor", default="", help="复核目录（测试可注入 tmp）")
    _ap.add_argument("--reviewer", default="", help="独立复核人身份（必填，禁用工具名）")
    _ap.add_argument("--labels", default="", help="按序逗号分隔的 对/错/部分")
    _ap.add_argument("--labels-file", default="",
                     help="json 文件：id→标签 或 [标签...] 或 {labels:[...]}")
    _ap.add_argument("--show", action="store_true", help="只打印盲评题面")
    _ap.add_argument("--status", action="store_true", help="只看独立复核状态")
    _ns = _ap.parse_args()
    _date = _ns.date or time.strftime("%Y%m%d")
    _p = dr.review_path(_date, _ns.monitor or None)
    _rows = dr._load_review(_p)
    if not _rows:
        print(json.dumps({"error": "no_review_rows", "path": _p},
                         ensure_ascii=False, indent=2))
        return 1
    if _ns.show:
        print(show_sheet(_rows))
        return 0
    if _ns.status:
        _s = dr.summary(_ns.monitor or None, _date)
        _d = _s["days"].get(_date, {})
        print(json.dumps({"date": _date, "path": _p, **_d},
                         ensure_ascii=False, indent=2))
        return 0
    _labels: list[str] = []
    if _ns.labels:
        _labels = [x.strip() for x in _ns.labels.split(",") if x.strip()]
    elif _ns.labels_file:
        try:
            _raw = json.load(open(_ns.labels_file, encoding="utf-8"))
        except Exception as _e:
            silent_exc(_e, where="m49333_blind_review.labels_file", level="debug")
            print(json.dumps({"error": "labels_file_unreadable"},
                             ensure_ascii=False))
            return 1
        if isinstance(_raw, list):
            _labels = [str(x) for x in _raw]
        elif isinstance(_raw, dict) and isinstance(_raw.get("labels"), list):
            _labels = [str(x) for x in _raw["labels"]]
        elif isinstance(_raw, dict):
            _labels = [str(_raw.get(str(r.get("id")), "")) for r in _rows]
        else:
            print(json.dumps({"error": "labels_file_bad_shape"},
                             ensure_ascii=False))
            return 1
    else:
        print(json.dumps({"error": "labels_required",
                          "hint": "先 --show 看题面，再 --labels 或 --labels-file"},
                         ensure_ascii=False, indent=2))
        return 1
    _out, _res = apply_labels(_rows, _labels, _ns.reviewer, _date)
    if _out is None:
        print(json.dumps({"error": _res.get("error"), **_res},
                         ensure_ascii=False, indent=2))
        return 1
    try:
        write_back(_p, _out)
    except Exception as _e:
        silent_exc(_e, where="m49333_blind_review.write_back", level="warning")
        print(json.dumps({"error": "write_failed", "note": type(_e).__name__},
                         ensure_ascii=False))
        return 1
    _res["path"] = _p
    print(json.dumps(_res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
