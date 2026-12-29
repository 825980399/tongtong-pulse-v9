"""pulse_tracer —— 脉冲链路追踪器 · 全局记录脉冲收发事件

版本: v10 PulseNet
设计: 路灯、小林、星轨
日期: 2026年9月9日
修复: 2026-09-10 星轨 — 原子写+频率限制+default类型修复，解决JSON解析刷屏
"""

import atexit
import json
import logging
import os
import shutil
import threading
import time
from datetime import datetime

from nucleus._silent_except import silent_exc
from nucleus.const import EnergyEvent  # 204批·刀4：报告即终点白名单（常量属性访问）
from nucleus.data.DataAccessLayer import safe_read_json, safe_write_json

# ★431 收尾：logger 原来插在 import 中间（把 import 块劈成两段 ⇒ I001×2）。
#   挪到 import 之后 —— logging.getLogger 无顺序依赖，行为零差异。
logger = logging.getLogger("pulse.tracer")

# 204批·刀4：报告即终点白名单（快照类事件本就'报告即终点'，不参与孤儿检测）
_REPORT_ENDPOINT_WHITELIST = {
    EnergyEvent.METABOLISM_SNAPSHOT,  # 代谢快照族（孤儿榜首）
    # ★第264批 刀3（依据260刀3 / 263⑥）：进程内直调消费，非脉冲路由订阅——回填模型天然表达不了
    #   - pattern_prewarm：出处260刀3，消费方 nucleus/field/InfoField.py:2637
    #     get_pattern_prewarm_consumer().on_prewarm(_prewarm)（循环外一次性批消费）
    #   - pattern_prediction：出处260刀3，消费方同上族，由 stream_miner 周期预测链路
    "pattern_prewarm",
    "pattern_prediction",
}

# ★第264批 刀2（丙-1判据红线 / 263§0）：万能观测器官集合——判据一律以「剔除这些器官后的
#   real_matched_count」为准，绝不用 naive matched_count（含万能血管恒 >=1）。血管 v24.0 共振条件
#   event_types:["*"]（PulseBloodVessel.py）对所有脉冲命中，使 matched_organs 恒非空；若直接以
#   matched_organs 非空判平反会重建 257 抓出的永零失明（这次表没选错，更难发现）。
_UNIVERSAL_ONLY_ORGANS = frozenset({"血管"})


# ★第201批 刀1（环窗参数化）：以下三值是「config 键缺失/非法时的回退默认值」，
#   取值 = 改造前实测值 → 默认零行为变化；扩容请调 config.py 对应三键。
_MAX_EVENTS = 200           # 事件环容量（槽） ← PULSE_TRACER_EVENT_RING_SIZE
_MAX_ORPHANS = 100          # 孤儿上限（条）   ← PULSE_TRACER_MAX_ORPHANS
#   ★偏差D#2：任务书称判定窗「1s」，实测生产路径 flush_to_file 原传 1.5s
#     （_detect_orphans 形参默认才是 1.0s）→ 判定窗回退默认取 1.5，零行为变化。
_DEFAULT_MIN_AGE_SEC = 1.5  # 判定窗（秒）     ← PULSE_TRACER_MIN_AGE_SEC
_FLUSH_INTERVAL = 2.0  # 写入频率限制：每2秒最多一次，避免竞态条件
_events = []
_lock = threading.Lock()

# ★第268批 刀1（丙-1主路）：pulse_id → emit 事件 O(1) 索引。
#   根治 264 降级项3 + 117 批欠账：log_receive 回填从 O(n) 反扫降 O(1) 直查；
#   mark_route_matched 凭 pulse_id 就地打点路由结果（发射当场权威）。
_EMIT_INDEX: dict[str, dict] = {}

# ★402刀2（死信三列·运行面）：每事件名的累计 emit / receive 次数。
#   为什么不用事件环：环只有 200 槽（_MAX_EVENTS），高负载下几秒就滚完，
#   跨不过死信台账的 300s 窗口 ⇒ 只记累计量，由台账取两次快照相减得窗口增量。
_EMIT_COUNTS: dict[str, int] = {}
_RECV_COUNTS: dict[str, int] = {}

# 207批·刀1：target_organ 标注制填充率观测（仅 ENABLE_TARGET_ORGAN_FIELD 时计数，生死闸）
_TO_FILL_RATE_EVERY = 500   # 每 N 次 emit 打一行填充率 INFO
_TO_EMIT_TOTAL = 0
_TO_EMIT_FILLED = 0

# 207批·刀3：成对流落盘（STDP 换源）观测态全局
_EVENT_SEQ = 0                 # 事件单调递增序号（落盘去重用）
_LAST_PAIR_SEQ = -1            # 已落盘的最后一笔事件序号（哨兵，首笔 seq=0 亦落盘）
_LAST_PAIR_FLUSH_TS = 0.0      # 上次成对流强制 flush 时间戳（10min 双保险）
_PAIR_FILE_CAP = 500000        # ★401刀2：行数上限回退默认（230批 20万 → 401批 50万）；真源＝RUNTIME_PARAMS["pulse_pair_file_cap"]
_PAIR_FLUSH_EVERY_SEC = 60.0    # 1 分钟强制 flush 双保险（210批·刀2：环容调大后配套收紧）
# ★第258批 刀1：孤儿心跳线节流（2s 闸下每小时一行，一夜≤24行，避免造新噪音海）
_ORPHAN_HEARTBEAT_EVERY_SEC = 3600
_LAST_ORPHAN_HEARTBEAT_TS = 0.0
_pair_path = None
_output_path = None
_orphan_path = None

# ★第224批·刀3：测试隔离——tmp/test_isolation 的 redirect 会 patch 本模块的该变量，
#   防止测试夹具（如 222 隔离验证进程把环 flush 进当日生产 pairs 文件 / OrganY 案）污染生产面。
#   同 nucleus/LLMDependencyMetrics.py 的 _ISO_BASE_DIR 先例。
_ISO_BASE_DIR: str | None = None
_last_flush_time = 0.0
# ★第117批 T-117a（方案A）：占闸专用锁。刻意与 _events 的 _lock 分开，
#   避免「拿事件快照」与「抢刷闸」互相排队（原实现的 convoy 正是锁串联造成）。
_gate_lock = threading.Lock()
# ★第117批 T-117a（方案B）：后台守护刷。
#   红线：★禁止在 import 期起线程/做 IO —— 只能由 log_emit/log_receive 懒启动。
_flusher_thread = None
_flusher_started = False
_flusher_lock = threading.Lock()
_flusher_stop = threading.Event()
_FLUSHER_TICK = 0.5  # 后台刷巡检间隔（秒）；真闸仍是 _FLUSH_INTERVAL=2.0

# ★第200批 刀1：判定撤销机制基础设施
#   订阅方提供器：给定 event_type 返回 True/False/None（None=未知，维持原判定）。
#   默认提供器惰性查询 EventBus 订阅表（旁路遥测面，ENABLE_EVENT_BUS=False 时无生产
#   接线 → 对运行路径零副作用）。命中订阅即平反该 emit（压掉 B 路异构发射假阳性）。
_subscription_provider = None


def set_subscription_provider(fn):
    """注入订阅方提供器（测试可注入假提供器；None 恢复默认）。

    提供器签名：``fn(event_type: str) -> bool | None``。
    返回 True 表示「存在订阅方」→ 该 emit 在判定撤销环节被平反（不算孤儿）。
    """
    global _subscription_provider
    _subscription_provider = fn


# ---- ★第201批 刀1：环/窗 参数化读取（防观测面吞噬）----
# 背景：类脑改造（加密脉冲流）会加剧「事件环 + 判定窗」竞争 → 假孤儿爆发、
#       观测面被新脉冲淹没（烛微200前置§3.1）。故三值改为 config 可配置。
# 纪律：
#   · 惰性 import config —— 本模块红线「禁止 import 期起线程/做 IO」，而 config
#     导入会读 data/config_override.json，故绝不在模块顶层引入；
#   · 键缺失/非数值/非法值一律回退默认（绝不抛）—— 故**不用 try/except**，
#     改以 isinstance 守卫实现（铁律150：新 handler 须无 except 或含 LOG_FUNCS）。
def _cfg_positive_int(name, default):
    """读 config 正整型配置；键缺失/布尔/非 int/<=0 → 回退 default。"""
    import config
    _v = getattr(config, name, default)
    if isinstance(_v, bool) or not isinstance(_v, int):
        return default
    return _v if _v > 0 else default


def _cfg_nonneg_float(name, default):
    """读 config 非负数值配置；键缺失/布尔/非数值/<0 → 回退 default。"""
    import config
    _v = getattr(config, name, default)
    if isinstance(_v, bool) or not isinstance(_v, (int, float)):
        return default
    _f = float(_v)
    return _f if _f >= 0 else default


def _ring_size():
    """事件环容量（槽）← PULSE_TRACER_EVENT_RING_SIZE，回退 _MAX_EVENTS。"""
    return _cfg_positive_int("PULSE_TRACER_EVENT_RING_SIZE", _MAX_EVENTS)


def _max_orphans():
    """孤儿记录上限（条）← PULSE_TRACER_MAX_ORPHANS，回退 _MAX_ORPHANS。"""
    return _cfg_positive_int("PULSE_TRACER_MAX_ORPHANS", _MAX_ORPHANS)


def _min_age_sec():
    """孤儿判定窗（秒）← PULSE_TRACER_MIN_AGE_SEC，回退 _DEFAULT_MIN_AGE_SEC。"""
    return _cfg_nonneg_float("PULSE_TRACER_MIN_AGE_SEC", _DEFAULT_MIN_AGE_SEC)

def _target_organ_field_enabled():
    """读 config 布尔开关 ENABLE_TARGET_ORGAN_FIELD（207批·刀1）；缺省 False。"""
    import config
    return bool(getattr(config, "ENABLE_TARGET_ORGAN_FIELD", False))


def _pulse_pair_dump_enabled():
    """读 config 布尔开关 ENABLE_PULSE_PAIR_DUMP（207批·刀3）；缺省 False。"""
    import config
    return bool(getattr(config, "ENABLE_PULSE_PAIR_DUMP", False))


def _get_pair_path():
    """207批·刀3 原单文件 pulse_pairs.jsonl；212批·刀1 改为按日分文件轮转。

    返回 data/monitor/pulse_pairs_YYYYMMDD.jsonl（每日首次 flush 创建新文件，同日追加）。
    不缓存路径：跨日（跨午夜）调用须重算日期，故每次实时拼装当日文件名。
    """
    base = _ISO_BASE_DIR if _ISO_BASE_DIR is not None else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    # ★DTZ005 有意屏蔽：文件名按**本地日期**切分（跨午夜换文件），换 UTC 会差一天。
    day = datetime.now().strftime("%Y%m%d")  # noqa: DTZ005
    return os.path.join(base, "data", "monitor", f"pulse_pairs_{day}.jsonl")


# ★401刀2：pairs 行数状态（跨日换文件 / 被外部删除时按行实测重建，其余按增量累加）
# ★431刀2：裁切低水位比例默认值（真源＝RUNTIME_PARAMS["pulse_pair_trim_low_ratio"]）。
_PAIR_TRIM_LOW_RATIO = 0.9
_PAIR_LINE_STATE: dict = {"path": None, "lines": 0}
_pair_state_lock = threading.Lock()


def _pair_file_cap() -> int:
    """pairs 单文件行数上限 ← RUNTIME_PARAMS["pulse_pair_file_cap"]，回退 _PAIR_FILE_CAP。"""
    try:
        import config
        _rp = getattr(config, "RUNTIME_PARAMS", None) or {}
        _v = _rp.get("pulse_pair_file_cap") if isinstance(_rp, dict) else None
        if isinstance(_v, bool) or not isinstance(_v, int) or _v <= 0:
            return _PAIR_FILE_CAP
        return _v
    except Exception as _e:
        silent_exc(_e, where="utils.pulse_tracer::_pair_file_cap", level="debug")
        return _PAIR_FILE_CAP


def _pair_trim_by_lines_on() -> bool:
    """401刀2 灰度开关 ENABLE_M401_PAIR_TRIM_BY_LINES；缺省 True。

    关闭 ⇒ 回到旧判据（进程内序号比上限，实际永不 trim），零行为变化（旧行为）。
    """
    try:
        import config
        return bool(getattr(config, "ENABLE_M401_PAIR_TRIM_BY_LINES", True))
    except Exception as _e:
        silent_exc(_e, where="utils.pulse_tracer::_pair_trim_by_lines_on", level="debug")
        return True


def _pair_count_lines(path: str) -> int:
    """按行实测文件行数（只在换文件/首见时调用，不进热路径）。"""
    _n = 0
    with open(path, "r", encoding="utf-8", errors="replace") as _f:
        for _l in _f:  # 只计数，不读内容
            _n += 1
    return _n


def _pair_lines_after_append(path: str, appended: int) -> int:
    """追加后文件行数：同路径增量累加；路径变化（跨日）或首见 ⇒ 按行实测。"""
    with _pair_state_lock:
        if _PAIR_LINE_STATE.get("path") != path:
            try:
                _n = _pair_count_lines(path)
            except OSError as _e:
                silent_exc(_e, where="utils.pulse_tracer::_pair_lines_after_append 实测失败", level="debug")
                _n = int(appended or 0)
            _PAIR_LINE_STATE["path"] = path
            _PAIR_LINE_STATE["lines"] = _n
            return _n
        _PAIR_LINE_STATE["lines"] = int(_PAIR_LINE_STATE.get("lines") or 0) + int(appended or 0)
        return int(_PAIR_LINE_STATE["lines"])


def _pair_trim_low_ratio() -> float:
    """★431刀2：裁切低水位比例 ← `RUNTIME_PARAMS["pulse_pair_trim_low_ratio"]`。

    含义：文件超过 `_pair_file_cap()` 时，**一次裁到 cap × ratio**，而不是裁回 cap。
    为什么要这个（431 实测）：旧判据是「超上限就裁回上限」，而 `_dump_pairs` 每次
    只追加几十行 ⇒ 下一轮立刻又超几行 ⇒ 又整体重写一遍 148MB。生产日志实测
    21/22/23 点各 trim 360/445/442 次（≈7.4 次/分钟），稳态 65 GB/小时磁盘写。
    留出 10% 余量后，重写间隔从「几行」变成「5 万行」，频率降约 3 个数量级。

    非法值（bool/非数字/<=0/>1）一律回落默认 0.9 —— 绝不因配置写坏而停掉裁切。
    """
    try:
        import config
        _rp = getattr(config, "RUNTIME_PARAMS", None) or {}
        _v = _rp.get("pulse_pair_trim_low_ratio") if isinstance(_rp, dict) else None
        if isinstance(_v, bool) or not isinstance(_v, (int, float)):
            return _PAIR_TRIM_LOW_RATIO
        _f = float(_v)
        if _f <= 0.0 or _f > 1.0:
            return _PAIR_TRIM_LOW_RATIO
        return _f
    except Exception as _e:
        silent_exc(_e, where="utils.pulse_tracer::_pair_trim_low_ratio", level="debug")
        return _PAIR_TRIM_LOW_RATIO


def _pair_trim_low_water() -> int:
    """★431刀2：裁切目标行数 = `cap × ratio`，且**至少比 cap 小 1**。

    下限保护：cap 很小时（如测试把 cap 设成 3）ratio 取整可能等于 cap，
    那样裁完还是超 ⇒ 下一轮继续裁，等于没修。故强制 `min(cap - 1, ...)`，
    cap <= 1 时无法再降，直接返回 cap（放弃水位线，保功能优先）。
    """
    _cap = _pair_file_cap()
    if _cap <= 1:
        return _cap
    _low = int(_cap * _pair_trim_low_ratio())
    # ★PLR1730：两段 if 合成一次 clamp，语义完全等价（先压到 cap-1 再托到 1）。
    return max(1, min(_cap - 1, _low))


def _backup_pair_file(path: str) -> str:
    """★401刀2：trim 前先备份（同目录 <name>.trim.bak，只保最新一份）。

    ★435刀2：改用**硬链接**（`os.link`）代替 copy2 —— 零拷贝、零写盘 IO。
      硬链接与主文件共享同一 inode；`os.replace(tmp, path)` 后主文件指向新
      inode，备份仍指向旧 inode，内容等于裁前全量（语义不变，431 刀4 测试仍成立）。
      硬链接不可用（跨卷/文件系统不支持/权限）时回退 copy2，行为与改前一致。

    返回备份路径；失败返回空串（不阻断 trim —— 但要留 WARNING，
    因为"删当天更早的数据"这件事一旦无备份不可逆）。
    """
    _bp = path + ".trim.bak"
    try:
        # 只保最新一份：先删旧备份（否则 os.link 会 FileExistsError）
        if os.path.exists(_bp):
            try:
                os.remove(_bp)
            except OSError as _rm_e:
                silent_exc(_rm_e, where="utils/pulse_tracer.py:_backup_pair_file 删旧备份", level="debug")
        try:
            os.link(path, _bp)
            return _bp
        except OSError as _link_e:
            # 硬链接失败 ⇒ 回退 copy2（与改前一致，保证备份一定在）
            silent_exc(_link_e, where="utils/pulse_tracer.py:_backup_pair_file 硬链接回退 copy2", level="debug")
            shutil.copy2(path, _bp)
            return _bp
    except OSError as _e:
        logger.warning("pulse_tracer: [401刀2] trim 前备份失败（继续 trim，数据不可回溯）: %s: %s",
                       type(_e).__name__, _e)
        return ""


def _dump_pairs():
    """207批·刀3：将环内未落盘的 emit/receive 事件追加至当日 pulse_pairs_YYYYMMDD.jsonl。

    212批·刀1：路径改为按日分文件（见 _get_pair_path），每日首次 flush 创建新文件、同日追加。
    按事件序号增量落盘（避免重复）；行含 pulse_id/type/organ/event_type/ts。
    超过 _PAIR_FILE_CAP 行时回写为最近 _PAIR_FILE_CAP 行（观测采样，非全量）。
    仅 ENABLE_PULSE_PAIR_DUMP=True 时由 flush_to_file 调用（默认关，零 IO）。
    """
    global _LAST_PAIR_SEQ
    # ★493.117 刀1（治本·核心）：**锁内序列化**。
    #   病因（20261126 1034 崩溃归因）：改前 `_row` 里 `matched_organs` 是**借引用**
    #   （`e.get("matched_organs", [])`），而 `json.dumps` 在**锁外**执行 ⇒ 后台 flush
    #   线程遍历 list 的同时，`log_receive` 在 `_lock` 内对同一个 list 做 `.append()`
    #   ⇒ list 扩容重分配 ⇒ 遍历旧指针 ⇒ Python 3.14t（GIL 关闭）下 AV（0xc0000005）。
    #   现在：`json.dumps` 挪进 `with _lock:` 内部，产出**不可变 str**；锁外只做文件 IO。
    _lines: list[str] = []
    with _lock:
        _pending = [e for e in _events if e.get("seq", 0) > _LAST_PAIR_SEQ]
        if not _pending:
            return
        for e in _pending:
            _LAST_PAIR_SEQ = max(_LAST_PAIR_SEQ, e.get("seq", 0))
            _row = {
                "pulse_id": e.get("pulse_id", ""),
                "type": e.get("type", ""),
                "organ": e.get("organ", ""),
                "event_type": e.get("event_type", ""),
                "ts": e.get("timestamp", 0.0),
                "seq": e.get("seq", 0),
                "target_organ": e.get("target_organ", ""),
                "amplitude": e.get("amplitude", None),
                "correlation_id": e.get("correlation_id", ""),
                "from": e.get("from", ""),
                # ★493.117 刀2（治本·加固）：显式**复制**，不再借引用。
                #   `or []` 而不是 `, []`：原事件可能显式存 `None`，`list(None)` 抛 TypeError。
                "matched_organs": list(e.get("matched_organs") or []),
                "layer": e.get("layer", ""),
                "ttl_ns": e.get("ttl_ns", None),
            }
            if e.get("type") == "publish":  # ★492.5-6：publish 行附带耗时/锁等待字段
                _row["publish_ms"] = e.get("publish_ms")
                _row["lock_wait_ms"] = e.get("lock_wait_ms")
                _row["queue_depth"] = e.get("queue_depth")
            # ★493.117 刀1：**必须在锁内** dumps —— 此时 `_events` 及其所有子对象
            #   都由 `_lock` 保护，`log_receive` 的 append 也拿同一把锁 ⇒ 不会撞车。
            _lines.append(json.dumps(_row, ensure_ascii=False))
    # ↓ 锁外：只写 str（不可变），绝对安全；IO 不占锁，不卡主循环。
    if not _lines:
        return
    try:
        _path = _get_pair_path()
        os.makedirs(os.path.dirname(_path), exist_ok=True)
        from nucleus.data.m49472_utils import switch_on as _m49472_on, telemetry_fsync_on as _m49472_tf
        _lock_on = bool(_m49472_on("ENABLE_M49470_TRACER_TRIM_LOCK", True))
        def _append_and_maybe_trim():
            import time as _t
            if _m49472_on("ENABLE_M49470_OBS_ATOMIC", True):
                with open(_path, "ab") as _pf:
                    for _l in _lines:
                        _pf.write((_l + "\n").encode("utf-8"))
                    _pf.flush()
                    if _m49472_tf():
                        os.fsync(_pf.fileno())
            else:
                with open(_path, "a", encoding="utf-8") as _pf:
                    for _l in _lines:
                        _pf.write(_l)
                        _pf.write("\n")
            if _pair_trim_by_lines_on():
                _n_lines = _pair_lines_after_append(_path, len(_lines))
                if _n_lines > _pair_file_cap():
                    _trim_pair_file(_path)
        if _lock_on:
            from nucleus.data.atomic_io import lock_for
            with lock_for(_path):
                _append_and_maybe_trim()
        else:
            _append_and_maybe_trim()
    except Exception as e:
        print(f"[WARNING] pulse_tracer._dump_pairs: {type(e).__name__}: {e}")


def _m435_tail_scan(f, keep_lines: int) -> tuple:
    """★435刀2：一次反向 block 读 → (总行数, 保留最后 keep_lines 行的起始字节偏移)。

    为什么反向读：要从文件尾定位「保留后 N 行」的起点，正向读必须把前
    `total - N` 行也过一遍；反向读到第 N 个换行符即可确定 `_start`（一旦确定
    就不再更新），但仍需继续数到文件头拿**总行数**用于「是否超 cap」判据。

    内存：只持有一个 block（默认 1 MiB）——**不再是 readlines 的 O(文件)**。
    末尾无换行时 `keep_lines` 无需 +1（最后一行本身就是完整的第 N 行）。
    空文件 / 总行数 <= keep_lines 时返回 `_start = 0`。
    """
    f.seek(0, os.SEEK_END)
    _size = f.tell()
    if _size <= 0:
        return 0, 0
    f.seek(_size - 1)
    _last = f.read(1)
    _last_has_nl = (_last == b"\n")
    _need = keep_lines if not _last_has_nl else keep_lines + 1
    _pos = _size
    _n = 0
    _start = 0
    _block = 1024 * 1024
    while _pos > 0:
        _read = min(_block, _pos)
        _pos -= _read
        f.seek(_pos)
        _buf = f.read(_read)
        # ★必须走 C 实现：逐字节 Python 循环数 15MB 换行符实测慢 4 倍
        #   （0.899s vs 0.215s，A/B 同文件同口径）——省内存不能拿 CPU 换。
        _cnt = _buf.count(b"\n")
        if not _start and _n + _cnt >= _need:
            # 目标第 _need 个 \n 落在这个 block：split 一次分割后累加求偏移
            #（不用「重复 rfind」——_want 可达 3 万，每次重扫 1MB 会退化成 30GB 扫描）
            _want = _need - _n
            _parts = _buf.split(b"\n")
            _k = len(_parts) - _want
            if _k >= 1:
                # _off = 前 _k 段内容长度 + _k 个分隔符（\n 本身也要越过）
                _off = sum(len(p) for p in _parts[:_k]) + _k
                _start = _pos + _off
        _n += _cnt
    # 行数口径：末尾有换行 ⇒ 换行符数即行数；末尾无换行 ⇒ 最后一行没被 \n 收尾，补 1
    return (_n if _last_has_nl else _n + 1), _start


def _trim_pair_file(path):
    """当日 pulse_pairs_YYYYMMDD.jsonl 超容时保留最近 N 行（观测采样）。

    ★401刀2：①上限取 `_pair_file_cap()`（RUNTIME_PARAMS 单一源）；
             ②回写**前先备份**（等于删掉当天更早的数据，必须可回溯）。
    ★431刀2：③裁到**低水位**（cap×ratio，默认 45 万）而不是裁回 cap。
             旧判据下每次只追加几十行就又超限 ⇒ 每分钟重写 7 次 148MB
             （生产日志实测 1349 次/天）。留 10% 余量后重写间隔变成 5 万行。
    ★435刀2：④**不再 readlines() 全文** —— 反向 block 读一次拿到「总行数 +
               保留起点」，再从起点**分块复制**（4 MiB/块）到 tmp。峰值内存
               从 O(文件) 降到 O(block)；备份改硬链接后，IO 从
               「读全文 + copy2 全文 + 写全文」降到「读全文(仅计数) + 读尾部 + 写尾部」。
    """
    def _m49472_trim_body():
        _cap = _pair_file_cap()
        _low = _pair_trim_low_water()
        try:
            with open(path, "rb") as _f:
                _total, _start = _m435_tail_scan(_f, _low)
            if _total <= _cap:
                return
            if _start <= 0:
                # 定位失败（理论不该发生）⇒ 跳过本轮，绝不退化成全量复制
                logger.warning("pulse_tracer: [435刀2] 尾部定位失败（total=%d low=%d），本轮跳过 trim",
                               _total, _low)
                return
            _bp = _backup_pair_file(path)
            from nucleus.data.m49472_utils import switch_on as _m49472_on3
            if _m49472_on3("ENABLE_M49470_OBS_ATOMIC", True):
                import threading as _th
                _tmp = f"{path}.tmp.{os.getpid()}.{_th.get_ident()}"
            else:
                _tmp = path + ".tmp"
            _copied = 0
            _chunk_size = 4 * 1024 * 1024
            try:
                with open(path, "rb") as _src, open(_tmp, "wb") as _dst:
                    _src.seek(_start)
                    while True:
                        _chunk = _src.read(_chunk_size)
                        if not _chunk:
                            break
                        _dst.write(_chunk)
                        _copied += len(_chunk)
                    _dst.flush()
                _rep_ok = False
                _last_e = None
                _attempts = 3 if _m49472_on3("ENABLE_M49470_OBS_ATOMIC", True) else 1
                for _i in range(_attempts):
                    try:
                        os.replace(_tmp, path)
                        _rep_ok = True
                        break
                    except OSError as _re:
                        _last_e = _re
                        if _i < _attempts - 1:
                            time.sleep(0.05 * (2 ** _i))
                if not _rep_ok:
                    logger.warning("pulse_tracer: [493.472] trim replace 重试耗尽（保留旧文件）: %s: %s",
                                   type(_last_e).__name__, _last_e)
                    raise _last_e
            except Exception:
                try:
                    if os.path.isfile(_tmp):
                        os.remove(_tmp)
                except OSError as _e_rm:
                    silent_exc(_e_rm, where="pulse_tracer::_trim_pair_file.cleanup_tmp", level="debug")
                return
            logger.info("pulse_tracer: [435刀2] pairs 已 trim %d → %d 行（备份=%s，尾部复制 %.1fMB）",
                        _total, _low, _bp or "无", _copied / 1048576.0)
            logger.info("pulse_tracer: [431刀2] 裁到低水位 %d（cap=%d，下次要再长 %d 行才重写）",
                        _low, _cap, _cap - _low)
            with _pair_state_lock:
                if _PAIR_LINE_STATE.get("path") == path:
                    _PAIR_LINE_STATE["lines"] = _low
        except Exception as e:
            print(f"[WARNING] pulse_tracer._trim_pair_file: {type(e).__name__}: {e}")


    try:
        from nucleus.data.m49472_utils import switch_on as _m49472_on
        _lock_on = bool(_m49472_on("ENABLE_M49470_TRACER_TRIM_LOCK", True))
    except Exception as _e_sw:
        silent_exc(_e_sw, where="pulse_tracer::_trim_pair_file.switch", level="debug")
        _lock_on = True
    if _lock_on:
        try:
            from nucleus.data.atomic_io import lock_for
            with lock_for(path):
                return _m49472_trim_body()
        except Exception as _e_lock:
            silent_exc(_e_lock, where="pulse_tracer::_trim_pair_file.lock", level="warning")
            return None
    return _m49472_trim_body()


def _default_bus_sub_provider(event_type):
    """默认订阅方提供器：惰性查询 EventBus 订阅表（旁路遥测面）。

    返回 True=存在匹配订阅（精确或通配）；False=无订阅；None=查询失败（维持原判定）。
    对任意异常静默降级为 None，绝不扰动运行路径。
    """
    try:
        from nucleus.events.EventBus import _match, get_event_bus
        bus = get_event_bus()
        # ★第262批 刀3/刀4：判定函数不再顺手注册接收方（摘除副作用），
        #   且仅认「非观测者」订阅（observer=False）——EventTap/orphan_receivers 等观测者
        #   不再计入孤儿判定的平反依据；通配"**"亦排除（260 甲案已成 observer 兜底的冗余保险）。
        _subs = [s for s in bus._subs.values() if not s.observer]
        # 精确模式匹配（先查公布事件名）
        if any(s.pattern == event_type for s in _subs):
            return True
        try:
            return any(_match(s.pattern, event_type) for s in _subs if s.pattern != "**")
        except Exception as _we:
            silent_exc(_we, "utils/pulse_tracer.py:_default_bus_sub_provider:通配匹配失败", level="debug")
            return False
    except Exception as e:
        silent_exc(e, "utils/pulse_tracer.py:_default_bus_sub_provider", level="debug")
        return None


# 启用默认提供器（★200刀1：判定撤销机制默认生效；查询失败自动降级为原判定）
_subscription_provider = _default_bus_sub_provider


def _get_output_path():
    global _output_path
    if _output_path is None:
        base = _ISO_BASE_DIR if _ISO_BASE_DIR is not None else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        _output_path = os.path.join(base, "data", "monitor", "pulse_trace_events.json")
    return _output_path

def _get_orphan_path():
    global _orphan_path
    if _orphan_path is None:
        base = _ISO_BASE_DIR if _ISO_BASE_DIR is not None else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        _orphan_path = os.path.join(base, "data", "monitor", "pulse_orphans.json")
    return _orphan_path

def log_publish(pulse_id: str, publish_ms: float, lock_wait_ms: float,
                queue_depth: int, correlation_id: str = "") -> None:
    """★492.5-6：把每次 publish 的耗时/锁等待写入 pulse_pairs（观测用）。

    复用与 log_emit 相同的 _events 环（带 seq），仅当 ENABLE_M4925_PUBLISH_TIMING_TRACE
    开时入列；落盘受 ENABLE_PULSE_PAIR_DUMP 控制。关开关则整段不执行，逐字回改前。
    """
    try:
        import config
        if not bool(getattr(config, "ENABLE_M4925_PUBLISH_TIMING_TRACE", True)):
            return
    except Exception as _e:
        silent_exc(_e, where="utils.pulse_tracer::log_publish:gate", level="debug")
        return
    global _EVENT_SEQ
    with _lock:
        _ev = {
            "timestamp": time.time(),
            "type": "publish",
            "organ": "InfoField",
            "event_type": "publish",
            "layer": "",
            "pulse_id": str(pulse_id or ""),
            "publish_ms": float(publish_ms),
            "lock_wait_ms": float(lock_wait_ms),
            "queue_depth": int(queue_depth),
            "target_organ": "",
            "ttl_ns": None,
            "correlation_id": str(correlation_id or ""),
            "matched_organs": [],
            "amplitude": None,
        }
        _ev["seq"] = _EVENT_SEQ
        _EVENT_SEQ += 1
        _events.append(_ev)


def log_emit(organ_name, event_type, layer, pulse_id="", amplitude=None, target_organ="", ttl_ns=None, correlation_id=None):
    """记录脉冲发射事件（207批·刀1：新增 target_organ 语义标注记录 + 填充率生死闸）

    ★487-3：新增 correlation_id 透传（从 emit 处 payload 取），仅加字段不加整个 payload；
      门控由调用方（PulseCore.emit）控制，本函数不读 config。
    """
    # ★431 收尾：去掉 _EMIT_INDEX —— 本函数对它只有下标赋值（非名字绑定），
    #   `global` 声明无效（PLW0602）；留着会让读代码的人误以为这里重建了索引。
    global _TO_EMIT_TOTAL, _TO_EMIT_FILLED, _EVENT_SEQ
    # ★第222批·刀1：int-3幽灵追踪——target_organ 必须为 str，非 str 视为幽灵来源并告警+归一
    if not isinstance(target_organ, str):
        logger.warning(
            "pulse_tracer.log_emit: target_organ 非 str 类型=%.80r（organ=%s event=%s→疑似幽灵源，已归一为空串）",
            target_organ, organ_name, event_type)
        target_organ = ""
    event = {
        "timestamp": time.time(),
        "type": "emit",
        "organ": organ_name,
        "event_type": event_type,
        "layer": layer,
        "pulse_id": pulse_id,
        "amplitude": amplitude,
        "target_organ": target_organ,
        "ttl_ns": ttl_ns,
        "correlation_id": correlation_id or "",
        "matched_organs": []
    }
    with _lock:
        _ek = event_type if isinstance(event_type, str) else str(event_type)
        _EMIT_COUNTS[_ek] = _EMIT_COUNTS.get(_ek, 0) + 1
        event["seq"] = _EVENT_SEQ
        _EVENT_SEQ += 1
        _events.append(event)
        # ★268批 刀1：写 O(1) 索引（pulse_id 非空时）
        if pulse_id:
            _EMIT_INDEX[pulse_id] = event
        if len(_events) > _ring_size():
            _evicted = _events.pop(0)
            # 环溢出逐出时同步摘除索引：仅在索引仍指向同一事件对象时（身份校验，
            # 防重号 pulse_id 串扰误删仍在环内的新事件），避免孤儿索引泄漏。
            _evicted_pid = _evicted.get("pulse_id", "")
            if _evicted_pid and _EMIT_INDEX.get(_evicted_pid) is _evicted:
                _EMIT_INDEX.pop(_evicted_pid, None)
        # 207批·刀1：仅当字段启用时统计填充率（否则恒空无意义，生死闸）
        if _target_organ_field_enabled():
            _TO_EMIT_TOTAL += 1
            if target_organ:
                _TO_EMIT_FILLED += 1
            if _TO_EMIT_TOTAL % _TO_FILL_RATE_EVERY == 0:
                _ratio = (_TO_EMIT_FILLED / _TO_EMIT_TOTAL) * 100.0
                logger.info("pulse_tracer.target_organ 填充率: 窗口=%d 非空=%d 占比=%.1f%%",
                            _TO_EMIT_TOTAL, _TO_EMIT_FILLED, _ratio)
    _ensure_flusher()  # ★T-117a 方案B：运行期懒启动（import 期绝不起线程）

def log_receive(organ_name, event_type, source_organ, pulse_id=""):
    """记录脉冲接收事件（207批·刀3：补 pulse_id 直连，配对从启发式变精确）。

    - pulse_id 非空时按 pulse_id 精确回填对应 emit 的 matched_organs（替代事件类型
      反扫启发式）；为空时维持原有事件类型启发式（向后兼容）。
    - 接收记录直记 pulse_id，供 STDP 成对流落盘精确配对。
    """
    with _lock:
        # ★431 收尾：同 log_emit —— _EMIT_INDEX 只读/下标写，无需 global（PLW0602）。
        global _EVENT_SEQ
        _rk = event_type if isinstance(event_type, str) else str(event_type)
        _RECV_COUNTS[_rk] = _RECV_COUNTS.get(_rk, 0) + 1
        # 207批·刀3 + 268批 刀1：优先按 pulse_id 经 _EMIT_INDEX 做 O(1) 精确回填；
        # 索引未命中（事件已出环 / 非脉冲路由发射）再退化为事件类型启发式反扫兜底。
        if pulse_id:
            _emit_evt = _EMIT_INDEX.get(pulse_id)
            if _emit_evt is not None and _emit_evt.get("type") == "emit":
                if organ_name not in _emit_evt["matched_organs"]:
                    _emit_evt["matched_organs"].append(organ_name)
                _hit = True
            else:
                _hit = False
            if not _hit:
                for evt in reversed(_events):
                    if evt.get("type") == "emit" and evt.get("event_type") == event_type:
                        if organ_name not in evt["matched_organs"]:
                            evt["matched_organs"].append(organ_name)
                        break
        else:
            for evt in reversed(_events):
                if evt.get("type") == "emit" and evt.get("event_type") == event_type:
                    if organ_name not in evt["matched_organs"]:
                        evt["matched_organs"].append(organ_name)
                    break
        _evt = {
            "timestamp": time.time(),
            "type": "receive",
            "organ": organ_name,
            "event_type": event_type,
            "from": source_organ,
            "pulse_id": pulse_id,
        }
        _evt["seq"] = _EVENT_SEQ
        _EVENT_SEQ += 1
        _events.append(_evt)
        if len(_events) > _ring_size():
            _evicted = _events.pop(0)
            _evicted_pid = _evicted.get("pulse_id", "")
            if _evicted_pid and _EMIT_INDEX.get(_evicted_pid) is _evicted:
                _EMIT_INDEX.pop(_evicted_pid, None)
    _ensure_flusher()  # ★T-117a 方案B：运行期懒启动（import 期绝不起线程）


# ★第268批 刀1（丙-1主路）：在 InfoField.publish 收尾记录路由匹配结果，
#   使孤儿判定「发射当场权威」（不等 1.5s 靠 matched_organs 反扫），并让早退三类
#   （expired/duplicate/storm_blocked）归因到 dispatch_loss。
def mark_route_matched(pulse_id, real_matched, universal_matched, dispatched, status):
    """记录某 emit 的路由匹配结果（由 InfoField.publish 收尾调用）。

    Args:
        pulse_id: 发射的 pulse_id（空串直接忽略，零副作用）
        real_matched: 真实器官匹配数（剔除万能器官计数）
        universal_matched: 仅万能器官（血管等）匹配数
        dispatched: 是否成功派发（bool）
        status: 路由态，取值 {"ok","unmatched","expired","duplicate","storm_blocked"}
    """
    if not pulse_id:
        return
    with _lock:
        _evt = _EMIT_INDEX.get(pulse_id)
        if _evt is None or _evt.get("type") != "emit":
            return
        _evt["route_matched"] = {
            "real_matched": real_matched,
            "universal_matched": universal_matched,
            "dispatched": dispatched,
            "status": status,
        }

#: ★379刀2（DJ4-04）：死信判定窗（秒）—— 发布后这么久内无任何 delivery 即算死信。
_DEAD_LETTER_WINDOW_SEC = 60.0
#: event_name -> {"count": int, "first_ts": float, "last_ts": float, "sources": set}
_DEAD_LETTERS: dict = {}
_DEAD_LOCK = threading.Lock()


def note_dead_letter(event_name: str, source: str = "") -> int:
    """★379刀2（DJ4-04）：登记一次**死信**（发布时无任何订阅方匹配）。

    与"孤儿"是两个事实，分开计：
      · 死信：**发布时**就没有订阅方 ⇒ 这次投递必然 0 次；
      · 孤儿：发布点**在 AST 调用图里没有上游** ⇒ 是结构问题，不是投递问题。

    Returns: 该事件名累计死信数（便于调用方就地判断是否要降噪）。
    """
    _n = str(event_name or "")
    if not _n:
        return 0
    _now = time.time()
    with _DEAD_LOCK:
        _d = _DEAD_LETTERS.setdefault(_n, {"count": 0, "first_ts": _now,
                                           "last_ts": _now, "sources": set()})
        _d["count"] = int(_d.get("count") or 0) + 1
        _d["last_ts"] = _now
        if source:
            _d["sources"].add(str(source))
        return int(_d["count"])


def dead_letter_stats() -> dict:
    """★379刀2（DJ4-04）：死信读数（**按事件名分桶**；与孤儿分开报）。"""
    with _DEAD_LOCK:
        _items = [{"event": _k, "count": int(_v.get("count") or 0),
                   "first_ts": _v.get("first_ts"), "last_ts": _v.get("last_ts"),
                   "sources": sorted(_v.get("sources") or [])}
                  for _k, _v in _DEAD_LETTERS.items()]
    _items.sort(key=lambda x: -x["count"])
    return {"window_sec": _DEAD_LETTER_WINDOW_SEC,
            "total": sum(i["count"] for i in _items),
            "distinct_events": len(_items),
            "items": _items}


def reset_dead_letters() -> None:
    """清空死信计数（**仅供测试/诊断**；生产运行期不要调）。"""
    with _DEAD_LOCK:
        _DEAD_LETTERS.clear()


def traffic_counts() -> dict:
    """★402刀2：运行面**累计**收发计数快照（emit / receive 按事件名分桶）。

    调用方拿到快照后自行做差得到窗口增量（死信台账每 300s 取一次）。
    之所以返回累计量而非窗口量：本模块不该替调用方决定窗口长度。
    """
    with _lock:
        _e = dict(_EMIT_COUNTS)
        _r = dict(_RECV_COUNTS)
    return {"emits": _e, "receives": _r,
            "distinct_emitted": len(_e), "distinct_received": len(_r)}


def reset_traffic_counts() -> None:
    """清空运行面收发计数（**仅供测试/诊断**；生产运行期不要调）。"""
    with _lock:
        _EMIT_COUNTS.clear()
        _RECV_COUNTS.clear()


def orphan_dead_report(events=None, min_age=None, subscription_provider=None,
                        ast_upstream_provider=None) -> dict:
    """★379刀2（DJ4-04）：**两侧读数并列**（不给合并总数 —— 混报正是本刀要修的病）。

    Args:
        events: 事件环（None ⇒ 取当前环快照，行为与 _detect_orphans 一致）
        ast_upstream_provider: 可选，给定 event_type 返回"该发布点是否有上游"
            （由 CallGraph 脉冲通道提供，见 379刀1 `_build_pulse_call_chain`）

    Returns:
        {orphans: {...}, dead_letters: {...}, ast_orphans: {...}, note: str}
    """
    _ev = [] if events is None else events
    _orph = _detect_orphans(_ev, min_age=min_age,
                            subscription_provider=subscription_provider)
    _ast = {"checked": 0, "orphan_publishers": [], "unavailable": True}
    if ast_upstream_provider is not None:
        _ast = {"checked": 0, "orphan_publishers": [], "unavailable": False}
        for _o in _orph:
            _ast["checked"] += 1
            try:
                if not ast_upstream_provider(_o.get("event_type") or ""):
                    _ast["orphan_publishers"].append(_o.get("event_type"))
            except Exception as _e:
                silent_exc(_e, "utils/pulse_tracer.py:orphan_dead_report ast",
                           level="debug")
        _ast["orphan_publishers"] = sorted(set(_ast["orphan_publishers"]))
    return {
        "orphans": {"total": len(_orph),
                    "kind": "no_receiver_emit",
                    "basis": "发射后 min_age 秒内无器官接收（运行态）"},
        "dead_letters": dead_letter_stats(),
        "ast_orphans": _ast,
        "note": ("死信=发布时无订阅方（投递 0 次）；孤儿=发布点在 AST 调用图无上游。"
                 "两者不混报（★379刀2（DJ4-04））"),
    }


def _detect_orphans(events, min_age=None, subscription_provider=None):
    """检测孤儿脉冲：发射超过min_age秒且无接收的emit事件。

    ★第200批 刀1（判定撤销机制）：新增 subscription_provider 形参。
    若提供器对某 event_type 返回 True（存在订阅方 → 旁路遥测面已登记接收方），
    则该 emit 视为"判定面伪孤儿"予以平反（压掉 B 路异构发射假阳性），不再计入孤儿。
    提供器返回 None（未知/查询失败）时维持原判定（保守）。

    ★第201批 刀1（环窗参数化）：min_age 改为 None 哨兵 —— 未显式传入时取
    ``_min_age_sec()``（config PULSE_TRACER_MIN_AGE_SEC，默认 1.5s，与原生产路径一致）。
    判定用 ``is None`` 而非真值判断：min_age=0.0 是合法值（零窗仍须生效）。
    """
    if min_age is None:
        min_age = _min_age_sec()
    orphans = []
    now = time.time()
    for evt in events:
        if evt.get("type") != "emit":
            continue
        if (now - evt["timestamp"]) < min_age:
            continue
        # ★第268批 刀1（丙-1主路）：判据升四态——发射当场（路由层）权威，不等 1.5s。
        _rm = evt.get("route_matched")
        _has_rm = _rm is not None
        if _has_rm:
            # 1) 主路已打点且真实匹配 > 0 → 当场平反（迟到 receive 回填亦走此路径）
            # 2) 主路已打点且真实匹配 == 0 → 真孤儿候选（往下走 subscription/白名单）
            _real_matched_count = _rm.get("real_matched", 0)
            _matched = evt.get("matched_organs") or []
            # universal_only 仍按「剔除万能器官后的真实匹配」判（覆盖 route_matched 未细分 universal 的情况）
            _universal_only = (bool(_matched)
                               and len([o for o in _matched if o not in _UNIVERSAL_ONLY_ORGANS]) == 0
                               and _real_matched_count == 0)
            if _real_matched_count > 0:
                continue
        else:
            # 3) 无 route_matched（早退/未打点/已出环）→ 现 264 红线：剔除万能器官后的真实匹配数
            _matched = evt.get("matched_organs") or []
            _real_matched_count = len([o for o in _matched if o not in _UNIVERSAL_ONLY_ORGANS])
            _universal_only = bool(_matched) and _real_matched_count == 0
            if _real_matched_count > 0:
                continue
        # 4) ★200刀1：订阅表兜底 —— 存在「非观测者」订阅方则平反（subscription_provider 已剔除 observer）
        if subscription_provider is not None:
            try:
                _has_sub = subscription_provider(evt["event_type"])
            except Exception as _pe:
                silent_exc(_pe, "utils/pulse_tracer.py:_detect_orphans:提供器异常", level="debug")
                _has_sub = None
            if _has_sub is True:
                continue
        # ★204批·刀4：报告即终点白名单 —— 快照类事件本就'报告即终点'
        if evt.get("event_type") in _REPORT_ENDPOINT_WHITELIST:
            continue
        orphans.append({
            "timestamp": evt["timestamp"],
            "organ": evt["organ"],
            "event_type": evt["event_type"],
            "layer": evt.get("layer", ""),
            "pulse_id": evt.get("pulse_id", ""),
            # ★第264批 刀2：判据红线字段——剔除万能器官后的真实匹配数；
            # ★第268批 刀1：route_status 附路由态（None=未打点）供 dispatch_loss 诊断
            "real_matched_count": _real_matched_count,
            "universal_only": _universal_only,
            "route_status": _rm.get("status") if _has_rm else None,
            "error": "孤儿脉冲: 发射后无器官接收",
            # ★379刀2（DJ4-04）：本条目统计的是"发射后无接收"，**不是** AST 孤儿。
            #   两个事实分开命名，避免"孤儿=0 vs 死信 716"这类跨面冲突。
            "kind": "no_receiver_emit",
        })
    return orphans

def _claim_flush_gate() -> bool:
    """★第117批 T-117a（方案A）：原子占闸 —— 判过的瞬间即占位。

    原实现是**头判尾更**：本函数开头判「距上次 >= _FLUSH_INTERVAL？」、
    却在函数**末尾**（完成两轮 safe_write_json 之后）才更新 _last_flush_time。
    闸非原子 => 突发窗内 k 个并发者全部判「该我刷」，k 份近乎同内容的重复写
    去排同一把 per-path 锁 = **写放大 k×**，且无一是必要 IO（烛微实测 19:35 块
    参与者 11 个线程，等待者=器官接收线程，卡在业务之前 → 拖死器官主循环）。

    改为「判 + 更」在同一把 _gate_lock 内一次完成：一个 2s 窗口内恒定只有 1 个
    写者能穿越，写放大 11× → 1×。
    """
    global _last_flush_time
    with _gate_lock:
        _now = time.time()
        if _now - _last_flush_time < _FLUSH_INTERVAL:
            return False
        _last_flush_time = _now  # 判完立刻占闸
        return True


def _flusher_loop():
    """★第117批 T-117a（方案B）：后台守护刷循环。

    器官主循环（BasePulseOrgan 的 emit/handle）不再承担同步 IO；
    真正的写盘发生在这里，频率仍受 _claim_flush_gate 的 2s 闸约束。
    """
    while not _flusher_stop.is_set():
        _flusher_stop.wait(_FLUSHER_TICK)
        if _flusher_stop.is_set():
            break
        if not _events:
            continue  # 无事件则不做无谓 IO
        try:
            flush_to_file()
        except Exception as _fe:
            print(f"[WARNING] pulse_tracer.flusher: "
                  f"{type(_fe).__name__}: {_fe}")


def _ensure_flusher():
    """★第117批 T-117a（方案B）：首次记录事件时懒启动后台刷线程。

    ★红线：本函数**只能**由 log_emit / log_receive 在运行期调用；
    模块 import 期绝不起线程、绝不做 IO（潜意识 :466 案反复验证的教训）。
    """
    global _flusher_thread, _flusher_started
    if _flusher_started:
        return
    with _flusher_lock:
        if _flusher_started:
            return
        _flusher_started = True
        _flusher_thread = threading.Thread(
            target=_flusher_loop, name="PulseTracerFlusher", daemon=True)
        _flusher_thread.start()


def _flush_at_exit():
    """进程退出前终刷（atexit）—— 绕过 2s 闸，但不为无事件做无谓 IO。"""
    try:
        if not _events:
            return
        _flusher_stop.set()
        flush_to_file(force=True)
    except Exception as e:
        silent_exc(e, "utils/pulse_tracer.py:169:退出终刷异常", level="warning")


atexit.register(_flush_at_exit)


# ★401刀2：孤儿环形 JSONL（按天轮转）—— 数组文件仍是 UI 口径（2s 轮询，必须小），
#   环形文件才是「同日全量、跨日不累计」的回归/审计口径。
_ORPHAN_RING_STATE: dict = {"path": None, "lines": 0}
_ORPHAN_RING_FALLBACK = 5000


def _today_start_ts() -> float:
    """今日 00:00 的时间戳（本地时区）。"""
    # ★DTZ005/DTZ001 有意屏蔽：算的是**本地**今日 00:00（孤儿环按本地日切分）。
    _n = datetime.now()  # noqa: DTZ005
    return datetime(_n.year, _n.month, _n.day).timestamp()  # noqa: DTZ001


def _orphan_ring_max() -> int:
    """环形上限 ← RUNTIME_PARAMS["pulse_tracer_orphan_ring_max"]，回退 5000。"""
    try:
        import config
        _rp = getattr(config, "RUNTIME_PARAMS", None) or {}
        _v = _rp.get("pulse_tracer_orphan_ring_max") if isinstance(_rp, dict) else None
        if isinstance(_v, bool) or not isinstance(_v, int) or _v <= 0:
            return _ORPHAN_RING_FALLBACK
        return _v
    except Exception as _e:
        silent_exc(_e, where="utils.pulse_tracer::_orphan_ring_max", level="debug")
        return _ORPHAN_RING_FALLBACK


def _orphan_ring_path() -> str:
    """data/monitor/pulse_orphans_YYYYMMDD.jsonl（每次实时拼装，跨午夜自动换文件）。"""
    base = (_ISO_BASE_DIR if _ISO_BASE_DIR is not None
            else os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    # ★DTZ005 有意屏蔽：同 pairs —— 孤儿环文件名按本地日期切分。
    _day = datetime.now().strftime("%Y%m%d")  # noqa: DTZ005
    return os.path.join(base, "data", "monitor", f"pulse_orphans_{_day}.jsonl")


def _ring_append_orphans(rows) -> None:
    """★401刀2：新孤儿追加进当日 JSONL 环形；超过 maxlen 回写最近 maxlen 行。"""
    _rows = [r for r in (rows or []) if isinstance(r, dict)]
    if not _rows:
        return
    _cap = _orphan_ring_max()
    _p = _orphan_ring_path()
    try:
        os.makedirs(os.path.dirname(_p), exist_ok=True)
        with open(_p, "a", encoding="utf-8") as _f:
            _f.writelines(json.dumps(_r, ensure_ascii=False) + "\n" for _r in _rows)
        with _pair_state_lock:
            _first = _ORPHAN_RING_STATE.get("path") != _p
            _ORPHAN_RING_STATE["path"] = _p
            if _first:
                try:
                    _n = _pair_count_lines(_p)
                except OSError as _e:
                    silent_exc(_e, where="utils.pulse_tracer::_ring_append_orphans 实测失败", level="debug")
                    _n = len(_rows)
            else:
                _n = int(_ORPHAN_RING_STATE.get("lines") or 0) + len(_rows)
            _ORPHAN_RING_STATE["lines"] = _n
        if _n > _cap:
            with open(_p, "r", encoding="utf-8", errors="replace") as _f:
                _lines = _f.readlines()
            _keep = _lines[-_cap:]
            _tmp = _p + ".tmp"
            with open(_tmp, "w", encoding="utf-8") as _f:
                _f.writelines(_keep)
            os.replace(_tmp, _p)
            with _pair_state_lock:
                _ORPHAN_RING_STATE["lines"] = len(_keep)
    except Exception as _e:
        silent_exc(_e, where="utils.pulse_tracer::_ring_append_orphans", level="debug")


def flush_to_file(force: bool = False):
    """将当前事件列表写入JSON文件，同时更新孤儿脉冲记录
    
    优化：
    1. 频率限制：每2秒最多写入一次，避免频繁IO和竞态条件
    2. 原子写：使用safe_write_json，避免写入中途被读取导致解析失败
    3. 类型修复：default=[]而不是default={}
    """
    # ★第117批 T-117a（方案A）：原「本处判、函数尾更」的头判尾更已改为原子占闸，
    #   详见 _claim_flush_gate 的注释。force=True（atexit 终刷）绕过 2s 闸。
    # 207批·刀3：成对流落盘双保险（10min 强制 flush，绕过 2s 闸）
    if _pulse_pair_dump_enabled():
        global _LAST_PAIR_FLUSH_TS
        _now = time.time()
        if _now - _LAST_PAIR_FLUSH_TS >= _PAIR_FLUSH_EVERY_SEC:
            # ★493.117 刀4（治标·隔离）：pair dump 抛任何 Python 异常都不得带死
            #   flusher 线程（`_flusher_loop` 的 try 在**外层**，一旦线程 die 就再也不会刷）。
            #   ⚠ C 层 AV **不是** Python 异常，catch 不到 —— 本层只防 Python 异常；
            #     AV 的根治在刀1/刀2（锁内序列化 + 显式复制）。
            try:
                _dump_pairs()
            except Exception as _de:  # noqa: BLE001
                print(f"[WARNING] pulse_tracer.flush_to_file.pair_dump(60s): "
                      f"{type(_de).__name__}: {_de}")
            _LAST_PAIR_FLUSH_TS = _now
    if not force and not _claim_flush_gate():
        return

    try:
        path = _get_output_path()
        orphan_path = _get_orphan_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        # 207批·刀3：成对流随 2s 闸落盘（增量、去重、超容回写）
        if _pulse_pair_dump_enabled():
            # ★493.117 刀4（治标·隔离）：同上——异常隔离，不让 pair dump 打断
            #   主 flush（`safe_write_json` / 孤儿检测 / STDP 都要继续跑）。
            try:
                _dump_pairs()
            except Exception as _de:  # noqa: BLE001
                print(f"[WARNING] pulse_tracer.flush_to_file.pair_dump(2s): "
                      f"{type(_de).__name__}: {_de}")

        with _lock:
            events_snapshot = list(_events)

        # 写入实时事件（原子写）
        safe_write_json(path, events_snapshot[-150:], backup=False)

        # 检测孤儿脉冲（★200刀1：传入订阅方提供器做判定撤销兜底）
        #   ★201刀1：判定窗不再硬编码 1.5，改由 _detect_orphans 取 config
        #     PULSE_TRACER_MIN_AGE_SEC（默认 1.5 → 零行为变化）
        new_orphans = _detect_orphans(
            events_snapshot, subscription_provider=_subscription_provider)

        # 读取已有孤儿记录，合并去重（修复：default=[]而不是{}）
        existing_orphans = []
        if os.path.exists(orphan_path):
            # ★275批刀1：观测面劣化不再被静默吞 —— 全零文件即 WARN。
            #   机理：safe_write_json 走 tmp+os.replace，非正常终止会留下全零文件；
            #   而 safe_read_json(default=[]) 把劣化降级成 [] ⇒ "没有孤儿"的假绿。
            try:
                with open(orphan_path, "rb") as _of:
                    _raw_orphan = _of.read()
                if _raw_orphan and all(_b == 0 for _b in _raw_orphan):
                    logger.warning(
                        "pulse_tracer: [孤儿判定] pulse_orphans.json 读取失败"
                        "（全零文件 size=%d）——降级为默认空列表，请检查 safe_write_json",
                        len(_raw_orphan))
            except Exception as _raw_e:
                logger.debug(
                    "pulse_tracer: [孤儿判定] pulse_orphans.json 预检异常: %s",
                    type(_raw_e).__name__)
            try:
                existing_orphans = safe_read_json(orphan_path, default=[])
                if not isinstance(existing_orphans, list):
                    existing_orphans = []
            except Exception as e:
                print(f"[WARNING] pulse_tracer.py:128: {type(e).__name__}: {e}")
                existing_orphans = []

        # ★401刀2：孤儿**不再跨天累计** —— 只保留当日（更早的整批丢弃）。
        #   旧实现把历史数组整体读回再追加 ⇒ 变成"最大 N 条的跨天混合堆"，
        #   看板分不清"今天新出现"还是"上月底遗留"。按 timestamp 切日，无歧义。
        _day_start = _today_start_ts()
        _before_n = len(existing_orphans)
        existing_orphans = [
            o for o in existing_orphans
            if isinstance(o, dict) and float(o.get("timestamp", 0) or 0) >= _day_start]
        if _before_n != len(existing_orphans):
            logger.info("pulse_tracer: [401刀2] 孤儿数组跨天清理 %d → %d 条（只保当日）",
                        _before_n, len(existing_orphans))

        # 去重：基于 timestamp + organ + event_type
        existing_keys = set()
        for o in existing_orphans:
            if isinstance(o, dict):
                key = f"{o.get('timestamp',0):.3f}_{o.get('organ','')}_{o.get('event_type','')}"
                existing_keys.add(key)

        for o in new_orphans:
            if not isinstance(o, dict):
                continue
            key = f"{o['timestamp']:.3f}_{o['organ']}_{o['event_type']}"
            if key not in existing_keys:
                existing_orphans.append(o)
                existing_keys.add(key)

        # 限制总数（★201刀1：上限改由 config PULSE_TRACER_MAX_ORPHANS 驱动）
        _orphan_cap = _max_orphans()
        if len(existing_orphans) > _orphan_cap:
            existing_orphans = existing_orphans[-_orphan_cap:]

        # 原子写孤儿记录
        safe_write_json(orphan_path, existing_orphans, backup=False)
        # ★401刀2：同日全量进环形 JSONL（跨日自动换文件；数组只作 UI 视图）
        _ring_append_orphans(new_orphans)

        # ★第258批 刀1：孤儿心跳线（观测面零语义变更；V 窗取数定案前先点亮可观测入口）
        #   落点：孤儿已写盘（上方 safe_write_json），new_orphans 与 events_snapshot 仍在手，五个数全齐。
        #   节流：每 _ORPHAN_HEARTBEAT_EVERY_SEC 一行，2s 闸下一夜≤24行；异常由外层 try 兜底。
        global _LAST_ORPHAN_HEARTBEAT_TS
        _now_hb = time.time()
        if _now_hb - _LAST_ORPHAN_HEARTBEAT_TS >= _ORPHAN_HEARTBEAT_EVERY_SEC:
            _LAST_ORPHAN_HEARTBEAT_TS = _now_hb
            _hb_emits = [e for e in events_snapshot if e.get("type") == "emit"]
            _hb_N = len(_hb_emits)                       # 环内 emit 条数（判定基数）
            # ★第273批 刀2：_hb_M 加 min_age 过龄过滤（与 _detect_orphans 同口径）。
            #   原口径不查龄期，而 _detect_orphans 先按 1.5s 跳过未到龄者 ⇒
            #   启动风暴期整环 emit 全"未到判定龄"却被记成"未回填=满额"（稳定虚报）。
            #   _hb_Y = 未到龄数，使启动窗能读到"未到龄"而不是"未回填=满额"。
            _hb_age = _min_age_sec()
            _hb_Y = 0                                   # 未到判定龄（尚未进入判定面）
            _hb_overdue = []                            # 已过龄（真正进入判定面）
            for _e in _hb_emits:
                if (_now_hb - _e.get("timestamp", 0)) < _hb_age:
                    _hb_Y += 1
                else:
                    _hb_overdue.append(_e)
            _hb_M = sum(1 for e in _hb_overdue if not e.get("matched_organs"))  # 过龄且未回填
            _hb_X = 0                                   # 被订阅表平反的条数（提供器内部已防御，直接调）
            if _subscription_provider is not None:
                for e in _hb_emits:
                    if _subscription_provider(e.get("event_type")) is True:
                        _hb_X += 1
            _hb_W = 0                                   # 通配订阅计数（必须带，否则无法区分健康/失明）
            from nucleus.events.EventBus import get_event_bus
            _hb_bus = get_event_bus()
            if _hb_bus is not None:
                _hb_W = _hb_bus.subscription_count("**")
            # ★第268批 刀1：主路自证覆盖率（健康线）+ 派发丢包（dispatch_loss，按 status 分桶）
            _hb_R = sum(1 for e in _hb_emits if e.get("route_matched") is not None)
            _hb_L = 0
            _hb_L_by_status = {}
            for e in _hb_emits:
                _rm = e.get("route_matched")
                if _rm is None:
                    continue
                _expected = _rm.get("real_matched", 0)
                _matched = e.get("matched_organs") or []
                _arrived = len([o for o in _matched if o not in _UNIVERSAL_ONLY_ORGANS])
                _loss = _expected - _arrived
                if _loss > 0:
                    _hb_L += _loss
                    _st = _rm.get("status", "unknown")
                    _hb_L_by_status[_st] = _hb_L_by_status.get(_st, 0) + _loss
            _hb_K = len(new_orphans)                    # 本轮新增孤儿
            # ★第273批 刀2：原触发条件「K==0 且 通配>0」前提已过期（260甲案已删通配短路、
            #   262 已过滤 observer），且该 WARN 不带任何计数——恰在最可疑的时刻全省读数。
            #   新条件：K==0 且过龄未回填>0（判定面有嫌疑却零产出＝最可疑）。
            #   WARN 与 INFO 同带全量读数（含未到龄），不再空口告警。
            if _hb_K == 0 and _hb_M > 0:
                logger.warning(
                    "pulse_tracer: [孤儿判定] 判定面零产出但有过龄未回填"
                    "（基数=%d 未回填=%d 平反=%d 通配=%d 孤儿=%d 主路自证=%d 派发丢包=%d 未到龄=%d）",
                    _hb_N, _hb_M, _hb_X, _hb_W, _hb_K, _hb_R, _hb_L, _hb_Y)
            else:
                logger.info(
                    "pulse_tracer: [孤儿判定] 基数=%d 未回填=%d 平反=%d 通配=%d 孤儿=%d 主路自证=%d 派发丢包=%d 未到龄=%d",
                    _hb_N, _hb_M, _hb_X, _hb_W, _hb_K, _hb_R, _hb_L, _hb_Y)
            if _hb_L > 0:
                logger.info(
                    "pulse_tracer: [dispatch_loss] 分桶=%s", _hb_L_by_status)

        # ★第117批 T-117a：此处的 _last_flush_time 更新已删除（头判尾更的根因），
        #   占位统一在 _claim_flush_gate 内「判完即占」完成。
    except Exception as e:
        print(f"[WARNING] pulse_tracer.py:152: {type(e).__name__}: {e}")



