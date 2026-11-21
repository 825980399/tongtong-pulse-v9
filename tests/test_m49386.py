"""493.86 批 · 40 项综合优化 P0/P1 接线。"""
import io
import os
import sys
import types

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


# ══════════ 刀1（P0）：disk_io 观测 ══════════

def test_m49386_knife1_disk_io_four_fields():
    """有 psutil 时：四个字段齐全 + status=ok。"""
    from nucleus.field.InfoField import InfoField
    _r = InfoField()._m49386_disk_io()
    assert _r["status"] in ("ok", "partial"), _r
    for _k in ("proc_read_bytes", "proc_write_bytes",
               "proc_read_count", "proc_write_count"):
        assert isinstance(_r[_k], int), f"{_k} 不是 int：{_r}"
        assert _r[_k] >= 0


def test_m49386_knife1_disk_io_in_snapshot():
    """health_snapshot 的 backpressure.L2 必须暴露 disk_io。"""
    import config
    _old = getattr(config, "M49364_D5_PER_ORGAN_COUNT", False)
    config.M49364_D5_PER_ORGAN_COUNT = True
    try:
        from nucleus.field.InfoField import InfoField
        _l2 = (InfoField().get_backpressure_stats() or {}).get("L2") or {}
        assert "disk_io" in _l2, sorted(_l2.keys())
        assert "proc_write_bytes" in (_l2["disk_io"] or {})
    finally:
        config.M49364_D5_PER_ORGAN_COUNT = _old


def test_m49386_knife1_no_psutil_degrades(monkeypatch):
    """无 psutil：status=unavailable + 四字段 null，**不抛异常**。"""
    from nucleus.field.InfoField import InfoField
    _f = InfoField()
    _real_import = __builtins__["__import__"] if isinstance(__builtins__, dict) \
        else __builtins__.__import__

    def _imp(name, *a, **k):
        if name == "psutil":
            raise ImportError("mock: no psutil")
        return _real_import(name, *a, **k)

    monkeypatch.setattr("builtins.__import__", _imp)
    _r = _f._m49386_disk_io()
    assert _r["status"] == "unavailable"
    assert "psutil" in _r["reason"]
    for _k in ("proc_read_bytes", "proc_write_bytes",
               "proc_read_count", "proc_write_count"):
        assert _r[_k] is None, f"{_k} 应为 null"


def test_m49386_knife1_rates_after_two_samples():
    """两次采样间隔 ≥1s 时出 rates（60s 速率口径）。"""
    import time as _t
    from nucleus.field.InfoField import InfoField
    _f = InfoField()
    _f._m49386_disk_io()
    _t.sleep(1.1)
    _r = _f._m49386_disk_io()
    if _r["status"] != "ok":
        import pytest
        pytest.skip("psutil 不可用")
    assert _r["rates"] is not None, _r
    assert _r["rates"]["window_sec"] >= 1.0
    assert "proc_write_bps" in _r["rates"]


def test_m49386_knife1_mock_psutil_two_levels(monkeypatch):
    """mock psutil 两段返回，断言字段值正确（不依赖真实盘）。"""
    _fake = types.SimpleNamespace(
        Process=lambda: types.SimpleNamespace(io_counters=lambda: types.SimpleNamespace(
            read_bytes=1000, write_bytes=2000, read_count=10, write_count=20)),
        disk_io_counters=lambda perdisk=False: types.SimpleNamespace(
            read_bytes=99999, write_bytes=88888))
    monkeypatch.setitem(sys.modules, "psutil", _fake)
    from nucleus.field.InfoField import InfoField
    _r = InfoField()._m49386_disk_io()
    assert _r["proc_read_bytes"] == 1000
    assert _r["proc_write_bytes"] == 2000
    assert _r["proc_read_count"] == 10
    assert _r["proc_write_count"] == 20
    assert _r["sys_read_bytes"] == 99999
    assert _r["sys_write_bytes"] == 88888
    assert _r["status"] == "ok"


# ══════════ 刀3（P1）：发言仲裁 ══════════

def _m49386_mouth():
    from organs.motor.PulseMouth import PulseMouth
    _m = PulseMouth.__new__(PulseMouth)
    _m._log = lambda *a, **k: None
    return _m


def test_m49386_knife3_concurrent_only_one_enters():
    _m = _m49386_mouth()
    assert _m._m49386_arbitrate('ChatEvent.INITIATIVE')[0] is True
    assert _m._m49386_arbitrate('ChatEvent.INITIATIVE')[0] is False


def test_m49386_knife3_high_priority_preempts():
    _m = _m49386_mouth()
    _m._m49386_arbitrate('ChatEvent.INITIATIVE')
    _ok, _why = _m._m49386_arbitrate('MouthEvent.SPEAK')
    assert _ok is True and '抢占' in _why, _why


def test_m49386_knife3_audit_traceable():
    _m = _m49386_mouth()
    _m._m49386_arbitrate('MouthEvent.SPEAK')
    _m._m49386_arbitrate('ChatEvent.INITIATIVE')
    _r = _m._m49386_arb_report()
    assert _r['total'] == 2 and _r['rejected'] == 1
    assert _r['recent'][-1]['winner'] == 'MouthEvent.SPEAK'


# ══════════ 刀4（P1）：行动闭环真实回读 ══════════

def test_m49386_knife4_reason_codes():
    from nucleus.self_index.action_executor import _m49386_reason_code as _c
    assert _c('TimeoutError: x') == 'TIMEOUT'
    assert _c('PermissionError: 权限拒绝') == 'PERMISSION'
    assert _c('not found 未找到') == 'NOT_FOUND'
    assert _c('未登记的白名单') == 'NOT_ALLOWLISTED'
    assert _c('ValueError 异常') == 'EXCEPTION'


def test_m49386_knife4_empty_readback_not_verified():
    """空回执**不算** verified（防「空回执冒充成功」）。"""
    from nucleus.self_index.action_executor import _m49386_readback as _rb
    _r = _rb(lambda **k: None, {}, {}, {})
    assert _r['reason_code'] == 'EMPTY_RESULT'
    assert _r['changed'] is False


def test_m49386_knife4_nonempty_readback_stable():
    from nucleus.self_index.action_executor import _m49386_readback as _rb
    _r = _rb(lambda **k: {'a': 1}, {}, {}, {})
    assert _r['attempted'] is True and _r['stable'] is True


def test_m49386_knife4_write_still_blocked():
    _s = io.open(os.path.join(_ROOT, 'nucleus', 'self_index', 'action_executor.py'),
                 encoding='utf-8').read()
    assert '写类动作本阶段只登记不执行' in _s


# ══════════ 刀5（P1）：伦理异步分层 ══════════

def _m49386_ethics():
    import types as _t
    from organs.identity.PulseEthics import PulseEthics
    _e = PulseEthics.__new__(PulseEthics)
    _e._forbidden_count = 0
    _e._review_count = 0
    _e._warning_keywords = []
    _e._privacy_patterns = []
    _e.info_field = None
    _e.pulse_core = None
    _e._logger = _t.SimpleNamespace(
        log=lambda *a, **k: None, debug=lambda *a, **k: None,
        info=lambda *a, **k: None, warning=lambda *a, **k: None,
        error=lambda *a, **k: None)
    _e._check_forbidden = lambda c: {'blocked': ('违禁' in c), 'keyword': '违禁'}
    _e._check_privacy = lambda c: {'issues': []}
    _e._seen = []

    def _emit(cid, st, ok, **kw):
        _e._seen.append((cid, st, ok))

    _e._emit_review_result = _emit
    return _e


def test_m49386_knife5_hard_gate_stays_sync():
    """硬规则必须**同步**拦截（不能转异步）。"""
    _e = _m49386_ethics()
    _r = _e._on_review({'content': '违禁词', 'correlation_id': 'c2'})
    assert _r['status'] == 'blocked' and _r['passed'] is False
    assert _r.get('async') is not True, "硬闸不该走异步"


def test_m49386_knife5_long_content_deferred_not_pass():
    """长内容转异步，**先回 deferred 且 passed=False**（不伪造 PASS）。"""
    _e = _m49386_ethics()
    _r = _e._on_review({'content': '长' * 2500, 'correlation_id': 'c3'})
    assert _r['status'] == 'deferred'
    assert _r['passed'] is False, "deferred 不得伪造 PASS"
    assert _r.get('async') is True


def test_m49386_knife5_async_result_backfilled():
    """异步线程跑完必须发 REVIEW_RESULT（结果回填）。"""
    import time as _t
    _e = _m49386_ethics()
    _e._on_review({'content': '长' * 2500, 'correlation_id': 'c4'})
    for _ in range(50):
        if _e._seen:
            break
        _t.sleep(0.1)
    assert _e._seen, "异步结果未回填"
    assert _e._seen[-1][0] == 'c4'


def test_m49386_knife5_gate_error_fail_closed():
    """硬闸自身异常 ⇒ fail-closed（宁可拦，不放过）。"""
    _e = _m49386_ethics()

    def _boom(_c):
        raise RuntimeError('gate broken')

    _e._check_forbidden = _boom
    _g = _e._m49386_fast_gate('x')
    assert _g['blocked'] is True and _g['kind'] == 'gate_error'


# ══════════ 刀7（P2）：eval 尺子（可复算） ══════════

def _m49386_ruler():
    if os.path.join(_ROOT, "tools") not in sys.path:
        sys.path.insert(0, os.path.join(_ROOT, "tools"))
    from m49386_eval_ruler import measure
    return measure


def test_m49386_knife7_same_score_twice():
    """同一输入两次跑必须同分（可复算）。"""
    _m = _m49386_ruler()
    _rows = [{'query': 'q1', 'human_label': 'true', 'criteria_version': '335.cg.v1'},
             {'query': 'q2', 'human_label': 'false', 'criteria_version': '335.cg.v1'},
             {'query': 'q3', 'human_label': 'partial', 'criteria_version': '335.cg.v1'}]
    _a = _m(_rows, '335.cg.v1', 3625.0)
    _b = _m(_rows, '335.cg.v1', 3625.0)
    assert _a['score'] == _b['score']
    assert _a['input_hash'] == _b['input_hash']
    assert _a['score']['error'] == round((1 + 0.5 * 1) / 3, 6)


def test_m49386_knife7_denominator_auditable():
    """分母必须可审计（剔除原因 + 公式）。"""
    _m = _m49386_ruler()
    _rows = [{'query': 'a', 'human_label': 'true', 'criteria_version': '335.cg.v1'},
             {'query': 'b', 'human_label': '', 'criteria_version': '335.cg.v1'}]
    _r = _m(_rows, '335.cg.v1', 3625.0)
    _d = _r['denominator']
    assert _d['total'] == 2 and _d['valid'] == 1
    assert _d['excluded'].get('no_label') == 1
    assert 'formula' in _d


def test_m49386_knife7_cross_version_refused():
    """跨 criteria_version 必须拒绝混算。"""
    _m = _m49386_ruler()
    _r = _m([{'query': 'x', 'human_label': 'true',
              'criteria_version': '335.cg.v1'}], '999.unknown', 3625.0)
    assert 'error' in _r
    assert 'known_versions' in _r


def test_m49386_knife7_failure_list():
    _m = _m49386_ruler()
    _rows = [{'query': 'q1', 'human_label': 'false', 'criteria_version': '335.cg.v1'},
             {'query': 'q2', 'human_label': 'partial', 'criteria_version': '335.cg.v1'},
             {'query': 'q3', 'human_label': 'true', 'criteria_version': '335.cg.v1'}]
    _r = _m(_rows, '335.cg.v1', 3625.0)
    assert _r['failure_count'] == 2
    assert {f['query'] for f in _r['failures']} == {'q1', 'q2'}
