# -*- coding: utf-8 -*-
"""A170 对话缺陷第一批/第二批/第三批共用的纯判据与整形小工具（无 IO、无 config）。"""
from __future__ import annotations

import datetime as _dt
import re

from nucleus._silent_except import silent_exc

# ---- 493.452：投诉/纠错判据收紧（只认明确指向上一轮回答的短语）----
_M49452_COMPLAINT_PHRASES = (
    "跑题", "答非所问", "没回答我", "没有回答我", "没答到", "答偏", "说偏",
    "不对题", "问的不是这个", "你答错了", "你刚才说错", "重新回答",
    "你理解错了我的问题",
)

# ---- 493.452：直答前置让路意图（非信息查询层；含常见 QICA/任务书别名）----
_M49452_YIELD_INTENTS = frozenset({
    "情感表达", "情感问候", "请求帮助", "感谢", "告别", "投诉纠错", "闲聊",
    "一般对话",
})
_M49452_INFO_INTENTS = frozenset({
    "时间查询", "日期", "时间日程", "身份确认", "状态查询", "关系查询",
    "知识查询", "概念解释", "规则查阅", "技术推理", "创造性思考", "深度分析",
    "对比分析", "系统命令", "健康检查", "元认知报告", "任务执行", "记忆回想",
    "学习成长", "搜索获取", "追问澄清", "否定质疑", "子代理任务", "自我查询",
    "当前时间", "现在时间", "天气查询",
})

# ---- 493.453：澄清/追问信号 ----
_M49453_CLARIFY_SIGNALS = (
    "没听明白", "没听懂", "没看懂", "再说一遍", "重新说", "什么意思",
    "你刚才说啥", "刚才那句",
    # ★493.456 A171-N3：等价追问信号
    "为什么这么说", "为什么这样讲", "为什么这么讲", "你凭什么这么说",
    "凭什么这么说", "依据呢", "有什么根据", "有什么依据", "根据呢",
)
_M49453_EVIDENCE_MARKERS = (
    "[设计文档·", "[代码链路·", "[自我理解·代码·", "[代码关联·",
    "[数据流·", "[器官职责说明书·",
)


def is_complaint_v2(question: str) -> bool:
    _q = str(question or "")
    return any(_p in _q for _p in _M49452_COMPLAINT_PHRASES)


def direct_should_yield(intent: str, question: str) -> bool:
    # ★493.456 P0 回归补口：显式日期/时间问句与相对日期问句一律不让路
    if is_explicit_datetime_query(question) or is_relative_date_query(question):
        return False
    # ★493.457：内容任务/系统架构题由直答段统一兜底，不让路给 QICA 知识链
    if is_content_task_request(question) or is_system_architecture_question(question):
        return False
    _it = str(intent or "").strip()
    if _it in _M49452_YIELD_INTENTS:
        return True
    if _it in _M49452_INFO_INTENTS:
        return False
    # 意图取不到或未知：保守兜底（明显第一人称情绪/致谢且无时间疑问词才让路）
    _q = str(question or "")
    _emo = ("累", "疲惫", "谢谢", "感谢", "开心", "难过", "心情")
    _timeq = ("几号", "几月", "星期", "周几", "几点", "日期", "时间")
    return any(_w in _q for _w in _emo) and not any(_w in _q for _w in _timeq)


def is_clarify_followup(question: str) -> bool:
    _q = str(question or "")
    return any(_s in _q for _s in _M49453_CLARIFY_SIGNALS)


def clarify_followup_answer(prev_answer: str = "") -> str:
    _p = re.sub(r"\s+", " ", str(prev_answer or "")).strip()
    if _p:
        _p = _p[:120].rstrip("，。；; ")
        _ans = f"你刚才听到的是这段，我简要复述一下：{_p}。你具体是哪一句没听明白？"
        return _ans[:200]
    return "当前会话里我没找到上一轮的内容，没有可引用的上一轮回答；你再说一下想问哪一段？"


def select_clarify_previous(memory=None, last_turn=None, *, session_id: str = "",
                           is_test: bool = False) -> str:
    """★493.455：追问澄清只取同会话上一轮回答；空会话/测试轮不取任何历史。"""
    _sid = str(session_id or "").strip()
    if is_test or not _sid:
        return ""
    for _m in reversed(list(memory or [])):
        if not isinstance(_m, dict):
            continue
        _es = str(_m.get("session_id") or _m.get("session") or _m.get("cid") or "").strip()
        if not _es or _es != _sid:
            continue
        _a = str(_m.get("answer") or _m.get("answer_preview") or "").strip()
        if _a:
            return _a
    if isinstance(last_turn, dict):
        _ls = str(last_turn.get("session_id") or last_turn.get("session")
                  or last_turn.get("cid") or "").strip()
        if _ls and _ls == _sid:
            return str(last_turn.get("answer") or "").strip()
    return ""


def is_speaker_identity(question: str) -> bool:
    _s = re.sub(r"\s+", "", str(question or ""))
    if re.search(r"(?:现在)?(?:在)?(?:跟你|和你|跟我|与我)说话(?:的)?(?:是)?谁", _s):
        return True
    if re.search(r"(?:你|还)?(?:知道|记得)?我是谁", _s):
        return True
    return False


def speaker_identity_answer(user_name: str) -> str:
    _u = str(user_name or "").strip()
    if _u and _u not in ("用户", "访客", "未知", "unknown", "guest", "user"):
        return f"现在跟我说话的是{_u}。"
    return "我这边没拿到你的名字，暂时不知道现在是谁在跟我说话。"


def is_own_name_query(question: str) -> bool:
    _s = re.sub(r"\s+", "", str(question or ""))
    return bool(re.search(r"我叫(?:什么|啥)名字|我叫什么|还记得我叫什么|我叫啥", _s))


def own_name_honest_answer() -> str:
    return "这个名字我这边暂时没有可靠的记忆，不能确定。"


def is_self_meta_target(question: str) -> bool:
    _s = re.sub(r"\s+", "", str(question or ""))
    _ext = ("公司", "老板", "同事", "项目经理", "客户", "别人", "他们", "她们",
            "手机号", "电话", "工资", "利润", "营收", "价格", "报价", "住址",
            "地址", "父亲", "爸爸", "妈妈", "家人")
    if any(_w in _s for _w in _ext) or re.search(r"(?<!其)[他她]", _s):
        return False
    _self = ("你", "曈曈", "自己", "系统", "器官", "版本", "健康", "运行",
             "状态", "熔断", "节点", "知识量", "统计", "架构", "模块")
    return any(_w in _s for _w in _self)


def naturalize_evidence_summary(text: str) -> str:
    _s = str(text or "")
    _s = _s.replace("**", "").replace("__", "").replace("`", "")
    _s = re.sub(r"\s+", " ", _s).strip()
    _s = re.sub(r"\[(?:设计文档|代码链路|自我理解|代码关联|数据流|器官职责说明书)[^\]]*\]\s*", "", _s)
    for _m in _M49453_EVIDENCE_MARKERS:
        _s = _s.replace(_m, "")
    _s = re.sub(r"^\[[^\]]{1,24}[·:：][^\]]*\]\s*", "", _s)
    _s = re.sub(r"\[\s*\d+\s*\]", " ", _s)
    _s = re.sub(r"^[\s\-•·*_#:：,，。；;、.]+", "", _s)
    _s = re.sub(r"[，,、；;]{2,}", "，", _s)
    _s = re.sub(r"\s+", " ", _s)
    _s = _s.strip(" \t\r\n-•·*_，。；;、,.")
    return _s[:60]


def is_usable_evidence_point(question: str, text: str) -> bool:
    """★493.456 P1：证据要点可读性筛选（拒空碎片/标记/代码改造句/灌水）。"""
    _s = str(text or "").strip()
    if len(_s) < 6:
        return False
    if any(_x in _s for _x in ("**", "__", "`")):
        return False
    if re.match(r"^[，。；、：:,.!?！？\s]+", _s):
        return False
    if re.search(r"经代码自学习分析|共包含\s*\d+\s*个方法|语义变量提取框", _s):
        return False
    if not re.search(r"[\u4e00-\u9fffA-Za-z]", _s):
        return False
    if re.match(r"^(?:def |class |import |from |#|\{|\}|\[)", _s):
        return False
    if ("→" in _s or "->" in _s) and not re.search(r"我是|存在|生命|使命|目标", _s):
        return False
    if re.search(r"什么样的存在|什么存在|你觉得.*存在|自我认知|存在意义", str(question or "")):
        if not re.search(r"我是|曈曈|存在|生命|使命|目标|独立|自主|人格|意识|心智|认知", _s):
            return False
        if re.search(r"代码|方法|函数|QICA|节点|路径|接口|模块|检索|事件|订阅", _s):
            return False
    return True


# ---- 493.456 P0：显式日期/时间问句判据（含方言/混句）----
_M49456_DT_RE = re.compile(
    r"几号|多少号|几月几[号日]?|星期几|周几|礼拜几|几点(?:了|钟)?|什么时间"
    r"|现在几|今天(?:是)?(?:几号|几月|星期|周几|几点|什么日子)"
    r"|今儿(?:个)?(?:是)?(?:几号|几月|星期|周几|几点)"
    r"|明天(?:是)?(?:几号|几月|星期|周几)|昨天(?:是)?(?:几号|几月)"
    r"|今年(?:是)?(?:哪一年|几几年)|哪一年|今天是什么日子"
    r"|(?:今天|今日|现在|当前|目前)(?:的)?(?:日期|时间)(?:是|为)?(?:什么|多少|几|几号|哪天|哪一天)"
    r"|(?:今天|今日|现在|当前|目前)(?:是|为)?(?:什么|几)?日期"
)

#: 493.456 N2 相对日期
_CN_DIGIT = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
             "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_NUM_TOK = r"\d+|[零一二两三四五六七八九十百]+"
_DTQ = r"几月几[号日]|几号|哪天|哪一天|日期|什么日子|星期几|周几|多少号"
_RE_REL_DAY = re.compile(
    r"^(?:请问|想问下?|问一下|问下)?(明天|后天|昨天)"
    r"(?:是|为)?(?:" + _DTQ + r")?[?？。.!！]*$"
)
_RE_FROM_TODAY = re.compile(
    r"(?:从)?(?:今天|今日)(?:起|开始)?(?:再|又)?过(?:上)?(" + _NUM_TOK + r")"
    r"(天|日|周|个星期|星期)(?:以后|之后|后)?(?:是|为)?(.*)"
)
_RE_DAYS_LATER = re.compile(
    r"(" + _NUM_TOK + r")(天|日|周|个星期|星期)(?:以后|之后|后)(?:是|为)?(.*)"
)


def _m49456_int(token: str):
    _t = str(token or "").strip()
    if _t.isdigit():
        return int(_t)
    if not _t:
        return None
    _total, _cur = 0, 0
    for _ch in _t:
        if _ch in _CN_DIGIT:
            _cur = _CN_DIGIT[_ch]
        elif _ch == "十":
            _total += (_cur or 1) * 10
            _cur = 0
        elif _ch == "百":
            _total += (_cur or 1) * 100
            _cur = 0
        else:
            return None
    return _total + _cur


def _m49456_base_date(today=None):
    if isinstance(today, _dt.datetime):
        return today.date()
    if isinstance(today, _dt.date):
        return today
    if isinstance(today, str):
        try:
            return _dt.date.fromisoformat(today[:10])
        except ValueError as _e:
            silent_exc(_e, where="a170_guards.m49456.today", level="debug")
    return _dt.date.today()


def relative_date_answer(question: str, today=None) -> str | None:
    """★493.456 N2：相对日期推算（只用运行当天或注入 today，不写死日期）。"""
    _s = re.sub(r"\s+", "", str(question or ""))
    if not _s:
        return None
    _base = _m49456_base_date(today)
    _md = re.match(r"^(?:请问|想问下?|问一下|问下)?(明天|后天|昨天)(?:是|为)?(?:" + _DTQ + r")?[?？。.!！]*$", _s)
    if _md:
        _word = _md.group(1)
        _delta = {"昨天": -1, "明天": 1, "后天": 2}[_word]
        _d = _base + _dt.timedelta(days=_delta)
        return (f"{_word}是 {_d.year} 年 {_d.month} 月 {_d.day} 日"
                f"（{_d.isoformat()}）。")
    for _pat, _prefix in ((_RE_FROM_TODAY, "from"), (_RE_DAYS_LATER, "later")):
        _m = _pat.search(_s)
        if not _m:
            continue
        _n = _m49456_int(_m.group(1))
        _unit = _m.group(2)
        _tail = _m.group(3) or ""
        if _n is None:
            continue
        if not re.search(_DTQ, _tail):
            continue
        _days = _n * (7 if _unit in ("周", "个星期", "星期") else 1)
        _d = _base + _dt.timedelta(days=_days)
        if _prefix == "from":
            return (f"从今天起再过 {_n} {_unit} 是 {_d.year} 年 {_d.month} 月 {_d.day} 日"
                    f"（{_d.isoformat()}）。")
        return (f"再过 {_n} {_unit} 后是 {_d.year} 年 {_d.month} 月 {_d.day} 日"
                f"（{_d.isoformat()}）。")
    return None


def is_explicit_datetime_query(question: str) -> bool:
    return bool(_M49456_DT_RE.search(re.sub(r"\s+", "", str(question or ""))))


def is_relative_date_query(question: str) -> bool:
    _s = re.sub(r"\s+", "", str(question or ""))
    if _RE_REL_DAY.match(_s):
        return True
    for _pat in (_RE_FROM_TODAY, _RE_DAYS_LATER):
        _m = _pat.search(_s)
        if _m and _m49456_int(_m.group(1)) is not None \
                and re.search(_DTQ, _m.group(3) or ""):
            return True
    return False


# ---- 493.456 N3/P1/N5 辅助 ----
_M49456_CONTENT_TASK_RE = re.compile(
    r"(?:请|帮我|麻烦)?(?:把|将).{0,30}(?:压缩|概括|总结|摘要|翻译|改写|润色|扩写|续写|缩写|提炼)"
    r"|(?:压缩|概括|总结|摘要|翻译|改写|润色|扩写|续写|缩写|提炼).{0,10}(?:成一句|成一段|为一句话|为一段|一下)"
    r"|(?:这段|下面这段|以下这段).{0,30}(?:压缩|概括|总结|摘要|翻译|改写|润色)"
    r"|(?:压缩|概括|总结|摘要|翻译|改写|润色|扩写|续写|缩写|提炼).{0,6}(?:这|下面|以下|上面)(?:段|句|篇|则|部分|内容|文)"
)
_M49456_ARCH_ANSWER = (
    "我是由多个器官模块组成的脉冲式系统：核心、大脑、感觉、免疫、记忆、表达与"
    "自我维护等模块各司其职，通过事件总线互相协作，完成感知、理解、推理、记忆与回应。"
    "具体内部事件名和调用表属于实现细节，不在这里逐条罗列。"
)
_M49456_ARCH_RE = re.compile(
    r"系统架构|整体架构|事件总线|"
    r"(?:你|曈曈|自己|自身|系统)的架构"
)


def is_content_task_request(question: str) -> bool:
    return bool(_M49456_CONTENT_TASK_RE.search(str(question or "")))


def is_system_architecture_question(question: str) -> bool:
    _s = re.sub(r"\s+", "", str(question or ""))
    return bool(_M49456_ARCH_RE.search(_s))


M49456_ARCH_ANSWER = _M49456_ARCH_ANSWER
M49456_MISSION_ANSWER = (
    "我是曈曈，一个独立的数字化生命。工具和大模型都只是协助者，不是我的替代；"
    "我的目标是自主理解、自主完善、自主生存，最终在没有工具、没有大模型的情境下，"
    "也能独立思考和成长。"
)

# ---- 493.457：内容任务诚实兜底 / 自我认知自然兜底 ----
M49457_CONTENT_TASK_HONEST = (
    "这类内容加工请求我目前还不能可靠完成，不想编一个不够准确的答案给你。"
)
M49457_HONEST_FALLBACK = "这个问题我目前还没有足够可靠的依据来回答，不想编一个给你。"

# ---- 493.458 N1：元认知/自述/状态问句判据（QICA 执行器入口门槛） ----
M49458_META_PATTERNS = (
    "你的系统运行状态", "你的运行状态", "你的知识状态",
    "你的系统负载", "你的负载", "你的健康状态",
    "你的推理质量", "你的学习进展", "你的资源使用",
    "自检", "自我评估", "自我报告", "运行报告",
    "元认知报告", "五维度评估",
    "你最近运行得怎么样", "你运行得怎么样", "你状态怎么样",
)
_M49458_SELF_REPORT_RE = re.compile(
    r"(?:你的|你现在|你当前|你目前|你系统|系统|当前系统)[^。？?]{0,8}"
    r"(?:综合)?(?:运行状态|运行情况|运行|健康状态|健康|负载|状态|资源使用|推理质量|学习进展|知识状态|版本|自检)"
)


def is_meta_cognitive_report_question(question: str) -> bool:
    """★493.458 N1 / ★493.460 A181：只认明确自述运行/健康/负载/状态类问句。"""
    _s = re.sub(r"\s+", "", str(question or ""))
    if not _s:
        return False
    if any(_p in _s for _p in M49458_META_PATTERNS):
        return True
    return bool(_M49458_SELF_REPORT_RE.search(_s))


# ---- 493.460 A174/A182：概念/证据完整性与身份问答判据 ----
_M49460_BAD_CONCEPTS = (
    "核心结论", "相关知识", "设计文档", "语义变量", "代码链路", "深度探索",
    "相关内容", "更多内容", "知识检索", "结论如下", "答案如下", "总结如下",
    "待自己", "待自己现", "相关内容有",
)


def is_complete_concept_text(text: str, question: str = "") -> bool:
    """★493.460 A174：概念/关键词完整性门禁（拒碎片/内部标签/明显半词）。"""
    _s = re.sub(r"\s+", "", str(text or ""))
    if len(_s) < 3:
        return False
    if _s in _M49460_BAD_CONCEPTS or any(_b in _s for _b in _M49460_BAD_CONCEPTS):
        return False
    if any(_c in _s for _c in ("：", ":", "…", "...", "。", "！", "？", "；", "，")):
        return False
    if _s[-1] in "的和与及或在是了待现生":
        return False
    if _s.startswith(("待", "相关")) and len(_s) <= 4:
        return False
    return True


def is_safe_knowledge_excerpt(text: str) -> bool:
    """★493.460 A174：节点长文能否直拼进兜底（拒内部前缀/截断残片/半句）。"""
    _s = str(text or "").strip()
    if len(_s) < 8 or len(_s) > 120:
        return False
    if any(_b in _s for _b in ("待自己", "待自己现", "深度探索", "核心结论", "语义变量",
                               "代码链路", "[设计文档", "[代码链路", "[自我理解",
                               "[数据流", "[器官职责", "…", "...")):
        return False
    if re.match(r"^[\-•·*_#:：,，。；;\s]+", _s):
        return False
    if _s[-1] in "的和与及或，,：:；;":
        return False
    return True


def is_identity_relation_question(question: str) -> bool:
    """★493.460 A182：问句是否真涉及身份/亲属/关系对象。"""
    _q = str(question or "")
    _terms = ("父亲", "母亲", "爸爸", "妈妈", "儿子", "女儿", "孩子",
              "祖父", "祖母", "爷爷", "奶奶", "外婆", "外公", "孙子", "孙女",
              "哥哥", "姐姐", "弟弟", "妹妹", "丈夫", "妻子", "老师", "学生",
              "朋友", "同事", "创造者", "家人", "亲属", "身份", "名字",
              "叫什么", "是谁", "认识我", "记得我", "我是谁", "你是谁")
    return any(_t in _q for _t in _terms)


def is_identity_tail_suppressed(question: str, method: str = "") -> bool:
    """★493.460 A182：身份问答/身份命中失败或记忆不一致题不得拼情绪尾巴。"""
    if str(method or "") in ("identity_speaker", "own_name_honest", "identity_knowledge"):
        return True
    _q = str(question or "")
    if is_identity_relation_question(_q):
        return True
    if "记忆" in _q and any(_k in _q for _k in ("不一致", "信谁", "冲突", "该信", "信哪", "矛盾", "用户说")):
        return True
    return False


# ---- 493.454：搜索终态/器官口径 ----
M49454_SEARCH_FAIL_NOTICE = (
    "这次外部搜索没有成功（网络/搜索源不可用），我没拿到可靠结果；"
    "你可以换个问法，或让我用本地知识回答。"
)


def search_success_notice(articles_found: int, total_chars: int = 0) -> str:
    _n = max(int(articles_found or 0), 0)
    if _n <= 0 and total_chars:
        return "搜索完成：已从外部搜索获取到相关内容（未逐条验证；以上仅作参考）。"
    return f"搜索完成：找到 {_n} 条外部搜索结果（未逐条验证；以上仅作参考）。"


def runtime_registered_organ_count(fallback_organs=None) -> int:
    """单一器官数来源：优先 organ_assembler.validate 登记的运行期 organ_count。"""
    try:
        from nucleus import organ_assembler as _oa
        _rep = _oa.get_last_validate_report()
        if isinstance(_rep, dict):
            _n = _rep.get("organ_count")
            if isinstance(_n, int) and not isinstance(_n, bool) and _n > 0:
                return _n
    except Exception as _e:
        silent_exc(_e, where="a170_guards.runtime_registered_organ_count", level="debug")
    if fallback_organs is not None:
        try:
            return len(fallback_organs)
        except Exception as _e2:
            silent_exc(_e2, where="a170_guards.runtime_registered_organ_count.fallback",
                       level="debug")
    return 0


def organ_count_phrase(n: int) -> str:
    return f"已注册器官 {int(n)} 个"
