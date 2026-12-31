# -*- coding: utf-8 -*-
"""★493.474 D7a：补丁人工一次性确认令牌 + requires_confirmation 执行/回写门（tmp_path）。"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus.evolution import confirmation_token as CT
from nucleus.evolution import patch_execution_dispatch as ped


class _FakeSandbox:
    def __init__(self, ok=True):
        self.calls = 0
        self.ok = bool(ok)

    def on_pulse(self, evt):
        self.calls += 1
        return {"success": self.ok, "error": "" if self.ok else "sandbox boom"}


@pytest.fixture
def token_store(tmp_path, monkeypatch):
    _p = tmp_path / "confirmation_tokens.json"
    monkeypatch.setattr(config, "M49474_CONFIRMATION_TOKEN_PATH", str(_p))
    monkeypatch.setattr(config, "M49474_REQUIRE_CONFIRMATION_TOKEN", True)
    # 隔离写回副作用，禁止触碰生产侧账
    monkeypatch.setattr(ped, "_m331_note_blocked", lambda *a, **k: 0)
    monkeypatch.setattr(ped, "_m422_note_method_fail", lambda *a, **k: None)
    monkeypatch.setattr(ped, "_m422_note_method_ok", lambda *a, **k: None)
    monkeypatch.setattr(ped, "_m326_reset_fail_ledger", lambda *a, **k: 0)
    return _p


def test_d7a_confirmation_token_issue_consume_once_and_storage(token_store, capsys):
    assert getattr(config, "M49474_REQUIRE_CONFIRMATION_TOKEN") is True
    assert getattr(config, "M49474_CONFIRMATION_TOKEN_PATH") == str(token_store)
    _store = token_store
    _tok = CT.issue_confirmation_token("patch_A", "operator_a", ttl_sec=60,
                                       path=str(_store), now=1000.0)
    assert isinstance(_tok, str) and len(_tok) >= 32
    _raw = _store.read_text(encoding="utf-8")
    assert _tok not in _raw, "令牌存储文件不得出现明文 token"
    _data = json.loads(_raw)
    _recs = _data["tokens"]["patch_A"]
    assert len(_recs) == 1
    _r = _recs[0]
    assert "token" not in _r
    assert _r["operator"] == "operator_a" and _r["used"] is False
    assert _r["issued_at"] == 1000.0 and _r["expires_at"] == 1060.0
    assert len(_r["token_hash"]) == 64 and _r["token_hash"] != _tok
    assert _r["token_mask"] != _tok and _tok not in _r["token_mask"]
    assert not list(_store.parent.glob("*.tmp*"))
    # 一次性消费成功；重复消费/重放失败
    assert CT.consume_confirmation_token("patch_A", _tok, path=str(_store), now=1001.0) is True
    _after = json.loads(_store.read_text(encoding="utf-8"))
    assert _after["tokens"]["patch_A"][0]["used"] is True
    assert _after["tokens"]["patch_A"][0]["used_at"] == 1001.0
    assert CT.consume_confirmation_token("patch_A", _tok, path=str(_store), now=1002.0) is False
    _ok, _why = CT.consume_confirmation_token_detail(
        "patch_A", _tok, path=str(_store), now=1002.0)
    assert _ok is False and _why == "token_used"
    # 错误 patch_id / 缺令牌 / 不存在
    _tok2 = CT.issue_confirmation_token("patch_B", "operator_b", ttl_sec=60,
                                        path=str(_store), now=2000.0)
    assert CT.consume_confirmation_token("patch_A", _tok2, path=str(_store), now=2001.0) is False
    assert CT.consume_confirmation_token("patch_B", "", path=str(_store), now=2001.0) is False
    assert CT.consume_confirmation_token("patch_B", "not-a-token", path=str(_store), now=2001.0) is False
    assert CT.consume_confirmation_token("no_such", _tok2, path=str(_store), now=2001.0) is False
    # 过期失败
    assert CT.consume_confirmation_token("patch_B", _tok2, path=str(_store), now=2061.0) is False
    _ok_e, _why_e = CT.consume_confirmation_token_detail(
        "patch_B", _tok2, path=str(_store), now=2061.0)
    assert _ok_e is False and _why_e == "token_expired"
    # operator 必填/空拒绝、patch_id 空拒绝、ttl 非法拒绝
    with pytest.raises(ValueError):
        CT.issue_confirmation_token("patch_C", "", path=str(_store))
    with pytest.raises(ValueError):
        CT.issue_confirmation_token("patch_C", "   ", path=str(_store))
    with pytest.raises(ValueError):
        CT.issue_confirmation_token("", "op", path=str(_store))
    with pytest.raises(ValueError):
        CT.issue_confirmation_token("patch_C", "op", ttl_sec=0, path=str(_store))
    # 损坏/异常存储 fail-closed
    _bad = _store.parent / "bad_tokens.json"
    _bad.write_text("{broken", encoding="utf-8")
    assert CT.consume_confirmation_token("patch_A", _tok, path=str(_bad)) is False
    # 原子写异常 fail-closed（消费不成功；★493.477 补正3 P2-5：写盘走 secure_acl，注入安全写失败）
    _tok3 = CT.issue_confirmation_token("patch_D", "operator_d", ttl_sec=60,
                                        path=str(_store), now=3000.0)
    from nucleus.data import secure_acl as _sa
    _orig_swj = _sa.secure_write_json
    _store_before_fail = _store.read_bytes()
    _sa.secure_write_json = lambda *a, **k: False
    try:
        assert CT.consume_confirmation_token("patch_D", _tok3, path=str(_store), now=3001.0) is False
        assert _store.read_bytes() == _store_before_fail, "写盘失败不得标记 used"
    finally:
        _sa.secure_write_json = _orig_swj
    # 最小人工 CLI 入口（本地、仅 tmp 路径）
    _cli_store = _store.parent / "cli_tokens.json"
    _rc = CT._main(["issue", "--patch-id", "cli_patch", "--operator", "cli_op",
                    "--ttl", "30", "--path", str(_cli_store)])
    assert _rc == 0
    _out = capsys.readouterr().out.strip()
    assert len(_out) >= 32 and _out not in _cli_store.read_text(encoding="utf-8")


def test_d7a_dispatch_and_write_back_token_gate(token_store):
    _store = token_store
    # 无令牌：不进入 sandbox，不写 executed/runtime_verified=True，明确“未获确认”
    _sb = _FakeSandbox(ok=True)
    _p0 = {"id": "pid_no_token", "modified_code": "X = 1\n",
           "requires_confirmation": True}
    _v0 = ped.dispatch_and_verify(_sb, _p0)
    assert _sb.calls == 0, "无令牌不得进入 sandbox"
    assert _v0["success"] is False and _v0.get("confirmation_verified") is False
    assert _v0["execution_confirmation"] == "未获确认"
    assert _v0.get("confirmation_reason")
    ped._write_back(_p0, _v0)
    assert "executed" not in _p0
    assert _p0.get("runtime_verified") is not True
    assert "runtime_verify_result" not in _p0
    assert _p0["execution_confirmation"] == "未获确认"
    assert _p0.get("confirmation_reason")
    # 历史记录：不覆盖已有 runtime_verified/executed 统计，不改写为 executed=1
    _hist = {"id": "pid_hist", "status": "runtime_verified",
             "runtime_verified": True, "executed": 0}
    ped._write_back(_hist, {"success": True})
    assert _hist["runtime_verified"] is True and _hist["executed"] == 0
    assert _hist["execution_confirmation"] == "未获确认"
    # 有效令牌：一次性消费成功 → 允许执行并回写 executed=1
    _tok = CT.issue_confirmation_token("pid_ok", "op_ok", ttl_sec=60, path=str(_store))
    _p1 = {"id": "pid_ok", "modified_code": "Y = 2\n",
           "requires_confirmation": True, "confirmation_token": _tok}
    _v1 = ped.dispatch_and_verify(_sb, _p1)
    assert _sb.calls == 1 and _v1["success"] is True
    assert _v1.get("confirmation_verified") is True
    assert _v1["execution_confirmation"] == "已确认"
    assert "confirmation_token" not in _p1, "令牌明文不得随补丁记录滞留"
    ped._write_back(_p1, _v1)
    assert _p1["executed"] == 1 and _p1["runtime_verified"] is True
    assert _p1["execution_confirmation"] == "已确认"
    # 同令牌重放必须被拒且不写 executed=1
    _p2 = {"id": "pid_ok", "modified_code": "Y = 2\n",
           "requires_confirmation": True}
    _v2 = ped.dispatch_and_verify(_sb, _p2, confirmation_token=_tok)
    assert _sb.calls == 1 and _v2["success"] is False
    assert _v2.get("confirmation_verified") is False
    ped._write_back(_p2, _v2)
    assert "executed" not in _p2 and _p2.get("runtime_verified") is not True
    assert _p2["execution_confirmation"] == "未获确认"
    # 失败执行：令牌已消费不退还，不写 runtime_verified=True；记录 executed=1 失败
    _tok_f = CT.issue_confirmation_token("pid_fail", "op_fail", ttl_sec=60, path=str(_store))
    _sb_fail = _FakeSandbox(ok=False)
    _pf = {"id": "pid_fail", "modified_code": "Z = 3\n",
           "requires_confirmation": True, "confirmation_token": _tok_f}
    _vf = ped.dispatch_and_verify(_sb_fail, _pf)
    assert _sb_fail.calls == 1 and _vf["success"] is False
    assert _vf.get("confirmation_verified") is True
    ped._write_back(_pf, _vf)
    assert _pf["executed"] == 1
    assert _pf["runtime_verified"] is False and _pf["runtime_verified"] is not True
    assert CT.consume_confirmation_token("pid_fail", _tok_f, path=str(_store)) is False
    # O3 delete 分支：无令牌不校验/不改写；有令牌放行 ast_delete
    _root = _store.parent / "repo"
    (_root / "nucleus").mkdir(parents=True, exist_ok=True)
    _src = _root / "nucleus" / "dummy.py"
    _src_body = (
        "class Demo:\n"
        "    def keep(self):\n"
        "        return 1\n"
        "\n"
        "    def dead_one(self):\n"
        "        return 2\n"
    )
    _src.write_text(_src_body, encoding="utf-8")
    _del0 = {"id": "pid_del_no", "file": "nucleus/dummy.py", "method": "dead_one",
             "o3_dead_code": True, "line": 5, "requires_confirmation": True}
    _vd0 = ped.dispatch_and_verify(None, _del0, project_root=str(_root))
    assert _vd0["success"] is False and _vd0.get("confirmation_verified") is False
    assert _vd0["execution_confirmation"] == "未获确认"
    ped._write_back(_del0, _vd0)
    assert "executed" not in _del0 and _del0.get("runtime_verified") is not True
    _tok_d = CT.issue_confirmation_token("pid_del_ok", "op_del", ttl_sec=60, path=str(_store))
    _del1 = {"id": "pid_del_ok", "file": "nucleus/dummy.py", "method": "dead_one",
             "o3_dead_code": True, "line": 5, "requires_confirmation": True,
             "confirmation_token": _tok_d}
    _vd1 = ped.dispatch_and_verify(None, _del1, project_root=str(_root))
    assert _vd1["success"] is True and _vd1.get("execution_source") == "ast_delete"
    assert _vd1.get("confirmation_verified") is True
    ped._write_back(_del1, _vd1)
    assert _del1["executed"] == 1 and _del1["runtime_verified"] is True
    assert _del1.get("runtime_verify_mode") == "ast_delete"
    assert _src.read_text(encoding="utf-8") == _src_body
    assert CT.consume_confirmation_token("pid_del_ok", _tok_d, path=str(_store)) is False


def test_d7a_legacy_switch_off_and_historical_records_readonly(token_store, monkeypatch):
    _store = token_store
    # M49474_REQUIRE_CONFIRMATION_TOKEN=False 仅测试对照：旧无令牌通道行为
    monkeypatch.setattr(config, "M49474_REQUIRE_CONFIRMATION_TOKEN", False)
    _sb = _FakeSandbox(ok=True)
    _p = {"id": "legacy_pid", "modified_code": "A = 1\n"}
    _v = ped.dispatch_and_verify(_sb, _p)
    assert _sb.calls == 1 and _v["success"] is True
    assert "confirmation_required" not in _v
    assert "execution_confirmation" not in _v
    ped._write_back(_p, _v)
    assert _p["executed"] == 1 and _p["runtime_verified"] is True
    assert "execution_confirmation" not in _p
    # 历史 15 条样本（tmp 副本）：默认令牌门开 ⇒ 不自动派发、不改写记录
    monkeypatch.setattr(config, "M49474_REQUIRE_CONFIRMATION_TOKEN", True)
    _rows = []
    for _i in range(15):
        _rows.append({
            "id": f"hist_{_i}", "file": f"organs/body/Demo{_i}.py",
            "method": "_m", "status": "runtime_verified", "risk_level": "低",
            "trust_score": 60, "modified_code": "x = 1\n",
            "original_code": "x = 1\n", "runtime_verified": True,
        })
    _hist_path = _store.parent / "patch_history.json"
    _hist_path.write_text(json.dumps(_rows, ensure_ascii=False, indent=2), encoding="utf-8")
    _before = _hist_path.read_bytes()
    _sb2 = _FakeSandbox(ok=True)
    monkeypatch.setattr(ped, "_history_path", lambda: str(_hist_path))
    monkeypatch.setattr(ped, "select_patch_for_execution",
                        lambda hist, limit=1: [hist[0]])
    monkeypatch.setattr(ped, "_m324_blocked_reason", lambda *a, **k: "")
    monkeypatch.setattr(ped, "_m326_load_fail_ledger", lambda *a, **k: {})
    monkeypatch.setattr(ped, "_m324_append_trace", lambda *a, **k: None)
    _fw = SimpleNamespace(organs={"代码沙箱": SimpleNamespace(
        is_running=True, on_pulse=_sb2.on_pulse)})
    _res = ped.dispatch_runtime_verified_patches(limit=1, framework=_fw)
    assert _sb2.calls == 0 and _res["dispatched"] == 0
    assert "confirmation_required" in str(_res.get("blocked_reason") or "")
    assert _hist_path.read_bytes() == _before, "无令牌不得改写历史 records"



def test_d7a_confirmation_token_storage_acl_and_fail_closed(tmp_path, monkeypatch):
    """★493.477 补正3 P2-5：令牌存储 ACL 收紧（Windows icacls / POSIX 0600）+ 写失败 fail-closed。"""
    import subprocess
    from nucleus.data import secure_acl

    prod_store = os.path.join(_ROOT, "data", "patches", "confirmation_tokens.json")
    prod_patches = os.path.join(_ROOT, "data", "patches")
    prod_before_exist = os.path.exists(prod_store)
    prod_before_list = sorted(os.listdir(prod_patches)) if os.path.isdir(prod_patches) else []

    store = tmp_path / "confirmation_tokens_acl.json"
    restrict_sizes = []
    orig_restrict = secure_acl.restrict_to_current_user

    def spy_restrict(_path):
        try:
            _sz = os.path.getsize(_path) if os.path.exists(_path) else -1
        except OSError as _e_sz:
            from nucleus._silent_except import silent_exc as _se
            _se(_e_sz, where="test_m49474_d7a.spy_restrict", level="debug")
            _sz = -1
        restrict_sizes.append((os.path.basename(_path), _sz))
        return orig_restrict(_path)

    monkeypatch.setattr(secure_acl, "restrict_to_current_user", spy_restrict)
    _tok = CT.issue_confirmation_token("patch_acl", "op_acl", ttl_sec=60,
                                       path=str(store), now=5000.0)
    assert isinstance(_tok, str) and len(_tok) >= 32
    _info = secure_acl.inspect_acl(str(store))
    assert _info["ok"] is True, (str(store), _info.get("reason"))
    if sys.platform == "win32":
        _r = subprocess.run(["icacls", str(store)], capture_output=True, timeout=30)
        _out = _r.stdout.decode("mbcs", errors="replace")
        assert _r.returncode == 0, _out
        _low = _out.lower()
        assert "(I)" not in _out, _out
        assert "everyone" not in _low, _out
        assert "builtin\\users" not in _low, _out
        assert "authenticated users" not in _low, _out
        assert os.environ.get("USERNAME", "").lower() in _low, _out
    # POSIX 0600 常量/语义
    assert secure_acl._M49477_POSIX_FILE_MODE == 0o600
    if sys.platform != "win32":
        assert (os.stat(str(store)).st_mode & 0o777) == 0o600
    # 临时文件首次收紧时 size==0（先收紧 ACL 再写 JSON/token_hash）
    _tmp_sizes = [sz for _n, sz in restrict_sizes if ".tmp." in _n]
    assert _tmp_sizes and all(sz == 0 for sz in _tmp_sizes), restrict_sizes
    # 不落明文 token（断言不读取/不打印明文）
    assert _tok not in store.read_text(encoding="utf-8")
    # consume 成功后 ACL 仍保持收紧
    _ok, _why = CT.consume_confirmation_token_detail(
        "patch_acl", _tok, path=str(store), now=5001.0)
    assert (_ok, _why) == (True, "consumed")
    assert secure_acl.inspect_acl(str(store))["ok"] is True
    # 失败路径：ACL 收紧失败 ⇒ issue 抛错、旧存储字节不变、无 .tmp. 残留
    _old_bytes = store.read_bytes()
    monkeypatch.setattr(secure_acl, "restrict_to_current_user", lambda _p: False)
    with pytest.raises(RuntimeError):
        CT.issue_confirmation_token("patch_fail", "op_fail", ttl_sec=60,
                                    path=str(store), now=5002.0)
    assert store.read_bytes() == _old_bytes, "issue 失败不得损坏旧存储"
    assert not list(store.parent.glob("*.tmp.*"))
    # 首次创建即失败 ⇒ 不产生存储文件/明文/临时残留
    _new_store = tmp_path / "new_tokens_fail.json"
    with pytest.raises(RuntimeError):
        CT.issue_confirmation_token("patch_new", "op_new", ttl_sec=60,
                                    path=str(_new_store), now=5003.0)
    assert not _new_store.exists()
    assert not list(tmp_path.glob("new_tokens_fail.json.tmp.*"))
    # consume 失败路径：ACL 收紧失败 ⇒ 返回失败且旧存储不变（未标记 used）
    monkeypatch.setattr(secure_acl, "restrict_to_current_user", orig_restrict)
    _tok2 = CT.issue_confirmation_token("patch_consume_fail", "op_cf", ttl_sec=60,
                                        path=str(store), now=5004.0)
    _before_cf = store.read_bytes()
    monkeypatch.setattr(secure_acl, "restrict_to_current_user", lambda _p: False)
    _ok2, _why2 = CT.consume_confirmation_token_detail(
        "patch_consume_fail", _tok2, path=str(store), now=5005.0)
    assert _ok2 is False and _why2 in ("token_store_write_failed", "token_store_error"), _why2
    assert store.read_bytes() == _before_cf, "consume 写失败不得把 used 写成半截"
    assert not list(store.parent.glob("*.tmp.*"))
    # 恢复 ACL 后同一令牌仍可成功消费（证明未误标 used）
    monkeypatch.setattr(secure_acl, "restrict_to_current_user", orig_restrict)
    _ok3, _why3 = CT.consume_confirmation_token_detail(
        "patch_consume_fail", _tok2, path=str(store), now=5006.0)
    assert (_ok3, _why3) == (True, "consumed")
    # 生产 data/patches/confirmation_tokens.json 不存在/无新增；全程仅用 tmp_path
    assert os.path.exists(prod_store) == prod_before_exist
    prod_after_list = sorted(os.listdir(prod_patches)) if os.path.isdir(prod_patches) else []
    assert prod_after_list == prod_before_list, (prod_before_list, prod_after_list)
    assert _tok not in _before_cf.decode("utf-8", errors="replace")
