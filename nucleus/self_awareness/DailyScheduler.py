# -*- coding: utf-8 -*-
"""自我认知引擎 · 每日低频调度器（★主线第37批 T1 / P2-210）。

背景（第36批核实结论）：
    `main.py:_init_self_awareness()` 只**注册**分析器，全库**无** `run_all_analyses()`
    生产调用点 → 设计 §5.6「每日凌晨自动生成报告」未落地，引擎"集成但未调度"。
    ★主线第77批摸底更正：本模块即为该缺口的修复（第37批 T1），
    且 `start_daily_schedule()` 已在 `main.py` 接线启动 →
    上方背景描述的是**修复前**状态，该债务可关闭。
    本模块补上这一环：框架运行时由一个**低优先级 daemon 线程**每天触发一次
    分析 + 报告落盘，让引擎真正"跑起来"。

设计要点：
    · 低频      默认每天 03:00（低峰期），每 60s 轮询一次判断是否到期；
    · 防重复    当天已有报告文件（`report_YYYYMMDD_*.txt`）→ 跳过（重启不重跑）；
    · 异常隔离  单个分析器失败由引擎自身容错（`_run_with_timeout` → timeout/异常
                只打 WARNING 并跳过）；调度层再兜一层 `except`，保证线程不退出；
    · 零副作用  `ENABLE_SELF_AWARENESS_DAILY_SCHEDULE=False` 时不创建任何线程；
    · 可测      `engine` / `now_fn` / `check_interval` / `output_dir` / `project_root`
                全部可注入，单元测试无需真等 24 小时。

线程模型：
    `threading.Thread(..., daemon=True)` + `threading.Event` 停止信号。
    框架退出走 `os._exit()`（跳过 atexit），daemon 线程随进程终止，无需显式清理；
    但仍提供 `stop()` 供测试与优雅关闭使用。
"""

import os
import threading
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

from nucleus._env import is_test_env
from nucleus._silent_except import silent_exc
from nucleus.logger import get_module_logger


def _m286_retain_dated(dir_path: str, prefix: str, keep: int = 7) -> int:
    """★286批刀2：滚动保留 dated 文件（如 insight_board_YYYYMMDD.json），只留最近 keep 份。

    返回删除的份数。失败静默降级（每日低频任务，不影响主流程）。
    """
    _removed = 0
    try:
        _files = sorted(f for f in os.listdir(dir_path)
                        if f.startswith(prefix) and f.endswith(".json"))
        for _old in _files[:-keep]:
            try:
                os.remove(os.path.join(dir_path, _old))
                _removed += 1
            except OSError as _e174:
                silent_exc(_e174, where="nucleus/self_awareness/DailyScheduler.py::_m286_retain_dated.53", level="debug")
                pass
    except OSError as _e177:
        silent_exc(_e177, where="nucleus/self_awareness/DailyScheduler.py::_m286_retain_dated.56", level="debug")
        pass
    return _removed


def _a3_sample_rss_threads():
    """165批A3：采样本进程 RSS（字节）与活跃线程数；psutil 不可用时优雅降级。"""
    try:
        import psutil
        _rss = int(psutil.Process(os.getpid()).memory_info().rss)
    except Exception as _e:
        _module_logger.warning(f"异常已忽略（需关注）: {type(_e).__name__}: {_e}")
        _rss = None
    try:
        _threads = threading.active_count()
    except Exception as _e:
        _module_logger.warning(f"异常已忽略（需关注）: {type(_e).__name__}: {_e}")
        _threads = None
    return _rss, _threads


_module_logger = get_module_logger("SelfAwarenessDailyScheduler")

# ★493.473补正 P2-2：触发状态锁/钩子执行串行锁（模块级一次性建立，无懒初始化竞态）
_M49387_STATE_LOCK = threading.RLock()
_M49387_HOOK_EXEC_LOCK = threading.Lock()

#: 默认轮询间隔（秒）。每轮醒来判断一次「今天是否已过调度点且尚未执行」。
DEFAULT_CHECK_INTERVAL_SEC = 60.0


def _m312_as_dict(value: Any, where: str) -> dict:
    """★第312批 刀3：把上游返回值兑成 dict（None / 其他类型 ⇒ 空 dict + WARNING 留痕）。

    留痕行不能比它观测的代码更脆：`rescan_high_risk_levels()` 走异常路径时可能返回
    None，原来直接 `.get()` 会在这里自抛 AttributeError，把「回扫失败」升级成
    「整个每日拍失败」。守卫放在读之前，**不吞上游异常**（异常仍由外层 except
    silent_exc 留痕），只把「读数缺失」变成「读数为空」。
    """
    if isinstance(value, dict):
        return value
    _module_logger.warning(
        "[312刀3] %s 返回非 dict（%s），按空 dict 处理", where, type(value).__name__)
    return {}


def _cfg(name: str, default: Any) -> Any:
    """读取 config 配置项（导入失败或缺失时回退默认值）。"""
    try:
        import config as _c
        return getattr(_c, name, default)
    except Exception as _e:  # pragma: no cover - 配置模块缺失属环境异常
        _module_logger.debug("读取配置 %s 失败，用默认值: %s: %s",
                             name, type(_e).__name__, _e)
        return default


def _m380_pulse_snapshot(write: bool = False) -> dict:
    """★380刀2（T-380-CallGraph接线）：自检轮次用的脉冲链快照（379刀1 的链 + 379刀2 的死信/孤儿）。

    为什么要接进轮次：379 刀1 的 `_build_pulse_call_chain` 建好后**只有单测在调**，
    等于能力落地但没人用（铁律：既有能力未接线）。轮次是天然的调用点（1 次/天，
    IO 可忽略），且 profile 与它同目录，审计时一眼能对照。

    Args:
        write: True 才落盘 `data/reports/pulse_call_chain.json`（单测传 False）

    Returns:
        dict: {chain_path, chain_stats, orphans, dead_letters, separated, error}
    """
    _out = {"chain_path": "", "chain_stats": {}, "orphans": 0,
            "dead_letters": 0, "separated": True, "error": ""}
    try:
        from nucleus.self_inspector import SelfInspector as _SI380
        _ins = _SI380.__new__(_SI380)
        _rep = _ins._build_pulse_call_chain(write=bool(write))
        _out["chain_path"] = str(_rep.get("written") or "")
        _out["chain_stats"] = dict(_rep.get("stats") or {})
        _up = {str((c.get("publisher") or {}).get("method") or ""): bool(c.get("upstream"))
               for c in (_rep.get("chains") or [])
               if (c.get("publisher") or {}).get("method")}
        from utils.pulse_tracer import orphan_dead_report as _odr380
        _view = _odr380(ast_upstream_provider=lambda _e: _up.get(str(_e), True))
        _out["orphans"] = int((_view.get("orphans") or {}).get("total") or 0)
        _out["dead_letters"] = int((_view.get("dead_letters") or {}).get("total") or 0)
        _out["separated"] = "total" not in _view
    except Exception as _e:
        silent_exc(_e, where="DailyScheduler::_m380_pulse_snapshot", level="warning")
        _out["error"] = "%s: %s" % (type(_e).__name__, _e)
    return _out


def schedule_enabled() -> bool:
    """每日调度总开关（`ENABLE_SELF_AWARENESS_DAILY_SCHEDULE`，默认 True）。"""
    return bool(_cfg("ENABLE_SELF_AWARENESS_DAILY_SCHEDULE", True))


def schedule_hour() -> int:
    """每日触发时刻（时，0-23）。越界自动收敛到合法区间。"""
    try:
        _v = int(_cfg("SELF_AWARENESS_SCHEDULE_HOUR", 3))
    except Exception as _e174:
        silent_exc(_e174, where="nucleus/self_awareness/DailyScheduler.py::schedule_hour.152", level="debug")
        _v = 3
    return min(max(_v, 0), 23)


def schedule_minute() -> int:
    """每日触发时刻（分，0-59）。越界自动收敛到合法区间。"""
    try:
        _v = int(_cfg("SELF_AWARENESS_SCHEDULE_MINUTE", 0))
    except Exception as _e174:
        silent_exc(_e174, where="nucleus/self_awareness/DailyScheduler.py::schedule_minute.161", level="debug")
        _v = 0
    return min(max(_v, 0), 59)


def default_output_dir() -> str:
    """报告与画像的输出目录（相对项目根，默认 `data/self_awareness`）。"""
    return str(_cfg("SELF_AWARENESS_OUTPUT_DIR", "data/self_awareness"))


def _project_root() -> str:
    """项目根（本文件的 ../../..）。"""
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class SelfAwarenessDailyScheduler:
    """每日一次触发自我认知分析 + 报告落盘的后台调度器。

    参数:
        engine: 自我认知引擎实例；None 时惰性取全局单例
            （`get_self_awareness_engine()`）。测试可注入假引擎。
        now_fn: 取当前时间的可调用对象，默认 `datetime.now`。测试注入以模拟时刻。
        check_interval: 轮询间隔（秒）；None 时读配置
            `SELF_AWARENESS_SCHEDULE_CHECK_INTERVAL_SEC`（默认 60）。
        output_dir: 落盘目录；None 时读配置 `SELF_AWARENESS_OUTPUT_DIR`。
        project_root: 项目根；None 时按本文件位置推导。

    示例:
        >>> s = SelfAwarenessDailyScheduler(engine=fake, now_fn=lambda: dt)
        >>> s.start()            # 启动后台线程（开关关闭时返回 False）
        True
        >>> s.run_once()         # 手动触发一次（测试/运维用）
        {'status': 'ok', ...}
    """

    def __init__(self, engine: Any = None,
                 now_fn: Callable[[], datetime] | None = None,
                 check_interval: float | None = None,
                 output_dir: str | None = None,
                 project_root: str | None = None) -> None:
        self._engine_obj = engine
        self._now_fn = now_fn or datetime.now
        self._check_interval_override = check_interval
        self._output_dir_override = output_dir
        self._project_root = project_root or _project_root()
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._runs = 0
        self._skipped = 0
        self._errors = 0
        self._last_result: dict[str, Any] | None = None
        # ★第200批 刀3：每日钩子扩展点（如离线对照拍件挂载）
        self._daily_hooks: list = []
        # ★493.473补正 P2-2：模块级锁一次性赋值 + 待执行钩子计数（单一 worker 消费）
        self._m49387_lock = _M49387_STATE_LOCK
        self._m49387_pending = 0

    # ------------------------------------------------------------------ 配置
    def enabled(self) -> bool:
        """调度总开关是否开启。"""
        return schedule_enabled()

    def check_interval(self) -> float:
        """轮询间隔（秒）。"""
        if self._check_interval_override is not None:
            return float(self._check_interval_override)
        try:
            _v = float(_cfg("SELF_AWARENESS_SCHEDULE_CHECK_INTERVAL_SEC",
                            DEFAULT_CHECK_INTERVAL_SEC))
        except Exception as _e174:
            silent_exc(_e174, where="nucleus/self_awareness/DailyScheduler.py::check_interval.228", level="debug")
            _v = DEFAULT_CHECK_INTERVAL_SEC
        return _v if _v > 0 else DEFAULT_CHECK_INTERVAL_SEC

    def output_dir(self) -> str:
        """落盘目录（绝对路径）。"""
        _p = self._output_dir_override or default_output_dir()
        if os.path.isabs(_p):
            return _p
        return os.path.join(self._project_root, _p.replace("/", os.sep))

    @staticmethod
    def _is_test_env() -> bool:
        """当前进程是否处于 pytest 环境（★用于**防止测试污染生产目录**）。

        ★主线第37批（交付期间实测）：验证过程中曾观测到 `data/self_awareness/`
        出现一组疑似**测试产出**的 `profile_/report_<ts>` 文件。根因是"某测试
        隐式使用了默认 output_dir（= 生产路径）"。本方法 + `_is_production_output_dir`
        构成防御：测试环境**拒绝写生产目录**。

        ★398 刀2：委托 `nucleus._env.is_test_env`。原先本处是 7 份实现里**唯一
        没有 try/except** 的一份，收口后与其他处一致。
        """
        return is_test_env()

    def _is_production_output_dir(self, path: str) -> bool:
        """给定目录是否等于**生产**输出目录（`SELF_AWARENESS_OUTPUT_DIR`，相对项目根）。"""
        try:
            _prod = os.path.join(self._project_root,
                                 default_output_dir().replace("/", os.sep))
            return (os.path.normcase(os.path.abspath(path))
                    == os.path.normcase(os.path.abspath(_prod)))
        except Exception as _e:
            _module_logger.debug("[自我认知调度] 生产目录比对失败: %s: %s",
                                 type(_e).__name__, _e)
            return False

    def _engine(self) -> Any:
        """惰性获取引擎实例（注入优先）。"""
        if self._engine_obj is not None:
            return self._engine_obj
        from nucleus.self_awareness import get_self_awareness_engine
        self._engine_obj = get_self_awareness_engine()
        return self._engine_obj

    # -------------------------------------------------------------- 生命周期
    def start(self) -> bool:
        """启动后台调度线程。

        返回:
            True  = 已启动；False = 开关关闭或线程已在运行（不会重复启动）。

        示例:
            >>> SelfAwarenessDailyScheduler().start()   # doctest: +SKIP
            True
        """
        if not self.enabled():
            _module_logger.info(
                "[自我认知调度] 开关关闭（ENABLE_SELF_AWARENESS_DAILY_SCHEDULE=False），不启动")
            return False
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._stop.clear()
            try:
                self._thread = threading.Thread(
                    target=self._loop, name="SelfAwarenessDaily", daemon=True)
                self._thread.start()
            except Exception as _e:
                _module_logger.warning(
                    "[自我认知调度] 线程启动失败: %s: %s", type(_e).__name__, _e)
                self._thread = None
                return False
        return True

    def stop(self, timeout: float = 5.0) -> bool:
        """发出停止信号并等待线程退出（幂等）。

        参数:
            timeout: 等待秒数。

        返回:
            True 表示线程已不在运行（含从未启动的情况）。
        """
        self._stop.set()
        _t = self._thread
        if _t is not None and _t.is_alive():
            _t.join(timeout=timeout)
            return not _t.is_alive()
        return True

    def is_running(self) -> bool:
        """后台线程是否存活。"""
        _t = self._thread
        return bool(_t is not None and _t.is_alive())

    # ------------------------------------------------------------------ 核心
    def _due(self, now: datetime) -> bool:
        """当前时刻是否已过「今日调度点」（时:分 比较）。"""
        return (now.hour, now.minute) >= (schedule_hour(), schedule_minute())

    def _today_done(self, now: datetime | None = None) -> bool:
        """当天是否已生成过报告（★防重复调度的依据）。

        判据：输出目录内存在 `report_<YYYYMMDD>_*.txt`。
        找不到目录 / 读取失败 → 视为"未执行"（宁可多跑一次，不可漏跑）。
        """
        _now = now or self._now_fn()
        _day = _now.strftime("%Y%m%d")
        _d = self.output_dir()
        try:
            if not os.path.isdir(_d):
                return False
            _prefix = f"report_{_day}_"
            for _fn in os.listdir(_d):
                if _fn.startswith(_prefix) and _fn.endswith(".txt"):
                    return True
        except Exception as _e:
            _module_logger.debug("[自我认知调度] 检查当日报告失败（按未执行处理）: %s: %s",
                                 type(_e).__name__, _e)
        return False

    def run_once(self) -> dict[str, Any]:
        """执行一次「全量分析 + 画像落盘 + 报告落盘」。

        返回:
            dict，字段：`status`（"ok"/"error"/"empty"）、`elapsed_ms`、
            `profile_path`、`report_path`、`dimensions`、`error`。

        示例:
            >>> s = SelfAwarenessDailyScheduler(engine=fake, output_dir="/tmp/x")
            >>> s.run_once()["status"] in ("ok", "empty")
            True
        """
        _t0 = time.perf_counter()
        # ★165批A3：采样「每日分析」开始前 RSS + 线程数（完成后比对释放量）
        _a3_rss_start, _a3_threads_start = _a3_sample_rss_threads()
        _now = self._now_fn()
        _ts = _now.strftime("%Y%m%d_%H%M%S")
        _out = self.output_dir()
        # ★防御（第37批）：pytest 环境**不得写生产目录**。对生产零影响
        #   （生产进程不在 pytest 环境），只拦截测试污染。
        # _m37_guard
        if self._is_test_env() and self._is_production_output_dir(_out):
            _module_logger.warning(
                "[自我认知调度] pytest 环境下检测到生产输出目录，已跳过落盘"
                "（防止测试污染）: %s", _out)
            self._skipped += 1
            self._last_result = {
                "status": "skipped_test_env", "elapsed_ms": 0.0,
                "profile_path": None, "report_path": None,
                "dimensions": 0, "error": None,
            }
            return self._last_result
        _res: dict[str, Any] = {
            "status": "ok", "elapsed_ms": 0.0, "profile_path": None,
            "report_path": None, "dimensions": 0, "error": None,
        }
        try:
            _eng = self._engine()
            _profile = _eng.run_all_analyses()
            _res["dimensions"] = self._count_dimensions(_profile, _eng)
            os.makedirs(_out, exist_ok=True)
            _pp = os.path.join(_out, f"profile_{_ts}.json")
            if _eng.save_profile(_pp):
                _res["profile_path"] = _pp
            _rp = os.path.join(_out, f"report_{_ts}.txt")
            _eng.generate_report(_rp)
            _res["report_path"] = _rp
            # ★380刀2（T-380-CallGraph接线）：脉冲语义链 + 死信/孤儿两侧读数（379刀1/刀2 的能力接线）。
            #   放在报告生成之后：即便这段失败也不影响 profile/report 落盘。
            _res["pulse_snapshot"] = _m380_pulse_snapshot(write=True)
            # ★主线第50批 T1（P0-1）：自认知报告 → ReportBus
            #   （`generate_report` 内部已发；此处补一条带调度上下文的记录）
            try:
                from nucleus.reporting.publishers import publish_generic as _m50_pg
                _m50_pg("self_cognition", "DailyScheduler.run_once",
                        content={"report_path": _rp, "dimensions": _res["dimensions"]})
            except Exception as _m50_dse:
                _module_logger.debug("[M50-T1] 日报发布失败（已忽略）: %s",
                                     type(_m50_dse).__name__)
            if _res["dimensions"] == 0:
                _res["status"] = "empty"
            # ★主线第42批 T2（P0-250）：补丁质量评估（L1 仅观测，不改变进化决策）。
            #   挂在每日任务上 = 低频（1 次/天）→ IO 可忽略；测试环境跳过（防污染生产 data/）。
            if not self._is_test_env():
                try:
                    # 函数内导入：规避巨型文件的存量 E402（第17批约定）
                    from nucleus.evolution.patch_quality_evaluator import evaluate_and_report
                    _pq = evaluate_and_report(logger=_module_logger)
                    if _pq:
                        _res["patch_quality"] = _pq["summary"]
                        # ★主线第50批 T1（P0-1）：补丁质量 → ReportBus
                        try:
                            from nucleus.reporting.publishers import publish_patch_quality as _m50_ppq
                            _m50_ppq(_pq, generator="DailyScheduler.run_once")
                        except Exception as _m50_pqe:
                            _module_logger.debug(
                                "[M50-T1] 补丁质量发布失败（已忽略）: %s",
                                type(_m50_pqe).__name__)
                except Exception as _pqe:               # 评估失败不得影响调度
                    _module_logger.warning(
                        "[自我认知调度] 补丁质量评估失败（忽略）: %s: %s",
                        type(_pqe).__name__, _pqe)

            # ★第158批 上-A O-A2（P0）：分面成熟度台账登记（机读）。
            #   「每批自动登记」的落点：低频（1 次/天）→ IO 可忽略；
            #   台账件内部自带 test-env 保护，此处再套一层调度侧保护双保险。
            #   修复率/不可验证率由台账件按 N-9 口径自行采集，本处不另立判据。
            if not self._is_test_env():
                try:
                    # 函数内导入：规避巨型文件的存量 E402（第17批约定）
                    from nucleus.self_awareness.maturity_ledger import register_daily
                    _led = register_daily()
                    if isinstance(_led, dict) and not _led.get("error"):
                        _res["maturity_ledger"] = {
                            "score": _led.get("score"),
                            "level": _led.get("level"),
                            "rates": _led.get("rates"),
                            "probe_count": _led.get("probe_count"),
                        }
                except Exception as _mle:               # 登记失败不得影响调度
                    _module_logger.warning(
                        "[自我认知调度] 成熟度台账登记失败（忽略）: %s: %s",
                        type(_mle).__name__, _mle)

            # ★第158批 上-A T-自我审计-2（P1）：能力四态账本随批自动更新。
            #   与 O-A2 **共基建**——落盘复用 maturity_ledger，本处只登记。
            #   空转读数走 **v2 四归位**（存档/观测/事件/真空转）；71.1% 口径已证伪，
            #   不再作为基线。登记失败只 warning，不得影响调度。
            if not self._is_test_env():
                try:
                    from nucleus.self_awareness.capability_ledger import register_capability_ledger as _t2_reg
                    _t2 = _t2_reg(batch="daily")
                    if isinstance(_t2, dict) and not _t2.get("error"):
                        _iv = _t2.get("idle_v2") or {}
                        _res["capability_ledger"] = {
                            "states": (_t2.get("capability") or {}).get("states"),
                            "by_destination": _iv.get("by_destination"),
                            "true_idle_rate": _iv.get("true_idle_rate"),
                        }
                except Exception as _t2e:               # 登记失败不得影响调度
                    _module_logger.warning(
                        "[自我认知调度] 能力四态账本登记失败（忽略）: %s: %s",
                        type(_t2e).__name__, _t2e)

            # ★第158批 上-A T-自我审计-1（P1）：运行时规则引擎（**增量档**）。
            #   与 pre-commit 门禁**互补不重叠**：门禁是提交前红绿阻断，本件是
            #   定时自我审计（只报告、不阻断、不改代码）。变更集为空时如实标记
            #   skipped，不假装"扫了 0 个文件 = 全部通过"。
            if not self._is_test_env():
                try:
                    from nucleus.self_awareness.rule_engine import run_rules as _t1_run
                    _t1 = _t1_run()          # 默认增量档
                    if _t1.get("scanned"):
                        _res["rule_engine"] = {
                            "mode": _t1.get("mode"),
                            "scanned": _t1.get("scanned"),
                            "by_severity": _t1.get("by_severity"),
                        }
                        if _t1["by_severity"].get("error"):
                            _module_logger.warning(
                                "[自我认知调度] 运行时规则引擎：%d 个 error 级发现"
                                "（增量档 %d 文件）",
                                _t1["by_severity"]["error"], _t1["scanned"])
                except Exception as _t1e:               # 引擎失败不得影响调度
                    _module_logger.warning(
                        "[自我认知调度] 运行时规则引擎失败（忽略）: %s: %s",
                        type(_t1e).__name__, _t1e)

            # ★主线第42批 T3（P1-265）：经验语义检索观测（L1 仅观测，不替换现有检索器）。
            #   仅在编码器**已就绪**时执行（observe_daily 内部自检）→ 首次加载不阻塞调度。
            if not self._is_test_env():
                try:
                    from nucleus.mnemosyne.experience_retriever import (
                        ExperienceRetriever,
                        analyze_pollution,
                        save_pollution_report,
                    )
                    _repo = analyze_pollution()
                    save_pollution_report(_repo)
                    # ★主线第50批 T1（P0-1）：污染报告 → ReportBus
                    #   消费者端：污染率 > 50% → 写入清洗建议待办（不自动清洗）
                    try:
                        from nucleus.reporting.publishers import publish_pollution as _m50_pp
                        if isinstance(_repo, dict):
                            _m50_pp(_repo, generator="DailyScheduler.run_once")
                    except Exception as _m50_pe:
                        _module_logger.debug(
                            "[M50-T1] 污染报告发布失败（已忽略）: %s",
                            type(_m50_pe).__name__)
                    _er = ExperienceRetriever()
                    if _er.available():
                        _res["experience_retrieval"] = _er.observe_daily(
                            sample=3, logger=_module_logger)
                except Exception as _ere:               # 观测失败不得影响调度
                    _module_logger.warning(
                        "[自我认知调度] 经验检索观测失败（忽略）: %s: %s",
                        type(_ere).__name__, _ere)
            # ★主线第43批 T1（P1-255）：LLM 留存数据质量评估（L1 仅观测，每日 1 次）。
            #   测试环境跳过（防污染生产 data/llm_traces）。
            if not self._is_test_env():
                try:
                    from nucleus.llm.data_quality_evaluator import evaluate_and_report
                    _dq = evaluate_and_report(logger=_module_logger)
                    if _dq:
                        # ★主线第50批 T1（P0-1）：LLM 留存数据质量 → ReportBus
                        try:
                            from nucleus.reporting.publishers import publish_data_quality as _m50_pdq
                            _m50_pdq(_dq, generator="DailyScheduler.run_once")
                        except Exception as _m50_dqe:
                            _module_logger.debug(
                                "[M50-T1] 数据质量发布失败（已忽略）: %s",
                                type(_m50_dqe).__name__)
                        _res["data_quality"] = {
                            "score": _dq.get("score"),
                            "records": _dq.get("scored_records"),
                            "purity": (_dq.get("purity") or {}).get("purity"),
                        }
                except Exception as _dqe:                   # 评估失败不得影响调度
                    _module_logger.warning(
                        "[自我认知调度] 数据质量评估失败（忽略）: %s: %s",
                        type(_dqe).__name__, _dqe)

            # ★主线第43批 T3（P1-256）：模型自更新器框架（每日检查增量；仅登记版本，不训练）。
            if not self._is_test_env():
                try:
                    from nucleus.llm.model_self_updater import ModelSelfUpdater
                    _mu = ModelSelfUpdater()
                    _chk = _mu.check_for_updates()
                    _res["model_update_check"] = {
                        "current": _chk.get("current_version"),
                        "incremental_due": _chk.get("incremental_due"),
                        "full_retrain_due": _chk.get("full_retrain_due"),
                    }
                    if _chk.get("incremental_due"):
                        _up = _mu.incremental_update()
                        _module_logger.info(
                            "[模型自更新] 状态=%s 版本=%s",
                            _up.get("status"), _up.get("version"))
                    if _chk.get("full_retrain_due"):
                        # ★356刀6：改名避让——原先复用 `_rp` 承接重训计划，
                        #   一旦今日恰好 full_retrain_due，`_rp` 就从"日报路径 str"
                        #   变成 dict，后面 4 个 append_*_section(_rp) 全部
                        #   TypeError（expected str, bytes or os.PathLike object, not dict）。
                        #   实拍：2026-10-24 10:17:27-37 连续 4 次，当日日报未写。
                        _m356_retrain = _mu.full_retrain()
                        _module_logger.info(
                            "[模型自更新] 全量重训计划已产出（不执行训练）: 版本=%s",
                            _m356_retrain.get("version"))
                except Exception as _mue:                   # 自更新失败不得影响调度
                    _module_logger.warning(
                        "[自我认知调度] 模型自更新检查失败（忽略）: %s: %s",
                        type(_mue).__name__, _mue)
            _res["elapsed_ms"] = round((time.perf_counter() - _t0) * 1000.0, 2)
            # ★第158批 77.9s 退化专项：耗时**阈值观测**（先立阈值，再按实测校准）。
            #   参照系：P2-235 基线 5.4s / 微光观测 77.9s（≈14 倍）。
            #   超阈值只**告警不阻断**（L1 观测），阈值可用 config 覆盖。
            try:
                _budget = float(_cfg("RUN_ONCE_BUDGET_SECONDS", 20.0))
            except (TypeError, ValueError) as _be:
                _module_logger.debug(
                    "[自我认知调度] 预算阈值取值异常（回退 20s）: %s: %s",
                    type(_be).__name__, _be)
                _budget = 20.0
            _res["budget_seconds"] = _budget
            _res["over_budget"] = (_res["elapsed_ms"] / 1000.0) > _budget
            if _res["over_budget"]:
                _a3_rss_now, _a3_threads_now = _a3_sample_rss_threads()
                _module_logger.warning(
                    "[自我认知调度] 耗时超阈值: %.1fs > %.1fs"
                    "（P2-235 基线 5.4s / 微光观测 77.9s）"
                    " | RSS=%s 线程=%d",
                    _res["elapsed_ms"] / 1000.0, _budget,
                    f"{_a3_rss_now/1024**3:.2f}GB" if _a3_rss_now is not None else "N/A",
                    _a3_threads_now if _a3_threads_now is not None else -1)
            _a3_rss_end, _a3_threads_end = _a3_sample_rss_threads()
            _a3_rel = (_a3_rss_start - _a3_rss_end) if (_a3_rss_start is not None and _a3_rss_end is not None) else None
            _a3_rel_s = f"释放={_a3_rel/1024**3:.2f}GB" if _a3_rel is not None else "释放=N/A"
            _module_logger.info(
                "[自我认知调度] 每日分析完成: %d 维度 / %.1fms → %s | "
                "RSS起=%s 线程起=%d 线程末=%d %s（原因=每日分析结束 触发值=58.4s）",
                _res["dimensions"], _res["elapsed_ms"], _rp,
                f"{_a3_rss_start/1024**3:.2f}GB" if _a3_rss_start is not None else "N/A",
                _a3_threads_start if _a3_threads_start is not None else -1,
                _a3_threads_end if _a3_threads_end is not None else -1,
                _a3_rel_s)
            # ★第200批 刀3：每日钩子（扩展点）—— 如离线对照拍件 lfi_self_awareness_compare。
            #   测试环境不跑（防污染生产 data/）；单个钩子失败只 warning，不影响调度主流程。
            if not self._is_test_env():
                self._run_daily_hooks(_res)
            # ★第277批 刀3/刀4/刀5：晨读 reader（读最新日报 + dead_events 注入当日上下文） + 每周一清理 .tmp。
            #   零新依赖、零语义变更：纯只读观测 + 打日志 + 结果入 _res，不改任何现有分析/发布行为。
            if not self._is_test_env():
                try:
                    from nucleus.self_awareness import daily_reader as _277_dr
                    _res["daily_context"] = _277_dr.read_daily_context(
                        output_dir=_out, project_root=self._project_root,
                        now_fn=self._now_fn, logger=_module_logger)
                    _res["tmp_cleanup"] = _277_dr.cleanup_stale_tmp(
                        project_root=self._project_root, now_fn=self._now_fn,
                        logger=_module_logger)
                except Exception as _277r_e:
                    silent_exc(_277r_e, "DailyScheduler.run_once:晨读", level="debug")

            # ★第282批 刀1：每日03:00 拍一次事件图谱，落盘 data/graphs/event_graph.json（滚动保留7份）。
            #   运行时消费者（self_inspector 的 blast_radius / retrieve 邻接扩展）只读缓存，绝不现扫。
            if not self._is_test_env():
                try:
                    from tools.export_event_graph import export_event_graph, save_event_graph_cache
                    _g282 = export_event_graph()
                    _gp282 = save_event_graph_cache(_g282)
                    _res["event_graph_cache"] = {
                        "edge_count": _g282.get("edge_count"),
                        "path": _gp282,
                    }
                    _module_logger.info(
                        "[图谱缓存] 每日拍图落盘 edge_count=%d path=%s",
                        _g282.get("edge_count"), _gp282)
                except Exception as _ge282:
                    silent_exc(_ge282, "DailyScheduler.run_once:图谱缓存", level="debug")

            # ★第282批 刀3：PHASE18 先注册消费方——读 snapshot() 四类结果并入日报【PHASE18信号】节。
            #   不翻 ENABLE_PHASE18_SIGNALS（采集闸留待后续批次），此处只接消费方，零行为变更。
            if not self._is_test_env():
                try:
                    from nucleus.self_awareness import daily_reader as _282_dr
                    _res["phase18_signals"] = _282_dr.read_phase18_signals(
                        logger=_module_logger)
                    if _rp:
                        _282_dr.append_phase18_section(_rp, logger=_module_logger)
                except Exception as _p18e282:
                    silent_exc(_p18e282, "DailyScheduler.run_once:PHASE18信号", level="debug")

            # ★第294批 刀1：装掌握率分母——日报出「掌握率=understood/total」。
            #   纯只读观测 + 追加日报一行，失败只 warning 不影响调度主流程。
            if not self._is_test_env() and _rp:
                try:
                    from nucleus.self_awareness import daily_reader as _294_dr
                    _res["mastery"] = _294_dr.append_mastery_section(
                        _rp, logger=_module_logger)
                except Exception as _m294e:
                    silent_exc(_m294e, "DailyScheduler.run_once:掌握率", level="debug")

            # ★第298批 刀2：日报固定输出入队哨兵四数（新补丁/入队被拦/M92拒绝/pending）。
            if not self._is_test_env() and _rp:
                try:
                    from nucleus.self_awareness import daily_reader as _298_dr
                    _res["queue_stats"] = _298_dr.append_queue_stats_section(
                        _rp, logger=_module_logger)
                except Exception as _m298e:
                    silent_exc(_m298e, "DailyScheduler.run_once:入队哨兵", level="debug")

            # ★第300批 刀3：日报输出补救链上游三数（进入校验/判定阻断/attempt）。
            if not self._is_test_env() and _rp:
                try:
                    from nucleus.self_awareness import daily_reader as _300_dr
                    _res["remediation_stats"] = _300_dr.append_remediation_stats_section(
                        _rp, logger=_module_logger)
                except Exception as _m300e:
                    silent_exc(_m300e, "DailyScheduler.run_once:补救链三数", level="debug")

            # ★第313批 刀1（P0）：日报输出全局认知**实际值**（status/gaps/三源计数）。
            #   308 批只让分析器在活体跑了；报告侧此前只有一行键名摘要
            #   `global_awareness: {as_of, source, ...}` ⇒「status=fresh 且 gaps=[]」
            #   这条验收在产物层面永远判不了（不是没跑，是没打印）。纯只读，零语义变更。
            if not self._is_test_env() and _rp:
                try:
                    from nucleus.self_awareness import daily_reader as _313_dr
                    _res["global_awareness"] = _313_dr.append_global_awareness_section(
                        _rp, logger=_module_logger)
                except Exception as _m313e:
                    silent_exc(_m313e, "DailyScheduler.run_once:全局认知", level="debug")

            # ★第360批 刀0-3（小林 DeepSeek 付费止血）：日报固定输出
            #   「付费 tokens / 免费 tokens / 付费占比」一节。纯只读，零语义变更。
            if not self._is_test_env() and _rp:
                try:
                    from nucleus.self_awareness import daily_reader as _360_dr
                    _res["paid_usage"] = _360_dr.append_paid_usage_section(
                        _rp, logger=_module_logger)
                except Exception as _m360e:
                    silent_exc(_m360e, "DailyScheduler.run_once:付费占比", level="debug")

            # ★第375批 刀11：日报输出**四维渠道判读**（paid/HHI/燃烧率/429 健康度）。
            #   354 把判读函数写好了但零调用点 —— 口径对的没跑、口径错的（全局
            #   DAILY_PAID_TOKEN_ALERT）每天在跑。这里把它挂上，纯只读、零语义变更。
            if not self._is_test_env() and _rp:
                try:
                    from nucleus.self_awareness import daily_reader as _375_dr
                    _res["channel_reading"] = _375_dr.append_channel_reading_section(
                        _rp, logger=_module_logger)
                except Exception as _m375e:
                    silent_exc(_m375e, "DailyScheduler.run_once:四维渠道判读", level="debug")

            # ★第312批 刀3：留痕行读上游结果前先兑 dict（上游异常路径可能返回 None，
            #   直接 `.get()` 会在留痕行自抛 AttributeError，把「回扫失败」升级成「每日拍失败」）。
            #   守卫见模块级 `_m312_as_dict`。

            # ★第300批 刀7：存量高危 issue_type 回扫定级（只升不降、幂等）。
            if not self._is_test_env():
                try:
                    from nucleus.reasoning.PatchManager import PatchManager as _300_pm
                    _300_pmgr = _300_pm(self._project_root)
                    _res["risk_rescan"] = _300_pmgr.rescan_high_risk_levels()
                    # ★第309批 刀1：调用点补一行**成功留痕** —— 方法内部只在 changed>0
                    #   时打 WARNING，0 变更时静默，光看日志分不清「修好了没跑」与
                    #   「跑了但无变更」（正是本 bug 藏了 9 个批次的观察盲区）。
                    # ★第312批 刀3：**留痕行不得比被观测的代码更脆** —— 上游异常路径可能
                    #   返回 None（或任何非 dict），原来直接 `.get()` 会在这里自抛
                    #   AttributeError，把「回扫失败」升级成「每日拍失败」。先兑空 dict。
                    _rr = _m312_as_dict(_res["risk_rescan"], "存量高危回扫")
                    _res["risk_rescan"] = _rr
                    _module_logger.info(
                        "[309刀1] 存量高危回扫完成: changed=%s total=%s",
                        _rr.get("changed"), _rr.get("total"))
                except Exception as _m300r:
                    silent_exc(_m300r, "DailyScheduler.run_once:存量高危回扫", level="debug")

            # ★第286批 刀2：每日03:00 落盘 InsightBoard + PHASE18 snapshot（滚动保留7份）。
            if not self._is_test_env():
                try:
                    _m286_ts = _now.strftime("%Y%m%d")
                    _m286_proj = self._project_root
                    # ① InsightBoard 落盘（data/insights/）
                    from nucleus.InsightBoard import get_insight_board as _m286_gib
                    _m286_ins_dir = os.path.join(_m286_proj, "data", "insights")
                    os.makedirs(_m286_ins_dir, exist_ok=True)
                    _m286_ins_path = os.path.join(_m286_ins_dir, f"insight_board_{_m286_ts}.json")
                    _m286_n = _m286_gib().dump_to_disk(_m286_ins_path)
                    _m286_retain_dated(_m286_ins_dir, "insight_board_", keep=7)
                    # ② PHASE18 snapshot 落盘（data/phase18/）
                    import json as _m286_json
                    from nucleus.telemetry.phase18_signals import get_phase18_signals as _m286_gps
                    _m286_snap = _m286_gps().snapshot()
                    _m286_p18_dir = os.path.join(_m286_proj, "data", "phase18")
                    os.makedirs(_m286_p18_dir, exist_ok=True)
                    _m286_p18_path = os.path.join(_m286_p18_dir, f"phase18_snapshot_{_m286_ts}.json")
                    _m286_tmp = _m286_p18_path + ".tmp"
                    with open(_m286_tmp, "w", encoding="utf-8") as _m286_f:
                        _m286_json.dump(_m286_snap, _m286_f, ensure_ascii=False, indent=2)
                    os.replace(_m286_tmp, _m286_p18_path)
                    _m286_retain_dated(_m286_p18_dir, "phase18_snapshot_", keep=7)
                    _res["insight_board_dump"] = {"entries": _m286_n, "path": _m286_ins_path}
                    _res["phase18_snapshot_dump"] = {"path": _m286_p18_path}
                    _module_logger.info("[思维洞察落盘] insights=%d", _m286_n)
                except Exception as _m286_e:
                    silent_exc(_m286_e, "DailyScheduler.run_once:思维洞察落盘", level="debug")

            self._runs += 1
        except Exception as _e:
            _res["status"] = "error"
            _res["error"] = f"{type(_e).__name__}: {_e}"
            _res["elapsed_ms"] = round((time.perf_counter() - _t0) * 1000.0, 2)
            self._errors += 1
            _module_logger.warning("[自我认知调度] 每日分析失败: %s", _res["error"])
        self._last_result = _res
        return _res

    # ---------------------------------------------------------- 每日钩子扩展点
    def add_daily_hook(self, name: str, fn: Callable[[], Any]) -> str:
        """注册一个每日钩子（如离线对照拍件），run_once 在每日分析后按序调用。

        同名重复注册会覆盖旧钩子。永不抛异常（调度侧扩展点，失败不影响主流程）。

        Args:
            name: 钩子唯一名（如 "lfi_self_awareness_compare"）。
            fn: 无参可调用，返回任意（结果记入 _res["hooks"][name]）。

        Returns:
            钩子名（便于调用方断言已挂载）。
        """
        with self._lock:
            self._daily_hooks = [h for h in self._daily_hooks if h[0] != name]
            self._daily_hooks.append((name, fn))
        return name

    def has_daily_hook(self, name: str) -> bool:
        """查询某名钩子是否已挂载。"""
        return any(h[0] == name for h in self._daily_hooks)

    # ---------------------------------------------------- ★317批刀0 节拍钩子
    def add_tick_hook(self, name: str, fn: Callable[[], Any]) -> str:
        """★317批刀0：注册一个「每轮询（默认 60s）」调用的节拍钩子。

        与 `add_daily_hook`（每日 03:00 一次）的区别：tick 钩子跑在既有 60s 轮询上，
        **由钩子自身按配置间隔自节流**（如派单的 `PATCH_DISPATCH_INTERVAL_SEC`），
        因此默认日频行为不变，调小间隔即可获得更密档位供压测调用。
        同名重复注册覆盖旧钩子；永不抛异常（单个钩子失败不影响其余钩子与主循环）。
        """
        with self._lock:
            _hooks = list(getattr(self, "_tick_hooks", None) or [])
            _hooks = [h for h in _hooks if h[0] != name]
            _hooks.append((name, fn))
            self._tick_hooks = _hooks
        return name

    def has_tick_hook(self, name: str) -> bool:
        """查询某名节拍钩子是否已挂载。"""
        return any(h[0] == name for h in (getattr(self, "_tick_hooks", None) or []))

    def _run_tick_hooks(self) -> None:
        """依次调用节拍钩子（每轮询一次）；单个失败仅记 warning，不中断循环。

        ★493.87 刀2（活账 #8.4）：加 `trigger` 参数区分驱动源——
        `"fallback_poll"`（60s 轮询兜底）/ `"event"`（事件快速路径）。
        **不改既有轮询节奏**（`DEFAULT_CHECK_INTERVAL_SEC=60` 仍在），
        只是让日志/统计能回答「这次到底是事件驱动还是轮询兜底」。
        ★493.473补正 P2-2：钩子执行串行（模块级执行锁，事件 worker 与轮询兜底不重叠）。
        """
        with _M49387_HOOK_EXEC_LOCK:
            for _name, _fn in list(getattr(self, "_tick_hooks", None) or []):
                try:
                    _fn()
                except Exception as _te:
                    silent_exc(_te, f"SelfAwarenessDailyScheduler._run_tick_hooks:{_name}",
                               level="debug")

    def trigger_tick_hooks(self, reason: str = "event") -> int:
        """★493.87 刀2：**事件驱动快速路径**——外部事件（如 `heart.beat`）可主动触发一次。

        设计要点：
          * **不删调度器、不改 60s 轮询**（它仍是兜底 `fallback_poll`）；
          * 本方法只提供「额外一次机会」，与轮询并存 ⇒ 即使事件源失效，
            兜底仍在（任务书「停 tick 时兜底仍能触发」）；
          * **节流**：默认最小间隔 `M49387_EVENT_MIN_INTERVAL_SEC`（5s），
            防止高频事件把钩子刷爆。

        ★493.473补正 P2-2：模块级状态锁一次性建立（无懒初始化竞态）；事件调用方只登记
        待执行并由单一后台 worker 串行消费（不阻塞事件链，不在调用线程并发跑钩子）。

        返回本次实际登记触发的钩子数（0 = 被节流/无钩子）。
        """
        import time as _t
        _min = 5.0
        try:
            import config as _c
            _min = float(getattr(_c, "M49387_EVENT_MIN_INTERVAL_SEC", 5.0))
        except Exception as _e_cfg:  # noqa: BLE001
            silent_exc(_e_cfg, where="DailyScheduler::trigger_tick_hooks.cfg",
                       level="debug")
        _lock = getattr(self, "_m49387_lock", None)
        if _lock is None:
            _lock = _M49387_STATE_LOCK
            self._m49387_lock = _lock
        with _lock:
            _now = _t.time()
            _last = float(getattr(self, "_m49387_last_event_ts", 0.0) or 0.0)
            if _now - _last < _min:
                return 0
            self._m49387_last_event_ts = _now
            _hooks = list(getattr(self, "_tick_hooks", None) or [])
            if not _hooks:
                return 0
            _stats = getattr(self, "_m49387_trigger_stats", None)
            if _stats is None:
                _stats = {"event": 0, "fallback_poll": 0}
                self._m49387_trigger_stats = _stats
            _stats["event"] = int(_stats.get("event") or 0) + 1
            _stats["last_reason"] = str(reason or "")
            _bg = getattr(self, "_m49387_bg", None)
            if _bg is not None and not _bg.is_alive():
                _bg = None
                self._m49387_bg = None
            _pending = int(getattr(self, "_m49387_pending", 0) or 0) + 1
            self._m49387_pending = _pending
            if _bg is None:
                import threading as _th

                def _m49473_run_bg(_self=self, _worker_lock=_lock):
                    try:
                        while True:
                            with _worker_lock:
                                _pend = int(getattr(_self, "_m49387_pending", 0) or 0)
                                if _pend <= 0:
                                    if getattr(_self, "_m49387_bg", None) is _th.current_thread():
                                        _self._m49387_bg = None
                                    return
                                _self._m49387_pending = _pend - 1
                            _self._run_tick_hooks()
                    finally:
                        try:
                            with _worker_lock:
                                if getattr(_self, "_m49387_bg", None) is _th.current_thread():
                                    _self._m49387_bg = None
                        except Exception as _e_fin:
                            silent_exc(_e_fin, where="DailyScheduler._m49473_run_bg.finally",
                                       level="debug")

                _bg = _th.Thread(target=_m49473_run_bg, name="m49387-event-hooks", daemon=True)
                self._m49387_bg = _bg
                try:
                    _bg.start()
                except Exception as _e_start:
                    silent_exc(_e_start, where="DailyScheduler.trigger_tick_hooks.start",
                               level="warning")
                    self._m49387_bg = None
                    self._m49387_pending = max(0, _pending - 1)
                    return 0
        _module_logger.debug("[自我认知调度] 节拍钩子触发源=event（%s），钩子 %d 个",
                             reason, len(_hooks))
        return len(_hooks)

    def _run_daily_hooks(self, res: dict[str, Any]) -> None:
        """依次调用所有已注册每日钩子，结果/异常记入 res["hooks"]。

        每个钩子独立 try；失败仅记 error 并 warning，不中断其余钩子与调度主流程。
        """
        _hooks = list(self._daily_hooks)
        for _name, _fn in _hooks:
            try:
                _r = _fn()
                res.setdefault("hooks", {})[_name] = {"status": "ok", "result": _r}
            except Exception as _he:
                silent_exc(_he, f"SelfAwarenessDailyScheduler._run_daily_hooks:{_name}", level="debug")
                res.setdefault("hooks", {})[_name] = {
                    "status": "error", "error": type(_he).__name__}

    @staticmethod
    def _count_dimensions(profile: Any, engine: Any) -> int:
        """统计本次分析实际产出的维度数（用于日志与状态判定）。"""
        try:
            _stats = engine.get_stats().get("last_run", {}) or {}
            _ok = [k for k, v in _stats.items()
                   if isinstance(v, dict) and v.get("status") == "ok"]
            if _ok:
                return len(_ok)
        except Exception as _e:
            _module_logger.debug("[自我认知调度] 读取 stats 失败: %s: %s",
                                 type(_e).__name__, _e)
        try:
            _prof = profile if profile is not None else engine.get_profile()
            return len([1 for _f in ("code_health", "runtime_health", "knowledge_health",
                                     "evolution_health", "production_consumption",
                                     "fake_loops")
                        if getattr(_prof, _f, None)])
        except Exception as _e:
            _module_logger.debug("[自我认知调度] 统计维度失败: %s: %s",
                                 type(_e).__name__, _e)
            return 0

    def _loop(self) -> None:
        """后台循环：到期且当日未执行 → 跑一次；异常不退出线程。"""
        _h, _m = schedule_hour(), schedule_minute()
        _iv = self.check_interval()
        _module_logger.info(
            "[自我认知调度] 后台调度线程已启动（每日 %02d:%02d 触发，轮询 %.0fs，daemon）",
            _h, _m, _iv)
        while not self._stop.is_set():
            # ★319批刀6：None 守卫尾巴（310§7-⑥ / 313§7-⑨）——关键句柄为 None 时
            #   显式告警并跳过本轮，杜绝"静默 None 传播"。
            if self._stop is None or self._now_fn is None:
                _module_logger.warning(
                    "[319刀6] DailyScheduler 关键句柄为 None（stop=%s now_fn=%s）"
                    " ⇒ 本轮跳过（None 守卫，线程不退出）",
                    self._stop is None, self._now_fn is None)
                self._stop.wait(_iv) if self._stop is not None else time.sleep(_iv)
                continue
            try:
                _now = self._now_fn()
                if self._due(_now):
                    if self._today_done(_now):
                        self._skipped += 1
                        # ★369刀1（E9 F7 族）：跨日/首次进入跳过态才打，同日重复轮询只计数。
                        #   实证：60s 轮询 × 当日已生成 ⇒ 约 60 条/h 同文本重复；
                        #   跳过次数本身已由 self._skipped / get_stats() 承载，不靠刷屏重复。
                        from nucleus.log_state import changed as _m369_changed
                        if _m369_changed("self_awareness.daily_skip", _now.strftime("%Y-%m-%d")):
                            _module_logger.debug(
                                "[自我认知调度] 当日（%s）已生成报告，跳过本次",
                                _now.strftime("%Y-%m-%d"))
                    else:
                        self.run_once()
            except Exception as _e:
                # 调度层兜底：任何未预期异常都不得让线程退出
                _module_logger.warning(
                    "[自我认知调度] 调度循环异常（线程继续）: %s: %s",
                    type(_e).__name__, _e)
            # ★317批刀0：节拍钩子挂在既有轮询上（自身按配置间隔自节流）
            # ★493.87 刀2：这条是**兜底路径**（`fallback_poll`）；事件驱动走
            #   `trigger_tick_hooks()`。两者并存 ⇒ 事件源失效时心跳钩子仍能跑到。
            try:
                _st87 = getattr(self, "_m49387_trigger_stats", None)
                if _st87 is None:
                    _st87 = {"event": 0, "fallback_poll": 0}
                    self._m49387_trigger_stats = _st87
                _st87["fallback_poll"] = int(_st87.get("fallback_poll") or 0) + 1
            except Exception as _e_st87:  # noqa: BLE001
                silent_exc(_e_st87, where="DailyScheduler::loop.trigger_stat",
                           level="debug")
            self._run_tick_hooks()
            self._stop.wait(_iv)
        _module_logger.info("[自我认知调度] 后台调度线程已退出")

    # ------------------------------------------------------------------ 统计
    def get_stats(self) -> dict[str, Any]:
        """调度统计（执行次数 / 跳过次数 / 失败次数 / 最近结果）。"""
        return {
            "enabled": self.enabled(),
            "running": self.is_running(),
            "runs": self._runs,
            "skipped": self._skipped,
            "errors": self._errors,
            "schedule": "%02d:%02d" % (schedule_hour(), schedule_minute()),
            "check_interval_sec": self.check_interval(),
            "output_dir": self.output_dir(),
            "last_result": dict(self._last_result) if self._last_result else None,
        }


# ---------------------------------------------------------------- 进程内单例
_scheduler: SelfAwarenessDailyScheduler | None = None
_scheduler_lock = threading.Lock()


def get_daily_scheduler() -> SelfAwarenessDailyScheduler:
    """取进程内调度器单例（惰性创建）。"""
    global _scheduler
    with _scheduler_lock:
        if _scheduler is None:
            _scheduler = SelfAwarenessDailyScheduler()
        return _scheduler


def start_daily_schedule() -> bool:
    """启动进程内每日调度（供 `main.py` 接线调用）。

    返回:
        True 表示线程已启动；False 表示开关关闭或已在运行。
        永不抛异常（接线点属启动路径，失败不得影响框架启动）。
    """
    try:
        return get_daily_scheduler().start()
    except Exception as _e:
        _module_logger.warning("[自我认知调度] 启动失败（不影响框架）: %s: %s",
                               type(_e).__name__, _e)
        return False


def stop_daily_schedule() -> None:
    """停止进程内每日调度（幂等，永不抛异常）。"""
    try:
        _s = _scheduler
        if _s is not None:
            _a3_rss_b, _a3_th_b = _a3_sample_rss_threads()
            _s.stop()
            _a3_rss_a, _a3_th_a = _a3_sample_rss_threads()
            _a3_rel = (_a3_rss_b - _a3_rss_a) if (_a3_rss_b is not None and _a3_rss_a is not None) else None
            _a3_rel_s = f"释放={_a3_rel/1024**3:.2f}GB" if _a3_rel is not None else "释放=N/A"
            _module_logger.info(
                "[自我认知调度] 每日调度停止: RSS起=%s 线程起=%d 线程末=%d %s（原因=调度停止）",
                f"{_a3_rss_b/1024**3:.2f}GB" if _a3_rss_b is not None else "N/A",
                _a3_th_b if _a3_th_b is not None else -1,
                _a3_th_a if _a3_th_a is not None else -1,
                _a3_rel_s)
    except Exception as _e:
        _module_logger.debug("[自我认知调度] 停止失败: %s: %s", type(_e).__name__, _e)


def reset_daily_scheduler() -> None:
    """重置单例（测试用；先停线程再丢弃）。"""
    global _scheduler
    with _scheduler_lock:
        if _scheduler is not None:
            try:
                _a3_rss_b, _a3_th_b = _a3_sample_rss_threads()
                _scheduler.stop()
                _a3_rss_a, _a3_th_a = _a3_sample_rss_threads()
                _a3_rel = (_a3_rss_b - _a3_rss_a) if (_a3_rss_b is not None and _a3_rss_a is not None) else None
                _a3_rel_s = f"释放={_a3_rel/1024**3:.2f}GB" if _a3_rel is not None else "释放=N/A"
                _module_logger.info(
                    "[自我认知调度] 每日调度重置停止: RSS起=%s 线程起=%d 线程末=%d %s（原因=调度重置）",
                    f"{_a3_rss_b/1024**3:.2f}GB" if _a3_rss_b is not None else "N/A",
                    _a3_th_b if _a3_th_b is not None else -1,
                    _a3_th_a if _a3_th_a is not None else -1,
                    _a3_rel_s)
            except Exception as _e:
                _module_logger.debug("[自我认知调度] 重置时停止失败: %s: %s",
                                     type(_e).__name__, _e)
        _scheduler = None
# _m50_t1_ds1_done
# _m50_t1_ds2_done
# _m50_t1_ds3_done
# _m50_t1_ds4_done
