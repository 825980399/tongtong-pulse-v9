# -*- coding: utf-8 -*-
"""★493.474 D7a：补丁人工一次性确认令牌（本地、可审计、一次性、只存哈希/掩码）。

设计边界：
  * 明文 token 只在 `issue_confirmation_token` 返回一次，不落盘；
    磁盘只存 sha256 哈希与掩码、operator、issued_at、expires_at、used/used_at。
  * 写盘复用 `nucleus/data/atomic_io.py` 的 `lock_for` 文件锁 + 原子写。
  * 校验 patch_id、未过期、未使用，常量时间比较哈希；成功后在同一文件锁内原子标记 used；
    缺令牌/错误/过期/重复/异常一律 fail-closed 返回 False。
  * 最小人工入口：`python -m nucleus.evolution.confirmation_token issue --patch-id <id>
    --operator <name> [--ttl 3600] [--path <file>]`（由人执行，不自动调用、不联网）。
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import math
import os
import secrets
import sys
import time
from typing import Any

from nucleus._silent_except import silent_exc
from nucleus.logger import get_module_logger

_module_logger = get_module_logger("ConfirmationToken")

_STORE_VERSION = 1
_DEFAULT_TTL_SEC = 3600.0


def _project_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))))


def default_token_path() -> str:
    """令牌存储路径：config.M49474_CONFIRMATION_TOKEN_PATH 非空则用之，否则生产默认。"""
    try:
        import config as _c
        _p = str(getattr(_c, "M49474_CONFIRMATION_TOKEN_PATH", "") or "").strip()
        if _p:
            return _p
    except Exception as _e:
        silent_exc(_e, where="confirmation_token.default_token_path.cfg", level="debug")
    return os.path.join(_project_root(), "data", "patches", "confirmation_tokens.json")


def _resolve_path(path: str | None) -> str:
    _p = str(path or "").strip()
    return _p if _p else default_token_path()


def _token_hash(token: str) -> str:
    return hashlib.sha256(str(token).encode("utf-8")).hexdigest()


def _token_mask(token: str) -> str:
    _t = str(token)
    return "****" + (_t[-4:] if len(_t) >= 4 else "")


def _read_store(path: str) -> dict[str, Any]:
    if not os.path.isfile(path):
        return {"version": _STORE_VERSION, "tokens": {}}
    with open(path, encoding="utf-8") as _f:
        _data = json.load(_f)
    if not isinstance(_data, dict):
        raise ValueError("token_store_not_dict")
    _tokens = _data.get("tokens")
    if _tokens is None:
        _data["tokens"] = {}
    elif not isinstance(_tokens, dict):
        raise ValueError("token_store_tokens_not_dict")
    return _data


def issue_confirmation_token(patch_id: str, operator: str,
                             ttl_sec: float = _DEFAULT_TTL_SEC,
                             path: str | None = None, *,
                             now: float | None = None) -> str:
    """签发一次性确认令牌；明文仅本次返回，磁盘只存哈希/掩码/元信息。"""
    _pid = str(patch_id or "").strip()
    if not _pid:
        raise ValueError("patch_id_required")
    _op = str(operator or "").strip()
    if not _op:
        raise ValueError("operator_required")
    try:
        _ttl = float(ttl_sec)
    except (TypeError, ValueError):
        raise ValueError("ttl_invalid") from None
    if not math.isfinite(_ttl) or _ttl <= 0:
        raise ValueError("ttl_invalid")
    _now = float(now if now is not None else time.time())
    _token = secrets.token_hex(32)
    _rec = {
        "token_hash": _token_hash(_token),
        "token_mask": _token_mask(_token),
        "operator": _op,
        "issued_at": _now,
        "expires_at": _now + _ttl,
        "used": False,
        "used_at": None,
    }
    _path = _resolve_path(path)
    from nucleus.data import atomic_io as _aio
    try:
        with _aio.lock_for(_path):
            _data = _read_store(_path)
            _tokens = _data.setdefault("tokens", {})
            _recs = _tokens.get(_pid)
            if not isinstance(_recs, list):
                _recs = []
                _tokens[_pid] = _recs
            _recs.append(_rec)
            _wr = _aio.atomic_write_json(
                _path, _data, fsync=True, explicit=True,
                component="confirmation_token.issue")
            if not getattr(_wr, "ok", False):
                raise OSError(f"token_store_write_failed:{getattr(_wr, 'error', 'unknown')}")
    except Exception as _e:
        silent_exc(_e, where="confirmation_token.issue_confirmation_token", level="warning")
        _module_logger.warning(
            "[493.474][D7a] 确认令牌签发失败: patch_id=%s err=%s",
            _pid[:64], type(_e).__name__)
        raise RuntimeError(f"token_store_error:{type(_e).__name__}") from None
    return _token


def consume_confirmation_token_detail(patch_id: str, token: str,
                                      path: str | None = None, *,
                                      now: float | None = None) -> tuple[bool, str]:
    """校验并一次性消费令牌；返回 (是否成功, 原因码)。异常 fail-closed。"""
    _pid = str(patch_id or "").strip()
    if not _pid:
        return False, "missing_patch_id"
    _tok = str(token or "").strip()
    if not _tok:
        return False, "missing_token"
    _path = _resolve_path(path)
    _now = float(now if now is not None else time.time())
    from nucleus.data import atomic_io as _aio
    try:
        with _aio.lock_for(_path):
            if not os.path.isfile(_path):
                return False, "token_not_found"
            _data = _read_store(_path)
            _recs = (_data.get("tokens") or {}).get(_pid)
            if not isinstance(_recs, list) or not _recs:
                return False, "token_not_found"
            _h = _token_hash(_tok)
            _matched = None
            for _r in _recs:
                if isinstance(_r, dict) and hmac.compare_digest(
                        str(_r.get("token_hash") or ""), _h):
                    _matched = _r
                    break
            if _matched is None:
                return False, "token_invalid"
            if _matched.get("used") is True:
                return False, "token_used"
            try:
                _exp = float(_matched.get("expires_at") or 0.0)
            except (TypeError, ValueError) as _e_exp:
                silent_exc(_e_exp, where="confirmation_token.consume.expires_at",
                           level="debug")
                return False, "token_invalid"
            if _now > _exp:
                return False, "token_expired"
            _matched["used"] = True
            _matched["used_at"] = _now
            _wr = _aio.atomic_write_json(
                _path, _data, fsync=True, explicit=True,
                component="confirmation_token.consume")
            if not getattr(_wr, "ok", False):
                return False, "token_store_write_failed"
            return True, "consumed"
    except Exception as _e:
        silent_exc(_e, where="confirmation_token.consume_confirmation_token", level="warning")
        _module_logger.warning(
            "[493.474][D7a] 确认令牌消费异常（fail-closed）: patch_id=%s err=%s",
            _pid[:64], type(_e).__name__)
        return False, "token_store_error"


def consume_confirmation_token(patch_id: str, token: str,
                               path: str | None = None, *,
                               now: float | None = None) -> bool:
    """校验并一次性消费令牌（成功 True；缺/错/过期/重复/异常均 False）。"""
    _ok, _ = consume_confirmation_token_detail(patch_id, token, path=path, now=now)
    return bool(_ok)


def _main(argv: list[str] | None = None) -> int:
    _parser = argparse.ArgumentParser(
        prog="confirmation_token",
        description="493.474 D7a 补丁人工一次性确认令牌签发（本地、不联网）")
    _sub = _parser.add_subparsers(dest="cmd", required=True)
    _p_issue = _sub.add_parser("issue", help="签发一次性确认令牌（明文仅输出一次）")
    _p_issue.add_argument("--patch-id", required=True)
    _p_issue.add_argument("--operator", required=True)
    _p_issue.add_argument("--ttl", type=float, default=_DEFAULT_TTL_SEC)
    _p_issue.add_argument("--path", default="")
    _args = _parser.parse_args(argv)
    if _args.cmd == "issue":
        try:
            _tok = issue_confirmation_token(
                _args.patch_id, _args.operator, ttl_sec=_args.ttl,
                path=(_args.path or None))
        except Exception as _e:
            silent_exc(_e, where="confirmation_token._main.issue", level="warning")
            sys.stderr.write(f"issue_failed: {type(_e).__name__}\n")
            return 1
        sys.stdout.write(_tok + "\n")
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(_main())
