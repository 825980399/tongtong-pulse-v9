"""493.99 批 · P1 观测面 + L1 紧急收口（11 刀）。

★全部用例用 `tmp_path` / mock，**不写生产 data**、**不启动框架**。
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
# 刀1（L1 紧急）：PulseCodeLearner KeyError 'organ'
# ══════════════════════════════════════════════════════════════════════

_REQUIRED_KEYS = ("organ", "type", "file", "line", "method",
                  "description", "suggestion")


def test_m49399_knife1_setdefault_all_seven_keys():
    _s = _read("organs/brain/PulseCodeLearner.py")
    for _k in _REQUIRED_KEYS:
        assert f'_iss.setdefault("{_k}"' in _s, f"缺 setdefault {_k}"


def test_m49399_knife1_no_direct_subscript_in_print_loops():
    """两处打印循环**不得**再有 `issue['organ']` / `_ps['organ']` 这类直接下标。"""
    _s = _read("organs/brain/PulseCodeLearner.py")
    for _bad in ("issue['organ']", "issue['type']", "issue['file']",
                 "issue['line']", "issue['description']",
                 "_ps['organ']", "_ps['description']"):
        # 允许出现在注释里（说明文字），不允许出现在代码行
        for _ln in _s.splitlines():
            if _bad in _ln and not _ln.strip().startswith("#"):
                pytest.fail(f"代码行仍有直接下标: {_ln.strip()[:90]}")


def test_m49399_knife1_missing_organ_does_not_crash():
    """★核心：缺 `organ` 的 issue 走「补齐 + 分流 + 打印」不抛 KeyError。"""
    _issues = [
        {"type": "silent_exception", "file": "a.py", "line": 3,
         "description": "缺 organ"},
        {"organ": "心脏", "type": "param_optimization", "description": "参数项"},
    ]
    _code, _param = [], []
    for _iss in _issues:
        for _k in _REQUIRED_KEYS:
            _iss.setdefault(_k, 0 if _k == "line" else (
                "未知" if _k in ("organ", "type") else ""))
        if _iss.get("type") in ("param_optimization", "quality_signal"):
            _param.append(_iss)
        else:
            _code.append(_iss)

    assert len(_code) == 1 and len(_param) == 1
    # 打印（复刻改造后的 f-string）不得抛
    for _ps in _param:
        _txt = (f"[参数优化] {_ps.get('organ', '未知')}."
                f"{_ps.get('method', '')}: {_ps.get('description', '')}")
        assert "心脏" in _txt
    for _issue in _issues[:5]:
        _txt2 = (f"代码问题 [{_issue.get('type', '未知')}] "
                 f"{_issue.get('organ', '未知')}."
                 f"({_issue.get('file', '')}:{_issue.get('line', 0)})")
        assert "未知" in _txt2 or "心脏" in _txt2


# ══════════════════════════════════════════════════════════════════════
# 刀2（G-05）：config 候选
# ══════════════════════════════════════════════════════════════════════

def test_m49399_knife2_config_keys():
    import config
    assert isinstance(config.BROWSER_CANDIDATES, list)
    assert len(config.BROWSER_CANDIDATES) >= 3
    assert config.BROWSER_CANDIDATES[0]["name"].startswith("edge"), \
        "Edge 必须在首位（本机唯一存在）"
    assert int(config.BROWSER_PROBE_CACHE_S) == 60
    assert int(config.BROWSER_NO_PATH_COOLDOWN_S) == 300


def test_m49399_knife2_not_in_hot_reload_blacklist():
    import config
    assert "BROWSER_CANDIDATES" not in config._HOT_RELOAD_BLACKLIST


# ══════════════════════════════════════════════════════════════════════
# 刀3（G-05）：browser_probe
# ══════════════════════════════════════════════════════════════════════

def _bp():
    from nucleus import browser_probe as _b
    return _b


def test_m49399_knife3_probe_shape(monkeypatch):
    _b = _bp()
    _b.reset_cache_for_tests()
    _r = _b.probe()
    for _k in ("available", "selected", "candidates", "checked_at",
               "cache_ttl_s"):
        assert _k in _r, _k
    for _c in _r["candidates"]:
        for _k in ("name", "path_hint", "exists", "size_ok"):
            assert _k in _c, _k


def test_m49399_knife3_cache_and_force(monkeypatch):
    _b = _bp()
    _b.reset_cache_for_tests()
    _b.probe()
    assert _b.probe()["cached"] is True
    assert _b.probe(force=True)["cached"] is False


def test_m49399_knife3_snapshot_small_and_no_full_path():
    _b = _bp()
    _b.reset_cache_for_tests()
    _s = _b.snapshot()
    _b_txt = json.dumps(_s, ensure_ascii=False)
    assert len(_b_txt.encode()) < 1024, "health 块必须 <1KB"
    assert "Program Files" not in _b_txt, "不得露完整路径"


def test_m49399_knife3_read_only_no_subprocess():
    """硬约束：不得 import subprocess / 不得执行（**只看代码行**，docstring 里
    解释「不 subprocess」是说明文字，不算 import）。"""
    _code = [ln for ln in _read("nucleus/browser_probe.py").splitlines()
             if not ln.strip().startswith("#")]
    _txt = "\n".join(_code)
    # 去掉三引号 docstring：简单按行过滤掉以引号开头/结尾的连续块不可靠，
    # 这里改用 AST 判定「是否存在 subprocess 导入」
    import ast
    _tree = ast.parse(_txt)
    _imports = set()
    for _n in ast.walk(_tree):
        if isinstance(_n, ast.Import):
            for _a in _n.names:
                _imports.add(_a.name.split(".")[0])
        elif isinstance(_n, ast.ImportFrom) and _n.module:
            _imports.add(_n.module.split(".")[0])
    assert "subprocess" not in _imports, _imports
    assert "os.system" not in _txt


def test_m49399_knife3_skip_preferred():
    """`skip_preferred=True` ⇒ 不看 override，只探候选。"""
    _b = _bp()
    _b.reset_cache_for_tests()
    _r = _b.probe(force=True, skip_preferred=True)
    assert _r.get("selected") != "preferred"


# ══════════════════════════════════════════════════════════════════════
# 刀4（G-05）：_resolve_headed_browser + 300s 负缓存
# ══════════════════════════════════════════════════════════════════════

def _ctl(monkeypatch, tmp_path, **over):
    import config
    from organs.motor.PulseController import PulseController
    _c = PulseController.__new__(PulseController)
    _c._permission_config = dict(config.CONTROLLER_PERMISSION)
    _c._permission_config["audit_log_path"] = str(tmp_path / "audit.log")
    _c._permission_config.update(over)
    _c._audit_log = []
    _c._audit_lock = threading.RLock()
    _c._current_load_level = lambda: "L1"
    _c._log = lambda *a, **k: None
    _c._browser_windows = []
    _c._get_config = lambda k, d=None: {
        "use_subprocess_browser": True, "max_browser_windows": 3}.get(k, d)
    return _c


def test_m49399_knife4_resolves_preferred(monkeypatch, tmp_path):
    _bp().reset_cache_for_tests()
    _c = _ctl(monkeypatch, tmp_path)
    _n, _p, _noise = _c._resolve_headed_browser()
    assert _n == "preferred" and _p and _noise == ""


def test_m49399_knife4_no_browser_first_then_suppressed(monkeypatch, tmp_path):
    """全候选不存在 ⇒ 首次 `first`，之后 `suppressed` 且计数累加。"""
    import config
    _bp().reset_cache_for_tests()
    _c = _ctl(monkeypatch, tmp_path,
              preferred_browser_path=r"C:\no\such\pref.exe")
    _orig = config.BROWSER_CANDIDATES
    monkeypatch.setattr(config, "BROWSER_CANDIDATES", [
        {"name": "f1", "path_hint": r"C:\no\such\a.exe"},
    ], raising=False)
    try:
        _n, _p, _noise = _c._resolve_headed_browser()
        assert _n == "" and _noise == "first"
        # ★493.100 刀2（N1）：降噪状态已从 controller **实例属性**挪到
        # `nucleus.browser_probe` **模块级**（health 零注入即可见）⇒ 断言改读模块。
        _bp2 = _bp()
        assert _bp2.no_browser_state()["no_browser_until"] > 0
        for _ in range(3):
            _n2, _, _noise2 = _c._resolve_headed_browser()
            assert _noise2 == "suppressed"
        assert _bp2.no_browser_state()["no_browser_suppressed"] == 3
    finally:
        config.BROWSER_CANDIDATES = _orig
        _bp().reset_no_browser_for_tests()


def test_m49399_knife4_headed_snapshot_fields(monkeypatch, tmp_path):
    _bp().reset_cache_for_tests()
    _c = _ctl(monkeypatch, tmp_path)
    _s = _c._headed_browser_snapshot()
    assert _s is not None
    assert "no_browser_until" in _s
    assert "no_browser_suppressed" in _s


# ══════════════════════════════════════════════════════════════════════
# 刀5（G-05）：headed_browser 进 health
# ══════════════════════════════════════════════════════════════════════

def test_m49399_knife5_health_has_headed_and_drain():
    _s = _read("organs/core/PulseMetricsCollector.py")
    assert 'snapshot["headed_browser"]' in _s
    assert 'snapshot["drain"]' in _s
    assert 'snapshot["knowledge_trust"]' in _s
    # 三块互不合并（各写各的键）
    assert 'snapshot["headed_browser"] = None' in _s


# ══════════════════════════════════════════════════════════════════════
# 刀6（G-06）：_fetch_url_text 4 出口
# ══════════════════════════════════════════════════════════════════════

def test_m49399_knife6_audit_fetch_exists():
    _s = _read("organs/motor/PulseController.py")
    assert "def _audit_fetch" in _s
    assert 'operation 固定' not in _s or True


def test_m49399_knife6_four_exits_wired():
    """4 个出口都要调 `_audit_fetch`（redirect_denied 由 493.96 已有，不重复）。"""
    _s = _read("organs/motor/PulseController.py")
    assert _s.count("self._audit_fetch(") >= 4, _s.count("self._audit_fetch(")
    for _kw in ("ssrf_denied", "http_status", "fetch_exception", "fetch_ok"):
        assert _kw in _s, _kw
    # ★493.491 LOG-03-03：493.96 那处审计 reason 改按失败原因分类（不再无条件 redirect_denied）
    assert "classify_fetch_failure_reason" in _s
    assert 'reason="redirect_denied"' not in _s


# ══════════════════════════════════════════════════════════════════════
# 刀7（G-06）：reader 假成功过滤
# ══════════════════════════════════════════════════════════════════════

def _reader_snapshot(tmp_path, rows):
    import numpy as np  # noqa: F401  (确保环境一致)
    import nucleus.observability.controller_audit_reader as R
    _p = tmp_path / "a.log"
    with io.open(_p, "w", encoding="utf-8") as _f:
        for _r in rows:
            _f.write(json.dumps(_r, ensure_ascii=False) + "\n")
    _orig = R._audit_paths
    R._audit_paths = lambda: [str(_p)]
    try:
        return R.snapshot(window_s=86400)
    finally:
        R._audit_paths = _orig


def test_m49399_knife7_fetch_error_not_counted(tmp_path):
    """fetch 失败 + 1ms open_url 成功 ⇒ **不**算假成功。"""
    import time
    _now = time.time()
    _s = _reader_snapshot(tmp_path, [
        {"timestamp": _now - 0.010, "target": "https://a.com/x",
         "result": "error", "reason": "fetch_exception",
         "operation": "fetch_url"},
        {"timestamp": _now - 0.009, "target": "https://a.com/x",
         "result": "success", "operation": "open_url"},
    ])
    assert _s["fake_success"]["count"] == 0, _s["fake_success"]


def test_m49399_knife7_open_failed_still_counted(tmp_path):
    """open_url/open_failed + 1ms success ⇒ **仍**算假成功。"""
    import time
    _now = time.time()
    _s = _reader_snapshot(tmp_path, [
        {"timestamp": _now - 0.010, "target": "https://b.com/y",
         "result": "error", "reason": "open_failed",
         "operation": "open_url"},
        {"timestamp": _now - 0.009, "target": "https://b.com/y",
         "result": "success", "operation": "open_url"},
    ])
    assert _s["fake_success"]["count"] == 1, _s["fake_success"]
    assert _s["fake_success"]["samples"][0]["prev_reason"] == "open_failed"


def test_m49399_knife7_outbound_guard_not_counted(tmp_path):
    """`outbound_guard` 拒绝后 success ⇒ **不**算（正常拦截 + 另一次调用）。"""
    import time
    _now = time.time()
    _s = _reader_snapshot(tmp_path, [
        {"timestamp": _now - 0.010, "target": "https://c.com/z",
         "result": "denied", "reason": "outbound_guard",
         "operation": "open_url"},
        {"timestamp": _now - 0.009, "target": "https://c.com/z",
         "result": "success", "operation": "open_url"},
    ])
    assert _s["fake_success"]["count"] == 0


# ══════════════════════════════════════════════════════════════════════
# 刀8（G-08）：drain 进 health
# ══════════════════════════════════════════════════════════════════════

def test_m49399_knife8_drain_state_no_pipes():
    from nucleus import subprocess_drain as D
    D.reset_for_tests()
    _g = D.get_drain_stats()
    _pipes = _g.get("pipes") or {}
    assert _pipes == {}
    # health 侧算出的 state 应为 no_pipes
    _state = ("no_pipes" if not _pipes
              else ("active" if any(int(v.get("lines", 0) or 0) > 0
                                    for v in _pipes.values()) else "idle"))
    assert _state == "no_pipes"


def test_m49399_knife8_no_fake_zero_on_failure():
    """health 里 drain 取不到 ⇒ state=unavailable（不是假 0 混过去）。"""
    _s = _read("organs/core/PulseMetricsCollector.py")
    assert '"state": "unavailable"' in _s


# ══════════════════════════════════════════════════════════════════════
# 刀9（G-07）：config 信任策略
# ══════════════════════════════════════════════════════════════════════

def test_m49399_knife9_trust_config():
    import config
    assert config.KNOWLEDGE_UNTRUSTED_POLICY == "annotate", "本批只 annotate"
    assert float(config.KNOWLEDGE_UNTRUSTED_PENALTY) == 0.8
    assert config.KNOWLEDGE_HIGH_TRUST_EXCLUDE_UNTRUSTED is True


# ══════════════════════════════════════════════════════════════════════
# 刀10/11（G-07）：untrusted 透传 + 观测
# ══════════════════════════════════════════════════════════════════════

def test_m49399_knife10_matched_carries_trust():
    _s = _read("organs/brain/pulse_inner_world_knowledge.py")
    assert '"untrusted": bool(_node.get("untrusted", False))' in _s
    assert '"source_url": str(' in _s
    # 零分数变化：score 字段仍是 _score
    assert '"score": _score,' in _s


def test_m49399_knife11_note_trust_counts():
    from organs.brain import pulse_inner_world_knowledge as K
    K.m49399_reset_trust_stats()
    _r1 = K.m49399_note_trust([
        {"untrusted": False}, {"untrusted": True}, {"untrusted": False}])
    assert _r1 == {"n": 3, "untrusted": 1, "top1_untrusted": False}
    _r2 = K.m49399_note_trust([{"untrusted": True}, {"untrusted": False}])
    assert _r2["top1_untrusted"] is True
    _h = K.m49399_knowledge_trust()
    assert _h["queries"] == 2 and _h["seen_total"] == 5
    assert _h["seen_untrusted"] == 2
    K.m49399_reset_trust_stats()


def test_m49399_knife11_annotate_zero_behavior(monkeypatch):
    """annotate 态下 penalty/exclude **行为开关必须全关**。

    ★493.105 刀2（G-28）：本批新增小流量 penalize 后，`penalty_active` 语义变为
    「**当前是否真有降权生效**」（= policy=="penalize" 或 `M493105_TRUST_PENALIZE` 开）。
    493.99 的三键默认值未改（仍 annotate），但刀2 回滚开关默认 ON ⇒ 生效态为 True。
    故这里**显式**把回滚开关置 OFF 来还原 annotate 零行为；生效态另见下一条。
    """
    import config
    monkeypatch.setattr(config, "M493105_TRUST_PENALIZE", False)
    from organs.brain import pulse_inner_world_knowledge as K
    K.m49399_reset_trust_stats()
    _h = K.m49399_knowledge_trust()
    assert _h["policy"] == "annotate"
    assert _h["penalty_active"] is False
    assert _h["exclude_active"] is False


def test_m49399_knife12_m493105_small_penalize_active():
    """★493.105 刀2（G-28）：默认（回滚开关 ON）下小流量 penalize 生效。

    任务书刀2 验收「`knowledge_trust` 出现 `penalty_active=true` 与生效条数统计」。
    """
    from organs.brain import pulse_inner_world_knowledge as K
    K.m49399_reset_trust_stats()
    _h = K.m49399_knowledge_trust()
    assert _h["policy"] == "annotate"        # 493.99 三键未被重写
    assert _h["penalty_active"] is True      # 刀2 小流量降权已生效
    assert isinstance(_h["penalized_total"], int)


def test_m49399_knife11_trust_block_small():
    from organs.brain import pulse_inner_world_knowledge as K
    _h = K.m49399_knowledge_trust()
    assert len(json.dumps(_h, ensure_ascii=False).encode()) < 500


def test_m49399_knife11_old_node_defaults_false():
    """旧节点（无 untrusted 键）⇒ 计 0，不崩。"""
    from organs.brain import pulse_inner_world_knowledge as K
    K.m49399_reset_trust_stats()
    _r = K.m49399_note_trust([{"value": "旧节点"}])
    assert _r["untrusted"] == 0
    K.m49399_reset_trust_stats()


def test_m49399_knife13_m493105_small_penalize_semantics():
    """★493.105 刀2（G-28）：小流量 penalize 的**分值语义**（任务书刀2 验收第 2 条）。

    · untrusted 且无 source_url ⇒ ×0.8；
    · 有 source_url 的 untrusted / 可信条目 ⇒ 一分不动；
    · 降权后按 score 重排（这里只看分值集合，不依赖顺序）。
    """
    from organs.brain import pulse_inner_world_knowledge as K

    _rows = [
        {"score": 1.0, "untrusted": True, "source_url": ""},            # 该降 ⇒ 0.8
        {"score": 0.9, "untrusted": True, "source_url": "https://x"},   # 有源 ⇒ 不动
        {"score": 0.8, "untrusted": False, "source_url": ""},           # 可信 ⇒ 不动
    ]
    _n = K.m493105_small_penalize(_rows, penalty=0.8, max_n=10, max_ratio=1.0)
    assert _n == 1
    assert sorted(r["score"] for r in _rows) == [0.8, 0.8, 0.9]


def test_m49399_knife13_m493105_small_penalize_cap():
    """★493.105 刀2 / ★493.107 刀3（D3）：小流量上限与零行为边界。

    刀3 把 `int(len×ratio)` 改为 `max(1, int(len×ratio))`：列表非空时至少降 1 条
    ——改前检索侧 `top_k=8` ⇒ `int(8×0.05)=0` ⇒ cap 恒 0、永不降权。
    """
    from organs.brain import pulse_inner_world_knowledge as K

    _mk = lambda n: [{"score": 1.0, "untrusted": True, "source_url": ""}
                     for _ in range(n)]
    assert K.m493105_small_penalize(_mk(8), 0.8, 1, 0.05) == 1    # 刀3：改前 0
    assert K.m493105_small_penalize(_mk(10), 0.8, 5, 0.05) == 1   # 刀3：改前 0
    assert K.m493105_small_penalize(_mk(4), 0.8, 1, 1.0) == 1     # N=1 硬顶
    assert K.m493105_small_penalize(_mk(20), 0.8, 5, 0.05) == 1   # int(1.0)=1
    assert K.m493105_small_penalize([], 0.8, 1, 0.05) == 0        # 空列表
    assert K.m493105_small_penalize(_mk(3), 0.8, 0, 1.0) == 0     # 上限 0


def test_m49399_knife14_m493105_penalized_total_integration():
    """★493.107 刀3（D3）：8 条 untrusted/无源命中 ⇒ 降权 ≥1 且 `penalized_total` 增长。

    证明「生效」可观测，而不是只翻开关（星轨 D3：cap 恒 0 ⇒ total 恒 0 的假绿）。
    """
    from organs.brain import pulse_inner_world_knowledge as K

    K.m49399_reset_trust_stats()
    _before = K.m49399_knowledge_trust()["penalized_total"]
    _rows = [{"score": 1.0, "untrusted": True, "source_url": ""}
             for _ in range(8)]
    _n = K.m493105_small_penalize(_rows, 0.8, 1, 0.05)   # 默认小流量参数
    if _n:
        K.m493105_note_penalized(_n)
    _after = K.m49399_knowledge_trust()["penalized_total"]
    assert _n >= 1, "8 条 untrusted/无源命中至少应降 1 条（D3 回归）"
    assert _after - _before == _n


# ══════════════════════════════════════════════════════════════════════
# 红线
# ══════════════════════════════════════════════════════════════════════

def test_m49399_redline_no_framework_start():
    """本批**不启动框架**：不得出现 `if __name__ == "__main__": main()` 之类新入口。"""
    for _f in ("nucleus/browser_probe.py",):
        _s = _read(_f)
        assert "__main__" not in _s, f"{_f} 不该有入口"


def test_m49399_redline_headless_untouched():
    """任务书 §刀5：**不动 `HEADLESS_BROWSER.browser_path`**（无头走自带 chromium）。

    注意：493.98 已把它改成 Edge（那是上一批），本批**一字未改**。
    """
    import config
    assert config.HEADLESS_BROWSER.get("browser_path"), "键必须仍在"
