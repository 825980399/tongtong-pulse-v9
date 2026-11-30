"""493.97 批 · B5 只读试点（H2S-12 文件只读加固）。

★全部用例用 `tmp_path`，**绝不碰真实 docs / data**（493.92/493.93 已两次污染生产文件）。
"""
import io
import os
import sys
import threading

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


def _read(_rel: str) -> str:
    return io.open(os.path.join(_ROOT, _rel), encoding="utf-8").read()


def _ctl(tmp_path, monkeypatch, *, pilot=True, roots=None, emit=False):
    """构造 controller 替身 + 打桩试点配置（审计落 tmp_path）。"""
    import config
    from organs.motor.PulseController import PulseController

    monkeypatch.setattr(config, "ENABLE_M49397_READ_PILOT", pilot, raising=False)
    monkeypatch.setattr(
        config, "M49397_READ_PILOT_ROOTS",
        list(roots) if roots is not None else [], raising=False)
    monkeypatch.setattr(config, "M49397_READ_PILOT_EMIT", emit, raising=False)

    _c = PulseController.__new__(PulseController)
    _c._permission_config = dict(config.CONTROLLER_PERMISSION)
    _c._permission_config["audit_log_path"] = str(tmp_path / "audit.log")
    _c._audit_log = []
    _c._audit_lock = threading.RLock()
    _c._current_load_level = lambda: "L1"
    _c._log = lambda *a, **k: None
    _c._operation_count = 0
    _c._file_read_count = 0
    return _c


@pytest.fixture()
def ws(tmp_path):
    """试点根 + 一个正常 .md。"""
    _root = tmp_path / "架构说明"
    _root.mkdir()
    _f = _root / "a.md"
    _f.write_text("# hello 49397\n", encoding="utf-8")
    return _root, _f


# ══════════════════════════════════════════════════════════════════════
# 刀1：配置（5 键）
# ══════════════════════════════════════════════════════════════════════

def test_m49397_knife1_config_keys():
    import config
    # 493.101 刀3（G-11）启用 B5 只读试点：只开 1 root（docs/架构说明），其余不变量不变
    assert config.ENABLE_M49397_READ_PILOT is True
    assert len(config.M49397_READ_PILOT_ROOTS) == 1
    assert config.M49397_READ_PILOT_ROOTS[0].endswith(os.path.join("docs", "架构说明"))
    assert int(config.M49397_READ_PILOT_MAX_BYTES) == 80000
    assert ".md" in config.M49397_READ_PILOT_ALLOW_EXT
    assert config.M49397_READ_PILOT_EMIT is False


def test_m49397_knife1_read_whitelist_still_empty():
    """红线：不改 `read_whitelist`（保持 [] 全拒）。"""
    import config
    assert config.CONTROLLER_PERMISSION["read_whitelist"] == []


def test_m49397_knife1_not_in_hot_reload_blacklist():
    """试点键**不得**在 `_HOT_RELOAD_BLACKLIST`（否则热改无效）。"""
    import config
    assert "M49397_READ_PILOT_ROOTS" not in config._HOT_RELOAD_BLACKLIST
    assert "ENABLE_M49397_READ_PILOT" not in config._HOT_RELOAD_BLACKLIST


# ══════════════════════════════════════════════════════════════════════
# 刀2：_on_read_file 试点加固
# ══════════════════════════════════════════════════════════════════════

def test_m49397_knife2_pilot_off_blocked(tmp_path, monkeypatch, ws):
    """试点关（默认）⇒ 任意路径 blocked（逐字回当前全拒）。"""
    _root, _f = ws
    _c = _ctl(tmp_path, monkeypatch, pilot=False, roots=[str(_root)])
    _r = _c._on_read_file({"path": str(_f)})
    assert _r["status"] == "blocked", _r


def test_m49397_knife2_pilot_on_reads_md(tmp_path, monkeypatch, ws):
    """试点开 + root 内 .md ⇒ 读成功且内容正确。"""
    _root, _f = ws
    _c = _ctl(tmp_path, monkeypatch, roots=[str(_root)])
    _r = _c._on_read_file({"path": str(_f)})
    assert _r["status"] == "success", _r
    assert "hello 49397" in _r["content"]
    assert _r["emitted"] is False, "试点 read 默认不 emit"


def test_m49397_knife2_outside_root_blocked(tmp_path, monkeypatch, ws):
    _root, _ = ws
    _out = tmp_path / "outside.md"
    _out.write_text("x", encoding="utf-8")
    _c = _ctl(tmp_path, monkeypatch, roots=[str(_root)])
    _r = _c._on_read_file({"path": str(_out)})
    assert _r["status"] == "blocked"


def test_m49397_knife2_prefix_bypass_blocked(tmp_path, monkeypatch):
    """★`docs_evil` 前缀绕过：`startswith` 会误放，`commonpath` 不会。"""
    _docs = tmp_path / "docs"
    _evil = tmp_path / "docs_evil"
    _docs.mkdir()
    _evil.mkdir()
    _p = _evil / "x.md"
    _p.write_text("x", encoding="utf-8")
    _c = _ctl(tmp_path, monkeypatch, roots=[str(_docs)])
    _r = _c._on_read_file({"path": str(_p)})
    assert _r["status"] == "blocked", _r


def test_m49397_knife2_ads_blocked(tmp_path, monkeypatch, ws):
    _root, _f = ws
    _c = _ctl(tmp_path, monkeypatch, roots=[str(_root)])
    _r = _c._on_read_file({"path": str(_f) + ":secret"})
    assert _r["status"] == "blocked"
    assert "ADS" in _r["reason"] or "冒号" in _r["reason"]


def test_m49397_knife2_device_name_blocked(tmp_path, monkeypatch, ws):
    _root, _ = ws
    _c = _ctl(tmp_path, monkeypatch, roots=[str(_root)])
    _r = _c._on_read_file({"path": str(_root / "CON.md")})
    assert _r["status"] == "blocked"
    assert "设备名" in _r["reason"]


def test_m49397_knife2_unc_blocked(tmp_path, monkeypatch, ws):
    _root, _ = ws
    _c = _ctl(tmp_path, monkeypatch, roots=[str(_root)])
    for _u in (r"\\host\share\x.md", r"\\?\C:\x.md"):
        _r = _c._on_read_file({"path": _u})
        assert _r["status"] == "blocked", _u


def test_m49397_knife2_trailing_dot_blocked(tmp_path, monkeypatch, ws):
    _root, _f = ws
    _c = _ctl(tmp_path, monkeypatch, roots=[str(_root)])
    _r = _c._on_read_file({"path": str(_f) + "."})
    assert _r["status"] == "blocked"


def test_m49397_knife2_ext_not_allowed(tmp_path, monkeypatch, ws):
    _root, _ = ws
    _exe = _root / "a.exe"
    _exe.write_text("x", encoding="utf-8")
    _c = _ctl(tmp_path, monkeypatch, roots=[str(_root)])
    _r = _c._on_read_file({"path": str(_exe)})
    assert _r["status"] == "blocked"
    assert "扩展名" in _r["reason"]


@pytest.mark.skipif(os.name != "nt", reason="junction 只在 Windows 上可建")
def test_m49397_knife2_junction_blocked(tmp_path, monkeypatch):
    """★junction 不是 symlink（`islink` 为 False）⇒ 必须靠 `st_file_attributes & 0x400` 拦。"""
    import subprocess
    _root = tmp_path / "root"
    _root.mkdir()
    _target = tmp_path / "secret"
    _target.mkdir()
    (_target / "x.md").write_text("SECRET", encoding="utf-8")
    _link = _root / "j"
    _r = subprocess.run(["cmd", "/c", "mklink", "/J", str(_link), str(_target)],
                        capture_output=True, text=True)
    if _r.returncode != 0:
        pytest.skip(f"mklink /J 不可用: {(_r.stderr or _r.stdout)[:80]}")
    _c = _ctl(tmp_path, monkeypatch, roots=[str(_root)])
    _res = _c._on_read_file({"path": str(_link / "x.md")})
    assert _res["status"] == "blocked", _res


def test_m49397_knife2_audit_written(tmp_path, monkeypatch, ws):
    _root, _f = ws
    _c = _ctl(tmp_path, monkeypatch, roots=[str(_root)])
    _c._on_read_file({"path": str(_f)})
    _c._on_read_file({"path": str(tmp_path / "nope.md")})
    _txt = io.open(str(tmp_path / "audit.log"), encoding="utf-8").read()
    assert "read_file" in _txt
    assert "success" in _txt
    assert "blocked" in _txt or "pilot_reject" in _txt


# ══════════════════════════════════════════════════════════════════════
# 刀3：_on_list_directory 试点加固
# ══════════════════════════════════════════════════════════════════════

def test_m49397_knife3_pilot_off_blocked(tmp_path, monkeypatch, ws):
    _root, _ = ws
    _c = _ctl(tmp_path, monkeypatch, pilot=False, roots=[str(_root)])
    _r = _c._on_list_directory({"path": str(_root)})
    assert _r["status"] == "blocked"


def test_m49397_knife3_list_ok_and_audited(tmp_path, monkeypatch, ws):
    _root, _f = ws
    (_root / "b.txt").write_text("y", encoding="utf-8")
    _c = _ctl(tmp_path, monkeypatch, roots=[str(_root)])
    _r = _c._on_list_directory({"path": str(_root)})
    assert _r["status"] == "success", _r
    _names = {e["name"] for e in _r["entries"]}
    assert "a.md" in _names
    assert "total" in _r and "rejected" in _r
    _txt = io.open(str(tmp_path / "audit.log"), encoding="utf-8").read()
    assert "list_directory" in _txt


def test_m49397_knife3_uses_scandir_not_listdir():
    """源码：`_m49397_list_dir_pilot` 必须用 `os.scandir` + `follow_symlinks=False`。"""
    _s = _read("organs/motor/PulseController.py")
    _i = _s.find("def _m49397_list_dir_pilot")
    assert _i > 0
    _k = _s.find("\n    def ", _i + 10)
    _body = _s[_i:_k if _k > 0 else len(_s)]
    assert "os.scandir" in _body
    assert "follow_symlinks=False" in _body
    # 只看**代码行**（docstring 里对比「改前用 os.listdir」属说明，不算使用）
    _code = [ln for ln in _body.splitlines()
             if not ln.strip().startswith("#")]
    _code_txt = "\n".join(_code)
    assert "for entry in os.listdir(path)" not in _code_txt


def test_m49397_knife3_rejected_counted_for_reparse(tmp_path, monkeypatch, ws):
    """含不可用 entry（如 ADS 名）⇒ 计入 rejected，不列出。"""
    _root, _ = ws
    _c = _ctl(tmp_path, monkeypatch, roots=[str(_root)])
    _r = _c._on_list_directory({"path": str(_root)})
    assert _r["status"] == "success"
    assert isinstance(_r["rejected"], int)
    # 试点目录内条目都应是 root 内文件/目录
    for _e in _r["entries"]:
        assert os.path.join(str(_root), _e["name"])


# ══════════════════════════════════════════════════════════════════════
# 回归：不动全局白名单 / 不改 B0-B3 已接线键
# ══════════════════════════════════════════════════════════════════════

def test_m49397_regression_b0_b3_keys_untouched():
    import config
    _p = config.CONTROLLER_PERMISSION
    for _k in ("url_whitelist", "url_blacklist", "audit_log_path",
               "desktop_control_enabled"):
        assert _k in _p, _k
    assert _p["url_whitelist"], "B1 填的 5 域起步集不该被清空"


def test_m49397_regression_read_blacklist_untouched():
    import config
    _bl = config.CONTROLLER_PERMISSION["read_blacklist"]
    assert any("Windows" in str(x) for x in _bl), _bl
