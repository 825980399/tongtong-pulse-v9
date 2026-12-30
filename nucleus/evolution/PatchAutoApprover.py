# -*- coding: utf-8 -*-
"""
PatchAutoApprover.py —— 补丁自动审批器

版本: v10 PulseNet
设计: 内部协作者、内部协作者、内部协作者
日期: 2026年9月11日

职责: 基于规则的补丁自动审批与风险评估
机制: 基于PatchAutoApprover类实现，包含10个核心方法
定位: 进化治理层

★往期批次 相关任务⑤ 状态标注 —— 审批面 deprecated（本批删 0 行）:
  AutoApprover 的「检测面」（is_obsolete / 按龄判废）已由裁决 CLI 的
  `adjudicate_patch.py stale-audit` 只读子命令收编（内联同判据，出三本账建议作废单）。
  ★处置约定：stale-audit 连续两个周期「无独有捕获」（即它发现的项 AutoApprover 也全部发现）
    后，才物理删除本模块的审批面；本批不做删除。

★第53批 T1（P0-补丁3）状态标注 —— 短期 deprecated（内部协作者裁决2·选项B）:
  本模块的审批/清理入口（classify / scan_pending / prune_pending）经全库排查
  **无生产调用点**（仅 record_evolution_round 被 SafeEvolutionExecutor 调用）。
  当前生产侧自动审批由 PatchManager 入队时的内联逻辑承担。
  本模块保留用于人工审计与长期集成评估；两处信任分门槛已统一为 40。
"""

import json
import os
import shutil
import threading
import time
from typing import Any

from nucleus._silent_except import silent_exc
from nucleus.data.DataAccessLayer import safe_read_json
from nucleus.logger import get_module_logger

_logger = get_module_logger("PatchAutoApprover")

# 测试隔离：tools/test_isolation_shim.redirect_all 会 patch 本模块的该变量
_ISO_BASE_DIR: str | None = None

# ============ 可配置门槛（★不写死，config.py 可热加载覆盖） ============

# ★第53批 T1（P0-补丁1/3）：30 → 40，与 PatchManager 入队自动审批
#   （EVOLUTION_CONFIG.auto_apply_min_trust）统一，消除两套机制阈值漂移。
#   沿革：第5批曾由 40 降到 30，以放行 9 条 trust=30 的积压补丁；实测该积压在
#   2026-09-08 后已清零（pending 队列 0 条），且 09-09 起补丁 trust 全为 40。
#   ★读取优先级：config.PATCH_AUTO_APPROVE_TRUST_THRESHOLD > 本常量（见 _trust_threshold）。
AUTO_APPROVE_MIN_TRUST = 40
# 等待时长门槛：自动放行仍要求等待足够久（避免刚生成就自动应用），保留原 24h 语义。
AUTO_APPROVE_MIN_WAIT_HOURS = 24.0
# 补丁超过该天数未应用 → 自动归档 stale（拒绝应用）。默认 7，可被 config 覆盖。
STALE_DAYS_DEFAULT = 7
LOW_RISK_TOKENS = ("低", "low", "LOW", "Low")
HIGH_RISK_TOKENS = ("高", "high", "HIGH", "High")
CONFIDENCE_HIGH_TOKENS = ("high", "High", "HIGH", "高")
CONFIDENCE_MEDIUM_TOKENS = ("medium", "Medium", "MEDIUM", "mid", "Mid", "中")
CONFIDENCE_LOW_TOKENS = ("low", "Low", "LOW", "低")
_VERIFIED_TRUTHY = (True, "true", "True", "TRUE", "是", "yes", "Yes", "YES", 1, "1")


def _cfg(name: str, default):
    """★第五批 任务4：门槛常量热加载读取。每次裁决实时 import config，
    修改 config.py 无需重启框架即可生效（降级：config 不可用时回退默认值）。"""
    try:
        import config as _c
        return getattr(_c, name, default)
    except Exception as _e177:
        silent_exc(_e177, where="nucleus/evolution/PatchAutoApprover.py::_cfg.68", level="debug")
        return default


def _trust_threshold() -> float:
    return float(_cfg("PATCH_AUTO_APPROVE_TRUST_THRESHOLD", AUTO_APPROVE_MIN_TRUST))


def _stale_days() -> float:
    return float(_cfg("PATCH_AUTO_APPROVE_STALE_DAYS", STALE_DAYS_DEFAULT))


def _m49474_apply_gate_on() -> bool:
    """★493.474 D11a：自动应用写盘开关（默认关；关=拒绝任何源码写盘）。"""
    return bool(_cfg("ENABLE_M49474_PATCH_AUTO_APPLY", False))


AUDIT_FILE = "auto_approved.json"
PENDING_FILE = "pending_patches.json"

# 决策枚举
DECISION_APPROVE = "auto_approve"     # verified+high+low+trust达标 → 自动应用
DECISION_HUMAN = "need_human"         # trust达标+verified+risk≤medium → 待人工审批
DECISION_STALE = "reject_stale"       # 超过阈值天数未应用 → 过期拒绝
DECISION_OBSOLETE = "mark_obsolete"   # 目标代码已被后续修改覆盖 → 标记 obsolete
DECISION_LOW_TRUST = "reject_low_trust"    # 信任分不足 或 高风险
DECISION_TOO_NEW = "reject_too_new"        # 等待时长不足
DECISION_DUP = "reject_duplicate"     # 重复补丁

_APPROVABLE = (DECISION_APPROVE,)


def _project_root() -> str:
    """项目根目录。

    本文件位于 <root>/nucleus/evolution/PatchAutoApprover.py，需上溯 **3 层**
    （evolution → nucleus → 项目根）。写成 2 层会得到 <root>/nucleus，
    导致所有相对路径拼接错误、is_stale 恒为真。
    """
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class PatchAutoApprover:
    """低风险补丁自动裁决器（含审计 + 可选自动应用）。"""

    def __init__(self, base_dir: str | None = None):
        self._lock = threading.RLock()
        if base_dir is None and _ISO_BASE_DIR:
            base_dir = _ISO_BASE_DIR
        if base_dir is None:
            base_dir = os.path.join(_project_root(), "data", "patches")
        self._base_dir = base_dir
        try:
            os.makedirs(self._base_dir, exist_ok=True)
        except Exception as e:
            _logger.warning(f"补丁目录创建失败: {type(e).__name__}: {e}")
        self._audit_path = os.path.join(self._base_dir, AUDIT_FILE)
        self._pending_path = os.path.join(self._base_dir, PENDING_FILE)
        self._audit: list[dict[str, Any]] = []
        self._load_audit()

    # ============ 判定 ============

    @staticmethod
    def _is_low_risk(patch: dict[str, Any]) -> bool:
        _r = str(patch.get("risk_level", "") or "")
        return any(t in _r for t in LOW_RISK_TOKENS) and \
            not any(t in _r for t in HIGH_RISK_TOKENS)

    @staticmethod
    def _risk_category(patch: dict[str, Any]) -> str:
        """将 risk_level 归一到 low/medium/high。"""
        _r = str(patch.get("risk_level", "") or "")
        if any(t in _r for t in HIGH_RISK_TOKENS):
            return "high"
        if any(t in _r for t in LOW_RISK_TOKENS):
            return "low"
        return "medium"

    @staticmethod
    def _confidence(patch: dict[str, Any]) -> str:
        """将 confidence 归一到 low/medium/high。"""
        _c = str(patch.get("confidence", "") or "").strip()
        if any(t == _c or t in _c for t in CONFIDENCE_HIGH_TOKENS):
            return "high"
        if any(t == _c or t in _c for t in CONFIDENCE_MEDIUM_TOKENS):
            return "medium"
        if any(t == _c or t in _c for t in CONFIDENCE_LOW_TOKENS):
            return "low"
        return "unknown"

    @staticmethod
    def _verified(patch: dict[str, Any]) -> bool:
        if patch.get("verified") in _VERIFIED_TRUTHY:
            return True
        # ★主线第5批 P0-7：兼容运行时验证产物（runtime_verified / status=runtime_verified）。
        #   自动生成的补丁用 status="runtime_verified" 表达"已验证"，但旧逻辑只看 verified 字段
        #   → 全部判为未验证 → 卡在 need_human 无法自动放行（11 条积压补丁根因）。
        #   受 config.PATCH_AUTO_APPROVE_ACCEPT_RUNTIME_VERIFIED 开关控制（默认开启=修复生效）。
        try:
            import config as _c
            if not getattr(_c, "PATCH_AUTO_APPROVE_ACCEPT_RUNTIME_VERIFIED", True):
                return False
        except Exception as e:
            silent_exc(e, where="nucleus.evolution.PatchAutoApprover::_verified L166", level="debug")
        if patch.get("runtime_verified") in _VERIFIED_TRUTHY:
            return True
        return str(patch.get("status", "")) == "runtime_verified"

    @staticmethod
    def _trust_ok(patch: dict[str, Any]) -> bool:
        try:
            return float(patch.get("trust_score", 0) or 0) >= _trust_threshold()
        except Exception as e:
            silent_exc(e, where="nucleus.evolution.PatchAutoApprover::_trust_ok L176", level="debug")
            return False

    @staticmethod
    def _wait_hours(patch: dict[str, Any]) -> float:
        _g = float(patch.get("generated_at", 0) or 0)
        if _g <= 0:
            return -1.0
        return (time.time() - _g) / 3600.0

    def _wait_ok(self, patch: dict[str, Any]) -> bool:
        _h = self._wait_hours(patch)
        return _h >= float(AUTO_APPROVE_MIN_WAIT_HOURS)

    def is_stale(self, patch: dict[str, Any]) -> bool:
        """原代码片段已不在目标文件中 → 问题已被他处修复，补丁过期（obsolete）。"""
        return self.is_obsolete(patch)

    def is_obsolete(self, patch: dict[str, Any]) -> bool:
        """★第五批 任务4：目标代码已被后续修改覆盖 → 补丁 obsolete。

        与 _is_stale_by_age（按时间归档）区分：这里是「内容已被他处改动」。
        """
        _rel = patch.get("file") or ""
        _orig = (patch.get("original_code") or "").strip()
        # ★444刀5：O3 死代码候选**本身不带代码**（`original_code`/`modified_code` 皆空，
        #   它只是"待人工确认是否删除"的线索）。这类条目永远过不了派单闸
        #   （空码 + 高风险 + trust=0），却会**永久占着 pending**。
        #   给一个有界生命周期：超过 `M444_O3_EMPTY_CODE_MAX_DAYS`（默认 3 天）
        #   仍未被人工确认 ⇒ obsolete 归档。不是放宽派单闸，是给它一个终点。
        if str(patch.get("source") or "") in ("o3_open_gate", "o3") \
                and not (patch.get("modified_code") or "").strip():
            _age_d = (time.time() - float(patch.get("generated_at")
                                          or patch.get("created_at") or 0.0)) / 86400.0
            try:
                import config as _c444
                _max_d = float(getattr(_c444, "M444_O3_EMPTY_CODE_MAX_DAYS", 3.0))
            except Exception as _ce:
                silent_exc(_ce, where="PatchAutoApprover.is_obsolete 444刀5 cfg", level="debug")
                _max_d = 3.0
            return _age_d >= max(0.5, _max_d)
        if not _rel or not _orig:
            return False
        _p = os.path.join(_project_root(), _rel)
        if not os.path.exists(_p):
            return True
        try:
            with open(_p, encoding="utf-8") as _f:
                _src = _f.read()
        except Exception as e:
            _logger.debug(f"过期检测读取失败: {type(e).__name__}: {e}")
            return False
        # ★444刀5：**方法本身不存在** ⇒ 也是 obsolete。
        #   为什么必须加：原判据只看 `original_code` 是否仍是文件子串，
        #   而补丁写的往往是**方法体片段** —— 同一段体可能存在于另一个方法里
        #   （实测 `PulseSubconscious.update` 已不存在，但那段体仍是文件的子串）
        #   ⇒ 判据返回 False，这条补丁**永远留在 pending 里占位**。
        #   只在 `original_code` 非空时判（空原码 = 新增方法，允许不存在）。
        _m = str(patch.get("method") or "").strip()
        if _m and _m.isidentifier() and _orig:
            import re as _re444
            if not _re444.search(rf"^\s*def {_re444.escape(_m)}\(", _src, _re444.MULTILINE):
                _logger.info(
                    "[444刀5] 目标方法在文件里不存在 ⇒ obsolete: %s::%s",
                    _rel, _m)
                return True
        return _orig not in _src

    def _is_stale_by_age(self, patch: dict[str, Any]) -> bool:
        """★第五批 任务4：补丁超过阈值天数未应用 → 自动归档为 stale。"""
        _h = self._wait_hours(patch)
        if _h < 0:
            return False
        return _h >= float(_stale_days()) * 24.0

    def classify(self, patch: dict[str, Any]) -> tuple[str, str]:
        """★第五批 任务4（P1-4）：组合判定（取代单一 trust≥40）。

        判定优先级：
          1) 格式非法 → need_human
          2) 超过阈值天数未应用（stale） → reject_stale
          3) 目标代码已被覆盖（obsolete） → mark_obsolete
          4) 风险=high 或 信任分<阈值 → reject（low_trust）
          5) verified + confidence=high + risk=low
               且 等待时长达标 → auto_approve
               否则（等待不足）→ need_human（转人工）
          6) trust≥阈值 + verified + risk≤medium → need_human（待人工审批）
          7) 其余 → need_human
        """
        if not isinstance(patch, dict):
            return DECISION_HUMAN, "补丁格式非法"

        # 2) 过期（时间维度）：超过阈值天数未应用
        if self._is_stale_by_age(patch):
            return DECISION_STALE, (
                f"补丁已 {self._wait_hours(patch):.1f}h 未应用，"
                f"超过 {_stale_days()} 天阈值，归档为 stale 拒绝应用")

        # 3) 过期（内容维度）：目标代码已被后续修改覆盖
        if self.is_obsolete(patch):
            return DECISION_OBSOLETE, "目标代码已被后续修改覆盖，标记 obsolete"

        _verified = self._verified(patch)
        _risk = self._risk_category(patch)
        _conf = self._confidence(patch)
        _trust_ok = self._trust_ok(patch)

        # 4) 高风险或信任分不足 → 自动拒绝
        if _risk == "high" or not _trust_ok:
            _reason = (f"风险等级={patch.get('risk_level')}(高风险)"
                       if _risk == "high"
                       else f"信任分 {patch.get('trust_score')} < 门槛 {_trust_threshold()}")
            return DECISION_LOW_TRUST, _reason

        # 5) 组合放行：verified + high + low
        if _verified and _conf == "high" and _risk == "low":
            if self._wait_ok(patch):
                return DECISION_APPROVE, "verified+置信度high+风险low+信任分达标+等待达标 → 自动放行"
            return DECISION_HUMAN, (
                f"等待 {self._wait_hours(patch):.1f}h < 门槛 {AUTO_APPROVE_MIN_WAIT_HOURS}h，转人工")

        # 6) trust≥阈值 + verified + risk≤medium → 待人工审批（不自动拒绝）
        if _trust_ok and _verified and _risk in ("low", "medium"):
            return DECISION_HUMAN, "信任分达标+已验证+风险≤medium → 待人工审批"

        # 7) 其余情况：保守转人工，绝不自动应用/自动拒绝
        return DECISION_HUMAN, "未满足自动放行条件，转人工审批"

    # ============ 积压清理 + 可观测 ============

    def prune_pending(self, dry_run: bool = False) -> dict[str, Any]:
        """★主线第5批 P0-7：自动归档已解决补丁，降低待审批积压计数。

        已解决定义：classify 判定为 obsolete / stale，或 auto_approve 且已应用（applied=True）。
        归档写入 pending_patches_resolved.json（追加），重写 pending 仅保留未解决项。
        受 config.PATCH_AUTO_APPROVE_PRUNE_PENDING 开关控制（默认开启）。
        """
        if not _cfg("PATCH_AUTO_APPROVE_PRUNE_PENDING", True):
            return {"pruned": 0, "remaining": -1, "skipped_by_flag": True}
        if not os.path.exists(self._pending_path):
            return {"pruned": 0, "remaining": 0}
        try:
            _patches = safe_read_json(self._pending_path, default={})
        except (ValueError, OSError) as e:
            _logger.warning(f"读取待审批补丁失败: {type(e).__name__}: {e}")
            return {"pruned": 0, "remaining": -1, "error": str(e)}
        if not isinstance(_patches, list):
            return {"pruned": 0, "remaining": 0}
        _kept, _resolved = [], []
        for _p in _patches:
            _dec, _ = self.classify(_p)
            _applied = bool(_p.get("applied", False))
            if _dec in (DECISION_OBSOLETE, DECISION_STALE) or (_dec == DECISION_APPROVE and _applied):
                _resolved.append(_p)
            else:
                _kept.append(_p)
        if dry_run:
            return {"pruned": len(_resolved), "remaining": len(_kept), "dry_run": True}
        if _resolved:
            _arch_path = os.path.join(self._base_dir, "pending_patches_resolved.json")
            _arch = []
            try:
                if os.path.exists(_arch_path):
                    _arch = safe_read_json(_arch_path, default={})
                    if not isinstance(_arch, list):
                        _arch = []
            except Exception as e:
                print(f"[WARNING] PatchAutoApprover.py:303: {type(e).__name__}: {e}")
                _arch = []
            _arch.extend(_resolved)
            try:
                with open(_arch_path, "w", encoding="utf-8") as f:
                    json.dump(_arch, f, ensure_ascii=False, indent=2)
            except Exception as e:
                _logger.warning(f"归档已解决补丁失败: {type(e).__name__}: {e}")
            # ★356刀11（洞鉴DJ4-03）：原先是**裸 open('w') 截断写**——既非原子，
            #   又不与其他两个写者共享锁（半写/丢写都能发生）。改走唯一写口。
            try:
                from nucleus.evolution.pending_write import write_pending
                _w = write_pending(_kept, path=self._pending_path,
                                   writer="PatchAutoApprover")
                if not _w.get("ok"):
                    _logger.warning(
                        "[356单写者] 重写 pending 未通过校验: %s", _w.get("why"))
                    return {"pruned": 0, "remaining": len(_patches),
                            "error": str(_w.get("why") or "write_pending_failed")}
            except Exception as e:
                _logger.warning(f"重写 pending 失败: {type(e).__name__}: {e}")
                return {"pruned": 0, "remaining": len(_patches), "error": str(e)}
        return {"pruned": len(_resolved), "remaining": len(_kept)}

    def get_pending_stats(self) -> dict[str, Any]:
        """★主线第5批 P0-7：可观测端点——待审批补丁分布统计。"""
        if not os.path.exists(self._pending_path):
            return {"total": 0, "by_decision": {}, "by_risk": {}, "by_trust": {}}
        try:
            _patches = safe_read_json(self._pending_path, default={})
        except (ValueError, OSError) as e:
            print(f"[WARNING] PatchAutoApprover.py:325: {type(e).__name__}: {e}")
            return {"total": 0, "by_decision": {}, "by_risk": {}, "by_trust": {}}
        if not isinstance(_patches, list):
            return {"total": 0, "by_decision": {}, "by_risk": {}, "by_trust": {}}
        _by_dec, _by_risk, _by_trust = {}, {}, {}
        for _p in _patches:
            _dec, _ = self.classify(_p)
            _by_dec[_dec] = _by_dec.get(_dec, 0) + 1
            _r = self._risk_category(_p)
            _by_risk[_r] = _by_risk.get(_r, 0) + 1
            _t = _p.get("trust_score")
            _tb = ">=30" if float(_t or 0) >= 30 else "<30"
            _by_trust[_tb] = _by_trust.get(_tb, 0) + 1
        return {"total": len(_patches), "by_decision": _by_dec,
                "by_risk": _by_risk, "by_trust": _by_trust}

    # ============ 应用 ============

    def apply_patch(self, patch: dict[str, Any]) -> bool:
        """应用补丁（original_code → modified_code 文本替换），前先备份。

        仅在 classify() 判定为 auto_approve 后调用；失败绝不上抛。
        ★493.474 D11a：写盘开关默认关；关时拒绝写盘、不触碰源码/补丁文件并记录原因。
        """
        _rel = patch.get("file") or ""
        if not _m49474_apply_gate_on():
            _logger.warning(
                "[493.474][D11a] 自动应用写盘被拒（ENABLE_M49474_PATCH_AUTO_APPLY=False）: "
                "patch_id=%s file=%s reason=patch_auto_apply_disabled",
                str(patch.get("id") or "")[:64], str(_rel)[:160])
            return False
        _orig = patch.get("original_code") or ""
        _new = patch.get("modified_code") or ""
        if not _rel or not _orig:
            return False
        _p = os.path.join(_project_root(), _rel)
        try:
            with open(_p, encoding="utf-8") as f:
                _src = f.read()
            if _orig not in _src:
                return False
            _bak = _p + ".bak_batch11cd"
            if not os.path.exists(_bak):
                shutil.copy2(_p, _bak)
            with open(_p, "w", encoding="utf-8") as f:
                f.write(_src.replace(_orig, _new, 1))
            _logger.info(f"[自动裁决] 已应用补丁 → {_rel}")
            return True
        except Exception as e:
            _logger.warning(f"[自动裁决] 应用补丁失败（需关注）: {type(e).__name__}: {e}")
            return False

    # ============ 审计 ============

    def _load_audit(self) -> None:
        if not os.path.exists(self._audit_path):
            return
        try:
            _d = safe_read_json(self._audit_path, default={})
            if isinstance(_d, list):
                self._audit = _d
        except Exception as e:
            _logger.debug(f"审计加载异常已忽略: {type(e).__name__}: {e}")

    def _save_audit(self) -> None:
        try:
            _tmp = self._audit_path + ".tmp"
            with open(_tmp, "w", encoding="utf-8") as f:
                json.dump(self._audit, f, ensure_ascii=False, indent=2)
            os.replace(_tmp, self._audit_path)
        except Exception as e:
            # ★493.129 P1-21：审计落盘失败升 warning
            _logger.warning(f"审计落盘失败（未阻断决策）: {type(e).__name__}: {e}")

    def record_decision(self, patch: dict[str, Any], decision: str,
                        reason: str, applied: bool = False) -> None:
        """★绝不静默：任何决策（含拒绝）都落审计。"""
        with self._lock:
            self._audit.append({
                "patch_id": patch.get("id"),
                "file": patch.get("file"),
                "issue_type": patch.get("issue_type"),
                "risk_level": patch.get("risk_level"),
                "trust_score": patch.get("trust_score"),
                "decision": decision,
                "reason": reason,
                "applied": bool(applied),
                "decided_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            })
            # 审计仅追加，保留全量，便于追溯
        self._save_audit()

    # ============ 批量扫描 ============

    def scan_pending(self, apply_approved: bool = False) -> dict[str, Any]:
        """扫描 pending_patches.json，逐条裁决（可选自动应用）。

        返回统计：{total, auto_approved, need_human, rejected, by_decision}
        """
        if not os.path.exists(self._pending_path):
            return {"total": 0, "by_decision": {}, "detail": []}
        try:
            _patches = safe_read_json(self._pending_path, default={})
        except (ValueError, OSError) as e:
            _logger.warning(f"读取待审批补丁失败: {type(e).__name__}: {e}")
            return {"total": 0, "by_decision": {}, "detail": []}
        if not isinstance(_patches, list):
            return {"total": 0, "by_decision": {}, "detail": []}

        _seen: set[str] = set()
        _by: dict[str, int] = {}
        _detail: list[dict[str, Any]] = []
        for _p in _patches:
            _dec, _reason = self.classify(_p)
            # 同文件 + 同原码 → 重复（第二条起拒绝）
            _key = f"{_p.get('file')}|{(_p.get('original_code') or '')[:60]}"
            if _dec == DECISION_APPROVE:
                if _key in _seen:
                    _dec, _reason = DECISION_DUP, "同文件同原码重复补丁"
                else:
                    _seen.add(_key)
            _applied = False
            _apply_blocked_reason = ""
            if _dec == DECISION_APPROVE and apply_approved:
                if not _m49474_apply_gate_on():
                    _apply_blocked_reason = ("写盘拒绝: ENABLE_M49474_PATCH_AUTO_APPLY=False"
                                             "（未触碰源码/补丁文件）")
                    _reason = f"{_reason}；{_apply_blocked_reason}"
                    _logger.warning(
                        "[493.474][D11a] scan_pending 写盘路径被拒: patch_id=%s file=%s",
                        str(_p.get("id") or "")[:64], str(_p.get("file") or "")[:160])
                else:
                    _applied = self.apply_patch(_p)
            self.record_decision(_p, _dec, _reason, _applied)
            _by[_dec] = _by.get(_dec, 0) + 1
            _item = {"file": _p.get("file"), "decision": _dec,
                     "reason": _reason, "applied": _applied}
            if _apply_blocked_reason:
                _item["apply_blocked_reason"] = _apply_blocked_reason
            _detail.append(_item)

        _approved = _by.get(DECISION_APPROVE, 0)
        _logger.info(
            f"[自动裁决] 扫描完成：共 {len(_patches)} 条，自动放行 {_approved} 条，"
            f"明细={_by}")
        if _approved == 0 and len(_patches) > 0:
            _logger.warning(
                f"[自动裁决] 本轮无补丁被放行——请检查门槛配置"
                f"（信任分门槛={_trust_threshold()}，过期天数={_stale_days()}，"
                f"等待门槛={AUTO_APPROVE_MIN_WAIT_HOURS}h）"
                f"与补丁实际 trust_score 分布是否匹配")
        # ★主线第5批 P0-7：预埋 PHASE18 自主进化信号（关闭时 no-op）
        try:
            import config as _cfg_evo
            if getattr(_cfg_evo, "ENABLE_PHASE18_SIGNALS", False):
                from nucleus.telemetry.phase18_signals import get_phase18_signals
                _total = len(_patches)
                _approval_rate = round(_approved / _total, 4) if _total else 0.0
                get_phase18_signals().record_evolution(
                    approval_rate=_approval_rate,
                    auto_approved=_approved,
                    pending_count=_total,
                    by_decision=_by)
        except Exception as e:
            silent_exc(e, where="nucleus.evolution.PatchAutoApprover::scan_pending L481", level="debug")

        return {"total": len(_patches), "auto_approved": _approved, "by_decision": _by,
                "detail": _detail}


# ============ 任务3.3：自主进化修复率监控 ============

class EvolutionEffectivenessMonitor:
    """自主进化修复率监控：每轮记录 发现/修复/通过率，连续低修复率告警。"""

    LOW_RATE_THRESHOLD = 0.10   # 修复率 < 10% 视为低
    LOW_RATE_STREAK = 3         # 连续 3 轮低修复率 → WARNING
    # ★493.40 刀3（Q7）：连续 20 轮 fix_rate=0 → 自动降频（频率减半），只影响调度频率。
    ZERO_FIX_STREAK_THRESHOLD = 20
    DEFAULT_FILE = "evolution_effectiveness.json"

    def __init__(self, base_dir: str | None = None):
        self._lock = threading.RLock()
        if base_dir is None and _ISO_BASE_DIR:
            base_dir = _ISO_BASE_DIR
        if base_dir is None:
            base_dir = os.path.join(_project_root(), "data", "metrics")
        self._base_dir = base_dir
        try:
            os.makedirs(self._base_dir, exist_ok=True)
        except Exception as e:
            _logger.warning(f"指标目录创建失败: {type(e).__name__}: {e}")
        self._save_path = os.path.join(self._base_dir, self.DEFAULT_FILE)
        self._rounds: list[dict[str, Any]] = []
        self._low_streak = 0
        # ★493.40 刀3（Q7）：连续零修复计数 / 已降频标志 / 累计触发次数
        self._zero_streak = 0
        self._degraded = False
        self._degrade_count = 0
        self._load()

    def record_round(self, found: int, fixed: int,
                     extra: dict[str, Any] | None = None,
                     eligible_found: int | None = None) -> dict[str, Any]:
        """记录一轮自主进化：发现 X 个 / 修复 Y 个 / 通过率 Z%。

        ★493.98 刀19（A-01，G-20）：**`eligible_found` 分母**（核心）。

        ### 改前的问题

        `fix_rate = fixed / found` —— 分母是**所有发现**，但其中大量是
        「**无代码可修的业务指标**」（`business_empty_*` / `growth_need`，刀20），
        它们**永远不可能被修**。结果：18:57 型轮次（found=13 全 business）
        记为「修复率 0%」，`zero_streak` 一路+1 直到**触发降频** ——
        而根本不是「进化能力退化」，是**分母错了**。

        ### 改后

        · 新分母 `eligible_found`（本轮**类型可修**的数量）；
        · `zero_streak` **只在 `eligible_found > 0` 时递增**；
        · `found > 0 但 eligible_found == 0` ⇒ 记 `no_eligible_round += 1`，
          **不参与降频**（这是「没料可修」，不是「修不动」）；
        · `fix_rate` 分母**保留 `found`**（旧看板不变），
          另加 `eligible_fix_rate = fixed / eligible_found`（新看板用）；
        · **双写 7 天**：新旧字段都写，过渡期后再切（任务书要求，不重算历史值）。
        """
        _found = max(0, int(found or 0))
        _fixed = max(0, int(fixed or 0))
        _rate = round(_fixed / _found, 4) if _found > 0 else 0.0
        # ★493.98 刀19：eligible 分母（None ⇒ 退化用 found，保持旧调用可运行）
        _eligible = (max(0, int(eligible_found))
                     if eligible_found is not None else _found)
        _elig_rate = (round(_fixed / _eligible, 4) if _eligible > 0 else 0.0)
        _rec = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "ts_epoch": time.time(),
            "found": _found,
            "fixed": _fixed,
            "fix_rate": _rate,
            # ★493.98 刀19：新分母 + 新速率（**双写**，旧看板不受影响）
            "eligible_found": _eligible,
            "eligible_fix_rate": _elig_rate,
        }
        if extra:
            _rec.update(extra)
        with self._lock:
            self._rounds.append(_rec)
            self._rounds = self._rounds[-500:]
            if _found > 0 and _rate < self.LOW_RATE_THRESHOLD:
                self._low_streak += 1
            else:
                self._low_streak = 0
            _streak = self._low_streak
            # ★493.40 刀3（Q7）：连续零修复计数；达阈值触发降频，有真实修复即解除。
            #   只影响调度频率（dispatch_on_tick 隔日派单），不影响答案生成路径。
            #
            # ★493.98 刀19（A-01）：**分母改成 eligible_found**。
            #   · `eligible > 0` 才可能「该修没修」⇒ 才累加 zero_streak；
            #   · `found > 0 但 eligible == 0` ⇒ `no_eligible_round += 1`，
            #     **不参与降频**（这是「没料可修」，不是「修不动」）；
            #   · 旧行为（`_found > 0 and _rate == 0`）会把「全 business 轮次」
            #     也算成「进化失败」，这正是 113 轮 0 修复的**口径错误**根因。
            if _eligible > 0 and _elig_rate == 0.0:
                self._zero_streak += 1
            elif _found > 0 and _eligible == 0:
                # 无 eligible：记一笔，但**不动** zero_streak（也不清零——
                # 清零会把「确实连续修不动」的证据洗掉）
                try:
                    self._no_eligible_round = int(
                        getattr(self, "_no_eligible_round", 0)) + 1
                except Exception as _e_ne:  # noqa: BLE001
                    silent_exc(_e_ne,
                               where="PatchAutoApprover::record_round.no_eligible",
                               level="debug")
            else:
                self._zero_streak = 0
                if _rate > 0.0:
                    self._degraded = False
            if (self._zero_streak >= self.ZERO_FIX_STREAK_THRESHOLD
                    and not self._degraded):
                self._degraded = True
                self._degrade_count += 1
                _logger.warning(
                    f"[493.40刀3][Q7降频] 连续 {self._zero_streak} 轮 fix_rate=0 "
                    f"⇒ 触发降频（频率减半），累计触发 {self._degrade_count} 次")
        self._save()
        _logger.info(
            f"[进化效能] 发现 {_found} 个 / 修复 {_fixed} 个 / 修复率 {_rate:.1%}")
        if _streak >= self.LOW_RATE_STREAK:
            _logger.warning(
                f"[进化效能] 连续 {_streak} 轮修复率 < {self.LOW_RATE_THRESHOLD:.0%}，"
                f"自主进化闭环可能受阻，请检查补丁裁决与本地修复能力")
        return _rec

    def get_stats(self) -> dict[str, Any]:
        with self._lock:
            _n = len(self._rounds)
            _avg = round(sum(x.get("fix_rate", 0.0) for x in self._rounds) / _n, 4) if _n else 0.0
            # ★493.109 刀4：`last` 段附加吞吐/转速（**不改 `_rounds` 本体**，
            #   只在输出时合并；`_save()` 走本函数 ⇒ 落盘即带新字段）。
            _m493109_last = dict(self._rounds[-1]) if self._rounds else None
            if _m493109_last is not None:
                _m493109_last.update(self._m493109_throughput())
            return {
                "rounds": _n,
                "avg_fix_rate": _avg,
                "low_streak": self._low_streak,
                # ★493.40 刀3（Q7）：连续零修复 / 降频状态（持久化，供派单降频）
                "zero_streak": self._zero_streak,
                # ★493.98 刀19：无 eligible 的轮次数（用于区分「没料」与「修不动」）
                "no_eligible_round": int(
                    getattr(self, "_no_eligible_round", 0)),
                "degraded": self._degraded,
                "degrade_count": self._degrade_count,
                # ★493.98 刀21（A-01）：**累计质量**（与「本轮修复率」分栏，禁用单一名词）
                "ledger_quality": self.ledger_quality(),
                # ★493.109 刀3（烛微 #6）：账本口径**并列段**（旧段一字不动）。
                #   为什么另起一段而不混进 `ledger_quality`：后者是 `_rounds` 自报口径，
                #   两个 `applied_total` 同名不同义，混在一起就是 G42-A1 的成因。
                "ledger_quality_history": self._ledger_quality_from_history(),
                "last": _m493109_last,
                "history": list(self._rounds[-50:]),
            }

    def ledger_quality(self) -> dict:
        """★493.98 刀21（A-01，G-20）：**累计质量**（看板独立一栏）。

        ## 为什么必须与「本轮修复率」分开（小林拍板④）

        `fix_rate` 是**本轮**口径（分母 `found` 或 `eligible_found`），
        它会因为「这轮没料可修」而瞬间掉到 0，**不能代表「进化能力」**。
        「68%」这个数字历史上被当成「修复率」和「质量」两用，
        导致「看起来突然变差」的误读。

        ⇒ 本函数给**累计**口径，看板必须**两栏分开展示**：
          · **本轮修复率** = `eligible_fix_rate`（或 `fix_rate`）
          · **累计质量** = `ledger_quality.quality_on_eligible`

        ## ⚠️ 关于 `problem_fixed_true`（如实登记）

        任务书要 `problem_fixed_true`（**人工确认**确实修好的数量）。
        该数据在**账本**（人工复核记录）里，本类只持有 `_rounds`（自报计数）
        ⇒ 本函数**不编造** `problem_fixed_true`，显式返回 `None`
        并在 `note` 里说明「需人工复核数据源（B6/账本批）」。

        ## 字段

        | 字段 | 含义 | 来源 |
        |---|---|---|
        | `applied_total` | 累计**应用成功**的补丁数 | `_rounds[].fixed` 求和 |
        | `eligible_total` | 累计**可修**数量 | `_rounds[].eligible_found` 求和 |
        | `problem_fixed_true` | 人工确认真修好 | **`None`（未接，见上）** |
        | `problem_fixed_known` | 系统自报修好 | 同 `applied_total` |
        | `quality_on_applied` | `fixed/eligible`（自报口径） | 计算 |
        | `quality_on_known` | 同 `quality_on_applied`（已知口径） | 计算 |
        """
        # ★493.119 刀4（G-42）：**分子恒 0** 的 bug 修复。
        #   旧实现分子 = `sum(_rounds[].fixed)`，而所有轮次 `fixed=0` ⇒ 恒 0/687 = 0.0；
        #   真实"应用后修好"记在 `patch_history.json`（`applied_at` 非空 & `problem_fixed is True`）。
        #   现在质量口径**改读账本**（`_ledger_quality_from_history`，493.109 刀3 已建，
        #   本批只复用、不新造账本）；`_rounds` 自报口径降级为**对照字段**
        #   `applied_total_rounds_autoreport`（不删，供追溯两本账差异）。
        #   ⚠ `problem_fixed=None`（未知）既不算 true 也不算 false；known 口径剔除未知。
        #   ⚠ 账本读取在**锁外**（IO 不占 `_lock`）。
        _hist = self._ledger_quality_from_history()
        with self._lock:
            _applied_rounds = 0
            _eligible = 0
            for _r in self._rounds:
                try:
                    _applied_rounds += max(0, int(_r.get("fixed") or 0))
                    _eligible += max(0, int(_r.get("eligible_found")
                                            if _r.get("eligible_found") is not None
                                            else _r.get("found") or 0))
                except (TypeError, ValueError) as _e:
                    silent_exc(_e, where="PatchAutoApprover::ledger_quality.row",
                               level="debug")
                    continue
        _applied_h = _hist.get("applied_total_history")
        if _applied_h is None:
            # 账本不可读 ⇒ **回退旧口径**（不编 0：`quality_on_*` 用自报值，`source` 标明）
            _q_old = (round(_applied_rounds / _eligible, 4)
                      if _eligible > 0 else None)
            return {
                "applied_total": _applied_rounds,
                "eligible_total": _eligible,
                "problem_fixed_true": None,
                "problem_fixed_known": _applied_rounds,
                "quality_on_applied": _q_old,
                "quality_on_known": _q_old,
                "applied_total_rounds_autoreport": _applied_rounds,
                "source": "rounds_autoreport(patch_history 不可读)",
                "note": ("patch_history 不可读 ⇒ 回退 `_rounds` 自报口径；"
                         "该口径的 `fixed` 历史恒 0，不可当质量结论"),
            }
        return {
            "applied_total": int(_applied_h),
            "eligible_total": _eligible,
            "problem_fixed_true": int(_hist.get("problem_fixed_true_history") or 0),
            "problem_fixed_known": int(_hist.get("problem_fixed_known_history") or 0),
            "quality_on_applied": _hist.get("quality_on_applied_history"),
            "quality_on_known": _hist.get("quality_on_known_history"),
            # 旧口径留痕（对照用；**不再是质量结论**）
            "applied_total_rounds_autoreport": _applied_rounds,
            "source": "patch_history.json",
            "note": ("质量口径已改读 `patch_history.json`（applied_at 非空 & problem_fixed）；"
                     "`applied_total_rounds_autoreport` 是 `_rounds` 自报旧口径，仅供追溯差异；"
                     "problem_fixed=None 既不算 true 也不算 false（known 口径已剔除）"),
        }

    def _ledger_quality_from_history(self) -> dict[str, Any]:
        """★493.109 刀3（烛微 #6）：从**真实账本** `patch_history.json` 算**并列口径**。

        与 `ledger_quality()`（`_rounds` 自报口径，任务书写作 `_ledger_quality()` 为笔误）
        **并列输出**，不回填旧字段。
        两个 `applied_total` 同名不同义，必须分栏：

        | 字段 | 含义 |
        |---|---|
        | `applied_total_history` | `applied_at` 非空的条数 |
        | `problem_fixed_true_history` | applied 且 `problem_fixed is True` |
        | `problem_fixed_false_history` | applied 且 `problem_fixed is False` |
        | `problem_fixed_known_history` | true + false（有明确判定者） |
        | `problem_fixed_true_all` | 全量 `problem_fixed is True`（含未 applied，单列示出） |
        | `quality_on_applied_history` | true / applied |
        | `quality_on_known_history` | true / known |

        读不到文件 / JSON 坏 ⇒ **全部 None** + `note` 写明，**不编 0**。
        """
        # 路径从仓库根派生（`data/patches/patch_history.json`），不硬编码绝对路径。
        # 注意：本类的 `_base_dir` 是 `data/metrics`（指标目录），**不是** patches 目录。
        _hist_path = os.path.join(_project_root(), "data", "patches", "patch_history.json")
        _base: dict[str, Any] = {
            "applied_total_history": None,
            "problem_fixed_true_history": None,
            "problem_fixed_false_history": None,
            "problem_fixed_known_history": None,
            "problem_fixed_true_all": None,
            "quality_on_applied_history": None,
            "quality_on_known_history": None,
            "source": "patch_history.json",
            "note": "",
        }
        _rows = None
        try:
            if os.path.isfile(_hist_path):
                _doc = safe_read_json(_hist_path, default=None)
                if isinstance(_doc, list):
                    _rows = _doc
                elif isinstance(_doc, dict):
                    _rows = _doc.get("patches")
        except (OSError, ValueError) as _e_read:  # noqa: BLE001
            silent_exc(_e_read,
                       where="PatchAutoApprover::_ledger_quality_from_history.read",
                       level="warning")
            _rows = None
        if not isinstance(_rows, list):
            _base["source"] = "patch_history.json:unreadable"
            _base["note"] = "patch_history 不可读（缺失或 JSON 坏）⇒ 全部 None，不编 0"
            return _base

        _applied = 0
        _true = 0
        _false = 0
        _all_true = 0
        for _r in _rows:
            if not isinstance(_r, dict):
                continue
            if _r.get("problem_fixed") is True:
                _all_true += 1
            if _r.get("applied_at") in (None, "", 0):
                continue
            _applied += 1
            _pf = _r.get("problem_fixed")
            if _pf is True:
                _true += 1
            elif _pf is False:
                _false += 1
        _known = _true + _false
        _base.update({
            "applied_total_history": _applied,
            "problem_fixed_true_history": _true,
            "problem_fixed_false_history": _false,
            "problem_fixed_known_history": _known,
            "problem_fixed_true_all": _all_true,
            "quality_on_applied_history": (
                round(_true / _applied, 3) if _applied else None),
            "quality_on_known_history": (
                round(_true / _known, 3) if _known else None),
            "source": "patch_history.json",
            "note": ("applied 口径看「应用后真修好比例」；known 口径看「有明确判定者的修复率」；"
                     "problem_fixed_true_all 含未 applied 条目，不许当 applied 精度"),
        })
        return _base

    def _m493109_history_rows(self) -> list:
        """★493.109 刀4：读 `patch_history.json`（只读；缺失/坏 ⇒ `[]`）。"""
        _p = os.path.join(_project_root(), "data", "patches", "patch_history.json")
        try:
            if not os.path.isfile(_p):
                return []
            _doc = safe_read_json(_p, default=None)
            if isinstance(_doc, list):
                return _doc
            if isinstance(_doc, dict) and isinstance(_doc.get("patches"), list):
                return _doc["patches"]
        except (OSError, ValueError) as _e_read4:  # noqa: BLE001
            silent_exc(_e_read4,
                       where="EvolutionEffectivenessMonitor::_m493109_history_rows",
                       level="warning")
        return []

    def _m493109_throughput(self, now: float | None = None) -> dict[str, Any]:
        """★493.109 刀4（烛微 #7）：**吞吐 / 转速**（只读算，不写盘）。

        · `apply_throughput_24h`：`applied_at ∈ [now-86400, now]` 的条数（整数）；
          **无样本 = 0 条/天**（这是真值，不是"缺数据"）。
        · `gate_to_apply_p50`：`applied_at - approved_at` 的 p50（秒，1 位小数）；
          **样本为 0 ⇒ `None`** + `gate_to_apply_note="N/A（无样本）"`
          （`null` 与 `0` 是两件事，不许把无样本写成 0）。
        """
        _now = float(now if now is not None else time.time())
        _rows = self._m493109_history_rows()
        _lo = _now - 86400.0
        _applied_24 = 0
        _deltas: list[float] = []
        for _r in _rows:
            if not isinstance(_r, dict):
                continue
            _at = _r.get("applied_at")
            if _at in (None, "", 0):
                continue
            try:
                _atf = float(_at)
            except (TypeError, ValueError) as _e_ts:  # noqa: BLE001
                silent_exc(_e_ts,
                           where="EvolutionEffectivenessMonitor::_m493109_throughput:applied_at",
                           level="debug")
                continue
            if _lo <= _atf <= _now:
                _applied_24 += 1
            _ap = _r.get("approved_at")
            if _ap in (None, "", 0):
                continue
            try:
                _apf = float(_ap)
            except (TypeError, ValueError) as _e_ts2:  # noqa: BLE001
                silent_exc(_e_ts2,
                           where="EvolutionEffectivenessMonitor::_m493109_throughput:approved_at",
                           level="debug")
                continue
            _deltas.append(_atf - _apf)
        _p50 = None
        _note = ""
        if _deltas:
            _deltas.sort()
            _n = len(_deltas)
            _mid = _n // 2
            _p50 = (round(_deltas[_mid], 1) if _n % 2
                    else round((_deltas[_mid - 1] + _deltas[_mid]) / 2.0, 1))
        else:
            _note = "N/A（无样本）"
        return {
            "apply_throughput_24h": int(_applied_24),
            "gate_to_apply_p50": _p50,
            "gate_to_apply_note": _note,
            "gate_to_apply_samples": len(_deltas),
            "throughput_source": "patch_history.json",
        }

    def is_degraded(self) -> bool:
        """★493.40 刀3（Q7）：是否因连续零修复触发降频（只影响调度频率，不影响答案）。"""
        with self._lock:
            return bool(self._degraded)

    def _load(self) -> None:
        if not os.path.exists(self._save_path):
            return
        try:
            _d = safe_read_json(self._save_path, default={})
            if isinstance(_d, dict):
                self._rounds = list(_d.get("history", []) or [])
                self._low_streak = int(_d.get("low_streak", 0) or 0)
                self._zero_streak = int(_d.get("zero_streak", 0) or 0)
                self._degraded = bool(_d.get("degraded", False))
                self._degrade_count = int(_d.get("degrade_count", 0) or 0)
        except Exception as e:
            _logger.debug(f"修复率指标加载异常已忽略: {type(e).__name__}: {e}")

    def _save(self) -> None:
        try:
            _data = self.get_stats()
            _tmp = self._save_path + ".tmp"
            with open(_tmp, "w", encoding="utf-8") as f:
                json.dump(_data, f, ensure_ascii=False, indent=2)
            os.replace(_tmp, self._save_path)
        except Exception as e:
            # ★493.129 P1-22：修复率指标落盘失败升 warning
            _logger.warning(f"修复率指标落盘失败: {type(e).__name__}: {e}")


# ============ 单例 ============

_approver: PatchAutoApprover | None = None
_monitor: EvolutionEffectivenessMonitor | None = None
_lock = threading.RLock()



def get_evolution_monitor() -> EvolutionEffectivenessMonitor:
    global _monitor
    with _lock:
        if _monitor is None:
            _monitor = EvolutionEffectivenessMonitor()
        return _monitor


def reset_patch_auto_approver() -> None:
    global _approver, _monitor
    with _lock:
        _approver = None
        _monitor = None


def record_evolution_round(found: int, fixed: int,
                           extra: dict[str, Any] | None = None,
                           eligible_found: int | None = None) -> None:
    """供自主进化主流程调用：记录一轮的发现/修复数。"""
    try:
        get_evolution_monitor().record_round(found, fixed, extra,
                                             eligible_found=eligible_found)
    except Exception as e:
        _logger.debug(f"进化效能埋点异常已忽略: {type(e).__name__}: {e}")
