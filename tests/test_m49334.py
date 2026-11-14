#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.34 批测试：抽样框修正(刀1) + API Key 去硬编码(刀6) 等。

注意：任务书刀1验收锚点引用 `data/eval_samples.json`，但本仓库实际评测样本位于
`data/monitor/eval_samples_49322.jsonl`（250 行 = 100 gold + 150 non_gold）。
本测试以真实文件为准，逻辑与任务书验收一致（≥5 条非 gold 入当日复核）。
"""
import os
import sys
import json

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import tools.m49331_daily_review as dr  # noqa: E402


def _load_eval():
    _p = os.path.join(_ROOT, "data", "monitor", "eval_samples_49322.jsonl")
    with open(_p, encoding="utf-8") as _f:
        return [json.loads(_l) for _l in _f if _l.strip()]


def test_dao1_non_gold_sampling_frame():
    """刀1：抽样框改为非 gold；当日复核至少 5 条来自非 gold。"""
    _rows = _load_eval()
    _non_gold = [r for r in _rows if not r.get("gold")]
    # 数据侧：非 gold 行充足（任务书说约150条）
    assert len(_non_gold) > 50, f"非 gold 行不足：{len(_non_gold)}"

    _review = dr.build_review_rows(_rows, "20261114", min_rows=10)
    assert len(_review) >= 5, "当日复核行不足 5 条"
    # 默认 gold_control=0 ⇒ 全部来自非 gold（满足「至少 5 条非 gold」）
    _non_gold_in_review = [r for r in _review if not r.get("gold")]
    assert len(_non_gold_in_review) >= 5, \
        f"当日复核非 gold 行不足 5 条：{len(_non_gold_in_review)}"

    # 复核行结构合法：留空 human_label、未盲评、独立盲评占位（非工具名）
    for _r in _review:
        assert _r.get("human_label") in (None, ""), "human_label 不应预填"
        assert _r.get("reviewed") is False, "不应预置已复核"
        assert _r.get("reviewed_by") not in ("m49331", "m49333", "daily_review",
                                             "script", "auto", "machine"), \
            "reviewed_by 不得是工具/脚本名"


def test_dao1_gold_control_adds_reference():
    """刀1：gold_control>0 时追加 gold 对照，但非 gold 仍占主体。"""
    _rows = _load_eval()
    _review = dr.build_review_rows(_rows, "20261114", min_rows=10, gold_control=1)
    _gold_n = sum(1 for r in _review if r.get("gold"))
    _non_n = sum(1 for r in _review if not r.get("gold"))
    assert _gold_n == 1, f"gold 对照应为 1 条，实际 {_gold_n}"
    assert _non_n >= 5, f"非 gold 仍应占主体，实际 {_non_n}"


def test_dao6_no_hardcoded_api_keys():
    """刀6（安全）：config.py 中不得再含硬编码的 ark / modelscope Key **明文值**。

    注：注释里写 `ark-d2daf5cb-...` / `ms-ccd9cbd3-...`（带省略号）属说明，不误伤；
    真正风险是字符串值 `"ark-d2daf5cb-...完整串"` / `"ms-ccd9cbd3-...完整串"` 出现。
    """
    import config
    _cfg = open(os.path.join(_ROOT, "config.py"), encoding="utf-8").read()
    # 仅检查「作为字符串值的完整明文」缺失
    assert '"ark-d2daf5cb-f321-4e42-9eca-ff533b0f5de3-a1b40"' not in _cfg, \
        "config.py 仍硬编码 ark Key 明文值"
    assert '"ms-ccd9cbd3-14f2-4a0c-8c65-5abc3ef39c14"' not in _cfg, \
        "config.py 仍硬编码 modelscope Key 明文值"
    # 相关渠道的 api_key 实际取值不得含明文（必须来自环境变量）
    _chs = {c["name"]: c for c in config.REMOTE_API_CHANNELS["default_channels"]}
    for _n in ("ark-seed-evolving-new", "volcengine-doubao-pro",
               "volcengine-doubao-lite", "modelscope", "modelscope-qwen-plus"):
        _k = _chs[_n]["api_key"]
        assert "ark-d2daf5cb" not in _k and "ms-ccd9cbd3" not in _k, \
            f"{_n} 的 api_key 仍含硬编码 Key 明文"
        # 源头必须是环境变量读取（源码层面）：对应渠道块含 os.environ.get(...)
        _block = _cfg.split('"name": "%s"' % _n, 1)[1].split('"name":', 1)[0]
        assert "os.environ.get" in _block, f"{_n} 未走环境变量读取（源码）"
