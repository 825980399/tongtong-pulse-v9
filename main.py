from config import EXTERNAL_CALL_TIMEOUTS  # noqa: F401
from nucleus._silent_except import silent_exc  # 主线第78批 T2：静默异常可见化
from nucleus._warn_throttle import should_warn

# ★437刀1：原生线程池上限必须在**任何 numpy 系库被 import 之前**写进环境变量。
#   OpenBLAS 在 `import numpy` 那一刻就按核数建池（16 核 = 15~16 条），
#   晚了这一步就只是改了变量、池早已建好。生产实测 95 条原生线程里
#   ORT 只占 ~2 条，大头是 OpenBLAS(16) + faiss(15) + sklearn(15) + rayon(16)。
from utils.native_thread_caps import apply_native_caps as _apply_native_caps

_NATIVE_CAP_RESULT = _apply_native_caps()

"""main —— v9.5 PulseNet 脉冲框架总入口（自进化基座版）

版本: v10 PulseNet
设计: 路灯、小林、星轨
日期: 2026年9月9日
"""

import json
import os
import sys
# ★493.350 刀2(A67)：重型 import 之前启用 faulthandler（独立句柄）
try:
    from nucleus.faulthandler_watch import enable as _fh350_enable, touch as _fh350_touch
    if __name__ != "__mp_main__" and "pytest" not in sys.modules:  # ★493.378刀4 spawn + ★493.386刀5 pytest早退
        _fh350_enable()
except Exception as _e_fh350:
    from nucleus._silent_except import silent_exc as _sx_fh350
    def _fh350_touch() -> None:  # ★493.370 刀1(A141)：导入失败兜底 no-op
        return None
    _sx_fh350(_e_fh350, "main.faulthandler_watch", level="warning")


# ★473刀22：自重启接班进程的 stdout 交接（闭环最后一环）。
#   现场（15:34:55 实测）：补丁落地成功、applied=True，但接班进程
#   framework.start() 第一行 print() 抛 OSError [WinError 233]
#   「管道的另一端上无任何进程」⇒ 启动期崩溃 ⇒ 系统还是死了。
#   根因：`_spawn_self_restart` 的 Popen 不给 stdin/stdout/stderr ⇒ 即使
#   CREATE_NEW_CONSOLE 新建了控制台，子进程仍**继承父进程的 stdout 管道**；
#   父进程一退出，管道另一端消失。
#   spawn 侧已改成显式文件句柄（不会抛 233）；这里再把接班进程的输出
#   重绑回它自己的新控制台，保证用户仍能在窗口里看到启动横幅。
#   重绑失败 ⇒ 继续用 spawn 给的文件句柄（绝不因为"打印"拖死框架）。
def _m49372_console_is_own() -> bool:
    """★493.72 刀1：判断当前进程的控制台是否**独立于父进程**（`CREATE_NEW_CONSOLE` 生效）。

    判据：`GetConsoleProcessList` 返回的进程里**不含父进程 pid**。
      * 独立新控制台 ⇒ 父进程不在其中 ⇒ 父进程退出不影响本控制台 ✅
      * 与父共享控制台 ⇒ 父 pid 在列表里 ⇒ 重绑 CONOUT$ 会重演 WinError 233 ❌

    这是 493.66 崩溃的**根因判据**：当时的「试写探测」只能证明当下写得进去，
    证不了「父进程退出后还活着」；本函数直接验归属。
    """
    try:
        import ctypes
        import os as _os
        _k = ctypes.windll.kernel32  # type: ignore[attr-defined]
        if not _k.GetConsoleWindow():
            return False          # 完全没有控制台（如 pythonw / 后台服务）
        _arr = (ctypes.c_uint * 256)()
        _n = int(_k.GetConsoleProcessList(_arr, 256))
        if _n <= 0:
            return False
        _pids = {int(_arr[i]) for i in range(min(_n, 256))}
        return int(_os.getppid()) not in _pids
    except (AttributeError, OSError, ValueError) as _e:  # noqa: BLE001
        silent_exc(_e, where="main.py::_m49372_console_is_own", level="debug")
        return False


# ★493.349B 刀2：仅真主进程设标记；spawn 子进程 import 时清掉继承值
if __name__ == "__main__":
    os.environ["PULSE_MAIN_PROCESS"] = "1"
else:
    os.environ.pop("PULSE_MAIN_PROCESS", None)


def _m49381_console_ready() -> tuple[bool, str]:
    """★493.81 追加刀A（星轨 14:51 现场）：硬验证「控制台**确实存在且可写**」。

    为什么不再用 `_m49372_console_is_own()` 做主判据：它靠
    `os.getppid() not in GetConsoleProcessList()` 判「独立控制台」，但**父进程已退出时**
    `getppid()` 返回的是已死的 pid（或 0/1），**恒不在列表 ⇒ 恒判 True**
    ⇒ 盲目重绑 `CONOUT$`，而新控制台窗口可能根本没显示/输出丢失
    ⇒ 既无可见窗口（横幅进不去）、stdin 又被 spawn 设成 DEVNULL ⇒ 用户无法 Ctrl+C。
    （14:51:27 pid42092→pid8108 复现，`logs/boot_crash.log` mtime 14:34 早于重启时刻，
    证明接班人 stdout 没进文件也没进窗口。）

    判据改为三条**可观测事实**，全过才算「控制台可用」：
      ① `GetConsoleWindow() != 0`（真的有窗口句柄）
      ② `CONOUT$` 能打开且能 flush（真的可写，不是坏句柄）
      ③ `SetConsoleTitleW` 成功（真的能操作该窗口）
    """
    try:
        import ctypes
        import config as _cfg381  # ★493.384 刀1：避免顶层 config 未导入时 NameError
        _k = ctypes.windll.kernel32  # type: ignore[attr-defined]
        if not _k.GetConsoleWindow():
            return False, "no_hwnd"
        try:
            with open("CONOUT$", "w", encoding="utf-8", buffering=1) as _f:
                _f.write("")
                _f.flush()
        except Exception as _e_w:  # noqa: BLE001
            silent_exc(_e_w, where="main.py::_m49381_console_ready.write",
                       level="debug")
            return False, "conout_write_fail"
        if not _k.SetConsoleTitleW(f"{_cfg381.SYSTEM_NAME} 接班人进程"):
            return False, "set_title_fail"
        return True, "ok"
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="main.py::_m49381_console_ready", level="debug")
        return False, f"error_{type(_e).__name__}"


_M473_RESTART_STDIN_FH = None
_M473_RESTART_STDIN_OK = None


def _m473_rebind_restart_stdin() -> None:
    """★493.357 刀3(A129) + ★493.384 刀1：接班进程把 stdin 重绑回自己的新控制台。

    不再用 io.TextIOWrapper(io.FileIO(0)) 包裹（Windows 控制台 input() 会抛
    OSError [Errno 22] Invalid argument）；直接把 CONIN$ 文本流赋给 sys.stdin。
    仅在 PULSE_SELF_RESTART_CHILD=1 时生效；失败只告警并降级（不阻断启动）。
    """
    global _M473_RESTART_STDIN_FH, _M473_RESTART_STDIN_OK
    try:
        import os as _os357
        import sys as _sys357
        if _os357.environ.get("PULSE_SELF_RESTART_CHILD") != "1":
            return
        if _sys357.platform != "win32":
            return
        _f = open("CONIN$", "r", encoding="utf-8", errors="replace", buffering=1)  # noqa: SIM115
        try:
            _os357.dup2(_f.fileno(), 0)
        except (OSError, ValueError) as _e_dup:
            silent_exc(_e_dup, "main.py::_m473_rebind_restart_stdin.dup2", level="debug")
        _M473_RESTART_STDIN_FH = _f
        _sys357.stdin = _f
        _M473_RESTART_STDIN_OK = True
        logging.getLogger("pulse").warning("[493.357][A129] 接班进程 stdin 已重绑 CONIN$")
    except Exception as _e357s:
        _M473_RESTART_STDIN_OK = False
        silent_exc(_e357s, "main.py::_m473_rebind_restart_stdin", level="warning")
        try:
            logging.getLogger("pulse").warning(
                "[493.357][A129] stdin 重绑失败（降级为无控制台退出）: %s: %s",
                type(_e357s).__name__, _e357s)
        except Exception as _e357l:
            silent_exc(_e357l, "main.py::rebind_stdin.warning", level="debug")


def _m473_rebind_restart_stdout() -> None:
    """仅在接班进程内生效；正常手动启动一字不改。

    ★493.72 刀1（#24 根治）：接班进程在**自己的新控制台**里恢复 stdio。
    历史三次踩雷（473 / 482 / 493.66）的教训依次是：
      1. 473：直接绑 `CONOUT$` —— 绑到的是**父进程**控制台，父退出后失效 → WinError 233；
      2. 482：加「试写探测」—— 只能证明**当下**写得进去，证不了父退出后还活着；
      3. 493.66：干脆不重绑 —— 换来「新控制台空白 + Ctrl+C 无效」（输出全进文件、stdin 丢弃）。
    正解：**先验控制台归属**（`_m49372_console_is_own`：父 pid 不在本控制台进程列表里），
    确认是 `CREATE_NEW_CONSOLE` 给的**自己的**新控制台，才重开 `CONOUT$`/`CONIN$`。
    共享父控制台 / 无控制台 ⇒ 保持 Popen 给的 `boot_crash.log` 文件句柄（安全回退）。
    """
    try:
        import os as _os473
        import sys as _sys473
        import config as _cfg473  # ★493.384 刀1：避免顶层 config 未导入时 NameError
        if _os473.environ.get("PULSE_SELF_RESTART_CHILD") != "1":
            return
        if _sys473.platform != "win32":
            return
        # ★493.81 追加刀A：改为**硬验证 + AllocConsole 兜底**（见 _m49381_console_ready 说明）。
        #   不再用 getppid 判归属（父进程已退出时恒判 True）。
        _ready, _why = _m49381_console_ready()
        if not _ready:
            # 兜底①：显式分配一个新控制台并前台化（CREATE_NEW_CONSOLE 的窗口可能没显示）
            try:
                import ctypes as _ct
                _k = _ct.windll.kernel32  # type: ignore[attr-defined]
                if _k.AllocConsole():
                    _k.SetConsoleTitleW(f"{_cfg473.SYSTEM_NAME} 接班人进程")
                    try:
                        _k.SetForegroundWindow(_k.GetConsoleWindow())
                    except Exception as _e_fg:  # noqa: BLE001
                        silent_exc(_e_fg, where="main.py::rebind.foreground",
                                   level="debug")
                    _ready, _why = _m49381_console_ready()
                    if _ready:
                        _why = "allocated"
            except Exception as _e_ac:  # noqa: BLE001
                silent_exc(_e_ac, where="main.py::rebind.AllocConsole", level="debug")
        if not _ready:
            # 兜底②：仍不可用 ⇒ 保持 Popen 的 boot_crash.log 文件句柄（绝不因打印崩）
            silent_exc(RuntimeError(f"493.81: 控制台不可用({_why})，保持文件句柄"),
                       where="main.py::_m473_rebind_restart_stdout:no_console",
                       level="warning")
            return
        # 有独立新控制台 ⇒ 重开自己的 CONOUT$/CONIN$（父进程退出不影响）
        _out = open("CONOUT$", "w", encoding="utf-8", buffering=1)  # noqa: SIM115
        _sys473.stdout = _out
        _sys473.stderr = _out
        try:
            _sys473.stdin = open("CONIN$", "r", encoding="utf-8")  # noqa: SIM115
        except Exception as _e_in:  # noqa: BLE001
            silent_exc(_e_in, where="main.py::_m473_rebind_restart_stdout:conin",
                       level="debug")
        silent_exc(RuntimeError("493.72: 接班进程已重绑到自己的新控制台"),
                   where="main.py::_m473_rebind_restart_stdout:own_console",
                   level="debug")
    except Exception as _e473:
        silent_exc(_e473, where="main.py::_m473_rebind_restart_stdout",
                   level="debug")


_m473_rebind_restart_stdout()


def _m482_safe_startup_blank_line() -> None:
    """482刀21：启动期唯一一次空行打印；stdout 坏了也不能拖死已装配完成的框架。

    16:34:33 现场（接班进程 pid=12996）：装配、57 器官启动、自检全部完成，
    却在 framework.start() 末尾的裸 print() 上抛
    OSError [WinError 233]「管道的另一端上无任何进程」且未捕获 ⇒ 整机退出，
    直到 18:00 由用户手动拉起才恢复。打印属于展示层，绝不允许决定进程生死。
    """
    try:
        print()
    except Exception as _e482:
        silent_exc(_e482, where="main.py::_m482_safe_startup_blank_line", level="debug")


def _m214_framenum_verdict(framenum) -> tuple:
    """★493.214A：tracemalloc 帧数分档（纯函数，不碰全局状态）。

    返回 (allow_start, level, reason)：
      ≥20      → 禁止启动（历史 framenum=30 致 heap +9.2GB；20–25 无安全边界）
      6–19     → 允许但 WARNING（未评估档）
      1–5      → 允许，INFO（低帧档）
      ≤0       → 归一化为 1，INFO
    """
    try:
        _fn = int(framenum)
    except Exception as _e214:
        silent_exc(_e214, where="main._m214_framenum_verdict", level="debug")
        _fn = 0
    if _fn >= 20:
        return False, "error", "framenum_ge_20_forbidden"
    if _fn >= 6:
        return True, "warning", "framenum_unevaluated_6_19"
    if _fn >= 1:
        return True, "info", "framenum_low_frame_le_5"
    return True, "info", "framenum_normalized_to_1"


def _m49366_safe_print(*args, **kwargs) -> None:
    """★493.66 刀3：启动期裸 print 的 safe 包装（**打印不得决定进程生死**）。

    背景：接班进程 stdout 曾挂 `CONOUT$`，父进程退出后句柄失效，
    `config.py` 的裸 print 抛 WinError 233 未捕获 ⇒ 整机退出（02:04 崩溃）。
    刀1 已从根上不挂 CONOUT$；本函数是**加固**：任何 print 失败都只记 debug。
    """
    try:
        print(*args, **kwargs)
    except Exception as _e49366:  # noqa: BLE001
        silent_exc(_e49366, where="main.py::_m49366_safe_print", level="debug")


# ===== 第三方库弃用警告抑制（不影响功能，仅净化启动日志）=====
import warnings
from typing import Any

# jieba 内部使用已弃用的 pkg_resources API（setuptools>=81 触发）
warnings.filterwarnings("ignore", message="pkg_resources is deprecated as an API")
# PyTorch 旧版 pynvml 弃用警告（已卸载 pynvml，保留作双保险）
warnings.filterwarnings("ignore", message="The pynvml package is deprecated")
# ===== 警告抑制结束 =====

# ===== 性能优化：尝试注册 C 扩展，绕过 GIL =====
# json 解析优化
try:
    import json as _json  # noqa: F401

    import orjson  # noqa: F401
    # 未来所有 json 操作可替换为 orjson
    _m49366_safe_print("[性能] orjson 可用，JSON 解析性能将大幅提升")
except ImportError as _se:
    silent_exc(_se, "main.py:29", level="debug")

# 正则表达式缓存（避免重复编译）
import re as _re  # noqa: I001
_re._cache = {}  # 预留给后续正则优化
# ===== 性能优化结束 =====
import logging
import signal
import threading

#: ★380刀4（T-380-优雅停）：进程级停止位。置位后所有"长睡轮询"循环必须立刻退出。
#:   病根：18:07:40 器官并行停止完成后，自主意图循环仍在 `sleep(2700)` 里睡，
#:   主进程又空转约 3 分钟才 exit（票面现象）。用 Event 而不是 bool：
#:   睡眠可以被 `wait()` 打断，bool 只能等睡醒。
_M380_STOP = threading.Event()
import time

# ★P1修复: 启动时把当前工作目录归一化到项目根目录
# 背景: 知识快照/parquet/日志/本能快照均使用相对路径（如 data/knowledge/...），
# 若从其他目录启动（如 cd /home && python /path/to/main.py），
# 相对路径会被解析到错误的 cwd，导致数据「写错位置、知识看似消失」。
# 此处强制 chdir 到 main.py 所在目录，保证所有相对路径稳定落在项目内。
_PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
os.chdir(_PROJECT_ROOT)
sys.path.insert(0, _PROJECT_ROOT)

# ★主线第51批 T3（P2-354）：框架主进程标识。
#   write_guard 用它区分「框架可写」与「普通脚本只读」
#   （见 nucleus/data/write_guard.py::is_framework_process）。
#   必须在任何可能触发写盘的 import 之前设置。
os.environ.setdefault("PULSE_FRAMEWORK", "1")

# ★主线往期批次 相关任务（P1）：退出确认交互的防呆常量。
#   背景：_confirm_apply_pending_on_quit 的 input() 在交互终端会无限阻塞，
#   若 stdin 判定为 TTY 但实际无输入（伪 TTY / 管道 / 期望脚本驱动），
#   进程将永久卡在退出路径，无法自愈也无法退出。
#   PULSE_QUIT_CONFIRM=0：非交互直接跳过确认（按「应用并重启」默认语义继续）。
#   PULSE_QUIT_TIMEOUT_SEC：input 等待上限（秒），超时按默认 Y 继续，0 表示沿用默认。
PULSE_QUIT_CONFIRM_ENV = "PULSE_QUIT_CONFIRM"
PULSE_QUIT_TIMEOUT_ENV = "PULSE_QUIT_TIMEOUT_SEC"
PULSE_QUIT_CONFIRM_DEFAULT_TIMEOUT = 30.0

import config

# -- 功能模块 --
from functions.function_loader import FunctionLoader
from nucleus.CompanionBridge import get_companion_bridge  # 新人类族群通信桥
from nucleus.const import LogLevel, PulseLayer, SystemEvent  # v9.5新增PulseLayer
from nucleus.field.InfoField import (
    InfoField,  # 全局信息场: 脉冲广播/条件匹配/历史查询（v9.5分层异步调度）
)

try:
    from nucleus.InsightBoard import (
        get_insight_board,  # 闭环间洞察共享黑板
    )
except Exception as _e173:
    # ★第81批 T7：导入兜底——确保模块级名字永远绑定。
    #   原裸导入在模块热重载等中间态下可能未绑定，导致
    #   UnboundLocalError: cannot access local variable 'get_insight_board'。
    #   兜底为始终返回 None 的 stub，配合 _safe_get_insight_board() 降级为空黑板。
    silent_exc(_e173, where="main.py::<module>.265", level="debug")
    def get_insight_board():
        return None
from nucleus.logger import (
    get_module_logger,  # 模块级日志器（★主线第20批 T6）
    init_framework_logger,  # 框架日志器
)

# ★主线第20批 T6/P2-113：模块级 logger —— 补丁应用 / 自验证流程改用 logger 落盘
#   （原为 print()，只进控制台不进日志文件，事后无法追溯自动回退/自验证过程）
_logger = get_module_logger("main")

def _safe_get_insight_board():
    """★第81批 T7：安全获取洞察黑板单例。
    导入失败 / 名字未绑定 / 返回 None / 抛异常时统一返回 None，
    调用方据此降级为空黑板（不抛 UnboundLocalError）。仅在需要时惰性获取。
    """
    try:
        _b = get_insight_board
    except NameError as e:
        silent_exc(e, where="main::_safe_get_insight_board L103", level="debug")
        return None
    if not callable(_b):
        return None
    try:
        return _b()
    except Exception as e:
        silent_exc(e, where="main::_safe_get_insight_board L109", level="debug")
        return None

from nucleus.mnemosyne.ContextSnapshot import (
    get_context_snapshot,  # 上下文持久化: 对话记忆/推理链/搜索经验
)
from nucleus.mnemosyne.KnowledgeTree import KnowledgeTree  # 知识树: 五维空间坐标系
from nucleus.mnemosyne.PulseInstinctSnapshot import PulseInstinctSnapshot  # L4 本能快照
from nucleus.mnemosyne.PulseNode import PulseNode  # 知识节点: L1/L2/L3分级
from nucleus.mnemosyne.PulseNodePool import PulseNodePool  # 节点池: 热/温/冷三层管理
from nucleus.mnemosyne.PulseSnapshot import (
    PulseSnapshot,  # 快照持久化: 增量保存+历史轮转
)
from nucleus.mnemosyne.recent_context import load_recent_context  # ★181刀4: 最近30条对话
from nucleus.organ_loader import OrganLoader  # P2-3: 插件化器官加载器
from nucleus.pulse.FrequencyCodec import FrequencyCodec  # 频率编解码: MD5+正弦映射

# ===== 脉冲场核心引擎层（六大支柱） =====
from nucleus.pulse.PulseCore import PulseCore  # 脉冲引擎: 创建/分发/幂等/超时熔断
from nucleus.qica.QICA import QICA  # QICA心智模型: Q→I→C→A四环节三通道
# ★493.351 刀5(A67)：重型 import 完成打点
try:
    _fh350_touch()
except Exception as _e351h:
    from nucleus._silent_except import silent_exc as _sx351h
    _sx351h(_e351h, "main.touch.heavy_import", level="debug")
from nucleus.reasoning.AutonomousDeriver import (
    get_autonomous_deriver,  # 自主知识推导引擎
)

# ★第九批 B-3：置信度证据化——由「硬编码常数」改为
#   0.9 × 该类型历史成功率系数 × 证据强度系数（开关关闭时原值返回）
from nucleus.reasoning.SelfCalibrator import evidence_confidence as _evidence_conf
from nucleus.self_inspector import (
    get_self_inspector,  # ★v24.0新增：全局学习器依赖  # type: ignore[possibly-unbound]
)
from nucleus.synapsys.ResonanceEngine import (
    ResonanceEngine,  # 五维共振引擎: 记忆40%/空间30%/逻辑15%/时间10%/状态5%
)
from organs.body.PulseBloodVessel import PulseBloodVessel, set_blood_vessel_instance  # 血管: 场数据循环连通性监测

# ===== 仿生器官层（50个器官，9大系统） =====
# -- 核心脏器（6个） --
from organs.body.PulseHeart import PulseHeart  # 心脏: 脉冲调度/心跳维持
from organs.body.PulseKidney import PulseKidney  # 肾: 知识淘汰/L1/L2/L3分级清理
from organs.body.PulseLiver import PulseLiver  # 肝: L1→L2压缩/L2→L3融合/复盘压缩
from organs.body.PulseLung import PulseLung  # 肺: 模型池管理/智能模型选择
from organs.body.PulseStomach import PulseStomach  # 胃: 知识消化/词表驱动/五维归属
from organs.brain.PulseCodeLearner import PulseCodeLearner  # ★v16.0新增: 代码自主学习

# -- 大脑系统（7个） --
from organs.brain.PulseCortex import PulseCortex  # 大脑皮层: 意图识别/决策路由
from organs.brain.PulseInitiative import (
    PulseInitiative,  # 主动交互: 静默监测/亲密度驱动问候
)
from organs.brain.PulseInnerWorld import PulseInnerWorld  # 内在世界: 规则推理/知识检索
from organs.brain.PulseInterestModel import (
    PulseInterestModel,  # 兴趣模型: 12维兴趣光谱/错误驱动学习
)
from organs.brain.PulseReflection import (
    PulseReflection,  # 前额叶: 对话复盘/人格一致性校验
)
from organs.brain.PulseRiskPerception import (
    PulseRiskPerception,  # 风险感知: 五维风险预判
)
from organs.brain.PulseSemanticComprehension import (
    PulseSemanticComprehension,  # 语义理解器: 本地+大模型比对
)
from organs.brain.PulseSpiritualCore import PulseSpiritualCore  # ★v16.0新增: 精神整合
from organs.brain.PulseSubconscious import (
    PulseSubconscious,  # 潜意识: 好奇心引擎/自主探索
)
from organs.core.PulseDeviceManager import (
    PulseDeviceManager,  # 设备管理器: 设备抽象/分配/健康监控 # noqa: F401
)
from organs.core.PulseEmergencyHandler import (
    PulseEmergencyHandler,  # 紧急处理: L3/L4响应/安全模式 # noqa: F401
)

# -- 核心系统（11个） --
from organs.core.PulseEnergyMetabolism import (
    PulseEnergyMetabolism,  # 能量代谢: 四维能力画像/能量水平 # noqa: F401
)
from organs.core.PulseGlobalLearner import (
    PulseGlobalLearner,  # 全局学习器: 全域自学习循环
)
from organs.core.PulseHardwareLauncher import (
    PulseHardwareLauncher,  # 硬件启动器: 硬件等级评估/器官加载计划 # noqa: F401
)
from organs.core.PulseHealthMonitor import (
    PulseHealthMonitor,  # 健康监控: 四级异常分级/告警触发  # noqa: F401
)
from organs.core.PulseInferenceEngine import (
    PulseInferenceEngine,  # ★452刀5：兼容别名，本体已改名"推理缓存"（KV缓存，非推理引擎） # noqa: F401
)
from organs.core.PulseMetricsCollector import (
    PulseMetricsCollector,  # 指标采集器: 分子/细胞/器官三级采集+可观测性 # noqa: F401
)
from organs.core.PulseMotivationCycle import (
    PulseMotivationCycle,  # 动机循环: 动机-压力-奖赏闭环
)
from organs.core.PulseProprioception import (
    PulseProprioception,  # 本体感知: 五维本体画像/升级路径建议 # noqa: F401
)
from organs.core.PulseSpinalCord import (
    PulseSpinalCord,  # 脊髓: 器官巡检/存活检测 # noqa: F401
)
from organs.core.PulseStressAxis import (
    PulseStressAxis,  # 应激轴: 交感激活/应激恢复 # noqa: F401
)
from organs.core.PulseSystemManager import (
    PulseSystemManager,  # 系统管理器: 服务自启停/依赖检测/环境自愈 # noqa: F401
)

# -- 内分泌系统（2个） --
from organs.endocrine.PulseHormones import (
    PulseHormones,  # 激素: 情绪检测/语气适配/主动关怀
)
from organs.endocrine.PulseNeurotransmitters import (
    PulseNeurotransmitters,  # 神经递质: 多巴胺/血清素/去甲肾上腺素等6种递质调节
)
from organs.genetic.PulseBonding import (
    PulseBonding,  # 情感羁绊: 关系记录/好感度管理 # noqa: F401
)
from organs.genetic.PulseConsent import PulseConsent  # 共同决策: 提议/接受/拒绝 # noqa: F401
from organs.genetic.PulseDNARepair import (
    PulseDNARepair,  # DNA修复: 错误修复/补丁生成/经验库 # noqa: F401
)

# -- 遗传系统（6个） --
from organs.genetic.PulseEvolution import (
    PulseEvolution,  # 进化: 影子实验/参数自搜索/自动回滚 # noqa: F401
)
from organs.genetic.PulseNurture import PulseNurture  # 养育: 成长阶段/教育传承 # noqa: F401
from organs.genetic.PulseReproductionEthics import (
    PulseReproductionEthics,  # 生育伦理: 繁衍前伦理审查 # noqa: F401
)
from organs.identity.PulseEthics import PulseEthics  # 伦理模块: 安全审查/价值冲突权衡
from organs.identity.PulseGrowth import PulseGrowth  # 成长模块: 能力评估/进化里程碑
from organs.identity.PulseNarrativeSelf import (
    PulseNarrativeSelf,  # 叙事自我: 动态价值观/表征危机检测
)
from organs.identity.PulsePersonalityKernel import (
    PulsePersonalityKernel,  # 人格内核: SHA256锁定/不可变锚点
)

# -- 身份系统（5个） --
from organs.identity.PulseSelfAwareness import (
    PulseSelfAwareness,  # 自我认知: 多维关系光谱v4.0
)
from organs.identity.PulseSpiritConstitution import (
    PulseSpiritConstitution,  # 精神宪法运行时: run_mode/校验/成熟度
)
from organs.immune.PulseBoneMarrow import PulseBoneMarrow  # 骨髓: 错误特征库生成 # noqa: F401
from organs.immune.PulseSkin import PulseSkin  # 皮肤: 补丁预检/安全沙箱 # noqa: F401
from organs.immune.PulseThymus import PulseThymus  # 胸腺: T细胞训练/策略优化 # noqa: F401

# -- 免疫系统（4个） --
from organs.immune.PulseWhiteCell import (
    PulseWhiteCell,  # 白细胞: 异常检测/自动修复/免疫记忆 # noqa: F401
)
from organs.motor.PulseCodeSandbox import (
    PulseCodeSandbox,  # 代码沙箱: 安全隔离执行/30项黑名单
)
from organs.motor.PulseController import PulseController  # 控制器器官创建与注入
from organs.motor.PulseFileDigester import (
    PulseFileDigester,  # 文件消化器: 77种格式全认知/分级路由
)
from organs.motor.PulseHands import PulseHands  # 双手: GPU/CPU动态任务调度
from organs.motor.PulseLegs import PulseLegs  # 双腿: 网络抓取/定向学习/熔断机制

# -- 运动系统（5个） --
from organs.motor.PulseMouth import PulseMouth  # 嘴巴: 三通路保活/人格过滤/回复生成
from organs.senses.PulseEars import PulseEars  # 耳朵: 意图识别/指代消解/代码块检测
from organs.senses.PulseEyes import PulseEyes  # 眼睛: 五维共振检索/知识搜索

# -- 感知系统（4个） --
from organs.senses.PulseTouch import PulseTouch  # 触觉: 硬件检测/CPU/内存/GPU快照
from organs.senses.PulseVisualCortex import (
    PulseVisualCortex,  # 视觉皮层: 图像帧分析/视觉记忆
)


def _m387_describe_alive_threads(threads) -> str:
    """★493.387 刀6：残留非守护线程栈顶帧（最多10个，单行截断500字；不建线程）。"""
    try:
        import traceback as _tb387
        _frames = sys._current_frames()
        _parts = []
        for _t in list(threads or [])[:10]:
            _fr = _frames.get(getattr(_t, "ident", None))
            _top = "<no-frame>"
            if _fr is not None:
                try:
                    _st = _tb387.extract_stack(_fr)
                    if _st:
                        _f = _st[-1]
                        _top = f"{_f.filename}:{_f.lineno} in {_f.name}"
                except Exception as _e_t387:
                    silent_exc(_e_t387, "main.m387.thread_stack.frame", level="debug")
                    _top = "<no-frame>"
            _parts.append(f"{getattr(_t, 'name', '?')}<-{_top}")
        return "; ".join(_parts)[:500]
    except Exception as _e_d387:
        silent_exc(_e_d387, "main.m387.thread_stack", level="debug")
        return "<no-frame>"


class PulseFramework:
    """
    v9.5 脉冲框架（自进化基座版）
    
    管理所有核心模块（六大支柱）和仿生器官（50个）的生命周期。
    负责依赖注入、启动前置检查、器官注册、优雅退出。
    
    v9.5新增:
        - InfoField 分层异步调度线程池的优雅关闭
        - system.boot/system.stop 脉冲标记为 L0 生命线层
        - 启动日志展示分层调度状态
    """

    def __init__(self):
        # ===== 初始化框架专用日志器 =====
        self._logger = init_framework_logger()
        # ★493.91 刀1（P1，活账 #35）：**print 第二通道** —— 紧接日志系统初始化之后、
        #   业务模块导入之前安装 tee。开关关（默认）⇒ install() 立即返回
        #   `{installed:False, reason:"disabled"}`，**不替换任何流，逐字零行为**。
        #   护栏：handler 里有指向 stdout/stderr 的 StreamHandler 就**拒绝安装**
        #   （装了就死循环）；类内还有 `_writing` 重入标志兜底。
        try:
            from nucleus.stdout_tee import install as _m49391_tee_install
            _m49391_tee = _m49391_tee_install()
            if not _m49391_tee.get("installed"):
                self._logger.debug(
                    "[493.91 刀1] stdout tee 未安装：%s",
                    _m49391_tee.get("reason"))
        except Exception as _m49391_e:  # noqa: BLE001
            silent_exc(_m49391_e,
                       where="main.py::PulseFramework.init.stdout_tee",
                       level="debug")
        self._logger.info(f"初始化 {config.SYSTEM_NAME} {config.SYSTEM_VERSION}...")

        # ===== 运行状态标记 =====
        self._running = False

        # ===== 步骤1: 加载全局配置 =====
        self.config = config
        self._logger.info("配置加载完成")

        # ★第251批 刀4：启动版本指纹（工具性基建，明晨重启生效）
        #   V2 版本归属不清——进程起电时刻 HEAD 与日志无指纹行，无法对账。
        #   启动时打一行 git rev-parse --short HEAD，重启后运维据此定位代码版本。
        try:
            import subprocess
            _git_proc = subprocess.run(
                ["git", "rev-parse", "--short", "HEAD"],
                cwd=os.path.dirname(os.path.abspath(__file__)),
                capture_output=True, text=True, timeout=5, check=False,
            )
            _git_hash = (_git_proc.stdout or "").strip() or "unknown"
            self._logger.info(f"[版本指纹] 启动 HEAD={_git_hash}")
            # ★493.480 D13-4：进程启动时记录 HEAD 供回答只读（不猜工作树 HEAD；失败保持空串）
            try:
                import config as _c480boot
                _c480boot.BOOT_HEAD = ("" if _git_hash == "unknown" else str(_git_hash))
            except Exception as _e480boot:
                silent_exc(_e480boot, where="main.m49480.boot_head", level="debug")
        except Exception as _ge:
            self._logger.warning(
                f"[版本指纹] 获取失败（不影响启动）: {type(_ge).__name__}: {_ge}")

        # ===== 步骤2: 初始化六大支柱模块 =====
        # PulseCore: 脉冲核心引擎（创建、分发、幂等保护、超时熔断）
        self.pulse_core = PulseCore(max_completed_fingerprints=config.PULSE["fingerprint_cache_size"])
        # FrequencyCodec: 频率编解码器（MD5+正弦映射，知识→频率签名）
        self.frequency_codec = FrequencyCodec()
        # InfoField: 全局信息场（v9.5: 分层异步调度版）
        self.info_field = InfoField(max_history=config.PULSE["info_field_max_history"])
        # ★登顶路线图-山 2：全局资源预算中枢（资源自主管理）
        # 注入负载探针 + 注册高耗能消费者；器官可通过 get_resource_budget().acquire() 主动节流。
        try:
            from nucleus.ResourceBudget import get_resource_budget, set_resource_budget
            _budget = get_resource_budget()
            set_resource_budget(_budget)
            # 负载探针：优先读 InfoField 硬件快照
            _budget._load_probe = (lambda: self.info_field.get_load_level() if hasattr(self, "info_field") else "light")
            # 注册高耗能消费者（权重表示单次执行资源占用）
            _budget.register_consumer("search", weight=4.0, desc="外部搜索/网页抓取")
            _budget.register_consumer("browser", weight=5.0, desc="浏览器操作/页面渲染")
            _budget.register_consumer("code_exec", weight=3.0, desc="代码沙箱/脚本执行")
            _budget.register_consumer("snapshot_io", weight=2.0, desc="快照保存/大文件IO")
            _budget.register_consumer("embedding", weight=3.0, desc="向量嵌入/模型推理")
            self._log(LogLevel.INFO, "全局资源预算中枢已启用（消费者: search/browser/code_exec/snapshot_io/embedding）")
            # ★v9.5：注入资源预算日志（拦截时 WARNING 进入后台）
            try:
                from nucleus.logger import get_module_logger
                _budget.set_logger(get_module_logger("ResourceBudget"))
            except Exception as _se:
                silent_exc(_se, "main.py:297", level="debug")
        except Exception as _e:
            self._log(LogLevel.WARNING, f"资源预算中枢初始化失败（不影响主链路）: {_e}")
        # ResonanceEngine: 五维共振检索引擎
        self.resonance_engine = ResonanceEngine()
        # PulseNodePool: 知识节点池（热/温/冷三层管理）
        # ★P1: 优先从RUNTIME_PARAMS读取参数（支持热加载）
        _np_max_hot = config.RUNTIME_PARAMS.get("nodepool_max_hot", config.NODE_POOL["max_hot"])
        _np_max_warm = config.RUNTIME_PARAMS.get("nodepool_max_warm", config.NODE_POOL["max_warm"])
        self.node_pool = PulseNodePool(max_hot=_np_max_hot, max_warm=_np_max_warm)
        # ★444刀2：把 node_pool 注入**全局** KAL 单例（`get_kal()`）。
        #   为什么必须在这里注入：`get_kal()` 的全局实例 `_node_pool` 此前**恒为 None**
        #   —— 全仓没有任何 `get_kal(node_pool=...)` 调用（443 普查结论）。后果是所有
        #   走全局单例的读取（PulseKidney/PulseStomach 的兜底分支、PulseLiver 的
        #   node_count、自检视的节点抽样）都**静默返回 None/0**，"KAL 优先"只是字面存在。
        #   放在这里（池刚建好、器官装配之前）：后面任何器官/分析器用全局单例都能拿到真池。
        try:
            from nucleus.knowledge_access_layer import get_kal as _get_kal_m444
            _get_kal_m444(node_pool=self.node_pool)
            self._log(LogLevel.INFO, "[444刀2] 全局 KAL 已注入 node_pool")
        except Exception as _kal_e444:
            silent_exc(_kal_e444, "main.py[444刀2 全局KAL注入pool]", level="warning")
        # ★登顶路线图-山 1 P1：启动记忆验证闭环定时调度
        # 周期性检验记忆活性（强化活跃/沉睡重要/清理过时），
        # daemon 线程不块塞主链路；如平台配置关闭则跳过。
        try:
            # ★主线第61批 T2/P1：函数内导入 random（main.py 无模块级 random，且规避 E402）
            import random as _rd61

            if config.FEATURE.get("use_memory_verification", True):
                _interval_h = config.FEATURE.get("memory_verification_interval_hours", 6)
                # ★主线第61批 T2/P1：随机首跑延迟（默认 5~30 分钟），避免与启动高峰期重叠。
                #   灰度：ENABLE_RANDOM_INITIAL_DELAY=False → 0（复现旧行为：首次即等一个完整周期）。
                _mv_delay_h = 0.0
                if bool(getattr(config, "ENABLE_RANDOM_INITIAL_DELAY", True)):
                    try:
                        _mv_delay_h = _rd61.uniform(
                            float(config.get_task_offset("memory_verify_initial_delay_min", 300)),
                            float(config.get_task_offset("memory_verify_initial_delay_max", 1800)),
                        ) / 3600.0
                    except Exception as _mv_e:
                        self._log(LogLevel.DEBUG, f"[记忆验证] 首跑延迟配置读取失败: {_mv_e}")
                self.node_pool._mem_verify_logger = lambda msg: self._log(LogLevel.INFO, msg)
                self.node_pool.start_memory_verification_loop(
                    interval_hours=float(_interval_h),
                    initial_delay_hours=_mv_delay_h)
                self._log(LogLevel.INFO,
                          f"[记忆验证] 闭环已启用（首跑推迟{_mv_delay_h * 3600:.0f}秒，"
                          f"每{_interval_h}小时自检）")
        except Exception as _e:
            self._log(LogLevel.DEBUG, f"记忆验证闭环启动失败（不影响主链路）: {_e}")
        # ★PHASE17-1.4：语义内核接线（向量 provider 注入 + 异步编码队列）
        #   开关关闭时 install() 内部直接返回，框架行为**零变化**；
        #   任何异常都会被吞掉并降级为关键词通道，不影响主链路。
        try:
            from nucleus.semantic.SemanticKernelService import (
                install as _install_semantic_kernel,
            )
            _sem = _install_semantic_kernel(self.resonance_engine, self.node_pool)
            if _sem.get("installed"):
                self._log(LogLevel.INFO,
                          f"[语义内核] 已接入：向量库 {_sem.get('vectors', 0)} 条，"
                          f"编码队列 {'运行中' if _sem.get('queue_running') else '未启动'}")
            else:
                self._log(LogLevel.DEBUG,
                          f"[语义内核] 未启用：{_sem.get('reason', '')}")
        except Exception as _e:
            self._log(LogLevel.WARNING, f"语义内核接入失败（不影响主链路）: {_e}")
        # ★第十批 任务3（2026-09-09）：向量库启动自检。
        #   检查生产库 model/dim 是否与出厂黄金值一致；若此前被测试污染，
        #   自动备份并清空（从空库启动，语义内核仍可用）。任何异常吞掉，不影响主链路。
        try:
            from nucleus.semantic.VectorStore import VectorStore
            VectorStore.get_instance().self_check_at_startup()
        except Exception as _e:
            self._log(LogLevel.WARNING, f"向量库启动自检异常（不影响主链路）: {_e}")
        # ★PHASE17-阶段二子任务3：极性判别层接线（破坏性操作拦截）
        #   开关关闭时直接跳过，框架行为零变化；异常吞掉降级为不拦截，不影响主链路。
        try:
            _pg_cfg = getattr(config, "POLARITY_GUARD_CONFIG", {}) or {}
            if _pg_cfg.get("enable", False):
                from nucleus.reasoning.PolarityGuard import (
                    DESTRUCTIVE_PATTERNS,
                    PolarityGuard,
                )
                _pg_patterns = list(DESTRUCTIVE_PATTERNS) + list(
                    _pg_cfg.get("extra_patterns", []) or [])
                _pg_guard = PolarityGuard(_pg_patterns)
                self.resonance_engine.set_polarity_guard(_pg_guard)
                self._log(LogLevel.INFO,
                          "[极性判别] 已接入共振引擎（破坏性操作拦截，"
                          f"{len(_pg_patterns)} 个模式）")
                # ★阶段二子任务4.3：PolarityGuard 同时作为第一个 rule_provider。
                #   需同时开启 enable_rule_channel 才注入规则通道（否则只做拦截）。
                _sk_cfg = getattr(config, "SEMANTIC_KERNEL_CONFIG", {}) or {}
                if _sk_cfg.get("enable_rule_channel", False):
                    from nucleus.reasoning.PolarityGuard import PolarityRuleProvider
                    self.resonance_engine.set_rule_provider(
                        PolarityRuleProvider(_pg_guard))
                    self._log(LogLevel.INFO,
                              "[规则通道] PolarityGuard 已作为 rule_provider 注入"
                              "（破坏性=0 / 正常=1）")
            else:
                self._log(LogLevel.DEBUG,
                          "[极性判别] 未启用（POLARITY_GUARD_CONFIG.enable=False）")
        except Exception as _e:
            self._log(LogLevel.WARNING, f"极性判别接入失败（不影响主链路）: {_e}")
        # ★PHASE17-阶段二子任务4.1：推理经验双写索引器接线
        #   不改 ReasoningExperience.py，只装配双写索引器（依赖注入 + 开关）。
        #   开关关闭时 record_with_index 退化为纯 JSON 写，零风险回退。
        try:
            from nucleus.reasoning.ReasoningExperienceIndexer import (
                get_reasoning_experience_indexer,
            )
            _rei_cfg = getattr(config, "REASONING_EXPERIENCE_INDEX_CONFIG", {}) or {}
            _rei = get_reasoning_experience_indexer()
            _rei.set_dependencies(node_pool=self.node_pool)
            # 向量库 + 编码队列：语义内核已装配时注入（供语义检索命中推理经验节点）
            try:
                from nucleus.semantic.VectorStore import get_vector_store
                _rei.set_dependencies(vector_store=get_vector_store())
            except Exception as _se:
                silent_exc(_se, "main.py:407", level="debug")
            try:
                from nucleus.semantic.AsyncEncodeQueue import get_encode_queue
                _rei.set_dependencies(encode_queue=get_encode_queue())
            except Exception as _se:
                silent_exc(_se, "main.py:412", level="debug")
            # ★第250批 刀1：修复蒸馏断链根因——enable_reasoning_double_write 实际位于
            #   config 顶层（config.py:1104），而 _rei_cfg 来自子节
            #   REASONING_EXPERIENCE_INDEX_CONFIG，子节无该键导致 .get 恒返 False，
            #   双写永不启用、蒸馏整段不执行（distilled 恒为 0）。此处 fallback 读顶层。
            _rei.set_enabled(bool(_rei_cfg.get(
                "enable_reasoning_double_write",
                getattr(config, "enable_reasoning_double_write", False))))
            self._log(LogLevel.INFO if _rei.double_write_enabled else LogLevel.DEBUG,
                      f"[推理经验双写] {'已启用' if _rei.double_write_enabled else '未启用'}"
                      f"（enable_reasoning_double_write="
                      f"{_rei_cfg.get('enable_reasoning_double_write', False)}）")
        except Exception as _e:
            self._log(LogLevel.WARNING, f"推理经验双写接入失败（不影响主链路）: {_e}")
        # ★第一阶段P1：代码审查引擎 + 脚本执行引擎（自我进化能力基础设施）
        # CodeReviewEngine: 统一RUFF+Pyright审查，发现代码问题
        # ScriptExecutor: 脚本生成/验证/执行/管理，万能工具能力
        try:
            from nucleus.review import (
                get_code_analyzer,
                get_code_review_engine,
                get_environment_manager,
                get_script_executor,
                get_task_orchestrator,
                get_tool_installer,
                init_default_capabilities,
            )
            self.code_review_engine = get_code_review_engine()
            self.script_executor = get_script_executor()
            self.environment_manager = get_environment_manager()
            self.task_orchestrator = get_task_orchestrator("framework")
            self.code_analyzer = get_code_analyzer()
            self.tool_installer = get_tool_installer()
            # 能力无上限架构：统一编排6大能力
            self.capability_framework = init_default_capabilities()
            self._log(LogLevel.INFO, "自我进化能力体系已初始化（能力无上限架构+6大核心能力）")
            # ★P1: 启动参数补丁管理器后台自动应用线程
            try:
                from nucleus.evolution.ParamPatchManager import get_param_patch_manager
                self.param_patch_manager = get_param_patch_manager()
                # ★主线第61批 T2/P1：随机首跑延迟（默认 1~4 分钟），避免「立即首跑」
                #   恰与第30次心跳（4 个任务重叠）撞车。关闭开关 → 0（复现旧行为）。
                _pp_delay = 0.0
                if bool(getattr(config, "ENABLE_RANDOM_INITIAL_DELAY", True)):
                    try:
                        _pp_delay = _rd61.uniform(
                            float(config.get_task_offset("param_patch_initial_delay_min", 60)),
                            float(config.get_task_offset("param_patch_initial_delay_max", 240)),
                        )
                    except Exception as _pp_e:
                        self._log(LogLevel.DEBUG, f"[参数补丁] 首跑延迟配置读取失败: {_pp_e}")
                self.param_patch_manager.start_auto_apply(interval=300, initial_delay=_pp_delay)
                self._log(LogLevel.INFO,
                          f"[参数补丁] 自动应用线程已启动（首跑延迟{_pp_delay:.0f}秒，每5分钟检查）")
            except Exception as _ppe:
                self._log(LogLevel.WARNING, f"参数补丁管理器启动失败: {_ppe}")
                self.param_patch_manager = None
        except Exception as _e:
            self._log(LogLevel.WARNING, f"自我进化能力体系初始化失败（不影响主链路）: {_e}")
            self.code_review_engine = None
            self.script_executor = None
            self.environment_manager = None
            self.task_orchestrator = None
            self.code_analyzer = None
            self.tool_installer = None
            self.capability_framework = None
        # ★health_ui独立进程第一步：运行时状态写入器（每2秒把内存数据汇总到data/runtime_state.json）
        # 零风险：异常全部吞掉，不影响主流程；低开销：后台daemon线程，数据量<100KB
        try:
            from functions.runtime_state_writer import start_runtime_state_writer
            self.runtime_state_writer = start_runtime_state_writer(interval=2.0)
            self._log(LogLevel.INFO, "运行时状态写入器已启动（每2秒写入data/runtime_state.json，供独立监控进程读取）")
        except Exception as _rse:
            self._log(LogLevel.DEBUG, f"运行时状态写入器启动失败（不影响主链路）: {_rse}")
            self.runtime_state_writer = None
        # ★阶段三子任务1：TimeCore时间中枢启动（受ENABLE_TIME_CORE开关保护）
        # 内部协作者设计：内核单例+独立daemon定时器，每60s经InfoField广播time.tick
        # 零风险：开关False时直接return不建线程；异常吞掉不影响主流程
        try:
            from nucleus.chronos.TimeCore import get_time_core
            self.time_core = get_time_core()
            self.time_core.start()
            if self.time_core.is_enabled():
                self._log(LogLevel.INFO, "TimeCore时间中枢已启动（每60s广播time.tick）")
        except Exception as _tce:
            self._log(LogLevel.DEBUG, f"TimeCore启动失败（不影响主链路）: {_tce}")
            self.time_core = None
        # ★登顶路线图-山 3 P1：真正意图自主生成（daemon 线程）
        # 综合价值偏好/体验动机/状态信号，周期性生成框架自己的意图，
        # 写入体验池沉淀为自主体验。零冲突：不改任何现有器官逻辑；
        # 压力均衡：随机错峰首跑 + 节流 2700s（与现有周期任务错开）。
        try:
            if config.FEATURE.get("use_autonomous_intent", True):
                import threading as _th

                from nucleus.IntentGenerator import get_intent_generator
                from nucleus.mnemosyne.experience_pool import get_experience_pool
                from nucleus.ValuePreference import get_value_preference
                _intent_ig = get_intent_generator()

                def _intent_value_provider():
                    _vp = get_value_preference()
                    _dom = _vp.get_dominant()
                    return _dom

                def _intent_exp_provider():
                    try:
                        _pool = get_experience_pool()
                        return _pool.query_experiences(limit=10)
                    except Exception as _e173:
                        silent_exc(_e173, where="main.py::_intent_exp_provider.793", level="debug")
                        return []

                def _intent_state_provider():
                    try:
                        _curiosity = float(getattr(self, "curiosity_level", 0.3) or 0.3)
                        return {"curiosity": _curiosity}
                    except Exception as _e173:
                        silent_exc(_e173, where="main.py::_intent_state_provider.800", level="debug")
                        return {"curiosity": 0.3}

                _intent_ig._value_provider = _intent_value_provider
                _intent_ig._experience_provider = _intent_exp_provider
                _intent_ig._state_provider = _intent_state_provider
                _intent_ig._min_interval = 2700.0

                def _autonomous_intent_loop():
                    # 随机错峰首跑（1-15 分钟），避开启动峰值
                    import random as _rd
                    import time as _tm

                    # ★B3【P2】待处理意图队列（内存 deque，maxlen=50）：
                    #   只记录不执行，为后续「自主意图→任务」积累数据。
                    from collections import deque as _deque
                    _pending_intent_queue = _deque(maxlen=50)
                    # ★380刀4（T-380-优雅停）：错峰等待可被打断；已置位则不进循环。
                    if _M380_STOP.wait(_rd.uniform(60, 900)):
                        return
                    while not _M380_STOP.is_set():
                        try:
                            _intent = _intent_ig.generate()
                            if _intent:
                                _pool = get_experience_pool()
                                _pool.record_experience(
                                    motivation=_intent["intent_text"],
                                    motivation_intensity=float(_intent["confidence"]),
                                    reward_type="cognitive",  # 白名单内: achievement/cognitive/connection
                                    reward_intensity=float(_intent["confidence"]) * 0.5,
                                    content=f"自主意图: {_intent['intent_text']}",
                                )
                                # ★B3【P2】记录到待处理意图队列（只记录，不注入任务执行链路）
                                _pending_intent_queue.append({
                                    "intent_id": _intent.get("intent_id", ""),
                                    "intent_text": _intent["intent_text"],
                                    "confidence": _intent["confidence"],
                                    "source": _intent.get("source", {}),
                                    "ts": _intent.get("timestamp", _tm.time()),
                                })
                                self._log(LogLevel.INFO, f"自主意图生成: {_intent['intent_text']} (置信 {_intent['confidence']})")
                                self._log(LogLevel.INFO, f"[B3意图队列] 待处理意图数={len(_pending_intent_queue)}（仅记录，不执行）")
                        except Exception as _e2:
                            self._log(LogLevel.DEBUG, f"自主意图生成异常: {_e2}")
                        # ★176批段6（#246）：自主意图环定长睡眠 → 心跳脉冲驱动（C11-1 族 449651c 范式）
                        #   脉冲网关未启用时 wait 超时回落 = 原 2700s 节奏（零回归）。
                        _ctrl = self.controller if self is not None else None
                        # ★380刀4（T-380-优雅停）：每拍先看停止位（0.1s 代价换"停后不再等 45 分钟"）。
                        if _M380_STOP.wait(0.1):
                            break
                        if _ctrl is not None and hasattr(_ctrl, "wait_heartbeat_pulse"):
                            _ctrl.wait_heartbeat_pulse(2700.0)
                        else:
                            _tm.sleep(2700.0)

                _intent_thread = _th.Thread(target=_autonomous_intent_loop, name="IntentGenerator", daemon=True)
                _intent_thread.start()
                self._log(LogLevel.INFO, "自主意图生成已启用（每45分钟一次，错峰运行）")
        except Exception as _e:
            self._log(LogLevel.DEBUG, f"自主意图生成启动失败（不影响主链路）: {_e}")
        # ★阶段C'新增：外置索引磁盘化（开关 use_external_index 开启时注入 IndexStore）
        # 默认关闭，零侵入；开启后 node_pool 维护磁盘索引副本，不改查询逻辑。
        if config.FEATURE.get("use_external_index", False):
            try:
                from nucleus.mnemosyne.IndexStore import IndexStore
                _index_dir = os.path.join(
                    os.path.dirname(config.SNAPSHOT["path"]) or "data/knowledge",
                    "index",
                )
                self.index_store = IndexStore(index_dir=_index_dir)
                self.node_pool.set_index_store(self.index_store)
                self._log(LogLevel.INFO, f"外置索引磁盘化已启用（{_index_dir}）")
            except Exception as _e:
                self._log(LogLevel.WARNING, f"外置索引初始化失败，降级为全内存索引: {_e}")
                self.index_store = None
        # ★阶段B'新增：L1 冷存储分治（开关 use_cold_storage 开启时启用冷池驱逐）
        # 默认关闭，零侵入；开启后冷池超限驱逐到磁盘冷存，召回时提升温池。
        if config.FEATURE.get("use_cold_storage", False):
            _cold_dir = os.path.join(
                os.path.dirname(config.SNAPSHOT["path"]) or "data/knowledge",
                "cold",
            )
            self.node_pool.set_cold_storage(
                enabled=True,
                max_cold_cache=config.RUNTIME_PARAMS.get("nodepool_max_cold_cache",
                                                         config.NODE_POOL.get("max_cold_cache", 5000)),
                cold_dir=_cold_dir,
            )
            self._log(LogLevel.INFO, f"L1 冷存储分治已启用（冷缓存上限 {config.NODE_POOL.get('max_cold_cache', 5000)}，冷存目录 {_cold_dir}）")
        # PulseSnapshot: 脉冲快照（增量保存+历史轮转）
        self.snapshot = PulseSnapshot(snapshot_path=config.SNAPSHOT["path"])
        # PulseInstinctSnapshot: 本能快照（启动时全量加载）
        _instinct_path = config.INSTINCT.get("snapshot_path", "data/knowledge/pulse_instinct_snapshot.json")
        self.instinct_snapshot = PulseInstinctSnapshot(snapshot_path=_instinct_path)
        self.instinct_snapshot.set_node_pool(self.node_pool)
        # KnowledgeTree: 知识树（五维空间坐标系）
        self.knowledge_tree = KnowledgeTree()
        # ★第165批 刀A5：知识树接线到推理经验索引器。
        #   knowledge_tree 在 648 装配，晚于 442 处 indexer 装配（仅注入 node_pool），
        #   故此处补充注入 knowledge_tree，使蒸馏写节点前 register_path 生效。
        #   失败不阻断启动（复用 silent_exc 白名单）。
        try:
            from nucleus.reasoning.ReasoningExperienceIndexer import (
                get_reasoning_experience_indexer,
            )
            get_reasoning_experience_indexer().set_dependencies(knowledge_tree=self.knowledge_tree)
        except Exception as _e:
            silent_exc(_e, "main.py:A5 indexer knowledge_tree wiring", level="debug")
        # ★v23.0新增：梯度追踪器——激活v10预埋的场梯度感知能力
        from nucleus.field.GradientTracker import GradientTracker
        self.gradient_tracker = GradientTracker(window_size=120, sample_interval_seconds=10.0)
        self.gradient_tracker.enable()  # 从预埋状态激活

        # ★v24.0新增：体验记忆池——与知识库物理隔离
        from nucleus.mnemosyne.experience_pool import get_experience_pool
        self.experience_pool = get_experience_pool()
        # ★主线第50批 T1（P0-1）：启动时注册 ReportBus 内置消费者。
        #   ★这是 P0-1「自认知闭环断裂」的关键一环：此前 ReportBus
        #   只有骨架、无订阅者注册 → 发布的报告永远无人消费（消费率 0%）。
        #   注册失败不得影响启动（全包 try/except + 日志）。
        try:
            import config as _m50_cfg
            if getattr(_m50_cfg, "ENABLE_REPORT_BUS", True):
                from nucleus.reporting import get_report_bus as _m50_gb
                from nucleus.reporting.consumers import register_builtin_consumers as _m50_reg
                # ★第277批 刀2（刀1拆1a）：重启后从磁盘恢复 report_bus 统计，跨日消费趋势才不归零。
                #   返回 _n 含 legacy（历史无消费标记），须一并输出 legacy_without_consumed
                #   （坑①，否则消费率分母被历史污染）；恢复量受内存上限裁剪（坑②：load_from_disk 内部 _trim）。
                _m50_bus = _m50_gb()
                _m50_n = _m50_bus.load_from_disk()
                _m50_l = _m50_bus.get_stats().get("legacy_without_consumed", 0)
                self._log(LogLevel.INFO,
                          f"[晨读·报告总线] 恢复={_m50_n} 其中历史无消费标记={_m50_l}")
                _m50_types = _m50_reg(_m50_bus)
                self._log(LogLevel.INFO,
                          f"自认知报告总线已启用，已注册消费者: {_m50_types}")
                # ★356刀16：EventBus 接线对账（只读观测，不改总线状态）。
                #   为什么要打这一行：开关从 False 翻到 True 之后，"到底有没有
                #   真实订阅者、队列有没有积压"必须首拍可见——否则接线成功与否
                #   只能靠猜（洞鉴待核#9）。异常只 warning，绝不影响启动。
                try:
                    import config as _m356_eb_cfg
                    if bool(getattr(_m356_eb_cfg, "ENABLE_EVENT_BUS", False)):
                        from nucleus.events.EventBus import get_event_bus as _m356_gb
                        _m356_eb = _m356_gb()
                        _m356_st = _m356_eb.get_stats()
                        self._log(LogLevel.INFO,
                                  f"[356刀16] EventBus 已接线: "
                                  f"subscriptions={_m356_st.get('subscriptions')} "
                                  f"queue={_m356_st.get('queue_size')} "
                                  f"published={_m356_st.get('published')} "
                                  f"delivered={_m356_st.get('delivered')} "
                                  f"dropped={_m356_st.get('dropped')} "
                                  f"async={_m356_st.get('async_enabled')}")
                except Exception as _m356_ebe:
                    self._log(LogLevel.WARNING,
                              "[356刀16] EventBus 对账失败（已忽略）: "
                              f"{type(_m356_ebe).__name__}")
        except Exception as _m50_re:
            try:
                self._log(LogLevel.WARNING,
                          f"自认知报告总线注册失败（已忽略）: {type(_m50_re).__name__}")
            except Exception as _se:
                silent_exc(_se, "main.py:634", level="debug")
        self._log(LogLevel.INFO, "体验记忆池已初始化")

        # ★v23.0新增：振荡场监视器——衔接OscillonField与GradientTracker
        #   （壳降格声明·166批刀3：OscillonField 现为壳=未接线预留；全仓振荡场增强因子仅 3 处：ResonanceEngine:58 初始化 / :1309 setter / :1319 赋值，无 getter 消费读取点）
        from nucleus.field.OscillonField import FrequencyPhaseLock, OscillonField

        # 创建最小具体实现——振荡场监视器
        class _FieldStatusMonitor(OscillonField):
            # 壳降级（166批刃3）：OscillonField 未接线预留，本子类仅 _propagate_empty_count 观测计数在用
            # ★第162批刀5（B2-2）：propagate 空转计数（可观测；原空转返 [] 不可见）
            _propagate_empty_count = 0  # 壳唯一在用观测面（OscillonField 未接线）

            def propagate(self, signal):
                _FieldStatusMonitor._propagate_empty_count += 1
                return []
            def register_node(self, node_id, resonant_frequencies=None):
                self._nodes[node_id] = resonant_frequencies or []
                return True
            def unregister_node(self, node_id):
                return self._nodes.pop(node_id, None) is not None

            def get_stats(self) -> dict:
                _s = super().get_stats()
                _s["propagate_empty_count"] = _FieldStatusMonitor._propagate_empty_count
                return _s

            def update_field_snapshot(self, field_report) -> None:
                field_report = dict(field_report)
                field_report["propagate_empty_count"] = _FieldStatusMonitor._propagate_empty_count
                super().update_field_snapshot(field_report)

        self.oscillon_monitor = _FieldStatusMonitor(field_name="pulse_net_monitor")
        self.gradient_tracker.set_oscillon_monitor(self.oscillon_monitor)

        # ★v23.0新增：赫布学习器——激活"一起激活的节点连在一起"
        from nucleus.genesis.HebbianLearner import HebbianLearner
        self.hebbian_learner = HebbianLearner()
        self.hebbian_learner.enable()  # 从预埋状态激活
        # 注入到快照管理器
        if hasattr(self.snapshot, 'set_hebbian_learner'):
            self.snapshot.set_hebbian_learner(self.hebbian_learner)
        # ★v23.0新增：注入到节点池
        if hasattr(self.node_pool, 'set_hebbian_learner'):
            self.node_pool.set_hebbian_learner(self.hebbian_learner)
        self._log(LogLevel.INFO, "赫布学习器已激活 (共现窗口=60s, 学习率=0.15)")

        # ★FIX: 事件流挖掘器——发现重复/新兴/周期性事件模式
        from nucleus.genesis.StreamMiner import get_stream_miner
        self.stream_miner = get_stream_miner()
        self.stream_miner.enable()
        if hasattr(self.info_field, 'set_stream_miner'):
            self.info_field.set_stream_miner(self.stream_miner)
        self._log(LogLevel.INFO, "事件流挖掘器已激活 (窗口=100, 基线=500)")

        # ★第410批刀3：世界模型对账 —— 分钟级挂 TimeCore 现有 60s 广播（不新建调度器）。
        #   为什么用条件订阅而不是新线程：time.tick 已经在广播了，多一个订阅方就是
        #   多一个 handler，生命周期跟着信息场走，停机/重启不需要额外的收尾。
        try:
            import config as _cfg_m410wm
            if getattr(_cfg_m410wm, "ENABLE_M410_HIT_RATE_ALERT", False):
                from nucleus.const import SystemEvent as _SE_m410wm
                from nucleus.world_model import hit_rate as _hr_m410wm
                self._m410_wm_cond = self.info_field.register_condition(
                    organ_name="world_model",
                    event_types=[_SE_m410wm.TIME_TICK],
                    min_priority=1,
                    handler=lambda _pulse=None: _hr_m410wm.sample(),
                )
                self._log(LogLevel.INFO,
                          f"世界模型对账已挂 time.tick（60s 采样窗，条件 {self._m410_wm_cond}）")
        except Exception as _m410wm_e:
            self._log(LogLevel.DEBUG,
                      f"世界模型对账挂载失败（不影响主链路）: {_m410wm_e}")

        # 频率-相位锁定器——注入共振引擎，为未来自组织协同奠定基础
        self.phase_lock = FrequencyPhaseLock(lock_threshold=0.1)
        if hasattr(self.resonance_engine, 'set_phase_lock'):
            self.resonance_engine.set_phase_lock(self.phase_lock)

        self._log(LogLevel.INFO, "振荡场监视器已激活 (场状态追踪+频率相位锁定)")

        # ===== 步骤3: 核心模块间依赖注入 =====
        # PulseCore ↔ InfoField 双向绑定
        self.pulse_core.set_info_field(self.info_field)
        self.info_field.set_pulse_core(self.pulse_core)
        # ResonanceEngine 注入节点池和信息场
        self.resonance_engine.set_node_pool(self.node_pool)
        self.resonance_engine.set_info_field(self.info_field)
        self.info_field.set_resonance_engine(self.resonance_engine)
        self.node_pool.set_resonance_engine(self.resonance_engine)
        # PulseSnapshot 注入节点池和共振引擎
        self.snapshot.set_node_pool(self.node_pool)
        # ★444刀2：snapshot 就绪后补注给全局 KAL（`get_kal` 只在字段为 None 时填，
        #   所以这里再调一次是安全且必要的 —— 否则全局单例的 snapshot 永远空）。
        try:
            from nucleus.knowledge_access_layer import get_kal as _get_kal_m444b
            _get_kal_m444b(node_pool=self.node_pool, snapshot=self.snapshot)
        except Exception as _kal_e444b:
            silent_exc(_kal_e444b, "main.py[444刀2 全局KAL注入snapshot]", level="warning")
        # ★第81批补 T2：显式再绑定冷召回源双保险（与 set_node_pool 内自动绑定不冲突）
        if hasattr(self.snapshot, "set_cold_recall_source") and hasattr(self.node_pool, "recall_cold_nodes_batch"):
            self.snapshot.set_cold_recall_source(self.node_pool.recall_cold_nodes_batch)
        self.snapshot.set_resonance_engine(self.resonance_engine)

        # 器官注册表（name → organ instance）
        self.organs = {}

        # 功能模块加载器（v9.5: 在 __init__ 中预置为 None，start() 后由 main() 赋值）
        self.function_loader = None

        # ===== 步骤4: 启动前置检查（P0-3） =====
        self._pre_check()

        # ===== 步骤5: 初始化所有器官（手动创建 + 插件化自动加载） =====
        self._init_organs()

        self._logger.info("核心模块初始化完成，依赖注入完成")

    # ========================================================================
    # P0-3: 启动前置检查
    # ========================================================================

    def _pre_check(self):
        """启动前置检查（P0-3）"""
        self._log(LogLevel.INFO, "执行启动前置检查...")
        issues = []

        # 1. 配置项合法性校验
        if config.PULSE.get("heartbeat_interval_seconds", 30) <= 0:
            issues.append("心跳间隔必须 > 0")
        if not config.SNAPSHOT.get("path", ""):
            issues.append("快照路径未配置")

        # 2. 关键目录存在性检查
        for dir_key, default_path in [
            ("snapshot", config.SNAPSHOT.get("path", "data/")),
        ]:
            dir_path = os.path.dirname(default_path) if default_path.endswith(".json") else default_path
            if dir_path and not os.path.exists(dir_path):
                try:
                    os.makedirs(dir_path, exist_ok=True)
                    self._log(LogLevel.INFO, f"[前置检查] 自动创建目录: {dir_path}")
                except Exception as e:
                    silent_exc(e, where="main.py::_pre_check.1106", level="debug")
                    issues.append(f"无法创建目录 {dir_path}: {e}")

        # 3. 核心模块实例非空校验
        if not self.pulse_core:
            issues.append("PulseCore 初始化失败")
        if not self.info_field:
            issues.append("InfoField 初始化失败")
        if not self.node_pool:
            issues.append("PulseNodePool 初始化失败")

        # 4. 可选依赖检测
        try:
            import cv2  # noqa: F401
            self._has_cv2 = True
        except ImportError:
            self._has_cv2 = False
            self._log(LogLevel.WARNING, "[前置检查] OpenCV 未安装，视觉皮层将使用文件元信息模式")

        try:
            import pyaudio  # noqa: F401
            self._has_pyaudio = True
        except ImportError:
            self._has_pyaudio = False
            self._log(LogLevel.WARNING, "[前置检查] pyaudio 未安装，音频设备检测将降级")

        # 5. 关键器官类可用性验证
        essential_organs = [
            ("心脏", "PulseHeart"),
            ("大脑皮层", "PulseCortex"),
            ("胃", "PulseStomach"),
            ("内在世界", "PulseInnerWorld"),
        ]
        for name, class_name in essential_organs:
            try:
                cls = globals().get(class_name)
                if cls is None:
                    issues.append(f"关键器官 {name}({class_name}) 未导入")
            except Exception as e:
                silent_exc(e, where="main.py::_pre_check.1144", level="debug")
                issues.append(f"关键器官 {name} 类检查失败: {e}")

        # 汇总结果
        fatal_issues = [i for i in issues if "失败" in i or "未导入" in i or "未配置" in i or "无法创建" in i]
        if fatal_issues:
            self._log(LogLevel.ERROR, f"发现 {len(fatal_issues)} 个致命问题:")
            for i in fatal_issues:
                self._log(LogLevel.ERROR, f"  - {i}")
            raise RuntimeError("前置检查失败，无法启动。请修复以上问题后重试。")
        elif issues:
            self._log(LogLevel.WARNING, f"发现 {len(issues)} 个警告:")
            for i in issues:
                self._log(LogLevel.WARNING, f"  - {i}")
            self._log(LogLevel.INFO, "继续启动...")
        else:
            self._log(LogLevel.INFO, "✅ 全部通过")

    # ========================================================================
    # P0-1: 通用器官创建方法
    # ========================================================================

    def create_organ(self, organ_class, name, **extra_deps):
        """公开器官创建契约（规则14：供声明式装配器/加载器调用）"""
        return self._create_organ(organ_class, name, **extra_deps)

    def _create_organ(self, organ_class, name, **extra_deps):
        """
        通用器官创建方法（P0-1）。
        
        自动注入 info_field + pulse_core，然后注入额外依赖，存入 organs 字典。

        ★第158批 _create_organ 退役（实测口径，2026-10-03）：本方法**不是**待退役的
          硬编码装配残留，而是**声明式装配路径的底层创建原语**，全仓唯一创建实现。
          证据：OrganAssembler.assemble()（nucleus/organ_assembler.py:420）与
          OrganLoader（nucleus/organ_loader.py:194）均经 framework.create_organ()
          转发至本方法；实测 56/56 声明器官经此创建成功。
          因此「退役」的真实对象不是本方法，而是 legacy 硬编码段
          _init_organs_legacy()（区间以 tools/ci/check_legacy_assembly_gate.py 自报为准）——在 FEATURE
          ['use_declarative_assembly']=True（config.py:1839）下已不执行。
          保留本方法为声明式唯一创建原语；legacy 段的停用标注见其 def 处。
        """
        organ = organ_class(name)
        organ.set_info_field(self.info_field)
        organ.set_pulse_core(self.pulse_core)
        for attr_name, value in extra_deps.items():
            setter = getattr(organ, f"set_{attr_name}", None)
            if setter:
                setter(value)
        self.organs[name] = organ
        # ★493.81 刀1（K1a 真重建）：登记创建 spec（class + extra_deps），
        #   供 `restart_organ()` 用**同一套依赖**重建；否则重建出来的实例会缺
        #   refiner/memory 等注入依赖，等于造了个瘸腿器官（比不重建更糟）。
        try:
            _specs = getattr(self, "_organ_specs", None)
            if _specs is None:
                _specs = {}
                self._organ_specs = _specs
            _specs[str(name)] = (organ_class, dict(extra_deps))
        except Exception as _e_spec:  # noqa: BLE001
            silent_exc(_e_spec, where="main.py::_create_organ.organ_spec",
                       level="debug")
        return organ

    # ========================================================================
    # 器官初始化
    # ========================================================================

    def _init_organs(self):
        """初始化所有器官（P3-2阶段3：默认硬编码，可用 FEATURE 开关切换声明式装配）"""
        FEATURE = self.config.FEATURE
        # ★一期（硬件自适应）：硬件 tier 驱动器官降级（开关默认 False，保守灰度）
        # 装配前独立探测硬件 tier，低配环境自动关闭非核心器官，实现「低配保命、高配全开」。
        if FEATURE.get("use_hardware_tier_degradation", False):
            try:
                from nucleus.hardware_probe import (
                    compute_degraded_feature,
                    detect_hardware_tier,
                )
                _hw = detect_hardware_tier()
                _tier = _hw.get("tier", "high")
                _degraded = compute_degraded_feature(FEATURE, _tier)
                # ★PHASE14-闭环修复：原实现只在「发生降级」时打日志，tier=high
                #   （不降级）时完全无痕——内部协作者无法从日志确认家底到底被判成哪一档，
                #   闭环无从验证。改为无论是否降级都留痕（启动期仅 1 次，无 IO 压力）。
                self._log(LogLevel.INFO,
                          f"硬件 tier 评估: tier={_tier} (评分={_hw.get('score')} "
                          f"核心={_hw.get('cores')} 内存={_hw.get('memory_gb')}GB "
                          f"GPU={'有' if _hw.get('has_gpu') else '无'}) "
                          f"→ {'全功能装配' if _degraded == FEATURE else '按档降级装配'}")
                if _degraded != FEATURE:
                    # 有降级发生：用降级后的 FEATURE 替换本次装配使用的配置视图
                    self._log(LogLevel.INFO,
                              f"硬件 tier 降级生效: tier={_tier} (核心={_hw.get('cores')} 内存={_hw.get('memory_gb')}GB GPU={'有' if _hw.get('has_gpu') else '无'})，"
                              f"已关闭非核心器官")
                    # 临时替换 self.config.FEATURE 为降级视图（仅影响本次装配）
                    _orig_feature = self.config.FEATURE
                    self.config.FEATURE = _degraded
                    try:
                        self._init_organs_with_feature()
                    finally:
                        self.config.FEATURE = _orig_feature
                    return
            except Exception as _e:
                self._log(LogLevel.WARNING, f"硬件 tier 降级评估失败，回退全量装配: {_e}")

        # ★v9.5打通硬件断链：深度探测结果喂给并行调度器（硬件自适应并行/异步）
        try:
            from nucleus.hardware_probe import detect_hardware_tier
            _hw = detect_hardware_tier()
            _deep = _hw.get("deep", {}) or {}
            from nucleus.parallel_scheduler import get_parallel_scheduler
            get_parallel_scheduler().update_hardware_capability(
                tier=_hw.get("tier"),
                cores=_hw.get("cores"),
                physical_cores=_deep.get("physical_cores"),
                memory_usage_pct=_deep.get("mem_usage_pct"),
                gpu=_deep.get("gpu"),
            )
            _gpu_desc = _deep.get("gpu", {}).get("model", "无")
            _gpu_mem = _deep.get("gpu", {}).get("memory_free_mb", 0)
            self._log(LogLevel.INFO,
                      f"硬件深度自适应: 物理核{_deep.get('physical_cores')} "
                      f"内存余量{_deep.get('mem_available_gb')}GB "
                      f"GPU={_gpu_desc}空闲显存{_gpu_mem}MB")
        except Exception as _e:
            self._log(LogLevel.DEBUG, f"硬件深度自适应注入跳过: {_e}")

        # ★G2（v9.5-GPU共享内存利用）：GPUCore 精确探测 GPU 计算资源并进后台日志。
        # torch 真探测（显存/算力/共享内存口径），供并行调度器与未来向量计算使用。
        try:
            from nucleus.GPUCore import get_gpu_core
            # ★353刀2：原为 `probe_gpu(force=True)` —— 首跑 `_gpu_info is None`，
            #   缓存分支本就不命中，force 在此处是**冗余**的，却让
            #   `GPU_PROBE_ENABLED` 对启动路径完全失效（开关形同虚设）。
            #   改回默认参数后：开关关闭 ⇒ 不探测、不加载 GPU 栈；开启 ⇒ 行为同前。
            _gpu_info = get_gpu_core().probe_gpu()
            if _gpu_info.get("probed") is False:
                self._log(LogLevel.INFO,
                          "[353GPU] 探测=skipped reason=GPU_PROBE_ENABLED=False 未探测，"
                          "启动不加载 GPU 栈（预期回收约 3.68GB）")
            elif _gpu_info.get("available"):
                self._log(LogLevel.INFO,
                          f"GPU计算加速: {_gpu_info.get('model')} "
                          f"算力{_gpu_info.get('compute_cap')} "
                          f"显存{_gpu_info.get('vram_total_mb')}MB/"
                          f"空闲{_gpu_info.get('vram_free_mb')}MB/"
                          f"占用{_gpu_info.get('vram_used_pct')}% "
                          f"torch={_gpu_info.get('torch_version')}"
                          + (f" 共享内存参考{_gpu_info.get('shared_hint_mb')}MB"
                             if _gpu_info.get('shared_hint_mb') else ""))
                # ★PHASE14：GPU 能力自检说明。
                #   内部协作者实测困惑：「日志说有 GPU，任务管理器却纹丝不动」。
                #   真相是框架当前的向量检索热点规模太小（意图匹配 4 维 × 数十条），
                #   送进 GPU 反而被 PCIe 传输 + kernel launch 固定开销拖垮（预计慢 20~100 倍）。
                #   所以「不用 GPU」是正确行为，不该静默——这里显式说明触发条件，
                #   免得每次都被当成 bug 重新排查一遍。
                try:
                    import config as _gcfg
                    _gs = getattr(_gcfg, "GPU_VECTOR_SEARCH", {}) or {}
                    self._log(
                        LogLevel.INFO,
                        f"GPU向量检索: 能力已就绪，达阈值时自动启用"
                        f"（需候选≥{_gs.get('min_candidates', 2000)}条 且 "
                        f"维度≥{_gs.get('min_dim', 64)}维）；"
                        f"当前业务热点规模远小于此，走 CPU/Cython 属预期行为。"
                        f"若需实测显卡加速效果，运行 python verify_gpu_bench.py"
                        + ("" if _gs.get("enabled", True) else "（当前已在 config 中关闭）"))
                except Exception as _se:
                    silent_exc(_se, "main.py:908", level="debug")
            else:
                self._log(LogLevel.DEBUG, "GPU计算加速不可用（torch探测），回退CPU")
        except Exception as _e:
            self._log(LogLevel.DEBUG, f"GPU计算加速探测跳过: {_e}")

        # ★PHASE14：Cython 扩展加载状态自检（内部协作者已点头）。
        #   此前各模块自己 try/except 静默回退，性能差 3 倍却无提示——
        #   连我都曾据沙箱日志误判为"未编译"。现在启动即明确告知，
        #   并区分「开关关闭」与「真的没编译」两种完全不同的情况。
        #   放在装配前：此时 import 成功会进 sys.modules，后续使用零额外开销。
        try:
            from nucleus.cython_status import (
                format_cython_report,
                probe_cython_extensions,
            )
            _cy = probe_cython_extensions(do_import=True)
            _cy_report = format_cython_report(_cy)
            self._log(LogLevel.INFO
                      if _cy["all_loaded"] else LogLevel.WARNING, _cy_report)
        except Exception as _e:
            self._log(LogLevel.DEBUG, f"Cython扩展自检跳过: {_e}")

        self._init_organs_with_feature()

        # ===== ★主线第17批 T5/P2-63：EventTap 旁路监听器初始化 =====
        #   所有器官装配完成后初始化；失败只记 WARNING，不影响框架启动。
        self._init_event_tap()

        # ===== ★主线第18批 T4/P0：自我认知引擎初始化（PHASE18 阶段一）=====
        #   位置同 EventTap：器官装配完成后；失败只记 WARNING，不影响启动。
        #   注意：只注册分析器，不触发分析（避免拖慢启动）。
        self._init_self_awareness()

        # ===== ★405刀3：共同决策发射通道注入 =====
        #   402 刀1 查明：`consent.propose` / `consent.decide` 有精确订阅
        #   （`PulseConsent.get_resonance_conditions` 明写承接）却**全库零发射**
        #   ⇒ 共同决策器官永久空转。本方法把「补丁入队 = 提议」
        #   「补丁审批 = 决策」接上；PatchManager 侧只认一个可注入的发射器，
        #   不注入则一条不发（默认零行为变化）。
        self._wire_consent_channel()

        # ===== R4阶段二：存续编排器接入主链路 =====
        # 在所有器官装配完成后，统一装配 SurvivalOrchestrator（兼容 legacy/declarative 双路径）。
        self._wire_survival_orchestrator()

    def _init_event_tap(self):
        """★主线第17批 T5/P2-63：初始化 EventTap 旁路监听器。

        最小侵入：仅在器官装配完成后触发单例创建与订阅（`**` 全部事件），
        初始化失败只记 WARNING，绝不影响框架启动。
        """
        try:
            from nucleus.events.EventTap import get_event_tap
            _tap = get_event_tap()
            if _tap is not None and _tap.started:
                self._log(LogLevel.INFO,
                          "[EventTap] 旁路监听器已启动，订阅 ** 全部事件")
            else:
                self._log(LogLevel.WARNING,
                          "[EventTap] 旁路监听器未订阅（可能被开关或异常影响）")
        except Exception as _e:
            self._log(LogLevel.WARNING,
                      f"[EventTap] 旁路监听器初始化失败（不影响启动）: "
                      f"{type(_e).__name__}: {_e}")

    def _init_self_awareness(self):
        """★主线第18批 T4/P0：初始化自我认知引擎（PHASE18 阶段一核心）。

        最小入侵：创建单例并注册两个**静态**分析器（产出-消费配对 / 虚假闭环检测），
        **不自动触发全量分析**（ast 全项目扫描约 4 秒，启动期不宜阻塞）。
        ★308 批起例外一处：全局认知刷新器做一次**首帧**刷新（三源均为内存 getter，
        毫秒级），否则「启动后即 fresh」不成立。
        函数内导入以规避 main.py 存量 E402；初始化失败只记 WARNING。
        """
        try:
            from nucleus.self_awareness import get_self_awareness_engine
            from nucleus.self_awareness.FakeLoopDetector import analyze_fake_loops
            from nucleus.self_awareness.ProductionConsumptionMatcher import (
                analyze_production_consumption,
            )

            _engine = get_self_awareness_engine()
            _engine.register_analyzer(
                "production_consumption", analyze_production_consumption,
                "production_consumption", replace=True)
            _engine.register_analyzer(
                "fake_loops", analyze_fake_loops, "fake_loops", replace=True)
            # ★主线第19批 T3/T4：整合现有分析模块（"整合而非替代"）
            #   注意：分析器签名是 (engine)->dict，而 integrate_* 是绑定方法
            #   ()->dict，故用 lambda 适配；两个开关分别控制，关闭即空 dict。
            _engine.register_analyzer(
                "log_analyzer", lambda _e: _e.integrate_log_analyzer(),
                "runtime_health", replace=True)
            _engine.register_analyzer(
                "code_review", lambda _e: _e.integrate_code_review(),
                "code_health", replace=True)
            # ★主线第36批 T1：补齐两维分析器注册（阶段二已实现但**未接线**）。
            #   ★主线第77批摸底更正：该缺口已于下方接线完成
            #     （call_graph / knowledge_quality 两个 register_analyzer），
            #     「未接线」表述已过期；保留原文仅作历史追溯，
            #     后续摸底勿据此判定为未落地。
            #   跨文件调用图（第21批）/ 知识质量（第23批）此前**只**由手动脚本
            #   tools/run_self_awareness_analysis.py 注册 → 引擎在框架内缺这两维
            #   （端到端实测 profile.call_graph_health / knowledge_health 为空）。
            #   注册本身**零开销**（不触发扫描），执行仍完全由 run_all_analyses 决定，
            #   故不影响启动耗时与主对话流程。
            _engine.register_analyzer(
                "call_graph", lambda _e: _e.integrate_call_graph(),
                "call_graph_health", replace=True)
            _engine.register_analyzer(
                "knowledge_quality", lambda _e: _e.integrate_knowledge_quality(),
                "knowledge_health", replace=True)
            # ★主线第38批 T2（P2-214）：evolution_health 维度接线。
            #   设计 6 维中该维**此前无任何分析器 → 端到端恒空**（第36批 T1 缺口表征）；
            #   本批接入 SafeEvolutionExecutor 的**只读**统计（不触发 verify/rollback）。
            #   注册本身零开销，执行仍由 run_all_analyses 决定。
            # _m38_t2_wired
            _engine.register_analyzer(
                "evolution_health", lambda _e: _e.integrate_evolution_health(),
                "evolution_health", replace=True)
            # ★第295批刀4：补注册 event_tap → runtime_events 维度。
            #   根因（294批刀3.2查明）：生产装配此前缺此注册，runtime_events 恒空，
            #   报告误报「EventTap未启用或统计为空」（EventTap 本身已正确启动）。
            #   注册零开销，执行仍由 run_all_analyses 决定（开关 ENABLE_EVENT_TAP_INTEGRATION）。
            _engine.register_analyzer(
                "event_tap", lambda _e: _e.integrate_event_tap(),
                "runtime_events", replace=True)
            # ★443刀2：PHASE18 第 7/8 维（性能基线 / 数据一致性）。
            #   设计 12 维、生产此前只注册 10 个分析器，这两维**只有设计没有分析器**
            #   （端到端恒空）。适配器本体在引擎里（integrate_perf_baseline /
            #   integrate_data_consistency），这里只做注册 —— 注册零开销，
            #   执行仍完全由 run_all_analyses / 每日 03:00 调度决定。
            _engine.register_analyzer(
                "perf_baseline", lambda _e: _e.integrate_perf_baseline(),
                "perf_baseline", replace=True)
            _engine.register_analyzer(
                "data_consistency", lambda _e: _e.integrate_data_consistency(),
                "data_consistency", replace=True)
            # ★第308批 刀1：全局认知点亮（307 批刷新器已就绪但**无生产调用方**
            #   ⇒ 生产 get_global_awareness() 恒 not_refreshed）。三步：
            #   ① 注入活体器官表 —— 传 dict **引用**（不是拷贝）：本函数位于
            #      self._init_organs() 内、装配已完成，此处填好的表后续仍可增补；
            #   ② 注册分析器，让 run_all_analyses 每轮续刷新鲜度；
            #   ③ **首帧立即刷一次** —— 否则要等首轮全量分析（AST 约 4s）才 fresh，
            #      「启动后即 fresh」这条验收不可能成立。三源 getter 均为内存读，
            #      毫秒级；失败只记 WARNING / 落 gaps，不影响启动。
            from nucleus.self_awareness.SelfAwarenessEngine import (
                set_awareness_organs,
            )
            set_awareness_organs(self.organs)
            _engine.register_analyzer(
                "global_awareness", lambda _e: _e.integrate_global_awareness(),
                "global_awareness", replace=True)
            _ga_first = _engine.integrate_global_awareness(organs=self.organs)
            self._log(
                LogLevel.INFO,
                f"[SelfAwareness] 全局认知首帧点亮: status={_ga_first.get('status')}"
                f" gaps={_ga_first.get('gaps', [])}")
            self._log(LogLevel.INFO, "[SelfAwareness] 自我认知引擎已初始化")
            # ★主线第37批 T1（P2-210）：启动每日低频调度（让引擎真正"跑起来"）
            #   函数内导入以规避 main.py 存量 E402；
            #   daemon 线程随进程退出（os._exit 跳过 atexit），无需显式清理；
            #   失败只记 WARNING，不影响框架启动。
            # _m37_t1_scheduler_wired
            try:
                from nucleus.self_awareness.DailyScheduler import start_daily_schedule
                _sched_ok = start_daily_schedule()
                # ★493.103 刀1（G-23/25）：补 _cfg 局部别名。
                #   493.90 刀3 在本 try 块内 :1502/:1546 用了 getattr(_cfg,...)，
                #   但 _cfg 从未定义 → 启动抛 NameError → 每日调度装配中途断。
                #   顶层 main.py:251 已有 import config；此处局部别名补上即可，
                #   不改任何判据/开关名/默认值（默认 False 是既有安全语义）。
                import config as _cfg
                # ★493.89 刀7（补 493.88 偏差10）：**把 scheduler 注入 PulseHeart**。
                #   493.88 刀12 已在 `PulseHeart.on_pulse` 的 BEAT 分支写好
                #   `trigger_tick_hooks(reason=HeartEvent.BEAT)`，但那里用
                #   `getattr(self, "_m49387_daily_scheduler", None)` 拿不到东西
                #   —— **PulseHeart 从来没有这个属性，接线了但没通电**。
                #   这里在心跳**已经启动之后**（本段在器官装配完成后）注入，
                #   不中途换 scheduler；注入失败只记 debug，绝不影响启动。
                if _sched_ok:
                    try:
                        from nucleus.self_awareness.DailyScheduler import (
                            get_daily_scheduler as _m49389_get_sched)
                        _m49389_sched = _m49389_get_sched()
                        # ★493.91 刀6（补 493.89 偏差8）：器官名「心脏」改**按类型查找**。
                        #   背景：`.get("心脏")` 在器官改名（i18n/重命名）后会**静默失效**
                        #   （getattr 保护不崩，但调度器永远不注入）。
                        #   开关 `ENABLE_M49391_ORGAN_LOOKUP_BY_TYPE=False`（默认）⇒ 逐字走旧逻辑；
                        #   True ⇒ 先遍历 organs 找 `isinstance(v, PulseHeart)`，
                        #   **未命中仍回退字符串「心脏」**（红线：不得删回退）。
                        _m49391_organs = getattr(self, "organs", None) or {}
                        _m49389_heart = None
                        _m49391_how = "name"
                        if bool(getattr(_cfg, "ENABLE_M49391_ORGAN_LOOKUP_BY_TYPE",
                                        False)):
                            try:
                                from organs.body.PulseHeart import PulseHeart as _PH91
                                for _nm91, _ob91 in _m49391_organs.items():
                                    if isinstance(_ob91, _PH91):
                                        _m49389_heart = _ob91
                                        _m49391_how = f"type({_nm91})"
                                        break
                            except Exception as _m49391_te:  # noqa: BLE001
                                silent_exc(
                                    _m49391_te,
                                    where="main.py::organ_lookup_by_type",
                                    level="debug")
                            if _m49389_heart is None:
                                _m49391_how = "fallback_name"
                        if _m49389_heart is None:
                            _m49389_heart = _m49391_organs.get("心脏")
                        # 节流日志（只在 type 路径或回退时打一条，避免每次启动刷屏）
                        if _m49391_how != "name":
                            self._log(
                                LogLevel.INFO,
                                f"[493.91 刀6] heart 查找={_m49391_how} "
                                f"命中={_m49389_heart is not None}")
                        if _m49389_heart is not None and _m49389_sched is not None:
                            setattr(_m49389_heart, "_m49387_daily_scheduler",
                                    _m49389_sched)
                            self._log(
                                LogLevel.INFO,
                                "[493.89 刀7] DailyScheduler 已注入 PulseHeart"
                                "（BEAT → trigger_tick_hooks 通电；"
                                "M49388_HB_TICK_HOOK 可一键关）")
                    except Exception as _m49389_e:  # noqa: BLE001
                        silent_exc(
                            _m49389_e,
                            where="main.py::PulseFramework.daily_schedule.inject_heart",
                            level="debug")
                # ★493.90 刀3（P2，补 493.88 偏差7）：**E3 `creative_loop.tick` 挂 DailyScheduler**。
                #   493.88 刀5 写了 `tick()`（docstring 明说「供 add_tick_hook 挂载」），
                #   但装配处**从没挂** ⇒ 全仓零外部调用点，偏差7。
                #   红线：**不硬造 generator**（tick 的 `_generator` 是可选回调，
                #   未提供时返回 `{generated:0, reason:"no_generator"}` 是**设计如此**）；
                #   本刀只做「挂载 + 可观测」，永不在 tick 里调 LLM。
                if _sched_ok and getattr(
                        _cfg, "ENABLE_M49390_CREATIVE_LOOP_HOOK", False):
                    try:
                        from nucleus.self_awareness.DailyScheduler import (
                            get_daily_scheduler as _m49390_get_sched)
                        import time as _m49390_t
                        _m49390_sched2 = _m49390_get_sched()
                        _m49390_state = {"last_run": 0.0}

                        def _m49390_creative_tick() -> None:
                            """★493.90 刀3：节拍闭包（异常全包，绝不影响其他钩子）。"""
                            try:
                                from nucleus.reasoning import creative_loop as _cl
                                _r = _cl.tick(
                                    _now=_m49390_t.time(),
                                    _last_run=_m49390_state.get("last_run") or 0.0,
                                    _last_user_ts=None,
                                    _startup_ts=None,
                                    _today_count=0,
                                    _generator=None,   # 红线：不硬造
                                )
                                if int((_r or {}).get("generated") or 0) > 0:
                                    _m49390_state["last_run"] = _m49390_t.time()
                                if str((_r or {}).get("reason") or "") not in (
                                        "disabled", "interval", "no_generator",
                                        "user_active", "daily_cap",
                                        "startup_grace"):
                                    self._log(
                                        LogLevel.DEBUG,
                                        f"[493.90 刀3] creative tick: {_r}")
                            except Exception as _m49390_e3:  # noqa: BLE001
                                silent_exc(
                                    _m49390_e3,
                                    where="main.py::m49390_creative_tick",
                                    level="debug")

                        if _m49390_sched2 is not None:
                            # 同名重复注册会替换（幂等，见 add_tick_hook 文档）
                            _m49390_sched2.add_tick_hook(
                                "m49390_creative_loop", _m49390_creative_tick)
                            self._log(
                                LogLevel.INFO,
                                "[493.90 刀3] creative_loop.tick 已挂 DailyScheduler"
                                "（ENABLE_M49390_CREATIVE_LOOP_HOOK=True；"
                                "generator 未接 ⇒ 只观测不生成）")
                    except Exception as _m49390_e3w:  # noqa: BLE001
                        silent_exc(
                            _m49390_e3w,
                            where="main.py::PulseFramework.daily_schedule.creative_hook",
                            level="debug")

                # ★210批 刀1：对照拍件生产注册（第200批仅建函数未接线；挂入 DailyScheduler 每日调度点）。
                #   复用本 try 的 except，不新增静默 handler（cw2 门禁友好）。
                from tools.lfi_self_awareness_compare import register_with_daily_schedule
                register_with_daily_schedule()
                # ★第262批 刀1②：丙-2先行 —— 把 InfoField 死数据/幽灵监听审计挂入每日调度
                from nucleus.field.InfoField import register_infofield_dead_events_schedule
                register_infofield_dead_events_schedule()
                # ★402刀3：零发射器官审计此前是"生产零消费"的孤儿模块（全仓仅 3 处
                #   测试引用）⇒ 接线进同一个每日 03:00 调度点，落 organ_emits_YYYYMMDD.json。
                from nucleus.cognitive.organ_emits import register_organ_emits_schedule
                register_organ_emits_schedule()
                # ★404刀1：L4 因果强度判定——与 organ_emits 同一 03:00 挂点，
                #   落 data/monitor/causal_strength_YYYYMMDD.json（频次/条件概率/时间衰减）。
                from utils.causal_chain import register_causal_strength_schedule
                register_causal_strength_schedule()
                # ★493.34 刀4：self_index / effects_cards / intent_map 每日重建。
                #   此前三份文件不落盘 / 从不重建 → 验收要求「generated_at 都是当天」。
                #   挂进同一每日调度点，每日至少重建一次（run_daily_rebuild 无参签名）。
                from tools.daily_rebuild import register_daily_rebuild_schedule
                register_daily_rebuild_schedule()
                # ★493.105 刀3（G-35）：effect_verify 对账补记挂进同一每日调度点。
                #   修复 applied 但 verdicts 缺记录的欠账（reprobe_verdict +
                #   runtime_verify_result 真实信号，446 严格口径，不伪造通过）；
                #   开关 M493105_EFFECT_VERIFY_RECONCILE=False ⇒ 零行为（不挂钩子）。
                from nucleus.evolution.effect_verify_health import (
                    register_effect_verify_reconcile_schedule as _493105_reg_ev,
                )
                _493105_reg_ev()
                # ★409刀2：假设对账——同一 03:00 挂点。刀1 只让假设"写下判据"，
                #   写下 ≠ 验过；对账让到期假设真的出结论（confirmed/refuted/unknown）
                #   并写回账本。判据探针（刀3）未装时一律落 unknown，不硬判。
                from nucleus.evolution.hypothesis_reconciler import (
                    register_hypothesis_reconciler as _409_reg_reconcile,
                )
                _409_reg_reconcile()
                # ★409刀3：把三条具体判据（复发/效果/复用）的探针装上。
                #   不装的话对账会全程落 no_probe 的 unknown（机制通但永远判不出结论）。
                from nucleus.evolution.hypothesis_probes import (
                    install as _409_install_probes,
                )
                _409_install_probes()
                # ★第295批 刀2/刀3：行动面通电——派单路径 + 执行结果回写。
                #   注入 framework（供派单拿 code_sandbox 器官）+ 挂每日钩子（单批上限 1 条）。
                from nucleus.evolution.patch_execution_dispatch import (
                    register_with_daily_schedule as _295_reg_dispatch,
                )
                from nucleus.evolution.patch_execution_dispatch import (
                    set_dispatch_framework as _295_set_fw,
                )
                _295_set_fw(self)
                _295_reg_dispatch()
                # ★324批刀1：图重建独立节拍——此前图只在**每日 03:00** 全量分析里落盘，
                #   重启后要等次日 ⇒ 活体长期消费旧图（323 刀6 的 V1 FAIL 即此）。
                from nucleus.self_awareness.SelfAwarenessEngine import (
                    register_graph_rebuild_tick as _324_reg_graph,
                )
                _324_graph_hook = _324_reg_graph()
                self._log(LogLevel.INFO,
                          f"[SelfAwareness] 图重建节拍钩子={_324_graph_hook or '未注册'}")
                self._log(LogLevel.INFO,
                          f"[SelfAwareness] 每日调度"
                          f"{'已启动' if _sched_ok else '未启动（开关关闭或已在运行）'}")
            except Exception as _se:
                self._log(LogLevel.WARNING,
                          f"[SelfAwareness] 每日调度启动失败（不影响启动）: "
                          f"{type(_se).__name__}: {_se}")
        except Exception as _e:
            self._log(LogLevel.WARNING,
                      f"[SelfAwareness] 自我认知引擎初始化失败（不影响启动）: "
                      f"{type(_e).__name__}: {_e}")

    def _wire_consent_channel(self):
        """★405刀3：给 PatchManager 注入共同决策脉冲发射器。

        为什么需要它：`consent.propose` / `consent.decide` 是 402 刀1 查出的
        19 条契约断裂里唯一"根因已定位"的两条 —— `PulseConsent` 订了、全库
        没人发。审批流程就是它们的正主：补丁入队是"重大变更提议"，人工审批
        是这条提议的"决定"。

        为什么走注入而不是让 PatchManager 直接找器官：
          PatchManager 在 `nucleus/reasoning/` 下，不持有 pulse_core / info_field
          （全库 grep `pulse_core` = 0）。硬接会形成 reasoning → organs 的反向
          依赖；注入把方向掰回来（装配层 → reasoning）。

        发射口径：`source_organ="补丁管理器"`（**不**用"共同决策"）——
        用器官名会与 `PulseConsent` 自己的 `organ_name` 撞上，形成自环
        （自己提的议自己决），proposal_count 会翻倍。

        失败只记 WARNING：脉冲是观测与协同手段，审批才是安全关键路径。
        """
        try:
            from nucleus.reasoning.PatchManager import set_consent_emitter
        except Exception as _im:
            silent_exc(_im, where="main::_wire_consent_channel/import",
                       level="warning")
            self._log(LogLevel.WARNING,
                      f"[405刀3] 共同决策通道注入跳过（导入失败）: "
                      f"{type(_im).__name__}: {_im}")
            return
        _pc = getattr(self, "pulse_core", None)
        _if = getattr(self, "info_field", None)
        if _pc is None or _if is None:
            self._log(LogLevel.WARNING,
                      "[405刀3] 共同决策通道未注入：pulse_core / info_field 缺失")
            return

        def _emit(_event_type: str, _payload: dict, _priority: int = 5):
            """构造并按信息场发布一条共同决策脉冲。"""
            _pulse = _pc.emit(
                source_organ="补丁管理器",
                event_type=_event_type,
                payload=_payload,
                priority=int(_priority),
                layer="L3",          # 补丁审批属后台自主层
            )
            _if.publish(_pulse)
            return _pulse

        try:
            set_consent_emitter(_emit)
            self._log(LogLevel.INFO,
                      "[405刀3] 共同决策发射通道已注入（consent.propose / "
                      "consent.decide 由此发射）")
        except Exception as _e:
            silent_exc(_e, where="main::_wire_consent_channel", level="warning")
            self._log(LogLevel.WARNING,
                      f"[405刀3] 共同决策通道注入失败（不影响启动）: "
                      f"{type(_e).__name__}: {_e}")

    def _wire_survival_orchestrator(self):
        """★R4阶段二：装配存续编排器（任务#40）。

        职责：创建单例编排器 → 注入存续状态提供函数 → 注册五层次代表器官。
        心跳驱动在 PulseHeart._trigger_heartbeat 中调用 orchestrator.on_heartbeat(beat_count)。

        五层次映射（定稿）：
            生命层     → self.self_awareness   (PulseSelfAwareness)
            协调层     → self.controller       (PulseController)
            智慧层     → self.legs             (PulseLegs)
            创造层     → self.code_learner     (PulseCodeLearner)
            精神层     → self.spirit_constitution (PulseSpiritConstitution)

        原则：最小侵入。总开关 config.FEATURE["survival_orchestrator_enabled"] 默认 False（灰度控制），
        关闭时仅装配单例但不执行任何动作，零行为改变。
        """
        try:
            from nucleus.SurvivalOrchestrator import get_survival_orchestrator

            orchestrator = get_survival_orchestrator()

            # 注入存续状态提供函数（读 get_existential_state）
            _awareness = getattr(self, "self_awareness", None)
            if _awareness is not None and hasattr(_awareness, "get_existential_state"):
                orchestrator.set_existential_provider(_awareness.get_existential_state)

            # 注册五层次代表器官（存在且实现钩子才注册，缺失则跳过不影响其它层）
            _layer_map = {
                "life": getattr(self, "self_awareness", None),
                "coordination": getattr(self, "controller", None),
                "wisdom": getattr(self, "legs", None),
                "creation": getattr(self, "code_learner", None),
                "spirit": getattr(self, "spirit_constitution", None),
            }
            _registered = 0
            for _layer, _organ in _layer_map.items():
                if _organ is not None and hasattr(_organ, "on_survival_low") \
                        and hasattr(_organ, "on_survival_high"):
                    orchestrator.register_layer(_layer, _organ)
                    _registered += 1

            self.survival_orchestrator = orchestrator
            # ★R4阶段二治理：开关唯一真源 = config.FEATURE["survival_orchestrator_enabled"]
            _enabled = bool(self.config.FEATURE.get("survival_orchestrator_enabled", False))

            # 注入到心脏，驱动心跳检测（每5拍检测一次）
            _heart = getattr(self, "heart", None)
            if _heart is not None and hasattr(_heart, "set_survival_orchestrator"):
                _heart.set_survival_orchestrator(orchestrator)

            self._log(LogLevel.INFO,
                      f"[R4阶段二] 存续编排器已装配：注册{_registered}/5个层次代表器官，"
                      f"总开关={'开启' if _enabled else '关闭（灰度，默认False，热重载可切换）'}")
        except Exception as _e:
            # 编排器装配失败不影响框架主流程（降级为「不启用编排器」）
            self.survival_orchestrator = None
            self._log(LogLevel.WARNING, f"[R4阶段二] 存续编排器装配失败，已跳过: {_e}")

    def _init_organs_with_feature(self):
        """实际执行器官装配（legacy 或声明式，受当前 self.config.FEATURE 控制）。"""
        FEATURE = self.config.FEATURE
        # ★P3-2阶段3：声明式装配开关（默认关闭走回退路径，一键回退）
        _asm_mode = "声明式" if FEATURE.get("use_declarative_assembly", False) else "legacy"
        self._log(LogLevel.INFO, f"器官装配模式: {_asm_mode}")
        if FEATURE.get("use_declarative_assembly", False):
            self._init_organs_declarative()
        else:
            self._init_organs_legacy()
        # 装配完成后台日志（供日志巡检确认路径与器官规模）
        self._log(LogLevel.INFO,
                  f"器官装配完成: {len(self.organs)} 器官（{_asm_mode}装配）")

        # ★第158批第6刀（T-QICA声明-1 + N-6★）：装配具名差集自检
        # 口径：声明集 = ORGAN_META 扫描（基线，统一定为器官计数基准）；装配集 = self.organs 实际实例。
        # 具名差集 = 装配集 − 声明集；应全部属于 FRAMEWORK_QUASI_ORGANS（如 QICA，
        # 框架组件以 _create_organ 实例化纳管，预期偏差），否则为「未声明却装配」真缺陷。
        try:
            from nucleus.organ_assembler import OrganAssembler
            from nucleus.organ_loader import OrganLoader
            _metas = OrganLoader(self).scan_organs_directory()
            _asm = OrganAssembler(_metas)
            _diff = _asm.diff_declared_vs_instantiated(set(self.organs.keys()))
            # ★396刀2 ③：器官数三口径归一 —— 把 validate() 结果钉成**全局唯一**器官数来源。
            #   为什么钉在这里：本段两个装配分支（declarative / legacy 回退）**都会走**，
            #   而 legacy 分支不调 validate ⇒ 只放 _init_organs_declarative 会让回退模式下
            #   快照只能报 unknown。此处 _metas 已在手，validate() 只是图遍历（微秒级）。
            #   消费方：PulseMetricsCollector._m396_declared_organ_count()。
            try:
                from nucleus.organ_assembler import set_last_validate_report
                set_last_validate_report(_asm.validate())
            except Exception as _ve396:
                silent_exc(_ve396, "main.py:1336 396器官数归一登记", level="warning")
            self._log(LogLevel.INFO,
                      f"[装配具名差集] 声明基线(ORGAN_META)={_diff['declared_count']} "
                      f"装配={_diff['instantiated_count']} "
                      f"差集={_diff['named_diff']} "
                      f"框架准器官={_diff['quasi_organ_extra']} "
                      f"未声明异常={_diff['undeclared_instantiated']}")
            # ★169批 C-7（P0）：装配回路通电可观测口径 —— sensor 实例数必须为 1。
            #   Sensor 有真实设备探测副作用，重复建实例会泄漏句柄，故显式自检。
            _sensor_n = 1 if hasattr(self, "sensor") else 0
            _diff["sensor_instances"] = _sensor_n
            self._log(LogLevel.INFO,
                      f"[装配具名差集] sensor 实例数={_sensor_n}"
                      f"（应为 1；0=未装配，>1=重复装配泄漏句柄）")
            if _sensor_n != 1:
                self._log(LogLevel.WARNING,
                          f"[装配具名差集] sensor 实例数异常({_sensor_n})，"
                          f"应为 1：0=未装配 / >1=重复装配")
            if _diff["undeclared_instantiated"]:
                self._log(LogLevel.WARNING,
                          f"[装配具名差集] 发现未声明却实例化的器官"
                          f"（需补 ORGAN_META 或归入 FRAMEWORK_QUASI_ORGANS）: "
                          f"{_diff['undeclared_instantiated']}")
        except Exception as _de:
            silent_exc(_de, "main.py:1156 装配具名差集自检", level="warning")

    def _init_organs_declarative(self):
        """
        ★P3-2阶段3：声明式装配（实验性）。

        由 FEATURE['use_declarative_assembly']=True 开启，读 ORGAN_META 依赖声明，
        用 OrganAssembler 做拓扑排序装配，替代硬编码 _create_organ。

        与 legacy 的差异：
          - 器官创建顺序由「硬依赖拓扑排序」决定，而非代码书写顺序；
          - 前向引用/环依赖通过 post_wiring 晚绑定统一回填；
          - 新增器官只需「放入 organs/ + 声明 ORGAN_META」即可被装配。
        """
        from nucleus.organ_assembler import OrganAssembler
        from nucleus.reasoning.EvolutionSandbox import get_evolution_sandbox
        from nucleus.reasoning.ReasoningWorkerPool import get_reasoning_pool

        # ===== Phase 0: 装配前组件（原在硬编码装配中内联创建） =====
        # ★169批 C-7（P0）：守卫式复用（与 legacy 段对称，见该处说明）
        if not hasattr(self, "sensor"):
            from somatics.sensor import Sensor
            self.sensor = Sensor()
        from organs.brain.PulseExpression import PulseExpression
        self.expression = PulseExpression()
        # QICA 作为组件创建（位于 nucleus/qica，不在 organs/ 注册表内）
        self.qica = self._create_organ(QICA, "QICA")
        # ★493.351 刀5(A67)：器官装配阶段打点
        try:
            from nucleus.faulthandler_watch import touch as _fh_t351
            _fh_t351()
        except Exception as _e351q:
            from nucleus._silent_except import silent_exc as _sx351q
            _sx351q(_e351q, "main.touch.organ_ready", level="debug")
        if hasattr(self.qica, 'set_node_pool'):
            self.qica.set_node_pool(self.node_pool)
        if hasattr(self.qica, 'set_knowledge_tree'):
            self.qica.set_knowledge_tree(self.knowledge_tree)
        # 三级安全沙箱核心引擎
        from nucleus.security.SandboxCore import SandboxCore
        self.sandbox_core = SandboxCore()

        # ===== 组件解析器（非器官依赖 → 实例） =====
        def _resolve_component(name: str):
            if name == "framework":
                return self
            if hasattr(self, name):
                return getattr(self, name)
            _factories = {
                "insight_board": get_insight_board,  # type: ignore[possibly-unbound]
                "evolution_sandbox": get_evolution_sandbox,
                "self_inspector": get_self_inspector,  # type: ignore[possibly-unbound]
                "autonomous_deriver": get_autonomous_deriver,
                "companion_bridge": get_companion_bridge,
                "reasoning_pool": get_reasoning_pool,
                "context_snapshot": get_context_snapshot,
            }
            if name in _factories:
                try:
                    return _factories[name]()
                except Exception as e:
                    silent_exc(e, "main.py:1192 _resolve_component", level="warning")
                    return None
            return None

        # ===== Phase 1-3: 声明式装配 =====
        # ★169批 C-7（P0）：二次 loader 守卫 —— 幂等，防回退切换/复用时
        #   重复扫描器官目录（两分支互斥故当前不重复，但守卫后恒等）。
        if not hasattr(self, "organ_loader"):
            self.organ_loader = OrganLoader(self)
        metas = self.organ_loader.load_organs()
        assembler = OrganAssembler(metas)
        assembler.assemble(self, component_resolver=_resolve_component)
        # 说明：self.organs 已由 _create_organ 逐个填充；assemble() 返回的 created 仅含 None 占位，不覆盖。

        # ★PHASE17-B3（2026-09-07）：装配后声明自检。
        #   缺陷：OrganAssembler.validate() 实现了「未声明硬依赖 / 依赖成环 /
        #   post_wiring 未知符号 / always_online 语义冲突」四类强校验，但全项目
        #   从未有任何调用点——声明写错时不会报错，只在运行期表现为器官属性为
        #   None 的诡异行为，排查成本极高。
        #   策略：装配后立即自检，ERROR 与 WARNING 均以日志输出，**不阻塞启动**
        #   （符合「非核心不阻断」原则）；自检器自身异常也仅降级为 debug。
        try:
            _vreport = assembler.validate()
            _verrs = list(_vreport.get("errors") or [])
            _vwarns = list(_vreport.get("warnings") or [])
            _vstats = _vreport.get("stats") or {}
            if _verrs:
                self._logger.warning(
                    f"[装配自检] 发现 {len(_verrs)} 处声明错误（不阻塞启动，请尽快修正）:"
                )
                for _e in _verrs[:10]:
                    self._logger.warning(f"[装配自检] ERROR: {_e}")
            for _w in _vwarns[:10]:
                self._logger.warning(f"[装配自检] WARN: {_w}")
            self._logger.info(
                f"[装配自检] 完成 | 器官={_vreport.get('organ_count', len(metas))} "
                f"核心={_vstats.get('always_online_count', '?')} "
                f"可降级={_vstats.get('degradable_count', '?')} "
                f"硬依赖边={_vstats.get('hard_organ_edges', '?')} "
                f"软接线={_vstats.get('soft_wiring_count', '?')} "
                f"错误={len(_verrs)} 警告={len(_vwarns)}"
            )
            # ★C-7(b) 声明-实例差集（等价校验）：load_organs 声明集 vs 实际装配器官
            #   活体验收：重启后日志出现「[C-7b 声明-实例差集]」行（待小林协调核验，D5 停框架）
            try:
                _declared_names = {getattr(_m, "name", None) for _m in (self.organ_loader.get_scanned_metas() or [])}
                _declared_names.discard(None)
                _wired_names = set(getattr(self, "organs", {}) or {})
                _missing = sorted(_declared_names - _wired_names)
                # ★493.337 小件2：QICA 是 Phase 0 组件（FRAMEWORK_QUASI_ORGANS），
                #   不应被当成"未声明却装配"的缺口报出来。
                from nucleus.organ_assembler import FRAMEWORK_QUASI_ORGANS as _quasi337
                _extra = sorted(_wired_names - _declared_names - set(_quasi337))
                if _missing or _extra:
                    self._logger.warning(
                        f"[装配自检][C-7b 声明-实例差集] 声明={len(_declared_names)} "
                        f"装配={len(_wired_names)} 缺={_missing[:10]} 多={_extra[:10]}")
                else:
                    self._logger.info(
                        f"[装配自检][C-7b 声明-实例差集] 一致({len(_declared_names)}个)")
            except Exception as _c7be:
                self._logger.debug(f"[装配自检][C-7b] 差集计算跳过: {_c7be}")
        except Exception as _ve:
            self._logger.debug(f"[装配自检] 跳过（校验器异常，不影响启动）: {_ve}")

        # ===== 装配后特殊逻辑（非纯依赖注入） =====
        # ★P3-2插件化启用：legacy 等价回填——双腿注入 LLM 兜底回调（复用肺的远程调用封装），
        #   使 SearchIntentClassifier 的「本地规则 + LLM 兜底 + 规则自进化」闭环生效。
        #   与 legacy 路径（_init_organs_legacy）行为一致；注入失败不影响主链路。
        if getattr(self, 'legs', None) is not None:
            try:
                _lung_remote = getattr(self.lung, "_call_remote_api", None)
                if callable(_lung_remote):
                    # ★主线第49批 T1（P1-327）B：双腿调用**绕过**
                    #   `_on_select_model`，旧实现读共享属性 → 残留 + 竞态。
                    #   显式声明「后台学习」来源（线程局部，3 路并行互不影响）。
                    _m49_mark = getattr(self.lung, "_m49_mark_call_source", None)

                    def _m49_legs_llm(_p, _mark=_m49_mark, _call=_lung_remote):
                        if callable(_mark):
                            _mark(True)   # 双腿搜索意图分类 = 后台学习
                        return _call(_p, enable_thinking=False)

                    self.legs.set_llm_callback(_m49_legs_llm)
            except Exception as _se:
                silent_exc(_se, "main.py:1223", level="debug")
        # 控制器权限配置加载（初始化动作，非依赖注入）
        if hasattr(self, 'controller') and self.controller:
            self.controller.load_permission_config()
        # ★F4处置闭环：注入 framework 只读引用给系统管理器（血管检测 → 系统管理器调度 → 器官执行）
        if hasattr(self, 'system_manager') and self.system_manager \
                and hasattr(self.system_manager, 'set_framework'):
            self.system_manager.set_framework(self)
        # 注册验证学习枢纽 applier（审查→蒸馏→回灌 自增强闭环）
        self._register_learning_hub_appliers()

    def _register_learning_hub_appliers(self):
        """注册验证学习枢纽的规则吸收回调（审查→蒸馏→回灌 自增强闭环）。"""
        try:
            from nucleus.mnemosyne.verification_learning_hub import (
                get_verification_learning_hub,
            )
            _vl_hub = get_verification_learning_hub()
            if hasattr(self.qica, 'absorb_growth_rules'):
                # ★326批刀0：显式 tag —— 通道账名（声明式/legacy 两条装配路径共用，
                #   同一吸收方 ⇒ 同一 tag，重复注册按幂等更新，不再互相顶掉）
                _vl_hub.register_applier("stomach", self.qica.absorb_growth_rules,
                                         tag="qica_growth")
            _inspector = get_self_inspector()  # type: ignore[possibly-unbound]

            def _code_learner_applier(rules):
                _qica_rules = [r for r in rules if r.get("type") in ("domain_knowledge", "concept_correction")]
                _inspector_rules = [r for r in rules if r.get("type") == "code_issue_lesson"]
                _applied = 0
                if _qica_rules and hasattr(self.qica, 'absorb_growth_rules'):
                    _applied += self.qica.absorb_growth_rules(_qica_rules)
                if _inspector_rules and hasattr(_inspector, 'absorb_growth_rules'):
                    _applied += _inspector.absorb_growth_rules(_inspector_rules)
                return _applied

            _vl_hub.register_applier("code_learner", _code_learner_applier,
                                     tag="code_learner_intake")
        except Exception as _se:
            silent_exc(_se, "main.py:1257", level="debug")

    def _init_organs_legacy(self):
        """硬编码装配（原 _init_organs，作为声明式装配的回退路径）。

        ★第158批 _create_organ 退役★（P2·2026-10-03 停框架施工期标注）：
          main.py 代码面 40 处 = 定义1 + 委托1 + declarative QICA1 + 本段37；另注释提及 7 处、全仓 .py 字面 75 处
          （计数判据 `git grep -c '_create_organ' -- main.py` = 47；区间以 `python tools/ci/check_legacy_assembly_gate.py` 自报为准）**已被声明式装配取代**——
          FEATURE['use_declarative_assembly']=True（config.py:1839）时本段不执行，
          入口 _init_organs_with_feature()（main.py:1167）直接分流至
          _init_organs_declarative()。

          保留而不删除的理由（实测取证，非推测）：
            1. 本段是唯一的一键回退通道（开关置 False 即回退），
               删除会丧失装配层的故障兜底能力；
            2. 框架处于停机状态，删除后无法做装配活体验证（纪律 D5：
               不擅自启停框架），须待小林恢复运行后经实测回归方可移除；
            3. 声明面等价性已实测：legacy 37 处中 36 处已被 ORGAN_META 声明覆盖
               （唯一例外 QICA 不在 organs/ 扫描面，由 declarative Phase 0 承接，
               见 FRAMEWORK_QUASI_ORGANS）。

          防回潮：tools/ci/check_legacy_assembly_gate.py 门禁校验本段不得新增
          _create_organ 调用行数（基线 37），防止已停用路径被重新扩张。
          ★退役完成的前置条件 = 小林恢复运行后完成装配活体验证 + 声明面 100% 覆盖
            （含 QICA 承接方案定稿），届时方可删除本段。
        """
        FEATURE = self.config.FEATURE

        # ===== 核心脏器（始终在线） =====
        self.heart = self._create_organ(PulseHeart, "心脏")
        self.stomach = self._create_organ(PulseStomach, "胃",
                                          knowledge_tree=self.knowledge_tree,
                                          node_pool=self.node_pool,
                                          frequency_codec=self.frequency_codec)
        self.lung = self._create_organ(PulseLung, "肺")
        # ★第97批 相关任务：注入运行中的肺实例，使进化通道与对话链路共享同一
        #   ChannelHealthTracker 账本（熔断/健康度双写同源、结果回写同一账本）。
        #   灰度沿用 ENABLE_EVOLUTION_USE_CHANNEL_POOL：关闭时不注入（走本地等价账本）。
        if getattr(config, "ENABLE_EVOLUTION_USE_CHANNEL_POOL", False):
            try:
                from nucleus.reasoning.SafeEvolutionExecutor import SafeEvolutionExecutor
                SafeEvolutionExecutor._m96_set_lung(self.lung)
            except Exception as _e97a:
                try:
                    from nucleus.logger import get_module_logger
                    get_module_logger("main").warning(
                        "[进化渠道] 注入肺实例失败(降级本地账本): %s: %s",
                        type(_e97a).__name__, _e97a)
                except Exception as e:
                    silent_exc(e, "main.py:1314 注入肺实例降级", level="warning")
        self.liver = self._create_organ(PulseLiver, "肝",
                                        node_pool=self.node_pool,
                                        knowledge_tree=self.knowledge_tree,
                                        frequency_codec=self.frequency_codec,
                                        resonance_engine=self.resonance_engine)
        self.liver.set_snapshot(self.snapshot)
        # ★v17.0性能优化：注入推理进程池到肝脏
        try:
            from nucleus.reasoning.ReasoningWorkerPool import get_reasoning_pool
            self.liver.set_reasoning_pool(get_reasoning_pool())
        except Exception as _se:
            silent_exc(_se, "main.py:1281", level="debug")
        self.kidney = self._create_organ(PulseKidney, "肾",
                                         node_pool=self.node_pool,
                                         knowledge_tree=self.knowledge_tree,
                                         resonance_engine=self.resonance_engine)
        self.blood_vessel = self._create_organ(PulseBloodVessel, "血管")
        # ★197刀3：注册活体血管实例到模块单例，供 SelfAwarenessEngine 取运行态 organ_activity
        set_blood_vessel_instance(self.blood_vessel)

        # ===== 大脑系统（始终在线） =====
        self.cortex = self._create_organ(PulseCortex, "大脑皮层")
        self.inner_world = self._create_organ(PulseInnerWorld, "内在世界",
                                              node_pool=self.node_pool,
                                              resonance_engine=self.resonance_engine,
                                              frequency_codec=self.frequency_codec,
                                              knowledge_tree=self.knowledge_tree)
        # ★v25.0新增：注入体验池，用于推理失败体验记录
        self.inner_world.set_experience_pool(self.experience_pool)
        self.subconscious = self._create_organ(PulseSubconscious, "潜意识",
                                               knowledge_tree=self.knowledge_tree,
                                               node_pool=self.node_pool)

        self.reflection = self._create_organ(PulseReflection, "前额叶",
                                             node_pool=self.node_pool,
                                             resonance_engine=self.resonance_engine)
        # ★v25.0新增：注入体验池，用于复盘体验记录
        self.reflection.set_experience_pool(self.experience_pool)
        # ★v16.0新增: 代码自主学习器官
        if FEATURE.get("enable_code_learner", True):
            self.code_learner = self._create_organ(PulseCodeLearner, "代码学习",
                                                   node_pool=self.node_pool,
                                                   frequency_codec=self.frequency_codec,
                                                   knowledge_tree=self.knowledge_tree)
        else:
            self.code_learner = None
        self.risk_perception = self._create_organ(PulseRiskPerception, "风险感知")
        # ★v25.0新增：注入代码学习器到肝脏，用于代码调用关联
        if hasattr(self, 'liver') and self.liver:
            self.liver.set_code_learner(self.code_learner)
        # ===== v24.0新增：注入自我认知，使风险等级考虑用户关系 =====
        if hasattr(self, 'self_awareness') and self.self_awareness:
            self.risk_perception.set_self_awareness(self.self_awareness)
        # ===== v24.0新增结束 =====
        self.interest_model = self._create_organ(PulseInterestModel, "兴趣模型")
        # ★P3-4修复：注入事件流挖掘器，让兴趣模型消费其发现的模式（消除孤岛）
        if hasattr(self, 'stream_miner') and self.stream_miner is not None \
                and hasattr(self.interest_model, 'set_stream_miner'):
            self.interest_model.set_stream_miner(self.stream_miner)

        # QICA 心智模型
        self.qica = self._create_organ(QICA, "QICA")
        # ★493.351 刀5(A67)：器官装配阶段打点
        try:
            from nucleus.faulthandler_watch import touch as _fh_t351
            _fh_t351()
        except Exception as _e351q:
            from nucleus._silent_except import silent_exc as _sx351q
            _sx351q(_e351q, "main.touch.organ_ready", level="debug")
        self.cortex.set_qica(self.qica)
        # ★FIX: 为非语义器官也注册规则吸收回调，避免 stomach/code_learner 蒸馏规则被静默丢弃
        # ★P3-12修复：code_learner 规则按类型分发——
        #   domain_knowledge/concept_correction → qica，code_issue_lesson → self_inspector，
        #   让 LLM 审查结论真正反哺规则引擎，打通「审查→蒸馏→回灌」自增强闭环。
        try:
            from nucleus.mnemosyne.verification_learning_hub import (
                get_verification_learning_hub,
            )
            from nucleus.self_inspector import (
                get_self_inspector,  # type: ignore[possibly-unbound]
            )
            _vl_hub = get_verification_learning_hub()
            if hasattr(self.qica, 'absorb_growth_rules'):
                # ★326批刀0：显式 tag —— 通道账名（声明式/legacy 两条装配路径共用，
                #   同一吸收方 ⇒ 同一 tag，重复注册按幂等更新，不再互相顶掉）
                _vl_hub.register_applier("stomach", self.qica.absorb_growth_rules,
                                         tag="qica_growth")
            _inspector = get_self_inspector()  # type: ignore[possibly-unbound]

            def _code_learner_applier(rules):
                _qica_rules = [r for r in rules if r.get("type") in ("domain_knowledge", "concept_correction")]
                _inspector_rules = [r for r in rules if r.get("type") == "code_issue_lesson"]
                _applied = 0
                if _qica_rules and hasattr(self.qica, 'absorb_growth_rules'):
                    _applied += self.qica.absorb_growth_rules(_qica_rules)
                if _inspector_rules and hasattr(_inspector, 'absorb_growth_rules'):
                    _applied += _inspector.absorb_growth_rules(_inspector_rules)
                return _applied

            _vl_hub.register_applier("code_learner", _code_learner_applier,
                                     tag="code_learner_intake")
        except Exception as _se:
            silent_exc(_se, "main.py:1359", level="debug")
        # ★v22.0重构：注入节点池和知识树到QICA，用于动态知识路径映射
        if hasattr(self.qica, 'set_node_pool'):
            self.qica.set_node_pool(self.node_pool)
        if hasattr(self.qica, 'set_knowledge_tree'):
            self.qica.set_knowledge_tree(self.knowledge_tree)
        self.cortex.set_inner_world(self.inner_world)
        # ===== v24.0新增：语义理解器 =====
        self.semantic_comprehension = self._create_organ(
            PulseSemanticComprehension, "语义理解器",
            qica=self.qica,
            lung=self.lung,
            node_pool=self.node_pool,
        )
        # 让大脑皮层发射语义理解事件而不是直接发给QICA
        # 修改大脑皮层的发射逻辑（见下面）
        # ===== v24.0新增结束 =====
        # ===== 躯体硬件层（提前创建，供视觉皮层和设备管理器使用） =====
        # ★169批 C-7（P0）：守卫式复用 —— Sensor 有真实设备探测副作用
        #   （自动检测设备/建实例/热插拔），两分支都走到会重复建实例、泄漏句柄。
        #   声明式分支已在 :1234 建过则直接复用，零行为差异。
        if not hasattr(self, "sensor"):
            from somatics.sensor import Sensor
            self.sensor = Sensor()
        # ===== 感知系统 =====
        self.touch = self._create_organ(PulseTouch, "触觉")
        self.eyes = self._create_organ(PulseEyes, "眼睛",
                                       node_pool=self.node_pool,
                                       resonance_engine=self.resonance_engine,
                                       frequency_codec=self.frequency_codec)
        self.eyes.set_sensor(self.sensor)
        self.ears = self._create_organ(PulseEars, "耳朵")

        if FEATURE.get("enable_vision", True):
            self.visual_cortex = self._create_organ(PulseVisualCortex, "视觉皮层",
                                                    node_pool=self.node_pool,
                                                    frequency_codec=self.frequency_codec)
            self.visual_cortex.set_sensor(self.sensor)
        else:
            self.visual_cortex = None


        # ===== 运动系统 =====
        self.mouth = self._create_organ(PulseMouth, "嘴巴",)
        # ===== v24.0新增：创建表达增强模块并注入到嘴巴 =====
        from organs.brain.PulseExpression import PulseExpression
        self.expression = PulseExpression()
        self.mouth.set_expression(self.expression)
        self.mouth.set_context_snapshot(get_context_snapshot())
        try:
            if getattr(self, "cortex", None) is not None and hasattr(self.mouth, "set_turn_probe"):
                self.mouth.set_turn_probe(self.cortex.has_inflight_user_turn)
        except Exception as _e387w:
            self._log(LogLevel.WARNING, f"[493.387] 接线 active initiative 回合门失败: {_e387w}")
        # ===== v24.0新增结束 =====
        if FEATURE.get("enable_motor", True):
            self.hands = self._create_organ(PulseHands, "双手")
            self.legs = self._create_organ(PulseLegs, "双腿")
            self.legs.set_node_pool(self.node_pool)
            # ★主线第49批 T2（P2-328）C：注入胃的**只读引用**，
            #   供双腿从 `_rejected_digestion_ring` 还原真实入库结果
            #   （修正「被质量门槛拦截却报成功」）。未注入时反馈自动跳过。
            try:
                _m49_st = getattr(self, "stomach", None)
                _m49_set = getattr(self.legs, "set_stomach", None)
                if _m49_st is not None and callable(_m49_set):
                    _m49_set(_m49_st)
            except Exception as _se:
                silent_exc(_se, "main.py:1418", level="debug")
            # ★R3修复：注入 LLM 兜底回调到搜索意图分类器（复用肺的远程调用封装），
            # 使 SearchIntentClassifier 的「本地规则 + LLM 兜底 + 规则自进化」闭环生效。
            # 回调签名需满足 (prompt: str) -> str | None，此处用 lambda 适配肺的
            # _call_remote_api(prompt, model, enable_thinking) 签名。
            try:
                _lung_remote = getattr(self.lung, "_call_remote_api", None)
                if callable(_lung_remote):
                    # ★主线第49批 T1（P1-327）B：双腿调用**绕过**
                    #   `_on_select_model`，旧实现读共享属性 → 残留 + 竞态。
                    #   显式声明「后台学习」来源（线程局部，3 路并行互不影响）。
                    _m49_mark = getattr(self.lung, "_m49_mark_call_source", None)

                    def _m49_legs_llm(_p, _mark=_m49_mark, _call=_lung_remote):
                        if callable(_mark):
                            _mark(True)   # 双腿搜索意图分类 = 后台学习
                        return _call(_p, enable_thinking=False)

                    self.legs.set_llm_callback(_m49_legs_llm)
            except Exception as _se:
                silent_exc(_se, "main.py:1438", level="debug")
            self.code_sandbox = self._create_organ(PulseCodeSandbox, "代码沙箱")
            self.file_digester = self._create_organ(PulseFileDigester, "文件消化器")
        else:
            self.hands = self.legs = self.code_sandbox = self.file_digester = None

        # ===== 身份系统（始终在线） =====
        self.self_awareness = self._create_organ(PulseSelfAwareness, "自我认知",
                                                 node_pool=self.node_pool,
                                                 frequency_codec=self.frequency_codec)
        # ===== v24.0修复：注入框架引用，供存续状态感知访问梯度追踪器 =====
        if hasattr(self.self_awareness, 'set_framework_ref'):
            self.self_awareness.set_framework_ref(self)
        # ===== v24.0修复结束 =====
        self.inner_world.set_self_awareness(self.self_awareness)
        # 注入自我认知到风险感知
        if hasattr(self, 'risk_perception') and self.risk_perception:
            self.risk_perception.set_self_awareness(self.self_awareness)
        # ★P3-2审计：set_companion_bridge 方法不存在（hasattr 恒 False），幻影死代码已移除
        # 注入闭环间洞察共享黑板
        _insight_board = _safe_get_insight_board()
        if _insight_board is not None and hasattr(self.inner_world, 'set_insight_board'):
            self.inner_world.set_insight_board(_insight_board)
        if hasattr(self.inner_world, 'set_autonomous_deriver'):
            self.inner_world.set_autonomous_deriver(get_autonomous_deriver())
        # ★XMOD-1修复: 直接注入（setter 现已存在），移除 hasattr 守卫以避免静默跳过
        from nucleus.reasoning.EvolutionSandbox import get_evolution_sandbox
        # [批次4·深度体检][XMOD-1] 启动期直接注入演化沙箱
        self.inner_world.set_evolution_sandbox(get_evolution_sandbox())
        # ★骨架优化：同步注入代码学习器（此前靠跨模块单例直调，现统一依赖注入）
        if hasattr(self, 'code_learner') and self.code_learner and hasattr(self.code_learner, 'set_evolution_sandbox'):
            self.code_learner.set_evolution_sandbox(get_evolution_sandbox())
        if hasattr(self, 'code_learner') and self.code_learner and hasattr(self.code_learner, 'set_self_inspector'):
            self.code_learner.set_self_inspector(get_self_inspector())  # type: ignore[possibly-unbound]
        if hasattr(self.subconscious, 'set_insight_board'):
            self.subconscious.set_insight_board(_insight_board)
        self.cortex.set_self_awareness(self.self_awareness)
        self.cortex.set_risk_perception(self.risk_perception)
        # ★P0-3：注入自主推导引擎和节点池
        if hasattr(self.cortex, 'set_autonomous_deriver'):
            self.cortex.set_autonomous_deriver(get_autonomous_deriver())
        if hasattr(self.cortex, 'set_node_pool'):
            self.cortex.set_node_pool(self.node_pool)
        # ★P1-1修复：主动交互器官受FEATURE开关控制
        if FEATURE.get("enable_initiative", True):
            self.initiative = self._create_organ(PulseInitiative, "主动交互",
                                                 self_awareness=self.self_awareness,
                                                 interest_model=self.interest_model,
                                                 node_pool=self.node_pool)
        else:
            self.initiative = None
        self.ethics = self._create_organ(PulseEthics, "伦理")
        self.growth = self._create_organ(PulseGrowth, "成长",
                                         node_pool=self.node_pool,
                                         frequency_codec=self.frequency_codec)
        self.narrative = self._create_organ(PulseNarrativeSelf, "叙事自我",
                                            node_pool=self.node_pool,
                                            frequency_codec=self.frequency_codec)
        # 内在世界 ← 叙事自我注入（动态身份回答）
        if hasattr(self, 'inner_world') and hasattr(self, 'narrative'):
            self.inner_world.set_narrative_self(self.narrative)
        self.personality = self._create_organ(PulsePersonalityKernel, "人格内核",
                                              node_pool=self.node_pool)
        # ★P0修复：把人格内核注入嘴巴，使输出前的人格把关真正由人格内核执行
        # （原实现人格内核只注入给宪法守护，从未接入输出链路，把关是假的）
        if hasattr(self, 'mouth') and self.mouth is not None:
            self.mouth.set_personality_kernel(self.personality)
        # ===== v24.0新增：精神宪法运行时 =====
        self.spirit_constitution = self._create_organ(
            PulseSpiritConstitution, "宪法守护",
            self_awareness=self.self_awareness,
            personality_kernel=self.personality,
            narrative_self=self.narrative,
            node_pool=self.node_pool,
        )
        # ===== v24.0新增结束 =====
        # ===== P2-3: 插件化自动加载 =====
        # ★169批 C-7（P0）：二次 loader 守卫（与声明式段对称）
        if not hasattr(self, "organ_loader"):
            self.organ_loader = OrganLoader(self)
        self.organ_loader.load_organs()
        # ===== 心脏注入自我认知（动态心率需要） =====
        if hasattr(self, 'heart') and hasattr(self, 'self_awareness'):
            self.heart.set_self_awareness(self.self_awareness)
        # ===== 潜意识注入双腿（主动学习需要） =====
        if hasattr(self, 'subconscious') and hasattr(self, 'legs'):
            self.subconscious.set_legs(self.legs)
        if hasattr(self, 'self_awareness') and self.self_awareness:
            self.subconscious.set_self_awareness(self.self_awareness)
        if FEATURE.get("enable_immune", True):
            # ★v18.0修复：免疫系统改为OrganLoader动态加载
            _immune_result = self.organ_loader.load_organs_from_dir("immune")
            self.white_cell = _immune_result.get("PulseWhiteCell")
            self.skin = _immune_result.get("PulseSkin")
            self.thymus = _immune_result.get("PulseThymus")
            self.bone_marrow = _immune_result.get("PulseBoneMarrow")
            # 保持原有的依赖注入（胸腺和骨髓需要白细胞引用）
            if self.thymus and self.white_cell:
                if hasattr(self.thymus, 'set_white_cell'):
                    self.thymus.set_white_cell(self.white_cell)
                if hasattr(self.white_cell, 'set_thymus'):
                    self.white_cell.set_thymus(self.thymus)
            if self.bone_marrow and self.white_cell:
                if hasattr(self.bone_marrow, 'set_white_cell'):
                    self.bone_marrow.set_white_cell(self.white_cell)
        else:
            self.white_cell = self.skin = self.thymus = self.bone_marrow = None

        # ===== 内分泌系统 =====
        if FEATURE.get("enable_endocrine", True):
            self.hormones = self._create_organ(PulseHormones, "激素")
            if hasattr(self, 'self_awareness'):
                self.hormones.set_self_awareness(self.self_awareness)
            # ===== v24.0新增：注入激素引用到宪法运行时 =====
            if hasattr(self, 'spirit_constitution') and self.spirit_constitution:
                self.spirit_constitution.set_hormones(self.hormones)
            # ===== v24.0新增结束 =====
            # ===== v24.0修复：注入激素引用到自我认知，供存续状态感知直接获取情绪趋势 =====
            if hasattr(self, 'self_awareness') and hasattr(self.self_awareness, 'set_hormones_ref'):
                self.self_awareness.set_hormones_ref(self.hormones)
            # ===== v24.0修复结束 =====
        # ★内分泌扩展：神经递质系统（6种递质调节情绪/注意力/觉醒/学习）
        if FEATURE.get("enable_neurotransmitters", True):
            self.neurotransmitters = self._create_organ(PulseNeurotransmitters, "神经递质")
            # 激素 → 神经递质联动（情绪事件触发递质释放）
            if hasattr(self, 'hormones') and self.hormones:
                if hasattr(self.hormones, 'set_neurotransmitters_ref'):
                    self.hormones.set_neurotransmitters_ref(self.neurotransmitters)
        # 内在世界 ← 激素注入（情绪感知）
        if hasattr(self, 'inner_world') and hasattr(self, 'hormones'):
            self.inner_world.set_hormones(self.hormones)
        # ★v16.0新增: 精神整合器官（放在 narrative 和 hormones 创建之后）
        if FEATURE.get("enable_spiritual_core", True):
            self.spiritual_core = self._create_organ(PulseSpiritualCore, "精神核心")
            if hasattr(self, 'narrative') and self.narrative:
                self.spiritual_core.set_narrative_self(self.narrative)
            if hasattr(self, 'hormones') and self.hormones:
                self.spiritual_core.set_hormones(self.hormones)
            if hasattr(self, 'node_pool'):
                self.spiritual_core.set_node_pool(self.node_pool)
            _insight_board_sp = _safe_get_insight_board()
            if _insight_board_sp:
                self.spiritual_core.set_insight_board(_insight_board_sp)
        else:
            self.spiritual_core = None

        if hasattr(self, 'risk_perception') and self.risk_perception:
            self.inner_world.set_risk_perception(self.risk_perception)
        if hasattr(self, 'inner_world') and hasattr(self, 'ethics') and self.ethics:
            self.inner_world.set_ethics(self.ethics)
        # ★v17.0 F2修复：注入代码学习器官引用，支持代码调用链查询
        if hasattr(self, 'inner_world') and hasattr(self, 'code_learner') and self.code_learner:
            self.inner_world.set_code_learner(self.code_learner)
        # 注入上下文快照管理器
        if hasattr(self.inner_world, 'set_context_snapshot'):
            self.inner_world.set_context_snapshot(get_context_snapshot())

        # ===== 注入推理进程池 =====
        try:
            from nucleus.reasoning.ReasoningWorkerPool import get_reasoning_pool
            _reasoning_pool = get_reasoning_pool()
            if hasattr(self.inner_world, 'set_reasoning_pool'):
                self.inner_world.set_reasoning_pool(_reasoning_pool)
        except Exception as _se:
            silent_exc(_se, "main.py:1600", level="debug")
        # ===== 推理进程池注入结束 =====
        if FEATURE.get("enable_evolution", True):
            # ★v18.0修复：遗传系统改为OrganLoader动态加载
            _genetic_result = self.organ_loader.load_organs_from_dir("genetic")
            self.evolution = _genetic_result.get("PulseEvolution")
            self.dna_repair = _genetic_result.get("PulseDNARepair")
            self.bonding = _genetic_result.get("PulseBonding")
            self.consent = _genetic_result.get("PulseConsent")
            self.nurture = _genetic_result.get("PulseNurture")
            self.reproduction_ethics = _genetic_result.get("PulseReproductionEthics")
        else:
            self.evolution = self.dna_repair = self.bonding = None
            self.consent = self.nurture = self.reproduction_ethics = None

        # ===== 核心系统（始终在线） =====
        # ===== 核心系统（动态加载） =====
        # ===== 核心系统（★v18.0修复：改为OrganLoader动态加载） =====
        _core_result = self.organ_loader.load_organs_from_dir("core")
        # ===== v24.0新增：动机-压力-奖赏闭环器官 =====
        # 优先从动态加载的核心器官结果中获取实例
        self.motivation_cycle = _core_result.get("PulseMotivationCycle")
        if self.motivation_cycle is None:
            # 动态加载未发现（可能被功能开关排除），手动创建
            self.motivation_cycle = self._create_organ(
                PulseMotivationCycle, "动机循环"
            )
        # 注入依赖
        self.motivation_cycle.set_experience_pool(self.experience_pool)
        # ★P0-4修复：stress_axis 在下方（约:800）才被赋值，此处注入恒为空，
        # 已改为在 stress_axis 赋值后二次注入（见下方），此处删除以免误导。
        if hasattr(self, 'self_awareness') and self.self_awareness:
            self.motivation_cycle.set_self_awareness(self.self_awareness)
        if hasattr(self, 'oscillon_monitor') and self.oscillon_monitor:
            self.motivation_cycle.set_oscillon_field(self.oscillon_monitor)
        if hasattr(self, 'node_pool') and self.node_pool and hasattr(self.motivation_cycle, 'set_node_pool'):
            self.motivation_cycle.set_node_pool(self.node_pool)
        # ★v24.0统一日志名称：动态加载实例的日志标签为英文，这里改为中文
        if self.motivation_cycle.organ_name != "动机循环":
            self.motivation_cycle.organ_name = "动机循环"
            self.motivation_cycle.reset_logger("动机循环")
        # ===== v24.0新增结束 =====
        # ★主动目标闭环：动机循环注入主动交互器官，让内生动机驱动主动交互
        if hasattr(self, 'initiative') and self.initiative and hasattr(self.initiative, 'set_motivation_cycle'):
            self.initiative.set_motivation_cycle(self.motivation_cycle)

        # ===== v24.0新增：全域自学习循环器官 =====
        self.global_learner = _core_result.get("PulseGlobalLearner")
        if self.global_learner is None:
            self.global_learner = self._create_organ(
                PulseGlobalLearner, "全局学习器"
            )
        # 注入依赖
        self.global_learner.set_experience_pool(self.experience_pool)
        if hasattr(self, 'semantic_comprehension') and self.semantic_comprehension:
            self.global_learner.set_semantic_comprehension(self.semantic_comprehension)
        self.global_learner.set_self_inspector(get_self_inspector())  # type: ignore[possibly-unbound]
        if hasattr(self, 'code_learner') and self.code_learner:
            self.global_learner.set_code_learner(self.code_learner)
        if hasattr(self, 'lung') and self.lung:
            self.global_learner.set_lung(self.lung)
        # ★v24.0统一日志名称
        if self.global_learner.organ_name != "全局学习器":
            self.global_learner.organ_name = "全局学习器"
            self.global_learner.reset_logger("全局学习器")
        # ===== v24.0新增结束 =====
        self.energy_metabolism = _core_result.get("PulseEnergyMetabolism")
        self.health_monitor = _core_result.get("PulseHealthMonitor")
        self.emergency_handler = _core_result.get("PulseEmergencyHandler")
        self.spinal_cord = _core_result.get("PulseSpinalCord")
        self.stress_axis = _core_result.get("PulseStressAxis")
        # ★P0-4修复：应激轴在此处才赋值，补上动机循环的应激轴注入（原先在:764 恒为空）
        if self.stress_axis and hasattr(self, 'motivation_cycle') and self.motivation_cycle:
            self.motivation_cycle.set_stress_axis(self.stress_axis)
        # ★压力闭环：应激轴注入内在世界，用于压力感知调节推理策略
        if self.stress_axis and hasattr(self, 'inner_world') and self.inner_world:
            self.inner_world.set_stress_axis(self.stress_axis)
        self.hardware_launcher = _core_result.get("PulseHardwareLauncher")
        self.metrics_collector = _core_result.get("PulseMetricsCollector")
        if self.metrics_collector:
            self.metrics_collector.set_node_pool(self.node_pool)
        # ★452刀5：装配键仍按**文件名**（PulseInferenceEngine），且该器官在
        #   organ_loader._OFFLINE_ORGANS 里长期下线 ⇒ 这里恒为 None，与改名前逐字一致。
        #   保留向后兼容查找，再兼容新名（未来若真启用缓存器官，不必再改这里）。
        self.inference_engine = (_core_result.get("PulseInferenceEngine")
                                 or _core_result.get("PulseInferenceCache"))
        self.device_manager = _core_result.get("PulseDeviceManager")
        if self.device_manager:
            self.device_manager.set_sensor(self.sensor)
        self.system_manager = _core_result.get("PulseSystemManager")
        self.proprioception = _core_result.get("PulseProprioception")
        if self.proprioception and self.touch and self.system_manager:
            if hasattr(self.proprioception, 'set_touch'):
                self.proprioception.set_touch(self.touch)
            if hasattr(self.proprioception, 'set_system_manager'):
                self.proprioception.set_system_manager(self.system_manager)
        # ===== 控制器器官（电脑操控能力） =====
        if FEATURE.get("enable_controller", True):
            self.controller = self._create_organ(PulseController, "控制器")
            # ★v25.0新增：注入节点池和QICA，用于语义增强搜索
            if hasattr(self.controller, 'set_node_pool'):
                self.controller.set_node_pool(self.node_pool)
            if hasattr(self.controller, 'set_qica'):
                self.controller.set_qica(self.qica)
            if hasattr(self, 'white_cell') and self.white_cell:
                self.controller.set_white_cell(self.white_cell)
            if hasattr(self, 'touch'):
                self.controller.set_touch(self.touch)
            if hasattr(self, 'stomach'):
                self.controller.set_stomach(self.stomach)
            self.controller.load_permission_config()
        else:
            self.controller = None

        # ===== P2-2: 三级安全沙箱核心引擎 =====
        from nucleus.security.SandboxCore import SandboxCore
        self.sandbox_core = SandboxCore()
        if hasattr(self.skin, 'set_sandbox_core'):
            self.skin.set_sandbox_core(self.sandbox_core)
        if hasattr(self.code_sandbox, 'set_sandbox_core'):
            self.code_sandbox.set_sandbox_core(self.sandbox_core)
        # ★P3-2审计：ethics 无 set_sandbox_core 方法（hasattr 恒 False），幻影死代码已移除
        if hasattr(self.white_cell, 'set_sandbox_core'):
            self.white_cell.set_sandbox_core(self.sandbox_core)
        # ★P3-2审计：subconscious.set_legs 已在第 794-795 行注入，此处重复注入已移除
    # ========================================================================
    # P0-1: 通用器官注册方法
    # ========================================================================

    def _register_organ(self, organ, organ_name: str):
        """通用器官启动 + 共振条件注册（P0-1）"""
        organ.start()
        cond_ids = []
        for cond in organ.get_resonance_conditions():
            cid = self.info_field.register_condition(
                organ_name=cond["organ_name"],
                event_types=cond.get("event_types", []),
                min_priority=cond.get("min_priority", 1),
                handler=organ.on_pulse,
            )
            cond_ids.append(cid)
        # ★修复P0-4: 记录本器官注册的共振条件ID，便于stop时反注册，
        # 避免同实例 stop→start 时同一处理器被注册成两份（双倍分发）及 stop 后残留脉冲仍调用已停止器官
        # ★阶段三子任务1：自动为所有器官订阅time.tick事件（受ENABLE_TIME_CORE开关保护）
        # TimeCore广播time.tick，但器官默认未订阅，导致收不到。此处统一注册。
        try:
            import config as _cfg_time
            if getattr(_cfg_time, "ENABLE_TIME_CORE", False):
                from nucleus.const import SystemEvent
                _tick_cid = self.info_field.register_condition(
                    organ_name=organ_name,
                    event_types=[SystemEvent.TIME_TICK],
                    min_priority=1,
                    handler=organ.on_pulse,  # _handle_pulse_safe会拦截并走on_time_tick
                )
                cond_ids.append(_tick_cid)
        except Exception as _tick_err:
            self._log(LogLevel.DEBUG, f"{organ_name} time.tick订阅失败（不影响主链路）: {_tick_err}")
        organ.set_registered_cond_ids(cond_ids)
        self._log(LogLevel.INFO, f"{organ_name}已接入，共振条件已注册({len(cond_ids)}个)")

    def restart_organ(self, name: str) -> dict:
        """★493.81 刀1（K1a，活账 #4）：**真重建**一个器官实例。

        验收口径（任务书 §一.6）：`recovery_result.json` 必须有
        `old_pid / new_pid / gen / registry_ok` 四个字段，且 **pid 确实变化、
        registry 有新项**；**不得只返回 True、pid 不变、registry 无新项**。

        步骤（与任务书逐条对应）：
          1. 反注册旧 cond_ids（`info_field.unregister_condition`）——
             否则旧实例的 handler 还挂在条件表上，新实例注册后**双倍分发**；
          2. `old.stop()`（异常不阻断，只记账）；
          3. 用登记的 spec（class + extra_deps）`_create_organ` 造新实例；
          4. `_register_organ(new, name)` 重新接条件 + 起心跳；
          5. **失败回滚**：新实例起不来 ⇒ 把旧实例放回 `self.organs[name]`，
             返回 `ok=False` + `reason`（绝不谎报成功）。

        返回体：`{ok, reason, old_pid, new_pid, gen, registry_ok, cond_ids_old,
                 cond_ids_new, rolled_back}`
        """
        import os as _os
        import time as _t92                    # ★493.93 刀3：elapsed_ms
        _t0_92 = _t92.perf_counter()
        _res: dict = {"ok": False, "reason": "", "organ": str(name),
                      "old_pid": None, "new_pid": None, "gen": None,
                      "registry_ok": False, "cond_ids_old": 0,
                      "cond_ids_new": 0, "rolled_back": False,
                      # ★493.93 刀3（P1，补 493.92 刀6 的判据缺失）：
                      #   器官是**同进程对象** ⇒ `old_pid == new_pid == os.getpid()`
                      #   恒等，单靠 pid **无法区分「真崩重建」与「被长任务锁住」**。
                      #   真正能证明「是新对象」的是 `id(instance)`（同进程内唯一）。
                      #   所以补 `old_gen` / `new_gen`（拆自 `gen`）与 `elapsed_ms`。
                      "old_gen": None, "new_gen": None,
                      "elapsed_ms": None}
        _name = str(name or "").strip()
        if not _name:
            _res["reason"] = "empty_name"
            return _res
        _organs = getattr(self, "organs", None)
        if not isinstance(_organs, dict):
            _res["reason"] = "no_organs_registry"
            return _res
        _old = _organs.get(_name)
        if _old is None:
            _res["reason"] = "organ_not_registered"
            return _res
        _res["old_pid"] = int(_os.getpid())      # 器官在**本进程**内，pid 同进程
        # 旧实例的「代际标识」：实例 id + 创建序号（pid 不变时用于证明是**新对象**）
        _res["gen"] = f"old:{id(_old)}"
        _res["old_gen"] = f"old:{id(_old)}"      # ★493.93 刀3
        _specs = getattr(self, "_organ_specs", None) or {}
        _spec = _specs.get(_name)
        if _spec is None:
            _res["reason"] = "no_organ_spec(未登记创建参数，拒绝盲目重建)"
            return _res
        # ① 反注册旧条件
        try:
            _old_ids = list(_old.get_registered_cond_ids() or [])
            _res["cond_ids_old"] = len(_old_ids)
            for _cid in _old_ids:
                try:
                    self.info_field.unregister_condition(_cid)
                except Exception as _e_ur:  # noqa: BLE001
                    silent_exc(_e_ur, where=f"main.py::restart_organ.unregister:{_name}",
                               level="debug")
        except Exception as _e_ids:  # noqa: BLE001
            silent_exc(_e_ids, where=f"main.py::restart_organ.ids:{_name}",
                       level="debug")
        # ② 停旧实例（异常不阻断，但要记下来——停不掉就重建等于双份）
        try:
            _old.stop()
        except Exception as _e_stop:  # noqa: BLE001
            silent_exc(_e_stop, where=f"main.py::restart_organ.stop:{_name}",
                       level="debug")
            _res["old_stop_error"] = f"{type(_e_stop).__name__}: {_e_stop}"
        # ③④ 用同一 spec 重建 + 重新注册
        _cls, _deps = _spec
        _new = None
        try:
            _new = self._create_organ(_cls, _name, **_deps)
            self._register_organ(_new, _name)
            _new_ids = list(_new.get_registered_cond_ids() or [])
            _res["cond_ids_new"] = len(_new_ids)
            _res["registry_ok"] = bool(_organs.get(_name) is _new and _new_ids)
            _res["new_pid"] = int(_os.getpid())
            _res["gen"] = f"{_res['gen']} -> new:{id(_new)}"
            _res["new_gen"] = f"new:{id(_new)}"   # ★493.93 刀3
            _res["ok"] = bool(_res["registry_ok"] and id(_new) != id(_old))
            if not _res["ok"]:
                _res["reason"] = "rebuilt_but_registry_check_failed"
        except Exception as _e_build:  # noqa: BLE001
            silent_exc(_e_build, where=f"main.py::restart_organ.build:{_name}",
                       level="warning")
            _res["reason"] = f"rebuild_failed:{type(_e_build).__name__}: {_e_build}"
        # ⑤ 失败回滚：新实例起不来 ⇒ 旧实例放回注册表（保持「旧实例失败态」）
        if not _res["ok"]:
            try:
                _organs[_name] = _old
                _res["rolled_back"] = True
                self._log(LogLevel.WARNING,
                          f"[493.81 K1a] {_name} 重建失败已回滚到旧实例"
                          f"（reason={_res['reason']}），需人工介入")
            except Exception as _e_rb:  # noqa: BLE001
                silent_exc(_e_rb, where=f"main.py::restart_organ.rollback:{_name}",
                           level="warning")
        else:
            self._log(LogLevel.INFO,
                      f"[493.81 K1a] {_name} 真重建成功："
                      f"cond_ids {_res['cond_ids_old']}→{_res['cond_ids_new']}，"
                      f"gen={_res['gen']}")
        # ★493.93 刀3：重建总耗时（区分「慢 vs 崩」的关键判据）
        try:
            _res["elapsed_ms"] = round(
                (_t92.perf_counter() - _t0_92) * 1000.0, 2)
        except Exception as _e_el:  # noqa: BLE001
            silent_exc(_e_el, where="main.py::restart_organ.elapsed",
                       level="debug")
        return _res

    # ========================================================================
    # 框架启动
    # ========================================================================

    def _inject_default_user(self) -> str:
        """★493.338 刀3：启动时注入默认用户（单一入口，复用 PersonaEvent.SWITCHED）。"""
        try:
            _u = str(getattr(config, "PULSE_DEFAULT_USER", "小林") or "小林")
            from nucleus.const import PersonaEvent
            self.info_field.publish({
                "pulse_id": f"default_user_{int(time.time())}",
                "event_type": PersonaEvent.SWITCHED,
                "layer": "L1",
                "priority": 6,
                "source_organ": "main",   # ★493.344 刀2(A85)：补名，防兜底 unknown 假警报
                "payload": {"current_user": _u, "source": "config.PULSE_DEFAULT_USER"},
            })
            self._log(LogLevel.INFO,
                      f"[身份] current_user={_u} 源=config.PULSE_DEFAULT_USER")
            return _u
        except Exception as _e338u:
            silent_exc(_e338u, "main.PulseFramework._inject_default_user", level="warning")
            return ""

    def start(self):
        """启动框架：恢复快照、注入种子记忆、启动所有器官、发布 system.boot 脉冲"""
        if getattr(self, "_running", False):
            self._log(LogLevel.WARNING, "框架已在运行，忽略重复启动请求（防止双倍注册/幽灵处理）")
            return
        self._running = True

        # ★第176批段1 A2（甲）：框架合法启动 → 显式解除「停止后拒绝复活」旗，
        # 使后续 get_reasoning_pool() 可正常惰性建池（关后→start前的复活拒绝窗口结束）。
        try:
            from nucleus.reasoning.ReasoningWorkerPool import reset_reasoning_pool_refusal
            reset_reasoning_pool_refusal()
        except Exception as _a2r_e:
            self._log(LogLevel.DEBUG, f"重置推理池拒绝旗异常（不影响启动）: {_a2r_e}")

        # ★482刀21：这三行横幅与末尾空行同属展示层。16:34:33 现场崩的是末尾那行，
        #   但只要父进程退得更早，最先炸的就是这里 ⇒ 一并收进保护。
        try:
            # ★493.66 刀3：启动横幅三段改 safe（接班进程 stdout 失效时不得崩）
            _m49366_safe_print(f"\n{'='*50}")
            _m49366_safe_print(f"  {config.SYSTEM_NAME} {config.SYSTEM_VERSION} 启动中...")
            _m49366_safe_print(f"{'='*50}\n")
        except Exception as _e482_banner:
            silent_exc(_e482_banner, where="main.py:PulseFramework.start:banner",
                       level="debug")

        # ★493.309 刀2：工具注册表进启动链（日志已就绪、心跳循环未开始）
        #   只注册 4 个代码检查工具；external_command 在注册器内显式跳过（见 TODO(309)）。
        try:
            from nucleus.tooling.ToolRegistry import (
                register_default_tools as _m309_register,
                get_tool_registry as _m309_registry,
            )
            _m309_register()
            _m309_names = [str(_t.get("name", "")) for _t in _m309_registry().list_tools()]
            self._log(LogLevel.INFO,
                      f"[309] 工具注册 {len(_m309_names)} 个: {', '.join(sorted(_m309_names))}")
        except Exception as _m309_e:
            self._log(LogLevel.WARNING,
                      f"[309] 工具注册失败（不阻断启动）: {type(_m309_e).__name__}: {_m309_e}")

        # 步骤0：加载本能快照（在所有知识加载之前）
        instinct_nodes = self.instinct_snapshot.load()
        if instinct_nodes:
            self.node_pool.load_instincts(instinct_nodes)

        # 步骤5-6: 恢复快照、注入种子记忆
        # ★342刀1：full_load **透传**（此前无参调用 ⇒ 恒为 True，懒加载链生产不可达）。
        #   参数由 `config.SNAPSHOT_LAZY_LOAD` 决定，默认 False（理由与实测数据见
        #   config.py 该键上方注释）；修通与否与开关是两件事，开关关着也能被隔离根
        #   以 `load(full_load=False)` 直接驱动验证。
        # ★372刀6：把开关口径**打到日志上** —— 改前只有源码注释说明「默认关、维持全量」，
        #   启动日志里查不到，事后无法从现场回答"这次跑的是懒加载还是全量"。
        #   本行纯观测：不改取值、不改分支，只把已算好的那个布尔念一遍。
        _m372_lazy_on = bool(getattr(config, "SNAPSHOT_LAZY_LOAD", False))
        self._log(LogLevel.INFO,
                  f"[372刀6] 快照加载口径: SNAPSHOT_LAZY_LOAD={_m372_lazy_on} ⇒ "
                  f"{'懒加载' if _m372_lazy_on else '全量'}"
                  "（342刀1 实测懒加载 122.6s 扫+131.4s 物化 vs 全量 6.0s，"
                  "故维持全量；切片算法优化属长期项）")
        restored_nodes = self.snapshot.load(
            full_load=not _m372_lazy_on)  # ★421/R1-A1：SIM211 等价化简
        # ===== 新增: 完整性/分层校验失败时自动回退 =====
        # ★第80批 T4：回退条件扩展为「空结果 / 分层塌缩（主全L1但备份有L2/L3） / 校验FAIL」。
        _need_backup = False
        if not restored_nodes:
            _need_backup = True
        else:
            # 分层塌缩检测（G0 事故特征）：主快照全 L1 但备份存在 L2/L3 → 回退备份。
            _main_l2l3 = sum(1 for _n in restored_nodes
                             if str(getattr(_n, "evol_level", "")).upper() in ("L2", "L3"))
            if _main_l2l3 == 0:
                try:
                    _bk = self.snapshot.load_from_backup()
                    _bk_l2l3 = sum(1 for _n in _bk
                                   if str(getattr(_n, "evol_level", "")).upper() in ("L2", "L3"))
                    if _bk_l2l3 > 0:
                        self._log(LogLevel.ERROR,
                                  f"[第80批 T4] 主快照分层塌缩检测：主 L2/L3={_main_l2l3} "
                                  f"但备份 L2/L3={_bk_l2l3}，回退备份")
                        restored_nodes = _bk
                        _need_backup = False
                except Exception as _bke:
                    # ★第80批验收修正：备份探测失败不得静默吞（m78 零静默 pass 门禁），
                    #   记日志后沿用主快照，交由后续 _need_backup/校验FAIL 路径处理。
                    self._log(LogLevel.WARNING,
                              f"[第80批 T4] 分层塌缩备份探测失败，沿用主快照: "
                              f"{type(_bke).__name__}: {_bke}")
            # 校验FAIL 信号（由 PulseSnapshot.load() 暴露）
            if getattr(self.snapshot, "_m80_last_load_checksum_failed", False):
                self._log(LogLevel.ERROR, "[第80批 T4] 主快照校验和不匹配，回退备份")
                _need_backup = True
        if _need_backup and os.path.exists(self.snapshot.snapshot_path):
            self._log(LogLevel.WARNING, "主快照恢复异常，尝试从备份恢复...")
            restored_nodes = self.snapshot.load_from_backup()

        if restored_nodes:
            # ★阶段D：启动按需加载——冷存储启用时冷节点落磁盘按需召回，热/温节点进内存；
            # 冷存储未启用时 load_batch_lazy 内部回退 load_batch（零回归）。
            _lazy_stat = self.node_pool.load_batch_lazy(restored_nodes)
            if config.FEATURE.get("use_cold_storage", False):
                self._log(LogLevel.INFO,
                          f"启动按需加载: {_lazy_stat.get('in_memory', 0)} 节点进内存, "
                          f"{_lazy_stat.get('in_cold_disk', 0)} 冷节点落磁盘按需召回")
            # ★启动优化：批量注册知识树路径，替代8130次循环逐个注册
            _main_paths = [n.space_path for n in restored_nodes if hasattr(n, 'space_path') and n.space_path]
            _main_registered = self.knowledge_tree.register_paths_batch(_main_paths)
            self._log(LogLevel.INFO, f"知识树批量注册: {_main_registered}条路径(单次锁获取)")
        # ★493.318 刀2：353 自检必须在 load_batch_lazy 灌池之后（原位置早 48 行，
        #   每次启动都报 温/热/冷=0 的伪像）。空快照时也照打，如实报 0。
        # ★353刀3：冷化链可达性自检（493.318 起移到 load_batch_lazy 之后）。
        #   任务书要求留痕 `[353冷化] 冷化链可达性=ok|blocked:<原因>`；这里如实报告，
        #   `blocked:max_warm_unreachable` 说明"温池距溢出还差 N 条"——即链路代码在、
        #   但重启窗内不会自然触发（阈值档位由 `PulseNodePool.set_max_warm()` 压测时定）。
        try:
            _m353_cold = self.node_pool.cold_chain_reachability()
            self._log(LogLevel.INFO if _m353_cold.get("reachable") else LogLevel.WARNING,
                      "[353冷化] 冷化链可达性={} 温池={}/{} 热池={} 冷池={} 距触发={}条 "
                      "冷存储={}".format(
                          _m353_cold.get("verdict"),
                          _m353_cold.get("warm"), _m353_cold.get("max_warm"),
                          _m353_cold.get("hot"), _m353_cold.get("cold"),
                          _m353_cold.get("growth_to_trigger"),
                          "on" if _m353_cold.get("cold_storage_enabled") else "off"))
        except Exception as _m353ce:
            self._log(LogLevel.DEBUG, f"[353冷化] 可达性自检跳过: {type(_m353ce).__name__}")
        # ★493.231C r3.3c-r3：cold 门禁只在冷存启用时执行；空快照也等启动门
        if bool(getattr(self.node_pool, "_cold_storage_enabled", False)):
            self.node_pool._m231c_startup_cold_gate_or_raise()
            self.node_pool._m231c_startup_cold_postcheck()
            self._log(LogLevel.INFO,
                      f"[493.231C r3.3c-r3] startup_cold_ready: "
                      f"files={self.node_pool.count_cold_parquet_files()}")
        # ★493.231C：parquet 先入池，L1 独立快照只补缺（同 id 已被干净 parquet 占据则跳过）
        l1_nodes = self.snapshot.load_l1()
        if l1_nodes:
            _missing_l1 = []
            _skip231c = 0
            # ★493.231C r3：一次预取可物化冷集合（禁止 1,387 次循环里反复读 cold.index）
            _cold_ready = self.node_pool.materializable_cold_ids()
            for _n231c in l1_nodes:
                # has_node 只读查重（get 会激活，曾污染 1,387 条 activation_count）
                if self.node_pool.has_node(_n231c.node_id,
                                           materializable_cold_ids=_cold_ready):
                    _skip231c += 1
                else:
                    _missing_l1.append(_n231c)
            if _missing_l1:
                self.node_pool.load_batch(_missing_l1)
            for node in l1_nodes:
                self.knowledge_tree.register_path(node.space_path)
            self._log(LogLevel.INFO,
                      f"[493.231C] L1快照补缺={len(_missing_l1)}，跳过已存在={_skip231c}")
        # ★493.299 刀3a：存量悬空边扫描挪到 L1 加载完成之后（此前在 L1 之前，会漏掉 L1 那批源）
        try:
            import config as _cfg298
            _m298_real = bool(getattr(_cfg298, "M298_ORPHAN_SWEEP", False))

            def _m298_bg(_pool=self.node_pool, _real=_m298_real):
                try:
                    _pool._m298_sweep_orphan_edges(dry_run=not _real)
                except Exception as _e298:
                    self._log(LogLevel.WARNING,
                              f"[493.298] 后台清边异常: {type(_e298).__name__}: {_e298}")

            threading.Thread(target=_m298_bg, name="m298-orphan-sweep",
                             daemon=True).start()
        except Exception as _e298s:
            self._log(LogLevel.WARNING,
                      f"[493.298] 清边挂钩失败: {type(_e298s).__name__}: {_e298s}")
        # ★第158批 上-A O-A1（P0）：任务态账本恢复（重启对账）。
        #   落点已裁定——「标 running 无存活任务」此前**无持久化载体**
        #   （scheduler 纯内存 / cooldown.json 纯冷却账 / runtime_state 的 running
        #   是器官计数），故本刀新建 data/evolution/task_ledger.json。此处挂在启动
        #   恢复序列：load → 对账 → 「running 但存活 pid 已不在」者**单事务**改判
        #   interrupted + 出诊断回执（★不回放不续跑；未送达回复随附、免重做）。
        #   冷却账仅**只读核对**（不失明），绝不改写。恢复失败**不阻断启动**。
        try:
            from nucleus.evolution.task_ledger import reconcile_on_startup
            _tl_res = reconcile_on_startup()
            if _tl_res.get("reconciled"):
                self._log(LogLevel.WARNING,
                          f"任务态账本恢复: {_tl_res['reconciled']} 个任务改判 interrupted"
                          f"（标 running 但无存活任务）")
            else:
                self._log(LogLevel.DEBUG, "任务态账本恢复: 无需改判")
        except Exception as _tl_e:
            silent_exc(_tl_e, where="main.py:start 任务态账本恢复（不阻断启动）", level="debug")
        # ★第159批 上B 刀A（P1）：补丁段生命周期对账（启动期）。
        #   reconcile_patches 与 task_ledger.reconcile_on_startup **解耦**：只读写
        #   patch_lifecycle.json、不动任务态枚举（验收 c）；仅对 activated/observing
        #   超 observation_deadline 未 committed 者出诊断回执 + 标记待人工，
        #   ★绝不自动回滚（验收 b 根基）。对账失败不阻断启动。
        try:
            from nucleus.evolution.patch_lifecycle import reconcile_patches
            _pl_res = reconcile_patches()
            if _pl_res.get("overdue"):
                self._log(LogLevel.WARNING,
                          f"补丁段生命周期对账: {_pl_res['overdue']} 个补丁观察期超期"
                          f"（已出诊断回执、标记待人工，不自动回滚）")
            else:
                self._log(LogLevel.DEBUG, "补丁段生命周期对账: 无超期补丁")
        except Exception as _pl_e:
            silent_exc(_pl_e, where="main.py:start 补丁段生命周期对账（不阻断启动）", level="debug")
        # ★493.28 刀3 + 493.29 刀1：SelfIndex 顶层 build 真调用 + 落盘/启动加载。
        #   模块图已建 5282 边，但顶层 build 此前零调用（自然语言路由未走通）→ 顶层
        #   自我索引从未真正构建；且 493.28 只跑没落盘，重启即丢。此处启动期调用
        #   load_or_build：文件存在则直接加载（不重建），否则 build 并落盘。
        try:
            from nucleus.self_index.store import SelfIndexStore
            _si = SelfIndexStore().load_or_build()
            _si_src = "磁盘加载" if os.path.isfile(
                os.path.join("data", "self_index", "self_index.json")) else "重建并落盘"
            self._log(LogLevel.INFO,
                      f"SelfIndex 顶层索引就绪（{_si_src}）: "
                      f"器官={len(_si.get('organs', []))} "
                      f"事件={len(_si.get('events', {}))} "
                      f"意图={len(_si.get('intents', []))} "
                      f"身体关系={len(_si.get('body_relations', []))} "
                      f"构件={len(_si.get('components', []))}")
        except Exception as _si_e:
            silent_exc(_si_e, where="main.py:start SelfIndex.load_or_build（不阻断启动）", level="debug")
        # ★493.31 刀0：两套账**启动自愈**（真修「合并写没生效」）。
        #   493.30 的合并写只保得住「当下盘上还在」的条目；3 条 applied 在 20:07
        #   被旧版整文件覆盖抹掉后，重启 _load() 读到的是已抹掉的文件，且启动流程
        #   无任何重放动作 ⇒ applied 永远 0、sidecar vl_id 永远悬空。此处启动期
        #   经**活体单例**重放 durable sidecar，使条目活在活体内存里（后续任意
        #   _save 都带着它），幂等、失败不阻断启动。
        try:
            from nucleus.mnemosyne.ledger_selfheal import (
                selfheal_on_startup, diagnose)
            _lh_b = diagnose()
            _lh = selfheal_on_startup()
            self._log(LogLevel.INFO,
                      f"两套账启动自愈: status={_lh.get('status')} "
                      f"重放={len(_lh.get('replayed', []))} 条 | "
                      f"主账 applied {_lh_b.get('main_applied')}→"
                      f"{(_lh.get('after') or {}).get('main_applied')} | "
                      f"悬空链 {len(_lh_b.get('dangling', []))}→"
                      f"{len((_lh.get('after') or {}).get('dangling', []))}")
        except Exception as _lh_e:
            silent_exc(_lh_e, where="main.py:start 两套账启动自愈（不阻断启动）", level="debug")
        # ★493.31 刀1：影子流启动恢复。影子 writer 纯事件驱动（真实 chat /
        #   offline_local），17:30 降级窗闭合后无上游触发，重启不会自复活。此处
        #   启动期经**同一 writer** 写一行 origin=startup_reinit 的自查询探针，
        #   证明写链复活；该行明确打标、不计入「生产影子」日增。失败不阻断启动。
        try:
            from nucleus.self_index.shadow_reinit import reinit_on_startup
            _sr = reinit_on_startup()
            self._log(LogLevel.INFO,
                      f"影子流启动恢复: 写入={_sr.get('wrote')} "
                      f"行数 {_sr.get('rows_before')}→{_sr.get('rows_after')} "
                      f"proc_gen_live={_sr.get('proc_gen_live')} "
                      f"origin={_sr.get('origin')}")
        except Exception as _sr_e:
            silent_exc(_sr_e, where="main.py:start 影子流启动恢复（不阻断启动）", level="debug")
        # ★493.33 刀4：主账截断在启动期真跑一次。_save() 已把上限施加在合并写
        #   后的最终集合（此前只在 record() 截断、被合并写复活 ⇒ 实测 6015 条）。
        #   此处用活体单例触发一次落盘，保证重启后主账立即 ≤2000 条；
        #   applied / sidecar vl_id 由 _cap_entries 的 pin 逻辑保住。失败不阻断启动。
        try:
            from nucleus.mnemosyne.verification_learning_hub import (
                get_verification_learning_hub)
            _vh = get_verification_learning_hub()
            _vh._save()
            self._log(LogLevel.INFO,
                      f"主账启动截断: 落盘 {len(_vh._entries)} 条（上限 2000）")
        except Exception as _cap_e:
            silent_exc(_cap_e, where="main.py:start 主账截断（不阻断启动）", level="debug")
        # ===== ★493.52 刀2（D1 P0）：先 recover_all（回放 WAL）再 set_life_state（加载快照）=====
        #   顺序不能反：若先 set_life_state，随后 commit 会用
        #   _next_version = max(旧快照 version, WAL 最大 version) + 1 把旧快照写成更高版本，
        #   崩溃前 WAL 里的新状态被永久覆盖（数据丢失）。
        _recovery = None
        _recovered_state = None
        _readonly_gate = False
        try:
            from nucleus.state.recovery import RecoveryManager
            from nucleus.state_committer import get_state_committer
            _sc = get_state_committer()
            # ★493.60 刀5：emotion_state 也纳入恢复（独立 WAL，共用 v2 manifest）
            _committers = {"life_state": _sc}
            try:
                from nucleus.state_committer import get_emotion_committer
                _committers["emotion_state"] = get_emotion_committer()
            except Exception as _emo_e:  # noqa: BLE001
                silent_exc(_emo_e, where="main.py:start emotion committer（不阻断）",
                           level="debug")
            _recovery = RecoveryManager(_committers).recover_all()
            _life_r = (_recovery.get("states") or {}).get("life_state") or {}
            if _life_r.get("recovered"):
                _recovered_state = (_sc.read() or {}).get("state")
            # ★493.53 刀1（E8）：readonly 硬闸——global_readonly 时**跳过** set_life_state，
            #   否则旧快照会以更高版本抹掉「manifest 领先（可能丢数据）」的证据。
            _readonly_gate = bool(_recovery.get("global_readonly"))
            # ★493.53 刀3：startup_step=1（recovery）必须早于 set_life_state 的 startup_step=2
            # ★493.61 刀4：预热 7 类 fastpath 路由（冷启动 4.4s → 启动阶段吃掉，用户首调 ≤1s）
            try:
                from nucleus.self_index.fastpath import warmup_m49361
                _w = warmup_m49361()
                self._log(LogLevel.INFO,
                          f"fastpath: warmup={_w.get('elapsed_ms')}ms "
                          f"steps={_w.get('steps') or {}}")
            except Exception as _w_e:  # noqa: BLE001
                silent_exc(_w_e, where="main.py:start fastpath warmup（不阻断）",
                           level="debug")
            self._log(LogLevel.INFO,
                      f"recovery: startup_step=1 status={_recovery.get('status')} "
                      f"life_state={_life_r.get('reason')} "
                      f"version={_life_r.get('version')} "
                      f"readonly={_recovery.get('readonly')}")
            if _readonly_gate:
                self._log(LogLevel.ERROR,
                          f"recovery: 状态只读（{_recovery.get('readonly')}）→ "
                          f"跳过 life_state 快照加载，避免旧快照以更高版本抹掉崩溃证据；"
                          f"需人工介入")
        except Exception as _rec_e:
            silent_exc(_rec_e, where="main.py:start 状态恢复（不阻断启动）", level="warning")
        # ===== 新增: 恢复生命连续性状态 =====
        extra_state = self.snapshot.get_extra_state()
        if extra_state:
            life_state_info = extra_state.get("life_state")
            # ★493.52 刀2（D1）：WAL 回放出了更新状态时，优先用回放结果覆盖旧快照，
            #   否则随后的 set_life_state(旧快照) 会以更高版本把新状态覆盖回去。
            if _recovered_state and isinstance(_recovered_state, dict):
                life_state_info = {**(life_state_info or {}), **_recovered_state}
            emotion_state_info = extra_state.get("emotion_state")
            social_memory_info = extra_state.get("social_memory")
            narrative_count = extra_state.get("narrative_count")
            saved_values = extra_state.get("values")

            # ★493.53 刀1：readonly 硬闸 —— 只读时**不执行** set_life_state（不写状态）
            if life_state_info and hasattr(self, 'organs') and not _readonly_gate:
                subcon = self.organs.get("潜意识")
                if subcon and hasattr(subcon, 'set_life_state'):
                    subcon.set_life_state(life_state_info)
            elif _readonly_gate:
                self._log(LogLevel.WARNING,
                          "recovery: 只读闸生效，已跳过 set_life_state（状态文件版本保持不变）")

            if emotion_state_info and hasattr(self, 'organs'):
                hormones = self.organs.get("激素")
                if hormones and hasattr(hormones, 'set_emotion_state'):
                    hormones.set_emotion_state(emotion_state_info)
                # ===== 新增: 恢复情绪时间线 =====
                emotion_timeline_info = extra_state.get("emotion_timeline")
                if hormones and hasattr(hormones, 'set_emotion_timeline') and emotion_timeline_info:
                    hormones.set_emotion_timeline(emotion_timeline_info)
                if hormones and hasattr(hormones, 'set_social_memory') and social_memory_info:
                    hormones.set_social_memory(social_memory_info)

            if narrative_count is not None and saved_values is not None:
                narrative = self.organs.get("叙事自我") if hasattr(self, 'organs') else None
                if narrative:
                    # 恢复动态价值观
                    narrative.merge_dynamic_values(saved_values)
                    # 【生命叙事持久化】恢复周期报告
                    _saved_reports = extra_state.get("weekly_reports", [])
                    if _saved_reports:
                        narrative.set_weekly_reports(_saved_reports)
                    self._log(LogLevel.INFO,
                             f"生命连续性恢复: 叙事事件{narrative_count}条, "
                             f"价值观{list(saved_values.keys())}, "
                             f"周期报告{len(_saved_reports)}份")
        # ===== 新增: 恢复上下文数据（对话记忆/推理链/搜索经验/学习目标/代码进度）=====
        _ctx_snapshot = get_context_snapshot()
        _ctx_data = _ctx_snapshot.load_all()
        # ★第181批 刀4：启动时加载最近30条对话记忆 → 标记「近期上下文」
        #   （只读加载 + 内存缓存，零写盘；异常面由 load_recent_context 内部兜底）
        _recent_ctx = load_recent_context(limit=30)
        if _recent_ctx:
            self._log(LogLevel.INFO, f"上下文恢复: 最近{len(_recent_ctx)}条对话已标记近期上下文")
        if hasattr(self, 'inner_world') and self.inner_world:
            # 恢复对话记忆
            _conv_data = _ctx_data.get("conversation_memory", {})
            if isinstance(_conv_data, dict):
                _memories_for_user = []
                # 遍历所有用户的记忆，合并到内存中
                for _uname, _upart in _conv_data.get("users", {}).items():  # noqa: PERF102
                    _memories_for_user.extend(_upart.get("memories", []))
                if _memories_for_user:
                    self.inner_world.set_conversation_memory(_memories_for_user)
                    self._log(LogLevel.INFO, f"上下文恢复: {len(_memories_for_user)}条对话记忆已加载")

            # 恢复推理链
            _traces = _ctx_data.get("inference_trace", [])
            if _traces:
                self.inner_world.set_inference_trace(_traces)
                self._log(LogLevel.INFO, f"上下文恢复: {len(_traces)}条推理链已加载")

            # 恢复搜索经验
            _experiences = _ctx_data.get("search_experience", {})
            if _experiences:
                self.inner_world.set_search_experience(_experiences)
                self._log(LogLevel.INFO, f"上下文恢复: {len(_experiences)}条搜索经验已加载")

            # 恢复学习目标
            _goals = _ctx_data.get("learning_goals", {})
            if _goals.get("active_goal"):
                self.inner_world.set_active_learning_goal(_goals["active_goal"])
                self._log(LogLevel.INFO, "上下文恢复: 活跃学习目标已加载")
            if _goals.get("goal_queue"):
                self.inner_world.set_learning_goal_queue(_goals["goal_queue"])

            # 恢复代码理解进度
            _code_prog = _ctx_data.get("code_progress", {})
            if _code_prog.get("understood", 0) > 0:
                _progress = self.inner_world.get_code_understanding_progress()
                _progress["understood"] = _code_prog.get("understood", 0)
                _progress["total_methods"] = _code_prog.get("total_methods", 0)
                self.inner_world.set_code_understanding_progress(_progress)
                # ★L17修复：日志同口径，钳制 understood 不超过 total
                _safe_u = _code_prog.get("understood", 0)
                _safe_t = _code_prog.get("total_methods", 0)
                if _safe_t > 0:
                    _safe_u = min(_safe_u, _safe_t)
                self._log(LogLevel.INFO, f"上下文恢复: 代码理解进度{_safe_u}/{_safe_t}")
        # ===== 恢复器官额外状态（organ_states 子字典，兼容旧快照顶层键） =====
        _organ_states = extra_state.get("organ_states", {}) if extra_state else {}

        # ===== 恢复内在世界的 pending_extra_state（代码理解进度等） =====
        if hasattr(self, 'inner_world') and self.inner_world:
            _iw_extra = _organ_states.get("内在世界", {})
            if not _iw_extra and extra_state:
                _iw_extra = extra_state.get("内在世界", {})
            if _iw_extra:
                self.inner_world.set_pending_extra_state(_iw_extra)
                self._log(LogLevel.INFO, "内在世界额外状态已从快照恢复")
        # ===== pending_extra_state 恢复结束 =====

        # ===== 上下文数据恢复结束 =====
        # ===== v16.0: 恢复代码学习进度状态 =====
        # ★P1-1修复：增加空值保护，开关关闭时跳过
        if hasattr(self, 'code_learner') and self.code_learner is not None:
            _iw_extra = _organ_states.get("内在世界", {})
            if not _iw_extra and extra_state:
                _iw_extra = extra_state.get("内在世界", {})
            _cl_extra = _organ_states.get("代码学习", {})
            if not _cl_extra and extra_state:
                _cl_extra = extra_state.get("代码学习", {})
            # 兼容旧快照：代码学习进度可能在"内在世界"或"代码学习"键下
            _merged_extra = {}
            if _iw_extra:
                _merged_extra.update(_iw_extra)
            if _cl_extra:
                _merged_extra.update(_cl_extra)
            if _merged_extra:
                self.code_learner.set_pending_extra_state(_merged_extra)
                self._log(LogLevel.INFO, "代码学习进度状态已从快照恢复")
        # ===== 代码学习进度恢复结束 =====

        # ★启动优化：4个器官状态恢复并行化（线程池）
        from concurrent.futures import ThreadPoolExecutor as _TPE
        _state_tasks = []
        if hasattr(self, 'interest_model') and self.interest_model and hasattr(self.interest_model, 'load_state_snapshot'):
            _im_state = _organ_states.get("兴趣模型", {})
            if _im_state:
                _state_tasks.append(("兴趣模型", lambda: self.interest_model.load_state_snapshot(_im_state)))
        if hasattr(self, 'qica') and self.qica and hasattr(self.qica, 'load_state_snapshot'):
            _qica_state = _organ_states.get("QICA", {})
            if _qica_state:
                _state_tasks.append(("QICA", lambda: self.qica.load_state_snapshot(_qica_state)))
        if hasattr(self, 'hebbian_learner') and self.hebbian_learner and hasattr(self.hebbian_learner, 'load_state_snapshot'):
            _hb_state = _organ_states.get("赫布学习", {})
            if _hb_state:
                _state_tasks.append(("赫布学习", lambda: self.hebbian_learner.load_state_snapshot(_hb_state)))
        if hasattr(self, 'liver') and self.liver and hasattr(self.liver, 'load_state_snapshot'):
            _liver_state = _organ_states.get("肝", {})
            if _liver_state:
                _state_tasks.append(("肝", lambda: self.liver.load_state_snapshot(_liver_state)))
        # ★神经递质状态恢复
        if hasattr(self, 'neurotransmitters') and self.neurotransmitters and hasattr(self.neurotransmitters, 'load_state_snapshot'):
            _nt_state = _organ_states.get("神经递质", {})
            if _nt_state:
                try:
                    self.neurotransmitters.load_state_snapshot(_nt_state)
                    self._log(LogLevel.INFO, "神经递质状态已从快照恢复")
                except Exception as _nte:
                    self._log(LogLevel.WARNING, f"神经递质状态恢复异常: {_nte}")
        if _state_tasks:
            with _TPE(max_workers=min(4, len(_state_tasks))) as _sexec:
                _sfutures = [_sexec.submit(_fn) for _, _fn in _state_tasks]
                for (_name, _), _sf in zip(_state_tasks, _sfutures):
                    try:
                        _sf.result(timeout=10.0)
                        self._log(LogLevel.INFO, f"{_name}状态已从快照恢复(并行)")
                    except Exception as _se:
                        self._log(LogLevel.WARNING, f"{_name}状态恢复异常: {_se}")
        # ★v25.0新增：一次性清理快照中的旧噪音碎片节点
        self._cleanup_legacy_noise_nodes()
        self._inject_seed_memories()
        self._inject_seed_instincts()
        # 步骤7: 启动所有器官并注册共振条件（★两阶段：并行start + 串行注册）
        _active_organs = [(name, o) for name, o in self.organs.items() if o is not None]
        _skipped = [name for name, o in self.organs.items() if o is None]
        for name in _skipped:
            self._log(LogLevel.INFO, f"{name}已跳过（功能开关关闭）")
        # 阶段1：并行启动器官（start()仅设状态+起线程，可安全并行）
        from concurrent.futures import ThreadPoolExecutor
        _org_start_ok = 0
        with ThreadPoolExecutor(max_workers=min(8, len(_active_organs))) as _exec:
            _futures = {_exec.submit(o.start): name for name, o in _active_organs}
            for _f, _name in _futures.items():
                try:
                    _f.result(timeout=10.0)
                    _org_start_ok += 1
                except Exception as _oe:
                    self._log(LogLevel.WARNING, f"器官{_name}启动异常: {_oe}")
        self._log(LogLevel.INFO, f"器官并行启动完成: {_org_start_ok}/{len(_active_organs)} 个")

        # ★P1: 初始化混合并行调度器（CPU密集型多进程真正并行 + IO密集型多线程）
        try:
            from nucleus.HybridParallelScheduler import get_hybrid_scheduler
            _hs = get_hybrid_scheduler()
            _hs._ensure_pools()  # 主动初始化进程池和线程池
            _stats = _hs.get_stats()
            self._log(LogLevel.INFO,
                     f"混合并行调度器初始化: 进程={_stats['process_workers']}个 "
                     f"(物理核={_stats['physical_cores']}), 线程={_stats['thread_workers']}个, "
                     f"内存={_stats['memory_gb']}GB")
        except Exception as _hs_e:
            self._log(LogLevel.WARNING, f"混合并行调度器初始化失败: {_hs_e}")
        # ★P1: 初始化结构化并行调度器（任务组隔离+协调者汇总+完整生命周期日志）
        try:
            from nucleus.StructuredParallelScheduler import (
                get_structured_parallel_scheduler,
            )
            _sps = get_structured_parallel_scheduler()
            _sps_stats = _sps.get_stats()
            self._log(LogLevel.INFO,
                     f"结构化并行调度器初始化: 任务组隔离+协调者模式, "
                     f"历史任务组={_sps_stats['total_groups']}个")
        except Exception as _sps_e:
            self._log(LogLevel.WARNING, f"结构化并行调度器初始化失败: {_sps_e}")
        # 阶段2：串行注册共振条件（InfoField注册需保序）
        for organ_name, organ in _active_organs:
            try:
                cond_ids = []
                for cond in organ.get_resonance_conditions():
                    cid = self.info_field.register_condition(
                        organ_name=cond["organ_name"],
                        event_types=cond.get("event_types", []),
                        min_priority=cond.get("min_priority", 1),
                        handler=organ.on_pulse,
                    )
                    cond_ids.append(cid)
                # ★阶段三子任务1：自动为所有器官订阅time.tick事件（受ENABLE_TIME_CORE开关保护）
                try:
                    import config as _cfg_time2
                    if getattr(_cfg_time2, "ENABLE_TIME_CORE", False):
                        from nucleus.const import SystemEvent
                        _tick_cid = self.info_field.register_condition(
                            organ_name=organ_name,
                            event_types=[SystemEvent.TIME_TICK],
                            min_priority=1,
                            handler=organ.on_pulse,  # _handle_pulse_safe会拦截并走on_time_tick
                        )
                        cond_ids.append(_tick_cid)
                except Exception as _tick_err2:
                    self._log(LogLevel.DEBUG, f"{organ_name} time.tick订阅失败: {_tick_err2}")
                organ.set_registered_cond_ids(cond_ids)
                self._log(LogLevel.DEBUG, f"{organ_name}共振条件已注册({len(cond_ids)}个)")
            except Exception as _re:
                self._log(LogLevel.WARNING, f"{organ_name}共振条件注册失败: {_re}")
        self._log(LogLevel.INFO, f"器官共振条件注册完成: {len(_active_organs)} 个器官")

        # ★启动优化：启动蒸馏异步化（不阻塞启动流程）
        try:
            from nucleus.mnemosyne.verification_learning_hub import (
                get_verification_learning_hub,
            )
            def _run_distill():
                try:
                    get_verification_learning_hub().run_startup_distill()
                except Exception as _se:
                    silent_exc(_se, "main.py:2050", level="debug")
            _distill_t = threading.Thread(target=_run_distill, name="启动蒸馏", daemon=True)
            _distill_t.start()
        except Exception as _se:
            silent_exc(_se, "main.py:2054", level="debug")

        # ★v24.0新增：注册自动保存事件处理器
        self._auto_save_cond_id = self.info_field.register_condition(
            organ_name="framework_auto_save",
            event_types=["snapshot.auto_save"],
            min_priority=1,
            handler=lambda p: self._on_auto_save(p)
        )
        # ★FIX(问题3): 注册动机约束订阅，使压力约束真正闭合到自我修改闸门
        self._self_modify_forbidden_until = 0.0
        self._constraint_cond_id = self.info_field.register_condition(
            organ_name="framework_self_modify_gate",
            event_types=["constraint.self_modify_forbidden", "constraint.aggressive_restructure_forbidden"],
            min_priority=1,
            handler=lambda p: self._on_self_modify_constraint(p)
        )
        # ★FIX(问题3续): 注册动机冲动订阅，使动机强度有明确订阅方并落盘可检索
        self._latest_motivation_urge = None
        self._motivation_urge_cond_id = self.info_field.register_condition(
            organ_name="framework_motivation_consumer",
            event_types=["motivation.urge"],
            min_priority=1,
            handler=lambda p: self._on_motivation_urge(p)
        )
        # ★FIX(激素无响应): 注册激素情绪输出订阅，使情绪检测真正有下游消费方
        self._latest_emotion = None
        self._emotion_cond_id = self.info_field.register_condition(
            organ_name="framework_emotion_consumer",
            event_types=["hormones.emotion_detected", "hormones.care_needed"],
            min_priority=1,
            handler=lambda p: self._on_emotion_signal(p)
        )
        # ★FIX(M4): 注册硬件启动计划的消费方
        self._latest_launch_plan = None
        self._launch_plan_cond_id = self.info_field.register_condition(
            organ_name="framework_launch_plan_consumer",
            event_types=["hardware.launch_plan"],
            min_priority=1,
            handler=lambda p: self._on_launch_plan(p)
        )
        # ===== 【自主健康守护】启动时执行一次系统健康诊断（★异步，不阻塞启动） =====
        try:
            _health_t = threading.Thread(
                target=self._startup_health_check,
                name="启动健康诊断",
                daemon=True
            )
            _health_t.start()
            self._log(LogLevel.INFO, "启动健康诊断已异步启动（后台线程，不阻塞启动）")
        except Exception as _he:
            self._log(LogLevel.WARNING, f"启动健康诊断异步启动失败，降级为同步: {_he}")
            self._startup_health_check()
        # ===== 自主健康守护结束 =====

        # ===== 【第五阶段·自主进化闭环】EvolutionLoop定期调用（★异步，不阻塞启动） =====
        try:
            from nucleus.evolution.EvolutionLoop import EvolutionLoop
            self.evolution_loop = EvolutionLoop(project_root=os.getcwd())
            self._evolution_loop_running = True
            self._evolution_loop_count = 0
            # ★PHASE12-P1-6（2026-09-06）：拆分两个语义不同的计数器。
            #   原只有一个 _evolution_loop_count，在循环体开头无条件 +1，
            #   于是「空转一轮」「异常一轮」「真正修了一轮」在日志里长得一模一样，
            #   无法回答「自主进化到底尝试过几次」——这正是内部协作者 N1
            #   （「修复完成 0/N，通过率 0%」无法判断是没干活还是干了没成）的延痛。
            #   现拆为两个口径，互不干扰：
            #     _evolution_loop_count   = 循环轮次（进入即计，含空转与异常）
            #     _evolution_attempt_count = 实际触发修复流程的轮次（有 problems 才计）
            #   二者差值即「空转/异常轮次」，可直接观测进化闭环的有效率。
            self._evolution_attempt_count = 0
            self._evolution_empty_rounds = 0   # 发现 0 个问题的轮次

            def _evolution_loop_worker():
                """自主进化循环工作线程：每30分钟发现一次问题。"""
                import random as _rd61e  # ★第61批 T2：函数内导入（规避 E402）
                import time as _time
                # ★主线第61批 T2/P1：随机轮间隔（默认 20~40 分钟，±10 分钟抖动），
                #   避免固定 1800s 与第180次心跳（T+30 分钟，4 任务重叠）精确撞车。
                #   灰度：ENABLE_RANDOM_INITIAL_DELAY=False → 恒为 1800s（复现旧行为）。
                _m61_evo_on = bool(getattr(config, "ENABLE_RANDOM_INITIAL_DELAY", True))
                _m61_evo_lo, _m61_evo_hi = 1200.0, 2400.0
                try:
                    _m61_evo_lo = float(config.get_task_offset("evolution_initial_delay_min", 1200))
                    _m61_evo_hi = float(config.get_task_offset("evolution_initial_delay_max", 2400))
                except Exception as _m61_evo_cfg_e:
                    self._log(LogLevel.DEBUG,
                              f"[自主进化] 首跑延迟范围读取失败，使用默认: "
                              f"{type(_m61_evo_cfg_e).__name__}: {_m61_evo_cfg_e}")
                _m61_evo_next = (_rd61e.uniform(_m61_evo_lo, _m61_evo_hi)
                                 if _m61_evo_on else 1800.0)
                self._log(LogLevel.INFO,
                          f"[自主进化] 循环已启动（首跑延迟{_m61_evo_next:.0f}秒，每30分钟一轮）")
                while getattr(self, '_evolution_loop_running', False):
                    try:
                        # ★第61批 T2：每轮重新取随机间隔，避免长期与心跳任务共振
                        _ctrl = self.controller if self is not None else None
                        if _ctrl is not None and hasattr(_ctrl, "wait_heartbeat_pulse"):
                            _ctrl.wait_heartbeat_pulse(_m61_evo_next)
                        else:
                            _time.sleep(_m61_evo_next)
                        if _m61_evo_on:
                            _m61_evo_next = _rd61e.uniform(_m61_evo_lo, _m61_evo_hi)
                        if not getattr(self, '_evolution_loop_running', False):
                            break
                        # GIL-dependent atomic increment (safe on CPython 3.11/3.12, review before free-threaded migration)
                        # NOTE: 单线程自增，当前无并发风险；free-threaded迁移时需加锁（★A2）
                        self._evolution_loop_count += 1
                        self._log(LogLevel.INFO,
                                 f"[自主进化] 第{self._evolution_loop_count}轮问题发现开始...")
                        # ★PHASE13-P1-2（2026-09-07）：把硬编码 max_issues=20 接回配置。
                        #   上一批（PHASE12-P1-1）把 executor 侧的吞吐上限外置到了
                        #   EVOLUTION_CONFIG，却漏了此处这个**真正的源头**——
                        #   候选池大小仍写死 20，于是「发现 17 个」的真实来源是
                        #   discover_all_issues 三源限流后的 unique[:20]，
                        #   并不是什么硬编码 17。这是内部协作者上一批的疏漏，特此补上。
                        #   同时放大候选池：P1-3 的僵尸冷却会先剔除不可修问题，
                        #   池子太小会导致过滤后填不满 12 步名额。
                        try:
                            import config as _evo_cfg
                            _discover_max = int(
                                getattr(_evo_cfg, "EVOLUTION_CONFIG", {})
                                .get("discover_max_issues", 60))
                        except Exception as e:
                            _discover_max = 60
                            logging.getLogger("pulse").warning(f"进化发现上限回退失败(沿用60): {type(e).__name__}: {e}")
                        _raw = self.evolution_loop.discover_all_issues(
                            log_file="logs/pulse.log",
                            max_issues=_discover_max,
                            include_code_review=True,
                        )
                        # ★R1修复（P0）：discover_all_issues 返回的是
                        #   {"issues": [...], "summary": {...}} 字典
                        #   （见 nucleus/evolution/EvolutionLoop.py:115-122），
                        #   而此处原代码直接把它当 list 使用，造成两个后果：
                        #   1) len(dict) == 2，日志恒显示"发现2个问题"，
                        #      真实问题数被永久掩盖（本轮实为0个也显示2个）；
                        #   2) 该 dict 被传入 repair_with_distillation 后，
                        #      在 _plan_multi_step_repair 的
                        #      `for _issue in issues`（SafeEvolutionExecutor.py:2114）
                        #      遍历字典得到的是**键名字符串** "issues"/"summary"，
                        #      随后 _issue.get("file","") 抛出
                        #      'str' object has no attribute 'get'
                        #      → 自主进化每30分钟崩溃一次（7小时13次，功能完全失效）。
                        #   此处统一归一化为 list[dict]，并兼容两种返回形态。
                        if isinstance(_raw, dict):
                            _issues = _raw.get("issues", []) or []
                        elif isinstance(_raw, (list, tuple)):
                            _issues = list(_raw)
                        else:
                            _issues = []
                        _issue_count = len(_issues)
                        if _issue_count <= 0:
                            self._evolution_empty_rounds += 1
                        self._log(LogLevel.INFO,
                                 f"[自主进化] 第{self._evolution_loop_count}轮完成: "
                                 f"发现{_issue_count}个问题"
                                 f"（累计{self._evolution_loop_count}轮/"
                                 f"空转{self._evolution_empty_rounds}轮/"
                                 f"已尝试修复{self._evolution_attempt_count}轮）")
                        if _issues and _issue_count > 0:
                            # 触发修复流程
                            # ★PHASE12-P1-6：只有真正进入修复才计 attempt，
                            #   与「循环轮次」区分开，让闭环有效率可被直接观测。
                            self._evolution_attempt_count += 1
                            try:
                                from nucleus.reasoning.SafeEvolutionExecutor import (
                                    get_safe_evolution_executor,
                                )
                                # ★9-问题1修复：repair_with_distillation 需要 self_inspector
                                #   才能读取问题代码片段（get_method_body）。原调用只传
                                #   _issues，导致 self_inspector 为 None → :588 的
                                #   `if self_inspector and _organ and _method` 恒不成立
                                #   → 代码片段永远取不到 → 修复被静默跳过。
                                #   现显式传入，让问题1接入的 self_inspector 源能被真正修复。
                                try:
                                    from nucleus.self_inspector import (
                                        get_self_inspector,
                                    )
                                    _inspector = get_self_inspector()
                                except Exception as e:
                                    _inspector = None
                                    logging.getLogger("pulse").warning(f"代码审查器初始化失败(跳过): {type(e).__name__}: {e}")
                                _executor = get_safe_evolution_executor()
                                _result = _executor.repair_with_distillation(
                                    _issues, self_inspector=_inspector)
                                # ★T3修复：原日志只显示 repaired/pass_rate，
                                #   而当问题缺少 organ/method 导致代码片段取不到时，
                                #   修复会被静默跳过，这里只能看到「0/N, 0%」，
                                #   无法判断是「修复失败」还是「压根没尝试」（内部协作者 N1 的痛点）。
                                #   补上处理数与跳过数，让「没干活」和「干了没成」可区分。
                                _repaired = _result.get('repaired', 0)
                                _skipped = _result.get('skipped_no_snippet', 0)
                                # ★PHASE13-P1-1：取真实原因分布。
                                #   skipped_no_snippet 如今只含「真拿不到代码片段」，
                                #   其余原因（待审批/安全拦截/转LLM/去重）在
                                #   skip_reasons 里，必须分开说，不能再混为一谈。
                                _skip_reasons = (_result.get('skip_reasons', {})
                                                 or {})
                                # ★493.284 D2：双口径（可修 X / 发现 Y）
                                _m284_eligible = int(_result.get(
                                    'eligible_found', _issue_count) or 0)
                                _m284_found = int(_result.get(
                                    'found', _issue_count) or 0)
                                _m284_rate = ((_repaired / _m284_eligible)
                                              if _m284_eligible else 0.0)
                                _log_line = (f"[自主进化] 修复完成: "
                                             f"{_repaired}/{_m284_eligible}个"
                                             f"（可修{_m284_eligible} / 发现{_m284_found}），"
                                             f"通过率={_m284_rate:.0%}（可修口径），"
                                             f"处理{_result.get('processed', 0)}个")
                                if _skipped:
                                    _log_line += (f"（{_skipped}个因缺少organ/method"
                                                  f"无法定位代码）")
                                if _skip_reasons:
                                    _rs = "，".join(
                                        f"{_k}×{_v}" for _k, _v in sorted(
                                            _skip_reasons.items(),
                                            key=lambda kv: -kv[1]))
                                    _log_line += f"；未修复原因: {_rs}"
                                if not _repaired and not _skipped and _skip_reasons:
                                    _log_line += "（均为已知不可自动修复项，非修复失败）"
                                # ★PHASE12 可观测性：把第 2 批三项修复的效果打进主日志，
                                #   否则改了也看不见——内部协作者读日志时无从判断门禁有没有生效。
                                _llm_gated = _result.get('llm_skipped_pending', 0)
                                if _llm_gated:
                                    _log_line += (f"；LLM门禁拦截{_llm_gated}次"
                                                  f"（已有待审批补丁，避免重复调用）")
                                _renamed = _result.get('type_alias_renamed', 0)
                                if _renamed:
                                    _log_line += (f"；修正{_renamed}个类型名笔误")
                                self._log(LogLevel.INFO, _log_line)
                            except Exception as _re:
                                self._log(LogLevel.WARNING,
                                         f"[自主进化] 修复流程异常: {_re}")
                    except Exception as _e:
                        self._log(LogLevel.WARNING,
                                 f"[自主进化] 循环异常: {_e}")
                        _time.sleep(60)  # 异常后等待1分钟再重试

            _evolution_t = threading.Thread(
                target=_evolution_loop_worker,
                name="自主进化循环",
                daemon=True,
            )
            _evolution_t.start()
            self._log(LogLevel.INFO,
                     "自主进化循环已启动（每30分钟自动发现问题并修复）")
        except Exception as _evo_e:
            self._log(LogLevel.WARNING,
                     f"自主进化循环启动失败（不影响主链路）: {_evo_e}")
            self.evolution_loop = None
        # ===== 自主进化闭环结束 =====

        # ===== 【直觉冷启动】导入直觉种子模式 =====
        try:
            if hasattr(self, 'risk_perception') and self.risk_perception:
                self.risk_perception.seed_intuition_patterns()
        except Exception as _se:
            silent_exc(_se, "main.py:2299", level="debug")
        # ===== 直觉冷启动结束 =====

        # ===== 启动同步确认：验证所有器官的共振条件已正确注册 =====
        _active_conditions = self.info_field.get_stats().get("active_conditions", 0)
        _expected_organs = len([o for o in self.organs.values() if o is not None])
        if _active_conditions < _expected_organs:
            self._log(LogLevel.WARNING,
                     f"启动同步检查: 活跃条件数({_active_conditions})少于器官数({_expected_organs})，"
                     f"差值={_expected_organs - _active_conditions}个，可能存在注册时序问题")
        else:
            self._log(LogLevel.INFO,
                     f"启动同步确认: 全部{_active_conditions}个活跃条件已注册，与{_expected_organs}个器官一致 ✅")
        # ===== 启动同步确认结束 =====

        # 步骤9: 发布全局 system.boot 脉冲
        boot_pulse = self.pulse_core.emit(
            source_organ="main",
            event_type=SystemEvent.BOOT,
            payload={"version": config.SYSTEM_VERSION, "time": time.time()},
            priority=10,
            layer=PulseLayer.L0_LIFELINE,  # v9.5: L0生命线层
        )
        self.info_field.publish(boot_pulse)

        # ★FIX(M4): 启动时触发一次硬件评估，使硬件启动器不再死器官
        try:
            _assess_pulse = self.pulse_core.emit(
                source_organ="main",
                event_type="hardware.assess",
                payload={},
                priority=3,
                layer="L3",
            )
            self.info_field.publish(_assess_pulse)
        except Exception as _se:
            silent_exc(_se, "main.py:2335", level="debug")

        # 步骤10: 系统就绪，输出状态摘要
        stats_node = self.node_pool.get_stats()
        stats_field = self.info_field.get_stats()
        self._log(LogLevel.INFO, f"✅ {config.SYSTEM_NAME} 已就绪")
        instinct_count = stats_node.get('instinct_count', 0)
        self._log(LogLevel.INFO,
                  f"知识节点: {stats_node['total_nodes']} "
                  f"(热{stats_node['hot_count']}/温{stats_node['warm_count']}/冷{stats_node['cold_count']}"
                  f"/本能{instinct_count})")
        self._log(LogLevel.INFO,
                  f"信息场: {stats_field['total_published']}次发布 "
                  f"{stats_field['active_conditions']}个活跃条件 "
                  f"(分层调度: {len(stats_field.get('layer_pools', {}))}层线程池)")
        self._log(LogLevel.INFO, f"知识树: {self.knowledge_tree.get_stats()['total_paths']}条路径")
        # ===== P1预埋启用: 输出数字生命注册表标识 =====
        registry = getattr(config, 'DIGITAL_LIFE_REGISTRY', {})
        instance_id = registry.get("instance_id", "TTP-001-UNKNOWN")
        global_id = registry.get("global_personality_id", "TTP-001")
        self._log(LogLevel.INFO, f"数字生命标识: 全局人格={global_id}, 实例={instance_id}")
        try:
            # ★493.340 刀5：注入点后移到 function_loader.load_all() 之后（监听器已注册）
            from nucleus.mnemosyne.ContextSnapshot import get_context_snapshot as _gcs338
            _gcs338().start_periodic_flush(
                getattr(self, "inner_world", None),
                getattr(self, "self_awareness", None))
        except Exception as _e338s:
            silent_exc(_e338s, "main.PulseFramework.start[338]", level="warning")
        self._log(LogLevel.INFO, "等待交互...")
        _m482_safe_startup_blank_line()

    # ========================================================================
    # 框架优雅退出（v9.5增强: InfoField线程池关闭）
    # ========================================================================

    def _m387_release_aux_pools(self) -> None:
        """★493.387 刀6：退出前有界回收 dns49398 / gw_guidance 两池（任一失败不阻断另一）。"""
        try:
            from nucleus.ssrf_guard import shutdown_dns_pool as _sdns387
            _sdns387()
        except Exception as _e_dns387:
            silent_exc(_e_dns387, "main.m387.release_dns_pool", level="debug")
        try:
            _iw387 = getattr(self, "inner_world", None)
            _sg387 = getattr(_iw387, "shutdown_guidance_pool", None) if _iw387 is not None else None
            if callable(_sg387):
                _sg387()
        except Exception as _e_gw387:
            silent_exc(_e_gw387, "main.m387.release_guidance_pool", level="debug")

    def stop(self):
        """优雅退出：停止所有器官、保存快照、关闭信息场线程池、输出运行统计"""
        _stop_t0 = time.time()
        self._log(LogLevel.INFO, "收到退出信号，开始优雅关闭...")

        # ===== 修复：在停止器官之前先保存上下文数据 =====
        try:
            _ctx_snapshot = get_context_snapshot()
            _ctx_snapshot.stop_periodic_flush()
            _ctx_result = _ctx_snapshot.save_all(
                inner_world=self.inner_world if hasattr(self, 'inner_world') else None,
                self_awareness=self.self_awareness if hasattr(self, 'self_awareness') else None
            )
            self._log(LogLevel.INFO, f"上下文保存: 对话记忆={_ctx_result['conversation_memory']} "
                     f"推理链={_ctx_result['inference_trace']} "
                     f"搜索经验={_ctx_result['search_experience']} "
                     f"学习目标={_ctx_result['learning_goals']} "
                     f"代码进度={_ctx_result['code_progress']}")
        except Exception as _ctx_e:
            self._log(LogLevel.WARNING, f"上下文保存异常: {_ctx_e}")
        # ===== 上下文提前保存结束 =====

        # ★P1-5修复：先给所有器官发STOP脉冲，再依次停止
        self._log(LogLevel.INFO, "发送停止脉冲到所有器官...")
        if self.info_field and self.pulse_core:
            stop_pulse = self.pulse_core.emit(
                source_organ="main",
                event_type=SystemEvent.STOP,
                priority=10,
                layer=PulseLayer.L0_LIFELINE,
            )
            self.info_field.publish(stop_pulse)

        # 等待异步脉冲被分发处理
        time.sleep(0.3)

        self._running = False

        # ★终止优化：器官停止并行化（心脏最后停）
        # ★v25.1 P0修复: 添加每个器官停止耗时日志 + 避免with上下文管理器阻塞
        from concurrent.futures import ThreadPoolExecutor as _TPE
        _stop_tasks = []
        for organ_name, organ in list(self.organs.items()):
            if organ_name == "心脏":
                continue  # 心脏最后停
            if organ and getattr(organ, "is_running", False):
                _stop_tasks.append((organ_name, organ))
        if _stop_tasks:
            _stopexec = _TPE(max_workers=min(8, len(_stop_tasks)), thread_name_prefix="m387_stop_organs")
            _sfutures = {}
            _stop_start = time.time()
            for _name, _o in _stop_tasks:
                def _stop_with_log(_n=_name, _organ=_o):
                    _t0 = time.time()
                    try:
                        _organ.stop()
                        _dur = time.time() - _t0
                        if _dur > 3.0:
                            self._log(LogLevel.WARNING,
                                     f"器官停止耗时较长: {_n} ({_dur:.1f}s)")
                        else:
                            self._log(LogLevel.DEBUG,
                                     f"器官停止完成: {_n} ({_dur:.2f}s)")
                    except Exception as _se:
                        self._log(LogLevel.WARNING,
                                 f"器官{_n}停止异常: {_se} (耗时{time.time()-_t0:.1f}s)")
                _sfutures[_name] = _stopexec.submit(_stop_with_log)
            # 等待所有器官停止，每个最多等15秒
            for _name, _sf in _sfutures.items():
                try:
                    _sf.result(timeout=15.0)
                except Exception:
                    self._log(LogLevel.WARNING,
                             f"器官{_name}停止超时(>15s)，将在后台强制结束")
            # 不使用with上下文管理器，避免卡住的线程阻塞整个退出
            _stopexec.shutdown(wait=False)
            _jdead = time.time() + 1.0
            for _jt in list(getattr(_stopexec, "_threads", ()) or ()):
                _jrem = _jdead - time.time()
                if _jrem <= 0:
                    break
                try:
                    _jt.join(timeout=min(0.25, _jrem))
                except Exception as _je:
                    silent_exc(_je, "main.stop.m387_stopexec_join", level="debug")
            self._log(LogLevel.INFO,
                     f"器官并行停止完成: {len(_stop_tasks)}个 "
                     f"(耗时{time.time()-_stop_start:.1f}s, 总耗时{time.time()-_stop_t0:.1f}s)")
            # ★380刀4（T-380-优雅停）：器官停完立刻置停止位 —— 后台长睡循环（自主意图等）当场退出，
            #   不再"业务循环又跑一轮"；收尾 flush 在后面的 finally 里照常执行。
            _M380_STOP.set()

        # ★P0-1修复：器官停止后立即停止记忆验证后台线程（冷节点召回/记忆验证），
        # 避免退出期间后台线程仍在读写node_pool，与快照保存争抢锁导致退出挂起
        if hasattr(self, 'node_pool') and self.node_pool:
            try:
                self.node_pool.stop_memory_verification_loop()
                self._log(LogLevel.INFO, "记忆验证后台线程已停止")
            except Exception as _bg_e:
                self._log(LogLevel.WARNING, f"停止记忆验证线程异常: {_bg_e}")

        # 最后停止心脏
        if hasattr(self, 'heart') and self.heart and self.heart.is_running:
            self.heart.stop()

        # ★修复P0-4: 反注册所有器官的共振条件，防止 stop 后残留脉冲仍调用已停止器官（幽灵处理），
        # 以及同实例 stop→start 时同一处理器被注册成两份（双倍分发）
        if hasattr(self, 'info_field') and self.info_field:
            for _on, _og in list(self.organs.items()):
                _ids = _og.get_registered_cond_ids()
                if _ids:
                    for _cid in _ids:
                        self.info_field.unregister_condition(_cid)
                    _og.clear_registered_cond_ids()
            # ★FIX: 反注册自动保存条件，避免 stop→start 重复注册导致重复自动保存
            _auto_save_cid = getattr(self, "_auto_save_cond_id", None)
            if _auto_save_cid:
                self.info_field.unregister_condition(_auto_save_cid)
                self._auto_save_cond_id = None
            # ★FIX: 反注册自我修改约束条件
            _constraint_cid = getattr(self, "_constraint_cond_id", None)
            if _constraint_cid:
                self.info_field.unregister_condition(_constraint_cid)
                self._constraint_cond_id = None
            # ★FIX: 反注册动机冲动订阅
            _urge_cid = getattr(self, "_motivation_urge_cond_id", None)
            if _urge_cid:
                self.info_field.unregister_condition(_urge_cid)
                self._motivation_urge_cond_id = None
            # ★FIX: 反注册激素情绪订阅
            _emotion_cid = getattr(self, "_emotion_cond_id", None)
            if _emotion_cid:
                self.info_field.unregister_condition(_emotion_cid)
                self._emotion_cond_id = None
            # ★FIX: 反注册硬件启动计划订阅
            _launch_cid = getattr(self, "_launch_plan_cond_id", None)
            if _launch_cid:
                self.info_field.unregister_condition(_launch_cid)
                self._launch_plan_cond_id = None
            self._log(LogLevel.INFO, "已反注册所有器官共振条件")

        # ===== 新增: 收集生命连续性状态（★并行化） =====
        extra_state = {}
        from concurrent.futures import ThreadPoolExecutor as _TPE2
        _collect_results: dict[str, Any] = {}

        def _collect_subcon():
            if hasattr(self, 'organs'):
                subcon = self.organs.get("潜意识")
                if subcon and hasattr(subcon, 'get_life_state'):
                    return subcon.get_life_state()
            return None

        def _collect_hormones():
            if hasattr(self, 'organs'):
                hormones = self.organs.get("激素")
                if hormones:
                    _result = {}
                    if hasattr(hormones, '_current_emotion'):
                        _result["emotion_state"] = {
                            "emotion": hormones.get_current_emotion(),
                            "intensity": hormones.get_emotion_intensity(),
                        }
                    if hormones.emotion_timeline:
                        _result["emotion_timeline"] = hormones.emotion_timeline[-5:]
                    _result["social_memory"] = hormones.social_memory
                    return _result
            return None

        def _collect_narrative():
            if hasattr(self, 'organs'):
                narrative = self.organs.get("叙事自我")
                if narrative:
                    _result = {
                        "narrative_count": len(narrative.narrative_events),
                        "values": getattr(narrative, 'dynamic_values', {}),
                    }
                    if narrative.weekly_reports:
                        _recent_reports = narrative.weekly_reports[-5:]
                        _result["weekly_reports"] = [
                            {
                                "id": r.get("id", ""),
                                "timestamp": r.get("timestamp", 0),
                                "summary": r.get("summary", "")[:300],
                                "values": r.get("values", {}),
                                "values_changed": r.get("values_changed", {}),
                                "life_stage": r.get("life_stage", ""),
                            }
                            for r in _recent_reports
                        ]
                    return _result
            return None

        with _TPE2(max_workers=3, thread_name_prefix="m387_collect_state") as _cexec:
            _cf1 = _cexec.submit(_collect_subcon)
            _cf2 = _cexec.submit(_collect_hormones)
            _cf3 = _cexec.submit(_collect_narrative)
            try:
                _r1 = _cf1.result(timeout=5.0)
                if _r1:
                    extra_state["life_state"] = _r1
            except Exception as _se:
                silent_exc(_se, "main.py:2552", level="debug")
            try:
                _r2 = _cf2.result(timeout=5.0)
                if _r2:
                    extra_state.update(_r2)
            except Exception as _se:
                silent_exc(_se, "main.py:2558", level="debug")
            try:
                _r3 = _cf3.result(timeout=5.0)
                if _r3:
                    extra_state.update(_r3)
            except Exception as _se:
                silent_exc(_se, "main.py:2564", level="debug")
        self.snapshot.set_extra_state(extra_state)
        # ★神经递质状态持久化
        if hasattr(self, 'neurotransmitters') and self.neurotransmitters:
            try:
                _nt_state = self.neurotransmitters.get_state_snapshot()
                if _nt_state:
                    self.snapshot.merge_organ_extra_state("神经递质", _nt_state)
            except Exception as _se:
                silent_exc(_se, "main.py:2573", level="debug")
        # 合并内在世界的额外状态
        if hasattr(self, 'inner_world') and self.inner_world:
            try:
                _iw_state = self.inner_world.get_pending_extra_state()
                if _iw_state:
                    self.snapshot.merge_organ_extra_state("内在世界", _iw_state)
            except Exception as _se:
                silent_exc(_se, "main.py:2581", level="debug")
        # ★v16.0: 收集代码学习器官的进度状态
        if hasattr(self, 'code_learner') and self.code_learner is not None:
            try:
                _cl_state = self.code_learner.get_pending_extra_state()
                if _cl_state:
                    self.snapshot.merge_organ_extra_state("代码学习", _cl_state)
            except Exception as _se:
                silent_exc(_se, "main.py:2589", level="debug")
        # ★FIX(规则4): 收集兴趣模型/QICA领域库/赫布连接三处常驻状态，随快照持久化
        try:
            if hasattr(self, 'interest_model') and self.interest_model and hasattr(self.interest_model, 'get_state_snapshot'):
                _im_state = self.interest_model.get_state_snapshot()
                if _im_state:
                    self.snapshot.merge_organ_extra_state("兴趣模型", _im_state)
        except Exception as _se:
            silent_exc(_se, "main.py:2597", level="debug")
        try:
            if hasattr(self, 'qica') and self.qica and hasattr(self.qica, 'get_state_snapshot'):
                _qica_state = self.qica.get_state_snapshot()
                if _qica_state:
                    self.snapshot.merge_organ_extra_state("QICA", _qica_state)
        except Exception as _se:
            silent_exc(_se, "main.py:2604", level="debug")
        try:
            if hasattr(self, 'hebbian_learner') and self.hebbian_learner and hasattr(self.hebbian_learner, 'get_state_snapshot'):
                _hb_state = self.hebbian_learner.get_state_snapshot()
                if _hb_state:
                    self.snapshot.merge_organ_extra_state("赫布学习", _hb_state)
        except Exception as _se:
            silent_exc(_se, "main.py:2611", level="debug")
        # ★F2：持久化肝脏融合/压缩冷却计时器，避免重启后冷却失效导致重试风暴
        try:
            if hasattr(self, 'liver') and self.liver and hasattr(self.liver, 'get_state_snapshot'):
                _liver_state = self.liver.get_state_snapshot()
                if _liver_state:
                    self.snapshot.merge_organ_extra_state("肝", _liver_state)
        except Exception as _se:
            silent_exc(_se, "main.py:2619", level="debug")
        # ★P4修复（退出挂起）：保存快照前先关闭并行调度线程池与探查器。
        # 背景：大脑皮层并行审查/探查任务提交到 parallel_scheduler 线程池，退出时若仍在写
        # node_pool，会与 snapshot.save() 争抢锁导致退出挂起（10:16 重启需强制退出）。
        # 先关池可让排队中任务不再执行；再加下方 90s 超时保护兜底任意阻塞。
        try:
            from nucleus.parallel_scheduler import shutdown_parallel_scheduler
            shutdown_parallel_scheduler()
            from nucleus.self_inspector import shutdown_self_inspector
            shutdown_self_inspector()
        except Exception as _se:
            silent_exc(_se, "main.py:2630", level="debug")

        # ★P0-1修复：快照保存前提前关闭推理进程池，避免保存期间仍有任务提交导致子进程异常
        try:
            from nucleus.reasoning.ReasoningWorkerPool import get_reasoning_pool
            _pool = get_reasoning_pool()
            if _pool:
                _pool.shutdown()
                self._log(LogLevel.INFO, f"推理进程池已提前关闭 (耗时{time.time()-_stop_t0:.1f}s)")
        except Exception as _se:
            silent_exc(_se, "main.py:2640", level="debug")

        self._log(LogLevel.INFO, f"开始保存快照 (耗时{time.time()-_stop_t0:.1f}s)")

        # 保存快照（★P4修复：90s 超时保护，防任意后台阻塞导致退出挂起）
        try:
            import threading as _save_th

            def _do_save_snapshots():
                try:
                    # ★P0-1修复(2026-09-03)：退出时强制全量保存。
                    # 增量保存8700节点需170s(读全文件+解析+写回)，全量仅9s，
                    # 退出时距上次全量保存近会触发增量导致90s超时。
                    _ok = self.snapshot.save(force_full=True)
                    # ★493.211C：退出落盘——索引/墓碑与内存对齐，供 212 compaction 使用
                    self._m211_exit_flush_cold()
                    _l1 = self.snapshot.save_l1()
                    _inst = True
                    if hasattr(self, 'instinct_snapshot') and self.instinct_snapshot:
                        _inst = self.instinct_snapshot.save(force_full=True)
                    # ★493.168 刀2：save/save_l1 都返回 bool；False 不得当成功（仍继续往下走，不中断退出流程）
                    if not (_ok and _l1 and _inst):
                        self._log(LogLevel.WARNING,
                                  f"退出保存返回失败: snapshot={_ok} l1={_l1} instinct={_inst}")
                except Exception as _e:
                    self._log(LogLevel.WARNING, f"快照保存异常: {_e}")

            _t = _save_th.Thread(target=_do_save_snapshots, name="exit-snapshot-save", daemon=True)
            _t.start()
            # ★第80批 T3：退出前强制等完整全量保存完成（删除"数据由下次启动增量恢复"无实物承诺）。
            #   join 超时放大到 300s，确保大快照也能落盘；超时则如实告警未保存变更将丢失。
            _t.join(timeout=300)
            if _t.is_alive():
                self._log(LogLevel.WARNING,
                          "快照保存超时(300s)，退出前未能完成全量保存，未保存变更将丢失（不谎称增量恢复）")
            else:
                self._log(LogLevel.INFO, "快照保存完成（退出前）")
        except Exception as _e:
            self._log(LogLevel.WARNING, f"快照保存调度异常: {_e}")
        self._log(LogLevel.INFO, f"快照保存阶段结束 (耗时{time.time()-_stop_t0:.1f}s)")
        # 关闭推理进程池（兜底：若上方提前关闭失败，此处再关一次；幂等）
        try:
            from nucleus.reasoning.ReasoningWorkerPool import get_reasoning_pool
            _pool = get_reasoning_pool()
            if _pool:
                _pool.shutdown()
        except Exception as _se:
            silent_exc(_se, "main.py:2678", level="debug")

        # v9.5新增: 优雅关闭信息场所有分层线程池
        if hasattr(self, 'info_field') and self.info_field:
            self._log(LogLevel.INFO, "关闭信息场分层调度线程池...")
            self.info_field.shutdown()
            self._log(LogLevel.INFO, "信息场线程池已关闭")

        # ★P1: 关闭混合并行调度器（进程池+线程池），确保真正并行的进程被正确回收
        try:
            from nucleus.HybridParallelScheduler import get_hybrid_scheduler
            _hs = get_hybrid_scheduler()
            if _hs and not _hs._shutdown_complete:
                self._log(LogLevel.INFO, "关闭混合并行调度器（进程池+线程池）...")
                _hs.shutdown(wait=True, timeout=30.0)
                self._log(LogLevel.INFO, "混合并行调度器已关闭")
        except Exception as _hs_e:
            self._log(LogLevel.WARNING, f"混合并行调度器关闭异常: {_hs_e}")
        # ★P1: 关闭结构化并行调度器（任务组线程池），确保并行任务被正确回收
        try:
            from nucleus.StructuredParallelScheduler import (
                get_structured_parallel_scheduler,
            )
            _sps = get_structured_parallel_scheduler()
            if _sps:
                _sps_stats = _sps.get_stats()
                self._log(LogLevel.INFO,
                         f"关闭结构化并行调度器... (历史任务组={_sps_stats['total_groups']}个, "
                         f"活跃={_sps_stats['active_groups']}个)")
                _sps.shutdown(wait=True, timeout=30.0)
                self._log(LogLevel.INFO, "结构化并行调度器已关闭")
        except Exception as _sps_e:
            self._log(LogLevel.WARNING, f"结构化并行调度器关闭异常: {_sps_e}")

        # ★P0批次3（规则4 违宪收敛）: 统一复位模块级单例，使重启回到器官零状态。
        #   不再仅调用实例 shutdown()（旧实例仍被全局变量持有，重启会复用），而是置空
        #   全局变量，下次 get_xxx() 重建全新实例。覆盖全部 8 个模块级全局单例。
        _shutdown_singletons = [
            ("nucleus.external_executor", "shutdown_global_executor"),
            ("nucleus.parallel_scheduler", "shutdown_parallel_scheduler"),
            ("nucleus.runtime_metrics", "shutdown_runtime_metrics"),
            ("nucleus.api_rate_limiter", "shutdown_api_limiter"),
            ("nucleus.InsightBoard", "shutdown_insight_board"),
            ("nucleus.self_inspector", "shutdown_self_inspector"),
            ("nucleus.self_probe", "shutdown_probe_orchestrator"),
            ("nucleus.tooling_runner", "shutdown_tooling_runner"),
            ("nucleus.mnemosyne.verification_learning_hub", "shutdown_verification_learning_hub"),
            # ★P1: 补齐剩余模块级全局单例复位，覆盖规则4 违宪债（仅置空不足以回到零状态）
            ("nucleus.reasoning.ReasoningWorkerPool", "shutdown_reasoning_pool"),
            ("nucleus.mnemosyne.experience_pool", "shutdown_experience_pool"),
            ("nucleus.mnemosyne.ContextSnapshot", "shutdown_context_snapshot"),
            ("nucleus.mnemosyne.ReasoningExperience", "shutdown_reasoning_experience"),
            ("nucleus.genesis.StreamMiner", "shutdown_stream_miner"),
            ("nucleus.reasoning.EvolutionSandbox", "shutdown_evolution_sandbox"),
            ("nucleus.reasoning.FailureTracker", "shutdown_failure_tracker"),
            ("nucleus.reasoning.AutonomousDeriver", "shutdown_autonomous_deriver"),
            ("nucleus.CompanionBridge", "shutdown_companion_bridge"),
            ("nucleus.search_scheduler", "shutdown_search_scheduler"),
            ("nucleus.diagnostics", "shutdown_diagnostics"),
        ]
        # ★终止优化：单例关闭并行化
        def _shutdown_one(_mod: str, _fn: str):
            try:
                _m = __import__(_mod, fromlist=[_fn])
                getattr(_m, _fn)()
            except Exception as _se:
                silent_exc(_se, "main.py:2744", level="debug")
        with _TPE(max_workers=min(8, len(_shutdown_singletons))) as _singexec:
            _singfutures = [_singexec.submit(_shutdown_one, _m, _f) for _m, _f in _shutdown_singletons]
            for _sf in _singfutures:
                try:
                    _sf.result(timeout=10.0)
                except Exception as _se:
                    silent_exc(_se, "main.py:2751", level="debug")
        self._log(LogLevel.INFO, f"单例并行关闭完成: {len(_shutdown_singletons)}个")

        # 输出运行统计
        stats_pulse = self.pulse_core.get_stats()
        stats_pool = self.node_pool.get_stats()
        self._log(LogLevel.INFO, "运行统计:")
        self._log(LogLevel.INFO,
                  f"脉冲: 发射{stats_pulse['total_emitted']} "
                  f"完成{stats_pulse['total_completed']} "
                  f"超时{stats_pulse['total_timeout']}")
        self._log(LogLevel.INFO,
                  f"节点: 总数{stats_pool['total_nodes']} "
                  f"添加{stats_pool['total_added']} "
                  f"淘汰{stats_pool['total_removed']}")
        # ★493.387 刀6：退出诊断之前有界回收 dns49398 / gw_guidance 两池
        self._m387_release_aux_pools()
        # ★v25.1: 退出前诊断——记录残留非守护线程和子进程，帮助定位退出不干净的问题
        try:
            import multiprocessing as _mp_diag
            import threading as _th_diag
            _alive = [t for t in _th_diag.enumerate() if t.is_alive() and not t.daemon and t != _th_diag.current_thread()]
            if _alive:
                self._log(LogLevel.WARNING,
                         f"退出诊断: 仍有{len(_alive)}个非守护线程存活: "
                         + ", ".join(f"{t.name}(存活{t.is_alive()})" for t in _alive[:5]))
                self._log(LogLevel.WARNING,
                         f"退出诊断线程栈: {_m387_describe_alive_threads(_alive)}")
            # 检查子进程（active_children只返回multiprocessing创建的子进程）
            _children = _mp_diag.active_children()
            if _children:
                self._log(LogLevel.WARNING,
                         f"退出诊断: 仍有{len(_children)}个子进程存活: "
                         + ", ".join(f"pid={c.pid},name={c.name}" for c in _children[:5]))
                # 尝试终止残留子进程
                for _c in _children:
                    try:
                        _c.terminate()
                    except Exception as _se:
                        silent_exc(_se, "main.py:2786", level="debug")
        except Exception as _diag_e:
            self._log(LogLevel.DEBUG, f"退出诊断异常: {_diag_e}")
        # ★第176批段1 A2（乙）：停止序列末尾显式置「停止后拒绝复活」持久旗。
        # shutdown_reasoning_pool 已执行；此处将旗置 True 覆盖「关后→下次start前」
        # 整段窗口，任何迟到 get_reasoning_pool() 必返回 None（拒绝复活），并清点强清残留。
        # 独立无 try 块，始终执行；get_reasoning_pool() 关后必返回 None（不新建池）。
        import multiprocessing as _mp_a2diag
        import threading as _th_a2diag

        from nucleus.reasoning.ReasoningWorkerPool import (
            arm_reasoning_pool_after_stop,
            get_reasoning_pool,
            is_reasoning_pool_refused,
        )
        arm_reasoning_pool_after_stop()
        _rp_refused = is_reasoning_pool_refused()
        _rp_pool = get_reasoning_pool()
        _nd_threads = len([t for t in _th_a2diag.enumerate()
                           if t.is_alive() and not t.daemon
                           and t != _th_a2diag.current_thread()])
        _nd_children = _mp_a2diag.active_children()
        # 残留子进程强清：经 _is_self_restart_child 精确排除「自重启接班进程」
        # （其 PID 登记于 _SELF_RESTART_CHILD_PIDS，受 _SELF_RESTART_PIDS_LOCK 保护），
        # 避免退出清理误杀刚拉起的接班进程导致自重启 100% 失败（P0-3 修复）。
        _killed = 0
        for _c in _nd_children:
            if _is_self_restart_child(_c.pid):
                continue
            try:
                _c.terminate()
                _killed += 1
            except Exception as _se:
                silent_exc(_se, "main.py:stop[A2]强制终止残留子进程", level="debug")
        self._log(LogLevel.INFO,
                  f"停止序列清点[A2]: 推理池拒绝复活={_rp_refused}, "
                  f"关后get_reasoning_pool()={_rp_pool}, "
                  f"残留非守护线程={_nd_threads}, 残留子进程={len(_nd_children)}, 强清={_killed}")
        # ★177批刀2（A组 EventBus 甲案·停止序列接入）：优雅停止末尾先 drain 再 stop，
        #   与上方 [A2] 清点同处，**不造第二套停机面**；留痕 drained/pending 供残留线程对账。
        #   ★仅在总线启用时动作：ENABLE_EVENT_BUS=False 时调 get_event_bus() 会新建总线
        #     并拉起 EventBusWorker 守护线程，反而在停机时制造残留线程。
        #   独立无 try 块（cw2 零新增；drain/stop 内部自保，不抛异常）。
        import config as _cfg_eb
        if bool(getattr(_cfg_eb, "ENABLE_EVENT_BUS", False)):
            from nucleus.events.EventBus import get_event_bus
            _eb = get_event_bus()
            _eb_pending = int(_eb.get_stats().get("queue_size", 0) or 0)
            _eb_drained = _eb.drain(timeout=5.0)
            _eb.stop(timeout=2.0)
            self._log(LogLevel.INFO,
                      f"停止序列清点[EventBus]: drained={int(_eb_drained)}, pending={_eb_pending}")
        else:
            self._log(LogLevel.INFO,
                      "停止序列清点[EventBus]: 总线未启用(ENABLE_EVENT_BUS=False)，跳过 drain/stop")


        # ★FIX(退出顺序): 改为"停止指令已发出"，真正的"已关闭"在 main.py 的 os._exit 前输出
        #   避免"已关闭"消息后还有后台异步任务（肝融合、Snapshot 增量保存等）在运行造成的歧义
        self._log(LogLevel.INFO, f"{config.SYSTEM_NAME} 停止指令已发出，正在清理后台任务... (总耗时{time.time()-_stop_t0:.1f}s)")
        _m49366_safe_print()

    # ========================================================================
    # 内部方法
    # ========================================================================
    def _m211_exit_flush_cold(self) -> None:
        """★493.211C：退出落盘——索引/墓碑与内存对齐（供 212 compaction 使用）。

        异常不阻断退出；`_ensure_cold_index()` 必须在前，防未加载时空索引覆盖磁盘好索引。
        """
        try:
            if getattr(self, "node_pool", None):
                self.node_pool._ensure_cold_index()
                self.node_pool.flush_cold_index(force=True)
                self.node_pool._m208_flush_tombstone(force=True)
        except Exception as _e211c:
            self._log(LogLevel.WARNING, f"[493.211C] 退出落盘失败: {_e211c}")

    def _cleanup_legacy_noise_nodes(self):
        """★v25.0新增：启动时清理旧快照中的噪音碎片节点（只处理 L1）。

        ★493.197：真删优先（`PulseNodePool.remove` 完整清池/索引/共振/向量/Neo4j）；
        仅池无 `remove` 或 remove 返回 False 时，标记 `ephemeral+dormant` 兜底。
        噪音节点不持久化（保存层过滤 ephemeral）——**首存比加载少 N 是设计行为，不是丢失**。
        """
        # ★493.231C r3.3b：启动前记录遗留授权（避免误消费本次新写授权）
        _pre_auth = None
        try:
            _pre_path = self.snapshot._m231c_auth_path()
            if os.path.isfile(_pre_path):
                with open(_pre_path, encoding="utf-8") as _paf:
                    _pre_auth = json.load(_paf)
        except Exception as _pa_e:
            silent_exc(_pa_e, where="main._cleanup_legacy_noise_nodes[pre_auth]", level="debug")
        try:
            from nucleus.knowledge_noise_filter import is_path_fragment_word
            _removed = 0
            _marked = 0
            _deleted_ids = []
            _base_l1 = 0   # ★493.231C r3.3：删除前 L1 数（循环前补算）
            # ★493.200B：启动清理改全量视图（内存 + 冷召回）——199 实机证明
            #   只扫热池会漏掉冷存里的 1,977 条噪音；异常回退旧 query 路径。
            _missed199 = 0
            try:
                _all200 = self.node_pool.get_all_including_evicted()
                _l1_nodes = [n for n in _all200
                             if str(getattr(n, "evol_level", "")) == "L1"]
                try:
                    _idx_ids200 = set(self.node_pool._m187_cold_index_ids())
                    _got_ids200 = {getattr(n, "node_id", "") for n in _all200}
                    _missed199 = len(_idx_ids200 - _got_ids200)
                except Exception as _mi200:
                    silent_exc(_mi200, where="main._cleanup_legacy_noise_nodes[200B missed]", level="debug")
            except Exception as _ga200:
                self._log(LogLevel.WARNING,
                          f"旧噪音节点清理: 全量视图失败，回退 query 路径: {_ga200}")
                _l1_nodes = self.node_pool.query(evol_level="L1", limit=10000)
            _base_l1 = len(_l1_nodes)
            for _node in _l1_nodes:
                _path = getattr(_node, 'space_path', '')
                _value = str(_node.value) if _node.value else ""
                # 检查路径是否含碎片段或重复段
                _parts = _path.strip('/').split('/')
                _has_fragment = any(is_path_fragment_word(p) or "(" in p or "（" in p or "拼音" in p for p in _parts)
                # 检查重复段
                _has_duplicate = len(_parts) != len(set(_parts))
                # 检查值是否明显是搜索噪音（拼音/读音/笔顺）
                _is_search_noise = any(kw in _value for kw in ["拼音", "读音", "笔顺", "部首", "百度百科"])

                if _has_fragment or _has_duplicate or _is_search_noise:
                    # ★493.197A1：按真实接口 remove() 真删；单个节点异常隔离
                    _ok = False
                    if hasattr(self.node_pool, 'remove'):
                        try:
                            _ok = bool(self.node_pool.remove(_node.node_id,
                                                             purge_cold_index=True))
                        except Exception as _re:
                            self._log(LogLevel.WARNING,
                                      f"旧噪音节点清理: 真删失败 node={_node.node_id}: {_re}")
                            _ok = False
                    if _ok:
                        _removed += 1
                        _deleted_ids.append(str(_node.node_id))
                    else:
                        _node.ephemeral = True
                        _node.state = "dormant"
                        _node.trust_score = max(5.0, getattr(_node, 'trust_score', 30.0) - 30.0)
                        _marked += 1

            # ★493.198A2：清理后强制落一次冷索引（否则 2s 节流窗口内保存仍读到旧键→召回）
            if _removed or _marked:
                try:
                    self.node_pool.flush_cold_index(force=True)
                    self.node_pool._m208_flush_tombstone(force=True)   # ★493.208D
                except Exception as _fe:
                    self._log(LogLevel.WARNING, f"旧噪音节点清理: 冷索引落盘失败: {_fe}")
            # ★493.210D：启动索引自检——按白名单重建冷索引（剔除 parquet 孤儿行）
            #   必须无条件执行（209A 只在 flush/驱逐时触发，正常运行永不触发）
            try:
                self.node_pool._rebuild_cold_index()
            except Exception as _e210d:
                self._log(LogLevel.WARNING, f"[493.210D] 启动索引自检失败: {_e210d}")
            # ★493.199A4：合法缩容标记（与保存视图同源同过滤，供保存层放行骤降保护）
            if _removed or _marked:
                try:
                    self.node_pool._m190_save_view = None
                    self.node_pool._m190_save_view_ts = 0
                    _all199 = self.node_pool.get_all_including_evicted()
                    _expect199 = sum(1 for _n in _all199
                                     if not getattr(_n, "ephemeral", False))
                    _cur_l1 = sum(1 for _n in _all199
                                  if str(getattr(_n, "evol_level", "")) == "L1")
                    # ★493.231C r3.3b B4.5：遗留授权已满足 → 消费，不重复用于未来缩容
                    if isinstance(_pre_auth, dict) and _pre_auth.get("consumed_at") is None:
                        _del = set(str(x) for x in (_pre_auth.get("deleted_ids") or []))
                        _ids_now = {str(getattr(_n, "node_id", "")) for _n in _all199
                                    if str(getattr(_n, "evol_level", "")) == "L1"}
                        if (int(_pre_auth.get("expected_l1", -1)) == _cur_l1
                                and not (_del & _ids_now)
                                and int(_pre_auth.get("base_l1", 0)) -
                                int(_pre_auth.get("expected_l1", 0)) ==
                                len(self.snapshot._m231c_l1_guard() or set()) - _cur_l1):
                            self.snapshot._m231c_consume_auth(_ids_now)
                            self._log(LogLevel.INFO,
                                      "[493.231C r3.3b] 授权已满足，标记 consumed")
                    _nonce = None
                    if (_removed > 0 and _marked == 0
                            and len(_deleted_ids) == _removed
                            and _base_l1 > _cur_l1):
                        import uuid as _uuid231c
                        _nonce = str(_uuid231c.uuid4())
                        _now231c = time.time()
                        _auth = {"version": 1, "nonce": _nonce,
                                 "created_at": _now231c,
                                 "expires_at": _now231c + 180.0,
                                 "base_l1": int(_base_l1),
                                 "expected_l1": int(_cur_l1),
                                 "deleted_ids": sorted(_deleted_ids),
                                 "reason": "m198_purge", "consumed_at": None}
                        _ap = os.path.join(
                            os.path.dirname(self.snapshot.l1_snapshot_path),
                            "l1_shrink_authorization.json")
                        _tmp = _ap + ".tmp231c"
                        with open(_tmp, "w", encoding="utf-8") as _af:
                            json.dump(_auth, _af, ensure_ascii=False)
                        os.replace(_tmp, _ap)
                        self._log(LogLevel.INFO,
                                  f"[493.231C r3.3] 写授权缩容: deleted={len(_deleted_ids)} "
                                  f"{_base_l1}->{_cur_l1} nonce={_nonce[:8]}")
                    self.snapshot.mark_legal_shrink(
                        _expect199, window_sec=180.0,
                        expected_l1=_cur_l1, base_l1=_base_l1,
                        deleted_ids=_deleted_ids, reason="m198_purge",
                        nonce=_nonce)
                except Exception as _e199:
                    self._log(LogLevel.WARNING,
                              f"旧噪音节点清理: 合法缩容标记设置失败: {_e199}")
            # ★493.197A3：真删/标记分开报；0 个不打日志
            if _removed or _marked:
                _suffix200 = (f"（冷召回缺失={_missed199}）" if _missed199 else "")
                self._log(LogLevel.INFO,
                          f"旧噪音节点清理: 真删{_removed}个L1节点（标记{_marked}个）"
                          f"{_suffix200}")
        except Exception as _e:
            self._log(LogLevel.WARNING, f"旧噪音节点清理异常: {_e}")

    def _inject_seed_memories(self):
        """注入5条核心种子记忆为 L3 智慧节点（永久锁定，不可淘汰）"""
        for seed in config.SEED_MEMORIES:
            # ★任务8：node_id 由 value 确定性生成 → 只改了路径的种子记忆会命中幂等检查而被跳过。
            #   若该内容已存在于**旧路径**下，走「路径迁移」而非新建（不删节点），
            #   保证 config.SEED_MEMORIES 的路径始终是唯一事实来源。
            _exist = self.node_pool.find_by_value(seed["value"], level=PulseNode.EVOL_L3)
            if _exist is not None and self.node_pool.update_node_path(_exist.node_id, seed["space_path"]):
                self.knowledge_tree.register_path(seed["space_path"])
                continue
            node = PulseNode(
                value=seed["value"],
                keywords=seed["keywords"],
                source_organ="main",
                evol_level=PulseNode.EVOL_L3,
                importance=PulseNode.IMPORTANCE_S,
                abstraction=1.0,
                space_path=seed["space_path"],
            )
            node.state = "locked"
            self.frequency_codec.encode_node(node)
            self.node_pool.add(node)
            self.knowledge_tree.register_path(seed["space_path"])
        self._log(LogLevel.INFO, f"种子记忆注入完成: {len(config.SEED_MEMORIES)} 条 L3 智慧节点")
    def _inject_seed_instincts(self):
        """注入首批种子本能（L4本能节点，永久锁定）"""
        if hasattr(config, 'SEED_INSTINCTS'):
            for seed in config.SEED_INSTINCTS:
                node = PulseNode(
                    value=seed["value"],
                    keywords=seed.get("keywords", []),
                    source_organ="main",
                    evol_level=PulseNode.EVOL_L3,
                    importance=PulseNode.IMPORTANCE_S,
                    abstraction=1.0,
                    space_path="/本能/核心",
                )
                node.state = "locked"
                node.instinct = True
                node.instinct_at = time.time()
                node.instinct_last_use = time.time()
                self.frequency_codec.encode_node(node)
                self.node_pool.add(node)
                # 同时载入本能池
                if hasattr(self.node_pool, 'load_instincts'):
                    self.node_pool.load_instincts([node])
            self._log(LogLevel.INFO, f"种子本能注入完成: {len(config.SEED_INSTINCTS)} 条 L4 本能节点")
    def _startup_health_check(self):
        """
        【自主健康守护】启动时自动执行系统健康诊断（后台线程异步执行）。
        
        检查项：
        1. 代码问题检测（SelfInspector）
        2. 知识库完整性（快照校验）
        3. 器官在线状态
        4. 上下文数据恢复状态
        
        诊断结果写入日志和洞察黑板。
        """
        self._log(LogLevel.INFO, "执行启动健康诊断...")

        _issues_found = 0
        _warnings = []

        # 1. 代码问题检测
        try:
            from nucleus.self_inspector import (
                get_self_inspector,  # type: ignore[possibly-unbound]
            )
            _inspector = get_self_inspector()  # type: ignore[possibly-unbound]
            _code_issues = _inspector.detect_code_issues()
            _code_count = len(_code_issues) if _code_issues else 0
            # ★v17.0 F3修复：展示有效问题数（排除legacy历史遗留）
            _lifecycle = _inspector.get_issue_lifecycle_stats()
            _active_issues = _lifecycle.get("new", 0) + _lifecycle.get("persistent", 0) + _lifecycle.get("reopened", 0)

            # ★v18.0新增：启动时修复验证闭环
            # 对比本次启动与上次退出时的代码问题数量
            _last_issue_count = _lifecycle.get("last_total", 0)
            if _last_issue_count > 0:
                _delta = _code_count - _last_issue_count
                if _delta < 0:
                    # 问题减少了！发射叙事事件记录
                    _trend_msg = f"代码问题减少了{abs(_delta)}个（{_last_issue_count}→{_code_count}），质量持续改善"
                    self._log(LogLevel.INFO, f"  代码趋势: ✅ {_trend_msg}")
                    # 发射叙事事件
                    try:
                        _narrative_pulse = self.pulse_core.emit(
                            source_organ="main",
                            event_type="narrative.record",
                            payload={
                                "content": f"曈曈的代码质量持续改善——{_trend_msg}",
                                "event_type": "code_health",
                                "user_name": "系统",
                                "emotional_tone": "positive",
                            },
                            priority=4,
                            layer="L2"
                        )
                        self.info_field.publish(_narrative_pulse)
                    except Exception as _se:
                        silent_exc(_se, "main.py:2934", level="debug")
                    # ★v18.0新增：记录修复里程碑到洞察黑板
                    try:
                        _board = _safe_get_insight_board()
                        if _board is not None:
                            _board.post(
                                insight_type="code_health_improvement",
                                content=_trend_msg,
                                source_loop="代码审视闭环",
                                related_dimension="代码健康",
                                # 第九批 B-3：原硬编码 0.95
                                confidence=_evidence_conf(0.95, "health", [_trend_msg]),
                                keywords=["代码质量", "修复验证", "趋势好转"]
                            )
                    except Exception as _se:
                        silent_exc(_se, "main.py:2951", level="debug")
                elif _delta > 0:
                    self._log(LogLevel.WARNING, f"  代码趋势: ⚠️ 问题增加了{_delta}个，需关注")
                else:
                    self._log(LogLevel.INFO, "  代码趋势: → 问题数量稳定")
            else:
                # 首次启动，记录基线
                self._log(LogLevel.INFO, f"  代码趋势: 📊 首次记录基线（{_code_count}个问题）")

            if _code_count > 10:
                _warnings.append(f"代码问题: {_code_count}个（建议优先修复P0级）")
                _issues_found += 1
            self._log(LogLevel.INFO, f"  代码健康: {_active_issues}个有效问题 (共{_code_count}个，{_lifecycle.get('legacy', 0)}个历史遗留)")
        except Exception as e:
            self._log(LogLevel.WARNING, f"  代码检测异常: {e}")

        # 2. 知识库状态
        try:
            _stats = self.node_pool.get_stats()
            _total = _stats.get("total_nodes", 0)
            _l3 = _stats.get("evol_distribution", {}).get("L3", 0)
            if _total < 50:
                _warnings.append(f"知识节点仅{_total}个，知识库尚小")
                _issues_found += 1
            self._log(LogLevel.INFO, f"  知识库: {_total}节点, L3={_l3}个")
        except Exception as e:
            self._log(LogLevel.WARNING, f"  知识库检测异常: {e}")

        # 3. 器官在线状态
        try:
            _offline = [name for name, organ in self.organs.items()
                       if organ is None or not getattr(organ, 'is_running', False)]
            if _offline:
                _warnings.append(f"器官离线: {len(_offline)}个（{', '.join(_offline[:5])}）")
                _issues_found += 1
            self._log(LogLevel.INFO, f"  器官状态: {len(self.organs) - len(_offline)}/{len(self.organs)}在线")
        except Exception as e:
            self._log(LogLevel.WARNING, f"  器官检测异常: {e}")

        # 4. 上下文恢复状态
        try:
            _ctx = get_context_snapshot()
            _ctx_stats = _ctx.get_stats()
            self._log(LogLevel.INFO, f"  上下文: 对话记忆={_ctx_stats.get('conversation_count', 0)}条, "
                     f"推理链={_ctx_stats.get('trace_count', 0)}条")
        except Exception as _se:
            silent_exc(_se, "main.py:2997", level="debug")

        # 5. ★往期批次 相关任务③a：启动即锁死WARNING
        #    棘轮锁死状态此前仅在 apply_all_pending 运行时落日志，重启后若未触发
        #    apply 则该状态"失忆"。此处启动即重报，确保重启后立即可见。
        try:
            from nucleus.reasoning.PatchManager import PatchManager
            _pm = PatchManager(os.path.dirname(os.path.abspath(__file__)))
            _pm._m114b_emit_ratchet_lock_warning()
        except Exception as _re:
            silent_exc(_re, "main.py:启动锁死WARNING", level="debug")

        # 汇总
        if _issues_found > 0:
            self._log(LogLevel.WARNING,
                     f"健康诊断完成: 发现{_issues_found}个关注项 - {'; '.join(_warnings[:3])}")
            # 写入洞察黑板
            try:
                _board = _safe_get_insight_board()
                if _board is not None:
                    for _w in _warnings[:3]:
                        _board.post(
                            insight_type="startup_health",
                            content=_w,
                            source_loop="自主健康守护",
                            related_dimension="系统健康",
                            confidence=_evidence_conf(0.9, "health", [_w]),
                            keywords=["启动诊断", "健康检查"]
                        )
            except Exception as _se:
                silent_exc(_se, "main.py:3016", level="debug")
        else:
            self._log(LogLevel.INFO, "健康诊断完成: ✅ 所有检查项通过")
            # ★P3 自主深度探查：启动首轮（异步，不阻塞启动）+ 低频周期巡检
        # 让探查器「自行决定查什么/查多深/何时停」，结果仅发布 InsightBoard + 后台日志，
        # 零副作用；周期间隔可配（默认 30 分钟低频，与既有周期任务错峰，压力均衡）。
        try:
            if config.SELF_PROBE_CONFIG.get("enabled", True):
                from nucleus.self_probe import get_probe_orchestrator
                _probe_interval = float(config.SELF_PROBE_CONFIG.get("cycle_interval_seconds", 1800))

                def _probe_once():
                    try:
                        get_probe_orchestrator().run_probe_cycle(force=True)
                    except Exception as _pe:
                        self._log(LogLevel.DEBUG, f"自主探查首轮失败: {_pe}")

                def _probe_loop():
                    _probe_once()
                    while getattr(self, "_running", False):
                        try:
                            _ctrl = self.controller if self is not None else None
                            if _ctrl is not None and hasattr(_ctrl, "wait_heartbeat_pulse"):
                                _ctrl.wait_heartbeat_pulse(_probe_interval)
                            else:
                                time.sleep(_probe_interval)
                        except Exception as _m369_e:
                            # ★371A5：原为 break ⇒ 任何等待异常都让整条探查链**永久停掉**，
                            #   且只留 debug（默认级别看不到）。改为「本轮跳过、链路继续」，
                            #   升 WARNING + 连续次数留痕；只有 _running 转 False 才退出循环。
                            _pn = int(getattr(self, "_probe_wait_fail_n", 0)) + 1
                            self._probe_wait_fail_n = _pn
                            silent_exc(_m369_e, where="main.py:_probe_loop", level="warning")
                            self._log(LogLevel.WARNING,
                                      f"[探查周期] 等待心跳脉冲失败（第 {_pn} 次），本轮跳过、"
                                      f"探查链不终止: {type(_m369_e).__name__}: {_m369_e} [371A5]")
                            # 防异常加速空转：退避到不超过 60s 再试
                            time.sleep(min(float(_probe_interval), 60.0))
                            continue
                        if not getattr(self, "_running", False):
                            break
                        try:
                            get_probe_orchestrator().run_probe_cycle()
                        except Exception as _pe:
                            self._log(LogLevel.DEBUG, f"自主探查周期失败: {_pe}")

                _probe_t = threading.Thread(target=_probe_loop, name="自主探查周期", daemon=True)
                _probe_t.start()
                self._log(LogLevel.INFO,
                          f"自主深度探查已启用（启动首轮 + 每{_probe_interval:.0f}秒周期巡检）")
        except Exception as _pe:
            self._log(LogLevel.DEBUG, f"自主探查启用失败（不影响主链路）: {_pe}")

    def _on_auto_save(self, pulse):
        """处理自动保存事件"""
        try:
            _ok = self.snapshot.save()
            _l1 = self.snapshot.save_l1()
            # ★第159批 刀4 D-4：节流命中（pending_flush）表示未真正写盘，
            #   不得误报「已保存」，据标志如实区分状态。
            if getattr(self.snapshot, "pending_flush", False):
                self._log(LogLevel.DEBUG,
                          "自动保存延迟（节流命中，内存持有最新数据，pending_flush=True）")
                return {"status": "auto_deferred"}
            # ★493.168 刀2：save()/save_l1() 都返回 bool —— 返回 False 却记「完成」是假成功。
            if not (_ok and _l1):
                self._log(LogLevel.WARNING,
                          f"自动保存返回失败: snapshot={_ok} l1={_l1}（未写盘，不记完成）")
                return {"status": "auto_failed"}
            self._log(LogLevel.INFO, "自动保存完成")
        except Exception as e:
            self._log(LogLevel.WARNING, f"自动保存失败: {e}")
            return {"status": "auto_failed"}
        return {"status": "auto_saved"}

    def _on_self_modify_constraint(self, pulse):
        """处理自我修改约束信号，设置一段时间的禁止窗口（问题3闭环）"""
        try:
            self._self_modify_forbidden_until = time.time() + 300.0
            _reason = pulse.get("payload", {}).get("reason", "未知原因")
            self._log(LogLevel.WARNING, f"自我修改约束触发(300s): {_reason}")
        except Exception as _se:
            silent_exc(_se, "main.py:3071", level="debug")
        return {"status": "constraint_set"}

    def _on_motivation_urge(self, pulse):
        """处理动机冲动信号，存储最新动机供决策层检索并落盘日志（问题3续）"""
        try:
            self._latest_motivation_urge = {
                "payload": dict(pulse.get("payload", {})),
                "received_at": time.time(),
            }
            _desc = pulse.get("payload", {}).get("description", "")
            _intensity = pulse.get("payload", {}).get("intensity", 0.0)
            self._log(LogLevel.INFO, f"动机冲动接收: {_desc}(强度{_intensity:.2f})")
        except Exception as _se:
            silent_exc(_se, "main.py:3085", level="debug")
        return {"status": "motivation_stored"}

    def _on_emotion_signal(self, pulse):
        """处理激素情绪输出，存储最新情绪供行为决策检索并落盘（激素无响应修复）"""
        try:
            _event = pulse.get("event_type", "")
            _payload = dict(pulse.get("payload", {}))
            self._latest_emotion = {
                "event_type": _event,
                "payload": _payload,
                "received_at": time.time(),
            }
            _emotion = _payload.get("emotion", "")
            _intensity = _payload.get("intensity", 0.0)
            # ★P3-8修复：情绪输出频率控制——仅当情绪类型变化或超过 30 秒冷却才记日志，
            # 避免每次心跳都刷「情绪输出接收」，降低日志噪音（原实现无频率控制）。
            _now = time.time()
            _last_time = getattr(self, "_last_emotion_log_time", 0.0)
            _last_emotion = getattr(self, "_last_logged_emotion", "")
            if _emotion != _last_emotion or _now - _last_time >= 30.0:
                self._last_emotion_log_time = _now
                self._last_logged_emotion = _emotion
                if _event == "hormones.care_needed":
                    self._log(LogLevel.INFO, f"关怀需求接收: {_emotion}(强度{_intensity:.2f})")
                else:
                    self._log(LogLevel.INFO, f"情绪输出接收: {_emotion}(强度{_intensity:.2f})")
        except Exception as _se:
            silent_exc(_se, "main.py:3113", level="debug")
        return {"status": "emotion_stored"}

    def _on_launch_plan(self, pulse):
        """处理硬件启动计划，存储并落盘日志（M4修复）"""
        try:
            self._latest_launch_plan = dict(pulse.get("payload", {}))
            _tier = pulse.get("payload", {}).get("tier", "unknown")
            self._log(LogLevel.INFO, f"硬件启动计划接收: tier={_tier}")
        except Exception as _se:
            silent_exc(_se, "main.py:3123", level="debug")
        return {"status": "launch_plan_stored"}

    def get_latest_framework_signals(self) -> dict[str, Any]:
        """★P2-6修复：暴露三个主框架订阅存储的最新信号，供决策层/健康面板检索，
        消除「只写不读」死槽。值为 None 表示尚未收到对应信号。"""
        return {
            "motivation_urge": self._latest_motivation_urge,
            "emotion": self._latest_emotion,
            "launch_plan": self._latest_launch_plan,
        }

    @property
    def logger(self):
        """公开日志器访问（规则14：供功能加载器/对话服务读取）"""
        return self._logger

    def log(self, level: str, msg: str):
        """公开日志输出契约（规则14）"""
        self._log(level, msg)

    def _log(self, level: str, msg: str):
        """框架统一日志输出"""
        log_level = {
            LogLevel.DEBUG: 10,
            LogLevel.INFO: 20,
            LogLevel.WARNING: 30,
            LogLevel.ERROR: 40,
            LogLevel.CRITICAL: 50,
        }.get(level, 20)
        self._logger.log(log_level, msg)


# ========================================================================
# 程序入口
# ========================================================================

# ★P0-3修复（第十二批）：自重启「接班进程」登记注册表。
#   背景：主循环「立即应用补丁」路径（_apply_pending_patches_and_restart 返回 True
#   后 sys.exit(0)）位于 try 块内，SystemExit 会触发 main() 的 finally 退出清理，
#   而清理段末尾的 psutil.children(recursive=True).terminate() 会把刚 Popen 出来的
#   接班进程一并杀掉 —— 自重启 100% 失败，且接班进程可能已持有快照写锁（父进程
#   framework.stop() 最长 90s），存在快照损坏风险。
#   对策：接班进程独立进程组 + 登记 PID，清理段精确排除。
_SELF_RESTART_CHILD_PIDS: set = set()
_SELF_RESTART_PIDS_LOCK = threading.Lock()

_BOOT_CRASH_LOG_MAX_BYTES = 50 * 1024 * 1024  # ★493.384 刀2：boot_crash.log 上限 50MB


def _m384_prepare_boot_crash_log(path: str, max_bytes: int = _BOOT_CRASH_LOG_MAX_BYTES) -> str:
    """★493.384 刀2：写 boot_crash.log 前按大小上限轮转（保留 .1 一份，旧 .1 可覆盖）。"""
    try:
        import os as _os384
        if max_bytes and int(max_bytes) > 0 and _os384.path.exists(path):
            try:
                _sz = _os384.path.getsize(path)
            except OSError as _e_sz:
                silent_exc(_e_sz, "main._m384_prepare_boot_crash_log.getsize", level="debug")
                _sz = 0
            if _sz >= int(max_bytes):
                _bak = path + ".1"
                try:
                    _os384.replace(path, _bak)
                except OSError as _e_rep:
                    silent_exc(_e_rep, "main._m384_prepare_boot_crash_log.replace", level="warning")
                    try:
                        with open(path, "w", encoding="utf-8"):
                            pass
                    except OSError as _e_tr:
                        silent_exc(_e_tr, "main._m384_prepare_boot_crash_log.truncate", level="warning")
                try:
                    with open(path, "a", encoding="utf-8"):
                        pass
                except OSError as _e_mk:
                    silent_exc(_e_mk, "main._m384_prepare_boot_crash_log.recreate", level="warning")
    except Exception as _e384b:
        silent_exc(_e384b, "main._m384_prepare_boot_crash_log", level="warning")
    return path


def _spawn_self_restart(reason: str = "self_restart") -> bool:
    """拉起一个新的框架进程接管（自重启），并登记其 PID 以免被退出清理误杀。

    返回 True 表示已成功拉起接班进程。
    """
    try:
        import os as _os
        import subprocess
        import sys as _sys
        # ★控制台交接修复：Windows上CREATE_NEW_CONSOLE给接班进程独立控制台，
        #   避免与PowerShell共享控制台导致输入混乱、无法Ctrl+C退出。
        # 显式指定工作目录为项目根目录（main.py所在目录），
        #   确保无论父进程从哪个目录启动，接班进程的相对路径都正确。
        _project_root = _os.path.dirname(_os.path.abspath(__file__))
        # ★T-131a③：自重启接班进程 stdout/stderr 重定向到 logs/boot_crash.log，
        #   避免启动期崩溃信息随控制台丢失、无迹可查。
        try:
            _os.makedirs(_os.path.join(_project_root, "logs"), exist_ok=True)
            _boot_log_path = _os.path.join(_project_root, "logs", "boot_crash.log")
            _m384_prepare_boot_crash_log(_boot_log_path)
            # SIM115 豁免（理由）：长生命周期句柄 —— 本行之后要交给 Popen 的 stdout，
            #   用 with 会在 Popen 起来之前就把它关掉（不是漏关，是不能关）
            _boot_log_fh = open(_boot_log_path,  # noqa: SIM115
                                 "a", encoding="utf-8")
        except Exception as e:
            silent_exc(e, "main:_spawn_self_restart:boot_crash.log打开失败", level="warning")
            _boot_log_fh = None
        if _sys.platform == 'win32':
            # ★473刀22：见 main.py 顶部 `_m473_rebind_restart_stdout` 的现场说明。
            #   Popen 不给标准句柄 ⇒ 子进程继承父进程的 stdout **管道**，
            #   父进程一退出就 WinError 233 ⇒ 启动期崩溃。这里显式给：
            #     stdout/stderr = 文件句柄（进程内独立有效，不是管道）
            #     stdin        = DEVNULL（接班进程不等键盘；它有自己的控制台）
            #   再打一个标记，让子进程把输出重绑回自己的新控制台。
            _env473 = dict(_os.environ)
            _env473["PULSE_SELF_RESTART_CHILD"] = "1"
            _out473 = _boot_log_fh if _boot_log_fh is not None else subprocess.DEVNULL
            _proc = subprocess.Popen(
                [_sys.executable, __file__],
                creationflags=subprocess.CREATE_NEW_CONSOLE,
                cwd=_project_root,
                stdin=subprocess.DEVNULL,
                stdout=_out473,
                stderr=_out473,
                env=_env473,
            )
        else:
            _proc = subprocess.Popen(
                [_sys.executable, __file__],
                start_new_session=True,
                cwd=_project_root,
            )
        with _SELF_RESTART_PIDS_LOCK:
            _SELF_RESTART_CHILD_PIDS.add(_proc.pid)
        # ★404刀4②：留下交接便条（父 pid → 接班 pid + 接班窗口标题），失败不影响重启
        _write_restart_notice(_project_root, _os.getpid(), _proc.pid, reason=reason)
        if _boot_log_fh is not None:
            try:
                _boot_log_fh.close()
            except Exception as e:
                silent_exc(e, "main:_spawn_self_restart:boot_crash.log关闭失败", level="warning")
        _logger.info(f"[自重启] 接班进程已启动(pid={_proc.pid}, 独立会话)，父进程即将退出")
        return True
    except Exception as _spawn_e:
        _logger.error(f"[自重启] 接班进程启动失败: {_spawn_e}")
        return False


def _is_self_restart_child(pid) -> bool:
    """判断某 PID 是否为本次运行登记的「接班进程」（退出清理时须跳过）。"""
    try:
        with _SELF_RESTART_PIDS_LOCK:
            return pid in _SELF_RESTART_CHILD_PIDS
    except Exception as e:
        silent_exc(e, where="main::_is_self_restart_child L3327", level="debug")
        return False


# ===== 404 刀4：自动重启窗口可见性 =====
# 背景（T0 实测）：
#   * `_spawn_self_restart` 用 `CREATE_NEW_CONSOLE` 给接班进程一个独立控制台，但**没人设标题**，
#     新窗口标题是 `python.exe` 的路径 ⇒ 自重启后两个窗口长得一模一样，分不清谁是新的、谁是残留；
#   * 任务书写「重启前在 `data/runtime.lock` 旁边写 restart_notice.txt」—— **该文件盘上不存在、
#     全仓无创建代码**（`nucleus/evolution/night_orchestration.py` 头部已记载，162 批刀7 起改用
#     psutil 进程判据）。真正的控制文件是 `data/shutdown_request.json` ⇒ 便条放 `data/`（同目录）。
#
# 为什么标题由**子进程自己**设：pid 与启动时刻只有它自己知道。父进程 Popen 前设一遍会张冠李戴
# （接班进程还没起来），Popen 后再设就晚了（窗口已经画出来了）。所以这里提供纯函数
# `_console_title_text` 供判据核对、`_set_console_title` 给子进程在 `__main__` 里自己调一次。
_CONSOLE_TITLE_PREFIX = "曈曈"


def _console_title_text(pid=None, started_at=None):
    """窗口标题文本：``曈曈 pid=1234 启动于2026-10-30 19:52:31``（纯函数，便于判据核对）。"""
    _pid = int(pid if pid is not None else os.getpid())
    _ts = float(started_at if started_at is not None else time.time())
    return (f"{_CONSOLE_TITLE_PREFIX} pid={_pid} 启动于"
            f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(_ts))}")


def _set_console_title(title=None, started_at=None) -> bool:
    """把**当前进程**的控制台窗口标题改掉（仅 Windows；失败返回 False，绝不抛）。

    非 Windows / 进程没有控制台（pythonw、stdout 被重定向且无 console）时
    `SetConsoleTitleW` 会失败，这里按"没设成"处理 —— 它只是可见性增强，不该影响启动。
    """
    try:
        if sys.platform != "win32":
            return False
        import ctypes
        _t = title if title is not None else _console_title_text(started_at=started_at)
        return bool(ctypes.windll.kernel32.SetConsoleTitleW(_t))
    except Exception as _e:
        silent_exc(_e, where="main::_set_console_title", level="debug")
        return False


def _write_restart_notice(project_root, parent_pid, child_pid, reason="self_restart"):
    """★404刀4②：在 ``data/`` 下写 ``restart_notice.txt`` —— 一次自重启的交接便条。

    ★与任务书的**时序差异**（如实记录，已写入 404 交付报告）：任务书写"重启**前**写"，
      本实现写在 `Popen` **之后**。理由：接班 pid 只有 Popen 返回后才知道，写在之前会缺掉
      最关键的一半信息（"新进程是哪个"正是这张便条要回答的问题）。它仍然写在**父进程退出之前**，
      所以"重启发生时盘上有便条"这个目的完全成立。

    Returns:
        便条路径；写失败返回 ``None``（**不影响重启**，只留痕）。
    """
    try:
        _dir = os.path.join(project_root, "data")
        os.makedirs(_dir, exist_ok=True)
        _p = os.path.join(_dir, "restart_notice.txt")
        _now = time.time()
        _txt = (
            f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(_now))} 曈曈自重启\n"
            f"父进程 pid={parent_pid} → 接班 pid={child_pid}\n"
            f"原因：{reason}\n"
            f"接班窗口标题：{_console_title_text(child_pid, _now)}\n"
            "（本文件每次重启被覆盖；由 main._write_restart_notice 写）\n"
        )
        with open(_p, "w", encoding="utf-8", newline="\n") as _f:
            _f.write(_txt)
        return _p
    except Exception as _e:
        silent_exc(_e, where="main::_write_restart_notice", level="warning")
        return None



# ===== ★422批刀3：周期 apply（5 分钟一拍）+ 防循环闸 =====
# 病根（任务书刀3）：`apply` 只有两个触发口 —— 进化器主动请求
#   （`EvolutionDriver.has_apply_request()`）与进程退出 `finally`。
#   跑一夜不重启时，pending 里即使有 approved 件也**永不落地**
#   （421 实测：`last_apply_at` 停在 10-14，应用端早停 18 天；生成端只停了 10 天）。
# 设计（与既有两处触发口**并存**，不替换、不放宽任何既有闸）：
#   · 墙钟 300s 一拍，不是"每 N 拍"——主循环节拍受心跳驱动、拍长不可控，
#     这与 348刀7 把夜间 digest 从"每 60 拍"改成"墙钟 60s"是同一个理由；
#   · 三道闸全过才动手：
#       ① `_self_modify_forbidden_until`（既有；`_apply_pending_patches_and_restart`
#          入口内还有第二层，这里提前跳过省一次 IO 与一次白涨计数）
#       ② `restart_count.txt` 计数桶锁（PatchManager 同一个持久桶，含 24h 冷却）
#       ③ 本进程至少已跑 600s —— 重启后必须留出观察窗，否则
#          "应用→重启→立刻再应用"就成环（任务书 ⚠️ 点名的无限重启风险）
#   · 没有 approved 件 ⇒ 只记 idle、**不调 apply**（不白涨 restart_count）
#   · apply 失败的件进重试队列（持久化到 `data/patches/apply_retry_422.json`），
#     同一件失败 3 次 ⇒ 标 `dead`；approved 件**全部 dead** 时周期通道拒绝重启
#     （重启只会空转），这是"最多重试 3 次"落地的方式，也是防无限重启的最后一道。
_M422_APPLY_INTERVAL_SEC = 300.0        # 5 分钟一拍（任务书指定）
_M422_MIN_RUN_WINDOW_SEC = 600.0        # 重启后至少跑 10 分钟才允许再 apply
_M422_APPLY_RETRY_MAX = 3               # 同一补丁 apply 失败最多重试 3 次
_M422_APPLY_RETRY_REL = os.path.join("data", "patches", "apply_retry_422.json")
_M422_APPLY_RETRY_VERSION = "422.1"

#: 周期 apply 的运行态（进程内；读数走 `get_m422_apply_tick_state()`）
_M422_APPLY_TICK: dict = {
    "boot_ts": 0.0,          # 本进程第一次参与节拍的时刻（≈启动时刻）
    "last_tick_ts": 0.0,     # 上一次"到点"的时刻（墙钟节流用）
    "ticks": 0,              # 到点次数
    "fired": 0,              # 真的调过「应用+重启」入口的次数
    "skipped": {},           # 被闸拦下的原因分布（按 reason 前缀计）
    "last_reason": "",       # 最近一次拦下/跳过的原因
    "last_count": {},        # 最近一次 approved 统计
    "last_result": None,     # 最近一次 apply_all_pending 的原始返回（重试队列消费）
}


def _m422_apply_retry_path(path: str | None = None) -> str:
    """重试队列路径（`path` 仅供隔离验证注入，生产调用方不传）。"""
    if path:
        return path
    return os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        _M422_APPLY_RETRY_REL)


def _m422_load_apply_retry(path: str | None = None) -> dict:
    """读重试队列；缺失/损坏一律返回空结构（**绝不因它坏了拦住 apply**）。"""
    import json as _json
    _p = _m422_apply_retry_path(path)
    try:
        if not os.path.isfile(_p):
            return {"version": _M422_APPLY_RETRY_VERSION, "patches": {}}
        with open(_p, encoding="utf-8") as _f:
            _d = _json.load(_f)
        if not isinstance(_d, dict):
            return {"version": _M422_APPLY_RETRY_VERSION, "patches": {}}
        if not isinstance(_d.get("patches"), dict):
            _d["patches"] = {}
        _d.setdefault("version", _M422_APPLY_RETRY_VERSION)
        return _d
    except Exception as _e:
        silent_exc(_e, "main.py:_m422_load_apply_retry", level="warning")
        return {"version": _M422_APPLY_RETRY_VERSION, "patches": {}}


def _m422_save_apply_retry(data: dict, path: str | None = None) -> bool:
    """原子写重试队列；失败只留痕返回 False（不影响 apply 主流程）。"""
    import json as _json
    _p = _m422_apply_retry_path(path)
    try:
        os.makedirs(os.path.dirname(_p), exist_ok=True)
        _body = dict(data or {})
        _body["version"] = _M422_APPLY_RETRY_VERSION
        _body["updated_at"] = time.time()
        with open(_p + ".tmp", "w", encoding="utf-8", newline="\n") as _f:
            _json.dump(_body, _f, ensure_ascii=False, indent=2)
        os.replace(_p + ".tmp", _p)
        return True
    except Exception as _e:
        silent_exc(_e, "main.py:_m422_save_apply_retry", level="warning")
        return False


def _m422_note_apply_result(result, path: str | None = None,
                            now: float | None = None) -> dict:
    """把一次 apply 的结果记进重试队列：成功出队、失败 +1、满 3 次标 dead。"""
    _now = float(time.time() if now is None else now)
    _out = {"seen": 0, "applied": 0, "failed": 0, "dead": 0}
    if not isinstance(result, dict):
        return _out
    _details = result.get("details") or []
    if not isinstance(_details, list):
        return _out
    _d = _m422_load_apply_retry(path)
    _ps = _d["patches"]
    _changed = False
    for _it in _details:
        if not isinstance(_it, dict):
            continue
        _pid = str(_it.get("id") or "")
        if not _pid:
            continue
        _out["seen"] += 1
        _changed = True
        if str(_it.get("status") or "") == "applied":
            _out["applied"] += 1
            _ps.pop(_pid, None)      # 成功即出队（"最多重试 3 次"按连续失败算）
            continue
        _out["failed"] += 1
        _rec = _ps.get(_pid)
        if not isinstance(_rec, dict):
            _rec = {"fails": 0, "first_at": _now}
        _rec["fails"] = int(_rec.get("fails") or 0) + 1
        _rec["last_at"] = _now
        _rec["last_reason"] = str(_it.get("reason") or "")[:200]
        _rec["file"] = str(_it.get("file") or "")
        if _rec["fails"] >= _M422_APPLY_RETRY_MAX and not _rec.get("dead"):
            _rec["dead"] = True
            _rec["dead_at"] = _now
            _out["dead"] += 1
            _logger.warning(
                "[422刀3][周期apply] 同一件失败 %d 次 ⇒ 标 dead（周期通道不再为它重启）"
                " patch=%s file=%s last=%s",
                _rec["fails"], _pid[:32], os.path.basename(_rec["file"]) or "-",
                _rec["last_reason"][:80])
        _ps[_pid] = _rec
    if _changed:
        _m422_save_apply_retry(_d, path)
    return _out


def _m422_dead_patch_ids(path: str | None = None) -> set:
    """已标 dead 的补丁 id 集合（周期通道据此判断"还有没有值得重启的件"）。"""
    _d = _m422_load_apply_retry(path)
    return {str(k) for k, v in (_d.get("patches") or {}).items()
            if isinstance(v, dict) and v.get("dead")}


#: ★468刀5：判定「这条已无望」的状态集（不再计入 pending 告警口径）。
#: 只影响**日志口径与告警分级**，不影响 approved/dead/live 的既有语义。
_M422_DONE_STATUS = frozenset({
    "applied", "runtime_verified", "runtime_failed", "runtime_undecidable",
    "expired_pending", "expired", "wont_fix", "rolled_back", "rejected",
    "superseded", "verification_failed", "replaced", "give_up",
})


def _m473_apply_thr_on() -> bool:
    """★473刀18：`approved=0` 告警连击限流的灰度开关（缺省开）。

    ★`0` 与 `None` 必须是**两个意思**：`None` = 没配（按缺省开），
      `0`/`False` = 显式关（逐字回滚 442/444 的原有行为）。
      所以这里**不用** ``getattr(cfg, X, True) or True`` —— 那会把 0 吞成 True。
    """
    try:
        import config as _cfg473
        _v = getattr(_cfg473, "ENABLE_M473_APPLY_NOAPPROVED_THROTTLE", None)
        if _v is None:
            return True
        return bool(_v)
    except Exception as _e:
        silent_exc(_e, "main.py:_m473_apply_thr_on", level="debug")
        return True


def _m422_count_approved_pending() -> dict:
    """待落地 approved 件统计（**只读**：走 PatchManager 的读口，不写任何文件）。

    ★468刀5：补上 `pending` 键。此前这里只返回 approved/dead/live，
    而调用方读的是 `_cnt.get("pending", 0)` ⇒ **恒为 0**，
    于是同一处的 `warning if _pend_n > 0 else debug` 永久走 debug：
    440刀3 想解决的「apply=0 静默不说话」被这个缺键又变回了静默。
    T0 实测 2026-11-06 16:19:17：队列实有 9 条，日志仍打 `pending=0`，
    且分级永远落在 DEBUG（真卡住也不告警）。

    `pending` 口径 = 队列中**尚未 applied 且状态不属于 `_M422_DONE_STATUS`**
    的条数，即「理论上还有机会被审批/落地」的件数——这才是「真卡住」的判据。
    已终态的历史残留不算，避免 442 批「夜间 106 条告警」的老问题复发。
    """
    _out = {"approved": 0, "dead": 0, "live": 0, "pending": 0}
    try:
        from nucleus.reasoning.PatchManager import PatchManager
        _pm = PatchManager(os.path.dirname(os.path.abspath(__file__)))
        _rows = _pm._load_patch_list(_pm._pending_file)
    except Exception as _e:
        silent_exc(_e, "main.py:_m422_count_approved_pending", level="warning")
        return _out
    if not isinstance(_rows, list):
        return _out
    _dead = _m422_dead_patch_ids()
    for _p in _rows:
        if not isinstance(_p, dict):
            continue
        if _p.get("applied") is True:
            continue
        if str(_p.get("status") or "") not in _M422_DONE_STATUS:
            _out["pending"] += 1
        if str(_p.get("status") or "") != "approved":
            continue
        _out["approved"] += 1
        if str(_p.get("id") or "") in _dead:
            _out["dead"] += 1
    _out["live"] = _out["approved"] - _out["dead"]
    return _out


def _m422_apply_guard(framework, now: float | None = None) -> tuple:
    """三道闸全过才允许周期 apply；返回 (allowed, reason)。"""
    _now = float(time.time() if now is None else now)
    _forbid_until = float(getattr(framework, "_self_modify_forbidden_until", 0.0) or 0.0)
    if _now < _forbid_until:
        return False, "self_modify_forbidden(remain=%.0fs)" % (_forbid_until - _now)
    _bucket: dict = {}
    try:
        from nucleus.reasoning.PatchManager import PatchManager
        _pm = PatchManager(os.path.dirname(os.path.abspath(__file__)))
        _bucket = _pm.memory_restart_bucket_state()
    except Exception as _e:
        # 读数失败不 fail-open 也不 fail-closed：按"未锁"继续，但留痕（与 335刀6 熔断同口径）
        silent_exc(_e, "main.py:_m422_apply_guard", level="warning")
        _logger.warning("[422刀3][周期apply] 重启计数桶读数失败 ⇒ 按未锁处理（不猜上限）")
        _bucket = {}
    if _bucket.get("locked"):
        return False, (
            f"restart_locked(counter={_bucket.get('counter')}"
            f"/{_bucket.get('max')}"
            f" remain={float(_bucket.get('remain_sec') or 0.0):.0f}s)")
    try:
        _fh350_touch()
    except Exception as _e_hb350:
        from nucleus._silent_except import silent_exc as _sx_hb350
        _sx_hb350(_e_hb350, "main.faulthandler.touch", level="debug")
    _boot = float(_M422_APPLY_TICK.get("boot_ts") or 0.0)
    if _boot > 0:
        _age = _now - _boot
        if _age < _M422_MIN_RUN_WINDOW_SEC:
            return False, (f"min_run_window(age={_age:.0f}s"
                           f"<{_M422_MIN_RUN_WINDOW_SEC:.0f}s)")
    return True, ""


def _m422_periodic_apply_tick(framework, now: float | None = None) -> dict:
    """主循环每拍调用；内部按墙钟 300s 节流。放行且**有活件**才走「应用+重启」。

    Returns: `{"status": ...}`；`status=="applied_restarting"` ⇒ 调用方必须 `sys.exit(0)`。
    """
    _now = float(time.time() if now is None else now)
    _st = _M422_APPLY_TICK
    if not _st.get("boot_ts"):
        _st["boot_ts"] = _now
        _logger.info(
            "[422刀3][周期apply] 挂载起算 interval=%.0fs window=%.0fs retry_max=%d"
            "（首次真正动手不早于启动后 %.0fs）",
            _M422_APPLY_INTERVAL_SEC, _M422_MIN_RUN_WINDOW_SEC,
            _M422_APPLY_RETRY_MAX, _M422_MIN_RUN_WINDOW_SEC)
    if not _st.get("last_tick_ts"):
        # 首拍**只起算**（与 `dispatch_on_tick` 同款：挂载瞬间不抢跑一拍）
        _st["last_tick_ts"] = _now
        return {"status": "armed", "interval_sec": _M422_APPLY_INTERVAL_SEC}
    _last = float(_st.get("last_tick_ts") or 0.0)
    if (_now - _last) < _M422_APPLY_INTERVAL_SEC:
        return {"status": "not_due",
                "remain_sec": round(_M422_APPLY_INTERVAL_SEC - (_now - _last), 1)}
    _st["last_tick_ts"] = _now
    _st["ticks"] = int(_st.get("ticks") or 0) + 1
    _ok, _why = _m422_apply_guard(framework, _now)
    if not _ok:
        _k = str(_why).split("(")[0]
        _st["skipped"][_k] = int(_st["skipped"].get(_k, 0)) + 1
        _st["last_reason"] = _why
        _logger.debug("[422刀3][周期apply] 闸门拦下 ⇒ 跳过: %s", _why)
        return {"status": "blocked", "reason": _why}
    _cnt = _m422_count_approved_pending()
    _st["last_count"] = _cnt
    if int(_cnt.get("approved", 0)) <= 0:
        _st["last_reason"] = "no_approved"
        # ★440刀3：apply=0 不再"静默不说话"。此前这里直接 return，一行日志都没有，
        #   于是"链路断了"与"本来就没事可做"在日志里长得一模一样。
        #   现在把「pending 有多少、approved 有多少、最近一条 approved 是什么时候」一次说清，
        #   并给出**下一步动作**——没有这条，排障只能靠翻文件。
        _pend_n = int(_cnt.get("pending", 0) or 0)
        _appr_n = int(_cnt.get("approved", 0) or 0)
        _last_appr = _cnt.get("last_approved_at") or 0
        # ★473刀18：`_last_appr` 为 0（从未批准过）时**不再算小时数** ——
        #   原实现赋 -1.0 后照打，日志成了「从未（-1.0 小时前）」，读数自相矛盾。
        _age_h = ((time.time() - float(_last_appr)) / 3600.0) if _last_appr else None
        _age_txt = f"（{_age_h:.1f} 小时前）" if _age_h is not None else ""
        # ★473刀18：pending>0 会**永久**每 5 分钟刷一条 WARNING（实测 12:36~13:01
        #   已 6 条 ⇒ 一天 288 条）。而「队列里有件等着人工批」是**稳定状态**，
        #   不是持续故障 ⇒ 复用 alert_dedup 的连击限流：连续 3 次（≈15 分钟）
        #   才 WARNING，之后每 1800s 再报一次（消息带连续次数，能看出等了多久）。
        #   ★判据自身异常 ⇒ 照常告警（`_emit=True`），绝不因限流失效而静默丢日志。
        _emit422, _streak422 = True, 0
        if _pend_n > 0:
            try:
                from nucleus import alert_dedup as _ad422
                if _m473_apply_thr_on():
                    _emit422, _streak422 = _ad422.should_warn_streak(
                        "m422_apply_no_approved", threshold=3, renotify_sec=1800.0)
                else:
                    _emit422, _streak422 = True, 0   # 灰度关 ⇒ 逐字回滚旧行为
            except Exception as _e422d:
                silent_exc(_e422d,
                           "main.py:_m422_periodic_apply_tick 473刀18 限流",
                           level="debug")
                _emit422, _streak422 = True, 0
        else:
            try:
                from nucleus import alert_dedup as _ad422r
                _ad422r.reset_streak("m422_apply_no_approved")
            except Exception as _e422r:
                silent_exc(_e422r,
                           "main.py:_m422_periodic_apply_tick 473刀18 reset",
                           level="debug")
        # ★444刀4：**分级**——「队列里本来就没东西」和「有东西却批不出来」是两件事。
        #   442 一律打 WARNING ⇒ 夜间 10 小时 106 条，其中绝大多数是 pending=0 的空转。
        #   pending==0 ⇒ DEBUG（无事可做不是告警）；pending>0 ⇒ WARNING（真卡住了）。
        # ★473刀18：`verified` 不会自动转 approved（信任分/核心文件闸），
        #   所以「有 pending 却无 approved」最常见的原因是**在等人批**，
        #   不是审批桥故障 —— 文案把这条放最前，避免把人引向错误方向。
        _log444 = (_logger.warning
                   if (_pend_n > 0 and _emit422) else _logger.debug)
        _b422_tail_fmt = ""
        _b422_tail_args: tuple = ()
        if _pend_n > 0 and bool(getattr(config, "M49490_BLOCKER_AGG_LOG", False)):
            try:
                from nucleus.reasoning.PatchManager import PatchManager as _PM49490
                _pm49490 = _PM49490(os.path.dirname(os.path.abspath(__file__)))
                _b422_tail_fmt = "｜挡因分布=%s"
                _b422_tail_args = (_pm49490.m332_blocker_summary_text(),)
            except Exception as _e49490m:
                silent_exc(_e49490m,
                           "main.py:_m422_periodic_apply_tick M49490 挡因摘要",
                           level="debug")
                _b422_tail_fmt = "｜挡因分布=%s"
                _b422_tail_args = ("unavailable",)
        _log444(
            "[422刀3][周期apply] approved=0 ⇒ 本轮不应用：pending=%d approved=%d "
            "最近一条 approved=%s%s｜连续第 %d 次｜建议：先确认队列里是否有**需人工批准**的件"
            "（verified/pending 不会自动转 approved），再查审批桥是否放行、"
            "pending 是否全被判 stale、或基线闸门 baseline_positive 是否拦住了"
            + _b422_tail_fmt,
            _pend_n, _appr_n,
            (time.strftime("%m-%d %H:%M", time.localtime(_last_appr)) if _last_appr else "从未"),
            _age_txt, _streak422, *_b422_tail_args)
        return {"status": "idle", "count": _cnt}
    if int(_cnt.get("live", 0)) <= 0:
        # 有 approved 件但**全部**已 dead ⇒ 重启只会空转，明确拒绝（防无限重启末闸）
        _st["last_reason"] = "retry_exhausted"
        _logger.warning(
            "[422刀3][周期apply] approved=%d 全部已 dead ⇒ 不重启"
            "（防循环闸生效；要重试请人工清 apply_retry_422.json）", _cnt.get("approved"))
        return {"status": "blocked", "reason": "retry_exhausted", "count": _cnt}
    _logger.info(
        "[422刀3][周期apply] 到点且有活件 ⇒ 应用并重启: approved=%d live=%d dead=%d "
        "ticks=%d fired=%d",
        _cnt.get("approved"), _cnt.get("live"), _cnt.get("dead"),
        _st["ticks"], _st["fired"])
    _st["fired"] = int(_st.get("fired") or 0) + 1
    _st["last_result"] = None
    _restarting = False
    try:
        # ★472刀1：**先 apply，后停机**。旧顺序是「先 framework.stop() 再 apply」，
        #   一旦 apply 一条都没落地（applied=0），既不重启也不退出 ⇒ 系统被拆成僵尸态。
        #   2026-11-06 20:37 活体事故：心脏停在 171 拍、心跳链断裂、皮层停摆，
        #   之后 45 分钟主循环还在打点但 [time.tick] 再不发布，对话永远没有回复。
        #   停机不可逆，只能排在「已确认要重启」之后。
        _restarting = bool(_apply_pending_patches_and_restart(framework, defer_spawn=True))
    except Exception as _ae:
        silent_exc(_ae, "main.py:_m422_periodic_apply_tick apply", level="warning")
        _logger.warning("[422刀3][周期apply] 应用入口异常（忽略，下拍再试）: %s: %s",
                        type(_ae).__name__, _ae)
    # 无论是否重启都要落账：否则"应用失败但没触发重启"这条路径永远进不了重试队列
    _note = _m422_note_apply_result(_st.get("last_result"), now=_now)
    if not _restarting:
        # ★472刀1：没落地 ⇒ 系统一根毫毛都没动，继续正常跑；补丁留在队列等下拍/次日。
        return {"status": "applied_no_restart", "count": _cnt, "note": _note}
    # ★472刀1：补丁已落地 ⇒ 此刻才停机，然后拉起接班进程（顺序不可换）。
    #   stop 抛异常也必须继续 spawn：补丁已在磁盘上，不重启就永远不生效。
    try:
        if framework is not None and hasattr(framework, "stop"):
            framework.stop()
    except Exception as _se:
        silent_exc(_se, "main.py:_m422_periodic_apply_tick stop", level="warning")
        _logger.warning("[472刀1][周期apply] 停机异常（补丁已落地，继续拉起接班进程）: %s: %s",
                        type(_se).__name__, _se)
    if not _spawn_self_restart(reason="m422_periodic_apply"):
        # 接班进程起不来是致命的：系统已停、补丁已落地 ⇒ 只能靠调用方 sys.exit 收尾，
        #   finally 里的清理段会保存快照，不至于丢状态。
        _logger.error("[472刀1][周期apply] 接班进程启动失败 ⇒ 交由主循环退出收尾")
    return {"status": "applied_restarting", "count": _cnt, "note": _note}


def get_m422_apply_tick_state() -> dict:
    """★422刀3：周期 apply 运行态快照（只读拷贝；报表 / 单测 / 活体核对用）。"""
    _st = _M422_APPLY_TICK
    return {"interval_sec": _M422_APPLY_INTERVAL_SEC,
            "min_run_window_sec": _M422_MIN_RUN_WINDOW_SEC,
            "retry_max": _M422_APPLY_RETRY_MAX,
            "boot_ts": _st.get("boot_ts"),
            "last_tick_ts": _st.get("last_tick_ts"),
            "ticks": _st.get("ticks"), "fired": _st.get("fired"),
            "skipped": dict(_st.get("skipped") or {}),
            "last_reason": _st.get("last_reason"),
            "last_count": dict(_st.get("last_count") or {})}



def _apply_pending_patches_and_restart(framework, defer_spawn: bool = False) -> bool:
    """
    ★进化闭环升级(完美级): 应用待批准的补丁并重启验证。

    从 finally 退出块中抽取，使「应用+重启」既可被「框架退出」触发，
    也可被主循环中的「立即应用请求」标记主动触发（打通「验证通过即应用」）。

    返回 True 表示已应用补丁并触发重启（调用方应立即 sys.exit）。
    """
    try:
        from nucleus.reasoning.PatchManager import PatchManager
        _patch_mgr = PatchManager(os.path.dirname(os.path.abspath(__file__)))
        if time.time() < getattr(framework, "_self_modify_forbidden_until", 0.0):
            _logger.info("[补丁] 自我修改约束已触发，跳过自动应用补丁")
            _patch_result = {"applied": 0, "failed": 0, "details": [], "skipped_constraint": True}
        else:
            # ★447刀2：统一走带锁入口 —— 周期 tick / 退出 finally / 立即请求
            #   三个触发口可能同时进，裸调 apply_all_pending 会让同一补丁被两路
            #   同时替换（后写覆盖前写，两边都报 applied）。
            _patch_result = _patch_mgr.apply_approved_once(reason="main:apply_pending")
        # ★422刀3：把本次结果挂到周期 apply 的运行态上（重试队列从这里消费）
        _M422_APPLY_TICK["last_result"] = _patch_result
        if _patch_result["applied"] > 0 or _patch_result["failed"] > 0:
            _logger.info(f"[补丁] 应用完成: {_patch_result['applied']}个成功, {_patch_result['failed']}个失败")
            for _detail in _patch_result["details"]:
                _icon = "✅" if _detail['status'] == 'applied' else "❌"
                _reason = _detail.get('reason', '')
                _m49366_safe_print(f"  {_icon} {os.path.basename(_detail['file'])}{(' - ' + _reason) if _reason else ''}")
            # 自动重启验证（N-3①②：验证不可判定时抑制整机自重启）
            if _patch_result.get("applied", 0) > 0 and not _patch_result.get("restart_allowed", True):
                _logger.info("[N-3①②] 已应用补丁但验证不可判定，抑制整机自重启（待人工/活体核验）")
            elif _patch_result.get("applied", 0) > 0:
                # ★v23.0新增：发送补丁应用通知（复用桥接器连接）
                if hasattr(framework, 'wecom_bridge') and framework.wecom_bridge:
                    _patch_files = [os.path.basename(d['file']) for d in _patch_result['details'] if d.get('status') == 'applied']
                    framework.wecom_bridge.send_notification(
                        "补丁应用",
                        f"成功应用{_patch_result['applied']}个补丁\n"
                        f"修改文件: {', '.join(_patch_files[:5])}\n"
                        f"即将自动重启验证"
                    )
                # ★v23.0新增：写入待验证标记
                try:
                    from nucleus.reasoning.SelfVerifier import SelfVerifier
                    _verifier = SelfVerifier(os.path.dirname(os.path.abspath(__file__)))
                    # ★493.92 项3（P1，补烛微 S25 的半接线）：**补传 files**。
                    #   `mark_pending(applied_count, files=None)` 的 `files` 决定
                    #   `pending_files` 是否非空；`SelfVerifier` 里 `if files:` 才联动写
                    #   `auto_commit_own_patches` 的 `pending_commit_marker.json`
                    #   （`:53`）—— **只传 applied 时 marker 永不写** ⇒ apply 成功的
                    #   补丁永远进不了收口链（补丁链 degraded 的候选卡点 ②）。
                    #   这里传「实际应用成功」的文件列表（`status` 含 applied）。
                    _m49392_files = []
                    try:
                        for _d92 in (_patch_result.get("details") or []):
                            _f92 = _d92.get("file")
                            _st92 = str(_d92.get("status") or "")
                            if _f92 and ("applied" in _st92 or "success" in _st92):
                                _m49392_files.append(str(_f92))
                    except Exception as _e92f:  # noqa: BLE001
                        silent_exc(_e92f,
                                   where="main.py::patch.mark_pending.files",
                                   level="debug")
                    _verifier.mark_pending(_patch_result["applied"],
                                           files=_m49392_files or None)
                    _logger.info("[自验证] 已写入待验证标记")
                except Exception as _ve:
                    _logger.info(f"[自验证] 标记写入失败: {_ve}")
                # ★v24.0修复：重启防循环由PatchManager内部持久化计数管理
                _logger.info("[补丁] 补丁已应用，3秒后自动重启框架验证...")
                time.sleep(3)
                # ★472刀1：defer_spawn=True ⇒ 把「拉起接班进程」交给调用方。
                #   只有这样调用方才能做到「先 apply，成功才 stop，再 spawn」：
                #   停机不可逆，绝不能排在 apply 之前（2026-11-06 20:37 僵尸态根因）。
                if defer_spawn:
                    _logger.info("[472刀1] 补丁已落地，接班进程由调用方在停机后拉起")
                    return True
                # ★P0-3: 改用统一自重启入口（独立会话 + PID 登记），
                #   避免被 main() 的 finally 退出清理段 psutil terminate 误杀
                _spawn_self_restart()
                return True
    except Exception as _patch_e:
        _logger.info(f"[补丁] 应用异常: {_patch_e}")
    return False


def _maybe_memory_restart(framework) -> bool:
    """176批段2：内存自动重启触发（默认 ENABLE_MEMORY_AUTO_RESTART=False 不进入）。

    与补丁重启互斥：主循环同区顺序执行，仅一者会 sys.exit（先查内存重启，再查补丁重启）。
    复用 PatchManager 同一 3 次上限计数桶(restart_count.txt)，经 _spawn_self_restart
    触发（子进程 PID 登记于 _SELF_RESTART_CHILD_PIDS，清理段精确跳过＝不回归）。
    """
    try:
        _cfg = sys.modules.get("config")
        if not bool(getattr(_cfg, "ENABLE_MEMORY_AUTO_RESTART", False)):
            return False
        # 互斥（防御）：补丁重启在途则跳过，避免双重启
        if getattr(framework, "_patch_restart_requested", False):
            _logger.info("[内存重启] 补丁重启在途，跳过本次内存重启（互斥）")
            return False
        from nucleus.reasoning.PatchManager import PatchManager
        _pm = PatchManager(os.path.dirname(os.path.abspath(__file__)))
        _state = _pm.memory_restart_bucket_state()
        if _state.get("locked"):
            _logger.warning(
                f"[内存重启] 已达{_state['max']}次上限且冷却未期满，抑制重启"
                f"（剩余约{_state['remain_sec'] // 3600}h{_state['remain_sec'] % 3600 // 60}m）")
            return False
        # 触发（显式 WARNING 标注原因，不吞异常）
        _logger.warning("[内存重启] RSS 连续超限，触发内存自动重启自愈（reason=内存超限）")
        _new = _pm.bump_restart_counter_for_memory_restart()
        if _new < 0:
            _logger.error("[内存重启] 计数桶持久化失败，放弃重启（fail-closed 安全）")
            return False
        _spawn_self_restart()
        return True
    except Exception as _me:
        _logger.error(f"[内存重启] 触发异常(已忽略): {_me}")
        return False


def _prompt_with_timeout(prompt: str, timeout: float):
    """★主线往期批次 相关任务：带超时的 input 包装。

    返回二元组 (answered, value)：
      - answered=True  + value=str ：用户在时限内提交了输入；
      - answered=False + value="" ：超时无输入（调用方按默认值 Y 继续）；
      - answered=False + value=None：EOF / Ctrl+C / 异常（用户取消，视为拒绝）。
    工作线程设为 daemon，主线程超时后立即返回，不会因残留线程阻塞进程退出。
    """
    _ev = threading.Event()
    _box: dict[str, Any] = {}

    def _worker() -> None:
        try:
            _box["v"] = input(prompt)
        except (EOFError, KeyboardInterrupt):
            # ★门禁可见化：用户取消输入属预期路径，但仍留痕便于排查
            _logger.debug("[补丁] 退出确认被用户中断（EOF/Ctrl+C）")
            _box["v"] = None
        except Exception as _we:
            silent_exc(_we, "main.py:3397", level="debug")
            _box["v"] = None
        finally:
            _ev.set()

    _th = threading.Thread(target=_worker, name="pulse-quit-confirm", daemon=True)
    _th.start()
    if not _ev.wait(timeout):
        # 超时：判定为非交互/无输入，交由调用方走「默认 Y」分支
        _logger.info(
            f"[补丁] 退出确认等待 {timeout:.0f}s 无输入，按默认 Y 继续"
        )
        return False, ""
    _val = _box.get("v")
    if _val is None:
        return False, None
    return True, _val


def _quit_patch_gate_allow(channel_registered: bool, non_tty: bool) -> bool:
    """★172刀4：编排补丁闸门纯函数。

    仅当「无人值守通道已注册」（channel_registered）且「stdin 非 TTY」（non_tty）
    同时满足时，才允许非交互默认放行（退出时应用并自重启）；任一不满足返回 False。

    放行权来自通道注册，不来自超时（任务书刀4 纪律）。
    """
    return bool(channel_registered) and bool(non_tty)


def _confirm_apply_pending_on_quit(framework) -> bool:
    """★主线第59批 T4：用户主动退出（SIGINT/SIGTERM）时的待应用补丁确认提示。

    仅在交互终端（sys.stdin.isatty()）弹确认提示，默认 Y（应用并重启验证）；
    非交互终端（作为服务/后台进程运行）的默认放行须以「无人值守通道已注册」
    （NIGHT_ORCH_ENABLED）为前提——通道未注册时不再默认自重启，返回 False；
    无已批准补丁时返回 False；任何异常（无 TTY、import 失败、输入中断）一律
    返回 False 且不阻断退出。

    返回 True 表示应继续调用 _apply_pending_patches_and_restart 应用并重启；
    返回 False 表示跳过应用，直接退出。
    """
    try:
        # ★主线往期批次 相关任务：显式关闭确认（CI/脚本/容器驱动退出）：
        #   PULSE_QUIT_CONFIRM=0 时不做任何交互，直接按「应用并重启」继续。
        _confirm_env = os.environ.get(PULSE_QUIT_CONFIRM_ENV, "").strip().lower()
        if _confirm_env in ("0", "false", "no", "off"):
            return True
        # ★172刀4 编排补丁闸门：非交互终端默认放行须以「无人值守通道已注册」为前提。
        #   通道注册由 NIGHT_ORCH_ENABLED 判定（与 main.py:4051 启动接线同口径）；
        #   通道未注册时非 TTY 不再默认自重启（防退出被劫持），改为直接退出（False）。
        #   —— 放行权来自通道注册，不来自超时（任务书刀4 纪律）。
        _non_tty = not sys.stdin.isatty()
        _channel_registered = bool(getattr(config, "NIGHT_ORCH_ENABLED", True))
        if _non_tty:
            return _quit_patch_gate_allow(_channel_registered, _non_tty)
        from nucleus.reasoning.PatchManager import PatchManager
        _pm = PatchManager(os.path.dirname(os.path.abspath(__file__)))
        _approved = [p for p in _pm.list_pending_patches()
                     if p.get("status") == "approved"]
        if not _approved:
            return False
        _n = len(_approved)
        # ★主线往期批次 相关任务（P1）：超时兜底。
        #   原实现直接调用 input()，在 TTY 阻塞无输入时会把退出路径挂死。
        #   这里改用「工作线程 + 事件超时」：超时后按默认 Y 继续，主线程绝不无限等待。
        _timeout = PULSE_QUIT_CONFIRM_DEFAULT_TIMEOUT
        try:
            _raw_to = os.environ.get(PULSE_QUIT_TIMEOUT_ENV, "").strip()
            if _raw_to:
                _parsed = float(_raw_to)
                if _parsed > 0:
                    _timeout = _parsed
        except (TypeError, ValueError) as _te:
            # ★门禁可见化：非法超时配置回落默认值（往期批次 silent_exc 惯例）
            silent_exc(_te, "main.py:PULSE_QUIT_TIMEOUT_SEC", level="warning")
            _timeout = PULSE_QUIT_CONFIRM_DEFAULT_TIMEOUT
        _answered, _ans = _prompt_with_timeout(
            f"\n[补丁] 检测到 {_n} 个已批准的待应用补丁，"
            f"是否应用并重启验证？(Y/n，默认 Y): ",
            _timeout,
        )
        if not _answered and _ans is None:
            # 用户取消输入（Ctrl+D / Ctrl+C）：视为拒绝，避免意外重启
            return False
        # 超时（_answered=False, _ans=""）或正常输入：按默认 Y 语义判定
        return (_ans or "").strip().lower() in ("", "y", "yes")
    except Exception as _e:
        _logger.warning(f"[补丁] 退出确认提示异常，默认不应用补丁: {_e}")
        return False


def _m367_pool_consume_sources():
    """★367刀1①：解析问题池消费口的**节拍与开关**（值 + 来源），纯函数便于单测。

    为什么单独成函数：改前三来源被合并成一个数，活体看到 `every=300` 时
    分不清「env 指定 300」「config 是 300」「两者都没有走默认」——
    三者运维含义完全不同（前者是人为指定，后者是兜底）。

    Returns:
        `(every:int, every_src:str, consume_on:bool, consume_src:str)`
        `every_src` / `consume_src` ∈ `{"env","config","default"}`。
        非法值回落 300/True 并记 WARNING（保留 351 刀5 原行为）。
    """
    _env = os.environ.get("PULSE_POOL_CONSUME_EVERY", "").strip()
    _cfg_raw = getattr(config, "POOL_CONSUME_EVERY_TICKS", None)
    try:
        if _env:
            _every, _esrc = max(1, int(_env)), "env"
        elif _cfg_raw is not None:
            _every, _esrc = max(1, int(_cfg_raw)), "config"
        else:
            _every, _esrc = 300, "default"
    except (TypeError, ValueError) as _e:
        _every, _esrc = 300, "default"
        logging.getLogger("pulse").warning(
            "[351节拍] 节拍参数非法，回落 300 拍: %s", _e)

    _sw_env = os.environ.get("PULSE_POOL_CONSUME", "").strip()
    if _sw_env in ("0", "false", "False", "off"):
        _on, _osrc = False, "env"
    else:
        _sw_cfg = getattr(config, "ENABLE_AUDIT_POOL_CONSUME", None)
        if _sw_cfg is None:
            _on, _osrc = True, "default"
        else:
            _on, _osrc = bool(_sw_cfg), "config"
    return _every, _esrc, _on, _osrc


def _m340_sync_log(line: str) -> None:
    """★493.340：终局/指纹同步落盘（不走异步队列，进程即将终止时也要写出）。"""
    try:
        _p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs", "pulse.log")
        os.makedirs(os.path.dirname(_p), exist_ok=True)
        with open(_p, "a", encoding="utf-8") as _f:
            _f.write(line.rstrip("\n") + "\n")
    except Exception as _e:
        silent_exc(_e, "main._m340_sync_log", level="debug")


def _m340_startup_fingerprint() -> None:
    """★493.340 刀2：启动第一行业务日志——pid/ppid/cmdline。"""
    import datetime as _dt
    _pid = os.getpid()
    _ppid = os.getppid()
    _gen = "pid%d@%s" % (_pid, _dt.datetime.now().strftime("%Y%m%d-%H%M%S"))
    _line = ("[启动指纹] pid=%d ppid=%d cmdline=%s ts=%s gen=%s"
             % (_pid, _ppid, " ".join(sys.argv), _dt.datetime.now().isoformat(timespec="seconds"), _gen))
    _m340_sync_log(_line)
    try:
        print(_line, flush=True)
    except Exception as _e:
        silent_exc(_e, "main._m340_startup_fingerprint.print", level="debug")
    # 刀3：读上次存活标记，判异常死亡
    try:
        _ap = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "runtime", "alive.json")
        if os.path.isfile(_ap):
            _d = json.load(open(_ap, encoding="utf-8"))
            _old_pid = int(_d.get("pid") or 0)
            _boot = float(_d.get("boot_ts") or 0)
            _alive = False
            try:
                import psutil
                _alive = bool(_old_pid and psutil.pid_exists(_old_pid))
            except Exception as _e340p:
                silent_exc(_e340p, "main._m340_startup_fingerprint.psutil", level="debug")
                _alive = False
            if (not _alive and _old_pid != _pid and (time.time() - _boot) < 86400
                    and not _d.get("clean_exit")):
                _m340_sync_log("[异常死亡] 上次 pid=%s 于 %s 静默消失，未留终局行"
                               % (_old_pid, _d.get("ts")))
    except Exception as _e:
        silent_exc(_e, "main._m340_startup_fingerprint.alive_read", level="debug")


# ★493.359 刀1(A132)：控制台回调对象必须保持模块级引用，防 GC 回收
_CTRL_HANDLER_REF = None
# ★493.360 刀2(A48)：关窗退出闭环（handler 置标志 → 主循环 break → finally 取证 → done）
_M357_CLOSE_EXIT_FLAG = threading.Event()
_M357_CLOSE_DONE = threading.Event()
_M357_CLOSE_MAIN_ACTIVE = False


def _m357_ctrl_handler(_ctrl):
    """★493.359 A132：按事件分流；Ctrl+C(0) return False 放行给 Python 触发 KeyboardInterrupt。"""
    _ev = {0: "CTRL_C_EVENT", 1: "CTRL_BREAK_EVENT", 2: "CTRL_CLOSE_EVENT"}.get(int(_ctrl), "UNKNOWN_%s" % _ctrl)
    if int(_ctrl) == 0:
        # 不吞 Ctrl+C：不写[终局]、return False 让 Python 正常抛 KeyboardInterrupt 走 finally
        return False
    _m340_sync_log("[终局] 收到 %s pid=%d 时间=%s" % (_ev, os.getpid(), time.time()))
    if int(_ctrl) == 2:
        # ★493.360 A48：关窗置退出标志，等主循环优雅退出取证；返回 True 防重入
        try:
            _M357_CLOSE_EXIT_FLAG.set()
            if _M357_CLOSE_MAIN_ACTIVE:
                _M357_CLOSE_DONE.wait(timeout=8.0)
        except Exception as _e360c:
            silent_exc(_e360c, "main._m357_ctrl_handler.close_flag", level="warning")
    return True


def _m340_install_ctrl_handlers() -> None:
    """★493.340 刀1 + ★493.359 A132：注册控制台处理器，关窗/Ctrl+Break 留痕，Ctrl+C 放行。"""
    global _CTRL_HANDLER_REF
    try:
        import ctypes
        _k = ctypes.windll.kernel32  # type: ignore[attr-defined]
        _CTRL_HANDLER_REF = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_uint)(_m357_ctrl_handler)
        _k.SetConsoleCtrlHandler(_CTRL_HANDLER_REF, True)
    except Exception as _e:
        silent_exc(_e, "main._m340_install_ctrl_handlers", level="debug")

def _m389_reflection_scope_approve(patch: dict, root: str | None = None) -> bool:
    """★493.389 刀1(A116)：反思改进版补丁自动批准前必须过 scope 判定并留审批痕；不通过保持 verified。"""
    try:
        from nucleus.evolution import approval_bridge as _ab389
    except Exception as _e389ab:
        silent_exc(_e389ab, "main.m389.approval_bridge_import", level="warning")
        patch["status"] = "verified"
        patch["scope_blocked_reason"] = "approval_bridge_unavailable"
        return False
    try:
        _ok389, _why389 = _ab389.scope_ok(patch)
    except Exception as _e389sc:
        silent_exc(_e389sc, "main.m389.scope_ok", level="warning")
        _ok389, _why389 = False, "scope_check_error"
    if not _ok389:
        patch["status"] = "verified"
        patch["scope_blocked_reason"] = str(_why389)
        try:
            _ab389.note_approval_trace(
                patch, {"gates": {}, "reason": ("scope: " + str(_why389))},
                approved=False, hit=str(_why389), scope=str(_why389),
                blocked="scope", root=root)
        except Exception as _e389tr:
            silent_exc(_e389tr, "main.m389.note_trace_blocked", level="debug")
        return False
    patch["status"] = "approved"
    patch.update({"auto_approved": True, "approved_source": "auto_reflection_fix"})
    try:
        _ab389.note_approval_trace(
            patch, {"gates": {}, "reason": "status=approved"}, approved=True,
            hit="", scope=str(_why389), blocked="", root=root)
    except Exception as _e389tr2:
        silent_exc(_e389tr2, "main.m389.note_trace_ok", level="debug")
    return True


def _finalize_exit(reason: str = "normal_exit", logs_dir: str | None = None,
                    data_dir: str | None = None) -> None:
    """★493.358 刀1(A130)：退出取证必达（normal_exit / self_restart / 异常兜底）。

    写 exit_reason + 清 runtime_started.json + alive.json clean_exit=true；失败只告警不抛。
    """
    try:
        from nucleus.observability import crash_forensics as _cf358
        _cf358.write_exit_reason(reason, logs_dir=logs_dir)
    except Exception as _e358a:
        silent_exc(_e358a, "main.py:_finalize_exit.exit_reason", level="warning")
        try:
            logging.getLogger("pulse").warning(
                "[493.358][A130] 写 exit_reason 失败(%s): %s", reason, type(_e358a).__name__)
        except Exception as _e358b:
            silent_exc(_e358b, "main.py:_finalize_exit.warn", level="debug")
    try:
        from nucleus.runtime_marker import clear_started as _clear358
        _clear358()
    except Exception as _e358c:
        silent_exc(_e358c, "main.py:_finalize_exit.clear_started", level="warning")
    try:
        import json as _j358
        _ad = data_dir or os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                       "data", "runtime")
        _ap = os.environ.get("PULSE_ALIVE_PATH") or os.path.join(_ad, "alive.json")
        _d = {}
        if os.path.isfile(_ap):
            try:
                with open(_ap, encoding="utf-8") as _f:
                    _d = _j358.load(_f) or {}
            except Exception as _e358d:
                silent_exc(_e358d, "main.py:_finalize_exit.alive_read", level="debug")
                _d = {}
        if not isinstance(_d, dict):
            _d = {}
        _d["clean_exit"] = True
        _d["exit_reason"] = reason
        _d["exit_ts"] = time.time()
        os.makedirs(os.path.dirname(_ap) or ".", exist_ok=True)
        _tmp = _ap + ".tmp"
        with open(_tmp, "w", encoding="utf-8") as _f:
            _j358.dump(_d, _f, ensure_ascii=False)
        os.replace(_tmp, _ap)
    except Exception as _e358e:
        silent_exc(_e358e, "main.py:_finalize_exit.alive", level="warning")
        try:
            logging.getLogger("pulse").warning(
                "[493.358][A130] 写 alive clean_exit 失败: %s", type(_e358e).__name__)
        except Exception as _e358f:
            silent_exc(_e358f, "main.py:_finalize_exit.alive_warn", level="debug")

    try:
        _M357_CLOSE_DONE.set()
    except Exception as _e360d:
        silent_exc(_e360d, "main._finalize_exit.close_done", level="debug")


def main():
    """
    主入口函数（v9.5）。
    """
    framework = None
    # ★493.340：启动指纹 + 控制台终局处理（第一件事，早于任何业务）
    _m340_startup_fingerprint()
    # ★493.356 刀3.3：启动标记 + 上次硬杀检测
    try:
        from nucleus.runtime_marker import mark_started as _mark356
        _prev356 = _mark356()
        if _prev356 is not None:
            _pid356 = _prev356.get("pid", "?")
            _at356 = _prev356.get("started_at_str") or _prev356.get("started_at", "?")
            logging.getLogger("pulse").warning(
                "[框架] [WARNING] 上次进程 pid=%s 于 %s 启动，未检测到正常退出记录（可能被强杀）。"
                "建议检查 logs\\pulse_crash.log", _pid356, _at356)
    except Exception as _e356m:
        silent_exc(_e356m, "main.py:356 mark_started", level="debug")
    _m340_install_ctrl_handlers()
    # ★主线往期批次 相关任务（Dxxx）：启动即把 pulse.* 的 ERROR/CRITICAL 桥接进 error_snapshots，
    #   故障面板/HTTP 从此可见（"9类故障全盲"治理）；下次重启生效。
    try:
        from nucleus.runtime_metrics import install_error_capture
        install_error_capture()
    except Exception as _se:
        silent_exc(_se, "main.py:3384", level="debug")
    try:
        framework = PulseFramework()
    except RuntimeError as e:
        _m49366_safe_print(f"[框架] 前置检查失败: {e}")
        # ★v23.0新增：启动失败时尝试自动回退
        try:
            from nucleus.reasoning.SelfVerifier import SelfVerifier
            _verifier = SelfVerifier(os.path.dirname(os.path.abspath(__file__)))
            if _verifier.has_pending():
                _logger.info("[自验证] 检测到启动失败且有待验证补丁，尝试回退...")
                from nucleus.reasoning.PatchManager import PatchManager
                _patch_mgr = PatchManager(os.path.dirname(os.path.abspath(__file__)))
                if _patch_mgr.rollback_last():
                    _logger.info("[自验证] 回退成功，3秒后重启...")
                    # ★v24.0修复：回退重启前先停止框架保存快照，避免双进程争抢
                    if framework is not None:
                        try:
                            framework.stop()
                        except Exception as e:
                            silent_exc(e, "main.py:3328", level="debug")
                    time.sleep(3)
                    # ★P0-3: 统一自重启入口（独立会话 + PID 登记）
                    _spawn_self_restart()
                    sys.exit(0)
                else:
                    _logger.info("[自验证] 回退失败，请人工介入")
        except Exception as _se:
            silent_exc(_se, "main.py:3336", level="debug")
        # 如果初始化中途失败但framework对象已创建，尝试清理
        if framework is not None:
            try:
                framework.stop()
            except Exception as _se:
                silent_exc(_se, "main.py:3342", level="debug")
        sys.exit(1)

    exit_requested = False
    # ★主线第59批 T4：标记「用户主动退出」（SIGINT/SIGTERM），用于退出时补丁确认提示。
    #   与异常/强制退出区分，避免干扰故障自愈/回退流程。
    user_quit_requested = False

    def signal_handler(sig, frame):
        nonlocal exit_requested, user_quit_requested
        exit_requested = True
        user_quit_requested = True

    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    # ★473刀20：控制台退出命令（exit / quit / q / 退出）
    #   背景：`exit_requested` 原本**只由 SIGINT/SIGTERM 置位**（signal_handler）。
    #   在 cmd 窗口里敲 exit 只是把字符留在控制台输入缓冲区，没人读 ⇒ 看起来像
    #   "退不出框架"。而 start_tongtong.bat 的注释写着「在对话里输入 quit / exit」——
    #   那句承诺从来没实现过（全库只有一处 input()，在退出确认里）。
    #
    #   ★为什么用 msvcrt 轮询而不是 readline 线程：
    #   `_confirm_apply_pending_on_quit` 在退出时会 `input()` 读 y/n。阻塞式
    #   readline 线程会与它抢 stdin（谁先读到谁吃掉）⇒ 确认框收不到输入。
    #   轮询以 `exit_requested` 为循环条件 ⇒ 主循环一退，监听器当拍就停，
    #   确认框拿到的是干净的 stdin。
    def _m473_console_exit_worker():
        """轮询控制台按键，凑出 exit/quit 就优雅停机。Windows 专用，失败即静默退出。"""
        try:
            import msvcrt
        except Exception as _e0:
            silent_exc(_e0, "main.py:_m473_console_exit_worker import", level="debug")
            return
        _buf = ""
        while not exit_requested:
            try:
                if not msvcrt.kbhit():
                    time.sleep(0.15)
                    continue
                _ch = msvcrt.getwch()
            except Exception as _e1:
                silent_exc(_e1, "main.py:_m473_console_exit_worker 读键", level="debug")
                return
            # 方向键/功能键是两字节前缀（\x00 / \xe0），把尾字节吃掉，别当命令
            if _ch in ("\x00", "\xe0"):
                try:
                    msvcrt.getwch()
                except Exception as _e2:
                    silent_exc(_e2, "main.py:_m473_console_exit_worker 特殊键",
                               level="debug")
                continue
            if _ch == "\x08":
                _buf = _buf[:-1]
                continue
            if _ch in ("\r", "\n"):
                _cmd = _buf.strip().lower()
                _buf = ""
                if _cmd in ("exit", "quit", "q", "退出"):
                    _m49366_safe_print("\n[框架] 收到退出命令 ⇒ 正在优雅停机（等同 Ctrl+C）…")
                    try:
                        _logger.info("[控制台] 退出命令 %r ⇒ exit_requested=True", _cmd)
                    except Exception as _e3:
                        silent_exc(_e3, "main.py:_m473_console_exit_worker 留痕",
                                   level="debug")
                    signal_handler(None, None)
                    return
                continue
            # 只留尾部 32 字符：无回车乱敲也不会把内存涨上去
            _buf = (_buf + _ch)[-32:]

    # 灰度开关：False ⇒ 逐字回滚（不启监听、不打印提示）
    _m473_exit_cmd_on = True
    try:
        _v473c = getattr(config, "ENABLE_M473_CONSOLE_EXIT_CMD", None)
        _m473_exit_cmd_on = True if _v473c is None else bool(_v473c)
    except Exception as _e4:
        silent_exc(_e4, "main.py:_m473 console 开关", level="debug")
    if _m473_exit_cmd_on:
        try:
            _m473_is_tty = bool(sys.stdin is not None and sys.stdin.isatty())
        except Exception as _e5:
            silent_exc(_e5, "main.py:_m473 console isatty", level="debug")
            _m473_is_tty = False
        if _m473_is_tty:
            try:
                threading.Thread(target=_m473_console_exit_worker,
                                 name="m473-console-exit", daemon=True).start()
                _m49366_safe_print("[框架] 控制台输入 exit 或 quit 可优雅退出（等同 Ctrl+C）")
            except Exception as _e6:
                silent_exc(_e6, "main.py:_m473 console 启动", level="debug")
        else:
            # ★493.356 刀3.1：isatty=False 不许静默，WARNING 进 pulse.log
            try:
                logging.getLogger("pulse").warning(
                    "[框架] [WARNING] 控制台退出命令不可用（stdin 非终端）。"
                    "停止请用：①在 data\\ 放 shutdown_request.json ②按 Ctrl+C ③执行 stop_tongtong.bat")
            except Exception as _e_warn356:
                silent_exc(_e_warn356, "main.py:356 isatty warning", level="debug")

    # P1修复：全局异常钩子——任何线程（含守护线程）抛出的未捕获异常都写入崩溃日志，
    # 避免"静默退出"无迹可寻（此前框架在 flaky 硬件上卡死后被外部杀掉，无任何日志）。
    # --- 406 刀2 未捕获异常接免疫系统 ---
    # D 档 #15：PulseWhiteCell 订了 SystemEvent.ERROR_REPORT 且真能跑 `_attempt_repair`，
    # 但全库零发射端 —— 而 `_crash_hook` 就是现成的"全局异常钩子"。
    # 节流理由：某线程反复抛同一个异常时，每抛一次都让免疫系统跑一遍修复，
    # 代价远高于写一行崩溃日志 ⇒ 按「异常指纹」限频 + 全程总量上限。
    _m406_er_state = {"last": {}, "total": 0}
    _M406_ER_MAX_TOTAL = 50
    _M406_ER_MIN_INTERVAL = 60.0

    def _crash_hook(exc_type, exc_value, exc_tb):
        import traceback as _tb
        _msg = "".join(_tb.format_exception(exc_type, exc_value, exc_tb))
        try:
            from nucleus.crash_log import write_segment as _crash_write356
            _crash_write356(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] UNCAUGHT {exc_type.__name__}:\n{_msg}\n")
        except Exception as _se:
            silent_exc(_se, "main.py:3368", level="debug")
        try:
            _tb.print_exception(exc_type, exc_value, exc_tb)
        except Exception as _se:
            silent_exc(_se, "main.py:3372", level="debug")
        # ★406 刀2：把未捕获异常接到免疫系统（system.error_report）。
        #   这里**只上报**，是否修复、怎么修由 `PulseWhiteCell._on_error_report` 决定；
        #   本块任何失败都不得影响崩溃日志与堆栈打印 —— 那是最后的取证途径。
        try:
            _fw406 = framework
            _pc406 = getattr(_fw406, "pulse_core", None) if _fw406 is not None else None
            _if406 = getattr(_fw406, "info_field", None) if _fw406 is not None else None
            _key406 = f"{exc_type.__name__}:{str(exc_value)[:80]}"
            _now406 = time.time()
            if (_pc406 is not None and _if406 is not None
                    and _m406_er_state["total"] < _M406_ER_MAX_TOTAL
                    and _now406 - _m406_er_state["last"].get(_key406, 0.0)
                    >= _M406_ER_MIN_INTERVAL):
                _m406_er_state["last"][_key406] = _now406
                _m406_er_state["total"] += 1
                from nucleus.const import SystemEvent as _SysEv406
                _pulse406 = _pc406.emit(
                    source_organ="框架",
                    event_type=_SysEv406.ERROR_REPORT,
                    payload={
                        "error_type": exc_type.__name__,
                        "error_message": str(exc_value)[:500],
                        "source_organ": "框架",
                        "origin": "uncaught_exception",
                    },
                    priority=8,
                    layer="L0",
                )
                _if406.publish(_pulse406)
        except Exception as _se406:
            silent_exc(_se406, "main.py:3378", level="debug")

        # ★493.111 刀3d：崩溃取证落盘（append `logs/exit_reason.jsonl`）。
        #   **不用 atexit**（本框架走 os._exit，atexit 永不执行）；失败绝不影响退出。
        try:
            from nucleus.observability import crash_forensics as _cf111d
            _cf111d.write_exit_reason(
                "uncaught_exception",
                exc_type=exc_type.__name__,
                exc_msg=str(exc_value)[:500])
        except Exception as _e111d:  # noqa: BLE001
            silent_exc(_e111d, "main.py:493111 刀3d crash_hook", level="debug")

    sys.excepthook = _crash_hook
    threading.excepthook = lambda args: _crash_hook(
        args.exc_type, args.exc_value, args.exc_traceback)

    # ★493.102 刀3（M2-1b）：tracemalloc 常驻早启动挂载（native 7.17GB 归属定位）。
    #   默认 False 零开销（不启动 tracemalloc，与现状完全一致）；True 时在
    #   framework.start() 之前启动，覆盖业务代码触发的 native 分配。
    #   framenum 取 M493_TRACEMALLOC_FRAMENUM（默认 30，25~50 折中）。
    #   采样落盘在 PulseMetricsCollector 复用 health_snapshot 节奏（见 _m493102_*）。
    #   任何失败都不阻塞启动（silent_exc 留痕）。
    try:
        import config as _cfg_m493102
        import tracemalloc as _tm_m493102
        _m493102_on = bool(getattr(_cfg_m493102, "ENABLE_M493102_TRACEMALLOC_RESIDENT", False))
        if _m493102_on and not _tm_m493102.is_tracing():
            _m493102_framenum = int(getattr(_cfg_m493102, "M493_TRACEMALLOC_FRAMENUM", 30) or 30)
            # ★493.214A：framenum 防呆（≥20 硬拒不启动；6–19 警告；≤5 信息）
            _allow214, _lvl214, _why214 = _m214_framenum_verdict(_m493102_framenum)
            _lg214 = logging.getLogger("pulse")
            if not _allow214:
                _lg214.error(
                    "[493.214A] tracemalloc framenum=%d ≥20 禁止启动"
                    "（历史 framenum=30 致 heap +9.2GB；烛微 199A：20–25 无安全边界）"
                    "→ 本次不启动 tracemalloc", _m493102_framenum)
            elif _lvl214 == "warning":
                _lg214.warning(
                    "[493.214A] tracemalloc framenum=%d 属未评估档 6–19"
                    "（烛微 199A 仅验证 ≤5），按原值启动", _m493102_framenum)
                _tm_m493102.start(_m493102_framenum)
            else:
                _lg214.info(
                    "[493.214A] tracemalloc framenum=%d 低帧档（≤5），按原值启动",
                    max(1, _m493102_framenum))
                _tm_m493102.start(max(1, _m493102_framenum))
    except Exception as _m493102_se:  # noqa: BLE001
        silent_exc(_m493102_se, "main.py:493.102 刀3 tracemalloc 早启动", level="debug")

    # ★493.131 刀2（承接 129 刀32 挂载）：伦理词表启动自检
    try:
        from nucleus.security.sandbox_limits import check_ethics_keyword_table as _chk131
        _r131 = _chk131()
        if not _r131.get("ok"):
            logging.getLogger("pulse").warning(
                "[493.131] 伦理词表自检异常：count=%s reason=%s",
                _r131.get("count"), _r131.get("reason"))
    except Exception as _e131:
        silent_exc(_e131, "main.py:493.131 刀2 伦理词表自检", level="debug")
    # 启动框架
    framework.start()

    # ★493.111 刀3c：标注**上次退出原因**（系统事件 1074/6008/6006→6005）。
    #   只打一行 INFO，不落新文件；取不到/超时/非 Windows ⇒ 「未知」（**不许猜**）。
    try:
        from nucleus.observability import crash_forensics as _cf111c
        _lbl111c, _src111c, _det111c = _cf111c.last_exit_reason()
        logging.getLogger("pulse").info(
            "[493.111 刀3c] %s（来源=%s %s）", _lbl111c, _src111c, _det111c)
    except Exception as _e111c:  # noqa: BLE001
        silent_exc(_e111c, "main.py:493111 刀3c last_exit_reason", level="debug")

    # ★437刀2：历史备份清理（.bak / .bak.N / .trim.bak）—— 延迟 20s 的低优先级守护线程。
    #   为什么延迟：启动窗口内 L0/L1 池在建、语义模型在加载，不要这时候抢 IO。
    #   保护名单在 utils/backup_retention.py：evidence_chain_freeze* / _archive 整棵跳过。
    #   节流：默认 24h 一次（data/monitor/backup_sweep_stamp.json），
    #   清单：data/monitor/backup_sweep_last.json。关闸：ENABLE_M437_BACKUP_RETENTION=False。
    try:
        from utils.backup_retention import start_sweeper_thread as _m437_start_sweeper
        framework._m437_sweep_thread = _m437_start_sweeper("data", delay_sec=20.0)
    except Exception as _se:
        silent_exc(_se, "main.py:437刀2 备份清理线程", level="warning")

    # ★v23.0新增：为内在世界设置框架引用，供自动升级窗口检查使用
    try:
        if hasattr(framework, 'inner_world') and framework.inner_world:
            framework.inner_world.set_framework_ref(framework)
    except Exception as _se:
        silent_exc(_se, "main.py:3385", level="debug")

    # ★v23.0新增：企业微信对话桥接器（对话+通知，单一长连接）
    # ★安全修复：凭证改为从 config（环境变量）读取，不再硬编码明文
    try:
        from nucleus.wecom_chat_bridge import WeComChatBridge
        if not getattr(config, "WECOM_BOT_ID", "") or not getattr(config, "WECOM_SECRET", ""):
            raise ValueError("企业微信凭证未配置：请设置环境变量 WECOM_BOT_ID / WECOM_SECRET")
        wecom_bridge = WeComChatBridge(
            bot_id=config.WECOM_BOT_ID,
            secret=config.WECOM_SECRET,
            info_field=framework.info_field,
            pulse_core=framework.pulse_core,
            framework=framework,
            admin_userid=getattr(config, "WECOM_ADMIN_USERID", ""),
        )
        wecom_bridge.start()
        framework.wecom_bridge = wecom_bridge
        _m49366_safe_print("[企业微信] 对话桥接器已启动（对话+通知单一连接）")
        # 发送启动通知
        _online_organs = len([o for o in framework.organs.values() if o is not None])
        _total_organs = len(framework.organs)
        wecom_bridge.send_notification(
            "框架启动",
            f"曈曈已成功启动\n{_online_organs}/{_total_organs}个器官在线（实时扫描）\n知识节点: {framework.node_pool.count()}个"
        )
    except Exception as e:
        logging.getLogger("pulse").warning(f"[企业微信] 桥接器启动失败（不影响框架运行）: {e}")
        framework.wecom_bridge = None

    # ★v23.0新增：自我验证
    from nucleus.reasoning.SelfVerifier import SelfVerifier
    _verifier = SelfVerifier(os.path.dirname(os.path.abspath(__file__)))

    if _verifier.has_pending():
        _logger.info("[自验证] 检测到待验证补丁，执行自我验证...")
        _passed = _verifier.run_verification(framework)

        if _passed:
            _logger.info("[自验证] ✅ 验证通过，清除待验证标记")
            _verifier.clear_pending()
        else:
            # ★进化闭环升级(阶段C): 失败后自我反思——先尝试 LLM 反思改进，
            #   改进版补丁验证通过则应用（迭代式进化），反思无效才回退。
            _verification_detail = _verifier.run_verification_detailed(framework)
            _logger.info("[自验证] ❌ 验证失败，尝试自我反思改进...")
            _verifier.increment_attempt()

            _reflection_applied = False
            try:
                from nucleus.evolution.SelfReflectionEngine import SelfReflectionEngine
                from nucleus.reasoning.PatchManager import PatchManager as _PM
                _reflect_engine = SelfReflectionEngine(os.path.dirname(os.path.abspath(__file__)))
                _patch_mgr_ref = _PM(os.path.dirname(os.path.abspath(__file__)))
                # 读取最近失败补丁（从历史中取最后一条 applied 的补丁）
                _last_failed = _patch_mgr_ref._load_json(
                    _patch_mgr_ref._history_file, [])
                _last_applied = None
                for _h in reversed(_last_failed):
                    if _h.get("applied"):
                        _last_applied = _h
                        break
                if _last_applied:
                    _improved = _reflect_engine.reflect_and_improve(
                        _last_applied, _verification_detail)
                    if _improved:
                        _verify = _patch_mgr_ref.verify_in_copy(_improved)
                        if _verify.get("passed"):
                            # ★主线第80批 T7 (P0-3)：反思改进版也须经免签改写闸门，
                            #   核心文件或总开关关闭 → 置 verified 待人工，禁止自动 approved。
                            if _PM._m80_is_core_file(_improved.get("file", "")) or \
                                    not _PM._m80_auto_apply_enabled():
                                _improved["status"] = "verified"
                                _logger.info(
                                    f"[自验证][T7] 反思改进版为核心文件或总开关关闭，置verified待人工: "
                                    f"{_improved.get('file','')}:{_improved.get('method','')}")
                            else:
                                # ★493.389 刀1(A116)：scope 判定+审批留痕（不通过保持 verified）
                                _m389_ok = _m389_reflection_scope_approve(
                                    _improved, root=os.path.dirname(os.path.abspath(__file__)))
                                if not _m389_ok:
                                    _logger.warning(
                                        "[493.389][A116] 反思改进版被 scope 安全边界拒绝，保持 verified: %s:%s reason=%s",
                                        _improved.get("file", ""), _improved.get("method", ""),
                                        _improved.get("scope_blocked_reason", ""))
                            _improved["reflection_of"] = _last_applied.get("id", "")
                            # ★493.150 刀1：save 失败不得打「将在下次应用时自动落地」
                            if _patch_mgr_ref.save_pending_patch(_improved):
                                _logger.info("[自验证] 💡 反思改进版补丁已生成并通过验证，将在下次应用时自动落地")
                                _reflection_applied = True
                            else:
                                _logger.warning(
                                    "[493.150] 反思改进版补丁 save 失败，未入队: %s:%s",
                                    _improved.get("file", ""), _improved.get("method", ""))
                                _reflection_applied = False
                        else:
                            _logger.info("[自验证] 反思改进版补丁验证失败，回退到自动回退流程")
            except Exception as _reflect_e:
                _logger.info(f"[自验证] 反思改进异常(忽略，走回退): {_reflect_e}")

            if _reflection_applied:
                # 反思改进成功，不立即回退，等改进版补丁应用后再次验证
                _verifier.clear_pending()
                _logger.info("[自验证] 反思改进已提交，清除本次待验证标记，等待改进版补丁应用")
            elif _verifier.has_rolled_back():
                _logger.info("[自验证] ⚠️ 本轮已自动回退过一次，验证仍失败。停止再次回退，请人工排查。")
                if hasattr(framework, 'wecom_bridge') and framework.wecom_bridge:
                    framework.wecom_bridge.send_notification(
                        "自验证告警",
                        "补丁回退后验证仍失败\n"
                        "已停止自动回退以保护历史正常补丁\n"
                        "请人工检查框架状态"
                    )
                _verifier.clear_pending()  # 清除标记，避免每次启动都触发告警循环
            else:
                from nucleus.reasoning.PatchManager import PatchManager
                _patch_mgr = PatchManager(os.path.dirname(os.path.abspath(__file__)))
                _rollback_ok = _patch_mgr.rollback_last()
                if _rollback_ok:
                    _verifier.mark_rolled_back()
                    _logger.info("[自验证] 已回退最近补丁，3秒后重启...")
                    # ★v24.0修复：回退重启前先停止框架保存快照
                    if framework is not None:
                        try:
                            framework.stop()
                        except Exception as _se:
                            silent_exc(_se, "main.py:3490", level="debug")
                    # ★v23.0新增：发送回退通知（复用桥接器连接）
                    if hasattr(framework, 'wecom_bridge') and framework.wecom_bridge:
                        framework.wecom_bridge.send_notification(
                            "自动回退",
                            "检测到补丁验证失败\n"
                            "已自动回退到修改前版本\n"
                            "即将重启恢复"
                        )
                    import sys as _sys
                    time.sleep(3)
                    # ★P0-3: 统一自重启入口（独立会话 + PID 登记）
                    _spawn_self_restart()
                    _sys.exit(0)
                else:
                    # ★第159批 D-3（T-回滚额度-1）：回滚失败不得置位 rolled_back，
                    #   否则「每次待验证只自动回退一次」额度被凭空烧掉。
                    #   记录失败原因备查，停止自动重启，转人工。
                    _verifier.mark_rollback_failed(
                        "rollback_last() 返回 False（无可用备份/路径越界/历史无已应用补丁）")
                    _logger.info("[自验证] 回退失败，停止自动重启，请人工介入检查日志")


    # 启动人体UI监控面板（独立Web服务）
    health_ui = None
    try:
        from functions.health_ui import HealthUIServer
        health_ui = HealthUIServer(port=5051)
        health_ui.set_node_pool(framework.node_pool)
        health_ui.start()
    except Exception as e:
        logging.getLogger("pulse").warning(f"[框架] 人体UI启动失败 (端口5051): {e}")

    # 启动Web对话窗口（独立Web服务）
    web_chat = None
    try:
        from functions.web_chat import WebChatServer
        web_chat = WebChatServer(port=5052)
        web_chat.start(info_field=framework.info_field, pulse_core=framework.pulse_core)
    except Exception as e:
        logging.getLogger("pulse").warning(f"[框架] Web对话窗口启动失败 (端口5052): {e}")

    # P1-5: 启动配置热重载监听
    # ★373刀2（卡点二 P1）：调用点由 load_all() **之后前移到之前**。
    #   依据（T0 复核，三条依赖面均无器官实例依赖）：
    #     __load_user_config() 只读 data/config_override.json；
    #     _apply_env_overrides() 只读环境变量；
    #     _notify_hot_reload_callbacks() 只遍历回调表，load_all 前为空表 ⇒ 空转。
    #   为什么：卡点二现场是主线程推进到 Thread.start() 的 _started.wait() 死等；
    #   前移使该点发生在进程内线程基数最小处，且器官创建时用的已是重载后配置。
    config.start_config_watcher()

    # 启动功能模块加载器
    framework.function_loader = FunctionLoader(framework)
    framework.function_loader.load_all()
    # ★493.340 刀5：load_all 之后发 SWITCHED，此时 chat_service 监听器已注册
    try:
        framework._inject_default_user()
    except Exception as _e340u:
        silent_exc(_e340u, "main[340 inject after load_all]", level="warning")

    # ★P1: 注册各器官的热重载回调（配置变更后自动刷新参数）
    try:
        _hot_reload_organs = []
        for _attr_name in ['lung', 'cortex', 'stomach', 'controller', 'subconscious',
                           'inner_world', 'interest_model', 'risk_perception',
                           'reflection', 'code_learner', 'liver', 'kidney', 'visual_cortex',
                           'node_pool', 'heart', 'eyes', 'blood_vessel', 'initiative',
                           'semantic_comprehension', 'code_sandbox', 'legs', 'mouth',
                           'ears', 'touch', 'spiritual_core', 'file_digester',
                           'cognitive_reflector', 'expression', 'knowledge_retriever',
                           'multi_step_reasoner', 'reasoning_formatter', 'hands',
                           'bonding', 'consent', 'dna_repair', 'evolution',
                           'nurture', 'reproduction_ethics']:
            _organ = getattr(framework, _attr_name, None)
            if _organ and hasattr(_organ, 'refresh_runtime_params'):
                _hot_reload_organs.append(_attr_name)
                config.register_hot_reload_callback(_organ.refresh_runtime_params)
        if _hot_reload_organs:
            _m49366_safe_print(
                f"[Config] 热重载回调已注册（{len(_hot_reload_organs)}个器官: "
                f"{', '.join(_hot_reload_organs)}）")
    except Exception as _hre:
        logging.getLogger("pulse").warning(f"[Config] 热重载回调注册失败: {_hre}")

    # ========== 假死探测器（P1） ==========
    # 框架启动后若长时间无任何脉冲被实际处理（疑似卡死/死锁），自动 dump 所有线程
    # 堆栈到 logs/pulse_crash.log，便于定位冻结点（普通异常由 excepthook 捕获，此处针对“静默假死”）。
    try:
        import faulthandler as _fh
        try:
            from nucleus.crash_log import open_for_faulthandler as _crash_fh_open356
            _crash_fh = _crash_fh_open356()  # noqa: SIM115 - 有意持有句柄供 faulthandler 常驻
        except Exception as e:
            _crash_fh = None
            logging.getLogger("pulse").warning(f"崩溃日志句柄初始化失败(留空): {type(e).__name__}: {e}")
        # 关键：把原生崩溃（如 PortAudio 的 access violation）堆栈也重定向到日志文件。
        # 否则 faulthandler 只打印到控制台，不会写入 pulse_crash.log（这正是上次日志为空的原因）。
        try:
            if _crash_fh is not None:
                _fh.enable(file=_crash_fh)
            else:
                _fh.enable()
        except Exception:
            try:
                _fh.enable()
            except Exception as _se:
                silent_exc(_se, "main.py:5706", level="debug")
    except Exception as e:
        _fh = None
        _crash_fh = None
        logging.getLogger("pulse").warning(f"日志句柄初始化失败(禁用落盘): {type(e).__name__}: {e}")

    _lv_fw = framework  # 捕获闭包引用

    # ★432刀1：判据分层（原单一 `_stall >= 3` 在低活跃期**必然**误报）。
    #   现场实测（logs/pulse_crash.log 的 WATCHDOG_DUMP 行）：低活跃期
    #   `get_total_handled()` 每 60s 才 +1（175788→175789→175790→175791→175792，
    #   间隔严格 60s），而原阈值只有 3 × 10s = 30s ⇒ 每两个窗口就有一个撞在
    #   "这 30s 内没涨"上 ⇒ 每分钟刷一条 WARNING + 一次全线程 dump。
    #   当日分布：06 点 14 次 / 07 点 60 次 / 08 点 35 次，累计 145 次 / 6.1MB。
    #   分层后：220s 是实测最长空闲(60s)的 3.7 倍；真冻结仍能在 4 分钟内被发现。
    _STALL_NOTE = 9     # 9 × 10s ≈ 90s：只记账，不告警不 dump
    _STALL_WARN = 22    # 22 × 10s ≈ 220s：才 WARNING + dump

    def _liveness_watchdog():
        nonlocal _crash_fh, exit_requested, user_quit_requested
        _last = 0
        _stall = 0
        _grace = time.time() + 25  # 启动宽限 25s
        _m111_rss_ts = 0.0         # ★493.111 刀3b：上次 RSS 告警时间（同档 300s 节流）
        global _M357_CLOSE_MAIN_ACTIVE
        _M357_CLOSE_MAIN_ACTIVE = True
        while not exit_requested:
            _ctrl = getattr(_lv_fw, "controller", None)
            # ★493.360 A48：关窗标志可打断 10s 等待，尽快走 finally 优雅退出
            for _w360 in range(10):
                if _M357_CLOSE_EXIT_FLAG.is_set():
                    break
                if _ctrl is not None and hasattr(_ctrl, "wait_heartbeat_pulse"):
                    _ctrl.wait_heartbeat_pulse(1)
                else:
                    time.sleep(1)
            if _M357_CLOSE_EXIT_FLAG.is_set():
                exit_requested = True
                user_quit_requested = False
                logging.getLogger("pulse").info(
                    "[493.360][A48] 关窗事件触发优雅退出，进入 finally 取证")
                break
            if time.time() < _grace:
                continue
            # ★493.111 刀3b：RSS 两级水位（7000 警戒 / 7500 高水位，同档 300s 节流）。
            #   **绝不 kill / restart / gc.collect()**，只 WARNING；失败不阻断循环。
            #   挂在既有 10s 循环里，不新起线程。
            try:
                from nucleus.observability import crash_forensics as _cf111b
                import psutil as _ps111b
                _rss111b = _ps111b.Process().memory_info().rss / (1024.0 * 1024.0)
                _wm111b = _cf111b.rss_watermark(_rss111b, _m111_rss_ts)
                if _wm111b["emit"]:
                    _tail111b = ""
                    try:
                        _top111b = _cf111b.top_memory_organs(20)
                        _rows111b = _top111b.get("rows") or []
                        if _rows111b:
                            _tail111b = " | top:" + ",".join(
                                "%s=%.0fMB" % (_r["organ"], _r["mb"])
                                for _r in _rows111b)
                            _tail111b += ("（memory_by_organ 覆盖率低，"
                                          "不能当归因）")
                    except Exception as _e111b_top:  # noqa: BLE001
                        silent_exc(_e111b_top, "main.py:493111 刀3b top_memory",
                                   level="debug")
                    logging.getLogger("pulse").warning(_wm111b["text"] + _tail111b)
                    _m111_rss_ts = time.time()
            except Exception as _e111b:  # noqa: BLE001
                silent_exc(_e111b, "main.py:493111 刀3b RSS水位", level="debug")
            try:
                _inf = getattr(_lv_fw, "info_field", None)
                _getter = getattr(_inf, "get_total_handled", None)
                _handled = _getter() if _getter else None
            except Exception as e:
                if should_warn("main:false_death_probe", 300):
                    silent_exc(e, "main.py:3700 假死探测取handled", level="warning")
                continue
            if _handled is None:
                continue
            if _handled == _last:
                _stall += 1
                if _stall == _STALL_NOTE:
                    # ★432刀1：90s 未处理属低活跃期常态（实测空闲 60s 才 +1）。
                    #   只记 DEBUG 台账，不 WARNING 不 dump —— 这条只可能命中一次。
                    logging.getLogger("pulse").debug(
                        "[假死探测器] 已连续约%d秒无脉冲被处理（低活跃期常见，暂不告警）",
                        _stall * 10)
                if _stall >= _STALL_WARN:
                    # ★432刀1：**单行**消息。原实现以换行符开头 ⇒ logging 的首行是空串，
                    #   后面两行只是续行（不带 "WARNING:" 前缀）⇒ 按 WARNING 检索
                    #   只看到空内容，才被误当成「消息为空」。内容一直都在。
                    _msg = (f"[假死探测器] 框架疑似冻结：连续约{_stall * 10}秒无任何脉冲被处理。"
                            "[假死探测器] 正在 dump 所有线程堆栈到 logs/pulse_crash.log ...")
                    # E 可观测化：触发进日志文件（原 print 不落盘，无法自证）
                    logging.getLogger("pulse").warning(_msg)
                    if _fh is not None:
                        try:
                            # 崩溃日志体积上限轮转（faulthandler 常驻句柄，需重新 enable）
                            _cp = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                               "logs", "pulse_crash.log")
                            if os.path.exists(_cp) and os.path.getsize(_cp) > 20 * 1024 * 1024:
                                try:
                                    _fh.disable()
                                except Exception as e:
                                    silent_exc(e, "main.py:3719 崩溃日志轮转disable", level="warning")
                                try:
                                    if os.path.exists(_cp + ".1"):
                                        os.remove(_cp + ".1")
                                    os.rename(_cp, _cp + ".1")
                                except Exception as e:
                                    silent_exc(e, "main.py:3725 崩溃日志轮转rename", level="warning")
                                try:
                                    # SIM115 豁免（理由）：句柄交给 _fh.enable 长期持有，
                                    #   本处用 with 会立刻关闭、后续 write 全丢
                                    _crash_fh = open(_cp, "a", encoding="utf-8",  # noqa: SIM115
                                                     errors="replace")
                                    _fh.enable(file=_crash_fh)
                                except Exception as _re:
                                    logging.getLogger("pulse").warning(f"[假死探测器] 轮转后重开崩溃日志失败: {_re}")
                            if _crash_fh is not None:
                                _crash_fh.write(
                                    f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] WATCHDOG_DUMP "
                                    f"stall={_stall}(~{_stall * 10}s) handled={_handled}\n"
                                )
                                _crash_fh.flush()
                            from nucleus.faulthandler_watch import dump_all_thread_stacks as _m377_dump
                            _m377_dump(_crash_fh or sys.stderr)
                        except Exception as _se:
                            logging.getLogger("pulse").warning(f"[假死探测器] dump_traceback 失败: {type(_se).__name__}: {_se}")
                    _stall = 0  # 避免刷屏，下次再报需再静默约220秒
            else:
                _last = _handled
                _stall = 0

    _lv_thread = threading.Thread(target=_liveness_watchdog, name="LivenessWatchdog", daemon=True)
    _lv_thread.start()

    # ★374刀9：线程引导滞留看门狗——**启动期预建**（不是要用时才懒起），
    #   与 nucleus/thread_guard.py::safe_start 配对：后者登记，前者按 ident 判滞留。
    try:
        from nucleus.thread_guard import ensure_watchdog as _tg_ensure
        if not _tg_ensure():
            logging.getLogger("pulse").warning(
                "[374刀9] 线程引导看门狗未能启动（thread_guard 已留痕，观测面不可用）")
    except Exception as _tg_e:
        silent_exc(_tg_e, "main.py[374刀9-线程引导看门狗]", level="debug")

    # ★第162批刀7：启动清场——移除上一轮遗留的 shutdown_request.json，防粘滞触发
    try:
        from nucleus.evolution import night_orchestration as _night_orch_mod
        _night_orch_mod.NightShutdownChannel(
            os.path.dirname(os.path.abspath(__file__))).clear_stale_request()
    except Exception as _sd_clear_e:
        silent_exc(_sd_clear_e, "main.py:startup[刀7-clear]", level="debug")

    # 主循环：等待退出信号 + 周期检测「立即应用补丁」请求 + 第162批刀7 shutdown_request 退出通道
    try:
        _apply_check_counter = 0
        # ★333批刀2：夜间编排 digest 定时点的节流（★348刀7 改**墙钟 60s**）
        #   原来是「每 60 拍」，节拍长度取决于主循环迭代率（心跳驱动下可能 != 1s）
        #   ⇒ 实际检查间隔不可控；与 04:00±600s 的窗宽同量级时会**整窗跳过**。
        #   墙钟节流与迭代率解耦：无论循环多慢，最多 60s 查一次。
        _nd_last_ts = 0.0  # _m348_d7_wallclock
        # ★346批刀 1：问题池消费口的节拍计数（每 300 拍一次，约 5 分钟）
        _pool_consume_counter = 0
        # ★351刀5：节拍**可配置**（默认 300 拍不变）。放在循环外算一次：
        #   节拍参数不需要热更新，每 tick 重读是白付开销；
        #   环境变量优先（运维临时加密），其次 config 常量。
        # ★367刀1①：节拍与消费开关的**值+来源**由纯函数解析（三路径可单测）
        (_pool_consume_every, _pc_src,
         _pc_consume_on, _pc_sw_src) = _m367_pool_consume_sources()
        # ★367刀1①：节拍与消费开关**来源**留痕（循环外**一行**）。
        #   为什么必须留：改前只把三来源合并成一个数，活体看到 every=300 时
        #   分不清"env 写了 300" "config 是 300" "两者都没有、走了默认"，
        #   而这三者的运维含义完全不同（前者是人为指定，后者是兜底）。
        #: 最近一次唤醒方式（②在循环内更新，供计数器留痕引用）
        _pc_wake_last = "unset"
        logging.getLogger("pulse").info(
            "[351节拍] every=%d source=%s consume_on=%s consume_source=%s",
            _pool_consume_every, _pc_src, _pc_consume_on, _pc_sw_src)
        # ★493.245：内存归因文件触发面（只 stat data/mem_probe_request.json；异常在模块内吞）
        from nucleus.observability import mem_probe_request as _m245_mpr
        _m245_mpr.poll_once()
        _shutdown_chan = None
        # ★422刀4：叙事启动补跑 —— 按**摘要日**判「该落的那天有没有行」，
        #   没有且当前 <12:00 就补一次。
        #   为什么放循环外：这是**一次性启动动作**，放循环内要靠标记位防重，
        #   而标记位本身就是状态（多一个可能错的东西）。
        #   为什么需要它：`DIGEST_SETTLE_HOUR=6` 让 04:00 那拍落的是**前一天**，
        #   ⇒ 白天的 `narrative_YYYYMMDD.jsonl` 天然不存在（422 T0 实测），
        #   而夜间编排的 `last_run_ymd` 用的是日历日 ⇒ 记「跑过了」但没今天的文件。
        try:
            from nucleus.observability import narrative_flush as _m422_nf
            _m422_cu = _m422_nf.maybe_catchup_on_boot(
                root=os.path.dirname(os.path.abspath(__file__)))
            logging.getLogger("pulse").info(
                "[422刀4] 叙事启动补跑 status=%s 摘要日=%s landed=%s reason=%s",
                _m422_cu.get("status"), _m422_cu.get("digest_day"),
                _m422_cu.get("landed"), _m422_cu.get("reason") or "ok")
        except Exception as _m422_cu_e:
            silent_exc(_m422_cu_e, "main.py[422刀4-叙事启动补跑]", level="debug")
        # ★423刀3：归档回收 —— 把 archive 里「运行时验过但没应用」的件重新入池。
        #   为什么放启动时一次性做：归档目前是"只写不读"的黑洞，
        #   回收只在对列被重建时才有意义；放循环内要靠标记位防重，多一个会错的状态。
        #   ★判据两种口径都认（status=="runtime_verified" 或 runtime_verified is True）：
        #     生产 archive 里那 8 条裸 patch 只有 status，字段是 None（423 T0 实测）。
        #   ★回收后不会立刻 apply：status 恢复成归档前状态，而周期 apply 只认 approved
        #     （`_m422_count_approved_pending`）⇒ 回收件最多重新排队等审批。
        try:
            from nucleus.evolution import archive_recovery as _m423_ar
            _m423_rec = _m423_ar.recover(os.path.dirname(os.path.abspath(__file__)))
            logging.getLogger("pulse").info(
                "[423刀3] 归档回收 status=%s shape=%s archive=%s 回收=%s pending=%s->%s ids=%s",
                _m423_rec.get("status"), _m423_rec.get("shape"),
                _m423_rec.get("archive_rows"), _m423_rec.get("recovered"),
                _m423_rec.get("pending_before"), _m423_rec.get("pending_after"),
                ",".join(_m423_rec.get("recovered_ids") or [])[:200])
        except Exception as _m423_ar_e:
            silent_exc(_m423_ar_e, "main.py[423刀3-归档回收]", level="debug")
        # ★438刀1：队列清堵 —— 启动时先把「按龄过期 / 内容 obsolete」的件归档出 pending。
        #   为什么必须紧跟回收之后：11-03 16:05 回收器用 30 天阈值捞回 8 条（年龄 10.1~10.2 天），
        #   而 `PatchAutoApprover.classify()` 用 7 天阈值判它们 **reject_stale**。
        #   判定一直在跑，**执行从来没人调**（`prune_pending()` 全仓无调用方）⇒ 队列只进不出。
        #   ★归档目标沿用 `prune_pending` 内既有实现（`pending_patches_resolved.json`），
        #     不另造 `pending_archived.json` —— 两个归档文件会各说各话。
        try:
            from nucleus.evolution.PatchAutoApprover import (
                PatchAutoApprover as _m438_paa,
            )
            _m438_pr = _m438_paa().prune_pending()
            logging.getLogger("pulse").info(
                "[438刀1] 队列清理 pruned=%s remaining=%s skipped=%s err=%s",
                _m438_pr.get("pruned"), _m438_pr.get("remaining"),
                _m438_pr.get("skipped_by_flag"), _m438_pr.get("error") or "-")
        except Exception as _m438_pr_e:
            silent_exc(_m438_pr_e, "main.py[438刀1-队列清理]", level="warning")
        # ★422刀4：周期 flush 的墙钟节流（与夜间编排同款 60s，避免每拍 stat 状态文件）
        _m422_fl_last_ts = 0.0
        while not exit_requested:
            # ★163批 刀8（P0★）：主循环改由心跳脉冲网关驱动
            #   （灰度 OFF 默认退化为 time.sleep(1)，零行为变化）
            if getattr(config, "MAIN_LOOP_PULSE_ENABLED", False):
                _ctrl = framework.controller if framework is not None else None
                if _ctrl is not None and hasattr(_ctrl, "wait_heartbeat_pulse"):
                    # ★367刀1②：接住返回值**只用于留痕**（True=心跳唤醒／False=超时退化），
                    #   等待语义不变（仍是"最多等 1s"，超时照常继续）。
                    _pc_wake_last = ("heartbeat"
                                     if _ctrl.wait_heartbeat_pulse(1) else "timeout")
                else:
                    time.sleep(1)
                    _pc_wake_last = "sleep_no_ctrl"
            else:
                time.sleep(1)
                _pc_wake_last = "sleep_pulse_disabled"
            # ★493.370 刀1(A141)：主循环每拍无条件 touch，空置不再假报心跳停搏
            _fh350_touch()
            # ★第162批刀7：shutdown_request.json 优雅退出通道
            #   Windows 无可靠外部 SIGTERM，改用数据文件指令；每拍检测，存在即进入优雅退出。
            try:
                if _shutdown_chan is None:
                    from nucleus.evolution import night_orchestration as _night_orch
                    if getattr(config, "NIGHT_ORCH_ENABLED", True):
                        _shutdown_chan = _night_orch.NightShutdownChannel(
                            os.path.dirname(os.path.abspath(__file__)))
                if _shutdown_chan is not None and _shutdown_chan.has_shutdown_request():
                    _req = _shutdown_chan.consume_shutdown_request() or {}
                    # ★493.357 刀1(A128)：消费成功写确认文件（bat 判活用）
                    try:
                        import time as _t357
                        _ackp = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                             "data", "shutdown_ack.json")
                        os.makedirs(os.path.dirname(_ackp), exist_ok=True)
                        with open(_ackp, "w", encoding="utf-8") as _af:
                            json.dump({"ack_at": _t357.time(), "pid": os.getpid(),
                                       "reason": _req.get("reason", ""),
                                       "gen": f"pid{os.getpid()}"}, _af, ensure_ascii=False)
                    except Exception as _e357a:
                        silent_exc(_e357a, "main.py:357 shutdown_ack", level="warning")
                        try:
                            logging.getLogger("pulse").warning(
                                "[493.357][A128] shutdown_ack 写失败: %s", type(_e357a).__name__)
                        except Exception as _e357aw:
                            silent_exc(_e357aw, "main.py:357 shutdown_ack warn", level="debug")
                    # ★第162批刀8：编排退出前置补丁闸门
                    #   防 approved 补丁在退出路径被自重启劫持（PULSE_QUIT_CONFIRM=0/非TTY 会应用并重启）。
                    #   存在 approved 补丁 → 跳过退出、留痕 EXIT_BLOCKED_BY_PATCH，本轮保持运行（请求已消费，不反复触发）。
                    if getattr(config, "NIGHT_ORCH_PATCH_GATE_ENABLED", True):
                        try:
                            from nucleus.evolution import night_orchestration as _no_mod
                            _no_root = os.path.dirname(os.path.abspath(__file__))
                            if _no_mod.orchestration_exit_blocked_by_patches(_no_root, True):
                                _approved_n = _no_mod.count_approved_patches(_no_root)
                                _m49366_safe_print(f"[夜间编排] 退出被 {_approved_n} 条 approved 补丁拦截，"
                                      f"留痕 EXIT_BLOCKED_BY_PATCH，本轮不退出")
                                _no_mod.write_exit_blocked_report(_approved_n, _no_root)
                                # ★367刀1③：`continue` 跳过本拍后续段（含 night digest
                                #   与消费口）**必须可辨** —— 否则"消费口没动静"分不清
                                #   「节拍没到」与「被补丁闸拦了」。计数器在被跳过拍不累加
                                #   是现状，留痕注明 counter_frozen_by_skip 以标明口径。
                                _logger.info(
                                    "[351节拍] skip=patch_gate_blocked "
                                    "approved_n=%s counter_frozen_by_skip=%d",
                                    _approved_n, _pool_consume_counter)
                                continue
                        except Exception as _pg_e:
                            silent_exc(_pg_e, "main.py:3965[刀8-patch-gate]", level="debug")
                    _m49366_safe_print(f"[夜间编排] 检测到 shutdown_request.json（reason={_req.get('reason')}），进入优雅退出流程...")
                    exit_requested = True
                    break
            except Exception as _sd_e:
                silent_exc(_sd_e, "main.py:3965[刀7-shutdown]", level="debug")
                # ★367刀1③：异常分支分类标签（不新增行为、异常仍吞）
                _logger.debug("[351节拍] branch=shutdown_exc err=%s",
                              type(_sd_e).__name__)
            # ★333批刀2：夜间编制定时点（04:00±容差）——`generate_night_digest` 的
            #   **真实调度入口**。331 运行验证坐实：该函数全库无调用方，
            #   "由 04:00 夜间编排复用调用"的注释从未兑现 ⇒ ledger 活体自转机制缺失。
            #   幂等（当日只跑一次）/ 留痕（成功与失败都打）/ 隔离路径注入都在
            #   `maybe_run_night_digest` 内部，这里只负责节流调用。
            try:
                _nd_now = time.monotonic()
                if _nd_now - _nd_last_ts >= 60.0:
                    _nd_last_ts = _nd_now
                    from nucleus.evolution import night_orchestration as _nd_orch
                    _nd_orch.maybe_run_night_digest(
                        os.path.dirname(os.path.abspath(__file__)))
            except Exception as _nd_e:
                silent_exc(_nd_e, "main.py[333批刀2-night-digest]", level="debug")
                # ★367刀1③：同一分类标签口径
                _logger.debug("[351节拍] branch=night_digest_exc err=%s",
                              type(_nd_e).__name__)
            # ★422刀4：叙事周期 flush（10:00 / 16:00 / 22:00 三槽；04:00 归夜间编排）。
            #   为什么挂在夜间编排旁边：同一类「叙事/摘要落地」关注点，
            #   一起读日志就够；不新建调度器。
            #   节流：槽位判定在 `flush_tick` 内部；这里只担 60s 墙钟门，
            #   否则每秒一次 `load_state` 就是白读磁盘。
            try:
                _m422_fl_now = time.monotonic()
                if _m422_fl_now - _m422_fl_last_ts >= 60.0:
                    _m422_fl_last_ts = _m422_fl_now
                    from nucleus.observability import narrative_flush as _m422_nf2
                    _m422_fr = _m422_nf2.flush_tick(
                        root=os.path.dirname(os.path.abspath(__file__)))
                    if _m422_fr.get("status") in ("flushed", "flush_failed", "give_up"):
                        _logger.info(
                            "[422刀4] 叙事周期 flush status=%s slot=%s 摘要日=%s reason=%s",
                            _m422_fr.get("status"), _m422_fr.get("slot"),
                            _m422_fr.get("digest_day"), _m422_fr.get("reason") or "ok")
            except Exception as _m422_fr_e:
                silent_exc(_m422_fr_e, "main.py[422刀4-叙事周期flush]", level="debug")
            # ★374刀4（T-存量重算机制-1）：存量 `verifiable_rate` 重算。
            #   存量历史补丁的派生字段只在「补丁应用时」与「人工跑回填工具」两个
            #   时刻写过，之后哪怕探针/基线给出了新证据也没人回去重算 ⇒ 比率冻结。
            #   这里补上**定时触发**（6h 节流在 `maybe_recompute` 内部，无变化不写盘）。
            try:
                from nucleus.evolution import verifiable_recompute as _vr
                _vr.maybe_recompute(os.path.dirname(os.path.abspath(__file__)))
            except Exception as _vr_e:
                silent_exc(_vr_e, "main.py[374刀4-存量重算]", level="debug")
            # ★346批刀 1（P0）：问题池消费口——「发现→行动」的那一段。
            #   与审查主链**解耦**：审查照原节拍跑，消费在这里按自己的节拍认领。
            #   池空 / 未开启都在 consume_pool 里如实返回，这里只负责节流与兜底。
            try:
                _pool_consume_counter += 1
                # ★367刀1②：每 max(10, N//10) 拍留一行，让"计数在推进"可见
                #   （改前计数器完全不可见：首拍 0 条无法区分"节拍没到"与"没在跑"）。
                _pc_log_gap = max(10, int(_pool_consume_every) // 10)
                if (_pool_consume_counter % _pc_log_gap) == 0:
                    _logger.info("[351节拍] counter=%d/every=%d wake=%s",
                                 _pool_consume_counter, _pool_consume_every,
                                 _pc_wake_last)
                if _pool_consume_counter >= _pool_consume_every:
                    _pool_consume_counter = 0
                    from nucleus.audit_problem_pool_consumer import consume_heartbeat
                    # ★363刀A3：原实现**丢弃返回值** ⇒ 消费口在日志里完全不可见，
                    #   首拍「[356免费链] 0 条」无法区分「节拍未到」与「走到静默分支」。
                    _m363_cv = consume_heartbeat(
                        os.path.dirname(os.path.abspath(__file__)))
                    if isinstance(_m363_cv, dict):
                        _m363_v = _m363_cv.get("m363_consume_view") or {}
                        _logger.info(
                            "[363A3] 消费口 consume_state=%s "
                            "candidate_count=%s dispatch_selected=%s fb=%s",
                            _m363_v.get("consume_state"),
                            _m363_v.get("candidate_count"),
                            _m363_v.get("dispatch_selected"),
                            _m363_v.get("verify_feedback_state"))
                        # ★367刀1④：异常拍单列一行 —— info 行里 `consume_state=exception`
                        #   与「正常但池空」视觉上太像，异常必须连 reason 一起可诊断。
                        if _m363_v.get("consume_state") == "exception":
                            _logger.warning(
                                "[363A3] heartbeat_exception state=exception reason=%s",
                                _m363_cv.get("reason"))
                    else:
                        # ★367刀1⑤：非 dict 分支原来**没有 else** ⇒ 完全静默，
                        #   与"消费口没跑"同形。这里只留型别，不改任何判定。
                        _logger.warning("[363A3] heartbeat_non_dict type=%s",
                                        type(_m363_cv).__name__)
            except Exception as _pc_e:
                silent_exc(_pc_e, "main.py[346刀1-pool-consume]", level="debug")
            # ★进化闭环升级(完美级): 周期检测「验证通过即应用」请求。
            #   审视生成的补丁若已批准，会写入 apply_now.json 标记，
            #   此处检测到后走「应用+重启」流程，不再被动等待框架退出。
            _apply_check_counter += 1
            if _apply_check_counter % 10 == 0:  # 每 10 秒检查一次，避免频繁磁盘 IO
                # ★493.32 刀3：每 N 小时计划内重启（默认 config 里为 0 ⇒ 整段跳过，
                #   零回归）。与下方 12GB RSS 阈值自重启互补、互斥（任一 sys.exit 即止）。
                try:
                    from nucleus.observability.planned_restart import should_planned_restart
                    import psutil as _pr_ps
                    _pr = should_planned_restart(
                        time.time() - _pr_ps.Process().create_time(),
                        getattr(config, "PLANNED_RESTART_INTERVAL_HOURS", 0.0),
                        getattr(framework, "_m49332_planned_restarts", 0),
                        getattr(config, "PLANNED_RESTART_MAX_PER_PROCESS", 1))
                    if _pr["should"]:
                        _logger.warning("[计划内重启] uptime=%.2fh 达到计划间隔 %.2fh，"
                                        "触发一次计划内重启（reason=%s）",
                                        _pr["uptime_hours"], _pr["interval_hours"],
                                        _pr["reason"])
                        framework._m49332_planned_restarts = (
                            getattr(framework, "_m49332_planned_restarts", 0) + 1)
                        _spawn_self_restart()
                        sys.exit(0)
                except Exception as _pr_e:
                    silent_exc(_pr_e, where="main.py[493.32计划内重启]", level="debug")
                # 176批段2 内存自动重启动线（与下方补丁重启互斥：同区顺序执行，仅一者 sys.exit）
                try:
                    _mc = getattr(framework, "metrics_collector", None)
                    if _mc is not None and getattr(_mc, "_last_restart_armed", False):
                        if _maybe_memory_restart(framework):
                            sys.exit(0)
                except Exception as _mr_e:
                    logging.getLogger("pulse").warning(f"[内存重启] 主循环检测异常(忽略): {_mr_e}")
                try:
                    from nucleus.evolution.EvolutionDriver import EvolutionDriver
                    _evo_driver = EvolutionDriver(os.path.dirname(os.path.abspath(__file__)))
                    if _evo_driver.has_apply_request():
                        _evo_driver.consume_apply_request()
                        _m49366_safe_print("[进化] 检测到「立即应用补丁」请求，准备应用并重启验证...")
                        # ★472刀1：与「周期 apply」同一条纪律 —— **先 apply，成功才停机**。
                        #   旧顺序先 stop 再 apply，apply 未落地就把系统留在半死态。
                        if _apply_pending_patches_and_restart(framework, defer_spawn=True):
                            try:
                                if framework and hasattr(framework, 'stop'):
                                    framework.stop()
                            except Exception as _se:
                                silent_exc(_se, "main.py:472刀1 apply请求 stop", level="warning")
                                logging.getLogger("pulse").warning(
                                    "[472刀1][立即请求] 停机异常（补丁已落地，继续拉起接班进程）: %s: %s",
                                    type(_se).__name__, _se)
                            _spawn_self_restart(reason="apply_request")
                            sys.exit(0)
                except Exception as _apply_check_e:
                    logging.getLogger("pulse").warning(f"[进化] 应用请求检测异常(忽略): {_apply_check_e}")
                # ★474批刀3：自主性观测节拍（影子只读；内部按墙钟 300s 自节流）。
                #   不改任何生产对象、不调外部模型；异常一律吞掉，绝不影响主循环。
                try:
                    from nucleus.autonomy.pulse import autonomy_observe_tick
                    autonomy_observe_tick()
                except Exception as _m474_ae:
                    silent_exc(_m474_ae, "main.py:474刀3 autonomy_observe_tick",
                               level="debug")
                # ★422批刀3：周期 apply（内部按墙钟 300s 自节流，本块 ~10s 一拍）
                try:
                    _m422_ar = _m422_periodic_apply_tick(framework)
                    if _m422_ar.get("status") == "applied_restarting":
                        sys.exit(0)
                except Exception as _m422_ae:
                    logging.getLogger("pulse").warning(
                        f"[422刀3][周期apply] 节拍异常(忽略): {_m422_ae}")
    except KeyboardInterrupt as _se:
        silent_exc(_se, "main.py:3646", level="debug")
    except Exception as _main_loop_e:
        # ★P3-4修复：全局异常兜底
        _m49366_safe_print(f"[框架] [CRITICAL] 运行时异常，触发紧急保存: {_main_loop_e}")
        try:
            if framework and hasattr(framework, 'snapshot'):
                framework._log(LogLevel.CRITICAL, f"紧急保存: 运行时异常 {_main_loop_e}")
                _ok = framework.snapshot.save()
                _l1 = framework.snapshot.save_l1()
                # ★493.168 刀2：返回 False 不得静默（外层 except 兜底，不新增异常路径）
                if not (_ok and _l1):
                    framework._log(LogLevel.WARNING,
                                   f"紧急保存返回失败: snapshot={_ok} l1={_l1}")
        except Exception as _se:
            silent_exc(_se, "main.py:3656", level="debug")
    finally:
        # ===== 步骤1: 停止功能模块 =====
        if framework.function_loader:
            try:
                framework.function_loader.stop_all()
            except Exception as _se:
                silent_exc(_se, "main.py:3663", level="debug")

        # ===== 步骤2: 停止HTTP服务 =====
        try:
            health_ui.stop()
        except Exception as _se:
            silent_exc(_se, "main.py:3669", level="debug")
        try:
            web_chat.stop()
        except Exception as _se:
            silent_exc(_se, "main.py:3673", level="debug")

        # 给 HTTP 服务器一点时间释放 socket
        time.sleep(0.3)

        # ★P1-4修复：停止配置热重载监听
        try:
            # ★P1: 停止参数补丁管理器后台线程
            if hasattr(framework, 'param_patch_manager') and framework.param_patch_manager:
                framework.param_patch_manager.stop_auto_apply()
                _m49366_safe_print("[框架] 参数补丁自动应用线程已停止")
            config.stop_config_watcher()
        except Exception as _se:
            silent_exc(_se, "main.py:3686", level="debug")

        # ★PHASE17-1.5：语义内核显式落盘。
        #   ★关键：本框架退出走 os._exit（见下方），会**跳过所有 atexit 钩子**，
        #     VectorStore 注册的 atexit flush 不会被执行 —— 必须在这里显式调用，
        #    否则进程一退出，内存里未落盘的向量就全丢了。
        try:
            from nucleus.semantic.SemanticKernelService import (
                shutdown as _shutdown_semantic_kernel,
            )
            _shutdown_semantic_kernel()
        except Exception as _se:
            silent_exc(_se, "main.py:3698", level="debug")

        # ===== 步骤3: 停止框架 =====
        try:
            framework.stop()
        except Exception as _e357stop:
            silent_exc(_e357stop, "main.py:357 framework.stop", level="warning")
            try:
                logging.getLogger("pulse").warning(
                    "[493.359][A132] framework.stop 异常（不阻断退出取证）: %s: %s",
                    type(_e357stop).__name__, _e357stop)
            except Exception as _e357sl:
                silent_exc(_e357sl, "main.py:357 framework.stop warn", level="debug")

        # ★v16.0新增：自动应用验证通过的代码补丁
        # ★进化闭环升级(完美级): 抽取为复用函数，退出时仍保留此应用入口
        # ★主线第59批 T4：用户主动 quit（SIGINT/SIGTERM）时先弹确认提示（默认 Y）；
        #   异常/强制退出保持原行为（退出即应用），避免干扰故障自愈/回退流程。
        if user_quit_requested:
            if _confirm_apply_pending_on_quit(framework):
                if _apply_pending_patches_and_restart(framework):
                    _finalize_exit("self_restart")
                    sys.exit(0)
        else:
            if _apply_pending_patches_and_restart(framework):
                _finalize_exit("self_restart")
                sys.exit(0)

        # ===== 步骤4: 兜底强制退出 =====
        # 等待最多 2 秒让非守护线程自然结束
        deadline = time.time() + 2.0
        while time.time() < deadline:
            alive = [t for t in threading.enumerate()
                     if t != threading.main_thread() and not t.daemon]
            if not alive:
                break
            time.sleep(0.2)
        else:
            alive = [t for t in threading.enumerate()
                     if t != threading.main_thread() and not t.daemon]
            if alive:
                _m49366_safe_print(f"[框架] [WARNING] 强制退出，残留 {len(alive)} 个非守护线程: "
                      f"{[t.name for t in alive[:5]]}")

        # ★FIX(进程残留): 主动清理残留子进程——sys.exit 不会自动 terminate 子进程
        #   历史上 ProcessPoolExecutor worker / subprocess.Popen 启动的服务进程会残留，
        #   导致用户必须手动 taskkill 才能彻底退出
        # ★A5【P1】核实结论 —— ★已于第十二批 P0-3 修正★
        #   原结论「不存在误杀接班进程的风险」不成立：它只分析了「退出路径」
        #   （_apply_pending_patches_and_restart 在 finally 内被调用，sys.exit 抛于
        #   finally 中不再重入，确实安全），却漏掉了「主循环立即应用路径」——
        #   该路径的 sys.exit(0) 位于 try 块内，SystemExit 会触发本 finally 段，
        #   一路执行到下方 psutil.children(recursive=True).terminate()，
        #   把 _spawn_self_restart() 刚拉起的接班进程杀掉，自重启 100% 失败。
        #   现对策（双保险）：
        #     1) 接班进程 start_new_session=True —— 独立会话/进程组；
        #     2) PID 登记于 _SELF_RESTART_CHILD_PIDS，清理段精确跳过。
        #   本段三层兜底（active_children / ReasoningWorkerPool.shutdown / psutil）
        #   保持不变，仅新增「排除项」，属叠加而非替换。
        try:
            import multiprocessing as _mp
            for _child in _mp.active_children():
                try:
                    if _child.is_alive():
                        _child.terminate()
                        _child.join(timeout=0.5)
                except Exception as _se:
                    silent_exc(_se, "main.py:3754", level="debug")
        except Exception as _se:
            silent_exc(_se, "main.py:3756", level="debug")
        # 关闭 ProcessPoolExecutor（如果 stop 流程未关闭）
        try:
            from nucleus.reasoning.ReasoningWorkerPool import get_reasoning_pool
            _pool = get_reasoning_pool()
            if _pool:
                _pool.shutdown()
        except Exception as _se:
            silent_exc(_se, "main.py:3764", level="debug")
        # 用 psutil 列出所有子进程并 terminate（如果可用）
        try:
            import psutil
            _parent = psutil.Process(os.getpid())
            for _child in _parent.children(recursive=True):
                try:
                    # ★P0-3修复：跳过本次运行登记的「接班进程」——
                    #   它是来接班的，不是残留。误杀会导致自重启 100% 失败。
                    #   （start_new_session=True 已让其脱离进程组，但 psutil.children
                    #    依据的是父子关系而非进程组，故此处仍须显式排除，双保险。）
                    if _is_self_restart_child(_child.pid):
                        _logger.info(f"[自重启] 跳过接班进程(pid={_child.pid})，不参与残留清理")
                        continue
                    _child.terminate()
                except (psutil.NoSuchProcess, psutil.AccessDenied) as _se:
                    silent_exc(_se, "main.py:3780", level="debug")
        except ImportError as _se:
            silent_exc(_se, "main.py:3782", level="debug")
        except Exception as _se:
            silent_exc(_se, "main.py:3784", level="debug")

        # ★FIX(进程残留): 用 os._exit 强制退出，不等待任何非 daemon 线程/子进程
        #   相比 sys.exit，os._exit 立即终止进程，跳过所有 atexit 清理
        #   先 flush 确保日志不丢
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        except Exception as _se:
            silent_exc(_se, "main.py:3793", level="debug")
        # ★434刀2：日志已队列化（QueueListener），os._exit 跳过 atexit ⇒ 必须在此
        #   显式 flush 队列，否则停机前最后一批日志会丢在 queue 里。
        try:
            from nucleus.logger import flush_queue_logs
            flush_queue_logs()
        except Exception as _se:
            silent_exc(_se, "main.py:3795 flush_queue_logs", level="debug")
        _m49366_safe_print("[框架] [INFO] 进程退出")
        # ★493.111 刀3d：正常退出取证（`os._exit` 前最后一行；atexit 不执行，见上）
        _finalize_exit("normal_exit")  # ★493.358 A130：Ctrl+C/exit/bat 统一取证
        os._exit(0)
        sys.exit(0)

if __name__ == "__main__":
    import os as _os
    _os.environ.setdefault("OPENCV_LOG_LEVEL", "0")
    _os.environ.setdefault("OPENCV_FFMPEG_LOGLEVEL", "-8")
    # ★404刀4①：窗口标题带 pid 与启动时刻 —— 自重启后新窗口一眼能和残留旧窗口区分开
    _set_console_title()
    # ★493.111 刀3a：崩溃前日志尾巴 —— **必须在日志系统初始化之前**
    #   （`main()` 里 `PulseFramework()`/`framework.start()` 才打开 `logs/pulse.log`，
    #    晚于此处拿到的是本进程的空文件）。只读源文件，失败不阻断启动。
    try:
        from nucleus.observability import crash_forensics as _cf111a
        _cf111a.preserve_prev_log_tail()
    except Exception as _e111a:  # noqa: BLE001
        silent_exc(_e111a, "main.py:493111 刀3a pulse_prev_tail", level="debug")
    # ★493.357 刀3(A129)：main() 前重绑 stdin（早于 isatty 判定）
    _m473_rebind_restart_stdin()
    main()
# _m49_t1_legs_done
# _m49_t2_wire_done
# _m50_t1_main_done

# _m51_t3_main

# ★493.349B 刀2：文件末尾补 __main__ 块（原顶层结构不动）
if __name__ == "__main__":
    os.environ["PULSE_MAIN_PROCESS"] = "1"
