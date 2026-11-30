# -*- coding: utf-8 -*-
"""
ReasoningExperienceIndexer.py —— 推理经验索引器

版本: v10 PulseNet
设计: 路灯、小林、星轨
日期: 2026年9月11日

职责: 推理经验的索引与检索
机制: 基于ReasoningExperienceIndexer类实现，包含10个核心方法
定位: 记忆推理层
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from typing import Any

from nucleus._silent_except import silent_exc
from nucleus.mnemosyne.ReasoningExperience import get_reasoning_experience

import logging
logger = logging.getLogger("nucleus.reasoning.ReasoningExperienceIndexer")


def _exc_site(exc: BaseException) -> str:
    """取异常**抛出点**的 `文件:行号 in 函数`（取 traceback 最后一帧）。

    ★为什么不用 `exc.__traceback__` 只打类型：405 刀2 的任务是"确认到底走到
    哪一步抛了"。只看异常类型分不出「是 exp.record 内部的 json.dump 炸了」
    还是「是 ReasoningExperience.record 自己的相似度计算炸了」—— 具体到
    文件名+行号，重启后 24h 的日志才能自证。
    取不到 traceback 时返回 `<no-tb>`，绝不因为**记录异常**而再抛一次。
    """
    try:
        import traceback as _tb
        _frames = _tb.extract_tb(exc.__traceback__)
        if not _frames:
            return "<no-tb>"
        _last = _frames[-1]
        return "%s:%s in %s()" % (
            os.path.basename(str(_last.filename)), _last.lineno,
            str(_last.name or "?"))
    except Exception as _e:
        silent_exc(_e, where="ReasoningExperienceIndexer::_exc_site", level="debug")
        return "<unavailable>"

# ★第232批 刀2：旁路哨兵窗口（成功增量计数达此值即核一次蒸馏滞后，连续两窗>0 即告警）
_SENTINEL_WINDOW = 50
# ★第245批 刀1：哨兵确认窗数默认（连续多少窗缺口>0 即告警）；刀2 读取函数带 config 回退
_SENTINEL_CONSEC_DEFAULT = 2


# ★第245批 刀2：config 正整型读取（零发明，同款 utils/pulse_tracer._cfg_positive_int 模式）
#   惰性 import config（避免导入期 IO）；键缺失/布尔/非 int/<=0 -> 回退 default（绝不抛，无 try/except）。
def _cfg_positive_int(name, default):
    """读 config 正整型配置；键缺失/布尔/非 int/<=0 -> 回退 default。"""
    import config
    _v = getattr(config, name, default)
    if isinstance(_v, bool) or not isinstance(_v, int):
        return default
    return _v if _v > 0 else default

_lock = threading.Lock()
_indexer: ReasoningExperienceIndexer | None = None

# 节点副本路径（星轨 Q2 决策的 /推理经验/ 路径，按规则类型分三类）
PATH_CAUSAL = "/推理经验/因果/"
PATH_CONTRADICTION = "/推理经验/矛盾/"
PATH_ANALOGY = "/推理经验/类比/"

# 来源器官标记（写入节点副本的 source_organ，便于溯源）
SOURCE_ORGAN = "reasoning_experience_indexer"

# ★第164批 刀A1：补救成功 / 失败模式 路径
PATH_REMEDIATION = "/推理经验/补救成功/"
PATH_FAILURE = "/推理经验/失败模式/"

# ★第165批 刀A5：计数持久化状态文件（git-ignored 运行时状态，data/ 下）
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_STATE_PATH = os.path.join(_PROJECT_ROOT, "data", "reasoning_experience_indexer_state.json")

# ★第165批 刀A5：关键词切分（分词/去停用词），替代整句作关键词
_STOPWORDS = frozenset(
    ["的", "了", "和", "与", "及", "或", "在", "是", "我", "你", "他", "她", "它", "们", "这", "那", "有", "把", "被", "让", "给", "对", "从", "到", "以", "为", "之", "其", "此", "个", "种", "项", "条", "次", "下", "上", "中", "也", "都", "就", "还", "很", "最", "不", "没", "别", "请", "您", "我们", "你们", "他们", "这个", "那个"]
)
_TOKEN_RE = re.compile(r"[一-鿿]+|[a-zA-Z0-9_]+")

def _split_keywords(text):
    """将句子拆为关键词（CJK 整段 + 英文词，去停用词/单字噪声），最多 16 个。"""
    if not text:
        return []
    _out = []
    _seen = set()
    for _tok in _TOKEN_RE.findall(str(text)):
        _t = _tok.strip().lower()
        if not _t or _t in _STOPWORDS:
            continue
        if len(_t) == 1 and not _t.isalnum():
            continue
        if _t not in _seen:
            _seen.add(_t)
            _out.append(_t)
        if len(_out) >= 16:
            break
    return _out

class ReasoningExperienceIndexer:
    """推理经验双写索引器（规则通道层，不改 ReasoningExperience.py）。"""

    def __init__(self, reasoning_exp=None, node_pool=None,
                 vector_store=None, encode_queue=None):
        self._exp = reasoning_exp if reasoning_exp is not None else get_reasoning_experience()
        self._node_pool = node_pool
        self._store = vector_store
        self._queue = encode_queue
        self._knowledge_tree = None
        self._double_write_enabled = False
        self._records = 0          # 双写次数（验收用）
        self._nodes_written = 0    # 节点副本写入次数（本会话增量）
        self._state_lock = threading.RLock()
        # ★第164批 刀A1：补救/失败模式计数与内存索引
        self._remediation_count = 0
        # ★第232批 刀2：旁路哨兵实例变量（蒸馏滞后检测）
        self._sentinel_success = 0
        self._sentinel_distilled = 0
        self._sentinel_distilled_delegated = 0
        self._sentinel_consec = 0
        self._sentinel_cfg_logged = False   # ★第245批 刀2：哨兵配置 DEBUG 行仅首窗打一次
        self._remediation_log: list[dict[str, Any]] = []
        self._failure_modes: list[dict[str, Any]] = []
        self._failure_mode_total = 0   # 失败模式累计（本会话增量）
        # ★第165批 刀A5：累计计数基线（自 data/ 状态文件载入，重启不归零）
        self._base_remediation = 0
        self._base_nodes = 0
        self._base_failure = 0
        self._load_state()

    # ------------------------------------------------------------------
    # 依赖注入（main.py 装配时调用）
    # ------------------------------------------------------------------
    def set_dependencies(self, node_pool=None, vector_store=None,
                         encode_queue=None, knowledge_tree=None):
        """注入知识树 / 向量库 / 编码队列 / 知识树依赖（可多次调用，逐步装配）。"""
        if node_pool is not None:
            self._node_pool = node_pool
        if vector_store is not None:
            self._store = vector_store
        if encode_queue is not None:
            self._queue = encode_queue
        if knowledge_tree is not None:
            self._knowledge_tree = knowledge_tree

    def set_enabled(self, enabled: bool):
        """设置双写开关（main.py 从 config 读取后注入）。"""
        self._double_write_enabled = bool(enabled)

    @property
    def double_write_enabled(self) -> bool:
        return self._double_write_enabled

    # ------------------------------------------------------------------
    # 路径映射
    # ------------------------------------------------------------------
    @staticmethod
    def _derive_path(derivation_type: str, features: dict[str, Any] | None) -> str:
        """derivation_type + 结构特征 → 三类路径之一。

        优先级：矛盾 > 类比 > 因果（默认）。
        """
        _dt = str(derivation_type or "").lower()
        _f = features or {}
        if ("conflict" in _dt or "矛盾" in _dt or "contradict" in _dt
                or bool(_f.get("has_conflict_signal"))):
            return PATH_CONTRADICTION
        if ("analog" in _dt or "类比" in _dt or bool(_f.get("has_analogy_signal"))):
            return PATH_ANALOGY
        return PATH_CAUSAL

    @staticmethod
    def _build_node_value(question: str, derivation_type: str,
                          confidence: float, source: str) -> str:
        """节点副本的语义化文本（含推理问题 + 类型 + 置信度 + 来源，供向量检索命中）。"""
        return (f"推理经验｜问题：{question}｜推理类型：{derivation_type}"
                f"｜置信度：{confidence}｜来源：{source}")

    # ------------------------------------------------------------------
    # 双写：record_with_index
    # ------------------------------------------------------------------
    def record_with_index(self, question: str, derivation_type: str,
                          source: str = "local", confidence: float = 0.7) -> dict[str, Any]:
        """记录推理经验：先写 JSON，成功后（灰度开启时）写知识树节点副本。

        事务性：JSON 写失败（record 抛异常）则节点副本不写。
        与 JSON 版对齐：JSON 版走「已有相似经验则 update 不新增」分支时，
        节点副本也不重复写（通过对比写前后经验数判断）。

        Returns:
            {"json_written": bool, "node_written": bool, "node_id": str|None,
             "path": str|None, "error": str|None}
        """
        result: dict[str, Any] = {
            "json_written": False, "node_written": False,
            "node_id": None, "path": None, "error": None,
        }

        # ---- 1. 事务起点：写 JSON（ReasoningExperience.record）----
        try:
            _before = len(getattr(self._exp, "_experiences", []))
            self._exp.record(question, derivation_type, source=source,
                             confidence=confidence)
            _after = len(getattr(self._exp, "_experiences", []))
            result["json_written"] = True
        except Exception as _e:
            # JSON 写失败 → 事务中止，节点副本不写
            silent_exc(_e, where="nucleus/reasoning/ReasoningExperienceIndexer.py::record_with_index.218", level="warning")
            result["error"] = f"{type(_e).__name__}: {_e}"
            return result

        self._records += 1

        # ---- 2. 灰度开关关闭 → 只写 JSON，返回（零风险回退）----
        if not self._double_write_enabled:
            return result
        if self._node_pool is None:
            return result

        # ---- 3. JSON 走 update 分支（长度未增）时不重复写节点副本 ----
        #   （容量满时先淘汰后新增，长度可能不变——该边缘情况下节点副本不写，
        #    可接受：语义检索仍可通过 question 命中既有节点副本。）
        if _after <= _before:
            return result

        # ---- 4. 写知识树节点副本 ----
        try:
            _features = self._exp.extract_structural_features(question)
            _path = self._derive_path(derivation_type, _features)
            _value = self._build_node_value(question, derivation_type, confidence, source)

            from nucleus.mnemosyne.PulseNode import PulseNode
            _node = PulseNode(
                value=_value,
                keywords=[question] if question else [],
                source_organ=SOURCE_ORGAN,
                evol_level=PulseNode.EVOL_L1,
                importance=PulseNode.IMPORTANCE_B,
                space_path=_path,
            )
            _node_id = self._node_pool.add(_node)
            result["node_written"] = True
            result["node_id"] = _node_id
            result["path"] = _path
            self._nodes_written += 1

            # ---- 5. 提交语义编码（让新节点副本可被语义检索命中）----
            if self._queue is not None:
                try:
                    self._queue.submit(_node_id, _value)
                except Exception as _e:
                    # 编码入队失败不阻断主流程（节点已入知识树，对账会兜底）
                    silent_exc(_e, where="nucleus/reasoning/ReasoningExperienceIndexer.py::record_with_index.262", level="warning")
                    result["error"] = f"encode_submit_failed: {_e}"
        except Exception as _e:
            silent_exc(_e, where="nucleus/reasoning/ReasoningExperienceIndexer.py::record_with_index.265", level="warning")
            result["error"] = f"{type(_e).__name__}: {_e}"

        return result

    # ------------------------------------------------------------------
    # 双读：search_with_semantic
    # ------------------------------------------------------------------
    def search_with_semantic(self, question: str, top_k: int = 5) -> list[dict[str, Any]]:
        """读取推理经验：JSON 精确匹配 + 语义检索知识树节点，合并去重、按分降序。

        Returns:
            list[dict]，每项：
              {"derivation_type", "confidence", "source", "example_question",
               "match_type": "exact"|"semantic", "score": float}
            按 score 降序。
        """
        results: list[dict[str, Any]] = []
        _seen_questions: set[str] = set()

        # ---- 1. JSON 精确匹配（原 search，权重最高）----
        try:
            _exact = self._exp.search(question)
            if _exact:
                _eq = _exact.get("matched_example", "") or question
                results.append({
                    "derivation_type": _exact.get("derivation_type", ""),
                    "confidence": _exact.get("confidence", 0.0),
                    "source": _exact.get("source", ""),
                    "example_question": _eq,
                    "match_type": "exact",
                    "score": float(_exact.get("confidence", 0.0)),
                })
                _seen_questions.add(_eq)
        except Exception as e:
            silent_exc(e, where="nucleus.reasoning.ReasoningExperienceIndexer::search_with_semantic L200", level="debug")

        # ---- 2. 语义检索知识树 /推理经验/ 节点（需双写开启 + 有向量库）----
        if self._double_write_enabled and self._store is not None:
            try:
                _hits = self._store.search_by_text(question, top_k * 2) or []
                for _nid, _sim in _hits:
                    _node = None
                    if self._node_pool is not None:
                        _node = self._node_pool.get(_nid)
                    if _node is None:
                        continue
                    _spath = getattr(_node, "space_path", "") or ""
                    if not _spath.startswith("/推理经验/"):
                        continue   # 非推理经验节点，跳过
                    _val = getattr(_node, "value", "") or ""
                    # 去重：与 JSON 精确匹配的 question 相同则跳过
                    if _val in _seen_questions:
                        continue
                    _seen_questions.add(_val)
                    results.append({
                        "derivation_type": "",
                        "confidence": float(_sim),
                        "source": "knowledge_tree",
                        "example_question": _val[:80],
                        "match_type": "semantic",
                        "score": float(_sim),
                        "node_id": _nid,
                    })
            except Exception as e:
                silent_exc(e, where="nucleus.reasoning.ReasoningExperienceIndexer::search_with_semantic L230", level="debug")

        # ---- 3. 合并排序 ----
        results.sort(key=lambda r: r["score"], reverse=True)
        return results[:top_k]

    # ------------------------------------------------------------------
    # ------------------------------------------------------------------
    # ★第164批 刀A1：补救成功蒸馏 + 失败模式索引
    # ------------------------------------------------------------------
    def record_remediation_success(self, question: str, correct_answer: str,
                                   rule_candidate: str | None = None,
                                   confidence: float = 0.8) -> None:
        """★第164批 刀A1：LLM 补救成功路径——(问题, 正确答案) 蒸馏为 L2 节点 + 候选规则。

        仅当双写开启且 node_pool 就绪时写 L2 节点副本；JSON 经验始终记录。
        异常语义（★405刀2 起）：
          · `_exp.record()` 抛 → 打一行 WARNING（含异常位置/经验文件/计数）
            后**原样上抛**；调用方既有异常边界不变，`_remediation_count`
            照旧不 +1 —— 即**只定位，不修复**，distilled 仍然会是 0。
          · `_persist_state()` 抛 → 由它自己打 WARNING 并自吞（它本来就有
            自己的 try/except，外层收不到，可见化只能在那里做）。
          · 两步措辞不同（step=1 / step=2），日志里可直接分辨断在哪一步。
        """
        _q = str(question or "").strip()
        _a = str(correct_answer or "").strip()
        # ★405刀2：经验池的真实落盘文件（任务书要求 WARNING 带"文件名"）。
        #   `_exp` 可能是注入的替身（测试），没有 _file_path 就用 <unknown>，
        #   绝不因为取个路径把主链路弄挂。
        try:
            _exp_file = os.path.basename(
                str(getattr(self._exp, "_file_path", "") or "") ) or "<unknown>"
        except Exception as _e405p:
            silent_exc(_e405p,
                       where="ReasoningExperienceIndexer::record_remediation_success",
                       level="debug")
            _exp_file = "<unreadable>"
        # ★284批刀2：metric success 与 indexer 入口同源（灭 165 条差额）。
        #   把 metric 计数点搬进 indexer 入口之后——只要进了入口就算 success，
        #   与蒸馏（distilled / distilled_delegated）严格 1:1 同源。
        #   原 PulseCortex 分发侧的 success 埋点已移除（见 284批刀2）。
        from nucleus.LLMDependencyMetrics import record_remediation_success as _m284_rec_succ
        _m284_rec_succ(1)
        # ★第232批 刀2：旁路哨兵——双写开启时每次成功补救理应产蒸馏；空答案早返回
        #   亦在此计数（确保"成功增量"含空答案旁路），蒸馏增量滞后则两窗后告警。
        if self._double_write_enabled:
            self._sentinel_success += 1
        if not _q or not _a:
            # ★第233批 刀1.2：空答案早返回属 delegated 补救（无真产物），计入
            #   distilled_delegated 而非主 distilled，主 distilled 语义保持纯净。
            if self._double_write_enabled:
                from nucleus.LLMDependencyMetrics import record_remediation_distilled_delegated
                record_remediation_distilled_delegated(1)
                self._sentinel_distilled_delegated += 1
            self._sentinel_check_window()
            return
        # ================================================================
        # ★405刀2：distilled 异常可见化（**只定位，不修复**）
        #   生产实证：success 461 - delegated 292 = 169 次非空本应走到下面的
        #   distilled++，实际 distilled=0；同时 state 文件 remediation_count=0
        #   而 nodes_written=78 —— 说明持久化通道本身是通的，堵点在「那两行
        #   之前」。隔离环境用空池 / 生产池副本（128 条）都复现不出异常，
        #   所以本刀**不猜根因**，只把两步各自做成可分辨的观测点，让重启后
        #   24h 的日志自己说出答案。
        #   分步措辞刻意不同：step=1 由本函数打（并原样上抛，不改契约），
        #   step=2 由 _persist_state 内部打（它自己吞，外层看不见）。
        # ================================================================
        logger.debug("[405刀2] step=1 before _exp.record: q_len=%d exp_file=%s",
                     len(_q), _exp_file)
        try:
            self._exp.record(_q, "remediation_success", source="remediation",
                             confidence=float(confidence))
        except Exception as _e405:
            # 原契约「无 try/except：异常上抛给调用方」在这里**保留**：
            #   WARNING 打完立即 raise，调用方（PulseCortex）行为不变，
            #   `_remediation_count` 也照旧不会 +1 —— 这是"只定位不修复"的
            #   硬约束：偷偷吞掉会让 distilled 开始增长，那就变成修复了。
            logger.warning(
                "[405刀2] 蒸馏中断于 step=1 _exp.record: %s: %s | 异常位置=%s"
                " | 经验文件=%s | 本题累计 _remediation_count=%d"
                " | 已持久化 remediation_count=%d",
                type(_e405).__name__, _e405, _exc_site(_e405), _exp_file,
                self._remediation_count,
                self._base_remediation + self._remediation_count)
            raise
        logger.debug("[405刀2] step=1 after _exp.record: OK（经验池已写入）")
        with self._state_lock:
            logger.debug("[405刀2] step=2 before bump+_persist_state: count=%d",
                         self._remediation_count)
            self._remediation_count += 1
            self._persist_state()
            logger.debug("[405刀2] step=2 after _persist_state: count=%d"
                         "（两步全通过 ⇒ 若 distilled 仍为 0，堵点在下方"
                         " distilled 分支或 metrics 侧）", self._remediation_count)
        self._remediation_log.append({
            "question": _q, "answer": _a, "rule": rule_candidate, "ts": time.time()})
        if len(self._remediation_log) > 500:
            self._remediation_log = self._remediation_log[-300:]
        # ★第221批 刀1：蒸馏沉淀埋点 + 产物落 L2 —— 解耦 node_pool 闸门
        #   distilled 计数只由「双写开关」决定（过守护测试
        #   test_indexer_double_write_off_no_distilled：双写关闭时零调用）；
        #   节点副本写入仍受 node_pool 门控（下方保留，与 L2 落盘并存）。
        #   此解耦修复了生产态 distilled 恒为 0 的根因：main.py 已 set_enabled(True)，
        #   但 node_pool 注入时机/缺失会令原双重闸门永不进入 → 蒸馏计数卡死。
        if self._double_write_enabled:
            from nucleus.LLMDependencyMetrics import record_remediation_distilled
            record_remediation_distilled(1)
            # ★第232批 刀2：成功且已蒸馏 → 蒸馏增量+1 并核窗
            self._sentinel_distilled += 1
            self._sentinel_check_window()
            # 蒸馏产物进 SemanticCacheL2（内在模型 L2 实现载体）：
            #   问题→正确答案 的可复用校正，命中后过四闸直接返回，替代 LLM 调用。
            #   store_l2 永不抛出；L2 关闭时静默返回 False（蒸馏计数已落，不阻断主链路）。
            from nucleus.llm.semantic_cache import store_l2
            store_l2(prompt=_q, response=_a, origin="user_query")
        if self._double_write_enabled and self._node_pool is not None:
            _value = (f"补救成功｜问题：{_q}｜正确答案：{_a}"
                      + (f"｜候选规则：{rule_candidate}" if rule_candidate else ""))
            from nucleus.mnemosyne.PulseNode import PulseNode
            _node = PulseNode(
                value=_value,
                keywords=_split_keywords(_q) if _q else [],
                source_organ=SOURCE_ORGAN,
                evol_level=PulseNode.EVOL_L2,
                importance=PulseNode.IMPORTANCE_B,
                space_path=PATH_REMEDIATION,
            )
            if self._knowledge_tree is not None:
                self._knowledge_tree.register_path(PATH_REMEDIATION)
            _nid = self._node_pool.add(_node)
            with self._state_lock:
                self._nodes_written += 1
                self._persist_state()
            if self._queue is not None:
                self._queue.submit(_nid, _value)

    # ------------------------------------------------------------------
    # ★第241批 刀1（C案一刀三得）：补救答案已回执专用方法
    # ------------------------------------------------------------------
    def record_remediation_returned(self, question: str, answer: str,
                                    rule_candidate: str | None = None,
                                    confidence: float = 0.8) -> None:
        """★第241批 刀1（C案一刀三得）：补救答案已回执/交付用户——(问题, 答案) 蒸馏为 L2
        节点 + 候选规则，并埋点 remediation.returned；**不再 +1 _remediation_count**
        （灭 237批回执钩与分发侧对同一条补救成功的双记：原回执钩调 record_remediation_success
        非空答案→另 +1 _remediation_count 并产蒸馏）。

        与 record_remediation_success 的区别：
          - 不 bump _remediation_count（成功口径仍由分发侧唯一统计，灭双记）；
          - 不 bump remediation.success（避免单轮补救被记两次）；
          - 额外 bump remediation.returned（兑现率 = returned / attempt 直算）；
          - 仍产蒸馏（store_l2 + L2 节点），与成功路径沉淀机制一致。
        无 try/except：异常上抛给调用方既有异常边界（不新增静默 except 处理）。
        """
        _q = str(question or "").strip()
        _a = str(answer or "").strip()
        if not _q or not _a:
            # 空答案防御性早返回：不产蒸馏、不计数（回执侧正常非空）
            return
        self._exp.record(_q, "remediation_returned", source="remediation",
                         confidence=float(confidence))
        # ★注意：刻意不 bump _remediation_count / remediation.success（灭双记）
        self._remediation_log.append({
            "question": _q, "answer": _a, "rule": rule_candidate,
            "ts": time.time(), "kind": "returned"})
        if len(self._remediation_log) > 500:
            self._remediation_log = self._remediation_log[-300:]
        if self._double_write_enabled:
            from nucleus.LLMDependencyMetrics import record_remediation_returned as _rec_ret
            from nucleus.LLMDependencyMetrics import record_remediation_distilled
            _rec_ret(1)
            # 仍产蒸馏（store_l2 + L2 节点 + distilled 计数），与成功路径沉淀一致；
            # 但刻意不 bump _remediation_count / remediation.success（灭双记），
            # 亦不触碰旁路哨兵（哨兵只统计分发侧成功→蒸馏关系）。
            record_remediation_distilled(1)
            from nucleus.llm.semantic_cache import store_l2
            store_l2(prompt=_q, response=_a, origin="user_query")
        if self._double_write_enabled and self._node_pool is not None:
            _value = (f"补救回执｜问题：{_q}｜答案：{_a}"
                      + (f"｜候选规则：{rule_candidate}" if rule_candidate else ""))
            from nucleus.mnemosyne.PulseNode import PulseNode
            _node = PulseNode(
                value=_value,
                keywords=_split_keywords(_q) if _q else [],
                source_organ=SOURCE_ORGAN,
                evol_level=PulseNode.EVOL_L2,
                importance=PulseNode.IMPORTANCE_B,
                space_path=PATH_REMEDIATION,
            )
            if self._knowledge_tree is not None:
                self._knowledge_tree.register_path(PATH_REMEDIATION)
            _nid = self._node_pool.add(_node)
            with self._state_lock:
                self._nodes_written += 1
                self._persist_state()
            if self._queue is not None:
                self._queue.submit(_nid, _value)

    # ------------------------------------------------------------------
    # ★第232批 刀2：旁路哨兵窗口核查（蒸馏增量滞后补救成功→连续两窗告警）
    # ------------------------------------------------------------------
    def _sentinel_check_window(self) -> None:
        """双写开启下，成功增量与蒸馏增量之差>0 连续两窗即判仍有旁路（可证伪预言）。

        调用方在「成功计数+1」与「蒸馏计数+1」两处各调一次；窗口满即比对缺口，
        缺口连续两窗为正→证明仍有未蒸馏的补救成功（如空答案早返回），与"旁路已修"
        预言相悖（修复彻底后该哨兵应静默）。双写关闭时不计数，蒸馏恒0属预期。
        """
        # ★第245批 刀2+刀3：窗长/确认数读 config（守卫灵敏度非旁路探针），首窗打 DEBUG 可见性行
        _window = _cfg_positive_int("REASONING_SENTINEL_WINDOW", _SENTINEL_WINDOW)
        _consec = _cfg_positive_int("REASONING_SENTINEL_CONSEC", _SENTINEL_CONSEC_DEFAULT)
        if not self._sentinel_cfg_logged:
            self._sentinel_cfg_logged = True
            logger.debug("旁路哨兵配置 window=%s consec=%s", _window, _consec)
        if self._sentinel_success < _window:
            return
        _gap = self._sentinel_success - (self._sentinel_distilled + self._sentinel_distilled_delegated)
        if _gap > 0:
            self._sentinel_consec += 1
            if self._sentinel_consec >= _consec:
                logger.warning(
                    "ReasoningExperienceIndexer 旁路哨兵：蒸馏增量滞后补救成功 %d "
                    "(连续 %d 窗>0)，仍存未蒸馏的补救成功——疑似空答案早返回或其他旁路",
                    _gap, self._sentinel_consec)
        else:
            self._sentinel_consec = 0
        self._sentinel_success = 0
        self._sentinel_distilled = 0
        self._sentinel_distilled_delegated = 0

    def record_failure_mode(self, pattern: str, question: str | None = None,
                            context: str | None = None, confidence: float = 0.3) -> None:
        """★第164批 刀A1：记录推理失败模式，供检测器认领。

        写入 JSON 经验 + 内存索引（get_failure_modes 可查询）；双写开启时
        额外写 L1 节点副本（/推理经验/失败模式/）。无 try/except（异常上抛）。
        """
        _p = str(pattern or "").strip()
        _q = str(question or "").strip()
        if not _p and not _q:
            return
        self._exp.record(_q or _p, "failure_mode", source="remediation", confidence=float(confidence))
        self._failure_modes.append({
            "pattern": _p, "question": _q, "context": context,
            "confidence": float(confidence), "ts": time.time()})
        if len(self._failure_modes) > 500:
            self._failure_modes = self._failure_modes[-300:]
        if self._double_write_enabled and self._node_pool is not None:
            _value = f"推理失败模式｜{_p}｜问题：{_q}｜上下文：{context or ''}"
            from nucleus.mnemosyne.PulseNode import PulseNode
            _node = PulseNode(
                value=_value,
                keywords=_split_keywords(_q) if _q else _split_keywords(_p),
                source_organ=SOURCE_ORGAN,
                evol_level=PulseNode.EVOL_L1,
                importance=PulseNode.IMPORTANCE_B,
                space_path=PATH_FAILURE,
            )
            if self._knowledge_tree is not None:
                self._knowledge_tree.register_path(PATH_FAILURE)
            _nid = self._node_pool.add(_node)
            with self._state_lock:
                self._nodes_written += 1
                self._failure_mode_total += 1
                self._persist_state()
            if self._queue is not None:
                self._queue.submit(_nid, _value)

    def get_failure_modes(self, limit: int = 20) -> list[dict[str, Any]]:
        """★第164批 刀A1：返回近期失败模式（供检测器认领）。"""
        _lim = max(1, int(limit))
        return list(self._failure_modes[-_lim:])

    def get_remediation_successes(self, limit: int = 20) -> list[dict[str, Any]]:
        """★第164批 刀A1：返回近期补救成功记录（验收用）。"""
        _lim = max(1, int(limit))
        return list(self._remediation_log[-_lim:])

    def get_stats(self) -> dict[str, Any]:
        return {
            "double_write_enabled": self._double_write_enabled,
            "records": self._records,
            "nodes_written": self._base_nodes + self._nodes_written,
            "remediation_count": self._base_remediation + self._remediation_count,
            "failure_mode_count": len(self._failure_modes),
            "failure_mode_total": self._base_failure + self._failure_mode_total,
        }

    # ------------------------------------------------------------------
    # ★第165批 刀A5：计数落盘持久化（重启不归零）
    # ------------------------------------------------------------------
    def _load_state(self) -> None:
        """启动时从 data/ 状态文件载入累计计数基线（git-ignored 运行时状态）。"""
        try:
            if os.path.exists(_STATE_PATH):
                with open(_STATE_PATH, encoding='utf-8') as _f:
                    _s = json.load(_f)
                self._base_remediation = int(_s.get('remediation_count', 0) or 0)
                self._base_nodes = int(_s.get('nodes_written', 0) or 0)
                self._base_failure = int(_s.get('failure_mode_total', 0) or 0)
        except Exception as _e:
            silent_exc(_e, "nucleus.reasoning.ReasoningExperienceIndexer::_load_state", level="debug")

    def _persist_state(self) -> None:
        """原子写回累计计数（基线 + 本会话增量）。"""
        try:
            _d = os.path.dirname(_STATE_PATH)
            if _d:
                os.makedirs(_d, exist_ok=True)
            _payload = {
                "remediation_count": self._base_remediation + self._remediation_count,
                "nodes_written": self._base_nodes + self._nodes_written,
                "failure_mode_total": self._base_failure + self._failure_mode_total,
            }
            _tmp = _STATE_PATH + ".tmp"
            with open(_tmp, 'w', encoding='utf-8') as _f:
                json.dump(_payload, _f, ensure_ascii=False)
            os.replace(_tmp, _STATE_PATH)
        except Exception as _e:
            # ★405刀2：这里是**唯一**能看到本步异常的地方 —— 本方法自带
            #   try/except，外层（record_remediation_success / PulseCortex）
            #   永远看不到这个异常。任务书要求"异常从 DEBUG 升 WARNING"，
            #   在别处升是无效的：别处根本收不到。
            logger.warning(
                "[405刀2] 计数落盘中断于 step=2 _persist_state（本步自吞，"
                "不影响主链路）: %s: %s | 异常位置=%s | 目标文件=%s"
                " | 待写 remediation_count=%d",
                type(_e).__name__, _e, _exc_site(_e), _STATE_PATH,
                self._base_remediation + self._remediation_count)
            silent_exc(_e,
                       "nucleus.reasoning.ReasoningExperienceIndexer::_persist_state",
                       level="warning")

# ==================================================================
# 单例
# ==================================================================
def get_reasoning_experience_indexer() -> ReasoningExperienceIndexer:
    """获取双写索引器单例。"""
    global _indexer
    if _indexer is None:
        with _lock:
            if _indexer is None:
                _indexer = ReasoningExperienceIndexer()
    return _indexer


