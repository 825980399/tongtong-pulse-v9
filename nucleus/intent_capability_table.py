# -*- coding: utf-8 -*-
"""★493.434 A164 WP-0：26 意图 → 能力/执行器唯一真源表（纯数据，无 IO/无副作用）。

- 26 行：intent, route_key_8, primary_action, capability_ids, status。
- primary_action 取 烛微 493.432 §四 表主值；未映射或 status != available 一律 unsupported。
- 本批只建表 + lookup，不接入任何运行路径（WP-1+ 再由 QICA/Frame/Cortex/Dispatcher 引用）。
"""
from __future__ import annotations

from typing import Any

#: 26 行原始表（status: available / partial / unsupported；lookup 对非 available 归一为 unsupported）
_INTENT_CAPABILITY_ROWS = (
    {"intent": "身份确认", "route_key_8": "身份", "primary_action": "respond_chat",
     "capability_ids": ["dialogue_state_query"], "status": "available"},
    {"intent": "关系查询", "route_key_8": "关系", "primary_action": "local_knowledge_retrieve",
     "capability_ids": ["local_knowledge_retrieve"], "status": "available"},
    {"intent": "知识查询", "route_key_8": "知识", "primary_action": "local_knowledge_retrieve",
     "capability_ids": ["local_knowledge_retrieve"], "status": "available"},
    {"intent": "概念解释", "route_key_8": "知识", "primary_action": "local_knowledge_retrieve",
     "capability_ids": ["local_knowledge_retrieve"], "status": "available"},
    {"intent": "规则查阅", "route_key_8": "知识", "primary_action": "local_knowledge_retrieve",
     "capability_ids": ["local_knowledge_retrieve"], "status": "partial"},
    {"intent": "技术推理", "route_key_8": "代码", "primary_action": "multi_step",
     "capability_ids": ["local_knowledge_retrieve", "code_learning_stats"], "status": "partial"},
    {"intent": "创造性思考", "route_key_8": "创作", "primary_action": "respond_chat",
     "capability_ids": ["dialogue_state_query"], "status": "available"},
    {"intent": "深度分析", "route_key_8": "分析", "primary_action": "multi_step",
     "capability_ids": ["self_awareness", "code_learning_stats"], "status": "partial"},
    {"intent": "对比分析", "route_key_8": "分析", "primary_action": "multi_step",
     "capability_ids": ["local_knowledge_retrieve", "external_search"], "status": "partial"},
    {"intent": "情感表达", "route_key_8": "身份", "primary_action": "respond_chat",
     "capability_ids": ["dialogue_state_query"], "status": "available"},
    {"intent": "情感问候", "route_key_8": "身份", "primary_action": "respond_chat",
     "capability_ids": ["dialogue_state_query"], "status": "available"},
    {"intent": "系统命令", "route_key_8": "状态", "primary_action": "tool_execute",
     "capability_ids": ["tool_execute"], "status": "partial"},
    {"intent": "一般对话", "route_key_8": "知识", "primary_action": "respond_chat",
     "capability_ids": ["dialogue_state_query"], "status": "available"},
    {"intent": "状态查询", "route_key_8": "状态", "primary_action": "dialogue_state_query",
     "capability_ids": ["dialogue_state_query", "self_awareness"], "status": "available"},
    {"intent": "健康检查", "route_key_8": "状态", "primary_action": "self_awareness",
     "capability_ids": ["self_awareness"], "status": "partial"},
    {"intent": "元认知报告", "route_key_8": "状态", "primary_action": "self_awareness",
     "capability_ids": ["self_awareness"], "status": "partial"},
    {"intent": "任务执行", "route_key_8": "规划", "primary_action": "tool_execute",
     "capability_ids": ["tool_execute"], "status": "partial"},
    {"intent": "记忆回想", "route_key_8": "知识", "primary_action": "local_knowledge_retrieve",
     "capability_ids": ["local_knowledge_retrieve", "dialogue_state_query"], "status": "available"},
    {"intent": "学习成长", "route_key_8": "状态", "primary_action": "legs_learn_log",
     "capability_ids": ["legs_learn_log", "code_learning_stats"], "status": "unsupported"},
    {"intent": "时间日程", "route_key_8": "状态", "primary_action": "dialogue_state_query",
     "capability_ids": ["dialogue_state_query"], "status": "available"},
    {"intent": "搜索获取", "route_key_8": "知识", "primary_action": "external_search",
     "capability_ids": ["external_search"], "status": "partial"},
    {"intent": "追问澄清", "route_key_8": "知识", "primary_action": "clarify",
     "capability_ids": ["dialogue_state_query"], "status": "available"},
    {"intent": "否定质疑", "route_key_8": "知识", "primary_action": "dialogue_state_query",
     "capability_ids": ["dialogue_state_query", "local_knowledge_retrieve"], "status": "partial"},
    {"intent": "请求帮助", "route_key_8": "规划", "primary_action": "multi_step",
     "capability_ids": ["dialogue_state_query", "tool_execute"], "status": "partial"},
    {"intent": "子代理任务", "route_key_8": "规划", "primary_action": "none",
     "capability_ids": [], "status": "unsupported"},
    {"intent": "自我查询", "route_key_8": "身份", "primary_action": "dialogue_state_query",
     "capability_ids": ["dialogue_state_query", "self_awareness"], "status": "available"},
)

#: 26 行表（intent → row；只读快照副本）
INTENT_CAPABILITY_TABLE: dict[str, dict[str, Any]] = {
    _r["intent"]: dict(_r) for _r in _INTENT_CAPABILITY_ROWS
}
INTENT_CAPABILITY_ROWS = _INTENT_CAPABILITY_ROWS
_TABLE = INTENT_CAPABILITY_TABLE

UNSUPPORTED_ROW: dict[str, Any] = {
    "intent": "", "route_key_8": "", "primary_action": "none",
    "capability_ids": [], "status": "unsupported",
}


def lookup(intent: Any) -> dict[str, Any]:
    """★493.434：查询意图能力行；未命中或 status != available 一律返回 status=unsupported。"""
    _it = "" if intent is None else str(intent)
    _row = _TABLE.get(_it)
    if _row is None:
        _out = dict(UNSUPPORTED_ROW)
        _out["intent"] = _it
        _out["capability_ids"] = []
        return _out
    _out = dict(_row)
    _out["capability_ids"] = list(_row.get("capability_ids") or [])
    if _out.get("status") != "available":
        _out["status"] = "unsupported"
    return _out


def is_supported(intent: Any) -> bool:
    """便捷判定：仅 status==available 的已登记意图为 True。"""
    return lookup(intent).get("status") == "available"
