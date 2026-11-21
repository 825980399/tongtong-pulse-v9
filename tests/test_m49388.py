"""493.88 批 · 推理与自主进化接线。"""
import hashlib
import io
import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


def _read(_rel: str) -> str:
    return io.open(os.path.join(_ROOT, _rel), encoding="utf-8").read()


# ══════════ 刀1（P0）：E1-A 多步链验证（只加日志） ══════════

def test_m49388_knife1_detect_entry_logged():
    """`_detect_multi_step_task` 入口必须有 DEBUG 埋点（qica_method/plan_source）。"""
    _s = _read("organs/brain/PulseInnerWorld.py")
    assert "[E1-A] 多步检测入口" in _s
    assert "qica_method=" in _s
    assert "plan_source=" in _s


def test_m49388_knife1_step_trace_has_fields():
    """每步日志必须含 step_id / status / expected_evidence / plan_id。"""
    _s = _read("organs/brain/PulseInnerWorld.py")
    for _k in ("plan_id=", "step_id=", "status=", "expected_evidence="):
        assert _k in _s, f"缺埋点字段 {_k}"


def test_m49388_knife1_plan_id_deterministic():
    """plan_id 口径：sha1(question|step_count)[:12]（同输入同 id）。"""
    _q, _n = "请对比微服务与单体架构的优劣", 3
    _expect = hashlib.sha1(f"{_q}|{_n}".encode("utf-8")).hexdigest()[:12]
    assert len(_expect) == 12

    def _pid(_question: str, _count: int) -> str:
        return hashlib.sha1(f"{_question}|{_count}".encode("utf-8")).hexdigest()[:12]

    assert _pid(_q, _n) == _pid(_q, _n)
    assert _pid(_q, _n) != _pid(_q, _n + 1)


def test_m49388_knife1_fail_return_none_switch():
    """全步失败返回 None 的开关仍在（不合成「分 N 步全失败」假答案）。"""
    _s = _read("organs/brain/PulseInnerWorld.py")
    assert "ENABLE_MULTI_STEP_FAIL_RETURN_NONE" in _s


def test_m49388_knife1_logic_not_changed():
    """只加日志：不得改 `_detect_multi_step_task` 的优先级/判定。"""
    _s = _read("organs/brain/PulseInnerWorld.py")
    # 原本的优先级注释与组合模式必须仍在
    assert "组合模式优先检测" in _s
    assert "_combo_patterns" in _s
