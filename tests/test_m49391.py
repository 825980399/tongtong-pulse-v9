"""493.91 批 · 运行信息第二通道 + 493.89 偏差收口。"""
import io
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


def _read(_rel: str) -> str:
    return io.open(os.path.join(_ROOT, _rel), encoding="utf-8").read()


# ══════════ 刀3（P2）：锁等待阈值进 config ══════════

def test_m49391_knife3_default_value_unchanged(monkeypatch):
    """默认 50.0 与 493.89 硬编码逐字一致。"""
    import config
    from nucleus.self_inspector import SelfInspector
    monkeypatch.setattr(config, "M49391_LOCK_WAIT_WARN_MS", 50.0, raising=False)
    _s = SelfInspector.__new__(SelfInspector)
    assert _s._m49391_lock_wait_warn_ms() == 50.0


def test_m49391_knife3_reads_config(monkeypatch):
    """改 config 后按新值判定。"""
    import config
    from nucleus.self_inspector import SelfInspector
    monkeypatch.setattr(config, "M49391_LOCK_WAIT_WARN_MS", 30.0, raising=False)
    _s = SelfInspector.__new__(SelfInspector)
    assert _s._m49391_lock_wait_warn_ms() == 30.0


def test_m49391_knife3_missing_key_falls_back(monkeypatch):
    """config 缺键 ⇒ 回退 50.0（不崩）。"""
    import config
    from nucleus.self_inspector import SelfInspector
    monkeypatch.delattr(config, "M49391_LOCK_WAIT_WARN_MS", raising=False)
    _s = SelfInspector.__new__(SelfInspector)
    assert _s._m49391_lock_wait_warn_ms() == 50.0


def test_m49391_knife3_judgement_still_threshold_based():
    """判定逻辑不变：p95 >= 阈值才告警。"""
    _s = _read("nucleus/self_inspector.py")
    assert "_m49391_lock_wait_warn_ms()" in _s
    assert "float(_p95) < self._m49391_lock_wait_warn_ms()" in _s
    # 不得再引用旧硬编码
    assert "self.M49389_LOCK_WAIT_WARN_MS" not in _s


def test_m49391_knife3_config_present():
    import config
    assert float(config.M49391_LOCK_WAIT_WARN_MS) == 50.0


# ══════════ 刀1（P1）：print 第二通道 stdout/stderr tee ══════════

def _tee():
    from nucleus import stdout_tee as _t
    return _t


def test_m49391_knife1_switch_off_no_install(monkeypatch):
    """开关关 ⇒ 不安装、sys.stdout 不被替换。"""
    import config
    import sys as _s
    monkeypatch.setattr(config, "ENABLE_M49391_STDOUT_TEE", False, raising=False)
    _t = _tee()
    _t._INSTALLED = False
    _before = _s.stdout
    _r = _t.install()
    assert _r["installed"] is False and _r["reason"] == "disabled"
    assert _s.stdout is _before


def test_m49391_knife1_refuse_when_no_handler(monkeypatch):
    """pulse 无 handler ⇒ 拒绝安装（装了也没地方落盘）。"""
    import config
    import logging as _lg
    monkeypatch.setattr(config, "ENABLE_M49391_STDOUT_TEE", True, raising=False)
    _t = _tee()
    _t._INSTALLED = False
    _pulse = _lg.getLogger("pulse")
    _saved = list(_pulse.handlers)
    for _h in _saved:
        _pulse.removeHandler(_h)
    try:
        _r = _t.install()
        assert _r["installed"] is False
        assert "无 handler" in _r["reason"]
    finally:
        for _h in _saved:
            _pulse.addHandler(_h)


def test_m49391_knife1_refuse_when_stream_handler(monkeypatch):
    """存在指向 stdout 的 StreamHandler ⇒ 拒绝安装（防死循环）。"""
    import config
    import logging as _lg
    monkeypatch.setattr(config, "ENABLE_M49391_STDOUT_TEE", True, raising=False)
    _t = _tee()
    _t._INSTALLED = False
    _pulse = _lg.getLogger("pulse")
    _saved = list(_pulse.handlers)
    for _h in _saved:
        _pulse.removeHandler(_h)
    _bad = _lg.StreamHandler()
    _pulse.addHandler(_bad)
    try:
        _r = _t.install()
        assert _r["installed"] is False
        assert "StreamHandler" in _r["reason"]
    finally:
        _pulse.removeHandler(_bad)
        for _h in _saved:
            _pulse.addHandler(_h)


def test_m49391_knife1_tee_lands_in_file(monkeypatch, tmp_path):
    """开关开 + 文件 handler ⇒ print 内容落盘（第二通道打通）。"""
    import config
    import logging as _lg
    import sys as _s
    monkeypatch.setattr(config, "ENABLE_M49391_STDOUT_TEE", True, raising=False)
    _t = _tee()
    _t._INSTALLED = False
    _t._DEDUP.clear()
    _t._RATE.clear()
    for _k in list(_t._STATS["lines"]):
        _t._STATS["lines"][_k] = 0
    _pulse = _lg.getLogger("pulse")
    _saved = list(_pulse.handlers)
    for _h in _saved:
        _pulse.removeHandler(_h)
    _p = str(tmp_path / "tee.log")
    _fh = _lg.FileHandler(_p, encoding="utf-8")
    _pulse.addHandler(_fh)
    _pulse.setLevel(_lg.DEBUG)
    _old_out = _s.stdout
    try:
        _r = _t.install()
        assert _r["installed"] is True, _r
        _marker = "tee-marker-49391"
        print(_marker)
        _s.stdout.flush()
        _fh.flush()
        _txt = io.open(_p, encoding="utf-8").read()
        assert _marker in _txt, "print 内容未落盘"
    finally:
        _s.stdout = _old_out
        _pulse.removeHandler(_fh)
        _fh.close()
        for _h in _saved:
            _pulse.addHandler(_h)
        _t._INSTALLED = False


def test_m49391_knife1_dedup_and_rate_limit():
    """去重窗口 + 每秒上限（tee_dropped 增长）。"""
    _t = _tee()
    _t._DEDUP.clear()
    _t._RATE.clear()
    _t._STATS["dup_suppressed"] = 0
    _t._STATS["tee_dropped"] = 0
    _ts = _t._TeeStream(io.StringIO(), "stdout")
    for _ in range(5):
        _ts._tee("same-line")
    assert int(_t._STATS["dup_suppressed"]) >= 4, _t._STATS
    # 限流：灌 200 条不同内容
    _t._RATE.clear()
    for _i in range(200):
        _ts._tee(f"flood-{_i}")
    assert int(_t._STATS["tee_dropped"]) > 0, _t._STATS


def test_m49391_knife1_stats_exposed():
    _st = _tee().get_stats()
    for _k in ("installed", "enabled", "lines", "dup_suppressed",
               "tee_dropped", "note"):
        assert _k in _st
    assert "子进程未纳管" in _st["note"]


def test_m49391_knife1_installed_after_logger_init():
    """安装点必须在 `init_framework_logger()` 之后。"""
    _s = _read("main.py")
    _i_log = _s.find("self._logger = init_framework_logger()")
    _i_tee = _s.find("_m49391_tee_install()")
    assert _i_log > 0 and _i_tee > 0
    assert _i_tee > _i_log, "tee 必须在日志系统初始化之后安装"


# ══════════ 刀6（P2）：器官名按类型查找 ══════════

def test_m49391_knife6_switch_default_off():
    import config
    assert config.ENABLE_M49391_ORGAN_LOOKUP_BY_TYPE is False


def test_m49391_knife6_switch_off_keeps_name_lookup():
    """开关关：走旧逻辑（`.get("心脏")` 仍存在）。"""
    _s = _read("main.py")
    assert '_m49391_organs.get("心脏")' in _s


def test_m49391_knife6_type_lookup_present():
    """开关开时有 isinstance(v, PulseHeart) 的查找。"""
    _s = _read("main.py")
    assert "isinstance(_ob91, _PH91)" in _s
    assert "ENABLE_M49391_ORGAN_LOOKUP_BY_TYPE" in _s


def test_m49391_knife6_name_fallback_kept():
    """红线：不得删除字符串「心脏」回退。"""
    _s = _read("main.py")
    assert '"心脏"' in _s


def test_m49391_knife6_registry_untouched():
    """注册表与 _create_organ 未动。"""
    _s = _read("main.py")
    assert '"心脏", "PulseHeart"' in _s or "PulseHeart, \"心脏\"" in _s
