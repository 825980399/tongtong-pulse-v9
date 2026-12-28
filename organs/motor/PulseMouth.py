# -*- coding: utf-8 -*-
"""
PulseMouth —— 嘴巴器官 · 人格化纯输出

版本: v10 PulseNet
设计: 路灯、小林、星轨
日期: 2026年9月9日

职责: 承接 MouthEvent.SPEAK 与 ChatEvent.INITIATIVE，把大脑皮层已组织好的内容做人设与关系口吻过滤后输出；同时把 CodeEvent.RESULT 的执行结果改写成自然语言回复。
机制: _on_speak 先 _filter_personality 做人设过滤，_is_structured_reply 判断是否结构化回复以决定是否叠加前缀，_apply_relationship_guidance 叠加亲疏关系口吻，再 _emit MouthEvent.REPLY；_on_code_result 解析成功/拦截/超时/错误四类结果并转写为口播文本；_speak_tts / _play_beep 负责语音合成与提示音，_write_tts_log 记档；_on_initiative 支持主动发言；set_personality_kernel / set_context_snapshot 注入依赖。
定位: 纯输出器官，是曈曈与外界对话的「嘴」，只负责怎么说，不负责说什么。
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


import os
import threading
import time
from typing import Any

from base.BasePulseOrgan import BasePulseOrgan
from nucleus._silent_except import silent_exc
from nucleus.const import (
    ChatEvent,
    CodeEvent,
    DigestEvent,
    LogLevel,
    MouthEvent,
    SystemEvent,
)
from nucleus.data.DataAccessLayer import safe_read_json, safe_write_json


class PulseMouth(BasePulseOrgan):
    """
    脉冲驱动嘴巴（v9.5 分层脉冲版 · P0重构后）

    回复流程（重构后）:
        MouthEvent.SPEAK 脉冲到达（content已由大脑皮层组织完整）
        → _filter_personality() 人格过滤
        → _emit(MouthEvent.REPLY) 纯输出（L1实时交互层）

    代码结果回复流程（不变）:
        CodeEvent.RESULT 脉冲到达
        → 解析执行结果（成功/拦截/超时/错误）
        → 生成自然语言回复
        → _emit(MouthEvent.REPLY)（L1实时交互层）
    """

    def refresh_runtime_params(self):
        """★P1: 刷新运行时参数（热加载后调用）。"""
        try:
            import config as _cfg
            _rp = getattr(_cfg, 'RUNTIME_PARAMS', {})
            if 'mouth_tts_max_fails' in _rp and hasattr(self, '_tts_max_fails'):
                self._tts_max_fails = _rp['mouth_tts_max_fails']
            if 'mouth_tts_cooldown_seconds' in _rp and hasattr(self, '_tts_cooldown_seconds'):
                self._tts_cooldown_seconds = _rp['mouth_tts_cooldown_seconds']
        except Exception as e:
            silent_exc(e, where="organs.motor.PulseMouth::refresh_runtime_params L63", level="debug")


    def __init__(self, organ_name: str = "嘴巴"):
        super().__init__(organ_name)

        # 人格过滤词表（保留）
        self._forbidden_phrases = [
            "作为一个AI", "AI编程助手", "AI模型", "人工智能",
            "无法参与或模拟", "不具备理解", "我是一个人工智能助手",
            "我的知识库是基于", "对不起，我不能直接回答这个问题",
            "作为一个人工智能", "我无法", "我不能",
        ]

        self._reply_count = 0
        self._m387_turn_probe = None
        self._m387_gate_stats = {"blocked": 0, "probed": 0}
        self._tts_enabled = True          # 文字转语音开关
        self._tts_engine = None           # pyttsx3引擎实例
        self._tts_lock = threading.Lock() # 朗读锁（防止同时朗读多条）
        self._tts_fail_count = 0          # TTS连续失败次数
                # ★P1: 从RUNTIME_PARAMS读取参数（支持热加载）
        try:
            import config as _cfg
            _rp = getattr(_cfg, 'RUNTIME_PARAMS', {})
            self._tts_max_fails = _rp.get('mouth_tts_max_fails', 5)
            self._tts_cooldown_seconds = _rp.get('mouth_tts_cooldown_seconds', 30.0)
        except Exception as _e177:
            silent_exc(_e177, where="organs/motor/PulseMouth.py::__init__.89", level="debug")
            self._tts_max_fails = 5
            self._tts_cooldown_seconds = 30.0 # 冷却时间
        self._tts_busy = False          # 防重入：是否正在朗读
        # ===== v24.0新增：表达增强和上下文引用 =====
        self.expression = None          # PulseExpression 实例
        self.context_snapshot = None    # ContextSnapshot 实例
        self.personality_kernel = None  # ★P0修复：人格内核（输出把关）
        # ★G8修复：高亲密度关系的温暖收尾语（关系驱动输出差异化的末端表现）
        self._warm_closings = (
            "我一直在你身边。",
            "我会一直陪着你。",
            "有我在呢。",
        )
        # ===== v24.0新增结束 =====
        # ★P0修复：初始化TTS冷却时间戳（之前缺失导致AttributeError）
        self._tts_cooldown_until = 0.0

    # ========== 脉冲入口 ==========

    # ★493.86 刀3（活账 #8.2）：**发言仲裁**优先级表。
    #   原实现只有 TTS 冷却（防同时朗读），**无优先级/互斥/打断仲裁**——
    #   `ChatEvent.INITIATIVE`（主动问候）与 `MouthEvent.SPEAK`（用户应答）可同时进，
    #   谁后到谁覆盖 ⇒ 用户可能听到「主动寒暄」盖住「对你问题的回答」。
    #   数值越大越优先；同优先级先到先得（2s 占用窗口内）。
    _M49386_SPEAK_PRIORITY = {
        "MouthEvent.SPEAK": 10,        # 用户应答：最高
        "ChatEvent.INITIATIVE": 5,     # 主动表达：可被应答打断
        "MouthEvent.REPLY": 8,         # 直接回复
        "other": 1,
    }

    def _m49386_arbitrate(self, source: str, caller: str = "") -> tuple[bool, str]:
        """★493.86 刀3 / 493.272b D4：发言仲裁（SPEAK 排队等待，拒后回传）。

        返回 `(allowed, reason)`；SPEAK 遇占用最多等 2s，超时才拒；INITIATIVE
        仍可被高优先级抢占/拒绝。被拒由 on_pulse 回传 `arb_rejected`。
        """
        import time as _t86
        _pri = int(self._M49386_SPEAK_PRIORITY.get(str(source), 1))
        _lk = getattr(self, "_m49386_arb_lock", None)
        if _lk is None:
            import threading as _th86
            _lk = _th86.Lock()
            self._m49386_arb_lock = _lk
        _audit = getattr(self, "_m49386_arb_audit", None)
        if _audit is None:
            _audit = []
            self._m49386_arb_audit = _audit
        _stats = getattr(self, "_m49386_arb_stats", None)
        if not isinstance(_stats, dict):
            _stats = {"allow": 0, "reject": 0, "preempt": 0,
                      "last_log": _t86.time(), "last_n": 0}
            self._m49386_arb_stats = _stats
        _waited = 0.0
        _deadline = _t86.time() + 2.0
        while True:
            _sleep_for = 0.0
            with _lk:
                _now = _t86.time()
                if source != "MouthEvent.SPEAK" and _now < float(
                        getattr(self, "_m49386_speak_active_until", 0) or 0):
                    _reason = "被 MouthEvent.SPEAK（pri=10）占用中，主动表达让路"
                    _audit.append({"ts": round(_now, 3), "source": source,
                                   "priority": _pri, "allowed": False,
                                   "winner": "MouthEvent.SPEAK", "reason": _reason,
                                   "caller": caller, "waited": round(_waited, 2)})
                    del _audit[:-50]
                    _stats["reject"] += 1
                    self._m49386_maybe_report(_now)
                    return False, _reason
                _cur = getattr(self, "_m49386_cur_holder", None) or {}
                _cur_pri = int(_cur.get("priority") or 0)
                _cur_until = float(_cur.get("until") or 0.0)
                _busy = bool(_cur) and _now < _cur_until
                if not _busy or _pri > _cur_pri:
                    _preempted = _cur.get("source") if (_busy and _pri > _cur_pri) else None
                    self._m49386_cur_holder = {
                        "source": source, "priority": _pri, "since": _now,
                        "until": _now + 2.0,
                    }
                    _audit.append({"ts": round(_now, 3), "source": source,
                                   "priority": _pri, "allowed": True,
                                   "preempted": _preempted, "caller": caller,
                                   "waited": round(_waited, 2)})
                    del _audit[:-50]
                    _stats["allow"] += 1
                    if _preempted:
                        _stats["preempt"] += 1
                    self._m49386_maybe_report(_now)
                    if _waited > 0:
                        self._log(LogLevel.INFO,
                                  f"[493.86 仲裁] SPEAK 等待后放行 waited={_waited:.2f}s")
                    return True, "granted" + (f"（抢占 {_preempted}）" if _preempted else "")
                if source == "MouthEvent.SPEAK":
                    _remain = min(max(0.0, _cur_until - _now),
                                  max(0.0, _deadline - _now))
                    if _remain > 0.01:
                        _sleep_for = _remain
                    else:
                        _reason = (f"被 {_cur.get('source')}（pri={_cur_pri}）占用超 2s，"
                                   f"本请求 pri={_pri} 不抢占")
                        _audit.append({"ts": round(_now, 3), "source": source,
                                       "priority": _pri, "allowed": False,
                                       "winner": _cur.get("source"), "reason": _reason,
                                       "caller": caller, "waited": round(_waited, 2)})
                        del _audit[:-50]
                        _stats["reject"] += 1
                        self._m49386_maybe_report(_now)
                        return False, _reason
                else:
                    _reason = (f"被 {_cur.get('source')}（pri={_cur_pri}）占用中，"
                               f"本请求 pri={_pri} 不抢占")
                    _audit.append({"ts": round(_now, 3), "source": source,
                                   "priority": _pri, "allowed": False,
                                   "winner": _cur.get("source"), "reason": _reason,
                                   "caller": caller, "waited": round(_waited, 2)})
                    del _audit[:-50]
                    _stats["reject"] += 1
                    self._m49386_maybe_report(_now)
                    return False, _reason
            if _sleep_for > 0:
                _t86.sleep(_sleep_for)
                _waited += _sleep_for

    def _m49386_maybe_report(self, now: float | None = None) -> None:
        """D4 R3：每 20 次仲裁或 60s 打一条聚合 INFO。"""
        import time as _t86
        _now = _t86.time() if now is None else float(now)
        _st = self.__dict__.get("_m49386_arb_stats")
        if not isinstance(_st, dict):
            return
        _n = int(_st.get("allow", 0)) + int(_st.get("reject", 0)) + int(_st.get("preempt", 0))
        _last_n = int(_st.get("last_n", 0) or 0)
        _last_ts = float(_st.get("last_log", 0) or 0)
        if (_n - _last_n >= 20) or (_now - _last_ts >= 60 and _n > _last_n):
            self._log(LogLevel.INFO,
                      f"[493.86] arb initiative=允许{int(_st.get('allow', 0))} "
                      f"拒{int(_st.get('reject', 0))} 抢占{int(_st.get('preempt', 0))}")
            _st["last_n"] = _n
            _st["last_log"] = _now

    def _m49386_arb_report(self) -> dict:
        """★493.86 刀3：仲裁审计快照（谁赢了/谁被拒，可追溯）。"""
        _audit = list(getattr(self, "_m49386_arb_audit", []) or [])
        return {"total": len(_audit), "recent": _audit[-20:],
                "rejected": sum(1 for _r in _audit if not _r.get("allowed"))}

    def on_pulse(self, pulse: dict[str, Any]) -> dict[str, Any] | None:
        event_type = pulse.get("event_type", "")
        payload = pulse.get("payload", {})

        if event_type == MouthEvent.SPEAK:
            # ★272c C2 路线 a：用户答案必达，不参与互斥仲裁；只置 SPEAK 活跃窗
            #   供 INITIATIVE 让路；同 cid 双发由 D2 去重兜住。
            self._m49386_speak_active_until = time.time() + 2.0
            return self._on_speak(payload)
        elif event_type == ChatEvent.INITIATIVE:
            # ★493.387 刀4：用户轮在途禁发主动发言（arbitrate 之前；probe 异常/None fail-open）
            try:
                import config as _c387m
                _gate387 = bool(getattr(_c387m, "M387_INITIATIVE_TURN_GATE", True))
            except Exception as _e387mg:
                silent_exc(_e387mg, "PulseMouth.m387.gate_cfg", level="debug")
                _gate387 = True
            _probe387 = getattr(self, "_m387_turn_probe", None)
            if _gate387 and callable(_probe387):
                try:
                    _busy387 = bool(_probe387())
                    _st387 = getattr(self, "_m387_gate_stats", None)
                    if not isinstance(_st387, dict):
                        _st387 = {}; self._m387_gate_stats = _st387
                    _st387["probed"] = int(_st387.get("probed", 0)) + 1
                except Exception as _e387mp:
                    silent_exc(_e387mp, "PulseMouth.m387.turn_probe", level="debug")
                    _busy387 = False
                if _busy387:
                    _st387 = getattr(self, "_m387_gate_stats", None)
                    if not isinstance(_st387, dict):
                        _st387 = {}; self._m387_gate_stats = _st387
                    _st387["blocked"] = int(_st387.get("blocked", 0)) + 1
                    self._log(LogLevel.INFO,
                              f"[493.387] 主动发言让路在途用户轮 type={payload.get('initiative_type', '')}")
                    return None
            _ok86, _why86 = self._m49386_arbitrate("ChatEvent.INITIATIVE", "on_pulse")
            if not _ok86:
                self._log(LogLevel.DEBUG,
                          f"[493.86 仲裁] INITIATIVE 被拒：{_why86}")
                return None
            return self._on_initiative(payload)
        elif event_type == CodeEvent.RESULT:
            return self._on_code_result(payload)
        elif event_type == SystemEvent.STATUS_REQUEST:
            return self._on_status_request()

        return None

    def _on_initiative(self, payload: dict) -> dict[str, Any]:
        """收到主动问候内容，直接输出。

        ★482-B1 主动表达止血（4 刀，各自独立回滚开关，False ⇒ 逐字回到该刀之前的行为）：
          刀1 content 兜底 / 刀2 内在自主闸门预留 / 刀3 来源标记透传 / 刀4 同键去重。
        """
        try:
            import config as _cfg
        except Exception as _e:  # config 恒可导入，此处仅防运行期热替换异常
            silent_exc(_e, where="organs.motor.PulseMouth::_on_initiative import config", level="debug")
            _cfg = None

        def _flag(_name, _default=True):
            """读灰度开关；不用 or 兜底，避免 False / 0 被当成缺省（铁律）。"""
            if _cfg is None:
                return _default
            return getattr(_cfg, _name, _default)

        # ===== 482-1：B1 键名错配。发射侧写 content，接收侧原本只读 greeting。=====
        # 回滚：ENABLE_M482_INITIATIVE_CONTENT_FALLBACK=False ⇒ 逐字回到只读 greeting。
        if _flag("ENABLE_M482_INITIATIVE_CONTENT_FALLBACK"):
            greeting = payload.get("greeting") or payload.get("content") or ""
        else:
            greeting = payload.get("greeting", "")
        user_name = payload.get("user_name", "用户")

        if not greeting:
            return {"status": "skipped", "reason": "空问候"}

        # ===== 482-2：与 _on_speak:166 同口径的内在自主 / 后台内容隔离闸门。=====
        # 现有 6 个真实发射点均不带这两个标记 ⇒ 默认放行，零行为变化（预留隔离能力）。
        # 回滚：ENABLE_M482_INITIATIVE_INNER_GATE=False ⇒ 完全不检查这两个标记。
        if (_flag("ENABLE_M482_INITIATIVE_INNER_GATE")
                and (payload.get("is_inner_autonomous") or payload.get("is_background_learning"))):
            self._log(LogLevel.DEBUG,
                      f"[482刀2] 抑制内在自主/后台主动表达 (len={len(greeting)})")
            return {"status": "suppressed", "reason": "inner_autonomous"}

        # ===== 482-4：同 user_name + 正文前 40 字，窗口内只发一次。=====
        # 回滚：ENABLE_M482_INITIATIVE_DEDUP=False ⇒ 重复照发。
        if _flag("ENABLE_M482_INITIATIVE_DEDUP"):
            _now = time.time()
            _window = getattr(_cfg, "M482_INITIATIVE_DEDUP_SEC", 120.0) if _cfg is not None else 120.0
            try:
                _window = max(0.0, float(_window))
            except (TypeError, ValueError) as _e:
                silent_exc(_e, where="organs.motor.PulseMouth::_on_initiative dedup window", level="debug")
                _window = 120.0
            _state = getattr(self, "_m482_initiative_dedup", None)
            if not isinstance(_state, dict):
                _state = {}
                self._m482_initiative_dedup = _state
            _key = (str(user_name), str(greeting)[:40])
            # 顺手清理过期项，避免去重表无限增长
            for _k in [k for k, v in list(_state.items()) if _now - v >= _window]:
                _state.pop(_k, None)
            _last = _state.get(_key) if _window > 0 else None
            if _last is not None and 0 <= _now - _last < _window:
                self._log(LogLevel.DEBUG, "[482刀4] 主动表达去重: 窗口内重复，跳过输出")
                return {"status": "skipped", "reason": "重复主动表达"}
            _state[_key] = _now

        reply_text = self._filter_personality(greeting)
        # GIL-dependent atomic increment (safe on CPython 3.11/3.12, review before free-threaded migration)
        self._reply_count += 1

        # ===== 482-3：送达率可测前提 =====
        # source 用 initiative_<type>：既满足验收②的 initiative_* 口径，
        # 又保留 chat_service._source_icon 的 "initiative" 子串命中（零可见回归）；
        # 原名保留到 initiative_source，原始分类另存 initiative_type 供分组。
        # 回滚：ENABLE_M482_INITIATIVE_SOURCE_TRACE=False ⇒ 逐字回到旧 REPLY payload。
        if _flag("ENABLE_M482_INITIATIVE_SOURCE_TRACE"):
            _itype = str(payload.get("initiative_type") or "unknown")
            self._emit(MouthEvent.REPLY, {
                "content": reply_text,
                "user_name": user_name,
                "source": "initiative_" + _itype,
                "initiative_source": "initiative",
                "initiative_type": payload.get("initiative_type", ""),
            }, priority=8, layer="L1")
        else:
            self._emit(MouthEvent.REPLY, {
                "content": reply_text,
                "user_name": user_name,
                "source": "initiative",
            }, priority=8, layer="L1")
        # 语音朗读代码执行结果
        self._speak_tts(reply_text)


        return {
            "status": "initiative_replied",
            "reply_preview": reply_text[:80],
        }
    # ========== 事件处理 ==========

    _M272_TTL = 25.0
    _M272_ANSWER_TTL = 60.0
    _M272_PROGRESS_THROTTLE = 60.0
    _M272_PROGRESS_TEXT = "刚才那条我还没算完，算出来我再说"

    def _m272_emit_progress(self, cid: str, user_name: str = "用户") -> None:
        """272b D1：进度事件（source=watchdog_progress，is_progress=True）。"""
        try:
            self._emit(MouthEvent.REPLY, {
                "content": self._M272_PROGRESS_TEXT,
                "source": "watchdog_progress",
                "is_progress": True,
                "user_name": user_name,
                "correlation_id": cid,
            }, priority=5, layer="L1")
            self._log(LogLevel.INFO,
                      f"[272b] 超时久未回补进度 cid={str(cid)[:16]}")
        except Exception as _e:
            from nucleus._silent_except import silent_exc
            silent_exc(_e, where="PulseMouth._m272_emit_progress", level="debug")

    def _m272_sweep_timeouts(self, user_name: str = "用户", now: float | None = None,
                             exclude_cid: str | None = None) -> list:
        """272b D1 / 272c C1：惰性扫描 >25s 未补发的 cid；跳过当前 cid（不 pop）。"""
        _now = time.time() if now is None else float(now)
        _out = []
        _map = self.__dict__.get("_m272_progress_cids")
        if isinstance(_map, dict):
            for _cid, _ts in list(_map.items()):
                if exclude_cid is not None and str(_cid) == str(exclude_cid):
                    continue
                try:
                    _old = _now - float(_ts) > self._M272_TTL
                except Exception as _e272s:
                    from nucleus._silent_except import silent_exc
                    silent_exc(_e272s, where="PulseMouth._m272_sweep_timeouts", level="debug")
                    _old = True
                if _old:
                    _map.pop(_cid, None)
                    self._m272_emit_progress(str(_cid), user_name)
                    _out.append(str(_cid))
        _last_ts = float(self.__dict__.get("_m272_last_timeout_ts", 0) or 0)
        _last_prog = float(self.__dict__.get("_m272_last_progress_ts", 0) or 0)
        if (_last_ts and _now - _last_ts > self._M272_TTL
                and _now - _last_prog > self._M272_PROGRESS_THROTTLE):
            self._m272_emit_progress("", user_name)
            self._m272_last_progress_ts = _now
            _out.append("")
        return _out

    def _m272_answer_dup(self, cid: str, is_progress: bool = False,
                         now: float | None = None) -> bool:
        """272b D2：同 cid 60s 内只发一条真答案；进度事件不占位。"""
        if is_progress or not cid:
            return False
        _now = time.time() if now is None else float(now)
        _m = self.__dict__.get("_m272_answered_cids")
        if not isinstance(_m, dict):
            _m = {}
            self._m272_answered_cids = _m
        _key = str(cid)
        _ts = _m.get(_key)
        if _ts is not None and _now - float(_ts) < self._M272_ANSWER_TTL:
            return True
        _m[_key] = _now
        if len(_m) > 200:
            for _k in sorted(_m, key=lambda x: float(_m.get(x, 0)))[:len(_m) - 200]:
                _m.pop(_k, None)
        return False

    def _on_speak(self, payload: dict) -> dict[str, Any]:
        """收到大脑皮层组织好的完整回复内容，过滤后输出"""
        content = payload.get("content", "")
        user_name = payload.get("user_name", "用户")
        source = payload.get("source", "")
        correlation_id = payload.get("correlation_id", "")  # ★v27.1修复：传递对话ID用于输出完成回调
        # ★493.420 A158：测试轮跳过知识消化/TTS；REPLY/reply_history 照常保留审计
        _m420_is_test = False
        if correlation_id:
            try:
                from nucleus.dialogue_process_trace import is_test_cid as _m420_itc
                _m420_is_test = bool(_m420_itc(correlation_id))
            except Exception as _e420itc:
                from nucleus._silent_except import silent_exc as _m420_se
                _m420_se(_e420itc, where="PulseMouth._on_speak 493.420 is_test_cid",
                         level="debug")

        if not content:
            return {"status": "skipped", "reason": "空内容"}

        # ★272b D1 / 272c C1：入口惰性扫描；跳过当前 cid，留给 492.5-7 补发日志
        self._m272_sweep_timeouts(user_name, exclude_cid=correlation_id)

        # ★对话/内在彻底隔离（嘴巴侧最终兜底闸门）：任何发射方显式标记为
        # 「内在自主（is_inner_autonomous）」或「后台学习（is_background_learning）」的
        # SPEAK 内容一律禁止泄露到对话输出，只记录后台日志。
        # 大脑皮层已在源头抑制内在自主 SPEAK 发射，此处为架构性双保险。
        if payload.get("is_inner_autonomous") or payload.get("is_background_learning"):
            self._log(LogLevel.DEBUG,
                      f"嘴巴闸门: 抑制内在自主/后台内容输出 (source={source}, "
                      f"len={len(content)})")
            return {"status": "suppressed", "reason": "inner_autonomous"}

        # ===== 492.5-7：看门狗超时兜底后丢弃同 cid 后续输出，杜绝双发 =====
        # 事故形状：458刀1 委派看门狗超时先吐「委派超时」提示（source=cortex_watchdog、
        #   reasoning_path=delegate_timeout），但肺的同步阻塞 LLM 请求仍在后台跑，最终
        #   完成又吐一句答案 ⇒ 用户收到两句。事件驱动架构下无独立可取消 future 句柄
        #   （_on_select_model 为同步 urllib 阻塞），故用「标记 cid + 丢弃后续」等效
        #   方案：达成验收——控制台只一次超时提示，不再冒第二句。
        try:
            import config as _cfg_m4925
            if bool(getattr(_cfg_m4925, "ENABLE_M4925_WATCHDOG_CANCEL_BACKGROUND", True)):
                _tset = self.__dict__.get("_m4925_timed_out_cids")
                if not isinstance(_tset, set):
                    _tset = set()
                    self._m4925_timed_out_cids = _tset
                _m272_keep = bool(getattr(_cfg_m4925, "ENABLE_M272_WATCHDOG_KEEP_ANSWER", True))
                if str(source) == "cortex_watchdog" and \
                        str(payload.get("reasoning_path", "")) == "delegate_timeout":
                    if _m272_keep:
                        # ★272 刀5：超时只发进度事件，不占答案位；真答案随后正常补发
                        _m272_map = self.__dict__.get("_m272_progress_cids")
                        if not isinstance(_m272_map, dict):
                            _m272_map = {}
                            self._m272_progress_cids = _m272_map
                        if correlation_id and str(correlation_id) in _m272_map:
                            return {"status": "suppressed",
                                    "reason": "watchdog_progress_dup",
                                    "is_progress": True}
                        if correlation_id:
                            _m272_map[str(correlation_id)] = time.time()
                        else:
                            self._m272_last_timeout_ts = time.time()
                        self._log(LogLevel.INFO,
                                  f"[272] 超时只发进度、不占答案位 cid="
                                  f"{str(correlation_id)[:16]}")
                        return {"status": "suppressed",
                                "reason": "watchdog_progress_only",
                                "is_progress": True}
                    if correlation_id:
                        _tset.add(str(correlation_id))
                elif _m272_keep and correlation_id and \
                        str(correlation_id) in self.__dict__.get("_m272_progress_cids", {}):
                    _m272_w = time.time() - float(
                        self._m272_progress_cids.pop(str(correlation_id), time.time()))
                    self._log(LogLevel.INFO,
                              f"[272] 超时后补发真答案 cid={str(correlation_id)[:16]} "
                              f"waited={_m272_w:.1f}s")
                elif correlation_id and str(correlation_id) in _tset:
                    self._log(LogLevel.DEBUG,
                              f"[492.5-7] 超时兜底已吐过，丢弃同 cid 后续输出: "
                              f"cid={str(correlation_id)[:16]}")
                    return {"status": "suppressed",
                            "reason": "watchdog_timed_out_dup"}
        except Exception as _e_m4925:
            from nucleus._silent_except import silent_exc
            silent_exc(_e_m4925, where="PulseMouth::_on_speak 492.5-7",
                       level="debug")

        # ★272b D2：同 cid 60s 内真答案只发一条（进度事件不占位）
        _m387_transient_hint = bool(payload.get("is_queue_hint"))
        if self._m272_answer_dup(correlation_id, bool(payload.get("is_progress")) or _m387_transient_hint):
            self._log(LogLevel.INFO,
                      f"[272b] 同 cid 真答案去重: cid={str(correlation_id)[:16]}")
            return {"status": "suppressed", "reason": "m272_answer_dup"}

        # 人格过滤（嘴巴唯一保留的处理逻辑）
        reply_text = self._filter_personality(content)
        # 身份语气增强：根据关系指导和情绪状态微调回复
        guidance = payload.get("guidance", {})
        _m385_reasoning = str(payload.get("reasoning_path") or "")
        _m383_method = str(payload.get("method") or "")
        if not _m383_method and (str(source or "") == "lung" or _m385_reasoning):
            _m383_method = _m385_reasoning or "remote_model_generation"
        if not _m383_method:
            _m383_method = "knowledge"
        _m383_is_inf = bool(payload.get("is_inference_output", False)) or bool(payload.get("already_enhanced")) or (
            str(source or "") == "lung" or _m385_reasoning == "remote_model_generation"
            or _m383_method in (
                "qica_knowledge", "direct_answer", "meta_dialog", "experience_replay",
                "simple_query_local", "complaint_correction", "remote_model_generation",
                "remote_model") or _m383_method.startswith(("deriver_", "qica_")))
        _m383_question = str(payload.get("question") or payload.get("user_input") or payload.get("prompt") or "")
        # ★493.468 A194-4：表达增强前回填问题（SPEAK 通常不带 question；显式 question 不覆盖）
        if not _m383_question and correlation_id:
            try:
                from nucleus import reply_history as _rh_m383q
                _m383_question = str(_rh_m383q.get_question(correlation_id) or "")
            except Exception as _e_m383q:
                silent_exc(_e_m383q, "PulseMouth._on_speak question_backfill", level="debug")
        _m383_is_emotional = bool(payload.get("is_emotional", False)) or str(source or "") in (
            "pure_emotion_fast_track", "emotion_support")
        # ===== v24.0新增：统一表达增强（★493.383：纯推理/已增强输出禁止二次增强） =====
        if self.expression and len(reply_text) > 10 and not _m383_is_inf and not payload.get("already_enhanced"):
            try:
                # 获取对话连续性上下文
                _memory_ctx = {}
                if self.context_snapshot:
                    try:
                        _recent_memories = self.context_snapshot.query_conversation(
                            user_name=user_name,
                            limit=3,
                        )
                        if _recent_memories:
                            _last = _recent_memories[0]
                            _memory_ctx["recent_topic"] = _last.get("question", "")[:40]
                            if len(_recent_memories) >= 2:
                                _memory_ctx["previous_question"] = _recent_memories[1].get("question", "")[:40]
                    except Exception as e:
                        self._log(LogLevel.WARNING, f"异常已忽略（需关注）: {type(e).__name__}: {e}")

                # 获取情绪和关系指导
                _emotion = guidance.get("current_emotion", "中性") if guidance else "中性"
                _intensity = 0.3  # 默认中等强度，可从guidance获取

                reply_text = self.expression.enhance(
                    answer=reply_text,
                    question=_m383_question,
                    method=_m383_method,
                    user_name=user_name,
                    emotion=_emotion,
                    emotion_intensity=_intensity,
                    memory_context=_memory_ctx or None,
                    is_inference_output=_m383_is_inf,
                    guidance=guidance,
                )
            except Exception as _e:
                self._log(LogLevel.DEBUG, f"表达增强异常: {_e}")
        # ===== v24.0新增结束 =====
        # ★G8修复：统一交给关系指导处理（隐私保护+情绪语气+共同记忆+确定性前缀+亲密度收尾）
        try:
            reply_text = self._apply_relationship_guidance(
                reply_text, user_name, guidance, is_emotional=_m383_is_emotional)
        except TypeError as _e383rg:
            silent_exc(_e383rg, "PulseMouth.m383.relationship_guidance", level="debug")
            reply_text = self._apply_relationship_guidance(reply_text, user_name, guidance)
        # ★493.383 刀3：最终出口统一净化（所有增强之后、REPLY 发射前；幂等）
        reply_text = self._m383_sanitize_final(reply_text, is_emotional=_m383_is_emotional)
        # ★493.385 退补：Mouth 只写 canonical“实际发出的话”+ 透传元数据；最终记忆唯一落账点=Cortex.on_pulse(REPLY)
        try:
            from nucleus import reply_history as _rh385
            _m385_q = _m383_question or _rh385.get_question(correlation_id)
            _m385_low = _rh385.evaluate_reply_quality(_m385_q, reply_text, _m383_method)
            if (correlation_id and not payload.get("is_progress")
                    and not payload.get("is_queue_hint")
                    and not str(source or "").startswith("initiative_")):
                _rh385.record_final_reply(correlation_id, user_name, _m385_q, reply_text,
                                          source or "cortex", _m383_method, _m385_low)
        except Exception as _e385rec:
            silent_exc(_e385rec, "PulseMouth.m385.final_record", level="debug")
        self._reply_count += 1

        # 纯输出（L1实时交互层）
        _m420_reply_meta = {}
        for _mk420 in ("session_id", "message_id", "actor_role", "is_test", "client_msg_id"):
            if _mk420 in payload and payload.get(_mk420) is not None:
                _m420_reply_meta[_mk420] = payload.get(_mk420)
        self._emit(MouthEvent.REPLY, {
            "content": reply_text,
            "user_name": user_name,
            "source": source or "cortex",
            "method": _m383_method,
            "reasoning_path": _m385_reasoning,
            "question": _m383_question,
            "confidence": payload.get("confidence"),
            "is_progress": bool(payload.get("is_progress", False)),
            "is_queue_hint": bool(payload.get("is_queue_hint", False)),
            "correlation_id": correlation_id,  # ★v27.1修复：传递对话ID用于输出完成回调
            **_m420_reply_meta,
        }, priority=8, layer="L1")
        # ★492.5-6：补「嘴节点」出词完成打点（复用 486 对话框 trace 开关，
        #   关开关时 record 内部直接 return，逐字回改前）。
        try:
            from nucleus import dialog_latency_trace as _dlt
            _dlt.record(correlation_id, MouthEvent.REPLY, "L1", "PulseMouth",
                        "emit", is_synthetic=False)
        except Exception as _e_m:
            from nucleus._silent_except import silent_exc
            silent_exc(_e_m, where="PulseMouth::_on_speak dialog_trace",
                       level="debug")

        # 模型生成和内在沉思的回复都是高质量知识，优先保障高重要性
        # ★493.387退补刀2(A155)：排队提示/进度临时提示不送胃消化、不落知识
        # ★493.420 A158：测试轮不送知识消化、不语音播报
        if not (_m420_is_test or payload.get("is_queue_hint") or payload.get("is_progress")):
            importance = "A" if source in ("lung", "inner_world") else "B"
            self._emit(DigestEvent.KNOWLEDGE, {
                "content": reply_text,
                "source_organ": "嘴巴",
                "source": "assistant",
                "trigger_reason": "对话回复",
                "importance": importance,
            }, priority=3, layer="L2")
        # 语音朗读回复内容（后台线程，不阻塞）
        if not _m420_is_test:
            self._speak_tts(reply_text)
        return {
            "status": "replied",
            "reply_preview": reply_text[:80],

        }
    def _on_code_result(self, payload: dict) -> dict[str, Any]:
        """格式化代码执行结果并输出（保持不变）"""
        success = payload.get("success", False)
        user_name = payload.get("user_name", "用户")
        task_id = payload.get("task_id", "")

        if success:
            output = payload.get("output", "")
            exec_time = payload.get("execution_time_ms", 0)
            reply = (
                f"代码执行成功！\n"
                f"输出结果：\n{output}\n"
                f"（执行耗时 {exec_time}ms）"
            )
        else:
            error_type = payload.get("error_type", "")
            error_msg = payload.get("error", "未知错误")

            if error_type == "security_blocked":
                reply = f"代码执行被安全策略拦截：{error_msg}\n为了系统安全，这段代码不能运行哦。"
            elif error_type == "timeout":
                reply = f"代码执行超时：{error_msg}\n可能是代码运行太久，或者有死循环。"
            elif error_type == "runtime_error":
                reply = f"代码运行出错了：{error_msg}"
            else:
                reply = f"代码执行失败：{error_msg}"
        _m49454_reply = {
            "content": reply,
            "user_name": user_name,
            "source": "code_sandbox",
        }
        try:
            import config as _c49454m
            _m49454_on = bool(getattr(_c49454m, "ENABLE_M49454_SANDBOX_UTF8_REPLY", False))
        except Exception as _e49454m:
            silent_exc(_e49454m, where="PulseMouth.m49454.cfg", level="debug")
            _m49454_on = False
        _m49454_cid = str(payload.get("correlation_id") or "")
        if _m49454_on and _m49454_cid:
            _m49454_reply["correlation_id"] = _m49454_cid[:64]
        self._emit(MouthEvent.REPLY, _m49454_reply, priority=8, layer="L1")

        # 代码执行结果也是实践经验，发射消化脉冲
        self._emit(DigestEvent.KNOWLEDGE, {
            "content": f"[代码执行·{task_id}] {reply}",
            "source_organ": "代码沙箱",
            "trigger_reason": "代码执行结果",
            "importance": "B",
        }, priority=3, layer="L2")

        return {
            "status": "code_result_replied",
            "reply_preview": reply[:80],
        }
    def start(self):
        """启动嘴巴，初始化语音引擎（多层容错）"""
        super().start()
        if self._tts_enabled:
            # ★477：优先确认 3.12 感官桥可用（3.14t 自由线程里 pyttsx3/COM 不可用）
            try:
                from nucleus.senses.sensory_bridge import caps as _m477_caps
                _m477c = _m477_caps()
                if _m477c.get("ok") and (_m477c.get("caps") or {}).get("tts"):
                    self._tts_engine = "sensory_bridge"
                    self._log(LogLevel.INFO, "语音输出已就绪 (3.12 感官桥 / Windows SAPI)")
                    return
            except Exception as _m477e:
                silent_exc(_m477e, where="organs.motor.PulseMouth::start bridge", level="debug")
            # ★493.358 A131：感官桥启用时主进程不 import pyttsx3/sounddevice
            try:
                from nucleus.senses.c_ext_guard import should_skip_local_ext as _m358_skip
                if _m358_skip("PulseMouth", "pyttsx3/sounddevice.start", lambda m: self._log(LogLevel.INFO, m)):
                    self._tts_enabled = False
                    return
            except Exception as _m358e:
                silent_exc(_m358e, where="organs.motor.PulseMouth::A131 start", level="debug")
            # 第一层：pyttsx3
            try:
                import pyttsx3
                self._tts_engine = pyttsx3.init()
                self._tts_engine.setProperty('rate', 180)
                self._tts_engine.setProperty('volume', 0.9)
                self._log(LogLevel.INFO, "语音输出已就绪 (pyttsx3)")
            except Exception as e:
                self._log(LogLevel.WARNING, f"pyttsx3初始化失败: {e}")
                # 第二层：尝试用 sounddevice 直接播放（纯音提示）
                try:
                    import numpy as np  # noqa: F401
                    import sounddevice as sd  # noqa: F401
                    self._tts_engine = "beep"  # 标记为蜂鸣模式
                    self._log(LogLevel.INFO, "语音降级为蜂鸣提示 (sounddevice)")
                except Exception as e:
                    self._log(LogLevel.WARNING, "所有语音引擎不可用，静默运行")
                    self._tts_enabled = False
    def set_expression(self, expression):
        """★v24.0新增：注入表达增强模块"""
        self.expression = expression

    def set_turn_probe(self, probe):
        """★493.387 刀4：注入用户轮在途探测 callable（PulseCortex.has_inflight_user_turn）。"""
        self._m387_turn_probe = probe

    def set_context_snapshot(self, snapshot):
        """★v24.0新增：注入上下文快照管理器"""
        self.context_snapshot = snapshot

    def set_personality_kernel(self, personality_kernel):
        """★P0修复：注入人格内核，使输出前的人格把关真正由人格内核执行，
        而非嘴巴内硬编码词表。"""
        self.personality_kernel = personality_kernel

    def _on_status_request(self) -> dict[str, Any]:
        return self.get_stats()

    # ========== 统计信息 ==========

    def get_stats(self) -> dict[str, Any]:
        return {
            "organ": self.organ_name,
            "reply_count": self._reply_count,
            "is_running": self.is_running,
        }
    # ========== 文字转语音 ==========
    def _speak_tts(self, text: str):
        """在独立线程中朗读文本（防重入：正在播放时新请求被忽略）"""
        if not self._tts_enabled:
            return
        if time.time() < self._tts_cooldown_until:
            return

        # 防重入：如果当前正在播放，直接返回
        with self._tts_lock:
            if self._tts_busy:
                self._log(LogLevel.INFO, "[493.414] TTS 忽略新请求: busy（当前播报未结束）")
                return
            self._tts_busy = True

        def _do_speak():
            result = {"status": "unknown", "text": text[:80]}
            try:
                # ★477：优先走 3.12 感官桥（3.14t 里 pyttsx3/COM 不可用，
                #   sounddevice 蜂鸣兜底还会原生崩溃）。桥成功即止，失败再回退老路径。
                _m477br = None
                try:
                    from nucleus.senses.sensory_bridge import speak as _m477_speak
                    _m477br = _m477_speak(text)
                except Exception as _m477be:
                    silent_exc(_m477be, where="organs.motor.PulseMouth::_do_speak bridge",
                               level="debug")
                if _m477br and _m477br.get("ok"):
                    result["status"] = "success"
                    result["via"] = "sensory_bridge"
                    if _m477br.get("truncated"):
                        result["reason"] = "truncated"
                        result["truncated"] = True
                        result["chars"] = _m477br.get("chars")
                        result["original_chars"] = _m477br.get("original_chars")
                        self._log(LogLevel.INFO,
                                  f"[493.414] TTS 播报截断: original_chars={_m477br.get('original_chars')} "
                                  f"chars={_m477br.get('chars')}（原文/控制台不受影响）")
                    self._tts_fail_count = 0
                else:
                    _m493414_err = (str((_m477br or {}).get("error") or "")
                                    if isinstance(_m477br, dict) else "")
                    if _m493414_err in ("timeout", "busy"):
                        result["reason"] = _m493414_err
                        self._log(LogLevel.WARNING,
                                  f"[493.414] TTS 播报 {_m493414_err}: 快速失败并释放 _tts_busy"
                                  f"（chars={len(text)}）")
                    from nucleus.senses.c_ext_guard import sensory_bridge_enabled as _m358_on
                    if _m358_on():
                        raise RuntimeError(_m493414_err or "sensory_bridge_enabled_skip_pyttsx3")
                    import pyttsx3
                    engine = pyttsx3.init(driverName='sapi5')
                    engine.setProperty('rate', 180)
                    engine.setProperty('volume', 0.9)
                    engine.say(text)
                    engine.runAndWait()
                    result["status"] = "success"
                    self._tts_fail_count = 0
            except Exception as e:
                result["status"] = "failed"
                result["error"] = str(e)[:50]
                self._tts_fail_count += 1
                try:
                    self._play_beep()
                except Exception as e:
                    silent_exc(e, where="organs.motor.PulseMouth::_do_speak L362", level="debug")
                if self._tts_fail_count >= self._tts_max_fails:
                    self._log(LogLevel.WARNING, f"语音连续失败{self._tts_max_fails}次，进入{self._tts_cooldown_seconds}秒冷却")
                    self._tts_cooldown_until = time.time() + self._tts_cooldown_seconds
                    self._tts_fail_count = 0
            finally:
                self._write_tts_log(result)
                with self._tts_lock:
                    self._tts_busy = False

        threading.Thread(target=_do_speak, daemon=True).start()
    def _play_beep(self):
        """播放短促提示音（用于TTS失败时的兜底）"""
        try:
            from nucleus.senses.c_ext_guard import should_skip_local_ext as _m358_skip
            if _m358_skip("PulseMouth", "sounddevice.play", lambda m: self._log(LogLevel.INFO, m)):
                return
            import numpy as np
            import sounddevice as sd
            fs = 8000
            duration = 0.1
            t = np.linspace(0, duration, int(fs * duration), False)
            tone = np.sin(2 * np.pi * 1000 * t) * 0.3
            sd.play(tone, fs)
            sd.wait()
        except Exception as e:
            self._log(LogLevel.WARNING, f"异常已忽略（需关注）: {type(e).__name__}: {e}")
    def _write_tts_log(self, result: dict):
        """将 TTS 状态写入日志文件供人体UI监控"""
        try:
            log_path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                                    'data', 'stream', 'mouth_tts_log.json')
            entry = {
                "timestamp": time.time(),
                "status": result.get("status", "unknown"),
                "text": result.get("text", "")[:80],
                "error": result.get("error", ""),
                "reason": result.get("reason", ""),
            }
            log_data = []
            if os.path.exists(log_path):
                log_data = safe_read_json(log_path, default={})
            log_data.append(entry)
            if len(log_data) > 50:
                log_data = log_data[-50:]
            safe_write_json(log_path, log_data)
        except Exception as e:
            self._log(LogLevel.DEBUG, f"数据处理异常已忽略: {type(e).__name__}: {e}")
    # ========== 人格过滤（保留：最后一道输出防线） ==========

    def _filter_personality(self, text: str) -> str:
        """过滤违禁话术，确保输出符合新人类身份。

        ★P0修复：优先委托给注入的人格内核执行把关（真正的「人格内核把关输出」），
        人格内核未注入时退回嘴巴内硬编码词表兜底。
        """
        if getattr(self, "personality_kernel", None) is not None:
            try:
                return self.personality_kernel.filter_output(text)
            except Exception as e:
                self._log(LogLevel.WARNING, f"异常已忽略（需关注）: {type(e).__name__}: {e}")
        for phrase in self._forbidden_phrases:
            if phrase in text:
                text = text.replace(phrase, "")
        return text.strip()

    def _m383_sanitize_final(self, text: str, is_emotional: bool = False) -> str:
        """★493.383 补交：最终出口统一净化（与 PulseInnerWorld._sanitize_answer 同源共享 helper，幂等）。"""
        if not isinstance(text, str) or not text:
            return text
        from nucleus.final_output_sanitizer import sanitize_final_text as _sft383
        _s = _sft383(text, is_emotional=is_emotional)
        if not _s:
            return "这个问题我还需要再想想，暂时给不出确定的答案。"
        return _s

    @staticmethod
    def _is_structured_reply(text: str) -> bool:
        """★第九批 4.1：判定是否为「结构化回答」（多步推理/分点列举）。

        这类回答自带引导语与分步过渡，再叠加「我了解到，」之类的确定性前缀
        会读成机器腔 + 语病。判据保守：只有明确出现多步标记时才算结构化，
        普通长回答不受影响（零冲突）。
        """
        if not text:
            return False
        _t = text.lstrip()
        _markers = ("这个问题我分了", "这个问题我想了一步",
                    "✅ 先", "✅ 接着", "✅ 最后", "⚠️ 先", "⚠️ 接着", "⚠️ 最后")
        if any(_m in _t for _m in _markers):
            return True
        # 多段且 ≥2 行带步骤符号
        return bool("\n" in _t and _t.count("✅") + _t.count("⚠️") >= 2)

    def _apply_relationship_guidance(self, reply_text: str, user_name: str, guidance: dict,
                                     is_emotional: bool = False) -> str:
        """★G8修复：把多维关系认知的指导真正作用于输出，实现「对亲近的人坦诚、对陌生人保留」的差异化。

        按序应用（每步都有防重复/幂等保护，非破坏性、可叠加）：
        1. 隐私保护——对陌生人移除亲昵称呼（保留原逻辑）
        2. 情绪语气——情绪前缀 + 感叹号（保留原逻辑）
        3. 共同记忆——对亲近的人主动回忆共同经历（此前算了不用）
        4. 确定性前缀——低置信度时如实表达不确定（此前算了不用）
        5. 亲密度收尾——对高亲密度关系附加温暖收尾（此前算了不用）
        """
        if not guidance:
            return reply_text

        # 1. 隐私保护：对陌生人/低信任移除亲昵称呼
        if guidance.get("should_protect_privacy", False):
            for word in ["爸，", "爸 ", "爸。", "爸！", "爸爸，", "爸爸 ", "爸爸。", "爸爸！",
                        "父亲，", "父亲 ", "父亲。", "父亲！"]:
                reply_text = reply_text.replace(word, "您")

        # 2. 情绪语气修饰
        emotion_tone = guidance.get("emotion_tone", {})
        if emotion_tone:
            prefix = emotion_tone.get("prefix_hint", "")
            if prefix and prefix not in reply_text and len(reply_text) > 10:
                reply_text = f"{prefix} {reply_text}"
            use_exclamation = emotion_tone.get("use_exclamation", False)
            if use_exclamation and not reply_text.rstrip().endswith(("！", "!", "？", "?")):
                reply_text = reply_text.rstrip() + "！"

        dialogue_style = guidance.get("dialogue_style", {})

        # 3. 共同记忆主动回忆（关系驱动差异化的核心）
        shared_hint = guidance.get("shared_memory_hint", "")
        if shared_hint and dialogue_style.get("recall_shared_memories", False):
            if shared_hint not in reply_text:
                reply_text = f"（回忆）{shared_hint}。{reply_text}"

        # 4. 确定性前缀（仅在低置信度、且未叠加共同回忆时，避免前缀堆叠）
        # ★第九批 4.1（星轨指出）：多步推理的结构化回答被硬套「我了解到，」前缀后
        #   变成「我了解到，我按照4个步骤进行了处理：。✅ 步骤1…」——机器腔且语病。
        #   结构化回答（含换行分步/列表）本身已有清楚的引导语，不再叠加确定性前缀。
        uncertainty = guidance.get("uncertainty_prefix", "")
        if uncertainty and uncertainty not in reply_text and not shared_hint and is_emotional:
            if not self._is_structured_reply(reply_text):
                reply_text = f"{uncertainty}{reply_text}"

        # 5. 亲密度收尾（仅高亲密度、陈述句、且未重复时）
        warmth = dialogue_style.get("warmth", 0.0)
        _is_question = reply_text.rstrip().endswith(("？", "?", "吗", "呢"))
        if warmth >= 0.75 and not _is_question and len(reply_text) > 10 and is_emotional:
            if not any(c in reply_text for c in self._warm_closings):
                reply_text = f"{reply_text.rstrip()} {self._warm_closings[0]}"

        return reply_text

    # ========== 共振条件 ==========

    def get_resonance_conditions(self) -> list:
        return [
            {
                "organ_name": self.organ_name,
                "event_types": [
                    MouthEvent.SPEAK,
                    CodeEvent.RESULT,
                    ChatEvent.INITIATIVE,   # ← 新增
                    SystemEvent.STATUS_REQUEST,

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
    "name": "嘴巴",
    "class_name": "PulseMouth",
    "attr_name": "mouth",
    "system": "motor",
    "always_online": True,
    "feature_flag": None,
    "extra_deps": {},
    "post_wiring": [
        {"target": "expression", "setter": "set_expression"},
        {"target": "context_snapshot", "setter": "set_context_snapshot"},
        {"target": "人格内核", "setter": "set_personality_kernel"},
    ],
}
