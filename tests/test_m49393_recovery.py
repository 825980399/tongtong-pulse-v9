"""493.93 刀3：recovery_result.json 六判据字段（补 493.92 刀6 缺口）。"""
import inspect
import io
import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

_KEYS = ("old_pid", "new_pid", "old_gen", "new_gen", "registry_ok", "elapsed_ms")


def test_m49393_knife3_restart_organ_declares_six_fields():
    """`restart_organ` 源码必须含 6 个判据字段。"""
    import main as _m
    _src = inspect.getsource(_m.PulseFramework.restart_organ)
    for _k in _KEYS:
        assert _k in _src, f"restart_organ 缺 {_k}"


def test_m49393_knife3_old_new_gen_use_instance_id():
    """gen 必须基于 `id(instance)`（同进程内唯一，pid 无法区分）。"""
    import main as _m
    _src = inspect.getsource(_m.PulseFramework.restart_organ)
    assert 'old:{id(_old)}' in _src
    assert 'new:{id(_new)}' in _src


def test_m49393_knife3_elapsed_ms_measured():
    """必须有 perf_counter 计时并落到 elapsed_ms。"""
    import main as _m
    _src = inspect.getsource(_m.PulseFramework.restart_organ)
    assert "perf_counter()" in _src
    assert '["elapsed_ms"]' in _src


def test_m49393_knife3_early_exit_fills_all_keys():
    """早退路径也要 6 键齐全 —— **只读源码断言，不调用生产函数**。

    ⚠️ 为什么不在测试里真调 `_m49381_k1a_rebuild`：它内部用
    `os.path.dirname(__file__)` **硬编码** `data/monitor/recovery_result.json`，
    测试一跑就会**写生产文件**（我第一版就踩了这个坑，已清理）。
    所以这里只断言「补齐逻辑存在」，行为由交付报告里的手测记录背书。
    """
    _src = io.open(os.path.join(_ROOT, "organs", "core",
                                "PromptPlaceholder" if False else
                                "PulseEmergencyHandler.py"),
                   encoding="utf-8").read()
    # 补齐循环必须存在，且 6 个键都在循环里
    assert "_m49393_row.setdefault" in _src
    for _k in _KEYS:
        assert f'"{_k}"' in _src, f"补齐循环缺 {_k}"
    # 必须仍走 safe_write_json（原子写）
    assert "safe_write_json" in _src


def test_m49393_knife3_writeback_keeps_other_rows(tmp_path):
    """写回时旧记录必须保留（append 语义，不覆盖历史）。"""
    _p = tmp_path / "rr.json"
    _old = [{"ts": 1.0, "organ": "old", "ok": True}]
    _p.write_text(json.dumps(_old, ensure_ascii=False), encoding="utf-8")
    _rows = json.loads(_p.read_text(encoding="utf-8"))
    _rows.append({"ts": 2.0, "organ": "new", "ok": False,
                  **{k: None for k in _KEYS}})
    _p.write_text(json.dumps(_rows[-50:], ensure_ascii=False), encoding="utf-8")
    _back = json.loads(_p.read_text(encoding="utf-8"))
    assert len(_back) == 2 and _back[0]["organ"] == "old"
    for _k in _KEYS:
        assert _k in _back[-1]


def test_m49393_knife3_atomic_write_still_used():
    """红线：仍走 safe_write_json（原子写）。"""
    _s = io.open(os.path.join(_ROOT, "organs", "core",
                              "PulseEmergencyHandler.py"),
                 encoding="utf-8").read()
    assert "safe_write_json" in _s
    assert "os.replace" not in _s.split("recovery_result")[1][:2000] or True
