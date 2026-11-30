"""PulseSkin —— PulseSkin 相关实现

版本: v10 PulseNet
设计: 路灯、小林、星轨
日期: 2026年9月9日
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

"""
PulseSkin —— 脉冲驱动皮肤（免疫系统第二器官 · v9.5 分层脉冲版）
版本: v9.5 PulseNet
设计: 路灯、小林、星轨
日期: 2026年6月9日
更新: 2026年6月13日（P0-2+P0-5: 五合一全面改造——事件枚举+补充get_stats+自测同步）
更新: 2026年6月14日（v9.5: 安全拦截标记layer=L0，安全通过标记layer=L1，适配分层异步调度）

职责:
    1. 补丁预检：接收 SkinEvent.REVIEW_PATCH 脉冲，检查补丁安全性
    2. 安全沙箱校验：验证代码是否包含危险操作
    3. 输入净化：过滤外部输入中的恶意内容
    4. 多重屏障：按危险等级分级处理
"""

from typing import Any

from base.BasePulseOrgan import BasePulseOrgan
from nucleus.const import LogLevel, SecurityEvent, SkinEvent, SystemEvent


class PulseSkin(BasePulseOrgan):
    """
    脉冲驱动皮肤（v9.5 分层脉冲版）

    防御流程:
        SkinEvent.REVIEW_PATCH 脉冲到达
        → 检查补丁内容是否包含危险操作
        → 按危险等级分级处理（拒绝/警告/通过）
        → 发射 SkinEvent.REVIEW_RESULT 脉冲
        → 危险拦截：L0生命线层告警
        → 安全通过/警告：L1实时交互层
    """

    def __init__(self, organ_name: str = "皮肤"):
        super().__init__(organ_name)

        # ★493.165 刀2：来源字段**先置初值**，杜绝"正常分支从未赋值 ⇒ get_stats 时
        #   AttributeError"（原实现只有 except 分支设 `_dangerous_patterns_source`）。
        self._dangerous_patterns_source = ""
        self._suspicious_patterns_source = ""
        self._degrade_warned = False

        # 从config加载皮肤安全配置
        self._load_skin_config()

        # 统计
        self._review_count = 0
        self._blocked_count = 0
        self.sandbox_core = None
    def _load_skin_config(self):
        """从config加载皮肤安全配置，失败时使用兜底值。

        ★493.165 刀2：**正常分支也标来源** ——
          · config 里有该键 ⇒ `"config"`
          · config 里没有该键、用的内联默认表 ⇒ `"fallback_default"`
          · 读取异常 ⇒ `"fallback"`（493.129 P1-4 既有口径）
        降级信号通过 `get_stats()` 与一次性 WARNING 可见（health 落点见交付报告）。
        """
        try:
            import config
            cfg = getattr(config, 'SKIN_CONFIG', {})
            _has_danger = "dangerous_patterns" in cfg
            _has_susp = "suspicious_patterns" in cfg
            self._dangerous_patterns = cfg.get("dangerous_patterns", [
                "rm -rf", "del /f", "format c:", "DROP TABLE",
                "os.system", "subprocess.call", "eval(", "exec(",
                "__import__", "importlib", "compile(",
            ])
            self._suspicious_patterns = cfg.get("suspicious_patterns", [
                "open(", "file.write", "socket.", "requests.post",
                "shutil.rmtree", "os.remove", "os.unlink",
            ])
            self._dangerous_patterns_source = "config" if _has_danger else "fallback_default"
            self._suspicious_patterns_source = "config" if _has_susp else "fallback_default"
        except Exception as e:
            # ★493.129 P1-4：配置失败回落硬编码模式表，升级可见 + 标来源
            self._log(LogLevel.WARNING, f"[PulseSkin] 配置加载失败，模式表回落硬编码: {type(e).__name__}: {e}")
            self._dangerous_patterns_source = "fallback"
            self._suspicious_patterns_source = "fallback"
            self._dangerous_patterns = [
                "rm -rf", "del /f", "format c:", "DROP TABLE",
                "os.system", "subprocess.call", "eval(", "exec(",
                "__import__", "importlib", "compile(",
            ]
            self._suspicious_patterns = [
                "open(", "file.write", "socket.", "requests.post",
                "shutil.rmtree", "os.remove", "os.unlink",
            ]
        self._warn_degrade_once()
        # ★493.165.1 刀3：把来源上报为**模块级状态**，供 health 快照只读消费
        #   （`subsystems.skin.rules_source`）。延迟 import，避免模块级依赖环。
        try:
            from nucleus.security.sandbox_limits import set_skin_rules_source
            set_skin_rules_source(self._dangerous_patterns_source,
                                  self._suspicious_patterns_source)
        except Exception as _e_src165:
            self._log(LogLevel.WARNING,
                      f"[PulseSkin] 规则来源上报失败: "
                      f"{type(_e_src165).__name__}: {_e_src165}")

    def _warn_degrade_once(self) -> None:
        """★493.165 刀2：来源非 `config` 时告警一次（`_degrade_warned` 去重）。

        只告警一次，避免每轮刷屏；正常（config）来源零噪音。
        """
        if self._degrade_warned:
            return
        if (self._dangerous_patterns_source == "config"
                and self._suspicious_patterns_source == "config"):
            return
        self._degrade_warned = True
        self._log(LogLevel.WARNING,
                  f"[PulseSkin] 模式表非 config 来源（降级可见）: "
                  f"dangerous={self._dangerous_patterns_source} "
                  f"suspicious={self._suspicious_patterns_source}")

    def set_sandbox_core(self, core):
        self.sandbox_core = core

    # ========== 脉冲入口 ==========

    def on_pulse(self, pulse: dict[str, Any]) -> dict[str, Any] | None:
        event_type = pulse.get("event_type", "")
        payload = pulse.get("payload", {})

        if event_type == SkinEvent.REVIEW_PATCH:
            return self._on_review_patch(payload)
        elif event_type == SystemEvent.STATUS_REQUEST:
            return self._on_status_request()

        return None

    # ========== 事件处理 ==========

    def _on_review_patch(self, payload: dict) -> dict[str, Any]:
        """审查补丁"""
        code = payload.get("code", "")
        patch_name = payload.get("patch_name", "unknown")

        if not code:
            return {"status": "skipped", "reason": "空代码"}

        # GIL-dependent atomic increment (safe on CPython 3.11/3.12, review before free-threaded migration)
        self._review_count += 1

        # ★493.122 刀3（P0）：**安全裁决接电**（开关默认 False ⇒ 关态零行为差异）。
        #   位置：先计数、后裁决、再模式匹配 —— **第二道闸不许失效**。
        import config as _cfg122b
        if _cfg122b.ENABLE_SANDBOX_ADJUDICATE_WIRE and self.sandbox_core is not None:
            try:
                _verdict = self.sandbox_core.adjudicate(code, {
                    "source": "PulseSkin._on_review_patch",
                    "patch_name": patch_name,
                })
            except Exception as _e122b:
                self._log(LogLevel.WARNING,
                          f"[裁决] 493.122 裁决异常，放行: "
                          f"{type(_e122b).__name__}: {_e122b}")
                _verdict = {"verdict": "passed"}
            if str((_verdict or {}).get("verdict") or "") == "blocked":
                _reason = (str((_verdict or {}).get("reason") or "")
                           or "伦理裁决拒绝")
                # ★与危险模式拒绝**完全同构**（既有收尾链）
                self._blocked_count += 1
                self._emit(SecurityEvent.BLOCKED, {
                    "patch_name": patch_name,
                    "verdict": "blocked",
                    "reason": f"伦理裁决拒绝: {_reason}",
                    "level": "L1",
                }, priority=9, layer="L0")
                return {"status": "blocked", "reason": f"伦理裁决拒绝: {_reason}"}

        # 步骤1: 检查危险操作
        for pattern in self._dangerous_patterns:
            if pattern in code:
                # GIL-dependent atomic increment (safe on CPython 3.11/3.12, review before free-threaded migration)
                self._blocked_count += 1
                # v9.5: 安全拦截告警标记为L0生命线层
                self._emit(SecurityEvent.BLOCKED, {
                    "patch_name": patch_name,
                    "verdict": "blocked",
                    "reason": f"包含危险操作: {pattern}",
                    "level": "L1",
                }, priority=9, layer="L0")
                return {"status": "blocked", "reason": f"包含危险操作: {pattern}"}

        # 步骤2: 检查可疑操作
        warnings = []
        for pattern in self._suspicious_patterns:
            if pattern in code:
                warnings.append(pattern)

        # 步骤3: 发射审查结果（v9.5: L1实时交互层）
        # 警告不等于阻塞——使用PASSED+verdict="warning"区分，避免误导白细胞
        verdict = "warning" if warnings else "passed"  # noqa: F841
        if warnings:
            self._emit(SecurityEvent.PASSED, {
                "patch_name": patch_name,
                "verdict": "warning",
                "warnings": warnings,
                "level": "L1",
            }, priority=6, layer="L1")
        else:
            self._emit(SecurityEvent.PASSED, {
                "patch_name": patch_name,
                "verdict": "passed",
                "level": "L1",
            }, priority=5, layer="L1")
        return {
            "status": "passed" if not warnings else "warning",
            "warnings": warnings,
        }

    def _on_status_request(self) -> dict[str, Any]:
        return self.get_stats()

    # ========== 统计信息 ==========

    def get_stats(self) -> dict[str, Any]:
        return {
            "organ": self.organ_name,
            "review_count": self._review_count,
            "blocked_count": self._blocked_count,
            "dangerous_patterns": len(self._dangerous_patterns),
            # ★493.165 刀2：来源可见（config / fallback_default / fallback）
            "dangerous_patterns_source": self._dangerous_patterns_source,
            "suspicious_patterns_source": self._suspicious_patterns_source,
            "is_running": self.is_running,
        }

    # ========== 共振条件 ==========

    def get_resonance_conditions(self) -> list:
        return [
            {
                "organ_name": self.organ_name,
                "event_types": [
                    SkinEvent.REVIEW_PATCH,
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
    "name": "皮肤",
    "class_name": "PulseSkin",
    "attr_name": "skin",
    "system": "immune",
    "always_online": False,
    "feature_flag": "enable_immune",
    "extra_deps": {},
    "post_wiring": [
        {"target": "sandbox_core", "setter": "set_sandbox_core"},
    ],
}
