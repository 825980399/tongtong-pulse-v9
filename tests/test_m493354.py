# -*- coding: utf-8 -*-
import json, os, subprocess, sys, time
import pytest
from nucleus.evolution.patch_risk_downgrade import can_downgrade_patch
from nucleus.semantic.bridge_encoder import BridgeEncoder


def _row(pid):
    rows = {r['id']: r for r in json.load(open('data/patches/pending_patches.json', encoding='utf-8'))
            if r.get('status') == 'verified'}
    return rows[pid]


def test_j4_real_diff_0b34_equivalent():
    assert can_downgrade_patch(_row('patch_llm_1796895173_0b34'))[0] is True


def test_j5_real_diff_1d59_unicode_not_equiv():
    ok, why = can_downgrade_patch(_row('patch_llm_1797267317_1d59'))
    assert ok is False and why == 'string_token_changed'


def test_j6_real_diff_59e0_organ_not_equiv():
    assert can_downgrade_patch(_row('patch_llm_1797309454_59e0'))[0] is False


def test_j7_swapped_assert_not_equiv():
    r = dict(_row('patch_llm_1797213912_d994'))
    assert '"kwargs"' in r['modified_code']
    r['modified_code'] = r['modified_code'].replace('== "kwargs"', '== "other"')
    # 真实 diff 上人为篡改 with 内断言值
    assert can_downgrade_patch(r)[0] is False


def test_j11_j12_lock_formats(tmp_path):
    lp = tmp_path / 'spawn.lock'
    o = BridgeEncoder.__new__(BridgeEncoder); o._port_file = str(tmp_path / 'port.json')
    lp.write_text(f"999999\n{time.time():.3f}")
    fd = o._m352_lock_acquire(); assert fd is not None
    o._m352_lock_release(fd)
    lp.write_text("999999")
    fd = o._m352_lock_acquire(); assert fd is not None
    o._m352_lock_release(fd)
    fd = o._m352_lock_acquire()
    txt = lp.read_text(); o._m352_lock_release(fd)
    assert len(txt.splitlines()) == 2 and txt.splitlines()[0] == str(os.getpid())


def test_j1_j2_j3_warning_dedup(tmp_path, monkeypatch):
    import organs.core.PulseMetricsCollector as pm
    d = tmp_path / 'data' / 'patches'; d.mkdir(parents=True)
    def write_pending(n):
        rows = [{'status': 'verified'} for _ in range(n)]
        (d / 'pending_patches.json').write_text(json.dumps(rows), encoding='utf-8')
    (d / 'patch_history.json').write_text('[]', encoding='utf-8')
    (d / 'approval_trace.jsonl').write_text('', encoding='utf-8')
    logs = []
    monkeypatch.setattr(pm, '_module_logger', type('L', (), {
        'warning': lambda self, msg, *a: logs.append(msg % a if a else msg)})())
    monkeypatch.setattr(pm, '_M354_VERIFY_WARN_PAIR', None)
    write_pending(10)
    for _ in range(5):
        pm._m421_patch_chain_read(str(tmp_path))
    assert len(logs) == 1
    write_pending(11)
    pm._m421_patch_chain_read(str(tmp_path))
    assert len(logs) == 2
    with open(d / 'approval_trace.jsonl', 'w', encoding='utf-8') as f:
        f.write(json.dumps({'ts': time.time(), 'approved': True}) + '\n')
    pm._m421_patch_chain_read(str(tmp_path))
    assert len(logs) == 3
