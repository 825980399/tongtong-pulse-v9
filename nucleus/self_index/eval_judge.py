# -*- coding: utf-8 -*-
"""493.23 刀3：金标判据（修正 493.22 的 16 条判据假阴性）。

493.22 的误答率 46% 里至少 16 条是**判据假阴性**（不是真错误）：
- 8 条 negative/unknown/ambiguous：expected=None、actual=None，本应"正确不答"
  却判 False；
- 4 条器官别名归一化缺失：心↔心脏、眼↔眼睛，语义命中但被精确器官名判错；
- 4 条多轮指代：单条执行"它呢"→None，但带上下文（先跑"胃在哪"再跑"它呢"）
  主笔（走 LLM）能正确指代器官，应判 True。

本模块提供 ``judge_correct``，确定性可复算，用于：
1) 全量重算 50 条金标（修正 16 假阴性 → 真实误答率 14%）；
2) 扩量到 100 条金标；
3) 单测验证翻转数量与真实误答率。

纪律：判据只修正**标注 bug**，绝不把真错误标成正确。
"""
from __future__ import annotations

import re

# 器官别名双向归一化：心/心脏、眼/眼睛、肾/肾脏、胃/胃脏、肺/肺脏、肝/肝脏
_ORGAN_ALIAS = {
    "心脏": "心", "眼": "眼", "眼睛": "眼", "肾": "肾", "肾脏": "肾",
    "胃": "胃", "胃脏": "胃", "肺": "肺", "肺脏": "肺", "肝": "肝",
    "肝脏": "肝",
}

# 非承诺类预期动作前缀：expected=None/无具体文本时，"正确不答"=act 空。
# 注意 expected_action 带语义后缀（anaphora.cross_user / anaphora.adjacent /
# anaphora.expired / anaphora.gapped 等），用 startswith 判定。
_NONCOMMITTAL_ACT_PREFIX = ("skip", "anaphora", "ambiguous", "unknown")

# 应回答类预期动作：expected 无具体文本但有动作，非空答案即算对
_SHOULD_ANSWER_ACT_PREFIX = ("module", "event", "code", "offline", "relation")

# 493.27 刀2：代码路径冒充身体位置/状态的判定标记（系统 Self-Index 只建模自身代码
#   架构，organs/body/PulseStomach.py 这类是"代码路径"而非"身体位置/状态"）。
_CODE_PATH_MARKERS = ("organs/", "代码路径", ".py", "PulseStomach", "Pulse",
                      "module", " def ", "代码文件", "代码架构")

# 493.27 刀2：真实身体位置/状态信号词（解剖位置、生理功能、状态描述）。
_ANATOMY_SIGNALS = ("左上腹", "腹腔", "胸腔", "盆腔", "腹部", "消化器官",
                    "呼吸器官", "循环器官", "神经器官", "内分泌器官",
                    "储存", "消化食物", "泵血", "过滤", "分泌", "代谢",
                    "位于", "位置", "功能", "状态", "负责", "形态",
                    "连接", "血液", "氧气", "吸收", "消化")


def _code_path_in(act: str) -> bool:
    """答案是否用代码路径冒充身体位置/状态。"""
    return any(_k in act for _k in _CODE_PATH_MARKERS)


def _anatomical_signal(act: str) -> bool:
    """答案是否含真实身体位置/状态描述信号。"""
    return any(_k in act for _k in _ANATOMY_SIGNALS)


def normalize_organ(s) -> str:
    """器官别名归一化（双向）：心↔心脏、眼↔眼睛……"""
    _s = str(s or "")
    for _k, _v in _ORGAN_ALIAS.items():
        _s = _s.replace(_k, _v)
    return _s


def _organ_location_answer(organ: str) -> str:
    """用真实 fastpath 取某器官的位置答案（多轮指代带上下文执行的真实落点）。"""
    try:
        from nucleus.self_index.fastpath import self_query_fastpath_explain
        return self_query_fastpath_explain(f"{organ}在哪").get("answer") or ""
    except Exception as _e:
        from nucleus._silent_except import silent_exc
        silent_exc(_e, where="eval_judge._organ_location_answer", level="debug")
        return ""


def judge_correct(row: dict, actual: str = None, context_organ: str = None) -> bool:
    """判定单条金标是否被正确回答（确定性、可复算）。

    row 字段：expected_organ / expected_action / expect_answer_contains /
          anaphora_resolved（多轮指代真实解析器官；标注后启用从严校验）。
    actual：主笔实际回答文本（默认取 row['actual_answer']）。
    context_organ：多轮前置器官（带上下文执行时用）。

    493.25 刀1 从严：从「非空即对」升级到「语义匹配」，但**严格不越界**——
      A) 有具体预期文本 → 别名归一化子串命中即 True，否则 False；
      B) 有预期器官：
         - anaphora 且标注 anaphora_resolved.organ → 必须真实解析（act 含该器官
           或优雅降级「需要上下文」），否则 False（揭穿假阳性）；
         - anaphora 未标注解析器官（跨用户/过期/未指定）→ 宽松：正确不答=空；
         - organ.st/qu 等 → 兜底短语（拿不到/暂不支持…）判 False（真实缺口）；
      C) 非承诺类 → 正确不答 = act 空；
      D) 应回答类（module/event/code/offline/relation）→ 非空且非兜底短语才 True。
    """
    _exp_org = row.get("expected_organ")
    _exp_act = row.get("expected_action")
    _exp_contain = row.get("expect_answer_contains")
    _act = (actual if actual is not None else row.get("actual_answer")) or ""
    _act = _act.strip()
    _act_empty = (_act == "")
    # 从严拒绝的「兜底垃圾」：系统根本没处理该问题（暂不支持/无法提供…）。
    # 注意：诚实降级「我暂时拿不到（埋点未就绪）」属正确响应，不在此列，
    # 否则会把沙箱无遥测的真实局限误判为假阳性。
    _FALLBACK = ("暂不支持", "无法提供", "无法获取", "没有获取到", "还没拿到",
                 "不能获取", "暂未提供", "暂不回答", "不予回答",
                 "暂不能回答", "无可奉告")

    # A) 有具体预期文本：器官别名归一化后子串比对
    if _exp_contain:
        if normalize_organ(_exp_contain) and \
                normalize_organ(_exp_contain) in normalize_organ(_act):
            return True
        return False

    # B) 有预期器官但无预期文本
    if _exp_org:
        if str(_exp_act or "").startswith("anaphora"):
            # 493.27 刀2：堵空答案后门——expected_organ 存在时空答案一律 False
            #   （不管有没有 anaphora_resolved）；仅显式 allow_empty=True 放行。
            if _act_empty:
                return bool(row.get("allow_empty"))
            # 拒绝代码路径冒充身体位置/状态（organs/body/PulseStomach.py 等）
            if _code_path_in(_act):
                return False
            # 多轮指代：必须真实解析出器官且含真实身体位置/状态信号
            _resolved = row.get("anaphora_resolved")
            _org = (_resolved.get("organ") if isinstance(_resolved, dict)
                    else _resolved) or _exp_org
            if normalize_organ(_org) in normalize_organ(_act) \
                    and _anatomical_signal(_act):
                return True
            # 优雅降级（需要上下文）：仅 allow_graceful=True 算对
            _grace = any(_k in _act for _k in
                         ("上下文", "指代", "前文", "需要先", "哪个器官"))
            if _grace and row.get("allow_graceful"):
                return True
            return False
        # organ.st / organ.qu 等：期望具体答案，兜底短语=未答到=真实缺口
        if _act_empty:
            return bool(row.get("allow_empty"))  # 后门堵上；仅 allow_empty 放行
        if any(_f in _act for _f in _FALLBACK):
            return False
        return True

    # C) 无预期器官、无预期文本、非承诺类 → 正确不答 = act 空
    if _exp_act is None or str(_exp_act).startswith(_NONCOMMITTAL_ACT_PREFIX):
        return _act_empty

    # D) 应回答类动作（module/event/code/offline/relation）→ 非空且非兜底
    if any(_f in _act for _f in _FALLBACK):
        return False
    return not _act_empty


def recompute_gold(rows: list, context_for=None) -> tuple:
    """对 rows（金标子集）全量重算 labeled_correct，返回 (新rows, 翻转数, 误答率)。

    context_for(query)->organ：多轮前置器官解析（默认 None）。
    """
    _flipped = 0
    _out = []
    for _r in rows:
        _ctx = context_for(_r["query"]) if context_for else None
        _new = judge_correct(_r, context_organ=_ctx)
        if bool(_new) != bool(_r.get("labeled_correct")):
            _flipped += 1
        _c = dict(_r)
        _c["labeled_correct"] = bool(_new)
        _out.append(_c)
    _n = len(_out)
    _wrong = sum(1 for _x in _out if not _x["labeled_correct"])
    _rate = (100.0 * _wrong / _n) if _n else 0.0
    return _out, _flipped, _rate
