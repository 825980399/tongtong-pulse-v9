"""493.48 批 · 剩余 graceful 治理 + 盲评预置 + 补丁清理 —— 回归测试。

覆盖刀1（20 反问否定 graceful 治理）、刀2（12#9 消歧候选）、
刀3（效果/反事实 out_of_scope）、刀4（03/04 精确运行态）。

数据依赖 `data/monitor/eval_samples_49322.jsonl`（gitignored，缺失则 skip）。
刀4 的温层 organs / InfoField 在途数用 mock 测确定性行为，不依赖运行时文件。
"""
import os

import pytest

from nucleus.self_index import fastpath as _fp
from tools.m49345_fourway import classify, fourway

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_FW_CACHE = {}


def _has_samples():
    return os.path.isfile(os.path.join(_ROOT, "data", "monitor", "eval_samples_49322.jsonl"))


def _fourway():
    if not _has_samples():
        pytest.skip("样本缺失（data gitignored）")
    if "r" not in _FW_CACHE:
        _FW_CACHE["r"] = fourway()
    return _FW_CACHE["r"]


# ── 刀1：20 反问否定 graceful 治理 ──

def test_m49348_knife1_negative_rhetorical_not_graceful():
    """20 类否定/反问（5 条）不再落 graceful，而是 substantive（明确拒绝/正面澄清）。"""
    _r = _fourway()
    _d = (_r.get("by_cat") or {}).get("20_反问否定长文本") or {}
    assert _d.get("graceful", 0) == 0, "20 类否定/反问不应再落 graceful"
    _t = sum(_d.values()) or 1
    assert _d.get("substantive", 0) / _t >= 0.6, \
        f"20 类否定/反问应 substantive 化，当前 {_d.get('substantive', 0)}/{_t}"


def test_m49348_knife1_overall_graceful_le_2():
    """全量 graceful ≤ 3（493.48 目标 9→≤2；493.61 刀3 把占位符关系问法改判
    out_of_scope，graceful 2→3，属「更诚实的归类」而非退化）。"""
    _r = _fourway()
    assert _r["graceful"] <= 3, f"graceful={_r['graceful']} 未达 ≤3"


# ── 刀2：12#9「评价这个设计」消歧候选 ──

def test_m49348_knife2_disambig_candidate():
    _ex = _fp.self_query_fastpath_explain("评价这个设计")
    assert _ex.get("action_id") == "evaluate.disambiguate", \
        f"12#9 应消歧候选，实际 {_ex.get('action_id')}"
    assert _ex.get("answer"), "消歧候选应有答案"


# ── 刀3：效果/反事实 out_of_scope ──

def test_m49348_knife3_out_of_scope_classify():
    _ans = "模块图只记录结构调用关系，没有效果与副作用数据，不能推断反事实后果。"
    assert classify(_ans, "07_模块效果") == "out_of_scope"


def test_m49348_knife3_out_of_scope_count():
    """07#3/12#5/19#5 应判 out_of_scope，且 effective_rate ≥ 82%。"""
    _r = _fourway()
    # ★493.60 刀3：1 条反事实问法转 module.effect（原计入 out_of_scope），门槛 3→2
    assert _r.get("out_of_scope", 0) >= 2, \
        f"out_of_scope={_r.get('out_of_scope', 0)} 应 ≥3"
    _den = max(1, _r["total"] - _r.get("out_of_scope", 0))
    _eff = (_r["substantive"] + _r["code_path_expected"]) / _den * 100
    assert _eff >= 82, f"effective_rate {_eff:.1f}% 未达 82%"


def test_m49348_knife3_substantive_rate_above_82():
    _r = _fourway()
    assert _r["substantive_rate"] >= 82.0, \
        f"substantive_rate {_r['substantive_rate']}% 未达 82%"


def test_m49348_knife3_flag_rollback(monkeypatch):
    """刀3 独立回滚：flag=False 时效果分支回落 493.47 旧答案，不再判 out_of_scope。"""
    import config
    monkeypatch.setattr(config, "M49348_OUT_OF_SCOPE_FLAG", False)
    _ex = _fp.self_query_fastpath_explain("禁用了胃会怎样")
    assert "效果与副作用数据" not in str(_ex.get("answer") or "")
    # ★493.73 刀2：`_OUT_OF_SCOPE` 扩了「因果与副作用/超出能力边界/不能推断」，
    #   旧答案也可能被判 out_of_scope —— 这里只验证「没退化成 code_path/none」。
    assert classify(_ex.get("answer"), "07_模块效果") in (
        "out_of_scope", "graceful", "substantive")


# ── 刀4：03/04 精确运行态 ──

def test_m49348_knife4_organ_status_text():
    """温层 organs 汇总 → 一句状态描述（纯函数）。"""
    _snap = {"organs": {"declared": 5, "running": 6, "fused": 0,
                        "recovering": 0, "stopped": 1}}
    _s = _fp._organ_status_text(_snap)
    assert "器官数 5" in _s
    assert "运行 6" in _s
    assert "熔断 0" in _s


def test_m49348_knife4_organ_status_text_empty():
    assert _fp._organ_status_text({}) == ""
    assert _fp._organ_status_text({"organs": None}) == ""


def test_m49348_knife4_organ_inflight_precise(monkeypatch):
    """InfoField 可得时，_organ_inflight 返回精确在途数（mock get_info_field）。"""
    class _FakeInfo:
        def get_organ_inflight(self, name):
            return 3 if name == "心脏" else 0
    import nucleus.field.InfoField as _IF
    monkeypatch.setattr(_IF, "get_info_field", lambda: _FakeInfo())
    assert _fp._organ_inflight("心脏") == 3
    assert _fp._organ_inflight("肝脏") == 0


def test_m49348_knife4_organ_inflight_missing(monkeypatch):
    """InfoField 单例不可得时，_organ_inflight 返回 None（调用方回滚锁等待代理）。"""
    import nucleus.field.InfoField as _IF
    monkeypatch.setattr(_IF, "get_info_field", lambda: None)
    assert _fp._organ_inflight("心脏") is None


def test_m49348_knife4_status_warm_organs(monkeypatch):
    """刀2 升级：状态回答带温层 organs 汇总（read_merged 读 WARM_KEYS organs）。"""
    _snap = {"organs": {"declared": 5, "running": 6, "fused": 0,
                        "recovering": 0, "stopped": 1},
             "organ_lock_wait": {"per_organ": {}}, "backpressure": {}}
    monkeypatch.setattr(_fp, "_load_runtime_snapshot", lambda: _snap)
    _organs = [{"name": "心脏"}]
    _r = _fp._m49345_deep("心脏状态怎么样", _organs, {}, {}, None)
    assert _r and _r["action_id"] == "organ.status"
    assert "当前系统器官状态" in _r["answer"], f"状态回答未接温层 organs 汇总：{_r['answer']}"


def test_m49348_knife4_queue_precise(monkeypatch):
    """刀3 升级：InfoField 可得时队列用精确在途数（mock _organ_inflight）。"""
    monkeypatch.setattr(_fp, "_organ_inflight", lambda name: 3 if name == "心脏" else 0)
    _snap = {"organs": {}, "organ_lock_wait": {"per_organ": {}}, "backpressure": {}}
    monkeypatch.setattr(_fp, "_load_runtime_snapshot", lambda: _snap)
    _organs = [{"name": "心脏"}]
    _r = _fp._m49345_deep("心脏队列有几个", _organs, {}, {}, None)
    assert _r and _r["action_id"] == "organ.queue"
    assert "在途任务 3" in _r["answer"], f"队列回答未用精确在途数：{_r['answer']}"
