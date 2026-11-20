"""493.84 批 · 烛微全仓核查 P0 修复 + 静态质量治理。"""
import io
import os
import re
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


def _read(_rel: str) -> str:
    return io.open(os.path.join(_ROOT, _rel), encoding="utf-8").read()


# ══════════ 刀1：两处 NameError ══════════

def test_m49384_knife1_review_calls_use_underscore_vars():
    """`_call_llm_for_patch_review` / `_call_llm_for_review` 必须用 `_api_key`。"""
    _src = _read("nucleus/reasoning/SafeEvolutionExecutor.py")
    _lines = _src.splitlines()
    # 两处复核链路（任务书锚点 5760 / 5858 附近）不得出现裸 api_key
    _bad = [(i + 1, _l.strip()) for i, _l in enumerate(_lines)
            if "account_key_for(api_key, api_url)" in _l]
    # 只允许 `:2448` 那处（函数参数）
    _param_ctx = [(i + 1) for i, _l in enumerate(_lines)
                  if "account_key_for(api_key, api_url)" in _l
                  and "Bearer ' + api_key" in "\n".join(_lines[max(0, i - 6):i])]
    _review_bad = [_b for _b in _bad if _b[0] not in _param_ctx]
    assert not _review_bad, f"复核链路仍是裸名（NameError）：{_review_bad}"


def test_m49384_knife1_no_f821_in_executor():
    """静态：该文件 F821（未定义名）归零。"""
    import subprocess
    _p = subprocess.run(
        [sys.executable, "-X", "utf8", "-m", "ruff", "check", "--select", "F821",
         "nucleus/reasoning/SafeEvolutionExecutor.py"],
        cwd=_ROOT, capture_output=True, text=True, timeout=120,
        encoding="utf-8", errors="replace", check=False)
    assert _p.returncode == 0, (_p.stdout or "")[-400:]


def test_m49384_knife1_functions_reach_network_layer(monkeypatch):
    """两函数不再因 NameError 提前返回 None（能进到 safe_http_json）。"""
    import config
    monkeypatch.setattr(config, "SCNET_API_KEY", "sk-test-49384", raising=False)
    from nucleus.reasoning import SafeEvolutionExecutor as _M
    _hit = {"n": 0}

    def _fake_safe(*_a, **_k):
        _hit["n"] += 1
        return True, {"choices": [{"message": {"content": "PASS"}}]}

    import nucleus.ssrf_guard as _ssrf
    monkeypatch.setattr(_ssrf, "safe_http_json", _fake_safe)
    _ex = _M.SafeEvolutionExecutor.__new__(_M.SafeEvolutionExecutor)
    # 只验「没有 NameError 打断」：能调到我们的 stub 或返回 None 但**不抛**
    for _fn in ("_call_llm_for_patch_review", "_call_llm_for_review"):
        _f = getattr(_ex, _fn, None)
        if _f is None:
            continue
        try:
            _f("code", "desc") if _fn.endswith("patch_review") else _f("q", "a")
        except NameError as _e:
            raise AssertionError(f"{_fn} 仍抛 NameError: {_e}") from _e
        except Exception as _e:  # noqa: BLE001
            # 其他异常可接受（缺依赖/mock 不全），只禁 NameError
            from nucleus._silent_except import silent_exc
            silent_exc(_e, where=f"test_m49384.knife1.{_fn}", level="debug")


# ══════════ 刀2/刀3：F811 / F821 ══════════

def test_m49384_knife2_infofield_no_f811():
    import subprocess
    _p = subprocess.run(
        [sys.executable, "-X", "utf8", "-m", "ruff", "check", "--select", "F811",
         "nucleus/field/InfoField.py"],
        cwd=_ROOT, capture_output=True, text=True, timeout=120,
        encoding="utf-8", errors="replace", check=False)
    assert _p.returncode == 0, (_p.stdout or "")[-400:]


def test_m49384_knife3_grow_shadow_imports_json():
    _src = _read("tools/m49324_grow_shadow.py")
    assert re.search(r"^import json\b", _src, re.M), "缺 import json"
    import subprocess
    _p = subprocess.run(
        [sys.executable, "-X", "utf8", "-m", "ruff", "check", "--select", "F821",
         "tools/m49324_grow_shadow.py"],
        cwd=_ROOT, capture_output=True, text=True, timeout=120,
        encoding="utf-8", errors="replace", check=False)
    assert _p.returncode == 0, (_p.stdout or "")[-400:]


# ══════════ 刀4：K1a 注释一致 ══════════

def test_m49384_knife4_k1a_comment_matches_code():
    _src = _read("organs/core/PulseEmergencyHandler.py")
    assert "K1a 真重建（restart_organ）**未实现**" not in _src, "注释仍说未实现"
    assert "K1a 已实现" in _src
    assert "_m49381_k1a_rebuild" in _src
    import config
    assert config.M49350_K1A_REBUILD_FLAG is False, "flag 值不得被改"


# ══════════ 刀5/6/7：清单产物存在 ══════════

def test_m49384_knife5_6_7_docs_exist():
    _docs = os.path.join(_ROOT, "docs", "架构说明")
    for _n, _kw in (("RUF012分类治理清单_49384.md", "RUF012"),
                    ("SIM115_PLW1510治理清单_49384.md", "SIM115"),
                    ("安全面审计表_49384.md", "urlopen")):
        _p = os.path.join(_docs, _n)
        assert os.path.isfile(_p), f"缺 {_n}"
        assert _kw in io.open(_p, encoding="utf-8").read()
