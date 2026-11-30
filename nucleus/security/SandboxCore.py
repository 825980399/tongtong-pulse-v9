# -*- coding: utf-8 -*-
"""
SandboxCore.py —— 沙箱核心

版本: v10 PulseNet
设计: 路灯、小林、星轨
日期: 2026年9月11日

职责: 安全沙箱执行环境核心
机制: 基于SandboxCore类实现，包含4个核心方法
定位: 安全执行层
"""

import logging
import threading
import time
from typing import Any


class SandboxCore:
    """
    P2-2: 三级安全沙箱核心引擎（v9.5 适配版）
    
    三级纵深防御:
        L1 (皮肤):    关键词模式匹配，快速拦截明显威胁
        L2 (沙箱):    隔离执行环境，限制资源访问
        L3 (伦理):    内容语义审查，价值冲突裁决
    
    v9.5说明:
        本模块作为安全服务提供方，不主动发射脉冲，因此无需 layer 标记。
        实际安全拦截脉冲（SecurityEvent.*）由各防御器官（皮肤/沙箱/伦理）按分层规则发射。
    """

    def __init__(self, max_history: int = 100):
        self._lock = threading.Lock()
        self._event_history: list[dict[str, Any]] = []
        self._max_history = max_history
        self._blocked_count = 0
        self._passed_count = 0

        # 安全态势评分 (0.0-1.0, 越高越危险)
        self._threat_level = 0.0

        # ★493.165 刀1：启动自检 —— 词表是安全闸的**唯一**判据，缺表必须可见。
        #   只记状态、不抛异常：器官装配不能因安全配置故障整机起不来；
        #   运行期由 `adjudicate` 的 fail-closed 兜底（见该方法）。
        self._keyword_table_ok = False
        self._keyword_table_count = 0
        self._keyword_table_reason = ""
        self._check_keyword_table()

    def _check_keyword_table(self) -> bool:
        """★493.165 刀1 / ★493.165.1 刀3：自检**只调用** `sandbox_limits` 的判据。

        判据（`count >= 14` 且含「暴力」）**只在 `sandbox_limits.check_ethics_keyword_table`
        一处实现**，本类只做调用 + 字段回填，避免两份判据漂移。
        失败只 `logger.error` 并置 `_keyword_table_ok = False`（供 health 读），**不抛异常**。
        """
        self._keyword_table_ok = False
        self._keyword_table_count = 0
        self._keyword_table_reason = ""
        try:
            from nucleus.security.sandbox_limits import check_ethics_keyword_table
            _st = check_ethics_keyword_table() or {}
        except Exception as _e165:
            self._keyword_table_reason = "keyword_table_unavailable"
            logging.getLogger("pulse").error(
                "[SandboxCore] 词表自检失败（判据不可用）: %s: %s",
                type(_e165).__name__, _e165)
            return False
        self._keyword_table_ok = bool(_st.get("ok"))
        self._keyword_table_count = int(_st.get("count") or 0)
        self._keyword_table_reason = str(_st.get("reason") or "")
        if not self._keyword_table_ok:
            logging.getLogger("pulse").error(
                "[SandboxCore] 词表自检失败: count=%d reason=%s（adjudicate 将 fail-closed）",
                self._keyword_table_count, self._keyword_table_reason)
        return self._keyword_table_ok

    def get_keyword_table_status(self) -> dict[str, Any]:
        """★493.165 刀1：词表自检状态（health 锚点 `sandbox_keyword_table` 的来源）。"""
        return {
            "ok": bool(self._keyword_table_ok),
            "count": int(self._keyword_table_count),
            "reason": self._keyword_table_reason,
        }

    def adjudicate(self, content: str, context: dict[str, Any] | None = None) -> dict[str, Any]:
        """
        统一安全裁决入口（v24.0实现实际审查）。
        当前实现基础危险词检测，未来可接入三级防御器官。
        
        返回:
            {"verdict": "blocked"|"passed", "level": "L1"|"L2"|"L3", "reason": str, "threat_score": float}
        """
        if not content:
            self.record_event("adjudicate", "sandbox_core", "passed", "空内容", 0.0)
            return {"verdict": "passed", "level": "L1", "reason": "空内容", "threat_score": 0.0}

        # ★493.165 刀1：**fail-closed** —— 词表读不到/被清空时不是"放行"，是"关闸"。
        #   原实现 `except Exception: forbidden_keywords = []` ⇒ 空表 ⇒ 全部 passed
        #   （烛微 11-27 实测：词表置空后 `os.system("echo test")` 判 passed）。
        #   判据与启动自检一致：长度 >= 14，否则一律 blocked/L3。
        forbidden_keywords = []
        try:
            import config
            _kw_raw = getattr(config, 'ETHICS_CONFIG', {}).get('forbidden_keywords', [])
            forbidden_keywords = list(_kw_raw) if isinstance(_kw_raw, (list, tuple)) else []
        except Exception as _e_kw165:
            # 异常本身进 blocked 分支；这里只留痕，不再回落到空表放行
            logging.getLogger("pulse").warning(
                "[SandboxCore] 词表读取失败，转为 fail-closed: %s: %s",
                type(_e_kw165).__name__, _e_kw165)

        # ★493.165.1 刀3：判据只认 `sandbox_limits.check_ethics_keyword_table` 一处，
        #   本处不再写 `len(...) >= 14`（避免两份判据漂移）。
        _table_ok = False
        try:
            from nucleus.security.sandbox_limits import check_ethics_keyword_table as _kt_chk
            _table_ok = bool((_kt_chk() or {}).get("ok"))
        except Exception as _e_kt165:
            logging.getLogger("pulse").error(
                "[SandboxCore] 词表判据不可用，转 fail-closed: %s: %s",
                type(_e_kt165).__name__, _e_kt165)

        if not _table_ok:
            self.record_event("adjudicate", "sandbox_core", "blocked",
                              "keyword_table_unavailable", threat_score=1.0)
            return {"verdict": "blocked", "level": "L3",
                    "reason": "keyword_table_unavailable", "threat_score": 1.0}

        content_lower = content.lower()
        for kw in forbidden_keywords:
            if kw in content_lower:
                self.record_event("adjudicate", "sandbox_core", "blocked",
                                  f"包含禁止内容: {kw}", threat_score=0.9)
                return {"verdict": "blocked", "level": "L3",
                        "reason": f"包含禁止内容: {kw}", "threat_score": 0.9}

        # 通过
        self.record_event("adjudicate", "sandbox_core", "passed",
                          "安全内容", threat_score=0.1)
        return {"verdict": "passed", "level": "L1",
                "reason": "安全内容", "threat_score": 0.1}

    def record_event(self, event_type: str, source: str, verdict: str,
                     reason: str = "", threat_score: float = 0.0, details: dict | None = None):
        """记录安全事件到历史"""
        with self._lock:
            event = {
                "timestamp": time.time(),
                "event_type": event_type,
                "source": source,
                "verdict": verdict,
                "reason": reason,
                "threat_score": threat_score,
                "details": details or {},
            }
            self._event_history.append(event)
            if len(self._event_history) > self._max_history:
                self._event_history.pop(0)

            if verdict == "blocked":
                self._blocked_count += 1
                self._threat_level = min(1.0, self._threat_level + 0.1)
            else:
                self._passed_count += 1
                self._threat_level = max(0.0, self._threat_level - 0.02)

    def get_stats(self) -> dict[str, Any]:
        """获取安全统计"""
        with self._lock:
            return {
                "blocked_count": self._blocked_count,
                "passed_count": self._passed_count,
                "threat_level": round(self._threat_level, 3),
                "history_size": len(self._event_history),
                "recent_events": self._event_history[-5:],
            }
