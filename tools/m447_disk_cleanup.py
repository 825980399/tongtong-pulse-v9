# -*- coding: utf-8 -*-
"""447 刀3：清磁盘债（精确清单，默认只打印，`--apply` 才删）。

纪律
    * **只删显式清单里的绝对路径**，不做目录级递归删除、不用通配符扫目录。
    * 每个候选都要过四道复核：是文件不是目录 / 不是符号链接 / mtime 早于
      `--min-age-sec`（默认 3600s，防删正在写的文件）/ 不在保护名单里。
    * 删前把清单写成 `data/reports/m447_cleanup_<ts>.json`（路径/字节/mtime/分类），
      删后逐条回读确认"确实不在了"，再报释放量。
    * 保护名单（**永不删**）：`data/models/`、Parquet 主存、`pulse_knowledge_snapshot.json`
      本体与其最新 `.bak`、`.bak_batch445/446/447/`。

用法
    python tools/m447_disk_cleanup.py              # 只打印计划
    python tools/m447_disk_cleanup.py --apply      # 真删
"""
from __future__ import annotations

import argparse
import datetime
import glob
import gzip
import hashlib
import hmac
import json
import os
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc

#: 永远不删的路径前缀（相对仓根）
PROTECTED = (
    "data/models/",
    "data/knowledge/pulse_knowledge_snapshot.json",
    "data/knowledge/vectors.npz",
)

#: pairs 保留日（任务书：最近 3 天）
PAIRS_KEEP = ("20261102", "20261103", "20261104")

# ★493.471 A200 WP3：pulse_pairs 保留清理（总门默认关；关时旧规划逐字不变）
_M49471_PAIR_HASH_FIELDS = ("user_question", "user_name", "content")
_M49471_PAIR_TRUNC_DEFAULT = 200


def _m49471_cfg(name: str, default):
    try:
        import config as _c
        return getattr(_c, name, default)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where=f"tools/m447_disk_cleanup.py::_m49471_cfg:{name}",
                   level="debug")
        return default


def _m49471_pairs_gate_on() -> bool:
    return bool(_m49471_cfg("M49471_PULSE_PAIRS_CLEANUP", False))


def _m49471_pairs_apply_on() -> bool:
    return bool(_m49471_pairs_gate_on()
                and _m49471_cfg("M49471_PULSE_PAIRS_APPLY", False))


def _m49471_retention_days(override=None) -> int:
    _v = (override if override is not None
          else _m49471_cfg("PULSE_PAIRS_RETENTION_DAYS", 14))
    try:
        _n = int(_v)
    except (TypeError, ValueError) as _e_ret:
        silent_exc(_e_ret, where="tools/m447_disk_cleanup.py::_m49471_retention_days",
                   level="debug")
        _n = 14
    return max(1, _n)


# ★493.475 D1b：白名单 16 字段（实测生产 schema）；白名单外未知字段哈希保留结构并计数
_M49474_PAIR_WHITELIST = (
    "pulse_id", "type", "organ", "event_type", "ts", "seq",
    "target_organ", "amplitude", "correlation_id", "from",
    "matched_organs", "layer", "ttl_ns", "publish_ms",
    "lock_wait_ms", "queue_depth",
)
_M49474_PAIR_WHITELIST_SET = frozenset(_M49474_PAIR_WHITELIST)
_M49474_AGG_TOPN = 10


class SaltUnavailableError(RuntimeError):
    """★493.475 D4a：专属盐未配置/缺失/不可读/非 32B/异常 ⇒ fail-closed（不泄露盐值）。"""

    code = "salt_unavailable"

    def __init__(self, reason: str = "salt_unavailable"):
        self.reason = str(reason or "salt_unavailable")
        super().__init__("salt_unavailable")


def _m49474_cfg(name: str, default):
    try:
        import config as _c
        return getattr(_c, name, default)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where=f"tools/m447_disk_cleanup.py::_m49474_cfg:{name}",
                   level="debug")
        return default


def _m49474_salt_version() -> str:
    _v = str(_m49474_cfg("M49474_PAIRS_SALT_VERSION", "v1") or "v1").strip()
    return _v or "v1"


def _m49474_tiering_on() -> bool:
    return bool(_m49474_cfg("M49474_PAIRS_TIERING", False))


def _m49474_tier_days() -> tuple[int, int]:
    try:
        _t1 = int(_m49474_cfg("M49474_PAIRS_TIER1_DAYS", 7))
        _t2 = int(_m49474_cfg("M49474_PAIRS_TIER2_DAYS", 14))
    except (TypeError, ValueError) as _e_td:
        silent_exc(_e_td, where="tools/m447_disk_cleanup.py::_m49474_tier_days",
                   level="debug")
        _t1, _t2 = 7, 14
    _t1 = max(0, _t1)
    _t2 = max(_t1, _t2)
    return _t1, _t2


def m49474_salt_path_for_version(version: str | None = None, *,
                                 salt_file: str | None = None) -> str:
    """版本→盐文件路径解析：支持 `{version}` 模板；旧版本按配置版本 token 替换/后缀。"""
    _ver = str(version or _m49474_salt_version()).strip() or "v1"
    _base = str(salt_file if salt_file is not None
                else (_m49474_cfg("M49474_PAIRS_SALT_FILE", "") or "")).strip()
    if not _base:
        raise SaltUnavailableError("salt_unavailable")
    if "{version}" in _base:
        return _base.replace("{version}", _ver)
    _cur = _m49474_salt_version()
    if _ver == _cur:
        return _base
    _bname = os.path.basename(_base)
    if _cur and _cur in _bname:
        return os.path.join(os.path.dirname(_base), _bname.replace(_cur, _ver, 1))
    return f"{_base}.{_ver}"


def _m49474_load_salt_bytes(version: str | None = None, *,
                            salt_file: str | None = None) -> bytes:
    """读取并校验盐文件（恰好 32 字节）；任何缺失/异常 fail-closed。"""
    _ver = str(version or _m49474_salt_version()).strip() or "v1"
    _path = m49474_salt_path_for_version(_ver, salt_file=salt_file)
    try:
        if not os.path.isfile(_path):
            raise SaltUnavailableError("salt_unavailable")
        with open(_path, "rb") as _f:
            _data = _f.read(33)
    except SaltUnavailableError:
        raise
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="tools/m447_disk_cleanup.py::_m49474_load_salt_bytes",
                   level="debug")
        raise SaltUnavailableError("salt_unavailable") from None
    if len(_data) != 32:
        raise SaltUnavailableError("salt_unavailable")
    return _data


def _m49474_resolve_salt_info(salt=None, version: str | None = None, *,
                              salt_file: str | None = None) -> dict:
    _ver = str(version or _m49474_salt_version()).strip() or "v1"
    if salt is not None:
        _sb = bytes(salt) if isinstance(salt, (bytes, bytearray)) \
            else str(salt).encode("utf-8")
        if len(_sb) != 32:
            raise SaltUnavailableError("salt_unavailable")
        return {"salt": _sb, "version": _ver, "path": "", "path_digest": "injected"}
    _sb = _m49474_load_salt_bytes(_ver, salt_file=salt_file)
    _path = m49474_salt_path_for_version(_ver, salt_file=salt_file)
    return {
        "salt": _sb,
        "version": _ver,
        "path": _path,
        "path_digest": hashlib.sha256(_path.encode("utf-8")).hexdigest()[:12],
    }


def m49471_hash_text(text, salt=None, version: str | None = None, *,
                     salt_file: str | None = None) -> str:
    """★493.475 D4a：带版本前缀的不可逆 hash（`m49471_sha256:<ver>:<hex32>`）。

    盐只来自 32 字节专属盐文件（或显式 32B 注入）；缺盐/非法 fail-closed，绝不回退占位盐。
    """
    _info = _m49474_resolve_salt_info(salt=salt, version=version, salt_file=salt_file)
    _h = hashlib.sha256(
        _info["salt"] + b"\x00" + str(text).encode("utf-8")).hexdigest()[:32]
    return f"m49471_sha256:{_info['version']}:{_h}"


def m49471_parse_hash(hash_str) -> tuple[str, str] | None:
    """解析新旧哈希串：新格式返回 (version, hex32)；旧无版本 `m49471_sha256:<hex32>` 视为 v0。"""
    if not isinstance(hash_str, str):
        return None
    _s = hash_str.strip()
    if not _s.startswith("m49471_sha256:"):
        return None
    _parts = _s.split(":")
    if len(_parts) == 3:
        _ver, _hex = _parts[1], _parts[2]
        if _ver and len(_hex) == 32 and all(c in "0123456789abcdef" for c in _hex.lower()):
            return _ver, _hex.lower()
        return None
    if len(_parts) == 2:
        _hex = _parts[1]
        if len(_hex) == 32 and all(c in "0123456789abcdef" for c in _hex.lower()):
            return "v0", _hex.lower()
    return None


def m49471_hash_version(hash_str) -> str | None:
    _p = m49471_parse_hash(hash_str)
    return _p[0] if _p else None


def m49471_verify_hash_text(text, hash_str, *, salt_file: str | None = None) -> bool:
    """按串内版本选择对应盐文件验证（v1 串在 v2 轮换后可验；旧 v0 旧串兼容）。"""
    _p = m49471_parse_hash(hash_str)
    if _p is None:
        return False
    _ver, _hex = _p
    _salt_ver = _m49474_salt_version() if _ver == "v0" else _ver
    _info = _m49474_resolve_salt_info(version=_salt_ver, salt_file=salt_file)
    _calc = hashlib.sha256(
        _info["salt"] + b"\x00" + str(text).encode("utf-8")).hexdigest()[:32]
    return hmac.compare_digest(_hex, _calc)


def _m49471_sanitize_value(key: str, value, salt: bytes, stats: dict,
                           version: str = "v1"):
    if isinstance(value, dict):
        return {k: _m49471_sanitize_value(str(k), v, salt, stats, version)
                for k, v in value.items()}
    if isinstance(value, list):
        return [_m49471_sanitize_value(key, v, salt, stats, version) for v in value]
    if isinstance(value, str):
        if key in _M49471_PAIR_HASH_FIELDS and value != "":
            stats["hashed"] += 1
            stats["fields"].add(key)
            return m49471_hash_text(value, salt=salt, version=version)
        try:
            _lim = int(_m49471_cfg("M49471_PULSE_PAIRS_TRUNC_CHARS",
                                   _M49471_PAIR_TRUNC_DEFAULT) or
                       _M49471_PAIR_TRUNC_DEFAULT)
        except (TypeError, ValueError) as _e_lim:
            silent_exc(_e_lim, where="tools/m447_disk_cleanup.py::_m49471_sanitize_value.lim",
                       level="debug")
            _lim = _M49471_PAIR_TRUNC_DEFAULT
        _lim = max(16, _lim)
        if len(value) > _lim:
            stats["truncated"] += 1
            stats["fields"].add(key)
            return value[:_lim] + f"…[truncated:{len(value)}]"
    return value


def _m49474_hash_unknown_scalar(value, salt_info: dict, stats: dict):
    if isinstance(value, dict):
        return {str(k): _m49474_hash_unknown_scalar(v, salt_info, stats)
                for k, v in value.items()}
    if isinstance(value, list):
        return [_m49474_hash_unknown_scalar(v, salt_info, stats) for v in value]
    _text = value if isinstance(value, str) else json.dumps(
        value, ensure_ascii=False, sort_keys=True, default=str)
    stats["hashed"] += 1
    return m49471_hash_text(_text, salt=salt_info["salt"],
                            version=salt_info["version"])


def _m49474_sanitize_whitelist_row(row: dict, salt_info: dict) -> tuple:
    """★493.475 D1b：白名单 16 字段原样保留；白名单外未知字段哈希保留结构并计数。"""
    _st = {"hashed": 0, "truncated": 0, "unparsed": 0, "unknown_fields": 0,
           "fields": [], "salt_version": salt_info["version"]}
    _unknown_names: set = set()
    _out: dict = {}
    for _k, _v in row.items():
        _sk = str(_k)
        if _sk in _M49474_PAIR_WHITELIST_SET:
            _out[_sk] = _v
        else:
            _st["unknown_fields"] += 1
            _unknown_names.add(_sk)
            _out[_sk] = _m49474_hash_unknown_scalar(_v, salt_info, _st)
    _st["fields"] = sorted(_unknown_names)
    return _out, _st


def m49471_sanitize_pair_row(row: dict, salt=None, version: str | None = None,
                             *, salt_file: str | None = None) -> tuple:
    """★493.471/493.475：脱敏单行；TIERING 开时走白名单 16 字段+未知字段哈希。"""
    _info = _m49474_resolve_salt_info(salt=salt, version=version, salt_file=salt_file)
    if _m49474_tiering_on():
        return _m49474_sanitize_whitelist_row(row, _info)
    _st = {"hashed": 0, "truncated": 0, "unparsed": 0, "unknown_fields": 0,
           "fields": set(), "salt_version": _info["version"]}
    _out = _m49471_sanitize_value("", row, _info["salt"], _st, _info["version"])
    _st["fields"] = sorted(_st["fields"])
    return _out, _st


def m49474_pairs_tier(day: str, *, now: float | None = None) -> dict | None:
    """★493.475 D1a：按文件名日期计算三档（今天=本地日期；mtime 不参与分层）。"""
    _now = float(now if now is not None else time.time())
    _lt = time.localtime(_now)
    _today = datetime.date(_lt.tm_year, _lt.tm_mon, _lt.tm_mday)
    try:
        _dt = time.strptime(str(day), "%Y%m%d")
        _d = datetime.date(_dt.tm_year, _dt.tm_mon, _dt.tm_mday)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="tools/m447_disk_cleanup.py::m49474_pairs_tier.day",
                   level="debug")
        return None
    _age = (_today - _d).days
    _t1, _t2 = _m49474_tier_days()
    if _age < 0:
        _tier = "tier1"
    elif _age <= _t1:
        _tier = "tier1"
    elif _age <= _t2:
        _tier = "tier2"
    else:
        _tier = "tier3"
    return {"day": str(day), "age_days": _age, "tier": _tier,
            "skip_today": _age == 0,
            "in_window": _tier == "tier1",
            "tier1_days": _t1, "tier2_days": _t2}


def m49471_pairs_plan(*, now: float | None = None, root: str | None = None,
                      retention_days: int | None = None,
                      tiering: bool | None = None) -> list:
    """★493.471/493.475：pulse_pairs 计划（纯读）。

    TIERING 开：按文件名日期三档输出（tier1 保留/当日 skip；tier2 gzip 脱敏；tier3 聚合）；
    TIERING 关：保留旧单档窗口语义，并补 tier/day/age_days 字段。
    """
    _root = root or _ROOT
    _now = float(now if now is not None else time.time())
    _lt = time.localtime(_now)
    _today = datetime.date(_lt.tm_year, _lt.tm_mon, _lt.tm_mday)
    _keep_n = _m49471_retention_days(retention_days)
    _tier_on = _m49474_tiering_on() if tiering is None else bool(tiering)
    _t1, _t2 = _m49474_tier_days()
    _out: list = []
    for _p in sorted(glob.glob(os.path.join(
            _root, "data", "monitor", "pulse_pairs_*.jsonl"))):
        _day = os.path.basename(_p)[len("pulse_pairs_"):-len(".jsonl")]
        try:
            _dt = time.strptime(_day, "%Y%m%d")
            _d = datetime.date(_dt.tm_year, _dt.tm_mon, _dt.tm_mday)
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="tools/m447_disk_cleanup.py::m49471_pairs_plan.day",
                       level="debug")
            continue                  # 文件名不可解析 ⇒ 不碰
        _age_days = (_today - _d).days
        if _tier_on:
            if _age_days < 0:
                continue
            _tier = "tier1" if _age_days <= _t1 else (
                "tier2" if _age_days <= _t2 else "tier3")
            _cat = "pulse_pairs_keep" if _tier == "tier1" else "pulse_pairs_archive"
            _act = ("keep" if _tier == "tier1"
                    else ("gzip_sanitize_archive" if _tier == "tier2"
                          else "aggregate_cleanup"))
            _out.append({
                "path": _p, "rel": _rel(_p, _root), "bytes": _size(_p),
                "mtime": os.path.getmtime(_p) if os.path.exists(_p) else 0.0,
                "category": _cat, "action": _act,
                "day": _day, "age_days": _age_days, "tier": _tier,
                "retention_days": _t2,
                "in_window": _tier == "tier1",
                "skip_today": _age_days == 0,
                "skip_reason": ("today" if _age_days == 0 else
                                ("tier1_window" if _tier == "tier1" else "")),
                "needs_salt": True,
            })
            continue
        if 0 <= _age_days < _keep_n:
            continue
        _tier_old = ("tier1" if _age_days <= _t1 else
                     ("tier2" if _age_days <= _t2 else "tier3"))
        _out.append({
            "path": _p, "rel": _rel(_p, _root), "bytes": _size(_p),
            "mtime": os.path.getmtime(_p) if os.path.exists(_p) else 0.0,
            "category": "pulse_pairs_archive",
            "action": "gzip_sanitize_archive",
            "day": _day, "age_days": _age_days, "tier": _tier_old,
            "retention_days": _keep_n, "in_window": False,
            "skip_today": _age_days == 0,
            "skip_reason": "today" if _age_days == 0 else "",
            "needs_salt": True,
        })
    return _out


def _m49474_state_path(path: str) -> str:
    return path + ".m49474.state.json"


def _m49474_read_state(path: str) -> dict | None:
    _sp = _m49474_state_path(path)
    if not os.path.isfile(_sp):
        return None
    try:
        with open(_sp, encoding="utf-8") as _f:
            _d = json.load(_f)
        return _d if isinstance(_d, dict) else None
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="tools/m447_disk_cleanup.py::_m49474_read_state",
                   level="debug")
        return None


def _m49474_write_state(path: str, state: dict) -> bool:
    try:
        from nucleus.data.atomic_io import atomic_write_json as _awj
        _wr = _awj(_m49474_state_path(path), state, fsync=True, explicit=True,
                   component="m49474.pairs_state")
        return bool(getattr(_wr, "ok", False))
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="tools/m447_disk_cleanup.py::_m49474_write_state",
                   level="warning")
        return False


def _m49474_file_sha_lines(path: str) -> tuple[str, int, int]:
    _h = hashlib.sha256()
    _lines = 0
    _bytes = 0
    with open(path, "rb") as _f:
        for _raw in _f:
            _lines += 1
            _bytes += len(_raw)
            _h.update(_raw)
    return _h.hexdigest(), _lines, _bytes


def _m49474_sha_file(path: str) -> str:
    _h = hashlib.sha256()
    with open(path, "rb") as _f:
        while True:
            _b = _f.read(1024 * 1024)
            if not _b:
                break
            _h.update(_b)
    return _h.hexdigest()


def _m49474_write_sidecar(target: str) -> tuple[bool, str, str]:
    try:
        from nucleus.data.atomic_io import atomic_write_text as _awt
        _sha = _m49474_sha_file(target)
        _side = target + ".sha256"
        _wr = _awt(_side, f"{_sha}  {os.path.basename(target)}\n",
                   fsync=True, explicit=True,
                   component="m49474.pairs_sha256")
        return bool(getattr(_wr, "ok", False)), _sha, _side
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="tools/m447_disk_cleanup.py::_m49474_write_sidecar",
                   level="warning")
        return False, "", ""


def _m49474_verify_gzip(path: str, expected_lines: int) -> tuple[bool, str]:
    try:
        _n = 0
        with gzip.open(path, "rt", encoding="utf-8") as _f:
            for _ln in _f:
                _n += 1
                if _ln.strip():
                    json.loads(_ln)
        if _n != expected_lines:
            return False, f"line_count_mismatch:{_n}!={expected_lines}"
        return True, "ok"
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="tools/m447_disk_cleanup.py::_m49474_verify_gzip",
                   level="debug")
        return False, f"gzip_invalid:{type(_e).__name__}"


def _m49474_sidecar_ok(target: str) -> bool:
    _side = target + ".sha256"
    if not os.path.isfile(_side) or not os.path.isfile(target):
        return False
    try:
        _txt = open(_side, encoding="utf-8").read().strip().split()
        if not _txt:
            return False
        return hmac.compare_digest(_txt[0], _m49474_sha_file(target))
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="tools/m447_disk_cleanup.py::_m49474_sidecar_ok",
                   level="debug")
        return False


def _m49474_verify_tiered_target(target: str, tier: str, expected_lines: int,
                                 expected_src_sha: str) -> bool:
    if not os.path.isfile(target):
        return False
    if not _m49474_sidecar_ok(target):
        return False
    if tier == "tier2":
        _ok, _why = _m49474_verify_gzip(target, expected_lines)
        return _ok
    try:
        with open(target, encoding="utf-8") as _f:
            _agg = json.load(_f)
        return (isinstance(_agg, dict)
                and int(_agg.get("lines") or -1) == int(expected_lines)
                and str(_agg.get("sha256_src") or "") == str(expected_src_sha))
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="tools/m447_disk_cleanup.py::_m49474_verify_tiered_target",
                   level="debug")
        return False


def _m49474_result_base(path: str, root: str | None, apply: bool,
                        item: dict | None = None) -> dict:
    _it = item or {}
    return {
        "src": path, "src_rel": _rel(path, root), "apply": bool(apply),
        "status": "", "tier": _it.get("tier", ""),
        "day": _it.get("day", ""), "age_days": _it.get("age_days", 0),
        "bytes_before": _size(path), "bytes_after": 0,
        "lines": 0, "lines_archived": 0, "sha256": "",
        "archive": "", "archive_rel": "", "salt_version": "",
        "error": "", "unknown_fields": 0,
        "sanitize": {"hashed": 0, "truncated": 0, "unparsed": 0,
                     "unknown_fields": 0, "fields": []},
    }


def m49474_pairs_daily_aggregate(path: str, *, root: str | None = None,
                                 write: bool = True,
                                 now: float | None = None,
                                 top_n: int = _M49474_AGG_TOPN) -> dict:
    """★493.475 D1a：>14 天文件按日聚合（只读源统计；write=True 原子落盘+校验）。"""
    _root = root or _ROOT
    _now = float(now if now is not None else time.time())
    _bn = os.path.basename(path)
    _day = _bn[len("pulse_pairs_"):-len(".jsonl")] if _bn.startswith(
        "pulse_pairs_") and _bn.endswith(".jsonl") else os.path.splitext(_bn)[0]
    _h = hashlib.sha256()
    _lines = 0
    _bytes = 0
    _emit = 0
    _receive = 0
    _ev: dict[str, int] = {}
    _org: dict[str, int] = {}
    _first = None
    _last = None
    _unparsed = 0
    with open(path, "rb") as _f:
        for _raw in _f:
            _lines += 1
            _bytes += len(_raw)
            _h.update(_raw)
            try:
                _s = _raw.decode("utf-8", errors="replace").strip()
            except Exception as _e_dec:  # noqa: BLE001
                silent_exc(_e_dec, where="tools/m447_disk_cleanup.py::aggregate.decode",
                           level="debug")
                _unparsed += 1
                continue
            if not _s:
                continue
            try:
                _row = json.loads(_s)
            except Exception as _e_js:  # noqa: BLE001
                silent_exc(_e_js, where="tools/m447_disk_cleanup.py::aggregate.json",
                           level="debug")
                _unparsed += 1
                continue
            if not isinstance(_row, dict):
                _unparsed += 1
                continue
            _typ = _row.get("type")
            if _typ == "emit":
                _emit += 1
            elif _typ == "receive":
                _receive += 1
            _et = _row.get("event_type")
            if isinstance(_et, str) and _et:
                _ev[_et] = _ev.get(_et, 0) + 1
            _og = _row.get("organ")
            if isinstance(_og, str) and _og:
                _org[_og] = _org.get(_og, 0) + 1
            _ts = _row.get("ts")
            try:
                _tsf = float(_ts)
                if _first is None or _tsf < _first:
                    _first = _tsf
                if _last is None or _tsf > _last:
                    _last = _tsf
            except (TypeError, ValueError) as _e_ts:
                silent_exc(_e_ts, where="tools/m447_disk_cleanup.py::aggregate.ts",
                           level="debug")
    _top_ev = dict(sorted(_ev.items(), key=lambda kv: (-kv[1], kv[0]))[:max(1, int(top_n))])
    _top_org = dict(sorted(_org.items(), key=lambda kv: (-kv[1], kv[0]))[:max(1, int(top_n))])
    _agg = {
        "schema": "m49474_pairs_agg/v1",
        "day": _day,
        "lines": _lines,
        "bytes": _bytes,
        "sha256_src": _h.hexdigest(),
        "emit_count": _emit,
        "receive_count": _receive,
        "by_event_type_topN": _top_ev,
        "by_organ_topN": _top_org,
        "first_ts": _first,
        "last_ts": _last,
        "unparsed_lines": _unparsed,
        "src_rel": _rel(path, _root),
        "salt_version": _m49474_salt_version(),
        "generated_at": _now,
        "agg_path": "",
        "agg_rel": "",
        "agg_sha256": "",
    }
    if not write:
        return _agg
    _target = os.path.join(_root, "data", "reports", "m49474_pairs_agg",
                           f"{_day}.json")
    os.makedirs(os.path.dirname(_target), exist_ok=True)
    from nucleus.data.atomic_io import atomic_write_json as _awj
    _wr = _awj(_target, _agg, fsync=True, explicit=True,
               component="m49474.pairs_agg")
    if not getattr(_wr, "ok", False):
        raise OSError(f"aggregate_write_failed:{getattr(_wr, 'error', 'unknown')}")
    # 落盘后读回校验（lines + sha256_src 一致），不一致按失败处理（不删明文）
    with open(_target, encoding="utf-8") as _f:
        _back = json.load(_f)
    if (not isinstance(_back, dict)
            or int(_back.get("lines") or -1) != _lines
            or str(_back.get("sha256_src") or "") != _agg["sha256_src"]):
        raise ValueError("aggregate_verify_failed")
    _sc_ok, _sha, _side = _m49474_write_sidecar(_target)
    if not _sc_ok:
        raise OSError("aggregate_sha256_write_failed")
    _agg["agg_path"] = _target
    _agg["agg_rel"] = _rel(_target, _root)
    _agg["agg_sha256"] = _sha
    return _agg


def _m49474_process_tiered_file(item: dict, *, root: str | None, now: float,
                                apply: bool, salt_info: dict | None) -> dict:
    """★493.475 D1a/D1b：tier2 gzip+白名单脱敏 / tier3 按日聚合的锁/状态/校验/幂等管线。"""
    _root = root or _ROOT
    _p = str(item.get("path") or "")
    _day = str(item.get("day") or "")
    _age = int(item.get("age_days") or 0)
    _tier = str(item.get("tier") or "")
    _res = _m49474_result_base(_p, _root, apply, item)
    if salt_info:
        _res["salt_version"] = str(salt_info.get("version") or "")
    if _age == 0 or item.get("skip_today") or _day == time.strftime(
            "%Y%m%d", time.localtime(now)):
        _res["status"] = "skipped"
        _res["error"] = "today_skip"
        return _res
    if _tier == "tier1" or item.get("in_window"):
        _res["status"] = "skipped"
        _res["error"] = "tier1_window"
        return _res
    if _tier not in ("tier2", "tier3"):
        _res["status"] = "skipped"
        _res["error"] = "unsupported_tier"
        return _res
    if not os.path.isfile(_p) or os.path.islink(_p):
        _res["status"] = "skipped"
        _res["error"] = "not_regular_file"
        return _res
    if not apply:
        try:
            _sha, _lines, _bytes = _m49474_file_sha_lines(_p)
            _res["lines"] = _lines
            _res["bytes_before"] = _bytes
            _res["sha256"] = _sha
        except OSError as _e_rd:  # noqa: BLE001
            silent_exc(_e_rd, where="tools/m447_disk_cleanup.py::_process_tiered.dry",
                       level="debug")
            _res["error"] = f"{type(_e_rd).__name__}: {_e_rd}"
        _res["status"] = "dry_run"
        return _res
    if salt_info is None:
        try:
            salt_info = _m49474_resolve_salt_info()
        except SaltUnavailableError as _e_sd:
            silent_exc(_e_sd, where="tools/m447_disk_cleanup.py::_process_tiered.salt",
                       level="debug")
            _res["status"] = "failed"
            _res["error"] = "salt_unavailable"
            return _res
    _res["salt_version"] = str(salt_info.get("version") or "")
    from nucleus.data.atomic_io import lock_for as _m49474_lf
    try:
        with _m49474_lf(_p):
            if not os.path.isfile(_p) or os.path.islink(_p):
                _res["status"] = "skipped"
                _res["error"] = "not_regular_file"
                return _res
            _today_str = time.strftime("%Y%m%d", time.localtime(now))
            if _day == _today_str:
                _res["status"] = "skipped"
                _res["error"] = "today_skip"
                return _res
            try:
                _src_sha, _src_lines, _src_bytes = _m49474_file_sha_lines(_p)
            except OSError as _e_src:  # noqa: BLE001
                silent_exc(_e_src, where="tools/m447_disk_cleanup.py::_process_tiered.src",
                           level="debug")
                _res["status"] = "failed"
                _res["error"] = f"src_read_failed:{type(_e_src).__name__}"
                return _res
            _res["lines"] = _src_lines
            _res["bytes_before"] = _src_bytes
            _res["sha256"] = _src_sha
            if _tier == "tier2":
                _target = os.path.join(_root, "data", "_archive",
                                       "m49474_pairs", _day,
                                       os.path.basename(_p) + ".gz")
            else:
                _target = os.path.join(_root, "data", "reports",
                                       "m49474_pairs_agg", f"{_day}.json")
            _target_rel = _rel(_target, _root)
            _res["archive"] = _target
            _res["archive_rel"] = _target_rel
            _state = {
                "src_sha256": _src_sha, "src_bytes": _src_bytes,
                "lines": _src_lines, "tier": _tier,
                "salt_version": str(salt_info.get("version") or ""),
                "target": _target_rel, "phase": "planned",
                "day": _day, "age_days": _age, "updated_at": time.time(),
            }
            _old_state = _m49474_read_state(_p)
            if isinstance(_old_state, dict) and str(
                    _old_state.get("src_sha256") or "") == _src_sha:
                _phase = str(_old_state.get("phase") or "")
                if _phase == "deleted":
                    _res["status"] = "skipped"
                    _res["error"] = "already_deleted"
                    return _res
                if _phase in ("archived", "verified") and os.path.isfile(_target):
                    _sc_ok, _sc_sha, _sc_side = _m49474_write_sidecar(_target)
                    if not _sc_ok or not _m49474_verify_tiered_target(
                            _target, _tier, _src_lines, _src_sha):
                        _state = dict(_old_state)
                        _state.update({"phase": "failed", "error": "archive_verify_failed",
                                       "updated_at": time.time()})
                        _m49474_write_state(_p, _state)
                        _res["status"] = "failed"
                        _res["error"] = "archive_verify_failed"
                        return _res
                    _state = dict(_old_state)
                    _state.update({"phase": "verified", "updated_at": time.time()})
                    if not _m49474_write_state(_p, _state):
                        _res["status"] = "failed"
                        _res["error"] = "state_write_failed"
                        return _res
                    try:
                        os.remove(_p)
                    except OSError as _e_rm:  # noqa: BLE001
                        silent_exc(_e_rm, where="tools/m447_disk_cleanup.py::_process_tiered.rm",
                                   level="warning")
                        _state.update({"phase": "failed", "error": "delete_plaintext_failed",
                                       "updated_at": time.time()})
                        _m49474_write_state(_p, _state)
                        _res["status"] = "failed"
                        _res["error"] = "delete_plaintext_failed"
                        return _res
                    if os.path.exists(_p):
                        _state.update({"phase": "failed", "error": "plaintext_still_exists",
                                       "updated_at": time.time()})
                        _m49474_write_state(_p, _state)
                        _res["status"] = "failed"
                        _res["error"] = "plaintext_still_exists"
                        return _res
                    _state.update({"phase": "deleted", "updated_at": time.time()})
                    _m49474_write_state(_p, _state)
                    _res["status"] = "archived" if _tier == "tier2" else "aggregated"
                    _res["lines_archived"] = _src_lines
                    _res["bytes_after"] = _size(_target)
                    _res["unknown_fields"] = int(_old_state.get("unknown_fields") or 0)
                    _res["sanitize"] = _old_state.get("sanitize") or _res["sanitize"]
                    return _res
            if not _m49474_write_state(_p, _state):
                _res["status"] = "failed"
                _res["error"] = "state_write_failed"
                return _res
            if _tier == "tier2":
                os.makedirs(os.path.dirname(_target), exist_ok=True)
                _tmp = f"{_target}.tmp.{os.getpid()}"
                _tot = 0
                _hashed = 0
                _unknown = 0
                _unparsed = 0
                _fields: set = set()
                try:
                    with open(_p, "r", encoding="utf-8", errors="replace") as _src, \
                            gzip.open(_tmp, "wt", encoding="utf-8", newline="\n") as _gz_f:
                        for _ln in _src:
                            _tot += 1
                            _s = _ln.rstrip("\r\n")
                            if not _s.strip():
                                _gz_f.write("\n")
                                continue
                            try:
                                _row = json.loads(_s)
                            except Exception:  # noqa: BLE001
                                _unparsed += 1
                                _gz_f.write(json.dumps({
                                    "_m49474_unparsed_line_sha256": m49471_hash_text(
                                        _s, salt=salt_info["salt"],
                                        version=salt_info["version"]),
                                }, ensure_ascii=False) + "\n")
                                continue
                            if isinstance(_row, dict):
                                _clean, _st = _m49474_sanitize_whitelist_row(
                                    _row, salt_info)
                                _hashed += int(_st.get("hashed") or 0)
                                _unknown += int(_st.get("unknown_fields") or 0)
                                _fields.update(_st.get("fields") or [])
                                _gz_f.write(json.dumps(_clean, ensure_ascii=False) + "\n")
                            else:
                                _gz_f.write(json.dumps({
                                    "_m49474_non_object_line_sha256": m49471_hash_text(
                                        json.dumps(_row, ensure_ascii=False, sort_keys=True),
                                        salt=salt_info["salt"],
                                        version=salt_info["version"]),
                                }, ensure_ascii=False) + "\n")
                    _ok_gz, _why_gz = _m49474_verify_gzip(_tmp, _src_lines)
                    if not _ok_gz:
                        raise ValueError(_why_gz)
                    os.replace(_tmp, _target)
                except SaltUnavailableError as _e_salt:
                    silent_exc(_e_salt, where="tools/m447_disk_cleanup.py::_tier2.salt",
                               level="debug")
                    try:
                        if os.path.isfile(_tmp):
                            os.remove(_tmp)
                    except OSError as _e_tmp:  # noqa: BLE001
                        silent_exc(_e_tmp, where="tools/m447_disk_cleanup.py::_tier2.cleanup",
                                   level="debug")
                    _state.update({"phase": "failed", "error": "salt_unavailable",
                                   "updated_at": time.time()})
                    _m49474_write_state(_p, _state)
                    _res["status"] = "failed"
                    _res["error"] = "salt_unavailable"
                    return _res
                except Exception as _e_t2:  # noqa: BLE001
                    silent_exc(_e_t2, where="tools/m447_disk_cleanup.py::_tier2.archive",
                               level="warning")
                    try:
                        if os.path.isfile(_tmp):
                            os.remove(_tmp)
                    except OSError as _e_tmp2:  # noqa: BLE001
                        silent_exc(_e_tmp2, where="tools/m447_disk_cleanup.py::_tier2.cleanup2",
                                   level="debug")
                    _state.update({"phase": "failed",
                                   "error": f"{type(_e_t2).__name__}: {_e_t2}",
                                   "updated_at": time.time()})
                    _m49474_write_state(_p, _state)
                    _res["status"] = "failed"
                    _res["error"] = f"{type(_e_t2).__name__}: {_e_t2}"
                    return _res
                _sc_ok, _gz_sha, _ = _m49474_write_sidecar(_target)
                if not _sc_ok or not _m49474_verify_tiered_target(
                        _target, "tier2", _src_lines, _src_sha):
                    _state.update({"phase": "failed", "error": "archive_verify_failed",
                                   "updated_at": time.time()})
                    _m49474_write_state(_p, _state)
                    _res["status"] = "failed"
                    _res["error"] = "archive_verify_failed"
                    return _res
                _san = {"hashed": _hashed, "truncated": 0, "unparsed": _unparsed,
                        "unknown_fields": _unknown, "fields": sorted(_fields),
                        "salt_version": str(salt_info.get("version") or "")}
                _state.update({"phase": "archived", "archive_sha256": _gz_sha,
                               "unknown_fields": _unknown, "sanitize": _san,
                               "updated_at": time.time()})
                if not _m49474_write_state(_p, _state):
                    _res["status"] = "failed"
                    _res["error"] = "state_write_failed"
                    return _res
                _state.update({"phase": "verified", "updated_at": time.time()})
                _m49474_write_state(_p, _state)
                _res["sanitize"] = _san
                _res["unknown_fields"] = _unknown
                _res["lines_archived"] = _src_lines
                _res["bytes_after"] = _size(_target)
                try:
                    os.remove(_p)
                except OSError as _e_rm2:  # noqa: BLE001
                    silent_exc(_e_rm2, where="tools/m447_disk_cleanup.py::_tier2.rm",
                               level="warning")
                    _state.update({"phase": "failed", "error": "delete_plaintext_failed",
                                   "updated_at": time.time()})
                    _m49474_write_state(_p, _state)
                    _res["status"] = "failed"
                    _res["error"] = "delete_plaintext_failed"
                    return _res
                if os.path.exists(_p):
                    _state.update({"phase": "failed", "error": "plaintext_still_exists",
                                   "updated_at": time.time()})
                    _m49474_write_state(_p, _state)
                    _res["status"] = "failed"
                    _res["error"] = "plaintext_still_exists"
                    return _res
                _state.update({"phase": "deleted", "updated_at": time.time()})
                _m49474_write_state(_p, _state)
                _res["status"] = "archived"
                return _res
            # tier3：按日聚合 + 校验通过后才删明文
            try:
                _agg = m49474_pairs_daily_aggregate(_p, root=_root, write=True,
                                                    now=now)
                _target = str(_agg.get("agg_path") or _target)
                _target_rel = _rel(_target, _root)
                if not _m49474_verify_tiered_target(_target, "tier3",
                                                    _src_lines, _src_sha):
                    raise ValueError("aggregate_verify_failed")
            except Exception as _e_t3:  # noqa: BLE001
                silent_exc(_e_t3, where="tools/m447_disk_cleanup.py::_tier3.aggregate",
                           level="warning")
                _state.update({"phase": "failed",
                               "error": f"{type(_e_t3).__name__}: {_e_t3}",
                               "updated_at": time.time()})
                _m49474_write_state(_p, _state)
                _res["status"] = "failed"
                _res["error"] = f"{type(_e_t3).__name__}: {_e_t3}"
                return _res
            _res["archive"] = _target
            _res["archive_rel"] = _target_rel
            _state.update({"phase": "archived", "target": _target_rel,
                           "updated_at": time.time()})
            _m49474_write_state(_p, _state)
            _state.update({"phase": "verified", "updated_at": time.time()})
            _m49474_write_state(_p, _state)
            try:
                os.remove(_p)
            except OSError as _e_rm3:  # noqa: BLE001
                silent_exc(_e_rm3, where="tools/m447_disk_cleanup.py::_tier3.rm",
                           level="warning")
                _state.update({"phase": "failed", "error": "delete_plaintext_failed",
                               "updated_at": time.time()})
                _m49474_write_state(_p, _state)
                _res["status"] = "failed"
                _res["error"] = "delete_plaintext_failed"
                return _res
            if os.path.exists(_p):
                _state.update({"phase": "failed", "error": "plaintext_still_exists",
                               "updated_at": time.time()})
                _m49474_write_state(_p, _state)
                _res["status"] = "failed"
                _res["error"] = "plaintext_still_exists"
                return _res
            _state.update({"phase": "deleted", "updated_at": time.time()})
            _m49474_write_state(_p, _state)
            _res["status"] = "aggregated"
            _res["lines_archived"] = _src_lines
            _res["bytes_after"] = _size(_target)
            return _res
    except Exception as _e_outer:  # noqa: BLE001
        silent_exc(_e_outer, where="tools/m447_disk_cleanup.py::_process_tiered",
                   level="warning")
        _res["status"] = "failed"
        _res["error"] = f"{type(_e_outer).__name__}: {_e_outer}"
        return _res


def m49471_archive_and_sanitize_file(path: str, *, root: str | None = None,
                                     apply: bool = False, now: float | None = None,
                                     salt=None, salt_file: str | None = None) -> dict:
    """★493.471/493.475：脱敏 → gzip 归档（或 tiering 三档管线）→ 校验 → 删明文。

    D4a：无盐/盐非法 fail-closed（`salt_unavailable`），不写不删，源文件字节不变。
    D1a/D1b：`M49474_PAIRS_TIERING=True` 时按文件名日期进入 tier2 gzip+白名单 /
    tier3 按日聚合+校验管线（含 lock_for、状态文件、幂等/中断恢复）。
    """
    _root = root or _ROOT
    _now = float(now if now is not None else time.time())
    _res = _m49474_result_base(path, _root, apply)
    if not _m49471_pairs_gate_on():
        _res["status"] = "disabled"
        _res["error"] = "gate_off"
        return _res
    if apply and not _m49471_pairs_apply_on():
        _res["status"] = "disabled"
        _res["error"] = "apply_disabled"
        return _res
    if not os.path.isfile(path) or os.path.islink(path):
        _res["status"] = "skipped"
        _res["error"] = "not_regular_file"
        return _res
    _bn = os.path.basename(path)
    _day = (_bn[len("pulse_pairs_"):-len(".jsonl")]
            if _bn.startswith("pulse_pairs_") and _bn.endswith(".jsonl") else "")
    _tinfo = m49474_pairs_tier(_day, now=_now) if _day else None
    if _tinfo:
        _res["day"] = _day
        _res["age_days"] = _tinfo["age_days"]
        _res["tier"] = _tinfo["tier"]
    _tiering = _m49474_tiering_on()
    if _tinfo and _tinfo.get("skip_today") and not _tiering:
        _res["status"] = "skipped"
        _res["error"] = "today_skip"
        return _res
    if _tiering and _tinfo and (_tinfo.get("skip_today")
                                or _tinfo.get("in_window")):
        _item = {"path": path, "day": _day,
                 "age_days": _tinfo["age_days"], "tier": _tinfo["tier"],
                 "skip_today": _tinfo["skip_today"],
                 "in_window": _tinfo["in_window"]}
        return _m49474_process_tiered_file(
            _item, root=_root, now=_now, apply=apply, salt_info=None)
    if not apply:
        _salt_info = None
        try:
            _salt_info = _m49474_resolve_salt_info(
                salt=salt, salt_file=salt_file)
        except SaltUnavailableError as _e_sa:
            silent_exc(_e_sa, where="tools/m447_disk_cleanup.py::m49471_archive.dry_salt",
                       level="debug")
            _salt_info = None
        if _salt_info:
            _res["salt_version"] = str(_salt_info.get("version") or "")
        if _tiering and _tinfo:
            _item = {"path": path, "day": _day,
                     "age_days": _tinfo["age_days"],
                     "tier": _tinfo["tier"],
                     "skip_today": _tinfo["skip_today"],
                     "in_window": _tinfo["in_window"]}
            return _m49474_process_tiered_file(
                _item, root=_root, now=_now, apply=False, salt_info=_salt_info)
        _res["needs_salt"] = _salt_info is None
        try:
            with open(path, "rb") as _f:
                _res["lines"] = sum(1 for _ in _f)
        except OSError as _e:  # noqa: BLE001
            silent_exc(_e, where="tools/m447_disk_cleanup.py::m49471_archive.dry",
                       level="debug")
            _res["error"] = f"{type(_e).__name__}: {_e}"
        _res["status"] = "dry_run"
        return _res
    # APPLY：先校验盐（无盐/坏盐 fail-closed，不触碰源文件）
    try:
        _salt_info = _m49474_resolve_salt_info(
            salt=salt, salt_file=salt_file)
    except SaltUnavailableError as _e_sb:
        silent_exc(_e_sb, where="tools/m447_disk_cleanup.py::m49471_archive.apply_salt",
                   level="debug")
        _res["status"] = "failed"
        _res["error"] = "salt_unavailable"
        _res["salt_version"] = _m49474_salt_version()
        return _res
    _res["salt_version"] = str(_salt_info.get("version") or "")
    if _tiering:
        if not _tinfo:
            _res["status"] = "skipped"
            _res["error"] = "invalid_day_filename"
            return _res
        _item = {"path": path, "day": _day,
                 "age_days": _tinfo["age_days"], "tier": _tinfo["tier"],
                 "skip_today": _tinfo["skip_today"],
                 "in_window": _tinfo["in_window"]}
        return _m49474_process_tiered_file(
            _item, root=_root, now=_now, apply=True, salt_info=_salt_info)
    from nucleus.data.atomic_io import lock_for as _m49474_lf
    try:
        with _m49474_lf(path):
            if _tinfo and _tinfo.get("skip_today"):
                _res["status"] = "skipped"
                _res["error"] = "today_skip"
                return _res
            return _m49471_archive_legacy_locked(
                path, _root, _now, _res, _salt_info)
    except Exception as _e_lk:  # noqa: BLE001
        silent_exc(_e_lk, where="tools/m447_disk_cleanup.py::m49471_archive.lock",
                   level="warning")
        _res["status"] = "failed"
        _res["error"] = f"{type(_e_lk).__name__}: {_e_lk}"
        return _res


def _m49471_archive_legacy_locked(path: str, root: str, now: float,
                                  res: dict, salt_info: dict) -> dict:
    """★493.471 旧单档 gzip 管线（TIERING=False 兼容；已持源路径锁，盐已校验）。"""
    _res = res
    _salt = salt_info["salt"]
    _ver = salt_info["version"]
    _res["salt_version"] = _ver
    _gz = path + ".gz"
    if os.path.exists(_gz):
        _ts = time.strftime("%Y%m%d_%H%M%S", time.localtime(now))
        _gz = f"{path}.{_ts}.gz"
        _i = 1
        while os.path.exists(_gz):
            _gz = f"{path}.{_ts}_{_i}.gz"
            _i += 1
    _hashed = 0
    _truncated = 0
    _unparsed = 0
    _unknown = 0
    _fields: set = set()
    _total = 0
    _tmp = _gz + f".tmp.{os.getpid()}"
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as _src, \
                gzip.open(_tmp, "wt", encoding="utf-8", newline="\n") as _gz_f:
            for _ln in _src:
                _total += 1
                _s = _ln.rstrip("\r\n")
                if not _s.strip():
                    _gz_f.write("\n")
                    continue
                try:
                    _row = json.loads(_s)
                except Exception:  # noqa: BLE001
                    _unparsed += 1
                    _gz_f.write(json.dumps({
                        "_m49471_unparsed_line_sha256": m49471_hash_text(
                            _s, salt=_salt, version=_ver),
                        "len": len(_s),
                    }, ensure_ascii=False) + "\n")
                    continue
                if isinstance(_row, dict):
                    _st = {"hashed": 0, "truncated": 0, "unknown_fields": 0,
                           "fields": set()}
                    _clean = _m49471_sanitize_value(
                        "", _row, _salt, _st, _ver)
                    _hashed += int(_st.get("hashed") or 0)
                    _truncated += int(_st.get("truncated") or 0)
                    _fields.update(_st.get("fields") or [])
                    _gz_f.write(json.dumps(_clean, ensure_ascii=False) + "\n")
                else:
                    _clean_v, _st = m49471_sanitize_pair_row(
                        {"value": _row}, salt=_salt, version=_ver)
                    _hashed += int(_st.get("hashed") or 0)
                    _truncated += int(_st.get("truncated") or 0)
                    _fields.update(_st.get("fields") or [])
                    _gz_f.write(json.dumps(_clean_v.get("value"),
                                           ensure_ascii=False) + "\n")
        _ok_gz, _why_gz = _m49474_verify_gzip(_tmp, _total)
        if not _ok_gz:
            raise ValueError(_why_gz)
        os.replace(_tmp, _gz)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="tools/m447_disk_cleanup.py::m49471_archive",
                   level="warning")
        _res["status"] = "failed"
        _res["error"] = f"{type(_e).__name__}: {_e}"
        _res["lines"] = _total
        _res["sanitize"] = {"hashed": _hashed, "truncated": _truncated,
                            "unparsed": _unparsed, "unknown_fields": _unknown,
                            "fields": sorted(_fields)}
        try:
            if os.path.isfile(_tmp):
                os.remove(_tmp)
        except OSError as _e2:  # noqa: BLE001
            silent_exc(_e2, where="tools/m447_disk_cleanup.py::m49471_archive.cleanup",
                       level="debug")
        return _res
    _res["lines"] = _total
    _res["lines_archived"] = _total
    _res["archive"] = _gz
    _res["archive_rel"] = _rel(_gz, root)
    _res["bytes_after"] = _size(_gz)
    _res["unknown_fields"] = _unknown
    _res["sanitize"] = {"hashed": _hashed, "truncated": _truncated,
                        "unparsed": _unparsed, "unknown_fields": _unknown,
                        "fields": sorted(_fields)}
    try:
        _src_sha, _, _ = _m49474_file_sha_lines(path)
        _res["sha256"] = _src_sha
    except OSError as _e_sha:  # noqa: BLE001
        silent_exc(_e_sha, where="tools/m447_disk_cleanup.py::m49471_archive.sha",
                   level="debug")
    try:
        os.remove(path)
    except OSError as _e:  # noqa: BLE001
        silent_exc(_e, where="tools/m447_disk_cleanup.py::m49471_archive.remove_plain",
                   level="warning")
        _res["status"] = "failed"
        _res["error"] = f"delete_plaintext_failed:{type(_e).__name__}: {_e}"
        return _res
    if os.path.exists(path):
        _res["status"] = "failed"
        _res["error"] = "plaintext_still_exists"
        return _res
    _res["status"] = "archived"
    return _res


def _m49474_write_pairs_report(summary: dict, planned_items: list,
                                report_dir: str | None, root: str,
                                now: float) -> tuple[str, str]:
    """写/更新 pairs 清理清单（原子替换）；doc 含 planned[] 列表与 results[]。"""
    _rep_dir = report_dir or os.path.join(root, "data", "reports")
    _rep = os.path.join(
        _rep_dir, "m49471_pairs_cleanup_%s.json" % time.strftime(
            "%Y%m%d_%H%M%S", time.localtime(now)))
    try:
        os.makedirs(_rep_dir, exist_ok=True)
        _base = _rep[:-5]
        _i = 1
        while os.path.exists(_rep) and not summary.get("report"):
            _rep = f"{_base}_{_i}.json"
            _i += 1
        _doc = dict(summary)
        _doc["planned"] = planned_items
        _doc["planned_count"] = len(planned_items)
        from nucleus.data.atomic_io import atomic_write_json as _awj
        _wr = _awj(_rep, _doc, fsync=True, explicit=True,
                   component="m49474.pairs_cleanup_report")
        if not getattr(_wr, "ok", False):
            raise OSError(str(getattr(_wr, "error", "report_write_failed")))
        return _rep, _rel(_rep, root)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="tools/m447_disk_cleanup.py::m49474_write_pairs_report",
                   level="warning")
        return "", ""


def m49471_run_pairs_cleanup(*, now: float | None = None, apply: bool = False,
                             root: str | None = None, dry_run: bool = True,
                             report_dir: str | None = None,
                             retention_days: int | None = None,
                             write_report: bool | None = None,
                             salt_file: str | None = None) -> dict:
    """★493.471/493.475：pulse_pairs 清理入口（dry-run 默认；盐/门禁 fail-closed）。"""
    _root = root or _ROOT
    _now = float(now if now is not None else time.time())
    _tiering = _m49474_tiering_on()
    _do_apply = bool(apply and not dry_run)
    _sv = _m49474_salt_version()
    if not _m49471_pairs_gate_on():
        return {
            "at": _now, "gate": False, "disabled": True, "apply": False,
            "dry_run": True, "now": _now,
            "retention_days": _m49471_retention_days(retention_days),
            "salt_version": _sv, "planned": 0, "planned_items": [],
            "archived": 0, "failed": 0, "results": [],
            "report": "", "report_rel": "", "error": "gate_off",
        }
    if _do_apply and not _m49471_pairs_apply_on():
        return {
            "at": _now, "gate": True, "disabled": True, "apply": False,
            "dry_run": True, "now": _now,
            "retention_days": _m49471_retention_days(retention_days),
            "salt_version": _sv, "planned": 0, "planned_items": [],
            "archived": 0, "failed": 0, "results": [],
            "report": "", "report_rel": "", "error": "apply_disabled",
        }
    _items = m49471_pairs_plan(now=_now, root=_root,
                               retention_days=retention_days,
                               tiering=_tiering)
    _salt_info = None
    if _do_apply:
        try:
            _salt_info = _m49474_resolve_salt_info(salt_file=salt_file)
        except SaltUnavailableError as _e_sc:
            silent_exc(_e_sc, where="tools/m447_disk_cleanup.py::m49471_run.salt",
                       level="debug")
            return {
                "at": _now, "gate": True, "apply": False, "dry_run": False,
                "now": _now,
                "retention_days": _m49471_retention_days(retention_days),
                "salt_version": _sv, "planned": len(_items),
                "planned_items": _items, "archived": 0, "failed": 0,
                "results": [], "report": "", "report_rel": "",
                "error": "salt_unavailable",
            }
        _sv = str(_salt_info.get("version") or _sv)
    _summary = {
        "at": _now,
        "gate": True,
        "apply": _do_apply,
        "dry_run": not _do_apply,
        "now": _now,
        "retention_days": _m49471_retention_days(retention_days),
        "salt_version": _sv,
        "planned": len(_items),
        "planned_items": _items,
        "archived": 0,
        "failed": 0,
        "results": [],
        "report": "",
        "report_rel": "",
    }
    _want_report = _do_apply if write_report is None else bool(write_report)
    if _want_report:
        _rep, _rep_rel = _m49474_write_pairs_report(
            _summary, _items, report_dir, _root, _now)
        _summary["report"] = _rep
        _summary["report_rel"] = _rep_rel
    _results: list = []
    for _it in _items:
        if _tiering:
            _tier = str(_it.get("tier") or "")
            _age = int(_it.get("age_days") or 0)
            if (_it.get("category") == "pulse_pairs_keep"
                    or _tier == "tier1" or _age == 0
                    or _it.get("skip_today")):
                _rr = _m49474_result_base(_it["path"], _root, _do_apply, _it)
                _rr["status"] = "skipped"
                _rr["error"] = ("today_skip"
                                if (_age == 0 or _it.get("skip_today"))
                                else "tier1_window")
                _rr["salt_version"] = _sv
                _results.append(_rr)
                continue
            _results.append(_m49474_process_tiered_file(
                _it, root=_root, now=_now, apply=_do_apply,
                salt_info=_salt_info))
        else:
            _results.append(m49471_archive_and_sanitize_file(
                _it["path"], root=_root, apply=_do_apply, now=_now,
                salt_file=salt_file))
    _ok_statuses = ("archived", "aggregated", "cleaned", "deleted",
                    "dry_run", "skipped", "skipped_idempotent")
    _failed = sum(1 for r in _results
                  if r.get("status") not in _ok_statuses)
    _archived = sum(1 for r in _results
                    if r.get("status") in ("archived", "aggregated"))
    _summary["results"] = _results
    _summary["archived"] = _archived
    _summary["failed"] = _failed
    if _summary["report"]:
        _rep2, _rel2 = _m49474_write_pairs_report(
            _summary, _items, report_dir, _root, _now)
        if _rep2:
            _summary["report"] = _rep2
            _summary["report_rel"] = _rel2
    return _summary



def m49471_daily_entry(*, now: float | None = None, root: str | None = None,
                       report_dir: str | None = None) -> dict:
    """★493.471 WP3：日常调度入口（受总门 `M49471_PULSE_PAIRS_CLEANUP` 控制，默认不启）。"""
    if not _m49471_pairs_gate_on():
        return {"enabled": False, "status": "disabled"}
    _apply = bool(_m49471_cfg("M49471_PULSE_PAIRS_APPLY", False))
    _r = m49471_run_pairs_cleanup(
        now=now, apply=_apply, root=root, dry_run=not _apply,
        report_dir=report_dir, write_report=True)
    _r["enabled"] = True
    _r["status"] = ("failed" if _r.get("failed")
                    else ("applied" if _apply else "dry_run"))
    return _r


def _rel(p: str, root: str | None = None) -> str:
    return os.path.relpath(p, root or _ROOT).replace("\\", "/")


def _size(p: str) -> int:
    try:
        return os.path.getsize(p)
    except OSError as _e:
        silent_exc(_e, where="tools/m447_disk_cleanup.py::_size", level="debug")
        return 0


def _guarded(p: str, *, min_age_sec: float, now: float,
             root: str | None = None) -> tuple[bool, str]:
    """四道复核。返回 ``(ok, why)``。`root` 仅供隔离单测注入。"""
    if not os.path.isfile(p):
        return False, "不是普通文件"
    if os.path.islink(p):
        return False, "符号链接"
    _r = _rel(p, root)
    if any(_r.startswith(_x) for _x in PROTECTED):
        return False, "保护名单"
    if os.path.basename(p) == "pulse_knowledge_snapshot.json":
        return False, "知识快照本体"
    try:
        _age = now - os.path.getmtime(p)
    except OSError as _e:
        silent_exc(_e, where="tools/m447_disk_cleanup.py::_guarded mtime", level="debug")
        return False, "读不到 mtime"
    if _age < min_age_sec:
        return False, f"太新（{_age:.0f}s < {min_age_sec:.0f}s）"
    return True, "ok"


def plan(*, now: float | None = None, orphan_min_mb: float = 100.0,
         root: str | None = None) -> list:
    """生成删除计划（纯读）。每项：path/rel/bytes/mtime/category。

    `root` 仅供隔离单测注入（默认仓根）；生产调用方不传。
    """
    _root = root or _ROOT
    _now = float(now if now is not None else time.time())
    _out: list = []

    def _add(p: str, category: str) -> None:
        _out.append({"path": p, "rel": _rel(p, _root), "bytes": _size(p),
                     "mtime": os.path.getmtime(p) if os.path.exists(p) else 0.0,
                     "category": category})

    # ① data/reports/memory/：tracemalloc 基线，只留**最新一份**；孤儿 .tmp 全删
    _mem = os.path.join(_root, "data", "reports", "memory")
    _all_mem = ([os.path.join(_mem, n) for n in os.listdir(_mem)]
                if os.path.isdir(_mem) else [])
    _all_mem = [p for p in _all_mem if os.path.basename(p).startswith("_tm_baseline")]
    # ★「留最新一份」只在**正式快照**里选；`.snap.tmp` 是写一半留下的临时件，
    #   一律删（它再新也不是可用基线，留着只会让下一个人以为是有效读数）。
    _snaps = sorted([p for p in _all_mem if p.endswith(".snap")],
                    key=lambda x: os.path.getmtime(x), reverse=True)
    for _p in _snaps[1:]:
        _add(_p, "tracemalloc_baseline")
    for _p in _all_mem:
        if _p.endswith(".snap.tmp"):
            _add(_p, "tracemalloc_baseline")

    # ② data/knowledge/：mkstemp 随机名孤儿快照（`snapshot_<8位随机>.json`）
    _kd = os.path.join(_root, "data", "knowledge")
    if os.path.isdir(_kd):
        for _n in sorted(os.listdir(_kd)):
            if not (_n.startswith("snapshot_") and _n.endswith(".json")):
                continue
            _p = os.path.join(_kd, _n)
            _stem = _n[len("snapshot_"):-len(".json")]
            if len(_stem) != 8 or not _stem.isalnum():
                continue                  # 不是 mkstemp 随机名，不碰
            # 任务书点名的是「2 个、约 1.3GB」这两个大件；同类的两个小件
            # （09-28 的 10.8MB / 9.1MB）**不在点名范围内** ⇒ 不删，只在计划里报出来
            # 供人裁决（删除动作宁少不多：多删一次要恢复，少删一次只是占地方）。
            if _size(_p) < orphan_min_mb * 1048576.0:
                print(f"   · 同类孤儿但不在任务书清单（保留待裁决）: {_rel(_p, _root)}  {_human(_size(_p))}")
                continue
            _add(_p, "orphan_knowledge_snapshot")

    # ③ data/monitor/pulse_pairs_*.jsonl：★493.475 WP-A fail-closed
    #   总门关时不再进入旧 PAIRS_KEEP 删除计划（pairs 只报跳过原因，不删不写）；
    #   总门开时仅把可归档项（取消 tier1 keep）纳入 pairs 清理管线（CLI 仍需 --apply-pairs）。
    if _m49471_pairs_gate_on():
        for _it in m49471_pairs_plan(now=_now, root=_root):
            if _it.get("category") == "pulse_pairs_archive":
                _out.append(_it)

    # ④ data/_archive/：重复备份（.trim.bak 是仍在盘上的那份的裁切副本）
    _trim = os.path.join(_root, "data", "_archive",
                         "pulse_pairs_20261102.jsonl.trim.bak")
    if os.path.exists(_trim):
        _add(_trim, "archive_duplicate")
    _kb = os.path.join(_root, "data", "_archive", "knowledge_backups")
    if os.path.isdir(_kb):
        _gz = sorted([os.path.join(_kb, n) for n in os.listdir(_kb)],
                     key=lambda x: os.path.getmtime(x), reverse=True)
        for _p in _gz[1:]:                # 只留最新一份冷备
            _add(_p, "archive_duplicate")
    return _out


def _human(n: float) -> str:
    for _u in ("B", "KB", "MB", "GB"):
        if n < 1024 or _u == "GB":
            return f"{n:.1f}{_u}"
        n /= 1024.0
    return f"{n:.1f}GB"


def _du_mb(p: str) -> float:
    _t = 0
    for _dp, _dns, _fns in os.walk(p):
        _dns[:] = [_d for _d in _dns if not _d.startswith(".git")]
        for _f in _fns:
            _t += _size(os.path.join(_dp, _f))
    return _t / 1048576.0


def main(argv=None) -> int:
    _ap = argparse.ArgumentParser(description="447 刀3 磁盘清理")
    _ap.add_argument("--apply", action="store_true", help="真的删（默认只打印）")
    _ap.add_argument("--dry-run", action="store_true",
                     help="显式只打印计划（默认行为；优先于 --apply）")
    _ap.add_argument("--apply-pairs", action="store_true",
                     help="★493.475 显式允许 pulse_pairs 清理路径（仍需总门开）")
    _ap.add_argument("--min-age-sec", type=float, default=3600.0)
    _args = _ap.parse_args(argv)

    _now = time.time()
    _m49471_gate = _m49471_pairs_gate_on()
    _items_all = plan(now=_now)
    _pair_cats = ("pulse_pairs", "pulse_pairs_archive", "pulse_pairs_keep")
    _pair_items = [i for i in _items_all
                   if i.get("category") in _pair_cats]
    _items = [i for i in _items_all
              if i.get("category") not in _pair_cats]
    _by_cat: dict = {}
    for _it in _items:
        _by_cat.setdefault(_it["category"], [0, 0])
        _by_cat[_it["category"]][0] += 1
        _by_cat[_it["category"]][1] += _it["bytes"]

    _tot = _human(sum(i["bytes"] for i in _items))
    print(f"== 删除计划（{len(_items)} 项 / {_tot}）==")
    for _c, (_n, _b) in sorted(_by_cat.items(), key=lambda kv: -kv[1][1]):
        print(f"  {_c:<28s} {_n:3d} 项  {_human(_b)}")
    for _it in _items:
        print("   - {}  {}".format(_rel_ok(_it), _human(_it["bytes"])))

    _ok, _skip = [], []
    for _it in _items:
        _g, _why = _guarded(_it["path"], min_age_sec=_args.min_age_sec, now=_now,
                            root=_ROOT)
        (_ok if _g else _skip).append((_it, _why))
    if _skip:
        print(f"\n== 复核拦下 {len(_skip)} 项（不删）==")
        for _it, _why in _skip:
            print(f"   ! {_it['rel']}  ← {_why}")

    # ★493.475 WP-A：pairs 清理 fail-closed（默认 --apply 不删 pairs；显式 --apply-pairs + 总门）
    _pairs_allowed = bool(_m49471_gate and _args.apply_pairs)
    if _pairs_allowed:
        _pairs_reason = "allowed"
    elif not _m49471_gate and _args.apply_pairs:
        _pairs_reason = ("gate_off: M49471_PULSE_PAIRS_CLEANUP=False"
                         " 拒绝 --apply-pairs")
    elif not _m49471_gate:
        _pairs_reason = ("gate_off_or_no_--apply-pairs: "
                         "M49471_PULSE_PAIRS_CLEANUP=False 且未显式 --apply-pairs")
    else:
        _pairs_reason = "requires_--apply-pairs: 默认 --apply 不触碰 pairs"
    if _pair_items:
        print(f"\n== pulse_pairs 计划（保留窗口 {_m49471_retention_days()} 天; "
              f"tiering={_m49474_tiering_on()}）: {len(_pair_items)} 项 ==")
        for _it in _pair_items:
            print("   - {}  {}  day={} age_days={} tier={}".format(
                _it["rel"], _human(_it["bytes"]), _it.get("day"),
                _it.get("age_days"), _it.get("tier", "")))
    if not _pairs_allowed:
        print(f"\n== pulse_pairs 跳过：{_pairs_reason} ==")

    _freed_plan = _human(sum(i["bytes"] for i, _ in _ok))
    print(f"\n== 可删 {len(_ok)} 项 / {_freed_plan} ==")
    _do_apply = bool(_args.apply and not _args.dry_run)
    if not _do_apply:
        print("DRY-RUN：未删任何文件（加 --apply 才删）")
        if _pairs_allowed:
            _pr_dry = m49471_run_pairs_cleanup(
                now=_now, apply=False, dry_run=True, write_report=False)
            print("pulse_pairs 归档 DRY-RUN：计划 {} 项 / 已归档 {} / 失败 {}".format(
                _pr_dry.get("planned"), _pr_dry.get("archived"),
                _pr_dry.get("failed")))
        return 0

    _before_mb = _du_mb(os.path.join(_ROOT, "data"))
    _manifest = os.path.join(_ROOT, "data", "reports",
                             "m447_cleanup_{}.json".format(time.strftime("%Y%m%d_%H%M%S")))
    try:
        os.makedirs(os.path.dirname(_manifest), exist_ok=True)
        with open(_manifest, "w", encoding="utf-8", newline="\n") as _f:
            json.dump({"at": _now, "at_str": time.strftime("%Y-%m-%d %H:%M:%S"),
                       "apply": True, "gate": _m49471_gate,
                       "apply_pairs": bool(_args.apply_pairs),
                       "pairs_policy": _pairs_reason,
                       "salt_version": _m49474_salt_version(),
                       "planned": _items,
                       "skipped": [{"rel": i["rel"], "why": w} for i, w in _skip],
                       "data_dir_mb_before": round(_before_mb, 1)},
                      _f, ensure_ascii=False, indent=1)
        print("清单:", _rel(_manifest))
    except OSError as _e:
        silent_exc(_e, where="tools/m447_disk_cleanup.py::main 写清单", level="warning")
        print("FAIL: 清单写不出来，拒绝删除（无清单不删）")
        return 1

    _freed = 0
    _deleted, _failed = [], []
    for _it, _why in _ok:
        try:
            os.remove(_it["path"])
            if os.path.exists(_it["path"]):
                _failed.append((_it["rel"], "删后仍存在"))
                continue
            _freed += int(_it["bytes"])
            _deleted.append(_it["rel"])
        except OSError as _e:
            silent_exc(_e, where="tools/m447_disk_cleanup.py::main 删除", level="warning")
            _failed.append((_it["rel"], f"{type(_e).__name__}: {_e}"))

    _after_mb = _du_mb(os.path.join(_ROOT, "data"))
    print("\n== 结果 ==")
    print(f"  删除成功 {len(_deleted)} 项 / 失败 {len(_failed)} 项")
    print(f"  释放 {_human(_freed)}（{_freed} 字节）")
    print(f"  data 目录 {round(_before_mb, 1)} → {round(_after_mb, 1)} MB")
    for _r, _w in _failed:
        print(f"  ! 失败 {_r} ← {_w}")

    try:
        with open(_manifest, "r", encoding="utf-8") as _f:
            _doc = json.load(_f)
        _doc["deleted"] = _deleted
        _doc["failed"] = [{"rel": r, "why": w} for r, w in _failed]
        _doc["freed_bytes"] = _freed
        _doc["data_dir_mb_after"] = round(_after_mb, 1)
        with open(_manifest, "w", encoding="utf-8", newline="\n") as _f:
            json.dump(_doc, _f, ensure_ascii=False, indent=1)
    except (OSError, ValueError) as _e:
        silent_exc(_e, where="tools/m447_disk_cleanup.py::main 回填清单", level="warning")
    _m49471_pairs_failed = 0
    if _pairs_allowed:
        _pairs_apply = _m49471_pairs_apply_on()
        _pr = m49471_run_pairs_cleanup(
            now=_now, apply=_pairs_apply, dry_run=not _pairs_apply,
            write_report=True)
        _m49471_pairs_failed = int(_pr.get("failed") or 0)
        if _pr.get("error"):
            _m49471_pairs_failed = max(_m49471_pairs_failed, 1)
        print("\n== pulse_pairs 归档 ==")
        print("  gate=True APPLY={} planned={} archived={} failed={} error={} report={}".format(
            _pairs_apply, _pr.get("planned"), _pr.get("archived"),
            _m49471_pairs_failed, _pr.get("error", ""),
            _pr.get("report_rel", "")))
        if _m49471_pairs_failed:
            print("FAIL: pulse_pairs 归档存在失败/被拒项（原明文未删除，详见清单）")
    else:
        print(f"\n== pulse_pairs 跳过：{_pairs_reason} ==")
    return 0 if (not _failed and not _m49471_pairs_failed) else 2


def _rel_ok(it: dict) -> str:
    return it.get("rel") or it.get("path") or ""


if __name__ == "__main__":
    sys.exit(main())
