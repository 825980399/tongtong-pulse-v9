# -*- coding: utf-8 -*-
"""
wecom_chat_bridge.py —— 企业微信聊天桥

版本: v10 PulseNet
设计: 路灯、小林、星轨
日期: 2026年9月11日

职责: 企业微信聊天接口桥接
机制: 基于WeComChatBridge类实现，包含10个核心方法
定位: 外部接口层
"""
import asyncio
import os
import threading
import time
import uuid

try:  # ★373刀6（票 T-372-U-import-aibot-1）：缺包 ⇒ 本通道静默禁用，不炸启动
    #   175刀4 已把 aibot 从 requirements 移除（pip 上无此包，由部署环境单独提供），
    #   保护原先只写在 main.py 调用方；门禁 `check_requirements_declared_imports`
    #   看的是 **import 点本身**，两处都不满足 ⇒ 本批把降级下沉到 import 点。
    from aibot import WSClient
    from aibot.types import WSClientOptions
    _AIBOT_IMPORT_ERROR = None
except ImportError as _e_aibot:  # 未安装 / 装坏 —— 企业微信长连接通道整体禁用
    WSClient = None  # type: ignore[assignment,misc]
    WSClientOptions = None  # type: ignore[assignment,misc]
    _AIBOT_IMPORT_ERROR = _e_aibot
    # 就地取日志器：模块级 `_logger` 要等下面那批 nucleus import 走完才建好，
    # 而本 handler 只在缺包时执行一次 —— 就地 import 是唯一不破坏 import 顺序的写法。
    # 一条 WARNING 即可定位「企微通道为何没起来」，不必等调用方报错才发现。
    from nucleus.logger import get_module_logger as _get_module_logger

    _get_module_logger("wecom_chat_bridge").warning(
        "[373刀6] aibot SDK 不可用 ⇒ 企业微信长连接通道禁用（不阻断启动）: %s: %s"
        "｜恢复方式：按 175刀4 既有部署方式装回 aibot",
        type(_AIBOT_IMPORT_ERROR).__name__, _AIBOT_IMPORT_ERROR)

from nucleus._silent_except import silent_exc
from nucleus.aibot_logger import get_aibot_logger  # ★v9.5压制AiBotSDK心跳DEBUG日志
from nucleus.const import EyeEvent, LogLevel, MotorEvent
from nucleus.logger import get_module_logger
from nucleus.logging.SilentLogMixin import SilentLogMixin  # ★P0-1: 幽灵_log兜底

_logger = get_module_logger("wecom_chat_bridge")


class WeComChatBridge(SilentLogMixin):
    """企业微信对话桥接器"""

    # ★v23.0：userid → 框架内用户名映射
    USERID_MAP = {  # noqa: RUF012  # 只读常量/注册表：类级共享，经确认不被原地修改
        # ★T-101d：不内置任何实际 userid，需显式配置（环境变量 / config_override.json）
    }
    # ★493.389 刀2(A152)：重连/健康检查参数（类级可测替换，不改 config 生效开关）
    CONNECT_BACKOFF_BASE = 2.0
    CONNECT_BACKOFF_MAX = 60.0
    RECONNECT_TIMEOUT_SEC = 30.0
    HEALTH_POLL_SEC = 1.0
    # ★493.467 A192-2：企微 cid→用户 路由表（有界 + TTL，防无界增长/过期串台）
    ROUTE_TABLE_MAX = 1000
    ROUTE_TABLE_TTL_SEC = 3600.0

    def __init__(self, bot_id: str, secret: str,
                 info_field=None, pulse_core=None, framework=None,
                 admin_userid: str = ""):
        self._bot_id = bot_id
        self._secret = secret
        self._info_field = info_field
        self._pulse_core = pulse_core
        self._framework = framework
        self._admin_userid = admin_userid  # ★v23.0新增：通知接收者的userid

        self._client: WSClient | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._running = False
        self._stop_event = threading.Event()
        self._last_connected_ts = 0.0
        self._disconnected = False
        self._disconnected_at = 0.0
        self._m152_unhealthy = False
        self._health_timer = None

        # 回复监听器ID（用于退出时注销）
        self._reply_listener_id = None
        # ★493.467 A192-2：cid → {userid, user_name, ts} 有界路由表
        #   （_last_reply_target 仅保留兼容，不参与回复路由）
        self._last_reply_target = {}
        self._m49467_routes = {}
        self._m49467_routes_lock = threading.Lock()

    # ========== 生命周期 ==========

    def start(self):
        """启动后台线程，建立长连接"""
        if _AIBOT_IMPORT_ERROR is not None:
            # ★373刀6：缺包时**不留半启动态**——不起线程、不注册回复监听、
            #   `_running` 保持 False（否则 stop() 会对着不存在的 loop 空转）。
            _logger.warning(
                "[373刀6] aibot SDK 不可用 ⇒ start() 直接返回，通道保持禁用"
                "（未起线程 / 未注册回复监听）: %s: %s",
                type(_AIBOT_IMPORT_ERROR).__name__, _AIBOT_IMPORT_ERROR)
            return
        if self._running:
            return
        self._running = True
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_async_loop, daemon=True)
        self._thread.start()

        # 注册框架回复监听
        if self._info_field:
            self._reply_listener_id = self._info_field.register_condition(
                organ_name="企业微信桥接器-回复监听",
                event_types=["mouth.reply"],
                handler=self._on_framework_reply,
            )
        _logger.info("对话桥接器已启动")

    def stop(self):
        """停止服务（★493.389 A152：唤醒退避等待 + 有界 join，线程及时退出）"""
        self._running = False
        try:
            self._stop_event.set()
        except Exception as _e_stop_ev:
            silent_exc(_e_stop_ev, "wecom.stop.stop_event", level="debug")
        if self._reply_listener_id and self._info_field:
            try:
                self._info_field.unregister_condition(self._reply_listener_id)
            except Exception as e:
                silent_exc(e, where="nucleus.wecom_chat_bridge::stop L83", level="debug")
            self._reply_listener_id = None
        # ★LEAK-3修复: 先异步断开 WSClient 连接（disconnect 为异步方法，须 await），
        #   再停止事件循环，避免 WebSocket 连接泄漏（CLOSE_WAIT）
        if self._loop:
            try:
                self._loop.call_soon_threadsafe(
                    lambda: asyncio.ensure_future(self._async_shutdown())
                )
            except Exception as e:
                silent_exc(e, where="nucleus.wecom_chat_bridge::stop L93", level="debug")
        _th = self._thread
        if _th is not None and _th.is_alive() and _th is not threading.current_thread():
            try:
                _th.join(timeout=2.0)
            except Exception as _e_stop_j:
                silent_exc(_e_stop_j, "wecom.stop.join", level="debug")
            if not _th.is_alive():
                self._thread = None

    async def _async_shutdown(self):
        """异步关闭：断开 WSClient 连接并停止事件循环"""
        try:
            if self._client is not None:
                await self._client.disconnect()
        except Exception as e:
            _logger.warning(f"断开连接异常: {e}")
        finally:
            self._client = None
            if self._loop is not None:
                self._loop.stop()

    def send_notification(self, title: str, content: str):
        """
        ★v23.0新增：发送通知（复用对话长连接，不建立新连接）。
        
        Args:
            title: 通知标题
            content: 通知内容
        """
        msg = f"**[{title}]**\n{content}"
        if self._loop:
            try:
                self._loop.call_soon_threadsafe(
                    self._push_reply, self._admin_userid, msg
                )
            except Exception as e:
                self._log(LogLevel.DEBUG, f"外部依赖异常已忽略: {type(e).__name__}: {e}")
    # ========== 事件循环 ==========

    def _run_async_loop(self):
        """独立线程事件循环（★493.389 A152：建连失败退避重试、不 run_forever 空等；断线未恢复有界重建）。"""
        _reconnect_count = 0
        while self._running:
            self._loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self._loop)
            self._m152_unhealthy = False
            _need_backoff = False
            _backoff = 0.0
            try:
                self._loop.run_until_complete(self._async_connect())
                if self._client is None:
                    raise RuntimeError("建连流程结束但客户端为空")
                _reconnect_count = 0
                self._last_connected_ts = time.time()
                self._disconnected = False
                self._disconnected_at = 0.0
                _logger.info("长连接已建立，开始监听消息")
                self._m152_schedule_health()
                self._loop.run_forever()
                if self._running and self._m152_unhealthy:
                    _reconnect_count += 1
                    _backoff = min(self.CONNECT_BACKOFF_BASE * (2 ** (_reconnect_count - 1)),
                                   self.CONNECT_BACKOFF_MAX)
                    _logger.warning(
                        "企业微信连接断开后重连超时未恢复(第%d次)，重建连接；%.2fs 后重试",
                        _reconnect_count, _backoff)
                    _need_backoff = True
            except Exception as e:
                _reconnect_count += 1
                _backoff = min(self.CONNECT_BACKOFF_BASE * (2 ** (_reconnect_count - 1)),
                               self.CONNECT_BACKOFF_MAX)
                _logger.warning(
                    "企业微信连接失败(第%d次): %s；%.2fs 后重连",
                    _reconnect_count, e, _backoff)
                _need_backoff = True
            finally:
                _client_old = self._client
                self._client = None
                self._health_timer = None
                if _client_old is not None and self._loop is not None:
                    try:
                        self._loop.run_until_complete(
                            asyncio.wait_for(_client_old.disconnect(), timeout=1.0))
                    except Exception as _e_dis:
                        silent_exc(_e_dis, "wecom.run_loop.disconnect", level="debug")
                try:
                    self._loop.close()
                except Exception as e:
                    self._log(LogLevel.WARNING, f"异常已忽略（需关注）: {type(e).__name__}: {e}")
            if _need_backoff and self._running:
                self._stop_event.wait(max(0.0, _backoff))

    def _m152_schedule_health(self):
        try:
            if self._loop is not None and self._running and self._client is not None:
                self._health_timer = self._loop.call_later(
                    max(0.01, float(self.HEALTH_POLL_SEC)), self._m152_health_check)
        except Exception as _e_hs:
            silent_exc(_e_hs, "wecom.m152.schedule_health", level="debug")

    def _m152_health_check(self):
        """★493.389 A152：断线后 SDK 重连超时无 connected ⇒ 标脏并停 loop 由外层重建。"""
        try:
            if not self._running or self._client is None or self._loop is None:
                return
            if (self._disconnected and self._disconnected_at > 0
                    and time.time() - self._disconnected_at >= float(self.RECONNECT_TIMEOUT_SEC)):
                self._m152_unhealthy = True
                _logger.warning(
                    "企业微信长连接断开 %.1fs 未恢复(connected 未到) ⇒ 关闭旧客户端并重建",
                    time.time() - self._disconnected_at)
                try:
                    self._loop.stop()
                except Exception as _e_ls:
                    silent_exc(_e_ls, "wecom.m152.loop_stop", level="debug")
                return
            self._m152_schedule_health()
        except Exception as _e_hc:
            silent_exc(_e_hc, "wecom.m152.health_check", level="debug")

    async def _async_connect(self):
        """异步建立连接并注册消息事件（★493.389 A152：失败向上抛，让主循环走退避重试）。"""
        if WSClientOptions is None or WSClient is None:
            # ★373刀6：缺包直接调用保持 no-op（不抛）
            _logger.warning("[373刀6] aibot SDK 不可用 ⇒ 跳过建连（通道禁用）")
            return
        try:
            options = WSClientOptions(
                bot_id=self._bot_id,
                secret=self._secret,
                logger=get_aibot_logger(),
            )
            self._client = WSClient(options)
            self._client.on("message", self._on_wecom_message)
            try:
                self._client.on("connected", self._on_ws_connected)
                self._client.on("disconnected", self._on_ws_disconnected)
                self._client.on("reconnecting", self._on_ws_reconnecting)
            except Exception:
                _logger.debug("连接状态事件注册失败(旧版SDK可能不支持)，忽略")
            await self._client.connect()
            self._last_connected_ts = time.time()
            self._disconnected = False
            self._disconnected_at = 0.0
            _logger.info("长连接已建立")
        except Exception as e:
            _logger.error(f"连接失败: {e}")
            self._client = None
            raise RuntimeError(f"企业微信建连失败: {e}") from e

    # ========== 企业微信连接状态回调（P2-2 + ★493.389 A152 恢复兜底） ==========

    def _on_ws_connected(self, *_args):
        """WebSocket 连接建立（初次或重连成功）。"""
        _was_down = bool(self._disconnected or self._disconnected_at)
        self._disconnected = False
        self._disconnected_at = 0.0
        self._last_connected_ts = time.time()
        if _was_down:
            _logger.info("企业微信长连接已恢复(connected)")
        else:
            _logger.info("企业微信长连接已建立(connected)")

    def _on_ws_disconnected(self, reason: str = "", *_args):
        """WebSocket 连接断开，记录原因并开始未恢复计时。"""
        self._disconnected = True
        self._disconnected_at = time.time()
        _logger.warning(f"企业微信长连接断开: {reason or '未知原因'}")

    def _on_ws_reconnecting(self, attempt: int = 0, *_args):
        """正在重连（SDK 内部指数退避），记录第 N 次尝试。"""
        _logger.info(f"企业微信正在重连(第{attempt}次)")

    # ========== 企业微信消息处理 ==========

    def _on_wecom_message(self, frame: dict):
        """收到企业微信消息（在事件循环线程中）"""
        try:
            body = frame.get("body", {})
            msgtype = body.get("msgtype", "")
            userid = body.get("from", {}).get("userid", "")
            user_name = self.USERID_MAP.get(userid, userid or "访客")

            if msgtype == "text":
                text_content = body.get("text", {}).get("content", "")
                # ★立即确认收到
                self._quick_ack(frame, f"我收到了，正在思考「{text_content[:20]}...」")
                # ★异步发送到框架
                self._send_to_framework(text_content, user_name, userid)
            elif msgtype == "image":
                # ★图片消息：下载解密后交给视觉皮层OCR
                self._quick_ack(frame, "我收到了图片，正在识别...")
                asyncio.ensure_future(self._handle_image_message(body, userid, user_name))
            elif msgtype == "file":
                # ★文件消息：下载解密后交给框架处理
                self._quick_ack(frame, "我收到了文件，正在处理...")
                asyncio.ensure_future(self._handle_file_message(body, userid, user_name))
            elif msgtype == "voice":
                # 语音消息：文档说已转为文字
                text_content = body.get("voice", {}).get("content", "")
                if text_content:
                    self._quick_ack(frame, f"我收到了，正在思考「{text_content[:20]}...」")
                    self._send_to_framework(text_content, user_name, userid)
                else:
                    self._quick_ack(frame, "我收到了语音，但没听清内容。")
            else:
                self._quick_ack(frame, "这条消息我还不会处理，试试发文字给我。")

        except Exception as e:
            _logger.error(f"消息处理异常: {e}")
    async def _handle_image_message(self, body: dict, userid: str, user_name: str):
        """★v23.0新增：处理图片消息——下载解密后交给视觉皮层OCR"""
        try:
            # ★v23.0修复：设置回复目标
            self._last_reply_target = {"userid": userid, "user_name": user_name}

            image_info = body.get("image", {})
            url = image_info.get("url", "")
            aes_key = image_info.get("aeskey", "")
            if not url:
                return

            # 下载解密
            file_data, filename = await self._client.download_file(url, aes_key)
            if not file_data:
                return

            # 保存到临时目录
            upload_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "uploads")
            os.makedirs(upload_dir, exist_ok=True)
            # ★v25.0安全修复(P0-6): 净化外部可控文件名，防止路径穿越写出上传目录
            _base = os.path.basename(filename or "file")
            _base = _base.replace(os.sep, "_").replace("/", "_")
            safe_name = f"wecom_{int(time.time())}_{_base}"
            file_path = os.path.join(upload_dir, safe_name)
            if not os.path.realpath(file_path).startswith(os.path.realpath(upload_dir)):
                _logger.warning(f"非法上传文件名被拒绝: {filename}")
                return
            with open(file_path, 'wb') as f:
                f.write(file_data)

            # 发射视觉查询脉冲给视觉皮层做OCR
            if self._info_field and self._pulse_core:
                pulse = self._pulse_core.emit(
                    source_organ="企业微信",
                    event_type=EyeEvent.VISUAL_QUERY,
                    payload={
                        "file_path": file_path,
                        "user_name": user_name,
                        "task_type": "ocr",
                    },
                    priority=7,
                    layer="L1",
                )
                self._info_field.publish(pulse)
        except Exception as e:
            _logger.error(f"图片处理异常: {e}")

    async def _handle_file_message(self, body: dict, userid: str, user_name: str):
        """★v23.0新增：处理文件消息——下载解密后根据类型路由"""
        try:
            # ★v23.0修复：设置回复目标，这样框架处理完的回复能推回企业微信
            self._last_reply_target = {"userid": userid, "user_name": user_name}

            file_info = body.get("file", {})
            url = file_info.get("url", "")
            aes_key = file_info.get("aeskey", "")
            if not url:
                return

            # 下载解密
            file_data, filename = await self._client.download_file(url, aes_key)
            if not file_data:
                return

            # 保存到临时目录
            upload_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "uploads")
            os.makedirs(upload_dir, exist_ok=True)
            # ★v25.0安全修复(P0-6): 净化外部可控文件名，防止路径穿越写出上传目录
            _base = os.path.basename(filename or "file")
            _base = _base.replace(os.sep, "_").replace("/", "_")
            safe_name = f"wecom_file_{int(time.time())}_{_base}"
            file_path = os.path.join(upload_dir, safe_name)
            if not os.path.realpath(file_path).startswith(os.path.realpath(upload_dir)):
                _logger.warning(f"非法上传文件名被拒绝: {filename}")
                return
            with open(file_path, 'wb') as f:
                f.write(file_data)

            # ★v23.0修复：根据文件扩展名路由
            _ext = os.path.splitext(filename)[1].lower() if filename else ""

            if _ext in ('.jpg', '.jpeg', '.png', '.gif', '.bmp', '.webp', '.tiff'):
                # 图片 → 视觉皮层OCR
                _event_type = EyeEvent.VISUAL_QUERY
                _pulse_payload = {
                    "file_path": file_path,
                    "user_name": user_name,
                    "task_type": "ocr",
                }
            elif _ext == '.pdf':
                # PDF → 视觉皮层PDF提取
                _event_type = EyeEvent.VISUAL_QUERY
                _pulse_payload = {
                    "file_path": file_path,
                    "user_name": user_name,
                    "task_type": "pdf",
                }
            else:
                # 其他文件 → 文件消化器
                _event_type = MotorEvent.FILE_DIGEST
                _pulse_payload = {
                    "file_path": file_path,
                    "user_name": user_name,
                }

            if self._info_field and self._pulse_core:
                pulse = self._pulse_core.emit(
                    source_organ="企业微信",
                    event_type=_event_type,
                    payload=_pulse_payload,
                    priority=7,
                    layer="L1",
                )
                self._info_field.publish(pulse)
        except Exception as e:
            _logger.error(f"文件处理异常: {e}")
    def _quick_ack(self, frame: dict, content: str):
        """立即确认收到（markdown格式，带chat_type）"""
        if not self._client:
            return
        try:
            userid = frame.get("body", {}).get("from", {}).get("userid", "")
            if not userid:
                return
            asyncio.ensure_future(
                self._async_send_message(userid, f"💭 {content}")
            )
        except Exception as e:
            self._log(LogLevel.WARNING, f"异常已忽略（需关注）: {type(e).__name__}: {e}")

    # ========== ★493.467 A192-2：会话 cid 路由表 ==========

    def _m49467_prune_routes_locked(self, now: float) -> None:
        """清理过期路由并压到上限（调用方须持 _m49467_routes_lock）。"""
        _table = self._m49467_routes
        _ttl = float(self.ROUTE_TABLE_TTL_SEC)
        _expired = [
            _k for _k, _v in list(_table.items())
            if now - float((_v or {}).get("ts", 0) or 0) > _ttl
        ]
        for _k in _expired:
            _table.pop(_k, None)
        _max = max(1, int(self.ROUTE_TABLE_MAX))
        while len(_table) > _max:
            _old = min(_table.items(),
                       key=lambda kv: float((kv[1] or {}).get("ts", 0) or 0))[0]
            _table.pop(_old, None)

    def _m49467_register_route(self, cid: str, userid: str, user_name: str,
                               now: float | None = None) -> str:
        """登记一条企微 cid→用户路由，返回规范化 cid。"""
        _cid = str(cid or "").strip()
        if not _cid:
            return ""
        _now = time.time() if now is None else float(now)
        with self._m49467_routes_lock:
            self._m49467_prune_routes_locked(_now)
            self._m49467_routes[_cid] = {
                "userid": str(userid or ""),
                "user_name": str(user_name or ""),
                "ts": _now,
            }
            # 插入后再次裁剪，确保新增后仍不超过上限（否则会短暂/永久超 1 条）
            self._m49467_prune_routes_locked(_now)
        return _cid

    def _m49467_lookup_route(self, cid: str,
                             now: float | None = None) -> dict | None:
        """按 cid 查路由；未登记/已过期返回 None（绝不回退共享目标）。"""
        _cid = str(cid or "").strip()
        if not _cid:
            return None
        _now = time.time() if now is None else float(now)
        with self._m49467_routes_lock:
            _entry = self._m49467_routes.get(_cid)
            if not isinstance(_entry, dict):
                return None
            if _now - float(_entry.get("ts", 0) or 0) > float(self.ROUTE_TABLE_TTL_SEC):
                self._m49467_routes.pop(_cid, None)
                return None
            return dict(_entry)

    def _m49467_make_cid(self, userid: str) -> tuple:
        """生成唯一 (correlation_id, session_id)（wecom: 前缀，可读可追溯）。"""
        _cid = f"wecom:{int(time.time() * 1000)}:{uuid.uuid4().hex[:12]}"
        _sid = f"wecom:{str(userid or 'unknown')}"
        return _cid, _sid

    def _send_to_framework(self, content: str, user_name: str, userid: str):
        """将消息发射到框架的对话链路"""
        if not self._info_field or not self._pulse_core:
            return
        try:
            # ★493.467 A192-2：每条入站消息配唯一 cid + 企微 session_id，写路由表；
            #   _last_reply_target 仅保留兼容，不参与回复路由。
            _cid, _sid = self._m49467_make_cid(userid)
            self._m49467_register_route(_cid, userid, user_name)
            self._last_reply_target = {
                "userid": userid,
                "user_name": user_name,
            }
            chat_pulse = self._pulse_core.emit(
                source_organ="企业微信",
                event_type="chat.message",
                payload={
                    "content": content,
                    "original_input": content,
                    "user_name": user_name,
                    "is_complex": len(content) > 50,
                    "code_blocks": [],
                    "file_paths": [],
                    "correlation_id": _cid,
                    "session_id": _sid,
                    "message_id": _cid,
                    "source": "wecom",
                    "channel": "wecom",
                },
                priority=5,
                layer="L1",
            )
            self._info_field.publish(chat_pulse)
        except Exception as e:
            _logger.error(f"发射消息失败: {e}")

    # ========== 框架回复处理 ==========

    def _on_framework_reply(self, pulse: dict):
        """收到框架回复，只有命中企微路由表的 cid 才推送到对应企微用户。

        ★493.467 A192-2：未知 cid / 非企微来源（Web/内部）一律不推，
        不回退 `_last_reply_target`，多用户交错回复各回各人。
        """
        try:
            payload = pulse.get("payload", {}) if isinstance(pulse, dict) else {}
            content = payload.get("content", "")
            if not content:
                return
            _cid = str(payload.get("correlation_id") or "").strip()
            if not _cid:
                return
            _target = self._m49467_lookup_route(_cid)
            if not isinstance(_target, dict):
                return
            _sid = str(payload.get("session_id") or "").strip().lower()
            if _sid and not _sid.startswith("wecom:"):
                return
            _src = str(payload.get("source") or "").strip().lower()
            if _src.startswith("web"):
                return
            userid = str(_target.get("userid") or "")
            if not userid:
                return
            # 异步推送到企业微信
            if self._loop:
                self._loop.call_soon_threadsafe(
                    self._push_reply, userid, content
                )
        except Exception as e:
            self._log(LogLevel.WARNING, f"异常已忽略（需关注）: {type(e).__name__}: {e}")

    def _push_reply(self, userid: str, content: str):
        """在事件循环中推送回复"""
        try:
            if self._client and self._client.is_connected:
                asyncio.ensure_future(
                    self._async_send_message(userid, content)
                )
        except Exception as e:
            self._log(LogLevel.WARNING, f"异常已忽略（需关注）: {type(e).__name__}: {e}")

    async def _async_send_message(self, userid: str, content: str):
        """主动推送消息（markdown格式，带chat_type=1单聊）"""
        try:
            # ★v23.0修复：主动推送支持markdown，需要chat_type
            body = {
                "msgtype": "markdown",
                "chat_type": 1,  # 1=单聊
                "markdown": {"content": content},
            }
            await self._client.send_message(userid, body)
        except Exception as e:
            _logger.warning(f"推送失败: {e}")
