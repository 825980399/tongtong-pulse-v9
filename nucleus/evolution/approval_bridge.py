# -*- coding: utf-8 -*-
"""nucleus/evolution/approval_bridge.py —— 439 刀1：审批桥（**只出建议，不改状态**）。

【为什么需要（T0 实测 2026-11-03）】
  · `PatchAutoApprover` 是个 28KB 的类，**生产里零实例化**（唯一命中是 CI 回放数据串）；
  · `PatchManager.approve_patch()` 存在，但**只接受下标 index**，且只有人工 CLI 会调；
  · 结果：`runtime_verified` 之后**没有任何东西把它变成 `approved`** ——
    「验证通过」到「可以应用」之间是一座断桥。438 批把 pending 从 9 清到 1 之后，
    剩下这 1 条同样卡在这里。

【分工（硬边界，单测守着）】
    PatchAutoApprover.classify()  → **建议**（问「这条该不该放行」）
    本模块 decision()             → **闸门复核**（八项硬条件逐条判，缺一不放过）
    本模块 record()               → **落盘**（data/patches/auto_approved.json，只写决策）
    PatchManager.approve_patch_by_id() → **唯一状态写口**（status 只能由它改）

★本模块**绝不** import 任何执行器、绝不写 pending、绝不改源码。
  它只返回 `{"approved": bool, "gates": {...}, "reason": str}`；
  要真改状态必须调用方显式拿 `PatchManager` 去写 —— 这样「桥」和「闸」不会互相掩护。

【八项硬条件（任务书原文逐条落地）】
    ① risk_level == 低
    ② trust_score >= M439_APPROVE_MIN_TRUST（缺省 60）
    ③ confidence == high（复用 PatchAutoApprover._confidence 的归一）
    ④ baseline_errors > 0（438 刀2/439 刀2 的基线；缺失或 0 一律不放行）
    ⑤ problem_gone is True（必须是显式布尔真，不从 status/理由串反推）
    ⑥ blast <= 1（改动波及文件数）
    ⑦ 非核心文件（nucleus/ · main.py · config.py 视为核心，一律人工）
    ⑧ 单文件（只允许一个 target file）
"""
from __future__ import annotations

import json
import os
import sys
import time
from typing import Any

from nucleus._silent_except import silent_exc  # ★460 批：自裁决接线的静默 except 记账

#: 核心代数：命中即人工（不自动）
CORE_PREFIXES = ("nucleus/", "nucleus\\", "main.py", "config.py", "utils/")

#: 决策落盘（相对仓根）
DECISION_REL = os.path.join("data", "patches", "auto_approved.json")

# ★493.472 WP8/P3：核心路径判定（PATH_RESOLVE 开时走 resolve_under_root；关时旧 startswith 逐字）
_M49472_CORE_SHADOW = {"compared": 0, "diff": 0}


def _m49472_switch(name: str, default: bool = False) -> bool:
    try:
        from nucleus.data.m49472_utils import switch_on as _so
        return bool(_so(name, default))
    except Exception as _e:
        _log_debug("读开关 %s 失败: %s", name, _e)
        return bool(default)


def _m49472_core_prefixes_for_resolve() -> list:
    _roots = list(CORE_PREFIXES)
    if _m49472_switch("ENABLE_M49470_CORE_INCLUDE_ORGANS", False):
        _roots.extend(["organs/", "organs\\"])
    return _roots


def _m49472_is_core_files(files: list) -> list:
    """返回位于核心路径的文件列表（PATH_RESOLVE 关时旧 startswith 逐字）。"""
    if _m49472_switch("ENABLE_M49470_PATH_RESOLVE", False):
        from nucleus.data.path_utils import resolve_under_root
        _roots = _m49472_core_prefixes_for_resolve()
        _proot = os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))))
        return [f for f in files
                if resolve_under_root(str(f), _roots, root=_proot)]
    _core = [f for f in files if any(str(f).replace("\\", "/").startswith(p)
                                     for p in CORE_PREFIXES)]
    # A/B 影子对照（仅计数/DEBUG，不改变判定）
    try:
        from nucleus.data.path_utils import resolve_under_root
        _roots = _m49472_core_prefixes_for_resolve()
        _proot = os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))))
        for _f in files:
            _sh = bool(resolve_under_root(str(_f), _roots, root=_proot))
            _old = any(str(_f).replace("\\", "/").startswith(p) for p in CORE_PREFIXES)
            _M49472_CORE_SHADOW["compared"] += 1
            if _sh != _old:
                _M49472_CORE_SHADOW["diff"] += 1
    except Exception as _se:
        _log_debug("core shadow 对比失败: %s", _se)
    return _core

DEFAULT_MIN_TRUST = 60.0


def _cfg(name: str, default: Any) -> Any:
    try:
        _c = sys.modules.get("config")
        if _c is None:
            return default
        return getattr(_c, name, default)
    except Exception as _e:
        _log_debug("读 config.%s 失败: %s", name, _e)
        return default


def _log_debug(msg: str, *args: Any) -> None:
    import logging
    logging.getLogger("pulse.module.approval_bridge").debug(msg, *args)


def enabled() -> bool:
    """`ENABLE_M439_APPROVAL_BRIDGE`（缺省 True）。关 ⇒ 只记录不调用写口。"""
    return bool(_cfg("ENABLE_M439_APPROVAL_BRIDGE", True))


def min_trust() -> float:
    try:
        return float(_cfg("M439_APPROVE_MIN_TRUST", DEFAULT_MIN_TRUST))
    except (TypeError, ValueError) as _e:
        _log_debug("min_trust 取值非法，回落 60: %s", _e)
        return DEFAULT_MIN_TRUST


def max_risk() -> int:
    """自动审批风险上限（读 config.EVOLUTION_CONFIG，缺省 2=低档；与 min_trust 同写法）。"""
    try:
        _e = _cfg("EVOLUTION_CONFIG", {}) or {}
        return int(_e.get("auto_apply_max_risk", 2))
    except (TypeError, ValueError) as _e2:
        _log_debug("max_risk 取值非法，回落 2: %s", _e2)
        return 2


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).strip())
    except (TypeError, ValueError) as _e:
        _log_debug("_num 取值非法(%r): %s", v, _e)
        return None


def _confidence(patch: dict) -> str:
    """与 `PatchAutoApprover._confidence` 同源（同一份 token 归一），不另立口径。"""
    try:
        from nucleus.evolution.PatchAutoApprover import PatchAutoApprover
        return PatchAutoApprover._confidence(patch)
    except Exception as _e:
        _log_debug("取 confidence 失败: %s", _e)
        return str(patch.get("confidence") or "").strip().lower() or "unknown"


def target_files(patch: dict) -> list[str]:
    """补丁波及的文件清单（`files` 优先，其次单 `file`）。"""
    _files = patch.get("files")
    if isinstance(_files, (list, tuple, set)):
        _out = [str(x) for x in _files if str(x).strip()]
        if _out:
            return _out
    _one = str(patch.get("file") or "").strip()
    return [_one] if _one else []


def decision(patch: dict) -> dict:
    """八项硬条件逐条判。**纯函数**：不写盘、不改 patch、不碰执行器。

    Returns:
        ``{"approved": bool, "gates": {名字: {"ok": bool, "why": str}}, "reason": str}``
    """
    _g: dict[str, dict] = {}

    def _put(name: str, ok: bool, why: str) -> None:
        _g[name] = {"ok": bool(ok), "why": why}

    _risk = str(patch.get("risk_level") or "").strip()
    try:
        from nucleus.reasoning.PatchManager import PatchManager as _PM332
        _rank332 = _PM332._m346_risk_rank(_risk)
    except Exception as _e332:
        _log_debug("取风险秩失败，按未知处理: %s", _e332)
        _rank332 = None
    _put("risk_low", (_rank332 or 99) <= max_risk(),
         f"risk_level={_risk or '空'} rank={_rank332} 门槛={max_risk()}")

    _trust = _num(patch.get("trust_score"))
    _put("trust", _trust is not None and _trust >= min_trust(),
         f"trust={patch.get('trust_score')!r} 门槛={min_trust():g}")

    _conf = _confidence(patch)
    _put("confidence_high", _conf == "high", f"confidence={_conf}")

    _base = _num(patch.get("baseline_errors"))
    _put("baseline_positive", _base is not None and _base > 0,
         f"baseline_errors={patch.get('baseline_errors')!r}（缺失/0 一律不放行）")

    _gone = patch.get("problem_gone")
    _put("problem_gone_true", _gone is True, f"problem_gone={_gone!r}（只认显式 True）")

    _files = target_files(patch)
    _blast = len(_files)
    _put("blast_le_1", _blast <= 1, f"blast={_blast} 文件={_files}")

    _core = _m49472_is_core_files(_files)
    _put("not_core", not _core, f"核心文件={_core or '无'}")

    _put("single_file", _blast == 1, f"文件数={_blast}")

    _bad = [k for k, v in _g.items() if not v["ok"]]
    return {
        "approved": not _bad,
        "gates": _g,
        "reason": "全部通过" if not _bad else "未通过: " + ", ".join(_bad),
    }


def record(decision_result: dict, patch: dict, root: str | None = None,
           by: str = "auto:bridge") -> dict:
    """把决策追加到 `data/patches/auto_approved.json`（只记录，不改任何状态）。"""
    _root = root or os.path.dirname(os.path.dirname(
        os.path.dirname(os.path.abspath(__file__))))
    _path = os.path.join(_root, DECISION_REL)
    _row = {
        "at": time.time(),
        "at_str": time.strftime("%Y-%m-%d %H:%M:%S"),
        "by": by,
        "patch_id": str(patch.get("id") or ""),
        "file": patch.get("file") or "",
        "method": patch.get("method") or "",
        "approved": bool(decision_result.get("approved")),
        "reason": decision_result.get("reason") or "",
        "gates": {k: v["ok"] for k, v in (decision_result.get("gates") or {}).items()},
        "gate_why": {k: v["why"] for k, v in (decision_result.get("gates") or {}).items()},
        "event_verified": bool(patch.get("verified")),
        "ran_at": time.time(),
    }
    try:
        os.makedirs(os.path.dirname(_path), exist_ok=True)
        if _m49472_switch("ENABLE_M49470_APPROVAL_LEDGER_ATOMIC", True):
            from nucleus.data.atomic_io import lock_for, atomic_write_json
            with lock_for(_path):
                _doc = []
                if os.path.isfile(_path):
                    try:
                        with open(_path, encoding="utf-8") as _f:
                            _doc = json.load(_f)
                        if not isinstance(_doc, list):
                            _doc = []
                    except (OSError, ValueError) as _e:
                        _log_debug("读旧决策文件失败（覆盖重写）: %s", _e)
                        _doc = []
                _doc.append(_row)
                _wr = atomic_write_json(_path, _doc, ensure_ascii=False, indent=1,
                                        fsync=True, explicit=True,
                                        component="approval_bridge.record")
                if not _wr.ok:
                    return {"ok": False, "why": str(_wr.error or "atomic_write_failed"),
                            "path": _path}
            return {"ok": True, "path": _path, "rows": len(_doc)}
        _doc = []
        if os.path.isfile(_path):
            try:
                with open(_path, encoding="utf-8") as _f:
                    _doc = json.load(_f)
                if not isinstance(_doc, list):
                    _doc = []
            except (OSError, ValueError) as _e:
                _log_debug("读旧决策文件失败（覆盖重写）: %s", _e)
                _doc = []
        _doc.append(_row)
        with open(_path, "w", encoding="utf-8") as _f:
            json.dump(_doc, _f, ensure_ascii=False, indent=1)
        return {"ok": True, "path": _path, "rows": len(_doc)}
    except OSError as _e:
        _log_debug("写决策文件失败: %s", _e)
        return {"ok": False, "why": f"{type(_e).__name__}: {_e}", "path": _path}


def maybe_approve(patch: dict, patch_manager: Any, *, by: str = "auto:bridge",
                  root: str | None = None) -> dict:
    """完整一键：判 → 记录 → （全过才）调用 PatchManager 的**唯一状态写口**。

    Args:
        patch: 待审批补丁字典（必须已带 baseline_errors / problem_gone 等闸门字段）。
        patch_manager: 提供 `approve_patch_by_id` 的 PatchManager 实例。

    Returns:
        ``{"approved","reason","recorded","status_written","write_result"}``
    """
    _d = decision(patch)
    _rec = record(_d, patch, root=root, by=by)
    _out = {"approved": _d["approved"], "reason": _d["reason"],
            "gates": _d["gates"], "recorded": _rec}

    if not _d["approved"]:
        _out["status_written"] = False
        return _out

    if not enabled():
        _out["status_written"] = False
        _out["write_result"] = {"ok": False, "reason": "ENABLE_M439_APPROVAL_BRIDGE=False"}
        return _out

    _writer = getattr(patch_manager, "approve_patch_by_id", None)
    if not callable(_writer):
        _out["status_written"] = False
        _out["write_result"] = {"ok": False, "reason": "PatchManager 无 approve_patch_by_id"}
        return _out

    _wr = _writer(str(patch.get("id") or ""), by=by,
                  reason=_d["reason"],
                  judged_by="m439_approval_bridge")
    _out["status_written"] = bool(_wr.get("ok"))
    _out["write_result"] = _wr
    # ★493.108 刀2：把写口给出的具体 blocked（如 `status_write_not_found`）提到顶层，
    #   供 `maybe_approve_scoped` 原样透传；无则不填（保持正常路径逐字段不变）。
    _out["blocked"] = str(_wr.get("blocked") or "")
    return _out


# ==================== ★447刀1：接进生产的「安全边界 + 全留痕」外层 ====================
#
# 【为什么要有这一层，而不是直接调 maybe_approve】
# 439 的 `maybe_approve()` 只回答「八闸过不过」，它不知道生产侧答应过什么。
# 447 的接线边界（小林拍板）是四条**额外**约束，八闸里一条都没有：
#   ① 只对 risk=低（八闸①）**且** 非核心（八闸⑦）**且** 单文件（八闸⑧）**且** blast≤1（八闸⑥）开
#      —— 这四条与八闸重合，但**必须单独再判一次**：八闸是"能不能放行"，
#      这里是"本批接线敢不敢自动放行"，两者日后会各自演化，不能共用一个布尔。
#   ② 每天最多自动批准 1 条（八闸里没有频次概念）
#   ③ 失败自动回滚（由 PatchManager 既有的 rollback/applied 机制负责，本层只记）
#   ④ 所有决策留痕（含被边界挡下的那些 —— 它们才是"为什么今天没批准"的答案）
#
# ★本层**不改任何闸判据**：`decision()` 一个字没动；放行仍由
#   `PatchManager.approve_patch_by_id()` 这个唯一写口执行。
# ★本层**不 import 执行器**，不写 pending、不改源码 —— 与模块原有的硬边界一致。

#: 审批留痕（相对仓根）
APPROVAL_TRACE_REL = os.path.join("data", "patches", "approval_trace.jsonl")


def approval_trace_path(root: str | None = None, now: float | None = None) -> str:
    """审批留痕文件绝对路径。`root` 供隔离验证注入；生产不传。

    ★493.472 P2：ENABLE_M49470_APPROVAL_TRACE_DAILY 开时按本地日写
    `approval_trace_YYYYMMDD.jsonl`；关时旧单文件路径逐字不变。
    """
    _root = root or os.path.dirname(os.path.dirname(
        os.path.dirname(os.path.abspath(__file__))))
    if _m49472_switch("ENABLE_M49470_APPROVAL_TRACE_DAILY", False):
        _ts = float(now if now is not None else time.time())
        _day = time.strftime("%Y%m%d", time.localtime(_ts))
        _dir = os.path.join(_root, "data", "patches")
        return os.path.join(_dir, f"approval_trace_{_day}.jsonl")
    return os.path.join(_root, APPROVAL_TRACE_REL)


def prune_approval_trace_daily(root: str | None = None,
                               keep_days: int | None = None,
                               now: float | None = None) -> int:
    """★493.472 P2：清理本批按日 trace 文件（仅 approval_trace_YYYYMMDD.jsonl），不删旧单文件。"""
    try:
        _root = root or os.path.dirname(os.path.dirname(
            os.path.dirname(os.path.abspath(__file__))))
        _d = os.path.join(_root, "data", "patches")
        if not os.path.isdir(_d):
            return 0
        _days = int(keep_days if keep_days is not None
                    else _cfg("M49470_APPROVAL_TRACE_KEEP_DAYS", 14))
        _now = float(now if now is not None else time.time())
        _cut_day = time.strftime("%Y%m%d", time.localtime(_now - max(0, _days) * 86400.0))
        _removed = 0
        for _fn in os.listdir(_d):
            if not (_fn.startswith("approval_trace_") and _fn.endswith(".jsonl")):
                continue
            _mid = _fn[len("approval_trace_"):-len(".jsonl")]
            if len(_mid) != 8 or not _mid.isdigit():
                continue
            if _mid < _cut_day:
                try:
                    os.remove(os.path.join(_d, _fn))
                    _removed += 1
                except OSError as _e:
                    _log_debug("清理按日审批留痕失败 %s: %s", _fn, _e)
        return _removed
    except Exception as _e:
        _log_debug("清理按日审批留痕异常: %s", _e)
        return 0


def _m480_cap_dedup_on() -> bool:
    """★480 刀3：日额度是否按 `patch_id` 去重（缺省开）。

    显式 False ⇒ 逐字回到「按 approved 行数计费」的旧行为（`None` 视作缺省=开，
    与铁律「只有 None 才算缺省」同向：写 0 不算关）。
    """
    _v = _cfg("M480_APPROVE_CAP_DEDUP", True)
    if _v is None:
        return True
    if isinstance(_v, str):
        return _v.strip().lower() in ("1", "true", "yes", "on")
    return bool(_v)


def daily_cap_info() -> dict:
    """★493.472 P4：日限额生效值 + 来源（config=3 为准；config 不可用回落 code_default=1）。"""
    _c = sys.modules.get("config")
    if _c is None or not hasattr(_c, "M447_APPROVE_DAILY_CAP"):
        return {"effective": 1, "config_fallback": True, "code_default": 1,
                "source": "config_fallback"}
    try:
        _v = int(getattr(_c, "M447_APPROVE_DAILY_CAP"))
    except (TypeError, ValueError) as _e:
        _log_debug("M447_APPROVE_DAILY_CAP 取值非法，回落 1: %s", _e)
        return {"effective": 1, "config_fallback": True, "code_default": 1,
                "source": "config_fallback"}
    return {"effective": _v, "config_fallback": False, "code_default": 1,
            "source": "config"}


def daily_cap() -> int:
    """每天最多自动批准几条（`M447_APPROVE_DAILY_CAP`，缺省/回落 1；<=0 视为关闭自动批准）。"""
    return int(daily_cap_info()["effective"])


def scope_ok(patch: dict) -> tuple[bool, str]:
    """447 安全边界：`risk=低 + 非核心 + 单文件 + blast<=1`。

    Returns:
        ``(ok, why)`` —— `why` 是给人看的判据串（会原样进留痕）。
    """
    _risk = str((patch or {}).get("risk_level") or "").strip()
    _files = target_files(patch or {})
    _core = _m49472_is_core_files(_files)
    _why = []
    if _risk not in ("低", "low"):
        _why.append(f"risk={_risk!r}(需低)")
    if _core:
        _why.append(f"核心文件={','.join(_core)}")
    if len(_files) != 1:
        _why.append(f"文件数={len(_files)}(需1)")
    if len(_files) > 1:
        _why.append(f"blast={len(_files)}(需<=1)")
    return (not _why), ("; ".join(_why) if _why else "边界通过")


def _read_today_rows(root: str | None = None, *,
                     now: float | None = None) -> list:
    """★468刀6：读出**当天**的全部审批留痕行（坏行跳过；读失败返空表）。

    只读、不写。`approved_today` / `approved_today_ids` / `refunded_today_ids`
    共用本口，避免三处各写一遍解析逻辑而慢慢分叉。
    """
    _now = float(now if now is not None else time.time())
    _p = approval_trace_path(root, now=_now)
    _day = time.strftime("%Y-%m-%d", time.localtime(_now))
    _rows: list = []
    try:
        if not os.path.isfile(_p):
            return _rows
        with open(_p, "r", encoding="utf-8") as _f:
            for _line in _f:
                _line = _line.strip()
                if not _line:
                    continue
                try:
                    _row = json.loads(_line)
                except ValueError as _e:
                    _log_debug("审批留痕坏行（跳过，不影响计数）: %s", _e)
                    continue
                if not isinstance(_row, dict):
                    continue
                if str(_row.get("day") or "") != _day:
                    continue
                _rows.append(_row)
    except OSError as _e:
        _log_debug("读审批留痕失败（按 0 计，不阻断）: %s", _e)
        return []
    return _rows


def _pid_of(row: dict) -> str:
    """取 id：留痕行用 `patch_id`，补丁对象用 `id`（两者都要认）。

    只认 `patch_id` 会踩坑：`note_approval_refund` 收到的是**补丁对象**
    （键是 `id`），取空串后一句 "缺 patch_id，跳过" 就静默不退，
    表现为"结算跑了但 refunded=0"（468刀6 首轮探针实测）。
    """
    _r = row or {}
    return str(_r.get("patch_id") or _r.get("id") or "").strip()


def approved_today(root: str | None = None, *, now: float | None = None) -> int:
    """今天（本地日）已经自动批准了多少条 —— 数**留痕**，不数别的账本。

    为什么数留痕而不是 `auto_approved.json`：那份账本只记决策，
    而本层要数的是"本层放行了几条"，两者在人工批准混入后会分叉。

    ★468刀6：**退款结算**（`refund: true` 的留痕行从额度里扣回）。
    病因（T0 实测 2026-11-06）：14:11:21 `patch_llm_1793945467_7587` 被放行，
    随后 apply 失败（`副本验证失败: ['基础缩进不一致（未替换）: original=8 modified=0']`，
    `applied=False` / `problem_fixed=False`）——可额度已经计费了。
    `M447_APPROVE_DAILY_CAP` 缺省 1，当日额度就此用尽：14:13→16:15 共 **12 次**
    审批全部 `blocked=daily_cap`，pending 堆到 9 条、`approved` 恒 0，
    `[422刀3]` 永不触发 apply ⇒ 进化闭环两小时零落地。
    语义修正：额度应绑定「实际落地的改动」，落地失败必须退还。

    去重：同一 `patch_id` 的退款只扣一次（同一件可能失败多次、或被重投重批），
    否则一件失败能把额度扣成负数（虽有 `max(0, ...)` 兜底，语义仍错）。

    ★480 刀3：**批准侧同样按 `patch_id` 去重**。病因见模块注释——
    同一件因「状态没落盘」被反复重投重批，3 次就吃光当日额度，
    当天其余补丁全部 `daily_cap`（活体 2026-11-09 实测）。
    开关 `M480_APPROVE_CAP_DEDUP`，显式 False ⇒ 逐字回到按行计数。
    """
    _refunded: set = set()
    # ★480 刀3：同一条补丁当天被重复放行只计 1 条（额度是"几条件"，不是"几次点击"）。
    #   无 `patch_id` 的行无处去重 ⇒ 仍逐行计数（fail-open，不因缺字段而少算）。
    _dedup = _m480_cap_dedup_on()
    _approved_ids: set = set()
    _n_rows = 0
    _n_no_id = 0        # ★没有 patch_id 的行**单独计**：它们无处去重，只能逐行算
    for _row in _read_today_rows(root, now=now):
        _pid = _pid_of(_row)
        if _row.get("refund") is True:
            if _pid:
                _refunded.add(_pid)
            continue
        if _row.get("approved") is True:
            _n_rows += 1
            if _pid:
                _approved_ids.add(_pid)
            else:
                _n_no_id += 1
    if _dedup:
        # 有 id 的按 id 去重（同一件重复放行只计 1），无 id 的逐行计。
        return max(0, len(_approved_ids - _refunded) + _n_no_id)
    return max(0, _n_rows - len(_refunded))


def approved_today_ids(root: str | None = None, *,
                       now: float | None = None) -> set:
    """★468刀6：当天被放行过**且尚未退款**的 patch_id 集合（退款结算的输入）。"""
    _rows = _read_today_rows(root, now=now)
    _refunded = {_pid_of(_r) for _r in _rows if _r.get("refund") is True}
    return {_pid_of(_r) for _r in _rows
            if _r.get("approved") is True and _pid_of(_r) not in _refunded
            and _pid_of(_r)}


def refunded_today_ids(root: str | None = None, *,
                       now: float | None = None) -> set:
    """★468刀6：当天已退过款的 patch_id 集合（退款幂等判据）。"""
    return {_pid_of(_r) for _r in _read_today_rows(root, now=now)
            if _r.get("refund") is True and _pid_of(_r)}


def note_approval_refund(patch: dict, *, reason: str = "",
                         root: str | None = None,
                         now: float | None = None) -> bool:
    """★468刀6：把**一次额度退还**追加到 `approval_trace.jsonl`。

    与 `note_approval_trace` 分开写：那条要求八闸逐项判定与前后完整内容，
    是「放行决策」的凭证；这里是「事后结算」，手上只有补丁与失败原因。
    两者用同一份留痕文件，靠 `refund: true` 区分——本函数的 `approved`
    恒为 False，绝不会被 `approved_today` 误计为一次放行。

    幂等由调用方保证（先查 `refunded_today_ids`），本函数只负责追加。
    写失败不影响主流程（退不回来最多是少放行一条，不能反过来搞挂循环）。
    """
    _pid = _pid_of(patch or {})
    if not _pid:
        _log_debug("退款留痕缺 patch_id，跳过")
        return False
    _now = float(now if now is not None else time.time())
    _row = {
        "day": time.strftime("%Y-%m-%d", time.localtime(_now)),
        "at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(_now)),
        "ts": round(_now, 3),
        "patch_id": _pid,
        "approved": False,
        "refund": True,
        "blocked": "refund",
        "reason": str(reason or "apply_failed")[:200],
        "source": "bridge_447_refund",
    }
    _p = approval_trace_path(root, now=_now)
    try:
        _d = os.path.dirname(_p)
        if _d:
            os.makedirs(_d, exist_ok=True)
        if _m49472_switch("ENABLE_M49470_APPROVAL_LEDGER_ATOMIC", True):
            from nucleus.data.atomic_io import atomic_append_line
            _wr = atomic_append_line(
                _p, json.dumps(_row, ensure_ascii=False), fsync=True,
                explicit=True, component="approval_bridge.note_approval_refund")
            if not _wr.ok:
                _log_debug("写退款留痕失败（不影响主流程）: %s", _wr.error)
                return False
            return True
        with open(_p, "a", encoding="utf-8") as _f:
            _f.write(json.dumps(_row, ensure_ascii=False) + "\n")
        return True
    except OSError as _e:
        _log_debug("写退款留痕失败（不影响主流程）: %s", _e)
        return False


def note_approval_trace(patch: dict, decision_result: dict, *, approved: bool,
                        hit: str = "", scope: str = "", blocked: str = "",
                        patch_manager: Any = None, root: str | None = None,
                        now: float | None = None) -> bool:
    """把**一次审批判定**追加到 `approval_trace.jsonl`。失败绝不影响主流程。

    任务书硬性要求：补丁 id、八闸每闸的判定结果、最终决策、决策理由、
    **修改前/修改后完整内容**。

    Args:
        decision_result: ``decision()`` 的返回（含 `gates` / `reason`）。
        approved: 最终是否真的放了行（边界挡下时为 False，即使八闸全过）。
        hit: 边界/频次挡下的原因（空串表示没被挡）。
        scope: `scope_ok()` 的判据串。
        blocked: 机器可读的挡下分类：``scope`` / ``daily_cap`` / ``gates`` / ``""``。
    """
    try:
        _now_t = float(now if now is not None else time.time())
        _p = approval_trace_path(root, now=_now_t)
        # ★测试进程 + 默认生产路径 ⇒ 不写（与 446 两个留痕口同款护栏）。
        #   `root` 显式传入（单测都传 tmp）⇒ 照常写。
        if root is None and "pytest" in sys.modules:
            _def = approval_trace_path()
            if _p == _def:
                return False
        _dir = os.path.dirname(_p)
        if _dir:
            os.makedirs(_dir, exist_ok=True)
        _now = _now_t
        _gates = (decision_result or {}).get("gates") or {}
        _patch = patch or {}
        _row = {
            "ts": _now,
            "at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(_now)),
            "day": time.strftime("%Y-%m-%d", time.localtime(_now)),
            "kind": "approval",
            "patch_id": str(_patch.get("id") or "")[:64],
            "file": str(_patch.get("file") or ""),
            "method": str(_patch.get("method") or ""),
            "issue_type": str(_patch.get("issue_type") or ""),
            "risk_level": str(_patch.get("risk_level") or ""),
            "trust_score": _patch.get("trust_score"),
            # 八闸逐条（ok + 判据串）—— 少记一闸，事后就说不清"它为什么没过"
            "gates": {k: {"ok": bool(v.get("ok")), "why": str(v.get("why") or "")}
                      for k, v in _gates.items()},
            "gates_total": len(_gates),
            "gates_passed": sum(1 for v in _gates.values() if v.get("ok")),
            "decision_reason": str((decision_result or {}).get("reason") or "")[:300],
            "approved": bool(approved),
            "blocked": str(blocked or ""),
            "blocked_why": str(hit or "")[:300],
            "scope": str(scope or "")[:300],
            "baseline_errors": _patch.get("baseline_errors"),
            "baseline_source": _patch.get("baseline_source"),
            "problem_gone": _patch.get("problem_gone"),
            # ★留痕铁律：修改前/修改后**完整内容**（不截断）
            "original_code": _patch.get("original_code") or "",
            "modified_code": _patch.get("modified_code") or "",
            "original_len": len(str(_patch.get("original_code") or "")),
            "modified_len": len(str(_patch.get("modified_code") or "")),
        }
        if _m49472_switch("ENABLE_M49470_APPROVAL_LEDGER_ATOMIC", True):
            from nucleus.data.atomic_io import atomic_append_line
            _wr = atomic_append_line(
                _p, json.dumps(_row, ensure_ascii=False), fsync=True,
                explicit=True, component="approval_bridge.note_approval_trace")
            return bool(_wr.ok)
        with open(_p, "a", encoding="utf-8") as _f:
            _f.write(json.dumps(_row, ensure_ascii=False) + "\n")
        return True
    except Exception as _e:
        _log_debug("审批留痕写入失败（不影响判定）: %s: %s", type(_e).__name__, _e)
        return False


# ==================== ★493.472 P1：日限额预留-提交-退款 ====================
_M49472_RESERVE_REL = os.path.join("data", "patches", "approval_reservations.json")
_M49472_RESERVE_STATS = {"would_reserve": 0, "expired_reclaimed": 0,
                         "reserved": 0, "committed": 0, "refunded": 0}
_M49472_RESERVE_STATS_LOCK = __import__("threading").Lock()


def _m49472_reserve_path(root: str | None = None) -> str:
    _root = root or os.path.dirname(os.path.dirname(
        os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(_root, _M49472_RESERVE_REL)


def _m49472_reserve_ttl() -> float:
    try:
        return max(1.0, float(_cfg("M49470_DAILY_CAP_RESERVE_TTL_S", 300.0) or 300.0))
    except (TypeError, ValueError) as _e_ttl:
        _log_debug("reserve ttl 非法，回落 300: %s", _e_ttl)
        return 300.0


def _m49472_stat(key: str, n: int = 1) -> None:
    try:
        with _M49472_RESERVE_STATS_LOCK:
            _M49472_RESERVE_STATS[key] = int(_M49472_RESERVE_STATS.get(key, 0)) + int(n)
    except Exception as _e:
        _log_debug("reserve stats error: %s", _e)


def daily_cap_reserve_stats() -> dict:
    with _M49472_RESERVE_STATS_LOCK:
        _out = dict(_M49472_RESERVE_STATS)
    _out["enabled"] = _m49472_switch("ENABLE_M49470_DAILY_CAP_RESERVE", False)
    return _out


def reserve_approval_slot(patch_id: str, *, root: str | None = None,
                          now: float | None = None,
                          cap: int | None = None) -> dict:
    """预留一个当日额度（幂等/可 TTL 回收/并发互斥）。"""
    _pid = str(patch_id or "").strip()
    _now = float(now if now is not None else time.time())
    _cap = daily_cap() if cap is None else int(cap)
    if not _pid:
        return {"ok": False, "why": "no_patch_id", "idempotent": False}
    _p = _m49472_reserve_path(root)
    try:
        from nucleus.data.atomic_io import atomic_update_json
        _dec = {"ok": False, "why": "reserve_error", "idempotent": False,
                "used": 0, "expired": 0}

        def _mut(_d):
            if not isinstance(_d, dict):
                _d = {}
            _res = _d.get("reservations")
            if not isinstance(_res, dict):
                _res = {}
                _d["reservations"] = _res
            _expired = 0
            for _k, _v in list(_res.items()):
                try:
                    _exp = float((_v or {}).get("expires_at", 0) or 0)
                except (TypeError, ValueError) as _e_exp:
                    _log_debug("reservation expires_at 非法，按过期处理: %s", _e_exp)
                    _exp = 0.0
                if _now >= _exp:
                    _res.pop(_k, None)
                    _expired += 1
            _dec["expired"] = _expired
            _approved_ids = approved_today_ids(root, now=_now)
            _day = time.strftime("%Y-%m-%d", time.localtime(_now))
            # 清理已批准/已退款的陈旧预留
            for _k in list(_res.keys()):
                if _k in _approved_ids:
                    _res.pop(_k, None)
            if _pid in _approved_ids or _pid in _res:
                _dec.update({"ok": True, "idempotent": True,
                             "used": len(_approved_ids) + len(_res),
                             "why": "already_reserved_or_approved"})
                return _d
            _active = len(_res)
            _used = len(_approved_ids) + _active
            if _cap <= 0 or _used >= _cap:
                _dec.update({"ok": False, "why": "daily_cap",
                             "idempotent": False, "used": _used})
                return _d
            _res[_pid] = {"ts": _now, "expires_at": _now + _m49472_reserve_ttl(),
                          "day": _day, "patch_id": _pid}
            _dec.update({"ok": True, "why": "reserved", "idempotent": False,
                         "used": _used + 1})
            return _d

        _wr = atomic_update_json(_p, _mut, default={"reservations": {}},
                                 indent=2, ensure_ascii=False, fsync=True,
                                 explicit=True,
                                 component="approval_bridge.reserve")
        if not _wr.ok:
            return {"ok": False, "why": f"reserve_write_failed:{_wr.error}",
                    "idempotent": False}
        if _dec.get("expired"):
            _m49472_stat("expired_reclaimed", int(_dec["expired"]))
        if _dec.get("ok") and not _dec.get("idempotent"):
            _m49472_stat("reserved", 1)
        return _dec
    except Exception as _e:
        _log_debug("reserve_approval_slot 异常: %s", _e)
        return {"ok": False, "why": f"{type(_e).__name__}: {_e}",
                "idempotent": False}


def _m49472_release_reservation(patch_id: str, *, root: str | None = None,
                                now: float | None = None,
                                stat_key: str = "committed") -> bool:
    _pid = str(patch_id or "").strip()
    if not _pid:
        return False
    _p = _m49472_reserve_path(root)
    if not os.path.isfile(_p):
        return True
    try:
        from nucleus.data.atomic_io import atomic_update_json
        _found = {"v": False}

        def _mut(_d):
            if isinstance(_d, dict) and isinstance(_d.get("reservations"), dict):
                if _pid in _d["reservations"]:
                    _d["reservations"].pop(_pid, None)
                    _found["v"] = True
            return _d

        _wr = atomic_update_json(_p, _mut, default={"reservations": {}},
                                 indent=2, ensure_ascii=False, fsync=True,
                                 explicit=True,
                                 component="approval_bridge.release")
        if _wr.ok and _found["v"]:
            _m49472_stat(stat_key, 1)
        return bool(_wr.ok)
    except Exception as _e:
        _log_debug("release reservation error: %s", _e)
        return False


def commit_approval_reservation(patch_id: str, *, root: str | None = None,
                                now: float | None = None) -> bool:
    return _m49472_release_reservation(patch_id, root=root, now=now,
                                       stat_key="committed")


def refund_approval_reservation(patch_id: str, *, root: str | None = None,
                                now: float | None = None) -> bool:
    return _m49472_release_reservation(patch_id, root=root, now=now,
                                       stat_key="refunded")


def maybe_approve_scoped(patch: dict, patch_manager: Any, *,
                         root: str | None = None,
                         by: str = "auto:bridge_447",
                         now: float | None = None) -> dict:
    """★447刀1：生产用入口 —— 先过安全边界与日限额，再走八闸，全程留痕。

    Returns:
        ``{"approved", "reason", "gates", "blocked", "daily_used", "trace"}``
    """
    _out: dict = {"approved": False, "reason": "", "gates": {},
                  "blocked": "", "daily_used": 0, "trace": False}
    if not isinstance(patch, dict) or not patch:
        _out["reason"] = "patch 为空"
        _out["blocked"] = "scope"
        return _out

    # ★493.354 刀2(A116方案2)：窄口风险降级只在 tests/ + AST 等价时生效
    try:
        from nucleus.evolution.patch_risk_downgrade import effective_patch as _eff354
        _p354, _dd354, _why354 = _eff354(patch)
        if _dd354:
            _log_debug("[493.354][A116] AST等价降级 risk→低")
            patch = _p354
    except Exception as _e354:
        silent_exc(_e354, "approval_bridge.maybe_approve_scoped.downgrade354", level="debug")

    _scope_ok, _scope_why = scope_ok(patch)
    _out["scope"] = _scope_why
    if not _scope_ok:
        _out["blocked"] = "scope"
        _out["reason"] = "安全边界拦下: " + _scope_why
        _out["trace"] = note_approval_trace(
            patch, {"gates": {}, "reason": _out["reason"]}, approved=False,
            hit=_scope_why, scope=_scope_why, blocked="scope", root=root, now=now)
        _log_debug("[447刀1] 边界拦下 %s: %s", str(patch.get("id") or "")[:16], _scope_why)
        return _out

    _cap = daily_cap()
    _m49472_reserve_on = _m49472_switch("ENABLE_M49470_DAILY_CAP_RESERVE", False)
    if _m49472_reserve_on:
        _rsv = reserve_approval_slot(_pid_of(patch), root=root, now=now, cap=_cap)
        _out["daily_used"] = int(_rsv.get("used", 0) or 0)
        _out["reservation"] = _rsv
        if not _rsv.get("ok"):
            _out["blocked"] = "daily_cap"
            _out["reason"] = (f"日限额预留失败（used={_rsv.get('used', 0)} "
                              f"cap={_cap} why={_rsv.get('why', '')}）")
            _out["trace"] = note_approval_trace(
                patch, {"gates": {}, "reason": _out["reason"]}, approved=False,
                hit=_out["reason"], scope=_scope_why, blocked="daily_cap",
                root=root, now=now)
            return _out
    else:
        _m49472_stat("would_reserve", 1)   # P1 关时只记影子计数
        _used = approved_today(root, now=now)
        _out["daily_used"] = _used
        if _cap <= 0 or _used >= _cap:
            _out["blocked"] = "daily_cap"
            _out["reason"] = f"日限额已用尽（今日已批准 {_used} / 上限 {_cap}）"
            _out["trace"] = note_approval_trace(
                patch, {"gates": {}, "reason": _out["reason"]}, approved=False,
                hit=_out["reason"], scope=_scope_why, blocked="daily_cap",
                root=root, now=now)
            return _out

    # ★460 批：自裁决闭环（星轨对话裁决「让曈曈自己裁决」）。
    #   审批前统一调用既有静态复现探针，回填八闸一直拿不到的证据字段。
    #   ★三道降级：总闸关 / 准入未过 / 依赖异常 ⇒ 一律用**原 patch**，
    #     逐字节回到 460 前行为（可用 ENABLE_M460_SELF_VERDICT=False 做 A/B）。
    #   ★本层不新增写口、不改 decision() 判据、不改原 patch 对象。
    _m460_prep: dict = {}
    _m460_patch = patch
    try:
        from nucleus.evolution.self_verdict import prepare as _m460_prepare
        _m460_prep = _m460_prepare(patch, root=root, now=now)
        if _m460_prep.get("admitted") and isinstance(_m460_prep.get("patch"), dict):
            _m460_patch = _m460_prep["patch"]
    except Exception as _e:
        silent_exc(_e, where="approval_bridge::460 prepare", level="debug")
        _m460_prep = {}
        _m460_patch = patch

    # ★479：`problem_gone` 静态判据（解审批死锁第一层）。
    #   死锁：第五闸要 `problem_gone is True`，而它的语义是「应用后问题真的消失了」
    #   ⇒ 要拿它必须先应用，要应用必须先批准。实测 3 条 verified 补丁全部卡这里。
    #   事实：`problem_gone` 问的是「问题还在不在」，而多数 issue_type 的「问题」
    #   本身就是代码形态（有没有原子写 / 有没有重入守卫 / 方法是否超 200 行 /
    #   有没有裸 except）⇒ AST 即可精确判定，无需真跑。
    #   ★只**回填证据**：不改 decision() 判据、不改闸门、不改原 patch 对象。
    #     探针判 False 或不支持时，`backfill` 返回逐字副本 ⇒ 行为与改前完全一致。
    try:
        from nucleus.evolution.problem_gone_probe import backfill as _m479_backfill
        _m479_p = _m479_backfill(_m460_patch)
        if (_m479_p.get("problem_gone") is True
                and _m460_patch.get("problem_gone") is not True):
            _log_debug("[479] problem_gone 静态判据通过 pid=%s why=%s",
                       _m479_p.get("id"), _m479_p.get("problem_gone_why"))
        _m460_patch = _m479_p
    except Exception as _e479:
        silent_exc(_e479, where="approval_bridge::479 problem_gone", level="debug")

    _r = maybe_approve(_m460_patch, patch_manager, by=by, root=root)
    _out["reason"] = _r.get("reason", "")
    _out["gates"] = _r.get("gates", {})
    _out["approved"] = bool(_r.get("approved")) and bool(_r.get("status_written"))
    if _r.get("approved") and not _r.get("status_written"):
        # ★493.108 刀2：写口给出具体 blocked（如 `status_write_not_found`）⇒ **原样透传**，
        #   不再一律写 `"status_write"`。注意 not_found 时八闸是过的（approved=True），
        #   所以必须**本分支**也透传，否则会落成笼统的 `status_write`。
        _out["blocked"] = str(_r.get("blocked") or "status_write")
        _out["reason"] = (f"{_out['reason']}（状态未写成: "
                          f"{(_r.get('write_result') or {}).get('reason', '')}）")
    elif not _r.get("approved"):
        # ★493.108 刀2：上游给出具体 blocked（如 `status_write_not_found`）⇒ **原样透传**；
        #   不再一律伪装成 "gates"（条目消失 ≠ 闸门拒绝）。
        _out["blocked"] = str(_r.get("blocked") or "gates")
    _out["trace"] = note_approval_trace(
        patch, _r, approved=_out["approved"], hit="" if _out["approved"] else _out["reason"],
        scope=_scope_why, blocked=_out["blocked"], root=root, now=now)
    if _m49472_reserve_on:
        _pid_rsv = _pid_of(patch)
        if _out["approved"] and not _out["trace"]:
            # ★493.472 P1：留痕写失败不得当已放行
            _out["approved"] = False
            _out["blocked"] = "trace_write_failed"
            _out["reason"] = (f"{_out.get('reason') or ''}（审批留痕写失败，"
                              f"不当已放行）")
            refund_approval_reservation(_pid_rsv, root=root, now=now)
        elif _out["approved"]:
            commit_approval_reservation(_pid_rsv, root=root, now=now)
        else:
            refund_approval_reservation(_pid_rsv, root=root, now=now)

    # ★460 批 finalize：应用后验证；验证失败 ⇒ **真的**按字节快照回退，
    #   并把结构化失败原因写进既有 patch_failure_experience（下次生成 prompt 会带提醒）。
    #   ★留痕/回退绝不改变审批返回值（日志不决定返回值，铁律40）。
    if _m460_prep:
        try:
            from nucleus.evolution.self_verdict import finalize as _m460_finalize
            _m460_fin = _m460_finalize(_m460_prep, _out, patch_manager,
                                       root=root, now=now)
            _out["self_verdict"] = {
                "verdict": _m460_fin.get("verdict"),
                "verified": _m460_fin.get("verified"),
                "rolled_back": _m460_fin.get("rolled_back"),
                "why": str(_m460_fin.get("why") or "")[:120],
            }
        except Exception as _e:
            silent_exc(_e, where="approval_bridge::460 finalize", level="debug")
    return _out
