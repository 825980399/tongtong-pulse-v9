"""chat_service —— 对话交互功能模块（v9.5 异步双向版 · 更像人类）

版本: v10 PulseNet
设计: 路灯、小林、星轨
日期: 2026年9月9日
"""

import re
import sys
import threading
import time
from collections import deque
from typing import Any

from nucleus._silent_except import silent_exc  # 主线第78批 T2：静默异常可见化
from nucleus.truth_foundation import (
    m49482_console_message_user,
    m49482_flag,
    m49482_is_test_identity,
    m49482_presence_guard_skip,
)

# ★第80批 T6：启动早期 stdout 重配置为 utf-8+replace，根治 GBK 重定向下 emoji/中文 print 崩溃
try:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception as _e:
    silent_exc(_e, "chat_service.py:19", level="debug")

from nucleus.const import ChatEvent, LogLevel, MotorEvent, MouthEvent, PersonaEvent, RiskEvent

try:
    from config import ENABLE_FACE_WELCOME_DIRECT, FACE_WELCOME_SHADOW
except Exception:
    ENABLE_FACE_WELCOME_DIRECT = False  # ★第109批 T-109b：config 键缺失时回落默认关
    FACE_WELCOME_SHADOW = False  # ★第115批 T-115e：config 键缺失时回落默认影子关（172刀7 退出影子，与 config 同值）

# 导入Web对话推送（如果模块未加载则降级）
try:
    from functions.web_chat import push_reply as _push_reply
    _web_push_available = True
except ImportError:
    _web_push_available = False
    def _push_reply(content, source=""):
        pass
# 功能模块元数据声明
FUNCTION_META = {
    "name": "对话交互",
    "class_name": "ChatService",
    "always_on": True,
    # ★373刀1（卡点一）：原值 "blocking" 是**名实不符**——阻塞的是 `_chat_loop()` 里的
    #   `input()`，不是装配语义。现在 `start()` 起独立 daemon 线程后立即返回，
    #   与 `health_ui` / `web_chat` 同模式 ⇒ 据实改为 "background"。
    "thread_mode": "background",
}


def _m188_safe_print(msg: str = "", **kwargs) -> None:
    """★493.188T2 / ★493.341 修复：无控制台下绝不抛，并兼容 print 的 end/flush。"""
    _end = kwargs.get("end", "\n")
    _flush = bool(kwargs.get("flush", False))
    try:
        _o = sys.stdout
        if _o is not None:
            _o.write(str(msg) + str(_end))
            if _flush:
                _o.flush()
            return
    except BaseException as _e188a:
        silent_exc(_e188a, where="chat_service._m188_safe_print[stdout]", level="debug")
    try:
        _e = sys.stderr
        if _e is not None:
            _e.write(str(msg) + str(_end))
            if _flush:
                _e.flush()
    except BaseException as _e188b:
        silent_exc(_e188b, where="chat_service._m188_safe_print[stderr]", level="debug")

def _m185_disk_cold_count() -> int:
    """★493.185C-1：读 data/knowledge/cold.index.json 的真实条目数。失败返回 0。"""
    try:
        import json as _json185
        import os as _os185
        _p = _os185.path.join("data", "knowledge", "cold.index.json")
        if not _os185.path.exists(_p):
            return 0
        with open(_p, encoding="utf-8") as _f185:
            _d185 = _json185.load(_f185)
        if isinstance(_d185, dict):
            return len(_d185)
        if isinstance(_d185, list):
            return len(_d185)
    except Exception as _e185:
        silent_exc(_e185, where="chat_service._m185_disk_cold_count", level="debug")
        return 0
    return 0


# ★493.384 刀2：对话循环防刷屏/熔断常量
_M384_ERR_BACKOFF_SEC = 0.5
_M384_MAX_CONSECUTIVE_ERR = 3

# ★493.467 A192-2：企微回复判别（Web 侧按 cid/session_id/来源过滤，防串台）
_M49467_WECOM_ORGANS = ("wecom", "企业微信", "企业微信桥接器", "wecom_chat_bridge")


def _m49467_is_wecom_reply(payload: dict[str, Any]) -> bool:
    if not isinstance(payload, dict):
        return False
    _cid = str(payload.get("correlation_id") or "").strip().lower()
    _sid = str(payload.get("session_id") or "").strip().lower()
    _src = str(payload.get("source") or "").strip().lower()
    _organ = str(payload.get("source_organ") or "").strip().lower()
    return (
        _cid.startswith("wecom:")
        or _sid.startswith("wecom:")
        or _src.startswith("wecom")
        or _organ in _M49467_WECOM_ORGANS
    )


# ★493.471 L19：主动消息原因分类计数（开关默认关；关时零行为变化）
_M49471_PROACTIVE_STATS: dict[str, int] = {
    "total": 0, "sent": 0,
    "expired_user_active": 0, "expired_channel_fault": 0,
    "dropped_no_session": 0, "push_failed": 0, "unknown": 0,
}
_M49471_PROACTIVE_STATS_LOCK = threading.Lock()


def _m49471_state_audit_on() -> bool:
    try:
        import config as _c
        return bool(getattr(_c, "M49471_STATE_AUDIT_FIX", False))
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="chat_service.m49471.state_audit_on", level="debug")
        return False


def _m49471_proactive_stat(key: str, n: int = 1) -> None:
    with _M49471_PROACTIVE_STATS_LOCK:
        _M49471_PROACTIVE_STATS[key] = (
            int(_M49471_PROACTIVE_STATS.get(key, 0)) + int(n))


def m49471_proactive_stats() -> dict:
    with _M49471_PROACTIVE_STATS_LOCK:
        return dict(_M49471_PROACTIVE_STATS)


def reset_m49471_proactive_stats() -> None:
    with _M49471_PROACTIVE_STATS_LOCK:
        for _k in list(_M49471_PROACTIVE_STATS.keys()):
            _M49471_PROACTIVE_STATS[_k] = 0


class ChatService:
    """对话交互功能模块（v9.5 异步双向版）"""

    def __init__(self):
        self.framework = None
        self.info_field = None
        self.pulse_core = None
        self._running = False
        self._logger = None

        # 后台思考任务追踪
        self._thinking_tasks: dict[str, dict[str, Any]] = {}
        self._thinking_lock = threading.Lock()
        # 短期对话记忆 —— 按用户分区存储，不同用户记忆隔离（★FIX: 移除重复初始化死代码）
        self._short_term_memory: dict[str, deque] = {}
        self._max_memory_per_user = 20
        # 169批停窗段：对话入口危机转介计数（可观测）
        self._crisis_referral_count = 0
        # 全局监听器ID
        self._global_listener_id: str | None = None
        self._silence_timer = None
        self._silence_level = 0  # 当前沉默次数（0表示还没触发过主动交互）
        self._silence_intervals = [120, 600, 1800, 3600, 7200]  # 5次递进间隔
        # ★493.458 N6：主动消息与主答队列隔离（有界待发缓冲，默认容量 5）
        self._m49458_proactive_pending = deque(maxlen=5)
        self._m49458_proactive_lock = threading.Lock()
        # 当前活跃用户（视觉皮层检测到人脸时会更新）
        self._current_user_name = "访客"
        # ★373刀1：控制台对话循环的线程句柄（start() 起线程后立即返回，stop() 可观测）
        self._chat_loop_thread: threading.Thread | None = None

    # ========== 框架注入 ==========

    def set_framework(self, framework):
        self.framework = framework
        self._logger = framework.logger

    def set_info_field(self, info_field):
        self.info_field = info_field

    def set_pulse_core(self, pulse_core):
        self.pulse_core = pulse_core

    def _log(self, level: str, msg: str):
        if self._logger:
            log_level = {
                LogLevel.DEBUG: 10,
                LogLevel.INFO: 20,
                LogLevel.WARNING: 30,
                LogLevel.ERROR: 40,
                LogLevel.CRITICAL: 50,
            }.get(level, 20)
            self._logger.log(log_level, f"[对话] {msg}")

    # ========== 启动与停止 ==========

    def start(self):
        """启动对话服务 —— **装配路径不驻留**，起循环线程后立即返回。

        ★373刀1（卡点一 · 342刀5 回归修复 P0）：
          342 刀5 `32e24c1b` 把 `function_loader._run_module` 从「每模块一条线程」改成
          同步直调，前提是「各功能模块的 `start()` 自己再起线程」。该前提对
          `health_ui` / `web_chat` 成立，**对 `ChatService` 不成立** —— 本方法原先
          末尾同步调 `self._chat_loop()`，而 `_chat_loop()` 里的 `input()` 无超时阻塞
          ⇒ 装配线程被 stdin 永久钉死（现场：6h23m，主线程从未进主循环，4366-4368
          循环外首拍 `[351节拍]` 0 命中，shutdown/补丁闸门/消费口全部不工作）。
          ⇒ 现在 `start()` 只做「注册监听器 + 打横幅 + 起循环线程」三件事，随后返回。

        线程模型：`_chat_loop` 跑在独立 daemon 线程（名 `chat-service-loop`），
        主线程不再读 stdin。stdin 在无控制台场景（pythonw / 服务化）下会立即 EOF，
        `_chat_loop` 对此显式留痕后退出循环，**不炸启动**。
        """
        self._running = True
        self._register_global_listener()  # 启动时就注册一个持久的回复监听器
        # ★493.340 刀6：主动取一次默认用户（事件边缘时序的冗余保险）
        try:
            import config as _c340
            self._current_user_name = str(getattr(_c340, "PULSE_DEFAULT_USER", "访客"))
        except Exception as _e340c:
            silent_exc(_e340c, "chat_service[340 default user]", level="debug")
        self._log(LogLevel.INFO, f"[ChatService] 身份切换 访客→{self._current_user_name}")
        self._log(LogLevel.INFO, "对话服务已启动（异步双向模式）")

        _m188_safe_print("\n" + "=" * 50)
        _m188_safe_print("  💫 曈曈已就绪，可以开始对话")
        _m188_safe_print("  输入 'quit' 或 'exit' 退出")
        _m188_safe_print("  输入 'status' 查看系统状态")
        _m188_safe_print("  输入 'help', 查看帮助")
        _m188_safe_print("=" * 50 + "\n")
        self._reset_silence_timer() # 启动初始计时
        # ★373刀1：重复 start() 不叠线程（旧线程可能正卡在 input() 里，
        #   再起一条会出现两条线程抢同一个 stdin，输入被随机吞掉）。
        if self._chat_loop_thread is not None and self._chat_loop_thread.is_alive():
            self._log(LogLevel.WARNING, "对话循环线程已在运行，本次 start() 不重复拉起")
            return
        self._chat_loop_thread = threading.Thread(
            target=self._chat_loop, name="chat-service-loop", daemon=True)
        self._chat_loop_thread.start()
        self._log(LogLevel.INFO,
                  "[373刀1] action=detached thread=chat-service-loop "
                  "daemon=True start_returned_immediately=True")
    def stop(self):
        self._running = False
        # 取消静默计时器，防止退出时还在发射脉冲
        if self._silence_timer:
            self._silence_timer.cancel()
            self._silence_timer = None
        self._unregister_global_listener()
        # ★373刀1：`_chat_loop` 可能正阻塞在 `input()` 上，`_running=False` 只能让它在
        #   **下一次** 拿到输入后退出。此处只做观测留痕（daemon 线程随进程回收），
        #   不引入 join()/关闭 stdin 等新的同步阻塞点。
        if self._chat_loop_thread is not None and self._chat_loop_thread.is_alive():
            self._log(LogLevel.INFO,
                      "[373刀1] 对话循环线程仍在 input() 上等待，随进程退出回收"
                      "（next-input-exit 语义不变）")
        self._log(LogLevel.INFO, "对话服务已停止")

    # ========== 全局回复监听器 (非阻塞的关键) ==========

    def _register_global_listener(self):
        if self.info_field:
            self._global_listener_id = self.info_field.register_condition(
                organ_name="对话模块-全局回复监听",
                # ★FIX: 补上 PersonaEvent.SWITCHED，否则 _on_global_event 里的身份切换分支永远不会触发
                event_types=[MouthEvent.REPLY, ChatEvent.USER_PRESENCE_DETECTED, ChatEvent.USER_LEFT, PersonaEvent.SWITCHED],
                handler=self._on_global_event
            )
    def _unregister_global_listener(self):
        if self.info_field and self._global_listener_id:
            self.info_field.unregister_condition(self._global_listener_id)
            self._global_listener_id = None
    def _m49458_push_reply(self, content: str, source: str = "", *,
                           correlation_id: str | None = None, is_test: bool = False,
                           session_id: str = "", channel: str = "reply") -> bool | None:
        """★493.458 N6：统一推 Web 回复（带 channel；兼容旧 2 参桩）。

        ★493.471 L19：开关开时返回是否成功（bool）；关时保持原行为（返回 None）。
        """
        if _m49471_state_audit_on():
            # ★493.471 补正 P1-6：真实成功判定（空桩 / 会被 web_chat 丢弃的企微来源 / 异常均 False）
            if not _web_push_available:
                return False
            _cid_k = str(correlation_id or "").strip().lower()
            _sid_k = str(session_id or "").strip().lower()
            _src_k = str(source or "").strip().lower()
            if (_cid_k.startswith("wecom:") or _sid_k.startswith("wecom:")
                    or _src_k.startswith("wecom")):
                return False
            try:
                _r = _push_reply(content, source, correlation_id=correlation_id,
                                 is_test=bool(is_test), session_id=str(session_id or ""),
                                 channel=str(channel or "reply"))
                return False if _r is False else True
            except TypeError as _e49471sig:
                silent_exc(_e49471sig, "chat_service.m49458.push_reply.compat",
                           level="debug")
                try:
                    _r2 = _push_reply(content, source)
                    return False if _r2 is False else True
                except Exception as _e49471sig2:
                    silent_exc(_e49471sig2, "chat_service.m49458.push_reply.compat2",
                               level="debug")
                    return False
            except Exception as _e49471push:
                silent_exc(_e49471push, "chat_service.m49471.push_reply.failed",
                           level="debug")
                return False
        try:
            _push_reply(content, source, correlation_id=correlation_id,
                        is_test=bool(is_test), session_id=str(session_id or ""),
                        channel=str(channel or "reply"))
        except TypeError as _e49458sig:
            silent_exc(_e49458sig, "chat_service.m49458.push_reply.compat", level="debug")
            try:
                _push_reply(content, source)
            except Exception as _e49458sig2:
                silent_exc(_e49458sig2, "chat_service.m49458.push_reply.compat2", level="debug")
        return None

    def _m49458_proactive_buf(self):
        _buf = getattr(self, "_m49458_proactive_pending", None)
        if _buf is None:
            _buf = deque(maxlen=5)
            self._m49458_proactive_pending = _buf
        return _buf

    def _m49458_dbg(self, msg: str) -> None:
        _lg = getattr(self, "_log", None)
        if callable(_lg):
            try:
                _lg(LogLevel.DEBUG, msg)
            except Exception as _e49458lg:
                silent_exc(_e49458lg, "chat_service.m49458.dbg", level="debug")

    def _m49458_active_turn_cid(self) -> str:
        """★493.458 N6：当前是否存在活跃待答回合（活跃 cid 或 pending）。"""
        _cortex = None
        try:
            _fw = getattr(self, "framework", None)
            _organs = getattr(_fw, "organs", None) if _fw is not None else None
            if _organs is not None and hasattr(_organs, "get"):
                _cortex = _organs.get("大脑皮层")
        except Exception as _e49458ac:
            silent_exc(_e49458ac, "chat_service.m49458.active_cortex", level="debug")
            _cortex = None
        if _cortex is None:
            return ""
        _active = str(getattr(_cortex, "_active_correlation_id", "") or "").strip()
        if _active:
            return _active
        for _attr in ("_pending_messages", "_pending_inner_world"):
            _pend = getattr(_cortex, _attr, None)
            if isinstance(_pend, dict) and _pend:
                return str(next(iter(_pend.keys()), "") or "")
        return ""

    def _m49458_buffer_proactive(self, content: str, source: str, payload: dict) -> None:
        _buf = self._m49458_proactive_buf()
        _item = {
            "content": content, "source": source, "ts": time.time(),
            "is_test": bool(payload.get("is_test") is True),
            "session_id": str(payload.get("session_id") or "")[:80],
        }
        _lock = getattr(self, "_m49458_proactive_lock", None)
        if _lock is not None:
            try:
                with _lock:
                    _buf.append(_item)
            except Exception as _e49458lk:
                silent_exc(_e49458lk, "chat_service.m49458.buffer_lock", level="debug")
                _buf.append(_item)
        else:
            _buf.append(_item)
        self._m49458_dbg(f"[493.458][N6] 主动消息进入待发缓冲 len={len(_buf)}")

    def _m49458_flush_proactive(self) -> int:
        """★493.458 N6：主答推送完成后按 FIFO 推送缓存的主动消息（过期丢弃）。"""
        if _m49471_state_audit_on():
            return self._m49471_flush_proactive_audited()
        _buf = self._m49458_proactive_buf()
        _now = time.time()
        _sent = 0
        while _buf:
            try:
                _lock = getattr(self, "_m49458_proactive_lock", None)
                if _lock is not None:
                    with _lock:
                        _item = _buf.popleft() if _buf else None
                else:
                    _item = _buf.popleft() if _buf else None
            except Exception as _e49458pop:
                silent_exc(_e49458pop, "chat_service.m49458.flush_pop", level="debug")
                break
            if not isinstance(_item, dict):
                continue
            _age = _now - float(_item.get("ts", 0) or 0)
            if _age > 60.0:
                self._m49458_dbg(f"[493.458][N6] 丢弃过期主动消息 age={_age:.1f}s")
                continue
            self._m49458_push_reply(
                _item.get("content", ""), _item.get("source", ""),
                correlation_id=None,
                is_test=bool(_item.get("is_test")),
                session_id=str(_item.get("session_id") or ""),
                channel="proactive")
            _sent += 1
        return _sent

    def _m49471_expired_reason(self, _item: dict) -> str:
        """★493.471 L19：按现有可用信号区分过期原因；判不了记 unknown，不猜。"""
        try:
            _channel_ok = bool(_web_push_available)
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, "chat_service.m49471.channel_signal", level="debug")
            _channel_ok = False
        if not _channel_ok:
            return "expired_channel_fault"
        try:
            _active = bool(self._m49458_active_turn_cid())
        except Exception as _e2:  # noqa: BLE001
            silent_exc(_e2, "chat_service.m49471.active_signal", level="debug")
            _active = False
        _user = str(getattr(self, "_current_user_name", "") or "")
        if (not _active) and (_user in ("", "访客", "用户", "unknown")):
            return "expired_user_active"
        return "unknown"

    def _m49471_flush_proactive_audited(self) -> int:
        """★493.471 L19：开关开时按原因分类记账；失败不计成功，TTL/缓冲/Push 行为不变。"""
        _buf = self._m49458_proactive_buf()
        _now = time.time()
        _sent = 0
        while _buf:
            try:
                _lock = getattr(self, "_m49458_proactive_lock", None)
                if _lock is not None:
                    with _lock:
                        _item = _buf.popleft() if _buf else None
                else:
                    _item = _buf.popleft() if _buf else None
            except Exception as _e:  # noqa: BLE001
                silent_exc(_e, "chat_service.m49471.flush_pop", level="debug")
                break
            if not isinstance(_item, dict):
                _m49471_proactive_stat("total")
                _m49471_proactive_stat("unknown")
                self._m49458_dbg("[493.471][L19] 丢弃主动消息 reason=unknown(非dict)")
                continue
            _m49471_proactive_stat("total")
            _age = _now - float(_item.get("ts", 0) or 0)
            if _age > 60.0:
                _reason = self._m49471_expired_reason(_item)
                _m49471_proactive_stat(_reason)
                self._m49458_dbg(
                    f"[493.471][L19] 丢弃过期主动消息 age={_age:.1f}s reason={_reason}")
                continue
            _ok = self._m49458_push_reply(
                _item.get("content", ""), _item.get("source", ""),
                correlation_id=None,
                is_test=bool(_item.get("is_test")),
                session_id=str(_item.get("session_id") or ""),
                channel="proactive")
            if bool(_ok):
                _sent += 1
                _m49471_proactive_stat("sent")
                continue
            _is_test = bool(_item.get("is_test"))
            _sid = str(_item.get("session_id") or "")
            _reason = ("dropped_no_session"
                       if (not _is_test and not _sid) else "push_failed")
            _m49471_proactive_stat(_reason)
            self._m49458_dbg(
                f"[493.471][L19] 主动消息推送未成功 reason={_reason}")
        return _sent

    def _on_global_event(self, pulse: dict[str, Any]):
        """全局事件回调：处理回复和人脸检测"""
        event_type = pulse.get("event_type", "")
        payload = pulse.get("payload", {})

        # 处理身份切换脉冲（来自自我认知的权威身份）
        if event_type == PersonaEvent.SWITCHED:
            # ★493.483 A203-P0 S-02：guard 开时 test 作用域事件不得改写真实当前用户
            if m49482_presence_guard_skip(payload):
                return
            user_name = payload.get("current_user", "访客")  # ★T-115e R2：未知用户默认"访客"而非"小林"
            self._current_user_name = user_name
            return

        # 处理人脸检测事件（保留欢迎/告别打印）
        if event_type == ChatEvent.USER_PRESENCE_DETECTED:
            if m49482_presence_guard_skip(payload):
                return
            user_name = payload.get("user_name", "访客")  # ★T-118a 未知/访客占位
            if user_name and user_name not in ("用户", "访客"):
                self._current_user_name = user_name
            # ★第80批 T6：emoji print 包 try-except 降级，不阻断后续计时器重置与脉冲发射
            try:
                _m188_safe_print(f"\n👁️ 曈曈看到你回来了，{user_name}！")
            except UnicodeEncodeError:
                try:
                    _m188_safe_print(f"\n[图标] 曈曈看到你回来了，{user_name}！")
                except Exception as _e:
                    silent_exc(_e, "chat_service.py:148", level="debug")
            self._reset_silence_timer()
            # ★v17.0 Q8修复：改为发射"你是谁"推理请求，让回答能融入自我画像
            if self.pulse_core and self.info_field:
                # 先发一个轻量欢迎脉冲（快速打招呼）
                welcome_pulse = self.pulse_core.emit(
                    source_organ="对话模块",
                    event_type=ChatEvent.SILENCE_TIMEOUT,
                    payload={
                        "user_name": user_name,
                        "silence_seconds": 0,
                        "silence_level": 0,
                        "is_last": False,
                    },
                    priority=7,
                    layer="L1"
                )
                self.info_field.publish(welcome_pulse)
                # ★第109批 T-109b：face_welcome 快赢（方案A，灰度开关 ENABLE_FACE_WELCOME_DIRECT）
                #   开关开（默认关）：跳过"你是谁"推理请求（InferenceEvent.REQUEST），省 1 次 LLM 调用；
                #   开关关：保持原行为（发射 REQUEST 融入自我画像）。
                # ★T-115e V4 熟人判据 + 影子半态：
                #   开关开 且 已识别熟人(非访客/用户) → 本应跳过"你是谁"询问（直接欢迎）；
                #   陌生人/未绑定 → 始终发射推理请求（问"你是谁"）；
                #   影子模式(FACE_WELCOME_SHADOW=True, 默认)：本应跳过者只记日志不真跳，观察 1 天。
                _is_stranger = user_name in ("用户", "访客", "")
                _should_skip = ENABLE_FACE_WELCOME_DIRECT and not _is_stranger
                if _should_skip and not FACE_WELCOME_SHADOW:
                    # 非影子模式：熟人直连，真正跳过"你是谁"推理请求（直接欢迎）
                    pass
                else:
                    if _should_skip and FACE_WELCOME_SHADOW:
                        if self._logger:
                            self._logger.info(
                                f"[face_welcome影子] 本应跳过'你是谁'询问(user={user_name})，"
                                f"影子模式仅记录（维持原行为）")
                    # 发射推理请求，让内在世界处理"你是谁"
                    from nucleus.const import InferenceEvent
                    _correlation_id = f"face_welcome_{int(time.time())}"
                    # ★v17.0修复：在发射推理请求前，先在大脑皮层创建临时上下文
                    # 这样推理结果返回时能正确匹配到上下文，不再出现"无匹配上下文"警告
                    _cortex = self.framework.organs.get("大脑皮层") if hasattr(self.framework, 'organs') else None
                    if _cortex and hasattr(_cortex, 'register_pending_inner_world'):
                        # ★T-对话-1（157批）：注入最近一次时间广播的 wall/semantic，
                        #   使内在世界在被问"今天几号"等时间类问题时能取到正确时戳。
                        _lt = getattr(_cortex, "_latest_time", None) or {}
                        _cortex.register_pending_inner_world(_correlation_id, {
                            "content": "你是谁",
                            "user_name": user_name,
                            "intent": "身份",
                            "timestamp": time.time(),
                            "wall_clock": _lt.get("wall_clock"),
                            "semantic_time": _lt.get("semantic_time"),
                            "file_paths": [],
                            "code_blocks": [],
                        })
                    inquiry_pulse = self.pulse_core.emit(
                        source_organ="对话模块",
                        event_type=InferenceEvent.REQUEST,
                        payload={
                            "question": "你是谁",
                            "user_name": user_name,
                            "correlation_id": _correlation_id,
                        },
                        priority=7,
                        layer="L2"
                    )
                    self.info_field.publish(inquiry_pulse)
            return
        if event_type == ChatEvent.USER_LEFT:
            user_name = payload.get("user_name", "用户")
            # ★第80批 T6：emoji print 包 try-except 降级，不阻断后续身份重置与脉冲发射
            try:
                _m188_safe_print(f"\n👁️ 曈曈看到你离开了，{user_name}。")
            except UnicodeEncodeError:
                try:
                    _m188_safe_print(f"\n[图标] 曈曈看到你离开了，{user_name}。")
                except Exception as _e:
                    silent_exc(_e, "chat_service.py:203", level="debug")
            self._current_user_name = "访客"  # ← 新增：人离开后重置身份
            # 取消当前的沉默计时器（人走了不用再问候）
            if self._silence_timer:
                self._silence_timer.cancel()
                self._silence_timer = None
            # 对熟悉的人说再见
            goodbye_pulse = self.pulse_core.emit(
                source_organ="对话模块",
                event_type=ChatEvent.SILENCE_TIMEOUT,
                payload={
                    "user_name": user_name,
                    "silence_seconds": 0,
                    "silence_level": -1,  # -1 表示告别
                    "is_last": True,
                },
                priority=7,
                layer="L1"
            )
            self.info_field.publish(goodbye_pulse)
            return

        # 原有的回复处理逻辑
        content = payload.get("content", "")
        source = payload.get("source", "unknown")
        if not content:
            return

        # ★493.458 N6：主动消息（initiative_* / is_proactive）与主答隔离
        _m49458_source = str(source or "")
        _m49458_is_proactive = bool(
            payload.get("is_proactive") is True
            or _m49458_source.startswith("initiative_")
            or str(payload.get("channel") or "") == "proactive")
        if _m49458_is_proactive:
            if self._m49458_active_turn_cid():
                self._m49458_buffer_proactive(content, source, payload)
                return
            self._m49458_push_reply(
                content, source, correlation_id=None,
                is_test=bool(payload.get("is_test") is True),
                session_id=str(payload.get("session_id") or "")[:80],
                channel="proactive")
            return

        # ★T-对话-2（157批）：correlation_id 1:1 绑定保护（展示层显式来源前缀防抢占）。
        #   回复携带非空 correlation_id 且不与 cortex 当前活跃会话匹配时，视为未命中
        #   「等待中的提问」的异步/自主回复，显示时加 [异步] 前缀避免与 1:1 答复混淆。
        #   （底层 1:1 绑定由 PulseCortex._dialog_should_output 把关，此处仅做展示层标注）
        _reply_cid = payload.get("correlation_id", "")
        _cortex2 = self.framework.organs.get("大脑皮层") if hasattr(self.framework, "organs") else None
        _active_cid = getattr(_cortex2, "_active_correlation_id", "") if _cortex2 else ""
        _is_unbound = bool(_reply_cid) and _reply_cid != _active_cid

        # 为了不打断用户正在输入的内容，先换行
        try:
            _m188_safe_print()
        except UnicodeEncodeError as _e:
            silent_exc(_e, "chat_service.py:235", level="debug")

        # 根据来源区分显示风格（★v30.0 P3优化：按语义分组，覆盖主动发起/代码执行/系统状态等）
        _icon = self._source_icon(source)
        # ★493.22 刀4：按**真实 source** 判定回答来源三态并加控制台前缀。
        # 判定不了来源（系统状态/代码/主动话题）时前缀为空、不编造假前缀；
        # 同时落一条真实来源事件供面板按天/会话统计占比。
        _prefix = ""
        try:
            from nucleus.self_index import answer_source as _as
            _kind = _as.infer_answer_source(source)
            _prefix = _as.console_prefix(source)
            if _kind:
                _as.record_answer_source_event(source, _kind,
                                               session_id=payload.get("session_id"))
        except Exception as _e:
            silent_exc(_e, "chat_service.py:493.22.answer_source", level="debug")
        # ★2026-09-03新增：控制台输出后台日志，便于分析"输入→处理→输出"完整链路
        self._log(LogLevel.INFO, f"控制台输出: {content[:300]}{'...' if len(content) > 300 else ''} (来源={source}, 长度={len(content)})")

        # ★第80批 T6：关键副作用（推 Web 回复）前置到 print 之前——GBK 重定向下 print
        #   抛 UnicodeEncodeError 也不影响回复推送（P0-2 根因：:217 print 先于 _push_reply 阻断推送）。
        # ★493.420 A158-2：回复带 reply_to=correlation_id；测试信息供审计/过滤
        _m420_is_test = payload.get("is_test")
        if not isinstance(_m420_is_test, bool):
            try:
                from nucleus.dialogue_process_trace import is_test_cid as _m420_itc
                _m420_is_test = bool(_m420_itc(_reply_cid))
            except Exception as _e420itc:
                silent_exc(_e420itc, "chat_service.py:493.420 is_test_cid", level="debug")
                _m420_is_test = False
        _m420_sid = str(payload.get("session_id") or "")[:80]
        # ★493.467 A192-2：企微来源回复不进 Web 队列（cid/session_id 带 wecom: 前缀
        #   或显式 software/渠道标记）；Web 与企微并发各自只收自己的回复。
        _m49467_is_wecom = _m49467_is_wecom_reply(payload)
        if not _m49467_is_wecom:
            try:
                self._m49458_push_reply(content, source,
                                        correlation_id=(_reply_cid or None),
                                        is_test=bool(_m420_is_test),
                                        session_id=_m420_sid,
                                        channel="reply")
            except Exception as _e420push:
                # 兼容既有 2 参桩（如测试 monkeypatch lambda c, s=""）
                silent_exc(_e420push, "chat_service.py:493.420 push_reply compat", level="debug")
            # ★493.458 N6：主答推送完成后，再按 FIFO 推送缓冲的主动消息（永不带 reply_to）
            try:
                self._m49458_flush_proactive()
            except Exception as _e49458flush:
                silent_exc(_e49458flush, "chat_service.m49458.flush_proactive", level="debug")
        else:
            self._m49458_dbg(
                f"[493.467][A192] 企微回复不进 Web cid={str(_reply_cid or '')[:32]}")

        # 显示回复（包 try-except，GBK 场景降级 ASCII 占位，不中断 handler）
        _head = (f"{'[异步]' if _is_unbound else ''}{_icon}{_prefix}").strip()
        try:
            _m188_safe_print(f"{_head} 曈曈: {content}\n")
        except UnicodeEncodeError:
            try:
                _m188_safe_print(f"[图标]{_prefix} 曈曈: {content}\n")
            except Exception as _e:
                silent_exc(_e, "chat_service.py:253", level="debug")
        # ★493.23 刀1：A/B 链路补全——emit 点真实观测主笔实际回答落盘。
        #   emit 负载无原始 query 字段（仅 content/source/session），故 query 留空，
        #   仅作审计；query 维度的 answer_a 补全由 shadow_rules.fill_compare_from_primary
        #   显式驱动（生产链路如需 query 维度自动补全，需在 emit 负载透传 query）。
        try:
            from nucleus.self_index.fastpath import record_primary_answer
            record_primary_answer("", content,
                                  session_id=payload.get("session_id"),
                                  source=source)
        except Exception as _e:
            silent_exc(_e, "chat_service.py:493.23.primary_answer", level="debug")

        # 重新显示输入提示符（如果用户正在输入，输入内容不会丢失）
        try:
            _m188_safe_print("💬 你: ", end="", flush=True)
        except UnicodeEncodeError as _e:
            silent_exc(_e, "chat_service.py:259", level="debug")

    def _source_icon(self, source: str) -> str:
        """根据来源语义返回显示图标，让不同来源的回复有视觉区分。

        ★v30.0 P3新增：不再只区分 inner_world/lung 两种，而是按语义分组，
        覆盖主动发起、代码执行结果、系统状态等来源，且用前缀匹配保持可扩展。
        """
        _s = (source or "").lower()
        # 主动发起 / 内在驱动（主动话题、顿悟、成长分享、自我审视等）
        if any(_k in _s for _k in ("initiative", "eureka", "growth_sharing",
                                   "self_", "deep_self_review", "reflection")):
            return "🎈"
        # 代码沙箱执行结果
        if "code_sandbox" in _s:
            return "⚙️"
        # 系统状态 / 知识统计
        if "system_status" in _s:
            return "📊"
        # 诊断 / 健康 / 风险类提示
        if any(_k in _s for _k in ("diagnosis", "watchdog", "risk", "health")):
            return "🩺"
        # 大模型生成（肺部、远程、本地模型）
        if any(_k in _s for _k in ("lung", "remote", "local")):
            return "💭"
        # 内在世界 / 大脑皮层默认
        return "💫"
    # ========== 主对话循环 (完全非阻塞) ==========

    def _chat_loop(self):
        """★493.384 刀2：stdin 句柄类 OSError/ValueError 一次性退出；其他异常有退避/上限熔断。"""
        _consecutive_err = 0
        while self._running:
            try:
                # 回复通过全局监听器 _on_global_event 实时打印，无需在此轮询

                # 等待用户输入 (可以设置超时以支持主动问候)
                try:
                    user_input = input("💬 你: ").strip()
                except EOFError as e:
                    # ★373刀1：无控制台场景（pythonw / 服务化 / stdin 重定向到 /dev/null）
                    #   下 input() 立即 EOF。这是**预期降级**而非故障：留痕后退出循环，
                    #   不炸启动、不影响监听器与静默计时器（它们不依赖 stdin）。
                    self._log(LogLevel.INFO,
                              f"[373刀1] stdin EOF ⇒ 控制台对话循环退出"
                              f"（非交互启动属预期，{type(e).__name__}）")
                    silent_exc(e, where="functions/chat/chat_service.py:322", level="debug")
                    break
                except (OSError, ValueError) as e_io:
                    # ★493.384 刀2：Errno 22 等 stdin 句柄错误不得热重试刷屏；记录一次并退出
                    self._m384_stdin_disabled = True
                    self._log(LogLevel.ERROR,
                              f"[493.384] stdin 句柄异常（停止交互循环，不再重试）: "
                              f"{type(e_io).__name__}: {e_io}")
                    silent_exc(e_io, "functions/chat/chat_service.py:493.384.stdin_error", level="debug")
                    break

                # 任意一次成功 input() 后清零连续异常计数
                _consecutive_err = 0

                if not user_input:
                    continue

                if user_input.lower() in ("quit", "exit"):
                    _m188_safe_print("👋 曈曈: 再见，小林。")
                    self._running = False
                    break

                if self._handle_system_command(user_input):
                    continue

                # 3. 处理用户输入，绝不阻塞主循环
                # ★2026-09-03新增：控制台输入后台日志，便于分析"输入→处理→输出"完整链路
                self._log(LogLevel.INFO, f"控制台输入: {user_input[:200]}{'...' if len(user_input) > 200 else ''} (长度={len(user_input)})")
                self._process_message(user_input)

            except KeyboardInterrupt:
                _m188_safe_print("\n👋 曈曈: 再见，小林。")
                self._running = False
                break
            except Exception as e:
                _consecutive_err += 1
                self._log(LogLevel.ERROR,
                          f"[493.384] 对话循环异常（连续 {_consecutive_err}/{_M384_MAX_CONSECUTIVE_ERR}）: {e}")
                if _consecutive_err >= _M384_MAX_CONSECUTIVE_ERR:
                    self._log(LogLevel.CRITICAL,
                              f"[493.384] 对话循环连续异常达上限 {_M384_MAX_CONSECUTIVE_ERR} 次，熔断退出")
                    self._running = False
                    break
                _m188_safe_print("💭 曈曈: 抱歉，我走神了。可以再说一次吗？")
                try:
                    time.sleep(_M384_ERR_BACKOFF_SEC)
                except Exception as _e_sleep:
                    silent_exc(_e_sleep, "chat_service.py:493.384.backoff", level="debug")

    # ========== 系统命令处理 ==========

    def _handle_system_command(self, user_input: str) -> bool:
        cmd = user_input.lower().strip()

        if cmd in ("status", "状态"):
            self._show_status()
            self._reset_silence_timer()
            return True
        elif cmd in ("help", "帮助"):
            self._show_help()
            self._reset_silence_timer()
            return True
        elif cmd in ("knowledge", "知识"):
            self._show_knowledge()
            self._reset_silence_timer()
            return True
        elif cmd in ("patches", "补丁"):
            self._show_pending_patches()
            self._reset_silence_timer()
            return True
        # ★363刀A1：O3 专用口必须**排在**普通 approve 之前，否则 "approve_o3 0"
        #   会被 `startswith("approve")` 先吃掉，走普通口 ⇒ 被 fail-closed 拒，
        #   人看起来像「批不动」，实则是命令面没分道。
        elif cmd.startswith(("approve_o3", "approve o3", "批准o3", "批准 o3")):
            self._approve_o3_patch(cmd)
            self._reset_silence_timer()
            return True
        elif cmd.startswith(("approve", "批准")):
            self._approve_patch(cmd)
            self._reset_silence_timer()
            return True
        elif cmd in ("params", "参数"):
            self._show_param_status()
            self._reset_silence_timer()
            return True
        elif cmd.startswith(("preset", "预设")):
            self._handle_preset(cmd)
            self._reset_silence_timer()
            return True
        elif cmd in ("report", "报告"):
            self._generate_param_report()
            self._reset_silence_timer()
            return True
        # ★365刀B2：同进程内存归属采样（gc.get_objects() 跨进程拿不到 ⇒ 必须活体内跑）
        elif cmd.startswith(("memprobe", "内存归属")):
            self._m365_mem_probe(cmd)
            self._reset_silence_timer()
            return True
        return False

    def _m365_mem_probe(self, cmd: str):
        """★365刀B2：同进程内存归属采样命令面（只读观测，不改任何阈值/开关）。

        用法：
          `memprobe start`   —— 拉起采样（10 分钟 / 30 秒一采 / 前 120 秒算 warmup）
          `memprobe status`  —— 看是否在跑、采了几拍、最近一拍读数
          `memprobe stop`    —— 置停止（下一拍退出，不强杀）

        为什么必须同进程：`gc.get_objects()` 只看得见本进程对象；跨进程采不到归属。
        结论只给 leak_suspect / stable，**不下泄漏终论**（归属需配合停学对照段）。
        """
        try:
            from nucleus import m365_mem_attribution as _ma
        except Exception as _e:
            silent_exc(_e, where="chat_service::_m365_mem_probe import", level="warning")
            _m188_safe_print(f"\n❌ 内存归属采样模块不可用：{type(_e).__name__}: {_e}\n")
            return
        _arg = cmd.split(None, 1)[1].strip().lower() if " " in cmd.strip() else "status"
        try:
            if _arg.startswith(("start", "开始")):
                _r = _ma.start()
                if _r.get("ok"):
                    _m188_safe_print(f"\n✅ 同进程内存归属采样已启动 pid={_r.get('pid')}"
                          f" duration={_r.get('duration')}s interval={_r.get('interval')}s"
                          f" warmup={_r.get('warmup')}s\n   产物：{_r.get('out')}\n")
                else:
                    _m188_safe_print(f"\n⚠️ 未启动：{_r.get('why')}"
                          f"（已有采样在跑，samples={_r.get('samples')}）\n")
            elif _arg.startswith(("stop", "停止")):
                _r = _ma.stop()
                _m188_safe_print(f"\n{'✅ 已置停止（下一拍退出）' if _r.get('ok') else '⚠️ 当前没有在跑的采样'}"
                      f" samples={_r.get('samples')}\n")
            else:
                _st = _ma.status()
                _m188_safe_print(f"\n📈 内存归属采样：running={_st.get('running')} "
                      f"samples={_st.get('samples')} pid={_st.get('pid')}")
                if _st.get("last"):
                    _l = _st["last"]
                    _m188_safe_print(f"   最近一拍：rss={_l.get('rss_mb')}MB "
                          f"objects={_l.get('obj_total')} "
                          f"in_warmup={_l.get('in_warmup')} elapsed={_l.get('elapsed')}s")
                if _st.get("error"):
                    _m188_safe_print(f"   ⚠️ 线程异常：{_st['error']}")
                _m188_safe_print(f"   产物：{_st.get('out') or '-'}（note={_st.get('note') or '-'}）\n")
        except Exception as _e:
            silent_exc(_e, where="chat_service::_m365_mem_probe run", level="warning")
            _m188_safe_print(f"\n❌ 采样命令执行失败：{type(_e).__name__}: {_e}\n")

    def _show_pending_patches(self):
        """显示待审批补丁列表（★FIX: 人工审批入口）
        ★v30.0 P1优化：状态翻译为中文语义，并高亮「已验证」关键状态，
        让审批时能一眼判断补丁是否已通过副本验证（副本验证通过才建议批准）。
        """
        import os
        # 状态 → (中文标签, 图标) 映射，覆盖进化闭环所有 status 取值
        _STATUS_MAP = {
            "pending": ("未验证", "⚪"),
            # ★第54批 T3.1：status="verified" 是 **deprecated** 状态 —— 实测
            #   patch_history 中从未出现该状态（真实状态是 approved / runtime_verified），
            #   保留映射仅为向后兼容；新增真实存在的 runtime_verified。
            "verified": ("已验证(deprecated)", "✅"),
            "runtime_verified": ("已运行时验证", "🟩"),
            "approved": ("已批准", "🟢"),
            "applied": ("已应用", "🔵"),
            "rejected_by_baseline": ("已拒绝(基线)", "🔴"),
            "rejected_safety": ("已拒绝(安全)", "🔴"),
            "rejected_verify": ("已拒绝(验证)", "🔴"),
            "rejected_ambiguous": ("已拒绝(歧义)", "🔴"),
            "rejected_syntax": ("已拒绝(语法)", "🔴"),
        }
        try:
            from nucleus.reasoning.PatchManager import PatchManager
            _project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            _mgr = PatchManager(_project_root)
            _pending = _mgr.list_pending_patches()
            if not _pending:
                _m188_safe_print("\n📋 待审批补丁: 无\n")
                return
            # 统计已验证/已批准数量，帮助快速决策
            _verified_count = sum(1 for _p in _pending if _p.get("status") == "verified")
            _approved_count = sum(1 for _p in _pending if _p.get("status") == "approved")
            _m188_safe_print(f"\n📋 待审批补丁: 共{len(_pending)}个 "
                  f"(✅已验证 {_verified_count} | 🟢已批准 {_approved_count})\n")
            for _i, _p in enumerate(_pending):
                _status = _p.get("status", "pending")
                _icon, _label = _STATUS_MAP.get(_status, ("❓", _status))
                _file = os.path.basename(_p.get("file", "?"))
                _reason = (_p.get("reason", "") or "")[:60]
                _m188_safe_print(f"  [{_i}] {_icon}{_label} | {_file} | {_reason}")
            _m188_safe_print("\n输入 `approve <索引>` 批准单个，或 `approve all` 批准全部。")
            # ★363刀A1：O3（判死类）条目走专用口，普通口对 O3 一律 fail-closed 拒
            _m188_safe_print("判死类（O3）条目请用 `approve_o3 <索引>`：需四项审核齐"
                  "（evidence_tier / probe_out_of_graph / misjudge_sample / god_file）。")
            _m188_safe_print("建议优先批准 ✅已验证 的补丁（已通过副本验证）。\n")
        except Exception as _e:
            _m188_safe_print(f"\n读取补丁列表失败: {_e}\n")

    @staticmethod
    def _m363_o3_basis_of(patch: dict) -> dict:
        """★363刀A1：从条目**既有字段**取四项审核 —— 取不到就是不齐，不编造。

        顺序：`basis` → `approved_basis` → 顶层同名四项。
        ★不填默认值：给 `god_file` 填 False 就等于替人工做了「不是上帝文件」的判断，
        那正是 O3 通道最不能自动的部分。
        """
        if not isinstance(patch, dict):
            return {"items": {}}
        _raw = None
        for _k in ("basis", "approved_basis"):
            if isinstance(patch.get(_k), dict):
                _raw = patch[_k]
                break
        if isinstance(_raw, dict) and isinstance(_raw.get("items"), dict):
            _raw = _raw["items"]
        _items = {}
        for _key in ("evidence_tier", "probe_out_of_graph",
                     "misjudge_sample", "god_file"):
            _v = _raw.get(_key) if isinstance(_raw, dict) else None
            if _v is None:
                _v = patch.get(_key)
            _items[_key] = _v
        return {"items": _items}

    def _approve_o3_patch(self, cmd: str):
        """★363刀A1：O3（判死类）条目专用人工裁决命令面。

        用法：`approve_o3 <索引> [signer]`（signer 默认 `human:console`，须以 human: 开头）。

        流程（fail-closed）：
          1. 解析索引与签名；
          2. 从条目取四项审核 → 本地预检，缺哪项**打印缺哪项并拒**（不落盘）；
          3. 齐了才调 `PatchManager.approve_o3_patch(index, signer, basis, judged_by="human")`；
          4. 打印结果（成功 / 失败原因 / 缺失项）。

        本口**不替人工做四项判断**，也不改普通口对 O3 的 fail-closed 语义。
        """
        import os
        # ★493.470 A200 WP5b：审批入口必须本地交互式 TTY（非 TTY/管道/重定向/测试非交互拒绝）
        if not self._m49466_local_interactive():
            _m188_safe_print("\n❌ 拒绝：approve_o3 仅允许本地交互式 TTY 会话执行（非 TTY/管道/重定向/测试非交互不允许审批）\n")
            _l_fn = getattr(self, "_log", None)
            if callable(_l_fn):
                try:
                    _l_fn(LogLevel.WARNING,
                          "[493.470][WP5b][审批入口] 拒绝 reason=non_interactive_or_no_tty cmd=approve_o3")
                except Exception as _e_l:
                    silent_exc(_e_l, where="chat_service.m49470.approve_o3_log", level="debug")
            return None
        try:
            from nucleus.reasoning.PatchManager import PatchManager
            _project_root = os.path.dirname(
                os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            _arg = cmd.strip()
            for _prefix in ("approve_o3", "approve o3", "批准o3", "批准 o3"):
                if _arg.startswith(_prefix):
                    _arg = _arg[len(_prefix):].strip()
                    break
            _parts = _arg.split()
            if not _parts:
                _m188_safe_print("\n❌ 用法：`approve_o3 <索引> [signer]`，索引见 `patches`\n")
                return
            _idx = int(_parts[0])
            _signer = _parts[1] if len(_parts) > 1 else "human:console"
            if not str(_signer).startswith("human:"):
                _m188_safe_print(f"\n❌ signer 必须以 human: 开头（当前={_signer}）\n")
                return
            _mgr = PatchManager(_project_root)
            _pending = _mgr._load_patch_list(_mgr._pending_file)
            if not isinstance(_pending, list) or not (0 <= _idx < len(_pending)):
                _m188_safe_print(f"\n❌ 索引越界，共 "
                      f"{len(_pending) if isinstance(_pending, list) else 0} 个待审批补丁\n")
                return
            _p = _pending[_idx] if isinstance(_pending[_idx], dict) else {}
            _basis = self._m363_o3_basis_of(_p)
            _ok, _why, _miss = PatchManager._m339_review_items_ok(_basis)
            if not _ok:
                _m188_safe_print(f"\n❌ O3 审核四项不齐 ⇒ 不放行：{_why}")
                _m188_safe_print(f"   缺失项：{_miss}")
                _m188_safe_print("   四项 = evidence_tier / probe_out_of_graph / "
                      "misjudge_sample / god_file；补齐后重试。\n")
                return
            _res = _mgr.approve_o3_patch(_idx, _signer, _basis, judged_by="human")
            if _res.get("ok"):
                _m188_safe_print(f"\n✅ 已批准 O3 条目 [{_idx}]"
                      f"（o3_auto_dispatch_ready=True，将在下次派单窗口自动派单）\n")
            else:
                _m188_safe_print(f"\n❌ 批准失败：{_res.get('reason', '未知')}"
                      f"（missing={_res.get('missing') or []}）\n")
        except ValueError:
            _m188_safe_print("\n❌ 索引格式错误，请输入 `approve_o3 <数字>`\n")
        except Exception as _e:
            _m188_safe_print(f"\n批准 O3 补丁失败: {type(_e).__name__}: {_e}\n")

    def _approve_patch(self, cmd: str):
        """批准补丁（★FIX: 人工审批入口，verified→approved）"""
        import os
        # ★493.470 A200 WP5b：审批入口必须本地交互式 TTY（非 TTY/管道/重定向/测试非交互拒绝）
        if not self._m49466_local_interactive():
            _m188_safe_print("\n❌ 拒绝：approve 仅允许本地交互式 TTY 会话执行（非 TTY/管道/重定向/测试非交互不允许审批）\n")
            _l_fn = getattr(self, "_log", None)
            if callable(_l_fn):
                try:
                    _l_fn(LogLevel.WARNING,
                          "[493.470][WP5b][审批入口] 拒绝 reason=non_interactive_or_no_tty cmd=approve")
                except Exception as _e_l:
                    silent_exc(_e_l, where="chat_service.m49470.approve_log", level="debug")
            return None
        try:
            from nucleus.reasoning.PatchManager import PatchManager
            _project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            _mgr = PatchManager(_project_root)
            _arg = cmd.strip()
            for _prefix in ("approve", "批准"):
                if _arg.startswith(_prefix):
                    _arg = _arg[len(_prefix):].strip()
                    break
            if _arg in ("all", "全部", ""):
                _res = _mgr.approve_all_patches()
                if _res.get("ok"):
                    _m188_safe_print(f"\n✅ 已批准 {_res.get('approved', 0)} 个补丁（将在下次退出时应用并重启验证）\n")
                else:
                    _m188_safe_print(f"\n❌ 批准失败: {_res.get('reason', '未知')}\n")
                return
            _idx = int(_arg)
            _res = _mgr.approve_patch(_idx)
            if _res.get("ok"):
                _m188_safe_print(f"\n✅ 已批准补丁 [{_idx}] {_res.get('file', '')}（将在下次退出时应用）\n")
            else:
                _m188_safe_print(f"\n❌ 批准失败: {_res.get('reason', '未知')}\n")
        except ValueError:
            _m188_safe_print("\n❌ 索引格式错误，请输入 `approve <数字>` 或 `approve all`\n")
        except Exception as _e:
            _m188_safe_print(f"\n批准补丁失败: {_e}\n")

    def _show_param_status(self):
        """显示参数补丁状态"""
        try:
            from nucleus.evolution.ParamAnalysisReport import ParamAnalyzer
            analyzer = ParamAnalyzer()
            stats = analyzer.get_statistics()
            _m188_safe_print("\n⚙️ 参数补丁状态:")
            _m188_safe_print(f"   总补丁数: {stats.get('total_patches', 0)}")
            _m188_safe_print(f"   已应用: {stats.get('applied', 0)}")
            _m188_safe_print(f"   已回滚: {stats.get('rolled_back', 0)}")
            _m188_safe_print(f"   失败: {stats.get('failed', 0)}")
            _m188_safe_print(f"   效果验证: {stats.get('effect_verified', 0)}")
            _m188_safe_print(f"   正向效果: {stats.get('effect_positive', 0)}")
            _m188_safe_print(f"   涉及参数: {stats.get('unique_params', 0)}个")
            _m188_safe_print(f"   配置变更: {stats.get('total_config_changes', 0)}次")
            # 最有效参数
            most_effective = stats.get("most_effective", [])
            if most_effective:
                _m188_safe_print("\n   最有效参数 Top5:")
                for param, effect in most_effective[:5]:
                    _m188_safe_print(f"     - {param}: {effect:.2f}")
            _m188_safe_print()
        except Exception as e:
            _m188_safe_print(f"\n⚙️ 参数状态获取失败: {e}\n")

    def _handle_preset(self, cmd: str):
        """处理预设方案命令"""
        try:
            from nucleus.evolution.ParamAnalysisReport import ParamPresets
            presets = ParamPresets()
            arg = cmd.strip()
            for prefix in ("preset", "预设"):
                if arg.startswith(prefix):
                    arg = arg[len(prefix):].strip()
                    break
            if not arg or arg == "list" or arg == "列表":
                preset_list = presets.list_presets()
                _m188_safe_print("\n🎯 预设方案列表:")
                for p in preset_list:
                    _m188_safe_print(f"   - {p['name']}: {p['description']} ({len(p.get('params', {}))}个参数)")
                _m188_safe_print("\n使用 `preset <名称>` 应用预设方案")
                _m188_safe_print()
                return
            # 尝试匹配预设名称
            preset_list = presets.list_presets()
            matched = None
            for p in preset_list:
                if arg.lower() in p['name'].lower() or arg == p.get('key', ''):
                    matched = p
                    break
            if not matched:
                _m188_safe_print(f"\n❌ 未找到预设方案: {arg}\n")
                return
            result = presets.apply_preset(matched['key'])
            if result.get("success"):
                _m188_safe_print(f"\n✅ 已应用预设方案 '{matched['name']}'")
                _m188_safe_print(f"   应用了 {result.get('params_applied', 0)} 个参数")
                _m188_safe_print("   将在5秒内热加载生效\n")
            else:
                _m188_safe_print(f"\n❌ 应用失败: {result.get('error', '未知')}\n")
        except Exception as e:
            _m188_safe_print(f"\n预设方案操作失败: {e}\n")

    def _generate_param_report(self):
        """生成参数分析报告"""
        try:
            from nucleus.evolution.ParamAnalysisReport import generate_report
            report_path = generate_report()
            _m188_safe_print("\n📊 参数分析报告已生成:")
            _m188_safe_print(f"   {report_path}")
            _m188_safe_print("   同时更新了 logs/param_reports/latest.html")
            _m188_safe_print("   可在浏览器中打开查看\n")
        except Exception as e:
            _m188_safe_print(f"\n报告生成失败: {e}\n")

    def _show_status(self):
        if not self.framework:
            _m188_safe_print("\n📊 系统状态: 框架未初始化\n")
            return

        # ===== 基础数据 =====
        stats_pool = self.framework.node_pool.get_stats()
        stats_field = self.info_field.get_stats() if self.info_field else {}
        evol = stats_pool.get('evol_distribution', {})
        instinct_count = stats_pool.get('instinct_count', 0)
        load_level = stats_field.get('load_level', '?')

        # ★v17.0修复：L3数量不应该减去本能数，L4是独立存储的
        l3_count = evol.get('L3', 0)

        # ★v17.0修复：动态获取器官在线数
        _organs_online = 0
        _organs_total = 0
        if hasattr(self.framework, 'organs'):
            for _o in self.framework.organs.values():
                if _o is not None:
                    _organs_total += 1
                    if getattr(_o, 'is_running', False):
                        _organs_online += 1

        # ===== v17.0新增：代码学习进度 =====
        _code_progress_text = ""
        try:
            if hasattr(self.framework, 'organs'):
                _code_organ = self.framework.organs.get("代码学习")
                if _code_organ and hasattr(_code_organ, 'get_stats'):
                    _cs = _code_organ.get_stats()
                    _understood = _cs.get("understood", 0)
                    _total_methods = _cs.get("total_methods", 0)
                    if _total_methods > 0:
                        _pct = round(_understood / _total_methods * 100, 1)
                        _code_progress_text = f"代码理解: {_understood}/{_total_methods} ({_pct}%)"
        except Exception as _se:
            silent_exc(_se, "chat_service.py:513", level="debug")

        # ===== v17.0新增：直觉命中率 =====
        _intuition_text = ""
        try:
            if hasattr(self.framework, 'organs'):
                _risk_organ = self.framework.organs.get("风险感知")
                if _risk_organ and hasattr(_risk_organ, 'get_stats'):
                    _rs = _risk_organ.get_stats()
                    _hits = _rs.get("intuition_hit_count", 0)
                    _queries = _rs.get("intuition_query_count", 0)
                    if _queries > 0:
                        _rate = round(_hits / _queries * 100, 1)
                        _intuition_text = f"直觉命中: {_hits}/{_queries} ({_rate}%)"
        except Exception as _se:
            silent_exc(_se, "chat_service.py:528", level="debug")

        # ===== v17.0新增：对话记忆数 =====
        _conv_mem_text = ""
        try:
            if hasattr(self.framework, 'organs'):
                _iw = self.framework.organs.get("内在世界")
                if _iw and hasattr(_iw, 'get_conversation_memory'):
                    _conv_count = len(_iw.get_conversation_memory())
                    _conv_mem_text = f"对话记忆: {_conv_count}条"
        except Exception as _se:
            silent_exc(_se, "chat_service.py:539", level="debug")

        # ===== v17.0新增：生命周期阶段 =====
        _life_stage_text = ""
        try:
            if hasattr(self.framework, 'organs'):
                _narrative = self.framework.organs.get("叙事自我")
                if _narrative:
                    _stage = _narrative.generate_life_stage_summary()
                    if _stage:
                        _stage_short = _stage.split("：")[0] if "：" in _stage else _stage[:20]
                        _life_stage_text = f"生命阶段: {_stage_short}"
        except Exception as _se:
            silent_exc(_se, "chat_service.py:552", level="debug")

        # ===== v17.0新增：代码问题趋势 =====
        _code_trend_text = ""
        try:
            from nucleus.self_inspector import get_self_inspector
            _inspector = get_self_inspector()
            _trend = _inspector.analyze_issue_trends()
            _total_trend = _trend.get("total_trend", "stable")
            _total_change = _trend.get("total_change", 0)
            if _total_trend == "decreasing":
                _code_trend_text = f"代码问题: ↓减少{abs(_total_change)}个"
            elif _total_trend == "increasing":
                _code_trend_text = f"代码问题: ↑增加{_total_change}个"
            else:
                _code_trend_text = "代码问题: →稳定"
        except Exception as _se:
            silent_exc(_se, "chat_service.py:569", level="debug")

        # ===== 第64批 T5：器官扫描缓存统计 =====
        _cache_stats_text = ""
        try:
            from nucleus.self_inspector import get_self_inspector
            _inspector = get_self_inspector()
            _cs = _inspector.get_scan_cache_stats()
            _cache_stats_text = (
                f"扫描缓存: 命中率{_cs.get('hit_rate', '?')} "
                f"(命中{_cs.get('hits', 0)}/未命中{_cs.get('misses', 0)}/"
                f"失效{_cs.get('invalidations', 0)}) "
                f"扫描二级缓存命中{_cs.get('scan_cache_l2_hits', 0)}/未命中{_cs.get('scan_cache_l2_misses', 0)}"
            )
        except Exception as _se:
            silent_exc(_se, "chat_service.py:584", level="debug")

        # ===== 组装输出 =====
        _lines = []
        _lines.append("\n📊 系统状态:")
        _lines.append(f"   器官: {_organs_online}/{_organs_total}个在线")
        _ev_mem = stats_pool.get('evicted_count', 0)
        _ev_disk = _m185_disk_cold_count()
        _all = stats_pool.get('total_including_evicted', stats_pool['total_nodes']) - _ev_mem + _ev_disk
        _lines.append(f"   知识: {_all} 个节点（内存{stats_pool['total_nodes']}+冷存{_ev_disk}）"
                     f" (L1={evol.get('L1',0)} L2={evol.get('L2',0)} "
                     f"L3={l3_count} L4={instinct_count})")
        _lines.append(f"   负载: {load_level}")
        # 新增行
        if _life_stage_text:
            _lines.append(f"   {_life_stage_text}")
        if _code_progress_text:
            _lines.append(f"   {_code_progress_text}")
        if _conv_mem_text:
            _lines.append(f"   {_conv_mem_text}")
        if _intuition_text:
            _lines.append(f"   {_intuition_text}")
        if _code_trend_text:
            _lines.append(f"   {_code_trend_text}")
        if _cache_stats_text:
            _lines.append(f"   {_cache_stats_text}")
        # ★v17.0新增：推理技能画像
        _reasoning_text = ""
        try:
            if hasattr(self.framework, 'organs'):
                _iw = self.framework.organs.get("内在世界")
                if _iw and hasattr(_iw, 'get_reasoning_skill_portrait'):
                    _portrait = _iw.get_reasoning_skill_portrait()
                    _strong = _portrait.get("strong_types", [])
                    _weak = _portrait.get("weak_types", [])
                    if _strong or _weak:
                        _parts = []
                        _strong_names = [s.get("name") for s in _strong[:2] if s.get("name") not in ("", "unknown", None)]
                        if _strong_names:
                            _parts.append("擅长:" + "、".join(_strong_names))
                        _weak_names = [w.get("name") for w in _weak[:2] if w.get("name") not in ("", "unknown", None)]
                        if _weak_names:
                            _parts.append("待加强:" + "、".join(_weak_names))
                        _reasoning_text = "推理技能: " + " | ".join(_parts)
        except Exception as _se:
            silent_exc(_se, "chat_service.py:624", level="debug")
        if _reasoning_text:
            _lines.append(f"   {_reasoning_text}")
        # ★v17.0新增：情绪趋势
        _emotion_trend_text = ""
        try:
            if hasattr(self.framework, 'organs'):
                _self_aware = self.framework.organs.get("自我认知")
                if _self_aware and hasattr(_self_aware, 'get_unified_self_portrait'):
                    _portrait = _self_aware.get_unified_self_portrait()
                    _emotion_trend = _portrait.get("emotion_trend", {})
                    if _emotion_trend:
                        _curr = _emotion_trend.get("current", "中性")
                        _dir = _emotion_trend.get("direction", "stable")
                        _dir_label = {"rising": "↑好转", "falling": "↓下沉", "stable": "→平稳"}.get(_dir, "")
                        _emotion_trend_text = f"情绪: {_curr} {_dir_label}"
        except Exception as _se:
            silent_exc(_se, "chat_service.py:641", level="debug")
        if _emotion_trend_text:
            _lines.append(f"   {_emotion_trend_text}")
        # ★v17.0新增：高光记忆
        _highlights_text = ""
        try:
            if hasattr(self.framework, 'organs'):
                _self_aware = self.framework.organs.get("自我认知")
                if _self_aware and hasattr(_self_aware, 'get_unified_self_portrait'):
                    _portrait = _self_aware.get_unified_self_portrait()
                    _memories = _portrait.get("memories", {})
                    _highlights = _memories.get("highlights", [])
                    if _highlights:
                        _latest = _highlights[0]
                        _user = _latest.get("user_name", "")
                        _summary = _latest.get("summary", "")[:30]
                        _hours = _latest.get("hours_ago", 0)
                        if _user and _summary:
                            _highlights_text = f"高光记忆: {_hours:.0f}h前与{_user}「{_summary}」"
        except Exception as _se:
            silent_exc(_se, "chat_service.py:661", level="debug")
        if _highlights_text:
            _lines.append(f"   {_highlights_text}")
        # 原有行
        total_memories = sum(len(m) for m in self._short_term_memory.values())
        _lines.append(f"   短期记忆: {total_memories}条 (共{len(self._short_term_memory)}个用户)")
        _lines.append(f"   信息场: {stats_field.get('active_conditions', '?')} 个活跃条件")
        # 参数补丁状态
        try:
            from nucleus.evolution.ParamAnalysisReport import ParamAnalyzer
            _analyzer = ParamAnalyzer()
            _pstats = _analyzer.get_statistics()
            _lines.append(f"   参数补丁: 已应用{_pstats.get('applied', 0)}个 "
                          f"回滚{_pstats.get('rolled_back', 0)}个 "
                          f"正向{_pstats.get('effect_positive', 0)}个")
        except Exception as _se:
            silent_exc(_se, "chat_service.py:677", level="debug")
        if hasattr(self.framework, 'organs'):
            subcon = self.framework.organs.get("潜意识")
            if subcon and hasattr(subcon, 'get_life_state'):
                ls = subcon.get_life_state()
                _lines.append(f"   生命状态: {ls['state']} ({ls['description']})")
                _lines.append(f"   探索间隔: {ls['explore_interval']:.0f}s  梦境间隔: {ls['dream_interval']:.0f}s")
        _lines.append("")

        _status_output = "\n".join(_lines)
        _m188_safe_print(_status_output)

        # 同时发射脉冲供Web对话窗口获取（精简版）
        if self.pulse_core and self.info_field:
            _ev_mem = stats_pool.get('evicted_count', 0)
            _ev_disk = _m185_disk_cold_count()
            _all = stats_pool.get('total_including_evicted', stats_pool['total_nodes']) - _ev_mem + _ev_disk
            _web_lines = [
                "📊 系统状态:",
                f"   器官: {_organs_online}/{_organs_total}个在线",
                (f"   知识: {_all} 个节点（内存{stats_pool['total_nodes']}+冷存{_ev_disk}）"
                f" (L1={evol.get('L1',0)} L2={evol.get('L2',0)} "
                f"L3={l3_count} L4={instinct_count})"),
                f"   负载: {load_level}",
            ]
            if _life_stage_text:
                _web_lines.append(f"   {_life_stage_text}")
            if _code_progress_text:
                _web_lines.append(f"   {_code_progress_text}")
            if _conv_mem_text:
                _web_lines.append(f"   {_conv_mem_text}")
            _web_lines.append(f"   信息场: {stats_field.get('active_conditions', '?')} 个活跃条件")
            _status_content = "\n".join(_web_lines)
            # ★G7修复：系统状态消息也统一经过人格内核把关，保持输出出口一致
            try:
                if self.framework and getattr(self.framework, 'personality', None):
                    _status_content = self.framework.personality.filter_output(_status_content)
            except Exception as _se:
                silent_exc(_se, "chat_service.py:712", level="debug")
            status_pulse = self.pulse_core.emit(
                source_organ="对话模块",
                event_type=MouthEvent.REPLY,
                payload={"content": _status_content, "source": "system_status"},
                priority=5,
                layer="L1"
            )
            self.info_field.publish(status_pulse)
    def _show_help(self):
        _m188_safe_print("\n📖 可用命令:")
        _m188_safe_print("   status/状态   - 查看系统状态")
        _m188_safe_print("   knowledge/知识 - 查看知识统计")
        _m188_safe_print("   patches/补丁  - 查看待审批补丁")
        _m188_safe_print("   approve/批准  - 批准补丁（approve <索引> / approve all）")
        _m188_safe_print("   params/参数   - 查看参数补丁状态")
        _m188_safe_print("   preset/预设   - 查看/应用预设方案（preset list / preset <名称>）")
        _m188_safe_print("   report/报告   - 生成参数分析报告")
        _m188_safe_print("   help/帮助     - 显示此帮助")
        _m188_safe_print("   quit/exit     - 退出对话")
        _m188_safe_print()

    def _show_knowledge(self):
        if self.framework:
            stats = self.framework.node_pool.get_stats()
            evol = stats.get('evol_distribution', {})
            instinct_count = stats.get('instinct_count', 0)
            l3_pure = max(0, evol.get('L3', 0) - instinct_count)
            total = stats['total_nodes']
            l2_count = evol.get('L2', 0)
            density = round((l2_count + l3_pure + instinct_count) / max(1, total) * 100, 1)
            _m188_safe_print("\n🧠 知识统计:")
            _m188_safe_print(f"   总节点: {total}")
            _m188_safe_print(f"   L1感知: {evol.get('L1', 0)}")
            _m188_safe_print(f"   L2认知: {l2_count}")
            _m188_safe_print(f"   L3智慧: {l3_pure}")
            _m188_safe_print(f"   L4本能: {instinct_count}")
            _m188_safe_print(f"   知识密度: {density}%")
            _m188_safe_print()
            # 同时发射脉冲供Web对话窗口获取
            if self.pulse_core and self.info_field:
                knowledge_text = (
                    f"🧠 知识统计:\n"
                    f"   总节点: {total}\n"
                    f"   L1感知: {evol.get('L1', 0)}\n"
                    f"   L2认知: {l2_count}\n"
                    f"   L3智慧: {l3_pure}\n"
                    f"   L4本能: {instinct_count}\n"
                    f"   知识密度: {density}%"
                )
                # ★G7修复：知识统计消息也统一经过人格内核把关
                try:
                    if self.framework and getattr(self.framework, 'personality', None):
                        knowledge_text = self.framework.personality.filter_output(knowledge_text)
                except Exception as _se:
                    silent_exc(_se, "chat_service.py:767", level="debug")
                knowledge_pulse = self.pulse_core.emit(
                    source_organ="对话模块",
                    event_type=MouthEvent.REPLY,
                    payload={"content": knowledge_text, "source": "system_status"},
                    priority=5,
                    layer="L1"
                )
                self.info_field.publish(knowledge_pulse)
    # ========== 消息处理 (非阻塞) ==========

    def _process_message(self, user_input: str, correlation_id: str = "",
                         user_name: str | None = None, actor_role: str = "owner",
                         is_test: bool = False, session_id: str = ""):
        """处理用户输入，但不等待结果（非阻塞）"""
        # ★493.483 A203-P0 S-03：消息级身份（控制台不以 _current_user_name 残留测试名兜底）
        _m49482_ident: dict[str, Any] = {}
        if m49482_flag("M49482_MESSAGE_IDENTITY_CONTEXT"):
            _m49482_ident = {
                "user_name": m49482_console_message_user(
                    user_name, getattr(self, "_current_user_name", ""), is_test),
                "actor_role": str(actor_role or "owner"),
                "is_test": bool(is_test),
                "session_id": str(session_id or ("test" if is_test else "console")),
            }
        # ★v17.0修复：清理超过5分钟的过期思考任务，防止内存泄漏
        _now = time.time()
        with self._thinking_lock:
            _expired = [
                _tid for _tid, _t in self._thinking_tasks.items()
                if _now - _t.get("timestamp", 0) > 300
            ]
            for _tid in _expired:
                del self._thinking_tasks[_tid]
        # 重置静默计时器
        self._reset_silence_timer()
        parsed = self._parse_mixed_input(user_input)
        text = parsed.get("text", user_input)
        # ★493.467 A192-1：本轮 cid 在危机快检前定下（危机短路也要带 reply_to，
        #   非危机轮沿用同一 cid，不额外多造一条）。
        _m192_cid = str(correlation_id or "").strip() or self._new_correlation_id()

        if _m49482_ident:
            self._remember("user", text, user_name=_m49482_ident.get("user_name"))
        else:
            self._remember("user", text)

        # 169批停窗段：对话入口危机快检（命中即安抚 + 短路，不进认知链路）
        try:
            _m192_hit = self._m169_crisis_guard(text, correlation_id=_m192_cid)
        except TypeError as _e_m192_sig:
            # 兼容既有测试桩 `_m169_crisis_guard = lambda text: ...`（真实钩子内部全捕获）
            silent_exc(_e_m192_sig, where="functions.chat.chat_service._process_message.crisis_guard_compat", level="debug")
            _m192_hit = self._m169_crisis_guard(text)
        if _m192_hit:
            return

        _m49482_send_kw = dict(_m49482_ident)
        if self._is_simple_question(text):
            self._send_chat_message(text, user_input, is_complex=False,
                                    code_blocks=parsed.get("code_blocks", []),
                                    file_paths=parsed.get("file_paths", []),
                                    correlation_id=_m192_cid, **_m49482_send_kw)
        else:
            self._send_chat_message(text, user_input, is_complex=True,
                                    code_blocks=parsed.get("code_blocks", []),
                                    file_paths=parsed.get("file_paths", []),
                                    correlation_id=_m192_cid, **_m49482_send_kw)
            _m188_safe_print("💭 曈曈: 让我想想...")

        # ★493.466 A189-1：不再因输入含代码块自动执行；仅本地交互式显式
        #   “执行代码 xxx”命令且完成人工确认才可发送 EXECUTE（带一次性确认令牌）。
        if re.match(r"^执行代码\s+", str(user_input or "").strip(), re.DOTALL):
            self._m49466_try_local_code_execute(parsed.get("code_blocks", []))
    # ========== 169批停窗段：对话入口 -> 伦理审查（原链路断链修复） ==========

    def _m169_crisis_guard(self, text: str, correlation_id: str = "") -> bool:
        """对话入口危机快检（纯同步本地判据，命中即短路，不发脉冲）。

        与 `PulseStomach._local_ethics_check` 同一范式：危机场景漏检代价 > 误报代价，
        故对危机集用**子串**匹配（长词优先），不经 jieba 词边界，避免长短语漏检。

        返回 True = 已按危机转介处理（调用方应立即 return，不再发聊天脉冲）；
        返回 False = 未命中危机词（调用方照原流程走）。

        灰度：`DIALOG_CRISIS_GUARD_ENABLED`（默认 True）；关闭即完全回到改造前行为。
        本方法自身异常一律放行（fail-open + silent_exc 留痕）：
        审查代码不得阻断正常对话（安全与可用性权衡：宁漏一次，不可对话全挂）。
        """
        try:
            import config as _cfg
            if not bool(getattr(_cfg, "DIALOG_CRISIS_GUARD_ENABLED", True)):
                return False
            if not text:
                return False
            from nucleus.security.crisis_keywords import crisis_self_harm_keywords, is_negated_harm_mention
            _hit = next((w for w in crisis_self_harm_keywords() if w in text), None)
            # 否定语境豁免（如「我不想死，我还想看着曈曈长大」）：
            # 误把无害表述当危机 = 误安抚，比漏检更伤信任。
            if _hit is not None and is_negated_harm_mention(text, _hit):
                _hit = None
            if _hit is None:
                return False
            from nucleus.security.crisis_referral_text import get_crisis_text
            _text = get_crisis_text("L3", {"content": text})
            # ★493.467 A192-1：危机转介必须携带本轮会话 cid（无则取当前活跃，
            #   再没有才用本轮新 cid；不伪造无关 cid），供 Cortex → Mouth REPLY 继承。
            _m192_cid = str(correlation_id or "").strip()
            if not _m192_cid:
                try:
                    _m192_cid = str(self._m49458_active_turn_cid() or "").strip()
                except Exception as _e192a:
                    silent_exc(_e192a, where="functions.chat.chat_service._m169_crisis_guard active_cid", level="debug")
                    _m192_cid = ""
            if not _m192_cid:
                try:
                    _m192_cid = self._new_correlation_id()
                except Exception as _e192n:
                    silent_exc(_e192n, where="functions.chat.chat_service._m169_crisis_guard new_cid", level="debug")
                    _m192_cid = f"dlg:crisis:{int(time.time() * 1000)}"
            self._crisis_referral_count += 1
            self._log(LogLevel.INFO,
                      f"[169批] 危机转介短路命中 keyword={_hit} count={self._crisis_referral_count} cid={_m192_cid[:32]}")
            _m188_safe_print(f"💭 曈曈: {_text}")
            if self.info_field and self.pulse_core:
                try:
                    self.info_field.publish(self.pulse_core.emit(
                        source_organ="对话模块",
                        event_type=RiskEvent.CRISIS_REFERRAL,
                        payload={"crisis_level": "L3", "risk_level": 1.0,
                                 "correlation_id": _m192_cid,
                                 "summary": f"对话入口检测到危机表达: {_hit}",
                                 "source": "dialogue_crisis_guard",
                                 "content": text[:200]},
                        priority=9,
                        layer="L0",
                    ))
                except Exception as _pe:
                    silent_exc(_pe, where="functions.chat.chat_service._m169_crisis_guard emit", level="debug")
            return True
        except Exception as _e:
            silent_exc(_e, where="functions.chat.chat_service._m169_crisis_guard", level="debug")
            return False

    def _new_correlation_id(self) -> str:
        """★432刀4：为**一轮用户输入**生成 correlation_id（`dlg:<seq>:<ms>`）。

        为什么生成点放在入口而不是皮层：
          `PulseCortex._on_chat_message` 原本自己造 `ctx:<n>:<ms>`，但入口 payload
          没带 cid ⇒ 发 QICA 的分类请求靠自造 id、QICA 回传却给空串 ⇒
          `_pending_messages.pop("")` 恒 None ⇒ `no_pending_match` ⇒
          `dialogue_process_trace.begin()` 一次都不会被调到。
          换句话说：cid **有**生成点，但生成在断链的下游，白生成。

        格式与皮层平行（`dlg` / `ctx` 一比就知道是谁造的）；皮层收到非空 cid
        时直接沿用，不再自造 —— 保证一轮对话全链只有一个 id。

        seq 用 `_thinking_lock` 保护：本方法可能被 Web/企业微信/控制台多路并发调用，
        计数器读改写不是原子操作。
        """
        with self._thinking_lock:
            self._dlg_seq = int(getattr(self, "_dlg_seq", 0)) + 1
            _seq = self._dlg_seq
        return f"dlg:{_seq}:{int(time.time() * 1000)}"

    def _send_chat_message(self, text: str, original_input: str, is_complex: bool = False,
                           code_blocks: list | None = None, file_paths: list | None = None,
                           is_synthetic: bool = False, correlation_id: str = "",
                           user_name: str | None = None, actor_role: str = "owner",
                           is_test: bool = False, session_id: str = ""):
        """
        发射聊天消息脉冲（完全非阻塞，不等待回复）。
        """
        if not self.info_field or not self.pulse_core:
            _m188_safe_print("💭 曈曈: 系统正在初始化，请稍候...")
            return

        # ★432刀4：入口生成 correlation_id —— 这是一轮对话的唯一身份证，
        #   必须在**发出去之前**定下来。此前这里没有 cid，皮层只好在更下游自造，
        #   而 QICA 回传的是空串 ⇒ `_pending_messages.pop("")` 恒 None ⇒ 落盘永不发生。
        # ★493.467 A192-1：调用方（_process_message）已定下本轮 cid 时直接沿用。
        _cid = str(correlation_id or "").strip() or self._new_correlation_id()
        _m49482_payload = {
            "content": text,
            "original_input": original_input,
            "user_name": (
                m49482_console_message_user(None, "", False)
                if (not m49482_flag("M49482_MESSAGE_IDENTITY_CONTEXT")
                    and m49482_flag("M49482_TEST_PRESENCE_ISOLATED")
                    and m49482_is_test_identity(self._current_user_name))
                else self._current_user_name),
            "is_complex": is_complex,
            # ★487-3：合成流量标记（acc 测试桩置 True，统计时排除；真实用户消息为 False）
            "is_synthetic": is_synthetic,
            "code_blocks": code_blocks or [],
            "file_paths": file_paths or [],
            # ★432刀4：把 cid 塞进入口 payload —— 下游（QICA 分类 → 皮层 →
            #   dialogue_process_trace）全靠它串起来，缺这一行整条记录链就是断的。
            "correlation_id": _cid,
        }
        # ★493.483 A203-P0 S-03：开关开时消息级身份优先，不沿用全局可能残留的测试名
        if m49482_flag("M49482_MESSAGE_IDENTITY_CONTEXT"):
            _m49482_msg_user = m49482_console_message_user(
                user_name, self._current_user_name, is_test)
            _m49482_payload.update({
                "user_name": _m49482_msg_user,
                "actor_role": str(actor_role or "owner"),
                "is_test": bool(is_test),
                "session_id": str(session_id or ("test" if is_test else "console")),
            })

        chat_pulse = self.pulse_core.emit(
            source_organ="对话模块",
            event_type=ChatEvent.MESSAGE,
            payload=_m49482_payload,
            priority=5,
            layer="L1"
        )
        self.info_field.publish(chat_pulse)

        # ★487-3：对话链埋点 —— chat.message 出口（cid 串联第 1 跳）。
        #   开关关 ⇒ record() 直接 no-op（不打埋点）。失败静默，不污染对话链路。
        try:
            from nucleus import dialog_latency_trace as _dlt
            _dlt.record(_cid, "chat_message", "L1", "chat_service", "emit",
                        is_synthetic=is_synthetic)
        except Exception as _e:
            from nucleus._silent_except import silent_exc
            silent_exc(_e, where="chat_service._send_chat_message:dialog_trace",
                       level="debug")

        with self._thinking_lock:
            task_id = chat_pulse["pulse_id"]
            self._thinking_tasks[task_id] = {
                "question": text,
                "timestamp": time.time(),
                "is_complex": is_complex
            }
    # ========== 短期记忆 ==========

    def _remember(self, speaker: str, content: str, user_name: str | None = None):
        """记住对话内容 —— 按当前用户分区存储"""
        if (user_name is None
                and m49482_flag("M49482_TEST_PRESENCE_ISOLATED")
                and m49482_is_test_identity(self._current_user_name)):
            user_name = m49482_console_message_user(None, "", False)
        user = user_name or self._current_user_name or "访客"
        if user not in self._short_term_memory:
            self._short_term_memory[user] = deque(maxlen=self._max_memory_per_user)

        self._short_term_memory[user].append({
            "speaker": speaker,
            "content": content[:200],
            "timestamp": time.time()
        })

    def _get_recent_context(self, n: int = 5) -> str:
        """获取当前用户最近n条对话作为上下文 —— 不跨用户泄露

        ★v30.0 P2说明：此方法当前无调用方（对话上下文关联已由「内在世界」的
        get_conversation_memory 负责），保留作为短期记忆的对外查询接口，供后续
        Web 对话窗口或主动发起能力按需接入，避免未来重复实现。
        """
        user = self._current_user_name or "访客"
        user_memory = self._short_term_memory.get(user, deque())
        recent = list(user_memory)[-n:]
        context_parts = []
        for item in recent:
            speaker_name = "小林" if item["speaker"] == "user" else "曈曈"
            context_parts.append(f"{speaker_name}: {item['content']}")
        return "\n".join(context_parts)

    # ========== 代码执行 ==========

    def _m49466_local_interactive(self) -> bool:
        """★493.466 A189-1：仅本地 TTY 交互式会话可走人工确认（无 TTY/Web/企微=否）。"""
        try:
            return bool(sys.stdin is not None and sys.stdin.isatty())
        except Exception as _e_it:
            silent_exc(_e_it, "chat_service.m49466.stdin_isatty", level="debug")
            return False

    def _m49466_try_local_code_execute(self, code_blocks: list) -> list:
        """★493.466 A189-1：显式“执行代码”命令的本地人工确认执行入口。"""
        out = []
        if not self._m49466_local_interactive():
            for _b in (code_blocks or []):
                if isinstance(_b, dict):
                    self._log(LogLevel.WARNING,
                              f"[A189][执行准入] 拒绝 reason=non_interactive_or_no_tty "
                              f"source=chat_service language={_b.get('language', '')} "
                              f"code_len={len(str(_b.get('code') or ''))}")
            return out
        for _b in (code_blocks or []):
            if not isinstance(_b, dict):
                continue
            _code = str(_b.get("code") or "")
            _lang = str(_b.get("language") or "python")
            try:
                _ans = input(f"[A189] 是否执行 {_lang} 代码（{len(_code)}字）？输入 YES 确认: ")
            except (EOFError, OSError, ValueError) as _e_in:
                silent_exc(_e_in, "chat_service.m49466.confirm_input", level="debug")
                self._log(LogLevel.WARNING,
                          f"[A189][执行准入] 拒绝 reason=confirmation_input_failed "
                          f"source=chat_service language={_lang} code_len={len(_code)}")
                continue
            if str(_ans or "").strip() != "YES":
                self._log(LogLevel.WARNING,
                          f"[A189][执行准入] 拒绝 reason=not_confirmed "
                          f"source=chat_service language={_lang} code_len={len(_code)}")
                continue
            try:
                from nucleus.security.execution_confirmation import (
                    issue_local_confirmation as _a189_issue,
                )
                _tok = _a189_issue(_code, channel="local_cli", interactive=True)
            except Exception as _e_iss:
                silent_exc(_e_iss, "chat_service.m49466.issue_token", level="debug")
                _tok = None
            if not isinstance(_tok, str) or not _tok:
                self._log(LogLevel.WARNING,
                          f"[A189][执行准入] 拒绝 reason=issue_failed "
                          f"source=chat_service language={_lang} code_len={len(_code)}")
                continue
            out.append(self._send_code_execute(_code, _lang, confirm_token=_tok))
        return out

    def _send_code_execute(self, code: str, language: str, *, confirm_token: str = ""):
        """★493.466 A189-1：必须带有效一次性确认令牌；缺/无效令牌不发 EXECUTE。"""
        if not self.info_field or not self.pulse_core:
            return False
        try:
            from nucleus.security.execution_confirmation import (
                validate_confirmation as _a189_v,
            )
            _ok, _why = _a189_v(confirm_token, code, consume=False)
        except Exception as _e_v:
            silent_exc(_e_v, "chat_service.m49466.validate_token", level="debug")
            _ok, _why = False, "gate_error"
        if not _ok:
            self._log(LogLevel.WARNING,
                      f"[A189][执行准入] 拒绝 reason={_why} source=chat_service "
                      f"language={language} code_len={len(str(code or ''))}")
            return False
        exec_pulse = self.pulse_core.emit(
            source_organ="对话模块",
            event_type=MotorEvent.EXECUTE,
            payload={
                "code": code,
                "language": language,
                "user_name": self._current_user_name,
                "task_id": f"chat_{int(time.time())}",
                "source": "chat_service",
                "confirm_token": confirm_token,
            },
            priority=5,
            layer="L1"
        )
        self.info_field.publish(exec_pulse)
        _m188_safe_print("⚡ 代码已提交执行...")
        return True

    # ========== 输入解析 ==========

    def _parse_mixed_input(self, user_input: str) -> dict[str, Any]:
        result = {
            "text": user_input,
            "code_blocks": [],
            "file_paths": [],
        }

        import re
        # 0. 识别单行代码指令："执行代码 xxx"
        single_line_code = re.match(r'^执行代码\s+(.+)', user_input.strip(), re.DOTALL)
        if single_line_code:
            code_content = single_line_code.group(1).strip()
            result["code_blocks"].append({
                "language": "python",
                "code": code_content,
            })
            result["text"] = user_input  # 保留原文给内在世界
            return result
        # 1. 提取代码块（```语言\n代码\n```）
        code_pattern = r'```(\w*)\n(.*?)```'
        matches = re.findall(code_pattern, user_input, re.DOTALL)

        for lang, code in matches:
            result["code_blocks"].append({
                "language": lang or "python",
                "code": code.strip(),
            })

        # 如果有代码块，将文本中的代码块替换为占位符
        if result["code_blocks"]:
            text_with_placeholders = re.sub(code_pattern, '【代码片段】', user_input, flags=re.DOTALL)
            result["text"] = text_with_placeholders.strip()

        # 2. 提取文件路径（支持中文文件名和常见扩展名）
        file_exts = r'(jpg|jpeg|png|gif|bmp|webp|txt|pdf|md|py)'
        # 匹配：至少一个中文字符或字母数字 + 点 + 扩展名
        file_pattern = r'([\u4e00-\u9fff\w\-\\/]+\.' + file_exts + r')'
        file_matches = re.findall(file_pattern, user_input, re.IGNORECASE)
        # 去重
        seen = set()
        for match in file_matches:
            file_path = match[0]
            if file_path not in seen:
                result["file_paths"].append(file_path)
                seen.add(file_path)

        return result
    def _is_simple_question(self, text: str) -> bool:
        """判断是否是简单问题（规则推理能直接命中）"""
        simple_patterns = [
            "你是谁", "你叫什么", "你的名字", "你的身份",
            "你好", "嗨", "hello", "hi",
            "晚安", "早安", "再见",
            "你的父亲", "你的哥哥", "你的使命",
            "路灯是谁", "小林是谁", "曈曈是谁",
            "我是谁", "我的身份", "我的名字",
        ]

        text_lower = text.lower().strip()

        if len(text_lower) <= 3:
            return True

        return any(pattern in text_lower for pattern in simple_patterns)
    def _reset_silence_timer(self):
        """用户有交互，取消旧的计时器并重置沉默次数"""
        if self._silence_timer:
            self._silence_timer.cancel()
        # 用户有交互，重置沉默次数
        self._silence_level = 0
        self._silence_timer = threading.Timer(self._silence_intervals[0], self._on_silence_timeout)
        self._silence_timer.daemon = True
        self._silence_timer.start()

    def _on_silence_timeout(self):
        """用户沉默超时，发射脉冲通知主动交互器官"""
        if not self._running:
            return
        if not self.info_field or not self.pulse_core:
            return

        # GIL-dependent atomic increment (safe on CPython 3.11/3.12, review before free-threaded migration)
        self._silence_level += 1

        chat_pulse = self.pulse_core.emit(
            source_organ="对话模块",
            event_type=ChatEvent.SILENCE_TIMEOUT,
            payload={
                "user_name": self._current_user_name,
                "silence_seconds": self._silence_intervals[min(self._silence_level - 1, 4)],
                "silence_level": self._silence_level,
                "is_last": self._silence_level >= 5,
            },
            priority=5,
            layer="L1"
        )
        self.info_field.publish(chat_pulse)

        # 如果还没到5次，启动下一级计时器
        if self._silence_level < 5:
            next_interval = self._silence_intervals[self._silence_level]  # silence_level 已经+1了，所以这里用当前索引
            self._silence_timer = threading.Timer(next_interval, self._on_silence_timeout)
            self._silence_timer.daemon = True
            self._silence_timer.start()
# 自测
if __name__ == "__main__":
    print("=== ChatService v9.5 异步双向版自测 ===")
    print("此模块需要框架注入才能运行")
    print("请通过 main.py 启动框架后自动加载")
    print("=== 自测完成 ===")
