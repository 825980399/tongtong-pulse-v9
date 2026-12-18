# -*- coding: utf-8 -*-
"""★493.385 刀2/刀3：最终 REPLY canonical 历史 + cid→问题登记 + 终答质量判定（单一真源，线程安全）。"""
from __future__ import annotations

import threading
import time

from nucleus._silent_except import silent_exc

_LOCK = threading.RLock()
_MAX_REPLIES = 300
_REPLIES: list[dict] = []
_QUESTIONS: dict[str, dict] = {}

_LOW_PHRASES = (
    "没有可靠知识", "没有可靠的知识", "没能拿到结果", "我走神了",
    "这个问题我还需要再想想", "暂时给不出确定的答案", "远程模型暂时不可用",
    "系统当前请求较多", "这次回答等待超时了", "请稍后再试",
    "未能获取", "没有找到相关", "无法回答这个问题",
)
_BAD_MARKERS = (
    "[综合]", "[身份]", "[知识]", "我叫任宥曈", "我的使命是", "擅长unknown",
    "我刚刚经历了一次重启", "继续刚才的话题——", "我一直在你身边。",
)


def register_question(correlation_id: str, question: str, user_name: str = "") -> None:
    _cid = str(correlation_id or "").strip()
    if not _cid:
        return
    with _LOCK:
        _QUESTIONS[_cid] = {"question": str(question or ""),
                            "user_name": str(user_name or ""), "ts": time.time()}
        if len(_QUESTIONS) > 500:
            _old = sorted(_QUESTIONS.items(), key=lambda kv: kv[1].get("ts", 0))
            for _k, _v in _old[:len(_QUESTIONS) - 500]:
                _QUESTIONS.pop(_k, None)


def get_question(correlation_id: str) -> str:
    _cid = str(correlation_id or "").strip()
    if not _cid:
        return ""
    with _LOCK:
        return str((_QUESTIONS.get(_cid) or {}).get("question") or "")


def evaluate_reply_quality(question: str, answer: str, method: str = "") -> bool:
    """返回 True=低质量（错答/模板/答非所问/interim/低相关），False=可作成功经验。"""
    _a = str(answer or "")
    _q = str(question or "")
    if not _a.strip():
        return True
    if any(_m in _a for _m in _BAD_MARKERS):
        return True
    if any(_p in _a for _p in _LOW_PHRASES):
        return True
    if "我是曈曈" in _a and ("女儿" in _a or "你想和我聊什么" in _a):
        return True
    if _q:
        try:
            from nucleus.observation.pool_gate import local_relevance as _lr
            _rel = _lr(_q, _a)
            if _rel is not None and float(_rel) < 0.10:
                return True
        except Exception as _e_rel385:
            silent_exc(_e_rel385, "reply_history.evaluate_reply_quality.local_rel", level="debug")
        # 明显错位：问"查看自己不足/优化自己"答"眼睛 在代码路径"等
        if "眼睛" in _a and any(k in _q for k in ("查看自己", "自己不足", "优化自己", "了解自己")):
            return True
    return False


def record_final_reply(correlation_id: str, user_name: str, question: str, text: str,
                       source: str = "", method: str = "", low_quality: bool = False,
                       confidence: float | None = None) -> bool:
    _t = str(text or "")
    if not _t.strip():
        return False
    _src = str(source or "")
    if _src.startswith("initiative_"):
        return False
    _cid = str(correlation_id or "")
    _q = str(question or "") or (get_question(_cid) if _cid else "")
    _entry = {
        "correlation_id": _cid, "user_name": str(user_name or ""),
        "question": _q, "text": _t, "content": _t,
        "source": _src, "method": str(method or _src or "knowledge"),
        "low_quality": bool(low_quality),
        "confidence": (None if confidence is None else float(confidence)),
        "ts": time.time(),
    }
    with _LOCK:
        _REPLIES.append(_entry)
        if len(_REPLIES) > _MAX_REPLIES:
            del _REPLIES[:len(_REPLIES) - _MAX_REPLIES]
    return True


def get_last_final_reply(user_name: str | None = None) -> dict | None:
    with _LOCK:
        if not _REPLIES:
            return None
        if user_name:
            for _e in reversed(_REPLIES):
                if str(_e.get("user_name") or "") == str(user_name):
                    return dict(_e)
            return None  # ★493.386 刀3：指定 user 无匹配必须 None，不落他人最末答
        return dict(_REPLIES[-1])


def get_final_reply(correlation_id: str) -> dict | None:
    _cid = str(correlation_id or "")
    if not _cid:
        return None
    with _LOCK:
        for _e in reversed(_REPLIES):
            if str(_e.get("correlation_id") or "") == _cid:
                return dict(_e)
    return None


def clear_for_tests() -> None:
    with _LOCK:
        _REPLIES.clear()
        _QUESTIONS.clear()
