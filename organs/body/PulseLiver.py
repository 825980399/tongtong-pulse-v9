# -*- coding: utf-8 -*-
"""
PulseLiver —— 肝器官 · 知识自我优化（共享记忆版）

版本: v10 PulseNet
设计: 内部协作者、内部协作者、内部协作者
日期: 2026年9月9日

职责: 订阅 HeartEvent.BEAT、KnowledgeEvent.WRITTEN、ReflectionEvent.INSIGHT 三类脉冲，执行 L1→L2 压缩、L2→L3 融合、噪声检测与矛盾检测，把零散感知沉淀为认知与智慧，并驱动本能节点的学习、升级与降级。
机制: _check_and_optimize 按后台节奏触发两级压缩——_compress_l1_to_l2 走 _group_by_path_prefix 分组、_collect_group_features 取特征、_build_l2_summary 生成摘要、_compress_group 落盘；_fuse_l2_to_l3 先 _build_knowledge_association_graph 构图再 _fuse_group 融合；全过程经 _assess_node_quality 质量门控，通过后发射 KnowledgeEvent.COMPRESSED / KnowledgeEvent.FUSED。
定位: 知识层的「代谢中枢」，上接胃写入的原始节点，下为共振检索提供高质量的 L2/L3 候选。
"""
import os
import re
import sys
import threading
import time
import traceback
from collections import Counter
from typing import Any

import config
from config import TIMEOUT_CONFIG

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from base.BasePulseOrgan import BasePulseOrgan
from nucleus import thread_guard  # ★374刀9：线程引导滞留观测
from nucleus._silent_except import silent_exc
from nucleus.const import (
    DigestEvent,
    ErrorCode,
    Event,
    HeartEvent,
    KnowledgeEvent,
    LogLevel,
    ReflectionEvent,
    SystemEvent,
)
from nucleus.events.EventTap import tap_publish  # ★第17批 T3：旁路事件发布入口
from nucleus.knowledge_noise_filter import (
    DOMAIN_SUFFIXES,
    get_top_valuable_keywords,
    has_template_compat,
    is_path_fragment_word,
    strip_template_compat,
)
from nucleus.mnemosyne.PulseNode import PulseNode
from nucleus.logging.display import preview_text

# ★往期批次 相关任务（Dxxx）：无人值守资源看门狗（被动、节流、零副作用）
#   随心跳节流采样进程 RSS / 句柄 / 线程 / 打开文件，超阈值告警，
#   并为 5051 故障面板提供数据。阈值为模块常量，不依赖 config 运行开关（红线）。
_RESOURCE_SAMPLE_INTERVAL_SEC = 300.0      # 每 5 分钟采样一次（随心跳触发、内部节流）
_RESOURCE_RSS_WARN_BYTES = 6 * 1024 ** 3   # RSS 超 6GB 告警
_RESOURCE_RSS_GROWTH_BYTES = 2 * 1024 ** 3  # 单采样周期内 RSS 增长超 2GB 告警
_RESOURCE_HANDLES_WARN = 5000              # 句柄数超 5000 告警（Windows num_handles）
_RESOURCE_OPEN_FILES_WARN = 2000           # 打开文件数超 2000 告警（*nix open_files）

# ★364刀A4：融合失败退避封顶时长（6 小时，与既有实现一致，外提为常量便于单测）
_M364_FUSE_BACKOFF_CAP_SEC = 6 * 3600.0


def m364_fuse_backoff_plan(fail_count, fingerprint, prev_fingerprint, base_block,
                           cap=_M364_FUSE_BACKOFF_CAP_SEC):
    """364 刀A4：融合失败退避决策（纯函数，便于单测，无副作用）。

    reason 四档：
      - "first"                 首次失败：base_block 起步
      - "fingerprint_changed"   数据指纹已变化 ⇒ 失败计数重置为 1，退避回到起步档
                                （旧实现只增不减：数据演化后仍按累计次数长时间退避）
      - "data_unchanged_capped" 指纹未变且已失败 ≥2 次 ⇒ 直接封顶，语义是「等数据演化」
                                （旧实现指纹只影响日志措辞，不影响是否重试 ⇒ 逐级 5→10→…→160min 不收敛）
      - "exponential"           其余：base * 2^(n-1)，封顶 cap
    返回 (block_duration, next_fail_count, reason)
    """
    if prev_fingerprint is not None and fingerprint != prev_fingerprint:
        return float(min(base_block, cap)), 1, "fingerprint_changed"
    if fail_count <= 1:
        return float(min(base_block, cap)), 1, "first"
    if fingerprint == prev_fingerprint:
        return float(cap), int(fail_count), "data_unchanged_capped"
    _mult = min(2 ** max(0, int(fail_count) - 1), 72)
    return float(min(base_block * _mult, cap)), int(fail_count), "exponential"


def _m418_safe_pn_on() -> bool:
    """`ENABLE_M418_FUSION_SAFE_PATHNAME`（缺省 True；关掉逐字回旧行为）。"""
    try:
        import config as _cfg
        return bool(getattr(_cfg, "ENABLE_M418_FUSION_SAFE_PATHNAME", True))
    except Exception as e:
        silent_exc(e, where="organs.body.PulseLiver::_m418_safe_pn_on", level="debug")
        return True


def _clip_at_sentence(s, n):
    """在 s[:n] 内回退到最后一个句末标点（含）；回退过短则硬切。"""
    if not s:
        return s
    if len(s) <= n:
        return s
    head = s[:n]
    cut = -1
    for ch in "。！？；":
        i = head.rfind(ch)
        if i > cut:
            cut = i
    if cut >= 0:
        keep = cut + 1
        # 保护：回退后不得短于 30 字，且不得少于原窗口一半
        if keep >= 30 and keep >= n * 0.5:
            return head[:keep]
    return head


class PulseLiver(BasePulseOrgan):
    """
    肝 —— 知识自我优化器官（共享记忆版 · v9.5 分层脉冲版）
    """

    # ★493.210A：核心设计文档路径关键词（压缩时排除，原文保留）
    _L1_CORE_DOC_210 = ("BLUEPRINT_CONSTITUTION", "LESSONS_LEARNED",
                        "框架调用关系全景图", "CODE_STYLE")

    def refresh_runtime_params(self):
        """★P1: 刷新运行时参数（热加载后调用）。"""
        try:
            import config as _cfg
            _rp = getattr(_cfg, 'RUNTIME_PARAMS', {})
            if 'liver_noise_threshold' in _rp and hasattr(self, '_noise_threshold'):
                self._noise_threshold = _rp['liver_noise_threshold']
        except Exception as _e:
            # ★PHASE14-P2-1（2026-09-07）：原为 `except Exception: pass`，
            #   配置热加载失败时**完全静默**——「参数没生效」与「参数本来就没配」
            #   在日志上毫无区别，排查时极易误判为配置项不存在。
            #   改为 DEBUG 落盘：正常路径几乎零开销，失败路径留证据。
            #   用 DEBUG 而非 WARNING：该方法位于热加载路径且失败有默认值兜底，
            #   不构成功能异常，不应污染 WARNING 计数。
            self._log(LogLevel.DEBUG,
                      f"运行时参数刷新失败（沿用默认值，不影响主流程）: {_e}")


    def __init__(self, organ_name: str = "肝"):
        super().__init__(organ_name)

        self.node_pool = None
        self._kal = None
        self.knowledge_tree = None
        self.frequency_codec = None
        self.resonance_engine = None

        self._l1_to_l2_count = 0
        self._l2_to_l3_count = 0
        self._reflection_compress_count = 0
        self._last_optimize_time = 0.0   # 上次优化时间戳
        self._last_fuse_time = 0.0       # 融合独立冷却计时器（不共享压缩冷却）

        # 从config加载肝脏配置
        # ★7-5修复(2026-09-05)：以下默认值**必须先于**下方配置加载执行。
        #   原先这段被机械追加在配置加载之后，导致 config.py 里配好的值
        #   被这里的硬编码默认值逐个覆盖（全项目 10 个器官、24 个属性）。
        #   默认值先行、配置覆盖，是「配置优先」的标准顺序。
        self._adaptive_fuse_blocked_paths = {}
        self._adaptive_fuse_blocked_until = 0.0  # ★第80批 T3：原 {} 导致 :2392 `now < {}` 抛 TypeError 崩溃（P0）；改为 float 默认（与 :477 型兜底一致）
        self._association_scan_interval = 0.0
        self._association_scan_offset = 0
        self._clean_failure_counts = {}
        self._compress_cooldown = 300.0
        self._compress_count_this_beat = 0
        self._contradiction_count_this_beat = 0
        self._deep_learn_cooldown = {}
        self._fuse_cooldown_loaded = False
        self._fuse_cooldown_paths = {}
        self._fuse_diagnosed_paths = set()
        self._fuse_fail_count = {}
        self._fuse_fail_fingerprint = {}
        self._fuse_permanent_skip = {}
        self._last_adaptive_fuse_time = 0.0
        self._last_association_scan_time = 0.0
        self._last_below_threshold_count = 0
        self._last_path_noise_skip_count = 0
        self._last_purity_check = 0.0
        self._low_water_triggered_this_beat = False
        self._max_associations_per_scan = 50
        self._optimize_pending = False
        self._path_noise_log_counter = 0
        self._purity_check_count = 0
        self._quote_node_ids = set()
        self._reflection_compress_threshold = 5
        self._reverse_activate_cooldown = {}
        self.snapshot = None
        self._load_liver_config()

        self._lock = threading.Lock()
        # ★P1: 从RUNTIME_PARAMS读取肝脏参数（支持热加载）
        try:
            import config as _cfg
            _rp = getattr(_cfg, 'RUNTIME_PARAMS', {})
            self._noise_threshold = _rp.get("liver_noise_threshold", 5)
        except Exception as _e177:
            silent_exc(_e177, where="organs/body/PulseLiver.py::__init__.174", level="debug")
            self._noise_threshold = 5
        self._noise_detected_count = 0
        self._contradiction_detected_count = 0
        self._instinct_upgrade_count = 0     # 本能升级次数
        self._instinct_downgrade_count = 0   # 本能降级次数
        # ★v25.0新增：代码学习器引用，用于代码调用关联构建
        self._code_learner = None
        # 异步优化防重入
        self._last_snapshot_save_time = 0.0
        self._reasoning_pool = None  # ★v17.0性能优化：推理进程池引用
        self._consolidation_count = 0       # 知识巩固次数
        self._stop_requested = False        # ★L10修复：停止请求标志，融合/压缩循环据此中断
        # ★往期批次 相关任务：资源看门狗状态（被动采样，零副作用）
        self._last_rss_sample = 0.0
        self._rss_baseline = None
        self._rss_samples: list = []   # 最近 RSS 样本（滚动，约 8h 窗口）
        self._rss_prev_sample_ts: float | None = None  # ★165批A3：上一 RSS 采样时间戳（回落间隔计算）
        self._res_handles = None
        self._res_threads = None
        self._res_open_files = None
        self._res_rss_max = None
        self._res_warn_count = 0
        # ★374刀9：线程落差状态（OS 线程数 − Python 活跃线程数 的基线/持续计数）
        self._thread_gap_state: dict = {}
    def _load_liver_config(self):
        """从config加载肝脏配置，失败时使用兜底值"""
        # ★骨架优化：统一配置加载（基类 _get_config_section 内部已安全处理异常）
        cfg = self._get_config_section('LIVER_CONFIG')
        self._compress_cooldown = cfg.get("compress_cooldown", 300.0)
        self._reflection_compress_threshold = cfg.get("reflection_compress_threshold", 5)
        # ★D4配置中心化：关联扫描间隔与单次上限从硬编码迁移到配置
        self._association_scan_interval = cfg.get("association_scan_interval", 600.0)
        self._max_associations_per_scan = cfg.get("max_associations_per_scan", 50)
        # ★v23.0新增：从config加载融合与矛盾检测词表
        self._causal_keywords = cfg.get("causal_keywords", [])
        self._user_input_markers = cfg.get("user_input_markers", [])
        self._quote_patterns = cfg.get("quote_patterns", [])

    def set_node_pool(self, node_pool):
        self.node_pool = node_pool
        from nucleus.knowledge_access_layer import KnowledgeAccessLayer
        self._kal = KnowledgeAccessLayer(node_pool=node_pool)

    def set_knowledge_tree(self, knowledge_tree):
        self.knowledge_tree = knowledge_tree
    def set_code_learner(self, code_learner):
        self._code_learner = code_learner

    def set_frequency_codec(self, frequency_codec):
        self.frequency_codec = frequency_codec

    def set_resonance_engine(self, resonance_engine):
        self.resonance_engine = resonance_engine
    def set_snapshot(self, snapshot):
        """
        注入知识快照管理器。
        肝脏在压缩/融合生成 L2/L3 节点后，立即调用 snapshot.save() 写入本地。
        """
        self.snapshot = snapshot
    def set_reasoning_pool(self, pool):
        """★v17.0性能优化：注入推理进程池引用，用于批量频率编码"""
        self._reasoning_pool = pool
    def start(self):
        self._stop_requested = False  # ★L10修复：启动时复位停止标志
        super().start()
        self._log(LogLevel.INFO, f"已启动，复盘压缩阈值={self._reflection_compress_threshold}")

    def stop(self):
        self._stop_requested = True   # ★L10修复：请求中断进行中的融合/压缩循环
        super().stop()
        self._log(LogLevel.INFO,
                  f"已停止，L1→L2: {self._l1_to_l2_count}, "
                  f"L2→L3: {self._l2_to_l3_count}, 复盘压缩: {self._reflection_compress_count}")

    def on_pulse(self, pulse: dict[str, Any]):
        if not self.is_running:
            return

        event_type = pulse.get("event_type", "")
        payload = pulse.get("payload", {})

        if event_type in (HeartEvent.BEAT, KnowledgeEvent.WRITTEN):
            self._check_and_optimize(pulse)
        elif event_type == ReflectionEvent.INSIGHT:
            self._on_reflection_insight(payload)
        elif event_type == DigestEvent.KNOWLEDGE:
            # ★第98批 相关任务：肝作为知识代谢中枢，消费代码学习等器官发射的
            #   digest.knowledge 脉冲，避免其成为「孤儿脉冲（发射后无器官接收）」。
            self._on_digest_knowledge(payload)
        elif event_type == SystemEvent.STATUS_REQUEST:
            return self._on_status_request()

    _A133_SRC_MAP = {
        "代码学习": "code_learning", "code_learning": "code_learning",
        "潜意识": "subconscious", "subconscious": "subconscious",
        "内在世界": "inner_world", "inner_world": "inner_world",
        "嘴巴": "assistant", "pulsemouth": "assistant", "耳朵": "assistant",
        "pulseears": "assistant", "assistant": "assistant",
        "双腿": "web_external", "web_external": "web_external",
        "肺": "llm_external", "pulselung": "llm_external", "llm_external": "llm_external",
        "控制器": "browser_external", "pulsecontroller": "browser_external",
        "百科查询器": "browser_external", "browser_external": "browser_external",
        "肝": "liver_internal", "liver_internal": "liver_internal",
    }

    def _m385_a133_canonical_source(self, source_organ) -> str:
        _raw = str(source_organ or "").strip()
        _low = _raw.lower()
        return self._A133_SRC_MAP.get(_raw) or self._A133_SRC_MAP.get(_low) or "external"

    def _a133_should_ingest(self, payload: dict, content: str) -> dict:
        """★493.385 刀4(A133)：肝来源门（SRC/质量/外部限流与落点）；只读，不删存量。"""
        try:
            import config as _c
            _on = bool(getattr(_c, "ENABLE_A133_LIVER_SOURCE_GATE", True))
            _shadow = bool(getattr(_c, "A133_LIVER_GATE_SHADOW", False))
            _qblock = bool(getattr(_c, "A133_QUALITY_BLOCK", True))
            _max_ext = int(getattr(_c, "A133_EXTERNAL_MAX", 3) or 3)
            _win_sec = float(getattr(_c, "A133_EXTERNAL_WINDOW_SEC", 300) or 300)
            _unknown_pol = str(getattr(_c, "A133_UNKNOWN_SOURCE_POLICY", "external") or "external")
        except Exception as _e_g:
            silent_exc(_e_g, "PulseLiver.a133.cfg", level="debug")
            return {"action": "allow", "external": False, "reason": "cfg_error",
                    "canonical": "external", "would_reject": False}
        if not _on:
            return {"action": "allow", "external": False, "reason": "gate_off",
                    "canonical": "", "would_reject": False}
        _txt = str(content or "")
        _src_raw = str((payload or {}).get("source_organ") or "").strip()
        _canon = self._m385_a133_canonical_source(_src_raw)
        _reject_reason = ""
        _review_only = False
        # 1) SRC 自产/assistant 拒收
        if _canon in ("inner_world", "assistant"):
            _reject_reason = f"SRC:{_canon}"
        # 2) 质量子门
        if not _reject_reason and _qblock:
            _qflag = str((payload or {}).get("quality_flag") or "").strip()
            if _qflag and _qflag != "clean":
                if _qflag == "REVIEW":
                    _review_only = True
                else:
                    _reject_reason = f"quality_flag={_qflag}"
            if not _reject_reason and ("功能: (待大模型分析)" in _txt or "功能: Args:" in _txt):
                _reject_reason = "quality_placeholder"
            if not _reject_reason and _canon == "code_learning":
                if (payload or {}).get("m292_nodoc") is True or (payload or {}).get("has_doc") is False:
                    _reject_reason = "quality_nodoc"
                elif _txt.startswith("[自我理解·") and not (payload or {}).get("has_doc") and "def " not in _txt:
                    _reject_reason = "quality_self_placeholder"
        # 3) 外部来源限流/落点
        _external = False
        _over_limit = False
        if _canon in ("llm_external", "browser_external", "external", "web_external"):
            _now = time.time()
            _wins = getattr(self, "_a133_windows", None)
            if not isinstance(_wins, dict):
                _wins = {}
                self._a133_windows = _wins
            _lst = [t for t in _wins.get(_canon, []) if _now - float(t) < _win_sec]
            _over_limit = len(_lst) >= _max_ext
            _lst.append(_now)
            _wins[_canon] = _lst
            if _canon in ("llm_external", "browser_external"):
                _external = True
            elif _canon == "external":
                _external = (_unknown_pol == "external")
            elif _canon == "web_external" and _over_limit:
                _external = True
        if _review_only and not _reject_reason:
            try:
                self._a133_shadow_review = int(getattr(self, "_a133_shadow_review", 0)) + 1
            except Exception as _e_sr385:
                silent_exc(_e_sr385, "PulseLiver.a133.shadow_review_count", level="debug")
        _would_reject = bool(_reject_reason)
        if _shadow:
            try:
                self._a133_would_reject = int(getattr(self, "_a133_would_reject", 0)) + (1 if _would_reject else 0)
            except Exception as _e_wr385:
                silent_exc(_e_wr385, "PulseLiver.a133.shadow_would_reject", level="debug")
            self._log(LogLevel.INFO,
                      f"[A133_GATE_SHADOW] would_reject={_would_reject} would_external={_external} "
                      f"src={_src_raw or '-'} canonical={_canon} reason={_reject_reason or 'allow'}")
            return {"action": "allow", "external": False, "reason": "shadow",
                    "canonical": _canon, "would_reject": _would_reject}
        if _would_reject:
            self._log(LogLevel.INFO,
                      f"[A133_GATE_REJECT] src={_src_raw or '-'} canonical={_canon} reason={_reject_reason}")
            return {"action": "reject", "external": False, "reason": _reject_reason,
                    "canonical": _canon, "would_reject": True}
        if _external:
            self._log(LogLevel.INFO,
                      f"[A133_GATE_EXTERNAL] src={_src_raw or '-'} canonical={_canon} "
                      f"over_limit={_over_limit} -> /外部参考/")
        return {"action": "allow", "external": bool(_external),
                "reason": ("external_rate_limit" if _over_limit else "allow"),
                "canonical": _canon, "would_reject": False}

    def _on_digest_knowledge(self, payload: dict[str, Any]) -> None:
        """★第98批 相关任务：消费 digest.knowledge 脉冲（代码学习等器官发射）。

        肝是框架的「知识代谢中枢」，把消化后的知识点沉淀进共享记忆
        （node_pool），使 digest.knowledge 不再成为孤儿脉冲（发射后无器官接收）。
        注意：log_receive 已在 BasePulseOrgan._handle_pulse_safe 中于 on_pulse 之前
        触发，因此只要本方法被调度，孤儿检测即被消除；本方法仅做知识沉淀，
        任何异常都被静默降级，绝不影响脉冲消费。
        """
        _content = (payload or {}).get("content")
        # ★493.369 刀3(A133前置)：入口 source_organ 占比统计（只观测不改分流）
        _src369 = str((payload or {}).get("source_organ") or "").strip() or "(empty)"
        _m369_counts = getattr(self, "_m369_src_counts", None)
        if not isinstance(_m369_counts, dict):
            _m369_counts = {}
            self._m369_src_counts = _m369_counts
        try:
            _m369_counts[_src369] = int(_m369_counts.get(_src369, 0)) + 1
        except Exception as _e369c:
            silent_exc(_e369c, "PulseLiver._on_digest_knowledge.src_counts", level="debug")
        if not _content:
            return
        # ★493.383 刀4：胃拒收同源联动——坏答案/被拒内容不吸收、不合并增信
        try:
            from nucleus.knowledge.ingest_gate import (
                should_ingest as _si383, is_recently_rejected as _ir383)
            _txt383 = str(_content)
            _src383 = str((payload or {}).get("source_organ") or "")
            _flag383 = (bool((payload or {}).get("stomach_rejected"))
                        or bool((payload or {}).get("rejected_by_stomach"))
                        or bool((payload or {}).get("low_quality"))
                        or bool((payload or {}).get("remedy_dropped"))
                        or _ir383(_txt383)
                        or any(_m in _txt383 for _m in (
                            "[综合]", "[身份]", "我叫任宥曈", "擅长unknown",
                            "我刚刚经历了一次重启", "继续刚才的话题——")))
            if not _flag383 and (_src383 in ("嘴巴", "PulseMouth")
                                 or str((payload or {}).get("source") or "") in ("mouth", "assistant")):
                _ok383, _why383 = _si383(_txt383, "")
                if not _ok383:
                    _flag383 = True
            # ★493.411 E1：external_unverified 贯穿入库闸（开关 False 恢复旧行为）
            _gate411_on_liver = True
            try:
                import config as _cfg411l
                _gate411_on_liver = bool(getattr(
                    _cfg411l, "ENABLE_M49411_EXTERNAL_UNVERIFIED_GATE", True))
            except Exception as _e411lcfg:
                silent_exc(_e411lcfg, "PulseLiver.493411.cfg", level="debug")
                _gate411_on_liver = True
            if _gate411_on_liver and (payload or {}).get("external_unverified") is True:
                self._log(LogLevel.INFO,
                          f"[493.411][肝入库闸] 拒 EXTERNAL_UNVERIFIED src={_src383 or '-'} "
                          f"content={_txt383[:30]}")
                return
            if _flag383:
                self._log(LogLevel.INFO,
                          f"[493.383][肝入库联动] 拒吸收（胃拒/坏答案/低质量） src={_src383 or '-'} "
                          f"content={_txt383[:30]}")
                return
        except Exception as _e383lg:
            silent_exc(_e383lg, "PulseLiver.m383.ingest_gate", level="debug")
        # ★493.385 刀4(A133)：来源分流门（保留 493.383 胃拒联动门之后、G1/G2/G3 之前）
        _a133_ext385 = False
        try:
            _a133_dec385 = self._a133_should_ingest(payload or {}, str(_content))
            if _a133_dec385.get("canonical") == "external":
                _m369_counts["unknown"] = int(_m369_counts.get("unknown", 0)) + 1
            if _a133_dec385.get("action") == "reject":
                return
            _a133_ext385 = bool(_a133_dec385.get("external"))
        except Exception as _e_a133:
            silent_exc(_e_a133, "PulseLiver.a133.gate", level="warning")
        # ★493.277 D1：肝吸收入口三内容门（问句/纯标题/自身输出前缀）
        _m277_c = str(_content).strip()
        # ★493.277b E1：默认拒 + 陈述白名单（「是」不再单独豁免）
        _m277_q = _m277_c.rstrip(" \u3000\t")
        _m277_is_question = _m277_q.endswith(("？", "?", "吗", "呢", "么"))
        # ★493.343 刀6(A58)：只加可观测，不改分流——句末问号/无问号/进入吸收
        self._m343_q_with = int(getattr(self, "_m343_q_with", 0)) + (1 if _m277_is_question else 0)
        self._m343_q_without = int(getattr(self, "_m343_q_without", 0)) + (0 if _m277_is_question else 1)
        _m369_top = sorted(_m369_counts.items(), key=lambda _kv: (-_kv[1], _kv[0]))[:5]
        _m369_txt = ", ".join(f"{_k}:{_v}" for _k, _v in _m369_top)
        self._log(LogLevel.INFO,
                  f"[493.343][肝分流] 句末问号={self._m343_q_with} 无问号={self._m343_q_without} "
                  f"进入吸收={getattr(self, '_m343_absorbed', 0)} 来源={{{_m369_txt}}}…共{len(_m369_counts)}种")
        _m277_stmt = bool(re.search(
            r"是[^。！？\n]{0,20}(?:一种|一类|指|由|属于|分为|包括|用来|用于)", _m277_c)
        ) or ("是指" in _m277_c)
        _m277_g1 = _m277_is_question and not _m277_stmt
        _m277_g2 = bool(re.fullmatch(r"\[[^\]\n]{0,60}\]", _m277_c))
        _m277_g3 = _m277_c.startswith(("我了解到，[", "我了解到：",
                                       "我对自己也有了更深的认识"))
        if _m277_g1 or _m277_g2 or _m277_g3:
            _m277_reason = "G1" if _m277_g1 else ("G2" if _m277_g2 else "G3")
            self._log(LogLevel.DEBUG,
                      f"[277 D1] 拒绝入库 reason={_m277_reason} content={preview_text(_m277_c, 40)}")
            return
        # ★380刀3（T-380-肝吸收去重）：同一正文（sha256 相同）只吸收一次。
        #   改前**根本没有去重**（全文件无 dedup/sha256/hashlib 任何痕迹）——
        #   票面说"去重 key 未生效"偏轻了：真相是从未存在过。实测同一正文一日进肝 70 次。
        #   去重只挡"进肝"，不挡日志之外的行为；重复时打 DEBUG 便于观察，不再建节点。
        if self._m380_digest_seen(str(_content)):
            self._log(LogLevel.DEBUG,
                      f"[380刀3] 肝吸收重复跳过（sha256 命中）: {preview_text(_content, 40)}")
            return
        self._log(LogLevel.DEBUG,
                  f"[第98批T-98b] 肝吸收 digest.knowledge: {preview_text(_content, 50)}")
        # ★493.343 A78（星轨补）：原 `_m343_absorbed` 只有读、从来没有自增点 ⇒ 日志长期
        #   打「吸收=0」，等于给了一条假信号。此处=已过三闸 + 已过去重，即将入池。
        self._m343_absorbed = int(getattr(self, "_m343_absorbed", 0)) + 1
        # ★493.39 刀2：Q8 自我污染旁路标签——自产内容打 origin=self（只加标签+审计，
        #   不改答案生成路径/检索排序；盲评期间答案必须可比）。
        _src_organ = str((payload or {}).get("source_organ", ""))
        _self_origin = self._m49339_is_self_origin(str(_content), _src_organ)
        _keywords = [Event.DIGEST_KNOWLEDGE, _src_organ or "代码学习"]
        if _self_origin:
            _keywords.append("origin=self")
        # ★493.272 刀2 + ★493.375 刀1：外脑来源（subagent/肺/控制器/百科/llm）落 /外部参考/ + source=llm_unverified
        _m272_ext = bool(_a133_ext385 or self._m272_is_external_source(payload or {}))
        _m272_path = "/外部参考/" if _m272_ext else "/自我理解/消化知识"
        if _m272_ext:
            self._log(LogLevel.INFO,
                      f"[493.375 P0-1] 外脑来源分流 src={_src_organ or '-'} -> /外部参考/")
        try:
            if self.node_pool is not None:
                _node = PulseNode(
                    value=_clip_at_sentence(str(_content), 500),
                    keywords=_keywords,
                    source_organ=self.organ_name,
                    evol_level=PulseNode.EVOL_L1,
                    space_path=_m272_path,
                )
                if _m272_ext:
                    _node.source = "llm_unverified"
                    _node.promotion_count = 0
                    self._log(LogLevel.INFO,
                              f"[272刀2] 外脑内容落 /外部参考/ source=llm_unverified "
                              f"src={_src_organ or '-'}")
                self._kal.add_node(_node)
                if _self_origin:
                    self._m49339_audit_self_origin(str(_content), _src_organ, _node)
        except Exception as _e:
            self._log(LogLevel.DEBUG,
                      f"[第98批T-98b] 知识沉淀失败(已忽略): {type(_e).__name__}: {_e}")

    @staticmethod
    def _m272_is_external_source(payload: dict) -> bool:
        """272b D3：结构化白名单；判自产优先，去掉模糊 `model`。"""
        if not isinstance(payload, dict):
            return False
        _org = str(payload.get("source_organ", "") or "")
        _origin = str(payload.get("origin", "") or "")
        _source = str(payload.get("source", "") or "")
        _stype = str(payload.get("source_type", "") or "")
        _provider = str(payload.get("provider", "") or "").lower()
        if _org in {"肺", "PulseLung", "控制器", "PulseController", "百科查询器", "百科", "PulseEncyclopedia"}:
            # ★493.375 刀1(P0-1)：外脑来源必须优先判外部，不得再落 /自我理解/
            return True
        if payload.get("untrusted") is True or str(payload.get("source_url") or "").strip():
            return True
        if _org in {"代码学习", "肝", "潜意识", "成长"} or _origin in {"self", "自产"}:
            return False
        if _source in {"subagent", "llm", "lung", "外部参考"}:
            return True
        if _stype in {"llm", "subagent", "external", "lung"} or _origin in {"llm", "subagent", "external", "lung"}:
            return True
        if any(_p in _provider for _p in ("doubao", "qwen", "gpt", "deepseek", "ark", "百炼", "火")):
            return True
        return False

    #: ★493.39 刀2：自产内容特征标记（曈曈自我强化产物）。
    _M49339_SELF_MARKERS = ("【种子记忆】", "自我理解")

    def _m49339_is_self_origin(self, content: str, source_organ: str) -> bool:
        """判定是否「自产」内容：含种子记忆/自我理解标记，或来源属自我认知链路。

        纯读判定，不改答案生成路径/检索排序。
        """
        if any(_m in (content or "") for _m in self._M49339_SELF_MARKERS):
            return True
        return source_organ in ("PulseSelfAwareness", "PulseNarrativeSelf",
                                "PulseSubconscious", "自我认知", "叙事自我")

    def _m49339_audit_self_origin(self, content: str, source_organ: str, node) -> None:
        """★493.39 刀2：旁路审计——记录自产内容被吸收（只写日志，不改答案/排序）。"""
        import hashlib
        import json
        import os
        import time
        from nucleus._silent_except import silent_exc as _sexc
        try:
            _rec = {
                "ts": round(time.time(), 3),
                "content_sha16": hashlib.sha256(
                    str(content).encode("utf-8")).hexdigest()[:16],
                "content_preview": str(content)[:120],
                "source_organ": source_organ,
                "origin": "self",
                "action": "absorb",
                "node_id": getattr(node, "node_id", ""),
                "weight_policy": "0.5(record_only; 盲评期间不改排序/答案)",
                "retrieved_count": getattr(node, "activation_count", 0),
            }
            _p = os.path.join("data", "monitor", "self_origin_audit.jsonl")
            _d = os.path.dirname(_p)
            if _d:
                os.makedirs(_d, exist_ok=True)
            with open(_p, "a", encoding="utf-8") as _f:
                _f.write(json.dumps(_rec, ensure_ascii=False) + "\n")
        except Exception as _e:
            _sexc(_e, where="PulseLiver::_m49339_audit_self_origin", level="debug")

    #: ★380刀3（T-380-肝吸收去重）：去重表上限（超了按先入先出淘汰；只防内存无限涨，不影响正确性）。
    _M380_DIGEST_SEEN_MAX = 4096

    def _m380_digest_seen(self, text: str) -> bool:
        """返回 True = 这条正文已吸收过（应跳过）；False = 首见，已登记。

        指纹用 **sha256(正文)**，不用"前 N 字"：正文前 50 字常常相同
        （`【种子记忆】[自我理解·X] …`），按前缀去重会把不同内容误判成重复。
        """
        try:
            import hashlib as _hl
            _fp = _hl.sha256(str(text).encode("utf-8", "ignore")).hexdigest()
            _seen = self.__dict__.setdefault("_m380_digest_seen_set", set())
            _order = self.__dict__.setdefault("_m380_digest_seen_order", [])
            if _fp in _seen:
                return True
            _seen.add(_fp)
            _order.append(_fp)
            # ★380刀3：上限从**类**上取（`getattr(type(self), …)`），
            #   这样单测拿桩对象调本方法也不会 AttributeError（桩没有实例属性）。
            _cap = int(getattr(type(self), "_M380_DIGEST_SEEN_MAX", 4096) or 4096)
            while len(_order) > _cap:
                _old = _order.pop(0)
                _seen.discard(_old)
            return False
        except Exception as _e:
            silent_exc(_e, where="PulseLiver::_m380_digest_seen", level="debug")
            return False        # 判不了就照旧吸收（宁可重复，不可丢知识）

    def get_resonance_conditions(self) -> list[dict[str, Any]]:
        return [
            {
                "organ_name": self.organ_name,
                "event_types": [
                    HeartEvent.BEAT,
                    KnowledgeEvent.WRITTEN,
                    ReflectionEvent.INSIGHT,
                    DigestEvent.KNOWLEDGE,  # ★第98批 相关任务：肝订阅 digest.knowledge，吸收消化知识
                ],
                "min_priority": 1,
            }
        ]

    def _on_reflection_insight(self, payload: dict[str, Any]):
        if self.node_pool is None:
            return

        domain = payload.get("domain", "通用")
        issue_types = payload.get("issue_types", [])

        with self._lock:
            reflection_path = f"/反思/对话复盘/{domain}"
            l1_nodes = self._kal.query_nodes(
                evol_level=PulseNode.EVOL_L1,
                space_path_prefix=reflection_path,
                limit=100
            )

            if len(l1_nodes) >= self._reflection_compress_threshold:
                success = self._compress_reflections(l1_nodes, domain, issue_types)
                if success:
                    self._reflection_compress_count += 1
                    self._last_optimize_time = time.time()
                    self._log(LogLevel.INFO,
                             f"复盘压缩完成: {domain}领域 {len(l1_nodes)}条 L1→L2, "
                             f"总计复盘压缩: {self._reflection_compress_count}")

    def _compress_reflections(self, nodes: list[PulseNode], domain: str, issue_types: list[str]) -> bool:
        try:
            type_counter = Counter()
            # ★v25.1 P1智能化: 关键词共现关系提取——哪些关键词经常一起出现
            _cooccurrence = Counter()  # (kw1, kw2) → count
            for node in nodes:
                _node_kws = [kw for kw in node.keywords if kw]
                for kw in _node_kws:
                    type_counter[kw] += 1
                # 提取共现对（同一节点中出现的关键词对）
                for i in range(len(_node_kws)):
                    for j in range(i + 1, len(_node_kws)):
                        _pair = tuple(sorted([_node_kws[i], _node_kws[j]]))
                        _cooccurrence[_pair] += 1

            top_types = [kw for kw, _ in type_counter.most_common(5)]
            # 提取最强共现关系（Top3）
            _top_relations = [
                f"{p[0]}↔{p[1]}" for p, _ in _cooccurrence.most_common(3)
            ]

            # ★v25.1 P1智能化: 结构化语义摘要——核心概念+共现关系+模式总结
            _relation_text = f"，关键关联: {'; '.join(_top_relations)}" if _top_relations else ""
            summary = (
                f"[复盘认知·{domain}领域] "
                f"基于{len(nodes)}次复盘提炼: 核心概念={', '.join(top_types)}"
                f"{_relation_text}。"
                f"模式: {domain}领域反复出现上述概念组合，"
                f"建议在后续对话中针对性强化相关能力。"
            )

            suggested_actions = list({
                kw for node in nodes
                for kw in node.keywords
                if kw in ("reinforce_identity", "prefer_rule_inference", "improve_user_recognition")
            })

            # ===== 新增：压缩前检查摘要是否包含元描述特征 =====
            _summary_meta_patterns = [
                "根据您的要求", "以下是关于", "在.*的交叉探索中",
                "我们可以从以下几个维度", "这是一个非常有深度的议题",
                "请使用你.*全新的.*回答", "严格.*三段固定结构",
            ]
            _summary_is_meta = False
            for _p in _summary_meta_patterns:
                if re.search(_p, summary):
                    _summary_is_meta = True
                    break

            if _summary_is_meta:
                # 摘要包含元描述特征，降低压缩质量
                self._log(LogLevel.INFO, f"压缩拦截(元描述): {preview_text(summary, 60)}")
                # 不创建L2节点，让这些L1保持临时状态自然淘汰
                return False
            # ===== 压缩拦截结束 =====

            l2_node = PulseNode(
                value=summary,
                keywords=top_types + suggested_actions,
                source_organ=self.organ_name,
                evol_level=PulseNode.EVOL_L2,
                importance=PulseNode.IMPORTANCE_A,
                abstraction=0.6,  # ★v25.1: 语义融合后抽象度提高
                space_path=f"/反思/对话复盘/{domain}",
            )
            # ★v25.1 P1智能化: 记录语义关系（供后续检索和融合使用）
            if _top_relations:
                l2_node.semantic_relations = _top_relations
                l2_node.cooccurrence_patterns = dict(_cooccurrence.most_common(10))
            # 复盘压缩产生的节点标记为内视（源自自身行为反思）
            l2_node.view_mode = "INNER_VIEW"
            l2_node.trust_score = 85.0
            if self.frequency_codec:
                self.frequency_codec.encode_node(l2_node)
            if self.node_pool:
                self._kal.add_node(l2_node)
            if self.knowledge_tree:
                self.knowledge_tree.register_path(f"/反思/对话复盘/{domain}")

            if self.info_field and self.pulse_core:
                # v9.5: 知识压缩脉冲标记为L2认知思考层
                optimize_pulse = self.pulse_core.emit(
                    source_organ=self.organ_name,
                    event_type=KnowledgeEvent.COMPRESSED,
                    payload={
                        "from_level": "L1",
                        "to_level": "L2",
                        "space_path": f"/反思/对话复盘/{domain}",
                        "node_count": len(nodes),
                        "result_node_id": l2_node.node_id,
                        "compression_type": "reflection_insight",
                    },
                    priority=5,
                    layer="L2"
                )
                self.info_field.publish(optimize_pulse)

            return True

        except Exception as e:
            self._log(LogLevel.ERROR, f"复盘压缩失败 ({domain}): {e}",
                    error_code=ErrorCode.EXECUTION_FAILED)
            return False

    def _check_and_optimize(self, pulse: dict[str, Any]):
        """心跳驱动：异步执行知识优化（★v24.0减负：不在心跳线程中同步重活）"""
        if self.node_pool is None:
            return

        # ★往期批次 相关任务：心跳触发资源看门狗采样（节流在方法内，零副作用）
        self._maybe_sample_resource()

        # 防重入：如果已有优化任务在执行，跳过本次心跳
        if getattr(self, '_optimize_pending', False):
            return

        # 噪音检测（轻量同步，保留）
        self._detect_noise()

        # 将重活提交到自适应任务池异步执行
        if self.info_field and hasattr(self.info_field, 'submit_adaptive_task'):
            self._optimize_pending = True
            success = self.info_field.submit_adaptive_task(
                self._do_optimize,
                task_name="肝知识优化",
                priority="normal"
            )
            if not success:
                self._optimize_pending = False
                # 提交失败，同步执行
                self._do_optimize()
        else:
            # 信息场不可用，同步执行
            self._do_optimize()

    # ===================== 往期批次 相关任务：资源看门狗 =====================
    def _maybe_sample_resource(self) -> None:
        """★相关任务：心跳节流触发资源采样（被动、零副作用）。"""
        _now = time.time()
        if _now - self._last_rss_sample < _RESOURCE_SAMPLE_INTERVAL_SEC:
            return
        self._last_rss_sample = _now
        try:
            self._sample_resource_usage()
        except Exception as _e:
            self._log(LogLevel.DEBUG, f"[T-107a] 资源采样失败(已忽略): {type(_e).__name__}: {_e}")

    def _sample_resource_usage(self) -> None:
        """采样本进程 RSS / 句柄 / 线程 / 打开文件，超阈值告警并记录基线。"""
        try:
            import psutil
        except Exception as e:
            silent_exc(e, where="organs.body.PulseLiver::_sample_resource_usage L444", level="debug")
            return  # psutil 不可用则跳过（不影响主流程）
        _proc = psutil.Process(os.getpid())
        _mem = _proc.memory_info()
        _rss = int(getattr(_mem, "rss", 0))
        try:
            _handles = int(_proc.num_handles())
        except Exception as e:
            silent_exc(e, where="organs.body.PulseLiver::_sample_resource_usage L451", level="debug")
            _handles = None
        try:
            _open_files = len(_proc.open_files())
        except Exception as e:
            silent_exc(e, where="organs.body.PulseLiver::_sample_resource_usage L455", level="debug")
            _open_files = None
        try:
            _threads = int(_proc.num_threads())
        except Exception as e:
            silent_exc(e, where="organs.body.PulseLiver::_sample_resource_usage L459", level="debug")
            _threads = None

        self._rss_samples.append(_rss)
        if len(self._rss_samples) > 96:   # 保留约 8h（5min*96）滚动窗口
            self._rss_samples.pop(0)
        self._res_rss_max = max(self._res_rss_max, _rss) if self._res_rss_max is not None else _rss
        self._res_handles = _handles
        self._res_open_files = _open_files
        self._res_threads = _threads
        # ★374刀9：引导滞留的**持续增量**观测——差值持续为正 ⇒ 有线程不在 Python 视野里
        _gap = thread_guard.gap_delta(_threads)
        self._thread_gap_state = thread_guard.next_gap_state(self._thread_gap_state, _gap)

        if self._rss_baseline is None:
            self._rss_baseline = _rss
        _growth = _rss - self._rss_baseline

        _warned = False
        if _rss > _RESOURCE_RSS_WARN_BYTES:
            self._log(LogLevel.WARNING,
                      f"[T-107a] RSS 偏高: {_rss/1024**3:.2f}GB (> {_RESOURCE_RSS_WARN_BYTES/1024**3:.0f}GB 阈值)")
            _warned = True
        if _growth > _RESOURCE_RSS_GROWTH_BYTES:
            self._log(LogLevel.WARNING,
                      f"[T-107a] RSS 增长过快: 相对基线 +{_growth/1024**3:.2f}GB "
                      f"(阈值 +{_RESOURCE_RSS_GROWTH_BYTES/1024**3:.0f}GB)")
            _warned = True
        if _handles is not None and _handles > _RESOURCE_HANDLES_WARN:
            self._log(LogLevel.WARNING,
                      f"[T-107a] 句柄数偏高: {_handles} (> {_RESOURCE_HANDLES_WARN})")
            _warned = True
        if _open_files is not None and _open_files > _RESOURCE_OPEN_FILES_WARN:
            self._log(LogLevel.WARNING,
                      f"[T-107a] 打开文件数偏高: {_open_files} (> {_RESOURCE_OPEN_FILES_WARN})")
            _warned = True
        if _warned:
            self._res_warn_count += 1
        if self._thread_gap_state.get("warn"):
            # ★432刀3：措辞纠偏。原句「疑似有线程卡在引导期」是**错判** ——
            #   376刀3 三份落差快照已证：`未登记 == gap`、`ident域=一致`、
            #   每拍新增 2–3 个 tid 但总量只 +1/小时 ⇒ 原生线程池轮换，不是卡引导期。
            #   「卡在引导期」有它自己的判据（`thread_guard.stuck_snapshot()`，即
            #   `safe_start` 的 SAFE_START_TIMEOUT_SEC 超时未 guide），落差数不该冒充它。
            self._log(LogLevel.WARNING,
                      f"[374刀9] 线程落差仍在增大: OS线程−Python活跃={_gap} "
                      f"(基线 {self._thread_gap_state.get('base')} · 比基线 "
                      f"+{self._thread_gap_state.get('delta')} · 连续 "
                      f"{self._thread_gap_state.get('persist')} 个采样点) "
                      f"⇒ 疑似原生线程池扩张或线程未登记；查「卡在引导期」请用 "
                      f"thread_guard.stuck_snapshot（当前 "
                      f"{len(thread_guard.stuck_snapshot())} 条）")
            self._res_warn_count += 1
            # ★376刀3（观察票）：只在**已判 warn** 的分支里补一份落差快照
            #   （Python 侧清单 + 未登记 tid 集合 + 与上一拍的 tid 差分），
            #   答「那几十条是谁起的」。限流在 thread_guard.should_snapshot：
            #   首告警 / 落差再涨 ≥5 / 每 12 拍一次 ⇒ 131 拍不会刷屏。
            #   不改判据、不改调度、不改采样间隔；未到条件返回 None。
            #   _m376_d3_gap_snapshot
            thread_guard.maybe_gap_snapshot(_gap, _threads, _proc)
        try:
            _uptime_s = time.time() - _proc.create_time()
        except Exception as _e:
            silent_exc(_e, where="organs.body.PulseLiver::_sample_resource_usage L499", level="debug")
            _uptime_s = None
        # ★165批A3：RSS 下行台阶回落告警（与上一采样点比跌幅 >200MB 即告警，归因不再靠推定）
        _prev_rss = self._rss_samples[-2] if len(self._rss_samples) >= 2 else None
        if _prev_rss is not None and (_prev_rss - _rss) > 200 * 1024 ** 2:
            _a3_interval = (time.time() - self._rss_prev_sample_ts) if self._rss_prev_sample_ts else None
            _a3_interval_str = f"{_a3_interval:.0f}s" if _a3_interval is not None else "N/A"
            self._log(LogLevel.WARNING,
                      f"[T-107a] RSS 台阶回落: 前={_prev_rss/1024**3:.2f}GB "
                      f"现={_rss/1024**3:.2f}GB Δ=-{(_prev_rss - _rss)/1024**3:.2f}GB "
                      f"采样间隔={_a3_interval_str}")
        self._rss_prev_sample_ts = time.time()
        _uptime_str = f"进程启动≈{_uptime_s:.0f}s" if _uptime_s is not None else "进程启动时刻不可用"
        self._log(LogLevel.DEBUG,
                  f"[T-107a] 资源采样: RSS={_rss/1024**3:.2f}GB 句柄={_handles} "
                  f"打开文件={_open_files} 线程={_threads} 线程落差={_gap} "
                  f"基线增长={_growth/1024**3:.2f}GB {_uptime_str}")

    def _resource_stats(self) -> dict:
        """暴露资源看门狗最新快照（供 get_stats / 5051 面板消费）。"""
        return {
            "rss_bytes": self._rss_samples[-1] if self._rss_samples else None,
            "rss_max_bytes": self._res_rss_max,
            "rss_baseline_bytes": self._rss_baseline,
            "handles": self._res_handles,
            "open_files": self._res_open_files,
            "threads": self._res_threads,
            # ★374刀9：线程落差与持续计数（None 表示本次拿不到 OS 线程数，不是 0）
            "thread_gap": self._thread_gap_state.get("delta"),
            # ★432刀3：上面 `thread_gap` 是**相对基线**的增长量(delta)。基线复跟后
            #   delta 会归 0，绝对落差就没人看得见了 ⇒ 补绝对值字段（只加不改）。
            "thread_gap_abs": self._thread_gap_state.get("gap"),
            "thread_gap_base": self._thread_gap_state.get("base"),
            "thread_gap_persist": self._thread_gap_state.get("persist"),
            # ★376刀3：最近一份落差快照摘要（从没抓过 ⇒ None，不是 0）
            "thread_gap_snapshot": thread_guard.gap_snapshot_summary(),
            "warn_count": self._res_warn_count,
            "sample_count": len(self._rss_samples),
        }

    def _get_background_tempo(self) -> float:
        """★P2-1：标准化获取后台任务强度系数（消除锁内对 runtime_tempo 单例的隐式耦合）。

        原实现在 ``_do_optimize`` 锁内用 ``from nucleus.runtime_tempo import
        get_runtime_tempo`` 即时 import 并调用单例方法，属于隐式耦合且锁内有 import 开销。
        现统一经器官级标准接口获取，行为完全不变（成功返回值一致，异常回退 1.0）。
        """
        try:
            from nucleus.runtime_tempo import get_runtime_tempo
            _t = get_runtime_tempo().get_background_tempo()
            # ★主线第75批 T2：防御性类型检查（修复历史上 float/dict 比较崩溃）。
            #   若返回值非数值（如误返回整字典），记录类型与内容并回退 1.0，
            #   避免后续 min/max 触发 '<' not supported between float and dict。
            if not isinstance(_t, (int, float)) or isinstance(_t, bool):
                self._log(LogLevel.WARNING,
                          f"[肝] 后台节奏返回值类型异常: {type(_t).__name__}={_t!r}，"
                          f"已回退 1.0（防御 float/dict 比较崩溃）")
                return 1.0
            return float(_t)
        except Exception as _e:
            self._log(LogLevel.WARNING,
                      f"[肝] 获取后台节奏失败({type(_e).__name__})，回退 1.0")
            return 1.0

    def _do_optimize(self):
        """执行知识优化（压缩/融合/矛盾检测/本能升级）"""
        try:
            if self.node_pool is None:
                return

            # ★v24.0修复：每次优化任务开始时重置单次周期计数器
            self._compress_count_this_beat = 0
            self._contradiction_count_this_beat = 0
            self._low_water_triggered_this_beat = False

            # ★PERIOD-3修复: 锁内只做轻量临界区（计数与阈值判定），
            #   重型压缩/融合/矛盾检测/图谱构建全部移到锁外，避免持锁做 O(n^2) 遍历阻塞其它线程
            _do_compress = False
            _do_fuse = False
            _do_contradiction = False
            _do_instinct_deep = False
            _do_instinct_upgrade = False
            _do_consolidate = False
            _do_purity_check = False
            _do_association_scan = False
            with self._lock:
                self._compress_count_this_beat += 1
                if self._compress_count_this_beat > 10:
                    self._log(LogLevel.WARNING, f"单次心跳压缩次数超限({self._compress_count_this_beat}次)，强制停止本周期优化")
                    return

                stats = self._kal.get_stats()
                evol_dist = stats.get("evol_distribution", {})

                l1_count = evol_dist.get("L1", 0)
                l2_count = evol_dist.get("L2", 0)
                l3_count = evol_dist.get("L3", 0)

                # 知识密度低水位检测：L1占比过高时主动跨路径压缩
                total = l1_count + l2_count + l3_count
                if total > 10 and l1_count > 0 and not self._low_water_triggered_this_beat:
                    l1_ratio = l1_count / total
                    if l1_ratio > 0.7:
                        self._low_water_triggered_this_beat = True
                        self._log(LogLevel.INFO,
                                 f"知识密度低水位: L1占比={l1_ratio:.1%} (L1={l1_count}, L2={l2_count}, L3={l3_count})，触发主动压缩")
                        _do_compress = True

                if l1_count >= self._get_l1_threshold():
                    _do_compress = True

                if l2_count >= self._get_l2_threshold():
                    _do_fuse = True

                # 主动矛盾检测：只要L2节点≥2，就尝试跨路径检测矛盾
                if l2_count >= 2:
                    _do_contradiction = True

                # 从追问中学习：L4本能被频繁追问但缺乏L3节点支撑
                if l3_count >= 1 and l2_count >= 5:
                    _do_instinct_deep = True

                # 本能升级检查：L3节点≥1时尝试升级为本能
                if l3_count >= 1:
                    _do_instinct_upgrade = True

                # 知识巩固：对高质量L2节点提升重要性
                if l2_count >= 1:
                    _do_consolidate = True

                # ===== 通用知识纯净框架: 周期自检——清理低质量节点 =====
                if l2_count >= 3 and not hasattr(self, '_last_purity_check'):
                    self._last_purity_check = 0
                    self._purity_check_count = 0

                if l2_count >= 3 and hasattr(self, '_purity_check_count'):
                    self._purity_check_count += 1
                    if self._purity_check_count >= 30:  # 每30次优化触发一次
                        self._purity_check_count = 0
                        _do_purity_check = True

                # 冷却保护：每10分钟最多执行一次关联扫描，防止日志风暴（D4：间隔走配置）
                # ★runtime_tempo自适应：无对话时加速扫描，有对话时减速
                if l2_count >= 3:
                    if not hasattr(self, '_last_association_scan_time'):
                        self._last_association_scan_time = 0.0
                    now = time.time()
                    # ★P2-1：经器官级标准接口获取后台节奏（消除锁内对单例的隐式耦合）
                    _tempo = self._get_background_tempo()
                    # ★主线第79批 T2：防御性兜底——_tempo 应为数值(后台节奏系数)，
                    #   若因任何原因非数值(dict/None/str/bool)则回退 1.0，
                    #   避免 min(3.0, _tempo) 触发 float<dict / float<NoneType 崩溃
                    #   (75批已在 _get_background_tempo 加守卫，此处为调用点双保险)。
                    if not isinstance(_tempo, (int, float)) or isinstance(_tempo, bool):
                        _tempo = 1.0
                    _adjusted_interval = self._association_scan_interval * max(0.3, min(3.0, _tempo))
                    if now - self._last_association_scan_time >= _adjusted_interval:
                        self._last_association_scan_time = now
                        _do_association_scan = True

            # ★重型操作全部移到锁外执行
            # ★L10修复：每个重活之间检查停止请求，stop 后不再继续后续重活
            if _do_compress and not self._stop_requested:
                self._compress_l1_to_l2()
            if _do_fuse and not self._stop_requested:
                self._fuse_l2_to_l3()
            if _do_contradiction and not self._stop_requested:
                self._detect_contradictions("/", [])
            if _do_instinct_deep and not self._stop_requested:
                self._check_instinct_deep_learn()
            if _do_instinct_upgrade and not self._stop_requested:
                self._check_instinct_upgrade()
            if _do_consolidate and not self._stop_requested:
                self._consolidate_knowledge()
            if _do_purity_check and not self._stop_requested:
                self._periodic_purity_check()
            if _do_association_scan and not self._stop_requested:
                self._semantic_association_scan()

        except Exception as e:
            # ★主线第79批 T2：同根因错误聚合上报（避免 float<dict 等类型崩溃每日刷屏）
            self._report_optimize_error(e)
        finally:
            self._optimize_pending = False

    # ===== ★主线第79批 T2：同根因错误聚合上报 =====
    # 历史问题：肝异步优化任务因 float<dict / float<NoneType 类型不匹配每次都打完整
    # 日志，形成日志风暴(每日约21次)。现按错误签名聚合——首次出现打完整 traceback，
    # 之后仅按时间窗口/次数阈值周期汇总上报一次，避免刷屏且保留可观测性。
    _OPTIMIZE_ERROR_AGGREGATE_WINDOW = 300.0   # 同签名 5 分钟内只汇总上报一次
    _OPTIMIZE_ERROR_AGGREGATE_THRESHOLD = 20  # 或累计达 20 次也汇总一次

    def _report_optimize_error(self, exc: Exception) -> None:
        """聚合上报异步优化任务的同根因异常，避免日志风暴。

        - 同一错误签名(type:msg)首次出现：记录 ERROR + 完整 traceback。
        - 后续出现：累加计数；达到时间窗口或次数阈值时，汇总上报一次 WARNING。
        """
        if not hasattr(self, "_optimize_error_counts"):
            self._optimize_error_counts = {}
        _now = time.time()
        _sig = f"{type(exc).__name__}:{exc}"
        # 用异常对象自身回溯，无论是否在 except 块内都能拿到完整 traceback
        _tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        _rec = self._optimize_error_counts.get(_sig)
        if _rec is None:
            self._optimize_error_counts[_sig] = {
                "count": 1, "first_ts": _now, "last_ts": _now,
                "last_logged": _now, "first_tb": _tb,
            }
            self._log(LogLevel.ERROR,
                      f"异步优化任务异常(首报): {_sig}\n{_tb}")
            return
        _rec["count"] += 1
        _rec["last_ts"] = _now
        _elapsed = _now - _rec["last_logged"]
        if (_elapsed >= self._OPTIMIZE_ERROR_AGGREGATE_WINDOW
                or _rec["count"] % self._OPTIMIZE_ERROR_AGGREGATE_THRESHOLD == 0):
            _window = max(1.0, _now - _rec["first_ts"])
            self._log(LogLevel.WARNING,
                      f"异步优化任务异常(聚合): {_sig} "
                      f"近{_window:.0f}s内累计{_rec['count']}次，"
                      f"首次traceback见 "
                      f"{time.strftime('%H:%M:%S', time.localtime(_rec['first_ts']))}")
            _rec["last_logged"] = _now
    def _consolidate_knowledge(self):
        """
        知识巩固：对反复激活、高度信任的L2节点提升重要性。
        让经过实践检验的知识在检索中更容易被命中，体现"越用越强"的生命态。
        """
        l2_nodes = self._kal.query_nodes(evol_level=PulseNode.EVOL_L2, limit=200)
        if not l2_nodes:
            return

        consolidated = 0
        for node in l2_nodes:
            if self._stop_requested:  # ★L10补全：停止请求检查点，中断巩固循环
                break
            if (node.activation_count >= 5 and
                getattr(node, 'trust_score', 50.0) >= 70.0 and
                node.importance not in (PulseNode.IMPORTANCE_A, PulseNode.IMPORTANCE_S) and
                node.abstraction >= 0.4):

                old_imp = node.importance
                node.importance = PulseNode.IMPORTANCE_A
                node.abstraction = min(1.0, node.abstraction + 0.05)
                if hasattr(node, "_update_checksum"):
                    node._update_checksum()
                else:
                    self._log(
                        LogLevel.DEBUG,
                        f"[493.265] 节点缺少 _update_checksum，checksum 未刷新: "
                        f"{getattr(node, 'node_id', '?')} ({type(node).__name__})")
                consolidated += 1
                self._log(LogLevel.DEBUG,
                         f"知识巩固: {preview_text(node.value, 40)} 重要性 {old_imp}→A "
                         f"(激活{node.activation_count}次, 信任{node.trust_score:.0f})")

        if consolidated > 0:
            self._consolidation_count += consolidated
            self._log(LogLevel.INFO, f"知识巩固完成: {consolidated}条L2节点重要性提升")
    def _semantic_association_scan(self):
        """
        语义关联扫描：扫描所有L2节点，寻找关键词重叠度在60%-80%的跨路径节点对。
        发现关联后建立节点间的关键词关联，并记录演化发现。
        """
        if self.node_pool is None:
            return

        l2_nodes = self._kal.query_nodes(evol_level=PulseNode.EVOL_L2, limit=200)
        if len(l2_nodes) < 2:
            return

        associations_found = 0
        MAX_ASSOCIATIONS_PER_SCAN = self._max_associations_per_scan  # ★D4：单次扫描上限走配置
        seen_pairs = set()
        logged_domain_pairs = set()  # 领域对去重

        for i in range(len(l2_nodes)):
            if self._stop_requested:  # ★L10补全：停止请求检查点，中断语义关联扫描
                break
            node_a = l2_nodes[i]
            path_a = getattr(node_a, 'space_path', '/')
            kw_a = {kw.lower() for kw in (node_a.keywords or []) if isinstance(kw, str) and len(kw) >= 2}

            for j in range(i + 1, len(l2_nodes)):
                if self._stop_requested:  # ★L10补全：停止请求检查点，中断内层扫描
                    break
                node_b = l2_nodes[j]
                path_b = getattr(node_b, 'space_path', '/')

                # 跳过同路径的节点对
                parent_a = path_a.rstrip('/').rsplit('/', 1)[0] if '/' in path_a else '/'
                parent_b = path_b.rstrip('/').rsplit('/', 1)[0] if '/' in path_b else '/'
                if parent_a == parent_b:
                    continue
                if associations_found >= MAX_ASSOCIATIONS_PER_SCAN:
                    break

                # 避免重复处理
                pair_key = f"{min(node_a.node_id, node_b.node_id)}_{max(node_a.node_id, node_b.node_id)}"
                if pair_key in seen_pairs:
                    continue
                seen_pairs.add(pair_key)

                kw_b = {kw.lower() for kw in (node_b.keywords or []) if isinstance(kw, str) and len(kw) >= 2}

                if not kw_a or not kw_b:
                    continue

                # 计算重叠率
                min_size = min(len(kw_a), len(kw_b))
                overlap = len(kw_a & kw_b)
                if min_size == 0:
                    continue
                overlap_ratio = overlap / min_size

                # 60%-80%重叠：有关联但不完全重复，建立跨领域连接
                if 0.6 <= overlap_ratio <= 0.8:
                    common_kw = kw_a & kw_b

                    # 将交集关键词追加到两个节点的关键词列表中（去重，最多1个，且检查领域相关性）
                    new_kw_a = [kw for kw in common_kw if kw not in [k.lower() for k in (node_a.keywords or [])]]
                    new_kw_b = [kw for kw in common_kw if kw not in [k.lower() for k in (node_b.keywords or [])]]

                    if hasattr(node_a, 'keywords') and new_kw_a:
                        # 只追加1个关键词，且检查与节点A路径的领域相关性
                        _best_kw_a = next(iter(new_kw_a))
                        _path_a_parts = path_a.lower().strip('/').split('/')
                        _kw_in_path_a = any(_best_kw_a.lower() in _p or _p in _best_kw_a.lower()
                                           for _p in _path_a_parts if len(_p) >= 2)
                        if _kw_in_path_a or len(_path_a_parts) <= 1:
                            node_a.keywords.append(_best_kw_a)
                    if hasattr(node_b, 'keywords') and new_kw_b:
                        # 只追加1个关键词，且检查与节点B路径的领域相关性
                        _best_kw_b = next(iter(new_kw_b))
                        _path_b_parts = path_b.lower().strip('/').split('/')
                        _kw_in_path_b = any(_best_kw_b.lower() in _p or _p in _best_kw_b.lower()
                                           for _p in _path_b_parts if len(_p) >= 2)
                        if _kw_in_path_b or len(_path_b_parts) <= 1:
                            node_b.keywords.append(_best_kw_b)
                    # ★v25.0修复：不仅补关键词，还要落库结构化关系，供内在世界扩展检索遍历
                    if hasattr(node_a, 'add_semantic_relation'):
                        node_a.add_semantic_relation(
                            node_b.node_id, "semantic_similarity",
                            round(overlap_ratio, 3), "liver_scan")
                    if hasattr(node_b, 'add_semantic_relation'):
                        node_b.add_semantic_relation(
                            node_a.node_id, "semantic_similarity",
                            round(overlap_ratio, 3), "liver_scan")
                    # 记录发现有价值的关联
                    # ★3.2（2026-09-08 第八批）：路径末尾带斜杠（如"/综合/"）时
                    #   split('/')[-1] 返回空串，日志出现 ''与'综合' —— rstrip 后取名，空则"根"
                    path_name_a = parent_a.rstrip('/').split('/')[-1] or '根'
                    path_name_b = parent_b.rstrip('/').split('/')[-1] or '根'

                    # 领域对去重
                    domain_pair = tuple(sorted([path_name_a, path_name_b]))
                    if domain_pair in logged_domain_pairs:
                        continue
                    logged_domain_pairs.add(domain_pair)

                    associations_found += 1
                    if associations_found >= MAX_ASSOCIATIONS_PER_SCAN:
                        break
                    common_str = '、'.join(list(common_kw)[:3])

                    # ★日志降噪：每次扫描只打印前5条详细关联，其余只在汇总中显示
                    if associations_found <= 5:
                        self._log(LogLevel.DEBUG,
                                 f"语义关联发现: '{path_name_a}'与'{path_name_b}'在"
                                 f"「{common_str}」上存在深层联系 (重叠率={overlap_ratio:.0%})")

        if associations_found > 0:
            self._log(LogLevel.INFO, f"语义关联扫描完成: 发现{associations_found}对跨领域关联" +
                     (f"（前5条已打印详情，其余{associations_found - 5}条省略）" if associations_found > 5 else ""))
    def _reverse_activate_related_nodes(self, wisdom_node: PulseNode):
        """
        逆向激活：一个新的L3智慧节点形成后，主动向下寻找
        能与之共鸣的L2节点，加速它们的演化。
        
        就像人类在领悟一个核心概念后，回头看之前的碎片，
        发现很多都突然有了意义——这个过程加速了认知整合。
        
        冷却保护：同一L2节点在30分钟内只被逆向激活一次，
        防止信任分数因反复激活而膨胀。
        """
        if self.node_pool is None:
            return

        # 提取L3节点的核心关键词
        wisdom_kw = set()
        if hasattr(wisdom_node, 'keywords') and wisdom_node.keywords:
            for kw in wisdom_node.keywords:
                if isinstance(kw, str) and len(kw) >= 2:
                    wisdom_kw.add(kw.lower())

        if not wisdom_kw:
            return

        # 初始化逆向激活冷却字典
        if not hasattr(self, '_reverse_activate_cooldown'):
            self._reverse_activate_cooldown: dict[str, float] = {}
        _cooldown_dict = self._reverse_activate_cooldown  # 字典，别改名字
        _now = time.time()
        # 从config加载冷却时间（秒）
        _cooldown_seconds = 1800
        try:
            import config
            _liver_cfg = getattr(config, 'LIVER_CONFIG', {})
            _cooldown_seconds = _liver_cfg.get("reverse_activate_cooldown", 1800)
        except Exception as _e:
            self._log(LogLevel.DEBUG, f"逆向激活冷却配置加载失败，用默认1800s: {_e}")
        _COOLDOWN_SECONDS = _cooldown_seconds

        # 扫描所有L2节点
        l2_nodes = self._kal.query_nodes(evol_level=PulseNode.EVOL_L2, limit=200)
        activated_count = 0
        skipped_by_cooldown = 0

        for node in l2_nodes:
            # 冷却检查：同一L2节点30分钟内不重复激活
            _node_id = node.node_id
            _last_activated = _cooldown_dict.get(_node_id, 0)
            if _now - _last_activated < _COOLDOWN_SECONDS:
                skipped_by_cooldown += 1
                continue

            node_kw = set()
            if hasattr(node, 'keywords') and node.keywords:
                for kw in node.keywords:
                    if isinstance(kw, str) and len(kw) >= 2:
                        node_kw.add(kw.lower())

            if not node_kw:
                continue

            # 计算重叠率
            overlap = len(wisdom_kw & node_kw)
            min_size = min(len(wisdom_kw), len(node_kw))
            if min_size == 0:
                continue
            overlap_ratio = overlap / min_size

            # 重叠率≥50%：这个L2与智慧节点高度共鸣
            if overlap_ratio >= 0.5:
                # 记录冷却时间
                _cooldown_dict[_node_id] = _now

                # 提升激活计数——让它更容易被检索
                node.activation_count = getattr(node, 'activation_count', 0) + 2
                # 提升抽象度——加速它向L3演化
                node.abstraction = min(1.0, getattr(node, 'abstraction', 0.5) + 0.05)
                # 追加L3的关键词到L2（去重，最多1个，且必须与目标节点路径领域相关）
                new_kw = [kw for kw in wisdom_kw
                         if kw not in [k.lower() for k in (node.keywords or [])]]
                if hasattr(node, 'keywords') and new_kw:
                    # 新增：检查候选关键词是否与目标节点路径有领域相关性
                    _node_path = getattr(node, 'space_path', '/')
                    _candidate_kw = next(iter(new_kw))
                    # 跳过与节点路径完全无关的污染关键词（如"曈曈"不应扩散到/技术路径）
                    _path_parts = _node_path.lower().strip('/').split('/')
                    _kw_in_path = any(_candidate_kw.lower() in _part or _part in _candidate_kw.lower()
                                     for _part in _path_parts if len(_part) >= 2)
                    if _kw_in_path or len(_path_parts) <= 1:
                        node.keywords.append(_candidate_kw)
                    # 如果关键词与路径无关，跳过追加（阻断污染扩散）

                activated_count += 1

        # 定期清理过期的冷却记录（超过1小时未激活的条目）
        _expired = [_nid for _nid, _ts in _cooldown_dict.items() if _now - _ts > 3600]
        for _nid in _expired:
            del _cooldown_dict[_nid]

        if activated_count > 0:
            _skip_info = f" (跳过{skipped_by_cooldown}个冷却中节点)" if skipped_by_cooldown > 0 else ""
            self._log(LogLevel.INFO,
                     f"逆向激活: 新智慧「{preview_text(wisdom_node.value, 30)}」"
                     f"加速了{activated_count}个L2节点的演化{_skip_info} "
                     f"(核心概念: {', '.join(list(wisdom_kw)[:3])})")
    def _get_l1_threshold(self) -> int:
        try:
            import config
            return config.LIVER_CONFIG.get("l1_to_l2_threshold", 20)
        except Exception as e:
            silent_exc(e, where="organs.body.PulseLiver::_get_l1_threshold L949", level="debug")
            return 20

    def _get_l2_threshold(self) -> int:
        try:
            import config
            return config.LIVER_CONFIG.get("l2_to_l3_threshold", 8)
        except Exception as e:
            silent_exc(e, where="organs.body.PulseLiver::_get_l2_threshold L956", level="debug")
            return 20

    def _get_fuse_cooldown(self) -> float:
        try:
            import config
            return config.LIVER_CONFIG.get("fuse_cooldown", 300.0)
        except Exception as e:
            silent_exc(e, where="organs.body.PulseLiver::_get_fuse_cooldown L963", level="debug")
            return 300.0
    def _get_adaptive_fuse_cooldown(self) -> float:
        try:
            import config
            return config.LIVER_CONFIG.get("adaptive_fuse_cooldown", 600.0)
        except Exception as e:
            silent_exc(e, where="organs.body.PulseLiver::_get_adaptive_fuse_cooldown L969", level="debug")
            return 600.0
    def _get_total_threshold(self) -> int:
        try:
            import config
            return config.LIVER_CONFIG.get("total_compress_threshold", 50)
        except Exception as e:
            silent_exc(e, where="organs.body.PulseLiver::_get_total_threshold L975", level="debug")
            return 50
    def _compress_l1_to_l2(self):
        # ★493.226A：每轮折叠日志预算重置（最多 3 条）
        self._m226_fold_logged = 0
        self._m226_l2_count = 0
        # ★主线第17批 T3/P2-63：旁路事件计数起点（仅计时，不参与逻辑）
        _tap_t0 = time.perf_counter()
        l1_nodes = self._kal.query_nodes(evol_level=PulseNode.EVOL_L1, limit=10000)
        # ★493.209B：先统计上轮压缩删除的 id 有多少仍回到 L1（量化复活）
        self._m209_report_resurrection()
        if not l1_nodes:
            return
        # 且距离上次成功压缩不到3个冷却周期，跳过本次检查
        total_l1 = len(l1_nodes)
        total_threshold = self._get_total_threshold()
        if total_l1 < total_threshold:
            _gap = total_threshold - total_l1
            _time_since_last = time.time() - self._last_optimize_time
            if _gap <= 3 and _time_since_last < self._compress_cooldown * 3:
                return
        # 但L1占比超过70%时无视冷却，紧急压缩（与肾脏L1占比保护阈值对齐，消除真空地带）
        now = time.time()
        if now - self._last_optimize_time < self._compress_cooldown:
            # 紧急通道：L1占比超过70%时，即使冷却未到也执行压缩
            _stats = self._kal.get_stats()
            _evol_dist = _stats.get("evol_distribution", {})
            _l1 = _evol_dist.get("L1", 0)
            _l2 = _evol_dist.get("L2", 0)
            _l3 = _evol_dist.get("L3", 0)
            _total = _l1 + _l2 + _l3
            if _total > 10 and _l1 > 0 and (_l1 / _total) > 0.7:
                self._log(LogLevel.INFO, f"L1占比={_l1/_total:.1%}超过70%，触发紧急压缩（跳过冷却）")
            else:
                return

        # 总量触发：L1总数超过阈值时执行跨路径压缩
        total_l1 = len(l1_nodes)
        total_threshold = self._get_total_threshold()
        if total_l1 >= total_threshold:
            # 新增：过滤掉路径包含域名残词的L1节点，阻断污染进入压缩
            # 【修复】也跳过代码自学习路径的L1节点，让它们走独立压缩
            _clean_l1 = [n for n in l1_nodes
                         if not self._is_path_noise(getattr(n, 'space_path', ''))
                         and not getattr(n, 'space_path', '').startswith('/自我理解/代码')]
            # ★493.210A：核心设计文档不进压缩（原文完整保留，避免 40:1 摘要丢条款）
            _clean_l1, _core_doc_l1 = self._m210_split_core_docs(_clean_l1)
            if _core_doc_l1:
                _prev_core_skip = getattr(self, "_last_core_doc_skip", -1)
                if len(_core_doc_l1) != _prev_core_skip:
                    self._last_core_doc_skip = len(_core_doc_l1)
                    self._log(LogLevel.INFO,
                              f"[493.210A] 核心文档不压缩: {len(_core_doc_l1)}条")
            _code_learning_l1 = [n for n in l1_nodes
                                if getattr(n, 'space_path', '').startswith('/自我理解/代码')]
            if _code_learning_l1:
                # ★369刀1（E9 F6 族）：补「条数变化才打」判据，与紧邻的 1078/1206 两处同款
                #   （那两处本就有值变化判据，本行是全族唯一漏网的）。
                #   实证：同一条数（如 494 条）在 16.5h 内重复打印 115 次。
                _prev_code_skip = getattr(self, '_last_code_learning_l1_skip', -1)
                if len(_code_learning_l1) != _prev_code_skip:
                    self._last_code_learning_l1_skip = len(_code_learning_l1)
                    self._log(LogLevel.DEBUG,
                             f"总量压缩跳过: {len(_code_learning_l1)}条代码自学习L1节点保留独立路径")
            # 【v16.0修复】合并重复跳过日志为摘要，防止刷屏
            # ★493.211D：扣掉核心文档剔除数，路径残词口径只统计真残词
            _skipped_count, _skipped_path_noise = self._m211_skip_counts(
                l1_nodes, _clean_l1, _code_learning_l1, _core_doc_l1)
            if _skipped_count > 0:
                _prev_skip = getattr(self, '_last_path_noise_skip_count', -1)
                if _skipped_count != _prev_skip:
                    self._log(LogLevel.INFO,
                             f"总量压缩前过滤: 跳过{_skipped_count}条路径残词L1节点")
                    self._last_path_noise_skip_count = _skipped_count

            if _skipped_path_noise > 0:
                # ★v17.0修复：每10次心跳最多输出一次，避免日志刷屏
                if not hasattr(self, '_path_noise_log_counter'):
                    self._path_noise_log_counter = 0
                self._path_noise_log_counter += 1
                if self._path_noise_log_counter % 10 == 0:
                    self._log(LogLevel.INFO,
                             f"总量压缩前过滤: 跳过{_skipped_path_noise}条路径残词L1节点 "
                             f"(近10次心跳平均，已过滤{self._path_noise_log_counter}次)")

            # ★v18.0修复：代码学习L1独立压缩通道，避免L1占比72%死锁
            # 这些L1之前被跳过（保护独立路径），但积累过多会导致L1占比持续>70%
            # 现在按器官分组独立压缩，既保留路径又解决累积问题
            # ★v19.0修复：代码学习节点按路径最后一段分组，避免深度2节点全挤在一个组里一次性压缩
            if len(_code_learning_l1) >= 8:
                # 按路径最后一段分组（器官名/模块名），而不是父目录
                # 这样深度2的节点（/自我理解/代码/PulseHeart）按 PulseHeart 分组，不会全挤在一个组
                _code_groups = {}
                for _node in _code_learning_l1:
                    _path = getattr(_node, 'space_path', '')
                    if not _path:
                        continue
                    _parts = _path.rstrip('/').split('/')
                    # ★相关任务：代码学习通道组键回写为全路径，避免 L2 落库成相对路径
                    #   （修复 runB 去重命中自己建的 L2 触发"自产自删"）
                    # ★相关任务：平路径（深度<4）从节点 value 前缀提取类名分组，失败回落路径末段；
                    #   深路径维持后两段，使上千节点拆成多组，单组不超阈值。
                    if len(_parts) >= 4:
                        _group_key = self._m226_fold_segments(
                            '/自我理解/代码/' + '/'.join(_parts[-2:]))
                    else:
                        _val = getattr(_node, 'value', '') or ''
                        _cls = ''
                        _m = re.search(r'\[自我理解[·•.]([^·•.\]]{1,40})', _val)
                        if _m:
                            _cls = _m.group(1).split('.')[0].strip()
                        if not _cls:
                            _m2 = re.search(r'\[器官职责说明书[·•.]自动生成\]\s*([^\s，。]{1,40})', _val)
                            if _m2:
                                _cls = 'DOC:' + _m2.group(1).strip()
                        _group_key = self._m226_fold_segments(
                            '/自我理解/代码/' + (_cls or _parts[-1]))
                    _code_groups.setdefault(_group_key, []).append(_node)

                _code_compressed = 0
                for _prefix, _nodes in _code_groups.items():
                    if self._stop_requested:  # ★L10补全：停止请求检查点
                        break
                    if len(_nodes) >= self._get_l1_threshold():
                        if self._compress_group(_prefix, _nodes):
                            _code_compressed += 1
                if _code_compressed > 0:
                    self._l1_to_l2_count += _code_compressed
                    self._last_optimize_time = time.time()
                    self._log(LogLevel.INFO,
                             f"代码学习L1独立压缩: {_code_compressed}组 → L2 "
                             f"(共{len(_code_learning_l1)}个代码学习L1, {len(_code_groups)}个分组)")

            # 使用过滤后的节点继续后续流程（总量压缩）
            l1_nodes = _clean_l1
            total_l1 = len(l1_nodes)

            # 过滤后仍满足阈值才执行总量压缩
            if total_l1 >= total_threshold:
                # 打印诊断信息：前20个节点的路径分布
                sample_paths = set()
                for n in l1_nodes[:20]:
                    if hasattr(n, 'space_path'):
                        sample_paths.add(n.space_path)
                self._log(LogLevel.INFO,
                         f"开始跨路径压缩: {total_l1}条 L1→L2 (总量触发), "
                         f"样本路径: {', '.join(list(sample_paths)[:5])}")

                # 按L1节点的实际路径分布选择L2归属路径
                # 统计各一级路径下的L1数量，选占比最高的
                _path_counts = {}
                for _n in l1_nodes:
                    if self._stop_requested:  # ★L10补全：停止请求检查点
                        break
                    _p = getattr(_n, 'space_path', '/未分类')
                    # ★P1-5修复：跳过包含冒号碎片词的污染路径，防止压缩扩散污染
                    if ":" in _p or "：" in _p:
                        continue
                    # 也跳过包含"节点A""节点B"等内部标记的路径
                    _p_parts = _p.rstrip('/').split('/')
                    _has_fragment = False
                    for _pp in _p_parts:
                        if is_path_fragment_word(_pp):
                            _has_fragment = True
                            break
                    if _has_fragment:
                        continue
                    _root = _p.strip('/').split('/')[0] if _p and _p != '/' else '未分类'
                    _path_counts[_root] = _path_counts.get(_root, 0) + 1
                _dominant_root = max(_path_counts, key=_path_counts.get) if _path_counts else '综合'
                # ★493.223A：根就是"综合"时不再双写 /综合/综合
                _compress_path = self._m223_compress_path(_dominant_root)
                if self.knowledge_tree:
                    self.knowledge_tree.register_path(_compress_path)
                if self._compress_group(_compress_path, l1_nodes):
                    self._l1_to_l2_count += 1
                    self._last_optimize_time = time.time()
                    # 降低已压缩L1节点的重要性，避免重复选中
                    for node in l1_nodes:
                        node.importance = PulseNode.IMPORTANCE_C
                        node.abstraction = max(0.0, node.abstraction - 0.1)
                        if hasattr(node, "_update_checksum"):
                            node._update_checksum()
                        else:
                            self._log(
                                LogLevel.DEBUG,
                                f"[493.265] 节点缺少 _update_checksum，checksum 未刷新: "
                                f"{getattr(node, 'node_id', '?')} ({type(node).__name__})")
                    self._log(LogLevel.INFO,
                             f"跨路径压缩完成: {total_l1}条 L1→L2 (总量触发)")
                    # ★主线第17批 T3/P2-63：旁路事件（只发布，不改变任何现有逻辑）
                    tap_publish(
                        "liver.memory.write",
                        payload={
                            "layer": "L2",
                            "node_count": total_l1,
                            "duration_ms": round((time.perf_counter() - _tap_t0) * 1000, 2),
                        },
                        source="PulseLiver",
                        switch_attr="ENABLE_LIVER_EVENT_TAP",
                    )
                    return
                else:
                    # 跨路径压缩失败，重置冷却时间，降级为分组压缩
                    self._log(LogLevel.WARNING,
                             f"跨路径压缩失败({total_l1}条L1), 降级为分组压缩")
                    self._last_optimize_time = 0.0
            else:
                _prev_total = getattr(self, '_last_below_threshold_count', -1)
                if total_l1 != _prev_total:
                    self._log(LogLevel.INFO,
                             f"总量压缩跳过(过滤后不足阈值): {total_l1}条 < {total_threshold}")
                    self._last_below_threshold_count = total_l1

        groups = self._group_by_path_prefix(l1_nodes)
        compressed_count = 0
        for prefix, nodes in groups.items():
            if self._stop_requested:  # ★L10补全：停止请求检查点，中断压缩循环
                break
            if len(nodes) >= self._get_l1_threshold():
                if self._compress_group(prefix, nodes):
                    compressed_count += 1

        if compressed_count > 0:
            self._l1_to_l2_count += compressed_count
            self._last_optimize_time = time.time()
            self._log(LogLevel.INFO,
                     f"压缩内化完成: {compressed_count} 组 L1→L2, "
                     f"总计 L1→L2: {self._l1_to_l2_count}")
            # ★主线第17批 T3/P2-63：旁路事件（只发布，不改变任何现有逻辑）
            tap_publish(
                "liver.memory.write",
                payload={
                    "layer": "L2",
                    "node_count": compressed_count,
                    "duration_ms": round((time.perf_counter() - _tap_t0) * 1000, 2),
                },
                source="PulseLiver",
                switch_attr="ENABLE_LIVER_EVENT_TAP",
            )


    def _group_by_path_prefix(self, nodes: list[PulseNode]) -> dict[str, list[PulseNode]]:
        groups: dict[str, list[PulseNode]] = {}
        for node in nodes:
            path = node.space_path
            if not path:
                continue
            parts = path.rstrip("/").split("/")
            parent = "/".join(parts[:-1]) if len(parts) > 1 else "/"
            groups.setdefault(parent, []).append(node)
        return groups

    # ------------------------------------------------------------------
    # ★PHASE17-阶段二子任务5.7：_compress_group 拆分出的子方法
    #   纯计算/无副作用，从 307 行超长方法中抽出，行为严格等价。
    # ------------------------------------------------------------------
    def _collect_group_features(self, nodes: list[PulseNode]) -> dict[str, Any]:
        """收集压缩组特征：关键词/值/抽象度/质量节点。（从 _compress_group 抽出）"""
        all_keywords = []
        all_values = []
        total_abstraction = 0.0
        _quality_nodes = []  # ★v17.0性能优化：收集通过质量筛选的节点
        for node in nodes:
            # L1质量预筛选：内容太短且关键词太少的碎片不参与关键词提取
            value_str = node.value if isinstance(node.value, str) else str(node.value)
            kw_count = len(node.keywords) if node.keywords else 0
            is_quality = True
            if len(value_str) < 30 and kw_count < 2:
                is_quality = False  # 内容空洞，标记但不丢弃
            if is_quality:
                _quality_nodes.append(node)  # ★v17.0性能优化：收集质量节点
                # ===== 新增: 路径残词过滤 =====
                node_path = node.space_path if hasattr(node, 'space_path') else ""
                if self._is_path_noise(node_path):
                    continue
                # ===== 新增: 活性加权——经常被激活的知识权重更高 =====
                if hasattr(node, 'activation_count') and node.activation_count > 0:
                    weighted_kw = list(node.keywords)
                    if node.activation_count >= 3:
                        all_keywords.extend(weighted_kw * 2)
                    else:
                        all_keywords.extend(weighted_kw)
                # ===== 新增: 重要性加权——高重要性节点（模型回复等）优先压缩 =====
                if hasattr(node, 'importance') and node.importance in ("A", "S"):
                    weighted_kw = list(node.keywords)
                    all_keywords.extend(weighted_kw)  # 额外复制一份，提升在统计中的权重
                all_keywords.extend(node.keywords)
            all_values.append(node.value)
            total_abstraction += node.abstraction
        return {
            "all_keywords": all_keywords,
            "all_values": all_values,
            "total_abstraction": total_abstraction,
            "quality_nodes": _quality_nodes,
        }

    def _liver_extract_keywords(self, all_values: list, kw_text: str, top_n: int = 6) -> list:
        """
        ★主线第4批 任务4(P2-42)：本地关键词提取（无外部依赖）。
        对组内 L1 取值做 2~4 字中文 n-gram 词频统计，并合并组已有 top 关键词（加权），
        返回前 top_n 个关键词，供句子重要性评分使用。
        """
        _stop = {"的了在是和与及或我对你他她它这那有个也都很再上中下内外前后续把被这些那些"}
        _counter = {}
        for v in all_values[:15]:
            if not v:
                continue
            cv = str(v)
            for m in re.finditer(r'[\u4e00-\u9fff]{2,4}', cv):
                tok = m.group()
                if tok in _stop:
                    continue
                _counter[tok] = _counter.get(tok, 0) + 1
        # 合并组已有关键词（来自 _collect_group_features 的 kw_text），加权优先
        for s in re.findall(r'[\u4e00-\u9fff]{2,4}', kw_text or ''):
            if s not in _stop:
                _counter[s] = _counter.get(s, 0) + 5
        _ranked = sorted(_counter.items(), key=lambda x: -x[1])
        return [w for w, _ in _ranked[:top_n]]

    def _liver_rank_sentences(self, sentences: list, keywords: list, top_k: int = 3) -> list:
        """
        ★主线第4批 任务4(P2-42)：句子重要性评分。
        综合：关键词命中数（权重最高）、长度适中度、位置靠前度，返回前 top_k 句（按原序）。
        """
        if not sentences:
            return []
        _kwset = set(keywords)
        _scored = []
        for i, s in enumerate(sentences):
            if len(s) < 6:
                continue
            _hits = sum(1 for k in _kwset if k and k in s)
            L = len(s)
            if 10 <= L <= 80:
                _len_score = 1.0
            elif L < 10:
                _len_score = L / 10.0
            else:
                _len_score = max(0.2, 1.0 - (L - 80) / 200.0)
            _pos_score = 1.0 / (1.0 + i * 0.15)
            _scored.append((_hits * 2.0 + _len_score + _pos_score, i, s))
        _scored.sort(key=lambda x: (-x[0], x[1]))
        _picked = [(i, s) for _, i, s in _scored[:top_k]]
        _picked.sort(key=lambda x: x[0])
        return [s for _, s in _picked]

    def _build_l2_summary(self, all_values: list, nodes: list[PulseNode],
                          path_name: str, kw_text: str) -> str:
        """L2 摘要生成。★主线第4批 任务4(P2-42)：升级为语义摘要（关键词提取+句子重要性评分），
        失败时回退到原有截断逻辑（向后兼容）。"""
        import config
        from nucleus.knowledge_noise_filter import clean_content_text

        def _truncate_fallback():
            # 原有截断逻辑（向后兼容回退）
            _bs = ""
            for v in all_values[:10]:
                cv = clean_content_text(str(v)) if v else ""
                if any(mk in str(cv)[:30] for mk in ["相关知识汇总", "核心智慧结晶", "复盘认知"]):
                    continue
                if cv and len(cv) > 30:
                    _bs = _clip_at_sentence(cv, 150)
                    break
            if _bs:
                # ★493.229A：回退路径同样剥模板
                return strip_template_compat(_bs)[0]
            _fb = ""
            for v in all_values[:5]:
                _f = str(v)[:120] if v else ""
                if len(_f) > len(_fb):
                    _fb = _f
            return strip_template_compat(
                f"{_fb}..." if _fb
                else f"[{path_name}] 知识归纳（关键词: {kw_text}）")[0]

        if not getattr(config, "ENABLE_LIVER_SEMANTIC_SUMMARY", True):
            return _truncate_fallback()

        try:
            # 1) 清洗 + 抽句
            _sentences = []
            for v in all_values[:10]:
                cv = clean_content_text(str(v)) if v else ""
                if not cv:
                    continue
                if any(mk in cv[:30] for mk in ["相关知识汇总", "核心智慧结晶", "复盘认知"]):
                    continue
                for seg in re.split(r'[。！？!?;\n]', cv):
                    seg = seg.strip()
                    if len(seg) >= 6:
                        _sentences.append(seg)
            if not _sentences:
                return _truncate_fallback()

            # 2) 本地关键词提取
            _kws = self._liver_extract_keywords(all_values, kw_text, top_n=6)
            # 3) 句子重要性评分
            _top = self._liver_rank_sentences(_sentences, _kws, top_k=3)
            if not _top:
                return _truncate_fallback()

            _summary = "；".join(_top)
            if len(_summary) > 240:
                _summary = _clip_at_sentence(_summary, 240)
            # ★493.223C：L2 摘要不再追加「由N条」
            _result = _summary
            # 4) 压缩质量日志
            self._log(LogLevel.INFO,
                      f"L2语义摘要: 路径={path_name} 候选句={len(_sentences)} "
                      f"选用={len(_top)} 关键词={_kws[:4]}")
            return _result
        except Exception as e:
            self._log_ignored_exception(e)
            return _truncate_fallback()

    def _try_merge_duplicate_l2(self, prefix: str, nodes: list[PulseNode],
                               top_keywords: list, all_values: list,
                               path_name: str) -> bool:
        """与已有 L2 节点去重合并。返回 True=已处理（完全重复跳过 or 合并），调用方应 return True。（子任务5.7 从 _compress_group 抽出）"""
        from nucleus.knowledge_noise_filter import clean_content_text
        # ===== 新增: 去重合并——检查同路径是否已有高度相似的L2节点 =====
        merged = False
        if self.node_pool:
            existing_l2 = self._kal.query_nodes(
                evol_level=PulseNode.EVOL_L2,
                space_path_prefix=prefix,
                limit=10
            )
            for existing in existing_l2:
                existing_kw = {kw.lower() for kw in existing.keywords} if hasattr(existing, 'keywords') and existing.keywords else set()
                new_kw = {kw.lower() for kw in top_keywords}
                if existing_kw and new_kw:
                    # 计算关键词重叠率
                    min_size = min(len(existing_kw), len(new_kw))
                    overlap_count = len(existing_kw & new_kw)
                    overlap_ratio = overlap_count / min_size if min_size > 0 else 0

                    # 但如果重叠率达到100%，说明内容完全重复，跳过不合并
                    if overlap_ratio >= 1.0:
                        # ★相关任务：完全重复跳过仅表示无需新建 L2，不代表已有 L2 真正覆盖源节点内容。
                        #   因此【不建重复L2、也不删源L1】，直接返回 False 让主路径接管完整压缩。
                        # ★493.193：日志聚合 —— 原每条命中打 1 条 WARNING（实测 ~100 条/小时刷屏），
                        #   改为累计计数，每 50 次打 1 条 INFO 汇总（其余静默，不落日志）。
                        _dedup_cnt193 = getattr(self, "_m193_dedup_cnt", 0) + 1
                        self._m193_dedup_cnt = _dedup_cnt193
                        if _dedup_cnt193 % 50 == 1:
                            self._log(LogLevel.INFO,
                                    f"知识去重: 完全重复跳过累计 {_dedup_cnt193} 次"
                                    f"（每 50 次汇总 1 条，不删除源节点），最近路径='{path_name}'")
                        return False
                    elif overlap_ratio >= 0.7:
                        # 追加新关键词（去重，最多3个，避免污染）
                        new_unique_kw = [kw for kw in top_keywords if kw.lower() not in existing_kw]
                        if hasattr(existing, 'keywords') and new_unique_kw:
                            existing.keywords.extend(new_unique_kw[:3])

                        # 改进合并方式：提取新知识中的实质内容片段，而非元描述
                        _new_samples = []
                        for _v in all_values[:3]:
                            _cv = clean_content_text(str(_v)) if _v else ""
                            if _cv and len(_cv) > 15:
                                _new_samples.append(_cv[:60])

                        existing_value = str(existing.value) if existing.value else ""
                        if _new_samples and len(existing_value) < 300:
                            # 不超过300字时，取一条最有信息量的新片段加入（493.257；值到 300 冻结，账照走）
                            _best_new = max(_new_samples, key=len) if _new_samples else ""
                            if _best_new and _best_new[:30] not in existing_value[:200]:
                                existing.value = existing_value.rstrip() + "；" + _best_new

                        # 提升抽象度和信任分数（合并是知识深化的标志）
                        existing.abstraction = min(1.0, existing.abstraction + 0.03)
                        existing.trust_score = min(100.0, getattr(existing, 'trust_score', 50.0) + 3.0)
                        existing.ephemeral = False
                        # ★493.227B：L2 专属合并同样继承记账列（只增不减）
                        #   注：本方法无"新节点"对象，新记账值取本组源数 len(nodes)
                        try:
                            _sc_new227 = int(len(nodes))
                            _sc_old227 = int(getattr(existing, "source_count", 0) or 0)
                            if _sc_new227 > _sc_old227:
                                existing.source_count = _sc_new227
                                _n227 = int(getattr(self, "_m227b_logged", 0) or 0)
                                if _n227 < 5:
                                    self._m227b_logged = _n227 + 1
                                    self._log(LogLevel.DEBUG,
                                              f"[493.227B] L2合并继承 source_count: {_sc_old227}→{_sc_new227}")
                            # ★493.228C：先剥离旧正文模板、再条件式打 v2
                            _oldv228 = str(getattr(existing, "value", "") or "")
                            _newv228, _did228 = strip_template_compat(_oldv228)
                            if _did228:
                                existing.value = _newv228
                                if hasattr(existing, "_update_checksum"):
                                    existing._update_checksum()
                                _n228 = int(getattr(self, "_m228b_logged", 0) or 0)
                                if _n228 < 3:
                                    self._m228b_logged = _n228 + 1
                                    self._log(LogLevel.DEBUG,
                                              f"[493.228B] 旧L2正文去模板: {len(_oldv228)}→{len(_newv228)} "
                                              f"路径={prefix}")
                            if (not str(getattr(existing, "template_version", "") or "")
                                    and not has_template_compat(getattr(existing, "value", ""))):
                                existing.template_version = "v2"
                        except Exception as _e227b:
                            silent_exc(_e227b, where="PulseLiver._try_merge_duplicate_l2[227B]", level="debug")

                        self._log(LogLevel.INFO,
                                 f"知识合并(关联): '{path_name}' 新L2节点合并到已有节点 "
                                 f"(重叠率={overlap_ratio:.0%}, 节点ID={existing.node_id[:12]}...)")
                        merged = True
                        # 合并后也要发射压缩脉冲，标记为合并类型
                        if self.info_field and self.pulse_core:
                            merge_pulse = self.pulse_core.emit(
                                source_organ=self.organ_name,
                                event_type=KnowledgeEvent.COMPRESSED,
                                payload={
                                    "from_level": "L1", "to_level": "L2",
                                    "space_path": prefix, "node_count": len(nodes),
                                    "result_node_id": existing.node_id,
                                    "compression_type": "merge",
                                },
                                priority=4,
                                layer="L2"
                            )
                            self.info_field.publish(merge_pulse)
                        break

        if merged:
            # 合并完成，跳过创建新节点
            self._last_optimize_time = time.time()
            # 合并成功后降级源L1节点的重要性，并从节点池中移除
            _removed_count = 0
            _removed_ids_m = []
            for node in nodes:
                node.importance = PulseNode.IMPORTANCE_C
                node.abstraction = max(0.0, node.abstraction - 0.1)
                # 将被压缩的L1从节点池中移除，释放内存
                if self.node_pool and hasattr(self.node_pool, 'remove'):
                    try:
                        # ★493.210B：合并分支已保证 existing.ephemeral=False，直接穿透
                        self._kal.remove_node(node.node_id, purge_cold_index=True)
                        self._m209_note_deleted(node.node_id)
                        _removed_count += 1
                        _removed_ids_m.append(node.node_id)
                    except Exception as _e:
                        # ★PHASE14-P2-1：原 `except Exception: pass`。
                        #   此处失败意味着「该 L1 节点本应释放却仍留在节点池」，
                        #   是缓慢的内存泄漏入口，且毫无痕迹可查。
                        #   DEBUG 级记录并带上计数上下文，便于事后统计泄漏规模。
                        self._log(LogLevel.DEBUG,
                                  f"压缩后节点移除失败（该节点仍占用内存）: "
                                  f"{node.node_id} - {_e}")
            if _removed_ids_m and self.snapshot and hasattr(self.snapshot, "note_l1_compacted"):
                self.snapshot.note_l1_compacted(_removed_ids_m)
            if _removed_count > 0:
                self._log(LogLevel.DEBUG, f"清理被压缩L1: {_removed_count}条")
            if self.snapshot:
                now = time.time()
                if now - self._last_snapshot_save_time >= 60.0:
                    self.snapshot.save()
                    self._last_snapshot_save_time = now
            return True

        return False

    def _compress_group(self, prefix: str, nodes: list[PulseNode]) -> bool:
        """压缩一组 L1 节点为单个 L2 节点（编排入口，具体步骤见下方小方法）。"""
        # ★相关任务：单次压缩上限 40 条，超出切片逐块处理（每块一个 L2），
        #   杜绝单批吞噬全组导致"一次性删除上千 L1"。
        if len(nodes) > 40:
            return self._compress_group_in_chunks(prefix, nodes)
        try:
            group_ctx = self._build_compress_context(prefix, nodes)
            if self._try_merge_duplicate_l2(
                    prefix, nodes,
                    group_ctx["top_keywords"], group_ctx["all_values"],
                    group_ctx["path_name"]):
                return True

            l2_node = group_ctx["l2_node"]
            self._attach_evidence_chain(l2_node, nodes)
            self._apply_quality_and_immunity(l2_node, nodes, group_ctx["path_name"])
            self._apply_view_and_trust(l2_node, nodes)

            # ★v17.0性能优化：批量频率编码（只在节点数≥10时触发），命中即早退
            if self._try_batch_frequency_encode_and_persist(prefix, nodes, l2_node, group_ctx):
                return True

            self._apply_compress_overlap_penalty(l2_node, nodes, group_ctx)
            # 单节点编码（原有逻辑）
            if self.frequency_codec:
                self.frequency_codec.encode_node(l2_node)

            if self._skip_by_contradiction_precheck(prefix, nodes, l2_node):
                return True

            self._persist_l2_and_cleanup(prefix, nodes, l2_node)
            self._emit_compressed_event(prefix, nodes, l2_node)
            self._maybe_save_snapshot()
            return True

        except Exception as e:
            self._log(LogLevel.ERROR, f"压缩失败 ({prefix}): {e}",
                    error_code=ErrorCode.EXECUTION_FAILED)
            return False

    def _compress_group_in_chunks(self, prefix: str, nodes: list[PulseNode]) -> bool:
        """超出单批上限时按 40 条切片，逐块压缩，任一块成功即视为成功。"""
        _any_ok = False
        for _i in range(0, len(nodes), 40):
            if self._compress_group(prefix, nodes[_i:_i + 40]):
                _any_ok = True
        return _any_ok

    def _build_compress_context(self, prefix: str, nodes: list[PulseNode]) -> dict:
        """收集本组特征并构造待落库的 L2 节点骨架。"""
        feats = self._collect_group_features(nodes)
        all_keywords = feats["all_keywords"]
        all_values = feats["all_values"]
        total_abstraction = feats["total_abstraction"]
        _quality_nodes = feats["quality_nodes"]

        # 使用统一过滤器过滤噪音词，再用智能价值排序选top关键词
        top_keywords = get_top_valuable_keywords(all_keywords, 10)

        avg_abstraction = total_abstraction / len(nodes) if nodes else 0.0
        path_name = prefix.split("/")[-1] if prefix else "知识"
        kw_text = "、".join(top_keywords[:5])

        # 清洗样本内容中的噪音，提取最有信息量的一段作为L2摘要
        summary = self._build_l2_summary(all_values, nodes, path_name, kw_text)
        # ★493.230（R-229-2）：先剥模板，再按剥离后的正文判 v2（与合并路径同口径）
        _m229_summary, _m229_did = strip_template_compat(summary)
        _m229_v2 = self._m229_template_v2(_m229_summary)

        l2_node = PulseNode(
            value=_m229_summary,
            keywords=top_keywords,
            source_organ=self.organ_name,
            evol_level=PulseNode.EVOL_L2,
            importance=PulseNode.IMPORTANCE_A,
            abstraction=min(avg_abstraction + 0.2, 0.7),
            space_path=(prefix or "/未分类"),
        )
        # ★493.226B：L2 也带 source_count/template_version（正文不再写模板）
        try:
            l2_node.source_count = len(nodes)
            _m229_clean = bool(_m229_v2)
            l2_node.template_version = _m229_v2
            _n226c = int(getattr(self, "_m226_l2_count", 0) or 0) + 1
            self._m226_l2_count = _n226c
            _t229 = int(getattr(self, "_m229a_total", 0) or 0) + 1
            self._m229a_total = _t229
            if _m229_clean:
                self._m229a_v2 = int(getattr(self, "_m229a_v2", 0) or 0) + 1
            else:
                self._m229a_skip = int(getattr(self, "_m229a_skip", 0) or 0) + 1
            if _m229_did:
                self._m229a_stripped = int(getattr(self, "_m229a_stripped", 0) or 0) + 1
            if _t229 == 1:
                self._log(LogLevel.INFO,
                          f"[493.229A] 新建L2 v2 判定: total=1 "
                          f"v2={int(getattr(self, '_m229a_v2', 0) or 0)} "
                          f"skip={int(getattr(self, '_m229a_skip', 0) or 0)} "
                          f"stripped={int(getattr(self, '_m229a_stripped', 0) or 0)} 层=L2")
            elif int(getattr(self, "_m229a_logged", 0) or 0) < 10:
                self._m229a_logged = int(getattr(self, "_m229a_logged", 0) or 0) + 1
                self._log(LogLevel.DEBUG,
                          f"[493.229A] 新建L2 v2 判定: total={_t229} "
                          f"v2={int(getattr(self, '_m229a_v2', 0) or 0)} "
                          f"skip={int(getattr(self, '_m229a_skip', 0) or 0)} "
                          f"stripped={int(getattr(self, '_m229a_stripped', 0) or 0)} "
                          f"层=L2 路径={prefix}")
            if _n226c == 1:
                self._log(LogLevel.INFO,
                          f"[493.226B] 新L2 已去模板 source_count={len(nodes)}（本轮逐组统计见调试）")
        except Exception as _e226b:
            silent_exc(_e226b, where="PulseLiver._build_compress_context[226B]", level="debug")
        return {
            "all_keywords": all_keywords,
            "all_values": all_values,
            "quality_nodes": _quality_nodes,
            "top_keywords": top_keywords,
            "path_name": path_name,
            "l2_node": l2_node,
        }

    def _attach_evidence_chain(self, l2_node: PulseNode, nodes: list[PulseNode]) -> None:
        """记录本次压缩的成员 node_id，便于溯源与回滚。"""
        try:
            l2_node.evidence_chain = [{"node_id": getattr(n, 'node_id', None)} for n in nodes]
        except Exception as _e:
            self._log(LogLevel.DEBUG,
                      f"T-115a: 设置 evidence_chain 失败(已忽略): {type(_e).__name__}: {_e}")

    def _apply_quality_and_immunity(self, l2_node: PulseNode, nodes: list[PulseNode],
                                    path_name: str) -> None:
        """信息密度自检 + 知识免疫交叉验证，决定节点是否标记为临时。"""
        quality_score = self._assess_node_quality(l2_node, nodes)
        self._apply_self_immunity_check(l2_node)

        if quality_score < 0.3:
            # 质量太差，标记为临时节点，让时间自然淘汰
            l2_node.ephemeral = True
            l2_node.trust_score = max(20.0, l2_node.trust_score - 30.0)
            self._log(LogLevel.INFO,
                     f"知识质量自检: '{path_name}' 质量评分={quality_score:.2f}，标记为临时节点")
        elif quality_score < 0.5:
            # 质量偏低，也标记为临时节点——让时间验证其真正价值
            l2_node.ephemeral = True
            l2_node.trust_score = min(50.0, l2_node.trust_score)
            self._log(LogLevel.INFO,
                     f"知识质量自检: '{path_name}' 质量评分={quality_score:.2f}，标记为临时节点(低质量)")
        else:
            # 质量达标，正常持久化
            l2_node.ephemeral = False

    def _apply_self_immunity_check(self, l2_node: PulseNode) -> None:
        """【v12.0】知识免疫检查：与自我架构知识交叉验证，矛盾则降权并标记临时。"""
        try:
            from nucleus.knowledge_noise_filter import (
                check_self_consistency_for_node as _immune_check,
            )
            _self_l3 = self._kal.query_nodes(evol_level="L3", space_path_prefix="/自我/架构", limit=20)
            _self_l2 = self._kal.query_nodes(evol_level="L2", space_path_prefix="/自我/架构", limit=20)
            _self_nodes = _self_l3 + _self_l2
            _immune_result = _immune_check(str(l2_node.value), l2_node.keywords, _self_nodes)
        except Exception as _e:
            self._log_ignored_exception(_e)
            return
        if _immune_result["contradiction_found"] and _immune_result["trust_penalty"] >= 15.0:
            l2_node.trust_score = max(20.0, l2_node.trust_score - _immune_result["trust_penalty"])
            l2_node.ephemeral = True
            self._log(LogLevel.INFO,
                     f"知识免疫(肝): 新L2节点与自我知识矛盾，标记临时 "
                     f"(信任-{_immune_result['trust_penalty']:.0f})")

    def _apply_view_and_trust(self, l2_node: PulseNode, nodes: list[PulseNode]) -> None:
        """从被压缩的L1节点中判定视角和可信度（取多数）。"""
        inner_count = sum(1 for n in nodes if getattr(n, 'view_mode', 'OUTER_VIEW') == 'INNER_VIEW')
        l2_node.view_mode = "INNER_VIEW" if inner_count > len(nodes) / 2 else "OUTER_VIEW"
        avg_trust = sum(getattr(n, 'trust_score', 50.0) for n in nodes) / max(1, len(nodes))
        # 压缩是对知识的提炼和验证，信任分数应综合评估
        l2_node.trust_score = min(100.0, avg_trust + 8.0)
        self._log(LogLevel.DEBUG,
                 f"压缩信任评估: 新L2节点信任={l2_node.trust_score:.0f} (源L1平均={avg_trust:.0f})")

    def _try_batch_frequency_encode_and_persist(self, prefix: str, nodes: list[PulseNode],
                                                l2_node: PulseNode, group_ctx: dict) -> bool:
        """批量频率编码；成功后立即落库并清理源 L1，返回 True 表示已早退。"""
        if not (self.frequency_codec and hasattr(self, '_reasoning_pool')
                and self._reasoning_pool and len(nodes) >= 10):
            return False
        _quality_nodes = group_ctx["quality_nodes"]
        try:
            _batch_nodes = [n.to_dict() for n in _quality_nodes[:10]] + [l2_node.to_dict()]
            _future = self._reasoning_pool.submit("FrequencyCodec.encode_batch", _batch_nodes)
            if not _future:
                return False
            _results = _future.result(timeout=TIMEOUT_CONFIG['subprocess_default'])
            if not (_results and len(_results) == len(_batch_nodes)):
                return False
        except Exception as _e:
            self._log(LogLevel.DEBUG, f"批量频率编码失败(压缩组)，回退单节点: {_e}")
            return False

        l2_node.frequency_signature = _results[-1]
        for _i, _n in enumerate(_quality_nodes[:10]):
            if _i < len(_results) - 1:
                _n.frequency_signature = _results[_i]
        self._log(LogLevel.DEBUG, f"批量频率编码(进程池·压缩组): {len(_results)}个节点")

        if self.node_pool:
            self._kal.add_node(l2_node)
        if self.knowledge_tree:
            self.knowledge_tree.register_path(prefix)
        self._emit_compressed_event(prefix, nodes, l2_node)
        self._maybe_save_snapshot()
        # ★相关任务：早退分支建了 L2 后必须同步清理源 L1，
        #   否则源 L1 残留到下一心跳，被去重误判为"自产自删"。
        # ★493.212A：低质摘要（ephemeral）同样穿死——210 的"保留源 L1 等下轮"
        #   实测实现成"删热池、留索引键"，导致每轮召回-压缩-删空转；统一 purge=True
        self._cleanup_source_l1(nodes, tag="批量编码", purge=True)
        return True

    def _apply_compress_overlap_penalty(self, l2_node: PulseNode, nodes: list[PulseNode],
                                        group_ctx: dict) -> None:
        """★v22.0优化：压缩质量自检——验证L2节点与源L1节点的关联度。"""
        _source_kw = {kw.lower() for kw in group_ctx["all_keywords"]
                      if isinstance(kw, str) and len(kw) >= 2}
        _l2_kw = {kw.lower() for kw in group_ctx["top_keywords"]
                  if isinstance(kw, str) and len(kw) >= 2}
        _compress_overlap = len(_source_kw & _l2_kw) / max(1, len(_source_kw))
        if _compress_overlap < 0.2 and len(nodes) >= 10:
            l2_node.trust_score = max(20.0, l2_node.trust_score - 20.0)
            self._log(LogLevel.DEBUG,
                     f"压缩质量自检: '{group_ctx['path_name']}' "
                     f"L2与源L1关键词重叠率={_compress_overlap:.2f}偏低，降低初始信任")

    def _skip_by_contradiction_precheck(self, prefix: str, nodes: list[PulseNode],
                                       l2_node: PulseNode) -> bool:
        """主线第4批 任务5(P2-32)：写入时矛盾预检，返回 True 表示应跳过写入。"""
        # 新L2节点落库前，与同路径已有L2节点做矛盾预检；
        # 命中且旧陈述按策略胜出则跳过新节点写入，避免新增矛盾对。
        # 灰度开关，关闭时无影响；任一异常回退正常写入。
        try:
            import config as _cfg_pc
            if not getattr(_cfg_pc, "ENABLE_CONTRADICTION_WRITE_PRECHECK", False):
                return False
            from nucleus.reasoning.ContradictionResolver import ContradictionResolver
            _pre_strategy = getattr(_cfg_pc, "CONTRADICTION_RESOLUTION_STRATEGY", "time")
            _existing = (self._kal.query_nodes(
                evol_level=PulseNode.EVOL_L2, space_path_prefix=prefix, limit=30)
                if self.node_pool else [])
            _decision = ContradictionResolver.precheck_on_write(
                l2_node, _existing, _pre_strategy)
            if _decision.get("action") != "skip":
                return False
            self._log(LogLevel.INFO,
                      f"写入预检跳过: 新L2与已有节点矛盾且旧陈述胜出 "
                      f"({_decision.get('reason')})")
            # ★493.210B：旧 L2 胜出且已存在（质量已知）⇒ 穿透
            self._cleanup_source_l1(nodes, tag="矛盾预检", quiet=True, purge=True)
            return True
        except Exception as e:
            self._log_ignored_exception(e)
            return False

    def _persist_l2_and_cleanup(self, prefix: str, nodes: list[PulseNode],
                                l2_node: PulseNode) -> None:
        """新L2节点落库，并清理被压缩的源L1节点。"""
        if not self.node_pool:
            return
        self._kal.add_node(l2_node)
        # ★493.212A：同上——源 L1 真删（L2 摘要替代），索引键+墓碑保证 rebuild 不回灌
        self._cleanup_source_l1(nodes, tag="新建L2", purge=True)

    def _cleanup_source_l1(self, nodes: list[PulseNode], tag: str,
                          quiet: bool = False, purge: bool = False) -> int:
        """移除已被压缩的源 L1 节点，返回成功移除数量。

    quiet=True 用于矛盾预检分支：失败仅记 DEBUG，保持既有日志口径。
    """
        if not self.node_pool:
            return 0
        _removed_count = 0
        _removed_ids = []
        for _n in nodes:
            if not hasattr(self.node_pool, 'remove'):
                continue
            try:
                # ★493.210B：purge=True 才删冷索引键；默认 False 保持旧语义
                if purge:
                    self._kal.remove_node(_n.node_id, purge_cold_index=True)
                else:
                    self._kal.remove_node(_n.node_id)
                self._m209_note_deleted(_n.node_id)
                _removed_count += 1
                _removed_ids.append(_n.node_id)
            except Exception as _e2:
                # 失败意味着源 L1 未被回收、内存未释放，应留痕（DEBUG 级）
                self._log(LogLevel.DEBUG,
                          f"{tag}后源L1移除失败（节点仍占用内存）: "
                          f"{_n.node_id} - {type(_e2).__name__}: {_e2}")
        if _removed_ids and self.snapshot and hasattr(self.snapshot, "note_l1_compacted"):
            self.snapshot.note_l1_compacted(_removed_ids)
        if _removed_count > 0 and not quiet:
            self._log(LogLevel.DEBUG, f"清理被压缩L1: {_removed_count}条 ({tag})")
        return _removed_count

    def _m211_skip_counts(self, l1_nodes, clean_l1, code_l1, core_l1) -> tuple:
        """★493.211D：路径残词口径（扣掉代码自学习与核心文档，两者不算残词）。"""
        return (len(l1_nodes) - len(clean_l1) - len(code_l1) - len(core_l1),
                len(l1_nodes) - len(clean_l1) - len(core_l1))

    def _m229_template_v2(self, value) -> str:
        """★493.229A：正文已无模板才允许打 v2（L2/L3 共用口径）。"""
        return "v2" if not has_template_compat(value) else ""

    def _m226_fold_segments(self, path: str) -> str:
        """★493.226A：相邻同名段折叠（/a/a/b → /a/b），用于组键防叠加。"""
        _segs = [s for s in str(path or "").split("/") if s]
        _out = []
        for _s in _segs:
            if not _out or _out[-1] != _s:
                _out.append(_s)
        _new = "/" + "/".join(_out)
        if _new != str(path or ""):
            _n226 = int(getattr(self, "_m226_fold_logged", 0) or 0)
            if _n226 < 3:
                self._m226_fold_logged = _n226 + 1
                self._log(LogLevel.DEBUG, f"[493.226A] 组键折叠: {path} → {_new}")
        return _new

    def _m223_compress_path(self, dominant_root: str) -> str:
        """★493.223A：根为"综合"时折叠为 /综合，避免 /综合/综合。"""
        _r = str(dominant_root or "综合").strip("/") or "综合"
        if _r == "综合":
            self._log(LogLevel.DEBUG, "[493.223A] 压缩路径折叠: /综合/综合 → /综合")
            return "/综合"
        return f"/{_r}/综合"

    def _m223_build_concept(self, path_name: str, sample_value: str, kw_text: str) -> str:
        """★493.223C：L3 正文（无「由N条」模板；输入的双重模板先剥离）。"""
        _sv = str(sample_value or "")
        _sv = re.sub(r"（由\s*\d+\s*条[^）]*）", "", _sv)
        _sv = _sv.replace("核心智慧结晶", "").strip()
        if _sv:
            return f"[{path_name}] {_sv[:120]}..."
        return f"[{path_name}] 核心智慧结晶（关键词: {kw_text}）。"

    def _m222_drop_retired(self, nodes: list) -> list:
        """★493.222C：融合素材剔除 retired_alias/retired_short。"""
        return [n for n in nodes
                if str(getattr(n, "quality_flag", "") or "") not in
                ("retired_alias", "retired_short")]

    def _m210_is_core_doc(self, node) -> bool:
        """★493.210A：核心设计文档判定（路径含任一关键词）。"""
        _p = str(getattr(node, "space_path", "") or "")
        return any(_k in _p for _k in self._L1_CORE_DOC_210)

    def _m210_split_core_docs(self, nodes: list) -> tuple:
        """★493.210A：把核心文档从待压缩集合中拆出；返回 (待压缩, 被排除)。"""
        _core = [n for n in nodes if self._m210_is_core_doc(n)]
        if not _core:
            return list(nodes), []
        return [n for n in nodes if not self._m210_is_core_doc(n)], _core

    def _m209_note_deleted(self, node_id: str) -> None:
        """★493.209B：登记本轮压缩删除的 L1 id（仅内存，按轮累积）。"""
        _cur = getattr(self, "_m209_cur_round_ids", None)
        if _cur is None:
            _cur = set()
            self._m209_cur_round_ids = _cur
        _cur.add(str(node_id))

    def _m209_report_resurrection(self) -> None:
        """★493.209B：下一轮压缩开头，统计上轮删除 id 有多少仍出现在 L1。"""
        try:
            _cur = getattr(self, "_m209_cur_round_ids", None)
            _last = getattr(self, "_m209_last_deleted", None)
            if _last is None:
                _last = []
                self._m209_last_deleted = _last
            if _cur:
                _last.append(_cur)
                del _last[:-3]            # 只保留最近 3 轮
                self._m209_cur_round_ids = None
            if not _last:
                return
            _prev = _last[-1]
            if len(_prev) < 8:
                return
            # ★493.210C：改查「冷索引残留」——热池查询看不到保存视图的召回，是假阴性源
            _np = getattr(self, "node_pool", None)
            if _np is None or not hasattr(_np, "_m187_cold_index_ids"):
                return
            _idx_ids = set(_np._m187_cold_index_ids() or [])
            _back = len(_prev & _idx_ids)
            if _back:
                self._log(LogLevel.INFO,
                          f"[493.209B] 冷索引残留: 上轮删 {len(_prev)} 条，仍可召回 {_back} 条 "
                          f"({_back / len(_prev):.1%})")
            else:
                self._log(LogLevel.INFO,
                          f"[493.209B] 冷索引残留: 上轮删 {len(_prev)} 条，无残留")
        except Exception as _e209b:
            silent_exc(_e209b, where="PulseLiver._m209_report_resurrection", level="debug")

    def _emit_compressed_event(self, prefix: str, nodes: list[PulseNode],
                               l2_node: PulseNode) -> None:
        """广播 L1→L2 压缩完成事件。"""
        if not (self.info_field and self.pulse_core):
            return
        optimize_pulse = self.pulse_core.emit(
            source_organ=self.organ_name,
            event_type=KnowledgeEvent.COMPRESSED,
            payload={
                "from_level": "L1", "to_level": "L2",
                "space_path": prefix, "node_count": len(nodes),
                "result_node_id": l2_node.node_id,
            },
            priority=4,
            layer="L2"
        )
        self.info_field.publish(optimize_pulse)

    def _maybe_save_snapshot(self) -> None:
        """L2节点创建成功后保存快照（冷却60秒，避免频繁写入）。"""
        if not self.snapshot:
            return
        now = time.time()
        if now - self._last_snapshot_save_time >= 60.0:
            self.snapshot.save()
            self._last_snapshot_save_time = now
    def _assess_node_quality(self, node: PulseNode, source_nodes: list[PulseNode] | None = None) -> float:
        """
        通用的知识节点质量评估（0.0-1.0）。
        不依赖任何特定噪音词表，只基于知识的内在结构做判断。
        
        评估维度：
        1. 关键词密度——关键词是否足够丰富
        2. 内容长度——是否足够充实
        3. 语言纯度——中文占比是否合理
        4. 来源活性——源节点中是否有被激活过的
        
        这是底层通用逻辑，不规定上限，只规定下限。
        未来任何新型噪音都无法绕过这些基本判断。
        """
        # ★v17.0 R9修复：改用统一健康度评估中的质量分
        _health = node.evaluate_node_health(check_type="quality")
        _unified_quality = _health["quality_score"] / 100.0
        # 保留原有逻辑作为参考，但最终分数使用统一评估
        score = 0.0

        # 维度1: 关键词密度（权重0.3）
        kw_count = len(node.keywords) if hasattr(node, 'keywords') and node.keywords else 0
        if kw_count >= 5:
            score += 0.3
        elif kw_count >= 3:
            score += 0.2
        elif kw_count >= 1:
            score += 0.1
        else:
            score -= 0.2  # 没有关键词是强噪音信号

        # 维度2: 内容充实度（权重0.3）
        value_str = str(node.value) if node.value else ""
        if len(value_str) >= 100:
            score += 0.3
        elif len(value_str) >= 50:
            score += 0.2
        elif len(value_str) >= 20:
            score += 0.1
        else:
            score -= 0.2  # 内容太短可能是碎片

        # 维度3: 语言纯度——中文占比（权重0.2）
        chinese_chars = len(re.findall(r'[\u4e00-\u9fff]', value_str))
        total_chars = max(1, len(value_str))
        chinese_ratio = chinese_chars / total_chars

        if chinese_ratio >= 0.3:
            score += 0.2
        elif chinese_ratio >= 0.1:
            score += 0.1
        else:
            score -= 0.1

        # 运行时状态记录，内容为纯中文且格式固定，不应被误判为低质量
        _node_value = str(node.value) if node.value else ""
        _is_self_state_node = (
            _node_value.startswith(("[自我状态]", "[自我感知]", "[运行时状态]"))
        )
        if _is_self_state_node:
            # 自我状态节点：直接给到最低通过分（0.5），确保不被降级
            score = max(score, 0.5)
        # ===== 自我状态节点保护结束 =====

        # 维度4: 来源活性（权重0.2）
        if source_nodes:
            active_count = sum(1 for n in source_nodes
                              if hasattr(n, 'activation_count') and n.activation_count > 0)
            active_ratio = active_count / max(1, len(source_nodes))
            if active_ratio >= 0.3:
                score += 0.2
            elif active_ratio >= 0.1:
                score += 0.1
        # 新增: 关键词纯度检测（追加扣分项）
        kw_noise_count = 0
        for kw in (node.keywords or []):
            kw_str = str(kw).lower()
            # 检查是否为明显的网络噪音/代码残片
            if (kw_str.isdigit() or any(domain in kw_str for domain in ['.com', '.cn', '.org', '.net', '.gov', '.edu', '.io']) or len(kw_str) <= 2 and not any('\u4e00' <= c <= '\u9fff' for c in kw_str)):
                kw_noise_count += 1

        # 如果超过半数的关键词都是噪音，则总质量分上限为 0.4
        if (node.keywords or []) and kw_noise_count / len(node.keywords) > 0.5:
            score = min(score, 0.4)

        _original_score = max(0.0, min(1.0, score))
        # ★v17.0 R9修复：统一评估和原有评估取加权平均（统一占60%，原有占40%）
        _final_score = _unified_quality * 0.6 + _original_score * 0.4
        return round(max(0.0, min(1.0, _final_score)), 2)
    def _detect_value_contradiction(self, val_a: str, val_b: str) -> bool:
        """
        ★v17.0修复：调用通用矛盾检测函数。
        之前hasattr检查永远返回False，导致矛盾检测逻辑从未生效。
        ★2026-09-07 阶段二：改调 ContradictionDetector.detect_semantic（行为等价）。
        """
        from nucleus.reasoning.ContradictionDetector import ContradictionDetector
        return ContradictionDetector.detect_semantic(val_a, val_b)
    def _periodic_purity_check(self):
            """
        周期自检：定期对所有L2节点进行质量巡检。
        1. 对中等质量节点进行内容清洗重评估，尝试去除杂音片段
        2. 对低质量节点进行标记或降级
        """
            if self.node_pool is None:
                return

            l2_nodes = self._kal.query_nodes(evol_level=PulseNode.EVOL_L2, limit=500)
            if len(l2_nodes) < 10:
                return

            from nucleus.knowledge_noise_filter import clean_content_text

            def _process_l2_nodes():
                cleaned_count = 0
                node_qualities = []

                for node in l2_nodes:
                    if self._stop_requested:
                        break
                    _node_trust = getattr(node, 'trust_score', 50.0)
                    if _node_trust > 80.0 and getattr(node, 'activation_count', 0) > 0:
                        continue
                    score = self._assess_node_quality(node)

                    _node_path = getattr(node, 'space_path', '')
                    if _node_path.startswith('/自我理解/代码'):
                        continue
                    if 0.3 <= score <= 0.5 and hasattr(node, 'value') and node.value:
                        _original_value = str(node.value)
                        _cleaned_value = clean_content_text(_original_value)

                        if _cleaned_value and len(_cleaned_value) > 20 and _cleaned_value != _original_value:
                            _old_len = len(_original_value)
                            _new_len = len(_cleaned_value)
                            if _new_len >= _old_len * 0.6:
                                node.value = _cleaned_value
                                node._update_checksum()
                                cleaned_count += 1
                                score = self._assess_node_quality(node)
                                if hasattr(self, '_clean_failure_counts'):
                                    self._clean_failure_counts.pop(node.node_id, None)
                                self._log(LogLevel.DEBUG,
                                         f"内容清洗: '{preview_text(_original_value, 30)}' -> '{preview_text(_cleaned_value, 30)}' "
                                         f"(质量 {_old_len}->{_new_len}字, 评分刷新为{score:.2f})")
                        else:
                            _node_value = str(node.value) if node.value else ""
                            if _node_value.startswith(("[自我状态]", "[运行时状态]")):
                                continue
                            if not hasattr(self, '_clean_failure_counts'):
                                self._clean_failure_counts = {}
                            _fail_count = self._clean_failure_counts.get(node.node_id, 0) + 1
                            self._clean_failure_counts[node.node_id] = _fail_count

                            if _fail_count >= 2:
                                if hasattr(node, 'trust_score'):
                                    node.trust_score = max(10.0, getattr(node, 'trust_score', 30.0) - 25.0)
                                if hasattr(node, 'importance'):
                                    node.importance = PulseNode.IMPORTANCE_C
                                if hasattr(node, 'ephemeral'):
                                    node.ephemeral = True
                                self._clean_failure_counts.pop(node.node_id, None)
                                score = max(0.0, score - 0.2)
                                self._log(LogLevel.INFO,
                                         f"顽固噪音降级: '{preview_text(_original_value, 30)}' "
                                         f"({_fail_count}次清洗无效，信任强制降至{node.trust_score:.0f})")
                            else:
                                self._log(LogLevel.DEBUG,
                                         f"清洗无效(第{_fail_count}次): '{preview_text(_original_value, 30)}' "
                                         f"内容未变化，等待下次检查")

                    _node_value = str(node.value) if node.value else ""
                    _quote_patterns = getattr(self, '_quote_patterns', [])
                    _quote_hits = sum(1 for _qp in _quote_patterns if re.search(_qp, _node_value))
                    if _quote_hits >= 2:
                        score = max(0.0, score - 0.3)
                        if not hasattr(self, '_quote_node_ids'):
                            self._quote_node_ids = set()
                        if node.node_id not in self._quote_node_ids:
                            self._quote_node_ids.add(node.node_id)
                            self._log(LogLevel.DEBUG, f"引用格式检测: 节点'{preview_text(_node_value, 40)}' 扣分0.3")
                    node_qualities.append((node, score))
                return cleaned_count, node_qualities

            cleaned_count, node_qualities = _process_l2_nodes()

            if cleaned_count > 0:
                self._log(LogLevel.INFO, f"内容清洗: 对{cleaned_count}个L2节点进行了精准清理")

            def _cross_validate_with_self_arch():
                _self_arch_nodes = self._kal.query_nodes(
                    evol_level="L3", space_path_prefix="/自我/架构", limit=20
                )
                if not _self_arch_nodes:
                    return 0
                _cross_validated = 0
                _cross_processed = set()
                for _node in l2_nodes:
                    if hasattr(_node, 'trust_score') and getattr(_node, 'trust_score', 30.0) <= 15.0:
                        continue
                    _node_id = getattr(_node, 'node_id', '') or getattr(_node, 'id', '')
                    if _node_id and _node_id in _cross_processed:
                        continue
                    _node_kw = {kw.lower() for kw in (_node.keywords or [])
                                  if isinstance(kw, str) and len(kw) >= 2}
                    if len(_node_kw) < 2:
                        continue
                    for _self_node in _self_arch_nodes:
                        _self_kw = {kw.lower() for kw in (_self_node.keywords or [])
                                      if isinstance(kw, str) and len(kw) >= 2}
                        if len(_self_kw) < 2:
                            continue
                        _overlap = len(_node_kw & _self_kw)
                        _min_size = min(len(_node_kw), len(_self_kw))
                        if _min_size > 0 and _overlap / _min_size >= 0.5:
                            _node_val = str(_node.value) if _node.value else ""
                            _self_val = str(_self_node.value) if _self_node.value else ""
                            _is_contra = self._detect_value_contradiction(_node_val, _self_val) if hasattr(self, '_detect_value_contradiction') else False
                            if _is_contra:
                                if hasattr(_node, 'trust_score'):
                                    _node.trust_score = max(10.0, getattr(_node, 'trust_score', 30.0) - 10.0)
                                if _node_id:
                                    _cross_processed.add(_node_id)
                                _cross_validated += 1
                                self._log(LogLevel.DEBUG,
                                         f"自我知识交叉验证: 节点'{preview_text(_node_val, 30)}'与自我知识矛盾，降低信任")
                            break
                if _cross_validated > 0:
                    self._log(LogLevel.INFO,
                             f"自我知识交叉验证: 发现{_cross_validated}个与自我架构知识矛盾的节点，已降级")
                return _cross_validated

            _cross_validate_with_self_arch()

            def _handle_bottom_quality_nodes():
                node_qualities.sort(key=lambda x: x[1])
                bottom_count = max(1, len(node_qualities) // 10)
                bottom_nodes = node_qualities[:bottom_count]

                purged = 0
                for node, score in bottom_nodes:
                    if score < 0.3:
                        if hasattr(node, 'ephemeral'):
                            node.ephemeral = True
                        if hasattr(node, 'trust_score'):
                            node.trust_score = max(10.0, getattr(node, 'trust_score', 30.0) - 20.0)
                        purged += 1
                    elif score < 0.4:
                        if hasattr(node, 'importance'):
                            node.importance = PulseNode.IMPORTANCE_C
                        if hasattr(node, 'trust_score'):
                            node.trust_score = max(20.0, getattr(node, 'trust_score', 40.0) - 15.0)
                        purged += 1
                threshold = bottom_nodes[-1][1] if bottom_nodes else 0.0
                return purged, threshold

            purged, threshold = _handle_bottom_quality_nodes()

            def _merge_duplicate_l3_nodes():
                _l3_nodes = self._kal.query_nodes(evol_level="L3", limit=200)
                if len(_l3_nodes) < 2:
                    return 0
                _l3_merged = 0
                _seen_pairs = set()
                for _i in range(len(_l3_nodes)):
                    _node_a = _l3_nodes[_i]
                    if getattr(_node_a, 'state', '') != 'locked':
                        continue
                    _kw_a = {kw.lower() for kw in (_node_a.keywords or [])
                               if isinstance(kw, str) and len(kw) >= 2}
                    _val_a = str(_node_a.value)[:120] if _node_a.value else ""
                    if len(_kw_a) < 2 or len(_val_a) < 20:
                        continue

                    for _j in range(_i + 1, len(_l3_nodes)):
                        _node_b = _l3_nodes[_j]
                        if getattr(_node_b, 'state', '') != 'locked':
                            continue
                        _pair_key = tuple(sorted([_node_a.node_id, _node_b.node_id]))
                        if _pair_key in _seen_pairs:
                            continue
                        _seen_pairs.add(_pair_key)

                        _kw_b = {kw.lower() for kw in (_node_b.keywords or [])
                                   if isinstance(kw, str) and len(kw) >= 2}
                        _val_b = str(_node_b.value)[:120] if _node_b.value else ""
                        if len(_kw_b) < 2 or len(_val_b) < 20:
                            continue

                        _min_size = min(len(_kw_a), len(_kw_b))
                        if _min_size == 0:
                            continue
                        _kw_overlap = len(_kw_a & _kw_b) / _min_size
                        _val_a_60 = _val_a[:60]
                        _val_b_60 = _val_b[:60]
                        _bigrams_a = {_val_a_60[i:i+2] for i in range(len(_val_a_60)-1)}
                        _bigrams_b = {_val_b_60[i:i+2] for i in range(len(_val_b_60)-1)}
                        _content_overlap = len(_bigrams_a & _bigrams_b) / max(1, min(len(_bigrams_a), len(_bigrams_b)))
                        _content_similar = _content_overlap >= 0.3 or _val_a_60 in _val_b_60 or _val_b_60 in _val_a_60

                        if _kw_overlap >= 0.7 and _content_similar:
                            _trust_a = getattr(_node_a, 'trust_score', 70.0)
                            _trust_b = getattr(_node_b, 'trust_score', 70.0)

                            if _trust_a >= _trust_b:
                                _keeper, _merged = _node_a, _node_b
                            else:
                                _keeper, _merged = _node_b, _node_a

                            _unique_kw = _kw_b - _kw_a if _keeper == _node_a else _kw_a - _kw_b
                            _new_kw = [kw for kw in _unique_kw if kw not in [k.lower() for k in (_keeper.keywords or [])]]
                            if hasattr(_keeper, 'keywords') and _new_kw:
                                _keeper.keywords.extend(list(_new_kw)[:3])
                            _keeper.trust_score = min(100.0, max(_trust_a, _trust_b) + 5.0)
                            _merged.trust_score = max(20.0, min(_trust_a, _trust_b) - 30.0)
                            _merged.state = "dormant"
                            _merged.importance = PulseNode.IMPORTANCE_C if hasattr(PulseNode, 'IMPORTANCE_C') else "C"
                            _l3_merged += 1
                            break

                if _l3_merged > 0:
                    self._log(LogLevel.INFO,
                             f"L3重复检测: 合并{_l3_merged}对高度重复的L3智慧节点")
                return _l3_merged

            _merge_duplicate_l3_nodes()

            def _organize_l3_knowledge():
                _l3_fragment_merged = 0
                _l3_path_fixed = 0
                _l3_trust_recovered = 0

                _all_l3 = self._kal.query_nodes(evol_level="L3", limit=500)
                for _l3_node in _all_l3:
                    _l3_val = str(_l3_node.value) if _l3_node.value else ""
                    _l3_kw = _l3_node.keywords if hasattr(_l3_node, 'keywords') and _l3_node.keywords else []
                    _l3_path = getattr(_l3_node, 'space_path', '')
                    _l3_trust = getattr(_l3_node, 'trust_score', 50.0)

                    _is_core_self_knowledge = (
                        _l3_path.startswith(("/自我/架构", "/身份/", "/本能/", "/自我/架构/器官", "/自我/架构/推理算子", "/自我/架构/知识体系", "/自我理解/代码"))
                    )

                    if len(_l3_val) < 50 and len(_l3_kw) < 3:
                        if _is_core_self_knowledge:
                            if _l3_trust < 40.0:
                                self._log(LogLevel.WARNING,
                                         f"L3核心知识信任异常: '{preview_text(_l3_val, 40)}' "
                                         f"(内容{len(_l3_val)}字, 信任{_l3_trust:.0f})，"
                                         f"保留但建议人工复查")
                            continue

                        _l3_node.evol_level = PulseNode.EVOL_L2
                        _l3_node.importance = PulseNode.IMPORTANCE_A if hasattr(PulseNode, 'IMPORTANCE_A') else "A"
                        _l3_node.state = "active"
                        _l3_fragment_merged += 1
                        if _l3_fragment_merged <= 5:
                            self._log(LogLevel.DEBUG,
                                     f"L3碎片归并: '{preview_text(_l3_val, 40)}' -> 降级为L2 (内容{len(_l3_val)}字, 关键词{len(_l3_kw)}个)")
                        continue

                    if _l3_path and _l3_path != "/":
                        _parts = _l3_path.strip("/").split("/")
                        _cleaned_parts = []
                        _has_fragment = False
                        for _part in _parts:
                            _is_fragment = (
                                _part.isdigit() or
                                ":" in _part or
                                _part in ("节点A", "节点B", "总节点", "层级结构", "六大维度") or
                                (len(_part) <= 2 and not any('\u4e00' <= c <= '\u9fff' for c in _part))
                            )
                            if _is_fragment:
                                _has_fragment = True
                            else:
                                _cleaned_parts.append(_part)
                        if _has_fragment and _cleaned_parts:
                            _new_path = "/" + "/".join(_cleaned_parts)
                            if hasattr(_l3_node, 'space_path'):
                                _l3_node.space_path = _new_path
                            _l3_path_fixed += 1
                            if _l3_path_fixed <= 5:
                                self._log(LogLevel.DEBUG,
                                         f"L3路径修复: {_l3_path} -> {_new_path}")

                    if _l3_trust < 30.0 and len(_l3_val) >= 80 and len(_l3_kw) >= 3:
                        _l3_node.trust_score = min(60.0, _l3_trust + 25.0)
                        _l3_trust_recovered += 1
                        if _l3_trust_recovered <= 5:
                            self._log(LogLevel.DEBUG,
                                     f"L3信任恢复: '{preview_text(_l3_val, 40)}' 信任{_l3_trust:.0f}->{_l3_node.trust_score:.0f} "
                                     f"(内容{len(_l3_val)}字, 关键词{len(_l3_kw)}个)")

                if _l3_fragment_merged > 0 or _l3_path_fixed > 0 or _l3_trust_recovered > 0:
                    self._log(LogLevel.INFO,
                             f"L3知识整理: 碎片归并{_l3_fragment_merged}个, "
                             f"路径修复{_l3_path_fixed}个, 信任恢复{_l3_trust_recovered}个")
                return _l3_fragment_merged, _l3_path_fixed, _l3_trust_recovered

            _organize_l3_knowledge()

            if purged > 0 or cleaned_count > 0:
                self._log(LogLevel.INFO,
                         f"周期自检完成: 扫描{len(l2_nodes)}个L2节点，"
                         f"精准清理{cleaned_count}个, 降级{purged}个 (阈值={threshold:.2f})")

            _stats = self._kal.get_stats()
            _evol = _stats.get("evol_distribution", {})
            _total = _stats.get("total_nodes", 0)
        # ===== v20.0新增结束 =====
    # [批次4·深度体检][PERF-9] 预计算关键词，避免内层重复推导
    def _build_knowledge_association_graph(self, l2_nodes: list):
        """
        ★v25.0改进版：知识关联图谱构建——覆盖L2+L3全量节点，四维度关联。
        
        关联维度：
        1. 因果连接——发现A→B→C的传递关系
        2. 类比连接——发现跨领域结构相似性
        3. 层级连接——发现同路径下的概念层级关系
        4. 语义相似连接——基于关键词+路径+来源的语义相似度
        
        分批扫描：每轮处理500个节点，通过偏移量轮换覆盖全部节点。
        """
        # ★493.293 刀B2：建图前先清「指向已淘汰节点」的入边（只扫本轮触及的源节点）
        if self.node_pool and hasattr(self.node_pool, "_m293_purge_inbound_edges"):
            try:
                self.node_pool._m293_purge_inbound_edges(l2_nodes)
            except Exception as _m293_e:
                silent_exc(_m293_e,
                           where="organs.body.PulseLiver::_build_knowledge_association_graph purge_inbound",
                           level="debug")
        _association_count = 0
        _total_core = len(l2_nodes)
        _MAX_ASSOCIATIONS = min(400, max(100, _total_core // 8))

        # ★493.292 刀C：写边前确认目标存在（只在 Liver 侧收口，不动 add_semantic_relation 语义）
        #   valid = 本轮核心节点 ∪ 节点池已加载节点（含已逐出）；tomb = 墓碑键集合
        _m292_valid_ids = {n.node_id for n in l2_nodes if getattr(n, "node_id", None)}
        try:
            if self.node_pool:
                _m292_valid_ids |= {
                    n.node_id for n in self.node_pool.get_all_including_evicted()
                    if getattr(n, "node_id", None)
                }
        except Exception as _m292_e:
            silent_exc(_m292_e,
                       where="organs.body.PulseLiver::_build_knowledge_association_graph valid_ids",
                       level="debug")
        _m292_tomb = set()
        try:
            if self.node_pool and hasattr(self.node_pool, "_m208_load_tombstone"):
                _m292_tomb = {str(_x) for _x in (self.node_pool._m208_load_tombstone() or ())}
        except Exception as _m292_e2:
            silent_exc(_m292_e2,
                       where="organs.body.PulseLiver::_build_knowledge_association_graph tomb",
                       level="debug")
        _m292_edge_skip = 0
        _m292_edge_skip_missing = 0
        _m292_edge_skip_tomb = 0

        def _m292_edge_ok(_tgt) -> bool:
            """写边前自校验：目标必须存在且不是墓碑（不存在/墓碑都跳过并分类计数）。"""
            nonlocal _m292_edge_skip, _m292_edge_skip_missing, _m292_edge_skip_tomb
            _t = str(_tgt) if _tgt else ""
            if _t and _t in _m292_valid_ids and _t not in _m292_tomb:
                return True
            _m292_edge_skip += 1
            if _t and _t in _m292_tomb:
                _m292_edge_skip_tomb += 1
            else:
                _m292_edge_skip_missing += 1
            return False

        # ★v25.0新增：通用词过滤——防止高频通用词造成虚假关联
        _generic_keywords = {
            "基础", "核心", "系统", "框架", "架构", "方法", "功能",
            "数据", "信息", "内容", "知识", "技术", "模型", "分析",
            "处理", "实现", "设计", "优化", "管理", "控制", "监控",
            "检测", "检查", "维护", "支持", "服务", "应用", "开发",
            "相关", "进行", "使用", "通过", "一个", "这个", "那个",
        }
        for _node in l2_nodes:
            if hasattr(_node, 'keywords') and _node.keywords:
                _node.keywords = [kw for kw in _node.keywords
                                 if kw.lower() not in _generic_keywords]

        # ★v25.0改进：分批扫描
        if not hasattr(self, '_association_scan_offset'):
            self._association_scan_offset = 0
        _scan_batch_size = 500
        _scan_start = self._association_scan_offset
        _scan_end = min(_scan_start + _scan_batch_size, _total_core)
        _scan_batch = l2_nodes[_scan_start:_scan_end]
        # 更新偏移量，下一轮从下一批开始；到达末尾后回到开头
        self._association_scan_offset = _scan_end if _scan_end < _total_core else 0

        # 按路径前缀分组（全量，不限于当前批次）
        _path_groups = {}
        for _node in _scan_batch:
            _path = getattr(_node, 'space_path', '/')
            _root = '/' + _path.strip('/').split('/')[0] if _path and _path != '/' else '/'
            if _root not in _path_groups:
                _path_groups[_root] = []
            _path_groups[_root].append(_node)

        # ===== 维度1：因果连接 =====
        _causal_keywords = getattr(self, '_causal_keywords', [])
        if not _causal_keywords:
            _causal_keywords = ["导致", "因此", "所以", "因为", "影响", "产生",
                               "引起", "造成", "促使", "触发", "驱动", "推动",
                               "压缩", "融合", "消化", "升级", "降级", "淘汰"]

        # ★PERF-9修复: 预计算每个节点的关键词集合，避免内层循环对每对节点重复构建集合（O(batch^2) → O(batch)）
        _kw_map = {
            _n.node_id: {kw.lower() for kw in (_n.keywords or [])
                         if isinstance(kw, str) and len(kw) >= 2}
            for _n in _scan_batch
        }

        for _node_a in _scan_batch:
            _val_a = str(_node_a.value) if _node_a.value else ""
            _kw_a = {kw.lower() for kw in (_node_a.keywords or []) if isinstance(kw, str) and len(kw) >= 2}
            if not _kw_a:
                continue
            _has_causal = any(_ck in _val_a for _ck in _causal_keywords)
            if not _has_causal:
                continue
            for _node_b in _scan_batch:
                if _node_b.node_id == _node_a.node_id:
                    continue
                if _association_count >= _MAX_ASSOCIATIONS:
                    break
                _kw_b = _kw_map.get(_node_b.node_id) or set()
                if not _kw_b:
                    continue
                _overlap = _kw_a & _kw_b
                if len(_overlap) >= 3:
                    if not _m292_edge_ok(_node_b.node_id):
                        continue
                    if _node_b.node_id not in (_node_a.linked_nodes or []):
                        if not _node_a.linked_nodes:
                            _node_a.linked_nodes = []
                        _node_a.linked_nodes.append(_node_b.node_id)
                        _node_a.hebbian_weight = min(1.0, getattr(_node_a, 'hebbian_weight', 0.0) + 0.05)
                        _node_a.add_semantic_relation(_node_b.node_id, "causal", 0.6, "liver_causal")
                        _association_count += 1
            if _association_count >= _MAX_ASSOCIATIONS:
                break

        # ===== 维度2：类比连接 =====
        _root_names = list(_path_groups.keys())
        for _i in range(len(_root_names)):
            for _j in range(_i + 1, len(_root_names)):
                if _association_count >= _MAX_ASSOCIATIONS:
                    break
                _nodes_a = _path_groups[_root_names[_i]][:15]
                _nodes_b = _path_groups[_root_names[_j]][:15]
                for _na in _nodes_a[:5]:
                    _kwa = {kw.lower() for kw in (_na.keywords or []) if isinstance(kw, str) and len(kw) >= 2}
                    if len(_kwa) < 2:
                        continue
                    for _nb in _nodes_b[:5]:
                        _kwb = {kw.lower() for kw in (_nb.keywords or []) if isinstance(kw, str) and len(kw) >= 2}
                        if len(_kwb) < 2:
                            continue
                        _shared = _kwa & _kwb
                        if len(_shared) >= 4:
                            if not _m292_edge_ok(_nb.node_id):
                                continue
                            if _nb.node_id not in (_na.linked_nodes or []):
                                if not _na.linked_nodes:
                                    _na.linked_nodes = []
                                _na.linked_nodes.append(_nb.node_id)
                                _na.hebbian_weight = min(1.0, getattr(_na, 'hebbian_weight', 0.0) + 0.03)
                                _na.add_semantic_relation(_nb.node_id, "analogy", 0.4, "liver_analogy")
                                _association_count += 1
                                if _association_count >= _MAX_ASSOCIATIONS:
                                    break
                    if _association_count >= _MAX_ASSOCIATIONS:
                        break
                if _association_count >= _MAX_ASSOCIATIONS:
                    break

        # ===== 维度3：层级连接 =====
        for _root, _nodes in _path_groups.items():
            if _association_count >= _MAX_ASSOCIATIONS:
                break
            if len(_nodes) < 3:
                continue
            _nodes_sorted = sorted(_nodes, key=lambda n: len(getattr(n, 'space_path', '/').split('/')))
            for _i in range(len(_nodes_sorted)):
                _parent = _nodes_sorted[_i]
                _parent_path = getattr(_parent, 'space_path', '/')
                _parent_kw = {kw.lower() for kw in (_parent.keywords or []) if isinstance(kw, str) and len(kw) >= 2}
                if len(_parent_kw) < 2:
                    continue
                for _j in range(_i + 1, min(_i + 10, len(_nodes_sorted))):
                    _child = _nodes_sorted[_j]
                    _child_path = getattr(_child, 'space_path', '/')
                    if _child_path.startswith(_parent_path + '/') or _child_path == _parent_path:
                        _child_kw = {kw.lower() for kw in (_child.keywords or []) if isinstance(kw, str) and len(kw) >= 2}
                        _overlap = _parent_kw & _child_kw
                        if len(_overlap) >= 2:
                            if not _m292_edge_ok(_child.node_id):
                                continue
                            if _child.node_id not in (_parent.linked_nodes or []):
                                if not _parent.linked_nodes:
                                    _parent.linked_nodes = []
                                _parent.linked_nodes.append(_child.node_id)
                                _parent.add_semantic_relation(_child.node_id, "hierarchy", 0.7, "liver_hierarchy")
                                _association_count += 1
                                if _association_count >= _MAX_ASSOCIATIONS:
                                    break
                if _association_count >= _MAX_ASSOCIATIONS:
                    break

        # ===== ★v25.0新增：维度4——语义相似连接 =====
        # 基于关键词重叠+路径相似+来源相似的复合语义相似度
        _semantic_quota = _MAX_ASSOCIATIONS  # 语义关联额外配额（不占原有上限）
        _semantic_count = 0
        for _i, _na in enumerate(_scan_batch[:200]):
            _path_a = getattr(_na, 'space_path', '/')
            _kw_a = {kw.lower() for kw in (_na.keywords or []) if isinstance(kw, str) and len(kw) >= 2}
            _src_a = getattr(_na, 'source_organ', '')
            if len(_kw_a) < 2:
                continue
            for _nb in _scan_batch[_i+1:_i+80]:  # 限制内层范围控制复杂度
                if _nb.node_id == _na.node_id:
                    continue
                if _semantic_count >= _semantic_quota:
                    break
                _path_b = getattr(_nb, 'space_path', '/')
                _kw_b = {kw.lower() for kw in (_nb.keywords or []) if isinstance(kw, str) and len(kw) >= 2}
                _src_b = getattr(_nb, 'source_organ', '')
                if len(_kw_b) < 2:
                    continue
                # 复合语义相似度
                _kw_overlap = len(_kw_a & _kw_b) / max(1, min(len(_kw_a), len(_kw_b)))
                _path_sim = 0.0
                _path_parts_a = _path_a.strip('/').split('/')
                _path_parts_b = _path_b.strip('/').split('/')
                if _path_a == _path_b:
                    _path_sim = 1.0
                elif _path_parts_a and _path_parts_b and _path_parts_a[0] == _path_parts_b[0]:
                    _path_sim = 0.5
                _src_sim = 1.0 if _src_a == _src_b else 0.0
                _semantic_sim = _kw_overlap * 0.6 + _path_sim * 0.3 + _src_sim * 0.1
                if _semantic_sim >= 0.65:
                    if not _m292_edge_ok(_nb.node_id):
                        continue
                    if _nb.node_id not in (_na.linked_nodes or []):
                        if not _na.linked_nodes:
                            _na.linked_nodes = []
                        _na.linked_nodes.append(_nb.node_id)
                        _na.add_semantic_relation(_nb.node_id, "semantic_similarity",
                                                  round(_semantic_sim, 3), "liver_semantic")
                        _semantic_count += 1
                        _association_count += 1
            if _semantic_count >= _semantic_quota:
                break
        # ===== ★v25.0新增：维度5——代码调用关联 =====
        _code_learner = getattr(self, '_code_learner', None)
        if _code_learner:
            try:
                _edges = _code_learner.get_call_graph_edges()
                # 只处理 /自我理解/代码 路径下的节点，避免污染其他领域
                _code_nodes = [
                    n for n in _scan_batch
                    if getattr(n, 'space_path', '').startswith('/自我理解/代码')
                ]
                # 构建方法名到节点的映射
                _method_node_map = {}
                for _cn in _code_nodes:
                    _cn_val = str(_cn.value) if _cn.value else ""
                    # 尝试从 value 中提取器官和方法名
                    _organ_match = re.search(r'\[自我理解·(\w+)\.(\w+)\]', _cn_val)
                    if _organ_match:
                        _organ = _organ_match.group(1)
                        _method = _organ_match.group(2)
                        _method_node_map[f"{_organ}.{_method}"] = _cn
                    else:
                        # 回退：从 keywords 中匹配
                        _kws = _cn.keywords or []
                        for _kw in _kws:
                            if _kw.startswith("Pulse") and "." in _kw:
                                _method_node_map[_kw] = _cn
                                break

                _call_edges_added = 0
                for _edge in _edges[:100]:  # 限制每轮处理100条边
                    if _call_edges_added >= 50 or _association_count >= _MAX_ASSOCIATIONS:
                        break
                    _caller_organ = _edge["caller_organ"]
                    _caller_method = _edge["caller_method"]
                    _callee = _edge["callee"]

                    _caller_key = f"{_caller_organ}.{_caller_method}"
                    _caller_node = _method_node_map.get(_caller_key)
                    if not _caller_node:
                        continue

                    # 被调用方可能是 self.method 或直接 method
                    _callee_key = ""
                    if _callee.startswith("self."):
                        _callee_key = f"{_caller_organ}.{_callee[5:]}"
                    else:
                        _callee_key = f"{_caller_organ}.{_callee}"
                    # 如果被调用方是不同器官，尝试直接匹配方法名
                    _callee_node = _method_node_map.get(_callee_key)
                    # ★主线第14批 T1.2 修复：原代码 `for _node, _key in ...items()` 把
                    #   dict.items() 的 (键, 值) 解包反了——键是字符串却绑给 _node，
                    #   值是 PulseNode 却绑给 _key，导致 `_key.endswith(...)` 在
                    #   PulseNode 上调用 → AttributeError（16 次/12h），
                    #   整个「代码调用关联」构建被静默放弃。灰度开关关闭时不走兜底。
                    if not _callee_node and getattr(
                            config, "ENABLE_LIVER_CALL_EDGE_GUARD", True):
                        # 全节点模糊匹配（键=字符串方法键，值=PulseNode）
                        for _key, _node in _method_node_map.items():
                            if isinstance(_key, str) and _key.endswith(f".{_callee}"):
                                _callee_node = _node
                                break
                    if not _callee_node or _callee_node.node_id == _caller_node.node_id:
                        continue

                    if not _m292_edge_ok(_callee_node.node_id):
                        continue
                    if _callee_node.node_id not in (_caller_node.linked_nodes or []):
                        if not _caller_node.linked_nodes:
                            _caller_node.linked_nodes = []
                        _caller_node.linked_nodes.append(_callee_node.node_id)
                        _caller_node.add_semantic_relation(
                            _callee_node.node_id, "call_dependency", 0.8, "liver_code_call")
                        _association_count += 1
                        _call_edges_added += 1

                if _call_edges_added > 0:
                    self._log(LogLevel.DEBUG,
                             f"代码调用关联: 建立{_call_edges_added}条 call_dependency 边")
            except Exception as _e:
                self._log(LogLevel.DEBUG, f"代码调用关联构建异常: {_e}")
        # ★493.292 刀C：每轮写边自校验汇总（建=实际新增关联；跳过=目标不存在/墓碑）
        self._log(LogLevel.INFO,
                 f"关联图写边自校验: 建={_association_count} 跳过={_m292_edge_skip}"
                 f"(不存在={_m292_edge_skip_missing}/墓碑={_m292_edge_skip_tomb})")
        if _association_count > 0:
            self._log(LogLevel.INFO,
                     f"知识关联图谱: 建立了{_association_count}条新关联 "
                     f"(因果+类比+层级+语义, 扫描批次[{_scan_start}:{_scan_end}]/{_total_core})")

            if _association_count >= 5:
                try:
                    from nucleus.InsightBoard import get_insight_board
                    _board = get_insight_board()
                    _board.post(
                        insight_type="knowledge_association",
                        content=f"知识关联图谱构建: 发现{_association_count}条新关联，知识网络正在变得更加紧密",
                        source_loop="知识演化闭环",
                        related_dimension="知识关联",
                        confidence=0.7,
                        keywords=["知识关联", "因果连接", "类比连接", "层级连接", "语义相似"]
                    )
                except Exception as e:
                    self._log(LogLevel.ERROR, f'异常: {e}')
    @staticmethod
    def _is_path_noise(path: str) -> bool:
        """
        判断知识路径是否为残词污染。
        检测特征：域名后缀（.com/.cn/.org）、纯数字片段、全大写短缩写路径。
        返回True表示应该跳过。
        """
        if not path:
            return False

        path_lower = path.lower()
        # 域名后缀检测
        if any(suffix in path_lower for suffix in DOMAIN_SUFFIXES):
            return True
        # 路径最后一段为纯数字或全大写短缩写
        _parts = path.rstrip('/').split('/')
        last_part = _parts[-1]
        if last_part.isdigit():
            # ★W1修复：纯数字尾段不直接判噪声——语义前缀+时间戳分桶（如
            # /成长/评估/1788085588）是合法路径，不是残词污染。
            # 仅当整个路径无语义前缀（如 /1788）或前缀全为数字时才是真噪声。
            _semantic_prefix = [_s for _s in _parts[:-1] if _s]
            if not _semantic_prefix:
                return True
            return bool(all(_s.isdigit() for _s in _semantic_prefix))
        if len(last_part) <= 5 and last_part.isupper():
            return True
        # 路径最后一段为数字+单字母混合（如 "16", "2020", "AMGx"）
        return bool(re.match(r'^\d+[a-zA-Z]?$', last_part) or re.match(r'^[a-zA-Z]\d+$', last_part))

    def _fuse_l2_to_l3(self):
        # ★主线第17批 T3/P2-63：旁路事件耗时计数起点（仅计时，不参与逻辑）
        _tap_t0 = time.perf_counter()
        l2_nodes = self._kal.query_nodes(evol_level=PulseNode.EVOL_L2, limit=10000)
        if not l2_nodes:
            return
        # 冷却检查：使用独立的融合冷却计时器，不与压缩共享
        now = time.time()
        # ★修复：清理过期的阻塞状态（超过2小时的条目自动清除）
        if hasattr(self, '_adaptive_fuse_blocked_paths') and self._adaptive_fuse_blocked_paths:
            _expired_paths = [
                _p for _p, _until in self._adaptive_fuse_blocked_paths.items()
                if now > _until + 7200  # 阻塞时间+2小时仍未重试则清除
            ]
            for _p in _expired_paths:
                del self._adaptive_fuse_blocked_paths[_p]
            if _expired_paths:
                self._log(LogLevel.DEBUG, f"融合阻塞清理: {len(_expired_paths)}个过期路径已释放")

        # ★L12修复：清理长期冷却期满的跳过路径（把「永久跳过」改为「长期冷却」，
        # 冷却期满自动恢复重试，避免自我认知路径因数据尚未积累够而永久失去融合机会）
        if hasattr(self, '_fuse_permanent_skip') and self._fuse_permanent_skip:
            _recovered = [
                _p for _p, _until in list(self._fuse_permanent_skip.items())
                if now >= _until
            ]
            for _p in _recovered:
                self._fuse_permanent_skip.pop(_p, None)
                if hasattr(self, '_fuse_fail_count'):
                    self._fuse_fail_count.pop(_p, None)
            if _recovered:
                self._log(LogLevel.INFO,
                         f"融合跳过恢复: {len(_recovered)}个路径冷却期满，恢复重试")
        fuse_cooldown = self._get_fuse_cooldown()
        # ★493.35 刀2（融合竞态修复）：原实现「先判 now-_last_fuse_time<cooldown 再 return，
        # 最后在融合循环后才写 _last_fuse_time」——检查与写不是原子的，并发两次进入
        # _fuse_l2_to_l3 都会看到旧的 _last_fuse_time 而双双通过，造成「双融合」把同组
        # L2 节点二次抽象。这里在 self._lock 下「检查+写入」合一，进入即占位，杜绝竞态。
        with self._lock:
            if now - self._last_fuse_time < fuse_cooldown:
                return
            self._last_fuse_time = now

        # ===== 新增：自适应融合独立冷却 =====
        if not hasattr(self, '_last_adaptive_fuse_time'):
            self._last_adaptive_fuse_time = 0.0
        _ADAPTIVE_FUSE_COOLDOWN = self._get_adaptive_fuse_cooldown()

        groups = self._group_by_path_prefix(l2_nodes)

        # ★第493.34批 刀2（融合风暴 L2 背压治理）：每次融合扫描开始时重置 L2 扇出预算。
        #   闸门在 _fuse_group 内对 FUSED + narrative.record 两个 L2 脉冲统一限速；
        #   预算按扫描重置，保证「一次扫描最多放行 N 个 L2 扇出单元」。
        self._fusion_l2_emit_budget = int(getattr(config, "FUSION_L2_MAX_EVENTS_PER_SWEEP", 60) or 0)
        self._fusion_l2_last_emit = 0.0

        fused_count = 0
        for prefix, nodes in groups.items():
            # ★L10修复：融合循环检查点，stop 后立即中断不再融合后续路径
            if self._stop_requested:
                break
            # 跳过纯状态记录路径和代码学习路径，这些路径的节点不适合融合
            if prefix.startswith(("/自我/状态", "/自我理解/代码")):
                continue
            if hasattr(self, '_fuse_cooldown_paths'):
                _last_fuse = self._fuse_cooldown_paths.get(prefix, 0)
                if now - _last_fuse < 1800:  # 30分钟冷却
                    continue

            l2_threshold = self._get_l2_threshold()

            # ===== 【P1-3新增】自我认知路径差异化阈值 =====
            # 自我认知相关路径的节点积累速度慢于通用路径，
            # 使用统一阈值会导致身份类知识长期无法沉淀为L3智慧节点。
            # 这些路径降低融合门槛至8条，让自我认知能正常演化。
            _self_awareness_paths = [
                '/身份/自我/', '/自我/架构/', '/知识/自主推导/', '/反思/',
            ]
            _is_self_awareness_path = any(prefix.startswith(_sp) for _sp in _self_awareness_paths)
            if _is_self_awareness_path:
                _effective_threshold = max(8, l2_threshold - 4)  # 最低8条，避免阈值过低
                # ★L12修复：连续失败过多时进入「长期冷却」（非永久跳过），冷却期满自动恢复重试
                if not hasattr(self, '_fuse_permanent_skip'):
                    self._fuse_permanent_skip = {}
                _skip_until = self._fuse_permanent_skip.get(prefix, 0.0)
                if now < _skip_until:
                    continue  # 长期冷却中，暂不尝试融合

                # 清理该路径的自适应融合阻塞状态（首次融合时）
                if hasattr(self, '_adaptive_fuse_blocked_until') and prefix in getattr(self, '_adaptive_fuse_blocked_paths', {}):
                    if not hasattr(self, '_fuse_fail_count'):
                        self._fuse_fail_count = {}
                    _fail_count = self._fuse_fail_count.get(prefix, 0)
                    if _fail_count >= 5:
                        # 连续5次失败 → 进入长期冷却（6小时），而非永久跳过
                        _SKIP_COOLDOWN = 6 * 3600
                        self._fuse_permanent_skip[prefix] = now + _SKIP_COOLDOWN
                        self._log(LogLevel.WARNING,
                                 f"自适应融合: {prefix} 连续{_fail_count}次失败，"
                                 f"进入{_SKIP_COOLDOWN / 3600:.0f}小时冷却")
                        continue
                    # ★v9.5修复：清理前必须先检查退避是否已到期。
                    # 原逻辑无条件 pop 退避 → 自我认知路径(LESSONS_LEARNED等)
                    # 退避形同虚设，每8秒硬闯失败1次、连续5次后才进6h冷却，
                    # 造成「6小时周期→5次高频失败→冷却」的死循环。
                    # 修复：退避未到期则 continue 等待，到期才清理重试，
                    # 让自我认知路径同样走指数退避（5min→10min→...）。
                    _block_until_here = self._adaptive_fuse_blocked_paths.get(prefix, 0.0)
                    if now < _block_until_here:
                        continue
                    self._adaptive_fuse_blocked_paths.pop(prefix, None)
                    self._log(LogLevel.INFO,
                             f"自我认知路径差异化: {prefix} 融合阈值降至{_effective_threshold}条，"
                             f"退避已到期，清理阻塞状态 (第{_fail_count + 1}次尝试)")
            else:
                _effective_threshold = l2_threshold
            # ===== 差异化阈值结束 =====

            should_fuse = False

            # 标准条件：数量达标
            if len(nodes) >= _effective_threshold:
                should_fuse = True
            # 自适应条件：数量接近阈值且高质量节点多
            elif len(nodes) >= _effective_threshold * 0.7:
                high_quality_count = sum(1 for n in nodes
                                        if getattr(n, 'importance', 'C') in ('S', 'A'))
                if high_quality_count >= 3:
                    # 自适应融合冷却检查
                    if now - self._last_adaptive_fuse_time < _ADAPTIVE_FUSE_COOLDOWN:
                        continue
                    # ===== 【v15.1修复】额外检查：如果上次融合失败，需要等待阻塞期结束 =====
                    # 【P1-3增强】按路径检查阻塞状态
                    _blocked_until = 0.0
                    if hasattr(self, '_adaptive_fuse_blocked_paths'):
                        _blocked_until = self._adaptive_fuse_blocked_paths.get(prefix, 0.0)
                    if _blocked_until > 0 and now < _blocked_until:
                        continue
                    # 全局阻塞标记兜底（★第80批 T3：加类型守卫，防止 _adaptive_fuse_blocked_until
                    #   非数值类型时 `now < {}` 抛 TypeError 崩溃；与 :477 型兜底一致）
                    _blocked_until_global = getattr(self, '_adaptive_fuse_blocked_until', 0.0)
                    if not isinstance(_blocked_until_global, (int, float)) or isinstance(_blocked_until_global, bool):
                        _blocked_until_global = 0.0
                    if _blocked_until <= 0 and now < _blocked_until_global:
                        continue

                    should_fuse = True
                    self._log(LogLevel.INFO,
                             f"自适应融合触发: {prefix}路径下{len(nodes)}条L2节点"
                             f"(未达标准阈值{_effective_threshold})，但包含{high_quality_count}条高重要性节点，尝试融合")

            if should_fuse:
                # ★v9.5修复：标准分支也受退避封禁约束。
                # 原问题：自适应分支(1999/2006行)有冷却/封禁检查，
                # 但标准分支(节点数达标即 should_fuse=True)完全绕过，
                # 导致《成长/评估》等路径每心跳(13.5s)重试融合、
                # 退避形同虚设（日志显示第2098次仍持续）。
                # 修复：在 should_fuse 统一处补封禁检查，无论标准/自适应
                # 分支都遵守 退避期内不重试。
                _blocked_until_fuse = 0.0
                if hasattr(self, '_adaptive_fuse_blocked_paths'):
                    _blocked_until_fuse = self._adaptive_fuse_blocked_paths.get(prefix, 0.0)
                if _blocked_until_fuse > 0 and now < _blocked_until_fuse:
                    continue
                # ===== 诊断日志：仅在首次融合该路径时输出节点详情 =====
                # ★修复：原逻辑每次融合尝试都完整输出所有节点详情，稳定运行后
                # 成为噪音大头（同一批节点每 30 分钟重复打印）。改为首次输出一次，
                # 之后不再重复，仅保留聚合统计。
                if prefix and "曈曈" in prefix:
                    if not hasattr(self, '_fuse_diagnosed_paths'):
                        self._fuse_diagnosed_paths = set()
                    if prefix not in self._fuse_diagnosed_paths:
                        self._fuse_diagnosed_paths.add(prefix)
                        self._log(LogLevel.DEBUG,
                                 f"[融合诊断] 路径={prefix}, 节点数={len(nodes)}, "
                                 f"阈值={_effective_threshold}")
                        for _n in nodes:
                            _trust = getattr(_n, 'trust_score', 50.0)
                            _path = getattr(_n, 'space_path', '/')
                            _kw_count = len(_n.keywords) if hasattr(_n, 'keywords') and _n.keywords else 0
                            _val_len = len(str(_n.value)) if _n.value else 0
                            _importance = getattr(_n, 'importance', 'C')
                            _is_noise = PulseLiver._is_path_noise(_path) if hasattr(PulseLiver, '_is_path_noise') else False
                            self._log(LogLevel.DEBUG,
                                     f"  [融合诊断] 节点={_n.node_id[:12]}..., "
                                     f"信任={_trust:.0f}, 重要性={_importance}, "
                                     f"关键词数={_kw_count}, 内容长度={_val_len}, "
                                     f"路径={'残词' if _is_noise else '正常'}={_path[:60]}")
                # ===== 诊断日志结束 =====
                _fuse_result = self._fuse_group(prefix, nodes,
                                                _min_quality_nodes=_effective_threshold)
                if _fuse_result:
                    fused_count += 1
                    # 融合成功后才更新自适应冷却时间
                    self._last_adaptive_fuse_time = now
                    # ★v17.0 Q7修复：记录路径冷却，30分钟内不再重复融合
                    if not hasattr(self, '_fuse_cooldown_paths'):
                        self._fuse_cooldown_paths = {}
                    self._fuse_cooldown_paths[prefix] = now
                else:
                    # ===== 【v15.1修复】融合失败：使用独立的冷却阻止标记替代"未来时间戳" =====
                    # ★P1修复：启动时从磁盘加载持久化的冷却状态，避免重启后重复失败刷屏
                    if not hasattr(self, '_fuse_cooldown_loaded'):
                        self._fuse_cooldown_loaded = True
                        self._load_fuse_cooldown()
                    if not hasattr(self, '_adaptive_fuse_blocked_until'):
                        self._adaptive_fuse_blocked_paths = {}
                    # ★v18.0修复：记录失败次数
                    if not hasattr(self, '_fuse_fail_count'):
                        self._fuse_fail_count = {}
                    _fail_count = self._fuse_fail_count.get(prefix, 0) + 1
                    self._fuse_fail_count[prefix] = _fail_count

                    # ★P0修复：数据指纹检测 + 指数退避，终结「低信任节点永久卡死」死循环。
                    # 根因：/成长/评估 路径 19 个节点 trust_score 全 < 40，融合永远失败，
                    # 但原逻辑固定 300 秒重试，7 小时内空转 2411 次。
                    # 修复 1：记录失败时该路径的数据指纹（节点数+质量节点数），
                    #        若数据无变化则无需重试，指数退避等待数据真正演化。
                    # 全节点口径的质量达标数（日志与停滞记录用；指纹口径见下）
                    _quality_count = sum(
                        1 for n in nodes
                        if getattr(n, 'trust_score', 50.0) >= 40.0
                    )
                    if not hasattr(self, '_fuse_fail_fingerprint'):
                        self._fuse_fail_fingerprint = {}
                    # ★377刀5-②：指纹改数**非占位符**节点（含其质量计数）。
                    #   为什么：素材入口拦生效后，占位符节点会被 `_fuse_group` 剔掉，
                    #   但若指纹仍按 `len(nodes)` 算，就会出现「素材实际变了、指纹没变」
                    #   ⇒ 364A4 的「指纹未变即封顶 6h」把路径继续钉死，改动看不见效果。
                    #   扣掉占位符后：拦截一旦生效指纹必变 ⇒ 允许重试一次；重试仍失败
                    #   （指纹已稳定）照旧封顶，不会无限重试。
                    #   注：上面 `_quality_count` 仍是**全节点**口径，只用于日志与停滞记录，
                    #   与本指纹口径不同（不同事实不同措辞，铁律166）。
                    _fingerprint = self._m377_fuse_fingerprint(nodes)
                    _prev_fingerprint = self._fuse_fail_fingerprint.get(prefix)
                    _data_unchanged = (_prev_fingerprint == _fingerprint)
                    self._fuse_fail_fingerprint[prefix] = _fingerprint

                    # 修复 2：指数退避——失败次数越多，冷却越久，封顶 6 小时。
                    #        第 1 次 5 分钟，之后每次翻倍，避免无效重试刷屏。
                    _base_block = _ADAPTIVE_FUSE_COOLDOWN * 0.5
                    # ★364刀A4：退避决策外提为纯函数 m364_fuse_backoff_plan——
                    #   ① 数据指纹已变化 ⇒ 失败计数重置（旧实现只增不减，数据演化后
                    #      仍按累计次数长时间退避 ⇒ 表现为「退避不收敛」）；
                    #   ② 指纹未变且已失败 ≥2 次 ⇒ 直接封顶，语义是「等数据演化」
                    #      而非逐级重试（旧实现指纹只影响日志措辞，不影响是否重试）。
                    _block_duration, _fail_count, _m364_reason = m364_fuse_backoff_plan(
                        _fail_count, _fingerprint, _prev_fingerprint, _base_block,
                    )
                    self._fuse_fail_count[prefix] = _fail_count

                    self._adaptive_fuse_blocked_paths[prefix] = now + _block_duration
                    self._adaptive_fuse_blocked_until = now + _block_duration
                    # ★P1修复：持久化冷却状态到磁盘，重启后恢复
                    self._save_fuse_cooldown()

                    if _m364_reason == "data_unchanged_capped":
                        # ★364刀A4：指纹未变 ⇒ 不再逐级重试，直接封顶并留痕定位
                        if not hasattr(self, "_m364_fuse_stall"):
                            self._m364_fuse_stall = {}
                        _src = Counter(str(getattr(n, "source_organ", "") or "?") for n in nodes)
                        self._m364_fuse_stall[prefix] = {
                            "nodes": len(nodes),
                            "quality": _quality_count,
                            "fail_count": _fail_count,
                            "top_source": _src.most_common(3),
                            "blocked_until": now + _block_duration,
                            "ts": now,
                        }
                        self._log(LogLevel.WARNING,
                                 f"自适应融合停滞(364A4): {prefix}路径数据指纹未变化"
                                 f"({len(nodes)}节点/{_quality_count}达标)，已连续失败{_fail_count}次，"
                                 f"退避封顶{_block_duration/60:.0f}分钟等待数据演化；"
                                 f"来源器官Top={_src.most_common(3)}")
                    elif _m364_reason == "fingerprint_changed":
                        self._log(LogLevel.WARNING,
                                 f"自适应融合失败: {prefix}路径(数据指纹已变化，失败计数重置为1)，"
                                 f"将在{_block_duration/60:.0f}分钟后重试")
                    else:
                        self._log(LogLevel.WARNING,
                                 f"自适应融合失败: {prefix}路径(第{_fail_count}次)，"
                                 f"将在{_block_duration/60:.0f}分钟后重试")
                    # ★v9.5补充：失败也更新全局自适应冷却，
                    # 避免同一调用内多路径连续失败时重复重试。
                    self._last_adaptive_fuse_time = now

        if fused_count > 0:
            self._l2_to_l3_count += fused_count
            self._last_fuse_time = time.time()
            self._log(LogLevel.INFO,
                     f"融合抽象完成: {fused_count} 组 L2→L3, "
                     f"总计 L2→L3: {self._l2_to_l3_count}")
            # ★主线第17批 T3/P2-63：旁路事件（只发布，不改变任何现有逻辑）
            tap_publish(
                "liver.memory.compress",
                payload={
                    "from_count": len(groups),
                    "to_count": fused_count,
                    "duration_ms": round((time.perf_counter() - _tap_t0) * 1000, 2),
                },
                source="PulseLiver",
                switch_attr="ENABLE_LIVER_EVENT_TAP",
            )

    def _load_fuse_cooldown(self) -> None:
        """★P1修复：从磁盘加载融合冷却状态，避免重启后重复失败刷屏。"""
        try:
            import json as _json_cd
            import os as _os_cd
            # ★PHASE14-P2-1：与 _save_fuse_cooldown 同一个 bug——
            #   os.dirname / os.isfile 均不存在（正解是 os.path.dirname /
            #   os.path.isfile），导致本方法每次都在第一行抛 AttributeError
            #   后被静默吞掉：**融合冷却状态从未被加载过**。
            #   后果链路（值得记住，这是「静默 except」的经典代价）：
            #     加载失败 → _adaptive_fuse_blocked_paths 恒为空
            #     → 重启后所有曾被熔断的路径全部重新放行
            #     → 同一批脏数据反复触发融合失败又反复重试
            #     → 「避免重启后重复失败刷屏」这个设计目标从未达成。
            _path = _os_cd.path.join(
                _os_cd.path.dirname(_os_cd.path.dirname(
                    _os_cd.path.dirname(_os_cd.path.abspath(__file__)))),
                "data", "fuse_cooldown.json"
            )
            if _os_cd.path.isfile(_path):
                with open(_path, encoding='utf-8') as _f:
                    _data = _json_cd.load(_f)
                self._adaptive_fuse_blocked_paths = _data.get("blocked_paths", {})
                self._fuse_fail_count = _data.get("fail_count", {})
                self._fuse_fail_fingerprint = _data.get("fingerprint", {})
                _now = time.time()
                _active = sum(1 for v in self._adaptive_fuse_blocked_paths.values() if v > _now)
                if _active > 0:
                    self._log(LogLevel.DEBUG,
                             f"融合冷却状态已恢复: {_active}个路径仍在冷却中")
        except Exception as _e:
            self._log(LogLevel.DEBUG, f"融合冷却状态加载失败: {_e}")

    def _save_fuse_cooldown(self) -> None:
        """★P1修复：保存融合冷却状态到磁盘。"""
        _os_cd = None  # except 块会用到，必须在 try 之前初始化
        _tmp = ""
        try:
            import json as _json_cd
            import os as _os_cd
            # ★PHASE14-P2-1（2026-09-07）：修正 os.dirname → os.path.dirname。
            #   原写法 _os_cd.dirname(...) 是**不存在的属性**：
            #   dirname 挂在 os.path 下，os 模块本身并没有这个成员。
            #   于是本方法每次执行都在第一行就抛 AttributeError，
            #   被 except 吞掉 → **融合冷却状态从未成功落盘过一次**。
            #   静态扫描报的是「非原子写」，那是第二步的问题；
            #   真实情况是**第一步就没走到**，分析方法体永远看不到这一点。
            #   （由运行时实测发现：先有 This invocation 的真实调用，才暴露出来。）
            _data_dir = _os_cd.path.join(
                _os_cd.path.dirname(_os_cd.path.dirname(
                    _os_cd.path.dirname(_os_cd.path.abspath(__file__)))),
                "data"
            )
            _os_cd.makedirs(_data_dir, exist_ok=True)
            _path = _os_cd.path.join(_data_dir, "fuse_cooldown.json")
            _data = {
                "blocked_paths": getattr(self, '_adaptive_fuse_blocked_paths', {}),
                "fail_count": getattr(self, '_fuse_fail_count', {}),
                "fingerprint": getattr(self, '_fuse_fail_fingerprint', {}),
                "saved_at": time.time(),
            }
            # ★PHASE14-P2-1（2026-09-07）：非原子写 → 原子写。
            #   原写法 `open(_path,'w')` 直接截断目标文件再逐字节写：
            #   写入期间进程被 kill / 断电 / dump 抛异常，文件就停在半截 JSON，
            #   下次启动 json.load 直接崩，或更糟——静默吞掉全部融合冷却状态，
            #   让「本应被熔断的路径」重新放行，把脏 OBSERVE 数据重新灌回知识库。
            #   改为「临时文件 + fsync + os.replace」：
            #     os.replace 在同一分区上是原子 rename，
            #     读者要么看到完整旧文件，要么看到完整新文件，不存在中间态。
            _tmp = _path + ".tmp"
            with open(_tmp, 'w', encoding='utf-8') as _f:
                _json_cd.dump(_data, _f, ensure_ascii=False, indent=2)
                _f.flush()
                _os_cd.fsync(_f.fileno())
            _os_cd.replace(_tmp, _path)
        except Exception as _e:
            self._log(LogLevel.DEBUG, f"融合冷却状态保存失败: {_e}")
            # 兜底清理：异常时临时文件可能残留，留在 data/ 下会干扰后续排错
            try:
                if _tmp and _os_cd is not None and _os_cd.path.exists(_tmp):
                    _os_cd.remove(_tmp)
            except Exception as e:
                self._log(LogLevel.ERROR, f'异常: {e}')

    def m364_fuse_stall_report(self) -> dict:
        """364 刀A4 读出口：融合停滞（数据指纹未变导致退避封顶）路径清单。

        只报告、不改行为；供运维定位「哪条路径在干等数据演化」，不再靠日志翻找。
        """
        stalls = getattr(self, "_m364_fuse_stall", {})
        counts = getattr(self, "_fuse_fail_count", {})
        fps = getattr(self, "_fuse_fail_fingerprint", {})
        blocked = getattr(self, "_adaptive_fuse_blocked_paths", {})
        return {
            "stall_paths": len(stalls),
            "stalls": dict(sorted(stalls.items(), key=lambda kv: -kv[1].get("ts", 0))[:20]),
            "fail_counts": dict(sorted(counts.items(), key=lambda kv: -kv[1])[:20]),
            "fingerprints": dict(list(fps.items())[:20]),
            "blocked_until": dict(list(blocked.items())[:20]),
        }

    # ========================================== 377刀5：占位符素材入口拦
    def _m418_safe_path_name(self, prefix: str) -> str:
        """★418刀3④：从空间路径里取一个**不含占位符**的展示名。

        规则：从最后一段往前找第一个"不是占位符"的段；全是占位符/空 ⇒ `核心智慧`。
        「是不是占位符」同时试裸段与方括号形态 —— `[器官别名]` 才是判据的命中形态，
        裸 `器官别名` 单独测是不命中的（这正是本 bug 隐蔽的原因）。
        """
        _raw = [str(_s).strip() for _s in str(prefix or "").split("/")]
        _segs = [_s for _s in _raw if _s]
        _dropped = []
        for _s in reversed(_segs):
            if self._m418_seg_is_placeholder(_s):
                _dropped.append(_s)
                continue
            if _dropped:
                self._m418_try_log(
                    LogLevel.DEBUG,
                    f"[418刀3④] 路径段含占位符，已剥除 {'/'.join(reversed(_dropped))} ⇒ 用 {_s}")
            return _s
        if _segs:
            self._m418_try_log(
                LogLevel.WARNING,
                f"[418刀3④] 空间路径全部是占位符段 {'/'.join(_segs)} ⇒ 展示名退化为「核心智慧」")
        return "核心智慧"

    def _m418_try_log(self, level, message) -> None:
        """★418刀3④：留痕**绝不允许**影响返回值。

        本方法是「占位符剥除」的降级路径 —— 剥完退化到 `核心智慧` 的那一支恰恰
        最需要兜底成功。此前直接调 `self._log()`，logger 不可用（半构造对象 /
        日志系统未就绪）时抛 `AttributeError`，整个 `_m418_safe_path_name` 崩掉，
        外层只能回落到**旧逻辑**（照抄 `prefix.split("/")[-1]`），等于修复失效。
        """
        try:
            self._log(level, message)
        except Exception as e:
            silent_exc(e, where="organs.body.PulseLiver::_m418_try_log", level="debug")

    def _m418_seg_is_placeholder(self, seg) -> bool:
        """单个路径段是否占位符（裸形态与 `[段]` 形态都试）。"""
        _s = str(seg or "").strip()
        if not _s:
            return True
        try:
            if self._m377_is_placeholder(_s):
                return True
            return bool(self._m377_is_placeholder(f"[{_s}]"))
        except Exception as e:
            silent_exc(e, where="organs.body.PulseLiver::_m418_seg_is_placeholder", level="debug")
            return False

    def _m377_is_placeholder(self, text) -> bool:
        """占位符字面量判据（★四类同源，唯一定义在 `PlaceholderSanitizer`）。

        为什么不在本文件再写一份字面量：改前这里是内联 `_ph_literal = "[器官别名]"`
        一处比对，而 `PlaceholderSanitizer.contains_placeholder_literal` 覆盖四类
        （`[器官别名]` / 以 `关联知识：。` 开头 / 以 `[归纳升华]` 开头 /
        以 `[数据流·` 开头）——两份判据必然漂移，且漂移了没人发现。

        取不到判据时**退化为旧单字面量并留痕一次**：不静默缩小判据面
        （否则「拦截变严/变松」在日志里看不出来）。
        """
        try:
            from nucleus.knowledge.PlaceholderSanitizer import (
                contains_placeholder_literal as _cpl377,
            )
            return bool(_cpl377(text))
        except Exception as _e377:
            silent_exc(_e377, where="organs.body.PulseLiver::_m377_is_placeholder", level="debug")
            if not getattr(self, "_m377_ph_warned", False):
                self._m377_ph_warned = True
                self._log(LogLevel.WARNING,
                          "[377刀5] 占位符判据不可用，退化为单字面量 '[器官别名]'"
                          "（会漏 关联知识：。 / [归纳升华] / [数据流· 三类）")
            return "[器官别名]" in str(text or "")

    def _m377_drop_placeholder_nodes(self, prefix: str,
                                     nodes: list) -> tuple[int, list]:
        """把占位符节点从融合素材里**整组剔除**，返回 `(剔除数, 保留列表)`。

        开关仍是 `KNOWLEDGE_FUSION_SKIP_PLACEHOLDER`（关掉 ⇒ 原样返回，零行为变化）。
        """
        _nodes = list(nodes or [])
        if not bool(getattr(config, "KNOWLEDGE_FUSION_SKIP_PLACEHOLDER", False)):
            return 0, _nodes
        _kept = []
        _drop = 0
        for _n in _nodes:
            if self._m377_is_placeholder(str(getattr(_n, "value", "") or "")):
                _drop += 1
                continue
            _kept.append(_n)
        if _drop:
            self._log(LogLevel.DEBUG,
                      f"[377刀5] 融合素材剔除占位符节点 {_drop} 条（路径={prefix}，剩 {len(_kept)} 条）")
        return _drop, _kept

    def _m377_fuse_fingerprint(self, nodes: list) -> tuple:
        """路径级熔断的数据指纹 = `(非占位符节点数, 其中 trust≥40 的条数)`。

        ★377刀5：扣掉占位符节点。理由见 `_fuse_l2_to_l3` 调用处注释 ——
        素材入口拦生效后素材实际变了，指纹必须能反映出来，否则 364A4 的
        「指纹未变即封顶 6h」会让改动看不见效果。
        """
        _nodes = list(nodes or [])
        _ph = 0
        _q = 0
        for _n in _nodes:
            if self._m377_is_placeholder(str(getattr(_n, "value", "") or "")):
                _ph += 1
                continue
            if getattr(_n, "trust_score", 50.0) >= 40.0:
                _q += 1
        return (len(_nodes) - _ph, _q)

    def _fusion_l2_gate_pass(self, n_events: int = 2) -> bool:
        """融合风暴 L2 限速闸门（★第493.34批 刀2）。

        对 ``_fuse_group`` 内 FUSED + narrative.record 两个 ``layer="L2"`` 扇出脉冲做统一限速。
        一次放行消耗 ``n_events`` 个预算（默认 2＝本组两条 L2 脉冲），并刷新最后放行时间戳。

        返回 True 表示允许本次 L2 扇出；False 表示被节流（预算耗尽或间隔未到，事件按丢弃处理）。
        预算在 ``_fuse_l2_to_l3`` 每次扫描开始时由 ``FUSION_L2_MAX_EVENTS_PER_SWEEP`` 重置。
        InfoField 派发核心（``info_field.publish`` / ``pulse_core.emit``）完全不动，本方法只决定
        「要不要调它」，是纯粹的旁路限速层。

        应急回滚：旋钮 ``FUSION_L2_MAX_EVENTS_PER_SWEEP <= 0`` ＝不限；
        ``FUSION_L2_MIN_INTERVAL_SEC <= 0`` ＝不节流。
        """
        _max = getattr(config, "FUSION_L2_MAX_EVENTS_PER_SWEEP", 60)
        if isinstance(_max, (int, float)) and _max > 0:
            _budget = getattr(self, "_fusion_l2_emit_budget", None)
            if _budget is None:
                _budget = int(_max)
            if _budget < n_events:
                return False
        _min_interval = getattr(config, "FUSION_L2_MIN_INTERVAL_SEC", 0.05)
        if isinstance(_min_interval, (int, float)) and _min_interval > 0:
            _last = getattr(self, "_fusion_l2_last_emit", 0.0)
            if time.time() - _last < _min_interval:
                return False
        # 放行：记账（消耗预算 + 刷新时间戳）
        if isinstance(_max, (int, float)) and _max > 0:
            self._fusion_l2_emit_budget = getattr(self, "_fusion_l2_emit_budget", int(_max)) - n_events
        self._fusion_l2_last_emit = time.time()
        return True

    def _fuse_group(self, prefix: str, nodes: list[PulseNode],
                    _min_quality_nodes: int | None = None) -> bool:
        try:
            # 如果外部没有传入阈值，使用全局默认阈值
            if _min_quality_nodes is None:
                _min_quality_nodes = self._get_l2_threshold()

            # ===== 新增: 源节点质量过滤 =====
            # 过滤掉信任度过低的L2节点（trust_score < 40 的不可信）
            quality_nodes = [n for n in nodes
                           if getattr(n, 'trust_score', 50.0) >= 40.0]
            # ★493.222C：retired_* 不参与融合（下线噪音不进入 L3 摘要）
            quality_nodes = self._m222_drop_retired(quality_nodes)

            # 过滤掉路径包含残词特征的节点
            quality_nodes = [n for n in quality_nodes
                           if not self._is_path_noise(getattr(n, 'space_path', ''))]

            # ★377刀5-①：素材**入口**拦 —— 占位符节点整组不进队列。
            #   位置必须在下面「阈值判定」之前：改前只在取样循环里比对单个字面量，
            #   那时占位符节点仍计入 `len(quality_nodes)` —— 阈值放行判定、关键词抽取、
            #   "由N条认知融合而成" 三处全被虚高；且只认 `[器官别名]` 一类，
            #   漏 `关联知识：。` / `[归纳升华]` / `[数据流·` 三类（判据见 PlaceholderSanitizer）。
            _ph_dropped, quality_nodes = self._m377_drop_placeholder_nodes(
                prefix, quality_nodes)
            if _ph_dropped and not quality_nodes:
                # 全组都是占位符 ⇒ 本路径没有可融合素材。返回 False 会进 `_fuse_l2_to_l3`
                # 的失败记账 ⇒ 交给 364A4 的路径级熔断封顶，不再每轮空转；
                # 措辞与「质量不足」明确区分（铁律166）。
                self._log(LogLevel.WARNING,
                          f"融合跳过(素材全为占位符): 剔除{_ph_dropped}条，路径={prefix}")
                return False

            # 过滤后节点数不足阈值，跳过融合
            if len(quality_nodes) < _min_quality_nodes:
                # ★W1修复：质量优先——达标数仅差 1 且含足够高质量节点时，允许以达标节点融合。
                # 根因：LESSONS_LEARNED 每组 8 个要点节点恰有 1 个低信任(trust=10)被过滤，
                # 达标 7 < 阈值 8 永远差 1，导致整组高质量节点长期无法沉淀为 L3。
                _near_threshold = len(quality_nodes) >= _min_quality_nodes - 1
                _high_quality_cnt = sum(
                    1 for n in quality_nodes
                    if getattr(n, 'importance', 'C') in ('S', 'A')
                    or getattr(n, 'trust_score', 0) >= 60
                )
                # ★W1补强：通道B——数量略少（≥阈值-2，下限3）但高质量占比极高（≥80%）的组，
                #   同样视为「全高质量值得沉淀」，避免「数据恰好差1-2条但几乎全是高质量」长期滞留。
                #   例：/自我/架构/设计文档/LESSONS_LEARNED/六 仅 6 条但 6 条全高质量(占比100%)，
                #   旧条件（7/8）卡死，此通道放行。低质组（占比<80%）仍严格拒绝。
                _high_ratio = len(quality_nodes) > 0 and (
                    _high_quality_cnt / len(quality_nodes) >= 0.8)
                _pass_b = (
                    len(quality_nodes) >= max(3, _min_quality_nodes - 2)
                    and _high_ratio and _high_quality_cnt >= 3
                )
                if ((_near_threshold and _min_quality_nodes >= 6 and _high_quality_cnt >= 3)
                        or _pass_b):
                    self._log(LogLevel.DEBUG,
                             f"融合放行(质量优先): {len(quality_nodes)}/{len(nodes)}个节点通过质量筛选, "
                             f"低于阈值{_min_quality_nodes}但含{_high_quality_cnt}条高质量节点")
                else:
                    self._log(LogLevel.DEBUG,
                             f"融合跳过(质量不足): {len(quality_nodes)}/{len(nodes)}个节点通过质量筛选, "
                             f"阈值={_min_quality_nodes}")
                    return False
            all_keywords = []
            # ===== 强制清洗所有节点的关键词（防止脏数据导致崩溃）=====
            for node in quality_nodes:
                if hasattr(node, 'keywords') and node.keywords:
                    node.keywords = [
                        str(kw) for kw in node.keywords
                        if kw is not None and len(str(kw)) >= 2
                    ]

            all_keywords = []
            for node in quality_nodes:
                all_keywords.extend(node.keywords)

            # 使用统一过滤器过滤噪音词，再用智能价值排序选核心关键词
            core_keywords = get_top_valuable_keywords(all_keywords, 5)

            # ===== 新增: 核心关键词质量兜底 =====
            # 如果选出的关键词全是英文且都不在专有名词列表中，说明这批节点质量存疑
            if core_keywords:
                has_chinese = any('\u4e00' <= c <= '\u9fff' for c in ' '.join(core_keywords))
                has_proper = any(
                    kw.isupper() or (kw[0].isupper() and len(kw) > 3)
                    for kw in core_keywords if kw.isascii()
                )
                if not has_chinese and not has_proper and len(core_keywords) <= 2:
                    self._log(LogLevel.DEBUG,
                             f"融合跳过(关键词质量低): {', '.join(core_keywords)}")
                    return False

            # ★418刀3④：路径名本身可能就是占位符（实测 `/自我理解/器官别名`）——
            #   直接拼进 `f"[{path_name}] …"` 会产出 `[器官别名] …`，被下面的守卫
            #   拦掉 ⇒ 这条融合永远不产出。生成端先剥掉占位符段。
            path_name = (self._m418_safe_path_name(prefix)
                         if _m418_safe_pn_on() else
                         (prefix.split("/")[-1] if prefix else "核心智慧"))
            if not core_keywords:
                core_keywords = [path_name if path_name else "综合"]
            kw_text = "、".join(core_keywords)

            # 新增：从源节点中提取一段实质内容作为L3摘要，避免生成纯元描述的空壳节点
            # ★第159批 上B 刀B②：L3 融合「占位符封堵」（灰度开关
            #   KNOWLEDGE_FUSION_SKIP_PLACEHOLDER，默认 False = 零行为变化）。
            #   翻 True 后：①含占位符字面量的源节点不作融合素材；②产出内容仍含
            #   占位符则该条不产出（治本：封堵融合模板扩散污染源）。
            _skip_ph = bool(getattr(config, "KNOWLEDGE_FUSION_SKIP_PLACEHOLDER", False))
            _sample_value = ""
            for _n in quality_nodes[:10]:
                _val = str(_n.value) if _n.value else ""
                # ★刀B②-①：含占位符字面量的源节点不得作为融合素材（封堵扩散源）
                # ★377刀5：判据由内联 "[器官别名]" 一类换成四类同源判据
                if _skip_ph and self._m377_is_placeholder(_val):
                    continue
                # 跳过元描述类的内部格式节点（这些节点本身就是压缩产生的无实质内容壳）
                if any(_marker in _val for _marker in ["相关知识汇总", "核心智慧结晶", "复盘认知"]):
                    continue
                if len(_val) > 40:
                    _sample_value = _val[:120]
                    break

            # ★493.223C：正文只保留一次摘要，模板后缀删除（计数移入 source_count）
            concept = self._m223_build_concept(path_name, _sample_value, kw_text)
            # ★493.230（R-229-2）：L3 先剥模板，再按剥离后的正文判 v2（与 L2 同口径）
            concept, _m229_did_l3 = strip_template_compat(concept)
            if _m229_did_l3:
                self._m229a_stripped = int(getattr(self, "_m229a_stripped", 0) or 0) + 1
            _m229_v2_l3 = self._m229_template_v2(concept)

            # ★第159批 上B 刀B②-②：融合模板「占位符存在则不产出该条」守卫（治本）。
            #   仅对含方括号占位符**字面量**生效（★红线：不得用 len>200 and
            #   startswith("我了解到") 组合——PollutionTagger 用它判污染会误伤真回答）。
            # ★377刀5：判据由内联单字面量换成 `PlaceholderSanitizer.contains_placeholder_literal`
            #   的四类同源判据（`[器官别名]` / `关联知识：。` / `[归纳升华]` / `[数据流·`）。
            if _skip_ph and self._m377_is_placeholder(concept):
                self._log(LogLevel.WARNING,
                          f"融合拦截: 产出内容含占位符字面量（四类判据），路径={prefix}，跳过L3融合")
                return False
            # ===== 用户输入污染终极防护：检测融合内容是否包含原始问题文本 =====
            _concept_lower = concept.lower()
            # ★v23.0优化：从config读取
            _user_input_markers = getattr(self, '_user_input_markers', [])
            _user_input_hits = sum(1 for _m in _user_input_markers if _m in _concept_lower)
            if _user_input_hits >= 3:
                self._log(LogLevel.WARNING,
                         f"融合拦截: 检测到原始用户输入污染(命中{_user_input_hits}个标记)，"
                         f"路径={prefix}，跳过L3融合")
                return False
            # ===== 用户输入污染终极防护结束 =====

            l3_node = PulseNode(
                value=concept,
                keywords=core_keywords,
                source_organ=self.organ_name,
                evol_level=PulseNode.EVOL_L3,
                importance=PulseNode.IMPORTANCE_S,
                abstraction=0.85,
                space_path=(prefix or "/未分类"),
            )
            # ★493.223C：新 L3 计数入字段，不再写进正文模板
            l3_node.source_count = len(quality_nodes)
            _m229_l3_clean = bool(_m229_v2_l3)
            l3_node.template_version = _m229_v2_l3
            self._log(LogLevel.INFO,
                      f"[493.223C] 新L3: source_count={len(quality_nodes)} "
                      f"v2={'是' if _m229_l3_clean else '否'} 层=L3 路径={prefix}")
            l3_node.ephemeral = False
            # 视角标记：仅统计通过质量筛选的节点
            inner_count = sum(1 for n in quality_nodes if getattr(n, 'view_mode', 'OUTER_VIEW') == 'INNER_VIEW')
            l3_node.view_mode = "INNER_VIEW" if inner_count > len(quality_nodes) / 2 else "OUTER_VIEW"
            # 信任分数：仅取质量节点的平均值
            avg_trust = sum(getattr(n, 'trust_score', 50.0) for n in quality_nodes) / max(1, len(quality_nodes))
            l3_node.trust_score = min(100.0, avg_trust + 10.0)
            l3_node.state = "locked"

            # ★相关任务(D040 A')：融合点记源——记录本 L3 由哪些 L2 来源节点融合而来
            l3_node.evidence_chain = [
                {"node_id": getattr(n, "node_id", None), "role": "source"}
                for n in quality_nodes
            ]
            # 反向登记到源桶（l2_id -> set(l3_id)），供后续矛盾归属反查（同会话内即时可见）
            _bucket = getattr(self, "_l3_src_bucket", None)
            if _bucket is None:
                _bucket = {}
                self._l3_src_bucket = _bucket
                self._l3_src_bucket_ts = 0.0
            _l3_id = l3_node.node_id
            for n in quality_nodes:
                _nid = getattr(n, "node_id", None)
                if _nid is None:
                    continue
                _bucket.setdefault(_nid, set()).add(_l3_id)

            if self.frequency_codec:
                self.frequency_codec.encode_node(l3_node)
            if self.node_pool:
                self._kal.add_node(l3_node)
            if self.knowledge_tree:
                self.knowledge_tree.register_path(prefix)

            # ★第493.34批 刀2：FUSED + narrative.record 两个 layer="L2" 扇出脉冲统一受
            #   融合风暴限速闸门约束。闸门在 ``_fusion_l2_gate_pass`` 内按「单次扫描预算 +
            #   最小间隔」放行；被节流时两条都丢弃，L3 节点仍照常落盘（不影响融合结果，
            #   只缓解 L2 队列背压）。同一 ``_fusion_l2_ok`` 决策同时管两条脉冲。
            _fusion_l2_ok = bool(self.info_field and self.pulse_core) and self._fusion_l2_gate_pass(2)
            if _fusion_l2_ok:
                fuse_pulse = self.pulse_core.emit(
                    source_organ=self.organ_name,
                    event_type=KnowledgeEvent.FUSED,
                    payload={
                        "from_level": "L2", "to_level": "L3",
                        "space_path": prefix, "node_count": len(quality_nodes),
                        "result_node_id": l3_node.node_id,
                    },
                    priority=5,
                    layer="L2"
                )
                self.info_field.publish(fuse_pulse)
            else:
                self._log(LogLevel.DEBUG,
                          f"融合L2限速: 跳过本组L2扇出(FUSED+narrative), 路径={prefix}")

            # 融合成功后触发轻微的成就感——我的知识根基又深了一层
            if self.info_field and self.pulse_core:
                self.info_field.publish(self.pulse_core.emit(
                    source_organ=self.organ_name,
                    event_type="hormones.detect",
                    target_organ="PulseHormones",
                    payload={
                        "content": f"我成功将{len(quality_nodes)}条认知融合为一条关于'{path_name}'的智慧结晶",
                        "user_name": "系统",
                        "emotion_hint": "满足",
                        "intensity_hint": min(0.5, 0.2 + len(quality_nodes) * 0.01),
                    },
                    priority=2,
                    layer="L3",
                ))

            if self.snapshot:
                self.snapshot.save()
            # ===== 新增: 逆向激活——高价值L3节点加速周围知识演化 =====
            self._reverse_activate_related_nodes(l3_node)
            # ===== 新增: 演化叙事——记录知识的生长历程 =====
            evolution_narrative = (
                f"[{path_name}] 领域知识演化: "
                f"从{len(nodes)}条L2认知节点中提炼出核心智慧。"
                f"核心概念: {kw_text}。"
            )
            # 发射演化叙事脉冲，供叙事自我记录（与 FUSED 同受融合风暴 L2 限速闸门约束）
            if _fusion_l2_ok:
                self.info_field.publish(self.pulse_core.emit(
                    source_organ=self.organ_name,
                    event_type="narrative.record",
                    target_organ="PulseNarrativeSelf",
                    payload={
                        "content": evolution_narrative,
                        "event_type": "knowledge_evolution",
                        "user_name": "系统",
                        "emotional_tone": "positive",
                    },
                    priority=3,
                    layer="L2",
                ))

            self._detect_contradictions(prefix, quality_nodes)

            # 标记源L2为已融合（包括被过滤的节点也降级，不再参与后续融合）
            for node in nodes:
                node.importance = PulseNode.IMPORTANCE_C
                node.abstraction = max(0.1, node.abstraction - 0.15)
                node.activation_count = 0  # 重置激活计数，防止_consolidate_knowledge重新提升
                if hasattr(node, "_update_checksum"):
                    node._update_checksum()
                else:
                    self._log(
                        LogLevel.DEBUG,
                        f"[493.265] 节点缺少 _update_checksum，checksum 未刷新: "
                        f"{getattr(node, 'node_id', '?')} ({type(node).__name__})")

            # 日志中标注过滤情况
            if len(quality_nodes) < len(nodes):
                self._log(LogLevel.INFO,
                         f"融合完成(含过滤): {len(quality_nodes)}/{len(nodes)}个节点 L2→L3 "
                         f"(过滤{len(nodes) - len(quality_nodes)}个低质节点)")

            return True

        except Exception as e:
            import traceback
            _tb = traceback.format_exc()
            self._log(LogLevel.ERROR, f"融合失败 ({prefix}): {e}\n{_tb[:500]}",
                    error_code=ErrorCode.EXECUTION_FAILED)
            return False

    def _detect_noise(self):
        """检测L1中的噪音节点"""
        if self.node_pool is None:
            return

        l1_nodes = self._kal.query_nodes(evol_level=PulseNode.EVOL_L1, limit=500)
        noise_nodes = []

        for node in l1_nodes:
            value_str = node.value if isinstance(node.value, str) else str(node.value)
            noise_score = 0

            if len(value_str) < 20 and len(node.keywords) < 2:
                noise_score += 3
            if node.activation_count == 0:
                noise_score += 2
            if re.match(r'^[\d\s\W]+$', value_str):
                noise_score += 2

            if noise_score >= self._noise_threshold:
                noise_nodes.append(node)

        if noise_nodes:
            self._noise_detected_count += len(noise_nodes)
            # ★知识污染治理：把噪音节点标记为 ephemeral 并降信任，避免永久占位
            for _noise in noise_nodes:
                try:
                    _noise.ephemeral = True
                    _cur_trust = getattr(_noise, 'trust_score', 10.0)
                    _noise.trust_score = max(1.0, min(20.0, _cur_trust * 0.3))
                except Exception as e:
                    self._log(LogLevel.WARNING, f"异常已忽略（需关注）: {type(e).__name__}: {e}")
            self._log(LogLevel.DEBUG,
                     f"噪音检测: 发现{len(noise_nodes)}个低价值节点，已标记 ephemeral 并降信任")

    # 矛盾对立词对（用于知识矛盾检测，提取为类常量避免每次循环重复构建）
    # [批次4·深度体检][PERF-5] 反义对提升为类常量
    _OPPOSITE_PAIRS = (
        ("是", "不是"), ("可以", "不可以"), ("能", "不能"),
        ("正确", "错误"), ("真", "假"), ("有", "没有"),
    )

    # ========== ★相关任务(D040 A')：L3 源反查桶（l2_id -> set(l3_id)） ==========
    _L3_SRC_BUCKET_TTL = 600.0      # 反查桶惰性重建 TTL（秒）
    _L3_SRC_BUCKET_CAP = 200_000     # 内存上界（熔断阈值）

    def _l3_refresh_src_bucket(self) -> dict:
        """惰性重建 L3 源反查桶：TTL 600s 复用；超 200k 条目熔断停止新增。
        桶内容 = {l2_node_id: set(l3_node_id)}，由已落盘 L3 的 evidence_chain(role=source) 反建，
        覆盖重启后内存桶丢失的场景；同一会话内由融合点增量登记补齐。
        """
        _bucket = getattr(self, "_l3_src_bucket", None)
        _ts = getattr(self, "_l3_src_bucket_ts", 0.0)
        _now = time.time()
        if _bucket is not None and (_now - _ts) < self._L3_SRC_BUCKET_TTL:
            return _bucket
        _new = {}
        if self.node_pool and self._kal:
            try:
                _l3s = self._kal.query_nodes(evol_level=PulseNode.EVOL_L3, limit=2000)
                for _l3 in _l3s:
                    _srcs = [e.get("node_id") for e in getattr(_l3, "evidence_chain", [])
                             if e.get("role") == "source" and e.get("node_id")]
                    for _sid in _srcs:
                        if len(_new) >= self._L3_SRC_BUCKET_CAP:
                            break
                        _new.setdefault(_sid, set()).add(_l3.node_id)
                    if len(_new) >= self._L3_SRC_BUCKET_CAP:
                        break
            except Exception as _e:
                self._log(LogLevel.WARNING,
                         f"T-125b 反查桶重建跳过(已忽略): {type(_e).__name__}: {_e}")
        self._l3_src_bucket = _new
        self._l3_src_bucket_ts = _now
        return _new

    # [批次4·深度体检][PERF-5] 统一 kw_a 预处理 + 引用类常量
    def _detect_contradictions(self, prefix: str, nodes: list[PulseNode]):
        """检测L2节点中是否存在矛盾节点对（含跨路径检测）"""
        if len(nodes) < 2:
            # 尝试跨路径检测：从整个节点池中获取所有L2节点
            if self.node_pool:
                all_l2 = self._kal.query_nodes(evol_level=PulseNode.EVOL_L2, limit=100)
                if len(all_l2) >= 2:
                    nodes = all_l2
                else:
                    return
            else:
                return
        # ★v19.0修复：每心跳矛盾检测数量上限，防止设计文档节点引发脉冲风暴
        _MAX_CONTRADICTIONS_PER_BEAT = 20
        if getattr(self, '_contradiction_count_this_beat', 0) >= _MAX_CONTRADICTIONS_PER_BEAT:
            return
        contradiction_pairs = []

        for i in range(len(nodes)):
            if self._stop_requested:  # ★L10补全：停止请求检查点，中断矛盾检测
                break
            node_a = nodes[i]
            # ★PERF-5修复: node_a 的关键词集合在外部循环只计算一次，
            #   不再对每对 (i,j) 重复构建 O(n^2) 的集合
            kw_a = {k.lower() for k in node_a.keywords}
            if not kw_a:
                continue
            for j in range(i + 1, len(nodes)):
                if self._stop_requested:  # ★L10补全：停止请求检查点，中断内层检测
                    break
                node_b = nodes[j]

                # ★v19.0修复：设计文档结构化节点共享大量重叠关键词，
                # 这是章节拆分后的正常现象，不应判定为知识矛盾
                _path_a = getattr(node_a, 'space_path', '')
                _path_b = getattr(node_b, 'space_path', '')
                if (_path_a.startswith('/自我/架构/设计文档') and
                    _path_b.startswith('/自我/架构/设计文档')):
                    continue

                kw_b = {k.lower() for k in node_b.keywords}
                if not kw_b:
                    continue

                overlap = len(kw_a & kw_b) / min(len(kw_a), len(kw_b))
                if overlap < 0.6:
                    continue

                val_a = node_a.value if isinstance(node_a.value, str) else str(node_a.value)
                val_b = node_b.value if isinstance(node_b.value, str) else str(node_b.value)

                # ★2026-09-07 阶段二：opposition 判定抽到 ContradictionDetector.has_opposition
                #   （词对仍用 self._OPPOSITE_PAIRS 6 对，行为与原来逐字等价）
                from nucleus.reasoning.ContradictionDetector import (
                    ContradictionDetector,
                )
                has_opposition = ContradictionDetector.has_opposition(
                    val_a, val_b, pairs=self._OPPOSITE_PAIRS)

                if has_opposition:
                    self._contradiction_count_this_beat = getattr(self, '_contradiction_count_this_beat', 0) + 1
                    if self._contradiction_count_this_beat > _MAX_CONTRADICTIONS_PER_BEAT * 2:
                        break
                    # ★P2-5补全：回写推导冲突计数，让 L3 降级机制（should_downgrade_l3）真正可触发。
                    # 此前 conflict_count 恒为 0，规则5「三次推导冲突可降级」形同虚设。
                    node_a.conflict_count = getattr(node_a, 'conflict_count', 0) + 1
                    node_b.conflict_count = getattr(node_b, 'conflict_count', 0) + 1
                    # ★相关任务(D040 A')：矛盾归属——反查桶求记源 L3（只计记源 L3），
                    #   成员存活校验（97%死引用条款）+ 同对去重 + 1h 冷却闸标记（last_conflict_at）。
                    #   本批只落观测（last_conflict_at 时间戳），冲突计数执行段归 W7-B（l3_downgraded 恒 0 诚实）。
                    try:
                        _bucket = self._l3_refresh_src_bucket()
                        _a_src = _bucket.get(node_a.node_id)
                        _b_src = _bucket.get(node_b.node_id)
                        _src_l3 = (_a_src & _b_src) if (_a_src and _b_src) else set()
                        for _l3_id in _src_l3:
                            _l3 = self._kal.get_node(_l3_id) if self._kal else None
                            if _l3 is None or getattr(_l3, "evol_level", "") != PulseNode.EVOL_L3:
                                continue  # 97%死引用条款：池中已不存在的 L3 不计数
                            _pair_key = f"{min(node_a.node_id, node_b.node_id)}|{max(node_a.node_id, node_b.node_id)}"
                            _seen = getattr(self, "_conflict_pair_seen", None)
                            if _seen is None:
                                _seen = set()
                                self._conflict_pair_seen = _seen
                            if _pair_key in _seen:
                                continue
                            _seen.add(_pair_key)
                            _now = time.time()
                            if (_now - getattr(_l3, "last_conflict_at", 0.0)) >= 3600.0:
                                _l3.last_conflict_at = _now  # 冷却闸标记；W7-B 在此增 conflict_count
                    except Exception as _e:
                        self._log(LogLevel.WARNING,
                                 f"T-125b 矛盾归属跳过(已忽略): {type(_e).__name__}: {_e}")
                    contradiction_pairs.append({
                        "node_a_id": node_a.node_id,
                        "node_b_id": node_b.node_id,
                        "node_a_value": val_a[:100],
                        "node_b_value": val_b[:100],
                        "overlap": round(overlap, 2),
                    })

        if contradiction_pairs and self.info_field and self.pulse_core:
            self._contradiction_detected_count += 1
            self._log(LogLevel.WARNING,
                     f"矛盾检测: {prefix}路径下发现{len(contradiction_pairs)}对矛盾节点")

            for pair in contradiction_pairs[:3]:
                # v9.5: 矛盾检测脉冲标记为L2认知思考层
                contradiction_pulse = self.pulse_core.emit(
                    source_organ=self.organ_name,
                    event_type=KnowledgeEvent.RAW,
                    payload={
                        "content": f"知识矛盾: {_clip_at_sentence(pair['node_a_value'], 50)} vs {_clip_at_sentence(pair['node_b_value'], 50)}",
                        "source_organ": self.organ_name,
                        "trigger_reason": "contradiction_detection",
                        "node_a_id": pair["node_a_id"],
                        "node_b_id": pair["node_b_id"],
                        "overlap": pair["overlap"],
                    },
                    priority=4,
                    layer="L2"
                )
                self.info_field.publish(contradiction_pulse)
    def _check_instinct_deep_learn(self):
        """
        从追问中学习：当L4本能被频繁追问但缺乏高质量L3节点支撑时，
        从本能的子概念中提取具体可探索的主题，通过内在世界的反思机制来充实知识根基。
        
        L4本能是内化的认知框架，不需要外部搜索引擎验证。
        "求真""向善""迭代""自律"是哲学层面的底层原则，
        真正支撑本能的是对子概念的深入理解和内在推理，而非网络搜索结果。
        """
        if self.node_pool is None or not hasattr(self.node_pool, 'get_instincts'):
            return

        # 深度学习冷却机制
        if not hasattr(self, '_deep_learn_cooldown'):
            self._deep_learn_cooldown: dict[str, float] = {}

        now = time.time()
        DEEP_LEARN_COOLDOWN = 7200  # 每个本能冷却2小时
        instincts = self._kal.get_instincts()
        if not instincts:
            return

        # 获取所有L3节点（包含种子和融合产生的）
        l3_nodes = self._kal.query_nodes(evol_level=PulseNode.EVOL_L3, limit=50)

        # 检查每个本能是否缺乏支撑
        for instinct in instincts:
            if self._stop_requested:  # ★L10补全：停止请求检查点
                break
            instinct_kw = instinct.keywords if hasattr(instinct, 'keywords') and instinct.keywords else []
            if not instinct_kw:
                continue

            # 统计与此本能相关的L3节点数量
            related_l3 = []
            for node in l3_nodes:
                node_kw = node.keywords if hasattr(node, 'keywords') and node.keywords else []
                if node_kw:
                    overlap = len(set(instinct_kw) & set(node_kw))
                    if overlap >= 1:
                        related_l3.append(node)

            instinct_name = instinct_kw[0] if instinct_kw else "未知"

            # 冷却检查
            last_learn_time = self._deep_learn_cooldown.get(instinct_name, 0)
            if now - last_learn_time < DEEP_LEARN_COOLDOWN:
                continue
            self._deep_learn_cooldown[instinct_name] = now

            # 如果相关L3节点太少（<=1），说明这个本能缺乏知识支撑
            if len(related_l3) <= 1:
                # 从本能子概念中提取具体的探索主题（排除本能关键词本身）
                sub_concepts = [kw for kw in instinct_kw
                               if kw != instinct_name and len(kw) >= 2]

                if sub_concepts:
                    # 取前2个子概念作为探索方向
                    explore_topics = sub_concepts[:2]
                    explore_topic_str = "、".join(explore_topics)
                    growth_topic = f"深入理解{explore_topic_str}——内化'{instinct_name}'本能"

                    self._log(LogLevel.INFO,
                             f"本能知识缺口: '{instinct_name}' 缺乏L3节点支撑 "
                             f"(相关L3={len(related_l3)}个)，"
                             f"触发子概念探索: {explore_topic_str}")

                    # 发射成长需求脉冲，让内在世界通过反思来充实知识根基
                    if self.info_field and self.pulse_core:
                        self.info_field.publish(self.pulse_core.emit(
                            source_organ=self.organ_name,
                            event_type="growth.need_detected",
                            target_organ="PulseSubconscious",
                            payload={
                                "milestone": "本能知识深化",
                                "gaps": [{
                                    "metric": f"instinct_{instinct_name}",
                                    "current": len(related_l3),
                                    "target": 3
                                }],
                                "suggestion": f"通过内在反思和深度思考，"
                                             f"围绕'{explore_topic_str}'深化对'{instinct_name}'的理解",
                                "current_level": {
                                    "instinct": instinct_name,
                                    "sub_concepts": explore_topics,
                                    "related_l3_count": len(related_l3),
                                },
                                "growth_topic": growth_topic,
                            },
                            priority=5,
                            layer="L3"
                        ))

                    # 改为触发内在反思——L4本能子概念不适合外部搜索，应通过内在沉思深化理解
                    self.info_field.publish(self.pulse_core.emit(
                        source_organ=self.organ_name,
                        event_type="growth.need_detected",
                        target_organ="PulseSubconscious",
                        payload={
                            "milestone": "本能子概念反思",
                            "gaps": [{
                                "metric": f"instinct_{instinct_name}_sub",
                                "current": 0,
                                "target": 1
                            }],
                            "suggestion": f"通过内在沉思，深化对'{explore_topic_str}'的理解，内化'{instinct_name}'本能",
                            "current_level": {
                                "instinct": instinct_name,
                                "sub_concepts": explore_topics,
                            },
                            "growth_topic": f"内化'{instinct_name}'本能——反思{explore_topic_str}",
                        },
                        priority=5,
                        layer="L3"
                    ))
                else:
                    # 没有子概念，使用本能关键词触发内在反思
                    self._log(LogLevel.INFO,
                             f"本能知识缺口: '{instinct_name}' 无子概念可用，"
                             f"触发内在反思")
                    if self.info_field and self.pulse_core:
                        self.info_field.publish(self.pulse_core.emit(
                            source_organ=self.organ_name,
                            event_type="growth.need_detected",
                            target_organ="PulseSubconscious",
                            payload={
                                "milestone": "本能内化反思",
                                "gaps": [{
                                    "metric": f"instinct_{instinct_name}",
                                    "current": len(related_l3),
                                    "target": 3
                                }],
                                "suggestion": f"通过内在沉思，"
                                             f"围绕'{instinct_name}'的本质进行深度反思",
                                "current_level": {
                                    "instinct": instinct_name,
                                    "related_l3_count": len(related_l3),
                                },
                                "growth_topic": f"内化'{instinct_name}'本能——通过反思和实践",
                            },
                            priority=5,
                            layer="L3"
                        ))

                # 只处理第一个缺口，避免同时触发太多任务
                return
    def _check_instinct_upgrade(self):
        """检查是否有L3节点满足本能升级条件"""
        if self.node_pool is None:
            return

        l3_nodes = self._kal.query_nodes(evol_level=PulseNode.EVOL_L3, limit=50)

        for node in l3_nodes:
            if self._stop_requested:  # ★L10补全：停止请求检查点
                break
            if node.instinct:
                # 已经是本能，检查是否需要降级
                self._check_instinct_downgrade(node)
                continue

            if self._can_upgrade_to_instinct(node):
                self._perform_instinct_upgrade(node)
                return  # 每次只升级一个

    # [批次4·深度体检][CHAIN-5] 删除不可达分支与重复 elif
    def _can_upgrade_to_instinct(self, node: PulseNode) -> bool:
        """检查一个L3节点是否满足本能升级条件"""
        try:
            import config
            cfg = getattr(config, 'INSTINCT', {})
        except Exception as _e177:
            silent_exc(_e177, where="organs/body/PulseLiver.py::_can_upgrade_to_instinct.3920", level="debug")
            cfg = {}

        # 条件1：创建时间 ≥ 30天冷却期
        cooldown_days = cfg.get("cooldown_days", 30)
        age_days = (time.time() - node.created_at) / 86400.0
        if age_days < cooldown_days:
            return False

        # 条件2：来源不能是双腿（网络来源）
        if node.source_organ == "双腿":
            return False

        # 条件3：激活次数 ≥ 10次
        min_activations = cfg.get("min_activations", 10)
        if node.activation_count < min_activations:
            return False

        # 条件4：抽象度 ≥ 0.7
        min_abstraction = cfg.get("min_abstraction", 0.7)
        if node.abstraction < min_abstraction:
            return False

        # 条件5：当前本能总数 < 20条
        max_count = cfg.get("max_count", 20)
        # ★CHAIN-5修复: 移除不可达的 if/pass + 重复 elif（原条件5“本能总数<上限”从未在此被评估）
        if self._kal.get_instinct_count >= max_count:
            return False

        # 条件6：跨领域引用数 ≥ min_cross_domains
        min_cross_domains = cfg.get("min_cross_domains", 3)
        if min_cross_domains > 0:
            actual_domains = self._count_cross_domain_references(node)
            if actual_domains < min_cross_domains:
                return False

        # 条件7：与已有本能无重复（关键词重叠率<60%）
        if self.node_pool and hasattr(self.node_pool, 'get_instincts'):
            instincts = self._kal.get_instincts()
            for inst in instincts:
                if inst.keywords and node.keywords:
                    kw_a = {k.lower() for k in node.keywords}
                    kw_b = {k.lower() for k in inst.keywords}
                    if kw_a and kw_b:
                        overlap = len(kw_a & kw_b) / min(len(kw_a), len(kw_b))
                        if overlap >= cfg.get("keyword_overlap_threshold", 0.6):
                            return False

        return True

    def _count_cross_domain_references(self, node: PulseNode) -> int:
        """
        统计一个L3节点被多少个不同的知识树根路径引用。
        
        跨领域引用数 = 该节点的关键词出现在多少个不同的一级路径下。
        自身所在的路径也算一个领域。
        
        Args:
            node: 候选L3节点
            
        Returns:
            不同根路径的数量
        """
        if self.node_pool is None:
            return 0

        # 提取候选节点的关键词（转小写集合）
        node_kw = set()
        if hasattr(node, 'keywords') and node.keywords:
            for kw in node.keywords:
                if isinstance(kw, str) and len(kw) >= 2:
                    node_kw.add(kw.lower())

        if not node_kw:
            return 0

        # 获取候选节点自身的根路径
        node_path = getattr(node, 'space_path', '/')
        node_root = '/' + node_path.strip('/').split('/')[0] if node_path and node_path != '/' else '/'
        domain_roots = {node_root}

        # 查询所有L2和L3节点，检查关键词重叠
        all_relevant = []
        l3_nodes = self._kal.query_nodes(evol_level="L3", limit=100)
        l2_nodes = self._kal.query_nodes(evol_level="L2", limit=200)
        all_relevant = l3_nodes + l2_nodes

        for other in all_relevant:
            if other.node_id == node.node_id:
                continue

            other_path = getattr(other, 'space_path', '/')
            other_root = '/' + other_path.strip('/').split('/')[0] if other_path and other_path != '/' else '/'

            # 已统计过的根路径跳过
            if other_root in domain_roots:
                continue

            # 检查关键词是否有重叠
            other_kw = set()
            if hasattr(other, 'keywords') and other.keywords:
                for kw in other.keywords:
                    if isinstance(kw, str) and len(kw) >= 2:
                        other_kw.add(kw.lower())

            if node_kw & other_kw:
                domain_roots.add(other_root)

        return len(domain_roots)

    def _perform_instinct_upgrade(self, node: PulseNode):
        """执行本能升级"""
        if self.node_pool and hasattr(self.node_pool, 'upgrade_to_instinct'):
            success = self._kal.upgrade_to_instinct(node)
            if success:
                self._instinct_upgrade_count += 1
                self._log(LogLevel.INFO, f"本能升级: {preview_text(node.value, 60)}")

                if self.info_field and self.pulse_core:
                    self.info_field.publish(self.pulse_core.emit(
                        source_organ=self.organ_name,
                        event_type="instinct.upgraded",
                        target_organ="PulseMetricsCollector",
                        payload={
                            "node_id": node.node_id,
                            "value_preview": str(node.value)[:100],
                            "keywords": node.keywords,
                        },
                        priority=5,
                        layer="L2"
                    ))

                # 本能升级是重大里程碑——触发更强的成就感
                if self.info_field and self.pulse_core:
                    self.info_field.publish(self.pulse_core.emit(
                        source_organ=self.organ_name,
                        event_type="hormones.detect",
                        target_organ="PulseHormones",
                        payload={
                            "content": f"我的认知根基又深了一层——'{str(node.value)[:40]}'已内化为本能",
                            "user_name": "系统",
                            "emotion_hint": "满足",
                            "intensity_hint": 0.6,
                        },
                        priority=3,
                        layer="L3",
                    ))

    def _check_instinct_downgrade(self, node: PulseNode):
        """检查本能节点是否需要降级"""
        try:
            import config
            cfg = getattr(config, 'INSTINCT', {})
        except Exception as _e177:
            silent_exc(_e177, where="organs/body/PulseLiver.py::_check_instinct_downgrade.4073", level="debug")
            cfg = {}

        idle_days = cfg.get("downgrade_idle_days", 90)
        days_since_last_use = (time.time() - node.instinct_last_use) / 86400.0

        if days_since_last_use >= idle_days:
            if self.node_pool and hasattr(self.node_pool, 'downgrade_instinct'):
                self._kal.downgrade_instinct(node)
                self._instinct_downgrade_count += 1
                self._log(LogLevel.INFO, f"本能降级: {preview_text(node.value, 60)} (闲置{days_since_last_use:.0f}天)")

    # ★398刀4：预埋未接 —— 全仓 0 调用点（398 实测 64 def / 0 引用）。
    #   场共振阶段（PHASE19+）再接线；在那之前不要当它是已生效的场感知能力。
    def on_field_oscillation(self, frequency: float, amplitude: float, phase: float, field_strength: float):
        pass

    def get_stats(self) -> dict[str, Any]:
        return {
            "organ": self.organ_name,
            "l1_to_l2_count": self._l1_to_l2_count,
            "l2_to_l3_count": self._l2_to_l3_count,
            "reflection_compress_count": self._reflection_compress_count,
            "noise_detected_count": self._noise_detected_count,
            "contradiction_detected_count": self._contradiction_detected_count,
            "last_optimize_time": self._last_optimize_time,
            "instinct_upgrade_count": self._instinct_upgrade_count,
            "instinct_downgrade_count": self._instinct_downgrade_count,
            "consolidation_count": self._consolidation_count,
            "resource": self._resource_stats(),  # ★往期批次 相关任务：资源看门狗快照
        }
    def _on_status_request(self) -> dict[str, Any]:
        return self.get_stats()

    # ========== ★F2 冷却状态持久化 ==========
    def get_state_snapshot(self) -> dict[str, Any]:
        """
        导出需随快照持久化的冷却计时器状态。
        ★F2：融合/压缩冷却时间戳原本是纯内存变量，重启归零会导致
        「失败路径冷却」失效，重启后立即重试形成风暴。此处导出，
        由 main.py 在保存快照时经 merge_organ_extra_state 写入。
        """
        return {
            "last_optimize_time": self._last_optimize_time,
            "last_fuse_time": self._last_fuse_time,
            "last_snapshot_save_time": self._last_snapshot_save_time,
        }

    def load_state_snapshot(self, state: dict[str, Any]):
        """
        ★F2：从快照恢复冷却计时器。仅当快照值更新（更晚）时才恢复，
        避免异常脏数据把冷却时间戳「拨回过去」导致冷却失效。
        """
        if not isinstance(state, dict):
            return
        try:
            _last_opt = float(state.get("last_optimize_time", 0.0) or 0.0)
            _last_fuse = float(state.get("last_fuse_time", 0.0) or 0.0)
            _last_snap = float(state.get("last_snapshot_save_time", 0.0) or 0.0)
        except (TypeError, ValueError) as e:
            silent_exc(e, "organs/body/PulseLiver.py:3622:状态时间字段解析异常", level="warning")
            return
        self._last_optimize_time = max(self._last_optimize_time, _last_opt)
        self._last_fuse_time = max(self._last_fuse_time, _last_fuse)
        self._last_snapshot_save_time = max(self._last_snapshot_save_time, _last_snap)


    def _m70_kal_get_node(self, node_id):
        """★T4.3 实际调用点：优先 KAL，失败回退 node_pool 直连。

        ★443刀3：取法顺序改为与 420/L02 的 `_m420_kal_entry()` 一致 ——
        **`self._kal`（`set_node_pool()` 构造，pool 一定对）→ `get_kal()` 全局单例 → 直连**。

        为什么要改（T0 实测，不是推断）：全仓**没有任何** `get_kal(node_pool=...)`
        调用，全局单例的 `_node_pool` 恒为 None ⇒ `get_kal().get_node()` 恒返回 None
        ⇒ 本方法**永远走直连回退**，"KAL 优先"只是字面存在。
        而 `self._kal` 是 `set_node_pool()` 里 new 出来的，pool 一定对。
        """
        if not self._m70_kal_callsites_on():
            return self._m70_direct_get_node(node_id)
        _entries = []
        _self_kal = getattr(self, "_kal", None)
        if _self_kal is not None:
            _entries.append(_self_kal)
        try:
            from nucleus.knowledge_access_layer import get_kal
            _entries.append(get_kal())
        except Exception as e:
            self._log(LogLevel.WARNING, f"[肝] KAL获取节点异常，回退直连node_pool: {type(e).__name__}: {e}")
        for _k in _entries:
            try:
                _r = _k.get_node(node_id)
            except Exception as e:
                silent_exc(e, where="organs.body.PulseLiver::_m70_kal_get_node", level="debug")
                continue
            if _r is not None:
                return _r
        return self._m70_direct_get_node(node_id)

    def _m70_kal_node_count(self):
        """★T4.3 实际调用点：节点统计（KAL 优先 + 回退）。"""
        try:
            from nucleus.knowledge_access_layer import get_kal
            _r = get_kal().get_node_count()
            if _r:
                return _r
        except Exception as e:
            self._log(LogLevel.WARNING, f"[肝] KAL节点统计异常: {type(e).__name__}: {e}")
        try:
            _pool = getattr(self, "node_pool", None)
            if _pool is not None:
                return len(getattr(_pool, "_hot", {}) or {}) + \
                    len(getattr(_pool, "_warm", {}) or {}) + \
                    len(getattr(_pool, "_cold", {}) or {})
        except Exception as e:
            self._log(LogLevel.WARNING, f"[肝] 节点池统计异常: {type(e).__name__}: {e}")
        return 0

    def _m70_direct_get_node(self, node_id):
        """回退路径：直连 node_pool。"""
        try:
            _pool = getattr(self, "node_pool", None)
            if _pool is not None:
                return _pool.get(node_id)
        except Exception as e:
            self._log(LogLevel.WARNING, f"[肝] 直连获取节点异常: {type(e).__name__}: {e}")
        return None

    def _m70_kal_callsites_on(self) -> bool:
        try:
            import config as _c
            return bool(getattr(_c, "ENABLE_KAL_CALL_SITES", True))
        except Exception as e:
            silent_exc(e, where="organs.body.PulseLiver::_m70_kal_callsites_on L3677", level="debug")
            return True

# ========== 自测 ==========

# ★插件化阶段1：器官注册表声明（供 organ_loader.scan_organs_directory 扫描发现）
ORGAN_META = {
    "name": "肝",
    "class_name": "PulseLiver",
    "attr_name": "liver",
    "system": "body",
    "always_online": True,
    "feature_flag": None,
    "extra_deps": {
        "node_pool": "node_pool",
        "knowledge_tree": "knowledge_tree",
        "frequency_codec": "frequency_codec",
        "resonance_engine": "resonance_engine",
    },
    "post_wiring": [
        {"target": "snapshot", "setter": "set_snapshot"},
        {"target": "reasoning_pool", "setter": "set_reasoning_pool"},
        {"target": "代码学习", "setter": "set_code_learner"},
    ],
}

# _m69_t4_kal_liver
# _m70_t4_kal_liver
