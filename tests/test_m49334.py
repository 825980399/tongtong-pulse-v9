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


# ───────────────────── 刀5 付费统计统一入口 ─────────────────────
def test_dao5_manual_note_removed():
    """刀5：6 处手动 note_direct_llm_call 已移除（改由 safe_http_json 统一收口）。"""
    import subprocess
    for _f in ("organs/brain/pulse_inner_world_knowledge.py",
               "organs/brain/PulseInnerWorld.py",
               "nucleus/reasoning/SafeEvolutionExecutor.py"):
        _src = open(os.path.join(_ROOT, _f), encoding="utf-8").read()
        assert "note_direct_llm_call as _m363_note" not in _src, \
            f"{_f} 仍残留手动记账调用"


def test_dao5_channel_resolution_not_direct():
    """刀5：note_direct_llm_call 能正确反查嵌套 default_channels 得到真实渠道名
    （不再是 'direct'，否则付费占比恒为 0）。"""
    from nucleus.llm.call_recorder import note_direct_llm_call
    import config
    _chs = {c["name"]: c for c in config.REMOTE_API_CHANNELS["default_channels"]}
    _d = _chs["deepseek"]
    _out = note_direct_llm_call(url=_d["api_url"], model=_d["model"],
                                usage={"total_tokens": 100}, caller="t", ok=True)
    # ★493.34 刀5 核心修复点：反查必须得到真实渠道名（旧实现因嵌套结构永远得到
    #   'direct'，导致付费占比恒为 0）。recorder 在测试环境可能未初始化（ok=False），
    #   但渠道反查不依赖 recorder，故只断言 channel 解析正确。
    assert _out["channel"] == "deepseek", \
        f"渠道反查失败：得到 {_out['channel']!r}（应为 'deepseek'）"


def test_dao5_is_llm_endpoint_gate():
    """刀5：safe_http_json 的 LLM endpoint 判定对嵌套渠道表正确工作。"""
    import nucleus.ssrf_guard as sg
    import config
    _chs = {c["name"]: c for c in config.REMOTE_API_CHANNELS["default_channels"]}
    assert sg._m363_is_llm_endpoint(_chs["deepseek"]["api_url"]) is True
    assert sg._m363_is_llm_endpoint("https://example.com/internal/fetch") is False


# ───────────────────── 刀2 融合风暴 L2 限速 ─────────────────────
def test_dao2_fusion_l2_knobs_exist():
    """刀2：融合风暴 L2 限速旋钮必须存在（缺省非零值）。"""
    import config
    assert hasattr(config, "FUSION_L2_MAX_EVENTS_PER_SWEEP"), \
        "缺少 FUSION_L2_MAX_EVENTS_PER_SWEEP 旋钮"
    assert hasattr(config, "FUSION_L2_MIN_INTERVAL_SEC"), \
        "缺少 FUSION_L2_MIN_INTERVAL_SEC 旋钮"
    assert config.FUSION_L2_MAX_EVENTS_PER_SWEEP > 0
    assert config.FUSION_L2_MIN_INTERVAL_SEC >= 0


def test_dao2_gate_exhausts_budget():
    """刀2：L2 限速闸门——预算耗尽后拒绝放行（纯旁路决策，不实例化重型 PulseLiver）。"""
    import types
    import organs.body.PulseLiver as liver_mod
    _stub = types.SimpleNamespace(_fusion_l2_emit_budget=2, _fusion_l2_last_emit=0.0)
    _stub._fusion_l2_gate_pass = types.MethodType(
        liver_mod.PulseLiver._fusion_l2_gate_pass, _stub)
    # 预算=2，每组消耗 2 ⇒ 第一次 True，第二次预算不足 False
    assert _stub._fusion_l2_gate_pass(2) is True
    assert _stub._fusion_l2_gate_pass(2) is False


def test_dao2_gate_interval_throttle(monkeypatch):
    """刀2：相邻放行间隔未到时拒绝（MIN_INTERVAL_SEC 生效）。"""
    import config
    import types
    import organs.body.PulseLiver as liver_mod
    monkeypatch.setattr(config, "FUSION_L2_MIN_INTERVAL_SEC", 10.0)
    _stub = types.SimpleNamespace(_fusion_l2_emit_budget=100,
                                  _fusion_l2_last_emit=0.0)
    _stub._fusion_l2_gate_pass = types.MethodType(
        liver_mod.PulseLiver._fusion_l2_gate_pass, _stub)
    assert _stub._fusion_l2_gate_pass(1) is True
    assert _stub._fusion_l2_gate_pass(1) is False  # 间隔 10s 未到


def test_dao2_gate_does_not_touch_info_field():
    """刀2 硬守卫：限速闸门是纯旁路决策，不得触碰 InfoField 派发核心
    （info_field / pulse_core / publish / emit 一律不出现在本方法源码里）。"""
    import inspect
    import organs.body.PulseLiver as liver_mod
    _src = inspect.getsource(liver_mod.PulseLiver._fusion_l2_gate_pass)
    # 仅校验「代码本体」不触碰派发核心（docstring 里以「不动」措辞说明属正常）。
    for _kw in ("self.info_field", "self.pulse_core", "publish(", "emit("):
        assert _kw not in _src, f"闸门不得调用 {_kw!r}（InfoField 派发核心硬守卫）"
