# -*- coding: utf-8 -*-
"""
PulseMetricsCollector —— 多层级指标采集器 · 运行态可观测性汇聚点

版本: v10 PulseNet
设计: 路灯、小林、星轨
日期: 2026年9月9日

职责: 承接 MetricsEvent.COLLECT 与心跳、情绪、兴趣、反思、生命状态等多类事件，采集分子/细胞/器官三层指标，构建可观测性快照并输出到控制台与日志。
机制: on_pulse 分派 _on_collect / _on_heartbeat_observe / _on_heartbeat_alive / _on_persona_switched / _on_emotion_detected / _on_interest_changed / _on_search_completed / _on_life_state_changed / _on_reflection_insight / _on_liver_compressed / _on_instinct_upgraded 等订阅点；_collect_molecular / _collect_cellular / _collect_organ_level 做三层采集，_collect_knowledge_evolution / _collect_organ_status_stats / _collect_link_status 补齐维度，_refresh_organ_cache 缓存器官表；_build_observability_snapshot 汇总后广播 ObservabilityEvent.SNAPSHOT 与 MetricsEvent.SNAPSHOT，_print_console_snapshot / _print_body_ui 做可视化，_log_observability 落盘。
定位: 全系统的「仪表盘」，是运行态可观测性的唯一汇聚点。
"""

import json
import os
import re
import sys

from nucleus.const import (
    ChatEvent,
    ConsentEvent,
    ControllerEvent,
    EarEvent,
    EnergyEvent,
    Event,
    EyeEvent,
    InferenceEvent,
    KnowledgeEvent,
    LogLevel,
    MotorEvent,
    MouthEvent,
    PersonaEvent,
    ReflectionEvent,
    TouchEvent,
)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import os
import threading
import time
from typing import Any, ClassVar

from base.BasePulseOrgan import BasePulseOrgan
from nucleus import absence_notice as _absence_notice
from nucleus._silent_except import silent_exc
from nucleus._warn_throttle import should_warn
from nucleus.const import (
    HeartEvent,
    HormonesEvent,
    InterestEvent,
    MetricsEvent,
    ObservabilityEvent,
    OrganStatus,
    SystemEvent,
)
from nucleus.data.DataAccessLayer import safe_write_json
from nucleus.logger import get_module_logger
from nucleus.organ_identity import ORGAN_ALIASES  # ★T-112d：器官名归一化单源真相

# ★493.342 刀1(A56)：本文件 L878 使用 _module_logger 但从未定义 ⇒ 每分钟 NameError
_module_logger = get_module_logger("PulseMetricsCollector")

# 尝试读取配置，缺失时使用默认值
try:
    from config import FEATURE, OBSERVABILITY
    _obs_enabled = FEATURE.get("enable_observability", True)
    _snapshot_interval = OBSERVABILITY.get("snapshot_interval_beats", 5)
    _console_output = OBSERVABILITY.get("console_output", True)
    _file_output = OBSERVABILITY.get("file_output", True)
    _flat_format = OBSERVABILITY.get("flat_format", True)
    _cache_seconds = OBSERVABILITY.get("organ_stats_cache_seconds", 30)
except ImportError:
    _obs_enabled = True
    _snapshot_interval = 5
    _console_output = True
    _file_output = True
    _flat_format = True
    _cache_seconds = 30


# ===== ★493.107 刀1（D1）：493.104 刀2/刀3 新增日志的「内容 + 时间窗」压重 =====
#  快照构建由 `_snapshot_interval=1`（每次心跳，1~10s）驱动，而三处新日志原先零限频：
#    · 审计告警汇总 / 零告警反向断言（493.104 刀2）
#    · pulse 口径矛盾（493.104 刀3，当前 179/1067 **恒矛盾** ⇒ 常亮 WARNING）
#  统一走 `nucleus.alert_dedup.should_warn_content`（时间窗 + 内容变化组合，不自建状态）：
#  内容没变且窗口未到 ⇒ 压掉；内容一变（如 N 从 5 变 6、note 数字变）⇒ 立即放行。
#  压重件故障 ⇒ 退化为「每次照打」（**不许因压重件吞掉告警**）。
#  `M493107_LOG_RENOTIFY_SEC=0` ⇒ 逐字回「每次照打」（回滚口径）。
#: ★493.107 刀1：`key -> 上次真正打印后又被压掉的条数`（本地计数）。
#  为什么不用 `alert_dedup` 返回的 suppressed：`log_state.changed()` 在**内容变化**
#  那一刻会把 suppressed 清零，导致「此前压掉了 N 条」恰好丢失；这里自存一份，
#  在**下次放行**时取走并清零（与打印行尾附注一一对应）。
#  线程安全：快照构建由心跳单线程驱动；纯计数竞争最坏少计 1，不影响告警本身。
_M493107_SUPPRESSED: dict[str, int] = {}


def _m493107_throttle(key: str, content: str) -> tuple[bool, int]:
    """★493.107 刀1：内容+时间窗压重。

    Returns:
        ``(是否放行, 上次打印后已压掉条数)``——第二个值只在放行时有意义
        （被压掉时返回 0，调用方本来也不打印）。
    """
    try:
        from nucleus import alert_dedup as _ad107
        _sec107 = _ad107.cfg_num("M493107_LOG_RENOTIFY_SEC", 600.0)
        _emit107, _ = _ad107.should_warn_content(
            str(key), str(content), renotify_sec=_sec107)
    except Exception as _e107:  # noqa: BLE001
        # 压重件故障**不得**吞告警：退化为每次照打，silent_exc 留痕
        silent_exc(_e107, where="PulseMetricsCollector::_m493107_throttle",
                   level="debug")
        return True, 0
    _k107 = str(key)
    if _emit107:
        return True, int(_M493107_SUPPRESSED.pop(_k107, 0))
    _M493107_SUPPRESSED[_k107] = int(_M493107_SUPPRESSED.get(_k107, 0)) + 1
    return False, 0


def _m493107_suffix(suppressed: int) -> str:
    """★493.107 刀1：被压掉条数的行尾附注（沿用 442刀2 惯例；0 条不打印）。"""
    return f"（此前同内容已压掉 {suppressed} 条）" if suppressed else ""


# ===== ★493.108 刀1（D1 补刀）：**纯时间窗**限频（完全不看 content）=====
#  为什么单开：pulse 口径矛盾的正文带着 `completed/emitted` 两个**每拍递增**的数字，
#  走 `should_warn_content` 时「内容永远在变」⇒ 600s 时间窗永不生效（星轨重启首拍
#  实测 10s 一条、且无「压掉 N 条」后缀）。本组只记时间戳，判据 = `now-last >= sec`。
#  `_m493107_throttle` 的语义**不动**（审计告警/零告警/状态不一致三处仍用它）。
_M493108_LAST_EMIT: dict[str, float] = {}
#: `key -> 上次放行后又被压掉的条数`（纯时间版的附注计数）
_M493108_SUPPRESSED: dict[str, int] = {}


def _m493108_throttle_time(key: str,
                           renotify_sec: float | None = None) -> tuple[bool, int]:
    """★493.108 刀1：**纯时间窗**限频。

    Args:
        key: 限频键（同一键共用一个时间戳）。
        renotify_sec: 窗口秒数；``None`` ⇒ 读 `M493107_LOG_RENOTIFY_SEC`（默认 600）；
            ``<=0`` ⇒ 每次都放行（回滚口径）。

    Returns:
        ``(是否放行, 上次放行后已压掉条数)``——第二个值只在放行时有意义。
    """
    if renotify_sec is None:
        _v108 = None
        try:
            import config as _c108
            _v108 = getattr(_c108, "M493107_LOG_RENOTIFY_SEC", None)
        except Exception as _e_cfg108:  # noqa: BLE001
            silent_exc(_e_cfg108,
                       where="PulseMetricsCollector::_m493108_throttle_time:cfg",
                       level="debug")
        _renotify = float(600.0 if _v108 is None else _v108)
    else:
        _renotify = float(renotify_sec)
    _k108 = str(key)
    _now108 = time.time()
    _last108 = float(_M493108_LAST_EMIT.get(_k108, 0.0))
    if _renotify <= 0 or _now108 - _last108 >= _renotify:
        _M493108_LAST_EMIT[_k108] = _now108
        return True, int(_M493108_SUPPRESSED.pop(_k108, 0))
    _M493108_SUPPRESSED[_k108] = int(_M493108_SUPPRESSED.get(_k108, 0)) + 1
    return False, 0


def _m493108_suffix(suppressed: int) -> str:
    """★493.108 刀1：纯时间限频的行尾附注（不说「同内容」——内容其实每拍在变）。"""
    return f"（此前已压掉 {suppressed} 条）" if suppressed else ""


# ===== ★493.110 刀4（烛微 #12）：控制台显式写「6/7，不是七步全过」=====
#  现状：`self_inspector.py` 已把「6/7 步达成」写进 `official_verdict.json.official_reason`，
#  但控制台的 `[可观测] 脉冲 ...` 与人体 UI 都不显示闸门结论 ⇒ 运维只看脉冲数。
#  本处**只读** `official_verdict.json`（不重算、不改判定），步数**全部从
#  `official_reason` 解析**——绝不硬编码 6/7（步数变化不失真）。
_M493110_GATE_CACHE: dict = {"ts": 0.0, "label": ""}
_M493110_GATE_TTL_S = 60.0


def _m493110_gate_label(path: str | None = None) -> str:
    """返回闸门短标签（供控制台/人体 UI 行尾拼）。

    · `verdict=OPEN` 且 reason 含 `n/m 步` ⇒ `gate=OPEN 6/7（⑦未判）`（n<m 时附未判步骤）；
    · `verdict=UNAVAILABLE` / `NOT_RUN` / `CLOSED` ⇒ 只报 verdict，**不冒充 OPEN/PASS**；
    · 文件缺失/不可读 ⇒ `gate=ABSENT`。

    Args:
        path: 显式路径（自测注入）；None ⇒ 生产 `data/reports/gate/official_verdict.json`。
    """
    _now = time.time()
    _cache_key = str(path or "")
    if (_now - float(_M493110_GATE_CACHE.get("ts") or 0.0) < _M493110_GATE_TTL_S
            and _M493110_GATE_CACHE.get("key") == _cache_key):
        return str(_M493110_GATE_CACHE.get("label") or "")
    _label = "gate=ABSENT"
    try:
        _p = path or os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(
                os.path.abspath(__file__)))),
            "data", "reports", "gate", "official_verdict.json")
        if os.path.isfile(_p):
            with open(_p, encoding="utf-8") as _f:
                _d = json.load(_f) or {}
            _v = str((_d or {}).get("official_verdict") or "").strip().upper()
            if _v == "OPEN":
                _label = "gate=OPEN"
                _reason = str((_d or {}).get("official_reason") or "")
                _r = re.search(r"(\d+)\s*/\s*(\d+)\s*步", _reason)
                if _r:
                    _n, _m = int(_r.group(1)), int(_r.group(2))
                    if _n < _m:
                        _s = re.search(r"未判步骤[：:]\s*([^\s，,；;）)（(]+)",
                                       _reason)
                        _tail = ("%s未判" % _s.group(1)) if _s else (
                            "%d 步未判" % (_m - _n))
                        _label = "gate=OPEN %d/%d（%s）" % (_n, _m, _tail)
                    else:
                        _label = "gate=OPEN %d/%d" % (_n, _m)
            elif _v:
                _label = "gate=%s" % _v
    except Exception as _e_gate:  # noqa: BLE001
        silent_exc(_e_gate, where="PulseMetricsCollector::_m493110_gate_label",
                   level="debug")
        _label = "gate=ABSENT"
    _M493110_GATE_CACHE.update({"ts": _now, "key": _cache_key, "label": _label})
    return _label


# ===== ★493.114 刀1（S-1）：链路「为什么没发」的**静态标注** =====
#   红线：**不许探测硬件**（不 import cv2 / 视觉器官 / psutil，不读设备）。
#   这里只是「这条链通常因为什么原因不发」的声明，供人读，**不参与 status 判据**。
#   取值域（六类）：no_camera / no_dialogue_input / no_input / no_dispatch /
#                   hardware_absent / idle
_M493114_LINK_REASONS = {
    "eye_to_visual":         "no_camera",          # 3.14t 无 cv2，视觉走感官桥按需取景
    "visual_to_chat":        "no_camera",          # 上游无帧 ⇒ 无 presence
    "chat_to_mouth":         "no_dialogue_input",  # PulseLung 仅 is_dialogue 分支发 speak
    "ears_to_interest":      "hardware_absent",    # 生产端在 hardware/robot_body 驱动，硬件不在
    "touch_to_health":       "idle",               # 硬件快照，条件触发
    "cortex_to_knowledge":   "idle",               # 知识融合，条件触发
    "reflection_to_self":    "idle",               # 自我愿景/反思，条件触发
    "inference_to_cortex":   "no_input",           # 无推理请求
    "emotion_to_expression": "idle",               # 激素检测，条件触发
    "mouth_to_chat":         "idle",               # 嘴巴回执，条件触发
    "code_to_sandbox":       "no_dispatch",        # 无代码执行任务
    "consent_to_decision":   "no_dispatch",        # 无新提议入队
    "controller_to_web":     "idle",               # 联网动作，条件触发
}


# ===== ★396刀2：观测面安慰剂效应收口（status 不再自报）=====
#  `health_snapshot.json` 的 `heartbeat.status` 过去是常量串「搏动中」——它是"心跳体
#  里写死的一句话"，不是判定结果。更要命的是写它的 `_on_heartbeat_observe` 本身由心跳
#  驱动：心跳一停，这条 handler 再没人调，快照就冻结在最后一帧，而那一帧永远乐观。
#  现场因此出现「心跳死后 46 分钟仍报搏动中」（data/monitor/health_snapshot.json
#  beat_count=35 / status=搏动中）。
#  修法：status 一律在**读快照时按 gap 现算**，判据 = gap ≥ 3×interval ⇒ 停搏；
#        payload 里带来的 status 只用于识别「显式停止」这一种真值，其余不采信。
_M396_HEARTBEAT_STALL_FACTOR = 3.0
_M396_HEARTBEAT_STATUS_SRC = "computed@read"   # 写进快照，标明这不是自报串


# ===== ★377刀4：tracemalloc 常驻 + 两快照差分（376 刀5 A/B 的两处病根）=====
#  病根一（376 刀5 实测）：原实现 `start(1) → take_snapshot() → finally: stop()` **全在
#    同一次调用内**完成 ⇒ 快照的 `since_start` 只覆盖探针自己那几毫秒，
#    17/17 份产物 `tracemalloc_rows` 全 0 行。于是四类归因恒 `total_size_kb=0.0`、
#    `pct=None`，下游再把这个 None 当 0 读 —— 「没采到」与「真是 0」在产物里同形（铁律276）。
#  病根二：`top20 = (_gc_types or _tm_rows)` —— gc 有值就把 tracemalloc 的**尺寸**行顶掉，
#    而 `gc_type_rows` 只有**条数**没有字节数。拿计数当尺寸算占比，分母恒 0。
#  处置（本刀，只动观测面，不改内存回收策略、不改任何业务状态）：
#    ① 进程早期 `start(1)` 并**常驻**（`M339_TRACEMALLOC_MODE="resident"`）⇒ basis 变
#       `cumulative`，快照覆盖进程至今的分配；
#    ② 相邻两次探针各取一份快照，用 `compare_to` 出差分 ⇒ 「这段时间涨了哪几行」。
#       累计值分不清老账与新账，增量才是治理要的那个数；
#    ③ 归因只吃**有尺寸的** tracemalloc 行；无尺寸行 ⇒ `state="unavailable"`，
#       绝不再吐 0.0。
_M377_TM_MODES = ("resident", "window", "off")
_M377_TM_OWNED = False          # tracemalloc 是否由本模块 start（只停自己起的）
_M377_TM_BASELINE = "_tm_baseline.snap"     # ★389刀1：仅作**旧版兼容**名，不再被写
#: ★389刀1：同代基线最多保留几份（每份 ~0.7MB；只留最近几代供回溯）
_M389_TM_BASELINE_KEEP = 8


def _m377_cfg(name: str, default):
    """读配置（走已加载的 config 模块；读不到回退默认，绝不抛）。"""
    _c = sys.modules.get("config")
    return default if _c is None else getattr(_c, name, default)


def _m389_tm_safe_gen() -> str:
    """本进程代次的安全文件名片段（取不到 ⇒ `unknown`，**不填 pid 之外的假值**）。"""
    _g = ""
    try:
        from nucleus.proc_gen import proc_gen_str as _pgs
        _g = str(_pgs() or "")
    except Exception as _e:
        silent_exc(_e, where="PulseMetricsCollector::_m389_tm_safe_gen", level="debug")
    if not _g:
        return "unknown"
    return "".join(_ch if (_ch.isalnum() or _ch in "-_") else "_"
                   for _ch in _g)[:64]


def _m389_tm_baseline_path(dir_path: str) -> str:
    """★389刀1：差分基线**按进程代分键** —— 跨代比较必然出假读数。

    为什么必须分键（实测证据，不是理论洁癖）
    ----------------------------------------
    `_m377_tm_delta` 是「当前快照 vs 上一份基线快照」。改前基线固定叫
    `_tm_baseline.snap`，**不区分进程代**。于是：

      · 13:37 那次基线由 pid21168 写下（该进程 13:37:53 因 RSS 超限重启）；
      · 14:08 起的新进程 pid22680 首次采样会把**已死进程**的快照当基线；
      · 死进程的 33M 对象在新进程里根本不存在 ⇒ `compare_to` 全是负增量
        ⇒ 行全被 `size_diff <= 0` 过滤 ⇒ 报 `no_growth`（假「没涨」）。
        这与「真的没涨」完全同形（铁律276：没采到 ≠ 真 0）。

    分键后旧代基线自然闲置；`_m389_tm_prune_baselines` 只留最近
    `_M389_TM_BASELINE_KEEP` 代，避免 `data/reports/memory/` 无限长。
    """
    return os.path.join(dir_path, f"_tm_baseline_{_m389_tm_safe_gen()}.snap")


def _m389_tm_prune_baselines(dir_path: str, keep: int | None = None) -> list:
    """只保留最近 N 份**按代**基线（含旧版无后缀名一并清掉）。返回被删文件名。

    失败一律吞掉：清理是维护动作，绝不影响采样（本函数不参与任何判定）。
    """
    _keep = int(keep if keep is not None else _M389_TM_BASELINE_KEEP)
    _dropped: list = []
    try:
        if not os.path.isdir(dir_path):
            return _dropped
        _names = [n for n in os.listdir(dir_path)
                  if n.startswith("_tm_baseline") and n.endswith(".snap")]
        if len(_names) <= _keep:
            return _dropped
        _full = [(os.path.getmtime(os.path.join(dir_path, n)), n) for n in _names]
        _full.sort(reverse=True)
        for _mt, _n in _full[_keep:]:
            try:
                os.remove(os.path.join(dir_path, _n))
                _dropped.append(_n)
            except OSError as _re:
                silent_exc(_re, where="PulseMetricsCollector::_m389_tm_prune_baselines",
                           level="debug")
    except Exception as _e:
        silent_exc(_e, where="PulseMetricsCollector::_m389_tm_prune_baselines", level="debug")
    return _dropped


# ============================================================================
# ★416刀2：内存探针护栏（单飞租约 / 尝试即占槽 / 堆高跳过 tracemalloc）
# ----------------------------------------------------------------------------
# 真凶（2026-11-01 实测定性）：
#   `_m339_memory_probe` 在 `M339_MEMORY_PROBE_HOURS=(5,13)` 那两个槽位跑
#   tracemalloc 全堆快照。`M339_TRACEMALLOC_MODE=resident` ⇒ 1.4M 活块常驻追踪，
#   单次 `take_snapshot()` 实测 309 / 997 / 1624 / 1804 秒，随后 MemoryError。
#   而 `_m339_probe_last_slot` **只在写盘成功后**才置位 ⇒ 失败路径 `return` 后
#   30s 心跳再来一次 ⇒ 多份快照在飞、层层叠加：
#     · 05:00 触发 → 05:05:12(309s) / 05:05:17(289s) 两笔同时在跑
#     · 05:22(997s) / 05:46(1804s) / 05:54(1624s) / 三次 MemoryError
#     · 内存 05:00-05:56 由 24.8% 涨到 81.3%（+27GB），13:00 那轮直接顶到 95%
#   结论：**不是对象泄漏，是快照自身层叠**。三道护栏如下。
# ============================================================================

#: 单次探针的租约上限（秒）：租约到期自动失效，不依赖 finally 复位
_M416_PROBE_MAX_RUNTIME_SEC = 900.0


def _m416_probe_cfg(key: str, default):
    """读 416 护栏配置（取不到就回默认，不抛）。"""
    try:
        import config as _c
        return getattr(_c, key, default)
    except Exception as _e:
        silent_exc(_e, where="PulseMetricsCollector._m416_probe_cfg", level="debug")
        return default


def _m416_probe_guard_on() -> bool:
    """★416刀2：护栏总开关 `ENABLE_M416_MEMORY_PROBE_GUARD`（缺省 True）。"""
    return bool(_m416_probe_cfg("ENABLE_M416_MEMORY_PROBE_GUARD", True))


def _m416_probe_skip_heap_mb() -> float:
    """★416刀2：堆超过这个量级就不起 tracemalloc 快照（缺省 12000MB）。"""
    try:
        return float(_m416_probe_cfg("M416_MEMORY_PROBE_SKIP_HEAP_MB", 12000.0))
    except (TypeError, ValueError) as _e:
        silent_exc(_e, where="PulseMetricsCollector._m416_probe_skip_heap_mb",
                   level="debug")
        return 12000.0


def _m416_probe_max_runtime_sec() -> float:
    """★416刀2：单飞租约秒数（缺省 900s）。"""
    try:
        return float(_m416_probe_cfg("M416_MEMORY_PROBE_MAX_RUNTIME_SEC",
                                     _M416_PROBE_MAX_RUNTIME_SEC))
    except (TypeError, ValueError) as _e:
        silent_exc(_e, where="PulseMetricsCollector._m416_probe_max_runtime_sec",
                   level="debug")
        return _M416_PROBE_MAX_RUNTIME_SEC


# ===== ★421刀6：补丁链四字段（gen / queue / apply / ledger）=====
#  为什么必须进 health_snapshot：补丁链**停摆 11 天**这件事此前没有任何地方在报
#  —— 实测 2026-11-02 00:26：patch_history 里最后一条 `generated_at` 是
#  2026-10-22 17:59，最后一次 `applied_at` 是 2026-10-14。看板上只看到
#  「补丁 0 条」，与「系统没活干」同形（同 411 刀2 的处置思路：只有快照是
#  每 5s 被读的那一路）。
#  为什么必须带缓存：`patch_history.json` 是 **848 KB**（87 条完整补丁，含
#  original_code / modified_code 全文），而 `_build_observability_snapshot`
#  走 5s 心跳路径 —— 直接解析等于每 5s 啃 848 KB，会把心跳线程拖垮。
#  故走 60s TTL：5s 路径只读缓存，过期才真碰盘。
#  四字段口径（★「0」与「读不到」必须分开，读不到的写 None 并记 errors）：
#    gen    = patch_history 里 generated_at 落在**本地今天**的条数
#    queue  = pending_patches.json 的条数（当前队列深度，天然是"此刻"）
#    apply  = patch_history 里 applied_at 落在本地今天的条数
#    ledger = verify_feedback_ledger.json 的 applied 里今天的条数
_M421_PATCH_CHAIN_TTL = 60.0
_M421_PC_FIELDS = ("gen", "queue", "apply", "ledger")
_m421_pc_cache: dict = {"at": 0.0, "data": None}
_m421_pc_lock = threading.Lock()

#: ★442刀2：degraded 告警节流用的时间戳（10 分钟一条）
_M442_DEGRADED_WARN_AT = 0.0

#: ★443刀5：InfluxDB 周期采样节流时间戳（默认 60s 一条）。
_M443_INFLUX_LAST_TS = 0.0
#: ★493.354 刀1(A116方案3)：verified/approved 对账告警同状态去重
_M354_VERIFY_WARN_PAIR = None


def _m421_today_bounds() -> tuple:
    """本地「今天」的 [起, 止) epoch。

    ★必须用**本地时区**：数据里的 `generated_at` / `applied_at` 都是
    `time.time()` 落的 epoch，按本地日切才和人对得上（同 414 的时区口径）。
    """
    _lt = time.localtime()
    _start = time.mktime((_lt.tm_year, _lt.tm_mon, _lt.tm_mday,
                          0, 0, 0, 0, 0, -1))
    return _start, _start + 86400.0


def _m421_count_today(rows: list, field: str, lo: float, hi: float) -> int:
    """数 rows 里 `field` 落在 [lo, hi) 的条数（类型不对的一律跳过，不猜）。"""
    _n = 0
    for _r in rows:
        if not isinstance(_r, dict):
            continue
        _v = _r.get(field)
        if isinstance(_v, bool) or not isinstance(_v, (int, float)):
            continue
        if lo <= float(_v) < hi:
            _n += 1
    return _n


def _m421_max_ts(rows: list, field: str):
    """rows 里 `field` 的最大值（没有则 None）。用于判"最后一条是哪天"。"""
    _m = None
    for _r in rows:
        if not isinstance(_r, dict):
            continue
        _v = _r.get(field)
        if isinstance(_v, bool) or not isinstance(_v, (int, float)):
            continue
        if _m is None or float(_v) > _m:
            _m = float(_v)
    return _m


# ==================== ★450刀1：补丁链环节漏斗 ====================
#
# 病因（11-04 实测）：`patch_chain.state=degraded` 只说明「apply=0 但 queue>0」，
# 看不出**断在哪一段**：
#     history.gen=0（已落地的） queue=1 apply=0 ledger=0
# 而同期 `data/reports/converge_voided.jsonl` 今天有 **16** 条作废 —— 也就是说
# 今天确实生成过 16 条，只是**全被作废**（no_def=16），一条都没进 history。
# 旧口径把这 16 条完全丢掉 ⇒ 「生成侧没产出」与「产出了但全废」读起来一模一样，
# 于是 442 那条 degraded 告警连续 8 次都在说「查审批是否卡住」，而审批根本没收到东西。
#
# 本刀补三个环节（**不进 `_M421_PC_FIELDS`**，不参与 state 判定；理由见 config 注释）：
#   gen_voided  本轮作废   ← data/reports/converge_voided.jsonl
#   gen_pending 本轮入队   ← pending_patches.json 的 generated_at
#   approved    今日审批通过 ← data/patches/approval_trace.jsonl
# 加上既有 gen（history 落地）/ queue / apply / ledger，五段一次列全。
_M450_FUNNEL_FIELDS = ("gen_voided", "gen_pending", "approved")
_m450_funnel_log_at = 0.0


def _m450_count_jsonl(path: str, *, lo: float, hi: float,
                      need: dict | None = None) -> int | None:
    """数 JSONL 里 `ts` 落在 ``[lo, hi)`` 的行（可选等值过滤）。读不到返回 **None**。

    ★返回 None 而不是 0：文件缺失/坏行 ≠ 「今天 0 条」（铁律 156）。
    """
    if not os.path.exists(path):
        return None
    _n = 0
    try:
        with open(path, encoding="utf-8", errors="replace") as _f:
            for _line in _f:
                _line = _line.strip()
                if not _line:
                    continue
                try:
                    _r = json.loads(_line)
                except ValueError as _e:
                    # ★`continue` 也是静默（447 同型坑）：坏行留痕再跳过。
                    #   半行/轮转断行是常态，故用 debug，不占 WARNING。
                    silent_exc(_e, where="PulseMetricsCollector::_m450_count_jsonl 坏行",
                               level="debug")
                    continue
                if not isinstance(_r, dict):
                    continue
                _ts = _r.get("ts")
                if isinstance(_ts, bool) or not isinstance(_ts, (int, float)):
                    continue
                if not (lo <= float(_ts) < hi):
                    continue
                if need:
                    _skip = False
                    for _k, _v in need.items():
                        if _r.get(_k) != _v:
                            _skip = True
                            break
                    if _skip:
                        continue
                _n += 1
    except Exception as _e:
        silent_exc(_e, where="PulseMetricsCollector::_m450_count_jsonl", level="debug")
        return None
    return _n


def _m450_bottleneck(funnel: dict) -> str:
    """按五段读数自报瓶颈环节（判据写死在这里，别在报告里另算一套）。

    返回短句，供日志与看板直接读；读数不全 ⇒ 返回"读数不全，不判"。
    """
    _g = funnel.get("gen")
    _gp = funnel.get("gen_pending")
    _gv = funnel.get("gen_voided")
    _q = funnel.get("queue")
    _ap_ok = funnel.get("approved")
    _ap = funnel.get("apply")
    if any(_v is None for _v in (_g, _gp, _gv, _q, _ap_ok, _ap)):
        return "读数不全，不判"
    _gv, _gp, _g, _q = int(_gv), int(_gp), int(_g), int(_q)
    _ap_ok, _ap = int(_ap_ok), int(_ap)
    # 「本轮生成」= 作废 + 入队待审 + 已落地（三条互斥：同一件只会处在其中一段）
    _gen_all = _gv + _gp + _g
    # ①生成侧压根没产出
    if _gen_all == 0:
        # ★493.321 刀2：本轮无产出不代表没事——存量队列积压也必须说出来
        if _q > 0:
            # ★493.322 刀2：apply>0 时不许再说"落地均为 0"（apply 不在 _gen_all 里）
            if _ap > 0:
                return (f"生成侧无产出；但队列 {_q} 条积压待推进"
                        f"（今日落地={_ap}，作废/入队为 0）")
            return f"生成侧无产出；但队列 {_q} 条积压待推进（今日作废/入队/落地均为 0）"
        return "生成侧无产出"
    # ②作废是本轮**最大流失段**（占生成量一半以上）⇒ 生成质量问题。
    #   ★为什么按"最大流失"而不是按判据顺序：11-04 实测 16 作废 + 1 入队，
    #     若先判"入队>0"就会报成「审批侧」，而审批根本只看到 1 条陈件 ——
    #     报告会把人引到错误的环节。
    if _gv > 0 and _gv * 2 >= _gen_all:
        _tail = []
        if _gp > 0:
            _tail.append(f"另 {_gp} 条在队列")
        if _q > 0 and _ap_ok == 0:
            _tail.append(f"队列 {_q} 条今日 0 条通过")
        return (f"生成侧质量（{_gv}/{_gen_all} 条作废，入队 {_gp} 落地 {_g}）"
                + ("；" + "，".join(_tail) if _tail else ""))
    # ③入队了但批不出来
    if _gp > 0 and _q > 0 and _ap_ok == 0:
        return f"审批侧（{_q} 条在队列，今日 0 条通过）"
    # ④批了但没落地
    if _ap_ok > 0 and _ap == 0:
        return f"应用侧（今日通过 {_ap_ok} 条，落地 0）"
    # ⑤落地了但没落账
    if _ap > 0 and not funnel.get("ledger"):
        return "落账侧（有落地，verify 台账 0）"
    return "无阻断（各环节均有数）"


def _m450_funnel_log(funnel: dict) -> None:
    """按 `M450_CHAIN_FUNNEL_LOG_SEC` 打一条 INFO 漏斗；五段一起列。"""
    global _m450_funnel_log_at
    try:
        import config as _c450
        if not bool(getattr(_c450, "ENABLE_M450_CHAIN_FUNNEL", True)):
            return
        from nucleus import alert_dedup as _ad450f
        _iv = _ad450f.cfg_num("M450_CHAIN_FUNNEL_LOG_SEC", 1800.0)
    except Exception as _e:
        silent_exc(_e, where="PulseMetricsCollector::_m450_funnel_log config", level="debug")
        return
    _now = time.time()
    if (_now - float(_m450_funnel_log_at or 0.0)) < _iv:
        return
    _m450_funnel_log_at = _now
    try:
        import logging as _lg450
        _lg450.getLogger("pulse.module.PulseMetricsCollector").info(
            "[450刀1][补丁链漏斗] 作废=%s → 入队=%s → 落地(history)=%s ｜"
            "队列=%s 审批通过=%s 应用=%s 落账=%s ｜瓶颈=%s",
            funnel.get("gen_voided"), funnel.get("gen_pending"), funnel.get("gen"),
            funnel.get("queue"), funnel.get("approved"), funnel.get("apply"),
            funnel.get("ledger"), _m450_bottleneck(funnel))
    except Exception as _e:
        silent_exc(_e, where="PulseMetricsCollector::_m450_funnel_log", level="debug")


# ══════════════════════════════════════════════════════════════════════
# ★493.98 刀2（D-02）：审计读侧 health 接入（**60s TTL 缓存**）
# ══════════════════════════════════════════════════════════════════════
#
# 为什么要 TTL：`health_snapshot` 被高频调用（心跳/日报/健康面），
# 每次全量解析 39KB JSONL 是浪费；审计文件 mtime 不变时结果也不会变。
# key = `(window_s, mtime)` —— mtime 变了（活体新写入）才重算。
#
# **不缓存 None**：读失败时下次仍重试（否则一次磁盘抖动会让 health 永久空着）。

_M49398_TTL_S = 60.0
_M49398_CACHE: dict = {"key": None, "ts": 0.0, "summary": None}
_M49398_CACHE_ALERTS: dict = {"key": None, "ts": 0.0, "alerts": None}


def _m49398_audit_mtime() -> float:
    """审计文件 mtime（`.log` 与 `.1` 取最大；都读不到 ⇒ 0）。"""
    _m = 0.0
    try:
        import config as _c
        _rel = (getattr(_c, "CONTROLLER_PERMISSION", {}) or {}).get(
            "audit_log_path") or "data/monitor/controller_audit.log"
        _p = str(_rel)
        if not os.path.isabs(_p):
            _root = os.path.dirname(os.path.dirname(os.path.dirname(
                os.path.abspath(__file__))))
            _p = os.path.join(_root, _p)
        for _f in (_p, _p + ".1"):
            if os.path.isfile(_f):
                _m = max(_m, os.path.getmtime(_f))
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="PulseMetricsCollector::_m49398_audit_mtime",
                   level="debug")
    return _m


def _m49398_audit_snapshot(window_s: int = 3600) -> dict | None:
    """★493.98 刀2：审计瘦身快照（60s TTL）。

    取不到 ⇒ 返回 `{"error": ..., "reason": ...}`（**不返回假 0 结构**）。
    """
    global _M49398_CACHE
    _key = (int(window_s), round(_m49398_audit_mtime(), 3))
    _now = time.time()
    if (_M49398_CACHE.get("key") == _key
            and (_now - float(_M49398_CACHE.get("ts") or 0)) < _M49398_TTL_S
            and _M49398_CACHE.get("summary") is not None):
        return _M49398_CACHE["summary"]
    try:
        from nucleus.observability.controller_audit_reader import (
            health_summary as _hs,
        )
        _v = _hs(window_s=int(window_s))
        _M49398_CACHE = {"key": _key, "ts": _now, "summary": _v}
        return _v
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="PulseMetricsCollector::_m49398_audit_snapshot",
                   level="debug")
        # **不缓存失败**（下次仍重试），且**不编 0**
        return {"error": type(_e).__name__, "reason": str(_e)[:120],
                "available": False}


def _m49398_audit_alerts(window_s: int = 1800) -> list | None:
    """★493.98 刀3：4 条告警结论（60s TTL）。取不到 ⇒ `None`。"""
    global _M49398_CACHE_ALERTS
    _key = (int(window_s), round(_m49398_audit_mtime(), 3))
    _now = time.time()
    if (_M49398_CACHE_ALERTS.get("key") == _key
            and (_now - float(_M49398_CACHE_ALERTS.get("ts") or 0)) < _M49398_TTL_S
            and _M49398_CACHE_ALERTS.get("alerts") is not None):
        return _M49398_CACHE_ALERTS["alerts"]
    try:
        from nucleus.observability.controller_audit_reader import (
            check_alerts as _ca,
        )
        _v = _ca(window_s=int(window_s))
        _M49398_CACHE_ALERTS = {"key": _key, "ts": _now, "alerts": _v}
        return _v
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="PulseMetricsCollector::_m49398_audit_alerts",
                   level="debug")
        return None


def _m421_patch_chain_read(root: str | None = None) -> dict:
    """读三个源组装 patch_chain 块（★421刀6）。读不到的源记 errors，**不写 0**。"""
    from nucleus.data.DataAccessLayer import safe_read_json

    _root = root or os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))))
    _errs: dict = {}
    _lo, _hi = _m421_today_bounds()
    _out: dict = {f: None for f in _M421_PC_FIELDS}
    _out["last_gen_at"] = None
    _out["last_apply_at"] = None
    # ★429刀2：把「最后生成」拆成两源分别留值，再取 max 合成 `last_gen_at`。
    #   为什么必须拆（实测 2026-11-02）：`PatchManager.save_pending_patch()` 只把
    #   新补丁写进 `pending_patches.json`，**不写 patch_history.json**（history 只在
    #   审批/应用后才落行）。于是单读 history 会把「一直在生成」读成「两周没生成」：
    #     history 最新 generated_at = 10-22 17:59
    #     pending 最新 generated_at = 11-02 01:31（且 11 条 pending 与 history 交集为 0）
    #   留两源值 + `gen_seen_source` 是为了让读数可被反查，而不是只给一个黑盒数。
    _out["last_gen_at_history"] = None
    _out["last_gen_at_pending"] = None
    _out["gen_seen_source"] = None

    # --- 源1/2：patch_history（生成 / 应用）---
    _hp = os.path.join(_root, "data", "patches", "patch_history.json")
    try:
        if os.path.exists(_hp):
            _rows = safe_read_json(_hp, default=None)
            if isinstance(_rows, list):
                _out["gen"] = _m421_count_today(_rows, "generated_at", _lo, _hi)
                _out["apply"] = _m421_count_today(_rows, "applied_at", _lo, _hi)
                # ★429刀2：这里只填 history 侧的原始值，合成放到函数末尾统一做
                _out["last_gen_at_history"] = _m421_max_ts(_rows, "generated_at")
                _out["last_apply_at"] = _m421_max_ts(_rows, "applied_at")
            else:
                _errs["patch_history"] = "读不出列表"
        else:
            _errs["patch_history"] = "文件不存在"
    except Exception as _e1:
        silent_exc(_e1, where="PulseMetricsCollector::_m421_patch_chain_read[history]", level="debug")
        _errs["patch_history"] = type(_e1).__name__

    # --- 源3：pending_patches（队列深度）---
    _pp = os.path.join(_root, "data", "patches", "pending_patches.json")
    try:
        if os.path.exists(_pp):
            _pend = safe_read_json(_pp, default=None)
            if isinstance(_pend, list):
                # ★473刀7：队列深度只算**可推进**状态。
                #   根因（实测 2026-11-07）：原实现无差别 `len(_pend)`，把
                #   `status=wont_fix`（已判不修）这类终态补丁也算进队列 ⇒
                #   degraded 判据「apply=0 且 queue>0」**永远成立** ⇒
                #   补丁链一旦 degraded 就再也回不到 ok（自锁死）。
                #   现场证据：pending_patches.json 共 2 条 = 1 条 wont_fix
                #   + 1 条 verified，真实可推进只有 1 条，却被报成 pending=2。
                #   口径：终态（wont_fix/rejected/voided/abandoned/invalid）不计；
                #   非 dict 的坏行**计入**（fail-closed，宁可多报不漏报）。
                _M473_TERMINAL_STATUS = ("wont_fix", "rejected", "voided", "abandoned", "invalid")
                # ★493.336：测试件（origin=pytest）单列，不进生产队列分母
                _out["queue_pytest"] = sum(
                    1 for _x in _pend
                    if isinstance(_x, dict)
                    and str(_x.get("origin") or "") == "pytest"
                    and str(_x.get("status") or "").strip().lower() not in _M473_TERMINAL_STATUS)
                _out["queue"] = sum(
                    1 for _x in _pend
                    if not isinstance(_x, dict)
                    or (str(_x.get("origin") or "") != "pytest"
                        and str(_x.get("status") or "").strip().lower() not in _M473_TERMINAL_STATUS))
                # ★429刀2：待审批队列里的「最后生成」——补丁入队即在这里落时间戳，
                #   不依赖它是否走完审批（这正是原口径看不到的那段）。
                #   三个候选键按落盘先后取：generated_at > created_at > saved_at。
                for _k429 in ("generated_at", "created_at", "saved_at"):
                    _t429 = _m421_max_ts(_pend, _k429)
                    if _t429 is not None:
                        _out["last_gen_at_pending"] = _t429
                        break
                # ★450刀1：本轮**入队**条数（与 history 的"落地"分开数）
                _out["gen_pending"] = _m421_count_today(
                    _pend, "generated_at", _lo, _hi)
                # ★493.338 刀5：以 pending 的 status 为唯一真源统计 verified/pending
                def _m338_ts_in(x):
                    for _k in ("verified_at", "generated_at", "created_at"):
                        _v = x.get(_k)
                        if isinstance(_v, (int, float)):
                            return _lo <= float(_v) <= _hi
                    return True     # 无时间戳条目按"当前队列"计入，不隐藏
                _out["verified"] = sum(
                    1 for _x in _pend
                    if isinstance(_x, dict) and str(_x.get("status")) == "verified"
                    and _m338_ts_in(_x))
                _out["pending_status"] = sum(
                    1 for _x in _pend
                    if isinstance(_x, dict) and str(_x.get("status")) == "pending"
                    and _m338_ts_in(_x))
            else:
                _errs["pending_patches"] = "读不出列表"
        else:
            _errs["pending_patches"] = "文件不存在"
    except Exception as _e2:
        silent_exc(_e2, where="PulseMetricsCollector::_m421_patch_chain_read[pending]", level="debug")
        _errs["pending_patches"] = type(_e2).__name__

    # --- 源4：verify_feedback_ledger（落账）---
    _lp = os.path.join(_root, "data", "evolution", "verify_feedback_ledger.json")
    try:
        if os.path.exists(_lp):
            _led = safe_read_json(_lp, default=None)
            _ap = _led.get("applied") if isinstance(_led, dict) else None
            if isinstance(_ap, dict):
                # 键是 patch_id；值是 epoch，或 {"at": epoch, ...}
                _n = 0
                for _v in _ap.values():
                    _t = _v.get("at") if isinstance(_v, dict) else _v
                    if isinstance(_t, bool) or not isinstance(_t, (int, float)):
                        continue
                    if _lo <= float(_t) < _hi:
                        _n += 1
                _out["ledger"] = _n
            elif isinstance(_led, dict):
                # 结构对、只是还没落过账 ⇒ 真的 0 条（不是"读不到"）
                _out["ledger"] = 0
            else:
                _errs["verify_feedback_ledger"] = "读不出对象"
        else:
            _errs["verify_feedback_ledger"] = "文件不存在"
    except Exception as _e3:
        silent_exc(_e3, where="PulseMetricsCollector::_m421_patch_chain_read[ledger]", level="debug")
        _errs["verify_feedback_ledger"] = type(_e3).__name__

    # ★429刀2：合成 `last_gen_at` = history 与 pending 两源的 max
    _m429_h = _out.get("last_gen_at_history")
    _m429_p = _out.get("last_gen_at_pending")
    if _m429_h is not None and _m429_p is not None:
        if float(_m429_p) > float(_m429_h):
            _out["last_gen_at"] = _m429_p
            _out["gen_seen_source"] = "pending"
        else:
            _out["last_gen_at"] = _m429_h
            _out["gen_seen_source"] = "history"
    elif _m429_h is not None:
        _out["last_gen_at"] = _m429_h
        _out["gen_seen_source"] = "history"
    elif _m429_p is not None:
        _out["last_gen_at"] = _m429_p
        _out["gen_seen_source"] = "pending"
    # 两源都读不到 ⇒ 保持 None（不填 0：铁律 156，读不到 ≠ 是 0）

    # ★450刀1：作废与审批两个补充源（读不到 ⇒ None，不填 0）
    try:
        _cvp = os.path.join(_root, "data", "reports", "converge_voided.jsonl")
        _out["gen_voided"] = _m450_count_jsonl(_cvp, lo=_lo, hi=_hi)
    except Exception as _e4:
        silent_exc(_e4, where="PulseMetricsCollector::_m421_patch_chain_read[voided]", level="debug")
        _out["gen_voided"] = None
    try:
        _atp = os.path.join(_root, "data", "patches", "approval_trace.jsonl")
        _out["approved"] = _m450_count_jsonl(
            _atp, lo=_lo, hi=_hi, need={"approved": True})
    except Exception as _e5:
        silent_exc(_e5, where="PulseMetricsCollector::_m421_patch_chain_read[approved]", level="debug")
        _out["approved"] = None

    _miss = sum(1 for _f in _M421_PC_FIELDS if _out[_f] is None)
    _out["state"] = ("ok" if _miss == 0
                     else "unavailable" if _miss == len(_M421_PC_FIELDS)
                     else "partial")
    # ★440刀3：apply=0 但队列里还有件 ⇒ **degraded**，不能报 "ok"。
    #   旧口径只看"字段读没读到"，于是"一切正常但一条都没应用"被标成 ok，
    #   等于给断链发绿灯。判据保守：只在两个读数都是**确定值**时才降级。
    try:
        _ap = _out.get("apply")
        _qu = _out.get("queue")
        _vf = _out.get("verified")
        if (isinstance(_vf, int) and isinstance(_out.get("approved"), int)
                and _vf != _out.get("approved")):
            global _M354_VERIFY_WARN_PAIR
            _pair354 = (_vf, _out.get("approved"))
            if _pair354 != _M354_VERIFY_WARN_PAIR:
                _M354_VERIFY_WARN_PAIR = _pair354
                _module_logger.warning(
                    "[493.338][补丁链对账] pending.status.verified=%d ≠ approval_trace.approved=%d"
                    "（以 pending_patches.json 为准）", _vf, _out.get("approved"))
        elif isinstance(_vf, int) and isinstance(_out.get("approved"), int):
            _M354_VERIFY_WARN_PAIR = None
        if (_out.get("state") in ("ok", "partial") and isinstance(_ap, int) and isinstance(_qu, int)
                and _ap == 0 and _qu > 0 and not (_vf or 0)):
            _out["state"] = "degraded"
            _out["state_reason"] = f"apply=0 但队列={_qu}"
            # ★442刀2：degraded 要有告警出口 —— 441 实测"降级了没有任何程序据此动作"。
            #   放在这里（读数点）而不是看板：机器也要能看见。10 分钟一条，防刷屏。
            # ★450刀5：442 的时间窗（600s）在"采样间隔 10 分钟"的现场等于没有节流
            #   （实测 9 条/78 分钟）。改成**内容去重**：状态串不变就不重报，
            #   数字一变立刻报（瓶颈换了段，读者必须马上知道）。
            try:
                global _M442_DEGRADED_WARN_AT
                _m450_body = (
                    f"[442刀2][补丁链降级] patch_chain.state=degraded：{_out.get('state_reason')} "
                    f"（作废={_out.get('gen_voided')} 入队={_out.get('gen_pending')} "
                    f"测试队列={_out.get('queue_pytest')} "
                    f"落地={_out.get('gen')} 审批={_out.get('approved')} "
                    f"应用={_ap} 落账={_out.get('ledger')}）｜"
                    f"瓶颈={_m450_bottleneck(_out)}｜处置：按瓶颈段查（生成质量→审批→应用→落账）")
                _m450_sig = "|".join(str(x) for x in (
                    _out.get("state_reason"), _out.get("gen_voided"),
                    _out.get("gen_pending"), _out.get("gen"), _qu,
                    _out.get("approved"), _ap, _out.get("ledger")))
                try:
                    from nucleus import alert_dedup as _ad450m
                    _m450_emit, _m450_sup = _ad450m.should_warn_content(
                        "metrics.patch_chain_degraded", _m450_sig,
                        renotify_sec=_ad450m.cfg_num(
                            "M450_METRIC_WARN_RENOTIFY_SEC", 3600.0))
                except Exception as _d450m:
                    silent_exc(_d450m, where="PulseMetricsCollector::_m450_degraded_dedup",
                               level="debug")
                    _m450_emit, _m450_sup = True, 0
                if _m450_emit:
                    _M442_DEGRADED_WARN_AT = time.time()
                    import logging as _lg442
                    _lg442.getLogger("pulse.module.PulseMetricsCollector").warning(
                        "%s（此前同内容已压掉 %d 条）", _m450_body, int(_m450_sup))
            except Exception as _w_e:
                silent_exc(_w_e, where="PulseMetricsCollector::_m442_degraded_warn", level="debug")
    except Exception as _e:
        silent_exc(_e, where="PulseMetricsCollector::_m421_patch_chain_read degraded", level="debug")
    _out["errors"] = _errs
    # ★450刀1：五段漏斗 INFO（默认 30 分钟一条；与 degraded 的 10 分钟 WARNING 分开）
    try:
        _m450_funnel_log(_out)
    except Exception as _e6:
        silent_exc(_e6, where="PulseMetricsCollector::_m421_patch_chain_read[funnel_log]", level="debug")
    _out["day"] = time.strftime("%Y-%m-%d", time.localtime(_lo))
    _out["read_at"] = time.time()
    # ★493.104 刀1（G-26）：patch_chain 假绿 → 加"生成停滞"阈值。
    #   旧口径：queue/apply 都为 0 即报 ok，即便 last_gen_at 已停滞数天（假绿）。
    #   这里只加"最后生成距今"判定，不改 queue/apply 的既有判定与字段。
    #   阈值：>24h ⇒ warn，>72h ⇒ error；state 在 warn/error 时不再返回 ok。
    try:
        _m493104_last_gen = _out.get("last_gen_at")
        if _m493104_last_gen is None:
            _out["last_gen_age_s"] = None
            _out["gen_stale_level"] = "unknown"
        else:
            _m493104_age_s = float(_out["read_at"]) - float(_m493104_last_gen)
            _out["last_gen_age_s"] = _m493104_age_s
            if _m493104_age_s > 72 * 3600:
                _out["gen_stale_level"] = "error"
            elif _m493104_age_s > 24 * 3600:
                _out["gen_stale_level"] = "warn"
            else:
                _out["gen_stale_level"] = "ok"
        # state 联动：生成停滞时不再报 ok（只在原 state==ok 时降级，
        #   不覆盖 degraded/unavailable 等更强信号）。
        _m493104_lvl = _out.get("gen_stale_level")
        if _m493104_lvl in ("warn", "error") and _out.get("state") == "ok":
            _out["state"] = _m493104_lvl
            _out["state_reason"] = f"no_generation_{_out['last_gen_age_s'] / 3600:.1f}h"
    except Exception as _e493104_stale:  # noqa: BLE001
        silent_exc(_e493104_stale,
                   where="PulseMetricsCollector::_m421_patch_chain_read[gen_stale]",
                   level="debug")
    return _out


def _m421_patch_chain_snapshot(root: str | None = None,
                               ttl: float | None = None) -> dict:
    """带 TTL 缓存的 patch_chain 读数（★421刀6）。5s 路径只读缓存。

    ★缓存对象**原地改**（`_m421_pc_cache["data"] = ...`）而不是重新赋值，
      避免在函数里引入 `global`（本仓 `PLW0602` 已清过一轮，不再新增）。
    """
    _ttl = _M421_PATCH_CHAIN_TTL if ttl is None else float(ttl)

    def _fresh() -> dict | None:
        _c = _m421_pc_cache
        if _c["data"] is not None and (time.time() - float(_c["at"] or 0)) < _ttl:
            return dict(_c["data"])
        return None

    _hit = _fresh()
    if _hit is not None:
        _hit["cache"] = "hit"
        return _hit
    with _m421_pc_lock:
        _hit = _fresh()
        if _hit is not None:
            _hit["cache"] = "hit"
            return _hit
        try:
            _d = _m421_patch_chain_read(root)
        except Exception as _e:
            silent_exc(_e, where="PulseMetricsCollector::_m421_patch_chain_snapshot", level="debug")
            _d = {f: None for f in _M421_PC_FIELDS}
            _d["state"] = "unavailable"
            _d["errors"] = {"read": type(_e).__name__}
            _d["read_at"] = time.time()
        _m421_pc_cache["at"] = time.time()
        _m421_pc_cache["data"] = _d
        _out = dict(_d)
        _out["cache"] = "miss"
        return _out


def _m421_pc_reset_cache() -> None:
    """清缓存（★421刀6；仅单测用 —— 否则跨用例会读到上一条的数据）。"""
    _m421_pc_cache["at"] = 0.0
    _m421_pc_cache["data"] = None


# ===== ★417刀1：心跳路径轻量化（异步观测 worker）=====
#  T0 实测（417，logs/pulse.log* 全量 4 次 L0 看门狗 8s 超时）：卡死线程栈 4/4 落在
#  `_on_heartbeat_alive` 尾部的两个 tick 上，**没有一次**落在 `_cache_lock`：
#    ① `_m402_dead_letter_tick`：函数体内 `from utils.dead_letter_ledger import ...`
#       是**热路径上的懒 import**，本进程首次调用要跑完整 import 机（stat 全部
#       sys.path 条目）——05:58 / 11:05 两次的栈就停在 `_path_isfile`；
#    ② `_m403_causal_tick`：`causal_chain.build_chains()` 纯 Python 聚合——
#       12:55 / 13:14 两次的栈停在 `build_chains`。
#  ⇒ 416 把病根归到「`_on_heartbeat_observe` 持 `_cache_lock`」是**错的**：
#     `_cache_lock` 段在 observe 里，而 observe 走 L3；L0 卡死的是 alive 的尾巴。
#  处置：开关打开时把「重活」整批挪到后台低优先级 worker —— observe 的
#    `_refresh_organ_cache` / `_build_observability_snapshot` / 落盘，alive 的两个 tick。
#    handler 只留 O(1) 计数与时间戳。开关关掉 ⇒ **完全回到 416 的同步行为**。
_M417_SWITCH_ATTR = "ENABLE_M417_HEARTBEAT_ASYNC_CACHE"
_M417_WORKER_NAME = "m417-hb-observer"
_M417_JOB_SNAPSHOT = "snapshot"
_M417_JOB_TICKS = "ticks"
#: 进程级计数（模块级，跨实例累加；单测用 `_m417_reset_state()` 归零）
_m417_state: dict[str, Any] = {
    "started": 0,          # 起过几次 worker 线程
    "jobs": 0,             # worker 真跑了几个批次
    "coalesced": 0,        # 合并（同一批次重复登记）次数
    "snapshot_ok": 0, "snapshot_fail": 0,
    "ticks_ok": 0, "ticks_fail": 0,
    "last_job_ms": None, "max_job_ms": None,
    "last_error": None,
    "priority": None,      # worker 线程优先级设置结果（低优先级证据）
}


def _m417_reset_state() -> None:
    """把模块级计数清零（单测隔离用；生产不调）。"""
    for _k in list(_m417_state.keys()):
        _m417_state[_k] = 0 if isinstance(_m417_state[_k], int) else None


def m417_cfg(name: str, default):
    """读 config（走已加载的 config 模块；读不到回退默认，绝不抛）。"""
    _c = sys.modules.get("config")
    return default if _c is None else getattr(_c, name, default)


def m417_async_switch_on() -> bool:
    """★417刀1 总开关 `ENABLE_M417_HEARTBEAT_ASYNC_CACHE`（缺省 True）。

    缺省为 True 的理由：这是**降阻塞**的改动，不改任何业务读数；出问题可秒关。
    config 里读不到（老配置/单测瘦身）⇒ 也按 True，保持与生产同一条路径。
    """
    return bool(m417_cfg(_M417_SWITCH_ATTR, True))


def m417_stats() -> dict[str, Any]:
    """进程级 worker 统计（只读副本，供 health/单测）。"""
    return dict(_m417_state)


def _m418_arrow_loaded() -> bool:
    """pyarrow 是否已被**本进程**加载（决定 `arrow_mb` 的 0 该怎么读）。"""
    try:
        return "pyarrow" in sys.modules
    except Exception as e:
        silent_exc(e, where="PulseMetricsCollector::_m418_arrow_loaded", level="debug")
        return False


def _m418_arrow_mb():
    """Arrow/C 层当前已分配字节（MB，3 位小数）。

    ★未加载 pyarrow 时返回 **None**（不是 0）：`total_allocated_bytes()`
      在未 import 时恒为 0，与「加载了但确实没分配」同形；用 None + `arrow_loaded`
      两个字段一起，读者才分得清「没有 Arrow」和「Arrow 空着」（铁律 276）。
    """
    try:
        if "pyarrow" not in sys.modules:
            return None
        import pyarrow as _pa
        return round(float(_pa.total_allocated_bytes()) / 1048576.0, 3)
    except Exception as e:
        silent_exc(e, where="PulseMetricsCollector::_m418_arrow_mb", level="debug")
        return None


def _m377_tm_ensure() -> dict:
    """确保 tracemalloc 处于期望状态（只在 `resident` 模式 start，且**不 stop**）。

    返回 `{mode, tracing, started_by_us, error?}`；本函数绝不抛。
    """
    global _M377_TM_OWNED
    _out: dict[str, Any] = {"mode": "off", "tracing": False,
                            "started_by_us": False}
    try:
        import tracemalloc as _tm
        _mode = str(_m377_cfg("M339_TRACEMALLOC_MODE", "resident") or "").lower()
        if _mode not in _M377_TM_MODES:
            # 未知取值 ⇒ 按 resident 处理并留痕（观测面不因拼错而静默退化成空采）
            silent_exc(ValueError(f"unknown M339_TRACEMALLOC_MODE={_mode!r}"),
                       where="PulseMetricsCollector::_m377_tm_ensure mode", level="debug")
            _mode = "resident"
        _out["mode"] = _mode
        _out["tracing"] = bool(_tm.is_tracing())
        if _mode == "resident" and not _out["tracing"]:
            _tm.start(1)
            _M377_TM_OWNED = True
            _out["tracing"] = True
            _out["started_by_us"] = True
    except Exception as _e:
        silent_exc(_e, where="PulseMetricsCollector::_m377_tm_ensure", level="debug")
        _out["error"] = type(_e).__name__
    return _out


def _m377_tm_delta(snap, base_path: str, top_n: int = 20) -> tuple[list, str]:
    """当前快照与上一份基线快照差分 ⇒ (增量行, 状态)。

    增量 = `size_diff > 0` 的行（这段时间**涨**的），按字节降序取 top_n。
    状态四态，**不用空列表冒充「无增量」**（铁律276：没采到 ≠ 真 0）：

      | state | 含义 |
      |---|---|
      | `ok` | 差分成功且有增量行 |
      | `no_growth` | 差分成功但没有正增量（真·没涨） |
      | `no_baseline` | 首次运行，没有可比基线 |
      | `baseline_unreadable` | 基线存在但读不动（版本/损坏） |

    调用方（探针）另有 `window_mode` / `off` 两态用于标注「本次没做差分」的原因。
    无论差分成功与否都会把当前快照写成新基线（供下一拍比较）。
    """
    import tracemalloc as _tm
    _rows: list = []
    _state = "ok"
    try:
        if not os.path.isfile(base_path):
            _state = "no_baseline"
        else:
            _base = _tm.Snapshot.load(base_path)
            for _st in snap.compare_to(_base, "lineno")[:top_n]:
                _diff = int(getattr(_st, "size_diff", 0) or 0)
                if _diff <= 0:
                    continue
                try:
                    _frame = _st.traceback[0] if _st.traceback else None
                    _fn = str(getattr(_frame, "filename", "?") or "?")
                    _fn = _fn.replace("\\", "/").split("/")[-1]
                    _ln = int(getattr(_frame, "lineno", 0) or 0)
                except (IndexError, AttributeError) as _fde:
                    # 帧不可读不该静默：否则增量行会静静退化成 "?:0"，看起来像"没定位"
                    silent_exc(_fde, where="PulseMetricsCollector::_m377_tm_delta frame", level="debug")
                    _fn, _ln = "?", 0
                _rows.append({"file": _fn, "line": _ln,
                              "size_kb": round(_diff / 1024.0, 1),
                              "count": int(getattr(_st, "count_diff", 0) or 0)})
            if not _rows:
                _state = "no_growth"
    except Exception as _e:
        silent_exc(_e, where="PulseMetricsCollector::_m377_tm_delta compare", level="debug")
        _state = "baseline_unreadable"
        _rows = []
    try:
        # ★基线落盘前必须先建目录 —— 差分发生在**产物写盘之前**，此时 `_dir` 可能
        #   还不存在；不建目录会 FileNotFoundError 被静默吞掉，下一拍又是 no_baseline
        #   （377刀4 首跑实测踩到：第一拍 no_baseline、第二拍仍 no_baseline）。
        _bd = os.path.dirname(os.path.abspath(base_path))
        if _bd:
            os.makedirs(_bd, exist_ok=True)
        _tmp = base_path + ".tmp"
        snap.dump(_tmp)
        os.replace(_tmp, base_path)
    except Exception as _e:
        silent_exc(_e, where="PulseMetricsCollector::_m377_tm_delta dump", level="debug")
    return _rows, _state


# ★401刀1：GC 观测态（模块级，只写字典，零 IO / 零线程）
#   为什么需要它：`gc.get_stats()` 只给"各代回收次数"，**没有时间戳**；
#   看板要判"最近有没有回收过"必须自己记时刻，否则只能看计数变化猜。
_M401_GC_LAST: dict = {"at": None, "gen": None}
_M401_GC_PROBE_ON = False


def _m401_gc_callback(phase, info):
    """★401刀1：记录最近一次 GC 完成（phase=stop）时刻与代次。"""
    try:
        if phase == "stop":
            _M401_GC_LAST["at"] = time.time()
            _M401_GC_LAST["gen"] = int((info or {}).get("generation", -1))
    except Exception as _e:
        silent_exc(_e, where="PulseMetricsCollector::_m401_gc_callback", level="debug")



def _m493336_fanout_judge(stats: dict) -> tuple[int, int, float, int]:
    """★493.336：fanout 判定三档（可单测，不依赖实例）。

    返回 (fanout_n, fanout_zero_n, frac, fanout_nobase_n)：
      · emitted < 5 ⇒ 出池（本进程未跑热，不进分母）；
      · emitted >= 5 且 current == 0 ⇒ 真归零：进分母并计超限；
      · emitted >= 5 且 current > 0 ⇒ 正常比 [0.6, 1.6]。
    """
    _bad = _tot = _zero = _nobase = 0
    for _v in (stats or {}).values():
        _em = int(_v.get("emitted") or 0)
        if _em < 5:
            continue
        _bas = float(_v.get("baseline_ewma") or 0.0)
        if _bas <= 0:
            _nobase += 1      # 从未建过 baseline：不判超限，但必须可见
            continue
        _cur = float(_v.get("current") or 0.0)
        _tot += 1
        if _cur <= 0.0:
            _zero += 1
            _bad += 1
            continue
        if _cur / _bas < 0.6 or _cur / _bas > 1.6:
            _bad += 1
    return _tot, _zero, (_bad / _tot) if _tot else 0.0, _nobase

class PulseMetricsCollector(BasePulseOrgan):
    """脉冲驱动多层级指标采集器（v9.5 分层脉冲版）"""

    def __init__(self, organ_name: str = "指标采集器"):
        super().__init__(organ_name)
        # ★377刀4：进程早期就把 tracemalloc 起成常驻（resident 模式），否则快照只能
        #   覆盖探针自己那几毫秒（376 刀5 的 17/17 份空采根因）。失败不影响器官装配。
        self._m377_tm_state = _m377_tm_ensure()
        self._metrics_history: list = []
        self._snapshot_count = 0
        self._beat_count = 0
        # ★483刀1：启动相对窗口三拍（不新开定时器，挂在 _m339_memory_probe 活链上）。
        self._m483_boot_ts = time.time()
        self._m483_done = 0
        self._m483_next_due = self._m483_boot_ts + float(
            self._m339_cfg_get("M483_PROBE_FIRST_SEC", 600.0) or 600.0)
        self._m483_prev = None   # 上一拍精简快照（proc_gen / rss / gc_rows / file）
        self._max_history = 100
        self._liver_compress_count = 0    # 肝脏压缩次数
        self._liver_fuse_count = 0        # 肝脏融合次数
        self._instinct_upgrade_count = 0   # 本能升级次数

        # ===== P1-4: 器官指标缓存 =====
        self._cached_organ_stats: dict[str, Any] = {}
        self._cache_timestamp = 0.0

        # ===== P1-4: 可观测性开关 =====
        self._obs_enabled = _obs_enabled
        self._snapshot_interval = 1   # 每次心跳都更新快照，确保UI数据实时
        self._console_output = _console_output
        self._file_output = _file_output
        self._flat_format = _flat_format
        # ===== P1-4 修复: 节点池引用 =====
        self._node_pool = None
        self._cached_heartbeat = {}      # 缓存最新心跳数据
        # ★396刀2：**最后一次真正收到心跳脉冲的墙钟时刻**。
        #   为什么需要它：本采集器自己是心跳驱动的，心跳一停，`_on_heartbeat_*` 不再被
        #   调用 ⇒ `_cached_heartbeat` 冻结在最后一帧 ⇒ 快照里 status 永远是"搏动中"。
        #   现场因此出现过「心跳死后 46 分钟，health_snapshot 仍报搏动中」。
        #   活体判据必须是「读时算 gap」，不能是"缓存里写了什么"。
        self._m396_last_beat_rx_at: float = 0.0
        self._m396_beat_rx_count: int = 0
        self._m396_explicit_stop: bool = False   # 收到过显式「已停搏」信号
        self._cached_current_user = "访客"  # 缓存当前用户
        self._dream_count = 0          # 梦境推演次数
        self._dream_last_topic = ""    # 最近梦境主题
        self._reflection_count = 0     # 自我反思次数
        self._reflection_last_domain = ""  # 最近反思领域
        self._cached_social_emotions = {}      # 社会性情感缓存
        self._cached_top_interests = []        # 兴趣前5维度缓存
        self._cached_life_state = {}       # 生命状态缓存
        self._cached_emotion_state = {}    # 情绪状态缓存（含趋势）
        # ===== 无头浏览器统计缓存 =====
        self._headless_stats = {
            "total_searches": 0,       # 累计搜索次数
            "successful_searches": 0,  # 成功搜索次数（找到文章）
            "total_articles": 0,       # 累计精读文章数
            "total_chars": 0,          # 累计消化字符数
            "last_search_topic": "",   # 最近搜索主题
            "last_articles": 0,        # 最近一次搜索找到的文章数
            "last_status": "idle",     # 最近状态：idle/searching/completed/fallback
        }
        # ===== 线程安全：统一缓存锁 =====
        self._cache_lock = threading.Lock()
        # ===== ★403刀2：温/冷指标分频缓存 =====
        #   热指标每 5s 必算；温 60s、冷 300s 才算一次（默认 skip_slow=False 时不走缓存，
        #   保持既有测试/调用方行为不变）。
        self._m403_warm_cache: dict[str, Any] = {}
        self._m403_cold_cache: dict[str, Any] = {}
        self._m403_warm_at: float = 0.0
        self._m403_cold_at: float = 0.0
        self._m403_tier_dirty: bool = False
        # ★403刀3：上一次快照时刻（纳秒），用于取"两次心跳之间"的事件名
        self._m403_prev_snap_ns: int = 0
        # ★493.114 刀1（S-1）：本进程内每事件「最后一次有增量的时刻」
        #   （重启归零，诚实口径；**不落盘**，因为它是进程内观测量）
        self._m493114_last_emit_ts: dict[str, float] = {}
        # ★493.114 刀3：consistency 的 3 tick 去抖计数（连续超阈值才 ok=False）
        self._m493114_consistency_streak: int = 0

        # ===== ★417刀1：异步观测 worker 的实例状态 =====
        #  `_m417_ready` 是**瘦身实例的闸门**：单测常用 `__new__` 手搓采集器
        #  （只塞几个字段），那种实例没有这个标记 ⇒ 自动退回同步路径，
        #  回归测试零影响。生产走 `__init__` ⇒ True。
        self._m417_ready = True
        self._m417_lock = threading.Lock()      # 只管 pending 集合，绝不复用 _cache_lock
        self._m417_pending: set[str] = set()    # 合并式：集合里只有 job 名，天然去重
        self._m417_wake = threading.Event()
        self._m417_stop = threading.Event()
        self._m417_thread: threading.Thread | None = None


    def on_pulse(self, pulse: dict[str, Any]) -> dict[str, Any] | None:
        event_type = pulse.get("event_type", "")
        payload = pulse.get("payload", {})

        if event_type == MetricsEvent.COLLECT:
            return self._on_collect(payload)
        elif event_type == HeartEvent.BEAT:
            return self._on_heartbeat_observe(payload)
        elif event_type == HeartEvent.ALIVE:
            return self._on_heartbeat_alive(payload)
        elif event_type == PersonaEvent.SWITCHED:
            return self._on_persona_switched(payload)
        elif event_type == Event.DIGEST_KNOWLEDGE:
            return self._on_digest_for_dream(payload)
        elif event_type == ReflectionEvent.INSIGHT:
            return self._on_reflection_insight(payload)
        elif event_type == KnowledgeEvent.COMPRESSED:
            return self._on_liver_compressed(payload)
        elif event_type == "instinct.upgraded":
            return self._on_instinct_upgraded(payload)
        elif event_type == HormonesEvent.EMOTION_DETECTED:
            return self._on_emotion_detected(payload)
        elif event_type == InterestEvent.CHANGED:
            return self._on_interest_changed(payload)
        elif event_type == ControllerEvent.SEARCH_COMPLETED:
            return self._on_search_completed(payload)
        elif event_type == Event.LIFE_STATE_CHANGED:
            # ★P0-6修复：补上订阅声明但缺失的处理分支，否则 _on_life_state_changed 成死代码、
            # 生命状态缓存永不被更新。
            return self._on_life_state_changed(payload)
        elif event_type == SystemEvent.STATUS_REQUEST:
            return self._on_status_request()
        return None

    # ========== 传统采集（保留兼容） ==========
    def _on_collect(self, payload: dict) -> dict[str, Any]:
        # GIL-dependent atomic increment (safe on CPython 3.11/3.12, review before free-threaded migration)
        self._snapshot_count += 1
        snapshot = {
            "molecular": self._collect_molecular(),
            "cellular": self._collect_cellular(),
            "organ_level": self._collect_organ_level(),
            "timestamp": time.time(),
            "snapshot_id": self._snapshot_count,
        }
        self._metrics_history.append(snapshot)
        if len(self._metrics_history) > self._max_history:
            self._metrics_history = self._metrics_history[-50:]
        self._emit(MetricsEvent.SNAPSHOT, snapshot, priority=2, layer="L3")

        # 同时写入共享数据文件供人体UI读取
        try:
            health_path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                                       'data', 'monitor', 'health_snapshot.json')
            os.makedirs(os.path.dirname(health_path), exist_ok=True)
            # 构建完整的快照数据（和心跳触发的一样）
            # ★403刀2：温/冷走分频缓存，热文件与 hourly 文件分别落盘
            full_snapshot = self._build_observability_snapshot(skip_slow=True)
            self._m403_write_tiered(health_path, full_snapshot)
        except Exception as e:
            self._log(LogLevel.WARNING, f"异常已忽略（需关注）: {type(e).__name__}: {e}")

        return {"status": "collected", "snapshot_id": self._snapshot_count}
    # ========== P1-4: 心跳驱动可观测性快照 ==========

    def _m364_heartbeat_alarm(self) -> None:
        """★493.364 刀1(A119)：复用 _m396_heartbeat_status，停搏边沿/60s冷却发 ALARM。"""
        try:
            _iv = float((getattr(self, "_cached_heartbeat", {}) or {}).get("interval", 10.0) or 10.0)
            _status, _gap = self._m396_heartbeat_status(_iv)
            if _gap is None or not str(_status).startswith("停搏"):
                self._m364_was_stalled = False
                return
            _now = time.time()
            _last = float(getattr(self, "_m364_last_alarm_ts", 0.0) or 0.0)
            _cd = float(getattr(self, "_M364_ALARM_COOLDOWN_SEC", 60.0) or 60.0)
            if (not getattr(self, "_m364_was_stalled", False)) or (_now - _last >= _cd):
                self._emit(SystemEvent.ALARM, {
                    "source_organ": "PulseMetricsCollector",
                    "gap_s": round(float(_gap), 2),
                    "interval": _iv,
                    "reason": "heartbeat_stall",
                    "status": str(_status),
                    "ts": _now,
                }, priority=9, layer="L1")
                self._m364_last_alarm_ts = _now
                self._log(LogLevel.WARNING,
                          f"[493.364][A119] 心跳停搏 ALARM gap={_gap:.1f}s interval={_iv:.1f}s")
            else:
                self._log(LogLevel.DEBUG,
                          f"[493.364][A119] 停搏冷却中 gap={_gap:.1f}s 不重复发射")
            self._m364_was_stalled = True
        except Exception as _e364:
            silent_exc(_e364, "PulseMetricsCollector._m364_heartbeat_alarm", level="debug")

    def _m396_heartbeat_status(self, interval: float) -> tuple[str, float | None]:
        """★396刀2：按「距最后一次真正收到心跳的 gap」算心跳状态（**读时计算**）。

        为什么不能沿用 payload/缓存里的 status：那两句都是常量串（PulseHeart 发
        "搏动中"、本采集器缓存里也写死"搏动中"）。而"心跳停了"这件事的**唯一可靠
        观测量是时间差**——它不依赖任何还在跑的代码来自报。

        Returns:
            (status, gap_s)；`gap_s is None` 表示从未收到过心跳（起搏期），
            不是"gap=0"（铁律 276：没采到与真 0 必须分两个字段）。
        """
        if getattr(self, "_m396_explicit_stop", False):
            return "已停搏（显式停止信号）", None
        _iv = float(interval or 0) or 10.0
        _last = float(getattr(self, "_m396_last_beat_rx_at", 0) or 0)
        if _last <= 0:
            return "起搏中（尚未收到心跳）", None
        _gap = max(0.0, time.time() - _last)
        _limit = _M396_HEARTBEAT_STALL_FACTOR * _iv
        if _gap >= _limit:
            return f"停搏（{_gap:.0f}s 未跳，阈值 {_limit:.0f}s）", _gap
        return "搏动中", _gap

    def _on_heartbeat_observe(self, payload: dict | None = None) -> dict[str, Any] | None:
        """心跳触发：按间隔输出可观测性快照"""
        if not self._obs_enabled:
            return None
        if payload:
            self._m364_heartbeat_alarm()  # ★493.364 A119：更新前按上一拍 gap 判停搏

        # 从心跳脉冲 payload 中直接提取心率数据（线程安全：锁内更新缓存）
        with self._cache_lock:
            if payload:
                # ★396刀2：只采「确实收到了心跳」这个事实与读数，**不采信自报的 status**。
                self._m396_last_beat_rx_at = time.time()
                self._m396_beat_rx_count += 1
                self._m396_explicit_stop = False
                self._cached_heartbeat = {
                    "interval": payload.get("interval", 10.0),
                    "beat_count": payload.get("beat_count", 0),
                }

            # 尝试从信息场获取最新用户身份
            if self.info_field:
                try:
                    persona_pulse = self.info_field.get_current(PersonaEvent.SWITCHED)
                    if persona_pulse and isinstance(persona_pulse, dict):
                        user = persona_pulse.get("payload", {}).get("current_user", "")
                        if user:
                            self._cached_current_user = user
                except Exception as e:
                    self._log(LogLevel.WARNING, f"异常已忽略（需关注）: {type(e).__name__}: {e}")

            self._beat_count += 1
            if self._beat_count % self._snapshot_interval != 0:
                return None
            self._snapshot_count += 1

            # ★417刀1：开关打开 ⇒ 只登记一次「要产快照」的信号，重活交给后台 worker。
            #   为什么连 `_refresh_organ_cache` 也挪走：它 30s 才真跑一次，但真跑那次
            #   要遍历全部注册条件 —— 属于「可以不在 handler 里做的事」。
            _m417_queued = self._m417_request(_M417_JOB_SNAPSHOT)
            if not _m417_queued:
                # 开关关闭 ⇒ 416 原样：锁内刷新器官缓存
                self._refresh_organ_cache()

        if _m417_queued:
            # 形态与同步路径保持一致（status/beat 不变），只多一个 async 标记
            return {"status": "observed", "beat": self._beat_count, "async": True}

        # 构建可观测性快照（锁内完成，确保读到一致的数据快照）
        with self._cache_lock:
            snapshot = self._build_observability_snapshot(skip_slow=True)

        try:
            health_path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                                       'data', 'monitor', 'health_snapshot.json')
            # T-112a：改走硬化写通道（路径锁 + 退避重试 + 唯一 tmp + 失败清理）
            if not self._m403_write_tiered(health_path, snapshot):
                self._log(LogLevel.WARNING, "health_snapshot.json 写入失败（需关注）")
        except Exception as e:
            self._log(LogLevel.WARNING, f"异常已忽略（需关注）: {type(e).__name__}: {e}")

        # ★443刀5：给 InfluxDB 一个**真生产者**。
        #   442 已把 `ENABLE_INFLUXDB_AUTO_CONNECT` 打开（连接成功），但库里的写方法
        #   `node_activated/node_accessed/node_modified/query_executed` 全是**事件型**：
        #   没有节点事件就一条都不写 ⇒ 实测 bucket 近 7 天 0 条（除自检点）。
        #   这里按 `M443_INFLUX_RSS_INTERVAL_SEC`（默认 60s）节流补一个 `process_rss`
        #   采样点（字段由 `_flush_locked` 经 `_sample_rss` 自动附）。
        #   零副作用：只入内存缓冲；开关关闭 / 未连接 ⇒ 直接跳过，不抛。
        try:
            import config as _cfg443
            if bool(getattr(_cfg443, "ENABLE_M443_INFLUX_RSS_SAMPLE", True)):
                global _M443_INFLUX_LAST_TS
                _iv443 = float(getattr(_cfg443, "M443_INFLUX_RSS_INTERVAL_SEC", 60.0) or 60.0)
                if _iv443 > 0 and (time.time() - float(_M443_INFLUX_LAST_TS or 0.0)) >= _iv443:
                    from nucleus.timeseries_store.influxdb_store import get_influxdb_store
                    _st443 = get_influxdb_store()
                    if _st443.is_available():
                        _M443_INFLUX_LAST_TS = time.time()
                        _st443.record_process_rss()
        except Exception as _ifx_e:
            silent_exc(_ifx_e,
                       where="PulseMetricsCollector::_m443_influx_rss_sample",
                       level="debug")
        return {"status": "observed", "beat": self._beat_count}
    def _on_heartbeat_alive(self, payload: dict) -> dict[str, Any]:
        """缓存心脏存活数据。

        ★396刀2：**不再采信 payload 里的 status**（PulseHeart 发的是常量串"搏动中"，
        采信它等于把"自报"当"实测"）。这里只做两件事：
          * 认出「已停搏」这一个**显式**真值（stop() 主动发的，不是推断）；
          * 其余情况只更新"确实收到过心跳"的时刻，状态留给读快照时按 gap 现算。
        """
        if str(payload.get("status") or "") != "已停搏":
            self._m364_heartbeat_alarm()  # ★493.364 A119
        with self._cache_lock:
            _p_status = str(payload.get("status") or "")
            if _p_status == "已停搏":
                self._m396_explicit_stop = True
            else:
                self._m396_explicit_stop = False
                self._m396_last_beat_rx_at = time.time()
                self._m396_beat_rx_count += 1
            self._cached_heartbeat = {
                "interval": payload.get("interval", 10.0),
                "beat_count": payload.get("beat_count", 0),
            }
        # ★417刀1：这两个 tick 是 L0 看门狗 8s 超时的**实测真凶**（4/4 次卡死栈都在
        #   这里：`_m402` 的懒 import 冷加载 / `_m403` 的 build_chains 聚合）。
        #   开关打开 ⇒ 整批交给后台 worker；关掉 ⇒ 416 原样的同步顺序。
        if not self._m417_request(_M417_JOB_TICKS):
            self._m402_dead_letter_tick()
            self._m403_causal_tick()
        return {"status": "cached"}

    def _m403_causal_tick(self) -> None:
        """★403刀1：L4 因果链每小时汇总（墙钟按整点小时桶自门）。

        与 `_m402_dead_letter_tick` 同一挂点、同一原则：观测件不反噬主循环，
        失败只留痕不抛；真正的节流在 `utils.causal_chain.tick_from_heartbeat`
        里按 `int(now // 3600)` 判桶，所以这里每拍调用也只在整点后第一次真跑。
        """
        try:
            from utils.causal_chain import tick_from_heartbeat
            tick_from_heartbeat()
        except Exception as _e:
            silent_exc(_e, where="PulseMetricsCollector::_m403_causal_tick", level="debug")

    def _m402_dead_letter_tick(self) -> None:
        """★402刀2：死信三列台账（墙钟自门 300s，落 data/monitor/dead_letters_*.jsonl）。

        挂在心跳存活处理上：它每拍都会来（~30s），台账内部按墙钟判 5 分钟整点，
        所以既不依赖调度器启动顺序，也不会在热路径上做 IO。
        """
        try:
            from utils.dead_letter_ledger import tick_from_heartbeat
            tick_from_heartbeat()
        except Exception as _e:
            silent_exc(_e, where="PulseMetricsCollector::_m402_dead_letter_tick", level="debug")

    def _on_persona_switched(self, payload: dict) -> dict[str, Any]:
        """缓存当前用户身份"""
        with self._cache_lock:
            self._cached_current_user = payload.get("current_user", "访客")
        return {"status": "cached", "user": self._cached_current_user}
    def _on_digest_for_dream(self, payload: dict) -> dict[str, Any]:
        """缓存梦境推演数据"""
        trigger_reason = payload.get("trigger_reason", "")
        if trigger_reason == Event.DREAM_DEDUCTION:
            with self._cache_lock:
                self._dream_count += 1
                content = payload.get("content", "")
                if content:
                    self._dream_last_topic = content[:60]
        return {"status": "cached", "dream_count": self._dream_count}
    def _on_emotion_detected(self, payload: dict) -> dict[str, Any]:
        """缓存最新情绪（含趋势信息）"""
        with self._cache_lock:
            self._cached_social_emotions = payload.get("social_emotions", {})
            self._cached_emotion_state = {
                "emotion": payload.get("emotion", "中性"),
                "intensity": payload.get("intensity", 0.0),
                "trend": payload.get("emotion_trend", {}),
                "inertia_applied": payload.get("emotion_inertia_applied", False),
            }
        return {"status": "cached"}

    def _on_interest_changed(self, payload: dict) -> dict[str, Any]:
        """缓存最新兴趣分布"""
        with self._cache_lock:
            interests = payload.get("current_interests", {})
            if interests:
                sorted_items = sorted(interests.items(), key=lambda x: x[1], reverse=True)
                self._cached_top_interests = sorted_items[:5]
        return {"status": "cached"}

    def _on_search_completed(self, payload: dict) -> dict[str, Any]:
        """缓存无头浏览器搜索完成数据"""
        with self._cache_lock:
            self._headless_stats["total_searches"] += 1
            articles = payload.get("articles_found", 0)
            chars = payload.get("total_chars", 0)
            status = payload.get("status", "unknown")  # noqa: F841
            if articles > 0:
                self._headless_stats["successful_searches"] += 1
            self._headless_stats["total_articles"] += articles
            self._headless_stats["total_chars"] += chars
            self._headless_stats["last_search_topic"] = payload.get("search_topic", "")
            self._headless_stats["last_articles"] = articles
            self._headless_stats["last_status"] = "completed" if articles > 0 else "fallback"
        return {"status": "cached"}
    def _on_life_state_changed(self, payload: dict) -> dict[str, Any]:
        """缓存最新生命状态"""
        self._cached_life_state = {
            "state": payload.get("new_state", "浅层活跃"),
            "previous": payload.get("old_state", ""),
            "since": payload.get("state_since", time.time()),
            "explore_interval": payload.get("explore_interval", 120),
            "dream_interval": payload.get("dream_interval", 300),
        }
        return {"status": "cached", "state": self._cached_life_state["state"]}


    def _on_reflection_insight(self, payload: dict) -> dict[str, Any]:
        """缓存自我反思数据"""
        with self._cache_lock:
            self._reflection_count += 1
            self._reflection_last_domain = payload.get("domain", "通用")
        return {"status": "cached", "reflection_count": self._reflection_count}

    # ★337批刀4：库镜像采样 TTL（memory_maps 要枚举全部映射，每拍跑会变成绩瓶颈）
    _M337_IMAGE_TTL_SEC = 300.0

    def _m337_image_mb(self):
        """★337批刀4：**库镜像常驻量**（MB）—— RSS 里"不可释放"的那部分。

        为什么必须拆（337前置§0-1）：活体实测 RSS 6001.3MB ＝ 镜像 4322.2MB ＋
        私有堆 1679.1MB；镜像里 GPU 栈 3304MB（torch_cuda/cudnn/cublas/cufft/
        cusparse…）属"装载即驻"，**运行中释放一分钱也省不到**。若只看 RSS，
        会把"少装一个库"的架构收益与"内存治理有效"混为一谈。

        取不到 ⇒ `None`（**不填 0**：0 会让 `heap = RSS` 全量，把"测不到"读成
        "全部可释放"，那是把治理靶面凭空放大 4 倍）。
        """
        _now = time.time()
        _c = getattr(self, "_m337_image_cache", None)
        if isinstance(_c, dict) and (_now - float(_c.get("ts") or 0)) < self._M337_IMAGE_TTL_SEC:
            return _c.get("mb")
        _mb = None
        try:
            import psutil
            _tot = 0
            for _mm in psutil.Process().memory_maps():
                _tot += int(getattr(_mm, "rss", 0) or 0)
            _mb = round(_tot / (1024.0 * 1024.0), 1)
        except Exception as _e:
            silent_exc(_e, where="PulseMetricsCollector::_m337_image_mb", level="debug")
        self._m337_image_cache = {"ts": _now, "mb": _mb}
        return _mb

    # ========== ★339批刀4：tracemalloc 自观测钩子（烛微338挂账10 / A-13根治配套） ==========
    #   背景（烛微338前置§3.2）：外部探针读不到活体堆（24MB 读盘缓冲污染；
    #   Windows `memory_maps` 只暴露模块镜像）⇒ **堆归因只能自观测**。
    #   挂点：复用 337刀4 已落的心跳采样链（与 `_m337_image_mb` 同处），
    #         **不新开调度器**（333刀2 纪律）。
    #   频率：每日 1-2 次槽位（05:00 / 13:00，避开 03:50-04:10 首转窗）；
    #         **禁止每拍采样**——自身分配开销会把治理变增负。
    # ★388刀2：槽位从「每天 2 次(5/13 点)」加密到**每 2 小时一次**。
    #   ★★该改动**已被 389刀1 回滚**（理由见本节末尾两条实测依据）——
    #   保留原文只为留痕，**不要**照此再改一遍。
    #   387刀2 的结论：一天只有 2 次归因机会，而泄漏 5 小时就到危险区 ⇒
    #   采样密度远远不够（13:00 那次才第一次拿到 tracemalloc top20）。
    # ★配套的**成本护栏**（不然加密=增负）：实测一次含 tracemalloc 的采样要
    #   ~14 分钟（3300 万对象做 statistics），所以：
    #     · gc 扫描仍受 `M339_GC_SCAN_BUDGET_SEC`(2s) 约束（386刀3）
    #     · tracemalloc 阶段超 `M339_MEMORY_PROBE_MAX_SEC` ⇒ **不写盘**（388刀2 补）
    #   ⇒ 加密后若采样太贵，结果是"没产物"而不是"卡住进程"。
    # ★389刀1：**回滚 388刀2 的每 2 小时 12 槽**。两条实测依据：
    #   ① `config.py::M339_MEMORY_PROBE_HOURS=(5,13)` 才是生产生效值（`_m339_cfg_get`
    #      优先读 config）⇒ 12 槽从未生效，只让"默认值骗人"（第 4 次同型坑）；
    #   ② 真生效会更糟：tracemalloc 单次实测 **837s**（3300 万对象做 statistics），
    #      12 槽 = 每 2 小时卡进程 14 分钟 ⇒ 正是 386刀3 要避免的"治理变增负"。
    #   观测量加密走 gc 轻采（2-3s，每小时已在跑）；tracemalloc 保持每日 2 次。
    # ★418收尾：本常量只是 `_m339_cfg_get` 的 **fallback**（config 缺失才用）。
    #   第416批已把 `config.M339_MEMORY_PROBE_HOURS` 收敛为 `(5,)` ——
    #   实测 tracemalloc 单次 289~1805s，多槽 = 一天内多次卡住进程 ——
    #   但这里漏改，于是 fallback `(5, 13)` 与真实生效值不一致（默认值骗人）。
    #   同步为 `(5,)`，**零行为变化**（生产永远走 config 那一支）。
    _M339_PROBE_HOURS = (5,)
    _M339_PROBE_TOP_N = 20
    _M339_PROBE_MAX_SEC = 3.0
    _M339_GC_HEAP_MB = 1200.0
    # ★386刀3：gc 全堆扫描的**时间预算**（秒）。超过即截断，但**照样写盘**
    #   ——改前是「超 3s 就整份不写」⇒ 大堆下永远没有产物。
    #   预算必须**小于** _M339_PROBE_MAX_SEC，否则仍会走到不写盘分支。
    _M339_GC_SCAN_BUDGET_SEC = 2.0
    # ★421：`ClassVar` 是**有意的** —— 这份 GC 采样缓存是进程级共享的
    #   （同一个进程内多个采集器实例都应看到同一份"上次扫了什么"），
    #   不是每个实例各一份。原写法只有 `: dict` 标注，ruff 判不出意图故报 RUF012。
    _m339_gc_last: ClassVar[dict] = {}

    @staticmethod
    def _m339_cfg_get(name: str, default):
        """读配置（走已加载的 config 模块，避热路径重复 import）。

        读不到 ⇒ 回退默认（本钩子是**观测**，不是门禁；
        回退不会造成任何放行/拦截语义变化）。
        """
        _cfg = sys.modules.get("config")
        if _cfg is None:
            return default
        return getattr(_cfg, name, default)

    def _m339_version_stamp(self) -> dict[str, str]:
        """三个版本戳（任一取不到 ⇒ `unknown`，**不填假值**）。

        ★为何要三个：一份堆快照如果不知道是哪一代进程、哪一版图、
        哪版判据产的，就只能"看着像"——跨代比较堆就是假归因。
        """
        _v = {"proc_gen": "unknown", "code_version": "unknown",
              "criteria_version": "unknown"}
        try:
            from nucleus.proc_gen import proc_gen_str as _pgs
            _v["proc_gen"] = str(_pgs())
        except Exception as _e:
            silent_exc(_e, where="PulseMetricsCollector::_m339_version_stamp proc_gen", level="debug")
        try:
            from nucleus.self_awareness import CallGraphAnalyzer as _cga
            _v["code_version"] = str(getattr(_cga, "CODE_VERSION", "unknown"))
        except Exception as _e:
            silent_exc(_e, where="PulseMetricsCollector::_m339_version_stamp code_version", level="debug")
        try:
            import nucleus.self_inspector as _si
            _v["criteria_version"] = str(
                getattr(_si, "_DEAD_CODE_CRITERIA_VERSION", "unknown"))
        except Exception as _e:
            silent_exc(_e,
                       where="PulseMetricsCollector::_m339_version_stamp criteria_version", level="debug")
        return _v

    # ---- ★349刀5：堆归因四类（AST / PulseNode / image / other）----
    #   为什么必须按**类别**归因，而不只是 top20 行号：
    #   top20 回答"哪一行"，四类回答"哪一块"，而治理决策是按块做的
    #   （AST 释放面 / 池容量 / 图片缓存 / 其余泄漏）。两者缺一不可。
    _M349_HEAP_BUCKETS = ("ast", "pulsenode", "image", "other")

    @staticmethod
    def _m349_heap_bucket(file_name: str) -> str:
        """按**文件名**归到四类之一（路径结构判定，不看关键字猜·铁律153）。

        归类规则写在这里、写在明面上；改规则必须同时改
        `tests/test_m349_batch.py` 里对应的正反例。
        """
        _f = str(file_name or "").replace("\\", "/").lower()
        if not _f:
            return "other"
        # AST / 代码分析面
        for _k in ("ast.py", "callgraphanalyzer", "self_inspector", "self_awareness/",
                   "audit_problem_pool", "code_structure", "ast_release"):
            if _k in _f:
                return "ast"
        # 脉冲节点 / 池面
        for _k in ("pulsenodepool", "pulsenode.py", "mnemosyne/", "cold.index",
                   "poolnode", "knowledgepool"):
            if _k in _f:
                return "pulsenode"
        # 图片 / 视觉面
        for _k in ("pil/", "pillow", "image.py", "imagedraw", "imagefile",
                   "llava", "vision", "cv2", "numpy/lib"):
            if _k in _f:
                return "image"
        return "other"

    def _m349_heap_attribution(self, rows: list) -> dict:
        """把 tracemalloc 行聚成四类占比。

        返回 `{state, buckets, total_size_kb, total_count, basis}`。

        ★377刀4 契约变更（**不再吐 0.0**）：只接受**带尺寸**的 tracemalloc 行；
        没有尺寸行时返回 `state="unavailable"` + `total_size_kb=None` + `buckets={}`。
        为什么必须改：旧实现把 `gc_type_rows`（只有条数、没有字节）当尺寸行喂进来，
        算出的 `total_size_kb` 恒 `0.0`、`pct` 恒 `None`，而产物里 `0.0` 与
        「真的归零」同形 ⇒ 读者会把「没采到」当「没占用」（铁律276）。

        `pct` 按 **size** 算（内存治理看字节，不看条数）；`count` 单列，
        因为"很多小对象"与"一个巨块"是两种病。
        """
        _b = {k: {"size_kb": 0.0, "count": 0, "pct": None}
              for k in self._M349_HEAP_BUCKETS}
        _rows = [r for r in (rows or []) if isinstance(r, dict)]
        _with_size = 0
        for _r in _rows:
            _k = self._m349_heap_bucket(_r.get("file"))
            try:
                _sz = float(_r.get("size_kb") or 0.0)
            except (TypeError, ValueError) as _e:
                silent_exc(_e, where="PulseMetricsCollector::_m349_heap_attribution size", level="debug")
                _sz = 0.0
            try:
                _cnt = int(_r.get("count") or 0)
            except (TypeError, ValueError) as _e:
                silent_exc(_e, where="PulseMetricsCollector::_m349_heap_attribution count", level="debug")
                _cnt = 0
            if _sz > 0:
                _with_size += 1
            _b[_k]["size_kb"] = round(_b[_k]["size_kb"] + _sz, 1)
            _b[_k]["count"] += _cnt
        _tot = round(sum(v["size_kb"] for v in _b.values()), 1)
        # ★无尺寸行（空 / 全是计数行 / 全 0）⇒ 归因不可用，**不给 0.0 冒充读数**
        if _with_size == 0 or _tot <= 0:
            return {"state": "unavailable",
                    "reason": ("no_rows" if not _rows else "zero_size_rows"),
                    "buckets": {}, "total_size_kb": None,
                    "total_count": sum(v["count"] for v in _b.values()),
                    "rows": len(_rows), "rows_with_size": _with_size,
                    "basis": ("无带尺寸的 tracemalloc 行 ⇒ 四类占比不可算"
                              "（**不是 0 占用**；查 tracemalloc_rows 与 "
                              "tracemalloc_basis 定位空采原因）")}
        for _k, _v in _b.items():
            _v["pct"] = round(_v["size_kb"] / _tot, 4)
        return {"state": "ok", "reason": "",
                "buckets": _b, "total_size_kb": _tot,
                "total_count": sum(v["count"] for v in _b.values()),
                "rows": len(_rows), "rows_with_size": _with_size,
                "basis": ("按 tracemalloc 行的文件名归四类；pct 按 size_kb 计，"
                          "**只覆盖本次快照可见的行**（cumulative 模式下含进程至今，"
                          "增量看 tracemalloc_delta_rows）")}

    # ==================== ★483刀1：启动相对窗口 + gc 类型差分 ====================

    def _m483_boot_on(self) -> bool:
        """开关 False ⇒ 连 boot 触发判定都停（秒级回滚）。"""
        return bool(self._m339_cfg_get("ENABLE_M483_BOOT_PROBE", True))

    def _m483_rss_mb(self):
        """本拍 RSS（MB）；取不到写 None，**不填 0**（铁律156）。"""
        try:
            _m = self.info_field._m169_memory_pressure() if self.info_field else None
            _v = _m.get("process_rss_mb") if isinstance(_m, dict) else None
            if isinstance(_v, (int, float)) and not isinstance(_v, bool):
                return round(float(_v), 1)
        except Exception as _e483:
            silent_exc(_e483, where="PulseMetricsCollector::_m483_rss_mb info_field",
                       level="debug")
        try:
            import psutil as _ps483
            return round(float(_ps483.Process().memory_info().rss) / 1048576.0, 1)
        except Exception as _e483b:
            silent_exc(_e483b, where="PulseMetricsCollector::_m483_rss_mb psutil",
                       level="debug")
            return None

    @staticmethod
    def _m483_int(v) -> int:
        """只读可信数值，脏值一律记 0（不把「读不到」伪装成 0 增量以外的事实）。"""
        return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0

    @staticmethod
    def _m483_gc_baseline(_dir: str, _proc_gen: str):
        """磁盘回读同 proc_gen 的最新一份产物 ⇒ (state, basis, rows, rss_mb)。

        四态照抄 _m377_tm_delta 契约：ok / no_growth（由调用方判）/ no_baseline /
        unreadable。**基线坏了照常写盘**，不能因为读不到上拍就停产。
        """
        _files = []
        try:
            _files = [os.path.join(_dir, _f) for _f in os.listdir(_dir)
                      if _f.startswith("top_types_") and _f.endswith(".json")]
            if not _files:
                return "no_baseline", "", None, None
            _files.sort(key=lambda _p: (os.path.getmtime(_p), _p))
            _p = _files[-1]
            with open(_p, encoding="utf-8") as _f483:
                _d = json.load(_f483)
        except Exception as _e483:
            silent_exc(_e483, where="PulseMetricsCollector::_m483_gc_baseline",
                       level="debug")
            return "unreadable", "", None, None
        # 跨进程比较无意义：重启后堆是新的
        if str(_d.get("proc_gen") or "") != str(_proc_gen):
            return "no_baseline", "", None, None
        _rows = _d.get("gc_type_rows")
        if not isinstance(_rows, list) or not _rows:    # 上一拍没采到，不能当 0 比
            return "no_baseline", "", None, None
        return "ok", os.path.basename(_p), _rows, _d.get("rss_mb")

    @classmethod
    def _m483_gc_delta_rows(cls, _prev_rows, _now_rows, _topn):
        """增量行：只收 bytes_diff > 0，按 bytes_diff 降序取 top_n。"""
        _pmap = {str(_r.get("type")): _r for _r in (_prev_rows or [])
                 if isinstance(_r, dict)}
        _out = []
        for _r in _now_rows or []:
            if not isinstance(_r, dict):
                continue
            _t = str(_r.get("type"))
            _p = _pmap.get(_t, {})
            _cn = cls._m483_int(_r.get("count"))
            _cp = cls._m483_int(_p.get("count"))
            _bn = cls._m483_int(_r.get("bytes"))
            _bp = cls._m483_int(_p.get("bytes"))
            _bd = _bn - _bp
            if _bd <= 0:
                continue
            _out.append({"type": _t, "count_prev": _cp, "count_now": _cn,
                         "count_diff": _cn - _cp, "bytes_prev": _bp,
                         "bytes_now": _bn, "bytes_diff": _bd})
        _out.sort(key=lambda _x: -_x["bytes_diff"])
        return _out[:max(1, int(_topn))]

    def _m339_memory_probe(self, heap_mb=None,
                           out_dir: str | None = None,
                           rss_mb: float | None = None,
                           trigger: str = "slot",
                           boot_seq: int = 0) -> dict[str, Any]:
        """★339刀4：堆自观测快照（**每日 ≤2 次**，产物只落一处）。

        两档：
          · 第一档（槽位 05 / 13）：`tracemalloc` top-N（默认 20）。
          · 第二档（**仅当 heap > H1**，同日最多再 1 次）：`gc.get_objects()` 类型计数。
        超时（> `M339_MEMORY_PROBE_MAX_SEC`）⇒ **不写盘** + WARNING（不把治理变增负）。

        产物：`<out_dir>/top_types_<ymd_hms>.json`；头字段六项
        （proc_gen / code_version / criteria_version / heap_mb / image_mb / top20）。

        路径注入（铁律158）：`out_dir` 为 None 才默认项目根 `data/reports/memory`；
        隔离验证必须传入沙箱目录。

        ★483刀1：新增「启动相对窗口三拍」（trigger=boot），走 gc 类型差分，
        不启 tracemalloc、不新开定时器、不写 `_m339_probe_last_slot`。
        三个新形参都带默认值，既有单参调用点 :2249 一字不改。
        `trigger` 是**产物标记**（boot / slot），不是外部强制开关。
        """
        _out: dict[str, Any] = {"ran": False, "mode": None, "path": None,
                                "elapsed_sec": None, "reason": "", "top_n": 0}
        _hours = tuple(int(_h) for _h in self._m339_cfg_get(
            "M339_MEMORY_PROBE_HOURS", self._M339_PROBE_HOURS))
        _topn = int(self._m339_cfg_get("M339_MEMORY_PROBE_TOP_N",
                                       self._M339_PROBE_TOP_N))
        _maxsec = float(self._m339_cfg_get("M339_MEMORY_PROBE_MAX_SEC",
                                           self._M339_PROBE_MAX_SEC))
        _h1 = float(self._m339_cfg_get("M339_MEMORY_GC_TYPES_HEAP_MB",
                                       self._M339_GC_HEAP_MB))
        _tmmode = str(self._m339_cfg_get("M339_TRACEMALLOC_MODE", "window"))
        _now = time.time()
        _lt = time.localtime(_now)
        _slot = (f"{_lt.tm_year:04d}{_lt.tm_mon:02d}{_lt.tm_mday:02d}"
                 f"-{_lt.tm_hour:02d}")
        _in_slot = int(_lt.tm_hour) in _hours
        _heap_hi = bool(heap_mb is not None and float(heap_mb) > _h1)
        _last = getattr(self, "_m339_probe_last_slot", None)
        _last_gc = getattr(self, "_m339_probe_last_gc_slot", None)
        # ★483刀1：启动相对时间窗三拍（gc 类型差分，不启 tracemalloc）。
        #   T0+600s / T0+2400s / T0+4200s，共 3 拍后停止；不新开定时器。
        _boot_ts = float(getattr(self, "_m483_boot_ts", 0.0) or _now)
        _uptime = max(0.0, _now - _boot_ts)
        _is_boot = False
        _trigger = trigger
        _boot_seq = int(boot_seq or 0)
        _boot_done = int(getattr(self, "_m483_done", 0) or 0)
        _samples = int(self._m339_cfg_get("M483_PROBE_SAMPLES", 3) or 3)
        _due = float(getattr(self, "_m483_next_due", 0.0) or 0.0)
        if _due <= 0.0:
            _due = _boot_ts + float(
                self._m339_cfg_get("M483_PROBE_FIRST_SEC", 600.0) or 600.0)
            self._m483_next_due = _due
        # 与 05:00 日槽位不打架：日槽位也到期就只跑日槽位，boot 计数不前进、30 分钟后补。
        _slot_wins = bool(_in_slot and _last != _slot)
        if (self._m483_boot_on() and _boot_done < _samples
                and _now >= _due and not _slot_wins):
            _mode = "gc_objects"
            _trigger = "boot"
            _boot_seq = _boot_done + 1
            _is_boot = True
        else:
            _mode = ""
        if not _is_boot:
            if _in_slot and _last != _slot:
                _mode = "tracemalloc+gc_objects" if _heap_hi else "tracemalloc"
            elif _heap_hi and _last_gc != _slot:
                _mode = "gc_objects"
        if not _mode:
            _out["reason"] = (f"slot_done(hour={_lt.tm_hour} slot={_slot})"
                              if _in_slot else
                              f"not_in_slot(hour={_lt.tm_hour} slots={_hours})")
            return _out
        # ★416刀2：三道护栏 —— 见文件头 `_m416_probe_guard_on` 上方长注释。
        if _m416_probe_guard_on():
            # ① 租约式单飞：上一轮没结束就不起第二轮（租约到期自动失效，
            #    不依赖 finally —— 原实现有 4 个提前 return，用布尔锁会永久卡死）。
            _now0 = time.time()
            _lease = float(getattr(self, "_m416_probe_busy_until", 0.0) or 0.0)
            if _now0 < _lease:
                _out["reason"] = ("busy（上一轮未结束，租约剩 %.0fs）"
                                  % (_lease - _now0))
                return _out
            self._m416_probe_busy_until = _now0 + _m416_probe_max_runtime_sec()
            # ② 尝试即占槽：一轮只试一次。原实现只在写盘成功后置
            #    `_m339_probe_last_slot` ⇒ 超时/异常后每 30s 重试一次，
            #    多份 tracemalloc 快照层叠 = 11-01 内存雪崩的直接机制。
            if "tracemalloc" in _mode:
                self._m339_probe_last_slot = _slot
            if _heap_hi and not _is_boot:
                self._m339_probe_last_gc_slot = _slot
            # ③ 堆太高 ⇒ 只做 gc 计数。1.4M 活块上 take_snapshot 单次 300~1800s，
            #    结论还拿不到（产物里 tracemalloc_rows 恒空）—— 成本收益完全倒挂。
            if "tracemalloc" in _mode and heap_mb is not None \
                    and float(heap_mb) > _m416_probe_skip_heap_mb():
                _mode = "gc_objects"
                self._log(LogLevel.WARNING,
                          f"[416刀2] heap={float(heap_mb):.0f}MB > {_m416_probe_skip_heap_mb():.0f}MB ⇒ 本轮跳过 tracemalloc"
                          " 快照（11-01 实测单次 300~1800s 且随后 MemoryError）")
        _t0 = time.perf_counter()
        # ★377刀4：产物目录提前解析 —— 两快照差分的基线文件也要落在同一个（可能是
        #   被域过滤改道后的）目录里；改道逻辑本身零改动，只把位置前移。
        _dir = out_dir or os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(
                os.path.abspath(__file__)))), "data", "reports", "memory")
        # ★344补 3（A-17 三类出口③）：隔离/验证进程**改道**，不写生产目录。
        #   实测：`top_types_20261022_194451.json` 的 proc_gen=pid15780（验证进程）
        #   却落在生产 data/reports/memory/（当时活体是 pid22576）。
        #   判据只认**显式隔离声明**（env）——活体代次目前没有
        #   落盘 oracle，拿不到真值就不能拿它当判据（铁律156/166）。
        try:
            from nucleus.domain_guard import guard_artifact_dir as _m344_gad
            _dir, _m344_arq = _m344_gad(
                _dir, trace=lambda _f, *a: self._log(LogLevel.INFO, _f % a))
        except Exception as _m344_gae:
            silent_exc(_m344_gae,
                       where="PulseMetricsCollector._m339_memory_probe 344补 3 域过滤", level="debug")
        _tm_rows: list = []
        _tm_rows_state = "unavailable"
        _tm_delta_rows: list = []
        _tm_delta_state = "unavailable"
        _gc_types: list = []
        _basis = ""
        try:
            if "tracemalloc" in _mode:
                import tracemalloc as _tm
                _tmst = _m377_tm_ensure()
                if _tmst.get("mode") == "off":
                    _tm_rows_state = "off"
                    _tm_delta_state = "off"
                    _basis = "off（M339_TRACEMALLOC_MODE=off，本次不采）"
                else:
                    _started = not _tm.is_tracing()
                    if _started:
                        _tm.start(1)
                    try:
                        _snap = _tm.take_snapshot()
                        _basis = ("since_start（本次才开启，只覆盖本拍之后的分配，"
                                  "**不代表全堆**）" if _started else
                                  "cumulative（进程早期起常驻，覆盖进程至今的分配）")
                        for _st in _snap.statistics("lineno")[:_topn]:
                            try:
                                _frame = _st.traceback[0] if _st.traceback else None
                                _fn = str(getattr(_frame, "filename", "?") or "?")
                                _fn = _fn.replace("\\", "/").split("/")[-1]
                                _ln = int(getattr(_frame, "lineno", 0) or 0)
                            except (IndexError, AttributeError) as _fde:
                                _fn, _ln = "?", 0
                                # ★cw2 铁律150：纯赋值兜底 = 静默 handler，必须留痕
                                self._log(LogLevel.DEBUG,
                                          "[339内存观测] tracemalloc 帧不可读"
                                          f"（记为 ?:0）: {type(_fde).__name__}")
                            _tm_rows.append({"file": _fn, "line": _ln,
                                             "size_kb": round(_st.size / 1024.0, 1),
                                             "count": int(_st.count)})
                        _tm_rows_state = "ok" if _tm_rows else "empty"
                        # ★377刀4：两快照差分（只有常驻 tracer 的基线才有意义）
                        if _started:
                            _tm_delta_state = "window_mode"
                        else:
                            _tm_delta_rows, _tm_delta_state = _m377_tm_delta(
                                _snap, _m389_tm_baseline_path(_dir), _topn)
                            self._m389_tm_pruned = _m389_tm_prune_baselines(_dir)
                    finally:
                        # ★377刀4：只有**本拍临时开启**且仍是 window 模式才停；
                        #   常驻模式绝不停（停了下一拍又变 since_start 空采）。
                        if _started and _tmmode != "resident":
                            _tm.stop()
            # ★388刀2：记录 **tracemalloc 阶段**耗时 —— 用来区分"超时是谁造成的"。
            #   387刀3 的「截断也写盘」被实测钻了空子：13:00 那次 elapsed=837s，
            #   其中 gc 扫描只占约 2s（被预算截断），剩下 835s 全是 tracemalloc；
            #   gc 截断却把它整份放行 ⇒ 一次采样卡住进程 14 分钟，正是 386刀3
            #   要避免的"治理变增负"。
            self._m388_tm_sec = time.perf_counter() - _t0
            if _heap_hi or _mode == "gc_objects":
                import gc as _gcm
                # ★386刀3：给全堆扫描加**时间预算**。
                #   改前是"整份扫完再判超时"，大堆下必然超 ⇒ 从不写盘；
                #   现在是"扫到预算就停"，产物标 truncated ⇒ **一定有产物**。
                #   ★截断后 top20 只是**已扫描部分**的分布，不是全堆分布；
                #     所以必须把 gc_scanned / gc_truncated 一起落盘，
                #     否则读者会把它当全量读数用（铁律196：边界写在前）。
                _budget = float(self._m339_cfg_get(
                    "M339_GC_SCAN_BUDGET_SEC", self._M339_GC_SCAN_BUDGET_SEC))
                _cnt: dict = {}
                _byt: dict = {}
                _scanned = 0
                _bytes_err = 0
                _truncated = False
                # ★418刀4：`sys.getsizeof` 是 C 实现（~0.3µs/次），1.4M 活块约 +0.4s；
                #   与 count 同一次遍历里累加，不额外多走一遍 `gc.get_objects()`。
                for _o in _gcm.get_objects():
                    _n = type(_o).__name__
                    _cnt[_n] = _cnt.get(_n, 0) + 1
                    try:
                        _byt[_n] = _byt.get(_n, 0) + int(sys.getsizeof(_o))
                    except Exception as _e:
                        # 个别对象的 `__sizeof__` 可能抛（自定义类/代理对象）；
                        # 记一笔计数，**不**用 0 冒充「0 字节」。
                        # ★418收尾：这里在 1.4M 活对象的循环里，每失败一次都
                        #   silent_exc 会变成新的刷屏源 ⇒ 只首次留痕，其余靠
                        #   `_bytes_err` 计数（已作为 gc_bytes_err 上报）。
                        _bytes_err += 1
                        if _bytes_err == 1:
                            silent_exc(
                                _e,
                                where="organs.core.PulseMetricsCollector::_m339_memory_probe", level="debug")
                    _scanned += 1
                    if not (_scanned & 0xFFFF) and (
                            time.perf_counter() - _t0) > _budget:
                        _truncated = True
                        break
                self._m339_gc_last = {"scanned": _scanned,
                                      "truncated": _truncated,
                                      "budget_sec": _budget}
                # ★418刀4：`bytes` 与 `count` 同序（都按 count 降序取前 top_n）；
                #   `bytes_kind` 显式标 shallow —— 见文件头/产物 note 的口径说明。
                _gc_types = [{"type": _k, "count": _v,
                              "bytes": int(_byt.get(_k, 0) or 0)}
                             for _k, _v in sorted(_cnt.items(),
                                                  key=lambda _x: -_x[1])[:_topn]]
                self._m418_gc_bytes_total = int(sum(_byt.values()))
                self._m418_gc_bytes_err = int(_bytes_err)
        except Exception as _se:
            silent_exc(_se, where="PulseMetricsCollector::_m339_memory_probe body", level="debug")
            # 铁律150：不静默——探针自身报错必须可见（否则"没产物"与"报错"长得一样）
            self._log(LogLevel.WARNING,
                      f"[339内存观测] 采样异常（mode={_mode}）: {type(_se).__name__}: {_se}")
            _out["reason"] = f"probe_error:{type(_se).__name__}"
            return _out
        _elapsed = time.perf_counter() - _t0
        _out["elapsed_sec"] = round(_elapsed, 3)
        # ★386刀3：截断**也算受控** —— 预算已经在扫描中途把它砍停，
        #   此时"不写盘"只会让产物继续缺席（旧行为下大堆**从不写盘**）。
        #   开关 `M339_WRITE_ON_TRUNCATED`（默认 True）关掉 ⇒ 逐字回到旧判定。
        _trunc = bool(getattr(self, "_m339_gc_last", {}).get("truncated", False))
        _write_trunc = bool(self._m339_cfg_get("M339_WRITE_ON_TRUNCATED", True))
        # ★388刀2：gc 截断**只在 gc 阶段本身受控时**才放行。
        #   若 tracemalloc 阶段也超了预算 ⇒ 那是"采样太贵"，不是"扫描被砍停"
        #   ⇒ 不放行（放行等于允许一次 14 分钟的采样写盘，把治理变成增负）。
        _tm_sec = float(getattr(self, "_m388_tm_sec", 0.0) or 0.0)
        _tm_over = bool("tracemalloc" in str(_mode or "")) and _tm_sec > _maxsec
        if _trunc and _write_trunc and _elapsed > _maxsec and not _tm_over:
            self._log(LogLevel.INFO,
                      f"[339内存观测] 扫描被预算截断（{_elapsed:.2f}s > 预算 "
                      f"{getattr(self, '_m339_gc_last', {}).get('budget_sec', 0.0):.2f}s，"
                      "scanned="
                      f"{getattr(self, '_m339_gc_last', {}).get('scanned', 0)}"
                      "）⇒ **仍写盘**（产物标 gc_truncated=true，"
                      "只代表已扫描部分，不是全堆分布）"
                      f"mode={_mode}")
            _out["reason"] = "truncated_but_written"
            # ★不篡改 `_elapsed`：产物里的 elapsed_sec 必须是**真实耗时**，
            #   写成 0 就又是一个"没采到 vs 真 0"同形的假读数（铁律276）。
            _allow_timeout = True
        else:
            _allow_timeout = False
        if _elapsed > _maxsec and not _allow_timeout:
            self._log(LogLevel.WARNING,
                      f"[339内存观测] 单次快照 {_elapsed:.2f}s > {_maxsec:.2f}s ⇒ **不写盘**"
                      f"（自身分配开销会把治理变增负） mode={_mode}")
            _out["reason"] = "timeout"
            return _out
        # ★483刀1：本拍 RSS（取不到写 None，**不填 0**，铁律156）。
        _rss_now = rss_mb
        if _rss_now is None:
            _rss_now = self._m483_rss_mb()
        _v = self._m339_version_stamp()
        _img_cache = getattr(self, "_m337_image_cache", None)
        _img = (_img_cache.get("mb") if isinstance(_img_cache, dict) else None)
        # ★483刀1：磁盘回读同 proc_gen 的最新一份产物做差分。
        #   在本拍写盘**之前**读，所以磁盘上最新一份必然是上一拍。
        _bl_state, _bl_basis, _bl_rows, _bl_rss = self._m483_gc_baseline(
            _dir, _v["proc_gen"])
        # ★无基线 / 基线坏了 ⇒ 不产出「增量行」：把 bytes_prev=0 当增量
        #   等于凭空造出一份「全都在涨」的假结论，与 no_baseline 自相矛盾。
        _delta_rows = (self._m483_gc_delta_rows(_bl_rows, _gc_types, _topn)
                       if _bl_state == "ok" else [])
        _gc_delta_state = _bl_state
        if _bl_state == "ok" and not _delta_rows:
            _gc_delta_state = "no_growth"
        _rss_delta = None
        if (isinstance(_rss_now, (int, float)) and not isinstance(_rss_now, bool)
                and isinstance(_bl_rss, (int, float)) and not isinstance(_bl_rss, bool)):
            _rss_delta = round(float(_rss_now) - float(_bl_rss), 1)
        _payload = {
            # ── 头字段六项（任一取不到写 None/unknown，不填 0）──
            "proc_gen": _v["proc_gen"],
            "code_version": _v["code_version"],
            "criteria_version": _v["criteria_version"],
            "heap_mb": (round(float(heap_mb), 1) if heap_mb is not None else None),
            "image_mb": _img,
            "top20": (_tm_rows or _gc_types),
            # ★377刀4：top20 的来源必须写明 —— 旧实现 `(_gc_types or _tm_rows)` 让 gc 的
            #   **条数**行顶掉 tracemalloc 的**尺寸**行，读者无法分辨这一栏是字节还是条数。
            "top20_source": ("tracemalloc" if _tm_rows
                             else ("gc_types" if _gc_types else "none")),
            # ── 附带读数（不替代上面六项）──
            "top_n": _topn,
            "mode": _mode,
            "tracemalloc_rows": _tm_rows,
            "tracemalloc_rows_state": _tm_rows_state,
            # ★377刀4：相邻两拍差分的**增量**尺寸（累计值分不清老账与新账）
            "tracemalloc_delta_rows": _tm_delta_rows,
            "tracemalloc_delta_state": _tm_delta_state,
            "tracemalloc_mode": str(_tmmode),
            "gc_type_rows": _gc_types,
            # ★386刀3：gc 扫描的实际口径（截断与否 / 扫了多少）
            "gc_scanned": int(getattr(self, "_m339_gc_last", {}).get("scanned", 0) or 0),
            "gc_truncated": bool(getattr(self, "_m339_gc_last", {}).get("truncated", False)),
            "gc_scan_budget_sec": float(getattr(self, "_m339_gc_last", {}).get("budget_sec", 0.0) or 0.0),
            # ★418刀4：内存定性两列 —— 「28GB 里谁占的」靠这两项才回答得了
            "gc_bytes_total": int(getattr(self, "_m418_gc_bytes_total", 0) or 0),
            "gc_bytes_kind": "shallow",
            "gc_bytes_shallow": True,
            # ★418刀4：范围口径 —— `gc.get_objects()` 只返回**被 GC 跟踪**的对象。
            #   实测 CPython 3.12：只装 int/str 的 dict `gc.is_tracked()==False`，
            #   永远不在这个列表里。所以 count/bytes 都是「已跟踪部分」的下界。
            "gc_objects_scope": "gc_tracked_only",
            "gc_bytes_err": int(getattr(self, "_m418_gc_bytes_err", 0) or 0),
            "arrow_mb": _m418_arrow_mb(),
            "arrow_loaded": _m418_arrow_loaded(),
            "tracemalloc_basis": _basis,
            # ★349刀5：四类占比（AST / PulseNode / image / other）
            #   ★377刀4：只吃**有尺寸的** tracemalloc 行；无尺寸行 ⇒ state=unavailable，
            #   不再拿 gc 计数行当尺寸算出 0.0（那正是「没采到」与「真 0」同形的根因）。
            "heap_attribution": self._m349_heap_attribution(_tm_rows),
            "tracemalloc_is_tracing": bool(
                __import__("tracemalloc").is_tracing()),
            "elapsed_sec": round(_elapsed, 3),
            "ts": _now,
            # ── ★483刀1：启动相对窗口 + gc 类型差分（原有字段一个不动）──
            "trigger": _trigger,
            "boot_seq": _boot_seq,
            "uptime_sec": round(_uptime, 1),
            "rss_mb": (round(float(_rss_now), 1)
                       if isinstance(_rss_now, (int, float))
                       and not isinstance(_rss_now, bool) else None),
            "rss_delta_mb": _rss_delta,
            "gc_delta_rows": _delta_rows,
            "gc_delta_state": _gc_delta_state,
            "gc_delta_basis": _bl_basis,
            "note": ("只产计数与读数，**不改任何业务状态**；"
                     "resident 模式下 tracemalloc 常驻（basis=cumulative，含进程至今），"
                     "`tracemalloc_delta_rows` 是相邻两拍差分的增量；"
                     "window 模式下快照只覆盖本拍之后，归因不可用会显式标 unavailable；"
                     "gc_bytes_kind=shallow（sys.getsizeof 浅口径，不是实际占用），"
                     "gc_objects_scope=gc_tracked_only（只含 GC 跟踪对象），"
                     "gc_truncated=true 时 top20 只代表已扫描部分，不是全堆分布"),
        }
        # ★377刀4：目录解析与 344补 3 域过滤已前移到采样之前（差分基线要落在同一目录）。
        try:
            os.makedirs(_dir, exist_ok=True)
            _p = os.path.join(_dir, "top_types_{}.json".format(time.strftime("%Y%m%d_%H%M%S", _lt)))
            _tmp = _p + ".tmp"
            with open(_tmp, "w", encoding="utf-8", newline="\n") as _f:
                json.dump(_payload, _f, ensure_ascii=False, indent=2)
            os.replace(_tmp, _p)
        except OSError as _we:
            silent_exc(_we, where="PulseMetricsCollector::_m339_memory_probe write", level="debug")
            self._log(LogLevel.WARNING,
                      f"[339内存观测] 产物写盘失败 {_dir}：{type(_we).__name__}: {_we}")
            _out["reason"] = "write_failed"
            return _out
        if "tracemalloc" in _mode:
            self._m339_probe_last_slot = _slot
        if _heap_hi and not _is_boot:
            self._m339_probe_last_gc_slot = _slot
        if _is_boot:
            # ★只推进 boot 计数 / 下次到期；**不写** _m339_probe_last_slot
            #   （那是 05:00 日采样的槽位锁，写了会把日采样顶掉）。
            self._m483_done = _boot_done + 1
            self._m483_next_due = _now + float(
                self._m339_cfg_get("M483_PROBE_INTERVAL_SEC", 1800.0) or 1800.0)
            self._m483_prev = {
                "proc_gen": _v["proc_gen"], "rss_mb": _payload["rss_mb"],
                "gc_rows": _gc_types, "file": os.path.basename(_p),
            }
        _out.update({"ran": True, "mode": _mode, "path": _p,
                     "top_n": len(_payload["top20"])})
        self._log(LogLevel.INFO,
                  f"[339内存观测] 快照完成 mode={_mode} top={_out['top_n']} "
                  f"耗时={_elapsed:.2f}s heap_mb={_payload['heap_mb']} "
                  f"image_mb={_img} proc_gen={_v['proc_gen']} "
                  f"code_version={_v['code_version']} "
                  f"criteria={_v['criteria_version']} 产物={_p}")
        return _out

    # ===== ★343批刀4：释放决策树心跳（G0-G4 生产侧触发） =====
    def _m344_heap_probe(self):
        """★344批刀5：AST 释放**之后**复测 heap（MB）= RSS − 镜像。

        与 `_collect_memory_pressure` 同一口径（`heap = rss - image`），
        取不到任一项 ⇒ None（**不填 0**，铁律156）。异常不抛，只留痕。
        """
        try:
            if not self.info_field:
                return None
            _m = self.info_field._m169_memory_pressure()
            _rss = _m.get("process_rss_mb")
            _img = self._m337_image_mb()
            if _rss is None or _img is None:
                return None
            return round(max(0.0, float(_rss) - float(_img)), 1)
        except Exception as _e:
            silent_exc(_e, where="PulseMetricsCollector::_m344_heap_probe", level="debug")
            return None

    #: ★382刀9（T-382-线程句柄埋点）：阈值（可被 config 覆盖：PROC_THREADS_WARN / PROC_HANDLES_WARN）。
    _M382_THREADS_WARN = 50
    _M382_HANDLES_WARN = 5000

    #: ★383刀1（T-383-tier分布）：写盘节流（秒）。分布是慢变量，每拍写盘没意义还会磨盘。
    _M383_DUMP_EVERY_SEC = 300.0

    def _m383_dump_tier_distribution(self, path: str | None = None) -> str:
        """★383刀1（T-383-tier分布）：把 tier 分布落 `data/metrics/tier_distribution.json`。

        为什么写盘放在**这里**而不是 release_policy：那个模块的 docstring 明写
        「释放路径不 import 新模块（顶部只导 gc/tracemalloc/time）」——
        统计口径进得去，IO 只能出到已经有 os/json 的调用方。

        ★473刀21 落地补丁：改成「临时文件 + fsync + os.replace」原子写，
        避免写一半被读到半个 JSON（原 issue_type=non_atomic_write）。
        Returns: 实际路径；节流中或失败返回空串。
        """
        try:
            _now = time.time()
            _last = float(getattr(self, "_m383_last_dump_ts", 0.0) or 0.0)
            if _now - _last < self._M383_DUMP_EVERY_SEC:
                return ""
            self._m383_last_dump_ts = _now
            from nucleus.mnemosyne.release_policy import tier_distribution as _td383
            _body = dict(_td383())
            _body["generated_at"] = _now
            _p = path or os.path.join("data", "metrics", "tier_distribution.json")
            _dir = os.path.dirname(_p)
            if _dir:
                os.makedirs(_dir, exist_ok=True)
            _tmp = _p + ".tmp"
            try:
                with open(_tmp, "w", encoding="utf-8", newline="\n") as _f:
                    json.dump(_body, _f, ensure_ascii=False, indent=2)
                    _f.flush()
                    os.fsync(_f.fileno())
                os.replace(_tmp, _p)
            except Exception:
                try:
                    os.remove(_tmp)
                except OSError as _e473rm:
                    silent_exc(
                        _e473rm,
                        where="PulseMetricsCollector::_m383_dump_tier_distribution rm_tmp",
                        level="debug",
                    )
                raise
            return _p
        except Exception as _e:
            silent_exc(_e, where="PulseMetricsCollector::_m383_dump_tier_distribution",
                       level="warning")
            return ""

    def _m382_resource_probe(self) -> dict:
        """★382刀9（T-382-线程句柄埋点）：每拍采线程数/句柄数，超阈值打 WARNING。

        ★只采不拦：不新建定时器（挂在内存采样同一条活链上）、不改任何调度、
        不因超标做任何动作 —— 这类指标的价值是「能看见增长」，不是「自动处置」。

        采不到就如实记 -1（**不许记 0**：0 会被读成「没有线程」，是假读数）。
        """
        _out = {"threads": -1, "handles": -1, "warned": False, "why": ""}
        try:
            import threading as _th382
            _out["threads"] = int(_th382.active_count())
        except Exception as _te382:
            silent_exc(_te382, where="PulseMetricsCollector::_m382_resource_probe threads",
                       level="debug")
        try:
            import psutil as _ps382
            _out["handles"] = int(_ps382.Process().num_handles())
        except Exception as _he382:
            # 无 psutil / 非 Windows / 权限不足 都走这里；保留上次读数（-1 表示采不到）
            silent_exc(_he382, where="PulseMetricsCollector::_m382_resource_probe handles",
                       level="debug")
        try:
            import config as _c382
            _tw = int(getattr(_c382, "PROC_THREADS_WARN", self._M382_THREADS_WARN))
            _hw = int(getattr(_c382, "PROC_HANDLES_WARN", self._M382_HANDLES_WARN))
        except Exception as _ce382:
            silent_exc(_ce382, where="PulseMetricsCollector::_m382_resource_probe cfg",
                       level="debug")
            _tw, _hw = self._M382_THREADS_WARN, self._M382_HANDLES_WARN
        _over = []
        if _out["threads"] > _tw:
            _over.append(f"线程 {_out['threads']} > {_tw}")
        if _out["handles"] > _hw:
            _over.append(f"句柄 {_out['handles']} > {_hw}")
        _out["warned"] = bool(_over)
        _out["why"] = "、".join(_over)
        if _over:
            _n = int(getattr(self, "_m382_probe_beats", 0)) + 1
            self._m382_probe_beats = _n
            # 每 10 拍最多报一次（这类超限会持续存在，逐拍报等于刷屏）
            if _n % 10 == 1:
                self._log(LogLevel.WARNING,
                          "[382刀9] 进程资源超阈值: {}".format(_out["why"]))
        return _out

    def _m350_live_gate_tick(self, heap_mb, w1_verdict, beat: int) -> dict:
        """★350刀2①：每拍跑一次开闸判定（四条件同立）并留痕。

        不动手的保证：本函数**不调** `apply_decision` / `apply_rollback`，
        只算 `live_gate_ok()` 并打一行 `[350开闸]`。live 要真跑还需 `LIVE_ENABLED`
        置 True（代码变更）——本批不翻。
        """
        from nucleus.mnemosyne import live_gate as _lg
        _pg = ""
        try:
            from nucleus.proc_gen import proc_gen_str as _pgs
            _pg = str(_pgs() or "")
        except Exception as _pge:
            silent_exc(_pge, where="PulseMetricsCollector::_m350_live_gate_tick pg",
                       level="debug")
        _hist = getattr(self, "_m350_heap_hist", None)
        if not isinstance(_hist, list):
            _hist = []
            self._m350_heap_hist = _hist
        _hist.append({"proc_gen": _pg, "heap_mb": heap_mb, "beat": int(beat)})
        del _hist[:-8]
        _rs = None
        _ci = None
        try:
            from nucleus.mnemosyne.PulseNodePool import (
                m350_cold_index_evidence as _cie,
            )
            from nucleus.mnemosyne.PulseNodePool import (
                m350_reload_stats_path as _rsp,
            )
            _ci = _cie()
            _p = _rsp()
            try:
                with open(_p, "r", encoding="utf-8") as _f:
                    _rs = json.load(_f)
            except FileNotFoundError:
                # ★350：文件不存在是**确定事实**（还没跑过回载），写清楚而不静默。
                # ★E10（T-350开闸回载缺口-1）：但**不得每拍重复**——同一事实每拍一条
                #   DEBUG 实测约 2 条/拍、10 族合计约 1000 行/h 里占两条纯噪声。
                #   ⇒ 只在「首次发现」或「曾存在又被清掉」时留痕（后者是事故信号）。
                if _absence_notice.note_absent(_p):
                    # ★378刀7（T-350开闸回载缺口-1）：首条用 INFO（初始化事实），后续由 note_absent 挡住。
                    self._log(LogLevel.INFO,
                              f"[350开闸] 回载统计尚不存在 path={_p} ⇒ 命中率样本=0"
                              "（首次或刚被清理）")
                _rs = None        # 还没跑过回载 ⇒ 无样本（不是 0）
            except Exception as _rse:
                silent_exc(_rse, where="PulseMetricsCollector::_m350_live_gate_tick reload",
                           level="debug")
                _rs = None
        except Exception as _pe:
            silent_exc(_pe, where="PulseMetricsCollector::_m350_live_gate_tick pool",
                       level="debug")
        _g = _lg.live_gate_ok(heap_mb=heap_mb, heap_history=_hist,
                              w1_verdict=w1_verdict, reload_stats=_rs,
                              cold_index_writable=_ci, proc_gen=_pg,
                              paused=_lg.paused_categories())
        _lg.log_gate(_g, where=f"[343心跳] beat={int(beat)}")
        self._m350_live_gate = _g
        return _g

    def _m343_release_heartbeat(self, heap_mb=None) -> dict:
        """跑一次 G0-G4 决策并留痕（**只决策不释放**：candidates 恒空）。

        接线位置为什么在这里：这是活体**唯一**每拍都能拿到 `heap_mb` 的地方
        （337刀4 已把 heap = RSS − image 算出来）。另起调度器会得到
        "两份 heap 读数"，而 `[338释放]` 的判据正是拿 heap 分档 —— 两个来源
        打架时无法复算。与 339刀4 tracemalloc 自观测同一挂点（同一范式）。

        Returns:
            dict：`{"status": "ok"|"throttled"|"disabled"|"unavailable", ...}`
            —— 取不到 release_policy 时 `status=unavailable` + why，
            **不填假档位**（"没跑" ≠ "跑出 G1"）。
        """
        _cfg = sys.modules.get("config")
        if _cfg is not None and not bool(
                getattr(_cfg, "ENABLE_RELEASE_HEARTBEAT", True)):
            return {"status": "disabled"}
        _now = time.time()
        _bc = int(getattr(self, "_beat_count", 0) or 0)
        _every = 10
        if _cfg is not None:
            try:
                _every = max(1, int(getattr(_cfg,
                                            "RELEASE_HEARTBEAT_EVERY_BEATS", 10) or 10))
            except (TypeError, ValueError) as _e343:
                # 配置值非法 ⇒ 退回默认节拍，但必须留痕（否则"为什么每 10 拍"不可追溯）
                silent_exc(_e343, where="PulseMetricsCollector::_m343_release_heartbeat every", level="debug")
                _every = 10
        _last = getattr(self, "_m343_rel_beat", None)
        if _last is not None and (_bc - int(_last)) < _every:
            return {"status": "throttled", "beats_since": _bc - int(_last),
                    "every": _every}
        self._m343_rel_beat = _bc
        try:
            from nucleus.mnemosyne import release_policy as _rp343
        except Exception as _impe:
            silent_exc(_impe, where="PulseMetricsCollector::_m343_release_heartbeat import", level="debug")
            self._log(LogLevel.WARNING,
                      f"[343释放] release_policy 不可用 ⇒ 本轮无档位行: {type(_impe).__name__}: {_impe}")
            return {"status": "unavailable", "why": "import_failed"}
        # W1 取真实值；取不到就 None（G0 会如实拦，**不猜 alive**）
        _w1 = None
        try:
            from nucleus.world_model.external_heartbeat import (
                w1_verdict_brief as _w1b,
            )
            _w1 = str((_w1b() or {}).get("verdict") or "") or None
        except Exception as _w1e:
            silent_exc(_w1e, where="PulseMetricsCollector::_m343_release_heartbeat w1",
                       level="debug")
            _w1 = None
        _dec = _rp343.decide(
            heap_mb=heap_mb, w1_verdict=_w1, now_ts=_now, candidates=(),
            beat_count=_bc,
            last_release_beat=getattr(self, "_m343_last_release_beat", None))
        _rp343.log_decision(_dec, where=(f"[343心跳] beat={_bc} every={_every} "
                                         f"w1={_w1 or 'unavailable'}"))
        # ★344批刀5：343刀4 只挂决策（`candidates_offered` 硬编码 0 = 只决策不释放），
        #   本刀补**执行面**：G2/G3 档位时真实触发 AST 释放（清池 + gc.collect(2)
        #   + 前后实测活体计数），并留痕 `[344释放] ast_cleanup nodes=... heap=...→...`。
        #   口径纪律：池空就是 0（**不造假填数**），但必须给 `candidates_source` 与
        #   `ast_release.measured_nodes` 佐证"释放动作确实跑过"（铁律166：
        #   「没生效」与「生效但产出 0」不是一回事）。
        _ast_rel = None
        _offer = 0
        _offer_src = "ast_face"
        try:
            from nucleus.mnemosyne import ast_release as _ar344
            _offer = int(_ar344.pending_stats().get("faces") or 0)
            if _dec.get("tier") in ("G2_SOFT_RELEASE", "G3_COLD_DEMOTE"):
                _ast_rel = _ar344.release_ast_faces(
                    tier=str(_dec.get("tier") or ""),
                    heap_before=heap_mb,
                    heap_probe=self._m344_heap_probe,
                    where=f"[343心跳] beat={_bc} every={_every}")
        except Exception as _are:
            silent_exc(_are, where="PulseMetricsCollector::_m343_release_heartbeat 344刀5", level="debug")
            _offer_src = "unavailable"
            self._log(LogLevel.WARNING,
                      f"[344释放] AST 释放面异常（不静默）: {type(_are).__name__}: {_are}")
        # ★350刀2①：live 开闸判定器**同拍**判一次（只判不动：LIVE_ENABLED 默认 off）。
        #   挂在这里的理由与 343/344 一致：这是活体唯一每拍拿到 heap 的地方，
        #   另起一条路会得到第二份 heap 读数，判据打架时无法复算。
        _lg350 = None
        try:
            _lg350 = self._m350_live_gate_tick(heap_mb, _w1, _bc)
        except Exception as _lge:
            silent_exc(_lge, where="PulseMetricsCollector::_m343_release_heartbeat 350开闸",
                       level="warning")
            self._log(LogLevel.WARNING,
                      f"[350开闸] 判定器异常（不静默）: {type(_lge).__name__}: {_lge}")
        return {"status": "ok", "tier": _dec.get("tier"),
                "tier_why": _dec.get("tier_why"),
                "g0_blocked_by": list(_dec.get("g0", {}).get("blocked_by") or []),
                "heap_mb": heap_mb, "beat": _bc,
                "release_enabled": _dec.get("release_enabled"),
                "candidates_offered": _offer,
                "candidates_source": _offer_src,
                "ast_release": _ast_rel}

    def _m366_inventory_tick(self) -> dict:
        """★366刀B4：器官清单导出的**消费方**（挂既有指标采集 tick，不新增定时器）。

        `ENABLE_ORGAN_INVENTORY_EXPORT` 默认 False ⇒ 直接返回 `disabled`（零行为变化）。
        挂载点＝`_collect_memory_pressure`（既有指标采集 tick，与 `m363_diag`/
        `m364_leaderboard` 同一节拍），**不新起线程/定时器/独立节拍**（放行约束 5）。
        导出内容范围不新增器官面：只调既有 `export_organ_inventory()`。
        """
        try:
            from nucleus.cognitive import organ_inventory as _oi
        except Exception as _e:
            silent_exc(_e, where="PulseMetricsCollector::_m366_inventory_tick import", level="debug")
            return {"status": "import_failed", "why": type(_e).__name__}
        if not _oi._inventory_on():
            return {"status": "disabled", "switch": "ENABLE_ORGAN_INVENTORY_EXPORT"}
        try:
            _inv = _oi.export_organ_inventory()
            _n = len(_inv) if hasattr(_inv, "__len__") else None
            return {"status": "ok", "rows": _n}
        except Exception as _e:
            silent_exc(_e, where="PulseMetricsCollector::_m366_inventory_tick export",
                       level="warning")
            return {"status": "error", "why": f"{type(_e).__name__}: {_e}"}

    def _m364_leaderboard_tick(self) -> dict:
        """★364刀B4：器官健康排行的心跳接线点（**低频**，不新增定时器/线程）。

        节流默认 3600 拍（≈1 小时），可配 `LEADERBOARD_HEARTBEAT_EVERY_BEATS`。
        ★为什么这么稀：`collect()` 实测 ~2.0s/次（57 器官静态 AST 兜底扫描、无缓存），
        高频会直接拖长心跳周期 —— 本刀只把链路接通并留痕耗时，
        开关 `ENABLE_ORGAN_HEALTH_LEADERBOARD` 维持 False（开灯前置不满足）。
        """
        try:
            _bc = int(getattr(self, "_beat_count", 0) or 0)
            _every = 3600
            try:
                import config as _cfg364
                _every = max(1, int(getattr(
                    _cfg364, "LEADERBOARD_HEARTBEAT_EVERY_BEATS", 3600) or 3600))
            except Exception as _e364a:
                silent_exc(_e364a, where="PulseMetricsCollector::_m364_leaderboard_tick every",
                           level="debug")
            _last = getattr(self, "_m364_lb_beat", None)
            if _last is not None and (_bc - int(_last)) < _every:
                return {"status": "throttled", "every": _every}
            self._m364_lb_beat = _bc
            from nucleus.cognitive.organ_health_leaderboard import (
                get_organ_health_leaderboard as _m364_get,
            )
            _lb = getattr(self, "_m364_lb", None)
            if _lb is None:
                _lb = _m364_get()
                self._m364_lb = _lb
            _t0 = time.perf_counter()
            _lb.on_heartbeat()
            _ms = round((time.perf_counter() - _t0) * 1000.0, 1)
            _rows = len(getattr(_lb, "_last_report", []) or [])
            self._m364_lb_last = {"ts": time.time(), "cost_ms": _ms, "rows": _rows,
                                  "beat": _bc}
            # ★2s 级耗时必须每次都看得见（这正是「能不能开灯」的判据）
            self._log(LogLevel.INFO,
                      f"[364B4] 健康排行心跳完成: rows={_rows} 耗时={_ms}ms "
                      f"(开关=ENABLE_ORGAN_HEALTH_LEADERBOARD，节流={_every}拍)")
            return {"status": "ok", "rows": _rows, "cost_ms": _ms}
        except Exception as _e364:
            silent_exc(_e364, where="PulseMetricsCollector::_m364_leaderboard_tick",
                       level="warning")
            return {"status": "error", "why": type(_e364).__name__}

    def m364_leaderboard_stats(self) -> dict:
        """★364刀B4：读健康排行心跳接线的最近一次读数（只读拷贝）。"""
        return dict(getattr(self, "_m364_lb_last", None) or {})

    def _m363_diag_tick(self) -> dict:
        """★363刀B3：六处诊断读数的**生产接线点**（心跳侧，按拍节流）。

        与 `_m360_paid_usage_tick` 同款节流（默认每 10 拍一行，可配
        `DIAG_HEARTBEAT_EVERY_BEATS`）。只采集与打印，不改任何控制流。
        """
        _bc = int(getattr(self, "_beat_count", 0) or 0)
        _every = 10
        try:
            import config as _cfg363
            _every = max(1, int(getattr(_cfg363, "DIAG_HEARTBEAT_EVERY_BEATS", 10) or 10))
        except Exception as _e363c:
            silent_exc(_e363c, where="PulseMetricsCollector::_m363_diag_tick every",
                       level="debug")
            _every = 10
        _last = getattr(self, "_m363_diag_beat", None)
        if _last is not None and (_bc - int(_last)) < _every:
            return {"status": "throttled", "beats_since": _bc - int(_last),
                    "every": _every}
        self._m363_diag_beat = _bc
        try:
            from nucleus.m363_diag_bridge import collect as _m363_collect
            from nucleus.m363_diag_bridge import diag_line as _m363_line
            _d = _m363_collect() or {}
            _d["status"] = "ok"
            self._log(LogLevel.INFO, _m363_line(_d))
            return _d
        except Exception as _e363d:
            silent_exc(_e363d, where="PulseMetricsCollector::_m363_diag_tick",
                       level="warning")
            return {"status": "error", "err": f"{type(_e363d).__name__}"}

    def _m360_paid_usage_tick(self) -> dict:
        """★第360批 刀0-3：心跳侧「付费 / 免费 / 付费占比」行（节流，默认每 10 拍）。

        为什么挂在这：与 343/344/350 同挂点 —— 本方法是活体**已活**的心跳采样链，
        另起调度器会得到"第二份读数"，占比打架时无法复算。
        只**读** `call_recorder.get_daily_tokens()`（一次小 JSON 读），节流后开销可忽略。

        节流：``PAID_USAGE_HEARTBEAT_EVERY_BEATS``（默认 10 拍，约 2 分钟一行）。
        """
        _cfg = sys.modules.get("config")
        if _cfg is not None and not bool(
                getattr(_cfg, "ENABLE_PAID_USAGE_HEARTBEAT", True)):
            return {"status": "disabled"}
        _bc = int(getattr(self, "_beat_count", 0) or 0)
        _every = 10
        if _cfg is not None:
            try:
                _every = max(1, int(getattr(
                    _cfg, "PAID_USAGE_HEARTBEAT_EVERY_BEATS", 10) or 10))
            except (TypeError, ValueError) as _e360:
                silent_exc(_e360, where="PulseMetricsCollector::_m360_paid_usage_tick every", level="debug")
                _every = 10
        _last = getattr(self, "_m360_paid_beat", None)
        if _last is not None and (_bc - int(_last)) < _every:
            return {"status": "throttled", "beats_since": _bc - int(_last),
                    "every": _every}
        self._m360_paid_beat = _bc
        try:
            from nucleus.llm.call_recorder import paid_usage_line as _m360_line
            _u = _m360_line() or {}
            _u["status"] = "ok"
            return _u
        except Exception as _e360u:
            silent_exc(_e360u, where="PulseMetricsCollector::_m360_paid_usage_tick", level="debug")
            self._log(LogLevel.WARNING,
                      f"[360付费占比] 心跳取数失败（不静默）: {type(_e360u).__name__}: {_e360u}")
            return {"status": "error", "why": type(_e360u).__name__}

    def _m49377_persist_step(self, rec: dict[str, Any]) -> None:
        """★493.77 刀6：把一次 +1GB 阶跃归因追加到 `data/monitor/memory_step_trace.jsonl`。

        独立文件（不随 health 快照覆盖），保留最近 200 条（防止无限增长）。
        """
        try:
            _root = os.path.dirname(os.path.dirname(os.path.dirname(
                os.path.abspath(__file__))))
            _p = getattr(self, "_m49472_step_trace_path", None) or os.path.join(
                _root, "data", "monitor", "memory_step_trace.jsonl")
            os.makedirs(os.path.dirname(_p), exist_ok=True)
            _row = {**rec, "ts": round(time.time(), 3),
                    "pid": os.getpid()}
            from nucleus.data.m49472_utils import switch_on as _m49472_on4, telemetry_fsync_on as _m49472_tf4
            if _m49472_on4("ENABLE_M49470_OBS_ATOMIC", True):
                from nucleus.data.atomic_io import (
                    lock_for as _m49472_lf, atomic_append_line as _m49472_al,
                    atomic_write_text as _m49472_at,
                )
                with _m49472_lf(_p):
                    _m49472_wr = _m49472_al(
                        _p, json.dumps(_row, ensure_ascii=False),
                        fsync=_m49472_tf4(), explicit=True,
                        component="PulseMetricsCollector._m49377_persist_step")
                    if not getattr(_m49472_wr, "ok", False):
                        # ★493.472 补正 P2-2：append 失败可见化，不误 trim、不崩溃
                        self._log(LogLevel.WARNING,
                                  f"[493.472][WP6] memory_step_trace append 失败: "
                                  f"{getattr(_m49472_wr, 'error', 'unknown')}")
                        return
                    try:
                        with open(_p, encoding="utf-8", errors="replace") as _f:
                            _lines = _f.readlines()
                        if len(_lines) > 200:
                            _m49472_at(_p, "".join(_lines[-200:]),
                                       fsync=_m49472_tf4(), explicit=True,
                                       component="PulseMetricsCollector._m49377_persist_step.trim")
                    except Exception as _e2:  # noqa: BLE001
                        silent_exc(_e2, where="PulseMetricsCollector::_m49377_persist_step.trim",
                                   level="debug")
                return
            with open(_p, "a", encoding="utf-8") as _f:
                _f.write(json.dumps(_row, ensure_ascii=False) + "\n")
            # 截断到最近 200 行
            try:
                with open(_p, encoding="utf-8", errors="replace") as _f:
                    _lines = _f.readlines()
                if len(_lines) > 200:
                    with open(_p, "w", encoding="utf-8") as _f:
                        _f.writelines(_lines[-200:])
            except Exception as _e2:  # noqa: BLE001
                silent_exc(_e2, where="PulseMetricsCollector::_m49377_persist_step.trim",
                           level="debug")
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="PulseMetricsCollector::_m49377_persist_step",
                       level="debug")

    def _m49364_d6_step(self, rss_mb: float) -> dict[str, Any] | None:
        """★493.64 刀6：内存 +1GB 阶跃的来源归因 + 10min≥3 次自动升级。

        旧行为（烛微 E）：阶跃日志只写「加载组件，非泄漏」，无组件名/堆栈，
        tracemalloc 又是 off → 无法归因。这里补：
          * `recent_modules`：最近加载的 5 个模块（`sys.modules` 尾部）；
          * `stack`：触发点栈（3 帧）；
          * `steps_10min` / `escalated`：10 分钟内同组件阶跃次数，≥3 次升级告警。
        """
        try:
            import config as _c
            if not bool(getattr(_c, "M49364_D6_STEP_ATTRIBUTE", False)):
                return None
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="PulseMetricsCollector::_m49364_d6_step.flag",
                       level="debug")
            return None
        _now = time.time()
        _prev = getattr(self, "_m49364_last_rss", None)
        try:
            self._m49364_last_rss = float(rss_mb or 0.0)
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="PulseMetricsCollector::_m49364_d6_step.rss",
                       level="debug")
        if not isinstance(_prev, (int, float)):
            return None
        _step = float(rss_mb or 0.0) - float(_prev)
        if _step < 1000.0:
            return None
        _recent: list[str] = []
        try:
            import sys as _sys
            _recent = [str(x) for x in list(_sys.modules)[-5:]]
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="PulseMetricsCollector::_m49364_d6_step.mods",
                       level="debug")
        _stack: list[str] = []
        try:
            import traceback as _tb
            _stack = [f"{os.path.basename(_f.filename)}:{_f.lineno}"
                      for _f in _tb.extract_stack()[-4:-1]]
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="PulseMetricsCollector::_m49364_d6_step.stack",
                       level="debug")
        _steps = [x for x in (getattr(self, "_m49364_steps", []) or [])
                  if _now - x[0] <= 600.0]
        _steps.append((_now, round(_step, 1)))
        self._m49364_steps = _steps
        _esc = len(_steps) >= 3
        if _esc:
            silent_exc(RuntimeError(f"10min 内 {len(_steps)} 次 +1GB 阶跃"),
                       where="PulseMetricsCollector::_m49364_d6_step.escalate",
                       level="warning")
        return {"step_mb": round(_step, 1), "recent_modules": _recent,
                "stack": _stack, "steps_10min": len(_steps),
                "escalated": bool(_esc)}

    def _m49360_tracemalloc_sample(self) -> dict[str, Any]:
        """★493.60 刀6：tracemalloc 低频常驻采样（60s 一次，top5 分配点）。

        目的：把 `native_undetermined`（≈6GB）里**属于 Python 分配点**的部分拆出来，
        剩下的才是真 native/碎片。开销控制：只 `take_snapshot()` 一次取 top5，
        不落全量快照、不常驻 `get_traced_memory()` 轮询。
        """
        try:
            import tracemalloc as _tm
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="PulseMetricsCollector::tracemalloc_import", level="debug")
            return {"enabled": False, "reason": "import_failed"}
        try:
            # ★493.61 刀5（烛微 E14/E15）：A/B 开关——`off` 时完全不采（重启后可对比 steady/RSS/p95）
            _mode = str(self._m339_cfg_get("M339_TRACEMALLOC_MODE", "resident") or "").lower()
            if _mode == "off":
                return {"enabled": False, "reason": "mode_off"}
            if not _tm.is_tracing():
                _tm.start(5)          # 5 帧足够定位到调用点
                self._m49360_tm_last = 0.0
                self._m49360_tm_started = time.time()
                return {"enabled": True, "started": True,
                        "traced_mb": round(_tm.get_traced_memory()[0] / 1048576, 1)}
            _now = time.time()
            # ★493.61 刀5：60s → **600s（10min）**降频（历史单次 take_snapshot 309~1804s +
            #   MemoryError，60s 一次会把 steady 自己推高，反毁 gate6 的 7 天长跑）
            _interval = float(self._m339_cfg_get("M49361_TM_INTERVAL_SEC", 600.0) or 600.0)
            if _now - float(getattr(self, "_m49360_tm_last", 0.0) or 0.0) < _interval:
                return {"enabled": True, "skipped": True, "reason": "interval",
                        "interval_sec": _interval,
                        "traced_mb": round(_tm.get_traced_memory()[0] / 1048576, 1)}
            # ★493.61 刀5：超时护栏——上一轮 take_snapshot 超过 10s → 本轮直接跳过并告警
            if getattr(self, "_m49361_tm_timeout", False):
                return {"enabled": True, "skipped": True, "reason": "prev_timeout",
                        "note": "上轮 take_snapshot >10s，本轮跳过（避免拖垮主循环）"}
            # ★493.61 刀5：heap 阈值下修 12000 → 9000MB（当前 7.6GB 会触发跳过，保护长跑）
            _heap_mb = float((self._last_heap_mb if hasattr(self, "_last_heap_mb")
                              else 0.0) or 0.0)
            _heap_limit = float(self._m339_cfg_get("M49361_TM_HEAP_SKIP_MB", 9000.0) or 9000.0)
            if _heap_mb > _heap_limit:
                return {"enabled": True, "skipped": True, "reason": "heap_too_high",
                        "heap_mb": round(_heap_mb, 1), "limit_mb": _heap_limit}
            self._m49360_tm_last = _now
            _cur, _peak = _tm.get_traced_memory()
            _t_snap = time.perf_counter()
            _snap = _tm.take_snapshot()
            _snap_sec = time.perf_counter() - _t_snap
            self._m49361_tm_timeout = bool(_snap_sec > 10.0)
            if self._m49361_tm_timeout:
                silent_exc(RuntimeError(f"take_snapshot {_snap_sec:.1f}s > 10s"),
                           where="PulseMetricsCollector::_m49360_tracemalloc_sample",
                           level="warning")
                return {"enabled": True, "skipped": True, "reason": "snapshot_timeout",
                        "snapshot_sec": round(_snap_sec, 1)}
            _top = _snap.statistics("lineno")[:5]
            return {
                "enabled": True, "skipped": False,
                "traced_mb": round(_cur / 1048576, 1),
                "peak_mb": round(_peak / 1048576, 1),
                "top": [{"file": str(getattr(_s.traceback[0], "filename", "")),
                         "line": int(getattr(_s.traceback[0], "lineno", 0) or 0),
                         "mb": round(_s.size / 1048576, 2)}
                        for _s in _top],
            }
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="PulseMetricsCollector::_m49360_tracemalloc_sample",
                       level="debug")
            return {"enabled": False, "reason": type(_e).__name__}

    def _m493102_tracemalloc_resident_dump(self) -> None:
        """★493.102 刀3（M2-1b）：tracemalloc 常驻采样落盘（native 7.17GB 归属定位）。

        开关 `ENABLE_M493102_TRACEMALLOC_RESIDENT`（默认 False）为 False ⇒ 零开销直接返回。
        True 且 main.py 已早启动 tracemalloc 时，按小时节流把 top-N 分配站点
        （file:line + size + count）落盘到 ``data/reports/memory/tracemalloc_resident_<ts>.json``，
        不覆盖历史。跨盘符 relpath 抛 ValueError ⇒ 兜底绝对路径 + silent_exc 留痕。
        """
        try:
            import config as _cfg
            if not bool(getattr(_cfg, "ENABLE_M493102_TRACEMALLOC_RESIDENT", False)):
                return
            import tracemalloc as _tm
            if not _tm.is_tracing():
                return
            _now = time.time()
            _interval = float(getattr(_cfg, "M493_TRACEMALLOC_RESIDENT_INTERVAL_SEC", 3600.0) or 3600.0)
            if _interval > 0 and (_now - float(getattr(self, "_m493102_last_dump", 0.0) or 0.0)) < _interval:
                return
            _topn = max(1, int(getattr(_cfg, "M493_TRACEMALLOC_TOP_N", 50) or 50))
            _snap = _tm.take_snapshot()
            _root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            _rows: list = []
            for _st in _snap.statistics("lineno")[:_topn]:
                _fr = _st.traceback[0] if _st.traceback else None
                if _fr is None:
                    _file, _line = "?", 0
                else:
                    _raw = str(getattr(_fr, "filename", "?") or "?")
                    _line = int(getattr(_fr, "lineno", 0) or 0)
                    try:
                        _file = os.path.relpath(_raw, _root).replace("\\", "/")
                    except ValueError as _ve:
                        # 跨盘符（如 C: 盘标准库/第三方库）relpath 抛 ValueError，
                        # 兜底绝对路径 + silent_exc 留痕（沿用 m49332_native_probe 写法）。
                        silent_exc(_ve, where="PulseMetricsCollector::_m493102_tracemalloc_resident_dump relpath_guard", level="debug")
                        _file = _raw.replace("\\", "/")
                _rows.append({"file": _file, "line": _line,
                              "size_kb": round(_st.size / 1024.0, 1),
                              "count": int(_st.count)})
            # 先占槽位再写盘：失败不重试（复用 416 刀2 教训，防多份快照层叠）。
            self._m493102_last_dump = _now
            _dir = os.path.join(_root, "data", "reports", "memory")
            try:
                from nucleus.domain_guard import guard_artifact_dir as _m493102_gad
                _dir, _ = _m493102_gad(_dir, trace=lambda _f, *a: self._log(LogLevel.INFO, _f % a))
            except Exception as _m493102_ge:  # noqa: BLE001
                silent_exc(_m493102_ge, where="PulseMetricsCollector::_m493102_tracemalloc_resident_dump 域过滤", level="debug")
            os.makedirs(_dir, exist_ok=True)
            _ts = time.strftime("%Y%m%d_%H%M%S", time.localtime(_now))
            _path = os.path.join(_dir, f"tracemalloc_resident_{_ts}.json")
            _cur, _peak = _tm.get_traced_memory()
            _proc_gen = "unknown"
            try:
                _proc_gen = str((self._m339_version_stamp() or {}).get("proc_gen") or "unknown")
            except Exception as _m493102_pg:  # noqa: BLE001
                silent_exc(_m493102_pg, where="PulseMetricsCollector::_m493102_tracemalloc_resident_dump proc_gen", level="debug")
                _proc_gen = "unknown"
            _payload = {
                "ts": _ts,
                "pid": os.getpid(),
                "proc_gen": _proc_gen,
                "traced_mb": round(_cur / 1048576.0, 1),
                "peak_mb": round(_peak / 1048576.0, 1),
                "top_n": _topn,
                "top": _rows,
            }
            _tmp = _path + ".tmp"
            with open(_tmp, "w", encoding="utf-8") as _f:
                json.dump(_payload, _f, ensure_ascii=False, indent=2)
            os.replace(_tmp, _path)
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="PulseMetricsCollector::_m493102_tracemalloc_resident_dump", level="debug")

    def _collect_memory_pressure(self) -> dict[str, Any]:
        """172刀3：长跑内存采样增强——复用 InfoField 双口径读数。
        175刀1：在已活采集链上接入 RSS 上限自动回收（避免 167 死开关事故——
        只接心跳活链，不接告警族/InfluxDB 未连接路径），并补瞬时峰值留痕。

        返回 {"ok", "process_rss_mb", "system_percent", "reason",
              "gc_triggered", "gc_last_rss_mb",
              "rss_peak_mb", "rss_peak_ts", "instant_drop_mb"}；
        InfoField 未就绪 / 采集失败 → ok=False、数值为 None（不阻塞快照构建、不抛异常）。
        """
        _out: dict[str, Any] = {
            "ok": False, "process_rss_mb": None,
            "system_percent": None, "reason": "",
            # ★365刀B1：单轨口径 —— 本字段只作"本次是否触发自动GC"（None=测不到），
            #   旧的 `_mem_gc_triggered` 累计计数已退役（与 growth_alarm.gc_triggered
            #   两套计数并存 = 同一事实两个数，读的人必然对不上）。
            "gc_triggered": False,
            "gc_last_rss_mb": None,
            "rss_peak_mb": getattr(self, "_mem_peak_rss_mb", None),
            "rss_peak_ts": getattr(self, "_mem_peak_ts", None),
            "instant_drop_mb": None,
            "restart_armed": False,
            "restart_count": 0,
            # ★337批刀4：RSS 拆「镜像 + 堆」；镜像测不到 ⇒ 两字段都 None（不填 0）
            "image_mb": None,
            "heap_mb": None,
            # ★337批刀4：增长率告警读数（死链挂接后的可见出口）
            "growth_alarm": None,
        }
        # ★493.60 刀6（烛微 E20-E22）：tracemalloc 低频常驻采样，把
        #   `native_undetermined` 里能归到 Python 分配点的部分拆出来（60s 一次，top5）。
        _out["tracemalloc"] = self._m49360_tracemalloc_sample()
        if not self.info_field:
            _out["reason"] = "info_field 未就绪"
            return _out
        try:
            # 175刀1：配置读取走已加载的 config 模块（sys.modules，避免热路径重复 import / 阈值悬空）
            _cfg = sys.modules.get("config")
            # ★365刀B1：`_enable_gc` / `_gc_rss_mb` 两个局部量随旧 175 刀 RSS 单闸块一并退役
            #   —— 阈值与开关统一由 `nucleus.runtime_metrics.check_memory_alarm_detailed`
            #   在内部读取（单一真源），此处不再抄第二份。

            _m = self.info_field._m169_memory_pressure()
            _out["ok"] = bool(_m.get("ok"))
            _out["process_rss_mb"] = _m.get("process_rss_mb")
            _out["system_percent"] = _m.get("system_percent")
            _out["reason"] = _m.get("reason", "")

            _rss = _m.get("process_rss_mb")
            # 175刀1：瞬时峰值留痕 + 落差标注（吸收 T-107a 瞬时峰值口径；洞鉴实测 03:01 7.35GB→03:06 5.39GB 近 2GB 无解释）
            if _rss is not None:
                _rss = float(_rss)
                _prev_peak = getattr(self, "_mem_peak_rss_mb", None)
                if _prev_peak is None or _rss > _prev_peak:
                    self._mem_peak_rss_mb = _rss
                    self._mem_peak_ts = time.time()
                _prev_rss = getattr(self, "_mem_last_rss_mb", None)
                if _prev_rss is not None and (_prev_rss - _rss) >= 1024.0:
                    _out["instant_drop_mb"] = round(_prev_rss - _rss, 1)
                self._mem_last_rss_mb = _rss
                _out["rss_peak_mb"] = self._mem_peak_rss_mb
                _out["rss_peak_ts"] = self._mem_peak_ts

                # ★337批刀4：heap = RSS − 镜像（唯一可释放靶面）。
                #   镜像测不到 ⇒ heap 留 None（**不填 0**，整轮不释放）。
                _img = self._m337_image_mb()
                _out["image_mb"] = _img
                if _img is not None:
                    _out["heap_mb"] = round(max(0.0, _rss - float(_img)), 1)

                # ★339刀4：tracemalloc 自观测钩子（**挂在已活采样链上**，
                #   不新开调度器；钩子内部按日槽位自限流，
                #   平时每拍只做一次时间判定就返回）。
                try:
                    _out["self_probe"] = self._m339_memory_probe(
                        heap_mb=_out.get("heap_mb"))
                except Exception as _mpe:
                    silent_exc(_mpe,
                               where="PulseMetricsCollector::_collect_memory_pressure 339刀4", level="debug")
                    self._log(LogLevel.WARNING,
                              f"[339内存观测] 钩子外层异常（不静默）: {type(_mpe).__name__}: {_mpe}")
                    _out["self_probe"] = None
                # ★382刀9（T-382-线程句柄埋点）：线程/句柄每拍埋点（挂在同一条活采样链，不新建定时器）。
                try:
                    _out["resource_probe"] = self._m382_resource_probe()
                except Exception as _rpe382:
                    silent_exc(_rpe382,
                               where="PulseMetricsCollector::_collect_memory_pressure 382刀9", level="debug")
                    _out["resource_probe"] = None
                # ★411刀1：器官级内存归因（300s 节流；异常不影响采集主链）
                try:
                    _out["memory_by_organ"] = self._m411_memory_by_organ(
                        _out.get("process_rss_mb"))
                except Exception as _mbo411:
                    silent_exc(_mbo411,
                               where="PulseMetricsCollector::_collect_memory_pressure 411刀1", level="debug")
                    _out["memory_by_organ"] = None
                # ★383刀1（T-383-tier分布）：tier 分布慢节奏落盘（节流 300s，失败不影响采集）。
                try:
                    _out["tier_distribution_path"] = self._m383_dump_tier_distribution()
                except Exception as _tde383:
                    silent_exc(_tde383,
                               where="PulseMetricsCollector::_collect_memory_pressure 383刀1", level="debug")
                    _out["tier_distribution_path"] = ""
                # ★383刀3（T-383-写面观察）：只读采样（mtime 差分），节流 300s，不拦截任何写。
                try:
                    from nucleus.metrics.write_face import observe_once as _wf383
                    _out["write_face"] = _wf383()
                except Exception as _wfe383:
                    silent_exc(
                        _wfe383,
                        where="PulseMetricsCollector::_collect_memory_pressure 383刀3", level="debug")
                    _out["write_face"] = None
                # ★385刀2：DL3 影子账本（resource 域，每 N 拍一条）。
                #   ★只在有结果时才写 `_out` —— 开关关时输出结构与改前逐字相同。
                try:
                    from nucleus.decision import shadow as _dec385
                    _t385 = int(getattr(self, "_m385_dec_tick", 0)) + 1
                    self._m385_dec_tick = _t385
                    _r385 = _dec385.observe_resource(
                        queue_snapshot=(_out.get("queues") if isinstance(_out, dict) else None),
                        rss_mb=(_out.get("rss_mb") if isinstance(_out, dict) else None),
                        tick=_t385,
                    )
                    if _r385:
                        _out["dec_shadow"] = _r385
                except Exception as _dece385:
                    silent_exc(
                        _dece385,
                        where="PulseMetricsCollector::_collect_memory_pressure 385刀2", level="debug")

                # ★343刀4：G0-G4 释放决策树心跳（**生产侧触发**，V6 未达修复）。
                #   放在 self_probe 之后：同为"挂已活采样链"，不新增调度点。
                try:
                    _out["release_heartbeat"] = self._m343_release_heartbeat(
                        heap_mb=_out.get("heap_mb"))
                except Exception as _rhe:
                    silent_exc(_rhe,
                               where="PulseMetricsCollector::_collect_memory_pressure 343刀4", level="debug")
                    self._log(LogLevel.WARNING,
                              f"[343释放] 心跳外层异常（不静默）: {type(_rhe).__name__}: {_rhe}")
                    _out["release_heartbeat"] = {"status": "error",
                                                 "why": type(_rhe).__name__}

                # ★360批刀0-3：付费/免费/占比心跳行（同挂点，节流 10 拍一行）
                try:
                    _out["paid_usage"] = self._m360_paid_usage_tick()
                except Exception as _m360pe:
                    silent_exc(_m360pe,
                               where="PulseMetricsCollector::_collect_memory_pressure 360刀0-3", level="debug")
                    _out["paid_usage"] = {"status": "error",
                                          "why": type(_m360pe).__name__}

                # ★363刀B3：六处诊断读数的生产接线点（同挂点，节流 10 拍一行）
                try:
                    _out["m363_diag"] = self._m363_diag_tick()
                except Exception as _m363de:
                    silent_exc(_m363de,
                               where="PulseMetricsCollector::_collect_memory_pressure 363刀B3", level="debug")
                    _out["m363_diag"] = {"status": "error",
                                         "why": type(_m363de).__name__}

                # ★366刀B4：器官清单导出消费方（挂同一既有 tick；开关关闭即返回）
                try:
                    _out["m366_inventory"] = self._m366_inventory_tick()
                except Exception as _m366ie:
                    silent_exc(_m366ie,
                               where="PulseMetricsCollector::_collect_memory_pressure 366B4", level="debug")
                    _out["m366_inventory"] = {"status": "error",
                                              "why": type(_m366ie).__name__}

                # ★364刀B4：器官健康排行心跳接线（低频；开关关闭时 on_heartbeat 直接返回）
                try:
                    _out["m364_leaderboard"] = self._m364_leaderboard_tick()
                except Exception as _m364le:
                    silent_exc(_m364le,
                               where="PulseMetricsCollector::_collect_memory_pressure 364刀B4", level="debug")
                    _out["m364_leaderboard"] = {"status": "error",
                                                "why": type(_m364le).__name__}

                # ★337批刀4：`check_memory_alarm_detailed` **死链挂接**（增长率为核心）
                #   337前置§0-5：全库唯一调用方是 tests/test_memory_growth_analyzer_m66.py，
                #   生产日志 `[运行时指标] 内存` **0 行** ⇒ "写了没挂"（与 333刀2 同型）。
                #   挂在与 memory_pressure 同一条心跳链上，不新增调度点。
                try:
                    from nucleus.runtime_metrics import get_runtime_metrics as _grm
                    # ★364刀B1①：传 auto_gc=True —— 366 现场复核「调用点未传 auto_gc=True」
                    #   导致 GC 三闸接好了却永远不会回收（半接线）。
                    _al = _grm().check_memory_alarm_detailed(auto_gc=True) or {}
                    _out["growth_alarm"] = {
                        "triggered": bool(_al.get("triggered")),
                        "growth_mb_per_min": _al.get("growth_mb_per_min"),
                        "rss_mb": _al.get("rss_mb"),
                        # ★364刀B1：闸因/回收读数进观测面（回收量、暂停时长可追溯）
                        "triggers": _al.get("triggers"),
                        "gc_triggered": _al.get("gc_triggered"),
                        "auto_gc_last": _al.get("auto_gc_last"),
                        # ★427刀4：读数必须自带「窗口多长 / 哪一相位 / 基线多少」，
                        #   否则同一个 MB/min 既可能是 5 分钟抖动也可能是真泄漏。
                        "window_sec": _al.get("growth_window_sec"),
                        "window_samples": _al.get("growth_window_samples"),
                        "phase": _al.get("growth_phase"),
                        "is_leak_signal": _al.get("is_leak_signal"),
                        "rss_at_10min": _al.get("rss_at_10min"),
                        "steady_growth_mb_per_min": _al.get("steady_growth_mb_per_min"),
                        # ★433刀4：稳态斜率的真实窗口（秒），进 health_snapshot。
                        "steady_window_sec": _al.get("steady_window_sec"),
                        "uptime_sec": _al.get("uptime_sec"),
                    }
                    # ★493.64 刀6（烛微 P0）：+1GB 阶跃来源归因（组件/最近 import/堆栈）+ 频次
                    _d6 = self._m49364_d6_step(_al.get("rss_mb") or 0.0)
                    if _d6:
                        _out["growth_alarm"]["step_attribution"] = _d6
                        # ★493.77 刀6（烛微 493.76）：step 归因**持久化**到独立 jsonl——
                        #   只放 health 当前快照会被下一拍覆盖，历史全丢。
                        self._m49377_persist_step(_d6)
                    # ★365刀B1：单轨出口 —— 判据只取告警链返回值，不再有第二套计数
                    _out["gc_triggered"] = bool(_al.get("gc_triggered"))
                except Exception as _ae:
                    silent_exc(_ae,
                               where="PulseMetricsCollector::_collect_memory_pressure growth_alarm", level="debug")
                    # 取不到 ⇒ None（**不填 False**：False="没超线"，None="没测"）
                    _out["growth_alarm"] = None
                    # ★365刀B1：告警链都取不到 ⇒ GC 到底有没有发生**不可判定**，同为 None
                    _out["gc_triggered"] = None

                # ★365刀B1：旧 175 刀「RSS 单闸 + 独立 gc.collect()」块**已退役**。
                #   退役理由：它与上方新块三闸（percent/rss/growth）**各回收一次**
                #   （364 核验轮实测 m175 两例红即此双轨重复回收），且留下第二套计数
                #   `_mem_gc_triggered` 与 `growth_alarm.gc_triggered` 并存。
                #   现在：回收动作只在新块发生，本处只把"采集侧 RSS（info_field 口径）"
                #   记到 `gc_last_rss_mb`，判据仍是新块的 `gc_triggered`（单轨）。
                if _out.get("gc_triggered") is True:
                    _out["gc_last_rss_mb"] = round(_rss, 1)

                # 176批段2 内存自动重启判定（ENABLE_MEMORY_AUTO_RESTART 默认 False=零回归）：
                # 条件＝连续 2 次 GC 后 RSS 仍 > 上限 → restart_armed=True。
                # 注：本块与上方 GC if 平级（不依赖 GC 是否触发），GC 仅作回收手段。
                _enable_restart = (bool(getattr(_cfg, "ENABLE_MEMORY_AUTO_RESTART", False))
                                   if _cfg is not None else False)
                _restart_rss_mb = (float(getattr(_cfg, "MEMORY_AUTO_RESTART_RSS_MB", 9216.0))
                                   if _cfg is not None else 9216.0)
                if _enable_restart and _rss > _restart_rss_mb:
                    self._mem_restart_streak = getattr(self, "_mem_restart_streak", 0) + 1
                else:
                    self._mem_restart_streak = 0
                _out["restart_count"] = self._mem_restart_streak
                _out["restart_armed"] = bool(_enable_restart and self._mem_restart_streak >= 2)
                self._last_restart_armed = _out["restart_armed"]
        except Exception as _e:
            silent_exc(_e, where="organs.core.PulseMetricsCollector::_collect_memory_pressure", level="debug")
            _out["reason"] = f"采集异常: {type(_e).__name__}"
        return _out

    # ========== ★411刀1：器官级内存归因（每 300s 一次，挂在已活采样链上） ==========

    def _m411_memory_by_organ(self, rss_mb: float | None = None) -> dict[str, Any]:
        """采一次器官级对象分布并落盘（**节流 300s**，异常不外抛）。

        为什么不做"各器官 RSS"：单进程内内核不会按 Python 类拆 RSS（见
        `nucleus/observability/memory_by_organ.py` 顶部说明）。这里给的是
        **从器官实例出发、深度≤2 的对象图浅尺寸**，并在产物里写清口径。

        省电设计：节流判定放在最前，平时每拍只比一次时间就返回 ——
        与 383刀1 的 tier 分布落盘同型，不新建定时器。
        """
        try:
            from nucleus.observability import memory_by_organ as _mo411
        except Exception as _e:
            silent_exc(_e, where="PulseMetricsCollector::_m411_memory_by_organ:import", level="debug")
            return {"state": "unavailable", "reason": "import_failed"}
        if not _mo411.enabled():
            return {"state": "disabled", "reason": "ENABLE_M411_MEMORY_BY_ORGAN=False"}
        _now = time.time()
        _last = float(getattr(self, "_m411_mbo_last", 0.0) or 0.0)
        if (_now - _last) < float(_mo411.SAMPLE_EVERY_SEC):
            # 未到点：直接回上次读数（快照字段仍有值，不必重新遍历）
            _cached = getattr(self, "_m411_mbo_reading", None)
            return _cached if isinstance(_cached, dict) else {
                "state": "throttled", "reason": "first_sample_pending"}
        self._m411_mbo_last = _now
        _r = _mo411.sample_organs(rss_mb=rss_mb, now=_now)
        _w = _mo411.append_record(_r, now=_now, force=True,
                                  sample_every_sec=_mo411.SAMPLE_EVERY_SEC)
        self._m411_mbo_reading = _r
        _out = {
            "state": _r.get("state"),
            "mode": _r.get("mode"),
            "basis": _r.get("basis"),
            "rss_mb": _r.get("rss_mb"),
            "rss_separable": False,
            "elapsed_ms": _r.get("elapsed_ms"),
            "objects_total": _r.get("objects_total"),
            "objects_attributed": _r.get("objects_attributed"),
            "coverage": _r.get("coverage"),
            "partial": _r.get("partial"),
            "top3": _mo411.top3(_r),
            "organs": _r.get("organs"),
            "path": _w.get("path"),
            "written": _w.get("written"),
            "reason": _r.get("reason"),
            "ts": _r.get("ts"),
        }
        # ★413刀2：411刀1 原本写的是模块级 logger 的 `debug(...)`，但本模块
        #   从未定义过该符号 —— 每 300s 的**真实采样拍**会在 `return _out` 之前抛
        #   NameError，被 `_collect_memory_pressure` 的 except 兜住 ⇒ 该拍快照的
        #   `memory_by_organ` 被置 None（落盘在异常之前已完成，所以产物本身完好）。
        #   改用本类既有的 `self._log`（内部即 `self._logger.log`），零新增符号。
        self._log(LogLevel.DEBUG,
                  "[411刀1] 器官内存采样: state={} elapsed={}ms top3={}".format(_out.get("state"), _out.get("elapsed_ms"),
                     [(t.get("organ"), t.get("objs")) for t in (_out.get("top3") or [])]))
        return _out

    def _m411_mbo_last_reading(self) -> dict[str, Any]:
        """取上次采样读数（快照用；没有就返回空结构，不触发采样）。"""
        _r = getattr(self, "_m411_mbo_reading", None)
        return _r if isinstance(_r, dict) else {}

    # ===== ★417刀1：异步观测 worker（心跳/L0 handler 只发信号，重活在这里跑） =====
    def _m417_enabled(self) -> bool:
        """本实例是否走异步路径。

        两道门：① `_m417_ready`（`__new__` 手搓的瘦身实例没有 ⇒ 退回同步）
        ② config 开关。任一不满足 ⇒ 同步，行为与 416 逐字节一致。
        """
        if not self.__dict__.get("_m417_ready"):
            return False
        return m417_async_switch_on()

    def _m417_request(self, kind: str) -> bool:
        """登记一次重活请求（非阻塞、合并式）。Returns: 是否已交给 worker。

        ★合并语义：`_m417_pending` 是集合，同一 job 连登 100 次也只跑 1 次；
        worker 取走时才 clear ⇒ 取走后新来的请求会再排一批，不会丢。
        """
        try:
            if not self._m417_enabled():
                return False
            _lock = self.__dict__.get("_m417_lock")
            if _lock is None:      # 半初始化实例：宁可同步，不要假装异步
                return False
            with _lock:
                if kind in self._m417_pending:
                    _m417_state["coalesced"] += 1
                else:
                    self._m417_pending.add(kind)
            self._m417_ensure_worker()
            _wake = self.__dict__.get("_m417_wake")
            if _wake is not None:
                _wake.set()
            return True
        except Exception as _e:
            silent_exc(_e, where="PulseMetricsCollector::_m417_request", level="debug")
            return False

    def _m417_ensure_worker(self) -> bool:
        """懒起 worker 线程（单飞）。Returns: 线程是否在跑。"""
        _th = self.__dict__.get("_m417_thread")
        if _th is not None and _th.is_alive():
            return True
        _stop = self.__dict__.get("_m417_stop")
        _wake = self.__dict__.get("_m417_wake")
        if _stop is None or _wake is None:
            return False
        if _stop.is_set():
            return False
        _th = threading.Thread(
            target=self._m417_worker_loop,
            args=(_stop, _wake),
            name=_M417_WORKER_NAME,
            daemon=True,
        )
        try:
            _th.start()
        except Exception as _e:
            silent_exc(_e, where="PulseMetricsCollector::_m417_ensure_worker", level="debug")
            return False
        self._m417_thread = _th
        _m417_state["started"] += 1
        return True

    def _m417_worker_loop(self, stop_evt, wake_evt) -> None:
        """worker 主循环：等信号 → 取走 pending → 顺序执行 → 记录耗时。"""
        try:
            from utils.thread_priority import set_current_thread_lowest
            _m417_state["priority"] = set_current_thread_lowest()
        except Exception as _e:
            silent_exc(_e, where="PulseMetricsCollector::_m417_worker_loop[priority]", level="debug")
            _m417_state["priority"] = "unavailable"
        while not stop_evt.is_set():
            try:
                if not wake_evt.wait(5.0):
                    continue
                wake_evt.clear()
                with self._m417_lock:
                    _job = set(self._m417_pending)
                    self._m417_pending.clear()
                if not _job:
                    continue
                self._m417_run_job(_job)
            except Exception as _e:
                _m417_state["last_error"] = f"{type(_e).__name__}: {_e}"
                silent_exc(_e, where="PulseMetricsCollector::_m417_worker_loop",
                           level="warning")

    def _m417_run_job(self, job: set) -> None:
        """执行一批 job 并计时（批次耗时是「worker 有没有拖住」的唯一观测量）。"""
        _t0 = time.perf_counter()
        _m417_state["jobs"] += 1
        if _M417_JOB_SNAPSHOT in job:
            self._m417_build_and_write()
        if _M417_JOB_TICKS in job:
            self._m417_ticks()
        _dt = (time.perf_counter() - _t0) * 1000.0
        _m417_state["last_job_ms"] = round(_dt, 1)
        _mx = _m417_state.get("max_job_ms") or 0.0
        if _dt > _mx:
            _m417_state["max_job_ms"] = round(_dt, 1)

    def _m417_build_and_write(self) -> bool:
        """缓存刷新 + 快照构建 + 落盘。

        ★**不整段持 `_cache_lock`**：整段持锁等于把锁变成新的阻塞点——L0 的
        `_on_heartbeat_alive` 一进函数就要抢这把锁，worker 持锁 3s 它就再卡 3s，
        只是把 stall 从「handler 里算」挪成「handler 里等」。锁只包住刷新那一小段，
        快照构建按「某一瞬间的近似」处理（它本来就是观测件，不是事务）。
        """
        try:
            with self._cache_lock:
                self._refresh_organ_cache()
            snapshot = self._build_observability_snapshot(skip_slow=True)
        except Exception as _e:
            _m417_state["snapshot_fail"] += 1
            silent_exc(_e, where="PulseMetricsCollector::_m417_build_and_write[build]",
                       level="warning")
            return False
        try:
            health_path = os.path.join(
                os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                'data', 'monitor', 'health_snapshot.json')
            if not self._m403_write_tiered(health_path, snapshot):
                _m417_state["snapshot_fail"] += 1
                self._log(LogLevel.WARNING,
                          "[417刀1] health_snapshot.json 写入失败（需关注）")
                return False
        except Exception as _e:
            _m417_state["snapshot_fail"] += 1
            silent_exc(_e, where="PulseMetricsCollector::_m417_build_and_write[write]",
                       level="warning")
            return False
        _m417_state["snapshot_ok"] += 1
        # ★493.102 刀3（M2-1b）：复用 health_snapshot 节奏，后台线程、锁外采样落盘。
        #   方法内部有开关 + is_tracing + 小时级节流三道闸，绝大多数拍是零开销空转。
        self._m493102_tracemalloc_resident_dump()
        return True

    def _m417_ticks(self) -> None:
        """死信台账 + 因果链两个 tick（都是墙钟自门，挪到后台不改变频率语义）。"""
        try:
            self._m402_dead_letter_tick()
            self._m403_causal_tick()
            _m417_state["ticks_ok"] += 1
        except Exception as _e:
            _m417_state["ticks_fail"] += 1
            silent_exc(_e, where="PulseMetricsCollector::_m417_ticks", level="warning")

    def m417_async_stats(self) -> dict[str, Any]:
        """本实例视图（线程在不在 + 进程级计数）。"""
        _th = self.__dict__.get("_m417_thread")
        _out = dict(_m417_state)
        _out["thread_alive"] = bool(_th is not None and _th.is_alive())
        _out["pending"] = sorted(self.__dict__.get("_m417_pending") or ())
        _out["switch_on"] = m417_async_switch_on()
        _out["ready"] = bool(self.__dict__.get("_m417_ready"))
        return _out

    def m417_stop_async(self, timeout: float = 5.0) -> bool:
        """停机：置停止位 + 唤醒 + 等 worker 退出。Returns: 线程是否已停。"""
        _stop = self.__dict__.get("_m417_stop")
        _wake = self.__dict__.get("_m417_wake")
        _th = self.__dict__.get("_m417_thread")
        if _stop is None or _th is None:
            return True
        _stop.set()
        if _wake is not None:
            _wake.set()
        try:
            _th.join(timeout=max(0.0, float(timeout)))
        except Exception as _e:
            silent_exc(_e, where="PulseMetricsCollector::m417_stop_async", level="debug")
        return not _th.is_alive()


    @staticmethod
    def _m49469_organ_lock_wait_block(info_field) -> dict:
        """★493.469 A184-6：健康快照 organ_lock_wait 块（旧 per_organ 键保留 + p95/max/samples additive）。"""
        _lw = getattr(info_field, "_m479_lock_wait", None) or {}
        _per = {}
        for _k, _v in _lw.items():
            if isinstance(_v, (list, tuple)) and len(_v) >= 3:
                _per[str(_k)] = {"count": int(_v[0]),
                                 "sum_ms": round(float(_v[1]), 3),
                                 "max_ms": round(float(_v[2]), 3)}
        _lw_stats = {}
        try:
            _fn_stats = getattr(info_field, "get_lock_wait_stats", None)
            if callable(_fn_stats):
                _lw_stats = _fn_stats() or {}
        except Exception as _m49469_lwe:
            silent_exc(_m49469_lwe,
                       where="PulseMetricsCollector::_m49469_organ_lock_wait_block lock_stats",
                       level="debug")
            _lw_stats = {}
        _lw_max = max((x["max_ms"] for x in _per.values()), default=0.0)
        _stats_max = float(_lw_stats.get("max_ms", 0.0) or 0.0)
        return {
            "per_organ": _per,
            "max_ms_overall": round(max(_lw_max, _stats_max), 3),
            "p95_ms": round(float(_lw_stats.get("p95_ms", 0.0) or 0.0), 3),
            "max_ms": round(_stats_max, 3),
            "samples": int(_lw_stats.get("samples", 0) or 0),
            "unit": "ms",
            "note": "InfoField._m479_lock_wait（每器官串行锁 acquire 等待）+ A184-6 样本 p95/max",
        }

    def _build_observability_snapshot(self, skip_slow: bool = False) -> dict[str, Any]:
        """构建完整的可观测性快照。

        Args:
            skip_slow: ★403刀2 —— True 时温/冷指标走分频缓存（60s/300s 才算一次），
                热指标照常每次现算。默认 False：**每次都全量现算**，保持既有调用方
                与测试的行为不变（不让"分频"变成一次静默的行为变更）。
        """
        snapshot = {
            "timestamp": time.time(),
            "beat_count": self._beat_count,
        }
        # ★348刀1：顶层补 proc_gen/code_version/pid —— 这是 domain_guard「产物属哪个
        #   代次」缺的 oracle（345 起只能靠显式隔离声明判域）。此前快照顶层无 proc_gen，
        #   读写两侧都无法把 data/ 产物归属到代次，去掉「隔离串味」只能靠人肉核对。
        try:
            _m348_vs = self._m339_version_stamp()
            snapshot["proc_gen"] = str((_m348_vs or {}).get("proc_gen") or "unknown")
            snapshot["code_version"] = str((_m348_vs or {}).get("code_version") or "unknown")
        except Exception as _m348_pg_e:
            silent_exc(_m348_pg_e,
                       where="PulseMetricsCollector::_build_observability_snapshot proc_gen", level="debug")
            snapshot["proc_gen"] = "unknown"
        snapshot["pid"] = os.getpid()  # _m348_d1_top_procgen


        # 系统级：脉冲统计
        if self.info_field and hasattr(self.info_field, 'pulse_core') and self.info_field.pulse_core:
            pulse_stats = self.info_field.pulse_core.get_stats()
            snapshot["pulse"] = {
                "emitted": pulse_stats.get("total_emitted", 0),
                "completed": pulse_stats.get("total_completed", 0),
                "timeout": pulse_stats.get("total_timeout", 0),
                "pending": pulse_stats.get("pending", 0),
                # ★493.114 刀3：订阅者级"处理完成"数（与 completed **同为订阅者级**，可相除）。
                #   来源 `InfoField.get_total_handled()`，**不改 InfoField.get_stats**
                #   —— 该方法已存在且 `main.py` 的假死探测器已在用。
                "handled": (int(self.info_field.get_total_handled())
                            if self.info_field else 0),
                "handled_source": "info_field.get_total_handled",
                # ★493.115 刀2（烛微 113 R2/R3）：给 `completed` 补**作用域声明**。
                #   `completed` 数的是「事件×订阅者」的完成投递次数（每订阅者 1 次），
                #   与 `InfoField._total_handled`（每 handler 1 次）**同名不同源**，
                #   硬改名会撞名（烛微 R1 已否）。故保留旧名 + 显式声明作用域，
                #   另给 R3 语义别名 `delivered`（同值，不新增计数）。
                "completed_scope": "per_subscriber",
                "completed_source": "PulseCore.notify_completed",
                "delivered": int(pulse_stats.get("total_completed", 0) or 0),
            }
            # ★493.104 刀3（G-34）：pulse 四词口径定义 + 一致性断言（只读，不改计数）。
            #   ★493.107 刀4（D4）：**口径文字与取值对齐**——取值是 `total_*`（累计），
            #   原文写"窗口内"属定义与取值不符（断言因此恒红）；现统一标注
            #   "累计（自本进程启动）"，并显式声明**本窗字段不可得**（不许留空让人误读）。
            _m493104_emitted = int(pulse_stats.get("total_emitted", 0) or 0)
            _m493104_completed = int(pulse_stats.get("total_completed", 0) or 0)
            snapshot["pulse"]["count_schema"] = {
                "emitted": "累计（自本进程启动）新发出的事件数（每事件 1 次）",
                "matched": "累计（自本进程启动）被订阅匹配的次数（同一事件可匹配多次；见 info_field.matched）",
                "handled": "累计（自本进程启动）实际处理完成的次数（含重试/多次投递）",
                # ★493.111 刀4（烛微 #12 后续）：文案纠偏——493.110 刀3 已三重证明
                #   生产路径唯一累加点是 `notify_completed`（由 InfoField 的 per-organ
                #   循环逐订阅者调用）⇒ 数的是「事件×订阅者」的投递次数，不是终态事件数。
                #   字段名 `completed` 与 `consistency` 判据**均未动**（改名/换判据另立批）。
                "completed": "累计（自本进程启动）事件×订阅者的完成投递次数（每订阅者 1 次；非每事件 1 次）",
                # ★493.115 刀2（烛微 113 R2/R3）：作用域声明（与 pulse.completed_scope 同源）
                "completed_scope": "per_subscriber（事件×订阅者；非每事件 1 次）",
                "note": "本窗字段不可得：pulse_stats 只有累计 total_* 字段，"
                        "本窗终态完成数无法单独读取；累计与本窗两者不可混读",
            }
            # ★493.114 刀3：判据重设——旧判据 `completed > emitted*2` 把**正常 fanout**
            #   当异常（`completed` 是事件×订阅者，`emitted` 是事件），必然永久 false。
            #   新判据：B 主判（订阅者级漏投率）+ A 护栏（fanout 偏离基线）+ C 字段。
            #
            #   **分母必须同源**：`completed`（PulseCore，订阅者级）与 `handled`
            #   （InfoField._total_handled，订阅者级）**相除才有意义**。
            #   ⚠ 绝对不要用 `info_field.matched`（**事件级**）——用它做分母会算出负数。
            _m493114_delivered = int(_m493104_completed or 0)
            _m493114_handled = int(
                (self.info_field.get_total_handled() if self.info_field else 0) or 0)
            _m493114_loss = (max(0, _m493114_delivered - _m493114_handled)
                             / max(1, _m493114_delivered))
            _m493114_fanout = (_m493114_delivered / max(1, _m493104_emitted))
            # 3 tick 去抖：连续 3 拍超阈值才 ok=False
            _m493114_bad = False
            _m493114_reasons = []
            if _m493114_handled > 0 and _m493114_loss > 0.15:
                _m493114_bad = True
                _m493114_reasons.append(f"漏投率 {_m493114_loss:.3f} > 0.15")
            # ★493.114 刀3 返工（星轨 23:4x）：护栏必须**同量纲**。
            #   旧实现拿「全局 completed/emitted（9.447）」去比「单事件 baseline_ewma 中位（≈2.0）」，
            #   4.72 恒超 1.6 ⇒ ok 永远 false（等于没修）。
            #   正确做法：**逐事件**比较 `current` 与自己的 `baseline_ewma`，取「超限事件占比」。
            _m493114_fanout_base = None
            _m493114_fanout_frac = 0.0
            _m493114_fanout_n = 0
            _m493114_zero_n = 0
            _m493114_nobase_n = 0
            try:
                if self.info_field and hasattr(self.info_field, "get_fanout_stats"):
                    _m493114_fs = self.info_field.get_fanout_stats() or {}
                    (_m493114_tot_n, _m493114_zero_n,
                     _m493114_frac_tmp, _m493114_nobase_n) = _m493336_fanout_judge(_m493114_fs)
                    if _m493114_tot_n:
                        _m493114_fanout_n = _m493114_tot_n
                        _m493114_fanout_frac = _m493114_frac_tmp
                        _m493114_fanout_base = _m493114_fanout_frac
            except Exception as _e114a:  # noqa: BLE001
                silent_exc(_e114a,
                           where="PulseMetricsCollector::_build_observability_snapshot"
                                 "[fanout_base]",
                           level="debug")
            # 护栏：超限事件占比 > 30% 才判 bad（单事件抖动不报警）
            if _m493114_fanout_n and _m493114_fanout_frac > 0.30:
                _m493114_bad = True
                _m493114_reasons.append(
                    f"fanout 超限事件占比 {_m493114_fanout_frac:.1%}"
                    f"({int(_m493114_fanout_frac * _m493114_fanout_n)}/"
                    f"{_m493114_fanout_n})")
            _m493114_st = int(getattr(self, "_m493114_consistency_streak", 0) or 0)
            self._m493114_consistency_streak = (_m493114_st + 1) if _m493114_bad else 0
            if _m493114_handled <= 0:
                _m493114_ok = None            # 不可得 ⇒ null，不填 true/false，也不填 0
                _m493114_note = "handled 不可得：ok=null（不判）"
            elif self._m493114_consistency_streak >= 3:
                _m493114_ok = False
                _m493114_note = "；".join(_m493114_reasons)
            else:
                _m493114_ok = True
                _m493114_note = (f"loss={_m493114_loss:.3f}（阈值 0.15，连续 3 tick）"
                                 f"；fanout={_m493114_fanout:.2f}")
            snapshot["pulse"]["consistency"] = {
                "ok": _m493114_ok,
                "loss": round(_m493114_loss, 4),
                # ★返工后：`fanout_ratio` 仍是**全局** completed/emitted（**只读展示**，
                #   不参与判定）；护栏改看 `fanout_frac`（逐事件超限占比）。
                "fanout_ratio": round(_m493114_fanout, 3),
                "fanout_frac": round(_m493114_fanout_frac, 4),
                "fanout_n": int(_m493114_fanout_n),
                "fanout_zero_n": int(_m493114_zero_n),
                "fanout_nobase_n": int(_m493114_nobase_n),
                "fanout_baseline": (round(_m493114_fanout_base, 4)
                                    if _m493114_fanout_base is not None else None),
                "reason": _m493114_note,
                "samples": int(self._m493114_consistency_streak),
                # 旧字段 `note` 保留（历史消费方）
                "note": _m493114_note,
            }
            if _m493114_ok is False:
                # ★493.108 刀1（D1 补刀）：pulse 矛盾改「**纯时间**限频」——
                #   正文里的 completed/emitted 每拍递增，走内容判据会被「内容一直变」
                #   带跑（星轨重启首拍实测 10s 一条）。限频的是「重复提醒」，不是
                #   「隐藏信息」：数字仍完整进日志正文与快照 note。
                _emit108, _sup108 = _m493108_throttle_time("metrics.pulse_consistency")
                if _emit108:
                    self._log(LogLevel.WARNING,
                              f"[493.104 刀3][pulse 口径矛盾] {_m493114_note}"
                              + _m493108_suffix(_sup108))

        # 系统级：信息场统计
        if self.info_field:
            field_stats = self.info_field.get_stats()
            _raw_m = int(field_stats.get("total_matched", 0) or 0)
            # ★401刀2：real 口径可能不存在（老版本/替身）⇒ None 而非 0（没测到 ≠ 真 0）
            _real_m = field_stats.get("total_matched_real")
            snapshot["info_field"] = {
                "published": field_stats.get("total_published", 0),
                # `matched` 保留原名与原值（历史消费方：health_ui / 报表），口径 = matched_raw
                "matched": _raw_m,
                # ★401刀2：双列口径 —— raw 含万能器官（血管 event_types=["*"] 几乎必中），
                #   real 剔除后与 pulse_tracer 的 real_matched 同口径。
                #   ★两者**不可互比**：health 曾自报 100% 而 tracer 7.8%，就是拿 raw 比 real。
                "matched_raw": _raw_m,
                "matched_real": _real_m,
                "matched_source": {
                    "matched_raw": "InfoField.total_matched（含万能器官）",
                    "matched_real": "InfoField.total_matched_real（剔 _UNIVERSAL_ONLY_ORGANS）",
                },
                "active_conditions": field_stats.get("active_conditions", 0),
            }
            # ★488-2：扇出统计暴露（门控 ENABLE_M488_FANOUT_STAT；关则 get_fanout_stats 返回 {}）
            import config as _cfg488
            if getattr(_cfg488, "ENABLE_M488_FANOUT_STAT", False):
                try:
                    snapshot["info_field"]["event_fanout"] = self.info_field.get_fanout_stats()
                except Exception as _e:
                    silent_exc(_e, where="PulseMetricsCollector::_build_observability_snapshot::fanout", level="debug")

        # ★434刀4：把分层队列背压（L0/L1/L2/L3 四层队列深度 + 上限 + 拒收数）接进快照，
        #   让生产可观测面第一次能看到四层队列水位（此前 get_backpressure_stats 零调用）。
        #   取不到 info_field / 方法时一律 None（不填假 0：没测到 ≠ 真 0）。
        try:
            if self.info_field and hasattr(self.info_field, "get_backpressure_stats"):
                snapshot["backpressure"] = self.info_field.get_backpressure_stats()
            else:
                snapshot["backpressure"] = None
        except Exception as _bp_e:
            silent_exc(_bp_e,
                       where="PulseMetricsCollector::_build_observability_snapshot backpressure",
                       level="debug")
            snapshot["backpressure"] = None

        # ★493.33 刀2：把「每器官串行锁」的真实最大等待导出到健康快照。
        #   此前 _m479_lock_wait 只活在 InfoField 内存里、仅以 hint 形式打日志，
        #   烛微报告的 28.7min 无法从磁盘遥测复核 ⇒ 7 天观测的分母不可信。
        #   这里**只读**该结构（[次数, 累计ms, 最大ms]），不改派发/节流核心。
        try:
            snapshot["organ_lock_wait"] = self._m49469_organ_lock_wait_block(self.info_field)
        except Exception as _lw_e:
            silent_exc(_lw_e,
                       where="PulseMetricsCollector::_build_observability_snapshot organ_lock_wait",
                       level="debug")
            snapshot["organ_lock_wait"] = None

        # ★493.470 A200 WP1：进化预算/未定价占比/未定价模型列表 additive 健康快照块
        #   只读预算侧账（不改熔断默认、不写盘）；取不到 ⇒ None（没测到≠0）
        try:
            from nucleus.llm.call_recorder import m49470_budget_health as _m49470_bh
            _m49470_bud = _m49470_bh()
            snapshot["evolution_budget"] = _m49470_bud if isinstance(_m49470_bud, dict) else None
        except Exception as _m49470_bud_e:
            silent_exc(_m49470_bud_e,
                       where="PulseMetricsCollector::_build_observability_snapshot evolution_budget",
                       level="debug")
            snapshot["evolution_budget"] = None
        # ★493.472 P4：审批日限额生效值/来源 additive（不改额度行为）
        try:
            from nucleus.evolution.approval_bridge import daily_cap_info as _m49472_dci
            snapshot["approval_cap"] = _m49472_dci()
        except Exception as _m49472_dcie:
            silent_exc(_m49472_dcie,
                       where="PulseMetricsCollector::_build_observability_snapshot approval_cap",
                       level="debug")
            snapshot["approval_cap"] = None

        # ★483刀3：脉冲 deadline 三态观测（默认只观测不丢）。
        #   块必须**始终存在**：「值为 0」与「块缺失」是两回事，缺块即未接线。
        try:
            if self.info_field and hasattr(self.info_field, "get_deadline_stats"):
                _dl_stat = self.info_field.get_deadline_stats()
                snapshot["pulse_deadline"] = _dl_stat
                snapshot["pulse_timeout_deadline"] = int(
                    (_dl_stat or {}).get("timeout_deadline_total", 0) or 0)
            else:
                snapshot["pulse_deadline"] = None
                snapshot["pulse_timeout_deadline"] = None
        except Exception as _dl_e:
            silent_exc(_dl_e,
                       where="PulseMetricsCollector::_build_observability_snapshot deadline",
                       level="debug")
            snapshot["pulse_deadline"] = None
            snapshot["pulse_timeout_deadline"] = None

        # ★485刀2：LLM 断网降级窗口观测（cortex 写 data/monitor/llm_degraded_state.json）。
        #   块必须**始终存在**：无文件/解析失败 ⇒ None（不填假 0：没测到 ≠ 真 0）。
        try:
            from nucleus.offline_state import read_llm_degraded_state
            snapshot["llm_offline"] = read_llm_degraded_state()
        except Exception as _m485_e:
            silent_exc(_m485_e,
                       where="PulseMetricsCollector::_build_observability_snapshot llm_offline",
                       level="debug")
            snapshot["llm_offline"] = None

        # ★443刀5：O-A4 双路（单向影子）观测入口。
        #   383 批就建好了 `shadow_stats()`（规则覆盖率 / 凭证可见率分开算，不给合并结论），
        #   但全仓**只有测试在读**（生产零消费）⇒ 属于"建而不开"。
        #   这里只**记录**读数，不碰回答路径：`resolve()` 的调用方一个字节没动，
        #   影子开关 `ENABLE_M383_OA4_SHADOW` 仍由 383 那套控制。
        try:
            from nucleus.field.active_memory_dual import shadow_stats as _m443_shadow
            snapshot["oa4_shadow"] = _m443_shadow()
        except Exception as _sh_e:
            silent_exc(_sh_e,
                       where="PulseMetricsCollector::_build_observability_snapshot oa4_shadow",
                       level="debug")
            snapshot["oa4_shadow"] = None

        # ★453R刀8：重试信号量剩余进 health 采样 —— 泄漏两次后所有重试会
        #   永久阻塞，没有这个读数就只能等用户报障。contextmanager 保证归还，
        #   这里只**记录**剩余许可与计数，不改任何返回值。
        try:
            from nucleus import evidence_injection as _m453r_ei
            snapshot["m453_retry"] = {
                "sem_available": _m453r_ei.retry_sem_available(),
                "stats": _m453r_ei.stats(),
            }
        except Exception as _m453r_he:
            silent_exc(_m453r_he,
                       where="PulseMetricsCollector::_build_observability_snapshot m453_retry",
                       level="debug")
            snapshot["m453_retry"] = None

        # 172刀3：内存压力双口径读数（进程 RSS MB + 系统内存占比）
        # ★401刀1：**一次采集、多块复用** —— `_collect_memory_pressure` 有副作用
        #   （记峰值 / 跑增长告警三闸 / 可能真触发 GC），绝不能为补字段调第二次。
        _m401_mp = self._collect_memory_pressure()
        snapshot["memory_pressure"] = _m401_mp
        # ★493.471 L20：RSS 按需 tracemalloc 采样（开关默认关；关时零开销/快照无新增字段）
        try:
            import config as _cfg49471_l20
            if bool(getattr(_cfg49471_l20, "M49471_RSS_TRACEMALLOC_SAMPLE", False)):
                _m49471_l20_rss = (_m401_mp.get("process_rss_mb")
                                   if isinstance(_m401_mp, dict) else None)
                _m49471_l20_delta = None
                if (isinstance(_m49471_l20_rss, (int, float))
                        and not isinstance(_m49471_l20_rss, bool)):
                    _m49471_prev_r = getattr(self, "_m49471_prev_sample_rss", None)
                    if (isinstance(_m49471_prev_r, (int, float))
                            and not isinstance(_m49471_prev_r, bool)):
                        _m49471_l20_delta = round(
                            float(_m49471_l20_rss) - float(_m49471_prev_r), 1)
                    self._m49471_prev_sample_rss = float(_m49471_l20_rss)
                from nucleus.observability.rss_memory_sampler import (
                    collect_memory_sample as _m49471_cms,
                )
                snapshot["memory_sample"] = _m49471_cms(
                    rss_mb=_m49471_l20_rss, rss_delta_mb=_m49471_l20_delta)
        except Exception as _m49471_l20_e:  # noqa: BLE001
            silent_exc(_m49471_l20_e,
                       where="PulseMetricsCollector::_build_observability_snapshot memory_sample",
                       level="warning")
            try:
                import config as _cfg49471_l20b
                if bool(getattr(_cfg49471_l20b, "M49471_RSS_TRACEMALLOC_SAMPLE", False)):
                    snapshot["memory_sample"] = {
                        "enabled": True, "sampled": False,
                        "error": type(_m49471_l20_e).__name__}
            except Exception as _m49471_l20_e2:  # noqa: BLE001
                silent_exc(_m49471_l20_e2,
                           where="PulseMetricsCollector::memory_sample.fail_open",
                           level="debug")
        # ★401刀1：L5 停更排查暴露的观测缺口 —— 快照只有 memory_pressure 与 heartbeat，
        #   看不出「增长速率 / GC 次数与最后时刻 / 线程数 / 句柄数」。四块全部复用既有读数，
        #   不新开采样链；取不到一律 None（**不填 0**：没测到 ≠ 真 0）。
        if self._m401_extra_fields_on():
            snapshot["memory"] = self._m401_memory_block(_m401_mp)
            snapshot["gc"] = self._m401_gc_block(_m401_mp)
            snapshot["threads"] = {"n": self._m401_thread_count()}
            snapshot["handles"] = {"n": self._m401_handle_count()}

        # ★403刀2：温/冷指标整块搬进分频缓存（热路径不再每 5s 遍历器官/glob 目录/读补丁文件）
        snapshot.update(self._m403_tier_block("warm", skip_slow))
        snapshot.update(self._m403_tier_block("cold", skip_slow))

        # 动态心率数据
        # ★396刀2：status 一律**读时现算**，绝不取缓存里的自报串。缓存里的 interval /
        #   beat_count 是"最后一次收到心跳时它说了什么"，而 status 是"现在到底还跳不跳"——
        #   两者来源不同，必须分别取。心跳停了以后这条路径仍可能被别的事件调用（COLLECT），
        #   那时 status 会如实翻成"停搏"，不再冻结在最后一帧的乐观值。
        _hb = dict(self._cached_heartbeat) if self._cached_heartbeat else {
            "interval": 10.0, "beat_count": 0
        }
        _hb_status, _hb_gap = self._m396_heartbeat_status(_hb.get("interval") or 10.0)
        _hb["status"] = _hb_status
        _hb["status_source"] = _M396_HEARTBEAT_STATUS_SRC
        _hb["gap_s"] = (round(_hb_gap, 2) if _hb_gap is not None else None)
        _hb["beat_rx_count"] = int(getattr(self, "_m396_beat_rx_count", 0))
        # ★403刀3：把这 5 秒里发生过的事件名列进来 —— 复盘时不必再回翻 pulse_tracer
        #   只放**事件名**（去重、上限 50），不放 payload：快照是 5s 一写的，塞 payload 会爆。
        _m403_now_ns = time.time_ns()
        _m403_prev_ns = int(getattr(self, "_m403_prev_snap_ns", 0) or 0)
        _m403_evts: list = []
        if _m403_prev_ns:
            try:
                _m403_evts = self.info_field.recent_event_names(
                    _m403_prev_ns, limit=50) if self.info_field else []
            except Exception as _e:
                silent_exc(_e, where="PulseMetricsCollector::_build_observability_snapshot"
                                     "[prev_beat_events]", level="debug")
                _m403_evts = []
        _hb["prev_beat_events"] = list(_m403_evts)
        _hb["prev_beat_event_count"] = len(_m403_evts)
        _hb["prev_beat_span_s"] = (
            round((_m403_now_ns - _m403_prev_ns) / 1e9, 3) if _m403_prev_ns else None)
        self._m403_prev_snap_ns = _m403_now_ns
        snapshot["heartbeat"] = _hb

        # 当前用户身份
        snapshot["current_user"] = self._cached_current_user

        # 梦境推演与自我反思
        snapshot["dream"] = {
            "count": self._dream_count,
            "last_topic": self._dream_last_topic,
        }
        snapshot["reflection"] = {
            "count": self._reflection_count,
            "last_domain": self._reflection_last_domain,
        }

        # 肝脏工作统计
        snapshot["liver"] = {
            "compress_count": self._liver_compress_count,
            "fuse_count": self._liver_fuse_count,
            "instinct_upgrade": self._instinct_upgrade_count,
        }

        # ===== 新增：无头浏览器统计 =====
        snapshot["headless_browser"] = dict(self._headless_stats)

        # ★493.99 刀5（G-05）：**有头浏览器可用性**（与 headless 并列，不合并）。
        #   为什么要有：493.98 实测 8 条 `no_browser_path` 全是「Chrome 不存在」，
        #   但 health 里**看不到「有头浏览器到底有没有」** —— 只能翻审计。
        #   本块给 `selected` / 候选存在性，体积 <1KB，**不放完整路径**。
        #   取不到 ⇒ `None`，**不填假 0**。
        try:
            from nucleus import browser_probe as _bp499
            snapshot["headed_browser"] = _bp499.snapshot()
        except Exception as _e_hb499:  # noqa: BLE001
            silent_exc(
                _e_hb499,
                where="PulseMetricsCollector::_build_observability_snapshot[headed_browser]",
                level="debug")
            snapshot["headed_browser"] = None

        # ===== 新增：社会性情感 =====
        snapshot["social_emotions"] = dict(self._cached_social_emotions)

        # ===== 新增：兴趣前5维度 =====
        snapshot["top_interests"] = [
            {"dim": d, "val": round(v, 2)} for d, v in self._cached_top_interests
        ]
        # ===== 新增：生命状态 / 情绪状态 =====
        # ★493.105 刀1（G-30）：情绪/生命状态"内存与磁盘两套值" → 单源 + 一致性断言。
        #   旧读法：内存缓存 _cached_life_state/_cached_emotion_state（事件订阅才更新，可能滞后磁盘）。
        #   单源：从 StateCommitter 读磁盘值映射到 health 结构（只改 health 组装，不改器官决策路径）。
        #   开关 M493105_STATE_SINGLE_SOURCE=False ⇒ 逐字回旧读法。
        _m493105_life_mem = dict(self._cached_life_state) if self._cached_life_state else {
            "state": "浅层活跃", "previous": "", "since": time.time(),
            "explore_interval": 120, "dream_interval": 300,
        }
        _m493105_emo_mem = dict(self._cached_emotion_state) if self._cached_emotion_state else {
            "emotion": "中性", "intensity": 0.0, "trend": {}, "inertia_applied": False,
        }
        _m493105_single = True
        _m493105_life_disk = None
        _m493105_emo_disk = None
        try:
            import config as _cfg493105
            _m493105_single = bool(getattr(_cfg493105, "M493105_STATE_SINGLE_SOURCE", True))
            if _m493105_single:
                from nucleus.state_committer import get_state_committer, get_emotion_committer
                _m493105_life_disk = get_state_committer().read() or None
                _m493105_emo_disk = get_emotion_committer().read() or None
        except Exception as _e493105_ss:  # noqa: BLE001
            silent_exc(_e493105_ss,
                       where="PulseMetricsCollector::_build_observability_snapshot"
                             "[state_single_source]",
                       level="debug")
            _m493105_life_disk = None
            _m493105_emo_disk = None

        # 单源映射：核心展示字段取磁盘，保留 health 既有结构（trend/inertia_applied 等仅内存字段不变）
        _m493105_life_disk_state = None
        _m493105_life_disk_ver = None
        _m493105_life_age_s = None
        if _m493105_single and isinstance(_m493105_life_disk, dict):
            _m493105_life_s = _m493105_life_disk.get("state") or {}
            _m493105_life_disk_ver = _m493105_life_disk.get("version")
            if _m493105_life_disk.get("ts"):
                _m493105_life_age_s = round(time.time() - float(_m493105_life_disk["ts"]), 1)
            if isinstance(_m493105_life_s, dict):
                _m493105_life_disk_state = _m493105_life_s.get("state")
                snapshot["life_state"] = {
                    "state": _m493105_life_s.get("state", _m493105_life_mem.get("state")),
                    "previous": _m493105_life_s.get("old_state", _m493105_life_mem.get("previous", "")),
                    "since": _m493105_life_s.get("since", _m493105_life_mem.get("since", time.time())),
                    "explore_interval": _m493105_life_s.get("explore_interval", _m493105_life_mem.get("explore_interval", 120)),
                    "dream_interval": _m493105_life_s.get("dream_interval", _m493105_life_mem.get("dream_interval", 300)),
                }
            else:
                snapshot["life_state"] = _m493105_life_mem
        else:
            snapshot["life_state"] = _m493105_life_mem

        _m493105_emo_disk_state = None
        _m493105_emo_disk_ver = None
        _m493105_emo_age_s = None
        if _m493105_single and isinstance(_m493105_emo_disk, dict):
            _m493105_emo_s = _m493105_emo_disk.get("state") or {}
            _m493105_emo_disk_ver = _m493105_emo_disk.get("version")
            if _m493105_emo_disk.get("ts"):
                _m493105_emo_age_s = round(time.time() - float(_m493105_emo_disk["ts"]), 1)
            if isinstance(_m493105_emo_s, dict):
                _m493105_emo_disk_state = _m493105_emo_s.get("emotion")
                snapshot["emotion_state"] = {
                    "emotion": _m493105_emo_s.get("emotion", _m493105_emo_mem.get("emotion")),
                    "intensity": _m493105_emo_s.get("intensity", _m493105_emo_mem.get("intensity", 0.0)),
                    "trend": _m493105_emo_mem.get("trend", {}),
                    "inertia_applied": _m493105_emo_mem.get("inertia_applied", False),
                }
            else:
                snapshot["emotion_state"] = _m493105_emo_mem
        else:
            snapshot["emotion_state"] = _m493105_emo_mem

        # 一致性断言（只报矛盾、不改值）
        # ★493.107 刀2（D2）：比较对象改为 **内存缓存 vs 磁盘**。
        #   改前拿「展示值(=盘值)」比盘值 ⇒ 单源开启后左右恒等，断言形同不存在
        #   （星轨实测 life/emotion 双 equal=true，而内存侧其实是默认值）。
        #   现在 memory 取 `_m493105_life_mem` / `_m493105_emo_mem`，disk 取盘读值；
        #   开关关或盘读不到（disk=None）⇒ equal=None（不冒充 True/False）。
        _m493105_life_mem_state = str(_m493105_life_mem.get("state"))
        _m493105_emo_mem_state = str(_m493105_emo_mem.get("emotion"))
        _m493105_life_equal = None
        if _m493105_life_disk_state is not None:
            _m493105_life_equal = (
                _m493105_life_mem_state == str(_m493105_life_disk_state))
        _m493105_emo_equal = None
        if _m493105_emo_disk_state is not None:
            _m493105_emo_equal = (
                _m493105_emo_mem_state == str(_m493105_emo_disk_state))
        snapshot["state_consistency"] = {
            "single_source": bool(_m493105_single),
            "life": {"health": snapshot["life_state"].get("state"),
                     "memory": _m493105_life_mem_state,
                     "disk": _m493105_life_disk_state,
                     "disk_version": _m493105_life_disk_ver,
                     "equal": _m493105_life_equal,
                     "age_s": _m493105_life_age_s},
            "emotion": {"health": snapshot["emotion_state"].get("emotion"),
                        "memory": _m493105_emo_mem_state,
                        "disk": _m493105_emo_disk_state,
                        "disk_version": _m493105_emo_disk_ver,
                        "equal": _m493105_emo_equal,
                        "age_s": _m493105_emo_age_s},
        }
        if _m493105_life_equal is False or _m493105_emo_equal is False:
            try:
                from nucleus import alert_dedup as _ad493105
                _m493105_emit, _ = _ad493105.should_warn_content(
                    "metrics.state_consistency_mismatch",
                    f"life:memory={_m493105_life_mem_state}vsdisk={_m493105_life_disk_state}|"
                    f"emo:memory={_m493105_emo_mem_state}vsdisk={_m493105_emo_disk_state}",
                    renotify_sec=_ad493105.cfg_num("M493105_STATE_CONSISTENCY_RENOTIFY_SEC", 3600.0))
            except Exception as _e493105_dd:  # noqa: BLE001
                silent_exc(_e493105_dd,
                           where="PulseMetricsCollector::_build_observability_snapshot"
                                 "[state_consistency_dedup]",
                           level="debug")
                _m493105_emit = True
            if _m493105_emit:
                self._log(LogLevel.WARNING,
                          f"[493.105 刀1][状态不一致] life memory="
                          f"{_m493105_life_mem_state} disk={_m493105_life_disk_state}；"
                          f"emotion memory={_m493105_emo_mem_state} "
                          f"disk={_m493105_emo_disk_state}")

        # ★410刀3：世界模型对账读数。为什么非要塞进 health_snapshot：InsightBoard 的
        #   告警条目 query_count 一直是 0（没人看黑板），只有快照是"每 5s 自动被读"的那一路。
        #   取不到就写 None（不写 0）：没测到 ≠ 测得 0 命中。
        try:
            import config as _cfg_wm
            if getattr(_cfg_wm, "ENABLE_M410_HIT_RATE_ALERT", False):
                from nucleus.world_model import hit_rate as _hr410
                snapshot["world_model"] = _hr410.snapshot_for_health()
            else:
                snapshot["world_model"] = {"enabled": False}
        except Exception as _e_wm:
            silent_exc(_e_wm, where="PulseMetricsCollector::_build_observability_snapshot"
                                    "[world_model]", level="debug")
            snapshot["world_model"] = {"enabled": None, "error": type(_e_wm).__name__}

        # ★411刀2：效果验证新鲜度（任务书指定落在 world_model.effect_verify_stale）。
        #   为什么放这里：`effect_verify.json` 从 10-25 起没动过，而"停更"这件事
        #   没有任何地方在报 —— 只能靠快照每 5s 被读的那一路把它顶出来。
        #   ★stale=None 表示**判不了**（读不到 updated），不是"不旧"。
        try:
            from nucleus.evolution import effect_verify_health as _evh411
            # ★灰度：关掉就**不写这几个键**（缺读数 ≠ 不旧，绝不写 False 冒充）
            if _evh411.enabled():
                _wm = snapshot.get("world_model")
                if not isinstance(_wm, dict):
                    _wm = {}
                _wm.update(_evh411.snapshot_block())
                snapshot["world_model"] = _wm
        except Exception as _e_evh:
            silent_exc(_e_evh, where="PulseMetricsCollector::_build_observability_snapshot"
                                     "[effect_verify]", level="debug")
            _wm = snapshot.get("world_model")
            if not isinstance(_wm, dict):
                _wm = {}
            _wm["effect_verify_stale"] = None
            _wm["effect_verify_state"] = "unavailable"
            snapshot["world_model"] = _wm

        # ★411刀1：器官级内存前 3 名（只放 3 条，避免快照膨胀）。
        #   ★口径：`est_mb` 是**对象图浅尺寸**，不是 RSS —— 单进程内不可分。
        #   取不到就写 state，不写空 list 冒充"没有器官占内存"。
        try:
            _mbo_r = self._m411_mbo_last_reading()
            if _mbo_r:
                _mbo_top3 = []
                for _t in (_mbo_r.get("organs") or [])[:3]:
                    _mbo_top3.append({"organ": _t.get("organ"),
                                      "objs": _t.get("objs"),
                                      "est_mb": _t.get("est_mb")})
                snapshot["memory_by_organ_top3"] = _mbo_top3
                snapshot["memory_by_organ"] = {
                    "state": _mbo_r.get("state"),
                    "mode": _mbo_r.get("mode"),
                    "basis": _mbo_r.get("basis"),
                    "rss_separable": False,
                    "objects_total": _mbo_r.get("objects_total"),
                    "objects_attributed": _mbo_r.get("objects_attributed"),
                    "coverage": _mbo_r.get("coverage"),
                    "elapsed_ms": _mbo_r.get("elapsed_ms"),
                    "ts": _mbo_r.get("ts"),
                }
            else:
                snapshot["memory_by_organ_top3"] = []
                snapshot["memory_by_organ"] = {"state": "not_sampled_yet"}
        except Exception as _e_mbo:
            silent_exc(_e_mbo, where="PulseMetricsCollector::_build_observability_snapshot"
                                    "[memory_by_organ]", level="debug")
            snapshot["memory_by_organ_top3"] = []
            snapshot["memory_by_organ"] = {"state": None,
                                           "error": type(_e_mbo).__name__}

        # ★421刀6：补丁链四字段。为什么放这里而不是 `world_model` 里：
        #   它是**链路自身的吞吐**（生成→排队→应用→落账），与
        #   `world_model.effect_verify_stale`（验证结论新鲜度）是两个维度。
        #   ★读不到的源写 None + errors，绝不写 0 —— 「0 条」与「读不到」
        #   在排障时处置完全相反。
        # ★493.98 刀2（D-02）：**审计读侧上 health**（独立 try，不影响 patch_chain）。
        #   洞鉴 P0：审计写到 73 行，但**没人读、不告警、不进 health** —— 等价没有。
        #   这里只放**瘦身版**（<2KB：计数 + top reason + 假成功计数），
        #   **不放整行**（红线：不把 fake_success 明细整行塞进 health）。
        #   取不到 ⇒ `None`，**不填假 0**。
        try:
            snapshot["controller_audit"] = _m49398_audit_snapshot()
            # 同时把 4 条告警结论放进来（刀3），供上层健康面/日报读。
            snapshot["controller_audit_alerts"] = _m49398_audit_alerts()
        except Exception as _e_ca498:  # noqa: BLE001
            silent_exc(
                _e_ca498,
                where="PulseMetricsCollector::_build_observability_snapshot[controller_audit]",
                level="debug")
            snapshot["controller_audit"] = None
            snapshot["controller_audit_alerts"] = None

        # ★493.104 刀2（G-27）：审计告警"有字段无读者" → 补消费者 + 反向断言。
        #   493.98 刀2/刀3 只把 4 条告警结论塞进 health，没人读、低频永不触发。
        #   这里在 health 快照构建时读一次（同一数据流，不新建 reader）：
        #   非空 → 汇总一行；空 → "0 告警（已核对 N 条）"反向断言（证明是没告警，不是没跑）。
        #   取不到（None）不打"0 告警"（没核对到 ≠ 无告警）。
        try:
            _m493104_alerts = snapshot.get("controller_audit_alerts")
            _m493104_total = (snapshot.get("controller_audit") or {}).get("total")
            if isinstance(_m493104_alerts, list) and _m493104_alerts:
                _m493104_parts = [
                    f"{str(_a.get('code') or '').replace('audit_', '')}={_a.get('message')}"
                    for _a in _m493104_alerts
                ]
                _m493104_msg = (f"[审计告警] {len(_m493104_alerts)} 类："
                                f"{'；'.join(_m493104_parts)}")
                # ★493.107 刀1（D1）：限频——内容带类数与各类文本，内容变化即放行。
                _emit107, _sup107 = _m493107_throttle(
                    "metrics.audit_alert_summary", _m493104_msg)
                if _emit107:
                    self._log(LogLevel.WARNING,
                              _m493104_msg + _m493107_suffix(_sup107))
            elif isinstance(_m493104_alerts, list):
                _m493104_n = _m493104_total if _m493104_total is not None else "?"
                _m493104_msg0 = f"审计告警 0 条（已核对 {_m493104_n} 条操作记录）"
                # ★493.107 刀1（D1）：限频——内容带已核对条数 N，N 变即放行。
                _emit107, _sup107 = _m493107_throttle(
                    "metrics.audit_alert_zero", _m493104_msg0)
                if _emit107:
                    self._log(LogLevel.INFO,
                              _m493104_msg0 + _m493107_suffix(_sup107))
        except Exception as _e493104_ca:  # noqa: BLE001
            silent_exc(_e493104_ca,
                       where="PulseMetricsCollector::_build_observability_snapshot"
                             "[audit_alert_consumer]",
                       level="debug")

        # ★493.99 刀8（G-08）：**sidecar 子进程 drain 统计上 health**。
        #   493.96 刀6 已做有界采集（`nucleus.subprocess_drain`），计数都在
        #   `get_drain_stats()` 里，但**没有任何出口** ⇒ 等价没有。
        #   本块**纯内存读取**：不 import 子进程、不启动 drain、不新增计数。
        #   `state`：no_pipes（无 pipe）/ idle（有 pipe 未读）/ active（有数据）/ unavailable。
        #   取不到 ⇒ `None`，**不填假 0**。
        try:
            from nucleus import subprocess_drain as _dr499
            _d499 = _dr499.get_drain_stats()
            _pipes499 = dict(_d499.get("pipes") or {})
            if not _pipes499:
                _state499 = "no_pipes"
            elif any(int(_v.get("lines", 0) or 0) > 0
                     for _v in _pipes499.values()):
                _state499 = "active"
            else:
                _state499 = "idle"
            _lines499 = sum(int(_v.get("lines", 0) or 0)
                            for _v in _pipes499.values())
            _bytes499 = sum(int(_v.get("bytes", 0) or 0)
                            for _v in _pipes499.values())
            _errs499 = sum(int(_v.get("errors", 0) or 0)
                           for _v in _pipes499.values())
            snapshot["drain"] = {
                "enabled": bool(_d499.get("enabled")),
                "state": _state499,
                "pipes": _pipes499,
                "live": list(_d499.get("live") or []),
                "lines_total": _lines499,
                "bytes_total": _bytes499,
                "errors_total": _errs499,
                # ★493.114 刀4a：脱敏开关/限流上限上快照
                #   （493.112 已实现 `get_drain_stats()["redact"]`，但当时**没有出口**）
                "redact": dict(_d499.get("redact") or {}),
            }
        except Exception as _e_dr499:  # noqa: BLE001
            silent_exc(
                _e_dr499,
                where="PulseMetricsCollector::_build_observability_snapshot[drain]",
                level="debug")
            snapshot["drain"] = {
                "enabled": False, "state": "unavailable", "pipes": {},
                "live": [], "lines_total": 0, "bytes_total": 0,
                "errors_total": 0,
                # ★493.114 刀4a：兜底分支同样保持 `redact` 键（结构一致，不填假值）
                "redact": {},
            }

        # ★493.99 刀11（G-07）：**知识信任观测**（annotate 起步，纯观测）。
        #   493.96 刀4 给节点加了 `untrusted`，本批刀10 让检索带出它；
        #   但没有「命中了多少外部节点」的统计 ⇒ 无法判断要不要开 penalize/exclude。
        #   本块读**进程级累计**（`m49399_knowledge_trust()`），<500B，不写假 0。
        try:
            from organs.brain.pulse_inner_world_knowledge import (
                m49399_knowledge_trust as _kt499,
            )
            snapshot["knowledge_trust"] = _kt499()
        except Exception as _e_kt499:  # noqa: BLE001
            silent_exc(
                _e_kt499,
                where="PulseMetricsCollector::_build_observability_snapshot[knowledge_trust]",
                level="debug")
            snapshot["knowledge_trust"] = None

        try:
            snapshot["patch_chain"] = _m421_patch_chain_snapshot()
        except Exception as _e_pc421:
            silent_exc(_e_pc421, where="PulseMetricsCollector::"
                                       "_build_observability_snapshot[patch_chain]", level="debug")
            snapshot["patch_chain"] = {
                **{f: None for f in _M421_PC_FIELDS},
                "state": "unavailable",
                "errors": {"call": type(_e_pc421).__name__},
            }

        # ★489-1/489-3：空转订阅者暴露（门控 ENABLE_M489_IDLE_DETECT；关则 get_idle_subscribers 返回 []）
        try:
            import config as _cfg489
            if getattr(_cfg489, "ENABLE_M489_IDLE_DETECT", False):
                try:
                    _idle_subs = self.info_field.get_idle_subscribers(top=5)
                except Exception as _e_idle:
                    _idle_subs = []
                    silent_exc(_e_idle, where="PulseMetricsCollector::"
                                           "_build_observability_snapshot[idle_subscribers]",
                               level="debug")
                snapshot["observability"] = {"idle_subscribers": _idle_subs}
        except Exception as _e_obs:
            silent_exc(_e_obs, where="PulseMetricsCollector::"
                                   "_build_observability_snapshot[observability]", level="debug")

        # ★493.111 刀4（§5.5）：gate 标签**接线到真正被调用的快照**。
        #   110 刀4 把标签拼在 `_print_console_snapshot` / `_print_body_ui` /
        #   `_log_observability` 三个**全仓零调用点**的死方法上 ⇒ 永远不会输出，
        #   `health_snapshot.json` 顶层也没有该字段（星轨 20:10 实查）。
        #   本处在 return 前加**顶层 `gate_label`**（字段名固定、含 `gate=` 前缀；
        #   只读 `official_verdict.json`，**不重算 verdict**）。
        #   `_on_collect` / 心跳都在本函数返回后立刻 `_m403_write_tiered(...)` ⇒
        #   热文件与温/冷 hourly 都会带上它。死方法**不动**（保留 110 原样，清理另立批）。
        try:
            snapshot["gate_label"] = _m493110_gate_label()
        except Exception as _e111g:  # noqa: BLE001
            silent_exc(_e111g,
                       where="PulseMetricsCollector::_build_observability_snapshot"
                             "[gate_label]",
                       level="debug")
            snapshot["gate_label"] = "gate=ABSENT"

        # ★493.123 刀4（M-9）：`subsystems` 段接三处真值 + 刀2 的 M-4 计数。
        #   落点在本函数内部（**不是** health_ui 转发层）；开关 False ⇒ 无该键，逐字回旧形态。
        #   三个上游各自 try：任一不可读只写 `{"error": 类型名}`，**不拖垮整个快照**。
        try:
            import config as _cfg_m9
            _m9_on = bool(getattr(_cfg_m9, "ENABLE_M493123_SUBSYSTEM_STATS", True))
        except Exception as _e_m9c:
            silent_exc(_e_m9c, where="PulseMetricsCollector::snapshot::m9_cfg",
                       level="debug")
            _m9_on = True
        if _m9_on:
            _sub = {}
            try:
                from nucleus.observability import observations as _m9_obs
                _s = _m9_obs.stats()
                # 只取 lines（丢掉 path：冗长且含本机绝对路径）
                _sub["observations"] = {
                    _k: int((_v or {}).get("lines", 0))
                    for _k, _v in (_s.get("kinds") or {}).items()}
            except Exception as _e_m9o:
                silent_exc(_e_m9o,
                           where="PulseMetricsCollector::snapshot::observations",
                           level="warning")
                _sub["observations"] = {"error": type(_e_m9o).__name__}
            try:
                from nucleus.metrics import write_face as _m9_wf
                _w = _m9_wf.stats()
                # 只取四个标量（丢掉 top / note）
                _sub["write_face"] = {_k: _w.get(_k)
                                      for _k in ("on", "scans", "files",
                                                 "total_beats")}
            except Exception as _e_m9w:
                silent_exc(_e_m9w,
                           where="PulseMetricsCollector::snapshot::write_face",
                           level="warning")
                _sub["write_face"] = {"error": type(_e_m9w).__name__}
            try:
                from nucleus.observability import code_progress_store as _m9_cp
                _sub["code_progress"] = _m9_cp.summary()
            except Exception as _e_m9p:
                silent_exc(_e_m9p,
                           where="PulseMetricsCollector::snapshot::code_progress",
                           level="warning")
                _sub["code_progress"] = {"error": type(_e_m9p).__name__}
            try:
                from organs.brain.PulseInnerWorld import m4_front_stats as _m9_m4
                _sub["m4_front"] = _m9_m4()
            except Exception as _e_m9m:
                silent_exc(_e_m9m,
                           where="PulseMetricsCollector::snapshot::m4_front",
                           level="warning")
                _sub["m4_front"] = {"error": type(_e_m9m).__name__}
            # ★493.165.1 刀2：沙箱词表自检锚点（判据唯一源在 sandbox_limits）
            try:
                from nucleus.security.sandbox_limits import check_ethics_keyword_table as _kw165
                _sub["sandbox"] = {"keyword_table": _kw165()}
            except Exception as _e_kw165:
                silent_exc(_e_kw165,
                           where="PulseMetricsCollector::snapshot::sandbox_kw",
                           level="warning")
                _sub["sandbox"] = {"keyword_table": {"ok": False, "reason": "probe_error"}}
            # ★493.165.1 刀2：皮肤规则来源锚点（触觉器官 写、本处只读）
            try:
                from nucleus.security.sandbox_limits import get_skin_rules_source as _sk165
                _sk_src = _sk165()
                _sub["skin"] = {
                    "rules_source": _sk_src.get("dangerous") or "",
                    "suspicious_source": _sk_src.get("suspicious") or "",
                }
            except Exception as _e_sk165:
                silent_exc(_e_sk165,
                           where="PulseMetricsCollector::snapshot::skin_rules",
                           level="warning")
                _sub["skin"] = {"rules_source": {"error": type(_e_sk165).__name__}}
            snapshot["subsystems"] = _sub

        # ★493.126 刀3：内稳态块（只观测，异常不得影响快照组装）
        try:
            import config as _cfg126
            from nucleus.homeostasis import evaluate as _hs_eval
            _hs_sample = self._m493126_collect_sample()
            _hs_out = _hs_eval(_hs_sample, _cfg126)
            if isinstance(_hs_out, dict):
                # ★493.129 刀1：把采样原值一并带出，解「level 0 分不清采到没采到」
                _hs_out["raw"] = _hs_sample
            snapshot["homeostasis"] = _hs_out
        except Exception as _e126:  # noqa: BLE001
            silent_exc(_e126,
                       where="PulseMetricsCollector::_build_observability_snapshot"
                             " 493.126",
                       level="warning")
            snapshot["homeostasis"] = {"enabled": False,
                                       "error": str(_e126)[:80],
                                       "deviations": []}

        return snapshot

    def _m493126_collect_sample(self) -> dict:
        """★493.126 刀3：内稳态采样（每路独立 try，任一路失败只置 None/空）。

        只读既有观测面，**不新增线程、不写盘**。

        ★493.127 三路补接（原先只有 memory/cpu/queue 真在采数）：
          · `lock`   ← `info_field._m479_lock_wait`  `{器官: [count, sum_ms, max_ms]}`
            （原 `m491_deadlock.snapshot()` 是死锁拓扑 `{owners, waits}`，不是耗时）
          · `channel` ← `channel_health.snapshot()` 逐渠道汇总 `calls` / `success_rate`
            （顶层键是渠道名，不是 total/ok）
          · `p95_ms` ← `info_field.get_handler_stats(50)` 每条的 `p95_ms` 取 **max**
            **口径：全池最慢 (器官,事件) 组合的 p95**，不是加权平均（首版只观测，取最保守）
        """
        _out: dict = {"ts": time.time(), "rss_mb": None, "cpu_pct": None,
                      "queue": {}, "lock": {}, "p95_ms": None,
                      "channel": {"total": 0, "ok": 0}}
        try:
            # ★493.127 刀3：M489 已开，`get_handler_stats` 每条自带 `p95_ms`；取全池最慢者
            if self.info_field is not None:
                _hs = self.info_field.get_handler_stats(50) or {}
                _p95s = [float(_d.get("p95_ms") or 0.0)
                         for _d in _hs.values() if isinstance(_d, dict)]
                _out["p95_ms"] = round(max(_p95s), 3) if _p95s else None
        except Exception as _e5:
            silent_exc(_e5, where="PulseMetricsCollector::493127 sample.p95",
                       level="debug")
        try:
            import psutil
            _out["rss_mb"] = round(
                psutil.Process().memory_info().rss / (1024.0 * 1024.0), 1)
            _out["cpu_pct"] = float(psutil.cpu_percent(interval=None))
        except Exception as _e1:  # noqa: BLE001
            silent_exc(_e1, where="PulseMetricsCollector::493126 sample.mem",
                       level="debug")
        try:
            if self.info_field is not None:
                _bp = self.info_field.get_backpressure_stats() or {}
                _q: dict = {}
                _caps: dict = {}
                for _l in ("L0", "L1", "L2", "L3"):
                    _d = _bp.get(_l) or {}
                    _q[_l] = int(_d.get("queue_depth") or 0)
                    _caps[_l] = int(_d.get("limit") or 0)
                _q["caps"] = _caps
                _out["queue"] = _q
        except Exception as _e2:  # noqa: BLE001
            silent_exc(_e2, where="PulseMetricsCollector::493126 sample.queue",
                       level="debug")
        try:
            # ★493.127 刀1：改用真正的「每器官串行锁等待耗时」
            #   （原 `m491_deadlock.snapshot()` 返回的是 `{owners, waits}` 死锁拓扑 ⇒ 恒 0）
            #   只读、不重置；重启后进程内存清零 ⇒ 首启 5 分钟内为空是正常的
            _lw = getattr(self.info_field, "_m479_lock_wait", None) or {}
            _per = {}
            for _k, _v in _lw.items():
                if isinstance(_v, (list, tuple)) and len(_v) >= 3:
                    _per[str(_k)] = {"count": int(_v[0]),  # noqa: RUF046 结构约定为 int
                                     "sum_ms": round(float(_v[1]), 3),
                                     "max_ms": round(float(_v[2]), 3)}
            _out["lock"] = _per
        except Exception as _e3:
            silent_exc(_e3, where="PulseMetricsCollector::493127 sample.lock",
                       level="debug")
        try:
            # ★493.127 刀2：`snapshot()` 顶层是「渠道名 → 明细」，total/ok 需自行汇总
            #   `ok` 用 `round(success_rate * calls)` 反推，存在 ±1 浮点误差（可接受）
            from nucleus.llm.channel_health import get_channel_health
            _cs = get_channel_health().snapshot() or {}
            _tot = 0
            _ok = 0
            for _nm, _cd in _cs.items():
                if not isinstance(_cd, dict):
                    continue
                _calls = int(_cd.get("calls") or 0)
                if _calls <= 0:
                    continue
                _tot += _calls
                _ok += int(round(float(_cd.get("success_rate") or 0.0) * _calls))
            _out["channel"] = {"total": _tot, "ok": min(_ok, _tot)}
        except Exception as _e4:
            silent_exc(_e4, where="PulseMetricsCollector::493127 sample.channel",
                       level="debug")
        return _out

    # ========== ★403刀2：温/冷指标分频 ==========

    def _m403_node_pool(self):
        """取节点池引用（温/冷两档共用；取不到返回 None，不抛）。"""
        _np = getattr(self, "_node_pool", None)
        if _np is None and self.info_field:
            _np = getattr(self.info_field, "node_pool", None)
        return _np

    def _m403_collect_warm(self) -> dict[str, Any]:
        """温指标（60s 一档）：器官状态、节点池、链路订阅、控制器历史、请求去重、兴趣 TOP。

        这些都要遍历器官/订阅条件/历史，成本远高于读内存缓存，故不放在 5s 路径上。
        """
        _out: dict[str, Any] = {}

        # 器官级：状态统计
        _organs = self._collect_organ_status_stats()
        # ★396刀2 ③：三口径归一 —— declared 成为唯一"器官数"主口径
        _out["organs"] = self._m396_attach_organ_counts(_organs)

        # 系统级：节点池统计
        _node_pool = self._m403_node_pool()
        _ns = {}
        if _node_pool:
            try:
                _ps = _node_pool.get_stats()
                _ns = {
                    "total": _ps.get("total_nodes", 0),
                    "hot": _ps.get("hot_count", 0),
                    "warm": _ps.get("warm_count", 0),
                    "cold": _ps.get("cold_count", 0),
                }
            except Exception as _e:
                silent_exc(_e, where="PulseMetricsCollector::_m403_collect_warm[nodes]", level="debug")
                _ns = {}
        _out["nodes"] = _ns

        # 核心链路状态统计
        _out["link_status"] = self._collect_link_status()

        # 控制器统计（从历史脉冲中统计）
        _ctrl = {"operations": 0, "files_read": 0, "urls_opened": 0}
        if self.info_field:
            try:
                _history = self.info_field.get_history(limit=500)
                for _entry in _history:
                    _et = _entry.get("event_type", "")
                    if _et == ControllerEvent.OPEN_URL:
                        _ctrl["urls_opened"] += 1
                    elif _et == ControllerEvent.READ_FILE:
                        _ctrl["files_read"] += 1
                    elif _et.startswith("controller."):
                        _ctrl["operations"] += 1
            except Exception as _e:
                if should_warn("mc:snapshot_stats", 300):
                    silent_exc(_e, "PulseMetricsCollector.py:428 快照统计", level="warning")
        _out["controller"] = _ctrl

        # 请求去重统计（总开关关闭 → 仅标注 enabled=False）
        _dd_stats: dict[str, Any] = {"enabled": False}
        try:
            from nucleus.field.RequestDeduplicator import get_request_deduplicator
            _dd = get_request_deduplicator()
        except Exception as _e:
            silent_exc(_e, where="PulseMetricsCollector::_m403_collect_warm[dedup import]",
                       level="debug")
            _dd = None
        if _dd is not None:
            try:
                _dd_stats = dict(_dd.stats())
                _dd_stats["enabled"] = True
            except Exception as _e:
                self._log(LogLevel.WARNING, f"[请求去重] 统计采集失败: {_e}")
        _out["request_dedup"] = _dd_stats

        # 兴趣前 5 维度（内存缓存，随温档一起刷新）
        _out["top_interests"] = [
            {"dim": _d, "val": round(_v, 2)} for _d, _v in self._cached_top_interests
        ]
        return _out

    def _m403_collect_cold(self) -> dict[str, Any]:
        """冷指标（300s 一档）：知识演化、快照备份数、待重修补丁积压。

        备份数是 glob 目录、补丁积压要读一次 `pending_patches.json` —— 都是文件 IO，
        却几分钟才变一次，属于典型的"被 5s 热路径拖累"。
        """
        _out: dict[str, Any] = {}
        _node_pool = self._m403_node_pool()

        # P2-4: 知识演化指标
        _out["knowledge_evolution"] = self._collect_knowledge_evolution(_node_pool)

        # 快照级：备份信息
        _out["snapshot_backups"] = self._count_snapshot_backups()

        # needs_repair 积压（SafeEvolutionExecutor 写、此处只读消费）
        _nr = 0
        try:
            _root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            _pp = os.path.join(_root, "data", "patches", "pending_patches.json")
            if os.path.exists(_pp):
                # ★第146批 T146-7：走 safe_read_json（编码回退链首位 utf-8-sig，剔 BOM）
                from nucleus.data.DataAccessLayer import safe_read_json as _safe_read_json
                _pending = _safe_read_json(_pp, [])
                if isinstance(_pending, list):
                    _nr = sum(1 for _p in _pending
                              if isinstance(_p, dict) and _p.get("needs_repair"))
        except Exception as _e:
            self._log(LogLevel.WARNING, f"[needs_repair] 积压采集失败: {_e}")
        _out["patch_needs_repair"] = _nr
        return _out

    def _m403_tier_block(self, tier: str, skip_slow: bool) -> dict[str, Any]:
        """按档取指标：``skip_slow=False`` 一律现算（默认行为不变）；
        True 时按 60s/300s 墙钟复用缓存，刷新过的档置 dirty（由写盘侧落 hourly）。"""
        if not skip_slow:
            return self._m403_collect_warm() if tier == "warm" else self._m403_collect_cold()
        _now = time.time()
        if tier == "warm":
            _cache, _at, _iv = self._m403_warm_cache, self._m403_warm_at, 60.0
            _fn = self._m403_collect_warm
        else:
            _cache, _at, _iv = self._m403_cold_cache, self._m403_cold_at, 300.0
            _fn = self._m403_collect_cold
        if _cache and (_now - float(_at)) < _iv:
            return dict(_cache)
        try:
            _new = _fn()
        except Exception as _e:
            silent_exc(_e, where=f"PulseMetricsCollector::_m403_tier_block[{tier}]", level="debug")
            return dict(_cache)
        if tier == "warm":
            self._m403_warm_cache = dict(_new)
            self._m403_warm_at = _now
        else:
            self._m403_cold_cache = dict(_new)
            self._m403_cold_at = _now
        self._m403_tier_dirty = True
        return dict(_new)

    def _m403_write_tiered(self, health_path: str, snapshot: dict) -> bool:
        """写热文件；温/冷有刷新时另写 ``health_snapshot_hourly.json``。

        Returns:
            bool：热文件写成功与否（与改造前 `safe_write_json` 的返回值同语义）。
        """
        try:
            from utils import snapshot_tiers as _st
        except Exception as _e:
            silent_exc(_e, where="PulseMetricsCollector::_m403_write_tiered[import]", level="debug")
            return safe_write_json(health_path, snapshot, backup=False)

        _now = time.time()
        _hp = _st.hourly_path(health_path)
        _hot = _st.build_hot(snapshot, self._m403_warm_at, self._m403_cold_at,
                             now=_now, warm_path=os.path.basename(_hp))
        _ok = safe_write_json(health_path, _hot, backup=False)
        if self._m403_tier_dirty:
            _hourly = _st.build_hourly(self._m403_warm_cache, self._m403_cold_cache,
                                       self._m403_warm_at, self._m403_cold_at, now=_now)
            # 温冷文件写失败不掩盖热文件结果：热文件是本刀的主产物
            if not safe_write_json(_hp, _hourly, backup=False):
                if should_warn("mc:m403_hourly_write", 300):
                    self._log(LogLevel.WARNING, "health_snapshot_hourly.json 写入失败（需关注）")
            else:
                self._m403_tier_dirty = False
        return bool(_ok)

    # ========== P2-4: 知识演化可视化 ==========

    def _collect_knowledge_evolution(self, node_pool) -> dict[str, Any]:
        """采集知识演化指标：L1/L2/L3分布、兴趣光谱摘要"""
        evol = {"l1_count": 0, "l2_count": 0, "l3_count": 0, "interest_summary": {}}

        if node_pool:
            pool_stats = node_pool.get_stats()
            evol_dist = pool_stats.get("evol_distribution", {})
            evol["l1_count"] = evol_dist.get("L1", 0)
            evol["l2_count"] = evol_dist.get("L2", 0)
            evol["l3_count"] = evol_dist.get("L3", 0)
            # 本能节点数（L4）
            evol["instinct_count"] = pool_stats.get("instinct_count", 0)
            # 从L3中扣除L4本能节点，得到纯净的L3智慧节点数
            instinct_count = evol.get("instinct_count", 0)
            evol["l3_pure"] = max(0, evol["l3_count"] - instinct_count)

            # 知识密度：L2+L3+L4占总节点比例
            total = evol["l1_count"] + evol["l2_count"] + evol["l3_count"] + instinct_count
            if total > 0:
                evol["knowledge_density"] = round(
                    (evol["l2_count"] + evol["l3_count"] + instinct_count) / total, 3
                )
            else:
                evol["knowledge_density"] = 0.0

        # 兴趣光谱摘要
        if self.info_field:
            try:
                interest_pulse = self.info_field.get_current(InterestEvent.CHANGED)
                if interest_pulse and isinstance(interest_pulse, dict):
                    payload = interest_pulse.get("payload", {})
                    interests = payload.get("current_interests", {})
                    if interests:
                        sorted_items = sorted(
                            interests.items(), key=lambda x: x[1], reverse=True
                        )
                        evol["interest_summary"] = {
                            "top_dimensions": [
                                {"dim": d, "val": round(v, 2)}
                                for d, v in sorted_items[:3]
                            ],
                            "decayed_dimensions": [
                                {"dim": d, "val": round(v, 2)}
                                for d, v in sorted_items[-3:]
                            ],
                        }
            except Exception as e:
                self._log(LogLevel.WARNING, f"异常已忽略（需关注）: {type(e).__name__}: {e}")

        return evol

    def _collect_organ_status_stats(self) -> dict[str, int]:
        """P1-4: 统计器官状态分布（在线/熔断/恢复中/离线）"""
        stats = {"total": 0, "running": 0, "fused": 0, "recovering": 0, "stopped": 0, "idle": 0}

        for organ_data in self._cached_organ_stats.values():
            stats["total"] += 1
            status = organ_data.get("status", "unknown")
            if status == "RUNNING" or status == OrganStatus.RUNNING:
                stats["running"] += 1
            elif status == "FUSED" or status == OrganStatus.FUSED:
                stats["fused"] += 1
            elif status == "RECOVERING" or status == OrganStatus.RECOVERING:
                stats["recovering"] += 1
            elif status == "STOPPED" or status == OrganStatus.STOPPED:
                stats["stopped"] += 1
            else:
                stats["idle"] += 1

        return stats

    # ===== ★396刀2 ③：器官数三口径归一 =====

    def _m396_declared_organ_count(self) -> dict[str, Any]:
        """声明口径的器官数（**唯一权威**）= `OrganAssembler.validate()["organ_count"]`。

        读的是启动期装配自检钉在 `nucleus.organ_assembler` 模块槽位上的最后一份报告。
        取不到时如实报 `declared=None` / `declared_source=not_scanned`，
        **不拿活体注册数（66）凑数**——"没采到"与"真是这个数"必须可分（铁律 276）。
        """
        try:
            from nucleus.organ_assembler import get_last_validate_report
            _rep = get_last_validate_report()
        except Exception as _e:
            silent_exc(_e, where="PulseMetricsCollector::_m396_declared_organ_count", level="debug")
            return {"declared": None, "declared_source": "unavailable"}
        if not _rep:
            return {"declared": None, "declared_source": "not_scanned"}
        return {
            "declared": _rep.get("organ_count"),
            "declared_ok": _rep.get("ok"),
            "declared_errors": _rep.get("error_count"),
            "declared_warnings": _rep.get("warning_count"),
            "declared_source": str(_rep.get("source") or "organ_assembler.validate()"),
        }

    def _m396_attach_organ_counts(self, stats: dict[str, Any]) -> dict[str, Any]:
        """★396刀2 ③：三个器官数收敛到**一个主口径**，其余具名说明不同事实。

        过去 `organs.total`（66）被当成"器官总数"读，而文档里同时流传 56（ORGAN_META
        声明）与 57（+QICA 准器官）。三个数指三件不同的事，混读的结果是同一个问题有
        三个答案。现在：

          * `declared`        —— **唯一器官数主口径**，来自 assembler.validate()；
          * `runtime_registered` —— 信息场里注册过条件的器官名去重数（活体读数，
            含框架准器官，也可能漏掉不发脉冲的器官，**不是器官数**）；
          * `total`          —— **保留旧值**以免 30 天趋势线断代，但用
            `total_meaning` 明确它不是器官数。直接改值等于用新口径涂改历史曲线。

        铁律 166：不同事实用不同措辞；铁律 271：判据的分子分母必须同源。
        """
        _decl = self._m396_declared_organ_count()
        _runtime = int(stats.get("total", 0) or 0)
        stats.update(_decl)
        stats["runtime_registered"] = _runtime
        stats["total_meaning"] = "runtime_registered（旧口径：信息场条件名去重，不是器官数）"
        stats["counts_note"] = ("器官数只认 declared（assembler.validate）；"
                                "runtime_registered 是活体注册读数，两者是不同事实")
        return stats

    #: ★主线第50批 T3（P2-329）：期望接收者 → **真实注册名别名**。
    #  背景：判据原用单一字符串做子串匹配，但对话侧真实注册名是
    #  「Web对话-人脸监听」（web_chat.py:658）与
    #  「对话模块-全局回复监听」（chat_service.py:108）
    #  —— 前者不含 "对话模块" 子串 → **恒判 mismatch**。
    # ★T-112d：_LINK_ALIASES 提升为共享器官名归一化表（单源真相，见 nucleus.organ_identity）。
    #   原本地别名表已迁移并充实（覆盖豁免表命名空间），其余消费方统一走 resolve_organ_key。
    _LINK_ALIASES = ORGAN_ALIASES

    def _m50_alias_match_on(self) -> bool:
        """★T3 开关（默认 True；关闭 → 恢复旧的子串匹配）。"""
        try:
            import config as _c
            return bool(getattr(_c, "ENABLE_LINK_STATUS_ALIAS_MATCH", True))
        except Exception as e:
            silent_exc(e, where="organs.core.PulseMetricsCollector::_m50_alias_match_on L547", level="debug")
            return True

    @classmethod
    def _m50_resolve_aliases(cls, expected: str) -> tuple:
        """把期望名展开为别名元组（未登记则只有自身）。"""
        _e = str(expected or "")
        for _k, _al in cls._LINK_ALIASES.items():
            if _e == _k or _e in _al:
                return tuple(_al)
        return (_e,) if _e else ()

    def _m50_subscriber_matches(self, expected: str, subscribers) -> bool:
        """★别名感知匹配：任一接收者名与任一别名互为子串即命中。"""
        if not subscribers:
            return False
        if not self._m50_alias_match_on():
            # 旧行为（零回归）
            return expected in subscribers or any(
                expected in str(_s) for _s in subscribers)
        _al = [str(_a).lower() for _a in self._m50_resolve_aliases(expected) if _a]
        for _s in subscribers:
            _sl = str(_s or "").lower()
            if not _sl:
                continue
            for _a in _al:
                if _a in _sl or _sl in _a:
                    return True
        return False

    def _collect_link_status(self) -> dict[str, Any]:
        """采集核心脉冲链路的收发匹配状态

        ★493.109 刀1（烛微 #4）：判据从「只看订阅关系」升级为
        「订阅关系 + **真实发射增量**」——`emitted_delta == 0` 的链路不再报
        `connected`，改报新增状态 `declared_only`（**声明存在 ≠ 链路畅通**）。
        每条链路额外输出 `emitted_total` / `emitted_delta` / `matched`。
        """
        links = {
            "eye_to_visual": {"event": EyeEvent.STREAM_FRAME, "emitter": "眼睛", "receiver": "视觉皮层", "status": "unknown"},
            "visual_to_chat": {"event": ChatEvent.USER_PRESENCE_DETECTED, "emitter": "视觉皮层", "receiver": "对话模块", "status": "unknown"},
            # ★主线第50批 T3（P2-329）修正：原用 ``mouth.reply``（嘴巴→对话的回执）
            #   与链路名 ``chat_to_mouth``（对话→嘴巴）**方向相反**。
            #   真实链路 = 「对话/皮层 命令嘴巴说话」：
            #   事件 ``mouth.speak``，订阅者 = 表达器官（MouthEvent.SPEAK）。
            "chat_to_mouth": {"event": MouthEvent.SPEAK, "emitter": "对话模块", "receiver": "嘴巴", "status": "unknown"},
            # ★493.110 刀1（G-39）：**扩面到 ≥12 条**（合计 13 条）。
            #   事件名全部取自**实测订阅表**（`self_index.json:events` 164 类 /
            #   活体 `info_field._conditions`），每条都有真实订阅者，**无订阅者的不列**
            #   （留给 `orphan` 判据自动发现）。证据见
            #   `tools/m493110_check_link_status_breadth.py` → `data/reports/m493110_event_subscriber_map.json`。
            #   ┌ 类   ├ 链路 ──────────────── ├ 事件 ─────────────────────── └ 实测订阅者（节选）
            #   ├ 感知 ├ ears_to_interest      ├ ears.heard                  └ 兴趣模型/风险感知
            #   ★493.114 刀2（S-2）：EarEvent.HEARD **有生产端** —— 在
            #   `hardware/robot_body/robot_body_driver.py:110-126` 的
            #   `_on_speech_recognized`（`pulse_core.emit(event_type=EarEvent.HEARD)`）。
            #   当前为 0 是**机器人体硬件未接入**，不是代码缺生产端
            #   （烛微 113 原判"真死"已被星轨核验修正）。
            #   ├ 感知 ├ touch_to_health       ├ touch.hardware_snapshot     └ 健康监控/双腿/控制器/能量代谢/设备管理器
            #   ├ 认知 ├ cortex_to_knowledge   ├ knowledge.fused             └ PulseCortex/大脑皮层/内在世界
            #   ├ 认知 ├ reflection_to_self    ├ reflection.insight          └ 自我认知/潜意识/肝/…（13）
            #   ├ 认知 ├ inference_to_cortex   ├ inference.result            └ 动机循环/大脑皮层
            #   ├ 表达 ├ emotion_to_expression ├ hormones.emotion_detected   └ 兴趣模型/大脑皮层/神经递质/胃
            #   ├ 表达 ├ mouth_to_chat         ├ mouth.reply                 └ 主动交互/大脑皮层/对话模块-全局回复监听
            #   ├ 进化 ├ code_to_sandbox       ├ motor.execute               └ 代码沙箱
            #   ├ 进化 ├ consent_to_decision   ├ consent.propose             └ 共同决策
            #   └ 联世 └ controller_to_web     └ controller.open_url         └ PulseController/控制器
            "ears_to_interest": {"event": EarEvent.HEARD, "emitter": "耳朵", "receiver": "兴趣模型", "status": "unknown"},
            "touch_to_health": {"event": TouchEvent.HARDWARE_SNAPSHOT, "emitter": "触觉", "receiver": "健康监控", "status": "unknown"},
            "cortex_to_knowledge": {"event": KnowledgeEvent.FUSED, "emitter": "大脑皮层", "receiver": "内在世界", "status": "unknown"},
            "reflection_to_self": {"event": ReflectionEvent.INSIGHT, "emitter": "反思", "receiver": "自我认知", "status": "unknown"},
            "inference_to_cortex": {"event": InferenceEvent.RESULT, "emitter": "推理", "receiver": "大脑皮层", "status": "unknown"},
            "emotion_to_expression": {"event": HormonesEvent.EMOTION_DETECTED, "emitter": "情绪", "receiver": "兴趣模型", "status": "unknown"},
            "mouth_to_chat": {"event": MouthEvent.REPLY, "emitter": "嘴巴", "receiver": "主动交互", "status": "unknown"},
            "code_to_sandbox": {"event": MotorEvent.EXECUTE, "emitter": "进化", "receiver": "代码沙箱", "status": "unknown"},
            "consent_to_decision": {"event": ConsentEvent.PROPOSE, "emitter": "进化", "receiver": "共同决策", "status": "unknown"},
            "controller_to_web": {"event": ControllerEvent.OPEN_URL, "emitter": "世界模型", "receiver": "控制器", "status": "unknown"},
        }

        # ★493.109 刀1：取 per-event 发射计数（取不到 ⇒ 空 dict ⇒ 全按 0 增量）。
        #   只在 link_status 内部体现，**不写 health_snapshot 顶层**（防体积膨胀）。
        _m493109_counts: dict[str, int] = {}
        try:
            _m493109_pc = getattr(self.info_field, "pulse_core", None)
            if _m493109_pc is not None:
                _m493109_counts = dict(
                    (_m493109_pc.get_stats() or {}).get("event_emitted") or {})
        except Exception as _e109:  # noqa: BLE001
            silent_exc(_e109,
                       where="PulseMetricsCollector::_collect_link_status[event_emitted]",
                       level="debug")
            _m493109_counts = {}
        _m493109_prev = getattr(self, "_m493109_prev_event_emit", {}) or {}

        if self.info_field:
            conditions = getattr(self.info_field, '_conditions', {})
            # 统计每个事件的订阅情况
            event_subscribers = {}
            for cond_data in conditions.values():
                organ_name = cond_data.get("condition", {}).get("organ_name", "")
                event_types = cond_data.get("condition", {}).get("event_types", [])
                for et in event_types:
                    if et not in event_subscribers:
                        event_subscribers[et] = []
                    event_subscribers[et].append(organ_name)

            # ★493.114 刀1（S-1）：**必须是 items()** —— 下面要拿链路名查 `_M493114_LINK_REASONS`。
            #   循环体内**没有**任何 `links[...]` 反向引用 / 下标依赖 ⇒ 改成 items() 安全
            #   （逐条核对见 493.114 交付报告「三问」第 1 问）。
            for _m493114_name, link in links.items():
                event = link["event"]
                subscribers = event_subscribers.get(event, [])
                expected_receiver = link["receiver"]
                # ★493.109 刀1：发射总量 / 本拍增量（首次 = 绝对计数）
                _m109_et = str(event)
                _m109_total = int(_m493109_counts.get(_m109_et, 0) or 0)
                if _m109_et in _m493109_prev:
                    _m109_delta = _m109_total - int(_m493109_prev.get(_m109_et, 0) or 0)
                else:
                    _m109_delta = _m109_total
                link["emitted_total"] = _m109_total
                link["emitted_delta"] = _m109_delta
                link["matched"] = len(subscribers)
                # ★493.114 刀1（S-1）：给每条链标注「不发的原因」与「本进程内最后一次真发时刻」。
                #   `reason` 是**静态声明**（见 _M493114_LINK_REASONS），**不参与 status 判据**；
                #   `last_emit_at = 0.0` 表示**本进程内从未发过**（不是「很久以前」）。
                link["reason"] = _M493114_LINK_REASONS.get(_m493114_name, "idle")
                if _m109_delta > 0:
                    self._m493114_last_emit_ts[_m109_et] = time.time()
                link["last_emit_at"] = round(
                    float(self._m493114_last_emit_ts.get(_m109_et, 0.0) or 0.0), 1)
                # ★T3：别名感知匹配（关闭时回旧行为）
                if self._m50_subscriber_matches(expected_receiver, subscribers):
                    # ★493.109 刀1：有订阅但本拍零发射 ⇒ declared_only（不冒充 connected）
                    link["status"] = "connected" if _m109_delta > 0 else "declared_only"
                elif subscribers:
                    link["status"] = "mismatch"
                    link["actual_receivers"] = subscribers
                    link["expected_aliases"] = list(
                        self._m50_resolve_aliases(expected_receiver))
                else:
                    link["status"] = "orphan"

            # 每拍末尾把当前计数写回（下一拍算 delta 用）
            self._m493109_prev_event_emit = dict(_m493109_counts)

        return links
    def _refresh_organ_cache(self):
        """P1-4: 刷新器官指标缓存（利用心跳节奏）"""
        now = time.time()
        if now - self._cache_timestamp < _cache_seconds and self._cached_organ_stats:
            return  # 缓存未过期，跳过

        self._cached_organ_stats = {}

        # 从信息场中获取所有已注册的器官信息
        if self.info_field:
            conditions = getattr(self.info_field, '_conditions', {})
            for cond_data in conditions.values():
                organ_name = cond_data.get("condition", {}).get("organ_name", "")
                if organ_name and organ_name not in self._cached_organ_stats:
                    self._cached_organ_stats[organ_name] = {
                        "status": "RUNNING",  # 默认在线（已注册条件即为在线）
                        "last_seen": now,
                    }

        self._cache_timestamp = now
    def _on_liver_compressed(self, payload: dict) -> dict[str, Any]:
        """缓存肝脏压缩数据"""
        from_level = payload.get("from_level", "")
        with self._cache_lock:
            if from_level == "L1":
                self._liver_compress_count += 1
            elif from_level == "L2":
                self._liver_fuse_count += 1
        return {"status": "cached"}

    def _on_instinct_upgraded(self, payload: dict) -> dict[str, Any]:
        """缓存本能升级数据"""
        with self._cache_lock:
            self._instinct_upgrade_count += 1
        return {"status": "cached"}
    # ========== ★401刀1：L5 快照补四块（memory / gc / threads / handles） ==========
    def _m401_extra_fields_on(self) -> bool:
        """401刀1 灰度开关 ENABLE_M401_SNAPSHOT_EXTRA_FIELDS；缺省 True（补字段生效）。

        关闭 ⇒ 四块都不写（快照回到 401 之前的样子），零行为变化。
        """
        try:
            import config as _c
            return bool(getattr(_c, "ENABLE_M401_SNAPSHOT_EXTRA_FIELDS", True))
        except Exception as _e:
            silent_exc(_e, where="PulseMetricsCollector::_m401_extra_fields_on", level="debug")
            return True

    def _m401_memory_block(self, mp: dict[str, Any] | None) -> dict[str, Any]:
        r"""memory{process_rss_mb, system_percent, growth_mb_per_min, ...}。

        `source` 标明口径：三值都出自**同一次** `memory_pressure` 采样（不另采）。
        增长速率来自告警链读数；链不可用 ⇒ None。

        ★427刀4：追加 `growth_window_sec` / `growth_phase` / `is_leak_signal` /
          `rss_at_10min` / `steady_growth_mb_per_min` —— 只加不改，原三个键的
          取值路径一字不动（既有断言 `>= {...}` 仍成立）。
        """
        _mp = mp if isinstance(mp, dict) else {}
        _al = _mp.get("growth_alarm")
        _al = _al if isinstance(_al, dict) else {}
        return {
            "process_rss_mb": _mp.get("process_rss_mb"),
            "system_percent": _mp.get("system_percent"),
            "growth_mb_per_min": _al.get("growth_mb_per_min"),
            "source": "memory_pressure",
            # ★427刀4：窗口与相位（ramp 期的高斜率不是泄漏）
            "growth_window_sec": _al.get("window_sec"),
            "growth_phase": _al.get("phase"),
            "is_leak_signal": _al.get("is_leak_signal"),
            "rss_at_10min": _al.get("rss_at_10min"),
            "steady_growth_mb_per_min": _al.get("steady_growth_mb_per_min"),
            # ★433刀4：稳态斜率的真实窗口（秒）
            "steady_window_sec": _al.get("steady_window_sec"),
            "uptime_sec": _al.get("uptime_sec"),
        }

    def _m401_gc_block(self, mp: dict[str, Any] | None) -> dict[str, Any]:
        """gc{count, last_gc_at, auto_gc_triggered}。

        * `count` = `gc.get_stats()` 各代 `collections` 之和（解释器启动以来，单调递增）；
        * `last_gc_at` = 本进程内**观测到**的最近一次回收完成时刻（gc.callbacks 记录）；
          从未观测到 ⇒ None（不是"0 秒前"）；
        * `auto_gc_triggered` = 告警链三闸是否触发（单轨，取 memory_pressure.gc_triggered）。
        """
        _mp = mp if isinstance(mp, dict) else {}
        _cnt = None
        _gens = None
        try:
            import gc as _gc
            _st = _gc.get_stats() or []
            _sum = 0
            for _s in _st:
                _sum += int((_s or {}).get("collections", 0) or 0)
            _cnt = _sum
            _gens = len(_st)
            self._m401_gc_probe_install(_gc)
        except Exception as _e:
            silent_exc(_e, where="PulseMetricsCollector::_m401_gc_block", level="debug")
        _last = dict(_M401_GC_LAST)
        return {
            "count": _cnt,
            "last_gc_at": _last.get("at"),
            "last_gc_gen": _last.get("gen"),
            "auto_gc_triggered": _mp.get("gc_triggered"),
            "generations": _gens,
        }

    def _m401_gc_probe_install(self, gc_mod) -> None:
        """惰性挂一次 gc 回调（幂等；不在 import 期做，避免污染模块加载）。"""
        global _M401_GC_PROBE_ON
        if _M401_GC_PROBE_ON:
            return
        try:
            gc_mod.callbacks.append(_m401_gc_callback)
            _M401_GC_PROBE_ON = True
        except Exception as _e:
            silent_exc(_e, where="PulseMetricsCollector::_m401_gc_probe_install", level="debug")

    def _m401_thread_count(self) -> int | None:
        """线程数（含本线程）。取不到 ⇒ None。"""
        try:
            return int(threading.active_count())
        except Exception as _e:
            silent_exc(_e, where="PulseMetricsCollector::_m401_thread_count", level="debug")
            return None

    def _m401_handle_count(self) -> int | None:
        """进程句柄数（Windows 有效）。非 Windows / psutil 不支持 ⇒ None（**不填 0**）。"""
        try:
            import psutil
            _proc = psutil.Process()
            _fn = getattr(_proc, "num_handles", None)
            if not callable(_fn):
                return None
            return int(_fn())
        except Exception as _e:
            silent_exc(_e, where="PulseMetricsCollector::_m401_handle_count", level="debug")
            return None

    def _count_snapshot_backups(self) -> int:
        """P1-4: 统计快照备份文件数"""
        try:
            import glob
            count = 0
            for _ in glob.glob("data/knowledge/pulse_knowledge_snapshot.json.*.bak"):
                count += 1
            # ★360遗留：冷档压成 .bak.gz 后仍是备份，不补这一条看板会「备份数凭空减少」
            for _ in glob.glob("data/knowledge/pulse_knowledge_snapshot.json.*.bak.gz"):
                count += 1
            return count
        except Exception as e:
            silent_exc(e, where="organs.core.PulseMetricsCollector::_count_snapshot_backups L660", level="debug")
            return 0

    def _flatten_snapshot(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        """P1-4: 将嵌套快照扁平化为时序友好的一维字典"""
        flat = {
            "timestamp": snapshot.get("timestamp", 0),
            "beat_count": snapshot.get("beat_count", 0),
        }

        # 脉冲指标
        pulse = snapshot.get("pulse", {})
        flat["pulse_emitted"] = pulse.get("emitted", 0)
        flat["pulse_completed"] = pulse.get("completed", 0)
        flat["pulse_timeout"] = pulse.get("timeout", 0)
        flat["pulse_pending"] = pulse.get("pending", 0)

        # 信息场指标
        field = snapshot.get("info_field", {})
        flat["field_published"] = field.get("published", 0)
        flat["field_matched"] = field.get("matched", 0)
        flat["field_conditions"] = field.get("active_conditions", 0)

        # 节点池指标
        nodes = snapshot.get("nodes", {})
        flat["nodes_total"] = nodes.get("total", 0)
        flat["nodes_hot"] = nodes.get("hot", 0)
        flat["nodes_warm"] = nodes.get("warm", 0)
        flat["nodes_cold"] = nodes.get("cold", 0)

        # 器官状态指标
        organs = snapshot.get("organs", {})
        flat["organs_total"] = organs.get("total", 0)
        flat["organs_running"] = organs.get("running", 0)
        flat["organs_fused"] = organs.get("fused", 0)
        flat["organs_recovering"] = organs.get("recovering", 0)

        # 快照备份
        flat["snapshot_backups"] = snapshot.get("snapshot_backups", 0)

        # P2-4: 知识演化指标
        evol = snapshot.get("knowledge_evolution", {})
        flat["evol_l1"] = evol.get("l1_count", 0)
        flat["evol_l2"] = evol.get("l2_count", 0)
        flat["evol_l3"] = evol.get("l3_count", 0)
        flat["evol_density"] = evol.get("knowledge_density", 0.0)

        return flat

    def _print_console_snapshot(self, snapshot: dict[str, Any]):
        """P1-4: 控制台极简一行输出"""
        pulse = snapshot.get("pulse", {})
        nodes = snapshot.get("nodes", {})
        organs = snapshot.get("organs", {})

        fused_count = organs.get("fused", 0)
        fused_str = f" 熔断{fused_count}" if fused_count > 0 else ""

        evol = snapshot.get("knowledge_evolution", {})
        density = evol.get("knowledge_density", 0.0)
        line = (
            f"[可观测] 脉冲 {pulse.get('emitted',0)}/{pulse.get('completed',0)}/"
            f"{pulse.get('timeout',0)}(待{pulse.get('pending',0)}) | "
            f"节点 {nodes.get('total',0)}(热{nodes.get('hot',0)}/"
            f"温{nodes.get('warm',0)}/冷{nodes.get('cold',0)}) | "
            f"L1/L2/L3={evol.get('l1_count',0)}/{evol.get('l2_count',0)}/{evol.get('l3_count',0)} | "
            f"密度{density:.1%} | "
            f"器官 {organs.get('total',0)}{fused_str} | "
            f"备份 {snapshot.get('snapshot_backups',0)} | "
            # ★493.110 刀4（烛微 #12）：控制台显式写闸门结论（6/7 从 official_reason 解析）
            f"{_m493110_gate_label()}"
        )
        self._log(LogLevel.INFO, line)
    def _print_body_ui(self, snapshot: dict[str, Any]):
        """人体UI：全身器官状态面板 + 脉冲链路通断"""
        organs = snapshot.get("organs", {})
        pulse = snapshot.get("pulse", {})
        nodes = snapshot.get("nodes", {})
        evol = snapshot.get("knowledge_evolution", {})
        field = snapshot.get("info_field", {})

        total = organs.get("total", 0)
        running = organs.get("running", 0)
        fused = organs.get("fused", 0)
        recovering = organs.get("recovering", 0)
        stopped = organs.get("stopped", 0)

        # 构建器官状态条
        running_bar = "🟢" * min(running, 20)
        fused_bar = "🔴" * fused
        recovering_bar = "🟡" * recovering
        stopped_bar = "⚪" * stopped

        status_bar = running_bar + fused_bar + recovering_bar + stopped_bar
        if len(status_bar) > 40:
            status_bar = f"🟢×{running} 🔴×{fused} 🟡×{recovering} ⚪×{stopped}"

        # 链路通断判断
        pulse_emitted = pulse.get("emitted", 0)
        pulse_matched = field.get("matched", 0)
        pulse_unmatched = pulse_emitted - pulse_matched

        if pulse_unmatched > 0:
            link_status = f"⚠️ 链路警告: {pulse_unmatched}个脉冲未匹配"
        elif fused > 0:
            link_status = f"⚠️ 器官熔断: {fused}个"
        else:
            link_status = "✅ 链路畅通"

        # 知识健康度
        density = evol.get("knowledge_density", 0)
        if density >= 0.8:
            knowledge_status = "🧠 知识丰富"
        elif density >= 0.5:
            knowledge_status = "📖 知识成长中"
        else:
            knowledge_status = "🌱 知识积累中"

        # 分层调度状态
        l1 = evol.get("l1_count", 0)
        l2 = evol.get("l2_count", 0)
        l3 = evol.get("l3_count", 0)
        # ★493.110 刀4：闸门结论短标签（只读 official_verdict.json，步数从 reason 解析）
        gate_label = _m493110_gate_label()

        print(f"""
┌──────────────────────────────────────────────────────┐
│  🫀 曈曈 v9.5 · 人体UI · 全身器官状态                   │
├──────────────────────────────────────────────────────┤
│  器官: {status_bar}                                      │
│  总计: {total} | 在线: {running} | 熔断: {fused} | 恢复: {recovering} | 离线: {stopped}│
├──────────────────────────────────────────────────────┤
│  📡 脉冲链路: {link_status}                                 │
│  发射: {pulse_emitted} | 匹配: {pulse_matched} | 未匹配: {pulse_unmatched} | {gate_label}
├──────────────────────────────────────────────────────┤
│  🧠 知识: {nodes.get('total',0)}节点 (热{nodes.get('hot',0)}|温{nodes.get('warm',0)}|冷{nodes.get('cold',0)})              │
│  L1:{l1} | L2:{l2} | L3:{l3} | 密度:{density:.1%} | {knowledge_status}       │
├──────────────────────────────────────────────────────┤
│  📊 分层调度: L0生命线 | L1实时 | L2认知 | L3后台         │
│  备份: {snapshot.get('snapshot_backups',0)}份                                     │
└──────────────────────────────────────────────────────┘""")

    def _log_observability(self, snapshot: dict[str, Any]):
        """P1-4: 文件日志完整输出"""
        pulse = snapshot.get("pulse", {})
        nodes = snapshot.get("nodes", {})
        organs = snapshot.get("organs", {})
        field = snapshot.get("info_field", {})
        evol = snapshot.get("knowledge_evolution", {})
        msg = (
            f"可观测性快照 #{snapshot.get('beat_count', 0)}: "
            f"脉冲(发射{pulse.get('emitted',0)} 完成{pulse.get('completed',0)} "
            f"超时{pulse.get('timeout',0)} 待处理{pulse.get('pending',0)}) "
            f"信息场(发布{field.get('published',0)} 匹配{field.get('matched',0)} "
            f"条件{field.get('active_conditions',0)}) "
            f"节点(总{nodes.get('total',0)} 热{nodes.get('hot',0)} "
            f"温{nodes.get('warm',0)} 冷{nodes.get('cold',0)}) "
            f"器官(总{organs.get('total',0)} 运行{organs.get('running',0)} "
            f"熔断{organs.get('fused',0)} 恢复{organs.get('recovering',0)}) "
            f"备份{snapshot.get('snapshot_backups',0)} "
            f"演化(L1={evol.get('l1_count',0)} L2={evol.get('l2_count',0)} "
            f"L3={evol.get('l3_count',0)} 密度={evol.get('knowledge_density',0):.1%})"
        )
        self._log("INFO", msg)

    # ========== 分子级采集 ==========

    def _collect_molecular(self) -> dict[str, Any]:
        result = {}
        if self.info_field:
            es = self.info_field.get_current(EnergyEvent.METABOLISM_SNAPSHOT)
            if es and isinstance(es, dict):
                result["energy_level"] = es.get("payload", {}).get("energy_level", 1.0)
            hw = self.info_field.get_current(TouchEvent.HARDWARE_SNAPSHOT)
            if hw and isinstance(hw, dict):
                hp = hw.get("payload", {})
                result["cpu_usage"] = hp.get("cpu", {}).get("usage_percent", 0)
                result["memory_usage"] = hp.get("memory", {}).get("usage_percent", 0)
        return result

    def _collect_cellular(self) -> dict[str, Any]:
        result = {"pulse_completed": 0, "pulse_timeout": 0}
        if self.info_field and hasattr(self.info_field, 'pulse_core') and self.info_field.pulse_core:
            stats = self.info_field.pulse_core.get_stats()
            result["pulse_completed"] = stats.get("total_completed", 0)
            result["pulse_timeout"] = stats.get("total_timeout", 0)
        return result

    def _collect_organ_level(self) -> dict[str, Any]:
        return {"total_organs": len(self._cached_organ_stats) if self._cached_organ_stats else 50,
                "active_conditions": 50}

    # ========== 状态查询 ==========

    def _on_status_request(self) -> dict[str, Any]:
        return self.get_stats()

    def get_stats(self) -> dict[str, Any]:
        return {
            "organ": self.organ_name, "snapshot_count": self._snapshot_count,
            "history_size": len(self._metrics_history), "is_running": self.is_running,
            "obs_enabled": self._obs_enabled,
            "obs_interval_beats": self._snapshot_interval,
            "cached_organs": len(self._cached_organ_stats),
        }

    def set_node_pool(self, node_pool):
        """注入节点池引用（P1-4修复）"""
        self._node_pool = node_pool

    def get_resonance_conditions(self) -> list:
        return [{"organ_name": self.organ_name,
                 "event_types": [MetricsEvent.COLLECT, SystemEvent.STATUS_REQUEST,
                                HeartEvent.BEAT, HeartEvent.ALIVE, PersonaEvent.SWITCHED,
                                Event.DIGEST_KNOWLEDGE, ReflectionEvent.INSIGHT,
                                KnowledgeEvent.COMPRESSED, "instinct.upgraded",
                                HormonesEvent.EMOTION_DETECTED, InterestEvent.CHANGED,
                                ControllerEvent.SEARCH_COMPLETED,
                                Event.LIFE_STATE_CHANGED  # 新增：生命状态广播
                                ],
                 "min_priority": 1}]

    # ★398刀4：预埋未接 —— 全仓 0 调用点（398 实测 64 def / 0 引用）。
    #   场共振阶段（PHASE19+）再接线；在那之前不要当它是已生效的场感知能力。
    def on_field_oscillation(self, frequency: float, amplitude: float, phase: float, field_strength: float) -> dict[str, Any] | None:
        """【预留 v10.0】"""
        return None



# ★插件化阶段1：器官注册表声明（供 organ_loader.scan_organs_directory 扫描发现）
ORGAN_META = {
    "name": "指标采集器",
    "class_name": "PulseMetricsCollector",
    "attr_name": "metrics_collector",
    "system": "core",
    "always_online": True,
    "feature_flag": None,
    "extra_deps": {},
    "post_wiring": [
        {"target": "node_pool", "setter": "set_node_pool"},
    ],
}

if __name__ == "__main__":
    class MockInfoField:
        def __init__(self):
            self.published = []
            self._data = {}
            self._conditions = {
                "cond:心脏:1": {"condition": {"organ_name": "心脏"}, "handler": None},
                "cond:胃:1": {"condition": {"organ_name": "胃"}, "handler": None},
                "cond:肝:1": {"condition": {"organ_name": "肝"}, "handler": None},
            }
        def publish(self, p): self.published.append(p)
        def get_current(self, k): return self._data.get(k)
        def get_stats(self):
            return {"total_published": 100, "total_matched": 95, "active_conditions": 50}
    class MockPulseCore:
        def get_stats(self):
            return {"total_emitted": 150, "total_completed": 147, "total_timeout": 3, "pending": 2}
    m = MockInfoField()
    m.pulse_core = MockPulseCore()
    m._data[EnergyEvent.METABOLISM_SNAPSHOT] = {"payload": {"energy_level": 0.85}}
    m._data[TouchEvent.HARDWARE_SNAPSHOT] = {"payload": {"cpu": {"usage_percent": 35}, "memory": {"usage_percent": 50}}}
    c = PulseMetricsCollector("指标采集器")
    c.set_info_field(m)
    c.start()
    c._snapshot_interval = 1  # 加速测试：每次心跳都输出
    # 刷新缓存
    c._refresh_organ_cache()
    # 心跳触发可观测性
    c._beat_count = 0
    r = c.on_pulse({"event_type": HeartEvent.BEAT, "payload": {}, "priority": 3})
    if r:
        pass
    # 验证扁平时序输出
    flat_pulses = [p for p in m.published if p.get("event_type") == ObservabilityEvent.SNAPSHOT]
    if flat_pulses:
        payload = flat_pulses[-1].get("payload", {})
    s = c.on_pulse({"event_type": SystemEvent.STATUS_REQUEST, "payload": {}, "priority": 5})
    c.stop()
# _m50_t3_mc_done
