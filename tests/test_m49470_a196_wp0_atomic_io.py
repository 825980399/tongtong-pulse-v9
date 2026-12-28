# -*- coding: utf-8 -*-
"""★493.470 A196 WP0：atomic_io 基础层与 DataAccessLayer 薄封装测试（全 tmp_path）。"""
from __future__ import annotations

import builtins
import json
import os
import sys
import threading
import time

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
import nucleus.data.DataAccessLayer as DAL
import nucleus.data.atomic_io as AIO
import nucleus.data.write_guard as WG


# ================================================================ 基本 API
def test_atomic_write_json_text_bytes_roundtrip_and_parent(tmp_path):
    pj = tmp_path / "sub" / "a.json"
    res = AIO.atomic_write_json(pj, {"x": 1, "名": "曈曈"}, indent=2)
    assert res.ok is True and res.tmp is None and res.attempts == 1, res
    assert json.loads(pj.read_text(encoding="utf-8")) == {"x": 1, "名": "曈曈"}

    pt = tmp_path / "sub2" / "a.txt"
    res_t = AIO.atomic_write_text(pt, "hello\n中文")
    assert res_t.ok is True
    assert pt.read_text(encoding="utf-8") == "hello\n中文"

    pb = tmp_path / "sub3" / "a.bin"
    res_b = AIO.atomic_write_bytes(pb, b"\x00\x01abc")
    assert res_b.ok is True
    assert pb.read_bytes() == b"\x00\x01abc"

    # make_parents=False：父目录不存在 ⇒ ok=False 且不创建目标/父目录
    p_no = tmp_path / "missing_dir" / "x.json"
    res_no = AIO.atomic_write_json(p_no, {"a": 1}, make_parents=False)
    assert res_no.ok is False and not p_no.exists()
    assert not p_no.parent.exists()


def test_atomic_replace_retries_three_times_target_unchanged_tmp_kept(tmp_path, monkeypatch):
    target = tmp_path / "r.json"
    target.write_text('{"old": true}', encoding="utf-8")
    _calls = {"n": 0}

    def _boom(src, dst):
        _calls["n"] += 1
        raise OSError(32, "WinError 32 simulated")

    monkeypatch.setattr(AIO.os, "replace", _boom)
    monkeypatch.setattr(AIO.time, "sleep", lambda *a, **k: None)
    res = AIO.atomic_write_json(target, {"new": 1})
    assert res.ok is False
    assert res.attempts == 3 and _calls["n"] == 3, (res, _calls)
    assert res.tmp and os.path.exists(res.tmp)
    assert target.read_text(encoding="utf-8") == '{"old": true}'
    assert AIO.ATOMIC_FAIL_COUNT.get(str(target), 0) >= 1
    assert AIO.get_atomic_io_health()["fail_count"].get(str(target), 0) >= 1


def test_atomic_fsync_called_and_switch_off(tmp_path, monkeypatch):
    _fs = {"n": 0}
    _real_fsync = os.fsync

    def _spy_fsync(fd):
        _fs["n"] += 1
        return _real_fsync(fd)

    monkeypatch.setattr(AIO.os, "fsync", _spy_fsync)
    p = tmp_path / "f.json"
    res = AIO.atomic_write_json(p, {"a": 1})
    assert res.ok is True and _fs["n"] >= 1, _fs
    _were = _fs["n"]
    monkeypatch.setattr(config, "M49470_ATOMIC_FSYNC", False, raising=False)
    res2 = AIO.atomic_write_json(tmp_path / "g.json", {"a": 2})
    assert res2.ok is True and _fs["n"] == _were, _fs


def test_tmp_name_has_pid_and_concurrent_two_writers_no_overwrite(tmp_path, monkeypatch):
    target = tmp_path / "c.json"
    _seen = []
    _real_replace = os.replace
    _lock = threading.Lock()

    def _spy_replace(src, dst):
        with _lock:
            _seen.append(os.path.basename(src))
        return _real_replace(src, dst)

    monkeypatch.setattr(AIO.os, "replace", _spy_replace)
    _bar = threading.Barrier(2)
    _res = []
    _err = []

    def _w(val):
        try:
            _bar.wait(timeout=5)
            _r = AIO.atomic_write_json(target, {"writer": val, "payload": "x" * 100})
            _res.append(_r.ok)
        except Exception as _e:
            _err.append(repr(_e))

    _t1 = threading.Thread(target=_w, args=(1,))
    _t2 = threading.Thread(target=_w, args=(2,))
    _t1.start(); _t2.start(); _t1.join(5); _t2.join(5)
    assert not _err, _err
    assert _res == [True, True], _res
    assert len(_seen) == 2 and len(set(_seen)) == 2, _seen
    assert all(str(os.getpid()) in n for n in _seen), _seen
    assert json.loads(target.read_text(encoding="utf-8")).get("writer") in (1, 2)
    assert list(tmp_path.glob("*.tmp")) == []


def test_atomic_append_line_ok_and_failure_ok_false(tmp_path, monkeypatch):
    p = tmp_path / "lines.jsonl"
    r1 = AIO.atomic_append_line(p, '{"a": 1}')
    r2 = AIO.atomic_append_line(p, '{"b": 2}')
    assert r1.ok is True and r2.ok is True
    assert p.read_text(encoding="utf-8").splitlines() == ['{"a": 1}', '{"b": 2}']

    _real_open = builtins.open

    def _bad_open(file, *a, **k):
        if str(file) == str(p):
            raise OSError("disk full simulated")
        return _real_open(file, *a, **k)

    monkeypatch.setattr(builtins, "open", _bad_open)
    r3 = AIO.atomic_append_line(p, '{"c": 3}')
    assert r3.ok is False and bool(r3) is False
    assert "OSError" in str(r3.error or "")
    assert p.read_text(encoding="utf-8").splitlines() == ['{"a": 1}', '{"b": 2}']


def test_atomic_update_json_two_threads_no_lost_update(tmp_path):
    p = tmp_path / "u.json"
    AIO.atomic_write_json(p, {"n": 0, "log": []})
    _err = []

    def _worker(tag):
        try:
            for i in range(25):
                r = AIO.atomic_update_json(
                    p, lambda d: {"n": int(d.get("n", 0)) + 1,
                                  "log": list(d.get("log", [])) + [f"{tag}-{i}"]})
                assert r.ok is True, r
        except Exception as _e:
            _err.append(repr(_e))

    _t1 = threading.Thread(target=_worker, args=("a",))
    _t2 = threading.Thread(target=_worker, args=("b",))
    _t1.start(); _t2.start(); _t1.join(10); _t2.join(10)
    assert not _err, _err
    _d = json.loads(p.read_text(encoding="utf-8"))
    assert _d["n"] == 50 and len(_d["log"]) == 50, _d


def test_atomic_update_json_mutate_exception_fails_closed(tmp_path):
    p = tmp_path / "bad.json"
    AIO.atomic_write_json(p, {"a": 1})
    res = AIO.atomic_update_json(p, lambda d: (_ for _ in ()).throw(RuntimeError("boom")))
    assert res.ok is False and "RuntimeError" in str(res.error or "")
    assert json.loads(p.read_text(encoding="utf-8")) == {"a": 1}


# ================================================================ guard
def test_guard_refused_no_raw_write(tmp_path, monkeypatch):
    p = tmp_path / "g.json"
    p.write_text('{"old": 1}', encoding="utf-8")
    monkeypatch.setattr(WG, "guard_write", lambda *a, **k: False)
    res = AIO.atomic_write_json(p, {"new": 2}, explicit=False)
    assert res.ok is False and res.guard == "refused_by_guard"
    assert p.read_text(encoding="utf-8") == '{"old": 1}'
    assert list(tmp_path.glob("*.tmp")) == []

    def _boom(*a, **k):
        raise RuntimeError("guard broken")

    monkeypatch.setattr(WG, "guard_write", _boom)
    res2 = AIO.atomic_write_json(p, {"new": 3}, explicit=False)
    assert res2.ok is False and res2.guard == "guard_error"
    assert p.read_text(encoding="utf-8") == '{"old": 1}'


# ================================================================ lock
def test_lock_timeout_fail_closed(tmp_path):
    p = tmp_path / "lt.json"
    p.write_text('{"old": 1}', encoding="utf-8")
    _held = threading.Event()
    _release = threading.Event()

    def _holder():
        with AIO.lock_for(p, timeout_ms=1000):
            _held.set()
            _release.wait(timeout=5)

    t = threading.Thread(target=_holder, daemon=True)
    t.start()
    assert _held.wait(timeout=5)
    try:
        res = AIO.atomic_write_json(p, {"new": 2}, explicit=True, timeout_ms=60)
        assert res.ok is False and res.error == "lock_timeout", res
        assert p.read_text(encoding="utf-8") == '{"old": 1}'
    finally:
        _release.set()
        t.join(5)


def test_lock_for_reentrant_and_health_fields(tmp_path):
    p = tmp_path / "re.json"
    with AIO.lock_for(p):
        with AIO.lock_for(p):
            assert AIO.path_lock_table_size() >= 1
    _h = AIO.get_atomic_io_health()
    assert "lock_degraded" in _h and "LOCK_DEGRADED" in _h
    assert hasattr(AIO, "LOCK_DEGRADED")


# ================================================================ DataAccessLayer 薄封装
def test_data_access_layer_atomic_path_and_fsync(tmp_path, monkeypatch):
    _fs = {"n": 0}
    _real_fsync = os.fsync

    def _spy(fd):
        _fs["n"] += 1
        return _real_fsync(fd)

    monkeypatch.setattr(os, "fsync", _spy)
    p = tmp_path / "dal.txt"
    assert DAL.safe_write_text(str(p), "你好\nworld") is True
    assert p.read_text(encoding="utf-8") == "你好\nworld"
    assert _fs["n"] >= 1, _fs
    pj = tmp_path / "dal.json"
    assert DAL.safe_write_json(str(pj), {"k": 1}) is True
    assert json.loads(pj.read_text(encoding="utf-8")) == {"k": 1}


def test_data_access_layer_switch_off_legacy_path(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ENABLE_M49470_ATOMIC_IO", False, raising=False)
    _calls = {"n": 0}
    _orig_retry = DAL._replace_with_retry

    def _spy_retry(tmp_path_arg, target_path, *a, **k):
        _calls["n"] += 1
        return _orig_retry(tmp_path_arg, target_path, *a, **k)

    monkeypatch.setattr(DAL, "_replace_with_retry", _spy_retry)
    p = tmp_path / "old.json"
    assert DAL.safe_write_json(str(p), {"legacy": True}, backup=False) is True
    assert _calls["n"] == 1, _calls
    assert json.loads(p.read_text(encoding="utf-8")) == {"legacy": True}
    # 旧路径不产生 OS 锁文件
    assert not (tmp_path / "old.json.lock").exists()
    pt = tmp_path / "old.txt"
    assert DAL.safe_write_text(str(pt), "legacy txt", backup=False) is True
    assert pt.read_text(encoding="utf-8") == "legacy txt"
