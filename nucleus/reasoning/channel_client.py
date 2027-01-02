# -*- coding: utf-8 -*-
"""channel_client.py —— 子代理侧渠道「单次调用」客户端（275批刀2 · 甲′路线）

★为什么存在
  执行侧宿主（代码沙箱）早已在跑，runner 也早把 model/channel/source 写进了 input，
  缺的只是 worker 伸手接过来这一步。本模块就是那只"手"。

★设计红线（与烛微274前置 / 275任务书一致）
  1. **肺不动**：不修改 PulseLung 的任何调用路径（规避 270 Q1 那类核心链路改动）。
  2. **同源不复制**：绝不重写一套渠道逻辑。路由所需的每个关键件都复用主进程既有组件：
       · 渠道池       → ``config.get_active_channels()``（与主进程同一函数、同一 priority 语义）
       · SSRF 守卫    → ``nucleus.ssrf_guard.is_safe_http_url``（fail-closed，与肺一致）
       · 适配器       → ``nucleus.llm.adapter_registry.get_adapter_registry()``（同一注册表）
       · 全局密钥兜底 → ``config.REMOTE_API_CONFIG.api_key``（与肺 :1014-1021 同款兜底）
       · 健康度       → ``nucleus.llm.channel_health``（同源上报，不另立门户）
  3. **只做单次**：本模块不实现轮询/重试/熔断。多渠道路由与失败切换仍属主进程职责；
     子代理侧的成本与失败控制由 runner 的三熔断（275批刀5）承担，职责不重叠。

★零行为变化：新增文件；worker 仅在 ``op="llm"`` 时调用，其余 op（丁步确定性任务）路径完全不变。
"""
from __future__ import annotations

import io
import json
import logging
import os
import time
import urllib.error
import urllib.request

from nucleus._silent_except import silent_exc

_L = logging.getLogger("channel_client")

_ENV_KEY = "SUBAGENT_API_KEY"  # 刀3：密钥走进程环境变量，不落盘


def _cfg():
    import config as _c
    return _c


def resolve_api_key(channel: dict | None) -> str:
    """按优先级取密钥：环境变量 > channel 自带 > 全局 REMOTE_API_CONFIG 兜底。

    刀3（安全级）：input_file 里**不写** api_key，密钥经子进程环境变量传递，
    worker 再由此函数取回，凭证全程不落盘。
    """
    _env = os.environ.get(_ENV_KEY, "")
    if _env:
        return _env
    if isinstance(channel, dict) and channel.get("api_key"):
        return str(channel["api_key"])
    try:
        return str((_cfg().REMOTE_API_CONFIG or {}).get("api_key", "") or "")
    except Exception as exc:
        silent_exc(exc, where="channel_client::call_channel", level="debug")
        _L.debug("[channel_client] 全局密钥兜底失败: %s", type(exc).__name__)
        return ""


def pick_channel(channel: dict | None = None, model: str | None = None,
                 cfg=None) -> dict | None:
    """选一个渠道：显式传入 > 按 model 匹配 > 渠道池首个可用（同源 priority 升序）。"""
    if isinstance(channel, dict) and channel.get("api_url"):
        return dict(channel)
    cfg = cfg or _cfg()
    try:
        _pool = cfg.get_active_channels()
    except Exception as exc:
        silent_exc(exc, where="channel_client::call_channel", level="debug")
        _L.warning("[channel_client] 取渠道池失败: %s: %s", type(exc).__name__, exc)
        return None
    if not _pool:
        return None
    if model:
        for _ch in _pool:
            if _ch.get("model") == model:
                return _ch
    return _pool[0]


class _M49492Resp:
    """★493.492：严格 POST 响应包装（只读 bytes，兼容旧 read() 口径）。"""

    def __init__(self, data: bytes) -> None:
        self._data = bytes(data or b"")

    def read(self, n: int | None = None) -> bytes:
        if n is None or n < 0:
            return self._data
        return self._data[:n]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _m49492_strict_post(req, timeout: float | None = None):
    """★493.492 P1-03：渠道 POST 严格出口（requests + allow_redirects=False）。

    默认拒绝任何 3xx 重定向：allow_redirects=False，收到 3xx 直接转成
    `urllib.error.HTTPError(code=3xx)` 失败返回，**不发起第二跳**，
    `Authorization` 仅随首个同源请求发送、绝不跨主机泄漏。
    >=400 同样转 HTTPError（保留响应体供结构化错误分支读取）；2xx 返回
    可 `read()` 的字节包装；响应与会话均关闭。
    """
    import requests
    _url = str(getattr(req, "full_url", "") or "")
    _data = getattr(req, "data", None) or b""
    _headers = dict(getattr(req, "headers", {}) or {})
    _get_method = getattr(req, "get_method", None)
    _method = str(_get_method() if callable(_get_method) else "POST") or "POST"
    _to = float(timeout) if timeout else 60.0
    with requests.Session() as _session:
        _resp = _session.request(
            _method, _url, data=_data, headers=_headers,
            timeout=_to, allow_redirects=False)
        try:
            _code = int(getattr(_resp, "status_code", 0) or 0)
            _raw = getattr(_resp, "content", b"") or b""
            if isinstance(_raw, str):
                _raw = _raw.encode("utf-8")
            _raw = bytes(_raw)
            _hdrs = getattr(_resp, "headers", None)
            if 300 <= _code < 400:
                raise urllib.error.HTTPError(
                    _url, _code, "redirect_denied", _hdrs, io.BytesIO(b""))
            if _code >= 400:
                raise urllib.error.HTTPError(
                    _url, _code,
                    str(getattr(_resp, "reason", "") or "HTTP error"),
                    _hdrs, io.BytesIO(_raw))
            return _M49492Resp(_raw)
        finally:
            try:
                _resp.close()
            except Exception as _e_close:
                silent_exc(_e_close,
                           where="nucleus.reasoning.channel_client::_m49492_strict_post.close",
                           level="debug")


def call_channel(channel: dict, prompt: str, *, api_key: str | None = None,
                 timeout: float | None = None, max_tokens: int = 1024,
                 system: str = "", is_probe: bool = False) -> dict:
    """单次渠道调用（发一次 HTTP，不做轮询/重试）。

    ★491-4：`is_probe=True` 表示月度复活探测，此时跳过渠道状态记账与健康
    上报，避免探针失败把刚复活的状态打回 exhausted、或污染成功率。
    默认 False ⇒ 逐字回到改前行为。

    Returns:
        {"ok": bool, "text": str|None, "usage": dict, "channel": str,
         "model": str, "error": str|None}
    """
    _out = {"ok": False, "text": None, "usage": {}, "channel": "",
            "model": "", "error": None}
    if not isinstance(channel, dict):
        _out["error"] = "channel 非 dict"
        return _out

    _name = str(channel.get("name", "?"))
    _url = str(channel.get("api_url", "") or "")
    _model = str(channel.get("model", "") or "")
    _out["channel"], _out["model"] = _name, _model
    if not _url or not _model:
        _out["error"] = "渠道配置不完整（缺 api_url/model）"
        return _out

    _key = api_key if api_key is not None else resolve_api_key(channel)
    if not _key:
        _out["error"] = "无可用密钥（环境变量/channel/全局兜底均为空）"
        return _out

    # SSRF 防护：与主进程同源、fail-closed（守卫自身异常 ⇒ 拒绝，不放行）
    try:
        from nucleus.ssrf_guard import is_safe_http_url
        _allowed, _reason = is_safe_http_url(_url)
    except Exception as exc:
        silent_exc(exc, where="channel_client::call_channel", level="debug")
        _out["error"] = "SSRF守卫异常(拒绝请求): %s" % type(exc).__name__
        _L.warning("[channel_client] %s", _out["error"])
        return _out
    if not _allowed:
        _out["error"] = "被SSRF防护拦截: %s" % _reason
        _L.warning("[channel_client] 渠道 %s %s", _name, _out["error"])
        return _out

    # ★493.478 D3b：请求发起前次数闸（SSRF 校验后；影子默认只观察不拦）
    try:
        from nucleus.evolution.evolution_budget import check_call_gate as _m49478_gate
        _m49478_g = _m49478_gate(model=_model, origin="system_internal")
    except Exception as _m49478_ge:
        silent_exc(_m49478_ge, where="channel_client::call_channel.m49478_gate", level="debug")
        _m49478_g = {"allowed": True}
    if not _m49478_g.get("allowed", True):
        _out["error"] = "call_gate_blocked:%s" % _m49478_g.get("reason", "")
        _L.warning("[493.478][D3b] 调用前次数闸拦截: channel=%s model=%s reason=%s",
                   _name, _model, _m49478_g.get("reason"))
        return _out

    # 适配器：与主进程同一注册表（未知类型回落 openai_compatible）
    try:
        from nucleus.llm.adapter_registry import get_adapter_registry
        _adapter = get_adapter_registry().get(
            channel.get("adapter", "openai_compatible"))
    except Exception as exc:
        silent_exc(exc, where="channel_client::call_channel", level="debug")
        _out["error"] = "适配器不可用: %s" % type(exc).__name__
        _L.warning("[channel_client] %s", _out["error"])
        return _out

    _messages = []
    if system:
        _messages.append({"role": "system", "content": system})
    _messages.append({"role": "user", "content": prompt})

    try:
        _body = _adapter.build_request(_model, _messages, max_tokens=max_tokens)
    except Exception as _se:
        silent_exc(_se, where="channel_client::call_channel", level="debug")
        try:
            _body = _adapter.build_request(_model, _messages)
        except Exception as exc:
            silent_exc(exc, where="channel_client::call_channel", level="debug")
            _out["error"] = "build_request 失败: %s" % type(exc).__name__
            return _out
    except Exception as exc:
        silent_exc(exc, where="channel_client::call_channel", level="debug")
        _out["error"] = "build_request 失败: %s" % type(exc).__name__
        return _out

    # ★493.478 D3a：子代理单次出口接入 call_recorder（唯一记账链 → coverage.calls 全量分母）
    _m49478_t0 = time.time()

    def _m49478_rec(_ok, _err="", _usage=None, _resp_text=""):
        try:
            from nucleus.llm.call_recorder import get_call_recorder as _m49478_get_rec
            _rec = _m49478_get_rec()
            if _rec is None:
                return
            _u = _usage if isinstance(_usage, dict) else {}
            _toks = int(_u.get("total_tokens", 0) or 0)
            _rec.record(
                origin="system_internal", prompt=prompt,
                response=str(_resp_text or ""), prompt_version="channel_client.v1",
                channel=_name, model=_model,
                duration=max(0.0, time.time() - _m49478_t0),
                tokens=_toks, status=("success" if _ok else "failed"),
                error=str(_err or ""), usage=(_u if _u else None))
        except Exception as _e_rec:
            silent_exc(_e_rec, where="channel_client::call_channel.m49478_recorder", level="debug")

    _payload = json.dumps(_body, ensure_ascii=False).encode("utf-8")
    _req = urllib.request.Request(
        _url, data=_payload, method="POST",
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer %s" % _key},
    )
    try:
        # ★第360批 刀0-2：付费出口埋点（append-only，失败静默，绝不阻断主流程）
        _m360_rid = ""
        try:
            from nucleus.llm.paid_api_trace import begin as _m360_begin
            _m360_rid = _m360_begin(_url, _model,
                                    caller="channel_client:" + _name,
                                    payload=_payload)
        except Exception as _m360be:
            silent_exc(_m360be, where="channel_client::call_channel 埋点 begin", level="debug")
        # ★493.85 刀1（活账 #32）：出站白名单前置检查（fail-closed）。
        from nucleus.ssrf_guard import is_safe_http_url as _m49385_safe
        _ok85, _why85 = _m49385_safe(str(_url))
        if not _ok85:
            raise ValueError(f"[SSRF] 拒绝渠道出站请求: {_url} -> {_why85}")
        # ★493.492 P1-03：严格 POST 出口（禁自动跟随重定向；3xx 直接拒绝，不二次请求）
        with _m49492_strict_post(_req, timeout=timeout or 60) as _resp:
            _raw = _resp.read().decode("utf-8", errors="replace")
        _data = json.loads(_raw)
    except urllib.error.HTTPError as exc:
        if _m360_rid:
            try:
                from nucleus.llm.paid_api_trace import finish as _m360_finish
                _m360_finish(_m360_rid, False, error="HTTP %s" % exc.code)
            except Exception as _m360fe:
                silent_exc(_m360fe, where="channel_client::call_channel 埋点 finish", level="debug")
        silent_exc(exc, where="channel_client::call_channel", level="debug")
        # ★491-1：HTTPError 结构化。关开关时整段不执行，_out 仍是原来的 6 个键。
        #   只把响应体前 512B 放进返回字典，绝不写进日志；Authorization 头不参与。
        try:
            import config as _cfg491
            _on491 = bool(getattr(_cfg491, "ENABLE_M491_STRUCTURED_HTTP_ERROR", False))
        except Exception as _e491c:
            silent_exc(_e491c, where="channel_client::call_channel:491cfg", level="debug")
            _on491 = False
        if _on491:
            _code491 = int(getattr(exc, "code", 0) or 0)
            try:
                _head491 = bytes(exc.read(512) or b"").decode(
                    "utf-8", errors="replace")
            except Exception as _e491r:
                silent_exc(_e491r, where="channel_client::call_channel:491body",
                           level="debug")
                _head491 = ""
            _out["status_code"] = _code491
            _out["error_type"] = {
                403: "quota_exhausted",
                429: "rate_limited",
                401: "auth_fail",
                402: "auth_fail",
            }.get(_code491, "http_error")
            _out["body_head"] = _head491
            # ★493.82 刀7（小林 20:59 裁决）：403 免费额度耗尽**不是永久失效**，
            #   渠道级熔断会到「次日 00:00」自动恢复。这里显式给 hint，
            #   避免小林/日志读者误以为渠道挂了。
            if _code491 == 403:
                _out["recover_hint"] = "次日 00:00 自动恢复（免费额度按日重置）"
        _out["error"] = "HTTP %s" % exc.code
        # ★491-3：把 HTTP 错误按状态码记进渠道状态账本（独立开关，纯旁路）。
        #   429 是临时限流，绝不误标额度耗尽；探测请求不记账（491-4）。
        if not is_probe:
            try:
                import config as _cfg491s
                if bool(getattr(_cfg491s, "ENABLE_M491_CHANNEL_STATE_PERSIST", False)):
                    from nucleus.llm.channel_state_store import mark_http_error
                    mark_http_error(_name, int(getattr(exc, "code", 0) or 0),
                                    str(_out.get("error_type") or ""))
            except Exception as _e491s:
                silent_exc(_e491s, where="channel_client::call_channel:491state",
                           level="debug")
            _report_health(_name, False, 0.0, _out)
        _m49478_rec(False, _err=_out.get("error") or "")
        return _out
    except Exception as exc:
        if _m360_rid:
            try:
                from nucleus.llm.paid_api_trace import finish as _m360_finish
                _m360_finish(_m360_rid, False, error="%s" % type(exc).__name__)
            except Exception as _m360fe:
                silent_exc(_m360fe, where="channel_client::call_channel 埋点 finish", level="debug")
        silent_exc(exc, where="channel_client::call_channel", level="debug")
        _out["error"] = "%s: %s" % (type(exc).__name__, exc)
        _report_health(_name, False, 0.0, _out)
        _m49478_rec(False, _err=_out.get("error") or "")
        return _out

    try:
        _text = _adapter.parse_response(_data)
    except Exception as exc:
        silent_exc(exc, where="channel_client::call_channel", level="debug")
        _out["error"] = "parse_response 失败: %s" % type(exc).__name__
        _report_health(_name, False, 0.0, _out)
        _m49478_rec(False, _err=_out.get("error") or "")
        return _out
    try:
        _usage = _adapter.extract_usage(_data) or {}
    except Exception as _se:
        silent_exc(_se, where="channel_client::call_channel", level="debug")
        _usage = {}

    _report_health(_name, bool(_text), 0.0, _out)
    if _m360_rid:
        try:
            from nucleus.llm.paid_api_trace import finish as _m360_finish
            _m360_finish(_m360_rid, bool(_text), _usage)
        except Exception as _m360fe:
            silent_exc(_m360fe, where="channel_client::call_channel 埋点 finish", level="debug")
    if not _text:
        _out["error"] = "响应无有效内容"
        _m49478_rec(False, _err=_out.get("error") or "")
        return _out
    _out.update({"ok": True, "text": _text, "usage": _usage})
    _m49478_rec(True, _usage=_usage, _resp_text=_text)
    return _out


def _report_health(name: str, ok: bool, latency: float,
                   out: dict | None = None) -> None:
    """健康度上报（同源 channel_health；失败不影响主流程）。"""
    try:
        from nucleus.llm.channel_health import get_channel_health
        _detail = ""
        _code = None
        if isinstance(out, dict):
            _c = out.get("status_code")
            _code = int(_c) if isinstance(_c, (int, float)) and _c else None
            _parts = []
            _err = str(out.get("error") or "").strip()
            if _err:
                _parts.append(_err[:100])
            _head = str(out.get("body_head") or "").strip()
            if _head:
                _parts.append(_head[:80])
            _detail = " | ".join(_parts)
        get_channel_health().record(name, ok, latency,
                                    detail=_detail, status_code=_code)
    except Exception as exc:
        silent_exc(exc, where="channel_client::call_channel", level="debug")
        _L.debug("[channel_client] 健康度上报跳过: %s", type(exc).__name__)
