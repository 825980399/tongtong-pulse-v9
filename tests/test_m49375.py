"""493.75 批 · gate4 灰度放量 seed + 生效闭环（note/help/apply 提示）。"""
import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from tools import m49365_gray_ramp as ramp  # noqa: E402


def _mem_ok():
    return {"l2_rejected": 0, "l2_queue": 0, "steady": -14.02, "rss_mb": 5823.0}


# ══════════ 刀1：seed 读生产 config ══════════

def test_m49375_knife1_seed_from_config(tmp_path, monkeypatch):
    """gray_state.json 不存在时，pct 应 seed 成 config 的当前值（1），不是 0。"""
    monkeypatch.setattr(ramp, "_STATE", str(tmp_path / "no_such_state.json"))
    _cfg_pct, _cfg_src = ramp._read_config_pct()
    _s = ramp.load_state()
    # ★493.77：pct 是生产旋钮（已放量到 100），断言必须**动态对齐 config**，不能写死 1
    assert _s["pct"] == _cfg_pct, f"seed 应为 config 的 {_cfg_pct}，实际 {_s['pct']}"
    assert _s["seed_source"] == "config"
    assert _s["history"] == [] and _s["fail_streak"] == 0


def test_m49375_knife1_seed_reads_config_text():
    _pct, _src = ramp._read_config_pct()
    assert _src == "config"
    assert isinstance(_pct, int) and _pct >= 0


def test_m49375_knife1_existing_state_wins(tmp_path, monkeypatch):
    """已有 gray_state 时用它的 pct，不被 config seed 覆盖。"""
    _p = tmp_path / "gray_state.json"
    with open(_p, "w", encoding="utf-8") as _f:
        json.dump({"pct": 50, "history": [], "fail_streak": 0}, _f)
    monkeypatch.setattr(ramp, "_STATE", str(_p))
    _s = ramp.load_state()
    assert _s["pct"] == 50
    assert _s["seed_source"] == "gray_state"


# ══════════ 刀2：note / help / apply 提示 ══════════

def test_m49375_knife2_note_mentions_restart(tmp_path, monkeypatch):
    import config
    monkeypatch.setattr(config, "M49365_D1_GRAY_RAMP", True)
    monkeypatch.setattr(ramp, "_STATE", str(tmp_path / "gs.json"))
    monkeypatch.setattr(ramp, "_l2_mem", _mem_ok)
    _r = ramp.ramp(dry_run=True)
    assert _r.get("enabled") is True, _r
    assert _r.get("applied") is None, "dry-run 不得写 config"
    assert "需重启" in str(_r.get("note")), _r.get("note")
    assert "只写 gray_state.json" in str(_r.get("note")), \
        "未带 --apply 时须说明 config 不变"


def test_m49375_knife2_help_and_print_have_restart():
    _src = open(os.path.join(_ROOT, "tools", "m49365_gray_ramp.py"),
                encoding="utf-8").read()
    assert "需重启曈曈才生效" in _src
    assert "已写回 config.py" in _src
