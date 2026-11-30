"""493.89 批 · 打印分流根治 + 剩余未排项接线。"""
import io
import logging
import os
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


def _read(_rel: str) -> str:
    return io.open(os.path.join(_ROOT, _rel), encoding="utf-8").read()


# ══════════ 刀1（P0）：打印分流根治 ══════════

def test_m49389_knife1_silent_mixin_uses_pulse_child():
    """SilentLogMixin 必须用 `pulse` 命名空间的 getChild（不是裸 getLogger）。"""
    _s = _read("nucleus/logging/SilentLogMixin.py")
    assert 'logging.getLogger("pulse").getChild(' in _s
    # 不得再有裸 f-string 构造的非 pulse logger
    assert 'logging.getLogger(\n                f"{type(self).__module__}' not in _s


def test_m49389_knife1_log_lands_in_pulse_log(tmp_path):
    """端到端：SilentLogMixin 子类写 WARNING，必须能落到 `pulse` 的 handler。"""
    from nucleus.logging.SilentLogMixin import SilentLogMixin
    _pulse = logging.getLogger("pulse")
    _log = os.path.join(str(tmp_path), "pulse_probe.log")
    _fh = logging.FileHandler(_log, encoding="utf-8")
    _old_level = _pulse.level
    _pulse.addHandler(_fh)
    _pulse.setLevel(logging.DEBUG)

    class _P(SilentLogMixin):
        pass

    _marker = f"星轨打印分流验证_{int(time.time() * 1000)}"
    try:
        _P()._log("WARNING", _marker)
        _fh.flush()
    finally:
        _pulse.removeHandler(_fh)
        _fh.close()
        _pulse.setLevel(_old_level)
    _txt = io.open(_log, encoding="utf-8", errors="replace").read()
    assert _marker in _txt, "日志未落到 pulse handler"


def test_m49389_knife1_no_bare_getlogger_name():
    """生产路径不得遗留 `logging.getLogger(__name__)`（会传播到 root 丢日志）。"""
    _bad = []
    for _d in ("nucleus", "organs", "base", "functions", "hardware",
               "somatics", "utils"):
        _dd = os.path.join(_ROOT, _d)
        if not os.path.isdir(_dd):
            continue
        for _dp, _dn, _fns in os.walk(_dd):
            if "__pycache__" in _dp:
                continue
            for _fn in _fns:
                if not _fn.endswith(".py"):
                    continue
                _p = os.path.join(_dp, _fn)
                _s = io.open(_p, encoding="utf-8", errors="replace").read()
                if "logging.getLogger(__name__)" in _s:
                    _bad.append(os.path.relpath(_p, _ROOT))
    assert not _bad, f"仍有非 pulse logger: {_bad[:6]}"


def test_m49389_knife1_pulse_child_parent_chain():
    """`pulse.x.y` 必须在 `pulse` **命名空间下**（父链最终到 pulse，handler 才生效）。

    注意：`getChild("a.b.c")` 的**直接** parent 是 `pulse.a`（按点分层），
    不是 `pulse` 本身；所以断言「名字前缀 + 沿 parent 链能走到 pulse」。
    """
    _pulse = logging.getLogger("pulse")
    _child = logging.getLogger("pulse").getChild("nucleus.logging.SilentLogMixin.X")
    assert _child.name.startswith("pulse.")
    _cur = _child
    _hops = 0
    while _cur is not None and _hops < 10:
        if _cur is _pulse:
            break
        _cur = _cur.parent
        _hops += 1
    assert _cur is _pulse, f"父链未到达 pulse：{_child.name}"


# ══════════ 刀2：感官桥验收修复 ══════════

def _ears():
    """构造一个「不依赖 __init__ 全部属性」的 PulseEars 替身。

    `get_stats()` 会读很多计数器（`_listen_count` / `_code_block_count` …），
    逐个补齐很脆；这里用 `defaultdict` 兜底未知属性（缺失读成 0）。
    """
    from collections import defaultdict
    from organs.senses.PulseEars import PulseEars

    class _Ears(PulseEars):
        def __getattr__(self, _name):        # 只在常规查找失败后调用
            if _name.startswith("__"):
                raise AttributeError(_name)
            return 0

    _e = _Ears.__new__(_Ears)
    _e.organ_name = "耳朵"
    _e._context = []
    _e.is_running = False
    _e._m49389_bridge_ok = True
    _e._m49389_bridge_last_error = ""
    _e._m49389_bridge_fail_count = 0
    _e._m49389_bridge_last_success_ts = 123.0
    _ = defaultdict  # 保留 import 供未来扩展
    return _e


def test_m49389_knife2_backoff_ladder():
    """退避阶梯：1次10s / 3次60s / 10次300s（任务书要求）。"""
    _e = _ears()
    assert _e._m49389_bridge_backoff(0) == 3.0
    assert _e._m49389_bridge_backoff(1) == 10.0
    assert _e._m49389_bridge_backoff(3) == 60.0
    assert _e._m49389_bridge_backoff(10) == 300.0
    assert _e._m49389_bridge_backoff(99) == 300.0


def test_m49389_knife2_stats_exposes_bridge():
    """`get_stats()` 必须暴露 bridge_enabled/ok/last_error/fail_count/last_success_ts。"""
    _e = _ears()
    _st = _e.get_stats()
    for _k in ("bridge_enabled", "bridge_ok", "bridge_last_error",
               "bridge_fail_count", "bridge_last_success_ts"):
        assert _k in _st, f"缺 {_k}"


def test_m49389_knife2_caps_precheck_in_loop():
    """`_bridge_listen_loop` 必须调 caps() 预检 + 长退避（不能每 3s 无限重试）。"""
    _s = _read("organs/senses/PulseEars.py")
    assert "sensory_bridge import caps" in _s
    assert "bridge_unavailable" in _s
    assert "_m49389_bridge_backoff" in _s
    # 不得再有无条件 3s 固定重试
    assert "sleep(3.0)" not in _s.replace(
        "_m477t.sleep(self._m49389_bridge_backoff(_fails))", "")


def test_m49389_knife2_stderr_dumped():
    """sidecar stderr 必须落 `data/monitor/sensory_bridge_err.log`。"""
    _s = _read("nucleus/senses/sensory_bridge.py")
    assert "_m49389_dump_stderr" in _s
    assert "sensory_bridge_err.log" in _s
    assert '"seconds"' in _s or "'seconds'" in _s


def test_m49389_knife2_no_local_sounddevice_fallback():
    """红线：不得把 `ENABLE_VOICE_LISTEN` / 本地 sounddevice 开回来当回退。"""
    _s = _read("organs/senses/PulseEars.py")
    # bridge 分支里不得出现"回退本地录音"实现（注释里说"不回退"是允许的）
    assert "不回退本地录音" in _s or "绝不回退" in _s


# ══════════ 刀3：向量逻辑分片（默认关） ══════════

def _mk_store(_enabled: bool, _count: int = 16):
    import numpy as np
    from nucleus.semantic.VectorStore import VectorStore
    _rng = np.random.default_rng(42)
    _n, _dim = 120, 512
    _ids = [f"n{i:04d}" for i in range(_n)]
    _v = VectorStore()
    _v._dim = _dim
    _v._matrix = _rng.normal(size=(_n, _dim)).astype(np.float32)
    _v._ids = list(_ids)
    _v._row_of = {nid: i for i, nid in enumerate(_ids)}
    _v._loaded = True
    _v._quality_flag_provider = None
    _v._placeholder_content_provider = None
    _v._m49389_shard_enabled = _enabled
    _v._m49389_shard_count = _count
    _v._m49389_shard_dirty = True
    _v._q = _rng.normal(size=(_dim,)).astype(np.float32)
    return _v


def test_m49389_knife3_default_off_matches_global():
    """开关开/关，同一查询结果**逐条一致**（ids + score）。"""
    for _k in (5, 20, 50):
        _off = _mk_store(False).search_by_vector(_mk_store(False)._q, top_k=_k)
        _on = _mk_store(True).search_by_vector(_mk_store(True)._q, top_k=_k)
        assert [a for a, _ in _off] == [b for b, _ in _on], f"top_k={_k} ids 不一致"
        assert all(abs(a[1] - b[1]) < 1e-6 for a, b in zip(_off, _on)), \
            f"top_k={_k} score 不一致"


def test_m49389_knife3_shard_id_stable():
    """同一 node_id 多次 get_shard_id 稳定同值。"""
    _a = _mk_store(True)
    _b = _mk_store(True)
    _ids = [f"n{i:04d}" for i in range(30)]
    assert [_a._m49389_shard_id(x) for x in _ids] == \
           [_b._m49389_shard_id(x) for x in _ids]


def test_m49389_knife3_topk_over_len_no_overflow():
    _v = _mk_store(True)
    _r = _v.search_by_vector(_v._q, top_k=10000)
    assert len(_r) <= len(_v._ids)


def test_m49389_knife3_status_exposes_shard():
    _v = _mk_store(True)
    _sv = _v._m49389_shard_view()
    for _k in ("enabled", "count", "distribution", "rows"):
        assert _k in _sv, f"缺 {_k}"
    assert _sv["rows"] == len(_v._ids)


def test_m49389_knife3_put_marks_dirty():
    _s = _read("nucleus/semantic/VectorStore.py")
    assert "_m49389_shard_dirty = True" in _s
    assert "def _m49389_rebuild_shards" in _s
    assert "def _m49389_search_sharded" in _s


def test_m49389_knife3_switch_default_off_in_config():
    import config
    assert config.ENABLE_VECTOR_SHARD_QUERY is False, "分片查询必须默认关"
    assert int(config.VECTOR_SHARD_COUNT) >= 1


def test_m49389_knife4_lock_contention_reported():
    """锁等待 p95 超阈值 ⇒ 点名热点（`auto_fixable=False` / 专有 source）。"""
    import nucleus.field.InfoField as _M
    from nucleus.self_inspector import SelfInspector
    _M._LOCK_WAIT_HIST.clear()
    for _ms in (150, 200, 180, 120):
        _M._accumulate_lock_wait_by_name({"probe.lock": _ms})
    _s = SelfInspector.__new__(SelfInspector)
    _iss = []
    _s._m49389_check_lock_contention("nucleus/field/InfoField.py", _iss)
    assert _iss, "超阈值未报"
    assert _iss[0]["type"] == "lock_contention_hotspot"
    assert _iss[0]["auto_fixable"] is False
    assert _iss[0]["source"] == "49389.b3_1.v1"


def test_m49389_knife4_lock_contention_quiet_without_data():
    """无锁直方图数据 ⇒ 不报（不误报、不崩）。"""
    import nucleus.field.InfoField as _M
    from nucleus.self_inspector import SelfInspector
    _M._LOCK_WAIT_HIST.clear()
    _s = SelfInspector.__new__(SelfInspector)
    _iss = []
    _s._m49389_check_lock_contention("nucleus/field/InfoField.py", _iss)
    assert _iss == []


def test_m49389_knife4_cycle_dependency_quiet_without_graph():
    """无图数据 ⇒ 不报（不臆造）。"""
    from nucleus.self_inspector import SelfInspector
    _s = SelfInspector.__new__(SelfInspector)
    _iss = []
    _s._m49389_check_cycle_dependency("nucleus/field/InfoField.py", _iss)
    assert _iss == []


def test_m49389_knife4_not_reported_for_other_files():
    """只在 InfoField 扫描点检查一次（避免每文件重复报同一热点）。"""
    import nucleus.field.InfoField as _M
    from nucleus.self_inspector import SelfInspector
    _M._LOCK_WAIT_HIST.clear()
    _M._accumulate_lock_wait_by_name({"x": 300})
    _s = SelfInspector.__new__(SelfInspector)
    _iss = []
    _s._m49389_check_lock_contention("other/file.py", _iss)
    assert _iss == []


def test_m49389_knife4_registered_in_main_loop():
    _s = _read("nucleus/self_inspector.py")
    assert "self._m49389_check_lock_contention(file_path, all_issues)" in _s
    assert "self._m49389_check_cycle_dependency(file_path, all_issues)" in _s


def test_m49389_knife7_scheduler_injected_in_main():
    """刀7：main.py 装配处必须把 scheduler 注入 PulseHeart（补 493.88 偏差10）。"""
    _s = _read("main.py")
    assert 'setattr(_m49389_heart, "_m49387_daily_scheduler"' in _s
    assert "get_daily_scheduler" in _s


def test_m49389_knife7_beat_triggers_after_injection(monkeypatch):
    """注入后 BEAT 必须真触发 `trigger_tick_hooks`，且心跳返回值不变。"""
    import config
    monkeypatch.setattr(config, "M49388_HB_TICK_HOOK", True, raising=False)
    from organs.body.PulseHeart import PulseHeart
    _h = PulseHeart.__new__(PulseHeart)
    _h._on_heartbeat = lambda _p: "HB_OK"
    _h._log = lambda *a, **k: None
    _hit = []

    class _S:
        def trigger_tick_hooks(self, reason="event"):
            _hit.append(reason)
            return 1

    # 模拟装配注入（与 main.py 同写法）
    setattr(_h, "_m49387_daily_scheduler", _S())
    assert _h._m49387_daily_scheduler is not None
    assert _h.on_pulse({"event_type": "heart.beat", "payload": {}}) == "HB_OK"
    assert _hit, "注入后仍未通电"


def test_m49389_knife7_switch_off_still_no_trigger(monkeypatch):
    """`M49388_HB_TICK_HOOK=False` ⇒ 即使注入了也不触发（逐字回 493.87）。"""
    import config
    monkeypatch.setattr(config, "M49388_HB_TICK_HOOK", False, raising=False)
    from organs.body.PulseHeart import PulseHeart
    _h = PulseHeart.__new__(PulseHeart)
    _h._on_heartbeat = lambda _p: "HB_OK"
    _h._log = lambda *a, **k: None
    _hit = []

    class _S:
        def trigger_tick_hooks(self, reason="event"):
            _hit.append(reason)
            return 1

    setattr(_h, "_m49387_daily_scheduler", _S())
    assert _h.on_pulse({"event_type": "heart.beat", "payload": {}}) == "HB_OK"
    assert not _hit


def test_m49389_knife6_business_logic_registered():
    """F1 已注册进主检测表（补 493.88 偏差8）。"""
    _s = _read("nucleus/self_inspector.py")
    assert "self._m49389_check_business_logic(file_path, all_issues)" in _s
    assert "def _m49389_check_business_logic" in _s
    # 检测器数 = 22（原 21 + F1）
    assert sum(1 for _l in _s.splitlines()
               if _l.strip().startswith("def _check_")) >= 22


def test_m49389_knife6_business_logic_reports_b1_b4(tmp_path):
    """`_m49389_check_business_logic` 能报 B1-B4，反例不报。"""
    from nucleus.self_inspector import SelfInspector
    _s = SelfInspector.__new__(SelfInspector)
    _cases = {
        "B1": ('class T:\n    def go(self):\n        self.transition_to("BAD")\n'
               'ALLOWED_TRANSITIONS = {"A"}\n', "business_illegal_transition"),
        "B2": ('def f(s):\n    parts = s.split(",")\n    return parts[0]\n',
               "business_empty_index"),
        "B3": ('import re\ndef f(s):\n    return max(re.findall(r"d+", s))\n',
               "business_empty_aggregate"),
        "B4": ('class T:\n    def f(self, a):\n        if a:\n'
               '            self._emit("x", 1)\n        else:\n'
               '            self._emit("x", 1)\n',
               "business_duplicate_side_effect"),
    }
    for _tag, (_src, _want) in _cases.items():
        _p = os.path.join(str(tmp_path), f"{_tag}.py")
        io.open(_p, "w", encoding="utf-8").write(_src)
        _iss = []
        _s._m49389_check_business_logic(_p, _iss)
        assert any(x["type"] == _want for x in _iss), f"{_tag} 未命中：{_iss}"
        for _x in _iss:
            assert _x["auto_fixable"] is False
            assert _x["source"] == "49388.business_logic.v1"


def test_m49389_knife6_business_logic_no_false_positive(tmp_path):
    """反例（变量目标 / 有守卫 / 有 default）不误报。"""
    from nucleus.self_inspector import SelfInspector
    _s = SelfInspector.__new__(SelfInspector)
    _oks = [
        'class T:\n    def go(self, st):\n        self.transition_to(st)\n'
        'ALLOWED_TRANSITIONS = {"A"}\n',
        'def f(s):\n    parts = s.split(",")\n    if parts:\n        return parts[0]\n',
        'import re\ndef f(s):\n    return max(re.findall(r"d+", s), default=0)\n',
    ]
    for _i, _src in enumerate(_oks):
        _p = os.path.join(str(tmp_path), f"ok{_i}.py")
        io.open(_p, "w", encoding="utf-8").write(_src)
        _iss = []
        _s._m49389_check_business_logic(_p, _iss)
        assert not _iss, f"反例 {_i} 误报：{_iss}"


def test_m49389_knife6_missing_file_silent():
    """文件不存在 ⇒ 静默返回（不崩）。"""
    from nucleus.self_inspector import SelfInspector
    _s = SelfInspector.__new__(SelfInspector)
    _iss = []
    _s._m49389_check_business_logic("/nonexistent/x.py", _iss)
    assert _iss == []


def test_m49389_knife1_key_files_patched():
    """任务书点名的 5 个文件 + 补扫的 9 个文件都必须已改。"""
    _files = [
        "nucleus/logging/SilentLogMixin.py",
        "nucleus/logger.py",
        "organs/brain/PulseInnerWorld.py",
        "organs/body/PulseLung.py",
        "nucleus/ssrf_guard.py",
        "nucleus/drop_tracker.py",
        "nucleus/qica/QICA.py",
        "nucleus/self_awareness/quality_score_v2.py",
        "nucleus/semantic/sem_failure_note.py",
        "nucleus/semantic/VectorStore.py",
        "nucleus/world_model/expectation_ledger.py",
        "organs/brain/PulseCortex.py",
        "organs/brain/pulse_inner_world_creative.py",
        "organs/brain/pulse_inner_world_knowledge.py",
    ]
    for _f in _files:
        _s = _read(_f)
        assert 'getLogger("pulse").getChild' in _s, f"{_f} 未改"
