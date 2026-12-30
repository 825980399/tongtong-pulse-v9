# -*- coding: utf-8 -*-
from nucleus._silent_except import silent_exc

"""
PulseSnapshot.py —— 脉冲快照

版本: v10 PulseNet
设计: 路灯、小林、星轨
日期: 2026年9月11日

职责: 知识快照的持久化与版本管理
机制: 大型模块（1724行），包含1个类、10个核心方法，采用分层架构实现
定位: 记忆存储层
"""

import gc
import hashlib
import json
import logging
import os
import shutil
import tempfile
import threading
import time
import traceback
from typing import Any

from nucleus.const import LogLevel
from nucleus.data.DataAccessLayer import safe_read_json, safe_write_json
from nucleus.logger import get_module_logger
from nucleus.mnemosyne import snapshot_index
from nucleus.mnemosyne.pa_compat import table_from_rows


#: ★493.196A：m67 增量日志 skip_reason 的上次状态（状态变化才打日志）
_M196_LAST_M67_SKIP_STATE: list = [""]


class _M49473BackupTooLarge(Exception):
    """★493.473补正 P1-1：JSON 备份流式写超上限的内部中止信号。"""


def _m67_incremental_supported(snapshot_path: str) -> tuple[bool, str]:
    """m67 增量日志是否可用；返回 (bool, reason)。

    ★493.196A：真因不是"共用文件"（m67 与 183 WAL 早已分文件），而是
    `SNAPSHOT_SAVE_JSON_BACKUP=False` 后主 JSON 不存在 ⇒ 第四门恒 False。
    本函数把这条门显式化，便于日志给出 skip_reason（已退役，不复活 JSON backup）。
    """
    try:
        import config as _cfg196
        _json_on = bool(getattr(_cfg196, "SNAPSHOT_SAVE_JSON_BACKUP", False))
    except Exception as _e196cfg:
        silent_exc(_e196cfg, where="PulseSnapshot._m67_incremental_supported[cfg]", level="debug")
        _json_on = False
    if not _json_on:
        return False, "json_backup_off"
    if not os.path.exists(snapshot_path):
        return False, "json_path_absent"
    return True, "ok"
from nucleus.mnemosyne.PulseNode import PulseNode

try:
    from config import PARQUET_COMPRESSION, PARQUET_SHARD_BY_EVOL_LEVEL
except Exception as _e169:
    silent_exc(_e169, where="nucleus/mnemosyne/PulseSnapshot.py::<module>.34", level="debug")
    PARQUET_COMPRESSION = "snappy"  # ★第109批 T-109a：config 键缺失时回落
    PARQUET_SHARD_BY_EVOL_LEVEL = True


# ★PHASE13-P1-3（2026-09-07）：快照保存耗时告警阈值（秒），外置可调。
#   实测基线：正常 12~416s；异常样本 921s（03:14:41）。
#   取 600s（10分钟）作为告警线——既不会在日常波动时误报，
#   又能在「这次真的慢得离谱」时及时喊人。
SNAPSHOT_SLOW_SAVE_THRESHOLD = 600.0


def _snapshot_slow_threshold() -> float:
    """从 config 读取快照慢保存阈值（秒），失败回落 600。

    延迟导入 config 规避循环依赖；任何异常都回落默认值，
    绝不让「读配置」拖累「存数据」这条生命线。
    """
    _default = SNAPSHOT_SLOW_SAVE_THRESHOLD
    try:
        import config as _cfg
        _val = getattr(_cfg, "SNAPSHOT_SLOW_SAVE_THRESHOLD", _default)
        if isinstance(_val, bool) or not isinstance(_val, (int, float)):
            return _default
        return max(1.0, float(_val))
    except Exception as _e169:
        silent_exc(_e169, where="nucleus/mnemosyne/PulseSnapshot.py::_snapshot_slow_threshold.59", level="debug")
        return _default


# ========== ★主线第13批 P2-86：校验和占位符识别（低噪声软校验） ==========

# 校验和算法版本：方法升级（如字段口径变化）时递增，配合 _verify_integrity 做版本兼容。
CHECKSUM_ALGO_VERSION = 1

# ===== ★337批刀3：懒加载视图 LRU 的**硬上限**（撤"抬全量"）=====
# 为什么定 2000（337前置§1.2 建议值 + §1.3 护栏边界）：
#   * 现成上界是 `COLD_POOL_SHRINK_PERCENTILE=0.20` / `BATCH_MAX=1000`，本值只是
#     "在其之下再加一档更保守的读缓存容量"，**不提高任何既有上界**；
#   * 实测 13044 个 L2/L3 节点、文本均值 47.9KB/节点 ⇒ 全量常驻当量 ≈0.63GB，
#     2000 个约 96MB 文本当量，能真正产生"驱逐 + 按需 re-read"；
#   * 节点总数 ≤ 本值时仍等效全量（小图不需要限制）——见下面的 `min()`。
_M337_LAZY_CACHE_MAX = 2000

# 已知占位符集合（测试夹具硬编码值，非真实校验和）。命中即跳过校验，不告警。
_CHECKSUM_PLACEHOLDERS = frozenset({
    "deadbeef",        # tests/test_lazy_snapshot_m9.py 历史遗留占位符
    "DEADBEEF",
    "0" * 16,
    "",
})


def _is_placeholder_checksum(checksum: str) -> bool:
    """判断校验和是否为已知占位符（测试夹具/未初始化值）。"""
    if checksum is None:
        return True
    return str(checksum).strip() in _CHECKSUM_PLACEHOLDERS


def _checksum_debug_mode() -> bool:
    """校验和不匹配是否降级为 DEBUG（config.ENABLE_SNAPSHOT_CHECKSUM_DEBUG，默认 True）。

    True（默认）：不匹配仅输出 DEBUG，避免污染常态日志——
      P2-86 实测：测试残留快照被加载时每次都刷 WARNING。
    False：保持改造前的 WARNING 级别（零回归，供排障/回滚）。
    """
    try:
        import config as _cfg
        return bool(getattr(_cfg, "ENABLE_SNAPSHOT_CHECKSUM_DEBUG", True))
    except Exception as e:
        silent_exc(e, where="nucleus.mnemosyne.PulseSnapshot::_checksum_debug_mode L93", level="debug")
        return True


# ========== ★主线第13批 P2-88：快照路径白名单与临时残留清理 ==========

# 快照文件名前缀（与 tests/test_lazy_snapshot_m9.py 的 mkstemp(prefix="snap_t4_") 对齐）
_TEMP_SNAPSHOT_PREFIX = "snap_t4_"
_TEMP_SNAPSHOT_SUFFIXES = (".json", ".json.bak", ".bak")


def _m41_backup_keep() -> int:
    """★第41批 T2（P1-264）：知识快照备份保留份数。

    原实现为 ``__init__`` 内**硬编码 5** → 无上限可配，实测堆积 5 份 ×438MB。
    现读 ``config.KNOWLEDGE_BACKUP_KEEP``（默认 **2**）；开关
    ``ENABLE_KNOWLEDGE_BACKUP_ROTATION`` 关闭时**回到旧值 5**（零回归）。

    ★338批刀1：**口径三处统一为 2**——config 值 / 本函数默认值 / 注释此前分别是
    2 / 3 / 3（config 早已改 2，代码默认与注释没跟上）。默认值不跟 config 走，
    一旦 config 读不到就会静默退回 3，等于备份份数靠运气；故同步改 2。
    """
    try:
        import config
        if not bool(getattr(config, "ENABLE_KNOWLEDGE_BACKUP_ROTATION", True)):
            return 5
        _n = int(getattr(config, "KNOWLEDGE_BACKUP_KEEP", 2) or 2)
    except Exception as _e:
        # ★338刀1：这里不能真静默——读不到配置就退 2，但“为什么退”必须可查
        #   （否则备份份数靠运气，且与 config 改动看不出因果）。
        silent_exc(_e, where="nucleus.mnemosyne.PulseSnapshot::_m41_backup_keep", level="debug")
        _n = 2
    return max(1, _n)      # 至少保留 1 份，防止配置为 0 时删光全部备份


def _snapshot_path_whitelist_enabled() -> bool:
    """路径白名单开关（config.ENABLE_SNAPSHOT_PATH_WHITELIST，默认 True）。

    延迟导入 config 规避循环依赖；任何异常都回落 True（安全方向：宁可拒绝临时文件）。
    """
    try:
        import config as _cfg
        return bool(getattr(_cfg, "ENABLE_SNAPSHOT_PATH_WHITELIST", True))
    except Exception as e:
        silent_exc(e, where="nucleus.mnemosyne.PulseSnapshot::_snapshot_path_whitelist_enabled L129", level="debug")
        return True


def _temp_snapshot_cleanup_enabled() -> bool:
    """临时残留自动清理开关（config.ENABLE_TEMP_SNAPSHOT_CLEANUP，默认 True）。"""
    try:
        import config as _cfg
        return bool(getattr(_cfg, "ENABLE_TEMP_SNAPSHOT_CLEANUP", True))
    except Exception as e:
        silent_exc(e, where="nucleus.mnemosyne.PulseSnapshot::_temp_snapshot_cleanup_enabled L138", level="debug")
        return True


def _is_temp_snapshot_path(path: str) -> bool:
    """判断 path 是否落在「系统临时目录」下（P2-88 根因：Temp 下 pytest 残留被加载）。

    仅做目录判定，不要求文件名前缀——任何位于系统临时目录下的快照路径
    都视为不可信（生产快照永远落在 data/knowledge/）。
    """
    if not path:
        return False
    try:
        _p = os.path.abspath(str(path))
        _temp = os.path.abspath(tempfile.gettempdir())
        # Windows 路径大小写不敏感，统一 normcase 后再比较
        _p_n = os.path.normcase(_p)
        _t_n = os.path.normcase(_temp)
        if _p_n == _t_n or _p_n.startswith(_t_n + os.sep):
            return True
        # 额外兜底：显式识别常见临时目录关键字（跨平台/自定义 TMPDIR 场景）
        _lower = _p_n.replace("/", os.sep)
        return any(_kw in _lower for _kw in ("\\appdata\\local\\temp\\", "/tmp/", "\\temp\\snap_t4_"))
    except Exception as e:
        silent_exc(e, where="nucleus.mnemosyne.PulseSnapshot::_is_temp_snapshot_path L161", level="debug")
        return False


def cleanup_temp_snapshot_residue(min_age_seconds: float = 60.0) -> int:
    """清理系统临时目录下 pytest 残留的 snap_t4_*.json / .bak（P2-88）。

    安全约束：
      - 仅在开关开启时执行（调用方负责判定）；
      - 只匹配系统临时目录、文件名以 snap_t4_ 开头、后缀为 .json/.bak 的文件；
      - 只删「修改时间超过 min_age_seconds」的陈旧残留，避免误删正在运行的 pytest 临时文件。

    Returns:
        实际删除的文件数。
    """
    _removed = 0
    try:
        _temp = tempfile.gettempdir()
        if not os.path.isdir(_temp):
            return 0
        _now = time.time()
        for _name in os.listdir(_temp):
            if not _name.startswith(_TEMP_SNAPSHOT_PREFIX):
                continue
            if not _name.endswith(_TEMP_SNAPSHOT_SUFFIXES):
                continue
            _fpath = os.path.join(_temp, _name)
            try:
                if not os.path.isfile(_fpath):
                    continue
                if _now - os.path.getmtime(_fpath) < min_age_seconds:
                    continue  # 太新，可能是正在运行的 pytest 临时文件
                os.remove(_fpath)
                _removed += 1
            except Exception as _e:
                silent_exc(_e, where="PulseSnapshot.cleanup_temp_snapshot_residue[424刀1]", level="debug")
                continue  # 单个删除失败不影响其它
    except Exception as _e:
        silent_exc(_e, where="PulseSnapshot.cleanup_temp_snapshot_residue[424刀1]", level="debug")
        return _removed
    return _removed


# ★493.377 刀3：残损 JSON 字符串聚合计数（模块级，避免逐行栈噪音）
_M377_DECODE_FAIL_COUNT = 0
_M377_DECODE_FAIL_SAMPLE = ""

# ★493.368 刀3：L1 压缩登记 TTL（21600s=6h），note 与 classify 同源
_M231C_COMPACTED_TTL_SEC = 21600.0


class PulseSnapshot:
    """
    脉冲知识快照管理器（增量保存 + 历史轮转版）
    """

    # ★D4配置中心化：全量保存间隔与增量节点阈值从函数内局部魔法数字提升为类级常量
    #   ★第159批 刀4：以下类常量仅为「config 缺失时」回退值；实际生效值由 config 提供
    #     （SNAPSHOT_FULL_SAVE_INTERVAL / SNAPSHOT_INCREMENTAL_MAX_NODES）。原注释「10分钟/50」
    #     为过期口径，现已 config 化（3600→21600s=6h / 200），此处注释同步避免误导。
    FULL_SAVE_INTERVAL = 600      # 回退值（秒）；实际读 config.SNAPSHOT_FULL_SAVE_INTERVAL（现 21600s=6h）
    INCREMENTAL_MAX_NODES = 50    # 回退值；实际读 config.SNAPSHOT_INCREMENTAL_MAX_NODES（现 200）
    # ★v29/14.44：最小保存间隔节流（秒）。PulseLiver 在压缩/融合后立即调 save()，
    #   高频活动时每 ~14s 触发一次全量 load(3.5s)+dump(2s)+写盘 → 几乎占满心跳周期。
    #   设 30s 最小间隔：间隔内变更延迟写盘（内存 node_pool 始终持有最新数据，不丢数据），
    #   既降峰值压力又保证最终持久化。
    INCREMENTAL_MIN_INTERVAL = 30
    INCREMENTAL_WAL_MAX_BYTES = 10 * 1024 * 1024   # 10MB
    INCREMENTAL_WAL_MAX_LINES = 10000
    # ★第159批 刀4 D-4：写盘节流命中返回值（区别于 True/False）。调用方据此区分「未写盘（延迟）」
    #   与「已保存」，杜绝把节流误报为「已保存」。配套 self._pending_flush 标志。
    SAVE_THROTTLED = "throttled"

    @property
    def pending_flush(self) -> bool:
        """★第159批 刀4 D-4：节流挂起标志（公开只读）。节流命中置 True，
        任一次真实写盘成功后清零；调用方据其区分「已保存」与「待刷新」。"""
        return self._pending_flush

    def __init__(self, snapshot_path: str = "data/knowledge/pulse_knowledge_snapshot.json"):
        self.snapshot_path = snapshot_path
        # ★493.196B-3：启动阶段（loading→ready），[493.198] 观测行读它
        self._m196_startup_phase = "loading"
        self.node_pool = None
        self.resonance_engine = None
        self.hebbian_learner = None
        self.inference_cache = {}

        self._last_save_time = 0.0
        self._last_save_nodes = 0
        self._total_saves = 0

        # ===== P1-3: 增量保存相关 =====
        self._last_saved_nodes: dict[str, str] = {}  # node_id → 上次保存时的 SHA256 摘要
        # ★第41批 T2（P1-264）：由硬编码 5 改为读 config.KNOWLEDGE_BACKUP_KEEP（默认 **2**）
        self._max_backups = _m41_backup_keep()       # 保留最近N份历史快照
        self._last_saved_checksum: str = ""
        # ===== ★P0-4新增: 增量保存状态 =====
        self._last_full_save_time: float = 0.0       # 上次全量保存时间
        self._last_write_time: float = 0.0        # ★v29/14.44：上次实际写盘时间（节流用）
        self._last_saved_nodes_map: dict[str, str] = {}  # node_id → 上次保存时的节点校验和
        # ★第159批 刀4 D-4：节流挂起标志。节流命中（延迟写盘）时置 True，
        #   任一次真实写盘成功后清零；调用方据其区分「已保存」与「待刷新」。
        self._pending_flush: bool = False
        # ===== 新增: 生命连续性状态 =====
        self._extra_state: dict[str, Any] = {}
        # ★480 刀13：元状态独立小文件的路径（与快照同目录）。
        #   为什么单独一份：`SNAPSHOT_SAVE_JSON_BACKUP=False` 之后主 JSON 不再写，
        #   而 extra_state 只存在 JSON 头部 ⇒ Parquet 主存储路径下它无处安放。
        try:
            self.meta_state_path = os.path.join(
                os.path.dirname(self.snapshot_path) or ".", "snapshot_meta_state.json")
        except Exception as _m480e:
            silent_exc(_m480e, where="PulseSnapshot.__init__ 480元状态路径", level="debug")
            self.meta_state_path = "snapshot_meta_state.json"
        # L1独立快照路径
        self.l1_snapshot_path = os.path.join(
            os.path.dirname(snapshot_path) if snapshot_path else "data/knowledge",
            "pulse_l1_snapshot.json"
        )
        # 接入统一日志系统
        self._logger = get_module_logger("PulseSnapshot")

        # ★INFRA-12修复: 保护所有共享可变状态，避免并发读写竞态
        self._lock = threading.RLock()

        # ===== ★阶段A：Parquet 列式元数据快照（暂缓项6，默认关闭，可回退） =====
        # 落盘路径：data/knowledge/parquet/ 下按 evol_level 分区
        self.parquet_dir = os.path.join(
            os.path.dirname(snapshot_path) if snapshot_path else "data/knowledge",
            "parquet",
        )
        # 是否启用 Parquet 快照（读 config.FEATURE['use_parquet_snapshot']，默认 False）
        self._use_parquet = False
        try:
            from config import FEATURE as _FEATURE
            self._use_parquet = bool(_FEATURE.get("use_parquet_snapshot", False))
        except Exception as _e169:
            silent_exc(_e169, where="nucleus/mnemosyne/PulseSnapshot.py::__init__.307", level="debug")
            self._use_parquet = False

        # ★主线第13批 P2-88：清理系统临时目录下 pytest 残留的 snap_t4_* 文件。
        #   开关关闭时完全不执行（零副作用）；任何异常都被吞掉，绝不影响构造。
        if _temp_snapshot_cleanup_enabled():
            try:
                _n = cleanup_temp_snapshot_residue()
                if _n > 0:
                    self._logger.info(
                        f"[P2-88] 已清理临时快照残留 {_n} 个（%TEMP%/snap_t4_*）")
            except Exception as e:
                silent_exc(e, "nucleus/mnemosyne/PulseSnapshot.py:269", level="warning")

    def _log(self, level: str, msg: str):
        """统一日志输出"""
        log_level = {
            LogLevel.DEBUG: 10,
            LogLevel.INFO: 20,
            LogLevel.WARNING: 30,
            LogLevel.ERROR: 40,
            LogLevel.CRITICAL: 50,
        }.get(level, 20)
        self._logger.log(log_level, msg)

    # ========== 框架注入 ==========

    def set_node_pool(self, node_pool):
        self.node_pool = node_pool
        # ★第81批补 T2：自动绑定冷召回源（消除 main 漏调→fn 永远 None 失效类）。
        # 仅在尚未显式绑定时自动设置，可被 set_cold_recall_source 显式覆盖。
        if node_pool is not None and getattr(self, "_m70_cold_recall_fn", None) is None:
            _fn = getattr(node_pool, "recall_cold_nodes_batch", None)
            if callable(_fn):
                self._m70_cold_recall_fn = _fn

    def set_resonance_engine(self, engine):
        self.resonance_engine = engine

    def set_hebbian_learner(self, learner):
        self.hebbian_learner = learner

    # ========== 保存（P1-3 改造：增量 + 轮转） ==========
    def _m44_write_allowed(self) -> bool:
        """★第44批 T4（P2-290）：写盘守卫 —— 测试环境不得写生产 data/。

        判据同 `nucleus/data/write_guard.py`：pytest 环境 + 目标路径落在本项目
        ``data/`` 内 + 未显式注入 → 拒写。★只判 ``data/`` 前缀，因此
        测试传入临时 ``snapshot_path`` 时**不受影响**（零回归）。
        """
        try:
            from nucleus.data.write_guard import guard_write as _m44_gw
            return _m44_gw(getattr(self, "snapshot_path", "") or "",
                           component="PulseSnapshot")
        except ImportError as e:
            silent_exc(e, where="nucleus.mnemosyne.PulseSnapshot::_m44_write_allowed L314", level="debug")
            return True

    def _m316_stalled_path(self) -> str:
        _root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        return os.path.join(_root, "data", "reports", "snapshot_stalled.json")

    def _m316_note_reject(self, unacc=None, guard: int = 0, l1: int = 0) -> None:
        """★493.316 刀4：记录 L1 保存连续被拒（只观测，不放行）。"""
        try:
            _n = int(getattr(self, "_m316_consecutive_reject", 0) or 0) + 1
            self._m316_consecutive_reject = _n
            self._m316_blocked = True
            if _n == 1:
                self._m316_first_reject_ts = time.time()
            if _n == 3:
                self._log(LogLevel.ERROR,
                          f"[493.316] L1保存已连续拒绝 {_n} 次，知识库自 "
                          f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(getattr(self, '_m316_first_reject_ts', time.time())))}"
                          f" 起未落盘")
            if _n >= 6:
                try:
                    _p = self._m316_stalled_path()
                    os.makedirs(os.path.dirname(_p), exist_ok=True)
                    safe_write_json(_p, {
                        "since": getattr(self, "_m316_first_reject_ts", time.time()),
                        "consecutive": _n,
                        "unacc": len(unacc or []),
                        "guard": int(guard or 0),
                        "l1": int(l1 or 0),
                    }, indent=1)
                    self._log(LogLevel.ERROR,
                              f"[493.316] 连续拒绝 {_n} 次，已写 {_p}")
                except Exception as _e_w:
                    silent_exc(_e_w, where="PulseSnapshot._m316_note_reject[stalled]",
                               level="warning")
        except Exception as _e:
            silent_exc(_e, where="PulseSnapshot._m316_note_reject", level="warning")

    def _m316_on_save_success(self) -> None:
        """★493.316 刀4：成功写盘清零，并删除 stalled 文件（如有）。"""
        try:
            self._m316_consecutive_reject = 0
            self._m316_blocked = False
            _p = self._m316_stalled_path()
            if os.path.isfile(_p):
                os.remove(_p)
        except Exception as _e:
            silent_exc(_e, where="PulseSnapshot._m316_on_save_success", level="warning")

    def save(self, force_full: bool = False) -> bool:
        """
        ★P0-4修复：智能保存——增量优先，定期全量。
        
        增量模式：仅序列化上次保存后有变更的节点（基于校验和对比）。
        全量模式：每10分钟或节点变更超过50个时触发。
        增量保存将变更节点合并到已有快照文件中，避免全量序列化开销。
        """
        # ★第44批 T4（P2-290）：写盘守卫 —— 测试环境不得写生产 data/
        if not self._m44_write_allowed():
            return False
        # ★主线第67批 T1/P0：异步保存。
        #   周期保存提交后台线程，立即返回，不阻塞调用方（消除「保存持锁→队列积压」恶性循环）。
        #   ★force_full=True（退出前强制全量）恒走同步，保证退出前落盘，语义与改造前一致。
        if (not force_full) and self._m67_async_save_enabled():
            return self._save_async()
        return self._save_sync(force_full)

    def _save_sync(self, force_full: bool = False) -> bool:
        """★主线第67批 T1：原 save() 的同步主体（同步路径与异步线程共用，逻辑零变化）。"""
        # ★主线第12批 T4/P2-31：调用点③「快照保存前」整体知识健康度采样 INFO。
        #   灰度 ENABLE_DATA_QUALITY_GUARD_CHECKPOINTS；关闭/异常 → 跳过，零副作用。
        try:
            import config as _cfg_dq_snap
            if getattr(_cfg_dq_snap, "ENABLE_DATA_QUALITY_GUARD_CHECKPOINTS", False):
                from nucleus.knowledge.DataQualityGuard import (
                    get_data_quality_guard as _gdq_snap,
                )
                _gs = _gdq_snap().get_check_stats()
                _m316_status = "BLOCKED" if getattr(self, "_m316_blocked", False) else "OK"
                self._logger.info(
                    f"[DataQualityGuard] 快照保存前健康度: 累计检查{_gs.get('checked', 0)}次, "
                    f"异常{_gs.get('bad', 0)}个 写入状态={_m316_status}")
        except Exception as e:
            silent_exc(e, "nucleus/mnemosyne/PulseSnapshot.py:347", level="warning")

        if self.node_pool is None:
            self._log(LogLevel.WARNING, "node_pool 未注入，跳过保存")
            return False

        # ★P1修复：并发写竞态加锁。save()/_incremental_save()/save_l1()/save_parquet()
        # 均为写路径，此前未使用 self._lock，多线程同时触发时会产生「读-改-写」竞态，
        # 表现为 L1快照保存失败(WinError 2)、快照文件损坏、数据丢失。
        # self._lock 是 RLock（可重入），save() 内部调用 save_l1()/save_parquet() 不会死锁。
        with self._lock:
            return self._save_locked(force_full=force_full)

    def _save_locked(self, force_full: bool = False) -> bool:
        """★P1修复：save() 的实际逻辑（已持有 self._lock，避免重入死锁的扁平化实现）。"""
        start_time = time.time()

        # ★493.190B：每次保存重新取视图（清掉上一轮的复用缓存）
        try:
            self.node_pool._m190_save_view = None
        except Exception as _c190:
            silent_exc(_c190, where="PulseSnapshot._save_locked[190B]", level="debug")
        all_nodes = self.node_pool.get_all_including_evicted()
        # 跳过临时节点
        saved_nodes = [n for n in all_nodes if not getattr(n, 'ephemeral', False)]
        # ★主线第16批 T4/P2-103：保存前若有效节点为 0 → 告警（不阻断保存）。
        #   0 节点快照虽然合法（空知识库），但频繁出现往往意味着保存链路有问题。
        if (not saved_nodes) and self._snapshot_diagnostic_enabled():
            self._log(LogLevel.WARNING,
                      f"保存快照时有效节点数为 0（总节点 {len(all_nodes)} 个，"
                      f"可能全部为 ephemeral 或节点池为空）—— 不阻断保存，请留意")

        # ★493.231C r3.1：主保存同样 fail-closed（守卫不可用/异常 → 不写任何盘）
        _m364_guard_blocked_this = False
        try:
            _guard231c = self._m231c_l1_guard()
            if _guard231c is None:
                self._log(LogLevel.ERROR,
                          "[493.231C r3.1] L1缩水守卫不可用，拒绝保存")
                self._m316_note_reject(guard=0, l1=0)
                return False
            _l1_ids231c = {n.node_id for n in saved_nodes
                           if str(getattr(n, "evol_level", "") or "").strip().upper() == "L1"}
            _miss231c = _guard231c - _l1_ids231c
            if _miss231c:
                self._m316_diag_guard = len(_guard231c)
                self._m316_diag_l1 = len(_l1_ids231c)
                _prom231c, _comp231c, _trace231c, _unacc231c = self._m231c_classify_missing(_miss231c)
                if _prom231c or _comp231c or _trace231c:
                    self._log(LogLevel.INFO,
                              f"[493.231C r4e-r3] L1守卫放行: promoted={len(_prom231c)} "
                              f"compacted={len(_comp231c)} traceable={len(_trace231c)} "
                              f"missing={len(_miss231c)} guard={len(_guard231c)} "
                              f"-> L1={len(_l1_ids231c)}")
                _ok231c = True
                _why231c = ""
                if _unacc231c:
                    _ok231c, _why231c = self._m231c_authorized_shrink(
                        _unacc231c, _l1_ids231c)
                if not _ok231c:
                    # ★493.367 刀1：分区隔离降级——只跳 L1，L2/L3+主盘照常写
                    self._m231c_l1_guard_blocked = {
                        "unacc": len(_unacc231c), "missing": len(_miss231c),
                        "guard": len(_guard231c), "why": _why231c,
                        "at": time.time(),
                    }
                    self._log(LogLevel.ERROR,
                              f"[493.231C r3.5] L1快照拒绝缩水: 缺 {len(_miss231c)}/"
                              f"{len(_guard231c)}（{_why231c}）；已降级：L1 分区跳过，"
                              f"L2/L3 继续落盘（unacc={len(_unacc231c)}）")
                    self._m316_note_reject(_unacc231c, len(_guard231c), len(_l1_ids231c))
                    _m364_guard_blocked_this = True
                    _ok231c = True
                if _unacc231c:
                    self._m231c_pending_auth = {"missing": _unacc231c,
                                                "l1_ids": set(_l1_ids231c)}
                self._log(LogLevel.INFO,
                          f"[493.231C r3.3] 授权缩容放行: 缺{len(_miss231c)}/"
                          f"{len(_guard231c)} -> {len(_l1_ids231c)}, nonce="
                          f"{getattr(self, '_m231c_auth_nonce', '')}")
        except Exception as _e231c3:
            self._log(LogLevel.ERROR,
                      f"[493.231C r3.1] L1缩水守卫异常，拒绝保存: {type(_e231c3).__name__}")
            self._m316_note_reject()
            return False
        if (isinstance(getattr(self, "_m231c_l1_guard_blocked", None), dict)
                and not _m364_guard_blocked_this):
            self._m231c_l1_guard_blocked = None
            self._m368_write_manifest(False)
            self._log(LogLevel.INFO, "[493.231C r3.5] L1守卫恢复：恢复正常写入")
        # ★493.190B：把本次保存视图挂在池上，save_l1/sidecar/对账 复用（TTL 10s）
        try:
            self.node_pool._m190_save_view = saved_nodes
            self.node_pool._m190_save_view_ts = time.time()
        except Exception as _v190:
            silent_exc(_v190, where="PulseSnapshot._save_locked[190B view]", level="debug")
        # ★493.190A：保存视图诊断（停框首验 grep：与首存缺口对照）
        try:
            _l1_n190 = sum(1 for _n in saved_nodes
                           if str(getattr(_n, "evol_level", "")) == "L1")
            self._log(LogLevel.DEBUG,
                      f"[493.190A] 保存视图 L1={_l1_n190} 总={len(saved_nodes)}")
            # ★493.196B-3：过滤前后六字段（与 190A 八字段并存，承接可见性）
            try:
                _eph196 = sum(1 for _n in all_nodes if getattr(_n, "ephemeral", False))
                _l1_all196 = sum(1 for _n in all_nodes
                                 if str(getattr(_n, "evol_level", "")).upper() == "L1")
                self._log(LogLevel.INFO,
                          f"[493.198] all={len(all_nodes)} saved={len(saved_nodes)} "
                          f"eph={_eph196} l1_all={_l1_all196} l1_saved={_l1_n190} "
                          f"startup={getattr(self, '_m196_startup_phase', 'ready')}")
            except Exception as _e198:
                silent_exc(_e198, where="PulseSnapshot._save_locked[198B-3]", level="debug")
        except Exception as _e190:
            silent_exc(_e190, where="PulseSnapshot._save_locked[190A]", level="debug")
        # ★493.189C：把「获取节点（含冷召回/物化）」计入保存耗时
        self._m189_get_sec = time.time() - start_time
        # ★493.231C：保存前 checksum 自愈（value 被改写但未调 _update_checksum 时）
        _heal231c = 0
        try:
            for _n231c in saved_nodes:
                _lv231c = str(getattr(_n231c, "evol_level", "L1") or "L1")
                _exp231c = hashlib.sha256(
                    f"{getattr(_n231c, 'node_id', '')}:{getattr(_n231c, 'value', '')}:"
                    f"{_lv231c}:{getattr(_n231c, 'importance', 'C')}:"
                    f"{getattr(_n231c, 'version', 1)}".encode()).hexdigest()[:16]
                if _exp231c != str(getattr(_n231c, "checksum", "") or ""):
                    _n231c.checksum = _exp231c
                    _heal231c += 1
        except Exception as _e231c:
            silent_exc(_e231c, where="PulseSnapshot._save_locked[493.231C]", level="debug")
        if _heal231c:
            self._log(LogLevel.INFO, f"[493.231C] checksum自愈={_heal231c}")
        else:
            self._log(LogLevel.DEBUG, "[493.231C] checksum自愈=0")
        # 计算当前节点列表的校验和
        current_checksum = self._compute_node_list_checksum(saved_nodes)

        # 无变更时跳过
        if self._last_saved_checksum and current_checksum == self._last_saved_checksum:
            elapsed = time.time() - start_time
            seconds_since_last_save = time.time() - self._last_save_time if self._last_save_time > 0 else 0
            if seconds_since_last_save < 5:
                self._log(LogLevel.DEBUG,
                          f"快照无变更，距离上次保存仅{seconds_since_last_save:.1f}秒，跳过")
            else:
                self._log(LogLevel.INFO,
                          f"快照无变更，跳过保存 (总{len(saved_nodes)}节点, "
                          f"距上次保存{seconds_since_last_save:.0f}秒) "
                          f"耗时 {elapsed:.2f}s")
            return True

        # ★v29/14.44：写盘节流——距上次实际写盘 < 最小间隔且非强制 → 延迟写盘。
        #   内存 node_pool 始终持有最新数据，延迟写盘不丢数据；下次触发时 checksum 已变会继续。
        #   仅对「变更节点数小」的常规增量生效；全量保存（10分钟周期）不节流，保证周期落盘。
        #   ★第159批 刀4 D-4：节流命中不再返回 True（否则调用方误判「已保存」），
        #     改为返回 SAVE_THROTTLED 并置 _pending_flush=True，调用方可据标志区分「待刷新」。
        #     force_full（退出/强制）恒走真实写盘，不受节流影响。
        if (time.time() - self._last_write_time < self.INCREMENTAL_MIN_INTERVAL
                and self._last_write_time > 0
                and not force_full):
            elapsed = time.time() - start_time
            self._pending_flush = True
            # ★493.183C：节流 ≠ 不落盘 —— 变更节点追加进 WAL 并 fsync
            # ★493.185B-2：追加成功后同步基线，杜绝同一批节点被反复追加
            try:
                _n_wal, _written_map = self._m183_append_wal(saved_nodes)
                if _written_map:
                    if self._last_saved_nodes_map is None:
                        self._last_saved_nodes_map = {}
                    for _nid, _ck in _written_map.items():
                        self._last_saved_nodes_map[_nid] = _ck
                    self._log(LogLevel.DEBUG,
                              f"[493.185B-2] WAL 追加 {_n_wal} 行，基线已更新 {len(_written_map)} 个")
            except Exception as _we:
                self._log(LogLevel.WARNING,
                          f"[493.183C] WAL 追加失败（不影响节流语义）: "
                          f"{type(_we).__name__}: {_we}")
            self._log(LogLevel.DEBUG,
                      f"快照写盘节流：距上次写盘{time.time()-self._last_write_time:.1f}s"
                      f"<{self.INCREMENTAL_MIN_INTERVAL}s，延迟落盘（内存持有最新数据，pending_flush=True）")
            return self.SAVE_THROTTLED

        # ★P0-4新增：判断使用增量还是全量模式（D4：改用类级常量 FULL_SAVE_INTERVAL / INCREMENTAL_MAX_NODES）
        _now = time.time()
        # ★v24.0快照保护：如果当前内存节点数远少于上次保存的节点数，
        # 说明可能发生了意外丢失。此时不覆盖主快照，而是将本次保存写入带时间戳的备份。
        _last_saved_count = getattr(self, '_last_save_nodes', 0)
        if _last_saved_count > 0 and len(saved_nodes) < _last_saved_count * 0.5:
            self._log(LogLevel.WARNING,
                     f"快照保护：当前内存节点({len(saved_nodes)})远少于上次保存({_last_saved_count})，"
                     f"本次不覆盖主快照，改为写入保护备份。")
            _protected_path = self.snapshot_path + f".protected_{int(time.time())}.bak"
            try:
                snapshot = self._build_full_snapshot(saved_nodes, current_checksum)
                safe_write_json(_protected_path, snapshot, indent=2)
                self._last_saved_checksum = current_checksum
                self._update_saved_nodes_map(saved_nodes, saved_by="jsonl")   # 保护备份(JSON)
                self._last_save_time = time.time()
                self._last_save_nodes = len(saved_nodes)
                self._pending_flush = False
                return True
            except Exception as _e:
                self._log(LogLevel.ERROR, f"保护快照写入失败: {_e}")
                return False
        # ===== 快照保护结束 =====
        # 计算变更节点数量（复用筛选结果避免双重遍历）
        _changed_nodes_preview, _ = self._get_changed_nodes(saved_nodes)
        _changed_count = len(_changed_nodes_preview)
        _seconds_since_full = _now - self._last_full_save_time if hasattr(self, '_last_full_save_time') else self._m67_full_save_interval() + 1

        # ★P0-1修复(2026-09-03)：退出时强制全量保存。
        # 增量保存需读全文件+解析+构建索引+写回，8700节点下比全量慢10倍以上(170s vs 9s)，
        # 退出时距上次全量保存近会触发增量导致90s超时。force_full直接走全量。
        if force_full:
            _use_incremental = False
        else:
            _m67_ok196, _m67_reason196 = _m67_incremental_supported(self.snapshot_path)
            if not _m67_ok196:
                try:
                    if _M196_LAST_M67_SKIP_STATE[0] != _m67_reason196:
                        _M196_LAST_M67_SKIP_STATE[0] = _m67_reason196
                        self._log(
                            LogLevel.INFO,
                            f"[493.196A] m67 增量日志不可用: "
                            f"skip_reason={_m67_reason196}"
                            "（已退役，不复活 JSON backup）")
                except Exception as _e196s:
                    silent_exc(_e196s, where="PulseSnapshot._save_locked[196A]", level="debug")
            _use_incremental = (
                _seconds_since_full < self._m67_full_save_interval()
                and _changed_count <= self._m67_incremental_max_nodes()
                and _m67_ok196
            )

        if _use_incremental:
            # ===== 增量保存模式 =====
            # ★第67批 T2：优先走真正的增量日志（jsonl 追加，O(变更数)）；
            #   未开启或写入失败 → 回退既有 _incremental_save，零回归。
            if self._m67_incremental_log_enabled():
                _success = self._m67_incremental_log_save(
                    saved_nodes, current_checksum, start_time)
                if not _success:
                    _success = self._incremental_save(
                        saved_nodes, current_checksum, start_time)
            else:
                _success = self._incremental_save(saved_nodes, current_checksum, start_time)
        else:
            # ===== 全量保存模式 =====
            # ★第81批补2 T2：改走统一全量检查点（JSON+Parquet 物化成功后才清空增量日志）
            _success = self._m67_full_checkpoint(saved_nodes, current_checksum, start_time)
            if _success:
                self._last_full_save_time = _now
        if _success:
            # ★480 刀13：主快照成功 ⇒ 同步落一份元状态小文件。
            #   失败**不影响**主流程（元状态丢一次不等于快照坏），但会留痕。
            self._m480_save_meta_state()
            # ★v24.0同步：主快照保存成功后同步保存L1独立快照
            if getattr(self, "_m231c_l1_guard_blocked", None):
                self._log(LogLevel.ERROR,
                          "[493.231C r3.5] L1 分区跳过（守卫降级中），保留旧 L1，"
                          "L2/L3 与主快照已继续落盘")
            else:
                _l1_ok231c = True
                try:
                    _l1_ok231c = bool(self.save_l1())
                except Exception as _e:
                    self._log(LogLevel.WARNING, f"L1快照同步保存失败: {_e}")
                    _l1_ok231c = False
                if not _l1_ok231c:
                    self._log(LogLevel.ERROR,
                              "[493.231C r3.3] L1快照同步保存失败，主保存返回 False（授权不消费）")
                    return False
                if getattr(self, "_m231c_pending_auth", None):
                    _pa = self._m231c_pending_auth
                    self._m231c_consume_auth(_pa.get("l1_ids") or set())
                else:
                    self._m231c_l1_guard_ids = self._m231c_guard_ids_after_save(saved_nodes)
                    self._m295_try_consume_auth(self._m231c_l1_guard_ids)
            # ★阶段A：启用 Parquet 快照时，仅在全量保存成功后额外写 Parquet（失败不影响主流程）。
            # ★v30.0修复：增量保存不再触发 Parquet 写入，避免每60秒一次的全量重写导致
            #   data/knowledge/parquet 文件无限膨胀。Parquet 作为「全量列式副本」，
            #   只跟随全量节奏（约10分钟一次）刷新，与 JSON 主快照的轮转机制对齐。
            # ★第81批补2 T2：Parquet 刷新已移入 _m67_full_checkpoint（JSON 成功后按
            #   self._use_parquet 判定写入并据返回值决定清空增量日志），此处不再重复刷。
            # ★第159批 刀4 D-4：真实写盘成功 → 清除节流挂起标志。
            self._pending_flush = False
            self._m368_write_manifest(bool(getattr(self, "_m231c_l1_guard_blocked", None)))
            self._m316_on_save_success()

        return _success

    def _build_full_snapshot(self, saved_nodes: list, current_checksum: str) -> dict[str, Any]:
        l2_l3_nodes = [n for n in saved_nodes if n.evol_level in (PulseNode.EVOL_L2, PulseNode.EVOL_L3)]
        l1_nodes = [n for n in saved_nodes if n.evol_level == PulseNode.EVOL_L1]
        freq_index = {}
        if self.resonance_engine:
            freq_index = {
                "freq_keys": self.resonance_engine.get_freq_index_keys(),
                "space_keys": self.resonance_engine.get_space_index_keys(),
            }
        hebbian_weights = {}
        if self.hebbian_learner:
            hebbian_weights = {
                "total_cooccurrences": getattr(self.hebbian_learner, '_total_cooccurrences', 0),
                "connection_count": len(getattr(self.hebbian_learner, '_connections', {})),
            }
        snapshot = {
            "version": "v9.5",
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "total_nodes_all": len(saved_nodes),
            "l2_l3_count": len(l2_l3_nodes),
            "l1_saved_count": len(l1_nodes),
            "save_mode": "protected",
            "node_count_at_save": len(saved_nodes),
            "nodes": [node.to_dict() for node in saved_nodes],
            "node_list_checksum": current_checksum,
            "freq_index": freq_index,
            "hebbian_weights": hebbian_weights,
            "inference_cache": self.inference_cache,
            "extra_state": self._extra_state,
        }
        # ★阶段B'：冷存储启用时，快照只记录被驱逐的 node_id 清单（不存冷节点全文，B8 硬约束）
        if (self.node_pool is not None
                and getattr(self.node_pool, 'is_cold_storage_enabled', lambda: False)()):
            _evicted = sorted(getattr(self.node_pool, '_cold_evicted', set()))
            snapshot["evicted_node_ids"] = _evicted
        return snapshot

    def _get_changed_nodes(self, saved_nodes: list) -> tuple[list, set]:
        """
        ★v23.0新增：筛选自上次保存后发生变更的节点。
        
        Returns:
            (变更节点列表, 当前节点ID集合)
        """
        if not self._last_saved_nodes_map:
            # 无历史记录，全部视为变更
            return saved_nodes, {n.node_id for n in saved_nodes}

        _changed = []
        for _node in saved_nodes:
            _node_id = _node.node_id
            _current_checksum = getattr(_node, 'checksum', '')
            _saved_checksum = self._last_saved_nodes_map.get(_node_id, '')
            # ★493.298 刀2：边变更（edges_dirty）即使 checksum 未变也必须进变更列表
            if _current_checksum != _saved_checksum or getattr(_node, "edges_dirty", False):
                _changed.append(_node)

        _current_ids = {n.node_id for n in saved_nodes}
        return _changed, _current_ids

    def _incremental_save(self, saved_nodes: list, current_checksum: str, start_time: float) -> bool:
        """
        ★P0-4新增：增量保存——将变更节点合并到已有快照。
        """
        self._log(LogLevel.DEBUG, "开始增量保存...")

        try:
            # 加载已有快照
            _existing = safe_read_json(self.snapshot_path, default={})
        except (ValueError, OSError):
            # 加载失败，降级为全量
            self._log(LogLevel.WARNING, "增量保存加载失败，降级为全量")
            return self._full_save(saved_nodes, current_checksum, start_time)

        # ★v23.0优化：先筛选变更节点，减少不必要的序列化
        _changed_nodes, _current_ids = self._get_changed_nodes(saved_nodes)
        # 构建节点ID→索引映射
        _existing_nodes = _existing.get("nodes", [])
        _existing_map = {n.get("node_id", ""): i for i, n in enumerate(_existing_nodes)}
        # ★F1 零更新前置校验：若无任何内容变更，且无节点增删（内存集合 == 磁盘集合），
        #   直接跳过写盘，避免无意义的读文件 + 构建映射 + 原子写 IO。
        #   注意：save() 顶部的 checksum 已拦截绝大多数无变更场景，此处为增量路径的
        #   最后一道防御，防止「checksum 相同但 _last_saved_nodes_map 与磁盘不同步」时
        #   仍执行一次空写。
        _disk_ids = {n.get("node_id", "") for n in _existing_nodes}
        if not _changed_nodes and _current_ids == _disk_ids:
            self._log(LogLevel.DEBUG,
                      "增量保存检测到零变更，跳过写盘（防御性校验）")
            self._last_saved_checksum = current_checksum
            self._last_save_time = time.time()
            self._last_save_nodes = len(saved_nodes)
            return True

        # 合并变更节点（只序列化变更的节点）
        _merged_count = 0
        _new_count = 0
        for _node in _changed_nodes:
            _node_dict = _node.to_dict()
            _node_id = _node.node_id

            if _node_id in _existing_map:
                # 已存在：更新
                _idx = _existing_map[_node_id]
                _existing_nodes[_idx] = _node_dict
                _merged_count += 1
            else:
                # 新增节点
                _existing_nodes.append(_node_dict)
                _new_count += 1

        # 删除已淘汰的节点（使用已计算的当前ID集合）
        _existing_nodes = [n for n in _existing_nodes if n.get("node_id", "") in _current_ids]

        # 更新快照元信息
        _l2_l3 = [n for n in saved_nodes if n.evol_level in (PulseNode.EVOL_L2, PulseNode.EVOL_L3)]
        _l1 = [n for n in saved_nodes if n.evol_level == PulseNode.EVOL_L1]

        _existing["total_nodes_all"] = len(saved_nodes)
        _existing["l2_l3_count"] = len(_l2_l3)
        _existing["l1_saved_count"] = len(_l1)
        _existing["save_mode"] = "incremental"
        _existing["node_count_at_save"] = len(saved_nodes)
        _existing["node_list_checksum"] = current_checksum
        _existing["created_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        _existing["nodes"] = _existing_nodes

        try:
            # ★v29：增量保存用紧凑模式 + 不轮转（省去 209MB 文件 rename+重写两次）
            self._atomic_write_with_rotation(_existing, compact=True, rotate=False)
        except Exception as e:
            self._log(LogLevel.ERROR, f"增量保存失败: {e}")
            return False

        # 更新状态
        self._last_saved_checksum = current_checksum
        self._update_saved_nodes_map(saved_nodes, saved_by="incremental")
        self._last_write_time = time.time()  # ★v29/14.44：记录实际写盘时间

        elapsed = time.time() - start_time
        self._last_save_time = time.time()
        self._last_save_nodes = len(saved_nodes)
        self._total_saves += 1

        self._log(LogLevel.INFO,
                  f"增量保存完成: {len(saved_nodes)}节点 (更新{_merged_count}个, 新增{_new_count}个) "
                  f"耗时 {elapsed:.2f}s")
        return True

    def _full_save(self, saved_nodes: list, current_checksum: str, start_time: float,
                   emit_log: bool = True) -> bool:
        """
        ★P0-4重构：全量保存逻辑从原save()方法提取。
        """
        self._log(LogLevel.INFO, "开始全量保存...")

        l2_l3_nodes = [n for n in saved_nodes if n.evol_level in (PulseNode.EVOL_L2, PulseNode.EVOL_L3)]
        l1_nodes = [n for n in saved_nodes if n.evol_level == PulseNode.EVOL_L1]

        freq_index = {}
        if self.resonance_engine:
            freq_index = {
                "freq_keys": self.resonance_engine.get_freq_index_keys(),
                "space_keys": self.resonance_engine.get_space_index_keys(),
            }

        hebbian_weights = {}
        if self.hebbian_learner:
            hebbian_weights = {
                "total_cooccurrences": getattr(self.hebbian_learner, '_total_cooccurrences', 0),
                "connection_count": len(getattr(self.hebbian_learner, '_connections', {})),
            }

        snapshot = {
            "version": "v9.5",
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "total_nodes_all": len(saved_nodes),
            "l2_l3_count": len(l2_l3_nodes),
            "l1_saved_count": len(l1_nodes),
            "save_mode": "full",
            "node_count_at_save": len(saved_nodes),
            "node_list_checksum": current_checksum,
            "freq_index": freq_index,
            "hebbian_weights": hebbian_weights,
            "inference_cache": self.inference_cache,
            "extra_state": self._extra_state,
        }

        _t_json0 = time.time()
        try:
            # ★v29：全量保存同样用紧凑模式（保留轮转备份，兼容旧版加载）
            # ★第67批 T1：分批流式写（默认开，SNAPSHOT_BATCH_SIZE > 0）——
            #   逐批 to_dict 直接写文件，避免一次性构建 1.2 万节点的超大列表。
            #   关闭流式（<= 0）时回退为「整体构建 nodes + 原子写」，行为与改造前一致。
            # ★第68批 T1：JSON 降级为**可选**兼容备份（SNAPSHOT_SAVE_JSON_BACKUP）。
            #   默认 True 保持双写（安全兜底）；置 False 则只写 Parquet 主存储。
            if self._m68_json_backup_enabled():
                if self._m67_batch_size() > 0:
                    self._m67_write_snapshot_streaming(snapshot, saved_nodes)
                else:
                    snapshot["nodes"] = [_n.to_dict() for _n in saved_nodes]
                    self._atomic_write_with_rotation(snapshot, compact=True, rotate=True)
            else:
                self._log(LogLevel.INFO,
                          "[第68批] JSON 兼容备份已关闭，仅写 Parquet 主存储")
        except Exception as e:
            self._log(LogLevel.ERROR, f"全量保存失败: {type(e).__name__}: {e}")
            return False
        # ★425刀1：JSON 写盘单列计时。全量 13~24s 里这一步占大头（757MB 实测 11.29s），
        #   不做分解就只能看到「全量慢」而定位不到是谁慢。
        self._m425_last_json_write_sec = time.time() - _t_json0
        # ★493.473 WP3 D8：JSON 备份（仅最近一份本批生成、单份≤64MB、原子写，失败不影响主保存）
        if self._m68_json_backup_enabled():
            try:
                self._m49473_save_json_backup(snapshot, saved_nodes)
            except Exception as _m49473_bk_e:
                silent_exc(_m49473_bk_e, where="PulseSnapshot._full_save.m49473_backup",
                           level="warning")

        # 更新状态
        self._last_saved_checksum = current_checksum
        self._update_saved_nodes_map(saved_nodes, saved_by="parquet")
        self._last_write_time = time.time()  # ★v29/14.44：记录实际写盘时间

        elapsed = time.time() - start_time
        self._last_save_time = time.time()
        self._last_save_nodes = len(saved_nodes)
        self._total_saves += 1

        if emit_log:
            _lp368 = ("全量保存(降级:L1跳过): " if getattr(self, "_m231c_l1_guard_blocked", None)
                      else "全量保存完成: ")
            self._log(LogLevel.INFO,
                      _lp368 + f"{len(saved_nodes)}个节点 "
                      f"(L1={len(l1_nodes)}, L2/L3={len(l2_l3_nodes)}) "
                      f"耗时 {elapsed:.2f}s (其中 JSON 写 "
                      f"{getattr(self, '_m425_last_json_write_sec', 0.0):.2f}s / "
                      f"获取={getattr(self, '_m189_get_sec', 0.0):.2f}s)")
        # ★PHASE13-P1-3（2026-09-07）：快照保存超时告警。
        #   15小时运行实测：正常 12~416s，但 03:14:41 出现过一次 **921.17s**
        #   （约 15.4 分钟），是正常值的 2~6 倍，事后自行恢复、未再复现。
        #   该次异常与「03:09 队列深度冲到 1566」时间上强相关 —— 大概率是
        #   队列堆积 + 锁竞争拖慢写盘，而非快照逻辑本身有缺陷。
        #   此前这种情况只在 INFO 里留一行耗时，没人会去翻；超过阈值必须升
        #   级为 WARNING，让「数据持久化变慢」这件事自己跳出来。
        _warn_threshold = _snapshot_slow_threshold()
        if elapsed >= _warn_threshold:
            self._log(LogLevel.WARNING,
                      f"[快照超时] 全量保存耗时 {elapsed:.2f}s，超过告警阈值 "
                      f"{_warn_threshold}s（{len(saved_nodes)}个节点）。"
                      f"可能原因：脉冲队列积压 / 锁竞争 / 磁盘IO拥塞。"
                      f"建议检查同期队列深度与锁等待指标。")
        # ★第68批 T1：保存后校验 Parquet 主存储完整性（各分片总行数）
        _pq_rows = self._m68_verify_parquet()
        if _pq_rows >= 0:
            self._log(LogLevel.INFO, f"[第68批] Parquet 主存储校验: {_pq_rows} 行")
        return True

    # ===== ★主线第67批 T1/P0：异步保存 + 分批流式序列化（止血核心） =====

    def _m67_async_save_enabled(self) -> bool:
        """★T1：异步保存开关（默认开）。关闭 → 完全走同步路径，行为与改造前一致。"""
        try:
            import config as _cfg67
            return bool(getattr(_cfg67, "SNAPSHOT_ASYNC_SAVE", True))
        except Exception as e:
            silent_exc(e, where="nucleus.mnemosyne.PulseSnapshot::_m67_async_save_enabled L744", level="debug")
            return True

    def _m67_batch_size(self) -> int:
        """★T1：分批序列化的每批节点数。<=0 表示关闭流式写，回退原整体 dump 路径。"""
        try:
            import config as _cfg67
            return int(getattr(_cfg67, "SNAPSHOT_BATCH_SIZE", 1000))
        except Exception as e:
            silent_exc(e, where="nucleus.mnemosyne.PulseSnapshot::_m67_batch_size L752", level="debug")
            return 1000

    def _m67_full_save_interval(self) -> int:
        """★T1：全量保存间隔（秒）。读 config.SNAPSHOT_FULL_SAVE_INTERVAL，默认回退类级常量 600。"""
        try:
            import config as _cfg67
            return int(getattr(_cfg67, "SNAPSHOT_FULL_SAVE_INTERVAL", self.FULL_SAVE_INTERVAL))
        except Exception as _e169:
            silent_exc(_e169, where="nucleus/mnemosyne/PulseSnapshot.py::_m67_full_save_interval.805", level="debug")
            return self.FULL_SAVE_INTERVAL

    def _m67_incremental_max_nodes(self) -> int:
        """★T1：增量保存最大变更节点数。读 config.SNAPSHOT_INCREMENTAL_MAX_NODES，默认回退类级常量 50。"""
        try:
            import config as _cfg67
            return int(getattr(_cfg67, "SNAPSHOT_INCREMENTAL_MAX_NODES", self.INCREMENTAL_MAX_NODES))
        except Exception as _e169:
            silent_exc(_e169, where="nucleus/mnemosyne/PulseSnapshot.py::_m67_incremental_max_nodes.813", level="debug")
            return self.INCREMENTAL_MAX_NODES

    def _save_async(self) -> bool:
        """★T1：把保存提交到后台线程并立即返回，不阻塞调用方。
        ★主线第78批 T4：合并触发（coalesce）——保存进行中若再有触发，不直接丢弃，
        而是置 _m67_pending_save 标记；当前保存结束后据该标记补一次保存，
        保证「不丢数据」且「最多 1 个保存线程」（避免线程堆积 / 触发堆积恶性循环）。
        线程内异常只记 ERROR，绝不影响框架其它部分运行。"""
        if getattr(self, "_m67_is_saving", False):
            # ★第80批 T3：in-flight 卡死检测（watchdog）。
            #   若上一次保存已持续超过阈值（取 SNAPSHOT_SAVE_TIMEOUT 与 2×全量间隔的较大者），
            #   视为保存卡死（如磁盘 IO 阻塞），强制重置标记 + ERROR + snapshot_stalled 告警，
            #   允许本次启动新保存，避免快照永久不更新。
            _stall_to = 1800.0
            try:
                import config as _c80
                _stall_to = float(getattr(_c80, "SNAPSHOT_SAVE_TIMEOUT", 1800) or 1800)
                _full_int = float(getattr(_c80, "SNAPSHOT_FULL_SAVE_INTERVAL", 3600) or 3600)
                _stall_to = max(_stall_to, 2 * _full_int)
            except Exception as e:
                silent_exc(e, "nucleus/mnemosyne/PulseSnapshot.py:786", level="warning")
            _stuck = time.time() - getattr(self, "_m67_save_start_time", 0)
            if _stuck > _stall_to:
                self._log(LogLevel.ERROR,
                          f"[第80批 T3] 快照保存卡死检测：in-flight 已 {_stuck:.0f}s（阈值 {_stall_to:.0f}s），"
                          f"强制重置并启动新保存（告警 snapshot_stalled）")
                self._m67_is_saving = False
                self._m67_pending_save = False
            else:
                self._m67_pending_save = True
                self._log(LogLevel.DEBUG,
                          "[第67批] 已有快照保存进行中，本次触发合并为待保存（不丢数据，避免堆积）")
                return True
        import threading as _th67
        self._m67_is_saving = True
        self._m67_pending_save = False
        _t0 = time.time()
        self._m67_save_start_time = _t0  # ★第80批 T3：记录保存起始时间，供入口 watchdog 检测卡死

        def _run():
            try:
                self._save_sync(force_full=False)
            except Exception as _e:
                self._log(LogLevel.ERROR,
                          f"[第67批] 异步快照保存异常: {type(_e).__name__}: {_e}")
            finally:
                self._m67_is_saving = False
                # ★主线第78批 T4：合并触发——若保存期间又有触发，补一次保存（最多再 1 个线程）。
                #   仅当此时标记存在才补，且补前清标记，避免与并发触发的重复。
                if getattr(self, "_m67_pending_save", False):
                    self._m67_pending_save = False
                    try:
                        self._save_async()
                    except Exception as _e2:
                        self._log(LogLevel.ERROR,
                                  f"[第67批] 合并触发快照保存失败: {type(_e2).__name__}: {_e2}")
                _el = time.time() - _t0
                try:
                    import config as _c67
                    _to = float(getattr(_c67, "SNAPSHOT_SAVE_TIMEOUT", 1800) or 1800)
                except Exception as _e_to:
                    # ★493.129 P1-26：超时配置读失败可见，标默认来源
                    silent_exc(_e_to, where="PulseSnapshot::save_timeout 493129 P1", level="warning")
                    self._save_timeout_source = "default"
                    _to = 1800.0
                if _el >= _to:
                    # ★超时只告警不中断：中断正在写的快照会导致数据丢失。
                    self._log(LogLevel.WARNING,
                              f"[第67批] 异步快照保存耗时 {_el:.1f}s 超过阈值 {_to:.0f}s"
                              f"（仅告警，不中断写入以免丢数据）")

        _th67.Thread(target=_run, name="SnapshotAsyncSave67", daemon=True).start()
        return True

    def _m67_write_snapshot_streaming(self, meta: dict, saved_nodes: list) -> None:
        """★T1：分批流式写快照。
        不再一次性构建 [node.to_dict() for node in saved_nodes] 超大列表，
        而是逐批 to_dict 并直接写入文件句柄，显著降低内存峰值。
        ★双缓冲语义：每个节点的 dict 在生成的那一刻即为当时快照，
          此后节点对象被修改不影响已写入的内容，因此保存期间节点池可继续读写。
        落盘仍沿用「tempfile + os.replace」原子替换，并保留轮转备份。"""
        snapshot_dir = os.path.dirname(self.snapshot_path)
        if snapshot_dir and not os.path.exists(snapshot_dir):
            os.makedirs(snapshot_dir, exist_ok=True)

        if os.path.exists(self.snapshot_path):
            _bak = f"{self.snapshot_path}.{time.strftime('%Y%m%d_%H%M%S')}.bak"
            try:
                os.rename(self.snapshot_path, _bak)
            except Exception as _e:
                self._log(LogLevel.WARNING,
                          f"快照轮转备份失败(无回退副本): {type(_e).__name__}: {_e}")

        tmp_fd, tmp_path = tempfile.mkstemp(suffix=".json", prefix="snapshot_",
                                            dir=snapshot_dir or ".")
        try:
            with os.fdopen(tmp_fd, "w", encoding="utf-8") as f:
                f.write("{")
                _first = True
                for _k, _v in meta.items():
                    if not _first:
                        f.write(",")
                    f.write(json.dumps(_k, ensure_ascii=False))
                    f.write(":")
                    f.write(json.dumps(_v, ensure_ascii=False))
                    _first = False
                f.write(',"nodes":[')
                _bs = self._m67_batch_size()
                _n = len(saved_nodes)
                for _i in range(0, _n, _bs):
                    _batch = saved_nodes[_i:_i + _bs]
                    for _j, _node in enumerate(_batch):
                        if _i + _j > 0:
                            f.write(",")
                        f.write(json.dumps(_node.to_dict(), ensure_ascii=False))
                    del _batch
                f.write("]}")
                f.flush()
                os.fsync(f.fileno())
            # ★338刀1：**替换前先废索引**。新主档的字节布局与旧索引偏移毫无关系，
            #   留着它就会拿旧偏移读新文件（静默读到错节点）。宁可下次多扫一次。
            #   顺序必须是先 invalidate 再 replace：反过来会出现「已换档、索引还在」
            #   的窗口期，而这段时间恰是别的线程可能来 open 的时刻。
            snapshot_index.invalidate(self.snapshot_path, "流式全量重写前失效")
            # ★第80批 T4：纯 os.replace 原子覆盖（Windows 可直接覆盖已存在目标，
            #   前置 os.remove 冗余且目标被锁时会抛错；原子替换保证崩溃窗口最小）。
            os.replace(tmp_path, self.snapshot_path)
        except Exception:
            # ★第80批 T4：写失败保留 tmp 副本供恢复（不再无条件删除），
            #   重命名为带时间戳 .failed 副本，便于崩溃后人工/自动恢复。
            try:
                if os.path.exists(tmp_path):
                    _failed = f"{tmp_path}.failed_{time.strftime('%Y%m%d_%H%M%S')}"
                    os.rename(tmp_path, _failed)
                    self._log(LogLevel.ERROR, f"[第80批 T4] 快照写入失败，保留临时副本供恢复: {_failed}")
            except Exception as e:
                silent_exc(e, "nucleus/mnemosyne/PulseSnapshot.py:894", level="warning")
            raise
        self._cleanup_old_backups()

    # ===== ★主线第67批 T2/P0：真正的增量保存（jsonl 增量日志） =====

    def _m67_incremental_log_enabled(self) -> bool:
        """★T2：增量日志开关（默认开）。关闭 → 回退既有 _incremental_save。"""
        try:
            import config as _cfg67
            return bool(getattr(_cfg67, "SNAPSHOT_USE_INCREMENTAL_LOG", True))
        except Exception as e:
            silent_exc(e, where="nucleus.mnemosyne.PulseSnapshot::_m67_incremental_log_enabled L908", level="debug")
            return True

    def _m67_incremental_log_path(self) -> str:
        _d = os.path.dirname(self.snapshot_path) or "."
        return os.path.join(_d, "snapshot_incremental.jsonl")

    def _m67_incremental_log_max(self) -> int:
        try:
            import config as _cfg67
            return int(getattr(_cfg67, "SNAPSHOT_INCREMENTAL_LOG_MAX_LINES", 10000))
        except Exception as e:
            silent_exc(e, where="nucleus.mnemosyne.PulseSnapshot::_m67_incremental_log_max L919", level="debug")
            return 10000

    def _m67_incremental_delete_ratio_max(self) -> float:
        """★第81批 T3：单轮删除占比熔断阈值（默认 0.5）。"""
        try:
            import config as _cfg67
            return float(getattr(_cfg67, "SNAPSHOT_INCREMENTAL_LOG_DELETE_RATIO_MAX", 0.5))
        except Exception as e:
            silent_exc(e, where="nucleus.mnemosyne.PulseSnapshot::_m67_incremental_delete_ratio_max L927", level="debug")
            return 0.5

    def _m67_incremental_delete_abs_max(self) -> int:
        """★D154 边界洞②：单轮删除绝对量硬上限（默认 500），与比例阈值构成双护栏。"""
        try:
            import config as _cfg67
            return int(getattr(_cfg67, "SNAPSHOT_INCREMENTAL_LOG_DELETE_ABS_MAX", 500))
        except Exception as e:
            silent_exc(e, where="nucleus.mnemosyne.PulseSnapshot::_m67_incremental_delete_abs_max L935", level="debug")
            return 500

    def _m67_incremental_log_lines(self) -> int:
        _p = self._m67_incremental_log_path()
        try:
            if not os.path.exists(_p):
                return 0
            _n = 0
            with open(_p, "r", encoding="utf-8", errors="replace") as f:
                for _l in f:
                    if _l.strip():
                        _n += 1
            return _n
        except Exception as e:
            silent_exc(e, where="nucleus.mnemosyne.PulseSnapshot::_m67_incremental_log_lines L949", level="debug")
            return 0

    def _m183_wal_path(self) -> str:
        """★493.185B-1：183 专用 WAL，不与 m67 的 snapshot_incremental.jsonl 混用。"""
        _root = os.path.dirname(self._m67_incremental_log_path()) or "."
        return os.path.join(_root, "snapshot_incremental_m183.jsonl")

    def _m183_clear_wal(self) -> None:
        """★493.234A：全量检查点成功后归档清零 m183 WAL（保留最近一份 .cleared.*）。

        ★493.473 WP4：开关开时同时归档主 WAL 与 .1（不直接删）；失败保留原文件+WARNING。
        """
        _path = self._m183_wal_path()
        if self._m49473_wal_rotated_on():
            _ts = time.strftime("%Y%m%d_%H%M%S")
            for _wp in (_path, _path + ".1"):
                if not os.path.exists(_wp):
                    continue
                try:
                    _n = sum(1 for _ in open(_wp, encoding="utf-8", errors="replace"))
                    _dst = _wp + f".cleared.{_ts}"
                    _i = 1
                    while os.path.exists(_dst):
                        _dst = f"{_wp}.cleared.{_ts}_{_i}"
                        _i += 1
                    os.rename(_wp, _dst)
                    self._log(LogLevel.INFO,
                              f"[493.473][WP4] m183 WAL 归档消费: {os.path.basename(_wp)} ({_n} 行) -> {os.path.basename(_dst)}")
                except Exception as _e4:
                    self._log(LogLevel.WARNING,
                              f"[493.473][WP4] WAL 归档失败（保留原文件）: {_wp}: {type(_e4).__name__}: {_e4}")
            return
        try:
            if os.path.exists(_path):
                _n = sum(1 for _ in open(_path, encoding="utf-8", errors="replace"))
                _ts = time.strftime("%H%M%S")
                _dst = _path + f".cleared.{_ts}"
                # 清理更旧的 .cleared.*，只留最近一份
                _base = os.path.basename(_path) + ".cleared."
                for _old in os.listdir(os.path.dirname(_path) or "."):
                    if _old.startswith(_base):
                        _op = os.path.join(os.path.dirname(_path) or ".", _old)
                        if _op != _dst:
                            try:
                                os.remove(_op)
                            except Exception as _rm_e:
                                silent_exc(_rm_e, where="PulseSnapshot._m183_clear_wal[清理旧]", level="debug")
                os.rename(_path, _dst)
                self._log(LogLevel.INFO,
                          f"[493.234A] m183 WAL 随全量检查点归档清零: {_n} 行")
        except Exception as _e:
            self._log(LogLevel.WARNING,
                      f"[493.234A] m183 WAL 归档清零失败（不崩溃）: {type(_e).__name__}: {_e}")

    def _m183_append_wal(self, saved_nodes: list):
        """★493.473 WP1：开关开时用 atomic_io 路径锁串行化追加/轮转。"""
        if not self._m49473_wal_rotated_on():
            return self._m49473_append_wal_impl(saved_nodes)
        try:
            from nucleus.data.atomic_io import lock_for as _m49473_lf
            with _m49473_lf(self._m183_wal_path()):
                return self._m49473_append_wal_impl(saved_nodes)
        except Exception as _e_wl:
            silent_exc(_e_wl, where="PulseSnapshot._m183_append_wal.lock", level="warning")
            return 0, {}

    def _m49473_append_wal_impl(self, saved_nodes: list):
        """★493.183C：把本轮变更节点追加进 WAL（JSONL）并 fsync。

        文件复用 _m183_wal_path()（★493.185B-1 起与 m67 分家）；格式自成一体，
        由 _m183_replay_wal 消费：
        {"op":"upsert","ts":float,"node_id":str,"checksum":str,"node":{...}}
        返回 (追加行数, {node_id: checksum})。
        """
        _changed, _current_ids = self._get_changed_nodes(saved_nodes)
        if not _changed:
            return 0, {}
        _path = self._m183_wal_path()
        _dir = os.path.dirname(_path) or "."
        os.makedirs(_dir, exist_ok=True)
        # ★493.185B-3：WAL 水位轮转（超 10MB 或 1 万行 → 改名 .1，只留一份）
        try:
            if os.path.exists(_path):
                _sz = os.path.getsize(_path)
                _lines = sum(1 for _ in open(_path, encoding="utf-8", errors="replace"))
                if _sz > self.INCREMENTAL_WAL_MAX_BYTES or _lines > self.INCREMENTAL_WAL_MAX_LINES:
                    _rot = _path + ".1"
                    if os.path.exists(_rot):
                        if self._m49473_wal_rotated_on():
                            _arch = _rot + ".archived." + time.strftime("%Y%m%d_%H%M%S")
                            _i = 1
                            while os.path.exists(_arch):
                                _arch = _rot + ".archived." + time.strftime("%Y%m%d_%H%M%S") + f"_{_i}"
                                _i += 1
                            os.rename(_rot, _arch)
                        else:
                            os.remove(_rot)
                    os.rename(_path, _rot)
                    self._log(LogLevel.WARNING,
                              f"[493.185B-3] WAL 超限轮转: {_sz}B/{_lines}行 → .1")
        except Exception as _rot_e:
            silent_exc(_rot_e, where="PulseSnapshot._m183_append_wal[185B-3轮转]", level="debug")
        _now = time.time()
        _n = 0
        _written = {}
        with open(_path, "a", encoding="utf-8") as _fh:
            for _node in _changed:
                try:
                    _line = json.dumps({
                        "op": "upsert",
                        "ts": _now,
                        "node_id": _node.node_id,
                        "checksum": getattr(_node, "checksum", ""),
                        "node": _node.to_dict(),
                    }, ensure_ascii=False, default=str)
                    _fh.write(_line + "\n")
                    _written[_node.node_id] = getattr(_node, "checksum", "")
                    _n += 1
                except Exception as _e:
                    silent_exc(_e, where="PulseSnapshot._m183_append_wal", level="debug")
            _fh.flush()
            os.fsync(_fh.fileno())
        self._log(LogLevel.INFO,
                  f"[493.183C] WAL 已追加 {_n} 行(fsync) → {os.path.basename(_path)}")
        return _n, _written

    def _m49473_json_backup_path(self) -> str:
        """★493.473 WP3 D8：本批生成的唯一 JSON 备份路径（不覆盖主快照/历史 .bak_m231*）。"""
        return str(self.snapshot_path) + ".m49473_json_bak"

    def _m49473_replace_backup(self, tmp_path: str, target_path: str) -> None:
        """★493.473补正 P1-1：流式备份临时文件原子替换（独立方法便于失败注入测试）。"""
        os.replace(tmp_path, target_path)

    def _m49473_save_json_backup(self, snapshot: dict, saved_nodes: list) -> bool:
        """★493.473补正 P1-1：流式写最近一份 JSON 备份（硬上限 64MB，超限中止删临时文件+WARNING）。

        不再先构建全量 nodes list 或整份 JSON 字符串；逐节点序列化写入同目录临时文件，
        超限立即中止、删临时文件、旧备份保持完整；成功后才原子替换目标备份。
        """
        _tmp_path = None
        try:
            try:
                import config as _c49473
                _max_mb = float(getattr(_c49473, "M49468_JSON_BACKUP_MAX_MB", 64) or 64)
            except Exception as _e_mb:
                silent_exc(_e_mb, where="PulseSnapshot._m49473_save_json_backup.max_mb", level="debug")
                _max_mb = 64.0
            _max_bytes = int(_max_mb * 1048576)
            _wp = self._m49473_json_backup_path()
            _meta = dict(snapshot) if isinstance(snapshot, dict) else {}
            _src_nodes = _meta.pop("nodes", None)
            if _src_nodes is None:
                _src_nodes = saved_nodes or []
            _dir = os.path.dirname(os.path.abspath(_wp)) or "."
            os.makedirs(_dir, exist_ok=True)
            from nucleus.data.atomic_io import lock_for as _m49473_lf
            with _m49473_lf(_wp):
                _fd, _tmp_path = tempfile.mkstemp(
                    prefix=os.path.basename(_wp) + ".", suffix=".tmp", dir=_dir)
                _total = 0

                def _write_chunk(_fh, _chunk: bytes) -> None:
                    nonlocal _total
                    if _total + len(_chunk) > _max_bytes:
                        raise _M49473BackupTooLarge()
                    _fh.write(_chunk)
                    _total += len(_chunk)

                try:
                    with os.fdopen(_fd, "wb") as _fh:
                        _write_chunk(_fh, b"{")
                        _first_meta = True
                        for _k, _v in _meta.items():
                            _piece = (b"," if not _first_meta else b"") + json.dumps(
                                _k, ensure_ascii=False).encode("utf-8") + b":" + json.dumps(
                                _v, ensure_ascii=False, default=str).encode("utf-8")
                            _write_chunk(_fh, _piece)
                            _first_meta = False
                        _write_chunk(_fh, (b"," if not _first_meta else b"") + b'"nodes":[')
                        _first_node = True
                        for _item in _src_nodes:
                            _nd = _item if isinstance(_item, dict) else _item.to_dict()
                            _piece = (b"," if not _first_node else b"") + json.dumps(
                                _nd, ensure_ascii=False, default=str).encode("utf-8")
                            _write_chunk(_fh, _piece)
                            _first_node = False
                        _write_chunk(_fh, b"]}")
                        _fh.flush()
                        os.fsync(_fh.fileno())
                except _M49473BackupTooLarge:
                    self._log(LogLevel.WARNING,
                              f"[493.473][WP3] JSON 备份超上限 {_max_mb:g}MB"
                              f"（已写 {_total}B），跳过备份（不写半文件）")
                    return False
                _last_err = None
                for _attempt in range(3):
                    try:
                        self._m49473_replace_backup(_tmp_path, _wp)
                        _tmp_path = None
                        _last_err = None
                        break
                    except OSError as _re:
                        _last_err = _re
                        silent_exc(_re, where="PulseSnapshot._m49473_replace_backup.retry",
                                   level="debug")
                        if _attempt < 2:
                            time.sleep(0.05 * (2 ** _attempt))
                if _tmp_path is not None:
                    self._log(LogLevel.WARNING,
                              f"[493.473][WP3] JSON 备份原子替换失败（旧备份保持/无半文件）: "
                              f"{type(_last_err).__name__ if _last_err else 'unknown'}: {_last_err}")
                    return False
                return True
        except Exception as _e:
            silent_exc(_e, where="PulseSnapshot._m49473_save_json_backup", level="warning")
            try:
                self._log(LogLevel.WARNING,
                          f"[493.473][WP3] JSON 备份写入异常（不影响主保存）: {type(_e).__name__}: {_e}")
            except Exception as _e_lg2:
                silent_exc(_e_lg2, where="PulseSnapshot._m49473_save_json_backup.log", level="debug")
            return False
        finally:
            if _tmp_path:
                try:
                    os.remove(_tmp_path)
                except FileNotFoundError as _nf:
                    silent_exc(_nf, where="PulseSnapshot._m49473_save_json_backup.cleanup",
                               level="debug")
                except Exception as _ce:
                    silent_exc(_ce, where="PulseSnapshot._m49473_save_json_backup.cleanup",
                               level="warning")

    def _m49473_handle_checksum_mismatch(self, data: dict, restored_nodes: list,
                                         expected_checksum: str,
                                         actual_checksum: str) -> bool:
        """★493.473 WP3：损坏副本 + JSON 备份自动恢复 + 无备份明确 WARNING。"""
        self._log(LogLevel.WARNING,
                  f"[493.473][WP3] 节点校验和不匹配: 预期{expected_checksum}, 实际{actual_checksum}"
                  f"（算法 v{CHECKSUM_ALGO_VERSION}）")
        _ts = time.strftime("%Y%m%d_%H%M%S")
        try:
            _cp = f"{self.snapshot_path}.corrupt.{_ts}"
            _i = 1
            while os.path.exists(_cp):
                _cp = f"{self.snapshot_path}.corrupt.{_ts}_{_i}"
                _i += 1
            try:
                if os.path.isfile(self.snapshot_path):
                    with open(self.snapshot_path, "rb") as _sf:
                        _raw = _sf.read()
                else:
                    _raw = json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")
                from nucleus.data.atomic_io import atomic_write_bytes as _m49473_awb2
                _wr = _m49473_awb2(_cp, _raw, fsync=True, explicit=True,
                                   component="PulseSnapshot._m49473_corrupt_copy")
                if getattr(_wr, "ok", False):
                    self._log(LogLevel.WARNING,
                              f"[493.473][WP3] 损坏副本已保存: {os.path.basename(_cp)}")
            except Exception as _ce:
                silent_exc(_ce, where="PulseSnapshot._m49473_handle_checksum_mismatch.copy",
                           level="warning")
        except Exception as _ce2:
            silent_exc(_ce2, where="PulseSnapshot._m49473_handle_checksum_mismatch.copy_outer",
                       level="warning")
        _bp = self._m49473_json_backup_path()
        if os.path.isfile(_bp):
            try:
                with open(_bp, encoding="utf-8") as _bf:
                    _bdata = json.load(_bf)
                _bnodes = []
                for _nd in (_bdata.get("nodes") or []):
                    try:
                        _bnodes.append(PulseNode.from_dict(_nd))
                    except Exception as _e_nd:
                        silent_exc(_e_nd, where="PulseSnapshot._m49473_handle_checksum_mismatch.node",
                                   level="debug")
                        continue
                if _bnodes:
                    restored_nodes[:] = _bnodes
                    if isinstance(_bdata, dict):
                        self._last_saved_checksum = str(_bdata.get("node_list_checksum") or "")
                        self.inference_cache = _bdata.get("inference_cache", {}) or {}
                        self._extra_state = _bdata.get("extra_state", {}) or {}
                    self._log(LogLevel.WARNING,
                              f"[493.473][WP3] 已从 JSON 备份恢复: {len(_bnodes)} 节点 "
                              f"path={os.path.basename(_bp)}")
                    return True
            except Exception as _be:
                silent_exc(_be, where="PulseSnapshot._m49473_handle_checksum_mismatch.restore",
                           level="warning")
        self._log(LogLevel.WARNING,
                  f"[493.473][WP3] JSON 备份恢复失败：无备份可用（path={os.path.basename(_bp)}），"
                  f"继续以已加载 {len(restored_nodes)} 节点软启动")
        return True

    def _m183_replay_wal(self, nodes: list) -> int:
        """★493.473 WP1：开关开时持路径锁按 `.1` 先/主 WAL 后合并回放。"""
        if not self._m49473_wal_rotated_on():
            return self._m49473_replay_wal_legacy(nodes)
        try:
            from nucleus.data.atomic_io import lock_for as _m49473_lf2
            with _m49473_lf2(self._m183_wal_path()):
                return self._m49473_replay_wal_rotated_locked(nodes)
        except Exception as _e_rl:
            self._log(LogLevel.WARNING,
                      f"[493.473][WP1] WAL 回放锁/执行失败（保留原文件）: {type(_e_rl).__name__}: {_e_rl}")
            return 0

    def _m49473_replay_wal_rotated_locked(self, nodes: list) -> int:
        """★493.473 WP1：`.1` 先/主 WAL 后合并回放，去重键 (node_id, checksum)。"""
        _main = self._m183_wal_path()
        _rot = _main + ".1"
        _files = [_p for _p in (_rot, _main) if os.path.exists(_p)]
        if not _files:
            return 0
        _by_id = {}
        for _n in nodes:
            _nid = getattr(_n, "node_id", "")
            if _nid:
                _by_id[_nid] = (_n, str(getattr(_n, "checksum", "") or ""))
        _n = 0
        _bad_total = 0
        for _path in _files:
            _rows = []
            _bad = 0
            try:
                with open(_path, encoding="utf-8", errors="replace") as _fh:
                    for _line in _fh:
                        _line = _line.strip()
                        if not _line:
                            continue
                        try:
                            _rec = json.loads(_line)
                        except Exception as _be:
                            silent_exc(_be, where="PulseSnapshot._m183_replay_wal[WP1 bad_line]", level="debug")
                            _bad += 1
                            continue
                        if not isinstance(_rec, dict) or _rec.get("op") != "upsert":
                            continue
                        _nd = _rec.get("node") or {}
                        _nid = _nd.get("node_id") or _rec.get("node_id")
                        if not _nid:
                            continue
                        try:
                            _node = PulseNode.from_dict(_nd)
                        except Exception as _e:
                            silent_exc(_e, where="PulseSnapshot._m183_replay_wal[WP1 from_dict]", level="debug")
                            _bad += 1
                            continue
                        _cs = str(_rec.get("checksum") or getattr(_node, "checksum", "") or "")
                        _rows.append((_nid, _node, _cs))
            except OSError as _oe:
                self._log(LogLevel.WARNING,
                          f"[493.473][WP1] 读 WAL 失败（保留原文件）: {_path}: {type(_oe).__name__}: {_oe}")
                continue
            _consumed = 0
            for _nid, _node, _cs in _rows:
                _ex = _by_id.get(_nid)
                if _ex is not None and str(_ex[1]) == _cs:
                    _consumed += 1
                    continue
                if _ex is None:
                    # 墓碑 id 不复活（沿用 493.234B）
                    try:
                        _tomb = getattr(self, "_m234_tomb_cache", None)
                        if not isinstance(_tomb, set):
                            _tp = os.path.join(
                                os.path.dirname(self._m183_wal_path()) or ".",
                                "cold.tombstone.json")
                            _tomb = set()
                            if os.path.isfile(_tp):
                                with open(_tp, encoding="utf-8") as _tf:
                                    _tomb = set((json.load(_tf) or {}).keys())
                            self._m234_tomb_cache = _tomb
                        if _nid in _tomb:
                            _consumed += 1
                            continue
                    except Exception as _te:
                        silent_exc(_te, where="PulseSnapshot._m183_replay_wal[234B]", level="debug")
                _by_id[_nid] = (_node, _cs)
                _consumed += 1
                _n += 1
            _bad_total += _bad
            # 单份 WAL 回放完成才 rename 作为提交点；rename 失败保留原文件
            if _consumed > 0:
                try:
                    _ts = time.strftime("%Y%m%d_%H%M%S")
                    _dst = _path + f".replayed.{_ts}"
                    _i = 1
                    while os.path.exists(_dst):
                        _dst = f"{_path}.replayed.{_ts}_{_i}"
                        _i += 1
                    os.rename(_path, _dst)
                except Exception as _rp_e:
                    self._log(LogLevel.WARNING,
                              f"[493.473][WP1] WAL 回放归档失败（保留原文件）: {_path}: "
                              f"{type(_rp_e).__name__}: {_rp_e}")
        nodes.clear()
        nodes.extend(x[0] for x in _by_id.values())
        if _bad_total:
            self._log(LogLevel.WARNING,
                      f"[493.473][WP1] WAL 坏行跳过: {_bad_total} 行（其余继续回放）")
        return _n

    def _m49473_replay_wal_legacy(self, nodes: list) -> int:
        """★493.183C：把 WAL 重放到 nodes（旧逻辑；开关关逐字保持）。

        只认 op=upsert；坏行/无 node_id 行跳过；返回合并节点数。
        """
        _path = self._m183_wal_path()
        if not os.path.exists(_path):
            return 0
        _by_id = {}
        for _n in nodes:
            _nid = getattr(_n, "node_id", "")
            if _nid:
                _by_id[_nid] = _n
        _n = 0
        _consumed = 0   # ★493.185：已消费的有效 upsert 行数（含被 B-4 跳过的重复）
        with open(_path, encoding="utf-8", errors="replace") as _fh:
            for _line in _fh:
                _line = _line.strip()
                if not _line:
                    continue
                try:
                    _rec = json.loads(_line)
                except Exception as _be:
                    silent_exc(_be, where="PulseSnapshot._m183_replay_wal[bad_line]", level="debug")
                    continue
                if _rec.get("op") != "upsert":
                    continue
                _nd = _rec.get("node") or {}
                _nid = _nd.get("node_id") or _rec.get("node_id")
                if not _nid:
                    continue
                try:
                    _node = PulseNode.from_dict(_nd)
                except Exception as _e:
                    silent_exc(_e, where="PulseSnapshot._m183_replay_wal", level="debug")
                    continue
                if _nid in _by_id:
                    # ★493.185B-4：parquet 已有该 node_id → 不覆盖（WAL 只负责补缺）
                    _consumed += 1
                    continue
                # ★493.234B：墓碑 id 不复活（只读、fail-closed 按空集合）
                try:
                    _tomb = getattr(self, "_m234_tomb_cache", None)
                    if not isinstance(_tomb, set):
                        _tp = os.path.join(
                            os.path.dirname(self._m183_wal_path()) or ".",
                            "cold.tombstone.json")
                        _tomb = set()
                        if os.path.isfile(_tp):
                            with open(_tp, encoding="utf-8") as _tf:
                                _tomb = set((json.load(_tf) or {}).keys())
                        self._m234_tomb_cache = _tomb
                    if _nid in _tomb:
                        _consumed += 1
                        if getattr(self, "_m234b_logged", 0) < 20:
                            self._m234b_logged = getattr(self, "_m234b_logged", 0) + 1
                            self._log(LogLevel.DEBUG,
                                      f"[493.234B] replay 跳过墓碑 id: {_nid}")
                        continue
                except Exception as _te:
                    silent_exc(_te, where="PulseSnapshot._m183_replay_wal[234B]", level="debug")
                _by_id[_nid] = _node
                _consumed += 1
                _n += 1
        nodes.clear()
        nodes.extend(_by_id.values())
        # ★493.185B-3：回放成功即归档并重置 WAL（只保留最近一份 .replayed.*）
        # ★493.185：判据用「已消费行数」而非「合并行数」——全是重复行时也必须重置，
        #   否则重复 WAL 永不清理，只能等 10MB 水位轮转（D2 未闭环）。
        if _consumed > 0:
            try:
                _rp = _path + ".replayed"
                for _old_name in os.listdir(os.path.dirname(_path) or "."):
                    if _old_name.startswith(os.path.basename(_rp)):
                        try:
                            os.remove(os.path.join(os.path.dirname(_path) or ".", _old_name))
                        except Exception as _rm_e:
                            silent_exc(_rm_e, where="PulseSnapshot._m183_replay_wal[185B-3清理]", level="debug")
                os.rename(_path, _rp + "." + time.strftime("%H%M%S"))
                self._log(LogLevel.INFO,
                          f"[493.185B-3] 回放完成，WAL 已归档并重置")
            except Exception as _rp_e:
                silent_exc(_rp_e, where="PulseSnapshot._m183_replay_wal[185B-3归档]", level="debug")
        return _n

    def _m67_incremental_log_save(self, saved_nodes: list, current_checksum: str,
                                   start_time: float) -> bool:
        """★第81批 T3：修正删除集根因 + 删除比例熔断 + 行 checksum。

        ★493.196A：JSON backup 关闭时不可达（dead code，保留供 JSON-on 隔离测试）。

        - 删除集 = 上次保存有、本次无（不再误把 _get_changed_nodes 第二返回值当删除集）；
        - 单轮删除占比超阈值 → 拒写 delete + ERROR（含期望/实际计数）+ 本轮降级全量保存；
        - 每条 upsert 行附带节点 checksum，重放端校验不符即跳过。
        """
        _prev_map = getattr(self, "_last_saved_nodes_map", {}) or {}
        try:
            _changed, _current_ids = self._get_changed_nodes(saved_nodes)
        except Exception as _e:
            self._log(LogLevel.DEBUG,
                      f"[第81批 T3] 变更节点计算失败，回退: {type(_e).__name__}: {_e}")
            return False
        _current_ids = _current_ids or set()
        _now = time.time()
        # ★根因修正：删除集 = 上次有、本次无（upsert 用 changed、delete 用 deleted_ids）
        _deleted_ids = set(_prev_map.keys()) - _current_ids
        # ★删除比例熔断（阈值进 config）
        _surviving = len(_current_ids)
        _del_threshold = self._m67_incremental_delete_ratio_max()
        # ★D154 边界洞①：存活=0 时原 `_del_ratio=0.0` + `_surviving>0` 前置使熔断永不触发，
        #   且会继续 emit 全量 delete 行（覆盖 _prev_map）。直接拒写并降级全量保存。
        if _surviving == 0:
            self._log(LogLevel.ERROR,
                      f"[第81批 T3/D154] 增量日志存活节点=0（疑似加载降级），拒写 delete "
                      f"({len(_deleted_ids)} 条)，降级全量保存")
            return self._m67_full_checkpoint(saved_nodes, current_checksum, time.time())
        _del_ratio = len(_deleted_ids) / _surviving
        # ★D154 边界洞②：阈值 0.5 无绝对量护栏 → 单轮误删 49.9% 无感。
        #   加第二道绝对量硬上限（默认 500，可 config 覆盖），与比例阈值构成双护栏。
        _del_abs_cap = self._m67_incremental_delete_abs_max()
        _fuse_reason = None
        if _del_ratio > _del_threshold:
            _fuse_reason = f"比例 {_del_ratio*100:.1f}% > 阈值 {_del_threshold*100:.1f}%"
        elif len(_deleted_ids) > _del_abs_cap:
            _fuse_reason = f"绝对量 {len(_deleted_ids)} > 硬上限 {_del_abs_cap}"
        if _fuse_reason:
            # 熔断：拒写 delete + ERROR + 本轮降级全量保存
            self._log(LogLevel.ERROR,
                      f"[第81批 T3/D154] 增量日志删除熔断: {_fuse_reason}，"
                      f"删除 {len(_deleted_ids)}/存活 {_surviving}，拒写 delete，降级全量保存")
            # ★第81批补2 T3：改走统一全量检查点（刷新 Parquet + 仅物化成功才清空 jsonl）。
            # ★493.216B：熔断是「已确认大量删除」的降级路径，标合法缩容
            #   （否则 187A-1 会把这次全量刷新一并拦掉，删除永远落不了盘）
            self.mark_legal_shrink(len(saved_nodes), window_sec=180.0)
            return self._m67_full_checkpoint(saved_nodes, current_checksum, time.time())
        # 正常：upsert 行（含 checksum）+ 仅真删除的 delete 行
        # ★493.32 刀3：流式写，不再把全部节点 json.dumps 结果攒进 _buf。
        #   tracemalloc replay 实测 json/encoder.py:263 单轮分配 ~835MB 的 str
        #   （5536 真实节点），且 str 不在 gc.get_objects() 里 ⇒ 旧探针「GC 字节
        #   净减」是测量伪影，RSS 却因 CRT/Python 分配器不归还页而留在高位。
        #   改为逐条序列化+逐条写：每条大 str 写完即被引用计数释放，峰值从
        #   O(N×节点大小) 降到 O(单节点大小)；输出行内容/顺序/追加语义完全不变。
        _path = self._m67_incremental_log_path()
        try:
            _d = os.path.dirname(_path)
            if _d and not os.path.exists(_d):
                os.makedirs(_d, exist_ok=True)
            with open(_path, "a", encoding="utf-8") as f:
                for _n in (_changed or []):
                    try:
                        _cs = getattr(_n, "checksum", "")
                        f.write(json.dumps({
                            "node_id": getattr(_n, "node_id", "") or "",
                            "action": "upsert", "ts": _now,
                            "checksum": _cs,
                            "data": _n.to_dict(),
                        }, ensure_ascii=False) + "\n")
                    except Exception as _e:
                        self._log(LogLevel.DEBUG,
                                  f"[第81批 T3] 节点序列化跳过: {type(_e).__name__}: {_e}")
                for _nid in _deleted_ids:
                    f.write(json.dumps({"node_id": str(_nid), "action": "delete",
                                        "ts": _now}, ensure_ascii=False) + "\n")
        except Exception as _e:
            self._log(LogLevel.WARNING,
                      f"[第81批 T3] 增量日志写入失败，回退原增量/全量: {type(_e).__name__}: {_e}")
            return False

        self._last_saved_checksum = current_checksum
        self._update_saved_nodes_map(saved_nodes, saved_by="jsonl")   # 增量日志 jsonl
        self._last_write_time = time.time()
        self._last_save_time = time.time()
        self._last_save_nodes = len(saved_nodes)
        self._total_saves += 1
        _el = time.time() - start_time
        self._log(LogLevel.INFO,
                  f"[第81批 T3] 增量日志保存完成: upsert {len(_changed or [])} 条"
                  f"/ delete {len(_deleted_ids)} 条 耗时 {_el:.2f}s")

        # 日志达阈值 → 触发全量合并并清空（合并失败则保留日志，下轮重试）
        if self._m67_incremental_log_lines() >= self._m67_incremental_log_max():
            self._log(LogLevel.INFO, "[第81批 T3] 增量日志达阈值，触发全量合并并清空日志")
            # ★第81批补2 T3：改走统一全量检查点（刷新 Parquet + 仅物化成功才清空 jsonl）；
            #   Parquet 失败=检查点未达成=保留 jsonl，下轮重试（语义不变）。
            self._m67_full_checkpoint(saved_nodes, current_checksum, time.time())
        return True

    def _m67_clear_incremental_log(self) -> None:
        _p = self._m67_incremental_log_path()
        try:
            if os.path.exists(_p):
                os.remove(_p)
        except Exception as _e:
            self._log(LogLevel.WARNING,
                      f"[第67批] 增量日志清理失败: {type(_e).__name__}: {_e}")

    def _m67_full_checkpoint(self, saved_nodes: list, current_checksum: str,
                             start_time: float) -> bool:
        """★第81批补2 T1：统一"全量检查点"语义 = 全量物化（JSON[+Parquet]）+ 增量日志清空。

        - 先 _full_save（写 JSON 全量/兼容备份、更新内部状态、Parquet 行数校验日志）；
        - Parquet 启用（self._use_parquet，与 save() 全量分支同口径）时调用 save_parquet()
          并取 bool 返回；未启用（纯 JSON）时该步视为成功；
        - 仅当 _full_save 成功 且（Parquet 未启用 或 save_parquet() 返回 True）时，若增量
          日志启用则清空 jsonl 并返回 True；
        - 任一要素失败 → 保留 jsonl（下次启动「旧 Parquet + jsonl 重放」兜底，零丢失），
          捕获 Parquet 异常不崩溃，返回值如实反映全量 JSON 是否成功。
        """
        try:
            _json_ok = bool(self._full_save(saved_nodes, current_checksum, start_time,
                                           emit_log=False))
        except Exception as _e:
            self._log(LogLevel.ERROR,
                      f"[第81批补2 T1] 全量保存异常（检查点未达成）: "
                      f"{type(_e).__name__}: {_e}")
            return False
        if not _json_ok:
            return False
        _parquet_enabled = bool(getattr(self, "_use_parquet", False))
        _parquet_ok = True
        _pq_write_sec = 0.0
        _pq_verify_sec = 0.0
        if _parquet_enabled:
            _t_pq0 = time.time()
            try:
                _parquet_ok = bool(self.save_parquet(nodes=saved_nodes))
            except Exception as _e:
                _parquet_ok = False
                self._log(LogLevel.WARNING,
                          f"[第81批补2 T1] Parquet 物化异常（检查点未达成，保留增量日志）: "
                          f"{type(_e).__name__}: {_e}")
            _pq_write_sec = time.time() - _t_pq0
            # ★425刀1：物化成功后**校验刚写出来的这一份**，再决定要不要清增量日志。
            #   原实现只在 `_full_save` 里校验过**上一轮**的 Parquet（写之前），
            #   新写的这份从未被校验，而「清空 jsonl」的依据恰恰是它 ——
            #   一旦新档 schema 塌缩/缺列，jsonl 又被清掉，就等于把可重放的账本烧了。
            #   校验走 footer（425刀1 快路径，0.003s），对全量总耗时无可测影响。
            if _parquet_ok:
                _t_pqv0 = time.time()
                try:
                    _new_rows = self._m68_verify_parquet()
                except Exception as _e:
                    _new_rows = -1
                    silent_exc(_e, where="PulseSnapshot._m67_full_checkpoint[425刀1-校验新Parquet]", level="debug")
                _pq_verify_sec = time.time() - _t_pqv0
                if _new_rows < 0:
                    _parquet_ok = False
                    self._log(LogLevel.WARNING,
                              "[425刀1] 新写 Parquet 校验未通过（检查点未达成，保留增量日志）")
                else:
                    self._log(LogLevel.INFO,
                              f"[425刀1] 新写 Parquet 校验通过: {_new_rows} 行 "
                              f"(校验 {_pq_verify_sec:.3f}s)")
        # ★493.189C：统一耗时口径（获取 + JSON 写 + parquet 写 + 校验），主字段名不变
        try:
            _l1_189 = sum(1 for _n in saved_nodes
                          if str(getattr(_n, "evol_level", "")) == "L1")
            _l23_189 = len(saved_nodes) - _l1_189
            if _parquet_enabled and not _parquet_ok:
                # ★493.201B：丢弃/未落盘时**不得**打「全量保存完成」（200 实机误导来源）
                _live_n201 = -1
                try:
                    _lh201b = self._parquet_health(self.parquet_dir)
                    _rn201b = _lh201b.get("rows", -1)
                    _live_n201 = -1 if _rn201b is None else int(_rn201b)
                except Exception as _e201b:
                    silent_exc(_e201b, where="PulseSnapshot._m67_full_checkpoint[201B]", level="debug")
                self._log(LogLevel.WARNING,
                          f"[493.201B] 保存未落盘（staging 已丢弃，正式 {_live_n201} 行）: "
                          f"本次 {len(saved_nodes)} 个节点未写入")
            else:
                self._log(LogLevel.INFO,
                          (f"全量保存(降级:L1跳过): {len(saved_nodes)}个节点 "
                           if getattr(self, "_m231c_l1_guard_blocked", None) else
                           f"全量保存完成: {len(saved_nodes)}个节点 ") +
                          f"(L1={_l1_189}, L2/L3={_l23_189}) "
                          f"耗时 {time.time() - start_time:.2f}s "
                          f"(获取={getattr(self, '_m189_get_sec', 0.0):.2f}s / "
                          f"parquet写={_pq_write_sec:.2f}s / 校验={_pq_verify_sec:.3f}s / "
                          f"JSON 写 {getattr(self, '_m425_last_json_write_sec', 0.0):.2f}s)")
        except Exception as _e189c:
            silent_exc(_e189c, where="PulseSnapshot._m67_full_checkpoint[189C]", level="debug")
        if not _parquet_ok:
            self._log(LogLevel.WARNING,
                      "[第81批补2 T1] 全量检查点未达成：Parquet 物化失败，增量日志保留"
                      "（下次启动将 Parquet+jsonl 重放兜底，零丢失）")
            # ★493.216B：Parquet 启用且物化失败 = 全量未达成，不得宣布成功
            self._log(LogLevel.ERROR,
                      "[493.216C] 全量检查点未达成：save() 返回 False 如实上报"
                      f"（Parquet 失败，JSON={'成功' if _json_ok else '失败'}）")
            return False
        if getattr(self, "_m231c_l1_guard_blocked", None):
            self._log(LogLevel.WARNING,
                      "[493.367 补洞] L1守卫降级中：保留增量日志不清空（防未落盘丢失）")
        if self._m67_incremental_log_enabled() and not getattr(self, "_m231c_l1_guard_blocked", None):
            self._m67_clear_incremental_log()
            self._m183_clear_wal()
            self._log(LogLevel.INFO,
                      f"[第81批补2 T1] 全量检查点达成: {len(saved_nodes)} 节点, "
                      f"Parquet{('已刷新' if _parquet_enabled else '未启用')}, jsonl 已重置 "
                      f"(parquet写 {_pq_write_sec:.2f}s / 校验 {_pq_verify_sec:.3f}s / "
                      f"json写 {getattr(self, '_m425_last_json_write_sec', 0.0):.2f}s)")
        return True

    def _m67_apply_incremental_log(self, nodes: list) -> list:
        """★第81批 T3：重放定序 + 幂等 + 类型统一 + 行 checksum 校验。

        ★493.196A：JSON backup 关闭时不可达（dead code，保留供 JSON-on 隔离测试）。

        - 先按 node_id 分组收集，再按 ts 折叠（同 id 的 upsert/delete 乱序不影响结果）；
        - 每条 upsert 行校验 checksum，不符则跳过并告警（不影响其余）；
        - upsert 统一经 PulseNode.from_dict 转 PulseNode，返回值类型一致；
        - delete 为最终态（仅当其 ts >= 最终 upsert ts）才移除节点；
        - 单行损坏只跳过该行业告警，绝不影响整体启动；重复重放结果相同（幂等）。
        """
        if not self._m67_incremental_log_enabled():
            return nodes
        _p = self._m67_incremental_log_path()
        if not os.path.exists(_p):
            return nodes
        _by_id = {}
        try:
            for _n in (nodes or []):
                _nid = getattr(_n, "node_id", "")
                if _nid:
                    _by_id[_nid] = _n
        except Exception as _e:
            silent_exc(_e, where="PulseSnapshot._m67_apply_incremental_log[424刀1]", level="debug")
            return nodes
        # ★先收集再按 (node_id, ts) 折叠，保证乱序幂等
        _recs = {}
        _bad = 0
        with open(_p, "r", encoding="utf-8", errors="replace") as f:
            for _line in f:
                if not _line.strip():
                    continue
                try:
                    _rec = json.loads(_line)
                except Exception as _m369_e:
                    silent_exc(_m369_e, where="nucleus/mnemosyne/PulseSnapshot.py:_m67_apply_incremental_log", level="debug")
                    _bad += 1
                    continue
                _nid = str(_rec.get("node_id") or "")
                if not _nid:
                    _bad += 1
                    continue
                _act = _rec.get("action")
                _ts = float(_rec.get("ts", 0.0) or 0.0)
                if _act == "delete":
                    _slot = _recs.get(_nid)
                    if _slot is None:
                        _recs[_nid] = {"upsert": None, "delete_ts": _ts}
                    else:
                        _slot["delete_ts"] = _ts
                elif _act == "upsert":
                    _data = _rec.get("data")
                    if not isinstance(_data, dict):
                        _bad += 1
                        continue
                    # ★行 checksum 校验（不符跳过）
                    _cs = _rec.get("checksum")
                    if _cs and _data.get("checksum") != _cs:
                        self._log(LogLevel.WARNING,
                                  f"[第81批 T3] 增量日志行 checksum 不符，跳过 node_id={_nid}")
                        _bad += 1
                        continue
                    _slot = _recs.get(_nid)
                    if _slot is None:
                        _recs[_nid] = {"upsert": (_ts, _data), "delete_ts": None}
                    elif _slot["upsert"] is None or _ts > _slot["upsert"][0]:
                        _slot["upsert"] = (_ts, _data)
                else:
                    _bad += 1
        _applied = 0
        for _nid, _slot in _recs.items():
            _up_ts = _slot["upsert"][0] if _slot["upsert"] else -1.0
            # delete 为最终态：仅当其 ts >= 最终 upsert ts 才移除
            if _slot["delete_ts"] is not None and _slot["delete_ts"] >= _up_ts:
                _by_id.pop(_nid, None)
                _applied += 1
                continue
            if _slot["upsert"] is not None:
                _data = _slot["upsert"][1]
                try:
                    # ★类型统一：统一转 PulseNode，返回值类型一致
                    _by_id[_nid] = PulseNode.from_dict(_data)
                    _applied += 1
                except Exception as _e:
                    self._log(LogLevel.WARNING,
                              f"[第81批 T3] 增量日志节点还原失败，跳过 node_id={_nid}: "
                              f"{type(_e).__name__}: {_e}")
                    _bad += 1
        if _bad:
            self._log(LogLevel.WARNING,
                      f"[第81批 T3] 增量日志有 {_bad} 行损坏/校验不符/跳过（其余正常重放）")
        if _applied:
            self._log(LogLevel.INFO,
                      f"[第81批 T3] 增量日志重放完成: 应用 {_applied} 条")
        return list(_by_id.values())

    # ===== ★主线第68批 T1/P0：Parquet 主存储 =====

    def _m68_parquet_primary_enabled(self) -> bool:
        """★T1：Parquet 主存储开关（默认开）。关闭 → 完全回退 JSON，零行为变化。"""
        try:
            import config as _cfg68
            return bool(getattr(_cfg68, "PARQUET_AS_PRIMARY_STORAGE", True))
        except Exception as e:
            silent_exc(e, where="nucleus.mnemosyne.PulseSnapshot::_m68_parquet_primary_enabled L1197", level="debug")
            return True

    def _m160_load_source(self) -> str:
        """★第160批 下下 刀2（T-双源合并-1）：解析快照加载源。

        返回 ∈ {"parquet","json","dual"}：
          - 读 config.SNAPSHOT_LOAD_SOURCE；
          - 非法值（非三选一）→ 回落 "parquet"；
          - 键缺失 → 按 PARQUET_AS_PRIMARY_STORAGE 映射（True→parquet / False→json）。
        """
        try:
            import config as _cfg160
            _raw = getattr(_cfg160, "SNAPSHOT_LOAD_SOURCE", None)
            if _raw not in ("parquet", "json", "dual"):
                _legacy = bool(getattr(_cfg160, "PARQUET_AS_PRIMARY_STORAGE", True))
                _raw = "parquet" if _legacy else "json"
            return _raw
        except Exception as _e:
            silent_exc(_e, where="nucleus.mnemosyne.PulseSnapshot::_m160_load_source", level="debug")
            return "parquet"

    @staticmethod
    def _m160_quality_severity(flag) -> int:
        """R3 质量标记严重度：placeholder_alias>polluted>suspect>clean。"""
        _SEV = {"placeholder_alias": 3, "polluted": 2, "suspect": 1, "clean": 0}
        return _SEV.get(str(flag).strip().lower() if flag else "clean", 0)

    @staticmethod
    def _m160_node_newer(a, b) -> bool:
        """R2 时间大者胜：比较 updated_at，相等则 created_at。"""
        _ta = float(getattr(a, "updated_at", 0.0) or 0.0)
        _tb = float(getattr(b, "updated_at", 0.0) or 0.0)
        if _ta == _tb:
            _ta2 = float(getattr(a, "created_at", 0.0) or 0.0)
            _tb2 = float(getattr(b, "created_at", 0.0) or 0.0)
            return _ta2 > _tb2
        return _ta > _tb

    def _m160_merge_dual(self, pq_nodes, js_nodes):
        """★第160批 下下 刀2（T-双源合并-1）：Parquet + JSON 双源合并（A案 R1-R6 写死）。

        R1 node_id 并集；R2 时间大者胜；R3 质量标记非 clean 取高；
        R4 trust 0.0 取 0；R5 计数分歧只告警不阻断；
        R6 全池上限不变式（合并集==并集）自检。
        """
        _by = {}
        for _n in (pq_nodes or []):
            _by[_n.node_id] = _n
        _flag_conflict = 0
        for _n in (js_nodes or []):
            _jid = _n.node_id
            if _jid not in _by:
                _by[_jid] = _n
                continue
            _exist = _by[_jid]
            # R2 时间大者胜
            _winner = _n if self._m160_node_newer(_n, _exist) else _exist
            # R3 质量标记例外：非 clean 取高
            _eq = self._m160_quality_severity(getattr(_exist, "quality_flag", "clean"))
            _nq = self._m160_quality_severity(getattr(_n, "quality_flag", "clean"))
            if _eq != _nq:
                _hi = _exist if _eq >= _nq else _n
                _winner.quality_flag = _hi.quality_flag
                if max(_eq, _nq) > 0:
                    _flag_conflict += 1
            # R4 trust 0.0 取 0
            _et = float(getattr(_exist, "trust_score", 0.0) or 0.0)
            _jt = float(getattr(_n, "trust_score", 0.0) or 0.0)
            if _et == 0.0 or _jt == 0.0:
                _winner.trust_score = 0.0
            _by[_jid] = _winner
        _merged = list(_by.values())
        _pc, _jc = len(pq_nodes or []), len(js_nodes or [])
        # R5 计数分歧只告警不阻断
        if _pc != _jc:
            self._log(LogLevel.WARNING,
                      f"[A案dual] 双源计数分歧 parquet={_pc} json={_jc}（仅告警，不阻断）")
        # R6 全池上限不变式：合并集 == 并集（防复活/丢失）
        _union = ({n.node_id for n in (pq_nodes or [])} |
                  {n.node_id for n in (js_nodes or [])})
        _merged_ids = {n.node_id for n in _merged}
        if _merged_ids != _union:
            self._log(LogLevel.ERROR,
                      f"[A案dual] R6 不变式自检失败：合并 {len(_merged_ids)} vs 并集 "
                      f"{len(_union)}，按并集兜底补回缺失节点")
            _src = {n.node_id: n for n in (pq_nodes or [])}
            _src.update({n.node_id: n for n in (js_nodes or [])})
            for _id in (_union - _merged_ids):
                _merged.append(_src[_id])
        # INFO 日志（验收 ① 需要）
        self._log(LogLevel.INFO,
                  f"[A案dual] parquet={_pc} json={_jc} 合并={len(_merged)} "
                  f"flag冲突取非clean={_flag_conflict}")
        return _merged

    @staticmethod
    def _m49473_wal_rotated_on() -> bool:
        try:
            import config as _c
            return bool(getattr(_c, "ENABLE_M49468_WAL_REPLAY_ROTATED", False))
        except Exception as _e:
            silent_exc(_e, where="PulseSnapshot._m49473_wal_rotated_on", level="debug")
            return False

    def _m68_json_backup_enabled(self) -> bool:
        """★T1：是否仍写 JSON 兼容备份。
        当前 `config.SNAPSHOT_SAVE_JSON_BACKUP=False` ⇒ 仅写 Parquet，**无 JSON 兜底**；
        如需兜底请置 True（493.317 刀4 按事实更新，原文"默认保持双写"已不成立）。"""
        try:
            import config as _cfg68
            return bool(getattr(_cfg68, "SNAPSHOT_SAVE_JSON_BACKUP", True))
        except Exception as e:
            silent_exc(e, where="nucleus.mnemosyne.PulseSnapshot::_m68_json_backup_enabled L1207", level="debug")
            return True

    def _m68_parquet_dir(self) -> str:
        """Parquet 分片根目录（与快照同级的 parquet/ 目录）。"""
        return os.path.join(os.path.dirname(self.snapshot_path) or ".", "parquet")

    # ===== ★主线第81批 T1/T5：schema 补全 + 读路径统一校验 =====

    def _m81_parquet_schema_complete_enabled(self) -> bool:
        """★T1 灰度：默认开 = 写/读 7 字段并启用 schema 校验；关 = 复现旧 29 列行为。"""
        try:
            import config as _cfg81
            return bool(getattr(_cfg81, "PARQUET_SCHEMA_M81_COMPLETE", True))
        except Exception as e:
            silent_exc(e, where="nucleus.mnemosyne.PulseSnapshot::_m81_parquet_schema_complete_enabled L1221", level="debug")
            return True

    def _m81_parquet_expected_schema_version(self) -> str:
        try:
            import config as _cfg81
            return str(getattr(_cfg81, "PARQUET_VERIFY_SCHEMA_VERSION", "m81.v1"))
        except Exception as e:
            silent_exc(e, where="nucleus.mnemosyne.PulseSnapshot::_m81_parquet_expected_schema_version L1228", level="debug")
            return "m81.v1"

    def _m81_parquet_required_columns(self) -> list[str]:
        """★T1：Parquet 必需**文件**列集合（含 7 新列；开关关时仅 28 旧数据列）。

        注意：evol_level 是 Hive 分区列（write_to_dataset 从数据文件移除，仅编码在
        目录名 evol_level=<L>），不计入文件列；加载时由目录名显式回填（见
        _m81_load_parquet_unified ③）。故此处不含 evol_level。
        """
        _base = [
            "node_id", "value", "keywords", "importance",
            "abstraction", "created_at", "last_activated", "activation_count",
            "space_path", "state", "source_organ", "trigger_reason",
            "frequency_signature", "linked_nodes", "semantic_relations",
            "hebbian_weight", "cooccurrence_count", "version", "updated_at",
            "checksum", "instinct", "instinct_at", "instinct_active_times",
            "instinct_last_use", "ephemeral", "view_mode", "trust_score",
            "verification_history",
        ]
        if self._m81_parquet_schema_complete_enabled():
            _base = _base + [
                "source_url", "evidence_chain", "source_time",
                "acquired_time", "source_timestamp", "quality_flag",
                "quality_reason",
            ]
        return _base

    # ★388刀1：Parquet → Python 行的**批次大小**（行数）。<=0 ⇒ 退回整表 to_pylist
    _M388_PARQUET_BATCH_ROWS = 20000

    def _m388_parquet_batch_rows(self) -> int:
        """逐批转换的批大小；<=0 表示退回旧的一次性 `to_pylist()`（零回归路径）。"""
        try:
            import config as _c388
            _v = getattr(_c388, "M388_PARQUET_BATCH_ROWS",
                         self._M388_PARQUET_BATCH_ROWS)
            return int(_v)
        except Exception as _e388:
            silent_exc(_e388, where="PulseSnapshot::_m388_parquet_batch_rows",
                       level="debug")
            return self._M388_PARQUET_BATCH_ROWS

    def _m388_iter_rows(self, tbl):
        """★★388刀1：按批 yield 行，替代 `tbl.to_pylist()` 的全量转换。

        为什么必须分批：`to_pylist()` 会把整张 Arrow 表**一次性**物化成
        Python dict 列表 —— 行数 × 列数个对象同时存活。388 实测该行为进程内
        **第一大分配点**（3304 万对象 / 2.0GB）。分批后每批转换完即可释放，
        峰值内存随批大小线性下降，而**结果逐字相同**。

        ★失败即退回全量（零回归）：`to_batches` 不可用时照样能加载，
        只是回到旧的内存开销 —— 观测/加载链绝不因本优化而失败。
        """
        _n = self._m388_parquet_batch_rows()
        if _n <= 0:
            for _r in tbl.to_pylist():
                yield _r
            return
        try:
            _batched = False
            for _batch in tbl.to_batches(max_chunksize=_n):
                _batched = True
                for _r in _batch.to_pylist():
                    yield _r
            if _batched:
                return
        except Exception as _e388:
            silent_exc(_e388, where="PulseSnapshot::_m388_iter_rows",
                       level="warning")
        # 退回：全量（与改动前完全一致）
        for _r in tbl.to_pylist():
            yield _r

    def _parquet_health(self, root: str) -> dict:
        """★493.183B：parquet 目录健康体检。

        检查项：目录存在 / 至少一个 .parquet / 每个文件尾部 4 字节为 PAR1 /
        能被 pyarrow 读出元数据 / 行数累加 > 0。
        返回 {"ok":bool,"files":int,"rows":int,"bad":[(相对路径,原因)],"reason":str}
        """
        _res = {"ok": False, "files": 0, "rows": 0, "bad": [], "reason": ""}
        if not os.path.isdir(root):
            _res["reason"] = "目录不存在"
            return _res
        _files = []
        for _dp, _dn, _fn in os.walk(root):
            for _f in _fn:
                if _f.endswith(".parquet"):
                    _files.append(os.path.join(_dp, _f))
        if not _files:
            _res["reason"] = "无 parquet 文件"
            return _res
        _res["files"] = len(_files)
        try:
            import pyarrow.parquet as pq
        except Exception as _e:
            silent_exc(_e, where="PulseSnapshot._parquet_health[pyarrow]", level="debug")
            _res["reason"] = f"pyarrow 不可用: {_e}"
            return _res
        for _f in _files:
            try:
                with open(_f, "rb") as _fh:
                    _fh.seek(-4, os.SEEK_END)
                    if _fh.read(4) != b"PAR1":
                        _res["bad"].append((os.path.relpath(_f, root), "尾部无 PAR1"))
                        continue
                _md = pq.read_metadata(_f)
                _res["rows"] += int(_md.num_rows)
            except Exception as _e:
                silent_exc(_e, where="PulseSnapshot._parquet_health[bad_file]", level="debug")
                _res["bad"].append((os.path.relpath(_f, root), type(_e).__name__))
        _res["ok"] = (len(_res["bad"]) == 0 and _res["rows"] > 0)
        if not _res["ok"]:
            _res["reason"] = f"坏文件{len(_res['bad'])}个/行数{_res['rows']}"
        return _res

    def _m81_load_parquet_unified(self, root: str | None = None):
        """★第81批 T5：统一 Parquet 加载入口（路径甲/乙/by_level 共用）。

        显式带回分区列 evol_level → **schema 版本 / 列集合 / 分层三道校验** →
        失败 FAIL-fast 回退 JSON。成功返回节点列表；失败/不可用返回 None
        （调用方回退 JSON 加载）。不依赖 pyarrow 整目录读的自动分区列注入。
        """
        try:
            import pyarrow.parquet as _pq81
        except Exception as e:
            silent_exc(e, where="nucleus.mnemosyne.PulseSnapshot::_m81_load_parquet_unified L1281", level="debug")
            return None
        _base = root or self._m68_parquet_dir()
        if not os.path.isdir(_base):
            return None
        _req = set(self._m81_parquet_required_columns())
        _exp_ver = self._m81_parquet_expected_schema_version()
        _out = []
        _lv_loaded = {"L1": 0, "L2": 0, "L3": 0}   # 磁盘分区行数（按目录）
        _lv_real = {"L1": 0, "L2": 0, "L3": 0}     # 内存实际加载节点数（from_dict 成功）
        _meta = None
        for _lv in ("L1", "L2", "L3"):
            _d = os.path.join(_base, f"evol_level={_lv}")
            if not os.path.isdir(_d):
                continue
            try:
                _tbl = _pq81.read_table(_d)
            except Exception as _e:
                self._log(LogLevel.ERROR,
                          f"[第81批 T5] Parquet 分片读取失败({_lv})，回退 JSON: "
                          f"{type(_e).__name__}: {_e}")
                return None
            # ① 必需列集合校验（D151：缺列不可检出 → FAIL）
            _missing = _req - set(_tbl.schema.names)
            if _missing:
                self._log(LogLevel.ERROR,
                          f"[第81批 T5] Parquet 缺列 {sorted(_missing)}({_lv})，回退 JSON")
                return None
            # ② schema 版本校验（旧版本 → FAIL）
            _md = _tbl.schema.metadata or {}
            _ver = (_md.get(b"m81_schema_version") or b"").decode("utf-8", "replace")
            if _ver and _ver != _exp_ver:
                self._log(LogLevel.ERROR,
                          f"[第81批 T5] Parquet schema 版本过旧 磁盘={_ver} 期望={_exp_ver}，回退 JSON")
                return None
            if _meta is None and _md:
                _meta = _md
            # ★388刀1：逐批 yield（原 `to_pylist()` 整表一次性转 Python 对象，
            #   实测该行分配 3304 万对象 / 2.0GB = tracemalloc top1）。
            #   语义逐字不变：同样的行序、字段、计数，只是峰值内存更低。
            for _row in self._m388_iter_rows(_tbl):
                try:
                    # ③ 显式带回分区列（目录名即权威层级，不依赖 pyarrow 自动注入）
                    _row["evol_level"] = _lv
                    _n196 = PulseNode.from_dict(self._parquet_row_to_dict(_row, level=_lv))
                    # ★493.196B：从 Parquet 加载的是持久化真实节点，ephemeral 必须为 False
                    _n196.ephemeral = False
                    _out.append(_n196)
                    _lv_real[_lv] += 1
                except Exception as _m369_e:
                    silent_exc(_m369_e, where="nucleus/mnemosyne/PulseSnapshot.py:_m81_load_parquet_unified", level="debug")
                    continue
            _lv_loaded[_lv] = _tbl.num_rows
        if not _out:
            return None
        # ④ 分层塌缩 / 部分加载 FAIL-fast（两条路径共用）
        # (a) 对**旧 parquet（无元数据）也稳健**：某层分区目录在磁盘有行，但
        #     from_dict 全程失败导致内存该层实际加载为 0 → 判定塌缩/解析失败，回退 JSON。
        #     纯靠磁盘行数 vs 内存实际加载计数，不依赖元数据声明。
        for _lv in ("L1", "L2", "L3"):
            if _lv_loaded[_lv] > 0 and _lv_real.get(_lv, 0) == 0:
                self._log(LogLevel.ERROR,
                          f"[第81批 T5] Parquet 分层塌缩: 磁盘 {_lv}={_lv_loaded[_lv]} "
                          f"但内存加载 0 节点（解析失败/塌缩），回退 JSON")
                return None
        # (b) 新写 parquet 带元数据：元数据声明计数 vs 实际磁盘计数（外部篡改/截断检测）
        if _meta is not None:
            for _k in ("L1", "L2", "L3"):
                try:
                    _exp_n = int((_meta.get((f"{_k.lower()}_count").encode())
                                 or b"0").decode("utf-8", "replace") or 0)
                except Exception as e:
                    silent_exc(e, where="nucleus.mnemosyne.PulseSnapshot::_m81_load_parquet_unified L1345", level="debug")
                    _exp_n = 0
                if _exp_n > 0 and _lv_loaded[_k] == 0:
                    self._log(LogLevel.ERROR,
                              f"[第81批 T5] Parquet 分层塌缩: 元数据 {_k}={_exp_n} 实际=0，回退 JSON")
                    return None
        return _out

    def _m68_load_from_parquet(self):
        """★T1(第81批)：委托给统一加载入口 _m81_load_parquet_unified（路径甲/乙共用）。
        成功返回节点列表；**失败或无数据返回 None**，由调用方回退 JSON 加载。"""
        return self._m81_load_parquet_unified()

    def _m68_verify_parquet(self, root: str | None = None) -> int:
        """★T1(第81批升级)：保存后校验 Parquet 完整性 + schema 双校验。
        返回总行数；缺列/版本过旧/分层塌缩任一失败返回 -1（调用方据此回退 JSON + ERROR）。

        ★425刀1：新增 **footer 元数据快路径**。
          背景（生产实测）：原实现用 `read_table()` 把数据页整表读进内存，
          3 分片 / 14575 行要 **1.20s**；而三项校验只需要 `schema.names` /
          `num_rows` / `key_value_metadata` —— 这三样全在 Parquet footer 里，
          `read_metadata()` 实测 **0.0029s（414 倍）**。
          快路径与深路径**判据逐条等价**：① 缺列 → footer schema.names；
          ② schema 版本 → footer key_value_metadata；③ 分层塌缩 → footer num_rows。
          故「能判出坏档」的能力不减，只是不再把数据页读上来。
          快路径抛任何异常（footer 本身损坏）→ **回退原 `read_table` 深校验**，
          绝不把「footer 读不出来」当成「没有 parquet」。
        """
        try:
            import pyarrow.parquet as _pq68
        except Exception as _e169:
            silent_exc(_e169, where="nucleus/mnemosyne/PulseSnapshot.py::_m68_verify_parquet.1598", level="debug")
            return -1
        _base = root if root is not None else self._m68_parquet_dir()
        if not os.path.isdir(_base):
            return -1
        _req = set(self._m81_parquet_required_columns())
        _exp_ver = self._m81_parquet_expected_schema_version()
        # ★425刀1：快路径开关（config 缺键按开）。关 ⇒ 无条件走深校验，与 424 批逐字一致。
        _fast_on = True
        try:
            import config as _cfg425
            _fast_on = bool(getattr(_cfg425, "SNAPSHOT_PARQUET_VERIFY_FASTPATH", True))
        except Exception as _e:
            silent_exc(_e, where="PulseSnapshot._m68_verify_parquet[425刀1-读快路径开关]", level="debug")
        if not _fast_on:
            return self._m68_verify_parquet_deep(_pq68, _base, _req, _exp_ver)
        try:
            _fast = self._m425_verify_parquet_meta(_pq68, _base, _req, _exp_ver)
            if _fast is not None:
                return _fast
        except Exception as _e:
            silent_exc(_e, where="PulseSnapshot._m68_verify_parquet[425刀1-快路径转深校验]", level="debug")
        return self._m68_verify_parquet_deep(_pq68, _base, _req, _exp_ver)

    def _m425_verify_parquet_meta(self, pq_mod, base: str, required: set,
                                 expected_ver: str):
        """★425刀1：只读 Parquet footer 的等价校验（判据见 `_m68_verify_parquet`）。

        Returns:
            int  —— 校验通过时的总行数；
            -1   —— 确认校验失败（缺列 / 版本过旧 / 分层塌缩）；
            None —— footer 不可读，调用方应转深校验（本函数不吞异常语义）。
        """
        _total = 0
        _lv_counts = {"L1": 0, "L2": 0, "L3": 0}
        _kv_all = {}
        for _lv in ("L1", "L2", "L3"):
            _d = os.path.join(base, f"evol_level={_lv}")
            if not os.path.isdir(_d):
                continue
            _files = sorted(_f for _f in os.listdir(_d) if _f.endswith(".parquet"))
            if not _files:
                continue
            _rows = 0
            for _fn in _files:
                _md = pq_mod.read_metadata(os.path.join(_d, _fn))
                # ① 必需列集合校验
                # ★ 必须取 arrow 顶层列名：`ParquetSchema.names` 是**物理叶子列名**，
                #   嵌套 list/struct 会被展开（`relation_type`/`target_node_id` 冒充列名），
                #   而顶层列 `semantic_relations`/`keywords`/... 反而消失 ——
                #   用它判「缺列」会把好档判成坏档（425刀1 等价性实测踩到）。
                _missing = required - set(_md.schema.to_arrow_schema().names)
                if _missing:
                    self._log(LogLevel.ERROR,
                              f"[第81批 T1] Parquet 校验失败: 缺列 {sorted(_missing)}({_lv})")
                    return -1
                # ② schema 版本元数据校验
                _kvm = _md.metadata or {}
                _ver = (_kvm.get(b"m81_schema_version") or b"").decode("utf-8", "replace")
                if _ver and _ver != expected_ver:
                    self._log(LogLevel.ERROR,
                              f"[第81批 T1] Parquet schema 版本过旧: "
                              f"磁盘={_ver} 期望={expected_ver}，回退 JSON")
                    return -1
                if _kvm:
                    _kv_all = _kvm
                _rows += int(_md.num_rows)
            _lv_counts[_lv] = _rows
            _total += _rows
        # ③ 分层分布校验：总量>0 但某层元数据期望>0 实际=0（塌缩）
        for _k in ("L1", "L2", "L3"):
            _mc = _kv_all.get((f"{_k.lower()}_count").encode())
            if _mc is None:
                continue
            try:
                _exp_n = int(_mc.decode("utf-8", "replace") or 0)
            except Exception as _e:
                silent_exc(_e, where="PulseSnapshot._m425_verify_parquet_meta[425刀1]", level="debug")
                _exp_n = 0
            if _exp_n > 0 and _lv_counts[_k] == 0:
                self._log(LogLevel.ERROR,
                          f"[第81批 T1] Parquet 分层校验失败: "
                          f"{_k} 期望={_exp_n} 实际=0（塌缩），回退 JSON")
                return -1
        return _total

    def _m68_verify_parquet_deep(self, pq_mod, base: str, required: set,
                                 expected_ver: str) -> int:
        """★425刀1：原 `read_table` 深校验（逐行读数据页）。仅快路径不可用时调用。"""
        _total = 0
        _lv_counts = {"L1": 0, "L2": 0, "L3": 0}
        _kv_all = {}
        try:
            for _lv in ("L1", "L2", "L3"):
                _d = os.path.join(base, f"evol_level={_lv}")
                if not os.path.isdir(_d):
                    continue
                _tbl = pq_mod.read_table(_d)
                # ① 必需列集合校验
                _missing = required - set(_tbl.schema.names)
                if _missing:
                    self._log(LogLevel.ERROR,
                              f"[第81批 T1] Parquet 校验失败: 缺列 {sorted(_missing)}({_lv})")
                    return -1
                # ② schema 版本元数据校验
                _kvm = _tbl.schema.metadata or {}
                _ver = (_kvm.get(b"m81_schema_version") or b"").decode("utf-8", "replace")
                if _ver and _ver != expected_ver:
                    self._log(LogLevel.ERROR,
                              f"[第81批 T1] Parquet schema 版本过旧: "
                              f"磁盘={_ver} 期望={expected_ver}，回退 JSON")
                    return -1
                if _kvm:
                    _kv_all = _kvm
                _n = _tbl.num_rows
                _total += _n
                _lv_counts[_lv] = _n
            # ③ 分层分布校验：总量>0 但某层元数据期望>0 实际=0（塌缩）
            for _k in ("L1", "L2", "L3"):
                _mc = _kv_all.get((f"{_k.lower()}_count").encode())
                if _mc is None:
                    continue
                try:
                    _exp_n = int(_mc.decode("utf-8", "replace") or 0)
                except Exception as _e425:
                    silent_exc(_e425, where="PulseSnapshot._m68_verify_parquet_deep[425刀1]", level="debug")
                    _exp_n = 0
                if _exp_n > 0 and _lv_counts[_k] == 0:
                    self._log(LogLevel.ERROR,
                              f"[第81批 T1] Parquet 分层校验失败: "
                              f"{_k} 期望={_exp_n} 实际=0（塌缩），回退 JSON")
                    return -1
            return _total
        except Exception as _e:
            self._log(LogLevel.ERROR,
                      f"[第81批 T1] Parquet 完整性校验失败: {type(_e).__name__}: {_e}")
            return -1

    def _m68_parquet_level_counts(self) -> dict:
        """★第80批 T2：统计 Parquet 各层级分区行数（L1/L2/L3）。
        用于加载侧 FAIL-fast 分层保真校验与测试。失败/无数据返回空 dict。"""
        try:
            import pyarrow.parquet as _pq68
        except Exception as _e:
            silent_exc(_e, where="PulseSnapshot._m68_parquet_level_counts[424刀1]", level="debug")
            return {}
        _base = self._m68_parquet_dir()
        if not os.path.isdir(_base):
            return {}
        _counts = {"L1": 0, "L2": 0, "L3": 0}
        try:
            for _lv in ("L1", "L2", "L3"):
                _d = os.path.join(_base, f"evol_level={_lv}")
                if os.path.isdir(_d):
                    _counts[_lv] = _pq68.read_table(_d).num_rows
        except Exception as _e:
            self._log(LogLevel.WARNING,
                      f"[第80批 T2] Parquet 分层计数失败: {type(_e).__name__}: {_e}")
        return _counts

    def _update_saved_nodes_map(self, saved_nodes: list, saved_by: str | None = None):
        """
        ★P0-4新增：更新已保存节点的校验和映射。
        用于增量保存时判断节点是否发生变更。

        ★493.298 刀2：本函数只在**写盘成功后**被调用 ⇒ 在这里清 edges_dirty；
        保存失败路径不会走到这里，变更不会永久丢失。
        """
        self._last_saved_nodes_map = {}
        _m299_cleared = 0
        for _node in saved_nodes:
            self._last_saved_nodes_map[_node.node_id] = getattr(_node, 'checksum', '')
            if getattr(_node, "edges_dirty", False):
                _node.edges_dirty = False
                _m299_cleared += 1
        # ★493.299 刀3b：诊断——只在不保证写 parquet/jsonl 的通道清 dirty 时告警
        if _m299_cleared and saved_by and str(saved_by) not in ("parquet", "jsonl"):
            self._log(LogLevel.WARNING,
                      f"[493.299] edges_dirty 在 {saved_by or 'unknown'} 保存后被清 "
                      f"{_m299_cleared} 个：该通道不写 parquet，请确认 jsonl 可回放")
    def _m231c_guard_ids_after_save(self, nodes) -> set:
        """★493.368 刀1(A137-R1)：保存后 guard 基线 = L1 ids − 已墓碑 ids。"""
        try:
            _l1 = {str(n.node_id) for n in (nodes or [])
                   if str(getattr(n, "evol_level", "")) == "L1"}
            _tomb = self.node_pool._m208_load_tombstone() if self.node_pool else {}
            _tids = {str(k) for k in (_tomb.keys() if isinstance(_tomb, dict) else [])}
            return _l1 - _tids
        except Exception as _e:
            silent_exc(_e, "PulseSnapshot._m231c_guard_ids_after_save", level="debug")
            try:
                return {str(n.node_id) for n in (nodes or [])
                        if str(getattr(n, "evol_level", "")) == "L1"}
            except Exception as _e2:
                silent_exc(_e2, "PulseSnapshot._m231c_guard_ids_after_save.fallback", level="debug")
                return set()

    def _m368_write_manifest(self, blocked: bool) -> None:
        """★493.368 刀5(367补洞)：快照 manifest 原子写（降级/恢复/正常均写）。"""
        try:
            _path = os.path.join(os.path.dirname(self.parquet_dir) or ".",
                                 "snapshot_manifest.json")
            _old = {}
            if os.path.isfile(_path):
                try:
                    with open(_path, encoding="utf-8") as _f:
                        _old = json.load(_f) or {}
                except Exception as _e:
                    silent_exc(_e, "PulseSnapshot._m368_write_manifest.read", level="debug")
                    _old = {}
            if not isinstance(_old, dict):
                _old = {}
            _now = time.time()
            _blk = getattr(self, "_m231c_l1_guard_blocked", None)
            if blocked:
                _since = _old.get("degraded_since") if _old.get("l1_state") == "stale_guard" else _now
                _man = {"l1_state": "stale_guard",
                        "l1_missing": int((_blk or {}).get("unacc", (_blk or {}).get("missing", 0)) or 0),
                        "degraded_since": _since,
                        "last_save_at": _now,
                        "consecutive_degraded": int(_old.get("consecutive_degraded", 0) or 0) + 1}
            else:
                _man = {"l1_state": "ok", "l1_missing": 0, "degraded_since": None,
                        "last_save_at": _now, "consecutive_degraded": 0}
            _man["updated_at"] = _now
            os.makedirs(os.path.dirname(_path) or ".", exist_ok=True)
            _tmp = _path + ".tmp"
            with open(_tmp, "w", encoding="utf-8") as _f:
                json.dump(_man, _f, ensure_ascii=False, indent=2)
            os.replace(_tmp, _path)
        except Exception as _e:
            silent_exc(_e, "PulseSnapshot._m368_write_manifest", level="debug")

    def _m231c_l1_guard(self):
        """★493.231C r3.1：L1 守卫三态。set()=无基线；非空 set=基线；None=守卫不可用。"""
        if hasattr(self, "_m231c_l1_guard_ids"):
            return self._m231c_l1_guard_ids
        if not os.path.isfile(self.l1_snapshot_path):
            self._m231c_l1_guard_ids = set()
            return set()
        try:
            with open(self.l1_snapshot_path, encoding="utf-8") as _f:
                _d = json.load(_f)
            if not isinstance(_d, dict) or not isinstance(_d.get("nodes"), list):
                return None
            _ids = set()
            for _n in _d["nodes"]:
                if not isinstance(_n, dict):
                    return None
                _nid = str(_n.get("node_id") or "")
                if not _nid:
                    return None
                _ids.add(_nid)
        except Exception as _e231c:
            silent_exc(_e231c, where="PulseSnapshot._m231c_l1_guard[unavailable]", level="debug")
            return None
        self._m231c_l1_guard_ids = _ids
        return _ids

    def _m231c_l1_shrink_missing(self, l1_ids):
        """★493.231C r3.1：返回缺失 id 集合；守卫不可用 → None（调用方必须 fail-closed）。"""
        _g = self._m231c_l1_guard()
        if _g is None:
            return None
        try:
            return _g - set(str(x) for x in (l1_ids or []))
        except Exception as _e231c:
            silent_exc(_e231c, where="PulseSnapshot._m231c_l1_shrink_missing", level="debug")
            return None

    def _m231c_auth_path(self) -> str:
        return os.path.join(os.path.dirname(self.l1_snapshot_path) or ".",
                            "l1_shrink_authorization.json")

    def _m231c_cold_ids(self):
        """★493.231C r4e-r3：冷盘 parquet id 集合（按 mtime 缓存，异常降级空集）。"""
        try:
            _d = getattr(self, "_m231c_cold_dir_ids", None)
            _cold = os.path.join(os.path.dirname(self.l1_snapshot_path) or ".", "cold")
            _sig = ()
            if os.path.isdir(_cold):
                _sig = tuple(
                    (os.path.basename(f), os.path.getmtime(f))
                    for f in sorted(
                        os.path.join(dp, fn)
                        for dp, dn, fn in os.walk(_cold)
                        for fn in fn if fn.endswith(".parquet"))
                )
            if isinstance(_d, tuple) and _d[0] == _sig:
                return _d[1]
            _ids = set()
            if _sig:
                import pyarrow.parquet as _pq
                for _dp, _dn, _fn in os.walk(_cold):
                    for _f in _fn:
                        if not _f.endswith(".parquet"):
                            continue
                        try:
                            for _r in _pq.read_table(
                                    os.path.join(_dp, _f), columns=["node_id"]).to_pylist():
                                _ids.add(str(_r.get("node_id") or ""))
                        except Exception as _e:
                            silent_exc(_e, where="PulseSnapshot._m231c_cold_ids", level="debug")
            self._m231c_cold_dir_ids = (_sig, _ids)
            return _ids
        except Exception as _e:
            silent_exc(_e, where="PulseSnapshot._m231c_cold_ids", level="debug")
            return set()

    def note_l1_compacted(self, node_ids, ttl_sec: float = _M231C_COMPACTED_TTL_SEC) -> None:
        """★493.231C r4e-r2：肝压缩删除源 L1 后登记（内存、TTL、上限 2000）。"""
        try:
            _now = time.time()
            _d = getattr(self, "_m231c_compacted_ids", None)
            if not isinstance(_d, dict):
                _d = {}
            _d = {k: v for k, v in _d.items() if _now - float(v or 0) <= float(ttl_sec)}
            for _nid in (node_ids or []):
                _s = str(_nid or "")
                if _s:
                    _d[_s] = _now
            if len(_d) > 2000:
                _keep = sorted(_d.items(), key=lambda kv: kv[1], reverse=True)[:2000]
                _d = dict(_keep)
            self._m231c_compacted_ids = _d
        except Exception as _e:
            silent_exc(_e, where="PulseSnapshot.note_l1_compacted", level="debug")

    def _m231c_classify_missing(self, missing_ids):
        """★493.231C r4e：把缺失分为“压缩晋升”与“真实消失”。"""
        _prom, _comp, _trace, _unacc = set(), set(), set(), set()
        _ck = getattr(self, "_m231c_compacted_ids", None) or {}
        _now_c = time.time()
        _cold_ids = self._m231c_cold_ids()
        try:
            _all = self.node_pool.get_all_including_evicted() if self.node_pool else []
        except Exception as _e:
            silent_exc(_e, where="PulseSnapshot._m231c_classify_missing[pool]", level="debug")
            _all = []
        _by = {str(getattr(n, "node_id", "")): n for n in _all}
        # ★493.368 刀2(A137-R2)：分类前 force 落盘墓碑 + 合并内存墓碑
        try:
            if self.node_pool is not None:
                self.node_pool._m208_flush_tombstone(force=True)
        except Exception as _e368f:
            silent_exc(_e368f, "PulseSnapshot._m231c_classify_missing.flush_tomb", level="debug")
        _tomb = set()
        try:
            _tp = os.path.join(os.path.dirname(self.l1_snapshot_path) or ".",
                               "cold.tombstone.json")
            if os.path.isfile(_tp):
                with open(_tp, encoding="utf-8") as _tf:
                    _tomb = set((json.load(_tf) or {}).keys())
        except Exception as _e2:
            silent_exc(_e2, where="PulseSnapshot._m231c_classify_missing[tomb]", level="debug")
        try:
            _mem_t = getattr(self.node_pool, "_m208_tomb", None) if self.node_pool is not None else None
            if isinstance(_mem_t, dict):
                _tomb |= {str(k) for k in _mem_t.keys()}
        except Exception as _e368m:
            silent_exc(_e368m, "PulseSnapshot._m231c_classify_missing.mem_tomb", level="debug")
        for _mid in (missing_ids or []):
            _n = _by.get(str(_mid))
            _lv = str(getattr(_n, "evol_level", "") or "").upper() if _n else ""
            if _n is not None and _lv in ("L2", "L3", "L4") and str(_mid) not in _tomb:
                _prom.add(str(_mid))
            elif str(_mid) in _ck and _now_c - float(_ck.get(str(_mid)) or 0) <= _M231C_COMPACTED_TTL_SEC:
                _comp.add(str(_mid))
            elif str(_mid) in _tomb or str(_mid) in _cold_ids:
                _trace.add(str(_mid))
            else:
                _unacc.add(str(_mid))
        if _unacc:
            # ★493.316 刀2：让无法解释的缺失自报身份（只加日志，不改 fail-closed 行为）
            try:
                _diag = []
                for _mid in list(_unacc)[:10]:
                    _n = _by.get(str(_mid))
                    _diag.append({
                        "id": str(_mid)[:24],
                        "in_pool": _n is not None,
                        "lv": repr(getattr(_n, "evol_level", None)) if _n else None,
                        "blanked": bool(getattr(_n, "_m70_blanked", False)) if _n else None,
                        "in_tomb": str(_mid) in _tomb,
                        "in_cold": str(_mid) in _cold_ids,
                    })
                self._log(LogLevel.WARNING,
                          f"[493.316 诊断] L1无法解释缺失 unacc={len(_unacc)} "
                          f"guard={getattr(self, '_m316_diag_guard', len(missing_ids or []))} "
                          f"l1={getattr(self, '_m316_diag_l1', 0)} 样本={_diag}")
            except Exception as _e316d:
                silent_exc(_e316d, where="PulseSnapshot._m231c_classify_missing[316diag]",
                           level="warning")
        return _prom, _comp, _trace, _unacc

    def _m231c_authorized_shrink(self, missing_ids, l1_ids):
        """★493.231C r3.3：授权缩容四条件校验；返回 (ok, reason)。"""
        try:
            _p = self._m231c_auth_path()
            if not os.path.isfile(_p):
                return False, "no_auth"
            with open(_p, encoding="utf-8") as _f:
                _a = json.load(_f)
            if not isinstance(_a, dict):
                return False, "consumed_or_bad"
            if _a.get("consumed_at") is not None:
                self._m231c_release_auth("consumed_or_bad")
                return False, "consumed_or_bad"
            if time.time() > float(_a.get("expires_at", 0) or 0):
                self._m231c_release_auth("expired")
                return False, "expired"
            _del = set(str(x) for x in (_a.get("deleted_ids") or []))
            if set(str(x) for x in (missing_ids or [])) != _del:
                return False, "deleted_ids_mismatch"
            if int(_a.get("expected_l1", -1)) != len(set(l1_ids)):
                return False, "expected_l1_mismatch"
            _g = self._m231c_l1_guard()
            if _g is None:
                return False, "guard_unavailable"
            if int(_a.get("base_l1", -1)) - int(_a.get("expected_l1", -1)) != \
                    len(_g) - len(set(l1_ids)):
                return False, "base_delta_mismatch"
            if str(_a.get("reason") or "") != "m198_purge":
                return False, "reason_not_allowed"
            if _a.get("nonce") is None or _a.get("nonce") != getattr(self, "_m231c_auth_nonce", None):
                return False, "nonce_mismatch"
            _tomb_path = os.path.join(os.path.dirname(self.l1_snapshot_path) or ".",
                                      "cold.tombstone.json")
            _tomb = {}
            if os.path.isfile(_tomb_path):
                with open(_tomb_path, encoding="utf-8") as _tf:
                    _tomb = json.load(_tf)
            _created = float(_a.get("created_at", 0) or 0)
            for _mid in _del:
                _e = (_tomb or {}).get(_mid)
                if not isinstance(_e, dict) or str(_e.get("reason") or "") != "m198_purge":
                    return False, f"tomb_missing:{_mid}"
                if float(_e.get("ts", 0) or 0) < _created - 5.0:
                    return False, f"tomb_ts_old:{_mid}"
            return True, ""
        except Exception as _e:
            silent_exc(_e, where="PulseSnapshot._m231c_authorized_shrink", level="debug")
            return False, "error"

    def _m231c_release_auth(self, reason: str) -> None:
        """★493.236 刀5：授权过期/失败 → 标记失效并释放，避免卡死下次授权。"""
        try:
            _p = self._m231c_auth_path()
            if os.path.isfile(_p):
                with open(_p, encoding="utf-8") as _f:
                    _a = json.load(_f)
                if isinstance(_a, dict) and _a.get("consumed_at") is None:
                    _a["consumed_at"] = time.time()
                    _a["invalidated_reason"] = str(reason)
                    # ★493.295 刀6：归档时间戳，避免消费回执只有 reason 没有时刻
                    _a["invalidated_at"] = _a["consumed_at"]
                    _tmp = _p + ".tmp236"
                    with open(_tmp, "w", encoding="utf-8") as _f:
                        json.dump(_a, _f, ensure_ascii=False)
                    os.replace(_tmp, _p)
                    self._log(LogLevel.WARNING,
                              f"[493.236 刀5] 授权失效释放: {reason}")
        except Exception as _e:
            silent_exc(_e, where="PulseSnapshot._m231c_release_auth", level="debug")
        self._m231c_auth_nonce = None
        self._m199_legal_shrink = None
        self._m231c_pending_auth = None

    def _m295_try_consume_auth(self, l1_ids) -> None:
        """493.295 刀6：授权消费回执兜底（不依赖「当前 L1 行数 == expected_l1」）。

        根因：开机清理删掉的 id 已被墓碑登记 ⇒ `_m231c_classify_missing` 归入 traceable，
        `_unacc` 为空 ⇒ `_m231c_pending_auth` 永不置位 ⇒ `consumed_at` 永远不落值。
        这里改为按「deleted_ids 全部不在当前 L1」判定已消费；过期未消费则归档 expired。
        """
        try:
            _p = self._m231c_auth_path()
            if not os.path.isfile(_p):
                return
            with open(_p, encoding="utf-8") as _f:
                _a = json.load(_f)
            if not isinstance(_a, dict) or _a.get("consumed_at") is not None:
                return
            # ★493.297 刀3：先判「做成了没有」，再判过期——两件事正交，不该由时间单方面决定
            _del = {str(x) for x in (_a.get("deleted_ids") or [])}
            if not _del:
                return
            _l1 = {str(x) for x in (l1_ids or [])}
            _expired = time.time() > float(_a.get("expires_at", 0) or 0)
            if _l1 and not (_del & _l1):
                # 做成了：deleted_ids 全部不在当前 L1 ⇒ 记 consumed（即使已过期）
                self._m231c_consume_auth(_l1)
                self._log(LogLevel.INFO,
                          f"[493.297] 授权消费回执: deleted={len(_del)} 已全部不在 L1，"
                          f"写 consumed_at（expired={_expired}）")
                return
            if _expired:
                # 没做成（仍有条在库 / l1_ids 为空）且窗口已关 ⇒ 归档 expired
                self._m231c_release_auth("expired")
                self._log(LogLevel.INFO,
                          "[493.297] 授权过期归档: invalidated_reason=expired")
            return
        except Exception as _e:
            silent_exc(_e, where="PulseSnapshot._m295_try_consume_auth", level="debug")

    def _m231c_consume_auth(self, l1_ids):
        """★493.231C r3.3：消费授权（写 consumed_at）、刷新基线、清合法缩容标记。"""
        try:
            _p = self._m231c_auth_path()
            _a = {}
            if os.path.isfile(_p):
                with open(_p, encoding="utf-8") as _f:
                    _a = json.load(_f)
            _a["consumed_at"] = time.time()
            _tmp = _p + ".tmp231c"
            with open(_tmp, "w", encoding="utf-8") as _f:
                json.dump(_a, _f, ensure_ascii=False)
            os.replace(_tmp, _p)
        except Exception as _e:
            silent_exc(_e, where="PulseSnapshot._m231c_consume_auth", level="debug")
        self._m231c_l1_guard_ids = set(str(x) for x in (l1_ids or []))
        self._m199_legal_shrink = None
        self._m231c_auth_nonce = None
        self._m231c_pending_auth = None

    def save_l1(self) -> bool:
        """
        独立保存L1节点快照。
        将所有非临时L1节点写入独立文件，与L2/L3/L4主快照分离。
        """
        # ★P1修复：并发写竞态加锁（RLock 可重入，save() 内部调用时不会死锁）
        with self._lock:
            return self._save_l1_locked()

    def _save_l1_locked(self) -> bool:
        """save_l1() 的实际逻辑（已持有 self._lock）。"""
        # ★第44批 T4（P2-290）：写盘守卫
        if not self._m44_write_allowed():
            return False
        if self.node_pool is None:
            return False

        all_nodes = self.node_pool.get_all_including_evicted()
        l1_nodes = [n for n in all_nodes
                    if n.evol_level == PulseNode.EVOL_L1
                    and not getattr(n, 'ephemeral', False)]

        # ★493.231C r3.1：守卫不可用 → 拒绝保存（fail-closed）
        _guard231c = self._m231c_l1_guard()
        if _guard231c is None:
            self._log(LogLevel.ERROR, "[493.231C r3.1] L1缩水守卫不可用，拒绝保存")
            return False
        if not l1_nodes:
            # 空池：全部缺失若都是“压缩晋升”→ 允许（r4e）；否则拒绝
            if _guard231c:
                self._m316_diag_guard = len(_guard231c)
                self._m316_diag_l1 = 0
                _p0, _c0, _t0, _u0 = self._m231c_classify_missing(_guard231c)
                if _u0:
                    self._log(LogLevel.ERROR,
                              f"[493.231C r3.1] L1快照拒绝缩水: 缺 {len(_u0)}/"
                              f"{len(_guard231c)}（空池,unaccounted）")
                    return False
                self._log(LogLevel.INFO,
                          f"[493.231C r4e-r3] L1守卫放行: promoted={len(_p0)} "
                          f"compacted={len(_c0)} traceable={len(_t0)} "
                          f"missing={len(_guard231c)} guard={len(_guard231c)} -> L1=0")
                self._m231c_l1_guard_ids = set()
        _l1_ids_now = {n.node_id for n in l1_nodes}
        _miss231c = _guard231c - _l1_ids_now
        if _miss231c:
            self._m316_diag_guard = len(_guard231c)
            self._m316_diag_l1 = len(_l1_ids_now)
            _prom231c, _comp231c, _trace231c, _unacc231c = self._m231c_classify_missing(_miss231c)
            if _prom231c or _comp231c or _trace231c:
                self._log(LogLevel.INFO,
                          f"[493.231C r4e-r3] L1守卫放行: promoted={len(_prom231c)} "
                          f"compacted={len(_comp231c)} traceable={len(_trace231c)} "
                          f"missing={len(_miss231c)} guard={len(_guard231c)} "
                          f"-> L1={len(_l1_ids_now)}")
            _ok231c = True
            _why231c = ""
            if _unacc231c:
                _ok231c, _why231c = self._m231c_authorized_shrink(_unacc231c, _l1_ids_now)
            if not _ok231c:
                self._log(LogLevel.ERROR,
                          f"[493.231C r3.1] L1快照拒绝缩水: 缺 {len(_miss231c)}/"
                          f"{len(_guard231c)}（{_why231c}）")
                return False
            self._log(LogLevel.INFO,
                      f"[493.231C r3.3] 授权缩容放行: 缺{len(_miss231c)}/"
                      f"{len(_guard231c)} -> {len(_l1_ids_now)}, nonce="
                      f"{getattr(self, '_m231c_auth_nonce', '')}")

        snapshot = {
            "version": "v9.5",
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "l1_count": len(l1_nodes),
            "nodes": [node.to_dict() for node in l1_nodes],
        }

        # ★第102批 T-102a：L1 落盘前过滤悬空边
        if _m102_dangling_guard_on():
            try:
                _m102_side = self._m102_sidecar_node_ids()
                if _m102_side is not None:
                    _srm, _lrm, _kn = _m102_filter_dangling_edges(
                        snapshot, _m102_side)
                    if _srm or _lrm:
                        self._log(LogLevel.INFO,
                                  f"[第102批 T-102a] L1落盘过滤悬空边: "
                                  f"sem={_srm} linked={_lrm}")
            except Exception as _e:
                self._log(LogLevel.WARNING,
                          f"[第102批 T-102a] L1悬空边过滤异常(已忽略): "
                          f"{type(_e).__name__}: {_e}")

        try:
            l1_dir = os.path.dirname(self.l1_snapshot_path)
            if l1_dir and not os.path.exists(l1_dir):
                os.makedirs(l1_dir, exist_ok=True)

            tmp_fd, tmp_path = tempfile.mkstemp(
                suffix=".json", prefix="l1_snapshot_", dir=l1_dir or "."
            )
            with os.fdopen(tmp_fd, "w", encoding="utf-8") as f:
                json.dump(snapshot, f, ensure_ascii=False, indent=2)

            # ★472刀3（台账 D3/F2）：纯 os.replace 原子覆盖。
            #   前置 os.remove 制造了「已删旧档、新档未就位」的崩溃窗口（此刻进程死 ⇒ 快照没了），
            #   且目标被占用时会先删成功再替换失败。主路径第 80 批 T4 已改，这三处漏改。
            #   同一模式必须一次修完（F 类「修一半」的直接来源）。
            os.replace(tmp_path, self.l1_snapshot_path)
            # ★493.231C r4e：保存成功后重定基线
            self._m231c_l1_guard_ids = self._m231c_guard_ids_after_save(l1_nodes)

            self._log(LogLevel.DEBUG, f"L1快照保存完成: {len(l1_nodes)} 个L1节点")
            # ★424刀2：落盘后立刻对账（只做便宜的两项：文件自洽 + 本应写入数 vs 实际条数）。
            #   真不一致 ⇒ WARNING；对账自身出任何问题都只静默留痕，绝不影响本次保存结果。
            try:
                from nucleus.mnemosyne import knowledge_count_reconcile as _m424_kc
                # ★ 从 l1_snapshot_path 推项目根，**不能用 __file__**：
                #   隔离验证时 snapshot_path 已改到 tmp/，用 __file__ 会去对账**生产**文件，
                #   打出假 WARNING（424 实测踩到）。
                _m424_root = os.path.dirname(os.path.dirname(os.path.dirname(
                    os.path.abspath(self.l1_snapshot_path))))
                _m424_res = _m424_kc.reconcile(
                    _m424_root,
                    node_pool=self.node_pool,
                    wrote_count=len(snapshot.get("nodes", [])),
                    at_write=True,
                )
                if _m424_res.get("status") == "mismatch":
                    self._log(LogLevel.WARNING,
                              "[424刀2] L1 落盘对账不一致: %s"
                              % [d["code"] for d in _m424_res.get("diffs", [])])
            except Exception as _e:
                silent_exc(_e, where="PulseSnapshot._save_l1_locked[424刀2-对账]", level="debug")
            return True
        except Exception as e:
            self._log(LogLevel.ERROR, f"L1快照保存失败: {e}")
            return False

    def load_l1(self) -> list[PulseNode]:
        """
        独立加载L1节点快照。
        如果L1快照文件不存在或损坏，返回空列表（不阻塞启动）。
        """
        if not os.path.exists(self.l1_snapshot_path):
            return []

        try:
            data = safe_read_json(self.l1_snapshot_path, default={})
            # ★493.231C r3.2：结构校验——坏 JSON/缺 nodes/非 list ⇒ 守卫不可用
            if (not isinstance(data, dict)
                    or "nodes" not in data
                    or not isinstance(data.get("nodes"), list)):
                self._log(LogLevel.ERROR,
                          "[493.231C r3.2] L1快照结构异常，guard 不可用（保存将拒绝覆盖）")
                self._m231c_l1_guard_ids = None
                return []
            nodes_data = data["nodes"]
            restored = []
            _raw_ids = set()
            _missing_ids = 0
            for node_dict in nodes_data:
                # ★493.231C r3.1：guard 用原始 node_id（解析失败也保留）
                _raw_nid = str((node_dict or {}).get("node_id") or "") \
                    if isinstance(node_dict, dict) else ""
                if _raw_nid:
                    _raw_ids.add(_raw_nid)
                else:
                    _missing_ids += 1
                try:
                    node = PulseNode.from_dict(node_dict)
                    # ★493.196B：L1 快照里的节点是持久化遗留，不得被首存 ephemeral 过滤器吃掉
                    node.ephemeral = False
                    restored.append(node)
                except Exception as e:
                    self._log(LogLevel.WARNING, f"L1节点恢复失败，已跳过: {e}")

            # ★493.231C r3.1：原始 id 建 guard；无法建立可靠 guard → None（保存侧拒绝覆盖）
            if _missing_ids:
                self._log(LogLevel.ERROR,
                          f"[493.231C r3.1] L1快照有 {_missing_ids} 条记录缺 node_id，"
                          "guard 不可用（保存将拒绝覆盖）")
                self._m231c_l1_guard_ids = None
            else:
                self._m231c_l1_guard_ids = _raw_ids
            self._log(LogLevel.INFO, f"L1快照加载完成: {len(restored)} 个L1节点")
            return restored
        except Exception as e:
            self._log(LogLevel.WARNING, f"L1快照加载失败: {e}")
            # ★493.231C r3.2：文件存在但读取/解析异常 ⇒ 守卫不可用
            self._m231c_l1_guard_ids = None
            return []
    def _atomic_write_with_rotation(self, snapshot: dict[str, Any],
                                     compact: bool = True,
                                     rotate: bool = True) -> None:
        """
        P1-3: 原子写入 + 历史轮转。
        
        1. 将当前快照文件重命名为备份（如果存在，rotate=True 时）
        2. 原子写入新快照
        3. 清理超过保留上限的旧备份（rotate=True 时）
        
        ★v29 性能优化（14.44）：
            - compact=True（默认）：json.dump 去掉 indent=2，改用紧凑模式。
              实测 209MB/7963 节点：indent=2 dump 6.96s → 紧凑 dump 2.16s（快 3.2x），
              文件体积 201MB → 144MB。加载器 json.load 对两种格式完全兼容，零冲突。
            - rotate=False：增量保存不产生 .bak 轮转，避免大文件 rename + 重写两次。
              增量本意是「只写变更」，但 JSON 是整体文件无法局部更新，只能整体重写——
              去掉轮转可省去 209MB 文件的第二次磁盘写。原子性由 tempfile + os.replace 保证。
        """
        snapshot_dir = os.path.dirname(self.snapshot_path)
        if snapshot_dir and not os.path.exists(snapshot_dir):
            os.makedirs(snapshot_dir, exist_ok=True)

        # ===== 轮转：将当前文件重命名为备份（仅 rotate=True） =====
        if rotate and os.path.exists(self.snapshot_path):
            timestamp = time.strftime("%Y%m%d_%H%M%S")
            backup_path = f"{self.snapshot_path}.{timestamp}.bak"
            try:
                os.rename(self.snapshot_path, backup_path)
            except Exception as e:
                self._log(LogLevel.WARNING,
                          f"快照轮转备份失败(无回退副本): {e}")

        # ===== 原子写入新快照 =====
        # ===== ★第102批 T-102a：落盘前引用完整性过滤（悬空边不落盘） =====
        if _m102_dangling_guard_on():
            try:
                _m102_side = self._m102_sidecar_node_ids()
                if _m102_side is not None:
                    _srm, _lrm, _kn = _m102_filter_dangling_edges(
                        snapshot, _m102_side)
                    if _srm or _lrm:
                        self._log(LogLevel.INFO,
                                  f"[第102批 T-102a] 落盘过滤悬空边: "
                                  f"sem={_srm} linked={_lrm} (已知节点={_kn})")
            except Exception as _e:
                self._log(LogLevel.WARNING,
                          f"[第102批 T-102a] 悬空边过滤异常(已忽略): "
                          f"{type(_e).__name__}: {_e}")

        tmp_fd, tmp_path = tempfile.mkstemp(
            suffix=".json",
            prefix="snapshot_",
            dir=snapshot_dir or "."
        )

        try:
            with os.fdopen(tmp_fd, "w", encoding="utf-8") as f:
                if compact:
                    json.dump(snapshot, f, ensure_ascii=False)
                else:
                    json.dump(snapshot, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            # ★338刀1：全量保存同样要先废索引（同 4a 理由，此为 _full_save 路径）。
            snapshot_index.invalidate(self.snapshot_path, "_full_save 全量重写前失效")
            # ★第80批 T4：纯 os.replace 原子覆盖（Windows 可直接覆盖已存在目标，
            #   前置 os.remove 冗余且目标被锁时会抛错；原子替换保证崩溃窗口最小）。
            os.replace(tmp_path, self.snapshot_path)
        except Exception:
            # ★第80批 T4：写失败保留 tmp 副本供恢复（不再无条件删除），
            #   重命名为带时间戳 .failed 副本，便于崩溃后人工/自动恢复。
            try:
                if os.path.exists(tmp_path):
                    _failed = f"{tmp_path}.failed_{time.strftime('%Y%m%d_%H%M%S')}"
                    os.rename(tmp_path, _failed)
                    self._log(LogLevel.ERROR, f"[第80批 T4] 快照写入失败，保留临时副本供恢复: {_failed}")
            except Exception as e:
                silent_exc(e, "nucleus/mnemosyne/PulseSnapshot.py:1591", level="warning")
            raise

        # ===== 清理旧备份（仅 rotate=True） =====
        if rotate:
            self._cleanup_old_backups()

    def _cleanup_old_backups(self):
        """P1-3: 清理超过保留上限的旧备份文件"""
        snapshot_dir = os.path.dirname(self.snapshot_path) or "."
        base_name = os.path.basename(self.snapshot_path)

        backups = []
        try:
            for fname in os.listdir(snapshot_dir):
                if fname.startswith(base_name) and ".bak" in fname:
                    fpath = os.path.join(snapshot_dir, fname)
                    backups.append((os.path.getmtime(fpath), fpath))
        except Exception as e:
            silent_exc(e, where="nucleus.mnemosyne.PulseSnapshot::_cleanup_old_backups L1628", level="debug")
            return

        backups.sort(reverse=True)  # 按时间倒序

        # 删除超过上限的备份
        for _, fpath in backups[self._max_backups:]:
            try:
                os.remove(fpath)
            except Exception as e:
                self._log(LogLevel.DEBUG, f"清理异常已忽略: {type(e).__name__}: {e}")

    # ========== 加载（P1-3 改造：损坏时自动回退） ==========

    def load(self, full_load: bool = True):
        """★第67批 T2：加载 = 原加载逻辑 + 增量日志重放。
        ★异常时退化为纯全量快照 —— 增量日志损坏绝不影响框架启动。"""
        # ★主线第68批 T1/P0：Parquet 主存储优先。
        #   命中则**完全不读** 479MB 的 JSON（这是主存储的核心收益）；
        #   未命中/失败 → 回退原 JSON 加载路径，零回归。
        self._m68_last_load_source = "json"
        _src = self._m160_load_source()
        # ★342刀1：`full_load=False` 时**先走懒加载**，不再被下面 parquet 分支吃掉参数。
        #   340B 实证的根因就在这里：`elif _src == "parquet":` 直接 `_nodes = _pq`
        #   （全量 list），`full_load` 参数整个失效 ⇒ `_load_lazy()` →
        #   `LazySnapshotView` → `snapshot_index.save()` 整条链**生产永不执行**
        #   （索引文件全仓不存在 / health=unknown / 零行 max_cache 收敛）。
        #   失败或空视图 ⇒ 返回 None，落回原分支（全量），零回归。
        _m342_lz = self._m342_try_lazy_load(full_load, _src)
        if _m342_lz is not None:
            _nodes = _m342_lz
        elif _src == "json":
            _nodes = self._load_internal(full_load)
        elif _src == "parquet":
            _pq = self._m81_load_parquet_unified()
            if _pq:
                # ★第80批 T2：FAIL-fast 分层保真校验（同原 parquet 路径）。
                _pq_disk_l2l3 = sum(self._m68_parquet_level_counts().get(_k, 0)
                                    for _k in ("L2", "L3"))
                _mem_l2l3 = sum(1 for _n in _pq
                                if str(getattr(_n, "evol_level", "")).upper() in ("L2", "L3"))
                if _pq_disk_l2l3 > 0 and _mem_l2l3 == 0:
                    self._log(LogLevel.ERROR,
                              f"[第80批 T2] Parquet 分层塌缩检测：磁盘 L2/L3={_pq_disk_l2l3} "
                              f"但内存 L2/L3=0，拒绝采用 Parquet，回退 JSON 加载")
                    _pq = None
                if _pq:
                    self._m68_last_load_source = "parquet"
                    self._log(LogLevel.INFO,
                              f"[第68批] 从 Parquet 主存储加载 {len(_pq)} 个节点"
                              f"（JSON 未读取）")
                    _nodes = _pq
                else:
                    _nodes = self._load_internal(full_load)
            else:
                _nodes = self._load_internal(full_load)
        else:  # dual
            _pq = self._m81_load_parquet_unified() or []
            _js = self._load_internal(full_load) or []
            _nodes = self._m160_merge_dual(_pq, _js)
        try:
            if self._m67_incremental_log_enabled():
                if self._m342_is_lazy_view(_nodes):
                    # ★342刀1：视图只读，重放需要可变的 node_id 集合 ⇒ 现有实现会把
                    #   整份视图**物化成 list**（实测 658MB/13543 节点一遍 131s），
                    #   懒加载收益归零。故此处显式跳过并留痕 —— 语义代价是
                    #   「本次加载未重放增量日志」，不许静默。
                    self._log(LogLevel.WARNING,
                              "[342刀1] 懒加载视图跳过增量日志重放（视图只读，重放会物化"
                              "整份快照）；本次加载不含增量变更，下次全量加载/落盘后对齐")
                else:
                    _nodes = self._m67_apply_incremental_log(_nodes)
        except Exception as _e:
            self._log(LogLevel.WARNING,
                      f"[第67批] 增量日志应用失败，退回全量快照: {type(_e).__name__}: {_e}")
        # ★第70批 T4.1：冷热加载 —— L1 全量、L2/L3 仅元数据。
        #   失败/关闭 → 原样返回全量节点，绝不丢数据（零回归优先于省内存）。
        try:
            _nodes = self._m70_apply_hot_cold_load(_nodes)
        except Exception as _e70:
            self._log(LogLevel.WARNING,
                      f"[第70批] 冷热加载失败，退回全量加载: {type(_e70).__name__}: {_e70}")
        # ★480 刀13：Parquet 主存储不携带元状态 ⇒ 这里**只补空**。
        #   若上面任何一条路径已经读到了 extra_state，绝不覆盖。
        self._m480_restore_meta_state_if_empty()
        # ★493.196B-3：加载完成 ⇒ 启动阶段置 ready
        self._m196_startup_phase = "ready"
        return _nodes

    # ============ ★480 刀13：元状态独立落盘 / 兜底恢复 ============
    @staticmethod
    def _m480_meta_state_on() -> bool:
        """灰度（缺省开；显式 False ⇒ 不写也不读，逐字回到改前）。"""
        try:
            import config as _c480m
            _v = getattr(_c480m, "ENABLE_M480_META_STATE", True)
            if _v is None:
                return True
            if isinstance(_v, str):
                return _v.strip().lower() in ("1", "true", "yes", "on")
            return bool(_v)
        except Exception as _e480m:
            silent_exc(_e480m, where="PulseSnapshot._m480_meta_state_on", level="debug")
            return True

    def _m480_save_meta_state(self) -> bool:
        """★480 刀13：把元状态写进独立小文件（原子替换，失败只留痕）。

        写什么 / 不写什么：只写**跨重启必须继承**的少量元状态。
        节点正文仍归 Parquet 管，不在这里重复存（否则又变回大 JSON）。
        """
        if not self._m480_meta_state_on():
            return False
        try:
            _p = getattr(self, "meta_state_path", "")
            if not _p:
                return False
            _dir = os.path.dirname(_p) or "."
            os.makedirs(_dir, exist_ok=True)
            _payload = {
                "schema": "snapshot_meta_state/480.v1",
                "saved_at": time.time(),
                "extra_state": self._extra_state,
                "node_list_checksum": getattr(self, "_last_saved_checksum", ""),
                "inference_cache": dict(getattr(self, "inference_cache", {}) or {}),
            }
            _tmp = _p + ".m480.tmp"
            with open(_tmp, "w", encoding="utf-8") as _f:
                json.dump(_payload, _f, ensure_ascii=False)
                _f.flush()
                os.fsync(_f.fileno())
            os.replace(_tmp, _p)
            return True
        except Exception as _e:
            silent_exc(_e, where="PulseSnapshot._m480_save_meta_state", level="warning")
            try:
                self._log(LogLevel.WARNING,
                          f"[480刀13] 元状态落盘失败（不影响主快照）: {type(_e).__name__}: {_e}")
            except Exception as _le:
                silent_exc(_le, where="PulseSnapshot._m480_save_meta_state 日志", level="debug")
            return False

    def _m480_restore_meta_state_if_empty(self) -> bool:
        """★480 刀13：`_extra_state` 为空时从小文件兜底恢复。

        **只补空**：主 JSON 路径若已读到元状态，这里一个字都不改
        （否则会把「刚读到的新值」用「上次的旧值」盖掉）。
        """
        if not self._m480_meta_state_on():
            return False
        if getattr(self, "_extra_state", None):
            return False
        try:
            _p = getattr(self, "meta_state_path", "")
            if not _p or not os.path.exists(_p):
                return False
            with open(_p, encoding="utf-8") as _f:
                _d = json.load(_f)
            if not isinstance(_d, dict):
                return False
            _es = _d.get("extra_state")
            if isinstance(_es, dict) and _es:
                self._extra_state = _es
                if not getattr(self, "_last_saved_checksum", ""):
                    self._last_saved_checksum = str(_d.get("node_list_checksum") or "")
                _ic = _d.get("inference_cache")
                if isinstance(_ic, dict) and _ic and not getattr(self, "inference_cache", None):
                    self.inference_cache = _ic
                try:
                    self._log(LogLevel.INFO,
                              f"[480刀13] 元状态已从 {os.path.basename(_p)} 恢复："
                              f"extra_state 键={len(_es)}")
                except Exception as _le:
                    silent_exc(_le, where="PulseSnapshot._m480_restore 日志", level="debug")
                return True
            return False
        except Exception as _e:
            silent_exc(_e, where="PulseSnapshot._m480_restore_meta_state_if_empty",
                       level="warning")
            return False

    def _m342_try_lazy_load(self, full_load: bool, src: str):
        """★342刀1：`full_load=False` 的懒加载入口 —— 返回 view，或 None（调用方回退全量）。

        为什么单独成方法：`load()` 里的三选一分支（json/parquet/dual）都直接产出
        **全量 list**，懒加载只能在这三条分支**之前**插队，否则一定被吃掉。
        把插队逻辑收在一处，`load()` 的 diff 才只有三行、回归面才看得清。

        ★ 四种回退到全量的情形（都留痕，不静默）：
          1. `full_load=True`               —— 调用方没要求懒加载。
          2. `_load_lazy()` 抛异常          —— 索引/文档损坏，退回全量（原有语义）。
          3. 视图长度为 0                   —— 空视图当「不可用」而不是「真的没节点」。
          4. 视图缺 iter_nodes/index_status  —— 协议不符，不敢往下游放。

        Args:
            full_load: `load()` 收到的同名参数。
            src: `_m160_load_source()` 的结果，仅用于留痕（parquet/json/dual）。

        Returns:
            `LazySnapshotView` 或 `None`。
        """
        if full_load:
            return None
        try:
            _view = self._load_lazy()
        except Exception as _e342:
            self._log(LogLevel.WARNING,
                      f"[342刀1] 懒加载失败，回退全量（src={src}）: "
                      f"{type(_e342).__name__}: {_e342}")
            return None
        if not self._m342_is_lazy_view(_view):
            self._log(LogLevel.WARNING,
                      f"[342刀1] 懒加载返回类型不符协议"
                      f"（src={src} type={type(_view).__name__}），回退全量")
            return None
        _n342 = len(_view)
        if _n342 <= 0:
            self._log(LogLevel.WARNING,
                      f"[342刀1] 懒加载视图为空（src={src}），判为不可用并回退全量")
            try:
                _view.close()
            except Exception as _ce342:
                silent_exc(_ce342,
                           where="nucleus.mnemosyne.PulseSnapshot::_m342_try_lazy_load close", level="debug")
            return None
        self._log(LogLevel.INFO,
                  f"[342刀1] 懒加载生效 src={src} nodes={_n342} "
                  f"index_status={getattr(_view, 'index_status', 'unknown')} "
                  f"max_cache={getattr(_view, 'max_cache', '?')}")
        return _view

    @staticmethod
    def _m342_is_lazy_view(nodes) -> bool:
        """★342刀1：是否为懒加载视图（显式类型判定，不靠属性名猜）。

        判定用 `isinstance` 而非 `hasattr`：视图协议以外的对象（比如把 list 包了
        一层 iter_nodes 的适配器）不该被当成视图跳过增量日志 —— 那会静默丢变更。
        """
        try:
            from nucleus.mnemosyne.lazy_snapshot import LazySnapshotView
        except Exception as _ie342:
            silent_exc(_ie342,
                       where="nucleus.mnemosyne.PulseSnapshot::_m342_is_lazy_view import", level="debug")
            return False
        return isinstance(nodes, LazySnapshotView)

    def _m70_hot_cold_enabled(self) -> bool:
        """★第70批 T4.1：冷热加载开关（默认开）。"""
        try:
            import config as _m70c
            return bool(getattr(_m70c, "SNAPSHOT_HOT_COLD_LOAD", True))
        except Exception as e:
            silent_exc(e, where="nucleus.mnemosyne.PulseSnapshot::_m70_hot_cold_enabled L1680", level="debug")
            return True

    def _m70_apply_hot_cold_load(self, nodes):
        """★第70批 T4.1 + ★162批刀2：对已加载的节点做冷热分级。

        - L1（热）   ：保持不变，完整 value 常驻内存。
        - L2 / L3    ：清掉大字段（value/linked_nodes），只留元数据，
                       并登记到 ``self._m70_lazy_ids``，供后续按需补全。
        - 懒加载路径（nodes 为 LazySnapshotView）：该视图未实现 __iter__，
          直接 ``for _n in nodes`` 会抛 TypeError，被 load() 捕获后原样返回，
          导致 SNAPSHOT_HOT_COLD_LOAD=True 形同未开启（162批刀2 复现）。
          改为按视图协议 iter_nodes() 迭代并就地分级，分级结果随视图 LRU
          缓存持久化；返回原视图以维持 full_load=False 的懒加载契约（测试依赖）。
        ★安全边界：只清**可重建**的大字段；node_id / evol_level /
          space_path / keywords 一律保留，否则下游按路径/层级检索会失效。
        ★降级：任何异常/非可迭代输入都会被 load() 捕获（或本方法内部兜底）
          退回全量加载，并产出可观测标记，不会丢节点。
        """
        self._m70_lazy_ids = set()
        self._m70_lazy_node_map = {}
        if not self._m70_hot_cold_enabled():
            return nodes
        self._m70_hot_load_stats = {"total": 0, "hot": 0, "lazy": 0}
        _iterable, _is_view = self._m70_resolve_node_iterable(nodes)
        if _iterable is None:
            # 无法按视图协议迭代（非预期输入）→ 兜底原样返回，但产出可观测标记
            self._m70_hot_load_stats["degraded"] = True
            self._m70_hot_load_stats["reason"] = "non_iterable_input"
            self._log(LogLevel.WARNING,
                      f"[第162批刀2] 冷热加载：输入非可迭代节点序列（{type(nodes).__name__}），"
                      "跳过分级维持原样返回（降级可观测）")
            return nodes
        try:
            _out = []
            for _n in _iterable:
                _lvl = str(getattr(_n, "evol_level", "") or "").upper()
                self._m70_hot_load_stats["total"] += 1
                if _lvl == "L1":
                    self._m70_hot_load_stats["hot"] += 1
                    if not _is_view:
                        _out.append(_n)
                    continue
                # L2/L3 → 转轻量：清大字段，留元数据
                try:
                    # ★第80批 T5：清空前留存原值 + 置标记（双保险）。
                    #   即使开关漏配导致 _m70_apply_hot_cold_load 误触发清空，save 时
                    #   to_dict 会用 _m70_keep 还原写盘，盘上 value/linked_nodes 不被空值覆盖。
                    if not getattr(_n, "_m70_blanked", False):
                        _n._m70_keep = {
                            "value": getattr(_n, "value", ""),
                            "linked_nodes": getattr(_n, "linked_nodes", []),
                        }
                        _n._m70_blanked = True
                    if hasattr(_n, "value"):
                        _n.value = ""
                        if hasattr(_n, "_update_checksum"):
                            _n._update_checksum()
                        else:
                            self._logger.debug(
                                f"[493.265] 节点缺少 _update_checksum，checksum 未刷新: "
                                f"{getattr(_n, 'node_id', '?')} ({type(_n).__name__})")
                    if hasattr(_n, "linked_nodes"):
                        _n.linked_nodes = []
                    try:
                        self._m70_lazy_ids.add(getattr(_n, "node_id", ""))
                    except Exception as e:
                        silent_exc(e, "nucleus/mnemosyne/PulseSnapshot.py:1725", level="warning")
                    self._m70_lazy_node_map[getattr(_n, "node_id", "")] = _n
                    self._m70_hot_load_stats["lazy"] += 1
                except Exception as e:
                    silent_exc(e, where="nucleus.mnemosyne.PulseSnapshot::_m70_apply_hot_cold_load L1748", level="debug")
                if not _is_view:
                    _out.append(_n)
            _st = self._m70_hot_load_stats
            self._log(LogLevel.INFO,
                      f"[第70批] 冷热加载: 共{_st['total']} 热(L1)={_st['hot']} "
                      f"懒加载(L2/L3)={_st['lazy']}"
                      + ("" if not _is_view else " [懒加载视图协议]"))
            # 懒加载视图：分级已就地作用于视图缓存中的节点，返回原视图维持契约。
            if _is_view:
                return nodes
            return _out
        except Exception as e:
            silent_exc(e, where="nucleus.mnemosyne.PulseSnapshot::_m70_apply_hot_cold_load L1756", level="debug")
            return nodes

    def _m70_resolve_node_iterable(self, nodes):
        """★162批刀2：将输入节点统一解析为可迭代序列 + 是否视图标记。

        - LazySnapshotView：**限制** max_cache 到固定上限（★337批刀3 订正），
          返回其 iter_nodes() 生成器，is_view=True。

        ★337批刀3 为什么改（337前置§0-2）：162 批原实现是"提升 max_cache 以容纳
        全部节点（避免 LRU 逐出导致分级结果丢失）"，实际后果是 **LRU 上限 = 全量**
        ⇒ 懒加载形同虚设（活体 `13044 节点进内存, 0 冷节点落磁盘按需召回`）。
        现改为 `min(_M337_LAZY_CACHE_MAX, 节点数)`：节点少时自然全量，节点多时
        才真正驱逐。被驱逐的节点**可回载**（`get_node` 按需 seek 单节点反序列化，
        另有 `set_cold_recall_source` 注册的冷存批量召回兜底），故不丢结果。
        - list / tuple：原样返回，is_view=False。
        - 其他可迭代（生成器 / 自定义视图）：包成 list 返回。
        - 不可迭代：返回 (None, False)，由调用方兜底原样返回并打标记。
        """
        try:
            from nucleus.mnemosyne.lazy_snapshot import LazySnapshotView
        except Exception as _imp_err:
            silent_exc(_imp_err,
                      where="nucleus.mnemosyne.PulseSnapshot::_m70_resolve_node_iterable import", level="debug")
            return None, False
        if isinstance(nodes, LazySnapshotView):
            # ★337批刀3：撤"抬全量"，改固定上限；**只降不升**（任何路径不得再抬全量）
            try:
                _total = len(getattr(nodes, "_spans", []))
                _cap = _M337_LAZY_CACHE_MAX
                if _total > 0:
                    _cap = min(_cap, _total)   # 小图等效全量；大图才真正懒
                _cur = int(getattr(nodes, "max_cache", 0) or 0)
                # ★342刀1：把 logger 的取用提到分支外，并用**同一个前缀**打两条分支。
                #   原实现只在「确实收敛了」时打 `[337内存] 懒加载 max_cache 收敛`，
                #   而 `_load_lazy()` 恒以 max_cache=1000 构造视图（上限 2000）
                #   ⇒ `_cur > _cap` **恒为假** ⇒ 该行**结构性永不出现**，
                #   「max_cache ≤2000 生效」这条判据也就永远无从取证
                #   （340B V3「未生效」有一半是留痕口径问题，不是配置问题）。
                #   现在两条分支都打，用 changed= 显式标记区分「真收敛」与「本就在限内」，
                #   读方不必在理由字符串里找关键字。
                _lg337 = getattr(self, "_logger", None) or get_module_logger("PulseSnapshot")
                _changed337 = bool(_cur <= 0 or _cur > _cap)
                if _changed337:
                    nodes.max_cache = _cap
                    _lg337.info(
                        "[337内存] 懒加载 max_cache 收敛: %s -> %d（全量=%d 节点）"
                        " changed=True ⇒ 撤抬全量，超出部分按需回载",
                        _cur if _cur > 0 else "unset", _cap, _total)
                else:
                    # 已在限内（或更小）：不动 —— 只降不升，避免与其他路径打架
                    nodes.max_cache = _cur
                    _lg337.info(
                        "[337内存] 懒加载 max_cache 收敛: %d -> %d（全量=%d 节点）"
                        " changed=False ⇒ 本就在限内（上限=%d），按需逐出/回载",
                        _cur, _cur, _total, _M337_LAZY_CACHE_MAX)
            except Exception as _mc_err:
                silent_exc(_mc_err,
                          where="nucleus.mnemosyne.PulseSnapshot::_m70_resolve_node_iterable max_cache", level="debug")
            return nodes.iter_nodes(), True
        if isinstance(nodes, (list, tuple)):
            return nodes, False
        try:
            _iter = list(nodes)
        except TypeError as _te:
            silent_exc(_te,
                      where="nucleus.mnemosyne.PulseSnapshot::_m70_resolve_node_iterable non-iterable", level="debug")
            return None, False
        return _iter, False

    def set_cold_recall_source(self, recall_fn) -> None:
        """★第81批 T2：注册冷存批量召回源（如 PulseNodePool.recall_cold_nodes_batch）。

        懒加载节点 _m70_keep 丢失、需从真冷存取回正文/链接时调用。
        """
        self._m70_cold_recall_fn = recall_fn

    def _materialize_lazy_node(self, node) -> bool:
        """★第81批 T2：按需回填单个懒加载节点的正文（value/linked_nodes）。

        返回 True=已回填或本就完整；False=无法恢复（fail-closed，ERROR 可见，不静默丢）。
        优先级：① 节点自身 _m70_keep（内存，零 IO）→ ② 注册的真冷存召回源 → ③ 失败 ERROR。
        """
        if node is None:
            return False
        if not getattr(node, "_m70_blanked", False):
            return True  # 本就完整，无需回填
        _nid = getattr(node, "node_id", "")
        _keep = getattr(node, "_m70_keep", None)
        if isinstance(_keep, dict) and ("value" in _keep or "linked_nodes" in _keep):
            if "value" in _keep:
                try:
                    node.value = _keep["value"]
                except Exception as e:
                    silent_exc(e, where="nucleus.mnemosyne.PulseSnapshot::_materialize_lazy_node L1782", level="debug")
                if hasattr(node, "_update_checksum"):
                    node._update_checksum()
                else:
                    self._logger.debug(
                        f"[493.265] 节点缺少 _update_checksum，checksum 未刷新: "
                        f"{getattr(node, 'node_id', '?')} ({type(node).__name__})")
            if "linked_nodes" in _keep:
                try:
                    node.linked_nodes = _keep["linked_nodes"]
                except Exception as e:
                    silent_exc(e, where="nucleus.mnemosyne.PulseSnapshot::_materialize_lazy_node L1787", level="debug")
            node._m70_blanked = False
            _lazy_ids = getattr(self, "_m70_lazy_ids", None)
            if _lazy_ids is not None and _nid in _lazy_ids:
                _lazy_ids.discard(_nid)
            return True
        # 内存无 keep → 走真冷存召回
        _fn = getattr(self, "_m70_cold_recall_fn", None)
        if callable(_fn) and _nid:
            try:
                _recalled = _fn([_nid])
                if _recalled:
                    _rn = _recalled[0]
                    try:
                        node.value = getattr(_rn, "value", node.value)
                    except Exception as e:
                        silent_exc(e, where="nucleus.mnemosyne.PulseSnapshot::_materialize_lazy_node L1803", level="debug")
                    if hasattr(node, "_update_checksum"):
                        node._update_checksum()
                    else:
                        self._logger.debug(
                            f"[493.265] 节点缺少 _update_checksum，checksum 未刷新: "
                            f"{getattr(node, 'node_id', '?')} ({type(node).__name__})")
                    try:
                        node.linked_nodes = getattr(_rn, "linked_nodes", node.linked_nodes)
                    except Exception as e:
                        silent_exc(e, where="nucleus.mnemosyne.PulseSnapshot::_materialize_lazy_node L1807", level="debug")
                    node._m70_blanked = False
                    _lazy_ids = getattr(self, "_m70_lazy_ids", None)
                    if _lazy_ids is not None and _nid in _lazy_ids:
                        _lazy_ids.discard(_nid)
                    return True
            except Exception as _e:
                self._log(LogLevel.ERROR,
                          f"[第81批 T2] 懒加载节点 {_nid} 冷存召回失败: {type(_e).__name__}: {_e}")
        self._log(LogLevel.ERROR,
                  f"[第81批 T2] 懒加载节点 {_nid} 无法回填（无 _m70_keep 且冷存无副本），保留空白")
        return False

    def _materialize_lazy_batch(self, node_ids=None) -> int:
        """★第81批 T2：批量回填。node_ids=None 时回填全部已登记懒加载节点。返回成功数。"""
        _ids = node_ids if node_ids is not None else list(getattr(self, "_m70_lazy_ids", set()))
        _node_map = getattr(self, "_m70_lazy_node_map", {})
        _ok = 0
        for _nid in _ids:
            _node = _node_map.get(_nid)
            if _node is None:
                continue
            if self._materialize_lazy_node(_node):
                _ok += 1
        return _ok

    def materialize_lazy_nodes(self, node_ids=None) -> int:
        """★第81批 T2：公开回填入口。

        KAL 检索 / 胃消化 / 对话上下文组装等「需要正文」的热路径在访问懒加载节点前调用，
        保证拿到完整 value/linked_nodes；只用到元数据（node_id/evol_level/keywords）的路径可不调用，
        保留省内存收益。
        """
        return self._materialize_lazy_batch(node_ids)

    def _load_internal(self, full_load: bool = True):
        """
        P1-3: 加载快照，损坏时自动回退到最近备份。

        ★主线第9批 T4 / P2-48：新增 full_load 参数。
        - full_load=True（默认）：保持原有全量加载逻辑，向后兼容，行为零变化。
        - full_load=False：返回 LazySnapshotView（流式读取 + LRU 缓存，默认 1000 节点），
          避免 318MB 级快照一次性 json.load 占满内存；惰性加载失败时自动回退全量。
        """
        if not full_load:
            try:
                return self._load_lazy()
            except Exception as e:
                self._log(LogLevel.WARNING, f"惰性加载失败，回退全量加载: {e}")
                # 回退到下方原有全量加载逻辑（不破坏既有行为）
        # ★主线第13批 P2-88：快照路径白名单校验（在读盘前拦截临时目录残留）。
        #   根因：tests/test_lazy_snapshot_m9.py 用 mkstemp(prefix="snap_t4_") 生成
        #   临时快照，被误当作生产快照加载，触发校验和不匹配 WARNING 污染日志。
        #   开关关闭 (ENABLE_SNAPSHOT_PATH_WHITELIST=False) 时完全跳过，零回归。
        if _snapshot_path_whitelist_enabled() and _is_temp_snapshot_path(self.snapshot_path):
            self._log(LogLevel.WARNING,
                      f"[P2-88] 拒绝加载临时目录快照（路径白名单拦截）: {self.snapshot_path}")
            self._log(LogLevel.DEBUG,
                      f"[P2-88] 触发调用栈:\n{''.join(traceback.format_stack()[-8:])}")
            return []

        if not os.path.exists(self.snapshot_path):
            self._log(LogLevel.WARNING, f"快照文件不存在: {self.snapshot_path}")
            return self._load_from_backup()

        self._log(LogLevel.INFO, f"开始加载快照: {self.snapshot_path}")
        # ★主线第13批 P2-88：调用栈日志（DEBUG）——定位「谁在加载快照」。
        #   仅 DEBUG 级别输出，常态不刷屏；排障时临时调高日志级别即可见完整调用链。
        if _snapshot_path_whitelist_enabled():
            self._log(LogLevel.DEBUG,
                      f"[P2-88] 快照加载调用栈:\n{''.join(traceback.format_stack()[-8:])}")
        start_time = time.time()

        # ★v29/14.47：Parquet 优先加载——列式存储比 JSON 快 3x（实测 0.89s vs 2.84s）。
        #   仅加载节点，元数据(inference_cache/extra_state/checksum)留空，
        #   首次全量保存会重建。失败或节点数过少时回退 JSON（零冲突）。
        if self._use_parquet:
            _parent = os.path.dirname(self.parquet_dir) or "."
            _cands = [("parquet", self.parquet_dir),
                      ("parquet_prev", os.path.join(_parent, "parquet_prev"))]
            _stg = os.path.join(_parent, "parquet_staging")
            if os.path.isdir(_stg):
                _cands.append(("parquet_staging", _stg))
            for _cname, _cdir in _cands:
                _health = self._parquet_health(_cdir)
                self._log(LogLevel.INFO,
                          f"[493.183B] 候选 {_cname}: ok={_health['ok']} "
                          f"files={_health['files']} rows={_health['rows']} "
                          f"reason={_health['reason'] or '-'}")
                if not _health["ok"]:
                    continue
                try:
                    _pq_nodes = self._m81_load_parquet_unified(_cdir)
                    if _pq_nodes and len(_pq_nodes) > 100:
                        try:
                            _replayed = self._m183_replay_wal(_pq_nodes)
                            if _replayed:
                                self._log(LogLevel.INFO,
                                          f"[493.183C] WAL 回放: {_replayed} 个节点已合并")
                        except Exception as _e:
                            self._log(LogLevel.WARNING,
                                      f"[493.183C] WAL 回放失败（跳过，不影响启动）: "
                                      f"{type(_e).__name__}: {_e}")
                        try:
                            self._last_saved_checksum = self._compute_node_list_checksum(_pq_nodes)
                        except Exception as _e:
                            silent_exc(_e, where="PulseSnapshot._load_internal[493.183B]", level="debug")
                            self._last_saved_checksum = ""
                        self._last_save_nodes = len(_pq_nodes)
                        elapsed = time.time() - start_time
                        self._log(LogLevel.INFO,
                                  f"[493.183B] 从候选 {_cname} 加载 {len(_pq_nodes)} 节点，"
                                  f"耗时 {elapsed:.2f}s")
                        return _pq_nodes
                    self._log(LogLevel.WARNING,
                              f"[493.183B] 候选 {_cname} 节点数过少"
                              f"({len(_pq_nodes) if _pq_nodes else 0})，试下一候选")
                except Exception as _e:
                    self._log(LogLevel.WARNING,
                              f"[493.183B] 候选 {_cname} 加载失败: "
                              f"{type(_e).__name__}: {_e}")
            self._log(LogLevel.ERROR,
                      "[493.183B] 全部 parquet 候选均不可用，回退 JSON")

        # 尝试加载主快照（JSON 回退路径）
        data = None
        try:
            data = safe_read_json(self.snapshot_path, default={})
        except (json.JSONDecodeError, Exception) as e:
            self._log(LogLevel.ERROR, f"主快照加载失败: {e}，尝试回退到备份...")
            return self._load_from_backup()

        restored = self._restore_from_data(data, start_time)
        if self._m49473_wal_rotated_on():
            try:
                _m49473_replayed = self._m183_replay_wal(restored)
                if _m49473_replayed:
                    self._log(LogLevel.INFO,
                              f"[493.473][WP2] JSON 回退路径 WAL 回放: {_m49473_replayed} 个节点已合并")
            except Exception as _m49473_e:
                self._log(LogLevel.WARNING,
                          f"[493.473][WP2] JSON 回退 WAL 回放失败（跳过，不影响启动）: "
                          f"{type(_m49473_e).__name__}: {_m49473_e}")

        # ★v24.0新增：如果主快照恢复的节点数远小于保存时记录的数量，尝试从备份中加载更大的快照
        expected_count = data.get("node_count_at_save", 0)
        if expected_count > 0 and len(restored) < expected_count * 0.5:
            self._log(LogLevel.WARNING,
                     f"主快照恢复节点数({len(restored)})远小于保存时记录数({expected_count})，"
                     f"尝试从备份中寻找更大的快照...")
            backup_nodes = self._load_from_backup()
            if len(backup_nodes) > len(restored):
                self._log(LogLevel.INFO,
                         f"从备份恢复更多节点: {len(backup_nodes)} vs 主快照 {len(restored)}")
                return backup_nodes

        return restored

    def _load_lazy(self):
        """★主线第9批 T4 / P2-48：惰性加载入口。

        返回 LazySnapshotView（流式读取 + LRU 缓存），不调用方感知全量 JSON 解析。
        元数据（inference_cache / extra_state / node_list_checksum）仍从快照头部恢复，
        保证后续 save() 不丢失。任何异常上抛，由 load(full_load=False) 捕获并回退全量。
        """
        from nucleus.mnemosyne.lazy_snapshot import LazySnapshotView
        view = LazySnapshotView(self.snapshot_path, max_cache=1000)
        # ★338刀1：把「走索引还是重扫」记到实例上，供报表/判据区分
        #   「读到了 0 条」与「压根没读到」。
        self._m338_index_health = snapshot_index.health(self.snapshot_path)
        self._log(LogLevel.INFO,
                  f"[338刀1] 快照索引 status={self._m338_index_health.get('status')} "
                  f"nodes={self._m338_index_health.get('nodes')} "
                  f"index={'written' if getattr(view, 'index_written', False) else '-'}")
        md = view.metadata
        self.inference_cache = md.get("inference_cache", {})
        self._extra_state = md.get("extra_state", {})
        self._last_saved_checksum = md.get("node_list_checksum", "")
        return view

    def load_from_backup(self) -> list[PulseNode]:
        """公开封装 _load_from_backup，供框架主程序调用（规则14）"""
        return self._load_from_backup()

    def _load_from_backup(self) -> list[PulseNode]:
        """
        P1-3: 从所有备份文件中选择节点数量最多的一个进行恢复。
        避免因为主快照被覆盖而丢失大部分节点。
        """
        snapshot_dir = os.path.dirname(self.snapshot_path) or "."
        base_name = os.path.basename(self.snapshot_path)

        backups = []
        try:
            for fname in os.listdir(snapshot_dir):
                if fname.startswith(base_name) and ".bak" in fname:
                    fpath = os.path.join(snapshot_dir, fname)
                    backups.append((os.path.getmtime(fpath), fpath))
        except Exception as e:
            import traceback
            self._log(LogLevel.ERROR,
                      f"读取备份目录失败，放弃从备份恢复: {e}\n{traceback.format_exc()}")
            return []

        if not backups:
            self._log(LogLevel.WARNING, "没有可用的备份文件")
            return []

        # 按时间从新到旧尝试加载，选择节点数最多的
        backups.sort(reverse=True, key=lambda x: x[0])
        best_nodes = []
        best_backup_path = None
        best_score = -1.0  # ★第80批 T4：综合选优评分基准

        for _mtime, backup_path in backups:
            try:
                data = safe_read_json(backup_path, default={})
                nodes = self._restore_from_data(data, time.time())
                _n = len(nodes)
                # ★第80批 T4：综合评分选优（不再固定取第一份 / >=4000 即停）。
                #   评分 = 节点数 + 分层完整度(L2/L3>0 加分) + checksum 有效加分 + 时间衰减。
                _l2l3 = sum(1 for _x in nodes
                            if str(getattr(_x, "evol_level", "")).upper() in ("L2", "L3"))
                _has_checksum = bool(data.get("node_list_checksum", ""))
                _age_min = max(0.0, (time.time() - _mtime) / 60.0)
                _score = (float(_n)
                          + (10.0 if _l2l3 > 0 else 0.0)
                          + (5.0 if _has_checksum else 0.0)
                          - min(_age_min * 0.001, 1.0))
                self._log(LogLevel.INFO,
                         f"备份 {os.path.basename(backup_path)} 恢复 {_n} 节点(L2/L3={_l2l3}) "
                         f"score={_score:.1f}")
                if _score > best_score:
                    best_nodes = nodes
                    best_backup_path = backup_path
                    best_score = _score
            except Exception as e:
                self._log(LogLevel.WARNING, f"备份加载失败 {backup_path}: {e}")
                continue

        if best_backup_path:
            self._log(LogLevel.INFO,
                     f"选择最大备份恢复: {os.path.basename(best_backup_path)} ({len(best_nodes)}节点)")
            return best_nodes

        self._log(LogLevel.WARNING, "所有备份均无法恢复有效节点")
        return []

    def _restore_from_data(self, data: dict[str, Any], start_time: float) -> list[PulseNode]:
        """从已解析的快照数据中恢复节点"""
        version = data.get("version", "unknown")
        self._log(LogLevel.INFO, f"快照版本: {version}")

        self.inference_cache = data.get("inference_cache", {})
        self._extra_state = data.get("extra_state", {})
        nodes_data = data.get("nodes", [])
        restored_nodes = []

        for node_dict in nodes_data:
            try:
                node = PulseNode.from_dict(node_dict)
                restored_nodes.append(node)
            except Exception as e:
                self._log(LogLevel.ERROR, f"节点恢复失败: {e}")

        # ===== P1-3: 恢复上次保存时的节点状态快照和校验和 =====
        self._last_saved_checksum = data.get("node_list_checksum", "")

        elapsed = time.time() - start_time
        total_all = data.get("total_nodes_all", len(restored_nodes))
        save_mode = data.get("save_mode", "full")

        # ===== v24.0修改：完整性校验改为软校验 =====
        integrity_ok = self._verify_integrity(data, restored_nodes)
        if not integrity_ok:
            self._m80_last_load_checksum_failed = True  # ★第80批 T4：暴露校验FAIL信号供 main 回退决策
            self._log(LogLevel.WARNING,
                      f"快照完整性校验未通过（节点数据仍可加载）。"
                      f"预期{data.get('node_count_at_save', '?')}个节点，"
                      f"实际恢复{len(restored_nodes)}个节点。"
                      f"将使用已加载节点继续启动，并稍后自动重新保存快照以更新校验和。")
            # 不再返回空列表，使用已恢复的节点

        self._log(LogLevel.INFO,
                  f"快照加载完成: {len(restored_nodes)} 个节点 "
                  f"(原始总数: {total_all}, 保存模式: {save_mode}) "
                  f"耗时 {elapsed:.2f}s")

        # ★阶段B'：恢复被驱逐的冷节点 node_id 清单（冷节点全文在冷存 Parquet，不随快照）
        if (self.node_pool is not None
                and getattr(self.node_pool, 'is_cold_storage_enabled', lambda: False)()):
            _evicted = data.get("evicted_node_ids", [])
            if _evicted:
                _cold_evicted = getattr(self.node_pool, '_cold_evicted', set())
                _cold_evicted.update(_evicted)
                self._log(LogLevel.INFO,
                          f"冷存储：恢复 {len(_evicted)} 个被驱逐节点清单（冷节点全文按需从冷存召回）")

        return restored_nodes

    # ========== 推理缓存 ==========

    def cache_inference(self, question: str, answer: str, reasoning: str = ""):
        cache_key = question.strip()[:100]
        self.inference_cache[cache_key] = {
            "answer": answer,
            "reasoning": reasoning,
            "cached_at": time.time(),
        }

        if len(self.inference_cache) > 1000:
            sorted_keys = sorted(
                self.inference_cache.keys(),
                key=lambda k: self.inference_cache[k].get("cached_at", 0)
            )
            for key in sorted_keys[:200]:
                del self.inference_cache[key]

    def get_cached_inference(self, question: str) -> dict[str, Any] | None:
        cache_key = question.strip()[:100]
        return self.inference_cache.get(cache_key)
    def _verify_integrity(self, data: dict[str, Any], restored_nodes: list[PulseNode]) -> bool:
        """
        v24.0修改：软校验——即使校验和不匹配，只要有节点就允许启动。
        旧快照可能因校验和方法升级而暂时不匹配，不应导致知识全部丢失。
        """
        expected_count = data.get("node_count_at_save")
        expected_checksum = data.get("node_list_checksum")

        if expected_count is None and expected_checksum is None:
            self._log(LogLevel.INFO, "快照未包含校验信息（旧版本格式），跳过完整性校验")
            return True

        # 校验1：节点数量对比（允许小偏差，但不允许为空）
        if expected_count is not None:
            actual_count = len(restored_nodes)
            if actual_count == 0:
                # ★主线第16批 T4/P2-103：区分「快照本身为空」与「加载失败」
                if not self._snapshot_diagnostic_enabled():
                    self._log(LogLevel.ERROR, "恢复的节点数为0，快照可能为空")
                    return False
                try:
                    _declared = int(expected_count)
                except Exception as _e:
                    silent_exc(_e, where="PulseSnapshot._verify_integrity[424刀1]", level="debug")
                    _declared = -1
                if _declared == 0:
                    # 快照自己声明 0 个节点（首次启动 / 空知识库）→ 正常，不应报 ERROR
                    self._log(LogLevel.INFO,
                              "快照为空（快照声明 0 个节点，首次启动属正常）")
                    return True
                self._log(LogLevel.ERROR,
                          f"恢复的节点数为0，但快照声明有 {expected_count} 个节点 —— "
                          f"判定为**加载失败**。诊断: {self._snapshot_diagnostic(data)}")
                return False
            if actual_count != expected_count:
                self._log(LogLevel.WARNING,
                          f"节点数量不匹配: 预期{expected_count}个, 实际恢复{actual_count}个。"
                          f"允许继续启动。")

        # 校验2：节点列表校验和对比（仅警告/调试，不阻断启动）
        # ★P2-86：区分「占位符」（测试夹具遗留）与「真实不匹配」（方法升级）。
        #   占位符直接跳过并 DEBUG 说明；真实不匹配按 _checksum_debug_mode() 定级。
        if expected_checksum is not None:
            if _is_placeholder_checksum(expected_checksum):
                # 已知占位符（如 deadbeef）：跳过校验，不打 WARNING（P2-86 降噪）
                self._log(LogLevel.DEBUG,
                          f"[P2-86] 跳过校验和比对（占位符 {expected_checksum!r}，"
                          f"疑似测试夹具残留）")
            else:
                actual_checksum = self._compute_node_list_checksum(restored_nodes)
                if actual_checksum != expected_checksum:
                    if self._m68_json_backup_enabled():
                        # ★493.473 WP3：mismatch 升 WARNING + 损坏副本 + JSON 备份恢复
                        self._m49473_handle_checksum_mismatch(
                            data, restored_nodes, expected_checksum, actual_checksum)
                    else:
                        _lvl = (LogLevel.DEBUG if _checksum_debug_mode()
                                else LogLevel.WARNING)
                        self._log(_lvl,
                                  f"节点校验和不匹配（可能因校验和方法升级，"
                                  f"算法版本 v{CHECKSUM_ALGO_VERSION}）。"
                                  f"预期{expected_checksum}, 实际{actual_checksum}。"
                                  f"允许继续启动。")

        self._log(LogLevel.INFO,
                  f"快照完整性校验完成 ({len(restored_nodes)}个节点，软校验)")
        return True
    def set_extra_state(self, extra_state: dict[str, Any]):
        """设置需要在快照中保存的额外生命状态"""
        self._extra_state = extra_state
    @staticmethod
    def _snapshot_diagnostic_enabled() -> bool:
        """快照诊断日志开关（读不到时默认开启）。"""
        try:
            import config as _cfg
            return bool(getattr(_cfg, "ENABLE_SNAPSHOT_DIAGNOSTIC", True))
        except Exception as e:
            silent_exc(e, where="nucleus.mnemosyne.PulseSnapshot::_snapshot_diagnostic_enabled L2139", level="debug")
            return True

    def _snapshot_diagnostic(self, data: dict[str, Any] | None = None) -> str:
        """输出快照文件的可诊断信息串（文件大小 / 版本 / 节点列表类型与长度 / 异常）。

        ★T4/P2-103：此前「0 节点」只有一句 ERROR，无法判断到底是空快照、
        文件损坏、版本不兼容还是反序列化失败。
        """
        _parts: list[str] = []
        try:
            _p = self.snapshot_path
            if os.path.exists(_p):
                _parts.append(f"文件={os.path.basename(str(_p))}, "
                              f"大小={os.path.getsize(_p)}B")
            else:
                _parts.append(f"文件不存在={_p}")
        except Exception as _e:
            silent_exc(_e, where="nucleus/mnemosyne/PulseSnapshot.py::_snapshot_diagnostic.2801", level="warning")
            _parts.append(f"文件信息读取失败={type(_e).__name__}")
        try:
            if isinstance(data, dict):
                _nodes = data.get("nodes")
                _len = (len(_nodes) if isinstance(_nodes, (list, dict, tuple)) else "N/A")
                _parts.append(
                    f"版本={data.get('version')}, "
                    f"node_count_at_save={data.get('node_count_at_save')}, "
                    f"nodes类型={type(_nodes).__name__}, nodes长度={_len}")
            elif data is None:
                _parts.append("data=None（反序列化未产出内容）")
            else:
                _parts.append(f"data 顶层类型异常={type(data).__name__}")
        except Exception as _e:
            silent_exc(_e, where="nucleus/mnemosyne/PulseSnapshot.py::_snapshot_diagnostic.2815", level="warning")
            _parts.append(f"反序列化信息异常={type(_e).__name__}: {_e}")
        return "; ".join(_parts)

    @staticmethod
    def _compute_node_list_checksum(nodes: list[PulseNode]) -> str:
        """
        计算节点列表的校验和（SHA256）。
        包含 node_id + 内容校验和 + 激活次数，
        确保节点内容或激活状态变化时能触发保存。
        """
        import hashlib
        parts = []
        for node in nodes:
            node_checksum = getattr(node, 'checksum', '')
            activation_count = getattr(node, 'activation_count', 0)
            parts.append(f"{node.node_id}:{node_checksum}:{activation_count}")
        parts.sort()
        concatenated = "|".join(parts)
        return hashlib.sha256(concatenated.encode("utf-8")).hexdigest()[:16]
    def get_extra_state(self) -> dict[str, Any]:
        """获取从快照中恢复的额外生命状态"""
        return dict(self._extra_state)

    def merge_organ_extra_state(self, organ_name: str, state: dict[str, Any]):
        """
        合并器官提交的额外状态到快照的extra_state中。
        在框架stop时，各器官可通过此方法将需要持久化的状态写入快照。
        
        Args:
            organ_name: 器官名称
            state: 需要持久化的状态字典
        """
        if "organ_states" not in self._extra_state:
            self._extra_state["organ_states"] = {}
        self._extra_state["organ_states"][organ_name] = state
    def auto_cleanup(self) -> dict[str, Any]:
        """
        自动精简快照：清理过期L1节点、临时节点、冗余备份。
        
        定期调用以控制快照文件大小，防止无限增长。
        
        Returns:
            清理统计信息
        """
        # ★第44批 T4（P2-290）：写盘守卫（清理过程会重写快照/备份）
        if not self._m44_write_allowed():
            return {}
        import json

        result = {
            "l1_removed": 0,
            "ephemeral_removed": 0,
            "backups_removed": 0,
            "file_size_before": 0,
            "file_size_after": 0,
        }

        now = time.time()

        # 记录清理前文件大小
        if os.path.exists(self.snapshot_path):
            result["file_size_before"] = os.path.getsize(self.snapshot_path)

        # ===== 1. 清理过期的L1快照节点 =====
        if os.path.exists(self.l1_snapshot_path):
            try:
                l1_data = safe_read_json(self.l1_snapshot_path, default={})

                l1_nodes = l1_data.get("nodes", [])
                original_count = len(l1_nodes)

                # 删除创建超过24小时且信任分数<30的L1节点
                cleaned_nodes = []
                for node_dict in l1_nodes:
                    created_at = node_dict.get("created_at", 0)
                    trust_score = node_dict.get("trust_score", 50.0)
                    age_hours = (now - created_at) / 3600 if created_at > 0 else 0

                    # 保留条件：创建不到24小时 或 信任分数≥30
                    if age_hours < 24 or trust_score >= 30.0:
                        cleaned_nodes.append(node_dict)

                result["l1_removed"] = original_count - len(cleaned_nodes)

                if result["l1_removed"] > 0:
                    l1_data["nodes"] = cleaned_nodes
                    l1_data["l1_count"] = len(cleaned_nodes)
                    l1_data["cleaned_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")

                    l1_dir = os.path.dirname(self.l1_snapshot_path)
                    if l1_dir and not os.path.exists(l1_dir):
                        os.makedirs(l1_dir, exist_ok=True)

                    tmp_fd, tmp_path = tempfile.mkstemp(
                        suffix=".json", prefix="l1_snapshot_", dir=l1_dir or "."
                    )
                    with os.fdopen(tmp_fd, "w", encoding="utf-8") as f:
                        json.dump(l1_data, f, ensure_ascii=False, indent=2)

                    # ★472刀3（台账 D3/F2）：纯 os.replace 原子覆盖。
                    #   前置 os.remove 制造了「已删旧档、新档未就位」的崩溃窗口（此刻进程死 ⇒ 快照没了），
                    #   且目标被占用时会先删成功再替换失败。主路径第 80 批 T4 已改，这三处漏改。
                    #   同一模式必须一次修完（F 类「修一半」的直接来源）。
                    os.replace(tmp_path, self.l1_snapshot_path)

                    self._log(LogLevel.INFO,
                             f"L1快照精简: 移除{result['l1_removed']}个过期低信任节点 "
                             f"(剩余{len(cleaned_nodes)}个)")
            except Exception as e:
                self._log(LogLevel.WARNING, f"L1快照精简异常: {e}")

        # ===== 2. 清理主快照中的临时节点 =====
        if os.path.exists(self.snapshot_path):
            try:
                main_data = safe_read_json(self.snapshot_path, default={})

                main_nodes = main_data.get("nodes", [])
                original_main_count = len(main_nodes)

                # 删除ephemeral=True的节点
                permanent_nodes = [
                    n for n in main_nodes
                    if not n.get("ephemeral", False)
                ]

                result["ephemeral_removed"] = original_main_count - len(permanent_nodes)

                if result["ephemeral_removed"] > 0:
                    main_data["nodes"] = permanent_nodes
                    main_data["total_nodes_all"] = len(permanent_nodes)
                    main_data["cleaned_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")

                    snapshot_dir = os.path.dirname(self.snapshot_path)
                    if snapshot_dir and not os.path.exists(snapshot_dir):
                        os.makedirs(snapshot_dir, exist_ok=True)

                    tmp_fd, tmp_path = tempfile.mkstemp(
                        suffix=".json", prefix="snapshot_", dir=snapshot_dir or "."
                    )
                    with os.fdopen(tmp_fd, "w", encoding="utf-8") as f:
                        json.dump(main_data, f, ensure_ascii=False, indent=2)

                    # ★338刀1：compaction/精简后布局全变，索引必须先废再换档。
                    snapshot_index.invalidate(self.snapshot_path, "精简compaction前失效")
                    # ★472刀3（台账 D3/F2）：纯 os.replace 原子覆盖。
                    #   前置 os.remove 制造了「已删旧档、新档未就位」的崩溃窗口（此刻进程死 ⇒ 快照没了），
                    #   且目标被占用时会先删成功再替换失败。主路径第 80 批 T4 已改，这三处漏改。
                    #   同一模式必须一次修完（F 类「修一半」的直接来源）。
                    os.replace(tmp_path, self.snapshot_path)

                    self._log(LogLevel.INFO,
                             f"主快照精简: 移除{result['ephemeral_removed']}个临时节点 "
                             f"(剩余{len(permanent_nodes)}个)")
            except Exception as e:
                self._log(LogLevel.WARNING, f"主快照精简异常: {e}")

        # ===== 3. 清理冗余备份 =====
        result["backups_removed"] = self._cleanup_old_backups_count()

        # ===== 4. 记录清理后文件大小 =====
        if os.path.exists(self.snapshot_path):
            result["file_size_after"] = os.path.getsize(self.snapshot_path)

        if result["l1_removed"] > 0 or result["ephemeral_removed"] > 0 or result["backups_removed"] > 0:
            self._log(LogLevel.INFO,
                     f"快照自动精简完成: L1移除{result['l1_removed']}个, "
                     f"临时节点移除{result['ephemeral_removed']}个, "
                     f"备份移除{result['backups_removed']}份, "
                     f"文件大小{result['file_size_before']}→{result['file_size_after']}字节")

        return result

    def _cleanup_old_backups_count(self) -> int:
        """
        清理超过上限的旧备份文件，返回移除的备份数量。
        """
        snapshot_dir = os.path.dirname(self.snapshot_path) or "."
        base_name = os.path.basename(self.snapshot_path)

        removed = 0
        backups = []
        try:
            for fname in os.listdir(snapshot_dir):
                if fname.startswith(base_name) and ".bak" in fname:
                    fpath = os.path.join(snapshot_dir, fname)
                    backups.append((os.path.getmtime(fpath), fpath))
        except Exception as _e:
            silent_exc(_e, where="PulseSnapshot._cleanup_old_backups_count[424刀1]", level="debug")
            return removed

        backups.sort(reverse=True)

        for _, fpath in backups[self._max_backups:]:
            try:
                os.remove(fpath)
                removed += 1
            except Exception as e:
                self._log(LogLevel.DEBUG, f"清理异常已忽略: {type(e).__name__}: {e}")

        return removed
    def auto_save(self):
        """★v24.0新增：自动保存入口，供snapshot.auto_save事件调用"""
        self._log(LogLevel.INFO, "收到自动保存事件")
        return self.save()
    # ========== 统计 ==========

    def get_stats(self) -> dict[str, Any]:
        file_size = 0
        if os.path.exists(self.snapshot_path):
            file_size = os.path.getsize(self.snapshot_path)

        # 统计备份文件数
        snapshot_dir = os.path.dirname(self.snapshot_path) or "."
        base_name = os.path.basename(self.snapshot_path)
        backup_count = 0
        try:
            for fname in os.listdir(snapshot_dir):
                if fname.startswith(base_name) and ".bak" in fname:
                    backup_count += 1
        except Exception as e:
            self._log(LogLevel.WARNING, f"异常已忽略（需关注）: {type(e).__name__}: {e}")

        return {
            "snapshot_path": self.snapshot_path,
            "file_size_bytes": file_size,
            "file_size_mb": round(file_size / 1024 / 1024, 2),
            "last_save_nodes": self._last_save_nodes,
            "total_saves": self._total_saves,
            "cached_inferences": len(self.inference_cache),
            "tracked_nodes": len(self._last_saved_nodes),
            "backup_count": backup_count,
            "max_backups": self._max_backups,
            "use_parquet": self._use_parquet,
        }

    # ========== ★阶段A：Parquet 列式元数据快照（暂缓项6） ==========

    @staticmethod
    def _normalize_struct_list(raw: Any, col: str, node_id: str = "") -> list:
        """★3.1（2026-09-08 第八批）：list<struct> 列的类型归一化。

        pyarrow 的 list<struct> 列要求每行都是 dict 列表；节点数据里可能出现：
        - None            → []
        - 单个 dict       → [dict]（历史数据形态）
        - list 含非 dict  → 该元素丢弃（记 DEBUG，避免 struct 推断冲突）
        归一化后可消除 "cannot mix struct and non-struct" 错误的源头。
        """
        _lg = get_module_logger("PulseSnapshot")
        if raw is None:
            return []
        if isinstance(raw, dict):
            return [raw]
        if isinstance(raw, list):
            _out = []
            _discarded = 0
            for _i, _e in enumerate(raw):
                if isinstance(_e, dict):
                    _out.append(_e)
                elif _e is not None:
                    # ★D151/D162：丢弃从 DEBUG 升 WARNING，并带字段存活率门禁
                    _discarded += 1
            if _discarded > 0:
                _kept = len(_out)
                _surv = (_kept / (_kept + _discarded)) if (_kept + _discarded) else 0.0
                _warn = (f"[Parquet][D162] 类型归一化丢弃: 节点{node_id[:18]} 列{col} "
                         f"丢弃 {_discarded} 个非dict元素，存活率 {_surv*100:.1f}%")
                if _surv < 0.5 and _kept > 0:
                    _warn += "（存活率过低，疑似字段级数据损失）"
                _lg.warning(_warn)
            return _out
        # ★D151/D162：异常类型同样升 WARNING（原为 DEBUG）
        _lg.warning(
            f"[Parquet][D162] 类型归一化异常类型: 节点{node_id[:18]} 列{col} "
            f"类型{type(raw).__name__}→[]")
        return []

    def _nodes_to_parquet_columns(self, nodes: list[PulseNode]) -> list[dict[str, Any]]:
        """把节点列表转成 Parquet 行。

        ★14.50优化：semantic_relations/verification_history 改用 Parquet 原生 list 列
        （list of struct），不再 json.dumps 为字符串。加载时直接获得 list，
        每行减少 2 次 json.loads。★14.52：value 也改原生 str 列（实测100%为str），至此零 json.loads。
        旧文件（json 字符串列）由 _parquet_row_to_dict 自动兼容。
        """
        _rows = []
        for _n in nodes:
            _d = _n.to_dict()
            _row = {
                "node_id": str(_d.get("node_id", "")),
                "value": str(_d.get("value", "")),  # ★14.52 原生str列（实测100%为str）
                "keywords": list(_d.get("keywords", []) or []),
                "evol_level": str(_d.get("evol_level", "L1")),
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
                # ★3.1：list<struct> 列源头归一化（dict→[dict]/None→[]/剔除非dict元素）
                "semantic_relations": self._normalize_struct_list(
                    _d.get("semantic_relations"), "semantic_relations",
                    str(_d.get("node_id", ""))),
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
                "source_count": int(_d.get("source_count", 0) or 0),
                "template_version": str(_d.get("template_version", "") or ""),
                "trust_score": float(_d.get("trust_score", 50.0) or 0.0),
                "verification_history": self._normalize_struct_list(
                    _d.get("verification_history"), "verification_history",
                    str(_d.get("node_id", ""))),
            }
            # ★主线第81批 T1：补 7 字段（D151/D158/D159）。灰度关时复现旧 29 列。
            if self._m81_parquet_schema_complete_enabled():
                _row["source_url"] = str(_d.get("source_url", ""))
                _row["evidence_chain"] = self._normalize_struct_list(
                    _d.get("evidence_chain"), "evidence_chain",
                    str(_d.get("node_id", "")))
                _row["source_time"] = float(_d.get("source_time", 0.0) or 0.0)
                _row["acquired_time"] = float(_d.get("acquired_time", 0.0) or 0.0)
                _row["source_timestamp"] = float(_d.get("source_timestamp", 0.0) or 0.0)
                _row["quality_flag"] = str(_d.get("quality_flag", "clean"))
                _row["quality_reason"] = str(_d.get("quality_reason", ""))
            # ★第122批 T-122b：C4断5 补 conflict_count/last_conflict_at 两键（Parquet 主存储搬运，与 JSON 侧 T-120e 对齐）
            _row["conflict_count"] = int(_d.get("conflict_count", 0) or 0)
            _row["last_conflict_at"] = float(_d.get("last_conflict_at", 0.0) or 0.0)
            _rows.append(_row)
        return _rows

    # ===== ★第160批 下下 刀4（T-重建Parquet主存储-1）：原子重刷 =====
    def m160_rebuild_parquet_from_nodes(self, dry_run: bool = True, nodes=None,
                                        _ts: str | None = None) -> dict:
        """★第160批 下下 刀4（T-重建Parquet主存储-1）：从节点原子重刷 Parquet 主存储。

        流程（实跑）：分片写 parquet.m160tmp-<ts>/ → _m68_verify_parquet(root=tmp) 校验
        → 旧分区 rename 至 parquet.m160prev-<ts>/ → 逐分区 os.replace（NTFS 原子）
        → 异常回滚 prev。默认 dry_run=True（只统计 + 自检，不写盘）。
        写序由调用方保证：Parquet 先、JSON 后（防崩溃后读旧 Parquet 丢标记）。
        可接受外部 nodes（独立工具路径）；缺省取 self.node_pool.get_all_including_evicted()。
        """
        if self.node_pool is None and nodes is None:
            self._log(LogLevel.WARNING, "[刀4] node_pool 未注入且无外部 nodes，跳过重建")
            return {"status": "skipped", "reason": "no_nodes"}
        try:
            import pyarrow.parquet as _pq4
        except Exception as _e:
            self._log(LogLevel.WARNING, f"[刀4] pyarrow 不可用，跳过重建: {_e}")
            return {"status": "skipped", "reason": "no_pyarrow"}
        _all = list(nodes) if nodes is not None else self.node_pool.get_all_including_evicted()
        _saved = [n for n in _all if not getattr(n, "ephemeral", False)]
        _rows = self._nodes_to_parquet_columns(_saved)
        _lv_counts = {"L1": 0, "L2": 0, "L3": 0}
        for _r in _rows:
            _lv = str(_r.get("evol_level", "L1")).upper()
            if _lv in _lv_counts:
                _lv_counts[_lv] += 1
        _report = {
            "status": "dry_run" if dry_run else "rebuilt",
            "node_count": len(_rows),
            "lv_counts": _lv_counts,
        }
        if dry_run:
            self._log(LogLevel.INFO,
                      f"[刀4] dry_run：拟重建 Parquet {len(_rows)} 节点 "
                      f"(L1={_lv_counts['L1']} L2={_lv_counts['L2']} L3={_lv_counts['L3']})，不写盘")
            return _report
        # ---- 实跑：原子重刷 ----
        _ts = _ts or time.strftime("%Y%m%d_%H%M%S")
        _parent = os.path.dirname(self._m68_parquet_dir()) or "."
        _base = self._m68_parquet_dir()
        _tmp = os.path.join(_parent, f"parquet.m160tmp-{_ts}")
        _prev = os.path.join(_parent, f"parquet.m160prev-{_ts}")
        try:
            # ① 写临时目录
            if os.path.isdir(_tmp):
                shutil.rmtree(_tmp, ignore_errors=True)
            os.makedirs(_tmp, exist_ok=True)
            _table = self._m160_build_parquet_table(_rows, _saved)
            _pq4.write_to_dataset(
                _table, root_path=_tmp,
                partition_cols=["evol_level"] if PARQUET_SHARD_BY_EVOL_LEVEL else None,
                compression=PARQUET_COMPRESSION if PARQUET_COMPRESSION else "snappy",
            )
            # ② 校验临时目录
            _verified = self._m68_verify_parquet(root=_tmp)
            if _verified < 0:
                raise RuntimeError(
                    f"Parquet 重建校验失败(_m68_verify_parquet={_verified})，触发回滚")
            # ③ 旧分区 rename 至 prev（先清旧 prev）
            if os.path.isdir(_prev):
                shutil.rmtree(_prev, ignore_errors=True)
            if os.path.isdir(_base):
                os.makedirs(_parent, exist_ok=True)
                os.replace(_base, _prev)
            # ④ 逐分区原子 os.replace 新→正式
            for _entry in os.listdir(_tmp):
                _src = os.path.join(_tmp, _entry)
                _dst = os.path.join(_base, _entry)
                if os.path.isdir(_src):
                    os.makedirs(_base, exist_ok=True)
                    if os.path.exists(_dst):
                        shutil.rmtree(_dst, ignore_errors=True)
                    os.replace(_src, _dst)
            self._log(LogLevel.INFO,
                      f"[刀4] Parquet 重建完成: {len(_rows)} 节点 → {_base}"
                      f"（prev 备份={_prev}）")
            _report["status"] = "rebuilt"
            _report["prev_backup"] = _prev
            return _report
        except Exception as _e:
            self._log(LogLevel.ERROR,
                      f"[刀4] Parquet 重建失败，尝试回滚: {type(_e).__name__}: {_e}")
            try:
                if os.path.isdir(_prev) and not os.path.isdir(_base):
                    os.replace(_prev, _base)
            except Exception as _re:
                self._log(LogLevel.ERROR, f"[刀4] 回滚失败: {_re}")
            _report["status"] = "failed"
            _report["error"] = str(_e)
            return _report
        finally:
            if os.path.isdir(_tmp):
                shutil.rmtree(_tmp, ignore_errors=True)

    def _m160_build_parquet_table(self, rows, saved_nodes):
        """★刀4：构建带 schema 元数据的 Parquet table（同源复用 _save_parquet_locked 逻辑）。"""
        try:
            _table = table_from_rows(rows)
        except Exception as _schema_e:
            self._log(LogLevel.WARNING,
                      f"[刀4] Parquet schema 推断失败，复杂列退化为JSON字符串列重试: {_schema_e}")
            _bad_cols = ("semantic_relations", "verification_history")
            for _r in rows:
                for _c in _bad_cols:
                    _v = _r.get(_c)
                    if not isinstance(_v, str):
                        _r[_c] = json.dumps(_v if isinstance(_v, list) else [_v],
                                            ensure_ascii=False, default=str)
            _table = table_from_rows(rows)
        _lv_counts = {"L1": 0, "L2": 0, "L3": 0}
        for _r in rows:
            _lv = str(_r.get("evol_level", "L1")).upper()
            if _lv in _lv_counts:
                _lv_counts[_lv] += 1
        try:
            _checksum = self._compute_node_list_checksum(saved_nodes)
        except Exception as _ce:
            self._log(LogLevel.WARNING, f"[刀4] 节点列表校验和计算失败(忽略): {_ce}")
            _checksum = ""
        try:
            _table = _table.replace_schema_metadata({
                b"m81_schema_version": self._m81_parquet_expected_schema_version().encode("utf-8"),
                b"node_count": str(len(rows)).encode("utf-8"),
                b"l1_count": str(_lv_counts["L1"]).encode("utf-8"),
                b"l2_count": str(_lv_counts["L2"]).encode("utf-8"),
                b"l3_count": str(_lv_counts["L3"]).encode("utf-8"),
                b"node_list_checksum": str(_checksum).encode("utf-8"),
                b"write_time": time.strftime("%Y-%m-%dT%H:%M:%S").encode("utf-8"),
            })
        except Exception as _md_e:
            self._log(LogLevel.WARNING, f"[刀4] Parquet schema 元数据写入失败(忽略): {_md_e}")
        return _table

    @staticmethod
    def _decode_parquet_value(raw: Any) -> str:
        """★14.52 + ★493.377 刀3：仅首尾均为双引号的完整 JSON 字符串形态才尝试 json.loads；
        残损串不逐行记录异常，改聚合计数（每 50 条一条 DEBUG，不输出 JSONDecodeError 栈）。"""
        if not isinstance(raw, str) or not raw:
            return str(raw) if raw else ""
        _s = raw.strip()
        if len(_s) < 2 or not (_s.startswith('"') and _s.endswith('"')):
            return raw
        try:
            decoded = json.loads(raw)
            return decoded if isinstance(decoded, str) else raw
        except (json.JSONDecodeError, TypeError):
            global _M377_DECODE_FAIL_COUNT, _M377_DECODE_FAIL_SAMPLE
            _M377_DECODE_FAIL_COUNT += 1
            if not _M377_DECODE_FAIL_SAMPLE:
                _M377_DECODE_FAIL_SAMPLE = raw[:80]
            if _M377_DECODE_FAIL_COUNT % 50 == 1:
                logging.getLogger("pulse").debug(
                    "[493.377 P0-4] parquet value JSON解码失败累计=%d 样例=%r",
                    _M377_DECODE_FAIL_COUNT, _M377_DECODE_FAIL_SAMPLE)
            return raw

    def _parquet_row_to_dict(self, _row: dict[str, Any], level: str | None = None) -> dict[str, Any]:
        """把 Parquet 行转回 PulseNode.from_dict 所需的 dict（复杂字段 json.loads）。

        level: 可选覆盖 evol_level。按分区目录单层读取时，分区列 evol_level 不在
               文件内（编码在目录名 evol_level=<level>），需要显式回填。
        """
        return {
            "node_id": _row.get("node_id", ""),
            "value": self._decode_parquet_value(_row.get("value", "")),  # ★14.52 新旧格式兼容
            "keywords": list(_row.get("keywords", []) or []),
            "evol_level": level if level is not None else _row.get("evol_level", "L1"),
            "importance": _row.get("importance", "C"),
            "abstraction": float(_row.get("abstraction", 0.0) or 0.0),
            "created_at": float(_row.get("created_at", 0.0) or 0.0),
            "last_activated": float(_row.get("last_activated", 0.0) or 0.0),
            "activation_count": int(_row.get("activation_count", 0) or 0),
            "space_path": _row.get("space_path", "/"),
            "state": _row.get("state", "active"),
            "source_organ": _row.get("source_organ", "unknown"),
            "trigger_reason": _row.get("trigger_reason", ""),
            "frequency_signature": float(_row.get("frequency_signature", 0.0) or 0.0),
            "linked_nodes": list(_row.get("linked_nodes", []) or []),
            # ★主线第10批 T4.3：旧库损坏的 JSON 列不应炸掉整行还原（降级为空列表+告警）
            "semantic_relations": self._safe_json_col(
                    _row.get("semantic_relations", "[]"), "semantic_relations"),
            "hebbian_weight": float(_row.get("hebbian_weight", 0.0) or 0.0),
            "cooccurrence_count": int(_row.get("cooccurrence_count", 0) or 0),
            "version": int(_row.get("version", 1) or 1),
            "updated_at": float(_row.get("updated_at", 0.0) or 0.0),
            "checksum": _row.get("checksum", ""),
            "instinct": bool(_row.get("instinct", False)),
            "instinct_at": float(_row.get("instinct_at", 0.0) or 0.0),
            "instinct_active_times": int(_row.get("instinct_active_times", 0) or 0),
            "instinct_last_use": float(_row.get("instinct_last_use", 0.0) or 0.0),
            "ephemeral": bool(_row.get("ephemeral", False)),
            "view_mode": _row.get("view_mode", "OUTER_VIEW"),
            "source_count": int(_row.get("source_count", 0) or 0),
            "template_version": str(_row.get("template_version", "") or ""),
            "trust_score": float(_row.get("trust_score", 50.0) or 0.0),
            # ★主线第10批 T4.3：同 semantic_relations，损坏降级不炸整行
            "verification_history": self._safe_json_col(
                    _row.get("verification_history", "[]"), "verification_history"),
            # ★主线第81批 T1：补 7 字段（.get 默认→旧 parquet 无此列自动补默认，向后兼容）
            "source_url": _row.get("source_url", ""),
            "evidence_chain": self._safe_json_col(
                    _row.get("evidence_chain", "[]"), "evidence_chain"),
            "source_time": float(_row.get("source_time", 0.0) or 0.0),
            "acquired_time": float(_row.get("acquired_time", 0.0) or 0.0),
            "source_timestamp": float(_row.get("source_timestamp", 0.0) or 0.0),
            "quality_flag": _row.get("quality_flag", "clean") or "clean",
            "quality_reason": _row.get("quality_reason", "") or "",
            # ★第122批 T-122b：C4断5 读映射补两键（与写白名单对齐）
            "conflict_count": int(_row.get("conflict_count", 0) or 0),
            "last_conflict_at": float(_row.get("last_conflict_at", 0.0) or 0.0),
        }

    @staticmethod
    def _safe_json_col(value: Any, col_name: str) -> list:
        """★主线第10批 T4.3：安全解析 JSON 字符串列。

        兼容旧 json 字符串列（解析）与新原生 list 列（直接返回）；
        字符串损坏时告警并降级为空列表，不中断整行还原。
        """
        if isinstance(value, str):
            try:
                _parsed = json.loads(value)
                return _parsed if isinstance(_parsed, list) else list(_parsed or [])
            except (ValueError, TypeError) as _je:
                print(f"[WARNING] PulseSnapshot JSON列解析失败({col_name}): "
                      f"{type(_je).__name__}: {_je}")
                return []
        return list(value or [])

    def mark_legal_shrink(self, expected_rows: int, window_sec: float = 180.0,
                          tolerance: float = 0.02, expected_l1=None, base_l1=None,
                          deleted_ids=None, reason="m198_purge", nonce=None) -> None:
        """★493.199：合法缩容标记（启动清理真删后由 main 设置）。

        仅当本次保存行数 ≥ expected*(1-tolerance) 时，放行 185A-1/187A-1 骤降保护；
        预期 ±2% 窗口防止「真丢数据」被顺带放行。一次性消费（保存成功后清除）。
        """
        self._m199_legal_shrink = {
            "expected": int(expected_rows),
            "until": time.time() + float(window_sec),
            "tolerance": float(tolerance),
            "expected_l1": None if expected_l1 is None else int(expected_l1),
            "base_l1": None if base_l1 is None else int(base_l1),
            "deleted_ids": sorted(str(x) for x in (deleted_ids or [])),
            "reason": str(reason or "m198_purge"),
            "nonce": nonce,
        }
        self._m231c_auth_nonce = nonce

    def _m199_effective_shrink(self, prev_rows: int, rows_len: int):
        """返回 (是否按骤降拦截, 是否合法放行, 预期行数)。

        ★493.199：只在「窗口内 + 行数 ≥ 预期×(1-tol)」时放行；无标记/过期/
        低于预期时 `_shrink` 原样成立，异常骤降保护语义一字不变。
        """
        _legal = getattr(self, "_m199_legal_shrink", None)
        _expect = 0
        _legal_ok = False
        if _legal:
            try:
                _until = float(_legal.get("until", 0) or 0)
                _expect = int(_legal.get("expected", 0) or 0)
                _tol = float(_legal.get("tolerance", 0.02) or 0.02)
                if time.time() > _until:
                    self._m199_legal_shrink = None       # 过期标记顺手清除
                elif _expect > 0 and rows_len >= int(_expect * (1.0 - _tol)):
                    _legal_ok = True
            except Exception as _e199m:
                silent_exc(_e199m, where="PulseSnapshot._m199_effective_shrink", level="debug")
        _shrink = (prev_rows > 0 and rows_len < int(prev_rows * 0.95)) and not _legal_ok
        return _shrink, _legal_ok, _expect

    def save_parquet(self, nodes: list | None = None) -> bool:
        """★阶段A：用 pyarrow 写 Parquet 列式快照（按 evol_level 分区）。

        与 save() 并存；不修改内存三层池，只替换落盘格式。
        失败时返回 False（调用方决定是否回退 JSON）。
        ★493.190B：可选 `nodes` —— 调用方已取到的节点快照，避免保存路径二次冷召回；
        `nodes=None` 时行为与旧版完全一致。
        """
        # ★P1修复：并发写竞态加锁（RLock 可重入，save() 内部调用时不会死锁）
        with self._lock:
            return self._save_parquet_locked(nodes=nodes)

    def _save_parquet_locked(self, nodes: list | None = None) -> bool:
        """save_parquet() 的实际逻辑（已持有 self._lock）。"""
        _t_pq1890 = time.time()
        if self.node_pool is None:
            self._log(LogLevel.WARNING, "node_pool 未注入，跳过 Parquet 保存")
            return False
        try:
            import pyarrow.parquet as pq
        except Exception as _e:
            self._log(LogLevel.WARNING, f"pyarrow 不可用，Parquet 保存跳过: {_e}")
            return False

        try:
            if nodes is not None:
                # ★493.190B：复用 save() 已取到的节点，跳过二次冷召回
                _all = list(nodes)
            else:
                _all = self.node_pool.get_all_including_evicted()
            _saved = [n for n in _all if not getattr(n, 'ephemeral', False)]
            _m364_blocked = bool(getattr(self, "_m231c_l1_guard_blocked", None))
            # ★493.190C：按 4000 行分批构建 table，避免一次性 16k×38 列对象堆积
            # ★493.191：schema 兜底改为「整表统一」—— 任一批 table_from_rows 失败，
            #   全部批统一降级 JSON 后重建；否则 concat_tables 会因混批 schema 抛
            #   "Schema at index 1 was different"（190 实机两次 parquet 写盘失败根因）
            _CHUNK190 = 4000
            _chunks190 = []
            for _i190 in range(0, len(_saved), _CHUNK190):
                _chunk190 = self._nodes_to_parquet_columns(_saved[_i190:_i190 + _CHUNK190])
                if _chunk190:
                    _chunks190.append(_chunk190)
                del _chunk190
            _rows = [row for _c190 in _chunks190 for row in _c190]
            if _m364_blocked:
                _rows = [row for row in _rows if str(row.get("evol_level", "")).upper() != "L1"]
            if not _rows:
                self._log(LogLevel.INFO, "无节点，跳过 Parquet 保存")
                return True
            try:
                _tabs190 = [table_from_rows(_c190) for _c190 in _chunks190]
            except Exception as _schema_e:
                # ★3.1：struct/非struct 混合兜底（整表统一降级，保证各批 schema 一致）
                self._log(LogLevel.WARNING,
                          f"Parquet schema 推断失败，复杂列退化为JSON字符串列重试: {_schema_e}")
                _bad_cols = ("semantic_relations", "verification_history")
                for _r in _rows:
                    for _c in _bad_cols:
                        _v = _r.get(_c)
                        if not isinstance(_v, str):
                            _r[_c] = json.dumps(_v if isinstance(_v, list) else [_v],
                                                ensure_ascii=False, default=str)
                _tabs190 = [table_from_rows(_c190) for _c190 in _chunks190]
            if len(_tabs190) == 1:
                _table = _tabs190[0]
            else:
                import pyarrow as _pa190
                # ★493.192：permissive 提升 —— 分批独立推断会把「全空列表」推成
                #   list<null>、其他批推成 list<struct> ⇒ 默认 none 报
                #   "Schema at index 1 was different"（190/191 两次实机写盘失败根因）。
                _table = _pa190.concat_tables(_tabs190, promote_options="permissive")
            del _tabs190, _chunks190
            # ★第81批 T1-⑤：写 schema 版本/分层计数/checksum 元数据（回退 JSON 的判据来源）
            _lv_counts = {"L1": 0, "L2": 0, "L3": 0}
            for _r in _rows:
                _lv = str(_r.get("evol_level", "L1")).upper()
                if _lv in _lv_counts:
                    _lv_counts[_lv] += 1
            try:
                _checksum = self._compute_node_list_checksum(_saved)
            except Exception as _e:
                silent_exc(_e, where="PulseSnapshot._save_parquet_locked[424刀1]", level="debug")
                _checksum = ""
            try:
                _table = _table.replace_schema_metadata({
                    b"m81_schema_version": self._m81_parquet_expected_schema_version().encode("utf-8"),
                    b"node_count": str(len(_rows)).encode("utf-8"),
                    b"l1_count": str(_lv_counts["L1"]).encode("utf-8"),
                    b"l2_count": str(_lv_counts["L2"]).encode("utf-8"),
                    b"l3_count": str(_lv_counts["L3"]).encode("utf-8"),
                    b"node_list_checksum": str(_checksum).encode("utf-8"),
                    b"write_time": time.strftime("%Y-%m-%dT%H:%M:%S").encode("utf-8"),
                })
            except Exception as _md_e:
                self._log(LogLevel.WARNING, f"[第81批 T1] Parquet schema 元数据写入失败(忽略): {_md_e}")
            # ★v30.0修复：覆盖写（而非 append 写）。
            # 原实现直接 write_to_dataset 到正式目录，pyarrow 的 dataset 写入是
            # 「追加新文件」语义，每次全量保存都生成一批新的随机命名 parquet 文件，
            # 旧文件永不删除，导致 data/knowledge/parquet 无限膨胀（几个 G）。
            # 现改为：先写到临时目录 → 清理正式目录下旧分区文件 → 原子移动临时内容，
            # 保证正式目录始终只保留「当前最新一份」快照，不再累积历史文件。
            # ★493.183A：staging 写入 → 逐文件 fsync → 双版本原子切换
            _parent = os.path.dirname(self.parquet_dir) or "."
            _staging = os.path.join(_parent, "parquet_staging")
            _prev = os.path.join(_parent, "parquet_prev")
            # ★493.201A：基准 = **正式目录**（上一成功保存版本），不是 prev（上上版）。
            #   200 实机：首存把 16,746 轮转进 prev 后，正式已是 14,865，但基准仍取 prev
            #   ⇒ 每次 14,8xx < 16,746×0.95 被误判骤降、保存瘫痪。读不到正式再回退 prev。
            _prev_rows = -1
            try:
                _live201 = (self._parquet_health(self.parquet_dir)
                            if os.path.isdir(self.parquet_dir) else None)
                if _live201 and _live201.get("ok"):
                    _prev_rows = int(_live201.get("rows", -1))
            except Exception as _lh201:
                silent_exc(_lh201, where="PulseSnapshot._save_parquet_locked[201A live]", level="debug")
            if _prev_rows < 0:
                try:
                    _prev_health = self._parquet_health(_prev) if os.path.isdir(_prev) else None
                    if _prev_health and _prev_health.get("ok"):
                        _prev_rows = int(_prev_health.get("rows", -1))
                except Exception as _ph201:
                    silent_exc(_ph201, where="PulseSnapshot._save_parquet_locked[201A prev]", level="debug")
            # ★493.199：合法缩容标记消费（仅窗口内且行数≥预期×0.98 时放行）
            _shrink, _legal_ok, _expect199 = self._m199_effective_shrink(
                _prev_rows, len(_rows))
            if _shrink:
                self._log(LogLevel.WARNING,
                          f"[493.185A-1] 节点数骤降 {_prev_rows} → {len(_rows)}"
                          f"（<95%），保留旧版不轮转")
            elif _legal_ok and _prev_rows > len(_rows):
                # ★493.200D：只有真缩容方向才打「放行」；增长/持平不打（功能不变）
                self._log(LogLevel.INFO,
                          f"[493.199] 合法缩容放行: {_prev_rows} → {len(_rows)}"
                          f"（清理真删，预期 {_expect199}）")
            if os.path.isdir(_staging):
                shutil.rmtree(_staging, ignore_errors=True)
            os.makedirs(_staging, exist_ok=True)
            try:
                pq.write_to_dataset(
                    _table,
                    root_path=_staging,
                    partition_cols=["evol_level"] if PARQUET_SHARD_BY_EVOL_LEVEL else None,
                    compression=PARQUET_COMPRESSION if PARQUET_COMPRESSION else "snappy",
                )
                _fsynced = self._fsync_tree(_staging)
                self._log(LogLevel.INFO,
                          f"[493.183A] staging 已刷盘: {_fsynced} 个文件")
                if _m364_blocked and os.path.isdir(self.parquet_dir):
                    # ★493.367 刀1：守卫降级时保留旧 L1 分区文件（copy2 保留 mtime）
                    for _d364 in os.listdir(self.parquet_dir):
                        if "L1" in _d364.upper() and os.path.isdir(os.path.join(self.parquet_dir, _d364)):
                            try:
                                shutil.copytree(os.path.join(self.parquet_dir, _d364),
                                                os.path.join(_staging, _d364),
                                                copy_function=shutil.copy2, dirs_exist_ok=True)
                            except Exception as _e364c:
                                silent_exc(_e364c, "PulseSnapshot.parquet.preserve_l1", level="warning")
                # 轮转：旧正式版本 → prev（先清旧 prev）；骤降时改为另存 stale
                if not _shrink:
                    if os.path.isdir(_prev):
                        shutil.rmtree(_prev, ignore_errors=True)
                    if os.path.isdir(self.parquet_dir):
                        try:
                            os.rename(self.parquet_dir, _prev)
                        except Exception as _re:
                            self._log(LogLevel.WARNING,
                                      f"[493.183A] 旧版本轮转为 prev 失败（继续覆盖）: "
                                      f"{type(_re).__name__}: {_re}")
                else:
                    # ★493.187C：骤降时不切换正式目录 —— 只复制一份 stale 留证，staging 丢弃
                    _stale = os.path.join(_parent, "parquet_stale_" + time.strftime("%Y%m%d_%H%M%S"))
                    _live_rows = -1
                    try:
                        _lh = self._parquet_health(self.parquet_dir) if os.path.isdir(self.parquet_dir) else None
                        if _lh:
                            _live_rows = int(_lh.get("rows", -1))
                        if os.path.isdir(self.parquet_dir):
                            shutil.copytree(self.parquet_dir, _stale)
                        # ★493.187E：stale 只保留最近 3 份（按 mtime，删最旧）
                        _stale_dirs = sorted(
                            [d for d in os.listdir(_parent) if d.startswith("parquet_stale_")],
                            key=lambda d: os.path.getmtime(os.path.join(_parent, d)),
                            reverse=True)
                        _removed = 0
                        for _d in _stale_dirs[3:]:
                            shutil.rmtree(os.path.join(_parent, _d), ignore_errors=True)
                            _removed += 1
                        if _removed:
                            self._log(LogLevel.INFO,
                                      f"[493.187A-1] stale 保留 3 份，已清理 {_removed} 份")
                    except Exception as _stale_e:
                        silent_exc(_stale_e, where="PulseSnapshot._save_parquet_locked[187A-1]", level="debug")
                    self._log(LogLevel.WARNING,
                              f"[493.187A-1] 骤降 {_prev_rows} → {len(_rows)}：staging 已丢弃，"
                              f"正式目录 {_live_rows} 行保持不变")
                    # ★493.201B：丢弃 = 未落盘，返回 False（调用方不得再打「全量保存完成」）
                    return False
                # 切换：staging → 正式
                try:
                    os.rename(_staging, self.parquet_dir)
                except Exception as _se:
                    # ★493.185A-2：无条件回滚，不看 _old_ok / 不判目录是否存在
                    _rolled = False
                    if os.path.isdir(_prev):
                        try:
                            if os.path.isdir(self.parquet_dir):
                                shutil.rmtree(self.parquet_dir, ignore_errors=True)
                            os.rename(_prev, self.parquet_dir)
                            _rolled = True
                            self._log(LogLevel.ERROR,
                                      "[493.185A-2] staging 切换失败，已无条件回滚到 prev")
                        except Exception as _be:
                            self._log(LogLevel.CRITICAL,
                                      f"[493.185A-2] 回滚失败，parquet 目录可能缺失: "
                                      f"{type(_be).__name__}: {_be}")
                    if not _rolled:
                        # ★493.319 刀3：如实报告现状（分区/文件/行数实时统计），
                        #   不再用"目录为空"这种与实际相反的措辞。
                        _part319 = _files319 = _rows319 = 0
                        try:
                            if os.path.isdir(self.parquet_dir):
                                _part319 = sum(
                                    1 for _d in os.listdir(self.parquet_dir)
                                    if os.path.isdir(os.path.join(self.parquet_dir, _d)))
                                _h319 = self._parquet_health(self.parquet_dir)
                                _files319 = int(_h319.get("files", 0) or 0)
                                _rows319 = int(_h319.get("rows", 0) or 0)
                        except Exception as _e319s:
                            silent_exc(_e319s,
                                       where="PulseSnapshot._save_parquet_locked[319stats]",
                                       level="debug")
                        self._log(LogLevel.CRITICAL,
                                  f"[493.185A-2] 无 prev 可回滚（首版尚无 prev 副本，"
                                  f"不代表数据丢失），当前 parquet 目录: "
                                  f"分区={_part319} 文件={_files319} 行={_rows319}")
                    raise
                self._fsync_dir(_parent)
                self._log(LogLevel.INFO,
                          f"[493.183A] 双版本切换完成: {self.parquet_dir}（上一版 {_prev}）")
                # ★493.199A3：保存成功 ⇒ 一次性标记消费完毕（失败回滚时保留，等重试/超时）
                self._m199_legal_shrink = None
            finally:
                if os.path.isdir(_staging):
                    shutil.rmtree(_staging, ignore_errors=True)
            self._log(LogLevel.INFO,
                      f"Parquet 快照已保存(覆盖写): {len(_rows)} 节点 → {self.parquet_dir}")
            self._m189_parquet_write_sec = time.time() - _t_pq1890
            # ★493.189B-1：保存路径用后立即释放大对象（仅此路径，不全仓 gc）
            try:
                del _all, _rows, _table
            except Exception as _de189:
                silent_exc(_de189, where="PulseSnapshot._save_parquet_locked[189B-1]", level="debug")
            try:
                gc.collect()
            except Exception as _gce189:
                silent_exc(_gce189, where="PulseSnapshot._save_parquet_locked[189B-1gc]", level="debug")
            return True
        except Exception as _e:
            # ★3.1：JSON 主快照正常时 Parquet 失败不影响运行，降为 WARNING（星轨第八批3.3）
            self._log(LogLevel.WARNING, f"Parquet 保存失败(JSON主快照不受影响): {_e}")
            return False

    def _fsync_file(self, path: str) -> bool:
        """★493.183A：单文件强制刷盘。失败只留痕不抛异常。"""
        try:
            with open(path, "rb+") as _fh:
                os.fsync(_fh.fileno())
            return True
        except Exception as _e:
            silent_exc(_e, where="PulseSnapshot._fsync_file", level="debug")
            return False

    def _fsync_tree(self, root: str) -> int:
        """★493.183A：递归把目录下所有文件刷盘，返回成功刷盘的文件数。"""
        _n = 0
        for _dp, _dn, _fn in os.walk(root):
            for _f in _fn:
                if self._fsync_file(os.path.join(_dp, _f)):
                    _n += 1
        return _n

    def _fsync_dir(self, path: str) -> None:
        """★493.183A：目录项刷盘。POSIX 有效；Windows 直接跳过（不抛不记）。"""
        if os.name == "nt":
            # ★493.314 刀4：Windows 不支持对目录 os.open/fsync，入口直接返回，
            #   不再每次落盘白抛 PermissionError + 记一条 debug。
            return
        try:
            _fd = os.open(path, os.O_RDONLY)
            try:
                os.fsync(_fd)
            finally:
                os.close(_fd)
        except Exception as _e:
            silent_exc(_e, where="PulseSnapshot._fsync_dir", level="debug")

    def _cleanup_parquet_files(self):
        """★v30.0新增：清理 parquet 目录下旧的 evol_level 分区文件。

        ★493.183A：本方法已不在保存路径调用（改由 staging→prev 双版本轮转），
        保留仅供运维手工清理时使用。

        只删除 evol_level=* 目录（数据分区），保留目录本身，避免误删其他文件。
        """
        if not os.path.isdir(self.parquet_dir):
            return
        try:
            for _entry in os.listdir(self.parquet_dir):
                if _entry.startswith("evol_level="):
                    _path = os.path.join(self.parquet_dir, _entry)
                    if os.path.isdir(_path):
                        shutil.rmtree(_path, ignore_errors=True)
        except Exception as _e:
            self._log(LogLevel.WARNING, f"清理旧 Parquet 分区文件失败（忽略）: {_e}")

    def load_parquet(self) -> list[PulseNode]:
        """★阶段A：从 Parquet 读回全部节点（流式，逐行 from_dict）。"""
        try:
            import pyarrow.parquet as pq
        except Exception as _e:
            self._log(LogLevel.WARNING, f"pyarrow 不可用，Parquet 加载跳过: {_e}")
            return []
        if not os.path.isdir(self.parquet_dir):
            self._log(LogLevel.DEBUG, f"Parquet 目录不存在(正常降级): {self.parquet_dir}")
            return []
        try:
            # ★14.49优化：read_table 直接读分区目录（跳过 ParquetDataset 创建开销）
            #   实测：ParquetDataset 0.841s → read_table 0.353s（纯读取快2.4x）
            #   to_batches 分批处理：减少内存峰值
            _table = pq.read_table(self.parquet_dir)
            _nodes = []
            for _batch in _table.to_batches(max_chunksize=2000):
                for _row in _batch.to_pylist():
                    try:
                        # ★第83批 T-d1：evol_level 是**分区目录名**（evol_level=Lx）编码，
                        #   不在 parquet 文件列内；整目录读取不得依赖 pyarrow 自动注入，
                        #   显式回填，避免 from_dict 静默默认 L1 造成 L2/L3 分层塌缩。
                        _lv83 = _row.get("evol_level") or ""
                        _node = PulseNode.from_dict(
                            self._parquet_row_to_dict(_row, level=_lv83 or None))
                        _nodes.append(_node)
                    except Exception as _e:
                        self._log(LogLevel.ERROR, f"Parquet 节点恢复失败: {_e}")
            self._log(LogLevel.INFO, f"Parquet 快照加载: {len(_nodes)} 节点")
            return _nodes
        except Exception as _e:
            self._log(LogLevel.ERROR, f"Parquet 加载失败: {_e}")
            return []

    def load_parquet_by_level(self, level: str) -> list[PulseNode]:
        """★阶段A：按 evol_level 只读一个分区（冷层召回的关键接口，分区剪裁）。"""
        try:
            import pyarrow.parquet as pq
        except Exception as _e178:
            silent_exc(_e178, where="nucleus/mnemosyne/PulseSnapshot.py::load_parquet_by_level.3545", level="debug")
            return []
        _level_dir = os.path.join(self.parquet_dir, f"evol_level={level}")
        if not os.path.isdir(_level_dir):
            return []
        try:
            _table = pq.read_table(_level_dir)
            _nodes = []
            # ★493.102 刀2（M2-1a）：按批读，替代整表 `to_pylist()` 全量物化。
            #   与 load_parquet()（3509 行）同一分批模式，结果顺序/内容完全一致，仅降内存峰值。
            for _batch in _table.to_batches(max_chunksize=2000):
                for _row in _batch.to_pylist():
                    try:
                        # 分区列 evol_level 不在文件内，需显式回填 level
                        _nodes.append(PulseNode.from_dict(self._parquet_row_to_dict(_row, level=level)))
                    except Exception as e:
                        self._log(LogLevel.DEBUG, f"数据处理异常已忽略: {type(e).__name__}: {e}")
            return _nodes
        except Exception as _e:
            self._log(LogLevel.ERROR, f"Parquet 按层加载失败({level}): {_e}")
            return []

    def migrate_to_parquet(self) -> dict[str, Any]:
        """★阶段A：一次性迁移工具——旧 JSON 快照 → Parquet（只读旧 + 写新，不删旧）。"""
        _result = {"status": "skipped", "json_nodes": 0, "parquet_nodes": 0, "verified": False}
        if not os.path.exists(self.snapshot_path):
            _result["status"] = "no_json"
            return _result
        try:
            _data = safe_read_json(self.snapshot_path, default={})
            _nodes_data = _data.get("nodes", [])
            _result["json_nodes"] = len(_nodes_data)
            _nodes = []
            for _nd in _nodes_data:
                try:
                    _nodes.append(PulseNode.from_dict(_nd))
                except Exception as e:
                    self._log(LogLevel.WARNING, f"异常已忽略（需关注）: {type(e).__name__}: {e}")
            if not self.save_parquet():
                _result["status"] = "save_failed"
                return _result
            # 校验：读回 Parquet 对比 node_id 集合
            _parquet_nodes = self.load_parquet()
            _result["parquet_nodes"] = len(_parquet_nodes)
            _json_ids = {n.node_id for n in _nodes}
            _parquet_ids = {n.node_id for n in _parquet_nodes}
            _result["verified"] = _json_ids == _parquet_ids
            _result["status"] = "verified" if _result["verified"] else "mismatch"
            return _result
        except Exception as _e:
            print(f"[WARNING] PulseSnapshot.py:1428: {type(_e).__name__}: {_e}")
            _result["status"] = "error"
            _result["error"] = str(_e)
            return _result


# ========== 自测 ==========
# _m70_t4_snapshot_hotcold

# ============================================================================
# 第102批 T-102a：落盘链路「引用完整性」守卫（悬空边不落盘）
# ============================================================================
# 背景（烛微第2期 D160）：快照里 sem/linked 两类边约 2.69% 指向已被删除的节点，
# 这些悬空边①白占体积 ②让多跳检索在幽灵节点处静默截断。本守卫在**落盘前**
# 就地剔除指向「已知节点集合之外」的边，保证盘上无悬空引用。
# 零回归设计：仅删除目标不存在的边；开关关闭时一行都不改。

_M102_DANGLING_GUARD_DEFAULT = True

_m102_logger = get_module_logger("PulseSnapshot")


def _m102_dangling_guard_on() -> bool:
    """灰度开关：落盘前是否过滤悬空边（默认开）。"""
    try:
        import config as _cfg
        return bool(getattr(_cfg, "ENABLE_M102_DANGLING_EDGE_GUARD",
                            _M102_DANGLING_GUARD_DEFAULT))
    except Exception as _e169:
        silent_exc(_e169, where="nucleus/mnemosyne/PulseSnapshot.py::_m102_dangling_guard_on.3614", level="debug")
        return _M102_DANGLING_GUARD_DEFAULT


def _m102_filter_dangling_edges(snapshot: dict, extra_ids=None) -> tuple:
    """就地过滤 snapshot["nodes"] 里的悬空边。

    Args:
        snapshot: 待落盘的快照 dict（含 "nodes" 列表，元素为 dict）
        extra_ids: 额外的已知节点 ID 集合（如节点池全量 + 冷存索引）。
            ★为 None 表示「无法取得可靠全集」→ 直接跳过（绝不误删）。

    Returns:
        (sem_removed, linked_removed, known_count)
    """
    if not isinstance(snapshot, dict) or extra_ids is None:
        return (0, 0, 0)
    _nodes = snapshot.get("nodes")
    if not isinstance(_nodes, list) or not _nodes:
        return (0, 0, 0)
    _known = set()
    for _n in _nodes:
        if isinstance(_n, dict):
            _id = _n.get("node_id")
            if _id:
                _known.add(str(_id))
    for _x in (extra_ids or ()):
        _known.add(str(_x))
    if not _known:
        return (0, 0, 0)
    _srm = _lrm = 0
    for _n in _nodes:
        if not isinstance(_n, dict):
            continue
        _sr = _n.get("semantic_relations")
        if isinstance(_sr, list) and _sr:
            _keep = []
            for _it in _sr:
                _tg = _it.get("target_node_id") if isinstance(_it, dict) else _it
                if _tg is None:
                    continue
                if str(_tg) in _known:
                    _keep.append(_it)
                else:
                    _srm += 1
            if len(_keep) != len(_sr):
                _n["semantic_relations"] = _keep
        _ln = _n.get("linked_nodes")
        if isinstance(_ln, list) and _ln:
            _keep2 = [x for x in _ln if x is not None and str(x) in _known]
            _lrm += len(_ln) - len(_keep2)
            if len(_keep2) != len(_ln):
                _n["linked_nodes"] = _keep2
    return (_srm, _lrm, len(_known))


def _m102_cold_index_ids(cache: dict) -> set:
    """冷存索引（cold.index.json 的键）中的节点 ID，按文件 mtime 缓存。"""
    try:
        _p = os.path.normpath(os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "..", "..", "data", "knowledge", "cold.index.json"))
        if not os.path.isfile(_p):
            return set()
        _mt = os.path.getmtime(_p)
        if cache.get("mtime") == _mt and "ids" in cache:
            return cache["ids"]
        with open(_p, encoding="utf-8", errors="replace") as _f:
            _d = json.load(_f)
        _ids = {str(k) for k in _d} if isinstance(_d, dict) else set()
        cache["mtime"] = _mt
        cache["ids"] = _ids
        return _ids
    except Exception as _e:
        _m102_logger.debug(f"[第102批 T-102a] 冷存索引读取失败(已忽略): "
                           f"{type(_e).__name__}: {_e}")
        return set()


def _m102_sidecar_node_ids(self) -> set:
    """快照自身之外的已知节点 ID（节点池全量 + 冷存索引）。

    ★返回 None 表示节点池不可用（无法得到可靠全集）→ 调用方必须跳过过滤，
    否则会把「指向快照外合法节点」的边误判为悬空。
    """
    _pool = getattr(self, "node_pool", None)
    if _pool is None:
        return None
    _ids = set()
    try:
        _all = _pool.get_all_including_evicted()
    except Exception as e:
        silent_exc(e, where="nucleus.mnemosyne.PulseSnapshot::_m102_sidecar_node_ids L2985", level="debug")
        return None
    try:
        for _n in (_all or []):
            _id = getattr(_n, "node_id", None)
            if _id:
                _ids.add(str(_id))
    except Exception as e:
        silent_exc(e, where="nucleus.mnemosyne.PulseSnapshot::_m102_sidecar_node_ids L2992", level="debug")
        return None
    _ids |= _m102_cold_index_ids(getattr(self, "_m102_cold_cache", {})
                                 if isinstance(getattr(self, "_m102_cold_cache", None), dict)
                                 else {})
    return _ids


PulseSnapshot._m102_sidecar_node_ids = _m102_sidecar_node_ids
