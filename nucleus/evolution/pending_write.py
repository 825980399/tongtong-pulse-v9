# -*- coding: utf-8 -*-
"""★356刀11（洞鉴 DJ4-03）：`pending_patches.json` **唯一写口**。

洞鉴实测生产态有 **3 个写者 / 11 个写点**：
  · `PatchManager`（9 个写点，全部汇入 `_save_patch_list`）
  · `PatchAutoApprover.prune_pending`（裸 `open(...,'w')` 直写，非原子）
  · `patch_execution_dispatch`（TTL 回写，tmp+replace）
三者**没有共享锁**，读-改-写窗口可交错：

    A 读 [1,2] → B 读 [1,2] → A 写 [1,2,3] → B 写 [1,2,4]   ⇒ 条目 3 **无声丢失**

本模块把三条路收敛成一个入口 `write_pending()`：
  ① 进程内 `RLock` 串行（同进程多线程是真实形态：主线程+巡逻+审批+夜间 TTL）；
  ② 临时文件 + `os.replace` 原子替换（不留半截 JSON）；
  ③ **写后读回校验条数**（写进去的和读回来的一致才算成功）。

★**能力边界**：锁是**进程内**的。另一个 Python 进程直接写同一文件不在本锁范围
（那类写入应由 `nucleus/data/write_guard` 拦：普通脚本默认被拒）。跨进程文件锁
需要 msvcrt/fcntl 平台分叉，本批不做——生产只有曈曈一个进程写 pending。
"""
import json
import os
import threading
import time
from typing import Any

from nucleus._silent_except import silent_exc
from nucleus.logger import get_module_logger

_module_logger = get_module_logger("PendingWrite")

#: ★356刀11：唯一写口锁（RLock —— `write_pending` 可能被同线程嵌套调用）
PENDING_WRITE_LOCK = threading.RLock()

#: 相对路径（与 PatchManager / dispatch 各自拼的路径同源）
PENDING_REL = os.path.join("data", "patches", "pending_patches.json")

#: 判据：写后读回的条数必须与写入一致
_READBACK_RETRY = 1

#: ★403刀4：os.replace 重试（Windows 上多进程同时写同一文件常撞 WinError 5/32）
_REPLACE_RETRIES = 3
_REPLACE_RETRY_GAP_S = 0.1


def _replace_with_retry(tmp_path: str, target_path: str,
                        retries: int = _REPLACE_RETRIES,
                        gap_s: float = _REPLACE_RETRY_GAP_S) -> None:
    """原子替换带重试：Windows 读者持句柄时 `os.replace` 会抛 WinError 5/32。

    重试用完后仍失败 ⇒ 抛最后一次异常（由调用方决定是报错还是保留 tmp 供取证）。
    """
    _last = None
    for _i in range(max(1, int(retries))):
        try:
            os.replace(tmp_path, target_path)
            return
        except OSError as _e:
            _last = _e
            if _i < max(1, int(retries)) - 1:
                time.sleep(gap_s)
            else:
                # ★493.161 刀2 批1-D：pending 落盘替换重试用尽仍失败（有副作用）⇒ warning
                silent_exc(_e, where="pending_write::_replace_with_retry",
                           level="warning")
    if _last is not None:
        raise _last
    raise OSError("replace failed")


def _m336_origin_for(file_val: Any) -> str:
    """★493.336：测试件隔离——`tests/` 目标记 pytest，其余生成记 prod。"""
    _f = str(file_val or "").replace("\\", "/").lstrip("./")
    return "pytest" if _f.startswith("tests/") else "prod"


def _m336_tag_origin(payload: Any) -> None:
    _lst = payload if isinstance(payload, list) else (
        payload.get("patches") or payload.get("pending") if isinstance(payload, dict) else None)
    if not isinstance(_lst, list):
        return
    for _it in _lst:
        if isinstance(_it, dict) and (_it.get("origin") in (None, "", "unknown")):
            _it["origin"] = _m336_origin_for(_it.get("file"))


def pending_path(root: str | None = None) -> str:
    """pending 文件路径（`root` 仅供隔离注入；不传就是生产路径）。"""
    if root:
        return os.path.join(root, PENDING_REL)
    return os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
        PENDING_REL)


def _rows_of(payload: Any) -> int | None:
    """取 payload 的条目数：list 取 len；dict 取 patches/pending 列表。"""
    if isinstance(payload, list):
        return len(payload)
    if isinstance(payload, dict):
        for _k in ("patches", "pending", "items"):
            _v = payload.get(_k)
            if isinstance(_v, list):
                return len(_v)
        return None
    return None


def _m480_status_dist(payload: Any) -> dict:
    """★480 刀11：payload 里各 status 的条数（写盘日志用，**只读不改**）。

    为什么需要：同一件补丁两次「审批成功」而文件内容一字未变时，
    只凭 `rows=7 读回=7 ok=True` 分不清「修改没进列表」还是「被二次覆盖」。
    """
    _rows = None
    if isinstance(payload, list):
        _rows = payload
    elif isinstance(payload, dict):
        for _k in ("patches", "pending", "items"):
            if isinstance(payload.get(_k), list):
                _rows = payload[_k]
                break
    if not _rows:
        return {}
    _d: dict = {}
    for _it in _rows:
        if not isinstance(_it, dict):
            _d["<not-dict>"] = _d.get("<not-dict>", 0) + 1
            continue
        _k = str(_it.get("status") or "<none>")
        _d[_k] = _d.get(_k, 0) + 1
    return _d


def _m480_status_of_file(path: str) -> dict:
    """★480 刀12：直接读某个 JSON 文件的 status 分布（探针专用，只读）。"""
    try:
        with open(path, encoding="utf-8") as _f:
            return _m480_status_dist(json.load(_f))
    except (OSError, ValueError) as _e:
        silent_exc(_e, where="pending_write._m480_status_of_file", level="debug")
        return {"<unreadable>": 1}


# ★480 刀14：审批状态是**单调**的。全仓没有任何一处会把 approved_at 置空
#   （grep 过 None/del/pop 均无命中）⇒ 「盘上 approved、新 payload 里同一 id
#   却连 approved_at 都没有」只可能是审批前的旧快照，不可能是合法撤销。
_M480_APPROVAL_FIELDS = (
    "status", "approved_source", "approved_signer", "approved_at",
    "approved_judged_by", "approved_basis",
)


def _m480_monotonic_on() -> bool:
    """灰度开关：缺省开；显式 False ⇒ 逐字回到 480 刀14 之前。"""
    import sys as _sys
    _cfg = _sys.modules.get("config")
    if _cfg is None:
        return True
    return bool(getattr(_cfg, "ENABLE_M480_PENDING_MONOTONIC", True))


def _m480_rows_of(payload: Any) -> list:
    """兼容 pending 的两种容器形态（裸 list / dict 包装）。只读不改。"""
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for _k in ("patches", "pending", "items"):
            if isinstance(payload.get(_k), list):
                return payload[_k]
    return []


def _m480_inherit_approvals(payload: Any, path: str) -> int:
    """落盘前把盘上已生效的审批字段继承进 payload，防旧快照冲掉 approved。

    活体证据（11-09 13:09:59）：
        status_mem / status_tmp / status_disk **三处都是 approved:1**
        （status_disk 是 os.replace 之后读的最终路径）
        而外部进程读同一文件是 verified:6，sha256 与几小时前完全相同。
    ⇒ 写口返回之后，有人用「审批前的旧快照」整体写回。
    所有调用方（PatchManager / PatchAutoApprover / dispatch_ttl）都是
    「锁外读 → 整体写」，逐个改成 update_pending 风险大且不保证第三方；
    保护放在唯一写口才能覆盖全部路径。

    只继承这一种，避免拦掉合法撤销：
      · 盘上该 id 是 status=approved 且 approved_at 有值；
      · payload 里同一 id **没有 approved_at**。
    有意撤销应显式写新状态并保留 approved_at ⇒ 不匹配，不拦截。

    Returns: 被保护的条数（只用于留痕，绝不决定返回值）。
    """
    if not _m480_monotonic_on():
        return 0
    try:
        with open(path, encoding="utf-8") as _f:
            _disk = json.load(_f)
    except (OSError, ValueError) as _e:
        silent_exc(_e, where="pending_write._m480_inherit_approvals 读盘", level="debug")
        return 0
    _approved: dict = {}
    for _row in _m480_rows_of(_disk):
        if not isinstance(_row, dict):
            continue
        _pid = _row.get("patch_id") or _row.get("id")
        if _pid and _row.get("status") == "approved" and _row.get("approved_at"):
            _approved[str(_pid)] = _row
    if not _approved:
        return 0
    _n = 0
    for _row in _m480_rows_of(payload):
        if not isinstance(_row, dict):
            continue
        _pid = str(_row.get("patch_id") or _row.get("id") or "")
        _old = _approved.get(_pid)
        if _old is None or _row.get("approved_at"):
            continue
        for _k in _M480_APPROVAL_FIELDS:
            _v = _old.get(_k)
            if _k in _old:
                _row[_k] = dict(_v) if isinstance(_v, dict) else _v
        _n += 1
    if _n:
        _module_logger.info(
            "[480刀14] 状态单调保护：继承 %d 条已批准状态（旧快照回退被拦）", _n)
    return _n


def _rows_on_disk(path: str) -> int | None:
    try:
        with open(path, encoding="utf-8") as _f:
            return _rows_of(json.load(_f))
    except (OSError, ValueError) as _e:
        silent_exc(_e, "pending_write._rows_on_disk 读回", level="warning")
        return None


def _m406_annotate(payload: Any, writer: str, project_root: str | None = None) -> dict:
    """★406刀4：落 pending 前给每条补 `m406_risk` 并留痕（**失败绝不影响写盘**）。

    为什么挂在"唯一写口"而不是每个写者：pending 有 3 个写者 / 11 个写点，
    挂写者就要挂 11 次且必然漏；挂写口则"只要进 pending 就一定有标签"。

    Returns: `{"changed": int, "written": int}`（诊断用；异常时全 0）。
    """
    try:
        from nucleus.evolution.patch_risk_gate import annotate_rows, record_audit
        _rows = payload if isinstance(payload, list) else None
        if _rows is None and isinstance(payload, dict):
            for _k in ("patches", "pending", "items"):
                if isinstance(payload.get(_k), list):
                    _rows = payload[_k]
                    break
        if not _rows:
            return {"changed": 0, "written": 0}
        _a = annotate_rows(_rows)
        _r = record_audit(_rows, project_root=project_root, writer=writer)
        return {"changed": int(_a.get("changed") or 0),
                "written": int(_r.get("written") or 0)}
    except Exception as e:
        silent_exc(e, where="pending_write._m406_annotate", level="debug")
        return {"changed": 0, "written": 0}


def write_pending(payload: Any, *, path: str | None = None,
                  root: str | None = None, writer: str = "",
                  verify_rows: bool = True) -> dict:
    """把 `payload` 写进 pending_patches.json（**唯一写口**）。

    Args:
        payload: list 或带 `patches`/`pending` 列表的 dict。
        path: 显式目标路径（隔离验证用）；不传按 `root` 或生产路径。
        root: 项目根（隔离注入）。
        writer: 写者名（留痕用，必填才有意义）。
        verify_rows: 是否做写后读回条数校验（默认 True）。

    Returns:
        `{"ok": bool, "rows": int|None, "writer": str, "why": str, "path": str}`
        失败**不抛**（写盘失败不得反过来打断调用方主流程），由调用方按需处理。
    """
    _p = path or pending_path(root)
    # ★406刀4：**落 pending 时**打风险标签（low/medium/high + 三条件）并留痕。
    #   放在写盘之前 ⇒ 落盘的那份 JSON 里就已经带 `m406_risk`，不需要等下一拍补。
    _m406_root = root or (os.path.dirname(os.path.dirname(os.path.dirname(_p)))
                          if path else None)
    _m406 = _m406_annotate(payload, writer, _m406_root)
    _rows = _rows_of(payload)
    _t0 = time.time()
    with PENDING_WRITE_LOCK:
        # ★480 刀14：落盘前继承盘上已批准的审批字段（详见函数注释）。
        #   放在锁内 ⇒ 读盘与 os.replace 之间不会被别的写者插进来。
        _m480_inherited = _m480_inherit_approvals(payload, _p)
        _m336_tag_origin(payload)   # ★493.336：所有写者统一补 origin
        _tmp = None
        _m480_tmp_status: dict = {}
        try:
            _dir = os.path.dirname(_p) or "."
            if not os.path.isdir(_dir):
                os.makedirs(_dir, exist_ok=True)
            _tmp = "%s.m356.%d.tmp" % (_p, os.getpid())
            with open(_tmp, "w", encoding="utf-8") as _f:
                json.dump(payload, _f, ensure_ascii=False, indent=1)
                _f.flush()
                os.fsync(_f.fileno())
            # ★480 刀12：**replace 之前**先读回 tmp —— 这是「dump 时对象是什么」
            #   的唯一直接证据（dump 与日志统计之间可能被别的线程改过）。
            _m480_tmp_status = _m480_status_of_file(_tmp)
            _replace_with_retry(_tmp, _p)   # ★403刀4：3 次重试，间隔 100ms
            _tmp = None
        except (OSError, TypeError, ValueError) as _e:
            silent_exc(_e, where="pending_write.write_pending[%s]" % (writer or "?"),
                       level="warning")
            _module_logger.warning(
                "[356单写者] 写失败 writer=%s path=%s why=%s: %s",
                writer or "?", _p, type(_e).__name__, _e)
            if _tmp and os.path.exists(_tmp):
                try:
                    os.unlink(_tmp)
                except OSError as _ue:
                    silent_exc(_ue, "pending_write.write_pending 清理", level="debug")
            return {"ok": False, "rows": _rows, "writer": writer,
                    "why": "%s: %s" % (type(_e).__name__, _e), "path": _p}

        _back = _rows_on_disk(_p) if verify_rows else _rows
        _ok = (not verify_rows) or (_back == _rows)
        if not _ok:
            # ★读回不一致 = 写进去的和落盘的不是一回事（多写者/外部改动）。
            #   不重试覆盖（可能覆盖别人的正确写入），只如实告警并把读数交回调用方。
            _module_logger.warning(
                "[356单写者] 读回不一致 writer=%s 写入=%s 读回=%s path=%s",
                writer or "?", _rows, _back, _p)
        # ★480 刀11：补 `status=` 与 `path=` —— 这是区分「没改」与「被覆盖」的
        #   唯一判据（活体 11-09：两次审批成功而文件 sha256 一字未变）。
        _module_logger.info(
            "[356单写者] writer=%s rows=%s 读回=%s ok=%s inherited=%s "
            "status_mem=%s status_tmp=%s status_disk=%s path=%s 耗时=%.1fms",
            writer or "?", _rows, _back, _ok, _m480_inherited,
            _m480_status_dist(payload) or "-",
            _m480_tmp_status or "-", _m480_status_of_file(_p) or "-",
            _p, (time.time() - _t0) * 1000.0)
    return {"ok": bool(_ok), "rows": _back, "writer": writer,
            "why": "" if _ok else "readback_mismatch", "path": _p}


def update_pending(mutator, *, path: str | None = None, root: str | None = None,
                   writer: str = "") -> dict:
    """★356刀11：**读-改-写全在锁内**的入口（真正的 RMW 原子性）。

    为什么单有 write_pending 不够：它只串行「写」，若调用方**在锁外读**，
    仍然是经典的 lost update：
        A 读[1,2] → B 读[1,2] → A 写[1,2,3] → B 写[1,2,4]  ⇒ 3 丢失
    本函数把「读 → 交给 mutator 改 → 写 → 读回」整段放进同一把 RLock。

    Args:
        mutator: fn(payload) -> payload（原地改或返回新对象都可；返回 None 视为原地改）。
        path/root/writer: 同 write_pending。

    Returns:
        write_pending 的返回体 + before（改前条数）。
    """
    _p = path or pending_path(root)
    with PENDING_WRITE_LOCK:
        _before = None
        _payload = None
        try:
            with open(_p, encoding="utf-8") as _f:
                _payload = json.load(_f)
            _before = _rows_of(_payload)
        except FileNotFoundError as _fnf356:
            # 首写时文件还不存在是**预期**路径，但仍要留痕（铁律176：纯赋值也是静默）
            silent_exc(_fnf356, where="pending_write.update_pending[%s] 首写" % (writer or "?"),
                       level="debug")
            _payload = []
        except (OSError, ValueError) as _e:
            silent_exc(_e, where="pending_write.update_pending[%s] 读" % (writer or "?"),
                       level="warning")
            return {"ok": False, "rows": None, "writer": writer,
                    "why": "read_failed", "path": _p, "before": None}
        _new = mutator(_payload)
        if _new is not None:
            _payload = _new
        _r = write_pending(_payload, path=_p, writer=writer)
        _r["before"] = _before
        return _r


def flush_if_changed(payload: Any, before: Any, *, path: str | None = None,
                     root: str | None = None, writer: str = "") -> dict:
    """★481 刀18：只在内容真的变了才写 pending（零变更不碰盘）。

    背景：`SafeEvolutionExecutor.verify_submitted_patches` 在锁外读一份
    pending 旧快照，末尾「保存更新后的补丁队列」时无条件整体写回。活体
    11-09 两次复现（13:09:59 / 14:42:18）：审批桥刚把某条改成 approved
    并落盘，紧接着这个 `_total=0` 的空轮就把旧快照写回去 ⇒ approved 凭空
    消失，日额度被同一件补丁反复空耗。

    为什么挂在写口模块：调用方是「锁外读 → 整体写」的典型 lost update，
    「有没有变」只有拿读入时的原样副本比才知道；把判据收在唯一写口旁，
    后续任何写者都能复用，不必各自造一套计数变量（那种判据在旧代码上
    也能成立，铁律35）。

    Returns: `write_pending` 的返回体 + `written`（是否真的写了盘）；
             零变更时 `ok=True / written=False / why="unchanged"`，
             **不抛、不写盘**，调用方按 written 决定是否留痕。
    """
    if payload == before:
        return {"ok": True, "written": False, "why": "unchanged",
                "rows": _rows_of(payload), "writer": writer,
                "path": path or pending_path(root)}
    _r = write_pending(payload, path=path, root=root, writer=writer)
    _r["written"] = True
    return _r


def write_stats() -> dict:
    """写口自检（供测试/诊断）：锁是否被占、路径是什么。"""
    return {
        "schema": "pending_write/356.v1",
        "rel": PENDING_REL.replace(os.sep, "/"),
        "path": pending_path(),
        "locked": PENDING_WRITE_LOCK._is_owned(),   # noqa: SLF001 —— 只读诊断
        "retry": _READBACK_RETRY,
    }
