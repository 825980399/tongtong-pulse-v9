# -*- coding: utf-8 -*-
"""
PulseSemanticComprehension —— 语义理解器官

版本: v10 PulseNet
设计: 路灯、小林、星轨
日期: 2026年9月9日

职责: 在本地完成问题的语义理解与意图分类，并计算置信度以决定是否需要大模型介入。
机制: _local_classify 调用 QICA 得到意图与建议方法；_calculate_confidence 综合规则命中档位、检索相关度、知识覆盖度、历史相似度与多通道融合分算出置信度；低于阈值（默认 0.7）时调用大模型比对并记录经验，另按固定比例抽样以防漂移。
定位: QICA 与大脑皮层之间的语义理解层，是「本地回答 vs 转大模型」的判定闸门。
"""

import os
import sys

from nucleus.LLMDependencyMetrics import SCENE_OTHER, record_llm_call

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import json
import random  # noqa: F401
import threading
import time
from typing import Any

from base.BasePulseOrgan import BasePulseOrgan
from nucleus._silent_except import silent_exc
from nucleus.data.DataAccessLayer import safe_write_json
from nucleus.const import Event, LogLevel, QICAEvent, SystemEvent

# ★493.348 刀2a(A79)：LLM 输出常量检测窗口（模块级、进程内、不落盘）
_M348_WIN: list[tuple[str, float]] = []
_M348_LOCK = threading.Lock()
_M348_WIN_CAP = 8
_M348_CONST_RUN = 3
_M348_CONF_EPS = 0.01
# ★493.351 刀3(A104)：same_intent 早退前的 LLM 原始输出窗口与连续同判计数
_M351_SAME_WIN: list[tuple[str, str, float]] = []
# ★493.416 S5：W1 模板复现窗口（独立于 _M348_WIN；与 _M348_WIN 共用 _M348_LOCK）
_M416_TPL_WIN: dict[str, list[tuple]] = {}
_M416_W1_CAP = 6
_M416_W1_K = 3
_M416_W1_MAX_BUCKETS = 64
_M416_W1_HITS = 0
_M416_W1_EMPTY_EXEMPT_WARNED = False
# ★493.416 S3：异步总闸被消费/旧覆写模式强制同步时的 WARNING 去重（分原因）
_M416_ASYNC_WARNED_REASONS: set = set()
_M416_EXEC_LOCK = threading.Lock()
# ★493.416补正 B4：`_m416_states` 观测状态表上限（轻量内存，超限按插入序淘汰最旧）
_M416_STATES_CAP = 256
# ★493.391 MVP-1：影子拒识阈值（暂定观测值，未定标；不得改 config.py）
M4939_REJECT_SHADOW_CONF = 0.40
M4939_REJECT_SHADOW_MAX_REASONS = 4


def evaluate_reject_shadow(local_intent: str, confidence: float, llm_used: bool,
                           llm_gate_reason: str = "not_called",
                           llm_shadow_intent: str = "",
                           threshold: float | None = None,
                           enum: tuple | list | None = None) -> dict:
    """★493.391：只读影子拒识判定（不拦截、不改路由）；返回 reject_shadow/reject_reasons。

    规则顺序：低置信 <0.40 → low_conf；final intent 空/不在 ALL_INTENTS → out_of_enum；
    有 low_conf 且（未调 LLM 或 gate_reason != ok）→ llm_no_valid_support；去重保序上限 4。
    """
    _th = float(M4939_REJECT_SHADOW_CONF if threshold is None else threshold)
    _enum = enum
    if _enum is None:
        try:
            from nucleus.qica.IntentChannels import ALL_INTENTS as _ai
            _enum = tuple(_ai)
        except Exception as _e391en:
            silent_exc(_e391en, "PulseSemanticComprehension.m49391.enum", level="debug")
            _enum = ()
    _reasons: list[str] = []
    try:
        _conf = float(confidence)
    except (TypeError, ValueError) as _e391cf:
        silent_exc(_e391cf, "PulseSemanticComprehension.m49391.conf", level="debug")
        _conf = 0.0
    if _conf < _th:
        _reasons.append("low_conf")
    _li = "" if local_intent is None else str(local_intent).strip()
    if (not _li) or (_li not in _enum):
        _reasons.append("out_of_enum")
    _gate = str(llm_gate_reason or "not_called")
    if ("low_conf" in _reasons and _gate != "shadow_async_pending"
            and ((not bool(llm_used)) or _gate != "ok")):
        _reasons.append("llm_no_valid_support")
    # 去重保序上限 4
    _out = []
    for _r in _reasons:
        if _r not in _out:
            _out.append(_r)
        if len(_out) >= M4939_REJECT_SHADOW_MAX_REASONS:
            break
    return {"reject_shadow": bool(_out), "reject_reasons": _out,
            "llm_gate_reason": _gate,
            "llm_shadow_intent": str(llm_shadow_intent or ""),
            "threshold": _th}


_R0_CONSUME_WARNED = False


def _r0_method_enum() -> tuple[str, ...]:
    """★493.397 R0：方法白名单取自既有 INTENT_TO_METHOD 值去重（不写死第二份表）。"""
    try:
        from nucleus.qica.IntentChannels import INTENT_TO_METHOD as _itm
        _vals = _itm.values() if isinstance(_itm, dict) else ()
        return tuple(dict.fromkeys(v for v in _vals if isinstance(v, str) and v))
    except Exception as _e_r0m:
        silent_exc(_e_r0m, "PulseSemanticComprehension.r0.method_enum", level="debug")
        return ()


def _r0_build_shadow(correlation_id: str, local_value_before: dict, llm_result: dict,
                     *, intent_enum=None, method_enum=None,
                     provider: str = "lung.analyze_semantics", model: str = "",
                     prompt_hash: str = "", now: float | None = None) -> dict:
    """★493.397 R0：只读影子提案+模拟仲裁；返回 {llm_proposal,llm_applied,llm_reject_reason}。"""
    from organs.brain.PulseAllAssistanceContract import (
        arbitrate_semantic_proposal as _arb_r0,
        build_semantic_proposal as _build_r0,
    )
    if intent_enum is None:
        from nucleus.qica.IntentChannels import ALL_INTENTS as _ai_r0
        intent_enum = list(_ai_r0)
    if method_enum is None:
        method_enum = _r0_method_enum()
    _pred = _build_r0(
        correlation_id=correlation_id,
        local_value_before=local_value_before,
        llm_result=llm_result,
        provider=provider, model=model, prompt_hash=prompt_hash, now=now)
    if not isinstance(_pred, dict):
        return {"llm_proposal": None, "llm_applied": None, "llm_reject_reason": ""}
    _would, _why = _arb_r0(_pred, intent_enum=intent_enum, method_enum=method_enum)
    _reason = "R0_shadow_only" if _would else str(_why)
    _proposal = dict(_pred)
    _proposal["applied"] = False
    _proposal["reject_reason"] = _reason
    return {"llm_proposal": _proposal, "llm_applied": False,
            "llm_reject_reason": _reason}


# ------------------------------------------------------------------ ★493.416 S5：W1 模板复现窗口
def _m416_bucket_key(session_key) -> str:
    """W1 分桶键（无开关、始终开启；缺省落 `"用户"` 桶，与 session_id 回退链一致）。"""
    _k = str(session_key or "用户")[:48]
    return _k or "用户"


def _m416_tpl_key(llm_intent, llm_conf) -> tuple[str, int]:
    """模板键 `(str(llm_intent), round(llm_conf/0.01))`（置信容差与 493.348 同口径）。"""
    return (str(llm_intent), int(round(float(llm_conf) / 0.01)))


def _m416_w1_log_warning(msg: str, *args) -> None:
    try:
        from nucleus.logger import get_module_logger as _gml416
        _gml416("semantic.gate").warning(msg, *args)
    except Exception as _e_l:
        silent_exc(_e_l, where="PulseSemanticComprehension.m416.warn", level="debug")


def _m416_w1_flags():
    try:
        import config as _c416
        _obs = bool(getattr(_c416, "ENABLE_M49416_GATE_WINDOW_OBSERVE", False))
        _enf = bool(getattr(_c416, "ENABLE_M49416_GATE_WINDOW_ENFORCE", False))
        _raw = getattr(_c416, "M49416_W1_EXEMPT_INTENTS",
                       ("时间日程", "状态查询", "健康检查", "身份确认"))
        try:
            _ex = tuple(str(_x) for _x in (_raw or ()))
        except Exception as _e_ex:
            silent_exc(_e_ex, where="PulseSemanticComprehension.m416.exempt_parse",
                       level="debug")
            _ex = ()
        return _obs, _enf, _ex
    except Exception as _e_c:
        silent_exc(_e_c, where="PulseSemanticComprehension.m416.flags", level="debug")
        return False, False, ()


def _m416_stage_latency(correlation_id, t0: float, phase: str) -> None:
    """★493.416补正 B1：S3 分段计时（沿用 ENABLE_M486_DIALOG_TRACE 内部门控，不改主 trace key）。"""
    try:
        from nucleus import dialog_latency_trace as _dlt416
        _dlt416.record(
            correlation_id, "semantic_classify_stage", "L2",
            "PulseSemanticComprehension", str(phase),
            elapsed_ms=(time.perf_counter() - float(t0)) * 1000.0)
    except Exception as _e:
        silent_exc(_e, where="PulseSemanticComprehension.m416.stage_latency", level="debug")


def _m416_w1_after_allow(bucket: str, key: tuple, llm_intent,
                         llm_conf) -> tuple[bool, str] | None:
    """★493.416 S5/C1：仅在现有三闸算出 allow=True 后评估 W1；只 allow→block。

    ★493.416补正 B3：`M49416_W1_EXEMPT_INTENTS=()` 表示 0 个豁免意图，
    打 WARNING 一次，不自动降级 OBSERVE；ENFORCE=True 时照常按 W1 改判。
    """
    global _M416_W1_HITS, _M416_W1_EMPTY_EXEMPT_WARNED
    _obs, _enf, _ex = _m416_w1_flags()
    if not _obs and not _enf:
        return None
    _empty_exempt = (len(_ex) == 0)
    if _enf and _empty_exempt and not _M416_W1_EMPTY_EXEMPT_WARNED:
        _M416_W1_EMPTY_EXEMPT_WARNED = True
        _m416_w1_log_warning(
            "[493.416][W1] M49416_W1_EXEMPT_INTENTS 为空（无豁免意图）")
    _eff_observe = bool(_obs)
    _eff_enforce = bool(_enf)
    if not _eff_observe and not _eff_enforce:
        return None
    with _M348_LOCK:
        _win_all = list(_M416_TPL_WIN.get(bucket) or [])
    _win = _win_all[-_M416_W1_CAP:]
    _cnt = sum(1 for _k in _win if _k == key)
    if len(_win) < _M416_W1_K or _cnt < _M416_W1_K:
        return None
    _is_exempt = str(llm_intent) in _ex
    with _M348_LOCK:
        _M416_W1_HITS += 1
    if _is_exempt:
        _m416_w1_log_warning(
            "[493.416][W1] 模板复现 hit（豁免仅观测不改判） intent=%s conf=%.2f "
            "bucket=%s count=%d/%d",
            llm_intent, float(llm_conf), bucket, _cnt, len(_win))
    elif _eff_enforce:
        _m416_w1_log_warning(
            "[493.416][W1] 模板复现 hit（ENFORCE 拦截 llm_template_repeat） intent=%s "
            "conf=%.2f bucket=%s count=%d/%d",
            llm_intent, float(llm_conf), bucket, _cnt, len(_win))
    else:
        _m416_w1_log_warning(
            "[493.416][W1] 模板复现 hit（OBSERVE 仅观测不改判） intent=%s conf=%.2f "
            "bucket=%s count=%d/%d",
            llm_intent, float(llm_conf), bucket, _cnt, len(_win))
    if _eff_enforce and not _is_exempt:
        return False, "llm_template_repeat"
    return None


class PulseSemanticComprehension(BasePulseOrgan):
    """
    语义理解器（v24.0新增）

    工作流程:
        1. 收到 Event.SEMANTIC_CLASSIFY 脉冲
        2. 调用 QICA._on_classify() 获取本地分类结果
        3. 计算本地分类的置信度
        4. 如果置信度 < 阈值(0.7) 或 高置信度抽样命中：
            调用大模型深度理解（通过注入的 PulseLung）
            与大模型结果比对，记录差异
            必要时更新分类结果
        5. 发射 QICAEvent.CLASSIFY_RESULT 给大脑皮层
        6. 将学习经验写入学习库
    """

    M4939_REJECT_SHADOW_CONF = M4939_REJECT_SHADOW_CONF
    # ★493.397 R0：类内静态别名，便于测试直接调用 _r0_build_shadow
    _r0_build_shadow = staticmethod(_r0_build_shadow)

    def refresh_runtime_params(self):
        """★P1: 刷新运行时参数（热加载后调用）。"""
        try:
            import config as _cfg
            _rp = getattr(_cfg, 'RUNTIME_PARAMS', {})
            if 'semantic_confidence_threshold' in _rp and hasattr(self, '_confidence_threshold'):
                self._confidence_threshold = _rp['semantic_confidence_threshold']
            if 'semantic_high_confidence_sample_rate' in _rp and hasattr(self, '_high_confidence_sample_rate'):
                self._high_confidence_sample_rate = _rp['semantic_high_confidence_sample_rate']
            if 'semantic_sample_interval' in _rp and hasattr(self, '_sample_interval'):
                self._sample_interval = _rp['semantic_sample_interval']
            if 'semantic_api_call_limit_per_hour' in _rp and hasattr(self, '_api_call_limit_per_hour'):
                self._api_call_limit_per_hour = _rp['semantic_api_call_limit_per_hour']
            if 'semantic_lesson_feedback_interval' in _rp and hasattr(self, '_lesson_feedback_interval'):
                self._lesson_feedback_interval = _rp['semantic_lesson_feedback_interval']
        except Exception as e:
            self._log(LogLevel.ERROR, f'异常: {e}')


    def __init__(self, organ_name: str = "语义理解器"):
        super().__init__(organ_name)

        # ===== 依赖引用 =====
        self.qica = None           # QICA 本地分类器
        self.lung = None           # 大模型调用器官
        self.node_pool = None      # 可选，用于学习库

        # ===== 学习库 =====
        self._lessons_file = os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
            'data', 'semantic_lessons.json'
        )
        self._lessons: dict[str, Any] = {}
        # ★493.337：意图枚举（由 intent_hierarchy.json 生成；缺失回落 10 个并 WARNING）
        self._intent_enum: list[str] | None = None
        self._lessons_lock = threading.Lock()

        # ★主线第25批 T1/P2-160 第二道防线：同一 cid 只分类一次
        self._classify_claim_lock = threading.Lock()
        self._classify_claimed: dict[str, float] = {}
        self._classify_dup_ignored = 0
        self._load_lessons()


        # 从config读取配置，失败使用默认
        try:
            import config
            _cfg = getattr(config, 'SEMANTIC_COMPREHENSION_CONFIG', {})
            self._confidence_threshold = _cfg.get("confidence_threshold", 0.7)
            self._high_confidence_sample_rate = _cfg.get("high_confidence_sample_rate", 0.15)
            self._sample_interval = max(1, int(1 / self._high_confidence_sample_rate)) if self._high_confidence_sample_rate > 0 else 7
            self._api_call_limit_per_hour = _cfg.get("api_call_limit_per_hour", 30)
        except Exception as e:
            self._log(LogLevel.ERROR, f'异常: {e}')
        # ★P1: 从RUNTIME_PARAMS读取参数（支持热加载，优先于SEMANTIC_COMPREHENSION_CONFIG）
        try:
            import config as _cfg
            _rp = getattr(_cfg, 'RUNTIME_PARAMS', {})
            self._confidence_threshold = _rp.get('semantic_confidence_threshold',
                                                  self._confidence_threshold)
            self._high_confidence_sample_rate = _rp.get('semantic_high_confidence_sample_rate',
                                                        self._high_confidence_sample_rate)
            self._sample_interval = _rp.get('semantic_sample_interval', self._sample_interval)
            self._api_call_limit_per_hour = _rp.get('semantic_api_call_limit_per_hour',
                                                    self._api_call_limit_per_hour)
            self._lesson_feedback_interval = _rp.get('semantic_lesson_feedback_interval', 5)
        except Exception as _e176:
            silent_exc(_e176, where="organs/brain/PulseSemanticComprehension.py::__init__.113", level="debug")
            self._lesson_feedback_interval = 5
            self._sample_interval = 7
            self._api_call_limit_per_hour = 30
            self._lesson_feedback_interval = 5  # 每累计5条新学习记录反馈一次

        # ★v25.0统一：接入全框架终身学习引擎Hub
        self._vl_hub = None
        try:
            self._vl_hub = self._get_verification_learning_hub()
        except Exception as _e176:
            silent_exc(_e176, where="organs/brain/PulseSemanticComprehension.py::__init__.123", level="debug")
            self._vl_hub = None

        # ★P0修复：初始化所有计数器属性（之前缺失导致AttributeError）
        self._classify_count = 0
        self._low_confidence_count = 0
        self._sample_counter = 0
        self._sample_count = 0
        self._api_call_window_start = 0.0
        self._api_call_count = 0
        self._llm_call_count = 0
        self._lesson_count = 0
        self._lesson_feedback_counter = 0

        # ★属性初始化完整性补全（自动审查添加）
        self._api_lock = threading.Lock()

    # ========== 框架注入接口 ==========

    def set_qica(self, qica):
        self.qica = qica
        # ★v25.0统一：注册QICA的规则应用回调到终身学习引擎Hub
        try:
            if hasattr(qica, 'absorb_growth_rules'):
                _hub = self._get_verification_learning_hub()
                _hub.register_applier("semantic", qica.absorb_growth_rules,
                                      tag="semantic_qica")
                self._log(LogLevel.DEBUG, "QICA已注册到终身学习引擎Hub")
        except Exception as e:
            self._log(LogLevel.WARNING, f"异常已忽略（需关注）: {type(e).__name__}: {e}")

    def set_lung(self, lung):
        self.lung = lung

    def set_node_pool(self, pool):
        self.node_pool = pool

    # ========== 脉冲入口 ==========

    def on_pulse(self, pulse: dict[str, Any]) -> dict[str, Any] | None:
        event_type = pulse.get("event_type", "")
        payload = pulse.get("payload", {})

        if event_type == Event.SEMANTIC_CLASSIFY:
            return self._on_semantic_classify(payload)
        elif event_type == SystemEvent.STATUS_REQUEST:
            return self._on_status_request()

        return None

    # ========== 事件处理 ==========

    def _claim_classify_once(self, correlation_id: str) -> bool:
        """★主线第25批 T1/P2-160 第二道防线：同一 correlation_id 只分类一次。

        上游若重复投递 ``semantic.classify``，会造成「两条并行推理管线」→
        两次 SELECT_MODEL → 双回复。此处按 cid 幂等（120s 窗口）。
        开关 ENABLE_DIALOG_SELECT_MODEL_DEDUP 关闭时恒 True（零回归）。
        """
        if not correlation_id:
            return True
        try:
            import config as _cfg
            if not getattr(_cfg, "ENABLE_DIALOG_SELECT_MODEL_DEDUP", True):
                return True
        except Exception as e:
            silent_exc(e, where="organs.brain.PulseSemanticComprehension::_claim_classify_once L184", level="debug")
            return True
        try:
            import time as _time
            _now = _time.time()
            with self._classify_claim_lock:
                self._classify_claimed = {
                    _k: _v for _k, _v in self._classify_claimed.items()
                    if _now - _v < 120.0
                }
                if correlation_id in self._classify_claimed:
                    self._classify_dup_ignored += 1
                    return False
                self._classify_claimed[correlation_id] = _now
            return True
        except Exception as e:
            silent_exc(e, where="organs.brain.PulseSemanticComprehension::_claim_classify_once L199", level="debug")
            return True

    def _m424_is_test_payload(self, payload: dict) -> bool:
        """★493.424 A163：测试轮判定（is_test 或 correlation_id/message_id 命中测试 cid）。"""
        if not isinstance(payload, dict):
            return False
        if payload.get("is_test") is True:
            return True
        for _k in ("correlation_id", "message_id"):
            _cid = str(payload.get(_k) or "")
            if not _cid:
                continue
            try:
                from nucleus.dialogue_process_trace import is_test_cid as _m424_itc
                if _m424_itc(_cid):
                    return True
            except Exception as _e424i:
                silent_exc(_e424i, where="PulseSemanticComprehension._m424_is_test_payload",
                           level="debug")
        return False

    def _m49432_build_frame_single_source(self, content: str, correlation_id: str,
                                          local_intent: str, local_method: str,
                                          local_paths: list, confidence: float,
                                          now: float | None = None,
                                          low_margin: bool = False,
                                          second_intent: str = "") -> tuple[dict | None, str]:
        """★493.436 A164 WP-1：本地产出一份完整 SemanticFrame v2.1（纯结构，不改路由/答复）。

        local 结果优先；LLM 仅保留既有 llm_proposal 字段，绝不覆盖 intent/goal_action。
        失败返回 (None, reason)，由调用方只保留旧 compat + truthful_gap，不阻断旧链。
        """
        try:
            from nucleus import semantic_frame_v2 as _sfw
            from nucleus import intent_capability_table as _ictw
            from nucleus import capability_plan as _cpw
            from nucleus.qica.IntentChannels import ALL_INTENTS as _all_ints
            _intent = str(local_intent or "一般对话").strip()[:80] or "一般对话"
            try:
                _conf = float(confidence)
            except (TypeError, ValueError) as _ecw:
                silent_exc(_ecw, "PulseSemanticComprehension.m49432.conf", level="debug")
                _conf = 0.0
            if not (_conf == _conf):
                _conf = 0.0
            _conf = max(0.0, min(1.0, _conf))
            _row = _ictw.lookup(_intent)
            _act = _row.get("primary_action")
            if _act not in _sfw.GOAL_ACTIONS:
                _act = "none"
            _caps = [c for c in (_row.get("capability_ids") or [])
                     if c in _sfw.EXECUTOR_CAPABILITY_IDS]
            _cap = _caps[0] if _caps else "multi_step"
            _prov = _cpw._PROVIDERS.get(_cap)
            if not _prov:
                _prov = "multi_step:plan" if _cap == "multi_step" else f"{_cap}:default"
            _prov = _cpw.resolve_provider_alias(_prov)
            _mode = ("search" if _cap == "external_search"
                     else ("action" if _cap == "tool_execute" else "read"))
            _ro = _cap not in ("external_search", "tool_execute")
            _route = _sfw._INTENT_TO_ROUTE.get(_intent, "知识")
            _paths = [str(_x) for _x in (local_paths or ["/知识"])
                      if isinstance(_x, str)][:3] or ["/知识"]
            # ★493.449 A164 G2-WP1：execution 置信度填值（开关默认关；关=旧逻辑逐字不变）
            _m49448_fill = False
            try:
                import config as _c49448
                _m49448_fill = bool(getattr(_c49448, "ENABLE_M49448_EXECUTION_FILL", False))
            except Exception as _e49448c:
                silent_exc(_e49448c, "PulseSemanticComprehension.m49448.cfg", level="debug")
                _m49448_fill = False
            _unc = []
            if _conf < 0.5:
                _unc.append("low_intent_conf")
            _exec_conf = 0.0
            _prov_out = _prov
            if _m49448_fill:
                # 规则：能力行 available + action 非 none + 可解析 cap(非 multi_step) + provider 可用
                _status_ok = (_row.get("status") == "available")
                _action_ok = (_act in _sfw.GOAL_ACTIONS and _act != "none")
                _cap_ok = bool(_caps) and (_cap != "multi_step")
                _provider_ok = bool(_prov) and (".py:" not in str(_prov))
                _exec_ok = _status_ok and _action_ok and _cap_ok and _provider_ok
                _exec_conf = 1.0 if _exec_ok else 0.0
                if not _exec_ok:
                    _unc.append("executor_unavailable")
                # provider 不可用（空/含 .py:）时帧仍需合法：executor.provider 沿用既有兜底别名
                if not _provider_ok:
                    _prov_out = ("multi_step:plan" if _cap == "multi_step"
                                 else f"{_cap}:default")
            else:
                if _act == "none" or not _caps:
                    _unc.append("executor_unavailable")
            if _intent not in _all_ints:
                _unc.append("ambiguous_intent")
            # 去重保序、保持 UNCERTAINTY_ENUMS 合法
            _unc_dedup = []
            for _u in _unc:
                if _u not in _unc_dedup and _u in _sfw.UNCERTAINTY_ENUMS:
                    _unc_dedup.append(_u)
            _unc = _unc_dedup
            _sf = _sfw.build_semantic_frame(
                raw_text=content, cid=str(correlation_id or ""),
                classification={
                    "intent_type": _intent,
                    "suggested_method": str(local_method or "knowledge_retrieve"),
                    "knowledge_paths": _paths,
                    "confidence": _conf,
                    "semantic_mapping_version": "v2_1_20261224",
                    # ★493.446 A164 G1：低 margin / 第二意图透传给纯函数帧构建
                    "low_margin": bool(low_margin),
                    "second_intent": str(second_intent or ""),
                },
                now=float(now if now is not None else time.time()),
                schema_version=_sfw.SCHEMA_VERSION_V21,
                goal_action=_act,
                slots={_k: "" for _k in _sfw.SLOT_KEYS},
                intent={"qica_raw": _intent, "mapped": _route,
                        "route_key_8": _route, "source": "local"},
                executor={"capability_id": _cap, "provider": _prov_out,
                          "mode": _mode, "read_only": bool(_ro)},
                confidences={"intent_confidence": _conf, "evidence_confidence": 0.0,
                             "execution_confidence": _exec_conf},
                uncertainties=_unc,
            )
            if not isinstance(_sf, dict):
                return None, "build_none"
            _ok, _why = _sfw.validate_semantic_frame(_sf)
            if not _ok:
                return None, str(_why or "validate_failed")
            return _sf, ""
        except Exception as _ew:
            silent_exc(_ew, "PulseSemanticComprehension._m49432_build_frame_single_source",
                       level="debug")
            return None, "exception"

    def _on_semantic_classify(self, payload: dict) -> dict[str, Any]:
        """处理大脑皮层发来的语义分类请求（增强版：整体异常保护）"""
        content = payload.get("content", "")
        user_name = payload.get("user_name", "用户")
        correlation_id = payload.get("correlation_id", "")
        # ★493.424 A163：测试轮标记（结果仍正常返回主链，只隔离长期学习写入）
        _m424_is_test = self._m424_is_test_payload(payload)
        if _m424_is_test:
            self._log(LogLevel.DEBUG,
                      f"[A163][测试隔离] 语义理解跳过测试轮学习写入 cid={str(correlation_id or '')[:24]}")
        # ★493.364 刀2(A65)：L2 语义理解耗时观测（入口 start）
        _m364_l2_t0 = time.perf_counter()
        # ★493.11-2：稳定会话键（QICA 按此分桶，避免 A 的「它呢」绑到 B 的上一轮）
        session_id = (payload.get("session_id") or payload.get("user_id")
                      or user_name or "用户")
        # ★493.13-4：Cortex 注入的显式上下文器官（长程指代接线）
        _ctx_organ = payload.get("context_organ")
        _ctx_organ_age = payload.get("context_organ_age")
        _ctx_organ_conf = payload.get("context_organ_confidence")

        # ★主线第25批 T1/P2-160 第二道防线：同一轮只分类一次
        if not self._claim_classify_once(correlation_id):
            self._log(LogLevel.INFO,
                      f"重复分类防护: 本轮已分类过，忽略重复请求 "
                      f"cid={str(correlation_id)[:16]}")
            return {"status": "duplicate_classify_ignored",
                    "correlation_id": correlation_id}

        if not content:
            # 空内容直接返回
            self._emit(QICAEvent.CLASSIFY_RESULT, {
                "raw_input": content,
                "channel": "fast",
                "intent_type": "空输入",
                "wake_organs": ["mouth"],
                "need_reasoner": False,
                "matched_rule_id": "",
                "correlation_id": correlation_id,
                "user_name": user_name,
                "suggested_method": "rule_reason",
                "knowledge_paths": ["/身份/自我"],
                "confidence": 0.9,
                "source": "empty",
            }, priority=7, layer="L2")
            try:
                from nucleus import dialog_latency_trace as _dlt364e
                _dlt364e.record(correlation_id, "semantic_classify", "L2",
                                "PulseSemanticComprehension", "end_empty", now=time.time(),
                                elapsed_ms=(time.perf_counter() - _m364_l2_t0) * 1000.0)
            except Exception as _e364e:
                silent_exc(_e364e, "semantic_classify.a65_empty_end", level="debug")
            return {"status": "empty"}

        try:
            # GIL-dependent atomic increment (safe on CPython 3.11/3.12, review before free-threaded migration)
            self._classify_count += 1
            try:
                from nucleus import dialog_latency_trace as _dlt364b
                _dlt364b.record(correlation_id, "semantic_classify", "L2",
                                "PulseSemanticComprehension", "start")
            except Exception as _e364b:
                silent_exc(_e364b, "semantic_classify.a65_start", level="debug")

            # 1. 本地分类（调用QICA）
            local_result = self._local_classify(
                content, user_name, correlation_id, session_id,
                context_organ=_ctx_organ,
                context_organ_age=_ctx_organ_age,
                context_organ_confidence=_ctx_organ_conf,
                is_test=_m424_is_test)
            # ★493.338 刀1：QICA.classify_internal 返回 task_type，消费方原先只读 intent_type
            local_intent = self._m338_local_intent(local_result)
            local_method = local_result.get("suggested_method", "knowledge_retrieve")
            local_paths = local_result.get("knowledge_paths", ["/知识"])
            # ★493.446 A164 G1：低 margin 澄清信号（来自 QICA fuse 直透传；缺字段按 False/空）
            _m49446_low_margin = bool(local_result.get("low_margin")) if isinstance(local_result, dict) else False
            _m49446_second_intent = str(local_result.get("second_intent") or "") if isinstance(local_result, dict) else ""

            # 2. 计算本地置信度
            confidence = self._calculate_confidence(local_result, content)

            # 3. 判断是否需要大模型介入
            need_llm = False
            reason = ""
            if confidence < self._confidence_threshold:
                need_llm = True
                reason = "low_confidence"
                # GIL-dependent atomic increment (safe on CPython 3.11/3.12, review before free-threaded migration)
                self._low_confidence_count += 1
            else:
                # 高置信度抽样防漂移
                # GIL-dependent atomic increment (safe on CPython 3.11/3.12, review before free-threaded migration)
                self._sample_counter += 1
                if self._sample_counter >= self._sample_interval:
                    self._sample_counter = 0
                    need_llm = True
                    reason = "high_confidence_sample"
                    # GIL-dependent atomic increment (safe on CPython 3.11/3.12, review before free-threaded migration)
                    self._sample_count += 1

            # ★493.416补正 B1：local_done_ms（本地分类/置信度/need_llm 判定完成，进入 LLM/异步分流前）
            _m416_stage_latency(correlation_id, _m364_l2_t0, "local_done_ms")
            # ★493.397 R0：LLM 调用/覆写前本地快照（只读影子用，不参与决策）
            _r0_before = {"intent": local_intent, "method": local_method,
                          "paths": list(local_paths), "confidence": confidence}
            _r0_raw_before = str(local_intent or "")[:40]
            _r0_proposal = None
            _r0_applied = None
            _r0_reject_reason = ""
            _m49410_proposal_only = False
            # 4. 如果需要大模型，调用并比对
            llm_result = None
            _m49391_gate_reason = "not_called"   # ★493.391 影子观测：真实分支原因，不伪造
            _m49391_shadow_intent = ""
            # ★493.355 刀3(A79)：自评类输入本地拦截（不送 LLM 语义判定）
            if need_llm and self._m355_is_self_eval(content):
                need_llm = False
                _m49391_gate_reason = "self_eval_blocked"
                self._log(LogLevel.DEBUG,
                          f"[493.355][A79] 自评类输入本地拦截 content={content[:40]} "
                          f"local_intent={local_intent}")
            # ★493.406 WP-B：保守消费灰度判定（默认全关/PCT0；同源 helper consume_bucket_hit）
            try:
                import config as _c406
                _consume_flag = bool(getattr(_c406, "ENABLE_M49401_PROPOSAL_CONSUME", False))
                _arb_on406 = bool(getattr(_c406, "ENABLE_M49401_REQUEST_ARBITRATOR", False))
                _pct406 = getattr(_c406, "M49401_PROPOSAL_CONSUME_PCT", 0)
                _salt406 = getattr(_c406, "M49401_PROPOSAL_CONSUME_SALT", "m49401_consume")
            except Exception as _e403cfg:
                silent_exc(_e403cfg, "PulseSemanticComprehension.wp-b.flags", level="debug")
                _consume_flag, _arb_on406, _pct406, _salt406 = False, False, 0, "m49401_consume"
            _consume_bucket = False
            _consume_gate406 = None
            _consume_active_handled = False
            if _consume_flag:
                if not _arb_on406:
                    _consume_gate406 = "arbiter_off"
                elif not need_llm:
                    _consume_gate406 = "no_llm"
                else:
                    try:
                        from nucleus.request_arbitrator import consume_bucket_hit as _cbh406
                        _consume_bucket = bool(_cbh406(correlation_id, _pct406, _salt406))
                    except Exception as _e406b:
                        silent_exc(_e406b, "PulseSemanticComprehension.wp-b.bucket", level="debug")
                        _consume_bucket = False
                    if not _consume_bucket:
                        _consume_gate406 = "pct_miss"
            # ★493.416 S3：模式矩阵（仅模式 #4 异步影子；消费/旧覆写强制同步）
            _m416_async_flag = False
            _m416_override_proposal = True
            _m416_override_consume = False
            try:
                import config as _c416m
                _m416_async_flag = bool(getattr(
                    _c416m, "ENABLE_M49416_SEMANTIC_SHADOW_ASYNC", False))
                _m416_override_proposal = bool(getattr(
                    _c416m, "ENABLE_LLM_OVERRIDE_PROPOSAL", True))
                _m416_override_consume = bool(getattr(
                    _c416m, "ENABLE_LLM_OVERRIDE_PROPOSAL_CONSUME", False))
            except Exception as _e416m:
                silent_exc(_e416m, "PulseSemanticComprehension.m416.mode_cfg", level="debug")
            _m416_shadow_async = False
            if need_llm and _m416_async_flag:
                if _consume_flag or _m416_override_consume:
                    if "consume" not in _M416_ASYNC_WARNED_REASONS:
                        _M416_ASYNC_WARNED_REASONS.add("consume")
                        self._log(LogLevel.WARNING,
                                  "[493.416] 异步总闸已开但存在 CONSUME 开关 ⇒ 忽略异步，强制同步")
                elif not _m416_override_proposal:
                    if "override_off" not in _M416_ASYNC_WARNED_REASONS:
                        _M416_ASYNC_WARNED_REASONS.add("override_off")
                        self._log(LogLevel.WARNING,
                                  "[493.416] 异步总闸已开但 ENABLE_LLM_OVERRIDE_PROPOSAL=False "
                                  "⇒ 忽略异步，强制同步")
                else:
                    _m416_shadow_async = True
            _m49391_gate_ok = False
            _m49391_gate_why = ""
            if need_llm and _m416_shadow_async:
                # ★493.416 S3：本地结果立即定稿；影子 LLM 只交专用有界池写旁路
                self._m416_submit_shadow({
                    "correlation_id": correlation_id,
                    "content": content,
                    "user_name": user_name,
                    "is_test": bool(_m424_is_test),
                    "message_id": str(payload.get("message_id") or ""),
                    "local_intent": local_intent,
                    "local_method": local_method,
                    "local_paths": list(local_paths) if isinstance(local_paths, (list, tuple))
                                   else [str(local_paths)],
                    "local_conf": confidence,
                    "session_key": session_id,
                    "before": dict(_r0_before),
                    "reason": reason,
                    "enum": list(self._get_intent_enum()),
                })
                _m49391_gate_reason = "shadow_async_pending"
                _m49391_shadow_intent = ""
                _r0_proposal = None
                _r0_applied = False
                _r0_reject_reason = ""
            if need_llm and not _m416_shadow_async:
                self._m49463_set_call_reason("no_llm_result")
                llm_result = self._call_llm_for_semantics(content, user_name)
                if llm_result:
                    # 记录比对差异（★493.424 A163：测试轮不调用 _record_lesson）
                    if not _m424_is_test:
                        self._record_lesson(content, local_intent, local_method, local_paths,
                                            llm_result, confidence, reason,
                                            correlation_id=correlation_id, is_test=False)
                    _llm_intent = llm_result.get("intent")
                    _m49391_shadow_intent = "" if _llm_intent is None else str(_llm_intent)
                    _llm_conf = float(llm_result.get("confidence") or 0.0)
                    _enum337 = self._get_intent_enum()
                    _consume_active = bool(_consume_flag and _arb_on406 and _consume_bucket
                                           and isinstance(llm_result, dict))
                    if _llm_intent and _llm_intent not in _enum337:
                        _m49391_gate_reason = "enum_invalid"
                        _m49391_gate_ok, _m49391_gate_why = False, "enum_invalid"
                        self._log(LogLevel.WARNING,
                                  f"[493.337] LLM 意图 {_llm_intent!r} 不在本轮枚举内 ⇒ 丢弃，"
                                  f"保留本地 {local_intent!r} conf={confidence:.3f}")
                    else:
                        _m49391_gate_ok, _m49391_gate_why = self._m337_override_allowed(
                            local_intent, confidence, _llm_intent, _llm_conf, _enum337,
                            session_key=session_id,
                            llm_method=llm_result.get("method"),
                            llm_paths=llm_result.get("paths"))
                        _m49391_gate_reason = str(_m49391_gate_why or "enum_invalid")
                    if _consume_active:
                        # ★493.406：消费路径只构造/仲裁一次；仅 gate_ok 且仲裁通过才逐字段采纳
                        _consume_active_handled = True
                        _pb406 = None
                        _arb_ok406, _arb_why406 = False, "op_not_allowed_for_stage"
                        try:
                            from organs.brain.PulseAllAssistanceContract import (
                                build_semantic_proposal as _bsp406,
                                arbitrate_semantic_proposal as _asp406,
                            )
                            _lung406 = getattr(self, "lung", None)
                            _model406 = str(getattr(_lung406, "model_name", "") or "")[:80] if _lung406 else ""
                            _pb406 = _bsp406(
                                correlation_id=correlation_id,
                                local_value_before=_r0_before,
                                llm_result=llm_result,
                                provider="lung.analyze_semantics",
                                model=_model406, prompt_hash="", now=time.time())
                            _arb_ok406, _arb_why406 = _asp406(
                                _pb406, intent_enum=self._get_intent_enum(),
                                method_enum=_r0_method_enum())
                        except Exception as _e406p:
                            silent_exc(_e406p, "PulseSemanticComprehension.wp-b.proposal", level="debug")
                            _arb_ok406, _arb_why406 = False, "op_not_allowed_for_stage"
                        _apply406 = bool(_m49391_gate_ok and _arb_ok406 and isinstance(_pb406, dict))
                        _rej406 = ""
                        if not _arb_ok406:
                            _rej406 = str(_arb_why406 or "op_not_allowed_for_stage")
                            _consume_gate406 = f"rejected:{_rej406}"[:64]
                        elif not _m49391_gate_ok:
                            _rej406 = str(_m49391_gate_why or _m49391_gate_reason or "gate")
                            _consume_gate406 = f"gate:{_rej406}"[:64]
                        else:
                            _rej406 = ""
                            _consume_gate406 = "applied"
                        if _apply406:
                            _ops406 = (_pb406.get("proposal") or {}) if isinstance(_pb406, dict) else {}
                            _new_intent406 = local_intent
                            _ic406 = _ops406.get("intent_candidates_add")
                            if isinstance(_ic406, list) and _ic406 and isinstance(_ic406[0], dict):
                                _ni = _ic406[0].get("intent")
                                if isinstance(_ni, str) and _ni:
                                    _new_intent406 = _ni
                            _new_method406 = local_method
                            _ms406 = _ops406.get("method_suggestion")
                            if isinstance(_ms406, dict) and isinstance(_ms406.get("method"), str):
                                _new_method406 = _ms406["method"]
                            _new_paths406 = local_paths
                            _ps406 = _ops406.get("path_suggestion")
                            if isinstance(_ps406, dict) and isinstance(_ps406.get("paths"), list):
                                _new_paths406 = list(_ps406["paths"])
                            _new_conf406 = confidence
                            _pc406 = _pb406.get("confidence")
                            if isinstance(_pc406, (int, float)) and not isinstance(_pc406, bool)                                     and 0.0 <= float(_pc406) <= 1.0:
                                _new_conf406 = float(_pc406)
                            _old_intent406 = local_intent
                            local_intent = _new_intent406
                            local_method = _new_method406
                            local_paths = _new_paths406
                            confidence = _new_conf406
                            try:
                                if not _m424_is_test:
                                    self._record_semantic_override(
                                        content, _old_intent406, local_intent, confidence, _llm_conf)
                            except Exception as _e406rec:
                                silent_exc(_e406rec, "PulseSemanticComprehension.wp-b.record", level="debug")
                            if isinstance(_pb406, dict):
                                _pb406 = dict(_pb406)
                                _pb406["applied"] = True
                                _pb406["reject_reason"] = ""
                            _r0_proposal, _r0_applied, _r0_reject_reason = _pb406, True, ""
                        else:
                            if isinstance(_pb406, dict):
                                _pb406 = dict(_pb406)
                                _pb406["applied"] = False
                                _pb406["reject_reason"] = _rej406
                            _r0_proposal, _r0_applied, _r0_reject_reason = _pb406, False, _rej406
                    else:
                        # ★493.410 WP-C3B：legacy 路径按开关分流
                        _m49410_override_proposal = True
                        try:
                            import config as _c410_ov
                            _m49410_override_proposal = bool(getattr(
                                _c410_ov, "ENABLE_LLM_OVERRIDE_PROPOSAL", True))
                        except Exception as _e410_ov:
                            silent_exc(_e410_ov,
                                       "PulseSemanticComprehension.classify.override_prop_switch",
                                       level="debug")
                            _m49410_override_proposal = True
                        if _m49410_override_proposal:
                            # 只记提案标志，不改主链字段/不 bump/不记录 override
                            _m49410_proposal_only = True
                        else:
                            # 旧逻辑回滚（逐字保留）
                            if _m49391_gate_ok:
                                _old_intent = local_intent
                                local_intent = _llm_intent
                                local_method = llm_result.get("method", local_method)
                                local_paths = llm_result.get("paths", local_paths)
                                confidence = _llm_conf
                                if not _m424_is_test:
                                    self._record_semantic_override(
                                        content, _old_intent, _llm_intent, confidence, _llm_conf)
                            elif _llm_intent == local_intent and _llm_conf > confidence:
                                confidence = _llm_conf
                else:
                    _rr463 = self._m49463_get_call_reason("no_llm_result")
                    _m49391_gate_reason = (
                        _rr463 if _rr463 in ("quota_exhausted", "non_dict_response")
                        else "no_llm_result")
                    if _consume_flag and _consume_gate406 is None:
                        _consume_gate406 = "no_llm"
            # ★493.416补正 B1：llm_done_ms（同步=LLM处理/比对块结束；异步=主线程派发结束，不等 worker）
            _m416_stage_latency(correlation_id, _m364_l2_t0, "llm_done_ms")
            if _consume_flag and _consume_gate406 is None:
                _consume_gate406 = "no_llm" if not isinstance(llm_result, dict) else None
            # ★493.397 R0：LLM override 完成之后只读影子提案+模拟仲裁（永不消费、不改主链）
            try:
                import config as _r0_cfg
                _r0_on = bool(getattr(_r0_cfg, "ENABLE_R0_PROPOSAL_SHADOW", True))
                _r0_consume = bool(getattr(_r0_cfg, "ENABLE_LLM_OVERRIDE_PROPOSAL_CONSUME", False))
            except Exception as _e_r0c:
                silent_exc(_e_r0c, "PulseSemanticComprehension.r0.flags", level="debug")
                _r0_on, _r0_consume = True, False
            if _r0_consume:
                try:
                    global _R0_CONSUME_WARNED
                    if not _R0_CONSUME_WARNED:
                        _R0_CONSUME_WARNED = True
                        self._log(LogLevel.WARNING,
                                  "[493.397][R0] ENABLE_LLM_OVERRIDE_PROPOSAL_CONSUME=True 被忽略："
                                  "R0 仅影子、永不消费（行为零变化）")
                except Exception as _e_r0w:
                    silent_exc(_e_r0w, "PulseSemanticComprehension.r0.consume_warn", level="debug")
            if _r0_on and need_llm and isinstance(llm_result, dict) and not _consume_active_handled:
                try:
                    _r0_lung = getattr(self, "lung", None)
                    _r0_model = str(getattr(_r0_lung, "model_name", "") or "")[:80] if _r0_lung else ""
                    _r0_out = _r0_build_shadow(
                        correlation_id, _r0_before, llm_result,
                        intent_enum=self._get_intent_enum(),
                        method_enum=_r0_method_enum(),
                        provider="lung.analyze_semantics",
                        model=_r0_model, prompt_hash="", now=time.time())
                    _r0_proposal = _r0_out.get("llm_proposal")
                    _r0_applied = _r0_out.get("llm_applied")
                    _r0_reject_reason = str(_r0_out.get("llm_reject_reason") or "")
                except Exception as _e_r0s:
                    self._log(LogLevel.DEBUG,
                              f"[493.397][R0] 影子提案异常（忽略，不改主链）: "
                              f"{type(_e_r0s).__name__}: {_e_r0s}")
                    _r0_proposal, _r0_applied, _r0_reject_reason = None, None, ""
            # ★493.410 WP-C3B：legacy 仅提案模式——复用/补构造 R0 契约提案，禁止改主链
            if _m49410_proposal_only and need_llm and isinstance(llm_result, dict):
                if not isinstance(_r0_proposal, dict):
                    try:
                        _p410_lung = getattr(self, "lung", None)
                        _p410_model = (str(getattr(_p410_lung, "model_name", "") or "")[:80]
                                       if _p410_lung else "")
                        _p410_out = _r0_build_shadow(
                            correlation_id, _r0_before, llm_result,
                            intent_enum=self._get_intent_enum(),
                            method_enum=_r0_method_enum(),
                            provider="lung.analyze_semantics",
                            model=_p410_model, prompt_hash="", now=time.time())
                        _r0_proposal = _p410_out.get("llm_proposal")
                        _r0_reject_reason = str(_p410_out.get("llm_reject_reason") or "")
                    except Exception as _e410_sp:
                        self._log(LogLevel.DEBUG,
                                  f"[493.410] 补构造语义提案异常（忽略）: "
                                  f"{type(_e410_sp).__name__}: {_e410_sp}")
                _r0_applied = False
                if isinstance(_r0_proposal, dict):
                    _r0_proposal = dict(_r0_proposal)
                    _r0_proposal["applied"] = False
                    _rr410 = str(_r0_reject_reason or _r0_proposal.get("reject_reason")
                                 or "R0_shadow_only")
                    _r0_proposal["reject_reason"] = _rr410
                    _r0_reject_reason = _rr410
                elif not _r0_reject_reason:
                    _r0_reject_reason = "R0_shadow_only"
                self._log(LogLevel.INFO,
                          f"[493.410] 语义LLM仅提案不覆写主链 "
                          f"gate={_m49391_gate_why or _m49391_gate_reason or 'unknown'} "
                          f"proposal_reason={_r0_reject_reason or 'R0_shadow_only'}")
            # ★493.471 L11：被三闸/输出验证拦下的 LLM 提案摘要留存（不外发）
            _m49471_proposal_summary = None
            try:
                import config as _c49471ps
                if bool(getattr(_c49471ps, "M49471_SEMANTIC_CACHE_GUARD", False)):
                    from nucleus.llm.semantic_cache import (
                        build_proposal_summary as _m49471_bps,
                        remember_proposal_summary as _m49471_rps,
                    )
                    _m49471_ps_src = (llm_result if isinstance(llm_result, dict)
                                      else (_r0_proposal if isinstance(_r0_proposal, dict)
                                            else None))
                    if _m49471_ps_src is not None:
                        _m49471_proposal_summary = _m49471_bps(
                            _m49471_ps_src,
                            local_intent=str(local_intent or ""),
                            local_method=str(local_method or ""),
                            reject_reason=str(_r0_reject_reason or _m49391_gate_why
                                              or _m49391_gate_reason or ""),
                            gate_ok=(False if str(_m49391_gate_why or "") not in ("", "ok")
                                     else None))
                        if isinstance(_m49471_proposal_summary, dict):
                            _m49471_rps(str(correlation_id or ""),
                                        _m49471_proposal_summary,
                                        session_key=str(session_id or ""))
            except Exception as _e49471ps:
                silent_exc(_e49471ps, "PulseSemanticComprehension.m49471.proposal_summary",
                           level="debug")
                _m49471_proposal_summary = None
            # ★493.391：LLM override 完成之后、发射 CLASSIFY_RESULT 之前的只读影子拒识
            _m49391_shadow = evaluate_reject_shadow(
                local_intent, confidence, bool(need_llm), _m49391_gate_reason,
                _m49391_shadow_intent,
                threshold=float(getattr(self, "M4939_REJECT_SHADOW_CONF",
                                        M4939_REJECT_SHADOW_CONF)))

            # ★178批 刀4：外部依赖度埋点——语义理解判定（need_llm 即是否外部 LLM）计数
            from nucleus.field.external_dependency_observe import observe_semantic_decision
            observe_semantic_decision(need_llm)

            # ★493.436 A164 WP-1：语义帧 v2.1 唯一产出（默认关；开=只增帧/frame_id，不改答复）
            _m49432_single = False
            try:
                import config as _c49432
                _m49432_single = bool(getattr(_c49432, "ENABLE_M49432_FRAME_SINGLE_SOURCE", False))
            except Exception as _e49432c:
                silent_exc(_e49432c, "PulseSemanticComprehension.m49432.cfg", level="debug")
                _m49432_single = False
            _m49432_extra: dict[str, Any] = {}
            if _m49432_single and isinstance(content, str) and content.strip():
                _m49432_lint = str((_r0_before or {}).get("intent") or local_intent or "")
                _m49432_lmeth = str((_r0_before or {}).get("method") or local_method or "")
                _m49432_lpaths = (_r0_before or {}).get("paths") or local_paths
                _m49432_lconf = (_r0_before or {}).get("confidence", confidence)
                _m49432_frame, _m49432_why = self._m49432_build_frame_single_source(
                    content, str(correlation_id or ""), _m49432_lint, _m49432_lmeth,
                    list(_m49432_lpaths or ["/知识"]), _m49432_lconf, now=time.time(),
                    low_margin=_m49446_low_margin,
                    second_intent=_m49446_second_intent)
                if isinstance(_m49432_frame, dict):
                    _m49432_fid = str(_m49432_frame.get("frame_id") or "")
                    from nucleus.semantic_frame_v2 import (
                        semantic_frame_digest as _m49432_dig,
                    )
                    _m49432_extra["semantic_frame"] = _m49432_frame
                    _m49432_extra["frame_id"] = _m49432_fid
                    _m49432_extra["semantic_frame_digest"] = _m49432_dig(_m49432_frame, 200)
                    self._log(LogLevel.DEBUG,
                              f"[493.436][WP-1] semantic_frame produced frame_id={_m49432_fid} "
                              f"cid={str(correlation_id or '')[:24]}")
                    try:
                        from nucleus.request_arbitrator import remember_shadow as _m49432_rem
                        _m49432_rem(str(correlation_id or ""), frame=_m49432_frame)
                    except Exception as _e49432rem:
                        silent_exc(_e49432rem, "PulseSemanticComprehension.m49432.remember",
                                   level="debug")
                else:
                    _m49432_extra["semantic_frame_truthful_gap"] = str(_m49432_why or "validate_failed")[:120]
                    _m49432_extra["truthful_gap"] = str(_m49432_why or "validate_failed")[:120]
                    self._log(LogLevel.WARNING,
                              f"[493.436][WP-1] semantic_frame truthful_gap "
                              f"reason={_m49432_why} cid={str(correlation_id or '')[:24]}")

            # ★493.403 WP-A：语义 v2 影子帧/能力计划（只读旁路、默认关、异常零外抛；不改主链变量）
            _m49401_extra = {}
            try:
                import config as _c403
                if (bool(getattr(_c403, "ENABLE_M49401_SEMANTIC_FRAME", False))
                        and not _m49432_single
                        and isinstance(content, str) and content.strip()):
                    from nucleus.semantic_frame_v2 import (
                        build_semantic_frame as _b_sf403,
                        semantic_frame_digest as _sf_dig403,
                    )
                    from nucleus.request_arbitrator import remember_shadow as _rem403
                    _sf403 = _b_sf403(
                        raw_text=content, cid=str(correlation_id or ""),
                        classification={
                            "intent_type": local_intent,
                            "suggested_method": local_method,
                            "knowledge_paths": local_paths,
                            "confidence": confidence,
                            "semantic_mapping_version": "v1_20261219",
                        },
                        now=time.time())
                    if isinstance(_sf403, dict):
                        _sf_dig = _sf_dig403(_sf403)
                        _cp_dig = None
                        if bool(getattr(_c403, "ENABLE_M49401_CAPABILITY_PLAN", False)):
                            from nucleus.capability_plan import (
                                build_shadow_plan as _b_cp403,
                                capability_plan_digest as _cp_dig403,
                            )
                            _cp403 = _b_cp403(_sf403)
                            if _cp403 is not None:
                                _cp_dig = _cp_dig403(_cp403)
                        if _sf_dig:
                            _m49401_extra["semantic_frame_digest"] = _sf_dig
                        if _cp_dig:
                            _m49401_extra["capability_plan_digest"] = _cp_dig
                        _rem403(str(correlation_id or ""), frame=_sf403, plan_digest=_cp_dig)
            except Exception as _e403sf:
                self._log(LogLevel.DEBUG,
                          f"[493.403][WP-A] semantic_frame shadow 异常（忽略）: "
                          f"{type(_e403sf).__name__}: {_e403sf}")

            if _consume_flag and isinstance(_consume_gate406, str) and _consume_gate406:
                _m49401_extra["proposal_consume_gate"] = _consume_gate406[:64]
            # 5. 发射结果给大脑皮层
            self._emit(QICAEvent.CLASSIFY_RESULT, {
                "raw_input": content,
                "channel": local_result.get("channel", "deep"),
                "intent_type": local_intent,
                "wake_organs": local_result.get("wake_organs", ["mouth"]),
                "need_reasoner": local_result.get("need_reasoner", False),
                "matched_rule_id": local_result.get("matched_rule_id", ""),
                "correlation_id": correlation_id,
                "user_name": user_name,
                "suggested_method": local_method,
                "knowledge_paths": local_paths,
                "confidence": confidence,
                "source": "semantic_comprehension",
                "llm_used": need_llm,
                "llm_reason": reason if need_llm else "",
                # ★493.391 影子拒识字段（只追加观测，不改原有路由/答复）
                "reject_shadow": bool(_m49391_shadow["reject_shadow"]),
                "reject_reasons": list(_m49391_shadow["reject_reasons"]),
                "llm_gate_reason": _m49391_shadow["llm_gate_reason"],
                "llm_shadow_intent": _m49391_shadow["llm_shadow_intent"],
                # ★493.397 R0 影子提案 trace 字段（只追加，原有键值不变）
                "qica_intent_raw_before_llm": _r0_raw_before,
                "llm_proposal": _r0_proposal,
                "llm_applied": _r0_applied,
                "llm_reject_reason": _r0_reject_reason,
                **({"llm_proposal_summary": _m49471_proposal_summary}
                   if isinstance(_m49471_proposal_summary, dict) else {}),
                # ★493.403 WP-A 四影子摘要（仅开关开且有值时写入；全关时零新增键）
                **_m49401_extra,
                # ★493.436 WP-1 帧唯一产出（仅开关开且有值时写入；关时零新增键）
                **_m49432_extra,
            }, priority=7, layer="L2")

            # ★493.416补正 B1：emit_done_ms（emit 之后、既有 end/end_error 之前）
            _m416_stage_latency(correlation_id, _m364_l2_t0, "emit_done_ms")
            self._log(LogLevel.INFO,
                     f"语义理解: intent={local_intent}, confidence={confidence:.2f}, "
                     f"llm_used={need_llm}({reason}), method={local_method}")

            try:
                from nucleus import dialog_latency_trace as _dlt364s
                _m364_el = (time.perf_counter() - _m364_l2_t0) * 1000.0
                _dlt364s.record(correlation_id, "semantic_classify", "L2",
                                "PulseSemanticComprehension", "end",
                                elapsed_ms=_m364_el)
                self._log(LogLevel.DEBUG,
                          f"[493.364][A65] L2 semantic_classify elapsed={time.perf_counter() - _m364_l2_t0:.4f}s cid={str(correlation_id)[:16]}")
            except Exception as _e364s:
                silent_exc(_e364s, "semantic_classify.a65_end", level="debug")
            return {
                "status": "classified",
                "intent_type": local_intent,
                "confidence": confidence,
                "llm_used": need_llm,
            }
        except Exception as _e:
            try:
                from nucleus import dialog_latency_trace as _dlt364x
                _dlt364x.record(correlation_id, "semantic_classify", "L2",
                                "PulseSemanticComprehension", "end_error",
                                elapsed_ms=(time.perf_counter() - _m364_l2_t0) * 1000.0)
                self._log(LogLevel.DEBUG,
                          f"[493.364][A65] L2 semantic_classify elapsed={time.perf_counter() - _m364_l2_t0:.4f}s error={type(_e).__name__}")
            except Exception as _e364x:
                silent_exc(_e364x, "semantic_classify.a65_err_end", level="debug")
            self._log(LogLevel.ERROR, f"语义理解器异常: {_e}")
            # 异常时降级为不调用大模型的简单结果
            self._emit(QICAEvent.CLASSIFY_RESULT, {
                "raw_input": content,
                "channel": "fast",
                "intent_type": "一般对话",
                "wake_organs": ["mouth"],
                "need_reasoner": False,
                "matched_rule_id": "",
                "correlation_id": correlation_id,
                "user_name": user_name,
                "suggested_method": "knowledge_retrieve",
                "knowledge_paths": ["/知识"],
                "confidence": 0.3,
                "source": "semantic_comprehension_fallback",
                "llm_used": False,
            }, priority=7, layer="L2")
            return {"status": "fallback", "intent_type": "一般对话", "confidence": 0.3}

    def _m338_local_intent(self, local_result: dict) -> str:
        """★493.338 刀1：task_type 优先、intent_type 兼容；都缺则 WARNING 后回落。"""
        _r = local_result if isinstance(local_result, dict) else {}
        _v = _r.get("task_type") or _r.get("intent_type")
        if not _v:
            self._log(LogLevel.WARNING,
                      "[493.338] 本地分类结果既无 task_type 也无 intent_type ⇒ 回落一般对话")
            return "一般对话"
        return str(_v)

    def _local_classify(self, content: str, user_name: str, correlation_id: str,
                        session_id: str = "", context_organ: str = None,
                        context_organ_age: int = None,
                        context_organ_confidence: float = None,
                        is_test: bool = False) -> dict:
        """调用QICA进行本地分类（493.11-2：带稳定 session_id 分桶；493.13-4：透传 context_organ）"""
        if not self.qica:
            # QICA未注入，返回兜底
            return {
                "channel": "fast",
                "intent_type": "一般对话",
                "wake_organs": ["mouth"],
                "need_reasoner": False,
                "matched_rule_id": "",
                "suggested_method": "knowledge_retrieve",
                "knowledge_paths": ["/知识"],
            }

        # 直接调用QICA的分类方法（内部方法，但已实现）
        try:
            result = self.qica.classify_internal({
                "content": content,
                "user_name": user_name,
                "correlation_id": correlation_id,
                "is_test": bool(is_test),          # ★493.424 A163：测试元数据透传 QICA
                "session_id": session_id,          # 493.11-2
                # 493.13-4：显式上下文器官（长程指代接线，交 QICA._context_assist 消费）
                "context_organ": context_organ,
                "context_organ_age": context_organ_age,
                "context_organ_confidence": context_organ_confidence,
            })
            # ★493.338：classify_internal 用 task_type；这里补 intent_type 供旧消费方，
            #   但不改 classify_internal 自身的键集合（J1-4）。
            if isinstance(result, dict) and result.get("task_type") and not result.get("intent_type"):
                result = dict(result)
                result["intent_type"] = result["task_type"]
            # ★493.446 A164 G1：QICA fusion 的 low_margin/second_intent 直透传到返回体
            #   （不另算/不伪造；已有顶层字段则保持调用方/上游原值）
            if isinstance(result, dict):
                _fz446 = result.get("fusion") if isinstance(result.get("fusion"), dict) else {}
                if "low_margin" not in result or "second_intent" not in result:
                    result = dict(result)
                    if "low_margin" not in result:
                        result["low_margin"] = bool(_fz446.get("low_margin", False))
                    if "second_intent" not in result:
                        result["second_intent"] = str(_fz446.get("second_intent") or "")
            return result
        except Exception as e:
            self._log(LogLevel.WARNING, f"QICA分类异常: {e}")
            return {
                "channel": "fast",
                "intent_type": "一般对话",
                "wake_organs": ["mouth"],
                "need_reasoner": False,
                "matched_rule_id": "",
                "suggested_method": "knowledge_retrieve",
                "knowledge_paths": ["/知识"],
            }

    def _calculate_confidence(self, local_result: dict, content: str,
                              retrieval_result: dict | None = None) -> float:
        """
        基于本地分类结果计算置信度（v25.0增强：加入话题匹配度检查）。

        规则：
        - 匹配到具体规则且无冲突：置信度0.8-0.9
        - 多规则冲突：置信度0.5-0.6
        - 无规则匹配（一般对话）：置信度0.3-0.4
        - 关键词覆盖度越高，置信度越高
        - 输入长度过短或过长会影响置信度
        ★v25.0新增：话题匹配度低时，置信度降至0.5以下，触发API比对
        """
        base_conf = 0.5

        # 是否匹配到规则
        rule_id = local_result.get("matched_rule_id", "")
        channel = local_result.get("channel", "fast")
        intent_type = local_result.get("intent_type", "一般对话")

        if rule_id:
            base_conf = 0.7
            # 规则冲突降低置信度
            if local_result.get("rule_conflict", False):
                base_conf = 0.55
            # 根据通道调整
            if channel == "deep":
                base_conf += 0.1
            elif channel == "knowledge":
                base_conf += 0.05
        # 未匹配规则，可能是"一般对话"
        elif intent_type == "一般对话":
            base_conf = 0.35
        else:
            base_conf = 0.5

        # 关键词覆盖度（粗略计算：匹配到的关键词越多，置信度越高）
        # 这里简化处理：根据意图类型给基础分，再根据输入长度微调
        content_len = len(content)
        if content_len < 5:
            base_conf -= 0.1
        elif content_len > 50:
            base_conf += 0.05

        # ★v25.0新增：话题匹配度检查
        # 即使规则命中且置信度高，如果分类结果与问题内容不匹配，
        # 说明可能命中了错误的规则，应该降低置信度触发API比对
        _topic_mismatch = self._check_topic_mismatch(intent_type, content, local_result)
        if _topic_mismatch["mismatch"]:
            # 严重不匹配：置信度直接降到0.5以下，强制触发API
            base_conf = min(base_conf, 0.45)
            self._log(LogLevel.DEBUG,
                     f"话题匹配度低: 意图'{intent_type}'与内容'{content[:30]}...'"
                     f"不匹配({_topic_mismatch['reason']})，降低置信度触发API验证")

        # ===== ★第六批 任务2.1：多维度置信度校准 =====
        # 关闭时完全跳过，行为与改造前一致（向后兼容）。
        # 本文件顶层未导入 config（既有代码在各处按需局部导入），此处保持一致
        import config as _cfg2
        if getattr(_cfg2, "ENABLE_CONFIDENCE_CALIBRATION", True):
            _base_before = base_conf
            _w = dict(getattr(_cfg2, "CONFIDENCE_CALIBRATION_WEIGHTS", {}) or {})
            _dims: dict[str, float] = {}

            def _f(v) -> float:
                try:
                    return max(0.0, min(1.0, float(v or 0.0)))
                except Exception as e:
                    silent_exc(e, where="organs.brain.PulseSemanticComprehension::_f L433", level="debug")
                    return 0.0

            # 维度2：检索相关度（top1 相似度）
            if isinstance(retrieval_result, dict) and retrieval_result:
                _rel = _f(retrieval_result.get("top_similarity", 0.0))
                _dims["relevance"] = round(_rel, 3)
                base_conf += _rel * float(_w.get("relevance", 0.30))

            # 维度3：知识覆盖度
            if isinstance(retrieval_result, dict) and retrieval_result:
                _cov = _f(retrieval_result.get("coverage", 0.0))
                _dims["coverage"] = round(_cov, 3)
                base_conf += _cov * float(_w.get("coverage", 0.15))

            # 维度4：历史相似度
            _hs = _f(self._get_history_similarity(content))
            _dims["history"] = round(_hs, 3)
            base_conf += _hs * float(_w.get("history", 0.10))

            # 维度5：多通道融合置信度（任务1 新增信号）
            _fz = local_result.get("fusion")
            if isinstance(_fz, dict) and _fz:
                _fs = _f(_fz.get("top_score", 0.0))
                _dims["fusion"] = round(_fs, 3)
                base_conf += _fs * float(_w.get("fusion", 0.15))
                # ★融合高置信 → 视为「语义规则命中」，提升到 0.7 基础档
                #   （融合接管路径没有 matched_rule_id，否则恒拿 0.5 档）
                # ★主线第4批 任务1(P1-43)：阈值改由 config.QICA_FUSION_AS_RULE_THRESHOLD 驱动
                _as_rule = float(getattr(_cfg2, "QICA_FUSION_AS_RULE_THRESHOLD",
                                          _w.get("fusion_as_rule", 0.55)))
                if _fs >= _as_rule and base_conf < 0.7:
                    _dims["fusion_as_rule"] = 1.0
                    base_conf = 0.7

            self._log(LogLevel.INFO,
                      f"[语义理解][置信度校准] 原分={round(_base_before, 3)} "
                      f"各维度={_dims} 校准后={round(base_conf, 3)}")

        # 限制在0-1之间
        conf = max(0.1, min(0.95, base_conf))
        return round(conf, 2)

    @staticmethod
    def _bigrams(text: str) -> set:
        """字符 bigram 集合（用于轻量历史相似度，不依赖任何模型）。"""
        t = (text or "").strip()
        if len(t) < 2:
            return {t} if t else set()
        return {t[i:i + 2] for i in range(len(t) - 1)}

    def _get_history_similarity(self, content: str) -> float:
        """历史相似度：与已积累经验中最相似条目的 bigram 重合度（0~1）。

        ★轻量实现：仅遍历内存中最近的经验条目，不加载模型、不查库、不写盘。
          用于给「见过类似问题」的场景适度加分。
        """
        try:
            lessons = getattr(self, "_lessons", None)
            if not lessons:
                return 0.0
            _lessons_lock = getattr(self, "_lessons_lock", None)
            if isinstance(lessons, dict):
                if _lessons_lock is not None:
                    # ★493.416 S1/T1：锁内只做 keys 快照，锁外再遍历计算（不新增 IO）
                    with _lessons_lock:
                        candidates = [str(k) for k in list(lessons.keys())]
                else:
                    candidates = [str(k) for k in list(lessons.keys())]
            else:
                if _lessons_lock is not None:
                    with _lessons_lock:
                        _items = list(lessons)
                else:
                    _items = list(lessons)
                candidates = []
                for it in _items:
                    if isinstance(it, dict):
                        candidates.append(str(it.get("content", "")))
                    else:
                        candidates.append(str(it))
            candidates = [c for c in candidates if c][-200:]  # 只看最近 200 条
            if not candidates:
                return 0.0
            a = self._bigrams(content)
            if not a:
                return 0.0
            best = 0.0
            for c in candidates:
                b = self._bigrams(c)
                if not b:
                    continue
                sim = len(a & b) / max(1, min(len(a), len(b)))
                best = max(best, sim)
            return min(1.0, best)
        except Exception as e:
            self._log(LogLevel.DEBUG,
                      f"[语义理解] 历史相似度计算异常: {type(e).__name__}: {e}")
            return 0.0

    def _check_topic_mismatch(self, intent_type: str, content: str,
                               local_result: dict) -> dict[str, Any]:
        """
        ★v25.0新增：检查分类意图与问题内容之间的话题匹配度。

        通过分析问题中的关键词与意图类型的特征词是否匹配，
        判断分类是否可能错误。

        Returns:
            {"mismatch": bool, "reason": str}
        """
        # 意图类型的特征词（每个意图应有的话题特征）
        _intent_signatures = {
            "身份确认": ["谁", "名字", "身份", "父亲", "哥哥", "使命", "名字"],
            "情感问候": ["你好", "在吗", "嗨", "早安", "晚安", "陪我", "hello", "hi"],
            "知识查询": ["什么", "怎么", "为什么", "如何", "定义", "原理", "概念"],
            "概念解释": ["什么是", "解释", "理解", "意味着", "介绍"],
            "技术推理": ["代码", "编程", "报错", "bug", "实现", "函数", "写一个"],
            "创造性思考": ["你觉得", "你认为", "比喻", "代表", "颜色", "选择"],
            "状态查询": ["状态", "运行", "健康", "知识库"],
            "健康检查": ["检查", "健康", "诊断"],
        }

        _signature = _intent_signatures.get(intent_type, [])
        if not _signature:
            return {"mismatch": False, "reason": ""}

        # 检查问题内容中是否至少有一个该意图的特征词
        content_lower = content.lower()
        matched = sum(1 for kw in _signature if kw in content_lower)

        if matched == 0:
            # 完全没有任何该意图的特征词，但规则却匹配了这个意图
            return {
                "mismatch": True,
                "reason": f"内容中不包含'{intent_type}'的典型特征词",
            }

        return {"mismatch": False, "reason": ""}
    @staticmethod
    def _m355_is_self_eval(content: str) -> bool:
        """★493.356 刀1(A79)：双条件同时成立才拦（指向自身 + 评价/质疑词）。"""
        _c = str(content or "")
        _self = ("你自己", "你的回答", "你的表现", "你的变化", "你的自身", "你的整体", "自己的变化")
        _eval = ("评价", "点评", "评估", "审视", "反省", "满意", "不对", "问题",
                 "相关", "怎么样", "如何", "感受")
        return any(w in _c for w in _self) and any(w in _c for w in _eval)

    def _m49463_call_tls(self):
        """★493.463 A183：本次 LLM 调用拒因的线程局部槽（不泄漏到其它线程/其它调用）。"""
        _st = getattr(self, "_m416_llm_call_tls", None)
        if _st is None:
            _st = threading.local()
            self._m416_llm_call_tls = _st
        return _st

    def _m49463_set_call_reason(self, reason: str) -> None:
        try:
            self._m49463_call_tls().reason = str(reason or "")
        except Exception as _e:
            silent_exc(_e, where="PulseSemanticComprehension.m49463.set_reason",
                       level="debug")

    def _m49463_get_call_reason(self, default: str = "no_llm_result") -> str:
        try:
            _reason = getattr(self._m49463_call_tls(), "reason", None)
            return default if _reason is None else str(_reason)
        except Exception as _e:
            silent_exc(_e, where="PulseSemanticComprehension.m49463.get_reason",
                       level="debug")
            return default

    def _m49463_quota_peek(self):
        """★493.463 A183：不递增计数的配额可用性预检（在构建提示词前挡掉配额耗尽）。"""
        now = time.time()
        _lk = getattr(self, "_api_lock", None)
        if _lk is None:
            _lk = threading.Lock()
            self._api_lock = _lk
        with _lk:
            _ws = float(getattr(self, "_api_call_window_start", 0.0) or 0.0)
            if now - _ws >= 3600:
                _ws = now
                self._api_call_window_start = now
                self._api_call_count = 0
            _used = int(getattr(self, "_api_call_count", 0) or 0)
            _limit = int(getattr(self, "_api_call_limit_per_hour", 30) or 0)
            if _used >= _limit:
                _reset_in = max(0, int(round(3600 - (now - _ws))))
                return False, _used, _limit, _reset_in
            return True, _used, _limit, 0

    def _m49463_reserve_quota(self):
        """★493.463 A183：预约一次 LLM 调用配额（先肺后配额；只在真正调用时计数）。

        返回 (allowed, used, limit, reset_in_s)；窗口超 3600s 先复位再判。
        配额不足时不递增任何计数，供调用方记结构化 WARNING。
        """
        now = time.time()
        _lk = getattr(self, "_api_lock", None)
        if _lk is None:
            _lk = threading.Lock()
            self._api_lock = _lk
        with _lk:
            _ws = float(getattr(self, "_api_call_window_start", 0.0) or 0.0)
            if now - _ws >= 3600:
                _ws = now
                self._api_call_window_start = now
                self._api_call_count = 0
            _used = int(getattr(self, "_api_call_count", 0) or 0)
            _limit = int(getattr(self, "_api_call_limit_per_hour", 30) or 0)
            if _used >= _limit:
                _reset_in = max(0, int(round(3600 - (now - _ws))))
                return False, _used, _limit, _reset_in
            self._api_call_count = _used + 1
            self._llm_call_count = int(getattr(self, "_llm_call_count", 0) or 0) + 1
            return True, _used, _limit, 0

    def _call_llm_for_semantics(self, content: str, user_name: str) -> dict | None:
        """
        调用大模型进行深度语义理解。

        Returns:
            {
                "intent": str,       # 识别出的意图
                "method": str,       # 建议推理方法
                "paths": list,       # 建议知识路径
                "confidence": float, # 置信度
            }
            如果调用失败或超限，返回 None。
        """
        # ★493.469 A184-6：单行结构化阶段观测（每请求≤1 条；默认只观测）
        _obs_t0 = time.perf_counter()
        _obs_io_ms = 0.0
        _obs_done = False

        def _obs(_stage, _degraded=False, _fallback=False):
            nonlocal _obs_done
            if _obs_done:
                return
            _obs_done = True
            try:
                from nucleus.observability.stage_observe import observe_stage as _obs_fn
                _obs_fn("semantic.analyze", _stage,
                        (time.perf_counter() - _obs_t0) * 1000.0,
                        budget_ms=None, degraded=bool(_degraded),
                        fallback=bool(_fallback), ext_io_ms=_obs_io_ms)
            except Exception as _e_obs_s:
                silent_exc(_e_obs_s, "PulseSemanticComprehension.stage_observe", level="debug")

        # ★493.463 A183：先查肺是否可用（缺肺不耗配额/指标），再查小时配额；
        #   只有真正发起 analyze_semantics 调用时才递增计数并记指标。
        self._m49463_set_call_reason("no_llm_result")
        _lung = getattr(self, "lung", None)
        if not _lung or not hasattr(_lung, "analyze_semantics"):
            self._log(LogLevel.DEBUG, "肺未注入或不支持 analyze_semantics 接口")
            _obs("no_lung", True, False)
            return None
        _okp, _usedp, _limitp, _resetp = self._m49463_quota_peek()
        if not _okp:
            self._m49463_set_call_reason("quota_exhausted")
            self._log(LogLevel.WARNING,
                      f"语义理解大模型调用已达每小时上限，跳过 "
                      f"used={_usedp} limit={_limitp} reset_in_s={_resetp}")
            _obs("quota_exhausted", True, False)
            return None
        try:
            prompt = self._build_semantic_prompt(content, self._get_intent_enum())
        except Exception as e:
            self._log(LogLevel.DEBUG, f"大模型语义理解提示词构建失败: {e}")
            _obs("prompt_error", True, False)
            return None
        for _attempt in (1, 2):
            _okq, _used, _limit, _reset_in = self._m49463_reserve_quota()
            if not _okq:
                if _attempt == 1:
                    self._m49463_set_call_reason("quota_exhausted")
                    self._log(LogLevel.WARNING,
                              f"语义理解大模型调用已达每小时上限，跳过 "
                              f"used={_used} limit={_limit} reset_in_s={_reset_in}")
                else:
                    self._log(LogLevel.WARNING,
                              f"语义理解大模型调用重试配额不足，放弃 "
                              f"used={_used} limit={_limit} reset_in_s={_reset_in}")
                _obs("quota_exhausted", True, False)
                return None
            record_llm_call(SCENE_OTHER)
            # ★v25.0修复：通过肺的公开接口调用，替代直调私有方法 _call_remote_api
            _io_t0 = time.perf_counter()
            try:
                parsed = _lung.analyze_semantics(prompt)
            except Exception as e:
                _obs_io_ms = max(0.0, (time.perf_counter() - _io_t0) * 1000.0)
                self._m49463_set_call_reason("no_llm_result")
                self._log(LogLevel.DEBUG, f"大模型语义理解调用失败: {e}")
                _obs("llm_error", True, False)
                return None
            _obs_io_ms = max(0.0, (time.perf_counter() - _io_t0) * 1000.0)
            # ★493.355 刀3：raw 落盘留证（解析前 DEBUG）
            self._log(LogLevel.DEBUG,
                      f"[493.355][A79] LLM raw={str(parsed)[:600]}")
            if isinstance(parsed, dict):
                self._m49463_set_call_reason("")
                _obs("ok", False, False)
                return parsed
            if parsed is None:
                self._m49463_set_call_reason("no_llm_result")
                _obs("no_llm_result", True, False)
                return None
            # ★493.463 A183：非字典返回合同守卫 —— 最多 1 次有界重试（重试同样占配额）
            self._m49463_set_call_reason("non_dict_response")
            self._log(LogLevel.DEBUG,
                      f"[493.463][A183] analyze_semantics 返回非字典 "
                      f"({type(parsed).__name__}) attempt={_attempt}/2")
            if _attempt == 1:
                continue
            _obs("non_dict_response", True, False)
            return None
        _obs("no_result", True, False)
        return None

    #: ★493.337：json 缺失时的内置兜底（与旧硬编码 10 个逐字一致）
    _INTENT_FALLBACK = ["身份确认", "关系查询", "知识查询", "概念解释", "规则查阅",
                        "技术推理", "创造性思考", "情感问候", "系统命令", "一般对话"]

    def _get_intent_enum(self) -> list[str]:
        """从 intent_hierarchy.json 取叶子意图（只读）；失败回落 10 + WARNING。"""
        if self._intent_enum is not None:
            return self._intent_enum
        _p = os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
            "data", "qica", "intent_hierarchy.json")
        try:
            with open(_p, encoding="utf-8") as _f:
                _d = json.load(_f)
            _leaves = list((_d.get("intent_to_l1") or {}).keys())
            if not _leaves:
                raise ValueError("intent_to_l1 为空")
            self._intent_enum = [str(x) for x in _leaves]
        except Exception as _e:
            self._log(LogLevel.WARNING,
                      f"[493.337] intent_hierarchy.json 读取失败({type(_e).__name__}: {_e}) "
                      f"⇒ 回落内置 10 个意图枚举")
            self._intent_enum = list(self._INTENT_FALLBACK)
        return self._intent_enum

    def _build_semantic_prompt(self, content: str, intents: list[str] | None = None) -> str:
        """构建语义理解提示词（意图枚举由刀1 注入，不再硬编码 10 个）。"""
        _ints = intents or self._get_intent_enum()
        _enum_txt = ",".join("'%s'" % _i for _i in _ints)
        prompt = (
            "你是语义理解模块，请分析以下用户输入的意图，并输出JSON格式（不要其他文字）。\n"
            "要求：\n"
            f"1. intent: 从[{_enum_txt}]中选择一个最合适的。\n"
            "2. method: 从['rule_reason','knowledge_retrieve','cognitive_compute','deep_think','multi_branch_deep_think','multi_step_execute']中选择一个推荐方法。\n"
            "3. paths: 推荐的知识路径列表，如[\"/技术/架构\",\"/知识\"]，最多3个。\n"
            "4. confidence: 你的置信度(0-1)。\n"
            "只输出JSON，不要解释。\n\n"
            f"用户输入: {content}\n"
        )
        return prompt

    def _parse_llm_response(self, reply: str, content: str) -> dict | None:
        """解析大模型返回的JSON结果（★493.410：method/paths/confidence 入口校验）。"""
        try:
            # 尝试提取JSON部分
            import re
            json_match = re.search(r'\{.*\}', reply, re.DOTALL)
            if not json_match:
                return None
            data = json.loads(json_match.group(0))
            if not isinstance(data, dict):
                return None

            # 验证字段
            intent = data.get("intent", "")
            method = data.get("method", "")
            paths = data.get("paths", [])
            confidence = data.get("confidence", 0.0)

            if not intent or not isinstance(paths, list):
                return None

            _m49410_validate = True
            try:
                import config as _cfg_p410
                _m49410_validate = bool(getattr(
                    _cfg_p410, "ENABLE_LLM_METHOD_VALIDATION", True))
            except Exception as _e_p410cfg:
                silent_exc(_e_p410cfg, "PulseSemanticComprehension.parse.validate_switch",
                           level="debug")
                _m49410_validate = True
            if _m49410_validate:
                if not isinstance(intent, str) or not intent.strip():
                    self._log(LogLevel.DEBUG, "[493.410] parse reject: intent invalid")
                    return None
                if not isinstance(method, str) or method not in _r0_method_enum():
                    self._log(LogLevel.DEBUG, "[493.410] parse reject: method not in enum")
                    return None
                if len(paths) > 3:
                    self._log(LogLevel.DEBUG, "[493.410] parse reject: paths len > 3")
                    return None
                try:
                    from nucleus.knowledge_paths import (
                        resolve_path_alias as _rpa410,
                        valid_path as _vp410,
                    )
                except Exception as _e_vp410:
                    silent_exc(_e_vp410, "PulseSemanticComprehension.parse.knowledge_paths",
                               level="debug")
                    return None
                for _p410 in paths:
                    if not isinstance(_p410, str) or not _vp410(_rpa410(_p410)):
                        self._log(LogLevel.DEBUG, "[493.410] parse reject: path not whitelisted")
                        return None
                if (isinstance(confidence, bool)
                        or not isinstance(confidence, (int, float))):
                    self._log(LogLevel.DEBUG, "[493.410] parse reject: confidence type")
                    return None
                import math as _math410
                _conf_f410 = float(confidence)
                if (not _math410.isfinite(_conf_f410)
                        or not (0.0 <= _conf_f410 <= 1.0)):
                    self._log(LogLevel.DEBUG, "[493.410] parse reject: confidence range")
                    return None

            return {
                "intent": intent,
                "method": method,
                "paths": paths[:3],
                "confidence": round(float(confidence), 2),
            }
        except Exception as e:
            print(f"[WARNING] PulseSemanticComprehension.py:603: {type(e).__name__}: {e}")
            return None

    @staticmethod
    def _m337_override_allowed(local_intent: str, local_conf: float,
                               llm_intent, llm_conf: float,
                               enum: list[str],
                               *,
                               session_key: str = "",
                               llm_method=None,
                               llm_paths=None) -> tuple[bool, str]:
        """★493.337 刀2 三闸 + ★493.351 A104 + ★493.416 C1 W1 入口登记。"""
        # ★493.351 A104：enum_invalid / same_intent 也先记 LLM 原始输出
        # ★493.416 S5/C1：W1 模板窗口在入口登记（与 _M348_WIN 同步/同锁），
        #   包含随后被 same_intent/493.348/conf_gap 早退或拒绝的轮次；
        #   不得只在 allow=True 分支登记，也不得在 allow 分支重复登记。
        _m416_bucket = _m416_bucket_key(session_key)
        _m416_key = _m416_tpl_key(llm_intent, llm_conf)
        with _M348_LOCK:
            _M348_WIN.append((str(llm_intent), float(llm_conf)))
            if len(_M348_WIN) > _M348_WIN_CAP:
                del _M348_WIN[:-_M348_WIN_CAP]
            _m416_win = _M416_TPL_WIN.get(_m416_bucket)
            if _m416_win is None:
                if len(_M416_TPL_WIN) >= _M416_W1_MAX_BUCKETS:
                    _oldest_bucket = next(iter(_M416_TPL_WIN), None)
                    if _oldest_bucket is not None:
                        _M416_TPL_WIN.pop(_oldest_bucket, None)
                _m416_win = []
                _M416_TPL_WIN[_m416_bucket] = _m416_win
            _m416_win.append(_m416_key)
            if len(_m416_win) > _M348_WIN_CAP:
                del _m416_win[:-_M348_WIN_CAP]
        if not llm_intent or llm_intent not in enum:
            return False, "enum_invalid"
        # ★493.411 C3：交替 intent 常量输出门（近 3 条均合法、置信跨度≤0.01、distinct>=2）
        try:
            with _M348_LOCK:
                _recent411 = list(_M348_WIN[-_M348_CONST_RUN:])
            if len(_recent411) >= _M348_CONST_RUN:
                _intents411 = [str(_i) for _i, _c in _recent411]
                _confs411 = [float(_c) for _i, _c in _recent411]
                _distinct411 = sorted(set(_intents411))
                if (all(_i in enum for _i in _intents411)
                        and (max(_confs411) - min(_confs411)) <= 0.01
                        and len(_distinct411) >= 2):
                    try:
                        from nucleus.logger import get_module_logger as _gml411
                        _gml411("semantic.gate").warning(
                            "[493.411][三闸] LLM 交替常量输出拦截 intents=%s conf=%s",
                            _distinct411, _confs411)
                    except Exception as _e411log:
                        silent_exc(_e411log, "PulseSemanticComprehension.alternating_const_log",
                                   level="debug")
                    return False, "llm_constant"
        except (TypeError, ValueError) as _e411win:
            silent_exc(_e411win, "PulseSemanticComprehension.alternating_const_window",
                       level="debug")
        if llm_intent == local_intent:
            # ★493.416 S1/T2：`_M351_LOCK` 不存在；`_M351_SAME_WIN` 与 `_M348_WIN`
            #   生命周期/更新点一致，统一复用 `_M348_LOCK`，避免双锁锁序问题。
            with _M348_LOCK:
                _M351_SAME_WIN.append((str(llm_intent), str(local_intent), float(llm_conf)))
                if len(_M351_SAME_WIN) > 20:
                    del _M351_SAME_WIN[:-20]
                _same_run = 0
                for _a, _b, _c in reversed(_M351_SAME_WIN):
                    if _a == str(llm_intent) and _b == str(local_intent) and abs(_c - float(llm_conf)) <= 0.01:
                        _same_run += 1
                    else:
                        break
            if _same_run >= 5:
                try:
                    from nucleus.logger import get_module_logger as _gml351
                    _gml351("semantic.gate").warning(
                        "[493.351][A104] 本地与LLM同判 intent=%s 连续%d次 conf=%.2f",
                        llm_intent, _same_run, float(llm_conf))
                except Exception as _e351:
                    silent_exc(_e351, "PulseSemanticComprehension.a104_log", level="debug")
            return False, "same_intent"
        with _M348_LOCK:
            _M351_SAME_WIN.clear()
        # ★493.348 刀2a：连续 3 次「同意图 + 置信度差 ≤0.01」⇒ 判常量输出
        # ★493.416补正 B2：锁内做 `_M348_WIN` 快照，锁外遍历（避免并发读写窗口）
        with _M348_LOCK:
            _win348 = list(_M348_WIN)
        _run = 0
        _last = None
        for _it, _cf in reversed(_win348):
            if _last is None or (_it == _last[0] and abs(_cf - _last[1]) <= _M348_CONF_EPS):
                _run += 1
                _last = (_it, _cf)
            else:
                break
        if _run >= _M348_CONST_RUN:
            try:
                from nucleus.logger import get_module_logger as _gml348
                _gml348("semantic.gate").warning(
                    "[493.348][三闸] LLM 常量输出拦截 intent=%s conf=%.2f 连续 %d 次",
                    llm_intent, float(llm_conf), _run)
            except Exception as _e348log:
                silent_exc(_e348log, "PulseSemanticComprehension.const_gate_log", level="debug")
            return False, "llm_constant"
        if float(llm_conf) >= float(local_conf) + 0.15 or float(local_conf) < 0.40:
            # ★493.416 S5/C1：豁免检查/W1 命中判定/OBSERVE-ENFORCE 改判只在 allow=True 后执行
            _m416_w1_result = _m416_w1_after_allow(
                _m416_bucket, _m416_key, llm_intent, llm_conf)
            if _m416_w1_result is not None:
                return _m416_w1_result
            return True, "ok"
        return False, "conf_gap"

    def _record_semantic_override(self, content: str, local_intent: str,
                                  llm_intent: str, local_conf: float,
                                  llm_conf: float) -> None:
        """★493.337 刀2：覆盖留痕（lessons: semantic_override）。"""
        import hashlib
        _key = "override:" + hashlib.md5(content.encode("utf-8")).hexdigest()[:10]
        with self._lessons_lock:
            self._lessons[_key] = {
                "type": "semantic_override",
                "local_intent": local_intent,
                "llm_intent": llm_intent,
                "local_conf": round(float(local_conf), 3),
                "llm_conf": round(float(llm_conf), 3),
                "question": content[:200],
                "timestamp": time.time(),
            }

    def _record_lesson(self, content: str, local_intent: str, local_method: str,
                       local_paths: list, llm_result: dict, local_confidence: float,
                       reason: str, feedback: bool = True,
                       correlation_id: str = "", is_test: bool = False):
        """
        记录一次本地与大模型的比对结果到学习库。
        ★493.416 T6：`feedback` 默认 True 逐字现状；异步影子 worker 传 False，
        QICA feedback/成长对比只由主线程推进。
        ★493.424 A163：测试轮不写学习库（is_test 防御；调用方已先判跳过）。
        """
        if is_test:
            self._log(LogLevel.DEBUG,
                      f"[A163][测试隔离] 语义理解跳过测试轮学习写入 cid={str(correlation_id or '')[:24]}")
            return
        lesson = {
            "content": content[:200],
            "local": {
                "intent": local_intent,
                "method": local_method,
                "paths": local_paths,
                "confidence": local_confidence,
            },
            "llm": llm_result,
            "reason": reason,
            "timestamp": time.time(),
            "correlation_id": str(correlation_id or ""),
            "is_test": bool(is_test),
        }

        with self._lessons_lock:
            # 使用内容哈希作为简单去重键（避免频繁记录相同内容）
            import hashlib
            key = hashlib.md5(content.encode()).hexdigest()[:10]
            self._lessons[key] = lesson
            self._lesson_count += 1
            # 限制学习库大小，保留最近200条
            if len(self._lessons) > 200:
                # 按时间排序，删除最旧的
                sorted_keys = sorted(self._lessons.keys(),
                                     key=lambda k: self._lessons[k]["timestamp"])
                for old_key in sorted_keys[:len(self._lessons)-200]:
                    del self._lessons[old_key]
            self._save_lessons()

        # ★v25.0修复：反馈逻辑移到锁外，避免死锁
        # _feedback_lessons_to_qica 内部调用 get_lessons() 也需要获取 _lessons_lock
        if not feedback:
            return
        self._lesson_feedback_counter += 1
        if self._lesson_feedback_counter >= self._lesson_feedback_interval:
            self._lesson_feedback_counter = 0
            self._feedback_lessons_to_qica()
        # ★v25.0新增：记录成长对比，并在达到阈值时触发蒸馏
        self._record_growth_comparison(content, local_intent, local_method,
                                       local_paths, llm_result, local_confidence,
                                       reason)

    def _feedback_lessons_to_qica(self):
        """
        ★v25.0新增：将累积的学习记录反馈给QICA。
        每5条新记录触发一次，将最新5条传递过去。
        """
        if not self.qica or not hasattr(self.qica, 'feedback_lessons'):
            return

        _recent_lessons = self.get_lessons(limit=5)
        if not _recent_lessons:
            return

        try:
            _added = self.qica.feedback_lessons(_recent_lessons)
            if _added > 0:
                self._log(LogLevel.DEBUG,
                         f"学习库反馈: {_added}个新概念映射已加入QICA领域知识库")
        except Exception as _e:
            self._log(LogLevel.DEBUG, f"学习库反馈异常: {_e}")
    def _record_growth_comparison(self, content: str, local_intent: str,
                                  local_method: str, local_paths: list,
                                  llm_result: dict, local_confidence: float,
                                  reason: str):
        """
        ★v25.0统一：通过全框架终身学习引擎Hub记录成长对比。
        累计达到阈值后自动蒸馏，并将规则应用到QICA。
        """
        if not self._vl_hub:
            return

        try:
            # 判断API是否更优
            api_better = False
            if llm_result.get("intent") and llm_result["intent"] != local_intent or llm_result.get("confidence", 0) > local_confidence + 0.15:
                api_better = True

            lesson = ""
            if api_better:
                lesson = f"大模型将'{local_intent}'纠正为'{llm_result.get('intent', '')}'"
            else:
                lesson = f"本地与API一致，本地置信度{local_confidence}"

            # 计算话题匹配度（简化为置信度相关的启发值）
            relevance = min(1.0, 0.5 + local_confidence * 0.5)
            if api_better:
                relevance = min(relevance, 0.4)  # API纠正说明本地匹配度低

            self._vl_hub.record(
                organ="semantic",
                task_type="classify",
                input_summary=content[:200],
                local_result={
                    "content": content[:100],
                    "intent": local_intent,
                    "method": local_method,
                    "paths": local_paths,
                    "confidence": local_confidence,
                },
                confidence=local_confidence,
                relevance_score=relevance,
                needs_verification=True,
                verification_result={
                    "intent": llm_result.get("intent", ""),
                    "method": llm_result.get("method", ""),
                    "paths": llm_result.get("paths", []),
                    "confidence": llm_result.get("confidence", 0),
                },
                api_better=api_better,
                lesson=lesson,
            )

            # 统一蒸馏处理
            distill_result = self._vl_hub.process_distill(organ="semantic")
            if distill_result.get("status") == "distilled":
                self._log(LogLevel.INFO,
                         f"成长蒸馏: {distill_result.get('distilled_entries', 0)}条对比→"
                         f"{distill_result.get('rules_generated', 0)}条规则→"
                         f"应用{distill_result.get('rules_applied', 0)}条")
        except Exception as e:
            self._log(LogLevel.DEBUG, f"成长对比记录异常: {e}")

    # ========== ★493.416 S3：影子 LLM 异步专用有界池 ==========
    def _m416_get_executor(self):
        """专用有界池（max_workers=2, max_queue=8；不复用全局池）。"""
        _ex = getattr(self, "_m416_executor", None)
        if _ex is None:
            with _M416_EXEC_LOCK:
                _ex = getattr(self, "_m416_executor", None)
                if _ex is None:
                    from nucleus.async_ops import BoundedAsyncExecutor as _BAE416
                    _ex = _BAE416(max_workers=2, max_queue=8)
                    self._m416_executor = _ex
        return _ex

    def _m416_shutdown(self):
        _ex = getattr(self, "_m416_executor", None)
        if _ex is not None:
            try:
                _ex.shutdown()
            except Exception as _e:
                silent_exc(_e, where="PulseSemanticComprehension._m416_shutdown",
                           level="debug")
            self._m416_executor = None

    def _m416_state_lock_get(self):
        """★493.416补正 B4：`_m416_states` 专用锁（轻量实例惰性补齐）。"""
        _lk = getattr(self, "_m416_state_lock", None)
        if _lk is None:
            _lk = threading.Lock()
            try:
                self._m416_state_lock = _lk
            except Exception as _e_lk:
                silent_exc(_e_lk, where="PulseSemanticComprehension.m416.state_lock",
                           level="debug")
        return _lk

    def _m416_state_put(self, correlation_id, state: str, extra: dict | None = None,
                        *, preserve_terminal: bool = False) -> None:
        try:
            with self._m416_state_lock_get():
                _st = getattr(self, "_m416_states", None)
                if not isinstance(_st, dict):
                    _st = {}
                    try:
                        self._m416_states = _st
                    except Exception as _e_st:
                        silent_exc(_e_st, where="PulseSemanticComprehension.m416.states",
                                   level="debug")
                _key = str(correlation_id or "")
                if preserve_terminal:
                    _cur = _st.get(_key)
                    _cur_state = (str(_cur.get("state") or "")
                                  if isinstance(_cur, dict) else "")
                    if _cur_state in ("done", "timeout", "error", "rejected"):
                        return
                _rec = {"state": str(state or "")}
                _rec.update(extra or {})
                _st[_key] = _rec
                # ★493.416补正 B4：上限 256，超限按插入序淘汰最旧
                while len(_st) > _M416_STATES_CAP:
                    _oldest = next(iter(_st), None)
                    if _oldest is None:
                        break
                    _st.pop(_oldest, None)
        except Exception as _e:
            silent_exc(_e, where="PulseSemanticComprehension.m416.state_set", level="debug")

    def _m416_state_set(self, correlation_id, state: str, **extra) -> None:
        """无条件写状态（终态 done/timeout/error/rejected 永远生效）。"""
        self._m416_state_put(correlation_id, state, extra, preserve_terminal=False)

    def _m416_state_set_open(self, correlation_id, state: str, **extra) -> None:
        """仅在当前为空/pending 等非终态时写（pending/dedup 不得覆盖已有终态）。"""
        self._m416_state_put(correlation_id, state, extra, preserve_terminal=True)

    def _m416_shadow_state(self, correlation_id: str = "") -> dict:
        """锁内做 dict 浅拷贝（轻量实例惰性补齐锁）。"""
        try:
            with self._m416_state_lock_get():
                _st = getattr(self, "_m416_states", None)
                if not isinstance(_st, dict):
                    return {}
                if correlation_id:
                    _v = _st.get(str(correlation_id))
                    return dict(_v) if isinstance(_v, dict) else {}
                return {str(k): dict(v) for k, v in _st.items() if isinstance(v, dict)}
        except Exception as _e:
            silent_exc(_e, where="PulseSemanticComprehension.m416.state_get", level="debug")
            return {}

    def _m416_shadow_row(self, ctx: dict, *, elapsed_ms: float, state: str,
                         reject_reason: str = "", gate_ok=None,
                         gate_why: str = "", llm_intent: str = "",
                         llm_conf: float = 0.0, llm_method: str = "",
                         llm_paths=None, proposal_digest: str = "") -> dict:
        _content = str((ctx or {}).get("content") or "")
        try:
            import hashlib as _hl416
            _sha1 = _hl416.sha1(_content.encode("utf-8", errors="replace")).hexdigest()[:12]
        except Exception as _e_sha:
            silent_exc(_e_sha, where="PulseSemanticComprehension.m416.sha1", level="debug")
            _sha1 = ""
        _pv = ""
        try:
            _lung = getattr(self, "lung", None)
            _pv = str(getattr(_lung, "_M44_PROMPT_VERSION_SEMANTIC", "") or "")
            if not _pv:
                from organs.body.PulseLung import PulseLung as _PL416
                _pv = str(getattr(_PL416, "_M44_PROMPT_VERSION_SEMANTIC", "") or "")
        except Exception as _e_pv:
            silent_exc(_e_pv, where="PulseSemanticComprehension.m416.prompt_version",
                       level="debug")
        _model = ""
        try:
            _model = str(getattr(getattr(self, "lung", None), "model_name", "") or "")
        except Exception as _e_md:
            silent_exc(_e_md, where="PulseSemanticComprehension.m416.model", level="debug")
        _paths = []
        if isinstance(llm_paths, (list, tuple)):
            _paths = [str(_p) for _p in list(llm_paths)[:3] if isinstance(_p, str)]
        return {
            "ts": time.time(),
            "correlation_id": str((ctx or {}).get("correlation_id") or ""),
            "state": state,
            "elapsed_ms": round(float(elapsed_ms), 2),
            "deadline_s": float((ctx or {}).get("deadline_s") or 8.0),
            "local_intent": str((ctx or {}).get("local_intent") or ""),
            "local_conf": float((ctx or {}).get("local_conf") or 0.0),
            "llm_intent": str(llm_intent or ""),
            "llm_conf": float(llm_conf or 0.0),
            "llm_method": str(llm_method or ""),
            "llm_paths": _paths,
            "gate_ok": gate_ok if isinstance(gate_ok, bool) else None,
            "gate_why": str(gate_why or ""),
            "reject_reason": str(reject_reason or ""),
            "proposal_digest": str(proposal_digest or ""),
            "provider": "lung.analyze_semantics",
            "model": _model[:64],
            "prompt_version": _pv[:64],
            "content_sha1_12": _sha1,
            "content_len": len(_content),
        }

    def _m416_shadow_write(self, row: dict, *, preserve_terminal: bool = False) -> None:
        try:
            from nucleus.dialogue_process_trace import shadow_async_append as _saa416
            _saa416(row)
        except Exception as _e:
            silent_exc(_e, where="PulseSemanticComprehension.m416.write", level="debug")
        try:
            _st = str((row or {}).get("state") or "")
            _kw = {
                "elapsed_ms": (row or {}).get("elapsed_ms"),
                "reject_reason": str((row or {}).get("reject_reason") or ""),
            }
            if preserve_terminal:
                self._m416_state_set_open(
                    (row or {}).get("correlation_id"), _st, **_kw)
            else:
                self._m416_state_set(
                    (row or {}).get("correlation_id"), _st, **_kw)
        except Exception as _e_st:
            silent_exc(_e_st, where="PulseSemanticComprehension.m416.write.state",
                       level="debug")

    def _m416_shadow_on_done(self, ctx: dict, res) -> None:
        try:
            if isinstance(res, dict) and res.get("state"):
                _row = dict(res)
            elif isinstance(res, dict) and res.get("status") == "error":
                _el = (time.monotonic() - float(ctx.get("_m416_t0") or time.monotonic())) * 1000.0
                _row = self._m416_shadow_row(
                    ctx, elapsed_ms=_el, state="error",
                    reject_reason=f"error:{str(res.get('error') or 'worker')[:48]}")
            else:
                _el = (time.monotonic() - float(ctx.get("_m416_t0") or time.monotonic())) * 1000.0
                _row = self._m416_shadow_row(
                    ctx, elapsed_ms=_el, state="error", reject_reason="error:invalid_result")
            self._m416_shadow_write(_row)
        except Exception as _e:
            silent_exc(_e, where="PulseSemanticComprehension.m416.on_done", level="debug")

    def _m416_shadow_on_timeout(self, ctx: dict) -> None:
        try:
            _el = (time.monotonic() - float(ctx.get("_m416_t0") or time.monotonic())) * 1000.0
            _row = self._m416_shadow_row(
                ctx, elapsed_ms=_el, state="timeout", reject_reason="shadow_timeout",
                gate_ok=None)
            self._m416_shadow_write(_row)
        except Exception as _e:
            silent_exc(_e, where="PulseSemanticComprehension.m416.on_timeout", level="debug")

    def _m416_submit_shadow(self, ctx: dict) -> dict:
        _ctx = dict(ctx or {})
        _ctx["_m416_t0"] = time.monotonic()
        try:
            _deadline = 8.0
            try:
                import config as _c416s
                _deadline = float(getattr(_c416s, "M49416_SHADOW_DEADLINE_S", 8.0) or 8.0)
                if _deadline < 0:
                    _deadline = 8.0
            except Exception as _e_dl:
                silent_exc(_e_dl, where="PulseSemanticComprehension.m416.deadline",
                           level="debug")
            _ctx["deadline_s"] = _deadline
            _cid = str(_ctx.get("correlation_id") or "")
            # ★493.416补正 B4：先在 submit 之前写 pending（非终态保护，done 不被后到 pending 覆盖）
            self._m416_state_set_open(_cid, "pending")
            _ex = self._m416_get_executor()
            _res = _ex.submit(
                _cid or None, self._m416_shadow_work, _ctx, deadline_s=_deadline,
                on_done=lambda _res_: self._m416_shadow_on_done(_ctx, _res_),
                on_timeout=lambda: self._m416_shadow_on_timeout(_ctx))
            if isinstance(_res, dict):
                if _res.get("status") == "rejected":
                    _why = str(_res.get("reason") or "queue_full")
                    _row = self._m416_shadow_row(
                        _ctx, elapsed_ms=0.0, state="rejected", reject_reason=_why,
                        gate_ok=None)
                    self._m416_shadow_write(_row, preserve_terminal=True)
                elif _res.get("dedup"):
                    self._m416_state_set_open(_cid, "dedup")
            return _res if isinstance(_res, dict) else {"status": "error"}
        except Exception as _e:
            silent_exc(_e, where="PulseSemanticComprehension.m416.submit", level="debug")
            try:
                _row = self._m416_shadow_row(
                    _ctx, elapsed_ms=0.0, state="error",
                    reject_reason=f"error:{type(_e).__name__}", gate_ok=None)
                self._m416_shadow_write(_row, preserve_terminal=True)
            except Exception as _e2:
                silent_exc(_e2, where="PulseSemanticComprehension.m416.submit.err_row",
                           level="debug")
            return {"status": "error"}

    def _m416_shadow_work(self, ctx: dict) -> dict:
        _t0 = time.monotonic()
        try:
            _content = str((ctx or {}).get("content") or "")
            _user_name = str((ctx or {}).get("user_name") or "用户")
            _local_intent = str((ctx or {}).get("local_intent") or "")
            try:
                _local_conf = float((ctx or {}).get("local_conf") or 0.0)
            except (TypeError, ValueError) as _e_lc:
                silent_exc(_e_lc, where="PulseSemanticComprehension.m416.local_conf",
                           level="debug")
                _local_conf = 0.0
            _local_method = str((ctx or {}).get("local_method") or "")
            _local_paths = list((ctx or {}).get("local_paths") or [])
            _reason = str((ctx or {}).get("reason") or "")
            # ★493.416 S4/T5：影子调用期间置 thread-local 标记（跳过渠道健康更新）
            _m416_sg = None
            _m416_ss = None
            try:
                from organs.body.PulseLung import (
                    _m416_shadow_get as _m416_sg_,
                    _m416_shadow_set as _m416_ss_,
                )
                _m416_sg, _m416_ss = _m416_sg_, _m416_ss_
            except Exception as _e_sh:
                silent_exc(_e_sh, where="PulseSemanticComprehension.m416.shadow_tls",
                           level="debug")
            _prev_shadow = _m416_sg() if _m416_sg is not None else False
            if _m416_ss is not None:
                _m416_ss(True)
            self._m49463_set_call_reason("no_llm_result")
            try:
                llm_result = self._call_llm_for_semantics(_content, _user_name)
            finally:
                if _m416_ss is not None:
                    _m416_ss(_prev_shadow)
            _elapsed_ms = (time.monotonic() - _t0) * 1000.0
            if not isinstance(llm_result, dict):
                _rr463 = self._m49463_get_call_reason("no_llm_result")
                if _rr463 not in ("quota_exhausted", "non_dict_response"):
                    _rr463 = "no_llm_result"
                return self._m416_shadow_row(
                    ctx, elapsed_ms=_elapsed_ms, state="rejected",
                    reject_reason=_rr463, gate_ok=None)
            if self._m424_is_test_payload(ctx):
                # ★493.424 A163：测试轮影子对照保留审计行，但不写学习库/成长对比
                self._log(LogLevel.DEBUG,
                          f"[A163][测试隔离] 语义理解跳过测试轮学习写入 cid={str((ctx or {}).get('correlation_id') or '')[:24]}")
            else:
                try:
                    self._record_lesson(
                        _content, _local_intent, _local_method, _local_paths,
                        llm_result, _local_conf, _reason, feedback=False,
                        correlation_id=str((ctx or {}).get("correlation_id") or ""),
                        is_test=False)
                except Exception as _e_rec:
                    silent_exc(_e_rec, where="PulseSemanticComprehension.m416.record_lesson",
                               level="debug")
            _llm_intent = llm_result.get("intent")
            try:
                _llm_conf = float(llm_result.get("confidence") or 0.0)
            except (TypeError, ValueError) as _e_lconf:
                silent_exc(_e_lconf, where="PulseSemanticComprehension.m416.llm_conf",
                           level="debug")
                _llm_conf = 0.0
            _llm_method = llm_result.get("method")
            _llm_paths = llm_result.get("paths")
            _enum = (ctx or {}).get("enum")
            if not isinstance(_enum, (list, tuple)) or not _enum:
                _enum = self._get_intent_enum()
            if not _llm_intent or _llm_intent not in _enum:
                _gate_ok, _gate_why = False, "enum_invalid"
            else:
                _gate_ok, _gate_why = self._m337_override_allowed(
                    _local_intent, _local_conf, _llm_intent, _llm_conf, list(_enum),
                    session_key=str((ctx or {}).get("session_key") or ""),
                    llm_method=_llm_method, llm_paths=_llm_paths)
            try:
                import hashlib as _hl416
                _dig = _hl416.sha256(
                    json.dumps(llm_result, ensure_ascii=False, sort_keys=True,
                               default=str).encode("utf-8")).hexdigest()[:16]
            except Exception as _e_dig:
                silent_exc(_e_dig, where="PulseSemanticComprehension.m416.proposal_digest",
                           level="debug")
                _dig = ""
            if _gate_ok:
                _state, _rej = "done", ""
            else:
                _state, _rej = "rejected", str(_gate_why or "gate_rejected")
                try:
                    import config as _c49471psw
                    if bool(getattr(_c49471psw, "M49471_SEMANTIC_CACHE_GUARD", False)):
                        from nucleus.llm.semantic_cache import (
                            build_proposal_summary as _m49471_bps_w,
                            remember_proposal_summary as _m49471_rps_w,
                        )
                        _m49471_psw = _m49471_bps_w(
                            llm_result, local_intent=str(_local_intent or ""),
                            local_method=str(_local_method or ""),
                            reject_reason=_rej, gate_ok=False)
                        if isinstance(_m49471_psw, dict):
                            _m49471_rps_w(
                                str((ctx or {}).get("correlation_id") or ""),
                                _m49471_psw,
                                session_key=str((ctx or {}).get("session_key") or ""))
                except Exception as _e49471psw:
                    silent_exc(_e49471psw, "PulseSemanticComprehension.m49471.worker_summary",
                               level="debug")
            return self._m416_shadow_row(
                ctx, elapsed_ms=_elapsed_ms, state=_state, reject_reason=_rej,
                gate_ok=bool(_gate_ok), gate_why=str(_gate_why or ""),
                llm_intent=str(_llm_intent or ""), llm_conf=_llm_conf,
                llm_method=str(_llm_method or ""), llm_paths=_llm_paths,
                proposal_digest=_dig)
        except Exception as _e:
            silent_exc(_e, where="PulseSemanticComprehension.m416.worker", level="debug")
            try:
                _el = (time.monotonic() - _t0) * 1000.0
                return self._m416_shadow_row(
                    ctx, elapsed_ms=_el, state="error",
                    reject_reason=f"error:{type(_e).__name__}", gate_ok=None)
            except Exception as _e2:
                silent_exc(_e2, where="PulseSemanticComprehension.m416.worker.err_row",
                           level="debug")
                return {"state": "error", "reject_reason": "error:internal",
                        "correlation_id": str((ctx or {}).get("correlation_id") or "")}

    def _load_lessons(self):
        """从文件加载学习库"""
        try:
            if os.path.exists(self._lessons_file):
                with open(self._lessons_file, encoding='utf-8') as f:
                    self._lessons = json.load(f)
        except Exception as e:
            self._log(LogLevel.INFO, f"[WARNING] PulseSemanticComprehension.py:738: {type(e).__name__}: {e}")
            self._lessons = {}

    def _save_lessons(self):
        """保存学习库到文件（★367 后续：原子写）"""
        try:
            os.makedirs(os.path.dirname(self._lessons_file), exist_ok=True)
            # ★367 后续（non_atomic_write 收口）：原来裸 open('w')，写一半被打断会留下
            #   半截 JSON ⇒ 下次 `_load_lessons` 解析失败并把 `self._lessons` 置空
            #   ⇒ **学习库整体丢失**（这是"非原子写"里代价最大的一种：不是丢一次写，是丢全部）。
            if not safe_write_json(self._lessons_file, self._lessons, indent=2):
                self._log(LogLevel.WARNING, "学习库保存失败（原子写返回 False，需关注）")
        except Exception as e:
            self._log(LogLevel.WARNING, f"学习库保存失败: {e}")

    # ========== 公开接口 ==========

    def get_confidence_threshold(self) -> float:
        return self._confidence_threshold

    def set_confidence_threshold(self, threshold: float):
        """动态调整低置信度阈值（知识蒸馏）"""
        self._confidence_threshold = max(0.3, min(0.9, threshold))

    def get_lessons(self, limit: int = 10) -> list:
        """获取最近的学习记录"""
        with self._lessons_lock:
            items = sorted(self._lessons.values(), key=lambda x: x["timestamp"], reverse=True)
            return items[:limit]

    def _on_status_request(self) -> dict[str, Any]:
        return self.get_stats()

    def get_stats(self) -> dict[str, Any]:
        """获取统计信息"""
        return {
            "organ": self.organ_name,
            "classify_count": self._classify_count,
            "low_confidence_count": self._low_confidence_count,
            "sample_count": self._sample_count,
            "llm_call_count": self._llm_call_count,
            "lesson_count": self._lesson_count,
            "confidence_threshold": self._confidence_threshold,
            "api_call_count_this_hour": self._api_call_count,
            "is_running": self.is_running,
        }

    # ========== 共振条件 ==========

    def get_resonance_conditions(self) -> list:
        return [
            {
                "organ_name": self.organ_name,
                "event_types": [
                    Event.SEMANTIC_CLASSIFY,
                    SystemEvent.STATUS_REQUEST,
                ],
                "min_priority": 1,
            }
        ]

    # ========== 状态持久化 ==========

    def get_state_snapshot(self) -> dict[str, Any]:
        return {
            "confidence_threshold": self._confidence_threshold,
            "sample_counter": self._sample_counter,
        }

    def load_state_snapshot(self, state: dict[str, Any]):
        self._confidence_threshold = state.get("confidence_threshold", 0.7)
        self._sample_counter = state.get("sample_counter", 0)

    # ★398刀4：预埋未接 —— 全仓 0 调用点（398 实测 64 def / 0 引用）。
    #   场共振阶段（PHASE19+）再接线；在那之前不要当它是已生效的场感知能力。
    def on_field_oscillation(self, frequency: float, amplitude: float,
                              phase: float, field_strength: float) -> dict[str, Any] | None:
        return None


# ========== 自测 ==========

# ★插件化阶段1：器官注册表声明（供 organ_loader.scan_organs_directory 扫描发现）
ORGAN_META = {
    "name": "语义理解器",
    "class_name": "PulseSemanticComprehension",
    "attr_name": "semantic_comprehension",
    "system": "brain",
    "always_online": True,
    "feature_flag": None,
    "extra_deps": {
        "qica": "qica",
        "lung": "肺",
        "node_pool": "node_pool",
    },
    "post_wiring": [],
}

