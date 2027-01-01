"""LLM 调用全程留存管道 · 数据结构与存储层（主线第40批 T1 / P0-254）。

背景
----
第三方评估实测：框架累计 **2103 次**大模型调用，而落盘的"输入-输出对"仅约 50 条
（留存率 **2.4%**）→ 内在模型（意图分类器 / 响应预测器 / 补丁质量评估器 …）全部
"没有米下锅"。本模块提供一条**低侵入、可灰度、可隔离**的留存管道。

职责边界
--------
* 本模块**只负责**：数据规范化 → 脱敏 → 截断 → JSONL 追加落盘 → 滚窗清理。
* 本模块**不负责**：判断 origin（由调用方显式传入，见 ``ORIGINS``）、不发起任何
  LLM 调用、不做任何业务决策。
* 任何异常都**不得**向调用方抛出（记录器故障绝不能影响主推理流程）。

存储
----
``<LLM_TRACE_DIR>/calls_YYYYMMDD.jsonl``，每行一条 JSON（UTF-8, ensure_ascii=False）。
追加写入由进程内 ``threading.Lock`` 串行化（框架为多线程环境）。
回填反馈写入 ``<LLM_TRACE_DIR>/feedback_YYYYMMDD.jsonl``（追加不可改行 → 旁路文件）。

灰度
----
* ``ENABLE_LLM_CALL_RECORDER``（默认 True）：总开关，关闭时 ``record`` 直接返回 None
  且**零 IO**（连目录都不创建）。
* ``LLM_TRACE_DIR`` / ``LLM_TRACE_RETENTION_DAYS`` / ``LLM_TRACE_MAX_TEXT_LEN`` /
  ``LLM_TRACE_SANITIZE``：目录、滚窗天数、单字段截断、脱敏。
* 构造参数 ``base_dir`` 可注入 → 测试写临时目录，**绝不碰生产 data/**。
"""
from __future__ import annotations

import datetime
import datetime as _dt
import functools
import hashlib
import json
import os
import re
import threading
import time
import uuid
from typing import Any

from nucleus._silent_except import silent_exc
from nucleus.drop_tracker import note_drop

from nucleus.logger import get_module_logger  # ★340刀4：取数行留痕


try:  # ★190刀1：接入 188刀4 内在模型产出判据（防御性兜底，避免导入环）
    from nucleus.llm.model_self_updater import is_internal_model_output as _is_internal_model_output
except Exception as _imp_e:  # pragma: no cover
    silent_exc(_imp_e, where="nucleus.llm.call_recorder::import is_internal_model_output", level="debug")
    _is_internal_model_output = None  # 兜底：判据不可用时退化为仅 origin 排除

# ★340批刀4：模块日志器（`[340预算]` 取数行落 logs/pulse.log；文件 handler 级别
#   默认 DEBUG ⇒ 该行可 grep，不新增控制台噪声）。
_module_logger = get_module_logger("CallRecorder")

# ---------------------------------------------------------------------------
# 常量：origin（四类调用来源，由调用方显式传入，本模块不做猜测）
# ---------------------------------------------------------------------------
ORIGIN_USER_QUERY = "user_query"          # 对话入口（用户提问）
ORIGIN_SYSTEM_INTERNAL = "system_internal"  # 系统内部（自检 / 监控 / 后台学习）
ORIGIN_EVOLUTION_TASK = "evolution_task"  # 自主进化循环
ORIGIN_DIGESTION = "digestion"            # 知识消化
ORIGINS = (ORIGIN_USER_QUERY, ORIGIN_SYSTEM_INTERNAL,
           ORIGIN_EVOLUTION_TASK, ORIGIN_DIGESTION)

#: caller 名（PulseLung 既有口径）→ origin 的**建议**映射（调用方仍可显式覆盖）。
ORIGIN_ALIASES = {
    "user_dialog": ORIGIN_USER_QUERY,
    "background_learning": ORIGIN_SYSTEM_INTERNAL,
    "evolution": ORIGIN_EVOLUTION_TASK,
    "digestion": ORIGIN_DIGESTION,
}

# ---------------------------------------------------------------------------
# 常量：status
# ---------------------------------------------------------------------------
STATUS_SUCCESS = "success"
STATUS_FAILED = "failed"
STATUS_TIMEOUT = "timeout"
STATUSES = (STATUS_SUCCESS, STATUS_FAILED, STATUS_TIMEOUT)

# ---------------------------------------------------------------------------
# 常量：字段默认值（★主线第44批 T1 / P1-285 + P1-286）
# ---------------------------------------------------------------------------
#: ``prompt_version`` 缺省标记 —— 调用方未显式传版本号时写入该值，
#: 便于事后排查「哪次调用没带版本」。此前该字段恒为空串 → 无法按版本归因。
DEFAULT_PROMPT_VERSION = "unknown"

#: 失败记录缺省说明 —— 渠道未给出异常细节时写入。
#: 此前 ``status != success`` 的记录 ``error`` 恒空（111/111）→ 失败不可诊断。
DEFAULT_FAILED_ERROR = "(no error detail)"

#: ``error`` 字段默认截断长度（字符）—— 异常瀑布文本可能极长，需有上界。
DEFAULT_ERROR_MAX_LEN = 500

#: 脱敏模式（凭证 / 密钥）。★保守优先：只替换"明显像密钥"的片段，
#: 宁可漏掉个别变体，也不误伤正常问答文本。
_SANITIZE_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9_\-]{12,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9\-._~+/]{12,}=*"),
    re.compile(r"(?i)\b(?:api[_-]?key|apikey|access[_-]?key|secret|password)"
               r"\b\s*[:=]\s*[\"']?[A-Za-z0-9\-._/+=]{8,}"),
)
_SANITIZE_REPLACEMENT = "***"

# ★493.471 A200 WP4：LLM_TRACE 隐私边界（总门默认关；关时旧行为逐字不变）
_M49471_PII_DEFAULT_PATTERNS = (
    ("email", r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", "[PII:EMAIL]"),
    ("id_card", r"(?<!\d)\d{17}[\dXx](?!\d)", "[PII:ID_CARD]"),
    ("phone", r"(?<!\d)1[3-9]\d{9}(?!\d)", "[PII:PHONE]"),
    ("phone_landline", r"(?<!\d)0\d{2,3}[-\s]?\d{7,8}(?!\d)", "[PII:PHONE]"),
    ("name", r"(?:我叫|我的名字(?:是|叫)|姓名\s*[:：]?\s*|名字\s*[:：]?\s*|叫我)"
             r"[\u4e00-\u9fa5A-Za-z·]{2,6}", "[PII:NAME]"),
)


def _m49471_privacy_gate_on() -> bool:
    """★493.471 WP4：LLM_TRACE 隐私总门（默认关）。"""
    return bool(_cfg("M49471_LLM_TRACE_PRIVACY", False))


def _m49471_pii_rules() -> list:
    """规则配置化：`M49471_LLM_TRACE_PII_PATTERNS=None` 用默认（邮箱/证件/电话/姓名）。"""
    _raw = _cfg("M49471_LLM_TRACE_PII_PATTERNS", None)
    if _raw is None:
        _items = list(_M49471_PII_DEFAULT_PATTERNS)
    elif isinstance(_raw, (list, tuple)):
        _items = list(_raw)
    else:
        _items = []
    _rules: list = []
    for _it in _items:
        try:
            if isinstance(_it, dict):
                _pat = _it.get("pattern", _it.get("regex"))
                _rep = _it.get("replacement", "[PII]")
            elif isinstance(_it, (list, tuple)):
                if len(_it) >= 3:
                    _pat, _rep = _it[1], _it[2]
                elif len(_it) == 2:
                    _pat, _rep = _it[0], _it[1]
                else:
                    continue
            else:
                _pat, _rep = _it, "[PII]"
            if not _pat:
                continue
            _rules.append((re.compile(str(_pat)), str(_rep)))
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="call_recorder._m49471_pii_rules", level="debug")
    return _rules


def _m49471_apply_pii(text: str) -> str:
    _s = text
    for _rx, _rep in _m49471_pii_rules():
        try:
            _s = _rx.sub(_rep, _s)
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="call_recorder._m49471_apply_pii", level="debug")
    return _s


def _cfg(name: str, default: Any) -> Any:
    """读取 config 项（config 不可用时按默认值，绝不抛出）。"""
    try:
        import config
        return getattr(config, name, default)
    except Exception as _e177:
        silent_exc(_e177, where="nucleus/llm/call_recorder.py::_cfg.115", level="debug")
        return default


def _in_test_env() -> bool:
    """是否处于 pytest 环境（用于**拒写生产目录**，见 `record` 的守卫）。"""
    try:
        import sys as _sys
        return ("pytest" in _sys.modules) or bool(os.environ.get("PYTEST_CURRENT_TEST"))
    except Exception as e:
        silent_exc(e, where="nucleus.llm.call_recorder::_in_test_env L108", level="debug")
        return False


def _is_production_trace_dir(path: str) -> bool:
    """路径是否位于项目 `data/` 生产数据区（默认追踪目录即在此）。"""
    try:
        _p = os.path.abspath(path).replace("\\", "/").lower()
        _root = os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__)))).replace("\\", "/").lower()
        return _p.startswith(_root + "/data/")
    except Exception as e:
        silent_exc(e, where="nucleus.llm.call_recorder::_is_production_trace_dir L119", level="debug")
        return True


def sanitize_text(text: Any) -> str:
    """脱敏：剔除凭证 / 密钥模式（★493.471 WP4 总门开时扩展 PII 脱敏）。"""
    if text is None:
        return ""
    _s = text if isinstance(text, str) else str(text)
    for _p in _SANITIZE_PATTERNS:
        _s = _p.sub(_SANITIZE_REPLACEMENT, _s)
    if _m49471_privacy_gate_on():
        _s = _m49471_apply_pii(_s)
    return _s


def _truncate(text: str, limit: int) -> str:
    """截断（``limit <= 0`` 表示不限）。保留尾部标记便于事后察觉。"""
    if limit and limit > 0 and len(text) > limit:
        return text[:limit] + "...[truncated %d]" % (len(text) - limit)
    return text


def format_error(exc: Any, limit: int | None = None) -> str:
    """把异常 / 任意错误对象规范化为 ``"类型: 消息"`` 文本并截断。

    ★第44批 T1（P1-286）：``failed`` 记录的 ``error`` 字段此前**全空**
    （实测 111/111），失败不可诊断、反复无效重试。统一从本入口生成，
    保证「异常类型 + 异常消息」两段都在，且长度有上界（默认 500 字符）。

    异常对象以外的入参（字符串/None）也安全处理；输出恒为已脱敏文本。
    """
    if exc is None:
        return ""
    if isinstance(exc, BaseException):
        _txt = f"{type(exc).__name__}: {exc}"
    else:
        _txt = str(exc)
    _lim = DEFAULT_ERROR_MAX_LEN if limit is None else int(limit)
    if _lim > 0 and len(_txt) > _lim:
        _txt = _txt[:_lim]
    return sanitize_text(_txt)


def _m94_normalize_usage(usage: Any) -> dict[str, int] | None:  # _m94_extract_usage_marker
    """★第94批 T-94b：归一化 token 用量字典（留存 schema 的 ``usage`` 字段）。

    兼容上游两种形态：完整三值 / 仅含其中一部分（缺 ``total_tokens`` 时用前两者
    补齐）。非 dict / 三值全零 / 非数值 → 返回 ``None``（**不写假数据**）。

    ★向后兼容：本函数只产出**新字段** ``usage``；``tokens`` 的取值优先级为
    「显式传入的 tokens > usage.total_tokens」，故显式传参的既有调用方不受影响。
    """
    if not isinstance(usage, dict):
        return None

    def _num(_v: Any) -> int | None:
        if isinstance(_v, bool) or not isinstance(_v, (int, float)):
            return None
        _i = int(_v)
        return _i if _i >= 0 else None

    _pi = _num(usage.get("prompt_tokens"))
    _ci = _num(usage.get("completion_tokens"))
    _ti = _num(usage.get("total_tokens"))
    if _ti is None:
        if _pi is None and _ci is None:
            return None
        _ti = (_pi or 0) + (_ci or 0)
    if _ti <= 0 and not (_pi or 0) and not (_ci or 0):
        return None
    return {"prompt_tokens": _pi or 0, "completion_tokens": _ci or 0,
            "total_tokens": _ti}


def _m343_price_state(model: str) -> dict:
    """★343刀3：单价查询的**四态**结果（把「免费」与「未定价」分开）。

    改前只有「有价 / 没价」两态，`price<=0` 一律当没价 ⇒ glm-4-flash 的
    官方免费档（0.0）被读成未定价，7452 次调用零记账（实测）。

    Returns:
        `{"state": <state>, "price": float|None, "in_table": bool}`
        state ∈ `no_model` / `table_missing` / `free` / `priced` / `unpriced`
          · no_model      —— model 空串（调用侧没透传）⇒ 另一类缺口
          · table_missing —— 单价表本身不可用
          · free          —— 命中且 price == 0.0 ⇒ **合法零价**（但 cost 仍记 None：
                              0 元计费等价于没记账，只做**计数**不制造虚假覆盖）
          · priced        —— 命中且 price > 0
          · unpriced      —— 命中但值为 None，或压根未命中
    """
    if not model:
        return {"state": "no_model", "price": None, "in_table": False,
                "label": "NO_MODEL"}
    _tbl = _cfg("EVOLUTION_LLM_PRICE_TABLE", None)
    if not isinstance(_tbl, dict):
        return {"state": "table_missing", "price": None, "in_table": False,
                "label": "TABLE_MISSING"}
    _hit = str(model) in _tbl
    # ★343 实测教训（m340 用例抓到的真缺陷）：本函数第一版**自己又读了一遍表**，
    #   与 `_m340_price_of` 构成第二个取价点 ⇒ 违反"单价单一出口"（340刀4）。
    #   四态只是**分类**，取价必须走唯一出口。
    _p = _m340_price_of(model)
    if _p is None:
        return {"state": "unpriced", "price": None, "in_table": _hit,
                "label": "UNPRICED"}
    _f = float(_p)
    if _f < 0:
        return {"state": "unpriced", "price": None, "in_table": _hit,
                "label": "UNPRICED"}
    if _f == 0.0:
        return {"state": "free", "price": 0.0, "in_table": True,
                "label": "FREE_ZERO"}
    return {"state": "priced", "price": _f, "in_table": True,
            "label": "PRICED"}


def _m340_price_of(model: str) -> float | None:
    """★340批刀4：单价取数**唯一出口**（¥ / 1K tokens）。

    为什么单独抽一层：`_compute_cost_estimate` 原先**自己**读一次
    `EVOLUTION_LLM_PRICE_TABLE`；日后若别处也要报价（日报、预算快照、
    回算），就会出现"同一 model 两处取到不同单价" ⇒ 账不可复算。
    现在**全库报价只走这一个函数**，`_compute_cost_estimate` 改为委派。

    · 未配置单价表 / model 空 / 非数值单价 ⇒ `None`（**绝不猜价**，第93批设计）。
    """
    if not model:
        return None
    _tbl = _cfg("EVOLUTION_LLM_PRICE_TABLE", None) or {}
    if not isinstance(_tbl, dict):
        return None
    _p = _tbl.get(str(model))
    if isinstance(_p, bool) or not isinstance(_p, (int, float)):
        return None
    return float(_p)


def m49470_budget_health(path: str | None = None,
                         project_root: str | None = None) -> dict:
    """★493.470 A200 WP1：进化预算健康摘要（纯读 additive 块，供 health_snapshot）。"""
    try:
        from nucleus.evolution.evolution_budget import budget_state as _bs
        _st = _bs(path=path, project_root=project_root) or {}
    except Exception as _e:
        silent_exc(_e, where="call_recorder::m49470_budget_health", level="debug")
        return {"available": False, "error": f"{type(_e).__name__}: {_e}"}
    return {
        "available": True,
        "day_key": _st.get("day_key"),
        "day_used": _st.get("day_used"),
        "day_limit": _st.get("day_limit"),
        "tripped": _st.get("tripped"),
        "calls_all": _st.get("calls_all"),
        "calls_unpriced": _st.get("calls_unpriced"),
        "calls_unpriced_ratio": _st.get("calls_unpriced_ratio"),
        "calls_unpriced_alert": _st.get("calls_unpriced_alert"),
        "unpriced_models": _st.get("unpriced_models"),
        "unpriced_model_list": _st.get("unpriced_model_list"),
    }


def _m343_basis_of(model: str, tokens: int) -> str:
    """本次调用的**计价归因档**（只分类，不改金额语义）。

    取值与含义（用于 coverage / `calls_unpriced` / 留痕归因）：
      · `priced`      —— 有正单价且有用量 ⇒ 有金额可记
      · `no_tokens`   —— 有正单价但没拿到 tokens ⇒ 无法算钱（另一类缺口）
      · `free_zero`   —— 表内单价 = 0.0（官方免费 / 本地自托管）⇒ **0 元不计费**
      · `unpriced`    —— 键缺失或值 None ⇒ 未定价（不猜价）
      · `no_model`    —— model 空串（调用侧没透传）
      · `table_missing` —— 单价表不可用
    ★`free_zero` 与 `unpriced` **都进 `calls_unpriced`**（任务书口径：
      "0 单价/未定价调用的计数不计费"），但保留分项以便审计区分。
    """
    _st = _m343_price_state(model)
    _s = _st["state"]
    if _s == "free":
        return "free_zero"
    if _s == "priced":
        _tok = tokens if (isinstance(tokens, (int, float))
                          and not isinstance(tokens, bool)) else 0
        return "priced" if _tok > 0 else "no_tokens"
    return _s


def _compute_cost_estimate(model: str, tokens: int) -> float | None:  # _m170_cost
    """★第170批 C9（进化费用追踪下半）：按「模型 × tokens → 费用」估算单次调用费用。

    口径（星轨裁定 + 第93批设计）：单价取自 ``config.EVOLUTION_LLM_PRICE_TABLE``
    （模型名 → ¥/1K tokens）。仅当以下条件**全部满足**才返回数值，否则返回 ``None``：

    * 总开关 ``ENABLE_EVOLUTION_COST_ESTIMATE`` 为 True；
    * 单价表命中该 ``model``；
    * 单价与用量均为合法正数。

    未配置单价 / 模型未知时**绝不猜价**（`cost_estimate=None`），与第93批设计
    「cost_estimate 仅当显式配置单价时写入；未配置则缺省 null（不猜）」一致。
    单价表单位：¥ / 1K tokens → 费用 = 单价 × tokens / 1000。

    ★零 try/except（与 ``_m94_normalize_usage`` 同范式）：避免新增静默 except
    handler 触发 cw2 门禁；所有异常分支用显式类型判断兜底。
    """
    if not _cfg("ENABLE_EVOLUTION_COST_ESTIMATE", True):
        return None
    # ★343刀3（任务书更新版·烛微342 §0-5 根因修正）：
    #   计费语义**一字不改** —— `_price <= 0` 仍然返回 None。
    #   为什么不改成 0.0：0 元钱的"计费"在预算账上等价于没记账（used 不涨），
    #   却会让人误以为"免费渠道已被约束"，等于制造虚假成本/虚假覆盖。
    #   正确做法是把"0 单价/未定价"变成**计数**（`calls_unpriced`），
    #   让空转量可观测 —— 见 `_m343_basis_of` 与 evolution_budget.coverage。
    #   四态取价只用于**分类归因**，不参与金额计算。
    # ★单价必须走**唯一出口** `_m340_price_of`（340刀4 的设计，m340 用例守门）：
    #   四态分类（free/unpriced）不参与金额计算，只在 `_m343_basis_of` 里做归因。
    _price = _m340_price_of(model)
    _tok = tokens if (isinstance(tokens, (int, float))
                      and not isinstance(tokens, bool)) else 0
    if _price is None or _price <= 0 or _tok <= 0:
        return None
    return round(_price * _tok / 1000.0, 6)


# ---------------------------------------------------------------------------
# ★352追补项5：每日 Tokens 汇总（分渠道/分模型/免费 vs 付费）
# ---------------------------------------------------------------------------
DAILY_TOKENS_SCHEMA = "daily_tokens/352b.v1"
_DAILY_FILE_NAME = "daily_tokens.json"
_M352B_DEFAULT_PAID = frozenset({"deepseek"})
_M352B_DEFAULT_ALERT = 1000000


def _m352b_paid_channels() -> frozenset:
    """付费渠道集合。**单一来源 = `config.PAID_CHANNELS`**；取不到才用内置默认。

    为什么不硬编码：将来加付费渠道（如某免费额度用完转收费）只改 config 一处，
    统计口径自动跟上。取不到 config 时不抛，退回默认集并留痕。
    """
    try:
        import config as _cfg_mod
        _v = getattr(_cfg_mod, "PAID_CHANNELS", None)
        if _v:
            return frozenset(str(_x) for _x in _v)
    except Exception as e:
        silent_exc(e, where="call_recorder::_m352b_paid_channels", level="debug")
    return _M352B_DEFAULT_PAID


def _m418_replace(tmp: str, dst: str) -> bool:
    """★418刀3⑥：Windows 原子替换重试（WinError 5/32/33 ⇒ 退避重试）。"""
    try:
        from utils.atomic_io import replace_with_retry as _r
        return bool(_r(tmp, dst))
    except Exception as e:
        silent_exc(e, where="call_recorder::_m418_replace", level="debug")
        return False


def _m352b_alert_threshold() -> int:
    """每日付费 tokens 告警阈值（单一来源 `config.DAILY_PAID_TOKEN_ALERT`）。"""
    try:
        import config as _cfg_mod
        return int(getattr(_cfg_mod, "DAILY_PAID_TOKEN_ALERT", _M352B_DEFAULT_ALERT)
                   or _M352B_DEFAULT_ALERT)
    except Exception as e:
        silent_exc(e, where="call_recorder::_m352b_alert_threshold", level="debug")
        return _M352B_DEFAULT_ALERT


def _m352b_empty_day(day: str) -> dict:
    """当日汇总的空骨架（键序固定，便于人读与对差）。"""
    return {
        "schema": DAILY_TOKENS_SCHEMA,
        "date": day,
        "calls": 0,
        "total_tokens": 0,
        "by_channel": {},
        "by_model": {},
        "paid_tokens": 0,
        "free_tokens": 0,
        "free_by_model": {},
        # ★360刀0-3：付费侧**按模型**分布 —— 告警行要能回答"是哪个模型在烧钱"
        #   （v4-pro 1.09 亿 tokens 事故的核心诉求：先看见，再定位）。
        "paid_by_model": {},
        "alerted": False,
        "updated_at": "",
    }


#: ★375刀10：限流的**显式标记表**（铁律153：不在"理由字符串里随手找关键字"，
#:   而是声明一张表、逐项比对；表变了判据行为跟着变，可 review）。
_RATE_LIMIT_MARKERS = ("429", "too many requests", "rate limit", "rate_limit",
                       "ratelimit", "throttl", "限流", "请求过于频繁")

#: ★375刀10：**渠道族**。票面说的「zhipu 占比」指这一族，不是单指 p4 兜底渠道
#:   `zhipu`。实测 2026-10-27 当日 `by_channel` 是
#:   `zhipu-47-flash 33 / bailian-qwen-plus 43 / unknown 4` —— **`zhipu` 一条都没有**
#:   ⇒ 只认 `"zhipu"` 这个 key，判据对现网永远 `undecidable`（写了但判不了）。
#:   族表是**显式全集**（渠道名来自 config targets，可枚举）；族外同前缀渠道仍然
#:   计入但单列到 `unknown`，让「族表过期」可见，而不是悄悄漏算。
CHANNEL_FAMILIES: dict = {
    "zhipu": ("zhipu", "zhipu-47-flash"),
    "siliconflow": ("siliconflow-qwen2-7b",),
    "modelscope": ("modelscope",),
}


def _m375_is_rate_limit(rec: dict) -> bool:
    """这条调用是否被**限流**（429）。

    只看 `status` / `error` 两个字段 —— `status` 是枚举
    （success / failed / timeout），429 这个事实只体现在 `error` 文本里
    （适配器把 HTTP 状态写进去）。

    **判的是"有没有发生限流"，不是"服务端可不可用"**：两者不进同一个计数
    （限流是容量信号，失败是质量信号，混在一起就分不清该扩容还是该修）。
    """
    _st = str((rec or {}).get("status") or "").lower()
    _er = str((rec or {}).get("error") or "").lower()
    for _mk in _RATE_LIMIT_MARKERS:
        if _mk in _st or _mk in _er:
            return True
    return False


def _m375_family_calls(by_channel: dict, family: str) -> dict:
    """把 `by_channel` 里**同一族**的渠道聚合起来（calls / failed / rate_limit）。

    Returns:
        {calls, failed, rate_limit, members, unknown}
        `members` = 命中的族内渠道名；`unknown` = 同前缀但不在族表里的渠道名
        （**已计入**，只是单列出来让族表过期可见）。
    """
    _names = CHANNEL_FAMILIES.get(family) or ()
    _agg = {"calls": 0, "failed": 0, "rate_limit": 0,
            "members": [], "unknown": []}
    for _k, _v in (by_channel or {}).items():
        if not isinstance(_v, dict):
            continue
        if _k in _names:
            _agg["members"].append(str(_k))
        elif str(_k).startswith(str(family)):
            _agg["unknown"].append(str(_k))
        else:
            continue
        _agg["calls"] += int(_v.get("calls") or 0)
        _agg["failed"] += int(_v.get("failed") or 0)
        _agg["rate_limit"] += int(_v.get("rate_limit") or 0)
    return _agg


def _m352b_accumulate(prev: dict, rec: dict, day: str,
                      paid_channels=None) -> dict:
    """把**一条**调用记录累进当日汇总。**纯函数**（不改入参，返回新 dict）。

    Args:
        prev: 上次落盘的汇总（可为空 dict 或昨日数据）。
        rec: 一条调用记录（用 ``channel`` / ``model`` / ``tokens`` / ``ts``）。
        day: 本条的日期串 ``YYYY-MM-DD``。
        paid_channels: 付费渠道集合；``None`` ⇒ 取 config 单一来源。

    Returns:
        新汇总 dict。**日期与 prev 不同就整体重置**（当日滚动语义）。
    """
    _paid = (frozenset(paid_channels) if paid_channels is not None
             else _m352b_paid_channels())
    # 深拷贝：汇总只有几层标量/小 dict，用 json 往返最省事且不会漏嵌套
    try:
        out = json.loads(json.dumps(prev or {}, ensure_ascii=False))
    except Exception as e:
        silent_exc(e, where="call_recorder::_m352b_accumulate 深拷贝", level="debug")
        out = {}
    if not isinstance(out, dict) or out.get("date") != day:
        out = _m352b_empty_day(day)

    _ch = str(rec.get("channel") or "") or "unknown"
    _md = str(rec.get("model") or "") or "unknown"
    try:
        _tk = int(rec.get("tokens") or 0)
    except (TypeError, ValueError) as e:
        silent_exc(e, where="call_recorder::_m352b_accumulate tokens 非数值", level="debug")
        _tk = 0

    # ★375刀10：本条的错误面（给 `by_channel` 用；`by_model` 不加 ——
    #   限流/失败是**渠道**属性，不是模型属性，加进模型桶只会让两处口径打架）。
    _m375_ok = (str(rec.get("status") or "").lower() == STATUS_SUCCESS)
    _m375_429 = _m375_is_rate_limit(rec)

    out["calls"] = int(out.get("calls") or 0) + 1
    out["total_tokens"] = int(out.get("total_tokens") or 0) + _tk
    for _key, _name in (("by_channel", _ch), ("by_model", _md)):
        _bucket = out.get(_key)
        if not isinstance(_bucket, dict):
            _bucket = {}
            out[_key] = _bucket
        _cell = _bucket.get(_name)
        if not isinstance(_cell, dict):
            _cell = {"calls": 0, "tokens": 0}
        _cell["calls"] = int(_cell.get("calls") or 0) + 1
        _cell["tokens"] = int(_cell.get("tokens") or 0) + _tk
        # ★375刀10：渠道错误面计数。此前 `by_channel` 只有 {calls, tokens}，
        #   于是下游两处判据**写了也走不通**：
        #     · `evaluate_pool_expansion` 读 rate_limit ⇒ 字段不存在 ⇒ 恒 0
        #       ⇒ 千帆判据永远 "defer"；
        #     · `read_daily_tokens_report` 的第四维「429/健康度」无数据可判。
        #   缺这两个计数，判据就只是文案。
        if _key == "by_channel":
            _cell["failed"] = int(_cell.get("failed") or 0) + (0 if _m375_ok else 1)
            _cell["rate_limit"] = (int(_cell.get("rate_limit") or 0)
                                   + (1 if _m375_429 else 0))
        _bucket[_name] = _cell

    if _ch in _paid:
        out["paid_tokens"] = int(out.get("paid_tokens") or 0) + _tk
        # ★360刀0-3：付费侧按模型分桶（与 free_by_model 对称）
        _pb = out.get("paid_by_model")
        if not isinstance(_pb, dict):
            _pb = {}
            out["paid_by_model"] = _pb
        _pc = _pb.get(_md)
        if not isinstance(_pc, dict):
            _pc = {"calls": 0, "tokens": 0}
        _pc["calls"] = int(_pc.get("calls") or 0) + 1
        _pc["tokens"] = int(_pc.get("tokens") or 0) + _tk
        _pb[_md] = _pc
    else:
        out["free_tokens"] = int(out.get("free_tokens") or 0) + _tk
        # ★356刀7：免费链**按模型**单独计数。
        #   为什么不能复用 `by_model`：它把免费与付费渠道的同名模型混在一个桶里，
        #   而"免费额度还剩多少"必须只看免费侧——混桶会让余量判断失去分母。
        _fb = out.get("free_by_model")
        if not isinstance(_fb, dict):
            _fb = {}
            out["free_by_model"] = _fb
        _fc = _fb.get(_md)
        if not isinstance(_fc, dict):
            _fc = {"calls": 0, "tokens": 0}
        _fc["calls"] = int(_fc.get("calls") or 0) + 1
        _fc["tokens"] = int(_fc.get("tokens") or 0) + _tk
        _fb[_md] = _fc

    _ts = rec.get("ts")
    try:
        _dts = float(_ts) if _ts is not None else time.time()
        out["updated_at"] = _dt.datetime.fromtimestamp(_dts).isoformat(timespec="seconds")
    except (TypeError, ValueError, OSError) as e:
        silent_exc(e, where="call_recorder::_m352b_accumulate 时间戳", level="debug")
        out["updated_at"] = ""
    return out


def build_training_pair(rec: dict) -> dict | None:
    """★188刀4：把一条已留存的调用对（prompt/response）转为可训数据（input/output）。
    仅成功且含输入/输出的调用可转；失败/空响应不转。不建向量、不接微调管道。"""
    if not isinstance(rec, dict):
        return None
    # ★190刀1：188刀4剔除判据缺口修复 —— 系统内部调用（自检/监控/后台学习）
    #   及内在模型自身产出，一律不物化入训练集（防自我蒸馏退化螺旋，P1-256）。
    #   依据：烛微§1.2 头号审计发现 call_recorder 此前未接入 is_internal_model_output 判据。
    if rec.get("origin") == ORIGIN_SYSTEM_INTERNAL:
        return None
    if _is_internal_model_output is not None and _is_internal_model_output(rec):
        return None
    if rec.get("status") != STATUS_SUCCESS:
        return None
    _inp = (rec.get("prompt") or "").strip()
    _out = (rec.get("response") or "").strip()
    if not _inp or not _out:
        return None
    return {
        "trace_id": rec.get("trace_id"),
        "ts": rec.get("ts"),
        "origin": rec.get("origin"),
        "model": rec.get("model"),
        "input": _inp,
        "output": _out,
        "prompt_version": rec.get("prompt_version"),
        "channel": rec.get("channel"),
    }


def convert_calls_to_training_pairs(src_path: str, out_path: str) -> int:
    """★188刀4：批量把已有 calls JSONL 转可训数据落盘（不建向量、不接微调）。
    返回转换条数；best-effort，异常静默计数失败。用于把历史调用对沉淀为训练素材，
    使'转化率'可测。"""
    _n = 0
    try:
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        with open(src_path, "r", encoding="utf-8") as _sf,              open(out_path, "a", encoding="utf-8") as _of:
            for _line in _sf:
                _line = _line.strip()
                if not _line:
                    continue
                try:
                    _rec = json.loads(_line)
                except Exception as _m360e:
                    # ★360刀3：训练样本静默丢失 ⇒ 转化率分母虚高
                    note_drop("call_recorder.convert_calls_to_training_pairs",
                              "bad_line", "%s" % _m360e)
                    continue
                _pair = build_training_pair(_rec)
                if _pair is None:
                    note_drop("call_recorder.convert_calls_to_training_pairs",
                              "pair_none")
                    continue
                _of.write(json.dumps(_pair, ensure_ascii=False, default=str) + "\n")
                _n += 1
    except Exception as e:
        silent_exc(e, where="nucleus.llm.call_recorder::convert_calls_to_training_pairs", level="debug")
    return _n


class LLMCallRecorder:
    """LLM 调用对留存器（JSONL 追加写 + 滚窗清理）。

    线程安全：实例内持有一把 ``threading.Lock``；框架为多线程环境，
    追加写必须串行化，避免 JSONL 行交错。
    """

    def __init__(self, base_dir: str | None = None) -> None:
        self._lock = threading.Lock()
        #: 注入目录优先（测试隔离）；否则读 config，再退默认相对路径
        self._base_dir_override = base_dir
        self._written = 0
        self._failed = 0
        # ★188刀4：训练对物化计数（影子通道）
        self._materialized = 0
        self._materialized_failed = 0
        self._last_rotate_day = ""
        # ★493.475 D2b：最近一次清理审计（只含文件数/字节/dry-run 标记，不含全文/PII）
        self._m49474_last_cleanup_audit: dict = {}
        # ★493.471 WP4：隐私总门开且 MATERIALIZE False 时的抑制计数（审计元数据）
        self._materialized_suppressed = 0
        self._last_suppressed_pair_meta: dict = {}
        self._m49471_sanitize_off_warned = False

    # ------------------------------------------------------------------
    # 配置读取
    # ------------------------------------------------------------------
    def enabled(self) -> bool:
        return bool(_cfg("ENABLE_LLM_CALL_RECORDER", True))

    def base_dir(self) -> str:
        """落盘根目录（绝对路径）。注入 > config(相对项目根) > 默认。"""
        if self._base_dir_override:
            return self._base_dir_override
        _rel = str(_cfg("LLM_TRACE_DIR", "data/llm_traces") or "data/llm_traces")
        if os.path.isabs(_rel):
            return _rel
        _root = os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))))
        return os.path.join(_root, _rel.replace("/", os.sep))

    def max_text_len(self) -> int:
        try:
            return int(_cfg("LLM_TRACE_MAX_TEXT_LEN", 8000) or 0)
        except Exception as e:
            silent_exc(e, where="nucleus.llm.call_recorder::max_text_len L227", level="debug")
            return 8000

    def retention_days(self) -> int:
        try:
            _base = int(_cfg("LLM_TRACE_RETENTION_DAYS", 90) or 0)
        except Exception as e:
            silent_exc(e, where="nucleus.llm.call_recorder::retention_days L233", level="debug")
            _base = 90
        try:
            if _m49471_privacy_gate_on():
                _ov = int(_cfg("M49471_LLM_TRACE_RETENTION_DAYS_OVERRIDE", 0) or 0)
                if _ov > 0:
                    return _ov
        except Exception as _e_ov:  # noqa: BLE001
            silent_exc(_e_ov, where="call_recorder.retention_days.override", level="debug")
        return _base

    def sanitize_enabled(self) -> bool:
        return bool(_cfg("LLM_TRACE_SANITIZE", True))

    def privacy_gate_enabled(self) -> bool:
        """★493.471 WP4：隐私总门（默认关）。"""
        return _m49471_privacy_gate_on()

    def materialize_pair_enabled(self) -> bool:
        """总门关 ⇒ 旧行为（总是物化）；总门开 ⇒ 读 `ENABLE_LLM_TRACE_MATERIALIZE_PAIR`（默认 False）。"""
        if not _m49471_privacy_gate_on():
            return True
        return bool(_cfg("ENABLE_LLM_TRACE_MATERIALIZE_PAIR", False))

    def _m49471_warn_sanitize_off(self) -> None:
        """`LLM_TRACE_SANITIZE=False` 时显式告警一次，不静默绕过。"""
        if getattr(self, "_m49471_sanitize_off_warned", False):
            return
        self._m49471_sanitize_off_warned = True
        try:
            _module_logger.warning(
                "[493.471][WP4] LLM_TRACE_SANITIZE=False：脱敏被显式关闭"
                "（凭证/密钥与 PII 均不脱敏，原值可能落盘）")
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="call_recorder._m49471_warn_sanitize_off", level="debug")

    def prompt_version_enabled(self) -> bool:
        """「未传版本号 → 标记缺省值」总开关（``ENABLE_LLM_TRACE_PROMPT_VERSION``）。"""
        return bool(_cfg("ENABLE_LLM_TRACE_PROMPT_VERSION", True))

    def default_prompt_version(self) -> str:
        """缺省版本号（``LLM_TRACE_DEFAULT_PROMPT_VERSION``，默认 ``"unknown"``）。"""
        return str(_cfg("LLM_TRACE_DEFAULT_PROMPT_VERSION", DEFAULT_PROMPT_VERSION)
                   or DEFAULT_PROMPT_VERSION)

    def error_capture_enabled(self) -> bool:
        """「失败记录补 error 明细」总开关（``ENABLE_LLM_TRACE_ERROR_CAPTURE``）。"""
        return bool(_cfg("ENABLE_LLM_TRACE_ERROR_CAPTURE", True))

    def error_max_len(self) -> int:
        """``error`` 字段截断长度（``LLM_TRACE_ERROR_MAX_LEN``，默认 500）。"""
        try:
            return int(_cfg("LLM_TRACE_ERROR_MAX_LEN", DEFAULT_ERROR_MAX_LEN) or 0)
        except Exception as _e177:
            silent_exc(_e177, where="nucleus/llm/call_recorder.py::error_max_len.685", level="debug")
            return DEFAULT_ERROR_MAX_LEN

    def _resolve_prompt_version(self, prompt_version: Any) -> str:
        """解析最终写入的 ``prompt_version``（★第44批 T1 / P1-285）。

        * 调用方显式传入 → 原样保留（仅去空白）。
        * 未传 → 写缺省标记 ``"unknown"``，便于事后统计"未标注版本"的比例。
        * 关闭 ``ENABLE_LLM_TRACE_PROMPT_VERSION`` → 完全复现修复前行为（写空串，零回归）。
        """
        try:
            _v = str(prompt_version or "").strip()
            if _v:
                return _v
            if not self.prompt_version_enabled():
                return ""
            return self.default_prompt_version()
        except Exception as e:
            silent_exc(e, where="nucleus.llm.call_recorder::_resolve_prompt_version L273", level="debug")
            return ""

    def _resolve_error(self, error: Any, status: str) -> str:
        """解析最终写入的 ``error`` 字段（★第44批 T1 / P1-286）。

        * 调用方给了明细 → 脱敏 + 按 ``error_max_len`` 截断后保留。
        * 未给明细且状态非 success → 写缺省说明（此前恒为空串 → 失败不可诊断）。
        * 关闭 ``ENABLE_LLM_TRACE_ERROR_CAPTURE`` → 复现修复前行为
          （沿用 ``max_text_len`` 截断、失败不补说明，零回归）。
        """
        try:
            _raw = "" if error is None else (
                error if isinstance(error, str) else str(error))
            _cap = self.error_capture_enabled()
            if not _raw.strip() and str(status) != STATUS_SUCCESS and _cap:
                _raw = DEFAULT_FAILED_ERROR
            if self.sanitize_enabled():
                _raw = sanitize_text(_raw)
            _lim = self.error_max_len() if _cap else self.max_text_len()
            return _truncate(_raw, _lim or 0)
        except Exception as e:
            silent_exc(e, where="nucleus.llm.call_recorder::_resolve_error L294", level="debug")
            return ""

    # ------------------------------------------------------------------
    # 落盘
    # ------------------------------------------------------------------
    def _day_str(self, ts: float) -> str:
        return _dt.datetime.fromtimestamp(ts).strftime("%Y%m%d")

    def _path_for(self, ts: float, prefix: str = "calls") -> str:
        return os.path.join(self.base_dir(),
                            f"{prefix}_{self._day_str(ts)}.jsonl")

    def _prepare_text(self, text: Any) -> str:
        _s = text if isinstance(text, str) else ("" if text is None else str(text))
        if self.sanitize_enabled():
            _s = sanitize_text(_s)
        return _truncate(_s, self.max_text_len())

    def _m49474_trainpair_retention_days(self) -> int:
        """★493.475 D2b：training_pairs_*.jsonl 保留天数（默认 30；<=0 不清理）。"""
        try:
            _d = int(_cfg("M49474_LLM_TRACE_TRAINPAIR_RETENTION_DAYS", 30) or 0)
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="call_recorder._m49474_trainpair_retention_days",
                       level="debug")
            _d = 30
        return _d

    def _m49474_trace_cleanup_dry_run(self) -> bool:
        """★493.475 D2b：训练对清理 dry-run 开关（默认 True：只计数不删）。"""
        try:
            return bool(_cfg("M49474_TRACE_CLEANUP_DRY_RUN", True))
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="call_recorder._m49474_trace_cleanup_dry_run",
                       level="debug")
            return True

    @staticmethod
    def _m49474_safe_size(path: str) -> int:
        try:
            return int(os.path.getsize(path))
        except OSError as _e:  # noqa: BLE001
            silent_exc(_e, where="call_recorder._m49474_safe_size", level="debug")
            return 0

    def _m49474_rotate_calls(self, base_dir: str, now: float, days: int) -> dict:
        """旧 calls_*.jsonl 滚窗分支（行为保持不变，独立异常域不饿死训练对分支）。"""
        _out = {"deleted": 0, "bytes": 0, "failed": 0}
        _cutoff = now - days * 86400.0
        for _fn in os.listdir(base_dir):
            if not _fn.startswith("calls_") or not _fn.endswith(".jsonl"):
                continue
            _fp = os.path.join(base_dir, _fn)
            try:
                if os.path.getmtime(_fp) < _cutoff:
                    _sz = self._m49474_safe_size(_fp)
                    os.remove(_fp)
                    _out["deleted"] += 1
                    _out["bytes"] += _sz
            except OSError as _rm_e:
                _out["failed"] += 1
                silent_exc(_rm_e, where="nucleus.llm.call_recorder::_rotate remove",
                           level="debug")
                continue
        return _out

    def _m49474_rotate_training_pairs(self, base_dir: str, now: float) -> dict:
        """★493.475 D2b：training_pairs_*.jsonl 按 30 天保留；仅总门开+dry_run=False 实删。"""
        _days = self._m49474_trainpair_retention_days()
        _gate = _m49471_privacy_gate_on()
        _dry = self._m49474_trace_cleanup_dry_run()
        _out = {
            "retention_days": _days, "gate": bool(_gate), "dry_run": bool(_dry),
            "candidates": 0, "candidate_bytes": 0,
            "deleted": 0, "deleted_bytes": 0, "failed": 0,
        }
        if _days <= 0:
            return _out
        _cutoff = now - _days * 86400.0
        for _fn in os.listdir(base_dir):
            if not (_fn.startswith("training_pairs_") and _fn.endswith(".jsonl")):
                continue
            _fp = os.path.join(base_dir, _fn)
            try:
                _mtime = os.path.getmtime(_fp)
            except OSError as _mt_e:
                silent_exc(_mt_e, where="call_recorder._m49474_rotate_tp.mtime",
                           level="debug")
                _out["failed"] += 1
                continue
            if _mtime >= _cutoff:
                continue
            _sz = self._m49474_safe_size(_fp)
            _out["candidates"] += 1
            _out["candidate_bytes"] += _sz
            if not _gate or _dry:
                continue
            try:
                os.remove(_fp)
                _out["deleted"] += 1
                _out["deleted_bytes"] += _sz
            except OSError as _rm_e:
                _out["failed"] += 1
                silent_exc(_rm_e, where="call_recorder._m49474_rotate_tp.remove",
                           level="debug")
        return _out

    # ===== ★493.476 WP-F：D2c 元数据 180 天 + 审计账本 + 重试 =====
    _M49474_META_FIELDS = (
        "trace_id", "ts", "origin", "prompt_version", "channel", "model",
        "duration", "tokens", "usage", "cost_estimate", "status", "feedback",
        "correlation_id", "sanitize_enabled",
    )

    def _m49476_meta_enabled(self) -> bool:
        try:
            return bool(_cfg("M49474_LLM_TRACE_META_ENABLED", False))
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="call_recorder._m49476_meta_enabled", level="debug")
            return False

    def _m49476_meta_retention_days(self) -> int:
        try:
            return int(_cfg("M49474_LLM_TRACE_META_RETENTION_DAYS", 180) or 0)
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="call_recorder._m49476_meta_retention_days",
                       level="debug")
            return 180

    def _m49476_meta_dir(self) -> str:
        """元数据目录：必须 realpath 落在 base_dir（data/llm_traces）之下，越界拒绝。"""
        _base = os.path.realpath(self.base_dir())
        try:
            _raw = str(_cfg("M49474_LLM_TRACE_META_DIR",
                            "data/llm_traces/_meta") or "").strip()
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="call_recorder._m49476_meta_dir.cfg", level="debug")
            _raw = "data/llm_traces/_meta"
        if self._base_dir_override is not None and (
                not _raw or _raw.replace("\\", "/") == "data/llm_traces/_meta"):
            _cand = os.path.join(self.base_dir(), "_meta")
        elif not _raw:
            _cand = os.path.join(self.base_dir(), "_meta")
        else:
            if os.path.isabs(_raw):
                _cand = _raw
            else:
                _root = os.path.dirname(os.path.dirname(os.path.dirname(
                    os.path.abspath(__file__))))
                _cand = os.path.join(_root, _raw.replace("/", os.sep))
        _real = os.path.realpath(_cand)
        if not (_real == _base or _real.startswith(_base + os.sep)):
            raise ValueError("meta_dir_out_of_bounds")
        return _real

    def _m49476_ledger_path(self) -> str:
        try:
            _raw = str(_cfg("M49474_CLEANUP_AUDIT_LEDGER",
                            "data/audit/cleanup_ledger.jsonl") or "").strip()
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="call_recorder._m49476_ledger_path.cfg", level="debug")
            _raw = "data/audit/cleanup_ledger.jsonl"
        if os.path.isabs(_raw):
            _p = _raw
        else:
            _root = os.path.dirname(os.path.dirname(os.path.dirname(
                os.path.abspath(__file__))))
            _p = os.path.join(_root, _raw.replace("/", os.sep))
        # 测试隔离：显式 base_dir 注入且未改账本路径时，不写生产账本
        if (self._base_dir_override is not None and _in_test_env()
                and _raw.replace("\\", "/") == "data/audit/cleanup_ledger.jsonl"):
            _p = os.path.join(self.base_dir(), "_audit_ledger.jsonl")
        return _p

    def _m49476_ledger_entries(self) -> list[dict]:
        _p = self._m49476_ledger_path()
        if not os.path.isfile(_p):
            return []
        _out: list[dict] = []
        try:
            with open(_p, encoding="utf-8") as _f:
                for _ln in _f:
                    _s = _ln.strip()
                    if not _s:
                        continue
                    try:
                        _d = json.loads(_s)
                    except (ValueError, TypeError) as _e_lj:
                        silent_exc(_e_lj, where="call_recorder._m49476_ledger_entries.json",
                                   level="debug")
                        continue
                    if isinstance(_d, dict):
                        _out.append(_d)
        except OSError as _e:  # noqa: BLE001
            silent_exc(_e, where="call_recorder._m49476_ledger_entries", level="debug")
        return _out

    def _m49476_ledger_append(self, *, kind: str, file_rel: str, bytes_n: int,
                              lines: int, sha256: str, action: str,
                              status: str, error: str = "", retry: int = 0,
                              entries: list | None = None) -> dict:
        _rec = {
            "ts": time.time(), "kind": str(kind), "file_rel": str(file_rel),
            "bytes": int(bytes_n), "lines": int(lines),
            "sha256": str(sha256), "action": str(action),
            "status": str(status), "error": str(error or "")[:200],
            "retry": int(retry),
        }
        try:
            _entries = entries if entries is not None else self._m49476_ledger_entries()
            if _rec["status"] == "success":
                for _old in _entries:
                    if (isinstance(_old, dict)
                            and _old.get("status") == "success"
                            and str(_old.get("file_rel")) == _rec["file_rel"]
                            and str(_old.get("sha256")) == _rec["sha256"]):
                        return {"appended": False, "record": _rec}
            _p = self._m49476_ledger_path()
            from nucleus.data.atomic_io import atomic_append_line as _aal
            _wr = _aal(_p, json.dumps(_rec, ensure_ascii=False, default=str),
                       fsync=True, explicit=True,
                       component="call_recorder.cleanup_ledger")
            if not getattr(_wr, "ok", False):
                _module_logger.warning(
                    "[493.476][WP-F] 审计账本追加失败（不阻塞主链）: %s",
                    getattr(_wr, "error", "unknown"))
            else:
                if entries is not None:
                    entries.append(_rec)
            return {"appended": bool(getattr(_wr, "ok", False)), "record": _rec}
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="call_recorder._m49476_ledger_append", level="warning")
            return {"appended": False, "record": _rec}

    @staticmethod
    def _m49476_file_info(path: str) -> tuple[str, int, int]:
        _h = hashlib.sha256()
        _lines = 0
        _bytes = 0
        with open(path, "rb") as _f:
            for _raw in _f:
                _lines += 1
                _bytes += len(_raw)
                _h.update(_raw)
        return _h.hexdigest(), _lines, _bytes

    def _m49476_extract_meta_file(self, src: str, meta_dir: str) -> dict:
        """流式抽取元数据到 meta_dir；损坏行/写失败抛异常（调用方保留源+记账 failed）。"""
        _bn = os.path.basename(src)
        _day = _bn[len("calls_"):-len(".jsonl")] if _bn.startswith("calls_") else _bn
        _dst = os.path.join(meta_dir, f"calls_meta_{_day}.jsonl")
        os.makedirs(meta_dir, exist_ok=True)
        _tmp = _dst + f".tmp.{os.getpid()}.{threading.get_ident()}"
        _src_sha = hashlib.sha256()
        _src_lines = 0
        _src_bytes = 0
        try:
            with open(src, "rb") as _in, open(_tmp, "w", encoding="utf-8",
                                              newline="\n") as _out:
                for _raw in _in:
                    _src_lines += 1
                    _src_bytes += len(_raw)
                    _src_sha.update(_raw)
                    _s = _raw.decode("utf-8", errors="replace").strip()
                    if not _s:
                        _out.write("\n")
                        continue
                    _row = json.loads(_s)
                    if not isinstance(_row, dict):
                        raise ValueError("meta_source_line_not_object")
                    _meta = {k: _row[k] for k in self._M49474_META_FIELDS
                             if k in _row}
                    _out.write(json.dumps(_meta, ensure_ascii=False, default=str) + "\n")
                _out.flush()
                os.fsync(_out.fileno())
            # 写后校验：可解析 + 行数 == 源行数
            _check_n = 0
            with open(_tmp, encoding="utf-8") as _chk:
                for _ln in _chk:
                    _check_n += 1
                    if _ln.strip():
                        _d = json.loads(_ln)
                        if not isinstance(_d, dict):
                            raise ValueError("meta_line_not_object")
                        for _bad in ("prompt", "response", "error"):
                            if _bad in _d:
                                raise ValueError("meta_forbidden_field")
            if _check_n != _src_lines:
                raise ValueError(f"meta_line_count_mismatch:{_check_n}!={_src_lines}")
            os.replace(_tmp, _dst)
        except Exception:
            try:
                if os.path.isfile(_tmp):
                    os.remove(_tmp)
            except OSError as _e_rm:  # noqa: BLE001
                silent_exc(_e_rm, where="call_recorder._m49476_extract_meta.cleanup",
                           level="debug")
            raise
        return {"meta_path": _dst, "meta_rel": os.path.join("_meta", os.path.basename(_dst)),
                "lines": _src_lines, "bytes": _src_bytes,
                "src_sha256": _src_sha.hexdigest(), "status": "verified"}

    def _m49476_rotate_calls_meta(self, base_dir: str, now: float,
                                  days: int) -> dict:
        """META_ENABLED=True 的 calls 清理：先 extract+校验→删源；失败保留并记账。"""
        _out = {"deleted": 0, "bytes": 0, "failed": 0,
                "meta_planned": 0, "meta_extracted": 0, "meta_failed": 0,
                "would_delete": 0}
        _dry = self._m49474_trace_cleanup_dry_run()
        _cutoff = now - days * 86400.0
        try:
            _meta_dir = self._m49476_meta_dir()
        except ValueError as _e_md:
            silent_exc(_e_md, where="call_recorder._m49476_rotate_calls_meta.meta_dir",
                       level="warning")
            _out["meta_error"] = "meta_dir_out_of_bounds"
            return _out
        _entries = self._m49476_ledger_entries()
        _attempted: set[str] = set()
        # 先重试历史 failed（每个 file_rel 只看最新一条；retry < 3）
        _latest_by_rel: dict = {}
        for _r0 in _entries:
            if isinstance(_r0, dict) and str(_r0.get("kind")) == "meta_extract":
                _rel0 = str(_r0.get("file_rel") or "")
                if _rel0:
                    _latest_by_rel[_rel0] = _r0
        for _rec in list(_latest_by_rel.values()):
            if _rec.get("status") != "failed" or str(_rec.get("kind")) != "meta_extract":
                continue
            try:
                _rty = int(_rec.get("retry") or 0)
            except (TypeError, ValueError) as _e_ry:
                silent_exc(_e_ry, where="call_recorder._m49476_rotate_calls_meta.retry",
                           level="debug")
                _rty = 0
            if _rty >= 3:
                continue
            _rel = str(_rec.get("file_rel") or "")
            _fp = os.path.join(base_dir, _rel)
            if not _rel or not os.path.isfile(_fp):
                continue
            _attempted.add(_rel)
            _out["meta_failed"] += 1 if _dry else 0
            try:
                _sha, _ln, _bt = self._m49476_file_info(_fp)
            except OSError as _e_inf:  # noqa: BLE001
                silent_exc(_e_inf, where="call_recorder._m49476.retry_info", level="debug")
                continue
            if _dry:
                self._m49476_ledger_append(
                    kind="meta_extract", file_rel=_rel, bytes_n=_bt, lines=_ln,
                    sha256=_sha, action="dry_run", status="dry_run", retry=_rty,
                    entries=_entries)
                continue
            try:
                self._m49476_extract_meta_file(_fp, _meta_dir)
            except Exception as _e_rt:  # noqa: BLE001
                silent_exc(_e_rt, where="call_recorder._m49476.retry_fail", level="warning")
                self._m49476_ledger_append(
                    kind="meta_extract", file_rel=_rel, bytes_n=_bt, lines=_ln,
                    sha256=_sha, action="extract_delete", status="failed",
                    error=f"{type(_e_rt).__name__}: {_e_rt}", retry=_rty + 1,
                    entries=_entries)
                _out["failed"] += 1
                _out["meta_failed"] += 1
                continue
            # 抽取校验通过 → 删源 → 仅删除成功后记 success；删除失败保留源记 failed
            try:
                os.remove(_fp)
            except OSError as _e_rm_rt:  # noqa: BLE001
                silent_exc(_e_rm_rt, where="call_recorder._m49476.retry_remove",
                           level="warning")
                self._m49476_ledger_append(
                    kind="meta_extract", file_rel=_rel, bytes_n=_bt, lines=_ln,
                    sha256=_sha, action="extract_delete", status="failed",
                    error=f"delete_plaintext_failed:{type(_e_rm_rt).__name__}: {_e_rm_rt}",
                    retry=_rty + 1, entries=_entries)
                _out["failed"] += 1
                _out["meta_failed"] += 1
                continue
            self._m49476_ledger_append(
                kind="meta_extract", file_rel=_rel, bytes_n=_bt, lines=_ln,
                sha256=_sha, action="extract_delete", status="success",
                retry=_rty + 1, entries=_entries)
            _out["deleted"] += 1
            _out["bytes"] += _bt
            _out["meta_extracted"] += 1
            _out["meta_planned"] += 1
        # 当前超期 calls
        for _fn in os.listdir(base_dir):
            if not _fn.startswith("calls_") or not _fn.endswith(".jsonl"):
                continue
            _fp = os.path.join(base_dir, _fn)
            if _fn in _attempted:
                continue
            try:
                if os.path.getmtime(_fp) >= _cutoff:
                    continue
            except OSError as _e_mt:  # noqa: BLE001
                silent_exc(_e_mt, where="call_recorder._m49476.mtime", level="debug")
                continue
            try:
                _sha, _ln, _bt = self._m49476_file_info(_fp)
            except OSError as _e_inf2:  # noqa: BLE001
                silent_exc(_e_inf2, where="call_recorder._m49476.info", level="debug")
                _out["failed"] += 1
                continue
            # 已成功过同文件同 sha ⇒ 幂等跳过；retry>=3 失败 ⇒ 不再自动重试
            _skip = False
            for _old in _entries:
                if not isinstance(_old, dict):
                    continue
                if (str(_old.get("file_rel")) == _fn
                        and str(_old.get("sha256")) == _sha):
                    if _old.get("status") == "success":
                        _skip = True
                        break
                    if (str(_old.get("kind")) == "meta_extract"
                            and _old.get("status") == "failed"
                            and int(_old.get("retry") or 0) >= 3):
                        _skip = True
                        break
            if _skip:
                continue
            _out["meta_planned"] += 1
            _out["would_delete"] += 1
            if _dry:
                self._m49476_ledger_append(
                    kind="meta_extract", file_rel=_fn, bytes_n=_bt, lines=_ln,
                    sha256=_sha, action="dry_run", status="dry_run", retry=0,
                    entries=_entries)
                continue
            try:
                self._m49476_extract_meta_file(_fp, _meta_dir)
                os.remove(_fp)
                self._m49476_ledger_append(
                    kind="meta_extract", file_rel=_fn, bytes_n=_bt, lines=_ln,
                    sha256=_sha, action="extract_delete", status="success",
                    retry=0, entries=_entries)
                _out["deleted"] += 1
                _out["bytes"] += _bt
                _out["meta_extracted"] += 1
            except Exception as _e_ex:  # noqa: BLE001
                silent_exc(_e_ex, where="call_recorder._m49476.extract", level="warning")
                self._m49476_ledger_append(
                    kind="meta_extract", file_rel=_fn, bytes_n=_bt, lines=_ln,
                    sha256=_sha, action="extract_delete", status="failed",
                    error=f"{type(_e_ex).__name__}: {_e_ex}", retry=0,
                    entries=_entries)
                _out["failed"] += 1
                _out["meta_failed"] += 1
        return _out

    def _m49476_rotate_meta(self, base_dir: str, now: float) -> dict:
        """元数据自身保留期裁剪（默认 180 天；dry-run 只记账；当日文件跳过）。"""
        _out = {"retention_days": self._m49476_meta_retention_days(),
                "checked": 0, "would_delete": 0, "deleted": 0,
                "deleted_bytes": 0, "failed": 0, "dry_run": True}
        _days = int(_out["retention_days"])
        _dry = self._m49474_trace_cleanup_dry_run()
        _out["dry_run"] = bool(_dry)
        if _days <= 0:
            return _out
        try:
            _m_dir = self._m49476_meta_dir()
        except ValueError as _e_md:  # noqa: BLE001
            silent_exc(_e_md, where="call_recorder._m49476_rotate_meta.dir", level="warning")
            _out["error"] = "meta_dir_out_of_bounds"
            return _out
        if not os.path.isdir(_m_dir):
            return _out
        _entries = self._m49476_ledger_entries()
        _today = datetime.datetime.fromtimestamp(now).date()
        for _fn in sorted(os.listdir(_m_dir)):
            if not (_fn.startswith("calls_meta_") and _fn.endswith(".jsonl")):
                continue
            _fp = os.path.join(_m_dir, _fn)
            _day_s = _fn[len("calls_meta_"):-len(".jsonl")]
            try:
                _dt = datetime.datetime.strptime(_day_s, "%Y%m%d").date()
                _age = (_today - _dt).days
            except (ValueError, TypeError):
                try:
                    _age = int((now - os.path.getmtime(_fp)) // 86400)
                except OSError as _e_mt:  # noqa: BLE001
                    silent_exc(_e_mt, where="call_recorder._m49476_rotate_meta.mtime",
                               level="debug")
                    continue
            if _age <= 0:
                continue
            _out["checked"] += 1
            if _age < _days:
                continue
            _out["would_delete"] += 1
            _rel = os.path.join("_meta", _fn).replace("\\", "/")
            try:
                _sha, _ln, _bt = self._m49476_file_info(_fp)
            except OSError as _e_inf:  # noqa: BLE001
                silent_exc(_e_inf, where="call_recorder._m49476_rotate_meta.info",
                           level="debug")
                _out["failed"] += 1
                continue
            if _dry:
                self._m49476_ledger_append(
                    kind="meta_trim", file_rel=_rel, bytes_n=_bt, lines=_ln,
                    sha256=_sha, action="dry_run", status="dry_run",
                    entries=_entries)
                continue
            try:
                os.remove(_fp)
                self._m49476_ledger_append(
                    kind="meta_trim", file_rel=_rel, bytes_n=_bt, lines=_ln,
                    sha256=_sha, action="trim_delete", status="success",
                    entries=_entries)
                _out["deleted"] += 1
                _out["deleted_bytes"] += _bt
            except OSError as _e_rm:  # noqa: BLE001
                silent_exc(_e_rm, where="call_recorder._m49476_rotate_meta.remove",
                           level="warning")
                self._m49476_ledger_append(
                    kind="meta_trim", file_rel=_rel, bytes_n=_bt, lines=_ln,
                    sha256=_sha, action="trim_delete", status="failed",
                    error=f"{type(_e_rm).__name__}: {_e_rm}", entries=_entries)
                _out["failed"] += 1
        return _out

    def _rotate(self, now: float) -> None:
        """滚窗清理：删除超过 ``retention_days`` 的 ``calls_*.jsonl``；
        ★493.475 D2b：同时按 training_pairs 保留期（30 天）处理训练对（仅总门开+非 dry-run 实删）。

        每天最多执行一次（按日期串去重）；calls 与 training_pairs 两分支互不饿死；
        任一分支硬异常回滚当日去重标记（371A5），单个文件失败只计数。
        """
        _days = self.retention_days()
        if self._base_dir_override is None and _in_test_env() and _is_production_trace_dir(self.base_dir()):
            return
        _today = self._day_str(now)
        if self._last_rotate_day == _today:
            return
        _prev_day = self._last_rotate_day
        self._last_rotate_day = _today
        _hard_err = False
        try:
            _d = self.base_dir()
        except Exception as e:
            self._last_rotate_day = _prev_day
            silent_exc(e, where="nucleus.llm.call_recorder::_rotate L346", level="warning")
            _module_logger.warning(
                f"[调用留存] 滚窗清理失败（已回滚当天去重标记，下次调用重试）: "
                f"{type(e).__name__}: {e} [371A5]")
            return
        if not os.path.isdir(_d):
            return
        _calls = {"deleted": 0, "bytes": 0, "failed": 0}
        _tp = {"retention_days": self._m49474_trainpair_retention_days(),
               "gate": bool(_m49471_privacy_gate_on()),
               "dry_run": bool(self._m49474_trace_cleanup_dry_run()),
               "candidates": 0, "candidate_bytes": 0,
               "deleted": 0, "deleted_bytes": 0, "failed": 0}
        _meta_audit: dict = {}
        _meta_on = self._m49476_meta_enabled()
        try:
            if _days > 0:
                if _meta_on:
                    _calls = self._m49476_rotate_calls_meta(_d, now, _days)
                else:
                    _calls = self._m49474_rotate_calls(_d, now, _days)
            # ★493.475补正 P2-1：calls 保留天数为 0 仅表示 calls 不清理，
            #   不得在 training_pairs 分支之前整段 return（否则训练对分支被饿死）。
        except Exception as e:
            _hard_err = True
            silent_exc(e, where="nucleus.llm.call_recorder::_rotate.calls",
                       level="warning")
            _module_logger.warning(
                f"[调用留存] calls 滚窗清理失败（训练对分支继续，已回滚当天去重标记）: "
                f"{type(e).__name__}: {e} [371A5]")
        try:
            _tp = self._m49474_rotate_training_pairs(_d, now)
        except Exception as e:
            _hard_err = True
            silent_exc(e, where="nucleus.llm.call_recorder::_rotate.training_pairs",
                       level="warning")
            _module_logger.warning(
                f"[493.475][D2b] training_pairs 清理失败（calls 分支不受影响）: "
                f"{type(e).__name__}: {e}")
        if _meta_on:
            try:
                _meta_audit = self._m49476_rotate_meta(_d, now)
            except Exception as e:
                _hard_err = True
                silent_exc(e, where="nucleus.llm.call_recorder::_rotate.meta",
                           level="warning")
                _module_logger.warning(
                    f"[493.476][WP-F] 元数据裁剪失败（不阻塞主链）: "
                    f"{type(e).__name__}: {e}")
        if _hard_err:
            self._last_rotate_day = _prev_day
        if _calls.get("failed"):
            _module_logger.warning(
                f"[调用留存] 滚窗清理有 {_calls['failed']} 个过期文件未能删除（保留待下次）[371A5]")
        if _tp.get("failed"):
            _module_logger.warning(
                f"[493.475][D2b] training_pairs 清理有 {_tp['failed']} 个文件未能删除（保留待下次）")
        _audit = {
            "at": now, "today": _today,
            "calls_deleted": int(_calls.get("deleted") or 0),
            "calls_bytes": int(_calls.get("bytes") or 0),
            "calls_failed": int(_calls.get("failed") or 0),
            "trainpair_retention_days": int(_tp.get("retention_days") or 0),
            "trainpair_gate": bool(_tp.get("gate")),
            "trainpair_dry_run": bool(_tp.get("dry_run")),
            "trainpair_candidates": int(_tp.get("candidates") or 0),
            "trainpair_candidate_bytes": int(_tp.get("candidate_bytes") or 0),
            "trainpair_deleted": int(_tp.get("deleted") or 0),
            "trainpair_deleted_bytes": int(_tp.get("deleted_bytes") or 0),
            "trainpair_failed": int(_tp.get("failed") or 0),
            "meta_enabled": bool(_meta_on),
            "meta_planned": int(_calls.get("meta_planned") or 0),
            "meta_extracted": int(_calls.get("meta_extracted") or 0),
            "meta_failed": int(_calls.get("meta_failed") or 0),
            "meta_trim": dict(_meta_audit or {}),
        }
        self._m49474_last_cleanup_audit = _audit
        try:
            _module_logger.info(
                "[493.475][D2b] 清理审计: calls_deleted=%d calls_bytes=%d "
                "trainpair_gate=%s dry_run=%s candidates=%d candidate_bytes=%d "
                "deleted=%d deleted_bytes=%d failed=%d retention_days=%d",
                _audit["calls_deleted"], _audit["calls_bytes"],
                _audit["trainpair_gate"], _audit["trainpair_dry_run"],
                _audit["trainpair_candidates"], _audit["trainpair_candidate_bytes"],
                _audit["trainpair_deleted"], _audit["trainpair_deleted_bytes"],
                _audit["trainpair_failed"], _audit["trainpair_retention_days"])
        except Exception as _e_aud:  # noqa: BLE001
            silent_exc(_e_aud, where="call_recorder._rotate.audit_log", level="debug")

    def record(self, *, origin: str, prompt: Any, response: Any,
               prompt_version: str = "", channel: str = "", model: str = "",
               duration: float = 0.0, tokens: int = 0, status: str = STATUS_SUCCESS,
               error: str = "", ts: float | None = None,
               usage: dict | None = None,
               correlation_id: str = "") -> str | None:
        """留存一条调用对，返回 ``trace_id``（供后续 ``record_feedback``）。

        Returns:
            trace_id（形如 ``m40-<hex12>``）；**开关关闭 / 落盘失败**时返回 ``None``。
        """
        if not self.enabled():
            return None
        # ★主线第43批 T0（_m43_t0_guard）：**测试环境污染防御**。
        #   未显式注入 base_dir（= 生产默认）且在 pytest 下 → 拒写。
        #   实测：calls_20260913.jsonl 231 条中 146 条为测试桩；
        #   显式注入隔离目录（测试/工具）不受影响 → 零回归。
        if self._base_dir_override is None and _in_test_env() \
                and _is_production_trace_dir(self.base_dir()):
            return None
        _ts = float(ts if ts is not None else time.time())
        _tid = "m40-" + uuid.uuid4().hex[:12]
        # ★第94批 T-94b：新增 usage 字段 + tokens 回落（显式 tokens 优先）。
        _m94_usage = _m94_normalize_usage(usage)
        _m94_tokens = int(tokens or 0)
        if not _m94_tokens and _m94_usage:
            _m94_tokens = int(_m94_usage.get("total_tokens", 0) or 0)
        # ★第170批 C9：费用估算（模型 × tokens → 费用）；未配置单价/模型未知 → None。
        _m94_cost = _compute_cost_estimate(model, _m94_tokens)
        # ★343刀3：本条的**计价状态**与 cost 一起传给侧账 —— 没有它，
        #   侧账只能看到「cost 是 None」，分不清「未定价」「没透传 model」
        #   「没拿到 tokens」三件完全不同的事。
        _m343_basis = _m343_basis_of(model, _m94_tokens)
        # ★340批刀4：取数行（model/tokens/cost 同打）。
        #   为什么必须有这行：预算熔断"永不跳闸"的根因是 model 未透传 ⇒ 单价查不到
        #   ⇒ cost 恒 null；没有这行，事后无法分辨"没花钱"与"没记上"。
        _cost_disp = _m94_cost if _m94_cost is not None else "未定价"
        _module_logger.debug(
            "[340预算] 取数 model=%s tokens=%d cost=%s（单价源=EVOLUTION_LLM_PRICE_TABLE 单源）",
            str(model or ""), _m94_tokens, _cost_disp)
        # ★335批刀6：把本次调用费用累进进化预算侧账。
        #   为什么在这里：这是**唯一**能拿到 cost 的真实记账点（任务书写的
        #   `track_llm_cost` 全库不存在，T0 实测订正）。cost 为 None 时
        #   `record_cost` 自己会跳过（未配置单价 ⇒ 不猜价，也不记假账）。
        #   best-effort：记账失败绝不影响调用记录本身。
        try:
            from nucleus.evolution.evolution_budget import record_cost as _m335_rc
            _m335_rc(_m94_cost, _ts, model=str(model or ""),
                     basis=_m343_basis, origin=str(origin or ""))
        except Exception as _e:
            silent_exc(_e, where="call_recorder::_write_line 335刀6 费用记账",
                       level="debug")
        _m49471_privacy = _m49471_privacy_gate_on()
        if _m49471_privacy and not self.sanitize_enabled():
            self._m49471_warn_sanitize_off()
        _rec = {
            "trace_id": _tid,
            "ts": _ts,
            "origin": str(origin or ORIGIN_SYSTEM_INTERNAL),
            "prompt": self._prepare_text(prompt),
            "response": self._prepare_text(response),
            "prompt_version": self._resolve_prompt_version(prompt_version),
            "channel": str(channel or ""),
            "model": str(model or ""),
            "duration": round(float(duration or 0.0), 4),
            "tokens": _m94_tokens,
            "usage": _m94_usage,
            "cost_estimate": _m94_cost,
            "status": str(status or STATUS_SUCCESS),
            "error": self._resolve_error(error, str(status or STATUS_SUCCESS)),
            "feedback": None,
        }
        if _m49471_privacy:
            _rec["correlation_id"] = str(correlation_id or "")
            _rec["sanitize_enabled"] = bool(self.sanitize_enabled())
        try:
            _line = json.dumps(_rec, ensure_ascii=False, default=str)
        except Exception as _e168:
            silent_exc(_e168, where="nucleus/llm/call_recorder.py::record.859", level="warning")
            self._failed += 1
            return None
        try:
            _d = self.base_dir()
            if not os.path.isdir(_d):
                os.makedirs(_d, exist_ok=True)
            with self._lock:
                with open(self._path_for(_ts), "a", encoding="utf-8") as _f:
                    _f.write(_line + "\n")
                self._written += 1
            self._rotate(_ts)
            # ★188刀4：训练对物化（影子通道）。best-effort，绝不改变 record 返回值。
            self._materialize_training_pair(_rec, _ts)
            # ★352追补项5：每日 Tokens 汇总（当日滚动）。同样 best-effort ——
            #   统计失败绝不能让"调用记录"这件事失败。
            self._m352b_update_daily(_rec, _ts)
            return _tid
        except Exception as _e168:
            silent_exc(_e168, where="nucleus/llm/call_recorder.py::record.877", level="warning")
            self._failed += 1
            return None

    def record_feedback(self, trace_id: str, feedback: Any,
                        ts: float | None = None) -> bool:
        """预留：登记下游反馈（采纳 / 拒绝 / 用户重问）。

        ★JSONL 追加不可改行 → 反馈写入**旁路文件**
        ``feedback_YYYYMMDD.jsonl``，由消费者按 ``trace_id`` 关联。
        本批（第40批）**只提供接口**，回填逻辑由关键消费者（cortex 路由 /
        补丁验证器）在后续批次接入。
        """
        if not self.enabled() or not trace_id:
            return False
        _ts = float(ts if ts is not None else time.time())
        _rec = {"trace_id": str(trace_id), "ts": _ts, "feedback": feedback}
        try:
            _line = json.dumps(_rec, ensure_ascii=False, default=str)
            _d = self.base_dir()
            if not os.path.isdir(_d):
                os.makedirs(_d, exist_ok=True)
            with self._lock, open(self._path_for(_ts, prefix="feedback"),
                      "a", encoding="utf-8") as _f:
                _f.write(_line + "\n")
            return True
        except Exception as _e169:
            silent_exc(_e169, where="nucleus/llm/call_recorder.py::record_feedback.903", level="debug")
            self._failed += 1
            return False

    def _materialize_training_pair(self, rec: dict, ts: float) -> None:
        """★188刀4：训练对沉淀物化（影子通道）。把已留存的调用对转可训数据落盘
        training_pairs_*.jsonl；best-effort，绝不改变 record() 返回值与既有 calls
        落盘行为（零行为变化）。不建向量、不接微调管道、不翻生产开关。"""
        try:
            _pair = build_training_pair(rec)
            if _pair is None:
                return
            # ★493.471 WP4：总门开且 MATERIALIZE False ⇒ 不写训练对，保留计数/审计元数据
            if not self.materialize_pair_enabled():
                self._materialized_suppressed += 1
                self._last_suppressed_pair_meta = {
                    "trace_id": _pair.get("trace_id"),
                    "ts": _pair.get("ts"),
                    "origin": _pair.get("origin"),
                    "model": _pair.get("model"),
                    "channel": _pair.get("channel"),
                    "prompt_version": _pair.get("prompt_version"),
                }
                return
            # 测试环境且不显式注入目录 → 不写生产训练对（与 calls 守卫一致）
            if self._base_dir_override is None and _in_test_env() \
                    and _is_production_trace_dir(self.base_dir()):
                return
            _line = json.dumps(_pair, ensure_ascii=False, default=str)
            _d = self.base_dir()
            os.makedirs(_d, exist_ok=True)
            with self._lock, open(self._path_for(ts, prefix="training_pairs"),
                      "a", encoding="utf-8") as _f:
                _f.write(_line + "\n")
            self._materialized += 1
        except Exception as e:
            silent_exc(e, where="nucleus.llm.call_recorder::_materialize_training_pair", level="debug")
            self._materialized_failed += 1

    def _m352b_update_daily(self, rec: dict, ts: float) -> None:
        """★352追补项5：把本次调用累进当日汇总（best-effort，永不抛出）。

        为什么放在 `record()` 里而不是另开钩子：`record()` 是**唯一**能同时拿到
        channel / model / tokens 的地方（`_m340_price_of` 那边只有 model）。
        少一处采集点 = 少一处口径漂移。

        写盘顺序（铁律182）：算 data → 写 `.tmp` → `os.replace` → 读回校验。
        直接 open(w) 会在进程被杀时留下半个 JSON，下次读就炸。
        """
        try:
            # 与 calls jsonl 同款守卫：测试环境且未注入目录 → 不写生产
            if self._base_dir_override is None and _in_test_env() \
                    and _is_production_trace_dir(self.base_dir()):
                return
            _day = _dt.datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d")
            _path = os.path.join(self.base_dir(), _DAILY_FILE_NAME)
            _thr = _m352b_alert_threshold()
            _fire: dict | None = None
            with self._lock:
                _prev: dict = {}
                if os.path.isfile(_path):
                    try:
                        with open(_path, encoding="utf-8") as _f:
                            _prev = json.load(_f) or {}
                    except Exception as e:
                        # 旧文件坏了不能让本次调用丢失：按空骨架重建并留痕
                        silent_exc(e, where="call_recorder::_m352b_update_daily 读旧汇总", level="debug")
                        _prev = {}
                _data = _m352b_accumulate(_prev, rec, _day)
                if int(_data.get("paid_tokens") or 0) >= _thr and not _data.get("alerted"):
                    _data["alerted"] = True
                    _fire = dict(_data)
                _tmp = _path + ".tmp"
                with open(_tmp, "w", encoding="utf-8") as _f:
                    json.dump(_data, _f, ensure_ascii=False, indent=2)
                # ★418刀3⑥：Windows 下目标被别的进程打开着 ⇒ os.replace 抛
                #   WinError 5「拒绝访问」（实测每 60s 一条）。改走退避重试；
                #   重试用尽才失败，失败语义仍由外层 except 降级（不阻断主流程）。
                if not _m418_replace(_tmp, _path):
                    raise PermissionError(
                        "daily_tokens 原子替换失败（重试用尽）: %s" % _path)
                with open(_path, encoding="utf-8") as _f:
                    _back = json.load(_f) or {}
                if _back.get("date") != _data.get("date") \
                        or int(_back.get("calls") or 0) != int(_data.get("calls") or 0):
                    raise ValueError("daily_tokens 读回不一致")
            if _fire is not None:
                _module_logger.warning(
                    "[每日Tokens] 付费tokens=%s 超阈值(%s)，建议评估免费渠道额度/新增免费平台"
                    "（分渠道=%s；付费模型分布=%s）",
                    _fire.get("paid_tokens"), _thr,
                    json.dumps(_fire.get("by_channel") or {}, ensure_ascii=False),
                    json.dumps(_fire.get("paid_by_model") or {}, ensure_ascii=False))
        except Exception as e:
            silent_exc(e, where="call_recorder::_m352b_update_daily", level="debug")

    def stats(self) -> dict[str, Any]:
        """运行期统计（不触发任何 IO 扫描）。"""
        _st = {
            "enabled": self.enabled(),
            "base_dir": self.base_dir(),
            "written": self._written,
            "failed": self._failed,
            "retention_days": self.retention_days(),
            "max_text_len": self.max_text_len(),
            "sanitize": self.sanitize_enabled(),
            "prompt_version_enabled": self.prompt_version_enabled(),
            "default_prompt_version": self.default_prompt_version(),
            "error_capture_enabled": self.error_capture_enabled(),
            "error_max_len": self.error_max_len(),
            "materialized": self._materialized,
            "materialized_failed": self._materialized_failed,
            "m49474_cleanup_audit": dict(
                getattr(self, "_m49474_last_cleanup_audit", {}) or {}),
            "m49476_meta_cleanup": {
                "meta_enabled": self._m49476_meta_enabled(),
                "meta_retention_days": self._m49476_meta_retention_days(),
                "cleanup_dry_run": self._m49474_trace_cleanup_dry_run(),
            },
        }
        if _m49471_privacy_gate_on():
            _st["privacy_gate"] = True
            _st["materialize_pair_enabled"] = self.materialize_pair_enabled()
            _st["materialized_suppressed"] = self._materialized_suppressed
            _st["last_suppressed_pair_meta"] = dict(self._last_suppressed_pair_meta)
            _st["pii_rules"] = len(_m49471_pii_rules())
        return _st


# ---------------------------------------------------------------------------
# 单例
# ---------------------------------------------------------------------------
_recorder: LLMCallRecorder | None = None
_singleton_lock = threading.Lock()


def note_direct_llm_call(url: str = "", model: str = "", usage: dict | None = None,
                         caller: str = "", ok: bool = True, error: str = "",
                         duration: float = 0.0) -> dict:
    """★363刀B2：**直连出口**（`safe_http_json`）的调用记账统一口。

    为什么单开一口：这四路（语义复核 / 异常审查 / 分支生成 / 知识精炼）以前
    **一行账都没有** —— 它们不走 `trace_evolution_call`，也不过 `_call_via_channels`，
    于是 daily_tokens by_channel 里永远看不到它们的量，付费/免费占比天然偏乐观。

    渠道判定：拿 url 去 `config.REMOTE_API_CHANNELS` 里反查 **api_url**；
    反查不到就记 `direct` —— **不猜、不归到某个免费渠道头上**（那会让占比失真）。
    """
    out: dict = {"ok": False, "channel": "", "tokens": 0, "why": ""}
    try:
        _rec = get_call_recorder()
        if _rec is None:
            out["why"] = "no_recorder"
            return out
        _ch = ""
        try:
            import config as _cfg363
            _rac = getattr(_cfg363, "REMOTE_API_CHANNELS", {}) or {}
            _chs = []
            if isinstance(_rac, dict):
                _dc = _rac.get("default_channels")
                if isinstance(_dc, list):
                    _chs = _dc
                else:
                    _chs = [v for v in _rac.values() if isinstance(v, dict)]
            for _c in _chs:
                if isinstance(_c, dict) and _c.get("api_url") \
                        and str(_c.get("api_url")) in str(url or ""):
                    _ch = str(_c.get("name") or "")
                    break
        except Exception as _ce:
            silent_exc(_ce, where="call_recorder::note_direct_llm_call 渠道反查",
                       level="debug")
        if not _ch:
            _ch = "direct"
        _u = usage if isinstance(usage, dict) else {}
        _tk = int(_u.get("total_tokens") or 0)
        if not _tk:
            _tk = int(_u.get("prompt_tokens") or 0) + int(_u.get("completion_tokens") or 0)
        _tid = _rec.record(origin="direct_safe_http_json", prompt="", response="",
                           prompt_version=str(caller or ""), channel=_ch,
                           model=str(model or ""), duration=float(duration or 0.0),
                           tokens=_tk,
                           status=STATUS_SUCCESS if ok else STATUS_FAILED,
                           error=str(error or "")[:200], usage=_u or None)
        out.update({"ok": _tid is not None, "channel": _ch, "tokens": _tk,
                    "trace_id": _tid, "caller": caller})
        return out
    except Exception as _e:
        silent_exc(_e, where="call_recorder::note_direct_llm_call", level="warning")
        out["why"] = type(_e).__name__
        return out


def get_call_recorder() -> LLMCallRecorder | None:
    """进程内单例（首次调用时创建）。**永不抛出。**"""
    global _recorder
    try:
        with _singleton_lock:
            if _recorder is None:
                _recorder = LLMCallRecorder()
            return _recorder
    except Exception as e:
        silent_exc(e, where="nucleus.llm.call_recorder::get_call_recorder L463", level="debug")
        return None


def get_daily_tokens(base_dir: str | None = None) -> dict:
    """★352追补项5：读取当日 Tokens 汇总（**永不抛出**）。

    Args:
        base_dir: 注入目录（测试/工具用）。``None`` ⇒ 走单例的生产目录。

    Returns:
        汇总 dict（``schema``/``date``/``calls``/``total_tokens``/``by_channel``/
        ``by_model``/``paid_tokens``/``free_tokens``/``alerted``/``updated_at``），
        外加 ``source`` 说明数据来历：
          * ``current``        —— 就是今天的
          * ``stale_yesterday``—— 文件停在往日（**如实返回旧数据 + 标注**，不伪装成今天 0；
                                   铁律166：'没数据' 与 '今天的 0' 是两件事）
          * ``absent``         —— 还没写过
          * ``unreadable``     —— 文件坏了
    """
    _today = _dt.date.today().strftime("%Y-%m-%d")
    try:
        if base_dir is not None:
            _bd = str(base_dir)
        else:
            _r = get_call_recorder()
            _bd = _r.base_dir() if _r is not None else ""
        if not _bd:
            _empty = _m352b_empty_day(_today)
            _empty["source"] = "absent"
            return _empty
        _path = os.path.join(_bd, _DAILY_FILE_NAME)
        if not os.path.isfile(_path):
            _empty = _m352b_empty_day(_today)
            _empty["source"] = "absent"
            return _empty
        with open(_path, encoding="utf-8") as _f:
            _d = json.load(_f) or {}
        if not isinstance(_d, dict) or not _d.get("date"):
            raise ValueError("汇总结构不可识别")
        _d["source"] = "current" if _d.get("date") == _today else "stale_yesterday"
        return _d
    except Exception as e:
        silent_exc(e, where="call_recorder::get_daily_tokens", level="debug")
        _bad = _m352b_empty_day(_today)
        _bad["source"] = "unreadable"
        return _bad


def reset_call_recorder() -> None:
    """重置单例（测试用）。"""
    global _recorder
    with _singleton_lock:
        _recorder = None


def record_call(**kwargs: Any) -> str | None:
    """便捷入口：``get_call_recorder().record(**kwargs)``（单例不可用时返回 None）。"""
    _r = get_call_recorder()
    if _r is None:
        return None
    return _r.record(**kwargs)


def record_evolution_call(*, prompt: Any, response: Any,
                          status: str = STATUS_SUCCESS, error: Any = "",
                          prompt_version: str = "", channel: str = "",
                          model: str = "", duration: float = 0.0,
                          tokens: int = 0, ts: float | None = None,
                          usage: dict | None = None) -> str | None:
    """进化循环专用留存入口（★第44批 T1 / P1-285 + P1-286）。

    背景：实测 ``data/llm_traces`` 的 ``origin`` 分布**只有** ``user_query`` /
    ``system_internal``（153 / 93），``evolution_task`` **恒为 0**；而按依赖度统计，
    **进化循环占 LLM 调用的 98.8%**。根因：``LLMEvolutionEngine`` /
    ``SelfReflectionEngine`` / ``SafeEvolutionExecutor`` 三个引擎**各自直连 HTTP**，
    从未接入留存管道 → 内在模型最关键的数据源完全空白。

    本入口把它们补进管道，并统一带 ``prompt_version`` 与失败 ``error``。

    灰度：``ENABLE_EVOLUTION_CALL_TRACE``（默认 True）；关闭 → 直接返回 ``None``（零 IO）。
    本函数**永不抛出**；``record()`` 自带的「测试环境拒绝写生产目录」守卫同样生效。
    """
    try:
        if not bool(_cfg("ENABLE_EVOLUTION_CALL_TRACE", True)):
            return None
        _pv = prompt_version or str(_cfg("EVOLUTION_PROMPT_VERSION", "evolution.v1") or "")
        return record_call(origin=ORIGIN_EVOLUTION_TASK, prompt=prompt,
                           response=response if response is not None else "",
                           prompt_version=_pv, channel=channel, model=model,
                           duration=duration, tokens=tokens, status=status,
                           error=error, ts=ts, usage=usage)
    except Exception as e:
        silent_exc(e, where="nucleus.llm.call_recorder::record_evolution_call L510", level="debug")
        return None


# ---------------------------------------------------------------------------
# 装饰器：进化引擎埋点（★第44批 T1 / P1-285 + P1-286）
# ---------------------------------------------------------------------------
def trace_evolution_call(prompt_pos: int = 2, version: str = ""):
    """装饰器：把一次进化引擎 LLM 调用留存进管道。

    ``prompt_pos`` = ``prompt`` 在**位置参数**中的下标（含 ``self``）。
    例：``_call_llm(self, system, prompt, ...)`` → ``2``；
    ``_call_llm_with_followup(self, api_url, api_key, prompt, ...)`` → ``3``。

    行为：
    * 正常返回且非空 → ``status="success"``，``response`` = 返回值。
    * 返回空 / None → ``status="failed"``；引擎若在 ``self._m44_last_error``
      留了明细则采用，否则写缺省说明（``DEFAULT_FAILED_ERROR``）。
    * 抛异常 → 记 ``format_error(e)`` 后**原样再抛**（不改变调用方语义）。
    * 留存开关关闭 / 任何留存异常 → 被吞掉，绝不影响进化主流程。
    """
    def _deco(fn):
        @functools.wraps(fn)
        def _wrapper(*args, **kwargs):
            _self = args[0] if args else None
            _prompt = kwargs.get("prompt", None)
            if _prompt is None and len(args) > prompt_pos:
                _prompt = args[prompt_pos]
            _t0 = time.time()
            _resp = None
            _err = ""
            _status = STATUS_SUCCESS
            # ★493.478 D3b：调用前次数闸拦截（blocked_calls 已单列）不计入 coverage.calls → 跳过留存/记账
            _m49478_gate_skip = False
            try:
                _resp = fn(*args, **kwargs)
                if getattr(_self, "_m49478_gate_blocked_once", False):
                    _m49478_gate_skip = True
                    try:
                        _self._m49478_gate_blocked_once = False
                    except Exception as _e_gb:
                        silent_exc(_e_gb, where="nucleus.llm.call_recorder::_wrapper.m49478_gate_reset", level="debug")
                    return None
                if not _resp:
                    _status = STATUS_FAILED
                    _err = str(getattr(_self, "_m44_last_error", "") or "")
                    if not _err:
                        _err = DEFAULT_FAILED_ERROR
                return _resp
            except Exception as _e:
                _status = STATUS_FAILED
                try:
                    _err = format_error(_e)
                except Exception as e:
                    silent_exc(e, where="nucleus.llm.call_recorder::_wrapper L563", level="debug")
                    _err = f"{type(_e).__name__}: {_e}"
                raise
            finally:
                try:
                    # ★第94批 T-94b：取用引擎侧暂存的 usage（未设→None，零回归）。
                    # ★第95批 T-95e：暂存属性统一为 `_last_llm_usage`
                    #   （原 `_m44_last_usage`）；保留旧名回落读取，避免外部脚本
                    #   仍按旧名写入时静默丢掉 usage。
                    _m94_usage = getattr(_self, "_last_llm_usage", None)
                    if _m94_usage is None:
                        _m94_usage = getattr(_self, "_m44_last_usage", None)
                    if not _m49478_gate_skip:
                        record_evolution_call(
                            prompt=_prompt if _prompt is not None else "",
                            response=_resp if _resp else "",
                            status=_status, error=_err,
                            prompt_version=version,
                            # ★第360批 刀0-3：带上**实际命中的渠道名**。
                            #   此前恒为空 ⇒ 进化链调用在 daily_tokens 里全归 "unknown"，
                            #   付费渠道用量被计成 free（paid/free 按 channel 判定）。
                            channel=str(getattr(_self, "_m44_last_channel", "") or ""),
                            model=str(getattr(_self, "_m44_last_model", "") or ""),
                            duration=time.time() - _t0,
                            usage=_m94_usage if isinstance(_m94_usage, dict) else None)
                    if _self is not None:
                        _self._last_llm_usage = None
                        if hasattr(_self, "_m44_last_usage"):
                            _self._m44_last_usage = None
                        # 一次性消费：渠道名不跨调用串味（与 model 同款纪律）
                        if hasattr(_self, "_m44_last_channel"):
                            _self._m44_last_channel = ""
                except Exception as e:
                    silent_exc(e, where="nucleus.llm.call_recorder::_wrapper L587", level="debug")
        return _wrapper
    return _deco




# =====================================================================
# ★354刀4：daily_tokens 判读框架（烛微首日判读落地）
# =====================================================================
# 背景（烛微 a3 证据，2026-10-23 首日）：65 calls / 41245 tokens / paid 0 /
# free 100% —— 表面健康，但 zhipu 单渠道占 84.6% calls、HHI=0.728 超标；
# 且 `DAILY_PAID_TOKEN_ALERT=1_000_000` 这个**全局日阈值口径是错的**：
# 月额免费额度是 **per-channel**（百炼月额 1M），拿全局日用量比全局月额，
# 数字凑巧都叫 1M，语义完全不是一回事 ⇒ 永远不可能告警（假安全）。
#
# 本段把"人读 json"升级为**机器可读的四维判读**，废弃全局日阈值：
#   ① paid_tokens > 0               ⇒ 收费兜底被触发，当日必须复盘
#   ② HHI > 0.6                     ⇒ 单渠道依赖提示（HHI=Σ份额²，1=全押一家）
#   ③ per-channel 月额燃烧率 > 5%   ⇒ 月额/20 预警（月 30 天，日烧超 1/20 即危险）
#   ④ 429/健康度                    ⇒ ★375刀11 起在本函数给出（见下方 _health）：
#      354 原写「由渠道健康面给出，此处只读不判」——但 ChannelHealthTracker 是
#      **进程内内存态**、重启即清零，拿不出「当日累计」；能给出当日累计的只有这份
#      日汇总 ⇒ 这一维只能算在这里，不能"等别处给"（等了 21 批，一直是空的）。
# =====================================================================

#: HHI 阈值（>0.6 提示单渠道依赖；1.0 = 全部调用都走同一渠道）
CHANNEL_HHI_ALERT = 0.6
#: ★375刀11：健康度告警线（失败率 > 40% ⇒ 该渠道当日基本不可用）
CHANNEL_HEALTH_ALERT = 0.6
#: ★375刀11：单渠道当日限流次数告警线（与刀10 入池判据同阈值，一处改两处跟）
CHANNEL_RATE_LIMIT_ALERT = 2
#: per-channel 月额燃烧率预警线（日烧 > 月额/20 ⇒ 按 30 天折算会烧穿）
CHANNEL_BURN_RATE_ALERT = 0.05
#: per-channel 月额（免费额度）口径表；-1 = 无月额口径（永久免费/积分抵扣/收费）
CHANNEL_MONTHLY_QUOTA: dict = {
    "bailian-qwen-plus": 1_000_000,
    "bailian-qwen-max": 1_000_000,
    "zhipu": -1,
    "zhipu-47-flash": -1,
    "siliconflow-qwen2-7b": -1,
    "modelscope": -1,
    "deepseek": -1,
}

#: ★375刀11：`354.v1 → 375.v1` —— 补上了第四维（429/健康度）与 `error_dim_state`，
#:   键集变了就升版本，免得消费方按旧版读新体（多出的键不认、缺的键 KeyError）。
CHANNEL_READING_SCHEMA = "channel_reading/375.v1"


def channel_hhi(by_channel: dict) -> float:
    """渠道集中度 HHI = Σ(份额²)，按 **calls** 份额算（令牌数会被长文本放大）。"""
    _tot = 0
    for _v in (by_channel or {}).values():
        try:
            _tot += int((_v or {}).get("calls") or 0)
        except (TypeError, ValueError) as _m369_e:
            silent_exc(_m369_e, where="nucleus/llm/call_recorder.py:channel_hhi", level="debug")
            continue
    if _tot <= 0:
        return 0.0
    _h = 0.0
    for _v in (by_channel or {}).values():
        try:
            _s = int((_v or {}).get("calls") or 0) / float(_tot)
        except (TypeError, ValueError, ZeroDivisionError) as _m369_e:
            silent_exc(_m369_e, where="nucleus/llm/call_recorder.py:channel_hhi", level="debug")
            continue
        _h += _s * _s
    return round(_h, 4)


def free_chain_usage(base_dir: str | None = None) -> dict:
    """★356刀7：免费链用量可见化（**与付费跳闸口径严格分开**）。

    背景（星轨 355 刀10 重启首拍）：免费链模型（qwen-plus / glm-4.7-flash 等）
    在 `[343单价]` 表里**未定价** ⇒ 它们消耗的 token 既不计钱、也不进付费跳闸阈值，
    在"用量"视角完全不可见——免费额度被吃穿也不会有任何读数。

    本函数只做**计数与占比**，不碰付费口径（`PAID_CHANNELS` /
    `DAILY_PAID_TOKEN_ALERT` 一律不动），也不伪造月额余量。

    Returns:
        {schema, date, free_tokens, paid_tokens, total_tokens, free_share,
         free_by_model, models, quota_hint}
        `free_share` 无样本时为 **None**（不是 0，铁律155）。
    """
    _d = get_daily_tokens(base_dir=base_dir) or {}
    _tot = int(_d.get("total_tokens") or 0)
    _free = int(_d.get("free_tokens") or 0)
    _paid = int(_d.get("paid_tokens") or 0)
    _fbm = _d.get("free_by_model")
    if not isinstance(_fbm, dict):
        _fbm = {}
    _top = sorted(_fbm.items(),
                  key=lambda kv: -int((kv[1] or {}).get("tokens") or 0))[:5]
    _rep = {
        "schema": "m356_free_chain/356.v1",
        "date": str(_d.get("date") or ""),
        "free_tokens": _free,
        "paid_tokens": _paid,
        "total_tokens": _tot,
        "free_share": (round(_free / float(_tot), 4) if _tot else None),
        "free_by_model": {str(k): dict(v or {}) for k, v in _top},
        "models": len(_fbm),
        # ★口径声明：日汇总只有**日**粒度，月额余量必须跨日累计才成立；
        #   这里明确标 unavailable，绝不拿"日用量"去冒充"月额剩余"。
        "quota_hint": {"state": "unavailable",
                       "why": "日汇总无月粒度，月额余量需跨日累计（不伪造）"},
    }
    _module_logger.info(
        "[356免费链] date=%s 免费token=%d 付费token=%d 占比=%s 模型数=%d top=%s",
        _rep["date"], _free, _paid,
        ("%.2f%%" % (100.0 * _rep["free_share"])) if _rep["free_share"] is not None else "N/A",
        _rep["models"],
        ",".join("%s=%d" % (k, int((v or {}).get("tokens") or 0))
                 for k, v in _top[:3]) or "-")
    return _rep


def paid_usage_line(base_dir: str | None = None, log: bool = True) -> dict:
    """★第360批 刀0-3：当日「付费 / 免费 / 付费占比」一行（只读，**永不抛出**）。

    背景：小林 2026-10-24 在 DeepSeek 平台查到 v4-pro 单日 1.09 亿 tokens，
    而框架侧此前**没有任何一行**心跳/日报读数能回答"今天花了多少付费 token"。
    356 刀7 的 `free_chain_usage()` 建了函数但**零调用点**（写了没挂），
    本函数把付费侧与占比补上，并挂进心跳与日报（见下方接线点）。

    Returns:
        {schema, date, source, paid_tokens, free_tokens, total_tokens,
         paid_share, free_share, top_paid_models}
        `paid_share` / `free_share` 无样本时为 **None**（不是 0，铁律155）。
    """
    _out = {"schema": "m360_paid_usage/360.v1", "date": "", "source": "absent",
            "paid_tokens": 0, "free_tokens": 0, "total_tokens": 0,
            "paid_share": None, "free_share": None, "top_paid_models": {}}
    try:
        _d = get_daily_tokens(base_dir=base_dir) or {}
        _tot = int(_d.get("total_tokens") or 0)
        _free = int(_d.get("free_tokens") or 0)
        _paid = int(_d.get("paid_tokens") or 0)
        _pbm = _d.get("paid_by_model") if isinstance(_d.get("paid_by_model"), dict) else {}
        _top = sorted(_pbm.items(),
                      key=lambda kv: -int((kv[1] or {}).get("tokens") or 0))[:3]
        _out.update({
            "date": str(_d.get("date") or ""),
            "source": str(_d.get("source") or "current"),
            "paid_tokens": _paid,
            "free_tokens": _free,
            "total_tokens": _tot,
            "paid_share": (round(_paid / float(_tot), 4) if _tot else None),
            "free_share": (round(_free / float(_tot), 4) if _tot else None),
            "top_paid_models": {str(k): dict(v or {}) for k, v in _top},
        })
        if log:
            _pct = lambda _x: ("%.2f%%" % (100.0 * _x)) if _x is not None else "N/A"
            _src_label = {"current": "当日累计", "absent": "无当日记录"}.get(
                _out["source"], _out["source"])
            _top_txt = (",".join("%s=%d" % (k, int((v or {}).get("tokens") or 0))
                                 for k, v in _top)
                        if _top else "无（当日未调用付费模型）")
            _module_logger.info(
                "[360付费占比] date=%s(%s) 付费token=%d 免费token=%d 付费占比=%s "
                "免费占比=%s top付费模型=%s",
                _out["date"] or "-", _src_label, _paid, _free,
                _pct(_out["paid_share"]), _pct(_out["free_share"]), _top_txt)
    except Exception as e:
        silent_exc(e, where="call_recorder::paid_usage_line", level="debug")
    return _out


def read_daily_tokens_report(base_dir: str | None = None) -> dict:
    """按四维口径判读当日用量（只读，不写任何文件）。

    Returns:
        {schema, date, calls, total_tokens, paid_tokens, hhi,
         alerts: [{code, level, channel, value, why}], by_channel_burn: {...},
         threshold_deprecated: 说明全局日阈值为何废弃}
    """
    _d = get_daily_tokens(base_dir=base_dir)
    _bc = (_d or {}).get("by_channel") or {}
    _calls = int((_d or {}).get("calls") or 0)
    _paid = int((_d or {}).get("paid_tokens") or 0)
    _hhi = channel_hhi(_bc)
    _alerts = []

    if _paid > 0:
        _alerts.append({"code": "paid_triggered", "level": "critical",
                        "channel": "-", "value": _paid,
                        "why": "收费兜底被触发（paid_tokens>0）⇒ 当日必须复盘"})
    if _hhi > CHANNEL_HHI_ALERT:
        _top = max(_bc.items(), key=lambda kv: int((kv[1] or {}).get("calls") or 0))[0]             if _bc else "-"
        _alerts.append({"code": "hhi_concentration", "level": "warn",
                        "channel": _top, "value": _hhi,
                        "why": "单渠道依赖（HHI>%.2f，%.1f%% calls 走 %s）"
                               % (CHANNEL_HHI_ALERT,
                                  100.0 * _hhi if _hhi <= 1 else 100.0, _top)})
    _burn = {}
    for _name, _v in _bc.items():
        _q = CHANNEL_MONTHLY_QUOTA.get(_name, -1)
        if _q is None or _q <= 0:
            _burn[_name] = {"quota": _q, "tokens": (_v or {}).get("tokens"),
                            "burn_rate": None, "why": "无月额口径（永久免费/积分/收费）"}
            continue
        _tk = int((_v or {}).get("tokens") or 0)
        _rate = _tk / float(_q)
        _burn[_name] = {"quota": _q, "tokens": _tk,
                        "burn_rate": round(_rate, 4),
                        "projected_month": int(_tk * 30)}
        if _rate > CHANNEL_BURN_RATE_ALERT:
            _alerts.append({"code": "burn_rate", "level": "warn",
                            "channel": _name, "value": round(_rate, 4),
                            "why": "月额燃烧率 %.2f%% > %.0f%%（日烧 %d / 月额 %d，"
                                   "按 30 天折算 %d）" % (100.0 * _rate,
                                                    100.0 * CHANNEL_BURN_RATE_ALERT,
                                                    _tk, _q, _tk * 30)})
    # ---- ④ 429 / 健康度（★375刀11）----
    # 354 的四维里这一维是**空的**：注释写「由渠道健康面给出（此处只读不判）」，
    # 但 `ChannelHealthTracker` 是进程内内存态、重启即清零，给不出「当日累计」；
    # 能给出当日累计的只有这份日汇总 ⇒ 这一维只能在这里算，不能"等别处给"。
    _health = {}
    _has_dims = False
    for _name, _v in (_bc or {}).items():
        if not isinstance(_v, dict):
            continue
        _c = int(_v.get("calls") or 0)
        _f = int(_v.get("failed") or 0)
        _rl = int(_v.get("rate_limit") or 0)
        # 两个错误面键**同时**在才算"采到了"（375刀10 起才写）
        _dims = ("failed" in _v and "rate_limit" in _v)
        _has_dims = _has_dims or _dims
        # ★375刀11 修正：没采到错误面 ⇒ 健康度**无从计算**（不是 100%）。给 None，
        #   与「真 0 次失败」严格区分；否则日志行会把旧格式打成 `x=1.0`（假安全）。
        _hf = (1.0 - min(1.0, _f / float(_c))) if (_c and _dims) else None
        _health[_name] = {"calls": _c, "failed": _f, "rate_limit": _rl,
                          "health": (None if _hf is None else round(_hf, 4)),
                          "error_dims": _dims}
        if not _dims:
            # 旧格式（375刀10 之前落盘）⇒ **不做健康判断**：
            # 没有失败计数不等于零失败，读成"100% 健康"就是假安全（铁律166）。
            continue
        if _c and _rl >= CHANNEL_RATE_LIMIT_ALERT:
            _alerts.append({"code": "rate_limited", "level": "warn",
                            "channel": _name, "value": _rl,
                            "why": (f"当日限流 {_rl} 次 ≥ "
                                    f"{CHANNEL_RATE_LIMIT_ALERT}（容量信号："
                                    "要么加渠道、要么降频；不是「服务坏了」）")})
        if _hf is not None and _hf < CHANNEL_HEALTH_ALERT:
            _alerts.append({"code": "unhealthy", "level": "warn",
                            "channel": _name, "value": round(_hf, 4),
                            "why": (f"健康度 {100.0 * _hf:.1f}% < "
                                    f"{100.0 * CHANNEL_HEALTH_ALERT:.0f}%"
                                    f"（{_f}/{_c} 次失败）")})
    _out = {
        "schema": CHANNEL_READING_SCHEMA,
        "date": (_d or {}).get("date") or "-",
        "calls": _calls,
        "total_tokens": int((_d or {}).get("total_tokens") or 0),
        "paid_tokens": _paid,
        "hhi": _hhi,
        "alerts": _alerts,
        "by_channel_burn": _burn,
        # ★375刀11：第四维读数 + 「这一维到底采到没采到」
        "by_channel_health": _health,
        "error_dim_state": ("ok" if _has_dims else "unavailable"),
        "threshold_deprecated": ("全局日阈值 DAILY_PAID_TOKEN_ALERT=1_000_000 口径错误："
                                 "月额免费额度是 per-channel，全局日用量比全局月额永远不告警"
                                 "（假安全）⇒ 已由 per-channel 燃烧率 + paid>0 + HHI 三告警取代"),
    }
    # 留痕：三告警统一一条，可 grep `[354渠道]`
    try:
        _module_logger.info(
            "[354渠道] 判读 date=%s calls=%d tokens=%d paid=%d HHI=%.3f 告警=%d 明细=%s",
            _out["date"], _calls, _out["total_tokens"], _paid, _hhi, len(_alerts),
            ";".join("%s:%s=%s" % (a["code"], a["channel"], a["value"]) for a in _alerts) or "无")
        # ★375刀11：第四维单独一行（可 grep）—— 「这一维没采到」与「采到且全健康」
        #   在汇总行里长得一样，必须分开说（铁律166）。
        _module_logger.info(
            "[375渠道] 健康度 error_dim=%s 渠道数=%d 明细=%s",
            _out["error_dim_state"], len(_health),
            ";".join(f"{k}={'N/A' if v['health'] is None else v['health']}"
                     f"(限流{v['rate_limit']})"
                     for k, v in _health.items()) or "-")
    except Exception as _le:
        silent_exc(_le, where="call_recorder::read_daily_tokens_report trace", level="debug")
    return _out


#: 入池量化判据（烛微 a3）：未达判据 ⇒ 留痕"暂缓 + 判据值"，key 已设不浪费
POOL_EXPANSION_CRITERIA = {
    "TokenHub": "入池 ⇔ zhipu 连续2日 calls 占比>70% ∧ (zhipu健康度<0.6 ∨ 429≥2次/日)",
    "qianfan-ernie-speed": "入池 ⇔ siliconflow 或 modelscope 任一 429≥2次/日",
}


def evaluate_pool_expansion(daily_rows: list) -> dict:
    """按量化判据评估 TokenHub / 千帆是否入池（只读）。

    `daily_rows` = 最近若干天的 `get_daily_tokens()` 结果（按日期升序）。
    数据不足（<2 日）⇒ 判**不可判**（不伪装成"不达标"，铁律153/166）。
    """
    _rows = [r for r in (daily_rows or []) if isinstance(r, dict)]
    _out = {"schema": "pool_expansion/354.v1", "days": len(_rows),
            "verdicts": {}, "trace": []}
    if len(_rows) < 2:
        _out["verdicts"] = {"TokenHub": "undecidable", "qianfan-ernie-speed": "undecidable"}
        _out["trace"].append("数据不足 2 日 ⇒ 判据不可算（不得当成『不达标』）")
        try:
            _module_logger.info("[354渠道] 入池判据 数据不足(%d日) ⇒ 不可判（非不达标）"
                                % len(_rows))
        except Exception as _le2:
            silent_exc(_le2, where="call_recorder::evaluate_pool_expansion insufficient", level="debug")
        return _out
    _last2 = _rows[-2:]
    _shares = []
    _z_calls = 0
    _z_failed = 0
    _z_429 = 0
    _z_members = set()
    _z_unknown = set()
    _tot_all = 0
    for _r in _last2:
        _bc = _r.get("by_channel") or {}
        _tot = sum(int((v or {}).get("calls") or 0)
                   for v in _bc.values() if isinstance(v, dict))
        # ★375刀10：按**族**聚合。只认 `by_channel["zhipu"]` 的话，现网
        #   （主力在 `zhipu-47-flash`）永远算不出占比 ⇒ 判据永远不可判。
        _zf = _m375_family_calls(_bc, "zhipu")
        _tot_all += _tot
        _z_calls += _zf["calls"]
        _z_failed += _zf["failed"]
        _z_429 += _zf["rate_limit"]
        _z_members.update(_zf["members"])
        _z_unknown.update(_zf["unknown"])
        _shares.append((_zf["calls"] / _tot) if _tot else 0.0)
    # ★375刀10：判据必须**整条**判。354 只落地了「连续 2 日占比>70%」，
    #   `∧ (健康度<0.6 ∨ 429≥2/日)` 那半截**没有代码** ⇒ 只要 zhipu 占比高
    #   就建议入池，哪怕它 100% 成功、零限流 —— 那正是「不该换渠道」的情形。
    _both_over = all(s > 0.70 for s in _shares)
    _z_health = (1.0 - (_z_failed / float(_z_calls))) if _z_calls else None
    _cond2 = ((_z_health is not None and _z_health < 0.6) or _z_429 >= 2)
    if _tot_all <= 0 or _z_calls <= 0:
        # 两日一条调用都没有 / 有调用但没一条走 zhipu 族 ⇒ 占比无意义，**不可判**
        # （原来 _tot=0 ⇒ share=0.0 ⇒ defer，等于把"判不了"说成"不达标"）
        _v1 = "undecidable"
    elif _both_over and _cond2:
        _v1 = "join"
    else:
        _v1 = "defer"
    _out["verdicts"]["TokenHub"] = _v1
    _out["trace"].append(
        "TokenHub: zhipu族占比最近2日=%s 阈值>0.70；健康度=%s 阈值<0.60；"
        "限流合计=%d 阈值≥2 ⇒ %s（族成员=%s%s）"
        % ([round(s, 3) for s in _shares],
           ("N/A" if _z_health is None else round(_z_health, 3)), _z_429, _v1,
           ",".join(sorted(_z_members)) or "-",
           ("；族表外同前缀=" + ",".join(sorted(_z_unknown))) if _z_unknown else ""))
    # ---- 千帆：siliconflow 族 + modelscope 族 ----
    _q_calls = 0
    _q_429 = 0
    _q_cells = []
    _q_unknown = set()
    for _r in _last2:
        _bc = _r.get("by_channel") or {}
        for _fam in ("siliconflow", "modelscope"):
            _qf = _m375_family_calls(_bc, _fam)
            _q_calls += _qf["calls"]
            _q_429 += _qf["rate_limit"]
            _q_unknown.update(_qf["unknown"])
            for _m in _qf["members"]:
                _q_cells.append(_bc.get(_m) or {})
            for _m in _qf["unknown"]:
                _q_cells.append(_bc.get(_m) or {})
    # ★375刀10：千帆判据分**三态**，不能一刀切成"有数据/没数据"。
    #   `rate_limit` 是本刀才采集的，此前落盘的日汇总没有这个键 ——
    #   但「渠道一次都没被调用」和「渠道被调用过、只是旧格式没这个键」是两件事：
    #     · 一次都没出现 ⇒ 零调用 ⇒ 限流必然 0，这是**事实**（no_calls ⇒ defer）；
    #     · 出现过但没有键 ⇒ 分不清「真 0」与「没采」（stale_schema ⇒ undecidable）。
    #   合成一个 "unavailable" 会让从没配 key 的渠道永远不可判（key 白设）。
    if not _q_cells:
        _rl_state = "no_calls"
        _v2 = "defer"
    elif all("rate_limit" in _c for _c in _q_cells):
        _rl_state = "ok"
        _v2 = "join" if _q_429 >= 2 else "defer"
    else:
        _rl_state = "stale_schema"
        _v2 = "undecidable"
    _out["verdicts"]["qianfan-ernie-speed"] = _v2
    _out["trace"].append(
        "千帆: siliconflow/modelscope 族 限流合计=%d 阈值≥2（采集状态=%s，调用=%d）⇒ %s"
        % (_q_429, _rl_state, _q_calls, _v2))
    # ★375刀10：错误面读数随结论一起出 —— 只有结论、没有分母，等于没法复核。
    _out["error_surface"] = {
        "zhipu_calls": _z_calls, "zhipu_failed": _z_failed,
        "zhipu_rate_limit": _z_429,
        "zhipu_health": (None if _z_health is None else round(_z_health, 4)),
        "zhipu_members": sorted(_z_members),
        "zhipu_unknown_members": sorted(_z_unknown),
        "qianfan_calls": _q_calls, "qianfan_rate_limit": _q_429,
        "qianfan_state": _rl_state,
        "qianfan_unknown_members": sorted(_q_unknown),
        "schema_note": ("按渠道**族**聚合（族表=CHANNEL_FAMILIES，族外同前缀单列）；"
                        "health=1-failed/calls；限流单列（容量信号≠质量信号）"),
    }
    try:
        _module_logger.info(
            "[354渠道] 入池判据 TokenHub=%s 千帆=%s 判据值=%s（key 已设不浪费，未达即暂缓）",
            _v1, _v2, ";".join(_out["trace"]))
    except Exception as _le3:
        silent_exc(_le3, where="call_recorder::evaluate_pool_expansion trace", level="debug")
    return _out
