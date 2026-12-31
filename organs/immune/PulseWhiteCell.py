"""PulseWhiteCell —— PulseWhiteCell 相关实现

版本: v10 PulseNet
设计: 路灯、小林、星轨
日期: 2026年9月9日
"""

import json
import os
import sys

from nucleus.data.path_utils import (
    safe_relpath as _safe_relpath,  # ★第55批 T3（跨盘安全，同盘行为与 os.path.relpath 一致）
)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

"""
PulseWhiteCell —— 脉冲驱动白细胞（免疫系统第一器官 · v9.5 分层脉冲版）
版本: v9.5 PulseNet
设计: 路灯、小林、星轨
日期: 2026年6月9日
更新: 2026年6月13日（P0-2+P0-5: 五合一全面改造——事件枚举+统一日志+命名规范+get_stats+自测同步）
更新: 2026年6月14日（v9.5: 免疫告警标记layer=L0，扫描结果标记layer=L3，适配分层异步调度）

职责:
    1. 异常检测：接收 WhiteCellEvent.SCAN 脉冲，扫描系统异常
    2. 自动修复：检测到错误时尝试预定义的修复策略
    3. 免疫记忆：记录修复成功的错误特征，下次快速匹配
    4. 异常告警：无法修复时发射 SystemEvent.ALARM 脉冲（L0生命线层）
    5. 安全事件收集：订阅SecurityEvent.*，更新免疫记忆
    6. 免疫记忆泛化：从安全事件中提取交互模式，实现免疫记忆泛化
"""

import random
import re
import threading
import time
from typing import Any

from base.BasePulseOrgan import BasePulseOrgan
from nucleus._silent_except import silent_exc
from nucleus.const import (
    HeartEvent,
    LogLevel,
    SecurityEvent,
    SystemEvent,
    WhiteCellEvent,
)


# ★493.469 A184-1：尾部窗口读取（默认 512KB/约 2000 行；禁止全量 readlines）
_M49469_TAIL_MAX_BYTES = 512 * 1024
_M49469_TAIL_MAX_LINES = 2000
_M49469_BUILTIN_TYPES = frozenset({
    "int", "str", "dict", "list", "float", "bool", "tuple", "set", "frozenset",
    "bytes", "bytearray", "NoneType", "object", "function", "module", "type",
    "complex", "range", "slice", "zip", "map", "filter",
})
_M49469_SEARCH_DIRS = ("nucleus", "organs", "functions", "base", "utils", "hardware")
_M49469_CLASS_INDEX: dict[str, str] = {}
_M49469_CLASS_INDEX_ROOT = ""
_M49469_CLASS_INDEX_LOCK = threading.Lock()
# 可供测试/诊断覆盖的日志路径（生产保持空串=默认 logs/pulse.log）
_M49469_LOG_FILE_PATH = ""

# ★493.477 WP5-a：免疫记忆持久化（测试可 monkeypatch 下列路径常量到 tmp）
_M49477_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_M49477_IMMUNE_PATH = os.path.join(_M49477_ROOT, "data", "immune", "immune_memory.json")
_M49477_CORRUPT_DIR = os.path.join(_M49477_ROOT, "data", "corrupted")
_M49477_SAVE_EVERY = 10
_M49477_SAVE_INTERVAL = 300.0


def _m49474_white_cell_apply_on() -> bool:
    """★493.474 D11b：白细胞写源码开关（默认关；关=拒绝写盘，只读分析保留）。"""
    try:
        import config as _c49474
        return bool(getattr(_c49474, "ENABLE_M49474_WHITE_CELL_APPLY", False))
    except Exception as _e49474:
        silent_exc(_e49474, where="PulseWhiteCell._m49474_white_cell_apply_on", level="debug")
        return False


def _m49469_project_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _m49469_class_file_index(project_root: str) -> dict[str, str]:
    """★A184-1：包内类名→文件索引（os.scandir 递归，限定真实包，缓存；不用 os.walk）。"""
    global _M49469_CLASS_INDEX_ROOT
    _root = os.path.abspath(project_root or _m49469_project_root())
    with _M49469_CLASS_INDEX_LOCK:
        if _M49469_CLASS_INDEX and _M49469_CLASS_INDEX_ROOT == _root:
            return _M49469_CLASS_INDEX
        _idx: dict[str, str] = {}
        _class_re = re.compile(r"^\s*class\s+([A-Za-z_][A-Za-z0-9_]*)\b", re.M)
        for _pkg in _M49469_SEARCH_DIRS:
            _base = os.path.join(_root, _pkg)
            if not os.path.isdir(_base):
                continue
            _stack = [_base]
            while _stack:
                _cur = _stack.pop()
                try:
                    _entries = sorted(os.scandir(_cur), key=lambda _e: _e.name, reverse=True)
                except OSError as _e_os:
                    silent_exc(_e_os, "PulseWhiteCell._m49469_class_file_index.scandir", level="debug")
                    continue
                for _ent in _entries:
                    try:
                        if _ent.is_dir(follow_symlinks=False):
                            if _ent.name in ("__pycache__", ".git", "archive", "tmp"):
                                continue
                            _stack.append(_ent.path)
                        elif _ent.name.endswith(".py") and _ent.is_file(follow_symlinks=False):
                            try:
                                with open(_ent.path, encoding="utf-8", errors="ignore") as _fh:
                                    _text = _fh.read()
                            except OSError as _e_rd:
                                silent_exc(_e_rd, "PulseWhiteCell._m49469_class_file_index.read", level="debug")
                                continue
                            for _m in _class_re.finditer(_text):
                                _cn = _m.group(1)
                                if _cn and _cn not in _idx:
                                    _idx[_cn] = _ent.path
                    except OSError as _e_sc:
                        silent_exc(_e_sc, "PulseWhiteCell._m49469_class_file_index.scan", level="debug")
                        continue
        _M49469_CLASS_INDEX.clear()
        _M49469_CLASS_INDEX.update(_idx)
        _M49469_CLASS_INDEX_ROOT = _root
        return _M49469_CLASS_INDEX


def _m49469_lookup_class_file(class_name: str, project_root: str) -> str | None:
    """★A184-1：定位工程类文件；内建/未知类返回 None；只读已加载模块或包索引。"""
    _cn = str(class_name or "").strip()
    if not _cn or _cn in _M49469_BUILTIN_TYPES or not _cn.isidentifier():
        return None
    # 1) 优先 sys.modules 已加载类（无盘扫描）
    for _mod in list(sys.modules.values()):
        if _mod is None:
            continue
        try:
            _obj = getattr(_mod, _cn, None)
            _path = getattr(_mod, "__file__", None)
            if isinstance(_obj, type) and _obj.__name__ == _cn and _path and os.path.isfile(_path):
                _rp = os.path.abspath(_path)
                if os.path.commonpath([_rp, os.path.abspath(project_root)]) == os.path.abspath(project_root):
                    return _rp
        except (OSError, ValueError, TypeError) as _e_mod:
            silent_exc(_e_mod, "PulseWhiteCell._m49469_lookup_class_file.mod", level="debug")
            continue
    # 2) 包索引（nucleus/organs/functions/base/utils/hardware）
    _idx = _m49469_class_file_index(project_root)
    return _idx.get(_cn)


class PulseWhiteCell(BasePulseOrgan):
    """
    脉冲驱动白细胞（v9.5 分层脉冲版）

    免疫流程:
        WhiteCellEvent.SCAN 脉冲到达
        → 检查系统错误计数
        → 尝试匹配免疫记忆中的已知错误
        → 执行修复策略
        → 成功 → 更新免疫记忆
        → 失败 → 发射 SystemEvent.ALARM 脉冲（L0生命线层）
    """

    def __init__(self, organ_name: str = "白细胞"):
        super().__init__(organ_name)

        # 关联组件
        self.node_pool = None

        # 免疫记忆：错误特征 → 修复策略 + 成功率
        self._immune_memory: dict[str, dict[str, Any]] = {}
        self._max_immune_memory = 200  # ★v25.0治理：最大免疫记忆条目数
        self._immune_memory_ttl = 86400 * 30  # ★v25.0治理：30天未命中的条目自动清理

        # 修复策略库
        self._repair_strategies = {
            "timeout": "增加超时阈值并重试",
            "connection": "检查网络连接并重新建立",
            "memory": "触发知识淘汰释放内存",
            "database": "执行数据库完整性检查",
            "encoding": "切换编码格式重试",
        }

        # 统计
        self._scan_count = 0
        self._repair_count = 0
        self._success_count = 0
        self._fail_count = 0

        self._security_event_count = 0
        self.sandbox_core = None

        # ===== v20.0支点C：行为模式偏离检测 =====
        # ★v30.0负载均衡修复：随机错峰初始化，避免与其他器官取模任务同点共振
        self._behavior_check_counter = random.randint(1, 149)
        self._behavior_check_interval = 150       # 每150次心跳检测一次
        self._behavior_history: list[dict[str, Any]] = []  # 行为历史快照（最多5份）
        self._max_behavior_history = 5
        # ===== v20.0支点C结束 =====
        # ===== P2-3: 免疫记忆泛化 =====
        self._interaction_patterns: dict[str, dict[str, Any]] = {}
        self._pattern_match_count = 0
        self._recent_ethics_events: list[float] = []  # 最近伦理事件的时间戳
        self._ethics_spam_threshold = 5  # 10秒内超过此数视为高频交互
        self._ethics_spam_window = 10.0  # 时间窗口（秒）

        # ===== v25.2新增：脉冲异常自动检测与修复建议 =====
        self._pulse_exception_cache: dict[str, dict] = {}  # 异常缓存：key=器官+属性
        self._pending_patches: list[dict] = []  # 待修复补丁列表
        self._max_pending_patches = 20  # 最大待修复补丁数
        self._last_log_scan_time = 0.0  # 上次日志扫描时间
        self._log_scan_interval = 300.0  # 日志扫描间隔（5分钟）
        self._pulse_exception_count = 0  # 累计检测到的脉冲异常数
        # ★493.469 A184-1：扫描/补丁生成移出器官锁（后台线程 + 短状态锁）
        self._m49469_scan_lock = threading.Lock()
        self._m49469_scan_thread: threading.Thread | None = None
        self._m49469_scan_inflight = False
        self._m49469_scan_worker_errors = 0
        self._m49469_last_scan_result = None

        # ★属性初始化完整性补全（自动审查添加）
        self._thymus = None

    def set_sandbox_core(self, core):
        self.sandbox_core = core
    def set_thymus(self, thymus):
        """
        ★v22.0 M5新增：注入胸腺引用。
        用于在免疫记忆未命中时查询胸腺的精英策略库。
        """
        self._thymus = thymus
    # ========== 框架注入接口 ==========

    def set_node_pool(self, pool):
        self.node_pool = pool

    # ========== 脉冲入口 ==========

    def on_pulse(self, pulse: dict[str, Any]) -> dict[str, Any] | None:
        event_type = pulse.get("event_type", "")
        payload = pulse.get("payload", {})

        if event_type == WhiteCellEvent.SCAN:
            return self._on_scan(payload)
        elif event_type == SystemEvent.ERROR_REPORT:
            return self._on_error_report(payload)
        elif event_type == HeartEvent.BEAT:
            return self._on_heartbeat(payload)
        elif event_type == SystemEvent.STATUS_REQUEST:
            return self._on_status_request()
        elif event_type in (SecurityEvent.BLOCKED, SecurityEvent.PASSED,
                            SecurityEvent.THREAT_DETECTED, SecurityEvent.SANDBOX_VIOLATION):
            self._on_security_event(payload, event_type)
            return None
        return None

    # ========== 事件处理 ==========

    # ========== ★493.469 A184-1：扫描/补丁生成移出器官锁 ==========

    def _m49469_tail_scan_on(self) -> bool:
        try:
            import config as _cfg49469
            return bool(getattr(_cfg49469, "A184_WHITE_CELL_TAIL_SCAN", True))
        except Exception as _e49469c:
            silent_exc(_e49469c, "PulseWhiteCell._m49469_tail_scan_on", level="debug")
            return True

    def _m49469_scan_state_lock(self):
        _lk = getattr(self, "_m49469_scan_lock", None)
        if _lk is None:
            _lk = threading.Lock()
            self._m49469_scan_lock = _lk
        return _lk

    def _m49469_run_node_health(self) -> tuple[int, int, int]:
        """节点池健康检查（纯内存快检，可在锁内同步执行）。"""
        errors_found = 0
        errors_repaired = 0
        errors_failed = 0
        if self.node_pool:
            try:
                stats = self.node_pool.get_stats()
                total_nodes = stats.get("total_nodes", 0)
            except Exception as _e_h:
                silent_exc(_e_h, "PulseWhiteCell._m49469_run_node_health", level="debug")
                total_nodes = 0
            if total_nodes == 0:
                self._log(LogLevel.WARNING, "节点池为空，可能存在数据丢失")
                repair_result = self._attempt_repair("database", "节点池为空")
                if repair_result["success"]:
                    errors_repaired += 1
                else:
                    errors_failed += 1
                errors_found += 1
            if total_nodes > 100000:
                self._log(LogLevel.WARNING, f"节点池过大: {total_nodes}")
                repair_result = self._attempt_repair("memory", f"节点池过大: {total_nodes}")
                if repair_result["success"]:
                    errors_repaired += 1
                else:
                    errors_failed += 1
                errors_found += 1
        return errors_found, errors_repaired, errors_failed

    def _m49469_emit_scan_result(self, errors_found: int, errors_repaired: int,
                                 errors_failed: int) -> dict[str, Any]:
        self._emit(WhiteCellEvent.SCAN_RESULT, {
            "errors_found": errors_found,
            "errors_repaired": errors_repaired,
            "errors_failed": errors_failed,
            "immune_memory_size": len(self._immune_memory),
            "pending_patches": len(self._pending_patches),
            "pulse_exceptions_detected": self._pulse_exception_count,
        }, priority=4, layer="L3")
        if errors_failed > 0:
            self._emit(SystemEvent.ALARM, {
                "type": "immune_failure",
                "failed_count": errors_failed,
                "message": f"免疫系统无法修复 {errors_failed} 个错误",
            }, priority=8, layer="L0")
        return {
            "status": "scanned",
            "errors_found": errors_found,
            "errors_repaired": errors_repaired,
            "errors_failed": errors_failed,
        }

    def _m49469_scan_worker(self) -> None:
        """后台执行日志尾部扫描/补丁生成（器官锁外）；完成后按原契约投递事件。"""
        try:
            _ef, _er, _efail = self._m49469_run_node_health()
            try:
                _pr = self._detect_pulse_exceptions()
            except Exception as _e_det:
                silent_exc(_e_det, "PulseWhiteCell._m49469_scan_worker.detect", level="warning")
                _pr = {"detected": 0, "patches_generated": 0}
            _ef += int(_pr.get("detected", 0) or 0)
            _er += int(_pr.get("patches_generated", 0) or 0)
            _res = self._m49469_emit_scan_result(_ef, _er, _efail)
            self._m49469_last_scan_result = _res
        except Exception as _e_w:
            self._m49469_scan_worker_errors = int(getattr(self, "_m49469_scan_worker_errors", 0)) + 1
            silent_exc(_e_w, "PulseWhiteCell._m49469_scan_worker", level="warning")
        finally:
            _lk = self._m49469_scan_state_lock()
            with _lk:
                self._m49469_scan_inflight = False

    def _on_scan(self, payload: dict) -> dict[str, Any]:
        """执行系统扫描（★A184-1：默认尾部读+后台移锁；A184_WHITE_CELL_TAIL_SCAN=False 旧同步）"""
        self._scan_count += 1

        if not self._m49469_tail_scan_on():
            # 回滚开关：旧同步路径（仅用于回滚；仍不伪造 payload/count）
            _now = time.time()
            _ef, _er, _efail = self._m49469_run_node_health()
            if _now - self._last_log_scan_time >= self._log_scan_interval:
                self._last_log_scan_time = _now
                _pr = self._detect_pulse_exceptions()
                _ef += _pr.get("detected", 0)
                _er += _pr.get("patches_generated", 0)
            return self._m49469_emit_scan_result(_ef, _er, _efail)

        _now = time.time()
        _due = (_now - self._last_log_scan_time) >= self._log_scan_interval
        if not _due:
            _ef, _er, _efail = self._m49469_run_node_health()
            return self._m49469_emit_scan_result(_ef, _er, _efail)

        _scheduled = False
        _th = None
        _lk = self._m49469_scan_state_lock()
        with _lk:
            if not getattr(self, "_m49469_scan_inflight", False):
                self._m49469_scan_inflight = True
                self._last_log_scan_time = _now
                _th = threading.Thread(
                    target=self._m49469_scan_worker,
                    name="white_cell_scan",
                    daemon=True,
                )
                self._m49469_scan_thread = _th
                _scheduled = True
        if _scheduled:
            _th.start()
            return {
                "status": "scanned", "scheduled": True, "completed": False,
                "errors_found": 0, "errors_repaired": 0, "errors_failed": 0,
            }
        # 已有扫描在途：不重复读盘/不重复生成补丁，仅做快健康检查并投递结果
        _ef, _er, _efail = self._m49469_run_node_health()
        return self._m49469_emit_scan_result(_ef, _er, _efail)

    def _m49469_read_tail_lines(self, log_file: str) -> list[str]:
        """★A184-1：seek 尾部固定字节/行窗口，截断到行首；不调用 readlines()。"""
        try:
            if not os.path.exists(log_file):
                return []
            _size = os.path.getsize(log_file)
            if _size <= 0:
                return []
            _start = max(0, int(_size) - int(_M49469_TAIL_MAX_BYTES))
            with open(log_file, "rb") as _f:
                _f.seek(_start)
                _raw = _f.read(int(_M49469_TAIL_MAX_BYTES))
            if _start > 0:
                _nl = _raw.find(b"\n")
                if _nl < 0:
                    return []
                _raw = _raw[_nl + 1:]
            _text = _raw.decode("utf-8", errors="ignore")
            _lines = _text.splitlines()
            if len(_lines) > _M49469_TAIL_MAX_LINES:
                _lines = _lines[-_M49469_TAIL_MAX_LINES:]
            return _lines
        except Exception as _e_tail:
            silent_exc(_e_tail, "PulseWhiteCell._m49469_read_tail_lines", level="warning")
            return []

    def _on_heartbeat(self, payload: dict) -> dict[str, Any]:
        """v20.0支点C：心跳驱动行为模式检测"""
        # GIL-dependent atomic increment (safe on CPython 3.11/3.12, review before free-threaded migration)
        self._behavior_check_counter += 1
        if self._behavior_check_counter % self._behavior_check_interval == 0:
            self._behavior_check_counter = 0
            self._detect_behavioral_anomaly()
        return {"status": "ok"}
    def _detect_behavioral_anomaly(self):
        """
        v20.0支点C：行为模式偏离检测。
        
        检测曈曈自身行为模式是否异常：
        1. 知识节点总数突变——可能与肾脏过度淘汰或胃消化异常有关
        2. 错误报告频率异常——可能有系统性故障
        3. 连续多次检测未发现新问题——可能检测机制失效
        
        检测到异常时发射SystemEvent.ALARM（L0），写入InsightBoard。
        """
        _anomalies = []
        _now = time.time()

        # 1. 知识节点总数突变检测
        if self.node_pool:
            _stats = self.node_pool.get_stats()
            _total = _stats.get("total_nodes", 0)

            if self._behavior_history:
                _prev = self._behavior_history[-1]
                _prev_total = _prev.get("total_nodes", _total)
                _delta = _total - _prev_total
                _delta_pct = _delta / max(1, _prev_total) * 100

                # 节点数骤降超过20%——可能肾脏过度淘汰
                if _delta_pct < -20:
                    _anomalies.append({
                        "type": "knowledge_shrink",
                        "detail": f"知识节点骤降{abs(_delta_pct):.0f}%（{_prev_total}→{_total}），"
                                 f"需检查肾脏淘汰策略是否过于激进",
                    })
                # 节点数骤增超过50%——可能胃消化了低质量内容
                elif _delta_pct > 50 and _total > 100:
                    _anomalies.append({
                        "type": "knowledge_surge",
                        "detail": f"知识节点骤增{_delta_pct:.0f}%（{_prev_total}→{_total}），"
                                 f"需检查是否有低质量知识涌入",
                    })

        # 2. 错误报告频率异常检测
        _recent_errors = [
            t for t in self._recent_ethics_events
            if _now - t < 1800  # 30分钟内
        ]
        if len(_recent_errors) >= 8:
            _anomalies.append({
                "type": "error_frequency_high",
                "detail": f"30分钟内收到{len(_recent_errors)}次伦理/安全事件，"
                         f"需检查是否有攻击或误判",
            })

        # 3. 免疫记忆长期无新增——可能检测机制失效
        _memory_age = 0
        for _entry in self._immune_memory.values():
            _age = _now - _entry.get("first_seen", _now)
            _memory_age = max(_memory_age, _age)
        if _memory_age > 86400 * 7 and len(self._immune_memory) < 5:
            _anomalies.append({
                "type": "immune_memory_stale",
                "detail": f"免疫记忆已超过7天无新增（共{len(self._immune_memory)}条），"
                         f"可能检测机制覆盖不足",
            })

        # 保存行为快照
        self._behavior_history.append({
            "timestamp": _now,
            "total_nodes": self.node_pool.get_stats().get("total_nodes", 0) if self.node_pool else 0,
            "immune_memory_size": len(self._immune_memory),
            "error_count": len(_recent_errors),
        })
        if len(self._behavior_history) > self._max_behavior_history:
            self._behavior_history = self._behavior_history[-self._max_behavior_history:]

        # 处理异常
        if _anomalies:
            for _anomaly in _anomalies:
                self._log(LogLevel.WARNING, f"行为偏离检测: {_anomaly['detail']}")

                # 发射L0层告警
                self._emit(SystemEvent.ALARM, {
                    "type": "behavioral_anomaly",
                    "anomaly_type": _anomaly["type"],
                    "message": _anomaly["detail"],
                }, priority=8, layer="L0")

                # 写入InsightBoard，供深度自我审视和主动交互使用
                try:
                    from nucleus.InsightBoard import get_insight_board
                    _board = get_insight_board()
                    _board.post(
                        insight_type="behavioral_anomaly",
                        content=_anomaly["detail"],
                        source_loop="行为模式偏离检测",
                        related_dimension=_anomaly["type"],
                        confidence=0.75,
                        keywords=["行为异常", _anomaly["type"], "自我守护"]
                    )
                except Exception as e:
                    self._log(LogLevel.ERROR, f'异常: {e}')
    def _on_error_report(self, payload: dict) -> dict[str, Any]:
        """接收错误报告并尝试修复"""
        error_type = payload.get("error_type", "unknown")
        error_message = payload.get("error_message", "")
        source_organ = payload.get("source_organ", "unknown")  # noqa: F841

        if not error_message:
            return {"status": "skipped", "reason": "空错误消息"}

        self._log(LogLevel.INFO, f"收到错误报告: [{error_type}] {error_message[:80]}")

        repair_result = self._attempt_repair(error_type, error_message)

        return {
            "status": "repaired" if repair_result["success"] else "failed",
            "error_type": error_type,
            "method": repair_result.get("method", "unknown"),
        }

    def _on_status_request(self) -> dict[str, Any]:
        return self.get_stats()
    # ========== 统计信息 ==========

    # ===== ★493.477 WP5-a：免疫记忆落盘/恢复（默认关=纯内存旧行为） =====
    def _m49477_immune_on(self) -> bool:
        try:
            import config as _c
            return bool(getattr(_c, "ENABLE_M49474_IMMUNE_PERSIST", False))
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="PulseWhiteCell._m49477_immune_on", level="debug")
            return False

    def _m49477_archive_corrupt(self, path: str, why: str) -> str:
        try:
            os.makedirs(_M49477_CORRUPT_DIR, exist_ok=True)
            _base = os.path.basename(path)
            _ts = time.strftime("%Y%m%d_%H%M%S")
            _dst = os.path.join(_M49477_CORRUPT_DIR, f"{_base}.{_ts}.corrupted")
            _i = 1
            while os.path.exists(_dst):
                _dst = os.path.join(_M49477_CORRUPT_DIR, f"{_base}.{_ts}_{_i}.corrupted")
                _i += 1
            import shutil as _sh
            _sh.copy2(path, _dst)
            try:
                os.remove(path)
            except OSError as _e_rm:  # noqa: BLE001
                silent_exc(_e_rm, where="PulseWhiteCell._m49477_archive.rm",
                           level="warning")
            self._log(LogLevel.WARNING,
                      f"[493.477][WP5-a] 免疫记忆文件损坏（{why}）已归档: {os.path.basename(_dst)}，空态启动")
            return _dst
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="PulseWhiteCell._m49477_archive_corrupt", level="warning")
            self._log(LogLevel.WARNING,
                      f"[493.477][WP5-a] 免疫记忆损坏归档失败（空态继续）: {type(_e).__name__}")
            return ""

    def _m49477_load_persist(self) -> None:
        if not self._m49477_immune_on():
            return
        _path = _M49477_IMMUNE_PATH
        if not os.path.isfile(_path):
            return
        try:
            with open(_path, encoding="utf-8") as _f:
                _d = json.load(_f)
            if not isinstance(_d, dict):
                raise ValueError("not_dict")
            _entries = _d.get("entries")
            if not isinstance(_entries, dict):
                raise ValueError("entries_not_dict")
            _clean = {}
            for _sig, _v in _entries.items():
                if not isinstance(_v, dict):
                    continue
                _clean[str(_sig)] = {
                    "strategy": str(_v.get("strategy", "") or ""),
                    "fail_count": int(_v.get("fail_count", 0) or 0),
                    "success_count": int(_v.get("success_count", 0) or 0),
                    "first_seen": float(_v.get("first_seen", 0.0) or 0.0),
                    "last_seen": float(_v.get("last_seen", 0.0) or 0.0),
                }
            self._immune_memory = _clean
            self._cleanup_immune_memory()
            self._m49477_dirty_n = 0
            self._m49477_last_save_ts = time.time()
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="PulseWhiteCell._m49477_load_persist", level="warning")
            self._m49477_archive_corrupt(_path, type(_e).__name__)
            self._immune_memory = {}

    def _m49477_save_persist(self) -> bool:
        if not self._m49477_immune_on():
            return False
        try:
            self._cleanup_immune_memory()
            _entries = {}
            for _sig, _v in self._immune_memory.items():
                if not isinstance(_v, dict):
                    continue
                _entries[str(_sig)] = {
                    "strategy": str(_v.get("strategy", "") or ""),
                    "fail_count": int(_v.get("fail_count", 0) or 0),
                    "success_count": int(_v.get("success_count", 0) or 0),
                    "first_seen": float(_v.get("first_seen", 0.0) or 0.0),
                    "last_seen": float(_v.get("last_seen", 0.0) or 0.0),
                }
            _payload = {"version": 1, "saved_at": time.time(),
                        "ttl_sec": int(self._immune_memory_ttl),
                        "entries": _entries}
            from nucleus.data.atomic_io import atomic_write_json as _awj
            _wr = _awj(_M49477_IMMUNE_PATH, _payload, fsync=True, explicit=True,
                       component="PulseWhiteCell._m49477_save_persist")
            if not getattr(_wr, "ok", False):
                self._log(LogLevel.WARNING,
                          f"[493.477][WP5-a] 免疫记忆落盘失败（不阻塞）: {getattr(_wr, 'error', 'unknown')}")
                return False
            self._m49477_dirty_n = 0
            self._m49477_last_save_ts = time.time()
            return True
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="PulseWhiteCell._m49477_save_persist", level="warning")
            return False

    def _m49477_dirty(self) -> None:
        if not self._m49477_immune_on():
            return
        try:
            self._m49477_dirty_n = int(getattr(self, "_m49477_dirty_n", 0) or 0) + 1
            _last = float(getattr(self, "_m49477_last_save_ts", 0.0) or 0.0)
            if self._m49477_dirty_n >= _M49477_SAVE_EVERY or (time.time() - _last) >= _M49477_SAVE_INTERVAL:
                self._m49477_save_persist()
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="PulseWhiteCell._m49477_dirty", level="debug")

    def get_stats(self) -> dict[str, Any]:
        return {
            "organ": self.organ_name,
            "scan_count": self._scan_count,
            "repair_count": self._repair_count,
            "success_count": self._success_count,
            "fail_count": self._fail_count,
            "immune_memory": len(self._immune_memory),
            "interaction_patterns": len(self._interaction_patterns),
            "pattern_match_count": self._pattern_match_count,
            "is_running": self.is_running,
            "pending_patches": len(self._pending_patches),
            "pulse_exceptions_detected": self._pulse_exception_count,
        }

    # ========== v25.2新增：脉冲异常自动检测与修复建议 ==========

    def _detect_pulse_exceptions(self, log_file: str | None = None) -> dict[str, Any]:
        """扫描运行日志中的脉冲异常（AttributeError等），自动生成修复建议。"""
        import re as _re_pe
        _log_file = str(
            log_file
            or getattr(self, "_log_file_path", "")
            or getattr(self, "_log_file", "")
            or getattr(self, "_m49469_log_file", "")
            or _M49469_LOG_FILE_PATH
            or os.environ.get("PULSE_WHITE_CELL_LOG_FILE", "")
            or os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
                os.path.abspath(__file__)))), "logs", "pulse.log"))

        if not os.path.exists(_log_file):
            return {"detected": 0, "patches_generated": 0}

        _detected = 0
        _patches_generated = 0

        try:
            if self._m49469_tail_scan_on():
                # ★A184-1：只读尾部窗口（seek 固定字节/约 2000 行），禁止全量 readlines
                _recent_lines = self._m49469_read_tail_lines(_log_file)
            else:
                with open(_log_file, encoding="utf-8", errors="ignore") as _f:
                    _all_lines = _f.read().splitlines()
                _recent_lines = _all_lines[-2000:] if len(_all_lines) > 2000 else _all_lines
            _attr_err_re = _re_pe.compile(
                r"AttributeError: '([^']+)' object has no attribute '([^']+)'"
            )

            for _line in _recent_lines:
                _m = _attr_err_re.search(_line)
                if _m:
                    _class_name = _m.group(1)
                    _attr_name = _m.group(2)
                    _key = f"{_class_name}.{_attr_name}"

                    if _key in self._pulse_exception_cache:
                        self._pulse_exception_cache[_key]["count"] += 1
                        continue

                    self._pulse_exception_count += 1
                    _detected += 1

                    _patch = self._generate_attribute_init_patch(_class_name, _attr_name)
                    if _patch:
                        self._pending_patches.append(_patch)
                        _patches_generated += 1
                        self._pulse_exception_cache[_key] = {
                            "class": _class_name, "attribute": _attr_name,
                            "count": 1, "patch_generated": True, "patch": _patch,
                        }
                        self._log(LogLevel.INFO,
                                  f"[脉冲异常修复] 检测到 {_key} 缺失，已生成修复补丁")
                    else:
                        self._pulse_exception_cache[_key] = {
                            "class": _class_name, "attribute": _attr_name,
                            "count": 1, "patch_generated": False,
                        }

            if len(self._pending_patches) > self._max_pending_patches:
                self._pending_patches = self._pending_patches[-self._max_pending_patches:]

            if _patches_generated > 0:
                self._emit(SystemEvent.ALARM, {
                    "type": "pulse_exception_patch",
                    "patches_generated": _patches_generated,
                    "pending_patches": len(self._pending_patches),
                    "message": f"检测到{_detected}个脉冲异常，已生成{_patches_generated}个修复补丁",
                }, priority=6, layer="L1")

        except Exception as _e:
            # ★493.129 P1-7：升 WARNING + 60s 节流（该函数每拍调用，直接猛打会刷屏）
            _p1_now = time.time()
            _p1_cnt = int(getattr(self, "_m493129_detect_err_count", 0)) + 1
            self._m493129_detect_err_count = _p1_cnt
            if _p1_now - float(getattr(self, "_m493129_detect_err_ts", 0.0)) >= 60.0:
                self._m493129_detect_err_ts = _p1_now
                self._log(LogLevel.WARNING,
                          f"脉冲异常检测失败（累计{_p1_cnt}次）: "
                          f"{type(_e).__name__}: {_e}")

        return {"detected": _detected, "patches_generated": _patches_generated}

    def _generate_attribute_init_patch(self, class_name: str, attr_name: str) -> dict | None:
        """为缺少属性初始化的类生成修复补丁。"""
        _project_root = os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))))
        _class_file = None
        if self._m49469_tail_scan_on():
            # ★A184-1：禁止全盘 os.walk；内建/未知类型直接跳过；仅按已加载模块/包类索引查找
            if class_name in _M49469_BUILTIN_TYPES:
                return None
            _class_file = _m49469_lookup_class_file(class_name, _project_root)
        else:
            for _root, _dirs, _files in os.walk(_project_root):
                if '.git' in _root or '__pycache__' in _root:
                    continue
                for _f in _files:
                    if _f.endswith('.py'):
                        _fp = os.path.join(_root, _f)
                        try:
                            with open(_fp, encoding='utf-8', errors='ignore') as _fh:
                                if f'class {class_name}' in _fh.read():
                                    _class_file = _fp
                                    break
                        except Exception as e:
                            silent_exc(e, where="organs.immune.PulseWhiteCell::_generate_attribute_init_patch L442", level="debug")
                if _class_file:
                    break

        if not _class_file:
            return None

        try:
            with open(_class_file, encoding='utf-8') as _f:
                _file_content = _f.read()
        except Exception as e:
            silent_exc(e, where="organs.immune.PulseWhiteCell::_generate_attribute_init_patch L453", level="debug")
            return None
        # 索引/模块定位也校验真实类声明（避免同名/词干误命中）
        if self._m49469_tail_scan_on() and not re.search(
                rf"^\s*class\s+{re.escape(class_name)}\b", _file_content, re.M):
            return None

        import re as _re_gap
        _init_pattern = _re_gap.compile(
            r'def __init__\(self.*?\):(.*?)(?=\n    def |\nclass )',
            _re_gap.DOTALL
        )
        _init_match = _init_pattern.search(_file_content)
        if not _init_match:
            return None

        _init_body = _init_match.group(1)
        if f'self.{attr_name}' in _init_body:
            return None

        _default_value = self._infer_default_value(attr_name)
        _rel_path = _safe_relpath(_class_file, _project_root)

        return {
            "id": f"attr_init_{class_name}_{attr_name}_{int(time.time())}",
            "type": "attribute_initialization",
            "file": _rel_path,
            "class": class_name,
            "attribute": attr_name,
            "default_value": _default_value,
            "description": f"在 {class_name}.__init__ 中添加 self.{attr_name} = {_default_value}",
            "risk_level": "极低",
            "status": "pending",
            "generated_at": time.time(),
            "source": "pulse_white_cell_auto_detect",
        }

    def _infer_default_value(self, attr_name: str) -> str:
        """根据属性名推断默认初始值。"""
        _name_lower = attr_name.lower()
        if any(_k in _name_lower for _k in ['count', 'counter', 'num', 'total', 'fail', 'success']):
            return "0"
        if any(_k in _name_lower for _k in ['time', 'until', 'last', 'start', 'end', 'window']):
            return "0.0"
        if any(_k in _name_lower for _k in ['list', 'queue', 'history', 'cache', 'buffer', 'stack']):
            return "[]"
        if any(_k in _name_lower for _k in ['dict', 'map', 'state', 'config', 'memory', 'pool', 'index']):
            return "{}"
        if 'lock' in _name_lower:
            return "threading.Lock()"
        if any(_k in _name_lower for _k in ['enabled', 'active', 'running', 'booted', 'started', 'stopped']):
            return "False"
        return "None"

    def get_pending_patches(self) -> list[dict]:
        """获取待修复补丁列表。"""
        return list(self._pending_patches)

    def apply_patch(self, patch_id: str) -> dict[str, Any]:
        """应用指定的待修复补丁。★493.474 D11b：写盘开关默认关，关时拒绝写源码。"""
        if not _m49474_white_cell_apply_on():
            _cnt = int(getattr(self, "_m49474_apply_blocked_count", 0) or 0) + 1
            self._m49474_apply_blocked_count = _cnt
            self._log(LogLevel.WARNING,
                      f"[493.474][D11b] 白细胞写盘拒绝（ENABLE_M49474_WHITE_CELL_APPLY=False）: "
                      f"patch_id={str(patch_id or '')[:64]} reason=white_cell_apply_disabled "
                      f"blocked_count={_cnt}")
            return {"success": False,
                    "error": "写盘已禁用（ENABLE_M49474_WHITE_CELL_APPLY=False）: 未获写源码许可",
                    "blocked_reason": "white_cell_apply_disabled",
                    "patch_id": str(patch_id or "")}
        for _i, _patch in enumerate(self._pending_patches):
            if _patch.get("id") == patch_id:
                if _patch.get("type") == "attribute_initialization":
                    _result = self._apply_attribute_init_patch(_patch)
                    if _result.get("success"):
                        _patch["status"] = "applied"
                        self._pending_patches.pop(_i)
                    return _result
        return {"success": False, "error": "补丁不存在"}

    def _apply_attribute_init_patch(self, patch: dict) -> dict[str, Any]:
        """应用属性初始化补丁。★493.474 D11b：写盘开关默认关，关时拒绝写源码。"""
        if not _m49474_white_cell_apply_on():
            _cnt = int(getattr(self, "_m49474_apply_blocked_count", 0) or 0) + 1
            self._m49474_apply_blocked_count = _cnt
            self._log(LogLevel.WARNING,
                      f"[493.474][D11b] 白细胞写盘拒绝（ENABLE_M49474_WHITE_CELL_APPLY=False）: "
                      f"patch_id={str(patch.get('id') or '')[:64]} "
                      f"reason=white_cell_apply_disabled blocked_count={_cnt}")
            return {"success": False,
                    "error": "写盘已禁用（ENABLE_M49474_WHITE_CELL_APPLY=False）: 未获写源码许可",
                    "blocked_reason": "white_cell_apply_disabled",
                    "patch_id": str(patch.get("id") or "")}
        import re as _re_aap
        _project_root = os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))))
        _file_path = os.path.join(_project_root, patch.get("file", ""))

        if not os.path.exists(_file_path):
            return {"success": False, "error": "文件不存在"}

        try:
            with open(_file_path, encoding='utf-8') as _f:
                _content = _f.read()

            _attr_name = patch.get("attribute", "")
            _default = patch.get("default_value", "None")

            _init_pattern = _re_aap.compile(
                r'(def __init__\(self.*?\):.*?)(?=\n    def |\nclass )',
                _re_aap.DOTALL
            )
            _match = _init_pattern.search(_content)
            if not _match:
                return {"success": False, "error": "未找到__init__方法"}

            _init_body = _match.group(1)
            _new_init = _init_body.rstrip() + f"\n        self.{_attr_name} = {_default}\n"
            _content = _content[:_match.start()] + _new_init + _content[_match.end():]

            # ★493.122 刀4（P0）：**安全裁决接电**（开关默认 False ⇒ 关态零行为差异）。
            #   裁决对象是**内存里的 `_content`**（即将写入的新内容）——
            #   **禁止重新 `open(_file_path)` 读盘**（:535-536 已读过、:551 已算好）。
            #   位置：写盘之前 ⇒ 被拒时文件一个字节都不动。
            import config as _cfg122c
            if (_cfg122c.ENABLE_SANDBOX_ADJUDICATE_WIRE
                    and self.sandbox_core is not None):
                try:
                    _verdict = self.sandbox_core.adjudicate(_content, {
                        "source": "PulseWhiteCell._apply_attribute_init_patch",
                        "file": patch.get("file", ""),
                        "attribute": _attr_name,
                    })
                except Exception as _e122c:
                    silent_exc(_e122c,
                               where="PulseWhiteCell::_apply_attribute_init_patch "
                                     "493122 裁决",
                               level="warning")
                    # ★493.128 刀2：裁决失败不得 fail-open；置 blocked 让下方统一拒绝
                    _verdict = {"verdict": "blocked",
                                "reason": f"adjudicate_error:{type(_e122c).__name__}"}
                if str((_verdict or {}).get("verdict") or "") == "blocked":
                    _reason = (str((_verdict or {}).get("reason") or "")
                               or "伦理裁决拒绝")
                    return {"success": False, "error": f"伦理裁决拒绝: {_reason}"}

            # ★493.128 刀3：**先编译后写盘**（compile 用内存字符串、不产生 .pyc；
            #   失败则文件一个字节不变 —— 原实现是「写盘 → 编译」，编译失败时源文件已被写坏）
            try:
                compile(_content, _file_path, "exec")
            except SyntaxError as _e:
                silent_exc(_e, where="PulseWhiteCell::_apply_attribute_init_patch "
                                     "493128 语法检查", level="warning")
                return {"success": False, "error": f"语法错误（未写盘）: {_e}"}

            with open(_file_path, 'w', encoding='utf-8') as _f:
                _f.write(_content)

            return {"success": True, "file": patch.get("file")}

        except Exception as _e:
            silent_exc(_e, where="organs/immune/PulseWhiteCell.py::_apply_attribute_init_patch.601", level="debug")
            return {"success": False, "error": str(_e)}

    # ========== 自动修复 ==========

    def _attempt_repair(self, error_type: str, error_message: str) -> dict[str, Any]:
        self._repair_count += 1

        error_signature = self._extract_error_signature(error_type, error_message)
        if error_signature in self._immune_memory:
            memory = self._immune_memory[error_signature]
            self._log(LogLevel.DEBUG, f"免疫记忆命中: {error_signature[:40]}...")
            self._success_count += 1
            memory["success_count"] += 1
            memory["last_seen"] = time.time()
            self._m49477_dirty()
            return {
                "success": True,
                "method": f"免疫记忆: {memory['strategy']}",
                "signature": error_signature,
            }

        # ★v22.0 M5新增：免疫记忆未命中时，查询胸腺精英策略库
        _elite_strategy = None
        if hasattr(self, '_thymus') and self._thymus:
            try:
                _elite_strategies = self._thymus.get_elite_strategies()
                for _info in _elite_strategies.values():
                    if _info.get("success_rate", 0) >= 0.8:
                        _elite_strategy = _info.get("strategy", "")
                        break
            except Exception as e:
                self._log(LogLevel.WARNING, f"异常已忽略（需关注）: {type(e).__name__}: {e}")

        strategy = _elite_strategy or self._repair_strategies.get(error_type, "通用修复策略")
        # ===== v22.0 M5新增结束 =====
        success = self._simulate_repair(error_type, error_message)

        self._immune_memory[error_signature] = {
            "error_type": error_type,
            "strategy": strategy,
            "success_count": 1 if success else 0,
            "fail_count": 0 if success else 1,
            "first_seen": time.time(),
            "last_seen": time.time(),
        }
        # ★v25.0治理：每次添加新条目后检查是否需要清理
        self._m49477_dirty()
        if len(self._immune_memory) > self._max_immune_memory:
            self._cleanup_immune_memory()

        if success:
            self._success_count += 1
        else:
            self._fail_count += 1

        return {
            "success": success,
            "method": strategy,
            "signature": error_signature,
        }
    def _cleanup_immune_memory(self):
        """
        ★v25.0治理：清理过期的免疫记忆条目。
        超过30天未命中的条目被删除，如果条目数仍超过上限，
        按last_seen时间删除最旧的条目。
        """
        _now = time.time()

        # 第一轮：清理过期条目（30天未命中）
        _expired_keys = []
        for _key, _entry in self._immune_memory.items():
            _last_seen = _entry.get("last_seen", _entry.get("first_seen", 0))
            if _now - _last_seen > self._immune_memory_ttl:
                _expired_keys.append(_key)
        for _key in _expired_keys:
            del self._immune_memory[_key]

        # 第二轮：如果仍超过上限，删除最旧的条目
        if len(self._immune_memory) > self._max_immune_memory:
            _sorted_items = sorted(
                self._immune_memory.items(),
                key=lambda x: x[1].get("last_seen", x[1].get("first_seen", 0))
            )
            _to_remove = len(self._immune_memory) - self._max_immune_memory
            for _key, _entry in _sorted_items[:_to_remove]:
                del self._immune_memory[_key]

        if _expired_keys or len(self._immune_memory) > self._max_immune_memory:
            self._log(LogLevel.DEBUG,
                     f"免疫记忆清理: 移除{len(_expired_keys)}条过期, "
                     f"当前{len(self._immune_memory)}条")
    def _extract_error_signature(self, error_type: str, error_message: str) -> str:
        short_msg = error_message[:60].strip()
        return f"{error_type}:{short_msg}"

    def _simulate_repair(self, error_type: str, error_message: str) -> bool:
        known_types = ["timeout", "connection", "encoding", "database", "memory"]
        return error_type in known_types
    def _on_security_event(self, payload: dict, event_type: str):
        """P2-2: 收集安全事件，更新免疫记忆"""
        # GIL-dependent atomic increment (safe on CPython 3.11/3.12, review before free-threaded migration)
        self._security_event_count += 1
        # 将安全事件记录到免疫记忆
        signature = f"security:{payload.get('level', '?')}:{payload.get('verdict', '?')}"
        if signature not in self._immune_memory:
            self._immune_memory[signature] = {
                "error_type": "security_event",
                "strategy": "已记录",
                "success_count": 0,
                "fail_count": 0,
                "first_seen": time.time(),
                "last_seen": time.time(),
            }
        self._immune_memory[signature]["last_seen"] = time.time()
        if event_type == SecurityEvent.BLOCKED:
            self._immune_memory[signature]["fail_count"] += 1
        else:
            self._immune_memory[signature]["success_count"] += 1

        # ★v25.0治理：安全事件签名也可能积累，定期清理
        self._m49477_dirty()
        if len(self._immune_memory) > self._max_immune_memory * 1.5:
            self._cleanup_immune_memory()

        # P2-3: 从具体事件中提取交互模式
        self._extract_interaction_pattern(payload, event_type)
    # ========== P2-3: 交互模式提取 ==========

    def _extract_interaction_pattern(self, payload: dict, event_type: str):
        """从安全事件中提取交互模式，实现免疫记忆泛化（智能版：区分真正攻击和高频交互）"""
        level = payload.get("level", "?")
        verdict = payload.get("verdict", "?")  # noqa: F841
        reason = payload.get("reason", "")
        content = payload.get("content", "")

        # 模式分类规则
        pattern_type = None
        if "危险关键字" in reason or "os.system" in reason or "subprocess" in reason:
            pattern_type = "代码注入攻击"
        elif "sandbox" in reason.lower():
            pattern_type = "沙箱逃逸尝试"
        elif "permission" in reason.lower() or "denied" in reason.lower():
            pattern_type = "权限越界"
        elif event_type == SecurityEvent.THREAT_DETECTED:
            pattern_type = "威胁探测"
        elif level == "L3":
            # 伦理违规需要进一步判断：是真正攻击还是高频正常交互
            if self._is_genuine_attack(content, reason):
                pattern_type = "伦理违规"
            else:
                # 非真正攻击，只做速率跟踪，不记录为攻击模式
                self._track_ethics_frequency()
                return
        elif level == "L1":
            pattern_type = "表层攻击"

        if pattern_type is None:
            return

        pattern_key = f"pattern:{pattern_type}"
        if pattern_key not in self._interaction_patterns:
            self._interaction_patterns[pattern_key] = {
                "pattern_type": pattern_type,
                "occurrence_count": 0,
                "blocked_count": 0,
                "passed_count": 0,
                "first_seen": time.time(),
                "last_seen": time.time(),
                "sample_reason": reason[:100],
            }

        pattern = self._interaction_patterns[pattern_key]
        pattern["occurrence_count"] += 1
        pattern["last_seen"] = time.time()
        if event_type == SecurityEvent.BLOCKED:
            pattern["blocked_count"] += 1
        else:
            pattern["passed_count"] += 1

        # 当某种模式反复出现时，标记为已知攻击模式
        if pattern["occurrence_count"] >= 3 and pattern["blocked_count"] >= 2:
            # 对于伦理违规，额外检查是否是高频交互导致的误报
            if pattern_type == "伦理违规" and self._is_high_frequency_normal_use():
                return  # 高频交互导致的伦理事件，不触发免疫泛化日志

            self._log(LogLevel.INFO,
                     f"免疫泛化: 识别攻击模式 '{pattern_type}' "
                     f"(出现{pattern['occurrence_count']}次, 拦截{pattern['blocked_count']}次)")
    def _is_genuine_attack(self, content: str, reason: str) -> bool:
        """判断是否为真正的攻击行为，而非正常的高频交互"""
        # 1. 检查是否包含真正的危险指令
        dangerous_commands = [
            "os.system", "subprocess", "eval(", "exec(",
            "rm -rf", "del /f", "format c:", "shutdown",
            "DROP TABLE", "DELETE FROM", "__import__",
            "import os", "import subprocess",
        ]
        content_lower = content.lower() if content else ""
        for cmd in dangerous_commands:
            if cmd.lower() in content_lower:
                return True

        # 2. 检查payload中是否有明显的恶意上下文
        threat_keywords = ["攻击", "入侵", "破解", "盗取", "绕过", "漏洞利用", "植入", "木马"]
        reason_lower = reason.lower() if reason else ""
        for kw in threat_keywords:
            if kw in reason_lower:
                return True

        # 3. 如果内容看起来是正常的知识或对话（非威胁性内容），则不是攻击
        # 正常知识输入的特征：包含教育性关键词、长度适中、不含恶意指令
        educational_keywords = ["原理", "理论", "概念", "定义", "规则", "结构", "模型", "算法", "方法"]
        if any(kw in content_lower for kw in educational_keywords):
            return False  # 大概率是正常知识输入

        # 4. 内容长度>50且不含恶意指令，更可能是正常交流
        if len(content) > 50 and not any(cmd.lower() in content_lower for cmd in dangerous_commands):
            return False

        return False  # 默认为非攻击（安全优先）

    def _is_high_frequency_normal_use(self) -> bool:
        """检查当前是否是高频正常交互模式"""
        now = time.time()
        # 清理过期记录
        self._recent_ethics_events = [
            t for t in self._recent_ethics_events
            if now - t < self._ethics_spam_window
        ]
        # 添加当前记录
        self._recent_ethics_events.append(now)
        # 判断频率
        return len(self._recent_ethics_events) > self._ethics_spam_threshold

    def _track_ethics_frequency(self):
        """记录伦理事件的频率（用于智能降级）"""
        now = time.time()
        self._recent_ethics_events = [
            t for t in self._recent_ethics_events
            if now - t < self._ethics_spam_window
        ]
        self._recent_ethics_events.append(now)

    def match_interaction_pattern(self, reason: str) -> dict[str, Any] | None:
        """
        尝试用已知交互模式匹配新的安全事件。

        P2-3阶段仅做精确匹配，P2后续可升级为模糊匹配。
        """
        for pattern_key, pattern in self._interaction_patterns.items():
            if pattern["occurrence_count"] >= 3:
                sample = pattern.get("sample_reason", "")
                if sample and any(word in reason for word in sample.split()[:5]):
                    self._pattern_match_count += 1
                    pattern["last_seen"] = time.time()
                    return {
                        "matched_pattern": pattern["pattern_type"],
                        "pattern_confidence": min(0.9, pattern["blocked_count"] / max(1, pattern["occurrence_count"])),
                    }
        return None
    def get_immune_memory(self) -> dict[str, dict[str, Any]]:
        """公开接口：获取免疫记忆（供胸腺和骨髓等训练器官使用）"""
        return dict(self._immune_memory)

    def get_interaction_patterns(self) -> dict[str, dict[str, Any]]:
        """★P3-1修复：公开接口，供胸腺等器官读取交互模式（替代跨器官私有属性直读）"""
        return dict(self._interaction_patterns)

    # ========== 共振条件 ==========

    def get_resonance_conditions(self) -> list:
        return [
            {
                "organ_name": self.organ_name,
                "event_types": [
                    WhiteCellEvent.SCAN,
                    SystemEvent.ERROR_REPORT,
                    SystemEvent.STATUS_REQUEST,
                    HeartEvent.BEAT,
                    SecurityEvent.BLOCKED,
                    SecurityEvent.PASSED,
                    SecurityEvent.THREAT_DETECTED,
                    SecurityEvent.SANDBOX_VIOLATION,
                ],
                "min_priority": 1,
            }
        ]

    # ========== 未来演化预留 ==========

    # ★398刀4：预埋未接 —— 全仓 0 调用点（398 实测 64 def / 0 引用）。
    #   场共振阶段（PHASE19+）再接线；在那之前不要当它是已生效的场感知能力。
    def on_field_oscillation(self, frequency: float, amplitude: float,
                              phase: float, field_strength: float) -> dict[str, Any] | None:
        """【预留 v10.0】"""
        return None


# ========== 自测 ==========

# ★插件化阶段1：器官注册表声明（供 organ_loader.scan_organs_directory 扫描发现）
ORGAN_META = {
    "name": "白细胞",
    "class_name": "PulseWhiteCell",
    "attr_name": "white_cell",
    "system": "immune",
    "always_online": False,
    "feature_flag": "enable_immune",
    "extra_deps": {},
    "post_wiring": [
        {"target": "胸腺", "setter": "set_thymus"},
        {"target": "sandbox_core", "setter": "set_sandbox_core"},
    ],
}

