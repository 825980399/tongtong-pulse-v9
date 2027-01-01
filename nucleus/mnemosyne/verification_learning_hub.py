# -*- coding: utf-8 -*-
"""
verification_learning_hub.py —— 验证学习中心

版本: v10 PulseNet
设计: 路灯、小林、星轨
日期: 2026年9月11日

职责: 验证结果的学习与反馈枢纽
机制: 基于VerificationLearningHub类实现，包含10个核心方法
定位: 记忆学习层
"""

import json
import os
import re
import threading
import time
from collections.abc import Callable
from typing import Any

from nucleus._silent_except import silent_exc
from nucleus.const import LogLevel
from nucleus.data.DataAccessLayer import safe_read_json
from nucleus.proc_gen import proc_gen_str as _m335_pg

# ★第87批 T-87c：验证决策校验日志的采样间隔（每 N 条不一致打 1 条 DEBUG）。
#   原实现「每次不一致都打一条」，实测单次进化轮次可产出上百条
#   （09-18~09-20 累计 1633 条），把同文件的 INFO/WARNING 淹没在 DEBUG 里。
#   改为采样后噪声下降约 99%，可观测性由「首条必打 + 累计计数」保留。
#   ≤0 表示禁用采样（回退为改造前的全量打印）。
_VL_MISMATCH_LOG_EVERY = 100
# ★493.464 A188-1：已标老条目“假设缺判据”聚合汇总阈值（每满 N 条最多 1 行 DEBUG；
#   60s 冷却防测试/启动瞬态批量同秒刷屏；生产分布下等价每 100 条 1 行）。
_M464_HYP_SUMMARY_EVERY = 100
_M464_HYP_SUMMARY_COOLDOWN_S = 60.0

# ★493.33 刀4：主账落盘条目上限。此前只在 record() 里截断 self._entries，
#   但 _save() 的合并写会把磁盘上「本实例内存没有」的条目**全部重新 append**，
#   于是被截掉的 3~4 千条下一次保存即全量复活 ⇒ 文件只增不减（实测 5899 条）。
#   现把上限施加在 _save() 合并后的最终写出集合（唯一落盘路径）。
_MAX_ENTRIES = 2000
_RECOVERY_LINKS_REL = os.path.join("data", "self_index",
                                   "ledger_recovery_links.json")



# ===== ★335批刀5（小林拍板②）：absorb 结果**持久化** =====
# 问题：吸收效果只活在内存 dict 里，重启即失（实测 applied 0→2 重启归零）。
#   "复利"如果跨不过一次重启，它就不是复利，只是一次性副作用。
# 设计：**只搬结果、不动判定** ——
#   * 落盘 `data/evolution/lesson_strategies.json`（原子写 tmp + os.replace）；
#   * 键 = `organ|tag|rule`（rule = `type::issue_type`）：同一规则在不同吸收方
#     名下**分开记账**（谁吸收的、吸收了几次，必须分得清）；
#   * `applied_total` **累加不重置** —— 跨重启续算，这是本刀的核心判据；
#   * 边界：类别白名单不扩（已裁）、absorb 四步逻辑不动、不新增调度面。
# ⚠ 口径如实说明：回调只返回**整批** applied，无法拆分到单条规则，
#   故同批的每条规则都记同一批次数 —— `applied_total` 是"批次口径累计"，
#   读它时请配合 `hit_count`（被派发次数）一起看，别当"单条规则被应用了几次"。
_M335_STRATEGY_REL = os.path.join("data", "evolution", "lesson_strategies.json")
_M335_STRATEGY_VERSION = "335.1"


def _m335_strategy_key(rule: dict) -> str:
    """规则的稳定键：`type::issue_type`（无 issue_type 时退 `type::name`）。"""
    _t = str(rule.get("type") or "unknown")
    _k = str(rule.get("issue_type") or rule.get("rule")
             or rule.get("name") or "")
    return ("%s::%s" % (_t, _k)) if _k else _t


#: 493.31 刀2：主账默认路径单一常量（原为 __init__ 默认参数字面量，无法重定向）。
#: pytest 会话期由 conftest 指到 tmp 沙箱；生产不注入 → 真实 data/。
DEFAULT_FILE_PATH = "data/verification_learning.json"


class VerificationLearningHub:
    """全框架终身学习引擎统一骨架"""

    def __init__(self, file_path: str | None = None,
                 # ★P1: 原阈值 2000 在正常运营中几乎不可达，导致蒸馏永不触发、规则永不回灌。
                 #   降为 200 使累计对比记录能周期性蒸馏并经 applier 真正作用于 QICA（闭合回灌链）。
                 #   distill_rules 仍保留「单器官≥3条 + 同概念≥2次」护栏，不会因阈值降低产生噪声规则。
                 distill_threshold: int = 200,
                 strategies_path: str | None = None):
        self._file_path = file_path if file_path is not None else DEFAULT_FILE_PATH
        # ★335批刀5：absorb 策略盘账路径（`strategies_path` 仅供隔离验证注入，
        #   生产调用方不传 ⇒ 走项目根下的默认相对路径。铁律158）
        self._m335_strategy_path: str | None = strategies_path
        self._m335_strategies: dict = {}
        self._distill_threshold = max(5, distill_threshold)  # 保留下限校验，删掉冗余的第二行
        # ★第87批 T-87c：验证决策校验日志采样计数（纯计数，不参与任何判定）。
        self._vl_mismatch_total = 0
        self._vl_mismatch_logged = 0
        self._entries: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        # ★326批刀0：一 organ **多通道**回调。结构 {organ: [(tag, callback), ...]}
        #   旧实现是单值 `dict[organ] = callback` ⇒ 后注册者静默胜出、前通道规则丢失
        #   （烛微326 §0-4 实测 WARNING×2：stomach 被两处注册，后者顶掉前者）。
        #   改列表后语义：**同 organ 同 tag = 更新（幂等）**、**不同 tag = 并存（追加）**。
        #   tag 由注册方声明（如 qica_growth / self_inspector_absorb），是"谁吸收了规则"的账名。
        self._organ_appliers: dict[str, list[tuple[str, Callable]]] = {}
        #: 分发留痕序号（每次 apply_rules +1，供日志/报表复算）
        self._applier_dispatch_seq = 0
        # ★330批刀4：**上一次跨阈消费的时刻**（= 上一轮 check_and_get_distillable 真放料的时刻）。
        #   需求源入队侧要拿它算"料龄"——料龄超过跨阈节奏（≈33 分钟）就说明这一拍读到的
        #   本就是上一轮残留，标 stale 而不是当成"刚产出的料"。
        self._last_consume_ts = 0.0
        #: 分发留痕最近一条（只读快照，供压测报告/日报取数）
        self._applier_last_dispatch: dict = {}

        self._load()
        # ★335批刀5：启动即加载策略盘账（跨重启续算的前提）。
        #   加载失败不阻断构造：宁可"这轮从空账起步"，也不让一次读盘失败
        #   把整个学习中枢拖死（失败已在 `_m335_load_strategies` 里留痕）。
        self._m335_strategies = self._m335_load_strategies()
        # ★FIX: 不在构造期自动蒸馏（此时 applier 尚未注册，规则会产出即丢失），
        #   改为首个 applier 注册后延迟触发，见 register_applier

    def _log(self, level: LogLevel, message: str, exc_info: bool = False):
        """统一日志输出，使用框架logging系统（写入后台日志文件）"""
        try:
            from nucleus.logger import get_module_logger
            _logger = get_module_logger("verification_learning_hub")
            _level_map = {
                LogLevel.ERROR: 40,
                LogLevel.WARNING: 30,
                LogLevel.INFO: 20,
                LogLevel.DEBUG: 10,
            }
            _py_level = _level_map.get(level, 20)
            _logger.log(_py_level, f"[验证学习枢纽] {message}", exc_info=exc_info)
        except Exception:
            # 降级：框架日志不可用时用print
            prefix_map = {
                LogLevel.ERROR: "[ERROR]",
                LogLevel.WARNING: "[WARN]",
                LogLevel.INFO: "[INFO]",
                LogLevel.DEBUG: "[DEBUG]",
            }
            prefix = prefix_map.get(level, "[INFO]")
            print(f"{prefix} [验证学习枢纽] {message}")
            if exc_info:
                import traceback
                traceback.print_exc()


    def _load(self):
        try:
            if os.path.exists(self._file_path):
                data = safe_read_json(self._file_path, default={})
                self._entries = data.get("entries", [])
                # 493.16-2：回填 applied 字段（既有条目按「是否触发过补救」判为已应用）
                _changed = False
                for _e in self._entries:
                    if "applied" not in _e:
                        _e["applied"] = bool(_e.get("remediation_triggered", False))
                        _changed = True
                if _changed:
                    self._save()  # 落盘回填，使每条 entry 都带 applied
        except Exception as e:
            print(f"[WARNING] verification_learning_hub.py:71: {type(e).__name__}: {e}")
            self._entries = []

    def _pinned_ids(self, entries: list[dict]) -> set[str]:
        """493.33 刀4：截断时必须保留的 id —— 全部 applied=True 条目 +
        sidecar（ledger_recovery_links.json）引用的 vl_id。

        否则按时间保留最新 2000 条会删掉 493.31 启动自愈写入的 3 条老 applied
        条目，使 sidecar 悬空、``diagnose()`` 判 dangling、两套账锚点再红。
        """
        _ids = {e.get("id") for e in entries
                if isinstance(e, dict) and e.get("applied") is True and e.get("id")}
        try:
            _rec = safe_read_json(_RECOVERY_LINKS_REL, default={})
            if isinstance(_rec, dict):
                for _c in (_rec.get("chains") or {}).values():
                    if isinstance(_c, dict) and _c.get("vl_id"):
                        _ids.add(_c["vl_id"])
        except Exception as _e:
            silent_exc(_e, where="VerificationLearningHub._pinned_ids",
                       level="debug")
        return _ids

    def _cap_entries(self, entries: list[dict]) -> list[dict]:
        """493.33 刀4：把**最终写出集合**截到 _MAX_ENTRIES 条。

        要点：
        - 按 ``timestamp`` 选最新（磁盘数组顺序并非按时间，裸 ``[-2000:]``
          实测会丢掉 17:34 的最新条目）；
        - 先 pin 住 applied / sidecar 引用条目，再补最新的普通条目；
        - 输出按时间升序，使 record() 里的 ``[-2000:]`` 与此处口径一致；
        - 按 id 去重，避免合并写把同一条重复带进多份。
        """
        _uniq: list[dict] = []
        _pos: dict[str, int] = {}
        for _e in entries:
            if not isinstance(_e, dict):
                continue
            _k = str(_e.get("id") or "")
            if not _k:
                _uniq.append(_e)
                continue
            if _k not in _pos:
                _pos[_k] = len(_uniq)
                _uniq.append(_e)
                continue
            # ★493.33 刀4：合并写可能出现同 id 两份（内存版 / 磁盘版）。
            #   若磁盘版带 applied=True 而内存版不带，必须保住 applied 版，
            #   否则 sidecar 的 vl_id 会因去重而悬空、两套账锚点再红。
            _i = _pos[_k]
            if _e.get("applied") is True and _uniq[_i].get("applied") is not True:
                _uniq[_i] = _e
        if len(_uniq) <= _MAX_ENTRIES:
            return _uniq
        _ts = lambda _e: float(_e.get("timestamp") or 0)  # noqa: E731
        _pinned = self._pinned_ids(_uniq)
        _keep = [e for e in _uniq if e.get("id") in _pinned]
        _rest = [e for e in _uniq if e.get("id") not in _pinned]
        _rest.sort(key=_ts, reverse=True)
        _need = max(0, _MAX_ENTRIES - len(_keep))
        _out = _keep[:_MAX_ENTRIES] + _rest[:_need]
        _out.sort(key=_ts)
        return _out

    def _save(self):
        try:
            os.makedirs(os.path.dirname(self._file_path), exist_ok=True)
            # 493.30 刀1：合并写而非整文件覆盖。多写者（活体 hub 单例 / m49325 恢复
            #   工具各自独立实例）各自 load→改→dump，最后写者赢会把另一方新写入的条目
            #   （如恢复工具写入的 applied 验证条目）整文件抹掉，导致 sidecar 的 vl_id
            #   （ledger_recovery_links.json）悬空引用、主账 applied 归零。改为写出前
            #   重读磁盘已有条目，保留「本实例内存没有、但磁盘上存在」的条目（按 id 去重，
            #   内存优先），使跨进程/跨实例追加的条目在下次 save 仍存活。
            _disk_entries = []
            try:
                _disk = safe_read_json(self._file_path, default={})
                if isinstance(_disk, dict):
                    _disk_entries = _disk.get("entries") or []
            except Exception as _e:
                silent_exc(_e, where="VerificationLearningHub._save.read_disk",
                          level="debug")
                _disk_entries = []
            _mem_ids = {e.get("id") for e in self._entries
                        if isinstance(e, dict) and e.get("id")}
            _merged = list(self._entries)
            for _de in _disk_entries:
                if isinstance(_de, dict) and _de.get("id") not in _mem_ids:
                    _merged.append(_de)
            # 493.17 刀1 兜底：写出前保证每条 entry 都带 applied。
            # 活体若仍是 493.16 前旧代码、写入不带 applied 的条目，新代码
            # 每次保存都会补齐（配合 _load 回填 → 重启后 applied 自愈落地）。
            # 493.20 刀2：同时保证 absorb_trace_id 键存在（不凭空填值，
            # 但旧代码写入的不带该键的条目补 None，避免两套账交叉引用字段
            # 在重启加载新代码后再次"整表覆盖"时整个键消失）。
            for _e in _merged:
                if "applied" not in _e:
                    _e["applied"] = bool(_e.get("remediation_triggered", False))
                if "absorb_trace_id" not in _e:
                    _e["absorb_trace_id"] = None
            # ★493.33 刀4：截断施加在合并后的最终集合（此前只在 record() 截断
            #   self._entries，被合并写复活 ⇒ 文件只增不减，实测 5899 条）。
            _merged = self._cap_entries(_merged)
            self._entries = list(_merged)
            snapshot = {
                "version": "v1.0",
                "updated_at": time.time(),
                "entries": _merged,
            }
            # ★493.92 刀2（P1）：**写盘走统一兜底**（重试 3 次 + 失败 append failed）。
            #   原实现单次 `open + os.replace`；`WinError 5 拒绝访问`（11-22 夜里 2 次）
            #   时整批吸收结果只在内存，进程一退就丢。
            from nucleus.data.persist_retry import save_json_with_retry as _sv492
            _wr = _sv492(self._file_path, snapshot, indent=2,
                         who="VerificationLearningHub::_save")
            if not _wr.get("ok"):
                self._log(
                    LogLevel.WARNING,
                    f"[493.92 刀2] verification_learning 保存失败"
                    f"（尝试 {_wr.get('attempts')} 次）：{_wr.get('error')}"
                    f" ⇒ 载荷已落 {_wr.get('failed_path') or '<未落>'}")
        except Exception as e:
            self._log(LogLevel.WARNING, f"[VerificationLearningHub] 保存失败: {e}")

    #: ★326批刀0：未声明 tag 时的默认通道名（保持旧调用点可用）
    APPLIER_TAG_DEFAULT = "default"

    def register_applier(self, organ_name: str, callback: Callable,
                         tag: str | None = None) -> str:
        """注册器官某**通道**的规则应用回调（★326批刀0：一 organ 多回调）。

        语义（写死，勿回退为单值）：
          * **同 organ 同 tag** ⇒ 更新该通道回调（幂等：同对象重复注册零动作）；
            **不再**打「applier 被覆盖」WARNING —— 覆盖式语义已不存在。
          * **同 organ 不同 tag** ⇒ 追加并存，分发时逐个调用（谁都不顶掉谁）。
          * tag 是"谁吸收了规则"的账名，缺省用 `APPLIER_TAG_DEFAULT`。

        Returns: 实际落入的 tag（供调用方留痕/断言）。
        """
        _tag = str(tag or self.APPLIER_TAG_DEFAULT)
        _cb_name = (getattr(callback, "__qualname__", None)
                    or repr(callback)[:40])
        with self._lock:
            _slot = self._organ_appliers.setdefault(organ_name, [])
            for _i, (_t, _cb) in enumerate(_slot):
                if _t != _tag:
                    continue
                if _cb is callback:
                    return _tag          # 完全幂等：同 tag 同对象，零动作
                _slot[_i] = (_tag, callback)
                self._log(LogLevel.DEBUG,
                          f"[326刀0][applier] 同 tag 更新 organ={organ_name} tag={_tag} "
                          f"new={_cb_name}（同 tag 覆盖属幂等更新，非丢规则）")
                return _tag
            _slot.append((_tag, callback))
            self._log(LogLevel.INFO,
                      f"[326刀0][applier] 新通道注册 organ={organ_name} tag={_tag} "
                      f"cb={_cb_name} 该器官通道数={len(_slot)}")
        return _tag

    def _appliers_for(self, organ_name: str) -> list[tuple[str, Callable]]:
        """取某 organ 的全部 (tag, callback)；缺失返回 []（只读，不改注册表）。

        兼容旧结构（万一拿到单值 Callable 的实例）：按默认 tag 包装，绝不 AttributeError。
        """
        _slot = self._organ_appliers.get(organ_name)
        if not _slot:
            return []
        if callable(_slot):
            return [(self.APPLIER_TAG_DEFAULT, _slot)]
        _out = []
        for _item in _slot:
            if isinstance(_item, tuple) and len(_item) == 2:
                _out.append((str(_item[0]), _item[1]))
            elif callable(_item):
                _out.append((self.APPLIER_TAG_DEFAULT, _item))
        return _out

    def applier_registry_snapshot(self) -> dict:
        """★326批刀0：注册表快照（organ → [tag...]），供验收/报表核"几个通道"。只读。"""
        return {_o: [t for t, _ in self._appliers_for(_o)]
                for _o in list(self._organ_appliers.keys())}

    def register_applier_alias(self, primary: str, alias: str):
        """★315批刀2-B：声明别名路由——当规则派发给 `alias` 器官时，
        同时派发给 `primary` 器官的回调（让一份料被多个吸收方接收，互不顶掉）。

        例：register_applier_alias("self_inspector", "code_learner")
           => code_learner 蒸馏出的 code_issue_lesson 规则也会回流到 self_inspector，
             self_inspector 的 absorb_growth_rules 因此被调用（闭环「注册了但收不到料」）。
        """
        with self._lock:
            if not hasattr(self, "_applier_aliases"):
                self._applier_aliases = {}
            if alias in self._applier_aliases and self._applier_aliases[alias] != primary:
                self._log(LogLevel.WARNING,
                          f"[VerificationLearningHub] 别名 {alias} 已指向 "
                          f"{self._applier_aliases[alias]}，忽略新的 {primary} 映射")
                return
            self._applier_aliases[alias] = primary

    def run_startup_distill(self):
        """在全部器官 applier 注册完成后调用，处理历史存量蒸馏（避免首个注册即蒸馏的竞态）。"""
        if getattr(self, "_startup_distill_done", False):
            return
        self._startup_distill_done = True
        try:
            self._auto_distill_on_startup()
        except Exception as e:
            self._log(LogLevel.WARNING, f"异常已忽略（需关注）: {type(e).__name__}: {e}")
    def _auto_distill_on_startup(self):
        """启动时自动检查并触发蒸馏（处理历史存量条目）"""
        try:
            if len(self._entries) >= self._distill_threshold:
                self._log(LogLevel.INFO,f"[终身学习引擎] 启动检测到 {len(self._entries)} 条存量记录，自动触发蒸馏...")
                result = self.process_distill()
                if result.get("status") == "distilled":
                    self._log(LogLevel.INFO,
                        f"[终身学习引擎] 启动自动蒸馏完成: "
                        f"{result.get('distilled_entries', 0)}条→"
                        f"{result.get('rules_generated', 0)}条规则→"
                        f"应用{result.get('rules_applied', 0)}条"
                    )
                else:
                    self._log(LogLevel.INFO,f"[终身学习引擎] 启动蒸馏结果: {result}")
        except Exception as e:
            self._log(LogLevel.WARNING,f"[终身学习引擎] 启动自动蒸馏异常: {e}", exc_info=True)
    def record(self,
               organ: str,
               task_type: str,
               input_summary: str,
               local_result: dict,
               confidence: float,
               relevance_score: float,
               needs_verification: bool,
               verification_result: dict | None = None,
               api_better: bool = False,
               lesson: str = "", remediation_triggered: bool = False,
               origin: str = "", absorb_trace_id: str | None = None) -> str:
        """
        记录一次验证-学习事件。
        返回条目ID。

        493.18 刀2：``absorb_trace_id`` 为两套账交叉引用（能对应上
        absorb_trace 的 rule_id 才填，对应不上留 None，如实）。
        """
        with self._lock:
            entry_id = f"vl_{int(time.time()*1000)}_{len(self._entries)}"
            entry = {
                "id": entry_id,
                "organ": organ,
                "task_type": task_type,
                "input_summary": input_summary[:200],
                "local_result": local_result,
                "confidence": round(max(0.0, min(1.0, confidence)), 2),
                "relevance_score": round(max(0.0, min(1.0, relevance_score)), 2),
                "needs_verification": needs_verification,
                "verification_result": verification_result or {},
                "api_better": api_better,
                "lesson": lesson[:300],
                "remediation_triggered": remediation_triggered,
                "applied": bool(remediation_triggered),
                "origin": (origin or "")[:64],
                "timestamp": time.time(),
                "absorb_trace_id": absorb_trace_id,  # 493.18 刀2 交叉引用
            }
            self._entries.append(entry)
            # ★主线C(C2)：接线 should_verify（统一验证决策，此前从未被调用的死代码）。
            #   用其判定结果与实际传入的 needs_verification 做交叉校验，发现
            #   「阈值判定规则 vs 调用方实际决策」的漂移——当高置信度却仍标记
            #   需要验证（过度验证）或低置信度却未标记（漏验证）时，记录诊断。
            try:
                _should = self.should_verify(organ, task_type, confidence, relevance_score)
                if _should != bool(needs_verification):
                    # ★第87批 T-87c：采样打印（判定逻辑与写入流程零改动）。
                    #   首条必打（保证"机制在工作"始终可见）+ 每 _VL_MISMATCH_LOG_EVERY
                    #   条打一条，并在每条采样日志里带上累计值，避免完全静默。
                    self._vl_mismatch_total = getattr(
                        self, "_vl_mismatch_total", 0) + 1
                    _every87 = int(_VL_MISMATCH_LOG_EVERY)
                    _should_log87 = (
                        self._vl_mismatch_total == 1
                        or (_every87 > 0 and self._vl_mismatch_total % _every87 == 0))
                    if _should_log87:
                        self._vl_mismatch_logged = getattr(
                            self, "_vl_mismatch_logged", 0) + 1
                        self._log(LogLevel.DEBUG,
                                  f"[验证决策校验] {organ}/{task_type} 置信度={confidence:.2f} "
                                  f"匹配度={relevance_score:.2f}，规则判定={_should}，"
                                  f"实际={bool(needs_verification)}（不一致，供阈值调优参考；"
                                  f"累计不一致={self._vl_mismatch_total} 条，"
                                  f"已采样打印={self._vl_mismatch_logged} 条）")
            except Exception as _vl87_err:
                self._log(LogLevel.DEBUG,
                          f"[验证决策校验] 校验失败（已忽略）: "
                          f"{type(_vl87_err).__name__}: {_vl87_err}")
            # 防止意外膨胀
            if len(self._entries) > 2000:
                self._entries = self._entries[-2000:]
            # 进度日志
            # ★369刀1（E9 F6 族）：补「累计条数变化才打」。原判据只有 `len % 10 == 0`，
            #   条目达上限后 len 在阈值附近摆动 ⇒ 同一读数重复打印（实测同值 27–28 次）。
            _m369_prev_total = getattr(self, '_m369_last_entry_total', -1)
            if len(self._entries) != _m369_prev_total and len(self._entries) % 10 == 0:
                self._m369_last_entry_total = len(self._entries)
                self._log(LogLevel.INFO,
                    f"[终身学习引擎] 当前累计 {len(self._entries)} 条对比记录，"
                    f"距离下次蒸馏还需 {max(0, self._distill_threshold - len(self._entries))} 条"
                )
            self._save()

        # ★修复：自动蒸馏必须在锁外调用，防止死锁
        if len(self._entries) >= self._distill_threshold:
            try:
                distill_result = self.process_distill()
                if distill_result.get("status") == "distilled":
                    self._log(LogLevel.INFO,
                        f"[终身学习引擎] 自动蒸馏完成: "
                        f"{distill_result.get('distilled_entries', 0)}条→"
                        f"{distill_result.get('rules_generated', 0)}条规则→"
                        f"应用{distill_result.get('rules_applied', 0)}条"
                    )
            except Exception as _distill_e:
                self._log(LogLevel.INFO,f"[终身学习引擎] 自动蒸馏异常: {_distill_e}", exc_info=True)

        return entry_id

    def get_stats(self) -> dict:
        """
        ★v25.1: 获取验证学习统计，供参数优化审计使用。
        返回: 总记录数、补救率、常见失败原因等
        """
        try:
            _total = len(self._entries)
            _remediation = sum(1 for e in self._entries if e.get("remediation_triggered", False))
            _rate = _remediation / _total if _total > 0 else 0.0
            # 统计常见失败原因
            _reasons = {}
            for e in self._entries:
                _r = e.get("failure_reason", "")
                if _r:
                    _reasons[_r] = _reasons.get(_r, 0) + 1
            _top_reasons = sorted(_reasons.items(), key=lambda x: x[1], reverse=True)[:3]
            return {
                "total": _total,
                "remediation_count": _remediation,
                "remediation_rate": round(_rate, 3),
                "top_failure_reasons": _top_reasons,
                "distill_threshold": self._distill_threshold,
            }
        except Exception as e:
            silent_exc(e, where="verification_learning_hub.get_stats[424刀1]", level="debug")
            return {"total": 0, "remediation_count": 0, "remediation_rate": 0.0, "top_failure_reasons": []}

    def should_verify(self, organ: str, task_type: str,
                      confidence: float, relevance_score: float) -> bool:
        """
        统一判断是否需要外部验证。

        规则：
        - 置信度 < 0.6 → 需要验证
        - 话题匹配度 < 0.5 → 需要验证
        - 两者都低 → 必须验证
        - 置信度 >= 0.8 且匹配度 >= 0.7 → 不需要
        """
        if confidence < 0.6 or relevance_score < 0.5:
            return True
        return bool(confidence < 0.8 and relevance_score < 0.7)

    #: ★330批刀4：消费后**至少保留**的 growth 料条数（供下一拍 intake 读取）
    _M330_GROWTH_RETAIN_N = 2

    @staticmethod
    def _m330_is_growth(e) -> bool:
        """与 `EvolutionLoop._m316_collect_growth_intake` 的取料条件**同源**。

        两处若各写一份判据，早晚会漂移成"消费侧保留了、采集侧照样找不到"——
        所以这里不改用新口径，直接照抄采集侧那两个字段。
        """
        if not isinstance(e, dict):
            return False
        return (str(e.get("task_type", "")) == "growth_hypothesis"
                or str(e.get("origin", "")) == "growth")

    def check_and_get_distillable(self, organ: str | None = None) -> list[dict[str, Any]]:
        """
        检查是否达到蒸馏阈值。
        达到则返回待蒸馏的条目（并清空这些条目），否则返回空列表。

        ★330批刀4（326 挂账⑧/327 挂账⑨）：**growth 料最小保留**。
          旧实现 `distillable = target[:]` 把命中器官的条目**整批**摘走，注释写的
          "保留最新10条作为缓冲"从未实现过 —— 于是 growth 料被一轮跨阈消费清空后，
          下一拍 `_m316_collect_growth_intake` 只能读到 `no_material`，需求源结构性断料。
          现在：每轮消费时把**最近 N 条** growth 料留在 `_entries` 里，只让它被保留**一轮**
          （`_m330_retained_once` 标记，下一轮必放行），既不断料也不永久屏蔽蒸馏。
        """
        import time as _t
        with self._lock:
            # ---- 先释放上一轮的保留标记：保留只维持 1 轮，第 2 轮必进蒸馏 ----
            for _e in self._entries:
                if isinstance(_e, dict) and _e.pop("_m330_retained", None):
                    _e["_m330_retained_once"] = True
            target = [e for e in self._entries if organ is None or e.get("organ") == organ]
            if len(target) >= self._distill_threshold:
                distillable = target[:]
                # ---- ★330批刀4：挑最近的 N 条 growth 料留下（已保留过一次的不再保留）----
                _g = [e for e in distillable
                      if self._m330_is_growth(e) and not e.get("_m330_retained_once")]
                _keep_ids = {id(e) for e in _g[-self._M330_GROWTH_RETAIN_N:]} if _g else set()
                for _e in distillable:
                    if id(_e) in _keep_ids:
                        _e["_m330_retained"] = True
                if _keep_ids:
                    distillable = [e for e in distillable if id(e) not in _keep_ids]
                    # 留下的是"料"，不是"待蒸馏"——本轮的返回值里不能含它们
                    self._last_consume_ts = _t.time()
                # 从主列表中移除已蒸馏的条目
                distill_ids = {e["id"] for e in distillable if isinstance(e, dict) and "id" in e}
                # 移除时要容错：缺 id 的脏条目不能 KeyError 掉整轮（保留原有"不清它"的语义）
                self._entries = [e for e in self._entries
                                 if not (isinstance(e, dict) and e.get("id") in distill_ids)]
                self._save()
                return distillable
            return []

    # ★317批刀6（G-4 · 星轨+小林裁定A）：蒸馏来源白名单。
    # 原判据只看 `organ=="code_learner"`（所谓"工牌"），导致 self_inspector 名义料
    # （origin=code_review，organ=self_inspector）永远进不了蒸馏——315刀2 审查归位
    # 因此只成一半。裁定：改按 **origin/规则类型** 分流，同时保留白名单防噪声混入。
    _DISTILL_ORIGIN_WHITELIST = frozenset({"code_review"})

    def distill_rules(self, entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """
        从一组验证-学习条目中蒸馏规则。

        当前实现：提取"API更优"且具有明确纠正模式的条目，
        生成概念→正确结果 的映射规则。

        Returns:
            规则列表，每条规则包含:
            {
                "type": "concept_correction",
                "organ": str,
                "concept": str,
                "correct_intent": str,
                "correct_path": str,
                "confidence": float,
                "occurrence": int,
            }
        """
        if not entries:
            return []

        # v25.1诊断: 统计各过滤层的条目数，定位0规则根因
        _total = len(entries)
        _api_better_count = sum(1 for e in entries if e.get("api_better", False))
        _with_verify = sum(1 for e in entries if isinstance(e.get("verification_result"), dict)
                          and (e["verification_result"].get("intent") or e["verification_result"].get("path")))
        _with_llm_suggestion = sum(1 for e in entries if isinstance(e.get("verification_result"), dict)
                                   and (e["verification_result"].get("llm_suggestion")
                                        or e["verification_result"].get("llm_analysis")))
        # 按器官统计
        _organ_stats = {}
        for e in entries:
            if e.get("api_better", False):
                _org = e.get("organ", "unknown")
                _organ_stats[_org] = _organ_stats.get(_org, 0) + 1
        _organ_detail = ", ".join(f"{k}={v}" for k, v in sorted(_organ_stats.items()))
        self._log(LogLevel.INFO,
                 f"[蒸馏诊断] 总条目={_total}, api_better={_api_better_count}, "
                 f"含intent/path={_with_verify}, 含llm_suggestion={_with_llm_suggestion}, "
                 f"器官分布[{_organ_detail}]")

        # 按器官分组统计
        organ_entries: dict[str, list] = {}
        for e in entries:
            if e.get("api_better", False):
                organ = e.get("organ", "unknown")
                organ_entries.setdefault(organ, []).append(e)

        if not organ_entries:
            self._log(LogLevel.INFO, "[蒸馏诊断] 无api_better=True条目，无法蒸馏规则")
            return []

        rules = []
        for organ, org_entries in organ_entries.items():
            if len(org_entries) < 3:
                self._log(LogLevel.DEBUG, f"蒸馏跳过: 器官 {organ} 记录不足3条(实际{len(org_entries)}条)")
                continue

            correction_map: dict[str, dict[str, Any]] = {}

            for entry in org_entries:
                # 提取本地结果中的内容（如果是语义分类，包含 content）
                local = entry.get("local_result", {})
                content = local.get("content", "") if isinstance(local, dict) else ""
                if not content:
                    content = entry.get("input_summary", "")

                # 提取正确意图/路径（从验证结果中）
                verify = entry.get("verification_result", {})
                correct_intent = verify.get("intent", "")
                correct_path = verify.get("path", "") or (verify.get("paths", [""])[0] if verify.get("paths") else "")

                if not correct_intent and not correct_path:
                    continue

                # 提取内容中的中文关键词
                keywords = re.findall(r'[\u4e00-\u9fff]{2,4}', content)
                noise = {"什么是", "是什么", "为什么", "如何", "怎么", "这个", "那个", "一个", "一种", "帮我", "请"}
                keywords = [k for k in keywords if k not in noise]
                if not keywords:
                    continue

                concept = keywords[0]
                key = f"{concept}:{correct_intent}"
                if key not in correction_map:
                    correction_map[key] = {
                        "concept": concept,
                        "correct_intent": correct_intent,
                        "correct_path": correct_path,
                        "count": 0,
                    }
                correction_map[key]["count"] += 1

            for data in correction_map.values():
                count = data["count"]
                if count >= 2:
                    confidence = min(0.95, 0.5 + count / max(1, len(org_entries)))
                    rules.append({
                        "type": "concept_correction",
                        "organ": organ,
                        "concept": data["concept"],
                        "correct_intent": data["correct_intent"],
                        "correct_path": data["correct_path"],
                        "confidence": round(confidence, 2),
                        "occurrence": count,
                    })
                    # ★FIX(问题14): 存在正确路径时同时产出 domain_knowledge 规则，
                    #   使 QICA 的 domain_knowledge 消费分支不再死代码
                    if data.get("correct_path"):
                        rules.append({
                            "type": "domain_knowledge",
                            "organ": organ,
                            "concept": data["concept"],
                            "path": data["correct_path"],
                            "confidence": round(confidence, 2),
                            "occurrence": count,
                        })

        # ★P1-5修复：code 类记录（organ=code_learner）原先因无 intent/path 被上面的
        # silent continue 跳过，永远无法蒸馏。此处单独蒸馏为 code_issue_lesson 规则
        # （issue_type → 修复策略），供 self_inspector 后续注册 applier 后消费（P3）。
        # ★增强：按issue_type去重计数，同一类型只生成一条规则
        _code_issue_map = {}
        _code_issue_count = 0
        for entry in entries:
            if not entry.get("api_better", False):
                continue
            # ★317批刀6：origin 分流——organ 工牌命中 **或** origin 在可信白名单内即放行
            #   （白名单外来源仍被拦，不放开；code_learner 老路径行为不变）
            _src_organ = str(entry.get("organ") or "") or "code_learner"
            _src_origin = str(entry.get("origin") or "")
            if _src_organ != "code_learner" and _src_origin not in self._DISTILL_ORIGIN_WHITELIST:
                continue
            verify = entry.get("verification_result", {})
            if not isinstance(verify, dict):
                continue
            _suggestion = verify.get("llm_suggestion") or verify.get("llm_analysis")
            if not _suggestion:
                continue
            _summary = entry.get("input_summary", "")
            # 优先从verification_result获取issue_type，其次从input_summary解析
            _issue_type = verify.get("issue_type", "") or _summary.split(":", 1)[0].strip() if _summary else "unknown"
            if not _issue_type:
                _issue_type = "unknown"
            _code_issue_count += 1
            _grp_key = (_src_organ, _issue_type)
            if _grp_key not in _code_issue_map:
                _code_issue_map[_grp_key] = {
                    "suggestion": _suggestion[:500],
                    "confidence": entry.get("confidence", 0.7),
                    "count": 0,
                    "origin": _src_origin,
                }
            _code_issue_map[_grp_key]["count"] += 1
            # 保留置信度最高的建议
            if entry.get("confidence", 0.7) > _code_issue_map[_grp_key]["confidence"]:
                _code_issue_map[_grp_key]["suggestion"] = _suggestion[:500]
                _code_issue_map[_grp_key]["confidence"] = entry.get("confidence", 0.7)

        for (_r_organ, _itype), _data in _code_issue_map.items():
            rules.append({
                "type": "code_issue_lesson",
                "organ": _r_organ,
                "issue_type": _itype,
                "fix_strategy": _data["suggestion"],
                "confidence": round(_data["confidence"], 2),
                "occurrence": _data["count"],
            })

        # 蒸馏结果诊断
        _concept_rules = sum(1 for r in rules if r.get("type") == "concept_correction")
        _domain_rules = sum(1 for r in rules if r.get("type") == "domain_knowledge")
        _code_rules = sum(1 for r in rules if r.get("type") == "code_issue_lesson")
        _m49471_emit_diag = True
        _m49471_ig = None
        try:
            from nucleus.observability import noise_throttle as _m49471_nt
            if _m49471_nt.is_noise_throttle_on():
                _m49471_g = self._m49471_noise_gate()
                if _m49471_g is not None:
                    _m49471_emit_diag, _m49471_ig = _m49471_g.hit(
                        ("distill", len(rules), _concept_rules, _domain_rules,
                         _code_rules, _code_issue_count))
        except Exception as _e49471d:
            silent_exc(_e49471d, "verification_learning_hub.distill_noise", level="debug")
        if _m49471_emit_diag:
            _m49471_cnt = (f" 累计={( _m49471_ig or {}).get('total', 1)}"
                           f" 抑制={(_m49471_ig or {}).get('suppressed', 0)}"
                           if isinstance(_m49471_ig, dict) and _m49471_ig else "")
            self._log(LogLevel.INFO,
                     f"[蒸馏诊断] 生成规则={len(rules)} "
                     f"(concept_correction={_concept_rules}, domain_knowledge={_domain_rules}, "
                     f"code_issue_lesson={_code_rules}), 候选={_code_issue_count} "
                     f"来源器官={sorted({r.get('organ') for r in rules if r.get('type') == 'code_issue_lesson'})} "
                     f"白名单={sorted(self._DISTILL_ORIGIN_WHITELIST)}{_m49471_cnt}")

        return rules

    def _m49471_noise_gate(self):
        try:
            from nucleus.observability.noise_throttle import NoiseGate as _NG
            _g = getattr(self, "_m49471_gate_obj", None)
            if not isinstance(_g, _NG):
                _g = _NG()
                self._m49471_gate_obj = _g
            return _g
        except Exception as _e:
            silent_exc(_e, "verification_learning_hub._m49471_noise_gate", level="debug")
            return None

    def m49471_noise_stats(self) -> dict:
        _g = getattr(self, "_m49471_gate_obj", None)
        return _g.stats() if _g is not None else {"keys": 0, "total": 0,
                                                   "suppressed": 0, "items": {}}

    # ===== ★335批刀5：absorb 盘账三件套（路径 → 读 → 原子写）=====
    def _m335_strategy_file(self) -> str:
        """策略盘账路径：注入优先，否则落项目根 `data/evolution/lesson_strategies.json`。"""
        if getattr(self, "_m335_strategy_path", None):
            return self._m335_strategy_path
        _root = os.path.dirname(os.path.dirname(
            os.path.dirname(os.path.abspath(__file__))))
        return os.path.join(_root, _M335_STRATEGY_REL)

    def _m335_load_strategies(self, path: str | None = None) -> dict:
        """读盘账；缺失/损坏 ⇒ 返回空账结构（**不抛**，但必须留痕）。"""
        _p = path or self._m335_strategy_file()
        _empty = {"version": _M335_STRATEGY_VERSION, "updated_at": 0.0,
                  "strategies": {}}
        try:
            if not os.path.isfile(_p):
                return _empty
            with open(_p, encoding="utf-8") as _f:
                _d = json.load(_f)
        except (OSError, ValueError) as _e:
            silent_exc(_e, where="VerificationLearningHub::_m335_load_strategies",
                       level="warning")
            self._log(LogLevel.WARNING,
                      f"[335刀5][absorb盘账] 读取失败 {_p}：{type(_e).__name__}: {_e}"
                      f" ⇒ 本轮从空账起步（不覆盖原文件）")
            return _empty
        if not isinstance(_d, dict) or not isinstance(_d.get("strategies"), dict):
            self._log(LogLevel.WARNING,
                      f"[335刀5][absorb盘账] 结构不符（{type(_d).__name__}）"
                      f" ⇒ 本轮从空账起步（不覆盖原文件）")
            return _empty
        _d.setdefault("version", _M335_STRATEGY_VERSION)
        _d.setdefault("updated_at", 0.0)
        return _d

    def _m335_save_strategies(self, data: dict, path: str | None = None) -> str:
        """原子写：同目录 tmp 文件 + `os.replace`（半个 JSON 比不写更糟）。

        ★493.92 刀2（P1）：**改为走 `save_json_with_retry` 兜底**。
        原实现 `WinError 5 拒绝访问`（11-22 夜里实测 1 次）时直接抛 `OSError`，
        调用方 `_m335_persist_batch` 只打一条 WARNING 就返回 `write_failed`
        ⇒ **本批吸收结果只在内存，进程一退就丢**。
        现在：重试 3 次（0.5/1/2s）；仍失败则把载荷 append 到
        `lesson_strategies.json.failed_YYYYMMDD.jsonl` + WARNING，
        **原文件不被破坏**（仍走 tmp + `os.replace` 原子写）。
        兜底全失败时**仍然抛 OSError**——保持原签名语义（调用方按 `write_failed` 处理）。
        """
        _p = path or self._m335_strategy_file()
        from nucleus.data.persist_retry import save_json_with_retry as _sv
        _r = _sv(_p, data, indent=2, who="verification_learning_hub::lesson_strategies")
        if not _r.get("ok"):
            # 保持原语义：写失败抛 OSError（但不静默——兜底已 append 到 failed 文件）
            raise OSError(
                f"写 {_p} 失败（尝试 {_r.get('attempts')} 次）：{_r.get('error')}"
                f"；载荷已落 {_r.get('failed_path') or '<未落>'}")
        return _p

    def _m409_annotate_entry(self, entry: dict, key: str, is_new: bool) -> None:
        """★409刀1：假设入库必带可观测判据 + 观察窗 + 到期时刻。

        * 新假设（``is_new=True``）：缺字段 → 能补的补（``due_at`` 由观察窗推），
          补不了就打 ``missing_criterion=True`` 并打 WARNING。
        * 老条目（``is_new=False``）：只打 ``missing_criterion=True``，**不强制补**
          —— 补判据需要知道当初想验什么，程序猜不出来（任务书纪律）。

        ★为什么不让它抛：这是盘账路径的增强，判据层出问题不该阻断吸收结果落盘。
        """
        try:
            from nucleus.evolution import hypothesis_criteria as _hc
            # ★449刀2：先记「进来之前有没有标记」——`annotate_new_entry` 会原地改 entry，
            #   查完再判就永远是 True（同一个坑 409 自己在 is_new 上栽过一次）。
            _was_marked = bool(entry.get(_hc.F_MISSING))
            _rep = _hc.annotate_new_entry(entry, treat_as_new=is_new)
            if _rep.get("skipped"):
                return
            _bits = list(_rep.get("warnings") or [])
            if _rep.get("missing"):
                _bits.append("缺字段=" + ",".join(_rep["missing"]))
            if not _bits:
                return
            _tag = "（新增）" if is_new else "（老条目）"
            # ★449刀2：只有**这一次真的打上标记**才 WARNING。
            #   判据取「本次实际写进 entry 的字段」而不是「有没有缺字段」——
            #   老条目每轮都缺字段，但只在第一轮被标记。
            _newly = _hc.F_MISSING in (_rep.get("applied") or [])
            if not _was_marked and not _newly and bool(_rep.get("missing")):
                # 老条目（is_new=False）`annotate_new_entry` **不会**替它打标记，
                # 那是 `mark_legacy_entries` 的活。这里补一次，保证"首次"语义自洽，
                # 也让下一轮必然走 DEBUG（幂等）。
                entry[_hc.F_MISSING] = True
                _newly = True
            _quiet = True
            try:
                import config as _c449h
                _quiet = bool(getattr(_c449h, "ENABLE_M449_HYP_QUIET", True))
            except Exception as _e449h:
                silent_exc(_e449h,
                           where="verification_learning_hub::_m409_annotate_entry 449开关",
                           level="debug")
            if _newly or not _quiet:
                self._log(LogLevel.WARNING,
                          f"[409刀1] 假设缺可观测判据 {str(key)[:60]}{_tag}："
                          f"{'；'.join(_bits)}"
                          f" ⇒ 已标 missing_criterion=True，不阻断入库")
            else:
                # ★449刀2/★493.464 A188-1：已标过的老条目不再逐条打 DEBUG；
                #   计数留在实例上（压掉多少条语义不变），每满 N 条聚合 1 行 DEBUG。
                self._m449_suppressed = int(
                    getattr(self, "_m449_suppressed", 0)) + 1
                _since = int(getattr(self, "_m464_hyp_since_summary", 0)) + 1
                self._m464_hyp_since_summary = _since
                if _since >= _M464_HYP_SUMMARY_EVERY:
                    self._m464_hyp_since_summary = 0
                    _now = time.time()
                    _last_ts = float(getattr(
                        self, "_m464_hyp_last_summary_ts", 0.0) or 0.0)
                    if _now - _last_ts >= _M464_HYP_SUMMARY_COOLDOWN_S:
                        self._m464_hyp_last_summary_ts = _now
                        self._log(
                            LogLevel.DEBUG,
                            f"[449刀2] 假设缺判据（已标过，聚合汇总）"
                            f"本周期={_M464_HYP_SUMMARY_EVERY}条 "
                            f"累计压掉 {self._m449_suppressed} 条；"
                            f"示例 key={str(key)[:60]}{_tag}")
        except Exception as _e:
            silent_exc(_e,
                       where="verification_learning_hub::_m409_annotate_entry",
                       level="warning")

    def _m335_persist_batch(self, organ: str, tag: str, rules: list,
                            applied: int) -> dict:
        """把**本批规则**的吸收结果 upsert 进盘账（`applied_total` 累加不重置）。

        Returns:
            ``{"ok": bool, "total": n, "cumulative": m, "path": ...}``；
            `ok=False` 时带 `reason`（`no_rule` / `write_failed`），**不吞**。
        """
        if not isinstance(getattr(self, "_m335_strategies", None), dict) \
                or not self._m335_strategies:
            self._m335_strategies = self._m335_load_strategies()
        _d = self._m335_strategies
        _bk = _d.setdefault("strategies", {})
        _now = time.time()
        _n = 0
        for _r in (rules or []):
            if not isinstance(_r, dict):
                continue
            _key = _m335_strategy_key(_r)
            _full = "%s|%s|%s" % (organ, tag, _key)
            _e = _bk.get(_full) if isinstance(_bk.get(_full), dict) else {}
            # ★409刀1：新条目要在**写回 _bk 之前**判出来，
            #   否则 `_full in _bk` 恒为 True，所有条目都被当成老条目。
            _m409_is_new = _full not in _bk
            _e.update({
                "rule": _key,
                "type": _r.get("type"),
                "issue_type": _r.get("issue_type"),
                "organ": organ,
                "tag": tag,
                "strategy": str(_r.get("fix_strategy")
                                or _r.get("suggestion") or "")[:1000],
                # ★核心：累加不重置（跨重启续算）
                "applied_total": int(_e.get("applied_total") or 0) + int(applied or 0),
                "applied_last": int(applied or 0),
                "hit_count": int(_e.get("hit_count") or 0) + 1,
                "first_seen": float(_e.get("first_seen") or _now),
                "last_seen": _now,
            })
            _bk[_full] = _e
            self._m409_annotate_entry(_e, _key, _m409_is_new)
            _n += 1
        if not _n:
            return {"ok": False, "total": 0, "reason": "no_rule"}
        _d["version"] = _M335_STRATEGY_VERSION
        _d["updated_at"] = _now
        try:
            from nucleus.evolution import hypothesis_criteria as _hc
            _d.setdefault("criteria_version", _hc.version())
        except Exception as _e:
            silent_exc(_e,
                       where="verification_learning_hub::_m335_persist_batch",
                       level="debug")
        try:
            _p = self._m335_save_strategies(_d)
        except OSError as _e:
            silent_exc(_e, where="VerificationLearningHub::_m335_persist_batch",
                       level="warning")
            self._log(LogLevel.WARNING,
                      f"[335刀5][absorb盘账] 写盘失败 {type(_e).__name__}: {_e}"
                      f" ⇒ 本轮吸收结果只在内存（下次成功写盘时补齐）")
            return {"ok": False, "total": _n, "reason": "write_failed"}
        _cum = sum(int(v.get("applied_total") or 0)
                   for v in _bk.values() if isinstance(v, dict))
        return {"ok": True, "total": _n, "cumulative": _cum, "path": _p}

    def get_m335_strategies(self) -> dict:
        """★335批刀5：盘账快照（纯读，供报表/压测取数）。"""
        _d = getattr(self, "_m335_strategies", None)
        if not isinstance(_d, dict) or not _d:
            _d = self._m335_load_strategies()
        return {"version": _d.get("version"),
                "updated_at": _d.get("updated_at"),
                "count": len(_d.get("strategies") or {}),
                "strategies": dict(_d.get("strategies") or {})}

    def apply_rules(self, organ: str, rules: list[dict[str, Any]]) -> int:
        """
        将蒸馏规则应用到指定器官。
        如果该器官注册了回调，则调用回调；并通过别名路由把同一批规则
        同时派发给别名目标器官（★315批刀2-B：一份料可被多个吸收方接收）。
        返回成功应用的规则数。
        """
        # ★326批刀0：一 organ 多通道全部派发（不再"后注册者胜出"）
        _targets = [(organ, _tag, _cb) for _tag, _cb in self._appliers_for(organ)]
        # ★315批刀2-B：别名路由——把 `alias` 的规则也派给其 primary 的各通道
        _primary = getattr(self, "_applier_aliases", {}).get(organ)
        if _primary:
            _targets.extend((_primary, _tag, _cb)
                            for _tag, _cb in self._appliers_for(_primary))
        if not _targets:
            # ★FIX(L1): 无回调时显式告警，避免规则静默丢弃
            self._log(LogLevel.WARNING,
                     f"[VerificationLearningHub] 器官 {organ} 未注册规则回调，{len(rules)} 条规则被跳过")
            return 0
        _delivered = 0
        _tags = []
        _per = []
        for _name, _tag, _c in _targets:
            # ★326批刀5：absorb 计数留痕——**class/organ/tag/rules/applied/tier 六段固定**
            #   回调若是绑定方法，`__self__` 就是吸收方实例 ⇒ 类名可直接取出（无需调用方传参）。
            _owner = getattr(_c, "__self__", None)
            _cls = (type(_owner).__name__ if _owner is not None
                    else (getattr(_c, "__qualname__", "") or "callable"))
            _cls_disp = (_cls.rsplit(".", 1)[-1]
                         if (_owner is None and "." in _cls) else _cls)
            _applied = 0
            try:
                _applied = int(_c(rules) or 0)
                _delivered += _applied
            except Exception as e:
                self._log(LogLevel.INFO,
                          f"[VerificationLearningHub] 应用规则失败({_name}/{_tag}): {e}")
            _tags.append(f"{_name}:{_tag}")
            # ★331批刀1：把吸收方的四步计数并进留痕（读回调 owner 的实例统计，
            #   **不 import self_inspector** —— 那边会 import 本模块，循环依赖）。
            #   读不到记 None（**不填 0**：没统计 ≠ 统计为 0）。
            # ★335批刀5：本通道吸收结果**即时落盘**（applied 累加不重置）。
            #   必须放在 `_per` 组装之前 —— 留痕里要带 `persisted=`，
            #   否则"到底落没落盘"又要靠人猜（这正是本刀要消灭的东西）。
            _persisted = self._m335_persist_batch(_name, _tag, rules, _applied)
            _abs = getattr(_owner, "_m331_absorb_stats", None) if _owner is not None else None
            _reason = dict(_abs["reason"]) if isinstance(_abs, dict) else None
            _reason_empty = (_reason is None or _reason == ""
                             or _reason == {} or _reason == [])
            if not _reason_empty:
                _reason_disp = _reason
            elif _applied == 0:
                _reason_disp = "未记录原因（applied=0，上游未提供）"
            else:
                _reason_disp = "无原因"
            _per.append({"organ": _name, "tag": _tag, "class": _cls,
                         "rules": len(rules), "applied": _applied,
                         "tier": _m326_rule_tier(rules),
                         "persisted": _persisted.get("ok"),
                         "persisted_total": _persisted.get("total"),
                         "absorb_reason": _reason,
                         "absorb_steps": ({
                             "delivered": _abs.get("delivered"),
                             "categorized": _abs.get("categorized"),
                             "tier_checked": _abs.get("tier_checked"),
                             "applied": _abs.get("applied"),
                         } if isinstance(_abs, dict) else None)})
            _m49471_emit_abs = True
            _m49471_if = None
            try:
                from nucleus.observability import noise_throttle as _m49471_nt2
                if _m49471_nt2.is_noise_throttle_on():
                    _m49471_g2 = self._m49471_noise_gate()
                    if _m49471_g2 is not None:
                        _m49471_emit_abs, _m49471_if = _m49471_g2.hit(
                            ("absorb", _cls, _name, _tag, len(rules), _applied,
                             _m326_rule_tier(rules), _persisted.get("ok")))
            except Exception as _e49471a:
                silent_exc(_e49471a, "verification_learning_hub.absorb_noise", level="debug")
            if _m49471_emit_abs:
                _m49471_cnt2 = (f" 累计={(_m49471_if or {}).get('total', 1)}"
                                f" 抑制={(_m49471_if or {}).get('suppressed', 0)}"
                                if isinstance(_m49471_if, dict) and _m49471_if else "")
                self._log(LogLevel.INFO,
                          f"[326刀5][absorb] class={_cls_disp} organ={_name} tag={_tag} "
                          f"rules={len(rules)} applied={_applied} tier={_m326_rule_tier(rules)} "
                          f"reason={_reason_disp} "
                          f"persisted={_persisted.get('ok')}:{_persisted.get('total')}"
                          f":cum={_persisted.get('cumulative')} "
                          f"proc_gen={_m335_pg()}{_m49471_cnt2}")
        self._applier_dispatch_seq = int(getattr(self, "_applier_dispatch_seq", 0)) + 1
        self._applier_last_dispatch = {
            "seq": self._applier_dispatch_seq, "organ": organ,
            "tags": list(_tags), "rules": len(rules), "delivered": int(_delivered),
            "per_channel": _per, "at": time.time(),
        }
        # ★326批刀0：分发留痕（固定一行、可 grep、可复算"谁吸收了规则"）
        _m49471_emit_disp = True
        _m49471_id = None
        try:
            from nucleus.observability import noise_throttle as _m49471_nt3
            if _m49471_nt3.is_noise_throttle_on():
                _m49471_g3 = self._m49471_noise_gate()
                if _m49471_g3 is not None:
                    _m49471_emit_disp, _m49471_id = _m49471_g3.hit(
                        ("dispatch", organ, tuple(_tags), len(rules), int(_delivered)))
        except Exception as _e49471dp:
            silent_exc(_e49471dp, "verification_learning_hub.dispatch_noise", level="debug")
        if _m49471_emit_disp:
            _m49471_cnt3 = (f" 累计={(_m49471_id or {}).get('total', 1)}"
                            f" 抑制={(_m49471_id or {}).get('suppressed', 0)}"
                            if isinstance(_m49471_id, dict) and _m49471_id else "")
            self._log(LogLevel.INFO,
                      f"[326刀0][applier_dispatch] organ={organ} tags=[{','.join(_tags)}] "
                      f"rules={len(rules)} delivered={int(_delivered)} "
                      f"channels={len(_targets)} seq={self._applier_dispatch_seq}{_m49471_cnt3}")
        return _delivered

    def process_distill(self, organ: str | None = None) -> dict[str, Any]:
        """
        统一的蒸馏处理入口：检查阈值 → 蒸馏 → 应用规则。
        返回处理结果摘要。
        """
        _m49471_noise_on = False
        try:
            from nucleus.observability import noise_throttle as _m49471_ntp
            _m49471_noise_on = bool(_m49471_ntp.is_noise_throttle_on())
        except Exception as _e49471np:
            silent_exc(_e49471np, "verification_learning_hub.process_distill.noise_cfg",
                       level="debug")
        if _m49471_noise_on:
            _m49471_zs = getattr(self, "_m49471_zero_state", None)
            if not isinstance(_m49471_zs, dict):
                _m49471_zs = {"streak": 0, "backoff": False, "skipped": 0}
                self._m49471_zero_state = _m49471_zs
            if _m49471_zs.get("backoff"):
                _m49471_zs["skipped"] = int(_m49471_zs.get("skipped", 0)) + 1
                self._log(LogLevel.DEBUG,
                          f"[493.471][L16][zero_result_backoff] 跳过本轮蒸馏 "
                          f"streak={_m49471_zs.get('streak')} skipped={_m49471_zs.get('skipped')}")
                return {"status": "zero_result_backoff", "distilled_entries": 0,
                        "rules_generated": 0, "rules_applied": 0, "backoff": True}
        distillable = self.check_and_get_distillable(organ)
        if not distillable:
            return {"status": "below_threshold", "entry_count": len(self._entries)}

        rules = self.distill_rules(distillable)

        # 按器官分组应用规则
        applied_total = 0
        organ_rule_groups: dict[str, list] = {}
        for rule in rules:
            organ_rule_groups.setdefault(rule.get("organ", "unknown"), []).append(rule)

        for organ_name, organ_rules in organ_rule_groups.items():
            applied = self.apply_rules(organ_name, organ_rules)
            applied_total += applied

        # ★316批刀2：跨阈三段留痕（料数/蒸馏/消费方），固定一行、可 grep。
        _m49471_zero_backoff = False
        if _m49471_noise_on:
            _m49471_zs2 = getattr(self, "_m49471_zero_state", None)
            if not isinstance(_m49471_zs2, dict):
                _m49471_zs2 = {"streak": 0, "backoff": False, "skipped": 0}
                self._m49471_zero_state = _m49471_zs2
            if applied_total > 0:
                _m49471_zs2["streak"] = 0
                _m49471_zs2["backoff"] = False
            else:
                _m49471_zs2["streak"] = int(_m49471_zs2.get("streak", 0)) + 1
                try:
                    import config as _c49471zn
                    _m49471_zn = int(getattr(_c49471zn, "M49471_DISTILL_ZERO_STOP_N", 5) or 5)
                except Exception as _e49471zn:
                    silent_exc(_e49471zn, "verification_learning_hub.zero_stop_n", level="debug")
                    _m49471_zn = 5
                if int(_m49471_zs2["streak"]) >= max(1, _m49471_zn):
                    _m49471_zs2["backoff"] = True
                    _m49471_zero_backoff = True
                    self._log(LogLevel.INFO,
                              f"[493.471][L16][zero_result_backoff] 连续{_m49471_zs2['streak']}轮 "
                              f"applied=0 ⇒ 暂停后续自动蒸馏（达阈值 {_m49471_zn}）")
        self._log(
            LogLevel.INFO,
            f"[316刀2][蒸馏跨阈] status=distilled entries={len(self._entries)} "
            f"distilled={len(distillable)} rules={len(rules)} "
            f"applied={applied_total} applied_organs={list(organ_rule_groups.keys())}"
        )

        return {
            "status": "distilled",
            "distilled_entries": len(distillable),
            "rules_generated": len(rules),
            "rules_applied": applied_total,
            **({"backoff": True} if _m49471_zero_backoff else {}),
        }

    def get_stats_detailed(self) -> dict[str, Any]:
        with self._lock:
            return {
                "total_entries": len(self._entries),
                "file_exists": os.path.exists(self._file_path),
                "distill_threshold": self._distill_threshold,
                "registered_organs": list(self._organ_appliers.keys()),
                # ★326批刀0：通道视图（organ → [tag...]），旧字段保持原样不动
                "registered_appliers": self.applier_registry_snapshot(),
            }


def _m326_rule_tier(rules: list) -> str:
    """★326批刀5：给一批规则的"力度档"命名（只用于留痕，不参与任何判罚）。

    口径写死：取批内**最高置信度**分档 —— high >=0.8 / mid >=0.6 / low 其余；
    空批记 `empty`。为什么按 max 而不是均值：一批规则里只要有一条高置信，
    吸收方的行为就已经被它拉动，均值会把这件事抹平。
    """
    _cs = []
    for _r in (rules or []):
        if isinstance(_r, dict):
            try:
                _cs.append(float(_r.get("confidence", 0) or 0))
            except (TypeError, ValueError) as _m369_e:
                silent_exc(_m369_e, where="nucleus/mnemosyne/verification_learning_hub.py:_m326_rule_tier", level="debug")
                continue
    if not _cs:
        return "empty"
    _mx = max(_cs)
    if _mx >= 0.8:
        return "high"
    if _mx >= 0.6:
        return "mid"
    return "low"


def get_applier_dispatch_summary() -> dict:
    """★326批刀0：最近一次分发留痕（只读拷贝），供压测/日报取数。"""
    _h = _hub
    if _h is None:
        return {}
    return dict(getattr(_h, "_applier_last_dispatch", {}) or {})


# 模块级单例
_hub: VerificationLearningHub | None = None


def get_verification_learning_hub() -> VerificationLearningHub:
    global _hub
    if _hub is None:
        _hub = VerificationLearningHub()
    return _hub


def shutdown_verification_learning_hub() -> None:
    """★P0批次3：复位 VerificationLearningHub 单例，满足器官零状态（规则4）。

    原停机流程未清理该全局单例（_organ_appliers 等注册表残留），重启时会复用带
    残留注册信息的旧实例。此处显式置空，使下次获取重建全新零状态实例。
    """
    global _hub
    _inst = _hub
    _hub = None
    if _inst is not None:
        _sd = getattr(_inst, "shutdown", None) or getattr(_inst, "stop", None)
        if _sd is not None:
            try:
                _sd()
            except Exception as e:
                silent_exc(e, where="nucleus.mnemosyne.verification_learning_hub::shutdown_verification_learning_hub L543", level="debug")
