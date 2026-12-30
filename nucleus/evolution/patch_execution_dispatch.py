# -*- coding: utf-8 -*-
"""第295批刀2/刀3：行动面通电——派单路径 + 执行结果回写。

刀2：从 patch_history 取 status=runtime_verified 且 risk=低 的补丁（13 条先例），
     按风险排序（低风险优先），单批上限 1 条，路由 motor.execute（PulseCodeSandbox）执行。
刀3：执行后回写 patch_history 的 runtime_verified（成功 True / 失败 False + 原因）。

边界（任务书明令）：
  * 首批只路由 runtime_verified 类低风险补丁（13 条先例）；
  * 单批上限 1 条；
  * 黑名单硬约束 = PulseCodeSandbox 自带的 DANGEROUS_KEYWORDS 安全检查（派单不绕过）；
  * 这是「执行验证」不是「放权自改」——只在沙箱子进程里 exec，绝不 apply 到源码。

挂载：register_with_daily_schedule 注册为 DailyScheduler 每日钩子（每日派单 1 条）。
framework 经 set_dispatch_framework 注入（main.py 装配后调用）。
"""
from __future__ import annotations
from nucleus.pathkey import norm_file

import ast
import hashlib
import json
import os
import tempfile
import time
from typing import Any

from nucleus._silent_except import silent_exc
from nucleus.const import MotorEvent
from nucleus.drop_tracker import note_drop
from nucleus.logger import get_module_logger
from nucleus.proc_gen import proc_gen_str as _m335_pg

_module_logger = get_module_logger("PatchExecutionDispatch")


def _m343_o3_stable_id(file_norm, method: str,
                       issue_type: str = "dead_code_candidate",
                       marker: str = "") -> str:
    """★343刀1③：O3 条目 id = **纯稳定指纹**（无时间戳、无内置 hash）。

    为什么必须换：
      · 旧 id 前缀是 `int(now)` ⇒ 每次入池换一个 id，approve 落的
        `status/o3_auto_dispatch_ready` 挂在旧 id 上，重入池后"审批态丢失"
        （烛微342 挂账43：approve 过 `o3_1792638584_57885429`、
        池内 `o3_1792645834_57885429` = 同题不同 id）。
      · 旧后缀用 `hash("file::method")` —— **CPython str hash 随机化**
        （PYTHONHASHSEED）⇒ 跨进程/重启后同一文件同一方法也可能换 id。
        用 sha1 才是确定性的（可复算、可跨进程对账）。
    口径：`file` 归一为 `/` 分隔、去前导 `./`（避免同一文件两种写法两个 id）。
    """
    _f = str(file_norm or "").replace("\\", "/").lstrip("./")
    _k = "{}::{}::{}::{}".format(_f, str(method or ""), str(issue_type or ""),
                            str(marker or ""))
    return "o3_" + hashlib.sha1(_k.encode("utf-8")).hexdigest()[:16]

# ===== ★317批刀0：派单节拍可配（G-1）=====
# 背景：决定/动手此前只在「每日 03:00 一拍」，任何并行/裁判都看不见效果。
# 设计：保留日频为默认（86400s），配置调小即得更密档位；**安全闸不动**
#       （ParamPatchManager._HARD_CAP=1、select_for_auto_triage 的 max_blast_radius=1）。
_DISPATCH_INTERVAL_DEFAULT_SEC = 86400.0
_last_dispatch_ts: float | None = None

#: ★442刀1：O3 开闸结论的**独立**节拍时间戳。
#   为什么必须独立：`PATCH_DISPATCH_INTERVAL_SEC=3600` + 框架频繁重启 ⇒
#   `dispatch_on_tick` 永远停在首次 `armed`，第二拍永不发生
#   ⇒ `_m335_o3_consume()` 一次都没跑过 ⇒ 5.6 万行日志里 `[340判死]` 0 条
#   ⇒ streak 永远推不动（它需要**连续 3 个不同 tick** 全绿）。
_last_o3_gate_ts: float | None = None


def _o3_gate_interval_sec() -> float:
    """O3 开闸结论的评估间隔（缺省 300s，下限 60s）。

    只跑 `o3_open_gate_report()` 的**只读判定** + 入池，不派单、不花钱。
    """
    _iv = 300.0
    try:
        import config as _cfg
        _v = getattr(_cfg, "PATCH_O3_GATE_INTERVAL_SEC", 300.0)
        if _v is not None:
            _iv = float(_v)
    except Exception as _e:
        silent_exc(_e, where="patch_execution_dispatch._o3_gate_interval_sec", level="debug")
    return max(60.0, _iv)


def _dispatch_interval_sec() -> float:
    """读派单最小间隔（秒）；缺失/非法回退日频，下限 60s 防每轮询重入。"""
    _iv = _DISPATCH_INTERVAL_DEFAULT_SEC
    try:
        import config as _cfg
        _v = getattr(_cfg, "PATCH_DISPATCH_INTERVAL_SEC", _DISPATCH_INTERVAL_DEFAULT_SEC)
        if _v is not None:
            _iv = float(_v)
    except Exception as _e:
        silent_exc(_e, where="patch_execution_dispatch._dispatch_interval_sec", level="debug")
    return max(60.0, _iv)


def get_last_dispatch_ts() -> float | None:
    """返回上次派单时间戳（测试/观测用；纯读）。"""
    return _last_dispatch_ts


def reset_last_dispatch_ts(value: float | None = None) -> None:
    """★测试/压测专用：重置派单计时基线（不改任何安全闸，仅时间戳）。"""
    global _last_dispatch_ts
    _last_dispatch_ts = value



# ===== ★335批刀1（334挂账⑦ · 本批核心）：O3 开闸**执行面消费链** =====
# 背景：三方（路灯 grep / 洞鉴 submitted=0 / 千问办公）一致确认 `official_verdict`
#   全库**零消费者** —— OPEN 只改报表结论，不改任何执行行为。334 实测段2 入池=0、
#   段4 派单 executed=0，压测圈"能跑不能过"。
# 本段装第一条真实消费链（**只消费结论，不动判据**）：
#
#   分诊节拍 → o3_open_gate_report → OPEN? → 节流(≤1条/天) → 候选 → pending_patches
#
# 三条边界（写在此处，防止后人当"性能优化"改掉）：
#   ① **不动判据**：判定树 7 步、N 线、抽验线一个数不改，本段只读 `official_verdict`；
#   ② **入池 ≠ 放行**：条目固定 `risk_level="高"` ＋ `trust_score=0` ＋
#      `requires_confirmation=True` ＋ `status="pending"` ⇒ 即使落进
#      `save_pending_patch` 的自动审批语义里也拿不到 auto_approved（死代码删除
#      必须人确认，这条不给配置开口子）；
#   ③ **路径双可注入**（`project_root`/`pending_path`）：隔离验证不得写生产
#      `pending_patches.json`（330/331 已两次踩坑，铁律158）。
_M335_O3_PENDING_REL = os.path.join("data", "patches", "pending_patches.json")
_M335_O3_LAST: dict = {}


def _m335_pending_path(project_root: str | None = None,
                       pending_path: str | None = None) -> str:
    """pending_patches 路径（`pending_path` 仅供隔离验证注入）。"""
    if pending_path:
        return pending_path
    if project_root:
        return os.path.join(project_root, _M335_O3_PENDING_REL)
    _root = os.path.dirname(os.path.dirname(
        os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(_root, _M335_O3_PENDING_REL)


def _m335_atomic_write_json(path: str, obj: Any) -> None:
    """原子写（同目录临时文件 + os.replace）：半个 JSON 比不写更糟。"""
    _dir = os.path.dirname(os.path.abspath(path)) or "."
    if not os.path.isdir(_dir):
        os.makedirs(_dir, exist_ok=True)
    _tmp = path + ".tmp335"
    with open(_tmp, "w", encoding="utf-8") as _f:
        json.dump(obj, _f, ensure_ascii=False, indent=2)
    os.replace(_tmp, path)


def _m335_read_pending(path: str) -> tuple[list, str]:
    """读待修池；返回 (条目列表, 容器形态)。缺失/损坏 ⇒ ([], "missing"|"bad")。

    形态必须记住：生产文件是 **list**，历史版本是 `{"patches": [...]}` ——
    写回时按原形态，不擅自改结构（改了会让别的读方全部读空）。
    """
    if not os.path.isfile(path):
        return [], "missing"
    try:
        with open(path, encoding="utf-8") as _f:
            _d = json.load(_f)
    except (OSError, ValueError) as _e:
        silent_exc(_e, where="PatchExecutionDispatch._m335_read_pending",
                   level="warning")
        _module_logger.warning("[335刀1][O3消费] 待修池不可读 %s：%s: %s"
                               "（本轮不写，避免覆盖别人的账）",
                               path, type(_e).__name__, _e)
        return [], "bad"
    if isinstance(_d, list):
        return [x for x in _d if isinstance(x, dict)], "list"
    if isinstance(_d, dict):
        for _k in ("patches", "pending", "history"):
            if isinstance(_d.get(_k), list):
                return [x for x in _d[_k] if isinstance(x, dict)], "dict:" + _k
        return [], "dict:empty"
    return [], "bad"


def _m365_o3_review_items(cand: dict, gate_report: dict | None) -> dict:
    """★365刀A1：O3 入池四件套的另三件（`evidence_tier` 由候选直接带）。

    背景：专用口 `PatchManager._M339_REVIEW_ITEMS` 只认**条目字段**，而入池构造过去
    只落 `evidence_tier` ⇒ 人工即使想批也批不动（缺三项 fail-closed）。本函数只补
    **字段透传**，不改任何门槛。

    口径（不新造判据）：
      * ``probe_out_of_graph``：`_m330_classify_hard_tier` 产出的 `probe_hits` 归一为
        四类计数（`string_ref`/`protocol_name`/`test_ref`/`attr_bound`）；probe 命中
        只用于**降级**，这里仅记录，不据此判活/判死。
      * ``misjudge_sample``：开闸抽验样本行（`gate_report["sample"]["rows"]`）**命中本条
        目**才给 `["file:line"]`；没抽到 ⇒ ``None``（不编造、不填默认值）。
      * ``god_file``：`PatchManager._m94_is_god_file(file)` 静态复算；**取不到 ⇒ None**
        （不替人工判「不是上帝文件」；None 由调用方 fail-closed 处理）。

    Returns:
        ``{"probe_out_of_graph": dict, "misjudge_sample": list|None, "god_file": bool|None}``
    """
    _f = str((cand or {}).get("file") or "").replace("\\", "/")
    _m = str((cand or {}).get("method") or "")
    # ① probe_hits → 四类计数（与 _m330 同源：同一个 kinds 常量、同一个字段）
    _kinds = ("string_ref", "protocol_name", "test_ref", "attr_bound")
    try:
        import nucleus.self_inspector as _si365
        _kinds = tuple(getattr(_si365, "_O3_PROBE_KINDS", _kinds) or _kinds)
    except Exception as _e365:
        silent_exc(_e365, where="patch_execution_dispatch::_m365_o3_review_items kinds",
                   level="warning")
    _hits = (cand or {}).get("probe_hits")
    _hits = _hits if isinstance(_hits, list) else []
    _pog = {k: 0 for k in _kinds}
    for _h in _hits:
        _k = str(_h or "")
        if _k in _pog:
            _pog[_k] = int(_pog[_k]) + 1
    # ② 抽验样本行：只有真被抽到才落（gate_report.sample.rows）
    _sample = None
    _rows = (((gate_report or {}).get("sample") or {}).get("rows") or [])
    for _r in _rows:
        if not isinstance(_r, dict):
            continue
        if (str(_r.get("file") or "").replace("\\", "/") == _f
                and str(_r.get("method") or "") == _m):
            _sample = ["{}:{}".format(_f, _r.get("line"))]
            break
    # ③ 上帝文件静态复算（只加严；取不到不填 False）
    _god = None
    try:
        from nucleus.reasoning.PatchManager import PatchManager as _PM365
        _god = bool(_PM365._m94_is_god_file(_f))
    except Exception as _e365b:
        silent_exc(_e365b, where="patch_execution_dispatch::_m365_o3_review_items god_file",
                   level="warning")
        _god = None
    return {"probe_out_of_graph": _pog, "misjudge_sample": _sample,
            "god_file": _god}


def _m473_terminal_statuses() -> tuple:
    """★473刀19：人工终态集合 —— **以 `patch_dedup.TERMINAL_STATUSES` 为唯一源**。

    为什么不在这里另立一套：终态的定义散成两份必然漂移（新增一种终态时漏改一处，
    就会把"已裁决"误判成"在办"）。单测 `test_04` 钉住两者**逐字相同**。

    导入失败 ⇒ 用本地兜底：宁可少判一次"已裁决"（退化成旧文案），
    也绝不能把"在办"误判成"已裁决"。
    """
    try:
        from nucleus.evolution.patch_dedup import TERMINAL_STATUSES as _ts
        return tuple(_ts)
    except Exception as _e:
        silent_exc(_e, where="patch_execution_dispatch::_m473_terminal_statuses",
                   level="debug")
        return ("wont_fix", "wontfix", "cancelled", "revoked",
                "rejected", "rolled_back")


def _m335_o3_consume(now: float | None = None, project_root: str | None = None,
                     pending_path: str | None = None,
                     gate_report: dict | None = None) -> dict:
    """★335批刀1：把开闸结论接到「入池」这一步（**唯一消费入口**）。

    五态返回（**每一态都留痕，不静默**）：
      ``intake``       —— 入池 1 条（带 `o3_marker`）
      ``deferred``     —— 闸门非 OPEN ⇒ 候选**不入池**
      ``intake_full``  —— 当日已达 `_O3_INTAKE_MAX_PER_DAY` ⇒ 顺延
      ``no_candidate`` —— 闸门开着但候选为空 ⇒ 空转（**不伪造入池**）
      ``unavailable``  —— 判定树取不到 ⇒ 不可判（不填 0）
    """
    _now = float(time.time() if now is None else now)
    try:
        import nucleus.self_inspector as _si
    except Exception as _e:
        silent_exc(_e, where="PatchExecutionDispatch._m335_o3_consume import",
                   level="warning")
        return {"status": "unavailable", "reason": "self_inspector 不可导入"}

    # ── ① 闸门结论（**只读**，不改判据） ──
    if gate_report is None:
        # ★444刀1：先确保判死池新鲜 —— streak 只在 `as_of` 变化时 +1，
        #   而 `as_of` 只有 `_detect_dead_code()` 跑完才更新（单次 ~25s）。
        #   没有这一拍，重启后要等自检视的数小时轮次才能攒够 3 轮，O3 永远开不了闸。
        #   刷新走**后台线程**（25s 不能塞进 5 分钟节拍里同步跑），本轮仍用现有池。
        try:
            _rf444 = _si.refresh_dead_code_review_async()
            if isinstance(_rf444, dict) and _rf444.get("status") in ("started", "start_failed"):
                _module_logger.info(
                    "[444刀1][判死池] 后台刷新 %s（age=%s） proc_gen=%s",
                    _rf444.get("status"), _rf444.get("age_sec"), _m335_pg())
        except Exception as _rf_e:
            silent_exc(_rf_e, where="PatchExecutionDispatch._m335_o3_consume 444刀1 刷新",
                       level="debug")
        try:
            # ★337批刀2：补传重启时刻——否则「重启后新图」判据恒不可判 ⇒ 开闸永不可能 OPEN
            gate_report = _si.o3_open_gate_report(
                project_root=project_root,
                min_graph_mtime=_m337_boot_time())
        except Exception as _e:
            silent_exc(_e, where="PatchExecutionDispatch._m335_o3_consume gate",
                       level="warning")
            _module_logger.warning(
                "[335刀1][O3消费] 判定树不可用（%s: %s）⇒ 本轮不入池（不填 0）"
                " proc_gen=%s", type(_e).__name__, _e, _m335_pg())
            return {"status": "unavailable", "reason": "判定树异常"}
    _verdict = str((gate_report or {}).get("official_verdict") or "UNAVAILABLE")
    _reason = str((gate_report or {}).get("official_reason") or "")

    # ── ② 闸门关着 ⇒ 候选不入池（**不静默**） ──
    if _verdict != "OPEN":
        _sel0 = _si._m335_o3_intake_candidates(limit=1)
        _module_logger.info(
            "[335刀1][O3消费] gate=%s 顺延：候选 %d 条**不入池**（%s） proc_gen=%s",
            _verdict, len(_sel0.get("candidates") or []), _reason[:160], _m335_pg())
        return {"status": "deferred", "gate": _verdict,
                "candidates": len(_sel0.get("candidates") or []),
                "reason": _reason}

    # ── ③ 节流：当日入池已达上限 ⇒ intake_full ──
    _rate = {}
    try:
        _rate = _si._m333_intake_rate(project_root or None, now=_now) or {}
    except Exception as _e:
        silent_exc(_e, where="PatchExecutionDispatch._m335_o3_consume rate",
                   level="warning")
        _module_logger.warning("[335刀1][O3消费] 入池速率不可算（%s: %s）"
                               "⇒ 按保守顺延处理（不猜 0）",
                               type(_e).__name__, _e)
        return {"status": "intake_full", "gate": _verdict,
                "reason": "入池速率不可算 ⇒ 保守顺延"}
    _cnt = _rate.get("count")
    _limit = int(_rate.get("limit") or 1)
    if _cnt is None:
        _module_logger.warning(
            "[335刀1][O3消费] 入池速率不可算（%s）⇒ 保守顺延（不填 0）",
            _rate.get("reason"))
        return {"status": "intake_full", "gate": _verdict,
                "reason": "入池速率不可算"}
    if int(_cnt) >= _limit:
        _module_logger.info(
            "[335刀1][O3消费] intake_full 顺延：今日已入池 %d 条 ≥ 限额 %d"
            "（限额未放宽） proc_gen=%s", int(_cnt), _limit, _m335_pg())
        return {"status": "intake_full", "gate": _verdict,
                "intake_count": int(_cnt), "limit": _limit}

    # ── ④ 候选（闸门开着才筛） ──
    _sel = _si._m335_o3_intake_candidates(limit=max(1, _limit - int(_cnt)))
    _cands = list(_sel.get("candidates") or [])
    if not _cands:
        _module_logger.info(
            "[335刀1][O3消费] 无候选 ⇒ 空转（%s）｜**不伪造入池** proc_gen=%s",
            _sel.get("reason"), _m335_pg())
        return {"status": "no_candidate", "gate": _verdict,
                "pool": _sel.get("pool"), "pool_strict": _sel.get("pool_strict"),
                "reason": _sel.get("reason")}

    # ── ⑤ 入池（1 条） ──
    _c = _cands[0]
    # ★339刀3：**入池口白名单复核**——候选侧已过一道，但入池是"生产池"的
    #   最后一道门；双保险不是冗余，是"测试夹具进生产池"这类事已经发生过。
    #   拦截也**留痕**（不是静默丢弃）。
    try:
        _ok_wl = _si._m339_intake_whitelisted(_c.get("file"))
    except Exception as _wle:
        silent_exc(_wle, where="PatchExecutionDispatch._m335_o3_consume whitelist",
                   level="warning")
        _module_logger.warning(
            "[339域] 白名单判定不可用（%s: %s）⇒ 本轮不入池（fail-closed）",
            type(_wle).__name__, _wle)
        _ok_wl = False
    if not _ok_wl:
        _module_logger.info(
            "[339域] 入池口拦截：%s::%s 不在业务白名单 ⇒ 本轮不入池",
            _c.get("file"), _c.get("method"))
        return {"status": "no_candidate", "gate": _verdict,
                "reason": "入池口白名单拦截",
                "blocked_file": _c.get("file"), "blocked_at": "whitelist"}
    # ★365刀A1：`god_file` 入池即静态复算 —— True 不入池（只加严）；取不到（None）
    #   同样不入池（fail-closed：不替人工判"不是上帝文件"）。
    _rv365 = _m365_o3_review_items(_c, gate_report)
    if _rv365.get("god_file") is None:
        _module_logger.warning(
            "[365刀A1][O3消费] god_file 不可判定（%s::%s）⇒ 本轮不入池（fail-closed）"
            " proc_gen=%s", _c.get("file"), _c.get("method"), _m335_pg())
        return {"status": "unavailable", "gate": _verdict,
                "reason": "god_file 不可判定", "blocked_at": "god_file_unknown"}
    if _rv365.get("god_file") is True:
        _module_logger.info(
            "[365刀A1][O3消费] 目标为上帝文件（%s::%s）⇒ 不入池（只加严不放松）"
            " proc_gen=%s", _c.get("file"), _c.get("method"), _m335_pg())
        return {"status": "no_candidate", "gate": _verdict,
                "reason": "上帝文件 ⇒ 不入池", "blocked_at": "god_file",
                "blocked_file": _c.get("file")}
    # ★343刀1③：稳定指纹 id（改前 = `o3_<now>_<hash8>`，时间戳+随机化 hash 双不稳）
    _id = _m343_o3_stable_id(_c.get("file"), _c.get("method"),
                             "dead_code_candidate", _si._M335_O3_MARKER)
    # ★365刀A3：入池即算池侧判重键（口径唯一来源 `audit_problem_pool.make_dedup_key`）；
    #   取不到 ⇒ None 并留痕，不本地抄一份 sha1 公式（抄第二份就是下一个"键双错位"）。
    _dk365 = None
    try:
        from nucleus import audit_problem_pool as _app365
        _dk365 = _app365.make_dedup_key(_c.get("file"), _c.get("method"), "dead_code")
    except Exception as _e365k:
        silent_exc(_e365k, where="patch_execution_dispatch::_m335_o3_consume dedup_key",
                   level="warning")
        _module_logger.warning(
            "[365刀A3][O3消费] dedup_key 不可算（%s）⇒ 条目带键为空，闭环回写将 unmap",
            type(_e365k).__name__)
    _entry = {
        "id": _id,
        "file": _c.get("file"), "method": _c.get("method"),
        "line": _c.get("line"),
        "issue_type": "dead_code_candidate",
        "description": ("O3 开闸入池：方法 {} 图内三层无入边且图外无证据"
                        "（hard_strict）⇒ 待人工确认是否删除".format(_c.get("method"))),
        # ★入池标记（334挂账⑦ 要把它从"从未出现"变成"可数事实"）
        "o3_marker": _si._M335_O3_MARKER,
        "o3_dead_code": True,
        "o3_rule": _si._M335_O3_RULE,
        "evidence_tier": _c.get("evidence_tier"),
        # ★365刀A1：专用口四件套透传（缺一项人工批不动）——只落字段，门槛一字不改
        "probe_out_of_graph": _rv365["probe_out_of_graph"],
        "misjudge_sample": _rv365["misjudge_sample"],
        "god_file": _rv365["god_file"],
        "gate_verdict": _verdict,
        "gate_reason": _reason[:300],
        "intake_reason": "o3_open_gate_consumer",
        "source": "o3_open_gate", "source_process": "live",
        # ★安全位：死代码删除必须人确认 —— 高风险管理、信任 0 分，
        #   任何自动审批通道（risk<=2 ＆ trust>=60）都不会碰它。
        "risk_level": "高", "trust_score": 0, "status": "pending",
        "requires_confirmation": True,
        "created_at": _now, "generated_at": _now, "saved_at": _now,
        # ★343刀1③：入池时刻单独留字段（不再混进 id），供"何时入池"可追溯
        "o3_intake_ts": int(_now), "id_scheme": "343.stable.sha1",
        # ★365刀A3：闭环键互填——池条目过去两键皆空，应用成功回写池时找不到条目
        #   （`_m356_close_loop_fixed` 键空即静默返回）。`dedup_key` 用**池侧标准类型**
        #   `dead_code`（不是 O3 侧 `dead_code_candidate`）计算，否则与池键错位
        #   （356 刀2「键双错位」同型陷阱）。
        "dedup_key": _dk365, "patch_id": _id,
    }
    _path = _m335_pending_path(project_root, pending_path)
    _rows, _shape = _m335_read_pending(_path)
    if _shape == "bad" or _shape == "dict:empty":
        return {"status": "unavailable", "gate": _verdict,
                "reason": "待修池结构不可判定 ⇒ 本轮不写（不覆盖他方账）"}
    # ★473刀19：同题判据原来只按 (file, method) 匹配、**完全不看 status** ⇒
    #   一条已被人裁决 `wont_fix` 的死条会把同题通道永久堵住，而日志写
    #   「已存在同题候选」暗示"有人在办"，与实际（"人已裁决不修"）完全相反。
    #   现按 status 分档：终态 ⇒ 明说"已被裁决"并带上裁决原因；
    #   非终态 ⇒ 连 status 一起打（verified 与 pending 也是两回事）。
    #   ★行为不变：两种情况都**不重复入池** —— 尊重人工裁决，也不重复打扰。
    _dup = [x for x in _rows
            if isinstance(x, dict)
            and norm_file(x.get("file")) == norm_file(_entry["file"])
            and str(x.get("method") or "") == str(_entry["method"])]
    if _dup:
        _d0 = _dup[0]
        _d0_id = _d0.get("id")
        _d0_st = str(_d0.get("status") or "").strip().lower()
        if _d0_st in _m473_terminal_statuses():
            _d0_why = str(_d0.get("wont_fix_reason")
                          or _d0.get("decision_reason") or "")
            _d0_by = str(_d0.get("wont_fix_by") or "")
            _module_logger.info(
                "[335刀1][O3消费] 同题已被裁决为 %s%s ⇒ 不重复入池"
                "（id=%s｜裁决原因：%.120s）",
                _d0_st, ("（" + _d0_by + "）") if _d0_by else "",
                _d0_id, _d0_why or "无记录")
            return {"status": "no_candidate", "gate": _verdict,
                    "reason": "同题已被裁决为 " + _d0_st,
                    "existing_id": _d0_id, "existing_status": _d0_st}
        _module_logger.info(
            "[335刀1][O3消费] 已存在同题候选（id=%s status=%s）⇒ 不重复入池",
            _d0_id, _d0_st or "?")
        return {"status": "no_candidate", "gate": _verdict,
                "reason": "同题已在池", "existing_id": _d0_id,
                "existing_status": _d0_st}
    _rows.append(_entry)
    if _shape == "list" or _shape == "missing" or _shape == "dict:empty":
        _payload: Any = _rows
    elif _shape.startswith("dict:"):
        _key = _shape.split(":", 1)[1]
        _payload = {_key: _rows}
    else:
        _payload = _rows
    try:
        _m335_atomic_write_json(_path, _payload)
    except OSError as _e:
        silent_exc(_e, where="PatchExecutionDispatch._m335_o3_consume write",
                   level="warning")
        _module_logger.warning("[335刀1][O3消费] 入池写盘失败 %s：%s: %s",
                               _path, type(_e).__name__, _e)
        return {"status": "unavailable", "reason": "写盘失败"}
    _module_logger.info(
        "[335刀1][O3消费] 入池 1 条 id=%s %s::%s ｜ o3_marker=%s "
        "evidence_tier=%s gate=%s ⇒ 待修池 %d 条（requires_confirmation=True，"
        "risk=高 ⇒ **不入自动审批**） proc_gen=%s",
        _id, _c.get("file"), _c.get("method"), _entry["o3_marker"],
        _entry["evidence_tier"], _verdict, len(_rows), _m335_pg())
    _r = {"status": "intake", "gate": _verdict, "entry_id": _id,
          "file": _c.get("file"), "method": _c.get("method"),
          "o3_marker": _entry["o3_marker"], "pending_total": len(_rows),
          "path": _path}
    _M335_O3_LAST.clear()
    _M335_O3_LAST.update(_r)
    return _r


def get_m335_o3_last() -> dict:
    """★335批刀1：最近一次消费结果（纯读；未跑过返回空 dict，**不造假**）。"""
    return dict(_M335_O3_LAST)


def dispatch_on_tick(now: float | None = None) -> dict[str, Any]:
    """★317批刀0：按可配节拍派单（最小间隔 + 同拍一次）。

    - 首次调用只「起算」不派单（避免挂载瞬间抢跑一拍）；
    - `elapsed < interval` ⇒ **显式留痕「钩子未到时 ⇒ 未触发」**（回应烛微 G-1 降级项2）；
    - 到期 ⇒ 派单 1 条（`_HARD_CAP=1` 与 `max_blast_radius=1` 维持不变）。
    """
    global _last_dispatch_ts
    _now = float(time.time() if now is None else now)
    _iv = _dispatch_interval_sec()
    # ★442刀1：先按**独立节拍**评估 O3 开闸结论 —— 这一拍与"要不要派单"无关。
    #   放这里而不是放在 `_last_dispatch_ts` 之后：后者 1h 才轮一次，重启即归零，
    #   O3 判定就永远等不到第二拍（441 实测 5.6 万行日志 0 条 `[340判死]`）。
    try:
        global _last_o3_gate_ts
        _g_iv = _o3_gate_interval_sec()
        if _last_o3_gate_ts is None or (_now - float(_last_o3_gate_ts)) >= _g_iv:
            _last_o3_gate_ts = _now
            _m335_o3_consume(now=_now)
    except Exception as _g_e:
        silent_exc(_g_e, where="patch_execution_dispatch.dispatch_on_tick 442刀1 O3独立节拍",
                   level="warning")
    if _last_dispatch_ts is None:
        _last_dispatch_ts = _now
        _module_logger.info(
            "[317刀0][分诊节拍] 挂载起算：interval=%.0fs，下次最早 %.0fs 后（同拍一次）",
            _iv, _iv)
        return {"status": "armed", "interval_sec": _iv}
    _elapsed = _now - _last_dispatch_ts
    if _elapsed < _iv:
        # ★369刀1（E9 F9 族）：「没发生」不是事件。16.5h 实测 863 条同型重复。
        #   保留留痕降 DEBUG（要查节拍是否还在跑仍可开 DEBUG）；
        #   「挂载起算」「实际派单」两条真事件维持 INFO 不动。
        _module_logger.debug(
            "[317刀0][分诊节拍] 钩子未到时 ⇒ 未触发 elapsed=%.0fs < interval=%.0fs",
            _elapsed, _iv)
        return {"status": "skipped_not_due", "elapsed_sec": round(_elapsed, 1),
                "interval_sec": _iv}
    _last_dispatch_ts = _now
    # ★493.40 刀3（Q7）：连续 20 轮 fix_rate=0 ⇒ 降频（隔日派单，频率减半）。
    #   只跳过派单，不影响其它；答案生成路径零改动。
    try:
        from nucleus.evolution.PatchAutoApprover import get_evolution_monitor
        if get_evolution_monitor().is_degraded():
            _day = time.localtime(_now).tm_yday
            if _day % 2 == 1:
                _module_logger.warning(
                    "[493.40刀3][Q7降频] 连续零修复已触发降频 ⇒ 本拍隔日跳过派单"
                    "（频率减半）；proc_gen=%s", _m335_pg())
                return {"status": "degraded_skip",
                        "reason": "zero_fix_streak>=20", "interval_sec": _iv}
    except Exception as _deg_e:
        silent_exc(_deg_e, where="patch_execution_dispatch.dispatch_on_tick 493.40Q7",
                   level="warning")
    # ★335批刀1：**同节拍先消费开闸结论**（入池是"派单的前置料"，不是派单本身）。
    #   放在派单之前：本拍新入池的条目下一拍才可能被选中，语义清晰、不互相顶。
    try:
        _o3 = _m335_o3_consume(now=_now)
    except Exception as _o3_e:
        silent_exc(_o3_e, where="patch_execution_dispatch.dispatch_on_tick 335刀1 O3消费",
                   level="warning")
        _module_logger.warning("[335刀1][O3消费] 节拍调用异常（不影响派单）：%s: %s",
                               type(_o3_e).__name__, _o3_e)
        _o3 = {"status": "unavailable", "reason": "节拍调用异常"}
    # ★335批刀6（小林拍板③）：费用熔断 —— 超预算只降级"花钱的进化动作"。
    #   放在派单**之前**、O3 消费**之后**：入池只是写文件不花钱，该允许；
    #   真正花钱的是派单执行。只读巡检 / 心跳 / W1 **不走这里**，故不受影响。
    _bs = {}
    try:
        from nucleus.evolution.evolution_budget import budget_state as _m335_bs
        _bs = _m335_bs(now=_now)
        # ★340刀7：填额度后必须"每拍可见"。一行一条、频率=分诊节拍（≈1/h），
        #   不刷屏；`state` 走 budget_state 的三态（ok/tripped），不在这里另立口径。
        _module_logger.info(
            "[340预算] state=%s day=%.4f/%.2f week=%.4f/%.2f calls=%d/%d"
            " reason=%s proc_gen=%s",
            _bs.get("state"), float(_bs.get("day_used") or 0.0),
            float(_bs.get("day_limit") or 0.0),
            float(_bs.get("week_used") or 0.0),
            float(_bs.get("week_limit") or 0.0),
            int(_bs.get("day_calls") or 0),
            int(_bs.get("week_calls") or 0),
            (_bs.get("reason") or "-"), _m335_pg())
    except Exception as _e:
        silent_exc(_e, where="patch_execution_dispatch.dispatch_on_tick 335刀6 熔断",
                   level="warning")
        _module_logger.warning("[335刀6][费用熔断] 状态读取失败（%s: %s）"
                               " ⇒ 按**未熔断**处理（不猜额度）",
                               type(_e).__name__, _e)
        _bs = {}
    if _bs.get("tripped"):
        from nucleus.evolution.evolution_budget import note_tripped as _m335_nt
        _m335_nt(_bs.get("reason"), where="dispatch_on_tick")
        return {"status": "budget_tripped", "interval_sec": _iv,
                "budget": _bs,
                "result": {"dispatched": 0, "dispatched_selected": 0,
                           "blocked_reason": "budget_tripped"}}
    # ★430批刀2：**派单前**先做超期归档 —— 顺序不能反。
    #   `SafeEvolutionExecutor._m94_pending_blocks_regeneration` 在老化开关关闭时走
    #   `has_pending_patch_for`：**只要同 file+method 有 pending 就永久冻结再生**，
    #   不看年龄。所以滞留件不搬走，"重新生成一条合格的补丁"这条路根本走不通
    #   —— 这才是 11 条僵尸的真正代价，不只是"触发 LLM 门禁"。
    try:
        if _m430_archive_enabled():
            _arch430 = archive_stale_pending(now=_now, dry_run=False)
            if _arch430.get("aged_out"):
                _module_logger.info(
                    "[430刀2][超期归档] 阈值=%.1f天 扫描=%d 归档=%d 保留=%d ids=%s "
                    "备份=%s 剩余=%s",
                    float(_arch430.get("ttl_days") or 0), _arch430.get("scanned", 0),
                    _arch430.get("aged_out", 0), _arch430.get("kept", 0),
                    _arch430.get("archived_ids") or [], _arch430.get("backup") or "-",
                    _arch430.get("left"))
            else:
                _module_logger.debug(
                    "[430刀2][超期归档] 无超期件 阈值=%.1f天 扫描=%d 保留=%d err=%s",
                    float(_arch430.get("ttl_days") or 0), _arch430.get("scanned", 0),
                    _arch430.get("kept", 0), _arch430.get("error") or "-")
    except Exception as _ar430e:
        silent_exc(_ar430e, where="patch_execution_dispatch.dispatch_on_tick 430刀2 归档",
                   level="warning")
        _module_logger.warning("[430刀2][超期归档] 节拍调用异常（不影响派单）：%s: %s",
                               type(_ar430e).__name__, _ar430e)
    _r = dispatch_runtime_verified_patches(limit=1)
    # ★339批刀1（E裁决）：O3「确认后自动派单」显式通道。
    #   放在主管道之后：主管道管「无人裁决」的自动分诊（risk低/trust≥40），
    #   本通道只管「人已裁决」的 O3 条目；两者词条不交叉，
    #   llm 类永远进不了本通道（280刀3 语义一字不改）。
    try:
        _o3d = dispatch_o3_approved(limit=1)
    except Exception as _o3d_e:
        silent_exc(_o3d_e,
                   where="patch_execution_dispatch.dispatch_on_tick 339刀1 O3派单",
                   level="warning")
        _module_logger.warning(
            "[339审批][O3派单] 节拍调用异常（不影响主派单）：%s: %s",
            type(_o3d_e).__name__, _o3d_e)
        _o3d = {"status": "exception", "dispatched": 0}
    # ★324批刀0：日志三拆——"派单动作"不得再被读成"自转成果"
    _module_logger.info(
        "[317刀0][分诊节拍] 触发自动分诊 interval=%.0fs selected=%s executed=%s "
        "applied=%s blocked=%s hard_cap=%d blast_cap=%d（安全闸未放宽）"
        " ｜ [335刀1]O3消费=%s gate=%s",
        _iv,
        _r.get("dispatched_selected") if isinstance(_r, dict) else "?",
        _r.get("dispatched") if isinstance(_r, dict) else "?",
        _r.get("dispatched_applied") if isinstance(_r, dict) else "?",
        (_r.get("blocked_reason") or "-") if isinstance(_r, dict) else "?",
        _DISPATCH_HARD_CAP, _DISPATCH_BLAST_CAP,
        (_o3 or {}).get("status"), (_o3 or {}).get("gate"))
    return {"status": "dispatched", "interval_sec": _iv, "result": _r}

#: 全局 framework 桥接（main.py 装配后 set_dispatch_framework 注入）
_framework: Any = None


def set_dispatch_framework(fw: Any) -> None:
    """main.py 装配完成后注入 framework（供派单拿 code_sandbox 器官）。"""
    global _framework
    _framework = fw


def get_dispatch_framework() -> Any:
    return _framework


def _history_path() -> str:
    _root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(_root, "data", "patches", "patch_history.json")


# ===== ★326批刀1：fail_count 落生产台账 + **持久性语义**（小林裁决④）=====
# 实测事实（本批复核，非推测）：
#   · 生产 `patch_history.json` 84 条记录里 `runtime_verify_fail_count` **0 条命中**；
#     但 `patch_1788891582_6ecc` 明明带着 `runtime_verify_result` /
#     `runtime_verify_failure_reason`（2026-10-20 19:39 那次执行写的），
#     且 `patch_dispatch_trace.jsonl` 显示它已连败 2 次并触达 cap；
#   · 即「字段有写入代码，但没持久住」——多写者各持内存副本，后写者按自己的
#     副本落盘，陌生字段被静默抹掉。只往记录里塞字段解决不了这个问题。
# 故本批**双写 + 单调侧账**：
#   ① 记录字段 `runtime_verify_fail_count`（patch_history.json）—— 人可读主口径，
#      成功清零（与 324刀0 语义相同）；
#   ② 侧账 `data/patches/patch_fail_counts.json` —— **单调不减**的权威累计
#      （抗覆盖、抗重启），成功时置 0 但保留 `max_ever` 审计值；
#   ③ 判定一律取 `max(字段, 侧账)` ⇒ **重启后按累计持久值判 cap**，不再依赖内存态。
_M326_FAIL_LEDGER_REL = os.path.join("data", "patches", "patch_fail_counts.json")
_M326_FAIL_LEDGER_VERSION = "326.1"


def _m326_fail_ledger_path(path: str | None = None) -> str:
    """侧账路径（`path` 仅供隔离验证注入，生产调用方不传）。"""
    if path:
        return path
    _root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(_root, _M326_FAIL_LEDGER_REL)


def _m326_load_fail_ledger(path: str | None = None) -> dict:
    """读侧账；缺失/损坏一律返回空结构（**绝不因侧账坏了阻断派单**）。"""
    _p = _m326_fail_ledger_path(path)
    try:
        if not os.path.isfile(_p):
            return {"version": _M326_FAIL_LEDGER_VERSION, "patches": {}}
        with open(_p, encoding="utf-8") as _fh:
            _d = json.load(_fh)
        if not isinstance(_d, dict):
            return {"version": _M326_FAIL_LEDGER_VERSION, "patches": {}}
        if not isinstance(_d.get("patches"), dict):
            _d["patches"] = {}
        _d.setdefault("version", _M326_FAIL_LEDGER_VERSION)
        return _d
    except Exception as e:
        silent_exc(e, where="patch_execution_dispatch::_m326_load_fail_ledger",
                   level="warning")
        return {"version": _M326_FAIL_LEDGER_VERSION, "patches": {}}


def _m326_save_fail_ledger(data: dict, path: str | None = None) -> bool:
    """原子写侧账；失败只留痕返回 False（不影响派单主流程）。"""
    _p = _m326_fail_ledger_path(path)
    try:
        os.makedirs(os.path.dirname(_p), exist_ok=True)
        _body = dict(data or {})
        _body["version"] = _M326_FAIL_LEDGER_VERSION
        _body["updated_at"] = time.time()
        _tmp = _p + ".tmp"
        with open(_tmp, "w", encoding="utf-8", newline="\n") as _f:
            json.dump(_body, _f, ensure_ascii=False, indent=2)
        os.replace(_tmp, _p)
        return True
    except Exception as e:
        silent_exc(e, where="patch_execution_dispatch::_m326_save_fail_ledger",
                   level="warning")
        return False


def _m326_bump_fail_ledger(patch_id: str, fail_count: int | None = None,
                           reason: str = "", path: str | None = None,
                           category: str = "") -> int:
    """把侧账累计值抬到 `max(现值, fail_count)`（单调不减）；缺 fail_count 则 +1。

    ★331批刀4：新增可选 `category`——**一次写盘**顺带记类别分布，让"执行失败"与
    "派单前被拦"在后验时**可区分**（不落类别的话，计数涨了仍不知道卡在哪一层）。
    Returns: 侧账当前值（0 = 没有记录）。
    """
    _pid = str(patch_id or "")
    if not _pid:
        return 0
    _d = _m326_load_fail_ledger(path)
    _rec = _d["patches"].get(_pid)
    if not isinstance(_rec, dict):
        _rec = {"fail_count": 0, "max_ever": 0, "first_at": time.time()}
    _cur = max(0, int(_rec.get("fail_count", 0) or 0))
    _new = (_cur + 1) if fail_count is None else max(_cur, int(fail_count or 0))
    _rec["fail_count"] = _new
    _rec["max_ever"] = max(int(_rec.get("max_ever", 0) or 0), _new)
    _rec["last_reason"] = str(reason or "")[:200]
    if str(category or ""):
        _cats = _rec.get("categories")
        if not isinstance(_cats, dict):
            _cats = {}
        _cats[str(category)] = int(_cats.get(str(category), 0) or 0) + 1
        _rec["categories"] = _cats
        _rec["last_category"] = str(category)
    _rec["updated_at"] = time.time()
    _rec.setdefault("first_at", time.time())
    _d["patches"][_pid] = _rec
    _m326_save_fail_ledger(_d, path)
    return _new


# ===== ★331批刀4：侧账本「全类型计次」＋ runtime_failed 的 TTL 归档出口 =====
# 为什么（烛微331§0-5 坐实）：侧账本此前只有 **1 条**（6ecc，fail_count=2），
#   而 pending 里两条 `runtime_failed` 的**发现类**补丁从未进过侧账 ⇒ cap 对它们
#   **不生效** ⇒ 失败件只增不消化。根因不是"忘了写"，是**挂点不全**：
#   旧 bump 只挂在「进过沙箱且执行失败」这一条路径上，发现类补丁在派单前就被拦下，
#   压根走不到那儿，于是永远计不上数 —— 属于"代码写了但量不到"的典型断链。
_M331_RF_TTL_SEC = 24 * 3600.0
_M331_RF_ARCHIVE_REL = os.path.join("data", "patches", "runtime_failed_archive_331.jsonl")


def _m331_note_blocked(patch_id: str, reason: str = "",
                       category: str = "verify_failed",
                       path: str | None = None) -> int:
    """★331批刀4：任何「验证失败 / 派单前被拦」都计一次 —— **含发现类**。

    与直接调 `_m326_bump_fail_ledger` 的差别：本函数把 `category` 变成**必填语义**
    （verify_failed / dispatch_blocked / discovery_class ...），这样侧账涨了之后
    还能回答"是执行失败还是压根没派出去"。单调不减语义不变。
    """
    return _m326_bump_fail_ledger(str(patch_id or ""), reason=str(reason or "")[:200],
                                  path=path, category=str(category or "unclassified"))


def _m331_rf_ttl_sweep(pending_path: str | None = None, ttl_sec: float | None = None,
                       dry_run: bool = True, archive_path: str | None = None,
                       ledger_path: str | None = None) -> dict:
    """★331批刀4：`runtime_failed` 的 TTL 归档出口（与 323刀3「滞留件出口」同型）。

    超龄 ⇒ 追加一行归档 + 从 pending 移除 + 侧账记 `archived_at`，
    **不再出现在重试面**（否则失败件只增不消化，cap 形同虚设）。

    `dry_run` 默认 **True**：不擅自改生产数据，先出结论再执行。
    仅支持 pending 为 **list** 的形态；dict 形态只报告不改（避免破坏结构）。

    ★归档路径与侧账路径**都可注入**（`archive_path` / `ledger_path`）：
      隔离验证时若不注入，归档行会落到**生产** `data/patches/`（本函数首版即此缺陷，
      实测已把一条隔离测试数据 `aged_1` 写进生产归档）。隔离验证不得污染生产数据面。
    """
    _ttl = float(_M331_RF_TTL_SEC if ttl_sec is None else ttl_sec)
    _root = _m326_repo_root()
    _pp = pending_path or os.path.join(_root, "data", "patches", "pending_patches.json")
    _arch = archive_path or os.path.join(_root, _M331_RF_ARCHIVE_REL)
    _out = {"ttl_sec": _ttl, "dry_run": bool(dry_run), "scanned": 0, "aged_out": 0,
            "kept": 0, "archived_ids": [], "keep_ids": [], "ages_sec": {},
            "structure": "", "error": ""}
    try:
        with open(_pp, encoding="utf-8") as _fh:
            _d = json.load(_fh)
    except Exception as e:
        silent_exc(e, where="patch_execution_dispatch::_m331_rf_ttl_sweep read", level="debug")
        _out["error"] = f"read_failed:{type(e).__name__}"
        return _out
    if not isinstance(_d, list):
        _out["structure"] = "dict_only_report（不改动）"
        _items = list((_d.get("patches") or {}).values())
    else:
        _out["structure"] = "list"
        _items = _d
    _now = time.time()
    _aged = []
    for _p in _items:
        if not isinstance(_p, dict):
            continue
        if str(_p.get("status") or "") != "runtime_failed":
            continue
        _out["scanned"] += 1
        try:
            _age = _now - float(_p.get("created_at") or 0)
        except (TypeError, ValueError) as _m369_e:
            silent_exc(_m369_e, where="nucleus/evolution/patch_execution_dispatch.py:_m331_rf_ttl_sweep", level="debug")
            continue
        _out["ages_sec"][str(_p.get("id") or "")] = round(_age, 1)
        if _age >= _ttl:
            _aged.append(_p)
            _out["archived_ids"].append(str(_p.get("id") or ""))
        else:
            _out["keep_ids"].append(str(_p.get("id") or ""))
    _out["aged_out"] = len(_aged)
    _out["kept"] = len(_out["keep_ids"])
    if dry_run or not _aged or not isinstance(_d, list):
        return _out
    # ---- 真正归档 ----
    try:
        os.makedirs(os.path.dirname(_arch), exist_ok=True)
        with open(_arch, "a", encoding="utf-8", newline="\n") as _f:
            for _p in _aged:
                _row = dict(_p)
                _row["archived_at"] = _now
                _row["archived_by"] = "331刀4_TTL"
                _row["archive_reason"] = "runtime_failed 超龄 %.1fh" % (
                    (_now - float(_p.get("created_at") or 0)) / 3600.0)
                _f.write(json.dumps(_row, ensure_ascii=False) + "\n")
                _m331_note_blocked(_p.get("id"), reason="archived_by_ttl",
                                   category="runtime_failed_archived",
                                   path=ledger_path)
        _left = [_p for _p in _d if _p not in _aged]
        _tmp = _pp + ".m331.tmp"
        with open(_tmp, "w", encoding="utf-8", newline="\n") as _f:
            json.dump(_left, _f, ensure_ascii=False, indent=2)
        os.replace(_tmp, _pp)
        _out["written"] = True
        _out["archive_file"] = _arch
    except Exception as e:
        silent_exc(e, where="patch_execution_dispatch::_m331_rf_ttl_sweep write", level="debug")
        _out["error"] = f"write_failed:{type(e).__name__}"
    return _out


# ===== ★430批刀2（裁决：开）：pending 池「长期未裁决」归档出口 =====
# 为什么另起一套、而不是直接开 `ENABLE_PENDING_QUEUE_AGING`（T0 实测依据）：
#   · 那个开关的**动作是 `status='approved'`（自动审批放行）**，不是"清理/归档"
#     —— 见 `config.py` 第 6257-6270 行注释与 `PatchManager._m94_aging_eligible`；
#   · 它的资格判据第一行就是 `source == "local_rule"`（PatchManager.py:1645），
#     而池里 11 条僵尸是 **10 条 llm + 1 条 o3_open_gate** ⇒ 打开后对它们**一条都不生效**；
#   · 它的阈值是 20 条 / 24 小时（`PENDING_AGING_MAX_COUNT` / `_MAX_AGE_HOURS`），不是 7 天；
#   · 280批刀3 关掉它的原文理由是「aging 对 source=llm 队列空转(合格项恒0)，明写 llm 永不自动」。
#   ⇒ 直接置 True = 对僵尸零效果 + 给 local_rule 类补丁打开"24h 自动审批放行"的潜伏通道。
#   任务书刀2 真正要的效果（"超 7 天自动归档、不硬删、留记录"）在本文件里也**没有现成实现**
#   （`_m331_rf_ttl_sweep` 只处理 `status == "runtime_failed"`），故新写本出口，同型复用其模式。
#   遗留裁决项：`ENABLE_PENDING_QUEUE_AGING` 本批**保持 False 未动**，见交付报告 §7.2。
_M430_ARCHIVE_REL = os.path.join("data", "patches", "pending_verified_archive_430.jsonl")
#: 只归档「已复核通过但长期没人裁决」的条目；`pending` / `runtime_failed` 等**不碰**
#: （`runtime_failed` 有 331刀4 自己的出口，重复归档会让两条链互相抢件）
_M430_ARCHIVE_STATUSES = ("runtime_verified",)


def _m430_archive_enabled() -> bool:
    """★430刀2：归档出口总开关（`config.ENABLE_PENDING_VERIFIED_ARCHIVE`，默认 True）。

    读不到配置 ⇒ True（与 `_m363_pending_graded_on` 同族口径：任务书要求的开启态）。
    """
    try:
        import config as _cfg430
        return bool(getattr(_cfg430, "ENABLE_PENDING_VERIFIED_ARCHIVE", True))
    except Exception as e:
        silent_exc(e, where="patch_execution_dispatch::_m430_archive_enabled",
                   level="warning")
        return True


def _m430_archive_ttl_sec() -> float:
    """★430刀2：归档阈值（`config.PENDING_VERIFIED_ARCHIVE_TTL_DAYS`，默认 7 天）。"""
    try:
        import config as _cfg430
        _d = float(getattr(_cfg430, "PENDING_VERIFIED_ARCHIVE_TTL_DAYS", 7) or 7)
    except Exception as e:
        silent_exc(e, where="patch_execution_dispatch::_m430_archive_ttl_sec",
                   level="warning")
        _d = 7.0
    if _d <= 0:
        _d = 7.0
    return _d * 86400.0


def _m430_row_ts(patch: dict) -> float:
    """补丁的"入池时刻"（多源回退，取首个可用值；都没有返 0.0）。"""
    if not isinstance(patch, dict):
        return 0.0
    for _k in ("created_at", "generated_at", "saved_at", "timestamp", "submitted_at"):
        _v = patch.get(_k)
        if isinstance(_v, (int, float)) and not isinstance(_v, bool) and _v > 0:
            return float(_v)
    return 0.0


def _m430_archived_ids(archive_path: str) -> set:
    """已归档过的 id 集合（幂等：同一 id 不重复追加归档行）。"""
    _ids: set = set()
    if not os.path.isfile(archive_path):
        return _ids
    try:
        with open(archive_path, encoding="utf-8") as _f:
            for _ln in _f:
                _ln = _ln.strip()
                if not _ln:
                    continue
                try:
                    _r = json.loads(_ln)
                except (ValueError, TypeError) as _je430:
                    silent_exc(_je430, where="patch_execution_dispatch::_m430_archived_ids parse",
                               level="debug")
                    continue
                if isinstance(_r, dict) and _r.get("id"):
                    _ids.add(str(_r["id"]))
    except OSError as _oe430:
        silent_exc(_oe430, where="patch_execution_dispatch::_m430_archived_ids read",
                   level="debug")
    return _ids


def archive_stale_pending(now: float | None = None,
                          pending_path: str | None = None,
                          ttl_sec: float | None = None,
                          dry_run: bool = True,
                          archive_path: str | None = None,
                          ledger_path: str | None = None,
                          statuses: tuple = _M430_ARCHIVE_STATUSES) -> dict:
    """★430批刀2：把「长期未裁决」的 pending 条目**归档搬出**（不硬删、可回退）。

    语义边界（三条，都是"不擅自扩权"）：
      ① 只动 `status` ∈ `statuses`（默认仅 `runtime_verified`）——`pending`（待审）、
         `runtime_failed`（331刀4 有自己出口）、`approved` 一概不碰；
      ② **不删数据**：整行（含全部字段）追加进归档 jsonl + 带 `archived_at` /
         `archived_by` / `archive_reason`，再从 pending 移除 ⇒ 任何一条都可原样搬回；
      ③ 写盘前先把 pending 原文件复制一份 `*.bak_430_archive_<ts>`，回退只需 copy 回来。

    `dry_run` 默认 **True**（与 `_m331_rf_ttl_sweep` 同规）：不擅自改生产数据。
    幂等：已在归档文件里的 id 不再重复追加，也不从 pending 再删一次（重跑安全）。
    """
    _now = float(time.time() if now is None else now)
    _ttl = _m430_archive_ttl_sec() if ttl_sec is None else float(ttl_sec)
    _root = _m326_repo_root()
    _pp = pending_path or os.path.join(_root, "data", "patches", "pending_patches.json")
    _arch = archive_path or os.path.join(_root, _M430_ARCHIVE_REL)
    _out: dict = {"ttl_sec": _ttl, "ttl_days": round(_ttl / 86400.0, 2),
                  "dry_run": bool(dry_run), "scanned": 0, "aged_out": 0, "kept": 0,
                  "archived_ids": [], "keep_ids": [], "ages_hours": {},
                  "structure": "", "error": "", "backup": "", "written": False}
    try:
        with open(_pp, encoding="utf-8") as _fh:
            _d = json.load(_fh)
    except OSError as e:
        silent_exc(e, where="patch_execution_dispatch::archive_stale_pending read",
                   level="debug")
        _out["error"] = f"read_failed:{type(e).__name__}"
        return _out
    if not isinstance(_d, list):
        # dict 形态只报告不改（与 331刀4 同口径：避免破坏结构）
        _out["structure"] = "dict_only_report（不改动）"
        _items = list((_d.get("patches") or {}).values()) if isinstance(_d, dict) else []
    else:
        _out["structure"] = "list"
        _items = _d
    _done = _m430_archived_ids(_arch)
    _aged: list = []
    for _p in _items:
        if not isinstance(_p, dict):
            continue
        if str(_p.get("status") or "") not in statuses:
            continue
        _out["scanned"] += 1
        _ts = _m430_row_ts(_p)
        _age = (_now - _ts) if _ts > 0 else -1.0
        _pid = str(_p.get("id") or "")
        _out["ages_hours"][_pid] = round(_age / 3600.0, 1) if _age >= 0 else None
        if _age < 0:
            # 没有时间戳 ⇒ 不可判定 ⇒ **不归档**（保守：宁留勿删）
            _out["keep_ids"].append(_pid)
            continue
        if _age >= _ttl and _pid not in _done:
            _aged.append(_p)
            _out["archived_ids"].append(_pid)
        else:
            _out["keep_ids"].append(_pid)
    _out["aged_out"] = len(_aged)
    _out["kept"] = len(_out["keep_ids"])
    if dry_run or not _aged or not isinstance(_d, list):
        return _out
    # ---- 真正归档 ----
    try:
        _out["backup"] = _pp + ".bak_430_archive_" + time.strftime("%Y%m%d_%H%M%S")
        with open(_pp, "rb") as _src, open(_out["backup"], "wb") as _dst:
            _dst.write(_src.read())
        os.makedirs(os.path.dirname(_arch), exist_ok=True)
        with open(_arch, "a", encoding="utf-8", newline=chr(10)) as _f:
            for _p in _aged:
                _row = dict(_p)
                _row["archived_at"] = _now
                _row["archived_by"] = "430刀2_超期归档"
                _row["archive_reason"] = (
                    f"runtime_verified 滞留 "
                    f"{(_now - _m430_row_ts(_p)) / 86400.0:.1f} 天 > 阈值 "
                    f"{_ttl / 86400.0:.1f} 天")
                _row["archived_from"] = "pending_patches.json"
                _f.write(json.dumps(_row, ensure_ascii=False) + "\n")
                _m331_note_blocked(_p.get("id"), reason="archived_by_430_ttl",
                                   category="runtime_verified_archived",
                                   path=ledger_path)
        _aged_ids = {str(_p.get("id") or "") for _p in _aged}
        _left = [_p for _p in _d if str(_p.get("id") or "") not in _aged_ids]
        _tmp = _pp + ".m430.tmp"
        with open(_tmp, "w", encoding="utf-8", newline="\n") as _f:
            json.dump(_left, _f, ensure_ascii=False, indent=2)
        os.replace(_tmp, _pp)
        _out["written"] = True
        _out["archive_file"] = _arch
        _out["left"] = len(_left)
    except OSError as e:
        silent_exc(e, where="patch_execution_dispatch::archive_stale_pending write",
                   level="debug")
        _out["error"] = f"write_failed:{type(e).__name__}"
    return _out


def _m326_reset_fail_ledger(patch_id: str, path: str | None = None) -> int:
    """成功 ⇒ 侧账置 0（`max_ever` 保留作审计）。返回置零后的值（0）。"""
    _pid = str(patch_id or "")
    if not _pid:
        return 0
    _d = _m326_load_fail_ledger(path)
    _rec = _d["patches"].get(_pid)
    if not isinstance(_rec, dict):
        return 0
    _rec["max_ever"] = max(int(_rec.get("max_ever", 0) or 0),
                           int(_rec.get("fail_count", 0) or 0))
    _rec["fail_count"] = 0
    _rec["last_success_at"] = time.time()
    _rec["updated_at"] = time.time()
    _d["patches"][_pid] = _rec
    _m326_save_fail_ledger(_d, path)
    return 0


def _m326_persisted_fail_count(patch: dict, ledger: dict | None = None,
                               path: str | None = None) -> int:
    """**持久累计失败次数** = max(记录字段, 侧账)。cap 判定只看这个值。"""
    if not isinstance(patch, dict):
        return 0
    _field = _m324_fail_count(patch)
    _d = ledger if isinstance(ledger, dict) else _m326_load_fail_ledger(path)
    _rec = (_d.get("patches") or {}).get(str(patch.get("id") or ""))
    _led = 0
    if isinstance(_rec, dict):
        try:
            _led = max(0, int(_rec.get("fail_count", 0) or 0))
        except (TypeError, ValueError) as _e:
            # 侧账里写了非数值 ⇒ 按 0 处理（记录字段仍参与 max，不会丢失败次数）
            silent_exc(_e, where="patch_execution_dispatch::_m326_persisted_fail_count 非数值",
                       level="debug")
            _led = 0
    return max(_field, _led)

# ===== ★422批刀2：同 (file, method) 连续失败 3 次 ⇒ 冷却 24h =====
# 为什么（422 任务书刀2）：
#   侧账 `patch_fail_counts.json` **按 patch id** 计数，而 LLM 每轮生成的补丁 id 都是新的
#   （`patch_learn_<ts>_<hash>` / `patch_multi_<ts>_` 组）⇒ 换个 id 就绕过 cap，
#   同一个 `PulseLiver._compress_group` 四天被派单 44 次、次次失败。
#   按 id 计数度量的是"这个补丁文件坏没坏"，度量不到"这个方法能不能改"。
# 口径（与既有 per-patch cap **并存**，不互替 —— 删掉 cap 等于放宽既有安全闸）：
#   · 键 = (归一化 file, method) 二元组，归一化与 `_m343_o3_stable_id` 同款，
#     避免 `a\b.py` 与 `a/b.py`、`./a.py` 与 `a.py` 被算成两个方法；
#   · 一次"尝试未成功" = 执行失败（`_write_back` 失败分支）
#     或 派单前被拦（`dispatch_runtime_verified_patches` 的 blocked 分支）；
#   · 连续失败达 3 次 ⇒ `cooldown_until = now + 24h`；
#   · 冷却期内**不计数、不延期**（否则每次被拦都给它续命，永远解不开）；
#   · 冷却到期 ⇒ 惰性清零 `consec_fail`（"允许再试"，且要重新攒满 3 次才会再冷却）；
#   · 成功一次 ⇒ `consec_fail` 归零（"连续"二字的口径）。
# 独立文件而不并入 `patch_fail_counts.json`：后者已有 9 个 id 记录，混入方法键会让
#   "按 id"与"按方法"两种语义互相污染，外部巡检脚本按 `patches` 解析还会读到怪键。
_M422_COOLDOWN_REL = os.path.join("data", "patches", "method_cooldown.json")
_M422_COOLDOWN_VERSION = "422.1"
_M422_COOLDOWN_FAIL_THRESHOLD = 3        # 连续失败几次 ⇒ 冷却
_M422_COOLDOWN_SEC = 24 * 3600.0         # 冷却时长（秒）
_M422_COOLDOWN_REASON = "cooldown_24h"   # 派单器拦下来的 reason 字面量（任务书点名）


def _m422_cooldown_path(path: str | None = None) -> str:
    """冷却账路径（`path` 仅供隔离验证注入，生产调用方不传）。

    ★422 刀2 加固（施工中被实测逼出来的）：pytest 会给**每个用例**设
      `PYTEST_CURRENT_TEST`，生产进程里没有它。不加这层，任何调
      `_m324_blocked_reason` 或走 O3 通道的**旧**测试（m373/m374 等）都会往
      **生产** `data/patches/method_cooldown.json` 写假方法账 —— 施工期实测
      被写进 `a.py::_dead_method`。写进去的假账 `cooldown_until=0.0`、
      `consec_fail=0` 不拦人，但「测试污染生产数据」本身不能当常态。
    """
    if path:
        return path
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return os.path.join(tempfile.gettempdir(),
                            f"pulse_m422_cooldown_sandbox_{os.getpid()}.json")
    return os.path.join(_m326_repo_root(), _M422_COOLDOWN_REL)


def _m422_norm_file(file_norm) -> str:
    """★493.324 刀2：转调唯一入口 `nucleus.pathkey.norm_file`。"""
    return norm_file(file_norm)


def _m422_pair_of(patch) -> tuple:
    """取 (归一化 file, method)；缺任一 ⇒ ("", "")（**不猜**，宁可放弃计数）。

    `file` 字段在历史补丁里一律存在（实测 87/87）；`target_file` 只作兜底，
    因为 O3 入池路径的候选用的是 `target_file` 写法。
    """
    if not isinstance(patch, dict):
        return "", ""
    _f = _m422_norm_file(patch.get("file") or patch.get("target_file"))
    _m = str(patch.get("method") or "").strip()
    if not _f or not _m:
        return "", ""
    return _f, _m


def _m422_pair_key(pair) -> str:
    """二元组 → 账键 `file::method`；**任一侧为空 ⇒ 返回空串**。

    注意：`"%s::%s" % ("", "")` 得到的是 `"::"`（**非空、truthy**），
    所以"有没有键"只能靠这里判空，调用方的 `if not _key` 才不会漏。
    漏判的后果实测过：缺 file/method 的补丁写出键为 `::` 的假方法账，
    所有无归属失败堆在一起，还会为它建出生产账文件。
    """
    if not isinstance(pair, (tuple, list)) or len(pair) < 2:
        return ""
    if not str(pair[0] or "") or not str(pair[1] or ""):
        return ""
    return f"{pair[0]}::{pair[1]}"


def _m422_load_cooldown(path: str | None = None) -> dict:
    """读冷却账；缺失/损坏一律返回空结构（**绝不因侧账坏了阻断派单**）。"""
    _p = _m422_cooldown_path(path)
    try:
        if not os.path.isfile(_p):
            return {"version": _M422_COOLDOWN_VERSION, "methods": {}}
        with open(_p, encoding="utf-8") as _fh:
            _d = json.load(_fh)
        if not isinstance(_d, dict):
            return {"version": _M422_COOLDOWN_VERSION, "methods": {}}
        if not isinstance(_d.get("methods"), dict):
            _d["methods"] = {}
        _d.setdefault("version", _M422_COOLDOWN_VERSION)
        return _d
    except Exception as e:
        silent_exc(e, where="patch_execution_dispatch::_m422_load_cooldown",
                   level="warning")
        return {"version": _M422_COOLDOWN_VERSION, "methods": {}}


def _m422_save_cooldown(data: dict, path: str | None = None) -> bool:
    """原子写冷却账；失败只留痕返回 False（不影响派单主流程）。"""
    _p = _m422_cooldown_path(path)
    try:
        os.makedirs(os.path.dirname(_p), exist_ok=True)
        _body = dict(data or {})
        _body["version"] = _M422_COOLDOWN_VERSION
        _body["updated_at"] = time.time()
        _tmp = _p + ".tmp"
        with open(_tmp, "w", encoding="utf-8", newline="\n") as _f:
            json.dump(_body, _f, ensure_ascii=False, indent=2)
        os.replace(_tmp, _p)
        return True
    except Exception as e:
        silent_exc(e, where="patch_execution_dispatch::_m422_save_cooldown",
                   level="warning")
        return False


def _m422_settle(rec: dict, now: float) -> dict:
    """惰性结算：冷却到期 ⇒ `consec_fail` 归零、`cooldown_until` 清 0（只改副本）。

    为什么必须"到期清零"而不是留着 consec_fail：留着的话解锁后再失败 1 次就
    立刻重新进冷却，等于冷却时长被偷偷拉长成"每 24h 只准试 1 次"，
    与任务书的"允许再试（重新攒 3 次）"不符。
    """
    _r = dict(rec or {})
    try:
        _until = float(_r.get("cooldown_until") or 0.0)
    except (TypeError, ValueError) as _e:
        silent_exc(_e, where="patch_execution_dispatch::_m422_settle 非数值",
                   level="debug")
        _until = 0.0
    if _until and _until <= float(now):
        _r["cooldown_until"] = 0.0
        _r["consec_fail"] = 0
        _r["unlocked_at"] = float(now)
        _r["unlock_count"] = int(_r.get("unlock_count") or 0) + 1
    return _r


def _m422_method_state(patch, now: float | None = None,
                       path: str | None = None) -> dict:
    """只读：该补丁所属 (file, method) 的冷却账现状（含到期惰性解锁的**推算**）。"""
    _now = float(time.time() if now is None else now)
    _pair = _m422_pair_of(patch)
    _key = _m422_pair_key(_pair)
    _out = {"key": _key, "file": _pair[0], "method": _pair[1],
            "consec_fail": 0, "total_fail": 0, "cooldown_until": 0.0,
            "cooling": False, "remain_sec": 0.0, "cool_count": 0,
            "last_reason": "", "last_category": ""}
    if not _key:
        return _out
    _d = _m422_load_cooldown(path)
    _rec = (_d.get("methods") or {}).get(_key)
    if not isinstance(_rec, dict):
        return _out
    _r = _m422_settle(_rec, _now)
    try:
        _until = float(_r.get("cooldown_until") or 0.0)
    except (TypeError, ValueError) as _e:
        silent_exc(_e, where="patch_execution_dispatch::_m422_method_state 非数值",
                   level="debug")
        _until = 0.0
    _out.update({
        "consec_fail": int(_r.get("consec_fail") or 0),
        "total_fail": int(_r.get("total_fail") or 0),
        "cooldown_until": _until,
        "cooling": bool(_until > _now),
        "remain_sec": max(0.0, _until - _now),
        "cool_count": int(_r.get("cool_count") or 0),
        "last_reason": str(_r.get("last_reason") or ""),
        "last_category": str(_r.get("last_category") or ""),
    })
    return _out


def _m422_cooldown_reason(patch, now: float | None = None,
                          path: str | None = None) -> str:
    """该补丁此刻是否因**方法级冷却**不可派单：返回 `"cooldown_24h"` 或 `""`。

    字面量刻意不带括号参数 —— 任务书点名 `reason="cooldown_24h"`，
    细节（连续次数 / 剩余时长 / 方法名）走日志行与冷却账，不塞进 reason。
    """
    _st = _m422_method_state(patch, now=now, path=path)
    return _M422_COOLDOWN_REASON if _st.get("cooling") else ""


def _m422_note_method_fail(patch, reason: str = "", category: str = "",
                           now: float | None = None,
                           path: str | None = None) -> dict:
    """记一次"该 (file, method) 尝试未成功"；满 3 次 ⇒ 进 24h 冷却。

    冷却期内再次调用**原样返回、不计数不延期**（幂等）—— 否则派单器每拍拦一次
    就给它续 24h，方法永远解不开（自锁）。
    """
    _now = float(time.time() if now is None else now)
    _pair = _m422_pair_of(patch)
    _key = _m422_pair_key(_pair)
    if not _key:
        return {"key": "", "ignored": True, "why": "no_file_or_method"}
    _d = _m422_load_cooldown(path)
    _rec = _m422_settle((_d.get("methods") or {}).get(_key) or {}, _now)
    try:
        _until = float(_rec.get("cooldown_until") or 0.0)
    except (TypeError, ValueError) as _e:
        silent_exc(_e, where="patch_execution_dispatch::_m422_note_method_fail 非数值",
                   level="debug")
        _until = 0.0
    if _until > _now:
        return {"key": _key, "ignored": True, "why": "already_cooling",
                "cooling": True, "remain_sec": _until - _now,
                "consec_fail": int(_rec.get("consec_fail") or 0),
                "cooldown_until": _until}
    _consec = int(_rec.get("consec_fail") or 0) + 1
    _rec["consec_fail"] = _consec
    _rec["total_fail"] = int(_rec.get("total_fail") or 0) + 1
    _rec["last_reason"] = str(reason or "")[:200]
    _rec["last_category"] = str(category or "")
    _rec["last_fail_at"] = _now
    _rec.setdefault("first_at", _now)
    _entered = False
    if _consec >= _M422_COOLDOWN_FAIL_THRESHOLD:
        _rec["cooldown_until"] = _now + _M422_COOLDOWN_SEC
        _rec["cooled_at"] = _now
        _rec["cool_count"] = int(_rec.get("cool_count") or 0) + 1
        _entered = True
    _d.setdefault("methods", {})[_key] = _rec
    _m422_save_cooldown(_d, path)
    if _entered:
        # 一条具名行就能回答"什么时候、哪个方法、失败几次、卡在哪个环节"
        _module_logger.info(
            "[422刀2][方法冷却] 进入冷却 reason=%s consec=%d/%d hours=%.0f "
            "file=%s method=%s last=%s cat=%s proc_gen=%s",
            _M422_COOLDOWN_REASON, _consec, _M422_COOLDOWN_FAIL_THRESHOLD,
            _M422_COOLDOWN_SEC / 3600.0, _pair[0], _pair[1],
            str(reason or "")[:60], str(category or "") or "-", _m335_pg())
    return {"key": _key, "ignored": False, "entered_cooldown": _entered,
            "consec_fail": _consec, "cooldown_until": _rec.get("cooldown_until", 0.0),
            "total_fail": _rec["total_fail"]}


def _m422_note_method_ok(patch, now: float | None = None,
                        path: str | None = None) -> dict:
    """成功一次 ⇒ 该 (file, method) 的连续失败归零（立刻解锁）。

    没有账记录时**直接返回、不建文件**：成功是常态，不该为每个跑通的方法留垃圾。
    """
    _now = float(time.time() if now is None else now)
    _pair = _m422_pair_of(patch)
    _key = _m422_pair_key(_pair)
    if not _key:
        return {"key": "", "skipped": "no_file_or_method"}
    _d = _m422_load_cooldown(path)
    _rec = (_d.get("methods") or {}).get(_key)
    if not isinstance(_rec, dict):
        return {"key": _key, "skipped": "no_record"}
    _rec = _m422_settle(_rec, _now)
    if not int(_rec.get("consec_fail") or 0) and not float(_rec.get("cooldown_until") or 0.0):
        return {"key": _key, "skipped": "already_clean"}
    _rec["consec_fail"] = 0
    _rec["cooldown_until"] = 0.0
    _rec["last_ok_at"] = _now
    _rec["last_reason"] = ""
    _rec["last_category"] = ""
    _d.setdefault("methods", {})[_key] = _rec
    _m422_save_cooldown(_d, path)
    return {"key": _key, "skipped": "", "reset": True,
            "total_fail": int(_rec.get("total_fail") or 0)}


def get_m422_cooldown_ledger(path: str | None = None) -> dict:
    """★422刀2：冷却账快照（只读拷贝；交付报告 / 巡检用，**不改盘**）。"""
    _d = _m422_load_cooldown(path)
    return {"version": _d.get("version"), "updated_at": _d.get("updated_at"),
            "methods": dict(_d.get("methods") or {}),
            "path": _m422_cooldown_path(path)}



def _m326_seed_from_trace(trace_path: str | None = None, dry_run: bool = True,
                          path: str | None = None) -> dict:
    """用派单留痕（`patch_dispatch_trace.jsonl`）**一次性**回填侧账。

    判据（可核、不猜）：一条 trace 记录里 `dispatched_verify_failed==1` 且
    `patch_ids` 恰好 1 个 ⇒ 该补丁 +1 次失败。只增不减（`max`），幂等可重跑。
    """
    _tp = trace_path or _m324_trace_path()
    _stat = {"trace_path": _tp, "lines": 0, "evidence_fails": 0,
             "patches_touched": [], "dry_run": bool(dry_run), "written": False}
    _ledger = _m326_load_fail_ledger(path)
    _acc: dict[str, int] = {}
    try:
        if os.path.isfile(_tp):
            with open(_tp, encoding="utf-8") as _fh:
                _lines = _fh.readlines()
            for _line in _lines:
                _line = _line.strip()
                if not _line:
                    continue
                _stat["lines"] += 1
                try:
                    _r = json.loads(_line)
                except (ValueError, TypeError) as _m360e:
                    # ★360刀3：补丁条目丢失 ⇒ 派单台账对不上
                    note_drop("patch_execution_dispatch._read_dispatch_state",
                              "bad_line", f"{_m360e}")
                    continue
                if not isinstance(_r, dict):
                    continue
                _ids = [str(_i) for _i in (_r.get("patch_ids") or []) if _i]
                _failed = int(_r.get("dispatched_verify_failed", 0) or 0)
                if _failed >= 1 and len(_ids) == 1:
                    _acc[_ids[0]] = _acc.get(_ids[0], 0) + _failed
                    _stat["evidence_fails"] += _failed
    except Exception as e:
        silent_exc(e, where="patch_execution_dispatch::_m326_seed_from_trace",
                   level="warning")
    for _pid, _n in sorted(_acc.items()):
        _rec = _ledger["patches"].get(_pid)
        if not isinstance(_rec, dict):
            _rec = {"fail_count": 0, "max_ever": 0, "first_at": time.time()}
        _rec["fail_count"] = max(int(_rec.get("fail_count", 0) or 0), int(_n))
        _rec["max_ever"] = max(int(_rec.get("max_ever", 0) or 0), int(_rec["fail_count"]))
        _rec["source"] = "trace_seed_326"
        _rec["updated_at"] = time.time()
        _ledger["patches"][_pid] = _rec
        _stat["patches_touched"].append({"patch_id": _pid, "fail_count": _rec["fail_count"]})
    if not dry_run and _acc:
        _stat["written"] = _m326_save_fail_ledger(_ledger, path)
    return _stat


def get_m326_fail_ledger(path: str | None = None) -> dict:
    """★326批刀1：侧账内容（只读拷贝），供报表/验收取数。"""
    _d = _m326_load_fail_ledger(path)
    return {"version": _d.get("version"), "patches": dict(_d.get("patches") or {})}


def _extract_def_name(code: str) -> str:
    """提取代码首个 def 名（与 PatchManager._m280_extract_def_name 同源）；无 def → 空串。"""
    if not code or not isinstance(code, str):
        return ""
    try:
        import re
        _m = re.search(r"^\s*(?:async\s+)?def\s+([A-Za-z_]\w*)\s*\(", code, re.MULTILINE)
        return _m.group(1) if _m else ""
    except Exception as e:
        silent_exc(e, where="nucleus.evolution.patch_execution_dispatch::_extract_def_name", level="debug")
        return ""


def is_fragment_to_full(patch: dict) -> bool:
    """★第295批刀5形态判据：original 是方法体片段（无 def）而 modified 是完整方法（含 def）。

    该形态应用到原方法体内会「再嵌一个 def」→ 结构破坏 → 判可疑，不派单。
    """
    _orig = patch.get("original_code") or ""
    _mod = patch.get("modified_code") or ""
    return (_extract_def_name(_orig) == "") and (_extract_def_name(_mod) != "")


#: ★第306批 刀4：**生命周期名** —— 静态图对它们结构性失明。
#:   实例化（`__init__`）、析构、上下文管理、启停框架钩子都由解释器/框架调用，
#:   源码里没有调用点 ⇒ 入边 0 是**图的盲区**，不是「没人依赖它」。
#:   这类方法的牵连半径**不可判定** ⇒ 一律转人工，绝不按 0 放行。
#: ★381刀7（T-381-分诊名表过宽）：**生命周期名表收窄**。改前 23 个名字里混着 run/start/setup/
#:   reset/init/initialize/on_* 等 —— 这些是**普通业务方法**，把它们当"生命周期"
#:   会让自动分诊对它们"结构性失明"（既不判死也不派单），等于给一堆活方法
#:   贴了免检标签。只保留**真正由框架/解释器调用**的：构造、析构、上下文、关闭、停止。
_LIFECYCLE_NAMES = frozenset((
    "__init__", "__new__", "__del__", "__post_init__",
    "__enter__", "__exit__", "__aenter__", "__aexit__",
    "close", "stop", "shutdown",
))

#: ★第306批 刀4：**受控试点首批白名单** —— 只有这 2 条 `refresh_runtime_params`
#:   进自动分诊（305 刀3 修正牵连闸后，13 条候选里实际可派的就是这 2 条；
#:   `__init__` 等生命周期名看似「入边 0」实为图盲区，属假安全）。
#:   白名单外的候选**不自动派单**，转人工评估后再放行。
PILOT_FIRST_BATCH = frozenset({
    ("organs/motor/PulseController.py", "refresh_runtime_params"),
    ("organs/motor/PulseCodeSandbox.py", "refresh_runtime_params"),
    # ★440刀2（扩面第 1 步，一次只加 1 条）：
    #   选它的理由：440 刀1 在这条上做过**真补丁真落地**（`except Exception: return []`
    #   → 补留痕），已过一遍「基线 >0 → 审批 → apply → 回测」，风险与证据都实测过。
    #   任何一次派单失败 ⇒ 立即移出本表并记 method_cooldown（见 441 的观察项）。
    ("organs/motor/PulseController.py", "_semantic_extract_keywords"),
})

#: ★第307批 刀3：**定位失败原因码** —— 305 刀3 起所有定位失败共用一句日志
#:   （「起点无法定位 ⇒ 转人工」），无法区分是图缺节点、宿主文件错位（Mixin 拆文件），
#:   还是压根没给 file 无法消歧。三种失败的处理方式完全不同：
#:     - no_node         ：图里没有这个节点 ⇒ 要补图/补扫描范围
#:     - file_mismatch   ：图里有同名方法但宿主文件不同 ⇒ 补丁 file 字段过时（Mixin/搬迁）
#:     - no_file         ：裸方法名 + 无 file ⇒ 补丁记录缺字段，无法消歧
LOCATE_FAIL_NO_NODE = "no_node"
LOCATE_FAIL_FILE_MISMATCH = "file_mismatch"
LOCATE_FAIL_NO_FILE = "no_file"

#: 三类失败的**进程内计数**（可读性优先，供每日派单日志一行汇总）
_LOCATE_FAIL_COUNTS: dict[str, int] = {
    LOCATE_FAIL_NO_NODE: 0,
    LOCATE_FAIL_FILE_MISMATCH: 0,
    LOCATE_FAIL_NO_FILE: 0,
    "file_mismatch_rescued": 0,
}


def get_locate_fail_counts() -> dict[str, int]:
    """★307刀3：三类定位失败的累计计数（只读副本，供报表/单测）。"""
    return dict(_LOCATE_FAIL_COUNTS)


def _m307_locate_fail_reason(qualified: str, file: str | None,
                             nodes: list) -> tuple[str, list]:
    """★307刀3：给「起点无法定位」分类并给出候选宿主文件。

    Returns: ``(reason_code, candidate_files[:3])``
    """
    _name = str(qualified or "").split(".")[-1]
    _cands = []
    for _n in nodes or []:
        if isinstance(_n, dict) and str(_n.get("name") or "") == _name:
            _cands.append(str(_n.get("file", "") or "").replace("\\", "/"))
    _files = sorted({x for x in _cands if x})
    if not _files:
        return LOCATE_FAIL_NO_NODE, []
    if not (file or "").strip():
        return LOCATE_FAIL_NO_FILE, _files[:3]
    # file 已给出：判定是否 mismatch（file 不在候选集）
    _file_norm = (file or "").replace("\\", "/").strip()
    if _file_norm not in _files:
        # ★315批刀4：二级兜底——同名只落唯一文件时按该唯一文件定位（唯一性约束，
        #   防止 332 次重名那类 __init__ 合并进起点）；跨多文件仍返 file_mismatch 转人工。
        if len(_files) == 1:
            _u = _files[0]
            _c = _LOCATE_FAIL_COUNTS.get("file_mismatch_rescued", 0) + 1
            _LOCATE_FAIL_COUNTS["file_mismatch_rescued"] = _c
            _module_logger.info(
                "[315刀4] file_mismatch 唯一类兜底救援: name=%s file=%s rescued=%s",
                _name, _file_norm, _u)
            return "file_mismatch_rescued", [_u]
        return LOCATE_FAIL_FILE_MISMATCH, _files[:3]
    # file 命中候选集 => 视为可定位（保持原 file_mismatch 标记语义，转人工复核）
    return LOCATE_FAIL_FILE_MISMATCH, _files[:3]


#: ★第305批 刀4：落盘调用图**读缓存**（对齐 DailyScheduler:573 既有口径
#:   「运行时消费者只读缓存，绝不现扫」）。304 刀5 在 select 循环里每条候选
#:   json.load 一次 3.1MB 图 ⇒ N×3MB 磁盘读，与该口径冲突。
_call_graph_cache: dict[str, Any] = {"path": None, "graph": None,
                                     "out_adj": None, "in_adj": None}


def load_call_graph_cache(force: bool = False,
                          graph_dir: str | None = None) -> dict[str, Any] | None:
    """装载最新**合格**落盘调用图（**带缓存**）；无合格图 ⇒ None。

    同时构建出边/入边邻接表（`out_adj` / `in_adj`），供牵连半径 BFS 使用。

    ★第312批 刀1：`graph_dir` 仅用于**隔离验证**（指向沙箱图目录，证守卫不改变读数）；
    生产调用方一律不传，走默认的 `<仓库根>/data/call_graph`。
    """
    global _call_graph_cache
    try:
        _root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        # ★第312批 刀1：图污染守卫（与 self_inspector 同一判据）—— 合成夹具（12 节点 / 4 文件）
        #   一旦排在最后，牵连闸的起点就定位不到 ⇒ 整池 blast=None 转人工（fail-closed 掐死闭环）。
        #   宁可用旧的真图，也不信新的假图。
        from nucleus.data.call_graph_guard import (
            format_rejected as _fmt_rej2,
        )
        from nucleus.data.call_graph_guard import (
            select_latest_graph as _sel_graph2,
        )
        _pick2 = _sel_graph2(graph_dir or os.path.join(_root, "data", "call_graph"))
        if _pick2.get("rejected"):
            _module_logger.warning(
                "[312刀1] 牵连闸图守卫：拒绝 %d 份不合格图（不当判据、也不删）: %s",
                len(_pick2["rejected"]), _fmt_rej2(_pick2["rejected"]))
        if not _pick2.get("ok"):
            return None
        _latest = _pick2["path"]
        if (not force and _call_graph_cache["path"] == _latest
                and _call_graph_cache["graph"] is not None):
            return _call_graph_cache["graph"]
        _gd = _pick2["graph"]
        _out_adj: dict[str, list[str]] = {}
        _in_adj: dict[str, list[str]] = {}
        for _e in (_gd.get("edges") or []):
            if isinstance(_e, dict) and _e.get("caller") and _e.get("callee"):
                _out_adj.setdefault(_e["caller"], []).append(_e["callee"])
                _in_adj.setdefault(_e["callee"], []).append(_e["caller"])
        _call_graph_cache = {"path": _latest, "graph": _gd,
                             "out_adj": _out_adj, "in_adj": _in_adj}
        return _gd
    except Exception as e:
        silent_exc(e, where="nucleus.evolution.patch_execution_dispatch::load_call_graph_cache", level="debug")
        return None


def _bfs_count(adj: dict[str, list[str]], starts: list[str], max_depth: int) -> int:
    """从起点集沿邻接表 BFS，返回可达节点数（不含起点自身）。"""
    _seen = set(starts)
    _frontier = list(starts)
    for _ in range(max(1, int(max_depth))):
        _next: list[str] = []
        for _nid in _frontier:
            for _nxt in adj.get(_nid, []):
                if _nxt not in _seen:
                    _seen.add(_nxt)
                    _next.append(_nxt)
        _frontier = _next
        if not _frontier:
            break
    return len(_seen) - len(set(starts))


def blast_radius_of(qualified: str, file: str | None = None,
                    max_depth: int = 3, direction: str = "in") -> int | None:
    """★第305批 刀3：牵连半径 —— 默认**入边方向（谁依赖我）**。

    304 刀5 的三处缺陷与本批修正：
      ① **方向错**：沿 caller→callee 出边 BFS ⇒ 度量的是「我依赖谁」，
         而改动风险的实际来源是「**谁依赖我**」⇒ 默认改 `direction="in"`（入边）。
      ② **缺名返回 0** ⇒ 调用方按「不拦」放行，把「查不到」当成「牵连小」（**假通过**）
         ⇒ 改为**返回 None**，调用方 `is None` 必须**转人工**。
      ③ **裸 name 起 BFS** ⇒ 同名方法跨文件合并，量到的是别人的半径
         ⇒ **起点消歧**：优先用 `file` + 方法名精确定位（补丁的 file/method 字段），
         其次要求 `Class.method` / `module.Class.method` 限定名；
         仅给裸 name 且无 file ⇒ 返回 None（消歧失败，转人工）。

    Returns: 可达节点数（不含起点）；**图缺失或起点无法确定 ⇒ None**（绝不返回 0 冒充「牵连小」）。
    """
    if not qualified or not isinstance(qualified, str):
        return None
    _gd = load_call_graph_cache()
    if not _gd:
        return None
    _nodes = _gd.get("nodes") or []
    _q = qualified.strip()
    # ★第306批 刀4：生命周期名 ⇒ 牵连不可判定（图的盲区，不是 0）
    if _q.split(".")[-1] in _LIFECYCLE_NAMES:
        _module_logger.info(
            "[306刀4] 生命周期名牵连不可判定 ⇒ 转人工: %s（file=%s）",
            _q, file or "-")
        return None
    _f = str(file or "").replace("\\", "/").strip()
    _name = _q.split(".")[-1]
    _starts: list[str] = []
    # 一级：文件 + 方法名（补丁的 file/method ⇒ 精确，不要求类限定，避免「饿死」）
    if _f and _name:
        for _n in _nodes:
            if not isinstance(_n, dict):
                continue
            if (str(_n.get("file", "") or "").replace("\\", "/") == _f
                    and str(_n.get("name") or "") == _name):
                _starts.append(_n.get("id"))
    # 二级：限定名（Class.method / module.Class.method）
    if not _starts and "." in _q:
        for _n in _nodes:
            if not isinstance(_n, dict):
                continue
            _nid = str(_n.get("id") or "")
            _qual = str(_n.get("qualname") or "")
            if _nid.endswith(_q) or _qual == _q or _qual.endswith("." + _q):
                _starts.append(_nid)
    if not _starts:
        # ★第307批 刀3：三类失败分原因码 + 可区分计数（不再共用一句日志）
        _reason, _cand_files = _m307_locate_fail_reason(_q, _f, _nodes)
        _LOCATE_FAIL_COUNTS[_reason] = _LOCATE_FAIL_COUNTS.get(_reason, 0) + 1
        _module_logger.info(
            "[307刀3] 起点无法定位 ⇒ 转人工: reason=%s name=%s file=%s 候选宿主=%s"
            "（累计 no_node=%d file_mismatch=%d no_file=%d）",
            _reason, _q, _f or "-", _cand_files or "-",
            _LOCATE_FAIL_COUNTS[LOCATE_FAIL_NO_NODE],
            _LOCATE_FAIL_COUNTS[LOCATE_FAIL_FILE_MISMATCH],
            _LOCATE_FAIL_COUNTS[LOCATE_FAIL_NO_FILE])
        return None
    _adj = _call_graph_cache.get("in_adj") if direction == "in" else _call_graph_cache.get("out_adj")
    if _adj is None:
        return None
    return _bfs_count(_adj, [str(_s) for _s in _starts if _s], max_depth)


# ===== ★325批刀1：危险关键字预检（**唯一实现**，生成侧与派单侧共用）=====
# 为什么放在这里而不是各写一份：沙箱黑名单是 `PulseCodeSandbox.DANGEROUS_KEYWORDS`，
# 抄第二份必然漂移。本模块已因 `is_fragment_to_full` 承担"派单口径单一真源"的角色。
#: ★326批刀4：**本仓可信代码惯用法登记册**（唯一真源，`_M325_IDIOM_KEYWORDS` 由它派生）。
#: 登记口径（每一条都要写"为什么它在本仓是惯用法"）——不写理由的一律不许登记，
#: 否则登记册会变成"把黑名单搬空"的后门。
TRUSTED_CODE_IDIOMS: dict[str, str] = {
    "getattr(": "热加载/配置读取惯用法：getattr(cfg,'X',default)，全仓数百处，非危险调用",
    "setattr(": "运行期参数回填惯用法：refresh_runtime_params 系补丁的常见写法",
    "delattr(": "属性清理惯用法：与 setattr 成对出现于状态复位路径",
    "open(": "文件 IO 惯用法：读写 data/ 下 jsonl/json，仓内各器官常规操作",
    "file(": "历史兼容写法（py2 遗留词法），仅作为字符串/老代码出现",
    "input(": "交互式输入惯用法：控制台脚本与工具入口",
    "raw_input(": "历史兼容写法（py2 遗留词法）",
    # ★328批刀4（小林拍板②）：**设计内危险**——不是"不危险"，是"危险但用途正当且已裁"。
    #   典型：`_safe_eval_arithmetic` 用 eval/compile 做算术表达式求值，这是它的**功能本身**，
    #   删掉就没功能了。登记只改归因（real→idiom），**不放宽任何拦截**：
    #   DANGEROUS_KEYWORDS 不动、would_block 仍为 True、sandbox_incompatible 仍为 True。
    "eval(": "设计内危险——算术沙箱按设计（_safe_eval_arithmetic；326刀6 发现，328刀4 登记）",
    "compile(": "设计内危险——算术沙箱按设计（同 eval(：先编译再求值，同一处代码路径）",
}

#: ★328批刀4：**设计内危险**子集（白名单里"明知危险但已裁可用"的那几条）。
#: 为什么单列一个集合而不是"看 reason 里有没有'设计内'字样"：
#:   判据必须是**显式标记**，不能靠在中文理由串里找关键字（铁律153：理由会被人改写，
#:   一旦措辞变了，分类就静默翻转，而且没人会发现）。
DESIGN_INTERNAL_IDIOMS = frozenset({"eval(", "compile("})

#: 旧名保持可用（325 及既有调用方按 frozenset 用），值**由登记册派生**，不重复维护
_M325_IDIOM_KEYWORDS = frozenset(TRUSTED_CODE_IDIOMS)


# ===== ★326批刀4：两通道判别标准（**只出方案与判别，不动拦截行为**）=====
# 背景（325刀1 实测）：沙箱 `_security_precheck` 是纯子串匹配，它面对的本来是
#   "不可信外部片段"；而派单把**本仓方法体整段**喂进去 ⇒ 84 条历史补丁命中 61 条
#   （72.62%），其中 getattr( 占 54 条、真逃逸 **2** 条。这是**口径错配**，不是生成质量问题。
# 本批定义两条通道的判别口径（可复算、不看主观）：
#   trusted_repo     ：补丁带 `file` 且该路径落在仓内、`modified_code` 可 AST 解析、
#                      且 `original_code` 非空（= 本仓方法体的替换重放）
#                      ⇒ 走**惯用法白名单**（`TRUSTED_CODE_IDIOMS`）解释命中
#   external_fragment：无 file / file 在仓外 / 原码为空（= 外部片段或整段新代码）
#                      ⇒ 走**黑名单**（沙箱 DANGEROUS_KEYWORDS，逐字同判据）
#   unparsed         ：AST 解析失败 ⇒ **按不可信处理**（fail-closed），不许"解析不了所以放行"
# 红线（本批明令）：`DANGEROUS_KEYWORDS` 不动、`_security_precheck` 不改、
#   `would_block` 判据不变 ⇒ **沙箱行为零变化**。本段只做归类与留痕。
CHANNEL_TRUSTED = "trusted_repo"
CHANNEL_EXTERNAL = "external_fragment"
CHANNEL_UNPARSED = "unparsed"


def _m326_repo_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def classify_code_channel(patch: dict, project_root: str | None = None) -> dict:
    """★326批刀4：判该补丁走**可信通道**还是**外部片段通道**（只读，不改任何字段）。

    判别只用三个可观测事实：file 是否落仓内、原码是否非空、`modified_code` 能否解析。
    每次判别都给 `reasons` 与 `untrusted_by`（可复算），不给"看起来像"这种话。

    ★第一版实现用"在理由字符串里找关键字"来判否定项 ⇒ `无 file 字段` 这类理由
      不含"仓外/不存在/为空"，被判成可信通道（实测 5 个样本里 3 个误判）。
      故改为**显式布尔标记**：每个判据命中即往 `untrusted_by` 追加一个码，
      有没有否定项一眼可数，不做字符串嗅探。
    """
    _root = os.path.abspath(project_root or _m326_repo_root())
    _p = patch if isinstance(patch, dict) else {}
    _file = str(_p.get("file") or "").replace("\\", "/").strip()
    _code = str(_p.get("modified_code") or "")
    _orig = str(_p.get("original_code") or "")
    _reasons: list[str] = []
    _untrusted: list[str] = []
    if not _file:
        _reasons.append("无 file 字段 ⇒ 无法证明是本仓方法体")
        _untrusted.append("no_file")
    else:
        _abs = os.path.abspath(os.path.join(_root, _file))
        try:
            _in_repo = os.path.commonpath([_root, _abs]) == _root
        except ValueError as _e:
            # 跨盘/不同 drive 时 commonpath 抛 ValueError ⇒ 记不可信（fail-closed）
            silent_exc(_e, where="patch_execution_dispatch::classify_code_channel 跨盘",
                       level="debug")
            _in_repo = False
        if not _in_repo:
            _reasons.append(f"file 落在仓外({_file}) ⇒ 外部片段")
            _untrusted.append("outside_repo")
        elif not os.path.isfile(_abs):
            _reasons.append(f"file 在仓内但文件不存在({_file}) ⇒ 不可信")
            _untrusted.append("file_missing")
        else:
            _reasons.append(f"file 落仓内且存在({_file})")
    if not _orig.strip():
        _reasons.append("original_code 为空 ⇒ 非「方法体替换」，按外部片段处理")
        _untrusted.append("no_original")
    else:
        _reasons.append("original_code 非空 ⇒ 属方法体替换")
    if _m325_ast_tokens(_code) is None:
        _reasons.append("modified_code AST 解析失败 ⇒ fail-closed 按不可信")
        return {"channel": CHANNEL_UNPARSED, "file": _file, "reasons": _reasons,
                "untrusted_by": _untrusted + ["unparsed"],
                "registry": "unparsed ⇒ 黑名单 + 不赦免",
                "judge": "沙箱 DANGEROUS_KEYWORDS（逐字同判据）"}
    if _untrusted:
        return {"channel": CHANNEL_EXTERNAL, "file": _file, "reasons": _reasons,
                "untrusted_by": _untrusted,
                "registry": "黑名单（DANGEROUS_KEYWORDS）",
                "judge": "沙箱 DANGEROUS_KEYWORDS（逐字同判据）"}
    return {"channel": CHANNEL_TRUSTED, "file": _file, "reasons": _reasons,
            "untrusted_by": [],
            "registry": f"惯用法白名单（TRUSTED_CODE_IDIOMS，{len(TRUSTED_CODE_IDIOMS)} 条）",
            "judge": "子串判据不变；命中且全属登记册 ⇒ 记 idiom，不算生成质量问题"}


def sandbox_channel_policy() -> dict:
    """★326批刀4：两通道判别标准（机器可读版；文档见
    `docs/路灯与星轨对话/施工预案/沙箱两通道判别标准_v1.md`）。

    **本函数只描述口径，不改变任何拦截行为**：`DANGEROUS_KEYWORDS` 原样、
    `_security_precheck` 原样、`would_block` 原样。
    """
    return {
        "version": "326.1",
        "channels": {
            CHANNEL_TRUSTED: {
                "criteria": ["patch.file 落在仓内且文件存在",
                             "patch.original_code 非空（方法体替换）",
                             "patch.modified_code 可 AST 解析"],
                "registry": f"TRUSTED_CODE_IDIOMS（{len(TRUSTED_CODE_IDIOMS)} 条，带理由登记）",
                "action": "命中且全属登记册 ⇒ class=idiom（不算生成质量问题）；"
                          "命中含非登记册真实调用 ⇒ class=real（真危险，转人工）",
            },
            CHANNEL_EXTERNAL: {
                "criteria": ["无 file 字段", "或 file 在仓外", "或 original_code 为空"],
                "registry": "沙箱 DANGEROUS_KEYWORDS（单一真源，不抄第二份）",
                "action": "子串命中即拦（与沙箱逐字同判据），无豁免、无解释",
            },
            CHANNEL_UNPARSED: {
                "criteria": ["modified_code AST 解析失败"],
                "registry": "同外部片段",
                "action": "fail-closed：按不可信处理，不许「解析不了所以放行」",
            },
        },
        "blacklist_unchanged": True,
        "interception_unchanged": True,
        "red_line": "本批不动 DANGEROUS_KEYWORDS、不改 _security_precheck、不改 would_block",
    }


def sandbox_keywords() -> list:
    """取沙箱黑名单（单一真源）。沙箱不可用时返回空表并留痕，绝不本地抄一份。"""
    try:
        from organs.motor.PulseCodeSandbox import PulseCodeSandbox as _S
        return list(getattr(_S, "DANGEROUS_KEYWORDS", []) or [])
    except Exception as e:
        silent_exc(e, where="patch_execution_dispatch::sandbox_keywords", level="debug")
        return []


def _m325_ast_tokens(code: str) -> set | None:
    """提取代码里的「真实标识符/调用」集合（**排除字符串字面量**）。

    返回 None = 解析失败（片段带缩进等），此时调用方一律按"不可判定"处理。
    """
    import ast as _ast
    import textwrap as _tw
    _src = code or ""
    for _cand in (_src, _tw.dedent(_src)):
        try:
            _tr = _ast.parse(_cand)
        except (SyntaxError, ValueError) as _m369_e:
            silent_exc(_m369_e, where="nucleus/evolution/patch_execution_dispatch.py:_m325_ast_tokens", level="debug")
            continue
        _toks: set = set()
        for _n in _ast.walk(_tr):
            if isinstance(_n, _ast.Attribute):
                _toks.add(_n.attr.lower())
            elif isinstance(_n, _ast.Name):
                _toks.add(_n.id.lower())
            elif isinstance(_n, _ast.Call):
                _f = _n.func
                if isinstance(_f, _ast.Name):
                    _toks.add(_f.id.lower() + "(")
                elif isinstance(_f, _ast.Attribute):
                    _toks.add(_f.attr.lower() + "(")
        return _toks
    return None


def scan_dangerous_keywords(code: str) -> dict:
    """扫补丁代码对沙箱黑名单的命中，并区分三类。

    为什么必须区分：沙箱 `_security_precheck` 是**纯子串匹配**
    （`keyword.lower() in code.lower()`），它面对的是"不可信外部片段"；而派单把
    **本仓方法体整段**喂进去 ⇒ 本仓合法的 `getattr(cfg,'X',d)` 热加载惯用法、甚至
    PulseSkin 那种"把危险关键字写成字符串清单"的代码都会命中。
    实测 84 条历史补丁：命中 61 条（72.6%），`getattr(` 占 54 条、真逃逸模式 **0** 条
    —— 这不是生成质量问题，是**口径错配**（报告已如实申报）。

    返回：
      sandbox_blocked  子串命中的关键字（= 沙箱一定会拦的，判据与沙箱逐字一致）
      real_calls       去掉字符串字面量后仍在真实调用位的关键字
      literal_only     命中全部来自字符串字面量/注释
      idiom_only       命中全部属本仓合法惯用法
      class            none | idiom | literal | real
      would_block      沙箱是否必然拦截（子串命中即 True）
    """
    _kw = sandbox_keywords()
    _low = str(code or "").lower()
    _blocked = [_k for _k in _kw if str(_k).lower() in _low]
    if not _blocked:
        return {"sandbox_blocked": [], "real_calls": [], "literal_only": False,
                "idiom_only": False, "class": "none", "would_block": False}
    _toks = _m325_ast_tokens(code)
    if _toks is None:
        # 解析失败 ⇒ 不可判定：只报子串命中，不猜"真危险"
        return {"sandbox_blocked": _blocked, "real_calls": [], "literal_only": False,
                "idiom_only": False, "class": "unparsed", "would_block": True}
    _real = []
    for _k in _blocked:
        _probe = str(_k).lower()
        _bare = _probe.rstrip("(").rstrip(".")
        if _probe.endswith("("):
            if _probe in _toks:
                _real.append(_k)
        elif _bare in _toks:
            _real.append(_k)
    _idiom = [k for k in _blocked if k in _M325_IDIOM_KEYWORDS]
    # ★分类顺序很重要：`getattr(` 既是**真实调用**又是**本仓合法惯用法**，
    #   先判"real"会把它误报成生成质量问题（实测 84 条里 54 条这样）。
    #   口径：非惯用法的真实调用才算 real；惯用法真实调用记 idiom；只在字符串里出现记 literal。
    _non_idiom_real = [k for k in _real if k not in _M325_IDIOM_KEYWORDS]
    if _non_idiom_real:
        _class = "real"
    elif _real:
        _class = "idiom"
    elif _idiom:
        _class = "literal"
    else:
        _class = "literal"
    # ★328批刀4：把 idiom 再分两档，让"本仓惯用法"与"设计内危险"在读数上不可混谈。
    #   repo_idiom       = 热加载/IO 这类**本来就不危险**的写法；
    #   design_internal  = **真危险但已裁**（eval/compile 做算术求值）——它仍然是危险调用，
    #                      所以 sandbox_incompatible 保持 True、派单照旧转人工。
    _di_used = [k for k in _real if k in DESIGN_INTERNAL_IDIOMS]
    _repo_used = [k for k in _real if k in _M325_IDIOM_KEYWORDS
                  and k not in DESIGN_INTERNAL_IDIOMS]
    _scope = ("design_internal" if (_di_used and not _repo_used)
              else ("mixed" if (_di_used and _repo_used)
                    else ("repo_idiom" if _repo_used else "")))
    return {"sandbox_blocked": _blocked, "real_calls": _real,
            "literal_only": (not _real and not _idiom),
            "idiom_only": _class == "idiom", "class": _class,
            "idiom_scope": _scope,
            "design_internal_calls": _di_used,
            "repo_idiom_calls": _repo_used,
            "would_block": True}


def registry_boundary_check() -> dict:
    """★328批刀4：登记册边界自检 —— 白名单里**允许**放什么、不许放什么。

    旧语义（326）是「real 类**永不**进白名单」，表达的是一个绝对禁令；
    328 小林拍板②后语义改成：
        **非设计内 real 永不进白名单；设计内 real 可进，但必须显式登记在
        `DESIGN_INTERNAL_IDIOMS` 且 reason 带"设计内危险"前缀。**

    这条不是文字承诺，是可复算的三项检查：
      1. `DESIGN_INTERNAL_IDIOMS` 每条都必须在 `TRUSTED_CODE_IDIOMS` 里（登记不自洽 ⇒ 空挂）；
      2. 每条设计内登记的 reason 必须以"设计内危险"开头（**归因口径统一**）；
      3. `eval(` / `compile(` 之外，不允许出现"没有对应登记的 design_internal"——
         反向也查一遍：登记册里 reason 带"设计内危险"的，必须在 `DESIGN_INTERNAL_IDIOMS` 里
         （防止有人用改理由的方式偷偷把某条升成设计内）。
    """
    _missing = sorted(k for k in DESIGN_INTERNAL_IDIOMS if k not in TRUSTED_CODE_IDIOMS)
    _bad_reason = sorted(k for k in DESIGN_INTERNAL_IDIOMS
                         if not str(TRUSTED_CODE_IDIOMS.get(k) or "").startswith("设计内危险"))
    # 反向：理由里自称设计内、却不在显式集里 ⇒ 视为"偷渡"，同样算违规
    _smuggled = sorted(k for k, v in TRUSTED_CODE_IDIOMS.items()
                       if "设计内" in str(v or "") and k not in DESIGN_INTERNAL_IDIOMS)
    _ok = (not _missing) and (not _bad_reason) and (not _smuggled)
    return {
        "ok": _ok,
        "criteria_version": "328.registry_boundary.v1",
        "idiom_registry_n": len(TRUSTED_CODE_IDIOMS),
        "design_internal_n": len(DESIGN_INTERNAL_IDIOMS),
        "design_internal": sorted(DESIGN_INTERNAL_IDIOMS),
        "missing_from_registry": _missing,
        "bad_reason_prefix": _bad_reason,
        "smuggled_without_explicit_set": _smuggled,
        "invariant": ("非设计内 real 永不进白名单；设计内 real 可进且须显式登记"
                      "（拦截行为不因登记改变）"),
    }


#: ★365刀A2：派单侧预筛分档计数（按**调用次数**计，不去重；只增不重置）
_M365_PREJ: dict = {}


def get_m365_sandbox_prefilter_stats() -> dict:
    """★365刀A2：读派单侧沙箱预筛的分档分布（只读拷贝）。

    口径：按**判定调用次数**累计，同一补丁被多处闸门各判一次就计多次
    —— 这是"决策分布"，不是"补丁分布"，两者不可混用（铁律155）。
    """
    return dict(_M365_PREJ)


def _m365_two_channel_on() -> bool:
    """派单侧预筛两通道口径开关（`ENABLE_SANDBOX_PREFILTER_TWO_CHANNEL`，默认 True）。

    读不到配置 ⇒ True（与 `_m363_pending_graded_on` 同族口径：任务书要求的开启态），
    但**留痕**——不把"配置读不到"静默当成"默认开"。
    """
    try:
        import config as _cfg365
        return bool(getattr(_cfg365, "ENABLE_SANDBOX_PREFILTER_TWO_CHANNEL", True))
    except Exception as e:
        silent_exc(e, where="patch_execution_dispatch::_m365_two_channel_on",
                   level="warning")
        return True


def _m365_prefilter_tier(scan: dict) -> tuple:
    """★365刀A2：把 `scan_dangerous_keywords` 的分类翻成「是否预拦 + 档位」。

    口径（365 任务书 A2 施工要点①；沙箱 `_security_precheck`/`DANGEROUS_KEYWORDS`/
    `would_block` 判据**零改动**）：
      clean           —— 无命中                        ⇒ 不预拦
      idiom / literal —— 本仓惯用法 / 仅字面量          ⇒ **不预拦，交沙箱终判**
      repo_idiom      —— 同上（`idiom_scope` 细档）     ⇒ 不预拦
      design_internal —— eval/compile 设计内危险        ⇒ **维持预拦**
      mixed           —— 设计内 + 本仓惯用法混用         ⇒ 维持预拦（只加严）
      real            —— 非惯用法真实调用               ⇒ 预拦转人工
      unparsed        —— AST 解析失败                   ⇒ 预拦（fail-closed）

    Returns: ``(pre_block: bool, tier: str)``
    """
    if not isinstance(scan, dict):
        return True, "unparsed"
    _cls = str(scan.get("class") or "none")
    _scope = str(scan.get("idiom_scope") or "")
    if _cls == "none":
        return False, "clean"
    if _cls == "unparsed":
        return True, "unparsed"
    if _cls == "real":
        return True, "real"
    if _scope in ("design_internal", "mixed"):
        return True, _scope
    if _cls in ("idiom", "literal"):
        return False, (_scope or _cls)
    # 未知 class ⇒ fail-closed（不猜"放行"）
    return True, f"unknown:{_cls}"


# ===== ★468批刀3：生成侧标复核（325 打的标与 365 两通道口径分裂）=====
def _m468_recheck_flagged_on() -> bool:
    """`ENABLE_M468_SANDBOX_FLAG_RECHECK`（缺省 True）。

    关 ⇒ `is_sandbox_incompatible` 对 `sandbox_incompatible=True` 的补丁
    直接返 True（468 前行为）。
    """
    try:
        import config as _c468d
        return bool(getattr(_c468d, "ENABLE_M468_SANDBOX_FLAG_RECHECK", True))
    except Exception as _e468d:
        silent_exc(_e468d,
                   where="patch_execution_dispatch::_m468_recheck_flagged_on",
                   level="warning")
        return True


#: 被刀3 放行的 tier 计数（供漏斗/自检读数）
_M468_RECHECK_RELEASED: dict = {}



def is_sandbox_incompatible(patch: dict) -> bool:
    """该补丁是否**结构性**无法通过沙箱（子串黑名单必拦）。

    只读；兼容老补丁（无 `sandbox_incompatible` 字段时现算一次，不写回）。
    """
    if not isinstance(patch, dict):
        return False
    if patch.get("sandbox_incompatible") is True:
        # ★468刀3：生成侧 325刀1 用**原始 would_block** 打标
        #   （`PatchManager.save_pending_patch` L3688），而 365刀A2 的两通道放行
        #   只在「字段缺失、现算」那条路上生效 ⇒ 入队时打过标的补丁被这一行
        #   短路，365 对 idiom 的放行**对它们完全失效**。
        #   实证：`_schedule_next_beat` 的补丁 `danger_keyword_class='idiom'`、
        #   `sandbox_blocked_keywords=['getattr(']`，却 `sandbox_incompatible=True`
        #   ⇒ 派单侧一律转人工。而加「重入守卫」的天然写法就是
        #   `getattr(self, "_in_progress", False)` —— 生成什么就挡什么。
        if _m468_recheck_flagged_on() and _m365_two_channel_on():
            try:
                _scan468 = scan_dangerous_keywords(
                    patch.get("modified_code") or patch.get("original_code") or "")
                _pre468, _tier468 = _m365_prefilter_tier(_scan468)
                if not _pre468:
                    _M468_RECHECK_RELEASED[_tier468] = int(
                        _M468_RECHECK_RELEASED.get(_tier468, 0)) + 1
                    _module_logger.info(
                        "[468刀3] 生成侧标已过期（两通道判 %s 放行）: patch=%s method=%s",
                        _tier468, str(patch.get("id", ""))[:16],
                        str(patch.get("method") or ""))
                    return False
            except Exception as _e468s:
                silent_exc(_e468s,
                           where="patch_execution_dispatch::468 生成侧标复核",
                           level="warning")
        return True
    if patch.get("sandbox_incompatible") is False:
        return False
    _code = patch.get("modified_code") or patch.get("original_code") or ""
    if not _code:
        return False
    _scan = scan_dangerous_keywords(_code)
    # ★365刀A2：两通道分类。开关关闭 ⇒ 复现旧口径（子串命中即 would_block 全预拦）
    if _m365_two_channel_on():
        _pre_block, _tier = _m365_prefilter_tier(_scan)
    else:
        _pre_block = bool(_scan.get("would_block"))
        # 旧口径下"没命中"仍是 clean（否则统计里会出现 legacy:would_block=不拦 的怪读数）
        _tier = "legacy:would_block" if _pre_block else "clean"
    _M365_PREJ[_tier] = int(_M365_PREJ.get(_tier, 0)) + 1
    if _pre_block:
        _module_logger.debug(
            "[365刀A2] 沙箱预筛拦截 tier=%s class=%s blocked=%s",
            _tier, _scan.get("class"),
            ",".join(_scan.get("sandbox_blocked") or []))
    else:
        _module_logger.info(
            "[365刀A2] 沙箱预筛放行（交沙箱终判） tier=%s class=%s blocked=%s",
            _tier, _scan.get("class"),
            ",".join(_scan.get("sandbox_blocked") or []))
    return bool(_pre_block)


#: ★363刀A2：pending 分级进候选门槛（裁决一已批准，不回谈）
PENDING_GRADED_TRUST_MIN = 40      # trust_score ≥ 40
PENDING_GRADED_BLAST_MAX = 1       # 牵连半径 ≤ 1（与 select_patch_for_execution 同档）
#: 「已复核通过」的实证口径：**没有 reviewed 字段**，以副本验证通过的
#: `status == "runtime_verified"` 为准（未验证的 pending 条目一律不进）。
PENDING_GRADED_OK_STATUS = ("runtime_verified",)
#: 本进程内拒收分布（只增不重置，便于归因）
_M363_PENDING_REJ: dict = {}


def get_m363_pending_rej() -> dict:
    """★363刀A2：读 pending 分级候选的拒收分布（只读拷贝）。"""
    return dict(_M363_PENDING_REJ)


def _m363_pending_graded_on() -> bool:
    """pending 分级候选总开关（`ENABLE_PENDING_GRADED_CANDIDATE`，默认 True）。

    读不到配置 ⇒ True（与既有 O3 老化开关同一族口径：任务书要求开启态）。
    """
    try:
        import config as _cfg
        return bool(getattr(_cfg, "ENABLE_PENDING_GRADED_CANDIDATE", True))
    except Exception as e:
        silent_exc(e, where="patch_execution_dispatch::_m363_pending_graded_on",
                   level="warning")
        return True


def _m363_pending_pilot_only() -> bool:
    """是否仍守 306刀4 受控试点白名单（`PENDING_GRADED_PILOT_ONLY`，默认 True）。

    ★不默认绕过：白名单是 306 批刻意留的最窄边界，本刀只接通「达标⇒进候选」，
    不在同一次改动里顺手放宽安全闸。
    """
    try:
        import config as _cfg
        return bool(getattr(_cfg, "PENDING_GRADED_PILOT_ONLY", True))
    except Exception as e:
        silent_exc(e, where="patch_execution_dispatch::_m363_pending_pilot_only",
                   level="warning")
        return True


def _m363_is_o3_row(patch: dict) -> bool:
    """O3（判死类）判定 —— 与 `PatchManager._m339_is_o3` **同源口径**，优先直接复用。

    取不到 PatchManager 时用本地同构判据兜底，并在日志留痕（绝不静默换判据）。
    """
    if not isinstance(patch, dict):
        return False
    try:
        from nucleus.reasoning.PatchManager import PatchManager as _PM
        return bool(_PM._m339_is_o3(patch))
    except Exception as _e363:
        # ★不得纯 pass：判据换了来源必须留痕，否则「口径不一致」永远发现不了
        silent_exc(_e363, where="patch_execution_dispatch::_m363_is_o3_row(本地兜底)",
                   level="warning")
    if patch.get("o3_dead_code") is True:
        return True
    if str(patch.get("source") or "") in ("o3_open_gate", "o3"):
        return True
    return str(patch.get("issue_type") or "") in ("dead_code", "dead_code_candidate")


def select_pending_candidates(pending_rows: list, limit: int = 1,
                              max_blast_radius: int = PENDING_GRADED_BLAST_MAX,
                              pilot_only: bool = True) -> list:
    """★363刀A2：从 pending 池挑「达标」条目补进自动候选（纯函数，只读不改字段）。

    门槛（fail-closed，任一不满足即退回人工队列）：
      1. 非 O3（`_m363_is_o3_row`）⇒ O3 强制人工，与 A1 专用口分离；
      2. `status == runtime_verified`（已复核通过的实证口径）；
      3. `risk_level == 低`；
      4. `trust_score >= 40`；
      5. 非「片段→完整」形态（`is_fragment_to_full`）；
      6. 非沙箱结构性必败（`is_sandbox_incompatible`）；
      7. 牵连半径**可判定**且 ≤ 1（`blast_radius_of` 返回 None ⇒ 转人工）；
      8. `pilot_only=True` 时仍守 306刀4 首批试点白名单。

    ★不改 history 既有选择逻辑：本函数只作为**候选补充**来源被调用。
    """
    if not isinstance(pending_rows, list):
        return []
    _rej: dict = {"o3": 0, "status": 0, "risk": 0, "trust": 0,
                  "fragment": 0, "sandbox": 0, "blast_unknown": 0,
                  "blast_over": 0, "not_pilot": 0, "passed": 0}
    _scoped: list = []
    for _p in pending_rows:
        if not isinstance(_p, dict):
            continue
        if _m363_is_o3_row(_p):
            _rej["o3"] += 1
            continue
        if str(_p.get("status") or "") not in PENDING_GRADED_OK_STATUS:
            _rej["status"] += 1
            continue
        if _p.get("risk_level") not in ("低", "low"):
            _rej["risk"] += 1
            continue
        try:
            _trust = float(_p.get("trust_score", 0) or 0)
        except (TypeError, ValueError) as _te363:
            _trust = 0.0
            # ★不得纯 assign：解析不出来与「就是 0 分」处置动作不同（前者要修数据）
            _module_logger.info(
                "[363A2] trust_score 不可解析 ⇒ 按 0 处理并转人工: patch=%s 值=%r err=%s",
                str(_p.get("id", ""))[:16], _p.get("trust_score"), _te363)
        if _trust < PENDING_GRADED_TRUST_MIN:
            _rej["trust"] += 1
            continue
        if is_fragment_to_full(_p):
            _rej["fragment"] += 1
            continue
        if is_sandbox_incompatible(_p):
            _rej["sandbox"] += 1
            continue
        _br = blast_radius_of(str(_p.get("method") or ""), file=str(_p.get("file") or ""))
        if _br is None:
            _rej["blast_unknown"] += 1
            _module_logger.info(
                "[363A2] 牵连不可判定 ⇒ 转人工: patch=%s method=%s",
                str(_p.get("id", ""))[:16], str(_p.get("method") or ""))
            continue
        if _br > max_blast_radius:
            _rej["blast_over"] += 1
            continue
        if pilot_only:
            _key = (str(_p.get("file") or "").replace("\\", "/"),
                    str(_p.get("method") or ""))
            if _key not in PILOT_FIRST_BATCH:
                _rej["not_pilot"] += 1
                _module_logger.info(
                    "[363A2] 达标但非首批试点 ⇒ 转人工: patch=%s method=%s",
                    str(_p.get("id", ""))[:16], _key[1])
                continue
        _scoped.append(_p)
    _rej["passed"] = len(_scoped)
    for _k, _v in _rej.items():
        _M363_PENDING_REJ[_k] = _M363_PENDING_REJ.get(_k, 0) + _v
    _scoped.sort(key=lambda p: -(float(p.get("trust_score", 0) or 0)))
    return _scoped[:limit]


def _m363_read_pending_rows(project_root: str | None = None) -> list:
    """★363刀A2：读 pending 池（复用 `_m335_pending_path`；读失败返回空列表并留痕）。"""
    try:
        _path = _m335_pending_path(project_root, None)
        if not os.path.isfile(_path):
            return []
        import json as _json
        with open(_path, encoding="utf-8") as _f:
            _rows = _json.load(_f)
        if isinstance(_rows, dict):
            _rows = _rows.get("patches") or []
        return _rows if isinstance(_rows, list) else []
    except Exception as e:
        silent_exc(e, where="patch_execution_dispatch::_m363_read_pending_rows",
                   level="warning")
        return []


def select_patch_for_execution(patch_history: list, limit: int = 1,
                               max_blast_radius: int = 1,
                               pilot_only: bool = True) -> list:
    """从 patch_history 选「status=runtime_verified 且 risk=低」的补丁（低风险优先）。

    纯函数（便于隔离单测）；只读，不改任何字段。
    ★第295批刀5：先跑形态判据回扫，「片段→完整」（嵌套 def）补丁过滤掉，不派单。
    ★第304批刀5：再查**牵连半径**（读落盘调用图）—— 牵连节点数 > `max_blast_radius`
      者**不入队、转人工**（自动分诊的前置依赖；图缺失时 blast=0 ⇒ 按「不拦」处理，零回归）。
    ★第306批刀4：`pilot_only=True` 时再按**受控试点首批白名单**收敛（只放 2 条
      `refresh_runtime_params`）。自动分诊的首批刻意不给「全池放行」——
      305 修正牵连闸后 13 条候选里真正可派的就这 2 条，其余要么牵连不可判定，
      要么候选本身就是生命周期名。`pilot_only=False` 仅供人工复核/单测显式越权使用。
    """
    if not isinstance(patch_history, list):
        return []
    _cands = [p for p in patch_history if isinstance(p, dict)
              and p.get("status") == "runtime_verified"
              and p.get("risk_level") in ("低", "low")]
    # ★第298批刀3：is_fragment_to_full 为 select 永久排除项（非首批边界）——
    #   即使后续放宽到 approved（71条），片段→完整结构损坏补丁（含2条problem_fixed=True）也绝不派单。
    _safe = [p for p in _cands if not is_fragment_to_full(p)]
    # ★325批刀1：**结构性必败**的补丁不派单（沙箱子串黑名单必拦）。
    #   凭据：324刀0 实测 12:38—17:38 六圈同一 patch_1788891582_6ecc 全失败，
    #   而它的 modified_code 是合法的 `getattr(_cfg,'RUNTIME_PARAMS',{})` 热加载惯用法
    #   —— 派六次就失败六次，纯浪费。这类**转人工**，不再自动重试（不改沙箱判据）。
    _m325_skip = []
    _safe2 = []
    for _p in _safe:
        if is_sandbox_incompatible(_p):
            _m325_skip.append(_p)
            _module_logger.info(
                "[325刀1] 沙箱预检必拦 ⇒ 转人工(不派单): patch=%s method=%s kw=%s",
                str(_p.get("id", ""))[:16], str(_p.get("method") or ""),
                ",".join((scan_dangerous_keywords(
                    _p.get("modified_code") or _p.get("original_code") or ""
                ).get("sandbox_blocked") or [])[:4]))
            continue
        _safe2.append(_p)
    if _m325_skip:
        _M325_DISPATCH_REJ["sandbox_incompatible"] = len(_m325_skip)
    _safe = _safe2
    # ★第304批刀5：牵连半径闸门（> max_blast_radius ⇒ 转人工，不自动派单）
    _scoped = []
    for _p in _safe:
        _m = str(_p.get("method") or "")
        _f = str(_p.get("file") or "")
        # ★第305批刀3：入边方向（谁依赖我）；**None = 不可判定 ⇒ 转人工**（禁止当 0 放行）
        _br = blast_radius_of(_m, file=_f)
        if _br is None:
            _module_logger.info(
                "[305刀3] 牵连不可判定（图缺/起点未定位）⇒ 转人工: patch=%s method=%s file=%s",
                str(_p.get("id", ""))[:16], _m, _f or "-")
            continue
        if _br > max_blast_radius:
            _module_logger.info(
                "[304刀5] 牵连半径超限转人工: patch=%s method=%s blast=%d > %d",
                str(_p.get("id", ""))[:16], _m, _br, max_blast_radius)
            continue
        _scoped.append(_p)
    # ★第306批刀4：受控试点首批白名单（只放两个 refresh_runtime_params）
    if pilot_only:
        _pilot = []
        for _p in _scoped:
            _key = (str(_p.get("file") or "").replace("\\", "/"),
                    str(_p.get("method") or ""))
            if _key in PILOT_FIRST_BATCH:
                _pilot.append(_p)
            else:
                _module_logger.info(
                    "[306刀4] 非首批试点 ⇒ 转人工: patch=%s method=%s",
                    str(_p.get("id", ""))[:16], _key[1])
        _scoped = _pilot
    # 低风险优先；同风险按 trust_score 降序
    _scoped.sort(key=lambda p: (
        0 if p.get("risk_level") in ("低", "low") else 1,
        -(float(p.get("trust_score", 0) or 0))))
    return _scoped[:limit]


#: ★325批刀1：本批派单侧的拒收分布（只增不重置，便于一次运行内归因）
_M325_DISPATCH_REJ: dict = {}


def get_m325_dispatch_rej() -> dict:
    """★325批刀1：读本进程内派单拒收分布（只读拷贝）。"""
    return dict(_M325_DISPATCH_REJ)


#: ★第311批 刀1：自动分诊的「高置信」门槛（历史 trust_score 实测取值 30/40/45/50/80）
# ★338刀4：生成侧证据门版本。生成侧填充与派单侧校验**同源同版**——
#   否则生成侧填了、派单侧不认，又会回到“各算各的”。
_M338_EVIDENCE_VERSION = "338.d4.v1"
_M338_RISK_OK = ("低", "low", "中", "medium", "高", "high")


def _m338_evidence_gate_on() -> bool:
    """证据门开关（配置不可读 ⇒ 关，不猜）。

    ★铁律156：门禁类禁静默降级。这里读不到开关时**默认关**是有意的：
    证据门是“增加报警”型改动，靠不住时宁可不生效，也不能把派单全部阻死。
    """
    try:
        import config as _cfg_ev

        return bool(getattr(_cfg_ev, "ENABLE_PATCH_EVIDENCE_GATE", False))
    except Exception as _e:
        silent_exc(_e, where="patch_execution_dispatch::_m338_evidence_gate_on", level="debug")
        return False


def _m338_derive_evidence(patch: dict) -> dict:
    """从补丁自身**可复算**的字段派生三要素证据。

    为何要“基据”而不只是“值”：337刀1 查清只剩 8 条未应用候选全不合格，
    而 `fcef` 之所以成为“池里唯一合格者”，根因是**没有人能回答“这个值凭什么”**。
    所以每一项都必须带 `basis` + `source`，并且下面三种情形算“没证据”：
      * risk 只有 LLM 自评（无 issue_type 可复算）；
      * trust 是恒 70 默认值（零信息量）；
      * blast 不可判定（方法名未入图 / 无 file 消歧）。
    """
    _it = str(patch.get("issue_type") or "").strip()
    _risk = str(patch.get("risk_level") or "").strip()
    _m = str(patch.get("method") or "")
    _f = str(patch.get("file") or "")
    _ev: dict = {"evidence_version": _M338_EVIDENCE_VERSION,
                 "risk": None, "trust": None, "blast": None}
    if _risk in _M338_RISK_OK and _it:
        _ev["risk"] = {"value": _risk, "basis": f"issue_type={_it}",
                       "source": "_m280_risk_by_issue_type"}
    elif _risk in _M338_RISK_OK:
        _ev["risk"] = {"value": _risk,
                       "basis": "无 issue_type（只有 LLM 自评分，不可复算）",
                       "source": "llm_self_report"}
    try:
        _t = float(patch.get("trust_score"))
    except (TypeError, ValueError) as _te338:
        _module_logger.debug(
            "[338刀4] trust_score 非数值，证据记 None: %s: %s",
            type(_te338).__name__, _te338)
        _t = None
    if _t is not None and float(_t) != 70.0:
        _ev["trust"] = {"value": _t,
                       "basis": "issue_type=%s 分值（非恒 70 默认）" % (_it or "-"),
                       "source": "_m280_trust_by_issue_type"}
    elif _t is not None:
        _ev["trust"] = {"value": _t, "basis": "恒 70 默认值（零信息量）",
                       "source": "default"}
    _br = blast_radius_of(_m, file=_f) if _m else None
    if _br is not None:
        _ev["blast"] = {"value": int(_br),
                        "basis": f"method={_m} file={_f} 入边BFS(depth=3)",
                        "source": "blast_radius_of"}
    return _ev


def _m338_evidence_ok(patch: dict) -> tuple:
    """证据三要素是否**各自可复算**。

    Returns:
        (ok: bool, reason: str, evidence: dict)
        reason 取值：ok / derived_legacy / 缺哪一项 / 证据不可复算
    """
    _ev = patch.get("patch_evidence")
    if not isinstance(_ev, dict):
        # 存量补丁无证据字段：同源派生一次（**只读，不回写存储**）
        _ev = _m338_derive_evidence(patch)
        _legacy = True
    else:
        _legacy = False
    _miss = [k for k in ("risk", "trust", "blast") if not isinstance(_ev.get(k), dict)]
    if _miss:
        return False, "证据缺 {}".format(",".join(_miss)), _ev
    if str((_ev.get("risk") or {}).get("source")) == "llm_self_report":
        return False, "risk 仅 LLM 自评（无 issue_type 可复算）", _ev
    if str((_ev.get("trust") or {}).get("source")) == "default":
        # ★381刀6（T-381-哨兵漂移）：数字从 config 取，别再写死 70（默认值已改 40）。
        return False, (f"trust 为恒 {_m381_trust_sentinel():.0f} 默认（零信息量）"), _ev
    return True, ("derived_legacy" if _legacy else "ok"), _ev


AUTO_TRIAGE_MIN_TRUST = 40.0


def _m381_trust_sentinel() -> float:
    """★381刀6（T-381-哨兵漂移）：trust 的**默认值哨兵** —— 读 config，不写死。

    病根：拒绝理由把"恒 70 默认值"写死在文案里，而默认值早已改成 40
    ⇒ 哨兵认不出"这就是默认值"，两种后果都错：要么放过零信息条目，
    要么给出指向错误数字的告警。读 config 才能跟着默认值一起漂。
    """
    try:
        import config as _c381
        return float(getattr(_c381, "AUTO_TRIAGE_TRUST_DEFAULT", 70.0))
    except Exception as _e:
        silent_exc(_e, where="patch_execution_dispatch::_m381_trust_sentinel", level="debug")
        return 70.0


def select_for_auto_triage(patch_history: list, limit: int = 1,
                           max_blast_radius: int = 1) -> list:
    """★第311批 刀1：**高置信 · 低风险**自动分诊池（单批硬上限 1 条）。

    与 `select_patch_for_execution` 的区别只有一处：**不再用 2 条白名单**，
    改用可解释的高置信规则 —— 306 的首批白名单是「先证明能跑通」的临时边界，
    本批把边界升级成规则，池子才不会长期停在 2 条。

    硬约束（全部为「不可判定 ⇒ 转人工」）：
      * `status=runtime_verified` 且 `risk_level` 低；
      * 非 `is_fragment_to_full`（片段→完整 = 嵌套 def 风险）；
      * `trust_score >= AUTO_TRIAGE_MIN_TRUST`；
      * 方法名非生命周期名（`_LIFECYCLE_NAMES`：构造/析构/启停，图上结构性失明）；
      * `blast_radius_of` 可判定且 `<= max_blast_radius`（`None` 一律转人工）；
      * `limit` 硬上限 1（自动分诊只做「一次一条」，不做批量放行）。
    """
    try:
        _lim = min(1, int(limit))
    except (TypeError, ValueError) as _le:
        _module_logger.debug("[311刀1] limit 非整数，按 1 处理: %s: %s", type(_le).__name__, _le)
        _lim = 1
    if _lim <= 0 or not isinstance(patch_history, list):
        return []
    _out: list = []
    # ★337批刀1：新增 applied / cap 两档拒收（方向A/B 各一档），拒收分布仍对外可见
    _rej = {"status": 0, "risk": 0, "morph": 0, "trust": 0,
            "lifecycle": 0, "blast": 0, "applied": 0, "cap": 0,
            "evidence": 0}   # ★338刀4：证据不齐⇒转人工
    # ★337批刀1（方向B）：侧账只读一次（与派单主流程同源，避免每条候选各读一次盘）
    _m337_ledger = _m326_load_fail_ledger()
    for _p in patch_history:
        if not isinstance(_p, dict):
            continue
        _status = _p.get("status")
        # ★315批刀5：小林裁定——approved 低风险（risk∈{低,low} 且 trust≥阈值）纳入自动分诊池；
        #   其余非 runtime_verified 的 approved（高风险）及所有其它状态仍转人工。
        if _status not in ("runtime_verified", "approved"):
            _rej["status"] += 1
            continue
        # ★337批刀1（方向A）：**已应用**的补丁不再进自动派单池。
        #   实测病灶：patch_llm_1791967240_fcef 的 `applied=true`，却每圈被选中，
        #   侧账 fail_count 2→7 越锁越死，其余 12 条候选零机会——根因就是筛选
        #   从不看 `applied`（只判 status，而它 status=approved 仍在池）。
        if _p.get("applied") is True:
            _rej["applied"] += 1
            _module_logger.info(
                "[337刀1] 筛选剔除已应用 ⇒ 转人工: patch=%s method=%s applied_at=%s",
                str(_p.get("id", ""))[:16], str(_p.get("method") or ""),
                _p.get("applied_at"))
            continue
        # ★337批刀1（方向B）：**cap 判定前移**到候选池构成阶段——已 cap 死的补丁
        #   在这里就剔除，不再"选中之后再拦"（原路径走 `_m324_blocked_reason`，
        #   选中→拦截→计次→仍占名额）。留痕保留，读方仍能看到拦在哪一层。
        _m337_fc = _m326_persisted_fail_count(_p, _m337_ledger)
        if _m337_fc >= _DISPATCH_FAIL_CAP:
            _rej["cap"] += 1
            _module_logger.info(
                "[337刀1] 筛选剔除已cap ⇒ 转人工（不进候选池）: patch=%s method=%s "
                "fail_count=%d cap=%d",
                str(_p.get("id", ""))[:16], str(_p.get("method") or ""),
                _m337_fc, _DISPATCH_FAIL_CAP)
            continue
        # ★338刀4：**证据不齐不入自动派单池**。不是“降门槛”，
        #   是要求每一项判据都能回答“凭什么”——fcef 型“池里唯一合格者”
        #   就是从这个缺口漏进来的。开关关时不生效（铁律156：不默默展开新阻断）。
        if _m338_evidence_gate_on():
            _ev_ok, _ev_why, _ev_body = _m338_evidence_ok(_p)
            if not _ev_ok:
                _rej["evidence"] += 1
                _module_logger.info(
                    "[338刀4] 证据不齐 ⇒ 拒入自动派单池: patch=%s method=%s 原因=%s",
                    str(_p.get("id", ""))[:24], str(_p.get("method") or ""), _ev_why)
                continue
        if _p.get("risk_level") not in ("低", "low"):
            _rej["risk"] += 1
            continue
        if is_fragment_to_full(_p):
            _rej["morph"] += 1
            continue
        try:
            _trust = float(_p.get("trust_score", 0) or 0)
        except (TypeError, ValueError) as _te:
            _module_logger.debug("[311刀1] trust_score 非数值，按 0 处理: %s: %s",
                                 type(_te).__name__, _te)
            _trust = 0.0
        if _trust < AUTO_TRIAGE_MIN_TRUST:
            _rej["trust"] += 1
            continue
        _m = str(_p.get("method") or "")
        if _m in _LIFECYCLE_NAMES:
            _rej["lifecycle"] += 1
            _module_logger.info("[311刀1] 自动分诊排除生命周期名 ⇒ 转人工: %s", _m)
            continue
        _br = blast_radius_of(_m, file=str(_p.get("file") or ""))
        if _br is None or _br > max_blast_radius:
            _rej["blast"] += 1
            _module_logger.info(
                "[311刀1] 自动分诊牵连不可判定/超限 ⇒ 转人工: method=%s blast=%s",
                _m, _br)
            continue
        _out.append(_p)
    # ★324批刀0：拒收分布对外可见（blocked_reason 指认拦截环节的唯一来源）
    _LAST_TRIAGE_REJ.clear()
    _LAST_TRIAGE_REJ.update(dict(_rej))
    # ★337批刀1：同 trust 下按「最近尝试时间最久」优先（防同一条被反复选中）
    _out.sort(key=lambda p: (-float(p.get("trust_score", 0) or 0),
                             _m337_last_attempt_ts(p)))
    _module_logger.info(
        "[311刀1] 自动分诊池: 命中 %d 条（拒收 status=%d risk=%d 形态=%d 置信=%d "
        "生命周期=%d 牵连=%d 已应用=%d cap=%d 证据=%d），单批派 %d 条",
        len(_out), _rej["status"], _rej["risk"], _rej["morph"], _rej["trust"],
        _rej["lifecycle"], _rej["blast"], _rej["applied"], _rej["cap"],
        _rej["evidence"],
        min(len(_out), _lim))
    return _out[:_lim]



# ===== ★338批刀4：生成侧合格候选补料（回收通道）=====
def build_reusable_candidates(patch_history: list, limit: int = 20,
                              out_path: str | None = None) -> dict:
    """★338刀4：把被拒的补丁整理成**可复用候选清单**（只出清单与修整动作）。

    为何要这条通道：337刀1 修好死锁后池是空的——剩下 8 条未应用候选
    **全部**被既有规则判不合格（risk2/trust2/fragment2/blast2）。它们不是“坏补丁”，
    而是“**证据不全的补丁**”——只要把缺的那一项补上（重定级/补验证证据/确认调用面），
    它们就能回到池里。**本函数不改任何判定语义、不改补丁本体、不调派单**，
    只回答“哪些能救、怎么救、救完会过哪一档”。

    ★铁律158：写盘路径**必须注入**（`out_path`），不接受默认拼产生路径；传 None 则只返回不落盘。

    Args:
        patch_history: 补丁历史列表（dict 列表）
        limit: 最多返回条数
        out_path: 可选落盘路径（原子写）

    Returns:
        dict: {version, total, reusable, items, by_reason}
    """
    _items: list = []
    _by_reason: dict = {}
    if not isinstance(patch_history, list):
        return {"version": _M338_EVIDENCE_VERSION, "total": 0, "reusable": 0,
                "items": [], "by_reason": {}}
    _ledger = _m326_load_fail_ledger()
    for _p in patch_history:
        if not isinstance(_p, dict):
            continue
        # 已应用的不进清单（不是“可复用”，是“已用过”）
        if _p.get("applied") is True:
            continue
        _status = _p.get("status")
        _m = str(_p.get("method") or "")
        _f = str(_p.get("file") or "")
        _risk = str(_p.get("risk_level") or "")
        _fc = _m326_persisted_fail_count(_p, _ledger)
        _ev = _m338_derive_evidence(_p)
        _ev_miss = [k for k in ("risk", "trust", "blast") if not isinstance(_ev.get(k), dict)]
        _acts: list = []
        _reason = ""

        if _fc >= _DISPATCH_FAIL_CAP:
            _reason = "cap"
            _acts.append(f"连续验证失败 {_fc} 次（cap={_DISPATCH_FAIL_CAP}）⇒ 需先看失败原因，"
                         "改动修正方案后才能重置计数")
        if _status not in ("runtime_verified", "approved"):
            _reason = _reason or "status"
            _acts.append(f"状态为 {_status!r}（需 runtime_verified 或 approved）⇒ 补运行时验证")
        if _risk not in ("低", "low"):
            _reason = _reason or "risk"
            _acts.append(f"risk_level={_risk!r}（需 低）⇒ 按 issue_type 重定级（_m280_risk_by_issue_type）")
        try:
            _trust = float(_p.get("trust_score") or 0)
        except (TypeError, ValueError) as _te338b:
            _module_logger.debug(
                "[338刀4] 回收清单 trust_score 非数值，按 0 处理: %s: %s",
                type(_te338b).__name__, _te338b)
            _trust = 0.0
        if _trust < AUTO_TRIAGE_MIN_TRUST:
            _reason = _reason or "trust"
            _acts.append(f"trust_score={_trust:.1f} < {AUTO_TRIAGE_MIN_TRUST:.1f} ⇒ 补验证证据（复现日志 + 回归用例）后按 issue_type 重算")
        if is_fragment_to_full(_p):
            _reason = _reason or "morph"
            _acts.append("形态=片段→完整（original 无 def、modified 有 def）⇒ original_code 需补完整函数体")
        if _m in _LIFECYCLE_NAMES:
            _reason = _reason or "lifecycle"
            _acts.append(f"方法名 {_m!r} 属生命周期（图上结构性失明）⇒ 不得自动派单，只能人工审")
        _br = blast_radius_of(_m, file=_f) if _m else None
        if _br is None:
            _reason = _reason or "blast"
            _acts.append("牵连不可判定（方法名未入图 / 无 file 消歧）⇒ 需人工确认调用面后定值")
        elif _br > 1:
            _reason = _reason or "blast"
            _acts.append(f"牵连半径={_br} > 1 ⇒ 需拆分小改动或转专项验证")
        if _ev_miss:
            _reason = _reason or "evidence"
            _acts.append("证据缺 {} ⇒ 生成侧补 patch_evidence（risk/trust/blast 各带 basis）".format(",".join(_ev_miss)))
        if str((_ev.get("risk") or {}).get("source")) == "llm_self_report":
            _reason = _reason or "evidence"
            _acts.append("risk 仅 LLM 自评⇒ 需补 issue_type 使其可复算")
        if str((_ev.get("trust") or {}).get("source")) == "default":
            _reason = _reason or "evidence"
            _acts.append("trust 为恒 70 默认⇒ 需按 issue_type 重算出有信息量的分值")
        if not _acts:
            continue        # 完全合格的不在“可复用”清单里（它已能进池）
        _by_reason[_reason] = _by_reason.get(_reason, 0) + 1
        _items.append({
            "id": str(_p.get("id") or "")[:48],
            "method": _m,
            "file": _f,
            "issue_type": _p.get("issue_type"),
            "status": _status,
            "risk_level": _risk,
            "trust_score": _trust,
            "blast_radius": _br,
            "fail_count": _fc,
            "primary_reason": _reason,
            "repair_actions": _acts,
            "reusable": bool(_acts) and _m not in _LIFECYCLE_NAMES,
        })
    # 可复用的排前（修完能进池的优先），再按 fail_count 升序（越少越好救）
    _items.sort(key=lambda x: (not x["reusable"], x["fail_count"], x["id"]))
    _items = _items[:max(0, int(limit))]
    _out = {
        "version": _M338_EVIDENCE_VERSION,
        "generated_at": time.time(),
        "total": len(_items),
        "reusable": sum(1 for x in _items if x["reusable"]),
        "by_reason": _by_reason,
        "items": _items,
    }
    if out_path:
        try:
            _tmp = out_path + ".tmp"
            _d = os.path.dirname(out_path)
            if _d:
                os.makedirs(_d, exist_ok=True)
            with open(_tmp, "w", encoding="utf-8", newline="") as _f:
                json.dump(_out, _f, ensure_ascii=False, indent=2)
            os.replace(_tmp, out_path)
        except Exception as _e:
            silent_exc(_e, where="patch_execution_dispatch::build_reusable_candidates 落盘", level="debug")
    _module_logger.info(
        "[338刀4] 可复用候选清单: 条数=%d 可复用=%d 主因分布=%s",
        _out["total"], _out["reusable"], _by_reason)
    return _out


# ===== ★319批刀5（SC-2 回归自检 · 挂点）=====
_SC2_LAST: dict = {}
_SC2_MIN_INTERVAL_SEC = 600.0
_SC2_LAST_TS: dict = {}


def _sc2_probe(class_name: str = "PulseInnerWorld", reason: str = "") -> dict:
    """★319批刀5：跑一次 A1 并与进程内上次结果比对（**只许减不许增**）。

    只读：从最新图快照注入（不触发全量重扫）；节流 600s 防热点。
    红线：只产计数与结论，不改台账、不入队、不触发行动。
    """
    _now = time.time()
    if _now - float(_SC2_LAST_TS.get(class_name, 0.0) or 0.0) < _SC2_MIN_INTERVAL_SEC:
        return {"status": "throttled"}
    _SC2_LAST_TS[class_name] = _now
    try:
        import json as _json

        from nucleus.self_awareness.CallGraphAnalyzer import CallGraphAnalyzer
        _dir = os.path.join(os.path.dirname(os.path.dirname(
            os.path.dirname(os.path.abspath(__file__)))), "data", "call_graph")
        _fs = sorted(f for f in os.listdir(_dir)
                     if f.startswith("graph_") and f.endswith(".json"))
        if not _fs:
            return {"status": "no_graph"}
        with open(os.path.join(_dir, _fs[-1]), encoding="utf-8") as _f:
            _g = _json.load(_f)
        _a = CallGraphAnalyzer()
        _a._graph_data = _g
        _r = _a.mastery_assertion_check(class_name)
        _failed = set((_r.get("a1_inbound") or {}).get("zero_in_degree_sample") or [])
        _prev = _SC2_LAST.get(class_name)
        _SC2_LAST[class_name] = _failed
        if _prev is None:
            _module_logger.info("[SC-2] 回归自检 基线建立 class=%s failed=%d reason=%s"
                                "（首跑不发结论）", class_name, len(_failed), reason or "-")
            return {"status": "baseline", "failed": len(_failed)}
        _res = CallGraphAnalyzer.sc2_regression_selfcheck(
            _prev, _failed, class_name=class_name,
            criteria_version=str(_r.get("criteria_version") or ""))
        _res["status"] = _res.get("verdict")
        return _res
    except Exception as _e:
        _module_logger.warning("[SC-2] 回归自检探针不可用（不影响主流程）: %s: %s",
                               type(_e).__name__, _e)
        return {"status": "error", "error": type(_e).__name__}

# ===== ★324批刀0：P-15 派单语义三拆（selected / applied / blocked_reason）=====
# 语义钉死（实测依据：logs/pulse.log 12:38—17:38 六圈同 id 全 False）：
#   · 历史 `dispatched` = len(_results) = **已在沙箱执行并回写**的条数
#     （既非"仅选中"，也非"应用到源码"——sandbox 的 motor.execute 只验证不落源码）
#   · `_write_back` 失败时**不改 status** ⇒ 同一补丁被每圈重复选中，
#     于是"dispatched=1 但账本零变化"恒成立：那不是自转成果，是**重复失败循环**
#   · 故本批补三件：三拆计数 / 失败退出上限 / 拦截环节指认
_DISPATCH_FAIL_CAP = 2      # 同一补丁累计验证失败达此次数 ⇒ 转人工，不再自动派单

# ★345刀6（A-18）：安全闸实际值——**单一来源**。
#   病根（烛微345）：分诊节拍日志里的 `hard_cap=1 blast_cap=1（安全闸未放宽）`
#   是**格式串里写死的文本**，本模块从来没有 `_DISPATCH_HARD_CAP/_DISPATCH_BLAST_CAP`
#   这两个变量（`grep` 全仓 0 命中）。把写死的字面量当"安全闸证据"，
#   等于用一句宣传语证明闸门存在 —— 改闸它也不会变，读日志的人永远看到 1。
#   现在：常量在这里定义，日志按实际值渲染；将来动闸日志自动跟着变，才可作证据。
_DISPATCH_HARD_CAP = 1      # 单批派单硬上限（与 dispatch_o3_approved 的 limit 上限一致）
_DISPATCH_BLAST_CAP = 1     # 单次派单允许影响的文件数上限（安全闸，禁放宽）


# ===== ★337批刀2：重启时刻（开闸判据「重启后新图」的唯一取数口）=====
def _m337_boot_time() -> float | None:
    """★337批刀2：本进程**重启时刻** —— 与 `proc_gen` 同源（同一个 create_time）。

    为什么必须补这个（336移交① · 337前置§3.2）：`o3_open_gate_report()` 的
    `min_graph_mtime` 形参自 326 批起就存在，但**唯一调用点只传 project_root**
    ⇒ `post_restart_graph=None` ⇒ blocker「非重启后新图」**恒成立** ⇒
    开闸在结构上永不可能 OPEN（14:02 实测：抽验 PASS/图 335.cg.v1/⑥对齐，
    结论仍 UNAVAILABLE）。

    取不到 ⇒ `None`（**绝不填 0**：0 会让「图 mtime ≥ 0」恒真，把旧图误判成
    重启后新图——比"不知道"错得更彻底，与 `nucleus/proc_gen.py` 同一条纪律）。
    """
    try:
        from nucleus.proc_gen import get_proc_gen
        _ct = get_proc_gen().get("create_time")
        return float(_ct) if _ct else None
    except Exception as _e:
        silent_exc(_e, where="patch_execution_dispatch::_m337_boot_time", level="debug")
        return None


# ===== ★337批刀1：最近一次尝试时刻（同 trust 时"最久未试"优先）=====
def _m337_last_attempt_ts(patch: dict) -> float:
    """该补丁**最近一次尝试**的时间戳（取可用字段最大值；全无 ⇒ 0.0）。

    为什么（337前置§0-1 / 336移交②）：`fcef` trust=80 全池最高，排序只按
    trust 降序 ⇒ **每圈都选中同一条**，其余 12 条候选零机会。补这一维后，
    同 trust 之间按「最久没试过」轮转，避免单条被反复钉住。
    """
    _cands = [patch.get("saved_at"), patch.get("applied_at"),
              patch.get("approved_at")]
    _rvr = patch.get("runtime_verify_result")
    if isinstance(_rvr, dict):
        _cands.append(_rvr.get("executed_at"))
    _best = 0.0
    for _c in _cands:
        try:
            _v = float(_c or 0)
        except (TypeError, ValueError) as _te:
            _module_logger.debug(
                "[337刀1] 尝试时刻字段非数值，跳过: %s: %s",
                type(_te).__name__, _te)
            _v = 0.0
        _best = max(_best, _v)
    return _best
_M324_TRACE_KEEP = 500      # 派单留痕文件最多保留行数（超限滚动截断，防无界增长）

#: 自动分诊最近一次的拒收分布（供 blocked_reason 指认拦截环节；`select_for_auto_triage` 写）
_LAST_TRIAGE_REJ: dict = {}


def _m324_trace_path() -> str:
    _root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(_root, "data", "reports", "patch_dispatch_trace.jsonl")


def _m324_append_trace(rec: dict) -> str:
    """★324批刀0：派单留痕（追加一行 JSON；失败不影响派单主流程）。返回路径或空串。

    ★339刀2：**每行必带 `proc_gen`** —— `consumer_connected` 第 2 条要求
    "该条目在**同一 proc_gen** 内产生 dispatched 记录"；没有 proc_gen
    就只能拿"历史上派过"冲当"这一代派过"，那是两件事。
    只追加字段，不改任何既有读法（老行读不到字段 ⇒ 仍按"不可判"）。
    """
    if isinstance(rec, dict) and "proc_gen" not in rec:
        try:
            rec["proc_gen"] = _m335_pg()
        except Exception as _pge:
            silent_exc(_pge, where="patch_execution_dispatch::_m324_append_trace proc_gen",
                       level="debug")
            rec["proc_gen"] = "unknown"
    _p = _m324_trace_path()
    try:
        os.makedirs(os.path.dirname(_p), exist_ok=True)
        with open(_p, "a", encoding="utf-8", newline="\n") as _f:
            _f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError as _e:
        silent_exc(_e, where="patch_execution_dispatch::_m324_append_trace", level="warning")
        return ""
    return _p


def _m324_fail_count(patch: dict) -> int:
    try:
        return max(0, int(patch.get("runtime_verify_fail_count", 0) or 0))
    except (TypeError, ValueError) as _e:
        silent_exc(_e, where="patch_execution_dispatch::_m324_fail_count 非数值按0",
                   level="debug")
        return 0


def _m324_blocked_reason(patch: dict, ledger: dict | None = None,
                         cooldown_path: str | None = None,
                         now: float | None = None) -> str:
    """★324批刀0 / ★326批刀1 / ★422批刀2：该补丁不可自动派单的原因（空串 = 可派）。只读。

    ★326：cap 判定用**持久累计值** `max(记录字段, 侧账)`——重启后不会归零，
    因此"永久失败补丁无限重试"不再可能（6ecc 实测：字段缺失但 trace 有 2 次失败证据）。
    ★422刀2：方法级冷却闸**前置**于 per-patch cap —— 前者按 (file, method) 拦住
    "换个 id 再来一遍"，后者按 patch id 拦住"同一条补丁反复重试"，两个维度不互替。
    """
    # ★430批刀1：**派过的打标记，同一条不重复派**（任务书刀1 第三条要求）。
    #   缺陷现场：`_write_back` 成功只把 `runtime_verified` 置 True、**不改 status**，
    #   而选择器门槛正是 `status == runtime_verified` ⇒ 沙箱跑通的下一个 tick 还会被选中，
    #   每圈白跑一次。活体留痕 `data/reports/patch_dispatch_trace.jsonl` 里
    #   `patch_1788891456_0407` 于同一 proc_gen 内被连派两次（executed=1 applied=0）。
    #   两个字段都认：`dispatched_ok` 是本批新增的显式布尔（铁律153：显式布尔禁理由串反推）；
    #   `sandbox_ok` 是 372刀3 已有的成功标记 ⇒ **存量数据无需迁移**，天然向后兼容。
    if patch.get("dispatched_ok") is True or patch.get("sandbox_ok") is True:
        return "already_dispatched_ok"
    _cd = _m422_cooldown_reason(patch, now=now, path=cooldown_path)
    if _cd:
        return _cd
    _fc = _m326_persisted_fail_count(patch, ledger)
    if _fc >= _DISPATCH_FAIL_CAP:
        return f"verify_fail_cap({_fc}>={_DISPATCH_FAIL_CAP},persisted)"
    return ""


def _m324_rej_reason() -> str:
    """★324批刀0：把自动分诊拒收分布压成一句"拦截环节"（按计数从大到小）。"""
    _items = [(k, int(v)) for k, v in (_LAST_TRIAGE_REJ or {}).items() if int(v or 0) > 0]
    if not _items:
        return ""
    _items.sort(key=lambda kv: (-kv[1], kv[0]))
    return "triage:" + ",".join(f"{kv[0]}={kv[1]}" for kv in _items)


# ==================== ★344批刀1②：O3 判死删除动作的 AST 级执行校验 ====================
#
# 病根（18:58:18 一手日志）：O3 判死候选派单后 `success=False`，控制台
# `NameError: name 'Any' is not defined`。但更本质的问题是**语义错位**：
# O3 判死候选 = **删除动作**，删除之后没有代码可运行 —— 把「待删的 def」
# 当普通修改塞进沙箱跑一遍，既证明不了「删对了」，又会因环境缺陷误判失败
# （环境缺符号那类问题已由 344刀1① 在沙箱侧消除，但语义层面仍不该跑代码）。
#
# 删除动作的「执行验证」应当是静态三问：
#   ① 目标 def（file+method[+line]）在源码中**确实存在**
#   ② 把该 def 连同装饰器整段删掉后，文件**语法仍完整**（ast.parse 通过）
#   ③ 删掉后**不留孤儿调用点**（仅告警，不作为失败判据 —— 静态引用含同名局部量
#      误报，铁律168：宁可标注"参考值"也不拿它当放行/拦截的唯一依据）

_M344_ORPHAN_SCAN_ROOTS: tuple[str, ...] = ("nucleus", "organs", "base")
_M344_ORPHAN_SCAN_MAX_FILES = 4000
_M344_SKIP_DIR_PREFIXES: tuple[str, ...] = (".bak_batch", ".git", "__pycache__",
                                            "tmp", ".venv", "node_modules")


def _m344_is_o3_delete(patch: Any) -> bool:
    """该补丁是否为 O3 判死删除动作。

    只认**显式布尔标记** `o3_dead_code is True`（铁律153：不从理由字符串
    里找关键字）。其他形态（缺键、字符串 "true"）一律不算 —— 宁可走沙箱
    也不误判成本条是删除动作。
    """
    if not isinstance(patch, dict):
        return False
    return patch.get("o3_dead_code") is True


def _m344_repo_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _m344_find_def(tree: Any, method: str, line_hint: Any) -> tuple:
    """在 AST 里找 `method` 的 def 节点。返回 (节点 or None, 全部同名行号, 是否命中声明行)。

    ★line 只当 **tiebreak 提示**，不当硬条件：O3 条目是入池时写的行号，
    此后源码上下挪动很常见（本次 `CompanionBridge.handshake` 入池记 122，
    实测已在 123）。把行号当硬条件会造出「目标明明在，却报不存在」。
    """
    _hits = [n for n in ast.walk(tree)
             if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
             and getattr(n, "name", "") == method]
    if not _hits:
        return None, [], False
    _lines = sorted(int(getattr(n, "lineno", 0) or 0) for n in _hits)
    _hit_declared = False
    try:
        _hint = int(line_hint) if line_hint is not None else 0
    except (TypeError, ValueError) as _e:
        # 上游给了非数字行号（历史条目 / 脏数据）⇒ 行号降级为"无提示"，
        # 但必须可见：否则"为什么走了 tiebreak 之外的路径"不可追溯。
        silent_exc(_e, where="patch_execution_dispatch::_m344_find_def line_hint",
                   level="debug")
        _hint = 0
    if _hint > 0:
        _pick = min(_hits, key=lambda n: (abs(int(n.lineno) - _hint), int(n.lineno)))
        _hit_declared = (int(_pick.lineno) == _hint)
    else:
        _pick = min(_hits, key=lambda n: int(n.lineno))
    return _pick, _lines, _hit_declared


def _m344_count_orphan_refs(method: str, root: str, exclude_abs: str) -> dict:
    """统计 `.method` 属性引用点（文本预筛 → 仅命中文件做 AST 分类）。

    两级是有原因的：全仓 AST 解析太慢（生产每拍要跑），纯文本计数又会把
    `# 注释里的 .handshake` 与同名局部量算进来。所以文本先筛候选文件，
    再只对这些文件做 AST 分类（`call_attr`=真的调用了 / `attr_read`=取属性
    未调用 / `text_only`=只在注释或字符串里）。**全部只作告警参考。**
    """
    _out = {"call_attr": 0, "attr_read": 0, "text_only": 0, "files_scanned": 0,
            "matched_files": 0, "truncated": False}
    _needle = "." + method
    _excl = os.path.normcase(os.path.abspath(exclude_abs))
    _n = 0
    for _base in _M344_ORPHAN_SCAN_ROOTS:
        _dir = os.path.join(root, _base)
        if not os.path.isdir(_dir):
            continue
        for _dp, _dns, _fns in os.walk(_dir):
            _dns[:] = [d for d in _dns
                       if not any(d.startswith(_sk) for _sk in _M344_SKIP_DIR_PREFIXES)]
            for _fn in _fns:
                if not _fn.endswith(".py"):
                    continue
                _abs = os.path.join(_dp, _fn)
                if os.path.normcase(os.path.abspath(_abs)) == _excl:
                    continue
                _n += 1
                if _n > _M344_ORPHAN_SCAN_MAX_FILES:
                    _out["truncated"] = True
                    return _out
                try:
                    with open(_abs, encoding="utf-8", errors="ignore") as _fh:
                        _txt = _fh.read()
                except OSError as _m369_e:
                    silent_exc(_m369_e, where="nucleus/evolution/patch_execution_dispatch.py:_m344_count_orphan_refs", level="debug")
                    continue
                _out["files_scanned"] += 1
                if _needle not in _txt:
                    continue
                _out["matched_files"] += 1
                _cand = _m344_classify_refs(_txt, method)
                if _cand is None:
                    _out["text_only"] += _txt.count(_needle)
                else:
                    for _k in ("call_attr", "attr_read", "text_only"):
                        _out[_k] += _cand[_k]
    return _out


def _m344_classify_refs(src: str, method: str) -> dict | None:
    """把一段源码里的 `.method` 引用分类；源码解析不了返回 None（降级纯文本）。"""
    try:
        _tree = ast.parse(src)
    except SyntaxError as _e:
        silent_exc(_e, where="patch_execution_dispatch::_m344_classify_refs parse",
                   level="debug")
        return None
    _call = 0
    _attr = 0
    for _n in ast.walk(_tree):
        if isinstance(_n, ast.Attribute) and getattr(_n, "attr", "") == method:
            _attr += 1
        if isinstance(_n, ast.Call) and isinstance(_n.func, ast.Attribute)                 and getattr(_n.func, "attr", "") == method:
            _call += 1
    # 计数口径（铁律155：归因计数 != 分母，这里三者加总才是文本总数）：
    #   total(文本出现) = attr(AST 属性引用) + text_only(注释/字符串/同名局部量)
    #   attr 再拆成 call_attr(真调用) + attr_read(取属性未调用)
    _total = src.count("." + method)
    return {"call_attr": _call, "attr_read": max(0, _attr - _call),
            "text_only": max(0, _total - _attr)}


# ===== ★344补 1：删除动作第四条件——「删后新孤儿」 =====
# 病根（烛微345 §一-③ · 挂账55）：删 `CompanionBridge.handshake` 后，它体内唯一引用的
# `get_identity` 立刻变零调用者，下一轮就成新判死候选——「删一个、造一个新的」。
# 旧三条件（目标 def 存在 ∧ 删后语法完整 ∧ 被删者调用点集合=0）看不见这一层。
# 口径：不静默放行、不静默改判据——孤儿非空 ⇒ **拒入**（`ast_delete:post_delete_orphans`），
# 要放行得拆成两条补丁（先处理下游、再删上游），而不是把这条判据关掉。
_M344_MAX_OWNED = 40


def _m344_owned_member_names(node: Any) -> list[str]:
    """被删 def 体内引用到的成员名（`self.x` / `Cls.x` 的属性名）。

    只取 Attribute 的 `attr`：删一个方法时最容易被「造成新孤儿」的，就是它**独占引用的下游成员**；
    局部变量与模块级名字不算（口径收窄，避免把普通局部调用误判成孤儿）。
    """
    _out: list[str] = []
    _seen: set[str] = set()
    for _n in ast.walk(node):
        if isinstance(_n, ast.Attribute):
            _a = str(getattr(_n, "attr", "") or "")
            if _a and _a not in _seen:
                _seen.add(_a)
                _out.append(_a)
                if len(_out) >= _M344_MAX_OWNED:
                    return _out
    return _out


def _m344_post_delete_orphans(new_src: str, removed: Any, root: str,
                              exclude_abs: str) -> list:
    """**删后新孤儿集合**：被删者独占引用、删后零引用的本文件成员。

    三条同时满足才算（宁可少判，不允许把不确定当成放行）：
      1. 该名字在**本文件内**确有定义（`def`/`class`）—— 只对本文件成员负责；
      2. 删除后**本文件内**对它的引用点数 == 0（`new_src` 里已无被删 def）；
      3. **跨文件**调用/属性引用也 == 0（用 `_m344_count_orphan_refs` 并排除本文件）。
    """
    try:
        _tree = ast.parse(new_src)
    except SyntaxError as _e:
        silent_exc(_e, where="patch_execution_dispatch::_m344_post_delete_orphans parse",
                   level="debug")
        return []
    _defined = {str(n.name) for n in ast.walk(_tree)
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
    _refs: dict[str, int] = {}
    for _n in ast.walk(_tree):
        if isinstance(_n, ast.Attribute):
            _k = str(getattr(_n, "attr", "") or "")
        elif isinstance(_n, ast.Name):
            _k = str(_n.id)
        else:
            continue
        if _k:
            _refs[_k] = _refs.get(_k, 0) + 1
    _out: list = []
    for _m in _m344_owned_member_names(removed):
        if _m not in _defined or _refs.get(_m, 0) > 0:
            continue
        _x = _m344_count_orphan_refs(_m, root, exclude_abs)
        _cq = int(_x.get("call_attr", 0)) + int(_x.get("attr_read", 0))
        if _cq > 0 or bool(_x.get("truncated")):
            # 跨文件还有人用 ⇒ 不是孤儿；
            # 扫描被截断 ⇒ **不能说“零引用”**（不猜）。
            continue
        _out.append({"member": _m, "in_file_refs": 0,
                     "cross_call": int(_x.get("call_attr", 0)),
                     "cross_attr": int(_x.get("attr_read", 0))})
    return _out


def verify_ast_delete(patch: dict, project_root: str | None = None) -> dict:
    """O3 判死删除动作的静态执行校验（不运行任何代码，不写任何文件）。

    返回结构与 `dispatch_and_verify` 同构：`success` / `error` / `patch_id`，
    另加 `execution_source="ast_delete"` 与带 `ast_delete` 字样的 `detail`，
    供 `_write_back` 原样落进 `runtime_verify_result`（口径与常规一致）。
    """
    _pid = str(patch.get("id") or "unknown")
    _file = str(patch.get("file") or "").replace("\\", "/").strip()
    _method = str(patch.get("method") or "").strip()
    _root = project_root or _m344_repo_root()

    def _fail(_code: str, _why: str, **_extra: Any) -> dict:
        _d = {"patch_id": _pid, "success": False, "error": _code,
              "execution_source": "ast_delete",
              "detail": "ast_delete 失败: " + _why}
        _d.update(_extra)
        _module_logger.info("[344刀1][ast_delete] 校验失败 patch=%s %s::%s code=%s why=%s",
                            _pid[:24], _file, _method, _code, _why)
        return _d

    if not _file or not _method:
        return _fail("ast_delete:missing_target", "条目缺 file/method，无法定位删除目标")

    _abs = os.path.join(_root, _file)
    if not os.path.isfile(_abs):
        return _fail("ast_delete:file_not_found", f"源文件不存在: {_file}",
                     target_file=_file)
    try:
        with open(_abs, encoding="utf-8", newline="") as _fh:
            _src = _fh.read()
    except (OSError, UnicodeDecodeError) as _e:
        silent_exc(_e, where="patch_execution_dispatch::verify_ast_delete read",
                   level="warning")
        return _fail("ast_delete:read_failed",
                     f"{type(_e).__name__}: {_e}", target_file=_file)
    try:
        _tree = ast.parse(_src)
    except SyntaxError as _e:
        silent_exc(_e, where="patch_execution_dispatch::verify_ast_delete parse",
                   level="warning")
        return _fail("ast_delete:source_syntax_error",
                     f"当前源码本身语法错误，无法判定（行 {_e.lineno}）",
                     target_file=_file)

    # ① 目标 def 存在
    _node, _all_lines, _hit_declared = _m344_find_def(_tree, _method, patch.get("line"))
    if _node is None:
        return _fail("ast_delete:target_def_not_found",
                     f"文件内无 def {_method}（同名 0 处）",
                     target_file=_file, def_lines=[])

    # ② 删除后语法完整
    _lines = _src.splitlines(keepends=True)
    _start = min([int(_node.lineno)] + [int(d.lineno) for d in _node.decorator_list]) - 1
    _end = int(getattr(_node, "end_lineno", 0) or 0)
    if _start < 0 or _end <= _start or _end > len(_lines):
        return _fail("ast_delete:span_unusable",
                     f"def 行区间不可用 start={_start} end={_end} lines={len(_lines)}", target_file=_file)
    _removed = _end - _start
    _new_src = "".join(_lines[:_start] + _lines[_end:])
    try:
        ast.parse(_new_src)
    except SyntaxError as _e:
        # 删除后语法不完整是**预期判定之一**（不是我们自己的异常），
        # 落 debug 避免把正常校验结论刷成生产告警。
        silent_exc(_e, where="patch_execution_dispatch::verify_ast_delete post",
                   level="debug")
        return _fail("ast_delete:post_delete_syntax_error",
                     f"删掉 {_method} 后文件语法不完整（行 {_e.lineno}: {_e.msg}）",
                     target_file=_file, def_lines=_all_lines,
                     removed_lines=_removed)

    # ★344补 1④ 删后新孤儿（**黑白判据**：非空即拒入）
    #   ②-③ 看的是“这个删除动作本身合不合法”；本条看的是“删完会不会**又造出一个新判死候选**”。
    #   实测依据：`nucleus/CompanionBridge.py` 的 `get_identity`（:96）全仓仅
    #   `handshake`（:140）一处 `self.get_identity()` 引用，跨文件 0
    #   ⇒ 删 handshake 即把 get_identity 变成下一轮候选。
    _new_orphans = _m344_post_delete_orphans(_new_src, _node, _root, _abs)
    if _new_orphans:
        _nm = "、".join(str(o["member"]) for o in _new_orphans[:8])
        _module_logger.info(
            "[344补1] 删后新孤儿 patch=%s %s::%s 个数=%d [%s]"
            " ⇒ 拒入（拆条复核：先处理下游、再删上游）proc_gen=%s",
            _pid[:24], _file, _method, len(_new_orphans), _nm, _m335_pg())
        return _fail(
            "ast_delete:post_delete_orphans",
            f"删掉 {_method} 会使 {len(_new_orphans)} 个本文件成员变成零引用孤儿（{_nm}）"
            "（删一个、造一个新的），需拆条复核",
            target_file=_file, def_lines=_all_lines, removed_lines=_removed,
            new_orphans=_new_orphans)

    # ③ 孤儿引用（仅告警，不参与成败判定）
    _orphan = _m344_count_orphan_refs(_method, _root, _abs)

    _detail = (f"ast_delete 目标存在(file={_file} method={_method}"
               f" 实际行={int(_node.lineno)} 声明行={patch.get('line')}"
               f" 同名={len(_all_lines)} 处)"
               f" 删除后语法完整(移除 {_removed} 行)"
               f" 孤儿引用 call_attr={_orphan['call_attr']}"
               f" attr_read={_orphan['attr_read']}"
               f" text_only={_orphan['text_only']}(参考值,不阻断)")
    if not _hit_declared:
        _detail += " 行号漂移=是"
    _module_logger.info(
        "[344刀1][ast_delete] 校验通过 patch=%s %s::%s 实际行=%s 声明行=%s "
        "移除行数=%d 孤儿引用=%d/%d/%d proc_gen=%s",
        _pid[:24], _file, _method, int(_node.lineno), patch.get("line"),
        _removed, _orphan["call_attr"], _orphan["attr_read"], _orphan["text_only"],
        _m335_pg())
    return {"patch_id": _pid, "success": True, "error": "",
            "execution_source": "ast_delete", "detail": _detail,
            "target_file": _file, "def_line_actual": int(_node.lineno),
            "def_lines_all": _all_lines, "removed_lines": _removed,
            "orphan_refs": _orphan}


def _m49474_require_confirmation_on() -> bool:
    """★493.474 D7a：补丁执行/回写人工一次性确认令牌硬门（默认开；关仅测试对照）。"""
    try:
        import config as _c49474
        return bool(getattr(_c49474, "M49474_REQUIRE_CONFIRMATION_TOKEN", True))
    except Exception as _e49474:
        silent_exc(_e49474, where="patch_execution_dispatch._m49474_require_confirmation_on",
                   level="debug")
        return True


def _m49474_patch_token(patch: Any) -> str:
    """从补丁记录取一次性确认令牌明文（仅内存传递；消费后立即从记录剔除）。"""
    if not isinstance(patch, dict):
        return ""
    for _k in ("confirmation_token", "m49474_confirmation_token"):
        _v = patch.get(_k)
        if isinstance(_v, str) and _v.strip():
            return _v.strip()
    return ""


def _m49474_scrub_patch_token(patch: Any) -> None:
    """消费/拒绝后剔除补丁记录里的令牌明文（不随记录落盘）。"""
    if isinstance(patch, dict):
        patch.pop("confirmation_token", None)
        patch.pop("m49474_confirmation_token", None)


def _m49474_consume_for_patch(patch: Any, token: str) -> tuple[bool, str]:
    """对指定补丁消费一次性确认令牌；异常 fail-closed。"""
    _pid = str(patch.get("id") or "").strip() if isinstance(patch, dict) else ""
    if not _pid:
        return False, "missing_patch_id"
    _tok = str(token or "").strip()
    if not _tok:
        return False, "missing_token"
    try:
        from nucleus.evolution.confirmation_token import consume_confirmation_token as _consume
        _ok = bool(_consume(_pid, _tok))
    except Exception as _e:
        silent_exc(_e, where="patch_execution_dispatch._m49474_consume_for_patch",
                   level="warning")
        return False, "token_store_error"
    if not _ok:
        return False, "token_invalid_or_expired_or_used"
    return True, "confirmed"


def dispatch_and_verify(sandbox: Any, patch: dict,
                        project_root: str | None = None,
                        confirmation_token: str | None = None,
                        token: str | None = None) -> dict:
    """把补丁 modified_code 路由 sandbox 执行，返回执行结论（不落盘，由调用方回写）。

    执行走 PulseCodeSandbox.on_pulse(MotorEvent.EXECUTE)，命中其 DANGEROUS_KEYWORDS
    黑名单与子进程隔离沙箱；绝不 apply 到源码。

    ★344批刀1②：**O3 判死删除动作不走代码执行**。删除之后没有代码可运行，
    所以改走 `verify_ast_delete`（存在性＋删除后语法完整＋孤儿引用告警）。
    这是语义修正，不是给失败找台阶 —— 判据仍然是"验证通过/不通过"，
    落盘字段与常规完全同构（`runtime_verified` / `runtime_verify_result`）。

    ★493.474 D7a：`M49474_REQUIRE_CONFIRMATION_TOKEN=True`（默认）时，任何执行/校验
    之前必须持有该 patch_id 的一次性人工确认令牌（参数或补丁 `confirmation_token` 字段），
    消费成功后放行；无/错/过期/已用 ⇒ 不进入沙箱/不做 ast_delete，返回
    `execution_confirmation="未获确认"`、`confirmation_reason` 明确原因。
    """
    _conf_on = _m49474_require_confirmation_on()
    if _conf_on:
        _tok = (str(confirmation_token or "").strip()
                or str(token or "").strip()
                or _m49474_patch_token(patch))
        if not _tok:
            _conf_ok, _conf_reason = False, "missing_token"
        else:
            _conf_ok, _conf_reason = _m49474_consume_for_patch(patch, _tok)
        _m49474_scrub_patch_token(patch)
        if not _conf_ok:
            _pid = str(patch.get("id") or "unknown") if isinstance(patch, dict) else "unknown"
            _module_logger.warning(
                "[493.474][D7a] 执行前拒绝（未获确认）: patch=%s reason=%s",
                _pid[:64], _conf_reason)
            return {"patch_id": _pid, "success": False,
                    "error": f"confirmation_required:{_conf_reason}",
                    "confirmation_required": True,
                    "confirmation_verified": False,
                    "execution_confirmation": "未获确认",
                    "confirmation_reason": _conf_reason}
    _conf_meta = ({"confirmation_required": True, "confirmation_verified": True,
                   "execution_confirmation": "已确认", "confirmation_reason": "confirmed"}
                  if _conf_on else {})
    if _m344_is_o3_delete(patch):
        _v = verify_ast_delete(patch, project_root=project_root)
        if _conf_meta:
            _v = dict(_v) if isinstance(_v, dict) else {
                "patch_id": str(patch.get("id") or "unknown"), "success": False,
                "error": "ast_delete_invalid_result"}
            _v.update(_conf_meta)
        return _v
    _pid = patch.get("id", "unknown")
    _code = patch.get("modified_code") or patch.get("original_code") or ""
    _lang = patch.get("language", "python")
    if not _code:
        _d = {"patch_id": _pid, "success": False, "error": "empty_code"}
        if _conf_meta:
            _d.update(_conf_meta)
        return _d
    try:
        _res = sandbox.on_pulse({
            "event_type": "motor.execute",  # 等价 MotorEvent.EXECUTE
            "payload": {"code": _code, "language": _lang,
                        "user_name": "patch_dispatch_295", "task_id": _pid},
        })
    except Exception as e:
        silent_exc(e, where="nucleus.evolution.patch_execution_dispatch::dispatch_and_verify sandbox", level="debug")
        _d = {"patch_id": _pid, "success": False,
              "error": f"sandbox_exc:{type(e).__name__}"}
        if _conf_meta:
            _d.update(_conf_meta)
        return _d
    _ok = bool(isinstance(_res, dict) and _res.get("success"))
    _err = "" if _ok else ((_res or {}).get("error", "") if isinstance(_res, dict) else str(_res))
    _out = {"patch_id": _pid, "success": _ok, "error": _err}
    if _conf_meta:
        _out.update(_conf_meta)
    return _out


def _write_back(patch: dict, verdict: dict) -> None:
    """刀3：把执行结果回写补丁字段（内存态；落盘由调用方统一原子写）。

    ★493.474 D7a：默认要求一次性确认令牌；未获确认时**不写** `executed=1` /
    `runtime_verified=True`，只写 `execution_confirmation="未获确认"` 与 `confirmation_reason`，
    不覆盖历史 `runtime_verified` 统计，也不计入执行尝试侧账。
    """
    if _m49474_require_confirmation_on():
        _conf_ok = bool(isinstance(verdict, dict)
                        and verdict.get("confirmation_verified") is True)
        _conf_reason = (str(verdict.get("confirmation_reason") or "")
                        if isinstance(verdict, dict) else "")
        if not _conf_ok:
            _tok = _m49474_patch_token(patch)
            if _tok:
                _consumed, _creason = _m49474_consume_for_patch(patch, _tok)
                _m49474_scrub_patch_token(patch)
                if _consumed:
                    _conf_ok = True
                    _conf_reason = "confirmed"
                else:
                    _conf_reason = _creason
        if not _conf_ok:
            patch["execution_confirmation"] = "未获确认"
            patch["confirmation_reason"] = _conf_reason or "missing_confirmation_token"
            patch["confirmation_checked_at"] = time.time()
            _module_logger.warning(
                "[493.474][D7a] 回写拒绝（未获确认，不写 executed/runtime_verified）: "
                "patch=%s reason=%s",
                str(patch.get("id") or "")[:64], patch["confirmation_reason"])
            return
        patch["execution_confirmation"] = "已确认"
        patch["confirmation_reason"] = "confirmed"
    _ok = bool(verdict.get("success"))
    _err = verdict.get("error", "")
    # ★344批刀1②：删除动作的校验来源是 ast_delete，不是 motor.execute。
    #   口径一致（同两个字段、同 verified 语义），只有 detail/来源如实标注，
    #   否则下游读"执行成功"会把"静态删除校验通过"误读成"代码跑通了"。
    # 默认来源用 const 枚举（事件串门禁：点分事件名须单一事实来源）
    # ★367刀2 附带修复：`MotorEvent.EXECUTE` 本身就是**字符串常量**（不是 Enum，
    #   没有 `.value` 属性），原写法 `.value` 在**缺省分支必抛 AttributeError**
    #   （生产调用总传 execution_source，所以从未暴露；刀2 单测走缺省路径时撞出）。
    #   去掉 .value 后缺省值一字不变，纯降风险。
    _esrc = str(verdict.get("execution_source") or MotorEvent.EXECUTE)
    _vdetail = str(verdict.get("detail") or "")
    if not _vdetail:
        _vdetail = (f"[执行验证] {_esrc} ") + ("成功" if _ok else "失败") \
            + (f": {_err}" if _err else "")
    patch["runtime_verified"] = _ok
    patch["runtime_verify_result"] = {
        "verified": _ok,
        "detail": _vdetail,
        "execution_source": _esrc,
        "executed_at": time.time(),
    }
    # ★367刀2①：顶层 `executed` —— **执行过即计**（成功/失败都算执行过）。
    #   为什么必须补：`zero_break_judge.scan_zero_break` 的候选门槛是
    #   `if applied is not True and not int(executed or 0): continue`
    #   ⇒ 主通道（`dispatch_and_verify` 走沙箱 `motor` 执行，注释明示
    #   "绝不 apply 到源码"）只写 `runtime_verified`，**顶层 executed/applied 都没写**
    #   ⇒ 静态扫描直接把它跳过，连 half_through 都进不去（读数是"没有候选"，
    #   与"真的没有"同形）。
    #
    #   ★语义边界（不可越界）：**沙箱执行成功 ≠ 源码落地**。所以这里
    #   ①只写 `executed`，**绝不写顶层 `applied=True`** —— 那会把"沙箱跑通"
    #     误标成"源码落地"，并污染 324 选择器（`applied is True` 直接剔除）、
    #     watcher 与生命周期表；
    #   ②失败分支也**不写 `applied=False` 占位**：保持字段缺省语义，
    #      与 324 对缺省/False 的既有拒收口径一致。
    #   ③`applied` 的落地语义仍归三处真实写入通道：
    #      `PatchManager.py:4332`（代码补丁真落地）、
    #      `patch_execution_dispatch.py:3249`（O3 双标确认通道）、
    #      `ParamPatchManager.py:365/368`（参数域配置覆盖，与代码补丁域同名易混）。
    #   ④`executed_at` 与 `runtime_verify_result.executed_at` **同源**，
    #      不造第二时间源（两者必须相等，否则读数可被误当两次不同执行）。
    patch["executed"] = 1
    patch["executed_at"] = patch["runtime_verify_result"]["executed_at"]
    if _esrc == "ast_delete":
        patch["runtime_verify_mode"] = "ast_delete"
        if verdict.get("def_line_actual"):
            patch["o3_def_line_actual"] = int(verdict["def_line_actual"])
    if not _ok:
        patch["runtime_verify_failure_reason"] = _err
        # ★324批刀0：失败必须可退出——否则同一补丁每圈重复选中
        #   （实测 12:38—17:38 六圈同一 id、结果全 False、账本零变化）
        # ★326批刀1：**双写**——既落记录字段，也落单调侧账（后者抗覆盖/抗重启）
        # ★331批刀4：改走统一计次入口（带类别，后验时可区分"执行失败"与"被拦"）
        _persisted = _m331_note_blocked(patch.get("id"), reason=_err,
                                        category="verify_failed")
        # ★422刀2：同一 (file, method) 的连续失败计数（换 id 也跑不掉）
        _m422_note_method_fail(patch, reason=_err, category="verify_failed")
        patch["runtime_verify_fail_count"] = max(
            _m324_fail_count(patch) + 1, int(_persisted or 0))
        patch["runtime_verify_last_attempt_at"] = time.time()
        # ★326批刀1：留痕——本值来自"持久累计"而非内存计数
        patch["fail_count_persisted"] = int(patch["runtime_verify_fail_count"])
        patch["fail_count_source"] = "ledger+field(326.1)"
    else:
        patch["runtime_verify_fail_count"] = 0
        _m326_reset_fail_ledger(patch.get("id"))
        # ★422刀2：成功一次 ⇒ 该 (file, method) 的连续失败归零（"连续"的口径）
        _m422_note_method_ok(patch)
        patch["fail_count_persisted"] = 0
        patch["fail_count_source"] = "ledger+field(326.1)"


#: ★365刀A3：闭环回写缺口计数（只增不重置；按**尝试次数**计，不去重）
_M365_CLOSE_LOOP_MISS: dict = {}


def get_m365_close_loop_stats() -> dict:
    """★365刀A3：读闭环第六段的键缺口分布（只读拷贝）。

    口径：`no_dedup_key` = 应用成功但补丁无 `dedup_key` 的次数（按调用次数计）；
    `set_status_failed` = 调 `set_status` 抛异常的次数。两个数都是**缺口**，
    不是"失败补丁数"（同一补丁多轮重试会重复计）。
    """
    return dict(_M365_CLOSE_LOOP_MISS)


#: ★372刀3（裁决 A3）：沙箱执行成功但**未落地**的计数（观测面，不参与判定）。
#:   改前这里的 `success` 直接触发 `set_status(FIXED)`，而沙箱注释明写
#:   "绝不 apply 到源码" ⇒ 审计「已修」提前于落地。现把两件事拆开各记各的。
_M372_SANDBOX_ONLY = {"n": 0}
# ★373刀5：O3 双标通道同型计数 —— 沙箱成功但未落地（applied 不置位）。
#   与 `_M372_SANDBOX_ONLY` 分开记：两者是**不同通道**（主流程 dispatch vs O3 确认后派单），
#   合成一个数就分不清「哪个通道还在提前置位」。
_M373_O3_SANDBOX_ONLY = {"n": 0}


def _m372_landed_ok(patch) -> bool:
    """★372刀3：该补丁是否**真落地**（源码已写盘）。纯函数。

    只认显式布尔 `landed is True` —— 不从 `applied` / `status` / 理由串反推
    （铁律153：显式布尔禁理由串；370 刀1 的教训：注释与实现矛盾比没注释更坏）。

    为什么不能继续用沙箱 `success`：`dispatch_and_verify` 走的是沙箱 motor，
    其语义边界注释原文是「**沙箱执行成功 ≠ 源码落地**」，且明确"绝不 apply 到源码"
    ⇒ 拿它当"已修"证据，等于把"试跑通过"记成"已修复"。
    """
    return isinstance(patch, dict) and patch.get("landed") is True


def _m356_close_loop_fixed(patch: dict) -> dict | None:
    """★356刀1：补丁应用成功 ⇒ 审计池 `set_status(FIXED)`（**复用既有状态机**）。

    为什么必须有这一处：`set_status` 在生产只有 1 个调用点（consumer 的 `claimed`），
    `fixed`/`verified` **零调用** ⇒ 六段闭环在"应用成功"这一步就断了：
    补丁自身 `applied=True`，池条目却永远停在 claimed/open。
    这里只调用既有 `_LEGAL_TRANSITIONS`，不重建状态机。

    失败只 warning：闭环写不进去不能反过来把派单判失败（铁律：观测不得阻断主流程）。
    """
    try:
        _key = str(patch.get("dedup_key") or "").strip()
        if not _key:
            # ★365刀A3：键缺失过去是**静默返回 None**（只 warning 不计数）⇒「破零为什么
            #   一直是 0」查不出"有多少条是键断了"。现留痕计数，但**不把派单判失败**
            #   （观测不得阻断主流程）。
            _M365_CLOSE_LOOP_MISS["no_dedup_key"] = int(
                _M365_CLOSE_LOOP_MISS.get("no_dedup_key", 0)) + 1
            _module_logger.warning(
                "[365刀A3][356闭环] 键缺失 ⇒ 无法回写池（不计派单失败） patch=%s "
                "file=%s method=%s 累计=%d",
                str(patch.get("id") or "")[:24], patch.get("file"),
                patch.get("method"), _M365_CLOSE_LOOP_MISS["no_dedup_key"])
            return None
        from nucleus import audit_problem_pool as _app
        _r = _app.set_status(
            _key, _app.STATUS_FIXED,
            note="[356闭环] patch={} 应用成功（motor.execute success）".format(str(patch.get("id") or "")[:40]))
        _module_logger.info(
            "[356闭环] set_status(FIXED) patch=%s key=%s state=%s changed=%s",
            str(patch.get("id") or "")[:24], _key,
            _r.get("state"), _r.get("changed"))
        return _r
    except Exception as e:
        silent_exc(e, where="patch_execution_dispatch::_m356_close_loop_fixed",
                   level="warning")
        return None


def pending_pool_diagnosis(rows: list | None = None,
                           project_root: str | None = None) -> dict:
    """★430批刀1：pending 池**结构性拒收**归因（只读，不改任何字段、不写盘）。

    为什么需要它（429 的活体教训）：11 条 `runtime_verified` 在池里躺了 228 小时，
    观测面只有一句「派单=0」，看不出到底是"读不到源"还是"条目本身不合格"。
    本函数按 `select_pending_candidates` **完全相同的门槛与顺序**逐条判，
    输出「每道门槛各挡住几条」+ 每条卡在哪一关 ⇒ 一次回答"生成了也白生成"白在哪一级。

    ★门槛顺序必须与 `select_pending_candidates` 一致，否则归因会漂：
      o3 → status → risk → trust → fragment → sandbox → blast_unknown → blast_over → not_pilot
    ★只读：不碰 `_M363_PENDING_REJ`（那个是生产拒收分布，不能让诊断污染）。
    """
    _out: dict = {"rows": 0, "dispatchable": 0, "pilot_pass": 0, "gates": {},
                  "by_status": {}, "by_source": {}, "detail": [], "error": ""}
    if rows is None:
        try:
            rows = _m363_read_pending_rows(project_root)
        except Exception as _e430:
            silent_exc(_e430, where="patch_execution_dispatch::pending_pool_diagnosis load",
                       level="debug")
            _out["error"] = f"load_failed:{type(_e430).__name__}"
            return _out
    if not isinstance(rows, list):
        _out["error"] = "not_list"
        return _out
    for _p in rows:
        if not isinstance(_p, dict):
            continue
        _out["rows"] += 1
        _st = str(_p.get("status") or "")
        _src = str(_p.get("source") or "")
        _out["by_status"][_st] = _out["by_status"].get(_st, 0) + 1
        _out["by_source"][_src] = _out["by_source"].get(_src, 0) + 1
        try:
            _trust = float(_p.get("trust_score", 0) or 0)
        except (TypeError, ValueError) as _te430:
            # 解析不出来与「就是 0 分」处置动作不同（前者要修数据）⇒ 必须留痕，不静默
            silent_exc(_te430,
                       where="patch_execution_dispatch::pending_pool_diagnosis trust_score",
                       level="debug")
            _trust = 0.0
        _gate = ""
        if _m363_is_o3_row(_p):
            _gate = "o3"
        elif _st not in PENDING_GRADED_OK_STATUS:
            _gate = "status"
        elif _p.get("risk_level") not in ("低", "low"):
            _gate = "risk"
        elif _trust < PENDING_GRADED_TRUST_MIN:
            _gate = "trust"
        elif is_fragment_to_full(_p):
            _gate = "fragment"
        elif is_sandbox_incompatible(_p):
            _gate = "sandbox"
        else:
            _br430 = blast_radius_of(str(_p.get("method") or ""),
                                     file=str(_p.get("file") or ""))
            if _br430 is None:
                _gate = "blast_unknown"
            elif _br430 > PENDING_GRADED_BLAST_MAX:
                _gate = "blast_over"
            else:
                _key430 = (str(_p.get("file") or "").replace("\\", "/"),
                           str(_p.get("method") or ""))
                if _key430 in PILOT_FIRST_BATCH:
                    _out["dispatchable"] += 1
                    _out["pilot_pass"] += 1
                    _gate = ""
                else:
                    _out["dispatchable"] += 1
                    _gate = "not_pilot"
        if _gate:
            _out["gates"][_gate] = _out["gates"].get(_gate, 0) + 1
        _out["detail"].append({"id": str(_p.get("id") or "")[:32],
                               "file": str(_p.get("file") or ""),
                               "method": str(_p.get("method") or ""),
                               "status": _st, "source": _src,
                               "gate": _gate or "pass"})
    return _out


def dispatch_runtime_verified_patches(limit: int = 1, framework: Any = None) -> dict:
    """主入口：每日派单 ≤1 条 runtime_verified 低风险补丁到 motor.execute，回写 runtime_verified。"""
    _fw = framework or get_dispatch_framework()
    if _fw is None:
        return {"status": "no_framework", "dispatched": 0}
    _sandbox = getattr(_fw, "organs", {}).get("代码沙箱")
    if _sandbox is None or not hasattr(_sandbox, "on_pulse"):
        return {"status": "no_sandbox", "dispatched": 0}
    if not getattr(_sandbox, "is_running", False):
        return {"status": "sandbox_stopped", "dispatched": 0}
    _hp = _history_path()
    if not os.path.isfile(_hp):
        return {"status": "no_history", "dispatched": 0}
    try:
        with open(_hp, encoding="utf-8") as _fh:
            _hist = json.load(_fh)
    except Exception as e:
        silent_exc(e, where="nucleus.evolution.patch_execution_dispatch::dispatch load history", level="debug")
        return {"status": "load_failed", "dispatched": 0}
    if isinstance(_hist, dict):
        _hist = _hist.get("patches") or []
    if not isinstance(_hist, list):
        return {"status": "history_not_list", "dispatched": 0}
    # ★第295批刀5：派单前先回扫全部 runtime_verified 低风险补丁，标记「片段→完整」可疑形态
    _rv_cands = [p for p in _hist if isinstance(p, dict)
                 and p.get("status") == "runtime_verified"
                 and p.get("risk_level") in ("低", "low")]
    _suspect_n = 0
    for _p in _rv_cands:
        if is_fragment_to_full(_p):
            _p["_295_suspect_morphology"] = True
            _p["_295_suspect_reason"] = "片段→完整(嵌套def风险)"
            _suspect_n += 1
    _selected = select_patch_for_execution(_hist, limit=limit)
    _sel_src = "pilot_whitelist"
    if not _selected:
        # ★第311批 刀1：首批试点白名单为空 ⇒ 走自动分诊（高置信低风险，单批仍 ≤1 条）。
        #   顺序不反：白名单是「先证明能跑通」的最窄边界，分诊是它的上位规则，
        #   白名单有料时优先级更高（确定性优先于统计置信）。
        _selected = select_for_auto_triage(_hist, limit=1)
        _sel_src = "auto_triage"
    if not _selected and _m363_pending_graded_on():
        # ★363刀A2：前两级（白名单 / 自动分诊）都读 history；本级**只补** pending 池的
        #   达标条目（裁决一门槛）。history 选择逻辑**一字未改**，pending 只做候选补充。
        _pend_rows = _m363_read_pending_rows()
        _selected = select_pending_candidates(
            _pend_rows, limit=1,
            pilot_only=_m363_pending_pilot_only())
        _sel_src = "pending_graded"
        _module_logger.info(
            "[363A2] 候选补充: pending池=%d 达标=%d 白名单内=%d 拒收=%s",
            len(_pend_rows), _M363_PENDING_REJ.get("passed", 0),
            max(0, _M363_PENDING_REJ.get("passed", 0)
                - _M363_PENDING_REJ.get("not_pilot", 0)),
            {k: v for k, v in get_m363_pending_rej().items() if v})
    # ★430批刀1：选中为空 ⇒ 出一行**结构性拒收归因**。
    #   任务书刀1 的目标是"让补丁真正流动"，而流动性为零时唯一有用的信息是
    #   "卡在哪一关"——否则「生成了也白生成」永远没人知道白在哪。
    if not _selected:
        try:
            _diag430 = pending_pool_diagnosis()
            _module_logger.info(
                "[430刀1][待派池诊断] 选中=0 来源=%s pending=%d 结构可派=%d 白名单内=%d "
                "拒收=%s 状态=%s 来源分布=%s",
                _sel_src, _diag430.get("rows", 0), _diag430.get("dispatchable", 0),
                _diag430.get("pilot_pass", 0), _diag430.get("gates") or {},
                _diag430.get("by_status") or {}, _diag430.get("by_source") or {})
        except Exception as _dg430e:
            silent_exc(_dg430e,
                       where="patch_execution_dispatch::dispatch pending_pool_diagnosis",
                       level="debug")
    # ★324批刀0：选中 ≠ 执行 ≠ 有副作用——三拆，且失败超限者转人工
    _n_selected = len(_selected)
    _blocked: list = []
    _dispatchable: list = []
    # ★326批刀1：一次派单只读一次侧账（传下去，避免每条候选各读一次盘）
    _m326_ledger = _m326_load_fail_ledger()
    for _p in _selected:
        _why = _m324_blocked_reason(_p, _m326_ledger)
        if _why:
            _blocked.append({"patch_id": str(_p.get("id", ""))[:32], "reason": _why})
            # ★331批刀4：**被拦也要计一次** —— 发现类补丁就死在这一层：
            #   它们在派单前被拦下，永远走不到沙箱，旧的"只统计执行失败"量不到它们，
            #   于是 cap 对它们不生效、失败件只增不消化。计次后累积到 cap 即自动转人工。
            _m331_note_blocked(_p.get("id"), reason=_why, category="dispatch_blocked")
            # ★422刀2：派单前被拦也算一次"尝试未成功"（冷却自身导致的拦截由
            #   `_m422_note_method_fail` 内部幂等忽略，不会自己给自己续命）
            _m422_note_method_fail(_p, reason=_why, category="dispatch_blocked")
            _module_logger.info(
                "[324刀0] 选中但转人工（不进沙箱）: patch=%s method=%s reason=%s",
                str(_p.get("id", ""))[:16], str(_p.get("method") or ""), _why)
            continue
        _dispatchable.append(_p)
    _results = []
    _conf_blocked_n = 0
    for _p in _dispatchable:
        _v = dispatch_and_verify(_sandbox, _p)
        if (_v.get("confirmation_required") is True
                and _v.get("confirmation_verified") is not True):
            _conf_blocked_n += 1
            _blocked.append({
                "patch_id": str(_p.get("id", ""))[:32],
                "reason": "confirmation_required:"
                + str(_v.get("confirmation_reason") or "missing_token")})
            _module_logger.warning(
                "[493.474][D7a] 无有效确认令牌 ⇒ 不派单/不改写记录: patch=%s reason=%s",
                str(_p.get("id") or "")[:24], _v.get("confirmation_reason"))
            continue
        _write_back(_p, _v)
        # ★430批刀1：**派单标记**。成功/失败都记次数（可看出重试了几轮），
        #   成功另记 `dispatched_ok`（供 `_m324_blocked_reason` 的同一条不重复派闸读取）。
        #   失败侧原有 324/326/331/422 四道累计与冷却，本处只补**成功侧**的缺口。
        try:
            _p["dispatch_count"] = int(_p.get("dispatch_count") or 0) + 1
        except (TypeError, ValueError) as _dc430e:
            silent_exc(_dc430e, where="patch_execution_dispatch::dispatch dispatch_count",
                       level="debug")
            _p["dispatch_count"] = 1
        _p["last_dispatch_at"] = time.time()
        # ★356刀1：应用成功 ⇒ 审计池 FIXED（六段闭环第 3 段接线）。
        if _v.get("success"):
            # ★372刀3（裁决 A3）：沙箱成功 ≠ 源码落地 ⇒ FIXED 只挂 landed 事件。
            #   沙箱成功/失败**独立留痕**（sandbox_ok / sandbox_ok_at），不与 landed 合并语义。
            _p["sandbox_ok"] = True
            _p["sandbox_ok_at"] = _v.get("executed_at") or time.time()
            _p["dispatched_ok"] = True
            _p["dispatched_ok_at"] = _p["sandbox_ok_at"]
            if _m372_landed_ok(_p):
                _m356_close_loop_fixed(_p)
            else:
                _M372_SANDBOX_ONLY["n"] = int(_M372_SANDBOX_ONLY.get("n", 0)) + 1
                _module_logger.debug(
                    "[372刀3] 沙箱成功但未落地 ⇒ 不置 FIXED: patch=%s file=%s"
                    "（累计 sandbox_only=%d；落地由 apply_all_pending 触发热路径）",
                    str(_p.get("id") or "")[:24], _p.get("file"),
                    _M372_SANDBOX_ONLY["n"])
        _results.append(_v)
    # 落盘（原子写；失败只 warning 不影响调度主流程）——有标记或有执行结果即落盘
    # ★493.474 D7a：若本轮仅有「未获确认」被拦（无任何执行结果），不写回历史记录
    #   （历史存量保留原样，不因无令牌派单而被改写）。
    if _results or (_suspect_n and not _conf_blocked_n):
        try:
            _tmp = _hp + ".m295.tmp"
            with open(_tmp, "w", encoding="utf-8") as _f:
                json.dump(_hist, _f, ensure_ascii=False, indent=2)
            os.replace(_tmp, _hp)
        except Exception as e:
            silent_exc(e, where="nucleus.evolution.patch_execution_dispatch::dispatch save history", level="debug")
    _module_logger.info("[行动面通电] 回扫=%d 可疑=%d 派单=%d 结果=%s",
                        len(_rv_cands), _suspect_n, len(_results),
                        [(r.get("patch_id"), r.get("success")) for r in _results])
    # ★第307批 刀3：定位失败分布（三类分开计数，一眼看出是「图缺」还是「file 字段过时」）
    _module_logger.info("[307刀3] 定位失败分布: no_node=%d file_mismatch=%d no_file=%d",
                        _LOCATE_FAIL_COUNTS[LOCATE_FAIL_NO_NODE],
                        _LOCATE_FAIL_COUNTS[LOCATE_FAIL_FILE_MISMATCH],
                        _LOCATE_FAIL_COUNTS[LOCATE_FAIL_NO_FILE])
    # ★324批刀0：三拆计数（`dispatched` 保留旧口径=已进沙箱执行，兼容既有读法）
    _applied = sum(1 for _r in _results if isinstance(_r, dict) and _r.get("success"))
    _blocked_reason = ""
    if _blocked:
        _blocked_reason = ";" .join(sorted({str(_b.get("reason") or "").split("(")[0]
                                            for _b in _blocked}))
    elif not _n_selected:
        _blocked_reason = _m324_rej_reason() or "no_candidate"
    # ★326批刀1：本拍涉及补丁的持久累计失败次数（选中/被拦都记，便于复盘）
    _m326_fc_trace: dict = {}
    for _p in list(_selected or []):
        try:
            _m326_fc_trace[str(_p.get("id") or "")[:32]] = int(
                _m326_persisted_fail_count(_p, _m326_ledger))
        except Exception as _e:
            silent_exc(_e, where="patch_execution_dispatch::_m326_fc_trace", level="debug")
    _m324_append_trace({
        "ts": time.time(),
        "selected_source": _sel_src,
        "dispatched_selected": _n_selected,
        "dispatched_applied": _applied,
        "dispatched_executed": len(_results),
        "dispatched_verify_failed": len(_results) - _applied,
        "blocked_reason": _blocked_reason,
        "blocked_detail": _blocked[:5],
        "reswept": len(_rv_cands),
        "patch_ids": [str((_r or {}).get("patch_id") or "")[:32] for _r in _results],
        # ★326批刀1：把**持久累计**失败次数写进留痕（重启后复算 cap 的唯一依据）
        "fail_count_persisted": _m326_fc_trace,
        "fail_count_ledger_version": _M326_FAIL_LEDGER_VERSION,
    })
    return {"status": "ok", "reswept": len(_rv_cands), "suspect": _suspect_n,
            "dispatched": len(_results), "results": _results,
            "dispatched_selected": _n_selected,
            "dispatched_applied": _applied,
            "dispatched_verify_failed": len(_results) - _applied,
            "blocked_reason": _blocked_reason,
            "selected_source": _sel_src}


# ===== ★339批刀1（E裁决）：O3「确认后自动派单」显式通道 =====
_M339_O3_SOURCES = ("o3_open_gate", "o3")
_M339_O3_ISSUE_TYPES = ("dead_code", "dead_code_candidate")


def _m350_read_history_rows(project_root: str | None = None) -> list:
    """★350刀4：读 `patch_history.json` 的行列表（读不到返空且留痕）。"""
    _p = (_history_path() if project_root is None
          else os.path.join(project_root, "data", "patches", "patch_history.json"))
    try:
        with open(_p, "r", encoding="utf-8") as _f:
            _d = json.load(_f)
        if isinstance(_d, dict):
            _d = _d.get("patches") or _d.get("history") or []
        return _d if isinstance(_d, list) else []
    except Exception as _e:
        silent_exc(_e, where="patch_execution_dispatch::_m350_read_history_rows", level="debug")
        return []


def _m350_clear_cancelled_pending(rows: list, hist_rows: list,
                                  *, pending_path: str = "") -> dict:
    """★350刀4：委派 `patch_lifecycle.clear_cancelled_pending`（**单一口径**）。

    `persist` 取环境开关 `PULSE_PENDING_CLEAR_PERSIST=1`：默认只在内存里标记，
不写生产台账（隔离约束；铁律198：写盘返回值必须上报）。
    """
    from nucleus.evolution.patch_lifecycle import clear_cancelled_pending as _ccp
    _persist = str(os.environ.get("PULSE_PENDING_CLEAR_PERSIST", "")).strip() in ("1", "true", "yes")
    _r = _ccp(rows, hist_rows, persist=_persist)
    _r["pending_path"] = pending_path
    return _r


def _m339_o3_dispatch_ready(patch: dict) -> tuple:
    """O3 条目是否具备「确认后自动派单」条件（纯函数，逐条可复算）。

    为什么**不看 status**：人工确认后 status=approved 只是"批过"，
    真正允许自动派单的是 `o3_auto_dispatch_ready is True` +
    `requires_confirmation is False`（由 `PatchManager.approve_o3_patch` 落的
    **显式标记**）——铁律153：禁"从理由串里找关键字"判断意图。

    **llm 类一律 False**（280刀3：永不自动，一字不改）。
    """
    if not isinstance(patch, dict):
        return False, "not_dict"
    _is_o3 = (patch.get("o3_dead_code") is True
              or str(patch.get("source") or "") in _M339_O3_SOURCES
              or str(patch.get("issue_type") or "") in _M339_O3_ISSUE_TYPES)
    if not _is_o3:
        return False, "not_o3"
    # ★350刀4：撤单残留最先判（它是**更强**的否定：已被人裁定不做）。
    #   放在 `o3_auto_dispatch_ready` 之前，否则清理后只会报 not_confirmed，
    #   看不出「它是被**撤单**摘掉的」这个不同事实（铁律166）。
    if patch.get("pending_cleared") is True:
        return False, "pending_cleared"
    if patch.get("o3_auto_dispatch_ready") is not True:
        return False, "not_confirmed"
    if patch.get("requires_confirmation") is not False:
        return False, "still_requires_confirmation"
    if patch.get("applied") is True:
        return False, "applied"
    if str(patch.get("status") or "") == "expired_pending":
        return False, "expired"
    return True, "ok"


# ===== ★345刀6：O3 判死候选 cap 豁免 + 验证并发 + attempt 台账 =====

#: O3 判死候选最多可豁免几次（裁决⑥B 的保底：第 2 次失败后仍转人工）
_O3_CAP_EXEMPT_MAX = 2

# ★378刀2（T-378-沙箱TTL冻结-1）：沙箱成功后的**冻结窗口**（秒）。
#   为什么要有：373刀5 让"沙箱成功 ≠ 落地"，于是补丁在落地前**每拍重跑一次沙箱**
#   —— 实测 `o3_dispatch_attempts=2`、`o3_sandbox_only` 每拍 +1，白烧沙箱且噪声堆积。
#   冻结到期的判据只认 `sandbox_ok_at`（373刀5 已留痕），不新开时点字段。
_M378_SANDBOX_TTL_SEC = 1800.0


def _m378_ttl_freeze_on() -> bool:
    """★378刀2 灰度开关（默认开）：关掉即逐字回到"每拍重派"。"""
    try:
        import config as _c
        return bool(getattr(_c, "ENABLE_M378_SANDBOX_TTL_FREEZE", True))
    except Exception as _e:
        silent_exc(_e, where="patch_execution_dispatch::_m378_ttl_freeze_on", level="debug")
        return True


def _m378_sandbox_age_sec(patch) -> float | None:
    """沙箱成功至今的秒数；没成功过/时点不可读 ⇒ None（= 不冻结）。"""
    if not isinstance(patch, dict) or patch.get("sandbox_ok") is not True:
        return None
    _at = patch.get("sandbox_ok_at")
    if not _at:
        return None
    try:
        return max(0.0, time.time() - float(_at))
    except (TypeError, ValueError) as _e:
        silent_exc(_e, where="patch_execution_dispatch::_m378_sandbox_age_sec", level="debug")
        return None

#: 沙箱验证并发上限（裁决⑦：试点 2-3；**派单仍串行**，只并发验证环节）
_M345_VERIFY_WORKERS = 2

#: 环境缺陷类失败的特征（失败原因在**环境**、不在补丁逻辑）
#:
#: 依据（344/345 两批踩过的实例）：
#:  · `NameError: name 'Any' is not defined` —— 沙箱包装器没预注入 typing 注解符号，
#:    合法代码被判失败（344刀1 已修）；
#:  · `ast_delete:*` —— 344 新增的**静态删除校验**错误码（缺目标/删后语法坏），
#:    它验证的是"这个删除动作本身合不合法"，不是"补丁代码写错了"；
#:  · `module_not_found` / `import_error` —— 子进程环境缺依赖。
#: ★补丁自身逻辑错（SyntaxError / 断言失败 / 输出不符）**不在此列**，照计 cap。
_ENV_FAILURE_MARKERS = (
    "nameerror: name 'any' is not defined",
    "nameerror: name 'dict' is not defined",
    "nameerror: name 'list' is not defined",
    "nameerror: name 'optional' is not defined",
    "nameerror: name 'union' is not defined",
    "module_not_found",
    "modulenotfounderror",
    "importerror",
    "no module named",
)

#: O3 静态删除校验错误码前缀（344 刀1② 引入；属"校验器判定"而非"代码错"）
_ENV_AST_PREFIX = "ast_delete:"


def _m345_env_failure_reason(patch: dict) -> str:
    """判断该 O3 条目上次失败是否属**环境缺陷类**。是则返回原因标签，否则空串。

    只看**证据字段**（`runtime_verify_result.detail` / `o3_dispatch_verdict` /
    `runtime_verify_error`），不按"补丁看起来像什么"猜（铁律153）。
    """
    _parts: list[str] = []
    _rvr = patch.get("runtime_verify_result")
    if isinstance(_rvr, dict):
        _parts.append(str(_rvr.get("detail", "") or ""))
        _parts.append(str(_rvr.get("error", "") or ""))
    for _k in ("runtime_verify_error", "apply_error", "o3_dispatch_verdict", "error"):
        _v = patch.get(_k)
        if _v:
            _parts.append(str(_v))
    _blob = " ".join(_parts).lower()
    if not _blob.strip():
        return ""
    if _ENV_AST_PREFIX in _blob:
        return "ast_delete_verifier"
    for _mk in _ENV_FAILURE_MARKERS:
        if _mk in _blob:
            return "env_typing_or_import"
    return ""


def _m345_may_exempt_cap(patch: dict, fail_count: int, fail_cap: int) -> tuple[bool, str, int]:
    """判定该 O3 条目能否**不计 cap 重派**。返回 `(可豁免, 原因, 已用次数)`。

    三条同时满足才豁免：
    1. `o3_dead_code is True`（只对判死候选，别的补丁不享受）；
    2. 失败原因判为环境缺陷类（`_m345_env_failure_reason` 非空）；
    3. 已豁免次数 < `_O3_CAP_EXEMPT_MAX`（保底：防无限豁免）。
    """
    if patch.get("o3_dead_code") is not True:
        return False, "", 0
    _used = int(patch.get("o3_cap_exempt_used") or 0)
    _reason = _m345_env_failure_reason(patch)
    if not _reason:
        return False, "", _used
    if _used >= _O3_CAP_EXEMPT_MAX:
        return False, _reason, _used
    return True, _reason, _used


#: 验证 attempt 台账（append-only jsonl；按 patch_id + attempt 记录，防 cap 计数互相污染）
_M345_ATTEMPT_LEDGER_REL = os.path.join("data", "patches", "patch_verify_attempts.jsonl")


def _m345_attempt_ledger_path(project_root: str | None = None) -> str:
    _root = str(project_root) if project_root else os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(_root, _M345_ATTEMPT_LEDGER_REL)


def _m345_note_attempt(patch: dict, verdict: dict, project_root: str | None = None,
                       attempt: int | None = None) -> bool:
    """把一次验证尝试落进 attempt 台账（`patch_id + attempt` 双键）。

    ★为什么需要它（烛微关键约束）：并发验证时多个补丁同时在跑，
      若失败只按 patch_id 累计，两个补丁的失败会串账、cap 判定互相污染。
      台账按 `patch_id + attempt` 记，事后可逐次回溯"第几次失败、失败在什么环节"。
    """
    try:
        _pid = str(patch.get("id") or "")
        if not _pid:
            return False
        _n = int(attempt if attempt is not None else (int(patch.get("o3_dispatch_attempts") or 0) + 1))
        _rec = {
            "patch_id": _pid,
            "attempt": _n,
            "ok": bool(verdict.get("success")),
            "error": str(verdict.get("error", "") or "")[:300],
            "execution_source": str(verdict.get("execution_source", "") or ""),
            "at": time.time(),
            "proc_gen": _m335_pg(),
        }
        _path = _m345_attempt_ledger_path(project_root)
        os.makedirs(os.path.dirname(_path), exist_ok=True)
        with open(_path, "a", encoding="utf-8") as _f:
            _f.write(json.dumps(_rec, ensure_ascii=False) + "\n")
        return True
    except (OSError, ValueError, TypeError) as _e:
        _module_logger.warning("[345cap] attempt 台账写入失败（不影响派单）: %s: %s",
                               type(_e).__name__, _e)
        return False


def verify_patches_concurrent(sandbox: Any, patches: list,
                              max_workers: int = 2,
                              project_root: str | None = None) -> list:
    """★345刀6（裁决⑦）：多补丁**并行**进沙箱验证（ThreadPool，上限可配 2-3）。

    边界（不改安全闸）：
      · **只并发验证**，派单仍串行（`hard_cap` 不变，谁先派谁后派由调用方按序决定）；
      · 每个补丁的 attempt 序号在**派发前**确定，避免并发下各自读到同一个旧值；
      · 结果按传入顺序返回（下游 write_back 依赖顺序，不能按完成先后）。
    """
    if not patches:
        return []
    # ★349刀11（P3 实验性）：**opt-in** 子进程池。
    #   为什么默认不开：沙箱对象跨进程不可 pickle ⇒ 子进程只能做 AST 层验证
    #   （`verify_kind="ast_only"`）。真正的沙箱语义仍在主进程线程池里。
    #   只有调用方显式 `PULSE_VERIFY_POOL=subproc` **且** `sandbox is None`
    #   （本就不要沙箱）时才切；任何异常**回落线程池**并留痕，不静默换路径。
    _pool_want = str(os.environ.get("PULSE_VERIFY_POOL", "") or "").strip().lower()
    if _pool_want == "subproc" and sandbox is None:
        try:
            from nucleus.evolution.subproc_verify_pool import verify_patches_subproc as _vps
            _sub = _vps(patches, project_root=project_root, max_workers=max_workers)
            _module_logger.info(
                "[349刀11] verify pool=subproc n=%d ok=%d verify_kind=ast_only",
                len(_sub), sum(1 for _x in _sub if _x.get("success")))
            return _sub
        except Exception as _e:
            silent_exc(_e, where="patch_execution_dispatch.verify_patches_concurrent subproc", level="debug")
            _module_logger.warning(
                "[349刀11] 子进程池不可用，回落线程池（不静默）: %s: %s",
                type(_e).__name__, _e)
    elif _pool_want == "subproc" and sandbox is not None:
        _module_logger.info(
            "[349刀11] 请求了 subproc 池但 sandbox 非 None（不可跨进程）⇒ 保持线程池")
    _mw = max(1, min(3, int(max_workers or 1)))
    _seq = [(i, _p, int(_p.get("o3_dispatch_attempts") or 0) + 1)
            for i, _p in enumerate(patches)]
    if _mw == 1 or len(_seq) == 1:
        _out = []
        for _i, _p, _att in _seq:
            _v = dispatch_and_verify(sandbox, _p, project_root=project_root)
            _m345_note_attempt(_p, _v, project_root=project_root, attempt=_att)
            _out.append((_i, _v))
    else:
        from concurrent.futures import ThreadPoolExecutor
        _out = []
        with ThreadPoolExecutor(max_workers=_mw,
                                thread_name_prefix="m345verify") as _pool:
            _futs = [(_i, _att, _pool.submit(dispatch_and_verify, sandbox, _p,
                                             project_root)) for _i, _p, _att in _seq]
            for _i, _att, _f in _futs:
                try:
                    _v = _f.result()
                except Exception as _e:  # 单个补丁失败不得拖垮整批
                    silent_exc(_e, where="patch_execution_dispatch.verify_patches_concurrent", level="debug")
                    _v = {"patch_id": patches[_i].get("id", ""), "success": False,
                          "error": f"verify_exc:{type(_e).__name__}"}
                _m345_note_attempt(patches[_i], _v, project_root=project_root, attempt=_att)
                _out.append((_i, _v))
    _out.sort(key=lambda x: x[0])
    return [_v for _, _v in _out]


def _m351_watch_zero_break(pending_rows: list, results: list | None,
                            project_root: str | None = None,
                            raw_pending_rows: list | None = None) -> list:
    """★351刀3：破零观察位**具名**监控——只观测，不改派单行为。

    为什么挂在派单出口而不是单起一个定时器：破零这件事只在「有一拍真的派了」
    或「有一拍没得派」这两种时刻才有意义；离开派单拍去轮询读到的是别的代次。
    `selected=0` 本身就是要观测的事实（选了没派 / 根本没选），所以
    **无候选的早退路径也要打这一行**，不能只在成功时打。
    """
    try:
        from nucleus.evolution import zero_break_judge as _zb351
        _hrows = _m350_read_history_rows(project_root)
        # ★385刀1：先自愈观察位 —— 384刀2 清零把唯一观察位删掉后，破零判据
        #   恒返 `not_in_pool` 且那是**正常返回值**（不报警）⇒ 静默失明。
        #   挂在这里而不是启动钩子：破零只在「有一拍真的派了/没得派」时才有意义，
        #   与 351 批挂派单出口的理由一致；而且没有可靠的"启动完成"钩子可挂。
        _heal = _zb351.self_heal_watch(pending_rows, _hrows,
                                       raw_pending_rows=raw_pending_rows)
        # ★385刀1：只在**状态变化**时告警 —— 本函数每拍派单都调，无条件打会刷屏。
        if _heal.get("changed"):
            if _heal.get("state") == "healed":
                # ★407刀3：补了哪几条、跳过了哪几条、补完还剩几个能派单 —— 一行给全。
                #   只报 added 不报 skipped，读日志的人会以为"pending 里就这些，全补上了"。
                # ★407刀3：**保留 385 批的日志前缀原样**（385 的测试按串匹配它），
                #   新读数接在同一行后面 —— 加信息不该以改旧措辞为代价。
                _module_logger.warning(
                    "[385刀1] 破零观察位在 pending 里全失效 ⇒ 已自愈补位:"
                    " [407刀3] added=%s skipped(死状态)=%s active=%d eligible=%d/%d"
                    " pending=%d",
                    list(_heal.get("added_all") or []), list(_heal.get("skipped") or []),
                    int(_heal.get("n_active") or 0), int(_heal.get("n_eligible") or 0),
                    int(_heal.get("capacity") or 0), int(_heal.get("pending_rows") or 0))
            elif _heal.get("state") == "only_expired":
                # ★407刀3：与 no_candidate 分开报 —— 前者该去**重新排发**，
                #   后者该去**造补丁**；合成一句会把人引到错的方向。
                _module_logger.warning(
                    "[407刀3] 破零观察位无一条存活，且 pending 里的 O3 候选**全是死状态**:"
                    " skipped=%s 死状态=%s active=%d eligible=%d ⇒ 可派单观察位=0。"
                    "处置方向是重新排发（不是造补丁）。只告警一次，状态变化才再报",
                    list(_heal.get("skipped") or []),
                    list(_heal.get("dead_active") or []),
                    int(_heal.get("n_active") or 0), int(_heal.get("n_eligible") or 0))
            elif _heal.get("state") == "all_cancelled":
                # ★493.195B：raw 全被 350 撤单 —— 该补新 O3 供给，不是重排旧 ID
                _module_logger.warning(
                    "[385刀1] 破零观察位无可派单：raw pending 已全部撤单"
                    "（pending_cleared），需补新 O3 供给（不是重新排发旧 ID）:"
                    " active=%d raw=%d",
                    int(_heal.get("n_active") or 0),
                    int(_heal.get("raw_pending_rows") or 0))
            elif _heal.get("state") == "no_active_candidate":
                _module_logger.warning(
                    "[385刀1] 破零观察位无可派单：raw pending 有效但均非 O3 候选:"
                    " active=%d raw=%d",
                    int(_heal.get("n_active") or 0),
                    int(_heal.get("raw_pending_rows") or 0))
            elif _heal.get("state") in ("no_candidate", "no_pending"):
                _module_logger.warning(
                    "[385刀1] 破零观察位在 pending 里全失效且**无法自愈**:"
                    " state=%s why=%s active=%d eligible=%d pending=%d"
                    " ⇒ 破零判据已失明，需人工补位（只告警一次，状态变化才再报）",
                    _heal.get("state"), _heal.get("why"),
                    int(_heal.get("n_active") or 0), int(_heal.get("n_eligible") or 0),
                    int(_heal.get("pending_rows") or 0))
        else:
            # ★407刀3：状态没变也要让「可派单数」可见 —— 406 的教训是
            #   "数量够 ≠ 能派单"，而旧日志只在状态变化时出声，
            #   稳态运行下一个字都不打，等于数字永远不被人看见。这里用 DEBUG。
            _module_logger.debug(
                "[407刀3] 观察位读数: state=%s active=%d eligible=%d 死状态=%s pending=%d",
                _heal.get("state"), int(_heal.get("n_active") or 0),
                int(_heal.get("n_eligible") or 0), list(_heal.get("dead_active") or []),
                int(_heal.get("pending_rows") or 0))
        _ws = _zb351.watch_batch(None,
                                 pending_rows=pending_rows,
                                 history_rows=_hrows, results=results,
                                 project_root=project_root)
        _dead = [_w.get("patch_id") for _w in _ws
                 if str(_w.get("verdict") or "") == "not_in_pool"]
        if _dead:
            # ★385刀1：缺失**必须可见** —— 改前它是正常返回值，日志里只有
            #   `verdict=not_in_pool`，与"这一拍没派单"长得一样。
            _module_logger.warning(
                "[385刀1] 观察位缺失（not_in_pool）%d 个: %s ⇒ 这些位已被清空/改名，"
                "破零对它无读数", len(_dead), _dead)
        for _w in _ws:
            _module_logger.info("[351破零] %s proc_gen=%s",
                                _zb351.watch_line(_w), _m335_pg())
            # ★385刀2：DL3 影子账本（patch 域）。开关默认关 ⇒ 内部第一行
            #   就返回，不构造对象也不写盘；异常绝不影响派单。
            try:
                from nucleus.decision import shadow as _dec385
                _dec385.observe_patch(
                    patch_id=str(_w.get("patch_id") or ""),
                    file=str(_w.get("file") or ""),
                    status=str(_w.get("verdict") or ""),
                    dispatched=bool(_w.get("selected_gt_0")),
                    evidence=["zero_break_watch:{}".format(_w.get("patch_id")),
                              "verdict:{}".format(_w.get("verdict"))],
                )
            except Exception as _dec_e:
                silent_exc(_dec_e, where="patch_execution_dispatch::385DL3影子patch",
                           level="debug")
        return _ws
    except Exception as _e:
        silent_exc(_e, where="patch_execution_dispatch::351破零观察",
                   level="warning")
        return []

def dispatch_o3_approved(limit: int = 1, framework: Any = None,
                         project_root: str | None = None,
                         pending_path: str | None = None,
                         sandbox: Any = None) -> dict:
    """★339批刀1：O3 条目「确认后自动派单」**唯一执行入口**。

    与 `dispatch_runtime_verified_patches` 的区别（三条，都是"不拆安全闸"）：
      · 数据源不同：本函数读 `pending_patches.json`（O3 入池在待修池），
        主流程读 `patch_history.json`；
      · 词条不同：本函数只认 `o3_auto_dispatch_ready=True`（人已裁决），
        不走 `select_for_auto_triage` 的 `risk=低 & trust≥40 & blast≤1`（那是**无人裁决**时
        的代替判据；O3 的 risk 本来就是「高」，拿它拦 O3 等于永不派）；
      · 仍保留硬约束：`_DISPATCH_FAIL_CAP`（连续验证失败到 cap ⇒ 转人工）、
        沙箱 `motor.execute` 隔离执行（绝不 apply 到源码）、单批硬上限 1。

    Args:
        limit: 单批派单数（硬上限 1，与主流程同档）
        framework / sandbox: 沙箱注入（隔离验证用 fake）
        project_root / pending_path: **路径注入**（铁律158：隔离验证不得写生产）

    Returns:
        dict: {status, dispatched, results, pool, rejected, ...}
    """
    _path = _m335_pending_path(project_root, pending_path)
    _rows, _shape = _m335_read_pending(_path)
    if _shape in ("bad", "dict:empty"):
        _module_logger.warning(
            "[339审批][O3派单] 待修池结构不可判定（%s）⇒ 本轮不写"
            "（不覆盖他方账）", _shape)
        return {"status": "unavailable", "dispatched": 0,
                "reason": "待修池结构不可判定"}
    _rej = {"not_o3": 0, "not_confirmed": 0,
            "still_requires_confirmation": 0, "applied": 0,
            "expired": 0, "cap": 0, "pending_cleared": 0,
            # ★493.474 D7a：无有效一次性确认令牌被拦条数（不执行/不写回）
            "confirmation_required": 0,
            # ★422刀2：方法级冷却拦下的条数（与 cap 分开计数，便于分辨卡在哪一层）
            "cooldown_24h": 0,
            # # ★378刀2（T-378-沙箱TTL冻结-1）：沙箱成功后在 TTL 内被冻结的条数（
            #   它是"**没白跑**"的凭证 —— 有计数就说明冻结真的挡住了重派）。
            "sandbox_ttl": 0}
    # ★350刀4：每批先对账一次（pending × patch_history），撤单的当场摘出。
    #   默认 persist=False：本次只在内存里标记、不写生产数据（隔离约束）；
    #   待重启窗由运维开关打开落盘。
    _rows_raw = _rows   # ★493.195B：350 撤单过滤前的原始行（供 raw/active 分离判据）
    try:
        _hist_rows = _m350_read_history_rows(project_root)
        _cl = _m350_clear_cancelled_pending(_rows, _hist_rows, pending_path=_path)
        if _cl.get("cleared"):
            _rows_raw = list(_rows)   # 标记已打在原 dict 上，浅拷贝即可保留 pending_cleared
            _rows = [r for r in _rows if not (isinstance(r, dict)
                                             and r.get("pending_cleared") is True)]
            _rej["pending_cleared"] = int(_cl["cleared"])
    except Exception as _cle:
        silent_exc(_cle, where="patch_execution_dispatch::350撤单清理",
                   level="warning")
    _ledger = _m326_load_fail_ledger()
    _cands: list = []
    for _p in _rows:
        _ok, _why = _m339_o3_dispatch_ready(_p)
        if not _ok:
            if _why in _rej:
                _rej[_why] += 1
            continue
        # # ★378刀2（T-378-沙箱TTL冻结-1）：沙箱刚成功过 ⇒ TTL 内不重派（落地走 apply_all_pending
        #   热路径；本函数重派也**不会**让补丁落地，只会重复烧沙箱）。
        _sb_age = _m378_sandbox_age_sec(_p)
        if (_sb_age is not None and _sb_age < _M378_SANDBOX_TTL_SEC
                and _m378_ttl_freeze_on()):
            _rej["sandbox_ttl"] = int(_rej.get("sandbox_ttl", 0)) + 1
            _module_logger.info(
                "[378刀2][O3派单] 沙箱成功未满 TTL ⇒ 冻结不重派: patch=%s age=%.0fs ttl=%.0fs",
                str(_p.get("id") or "")[:24], _sb_age, _M378_SANDBOX_TTL_SEC)
            continue
        _fc = _m326_persisted_fail_count(_p, _ledger)
        if _fc >= _DISPATCH_FAIL_CAP:
            # ★345刀6（裁决⑥B）：环境缺陷类失败后的重派**不计 cap**。
            #   病根：20:59:23 `剔除已cap ⇒ 转人工: fail_count=2 cap=2` ——
            #   两次失败都是 `NameError: name 'Any' is not defined`（沙箱没预注入
            #   typing 注解符号，合法代码被判失败）。344刀1 把注入修好了，
            #   可这条已被 cap 锁死，**修好执行层也不会重派**（336 fcef 死锁同型复发）。
            #   处置：失败原因是环境缺陷 ⇒ 该次不计 cap；补丁自身逻辑错照计。
            #   保底：最多豁免 _O3_CAP_EXEMPT_MAX 次，之后仍转人工（防无限豁免）。
            _exempt, _ex_reason, _ex_used = _m345_may_exempt_cap(_p, _fc, _DISPATCH_FAIL_CAP)
            if _exempt:
                _p["o3_cap_exempt_used"] = _ex_used + 1
                _p["o3_cap_exempt_last_at"] = time.time()
                _module_logger.info(
                    "[345cap] o3_judge_candidate 豁免: %s reason=%s "
                    "fail_count=%d cap=%d used=%d/%d proc_gen=%s",
                    str(_p.get("id") or "")[:24], _ex_reason, _fc,
                    _DISPATCH_FAIL_CAP, _ex_used + 1, _O3_CAP_EXEMPT_MAX, _m335_pg())
            else:
                _rej["cap"] += 1
                _module_logger.info(
                    "[339审批][O3派单] 剔除已cap ⇒ 转人工: patch=%s fail_count=%d cap=%d"
                    "（豁免不可用: %s）",
                    str(_p.get("id") or "")[:24], _fc, _DISPATCH_FAIL_CAP,
                    _ex_reason or ("非环境缺陷" if _p.get("o3_dead_code") is True
                                   else "非O3判死候选"))
                continue
        # ★422刀2：O3 通道同样受方法级冷却约束（两通道同口径，否则绕道即绕过）
        if _m422_cooldown_reason(_p):
            _rej["cooldown_24h"] = int(_rej.get("cooldown_24h", 0)) + 1
            _module_logger.info(
                "[422刀2][O3派单] 方法冷却中 ⇒ 不派单: patch=%s reason=%s "
                "file=%s method=%s proc_gen=%s",
                str(_p.get("id") or "")[:24], _M422_COOLDOWN_REASON,
                _m422_pair_of(_p)[0], _m422_pair_of(_p)[1], _m335_pg())
            continue
        _cands.append(_p)
    if not _cands:
        _module_logger.info(
            "[339审批][O3派单] 无待派条目（待修池 %d 条；拒收 %s） proc_gen=%s",
            len(_rows), _rej, _m335_pg())
        # ★351刀3：没得派也是观测事实（selected=0），照打具名行
        _m351_watch_zero_break(_rows, None, project_root,
                              raw_pending_rows=_rows_raw)
        return {"status": "no_candidate", "dispatched": 0,
                "pool": len(_rows), "rejected": dict(_rej)}
    _sb = sandbox
    if _sb is None:
        _fw = framework or get_dispatch_framework()
        _sb = (getattr(_fw, "organs", {}).get("代码沙箱")
               if _fw is not None else None)
    if _sb is None or not hasattr(_sb, "on_pulse"):
        return {"status": "no_sandbox", "dispatched": 0, "pool": len(_rows)}
    if not getattr(_sb, "is_running", False):
        return {"status": "sandbox_stopped", "dispatched": 0, "pool": len(_rows)}
    try:
        _lim = max(0, min(1, int(limit)))
    except (TypeError, ValueError) as _le339:
        _module_logger.debug("[339刀1] limit 非整数，按 1 处理: %s: %s",
                             type(_le339).__name__, _le339)
        _lim = 1
    _results: list = []
    # ★345刀6：验证环节可并行（派单仍串行——谁进沙箱由本列表顺序决定，
    #   安全闸 `_DISPATCH_HARD_CAP` 不变）。生产 `limit=1` 时与串行完全等价。
    _batch = _cands[:_lim]
    _verdicts = verify_patches_concurrent(_sb, _batch, max_workers=_M345_VERIFY_WORKERS,
                                         project_root=project_root)
    for _p, _v in zip(_batch, _verdicts):
        if (_v.get("confirmation_required") is True
                and _v.get("confirmation_verified") is not True):
            _rej["confirmation_required"] = int(
                _rej.get("confirmation_required", 0)) + 1
            _module_logger.warning(
                "[493.474][D7a] O3 无有效确认令牌 ⇒ 不执行/不改写: patch=%s reason=%s",
                str(_p.get("id") or "")[:24], _v.get("confirmation_reason"))
            continue
        _write_back(_p, _v)
        _p["o3_dispatched_at"] = time.time()
        _p["o3_dispatch_attempts"] = int(_p.get("o3_dispatch_attempts") or 0) + 1
        if _v.get("success"):
            # ★373刀5（与 372 刀3 同型 · 裁决 A3）：沙箱成功 ≠ 源码落地。
            #   原实现沙箱一成功就置 `applied=True/applied_at=now`，把"沙箱跑通"
            #   冒充"补丁已落到源码" —— 与 372 刀3 修掉的 `:2846-2857` 是同一个错误，
            #   只是发生在 O3 确认后派单这条**独立通道**上（主流程改了它没改）。
            #   现在：沙箱结果独立留痕（sandbox_ok / sandbox_ok_at），
            #   `applied` 只认 `landed is True`（与主流程共用同一判据 `_m372_landed_ok`）。
            _p["sandbox_ok"] = True
            _p["sandbox_ok_at"] = _v.get("executed_at") or time.time()
            if _m372_landed_ok(_p):
                _p["applied"] = True
                # 落地时间优先取既有值（PatchManager 真落地时写的 applied_at/landed_at），
                # 都没有才用当前时刻 —— 不能拿"本次派单时刻"冒充落地时刻。
                _p["applied_at"] = (_p.get("applied_at") or _p.get("landed_at")
                                    or time.time())
                _p["o3_dispatch_verdict"] = "applied"
                # ★374刀2（T-373-O3通道闭环缺口-1）：与主通道 `:2857` 对齐 ——
                #   落地成功必须回写审计池 FIXED。373 刀5 只把 applied/applied_at
                #   归位到落地事件上，**漏了闭环这一句** ⇒ O3 通道消费的补丁
                #   status 永远停在 claimed/open，破零的 set_status(FIXED) 首条
                #   落不到这条通道上。复用同一函数、同一状态机，不新建写口。
                _m356_close_loop_fixed(_p)
            else:
                # `sandbox_only` 是**新增取值**：消费方 `self_inspector` 只认
                # `== "applied"`（等值判据），故新增取值不会被误判成已应用。
                _p["o3_dispatch_verdict"] = "sandbox_only"
                _M373_O3_SANDBOX_ONLY["n"] = int(_M373_O3_SANDBOX_ONLY.get("n", 0)) + 1
                _module_logger.debug(
                    "[373刀5] O3 沙箱成功但未落地 ⇒ 不置 applied: patch=%s file=%s"
                    "（累计 o3_sandbox_only=%d；落地由 apply_all_pending 触发热路径）",
                    str(_p.get("id") or "")[:24], _p.get("file"),
                    _M373_O3_SANDBOX_ONLY["n"])
        else:
            _p["o3_dispatch_verdict"] = "verify_failed"
        _results.append(_v)
        _module_logger.info(
            "[339审批][O3派单] 执行%s patch=%s %s::%s success=%s"
            "（**确认后自动派单，无二次审批**） proc_gen=%s",
            "成功" if _v.get("success") else "失败",
            str(_p.get("id") or "")[:24], _p.get("file"), _p.get("method"),
            bool(_v.get("success")), _m335_pg())
    if _results:
        try:
            if _shape == "list" or _shape == "missing":
                _payload: Any = _rows
            elif _shape.startswith("dict:"):
                _payload = {_shape.split(":", 1)[1]: _rows}
            else:
                _payload = _rows
            # ★356刀11（洞鉴DJ4-03）：TTL 回写也走唯一写口（与 PatchManager /
            #   AutoApprover 共享同一进程内锁），否则三者读-改-写仍可交错。
            try:
                from nucleus.evolution.pending_write import write_pending
                _pw356 = write_pending(_payload, path=_path, writer="dispatch_ttl")
                if not _pw356.get("ok"):
                    raise OSError("write_pending: %s" % (_pw356.get("why") or "failed"))
            except ImportError as _e_imp24:
                # ★493.129 P1-24：取不到写口模块 ⇒ 降级无锁原子写，但不得静默
                _module_logger.warning(
                    "[339审批][O3派单] 写口模块不可用（降级为无锁原子写）: %s",
                    type(_e_imp24).__name__)
                _m335_atomic_write_json(_path, _payload)
        except OSError as _e:
            silent_exc(_e, where="PatchExecutionDispatch.dispatch_o3_approved write",
                       level="warning")
            _module_logger.warning(
                "[339审批][O3派单] 回写待修池失败 %s：%s: %s",
                _path, type(_e).__name__, _e)
            return {"status": "write_failed", "dispatched": len(_results),
                    "results": _results}
    # ★339刀2：O3 派单**也要留痕**——否则 `consumer_connected` 第 2 条
    #   （"同一 proc_gen 内产生 dispatched 记录"）永远 false，不是没派，
    #   而是"派了没记账"——与 333刀2 同型坑。`selected_source=o3_approved`
    #   让读方能分辨两条派单渠道。
    try:
        _m324_append_trace({
            "ts": time.time(),
            "selected_source": "o3_approved",
            "dispatched_selected": len(_results),
            "dispatched_applied": sum(1 for _r in _results
                                      if isinstance(_r, dict) and _r.get("success")),
            "dispatched_executed": len(_results),
            "dispatched_verify_failed": sum(1 for _r in _results
                                            if isinstance(_r, dict)
                                            and not _r.get("success")),
            "blocked_reason": "",
            "blocked_detail": [],
            "reswept": len(_rows),
            "patch_ids": [str((_r or {}).get("patch_id") or "")[:32]
                          for _r in _results],
            "channel": "o3_confirmed_auto",
        })
    except Exception as _tre:
        silent_exc(_tre, where="patch_execution_dispatch.dispatch_o3_approved trace",
                   level="warning")
    # ★351刀3：本拍真派了 ⇒ 四条件结果当场具名落日志（可 grep [351破零]）
    _m351_watch_zero_break(_rows, _results, project_root,
                          raw_pending_rows=_rows_raw)
    return {"status": "ok", "dispatched": len(_results), "results": _results,
            "pool": len(_rows), "rejected": dict(_rej),
            "candidates": len(_cands)}


def register_with_daily_schedule(scheduler: Any = None) -> str:
    """把派单挂入 DailyScheduler 每日钩子（单批上限 1 条，每日 1 次）。"""
    if scheduler is None:
        from nucleus.self_awareness.DailyScheduler import get_daily_scheduler
        scheduler = get_daily_scheduler()
    # ★317批刀0：优先挂「节拍钩子」（挂既有 60s 轮询，按 interval 自节流）；
    #   不支持 tick 的调度器退回原日频钩子（行为不变）。
    if hasattr(scheduler, "add_tick_hook"):
        _module_logger.info(
            "[317刀0][分诊节拍] 注册 tick 钩子（默认日频 86400s，"
            "config.PATCH_DISPATCH_INTERVAL_SEC 可加密）")
        return scheduler.add_tick_hook("patch_execution_dispatch_317_tick",
                                       dispatch_on_tick)
    if not hasattr(scheduler, "add_daily_hook"):
        return ""
    return scheduler.add_daily_hook(
        "patch_execution_dispatch_295",
        lambda: dispatch_runtime_verified_patches(limit=1))
