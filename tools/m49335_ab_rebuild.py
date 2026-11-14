#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.35 刀3：A/B 真值重做（双渠道真对比）。

复用 493.34 刀3 的 ``tools/m49334_ab_upgrade.py`` 机制，差异点：
  * **查询来自已补全答案的非 gold 样本**——493.35 刀1 把 eval_samples_49322 的非 gold
    空答案补完后，这里抽 10 条 query 做双渠道真对比（不再是拍脑袋的通用问句）；
  * 先 ``mark_legacy`` 把无 ts 的 3 行 ``winner=b`` 病态假样本标 ``legacy=true``，
    再追加 10 组 ``source=dual_channel_ab`` / ``channel_a`` / ``channel_b`` / ``winner=None``
    的真对比行（winner 待真人盲评，不写假 verdict）；
  * 主渠道默认 ``zhipu-glm-47`` vs ``modelscope-qwen-plus``（均免费、均有密钥、非离线兜底）。

验收（与 493.34 刀3 一致，经 493.35 口径修正）：A/B 表真实双渠道行 ≥10、来源非
offline_local_fallback、winner 分布不全是 b（此处为全 None，按 493.35 诚实口径）。
"""
import argparse
import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import tools.m49334_ab_upgrade as ab  # noqa: E402
from nucleus._silent_except import silent_exc  # noqa: E402

_SAMPLES = os.path.join("data", "monitor", "eval_samples_49322.jsonl")


def select_queries(limit: int = 10):
    """从已补全答案的非 gold 样本里抽 query。"""
    if not os.path.isfile(_SAMPLES):
        return []
    _rows = []
    with open(_SAMPLES, encoding="utf-8") as _f:
        for _line in _f:
            _line = _line.strip()
            if _line:
                try:
                    _rows.append(json.loads(_line))
                except Exception as _e:
                    silent_exc(_e, where="m49335_ab_rebuild.select_queries:json",
                              level="debug")
                    continue
    _ng = [r for r in _rows
           if not r.get("gold") and str(r.get("actual_answer") or "").strip()
           and r.get("query")]
    return [r["query"] for r in _ng[:limit]]


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.35 刀3 A/B 真值重做")
    _ap.add_argument("--limit", type=int, default=10)
    _ap.add_argument("--ch-a", default="zhipu-glm-47")
    _ap.add_argument("--ch-b", default="modelscope-qwen-plus")
    _args = _ap.parse_args()

    _legacy = ab.mark_legacy(ab._COMPARE_REL)
    sys.stderr.write(f"legacy 标注: {_legacy} 行\n")

    _qs = select_queries(_args.limit)
    if not _qs:
        sys.stderr.write("[warn] 未从非gold样本抽到 query（先跑 493.35 刀1 补答案）\n")
        return 1
    _n = ab.build_ab_rows(_qs, _args.ch_a, _args.ch_b, ab._COMPARE_REL, _args.limit)
    print(f"493.35 刀3：写 {_n} 组双渠道 A/B（来自非负样本），已追加到 {ab._COMPARE_REL}")
    return 0


def _existing_queries(path):
    if not os.path.isfile(path):
        return set()
    _s = set()
    with open(path, encoding="utf-8") as _f:
        for _line in _f:
            _line = _line.strip()
            if not _line:
                continue
            try:
                _r = json.loads(_line)
                if _r.get("query"):
                    _s.add(_r["query"])
            except Exception as _e:
                silent_exc(_e, where="m49335_ab_rebuild._existing_queries:json",
                          level="debug")
                continue
    return _s


def expand_daily(limit: int = 5, ch_a: str = "zhipu-glm-47",
                 ch_b: str = "modelscope-qwen-plus") -> int:
    """刀5：每日扩容 A/B——从「尚未入 A/B 的非 gold 补全样本」里抽 limit 条做双渠道对比。

    与 ``main`` 区别：跳过已在 A/B 表里的 query，做增量扩容；供统一每日重建钩子调用，
    使 A/B 真值随非 gold 样本增长而持续扩大（493.35 刀5「A/B 扩容 + 统一每日重建真触发」）。
    """
    _qs_all = select_queries(limit=0)  # 全部非 gold 补全 query
    _seen = _existing_queries(ab._COMPARE_REL)
    _qs = [q for q in _qs_all if q not in _seen][:limit]
    if not _qs:
        return 0
    return ab.build_ab_rows(_qs, ch_a, ch_b, ab._COMPARE_REL, limit)


if __name__ == "__main__":
    raise SystemExit(main())
