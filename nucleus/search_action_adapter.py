# -*- coding: utf-8 -*-
"""★493.440 A164 WP-3：SearchActionAdapter 搜索动作适配（薄适配器；默认开关关）。

- 只复用既有 KAR `KnowledgeAcquisitionRouter.acquire` 与 Controller 深搜事件链路；
  不新建 HTTP 客户端、不新起浏览器、不引入第三方请求依赖；搜索源只用既有 domestic 队列。
- 只产证据/缺口供 ActionDispatcher 组装 ActionResult（shadow 对账），不接终答。
- 外部证据一律 unverified=True；无证据不能 ok。
"""
from __future__ import annotations

import hashlib
import inspect
import logging
import re
import urllib.parse
from typing import Any

from nucleus._silent_except import silent_exc

_LOG = logging.getLogger("pulse.search_action_adapter")
PROVIDER_ALIAS = "search_action_adapter:deep_search"
MAX_EVIDENCE = 5
MAX_EVIDENCE_ID_LEN = 80
_SEARCH_PREFIX_RE = re.compile(
    r"^(?:曈曈[，,\s]*)?(?:请|帮我|麻烦)?\s*"
    r"(?:搜索一下|搜一下|搜一搜|搜索|查一下|查询|查找)\s*")


def _clip(v: Any, limit: int) -> str:
    return "" if v is None else str(v)[:limit]


def clean_search_query(query: Any) -> str:
    """去掉常见检索前缀，保留搜索主题（≤200 字符）。"""
    _q = str(query or "").strip()
    _q = _SEARCH_PREFIX_RE.sub("", _q).strip()
    return _q[:200]


def build_domestic_search_url(query: Any) -> str:
    """从既有 domestic 搜索模板生成 URL（过滤已下线国际源；无可用模板返回空串）。"""
    _q = _clip(clean_search_query(query) or query, 120).strip()
    if not _q:
        return ""
    try:
        import config as _cfg
        _perm = getattr(_cfg, "CONTROLLER_PERMISSION", None)
    except Exception as _e_cfg:
        silent_exc(_e_cfg, where="search_action_adapter.build_url.cfg", level="debug")
        return ""
    _templates = _perm.get("search_urls_domestic") if isinstance(_perm, dict) else None
    if not isinstance(_templates, (list, tuple)):
        return ""
    _encoded = urllib.parse.quote(_q, safe="")
    for _t in _templates:
        _ts = str(_t or "")
        if "{query}" not in _ts:
            continue
        # 已下线国际源兜底拦截（即使配置被误加回也不接）
        if "duck" in _ts.lower():
            continue
        _url = _ts.replace("{query}", _encoded)
        if _url.startswith(("http://", "https://")):
            return _url[:300]
    return ""


def _call_provider(fn: Any, query: str) -> Any:
    """兼容 fn(query) 与 fn() 两种既有 provider 形态。"""
    try:
        _sig = inspect.signature(fn)
        _takes_arg = any(
            p.kind in (inspect.Parameter.POSITIONAL_ONLY,
                       inspect.Parameter.POSITIONAL_OR_KEYWORD,
                       inspect.Parameter.VAR_POSITIONAL)
            for p in _sig.parameters.values())
    except (TypeError, ValueError) as _e_sig:
        silent_exc(_e_sig, where="search_action_adapter.signature", level="debug")
        _takes_arg = True
    return fn(query) if _takes_arg else fn()


def _call_controller(fn: Any, query: str, emit_fn: Any) -> Any:
    """兼容 controller fn(query[, emit_fn]) 与零参注入形态。"""
    try:
        _sig = inspect.signature(fn)
        _params = _sig.parameters
        _takes_emit = ("emit_fn" in _params
                       or any(p.kind == inspect.Parameter.VAR_KEYWORD
                              for p in _params.values()))
        _takes_arg = any(
            p.kind in (inspect.Parameter.POSITIONAL_ONLY,
                       inspect.Parameter.POSITIONAL_OR_KEYWORD,
                       inspect.Parameter.VAR_POSITIONAL)
            for p in _params.values())
    except (TypeError, ValueError) as _e_sig:
        silent_exc(_e_sig, where="search_action_adapter.controller_signature",
                   level="debug")
        _takes_emit, _takes_arg = False, True
    if _takes_arg and _takes_emit:
        return fn(query, emit_fn=emit_fn)
    if _takes_arg:
        return fn(query)
    if _takes_emit:
        return fn(emit_fn=emit_fn)
    return fn()


def default_kar_acquire(query: str, log_fn: Any = None) -> Any:
    """复用既有 KAR `KnowledgeAcquisitionRouter.acquire`（不新造检索器）。"""
    _q = str(query or "").strip()
    if not _q:
        return None
    from nucleus.knowledge.KnowledgeAcquisitionRouter import (
        get_shared_knowledge_router,
    )
    _router = get_shared_knowledge_router(log_fn=log_fn)
    return _router.acquire(_q, {"intent": "deep_search"})


def default_controller_deep_search(query: str, emit_fn: Any = None,
                                    **kwargs: Any) -> Any:
    """复用既有 Controller 深搜事件（CONTROLLER_OPEN_URL + deep_search=True）。

    - URL 取自既有 domestic 队列（baidu/bing），不新造 HTTP/浏览器；
    - emit_fn 由调用方注入（InnerWorld 侧包装 Event.CONTROLLER_OPEN_URL 发射）；
    - 返回委派标记；无同步证据 → 上层 truthful_gap，不冒充已验证。
    """
    _q = str(query or "").strip()
    if not _q:
        return None
    _url = build_domestic_search_url(_q)
    if not _url:
        return {"status": "no_domestic_url", "delegate": False}
    _payload = {
        "url": _url,
        "reason": f"搜索动作适配(WP-3): {_q[:40]}",
        "search_topic": _q[:80],
        "deep_search": True,
        "search_intent": "action_dispatch",
    }
    _cid = kwargs.get("cid")
    if _cid:
        _payload["search_correlation_id"] = str(_cid)[:80]
    if callable(emit_fn):
        emit_fn(_payload)
        return {"status": "delegated", "channel": "controller",
                "url": _url, "payload": None}
    return None


def _evidence_from_item(provider: str, item: Any, query: str) -> dict | None:
    _id = ""
    _sum = ""
    _src = ""
    if isinstance(item, dict):
        _id = item.get("id") or item.get("node_id") or item.get("url") or ""
        _sum = (item.get("summary") or item.get("title") or item.get("value")
                or item.get("content") or item.get("text") or "")
        _src = item.get("source") or item.get("source_organ") or provider
    elif isinstance(item, str):
        _sum = item
        _src = provider
    else:
        _sum = getattr(item, "summary", "") or getattr(item, "title", "") or ""
        _src = getattr(item, "source", "") or provider
        _id = getattr(item, "url", "") or getattr(item, "id", "") or ""
    _sum = _clip(_sum, 120).strip()
    if not _sum:
        return None
    if not _id:
        _id = "search:" + hashlib.sha1(
            f"{query}|{_sum}".encode("utf-8", errors="replace")).hexdigest()[:12]
    return {"id": _clip(_id, MAX_EVIDENCE_ID_LEN),
            "source": _clip(_src or "external_search", 60),
            "summary": _sum,
            "unverified": True}


def extract_evidence(provider: str, raw: Any, query: str = "") -> list[dict]:
    """把 KAR/Controller 原始返回收敛为外部证据列表（≤5，全部 unverified=True）。"""
    _out: list[dict] = []
    _seen: set[str] = set()

    def _add(item: Any) -> None:
        if len(_out) >= MAX_EVIDENCE:
            return
        _it = _evidence_from_item(provider, item, query)
        if _it is None or _it["id"] in _seen:
            return
        _seen.add(_it["id"])
        _out.append(_it)

    def _walk(value: Any, depth: int = 0) -> None:
        if depth > 2 or len(_out) >= MAX_EVIDENCE or value is None:
            return
        if isinstance(value, (list, tuple)):
            for _x in value:
                _walk(_x, depth + 1)
                if len(_out) >= MAX_EVIDENCE:
                    return
            return
        if isinstance(value, dict):
            for _key in ("evidence", "results", "items", "articles", "docs", "hits"):
                if isinstance(value.get(_key), (list, tuple)):
                    _walk(value[_key], depth + 1)
                    if _out:
                        return
            if "payload" in value:
                _pl = value.get("payload")
                if _pl is not None:
                    _walk(_pl, depth + 1)
                if _out or value.get("delegate_browser"):
                    return
            # 叶子证据字典（含摘要/标题/正文）
            if any(_k in value for _k in ("summary", "title", "value", "content", "text")):
                _add(value)
            elif isinstance(value.get("answer"), str):
                _add(value["answer"])
            return
        if isinstance(value, str):
            _add(value)
            return
        if hasattr(value, "summary") or hasattr(value, "title"):
            _add(value)

    _walk(raw)
    return _out[:MAX_EVIDENCE]


def mark_external_unverified(evidence: Any) -> list[dict]:
    """外部搜索结果统一标记 unverified=True（不得当已验证）。"""
    _out: list[dict] = []
    for _x in evidence if isinstance(evidence, (list, tuple)) else []:
        if not isinstance(_x, dict):
            continue
        _it = dict(_x)
        _it["unverified"] = True
        if not _it.get("id"):
            _it["id"] = f"search:{(len(_out) + 1)}"
        if not _it.get("source"):
            _it["source"] = "external_search"
        if not isinstance(_it.get("summary"), str):
            _it["summary"] = str(_it.get("value") or _it.get("content") or "")[:120]
        _out.append(_it)
        if len(_out) >= MAX_EVIDENCE:
            break
    return _out


def _m49444_degrade_on() -> bool:
    """★493.444 A165 刀3：搜索源熔断降级本地检索总开关（默认 False；关=旧 truthful_gap）。"""
    try:
        import config as _c
        return bool(getattr(_c, "ENABLE_M49444_SEARCH_SOURCE_CIRCUIT", False))
    except Exception as _e:
        silent_exc(_e, where="search_action_adapter.m49444.degrade_cfg", level="debug")
        return False


def _m49444_search_source_hosts() -> set[str]:
    """从既有 domestic 搜索模板解析搜索源 host（只读配置，不联网）。"""
    try:
        import config as _cfg
        _perm = getattr(_cfg, "CONTROLLER_PERMISSION", None)
        _ts = _perm.get("search_urls_domestic") if isinstance(_perm, dict) else None
        _out: set[str] = set()
        for _t in (_ts if isinstance(_ts, (list, tuple)) else []):
            _u = str(_t or "").replace("{query}", "q")
            _h = urllib.parse.urlparse(_u).hostname
            if _h:
                _out.add(_h.lower())
        return _out
    except Exception as _e:
        silent_exc(_e, where="search_action_adapter.m49444.source_hosts", level="debug")
        return set()


def _m49444_external_sources_all_open() -> bool:
    """★493.444：全部已配置 domestic 搜索源 host 均处于熔断 open 时返回 True。"""
    if not _m49444_degrade_on():
        return False
    try:
        from nucleus import ssrf_guard as _sg
        _st = _sg.m49444_search_circuit_stats()
        _open = {str(h).lower() for h in (_st.get("circuit_open_hosts") or [])}
        _hosts = _m49444_search_source_hosts()
        return bool(_hosts) and _hosts.issubset(_open)
    except Exception as _e:
        silent_exc(_e, where="search_action_adapter.m49444.all_open", level="debug")
        return False


class SearchActionAdapter:
    """goal_action=external_search 的薄适配器：KAR → Controller 深搜 → 证据/缺口。"""

    def __init__(self, query: Any, *, context: Any = None):
        _ctx = context if isinstance(context, dict) else {}
        self.context = _ctx
        _q = query if str(query or "").strip() else _ctx.get("question")
        self.query = clean_search_query(_q)

    def _m49444_norm_local(self, raw: Any) -> list[dict]:
        _out: list[dict] = []
        for _i, _x in enumerate(raw if isinstance(raw, (list, tuple)) else []):
            if not isinstance(_x, dict):
                continue
            _sum = str(_x.get("summary") or _x.get("value") or "").strip()[:120]
            if not _sum:
                continue
            _id = _clip(_x.get("id") or f"local:{_i}", MAX_EVIDENCE_ID_LEN)
            _out.append({"id": _id, "source": "local_knowledge_retrieve",
                         "summary": _sum, "unverified": False})
            if len(_out) >= MAX_EVIDENCE:
                break
        return _out

    def _m49444_local_fallback(self) -> list[dict]:
        """★493.444 刀3：外搜不可用兜底，只读复用本地知识检索（不写盘/不联网）。"""
        try:
            from nucleus.action_dispatcher import build_readonly_providers as _brp
            _ctx = dict(self.context)
            _ctx["question"] = self.query
            _prov = _brp(_ctx)
            _fn = _prov.get("local_knowledge_retrieve")
            if callable(_fn):
                _ev = self._m49444_norm_local(_fn())
                if _ev:
                    return _ev
        except Exception as _e1:
            silent_exc(_e1, where="search_action_adapter.m49444.local_adapter",
                       level="debug")
        try:
            _kr = self.context.get("knowledge_retriever")
            if _kr is None and self.context.get("node_pool") is not None:
                from organs.brain.PulseKnowledgeRetriever import (
                    PulseKnowledgeRetriever as _PKR,
                )
                _kr = _PKR(node_pool=self.context.get("node_pool"),
                           knowledge_tree=self.context.get("knowledge_tree"))
            if _kr is not None:
                for _meth in ("retrieve_by_path_fuzzy_match",
                              "retrieve_self_knowledge",
                              "retrieve_organ_alias_knowledge"):
                    _mfn = getattr(_kr, _meth, None)
                    if not callable(_mfn):
                        continue
                    try:
                        _ans = _mfn(self.query)
                    except Exception as _em:
                        silent_exc(_em, where="search_action_adapter.m49444.local_retriever",
                                   level="debug")
                        _ans = None
                    if isinstance(_ans, str) and _ans.strip():
                        _s = _ans.strip()
                        _id = "local:" + hashlib.sha1(
                            _s.encode("utf-8", errors="replace")).hexdigest()[:12]
                        return [{"id": _id, "source": "local_knowledge_retrieve",
                                 "summary": _s[:120], "unverified": False}]
        except Exception as _e2:
            silent_exc(_e2, where="search_action_adapter.m49444.local_retriever_pool",
                       level="debug")
        return []

    def _result(self, status: str, evidence: list[dict], gap: str) -> dict:
        _ev = mark_external_unverified(evidence)
        return {
            "status": status,
            "evidence": _ev,
            "gap": _clip(gap, 120),
            "external_unverified": bool(_ev),
            "provider": PROVIDER_ALIAS,
        }

    def run(self) -> dict:
        _gaps: list[str] = []
        _kar = self.context.get("kar_acquire")
        _ctrl = self.context.get("controller_deep_search")
        _use_default = bool(self.context.get("use_default_search_deps"))
        _m49444_deg = _m49444_degrade_on()
        if _m49444_deg and _m49444_external_sources_all_open():
            _gaps.append("search_sources_circuit_open")
        else:
            if not callable(_kar) and _use_default:
                _kar = default_kar_acquire
            if not callable(_ctrl) and _use_default:
                _ctrl = default_controller_deep_search
            # 1) KAR（既有 KnowledgeAcquisitionRouter.acquire）
            if callable(_kar):
                try:
                    _raw = _call_provider(_kar, self.query)
                except Exception as _e_kar:
                    silent_exc(_e_kar, where="nucleus.search_action_adapter.kar",
                               level="debug")
                    _gaps.append(f"kar_error:{type(_e_kar).__name__}")
                else:
                    _ev = extract_evidence("kar", _raw, self.query)
                    if _ev:
                        return self._result("ok", _ev, "")
                    _gaps.append("kar_no_result")
            else:
                _gaps.append("kar_unavailable")
            # 2) Controller 深搜（既有 CONTROLLER_OPEN_URL + domestic 队列）
            if callable(_ctrl):
                try:
                    _raw2 = _call_controller(_ctrl, self.query,
                                             self.context.get("emit_open_url"))
                except Exception as _e_ctrl:
                    silent_exc(_e_ctrl, where="nucleus.search_action_adapter.controller",
                               level="debug")
                    _gaps.append(f"controller_error:{type(_e_ctrl).__name__}")
                else:
                    _ev2 = extract_evidence("controller", _raw2, self.query)
                    if _ev2:
                        return self._result("ok", _ev2, "")
                    if isinstance(_raw2, dict) and _raw2.get("status") == "delegated":
                        _gaps.append("controller_search_delegated")
                    elif isinstance(_raw2, dict) and _raw2.get("status") == "no_domestic_url":
                        _gaps.append("no_domestic_search_url")
                    else:
                        _gaps.append("controller_no_result")
            else:
                _gaps.append("controller_unavailable")
        if _m49444_deg:
            _local = self._m49444_local_fallback()
            if _local:
                return self._result("ok", _local, "外搜暂不可用，已降级本地检索")
            _gaps = ["外搜暂不可用，已降级本地检索", "local_no_result"] + _gaps
        return self._result("truthful_gap", [], ";".join(_gaps))
