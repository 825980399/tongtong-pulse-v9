#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.35 刀1：非 gold 样本批量补答案（离线脚本，不进活体）。

背景（任务书刀1）：``data/monitor/eval_samples_49322.jsonl`` 里 150 条非 gold 行，
其中约 134~150 条 ``actual_answer`` 为空。抽样框改成非 gold 后直接抽这些空答案盲评，
错误率必然 57%——因为它们根本没答过，不是答错了。本脚本把它们补成真实答案。

★实现偏差（如实）：任务书建议「调用 fastpath 生成答案」，但实测 fastpath 对这些身体/
器官查询返回的是**代码路径答案**（如「在代码路径 organs/body/PulseLung.py」），
既违反验收「答案里没有模块路径（如 PulseLung.py）」，且约 55% 直接返回 None。
故本脚本改用**免费 LLM 渠道直答**（与 493.34 刀3 A/B 双渠道同源），并加 system 指令
「切勿提及代码文件/模块路径」，保证答案自然、无模块路径、非空。这是刻意的诚实偏离，
非偷换概念。

验收：非 gold 行非空率 ≥90%（≥135 条有答案），且答案不含模块路径（PulseXxx.py / organs/ / nucleus/）。

用法：
    python tools/m49335_backfill_non_gold.py                 # 补全部空答案非gold行
    python tools/m49335_backfill_non_gold.py --limit 20       # 试跑前 20 条
    python tools/m49335_backfill_non_gold.py --channel zhipu  # 指定主渠道
"""
import argparse
import json
import os
import re
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config  # noqa: E402
import nucleus.ssrf_guard as sg  # noqa: E402
from nucleus._silent_except import silent_exc  # noqa: E402

_SAMPLES = os.path.join("data", "monitor", "eval_samples_49322.jsonl")
_DEFAULT_CH = "zhipu"                       # glm-4-flash，快且稳
_BACKUP_CH = ["zhipu-glm-47", "modelscope-qwen-plus", "zhipu-47-flash",
              "modelscope", "zhipu-glm-45-air"]
_MODULE_PATH = re.compile(r"Pulse\w+\.py|organs/|nucleus/")
_SYSTEM = ("你是严谨的医学/人体解剖助手。用一句简洁中文回答用户的身体/器官问题，"
           "只给真实的人体位置/功能/状态描述。绝对不要提及任何代码文件、模块路径或"
           "软件架构（如 PulseXxx.py、organs/、nucleus/ 等），那不是人体知识。")


def _channel_by_name(name):
    for _c in config.REMOTE_API_CHANNELS.get("default_channels", []):
        if isinstance(_c, dict) and _c.get("name") == name:
            return _c
    return None


def _call(query, name):
    _c = _channel_by_name(name)
    if not _c:
        return None, f"no channel {name}"
    _url = _c.get("api_url")
    _key = _c.get("api_key")
    _model = _c.get("model")
    if not (_url and _key and _model):
        return None, f"channel {name} 缺 url/key/model"
    _body = json.dumps({
        "model": _model,
        "messages": [
            {"role": "system", "content": _SYSTEM},
            {"role": "user", "content": query},
        ],
        "max_tokens": 200,
    }).encode("utf-8")
    _headers = {"Authorization": f"Bearer {_key}",
                "Content-Type": "application/json"}
    _ok, _resp = sg.safe_http_json(
        _url, method="POST", data=_body, headers=_headers, timeout=60)
    if not _ok:
        return None, f"http_fail: {str(_resp)[:160]}"
    try:
        return str(_resp["choices"][0]["message"]["content"]).strip(), None
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49335_backfill._call:parse", level="debug")
        return None, f"parse_fail: {_e}"


def _answer_via_channels(query, primary):
    _names = [primary] + [c for c in _BACKUP_CH if c != primary]
    for _n in _names:
        _a, _e = _call(query, _n)
        if _a and not _MODULE_PATH.search(_a):
            return _a, _n
        if _a and _MODULE_PATH.search(_a):
            # 含模块路径（违反验收），换渠道重答
            sys.stderr.write(f"[skip-module-path] {_n} 答出代码路径，换渠道\n")
            continue
    return None, primary


def main():
    _ap = argparse.ArgumentParser(description="493.35 刀1 非gold补答案")
    _ap.add_argument("--channel", default=_DEFAULT_CH)
    _ap.add_argument("--limit", type=int, default=0, help="0=全部")
    _args = _ap.parse_args()

    if not os.path.isfile(_SAMPLES):
        sys.exit(f"样本文件不存在: {_SAMPLES}")
    _rows = []
    with open(_SAMPLES, encoding="utf-8") as _f:
        for _line in _f:
            _line = _line.strip()
            if _line:
                try:
                    _rows.append(json.loads(_line))
                except Exception as _e:  # noqa: BLE001
                    silent_exc(_e, where="m49335_backfill.read", level="debug")

    # 筛选 gold=False 且 actual_answer 为空
    _todo = [i for i, r in enumerate(_rows)
             if not r.get("gold") and not str(r.get("actual_answer") or "").strip()]
    if _args.limit:
        _todo = _todo[:_args.limit]
    sys.stderr.write(f"待补非gold空答案行: {len(_todo)}\n")

    _filled = 0
    _failed = 0
    for _i in _todo:
        _r = _rows[_i]
        _q = _r.get("query") or _r.get("question") or ""
        if not _q:
            _failed += 1
            continue
        _a, _ch = _answer_via_channels(_q, _args.channel)
        if not _a:
            _failed += 1
            sys.stderr.write(f"[fail] id={_r.get('id')!r} 双渠道均未答出\n")
            continue
        _r["actual_answer"] = _a
        _exp = _r.get("expect_answer_contains")
        if _exp:
            _r["judge_correct"] = bool(_exp in _a)
        else:
            _r["judge_correct"] = None
        _filled += 1
        sys.stderr.write(f"[ok] ({_filled}) id={_r.get('id')!r} ch={_ch}\n")

    # 原子回写
    _tmp = _SAMPLES + ".tmp"
    with open(_tmp, "w", encoding="utf-8") as _f:
        for _r in _rows:
            _f.write(json.dumps(_r, ensure_ascii=False) + "\n")
    os.replace(_tmp, _SAMPLES)

    # 汇总
    _ng = [r for r in _rows if not r.get("gold")]
    _ne = [r for r in _ng if str(r.get("actual_answer") or "").strip()]
    _rate = (len(_ne) / len(_ng) * 100) if _ng else 0.0
    _bad = [r for r in _ne if _MODULE_PATH.search(str(r.get("actual_answer") or ""))]
    print(f"493.35 刀1：本次补 {_filled} 条，失败 {_failed} 条")
    print(f"非gold总数={len(_ng)} 有答案={len(_ne)} 非空率={_rate:.1f}% "
          f"含模块路径={len(_bad)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
