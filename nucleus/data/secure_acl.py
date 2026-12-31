# -*- coding: utf-8 -*-
"""★493.477 补正2 P2-4：敏感文件「仅当前用户可访问」权限收紧 helper。

职责（统一入口，供 PulseConsent / PulseBonding 等敏感落盘复用）：
  - POSIX：``chmod 0600``（目录场景由调用方保证；本 helper 面向文件）。
  - Windows：``icacls`` 禁用继承（/inheritance:r）并只授予当前运行用户 +
    ``NT AUTHORITY\\SYSTEM``（必要系统账户），拒绝 Everyone / Users /
    Authenticated Users 等非授权主体；收紧后立即只读复核 ACL，不通过即失败。
  - fail-closed：任何收紧/复核失败返回 False；调用方不得静默退回不安全权限。
  - 两阶段写：``secure_prepare_tmp`` 先建空临时文件 → 收紧 ACL（此时尚未写任何
    敏感内容）→ 写内容 → 复核 ACL；``secure_commit_tmp`` 执行 ``os.replace`` 后
    复核最终文件 ACL，失败时清理/回滚旧内容，不覆盖旧有效文件。

本模块只做权限与原子写，不落任何密钥/密钥环语义；icacls 输出只含路径与主体/权限，
不含文件内容。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

from nucleus._silent_except import silent_exc

_M49477_POSIX_FILE_MODE = 0o600
_M49477_WIN_SYSTEM_SID = "S-1-5-18"
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_WIN_DENY_KEYS = (
    "everyone", "builtin\\users", "authenticated users", "builtin\\guests",
    "anonymous logon", "interactive", "所有人", "users",
)


def _m49477_decode_cmd(raw) -> str:
    """Windows 命令输出按本地代码页（mbcs）解码，避免 GBK 字节在 UTF-8 下抛错。"""
    if raw is None:
        return ""
    if isinstance(raw, str):
        return raw
    try:
        return bytes(raw).decode("mbcs", errors="replace")
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="secure_acl._m49477_decode_cmd", level="debug")
        return bytes(raw).decode("utf-8", errors="replace")


def _m49477_icacls(args: list[str], timeout: float = 30.0):
    """运行 icacls（隐藏窗口）；失败返回 (False, "", err)。"""
    try:
        _r = subprocess.run(
            ["icacls"] + args, capture_output=True,
            timeout=timeout, creationflags=_NO_WINDOW)
        return (_r.returncode == 0, _m49477_decode_cmd(_r.stdout),
                _m49477_decode_cmd(_r.stderr))
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="secure_acl._m49477_icacls", level="warning")
        return False, "", str(_e)


def _m49477_current_user_sid() -> str:
    """当前运行用户 SID（whoami /user 解析；失败返回空串）。"""
    try:
        _r = subprocess.run(
            ["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True,
            timeout=15, creationflags=_NO_WINDOW)
        if _r.returncode == 0:
            for _line in _m49477_decode_cmd(_r.stdout).splitlines():
                for _p in _line.split(","):
                    _v = _p.strip().strip('"')
                    if _v.startswith("S-1-"):
                        return _v
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="secure_acl._m49477_current_user_sid", level="debug")
    return ""


def _m49477_current_user_name() -> str:
    return str(os.environ.get("USERNAME") or "").strip()


def _m49477_parse_icacls(raw: str, path: str = "") -> list[dict]:
    """解析 icacls 输出中的主体权限行（剥离首行路径前缀与完整性标签行）。"""
    _entries = []
    _pl = os.path.abspath(path).lower() if path else ""
    for _line in (raw or "").splitlines():
        _s = _line.strip()
        if not _s or ":(" not in _s:
            continue
        _idx = _s.find(":(")
        _who = _s[:_idx]
        if _pl and _who.lower().startswith(_pl):
            _who = _who[len(_pl):]
        _who = _who.strip().strip('"').strip()
        _perms = _s[_idx + 1:].strip()
        if not _who or not _perms.startswith("("):
            continue
        if "mandatory" in _who.lower() or "强制标签" in _who or "完整性标签" in _who:
            continue
        _entries.append({"principal": _who, "perms": _perms})
    return _entries


def inspect_acl(path: str) -> dict:
    """只读检查 ACL/权限；返回 {"ok": bool, "platform": ..., "entries": [...], "raw": ..., "reason": ...}。

    Windows 判定：继承已禁用（无 (I)）、无 Everyone/Users/Authenticated Users 等
    非授权主体、仅当前用户 + SYSTEM、含当前用户、无 DENY 权限。
    POSIX 判定：mode & 0o777 == 0o600。
    """
    _out = {"ok": False, "platform": sys.platform, "entries": [], "raw": "",
            "reason": ""}
    try:
        if not os.path.exists(path):
            _out["reason"] = "not_exists"
            return _out
        if sys.platform != "win32":
            _mode = os.stat(path).st_mode & 0o777
            _out["mode"] = oct(_mode)
            _out["ok"] = (_mode == _M49477_POSIX_FILE_MODE)
            _out["reason"] = "ok" if _out["ok"] else f"bad_mode:{oct(_mode)}"
            return _out
        _ok, _stdout, _stderr = _m49477_icacls([path])
        _out["raw"] = _stdout
        if not _ok:
            _out["reason"] = f"icacls_failed:{(_stderr or '').strip()[:120]}"
            return _out
        _entries = _m49477_parse_icacls(_stdout, path)
        _out["entries"] = _entries
        if not _entries:
            _out["reason"] = "no_acl_entries"
            return _out
        _user = _m49477_current_user_name().lower()
        _has_self = False
        for _e in _entries:
            _who = str(_e.get("principal") or "").lower()
            _perms = str(_e.get("perms") or "").upper()
            if "(I)" in _perms:
                _out["reason"] = f"inheritance_enabled:{_who}"
                return _out
            if "(DENY)" in _perms:
                _out["reason"] = f"deny_ace:{_who}"
                return _out
            if any(_k in _who for _k in _WIN_DENY_KEYS):
                _out["reason"] = f"unauthorized_principal:{_who}"
                return _out
            if _who == "nt authority\\system":
                continue
            if _user and (_who == _user or _who.endswith("\\" + _user)):
                _has_self = True
                continue
            _out["reason"] = f"unexpected_principal:{_who}"
            return _out
        if not _has_self:
            _out["reason"] = "current_user_missing"
            return _out
        _out["ok"] = True
        _out["reason"] = "ok"
        return _out
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="secure_acl.inspect_acl", level="warning")
        _out["reason"] = f"exception:{type(_e).__name__}"
        return _out


def restrict_to_current_user(path: str) -> bool:
    """收紧文件权限：POSIX 0600；Windows icacls 禁继承 + 仅当前用户 + SYSTEM；收紧后复核。"""
    try:
        if not os.path.exists(path):
            return False
        if sys.platform != "win32":
            os.chmod(path, _M49477_POSIX_FILE_MODE)
            return inspect_acl(path)["ok"]
        _sid = _m49477_current_user_sid()
        _user = _m49477_current_user_name()
        _principal = f"*{_sid}" if _sid else (_user or "")
        if not _principal:
            return False
        _ok, _stdout, _stderr = _m49477_icacls([
            path, "/inheritance:r", "/grant:r", f"{_principal}:(F)",
            f"*{_M49477_WIN_SYSTEM_SID}:(F)", "/q",
        ])
        if not _ok:
            silent_exc(
                RuntimeError(f"icacls_failed:{(_stderr or '').strip()[:120]}"),
                where="secure_acl.restrict_to_current_user.icacls", level="warning")
            return False
        _info = inspect_acl(path)
        return bool(_info.get("ok"))
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="secure_acl.restrict_to_current_user", level="warning")
        return False


def _m49477_unlink_quiet(path: str) -> None:
    try:
        if path and os.path.exists(path):
            os.remove(path)
    except OSError as _e:
        silent_exc(_e, where="secure_acl._m49477_unlink_quiet", level="debug")


def secure_prepare_tmp(path: str, data: bytes) -> str | None:
    """两阶段写第一步：空 tmp → 收紧 ACL（写敏感内容前）→ 写内容 → 复核；失败清理返回 None。"""
    _tmp = f"{path}.tmp.{os.getpid()}"
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        _m49477_unlink_quiet(_tmp)
        with open(_tmp, "wb"):
            pass
        if not restrict_to_current_user(_tmp):
            _m49477_unlink_quiet(_tmp)
            return None
        with open(_tmp, "wb") as _f:
            _f.write(data)
            _f.flush()
            os.fsync(_f.fileno())
        if not inspect_acl(_tmp)["ok"]:
            _m49477_unlink_quiet(_tmp)
            return None
        return _tmp
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="secure_acl.secure_prepare_tmp", level="warning")
        _m49477_unlink_quiet(_tmp)
        return None


def secure_commit_tmp(tmp: str, path: str, old_bytes: bytes | None = None) -> bool:
    """两阶段写第二步：os.replace 后复核最终 ACL；失败清理并回滚旧内容。"""
    try:
        os.replace(tmp, path)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="secure_acl.secure_commit_tmp.replace", level="warning")
        _m49477_unlink_quiet(tmp)
        return False
    if inspect_acl(path)["ok"]:
        return True
    silent_exc(RuntimeError("final_acl_verify_failed"),
               where="secure_acl.secure_commit_tmp.verify", level="warning")
    _m49477_unlink_quiet(path)
    if old_bytes is not None:
        secure_write_bytes(path, old_bytes)
    return False


def secure_write_bytes(path: str, data: bytes) -> bool:
    """单文件安全写：prepare + commit（旧内容仅用于复核失败回滚）。"""
    _old = None
    try:
        if os.path.isfile(path):
            _old = open(path, "rb").read()
    except OSError as _e:
        silent_exc(_e, where="secure_acl.secure_write_bytes.read_old", level="debug")
        _old = None
    _tmp = secure_prepare_tmp(path, data)
    if not _tmp:
        return False
    return secure_commit_tmp(_tmp, path, _old)


def secure_write_json(path: str, obj) -> bool:
    """敏感 JSON 安全写（不走默认权限 atomic_write_json）。"""
    try:
        _data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="secure_acl.secure_write_json.dumps", level="warning")
        return False
    return secure_write_bytes(path, _data)
