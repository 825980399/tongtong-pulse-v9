"""493.65 批 · gate4 爬坡闸 / gate5 去 live 硬卡 / fsync nt 跳过 / fastembed optional。"""
import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from tools import m49353_cutover_gate as gate  # noqa: E402
from tools import m49365_gray_ramp as ramp  # noqa: E402


def _write_jsonl(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as _f:
        for _r in rows:
            _f.write(json.dumps(_r, ensure_ascii=False) + "\n")


# ══════════ 刀2：gate5 去 live 硬卡 ══════════

def _gate5_env(tmp_path, monkeypatch, verdict="historic_tail", ratio=1.05,
               today=0):
    _mon = os.path.join(str(tmp_path), "monitor")
    os.makedirs(_mon, exist_ok=True)
    with open(os.path.join(str(tmp_path), "m49356_replay_eval.json"), "w",
              encoding="utf-8") as _f:
        json.dump({"latency_p95_ms": 33.0}, _f)
    with open(os.path.join(str(tmp_path), "m49359_gate5_bench.json"), "w",
              encoding="utf-8") as _f:
        json.dump({"verdict": verdict, "replay_now_p95_ms": 46.7,
                   "ratio_now_vs_offline": ratio, "today_live_rows": today}, _f)
    _write_jsonl(os.path.join(_mon, "self_query_shadow.jsonl"),
                 [{"origin": "live", "source_path": "cortex", "elapsed_ms": 291}
                  for _ in range(6)])
    monkeypatch.setattr(gate, "_TMP", str(tmp_path))
    monkeypatch.setattr(gate, "_DATA", str(tmp_path))


def test_m49365_knife2_no_live_hard_card(tmp_path, monkeypatch):
    import config
    monkeypatch.setattr(config, "M49365_D2_GATE5_NO_LIVE_HARD", True)
    _gate5_env(tmp_path, monkeypatch, today=0)
    _ok, _detail = gate._gate5()
    assert _ok is True, _detail
    assert "仅记录，不卡" in _detail


def test_m49365_knife2_bench_missing_hint(tmp_path, monkeypatch):
    import config
    monkeypatch.setattr(config, "M49365_D2_GATE5_NO_LIVE_HARD", True)
    _gate5_env(tmp_path, monkeypatch, verdict="", ratio=None, today=0)
    _ok, _detail = gate._gate5()
    assert _ok is False
    assert "bench 未达标" in _detail or "先跑" in _detail, _detail


def test_m49365_knife2_old_behavior_when_off(tmp_path, monkeypatch):
    import config
    monkeypatch.setattr(config, "M49365_D2_GATE5_NO_LIVE_HARD", False)
    _gate5_env(tmp_path, monkeypatch, today=0)
    _ok, _detail = gate._gate5()
    assert _ok is False, "旧口径 today=0 必须 FAIL"


# ══════════ 刀3：fsync Windows 跳过 ══════════

def test_m49365_knife3_fsync_dir_nt_no_raise(tmp_path):
    from nucleus.state_committer import _fsync_dir
    # 当前就是 Windows（os.name=nt）：不应抛 PermissionError
    _fsync_dir(str(tmp_path))
    if os.name == "nt":
        _src = open(os.path.join(_ROOT, "nucleus", "state_committer.py"),
                    encoding="utf-8").read()
        assert 'if os.name == "nt":' in _src


# ══════════ 刀4：fastembed optional + 日志降噪 ══════════

def test_m49365_knife4_fastembed_optional():
    _req = open(os.path.join(_ROOT, "requirements.txt"), encoding="utf-8").read()
    assert "optional" in _req.lower() and "fastembed" in _req
    _ve = open(os.path.join(_ROOT, "nucleus", "semantic", "VectorEncoder.py"),
               encoding="utf-8").read()
    assert "_m49365_mirror_warned" in _ve, "镜像失败必须首次提示+后续静默"


# ══════════ 刀1：gate4 爬坡状态机 ══════════

def test_m49365_knife1_off_is_noop(tmp_path, monkeypatch):
    import config
    monkeypatch.setattr(config, "M49365_D1_GRAY_RAMP", False)
    monkeypatch.setattr(ramp, "_STATE", str(tmp_path / "gray_state.json"))
    _r = ramp.ramp(dry_run=True)
    assert _r["enabled"] is False
    assert not os.path.isfile(str(tmp_path / "gray_state.json")), "关闭时不得写状态"


def test_m49365_knife1_quality_pass_ramps_up(tmp_path, monkeypatch):
    import config
    monkeypatch.setattr(config, "M49365_D1_GRAY_RAMP", True)
    monkeypatch.setattr(ramp, "_STATE", str(tmp_path / "gray_state.json"))
    # 构造 quality：17 条全 human + 星轨 + 0 真错
    _split = str(tmp_path / "split.jsonl")
    _write_jsonl(_split, [{"human_label": "合理拒答", "reviewed_by": "星轨"}
                          for _ in range(17)])
    monkeypatch.setattr(ramp, "_SPLIT", _split)
    with open(str(tmp_path / "q.json"), "w", encoding="utf-8") as _f:
        json.dump({"rows": 150}, _f)
    monkeypatch.setattr(ramp, "_QUALITY", str(tmp_path / "q.json"))
    # ★493.72 刀4：quality 现在还联动 L2/内存，这里 mock 成正常值
    monkeypatch.setattr(ramp, "_l2_mem", lambda: {
        "l2_rejected": 0, "l2_queue": 0, "steady": 1.0, "rss_mb": 5000.0})
    _r = ramp.ramp()
    # ★493.75/493.77：seed 取 config 当前 pct（已放量到 100），断言动态对齐
    _seed, _ = ramp._read_config_pct()
    _expect_to = min([t for t in (1, 10, 50, 100) if t >= _seed] or [100])
    assert _r["from_pct"] == _seed, _r
    assert _r["to_pct"] == _expect_to, _r
    assert _r["reason"] == "quality_pass"
    _st = json.load(open(str(tmp_path / "gray_state.json"), encoding="utf-8"))
    assert _st["pct"] == _expect_to, _st   # ★493.77：动态对齐 seed
    if _expect_to != _seed:                 # 已到最高档（100）时不会新增 history
        assert _st["history"], _st


def test_m49365_knife1_regression_steps_down(tmp_path, monkeypatch):
    import config
    monkeypatch.setattr(config, "M49365_D1_GRAY_RAMP", True)
    _stp = str(tmp_path / "gray_state.json")
    with open(_stp, "w", encoding="utf-8") as _f:
        json.dump({"pct": 50, "history": [], "fail_streak": 0}, _f)
    monkeypatch.setattr(ramp, "_STATE", _stp)
    _split = str(tmp_path / "split.jsonl")
    # 真错 30/150 = 20% ≥5% → 回退
    _write_jsonl(_split, [{"human_label": "真错" if i < 30 else "合理拒答",
                           "reviewed_by": "星轨"} for i in range(17)])
    monkeypatch.setattr(ramp, "_SPLIT", _split)
    with open(str(tmp_path / "q.json"), "w", encoding="utf-8") as _f:
        json.dump({"rows": 150}, _f)
    monkeypatch.setattr(ramp, "_QUALITY", str(tmp_path / "q.json"))
    _r = ramp.ramp()
    assert _r["from_pct"] == 50 and _r["to_pct"] == 10, _r
    assert _r["reason"] == "quality_regression"
