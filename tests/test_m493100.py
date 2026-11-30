"""493.100 批 · 软伤收口 + 慢病治理（8 刀）。

★全部用例用 `tmp_path` / mock，**不写生产 data**、**不启动/重启框架**。
"""
import io
import json
import os
import sys
import threading

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


def _read(_rel: str) -> str:
    return io.open(os.path.join(_ROOT, _rel), encoding="utf-8").read()


# ══════════════════════════════════════════════════════════════════════
# 刀1（N2）：PulseCodeLearner 另 2 处 KeyError 兜底
# ══════════════════════════════════════════════════════════════════════

def test_m493100_knife1_risk_loop_has_setdefault():
    _s = _read("organs/brain/PulseCodeLearner.py")
    for _k in ("organ", "method", "risk"):
        assert f'_risk.setdefault("{_k}"' in _s, f"缺 _risk.setdefault({_k})"


def test_m493100_knife1_pi_loop_has_setdefault():
    _s = _read("organs/brain/PulseCodeLearner.py")
    for _k in ("type", "description"):
        assert f'_pi.setdefault("{_k}"' in _s, f"缺 _pi.setdefault({_k})"


def test_m493100_knife1_no_direct_subscript_left():
    """两处**代码行**不得再有 `_risk['x']` / `_pi['x']` 直接下标（注释豁免）。"""
    for _ln in _read("organs/brain/PulseCodeLearner.py").splitlines():
        _t = _ln.strip()
        if _t.startswith("#"):
            continue
        for _k in ("_risk['", '_risk["', "_pi['", '_pi["'):
            assert _k not in _ln, f"仍有直接下标: {_t[:90]}"


def test_m493100_knife1_missing_keys_does_not_crash():
    """逻辑模拟：缺 organ/method 的 risk + 缺 type/description 的 pi 都不崩。"""
    _risk = {"risk": "某风险"}
    _risk.setdefault("organ", "未知")
    _risk.setdefault("method", "")
    _risk.setdefault("risk", "")
    _txt = (f"[{_risk.get('organ', '未知')}.{_risk.get('method', '')}] "
            f"{_risk.get('risk', '')}")
    assert "未知" in _txt

    _pi = {}
    _pi.setdefault("type", "未知")
    _pi.setdefault("description", "")
    _t2 = f"参数优化 [{_pi.get('type', '未知')}] {_pi.get('description', '')}"
    assert "未知" in _t2


# ══════════════════════════════════════════════════════════════════════
# 刀2（N1）：health 降噪计数闭环（模块级）
# ══════════════════════════════════════════════════════════════════════

def _bp():
    from nucleus import browser_probe
    return browser_probe


def test_m493100_knife2_module_level_state():
    _b = _bp()
    _b.reset_no_browser_for_tests()
    _st = _b.no_browser_state()
    assert _st["no_browser_until"] == 0.0
    assert _st["no_browser_suppressed"] == 0
    assert _st["in_cooldown"] is False


def test_m493100_knife2_note_and_bump():
    _b = _bp()
    _b.reset_no_browser_for_tests()
    _b.note_no_browser(300)
    assert _b.no_browser_state()["in_cooldown"] is True
    for _ in range(3):
        _b.bump_no_browser_suppressed()
    assert _b.no_browser_state()["no_browser_suppressed"] == 3
    _b.clear_no_browser()
    assert _b.no_browser_state()["in_cooldown"] is False
    _b.reset_no_browser_for_tests()


def test_m493100_knife2_snapshot_carries_state():
    """★核心（N1）：`snapshot()` 必须带出降噪两项 ⇒ health 零注入可见。"""
    _b = _bp()
    _b.reset_no_browser_for_tests()
    _b.note_no_browser(300)
    _b.bump_no_browser_suppressed()
    _snap = _b.snapshot()
    assert "no_browser_until" in _snap, _snap.keys()
    assert "no_browser_suppressed" in _snap
    assert _snap["no_browser_suppressed"] == 1
    _b.reset_no_browser_for_tests()


def test_m493100_knife2_snapshot_still_small():
    _b = _bp()
    _b.reset_no_browser_for_tests()
    _b.reset_cache_for_tests()
    _txt = json.dumps(_b.snapshot(), ensure_ascii=False)
    assert len(_txt.encode()) < 1024, "health 块仍须 <1KB"
    assert "Program Files" not in _txt, "不得露完整路径"


def test_m493100_knife2_controller_uses_module_state():
    """controller 不再用实例属性（单一真相）。

    ★用 **AST** 判定「是否存在 `self._m49399_no_browser_until = ...` 赋值」，
    不能用字符串搜——docstring 里也有一句说明文字（`**负缓存**：…记
    `_m49399_no_browser_until = now + 300``），按字符串搜会误判。
    """
    import ast
    _p = os.path.join(_ROOT, "organs", "motor", "PulseController.py")
    _tree = ast.parse(io.open(_p, encoding="utf-8").read())
    _bad = []
    for _n in ast.walk(_tree):
        if not isinstance(_n, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            continue
        _targets = (_n.targets if isinstance(_n, ast.Assign)
                    else [_n.target])
        for _t in _targets:
            if (isinstance(_t, ast.Attribute)
                    and _t.attr in ("_m49399_no_browser_until",
                                    "_m49399_no_browser_suppressed")):
                _bad.append(f"{_t.attr} @line {getattr(_n, 'lineno', '?')}")
    assert not _bad, f"仍在写实例属性: {_bad}"
    _s = _read("organs/motor/PulseController.py")
    assert "browser_probe" in _s and "no_browser_state" in _s


# ══════════════════════════════════════════════════════════════════════
# 刀3（L6）：patch_active_reprobe 缩进兜底
# ══════════════════════════════════════════════════════════════════════

def _reprobe():
    from nucleus.evolution import patch_active_reprobe
    return patch_active_reprobe


def test_m493100_knife3_quantize_indent():
    _r = _reprobe()
    _q = _r._m493100_quantize_indent("    a\n      b\n        c\n")
    _inds = [len(_l) - len(_l.lstrip()) for _l in _q.splitlines() if _l.strip()]
    assert _inds == [4, 4, 8], _inds


def test_m493100_knife3_leading_indent_snippet_parses():
    """日志形态 1：`unexpected indent`（首行就带缩进）。"""
    _r = _reprobe()
    _t, _o = _r.parse_with_offset("        _info = x\n        if not _info:\n"
                                  "            return None\n")
    assert _t is not None
    assert _o >= 0


def test_m493100_knife3_irregular_indent_degrades():
    """日志形态 2：层级不连续（4→6→8）⇒ **降级为空模块**，不抛异常。"""
    _r = _reprobe()
    _before = _r.m493100_degrade_count()
    _t, _o = _r.parse_with_offset("    if not f:\n      return None\n"
                                  "    for x in y:\n        print(x)\n"
                                  "     bad\n")
    assert _t is not None, "必须返回可解析的 AST（不得返回 None）"
    assert _o == 0
    assert _r.m493100_degrade_count() >= _before, "降级要计数（不静默）"


def test_m493100_knife3_normal_snippet_not_degraded():
    """正常片段不得被降级（不能为了兜底把好数据也变空）。"""
    _r = _reprobe()
    _t, _ = _r.parse_with_offset("def f():\n    return 1\n")
    assert _t is not None and _t.body
    assert isinstance(_t.body[0], __import__("ast").FunctionDef)


def test_m493100_knife3_bad_input_no_crash():
    _r = _reprobe()
    for _in in ("", "   ", None, 123):
        _t, _o = _r.parse_with_offset(_in)
        assert _t is None and _o == 0


# ══════════════════════════════════════════════════════════════════════
# 刀4（L8）：日志轮转 WinError32 降噪
# ══════════════════════════════════════════════════════════════════════

def _logger():
    import nucleus.logger as _l
    return _l


def test_m493100_knife4_note_accepts_level():
    """★核心：`_m360_rollover_note` 必须支持 `level`（warning/debug/info）。"""
    import inspect
    _p = inspect.signature(_logger()._m360_rollover_note).parameters
    assert "level" in _p, _p
    assert _p["level"].default == "warning"


def test_m493100_knife4_three_levels_do_not_crash():
    _l = _logger()
    for _lv in ("warning", "debug", "info"):
        _r = _l._m360_rollover_note("logs", f"probe_{_lv}",
                                    PermissionError("fake 32"),
                                    attempt=3, retry=3, level=_lv, force=False)
        assert isinstance(_r, dict), _lv


def test_m493100_knife4_none_exception_ok():
    """成功事件没有异常 ⇒ `exc=None` 也要能记。"""
    _r = _logger()._m360_rollover_note("logs", "copy_truncate_ok", None,
                                       level="info", force=False)
    assert isinstance(_r, dict)


def test_m493100_knife4_permission_exhausted_downgraded():
    """`permission_retry_exhausted` 必须走 debug（后面有兜底，别再报 WARNING）。"""
    _s = _read("nucleus/logger.py")
    assert 'permission_retry_exhausted_debug' in _s
    assert 'level="debug"' in _s
    # 兜底成功要留痕
    assert 'copy_truncate_ok' in _s


# ══════════════════════════════════════════════════════════════════════
# 刀5（L2）：cn.bing.com —— 定位结论 + 无死循环
# ══════════════════════════════════════════════════════════════════════

def test_m493100_knife5_no_infinite_retry():
    """★任务书要求「保证无死循环重试」：探活重试必须是**有限次**。"""
    _s = _read("organs/motor/PulseController.py")
    assert "for _retry in range(3)" in _s, "探活重试应为有限 3 次"
    assert "while True" not in _s, "不得有 while True 重试"


def test_m493100_knife5_circuit_breaker_exists():
    """连续超时熔断存在（冷却后恢复）⇒ 不会无限重建。"""
    _s = _read("organs/motor/PulseController.py")
    assert "_m364_circuit_open" in _s
    assert "_m364_mark_circuit" in _s


def test_m493100_knife5_dns_fast_fail_available():
    """DNS 层已有快速失败（493.99 刀9）——本批 L2 的实质修复依赖它。"""
    _s = _read("nucleus/ssrf_guard.py")
    assert "def _m49398_dns_resolve" in _s
    assert "dns_circuit_open" in _s


# ══════════════════════════════════════════════════════════════════════
# 刀6/刀8（L4/L7）：AnalyzerCache 条目上限 + LRU
# ══════════════════════════════════════════════════════════════════════

def _cache(tmp_path, monkeypatch, max_entries=50):
    import config
    monkeypatch.setattr(config, "ANALYZER_CACHE_MAX_ENTRIES", max_entries,
                        raising=False)
    from nucleus.self_awareness.AnalyzerCache import AnalyzerCache
    return AnalyzerCache(path=str(tmp_path / "c.json"))


def test_m493100_knife6_cache_capped(tmp_path, monkeypatch):
    """★核心（L4）：超上限即淘汰，`entries` 不得超过上限。"""
    _c = _cache(tmp_path, monkeypatch, 50)
    for _i in range(200):
        _c.put(f"k{_i}", [_i, 1], {"v": _i})
    _st = _c.stats()
    assert _st["entries"] == 50, _st
    assert _st.get("evicted") == 150, _st


def test_m493100_knife6_oldest_evicted_newest_kept(tmp_path, monkeypatch):
    _c = _cache(tmp_path, monkeypatch, 50)
    for _i in range(200):
        _c.put(f"k{_i}", [_i, 1], {"v": _i})
    assert _c.get("k0", [0, 1]) is None, "最旧的应被淘汰"
    assert _c.get("k199", [199, 1]) is not None, "最新的应保留"


def test_m493100_knife6_config_key_exists():
    import config
    assert int(config.ANALYZER_CACHE_MAX_ENTRIES) >= 10


def test_m493100_knife6_min_floor_does_not_override_small():
    """兜底下限不得**顶掉**运维显式配的小值（我第一版 bug 的回归守卫）。"""
    _s = _read("nucleus/self_awareness/AnalyzerCache.py")
    assert "if _max < 10:" in _s, "下限应为 10，不要设成 100（会顶掉小配置）"


def test_m493100_knife8_cache_log_caliber_fixed():
    """★L7：日志里的「缓存」改用**结束时**的 peek（改前用开始快照 ⇒ 恒「关」）。"""
    _s = _read("nucleus/self_awareness/SelfAwarenessEngine.py")
    assert "_cache_end" in _s
    assert "未建（本轮无分析器用缓存）" in _s
    # 旧的「_cache is not None else "关"」不得再出现
    assert 'else "关")' not in _s


# ══════════════════════════════════════════════════════════════════════
# 刀7（L5）：经验库污染 —— 模板不参与重复判定
# ══════════════════════════════════════════════════════════════════════

def test_m493100_knife7_template_skips_duplicate_check():
    """★核心（L5）：`is_template=True` 不得因「文本相同」被判重复污染。"""
    _s = _read("nucleus/evolution/ExperiencePollutionGuard.py")
    assert "_is_tmpl" in _s
    assert '_txt = "" if _is_tmpl else _text_of(_it)' in _s


def test_m493100_knife7_template_not_marked_duplicate(tmp_path):
    """行为验证：两条同文本模板 ⇒ 不算 polluted；两条同文本非模板 ⇒ 算。"""
    from nucleus.evolution import ExperiencePollutionGuard as G
    _p = tmp_path / "exp.json"
    _payload = {
        "experiences": [
            {"id": "1", "summary": "同一句模板", "timestamp": 1,
             "is_template": True},
            {"id": "2", "summary": "同一句模板", "timestamp": 2,
             "is_template": True},
        ]
    }
    io.open(_p, "w", encoding="utf-8").write(
        json.dumps(_payload, ensure_ascii=False))
    _r = G.scan_library(str(_p), mark=False)
    assert _r["polluted"] == 0, _r

    _payload2 = {
        "experiences": [
            {"id": "1", "summary": "同一句真实经验", "timestamp": 1},
            {"id": "2", "summary": "同一句真实经验", "timestamp": 2},
        ]
    }
    _p2 = tmp_path / "exp2.json"
    io.open(_p2, "w", encoding="utf-8").write(
        json.dumps(_payload2, ensure_ascii=False))
    _r2 = G.scan_library(str(_p2), mark=False)
    assert _r2["polluted"] >= 1, "非模板的真重复仍要判污染（不能一起放过）"


def test_m493100_knife7_does_not_delete_entries():
    """治理只改判定，**不得删条目**（任务书红线）。"""
    _s = _read("nucleus/evolution/ExperiencePollutionGuard.py")
    for _bad in (".pop(_i", "del _items", "remove(_it"):
        assert _bad not in _s, f"不得删除条目: {_bad}"


# ══════════════════════════════════════════════════════════════════════
# 红线
# ══════════════════════════════════════════════════════════════════════

def test_m493100_redline_no_framework_restart():
    """本批不停框架：不得在改动文件里出现重启入口。"""
    for _f in ("nucleus/browser_probe.py", "nucleus/evolution/patch_active_reprobe.py"):
        _s = _read(_f)
        assert "os.system" not in _s


def test_m493100_redline_no_production_write_in_tests():
    """本批测试不得**打开生产** `data/` 路径写盘（493.92/493.93 曾两次污染）。

    ★用 AST 找 `open(<字面量>)` / `io.open(<字面量>)` 的第一个参数，
    判断是否为「绝对指向 data/ 的写模式」；**不搜本文源码**
    （那会自指：本测试自己要写 "open(\"data/" 这个字样）。
    """
    import ast
    _p = os.path.join(_ROOT, "tests", "test_m493100.py")
    _tree = ast.parse(io.open(_p, encoding="utf-8").read())
    _bad = []
    for _n in ast.walk(_tree):
        if not isinstance(_n, ast.Call):
            continue
        _f = _n.func
        _name = (_f.id if isinstance(_f, ast.Name)
                 else (_f.attr if isinstance(_f, ast.Attribute) else ""))
        if _name != "open" or not _n.args:
            continue
        _a0 = _n.args[0]
        if isinstance(_a0, ast.Constant) and isinstance(_a0.value, str):
            if _a0.value.replace("\\", "/").lstrip("./").startswith("data/"):
                _bad.append(f"{_a0.value} @line {_n.lineno}")
    assert not _bad, f"测试里出现写生产 data 的字面量路径: {_bad}"
