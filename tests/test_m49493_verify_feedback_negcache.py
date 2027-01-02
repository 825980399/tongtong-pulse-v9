# -*- coding: utf-8 -*-
"""★493.493 A203-VF：验证反馈负缓存影子 + 98 条去重隔离队列（默认关）。

全部 tmp_path/内存/桩，不读写生产 data/logs。
覆盖 T1–T8（T9 回归/T10 门禁见交付报告实跑）。
"""
import builtins
import concurrent.futures
import copy
import hashlib
import json
import os
import threading

import pytest

import config
from nucleus.evolution import verify_feedback as vf


@pytest.fixture(autouse=True)
def _reset_negcache():
    vf.m49493_reset_negcache()
    yield
    vf.m49493_reset_negcache()


def _set_switch(monkeypatch, on=True, ttl=3600, max_entries=10000):
    monkeypatch.setattr(config, "ENABLE_M49493_VERIFY_FEEDBACK_NEGCACHE", on,
                        raising=False)
    monkeypatch.setattr(config, "M49493_VERIFY_FEEDBACK_NEGCACHE_TTL_SEC", ttl,
                        raising=False)
    monkeypatch.setattr(config, "M49493_VERIFY_FEEDBACK_NEGCACHE_MAX_ENTRIES",
                        max_entries, raising=False)


class _FakePool:
    def __init__(self, changed=True):
        self.calls = 0
        self.changed = changed

    def note_verify_feedback(self, dedup_key, **kw):
        self.calls += 1
        return {"state": "ok", "changed": bool(self.changed),
                "from": "claimed", "to": "verified", "why": ""}


class _SentinelPool:
    def __init__(self):
        self.calls = 0

    def note_verify_feedback(self, *a, **k):
        self.calls += 1
        raise AssertionError("哨兵 pool 不应被调用")


def _entries_base():
    return [
        {"dedup_key": "k1", "patch_id": "pid1", "file": "a/x.py",
         "issue_type": "dead_code", "status": "claimed", "line": 1},
        {"dedup_key": "k4", "patch_id": "pid4", "file": "a/amb.py",
         "issue_type": "dead_code", "status": "claimed", "line": 2},
        {"dedup_key": "k5", "patch_id": "pid5", "file": "a/amb.py",
         "issue_type": "dead_code", "status": "claimed", "line": 3},
        {"dedup_key": "k6", "patch_id": "pid6", "file": "a/m.py",
         "issue_type": "dead_code", "status": "claimed", "line": 4},
    ]


def _verdicts_mix():
    return {
        "pid1": {"patch_id": "pid1", "file": "a/x.py",
                 "issue_type": "dead_code", "passed": True,
                 "verified_at": 100.0, "reason": "ok"},
        "v_type": {"patch_id": "v_type", "file": "a/m.py",
                   "issue_type": "silent_exception", "passed": True,
                   "verified_at": 101.0, "reason": "type mismatch"},
        "v_abs": {"patch_id": "v_abs", "file": "a/none.py",
                  "issue_type": "silent_exception", "passed": None,
                  "verified_at": 102.0, "reason": "file absent"},
        "v_amb": {"patch_id": "v_amb", "file": "a/amb.py",
                  "issue_type": "dead_code", "passed": None,
                  "verified_at": 103.0, "reason": "ambiguous"},
    }


def _run_apply(verdicts, entries, now=1000.0, switch_on=False,
               monkeypatch=None, ledger=None, pool=None):
    if monkeypatch is not None:
        _set_switch(monkeypatch, switch_on)
    else:
        pass
    _led = ledger if ledger is not None else {"applied": {}}
    _pool = pool if pool is not None else _FakePool()
    return vf.apply_feedback(copy.deepcopy(verdicts), entries, ledger=_led,
                             pool=_pool, now=now)


def _old_stats_keys():
    return {"scanned", "written", "skipped_dup", "unmap", "ambiguous",
            "undetermined", "noop", "failed"}


def _old_result_keys():
    return {"state", "verdict_state", "verdict_mtime", "stats", "rows",
            "persisted", "ledger_path", "ledger_read"}


# ============================================================ T1 默认关零差异
def test_t1_default_off_zero_diff(tmp_path, monkeypatch):
    assert config.ENABLE_M49493_VERIFY_FEEDBACK_NEGCACHE is False
    assert config.M49493_VERIFY_FEEDBACK_NEGCACHE_TTL_SEC == 3600
    assert config.M49493_VERIFY_FEEDBACK_NEGCACHE_MAX_ENTRIES == 10000

    entries = _entries_base()
    verdicts = _verdicts_mix()
    ledger = {"applied": {"old-key": {"patch_id": "old"}}}
    pool = _FakePool()
    # 守卫：关时不得进入缓存准备/访问
    monkeypatch.setattr(vf, "_m49493_prepare_revision",
                        lambda *_a, **_k: (_ for _ in ()).throw(
                            AssertionError("off 不得准备 revision")))
    monkeypatch.setattr(vf, "_m49493_cache_visit",
                        lambda *_a, **_k: (_ for _ in ()).throw(
                            AssertionError("off 不得访问缓存")))
    monkeypatch.setattr(vf, "_m49493_process_queue",
                        lambda *_a, **_k: (_ for _ in ()).throw(
                            AssertionError("off 不得进队列")))
    r = vf.apply_feedback(copy.deepcopy(verdicts), entries, ledger=ledger,
                          pool=pool, now=1000.0)
    assert set(r) == {"stats", "rows"}
    assert set(r["stats"]) == _old_stats_keys()
    assert "negcache" not in r
    # 缓存状态未被触碰
    snap = vf.m49493_negcache_snapshot()
    assert snap["entries"] == {} and snap["revision"] == ""
    assert snap["counters"]["writes"] == 0 and snap["counters"]["shadow_hits"] == 0

    # feedback_once 关：不写/不读/不创建队列文件 + 返回旧键集
    evo = tmp_path / "evo"
    evo.mkdir()
    (evo / "effect_verify.json").write_text(
        json.dumps({"verdicts": verdicts}, ensure_ascii=False), encoding="utf-8")
    qpath = tmp_path / "q_dir" / "verify_feedback_unmapped_queue.jsonl"
    real_open = builtins.open
    q_opens = []

    def _guard_open(file, *a, **k):
        if os.path.abspath(str(file)) == os.path.abspath(str(qpath)):
            q_opens.append((a, k))
            raise AssertionError("开关关不得打开队列文件")
        return real_open(file, *a, **k)

    monkeypatch.setattr(builtins, "open", _guard_open)
    r2 = vf.feedback_once(base_dir=str(evo), entries=entries,
                          pool=_FakePool(), now=1000.0,
                          queue_path=str(qpath))
    assert set(r2) == _old_result_keys()
    assert set(r2["stats"]) == _old_stats_keys()
    assert q_opens == []
    assert not os.path.exists(str(qpath))
    assert not os.path.isdir(str(tmp_path / "q_dir"))


# ============================================================ T2 revision
def test_t2_pool_revision_serialization_and_fallback(tmp_path):
    entries = [
        {"dedup_key": "k|1", "status": "open", "issue_type": "t",
         "file": "a.py", "line": 1, "verify_feedback": {
             "passed": True, "reason": "a|b\nc"}},
        {"dedup_key": "k2", "status": "claimed", "issue_type": "t2",
         "file": "b.py", "line": "2"},
    ]
    orig = copy.deepcopy(entries)
    h1 = vf.compute_pool_revision(entries)
    h2 = vf.compute_pool_revision(entries)
    h_rev = vf.compute_pool_revision(list(reversed(entries)))
    assert h1 == h2 == h_rev and len(h1) == 16
    assert entries == orig, "不得修改入参"

    # verify_feedback 变 -> hash 变
    e_vf = copy.deepcopy(entries)
    e_vf[0]["verify_feedback"] = {"passed": False, "reason": "changed"}
    assert vf.compute_pool_revision(e_vf) != h1
    # status / file / line / issue_type 分别变 -> hash 变
    for field, val in (("status", "verified"), ("file", "c.py"),
                       ("line", 99), ("issue_type", "other")):
        e2 = copy.deepcopy(entries)
        e2[0][field] = val
        assert vf.compute_pool_revision(e2) != h1, field

    # 仅顶层 generated_at 变 -> hash 不变（文件级）
    p1 = tmp_path / "p1.json"
    p2 = tmp_path / "p2.json"
    p1.write_text(json.dumps({"generated_at": 1, "entries": entries},
                             ensure_ascii=False), encoding="utf-8")
    p2.write_text(json.dumps({"generated_at": 999, "entries": entries},
                             ensure_ascii=False), encoding="utf-8")
    assert vf.pool_revision_for_file(str(p1)) == h1
    assert vf.pool_revision_for_file(str(p2)) == h1

    # reason 含 | 与 \n 的两组不同数据 -> hash 不同
    base_entry = {"dedup_key": "k", "status": "open", "issue_type": "t",
                  "file": "a.py", "line": 1}
    c1 = [dict(base_entry, verify_feedback={"reason": "a|b\nc"})]
    c2 = [dict(base_entry, verify_feedback={"reason": "a|b\nc2"})]
    assert vf.compute_pool_revision(c1) != vf.compute_pool_revision(c2)
    # 缺字段 entry 仍出摘要，不回落 fallback
    h_missing = vf.compute_pool_revision([{"dedup_key": "k"}])
    assert len(h_missing) == 16 and not h_missing.startswith("fallback:")
    # 缺失字段 / None / "" 归一一致
    assert vf.compute_pool_revision([{"dedup_key": "k"}]) == \
        vf.compute_pool_revision([{"dedup_key": "k", "status": None,
                                   "verify_feedback": {}}])

    # fallback 分支
    assert vf.pool_revision_for_file(str(tmp_path / "missing.json")) == \
        "fallback:missing"
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    st = os.stat(str(bad))
    assert vf.pool_revision_for_file(str(bad)) == \
        "fallback:%d:%d" % (int(st.st_mtime), int(st.st_size))
    non_dict = tmp_path / "list.json"
    non_dict.write_text("[1,2]", encoding="utf-8")
    st2 = os.stat(str(non_dict))
    assert vf.pool_revision_for_file(str(non_dict)) == \
        "fallback:%d:%d" % (int(st2.st_mtime), int(st2.st_size))
    no_entries = tmp_path / "no_entries.json"
    no_entries.write_text(json.dumps({"generated_at": 1, "entries": {}}),
                          encoding="utf-8")
    st3 = os.stat(str(no_entries))
    assert vf.pool_revision_for_file(str(no_entries)) == \
        "fallback:%d:%d" % (int(st3.st_mtime), int(st3.st_size))
    # 空 entries list 是合法内容摘要，不回落 fallback
    empty_list = tmp_path / "empty_entries.json"
    empty_list.write_text(json.dumps({"entries": []}), encoding="utf-8")
    assert vf.pool_revision_for_file(str(empty_list)) == \
        vf.compute_pool_revision([])


# ============================================================ T3 negcache key/TTL/退避
def test_t3_negcache_ttl_backoff_and_revision(monkeypatch):
    _set_switch(monkeypatch, True, ttl=3600, max_entries=10000)
    entries = _entries_base()
    verdicts = {
        "v_type": {"patch_id": "v_type", "file": "a/m.py",
                   "issue_type": "silent_exception", "passed": True,
                   "verified_at": 101.0, "reason": "type mismatch"},
    }
    rev = vf.compute_pool_revision(entries)
    pool = _FakePool()
    t0 = 1000.0
    r = vf.apply_feedback(copy.deepcopy(verdicts), entries,
                          ledger={"applied": {}}, pool=pool, now=t0)
    assert pool.calls == 0
    neg = r["negcache"]
    assert neg["enabled"] is True and neg["revision"] == rev
    assert neg["ttl_sec"] == 3600 and neg["entries"] == 1
    assert neg["shadow_hits"] == 0 and neg["shadow_retries"] == 0
    snap = vf.m49493_negcache_snapshot()
    key = "%s|%s" % (vf.feedback_key("v_type", 101.0, True), rev)
    rec = snap["entries"][key]
    assert rec["key"] == key and rec["state"] == "cached"
    assert rec["written_at"] == t0 and rec["expires_at"] == t0 + 3600
    assert rec["ttl"] == 3600 and rec["last_seen"] == t0
    assert rec["skip_count"] == 0 and rec["retry_count"] == 0
    assert rec["next_retry_at"] == t0 + 30.0
    exp0 = rec["expires_at"]

    # 同 revision 未到重试点：hit，不延长 expires_at
    r = vf.apply_feedback(copy.deepcopy(verdicts), entries,
                          ledger={"applied": {}}, pool=pool, now=t0 + 10)
    assert r["negcache"]["shadow_hits"] == 1
    rec = vf.m49493_negcache_snapshot()["entries"][key]
    assert rec["last_seen"] == t0 + 10 and rec["skip_count"] == 1
    assert rec["expires_at"] == exp0 and rec["retry_count"] == 0

    retry_offsets = [30, 90, 210, 450, 930, 1890]
    expected_next = [90, 210, 450, 930, 1890, None]
    for idx, off in enumerate(retry_offsets):
        r = vf.apply_feedback(copy.deepcopy(verdicts), entries,
                              ledger={"applied": {}}, pool=pool, now=t0 + off)
        rec = vf.m49493_negcache_snapshot()["entries"][key]
        assert rec["retry_count"] == idx + 1, (idx, rec)
        assert rec["expires_at"] == exp0
        assert rec["last_seen"] == t0 + off
        if idx < 5:
            assert rec["state"] == "cached"
            assert rec["next_retry_at"] == t0 + expected_next[idx]
        else:
            assert rec["state"] == "exhausted"
            assert rec["next_retry_at"] is None
            assert r["negcache"]["exhausted"] == 1
    # exhausted 后未过期：命中计 shadow_hits，不再计 retry
    r = vf.apply_feedback(copy.deepcopy(verdicts), entries,
                          ledger={"applied": {}}, pool=pool, now=t0 + 3599)
    rec = vf.m49493_negcache_snapshot()["entries"][key]
    assert rec["state"] == "exhausted" and rec["retry_count"] == 6
    assert rec["expires_at"] == exp0
    assert rec["skip_count"] == 2 and rec["last_seen"] == t0 + 3599
    assert r["negcache"]["shadow_hits"] == 2
    assert r["negcache"]["shadow_retries"] == 6

    # TTL 到期：过期删除并重建（计入 expired）
    r = vf.apply_feedback(copy.deepcopy(verdicts), entries,
                          ledger={"applied": {}}, pool=pool, now=t0 + 3600)
    snap = vf.m49493_negcache_snapshot()
    assert snap["counters"]["expired"] == 1
    rec = snap["entries"][key]
    assert rec["written_at"] == t0 + 3600
    assert rec["expires_at"] == t0 + 7200
    assert rec["state"] == "cached" and rec["retry_count"] == 0
    assert rec["next_retry_at"] == t0 + 3630
    assert rec["skip_count"] == 0

    # revision 变化：旧条目全清并计 pruned_revision；旧 rev 不命中；新 verdict 首次
    entries2 = copy.deepcopy(entries)
    entries2[0]["status"] = "verified"
    rev2 = vf.compute_pool_revision(entries2)
    assert rev2 != rev
    r = vf.apply_feedback(copy.deepcopy(verdicts), entries2,
                          ledger={"applied": {}}, pool=pool, now=t0 + 3610)
    assert r["negcache"]["revision"] == rev2
    assert r["negcache"]["pruned_revision"] == 1
    snap = vf.m49493_negcache_snapshot()
    assert list(snap["entries"]) == [
        "%s|%s" % (vf.feedback_key("v_type", 101.0, True), rev2)]
    rec = snap["entries"][list(snap["entries"])[0]]
    assert rec["pool_revision"] == rev2 and rec["written_at"] == t0 + 3610
    # 新 verdict 首次不命中
    verdicts["v_abs2"] = {"patch_id": "v_abs2", "file": "a/none2.py",
                          "issue_type": "silent_exception", "passed": True,
                          "verified_at": 104.0, "reason": "absent"}
    r = vf.apply_feedback(verdicts, entries2, ledger={"applied": {}},
                          pool=pool, now=t0 + 3620)
    assert len(vf.m49493_negcache_snapshot()["entries"]) == 2


# ============================================================ T4 capacity/concurrency/fail-open
def test_t4_capacity_concurrency_and_fail_open(tmp_path, monkeypatch):
    entries = _entries_base()
    # 小容量 LRU：按 last_seen 最旧淘汰
    _set_switch(monkeypatch, True, ttl=3600, max_entries=2)
    vf.m49493_reset_negcache()
    pool = _FakePool()
    vmap = {
        "a": {"patch_id": "a", "file": "a/1.py", "issue_type": "x",
              "passed": True, "verified_at": 1.0},
        "b": {"patch_id": "b", "file": "a/2.py", "issue_type": "x",
              "passed": True, "verified_at": 2.0},
        "c": {"patch_id": "c", "file": "a/3.py", "issue_type": "x",
              "passed": True, "verified_at": 3.0},
    }
    for _i, _k in enumerate(("a", "b", "c")):
        vf.apply_feedback({_k: vmap[_k]}, entries, ledger={"applied": {}},
                          pool=pool, now=1000.0 + _i)
    snap = vf.m49493_negcache_snapshot()
    assert len(snap["entries"]) == 2
    assert snap["counters"]["evicted_lru"] == 1
    keys = {r["verdict_key"] for r in snap["entries"].values()}
    assert keys == {
        vf.feedback_key("b", 2.0, True),
        vf.feedback_key("c", 3.0, True),
    }
    # 并列 last_seen 按 key 字典序淘汰
    vf.m49493_reset_negcache()
    _set_switch(monkeypatch, True, ttl=3600, max_entries=2)
    # 构造三个 key，同 now 插入；key 字典序最小者应被淘汰
    vmap2 = {
        "k_ccc": {"patch_id": "k_ccc", "file": "a/c.py", "issue_type": "x",
                  "passed": True, "verified_at": 1.0},
        "k_aaa": {"patch_id": "k_aaa", "file": "a/a.py", "issue_type": "x",
                  "passed": True, "verified_at": 1.0},
        "k_bbb": {"patch_id": "k_bbb", "file": "a/b.py", "issue_type": "x",
                  "passed": True, "verified_at": 1.0},
    }
    r = vf.apply_feedback(vmap2, entries, ledger={"applied": {}},
                          pool=pool, now=50.0)
    snap = vf.m49493_negcache_snapshot()
    assert len(snap["entries"]) == 2 and snap["counters"]["evicted_lru"] == 1
    assert r["negcache"]["entries"] == 2

    # 多线程并发：同 verdict 同 entries，无异常、计数一致
    vf.m49493_reset_negcache()
    _set_switch(monkeypatch, True, ttl=3600, max_entries=100)
    one = {"v1": {"patch_id": "v1", "file": "a/none.py",
                  "issue_type": "x", "passed": True, "verified_at": 9.0}}
    errors = []

    def _worker(_i):
        try:
            return vf.apply_feedback(copy.deepcopy(one), entries,
                                     ledger={"applied": {}}, pool=pool,
                                     now=2000.0)
        except Exception as _e:  # noqa: BLE001
            errors.append(_e)
            return None

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        outs = list(ex.map(_worker, range(24)))
    assert errors == []
    assert all(o is not None and o["stats"]["unmap"] == 1 for o in outs)
    snap = vf.m49493_negcache_snapshot()
    assert len(snap["entries"]) == 1
    assert snap["counters"]["writes"] == 1
    assert snap["counters"]["shadow_hits"] == 23
    assert snap["counters"]["errors"] == 0

    # fail-open：缓存内部抛异常，主流程 stats/rows/ledger 与关开关一致
    _set_switch(monkeypatch, False)
    vf.m49493_reset_negcache()
    p_off = _FakePool()
    led_off = {"applied": {}}
    r_off = vf.apply_feedback(_verdicts_mix(), _entries_base(),
                              ledger=led_off, pool=p_off, now=3000.0)
    _set_switch(monkeypatch, True)
    vf.m49493_reset_negcache()
    p_on = _FakePool()
    led_on = {"applied": {}}
    monkeypatch.setattr(vf, "_m49493_cache_visit",
                        lambda *_a, **_k: (_ for _ in ()).throw(
                            RuntimeError("cache boom")))
    r_on = vf.apply_feedback(_verdicts_mix(), _entries_base(),
                             ledger=led_on, pool=p_on, now=3000.0)
    for k in _old_stats_keys():
        assert r_on["stats"][k] == r_off["stats"][k], k
    assert r_on["rows"] == r_off["rows"]
    assert led_on == led_off
    assert p_on.calls == p_off.calls
    assert r_on["negcache"]["errors"] >= 1
    # 影子缓存不产生任何磁盘文件
    assert not any("negcache" in x.lower() for x in os.listdir(str(tmp_path)))


# ============================================================ T5 非干扰/日志
def test_t5_shadow_non_interference_and_logs(tmp_path, monkeypatch):
    entries = _entries_base()
    verdicts = _verdicts_mix()
    # apply_feedback 开关关/开旧 stats/rows/ledger/pool 调用完全相同
    _set_switch(monkeypatch, False)
    vf.m49493_reset_negcache()
    p_off = _FakePool()
    led_off = {"applied": {}}
    r_off = vf.apply_feedback(copy.deepcopy(verdicts), entries, ledger=led_off,
                              pool=p_off, now=4000.0)
    _set_switch(monkeypatch, True)
    vf.m49493_reset_negcache()
    p_on = _FakePool()
    led_on = {"applied": {}}
    r_on = vf.apply_feedback(copy.deepcopy(verdicts), entries, ledger=led_on,
                             pool=p_on, now=4000.0)
    for k in _old_stats_keys():
        assert r_on["stats"][k] == r_off["stats"][k], k
    assert r_on["rows"] == r_off["rows"]
    assert led_on == led_off
    assert p_on.calls == p_off.calls
    assert "negcache" in r_on and "negcache" not in r_off
    assert all(k.startswith("negcache_") for k in
               set(r_on["stats"]) - _old_stats_keys())

    # 日志：apply_feedback 旧 [350回灌] 日志条数内容一致；feedback_once 开只多 1 条摘要
    msgs = []
    monkeypatch.setattr(vf._module_logger, "info",
                        lambda fmt, *a, **k: msgs.append(fmt % a if a else fmt))
    evo_off = tmp_path / "evo_off"
    evo_on = tmp_path / "evo_on"
    evo_off.mkdir()
    evo_on.mkdir()
    for _d in (evo_off, evo_on):
        (_d / "effect_verify.json").write_text(
            json.dumps({"verdicts": verdicts}, ensure_ascii=False),
            encoding="utf-8")
        os.utime(str(_d / "effect_verify.json"), (4000.0, 4000.0))
    _set_switch(monkeypatch, False)
    msgs.clear()
    r_off = vf.feedback_once(base_dir=str(evo_off), entries=entries,
                             pool=_FakePool(), now=4000.0,
                             queue_path=str(tmp_path / "q_off.jsonl"))
    old_off = [m for m in msgs if "[350回灌]" in m]
    assert old_off and not any("[493.493][A203-VF影子]" in m for m in msgs)
    assert "queue" not in r_off and "negcache" not in r_off
    _set_switch(monkeypatch, True)
    vf.m49493_reset_negcache()
    msgs.clear()
    r_on = vf.feedback_once(base_dir=str(evo_on), entries=entries,
                            pool=_FakePool(), now=4000.0,
                            queue_path=str(tmp_path / "q_on.jsonl"))
    old_on = [m for m in msgs if "[350回灌]" in m]
    assert old_on == old_off
    summary = [m for m in msgs if m.startswith("[493.493][A203-VF影子]")]
    assert len(summary) == 1
    assert "revision=" in summary[0] and "would_hit=" in summary[0]
    assert "queue_appended=" in summary[0] and "lru_evicted=" in summary[0]
    assert "queue" in r_on and "negcache" in r_on


# ============================================================ T6 队列分类/schema/去重
def test_t6_queue_classification_schema_candidates_dedupe(tmp_path, monkeypatch):
    _set_switch(monkeypatch, True)
    vf.m49493_reset_negcache()
    # 12 条同 file+issue_type -> ambiguous 候选截断 10
    entries = []
    for i in range(12):
        entries.append({
            "dedup_key": "amb%02d" % i, "patch_id": "p_amb%02d" % i,
            "file": "a/many.py", "issue_type": "dead_code",
            "line": i + 1, "generated_at": 100.0 + i})
    entries.append({"dedup_key": "ok1", "patch_id": "p_ok",
                    "file": "a/type.py", "issue_type": "dead_code",
                    "line": 1})
    verdicts = {
        "v_type": {"patch_id": "v_type", "file": "a/type.py",
                   "issue_type": "silent_exception", "passed": True,
                   "verified_at": 1.0, "reason": "type mismatch"},
        "v_abs": {"patch_id": "v_abs", "file": "a/none.py",
                  "issue_type": "x", "passed": None,
                  "verified_at": 2.0, "reason": "file absent"},
        "v_amb": {"patch_id": "v_amb", "file": "a/many.py",
                  "issue_type": "dead_code", "passed": None,
                  "verified_at": 3.0, "reason": "ambiguous"},
        "v_ok": {"patch_id": "v_ok", "file": "a/type.py",
                 "issue_type": "dead_code", "passed": True,
                 "verified_at": 4.0, "reason": "ok"},
        "v_dup": {"patch_id": "v_dup", "file": "a/none.py",
                  "issue_type": "x", "passed": False,
                  "verified_at": 5.0, "reason": "already applied"},
    }
    dup_key = vf.feedback_key("v_dup", 5.0, False)
    evo = tmp_path / "evo"
    evo.mkdir()
    (evo / "effect_verify.json").write_text(
        json.dumps({"verdicts": verdicts}, ensure_ascii=False), encoding="utf-8")
    (evo / "verify_feedback_ledger.json").write_text(
        json.dumps({"schema": "evolution_verify_feedback/350.v1",
                    "applied": {dup_key: {"patch_id": "v_dup"}}},
                   ensure_ascii=False), encoding="utf-8")
    qpath = tmp_path / "queue.jsonl"
    old_row = {"schema": vf._M49493_QUEUE_SCHEMA,
               "verdict_key": vf.feedback_key("v_abs", 2.0, None),
               "patch_id": "v_abs", "file": "a/none.py", "issue_type": "x",
               "reason_kind": "file_absent", "status": "isolated",
               "already_applied": False, "candidates": [],
               "ts": 1.0, "pool_revision": "oldrev"}
    prefix = (json.dumps(old_row, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":")) + "\n").encode("utf-8")
    bad_line = b"not-json-line\n"
    qpath.write_bytes(prefix + bad_line)
    pool = _FakePool()
    r = vf.feedback_once(base_dir=str(evo), entries=entries, pool=pool,
                         now=5000.0, queue_path=str(qpath))
    assert r["state"] == "ok"
    assert pool.calls == 1, "仅 ok 的 v_ok 调池；队列不改池"
    q = r["queue"]
    assert q["write_failed"] == 0 and q["bad_lines"] == 1
    # old valid v_abs + existing bad line 保留
    raw = qpath.read_bytes()
    assert raw.startswith(prefix + bad_line)
    lines = [json.loads(x) for x in raw.decode("utf-8").splitlines()
             if x.strip() and x.strip() != "not-json-line"]
    assert [x["verdict_key"] for x in lines] == sorted(
        x["verdict_key"] for x in lines)
    by_pid = {x["patch_id"]: x for x in lines}
    assert set(by_pid) == {"v_type", "v_abs", "v_amb"}
    assert "v_dup" not in by_pid and "v_ok" not in by_pid
    expected_fields = {"schema", "verdict_key", "patch_id", "file",
                       "issue_type", "reason_kind", "status",
                       "already_applied", "candidates", "ts",
                       "pool_revision"}
    rev = vf.compute_pool_revision(entries)
    for row in lines:
        assert set(row) == expected_fields
        assert row["schema"] == "verify_feedback_unmapped_queue/493.v1"
        assert row["already_applied"] is False
        if row["patch_id"] == "v_abs" and row["ts"] == 1.0:
            assert row["pool_revision"] == "oldrev"  # 旧行原样保留
        else:
            assert row["ts"] == 5000.0
            assert row["pool_revision"] == rev
        assert row["candidates"] == [] or row["status"] == "pending_human"
        for bad_k in ("original_code", "modified_code", "description", "desc"):
            assert bad_k not in row
    t = by_pid["v_type"]
    assert t["reason_kind"] == "type_mismatch" and t["status"] == "isolated"
    assert by_pid["v_abs"]["reason_kind"] == "file_absent"
    assert by_pid["v_abs"]["status"] == "isolated"
    amb = by_pid["v_amb"]
    assert amb["reason_kind"] == "ambiguous" and amb["status"] == "pending_human"
    assert len(amb["candidates"]) == 10
    for c in amb["candidates"]:
        for ck in ("dedup_key", "patch_id", "file", "issue_type", "ts"):
            assert ck in c
    # 二次调用：dedupe，不追加、字节不变
    before = qpath.read_bytes()
    r2 = vf.feedback_once(base_dir=str(evo), entries=entries, pool=_FakePool(),
                          now=5001.0, queue_path=str(qpath))
    assert r2["queue"]["appended"] == 0
    assert r2["queue"]["bad_lines"] == 1
    assert r2["queue"]["duplicates"] >= 2
    assert qpath.read_bytes() == before


# ============================================================ T7 dry_run / 失败隔离
def test_t7_dry_run_switch_off_and_write_failure(tmp_path, monkeypatch):
    entries = _entries_base()
    verdicts = _verdicts_mix()
    evo = tmp_path / "evo"
    evo.mkdir()
    (evo / "effect_verify.json").write_text(
        json.dumps({"verdicts": verdicts}, ensure_ascii=False), encoding="utf-8")
    qpath = tmp_path / "q_test" / "queue.jsonl"
    real_open = builtins.open
    queue_opens = []

    def _open_guard(file, *a, **k):
        if os.path.abspath(str(file)) == os.path.abspath(str(qpath)):
            queue_opens.append((a, k))
        return real_open(file, *a, **k)

    # dry_run 开：队列文件零创建/零打开/零读取
    _set_switch(monkeypatch, True)
    vf.m49493_reset_negcache()
    monkeypatch.setattr(builtins, "open", _open_guard)
    r_dry = vf.feedback_once(base_dir=str(evo), entries=entries,
                             pool=_FakePool(), now=6000.0, dry_run=True,
                             queue_path=str(qpath))
    assert r_dry["state"] == "ok"
    assert r_dry["queue"]["appended"] == 0
    assert r_dry["queue"]["write_failed"] == 0
    assert queue_opens == []
    assert not os.path.exists(str(qpath))
    assert not os.path.isdir(str(tmp_path / "q_test"))

    # 开关关：即使 queue 已存在也零打开/零读取/不改字节；无 queue 返回键
    qpath.parent.mkdir(parents=True)
    qpath.write_bytes(b"seed\n")
    seed = qpath.read_bytes()
    queue_opens.clear()
    _set_switch(monkeypatch, False)
    r_off = vf.feedback_once(base_dir=str(evo), entries=entries,
                             pool=_FakePool(), now=6001.0,
                             queue_path=str(qpath))
    assert queue_opens == []
    assert qpath.read_bytes() == seed
    assert "queue" not in r_off and "negcache" not in r_off

    # 写失败：只计 write_failed + WARNING，不影响主流程 stats/ledger/pool
    _set_switch(monkeypatch, True)
    vf.m49493_reset_negcache()
    warns = []
    monkeypatch.setattr(vf._module_logger, "warning",
                        lambda fmt, *a, **k: warns.append(fmt % a if a else fmt))
    def _open_fail_write(file, *a, **k):
        if (os.path.abspath(str(file)) == os.path.abspath(str(qpath))
                and a and "a" in str(a[0])):
            raise OSError("queue write denied")
        return real_open(file, *a, **k)

    monkeypatch.setattr(builtins, "open", _open_fail_write)
    p_fail = _FakePool()
    evo2 = tmp_path / "evo2"
    evo2.mkdir()
    (evo2 / "effect_verify.json").write_text(
        json.dumps({"verdicts": verdicts}, ensure_ascii=False), encoding="utf-8")
    r_fail = vf.feedback_once(base_dir=str(evo2), entries=entries, pool=p_fail,
                              now=6002.0, queue_path=str(qpath),
                              dry_run=True)  # 先验证 dry_run 不写
    assert r_fail["queue"]["write_failed"] == 0
    # dry_run=False 下写失败隔离
    r_fail2 = vf.feedback_once(base_dir=str(evo2), entries=entries,
                               pool=p_fail, now=6002.0,
                               queue_path=str(qpath))
    assert r_fail2["state"] == "ok"
    assert r_fail2["queue"]["write_failed"] == 1
    assert r_fail2["queue"]["appended"] == 0
    assert any("[493.493][A203-VF队列] 写入失败" in m for m in warns)
    assert qpath.read_bytes() == seed
    # note_verify_feedback 调用次数不受队列影响（仅 ok verdict 调用）
    assert p_fail.calls == 1


# ============================================================ T8 生产等效 98 条 fixture
def test_t8_equivalent_98_queue_repeat_dedupe(tmp_path, monkeypatch):
    _set_switch(monkeypatch, True)
    vf.m49493_reset_negcache()
    entries = []
    verdicts = {}
    for i in range(78):
        f = "src/f%02d.py" % i
        entries.append({"dedup_key": "tm%02d" % i,
                        "patch_id": "p_tm%02d" % i,
                        "file": f, "issue_type": "dead_code",
                        "line": i + 1})
        verdicts["v_tm%02d" % i] = {
            "patch_id": "v_tm%02d" % i, "file": f,
            "issue_type": "silent_exception", "passed": True,
            "verified_at": 1000.0 + i, "reason": "type mismatch"}
    for i in range(12):
        f = "missing/m%02d.py" % i
        verdicts["v_fa%02d" % i] = {
            "patch_id": "v_fa%02d" % i, "file": f,
            "issue_type": "x", "passed": (None if i % 2 else True),
            "verified_at": 2000.0 + i, "reason": "file absent"}
    entries.append({"dedup_key": "amb0", "patch_id": "p_amb0",
                    "file": "src/amb.py", "issue_type": "dead_code",
                    "line": 1})
    entries.append({"dedup_key": "amb1", "patch_id": "p_amb1",
                    "file": "src/amb.py", "issue_type": "dead_code",
                    "line": 2})
    for i in range(8):
        verdicts["v_amb%d" % i] = {
            "patch_id": "v_amb%d" % i, "file": "src/amb.py",
            "issue_type": "dead_code", "passed": True,
            "verified_at": 3000.0 + i, "reason": "ambiguous"}
    applied = {}
    for i in range(11):
        pid = "v_done%d" % i
        verdicts[pid] = {"patch_id": pid, "file": "src/done.py",
                         "issue_type": "x", "passed": True,
                         "verified_at": 4000.0 + i, "reason": "done"}
        applied[vf.feedback_key(pid, 4000.0 + i, True)] = {
            "patch_id": pid, "dedup_key": "done%d" % i}
    assert len(verdicts) == 109
    evo = tmp_path / "evo"
    evo.mkdir()
    (evo / "effect_verify.json").write_text(
        json.dumps({"verdicts": verdicts}, ensure_ascii=False), encoding="utf-8")
    (evo / "verify_feedback_ledger.json").write_text(
        json.dumps({"schema": "evolution_verify_feedback/350.v1",
                    "applied": applied}, ensure_ascii=False), encoding="utf-8")
    qpath = tmp_path / "queue98.jsonl"
    sentinel = _SentinelPool()
    r1 = vf.feedback_once(base_dir=str(evo), entries=entries, pool=sentinel,
                          now=1798880000.0, queue_path=str(qpath))
    assert r1["state"] == "ok"
    assert sentinel.calls == 0
    rows = [json.loads(x) for x in qpath.read_text(encoding="utf-8").splitlines()
            if x.strip()]
    assert len(rows) == 98
    from collections import Counter
    assert Counter(x["reason_kind"] for x in rows) == {
        "type_mismatch": 78, "file_absent": 12, "ambiguous": 8}
    assert Counter(x["status"] for x in rows) == {
        "isolated": 90, "pending_human": 8}
    assert all(x["already_applied"] is False for x in rows)
    assert len({x["verdict_key"] for x in rows}) == 98
    assert [x["verdict_key"] for x in rows] == sorted(
        x["verdict_key"] for x in rows)
    assert r1["queue"]["appended"] == 98
    sha1 = hashlib.sha256(qpath.read_bytes()).hexdigest()
    r2 = vf.feedback_once(base_dir=str(evo), entries=entries, pool=sentinel,
                          now=1798880001.0, queue_path=str(qpath))
    assert r2["queue"]["appended"] == 0
    assert r2["queue"]["duplicates"] == 98
    assert len([x for x in qpath.read_text(encoding="utf-8").splitlines()
                if x.strip()]) == 98
    assert hashlib.sha256(qpath.read_bytes()).hexdigest() == sha1
    assert sentinel.calls == 0
