# -*- coding: utf-8 -*-
"""
PulseNodePool.py —— 脉冲节点池管理器

版本: v10 PulseNet
设计: 路灯、小林、星轨
日期: 2026年9月11日

职责: 管理所有PulseNode的生命周期，冷热分层内存池（热池/温池/冷池），节点增删改查，对接ResonanceEngine维护频率索引+空间索引，L1节点定期淘汰
机制: 基于PulseNodePool类实现，包含线程安全的写操作保护（self._lock），支持并发访问，冷存compaction触发阈值单一事实来源
定位: 记忆核心层，知识存储基础设施，不发射脉冲无需layer标记
"""

import hashlib
import json
import os
import sys

from nucleus.const import LogLevel

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import threading
import time
from typing import Any

from nucleus._silent_except import silent_exc
from nucleus.knowledge_noise_filter import (
    has_template_compat,
    strip_template_compat,
)

#: ★493.209A：rebuild 白名单日志去重状态
_LAST_209A_STATE: list = [None]
from nucleus.data.DataAccessLayer import safe_write_json  # ★T-125a：原子写复用（原子写）
from nucleus.logger import get_module_logger
from nucleus.logging.SilentLogMixin import SilentLogMixin  # ★P0-1: 幽灵_log兜底
from nucleus.mnemosyne.pa_compat import table_from_rows
from nucleus.mnemosyne.PulseNode import PulseNode

_module_logger = get_module_logger("PulseNodePool")

try:
    from config import PARQUET_BATCH_SIZE, PARQUET_COMPRESSION
except Exception as _e171:
    silent_exc(_e171, where="nucleus/mnemosyne/PulseNodePool.py::<module>.36", level="debug")
    PARQUET_COMPRESSION = "snappy"  # ★第109批 T-109a：config 键缺失时回落
    PARQUET_BATCH_SIZE = 5000


# ★PHASE17-C3（2026-09-07）：冷存 compaction 的「触发最小文件数」单一事实来源。
#   修复前该阈值在 4 处各写各的、且互相矛盾：
#       :197  启动检查传入 max_files=2
#       :1427 写盘路径传入 max_files=20   ← 与上面差 10 倍
#       :186 / :1622 用硬编码 `<= 1` 做「无需合并」判断
#       :1603 / :1783 注释写「≥ 20」
#   后果：日志出现「发现 9 个历史小文件」却因 9 < 20 不触发合并的自相矛盾行为，
#        而冷存小文件累积正是 O(N²) 全量召回的根源（1000 节点 162.9s → 合并后 1.5s）。
#   现统一为常量 2：语义是「文件数 ≥ 2 才值得合并」（1 个文件合并无意义）。
COLD_COMPACT_MIN_FILES = 2


def m350_reload_stats_path(cold_dir: str | None = None) -> str:
    """★350：回载统计文件路径（与 `_m349_reload_stats_path` 同一口径）。

    珬微/350 开闸判定器要在心跳里读命中率，而心跳拿不到池实例。把路径规则
    放在池模块里（而不是在心跳里拼字符串），保证一个源。
    """
    _d = str(cold_dir or "data/knowledge/cold")
    return os.path.join(os.path.dirname(_d.rstrip(os.sep)) or _d, "reload_stats.json")


def m350_cold_index_evidence(cold_dir: str | None = None) -> dict:
    """★350：冷索引写入**实证**（开闸条件④）。

    能力边界（铁律196，必须说在前面）：本函数证的是「索引**里有由
    驱逐写入的条目**」，证不了「此刻能写」。故 `writable` 取值严格限于
    「条目数>0 且 mtime 可读」，余一律不立。
    """
    _d = str(cold_dir or "data/knowledge/cold")
    _p = _d.rstrip(os.sep) + ".index.json"
    try:
        with open(_p, "r", encoding="utf-8") as _f:
            _idx = json.load(_f)
        _n = len(_idx) if isinstance(_idx, (dict, list)) else 0
        _mt = os.path.getmtime(_p)
        return {"state": "ok", "writable": bool(_n > 0), "index_entries": _n,
                "index_mtime": _mt, "path": _p,
                "why": "" if _n > 0 else "冷索引为空（无写入实证）"}
    except FileNotFoundError:
        _module_logger.info("[350开闸] 冷索引不存在 path=%s（条件④不立）", _p)
        return {"state": "absent", "writable": False, "index_entries": 0,
                "index_mtime": None, "path": _p, "why": "冷索引不存在"}
    except Exception as _e:
        silent_exc(_e, where="PulseNodePool::m350_cold_index_evidence", level="debug")
        return {"state": "unreadable", "writable": None, "index_entries": None,
                "index_mtime": None, "path": _p, "why": "读不到不猜"}


def _m343_pg() -> str:
    """代次串（唯一取数口 `nucleus.proc_gen.proc_gen_str`；取不到记 unknown，不填 0）。"""
    try:
        from nucleus.proc_gen import proc_gen_str as _pgs
        return str(_pgs())
    except Exception as _e:
        # 取不到代次只降级为 unknown（**不填 0**，铁律：0 会被读成合法代次），但必须留痕
        silent_exc(_e, where="PulseNodePool::_m343_pg", level="debug")
        return "unknown"


class PulseNodePool(SilentLogMixin):
    """
    脉冲节点池（v9.5 适配版）
    
    所有知识节点在内存中的统一管理器。
    
    三层池:
        热池 (hot):  L2+L3 高频激活节点 —— 全内存，极速响应
        温池 (warm): L2 中频节点 + 活跃 L1 —— 内存缓存
        冷池 (cold): L1 低频历史节点 —— 按需加载/淘汰
    """

    # ★373刀4（B2 · 冷化阈值调档 P2）：max_warm 50000 → 15000（任务书区间
    #   9500—15000 的**保守端**）。
    #   ★更正（493.318）：此处原写「19,087 条 vs 15,000 溢出 4,087」。19,087 是 `mem`，
    #   即 `get_all()` = hot+warm+cold 之和，**不是 `_warm`**。按 12-12 生产 20,696 行
    #   实算：hot≈10,000（受 `_max_hot` 压制前 13,107）、warm≈8,955、cold≈4，warm 距
    #   `_max_warm=15,000` 差约 6,045 条，冷化链因阈值不可达而不触发——此结论不变，
    #   但分母与前提需以此为准。
    #   ★两处必须同改：`refresh_runtime_params()` 会拿 `config.RUNTIME_PARAMS
    #   ["nodepool_max_warm"]` 覆盖本默认值 —— 只改这里等于没改（热重载一跑就回 50000）。
    def __init__(self, max_hot: int = 10000, max_warm: int = 15000):
        """
        Args:
            max_hot: 热池最大节点数
            max_warm: 温池最大节点数
        """
        # 三层节点池
        self._hot: dict[str, PulseNode] = {}    # node_id → PulseNode
        self._warm: dict[str, PulseNode] = {}   # node_id → PulseNode
        self._cold: dict[str, PulseNode] = {}   # node_id → PulseNode（L1 冷缓存，可被驱逐）
        self._instinct: dict[str, PulseNode] = {}  # L4 本能节点池（独立存储，常驻内存）
        # 容量上限
        self._max_hot = max_hot
        self._max_warm = max_warm

        # 线程安全
        self._lock = threading.Lock()
        # ★v25.1吞吐量优化: 内容去重统计（用于知识质量反馈调速）
        self._content_add_total = 0
        self._content_dedup_total = 0

        # ★阶段B'新增：L1 冷存储分治配置（默认关闭，零侵入）
        #   _cold_storage_enabled: 是否启用冷池驱逐（由 use_cold_storage 开关控制）
        #   _max_cold_cache: 冷池内存缓存上限（超过则驱逐最久未激活节点）
        #   _cold_dir: 磁盘冷存目录（复用 Parquet L1 分区）
        #   _cold_evicted: 被驱逐的 node_id 集合（内存登记，用于快速判断是否已驱逐）
        #   _cold_stats: 召回命中率统计
        self._cold_storage_enabled = False
        self._max_cold_cache = 8000   # ★493.200C：5000→8000，避免运行期 L1 批量驱逐
        self._cold_dir = "data/knowledge/cold"
        self._cold_evicted: set[str] = set()
        self._last_cold_shrink_ts = 0.0  # ★第170批 C10：分位驱逐批间间隔戳（风暴防护）
        self._cold_stats = {"recall_hits": 0, "recall_misses": 0}
        # ★P1修复：冷节点召回失败聚合计数
        self._cold_recall_fail_count = 0
        self._cold_recall_fail_last_log = 0.0

        # ★第81批 T4：冷存批量写 buffer / 侧车索引 / compaction 协调（全部默认关/空，零侵入）
        self._cold_write_buffer: list = []          # 待落盘节点缓冲（攒批 flush 减碎文件）
        self._cold_buffer_lock = threading.Lock()   # 缓冲/索引独立锁（不与其他 self._lock 路径重入死锁）
        self._cold_index: dict = {}                 # node_id -> {file, rg, offset, level} 侧车索引
        self._cold_index_loaded = False             # 索引是否已加载/构建（懒加载）
        self._cold_compacting = False               # compaction 进行中标志：期间驱逐写只进 buffer，不碎写
        self._m231c_startup_cold_ready = threading.Event()  # ★r3.3c-r2 启动冷存就绪门
        self._m231c_startup_cold_error = None               # ★r3.3c-r4：启动 compaction 失败原因
        self._cold_last_flush_time = 0.0
        self._cold_compact_cooldown_until = 0.0
        self._cold_compact_fail_streak = 0
        # ★第162批刀3：侧车索引陈旧标记（S2 写失败/重建失败置位，成功重建复位；S3 新鲜度判定写入）
        self._cold_index_stale = False

        # ★P3-1新增：分层索引——按 evol_level 快速定位节点
        # 格式：{"L1": {node_id, ...}, "L2": {node_id, ...}, "L3": {node_id, ...}}
        self._level_index: dict[str, set] = {"L1": set(), "L2": set(), "L3": set()}
        # ★P3-1新增：路径前缀索引——按一级路径快速定位节点
        # 格式：{"/技术": {node_id, ...}, "/身份": {node_id, ...}, ...}
        self._path_index: dict[str, set] = {}
        # ★横向联系索引：语义关系反向索引（target_node_id → {(source_id, relation_type)}），
        # 懒构建 + 脏标记，支撑「谁关联了我」的反向横向遍历（此前横向联系仅存在于节点内部，无池级索引）。
        self._semantic_index: dict[str, set] = {}
        self._semantic_index_valid = False

        # 关联组件
        self.resonance_engine = None  # ResonanceEngine 实例
        # ★阶段C'新增：外置索引持久化器（可选，开关 use_external_index 开启时注入）
        self._index_store = None

        # 统计
        self._total_added = 0
        self._total_removed = 0
        self._total_activated = 0
        # ★493.293 刀B2：已淘汰节点 id（dict 按插入序，容量上限 2000），用于剔除指向它们的入边
        self._m293_doomed_ids = {}
        self._m293_edge_purged = 0
        # ★493.294 刀A：墓碑互斥（同内容回灌拦截）计数与最多 20 条被挡样本
        self._m294_blocked_replay = 0
        self._m294_revived = 0
        self._m294_blocked_samples = []
        # ===== 未来演化预留（v10.0 振荡场） =====
        self._field_strength = 1.0  # 振荡场强度 0.0-1.0（v10.0注入）

        # ★v23.0新增：赫布学习器引用
        self._hebbian_learner = None

        # ===== 第69批 T1: 冷热分离增强 =====
        # 访问频率跟踪: node_id → access_count
        self._access_count: dict[str, int] = {}
        # LRU 温缓存（OrderedDict，淘汰最久未访问）
        from collections import OrderedDict
        self._warm_lru: OrderedDict = OrderedDict()
        # 冷节点元数据（只存 node_id + evol_level + 文件位置，不加载完整节点）
        self._cold_metadata: dict[str, dict] = {}
        # 缓存命中率统计
        self._cache_stats = {"warm_hits": 0, "warm_misses": 0, "cold_loads": 0, "cache_shrinks": 0}
        # 冷热分离开关（默认开）
        self._hot_cold_enabled = True
        try:
            import config as _cfg69
            self._hot_cold_enabled = bool(getattr(_cfg69, "ENABLE_HOT_COLD_SEPARATION", True))
            self._warm_cache_size = int(getattr(_cfg69, "WARM_CACHE_SIZE", 10000))
            self._promotion_threshold = int(getattr(_cfg69, "NODE_PROMOTION_THRESHOLD", 100))
            self._demotion_threshold = int(getattr(_cfg69, "NODE_DEMOTION_THRESHOLD", 10))
            self._memory_warning_threshold = float(getattr(_cfg69, "MEMORY_USAGE_WARNING_THRESHOLD", 0.8))
        except Exception as _e171:
            silent_exc(_e171, where="nucleus/mnemosyne/PulseNodePool.py::__init__.215", level="debug")
            self._hot_cold_enabled = True
            self._warm_cache_size = 10000
            self._promotion_threshold = 100
            self._demotion_threshold = 10
            self._memory_warning_threshold = 0.8

    # ========== 框架注入 ==========

    def refresh_runtime_params(self):
        """★P1: 刷新运行时参数（热加载后调用）。"""
        try:
            import config as _cfg
            _rp = getattr(_cfg, 'RUNTIME_PARAMS', {})
            if 'nodepool_max_hot' in _rp and hasattr(self, '_max_hot'):
                self._max_hot = _rp['nodepool_max_hot']
            if 'nodepool_max_warm' in _rp and hasattr(self, '_max_warm'):
                self._max_warm = _rp['nodepool_max_warm']
            if 'nodepool_max_cold_cache' in _rp and hasattr(self, '_max_cold_cache'):
                self._max_cold_cache = _rp['nodepool_max_cold_cache']
        except Exception as e:
            silent_exc(e, where="nucleus.mnemosyne.PulseNodePool::refresh_runtime_params L176", level="debug")


    # ========== ★353刀3：冷化链可达性（T-冷化链可达性-1） ==========

    def set_max_warm(self, value: int, reason: str = "runtime") -> int:
        """温池上限**运行时钩子** —— 调阈值但**不硬改 config 默认值**。

        为什么需要这个钩子：`_max_warm` 原默认 50000，而生产池实测约 1.9 万节点，
        `_enforce_capacity` 里 `while len(self._warm) > self._max_warm` 在重启窗内
        **永远不成立** ⇒ warm→cold 这一段冷化链虽然代码存在，实际不可达。
        353 批当时星轨裁决「不硬改阈值」（先等重启窗压测圈数据再定档），故只提供
        **运行时旋钮**：压测/验证时把它调到当前温池附近，即可让链路真正跑起来，
        且不留任何持久化副作用（`refresh_runtime_params()` 一调即回配置值）。

        ★373刀4：上面的「不硬改」**已被 373 任务书取代**（小林 2026-10-27 批准
        「调档落 9500—15000 保守端」）⇒ 默认值已改 15000（见 `__init__` 处注释），
        本钩子语义随之从「唯一手段」降为「运行时微调」（压测时临时下探、验完调回）。

        Args:
            value: 新的温池上限（必须 ≥1；非法值原样保留并告警，不静默吞掉）。
            reason: 留痕用（`stress` / `verify` / `runtime` …）。
        """
        try:
            _v = int(value)
        except Exception as e:
            silent_exc(e, where="nucleus.mnemosyne.PulseNodePool::set_max_warm L235", level="debug")
            _module_logger.warning("[353冷化] 阈值钩子被拒：value 非整数 %r", value)
            return self._max_warm
        if _v < 1:
            _module_logger.warning("[353冷化] 阈值钩子被拒：value=%d 非法（须 ≥1）", _v)
            return self._max_warm
        _old = int(self._max_warm or 0)
        self._max_warm = _v
        _module_logger.info(
            "[353冷化] 阈值钩子 max_warm=%d→%d reason=%s 当前温池=%d",
            _old, _v, reason or "runtime", len(self._warm))
        return self._max_warm

    def cold_chain_reachability(self) -> dict:
        """冷化链可达性自检（**只读**，不改任何状态）。

        判据只有一条：温池溢出条件 `len(_warm) > _max_warm` 此刻能不能成立。

        Returns:
            {"verdict": "ok" | "blocked:<原因>", "reachable": bool,
             "max_warm": int, "warm": int, "hot": int, "cold": int,
             "growth_to_trigger": int, "cold_storage_enabled": bool}
            `growth_to_trigger` = 还要再进多少条温池节点才会触发冷化（0 = 已触发条件）。
        """
        try:
            _warm = len(self._warm)
            _hot = len(self._hot)
            _cold = len(self._cold)
            _max_warm = int(self._max_warm or 0)
        except Exception as e:
            silent_exc(e, where="nucleus.mnemosyne.PulseNodePool::cold_chain_reachability L262", level="debug")
            return {"verdict": "blocked:inspect_failed", "reachable": False}
        if _max_warm <= 0:
            _verdict = "blocked:max_warm_invalid"
        elif _warm > _max_warm:
            _verdict = "ok"
        else:
            _verdict = "blocked:max_warm_unreachable"
        return {
            "verdict": _verdict,
            "reachable": _verdict == "ok",
            "max_warm": _max_warm,
            "warm": _warm,
            "hot": _hot,
            "cold": _cold,
            "growth_to_trigger": max(0, _max_warm - _warm + 1),
            "cold_storage_enabled": bool(getattr(self, "_cold_storage_enabled", False)),
        }

    def set_resonance_engine(self, engine):
        """注入共振引擎，用于自动维护索引"""
        self.resonance_engine = engine

    def set_hebbian_learner(self, learner):
        """★v23.0新增：注入赫布学习器，节点激活时通知"""
        self._hebbian_learner = learner

    def sync_hebbian_weight(self, node_id: str, node=None) -> float:
        """★A-16（2026-09-08）：把赫布学习器学到的共现权重**回写**到节点
        `hebbian_weight` 字段（共振引擎记忆维关键词通道会读它，占该通道 30%）。

        ★断裂诊断结论（先确认、后修复）：
            回写链路**未完全断裂**——v23.0 已在 `get()` 内联实现"激活 → 取平均连接
            权重 → 写回节点"。但存在两个真实缺陷：
            ① 覆盖面窄：只有 `get()` 一条路径回写，其他激活路径不回写；
            ② 只增不减：用 `max(旧值, 新值)`，赫布衰减（apply_decay）后节点
               权重永远降不下来，陈旧共现关系被永久固化。
            本方法修复②（改为**可升可降**的 EMA 平滑），并把回写抽成公共方法
            供其他激活路径复用（①的扩展点保留，不改动现有调用点行为）。

        Args:
            node_id: 节点ID
            node: 可选，直接给节点对象（省一次查找）

        Returns:
            回写后的 hebbian_weight（0.0 表示未回写）
        """
        _learner = getattr(self, "_hebbian_learner", None)
        if _learner is None or not getattr(_learner, "is_enabled", lambda: False)():
            return 0.0
        _node = node
        if _node is None:
            with self._lock:
                _node = (self._hot.get(node_id) or self._warm.get(node_id)
                         or self._cold.get(node_id))
        if _node is None:
            return 0.0
        try:
            _conns = _learner.get_node_connections(node_id)
            _target = (sum(_conns.values()) / len(_conns)) if _conns else 0.0
            _old = float(getattr(_node, "hebbian_weight", 0.0) or 0.0)
            # EMA 平滑（α=0.3）：既跟随衰减下降，又不过度震荡
            _new = round(_old * 0.7 + _target * 0.3, 4) if _conns else round(_old * 0.9, 4)
            _new = max(0.0, min(1.0, _new))
            if abs(_new - _old) > 1e-6:
                _node.hebbian_weight = _new
            return _new
        except Exception as e:
            silent_exc(e, where="nucleus.mnemosyne.PulseNodePool::sync_hebbian_weight L228", level="debug")
            return 0.0

    def set_index_store(self, index_store):
        """★阶段C'新增：注入外置索引持久化器（可选）。None 表示不启用磁盘索引副本。"""
        self._index_store = index_store

    def get_index_store(self):
        """★阶段C'新增：返回外置索引持久化器（可能为 None）。"""
        return self._index_store

    def set_cold_storage(self, enabled: bool, max_cold_cache: int = 5000,
                         cold_dir: str = "data/knowledge/cold"):
        """★阶段B'新增：配置 L1 冷存储分治。

        Args:
            enabled: 是否启用冷池驱逐（use_cold_storage 开关）
            max_cold_cache: 冷池内存缓存上限
            cold_dir: 磁盘冷存目录（复用 Parquet L1 分区，实际写 parquet_dir）
        """
        self._cold_storage_enabled = enabled
        self._max_cold_cache = max_cold_cache
        self._cold_dir = cold_dir
        # ★R4修复（P1）：S4 原实现只在「冷存写盘满10次」时才检查 compaction，
        #   但真实运行数据显示该门槛几乎不可达——
        #   温池上限 max_warm=50000（config.py:176），7小时运行远未填满，
        #   _write_cold_node_to_disk 调用次数为个位数，检查从未发生。
        #   而「文件数」是跨进程持久化的状态（历史已累积330个parquet），
        #   进程重启后不检查就永远不会发现它们，S4 收益归零。
        #   故在此处（冷存启用时）补一次启动检查：合并历史遗留的小文件。
        #   用 daemon 后台线程执行，避免阻塞启动；失败不影响主流程。
        if enabled:
            try:
                # ★第81批 T4：灰度开关 COLD_DISABLE_STARTUP_COMPACT（默认 False）。
                #   测试场景（A6 构造 2000/1000 历史碎文件需确定性地「先计数再手动 compaction」）
                #   需关闭后台 daemon 以消除与手动 compact 的竞态；生产默认 False（daemon 照常运行）。
                if self._m81_cold_cfg("COLD_DISABLE_STARTUP_COMPACT", False):
                    _module_logger.debug(
                        "冷存启动compaction检查被 COLD_DISABLE_STARTUP_COMPACT 关闭（测试/降级用）")
                    self._m231c_startup_cold_ready.set()
                else:
                    _t = threading.Thread(
                        target=self._startup_cold_compaction_check,
                        name="冷存启动compaction检查",
                        daemon=True,
                    )
                    _t.start()
                    # ★第81批 T4-④：可选有界同步等待（默认 0 = 不阻塞启动）。
                    #   生产冷存开关为 False、零爆炸半径；仅在显式配置 >0 时才阻塞等待，
                    #   保证「先 compaction 后 lazy/驱逐」顺序，消除「边合并边碎写」。
                    _wait = self._m81_cold_cfg("COLD_STARTUP_COMPACT_WAIT_SECONDS", 0.0)
                    if _wait and _wait > 0:
                        _t.join(timeout=float(_wait))
            except Exception as _e:
                _module_logger.debug(f"冷存启动compaction检查线程启动失败(忽略): {_e}")
                self._m231c_startup_cold_ready.set()

    def _startup_cold_compaction_check(self) -> None:
        """★R4：启动时检查冷存小文件数，超阈值则异步合并。

        与写盘路径的定期检查互补：写盘路径覆盖「新增文件」，
        此处覆盖「历史遗留文件」（进程重启后仍然存在的旧小文件）。
        """
        try:
            _count = self.count_cold_parquet_files()
            # ★PHASE17-C3：与 maybe_compact_cold_storage 共用同一阈值常量
            if _count < COLD_COMPACT_MIN_FILES:
                _module_logger.info(f"冷存启动检查: parquet文件数={_count}，无需合并")
                return
            _module_logger.info(
                f"冷存启动检查: 发现{_count}个历史parquet小文件，触发后台合并"
                f"（未合并时全量召回为O(N²)复杂度）")
            # ★P2-1修复（第十批）：启动检查阈值与「无需合并」判断对齐。
            #   原 max_files=20 导致「发现 9 个历史小文件」却因 9 < 20 而不触发合并，
            #   与上方「发现>1个即触发后台合并」的注释意图自相矛盾。
            #   9 个文件已产生 O(N²) 全量召回开销，应合并。改为 max_files=2：
            #   只要 > 1 个文件（即确有合并价值）就触发，与启动判断语义一致。
            # ★PHASE17-C3：改用统一常量 COLD_COMPACT_MIN_FILES，避免再次漂移。
            _result = self.maybe_compact_cold_storage(max_files=COLD_COMPACT_MIN_FILES)
            if _result.get("triggered"):
                if not _result.get("success", True):
                    self._m231c_startup_cold_error = (
                        f"startup_cold_compaction_failed:{_result.get('reason')}")
                    _module_logger.error(
                        f"[493.231C r3.3c-r4b] startup_cold_compaction_failed "
                        f"reason={_result.get('reason')}")
                else:
                    _module_logger.info(f"冷存启动compaction完成: {_result}")
            else:
                _module_logger.info(
                    f"冷存启动compaction未触发: {_result}")
        except Exception as _e:
            self._m231c_startup_cold_error = f"startup_cold_compaction_failed:{_e}"
            _module_logger.error(
                f"[493.231C r3.3c-r4b] startup_cold_compaction_failed {type(_e).__name__}: {_e}")
        finally:
            self._m231c_startup_cold_ready.set()

    def is_cold_storage_enabled(self) -> bool:
        """★阶段B'新增：返回冷存储分治是否启用。"""
        return self._cold_storage_enabled

    def save_index_snapshot(self) -> dict[str, bool]:
        """★阶段C'新增：把当前内存三类索引全量落盘到外置索引表。

        仅在注入 index_store 时生效；未注入返回空 dict（零副作用）。
        """
        if self._index_store is None:
            return {}
        self._ensure_semantic_index()
        with self._lock:
            _level = {k: set(v) for k, v in self._level_index.items()}
            _path = {k: set(v) for k, v in self._path_index.items()}
            _semantic = {k: set(v) for k, v in self._semantic_index.items()}
        return self._index_store.save_all(_level, _path, _semantic)

    def load_index_async(self, on_done=None) -> None:
        """★阶段C'新增：异步从外置索引表加载索引副本（不阻塞，不改变内存索引）。

        注意：C' 阶段此方法仅加载「磁盘索引副本」供对账/观测，
        不回填内存索引（回填属阶段 B' 冷存储召回职责）。
        """
        if self._index_store is not None:
            self._index_store.load_async(on_done=on_done)

    # ========== 公开快照接口（P0-批次3：替代跨器官私有穿透 AP1/规则14） ==========
    def snapshot_active_nodes(self) -> list:
        """线程安全快照：返回热/温层所有节点的副本列表。
        替代跨器官直接穿透 self._lock/_hot/_warm。"""
        with self._lock:
            return list(self._hot.values()) + list(self._warm.values())

    # ========== 未来演化预留（v10.0 振荡场） ==========

    def set_field_strength(self, strength: float):
        """
        【预留 v10.0】设置振荡场强度，调制节点激活阈值。
        
        场强度影响:
            - 场强高(>0.8)：冷池节点更容易被激活并提升到温池
            - 场强中(0.4-0.8)：正常激活行为
            - 场强弱(<0.4)：仅热池节点可被有效激活，温/冷池节点激活阈值提高
        
        Args:
            strength: 场强度 0.0-1.0
        """
        self._field_strength = max(0.0, min(1.0, strength))

    # ========== 节点增删改查 ==========
    # ===== ★493.294 刀A：墓碑互斥（防"删了又回灌"） =====

    def _m294_maybe_summary(self) -> None:
        """每 50 次拦截/复活打一条汇总 INFO（墓碑总数取当前内存口径）。"""
        _n = (getattr(self, "_m294_blocked_replay", 0)
              + getattr(self, "_m294_revived", 0))
        if _n and _n % 50 == 0:
            try:
                _k = len(self._m208_load_tombstone() or {})
            except Exception as _e:
                silent_exc(_e, where="PulseNodePool._m294_maybe_summary[tomb_count]", level="debug")
                _k = -1
            _module_logger.info(
                "[493.294] 墓碑互斥: 拦截回灌=%d 复活=%d 墓碑总数=%d",
                getattr(self, "_m294_blocked_replay", 0),
                getattr(self, "_m294_revived", 0), _k)

    def m294_blocked_samples(self) -> list:
        """493.294 刀A-4：被挡样本（最多 20 条：node_id/reason/chash/source_organ）。"""
        return list(getattr(self, "_m294_blocked_samples", []) or [])

    def _m297_node_alive(self, node_id: str) -> bool:
        """493.297 刀2：节点是否仍在库（内存三池 ∪ L4 本能 ∪ 冷索引 ∪ 冷驱逐登记）。

        性能红线：全部是 dict/set 成员判断；`_cold_index` 若尚未加载（None）**不强制加载**。
        """
        if not node_id:
            return False
        if (node_id in getattr(self, "_hot", {}) or node_id in getattr(self, "_warm", {})
                or node_id in getattr(self, "_cold", {})
                or node_id in getattr(self, "_instinct", {})):
            return True
        if node_id in getattr(self, "_cold_evicted", set()):
            return True
        _idx = getattr(self, "_cold_index", None)
        if isinstance(_idx, (dict, set)) and node_id in _idx:
            return True
        return False

    def _m294_replay_gate(self, node) -> bool:
        """493.294 刀A-2：入库前墓碑互斥判定，True=拦截（返回 "" 由 add 负责）。

        严格按任务书判定表顺序：
          不在墓碑 → 放行；墓碑无 chash（历史条目）→ 放行；
          m198_purge 且 chash 相同 → 拦截；chash 相同但 reason 非 m198_purge → 放行；
          chash 不同 → 放行并删除墓碑条目（复活）。
        异常一律放行（不因闸本身出错而堵住写入）。
        """
        try:
            _nid = getattr(node, "node_id", "")
            if not _nid:
                return False
            # ★493.295 刀7a / ★493.297 刀2：节点仍在库（含冷索引/冷驱逐/L4）
            #   ⇒ 墓碑是错账，删墓碑放行（不拦节点更新）
            if self._m297_node_alive(_nid):
                _t_live = self._m208_load_tombstone()
                if isinstance(_t_live, dict) and _nid in _t_live:
                    _t_live.pop(_nid, None)
                    self._m295_self_healed = getattr(self, "_m295_self_healed", 0) + 1
                    _module_logger.info(
                        "[493.295] 墓碑错账自愈 node_id=%s (节点仍在池中) 累计=%d",
                        _nid, self._m295_self_healed)
                    # 错账条目当场落盘，避免重启窗口内复现
                    self._m208_flush_tombstone(force=True)
                return False
            _t = self._m208_load_tombstone()
            _e = _t.get(_nid) if isinstance(_t, dict) else None
            if not isinstance(_e, dict):
                return False
            _old = _e.get("chash")
            if _old is None:
                return False          # 历史条目：向后兼容，先止血未来
            _new = hashlib.sha1(
                str(getattr(node, "value", "") or "").encode("utf-8")).hexdigest()[:16]
            if str(_old) == _new:
                if str(_e.get("reason") or "") == "m198_purge":
                    self._m294_blocked_replay = getattr(self, "_m294_blocked_replay", 0) + 1
                    _samples = getattr(self, "_m294_blocked_samples", None)
                    if _samples is None:
                        _samples = []
                        self._m294_blocked_samples = _samples
                    if len(_samples) < 20:
                        _samples.append({
                            "node_id": _nid,
                            "reason": str(_e.get("reason") or ""),
                            "chash": _new,
                            "source_organ": str(getattr(node, "source_organ", "")),
                        })
                    _module_logger.warning(
                        "[493.294] 墓碑拦截回灌 node_id=%s reason=%s chash=%s "
                        "source=%s 累计=%d",
                        _nid, _e.get("reason"), _new,
                        getattr(node, "source_organ", ""),
                        self._m294_blocked_replay)
                    self._m294_maybe_summary()
                    return True
                return False          # 同内容但非压缩类删除：保守放行
            # chash 不同 → 视为复活（合法重建），删墓碑条目
            _t.pop(_nid, None)
            self._m294_revived = getattr(self, "_m294_revived", 0) + 1
            _module_logger.info(
                "[493.294] 墓碑复活 node_id=%s old_chash=%s new_chash=%s 累计=%d",
                _nid, _old, _new, self._m294_revived)
            # ★493.295 刀7b：复活必须立即落盘——只 pop 内存时，重启窗口内条目复现，
            #   节点却已入库，又造一对「墓碑∩主库」。用 force 是因为 7-3 判据要求
            #   复活后直接读文件即可见（2s 节流可能刚好跳过），复活本身是低频事件。
            self._m208_flush_tombstone(force=True)
            self._m294_maybe_summary()
            return False
        except Exception as _e:
            silent_exc(_e, where="PulseNodePool._m294_replay_gate", level="debug")
            return False

    def _m49471_all_writes_on(self) -> bool:
        """★493.471 L17：墓碑全写入收口开关（默认关）。"""
        try:
            import config as _c49471t
            return bool(getattr(_c49471t, "M49471_TOMBSTONE_ALL_WRITES", False))
        except Exception as _e49471t:
            silent_exc(_e49471t, "PulseNodePool._m49471_all_writes_on", level="debug")
            return False

    def _m49471_write_guard(self, node) -> bool:
        """开关开时对旁路写路径统一查墓碑（复用 _m294_replay_gate 口径）。"""
        if not self._m49471_all_writes_on():
            return False
        return bool(self._m294_replay_gate(node))

    def add(self, node: PulseNode) -> str:
        """
        添加一个节点到池中。
        
        自动分配到合适的池层:
            - L3 节点 → 热池
            - L2 节点 → 热池（高频）或 温池
            - L1 节点 → 温池（活跃）或 冷池
            
        Args:
            node: PulseNode 实例
            
        Returns:
            node_id
        """
        # ★第162批 刀6：节点 state 取值校验（非法值拒绝入库并记日志）。
        #   合法取值见 PulseNode.VALID_STATES = (active, dormant, locked)。
        #   构造函数只产生合法值，本校验为入库前的防御性闸门；
        #   命中即跳过写入、留 WARNING 并返回空串（调用方视为未入库）。
        if not PulseNode.is_valid_state(getattr(node, "state", None)):
            _module_logger.warning(
                "[刀6状态校验] 拒绝入库非法 state 节点: node_id=%s state=%r "
                "（合法取值 %s）",
                getattr(node, "node_id", "?"), getattr(node, "state", None),
                list(PulseNode.VALID_STATES))
            return ""
        # ★主线第12批 T4/P2-31：调用点①「知识写入前」轻量质量检查（采样 INFO）。
        #   灰度 ENABLE_DATA_QUALITY_GUARD_CHECKPOINTS；关闭/异常 → 完全跳过，零副作用。
        #   热路径保护：采样计数命中才调用 Guard，避免逐节点开销。
        try:
            import config as _cfg_dq_pool
            if getattr(_cfg_dq_pool, "ENABLE_DATA_QUALITY_GUARD_CHECKPOINTS", False):
                _c = getattr(self, "_dqg_check_seq", 0) + 1
                self._dqg_check_seq = _c
                if _c % 50 == 0:  # 每 50 次写入检查一次，避免刷屏与开销
                    from nucleus.knowledge.DataQualityGuard import (
                        get_data_quality_guard as _gdq_pool,
                    )
                    _c342 = _gdq_pool().check_node(node, context="知识写入前")
                    # ★493.342 刀3：S3 疑似问题节点 ⇒ 不落库（已写 suspect_S3.jsonl）
                    if _c342.get("block_write"):
                        return ""
        except Exception as _e:
            # ★第51批 T4（P2-355）：原为裸 ``pass`` → 显式留痕（质量守卫须可观测）
            _module_logger.debug(
                "[T4留痕] 知识写入前质量检查异常已忽略: %s: %s",
                type(_e).__name__, _e)


        # ★第160批 下下 刀1（T-污染封堵-1）：知识写入前占位符字面量拦截。
        #   复用 PlaceholderSanitizer.contains_placeholder_literal（唯一口径，
        #   见 160上A 刀1 运行时判据），命中即视为污染 → 跳过本次写入（不进池），
        #   打 DEBUG 留痕，可回滚。受 KNOWLEDGE_FUSION_SKIP_PLACEHOLDER 门控
        #   （与「融合层占位符封堵」同一开关；False 即退回零拦截）。
        import config as _cfg
        if getattr(_cfg, "KNOWLEDGE_FUSION_SKIP_PLACEHOLDER", False):
            from nucleus.knowledge.PlaceholderSanitizer import (
                contains_placeholder_literal as _is_ph_literal,
            )
            _ph_val = getattr(node, "value", None)
            if _ph_val and _is_ph_literal(_ph_val):
                _module_logger.debug(
                    "[刀1拦截] 含占位符字面量节点跳过写入: node_id=%s",
                    getattr(node, "node_id", "?"))
                return node.node_id
        # ★493.294 刀A：墓碑互斥——同内容回灌拦截（判定表见 _m294_replay_gate）
        if self._m294_replay_gate(node):
            return ""
        # ★493.293 刀B2：入库前先剔掉指向已淘汰节点的入边（只删边，不动新节点）
        self._m293_purge_inbound_edges([node])
        with self._lock:
            node_id = node.node_id
            # ★知识污染治理：钳制信任分到 [0, 100]，堵住快照恢复/越界写入的异常信任分
            try:
                node.trust_score = max(0.0, min(100.0, float(node.trust_score)))
            except Exception as _e:
                silent_exc(_e, where="PulseNodePool.add[424刀1]", level="debug")
                node.trust_score = 50.0

            # ===== 幂等检查 =====
            if node_id in self._hot or node_id in self._warm or node_id in self._cold:
                # 已存在，仅更新索引（如果缺失）
                if self.resonance_engine:
                    existing = (self._hot.get(node_id) or
                                self._warm.get(node_id) or
                                self._cold.get(node_id))
                    if existing:
                        try:
                            self.resonance_engine.index_node(existing.to_dict())
                        except Exception as e:
                            _module_logger.warning(f"索引更新失败(幂等): {e}")
                return node_id  # 幂等：不重复添加
            # ===== 幂等检查结束 =====

            # ===== 内容级去重（所有层级，按层级调整阈值）=====
            # 相同/高度相似内容不重复存储，合并到已有节点（提升信任）
            # L1: 阈值70%, 检查100节点; L2: 阈值75%, 检查50节点; L3: 阈值80%, 检查30节点
            if node.keywords:
                self._content_add_total += 1
                _dup_merged = self._try_merge_duplicate(node)
                if _dup_merged:
                    return node_id  # 已合并到已有节点，不重复添加
            # ===== 内容级去重结束 =====

            # 确定目标池
            target_pool = self._determine_pool(node)

            # 添加到目标池
            target_pool[node_id] = node

            # 同步到共振引擎索引
            if self.resonance_engine:
                try:
                    self.resonance_engine.index_node(node.to_dict())
                except Exception as e:
                    _module_logger.warning(f"索引更新失败(新增): {e}")
            # ★P3-1新增：更新分层索引和路径索引
            self._update_index_on_add(node)
            self._m71_influx_write("node_modified", node_id, "create", "-", "created")

            # ★知识体系·容量治理：热/温池超限时逐级降级，防止上百亿规模下内存无界增长
            self._enforce_capacity()

            # ★阶段B'：冷池超限时驱逐最久未激活节点到磁盘
            if (self._cold_storage_enabled
                    and target_pool is self._cold
                    and len(self._cold) > self._max_cold_cache):
                self._enforce_cold_cache()

            # ★T1: 温缓存LRU淘汰 + 内存保护
            if self._hot_cold_enabled:
                self._enforce_warm_lru()
                self._shrink_cache()

            self._dual_write_neo4j_node(node, "add")
            self._total_added += 1
            return node_id

    def _try_merge_duplicate(self, node: PulseNode) -> bool:
        """内容级去重：检查是否已有相同/高度相似内容的节点。

        如果找到相似节点，提升其信任分并返回True（不重复添加）。
        按层级调整阈值和检查范围：
        - L1: 关键词重叠>=70%, 检查100节点
        - L2: 关键词重叠>=75%, 检查50节点
        - L3: 关键词重叠>=80%, 检查30节点
        """
        try:
            _new_kws = {str(k).lower() for k in (node.keywords or []) if k}
            if not _new_kws:
                return False

            _new_val = str(node.value or '')[:200]
            _path = getattr(node, 'space_path', '/') or '/'
            _level = getattr(node, 'evol_level', '')

            # 按层级调整阈值和检查范围
            if _level == PulseNode.EVOL_L3:
                _kw_threshold = 0.80
                _max_candidates = 30
            elif _level == PulseNode.EVOL_L2:
                _kw_threshold = 0.75
                _max_candidates = 50
            else:
                _kw_threshold = 0.70
                _max_candidates = 100

            # 在同路径同层级节点中查找相似内容
            _candidates = []
            for _pool in (self._hot, self._warm, self._cold):
                for _n in _pool.values():
                    if getattr(_n, 'evol_level', '') != _level:
                        continue
                    if (getattr(_n, 'space_path', '/') or '/') != _path:
                        continue
                    _candidates.append(_n)
                    if len(_candidates) >= _max_candidates:
                        break
                if len(_candidates) >= _max_candidates:
                    break

            for _existing in _candidates:
                _ex_kws = {str(k).lower() for k in (_existing.keywords or []) if k}
                if not _ex_kws:
                    continue
                _overlap = len(_new_kws & _ex_kws) / max(1, len(_new_kws | _ex_kws))
                if _overlap >= _kw_threshold:
                    _ex_val = str(_existing.value or '')[:200]
                    _val_overlap = 0
                    if _new_val and _ex_val:
                        _new_chars = set(_new_val)
                        _ex_chars = set(_ex_val)
                        _val_overlap = len(_new_chars & _ex_chars) / max(1, len(_new_chars | _ex_chars))
                    if _val_overlap >= 0.6 or _overlap >= 0.85:
                        _old_trust = getattr(_existing, 'trust_score', 50.0)
                        _new_trust = getattr(node, 'trust_score', 50.0)
                        _existing.trust_score = min(95.0, max(_old_trust, _new_trust) + 2.0)
                        _existing.activate()
                        # ★493.227A：合并继承记账列（只增不减，不改 value/keywords/trust 既有逻辑）
                        try:
                            _sc_new227 = int(getattr(node, "source_count", 0) or 0)
                            _sc_old227 = int(getattr(_existing, "source_count", 0) or 0)
                            if _sc_new227 > _sc_old227:
                                _existing.source_count = _sc_new227
                                _n227 = int(getattr(self, "_m227a_logged", 0) or 0)
                                if _n227 < 5:
                                    self._m227a_logged = _n227 + 1
                                    _module_logger.debug(
                                        f"[493.227A] 合并继承 source_count: {_sc_old227}→{_sc_new227}")
                            # ★493.228B：先剥离旧正文模板、再条件式打 v2（仅 L2/L3）
                            if _level in (PulseNode.EVOL_L2, PulseNode.EVOL_L3):
                                _oldv228 = str(getattr(_existing, "value", "") or "")
                                _newv228, _did228 = strip_template_compat(_oldv228)
                                if _did228:
                                    _existing.value = _newv228
                                    if hasattr(_existing, "_update_checksum"):
                                        _existing._update_checksum()
                                    _n228 = int(getattr(self, "_m228a_logged", 0) or 0)
                                    if _n228 < 3:
                                        self._m228a_logged = _n228 + 1
                                        _module_logger.debug(
                                            f"[493.228A] 旧正文去模板: {len(_oldv228)}→{len(_newv228)} "
                                            f"路径={_path}")
                                if (not str(getattr(_existing, "template_version", "") or "")
                                        and not has_template_compat(getattr(_existing, "value", ""))):
                                    _existing.template_version = "v2"
                        except Exception as _e227a:
                            silent_exc(_e227a, where="PulseNodePool._try_merge_duplicate[227A]", level="debug")
                        # ★第83批 T-a1：内容去重是高频事件（实测 19:33 一分钟 1286 条 INFO）。
                        #   A·信任顶格（_old_trust >= 95）无实质变化 → 降 DEBUG（消灭 39.3% 噪音）；
                        #   C·信任有提升的合并按 space_path 做 1 分钟节流，同路径只留首条 INFO；
                        #   运行监控口径以聚合指标 get_content_dedup_rate() 为准，不依赖逐条 INFO。
                        _m83_msg = (
                            f'内容去重: 合并到已有节点(信任{_old_trust:.0f}->'
                            f'{_existing.trust_score:.0f}, 重叠={_overlap:.0%})')
                        if _old_trust >= 95.0:
                            _module_logger.debug(_m83_msg)
                        else:
                            _m83_now = time.time()
                            _m83_seen = getattr(self, '_m83_dedup_log_ts', None)
                            if _m83_seen is None:
                                _m83_seen = {}
                                self._m83_dedup_log_ts = _m83_seen
                            if _m83_now - _m83_seen.get(_path, 0.0) >= 60.0:
                                _m83_seen[_path] = _m83_now
                                _module_logger.info(_m83_msg)
                            else:
                                _module_logger.debug(_m83_msg)
                        self._content_dedup_total += 1
                        return True
        except Exception as e:
            _module_logger.debug(f'内容去重检查异常: {e}')
        return False

    def get_content_dedup_rate(self) -> float:
        """★v25.1吞吐量优化: 获取内容去重率（0.0-1.0）。

        去重率高表示知识趋于饱和，应减慢学习速度；
        去重率低表示有大量新知识，可加快学习速度。
        """
        if self._content_add_total == 0:
            return 0.0
        return min(1.0, self._content_dedup_total / max(1, self._content_add_total))

    # ========== 任务8（2026-09-08）：按 value 定位 + 路径迁移 ==========
    # 背景（真实根因，已逐行核实）：PulseNode.node_id = _generate_id(value, source_organ)
    # 是**确定性**的。当一条 SEED 记忆「改了 space_path、value 一字未动」时，
    # 重启注入算出的 node_id 与快照恢复的旧节点**完全相同**，
    # add() 的幂等检查（:294）命中后直接 return，新路径永远不生效
    # → C+D 阶段的「共振引擎」节点仍停留在旧路径 /自我/架构/共振引擎，
    #   而「五维共振」因 D-1 微调了 value → node_id 变化 → 注入成功。
    #   这一差异正是星轨观察到的「一个成功一个失败」的根因。
    # 处置原则：**路径迁移而非删除**（宪法红线：不删知识节点）。
    # 本组方法把脏活全部下沉到节点池，调用方（main._inject_seed_memories）只加调用。
    def find_by_value(self, value: str, level: str | None = None,
                      fuzzy: bool = False,
                      threshold: float = 0.90) -> PulseNode | None:
        """按 value 查找已存在的等价节点（**跨路径**，这正是 add() 内容去重做不到的地方）。

        用途：注入/写入前判断「同一份知识是不是已经躺在别的旧路径下」，
        若是则交给 update_node_path() 迁移，而不是再建一条重复节点。

        匹配策略（两阶段）：
            1) 精确匹配：value 字符串完全相同 → 立即返回（默认行为，零误判）
            2) 模糊匹配：仅当 fuzzy=True 时启用，取字符集 Jaccard 相似度最高
               且 >= threshold 的候选（用于 value 被轻微改写过的场景）

        Args:
            value:      目标 value
            level:      限定演化层（如 PulseNode.EVOL_L3）；None 表示不限
            fuzzy:      是否允许模糊匹配；默认 False——宁可漏迁，不可误迁其他节点
            threshold:  模糊匹配阈值（字符集 Jaccard），默认 0.90

        Returns:
            命中的 PulseNode；未命中返回 None
        """
        _target = str(value or "").strip()
        if not _target:
            return None
        with self._lock:
            _target_chars = set(_target)
            _best: PulseNode | None = None
            _best_score = 0.0
            for _pool in (self._hot, self._warm, self._cold, self._instinct):
                for _n in _pool.values():
                    if level and getattr(_n, "evol_level", "") != level:
                        continue
                    _v = str(getattr(_n, "value", "") or "").strip()
                    if not _v:
                        continue
                    if _v == _target:
                        return _n  # 精确命中，直接返回（不容置疑）
                    if not fuzzy:
                        continue
                    _ch = set(_v)
                    if not _ch:
                        continue
                    _score = len(_target_chars & _ch) / max(1, len(_target_chars | _ch))
                    if _score >= threshold and _score > _best_score:
                        _best, _best_score = _n, _score
            return _best

    def update_node_path(self, node_id: str, new_space_path: str) -> bool:
        """迁移单个节点的 space_path（**不删节点**），并重建路径索引与共振索引。

        重建范围（星轨开工批准要求）：
            - 池内路径前缀索引 _path_index（旧前缀摘除 → 新前缀加入）
            - 层级索引 _level_index（经 _update_index_on_remove/add 同步）
            - 共振引擎 _space_index / _freq_index（旧路径条目移除 → 按新路径重建）
            - 外置索引 WAL（若启用，由上述两个 _update_index_on_* 自动 record_change）

        Args:
            node_id:        目标节点 id
            new_space_path: 目标路径

        Returns:
            True  幂等（路径已是目标值）或迁移成功
            False 节点不存在 / 参数非法（不抛异常，调用方降级为正常新建）
        """
        _new = str(new_space_path or "").strip() or "/"
        if not node_id:
            return False
        with self._lock:
            node = (self._hot.get(node_id) or self._warm.get(node_id)
                    or self._cold.get(node_id) or self._instinct.get(node_id))
            if node is None:
                return False
            _old = str(getattr(node, "space_path", "/") or "/")
            if _old == _new:
                return True  # 幂等：无需迁移
            # 1) 先按**旧路径**摘索引（必须早于写入新路径，否则摘的是新路径、旧条目泄漏）
            try:
                self._update_index_on_remove(node)
            except Exception as e:
                _module_logger.warning(f"[路径迁移] 旧索引摘除失败(已忽略): {e}")
            # 2) 写入新路径
            node.space_path = _new
            self._m71_influx_write("node_modified", node_id, "space_path", _old, _new)
            # 3) 共振引擎：移除旧路径条目 → 按新路径重建
            if self.resonance_engine is not None:
                try:
                    if hasattr(self.resonance_engine, "remove_node"):
                        self.resonance_engine.remove_node(node_id, space_path=_old)
                    self.resonance_engine.index_node(node.to_dict())
                except Exception as e:
                    _module_logger.warning(f"[路径迁移] 共振索引重建失败(已忽略): {e}")
            # 4) 按新路径重建池内索引 + 外置索引 WAL
            try:
                self._update_index_on_add(node)
            except Exception as e:
                _module_logger.warning(f"[路径迁移] 新索引构建失败(已忽略): {e}")
            self._dual_write_neo4j_node(node, "update")
            _module_logger.info(
                f"[种子记忆] 路径迁移: {_old}→{_new}, node_id={node_id}"
            )
            return True

    def get_quality_flag(self, node_id: str) -> str | None:
        """★493.222A：向量层 quality_flag provider（读内存节点，O(1)；无则 None）。"""
        _nid = str(node_id or "")
        if not _nid:
            return None
        try:
            with self._lock:
                for _pool in (self._hot, self._warm, self._cold):
                    _n = _pool.get(_nid)
                    if _n is not None:
                        _f = getattr(_n, "quality_flag", None)
                        return str(_f) if _f else None
        except Exception as _e222:
            silent_exc(_e222, where="PulseNodePool.get_quality_flag", level="debug")
        return None

    def materializable_cold_ids(self) -> set:
        """★493.231C r3：cold.index 中可召回的 id（已排除墓碑；含内存 _cold_index）。只读。"""
        try:
            return set(self._m187_cold_index_ids() or [])
        except Exception as _e231c3:
            silent_exc(_e231c3, where="PulseNodePool.materializable_cold_ids", level="debug")
            return set()

    def has_node(self, node_id: str, materializable_cold_ids=None) -> bool:
        """★493.231C r3：只读存在性；_cold_evicted 只有可物化（在冷索引且非墓碑）才算存在。"""
        _nid = str(node_id or "")
        if not _nid:
            return False
        try:
            with self._lock:
                if _nid in self._hot or _nid in self._warm or _nid in self._cold:
                    return True
                if _nid not in self._cold_evicted:
                    return False
                _ready = (materializable_cold_ids if materializable_cold_ids is not None
                          else self.materializable_cold_ids())
                return _nid in _ready
        except Exception as _e231c:
            silent_exc(_e231c, where="PulseNodePool.has_node[231C-r3]", level="debug")
            return False

    def get(self, node_id: str) -> PulseNode | None:
        """
        获取节点（同时激活）。

        在三个池中查找，找到后自动调用 activate()。
        第69批 T1: 增加访问频率跟踪 + LRU + 升降级判定。
        """
        _m70_pending_recall = None  # ★第81批补 T1：锁外冷召回待回填节点
        with self._lock:
            # ★T1: 访问频率跟踪
            if self._hot_cold_enabled:
                self._access_count[node_id] = self._access_count.get(node_id, 0) + 1

            node = (
                self._hot.get(node_id) or
                self._warm.get(node_id) or
                self._cold.get(node_id)
            )

            # ★T1: 热节点命中 → 无操作（已在最高层）
            # ★T1: 温节点命中 → LRU 移到末尾
            if node is not None and node_id in self._warm_lru:
                self._warm_lru.move_to_end(node_id)
                self._cache_stats["warm_hits"] += 1
            elif node is not None and node_id not in self._hot and node_id not in self._warm:
                self._cache_stats["warm_misses"] += 1

            # ★阶段B'：内存未命中但可能是被驱逐的冷节点 → 磁盘召回
            if node is None and self._cold_storage_enabled and node_id in self._cold_evicted:
                node = self._recall_cold_node(node_id)
                if node is not None:
                    # ★493.471 补正 P1-2：冷召回入温池前过统一墓碑守卫（命中则不入池）
                    if self._m49471_write_guard(node):
                        node = None
                    else:
                        # 召回后提升温池（复用现有激活→提升语义）
                        self._warm[node_id] = node

            if node:
                # ★第81批补 T1：懒加载回填（锁安全：锁内仅做内存 _m70_keep 快速回填，零 IO）
                if getattr(node, "_m70_blanked", False):
                    _keep = getattr(node, "_m70_keep", None)
                    if isinstance(_keep, dict) and ("value" in _keep or "linked_nodes" in _keep):
                        if "value" in _keep:
                            try:
                                node.value = _keep["value"]
                            except Exception as e:
                                silent_exc(e, where="nucleus.mnemosyne.PulseNodePool::get L717", level="debug")
                            if hasattr(node, "_update_checksum"):
                                node._update_checksum()
                            else:
                                _module_logger.debug(
                                    f"[493.265] 节点缺少 _update_checksum，checksum 未刷新: "
                                    f"{getattr(node, 'node_id', '?')} ({type(node).__name__})")
                        if "linked_nodes" in _keep:
                            try:
                                node.linked_nodes = _keep["linked_nodes"]
                            except Exception as e:
                                silent_exc(e, where="nucleus.mnemosyne.PulseNodePool::get L722", level="debug")
                        node._m70_blanked = False
                        try:
                            self._cold_evicted.discard(getattr(node, "node_id", ""))
                        except Exception as e:
                            silent_exc(e, where="nucleus.mnemosyne.PulseNodePool::get L727", level="debug")
                    else:
                        # 内存无 keep → 记录 id，锁外冷召回（不在持锁状态做 IO）
                        _m70_pending_recall = node
                node.activate()
                self._total_activated += 1
                self._m71_influx_write("node_activated", node_id,
                                       str(getattr(node, "evol_level", "") or ""))
                if self._m71_influx_sample():
                    self._m71_influx_write("node_accessed", node_id, "get")

                # ★v23.0新增 / ★A-16修复：通知赫布学习器，并把学到的连接权重
                #   回写到节点，供共振引擎利用。
                #   A-16 变更：改用 sync_hebbian_weight（EMA 可升可降），
                #   修复原 `max(旧值,新值)` 只增不减导致衰减失效的问题。
                if self._hebbian_learner is not None and self._hebbian_learner.is_enabled():
                    try:
                        self._hebbian_learner.on_node_activated(node_id)
                        self.sync_hebbian_weight(node_id, node)
                    except Exception as e:
                        self._log(LogLevel.WARNING, f"异常已忽略（需关注）: {type(e).__name__}: {e}")

                # 冷池节点被访问时，提升到温池
                if node_id in self._cold:
                    self._promote_to_warm(node)

                # ★T1: 访问频率驱动的自动升降级
                if self._hot_cold_enabled:
                    _count = self._access_count.get(node_id, 0)
                    # L2→L1 升级：温池节点访问次数超阈值 → 升级到热池
                    if _count >= self._promotion_threshold and node_id in self._warm:
                        self._promote_to_hot(node)
                    # L1→L2 降级：热池节点长期低频 → 降级到温池
                    elif _count <= self._demotion_threshold and node_id in self._hot and _count > 0:
                        self._demote_to_warm(node)

        # ===== 锁外：冷召回回填（IO 不在持锁状态，避免全局锁队头阻塞）=====
        if _m70_pending_recall is not None and getattr(_m70_pending_recall, "_m70_blanked", False):
            try:
                self._m70_materialize_lazy_node(_m70_pending_recall)
                # ★493.298 刀4：召回成功后才清该节点自己身上指向 doomed 的边
                #   （只清 1 个节点，低频路径；清完由刀2 的 edges_dirty 保证进增量盘）
                if not getattr(_m70_pending_recall, "_m70_blanked", True):
                    self._m293_purge_inbound_edges([_m70_pending_recall])
            except Exception as _e:
                self._log(LogLevel.ERROR,
                          f"[第81批补 T1] get() 冷召回回填失败 node_id="
                          f"{getattr(_m70_pending_recall, 'node_id', '')}: "
                          f"{type(_e).__name__}: {_e}")
        return node

    def _m293_mark_doomed(self, node_id: str) -> None:
        """493.293 刀B2：登记「已淘汰」节点 id（只管登记，清边交给 _m293_purge_inbound_edges）。

        容量上限 2,000（dict 插入序，满则丢最旧）——只服务最近一段时间的清边窗口，
        不做全量历史；越界丢弃不影响正确性（只是少清一些边）。
        """
        try:
            _d = self._m293_doomed_ids
            _d.pop(node_id, None)
            _d[node_id] = True
            while len(_d) > 2000:
                _d.pop(next(iter(_d)), None)
        except Exception as _e:
            silent_exc(_e, where="PulseNodePool._m293_mark_doomed", level="debug")

    def _m293_purge_inbound_edges(self, nodes) -> tuple:
        """493.293 刀B2：剔除指向「已淘汰节点」的入边（只删边，绝不删节点）。

        只扫调用方给的源节点（add 的新节点 / 肝本轮扫描集），不做全库扫描。
        Returns: (剔除边数, 涉及源节点数)
        """
        _doomed = getattr(self, "_m293_doomed_ids", None)
        if not _doomed or not nodes:
            return (0, 0)
        _removed = 0
        _src = 0
        for _n in nodes or ():
            _hit = False
            _ln = getattr(_n, "linked_nodes", None)
            if isinstance(_ln, list) and _ln:
                _keep = [x for x in _ln if x is None or str(x) not in _doomed]
                if len(_keep) != len(_ln):
                    _removed += len(_ln) - len(_keep)
                    _n.linked_nodes = _keep
                    _hit = True
            _sr = getattr(_n, "semantic_relations", None)
            if isinstance(_sr, list) and _sr:
                _keep2 = []
                for _it in _sr:
                    _tg = _it.get("target_node_id") if isinstance(_it, dict) else _it
                    if _tg is not None and str(_tg) in _doomed:
                        _removed += 1
                        continue
                    _keep2.append(_it)
                if len(_keep2) != len(_sr):
                    _n.semantic_relations = _keep2
                    _hit = True
            if _hit:
                _src += 1
                # ★493.298 刀2：边变了 ⇒ 标记脏，增量保存才看得见（不参与任何判定）
                try:
                    _n.edges_dirty = True
                except Exception as _e_dirty:
                    silent_exc(_e_dirty, where="PulseNodePool._m293_purge_inbound_edges[dirty]",
                               level="debug")
        if _removed:
            self._m293_edge_purged = getattr(self, "_m293_edge_purged", 0) + _removed
            try:
                self._log(LogLevel.INFO,
                          f"[493.293] 入边清理: 剔除={_removed} 涉及源节点={_src}")
            except Exception as _e:
                silent_exc(_e, where="PulseNodePool._m293_purge_inbound_edges[log]", level="debug")
        return (_removed, _src)

    def _m297_purge_doomed_batch(self, max_nodes: int = 500) -> tuple:
        """493.297 刀4：把「已删除节点」的入边按轮次批量清掉（只清边，不删节点）。

        为什么不直接 `_m293_purge_inbound_edges([node])`：节点已从池里 pop 掉，
        它自己不是任何边的"源"；真正要清的是**别人指向它的边** ⇒ 必须扫源节点。
        性能红线：每轮最多扫 `max_nodes` 个源节点（轮转 offset），不做全库一次性扫描、
        不读盘；doomed 集合本身容量 2000（293 批）。
        """
        try:
            if not getattr(self, "_m293_doomed_ids", None):
                return (0, 0)
            _t_src = time.time()
            _sources = []
            for _pool in (getattr(self, "_hot", {}), getattr(self, "_warm", {}),
                          getattr(self, "_cold", {}), getattr(self, "_instinct", {})):
                try:
                    _sources.extend(list(_pool.values()))
                except Exception as _e_pool:
                    silent_exc(_e_pool,
                               where="PulseNodePool._m297_purge_doomed_batch[pool]", level="debug")
                    continue
            _src_ms = (time.time() - _t_src) * 1000.0
            if _src_ms > 200.0:
                _module_logger.warning(
                    "[493.298] _sources 构造耗时 %.1fms（>200ms 阈值，源=%d）", _src_ms, len(_sources))
            if not _sources:
                return (0, 0)
            _off = int(getattr(self, "_m297_sweep_offset", 0) or 0) % len(_sources)
            _batch = _sources[_off:_off + max_nodes]
            if len(_batch) < max_nodes:
                _batch += _sources[:max_nodes - len(_batch)]
            self._m297_sweep_offset = _off + len(_batch)
            _t0 = time.time()
            _r = self._m293_purge_inbound_edges(_batch)
            _dt = (time.time() - _t0) * 1000.0
            if _r[0]:
                _module_logger.info(
                    "[493.297] 入边清理(批量): 剔除=%d 源=%d doomed=%d 耗时=%.1fms",
                    _r[0], _r[1], len(self._m293_doomed_ids), _dt)
            return _r
        except Exception as _e:
            silent_exc(_e, where="PulseNodePool._m297_purge_doomed_batch", level="debug")
            return (0, 0)

    def _m298_find_orphan_targets(self, limit: int = 0, with_edges: bool = False) -> dict:
        """493.298 刀1：扫描「悬空边靶」（target 不在库）。只读，不写任何属性。

        - "在库"判定复用 `_m297_node_alive`（六池同一口径，禁止另写一套）；
        - 源节点优先用 `get_all_including_evicted()`（含冷盘回填），失败退回内存池；
        - 返回 {target_id: 入边条数}；with_edges=True 时返回 (dict, [明细行])。
        """
        _targets = {}
        _rows = []
        _nodes = []
        try:
            if hasattr(self, "get_all_including_evicted"):
                _nodes = list(self.get_all_including_evicted() or [])
            elif hasattr(self, "get_all"):
                _nodes = list(self.get_all() or [])
        except Exception as _e_all:
            silent_exc(_e_all, where="PulseNodePool._m298_find_orphan_targets[all]", level="debug")
            _nodes = []
        if not _nodes:
            for _pool in (getattr(self, "_hot", {}), getattr(self, "_warm", {}),
                          getattr(self, "_cold", {}), getattr(self, "_instinct", {})):
                try:
                    _nodes.extend(list(_pool.values()))
                except Exception as _e_pool:
                    silent_exc(_e_pool, where="PulseNodePool._m298_find_orphan_targets[pool]",
                               level="debug")
        _scan_ids = {str(getattr(_n, "node_id", "")) for _n in _nodes}
        for _n in _nodes:
            _sid = str(getattr(_n, "node_id", ""))
            for _tg in (getattr(_n, "linked_nodes", None) or []):
                _t = str(_tg) if _tg is not None else ""
                if not _t:
                    continue
                if _t in _scan_ids or self._m297_node_alive(_t):
                    continue
                _targets[_t] = _targets.get(_t, 0) + 1
                if with_edges:
                    _rows.append((_sid, "linked_nodes", _t, "", ""))
            for _it in (getattr(_n, "semantic_relations", None) or []):
                _t = _it.get("target_node_id") if isinstance(_it, dict) else _it
                _t = str(_t) if _t is not None else ""
                if not _t:
                    continue
                if _t in _scan_ids or self._m297_node_alive(_t):
                    continue
                _targets[_t] = _targets.get(_t, 0) + 1
                if with_edges:
                    _rows.append((_sid, "semantic_relations", _t,
                                  str((_it or {}).get("relation_type", "") if isinstance(_it, dict) else ""),
                                  str((_it or {}).get("strength", "") if isinstance(_it, dict) else "")))
                if limit and len(_targets) >= limit:
                    break
            if limit and len(_targets) >= limit:
                break
        if with_edges:
            return _targets, _rows
        return _targets

    def _m298_sweep_orphan_edges(self, dry_run: bool = True, max_targets: int = 200,
                                 max_nodes: int = 500, max_rounds: int = 120) -> dict:
        """493.298 刀1：存量悬空边清理。dry_run 与真跑共用同一条扫描路径。

        dry_run=True 只读+打一行日志；False 才 mark doomed 并跑轮转清边。
        单次上限：靶 ≤200、每轮源 ≤500（超出留待下一轮/下次）。
        """
        _t0 = time.time()
        _dry = bool(dry_run)
        if _dry:
            _targets = self._m298_find_orphan_targets()
            _rows = []
        else:
            _targets, _rows = self._m298_find_orphan_targets(with_edges=True)
        _edges_before = sum((_targets or {}).values())
        _stat = {"targets": len(_targets or {}), "edges_before": _edges_before,
                 "edges_after": _edges_before, "rounds": 0, "loop_rounds": 0,
                 "marked": 0, "cleared": 0, "dry_run": _dry, "elapsed": 0.0,
                 "cold_source_unscanned": 0}
        try:
            _mem = (len(getattr(self, "_hot", {})) + len(getattr(self, "_warm", {}))
                    + len(getattr(self, "_cold", {})) + len(getattr(self, "_instinct", {})))
            _idx = getattr(self, "_cold_index", None)
            if isinstance(_idx, (dict, set)) and len(_idx) > _mem:
                _stat["cold_source_unscanned"] = len(_idx) - _mem
        except Exception as _e_cs:
            silent_exc(_e_cs, where="PulseNodePool._m298_sweep_orphan_edges[cold]", level="debug")
        if _dry:
            _module_logger.info(
                "[493.298] 悬空边 dry-run: 靶=%d 边=%d（未写库）冷盘源未扫=%d 耗时=%.0fms",
                _stat["targets"], _edges_before, _stat["cold_source_unscanned"],
                (time.time() - _t0) * 1000.0)
            _stat["elapsed"] = time.time() - _t0
            return _stat
        # 真跑：先导出可回滚清单到 tmp\（不写 data/）
        try:
            _out_dir = os.path.join(os.getcwd(), "tmp", "v298")
            os.makedirs(_out_dir, exist_ok=True)
            _csv = os.path.join(_out_dir,
                                "m298_orphan_edges_%s.csv" % time.strftime("%Y%m%d_%H%M%S"))
            with open(_csv, "w", encoding="utf-8-sig", newline="") as _f:
                _f.write("source_id,kind,target_id,relation_type,strength\n")
                for _r in _rows:
                    _f.write(",".join('"%s"' % str(_x).replace('"', "'") for _x in _r) + "\n")
            _stat["rollback_csv"] = _csv
        except Exception as _e_csv:
            silent_exc(_e_csv, where="PulseNodePool._m298_sweep_orphan_edges[csv]", level="debug")
            _stat["rollback_csv"] = ""
        _marked = 0
        for _tid in list((_targets or {}).keys())[:max_targets]:
            self._m293_mark_doomed(_tid)
            _marked += 1
        _stat["marked"] = _marked
        _src_n = (len(getattr(self, "_hot", {})) + len(getattr(self, "_warm", {}))
                  + len(getattr(self, "_cold", {})) + len(getattr(self, "_instinct", {})))
        _src_total = max(1, _src_n)
        _per_round = min(max_nodes, _src_total)
        _seen = 0
        _cleared = 0
        _loop = 0
        _rounds = 0
        while _loop < max_rounds:
            _r = self._m297_purge_doomed_batch(max_nodes=max_nodes)
            _loop += 1
            _seen += _per_round
            if _r[0]:
                _cleared += _r[0]
                _rounds = _loop
            elif _seen >= _src_total:
                # ★493.300 刀1：扫满一圈且本轮 0 才退——299 的"首轮 0 即退"
                #   在 `_m297_sweep_offset` 不持久化时只看前 1,000 源，后段边永远清不到。
                break
        _after = sum((self._m298_find_orphan_targets() or {}).values())
        _stat.update({"edges_after": _after, "rounds": _rounds,
                      "loop_rounds": _loop, "cleared": _cleared,
                      "elapsed": time.time() - _t0})
        _module_logger.info(
            "[493.298] 悬空边清理: 靶=%d 标记=%d 边前=%d 边后=%d 剔除=%d 轮=%d/%d 耗时=%.0fms",
            _stat["targets"], _marked, _edges_before, _after, _cleared,
            _rounds, _loop, _stat["elapsed"] * 1000.0)
        return _stat

    def remove(self, node_id: str, purge_cold_index: bool = False) -> bool:
        """
        移除节点。
        
        从所有池中删除，并同步移除共振引擎索引。
        阶段B'：若节点已被驱逐（在 _cold_evicted），一并清理驱逐登记。
        """
        with self._lock:
            for pool in [self._hot, self._warm, self._cold]:
                if node_id in pool:
                    node = pool.pop(node_id)
                    # ★493.293 刀B2：淘汰成功即登记，供后续剔除「指向它」的入边
                    self._m293_mark_doomed(node_id)
                    # ★493.297 刀4：删完立即按轮次清「别人指向它」的入边（每轮最多 500 源节点）
                    self._m297_purge_doomed_batch()

                    # 同步移除共振引擎索引
                    if self.resonance_engine:
                        self.resonance_engine.remove_node(
                            node_id,
                            freq=node.frequency_signature,
                            space_path=node.space_path
                        )

                    # ★P3-1新增：从分层索引和路径索引中移除
                    self._update_index_on_remove(node)

                    self._dual_write_neo4j_node(node, "remove")

                    # ★第102批 T-102b：删节点级联移除向量（防孤儿向量 D161）
                    #   孤儿向量根因：VectorStore.remove 生产零调用点，
                    #   节点被淘汰/删除后其向量永久残留在 vectors.npz。
                    try:
                        import config as _cfg102
                        if bool(getattr(_cfg102, 'ENABLE_M102_VECTOR_CASCADE_REMOVE', True)):
                            from nucleus.semantic.VectorStore import get_vector_store
                            _vs = get_vector_store()
                            if _vs is not None:
                                _vs.remove(node_id)
                    except Exception as _e102:
                        self._log(LogLevel.DEBUG,
                                  f"[第102批 T-102b] 向量级联移除失败(已忽略): "
                                  f"{type(_e102).__name__}: {_e102}")
                    # ★493.200A：仅「确认永久删除」的调用方（启动噪音清理）才删冷索引键；
                    #   运行期淘汰（肾脏/肝/冲突）默认 False，保留冷存副本（199 实机教训）
                    if purge_cold_index:
                        # ★493.294 刀A-1：节点在手，带 value 供墓碑记 chash
                        self._m198_purge_cold_index(
                            node_id, node_value=getattr(node, "value", None))
                    elif self._m49471_all_writes_on():
                        # ★493.471 L17：删除侧统一落墓碑，避免清理后回灌
                        self._m208_add_tombstone(
                            node_id, "m198_purge",
                            node_value=getattr(node, "value", None))
                    self._total_removed += 1
                    return True
            # ★阶段B'：节点可能已被驱逐（不在内存池，但在 _cold_evicted）
            if self._cold_storage_enabled and node_id in self._cold_evicted:
                self._cold_evicted.discard(node_id)
                # ★493.293 刀B2：驱逐登记清除同样视为淘汰，登记清边
                self._m293_mark_doomed(node_id)
                # ★493.297 刀4：冷驱逐分支同样清入边（有界轮转）
                self._m297_purge_doomed_batch()
                if purge_cold_index:
                    self._m198_purge_cold_index(node_id)
                elif self._m49471_all_writes_on():
                    self._m208_add_tombstone(node_id, "m198_purge", node_value=None)
                self._total_removed += 1
                return True
            # ★493.200A：孤儿分支只在 purge_cold_index=True 时才删键/返回 True；
            #   默认 False 维持原语义（不在池 = False，不碰冷键）
            if purge_cold_index and self._m198_purge_cold_index(node_id):
                # ★493.293 刀B2：孤儿分支同样是「确认永久删除」，登记清边
                self._m293_mark_doomed(node_id)
                # ★493.297 刀4：孤儿分支同样清入边（有界轮转）
                self._m297_purge_doomed_batch()
                self._total_removed += 1
                return True
        return False

    def _m198_purge_cold_index(self, node_id: str, node_value: Any = None) -> bool:
        """★493.198A：删除冷索引键，防保存召回复活。
        ★493.208B：① 批量场景不再逐条 persist（调用方收尾 flush_cold_index(force=True)）；
                   ② 一律登记墓碑——孤儿同样要登，否则 _rebuild_cold_index 会把它从
                      parquet 行重新加回索引（孤儿不需要索引才有罪，是行本身会被读回）。

        锁顺序：调用方持 `self._lock` → 本方法取 `_cold_buf_lock`（单向，无反向嵌套）。
        返回是否删到内存索引键（remove() 孤儿分支依赖此语义）。
        """
        _hit = False
        try:
            self._ensure_cold_index()
            if self._cold_index is not None and node_id in self._cold_index:
                with self._cold_buf_lock():
                    self._cold_index.pop(node_id, None)
                _hit = True
        except Exception as _e198:
            silent_exc(_e198, where="PulseNodePool.remove[493.198 cold_index]", level="debug")
        try:
            # ★493.294 刀A-1：能拿到节点正文就带 chash；拿不到传 None（不猜）
            self._m208_add_tombstone(node_id, "m198_purge", node_value=node_value)
        except Exception as _e208b:
            silent_exc(_e208b, where="PulseNodePool._m198_purge_cold_index[tomb]", level="debug")
        # ★493.211B：墓碑运行期落盘（force=False 走 2s 节流，绝不逐条 IO）
        try:
            self._m208_flush_tombstone(force=False)
        except Exception as _e208c:
            silent_exc(_e208c, where="PulseNodePool._m198_purge_cold_index[flush]", level="debug")
        return _hit

    def flush_cold_index(self, force: bool = False):
        """★493.198A：冷索引落盘公开入口（force=True 忽略 2s 节流）。"""
        return self._m343_persist_cold_index(force=force)

    # ===== ★493.208B：冷墓碑（已确认永久删除的 node_id 黑名单） =====

    def _m208_tombstone_path(self) -> str:
        """与 cold.index.json 同目录：data/knowledge/cold.tombstone.json"""
        _d = os.path.dirname(self._m343_cold_index_path()) or "."
        return os.path.join(_d, "cold.tombstone.json")

    def _m208_load_tombstone(self) -> dict:
        """懒加载墓碑（dict: node_id -> {ts, reason}）；读失败返回空 dict，不阻断。"""
        if getattr(self, "_m208_tomb_loaded", False):
            # ★注意：不能用 `or {}` —— 空 dict 会被换成新对象，后续写入落不到 self._m208_tomb
            _cur = getattr(self, "_m208_tomb", None)
            if _cur is None:
                _cur = {}
                self._m208_tomb = _cur
            return _cur
        _t = {}
        try:
            _p = self._m208_tombstone_path()
            if os.path.isfile(_p):
                with open(_p, "r", encoding="utf-8") as _f:
                    _d = json.load(_f)
                if isinstance(_d, dict):
                    _t = _d
        except Exception as _e:
            silent_exc(_e, where="PulseNodePool._m208_load_tombstone", level="debug")
        self._m208_tomb = _t
        self._m208_tomb_loaded = True
        return _t

    def _m208_add_tombstone(self, node_id: str, reason: str = "purge",
                            node_value: Any = None) -> None:
        """登记墓碑（内存）；写盘由 _m208_flush_tombstone 批量完成，绝不逐条 IO。

        ★493.294 刀A-1：新增内容指纹 `chash`（sha1(value)[:16]）。调用点能拿到节点对象
        就传 `node_value`；只有 id 的（孤儿/驱逐分支）传 None → `chash=None`，绝不猜测。
        """
        if not node_id:
            return
        try:
            _chash = None
            if node_value is not None:
                _chash = hashlib.sha1(
                    str(node_value or "").encode("utf-8")).hexdigest()[:16]
            _t = self._m208_load_tombstone()
            _t[node_id] = {"ts": time.time(), "reason": str(reason or "purge"),
                           "chash": _chash}
            self._m208_tomb = _t
            if len(_t) == 20001:
                _module_logger.warning(
                    "[493.208B] 墓碑条目超过 20000，待批4 compaction 按 ts 清理")
        except Exception as _e:
            silent_exc(_e, where="PulseNodePool._m208_add_tombstone", level="debug")

    def _m208_flush_tombstone(self, force: bool = False) -> None:
        """原子写墓碑（tmp + os.replace，同 _m343_persist_cold_index 口径）；2s 节流。"""
        try:
            if not getattr(self, "_m208_tomb_loaded", False):
                return
            _now = time.time()
            _last = float(getattr(self, "_m208_tomb_persist_ts", 0.0) or 0.0)
            if not force and _last and (_now - _last) < 2.0:
                return
            _p = self._m208_tombstone_path()
            os.makedirs(os.path.dirname(_p) or ".", exist_ok=True)
            _tmp = _p + ".tmp208"
            with self._cold_buf_lock():
                _snap = dict(self._m208_tomb or {})
            with open(_tmp, "w", encoding="utf-8") as _f:
                json.dump(_snap, _f)
            os.replace(_tmp, _p)
            self._m208_tomb_persist_ts = _now
        except Exception as _e:
            silent_exc(_e, where="PulseNodePool._m208_flush_tombstone", level="debug")

    # ========== 主线第71批 T1：Neo4j 双写（只写不读，灰度关闭） ==========
    def _m71_neo4j_store(self):
        """惰性获取 Neo4j 单例；不可用时返回 None（不影响主流程）。"""
        try:
            from nucleus.graph_store.neo4j_store import get_neo4j_store
            return get_neo4j_store()
        except Exception as e:
            silent_exc(e, "nucleus/mnemosyne/PulseNodePool.py:826:_m71_neo4j_store", level="warning")
            return None

    def _m71_dw_enabled(self) -> bool:
        try:
            import config
            return bool(getattr(config, "ENABLE_NEO4J_GRAPH_STORE", False)
                       and getattr(config, "ENABLE_NEO4J_DUAL_WRITE", False))
        except Exception as e:
            silent_exc(e, where="nucleus.mnemosyne.PulseNodePool::_m71_dw_enabled L837", level="debug")
            return False

    def _m71_dw_stats(self) -> dict:
        if not hasattr(self, "_dw_stats"):
            self._dw_stats = {"node_success": 0, "node_fail": 0,
                             "rel_success": 0, "rel_fail": 0, "last_error": ""}
        return self._dw_stats

    def _dual_write_neo4j_node(self, node, op: str) -> None:
        """双写节点到 Neo4j（只写不读）。失败仅记日志，不抛异常。"""
        if not self._m71_dw_enabled():
            return
        _s = self._m71_dw_stats()
        _store = self._m71_neo4j_store()
        if _store is None or not _store.is_available():
            return
        try:
            _nid = getattr(node, "node_id", None)
            if not _nid:
                return
            if op == "remove":
                _store.remove_node(_nid)
            else:
                _props = {
                    "evol_level": str(getattr(node, "evol_level", "") or ""),
                    "space_path": str(getattr(node, "space_path", "") or "/"),
                    "trust_score": float(getattr(node, "trust_score", 0.0) or 0.0),
                    "importance": str(getattr(node, "importance", "") or ""),
                    "keywords": str(getattr(node, "keywords", "") or ""),
                }
                _store.add_node(_nid, _props)
            _s["node_success"] += 1
        except Exception as _e:
            _s["node_fail"] += 1
            _s["last_error"] = "{}: {}".format(type(_e).__name__, _e)
            _module_logger.debug("[T1] Neo4j 节点双写失败(%s): %s", op, _s["last_error"])

    def _dual_write_neo4j_relationship(self, from_id, to_id, rel_type, op) -> None:
        """双写关系到 Neo4j（只写不读）。"""
        if not self._m71_dw_enabled():
            return
        _s = self._m71_dw_stats()
        _store = self._m71_neo4j_store()
        if _store is None or not _store.is_available():
            return
        try:
            if op == "remove":
                _store.remove_relationship(from_id, to_id, rel_type)
            else:
                _store.add_relationship(from_id, to_id, rel_type)
            _s["rel_success"] += 1
        except Exception as _e:
            _s["rel_fail"] += 1
            _s["last_error"] = "{}: {}".format(type(_e).__name__, _e)
            _module_logger.debug("[T1] Neo4j 关系双写失败(%s): %s", op, _s["last_error"])

    def add_relationship(self, from_id, to_id, rel_type, properties=None) -> bool:
        """新增关联关系（同时双写到 Neo4j，仅当双写开启）。"""
        if not from_id or not to_id:
            return False
        self._dual_write_neo4j_relationship(from_id, to_id, rel_type, "add")
        return True

    def remove_relationship(self, from_id, to_id, rel_type) -> bool:
        """移除关联关系（同时双写到 Neo4j，仅当双写开启）。"""
        if not from_id or not to_id:
            return False
        self._dual_write_neo4j_relationship(from_id, to_id, rel_type, "remove")
        return True

    def sync_node_relationships(self, node_id) -> int:
        """按节点 linked_nodes 全量同步关系到 Neo4j（返回同步关系数）。"""
        if not self._m71_dw_enabled():
            return 0
        _node = self.get(node_id)
        if _node is None:
            return 0
        _links = getattr(_node, "linked_nodes", None) or []
        _synced = 0
        for _t in _links:
            _tid = _t if isinstance(_t, str) else str(getattr(_t, "node_id", "") or "")
            if _tid:
                self._dual_write_neo4j_relationship(node_id, _tid, "RELATED", "add")
                _synced += 1
        return _synced

    def get_dual_write_stats(self) -> dict:
        """返回 Neo4j 双写统计（成功/失败计数、开关状态、最后错误）。"""
        _s = self._m71_dw_stats()
        return {"enabled": self._m71_dw_enabled(),
                "node_success": _s["node_success"],
                "node_fail": _s["node_fail"],
                "rel_success": _s["rel_success"],
                "rel_fail": _s["rel_fail"],
                "last_error": _s["last_error"]}

    def check_consistency(self, node_id) -> dict:
        """检查单节点在池与 Neo4j 间的一致性（双写开启时有效）。"""
        _out = {"node_id": node_id, "in_pool": False, "in_neo4j": False,
                "consistent": False, "detail": ""}
        with self._lock:
            _n = (self._hot.get(node_id) or self._warm.get(node_id)
                  or self._cold.get(node_id))
        _out["in_pool"] = _n is not None
        if not self._m71_dw_enabled():
            _out["detail"] = "双写未开启，跳过 Neo4j 比对"
            return _out
        _store = self._m71_neo4j_store()
        if _store is None or not _store.is_available():
            _out["detail"] = "Neo4j 不可用"
            return _out
        try:
            _neo = _store.get_node(node_id)
            _out["in_neo4j"] = _neo is not None
            if _n is not None and _neo is not None:
                _mism = []
                for _k in ("evol_level", "space_path", "trust_score"):
                    _pv = str(getattr(_n, _k, "") or "")
                    _nv = str(_neo.get(_k, "") if isinstance(_neo, dict) else "")
                    if _pv != _nv:
                        _mism.append(_k)
                _out["mismatch_fields"] = _mism
                _out["consistent"] = len(_mism) == 0
                _out["detail"] = "字段一致" if not _mism else "字段不一致: " + ",".join(_mism)
            elif _n is None and _neo is None:
                _out["consistent"] = True
                _out["detail"] = "两边均不存在"
            else:
                _out["consistent"] = False
                _out["detail"] = "单边存在"
        except Exception as _e:
            silent_exc(_e, where="nucleus/mnemosyne/PulseNodePool.py::check_consistency.1130", level="debug")
            _out["detail"] = "比对异常: {}: {}".format(type(_e).__name__, _e)
        return _out

    def full_consistency_check(self) -> dict:
        """全量一致性检查（采样池内热/温节点）。返回统计与样本。"""
        if not self._m71_dw_enabled():
            return {"enabled": False, "note": "双写未开启，跳过全量一致性检查"}
        _store = self._m71_neo4j_store()
        if _store is None or not _store.is_available():
            return {"enabled": True, "available": False, "note": "Neo4j 不可用"}
        _all = self.snapshot_active_nodes()
        _checked = _mismatch = 0
        _samples = []
        for _n in _all:
            _r = self.check_consistency(getattr(_n, "node_id", ""))
            _checked += 1
            if not _r.get("consistent", False):
                _mismatch += 1
                if len(_samples) < 20:
                    _samples.append(_r)
        return {"enabled": True, "checked": _checked, "mismatch": _mismatch,
                "samples": _samples}

    # [M71-T1-NODEPOOL]

    # ========== 主线第72批 T4：Neo4j 双读（双写→双读过渡期） ==========
    def _m72_neo4j_read_enabled(self) -> bool:
        """Neo4j 双读是否生效（三开关同开）。"""
        try:
            import config
            return bool(getattr(config, "ENABLE_NEO4J_GRAPH_STORE", False)
                       and getattr(config, "ENABLE_NEO4J_DUAL_WRITE", False)
                       and getattr(config, "ENABLE_NEO4J_READ", False))
        except Exception as e:
            silent_exc(e, where="nucleus.mnemosyne.PulseNodePool::_m72_neo4j_read_enabled L1002", level="debug")
            return False

    def _m72_read_stats(self) -> dict:
        if not hasattr(self, "_read_stats"):
            self._read_stats = {"neo4j_hit": 0, "pool_fallback": 0,
                                "fail": 0, "last_error": ""}
        return self._read_stats

    def _m73_compare_stats(self) -> dict:
        """[M73-T4] 双读一致性比对统计（懒初始化）。"""
        if not hasattr(self, "_read_compare_stats"):
            self._read_compare_stats = {
                "sampled": 0,            # 已抽样比对次数
                "mismatch": 0,           # 不一致次数
                "mismatch_rate": 0.0,    # 不一致率
                "inconsistent_nodes": [],  # 不一致节点 ID（最多保留 20）
                "force_fallback": False,  # 不一致率超阈值后自动回退标记
                "last_warn": "",
            }
        return self._read_compare_stats

    def _m73_compare_rate(self) -> float:
        try:
            import config
            return float(getattr(config, "NEO4J_READ_COMPARE_RATE", 0.1))
        except Exception as e:
            silent_exc(e, where="nucleus.mnemosyne.PulseNodePool::_m73_compare_rate L1028", level="debug")
            return 0.1

    def _m73_compare_thresholds(self):
        try:
            import config
            return (float(getattr(config, "NEO4J_READ_COMPARE_WARN_THRESHOLD", 0.05)),
                    float(getattr(config, "NEO4J_READ_COMPARE_FALLBACK_THRESHOLD", 0.10)),
                    int(getattr(config, "NEO4J_READ_COMPARE_MIN_SAMPLES", 10)))
        except Exception as _e171:
            silent_exc(_e171, where="nucleus/mnemosyne/PulseNodePool.py::_m73_compare_thresholds.1201", level="debug")
            return (0.05, 0.10, 10)

    def get_relationships_neo4j(self, node_id, direction="both"):
        """查询节点关联关系：优先 Neo4j，不可用时回退节点内 linked_nodes。

        返回 list[dict]，每条含 from/to/rel_type（与 Neo4jStore.get_relationships 对齐）。
        [M73-T4] 双读开启且满足抽样比例时，同时比对节点内关联一致性，更新比对统计；
        不一致率超回退阈值后自动回退节点内查询（force_fallback）。
        """
        if not node_id:
            return []
        # [M73-T4] 自动回退：不一致率超阈值后跳过 Neo4j
        _cs = self._m73_compare_stats()
        if self._m72_neo4j_read_enabled() and not _cs["force_fallback"]:
            _store = self._m71_neo4j_store()
            if _store is not None and _store.is_available():
                try:
                    _rels = _store.get_relationships(node_id, direction)
                    self._m72_read_stats()["neo4j_hit"] += 1
                    self._m73_maybe_compare(node_id, _rels)
                    return _rels
                except Exception as _e:
                    self._m72_read_stats()["fail"] += 1
                    self._m72_read_stats()["last_error"] = "{}: {}".format(type(_e).__name__, _e)
                    _module_logger.debug("[T4] Neo4j 关系查询失败回退节点内: %s", _e)
        # 回退：节点内 linked_nodes（出边/双向）
        self._m72_read_stats()["pool_fallback"] += 1
        _node = self.get(node_id)
        if _node is None:
            return []
        _out = []
        for _lid in (getattr(_node, "linked_nodes", None) or []):
            _tid = _lid if isinstance(_lid, str) else str(getattr(_lid, "node_id", "") or "")
            if not _tid or _tid == node_id:
                continue
            if direction == "in":
                continue  # 入边需全池遍历，代价高；生产建议走 Neo4j
            _out.append({"from": node_id, "to": _tid, "rel_type": "RELATED"})
        return _out

    def _m73_maybe_compare(self, node_id, neo4j_rels):
        """[M73-T4] 按抽样比例比对 Neo4j 与节点内关联一致性。"""
        import random
        if random.random() >= self._m73_compare_rate():
            return
        _cs = self._m73_compare_stats()
        _cs["sampled"] += 1
        # Neo4j 侧目标节点集合（双向，排除自身）
        _neo_targets = set()
        for _r in (neo4j_rels or []):
            for _k in ("from", "to"):
                _t = _r.get(_k)
                if _t and _t != node_id:
                    _neo_targets.add(str(_t))
        # 节点内 linked_nodes 目标集合
        _node = self.get(node_id)
        _pool_targets = set()
        if _node is not None:
            for _lid in (getattr(_node, "linked_nodes", None) or []):
                _t = _lid if isinstance(_lid, str) else str(getattr(_lid, "node_id", "") or "")
                if _t and _t != node_id:
                    _pool_targets.add(_t)
        _mismatch = (_neo_targets != _pool_targets)
        if _mismatch:
            _cs["mismatch"] += 1
            if len(_cs["inconsistent_nodes"]) < 20:
                _cs["inconsistent_nodes"].append(node_id)
        _cs["mismatch_rate"] = (_cs["mismatch"] / _cs["sampled"]) if _cs["sampled"] else 0.0
        _warn, _fallback, _min_samples = self._m73_compare_thresholds()
        # 样本不足时不判定（避免单样本误触发回退）
        if _cs["sampled"] < _min_samples:
            return
        if _cs["mismatch_rate"] > _fallback:
            if not _cs["force_fallback"]:
                _cs["force_fallback"] = True
                _cs["last_warn"] = "不一致率 {:.2f} 超回退阈值 {:.2f}，已自动回退节点内查询".format(
                    _cs["mismatch_rate"], _fallback)
                _module_logger.warning("[M73-T4] %s", _cs["last_warn"])
        elif _cs["mismatch_rate"] > _warn:
            _cs["last_warn"] = "不一致率 {:.2f} 超告警阈值 {:.2f}".format(_cs["mismatch_rate"], _warn)
            _module_logger.warning("[M73-T4] %s", _cs["last_warn"])

    def get_read_compare_stats(self) -> dict:
        """[M73-T4] 返回双读一致性比对统计。"""
        _cs = self._m73_compare_stats()
        return {"enabled": self._m72_neo4j_read_enabled(),
                "sampled": _cs["sampled"],
                "mismatch": _cs["mismatch"],
                "mismatch_rate": _cs["mismatch_rate"],
                "force_fallback": _cs["force_fallback"],
                "inconsistent_nodes": list(_cs["inconsistent_nodes"]),
                "last_warn": _cs["last_warn"]}

    def reset_read_compare(self) -> None:
        """[M73-T4] 重置比对统计与自动回退标记。"""
        if hasattr(self, "_read_compare_stats"):
            del self._read_compare_stats

    def repair_inconsistent_node(self, node_id: str) -> int:
        """[M73-T4] 从节点内重新同步关联到 Neo4j（修复 Neo4j 侧）。

        返回重新同步的关系数；Neo4j 不可用或节点不存在返回 0。
        """
        if not node_id:
            return 0
        _store = self._m71_neo4j_store()
        if _store is None or not _store.is_available():
            return 0
        _node = self.get(node_id)
        if _node is None:
            return 0
        _synced = 0
        try:
            _props = {}
            for _attr in ("value", "evol_level", "trust_score", "node_id", "access_count"):
                _v = getattr(_node, _attr, None)
                if _v is not None:
                    _props[_attr] = _v
            _store.add_node(node_id, _props)
            for _lid in (getattr(_node, "linked_nodes", None) or []):
                _tid = _lid if isinstance(_lid, str) else str(getattr(_lid, "node_id", "") or "")
                if _tid and _tid != node_id:
                    _store.add_relationship(node_id, _tid, "RELATED")
                    _synced += 1
            # 修复后清除该节点不一致记录
            _cs = self._m73_compare_stats()
            _cs["inconsistent_nodes"] = [n for n in _cs["inconsistent_nodes"] if n != node_id]
        except Exception as _e:
            _module_logger.debug("[M73-T4] repair_inconsistent_node 失败: %s: %s",
                                 type(_e).__name__, _e)
        return _synced

    def get_read_stats(self) -> dict:
        """返回 Neo4j 双读统计（命中/回退/失败计数、开关状态）。"""
        _s = self._m72_read_stats()
        return {"enabled": self._m72_neo4j_read_enabled(),
                "neo4j_hit": _s["neo4j_hit"],
                "pool_fallback": _s["pool_fallback"],
                "fail": _s["fail"],
                "last_error": _s["last_error"]}

    # [M72-T4-NODEPOOL]

    # ========== 主线第71批 T2：InfluxDB 只写（节点激活/访问/修改，采样） ==========
    def _m71_influx_enabled(self) -> bool:
        try:
            import config
            return bool(getattr(config, "ENABLE_INFLUXDB_TIMESERIES", False)
                       and getattr(config, "ENABLE_INFLUXDB_WRITE_ONLY", False))
        except Exception as e:
            silent_exc(e, where="nucleus.mnemosyne.PulseNodePool::_m71_influx_enabled L1187", level="debug")
            return False

    def _m71_influx_store(self):
        try:
            from nucleus.timeseries_store.influxdb_store import get_influxdb_store
            return get_influxdb_store()
        except Exception as e:
            silent_exc(e, "nucleus/mnemosyne/PulseNodePool.py:1191:_m71_influx_store", level="warning")
            return None

    def _m71_influx_write(self, method: str, *args) -> None:
        """写 InfluxDB（只写不读）。失败仅记日志，不抛异常。"""
        if not self._m71_influx_enabled():
            return
        _s = self._m71_influx_store()
        if _s is None or not _s.is_available():
            return
        try:
            getattr(_s, method)(*args)
        except Exception as _e:
            _module_logger.debug("[T2] InfluxDB 写入失败(%s): %s", method,
                                "{}: {}".format(type(_e).__name__, _e))

    def _m71_influx_sample(self) -> bool:
        """高频事件采样（INFLUXDB_SAMPLE_RATE）；<=0 不采，>=1 全采。"""
        try:
            import config
            _r = float(getattr(config, "INFLUXDB_SAMPLE_RATE", 0.0))
        except Exception as _e171:
            silent_exc(_e171, where="nucleus/mnemosyne/PulseNodePool.py::_m71_influx_sample.1381", level="debug")
            _r = 0.0
        if _r <= 0.0:
            return False
        if _r >= 1.0:
            return True
        import random
        return random.random() < _r

    # [M71-T2-NODEPOOL]

    def query(self,
              evol_level: str | None = None,
              importance: str | None = None,
              source_organ: str | None = None,
              space_path_prefix: str | None = None,
              limit: int = 100) -> list[PulseNode]:
        """
        条件查询节点（★P3-1优化：使用分层索引+路径索引加速）。
        
        Args:
            evol_level: 过滤演化层级（L1/L2/L3）
            importance: 过滤重要性（S/A/B/C）
            source_organ: 过滤来源器官
            space_path_prefix: 过滤空间路径前缀
            limit: 返回上限
            
        Returns:
            匹配的节点列表
        """
        results = []

        # ★知识体系·检索优化：惰性迭代 + 提前终止，避免全量复制索引。
        # 上百亿规模下，此前 .copy() 会复制数十亿 ID（OOM/卡死），
        # 现在全程持锁惰性遍历，命中 limit 即停。
        with self._lock:
            def _matches(_node: PulseNode) -> bool:
                if importance and _node.importance != importance:
                    return False
                if source_organ and _node.source_organ != source_organ:
                    return False
                return not (space_path_prefix and not _node.space_path.startswith(space_path_prefix))

            def _append(_node: PulseNode) -> bool:
                results.append(_node)
                return len(results) >= limit

            def _scan(_ids):
                for _nid in _ids:
                    _node = (self._hot.get(_nid) or
                             self._warm.get(_nid) or
                             self._cold.get(_nid))
                    if _node is not None and _matches(_node):
                        if _append(_node):
                            return True
                return False

            if evol_level and evol_level in self._level_index:
                if space_path_prefix:
                    # P1-5修复(2026-09-03)：同时有层级和路径时取两个索引的交集，
                    # 避免在全量层级节点中扫描导致limit截断漏检（原bug：set无序+只扫层级索引）
                    _level_ids = self._level_index[evol_level]
                    _path_ids = self._path_index.get(space_path_prefix)
                    if _path_ids is None:
                        _path_ids = self._get_path_prefix_ids(space_path_prefix)
                    if _path_ids:
                        _scan(_level_ids & _path_ids)
                    else:
                        _scan(_level_ids)
                else:
                    _scan(self._level_index[evol_level])
            elif space_path_prefix:
                _ids = self._path_index.get(space_path_prefix)
                if _ids is not None:
                    _scan(_ids)
                else:
                    _merged = self._get_path_prefix_ids(space_path_prefix)
                    if _merged:
                        _scan(_merged)
            else:
                for _pool in (self._hot, self._warm, self._cold):
                    for _node in _pool.values():
                        if _matches(_node) and _append(_node):
                            break
                    if len(results) >= limit:
                        break

        # ★493.339 A8 阶段1：可选按激活衰减排序（灰度，默认关；禁止矩阵化）
        try:
            import config as _c339
            if bool(getattr(_c339, "ENABLE_M339_ACTIVATION_RANK", False)) and len(results) > 1:
                results.sort(
                    key=lambda _n: float(getattr(_n, "last_activated", 0.0) or 0.0),
                    reverse=True)
                self._m339_rank_used = int(getattr(self, "_m339_rank_used", 0)) + 1
                if self._m339_rank_used % 100 == 1:
                    _module_logger.info("[493.339][激活排序] 生效累计=%d 本次=%d",
                                        self._m339_rank_used, len(results))
        except Exception as _e339:
            silent_exc(_e339, "PulseNodePool.query[339 rank]", level="debug")
        return results

    # ===== [M484-NP] 484-5 sample_random（烛微细前置设计 §1）=====
    # 用 random.sample(list(ids), k)：15k 键指针拷贝实测 0.087ms，
    # 比 Python 级蓄水池循环快 67 倍；只在 N > M484_SAMPLE_MAX_POOL 时切蓄水池。
    # ★绝不调 activate() / 不改 activation_count / last_activated —— 抽样不是访问，
    #   顺手加计数会喂给 _promote_to_hot 造成池子漂移。
    # ★全程持锁且锁内不调 get()/query()/get_stats()（self._lock 非 RLock，重入即死锁）。
    def sample_random(self, k, evol_level=None, *, pool=None, weight="uniform",
                      filters=None, rng=None):
        """随机抽样（均匀/对数激活度加权），三条件过滤，无副作用，绝不抛异常。"""
        import random as _random
        import time as _time

        _t0 = _time.perf_counter()
        _rng = rng if rng is not None else _random
        _k = int(k) if isinstance(k, (int, float)) and not isinstance(k, bool) else 0
        stat = {"scanned": 0, "dead_dropped": 0, "blanked_dropped": 0,
                "filtered_dropped": 0, "shortfall": False, "elapsed_ms": 0.0}
        self._m484_last_sample = stat
        if _k <= 0:
            stat["elapsed_ms"] = (_time.perf_counter() - _t0) * 1000.0
            return []
        try:
            import config as _c
            _max_pool = int(getattr(_c, "M484_SAMPLE_MAX_POOL", 200000))
            _oversample = max(1, int(getattr(_c, "M484_SAMPLE_OVERSAMPLE", 2)))
        except Exception as _e:
            silent_exc(_e, where="PulseNodePool::sample_random.cfg", level="debug")
            _max_pool, _oversample = 200000, 2

        _flt = filters if isinstance(filters, dict) else {}
        _excl_states = _flt.get("state", ("dormant", "locked"))
        # ★493.222C：retired_* 不进查询/召回
        _excl_quality = _flt.get("quality_flag",
                                 ("polluted", "retired_alias", "retired_short"))
        _exclude_blanked = bool(_flt.get("exclude_blanked", True))

        with self._lock:
            try:
                if evol_level is not None:
                    if evol_level not in self._level_index:
                        return []
                    ids = list(self._level_index[evol_level])
                elif pool in ("hot", "warm", "cold"):
                    ids = list(getattr(self, "_" + pool, {}))
                else:
                    ids = list(self._hot) + list(self._warm) + list(self._cold)
                stat["scanned"] = len(ids)
                if not ids:
                    return []

                def _node_of(_nid):
                    return (self._hot.get(_nid) or self._warm.get(_nid)
                            or self._cold.get(_nid))

                if len(ids) > _max_pool:
                    # 蓄水池降级：单次 O(N)，内存 O(k)，仅百万级池使用
                    _reservoir = []
                    for _i, _nid in enumerate(ids):
                        if _i < _k:
                            _reservoir.append(_nid)
                        else:
                            _j = _rng.randint(0, _i)
                            if _j < _k:
                                _reservoir[_j] = _nid
                    _picks = _reservoir
                else:
                    _take = min(len(ids), max(_k, _k * _oversample))
                    _picks = _rng.sample(ids, _take)

                out = []
                for _nid in _picks:
                    if len(out) >= _k:
                        break
                    _n = _node_of(_nid)
                    if _n is None:
                        stat["dead_dropped"] += 1
                        continue
                    if getattr(_n, "_m70_blanked", False) and _exclude_blanked:
                        stat["blanked_dropped"] += 1
                        continue
                    if (getattr(_n, "state", "active") in _excl_states
                            or getattr(_n, "quality_flag", "clean") in _excl_quality):
                        stat["filtered_dropped"] += 1
                        continue
                    out.append(_n)

                if weight == "log_activation" and len(out) > 1:
                    # 烛微 §2.3：w = 1 + ln(1 + min(activation_count, 500))，
                    # suspect 给 0.5 系数。最大权重比约 7.2:1，避免重尾变成「固定 3」。
                    import math as _math
                    _ws = []
                    for _n in out:
                        _a = max(0, min(500, int(getattr(_n, "activation_count", 0) or 0)))
                        _w = 1 + _math.log(1 + _a)
                        if getattr(_n, "quality_flag", "clean") == "suspect":
                            _w *= 0.5
                        _ws.append(_w)
                    if hasattr(_rng, "choices"):
                        out = _rng.choices(out, weights=_ws, k=len(out))
                stat["shortfall"] = len(out) < _k
                return out
            except Exception as _e:
                silent_exc(_e, where="PulseNodePool::sample_random", level="debug")
                return []
            finally:
                stat["elapsed_ms"] = (_time.perf_counter() - _t0) * 1000.0

    def get_all(self) -> list[PulseNode]:
        """获取所有内存节点（热 + 温 + 冷缓存），**不含被驱逐的冷节点**。

        ★阶段B'硬约束：此方法保持「内存视图」语义不变，不隐性兜底磁盘冷存。
        需要「逻辑全量」的场景（快照保存、肾脏全量扫描）改调 get_all_including_evicted()。
        """
        with self._lock:
            return list(self._hot.values()) + list(self._warm.values()) + list(self._cold.values())

    def _m70_batch_materialize(self, nodes) -> list:
        """★第81批补 T3：批量回填 blanked 懒加载节点（覆盖 get_all 类批量消费方）。

        优先内存 _m70_keep（零 IO）；无 keep 的收集 id 后一次 recall_cold_nodes_batch 整读（禁 N+1），
        二次加锁写回。返回原 nodes 列表（原地回填，调用方拿到的引用即已回填）。
        """
        _cold_ids = []
        _by_id = {}
        for _n in nodes:
            if not getattr(_n, "_m70_blanked", False):
                continue
            _keep = getattr(_n, "_m70_keep", None)
            if isinstance(_keep, dict) and ("value" in _keep or "linked_nodes" in _keep):
                if "value" in _keep:
                    try:
                        _n.value = _keep["value"]
                    except Exception as e:
                        silent_exc(e, where="nucleus.mnemosyne.PulseNodePool::_m70_batch_materialize L1335", level="debug")
                    if hasattr(_n, "_update_checksum"):
                        _n._update_checksum()
                    else:
                        _module_logger.debug(
                            f"[493.265] 节点缺少 _update_checksum，checksum 未刷新: "
                            f"{getattr(_n, 'node_id', '?')} ({type(_n).__name__})")
                if "linked_nodes" in _keep:
                    try:
                        _n.linked_nodes = _keep["linked_nodes"]
                    except Exception as e:
                        silent_exc(e, where="nucleus.mnemosyne.PulseNodePool::_m70_batch_materialize L1340", level="debug")
                _n._m70_blanked = False
            else:
                _nid = getattr(_n, "node_id", "")
                if _nid:
                    _cold_ids.append(_nid)
                    _by_id[_nid] = _n
        if _cold_ids and getattr(self, "_cold_storage_enabled", False):
            try:
                _recalled = self.recall_cold_nodes_batch(_cold_ids)  # 一次整读，锁外 IO
            except Exception as _e:
                self._log(LogLevel.ERROR,
                          f"[第81批补 T3] 批量冷召回失败: {type(_e).__name__}: {_e}")
                _recalled = []
            _rmap = {getattr(_r, "node_id", ""): _r for _r in _recalled}
            with self._lock:  # 二次加锁写回
                for _nid, _n in _by_id.items():
                    _rn = _rmap.get(_nid)
                    if _rn is None:
                        continue
                    try:
                        _n.value = getattr(_rn, "value", _n.value)
                    except Exception as e:
                        silent_exc(e, where="nucleus.mnemosyne.PulseNodePool::_m70_batch_materialize L1363", level="debug")
                    if hasattr(_n, "_update_checksum"):
                        _n._update_checksum()
                    else:
                        _module_logger.debug(
                            f"[493.265] 节点缺少 _update_checksum，checksum 未刷新: "
                            f"{getattr(_n, 'node_id', '?')} ({type(_n).__name__})")
                    try:
                        _n.linked_nodes = getattr(_rn, "linked_nodes", _n.linked_nodes)
                    except Exception as e:
                        silent_exc(e, where="nucleus.mnemosyne.PulseNodePool::_m70_batch_materialize L1367", level="debug")
                    _n._m70_blanked = False
                    try:
                        self._cold_evicted.discard(_nid)
                    except Exception as e:
                        silent_exc(e, where="nucleus.mnemosyne.PulseNodePool::_m70_batch_materialize L1372", level="debug")
        return nodes

    def _m187_cold_index_ids(self) -> list:
        """★493.187D：读 data/knowledge/cold.index.json 的 node_id 列表（失败返回 []）。

        ★493.190A：与**内存索引**（`_cold_index`）取并集 —— 文件持久化有 2s 节流，
        驱逐风暴期间文件可能落后一截；只用文件会把「刚驱逐、尚未落文件」的 id 漏掉。
        """
        _ids = []
        try:
            import json as _json187
            _p = os.path.join(os.path.dirname((self._cold_dir or "").rstrip("/\\")) or ".",
                              "cold.index.json")
            if os.path.isfile(_p):
                with open(_p, encoding="utf-8") as _f187:
                    _d187 = _json187.load(_f187)
                if isinstance(_d187, dict):
                    _ids = list(_d187)
        except Exception as _e187:
            silent_exc(_e187, where="PulseNodePool._m187_cold_index_ids", level="debug")
        try:
            if self._cold_index:
                _mem_idx = list(self._cold_index)
                if _mem_idx:
                    _seen = set(_ids)
                    _ids.extend([i for i in _mem_idx if i not in _seen])
        except Exception as _e188:
            silent_exc(_e188, where="PulseNodePool._m187_cold_index_ids[mem]", level="debug")
        # ★493.208C：墓碑 id 不得进入召回候选（磁盘 JSON 可能滞后于墓碑，这是硬闸）
        try:
            _tomb = self._m208_load_tombstone()
            if _tomb:
                _ids = [i for i in _ids if i not in _tomb]
        except Exception as _e208c:
            silent_exc(_e208c, where="PulseNodePool._m187_cold_index_ids[tomb]", level="debug")
        return _ids

    def get_all_including_evicted(self) -> list[PulseNode]:
        """★阶段B'：返回逻辑全量节点（内存节点 + 磁盘冷存兜底）。

        专供快照保存、肾脏全量遍历等需要完整数据集的场景。冷存储未启用时等价 get_all()。
        注意：此方法会触发磁盘 IO（召回被驱逐节点），仅限全量遍历场景调用，勿在热路径使用。
        ★第81批 T4：改走 recall_cold_nodes_batch 一次整读（O(N×全扫)→一次整读），
        由 COLD_BATCH_RECALL_ENABLED 灰度（关闭则回退逐节点循环）。
        ★493.187D：`_cold_evicted` 会被 get_node(consume=True) 消耗空 ⇒ 改用
        cold.index.json 与内存集合的差集兜底，避免保存只看到内存节点。
        """
        # ★493.190B：一次保存内的复用视图（save_l1 / sidecar / 计数对账 不再重复冷召回）
        _sv190 = getattr(self, "_m190_save_view", None)
        if _sv190 is not None and (time.time() - float(
                getattr(self, "_m190_save_view_ts", 0.0) or 0.0)) < 10.0:
            return _sv190
        _mem = self._m70_batch_materialize(self.get_all())  # ★第81批补 T3：批量回填 blanked 节点
        if not self._cold_storage_enabled:
            return _mem
        # ★493.187D：优先用磁盘索引差集（含 _cold_evicted 已空的情况）
        # ★493.189A：`_mem_ids` 只算「可落盘的实体」——blanked 空壳必须把 id 让给冷存召回，
        #   否则空壳占住 id、冷存实体永远进不来（首存少 742 条 L1 的根因）。
        _index_ids = self._m187_cold_index_ids()
        if _index_ids:
            # ★493.190A：先把冷写缓冲落盘，确保「已驱逐但还在 buffer」的行可召回
            try:
                self.flush_cold_buffer()
            except Exception as _fl189:
                silent_exc(_fl189, where="PulseNodePool.get_all_including_evicted[190A flush]", level="debug")
            _mem_n0 = len(_mem)
            _blank_n = sum(1 for n in _mem if getattr(n, "_m70_blanked", False))
            # ★493.190A-1：blanked **或 value 为空** 的空壳一律把 id 让给冷存召回
            _mem_ids = {getattr(n, "node_id", "") for n in _mem
                        if not getattr(n, "_m70_blanked", False)
                        and str(getattr(n, "value", "") or "").strip()}
            _extra = [i for i in _index_ids if i not in _mem_ids]
            if _extra:
                _extra_nodes = self.recall_cold_nodes_batch(_extra, consume=False)
                _got = {getattr(n, "node_id", "") for n in _extra_nodes}
                _missed = [i for i in _extra if i not in _got]
                if _missed:
                    # ★493.189A-2：miss 必须可见；并按任务书回退 _cold_evicted 直召
                    _module_logger.warning(
                        "[493.189A] 冷召回未命中 %d/%d（例：%s）⇒ 回退 _cold_evicted 直召",
                        len(_missed), len(_extra), _missed[:3])
                    _fb_ids = [i for i in _missed if i in self._cold_evicted]
                    if _fb_ids:
                        _fb_nodes = self.recall_cold_nodes_batch(_fb_ids, consume=False)
                        _extra_nodes = _extra_nodes + _fb_nodes
                        _got = {getattr(n, "node_id", "") for n in _extra_nodes}
                # 空壳让位：被成功召回的 blanked 节点从 _mem 中剔除，避免同 id 双行
                if _got:
                    _mem = [n for n in _mem
                            if not (getattr(n, "_m70_blanked", False)
                                    and getattr(n, "node_id", "") in _got)]
                # ★493.190A：差集诊断（一次性，停框首验 grep）
                _module_logger.debug(
                    "[493.190A] 差集诊断 mem=%d blanked=%d index=%d extra=%d "
                    "recalled=%d missed=%d evicted=%d buf=%d",
                    _mem_n0, _blank_n, len(_index_ids), len(_extra),
                    len(_extra_nodes), len(_missed),
                    len(self._cold_evicted), len(getattr(self, "_cold_write_buffer", []) or []))
                return _mem + _extra_nodes
            return _mem
        if not self._cold_evicted:
            return _mem
        if self._m81_cold_cfg("COLD_BATCH_RECALL_ENABLED", True):
            _evicted_nodes = self.recall_cold_nodes_batch(list(self._cold_evicted), consume=False)
            return _mem + _evicted_nodes
        # 回退（灰度关闭）：逐节点循环
        _evicted_nodes = []
        for _nid in list(self._cold_evicted):
            _node = self._recall_cold_node(_nid, consume=False)
            if _node is not None:
                _evicted_nodes.append(_node)
        return _mem + _evicted_nodes

    def count(self) -> int:
        """获取总节点数（= 内存节点 + 被驱逐节点数）。冷存储未启用时等价内存节点数。"""
        with self._lock:
            return len(self._hot) + len(self._warm) + len(self._cold) + (
                len(self._cold_evicted) if self._cold_storage_enabled else 0
            )

    # ========== 批量加载（快照恢复用） ==========

    def load_batch(self, nodes: list[PulseNode]):
        """
        批量加载节点（启动时从快照恢复）。
        
        跳过已存在的节点（幂等）。
        """
        with self._lock:
            for node in nodes:
                if self._m49471_write_guard(node):
                    continue
                if node.node_id in self._hot or node.node_id in self._warm or node.node_id in self._cold:
                    continue  # 幂等：已存在则跳过

                target_pool = self._determine_pool(node)
                target_pool[node.node_id] = node

                if self.resonance_engine:
                    self.resonance_engine.index_node(node.to_dict())

                # ★v17.0修复：批量加载时同步更新分层索引和路径索引
                # 之前只有 add() 会更新索引，load_batch() 不会
                # 导致重启后从快照恢复的节点无法被 query() 检索到
                self._update_index_on_add(node)

                self._total_added += 1
            # ★348刀5：**批量装载后必须补一次容量闸门**。
            #   add() 每个节点都会调 _enforce_capacity()，而启动从快照恢复走的是
            #   本循环，一个 add() 都不经过 ⇒ 热池可越过 _max_hot 直到下一次
            #   add() 才自愈（实测 hot=9673<10000 属正常，但闸门**缺失**是结构事实，
            #   不是「闸门没生效」）。放循环外只跑一次，避免每节点全扫热池。
            self._enforce_capacity()  # _m348_d5_load_batch_gate

    def _m231c_cold_disk_index(self):
        """★493.231C r3.3c：只读扫描冷盘 → (id→checksums, tomb, ok)。"""
        try:
            _rows, _skipped = self._cold_rows_with_files()
            if _skipped:
                return {}, set(), False
            _disk = {}
            for _r, _f, _rg, _i in _rows:
                _nid = str((_r or {}).get("node_id") or "")
                if _nid:
                    _disk.setdefault(_nid, set()).add(str((_r or {}).get("checksum") or ""))
            return _disk, set(self._m208_load_tombstone()), True
        except Exception as _e:
            silent_exc(_e, where="PulseNodePool._m231c_cold_disk_index", level="debug")
            return {}, set(), False

    def _m231c_startup_cold_gate_or_raise(self):
        """★493.231C r3.3c-r4b：启动冷存门（main 与测试共用，fail-closed）。"""
        _ready = self._m231c_startup_cold_ready.wait(timeout=60.0)
        if not _ready:
            raise RuntimeError("startup_cold_wait_timeout")
        if getattr(self, "_m231c_startup_cold_error", None):
            raise RuntimeError("startup_cold_compaction_failed")

    def _m231c_startup_cold_postcheck(self) -> None:
        """★493.231C r3.3c-r4c：启动后 cold 不变量门禁（fail-closed，抛异常）。

        ★493.333：五条判据的**墓碑口径**（避免再出现"同一函数两套口径"）：
          1. `cold_read_incomplete`（_skipped）——不涉及墓碑；
          2. `cold_files != 1` ——不涉及墓碑；
          3. `duplicate_rows` ——按全部行计，**不排除**墓碑（重复行本身就是错）；
          4. `index_mismatch`（`_idx != _unique - _tomb`）——**排除墓碑**；
          5. `index_tomb_intersect`（`_idx & _tomb`）——墓碑不得进索引；
          6. `stale_rows` ——**排除墓碑**（墓碑行按设计保留清除前 checksum，
             不排除会把墓碑残影误判 stale，见 2026-12-13 16:44 启动崩溃）。
        """
        # ★r4c：二次启动 cold.index 尚未加载时，先经现有加载逻辑补上（失败即 fail-closed）
        try:
            self._ensure_cold_index()
        except Exception as _eil:
            raise RuntimeError("startup_cold_index_load_failed") from _eil
        _rows, _skipped = self._cold_rows_with_files()
        if _skipped:
            _module_logger.error(
                f"[493.231C r3.3c] startup_cold_postcheck_failed cold_read_incomplete "
                f"skipped={len(_skipped)}")
            raise RuntimeError("startup_cold_postcheck_failed:cold_read_incomplete")
        _ids = [str((_r or {}).get("node_id") or "") for _r, _f, _rg, _i in _rows]
        _unique = set(_ids)
        _tomb = set(self._m208_load_tombstone())
        _idx = set((getattr(self, "_cold_index", {}) or {}).keys())
        _stale = 0
        _main = self._m231c_main_checksums() or {}
        for _r, _f, _rg, _i in _rows:
            _nid = str((_r or {}).get("node_id") or "")
            # ★493.334 热修：墓碑行必须排除。
            #   墓碑行按设计保留"清除前"的 checksum（见 tombstone_retained），与主库最新版
            #   必然不同；不排除就会把 1 条墓碑残影判成 stale。而同一函数里 index 判据
            #   （下方 `_idx != (_unique - _tomb)`）本就排除了墓碑 —— 两条判据口径不一致，
            #   且本门禁是 fail-closed 硬 raise ⇒ 1 条墓碑残影可让整个框架启动即死。
            #   实测（2026-12-13 16:44）：node:5bc85ef217a284a2（墓碑 reason=m198_purge）
            #   导致 stale_rows=1，加此排除后 stale=0。
            if _nid in _tomb:
                continue
            if _nid in _main and str((_r or {}).get("checksum") or "") != _main[_nid]:
                _stale += 1
        _bad = []
        _nfiles = self.count_cold_parquet_files()
        if (_ids or _idx) and _nfiles != 1:
            _bad.append(f"cold_files={_nfiles}")
        if len(_ids) != len(_unique):
            _bad.append(f"duplicate_rows={len(_ids) - len(_unique)}")
        if _idx != (_unique - _tomb):
            _bad.append(f"index_mismatch={len(_idx)} vs {len(_unique - _tomb)}")
        if _idx & _tomb:
            _bad.append(f"index_tomb_intersect={len(_idx & _tomb)}")
        if _stale:
            _bad.append(f"stale_rows={_stale}")
        if _bad:
            _module_logger.error(
                f"[493.231C r3.3c] startup_cold_postcheck_failed "
                f"rows={len(_ids)} unique={len(_unique)} index={len(_idx)} "
                f"{' '.join(_bad)}")
            raise RuntimeError("startup_cold_postcheck_failed:" + ",".join(_bad))

    def load_batch_lazy(self, nodes: list[PulseNode]) -> dict[str, int]:
        """★阶段D：启动按需加载（冷存储启用时的替代 load_batch）。

        按 `_determine_pool` 分流：
        - 落热/温池的节点 → 进内存（复用 load_batch 逻辑）。
        - 落冷池的节点 → 直接写冷存 Parquet + 标记 evicted，不进内存。

        冷存储未启用时，行为等价 load_batch（零回归）。
        返回统计：{"in_memory": int, "in_cold_disk": int}。
        """
        if not self._cold_storage_enabled:
            self.load_batch(nodes)
            return {"in_memory": len(nodes), "in_cold_disk": 0}

        # ★493.231C r3.3c-r2：启动冷存就绪门（compaction 完成前不得扫描/写 cold）
        _t_wait231c = time.time()
        if not self._m231c_startup_cold_ready.wait(timeout=60.0):
            self._log(LogLevel.ERROR,
                      "[493.231C r3.3c-r2] startup_cold_wait_timeout（60s）")
            raise RuntimeError("startup_cold_wait_timeout")
        if getattr(self, "_m231c_startup_cold_error", None):
            self._log(LogLevel.ERROR,
                      f"[493.231C r3.3c-r4] {self._m231c_startup_cold_error}")
            raise RuntimeError("startup_cold_compaction_failed")
        if self._cold_compacting:
            self._log(LogLevel.ERROR,
                      "[493.231C r3.3c-r2] cold_compaction_in_progress，拒绝并发写")
            raise RuntimeError("cold_compaction_in_progress")
        _waited_ms = int((time.time() - _t_wait231c) * 1000)
        try:
            self._ensure_cold_index()
        except Exception as _eil2:
            raise RuntimeError("startup_cold_index_load_failed") from _eil2
        _files_before = self.count_cold_parquet_files()
        _in_memory = 0
        _in_cold = 0
        _skip_existing = 0
        _skip_tomb = 0
        _written_missing = 0
        _missing_nodes = []
        with self._lock:
            _disk231c, _tomb231c, _read_ok231c = self._m231c_cold_disk_index()
            if not _read_ok231c:
                self._log(LogLevel.ERROR,
                          "[493.231C r3.3c] cold_read_incomplete：冷盘读取失败，启动中止")
                raise RuntimeError("cold_read_incomplete")
        with self._lock:
            for node in nodes:
                _nid = node.node_id
                # 幂等：已在内存或已登记驱逐则跳过
                if _nid in self._hot or _nid in self._warm or _nid in self._cold or _nid in self._cold_evicted:
                    continue
                _target = self._determine_pool(node)
                if _target is self._cold:
                    # ★493.231C r3.3c：冷盘已有当前版 → 跳过写盘；墓碑 → 跳过
                    if _nid in _tomb231c:
                        _skip_tomb += 1
                        self._cold_evicted.add(_nid)
                        continue
                    if _nid in _disk231c:
                        if str(getattr(node, "checksum", "") or "") in _disk231c[_nid]:
                            # ★493.320：此处曾两次尝试补登记冷索引（318 刀4 挂 IndexStore、
                            #   319 刀1 直接写 _cold_index），均已回退。原因：冷盘行数 − 索引条数
                            #   的差集全是墓碑（实测 2,296−1,691=605，∩墓碑=605，非墓碑=0），
                            #   活节点已 100% 在索引内，无需补；且本分支之前已有墓碑拦截。勿再补。
                            _skip_existing += 1
                            self._cold_evicted.add(_nid)
                            continue
                        self._log(LogLevel.ERROR,
                                  f"[493.231C r3.3c] cold_disk_stale: {_nid} 冷盘 checksum "
                                  f"与当前节点不一致，拒绝启动")
                        raise RuntimeError("cold_disk_stale")
                    # 冷节点：先写（可能仅进 buffer），成功登记待 flush
                    if self._m49471_write_guard(node):
                        _skip_tomb += 1
                        continue
                    if self._write_cold_node_to_disk(node):
                        _written_missing += 1
                        _missing_nodes.append(node)
                    # 写盘失败则回退进内存，保证数据不丢
                    else:
                        _target[_nid] = node
                        self._update_index_on_add(node)
                        _in_memory += 1
                else:
                    if self._m49471_write_guard(node):
                        _skip_tomb += 1
                        continue
                    # 热/温节点：进内存
                    _target[_nid] = node
                    if self.resonance_engine:
                        try:
                            self.resonance_engine.index_node(node.to_dict())
                        except Exception as e:
                            self._log(LogLevel.DEBUG, f"数据处理异常已忽略: {type(e).__name__}: {e}")
                    self._update_index_on_add(node)
                    _in_memory += 1
                self._total_added += 1
            # ★348刀5：按需装载同样在循环外补一次闸门（理由见 load_batch 同段）
            self._enforce_capacity()  # _m348_d5_lazy_gate
        # ★493.231C r3.3c-r3：missing 节点强制 flush → 重建索引 → 必要时合并回 1 文件
        if _missing_nodes:
            try:
                with self._cold_buf_lock():
                    _left = self._cold_write_buffer
                    self._cold_write_buffer = []
                _flushed = self._flush_cold_buffer_nodes(_left) if _left else 0
                # ★493.231C r3.3c-r4：允许集合 = 旧索引 ∪ missing（禁清空、禁 orphan 回灌）
                _old_idx = dict(getattr(self, "_cold_index", {}) or {})
                _miss_ids = {n.node_id for n in _missing_nodes}
                _allow = set(_old_idx) | _miss_ids
                self._rebuild_cold_index(allow_ids=_allow)
                _idx = getattr(self, "_cold_index", {}) or {}
                _unexpected = set(_idx) - _allow
                if _unexpected:
                    raise RuntimeError(f"cold_index_ownership_failed:orphan={len(_unexpected)}")
                if _miss_ids - set(_idx):
                    raise RuntimeError(f"missing_not_indexed={len(_miss_ids - set(_idx))}")
                _miss_meta = ["evicted", "state", "reload", "evict_ts", "evict_path"]
                for _oid, _ent in _old_idx.items():
                    _new = _idx.get(_oid)
                    if not isinstance(_new, dict) or not isinstance(_ent, dict):
                        continue
                    for _k in _miss_meta:
                        if _k in _ent and _new.get(_k) != _ent.get(_k):
                            raise RuntimeError(f"cold_index_meta_lost:{_oid}:{_k}")
                if self.count_cold_parquet_files() > 1:
                    _cr = self.compact_cold_storage()
                    if not _cr.get("success"):
                        raise RuntimeError(f"compact_failed:{_cr.get('reason')}")
                # ★A2：compaction 后重新读取 cold 行与真实索引，复核 missing
                _disk, _tomb, _ok = self._m231c_cold_disk_index()
                if not _ok:
                    raise RuntimeError("cold_read_incomplete")
                _idx2 = set((getattr(self, "_cold_index", {}) or {}).keys())
                _bad = [n.node_id for n in _missing_nodes
                        if n.node_id not in _idx2
                        or n.node_id not in _disk
                        or str(getattr(n, "checksum", "") or "") not in _disk[n.node_id]]
                if _bad:
                    raise RuntimeError(f"compact_postcheck_failed:missing={len(_bad)}")
                # ★r3.3c-r4b：冷盘出现“非旧索引、非 missing、非墓碑”的 orphan → fail-closed
                _extra = set(_disk) - _allow - set(_tomb)
                if _extra:
                    raise RuntimeError(
                        f"cold_index_ownership_failed:orphan_parquet={len(_extra)}")
                if self.count_cold_parquet_files() != 1:
                    raise RuntimeError("cold_files_not_1")
                for _n in _missing_nodes:
                    self._cold_evicted.add(_n.node_id)
                    if self._index_store is not None:
                        self._index_store.record_change(
                            "add", "level_index",
                            {"evol_level": "L1", "node_id": _n.node_id, "evicted": True})
                    _in_cold += 1
                _module_logger.info(
                    f"[493.231C r3.3c-r3] missing_flushed={_flushed} "
                    f"written_missing={_written_missing} cold_files_after="
                    f"{self.count_cold_parquet_files()} cold_index_after="
                    f"{len(getattr(self, '_cold_index', {}) or {})}")
            except Exception as _mf:
                _module_logger.error(
                    f"[493.231C r3.3c-r3] cold_missing_flush_failed: {_mf}")
                raise RuntimeError("cold_missing_flush_failed") from _mf
        # ★493.240R3：启动同步（无条件）—— 重建索引 + 必要时压缩，确保 P5 自愈写回 parquet
        if self._cold_storage_enabled:
            _idx_before240r3 = len(getattr(self, "_cold_index", {}) or {})
            _healed240r3 = 0
            _compacted240r3 = False
            try:
                self._rebuild_cold_index()
                _healed240r3 = int(getattr(self, "_m240r3_last_healed", 0) or 0)
                _refreshed240r3 = int(getattr(self, "_m242_last_refreshed", 0) or 0)
                _promoted240r3 = int(getattr(self, "_m242_last_promoted", 0) or 0)
                if (_healed240r3 > 0 or _refreshed240r3 > 0 or _promoted240r3 > 0
                        or self.count_cold_parquet_files() > 1):
                    _cr240r3 = self.compact_cold_storage(
                        force=bool(_healed240r3 > 0 or _refreshed240r3 > 0 or _promoted240r3 > 0))
                    if not _cr240r3.get("success"):
                        raise RuntimeError(
                            f"startup_cold_sync_failed:{_cr240r3.get('reason')}")
                    _compacted240r3 = True
                    _healed240r3 = int(_cr240r3.get("healed", _healed240r3) or 0)
                    _refreshed240r3 = int(_cr240r3.get("refreshed", _refreshed240r3) or 0)
                    _promoted240r3 = int(_cr240r3.get("promoted_dropped", _promoted240r3) or 0)
                _module_logger.info(
                    "[493.240R3] 启动同步: index_before=%d index_after=%d "
                    "healed=%d refreshed=%d promoted=%d compacted=%s",
                    _idx_before240r3, len(getattr(self, "_cold_index", {}) or {}),
                    _healed240r3, _refreshed240r3, _promoted240r3, _compacted240r3)
            except RuntimeError:
                raise
            except Exception as _e240r3:
                silent_exc(_e240r3, where="PulseNodePool.load_batch_lazy[240R3]",
                           level="debug")
                raise RuntimeError("startup_cold_sync_failed:exception") from _e240r3
        _module_logger.info(
            f"[493.231C r3.3c-r4b] lazy_cold: skip_existing={_skip_existing} "
            f"skip_tombstone={_skip_tomb} written_missing={_written_missing} "
            f"cold_files_before={_files_before} "
            f"cold_files_after={self.count_cold_parquet_files()} waited_ms={_waited_ms}")
        return {"in_memory": _in_memory, "in_cold_disk": _in_cold,
                "skipped_existing": _skip_existing,
                "skipped_tombstone": _skip_tomb,
                "written_missing": _written_missing}
    def load_instincts(self, nodes: list[PulseNode]):
        """加载本能节点到独立的本能池（启动时调用）"""
        with self._lock:
            for node in nodes:
                node.instinct = True
                if self._m49471_write_guard(node):
                    continue
                self._instinct[node.node_id] = node
    def get_instincts(self) -> list[PulseNode]:
        """获取所有本能节点（推理前置约束使用）"""
        with self._lock:
            return list(self._instinct.values())

    def upgrade_to_instinct(self, node: PulseNode) -> bool:
        """将一个L3节点升级为本能节点"""
        with self._lock:
            if self._m49471_write_guard(node):
                return False
            if len(self._instinct) >= 20:
                # 达到上限，淘汰最旧、最低频的旧本能
                oldest = min(self._instinct.values(),
                           key=lambda n: (n.instinct_active_times, n.instinct_at))
                self._downgrade_instinct(oldest)

            # 从原池中移除
            for pool in [self._hot, self._warm, self._cold]:
                if node.node_id in pool:
                    del pool[node.node_id]
                    break

            # 升级为本能
            node.instinct = True
            node.instinct_at = time.time()
            self._instinct[node.node_id] = node
            return True
    def upgrade_node_level(self, node_id: str, new_level: str) -> bool:
        """
        ★P1-2修复：升级节点的演化层级，同步更新分层索引。
        
        当节点从L1升级到L2，或从L2升级到L3时，分层索引需要同步迁移。
        
        Args:
            node_id: 节点ID
            new_level: 目标层级（L1/L2/L3）
        
        Returns:
            是否成功
        """
        with self._lock:
            # 在三个池中查找节点
            node = None
            source_pool = None
            for pool_name, pool in [("hot", self._hot), ("warm", self._warm), ("cold", self._cold)]:
                if node_id in pool:
                    node = pool[node_id]
                    source_pool = pool
                    break

            if node is None:
                return False

            old_level = node.evol_level
            if old_level == new_level:
                return True

            # 更新节点的演化层级
            node.evol_level = new_level
            if hasattr(node, "_update_checksum"):
                node._update_checksum()
            else:
                _module_logger.debug(
                    f"[493.265] 节点缺少 _update_checksum，checksum 未刷新: "
                    f"{getattr(node, 'node_id', '?')} ({type(node).__name__})")

            # ★P1-2核心修复：同步迁移分层索引
            if old_level in self._level_index:
                self._level_index[old_level].discard(node_id)
            if new_level in self._level_index:
                self._level_index[new_level].add(node_id)

            # 如果升级到L3，移到热池
            if new_level == PulseNode.EVOL_L3 and source_pool is not self._hot:
                del source_pool[node_id]
                self._hot[node_id] = node

            return True
    def _downgrade_instinct(self, node: PulseNode):
        """降级本能节点回L3"""
        node.instinct = False
        node.instinct_at = 0.0
        del self._instinct[node.node_id]
        self._hot[node.node_id] = node
    # ========== 淘汰机制 ==========

    def purge_obsolete(self, max_age_days: float = 30.0) -> int:
        """
        清理过期的节点。
        
        ★P1-1修复：区分L1和L2的淘汰策略
        - L1节点：直接物理删除
        - L2节点：降级为L1（演化降级），保留知识沉淀
        - L3节点：永不淘汰
        
        Args:
            max_age_days: L1节点的最大存活天数
            
        Returns:
            淘汰/降级的节点数
        """
        purged = 0

        with self._lock:
            # ★P1-1修复：先处理L2降级，再处理L1删除
            # 遍历所有池，找出过时的L2节点并降级
            for pool in [self._cold, self._warm, self._hot]:
                downgrade_ids = []

                for node_id, node in pool.items():
                    if node.evol_level == PulseNode.EVOL_L2 and node.is_obsolete(max_age_days):
                        downgrade_ids.append(node_id)

                for node_id in downgrade_ids:
                    node = pool[node_id]
                    # ★P1-1修复：L2节点不删除，降级为L1
                    node.evol_level = PulseNode.EVOL_L1
                    node.importance = PulseNode.IMPORTANCE_C
                    node.abstraction = max(0.0, node.abstraction - 0.2)
                    if hasattr(node, "_update_checksum"):
                        node._update_checksum()
                    else:
                        _module_logger.debug(
                            f"[493.265] 节点缺少 _update_checksum，checksum 未刷新: "
                            f"{getattr(node, 'node_id', '?')} ({type(node).__name__})")
                    # 更新分层索引：从L2迁移到L1
                    if "L2" in self._level_index:
                        self._level_index["L2"].discard(node_id)
                    if "L1" in self._level_index:
                        self._level_index["L1"].add(node_id)
                    # 从当前池移到冷池（L1+低重要性）
                    if pool is not self._cold:
                        del pool[node_id]
                        self._cold[node_id] = node
                    purged += 1

            # 再处理L1的物理删除
            for pool in [self._cold, self._warm, self._hot]:
                obsolete_ids = []

                for node_id, node in pool.items():
                    if node.evol_level == PulseNode.EVOL_L1 and node.is_obsolete(max_age_days):
                        obsolete_ids.append(node_id)

                for node_id in obsolete_ids:
                    node = pool.pop(node_id)
                    # ★493.471 补正 P1-2：清理侧物理删除同样先落墓碑（带 value 记 chash）
                    if self._m49471_all_writes_on():
                        self._m208_add_tombstone(
                            node_id, "m198_purge",
                            node_value=getattr(node, "value", None))
                    if self.resonance_engine:
                        self.resonance_engine.remove_node(
                            node_id,
                            freq=node.frequency_signature,
                            space_path=node.space_path
                        )
                    # 清理分层索引和路径索引
                    self._update_index_on_remove(node)
                    purged += 1
                    self._total_removed += 1

        return purged
    def get_path_distribution(self) -> dict[str, int]:
        """
        获取知识树各一级路径下的节点分布。
        用于自我认知评估自己的知识强项和盲区。
        """
        with self._lock:
            all_nodes = list(self._hot.values()) + list(self._warm.values()) + list(self._cold.values())

        path_dist = {}
        for node in all_nodes:
            path = getattr(node, 'space_path', '/')
            parts = path.strip('/').split('/')
            root_path = '/' + parts[0] if parts and parts[0] else '/'
            path_dist[root_path] = path_dist.get(root_path, 0) + 1

        return path_dist

    # ========== 统计信息 ==========

    def get_stats(self) -> dict[str, Any]:
        """获取节点池统计信息（肾脏淘汰决策依据）"""
        with self._lock:
            hot_count = len(self._hot)
            warm_count = len(self._warm)
            cold_count = len(self._cold)
            total = hot_count + warm_count + cold_count

            # 演化分布
            evol_dist = {"L1": 0, "L2": 0, "L3": 0}
            for node in list(self._hot.values()) + list(self._warm.values()) + list(self._cold.values()):
                evol_dist[node.evol_level] = evol_dist.get(node.evol_level, 0) + 1

        return {
            "total_nodes": total,
            "total_including_evicted": total + len(self._cold_evicted),
            "evicted_count": len(self._cold_evicted),
            "hot_count": hot_count,
            "warm_count": warm_count,
            "cold_count": cold_count,
            "total_added": self._total_added,
            "total_removed": self._total_removed,
            "total_activated": self._total_activated,
            "evol_distribution": evol_dist,
            "max_hot": self._max_hot,
            "max_warm": self._max_warm,
            "instinct_count": len(self._instinct),
        }

    # ========== ★登顶路线图-山 1 P1：记忆验证闭环 ==========

    def run_memory_verification(self, dormant_days: float = 14.0,
                                stale_days: float = 45.0,
                                reinforce_threshold: float = 0.55,
                                sample_limit: int = 2000) -> dict[str, Any]:
        """
        记忆验证闭环：周期性检验记忆是否仍有效，并给出强化/沉睡/清理的验证反馈。

        设计理念（对标“生命体记忆会自我校验”）：
        - 记忆不是静态存储，而是持续被验证的过程。
        - 高频激活的记忆→ 验证有效→ 强化（hebbian_weight 提升）。
        - 长期未激活但重要的记忆→ 标记 dormant（沉睡保留，不删除）。
        - 长期未激活且低价值的记忆→ 建议清理（交由 purge_obsolete）。

        活性评分（0~1）：
        score = 时间新鲜度(40%) + 激活频率(30%) + 演化层级(20%) + 重要性(10%)

        Args:
            dormant_days: 超过此天数未激活且重要→ 沉睡候选
            stale_days: 超过此天数未激活且低价值→ 清理候选
            reinforce_threshold: 活性评分超过此值→ 强化候选
            sample_limit: 最大评估节点数（防止大规模过时性能降级）

        Returns:
            {
              "total_evaluated": int,
              "active_count": int, "dormant_count": int, "stale_count": int,
              "reinforce_candidates": [{"node_id", "value", "score", "action"}],
              "dormant_candidates": [{"node_id", "value", "action"}],
              "cleanup_candidates": [{"node_id", "value", "action"}],
              "applied_reinforcements": int,
              "verified_at": float,
            }
        """
        import time as _t
        _now = _t.time()

        with self._lock:
            _all_nodes = list(self._hot.values()) + list(self._warm.values()) + list(self._cold.values())

        _total = len(_all_nodes)
        _sampled = _all_nodes[:sample_limit]

        _active, _dormant, _stale = 0, 0, 0
        _reinforce_cands: list[dict] = []
        _reinforce_nodes: list = []  # 缓存节点对象引用（避免在锁内调用 self.get 导致死锁）
        _dormant_cands: list[dict] = []
        _cleanup_cands: list[dict] = []
        _downgrade_cands: list[dict] = []
        _applied = 0

        _importance_w = {"S": 1.0, "A": 0.8, "B": 0.5, "C": 0.2}

        for _node in _sampled:
            try:
                _is_l3 = getattr(_node, "evol_level", "") == "L3"
                _is_instinct = bool(getattr(_node, "instinct", False))
                # L3 / 本能节点不参与沉睡/清理评估（永久保留）
                # L3 / 本能节点不参与沉睡/清理评估（永久保留）
                if _is_l3 or _is_instinct:
                    _active += 1
                    if _is_l3:
                        # ★T-123d（D040 C2·断4门修）：降级判定挪进扫池段（纯结构接线）。
                        #   conflict_count 现网恒 0（C2 不动写侧）→ should_downgrade_l3 永 False，
                        #   本批零降级、零行为变化；保险丝 N=1 与 l3_downgraded 键同步预埋。
                        try:
                            if _node.should_downgrade_l3() and self._l3_fuse_allows():
                                _downgrade_cands.append({
                                    "node_id": getattr(_node, "node_id", "?"),
                                    "value": str(getattr(_node, "value", ""))[:50],
                                    "action": "downgrade_l3",
                                    "node": _node,  # ★T-127b：缓存节点引用，供执行段动作段四同步降 L2 使用
                                })
                                # ★T-127b：_l3_fuse_record() 已从收集块挪到执行段（修 T-125a 误接位置 bug）
                        except Exception as e:
                            silent_exc(e, where="nucleus.mnemosyne.PulseNodePool::run_memory_verification L1751", level="debug")
                    continue

                _last = getattr(_node, "last_activated", 0.0) or _now
                _age_days = (_now - _last) / 86400.0
                _act_count = max(0, int(getattr(_node, "activation_count", 0)))
                _hebbian = max(0.0, float(getattr(_node, "hebbian_weight", 0.0) or 0.0))
                _imp = getattr(_node, "importance", "C") or "C"
                _imp_w = _importance_w.get(_imp, 0.3)

                # 活性评分
                _freshness = 1.0 / (1.0 + _age_days * 0.1)          # 时间新鲜度
                _freq = min(1.0, _act_count / 30.0)                  # 激活频率
                _level_w = 0.6 if getattr(_node, "evol_level", "") == "L2" else 0.4
                _score = (0.40 * _freshness + 0.30 * _freq
                          + 0.20 * _level_w + 0.10 * _imp_w)

                _val = str(getattr(_node, "value", ""))[:50]

                if _age_days <= dormant_days:
                    _active += 1
                    if _score >= reinforce_threshold and _hebbian < 0.9:
                        _reinforce_cands.append({
                            "node_id": getattr(_node, "node_id", "?"),
                            "value": _val,
                            "score": round(_score, 3),
                            "action": "reinforce",
                        })
                        _reinforce_nodes.append(_node)
                elif _imp_w >= 0.5:
                    # 重要但沉睡→ 标记 dormant（不删）
                    _dormant += 1
                    if getattr(_node, "state", "") != "dormant":
                        _node.state = "dormant"
                        _dormant_cands.append({
                            "node_id": getattr(_node, "node_id", "?"),
                            "value": _val,
                            "action": "mark_dormant",
                        })
                elif _age_days > stale_days:
                    _stale += 1
                    _cleanup_cands.append({
                        "node_id": getattr(_node, "node_id", "?"),
                        "value": _val,
                        "action": "purge",
                    })
            except Exception as e:
                _module_logger.warning(f"记忆验证·节点遍历异常(已跳过该节点): {e}", exc_info=True)
                continue

        # ========== ★T-127b（D040 W7-B·断4门修·动作段）：执行 L3→L2 降级 ==========
        # 收集块（上方）仅做"判定 + 候选登记"；真正的降级动作（四同步 + 保险丝记录）
        # 在此执行，修 T-125a 把 _l3_fuse_record 误接在收集块的位置 bug。
        _l3_downgraded = 0
        with self._lock:
            for _cand in _downgrade_cands:
                _node = _cand.get("node")
                if _node is None:
                    continue
                try:
                    # ③ 案丙 locked 豁免：本能 / 主器官 / 受保护空间路径不降级
                    if bool(getattr(_node, "instinct", False)):
                        continue
                    if getattr(_node, "source_organ", "") == "main":
                        continue
                    _space_path = getattr(_node, "space_path", "/") or "/"
                    _sp_norm = _space_path.rstrip("/")
                    _exempt_prefixes = ("/自我/架构", "/身份", "/本能", "/自我理解/代码")
                    if any(_sp_norm == _p or _sp_norm.startswith(_p + "/") for _p in _exempt_prefixes):
                        continue
                    # 锁内 should_downgrade_l3() 复核（收集块已判一次，执行段再判，双保险）
                    if not _node.should_downgrade_l3():
                        continue
                    if not self._l3_fuse_allows():
                        continue
                    # ① 四同步：level 改 + state 保持 + version+=1 + checksum + 索引成对
                    _old_level = _node.evol_level
                    self._update_index_on_remove(_node)   # 用旧 level 从分层/路径索引摘除
                    _node.evol_level = PulseNode.EVOL_L2
                    _node.version = int(getattr(_node, "version", 0) or 0) + 1
                    if hasattr(_node, "_update_checksum"):
                        _node._update_checksum()
                    self._update_index_on_add(_node)      # 用新 level 入索引
                    _l3_downgraded += 1
                    # ★T-127b：保险丝记录（从收集块挪到执行段，修位置 bug）
                    self._l3_fuse_record()
                    # ④ 返回键 + 日志：[L3降级] INFO 行供 T+6h 判据直接命中
                    _module_logger.info(
                        f"[L3降级] node_id={getattr(_node, 'node_id', '?')} {_old_level}->L2 "
                        f"state={getattr(_node, 'state', '')} space_path={_space_path} "
                        f"source_organ={getattr(_node, 'source_organ', '')}")
                except Exception as _e:
                    _module_logger.warning(
                        f"[L3降级] 单节点降级失败(已忽略): {type(_e).__name__}: {_e}")

        # 执行强化反馈（活跃记忆被验证有效 → 提升 hebbian_weight）
        # 注意：不能在锁内调用 self.get()（普通 Lock 不可重入，会死锁）。
        # 这里直接操作评估阶段缓存的节点对象引用。
        with self._lock:
            for _node in _reinforce_nodes[:200]:
                try:
                    _node.hebbian_weight = min(1.0, getattr(_node, "hebbian_weight", 0.0) + 0.05)
                    _applied += 1
                except Exception as e:
                    silent_exc(e, "nucleus/mnemosyne/PulseNodePool.py:1846:run_memory_verification", level="warning")
                    continue

        return {
            "total_evaluated": _total,
            "sampled": len(_sampled),
            "active_count": _active,
            "dormant_count": _dormant,
            "stale_count": _stale,
            "reinforce_candidates": _reinforce_cands,
            "dormant_candidates": _dormant_cands,
            "cleanup_candidates": _cleanup_cands,
            "applied_reinforcements": _applied,
            "l3_downgraded": _l3_downgraded,
            "l3_downgrade_candidates": len(_downgrade_cands),
            "verified_at": _now,
        }

    # ========== ★T-123d（D040 C2）：L3 降级保险丝 N=1（每日最多 1 个 L3 降级，跨重启持久化） ==========
    _L3_FUSE_DAILY_MAX = 1

    def _l3_fuse_state(self) -> dict:
        """读取保险丝持久化状态（date + count），文件缺失/损坏即返回空态。"""
        import json as _json
        import os as _os
        _here = _os.path.dirname(_os.path.abspath(__file__))
        _root = _os.path.dirname(_os.path.dirname(_here))  # ★T-125a：修正越界（原三级dirname落到项目根父目录）
        _path = _os.path.join(_root, "data", "l3_downgrade_fuse.json")
        try:
            with open(_path, encoding="utf-8") as _f:
                return _json.load(_f)
        except Exception as _e:
            silent_exc(_e, where="PulseNodePool._l3_fuse_state[424刀1]", level="debug")
            return {"date": "", "count": 0}

    def _l3_fuse_allows(self) -> bool:
        """今日降级额度是否未满（N=1/日）。跨重启按日期串比较，新的一天重置。"""
        import time as _t
        _st = self._l3_fuse_state()
        _today = _t.strftime("%Y-%m-%d")
        if _st.get("date") != _today:
            return True
        return int(_st.get("count", 0)) < self._L3_FUSE_DAILY_MAX

    def _l3_fuse_record(self) -> None:
        """保险丝记一笔（125 批接通降级执行点，跨重启持久化，原子写复用 safe_write_json）。"""
        import os as _os
        import time as _t
        _here = _os.path.dirname(_os.path.abspath(__file__))
        _root = _os.path.dirname(_os.path.dirname(_here))  # ★T-125a：修正越界（原三级dirname落到项目根父目录）
        _path = _os.path.join(_root, "data", "l3_downgrade_fuse.json")
        _today = _t.strftime("%Y-%m-%d")
        _st = self._l3_fuse_state()
        if _st.get("date") != _today:
            _st = {"date": _today, "count": 0}
        _st["count"] = int(_st.get("count", 0)) + 1
        try:
            if safe_write_json is not None:
                safe_write_json(_path, _st)
            else:
                _module_logger.warning(
                    f"[L3保险丝] safe_write_json 不可用，跳过记录: {_path}")
        except Exception as _e:
            _module_logger.warning(
                f"[L3保险丝] 记录失败(已忽略): {type(_e).__name__}: {_e}")

    def start_memory_verification_loop(self, interval_hours: float = 6.0,
                                       stale_days: float = 45.0,
                                       initial_delay_hours: float = 0.0) -> bool:
        """★登顶路线图-山 1 P1：启动记忆验证闭环定时调度。

        ★主线第61批 T2/P1：新增 initial_delay_hours（首跑延迟，小时）。
        ★主线第62批 T1/P1（星轨裁决方案B）：语义修正为「推迟」——
          >0 时首次等 interval + 该时长（默认由 config 给 5~30 分钟），之后恢复每 interval 一轮；
          =0 时严格沿用旧行为（首次即等一个完整 interval 周期）——零回归。
          历史：第61批曾实现为「提前」（首次只等该时长），与错峰避峰原意相反，本批修正。

        以 daemon 线程周期性运行 run_memory_verification，
        并与 purge_obsolete 联动（清理过时低价值记忆）。
        不块坞主线程，异常自动跳过不影响主链路。
        """
        import threading as _th
        import time as _t

        if getattr(self, "_mem_verify_thread", None) and self._mem_verify_thread.is_alive():
            return False

        _running = {"flag": True}
        self._mem_verify_stop = _running

        def _loop():
            _log = getattr(self, "_mem_verify_logger", None)
            _interval = max(0.5, float(interval_hours)) * 3600.0
            # ★主线第62批 T1/P1（方案B）：首跑推迟量（秒）。>0 → 首次等 interval + 该时长；
            #   =0 → 首次即等一个完整周期（与第61批改造前完全一致）——零回归。
            try:
                _first_delay = max(0.0, float(initial_delay_hours)) * 3600.0
            except (TypeError, ValueError) as _e171:
                silent_exc(_e171, where="nucleus/mnemosyne/PulseNodePool.py::_loop.2227", level="debug")
                _first_delay = 0.0
            # ★主线第62批 T1/P1（星轨裁决方案B）：修正语义为「推迟」
            #   旧行为（第61批）：_first_delay > 0 -> 首次只等 _first_delay（把首跑提前，
            #           与「错峰避峰」原意相反）
            #   新行为（本批）：_first_delay > 0 -> 首次等 interval + _first_delay（推迟首跑）
            #   _first_delay == 0 -> 首次等 interval（与第61批改造前完全一致，零回归）
            _sleep_s = _interval + _first_delay
            while _running["flag"]:
                _t.sleep(_sleep_s)
                _sleep_s = _interval
                try:
                    _report = self.run_memory_verification(stale_days=stale_days)
                    _stale_n = len(_report.get("cleanup_candidates", []))
                    _reinforce_n = _report.get("applied_reinforcements", 0)
                    # ② 三连护栏：降级发生同轮禁 purge（防降级->L2->同轮物理删除）
                    _l3_downgraded_n = int(_report.get("l3_downgraded", 0) or 0)
                    if _stale_n > 0 and _l3_downgraded_n == 0:
                        _purged = self.purge_obsolete(max_age_days=30.0)
                    else:
                        _purged = 0
                    if _log:
                        _log(f"记忆验证闭环: "
                             f"评估{_report.get('total_evaluated', 0)}节点, "
                             f"强化{_reinforce_n}, 沉睡{len(_report.get('dormant_candidates', []))}, "
                             f"清理候选{_stale_n}, 实际淘汰{_purged}, L3候选{_report.get('l3_downgrade_candidates', 0)}, 降级{_report.get('l3_downgraded', 0)}")
                except Exception as e:
                    _module_logger.warning(f"记忆验证闭环·异常(已跳过本轮): {e}", exc_info=True)
                    continue

        _thr = _th.Thread(target=_loop, name="MemoryVerifyLoop", daemon=True)
        self._mem_verify_thread = _thr
        _thr.start()
        return True

    def stop_memory_verification_loop(self) -> None:
        """停止记忆验证定时调度。"""
        _stop = getattr(self, "_mem_verify_stop", None)
        if _stop:
            _stop["flag"] = False

    # ========== 内部方法 ==========

    def _determine_pool(self, node: PulseNode) -> dict[str, PulseNode]:
        """
        根据节点属性确定目标池。
        
        规则:
            - L3 → 热池（无条件）
            - L2 + S/A → 热池 
            - L2 + B/C → 温池
            - L1 + S/A → 温池
            - L1 + B/C → 冷池
        """
        if node.evol_level == PulseNode.EVOL_L3:
            return self._hot

        if node.evol_level == PulseNode.EVOL_L2:
            if node.importance in (PulseNode.IMPORTANCE_S, PulseNode.IMPORTANCE_A):
                return self._hot
            return self._warm

        # L1
        if node.importance in (PulseNode.IMPORTANCE_S, PulseNode.IMPORTANCE_A):
            return self._warm
        return self._cold

    def _enforce_capacity(self):
        """★知识体系·容量治理：热/温池超限时逐级降级（L3 永不降级，保证生命线知识常驻）。"""
        # 热池超限：把最久未激活的非 L3 节点降级到温池
        while len(self._hot) > self._max_hot:
            _victim = None
            for _node in self._hot.values():
                if _node.evol_level != PulseNode.EVOL_L3:
                    if _victim is None or _node.last_activated < _victim.last_activated:
                        _victim = _node
            if _victim is None:
                break  # 全是 L3，无法降级
            del self._hot[_victim.node_id]
            self._warm[_victim.node_id] = _victim

        # 温池超限：把最久未激活节点降级到冷池
        while len(self._warm) > self._max_warm:
            _victim = min(self._warm.values(), key=lambda n: n.last_activated)
            del self._warm[_victim.node_id]
            # ★阶段D：冷存储启用时，温池超限的 L1 节点直接驱逐到磁盘冷存（而非先进 _cold 再等超限），
            # 形成「温层按需 → 冷层归档召回」的完整换入换出闭环。
            if (self._cold_storage_enabled
                    and _victim.evol_level == PulseNode.EVOL_L1
                    and self._write_cold_node_to_disk(_victim)):
                self._cold_evicted.add(_victim.node_id)
                # ★338刀3：**这条才是生产真走的驱逐路径**（warm 溢出→L1 直接写盘，
                #   不进 _cold 也就不走 _evict_cold_node）。不在这里留痕，就会出现
                #   “真的驱逐了但日志里一条都没有”——正是 4 天 0 驱逐的真正成因之一。
                self._m169_cold_trace(
                    "evict", _victim.node_id, True,
                    "warm溢出直写 evol_level={}".format(
                        getattr(_victim, "evol_level", "?")))
                _module_logger.info(
                    "[338冷化] 驱逐 类=%s 条=1 回载=可用 路径=warm溢出直写 存留=%d",
                    str(getattr(_victim, "evol_level", "?") or "?"),
                    len(self._cold_evicted))
                # ★343刀6：**生产真路径**也要记账（只补前者=日志永远空白，338 教训）
                self._m343_record_eviction(_victim, "warm_overflow")
                if self._index_store is not None:
                    self._index_store.record_change(
                        "add", "level_index",
                        {"evol_level": "L1", "node_id": _victim.node_id, "evicted": True}
                    )
            else:
                self._cold[_victim.node_id] = _victim

    def _enforce_cold_cache(self):
        """★阶段B'：冷池超限时驱逐最久未激活节点到磁盘（LRU）。

        仅当冷存储启用时调用。驱逐直到冷池 ≤ _max_cold_cache。
        ★第162批刀3 接线修复：原实现把 cold_compaction 自适应节流（should_execute）
        误挂到驱逐入口并 `if not should_execute: return`，导致运行时（runtime_metrics 在位）
        驱逐几乎恒被短路跳过（0 驱逐→0 flush→0 重建）。驱逐属内存容量保护，须随时可触发；
        compaction 节流改由 compact_cold_storage 自行处理，此处不再阻断。
        """
        # ★第162批刀3：保留 cold_compaction 注册/探测（兼容既有接线锚点），但不以之阻断驱逐
        try:
            from nucleus.runtime_metrics import get_adaptive_controller
            _ctrl = get_adaptive_controller()
            _ctrl.register("cold_compaction", 600)
            if _ctrl.should_execute("cold_compaction"):
                _module_logger.debug(
                    "[第162批刀3] 冷存compaction窗口可用（驱逐后由 compact_cold_storage 接管）")
        except Exception as e:
            silent_exc(e, where="nucleus.mnemosyne.PulseNodePool::_enforce_cold_cache L2054", level="debug")
        if not self._cold_storage_enabled:
            return
        # ★第170批 C10（L-7）：分位动态化驱逐替代固定阈值（灰度开关）
        import config as _cfg_c10
        if getattr(_cfg_c10, "ENABLE_COLD_POOL_PERCENTILE_SHRINK", False):
            self._enforce_cold_cache_percentile()
        else:
            self._enforce_cold_cache_lru()

    def _enforce_cold_cache_lru(self):
        """旧策略（默认）：冷池超 ``_max_cold_cache`` 固定阈值 → LRU 驱逐最久未激活节点。"""
        _evicted = 0
        while len(self._cold) > self._max_cold_cache:
            _victim = min(self._cold.values(), key=lambda n: n.last_activated)
            if not self._evict_cold_node(_victim):
                # 驱逐失败（如 pyarrow 缺失），停止避免死循环
                break
            _evicted += 1
        if _evicted:
            _module_logger.info(
                f"[第162批刀3] 冷池超限驱逐 {_evicted} 个节点到磁盘（阈值 {self._max_cold_cache}）")

    def _enforce_cold_cache_percentile(self):
        """★第170批 C10（L-7）：按最近访问分位数动态驱逐，防风暴。

        驱逐 ``last_access`` 最低 ``COLD_POOL_SHRINK_PERCENTILE`` 分位（默认 20%），
        每批上限 ``COLD_POOL_SHRINK_BATCH_MAX``（默认 1000），批间间隔
        ``COLD_POOL_SHRINK_BATCH_INTERVAL_SEC``（默认 600s=10min）防护风暴：
        距上次驱逐不足间隔则本次跳过，等待下一触发窗口自然收敛（分两次每次 -1000）。
        ★零 try/except：避免新增静默 except handler（cw2 门禁）。
        """
        _now = time.time()
        _last = getattr(self, "_last_cold_shrink_ts", 0.0) or 0.0
        import config as _cfg_c10
        _interval = float(getattr(_cfg_c10, "COLD_POOL_SHRINK_BATCH_INTERVAL_SEC", 600))
        if _now - _last < _interval:
            return  # 风暴防护：间隔不足，跳过本次
        _n = len(self._cold)
        if _n == 0:
            return
        # 容量下限门槛：仅当冷池超出 _max_cold_cache 才触发分位收缩，
        # 保留容量下限（避免池被持续抽干）；同时承接「替代固定阈值」的触发语义——
        # 旧逻辑是「超阈值就 LRU 一路删到 ≤ 阈值」，新逻辑改为「超阈值时按分位批量删」。
        if _n <= self._max_cold_cache:
            return
        _pct = max(0.0, min(1.0, float(getattr(_cfg_c10, "COLD_POOL_SHRINK_PERCENTILE", 0.20))))
        _target = int(_n * _pct)
        if _target <= 0:
            return
        _batch = min(_target, int(getattr(_cfg_c10, "COLD_POOL_SHRINK_BATCH_MAX", 1000)))
        _victims = sorted(self._cold.values(),
                          key=lambda n: getattr(n, "last_activated", 0.0))[:_batch]
        _evicted = 0
        for _v in _victims:
            if not self._evict_cold_node(_v):
                break
            _evicted += 1
        if _evicted:
            self._last_cold_shrink_ts = _now
            _ts = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(_now))
            _module_logger.info(
                f"[第170批 C10] 冷池分位驱逐完成 ts={_ts} "
                f"收缩节点数={_target} 实驱逐={_evicted} "
                f"(最低 {int(_pct * 100)}% 分位，批上限 {int(_batch)}，"
                f"间隔 {int(_interval)}s)")
    # ========== ★P3-1新增：分层索引维护方法 ==========

    @staticmethod
    def _iter_path_prefixes(space_path: str) -> list[str]:
        """
        ★知识体系·路径索引优化：生成路径的所有前缀（含根路径与全路径）。

        例：/技术/编程/Python → ['/', '/技术', '/技术/编程', '/技术/编程/Python']
        使深层路径查询能精确命中索引，而非全量扫描根路径（上百亿规模下关键）。
        """
        _parts = [p for p in space_path.split('/') if p]
        if not _parts:
            return ['/']
        _prefixes = ['/']
        _cur = ''
        for _p in _parts:
            _cur += '/' + _p
            _prefixes.append(_cur)
        return _prefixes

    def _update_index_on_add(self, node: PulseNode):
        """
        添加节点时更新分层索引和全路径前缀索引。
        """
        _level = node.evol_level
        if _level in self._level_index:
            self._level_index[_level].add(node.node_id)

        _path = getattr(node, 'space_path', '/')
        if not str(_path or "").strip():      # ★493.236 刀3：空路径写入侧兜底
            _path = "/未分类"
            try:
                node.space_path = _path
            except Exception as _es:
                silent_exc(_es, where="PulseNodePool._update_index_on_add[236]", level="debug")
        for _prefix in self._iter_path_prefixes(_path):
            _ids = self._path_index.get(_prefix)
            if _ids is None:
                _ids = set()
                self._path_index[_prefix] = _ids
            _ids.add(node.node_id)
        # 新增节点可能携带语义关系，标记横向索引待重建
        self._semantic_index_valid = False
        # ★阶段C'：外置索引增量 WAL（开关开启时追加变更，不立即写盘）
        if self._index_store is not None:
            self._index_store.record_change(
                "add", "level_index", {"evol_level": _level, "node_id": node.node_id, "evicted": False}
            )
            for _prefix in self._iter_path_prefixes(_path):
                self._index_store.record_change(
                    "add", "path_index", {"path_prefix": _prefix, "node_id": node.node_id}
                )

    def _update_index_on_remove(self, node: PulseNode):
        """
        移除节点时清理分层索引和全路径前缀索引。
        """
        _level = node.evol_level
        if _level in self._level_index:
            self._level_index[_level].discard(node.node_id)

        _path = getattr(node, 'space_path', '/')
        for _prefix in self._iter_path_prefixes(_path):
            _ids = self._path_index.get(_prefix)
            if _ids is not None:
                _ids.discard(node.node_id)
                if len(_ids) == 0:
                    del self._path_index[_prefix]
        # 移除节点后横向索引失效
        self._semantic_index_valid = False
        # ★阶段C'：外置索引增量 WAL
        if self._index_store is not None:
            self._index_store.record_change(
                "remove", "level_index", {"evol_level": _level, "node_id": node.node_id, "evicted": False}
            )
            for _prefix in self._iter_path_prefixes(_path):
                self._index_store.record_change(
                    "remove", "path_index", {"path_prefix": _prefix, "node_id": node.node_id}
                )

    def _get_path_prefix_ids(self, space_path_prefix: str) -> set | None:
        """
        根据路径前缀从全路径索引中获取候选节点ID集合（支持父路径/子路径模糊匹配）。
        """
        _result = set()
        _prefix = space_path_prefix.rstrip('/')
        for _path_key, _ids in self._path_index.items():
            if _path_key.startswith(_prefix) or _prefix.startswith(_path_key):
                _result.update(_ids)
        return _result or None

    # ========== 横向联系（语义关系 / 关联节点）索引与查询 ==========

    def _ensure_semantic_index(self):
        """
        懒构建横向语义索引（反向邻接：target_node_id → {(source_id, relation_type)}）。

        语义关系由肝脏在压缩/融合时写入节点（add_semantic_relation），
        数量稀疏且集中在 L2/L3，故按需重建成本可控。脏标记在增删节点时置位。
        """
        if self._semantic_index_valid:
            return
        _new_index: dict[str, set] = {}
        with self._lock:
            for _pool in (self._hot, self._warm, self._cold):
                for _node in _pool.values():
                    for _rel in (getattr(_node, 'semantic_relations', None) or []):
                        if not isinstance(_rel, dict):
                            continue
                        _tid = _rel.get('target_node_id', '')
                        _rtype = _rel.get('relation_type', '')
                        if _tid:
                            _new_index.setdefault(_tid, set()).add((_node.node_id, _rtype))
                    for _lid in (getattr(_node, 'linked_nodes', None) or []):
                        if _lid:
                            _new_index.setdefault(_lid, set()).add((_node.node_id, 'linked'))
        self._semantic_index = _new_index
        self._semantic_index_valid = True

    def invalidate_semantic_index(self):
        """★公开接口：外部在批量写入语义关系后调用，强制下次查询重建横向索引。"""
        self._semantic_index_valid = False

    def get_related_nodes(self, node_id: str, relation_type: str | None = None,
                          limit: int = 10) -> list["PulseNode"]:
        """
        ★横向联系查询：返回与指定节点存在语义关系/关联的节点列表。

        双向遍历：
          - 前向：读取 node_id 自身的 semantic_relations / linked_nodes
          - 反向：从横向索引读取「谁指向了 node_id」

        Args:
            node_id: 源节点ID
            relation_type: 关系类型过滤（causal/analogy/hierarchy/cooccurrence/linked）
            limit: 返回上限
        """
        self._ensure_semantic_index()
        _seen: set[str] = set()
        _result: list[PulseNode] = []

        def _resolve(_nid: str) -> PulseNode | None:
            return (self._hot.get(_nid) or self._warm.get(_nid)
                    or self._cold.get(_nid) or self._instinct.get(_nid))

        def _append(_nid: str) -> bool:
            if _nid in _seen:
                return False
            _target = _resolve(_nid)
            if _target is None:
                return False
            _seen.add(_nid)
            _result.append(_target)
            return len(_result) >= limit

        _source = _resolve(node_id)
        if _source is not None:
            # 前向：自身语义关系
            for _rel in (getattr(_source, 'semantic_relations', None) or []):
                if not isinstance(_rel, dict):
                    continue
                _rtype = _rel.get('relation_type', '')
                if relation_type and _rtype != relation_type:
                    continue
                if _append(_rel.get('target_node_id', '')):
                    return _result
            # 前向：自身关联节点
            if relation_type in (None, 'linked'):
                for _lid in (getattr(_source, 'linked_nodes', None) or []):
                    if _append(_lid):
                        return _result

        # 反向：谁指向了 node_id
        with self._lock:
            _incoming = list(self._semantic_index.get(node_id, set()))
        for _sid, _rtype in _incoming:
            if relation_type and _rtype != relation_type:
                continue
            if _sid != node_id and _append(_sid):
                return _result

        return _result

    def get_semantic_relation_stats(self) -> dict[str, int]:
        """★横向联系统计：各关系类型的边数（用于观测横向联系覆盖度）。"""
        self._ensure_semantic_index()
        _stats: dict[str, int] = {}
        with self._lock:
            for _incoming in self._semantic_index.values():
                for _sid, _rtype in _incoming:
                    _stats[_rtype] = _stats.get(_rtype, 0) + 1
        return _stats

    def _promote_to_warm(self, node: PulseNode):
        """
        将冷池节点提升到温池。
        
        冷池节点被访问时自动调用。
        """
        node_id = node.node_id
        if node_id in self._cold:
            del self._cold[node_id]
            self._warm[node_id] = node

    # ========== ★阶段B'：L1 冷存储分治（驱逐 + 召回） ==========

    def _cold_parquet_dir(self) -> str:
        """★第81批 T4：返回冷存 Parquet 目录（flat，evol_level 作为数据列存储，不再按分区落子目录）。

        历史实现硬编码 evol_level=L1 分区，导致冷节点无论真实层级全落 L1 子目录、
        召回后全标 L1（D164 塌缩）。本批改为 flat 目录 + evol_level 数据列，
        召回/compaction/count 全部读本目录，层级由行内 evol_level 保真。
        """
        return self._cold_dir

    def _write_cold_node_to_disk(self, node: PulseNode) -> bool:
        """★阶段D：把单个节点序列化并增量写入冷存 Parquet（不改变内存池状态）。

        供 `_evict_cold_node`（驱逐：写盘后再从 _cold 移除）与
        `load_batch_lazy`（启动按需加载：冷节点直接写盘，不进内存）共用。
        返回是否写盘成功。
        """
        if not self._cold_storage_enabled:
            return False
        try:
            _row = self._cold_node_to_row(node)
            # ★P0修复：显式指定列表列的元素类型为string，避免空列表被推断为null类型
            # 导致不同文件schema不一致，读取时报"Unsupported cast from string to null"
            # ★第81批 T4：批量写（攒批 flush，源头减碎文件）。
            #   单节点不再立即 write_to_dataset（否则每个驱逐=1 碎文件，
            #   5483 碎文件导致全量召回 O(N²) 退化）。改为进入 _cold_write_buffer，
            #   达到 COLD_WRITE_BATCH_SIZE 或超时/强制 flush 时一次 write_to_dataset 写一批。
            #   compaction 进行中(_cold_compacting=True)的写请求只进 buffer，不落碎文件
            #   （消除「边合并边碎写」）。
            if getattr(self, "_cold_compacting", False):
                with self._cold_buf_lock():
                    self._cold_write_buffer.append(node)
            else:
                _buf = None
                with self._cold_buf_lock():
                    self._cold_write_buffer.append(node)
                    _size = self._m81_cold_cfg("COLD_WRITE_BATCH_SIZE", 200)
                    _now = time.time()
                    _interval = self._m81_cold_cfg("COLD_WRITE_FLUSH_INTERVAL", 30.0)
                    _last = getattr(self, "_cold_last_flush_time", 0.0)
                    if len(self._cold_write_buffer) >= _size or (_now - _last) >= _interval:
                        _buf = self._cold_write_buffer
                        self._cold_write_buffer = []
                if _buf is not None:
                    self._flush_cold_buffer_nodes(_buf)
            # 原 compaction 检查（每3次写盘/60s节流）
            try:
                self._cold_write_count = getattr(self, "_cold_write_count", 0) + 1
                _now_chk = time.time()
                _last_chk = getattr(self, "_cold_last_check_ts", 0.0)
                if self._cold_write_count >= 3 and (_now_chk - _last_chk) >= 60.0:
                    self._cold_write_count = 0
                    self._cold_last_check_ts = _now_chk
                    # ★PHASE17-C3：原硬编码 20 与启动检查的 2 相差 10 倍，
                    #   同一份数据在不同入口得到相反结论。统一为常量。
                    _compact_result = self.maybe_compact_cold_storage(
                        max_files=COLD_COMPACT_MIN_FILES)
                    if _compact_result.get("triggered"):
                        _module_logger.info(f"冷存compaction已触发: {_compact_result}")
                    else:
                        # ★9-问题3修复（2026-09-05）：原「未触发」打 DEBUG，
                        #   生产环境（INFO 级）看不到「检查发生了但文件数没到阈值」，
                        #   星轨 7 小时日志因此无法判断 compaction 是「坏了」还是
                        #   「没到触发条件」。改为 INFO，让检查活动可观察。
                        #   60 秒节流已由外层保证，此处不会刷屏。
                        _module_logger.info(
                            f"冷存compaction检查完成(未触发): 文件数 "
                            f"{_compact_result.get('file_count')}/"
                            f"{_compact_result.get('max_files')} 未达阈值，"
                            f"冷存写入量少属正常")
            except Exception as _e:
                _module_logger.warning(f"冷存compaction检查失败（不影响写入）: {_e}")
            return True
        except Exception as _e:
            _module_logger.warning(f"冷节点写盘失败 {getattr(node, 'node_id', '?')}: {_e}")
            return False

    def _promote_to_hot(self, node: PulseNode) -> None:
        """★T1: 温池→热池升级（访问频率超阈值时自动触发）。"""
        node_id = node.node_id
        if node_id in self._warm:
            del self._warm[node_id]
        if node_id in self._warm_lru:
            del self._warm_lru[node_id]
        self._hot[node_id] = node

    def _demote_to_warm(self, node: PulseNode) -> None:
        """★T1: 热池→温池降级（长期低频访问时自动触发）。"""
        node_id = node.node_id
        if node_id in self._hot:
            del self._hot[node_id]
        self._warm[node_id] = node
        self._warm_lru[node_id] = node
        # 热池降级后重置访问计数，避免立即再次降级
        self._access_count[node_id] = self._demotion_threshold + 1

    def _enforce_warm_lru(self) -> None:
        """★T1: 温缓存LRU淘汰——超容量时淘汰最久未访问的节点。"""
        if not self._hot_cold_enabled:
            return
        while len(self._warm_lru) > self._warm_cache_size:
            # 淘汰最久未访问（OrderedDict 第一个）
            evicted_id, evicted_node = self._warm_lru.popitem(last=False)
            # 从温池也移除
            self._warm.pop(evicted_id, None)
            # 降级到冷池
            self._cold[evicted_id] = evicted_node
            # 清理访问计数
            self._access_count.pop(evicted_id, None)

    def _shrink_cache(self) -> None:
        """★T1: 内存保护——内存使用率超阈值时缩小温缓存。"""
        if not self._hot_cold_enabled:
            return
        try:
            import psutil
            mem = psutil.virtual_memory()
            if mem.percent / 100.0 >= self._memory_warning_threshold:
                # 缩小温缓存到当前一半
                _new_size = max(1000, len(self._warm_lru) // 2)
                while len(self._warm_lru) > _new_size:
                    evicted_id, evicted_node = self._warm_lru.popitem(last=False)
                    self._warm.pop(evicted_id, None)
                    self._cold[evicted_id] = evicted_node
                    self._access_count.pop(evicted_id, None)
                self._cache_stats["cache_shrinks"] += 1
                _module_logger.info(
                    "[T1内存保护] 温缓存已缩小到 %d (内存使用率 %.1f%%)",
                    len(self._warm_lru), mem.percent)
        except ImportError as e:
            silent_exc(e, where="nucleus.mnemosyne.PulseNodePool::_shrink_cache L2398", level="debug")
        except Exception as e:
            _module_logger.debug("[T1内存保护] 异常已忽略: %s: %s", type(e).__name__, e)

    def get_cache_stats(self) -> dict:
        """★T1: 返回缓存命中率统计。"""
        total = self._cache_stats["warm_hits"] + self._cache_stats["warm_misses"]
        hit_rate = (self._cache_stats["warm_hits"] / total) if total > 0 else 0.0
        return {
            **self._cache_stats,
            "warm_hit_rate": round(hit_rate, 4),
            "warm_lru_size": len(self._warm_lru),
            "hot_size": len(self._hot),
            "warm_size": len(self._warm),
            "cold_size": len(self._cold),
        }

    # ========== ★169批 C11（T-冷池驱逐无运行留痕-1）：运行留痕 + 计数 ==========
    def _m169_cold_trace(self, action: str, node_id: str, ok: bool,
                         detail: str = "") -> None:
        """冷池驱逐/召回的**运行留痕 + 计数**（★只补留痕，不接线任何策略）。

        任务书动因：cold.index.json 5530 条 4 天 0 驱逐 0 召回（12 次启动恒
        「0 按需召回」）——**无运行留痕**导致无法判别是「真没发生」还是
        「发生了但看不见」。本方法给出可查的运行侧证据。

        计数落在 ``_cold_stats``（与 recall_hits/recall_misses 同源，
        由 get_cold_stats 统一对外暴露），不新增持久化、不改驱逐策略。
        ★本方法自身异常一律留痕不抛（观测代码不得影响主链路）。
        """
        try:
            _st = getattr(self, "_cold_stats", None)
            if _st is None:
                _st = {"recall_hits": 0, "recall_misses": 0}
                self._cold_stats = _st
            _key = "evict_count" if action == "evict" else "recall_count"
            if ok:
                _st[_key] = _st.get(_key, 0) + 1
            _module_logger.info(
                "[169批 C11] 冷池%s %s ok=%s detail=%s",
                action, node_id, ok, detail or "-")
        except Exception as _e:
            silent_exc(_e, where="nucleus.mnemosyne.PulseNodePool::_m169_cold_trace", level="debug")

    # ===== ★343刀6（洞鉴第二季）：冷化链**持久化闭环** =====
    #   病根（341/洞鉴实证）：`[338冷化]` 驱逐 140 次，但 `cold.index.json`
    #   mtime 停在 09-28 —— **驱逐即丢**：`_evict_cold_node` 只写 parquet +
    #   `_cold_evicted` 集合，从不碰侧车索引；索引只在 `_rebuild_cold_index`
    #   （全量读 parquet）时才重写，而那条路在活体上几乎不跑。
    #   ⇒ 懒加载视图"看不到刚驱逐的行"，pyarrow 直读方案也失去前提。
    #   本刀只做"记账 + 持久化"，**不改驱逐策略/不改容量阈值**。
    def _m343_cold_index_path(self) -> str:
        """侧车索引路径（与 `_rebuild_cold_index` 同一口径，避免两处拼法分叉）。"""
        return self._cold_dir.rstrip(os.sep) + ".index.json"

    def _m343_evict_log_path(self) -> str:
        """驱逐台账（append-only JSONL）：即使进程在两次持久化之间死掉也不丢账。"""
        return self._cold_dir.rstrip(os.sep) + ".evict.jsonl"

    def _m343_record_eviction(self, node: PulseNode, path: str) -> None:
        """驱逐记账：写台账 → 更新内存索引 → 节流持久化 `cold.index.json`。

        `path` 取值 `cold_pool`（`_evict_cold_node`）/ `warm_overflow`（`_enforce_capacity`）。
        条目状态：
          · `pending_flush` —— 已进写缓冲但尚未落成 parquet 行，此时
            (file, rg, offset) **不可知**（这就是旧实现停更的结构性原因）；
          · `flushed`       —— `_flush_cold_buffer_nodes` 成功后由
            `_m343_mark_flushed` 批量置位。
        ★异常一律留痕不抛（观测/记账代码不得影响驱逐主链路）。
        """
        _nid = str(getattr(node, "node_id", "") or "")
        if not _nid:
            return
        # ★493.208C：墓碑 id 不重新登记（否则索引回涨、保存又召回）
        try:
            if _nid in self._m208_load_tombstone():
                return
        except Exception as _e208e:
            silent_exc(_e208e, where="PulseNodePool._m343_record_eviction[tomb]", level="debug")
        _now = time.time()
        _rec = {"ts": _now, "node_id": _nid,
                "file": str(getattr(node, "file_path", "") or ""),
                "level": str(getattr(node, "evol_level", "L1") or "L1"),
                "path": path, "state": "pending_flush",
                "reload": "available_after_flush",
                "proc_gen": _m343_pg()}
        # ① 台账（append-only，O(1)，mtime 必动）
        _led_ok = False
        if self._m81_cold_cfg("COLD_EVICT_LOG_ENABLED", True):
            try:
                _lp = self._m343_evict_log_path()
                os.makedirs(os.path.dirname(_lp), exist_ok=True)
                with open(_lp, "a", encoding="utf-8") as _lf:
                    _lf.write(json.dumps(_rec, ensure_ascii=False) + "\n")
                _led_ok = True
            except Exception as _e:
                silent_exc(_e, where="PulseNodePool::_m343_record_eviction ledger", level="debug")
        # ② 内存索引（键=node_id，与 _rebuild_cold_index 同结构 + 343 三字段）
        try:
            self._ensure_cold_index()
            with self._cold_buf_lock():
                if self._cold_index is None:
                    self._cold_index = {}
                self._cold_index[_nid] = {
                    "file": _rec["file"] if _rec["file"] else
                            (self._cold_dir.rstrip(os.sep) + ".parquet"),
                    "rg": None, "offset": None, "level": _rec["level"],
                    "evicted": True, "state": "pending_flush",
                    "reload": "available_after_flush",
                    "evict_ts": _now, "evict_path": path,
                }
                _n_idx = len(self._cold_index)
        except Exception as _e:
            silent_exc(_e, where="PulseNodePool::_m343_record_eviction index", level="debug")
            _n_idx = -1
        # ③ 持久化（节流：首条立即写，同窗口内合并，避免 140 次全量重写）
        _wrote, _mtime = self._m343_persist_cold_index()
        _module_logger.info(
            "[343冷化] 持久化 驱逐 node_id=%s 路径=%s 状态=pending_flush "
            "回载=%s 台账=%s 索引条目=%d 写盘=%s 索引mtime=%.3f proc_gen=%s",
            _nid[:32], path, _rec["reload"], "已写" if _led_ok else "失败",
            _n_idx, "是" if _wrote else "节流合并",
            _mtime if _mtime is not None else -1.0, _rec["proc_gen"])
        # ★349刀3：驱逐**配对计数**起点（回载命中率的分母来自这里）
        self._m349_note_reload("evict", _nid, True,
                               "cold_written" if _led_ok else "cold_ledger_failed",
                               path=path)

    # ===== ★349刀3：回载命中率数据源（shadow→live 开闸条件③）=====
    #   ★口径（唯一）：命中率分母 = **对已驱逐节点的回载请求数**。
    #     `not_evicted`（本来没进冷存）单列，**不进分母** —— 否则命中率被
    #     系统性拉低，开闸条件③永远读不到真值（铁律160）。
    _M349_RELOAD_PERSIST_GAP = 30.0
    _M349_RELOAD_LOG_EVERY = 20

    def _m349_reload_state(self) -> dict:
        """进程内计数容器（懒初始化；结构固定，字段只增不改名）。"""
        _st = getattr(self, "_m349_reload", None)
        if not isinstance(_st, dict):
            _st = {
                "schema": "mnemosyne_reload/349.v1",
                "proc_gen": _m343_pg(),
                "started_at": time.time(),
                "evictions": 0, "requests": 0, "hits": 0, "misses": 0,
                "skipped_not_evicted": 0,
                "by_reason": {}, "by_kind": {},
                # ★350刀2④：回载**失败**计数器（与命中率同结构扩展）
                "recall_fail": 0, "by_fail_reason": {},
                "fields_350": ["recall_fail", "by_fail_reason"],
            }
            self._m349_reload = _st
        return _st

    def _m349_reload_stats_path(self) -> str:
        """落盘路径：与冷索引**同目录**（`cold.index.json` 旁边）。

        为什么不放 `data/reports/`：这份数据是**池自身的**运行计数，
        与冷存文件同生共死；分开放会让"池重建"与"计数重建"不同步。
        """
        try:
            return os.path.join(os.path.dirname(self._cold_dir.rstrip(os.sep))
                                or self._cold_dir, "reload_stats.json")
        except Exception as _e:
            silent_exc(_e, where="PulseNodePool::_m349_reload_stats_path", level="debug")
            return "reload_stats.json"

    def _m349_note_reload(self, kind: str, node_id: str, ok: bool,
                          reason: str = "", path: str | None = None) -> None:
        """配对计数一次（驱逐 / 回载命中 / 回载未命中 / 跳过）。

        `kind` ∈ {evict, recall, skip}。异常一律留痕不抛 —— 观测不得影响主链路。
        """
        try:
            _st = self._m349_reload_state()
            _r = str(reason or ("ok" if ok else "unknown"))
            _k = str(kind)
            _st["by_reason"][_r] = int(_st["by_reason"].get(_r, 0)) + 1
            _st["by_kind"][_k] = int(_st["by_kind"].get(_k, 0)) + 1
            if _k == "evict":
                _st["evictions"] = int(_st["evictions"]) + 1
            elif _k == "recall":
                _st["requests"] = int(_st["requests"]) + 1
                if ok:
                    _st["hits"] = int(_st["hits"]) + 1
                else:
                    _st["misses"] = int(_st["misses"]) + 1
                    # ★350刀2④：失败另记一本账（命中率分母不动，避免两个语义共用一个计数）
                    _st["recall_fail"] = int(_st.get("recall_fail", 0) or 0) + 1
                    _bfr = _st.get("by_fail_reason")
                    if not isinstance(_bfr, dict):
                        _bfr = {}
                        _st["by_fail_reason"] = _bfr
                    _bfr[_r] = int(_bfr.get(_r, 0)) + 1
                    # 未命中**必须**按 reason 可归因（"没取到"不是一个理由）
                    _module_logger.warning(
                        "[349回载] 未命中 node_id=%s reason=%s proc_gen=%s",
                        str(node_id)[:32], _r, _st["proc_gen"])
            elif _k == "skip":
                _st["skipped_not_evicted"] = int(_st["skipped_not_evicted"]) + 1
            _n = int(_st["requests"])
            if _n and _n % int(self._M349_RELOAD_LOG_EVERY) == 0:
                _den = int(_st["hits"]) + int(_st["misses"])
                _module_logger.info(
                    "[349回载] 计数 请求=%d 命中=%d 未命中=%d 命中率=%.4f "
                    "驱逐=%d 未驱逐跳过=%d proc_gen=%s",
                    _n, int(_st["hits"]), int(_st["misses"]),
                    (int(_st["hits"]) / _den) if _den else 0.0,
                    int(_st["evictions"]), int(_st["skipped_not_evicted"]),
                    _st["proc_gen"])
            self._m349_persist_reload_stats()
        except Exception as _e:
            silent_exc(_e, where="PulseNodePool::_m349_note_reload", level="debug")

    def _m349_persist_reload_stats(self, force: bool = False) -> bool:
        """原子写 `reload_stats.json`（节流 `_M349_RELOAD_PERSIST_GAP`）。"""
        try:
            _now = time.time()
            _last = float(getattr(self, "_m349_reload_persist_ts", 0.0) or 0.0)
            if not force and _last and (_now - _last) < float(self._M349_RELOAD_PERSIST_GAP):
                return False
            _st = self._m349_reload_state()
            _den = int(_st["hits"]) + int(_st["misses"])
            _body = dict(_st)
            _body["updated_at"] = _now
            _body["hit_rate"] = (int(_st["hits"]) / _den) if _den else None
            _body["denominator"] = _den
            _body["criteria"] = ("命中率分母 = 对**已驱逐节点**的回载请求数；"
                                 "not_evicted 单列不计入分母")
            _p = self._m349_reload_stats_path()
            _dir = os.path.dirname(_p)
            if _dir:
                os.makedirs(_dir, exist_ok=True)
            _tmp = _p + ".tmp"
            with open(_tmp, "w", encoding="utf-8") as _f:
                json.dump(_body, _f, ensure_ascii=False, indent=1)
            os.replace(_tmp, _p)
            self._m349_reload_persist_ts = _now
            return True
        except Exception as _e:
            silent_exc(_e, where="PulseNodePool::_m349_persist_reload_stats", level="debug")
            return False

    def reload_hit_rate(self) -> dict:
        """★349刀3：开闸条件③的**唯一读数口**（shadow→live 用这个，不许各算各的）。

        返回 `hit_rate=None` 表示**还没有样本**（不是 0）——"没测过"与"测了是 0"
        必须分得开（铁律166）。
        """
        _st = self._m349_reload_state()
        _den = int(_st["hits"]) + int(_st["misses"])
        _hr = (int(_st["hits"]) / _den) if _den else None
        return {
            "schema": _st["schema"],
            "proc_gen": _st["proc_gen"],
            "hit_rate": _hr,
            "denominator": _den,
            "hits": int(_st["hits"]),
            "misses": int(_st["misses"]),
            # ★350刀2④：失败计数单列（与 misses 同值但**语义不同**：
            #   misses 是命中率分母的一半，recall_fail 是回滚线②的触发来源）
            "recall_fail": int(_st.get("recall_fail", 0) or 0),
            "by_fail_reason": dict(_st.get("by_fail_reason") or {}),
            "requests": int(_st["requests"]),
            "evictions": int(_st["evictions"]),
            "skipped_not_evicted": int(_st["skipped_not_evicted"]),
            "by_reason": dict(_st["by_reason"]),
            "by_kind": dict(_st["by_kind"]),
            "gate_threshold": 0.95,
            "gate_ok": bool(_hr is not None and _hr >= 0.95),
            "stats_path": self._m349_reload_stats_path(),
        }

    def _m343_mark_flushed(self, n: int) -> int:
        """把 `pending_flush` 条目批量置 `flushed`（flush 成功后调用，避免全量重建）。"""
        _done = 0
        try:
            self._ensure_cold_index()
            with self._cold_buf_lock():
                for _v in (self._cold_index or {}).values():
                    if isinstance(_v, dict) and _v.get("state") == "pending_flush":
                        _v["state"] = "flushed"
                        _v["reload"] = "available"
                        _done += 1
        except Exception as _e:
            silent_exc(_e, where="PulseNodePool::_m343_mark_flushed", level="debug")
            return 0
        if _done:
            self._m343_persist_cold_index(force=True)
            _module_logger.info(
                "[343冷化] 持久化 flush完成 置flushed=%d 索引条目=%d proc_gen=%s",
                _done, len(self._cold_index or {}), _m343_pg())
        return _done

    def _m343_persist_cold_index(self, force: bool = False):
        """原子写 `cold.index.json`（tmp + os.replace），返回 (是否写, mtime)。

        节流：`COLD_INDEX_PERSIST_MIN_INTERVAL`（默认 2s）内重复驱逐合并成一次写。
        `force=True` 绕过节流（flush 完成/重启前落盘）。
        ★写失败置 `_cold_index_stale=True` 并留痕（**不静默**）。
        """
        if not self._m81_cold_cfg("COLD_SIDECAR_INDEX_ENABLED", True):
            return False, None
        _now = time.time()
        _last = float(getattr(self, "_m343_idx_persist_ts", 0.0) or 0.0)
        _gap = float(self._m81_cold_cfg("COLD_INDEX_PERSIST_MIN_INTERVAL", 2.0))
        if not force and _last and (_now - _last) < _gap:
            return False, None
        _ip = self._m343_cold_index_path()
        try:
            with self._cold_buf_lock():
                _snap = dict(self._cold_index or {})
            os.makedirs(os.path.dirname(_ip), exist_ok=True)
            _tmp = _ip + ".tmp343"
            with open(_tmp, "w", encoding="utf-8") as _f:
                json.dump(_snap, _f)
            os.replace(_tmp, _ip)
            self._m343_idx_persist_ts = _now
            self._cold_index_stale = False
            try:
                _mt = os.path.getmtime(_ip)
            except OSError as _e2:
                # 写成功但取 mtime 失败：退回"现在"，不能因为读不到时间就说没写（判据要能区分两件事）
                silent_exc(_e2, where="PulseNodePool::_m343_persist_cold_index mtime", level="debug")
                _mt = _now
            return True, _mt
        except Exception as _e:
            silent_exc(_e, where="PulseNodePool::_m343_persist_cold_index", level="debug")
            self._cold_index_stale = True
            _module_logger.warning(
                "[343冷化] 索引持久化失败（陈旧标记已置）: %s: %s",
                type(_e).__name__, _e)
            return False, None

    def _evict_cold_node(self, node: PulseNode) -> bool:
        """把单个冷节点驱逐到磁盘冷存（增量追加 Parquet），返回是否成功。

        仅当冷存储启用时调用。驱逐后从 _cold 移除，node_id 记入 _cold_evicted，
        并在外置索引表（若注入）标记 evicted=True。

        ★493.318 刀5：本函数**不是**生产主路径。生产驱逐走 `:3253-3261`
        （warm 溢出 → L1 直接 `_write_cold_node_to_disk`，不进 `_cold` 也就不走本函数），
        见 338 刀3 注释。本函数仅在 `len(_cold) > _max_cold_cache`（8000）时兜底；
        当前 `_cold` 稳态约 4 条，实际不会被调到。493.317 前置烛微曾建议在本函数加
        落盘钩子，经核查该处本就有"先写盘成功才移除"，钩子无意义，故不采纳。
        """
        if not self._cold_storage_enabled:
            self._m169_cold_trace("evict", getattr(node, "node_id", "?"),
                                  False, "冷存储未启用")
            return False
        self._log(LogLevel.DEBUG, "[evict_cold] entered nid=%s" % node.node_id)
        _node_id = node.node_id
        # 先写盘（复用 _write_cold_node_to_disk），成功后再从冷池移除 + 登记驱逐
        if not self._write_cold_node_to_disk(node):
            self._m169_cold_trace("evict", _node_id, False, "写盘失败")
            return False
        self._cold.pop(_node_id, None)
        self._cold_evicted.add(_node_id)
        self._m169_cold_trace("evict", _node_id, True,
                              "evol_level={}".format(getattr(node, "evol_level", "?")))
        # ★338刀3：驱逐**真实动作**必须一行可 grep 的留痕（此前只有 trace 计数，
        #   报表侧看不出「谁被赶走、赶走多少、还能不能取回来」）。
        #   回载=可用 的判据 = 冷存启用且已写入磁盘（写盘失败在上面就 return 了）。
        _module_logger.info(
            "[338冷化] 驱逐 类=%s 条=1 回载=可用 存留=%d",
            str(getattr(node, "evol_level", "?") or "?"),
            len(self._cold_evicted))
        # ★343刀6：驱逐必须记账（旧实现到此为止 ⇒ 索引停更 = 驱逐即丢）
        self._m343_record_eviction(node, "cold_pool")
        # 外置索引标记 evicted（★第81批 T4：用真实 evol_level，不再恒 L1）
        if self._index_store is not None:
            self._index_store.record_change(
                "add", "level_index",
                {"evol_level": str(getattr(node, "evol_level", "L1")), "node_id": _node_id, "evicted": True}
            )
        return True

    # ==================== ★第81批 T4：冷存批量写 / 真层级 / schema 同步 / 索引 ====================
    def _m81_cold_cfg(self, name: str, default):
        """★第81批 T4：冷存相关配置惰性读取（默认兜底值）。"""
        try:
            import config as _cfg81
            return getattr(_cfg81, name, default)
        except Exception as _e171:
            silent_exc(_e171, where="nucleus/mnemosyne/PulseNodePool.py::_m81_cold_cfg.3121", level="debug")
            return default

    def _cold_buf_lock(self):
        """★第81批 T4：懒初始化并返回冷存缓冲锁（同时确保缓冲列表存在）。

        兼容绕过 __init__ 的轻量实例：既有测试（如 m63）用
        `PulseNodePool.__new__(PulseNodePool)` 只喂冷存字段，不会走 __init__，
        因而没有 _cold_buffer_lock/_cold_write_buffer。T4 新增的
        flush_cold_buffer/_rebuild_cold_index 直接取属性会抛 AttributeError，
        进而被 compact_cold_storage 的外层 except 吞掉、整体判失败。
        故统一走本方法懒初始化，保证轻量实例与真实实例行为一致。
        """
        _lock = getattr(self, "_cold_buffer_lock", None)
        if _lock is None:
            _lock = threading.RLock()
            self._cold_buffer_lock = _lock
        if getattr(self, "_cold_write_buffer", None) is None:
            self._cold_write_buffer = []
        return _lock

    def _cold_node_to_row(self, node: "PulseNode") -> dict:
        """★第81批 T4：节点 -> 冷存 parquet 行（真实 evol_level + 7 新字段）。

        根因修复：原实现硬编码 evol_level="L1"，导致冷节点无论真实层级全落 L1 分区、
        召回后全标 L1（D164 新发现塌缩）。此处用节点真实 evol_level；并补 7 个数据字段
        （source_url/evidence_chain/source_time/acquired_time/source_timestamp/
        quality_flag/quality_reason），保证「驱逐→召回」往返不丢（A6）。
        灰度开关 COLD_STORAGE_SCHEMA_M81_COMPLETE 关闭时回退旧行为
        （evol_level 恒 L1、7 字段用默认值）。
        """
        _d = node.to_dict()
        _complete = self._m81_cold_cfg("COLD_STORAGE_SCHEMA_M81_COMPLETE", True)
        _level = "L1" if not _complete else str(_d.get("evol_level", "L1"))
        _row = {
            "node_id": str(_d.get("node_id", "")),
            "value": json.dumps(_d.get("value", ""), ensure_ascii=False),
            "keywords": list(_d.get("keywords", []) or []),
            "evol_level": _level,
            "importance": str(_d.get("importance", "C")),
            "abstraction": float(_d.get("abstraction", 0.0) or 0.0),
            "created_at": float(_d.get("created_at", 0.0) or 0.0),
            "last_activated": float(_d.get("last_activated", 0.0) or 0.0),
            "activation_count": int(_d.get("activation_count", 0) or 0),
            "space_path": str(_d.get("space_path", "/")),
            "state": str(_d.get("state", "active")),
            "source_organ": str(_d.get("source_organ", "unknown")),
            "trigger_reason": str(_d.get("trigger_reason", "")),
            "frequency_signature": float(_d.get("frequency_signature", 0.0) or 0.0),
            "linked_nodes": list(_d.get("linked_nodes", []) or []),
            "semantic_relations": json.dumps(_d.get("semantic_relations", []), ensure_ascii=False),
            "hebbian_weight": float(_d.get("hebbian_weight", 0.0) or 0.0),
            "cooccurrence_count": int(_d.get("cooccurrence_count", 0) or 0),
            "version": int(_d.get("version", 1) or 1),
            "updated_at": float(_d.get("updated_at", 0.0) or 0.0),
            "checksum": str(_d.get("checksum", "")),
            "instinct": bool(_d.get("instinct", False)),
            "instinct_at": float(_d.get("instinct_at", 0.0) or 0.0),
            "instinct_active_times": int(_d.get("instinct_active_times", 0) or 0),
            "instinct_last_use": float(_d.get("instinct_last_use", 0.0) or 0.0),
            "ephemeral": bool(_d.get("ephemeral", False)),
            "view_mode": str(_d.get("view_mode", "OUTER_VIEW")),
            "trust_score": float(_d.get("trust_score", 50.0) or 0.0),
            "verification_history": json.dumps(_d.get("verification_history", []), ensure_ascii=False),
        }
        if _complete:
            _row["source_url"] = str(_d.get("source_url", ""))
            _row["evidence_chain"] = json.dumps(_d.get("evidence_chain", []), ensure_ascii=False)
            _row["source_time"] = float(_d.get("source_time", 0.0) or 0.0)
            _row["acquired_time"] = float(_d.get("acquired_time", 0.0) or 0.0)
            _row["source_timestamp"] = float(_d.get("source_timestamp", 0.0) or 0.0)
            _row["quality_flag"] = str(_d.get("quality_flag", "clean"))
            _row["quality_reason"] = str(_d.get("quality_reason", ""))
        return _row

    def _cold_row_schema(self) -> "Any":
        """★第81批 T4：冷存行 schema（与 _cold_node_to_row 同步，含 7 新字段）。"""
        import pyarrow as pa
        _complete = self._m81_cold_cfg("COLD_STORAGE_SCHEMA_M81_COMPLETE", True)
        _fields = [
            pa.field("node_id", pa.string()),
            pa.field("value", pa.string()),
            pa.field("keywords", pa.list_(pa.string())),
            pa.field("evol_level", pa.string()),
            pa.field("importance", pa.string()),
            pa.field("abstraction", pa.float64()),
            pa.field("created_at", pa.float64()),
            pa.field("last_activated", pa.float64()),
            pa.field("activation_count", pa.int64()),
            pa.field("space_path", pa.string()),
            pa.field("state", pa.string()),
            pa.field("source_organ", pa.string()),
            pa.field("trigger_reason", pa.string()),
            pa.field("frequency_signature", pa.float64()),
            pa.field("linked_nodes", pa.list_(pa.string())),
            pa.field("semantic_relations", pa.string()),
            pa.field("hebbian_weight", pa.float64()),
            pa.field("cooccurrence_count", pa.int64()),
            pa.field("version", pa.int64()),
            pa.field("updated_at", pa.float64()),
            pa.field("checksum", pa.string()),
            pa.field("instinct", pa.bool_()),
            pa.field("instinct_at", pa.float64()),
            pa.field("instinct_active_times", pa.int64()),
            pa.field("instinct_last_use", pa.float64()),
            pa.field("ephemeral", pa.bool_()),
            pa.field("view_mode", pa.string()),
            pa.field("trust_score", pa.float64()),
            pa.field("verification_history", pa.string()),
        ]
        if _complete:
            _fields += [
                pa.field("source_url", pa.string()),
                pa.field("evidence_chain", pa.string()),
                pa.field("source_time", pa.float64()),
                pa.field("acquired_time", pa.float64()),
                pa.field("source_timestamp", pa.float64()),
                pa.field("quality_flag", pa.string()),
                pa.field("quality_reason", pa.string()),
            ]
        return pa.schema(_fields)

    def _flush_cold_buffer_nodes(self, nodes: list) -> int:
        """★第81批 T4：把一批节点一次 write_to_dataset 写出（flat 目录），返回写出数。

        与 _write_cold_node_to_disk 共用 _cold_node_to_row/_cold_row_schema，保证 schema 一致。
        写后重建侧车索引（便于单点召回命中 row_group）。
        """
        if not nodes:
            return 0
        try:
            import pyarrow.parquet as pq  # 可用性探测（pa_compat 内部再导入 pa）· ★421/R1-B3 pq 在用
        except Exception as e:
            silent_exc(e, where="nucleus.mnemosyne.PulseNodePool::_flush_cold_buffer_nodes L2576", level="debug")
            return 0
        try:
            _rows = [self._cold_node_to_row(_n) for _n in nodes]
            _dir = self._cold_dir
            os.makedirs(_dir, exist_ok=True)
            _schema = self._cold_row_schema()
            # ★第109批 T-109a：分批写入（PARQUET_BATCH_SIZE 可配，默认 5000 与旧行为一致）
            _batch_size = max(1, int(PARQUET_BATCH_SIZE or 5000))
            for _bi in range(0, len(_rows), _batch_size):
                _batch = _rows[_bi:_bi + _batch_size]
                _table = table_from_rows(_batch, schema=_schema)
                pq.write_to_dataset(
                    _table,
                    root_path=_dir,
                    compression=PARQUET_COMPRESSION if PARQUET_COMPRESSION else "snappy",
                )
            self._cold_last_flush_time = time.time()
            # 重建侧车索引（单点召回命中 row_group）
            self._rebuild_cold_index()
            # ★343刀6：flush 落盘后，驱逐条目由 pending_flush → flushed（回载=可用）
            try:
                self._m343_mark_flushed(len(_rows))
            except Exception as _m343f_e:
                silent_exc(_m343f_e,
                           where="PulseNodePool::_flush_cold_buffer_nodes 343置flushed", level="debug")
            return len(_rows)
        except Exception as _e:
            _module_logger.warning(f"[第81批 T4] 冷存批量 flush 失败: {_e}")
            return 0

    def flush_cold_buffer(self) -> int:
        """★第81批 T4：强制把缓冲节点落盘（保存/退出/compaction 前调用）。返回写出数。"""
        _buf = None
        with self._cold_buf_lock():
            if self._cold_write_buffer:
                _buf = self._cold_write_buffer
                self._cold_write_buffer = []
        if _buf is None:
            return 0
        return self._flush_cold_buffer_nodes(_buf)

    def _cold_data_files(self) -> list:
        """★第81批 T4：返回冷存目录全部 .parquet 文件绝对路径（**递归**）。

        ★必须递归：历史（hive 分区）数据落在 evol_level=LX/ 子目录，分区列只存在于目录名；
        新写入为 flat 目录（evol_level 作数据列）。用 os.listdir（非递归）会**漏掉全部历史
        分区文件**——实测 count_cold_parquet_files 返回 0、批量召回返回 0 节点，正是此坑
        （A6 复现：2000/1000 历史碎文件全部不可见）。故改为 os.walk 递归，两种布局一网打尽。
        """
        _dir = self._cold_parquet_dir()
        if not os.path.isdir(_dir):
            return []
        _out = []
        for _root, _dirs, _files in os.walk(_dir):
            for _fname in sorted(_files):
                if _fname.endswith(".parquet"):
                    _out.append(os.path.join(_root, _fname))
        return _out

    def _read_cold_all_rows(self) -> list:
        """★第81批 T4：读全部冷存 parquet 文件，返回 [(row_dict, file_path, rg_index, row_offset), ...]。

        ★层级保真（D164 根因）：历史 hive 分区文件的 evol_level **只存在于目录名**
        （evol_level=LX/），文件内没有该列。此处按「文件所在目录名」补回，
        避免召回时 evol_level 缺失而塌缩为 L1。新 flat 文件内自带 evol_level 数据列，不会被覆盖。
        """
        import pyarrow.parquet as pq
        _rows = []
        for _fpath in self._cold_data_files():
            # ★493.241 R2：索引 file 一律正斜杠（P7 不变量；ntpath 兼容 "/"）
            _fpath = str(_fpath).replace(os.sep, "/")
            # 从父目录名解析历史分区层级（如 "evol_level=L2" -> "L2"）
            _dir_level = None
            _pbase = os.path.basename(os.path.dirname(_fpath).rstrip(os.sep))
            if "=" in _pbase and _pbase.split("=", 1)[0] == "evol_level":
                _dir_level = _pbase.split("=", 1)[1]
            try:
                _pf = pq.ParquetFile(_fpath)
                for _rg in range(_pf.num_row_groups):
                    _pl = _pf.read_row_group(_rg).to_pylist()
                    for _i, _row in enumerate(_pl):
                        if _dir_level is not None and "evol_level" not in _row:
                            _row["evol_level"] = _dir_level
                        _rows.append((_row, _fpath, _rg, _i))
            except Exception as _e:
                _module_logger.debug(f"[第81批 T4] 冷存索引读文件失败 {_fpath}: {_e}")
        return _rows

    def _rebuild_cold_index(self, allow_ids=None) -> None:
        """★第81批 T4：重建侧车索引 node_id->(file,rg,offset,level) 并持久化 JSON。
        ★第162批刀3 S1/S2：重建失败升 WARNING 并写明维持条目数；写盘失败/重建失败置
        _cold_index_stale=True（外置陈旧标记），写盘成功复位。
        """
        if not self._m81_cold_cfg("COLD_SIDECAR_INDEX_ENABLED", True):
            return
        try:
            _rows = self._read_cold_all_rows()
            # ★343刀6：重建**不得抹掉驱逐标记**。旧实现整表覆盖 ⇒ 驱逐记账刚写进去
            #   就被 flush 尾部的 rebuild 冲掉（"有索引但看不出是驱逐来的"）。
            # ★493.210D 验收补强：先确保索引已加载——否则 _prev 为空会退回全量、
            #   把 parquet 孤儿行全部回灌（启动清理 0 候选时就是这条路径）
            self._ensure_cold_index()
            _prev = dict(getattr(self, "_cold_index", {}) or {})
            _idx = {}
            self._m240r3_last_healed = 0
            _tomb = self._m208_load_tombstone()          # ★493.208C
            # ★493.209A：白名单——只重建旧索引已有的 id；孤儿行永不回灌
            #   （_prev 为空时退回全量重建：冷启动/索引缺失保命）
            _prev_ids_209 = set(_prev) if _prev else set()
            if allow_ids is not None:
                _prev_ids_209 = set(allow_ids)
            _skip_orphan_209 = 0
            _skip_tomb_209 = 0
            _main231c = self._m231c_main_checksums()
            if _main231c is None:
                self._cold_index_stale = True
                _module_logger.error("[493.231C r3.3 I15] rebuild 放弃：主库 checksum 不可用")
                return
            _main_rows240 = self._m240_main_rows()
            self._m240r3_last_healed = 0
            self._m242_last_refreshed = 0
            self._m242_last_promoted = 0
            _sel231c, _conf231c, _st231c_rebuild = self._cold_select_rows(
                _rows, _main231c, set(_tomb), include_tombstone=False,
                main_rows=_main_rows240)
            self._m240r3_last_healed = int(_st231c_rebuild.get("healed", 0) or 0)
            self._m242_last_refreshed = int(_st231c_rebuild.get("refreshed", 0) or 0)
            self._m242_last_promoted = int(_st231c_rebuild.get("promoted_dropped", 0) or 0)
            if _conf231c:
                self._cold_index_stale = True
                _module_logger.error(
                    f"[493.231C r3.3 I15] rebuild 拒绝替换：conflicts={len(_conf231c)} "
                    f"sample={_conf231c[:3]}")
                return
            for _nid in sorted(_sel231c):
                _row, _fpath, _rg, _i = _sel231c[_nid]
                _nid = str(_nid)
                if _nid in _tomb:
                    _skip_tomb_209 += 1
                    continue
                if _prev_ids_209 and _nid not in _prev_ids_209:
                    _skip_orphan_209 += 1
                    continue
                _idx[_nid] = {"file": _fpath, "rg": _rg, "offset": _i,
                              "level": _row.get("evol_level", "L1")}
                _p = _prev.get(_nid)
                # ★493.241 R3：有元数据就复制（不要求 evicted 为真），但不伪造缺失键
                if isinstance(_p, dict):
                    for _k in ("evicted", "state", "reload",
                               "evict_ts", "evict_path"):
                        if _k in _p:
                            _idx[_nid][_k] = _p[_k]
            # ★493.209A：重建口径日志（状态变化才打，防刷屏）
            try:
                _mode209 = "old_only" if _prev_ids_209 else "full"
                _st209 = (_mode209, len(_idx), _skip_orphan_209, _skip_tomb_209, len(_rows))
                if _LAST_209A_STATE[0] != _st209:
                    _LAST_209A_STATE[0] = _st209
                    _module_logger.info(
                        "[493.209A] 冷索引重建: parquet=%d 白名单=%s %d"
                        "（跳过孤儿 %d，其中墓碑 %d）healed=%d refreshed=%d promoted=%d",
                        len(_rows), _mode209, len(_idx), _skip_orphan_209,
                        _skip_tomb_209, int(_st231c_rebuild.get("healed", 0) or 0),
                        int(_st231c_rebuild.get("refreshed", 0) or 0),
                        int(_st231c_rebuild.get("promoted_dropped", 0) or 0))
            except Exception as _e209a:
                silent_exc(_e209a, where="PulseNodePool._rebuild_cold_index[209A]", level="debug")
            with self._cold_buf_lock():
                self._cold_index = _idx
                self._cold_index_loaded = True
            _ip = self._cold_dir.rstrip(os.sep) + ".index.json"
            _tmp_ip = _ip + ".tmp"
            try:
                with open(_tmp_ip, "w", encoding="utf-8") as _f:
                    json.dump(_idx, _f)
                    _f.flush()
                    os.fsync(_f.fileno())
                os.replace(_tmp_ip, _ip)
                # S2：写盘成功 → 索引新鲜，复位陈旧标记
                self._cold_index_stale = False
            except Exception as e:
                silent_exc(e, where="nucleus.mnemosyne.PulseNodePool::_rebuild_cold_index L2676", level="debug")
                # S2：写失败 → 外置陈旧标记，供 S3 新鲜度告警与可观测面板读取
                self._cold_index_stale = True
                try:
                    if os.path.exists(_tmp_ip):
                        os.remove(_tmp_ip)
                except Exception as _e_tmp:
                    silent_exc(_e_tmp, where="nucleus.mnemosyne.PulseNodePool::_rebuild_cold_index.tmp_cleanup", level="debug")
        except Exception as _e:
            # S1：重建失败（读冷存/构建索引异常）→ 升级 WARNING 并写明维持条目数
            _kept = len(getattr(self, "_cold_index", {}) or {})
            _module_logger.warning(
                f"[第162批刀3] 冷索引未重建，条目数维持 {_kept}: "
                f"{type(_e).__name__}: {_e}")
            self._cold_index_stale = True

    def _ensure_cold_index(self) -> None:
        """★第81批 T4：懒加载侧车索引（进程重启后从 JSON 恢复，避免每次全扫）。
        ★第162批刀3 S3：恢复后比对索引与冷存最新 parquet 的 mtime，落后即告警并置陈旧标记。
        """
        # ★第81批 T4：轻量实例（绕过 __init__）缺这些属性，用 getattr 兜底
        if getattr(self, "_cold_index_loaded", False):
            return
        if getattr(self, "_cold_index", None) is None:
            self._cold_index = {}
        if self._m81_cold_cfg("COLD_SIDECAR_INDEX_ENABLED", True):
            _ip = self._cold_dir.rstrip(os.sep) + ".index.json"
            _loaded_ok = False
            try:
                if os.path.isfile(_ip):
                    with open(_ip, "r", encoding="utf-8") as _f:
                        _loaded = json.load(_f)
                    if isinstance(_loaded, dict):
                        with self._cold_buf_lock():
                            self._cold_index = _loaded
                        _loaded_ok = True
            except Exception as e:
                silent_exc(e, where="nucleus.mnemosyne.PulseNodePool::_ensure_cold_index L2692", level="debug")
            if _loaded_ok:
                # S3：仅 getmtime 比较，不读 parquet 内容、不引入周期全扫
                self._cold_index_stale = self._m162_cold_index_freshness_check(_ip)
        self._cold_index_loaded = True

    def _m162_cold_index_freshness_check(self, index_path: str) -> bool:
        """★第162批刀3 S3：比对侧车索引与冷存最新 parquet 的 mtime，落后超阈值则告警并返回 True（陈旧）。

        仅做 getmtime 比较，不读 parquet 内容、不引入周期全扫（S3 只 getmtime 比较）。
        """
        try:
            import config as _cfg
            _warn_days = float(getattr(_cfg, "COLD_INDEX_STALE_WARN_DAYS", 3))
        except Exception as _e:
            silent_exc(_e, where="nucleus.mnemosyne.PulseNodePool::_m162_cold_index_freshness_check L2699", level="debug")
            _warn_days = 3.0
        try:
            if not os.path.isfile(index_path):
                return False
            _idx_mtime = os.path.getmtime(index_path)
            _latest = 0.0
            _dir = self._cold_parquet_dir()
            if os.path.isdir(_dir):
                for _root, _dirs, _files in os.walk(_dir):
                    for _fn in _files:
                        if _fn.endswith(".parquet"):
                            try:
                                _m = os.path.getmtime(os.path.join(_root, _fn))
                            except OSError as _oe:
                                silent_exc(_oe, where="nucleus.mnemosyne.PulseNodePool::_m162_cold_index_freshness_check L2699", level="debug")
                                continue
                            if _m > _latest:
                                _latest = _m
            if _latest <= 0.0:
                return False  # 无冷存数据可比对
            _lag_days = (_latest - _idx_mtime) / 86400.0
            if _lag_days > _warn_days:
                _module_logger.warning(
                    f"[第162批刀3] 侧车索引落后 {_lag_days:.1f} 天（阈值 {_warn_days:.0f} 天），"
                    f"建议触发重建: {index_path}")
                return True
            if _lag_days > 0:
                _module_logger.info(
                    f"[第162批刀3] 侧车索引落后 {_lag_days:.1f} 天（未超阈值 {_warn_days:.0f} 天）")
            return False
        except Exception as _e:
            silent_exc(_e, where="nucleus.mnemosyne.PulseNodePool::_m162_cold_index_freshness_check L2699", level="debug")
            return False

    def _cold_row_to_node(self, row: dict) -> "PulseNode | None":
        """★第81批 T4：冷存行 -> PulseNode（真实 evol_level + 7 新字段）。"""
        _complete = self._m81_cold_cfg("COLD_STORAGE_SCHEMA_M81_COMPLETE", True)
        try:
            _d = {
                "node_id": row.get("node_id", ""),
                "value": json.loads(row.get("value", '""')) if row.get("value") not in (None, "") else "",
                "keywords": list(row.get("keywords", []) or []),
                "evol_level": row.get("evol_level", "L1"),
                "importance": row.get("importance", "C"),
                "abstraction": float(row.get("abstraction", 0.0) or 0.0),
                "created_at": float(row.get("created_at", 0.0) or 0.0),
                "last_activated": float(row.get("last_activated", 0.0) or 0.0),
                "activation_count": int(row.get("activation_count", 0) or 0),
                "space_path": row.get("space_path", "/"),
                "state": row.get("state", "active"),
                "source_organ": row.get("source_organ", "unknown"),
                "trigger_reason": row.get("trigger_reason", ""),
                "frequency_signature": float(row.get("frequency_signature", 0.0) or 0.0),
                "linked_nodes": list(row.get("linked_nodes", []) or []),
                "semantic_relations": json.loads(row.get("semantic_relations", "[]")) if row.get("semantic_relations") else [],
                "hebbian_weight": float(row.get("hebbian_weight", 0.0) or 0.0),
                "cooccurrence_count": int(row.get("cooccurrence_count", 0) or 0),
                "version": int(row.get("version", 1) or 1),
                "updated_at": float(row.get("updated_at", 0.0) or 0.0),
                "checksum": row.get("checksum", ""),
                "instinct": bool(row.get("instinct", False)),
                "instinct_at": float(row.get("instinct_at", 0.0) or 0.0),
                "instinct_active_times": int(row.get("instinct_active_times", 0) or 0),
                "instinct_last_use": float(row.get("instinct_last_use", 0.0) or 0.0),
                "ephemeral": bool(row.get("ephemeral", False)),
                "view_mode": row.get("view_mode", "OUTER_VIEW"),
                "trust_score": float(row.get("trust_score", 50.0) or 0.0),
                "verification_history": json.loads(row.get("verification_history", "[]")) if row.get("verification_history") else [],
            }
            if _complete:
                _d["source_url"] = str(row.get("source_url", ""))
                _d["evidence_chain"] = json.loads(row.get("evidence_chain", "[]")) if row.get("evidence_chain") else []
                _d["source_time"] = float(row.get("source_time", 0.0) or 0.0)
                _d["acquired_time"] = float(row.get("acquired_time", 0.0) or 0.0)
                _d["source_timestamp"] = float(row.get("source_timestamp", 0.0) or 0.0)
                _d["quality_flag"] = str(row.get("quality_flag", "clean"))
                _d["quality_reason"] = str(row.get("quality_reason", ""))
            return PulseNode.from_dict(_d)
        except Exception as _e:
            _module_logger.debug(f"[第81批 T4] 冷存行转节点失败: {_e}")
            return None

    def recall_cold_nodes_batch(self, node_ids=None, consume: bool = False) -> list:
        """★第81批 T4：批量召回（性能关键）。一次读全冷存构建 {node_id:row} 映射后 join 返回。

        替换 get_all_including_evicted 的逐节点全目录扫（O(N×全扫)→一次整读）。
        node_ids=None 时返回全部冷节点；consume=True 时同步清除驱逐登记 + 命中统计。
        """
        if not self._cold_storage_enabled:
            return []
        self.flush_cold_buffer()
        try:
            import pyarrow.parquet as pq  # noqa: F401
        except Exception as _e171:
            silent_exc(_e171, where="nucleus/mnemosyne/PulseNodePool.py::recall_cold_nodes_batch.3516", level="debug")
            return []
        _rows = self._read_cold_all_rows()
        _by_id = {}
        for _row, _fp, _rg, _i in _rows:
            _nid = str(_row.get("node_id", ""))
            if _nid and _nid not in _by_id:
                _by_id[_nid] = _row
        _result = []
        _targets = node_ids if node_ids is not None else list(_by_id.keys())
        # ★349刀3：`node_ids=None`（全库读）不是"回载请求"，不进配对计数
        _req_n = (len(node_ids) if node_ids is not None else None)
        _miss = 0
        for _nid in _targets:
            _row = _by_id.get(_nid)
            if _row is None:
                _miss += 1
                if consume:
                    self._cold_stats["recall_misses"] += 1
                continue
            _node = self._cold_row_to_node(_row)
            if _node is None:
                continue
            _result.append(_node)
            if consume:
                self._cold_evicted.discard(_nid)
                self._cold_stats["recall_hits"] += 1
                # ★349刀3：批量路径也进配对计数（只记 consume 且请求量 ≤200，
                #   `node_ids=None` 的全库读不算"回载请求"，否则命中率恒 100%）
                if _req_n is not None and _req_n <= 200:
                    self._m349_note_reload("recall", _nid, True, "batch_hit")
        # ★338刀3：召回留痕。命中率的分母是**本次请求的条数**（不是全库），
        #   这样才能回答「我要的这 100 条，取回了几条」。
        _req = len(_targets)
        _hit = len(_result)
        if _req:
            _module_logger.info(
                "[338冷化] 召回 类=batch 请求=%d 命中=%d 命中率=%.4f 回载=可用",
                _req, _hit, (_hit / _req))
        # ★493.189A-2：miss 不能只计数不告警（保存路径 consume=False 过去连计数都没有）
        if _miss:
            _module_logger.warning(
                "[493.189A] 召回 miss=%d/%d 类=batch consume=%s",
                _miss, _req, consume)
        return _result

    def _recall_cold_node(self, node_id: str, consume: bool = True) -> PulseNode | None:
        """★第81批 T4：单点召回走侧车索引（node_id→(file,rg,offset)），read_row_group 直读；
        索引缺失/失效/损坏时自动回退批量读并重建索引（降级不报错）。

        D164 根因修复：原实现 `pq.read_table(_dir, filters=[("node_id","=",id)])` 每次都打开
        整个冷存目录做全扫过滤（O(N²)），且硬编码 evol_level="L1" 导致召回后层级塌缩。
        """
        if not self._cold_storage_enabled:
            return None
        if node_id not in self._cold_evicted:
            # ★349刀3：**这条不进命中率分母** —— 它压根没进过冷存。
            #   旧口径把它算 miss，等于用"没请假的人"拉低出勤率。
            self._m349_note_reload("skip", node_id, False, "not_evicted")
            return None
        try:
            import pyarrow.parquet as pq
        except Exception as e:
            silent_exc(e, where="nucleus.mnemosyne.PulseNodePool::_recall_cold_node L2798", level="debug")
            return None
        # ★第81批 T4：确保缓冲落盘 + 索引可用，再走单点索引召回（毫秒-百毫秒级）
        self.flush_cold_buffer()
        self._ensure_cold_index()
        _idx = self._cold_index.get(node_id)
        if _idx is not None and self._m81_cold_cfg("COLD_SIDECAR_INDEX_ENABLED", True):
            try:
                _pf = pq.ParquetFile(_idx["file"])
                _tbl = _pf.read_row_group(int(_idx["rg"]))
                _pl = _tbl.to_pylist()
                _i = int(_idx["offset"])
                if 0 <= _i < len(_pl):
                    _node = self._cold_row_to_node(_pl[_i])
                    if _node is not None:
                        if consume:
                            self._cold_evicted.discard(node_id)
                            self._cold_stats["recall_hits"] += 1
                            self._m169_cold_trace("recall", node_id, True,
                                                  "侧车索引命中")
                            self._m349_note_reload("recall", node_id, True,
                                                   "index_hit")
                            if self._index_store is not None:
                                self._index_store.record_change(
                                    "remove", "level_index",
                                    {"evol_level": _node.evol_level, "node_id": node_id, "evicted": True})
                        return _node
            except Exception as _e:
                # 索引失效/文件损坏/行偏移漂移：回退批量读并重建索引（降级不报错）
                _module_logger.warning(
                    f"[第81批 T4] 冷存索引召回失败，回退批量读并重建索引: "
                    f"{type(_e).__name__}: {_e}")
                self._rebuild_cold_index()
        # 回退：批量读单点（一次整读，取代逐节点全扫）
        _nodes = self.recall_cold_nodes_batch([node_id], consume=consume)
        if _nodes:
            return _nodes[0]
        if consume:
            self._cold_stats["recall_misses"] += 1
            self._m169_cold_trace("recall", node_id, False, "批量回退未命中")
            self._m349_note_reload("recall", node_id, False, "not_in_cold")
        return None

    def _m70_materialize_lazy_node(self, node) -> bool:
        """★第81批 T2：节点池 serve 边界的懒加载回填（与 PulseSnapshot 同源逻辑）。

        _m70_keep（内存）优先；否则从真冷存批量召回取回。
        开关关闭时节点无 _m70_blanked 属性 → 调用方 no-op，零回归。
        """
        if node is None or not getattr(node, "_m70_blanked", False):
            return True
        _nid = getattr(node, "node_id", "")
        _keep = getattr(node, "_m70_keep", None)
        if isinstance(_keep, dict) and ("value" in _keep or "linked_nodes" in _keep):
            if "value" in _keep:
                try:
                    node.value = _keep["value"]
                except Exception as e:
                    silent_exc(e, where="nucleus.mnemosyne.PulseNodePool::_m70_materialize_lazy_node L2849", level="debug")
                if hasattr(node, "_update_checksum"):
                    node._update_checksum()
                else:
                    _module_logger.debug(
                        f"[493.265] 节点缺少 _update_checksum，checksum 未刷新: "
                        f"{getattr(node, 'node_id', '?')} ({type(node).__name__})")
            if "linked_nodes" in _keep:
                try:
                    node.linked_nodes = _keep["linked_nodes"]
                except Exception as e:
                    silent_exc(e, where="nucleus.mnemosyne.PulseNodePool::_m70_materialize_lazy_node L2854", level="debug")
            node._m70_blanked = False
            try:
                self._cold_evicted.discard(_nid)
            except Exception as e:
                silent_exc(e, where="nucleus.mnemosyne.PulseNodePool::_m70_materialize_lazy_node L2859", level="debug")
            return True
        # 内存无 keep → 走真冷存召回
        if _nid and getattr(self, "_cold_storage_enabled", False):
            try:
                _recalled = self.recall_cold_nodes_batch([_nid])
            except Exception as e:
                silent_exc(e, where="nucleus.mnemosyne.PulseNodePool::_m70_materialize_lazy_node L2866", level="debug")
                _recalled = []
            if _recalled:
                _rn = _recalled[0]
                # ★第81批补 T1：二次加锁写回（冷召回 IO 已在锁外完成）
                with self._lock:
                    try:
                        node.value = getattr(_rn, "value", node.value)
                    except Exception as e:
                        silent_exc(e, where="nucleus.mnemosyne.PulseNodePool::_m70_materialize_lazy_node L2874", level="debug")
                    if hasattr(node, "_update_checksum"):
                        node._update_checksum()
                    else:
                        _module_logger.debug(
                            f"[493.265] 节点缺少 _update_checksum，checksum 未刷新: "
                            f"{getattr(node, 'node_id', '?')} ({type(node).__name__})")
                    try:
                        node.linked_nodes = getattr(_rn, "linked_nodes", node.linked_nodes)
                    except Exception as e:
                        silent_exc(e, where="nucleus.mnemosyne.PulseNodePool::_m70_materialize_lazy_node L2878", level="debug")
                    node._m70_blanked = False
                    try:
                        self._cold_evicted.discard(_nid)
                    except Exception as e:
                        silent_exc(e, where="nucleus.mnemosyne.PulseNodePool::_m70_materialize_lazy_node L2883", level="debug")
                return True
        _module_logger.error(
            f"[第81批 T2] 节点池懒加载节点 {_nid} 无法回填（无 _m70_keep 且冷存无副本），保留空白")
        return False

    def evict_cold_node(self, node_id: str) -> bool:
        """★阶段B'公开接口：驱逐指定冷节点到磁盘（需在 _cold 池中）。"""
        with self._lock:
            _node = self._cold.get(node_id)
            if _node is None:
                return False
            return self._evict_cold_node(_node)

    def recall_cold_node(self, node_id: str) -> PulseNode | None:
        """★阶段B'公开接口：从磁盘召回被驱逐节点并提升温池。"""
        with self._lock:
            _node = self._recall_cold_node(node_id)
            if _node is not None:
                if self._m49471_write_guard(_node):
                    return None
                # 召回后提升温池（复用现有激活→提升语义）
                self._warm[_node.node_id] = _node
            return _node

    def get_cold_stats(self) -> dict[str, Any]:
        """★阶段B'公开接口：冷存储统计（内存缓存数/已驱逐数/召回命中率）。"""
        with self._lock:
            _hits = self._cold_stats["recall_hits"]
            _misses = self._cold_stats["recall_misses"]
            _total = _hits + _misses
            return {
                "enabled": self._cold_storage_enabled,
                "cold_cache_count": len(self._cold),
                "evicted_count": len(self._cold_evicted),
                "recall_hits": _hits,
                "recall_misses": _misses,
                # ★338刀3：**没有样本时不填 0**。「一次都没召回过」和「召回了但全
                #   没命中」是两个完全不同的事实，填 0 会把前者读成后者（活体 4 天
                #   0 驱逐 0 召回，正是这样被读成「命中率 0%」的）。
                "recall_hit_rate": round(_hits / _total, 4) if _total else None,
                "recall_samples": _total,
                "recall_status": "ok" if _total else "UNAVAILABLE",
                # ★169批 C11：运行留痕计数（补可查证据，不改既有键）
                "evict_count": self._cold_stats.get("evict_count", 0),
                "recall_count": self._cold_stats.get("recall_count", 0),
            }

    def cold_chain_report(self) -> dict[str, Any]:
        """★338刀3：冷化链**完整取值链 + 为什么没动作**的只读报告。

        活体现象：`cold.index.json` 5530 条、4 天 0 驱逐 0 召回。
        本批查清的根因**不是 bug，是阈值与规模不匹配**：

            降级链：hot(>max_hot=10000) → warm(>max_warm=50000) → cold/磁盘
            实际规模：约 19087 节点 < max_warm(50000)

        即 warm 池永远不溢出 ⇒ 永远不会往 cold 降 ⇒ cold 恒空 ⇒
        `_enforce_cold_cache` 的前置 `len(_cold) > _max_cold_cache` 永假。
        **机制是好的，只是从来没被触发过**。所以本报告在未触发时返回
        `verdict="UNAVAILABLE"`（机制未生效），而不是「驱逐 0 条」——
        后者会被读成「驱逐了但一条没成功」。

        Returns:
            dict: 含 enabled / 取值链三要素 / 分层规模 / 计数 / verdict / why
        """
        _stats = self.get_cold_stats()
        _hot = len(getattr(self, "_hot", {}) or {})
        _warm = len(getattr(self, "_warm", {}) or {})
        _cold = len(getattr(self, "_cold", {}) or {})
        _max_hot = int(getattr(self, "_max_hot", 0) or 0)
        _max_warm = int(getattr(self, "_max_warm", 0) or 0)
        _max_cold = int(getattr(self, "_max_cold_cache", 0) or 0)
        # 冷池内存占用（只读估算，粗粒度：对象 __dict__ 的体积量级）
        _bytes = 0
        try:
            import sys as _sys
            for _n in list(getattr(self, "_cold", {}).values()):
                _bytes += _sys.getsizeof(_n)
        except Exception as _e:
            silent_exc(_e, where="PulseNodePool::cold_chain_report 冷池体积估算", level="debug")
        _evict = int(_stats.get("evict_count", 0) or 0)
        _recall = int(_stats.get("recall_count", 0) or 0)
        # 未触发归因（铁律159：判据必须蕴含可达性——先答「该不该动作」）
        _why = ""
        _verdict = "OK"
        if not self._cold_storage_enabled:
            _verdict, _why = "UNAVAILABLE", "冷存未启用（config.FEATURE.use_cold_storage=False）"
        elif _warm <= _max_warm:
            _verdict = "UNAVAILABLE"
            _why = ("未触发：warm %d ≤ max_warm %d ⇒ 从不降级到 cold"
                    "（不是 bug，是阈值与规模不匹配）" % (_warm, _max_warm))
        elif _cold == 0:
            _verdict, _why = "UNAVAILABLE", "warm 溢出但 cold 仍空（L1 直接写盘分支已接管）"
        elif _evict == 0 and _recall == 0:
            _verdict, _why = "UNAVAILABLE", "cold 非空但从未驱逐/召回（待查）"
        return {
            "verdict": _verdict,
            "why": _why,
            "enabled": bool(self._cold_storage_enabled),
            # 取值链三要素：配置键 → 生效分支 → 活体行（活体行由调用方从日志取）
            "chain": {
                "config_key": "FEATURE.use_cold_storage",
                "wire_site": "main.py set_cold_storage(enabled=True, cold_dir=...) when enabled",
                "live_log_marker": "L1 冷存储分治已启用",
            },
            "layers": {"hot": _hot, "warm": _warm, "cold": _cold,
                       "max_hot": _max_hot, "max_warm": _max_warm,
                       "max_cold": _max_cold},
            "counts": {"evicted": int(_stats.get("evicted_count", 0) or 0),
                       "evict_count": _evict, "recall_count": _recall,
                       "recall_hits": int(_stats.get("recall_hits", 0) or 0),
                       "recall_misses": int(_stats.get("recall_misses", 0) or 0),
                       "recall_hit_rate": _stats.get("recall_hit_rate"),
                       "recall_status": _stats.get("recall_status")},
            "cold_cache_approx_mb": round(_bytes / (1024.0 * 1024.0), 3),
            "cold_pool_mem_observe": True,
        }

    def count_cold_parquet_files(self) -> int:
        """★阶段B'硬约束2：统计冷存 Parquet 小文件数（用于 compaction 触发判断）。

        ★第81批 T4：改为**递归**统计（含历史 evol_level=LX/ 子目录）。
        非递归 os.listdir 会漏掉历史分区文件 → 启动检查永远认为「无需合并」，
        5483 历史碎文件因此从未被 compaction 触发（与 _cold_data_files 同一个坑）。
        """
        _dir = self._cold_parquet_dir()
        if not os.path.isdir(_dir):
            return 0
        _n = 0
        for _root, _dirs, _files in os.walk(_dir):
            _n += sum(1 for _f in _files if _f.endswith(".parquet"))
        return _n

    # ========== ★主线第65批 T2/P1：冷存 compaction 自适应 ==========
    def _cold_compaction_adaptive_enabled(self) -> bool:
        """冷存 compaction 自适应总开关（默认开）。"""
        try:
            import config as _c
            return bool(getattr(_c, "ENABLE_COLD_COMPACTION_ADAPTIVE", True))
        except Exception as e:
            silent_exc(e, where="nucleus.mnemosyne.PulseNodePool::_cold_compaction_adaptive_enabled L2938", level="debug")
            return True

    def _get_system_load_level(self) -> str:
        """统一系统负载等级（low/medium/high/critical）；异常安全降级 low。"""
        try:
            from nucleus.runtime_metrics import get_runtime_metrics
            return get_runtime_metrics().get_system_load().get("load_level", "low")
        except Exception as e:
            silent_exc(e, where="nucleus.mnemosyne.PulseNodePool::_get_system_load_level L2946", level="debug")
            return "low"

    def _m231c_main_checksums(self):
        """★493.231C r3.3：主库 parquet 的 node_id→checksum（不得用 cold/索引代替）。"""
        try:
            import glob as _g
            import pyarrow.parquet as _pq
            _base = os.path.join(os.path.dirname(self._cold_dir), "parquet")
            _out = {}
            for _lv in ("L1", "L2", "L3"):
                for _f in _g.glob(os.path.join(_base, f"evol_level={_lv}", "*.parquet")):
                    for _r in _pq.read_table(_f, columns=["node_id", "checksum"]).to_pylist():
                        _out[str(_r["node_id"])] = str(_r.get("checksum") or "")
            return _out or None
        except Exception as _e:
            silent_exc(_e, where="PulseNodePool._m231c_main_checksums", level="debug")
            return None

    def _m240_main_rows(self):
        """★493.240 P5：主库整行快照（自愈用；失败返回 None）。"""
        try:
            import glob as _g
            import pyarrow.parquet as _pq
            _base = os.path.join(os.path.dirname(self._cold_dir), "parquet")
            _out = {}
            for _lv in ("L1", "L2", "L3"):
                for _f in _g.glob(os.path.join(_base, f"evol_level={_lv}", "*.parquet")):
                    for _r in _pq.read_table(
                            _f, columns=["node_id", "value", "importance", "version",
                                         "updated_at", "checksum"]).to_pylist():
                        _r["evol_level"] = _lv
                        _out[str(_r["node_id"])] = _r
            return _out or None
        except Exception as _e:
            silent_exc(_e, where="PulseNodePool._m240_main_rows", level="debug")
            return None

    def _cold_rows_with_files(self):
        """★493.231C r3.3b：读 cold 全部行并保留 (file,rg,offset)；返回 (rows, skipped)。"""
        import pyarrow.parquet as _pq
        _rows = []
        _skipped = []
        for _dp, _dn, _fn in os.walk(self._cold_dir):
            for _f in sorted(_fn):
                if not _f.endswith(".parquet"):
                    continue
                _fp = os.path.join(_dp, _f).replace(os.sep, "/")
                try:
                    _t = _pq.ParquetFile(_fp).read()
                    _lv = os.path.basename(_dp).split("=")[-1]
                    _batch = _t.to_pylist()
                    for _i, _r in enumerate(_batch):
                        if not _r.get("evol_level"):
                            _r["evol_level"] = _lv if _lv in ("L1", "L2", "L3") else "L1"
                        _rows.append((_r, _fp, 0, _i))
                except Exception as _e:
                    _skipped.append(_fp)
                    _module_logger.error(
                        f"[493.231C r3.3b I15] cold 文件读取失败，本次压缩/重建必须中止: "
                        f"{os.path.basename(_fp)} {type(_e).__name__}: {_e}")
        return _rows, _skipped

    def _cold_select_rows(self, rows, main_checksums, tomb, include_tombstone=False,
                          main_rows=None):
        """★493.231C r3.3b I15：唯一赢家规则（compaction/rebuild 共用）。

        include_tombstone=True 时每个墓碑 id 保留 1 行（供 parquet - tombstone 关系），
        但索引侧仍不得包含墓碑。
        返回 (selected, conflicts, stats)。
        """
        _groups = {}
        for _it in rows:
            _nid = str((_it[0] or {}).get("node_id") or "")
            if not _nid:
                continue
            _groups.setdefault(_nid, []).append(_it)
        _sel = {}
        _conflicts = []
        _cold_only = 0
        _stale = 0
        _dup = 0
        _tomb_kept = 0
        _healed = 0
        _refreshed = 0
        _promoted = 0
        _refreshed_samples = []
        _promoted_samples = []
        for _nid in sorted(_groups):
            _items = _groups[_nid]
            _extra = len(_items) - 1
            if _nid in tomb:
                if not include_tombstone:
                    _dup += _extra
                    continue
                _tomb_kept += 1
                _mv = max((float(x[0].get("updated_at") or 0),
                           int(x[0].get("version") or 0)) for x in _items)
                _cands = [x for x in _items
                          if (float(x[0].get("updated_at") or 0),
                              int(x[0].get("version") or 0)) == _mv]
                _sel[_nid] = min(_cands, key=lambda x: x[1])
                _dup += _extra
                continue
            # ★493.242B：主库已升 L2/L3 → 冷行全部剔除（冷层只留 L1）
            _mr_lv = ((main_rows or {}).get(_nid) or {}).get("evol_level")
            if _nid in main_checksums and _mr_lv in ("L2", "L3"):
                _promoted += 1
                if len(_promoted_samples) < 3:
                    _promoted_samples.append((_nid, _mr_lv))
                _dup += _extra
                continue
            if _nid in main_checksums:
                _mc = main_checksums[_nid]
                _cur = [x for x in _items if str((x[0] or {}).get("checksum") or "") == _mc]
                _stale += len(_items) - len(_cur)
                _dup += _extra
                if not _cur:
                    # ★493.240 P5：value 相同、仅层级/重要度漂移 → 用主库字段自愈，不记冲突
                    _heal = None
                    _mr = (main_rows or {}).get(_nid) or {}
                    if _mr:
                        _main_val = _mr.get("value")
                        for _x in _items:
                            _cv = (_x[0] or {}).get("value")
                            try:
                                _cv_dec = json.loads(_cv) if isinstance(_cv, str) else _cv
                            except Exception as _e240j:
                                silent_exc(_e240j, where="PulseNodePool._cold_select_rows[240]",
                                           level="debug")
                                _cv_dec = _cv
                            if _cv_dec == _main_val:
                                _heal = _x
                                break
                    if _heal is not None:
                        _row = _heal[0]
                        for _k in ("evol_level", "importance", "version",
                                   "updated_at", "checksum"):
                            if _k in _mr:
                                _row[_k] = _mr[_k]
                        _healed += 1
                        _sel[_nid] = _heal
                        continue
                    # ★493.242A：主库 updated_at 更新 → 以主库为准刷新冷行（value 用 json.dumps）
                    _cur_ts = max((float(x[0].get("updated_at") or 0) for x in _items),
                                  default=0.0)
                    if _mr and float(_mr.get("updated_at") or 0) > _cur_ts:
                        _best = max(_items, key=lambda x: (float(x[0].get("updated_at") or 0),
                                                           int(x[0].get("version") or 0)))
                        _row = _best[0]
                        _old_len = len(str(_row.get("value") or ""))
                        _row["value"] = json.dumps(_mr.get("value"), ensure_ascii=False)
                        for _k in ("evol_level", "importance", "version", "updated_at",
                                   "checksum", "space_path"):
                            if _k in _mr:
                                _row[_k] = _mr[_k]
                        _refreshed += 1
                        if len(_refreshed_samples) < 3:
                            _refreshed_samples.append((_nid, _old_len,
                                                       len(_row["value"]),
                                                       _row.get("evol_level")))
                        _sel[_nid] = _best
                        continue
                    _conflicts.append({"node_id": _nid, "type": "missing_current"})
                    _best = max(_items, key=lambda x: (float(x[0].get("updated_at") or 0),
                                                       int(x[0].get("version") or 0)))
                    _sel[_nid] = _best
                    continue
                _vals = {str((x[0] or {}).get("value")) for x in _cur}
                if len(_vals) > 1:
                    _conflicts.append({"node_id": _nid, "type": "same_checksum_diff_value"})
                    _best = max(_items, key=lambda x: (float(x[0].get("updated_at") or 0),
                                                       int(x[0].get("version") or 0)))
                    _sel[_nid] = _best
                    continue
                _mv = max((float(x[0].get("updated_at") or 0),
                           int(x[0].get("version") or 0)) for x in _cur)
                _cands = [x for x in _cur
                          if (float(x[0].get("updated_at") or 0),
                              int(x[0].get("version") or 0)) == _mv]
                _sel[_nid] = min(_cands, key=lambda x: x[1])
            else:
                _cold_only += 1
                _dup += _extra
                _mv = max((float(x[0].get("updated_at") or 0),
                           int(x[0].get("version") or 0)) for x in _items)
                _cands = [x for x in _items
                          if (float(x[0].get("updated_at") or 0),
                              int(x[0].get("version") or 0)) == _mv]
                _sel[_nid] = min(_cands, key=lambda x: str((x[0] or {}).get("checksum") or ""))
        if _refreshed:
            _module_logger.info("[493.242A] 冷行按主库刷新: n=%d 样例=%s",
                                _refreshed, _refreshed_samples)
        if _promoted:
            _module_logger.info("[493.242B] 主库已升级，冷行剔除: n=%d 样例=%s",
                                _promoted, _promoted_samples)
        return _sel, _conflicts, {"stale_dropped": _stale, "duplicate_dropped": _dup,
                                  "tombstone_retained": _tomb_kept, "cold_only": _cold_only,
                                  "healed": _healed, "refreshed": _refreshed,
                                  "promoted_dropped": _promoted}

    def compact_cold_storage(self, force: bool = False) -> dict[str, Any]:
        """★阶段B'硬约束2：合并冷存 L1 分区的小文件（compaction）。

        读取整个 evol_level=L1 分区的所有小 parquet 文件，按 node_id 去重
        （同一节点可能被驱逐多次，保留最新一条），全量重写为单个文件。

        触发条件（由调用方判断）：文件数 ≥ COLD_COMPACT_MIN_FILES，或每周定期执行。
        返回：{before_files, after_files, node_count, dedup_count, success}
        """
        if not self._cold_storage_enabled:
            return {"before_files": 0, "after_files": 0, "node_count": 0,
                    "dedup_count": 0, "success": False, "reason": "cold_storage_disabled"}
        # ★主线第65批 T2/P1：冷存 compaction 自适应（高负载暂停，降载优先）
        if self._cold_compaction_adaptive_enabled():
            _lvl = self._get_system_load_level()
            if _lvl in ("high", "critical"):
                _module_logger.info(
                    f"冷存compaction自适应: 负载{_lvl}偏高，暂停本次compaction")
                return {"before_files": 0, "after_files": 0, "node_count": 0,
                        "dedup_count": 0, "success": False, "reason": "high_load_paused"}
        try:
            import pyarrow.parquet as pq  # 可用性探测（pa_compat 内部再导入 pa）· ★421/R1-B4 pq 在用
        except Exception as _e:
            silent_exc(_e, where="nucleus.mnemosyne.PulseNodePool::compact_cold_storage L2978", level="debug")
            return {"before_files": 0, "after_files": 0, "node_count": 0,
                    "dedup_count": 0, "success": False, "reason": f"pyarrow_unavailable:{_e}"}
        _dir = self._cold_parquet_dir()
        if not os.path.isdir(_dir):
            # ★主线第68批 T6/P2：目录缺失时只输出**一条** INFO 汇总，
            #   不再对其中每个文件逐条告警（此前实测 1621 条刷屏）。
            _module_logger.info(
                f"[第68批] 冷存目录不存在，跳过 compaction"
                f"（若为清理/重建窗口期则属预期）: {_dir}")
            return {"before_files": 0, "after_files": 0, "node_count": 0,
                    "dedup_count": 0, "success": True, "reason": "no_data"}
        try:
            # ★第81批 T4-④：标记 compaction 进行中，阻断缓冲写落碎文件（消除边合并边碎写）
            self._cold_compacting = True
            self.flush_cold_buffer()
            # ★第81批 T4：兼容 flat + 历史 hive 分区（evol_level=LX/ 子目录）两种布局，
            #   枚举全部源目录（base 直接落盘 + 各 evol_level 子目录）。
            _base = self._cold_parquet_dir()
            _src_dirs = []
            if os.path.isdir(_base):
                _src_dirs.append(_base)
                for _dn in sorted(os.listdir(_base)):
                    _full = os.path.join(_base, _dn)
                    if os.path.isdir(_full) and "=" in _dn and _dn.split("=", 1)[0] == "evol_level":
                        _src_dirs.append(_full)
            _total_files = 0
            _before_per_level: dict[str, int] = {}
            for _sd in _src_dirs:
                _c = sum(1 for _f in os.listdir(_sd) if _f.endswith(".parquet"))
                _total_files += _c
                _before_per_level["flat" if _sd == _base else os.path.basename(_sd)] = _c
            _before = _total_files
            # ★PHASE17-C3：与调用方共用同一阈值常量
            if _before < COLD_COMPACT_MIN_FILES and not force:
                # 不足 COLD_COMPACT_MIN_FILES 个文件，无需合并
                self._cold_compacting = False
                return {"before_files": _before, "after_files": _before,
                        "before_per_level": _before_per_level,
                        "node_count": 0, "dedup_count": 0, "success": True,
                        "reason": "no_need"}
            # ★T2修复（N2/P1）：逐文件容错读取（兼容历史 schema 混杂 + 多分区），
            #   单文件损坏只跳过不阻断；_read_cold_partition_tolerant 已按 COLD_COMPACT_SKIP_ERROR_ENABLED
            #   将跳过文件升为 ERROR + 汇总（T4-⑥）。
            _rows, _skipped_list = self._cold_rows_with_files()
            _skipped = len(_skipped_list)
            if _skipped:
                self._cold_compacting = False
                _module_logger.error(
                    f"[493.231C r3.3b I15] compaction 中止：cold_read_incomplete "
                    f"skipped={_skipped} files={_skipped_list[:5]}")
                return {"success": False, "reason": "cold_read_incomplete",
                        "skipped_files": _skipped_list,
                        "before_files": _before, "after_files": _before,
                        "node_count": 0, "dedup_count": 0}
            if not _rows:
                self._cold_compacting = False
                return {"before_files": _before, "after_files": _before,
                        "before_per_level": _before_per_level,
                        "node_count": 0, "dedup_count": 0, "success": False,
                        "reason": "所有parquet文件均无法读取", "skipped_files": _skipped}
            # ★493.231C r3.3 I15：唯一赢家（主库 checksum 优先），冲突则中止
            _main231c = self._m231c_main_checksums()
            if _main231c is None:
                self._cold_compacting = False
                return {"before_files": _before, "after_files": _before,
                        "node_count": 0, "dedup_count": 0, "success": False,
                        "reason": "main_checksum_unavailable"}
            _tomb231c = set(self._m208_load_tombstone())
            _main_rows240 = self._m240_main_rows()
            _sel231c, _conf231c, _st231c = self._cold_select_rows(
                _rows, _main231c, _tomb231c, include_tombstone=True,
                main_rows=_main_rows240)
            _dropped231c = _st231c["stale_dropped"]
            _coldonly231c = _st231c["cold_only"]
            if _conf231c:
                self._cold_compacting = False
                _module_logger.error(
                    f"[493.231C r3.3 I15] compaction 中止：conflicts={len(_conf231c)} "
                    f"sample={_conf231c[:3]}")
                return {"before_files": _before, "after_files": _before,
                        "node_count": 0, "dedup_count": 0, "success": False,
                        "reason": "cold_conflicts", "conflicts": _conf231c[:20]}
            _dedup_count = len(_rows) - len(_sel231c)
            _merged_rows = [_sel231c[_k][0] for _k in sorted(_sel231c)]
            _module_logger.info(
                f"[493.231C r3.3b I15] before_rows={len(_rows)} selected={len(_sel231c)} "
                f"stale_dropped={_st231c['stale_dropped']} "
                f"duplicate_dropped={_st231c['duplicate_dropped']} "
                f"tombstone_retained={_st231c['tombstone_retained']} "
                f"cold_only={_coldonly231c} conflicts={len(_conf231c)} "
                f"healed={_st231c.get('healed', 0)} "
                f"refreshed={_st231c.get('refreshed', 0)} "
                f"promoted={_st231c.get('promoted_dropped', 0)}")
            # 全量重写为单个 flat 文件（evol_level 作为数据列，不再按分区落子目录），
            # 先写临时目录并校验行数一致，再原子替换，避免中断损坏 / 静默丢节点（T4-⑥）。
            import shutil
            _tmp_dir = self._cold_dir + ".compact_tmp"
            if os.path.exists(_tmp_dir):
                # ★主线第60批 T6：清理旧临时目录失败时降级（DEBUG），不阻断主流程
                try:
                    shutil.rmtree(_tmp_dir)
                except Exception as _tmp_err:
                    _module_logger.debug(
                        f"[冷存compaction] 清理旧临时目录失败（继续写入覆盖）: "
                        f"{type(_tmp_err).__name__}: {_tmp_err}")
            try:
                os.makedirs(_tmp_dir, exist_ok=True)
            except Exception as _mk_err:
                _module_logger.debug(
                    f"[冷存compaction] 创建临时目录失败: {type(_mk_err).__name__}: {_mk_err}")
            # ★第81批 T4：不用 _cold_row_schema 强制全字段，避免历史文件缺 7 新列时写入失败；
            #   让 pyarrow 按实际行推断 schema，召回时由 _cold_row_to_node 的 _complete 守卫补默认值。
            _merged_table = table_from_rows(_merged_rows) if _merged_rows else table_from_rows([{}])
            pq.write_to_dataset(
                _merged_table,
                root_path=_tmp_dir,
                compression=PARQUET_COMPRESSION if PARQUET_COMPRESSION else "snappy",
            )
            # ★第81批 T4-⑥：先校验新文件行数与去重后节点数一致，再删旧目录，
            #   防止「合并删旧后静默丢节点」。
            if self._m81_cold_cfg("COLD_COMPACT_ROWCOUNT_VERIFY", True):
                _written = 0
                for _wf in os.listdir(_tmp_dir):
                    if _wf.endswith(".parquet"):
                        _written += pq.ParquetFile(os.path.join(_tmp_dir, _wf)).metadata.num_rows
                if _written != len(_merged_rows):
                    self._cold_compacting = False
                    _module_logger.error(
                        f"冷存compaction行数校验失败: 写入{_written}≠去重{len(_merged_rows)}，"
                        f"中止替换（保留旧数据，不静默丢节点）")
                    try:
                        shutil.rmtree(_tmp_dir)
                    except Exception as e:
                        silent_exc(e, where="nucleus.mnemosyne.PulseNodePool::compact_cold_storage L3080", level="debug")
                    return {"before_files": _before, "after_files": _before,
                            "before_per_level": _before_per_level,
                            "node_count": 0, "dedup_count": 0, "success": False,
                            "reason": "row_count_mismatch",
                            "written": _written, "expected": len(_merged_rows),
                            "skipped_files": _skipped}
            # 原子替换：删旧目录（含历史 evol_level=* 子目录），重命名临时目录
            # ★主线第60批 T6：Windows 文件锁重试 + 冷却降级（与第59批 T1 日志轮转同源）。
            import time as _time_mod
            _retry_on = True
            try:
                import config as _cfg_m60
                _retry_on = bool(getattr(_cfg_m60, "ENABLE_COLD_COMPACT_WINDOWS_RETRY", True))
            except Exception as e:
                silent_exc(e, where="nucleus.mnemosyne.PulseNodePool::compact_cold_storage L3095", level="debug")
                _retry_on = True
            if not _retry_on:
                # 灰度关闭：与改造前完全一致（单次 rmtree + rename）
                if os.path.exists(self._cold_dir):
                    shutil.rmtree(self._cold_dir)
                os.rename(_tmp_dir, self._cold_dir)
            else:
                _cooldown_until = getattr(self, "_cold_compact_cooldown_until", 0.0)
                if _cooldown_until and _time_mod.time() < _cooldown_until:
                    self._cold_compacting = False
                    return {"before_files": _before, "after_files": _before,
                            "before_per_level": _before_per_level,
                            "node_count": 0, "dedup_count": 0, "success": False,
                            "reason": "cooldown"}
                if os.path.exists(self._cold_dir):
                    _ok = False
                    _last_rm_err = None
                    # ★主线第63批 T2/P1：重试次数/间隔可配（默认10次/2s，原硬编码5次/1s）。
                    _retry_n = 10
                    _retry_int = 2.0
                    try:
                        import config as _cfg_m63
                        _retry_n = int(getattr(_cfg_m63, "COLD_COMPACT_DELETE_RETRY_COUNT", 10))
                        _retry_int = float(getattr(_cfg_m63, "COLD_COMPACT_DELETE_RETRY_INTERVAL", 2.0))
                    except Exception as _cfg_e:
                        _module_logger.debug(
                            f"[冷存compaction] 重试参数读取失败，使用默认: {type(_cfg_e).__name__}: {_cfg_e}")
                    for _attempt in range(1, _retry_n + 1):
                        try:
                            shutil.rmtree(self._cold_dir)
                            _ok = True
                            break
                        except Exception as _rm_err:
                            _last_rm_err = _rm_err
                            _module_logger.debug(
                                f"[冷存compaction] 删除旧目录第{_attempt}/{_retry_n}次重试失败: "
                                f"{type(_rm_err).__name__}: {_rm_err}")
                            _time_mod.sleep(_retry_int)
                    # ★主线第63批 T2/P1：强制删除兜底（ignore_errors），避免 WinError 145 阻塞主流程。
                    if not _ok:
                        _module_logger.warning(
                            f"冷存compaction: 重试{_retry_n}次仍失败，强制删除旧目录: "
                            f"{type(_last_rm_err).__name__}: {_last_rm_err}")
                        try:
                            shutil.rmtree(self._cold_dir, ignore_errors=True)
                            _ok = True
                        except Exception as _force_e:
                            _module_logger.warning(
                                f"冷存compaction: 强制删除仍失败: {type(_force_e).__name__}: {_force_e}")
                    if not _ok:
                        self._cold_compact_fail_streak = getattr(self, "_cold_compact_fail_streak", 0) + 1
                        if self._cold_compact_fail_streak >= 3:
                            self._cold_compact_cooldown_until = _time_mod.time() + 1800.0
                            _module_logger.info("[冷存compaction] 连续失败3次，冷却30分钟")
                        self._cold_compacting = False
                        _module_logger.warning(
                            f"冷存 compaction 失败: 删除旧目录耗尽重试 "
                            f"({type(_last_rm_err).__name__}: {_last_rm_err})")
                        return {"before_files": _before, "after_files": _before,
                                "before_per_level": _before_per_level,
                                "node_count": 0, "dedup_count": 0, "success": False,
                                "reason": "delete_retry_exhausted"}
                _ok = False
                _last_rn_err = None
                for _attempt in range(1, 6):
                    try:
                        os.rename(_tmp_dir, self._cold_dir)
                        _ok = True
                        break
                    except Exception as _rn_err:
                        _last_rn_err = _rn_err
                        _module_logger.debug(
                            f"[冷存compaction] 重命名临时目录第{_attempt}次重试失败: "
                            f"{type(_rn_err).__name__}: {_rn_err}")
                        # ★主线第74批 T4：指数退避（1/2/4…上限8s）
                        _time_mod.sleep(min(1.0 * (2 ** (_attempt - 1)), 8.0))
                if not _ok:
                    self._cold_compact_fail_streak = getattr(self, "_cold_compact_fail_streak", 0) + 1
                    if self._cold_compact_fail_streak >= 3:
                        self._cold_compact_cooldown_until = _time_mod.time() + 1800.0
                        _module_logger.info("[冷存compaction] 连续失败3次，冷却30分钟")
                    self._cold_compacting = False
                    _module_logger.warning(
                        f"冷存 compaction 失败: 重命名临时目录耗尽重试 "
                        f"({type(_last_rn_err).__name__}: {_last_rn_err})")
                    return {"before_files": _before, "after_files": _before,
                            "before_per_level": _before_per_level,
                            "node_count": 0, "dedup_count": 0, "success": False,
                            "reason": "rename_retry_exhausted"}
                # 成功：重置连败计数
                self._cold_compact_fail_streak = 0
            # 成功：重建侧车索引（单点召回命中 row_group）+ 清除进行中标志
            # ★493.240R3：白名单 = 主库有效行 + 旧索引已有的冷独有行；
            #   真正的 orphan（不在主库也不在旧索引）仍排除，避免孤儿回灌。
            _prev_idx_240 = set(getattr(self, "_cold_index", {}) or {})
            _allow_compact = {
                _nid for _nid, _it in _sel231c.items()
                if _nid not in _tomb231c
                and ((_nid in _main231c
                      and str((_it[0] or {}).get("checksum") or "") == _main231c[_nid])
                     or (_nid not in _main231c and _nid in _prev_idx_240))
            }
            self._rebuild_cold_index(allow_ids=_allow_compact)
            _after = self.count_cold_parquet_files()
            # ★493.231C r3.3b B5：压缩后校验索引重建
            try:
                _idx = dict(getattr(self, "_cold_index", {}) or {})
                _exp_idx = len(_sel231c) - _st231c["tombstone_retained"]
                if (bool(getattr(self, "_cold_index_stale", False))
                        or len(_idx) != _exp_idx
                        or bool(set(_idx) & set(_tomb231c))):
                    self._cold_compacting = False
                    _module_logger.error(
                        f"[493.231C r3.3b I15] post_rebuild_check_failed: "
                        f"stale={getattr(self, '_cold_index_stale', None)} "
                        f"index={len(_idx)} expected={_exp_idx} "
                        f"tomb_hit={len(set(_idx) & set(_tomb231c))}")
                    return {"success": False, "reason": "post_rebuild_check_failed",
                            "before_files": _before, "after_files": _after,
                            "node_count": len(_merged_rows), "dedup_count": _dedup_count}
            except Exception as _pc231c:
                self._cold_compacting = False
                _module_logger.error(f"[493.231C r3.3b I15] post_rebuild_check 异常: {_pc231c}")
                return {"success": False, "reason": "post_rebuild_check_failed"}
            self._cold_compacting = False
            _match231c = sum(1 for _r in _merged_rows
                             if _main231c.get(str(_r.get("node_id") or ""))
                             == str(_r.get("checksum") or ""))
            _module_logger.info(
                f"[493.231C r3.3b I15] compaction done: before_files={_before} "
                f"after_files={_after} before_rows={len(_rows)} selected={len(_merged_rows)} "
                f"stale_dropped={_st231c['stale_dropped']} "
                f"duplicate_dropped={_st231c['duplicate_dropped']} "
                f"tombstone_retained={_st231c['tombstone_retained']} "
                f"cold_only={_coldonly231c} conflicts=0 "
                f"healed={_st231c.get('healed', 0)} "
                f"refreshed={_st231c.get('refreshed', 0)} "
                f"promoted={_st231c.get('promoted_dropped', 0)} "
                f"selected_checksum_match={_match231c}")
            return {
                "before_files": _before,
                "after_files": _after,
                "before_per_level": _before_per_level,
                "before_rows": len(_rows),
                "node_count": len(_merged_rows),
                "dedup_count": _dedup_count,
                "stale_dropped": _st231c["stale_dropped"],
                "duplicate_dropped": _st231c["duplicate_dropped"],
                "tombstone_retained": _st231c["tombstone_retained"],
                "cold_only": _coldonly231c,
                "conflicts": 0,
                "healed": int(_st231c.get("healed", 0) or 0),
                "refreshed": int(_st231c.get("refreshed", 0) or 0),
                "promoted_dropped": int(_st231c.get("promoted_dropped", 0) or 0),
                "skipped_files": _skipped,
                "success": True,
            }
        except Exception as _e:
            _module_logger.warning(f"冷存 compaction 失败: {_e}")
            return {"before_files": 0, "after_files": 0, "node_count": 0,
                    "dedup_count": 0, "success": False, "reason": str(_e)}

    def _read_cold_partition_tolerant(self, dir_override: str | None = None) -> tuple[Any, int]:
        """★T2：容错读取冷存 L1 分区，返回 (合并后的表, 跳过的坏文件数)。

        相比 `pq.ParquetDataset(...).read()`，本方法容忍三类历史数据不一致：
          1. **类型编码不一致**：同一列有的文件存 string、有的存 dictionary。
             pyarrow 合并时会抛 "Unable to merge: Field X has incompatible
             types: string vs dictionary<...>"。此处把 dictionary 列统一
             decode 为其 value 类型（string 等），消除冲突。
          2. **分区列位置不一致**：走 `write_to_dataset(partition_cols=[...])`
             写入的文件，分区列只存在于目录名（Hive 分区），文件内没有该列；
             而直接 `write_table` 写入的文件，该列在文件内。
             原实现靠 ParquetDataset 从目录名恢复，但那样无法处理类型冲突。
             此处改为：文件内没有该列时，从目录名（如 `evol_level=L1`）补回。
          3. **单文件损坏**：读取失败只跳过该文件并记录，不影响其余文件合并。

        返回 (None, skipped) 表示所有文件都读不出来。
        """
        import pyarrow as pa
        import pyarrow.parquet as pq
        try:
            import pyarrow.compute as _pc
        except Exception as _e171:
            silent_exc(_e171, where="nucleus/mnemosyne/PulseNodePool.py::_read_cold_partition_tolerant.4088", level="debug")
            _pc = None

        # ★第81批 T4：目录解析兼容两种布局。
        #   dir_override 给定 → 只读该目录（compaction 按源目录逐个调用，保持原语义）；
        #   未给定 → 覆盖「flat 基目录 + 各 evol_level=* 历史分区子目录」。
        #   ★不做多目录会发现不了历史数据：flat 化后 _cold_parquet_dir() 返回基目录，
        #   而历史文件仍在 evol_level=LX/ 子目录下，只读基目录会一个文件都读不到
        #   （实测 m63 用例返回 None、skipped=0）。
        if dir_override is not None:
            _dirs: list[str] = [dir_override]
        else:
            _base_dir = self._cold_parquet_dir()
            _dirs = []
            if os.path.isdir(_base_dir):
                _dirs.append(_base_dir)
                for _dn in sorted(os.listdir(_base_dir)):
                    _full = os.path.join(_base_dir, _dn)
                    if (os.path.isdir(_full) and "=" in _dn
                            and _dn.split("=", 1)[0] == "evol_level"):
                        _dirs.append(_full)
        if not _dirs:
            return None, 0

        _tables: list[Any] = []
        _skipped = 0
        _skipped_files: list[str] = []
        for _dir in _dirs:
            if not os.path.isdir(_dir):
                continue
            # 从目录名解析分区键值对（如 "evol_level=L1" → {"evol_level": "L1"}）
            _partition_kv: dict[str, str] = {}
            _base = os.path.basename(_dir.rstrip(os.sep))
            if "=" in _base:
                _k, _v = _base.split("=", 1)
                _partition_kv[_k] = _v

            for _fname in sorted(os.listdir(_dir)):
                if not _fname.endswith(".parquet"):
                    continue
                try:
                    # ★关键：必须用 ParquetFile，不能用 pq.read_table()。
                    #   pyarrow 23 的 pq.read_table() 底层走 dataset 逻辑，
                    #   **即使是读单个文件**也会做 schema 合并推断，
                    #   于是读到第2个 schema 不同的文件时照样抛
                    #   "Unable to merge: Field X has incompatible types"。
                    #   实测（pyarrow 23.0.0）：
                    #     pq.read_table(path)            -> 第2个文件起全部失败
                    #     pq.ParquetFile(path).read()    -> 全部成功
                    #   后者是直接的文件读取器，不做任何跨文件 schema 合并，
                    #   正是「逐文件容错读取」所需要的语义。
                    _t = pq.ParquetFile(os.path.join(_dir, _fname)).read()
                except Exception as _e1:
                    try:
                        _t = pq.read_table(os.path.join(_dir, _fname))
                    except Exception as _e2:
                        _skipped += 1
                        _skipped_files.append(_fname)
                        # ★主线第68批 T6/P2：告警合并（实测单次重启 1621 条同型 WARNING 刷屏）。
                        #   改为：前 3 条保留 WARNING（保留可诊断性），其余降级 DEBUG；
                        #   根因（cold 目录/文件缺失）交由启动一致性检查统一输出一次汇总。
                        if _skipped <= 3:
                            _module_logger.warning(
                                f"冷存compaction: 跳过无法读取的parquet文件 {_fname}: {_e1}")
                        else:
                            _module_logger.debug(
                                f"冷存compaction: 跳过无法读取的parquet文件 {_fname}: {_e1}")
                    continue

                # (1) dictionary 编码列 → decode 为其 value 类型
                if _pc is not None:
                    for _i, _field in enumerate(list(_t.schema)):
                        if pa.types.is_dictionary(_field.type):
                            try:
                                _decoded = _pc.dictionary_decode(_t.column(_i))
                                _t = _t.set_column(
                                    _i, pa.field(_field.name, _field.type.value_type), _decoded)
                            except Exception as _de:
                                _module_logger.debug(
                                    f"冷存compaction: 列 {_field.name} dictionary解码失败(保留原值): {_de}")

                # (2) 分区列缺失时从目录名补回
                for _pk, _pv in _partition_kv.items():
                    if _pk not in _t.column_names:
                        _t = _t.append_column(
                            _pk, pa.array([_pv] * _t.num_rows, type=pa.string()))

                _tables.append(_t)

        # ★第81批 T4-⑥：compaction 跳过文件可见性（D163 一半）。
        #   历史行为：跳过文件仅 WARNING(前3条)/DEBUG(其余)——09-16 曾静默跳过 1621 个文件，
        #   合并删旧后等于静默丢节点且无人察觉。此处在开关打开时追加**一条 ERROR 汇总**
        #   （跳过文件数 + 文件名样本），保证运维可见；开关关闭时完全回退旧行为（零回归）。
        if _skipped > 0 and self._m81_cold_cfg("COLD_COMPACT_SKIP_ERROR_ENABLED", True):
            _module_logger.error(
                f"冷存compaction: 跳过 {_skipped} 个无法读取的parquet文件"
                f"（目录={_dirs}），这些文件未参与合并，样本: {_skipped_files[:5]}")

        if not _tables:
            return None, _skipped

        # (3) 统一列集合：缺失列补 null，列顺序对齐，再做类型提升合并
        _all_cols: list[str] = []
        for _t in _tables:
            for _name in _t.column_names:
                if _name not in _all_cols:
                    _all_cols.append(_name)
        _aligned = []
        for _t in _tables:
            for _name in _all_cols:
                if _name not in _t.column_names:
                    _t = _t.append_column(_name, pa.nulls(_t.num_rows))
            _aligned.append(_t.select(_all_cols))
        try:
            return pa.concat_tables(_aligned, promote_options="permissive"), _skipped
        except Exception as _e171:
            # promote 失败时退化为按首个表的 schema 强转（仍优于直接失败）
            silent_exc(_e171, where="nucleus/mnemosyne/PulseNodePool.py::_read_cold_partition_tolerant.4203", level="debug")
            return pa.concat_tables(_aligned), _skipped

    def maybe_compact_cold_storage(
            self, max_files: int = COLD_COMPACT_MIN_FILES) -> dict[str, Any]:
        """★阶段B'硬约束2：按触发条件自动 compaction（文件数 ≥ max_files 时触发）。

        ★PHASE17-C3：默认参数由硬编码 20 改为统一常量 COLD_COMPACT_MIN_FILES。

        返回 compaction 结果；未触发时返回 {triggered: False}。
        """
        _count = self.count_cold_parquet_files()
        if _count < max_files:
            return {"triggered": False, "file_count": _count, "max_files": max_files}
        _result = self.compact_cold_storage()
        _result["triggered"] = True
        _result["file_count_before_trigger"] = _count
        return _result


# ========== 自测 ==========
    # ========== 公开访问接口（消除跨器官私有穿透，规则14/AP1） ==========
    @property
    def instinct_count(self) -> int:
        """★P0批次3：返回本能节点数量，替代跨器官对 _instinct 的私有直达"""
        with self._lock:
            return len(self._instinct)

    def downgrade_instinct(self, node: "PulseNode") -> None:
        """★P0批次3：公开封装 _downgrade_instinct，供 Liver 调用"""
        with self._lock:
            self._downgrade_instinct(node)


# _m51_t4_c
# _m69_t1_init
# _m69_t1_get
# _m69_t1_promote
# _m69_t1_methods
# _m69_t1_capacity
# _m69_t3_coldcompact
