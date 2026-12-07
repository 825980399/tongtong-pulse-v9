"""493.98 批 · 洞鉴 P0 六项收口（D/B/E/F/C/A）。

★全部用例用 `tmp_path` / mock，**不碰生产 data**（493.92/493.93 各污染过一次）。
"""
import io
import json
import os
import sys
import threading
import time

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


def _read(_rel: str) -> str:
    return io.open(os.path.join(_ROOT, _rel), encoding="utf-8").read()


def _reader():
    from nucleus.observability import controller_audit_reader as _r
    return _r


# ══════════════════════════════════════════════════════════════════════
# D 刀1-4：审计读侧
# ══════════════════════════════════════════════════════════════════════

def _mk_audit(tmp_path, rows):
    """在 tmp 写一份审计 JSONL，并 monkeypatch reader 的路径。"""
    _p = tmp_path / "controller_audit.log"
    with io.open(_p, "w", encoding="utf-8") as _f:
        for _r in rows:
            _f.write(json.dumps(_r, ensure_ascii=False) + "\n")
    return str(_p)


@pytest.fixture()
def patched_paths(monkeypatch, tmp_path):
    """把 reader 的 `_audit_paths` 指到 tmp。"""
    _r = _reader()
    _paths = []

    def _fake():
        return list(_paths)

    monkeypatch.setattr(_r, "_audit_paths", _fake)
    return _paths


def test_m49398_knife1_empty_file(patched_paths, tmp_path):
    """不存在的文件 ⇒ total=0 / parse_errors=0（**不是崩**）。"""
    patched_paths.append(str(tmp_path / "nope.log"))
    _s = _reader().snapshot(window_s=86400)
    assert _s["total"] == 0 and _s["total_all"] == 0
    assert _s["parse_errors"] == 0
    assert _s["last_ts"] is None, "没读到 ⇒ None，不能写 0"


def test_m49398_knife1_bad_json_counted(patched_paths, tmp_path):
    """坏 JSON ⇒ 记 `parse_errors`，不静默丢。

    注意：有效行必须带 `timestamp`（否则会被窗口过滤掉，`total` 为 0）——
    这是 reader 的**正确**行为（无时间戳的行无法归窗），不是缺陷。
    """
    _p = tmp_path / "bad.log"
    io.open(_p, "w", encoding="utf-8").write(
        json.dumps({"timestamp": time.time() - 5, "target": "https://ok/",
                    "result": "success"}) + "\nNOT-JSON\n")
    patched_paths.append(str(_p))
    _s = _reader().snapshot(window_s=86400)
    assert _s["parse_errors"] == 1
    assert _s["total"] == 1
    assert _s["total_all"] == 1, "坏行不进 total_all（只计数）"


def test_m49398_knife1_by_result_and_fake_success(patched_paths, tmp_path):
    """result 分布 + fake_success（10ms 窗口）。"""
    _now = time.time()
    _rows = [
        {"timestamp": _now - 0.05, "target": "https://a.com/x", "result": "error",
         "reason": "open_failed", "operation": "open_url", "ts_iso": "t0"},
        # 1.5ms 后 success ⇒ 假成功
        {"timestamp": _now - 0.0485, "target": "https://a.com/x", "result": "success",
         "operation": "open_url", "ts_iso": "t1"},
        # 另一个 target，20ms 后 success ⇒ **不算**（超窗口）
        {"timestamp": _now - 0.040, "target": "https://b.com/y", "result": "error",
         "reason": "open_failed", "operation": "open_url", "ts_iso": "t2"},
        {"timestamp": _now - 0.020, "target": "https://b.com/y", "result": "success",
         "operation": "open_url", "ts_iso": "t3"},
        {"timestamp": _now - 0.010, "target": "https://c.com/z", "result": "denied",
         "reason": "outbound_guard", "operation": "open_url", "ts_iso": "t4"},
    ]
    patched_paths.append(_mk_audit(tmp_path, _rows))
    _s = _reader().snapshot(window_s=86400)
    assert _s["total"] == 5
    assert _s["by_result"]["success"] == 2
    assert _s["by_result"]["error"] == 2
    assert _s["by_result"]["denied"] == 1
    assert _s["fake_success"]["count"] == 1, _s["fake_success"]
    assert _s["fake_success"]["samples"][0]["delta_ms"] < 10


def test_m49398_knife1_fake_success_window_boundary(patched_paths, tmp_path):
    """10ms 边界：恰好 10ms **算**，10.5ms **不算**（窗口是 `<=`）。"""
    _now = time.time()
    # ★493.99 刀7：**收紧后必须带 `reason=open_failed`**
    #   （只有 open_url 的 open_failed 才进假成功配对表）
    _rows = [
        {"timestamp": _now - 0.100, "target": "https://e.com/a", "result": "error",
         "reason": "open_failed", "operation": "open_url"},
        {"timestamp": _now - 0.090, "target": "https://e.com/a", "result": "success",
         "operation": "open_url"},          # Δ=10.0ms ⇒ 算
        {"timestamp": _now - 0.080, "target": "https://f.com/b", "result": "error",
         "reason": "open_failed", "operation": "open_url"},
        {"timestamp": _now - 0.0695, "target": "https://f.com/b", "result": "success",
         "operation": "open_url"},          # Δ=10.5ms ⇒ 不算
    ]
    patched_paths.append(_mk_audit(tmp_path, _rows))
    _s = _reader().snapshot(window_s=86400)
    assert _s["fake_success"]["count"] == 1, _s["fake_success"]


def test_m49398_knife1_window_filter(patched_paths, tmp_path):
    """窗口外的行不计入 `total`，但计入 `total_all`。"""
    _now = time.time()
    _rows = [
        {"timestamp": _now - 7200, "target": "https://old.com/", "result": "success",
         "operation": "open_url"},
        {"timestamp": _now - 10, "target": "https://new.com/", "result": "success",
         "operation": "open_url"},
    ]
    patched_paths.append(_mk_audit(tmp_path, _rows))
    _s = _reader().snapshot(window_s=3600)
    assert _s["total"] == 1
    assert _s["total_all"] == 2


def test_m49398_knife1_two_files_sorted(patched_paths, tmp_path):
    """`.log` + `.1` 合并后按 timestamp 排序（`.1` 更旧）。"""
    _now = time.time()
    _new = tmp_path / "controller_audit.log"
    io.open(_new, "w", encoding="utf-8").write(json.dumps(
        {"timestamp": _now - 10, "target": "https://new/", "result": "success"}) + "\n")
    _old = tmp_path / "controller_audit.log.1"
    io.open(_old, "w", encoding="utf-8").write(json.dumps(
        {"timestamp": _now - 100, "target": "https://old/", "result": "error"}) + "\n")
    patched_paths.extend([str(_new), str(_old)])
    _s = _reader().snapshot(window_s=86400)
    assert _s["total"] == 2
    assert _s["first_ts"] < _s["last_ts"]


def test_m49398_knife1_ssrf_stats_none_not_zero(patched_paths, tmp_path, monkeypatch):
    """`ssrf_block_stats()` 取不到 ⇒ **None**（不写 0）。"""
    patched_paths.append(_mk_audit(tmp_path, []))
    import nucleus.ssrf_guard as _g
    monkeypatch.delattr(_g, "ssrf_block_stats", raising=False)
    _s = _reader().snapshot(window_s=3600)
    assert _s["ssrf_block_stats"] is None


def test_m49398_knife3_alert_fake_success_is_error(patched_paths, tmp_path):
    """fake_success>0 ⇒ **ERROR** 级告警。"""
    _now = time.time()
    # ★493.99 刀7：配对表要求 `operation=open_url` + `reason=open_failed`
    _rows = [
        {"timestamp": _now - 0.05, "target": "https://a.com/x", "result": "error",
         "reason": "open_failed", "operation": "open_url"},
        {"timestamp": _now - 0.048, "target": "https://a.com/x",
         "result": "success", "operation": "open_url"},
    ]
    patched_paths.append(_mk_audit(tmp_path, _rows))
    _alerts = _reader().check_alerts(window_s=86400)
    _codes = {a["code"]: a["level"] for a in _alerts}
    assert _codes.get("audit_fake_success") == "ERROR", _alerts


def test_m49398_knife3_min_sample_gate(patched_paths, tmp_path):
    """样本 < 20 ⇒ **不触发** denied_spike（避免 3 条里 2 条就报警）。"""
    _now = time.time()
    _rows = [{"timestamp": _now - i, "target": f"https://x{i}.com/",
              "result": "denied", "reason": "outbound_guard"} for i in range(5)]
    patched_paths.append(_mk_audit(tmp_path, _rows))
    _alerts = _reader().check_alerts(window_s=86400, min_sample=20)
    assert not any(a["code"] == "audit_denied_spike" for a in _alerts), _alerts
    # 样本够 + 占比高 ⇒ 触发
    _rows2 = [{"timestamp": _now - i, "target": f"https://y{i}.com/",
               "result": "denied", "reason": "outbound_guard"} for i in range(25)]
    patched_paths.clear()
    patched_paths.append(_mk_audit(tmp_path, _rows2))
    _a2 = _reader().check_alerts(window_s=86400, min_sample=20)
    assert any(a["code"] == "audit_denied_spike" for a in _a2), _a2


def test_m49398_knife2_health_summary_small(patched_paths, tmp_path):
    """health 瘦身版 < 2KB，且**不含整行**。"""
    _now = time.time()
    _rows = [{"timestamp": _now - i, "target": "https://a.com/very/long/path?" + "x" * 200,
              "result": "denied", "reason": "outbound_guard",
              "detail": "DNS/公网校验拒绝: 无法解析主机: a.com"} for i in range(30)]
    patched_paths.append(_mk_audit(tmp_path, _rows))
    _h = _reader().health_summary(window_s=86400)
    _b = len(json.dumps(_h, ensure_ascii=False).encode())
    assert _b < 2048, _b
    assert "samples" not in json.dumps(_h, ensure_ascii=False)


# ══════════════════════════════════════════════════════════════════════
# B 刀5-7：单终态 + Edge + partial
# ══════════════════════════════════════════════════════════════════════

def test_m49398_knife5_single_terminal_source():
    """源码：失败分支必须**立即 return**（不得继续写 success）。"""
    _s = _read("organs/motor/PulseController.py")
    _i = _s.find('detail="open_browser_failed",')
    assert _i > 0
    # 493.104 刀4 在 error 审计与 return 之间补了 partial 审计，窗口由 1200 放宽到 2000
    _seg = _s[_i:_i + 2000]
    assert "return {" in _seg, "失败分支必须 return"
    assert '"partial" if _content else "error"' in _seg


def test_m49398_knife5_switch_default_on():
    import config
    assert config.M49397_OPEN_URL_TERMINAL_ONLY is True


def test_m49398_knife6_browser_path_is_edge():
    """两个 browser_path 都指向 Edge，且**实际存在**。"""
    import config
    for _p in (config.CONTROLLER_PERMISSION.get("preferred_browser_path"),
               config.HEADLESS_BROWSER.get("browser_path")):
        assert _p, "路径不能为空"
        assert "msedge.exe" in _p.lower(), _p
        assert os.path.isfile(_p), f"路径不存在: {_p}"


def test_m49398_knife7_is_success_partial_false():
    from organs.motor.PulseController import has_content, is_success
    assert is_success("success") is True
    assert is_success("partial") is False, "partial 不得当成功"
    assert is_success("error") is False and is_success("blocked") is False


def test_m49398_knife7_has_content():
    from organs.motor.PulseController import has_content
    assert has_content({"status": "partial", "content": "x"}) is True
    assert has_content({"status": "partial", "content": ""}) is False
    assert has_content({"status": "error", "content": "x"}) is False


# ══════════════════════════════════════════════════════════════════════
# E/F 刀8-12：国际搜索 / DNS / 肺预算 / 分类
# ══════════════════════════════════════════════════════════════════════

def test_m49398_knife8_international_search_removed():
    import config
    assert config.ENABLE_INTERNATIONAL_SEARCH is False
    assert config.CONTROLLER_PERMISSION.get("search_urls_international") == []
    assert config.HEADLESS_BROWSER.get("search_engines_international") == []
    # domestic 未动
    assert config.HEADLESS_BROWSER.get("search_engines_domestic")


def test_m49398_knife9_dns_cache_hit():
    """同 host 第二次走缓存（耗时应大幅下降）。"""
    import nucleus.ssrf_guard as _g
    _g.reset_dns_cache_for_tests()
    _t0 = time.time()
    _r1 = _g.is_safe_http_url("https://www.baidu.com/")
    _d1 = time.time() - _t0
    _t0 = time.time()
    _r2 = _g.is_safe_http_url("https://www.baidu.com/")
    _d2 = time.time() - _t0
    assert _r1[0] is True and _r2[0] is True
    assert _d2 < max(_d1, 0.001) or _d2 < 0.01, f"缓存未生效 d1={_d1:.3f} d2={_d2:.4f}"


def test_m49398_knife9_reason_subdivided():
    """reason 必须**细分**（dns_unresolved / private_ip / dns_timeout / dns_circuit_open）。

    ★493.99：本机 DNS 对 `.invalid` 有时**超时**（3s 后 `dns_timeout`）而非立即
    NXDOMAIN（`dns_unresolved`）——两者都是 DNS 类，测试接受任一，但**必须**
    是这两个细分值之一（不能退回旧的笼统「无法解析主机」）。
    """
    import nucleus.ssrf_guard as _g
    _g.reset_dns_cache_for_tests()
    _ok, _why = _g.is_safe_http_url("https://no-such-host-49398.invalid/")
    assert _ok is False, _why
    assert _why.startswith("dns_unresolved") or _why.startswith("dns_timeout"), _why


def test_m49398_knife9_dns_stats_exposed():
    import nucleus.ssrf_guard as _g
    _st = _g.m49398_dns_stats()
    for _k in ("enabled", "timeout_s", "ttl_s", "fail_threshold",
               "cache_entries", "circuit_open_hosts"):
        assert _k in _st
    assert _st["timeout_s"] > 0 and _st["ttl_s"] > 0


def test_m49398_knife11_lung_budget_config():
    import config
    assert float(config.LUNG_TOTAL_CALL_BUDGET_S) == 20.0
    assert float(config.LUNG_LOCK_HOLD_WARN_S) == 5.0
    # 493.149（75ad4990，2026-11-28）小林拍板开启（肺总预算止血），非影子
    assert config.ENABLE_M49397_LUNG_TOTAL_BUDGET is True, (
        "493.149 75ad4990 小林拍板开启（肺总预算止血），非影子")


def test_m49398_knife11_budget_wired():
    _s = _read("organs/body/PulseLung.py")
    assert "_m49398_deadline" in _s
    assert "_m49398_budget_shadow_hits" in _s
    assert "lung_total_budget_exceeded" in _s


def test_m49398_knife12_classify_six_kinds():
    from organs.body.PulseLung import m49398_classify_error as C
    _cases = [
        ("gaierror: [Errno 11001] getaddrinfo failed", "dns_error"),
        ("HTTP 401 Unauthorized", "auth_error"),
        ("insufficient_quota", "arrearage"),
        ("Read timed out", "timeout"),
        ("HTTP 503 Bad Gateway", "http_5xx"),
        ("weird thing", "other"),
    ]
    for _t, _e in _cases:
        assert C(_t) == _e, (_t, C(_t), _e)


# ══════════════════════════════════════════════════════════════════════
# C 刀13-16：拆门闩
# ══════════════════════════════════════════════════════════════════════

def _ctl(monkeypatch, **over):
    import config
    from organs.motor.PulseController import PulseController
    _c = PulseController.__new__(PulseController)
    _c._permission_config = dict(config.CONTROLLER_PERMISSION)
    _c._permission_config.update(over)
    _c._log = lambda *a, **k: None
    return _c


def test_m49398_knife13_launch_app_blocked_by_default(monkeypatch):
    import config
    assert config.CONTROLLER_PERMISSION.get("desktop_launch_enabled") is False
    _c = _ctl(monkeypatch)
    assert _c._check_permission("launch_app", "notepad.exe") is False


def test_m49398_knife13_open_url_not_gated(monkeypatch):
    """★核心：`desktop_control_enabled=False` 时 open_url **仍放行**（门闩已拆）。"""
    _c = _ctl(monkeypatch, desktop_control_enabled=False)
    assert _c._check_permission("open_url", "https://www.baidu.com/") is True
    assert _c._check_permission("read_file", "D:/x.md") is True


def test_m49398_knife14_both_keys_present():
    import config
    _p = config.CONTROLLER_PERMISSION
    assert _p.get("desktop_control_enabled") is True, "兼容键保持 True"
    assert _p.get("desktop_launch_enabled") is False, "真实 GUI 开关默认关"


def test_m49398_knife15_device_manager_effective(monkeypatch):
    """DeviceManager 与 controller 算出的 effective 值**一致**。"""
    from organs.core.PulseDeviceManager import PulseDeviceManager as D
    from organs.motor.PulseController import PulseController as C
    _c = C.__new__(C)
    _c._log = lambda *a, **k: None
    _c._load_permission_config()
    _eff = _c.get_effective_permission_config()
    _d = D.__new__(D)
    _d.load_permission_config()
    for _k in ("desktop_control_enabled", "desktop_launch_enabled"):
        assert _eff.get(_k) == _d._permission_config.get(_k), _k


def test_m49398_knife15_caps_has_launch_bit():
    _s = _read("organs/core/PulseDeviceManager.py")
    assert 'caps["desktop.launch.enabled"]' in _s


# ══════════════════════════════════════════════════════════════════════
# A 刀17-21：进化口径
# ══════════════════════════════════════════════════════════════════════

def test_m49398_knife17_funnel_new_fields(tmp_path):
    import nucleus.evolution.repair_funnel as F
    _ok = F.note({"processed": 13, "local_eligible": 0, "local_generated": 0,
                  "llm_attempted": 3, "repaired": 0, "eligible_found": 0,
                  "no_eligible_round": 1}, root=str(tmp_path), now=1795000000.0)
    assert _ok is True
    _row = json.loads(
        io.open(F.funnel_path(str(tmp_path)), encoding="utf-8")
        .read().strip().splitlines()[-1])
    for _k in ("local_eligible", "local_generated", "local_verified",
               "llm_attempted", "llm_verified", "submitted_to_approval",
               "repaired", "eligible_found", "no_eligible_round"):
        assert _k in _row, f"缺字段 {_k}"
    assert _row["llm_attempted"] == 3
    # 旧字段仍在
    assert "processed" in _row and "submitted" in _row


def test_m49398_knife18_llm_counters():
    from nucleus.reasoning.SafeEvolutionExecutor import (
        m49398_bump_llm as B,
        m49398_llm_stats as S,
    )
    S(reset=True)
    B("attempted")
    B("attempted")
    B("verified")
    _st = S()
    assert _st["attempted"] == 2 and _st["verified"] == 1
    S(reset=True)


def test_m49398_knife19_all_business_round_no_streak(tmp_path):
    """★核心：18:57 型轮次（found=13 全 business）⇒ `zero_streak` **不增**。"""
    from nucleus.evolution.PatchAutoApprover import EvolutionEffectivenessMonitor as M
    _m = M(base_dir=str(tmp_path))
    _r = _m.record_round(13, 0, eligible_found=0)
    assert _m._zero_streak == 0, "全 business 不得累加 zero_streak"
    assert getattr(_m, "_no_eligible_round", 0) == 1
    assert _r["eligible_found"] == 0
    # 再来一轮仍不增
    _m.record_round(13, 0, eligible_found=0)
    assert _m._zero_streak == 0
    assert getattr(_m, "_no_eligible_round", 0) == 2


def test_m49398_knife19_eligible_but_not_fixed_does_streak(tmp_path):
    """有 eligible 但没修成 ⇒ `zero_streak` 正常递增（这是「修不动」）。"""
    from nucleus.evolution.PatchAutoApprover import EvolutionEffectivenessMonitor as M
    _m = M(base_dir=str(tmp_path))
    _m.record_round(13, 0, eligible_found=5)
    assert _m._zero_streak == 1


def test_m49398_knife19_double_write(tmp_path):
    """双写：`fix_rate`（分母 found）与 `eligible_fix_rate`（分母 eligible）都在。"""
    from nucleus.evolution.PatchAutoApprover import EvolutionEffectivenessMonitor as M
    _m = M(base_dir=str(tmp_path))
    _r = _m.record_round(10, 3, eligible_found=5)
    assert _r["fix_rate"] == 0.3
    assert _r["eligible_fix_rate"] == 0.6


def test_m49398_knife20_business_excluded():
    from nucleus.reasoning.SafeEvolutionExecutor import (
        _LOCAL_FIXABLE_TYPES as L,
        m49398_is_code_fixable as F,
    )
    assert len(L) == 13, "13 类既有内容不得改"
    for _t in ("business_empty_aggregate", "business_empty_index",
               "business_duplicate_side_effect", "growth_need"):
        assert F(_t) is False, _t
    assert F("business_empty_whatever") is False, "前缀兜底"
    assert F("silent_exception") is True


def test_m49398_knife21_ledger_quality(tmp_path, monkeypatch):
    """★493.119 刀4 后：**账本不可读 ⇒ 回退 `_rounds` 自报口径**（本用例正验回退分支）。

    `patch_history.json` 的路径来自**模块级 `_project_root()`**，不是 `base_dir`
    ⇒ 必须把 `_project_root` 一起指到 tmp，否则会读到生产的 98 条账本
    （493.109 补刀1 已踩过同一个坑）。
    """
    from nucleus.evolution import PatchAutoApprover as _pa_mod
    monkeypatch.setattr(_pa_mod, "_project_root", lambda: str(tmp_path))
    _m = _pa_mod.EvolutionEffectivenessMonitor(base_dir=str(tmp_path))
    _m.record_round(13, 0, eligible_found=0)
    _m.record_round(10, 3, eligible_found=5)
    _st = _m.get_stats()
    _q = _st["ledger_quality"]
    assert _q["applied_total"] == 3
    assert _q["eligible_total"] == 5
    assert _q["quality_on_applied"] == 0.6
    assert _q["problem_fixed_true"] is None, "账本不可读 ⇒ None，不编造"
    assert str(_q.get("source", "")).startswith("rounds_autoreport"), \
        "无 patch_history ⇒ 必须标明回退口径（493.119 刀4）"
    # 两栏独立
    assert "avg_fix_rate" in _st and "ledger_quality" in _st


# ══════════════════════════════════════════════════════════════════════
# 红线：不动 B0/B1/B3 已接线键
# ══════════════════════════════════════════════════════════════════════

def test_m49398_redline_b0_b3_keys_untouched():
    import config
    _p = config.CONTROLLER_PERMISSION
    for _k in ("url_whitelist", "url_blacklist", "audit_log_path"):
        assert _k in _p, _k
    assert _p["url_whitelist"], "B1 的 5 域起步集不该被清空"
    assert _p["read_whitelist"] == [], "read_whitelist 仍空"


def test_m49398_redline_audit_write_side_untouched():
    """D 只读：`_write_audit` / 4MB 轮转不得被改。"""
    _s = _read("organs/motor/PulseController.py")
    assert "def _write_audit" in _s
    assert "M49394_AUDIT_MAX_BYTES = 4 * 1024 * 1024" in _s
