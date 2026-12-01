# -*- coding: utf-8 -*-
"""
SelfVerifier.py —— 自我验证器

版本: v10 PulseNet
设计: 路灯、小林、星轨
日期: 2026年9月11日

职责: 推理结论的自我验证与检查
机制: 基于SelfVerifier类实现，包含9个核心方法
定位: 推理验证层
"""

import os
from typing import Any

from nucleus._silent_except import silent_exc
from nucleus.const import LogLevel
from nucleus.data.DataAccessLayer import safe_read_json, safe_write_json
from nucleus.logging.SilentLogMixin import SilentLogMixin  # ★P0-1: 幽灵_log兜底


class SelfVerifier(SilentLogMixin):
    """框架自我验证器"""

    def __init__(self, project_root: str):
        self._project_root = project_root
        self._patch_dir = os.path.join(project_root, "data", "patches")
        self._verify_file = os.path.join(self._patch_dir, "pending_verification.json")
        os.makedirs(self._patch_dir, exist_ok=True)

    def mark_pending(self, applied_count: int, files=None):
        """补丁应用后写入待验证标记。

        ★493.80 刀3（活账 #25）：**协议断裂修复**——生产只写本文件（记数量），
        auto_commit 只读 `pending_commit_marker.json`（记文件列表），两套不互通
        ⇒ apply 成功的补丁永远进不了收口。这里在写 verify 的同时，**联动**写
        auto_commit 的 marker（带文件列表），两段协议用同一份"待收口"事实。

        原子性：先写 marker（能被 auto_commit 消费），再写 verify（验证状态）；
        任一失败不影响补丁已应用的既成事实，只记日志。
        """
        data = {
            "applied_count": applied_count,
            "verified": False,
            "attempts": 0,
            "last_attempt_at": 0,
            "rolled_back": False,  # ★修复: 每次待验证只自动回退一次，防误退历史好补丁
            "rollback_failed_reason": "",  # ★第159批 D-3：回滚失败原因留痕（缺省空）
            "pending_files": list(files or []),
        }
        # ① 先联动写 auto_commit 的「待收口」marker（协议统一的关键一步）
        if files:
            try:
                from tools.evolution.auto_commit_own_patches import mark_pending as _mk
                data["commit_marker"] = _mk(
                    list(files), patch_ids=[f"applied_count={int(applied_count)}"])
            except Exception as _e:  # noqa: BLE001
                silent_exc(_e, where="SelfVerifier::mark_pending.marker",
                           level="warning")
                data["commit_marker"] = {"error": type(_e).__name__}
        safe_write_json(self._verify_file, data, indent=2)

    def has_rolled_back(self) -> bool:
        """★新增: 本轮待验证是否已执行过自动回退"""
        if not os.path.exists(self._verify_file):
            return False
        try:
            data = safe_read_json(self._verify_file, default={})
            return bool(data.get("rolled_back", False))
        except Exception as e:
            print(f"[WARNING] SelfVerifier.py:43: {type(e).__name__}: {e}")
            return False

    def mark_rolled_back(self):
        """★新增: 标记本轮已回退过（后续验证失败不再自动回退，转人工告警）"""
        data = {}
        if os.path.exists(self._verify_file):
            try:
                data = safe_read_json(self._verify_file, default={})
            except (ValueError, OSError) as e:
                self._log(LogLevel.WARNING, f"异常已忽略（需关注）: {type(e).__name__}: {e}")
        data["rolled_back"] = True
        safe_write_json(self._verify_file, data, indent=2)

    def mark_rollback_failed(self, reason: str = ""):
        """★第159批 D-3：回滚失败留痕（D-3 修复）。

        与 mark_rolled_back 互斥：仅当 rollback_last() 返回 False 时调用，
        绝不置位 rolled_back（否则「每次待验证只自动回退一次」额度被凭空烧掉）。
        """
        data = {}
        if os.path.exists(self._verify_file):
            try:
                data = safe_read_json(self._verify_file, default={})
            except (ValueError, OSError) as e:
                self._log(LogLevel.WARNING, f"异常已忽略（需关注）: {type(e).__name__}: {e}")
        data["rollback_failed_reason"] = reason or ""
        safe_write_json(self._verify_file, data, indent=2)

    def has_pending(self) -> bool:
        """检查是否有待验证的补丁"""
        if not os.path.exists(self._verify_file):
            return False
        try:
            data = safe_read_json(self._verify_file, default={})
            return not data.get("verified", False) and data.get("attempts", 0) < 3
        except Exception as e:
            print(f"[WARNING] SelfVerifier.py:64: {type(e).__name__}: {e}")
            return False

    def clear_pending(self):
        """验证通过后清除标记"""
        try:
            os.remove(self._verify_file)
        except OSError as e:
            silent_exc(e, where="nucleus.reasoning.SelfVerifier::clear_pending L81", level="debug")

    def increment_attempt(self):
        """验证失败时增加尝试次数"""
        data = {}
        if os.path.exists(self._verify_file):
            try:
                data = safe_read_json(self._verify_file, default={})
            except (ValueError, OSError) as e:
                self._log(LogLevel.WARNING, f"异常已忽略（需关注）: {type(e).__name__}: {e}")
        data["attempts"] = data.get("attempts", 0) + 1
        data["last_attempt_at"] = os.path.getmtime(self._verify_file) if os.path.exists(self._verify_file) else 0
        safe_write_json(self._verify_file, data, indent=2)

    def run_verification(self, framework) -> bool:
        """
        执行三关自我验证。
        返回True表示全部通过。
        """
        return self.run_verification_detailed(framework)["passed"]

    def run_verification_detailed(self, framework) -> dict[str, Any]:
        """
        ★进化闭环升级(阶段C): 执行三关验证并返回详细结果（含每关通过情况与失败详情）。

        返回:
            {"passed": bool, "checks": {"organs_online": bool, ...},
             "detail": {"organs_online": str, ...}}
        """
        checks = {}
        detail = {}

        # 第一关：器官在线检查
        try:
            online = sum(
                1 for o in framework.organs.values()
                if o is not None and getattr(o, "is_running", False)
            )
            total = len(framework.organs)
            checks["organs_online"] = online >= max(50, total - 3)
            detail["organs_online"] = f"{online}/{total} 在线"
        except Exception as _e:
            silent_exc(_e, where="nucleus/reasoning/SelfVerifier.py::run_verification_detailed.158", level="debug")
            checks["organs_online"] = False
            detail["organs_online"] = f"异常: {_e}"

        # 第二关：知识节点加载检查
        try:
            total_nodes = framework.node_pool.count() if framework.node_pool else 0
            checks["knowledge_loaded"] = total_nodes > 0
            detail["knowledge_loaded"] = f"{total_nodes} 个节点"
        except Exception as _e:
            silent_exc(_e, where="nucleus/reasoning/SelfVerifier.py::run_verification_detailed.167", level="debug")
            checks["knowledge_loaded"] = False
            detail["knowledge_loaded"] = f"异常: {_e}"

        # 第三关：基础推理检查
        try:
            rule_answer = None
            if hasattr(framework, "inner_world") and framework.inner_world:
                rule_answer = framework.inner_world.rule_reason("你是谁", "系统")
            checks["basic_reasoning"] = rule_answer is not None and len(str(rule_answer)) > 0
            detail["basic_reasoning"] = "有答案" if checks["basic_reasoning"] else "无答案"
        except Exception as _e:
            silent_exc(_e, where="nucleus/reasoning/SelfVerifier.py::run_verification_detailed.178", level="debug")
            checks["basic_reasoning"] = False
            detail["basic_reasoning"] = f"异常: {_e}"

        return {
            "passed": all(checks.values()),
            "checks": checks,
            "detail": detail,
        }
