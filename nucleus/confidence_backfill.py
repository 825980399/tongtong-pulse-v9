# -*- coding: utf-8 -*-
"""493.451 A164 G2-WP2：证据置信度回填纯函数（无 IO / 不读 config / 不联网 / 不写盘）。

- 输入语义帧 v2.1 与 ActionResult v1（action_result 的 evidence 已由
  action_dispatcher._normalize_evidence 归一为 ≤5 条 dict：id/source/summary/unverified）。
- 输出 (frame_copy, backfill_meta)：不修改任何入参；同输入必同输出。
- evidence_confidence = 检索/执行后实际证据质量（非检索前预估）：
    empty -> 0.0；非空 -> clamp(sum(w_i)/len(E), 0, 1)，
    unverified is True 用 unverified_weight，否则 verified_weight；
    缺省权重 verified=1.0 / unverified=0.0（保守：未验证不计分）。
- status 规则：ok→exec 1.0（原 0.0 记 corrected 并移 executor_unavailable）；
  blocked/unsupported + gap∈{provider_missing, blocked_readonly_only*, executor_unavailable}
  → exec 0.0 并确保 executor_unavailable；truthful_gap→exec 不动、ev 0.0 并加
  evidence_insufficient；needs_clarify/error→exec 不动且不加 evidence_insufficient；
  空 evidence 且（evidence_needs 非空 或 truthful_gap）→ evidence_insufficient。
- uncertainties 只按上述条件增/移 executor_unavailable/evidence_insufficient；去重保序，
  全部值 ∈ UNCERTAINTY_ENUMS；low_intent_conf / ambiguous_intent 不动。
- confidences 仍三键裸 float；不改 intent_confidence/schema/frame_id/goal_action/
  intent/executor/evidence_needs/compat；不改 validate_semantic_frame。
"""
from __future__ import annotations

import copy
import hashlib
import math

from nucleus.semantic_frame_v2 import UNCERTAINTY_ENUMS

DEFAULT_VERIFIED_WEIGHT = 1.0
DEFAULT_UNVERIFIED_WEIGHT = 0.0


def _num(value, default: float = 0.0) -> float:
    """有限实数转换（bool/str/NaN/Inf 一律回落 default；不抛异常）。"""
    if isinstance(value, bool):
        return float(default)
    if isinstance(value, int):
        if abs(value) > 10 ** 300:
            return float(default)
        return float(value)
    if isinstance(value, float):
        return value if math.isfinite(value) else float(default)
    return float(default)


def _weight(value, default: float) -> float:
    if value is None or isinstance(value, bool):
        return float(default)
    if isinstance(value, (int, float)):
        return _num(value, default)
    return float(default)


def _str(value) -> str:
    return "" if value is None else str(value)


def _frame_conf(frame: dict, key: str) -> float:
    confs = frame.get("confidences")
    if not isinstance(confs, dict):
        return 0.0
    return _num(confs.get(key), 0.0)


def _evidence_list(result: dict) -> list[dict]:
    raw = result.get("evidence")
    if not isinstance(raw, (list, tuple)):
        return []
    return [dict(item) for item in raw if isinstance(item, dict)]


def _clean_uncertainties(items, *, add=(), remove=()) -> list[str]:
    """去重保序 + 枚举过滤 + 按需增/移（不改 low_intent_conf/ambiguous_intent）。"""
    src = items if isinstance(items, (list, tuple)) else []
    removals = set(remove)
    out: list[str] = []
    for item in src:
        if not isinstance(item, str) or item not in UNCERTAINTY_ENUMS:
            continue
        if item in removals or item in out:
            continue
        out.append(item)
    for token in add:
        if token in UNCERTAINTY_ENUMS and token not in out:
            out.append(token)
    return out


def _gap_triggered(gap: str) -> bool:
    """provider_missing / blocked_readonly_only（真实 dispatcher 带 :cap 后缀）/ executor_unavailable。"""
    if gap in ("provider_missing", "blocked_readonly_only", "executor_unavailable"):
        return True
    return bool(gap.startswith("blocked_readonly_only:"))


def _make_key(frame_id: str, plan_id: str, goal_id: str, status: str,
              evidence_ids: list[str], external_unverified: bool) -> str:
    src = "|".join([frame_id, plan_id, goal_id, status,
                    ",".join(evidence_ids), str(bool(external_unverified))])
    return hashlib.sha256(src.encode("utf-8", errors="replace")).hexdigest()[:16]


def backfill_frame_confidence(frame: dict, action_result: dict, *,
                              policy: dict | None = None,
                              now: float | None = None) -> tuple[dict, dict]:
    """返回 (frame_copy, backfill_meta)；不修改入参。"""
    if not isinstance(frame, dict) or not isinstance(action_result, dict):
        return copy.deepcopy(frame), {"gap": "bad_input", "changed": False}

    original = frame
    out = copy.deepcopy(frame)
    result = action_result
    pol = policy if isinstance(policy, dict) else {}
    vw = _weight(pol.get("verified_weight", DEFAULT_VERIFIED_WEIGHT),
                 DEFAULT_VERIFIED_WEIGHT)
    uw = _weight(pol.get("unverified_weight", DEFAULT_UNVERIFIED_WEIGHT),
                 DEFAULT_UNVERIFIED_WEIGHT)
    policy_used = {"verified_weight": vw, "unverified_weight": uw}
    backfilled_at = _num(now if now is not None else 0.0, 0.0)

    fid = frame.get("frame_id") if isinstance(frame.get("frame_id"), str) else ""
    rfid = result.get("frame_id") if isinstance(result.get("frame_id"), str) else ""
    plan_id = _str(result.get("plan_id"))
    goal_id = _str(result.get("goal_id"))
    status = _str(result.get("status"))
    gap = _str(result.get("gap"))
    external_unverified = result.get("external_unverified") is True

    evidence = _evidence_list(result)
    evidence_ids = [_str(_e.get("id")) for _e in evidence]
    unverified_count = sum(1 for _e in evidence if _e.get("unverified") is True)
    verified_count = len(evidence) - unverified_count
    if evidence:
        raw = sum(uw if _e.get("unverified") is True else vw for _e in evidence)
        ev_conf = max(0.0, min(1.0, raw / float(len(evidence))))
        ev_conf = float(round(ev_conf, 6))
    else:
        ev_conf = 0.0

    old_exec = _frame_conf(out, "execution_confidence")
    old_ev = _frame_conf(out, "evidence_confidence")
    backfill_key = _make_key(fid, plan_id, goal_id, status, evidence_ids,
                             external_unverified)
    meta = {
        "changed": False,
        "backfill_key": backfill_key,
        "frame_id": fid,
        "plan_id": plan_id,
        "goal_id": goal_id,
        "status": status,
        "gap": gap,
        "evidence_count": len(evidence),
        "verified_count": verified_count,
        "unverified_count": unverified_count,
        "evidence_ids": evidence_ids,
        "evidence_confidence": old_ev,
        "execution_confidence": old_exec,
        "execution_corrected": False,
        "policy_used": policy_used,
        "backfilled_at": backfilled_at,
    }

    # 对账：语义帧只有 frame_id；空/不一致 → 不写（原帧拷贝返回）
    if not (fid and rfid and fid == rfid):
        meta["gap"] = "frame_mismatch"
        meta["changed"] = False
        return out, meta

    new_exec = old_exec
    execution_corrected = False
    add_tokens: list[str] = []
    remove_tokens: list[str] = []
    add_insufficient = False
    ev_out = ev_conf
    needs = frame.get("evidence_needs")

    if status == "ok":
        if old_exec == 0.0:
            execution_corrected = True
        new_exec = 1.0
        remove_tokens.append("executor_unavailable")
    elif status in ("blocked", "unsupported") and _gap_triggered(gap):
        new_exec = 0.0
        add_tokens.append("executor_unavailable")
    elif status == "truthful_gap":
        ev_out = 0.0
        add_insufficient = True
    elif status in ("needs_clarify", "error"):
        pass

    if status not in ("needs_clarify", "error"):
        if not evidence and (bool(needs) or status == "truthful_gap"):
            add_insufficient = True
    if add_insufficient:
        add_tokens.append("evidence_insufficient")

    unc = _clean_uncertainties(
        out.get("uncertainties"), add=add_tokens, remove=remove_tokens)
    out["uncertainties"] = unc
    confs = out.get("confidences")
    if not isinstance(confs, dict):
        confs = {}
        out["confidences"] = confs
    confs["evidence_confidence"] = float(ev_out)
    confs["execution_confidence"] = float(new_exec)

    meta["changed"] = bool(out != original)
    meta["evidence_confidence"] = float(ev_out)
    meta["execution_confidence"] = float(new_exec)
    meta["execution_corrected"] = bool(execution_corrected)
    meta["gap"] = gap
    return out, meta
