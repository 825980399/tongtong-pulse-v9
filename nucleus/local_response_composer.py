# -*- coding: utf-8 -*-
"""493.458 N4：纯本地通用对话/文本任务最小闭环（确定性，无 IO/无 LLM）。

接口：compose(question, context) -> {"handled", "capability", "answer", "confidence"}
- context 由调用方传入：{"session_id": str, "recent_user_messages": list[str]}
- 模块本身不读生产 data、不联网、不调用模型；仅做有限能力的确定性回应。
"""
from __future__ import annotations

import re
from typing import Any


def _res(handled: bool, capability: str = "", answer: str = "",
         confidence: float = 0.0) -> dict[str, Any]:
    return {
        "handled": bool(handled),
        "capability": str(capability or ""),
        "answer": str(answer or ""),
        "confidence": float(confidence or 0.0),
    }


def _norm(q: str) -> str:
    return re.sub(r"\s+", " ", str(q or "")).strip()


def _after_colon(q: str) -> str:
    for _sep in ("：", ":"):
        if _sep in q:
            return q.split(_sep, 1)[1].strip()
    return ""


_CN_NUM = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
           "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def _to_num(tok: str):
    _t = str(tok or "").strip()
    if _t.isdigit():
        return int(_t)
    if not _t:
        return None
    _total, _cur = 0, 0
    for _ch in _t:
        if _ch in _CN_NUM:
            _cur = _CN_NUM[_ch]
        elif _ch == "十":
            _total += (_cur or 1) * 10
            _cur = 0
        elif _ch == "百":
            _total += (_cur or 1) * 100
            _cur = 0
        else:
            return None
    return _total + _cur


def solve_age_arithmetic(question: str) -> str | None:
    """★493.459 A178：简单年龄差文字题确定性求解（如「妈妈比爸爸小3岁，爸爸今年40岁，妈妈今年多大？」→37）。"""
    _q = _norm(question)
    _rel = re.search(
        r"([\u4e00-\u9fffA-Za-z]{1,6})比([\u4e00-\u9fffA-Za-z]{1,6})"
        r"(小|大|少|多)([0-9]+|[零一二两三四五六七八九十百]+)岁", _q)
    if not _rel:
        return None
    _a, _b, _direction, _delta_tok = _rel.groups()
    _delta = _to_num(_delta_tok)
    if _delta is None:
        return None
    _known: dict[str, int] = {}
    for _nm, _val in re.findall(
            r"([\u4e00-\u9fffA-Za-z]{1,6}?)(?:今年)?(?:是)?"
            r"([0-9]+|[零一二两三四五六七八九十百]+)岁", _q):
        _n = _to_num(_val)
        if _n is not None:
            _known[_nm] = _n
    _ask_m = re.search(
        r"([\u4e00-\u9fffA-Za-z]{1,6}?)(?:今年)?(?:多大|几岁|多少岁)", _q)
    _ask = _ask_m.group(1).strip() if _ask_m else _a
    if _ask == _a and _b in _known:
        _res = _known[_b] - _delta if _direction in ("小", "少") else _known[_b] + _delta
        return f"{_a}今年{_res}岁。"
    if _ask == _b and _a in _known:
        _res = _known[_a] + _delta if _direction in ("小", "少") else _known[_a] - _delta
        return f"{_b}今年{_res}岁。"
    return None


def _handle_session_recall(q: str, context: dict) -> str | None:
    _recall = (
        "我最开始问你的第一句话" in q
        or "我最开始问你的" in q
        or "我最初问你的" in q
        or "我第一句问你的" in q
        or "我最先问你的" in q
        or "我第一句话问你的" in q
        or "我一开始问你的第一句话" in q
    )
    if not _recall and ("第一句话" in q or "第一句" in q) and ("我问" in q or "问你的" in q):
        _recall = True
    if not _recall:
        return None
    _raw = []
    if isinstance(context, dict):
        _raw = (context.get("recent_user_messages")
                or context.get("user_messages")
                or context.get("history") or [])
    _msgs = []
    if isinstance(_raw, (list, tuple)):
        for _x in _raw:
            if isinstance(_x, dict):
                _x = _x.get("question") or _x.get("content") or _x.get("message") or ""
            _s = str(_x or "").strip()
            if _s:
                _msgs.append(_s)
    if _msgs:
        return f"你最开始问我的是：「{_msgs[0][:120]}」。"
    return "当前会话里还没有更早的提问记录，所以我没法回顾第一句话。"


def _handle_notice(q: str, _context: dict) -> str | None:
    if "通知" not in q:
        return None
    if not any(_k in q for _k in ("写", "起草", "拟", "通知：")):
        return None
    _payload = _after_colon(q)
    if not _payload:
        _m = re.search(r"通知\s*(.+)$", q)
        _payload = (_m.group(1).strip() if _m else "")
    if not _payload:
        return None
    _tm = re.search(
        r"(?:(?:今天|明天|后天|本周[一二三四五六日天]?|下周[一二三四五六日天]?)\s*)?"
        r"(?:上午|下午|中午|晚上|早上)?\s*"
        r"(?:\d{1,2}|[一二三四五六七八九十两]+)(?:点|时)(?:\d{1,2}分|半)?",
        _payload)
    _time = _tm.group(0).strip() if _tm else ""
    _place = ""
    _pm = re.search(
        r"在\s*([^，,。；;\s]+?)(?=(?:开会|集合|举行|召开|进行|举办|培训|活动|面试|汇报|讨论|评审|$))",
        _payload)
    if _pm:
        _place = _pm.group(1).strip()
    _ev = ""
    for _evk in ("开会", "会议", "集合", "培训", "活动", "面试", "汇报",
                 "讨论", "评审", "举行", "召开"):
        if _evk in _payload:
            _ev = _evk
            break
    _lines = ["通知"]
    if _time:
        _lines.append(f"时间：{_time}")
    if _place:
        _lines.append(f"地点：{_place}")
    if _ev:
        _lines.append(f"事项：{_ev}")
    if len(_lines) == 1:
        _lines.append(f"事项：{_payload}")
    return "\n".join(_lines)


def _handle_polite_rewrite(q: str, _context: dict) -> str | None:
    if not any(_k in q for _k in ("改得更客气", "客气一点", "更客气", "礼貌一点", "更礼貌")):
        return None
    _payload = _after_colon(q)
    if not _payload:
        _m = re.search(r"(?:改得|改)(?:更)?(?:客气|礼貌)(?:一点)?\s*(.+)$", q)
        _payload = _m.group(1).strip() if _m else ""
    if not _payload:
        return None
    _body = _payload.strip("。！!？? ")
    if _body.startswith("请"):
        return f"{_body}，可以吗？谢谢。"
    if _body.startswith("你"):
        _body = _body[1:]
    return f"请你{_body}，可以吗？谢谢。"


def _handle_summarize_one_sentence(q: str, _context: dict) -> str | None:
    if not any(_k in q for _k in ("一句话概括", "用一句话概括", "概括成一句", "概括为一句话")):
        return None
    _payload = _after_colon(q)
    if not _payload:
        _payload = re.sub(r"^.*?概括\s*", "", q).strip()
    if not _payload:
        return None
    # ★493.459 A186：不做单句特判；去口头语/冒号/指令前缀后，长文本无法可靠压缩走诚实边界
    _p = _payload.strip().strip("。！!？?；; ")
    if len(_p) > 40:
        return "这类内容加工请求目前还不能可靠完成，不想编一个不够准确的答案给你。"
    for _filler in ("其实", "总的来说", "总而言之", "可以说", "基本上",
                    "坦白说", "老实说", "简单来说", "说白了"):
        _p = _p.replace(_filler, "")
    _p = re.sub(r"^[，,。；;、\s]+|[，,。；;、\s]+$", "", _p)
    if not _p:
        return None
    _p = re.sub(r"\s+", " ", _p).strip()
    # ★493.459补正 A186：不再把“是一个/就是”整句改写（避免语义破坏）；≤40 字保留清理后的原句主旨
    if len(_p) > 40:
        return "这类内容加工请求目前还不能可靠完成，不想编一个不够准确的答案给你。"
    return _p + "。"


def solve_simple_story_arithmetic(question: str) -> str | None:
    """★493.460 A179/补正：简单加减多步应用题确定性求值；方向不清即 None 不猜。"""
    _q = _norm(question)
    if not any(_k in _q for _k in ("现在", "还剩", "剩下", "一共", "总共", "还有", "几个")):
        return None
    if not any(_k in _q for _k in ("买了", "给了", "给", "送给", "吃了", "用掉", "送了",
                                   "收到", "得到", "拿走", "花了", "赚了", "又买", "又给")):
        return None
    _initial = re.search(r"\d+", _q)
    if not _initial:
        return None
    _total = int(_initial.group())
    _unit_m = re.search(r"\d+\s*([个只本件元块条张份位])", _q)
    _unit = _unit_m.group(1) if _unit_m else ""
    _op_pat = re.compile(
        r"(?P<verb>又?买了|又?送给?|又?给了?|又?吃了|用掉|收到|得到|拿走|花了|赚了|增加了?)"
        r"[^\d]{0,6}(?P<num>\d+)")
    _recv_words = ("你", "他", "她", "妈妈", "爸爸", "弟弟", "妹妹", "哥哥", "姐姐",
                   "别人", "老师", "朋友", "同事", "同学", "学校", "公司", "店里", "商家")
    _other_subject = ("妈妈", "爸爸", "他", "她", "别人", "老师", "朋友", "同事", "同学",
                      "哥哥", "姐姐", "弟弟", "妹妹")
    _ops = 0
    for _m in _op_pat.finditer(_q):
        if _m.start("num") == _initial.start():
            continue
        _verb = str(_m.group("verb") or "")
        _n = int(_m.group("num"))
        _seg_after = _q[_m.end("verb"):_m.start("num")]
        _prefix = _q[max(0, _m.start() - 6):_m.start()]
        if any(_k in _verb for _k in ("买", "收到", "得到", "增加", "赚")):
            _total += _n
            _ops += 1
            continue
        if any(_k in _verb for _k in ("吃", "用", "拿走", "花")):
            _total -= _n
            _ops += 1
            continue
        # “给/送”：区分接收方是“我”（加）还是我给出去（减）；方向不清不猜
        if "我" in _seg_after:
            if any(_w in _seg_after for _w in _recv_words):
                return None
            _total += _n
            _ops += 1
            continue
        if any(_w in _seg_after for _w in _recv_words):
            if any(_w in _prefix for _w in _other_subject):
                # 他人转交给第三方：主谓/收付方向不清
                return None
            _total -= _n
            _ops += 1
            continue
        # 未写对象 / 无法判断方向
        return None
    if _ops == 0:
        return None
    return f"算下来，还剩{_total}{_unit}。"


def _handle_story_arithmetic(q: str, _context: dict) -> str | None:
    return solve_simple_story_arithmetic(q)


def _handle_age_arithmetic(q: str, _context: dict) -> str | None:
    return solve_age_arithmetic(q)


def _handle_sort_numbers(q: str, _context: dict) -> str | None:
    if not any(_k in q for _k in ("排序", "从小到大", "从大到小", "升序", "降序")):
        return None
    _nums = re.findall(r"-?\d+(?:\.\d+)?", q)
    if len(_nums) < 2:
        return None
    _vals = [float(_tok) for _tok in _nums]
    if len(_vals) < 2:
        return None
    _desc = ("从大到小" in q) or ("降序" in q)
    _vals.sort(reverse=_desc)
    _out = []
    for _tok in _vals:
        if abs(_tok - round(_tok)) < 1e-9:
            _out.append(str(int(round(_tok))))
        else:
            _out.append(str(_tok))
    return "、".join(_out)


def _handle_comfort(q: str, _context: dict) -> str | None:
    _ask = any(_k in q for _k in ("安慰我", "安慰一下", "哄哄我", "抱抱我"))
    _distress = any(_k in q for _k in (
        "批评", "难受", "难过", "伤心", "委屈", "不开心", "心情不好",
        "压力好大", "压力大", "压力", "崩溃", "想哭", "很累", "好累", "累", "疲惫"))
    if not _ask and not _distress:
        return None
    if _ask and not _distress:
        return "当然可以。先别急着逼自己振作，慢慢呼吸一下；你想说的时候我就在这里听。"
    # ★493.459 A186：只按用户原话泛化回应；仅原话含批评/责备才提被批评，不编造事件
    _criticized = any(_k in q for _k in ("批评", "责备", "挨骂", "被骂", "责怪", "训斥", "说教"))
    if _criticized:
        return ("听起来这让你挺难受的，被批评的滋味确实不好受。你的感受是真实的，"
                "先给自己一点缓冲；等情绪稳一点，再看这件事里哪些是你能调整的、"
                "哪些不必全揽在身上。我在这里陪着你。")
    if any(_k in q for _k in ("压力", "累", "疲惫")):
        return ("听起来你最近挺累的，心里也压着不少事。先顾好自己，别把所有事都"
                "压在身上；愿意的话可以慢慢说说，我在这里听着。")
    return ("听起来你现在心里不太好受。你的感受是真实的，先别急着逼自己马上好起来；"
            "愿意的话可以慢慢说说发生了什么，我在这里陪着你。")


def _handle_compliment(q: str, _context: dict) -> str | None:
    _hit = any(_k in q for _k in (
        "你真厉害", "你太厉害", "你好厉害", "你真棒", "你太棒", "你真聪明",
        "你真优秀", "你什么都会", "你什么都懂", "什么都知道", "你懂得真多",
        "你真是全能", "厉害啊你"))
    if not _hit:
        return None
    return "谢谢你的认可，不过我还有很多要学的，不会不懂装懂。"


def _handle_limitations(q: str, _context: dict) -> str | None:
    _hit = any(_k in q for _k in (
        "你有什么局限", "你觉得自己有什么局限", "你的局限", "你的不足",
        "你有什么不会", "你有哪些不会", "你不能做什么", "你做不到什么",
        "你的能力边界", "你有哪些局限"))
    if not _hit:
        return None
    return ("我也有自己的边界：复杂的通用文本创作、需要实时外部信息的问题，"
            "以及我知识库里没有可靠依据的内容，我目前都做不好或答不了；"
            "遇到这些我会诚实说明，而不是硬编一个答案。")


_HANDLERS = (
    (_handle_session_recall, "session_recall", 0.9),
    (_handle_notice, "write_notice", 0.85),
    (_handle_polite_rewrite, "polite_rewrite", 0.85),
    (_handle_summarize_one_sentence, "summarize_one_sentence", 0.8),
    (_handle_age_arithmetic, "age_arithmetic", 0.9),
    (_handle_story_arithmetic, "simple_arithmetic", 0.85),
    (_handle_sort_numbers, "sort_numbers", 0.9),
    (_handle_comfort, "comfort", 0.85),
    (_handle_compliment, "compliment", 0.85),
    (_handle_limitations, "limitations", 0.85),
)


def compose(question: str, context: dict | None = None) -> dict[str, Any]:
    """纯本地最小闭环入口；未匹配/空输入返回 handled=False。"""
    _q = _norm(question)
    if not _q:
        return _res(False)
    _ctx = context if isinstance(context, dict) else {}
    for _fn, _cap, _conf in _HANDLERS:
        _ans = _fn(_q, _ctx)
        if _ans:
            return _res(True, _cap, _ans, _conf)
    return _res(False)
