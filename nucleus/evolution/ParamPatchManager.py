# -*- coding: utf-8 -*-
"""
ParamPatchManager.py —— 参数补丁管理器

版本: v10 PulseNet
设计: 内部协作者、内部协作者、内部协作者
日期: 2026年9月11日

职责: 参数补丁的创建、审批与应用管理
机制: 大型模块（1482行），包含1个类、10个核心方法，采用分层架构实现
定位: 进化管理层
"""

import json
import os
import threading
import time
from types import MappingProxyType
from typing import Any

from config import TIMEOUT_CONFIG
from nucleus._silent_except import silent_exc
from nucleus.data.DataAccessLayer import safe_read_json
from nucleus.evolution.LogAnalyzer import extract_log_level  # ★主线第30批 T2：真实日志级别解析
from nucleus.logger import get_module_logger

# ★493.342 A75：本文件 15 处调用 _module_logger，但 7356ba74 那批 print→logger 转换
#   只换了调用、没补定义，导致启动即 NameError（main.py:764 捕获 → param_patch_manager=None）。
#   后果：后台线程已经 start 成功却成了没人持引用的孤儿线程，且异常处理分支自己也抛 NameError。
_module_logger = get_module_logger("ParamPatchManager")

# 项目根目录
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_CONFIG_OVERRIDE_PATH = os.path.join(_PROJECT_ROOT, "data", "config_override.json")
_PATCH_HISTORY_PATH = os.path.join(_PROJECT_ROOT, "data", "param_patch_history.json")

# ★第258批 刀2：SOP v1.2 不变量（运行期可施工，零新开关）
_HARD_CAP = 1                      # 批量追加令硬闸：本轮至多应用 1 条（免疫 max_apply 被放大击穿）
_DEFAULT_OBSERVE_WINDOW_S = 60     # 效果观察窗（秒）：apply 时记 effect_verify_due_at = now + 此值

# ★421刀2：独立进程验证报「没判定出来」时，单个补丁的重试上限。
# 为什么必须配这道闸：`patches_to_verify` 的筛选条件是 `not effect_verified`，
# 本刀把 unknown 的补丁改成 `effect_verified=False` 之后，**同一个补丁会每轮
# 都被重新提交**（5 分钟一轮 × 30s 超时），把验证通道打满。故按补丁计数限流：
# 试满 N 次仍判不出就放弃它。
# `get_stats()["verify_unjudged"]` 是**统计口径**（累计次数），与本上限无关。
_M421_MAX_UNJUDGED_RETRY = 3

# 参数安全范围（防止参数调整过度）
# ★A-9死参数清理（2026-09-08，内部协作者拍板）：移除 search_quality_threshold /
#   search_low_overlap_threshold / innerworld_search_quality_threshold /
#   stomach_min_keywords 的安全范围项（参数本体已从 RUNTIME_PARAMS 删除）
_PARAM_SAFE_RANGES_DATA = {
    # 搜索参数
    "search_cooldown_seconds": (1, 300),
    "search_max_per_hour": (1, 200),
    "search_max_articles": (1, 20),
    # 消化参数
    "stomach_keyword_min_length": (1, 10),
    "stomach_keyword_max_length": (2, 20),
    "stomach_purity_threshold": (0.1, 0.9),
    "stomach_quality_warn_threshold": (0.1, 0.9),
    # 潜意识参数
    "subconscious_counterfactual_chance": (0.0, 0.8),
    "subconscious_creative_chance": (0.0, 0.8),
    "subconscious_curiosity_interval": (60, 1800),
    "subconscious_inspiration_chance": (0.0, 0.5),
    # 兴趣参数
    "interest_decay_rate": (0.001, 0.05),
    "interest_explore_success_boost": (0.1, 1.0),
    "interest_boost_amount": (0.0, 1.0),
    # 风险参数
    "risk_false_positive_threshold": (0.1, 0.9),
    "risk_false_positive_min_samples": (1, 50),
    # InfoField参数
    "infofield_pattern_freq_threshold": (0.1, 0.9),
    "infofield_pattern_count_threshold": (2, 50),
    # 日志参数
    "log_structured_parallel": (0, 1),
    # 大模型调用参数
    "llm_remediation_threshold": (0.1, 0.9),
    "llm_max_retries": (1, 10),
    "llm_timeout_seconds": (10, 120),
    "llm_quality_compare_enabled": (0, 1),
    # 记忆存储参数
    "memory_snapshot_interval": (60, 3600),
    "memory_cold_node_recall_count": (10, 200),
    "memory_hot_node_max": (100, 2000),
    "memory_node_expire_days": (7, 365),
    # 知识检索参数
    "knowledge_query_max_results": (5, 100),
    "knowledge_expand_node_count": (1, 20),
    "knowledge_min_similarity": (0.1, 0.9),
    "knowledge_index_rebuild_interval": (600, 86400),
    # 输出验证参数
    "output_min_length": (0, 200),
    "output_max_length": (500, 10000),
    "output_relevance_threshold": (0.1, 0.9),
    "output_max_remediation_attempts": (1, 10),
    # 代码学习参数
    "code_learn_scan_interval": (120, 3600),
    "code_learn_max_methods_per_scan": (10, 200),
    "code_learn_distill_threshold": (50, 1000),
    "code_learn_param_audit_enabled": (0, 1),
    # 并行调度参数
    "parallel_max_workers": (1, 32),
    "parallel_task_timeout": (30, 600),
    "parallel_cpu_intensive_workers": (1, 16),
    "parallel_io_intensive_workers": (1, 32),
    # 心跳参数
    "heartbeat_fast_interval": (0.1, 10),
    "heartbeat_slow_interval": (1, 60),
    "heartbeat_status_update_interval": (1, 120),
    # 情绪价值观参数
    "emotion_decay_rate": (0.0, 0.1),
    "value_update_threshold": (0.01, 0.5),
    "value_min_confidence": (0.1, 0.9),
    # 自主迭代参数
    "evolution_patch_verify_wait": (10, 300),
    "evolution_health_drop_rollback": (-20, 0),
    # 内在世界参数
    "innerworld_reflection_interval": (30, 600),
    "innerworld_vision_interval": (300, 7200),
    # （A-9：innerworld_search_quality_threshold 安全范围已随死参数清理移除）
    # 认知反思参数
    "reflection_min_issues_to_store": (0, 10),
    # 肝脏参数
    "liver_noise_threshold": (1, 20),
    "liver_compress_interval": (60, 1800),
    "liver_fuse_interval": (120, 3600),
    # 肾脏参数
    "kidney_forget_score_threshold": (0.1, 0.9),
    "kidney_forget_scan_interval": (1, 20),
    "kidney_code_learning_zombie_hours": (1, 168),
    "kidney_search_content_zombie_hours": (1, 168),
    "kidney_normal_l1_zombie_hours": (0.5, 48),
    # 视觉皮层参数
    "visual_mediapipe_cooldown": (5, 120),
    "visual_frame_skip": (1, 10),
    "visual_window_size": (10, 200),
    "visual_stable_presence_ratio": (0.1, 0.9),
    "visual_stable_absence_ratio": (0.01, 0.5),
    # node_pool参数
    "nodepool_max_hot": (1000, 50000),
    "nodepool_max_warm": (5000, 200000),
    "nodepool_max_cold_cache": (500, 20000),
    # 心脏参数
    "heart_base_interval": (1.0, 120.0),
    "heart_min_interval": (0.5, 30.0),
    "heart_max_interval": (10.0, 300.0),
    # 眼睛参数
    "eyes_top_k": (5, 100),
    "eyes_min_score": (0.01, 0.9),
    "eyes_reopen_backoff": (0.5, 30.0),
    # 血管参数
    "vessel_silence_threshold": (5, 60),
    "vessel_check_interval": (1, 10),
    "vessel_alert_cooldown": (60, 1800),
    "vessel_restart_threshold": (1, 10),
    "vessel_degrade_threshold": (2, 20),
    # 主动性参数
    "initiative_silence_threshold": (60, 3600),
    "initiative_min_interval": (60, 1800),
    # 语义理解参数
    "semantic_confidence_threshold": (0.3, 0.95),
    "semantic_high_confidence_sample_rate": (0.01, 0.5),
    "semantic_sample_interval": (1, 30),
    "semantic_api_call_limit_per_hour": (5, 100),
    "semantic_lesson_feedback_interval": (1, 20),
    # 代码沙箱参数
    "sandbox_max_output_chars": (1000, 50000),
    "sandbox_max_memory_mb": (64, 1024),
    "sandbox_max_recent": (5, 100),
    # 双腿参数
    "legs_max_failures": (1, 10),
    "legs_cooldown_seconds": (60, 7200),
    # 嘴巴参数
    "mouth_tts_max_fails": (1, 20),
    "mouth_tts_cooldown_seconds": (5, 300),
    # 听觉参数
    "ears_max_context": (1, 20),
    # 触觉参数
    "touch_snapshot_interval": (5, 300),
    "touch_alarm_cooldown": (10, 600),
    "touch_gpu_probe_interval": (5, 120),
    # 精神核心参数
    "spiritual_interval": (100, 3000),
    # 文件消化器参数
    "file_digester_max_recent": (10, 200),
}

# ★493.473补正 P2-1：对外只读视图（MappingProxyType）；底层仅 approve_safe_range_update 审核后更新
_PARAM_SAFE_RANGES = MappingProxyType(_PARAM_SAFE_RANGES_DATA)

# ★493.473 A199-WP1：参数硬边界（纯收紧，默认 True；关=旧逻辑逐字）
_M49473_RANGE_UPDATE_WHITELIST: set = set()   # 显式白名单/审核后才可更新基线范围（默认为空）


def _m49473_hard_bound_on() -> bool:
    try:
        import config as _c
        return bool(getattr(_c, "ENABLE_M49468_PARAM_HARD_BOUND", True))
    except Exception as _e:
        silent_exc(_e, where="ParamPatchManager._m49473_hard_bound_on", level="debug")
        return True


def _m49473_validate_bounds(param_name: str, old_value: Any,
                            new_value: Any) -> list:
    """返回硬边界校验问题列表（空=通过；表外 fail-closed/old==0 绝对上限/符号方向）。"""
    if not _m49473_hard_bound_on():
        return []
    _issues: list = []
    _rng = _PARAM_SAFE_RANGES.get(param_name)
    if _rng is None:
        _issues.append(f"参数{param_name}不在安全范围表白名单（fail-closed 拒绝）")
        return _issues
    if new_value is None:
        return _issues
    if isinstance(new_value, bool) or not isinstance(new_value, (int, float)):
        _issues.append(f"参数{param_name}新值类型非法: {type(new_value).__name__}")
        return _issues
    try:
        import math as _math
        if isinstance(new_value, float) and not _math.isfinite(new_value):
            _issues.append(f"参数{param_name}新值非有限数: {new_value}")
            return _issues
    except Exception as _e:
        silent_exc(_e, where="ParamPatchManager._m49473_validate_bounds.math", level="debug")
    _min_val, _max_val = _rng
    if float(new_value) < float(_min_val) or float(new_value) > float(_max_val):
        _issues.append(
            f"参数{param_name}={new_value}超出安全范围[{_min_val},{_max_val}]")
    # 符号/方向检查：非负参数不得变负；非正参数不得变正
    try:
        if float(_min_val) >= 0.0 and float(new_value) < 0.0:
            _issues.append(f"参数{param_name}符号非法（非负参数不得为负）: {new_value}")
        if float(_max_val) <= 0.0 and float(new_value) > 0.0:
            _issues.append(f"参数{param_name}符号非法（非正参数不得为正）: {new_value}")
    except Exception as _e2:
        silent_exc(_e2, where="ParamPatchManager._m49473_validate_bounds.sign", level="debug")
    # old == 0：使用绝对上限（防百分比/相对基数绕过）
    try:
        if isinstance(old_value, (int, float)) and not isinstance(old_value, bool) \
                and float(old_value) == 0.0:
            _abs_cap = max(abs(float(_min_val)), abs(float(_max_val)))
            if abs(float(new_value)) > _abs_cap:
                _issues.append(
                    f"参数{param_name} old==0 时超过绝对上限 {_abs_cap:g}: {new_value}")
    except Exception as _e3:
        silent_exc(_e3, where="ParamPatchManager._m49473_validate_bounds.old0", level="debug")
    return _issues


def _m49473_range_diff() -> list:
    """返回 RUNTIME_PARAMS 中不在安全范围表的参数（差集）。"""
    try:
        from config import RUNTIME_PARAMS as _rp
        return sorted(str(k) for k in (_rp or {}) if k not in _PARAM_SAFE_RANGES)
    except Exception as _e:
        silent_exc(_e, where="ParamPatchManager._m49473_range_diff", level="debug")
        return []


def _m49473_log_param_range_diff() -> list:
    """启动时对参数表差集打 ERROR（不阻塞启动）。"""
    _missing = _m49473_range_diff()
    if _m49473_hard_bound_on() and _missing:
        try:
            _module_logger.error(
                "[493.473][A199-WP1] 参数硬边界启动差集: RUNTIME_PARAMS 有 %d 个参数无安全范围"
                "（表外默认 fail-closed 拒绝）: %s",
                len(_missing), ",".join(_missing[:20]))
        except Exception as _e:
            silent_exc(_e, where="ParamPatchManager._m49473_log_param_range_diff", level="debug")
    return _missing


def approve_safe_range_update(param_name: str, new_min: float, new_max: float,
                              *, approved_by: str = "") -> bool:
    """显式白名单/审核入口：只有列入白名单才允许更新基线范围表。"""
    if param_name not in _M49473_RANGE_UPDATE_WHITELIST:
        _module_logger.warning(
            "[493.473][A199] 拒绝更新安全范围（未在白名单）: %s approved_by=%s",
            param_name, approved_by)
        return False
    _PARAM_SAFE_RANGES_DATA[param_name] = (new_min, new_max)
    return True


# 热加载黑名单（不允许参数补丁修改的配置块）
_PATCH_BLACKLIST = {
    "REMOTE_API_CONFIG",
    "SELF_AWARENESS_CONFIG",
    "WECOM_BOT_ID",
    "WECOM_SECRET",
}


def _a191_delta_errors(patch: dict[str, Any]) -> float | None:
    """A191-3：兼容读取 delta 中的错误指标差（errors）。

    历史/新写入 delta 有四种形态：数值（generate_patch 的参数变化量）、
    dict（旧验证器覆盖写回的 {"errors": ..}）、None（缺值）、非数值异常值。
    数值旧格式不含错误指标 ⇒ 返回 None（由调用方按无指标处理，不再抛
    AttributeError）；dict 形态取 errors 数值；非数值返回 None。
    """
    for _key in ("verify_delta", "delta"):
        _v = patch.get(_key) if isinstance(patch, dict) else None
        if isinstance(_v, dict):
            _err = _v.get("errors")
            if isinstance(_err, (int, float)) and not isinstance(_err, bool):
                return float(_err)
            return None
    return None


def _a191_patch_magnitude(patch: dict[str, Any]) -> float | None:
    """A191-3：读取补丁调整幅度（用于安全范围收缩/扩展）。

    优先数值 delta（generate_patch 写的是参数变化量，abs 即幅度）；
    旧历史里 delta 已被覆盖成 dict 时退化为 abs(delta["errors"])；
    delta 为 None 或无数值时返回 None（跳过该条，不抛 TypeError）。
    """
    _v = patch.get("delta") if isinstance(patch, dict) else None
    if isinstance(_v, (int, float)) and not isinstance(_v, bool):
        return abs(float(_v))
    _err = _a191_delta_errors(patch)
    if _err is not None:
        return abs(_err)
    return None


class ParamPatchManager:
    """运行时参数补丁管理器"""

    def __init__(self):
        # ★493.467 A191-1：改可重入锁 —— auto_rollback_ineffective 持锁期间调
        #   rollback_patch 会再次取同一把锁，非重入 Lock 在单线程内永久自锁。
        self._lock = threading.RLock()
        self._pending_patches: list[dict[str, Any]] = []
        self._applied_patches: list[dict[str, Any]] = []
        self._load_history()
        # ★P1: 后台自动应用线程
        self._auto_apply_running = False
        self._auto_apply_thread = None
        self._auto_apply_interval = 300  # 每5分钟检查一次（压力均衡）
        self._last_auto_apply = 0.0
        # ★421刀2：效果验证的判定率计数。unknown 不再被当成"验证通过"之后，
        #   "报了多少次"与"判出结果多少次"必须能分开看，否则看不出验证器在空转。
        self._verify_total = 0
        self._verify_unjudged = 0

    def generate_patch(self, param_name: str, new_value: Any,
                       reason: str, source: str = "auto") -> dict[str, Any] | None:
        """生成参数补丁（类似代码补丁的diff）

        Args:
            param_name: 参数名（RUNTIME_PARAMS中的键）
            new_value: 新值
            reason: 调整原因
            source: 来源（auto/code_learner/reasoning_feedback/manual）

        Returns:
            补丁字典，或None（安全检查失败）
        """
        # 1. 安全范围检查
        if _m49473_hard_bound_on():
            _hb_issues = _m49473_validate_bounds(
                param_name, self._get_current_value(param_name), new_value)
            if _hb_issues:
                return {
                    "status": "rejected",
                    "reason": "参数硬边界拒绝: " + "; ".join(_hb_issues),
                    "param": param_name,
                }
        elif param_name in _PARAM_SAFE_RANGES:
            min_val, max_val = _PARAM_SAFE_RANGES[param_name]
            if isinstance(new_value, (int, float)):
                if new_value < min_val or new_value > max_val:
                    return {
                        "status": "rejected",
                        "reason": f"参数{param_name}={new_value}超出安全范围[{min_val},{max_val}]",
                        "param": param_name,
                    }

        # 2. 黑名单检查
        if param_name in _PATCH_BLACKLIST:
            return {
                "status": "rejected",
                "reason": f"参数{param_name}在黑名单中，不允许自动修改",
                "param": param_name,
            }

        # 3. 获取当前值
        current_value = self._get_current_value(param_name)

        # 4. 生成补丁
        patch = {
            "id": f"param_patch_{int(time.time() * 1000)}",
            "param": param_name,
            "old_value": current_value,
            "new_value": new_value,
            "delta": new_value - current_value if isinstance(new_value, (int, float)) and isinstance(current_value, (int, float)) else None,
            "reason": reason,
            "source": source,
            "status": "pending",
            "created_at": time.time(),
            "verified": False,
            "applied": False,
            "effect_verified": False,
        }

        with self._lock:
            self._pending_patches.append(patch)

        return patch

    def verify_patch(self, patch: dict[str, Any]) -> dict[str, Any]:
        """验证参数补丁（副本验证——不实际应用，只检查合理性）

        类似代码补丁的副本验证：
        1. 检查参数是否存在
        2. 检查类型是否匹配
        3. 检查调整幅度是否合理（单次不超过50%）
        4. 模拟应用后的预期效果
        """
        result = {
            "patch_id": patch.get("id"),
            "verified": False,
            "issues": [],
            "expected_effect": "",
        }

        param_name = patch.get("param")
        new_value = patch.get("new_value")
        old_value = patch.get("old_value")

        # 1. 检查参数是否存在于RUNTIME_PARAMS
        try:
            from config import RUNTIME_PARAMS
            if param_name not in RUNTIME_PARAMS:
                result["issues"].append(f"参数{param_name}不在RUNTIME_PARAMS中")
        except Exception as e:
            result["issues"].append(f"读取config失败: {e}")
            # ★493.161 刀2 批1-A：读 config 失败（参数校验降级，有副作用）⇒ warning
            silent_exc(e, where="ParamPatchManager::verify_patch.read_config", level="warning")

        # 2. 检查类型匹配
        if old_value is not None and new_value is not None:
            if type(old_value) != type(new_value):
                # 允许int和float互转
                if not (isinstance(old_value, (int, float)) and isinstance(new_value, (int, float))):
                    result["issues"].append(
                        f"类型不匹配: old={type(old_value).__name__}, new={type(new_value).__name__}")

        if _m49473_hard_bound_on():
            for _hb_i in _m49473_validate_bounds(param_name, old_value, new_value):
                if _hb_i not in result["issues"]:
                    result["issues"].append(_hb_i)

        # 3. 检查调整幅度（单次不超过50%）
        if (isinstance(old_value, (int, float)) and isinstance(new_value, (int, float))
                and old_value != 0):
            change_ratio = abs(new_value - old_value) / abs(old_value)
            if change_ratio > 0.5:
                result["issues"].append(
                    f"调整幅度过大: {change_ratio:.0%}（建议单次不超过50%）")

        # 4. 预期效果分析
        if not result["issues"]:
            patch["verified"] = True
            result["verified"] = True
            # ★493.467 A191-3：delta 可能是 dict（验证回写形态），仅数值形态
            #   才拼接方向/幅度；dict 形态不得参与比较（否则 TypeError）。
            _delta_num = patch.get("delta")
            if isinstance(_delta_num, (int, float)) and not isinstance(_delta_num, bool):
                direction = "增加" if _delta_num > 0 else "减少"
                result["expected_effect"] = (
                    f"参数{param_name}将{direction}{abs(_delta_num):.3f}，"
                    f"预期效果: {patch.get('reason', '未知')}")
            elif patch.get("delta") is not None:
                result["expected_effect"] = (
                    f"参数{param_name}预期效果: {patch.get('reason', '未知')}")
        else:
            result["verified"] = False

        return result

    def apply_patch(self, patch: dict[str, Any]) -> dict[str, Any]:
        """应用参数补丁（写入config_override.json，触发热加载）

        类似代码补丁的应用：
        1. 验证补丁
        2. 备份当前配置
        3. 写入config_override.json
        4. 等待热加载生效
        5. 记录应用历史
        """
        result = {
            "patch_id": patch.get("id"),
            "applied": False,
            "error": None,
        }

        # 1. 验证补丁
        if not patch.get("verified"):
            verify_result = self.verify_patch(patch)
            if not verify_result["verified"]:
                result["error"] = f"补丁验证失败: {verify_result['issues']}"
                patch["status"] = "rejected"
                return result

        # 2. 写入config_override.json
        try:
            from nucleus.data.m49472_utils import switch_on as _m49472_on, load_json_for_update as _m49472_load
            if _m49472_on("ENABLE_M49470_CONFIG_OVERRIDE_ATOMIC", True):
                # ★493.472 WP1：锁内原子读-改-写（Rlock 可重入）；损坏归档不写 {}
                from nucleus.data.atomic_io import (
                    atomic_update_json as _m49472_auj, lock_for as _m49472_lf,
                )
                with self._lock:
                    os.makedirs(os.path.dirname(_CONFIG_OVERRIDE_PATH) or ".", exist_ok=True)
                    with _m49472_lf(_CONFIG_OVERRIDE_PATH):
                        _ok_c, _cur, _cerr = _m49472_load(_CONFIG_OVERRIDE_PATH)
                        if not _ok_c:
                            raise ValueError(f"config_override 损坏（已归档）: {_cerr}")
                        def _m49472_mut(_d):
                            if not isinstance(_d, dict):
                                raise ValueError("config_override root not dict")
                            _rp = _d.get("RUNTIME_PARAMS")
                            if not isinstance(_rp, dict):
                                _rp = {}
                                _d["RUNTIME_PARAMS"] = _rp
                            patch["old_override_value"] = _rp.get(patch["param"])
                            _rp[patch["param"]] = patch["new_value"]
                            return _d
                        _wr = _m49472_auj(
                            _CONFIG_OVERRIDE_PATH, _m49472_mut, default={},
                            indent=2, ensure_ascii=False, explicit=True,
                            component="ParamPatchManager.apply_patch")
                        if not _wr.ok:
                            raise OSError(f"config_override 原子写失败: {_wr.error}")
            else:
                # 读取当前override
                override_data = {}
                if os.path.exists(_CONFIG_OVERRIDE_PATH):
                    override_data = safe_read_json(_CONFIG_OVERRIDE_PATH, default={})

                # 确保RUNTIME_PARAMS存在
                if "RUNTIME_PARAMS" not in override_data:
                    override_data["RUNTIME_PARAMS"] = {}

                # 备份旧值
                old_override = override_data["RUNTIME_PARAMS"].get(patch["param"])
                patch["old_override_value"] = old_override

                # 写入新值
                override_data["RUNTIME_PARAMS"][patch["param"]] = patch["new_value"]

                # 原子写入
                temp_path = _CONFIG_OVERRIDE_PATH + ".tmp"
                with open(temp_path, "w", encoding="utf-8") as f:
                    json.dump(override_data, f, ensure_ascii=False, indent=2)
                os.replace(temp_path, _CONFIG_OVERRIDE_PATH)

            # 3. 等待热加载生效（配置监听器会自动检测）
            time.sleep(1)  # 给文件监听器一点时间

            patch["applied"] = True
            patch["applied_at"] = time.time()
            patch["status"] = "applied"
            result["applied"] = True

            # ★第258批 刀2.2/2.3：效果验证到期点 + 七字段固定（沿用既有滚动面补键，不新建第二账本）
            _observe_s = _DEFAULT_OBSERVE_WINDOW_S
            patch["observe_window_s"] = _observe_s
            patch["effect_verify_due_at"] = time.time() + _observe_s
            patch["verify"] = "pending"            # 效果验证状态占位（到期扫描后写回 effect_result）
            patch["symptom"] = patch.get("reason", "")

            # 4. 记录历史
            with self._lock:
                self._applied_patches.append(patch)
                if patch in self._pending_patches:
                    self._pending_patches.remove(patch)
            self._save_history()
            # ★第258批 刀2.4②：同参数补丁互斥——应用后作废旧生效补丁（防非栈式回滚写中间态）
            with self._lock:
                for _old in self._applied_patches:
                    if (_old is not patch and _old.get("param") == patch["param"]
                            and _old.get("status") == "applied"):
                        _old["status"] = "superseded"
                        _old["superseded_by"] = patch.get("id")
            # ★P1: 记录参数变更日志
            try:
                import config as _cfg
                if hasattr(_cfg, 'log_config_change'):
                    _cfg.log_config_change(
                        param_name=patch["param"],
                        old_value=patch["old_value"],
                        new_value=patch["new_value"],
                        source=f"param_patch:{patch.get('source', 'unknown')}"
                    )
            except Exception as e:
                silent_exc(e, where="nucleus.evolution.ParamPatchManager::apply_patch L382", level="debug")

        except Exception as e:
            silent_exc(e, where="nucleus.evolution.ParamPatchManager::apply_patch L385", level="debug")
            result["error"] = str(e)
            patch["status"] = "failed"

        return result

    def verify_effect(self, patch: dict[str, Any],
                      baseline_metrics: dict[str, Any] | None = None,
                      wait_seconds: int = 30) -> dict[str, Any]:
        """验证补丁应用后的运行时效果

        类似代码补丁的运行时验证：
        1. 等待参数生效
        2. 收集应用后的指标
        3. 与基线对比
        4. 效果不佳建议回滚
        """
        result = {
            "patch_id": patch.get("id"),
            "effect_verified": False,
            "baseline": baseline_metrics,
            "post_metrics": None,
            "delta": None,
            "recommended": "keep",  # keep/rollback/observe
            "reason": "",
        }

        if not patch.get("applied"):
            result["reason"] = "补丁未应用，无法验证效果"
            return result

        # 等待参数生效并收集运行时指标
        time.sleep(min(wait_seconds, 5))  # 验证时最多等5秒，实际效果由后续监控完成

        # ★163批 刀7：灰度开关（PARAM_PATCH_EFFECT_VERIFY_ENABLED，默认 False）→
        #   开启时执行「真实效果验证」：复用既有 worker 验证链路（按名派发
        #   "verify_patch_effect_in_process"，不 import 封存模块），使 effect_verified
        #   反映真实结果而非硬编码 False；关闭时退化为原「待验证」桩（零行为变化）。
        import config as _cfg
        if getattr(_cfg, "PARAM_PATCH_EFFECT_VERIFY_ENABLED", False):
            from nucleus.reasoning.ReasoningWorkerPool import get_reasoning_pool
            try:
                _pool = get_reasoning_pool()
                _patch_info = {
                    "id": patch.get("id"),
                    "param": patch.get("param"),
                    "applied_at": patch.get("applied_at"),
                }
                _log_file = os.path.join(_PROJECT_ROOT, "logs", "pulse.log")
                _future = _pool.submit("verify_patch_effect_in_process", _patch_info, _log_file)
                _vres = _future.result(timeout=30)
                if _vres.get("error"):
                    result["effect_verified"] = False
                    patch["effect_verified"] = False
                    result["recommended"] = "observe"
                    result["reason"] = f"真实验证返回错误: {_vres.get('error')}"
                else:
                    _effect = _vres.get("effect", "unknown")
                    _rec = _vres.get("recommendation", "observe")
                    patch["effect_verified"] = True
                    patch["effect_result"] = _effect
                    patch["effect_verified_at"] = time.time()
                    patch["before_metrics"] = _vres.get("before_metrics", {})
                    patch["after_metrics"] = _vres.get("after_metrics", {})
                    # ★493.467 A191-3：验证指标写独立字段 verify_delta（dict），
                    #   不再覆盖 generate_patch 的数值参数 delta（旧读端按 dict 读
                    #   delta["errors"] 仍兼容；新读端优先 verify_delta）。
                    _raw_delta_ve = _vres.get("delta")
                    if isinstance(_raw_delta_ve, dict):
                        _vdelta_ve = dict(_raw_delta_ve)
                    elif isinstance(_raw_delta_ve, (int, float)) and not isinstance(_raw_delta_ve, bool):
                        _vdelta_ve = {"errors": _raw_delta_ve}
                    else:
                        _vdelta_ve = {}
                    patch["verify_delta"] = _vdelta_ve
                    result["effect_verified"] = True
                    result["recommended"] = _rec
                    result["post_metrics"] = patch["after_metrics"]
                    result["delta"] = _vdelta_ve
                    result["reason"] = f"已执行真实效果验证(effect={_effect}, recommended={_rec})"
            except Exception as _ve:
                # 真实验证执行异常 → 维持待验证态（不谎报为已验证）
                silent_exc(_ve, where="ParamPatchManager.verify_effect:real", level="debug")
                result["effect_verified"] = False
                patch["effect_verified"] = False
                result["recommended"] = "observe"
                result["reason"] = "真实验证执行异常，维持待验证态"
            return result

        # 标记为待验证（默认态：开关关闭，实际效果验证由框架的健康度比较完成）
        patch["effect_verified"] = False
        patch["effect_verify_scheduled_at"] = time.time()
        patch["baseline_metrics"] = baseline_metrics

        result["effect_verified"] = False
        result["recommended"] = "observe"
        result["reason"] = f"补丁已应用，将在{wait_seconds}秒后进行效果验证"

        return result

    def rollback_patch(self, patch: dict[str, Any]) -> dict[str, Any]:
        """回滚参数补丁（恢复旧值）"""
        result = {
            "patch_id": patch.get("id"),
            "rolled_back": False,
            "error": None,
        }

        try:
            # ★第258批 刀2.4①：回滚全体持锁，消除与并发 apply 的竞态
            with self._lock:
                from nucleus.data.m49472_utils import switch_on as _m49472_on2, load_json_for_update as _m49472_load2
                if _m49472_on2("ENABLE_M49470_CONFIG_OVERRIDE_ATOMIC", True):
                    from nucleus.data.atomic_io import (
                        atomic_update_json as _m49472_auj2, lock_for as _m49472_lf2,
                    )
                    os.makedirs(os.path.dirname(_CONFIG_OVERRIDE_PATH) or ".", exist_ok=True)
                    with _m49472_lf2(_CONFIG_OVERRIDE_PATH):
                        _ok_r, _cur_r, _cerr_r = _m49472_load2(_CONFIG_OVERRIDE_PATH)
                        if not _ok_r:
                            raise ValueError(f"config_override 损坏（已归档）: {_cerr_r}")
                        def _m49472_mut2(_d):
                            if not isinstance(_d, dict):
                                raise ValueError("config_override root not dict")
                            _rp = _d.get("RUNTIME_PARAMS")
                            if not isinstance(_rp, dict):
                                _rp = {}
                                _d["RUNTIME_PARAMS"] = _rp
                            old_override = patch.get("old_override_value")
                            if old_override is not None:
                                _rp[patch["param"]] = old_override
                            else:
                                _rp.pop(patch["param"], None)
                                _module_logger.warning(f" ParamPatchManager.rollback_patch: 补丁缺 old_override_value 键(param={patch.get('param')})，回滚退化为弹回默认(config)")
                            return _d
                        _wr2 = _m49472_auj2(
                            _CONFIG_OVERRIDE_PATH, _m49472_mut2, default={},
                            indent=2, ensure_ascii=False, explicit=True,
                            component="ParamPatchManager.rollback_patch")
                        if not _wr2.ok:
                            raise OSError(f"config_override 原子写失败: {_wr2.error}")
                else:
                    # 读取当前override
                    override_data = {}
                    if os.path.exists(_CONFIG_OVERRIDE_PATH):
                        override_data = safe_read_json(_CONFIG_OVERRIDE_PATH, default={})

                    # 恢复旧值
                    if "RUNTIME_PARAMS" in override_data:
                        old_override = patch.get("old_override_value")
                        if old_override is not None:
                            override_data["RUNTIME_PARAMS"][patch["param"]] = old_override
                        else:
                            # ★第258批 刀2.4③：缺键降级申报——回滚退化为弹回默认(config)
                            override_data["RUNTIME_PARAMS"].pop(patch["param"], None)
                            _module_logger.warning(f" ParamPatchManager.rollback_patch: 补丁缺 old_override_value 键(param={patch.get('param')})，回滚退化为弹回默认(config)")

                    # 原子写入
                    temp_path = _CONFIG_OVERRIDE_PATH + ".tmp"
                    with open(temp_path, "w", encoding="utf-8") as f:
                        json.dump(override_data, f, ensure_ascii=False, indent=2)
                    os.replace(temp_path, _CONFIG_OVERRIDE_PATH)

                # ★493.467 A191-1：状态更新与历史落盘纳入同一临界区（RLock 可重入），
                #   避免与并发 apply/rollback 的 _save_history 交错写出半态。
                patch["status"] = "rolled_back"
                patch["rolled_back_at"] = time.time()
                result["rolled_back"] = True
                self._save_history()
            # ★P1: 记录参数回滚日志
            try:
                import config as _cfg
                if hasattr(_cfg, 'log_config_change'):
                    _cfg.log_config_change(
                        param_name=patch["param"],
                        old_value=patch["new_value"],
                        new_value=patch["old_value"],
                        source="param_patch_rollback"
                    )
            except Exception as e:
                silent_exc(e, where="nucleus.evolution.ParamPatchManager::rollback_patch L472", level="debug")

        except Exception as e:
            silent_exc(e, where="nucleus.evolution.ParamPatchManager::rollback_patch L475", level="debug")
            result["error"] = str(e)

        return result

    def _get_current_value(self, param_name: str) -> Any:
        """获取参数当前值"""
        try:
            from config import RUNTIME_PARAMS
            return RUNTIME_PARAMS.get(param_name)
        except Exception as e:
            silent_exc(e, where="nucleus.evolution.ParamPatchManager::_get_current_value L485", level="debug")
            return None

    def _load_history(self):
        """加载补丁历史"""
        try:
            if os.path.exists(_PATCH_HISTORY_PATH):
                history = safe_read_json(_PATCH_HISTORY_PATH, default={})
                self._applied_patches = history.get("applied", [])[-100:]  # 保留最近100条
        except Exception as _e:
            silent_exc(_e, where="ParamPatchManager._load_history[424刀1]", level="debug")
            self._applied_patches = []

    def _save_history(self):
        """保存补丁历史"""
        try:
            # ★493.467 A191-1：RLock 可重入，统一在锁内做快照+落盘，
            #   避免与并发 apply/rollback 交错写同一临时文件。
            with self._lock:
                history = {
                    "applied": self._applied_patches[-100:],
                    "saved_at": time.time(),
                }
                from nucleus.data.m49472_utils import switch_on as _m49472_on3
                if _m49472_on3("ENABLE_M49470_CONFIG_OVERRIDE_ATOMIC", True):
                    from nucleus.data.atomic_io import atomic_write_json as _m49472_awj
                    _m49472_awj(_PATCH_HISTORY_PATH, history, indent=2,
                                ensure_ascii=False, explicit=True,
                                component="ParamPatchManager._save_history")
                else:
                    temp_path = _PATCH_HISTORY_PATH + ".tmp"
                    with open(temp_path, "w", encoding="utf-8") as f:
                        json.dump(history, f, ensure_ascii=False, indent=2)
                    os.replace(temp_path, _PATCH_HISTORY_PATH)
        except Exception as e:
            silent_exc(e, "ParamPatchManager.py:507:_save_history", level="warning")

    def get_pending_patches(self) -> list[dict[str, Any]]:
        """获取待处理补丁"""
        with self._lock:
            return list(self._pending_patches)

    def get_applied_patches(self, limit: int = 20) -> list[dict[str, Any]]:
        """获取已应用补丁"""
        with self._lock:
            return list(self._applied_patches[-limit:])

    def get_stats(self) -> dict[str, Any]:
        """获取补丁统计"""
        with self._lock:
            total = len(self._applied_patches)
            rolled_back = sum(1 for p in self._applied_patches if p.get("status") == "rolled_back")
            effective = sum(1 for p in self._applied_patches
                          if p.get("status") == "applied" and p.get("effect_verified"))
            _vt421 = int(getattr(self, "_verify_total", 0) or 0)
            _vu421 = int(getattr(self, "_verify_unjudged", 0) or 0)
            return {
                "pending": len(self._pending_patches),
                "total_applied": total,
                "rolled_back": rolled_back,
                "effective": effective,
                "success_rate": round(effective / max(1, total - rolled_back), 2) if total > rolled_back else 0,
                # ★421刀2：验证器判定率。`verify_unjudged / verify_total` 偏高说明
                #   独立进程一直在报 unknown（池不可用 / 日志窗口没样本），此时
                #   `effective` 不涨的原因是**验证没跑**，不是"补丁没用"。
                "verify_total": _vt421,
                "verify_unjudged": _vu421,
                "verify_judged_rate": (round(1 - _vu421 / _vt421, 3) if _vt421 else 0.0),
            }

    def auto_apply_pending(self, max_apply: int = _HARD_CAP, auto_verify: bool = True) -> dict[str, Any]:
        """★P1: 自动应用待处理的补丁（验证通过后自动应用）

        Args:
            max_apply: 本次最多应用的补丁数（压力均衡，避免一次应用过多）
            auto_verify: 是否自动进行效果验证调度

        Returns:
            应用结果统计
        """
        result = {
            "attempted": 0,
            "applied": 0,
            "rejected": 0,
            "failed": 0,
            "details": [],
        }

        with self._lock:
            pending = list(self._pending_patches)

        # ★第258批 刀2.1/2.5 + ★493.464 A188-3：SOP 硬闸 —— 批量追加令至多应用 1 条；
        #   仅“确有 pending 且请求超硬上限”才打 1 行 WARNING，pending 为空不刷告警。
        _requested = max_apply
        if _requested > _HARD_CAP:
            max_apply = min(_requested, _HARD_CAP)
            if pending:
                _module_logger.warning(
                    f" ParamPatchManager.auto_apply_pending: 批量指令被SOP硬闸截断，"
                    f"本轮仅应用{_HARD_CAP}条（请求{_requested}，pending={len(pending)}）")

        for patch in pending[:max_apply]:
            result["attempted"] += 1
            try:
                # 1. 验证补丁
                verify_result = self.verify_patch(patch)
                if not verify_result["verified"]:
                    patch["status"] = "rejected"
                    patch["reject_reason"] = "; ".join(verify_result["issues"])
                    result["rejected"] += 1
                    result["details"].append({
                        "patch_id": patch["id"],
                        "param": patch["param"],
                        "status": "rejected",
                        "reason": patch["reject_reason"],
                    })
                    # 从待处理列表移除
                    with self._lock:
                        if patch in self._pending_patches:
                            self._pending_patches.remove(patch)
                    continue

                # 2. 应用补丁
                apply_result = self.apply_patch(patch)
                if apply_result["applied"]:
                    result["applied"] += 1
                    result["details"].append({
                        "patch_id": patch["id"],
                        "param": patch["param"],
                        "old_value": patch["old_value"],
                        "new_value": patch["new_value"],
                        "status": "applied",
                    })

                    # 3. 调度效果验证
                    if auto_verify:
                        patch["effect_verify_scheduled"] = True
                        patch["effect_verify_scheduled_at"] = time.time()
                else:
                    result["failed"] += 1
                    result["details"].append({
                        "patch_id": patch["id"],
                        "param": patch["param"],
                        "status": "failed",
                        "error": apply_result.get("error"),
                    })

            except Exception as e:
                result["failed"] += 1
                # ★493.161 刀2 批1-A：单个补丁应用失败（状态已计入 failed）⇒ warning
                silent_exc(e, where="ParamPatchManager::auto_apply_pending.apply_one",
                     level="warning")
                result["details"].append({
                    "patch_id": patch.get("id"),
                    "param": patch.get("param"),
                    "status": "error",
                    "error": str(e),
                })

        return result

    def verify_applied_patches_effect(self, log_file: str | None = None,
                                       wait_after_apply: int = 60) -> dict[str, Any]:
        """★P1: 验证已应用补丁的运行时效果（分析日志对比前后指标）

        Args:
            log_file: 日志文件路径，默认logs/pulse.log
            wait_after_apply: 应用后等待多久才验证（秒）

        Returns:
            验证结果，含每个补丁的效果判定和回滚建议
        """
        import re as _re
        result = {
            "verified": 0,
            "effective": 0,
            "ineffective": 0,
            "rollback_recommended": 0,
            "details": [],
        }

        if log_file is None:
            log_file = os.path.join(_PROJECT_ROOT, "logs", "pulse.log")

        # 找出需要验证的补丁（已应用但未验证，且应用超过wait_after_apply秒）
        now = time.time()
        patches_to_verify = []
        with self._lock:
            for patch in self._applied_patches:
                _due = patch.get("effect_verify_due_at")
                # ★第258批 刀2.2②：到期触发新增 effect_verify_due_at 通道（与既有 applied_at+wait 并存）
                if (patch.get("status") == "applied"
                        and not patch.get("effect_verified")
                        and ((patch.get("applied_at")
                              and (now - patch["applied_at"]) > wait_after_apply)
                             or (_due is not None and now >= _due))):
                    patches_to_verify.append(patch)

        if not patches_to_verify:
            result["note"] = "没有需要验证的补丁"
            return result

        # 读取日志，统计补丁应用前后的关键指标
        try:
            if not os.path.exists(log_file):
                result["note"] = f"日志文件不存在: {log_file}"
                return result

            with open(log_file, encoding="utf-8", errors="ignore") as f:
                log_lines = f.readlines()

            # 解析日志时间戳
            def _parse_time(line):
                m = _re.match(r'(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})', line)
                if m:
                    from datetime import datetime
                    # ★421：日志时间戳是**本地墙钟**，naive 值调 `.timestamp()`
                    #   按本地时区解释 —— 与它比较的 `patch["applied_at"]` 来自
                    #   `time.time()`（epoch），同口径。加 tzinfo 会让整个
                    #   前后时间窗平移，属设计内，故不按规则建议补 tz。
                    return datetime.strptime(  # noqa: DTZ007
                        m.group(1), "%Y-%m-%d %H:%M:%S").timestamp()
                return None

            for patch in patches_to_verify:
                apply_time = patch.get("applied_at", now)
                before_errors = 0
                after_errors = 0
                before_warnings = 0
                after_warnings = 0

                for line in log_lines:
                    t = _parse_time(line)
                    if t is None:
                        continue
                    # ★主线第30批 T2：按真实级别标记判定（无标记时回退原宽松判据）
                    _lv30 = extract_log_level(line)
                    if t < apply_time - 300 and t > apply_time - 600:  # 应用前5-10分钟
                        if (_lv30 in ("ERROR", "CRITICAL")) if _lv30 else ("ERROR" in line):
                            before_errors += 1
                        if (_lv30 == "WARNING") if _lv30 else ("WARNING" in line):
                            before_warnings += 1
                    elif t > apply_time + 30 and t < apply_time + 330:  # 应用后0.5-5.5分钟
                        if (_lv30 in ("ERROR", "CRITICAL")) if _lv30 else ("ERROR" in line):
                            after_errors += 1
                        if (_lv30 == "WARNING") if _lv30 else ("WARNING" in line):
                            after_warnings += 1

                # 效果判定
                error_delta = after_errors - before_errors
                warning_delta = after_warnings - before_warnings

                if error_delta < 0:
                    effect = "effective"
                    result["effective"] += 1
                    patch["effect_verified"] = True
                    patch["effect_result"] = "effective"
                    patch["error_reduction"] = abs(error_delta)
                elif error_delta == 0 and warning_delta <= 0:
                    effect = "neutral"
                    result["effective"] += 1  # 中性也算有效（没有恶化）
                    patch["effect_verified"] = True
                    patch["effect_result"] = "neutral"
                else:
                    effect = "ineffective"
                    result["ineffective"] += 1
                    patch["effect_verified"] = True
                    patch["effect_result"] = "ineffective"
                    patch["error_increase"] = error_delta

                    # 错误增加超过5条，建议回滚
                    if error_delta > 5:
                        patch["rollback_recommended"] = True
                        result["rollback_recommended"] += 1

                result["verified"] += 1
                # ★第258批 刀2.2②：recommended 写回补丁（验证结论回流，补足原 effect_verify_scheduled 无消费方）
                patch["recommended"] = patch.get("effect_result", "observe")
                result["details"].append({
                    "patch_id": patch["id"],
                    "param": patch["param"],
                    "effect": effect,
                    "before_errors": before_errors,
                    "after_errors": after_errors,
                    "before_warnings": before_warnings,
                    "after_warnings": after_warnings,
                    "rollback_recommended": patch.get("rollback_recommended", False),
                })

            self._save_history()

        except Exception as e:
            silent_exc(e, where="nucleus/evolution/ParamPatchManager.py::verify_applied_patches_effect.840", level="debug")
            result["error"] = str(e)

        return result

    def auto_rollback_ineffective(self) -> dict[str, Any]:
        """★P1: 自动回滚效果不佳的补丁"""
        result = {
            "rolled_back": 0,
            "details": [],
        }
        with self._lock:
            for patch in self._applied_patches:
                if patch.get("rollback_recommended") and patch.get("status") == "applied":
                    rollback_result = self.rollback_patch(patch)
                    if rollback_result["rolled_back"]:
                        result["rolled_back"] += 1
                        result["details"].append({
                            "patch_id": patch["id"],
                            "param": patch["param"],
                            "reason": "效果不佳，自动回滚",
                        })
        return result

    def verify_effect_in_process(self, log_file: str | None = None,
                                  max_patches: int = 5) -> dict[str, Any]:
        """★P1: 使用独立进程验证补丁效果（不阻塞主进程）。

        利用ReasoningWorkerPool在独立进程中分析日志，
        对比补丁应用前后的关键指标，判定效果。

        Args:
            log_file: 日志文件路径
            max_patches: 最多验证的补丁数

        Returns:
            验证结果统计
        """
        result = {
            "submitted": 0,
            "completed": 0,
            "effective": 0,
            "degraded": 0,
            "rollback_recommended": 0,
            "details": [],
            "error": None,
        }

        try:
            # 找出需要验证的补丁
            now = time.time()
            patches_to_verify = []
            with self._lock:
                for patch in self._applied_patches:
                    if (patch.get("status") == "applied"
                            and not patch.get("effect_verified")
                            # ★421刀2：判不出结果的补丁不无限重试（见常量注释）
                            and int(patch.get("effect_unjudged", 0) or 0)
                            < _M421_MAX_UNJUDGED_RETRY
                            and patch.get("applied_at")
                            and (now - patch["applied_at"]) > 60):
                        patches_to_verify.append(patch)
                        if len(patches_to_verify) >= max_patches:
                            break

            if not patches_to_verify:
                result["note"] = "没有需要验证的补丁"
                return result

            result["submitted"] = len(patches_to_verify)

            # 尝试使用ReasoningWorkerPool（独立进程）
            try:
                from nucleus.reasoning.ReasoningWorkerPool import get_reasoning_pool
                pool = get_reasoning_pool()

                # 提交验证任务到独立进程
                futures = []
                for patch in patches_to_verify:
                    patch_info = {
                        "id": patch.get("id"),
                        "param": patch.get("param"),
                        "applied_at": patch.get("applied_at"),
                    }
                    future = pool.submit(
                        "verify_patch_effect_in_process",
                        patch_info,
                        log_file,
                    )
                    futures.append((patch, future))

                # 等待结果（带超时，避免阻塞）
                for patch, future in futures:
                    try:
                        verify_result = future.result(timeout=30)  # 30秒超时
                        result["completed"] += 1

                        # 更新补丁状态
                        effect = verify_result.get("effect", "unknown")
                        recommendation = verify_result.get("recommendation", "observe")
                        # ★421刀2：`unknown`/None/空串 = **独立进程没判出来**
                        #   （ParamPatchEffectVerifier 的初始值就是 "unknown"，异常早退
                        #   时也停在初始值）。原实现无条件写 True，等于"没验证也算验证过"，
                        #   把 `get_stats()["effective"]`（已应用且已验证）整体抬高。
                        #   ★为什么不把 `uncertain` 一起算未判定：`uncertain` 是日志对比
                        #   **算完了**之后的明确分类（error_delta==0 且 warning_delta>0），
                        #   与"根本没算出结果"不是一回事。
                        _unjudged421 = effect in (None, "unknown", "")
                        patch["effect_verified"] = not _unjudged421
                        self._verify_total = int(getattr(self, "_verify_total", 0)) + 1
                        if _unjudged421:
                            self._verify_unjudged = int(
                                getattr(self, "_verify_unjudged", 0)) + 1
                            # 逐补丁重试计数：防止同一补丁每轮重验（见常量注释）
                            patch["effect_unjudged"] = int(
                                patch.get("effect_unjudged", 0) or 0) + 1
                        patch["effect_result"] = effect
                        patch["effect_verified_at"] = time.time()
                        patch["before_metrics"] = verify_result.get("before_metrics", {})
                        patch["after_metrics"] = verify_result.get("after_metrics", {})
                        # ★493.467 A191-3：验证指标写独立 verify_delta（dict 统一形态），
                        #   不再把数值 delta 覆盖成 dict 导致旧读端崩溃。
                        _raw_delta = verify_result.get("delta")
                        if isinstance(_raw_delta, dict):
                            _vdelta = dict(_raw_delta)
                        elif isinstance(_raw_delta, (int, float)) and not isinstance(_raw_delta, bool):
                            _vdelta = {"errors": _raw_delta}
                        else:
                            _vdelta = {}
                        patch["verify_delta"] = _vdelta

                        if effect in ("significantly_improved", "improved", "neutral"):
                            result["effective"] += 1
                        elif effect in ("significantly_degraded", "degraded"):
                            result["degraded"] += 1
                            if recommendation == "rollback":
                                patch["rollback_recommended"] = True
                                result["rollback_recommended"] += 1

                        result["details"].append({
                            "patch_id": patch["id"],
                            "param": patch["param"],
                            "effect": effect,
                            "recommendation": recommendation,
                            "error_delta": _vdelta.get("errors", 0),
                        })
                    except Exception as _fe:
                        # ★493.161 刀2 批1-A：效果验证超时/异常（进 details 但不吭声）⇒ warning
                        silent_exc(_fe, where="ParamPatchManager::verify_effect_in_process.timeout",
                             level="warning")
                        result["details"].append({
                            "patch_id": patch.get("id"),
                            "param": patch.get("param"),
                            "effect": "timeout",
                            "error": str(_fe),
                        })

                self._save_history()

            except Exception as _pe:
                # ReasoningWorkerPool不可用，回退到主进程验证
                result["error"] = f"独立进程验证失败，回退主进程: {_pe}"
                # ★493.161 刀2 批1-A：独立进程验证失败后回退（有副作用）⇒ warning
                silent_exc(_pe, where="ParamPatchManager::verify_effect_in_process.fallback",
                     level="warning")
                fallback_result = self.verify_applied_patches_effect(log_file=log_file)
                result.update(fallback_result)

        except Exception as e:
            result["error"] = str(e)
            # ★493.161 刀2 批1-A：效果验证整体异常（结果不可信）⇒ warning
            silent_exc(e, where="ParamPatchManager::verify_effect_in_process.error",
                       level="warning")

        return result


    def start_auto_apply(self, interval: int = 300, initial_delay: float = 0.0):
        """★P1: 启动后台自动应用线程。

        ★主线第61批 T2/P1：新增 initial_delay（首跑延迟，秒）。
          根因：__init__ 中 _last_auto_apply = 0.0 → 首轮 `now - 0` 远超 interval
                → **首次立即触发**，恰与启动高峰期的第30次心跳（4 个任务重叠）撞车。
          修法：把「已等待时长」预置为 interval - initial_delay，使首跑恰好落在
                initial_delay 秒之后；initial_delay=0 时回到「立即首跑」（零回归）。
        """
        if self._auto_apply_running:
            return
        self._auto_apply_interval = interval
        self._auto_apply_running = True
        try:
            _delay = max(0.0, float(initial_delay or 0.0))
        except (TypeError, ValueError) as _e_dly:
            # ★493.161 刀2 批1-A：initial_delay 类型非法（降级为 0，不影响主流程）⇒ warning
            silent_exc(_e_dly, where="ParamPatchManager::start_auto_apply.delay",
                 level="warning")
            _delay = 0.0
        try:
            self._last_auto_apply = time.time() - float(interval) + _delay
        except (TypeError, ValueError) as _e_ts:
            # ★493.161 刀2 批1-A：interval 类型非法（上次应用时刻降级为 0）⇒ warning
            silent_exc(_e_ts, where="ParamPatchManager::start_auto_apply.last_ts",
                 level="warning")
            self._last_auto_apply = 0.0
        self._auto_apply_thread = threading.Thread(
            target=self._auto_apply_loop, daemon=True, name="ParamPatchAutoApply")
        self._auto_apply_thread.start()
        # ★493.342 A75：线程已 start 成功，此后的日志绝不能反向把管理器打死。
        #   旧行为：这行抛 NameError → 冒到 main.py:764 → param_patch_manager=None，
        #   但线程还活着 ⇒ 孤儿线程，无人能 stop_auto_apply，只能靠 daemon 被硬杀。
        try:
            _module_logger.info(f"[ParamPatchManager] 后台自动应用线程已启动（间隔{interval}秒，首跑延迟{_delay:.0f}秒）")
        except Exception as _e_log_start:
            silent_exc(_e_log_start, where="ParamPatchManager::start_auto_apply.log", level="debug")

    def stop_auto_apply(self):
        """★P1: 停止后台自动应用线程。"""
        self._auto_apply_running = False
        if self._auto_apply_thread and self._auto_apply_thread.is_alive():
            self._auto_apply_thread.join(timeout=5)
        try:
            _module_logger.info("[ParamPatchManager] 后台自动应用线程已停止")
        except Exception as _e_log_stop:
            silent_exc(_e_log_stop, where="ParamPatchManager::stop_auto_apply.log", level="debug")

    def _auto_apply_loop(self):
        """★P1: 后台自动应用循环。"""
        while self._auto_apply_running:
            try:
                now = time.time()
                if now - self._last_auto_apply >= self._auto_apply_interval:
                    self._last_auto_apply = now
                    # 0. 先检测补丁冲突并自动解决
                    conflict_result = self.detect_patch_conflicts()
                    if conflict_result.get("total_conflicts", 0) > 0:
                        _module_logger.info(f"[ParamPatchManager] 检测到{conflict_result['total_conflicts']}个冲突，"
                              f"自动解决{conflict_result.get('auto_resolved', 0)}个")
                    # 1. 自动应用待处理补丁（按优先级排序）
                    apply_result = self.auto_apply_pending(max_apply=_HARD_CAP, auto_verify=True)
                    if apply_result.get("applied", 0) > 0:
                        _module_logger.info(f"[ParamPatchManager] 自动应用了{apply_result['applied']}个参数补丁")
                    # 2. 验证已应用补丁的效果（优先使用独立进程，不阻塞主进程）
                    effect_result = self.verify_effect_in_process()
                    if effect_result.get("completed", 0) > 0:
                        _module_logger.info(f"[ParamPatchManager] 独立进程验证了{effect_result['completed']}个补丁效果，"
                              f"有效{effect_result['effective']}个，降级{effect_result['degraded']}个，"
                              f"建议回滚{effect_result['rollback_recommended']}个")
                    elif effect_result.get("submitted", 0) > 0:
                        _module_logger.info(f"[ParamPatchManager] 已提交{effect_result['submitted']}个补丁到独立进程验证")
                    # 3. 自动回滚效果不佳的补丁
                    rollback_result = self.auto_rollback_ineffective()
                    if rollback_result.get("rolled_back", 0) > 0:
                        _module_logger.info(f"[ParamPatchManager] 自动回滚了{rollback_result['rolled_back']}个无效补丁")

                    # 4. 每10次循环学习一次历史补丁效果（约50分钟）
                    # ★7-1/P1-13：懒初始化与自增同处一个临界区，
                    #   否则两个线程可能各自初始化一次，计数被重置。
                    with self._lock:
                        if not hasattr(self, '_learn_counter'):
                            self._learn_counter = 0
                        self._learn_counter += 1
                    if self._learn_counter % 10 == 0:
                        learn_result = self.learn_from_history()
                        if learn_result.get("recommendations"):
                            _module_logger.info(f"[ParamPatchManager] 历史学习: {len(learn_result['recommendations'])}条优化建议")
                            for rec in learn_result["recommendations"][:3]:
                                _module_logger.info(f"  - {rec}")
                        # 动态调整参数安全范围
                        range_result = self.adjust_safe_ranges_from_history()
                        if range_result.get("adjusted", 0) > 0:
                            _module_logger.info(f"[ParamPatchManager] 安全范围动态调整: "
                                  f"扩展{len(range_result.get('expanded', []))}个，"
                                  f"收缩{len(range_result.get('contracted', []))}个")
                        # ★P1: 生成参数分析报告（HTML可视化）
                        try:
                            from nucleus.evolution.ParamAnalysisReport import (
                                generate_report,
                            )
                            report_path = generate_report()
                            _module_logger.info(f"[ParamPatchManager] 参数分析报告已生成: {report_path}")
                        except Exception as report_e:
                            _module_logger.info(f"[ParamPatchManager] 报告生成失败: {report_e}")
            except Exception as e:
                _module_logger.info(f"[ParamPatchManager] 自动应用循环异常: {e}")
            # 睡眠（分段睡眠，便于快速停止）
            for _ in range(self._auto_apply_interval):
                if not self._auto_apply_running:
                    break
                time.sleep(1)

    def learn_from_history(self, min_samples: int = 5) -> dict[str, Any]:
        """★P1: 从历史补丁中学习最优参数组合。

        分析已应用补丁的效果，找出：
        1. 哪些参数调整最有效（错误减少最多）
        2. 哪些参数调整经常失败（需要回滚）
        3. 参数调整的最优方向和幅度
        4. 生成参数优化建议

        Args:
            min_samples: 最小样本数

        Returns:
            学习结果 {best_params, worst_params, recommendations, stats}
        """
        result = {
            "total_patches": 0,
            "effective_patches": 0,
            "rolled_back_patches": 0,
            "best_params": [],
            "worst_params": [],
            "recommendations": [],
            "stats": {},
        }

        try:
            with self._lock:
                applied = [p for p in self._applied_patches if p.get("effect_verified")]

            result["total_patches"] = len(applied)
            result["effective_patches"] = sum(1 for p in applied
                                              if p.get("effect_result") in
                                              ("significantly_improved", "improved", "neutral"))
            result["rolled_back_patches"] = sum(1 for p in applied
                                                 if p.get("status") == "rolled_back")

            if len(applied) < min_samples:
                result["note"] = f"样本不足（{len(applied)}<{min_samples}），暂不生成学习建议"
                return result

            # 按参数名分组统计
            param_stats = {}
            for patch in applied:
                param = patch.get("param", "unknown")
                if param not in param_stats:
                    param_stats[param] = {
                        "total": 0,
                        "effective": 0,
                        "rolled_back": 0,
                        "total_error_reduction": 0,
                        "deltas": [],
                    }
                param_stats[param]["total"] += 1
                if patch.get("effect_result") in ("significantly_improved", "improved", "neutral"):
                    param_stats[param]["effective"] += 1
                if patch.get("status") == "rolled_back":
                    param_stats[param]["rolled_back"] += 1
                _delta_err = _a191_delta_errors(patch)
                if _delta_err is not None:
                    param_stats[param]["total_error_reduction"] -= _delta_err  # 负数表示错误减少
                    param_stats[param]["deltas"].append(_delta_err)

            # 计算每个参数的成功率和平均效果
            param_effectiveness = []
            for param, stats in param_stats.items():
                if stats["total"] > 0:
                    success_rate = stats["effective"] / stats["total"]
                    avg_error_reduction = (stats["total_error_reduction"] / stats["total"]
                                          if stats["total"] > 0 else 0)
                    param_effectiveness.append({
                        "param": param,
                        "success_rate": round(success_rate, 2),
                        "avg_error_reduction": round(avg_error_reduction, 2),
                        "total": stats["total"],
                        "rolled_back": stats["rolled_back"],
                    })

            # 排序：成功率降序
            param_effectiveness.sort(key=lambda x: x["success_rate"], reverse=True)

            result["best_params"] = param_effectiveness[:5]  # 最有效的5个参数
            result["worst_params"] = param_effectiveness[-5:] if len(param_effectiveness) >= 5 else param_effectiveness
            result["stats"] = {
                "overall_success_rate": round(result["effective_patches"] / max(1, result["total_patches"]), 2),
                "rollback_rate": round(result["rolled_back_patches"] / max(1, result["total_patches"]), 2),
                "unique_params": len(param_stats),
            }

            # 生成优化建议
            for p in param_effectiveness[:3]:
                if p["success_rate"] >= 0.7:
                    result["recommendations"].append(
                        f"参数'{p['param']}'调整成功率{p['success_rate']:.0%}，"
                        f"平均减少错误{p['avg_error_reduction']:.1f}，建议继续使用此调整方向")
            for p in param_effectiveness[-3:]:
                if p["success_rate"] < 0.3 and p["total"] >= 3:
                    result["recommendations"].append(
                        f"参数'{p['param']}'调整成功率仅{p['success_rate']:.0%}，"
                        f"建议调整幅度或暂停此参数的自动调整")

        except Exception as e:
            silent_exc(e, where="nucleus/evolution/ParamPatchManager.py::learn_from_history.1197", level="debug")
            result["error"] = str(e)

        return result

    def get_optimal_params(self) -> dict[str, Any]:
        """★P1: 获取当前最优参数配置（基于历史学习）。

        Returns:
            最优参数配置字典 {param: best_value}
        """
        optimal = {}
        try:
            with self._lock:
                applied = [p for p in self._applied_patches
                          if p.get("effect_verified")
                          and p.get("effect_result") in ("significantly_improved", "improved")]

            # 对每个参数，找到效果最好的调整值
            param_best = {}
            for patch in applied:
                param = patch.get("param")
                if not param:
                    continue
                new_value = patch.get("new_value")
                _delta_err = _a191_delta_errors(patch)
                delta = _delta_err if _delta_err is not None else 0.0
                if param not in param_best or delta < param_best[param]["delta"]:
                    param_best[param] = {"value": new_value, "delta": delta}

            for param, info in param_best.items():
                optimal[param] = info["value"]

        except Exception as e:
            silent_exc(e, where="nucleus.evolution.ParamPatchManager::get_optimal_params L1105", level="debug")

        return optimal

    def adjust_safe_ranges_from_history(self, min_samples: int = 10) -> dict[str, Any]:
        """★P1: 根据历史学习结果动态调整参数安全范围。

        分析历史补丁的效果，自动扩展或收缩参数的安全范围：
        - 如果某参数的调整总是有效且幅度较大，扩展安全范围
        - 如果某参数的调整经常失败，收缩安全范围

        Args:
            min_samples: 最小样本数

        Returns:
            调整结果 {adjusted_ranges, stats}
        """
        result = {
            "adjusted": 0,
            "expanded": [],
            "contracted": [],
            "stats": {},
        }

        try:
            with self._lock:
                applied = [p for p in self._applied_patches if p.get("effect_verified")]

            if len(applied) < min_samples:
                result["note"] = f"样本不足（{len(applied)}<{min_samples}）"
                return result

            # 按参数分组
            param_deltas = {}
            for patch in applied:
                param = patch.get("param")
                if not param or param not in _PARAM_SAFE_RANGES:
                    continue
                delta = patch.get("delta")
                if delta is None:
                    continue
                _mag = _a191_patch_magnitude(patch)
                if _mag is None:
                    continue
                effective = patch.get("effect_result") in ("significantly_improved", "improved", "neutral")
                if param not in param_deltas:
                    param_deltas[param] = {"effective": [], "ineffective": []}
                if effective:
                    param_deltas[param]["effective"].append(_mag)
                else:
                    param_deltas[param]["ineffective"].append(_mag)

            # 动态调整安全范围
            for param, deltas in param_deltas.items():
                if len(deltas["effective"]) + len(deltas["ineffective"]) < 3:
                    continue

                current_min, current_max = _PARAM_SAFE_RANGES[param]
                current_range = current_max - current_min

                # 计算有效调整的平均幅度
                if deltas["effective"]:
                    avg_effective_delta = sum(deltas["effective"]) / len(deltas["effective"])
                else:
                    avg_effective_delta = 0

                # 计算无效调整的平均幅度
                if deltas["ineffective"]:
                    avg_ineffective_delta = sum(deltas["ineffective"]) / len(deltas["ineffective"])
                else:
                    avg_ineffective_delta = 0

                # 如果有效调整幅度大于当前范围的50%，扩展范围
                if avg_effective_delta > current_range * 0.5 and len(deltas["effective"]) >= 3:
                    expansion = avg_effective_delta * 0.5
                    if isinstance(current_min, int):
                        new_min = max(0, int(current_min - expansion))
                        new_max = int(current_max + expansion)
                    else:
                        new_min = max(0.0, current_min - expansion)
                        new_max = current_max + expansion
                    # ★493.473补正 P2-1：范围表只读；扩张/收缩只写 proposed 不改表
                    result.setdefault("proposed", []).append(
                        {"param": param, "action": "expand",
                         "new_range": [new_min, new_max]})
                    result["expanded"].append({
                        "param": param,
                        "old_range": [current_min, current_max],
                        "new_range": [new_min, new_max],
                        "reason": f"有效调整平均幅度{avg_effective_delta:.2f}超过当前范围50%",
                    })
                    result["adjusted"] += 1

                # 如果无效调整幅度大于有效调整幅度，收缩范围
                elif (avg_ineffective_delta > avg_effective_delta * 1.5
                      and len(deltas["ineffective"]) >= 3):
                    contraction = avg_ineffective_delta * 0.3
                    if isinstance(current_min, int):
                        new_min = int(current_min + contraction)
                        new_max = max(new_min + 1, int(current_max - contraction))
                    else:
                        new_min = current_min + contraction
                        new_max = max(new_min + 0.01, current_max - contraction)
                    # ★493.473补正 P2-1：范围表只读；扩张/收缩只写 proposed 不改表
                    result.setdefault("proposed", []).append(
                        {"param": param, "action": "contract",
                         "new_range": [new_min, new_max]})
                    result["contracted"].append({
                        "param": param,
                        "old_range": [current_min, current_max],
                        "new_range": [new_min, new_max],
                        "reason": f"无效调整平均幅度{avg_ineffective_delta:.2f}是有效调整的1.5倍以上",
                    })
                    result["adjusted"] += 1

            result["stats"] = {
                "total_params_analyzed": len(param_deltas),
                "expanded_count": len(result["expanded"]),
                "contracted_count": len(result["contracted"]),
            }

        except Exception as e:
            silent_exc(e, where="nucleus/evolution/ParamPatchManager.py::adjust_safe_ranges_from_history.1342", level="debug")
            result["error"] = str(e)

        return result

    def prioritize_pending_patches(self) -> list[dict[str, Any]]:
        """★P1: 对待处理补丁进行优先级排序。

        排序规则：
        1. 高优先级参数（影响核心功能）优先
        2. 历史成功率高的参数调整优先
        3. 调整幅度小的优先（更安全）
        4. 新发现的问题优先

        Returns:
            排序后的待处理补丁列表
        """
        # 高优先级参数（影响核心功能）
        # ★A-9：search_quality_threshold 已移除（死参数清理）
        _high_priority_params = {
            "llm_remediation_threshold", "output_relevance_threshold",
            "stomach_purity_threshold",
            "knowledge_min_similarity", "parallel_max_workers",
        }

        def _priority_score(patch):
            score = 0
            param = patch.get("param", "")
            # 1. 高优先级参数 +50分
            if param in _high_priority_params:
                score += 50
            # 2. 历史成功率（从已应用补丁中统计）
            with self._lock:
                same_param_applied = [p for p in self._applied_patches
                                     if p.get("param") == param and p.get("effect_verified")]
            if same_param_applied:
                success_count = sum(1 for p in same_param_applied
                                   if p.get("effect_result") in
                                   ("significantly_improved", "improved", "neutral"))
                success_rate = success_count / len(same_param_applied)
                score += int(success_rate * 30)  # 最多30分
            # 3. 调整幅度小的优先（最多20分）
            old_val = patch.get("old_value", 0)
            new_val = patch.get("new_value", 0)
            if isinstance(old_val, (int, float)) and isinstance(new_val, (int, float)) and old_val != 0:
                change_ratio = abs(new_val - old_val) / abs(old_val)
                score += max(0, 20 - int(change_ratio * 40))  # 变化越小分数越高
            # 4. 新发现的问题优先（最多10分）
            if patch.get("is_new_issue", False):
                score += 10
            return score

        with self._lock:
            pending = list(self._pending_patches)

        pending.sort(key=_priority_score, reverse=True)
        return pending

    def detect_patch_conflicts(self) -> dict[str, Any]:
        """★P1: 检测待处理补丁之间的冲突。

        冲突类型：
        1. 同一参数有多个待处理补丁（方向相反或重复）
        2. 相关参数的调整方向矛盾（如同时增加和减少搜索频率）
        3. 参数调整超出安全范围

        Returns:
            冲突检测结果 {conflicts, resolved, details}
        """
        result = {
            "total_conflicts": 0,
            "same_param_conflicts": [],
            "related_param_conflicts": [],
            "out_of_range": [],
            "auto_resolved": 0,
            "details": [],
        }

        try:
            with self._lock:
                pending = list(self._pending_patches)

            # 1. 同一参数有多个待处理补丁
            param_patches = {}
            for patch in pending:
                param = patch.get("param")
                if param not in param_patches:
                    param_patches[param] = []
                param_patches[param].append(patch)

            for param, patches in param_patches.items():
                if len(patches) > 1:
                    # 检查方向是否相反
                    directions = set()
                    for p in patches:
                        old_val = p.get("old_value", 0)
                        new_val = p.get("new_value", 0)
                        if isinstance(old_val, (int, float)) and isinstance(new_val, (int, float)):
                            if new_val > old_val:
                                directions.add("increase")
                            elif new_val < old_val:
                                directions.add("decrease")
                            else:
                                directions.add("same")

                    if len(directions) > 1:
                        conflict = {
                            "param": param,
                            "patch_count": len(patches),
                            "directions": list(directions),
                            "patch_ids": [p.get("id") for p in patches],
                            "resolution": "保留最新的补丁，删除旧的",
                        }
                        result["same_param_conflicts"].append(conflict)
                        result["total_conflicts"] += 1
                        # 自动解决：保留最新的补丁
                        patches.sort(key=lambda x: x.get("created_at", 0), reverse=True)
                        for old_patch in patches[1:]:
                            if old_patch in self._pending_patches:
                                self._pending_patches.remove(old_patch)
                                result["auto_resolved"] += 1
                    else:
                        # 方向相同，合并为一个补丁（取最大调整幅度）
                        patches.sort(key=lambda x: abs(x.get("new_value", 0) - x.get("old_value", 0)),
                                    reverse=True)
                        for old_patch in patches[1:]:
                            if old_patch in self._pending_patches:
                                self._pending_patches.remove(old_patch)
                                result["auto_resolved"] += 1

            # 2. 相关参数的调整方向矛盾
            # ★A-9：stomach_min_keywords 已移除（死参数），相关组只剩纯度单参数，整组删除
            _related_param_groups = [
                {"search_cooldown_seconds", "search_max_per_hour"},  # 冷却增加应该减少频率
                {"parallel_max_workers", "parallel_task_timeout"},  # 工作线程增加应该减少超时
            ]
            for group in _related_param_groups:
                group_patches = [p for p in pending if p.get("param") in group]
                if len(group_patches) >= 2:
                    # 检查方向是否矛盾
                    directions = {}
                    for p in group_patches:
                        param = p.get("param")
                        old_val = p.get("old_value", 0)
                        new_val = p.get("new_value", 0)
                        if isinstance(old_val, (int, float)) and isinstance(new_val, (int, float)):
                            directions[param] = "increase" if new_val > old_val else "decrease"

                    # 简单的矛盾检测：如果冷却增加但频率也增加，可能矛盾
                    if ("search_cooldown_seconds" in directions and
                            "search_max_per_hour" in directions):
                        if (directions["search_cooldown_seconds"] == "increase" and
                                directions["search_max_per_hour"] == "increase"):
                            result["related_param_conflicts"].append({
                                "params": ["search_cooldown_seconds", "search_max_per_hour"],
                                "issue": "冷却时间和搜索频率同时增加，可能矛盾",
                                "resolution": "建议人工审核",
                            })
                            result["total_conflicts"] += 1

            # 3. 参数调整超出安全范围
            for patch in pending:
                param = patch.get("param")
                new_val = patch.get("new_value")
                if param in _PARAM_SAFE_RANGES and new_val is not None:
                    min_val, max_val = _PARAM_SAFE_RANGES[param]
                    if isinstance(new_val, (int, float)):
                        if new_val < min_val or new_val > max_val:
                            result["out_of_range"].append({
                                "patch_id": patch.get("id"),
                                "param": param,
                                "new_value": new_val,
                                "safe_range": [min_val, max_val],
                                "resolution": "自动裁剪到安全范围",
                            })
                            result["total_conflicts"] += 1
                            # 自动裁剪
                            patch["new_value"] = max(min_val, min(max_val, new_val))
                            result["auto_resolved"] += 1

            self._save_history()

        except Exception as e:
            silent_exc(e, where="nucleus/evolution/ParamPatchManager.py::detect_patch_conflicts.1524", level="debug")
            result["error"] = str(e)

        return result

    def run_ab_test(self, param_name: str, control_value: Any = None,
                    experiment_value: Any = None,
                    log_file: str | None = None) -> dict[str, Any]:
        """★P1: 运行参数AB测试（利用独立进程对比不同参数配置的效果）。"""
        result = {
            "test_id": f"ab_{int(time.time())}",
            "param_name": param_name,
            "status": "pending",
            "result": None,
            "error": None,
        }
        try:
            if control_value is None:
                try:
                    import config as _cfg
                    _rp = getattr(_cfg, 'RUNTIME_PARAMS', {})
                    control_value = _rp.get(param_name)
                except Exception as _e_rp:
                    # ★493.161 刀2 批1-A：读 RUNTIME_PARAMS 失败（当前值未知）⇒ warning
                    silent_exc(_e_rp, where="ParamPatchManager::run_ab_test.read_param",
                         level="warning")
                    control_value = None
            if control_value is None:
                result["error"] = f"参数'{param_name}'不存在或无法获取当前值"
                return result
            if experiment_value is None:
                if isinstance(control_value, (int, float)):
                    experiment_value = control_value * 1.2
                    if isinstance(control_value, int):
                        experiment_value = int(experiment_value)
                elif isinstance(control_value, bool):
                    experiment_value = not control_value
                else:
                    result["error"] = f"参数'{param_name}'类型不支持自动生成实验组"
                    return result
            try:
                from nucleus.reasoning.ReasoningWorkerPool import get_reasoning_pool
                pool = get_reasoning_pool()
                test_config = {
                    "test_id": result["test_id"],
                    "param_name": param_name,
                    "control_value": control_value,
                    "experiment_value": experiment_value,
                    "log_file": log_file,
                }
                future = pool.submit("run_ab_test_in_process", test_config)
                ab_result = future.result(timeout=TIMEOUT_CONFIG['llm_call'])
                result["status"] = "completed"
                result["result"] = ab_result
                result["control_value"] = control_value
                result["experiment_value"] = experiment_value
                if ab_result.get("winner") == "experiment" and ab_result.get("statistically_significant"):
                    patch = self.generate_patch(
                        param_name=param_name,
                        new_value=experiment_value,
                        reason=f"AB测试验证：提升{ab_result.get('improvement', 0):.1f}%",
                        source="ab_test",
                    )
                    if patch:
                        result["auto_patch_generated"] = True
                        result["patch_id"] = patch.get("id")
            except Exception as _pe:
                result["error"] = f"独立进程AB测试失败，回退主进程: {_pe}"
                # ★493.161 刀2 批1-A：AB 测试独立进程失败后回退（有副作用）⇒ warning
                silent_exc(_pe, where="ParamPatchManager::run_ab_test.fallback",
                     level="warning")
                from nucleus.evolution.ParamABTestEngine import run_ab_test_in_process
                test_config = {
                    "test_id": result["test_id"],
                    "param_name": param_name,
                    "control_value": control_value,
                    "experiment_value": experiment_value,
                    "log_file": log_file,
                }
                ab_result = run_ab_test_in_process(test_config)
                result["status"] = "completed"
                result["result"] = ab_result
        except Exception as e:
            result["error"] = str(e)
            # ★493.161 刀2 批1-A：AB 测试整体异常（结果不可信）⇒ warning
            silent_exc(e, where="ParamPatchManager::run_ab_test.error", level="warning")
        return result

    def run_batch_ab_tests(self, param_names: list[str],
                            log_file: str | None = None) -> dict[str, Any]:
        """★P1: 批量运行多个参数的AB测试。"""
        results = {}
        for param_name in param_names:
            try:
                result = self.run_ab_test(param_name, log_file=log_file)
                results[param_name] = result
            except Exception as e:
                results[param_name] = {"error": str(e)}
                # ★493.161 刀2 批1-A：单个参数 AB 测试失败（批量结果缺项）⇒ warning
                silent_exc(e, where="ParamPatchManager::run_batch_ab_tests.one",
                     level="warning")
        return {
            "total_tests": len(param_names),
            "completed": sum(1 for r in results.values() if r.get("status") == "completed"),
            "winners": {k: v.get("result", {}).get("winner") for k, v in results.items()
                       if v.get("status") == "completed"},
            "details": results,
        }

# 单例
_param_patch_manager = None
_param_patch_lock = threading.Lock()


def get_param_patch_manager() -> ParamPatchManager:
    """获取参数补丁管理器单例"""
    global _param_patch_manager
    with _param_patch_lock:
        if _param_patch_manager is None:
            _param_patch_manager = ParamPatchManager()
        return _param_patch_manager


# ★493.473 A199-WP1：启动时参数表差集 ERROR（不阻塞启动）
try:
    _m49473_log_param_range_diff()
except Exception as _m49473_boot_e:
    silent_exc(_m49473_boot_e, where="ParamPatchManager module boot range diff", level="debug")
