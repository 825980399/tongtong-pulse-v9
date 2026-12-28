# -*- coding: utf-8 -*-
"""493.469 A184-1：白细胞尾部增量扫描 + 移锁 + 无 os.walk。"""
from __future__ import annotations

import importlib
import os
import sys
import threading
import time

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from organs.immune.PulseWhiteCell import PulseWhiteCell

_WCM = importlib.import_module("organs.immune.PulseWhiteCell")


def _mk_wc():
    wc = PulseWhiteCell("白细胞")
    wc.emits = []
    wc.logs = []
    wc._emit = lambda et, payload=None, **k: wc.emits.append((et, dict(payload or {}), k))
    wc._log = lambda lv, msg, *a, **k: wc.logs.append(str(msg))
    return wc


def test_t01_tail_window_only_and_patch_generated_without_os_walk(tmp_path, monkeypatch):
    assert getattr(config, "A184_WHITE_CELL_TAIL_SCAN", True) is True
    log = tmp_path / "pulse.log"
    head = "2026-12-28 10:00:00 ERROR AttributeError: 'int' object has no attribute 'get'\n"
    filler = ("2026-12-28 10:00:01 INFO padding line " + "x" * 80 + "\n") * 7000
    tail = ("2026-12-28 12:00:00 ERROR AttributeError: 'PulseWhiteCell' "
            "object has no attribute '__m49469_probe_attr'\n")
    log.write_text(head + filler + tail, encoding="utf-8")
    assert log.stat().st_size > 512 * 1024

    def _no_walk(*a, **k):
        raise AssertionError("os.walk must not be called")

    monkeypatch.setattr(_WCM.os, "walk", _no_walk)
    wc = _mk_wc()
    res = wc._detect_pulse_exceptions(log_file=str(log))
    assert res["detected"] == 1, res
    assert res["patches_generated"] == 1, res
    assert len(wc._pending_patches) == 1
    patch = wc._pending_patches[0]
    assert patch["type"] == "attribute_initialization"
    assert patch["class"] == "PulseWhiteCell"
    assert patch["attribute"] == "__m49469_probe_attr"
    assert patch["file"].replace("\\", "/").endswith("organs/immune/PulseWhiteCell.py"), patch
    # 头部窗口外旧行不读取（'int' 不在缓存）
    assert "int.get" not in wc._pulse_exception_cache
    assert "PulseWhiteCell.__m49469_probe_attr" in wc._pulse_exception_cache


def test_t02_builtin_unknown_skipped_real_class_located(monkeypatch):
    def _no_walk(*a, **k):
        raise AssertionError("os.walk must not be called")

    monkeypatch.setattr(_WCM.os, "walk", _no_walk)
    wc = _mk_wc()
    for _cn in ("int", "str", "dict", "list", "float", "bool", "tuple", "set", "NoneType"):
        assert wc._generate_attribute_init_patch(_cn, "foo") is None, _cn
    assert wc._generate_attribute_init_patch("NotExistClassXYZ", "foo") is None
    patch = wc._generate_attribute_init_patch("PulseWhiteCell", "__m49469_real_probe")
    assert patch and patch["class"] == "PulseWhiteCell"
    assert patch["file"].replace("\\", "/").endswith("organs/immune/PulseWhiteCell.py")
    # 真实类 __init__ 已含的属性不重复生成
    assert wc._generate_attribute_init_patch("PulseWhiteCell", "_scan_count") is None


def test_t03_on_scan_defers_detection_outside_lock_and_300s_throttle(monkeypatch):
    wc = _mk_wc()
    calls = []
    main_tid = threading.get_ident()
    seen_tid = []

    def _slow_detect(log_file=None):
        calls.append(1)
        seen_tid.append(threading.get_ident())
        time.sleep(0.25)
        return {"detected": 1, "patches_generated": 1}

    monkeypatch.setattr(wc, "_detect_pulse_exceptions", _slow_detect)
    t0 = time.perf_counter()
    r = wc._on_scan({})
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.1, f"_on_scan 被扫描阻塞 {elapsed:.3f}s"
    assert r.get("scheduled") is True and r.get("completed") is False, r
    th = wc._m49469_scan_thread
    assert th is not None
    th.join(timeout=3.0)
    assert not th.is_alive()
    assert seen_tid and seen_tid[0] != main_tid, "日志扫描必须在后台线程（器官锁外）"
    assert len(calls) == 1
    assert wc._m49469_scan_inflight is False
    results = [p for et, p, _k in wc.emits if et == "white_cell.scan_result"]
    assert results and results[-1]["errors_found"] == 1 and results[-1]["errors_repaired"] == 1, results

    # 300s 内再次扫描不重复读盘/补丁生成（仅快健康检查并投递结果）
    r2 = wc._on_scan({})
    assert r2.get("scheduled") in (False, None), r2
    assert len(calls) == 1
    time.sleep(0.05)
    assert wc._m49469_scan_inflight is False


def test_t04_missing_empty_and_bad_encoding_log_safe(tmp_path):
    wc = _mk_wc()
    missing = tmp_path / "missing.log"
    assert wc._detect_pulse_exceptions(log_file=str(missing)) == {"detected": 0, "patches_generated": 0}
    empty = tmp_path / "empty.log"
    empty.write_text("", encoding="utf-8")
    assert wc._detect_pulse_exceptions(log_file=str(empty)) == {"detected": 0, "patches_generated": 0}
    bad = tmp_path / "bad.log"
    bad.write_bytes(b"\xff\xfe\x00bad bytes\x80\nAttributeError: 'PulseWhiteCell' object "
                    b"has no attribute '__m49469_bad_enc'\n")
    res = wc._detect_pulse_exceptions(log_file=str(bad))
    assert res["detected"] == 1 and res["patches_generated"] == 1, res
    # 无属性错误的纯坏字节不崩
    bad2 = tmp_path / "bad2.log"
    bad2.write_bytes(b"\xff\xfe\x00\x80\n" * 10)
    assert wc._detect_pulse_exceptions(log_file=str(bad2))["detected"] == 0


def test_t05_rollback_switch_uses_legacy_path(tmp_path, monkeypatch):
    log = tmp_path / "small.log"
    log.write_text(
        "AttributeError: 'PulseWhiteCell' object has no attribute '__m49469_legacy_probe'\n",
        encoding="utf-8")
    wc = _mk_wc()
    monkeypatch.setattr(config, "A184_WHITE_CELL_TAIL_SCAN", False)
    monkeypatch.setattr(
        wc, "_m49469_read_tail_lines",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("tail reader must not be used")))
    res = wc._detect_pulse_exceptions(log_file=str(log))
    assert res["detected"] == 1 and res["patches_generated"] == 1, res
