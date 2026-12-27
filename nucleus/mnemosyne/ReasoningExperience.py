# -*- coding: utf-8 -*-
"""
ReasoningExperience.py —— 推理经验

版本: v10 PulseNet
设计: 路灯、小林、星轨
日期: 2026年9月11日

职责: 推理过程经验的记录与复用
机制: 基于ReasoningExperience类实现，包含10个核心方法
定位: 记忆推理层
"""
import json
import math
import os
import re
import threading
import time
from typing import Any

from nucleus._silent_except import silent_exc
from nucleus.const import LogLevel
from nucleus.data.DataAccessLayer import safe_write_json  # T-112a：复用硬化写通道
from nucleus.logging.SilentLogMixin import SilentLogMixin  # ★P0-1: 幽灵_log兜底


# ========== ★493.438 A166 P0-A：经验打分器语义修复（默认关；开关关时旧打分器逐字不变） ==========
#: 记录置信作为最终分上限时的系数：effective = min(feature_score, record_confidence × 系数)
M49438_RECORD_CONF_FACTOR = 1.0
#: failure_mode / remediation 类经验仅作内部诊断参考，禁入正常问答候选（G7 双门）
M49438_DIAGNOSTIC_TYPES = ("failure_mode",)
M49438_DIAGNOSTIC_SOURCES = ("remediation",)

# ========== ★493.462 A185 经验检索相关性门禁（默认开；False=旧检索结果） ==========
#: 判别性结构信号：只有候选经验与当前问题在这些结构位上都为 True 才算真结构匹配；
#: 不靠 length / semicolon_count / question_type_hint 或全 False 的布尔默认凑分。
A185_DISCRIMINATIVE_SIGNAL_KEYS = (
    "has_arrow_symbol",
    "has_sequence_numbering",
    "has_conflict_signal",
    "has_sample_list",
    "has_analogy_signal",
    "has_time_evolution",
    "has_meta_request",
    "has_comparison_request",
    "has_state_description",
)


def _m49438_is_diagnostic_only(exp: Any) -> bool:
    """★493.438 G7：failure_mode 或 source=remediation 均判为仅诊断参考。"""
    if not isinstance(exp, dict):
        return False
    if str(exp.get("derivation_type") or "") in M49438_DIAGNOSTIC_TYPES:
        return True
    return str(exp.get("source") or "") in M49438_DIAGNOSTIC_SOURCES


def _m49438_record_conf(exp: Any) -> float | None:
    """★493.438：读取记录时 confidence（非法/缺失返回 None，不截断为假值）。"""
    if not isinstance(exp, dict):
        return None
    _v = exp.get("confidence")
    if isinstance(_v, bool) or not isinstance(_v, (int, float)):
        return None
    _f = float(_v)
    if not math.isfinite(_f) or _f < 0.0:
        return None
    return min(1.0, _f)


# ========== ★407 刀1：代码学习 prompt 的入库闸门 ==========
# ★为什么非要有这道闸（实测依据，别再当形式主义）：
#   406/407 批实测 `data/context/reasoning_experience.json` 128 条里 **114 条（89.1%）**
#   是 `remote_api_confirmed` 型污染，其中 **97 条**的 `example_question` 就是代码学习
#   用的那条模板 prompt（`请分析以下Python方法，并返回一个JSON格式的结果…`）。
#   源头是 `organs/body/PulseLung.py` 的「回复质量高 ⇒ 记一条经验」分支：它把
#   **我们自己发出去的指令**记成"用户问题"，而那条指令既不是用户提问、也不是可复用
#   的推理经验。后果是它们恒定抢占 top1，命中后又被
#   `PulseInnerWorld._SKIP_TYPES` 整类砍掉 ⇒ 经验路由永远 0 有效产出。
#
# ★为什么闸门挂在 `record()` 而不挂在 `PulseLung.py`：
#   `record()` 是**唯一写入口**（全库所有写点都经它）。挂写点必漏 ——
#   406 刀4 的风险标签同样挂在唯一写口 `pending_write.write_pending()` 上。
#
# ★为什么判据用"模板指纹"而不是 `source`/`derivation_type`：
#   污染条的 `source` 是 `quality_feedback`（与正常条完全一样），
#   `derivation_type` 是 `remote_api_confirmed`（与"真·远程经验"同值）。
#   只有**文本形态**能把两者分开，所以识别器看文本。

#: 强指纹：命中任意一条即判为代码学习模板 prompt。
_CODE_PROMPT_STRONG = (
    "请分析以下Python方法",
    "返回一个JSON格式的结果",
)

#: 弱指纹：需**同时出现**才判（单看"方法名:"可能出现在用户正常提问里）。
_CODE_PROMPT_STRUCT = ("方法名:", "代码:", "返回格式")


def is_code_learning_prompt(text: Any) -> bool:
    """★407刀1：这条 `example_question` 是不是「代码学习模板 prompt」。

    ★为什么强指纹用"请分析以下Python方法"而不是笼统的"请分析以下"：
      "请分析以下" 会命中真实用户提问（如"请分析以下两种架构的差异"），
      而带 `Python方法` 的模板句是**框架自己生成的**，用户不会这么问。
    ★弱指纹三件套同时命中也判为污染：即便模板措辞将来改了，
      只要还带着 `方法名:/代码:/返回格式` 三段结构，就仍是同一条指令。
    """
    if not isinstance(text, str) or not text.strip():
        return False
    if any(_m in text for _m in _CODE_PROMPT_STRONG):
        return True
    return all(_m in text for _m in _CODE_PROMPT_STRUCT)


def _m407_is_clean(exp: Any) -> bool:
    """★407刀1：该条经验是否**可参与检索**（污染闸）。

    ★判据与 `nucleus.data.experience_cleanup.is_retrievable` **完全同口径**
      （`polluted is True` / `is_cleaned is False` 即拦），只是不 import 它 ——
      那套是 L3 经验池（`experience_pool.json`）的清洗模块，本类是**推理经验**库。
      等价性由 `tests/test_m407_k1_prompt_guard.py` 在真实库上**逐样本比对**守住。
    ★只拦**显式标记**的记录：未标记的记录零影响（零回归的结构性保证）。
    """
    if not isinstance(exp, dict):
        return False
    if exp.get("polluted") is True:
        return False
    if exp.get("is_cleaned") is False:
        return False
    return True


def _m452_is_non_question(question: str) -> bool:
    """★452刀8：判断这条 `example_question` 是不是**用户提问**（纯函数，可单测）。

    判据（宁少不多：漏挡一条只是多一条噪声，误挡一条会丢真经验）：
      1. 含搜索语法（`site:` / `-拼音` / `-部首` / `概念 原理`）⇒ 搜索主题；
      2. 内省/自述标记开头（内化 / 本能——反思 / 第零部分 / 长期规划领域）⇒ 系统自述；
      3. **既不以问号结尾、也不含任何疑问词** ⇒ 陈述句。
    ★刻意保留「请推导规则1→A→B」这类无问号但有祈使动词的推理题 —— 它们是真样本。
    """
    q = str(question or "").strip()
    if not q:
        return True
    for _sig in ("site:", "-拼音", "-部首", "-笔顺", "概念 原理"):
        if _sig in q:
            return True
    for _sig in ("内化", "本能——反思", "第零部分", "长期规划领域", "自主回顾"):
        if q.startswith(_sig):
            return True
    if q.endswith(("？", "?")):
        return False
    for _sig in ("请", "怎么", "如何", "为什么", "是什么", "是不是", "是否",
                 "会不会", "能不能", "多少", "几个", "吗", "哪", "谁"):
        if _sig in q:
            return False
    return True


def _m3_dedup_key(question: str, derivation_type: str) -> str:
    """★493.111 刀1（M3-1）：经验库**精确去重键**（纯函数，可单测）。

    口径：`question[:200]` 空白归一化 + 小写，`derivation_type` 同样归一化，
    `sha256` 前 16 位。

    ★为什么用 `question[:200]` 而不是完整 question：
      存量 136 条只存了 `example_question = question[:200]`（`record()` 里），
      完整问题已不可还原；用完整问题算键 ⇒ 新旧永远对不上 ⇒ 去重形同虚设。
      200 字符对「同一问题」的判定已足够。
    """
    import hashlib
    import re as _re
    _q = _re.sub(r"\s+", " ", str(question or "")[:200].strip()).lower()
    _t = _re.sub(r"\s+", " ", str(derivation_type or "").strip()).lower()
    return hashlib.sha256((_q + "\x1f" + _t).encode("utf-8")).hexdigest()[:16]


class ReasoningExperience(SilentLogMixin):
    """
    推理经验管理器。
    
    存储"问题结构特征 → 推理类型"的映射经验。
    当路由层无法确定推理类型时，在经验库中搜索相似问题结构。
    """

    def __init__(self, data_dir: str = "data/context"):
        self._data_dir = data_dir
        self._file_path = os.path.join(data_dir, "reasoning_experience.json")
        self._experiences: list[dict[str, Any]] = []
        self._save_lock = threading.RLock()  # T-112a：保存可重入锁，防止并发/递归保存互相覆盖
        self._max_experiences = 200
        # ★493.111 刀2（M3-2）：写入侧计数器（**只计数、不改任何判定分支**）。
        #   dedup_hits=刀1 精确键命中；appended=真正追加；updated=走模糊命中分支并 return；
        #   skipped_by_guard=407/452 两闸拦下的总次数。
        self._m3_dedup_hits = 0
        self._m3_appended = 0
        self._m3_updated = 0
        self._m3_skipped_by_guard = 0
        self._min_confidence = 0.5  # 最低匹配置信度

        # ★406 刀3：上一次 search() 的诊断快照（只读观测，**不参与判分**）。
        #   为什么需要它：search() 在 score < _min_confidence 时**返回 None**，
        #   把低于阈值的真实分数一起丢掉 —— 而"阈值该不该调"恰恰只能靠低分段判断。
        #   读取方：PulseInnerWorld._m406_trace_experience_route（埋点）。
        self.last_search_diagnostics: dict[str, Any] = {}

        # ★v23.0新增：特征提取缓存
        self._feature_cache: dict[str, dict[str, Any]] = {}  # question→features
        self._feature_cache_max = 100  # 最多缓存100个问题的特征
        self._feature_cache_ttl = 300  # 缓存有效期5分钟

        # ★v23.0新增：特征权重提取为类常量，便于校准
        self.FEATURE_WEIGHTS = {
            "has_sequence_numbering": 1.5,
            "has_arrow_symbol": 2.0,
            "has_state_description": 1.0,
            "has_comparison_request": 1.5,
            "has_sample_list": 1.5,
            "has_analogy_signal": 2.0,
            "has_conflict_signal": 2.0,
            "has_time_evolution": 1.5,
            "has_meta_request": 1.5,
            "semicolon_count": 0.8,  # ★v23.0新增：利用数值特征
            "length": 0.5,           # ★v23.0新增：利用长度特征
            "question_type_hint": 2.0,
        }
        self._load()
    # ========== ★407 刀1：闸门开关 ==========
    def _m407_prompt_guard_on(self) -> bool:
        """代码学习 prompt 的入库闸门开关（默认开；关 ⇒ 回到 407 前，来者不拒）。"""
        try:
            import config as _c
            return bool(getattr(_c, "EXPERIENCE_PROMPT_GUARD", True))
        except Exception as e:
            silent_exc(e, where="nucleus.mnemosyne.ReasoningExperience::_m407_prompt_guard_on", level="debug")
            return True

    def _m407_polluted_gate_on(self) -> bool:
        """污染条的检索闸门开关 —— 复用项目既有开关，不另起一套。"""
        try:
            import config as _c
            return bool(getattr(_c, "ENABLE_EXPERIENCE_CLEANUP_FILTER", True))
        except Exception as e:
            silent_exc(e, where="nucleus.mnemosyne.ReasoningExperience::_m407_polluted_gate_on", level="debug")
            return True

    def _m49438_scorer_fix_on(self) -> bool:
        """★493.438 A166：打分器语义修复总开关（默认 False；关=旧打分器逐字同基线）。"""
        try:
            import config as _c
            return bool(getattr(_c, "ENABLE_M49438_SCORER_SEMANTIC_FIX", False))
        except Exception as e:
            silent_exc(e, where="nucleus.mnemosyne.ReasoningExperience::_m49438_scorer_fix_on", level="debug")
            return False

    def _a185_relevance_gate_on(self) -> bool:
        """★493.462 A185：经验检索相关性门禁总开关（默认 True；关=旧检索结果）。"""
        try:
            import config as _c
            return bool(getattr(_c, "ENABLE_A185_EXPERIENCE_RELEVANCE_GATE", True))
        except Exception as e:
            silent_exc(e, where="nucleus.mnemosyne.ReasoningExperience::_a185_relevance_gate_on", level="debug")
            return True

    @staticmethod
    def _a185_candidate_relevant(question: str, current: dict[str, Any], exp: Any,
                                 stored: Any) -> bool:
        """候选经验是否与当前问题具有真正相关性（纯函数，可单测）。

        判据（任一成立即相关；★493.462 补正：删全量“特征向量逐键完全同构”豁免，
        全 False 同向量一律不相关，不得靠 length/semicolon/类型提示凑分）：
          1. 至少一个判别性结构信号在双方都为 True（真结构匹配）；
          2. 题干与 example_question 精确一致（同题复现命中）。
        """
        _cur = current if isinstance(current, dict) else {}
        _sto = stored if isinstance(stored, dict) else {}
        for _k in A185_DISCRIMINATIVE_SIGNAL_KEYS:
            if _cur.get(_k) is True and _sto.get(_k) is True:
                return True
        _q = str(question or "").strip()
        _eq = str(exp.get("example_question") or "").strip() if isinstance(exp, dict) else ""
        if _q and _eq and (_q == _eq or _q[:200] == _eq):
            return True
        return False

    # ========== 持久化 ==========
    def _load(self):
        """从文件加载经验库"""
        if not os.path.exists(self._file_path):
            return
        try:
            with open(self._file_path, encoding='utf-8') as f:
                data = json.load(f)
                self._experiences = data.get("experiences", [])
                if len(self._experiences) > self._max_experiences:
                    self._experiences = self._experiences[-self._max_experiences:]
        except Exception as e:
            print(f"[WARNING] ReasoningExperience.py:65: {type(e).__name__}: {e}")
            self._experiences = []

    def _save(self):
        """保存经验库到文件（原子写入，可重入锁保护）"""
        with self._save_lock:
            try:
                dir_path = os.path.dirname(self._file_path)
                if dir_path and not os.path.exists(dir_path):
                    os.makedirs(dir_path, exist_ok=True)

                data = {
                    "version": "v1.0",
                    "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "total_count": len(self._experiences),
                    "experiences": self._experiences,
                }

                # 原子写入（经安全写通道：路径锁 + 退避重试 + 唯一 tmp + 失败清理）
                if not safe_write_json(self._file_path, data):
                    self._log(LogLevel.WARNING, "reasoning_experience.json 写入失败（需关注）")
            except Exception as e:
                self._log(LogLevel.WARNING, f"异常已忽略（需关注）: {type(e).__name__}: {e}")
    # ========== 问题结构特征提取 ==========
    def extract_structural_features(self, question: str) -> dict[str, Any]:
        """
        从问题中提取结构特征（不依赖具体词汇）。
        ★v23.0优化：增加特征缓存，避免同一问题重复计算。
        """
        # ★v23.0新增：缓存检查
        _cache_key = question.strip()[:200]
        if _cache_key in self._feature_cache:
            _cached = self._feature_cache[_cache_key]
            if time.time() - _cached.get("_cached_at", 0) < self._feature_cache_ttl:
                return {k: v for k, v in _cached.items() if k != "_cached_at"}

        features = {
            "has_sequence_numbering": bool(
                re.search(r'(?:规则\s*\d+|第\s*[一二三四五六七八九十\d]+|^\s*[一二三四五六七八九十]\s*[、，,])', question, re.MULTILINE)
            ),
            "has_arrow_symbol": bool(re.search(r'(?:→|->|=>)', question)),
            "has_state_description": bool(
                re.search(r'\d+\s*(?:条|个|次|小时|分钟|点|%|分|天|周)', question)
            ),
            "has_comparison_request": bool(
                re.search(r'(?:是否|会不会|能否|请判断|是否满足|是否包含)', question)
            ),
            "has_sample_list": bool(
                re.search(r'(?:一|二|三|四|五)[、，,]\s*\S.+?(?:二|三|四|五)[、，,]\s*\S', question)
            ),
            "has_analogy_signal": bool(
                re.search(r'(?:类比|映射到|对应|维度.*映射|将.*类比)', question)
            ),
            "has_conflict_signal": bool(
                re.search(r'(?:冲突|矛盾|节点\s*[AB]|信任\s*\d+)', question)
            ),
            "has_time_evolution": bool(
                re.search(r'(?:连续.*运行|长期.*推演|演化.*推演|运行\s*\d+\s*天)', question)
            ),
            "has_meta_request": bool(
                re.search(r'(?:思考模式|认知策略|深度分析.*自己|分析.*推理.*方式)', question)
            ),
            "semicolon_count": question.count('；') + question.count(';'),
            "length": len(question),
            "question_type_hint": self._extract_question_type(question),
        }
        # ★v23.0新增：写入缓存
        if len(self._feature_cache) >= self._feature_cache_max:
            _oldest_key = min(
                self._feature_cache.keys(),
                key=lambda k: self._feature_cache[k].get("_cached_at", 0)
            )
            del self._feature_cache[_oldest_key]
        _cached_features = dict(features)
        _cached_features["_cached_at"] = time.time()
        self._feature_cache[_cache_key] = _cached_features
        return features

    def _extract_question_type(self, question: str) -> str:
        """提取疑问词类型"""
        if re.search(r'请问.*结论|请问.*推导|请问.*推理', question):
            return "conclusion_request"
        if re.search(r'请判断|是否.*满足|是否.*生成', question):
            return "judgment_request"
        if re.search(r'归纳|提炼.*规律|总结.*共同', question):
            return "induction_request"
        if re.search(r'推演|接下来|会发生|预测', question):
            return "projection_request"
        if re.search(r'复盘|回放|全流程|还原.*推导', question):
            return "replay_request"
        if re.search(r'深度分析|反思|元认知', question):
            return "meta_request"
        if re.search(r'标准化处理|冲突.*处理', question):
            return "conflict_request"
        return "general"
    # ========== 经验检索 ==========
    def search(self, question: str,
               exclude_types: "tuple[str, ...] | None" = None,
               include_diagnostic: bool = False) -> dict[str, Any] | None:
        """
        在经验库中搜索与当前问题结构最相似的历史经验。

        Args:
            question: 待匹配的问题
            exclude_types: ★407刀2 要在**打分之前**整类排除的 `derivation_type`。
                `None`（默认）= 不排除（407 前行为，向后兼容）；
                `()` = 显式不排除（调用方有意为之，与 None 等价但语义更明确）。
                ★为什么由**调用方注入**而不是在检索层硬编码 `_SKIP_TYPES`：
                  「远程经验本地不执行」是**路由侧**的决策，清单属路由知识。
                  检索层再抄一份必然漂移（两份清单各改一半 = 谁都不知道真实边界）。
                  所以检索层只负责"按给定清单过滤"，清单本身留在
                  `PulseInnerWorld._detect_experience_route` 那一处。
                ★为什么**必须在打分之前**排除而不是命中后再判：
                  命中后再判 = 先让错的赢、再宣布比赛作废 —— 打分阶段仍然被
                  这些条目污染（它们拿走 top1，真经验永远排第 2、3 名），
                  埋点里也只会看到 `hit=0`，看不出"是被类型闸挡的"。
            include_diagnostic: ★493.438：仅当开关开时生效。True 允许 failure_mode/
                remediation 类经验进入候选（内部诊断参考/库内自愈去重）；默认 False
                禁入正常问答候选（G7 双门）。

        Returns:
            {"derivation_type": str, "confidence": float, "source": str, "matched_example": str}
            如果无匹配返回None
        """
        # ★406 刀3：每次检索先复位诊断快照（异常中断时也留得下初值，不留上一轮脏数据）
        self.last_search_diagnostics = {
            "best_score": 0.0,
            "threshold": float(self._min_confidence),
            "n_experiences": len(self._experiences),
            "hit": False,
            # ★407刀1：污染闸排除条数（0 = 库里没有污染条 / 闸门关着）
            "n_excluded_polluted": 0,
            # ★407刀2：类型闸排除条数（0 = 调用方没传 exclude_types / 无该类型条目）
            "n_excluded_type": 0,
        }
        current_features = self.extract_structural_features(question)

        best_match = None
        best_score = 0.0
        # ★493.462 A185：相关性门禁用（raw_best 保留真实分数供诊断）
        _a185_gate = self._a185_relevance_gate_on()
        _a185_irrelevant = 0
        _a185_raw_best = 0.0

        # ★407刀1：污染条在**打分之前**就出局 —— 不是"命中后再砍"。
        #   实测（407 T0）：污染条恒定拿 0.88，把真经验挤到第 2、3 名；
        #   命中后再判污染等于「先让错的赢，再宣布比赛作废」。
        _m407_gate = self._m407_polluted_gate_on()
        _m407_polluted = 0
        # ★407刀2：类型闸。与污染闸同一个位置（打分之前），也同一个理由。
        #   `exclude_types=None` ⇒ 不过滤，407 前的调用点零影响。
        _m407_ex_types = tuple(exclude_types or ())
        _m407_typed = 0
        # ★493.438 A166：开关关时以下分支全部不生效（旧打分器逐字同基线）
        _m49438_fix = self._m49438_scorer_fix_on()
        _m49438_fm = 0
        for exp in self._experiences:
            if _m407_gate and not _m407_is_clean(exp):
                _m407_polluted += 1
                continue
            if _m407_ex_types and exp.get("derivation_type", "") in _m407_ex_types:
                _m407_typed += 1
                continue
            # ★493.438 G7 双门：failure_mode / remediation 禁入正常问答候选（打分之前出局）
            if _m49438_fix and not include_diagnostic and _m49438_is_diagnostic_only(exp):
                _m49438_fm += 1
                continue
            exp_features = exp.get("features", {})
            if not exp_features:
                continue

            score = self._calculate_feature_similarity(current_features, exp_features)

            # 加权：大模型确认的经验权重更高
            source = exp.get("source", "local")
            if source == "remote_api":
                score *= 1.2
            elif source == "remote_api_confirmed":
                score *= 1.5

            # 时间衰减：越近的经验越可信
            age_days = (time.time() - exp.get("timestamp", 0)) / 86400.0
            if age_days > 0:
                score *= max(0.7, 1.0 - age_days * 0.01)

            # ★493.438：记录置信参与最终分（min(结构分, 记录置信×系数)），
            #   消除检索置信与记录置信脱钩（低记录置信不再以 0.88 呈现）
            if _m49438_fix:
                _rc49438 = _m49438_record_conf(exp)
                if _rc49438 is not None:
                    _cap49438 = _rc49438 * M49438_RECORD_CONF_FACTOR
                    if score > _cap49438:
                        score = _cap49438

            # ★493.462 A185：相关性门禁 —— 无判别性结构信号匹配的候选不得判命中
            #   （raw_best 仍记真实最高分供诊断；旧行为由开关 False 恢复）
            if score > _a185_raw_best:
                _a185_raw_best = score
            if _a185_gate and not self._a185_candidate_relevant(
                    question, current_features, exp, exp_features):
                _a185_irrelevant += 1
                continue

            if score > best_score:
                best_score = score
                best_match = exp

        # ★406 刀3：把**未截断**的 best_score 落进诊断快照（命中与否都记）
        _is_hit = bool(best_match and best_score >= self._min_confidence)
        _diag_best = _a185_raw_best if _a185_gate else best_score
        self.last_search_diagnostics["best_score"] = round(float(_diag_best), 4)
        self.last_search_diagnostics["hit"] = _is_hit
        if _a185_gate and _a185_irrelevant:
            self._log(LogLevel.DEBUG,
                      f"[A185] relevance_gate blocked={_a185_irrelevant} "
                      f"n={len(self._experiences)} best_score={round(float(_diag_best), 4)}")
        # ★407刀1：污染闸的读数（排除多少条）必须与统计口径一起落盘，
        #   否则"分数掉了"与"库里少了货"两种事实分不开。
        self.last_search_diagnostics["n_excluded_polluted"] = int(_m407_polluted)
        self.last_search_diagnostics["n_excluded_type"] = int(_m407_typed)
        # ★493.438：仅开关开时登记 G7 诊断计数（关时诊断快照逐字不变）
        if _m49438_fix:
            self.last_search_diagnostics["n_excluded_failure_mode"] = int(_m49438_fm)
        # ★407刀2：候选集变化必须一行看全 —— 只报"排除类型 3 条"看不出
        #   是"库里只有 3 条这类"还是"总共 200 条里排掉 3 条"。
        _m407_left = len(self._experiences) - _m407_polluted - _m407_typed
        if _m407_polluted or _m407_typed:
            self._log(LogLevel.DEBUG,
                      f"[407刀2] 检索候选集: 总={len(self._experiences)} "
                      f"排除污染={_m407_polluted} 排除类型={_m407_typed}"
                      f"{'(' + ','.join(_m407_ex_types) + ')' if _m407_typed else ''} "
                      f"剩余={_m407_left} 参与打分")
        if _is_hit:
            return {
                "derivation_type": best_match.get("derivation_type", ""),
                "confidence": round(best_score, 2),
                "source": best_match.get("source", "unknown"),
                "matched_example": best_match.get("example_question", "")[:80],
                "features_matched": self._get_matched_features(current_features, best_match.get("features", {})),
            }

        return None

    def _calculate_feature_similarity(self, current: dict[str, Any], stored: dict[str, Any]) -> float:
        """计算两个特征集的相似度（0.0-1.0）"""
        if not stored:
            return 0.0

        total_weight = 0.0
        matched_weight = 0.0
        _m49438_fix = self._m49438_scorer_fix_on()

        # 各特征权重（使用类常量，支持统一校准）
        weights = self.FEATURE_WEIGHTS

        for feature, weight in weights.items():
            total_weight += weight
            current_val = current.get(feature)
            stored_val = stored.get(feature)

            if current_val is not None and stored_val is not None:
                # ★493.438 A166：布尔特征仅 true==true 才得分（false==false 不得分）；
                #   数值/字符串判等保持原有语义。开关关时不进此分支。
                if _m49438_fix and (isinstance(current_val, bool)
                                    or isinstance(stored_val, bool)):
                    if current_val is True and stored_val is True:
                        matched_weight += weight
                    continue
                if current_val == stored_val:
                    matched_weight += weight
                # 部分匹配
                elif isinstance(current_val, (int, float)) and isinstance(stored_val, (int, float)):
                    # 数值特征（如semicolon_count）：接近度计算
                    diff_ratio = abs(current_val - stored_val) / max(1, max(current_val, stored_val))
                    if diff_ratio < 0.3:
                        matched_weight += weight * (1 - diff_ratio)

        if total_weight == 0:
            return 0.0

        return matched_weight / total_weight

    def _get_matched_features(self, current: dict[str, Any], stored: dict[str, Any]) -> list[str]:
        """获取匹配的特征名列表（用于日志）"""
        _m49438_fix = self._m49438_scorer_fix_on()
        matched = []
        for key in current:
            if key not in stored:
                continue
            _cv = current[key]
            _sv = stored[key]
            if _m49438_fix and (isinstance(_cv, bool) or isinstance(_sv, bool)):
                if _cv is True and _sv is True:
                    matched.append(key)
                continue
            if _cv == _sv:
                matched.append(key)
        return matched[:5]

    # ========== 经验记录 ==========

    def record(self, question: str, derivation_type: str, source: str = "local",
               confidence: float = 0.7):
        """
        记录一次推理经验。
        
        Args:
            question: 用户问题
            derivation_type: 确定的推理类型（deductive/inductive/analogical...）
            source: 经验来源（local=本地推测, remote_api=大模型判断）
            confidence: 置信度
        """
        # ★407刀1：代码学习 prompt 不入经验库 —— 它占满 89% 的库容却一条可用都没有。
        #   ★452 注意：本闸门必须是 `record()` 的**第一个 if**
        #     （`tests/test_m407_k1_prompt_guard.py::test_50_gate_is_first_if_of_record`
        #      是规格断言，不是行为断言 ⇒ 452 的非提问闸只能排在它后面）。
        if self._m407_prompt_guard_on() and is_code_learning_prompt(question):
            _n = int(getattr(self, "_m407_prompt_guard_hits", 0)) + 1
            self._m407_prompt_guard_hits = _n
            self._log(LogLevel.DEBUG,
                      f"[407刀1] 代码学习 prompt 不入经验库（累计拦下 {_n} 条）: "
                      f"{str(question)[:48]!r}")
            # ★493.111 刀2：闸门拦下计数（只计数，不改判定）
            self._m3_skipped_by_guard = int(
                getattr(self, "_m3_skipped_by_guard", 0)) + 1
            return

        # ★452刀8：**非用户提问不入经验库**（紧跟 407 闸，仍在算特征之前，
        #   因此任何写点都被覆盖）。
        #   451 移交实测：有效池 15 条里 13 条 `unknown`，其中 5 条是
        #   `site:baike.baidu.com … -拼音 -部首` 的**搜索主题**、2 条是
        #   「内化"向善"本能——反思温柔」这类**内省语句**、其余是陈述句。
        #   给它们补 derivation_type 只会让它们更像"可用经验"，所以这里直接挡住。
        if _m452_is_non_question(question):
            # ★493.111 刀2：闸门拦下计数（只计数，不改判定）
            self._m3_skipped_by_guard = int(
                getattr(self, "_m3_skipped_by_guard", 0)) + 1
            return

        # ★493.111 刀2（M3-2）：`record()` 从「查重」到「append + save」**整段串行化**。
        #   病因：`_save_lock` 原本只保护 `_save()` 内部；两个线程可同时 `search` 到空、
        #   同时 `append` ⇒ 即使有刀1 的精确键，竞态下仍可能各查各的然后双写。
        #   ★复用既有 `_save_lock`（RLock，可重入）——不新起第二把锁，避免锁序死锁；
        #     `_save()` 内部的 `with self._save_lock` 原样保留（RLock 可重入）。
        #   ★锁粒度不放大到 `search()` 读路径（读侧保持无锁）。
        with self._save_lock:
            features = self.extract_structural_features(question)

            # ★493.111 刀1（M3-1）：**精确键查重**（先于模糊相似度，命中即丢弃新写）。
            #   为什么必须在 `search()` 之前：`search()` 在打分前就跳过污染条
            #   （`_m407_is_clean`），要比较的对象会被读路径自己排除；精确键直接扫全库。
            #   为什么用 `question[:200]`：见 `_m3_dedup_key` 的 docstring。
            #   ★命中后**不刷新**旧条的 timestamp/source/confidence（与下方模糊命中分支
            #     刻意不同：精确重复应直接丢弃，不应"刷新"旧条）。
            _m3_key = _m3_dedup_key(question, derivation_type)
            for _e in self._experiences:
                if not _e.get("example_question"):
                    continue
                if _m3_dedup_key(_e.get("example_question", ""),
                                 _e.get("derivation_type", "")) == _m3_key:
                    self._m3_dedup_hits = int(getattr(self, "_m3_dedup_hits", 0)) + 1
                    self._log(LogLevel.DEBUG,
                              f"[493.111刀1] 精确键命中，丢弃重复写入: {_m3_key}")
                    return

            # 检查是否已存在高度相似的经验
            # ★407刀2：这里**显式**传 `exclude_types=()`。
            #   去重是「库内自洽」判断：问的是"这条经验库里有没有同一条"，
            #   与"路由侧读不读远程条"无关。若跟着路由默认值排除远程类型，
            #   同一模板 prompt 会被重复记 N 条（因为每次去重都看不见同类）。
            # ★493.438：同理传 include_diagnostic=True —— 去重不是正常问答候选，
            #   不能因 G7 双门看不见库中已有的 failure_mode/remediation 条。
            existing = self.search(question, exclude_types=(), include_diagnostic=True)
            if existing and existing.get("confidence", 0) >= 0.85:
                # 更新已有经验的来源和置信度
                for exp in self._experiences:
                    exp_features = exp.get("features", {})
                    if self._calculate_feature_similarity(features, exp_features) >= 0.85:
                        # ★493.112 刀2（E-1）：显式括号加固可读性 —— `and` 优先级本就高于
                        #   `or`，此处**零行为变更**（改前改后真值表逐项一致）。
                        if ((source == "remote_api"
                             and exp.get("source", "") in ("local", "remote_api"))
                                or source == "remote_api_confirmed"):
                            exp["source"] = "remote_api_confirmed"
                            exp["derivation_type"] = derivation_type
                            exp["timestamp"] = time.time()
                        # ★493.111 刀2：模糊命中并 return ⇒ updated+1（只计数，不改判定）
                        self._m3_updated = int(getattr(self, "_m3_updated", 0)) + 1
                        self._save()
                        return

            # ★P0-2修复：容量保护——先预检再追加，避免新经验被截断淘汰
            # 预检容量：超出上限时先淘汰一条最旧经验，为新经验腾出空间
            if len(self._experiences) >= self._max_experiences:
                # 优先淘汰时间最久、来源为local的经验
                self._experiences.sort(
                    key=lambda e: (
                        0 if e.get("source", "") in ("remote_api", "remote_api_confirmed") else 1,
                        e.get("timestamp", 0)
                    )
                )
                # 移除最旧的一条（排序后索引0是最优先淘汰的）
                _removed = self._experiences.pop(0)

            # 新增经验（此时容量已确保有余地）
            exp = {
                "features": features,
                "derivation_type": derivation_type,
                "source": source,
                "confidence": confidence,
                "timestamp": time.time(),
                "example_question": question[:200],
            }
            self._experiences.append(exp)
            # ★493.111 刀2：真正追加成功 ⇒ appended+1（只计数，不改判定）
            self._m3_appended = int(getattr(self, "_m3_appended", 0)) + 1

            self._save()

    def get_stats(self) -> dict[str, Any]:
        """★452刀4（P0-3b）：获取经验库统计，**来源标签不进推理类型分布**。

        病因（11-04 盘面实测）：129 条里 114 条 `derivation_type=remote_api_confirmed`
        （88.4%），13 条 `unknown`，它们都是**来源/缺省标签**而不是推理类型。
        旧口径把它们和 `inductive` 一起塞进 `type_distribution`，于是自画像会输出
        「在 remote_api_confirmed 方面比较有把握」这种鬼话。

        ★`REAL_DERIVATION_TYPES` 与 `PulseInnerWorld._KNOWN_DERIVATION_TYPES`
          同源（7 类真推理算子 + 452 新增的 failure_mode）。改一处要同步另一处，
          单测 `test_real_types_与路由白名单一致` 会盯着。
        """
        sources = {}
        for exp in self._experiences:
            src = exp.get("source", "unknown")
            sources[src] = sources.get(src, 0) + 1

        types: dict = {}
        _filtered = 0
        for exp in self._experiences:
            t = str(exp.get("derivation_type", "unknown") or "unknown")
            if t not in REAL_DERIVATION_TYPES:
                _filtered += 1
                continue
            types[t] = types.get(t, 0) + 1

        return {
            "total_experiences": len(self._experiences),
            "source_distribution": sources,
            "type_distribution": types,
            # ★452刀4：被过滤掉多少条（可审计，不是静默丢弃）
            "filtered_count": _filtered,
            "real_type_count": sum(types.values()),
            "max_capacity": self._max_experiences,
            # ★493.111 刀2（M3-2）：写入侧计数器（只读观测，**不参与判定**）
            "dedup": {
                "exact_hits": int(getattr(self, "_m3_dedup_hits", 0)),
                "appended": int(getattr(self, "_m3_appended", 0)),
                "updated": int(getattr(self, "_m3_updated", 0)),
                "skipped_by_guard": int(getattr(self, "_m3_skipped_by_guard", 0)),
            },
        }

#: ★452刀4：**真推理类型**白名单（与 `PulseInnerWorld._KNOWN_DERIVATION_TYPES` 同源）。
#: `get_stats()` 只统计这些；`remote_api_confirmed` / `unknown` / `quality_feedback`
#: 之类是**来源或缺省标签**，不是推理类型，不能进自画像的"能力分布"。
#: ★改这张表必须同步改 PulseInnerWorld 的那张（单测 `test_real_types_与路由白名单一致`）。
REAL_DERIVATION_TYPES = frozenset({
    "deductive", "inductive", "analogical", "conflict_resolution",
    "multi_variable", "long_term_evolution", "meta_reflection",
    "failure_mode",
})

# 模块级单例

_reasoning_experience: ReasoningExperience | None = None
_reasoning_experience_lock = threading.Lock()

def get_reasoning_experience() -> ReasoningExperience:
    """获取ReasoningExperience单例"""
    global _reasoning_experience
    if _reasoning_experience is None:
        with _reasoning_experience_lock:
            if _reasoning_experience is None:
                _reasoning_experience = ReasoningExperience()
    return _reasoning_experience


def shutdown_reasoning_experience() -> None:
    """★P1: 复位 ReasoningExperience 单例，满足器官零状态（规则4）。"""
    global _reasoning_experience
    _inst = _reasoning_experience
    _reasoning_experience = None
    if _inst is not None:
        _sd = getattr(_inst, "shutdown", None) or getattr(_inst, "stop", None)
        if _sd is not None:
            try:
                _sd()
            except Exception as e:
                silent_exc(e, where="nucleus.mnemosyne.ReasoningExperience::shutdown_reasoning_experience L358", level="debug")
