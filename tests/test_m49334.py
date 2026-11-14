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


# ───────────────────── 刀3 A/B 真值升级 ─────────────────────
def test_dao3_mark_legacy(tmp_path):
    """刀3：mark_legacy 把非双渠道真对比的存量行标注 legacy=true（不计入真值）。"""
    import json
    import tools.m49334_ab_upgrade as ab
    _p = tmp_path / "shadow_rule_compare.jsonl"
    _rows = [
        {"winner": "b", "source": None},                       # 病态假样本
        {"winner": None, "source": None},                       # 早期待评估
        {"query": "q", "source": "dual_channel_ab",
         "answer_a": "x", "answer_b": "y", "winner": None},     # 真对比
    ]
    _p.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in _rows) + "\n",
                  encoding="utf-8")
    _n = ab.mark_legacy(str(_p))
    assert _n == 2  # 前两行被标注
    _back = [json.loads(l) for l in _p.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert _back[0]["legacy"] is True
    assert "legacy" not in _back[2]  # 真对比行不动


def test_dao3_call_channel_parse(monkeypatch):
    """刀3：call_channel 正确解析 OpenAI 风格响应；失败分支返回 (None, err)。"""
    import tools.m49334_ab_upgrade as ab

    def _fake_ok(url, **kw):
        return True, {"choices": [{"message": {"content": "  答: OK  "}}]}
    monkeypatch.setattr(ab.sg, "safe_http_json", _fake_ok)
    _ans, _err = ab.call_channel("zhipu-glm-47", "什么事？")
    assert _ans == "答: OK"  # 已 strip
    assert _err is None

    def _fake_fail(url, **kw):
        return False, "http 500"
    monkeypatch.setattr(ab.sg, "safe_http_json", _fake_fail)
    _ans, _err = ab.call_channel("zhipu-glm-47", "什么事？")
    assert _ans is None and _err is not None


def test_dao3_build_rows_mock(monkeypatch, tmp_path):
    """刀3：用 mock 的 safe_http_json 生成双渠道真对比行——
    全部 winner=None、来源非离线、双答案非空、≥10 行。"""
    import json
    import tools.m49334_ab_upgrade as ab

    _q = [f"query-{i}" for i in range(12)]
    _call = {"n": 0}

    def _fake(url, **kw):
        _call["n"] += 1
        return True, {"choices": [{"message": {"content": f"ans#{_call['n']}"}}]}
    monkeypatch.setattr(ab.sg, "safe_http_json", _fake)

    _out = tmp_path / "out.jsonl"
    _w = ab.build_ab_rows(_q, "zhipu-glm-47", "modelscope-qwen-plus",
                          str(_out), limit=12)
    assert _w >= 10
    _rows = [json.loads(l) for l in _out.read_text(encoding="utf-8").splitlines() if l.strip()]
    for _r in _rows:
        assert _r["source"] == "dual_channel_ab"
        assert _r["winner"] is None
        assert _r["answer_a"] and _r["answer_b"]
        assert "offline_local_fallback" not in _r["source"]


def test_dao3_real_file_if_present():
    """刀3（验收）：若本机已跑过 m49334_ab_upgrade，则 A/B 表真实双渠道行 ≥10、
    来源非离线兜底、winner 分布不全是 b。CI 无数据时跳过。"""
    import json
    import os
    import tools.m49334_ab_upgrade as ab
    if not os.path.isfile(ab._COMPARE_REL):
        import pytest
        pytest.skip("本机未生成 A/B 数据，跳过（属运维/调度产物）")
    _rows = [json.loads(l) for l in open(ab._COMPARE_REL, encoding="utf-8") if l.strip()]
    _real = [r for r in _rows if r.get("source") == "dual_channel_ab"]
    assert len(_real) >= 10, f"真实双渠道 A/B 行仅 {len(_real)}（需 ≥10）"
    assert all(r.get("winner") is None for r in _real), "真对比行 winner 应待盲评(=None)"
    assert not any(r.get("source") == "offline_local_fallback" for r in _rows)


# ───────────────────── 刀4 每日重建 ─────────────────────
def test_dao4_effects_cards(tmp_path):
    """刀4：effects_cards 从 _ANATOMY_FACTS 派生，generated_at 为当天。"""
    import datetime
    import json
    import tools.daily_rebuild as dr
    _p = tmp_path / "effects_cards.json"
    dr.build_effects_cards(str(_p))
    _d = json.loads(_p.read_text(encoding="utf-8"))
    assert _d["generated_at"][:10] == datetime.date.today().isoformat()
    assert _d["card_count"] > 0
    assert all(c.get("organ") for c in _d["cards"])


def test_dao4_intent_map(tmp_path):
    """刀4：intent_map 导出，generated_at 为当天、结构完整。"""
    import datetime
    import json
    import tools.daily_rebuild as dr
    _p = tmp_path / "intent_map.json"
    dr.build_intent_map(str(_p))
    _d = json.loads(_p.read_text(encoding="utf-8"))
    assert _d["generated_at"][:10] == datetime.date.today().isoformat()
    assert isinstance(_d.get("intent_count"), int)
    assert isinstance(_d.get("intents"), list)


def test_dao4_register_schedule_no_crash():
    """刀4：注册函数可被每日调度器挂载而不崩（传入假调度器验证挂接签名）。"""
    import types
    import tools.daily_rebuild as dr

    _hooks = {}

    class _FakeSched:
        def add_daily_hook(self, name, fn):
            _hooks[name] = fn
            return name
    _s = dr.register_daily_rebuild_schedule(_FakeSched())
    assert _s is not None
    assert dr.DAILY_REBUILD_HOOK in _hooks
    # 钩子可无参调用，返回含三份产物路径的 dict
    _r = _hooks[dr.DAILY_REBUILD_HOOK]()
    assert set(_r) >= {"self_index", "intent_map", "effects_cards"}
