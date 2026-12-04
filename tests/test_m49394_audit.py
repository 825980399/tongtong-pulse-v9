"""493.94 刀1 · H2S-01 控制器审计落盘（全部用 tmp_path，**禁止写生产**）。

★按星轨裁决 §六：「审计测试**必须用 `tmp_path`**，禁止写生产
`data/monitor/controller_audit.log`（493.92/493.93 已两次污染生产文件，不能再犯）」。
本文件所有用例的 `audit_log_path` 都指向 `tmp_path`，且末尾有一条
「生产文件未被创建」的守卫断言。
"""
import io
import json
import os
import sys
import threading

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

_PROD_AUDIT = os.path.join(_ROOT, "data", "monitor", "controller_audit.log")
# ★493.225A：增量判定基线（模块导入时快照；文件不存在记 0）
_TEST_START_SIZE = os.path.getsize(_PROD_AUDIT) if os.path.isfile(_PROD_AUDIT) else 0


def _ctl(tmp_path, name="controller_audit.log"):
    """构造只带审计所需状态的 controller 替身；`audit_log_path` 指到 tmp_path。"""
    from organs.motor.PulseController import PulseController
    _c = PulseController.__new__(PulseController)
    _c._permission_config = {
        "desktop_control_enabled": True,
        "command_blacklist": [],
        "audit_log_path": str(tmp_path / name),
    }
    _c._audit_log = []
    _c._audit_lock = threading.RLock()
    _c._current_load_level = lambda: "L1"
    _c._log = lambda *a, **k: None
    return _c


def _rows(path):
    return [json.loads(_l) for _l in
            io.open(path, encoding="utf-8").read().strip().splitlines() if _l]


# ══════════════════════════════════════════════════════════════════════

def test_m49394_knife1_persists_append_only(tmp_path):
    """append-only：两次写 ⇒ 两行，且第一行仍在（不是覆盖）。"""
    _c = _ctl(tmp_path)
    _p = str(tmp_path / "controller_audit.log")
    _c._write_audit("open_url", "https://a.com/1", "success")
    _c._write_audit("open_url", "https://a.com/2", "success")
    _r = _rows(_p)
    assert len(_r) == 2
    assert "https://a.com/1" in _r[0]["target"]
    assert "https://a.com/2" in _r[1]["target"]


def test_m49394_knife1_required_fields(tmp_path):
    """任务书要求的 7 个字段必须都在。"""
    _c = _ctl(tmp_path)
    _c._write_audit("open_url", "https://a.com/", "success",
                    detail="d", reason="r", source_organ="X")
    _row = _rows(str(tmp_path / "controller_audit.log"))[-1]
    for _k in ("operation", "target", "result", "reason",
               "source_organ", "load_level", "timestamp"):
        assert _k in _row, f"缺字段 {_k}"


def test_m49394_knife1_denied_is_recorded(tmp_path):
    """**允许与拒绝都记**（H2S-01 重点）。"""
    _c = _ctl(tmp_path)
    _c._write_audit("open_url", "http://127.0.0.1:1/", "denied",
                    detail="权限拒绝", reason="permission_denied")
    _row = _rows(str(tmp_path / "controller_audit.log"))[-1]
    assert _row["result"] == "denied"
    assert _row["reason"] == "permission_denied"
    assert "127.0.0.1" in _row["target"], "拒绝记录必须含完整 target"


def test_m49394_knife1_redacts_sensitive_query(tmp_path):
    """脱敏：敏感 query **值**换 `<redacted>`，host/path/非敏感值保留。"""
    _c = _ctl(tmp_path)
    _c._write_audit(
        "open_url",
        "https://api.example.com/v1/path?token=SECRET&wd=hello&signature=ZZZ",
        "success")
    _t = _rows(str(tmp_path / "controller_audit.log"))[-1]["target"]
    assert "SECRET" not in _t and "ZZZ" not in _t
    assert "<redacted>" in _t
    assert "api.example.com" in _t and "/v1/path" in _t
    assert "hello" in _t, "非敏感值应保留（可定位）"


def test_m49394_knife1_redact_all_sensitive_keys():
    """裁决 §三 的 10 个敏感键全部生效。"""
    from organs.motor.PulseController import PulseController
    _keys = ("token", "key", "secret", "password", "passwd", "auth",
             "sign", "signature", "session", "code")
    for _k in _keys:
        _u = f"https://a.com/?{_k}=LEAKME"
        _out = PulseController._m49394_redact_url(_u)
        assert "LEAKME" not in _out, f"{_k} 未脱敏：{_out}"
        assert "<redacted>" in _out


def test_m49394_knife1_redact_keeps_url_without_query():
    from organs.motor.PulseController import PulseController
    _u = "https://www.baidu.com/s"
    assert PulseController._m49394_redact_url(_u) == _u


def test_m49394_knife1_memory_ring_still_capped(tmp_path):
    """内存环形仍保留原语义：**超过 500 就截断到 250**（不是「恒定 250」）。

    原实现：`append` 后 `if len > 500: self._audit_log = self._audit_log[-250:]`
    ⇒ 写 520 次的结果是 269（第 501 次触发截断到 250，之后再 +19），
    这是**改前就有的行为**，本刀不改变它（只加落盘）。所以断言「上界」而非「正好 250」。
    """
    _c = _ctl(tmp_path)
    for _i in range(520):
        _c._write_audit("x", f"https://a.com/{_i}", "success")
    assert len(_c._audit_log) <= 500, len(_c._audit_log)
    # 关键：**不会无限增长**（这才是环形缓存的意义）
    for _i in range(2000):
        _c._write_audit("x", f"https://a.com/bulk{_i}", "success")
    assert len(_c._audit_log) <= 500, len(_c._audit_log)


def test_m49394_knife1_rotation(tmp_path):
    """单文件超上限 ⇒ 轮转到 `.1`。"""
    _c = _ctl(tmp_path)
    _p = str(tmp_path / "controller_audit.log")
    _c.M49394_AUDIT_MAX_BYTES = 200
    _c._write_audit("x", "https://a.com/" + "a" * 100, "success")
    _c._write_audit("x", "https://a.com/" + "b" * 100, "success")
    assert os.path.isfile(_p + ".1"), "未轮转"
    _c.M49394_AUDIT_MAX_BYTES = 4 * 1024 * 1024


def test_m49394_knife1_write_failure_degrades_not_silent(tmp_path, monkeypatch):
    """写失败 ⇒ 降级（内存保留 + 计数），且**不抛**、不静默。"""
    _c = _ctl(tmp_path)
    # 让目标目录变成一个**同名文件** ⇒ makedirs 必失败
    _bad = tmp_path / "afile"
    io.open(str(_bad), "w", encoding="utf-8").write("x")
    _c._permission_config["audit_log_path"] = str(_bad / "x.log")

    _c._write_audit("open_url", "https://a.com/", "success")
    assert int(getattr(_c, "_m49394_audit_write_failures", 0)) >= 1
    assert len(_c._audit_log) == 1, "降级后内存必须仍保留"


def test_m49394_knife1_switch_off_no_disk_write(tmp_path, monkeypatch):
    """开关关 ⇒ 不落盘（逐字回内存模式，回滚用）。"""
    import config
    monkeypatch.setattr(config, "M49394_AUDIT_PERSIST_ENABLED", False,
                        raising=False)
    _c = _ctl(tmp_path)
    _c._write_audit("open_url", "https://a.com/", "success")
    assert not os.path.isfile(str(tmp_path / "controller_audit.log"))
    assert len(_c._audit_log) == 1


def test_m49394_knife1_audit_does_not_recurse(tmp_path):
    """审计写入**不得递归触发被审计动作**（本方法不调 open_url/read_file）。"""
    import inspect
    from organs.motor.PulseController import PulseController
    _src = inspect.getsource(PulseController._write_audit)
    for _bad in ("self._on_open_url", "self._on_read_file",
                 "self._check_permission", "self.open_url"):
        assert _bad not in _src, f"_write_audit 里出现递归风险调用: {_bad}"


def test_m49394_knife1_denied_branch_wired():
    """两处 open_url 拒绝分支都必须写审计。"""
    _s = io.open(os.path.join(_ROOT, "organs", "motor", "PulseController.py"),
                 encoding="utf-8").read()
    assert _s.count('"open_url", url, "denied"') >= 2, "拒绝分支未全部接审计"


def test_m49394_knife1_open_url_log_contains_url():
    """★裁决 §三（H30）：`已打开网页` 日志**始终含 URL（脱敏后）**。"""
    _s = io.open(os.path.join(_ROOT, "organs", "motor", "PulseController.py"),
                 encoding="utf-8").read()
    assert "_m49394_redact_url" in _s
    # 不得再保留「有 reason 就不打 URL」的旧三元
    assert 'if not reason else f"已打开网页 ({reason})"' not in _s


def test_m49394_knife1_config_default_true():
    """裁决 §四：审计默认开关 = True。"""
    import config
    assert config.M49394_AUDIT_PERSIST_ENABLED is True


def test_m49394_knife1_no_production_pollution():
    """★守卫：本文件所有用例跑完后，生产审计文件**不得被创建**。

    （若生产文件本来就存在（活体写过），则只断言它没被本测试追加 ——
    用 mtime 与行数都不可靠，这里用「pytest 进程 pid 不出现在文件里」判定。）
    """
    assert not _audit_pid_since(_PROD_AUDIT, _TEST_START_SIZE, os.getpid()), \
        "测试把数据写进了生产审计文件"


def _audit_pid_since(path, start_size, pid):
    """★493.225A：只检查 start_size 之后的增量；文件被截断则退化为全文。"""
    if not os.path.isfile(path):
        return False
    _size = os.path.getsize(path)
    with io.open(path, encoding="utf-8", errors="replace") as f:
        if _size >= start_size:
            f.seek(start_size)
        _txt = f.read()
    return str(pid) in _txt


def test_m49394_guard_incremental_detects_append(tmp_path):
    """★493.225A 自测：追加含当前 pid 的行 ⇒ 增量判定必须判红（守卫仍有效）。"""
    _p = str(tmp_path / "audit.log")
    with open(_p, "w", encoding="utf-8") as f:
        f.write('{"old":"clean"}\n')
    _start = os.path.getsize(_p)
    with open(_p, "a", encoding="utf-8") as f:
        f.write('{"pid":"%d"}\n' % os.getpid())
    assert _audit_pid_since(_p, _start, os.getpid()) is True
    # 未追加时应为 False
    _p2 = str(tmp_path / "audit2.log")
    with open(_p2, "w", encoding="utf-8") as f:
        f.write('{"old":"clean"}\n')
    assert _audit_pid_since(_p2, os.path.getsize(_p2), os.getpid()) is False
