# -*- coding: utf-8 -*-
"""493.392 MVP-2：大模型影子 B1 离线回放（脱敏数据出口 + 适配器接口 + 回放）。

边界（任务书 493.392）：
- 仅标准库；**不联网、不起线程、不 import 生产启动链/器官**；
- 只做 B1 离线回放（B2 后台队列不实现）；
- 适配器默认禁用（ENABLED_BY_DEFAULT=False），真实 API 需后续另批授权；
- 只读输入副本（tmp），输出仅写安全目录（拒绝仓库 data/logs）。
"""
from __future__ import annotations

import datetime as _dt
import hashlib as _hl
import json as _json
import logging as _logging
import math as _math
import os as _os
import re as _re
import time as _time
import unicodedata as _ud
from pathlib import Path as _Path
from typing import Any, Callable

_LOG = _logging.getLogger(__name__)

# ---------------- 固定常量（名字固定，便于验收） ----------------
SCHEMA_VERSION = "m493392_v1"
SHADOW_MODE = "B1_offline_replay"
ENABLED_BY_DEFAULT = False
# 假设值、未实测：本批没有任何真实 API 外呼，仅作后续真实适配器预算占位
DAILY_CALL_BUDGET_DEFAULT = 500
DEFAULT_TIMEOUT_S = 3.0
CANDIDATE_CONF_LT = 0.50

_VALID_SOURCES = frozenset(("memory", "dialogue", "console", "web"))

# ---------------- 脱敏与归一化 ----------------
_RE_SECRET_BEARER = _re.compile(r"(?i)(?<![A-Za-z0-9_])Bearer\s+[A-Za-z0-9._~+/=-]+")
_RE_SECRET_SK = _re.compile(r"(?<![A-Za-z0-9_])sk-[A-Za-z0-9_-]{3,}")
_RE_SECRET_AKIA = _re.compile(r"(?<![A-Za-z0-9_])AKIA[0-9A-Z]{16}")
# ★493.394 P2-1：URL 含 ?query / #fragment / & = % @ + 等合法字符整体脱敏；
#   不吞中文标点/空白/引号/括号，尾部 ASCII 标点由 _mask_urls 回调保留。
_RE_URL = _re.compile(r"(?i)(?:https?://|www\.)[^\s<>\"'()\[\]{}，。；、？！（）【】《》「」『』“”‘’]+")
_RE_PLACEHOLDER = _re.compile(r"(<(?:user_name|url|email|ip|path|phone|secret)>)")
_RE_URL_TRAIL = ".,;:!?)]}"
_RE_URL_PUNCT = set(".,;:!?)]}")
_RE_EMAIL = _re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_RE_IPV4 = _re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
_RE_WIN_PATH = _re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:\\[^\s，。；,;]+")
_RE_POSIX_PATH = _re.compile(
    r"(?<![A-Za-z0-9_:<])/(?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_.-]*")
_RE_PHONE = _re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_RE_WS = _re.compile(r"\s+")


def _m389_url_repl(match) -> str:
    """URL 整体替换为 <url>；保留尾部 ASCII 标点（.,;:!?)]}）不被吞掉。"""
    _u = match.group(0)
    _trimmed = _u.rstrip(_RE_URL_TRAIL)
    _suffix = _u[len(_trimmed):]
    if not _trimmed:
        return _u
    return "<url>" + _suffix


def _mask_username_outside_placeholders(s: str, user_name: str) -> str:
    """★493.394 P2-2：只替换非占位符片段中的用户名，保护已生成占位符不被二次改写。"""
    if len(user_name) < 2:
        return s
    _parts = _RE_PLACEHOLDER.split(s)
    for _i in range(0, len(_parts), 2):
        if _parts[_i]:
            _parts[_i] = _parts[_i].replace(user_name, "<user_name>")
    return "".join(_parts)


def mask_question(text: str, user_name: str = "") -> str:
    """确定性脱敏：URL(含 query/fragment)→密钥→邮箱/IP/路径/手机号 → 用户名(占位符外)；折叠空白、strip。"""
    _s = "" if text is None else str(text)
    # ★493.394 P2-1：先整体脱敏 URL（含 ?query/#fragment/&=%@+ 等），避免 query 密钥漏出；
    #   密钥随后兜底（含 URL 外/分离 token），短 sk-/Bearer 也覆盖。
    _s = _RE_URL.sub(_m389_url_repl, _s)
    _s = _RE_SECRET_BEARER.sub("<secret>", _s)
    _s = _RE_SECRET_SK.sub("<secret>", _s)
    _s = _RE_SECRET_AKIA.sub("<secret>", _s)
    _s = _RE_EMAIL.sub("<email>", _s)
    _s = _RE_IPV4.sub("<ip>", _s)
    _s = _RE_WIN_PATH.sub("<path>", _s)
    _s = _RE_POSIX_PATH.sub("<path>", _s)
    _s = _RE_PHONE.sub("<phone>", _s)
    _uname = "" if user_name is None else str(user_name)
    # ★493.394 P2-2：用户名在占位符外替换，保护 <user_name>/<path>/<url> 等不被二次污染
    _s = _mask_username_outside_placeholders(_s, _uname)
    _s = _RE_WS.sub(" ", _s).strip()
    return _s


def normalize_question(text: str) -> str:
    """NFKC → 去开头“曈曈”及标点空白 → casefold；去 Unicode 标点/空白（不可逆）。"""
    _s = _ud.normalize("NFKC", "" if text is None else str(text))
    # ★493.394 F7：先去前导空白/全角空白，再从开头去“曈曈”及紧随标点/空白
    _s = _s.lstrip()
    if _s.startswith("曈曈"):
        _s = _s[2:]
        _s = _s.lstrip(" \t\r\n，。！？、,.!?;；:：~～…")
    _s = _s.casefold()
    _out = []
    for _ch in _s:
        if _ch.isspace():
            continue
        if _ud.category(_ch)[0] in ("P", "Z"):
            continue
        _out.append(_ch)
    return "".join(_out)


def _sha256_hex(data: str | bytes) -> str:
    _b = data if isinstance(data, (bytes, bytearray)) else str(data).encode("utf-8")
    return _hl.sha256(_b).hexdigest()


def q_hash_of(text: str) -> str:
    """对脱敏并归一化后的文本做 sha256（不哈希原始敏感串）。"""
    return _sha256_hex(normalize_question(text).encode("utf-8"))


# ---------------- 候选条件与记录构造 ----------------
def _finite_number(v: Any) -> bool:
    return (isinstance(v, (int, float)) and not isinstance(v, bool)
            and _math.isfinite(float(v)))


def is_shadow_candidate(rec: dict) -> bool:
    """候选条件：低置信 / reject_shadow / (llm_used 且 gate!=ok)。高置信未调 LLM 不入选。"""
    if not isinstance(rec, dict):
        return False
    _conf = rec.get("intent_confidence")
    if (isinstance(_conf, (int, float)) and not isinstance(_conf, bool)
            and _math.isfinite(float(_conf)) and float(_conf) < CANDIDATE_CONF_LT):
        return True
    if rec.get("reject_shadow") is True:
        return True
    if (rec.get("llm_used") is True
            and str(rec.get("llm_gate_reason") or "") != "ok"):
        return True
    return False


def _dedup_reasons(val: Any) -> list[str]:
    _out: list[str] = []
    if isinstance(val, (list, tuple)):
        for _x in val:
            _s = str(_x)
            if _s not in _out:
                _out.append(_s)
            if len(_out) >= 4:
                break
    return _out


def build_shadow_record(rec: dict, *, source: str = "dialogue",
                        turn_index: int | None = None) -> dict | None:
    """把 493.391 完整 trace 记录转为脱敏影子记录；缺/错必填字段返回 None。"""
    if not isinstance(rec, dict):
        return None
    if source not in _VALID_SOURCES:
        raise ValueError(f"invalid source: {source!r}")
    # ---- 必填字段与类型校验（不补假值）----
    _uq = rec.get("user_question")
    _cid = rec.get("correlation_id")
    _ts = rec.get("ts")
    if not isinstance(_uq, str) or not _uq.strip():
        return None
    if not isinstance(_cid, str) or not _cid.strip():
        return None
    if not _finite_number(_ts):
        return None
    for _k in ("semantic_mapping_version", "qica_intent_raw", "qica_intent_mapped",
               "llm_gate_reason"):
        _v = rec.get(_k)
        if not isinstance(_v, str):
            return None
        if _k != "qica_intent_raw" and not _v.strip():
            return None
    for _k in ("mapping_fallback", "reject_shadow", "llm_used"):
        if not isinstance(rec.get(_k), bool):
            return None
    if not isinstance(rec.get("reject_reasons"), list):
        return None
    if not isinstance(rec.get("llm_shadow_intent"), str):
        return None
    if not isinstance(rec.get("self_index_path"), str):
        return None
    _uname = rec.get("user_name")
    _q_masked = mask_question(_uq, _uname if isinstance(_uname, str) else "")
    _q_hash = _sha256_hex(normalize_question(_q_masked).encode("utf-8"))
    _cid_hash = _sha256_hex(str(_cid).encode("utf-8"))
    # ★493.394 F8：ts 在 id 公式统一 float 规范表示（100 与 100.0 同 id）
    _ts_canon = float(_ts)
    _record_id = "r_" + _sha256_hex(f"{_cid_hash}|{_ts_canon}|{_q_hash}".encode("utf-8"))[:16]
    _out: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "shadow_mode": SHADOW_MODE,
        "record_id": _record_id,
        "cid_hash": _cid_hash,
        "q_hash": _q_hash,
        "q_masked": _q_masked,
        "ts": float(_ts),
        "source": source,
        "semantic_mapping_version": str(rec["semantic_mapping_version"]),
        "qica_intent_raw": str(rec["qica_intent_raw"]),
        "qica_intent_mapped": str(rec["qica_intent_mapped"]),
        "mapping_fallback": rec["mapping_fallback"],
        "reject_shadow": rec["reject_shadow"],
        "reject_reasons": _dedup_reasons(rec.get("reject_reasons")),
        "llm_used": rec["llm_used"],
        "llm_gate_reason": str(rec["llm_gate_reason"]),
        "llm_shadow_intent": str(rec["llm_shadow_intent"]),
        "self_index_path": str(rec["self_index_path"]),
    }
    # 可选字段：仅真实来源才写，缺则省略，不填假 0/假 False
    _conf = rec.get("intent_confidence")
    if _finite_number(_conf) and 0.0 <= float(_conf) <= 1.0:
        _out["qica_confidence"] = float(_conf)
    _ctx = rec.get("context_summary")
    if isinstance(_ctx, str) and _ctx.strip():
        _out["context_hash"] = _sha256_hex(_ctx.encode("utf-8"))
    _ti = turn_index if turn_index is not None else rec.get("turn_index")
    if isinstance(_ti, int) and not isinstance(_ti, bool):
        _out["turn_index"] = _ti
    return _out


# ---------------- 路径护栏 ----------------
def _repo_root() -> _Path:
    return _Path(__file__).resolve().parents[2]


def _forbidden_roots() -> list[str]:
    _root = _os.path.normcase(str(_repo_root().resolve()))
    _out = []
    for _sub in ("data", "logs"):
        _p = _os.path.normcase(str((_repo_root() / _sub).resolve()))
        _out.append(_p)
    return _out


def _check_safe(path: Any, *, kind: str) -> str:
    try:
        _p = _Path(path).expanduser().resolve()
    except Exception as _e:
        raise ValueError(f"invalid {kind} path: {_e}") from _e
    _norm = _os.path.normcase(str(_p))
    for _forb in _forbidden_roots():
        try:
            if _os.path.commonpath([_norm, _forb]) == _forb:
                raise ValueError(f"unsafe {kind} path under repository data/logs: {_p}")
        except ValueError as _cp_e:
            if "unsafe" in str(_cp_e):
                raise
            if _norm == _forb or _norm.startswith(_forb + _os.sep):
                raise ValueError(f"unsafe {kind} path under repository data/logs: {_p}") from _cp_e
    return str(_p)


def assert_safe_input_path(path) -> str:
    """拒绝仓库 data/、logs/（含 .. / symlink 解析后命中的目标）；返回规范化路径。"""
    return _check_safe(path, kind="input")


def assert_safe_output_dir(path) -> str:
    """拒绝把输出写到仓库 data/、logs/；不创建目录（创建留给调用方护栏通过后）。"""
    return _check_safe(path, kind="output")


# ---------------- 模型无关影子适配器（不联网） ----------------
class LLMShadowAdapter:
    """模型无关影子适配器接口；本批不实现任何网络/HTTP 调用。

    真实 API 适配器与灰度开关后续另批授权；默认 enabled=False。
    daily_budget 默认 500 为**假设常量（未实测）**，本批无任何真实外呼。
    """

    def __init__(self, backend: Callable[[str, list[str]], dict] | None = None, *,
                 enabled: bool | None = None, timeout_s: float = DEFAULT_TIMEOUT_S,
                 daily_budget: int = DAILY_CALL_BUDGET_DEFAULT,
                 cache_size: int = 256, now_fn: Callable[[], float] = _time.time):
        self._backend = backend
        self.enabled = bool(ENABLED_BY_DEFAULT if enabled is None else enabled)
        self.timeout_s = float(timeout_s)
        self.daily_budget = int(daily_budget)
        self.cache_size = max(0, int(cache_size))
        self._now_fn = now_fn if callable(now_fn) else _time.time
        self._cache: dict[tuple[str, tuple[str, ...]], dict] = {}
        self._budget_day = ""
        self._budget_used = 0

    def _now(self) -> float:
        try:
            _v = float(self._now_fn())
            return _v if _math.isfinite(_v) else _time.time()
        except Exception as _e_now:
            _LOG.debug("shadow adapter now_fn fallback: %s", type(_e_now).__name__)
            return _time.time()

    @staticmethod
    def _result(*, intent: str = "", confidence: float | None = None,
                provider: str = "", model: str = "", tokens: int | None = None,
                elapsed_ms: float = 0.0, call_ts: float = 0.0,
                cache_hit: bool = False, call_failed: bool = True,
                failure_reason: str = "") -> dict:
        return {
            "intent": intent, "confidence": confidence, "provider": provider,
            "model": model, "tokens": tokens, "elapsed_ms": float(elapsed_ms),
            "call_ts": float(call_ts), "cache_hit": bool(cache_hit),
            "call_failed": bool(call_failed), "failure_reason": str(failure_reason or ""),
        }

    @staticmethod
    def _valid_enum(intent_enum: Any) -> tuple[str, ...] | None:
        """★493.394 F5：只接受非空 str 序列；拒绝 str/bytes/非 str/空串元素，不做 str() 强转。"""
        if isinstance(intent_enum, (str, bytes)):
            return None
        try:
            _lst = tuple(intent_enum)
        except Exception as _e_enum:
            _LOG.debug("shadow adapter invalid enum: %s", type(_e_enum).__name__)
            return None
        if not _lst or any(not isinstance(x, str) or not x.strip() for x in _lst):
            return None
        return _lst

    @staticmethod
    def _valid_intent_conf(intent: Any, confidence: Any, enum: tuple[str, ...]) -> bool:
        if not isinstance(intent, str) or intent not in enum:
            return False
        return _finite_number(confidence) and 0.0 <= float(confidence) <= 1.0

    def _check_budget(self, now_ts: float) -> tuple[bool, str]:
        try:
            _day = _time.strftime("%Y-%m-%d", _time.localtime(now_ts))
        except Exception as _e_day:
            _LOG.debug("shadow adapter day format fallback: %s", type(_e_day).__name__)
            _day = ""
        if _day != self._budget_day:
            self._budget_day = _day
            self._budget_used = 0
        if self.daily_budget <= 0 or self._budget_used >= self.daily_budget:
            return False, "budget_exhausted"
        self._budget_used += 1
        return True, ""

    def call_semantic_shadow(self, text: str, intent_enum: list[str],
                             existing_llm_result: dict | None = None) -> dict:
        """统一影子调用入口：预算/缓存/失败降级；失败不伪造意图、不写缓存。"""
        _now_ts = self._now()
        if not self.enabled:
            return self._result(call_ts=_now_ts, failure_reason="disabled")
        _enum = self._valid_enum(intent_enum)
        if _enum is None or not isinstance(text, str):
            return self._result(call_ts=_now_ts, failure_reason="invalid_request")
        # 已有 LLM 结果：合法则规范化复用，非法不伪造
        if existing_llm_result is not None:
            if not isinstance(existing_llm_result, dict):
                return self._result(call_ts=_now_ts, failure_reason="invalid_request")
            _ei = existing_llm_result.get("intent")
            _ec = existing_llm_result.get("confidence")
            if not self._valid_intent_conf(_ei, _ec, _enum):
                return self._result(call_ts=_now_ts, failure_reason="invalid_request")
            _prov = existing_llm_result.get("provider")
            _mod = existing_llm_result.get("model")
            _tok = existing_llm_result.get("tokens")
            if not isinstance(_tok, int) or isinstance(_tok, bool) or _tok < 0:
                _tok = None
            return self._result(intent=str(_ei), confidence=float(_ec),
                                provider=_prov if isinstance(_prov, str) else "",
                                model=_mod if isinstance(_mod, str) else "",
                                tokens=_tok, elapsed_ms=0.0, call_ts=_now_ts,
                                cache_hit=False, call_failed=False, failure_reason="")
        if self._backend is None:
            return self._result(call_ts=_now_ts, failure_reason="no_backend")
        if not callable(self._backend):
            return self._result(call_ts=_now_ts, failure_reason="no_backend")
        _key = (text, _enum)
        if self.cache_size > 0 and _key in self._cache:
            _cached = dict(self._cache[_key])
            _cached["cache_hit"] = True
            _cached["elapsed_ms"] = 0.0
            _cached["call_ts"] = _now_ts
            return _cached
        _ok_b, _why_b = self._check_budget(_now_ts)
        if not _ok_b:
            return self._result(call_ts=_now_ts, failure_reason=_why_b)
        _t0 = _time.perf_counter()
        try:
            _resp = self._backend(text, list(_enum))
        except TimeoutError as _e_to:
            _LOG.debug("shadow adapter backend timeout: %s", _e_to)
            _el = (_time.perf_counter() - _t0) * 1000.0
            return self._result(elapsed_ms=_el, call_ts=_now_ts,
                                failure_reason="timeout")
        except Exception as _e_be:
            _LOG.debug("shadow adapter backend error: %s: %s", type(_e_be).__name__, _e_be)
            _el = (_time.perf_counter() - _t0) * 1000.0
            return self._result(elapsed_ms=_el, call_ts=_now_ts,
                                failure_reason="backend_error")
        _el = (_time.perf_counter() - _t0) * 1000.0
        if not isinstance(_resp, dict):
            return self._result(elapsed_ms=_el, call_ts=_now_ts,
                                failure_reason="invalid_response")
        _ri = _resp.get("intent")
        _rc = _resp.get("confidence")
        if not self._valid_intent_conf(_ri, _rc, _enum):
            return self._result(elapsed_ms=_el, call_ts=_now_ts,
                                failure_reason="invalid_response")
        _prov = _resp.get("provider")
        _mod = _resp.get("model")
        _tok = _resp.get("tokens")
        if not isinstance(_tok, int) or isinstance(_tok, bool) or _tok < 0:
            _tok = None
        _res = self._result(intent=str(_ri), confidence=float(_rc),
                            provider=_prov if isinstance(_prov, str) else "",
                            model=_mod if isinstance(_mod, str) else "",
                            tokens=_tok, elapsed_ms=_el, call_ts=_now_ts,
                            cache_hit=False, call_failed=False, failure_reason="")
        if self.cache_size > 0:
            if len(self._cache) >= self.cache_size:
                # 简单 FIFO 淘汰（dict 插入顺序）
                try:
                    self._cache.pop(next(iter(self._cache)))
                except Exception as _e_ev:
                    _LOG.debug("shadow adapter cache evict fail: %s", type(_e_ev).__name__)
            self._cache[_key] = dict(_res)
        return _res


# ---------------- 路径/IO 辅助 ----------------
def _all_intents_lazy() -> list[str]:
    """懒导入 26 意图枚举（只读常量，不触碰生产启动链）。"""
    from nucleus.qica.IntentChannels import ALL_INTENTS
    return list(ALL_INTENTS)


def _atomic_write_text(path: _Path, text: str) -> bytes:
    _bytes = text.encode("utf-8")
    _tmp = path.with_name(f".{path.name}.tmp_{_os.getpid()}")
    with open(_tmp, "w", encoding="utf-8", newline="\n") as _f:
        _f.write(text)
    _os.replace(_tmp, path)
    return _bytes


# ---------------- B1 离线回放 ----------------
def run_offline_replay(input_path, out_dir, *, adapter: LLMShadowAdapter | None = None,
                       now: float | None = None, source: str = "dialogue",
                       max_records: int | None = None) -> dict:
    """B1 离线回放：读输入副本 JSONL → 脱敏/候选/去重 → 影子调用 → JSONL+manifest。"""
    if source not in _VALID_SOURCES:
        raise ValueError(f"invalid source: {source!r}")
    if max_records is not None:
        if isinstance(max_records, bool) or not isinstance(max_records, int) or max_records <= 0:
            raise ValueError("max_records must be positive int or None")
    _in = _Path(assert_safe_input_path(input_path))
    _out_dir = _Path(assert_safe_output_dir(out_dir))
    if not _in.is_file():
        raise ValueError(f"input file not found: {_in}")
    _raw = _in.read_bytes()
    _input_sha = _hl.sha256(_raw).hexdigest()
    try:
        _text = _raw.decode("utf-8")
    except UnicodeDecodeError as _e:
        raise ValueError(f"input is not valid UTF-8: {_e}") from _e
    _lines = _text.splitlines()
    _now_ts = float(now if now is not None else _time.time())
    if not _math.isfinite(_now_ts):
        raise ValueError("now must be finite number")
    _enum = _all_intents_lazy()
    _skip_non = 0
    _skip_malformed = 0
    _skip_missing = 0
    _skip_dup = 0
    _candidate_lines = 0
    _reused = 0
    _adapter_called = 0
    _adapter_ok = 0
    _adapter_cache_hit = 0
    _adapter_failed = 0
    _seen_q: set[str] = set()
    _out_rows: list[dict] = []
    for _line in _lines:
        if not _line.strip():
            continue  # 空行忽略（不计 malformed）
        try:
            _rec = _json.loads(_line)
        except Exception as _e_json:
            _LOG.debug("shadow replay malformed line: %s", type(_e_json).__name__)
            _skip_malformed += 1
            continue
        if not isinstance(_rec, dict):
            _skip_malformed += 1
            continue
        if not is_shadow_candidate(_rec):
            _skip_non += 1
            continue
        _candidate_lines += 1
        _shadow = build_shadow_record(_rec, source=source)
        if _shadow is None:
            _skip_missing += 1
            continue
        _qh = _shadow["q_hash"]
        if _qh in _seen_q:
            _skip_dup += 1
            continue
        if max_records is not None and len(_out_rows) >= max_records:
            break
        _seen_q.add(_qh)
        _row = dict(_shadow)
        _existing_intent = str(_rec.get("llm_shadow_intent") or "")
        if _rec.get("llm_used") is True and _existing_intent.strip():
            _row["llm_shadow_intent"] = _existing_intent
            _row["llm_shadow_status"] = "reused_existing"
            _row["llm_shadow_failure"] = ""
            _reused += 1
        elif adapter is None:
            _row["llm_shadow_intent"] = ""
            _row["llm_shadow_status"] = "call_failed"
            _row["llm_shadow_failure"] = "disabled"
        else:
            _adapter_called += 1
            try:
                _res = adapter.call_semantic_shadow(_shadow["q_masked"], list(_enum))
            except Exception as _ae:
                _LOG.debug("shadow replay adapter exception: %s: %s", type(_ae).__name__, _ae)
                _res = {"call_failed": True, "failure_reason": "backend_error"}
            # ★493.394 F3：严格校验 adapter 返回契约（dict + bool call_failed；成功时 intent 非空且在 26 枚举、confidence 0..1 有限）；畸形按 invalid_response 失败，不计 ok
            _cf_ok = False
            if isinstance(_res, dict) and isinstance(_res.get("call_failed"), bool):
                if _res.get("call_failed") is True:
                    _res = {"call_failed": True,
                            "failure_reason": str(_res.get("failure_reason") or "invalid_response")}
                    _cf_ok = True
                else:
                    _intent_val = _res.get("intent")
                    _conf_val = _res.get("confidence")
                    if (isinstance(_intent_val, str) and _intent_val.strip()
                            and _intent_val in _enum
                            and _finite_number(_conf_val)
                            and 0.0 <= float(_conf_val) <= 1.0):
                        _cf_ok = True
                    else:
                        _res = {"call_failed": True,
                                "failure_reason": "invalid_response"}
                        _cf_ok = True
            if not _cf_ok:
                _res = {"call_failed": True, "failure_reason": "invalid_response"}
            if _res.get("call_failed"):
                _adapter_failed += 1
                _row["llm_shadow_intent"] = ""
                _row["llm_shadow_status"] = "call_failed"
                _row["llm_shadow_failure"] = str(_res.get("failure_reason") or "invalid_response")
            else:
                _adapter_ok += 1
                _row["llm_shadow_intent"] = str(_res.get("intent") or "")
                if _res.get("cache_hit"):
                    _row["llm_shadow_status"] = "cache_hit"
                    _adapter_cache_hit += 1
                else:
                    _row["llm_shadow_status"] = "ok"
                _row["llm_shadow_failure"] = ""
                # ★493.394 F4：成功可选字段仅真实非空值写回，缺/空串省略不填假值
                if _res.get("confidence") is not None:
                    _row["llm_shadow_confidence"] = _res.get("confidence")
                if isinstance(_res.get("provider"), str) and _res.get("provider").strip():
                    _row["llm_shadow_provider"] = _res.get("provider")
                if isinstance(_res.get("model"), str) and _res.get("model").strip():
                    _row["llm_shadow_model"] = _res.get("model")
                _tok_val = _res.get("tokens")
                if isinstance(_tok_val, int) and not isinstance(_tok_val, bool) and _tok_val >= 0:
                    _row["llm_tokens"] = _tok_val
                if _finite_number(_res.get("elapsed_ms")):
                    _row["llm_latency_ms"] = _res.get("elapsed_ms")
                if _finite_number(_res.get("call_ts")):
                    _row["llm_shadow_call_ts"] = _res.get("call_ts")
        _out_rows.append(_row)
    # 输出目录创建只能在护栏通过后
    _out_dir.mkdir(parents=True, exist_ok=True)
    _date = _time.strftime("%Y%m%d", _time.localtime(_now_ts))
    _out_name = f"shadow_records_{_date}.jsonl"
    _manifest_name = f"shadow_manifest_{_date}.json"
    _out_text = "".join(_json.dumps(_r, ensure_ascii=False) + "\n" for _r in _out_rows)
    _out_bytes = _atomic_write_text(_out_dir / _out_name, _out_text)
    _adapter_enabled = bool(getattr(adapter, "enabled", adapter is not None)) if adapter is not None else False
    _manifest = {
        "schema_version": SCHEMA_VERSION,
        "shadow_mode": SHADOW_MODE,
        "generated_at": _dt.datetime.fromtimestamp(_now_ts).isoformat(timespec="seconds"),
        "input_name": _in.name,
        "input_sha256": _input_sha,
        "input_lines": len(_lines),
        "candidate_lines": _candidate_lines,
        "emitted": len(_out_rows),
        "skipped_non_candidate": _skip_non,
        "skipped_malformed": _skip_malformed,
        "skipped_missing_fields": _skip_missing,
        "skipped_duplicate_q": _skip_dup,
        "reused_existing": _reused,
        "adapter_called": _adapter_called,
        "adapter_ok": _adapter_ok,
        "adapter_cache_hit": _adapter_cache_hit,
        "adapter_failed": _adapter_failed,
        "adapter_enabled": bool(_adapter_enabled),
        "network_enabled": False,
        "output_file": _out_name,
        "output_sha256": _hl.sha256(_out_bytes).hexdigest(),
        "output_bytes": len(_out_bytes),
    }
    _manifest_text = _json.dumps(_manifest, ensure_ascii=False, indent=1) + "\n"
    _atomic_write_text(_out_dir / _manifest_name, _manifest_text)
    return _manifest
