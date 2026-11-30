"""493.85 批 · 493.84 收尾与安全面加固。"""
import io
import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


def _read(_rel: str) -> str:
    return io.open(os.path.join(_ROOT, _rel), encoding="utf-8").read()


# ══════════ 刀1：urlopen SSRF 白名单 ══════════

def test_m49385_knife1_internal_address_rejected():
    """内网/云元数据地址必须被拒（任务书要求的 1 条）。"""
    from nucleus.ssrf_guard import is_safe_http_url as _f
    for _u in ("http://192.168.1.1/x", "http://10.0.0.1/x",
               "http://169.254.169.254/latest", "http://172.16.0.1/x"):
        _ok, _why = _f(_u)
        assert _ok is False, f"{_u} 未被拒：{_why}"


def test_m49385_knife1_public_address_allowed():
    from nucleus.ssrf_guard import is_safe_http_url as _f
    _ok, _ = _f("https://api.deepseek.com/v1/chat/completions")
    assert _ok is True


def test_m49385_knife1_four_callsites_guarded():
    """4 处真实出站调用必须已加 `is_safe_http_url`。"""
    _cases = {
        "nucleus/knowledge/WikiQuerier.py": "_m49385_safe",
        "nucleus/reasoning/channel_client.py": "_m49385_safe",
        "organs/body/PulseLung.py": "_m49385_safe",
    }
    for _rel, _mark in _cases.items():
        assert _mark in _read(_rel), f"{_rel} 未加固"


def test_m49385_knife1_bridge_encoder_loopback_assert():
    """sidecar 不能用公网白名单（会拒环回废桥），改用**环回断言**。"""
    _s = _read("nucleus/semantic/bridge_encoder.py")
    assert "_m49385_loopback_checked" in _s
    assert "127.0.0.1" in _s and "localhost" in _s
    # 不能**真的调用** is_safe_http_url（注释里提到它是在解释「为什么不能用」）
    assert "is_safe_http_url(" not in _s, "sidecar 不能用公网白名单（会拒环回）"


# ══════════ 刀2：RUF012 落地 ══════════

def test_m49385_knife2_ruf012_zero():
    import subprocess
    _p = subprocess.run(
        [sys.executable, "-X", "utf8", "-m", "ruff", "check", "--select", "RUF012",
         "nucleus", "organs", "base", "functions", "hardware", "somatics", "utils"],
        cwd=_ROOT, capture_output=True, text=True, timeout=300,
        encoding="utf-8", errors="replace", check=False)
    assert _p.returncode == 0, (_p.stdout or "")[-500:]
    assert "RUF012" not in (_p.stdout or "")


def test_m49385_knife2_sem_proto_cache_is_instance_level():
    """`_sem_proto_cache` 必须实例级（原为类级 dict 被原地改 ⇒ 跨实例污染）。"""
    _s = _read("nucleus/knowledge/KnowledgeAcquisitionRouter.py")
    assert "_sem_cache" in _s
    assert "_sem_proto_cache_default" in _s
    # 不得再有 `self._sem_proto_cache[...] = ` 这种直接原地改类级 dict
    assert 'self._sem_proto_cache["failed"] = True' not in _s
    assert 'self._sem_proto_cache["vecs"] = ' not in _s


def test_m49385_knife2_two_instances_do_not_share_cache():
    """两个实例的缓存互不影响（真 bug 的回归守卫）。"""
    from nucleus.knowledge.KnowledgeAcquisitionRouter import (
        KnowledgeAcquisitionRouter as _R)
    _a = _R.__new__(_R)
    _b = _R.__new__(_R)
    _a._sem_cache()["failed"] = True
    assert _b._sem_cache().get("failed") is False, "两实例共享了同一份缓存"


# ══════════ 刀3：SIM115 / PLW1510 ══════════

def test_m49385_knife3_sim_plw_zero():
    import subprocess
    _p = subprocess.run(
        [sys.executable, "-X", "utf8", "-m", "ruff", "check",
         "--select", "SIM115,PLW1510",
         "nucleus", "organs", "base", "functions", "hardware", "somatics", "utils"],
        cwd=_ROOT, capture_output=True, text=True, timeout=300,
        encoding="utf-8", errors="replace", check=False)
    assert _p.returncode == 0, (_p.stdout or "")[-500:]


# ══════════ 刀4：审计表误报甄别 ══════════

def test_m49385_knife4_audit_table_has_false_positive_section():
    _p = os.path.join(_ROOT, "docs", "架构说明", "安全面审计表_49384.md")
    _s = io.open(_p, encoding="utf-8").read()
    assert "四、误报甄别" in _s
    assert "ScriptExecutor.py" in _s and "误报" in _s
    assert "PerformanceProfiler.py:72" in _s


# ══════════ 刀5：K1a 非原子写 ══════════

def test_m49385_knife5_recovery_result_atomic_write():
    """`recovery_result.json` 必须走 `safe_write_json`（原子写）。"""
    _s = _read("organs/core/PulseEmergencyHandler.py")
    assert "safe_write_json" in _s
    # 不得再有裸 `open(_p, "w"` 写恢复文件
    _i = _s.find("recovery_result.json")
    _ctx = _s[max(0, _i - 200):_i + 900]
    assert 'open(_p, "w"' not in _ctx, "仍是裸 open('w') 非原子写"


def test_m49385_knife5_atomic_write_survives_failure(tmp_path, monkeypatch):
    """模拟写入中异常：目标文件不得被截断（原子写保证）。"""
    from nucleus.data.DataAccessLayer import safe_write_json
    _p = str(tmp_path / "recovery_result.json")
    assert safe_write_json(_p, [{"ok": 1}], indent=2) is True
    _before = io.open(_p, encoding="utf-8").read()

    # 让 os.replace 失败 → 目标文件必须保持原内容
    _real = os.replace

    def _boom(*_a, **_k):
        raise OSError("injected replace failure")

    monkeypatch.setattr(os, "replace", _boom)
    try:
        _r = safe_write_json(_p, [{"ok": 2}], indent=2)
    finally:
        monkeypatch.setattr(os, "replace", _real)
    _after = io.open(_p, encoding="utf-8").read()
    assert _r is False, "失败应返回 False 而非抛"
    assert _after == _before, "目标文件被破坏了（非原子）"
    assert json.loads(_after) == [{"ok": 1}]
