# -*- coding: utf-8 -*-
"""audit_problem_pool_consumer.py —— 问题池「行动消费口」（第346批 刀1 · P0 主线）。

## 为什么需要本模块（洞鉴「发现→行动无桥」的真实断点）

345 批把池落了盘（`audit_problem_pool.persist_pool`）、也接回了读（`restart_continuity`），
但**没有任何一处把池里的条目变成"要做的事"**：

    code_defect 不会转成补丁候选 · experience 不转优化项 · pollution 不转清理动作

于是「发现」与「行动」之间仍然断在"落盘→行动"这一段——池只是个越积越多的账本。
本模块补的就是这一段，且**只做一段**：读池 → 分流 → 挂到既有行动面 → 状态推进。
**不重建池、不改审查、不动分诊链路**。

## 三条设计约束（都不是风格问题）

1. **不阻塞审查主链**：`consume_pool` 由 `main.py` 的主循环节拍调用（每
   `_POOL_CONSUME_TICKS` 秒），**不在** `run_parallel_audit` 的调用栈里。审查该多久
   还是多久，消费慢只影响消费自己。
2. **池空不造假**：无快照 / 无 open 条目 ⇒ `state="noop_pool_empty"`，
   **不返回 0 消费冒充"跑过了"**（铁律156/166：没生效与生效但产出 0 必须可区分）。
3. **不伪造代码**：池条目只有 `file/method/line/desc`，**没有任何代码文本**。
   所以 `code_defect` 的产物是**候选工单**（`state="candidate_pending_approval"`，
   明确缺 `original_code`/`modified_code`），**不是**可直接审批的补丁；
   只有当条目自身携带完整代码时才真正落进 `PatchManager.save_pending_patch` 的
   审批流（`status="pending"`，**永不 auto_apply**）。

## 状态推进与幂等

`open → claimed`（消费中）。被消费条目在池里留痕
`[346池] consume <id> → <route>`（写进 `status_history[].note`），
下轮只取 `status=="open"` ⇒ **不重复消费**。
路由文件按 `id` 去重追加 ⇒ 即使状态推进失败，重跑也不会产生重复工单。

## 与 345 刀2「三类出口」的分工

- `audit_problem_pool.export_routes`：**出口快照**（每拍整体重写，回答"池里各出口有哪些"）。
- 本模块：**行动队列**（按天追加、按 id 去重，回答"已经被认领去做的事有哪些"）。
两者不互相替代：前者是视图，后者是工单。
"""

from __future__ import annotations

import json
import os
import time

from nucleus import audit_problem_pool as _pool
from nucleus._silent_except import silent_exc
from nucleus.truth_foundation import m49482_flag
from nucleus.drop_tracker import note_drop

from nucleus.logger import get_module_logger

_module_logger = get_module_logger(__name__)

#: 每拍消费上限（任务书建议 ≤10）。★只限制"本拍认领多少"，
#: **不是**"只看前 N 条"——筛选必须先遍历全池再截断（铁律163）。
CONSUME_BATCH_MAX = 10

#: 每拍最多打印多少条 trace（防刷屏；未打印的计数如实报出）
TRACE_PRINT_MAX = 20

#: 优化项 / 清理队列落盘目录（相对项目根）
OPTIMIZE_DIR_LITERAL = "data/reports/optimize"
CLEANUP_DIR_LITERAL = "data/reports/cleanup"

OPTIMIZE_DIR_REL = os.path.join(*OPTIMIZE_DIR_LITERAL.split("/"))
CLEANUP_DIR_REL = os.path.join(*CLEANUP_DIR_LITERAL.split("/"))

#: 补丁候选工单文件名（落在池目录下的 routes/，与 345 三类出口同处可 grep）
PATCH_CANDIDATE_FILE = "patch_candidates.jsonl"

#: 消费 trace 前缀（可 grep 的唯一标记）
TRACE_TAG = "[346池] consume"

#: severity 排序权重（高优先被认领）
_SEV_WEIGHT = {"high": 3, "medium": 2, "low": 1}


def _project_root() -> str:
    """项目根（★346刀6：与 `audit_problem_pool._project_root` 同一修法）。

    本模块同样在 `nucleus/` 下 ⇒ 只上溯两级就是项目根。硬编码层级会让
    默认路径落到**仓库父目录**（345 遗留问题，346 刀6 实证并修正）。
    """
    _cur = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    _first = _cur
    for _ in range(4):
        if (os.path.isfile(os.path.join(_cur, "main.py"))
                and os.path.isfile(os.path.join(_cur, "config.py"))):
            return _cur
        _parent = os.path.dirname(_cur)
        if _parent == _cur:
            break
        _cur = _parent
    _module_logger.warning(
        "[346池] 消费口项目根定位失败（无 main.py/config.py），退回 %s", _first)
    return _first


def _enabled(explicit: bool | None = None) -> bool:
    """灰度开关：显式参数 > 环境变量 `PULSE_POOL_CONSUME=0` > `config` > 默认 True。"""
    if explicit is not None:
        return bool(explicit)
    _env = os.environ.get("PULSE_POOL_CONSUME", "").strip()
    if _env in ("0", "false", "False", "off"):
        return False
    try:
        import config as _cfg
        return bool(getattr(_cfg, "ENABLE_AUDIT_POOL_CONSUME", True))
    except Exception as _e:
        silent_exc(_e, "audit_problem_pool_consumer._enabled 读开关", level="debug")
        return True


def _dir_of(kind: str, root: str | None = None) -> str:
    """产物目录（相对项目根；隔离时可经 `root` 注入）。"""
    _root = str(root) if root else _project_root()
    return os.path.join(_root, OPTIMIZE_DIR_REL if kind == "optimize" else CLEANUP_DIR_REL)


def _sev_rank(entry: dict) -> int:
    return _SEV_WEIGHT.get(str(entry.get("severity") or "").lower(), 1)


def _dedup_key_of(entry: dict) -> str:
    return str(entry.get("dedup_key") or entry.get("id") or "")


def select_consumable(entries: list, limit: int = CONSUME_BATCH_MAX) -> list:
    """从**整池**里挑出待消费条目（★先遍历全池，再排序，最后截断）。

    只取 `status == "open"`：`claimed` 及以上视为"已被认领"，不重复消费；
    `fixed/verified/wontfix` 是终态或处置中，同样不取。

    排序：severity 高优先 → first_seen 早优先（老问题先做）→ dedup_key（保证确定性）。
    """
    _open: list = []
    for _e in entries:
        if not isinstance(_e, dict):
            continue
        if str(_e.get("status") or _pool.STATUS_OPEN) != _pool.STATUS_OPEN:
            continue
        if not _dedup_key_of(_e):
            continue
        _open.append(_e)
    _open.sort(key=lambda e: (-_sev_rank(e), _pool._first_ts(e) or 0.0, _dedup_key_of(e)))
    _n = max(0, int(limit))
    return _open[:_n]


def _read_jsonl_ids(path: str) -> set:
    """读既有 jsonl 的 id 集合（去重用）。读不到返回空集（首次运行合法）。"""
    _ids: set = set()
    if not os.path.isfile(path):
        return _ids
    try:
        with open(path, encoding="utf-8") as _f:
            for _line in _f:
                _line = _line.strip()
                if not _line:
                    continue
                try:
                    _d = json.loads(_line)
                except ValueError as _m360e:
                    # ★360刀3：坏行工单**静默丢失** ⇒ 回写对账永远差这一笔
                    note_drop("audit_problem_pool_consumer._read_jsonl_ids",
                              "bad_line", "%s" % _m360e)
                    continue
                if isinstance(_d, dict) and _d.get("id"):
                    _ids.add(str(_d["id"]))
    except OSError as _e:
        silent_exc(_e, "audit_problem_pool_consumer._read_jsonl_ids 读失败", level="warning")
    return _ids


def _append_jsonl_dedup(path: str, records: list) -> dict:
    """按 `id` 去重追加（读旧 → 合并 → `.tmp` → `os.replace`）。

    ★写盘一律「先算 data → 写 .tmp → os.replace」，绝不 `open(p,"wb").write(expr)`
    （铁律182：`open` 先截断、表达式后求值，一抛异常就留 0 字节）。
    """
    _out = {"path": path, "appended": 0, "skipped": 0, "ok": False}
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
    except OSError as _e:
        silent_exc(_e, "audit_problem_pool_consumer._append_jsonl_dedup 建目录", level="warning")
        return _out
    _seen = _read_jsonl_ids(path)
    _lines: list = []
    for _r in records:
        _id = str((_r or {}).get("id") or "")
        if not _id or _id in _seen:
            _out["skipped"] += 1
            continue
        _seen.add(_id)
        _lines.append(json.dumps(_r, ensure_ascii=False))
        _out["appended"] += 1
    if not _lines:
        _out["ok"] = True
        return _out
    try:
        _old = b""
        if os.path.isfile(path):
            with open(path, "rb") as _f:
                _old = _f.read()
        _payload = _old + ("\n".join(_lines) + "\n").encode("utf-8")
        _tmp = path + ".tmp"
        with open(_tmp, "wb") as _f:
            _f.write(_payload)
        os.replace(_tmp, path)
        _out["ok"] = True
    except OSError as _e:
        silent_exc(_e, "audit_problem_pool_consumer._append_jsonl_dedup 写失败", level="warning")
    return _out


# ========== ★493.484 A203-P0 WP4：patch_candidates 幂等重判 upsert ==========
def _m49482_candidate_protected(old: dict) -> bool:
    if old.get("approval_written") is True:
        return True
    if (old.get("approval_written") is None
            and old.get("approval_patch_id")
            and not old.get("approval_error")):
        return True
    return False


def _m49482_upsert_patch_candidates(path: str, records: list, now: float) -> dict:
    """patch_candidates 专用 upsert：同 id 覆盖旧行（保持行序/首次时间），新 id 追加。"""
    _out = {"path": path, "ok": False, "appended": 0, "updated": 0, "skipped": 0}
    _lines: list = []
    try:
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as _f:
                _lines = list(_f.read().splitlines())
    except OSError as _e_rd:
        silent_exc(_e_rd, where="audit_problem_pool_consumer._m49482_upsert.read",
                   level="warning")
        return _out
    _index: dict = {}
    _parsed: dict = {}
    for _i, _line in enumerate(_lines):
        _s = _line.strip()
        if not _s:
            continue
        try:
            _o = json.loads(_s)
        except ValueError as _e_p:
            silent_exc(_e_p, where="audit_problem_pool_consumer._m49482_upsert.parse",
                       level="debug")
            continue
        if isinstance(_o, dict) and _o.get("id"):
            _id = str(_o.get("id"))
            if _id not in _index:
                _index[_id] = _i
                _parsed[_i] = _o
    _changed = False
    for _rec in (records or []):
        if not isinstance(_rec, dict):
            _out["skipped"] += 1
            continue
        _id = str(_rec.get("id") or "")
        if not _id:
            _out["skipped"] += 1
            continue
        if _id in _index:
            _idx = _index[_id]
            _old = _parsed.get(_idx) or {}
            if _m49482_candidate_protected(_old):
                _out["skipped"] += 1
                continue
            _first = (_old.get("first_seen_at") or _old.get("first_seen_ts")
                      or _old.get("consumed_at") or now)
            _new = dict(_rec)
            _new["id"] = _id
            _new["first_seen_at"] = _first
            _new["consumed_at"] = _old.get("consumed_at") or _first
            _new["last_seen_at"] = now
            _new["rejudged"] = True
            _new["rejudge_count"] = int(_old.get("rejudge_count") or 0) + 1
            _new["rejudged_at"] = now
            _lines[_idx] = json.dumps(_new, ensure_ascii=False)
            _parsed[_idx] = _new
            _changed = True
            _out["updated"] += 1
        else:
            _new = dict(_rec)
            _new["id"] = _id
            _first = (_rec.get("first_seen_at") or _rec.get("consumed_at") or now)
            _new["first_seen_at"] = _first
            _new["consumed_at"] = _rec.get("consumed_at") or _first
            _new["last_seen_at"] = _rec.get("last_seen_at") or now
            _new["rejudged"] = False
            _new["rejudge_count"] = 0
            _lines.append(json.dumps(_new, ensure_ascii=False))
            _index[_id] = len(_lines) - 1
            _parsed[_index[_id]] = _new
            _changed = True
            _out["appended"] += 1
    if not _changed:
        _out["ok"] = True
        return _out
    _tmp = path + ".tmp"
    try:
        _dir = os.path.dirname(path)
        if _dir:
            os.makedirs(_dir, exist_ok=True)
        with open(_tmp, "w", encoding="utf-8") as _f:
            _f.write("\n".join(_lines) + "\n")
        os.replace(_tmp, path)
        _out["ok"] = True
    except OSError as _e_wr:
        silent_exc(_e_wr, where="audit_problem_pool_consumer._m49482_upsert.write",
                   level="warning")
        try:
            if os.path.exists(_tmp):
                os.remove(_tmp)
        except OSError as _e_rm:
            silent_exc(_e_rm, where="audit_problem_pool_consumer._m49482_upsert.rm",
                       level="debug")
        _out["ok"] = False
    return _out


def _m49482_with_rejudged(ret: dict, updated: int, on: bool) -> dict:
    if not on:
        return ret
    _r = dict(ret)
    _r["rejudged"] = {"patch_candidates": int(updated or 0)}
    return _r


# ========== ★493.488 C组 LOG-07：认领台账（旁路/只追加/幂等） ==========
def _m49488_round_id(now: float) -> str:
    return "%.6f" % float(now)


def _m49488_with_claim_stats(ret: dict, on: bool, appended: int = 0,
                             duplicate: int = 0, failed: int = 0) -> dict:
    if on:
        ret["claim_ledger_appended"] = int(appended or 0)
        ret["claim_ledger_duplicate"] = int(duplicate or 0)
        ret["claim_ledger_failed"] = int(failed or 0)
    return ret


def _m49488_append_claim_ledger(path: str, records: list) -> dict:
    """只追加认领台账（UTF-8 无 BOM、一行一 JSON，(dedup_key, round_id) 幂等）。"""
    _out = {"appended": 0, "duplicate": 0, "failed": 0}
    _lines: list = []
    _seen: set = set()
    try:
        _need_nl = False
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as _f:
                _txt = _f.read()
            if _txt and not _txt.endswith("\n"):
                _need_nl = True
            for _ln in _txt.splitlines():
                _s = _ln.strip()
                if not _s:
                    continue
                try:
                    _o = json.loads(_s)
                except ValueError as _e_line:
                    _module_logger.debug(
                        "%s 认领台账旧行非 JSON，跳过幂等索引（不重写）: %s",
                        TRACE_TAG, _e_line)
                    continue
                if isinstance(_o, dict):
                    _seen.add((str(_o.get("dedup_key") or ""),
                               str(_o.get("round_id") or "")))
        _batch_seen: set = set()
        for _rec in (records or []):
            if not isinstance(_rec, dict):
                _out["failed"] += 1
                continue
            _pair = (str(_rec.get("dedup_key") or ""),
                     str(_rec.get("round_id") or ""))
            if not _pair[0] or _pair in _seen or _pair in _batch_seen:
                _out["duplicate"] += 1
                continue
            _batch_seen.add(_pair)
            _lines.append(json.dumps(_rec, ensure_ascii=False))
        if _lines:
            _dir = os.path.dirname(path)
            if _dir:
                os.makedirs(_dir, exist_ok=True)
            with open(path, "a", encoding="utf-8", newline="\n") as _f:
                if _need_nl:
                    _f.write("\n")
                for _l in _lines:
                    _f.write(_l + "\n")
            _out["appended"] = len(_lines)
    except Exception as _e_led:
        _module_logger.warning(
            "%s 认领台账写失败（已认领/状态保持，不影响本拍结果）: %s: %s",
            TRACE_TAG, type(_e_led).__name__, _e_led)
        _out["appended"] = 0
        _out["failed"] = max(1, len(_lines) or len(records or []) or 1)
    return _out


# ========== 三族分流 ==========


# ===== ★351刀1③：判死校准闸门（点估计 → 动作）=====
#   背景：350 刀5 首报判死性误报率 70%（裸名口径·上界）；351 刀1 修口径后
#   点估计 31.58%（24/76）仍 > 20% ⇒ 校准档位 candidate_only。
#   闸门位置选在**入审批流之前**：只在「有代码可落」时才谈得上"进不进池"，
#   但校准是更强的否定，必须先报（铁律206）。
CALIB_LEDGER_REL = "data/evolution/death_calibration.jsonl"
CALIB_LEDGER_ENV = "PULSE_DEATH_CALIB_LEDGER"

#: ★351刀1③：**已测出结论**的内置默认档位（台账缺失时用它，不用 unknown 空转）。
#   依据：351 刀1 scoped 口径实测 **24/76 = 31.58%** > 20% 红线
#         （证据 `tmp/p351_root/d1_falsepos.json` → extended.rate_scoped）。
#   为什么内置：本批受「生产 data/ 零写」约束，校准台账由 352 首批活体自写；
#   在台账落盘之前用**测出来的结论**，而不是让闸门停在 unknown（铁律156：
#   不许用"没读到"静默降级成"不拦"）。台账一旦存在即以台账为准。
CALIB_DEFAULT_ACTION = "candidate_only"
CALIB_DEFAULT_RATE = 0.3158
CALIB_DEFAULT_BASIS = "351d1: 24/76=31.58%(scoped) > 20%"

#: ★351刀2：注入路径必须落在这个相对目录下（结构判定，不看文件名·铁律153）
ISOLATION_REL = "tmp"


def calib_ledger_path(root: str | None = None) -> str:
    """校准台账路径（环境变量 > root 派生）。"""
    _env = os.environ.get(CALIB_LEDGER_ENV, "").strip()
    if _env:
        return _env
    return os.path.join(str(root) if root else _project_root(), CALIB_LEDGER_REL)


def _m351_calibration_gate(entry: dict, root: str | None) -> tuple:
    """判死族条目是否放行进池。返回 `(allowed, decision, why)`。

    三档动作（阈值唯一出处 = `zero_break_judge.CALIBRATION_THRESHOLDS`）：
      · `candidate_only`  —— **只产候选不进池**（本轮档位）
      · `split_by_klass`  —— 按 klass 分池分流（放行但打桶标）
      · `keep` / `unknown`—— 维持现状（unknown 也**不改行为**，但如实留痕·铁律156）
    """
    _it = str(entry.get("issue_type") or "")
    try:
        from nucleus.evolution import zero_break_judge as _z
    except Exception as _e:                                     # noqa: BLE001
        silent_exc(_e, "audit_problem_pool_consumer._m351_calibration_gate import",
                   level="warning")
        return True, {}, "judge_unavailable"
    if _it not in _z.DEATH_ISSUE_TYPES:
        return True, {}, "not_death_family"
    _rd = _z.read_calibration(calib_ledger_path(root))
    _dec = _rd.get("decision") or {}
    _act = str(_dec.get("action") or "")
    _src = "ledger"
    if not _act:
        # 台账缺失/空/不可读 ⇒ 用已测出的结论（不是 unknown·铁律156）
        _act = CALIB_DEFAULT_ACTION
        _src = "builtin_default:%s" % CALIB_DEFAULT_BASIS
        _dec = {"action": _act, "rate": CALIB_DEFAULT_RATE, "band": "over_20",
                "source": _src, "ledger_state": _rd.get("state")}
    _dec = dict(_dec)
    _dec["source"] = _dec.get("source") or _src
    if _act == "candidate_only":
        return False, _dec, "candidate_only"
    if _act == "split_by_klass":
        return True, _dec, "split_by_klass:%s" % (str(entry.get("klass") or "none"))
    if _act == "keep":
        return True, _dec, "keep"
    return True, _dec, ("calibration_unmapped(action=%s)" % _act)


def guard_pending_path(path: str | None, root: str | None) -> tuple:
    """★351刀2 守卫：注入路径必须在隔离根（`<root>/tmp/`）内，且不得等于生产路径。

    判定只看**路径结构**（前缀），不看文件名关键字（铁律153）——
    文件名关键字判据会被 `tmp_not_really/pending_patches.json` 这类路径骗过。
    """
    if not path:
        return False, "empty"
    _p = os.path.abspath(str(path))
    _r = os.path.abspath(str(root) if root else _project_root())
    _prod = os.path.join(_r, "data", "patches", "pending_patches.json")
    if os.path.normcase(_p) == os.path.normcase(os.path.abspath(_prod)):
        return False, "is_production_path"
    _iso = os.path.abspath(os.path.join(_r, ISOLATION_REL))
    _pn = os.path.normcase(_p)
    _in = os.path.normcase(_iso)
    if not (_pn == _in or _pn.startswith(_in + os.sep)):
        return False, "outside_isolation_root"
    return True, "ok"


# ========== ★493.489 C组 LOG-08：候选 kind 三分（只读兼容反推） ==========
CANDIDATE_KIND_VALUES = ("calibration_blocked", "missing_code", "candidate_ready")


def candidate_kind_of(rec) -> str:
    """只读纯函数：返回候选 kind；旧行无 kind 时按既有字段兼容反推，非 dict→unknown。"""
    if not isinstance(rec, dict):
        return "unknown"
    _k = str(rec.get("kind") or "")
    if _k in CANDIDATE_KIND_VALUES:
        return _k
    if rec.get("calibration_blocked") is True:
        return "calibration_blocked"
    _req = rec.get("requires")
    if isinstance(_req, list) and ("original_code" in _req or "modified_code" in _req):
        return "missing_code"
    return "candidate_ready"


def _route_patch_candidate(entry: dict, root: str | None, now: float,
                           pending_path: str | None = None,
                           rejudge: bool = False) -> dict:
    """`code_defect` → 补丁候选工单；带完整代码时进 `save_pending_patch` 审批流。

    ★「候选」与「补丁」必须可区分（铁律166）：池条目没有代码，产物只能是工单。
    真落审批流的唯一条件是条目**自带** `original_code` + `modified_code` + `method`。

    ★351刀2：`pending_path` 注入让**消费段可测**。
      · 生产态（默认 `None`）—— 一字不改，仍落 `data/patches/pending_patches.json`；
      · 测试/审计态 —— 注入隔离根路径，`PatchManager` 的守卫链照跑，只有落盘位置换。
      守卫见 `guard_pending_path`：越界/等于生产路径一律拒绝（不做"就近写入"）。
    """
    _id = _dedup_key_of(entry)
    _m49489_on = bool(m49482_flag("M49489_CANDIDATE_KIND_SPLIT"))
    _rec = {
        "id": _id,
        "source": "audit_problem_pool",
        "route": _pool.ROUTE_PATCH_POOL,
        "issue_type": entry.get("issue_type"),
        "severity": entry.get("severity"),
        "file": entry.get("file"),
        "line": entry.get("line"),
        "method": entry.get("method"),
        "desc": entry.get("desc"),
        "state": "candidate_pending_approval",
        "approval_entry": "PatchManager.save_pending_patch",
        "consumed_at": now,
        "original_code": entry.get("original_code") or "",
        "modified_code": entry.get("modified_code") or "",
    }
    # ★351刀1③：校准闸门 —— 判死族在 `candidate_only` 档位下**只产候选不进池**。
    _cal_ok, _cal_row, _cal_why = _m351_calibration_gate(entry, root)
    if _cal_row:
        _rec["calibration"] = {"action": _cal_row.get("action"),
                               "band": _cal_row.get("band"),
                               "rate": _cal_row.get("rate"),
                               "source": _cal_row.get("source"),
                               "why": _cal_why}
    if _cal_why.startswith("split_by_klass"):
        _rec["klass_bucket"] = str(entry.get("klass") or "none")
    if not _cal_ok:
        _rec["requires"] = ["calibration_passed"]
        _rec["approval_written"] = False
        _rec["calibration_blocked"] = True
        if _m49489_on:
            _rec["kind"] = "calibration_blocked"
        if rejudge:
            _rec["rejudge_only"] = True
        _module_logger.info("%s 校准拦下 %s type=%s action=%s rate=%s",
                            TRACE_TAG, _id, _rec["issue_type"],
                            _cal_row.get("action"), _cal_row.get("rate"))
        return _rec

    _has_code = bool(str(_rec["original_code"]).strip()
                     and str(_rec["modified_code"]).strip()
                     and str(_rec["method"] or "").strip())
    if not _has_code:
        # 缺代码 ⇒ 明确列出还缺什么，**不假装已进审批流**
        _rec["requires"] = ["original_code", "modified_code"]
        _rec["approval_written"] = False
        if _m49489_on:
            _rec["kind"] = "missing_code"
        if rejudge:
            _rec["rejudge_only"] = True
        return _rec
    # ★493.489 C组 LOG-08：有完整代码且过校准闸 ⇒ 可审批候选（后续分支均带此 kind）
    if _m49489_on:
        _rec["kind"] = "candidate_ready"
    # ★493.484 A203-P0 WP4：重判只读候选，不写审批/不生成补丁/不建 pending
    if rejudge:
        _rec["requires"] = []
        _rec["approval_written"] = False
        _rec["rejudge_only"] = True
        return _rec
    # ★351刀2：注入路径先过守卫，越界即拒（不"就近写入"、不静默降级）
    if pending_path:
        _g_ok, _g_why = guard_pending_path(pending_path, root)
        if not _g_ok:
            _rec["approval_written"] = False
            _rec["pending_path_rejected"] = _g_why
            _rec["requires"] = ["valid_pending_path"]
            _module_logger.warning("%s 注入路径被拒 %s reason=%s path=%s",
                                   TRACE_TAG, _id, _g_why, pending_path)
            return _rec
    try:
        from nucleus.reasoning.PatchManager import PatchManager
        _pm = PatchManager(str(root) if root else _project_root())
        if pending_path:
            # PatchManager 的守卫链（domain_guard/280def/323归一/325危险词）照跑，
            # 只有落盘位置换成注入路径 —— 替换点选实例属性，不动生产代码（零侵入）。
            _pm._pending_file = os.path.abspath(str(pending_path))
            _rec["pending_path_injected"] = True
            _rec["pending_path"] = _pm._pending_file
        # ★493.150 刀1：接返回值，False 时如实上报（不得把"没入队"当 approval_written=True）
        _m493150_ok = _pm.save_pending_patch({
            "id": "pool_%s" % _id,
            "file": _rec["file"],
            "method": _rec["method"],
            "issue_type": _rec["issue_type"],
            "original_code": _rec["original_code"],
            "modified_code": _rec["modified_code"],
            "description": "问题池消费口产出（346刀1）: %s" % (_rec["desc"] or "")[:300],
            "source": "audit_problem_pool",
            "entry_source": "audit_problem_pool",
            "risk_level": "中",
            "status": "pending",
        })
        _rec["approval_written"] = bool(_m493150_ok)
        _rec["approval_patch_id"] = "pool_%s" % _id
        if not _m493150_ok:
            _module_logger.warning(
                "[493.150] 问题池补丁 save 被拒（未入队）: patch_id=pool_%s file=%s",
                _id, _rec.get("file"))
    except Exception as _e:
        silent_exc(_e, "audit_problem_pool_consumer._route_patch_candidate 入审批流",
                   level="warning")
        _rec["approval_written"] = False
        _rec["approval_error"] = "%s: %s" % (type(_e).__name__, _e)
    return _rec


def _route_optimize(entry: dict, now: float) -> dict:
    """`experience` → 优化项。"""
    return {
        "id": _dedup_key_of(entry),
        "source": "audit_problem_pool",
        "route": _pool.ROUTE_OPTIMIZE_LIST,
        "issue_type": entry.get("issue_type"),
        "klass": entry.get("klass"),
        "severity": entry.get("severity"),
        "file": entry.get("file"),
        "method": entry.get("method"),
        "desc": entry.get("desc"),
        "state": "optimize_item",
        "consumed_at": now,
    }


def _route_cleanup(entry: dict, now: float) -> dict:
    """`pollution`（含 severity 非法值）→ 清理队列。"""
    _rec = {
        "id": _dedup_key_of(entry),
        "source": "audit_problem_pool",
        "route": _pool.ROUTE_CLEANUP_QUEUE,
        "issue_type": entry.get("issue_type"),
        "klass": entry.get("klass"),
        "severity": entry.get("severity"),
        "severity_raw": entry.get("severity_raw", ""),
        "file": entry.get("file"),
        "method": entry.get("method"),
        "desc": entry.get("desc"),
        "state": "cleanup_pending",
        "consumed_at": now,
    }
    if entry.get("severity_invalid"):
        _rec["reason"] = "severity_invalid"
    return _rec


def consume_pool(limit: int | None = None, root: str | None = None,
                 audit_dir_path: str | None = None, now: float | None = None,
                 enable: bool | None = None, dry_run: bool = False,
                 pending_path: str | None = None) -> dict:
    """**唯一消费入口**：读池 → 取 open 条目 → 三族分流 → 落行动队列 → 状态推进。

    Returns: `{state, ...}`，`state` 取值
      · `ok`                       —— 本拍至少认领 1 条
      · `noop_pool_empty`          —— 池为空 / 无 open 条目（**不是失败，也不造假**）
      · `unavailable`              —— 池存在但读不出来（**不猜 0**）
      · `disabled`                 —— 灰度开关关闭
      · `write_failed`             —— 行动队列写失败（状态不推进，避免"认领了却没工单"）
    """
    _m49482_on = bool(m49482_flag("M49482_CANDIDATE_REJUDGE"))
    _m49488_on = bool(m49482_flag("M49488_CLAIM_LEDGER"))
    _m49489_on = bool(m49482_flag("M49489_CANDIDATE_KIND_SPLIT"))
    if not _enabled(enable):
        # ★363刀A3：静默 return 会让人分不清「没跑到」与「跑到但开关关着」
        _module_logger.debug("%s 本拍未消费：灰度开关关闭（enable=%s）",
                             TRACE_TAG, enable)
        return _m49488_with_claim_stats(_m49482_with_rejudged(
            {"state": "disabled", "consumed": 0, "reason": "switch_off"},
            0, _m49482_on), _m49488_on)
    _now = float(now if now is not None else time.time())
    _limit = CONSUME_BATCH_MAX if limit is None else max(0, int(limit))

    _doc = _pool.load_pool(root, audit_dir_path, _now)
    if _doc["state"] == "empty":
        _module_logger.debug("%s 本拍未消费：池快照为空（无 open 条目可认领）",
                             TRACE_TAG)
        return _m49488_with_claim_stats(_m49482_with_rejudged(
            {"state": "noop_pool_empty", "consumed": 0, "pool_total": 0,
             "open_before": 0, "reason": "no_snapshot"}, 0, _m49482_on),
            _m49488_on)
    if _doc["state"] != "ok":
        _module_logger.warning(
            "%s 本拍未消费：池读不出来（state=%s reason=%s）——**不猜 0**",
            TRACE_TAG, _doc.get("state"), _doc.get("reason", ""))
        return _m49488_with_claim_stats(_m49482_with_rejudged(
            {"state": "unavailable", "consumed": 0, "pool_total": None,
             "open_before": None, "reason": _doc.get("reason", "")},
            0, _m49482_on), _m49488_on)

    _entries = _doc["entries"]
    _picked = select_consumable(_entries, _limit)
    _open_before = sum(1 for _e in _entries if isinstance(_e, dict)
                       and str(_e.get("status") or _pool.STATUS_OPEN) == _pool.STATUS_OPEN)
    if not _picked:
        _module_logger.debug(
            "%s 本拍未消费：池内 %d 条、open=%d，但**无可消费条目**（非失败）",
            TRACE_TAG, len(_entries), _open_before)
        return _m49488_with_claim_stats(_m49482_with_rejudged(
            {"state": "noop_pool_empty", "consumed": 0, "pool_total": len(_entries),
             "open_before": _open_before, "reason": "no_open_entry"},
            0, _m49482_on), _m49488_on)

    _cand: list = []
    _opt: list = []
    _cln: list = []
    _traces: list = []
    _by_route: dict[str, int] = {_pool.ROUTE_PATCH_POOL: 0,
                                 _pool.ROUTE_OPTIMIZE_LIST: 0,
                                 _pool.ROUTE_CLEANUP_QUEUE: 0}
    _m49482_pc_path = os.path.join(
        _pool.audit_dir(root, audit_dir_path), "routes", PATCH_CANDIDATE_FILE)
    _m49482_existing_ids = (_read_jsonl_ids(_m49482_pc_path)
                            if _m49482_on else set())
    for _e in _picked:
        _route = str(_e.get("route") or "")
        if _route not in _by_route:
            _route = _pool.classify_route(_e.get("issue_type"), bool(_e.get("severity_invalid")))
        _id = _dedup_key_of(_e)
        if _route == _pool.ROUTE_PATCH_POOL:
            _m49482_rj = bool(_m49482_on and _id in _m49482_existing_ids)
            _cand.append(_route_patch_candidate(
                _e, root, _now, pending_path=pending_path, rejudge=_m49482_rj))
        elif _route == _pool.ROUTE_CLEANUP_QUEUE:
            _cln.append(_route_cleanup(_e, _now))
        else:
            _opt.append(_route_optimize(_e, _now))
        _by_route[_route] += 1
        _traces.append("%s %s → %s" % (TRACE_TAG, _id, _route))

    if dry_run:
        return _m49488_with_claim_stats(_m49482_with_rejudged(
            {"state": "ok", "dry_run": True, "consumed": 0,
             "would_consume": len(_picked), "pool_total": len(_entries),
             "open_before": _open_before, "routes": _by_route,
             "traces": _traces}, 0, _m49482_on), _m49488_on)

    if _cand:
        if _m49482_on:
            _m49482_pc_wr = _m49482_upsert_patch_candidates(
                _m49482_pc_path, _cand, _now)
        else:
            _m49482_pc_wr = _append_jsonl_dedup(_m49482_pc_path, _cand)
    elif _m49482_on:
        _m49482_pc_wr = {"ok": True, "appended": 0, "updated": 0, "skipped": 0}
    else:
        _m49482_pc_wr = {"ok": True}
    _writes = {
        "patch_candidates": _m49482_pc_wr,
        "optimize": _append_jsonl_dedup(
            os.path.join(_dir_of("optimize", root), "optimize_%s.jsonl" % _pool.day_stamp(_now)),
            _opt) if _opt else {"ok": True},
        "cleanup": _append_jsonl_dedup(
            os.path.join(_dir_of("cleanup", root), "cleanup_%s.jsonl" % _pool.day_stamp(_now)),
            _cln) if _cln else {"ok": True},
    }
    _m49482_upd = (int(_writes["patch_candidates"].get("updated", 0))
                   if _m49482_on else 0)
    _bad = [_k for _k, _v in _writes.items() if not _v.get("ok")]
    if _bad:
        _module_logger.warning("%s 行动队列写失败，本拍不推进状态: %s", TRACE_TAG, ",".join(_bad))
        return _m49488_with_claim_stats(_m49482_with_rejudged(
            {"state": "write_failed", "consumed": 0, "pool_total": len(_entries),
             "open_before": _open_before, "routes": _by_route,
             "failed": _bad, "traces": _traces}, _m49482_upd, _m49482_on),
            _m49488_on)

    # 路由已落地才推进状态（顺序不能反：反了就会"认领了却没工单"）
    _claimed = 0
    _m49488_rows: list = []
    _m49488_round = _m49488_round_id(_now)
    for _e in _picked:
        _id = _dedup_key_of(_e)
        _route = str(_e.get("route") or "")
        _r = _pool.set_status(_id, _pool.STATUS_CLAIMED, root=root,
                              audit_dir_path=audit_dir_path, now=_now,
                              note="%s %s → %s" % (TRACE_TAG, _id, _route))
        if _r.get("changed"):
            _claimed += 1
            if _m49488_on:
                _m49488_route = _route
                if _m49488_route not in _by_route:
                    _m49488_route = _pool.classify_route(
                        _e.get("issue_type"), bool(_e.get("severity_invalid")))
                _m49488_rows.append({
                    "dedup_key": _id,
                    "round_id": _m49488_round,
                    "route": _m49488_route,
                    "severity": _e.get("severity"),
                    "pool_total": len(_entries),
                    "open_before": _open_before,
                    "ts": float(_now),
                    "first_seen_ts": _e.get("first_seen_ts"),
                    "source": "consume_pool",
                })
    _m49488_app = 0
    _m49488_dup = 0
    _m49488_fail = 0
    if _m49488_on and _m49488_rows:
        _m49488_path = os.path.join(
            _pool.audit_dir(root, audit_dir_path),
            "claim_ledger_%s.jsonl" % _pool.day_stamp(_now))
        try:
            _m49488_lr = _m49488_append_claim_ledger(_m49488_path, _m49488_rows)
        except Exception as _e_ledger:
            _module_logger.warning(
                "%s 认领台账写失败（已认领/池状态/行动队列保持）: %s",
                TRACE_TAG, _e_ledger)
            _m49488_lr = {"appended": 0, "duplicate": 0,
                          "failed": len(_m49488_rows)}
        _m49488_app = int(_m49488_lr.get("appended") or 0)
        _m49488_dup = int(_m49488_lr.get("duplicate") or 0)
        _m49488_fail = int(_m49488_lr.get("failed") or 0)

    for _t in _traces[:TRACE_PRINT_MAX]:
        _module_logger.info("%s", _t)
    if len(_traces) > TRACE_PRINT_MAX:
        _module_logger.info("%s 另有 %d 条未逐条打印", TRACE_TAG, len(_traces) - TRACE_PRINT_MAX)
    if _m49489_on:
        _m49489_counts = {"candidate_ready": 0, "missing_code": 0,
                          "calibration_blocked": 0}
        for _m49489_c in _cand:
            _m49489_k = candidate_kind_of(_m49489_c)
            if _m49489_k in _m49489_counts:
                _m49489_counts[_m49489_k] += 1
        _m49489_w = _writes.get("patch_candidates") or {}
        _m49489_app = int(_m49489_w.get("appended", 0) or 0)
        _m49489_skip = int(_m49489_w.get("skipped", 0) or 0)
        _m49489_upd = int(_m49489_w.get("updated", 0) or 0)
        _module_logger.info(
            "%s 本拍: 认领=%d/%d 补丁候选=%d 优化项=%d 清洗=%d 池总=%d open_before=%d"
            "｜候选分类: 可审批=%d 缺码=%d 校准拦=%d｜写盘: 新增=%d 已有=%d 更新=%d",
            TRACE_TAG, _claimed, len(_picked), _by_route[_pool.ROUTE_PATCH_POOL],
            _by_route[_pool.ROUTE_OPTIMIZE_LIST],
            _by_route[_pool.ROUTE_CLEANUP_QUEUE], len(_entries), _open_before,
            _m49489_counts["candidate_ready"], _m49489_counts["missing_code"],
            _m49489_counts["calibration_blocked"], _m49489_app, _m49489_skip,
            _m49489_upd)
    else:
        _module_logger.info(
            "%s 本拍: 认领=%d/%d 补丁候选=%d 优化项=%d 清洗=%d 池总=%d open_before=%d",
            TRACE_TAG, _claimed, len(_picked), _by_route[_pool.ROUTE_PATCH_POOL],
            _by_route[_pool.ROUTE_OPTIMIZE_LIST], _by_route[_pool.ROUTE_CLEANUP_QUEUE],
            len(_entries), _open_before)
    return _m49488_with_claim_stats(_m49482_with_rejudged(
        {"state": "ok", "consumed": len(_picked), "claimed": _claimed,
         "pool_total": len(_entries), "open_before": _open_before,
         "routes": _by_route,
         "appended": {_k: _v.get("appended", 0) for _k, _v in _writes.items()},
         "skipped": {_k: _v.get("skipped", 0) for _k, _v in _writes.items()},
         "traces": _traces}, _m49482_upd, _m49482_on),
        _m49488_on, _m49488_app, _m49488_dup, _m49488_fail)


def consume_heartbeat(project_root: str | None = None, now: float | None = None,
                      enable: bool | None = None,
                      pending_path: str | None = None) -> dict:
    """主循环节拍入口：异常一律吞掉并留痕（消费失败绝不能拖垮主循环）。

    ★350刀1：同一个节拍里跑完「消费」后紧接着「回灌」。
    为什么挂在这里而不另起一个调度器：消费与回灌看的是**同一个池的同一代次**，
    两条路各自算会得到两份口径（铁律160：分母须与被测对象同域）。
    回灌失败**不影响消费结果**；失败原因如实写在 `verify_feedback` 字段里。
    """
    try:
        _r = consume_pool(root=project_root, now=now, enable=enable,
                         pending_path=pending_path)
    except Exception as _e:
        silent_exc(_e, "audit_problem_pool_consumer.consume_heartbeat", level="warning")
        # ★367刀1④：异常拍也要带**与正常路径同结构**的视图。
        #   原实现直接 return {"state":"exception",...}，`m363_consume_view` 缺席
        #   ⇒ 主循环在异常拍看不到 consume_state/candidate_count/dispatch_selected
        #   ——「看不见」比「看见失败」更糟：读数是 None，与"还没跑过"同形。
        #   `exception` 是五态（ok/noop_pool_empty/unavailable/disabled/write_failed）
        #   之外的**第六态**：只作为视图取值，**不并入五态集合**。
        _m367_reason = "%s: %s" % (type(_e).__name__, _e)
        return {"state": "exception", "reason": _m367_reason,
                "m363_consume_view": {
                    # 四字段与正常路径（下方 _m363_view）**同字段集合**，便于同一行日志读
                    "consume_state": "exception",
                    "candidate_count": None,
                    "dispatch_selected": 0,
                    "verify_feedback_state": None,
                }}
    try:
        from nucleus.evolution import verify_feedback as _vf350
        _fb = _vf350.feedback_once(root=project_root, now=now)
        _r["verify_feedback"] = {"state": _fb.get("state"),
                                 "stats": _fb.get("stats"),
                                 "persisted": _fb.get("persisted"),
                                 "verdict_mtime": _fb.get("verdict_mtime")}
    except Exception as _fe:
        silent_exc(_fe, "audit_problem_pool_consumer.consume_heartbeat feedback",
                   level="warning")
        _r["verify_feedback"] = {"state": "exception",
                                 "reason": "%s: %s" % (type(_fe).__name__, _fe)}
    # ★356刀7：免费链用量可见化（只读日报汇总，不写盘、不动付费跳闸口径）
    try:
        from nucleus.llm import call_recorder as _cr356
        _fc356 = _cr356.free_chain_usage()
        _r["free_chain"] = {k: _fc356.get(k) for k in
                            ("date", "free_tokens", "paid_tokens",
                             "free_share", "models")}
    except Exception as _fce356:
        silent_exc(_fce356,
                   "audit_problem_pool_consumer.consume_heartbeat free_chain",
                   level="warning")
    # ★363刀A3：一行三字段（洞鉴建议2）。复盘时不用再人肉反推断点：
    #   consume_state＝五态；candidate_count＝可消费候选数（读不出来时是 **None 不是 0**）；
    #   dispatch_selected＝本拍实际认领数。只加字段与日志，不改任何返回语义。
    _m363_open = _r.get("open_before")
    _m363_view = {
        "consume_state": _r.get("state"),
        "candidate_count": (int(_m363_open)
                            if isinstance(_m363_open, int) else None),
        "dispatch_selected": int(_r.get("claimed") or 0),
        "verify_feedback_state": (_r.get("verify_feedback") or {}).get("state"),
    }
    _r["m363_consume_view"] = _m363_view
    _module_logger.info(
        "[363A3] consume_state=%s candidate_count=%s dispatch_selected=%s fb=%s",
        _m363_view["consume_state"], _m363_view["candidate_count"],
        _m363_view["dispatch_selected"], _m363_view["verify_feedback_state"])
    return _r
