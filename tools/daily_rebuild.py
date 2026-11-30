#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.34 刀4：self_index / effects_cards / intent_map 每日重建。

背景（任务书刀4）：这三份文件此前要么不落盘、要么手写一次性、要么从不重建，
导致「self_index 启动即从磁盘加载旧快照、重启也不会更新」「effects_cards /
intent_map 根本没有每日重建入口」。验收要求：**三份文件的 generated_at 都是当天**。

本脚本统一重建逻辑（也可被 DailyScheduler 每日钩子调用）：
  * ``data/self_index/self_index.json`` ← ``SelfIndexStore().save()``
    （store.build() 自带 generated_at，文件自带时间戳）
  * ``data/intent_map.json``           ← ``exporters.export_intent_map()``
  * ``data/effects_cards.json``        ← 从 ``self_index/fastpath._ANATOMY_FACTS`` 派生

并提供 ``register_daily_rebuild_schedule()``，挂进 DailyScheduler 与 493.33 的
daily job 同挂点，每日至少重建一次。
"""
import json
import os
import sys
from datetime import datetime, timezone

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config  # noqa: E402
from nucleus._silent_except import silent_exc  # noqa: E402

# ★493.38 刀2：三份产物统一落 data/self_index/（与消费端 fastpath/store 的 DEFAULT_ROOT 对齐）。
SELF_INDEX_REL = os.path.join("data", "self_index", "self_index.json")
INTENT_MAP_REL = os.path.join("data", "self_index", "intent_map.json")
EFFECTS_CARDS_REL = os.path.join("data", "self_index", "effects_cards.json")

DAILY_REBUILD_HOOK = "m49334_daily_rebuild"


def _now_str():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


DAILY_REVIEW_LOG_REL = os.path.join("data", "monitor", "daily_review_run_log.jsonl")


def _log_daily_review(result) -> None:
    """★493.37 刀1：记录每日复核生成的日期/条数/路径，可追溯（数据文件，gitignored）。"""
    _path = os.path.join(_ROOT, DAILY_REVIEW_LOG_REL)
    _dir = os.path.dirname(_path)
    if _dir:
        os.makedirs(_dir, exist_ok=True)
    _rec = {
        "ts": _now_str(),
        "date": (result or {}).get("date"),
        "path": (result or {}).get("path"),
        "added": (result or {}).get("added"),
        "after": (result or {}).get("after"),
        "ok": (result or {}).get("ok"),
    }
    try:
        with open(_path, "a", encoding="utf-8") as _f:
            _f.write(json.dumps(_rec, ensure_ascii=False) + "\n")
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="daily_rebuild.log_daily_review", level="debug")


def build_self_index(root: str | None = None) -> str | None:
    """重建并落盘 Self-Index（store.build() 自带 generated_at）。"""
    from nucleus.self_index.store import SelfIndexStore
    _s = SelfIndexStore(root=root)
    return _s.save()


def build_intent_map(out_path: str = INTENT_MAP_REL) -> str | None:
    """从 QICA INTENT_TO_METHOD + 样本导出意图映射，落盘 intent_map.json。"""
    from nucleus.self_index import exporters
    _d = exporters.export_intent_map()
    _dir = os.path.dirname(out_path)
    if _dir:
        os.makedirs(_dir, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as _f:
        json.dump(_d, _f, ensure_ascii=False, indent=2)
    return out_path


def build_effects_cards(out_path: str = EFFECTS_CARDS_REL) -> str | None:
    """从 _ANATOMY_FACTS 派生器官卡，并**保留**已有证据卡（from/to/event）。

    ★493.38 刀2：统一落 data/self_index/（消费端 fastpath 读此处）；写入前读取同路径旧文件，
    保留其中带 from/to 的「证据卡」（493.13/493.16 生成的 file:line 效果卡），避免路径统一
    后把旧证据卡覆盖丢失。新器官卡（organ/system/location/function/state）追加在后。
    """
    from nucleus.self_index.fastpath import _ANATOMY_FACTS
    _existing = []
    if os.path.isfile(out_path):
        try:
            with open(out_path, encoding="utf-8") as _f:
                _old = json.load(_f)
            _existing = _old.get("cards", []) if isinstance(_old, dict) else _old
            _existing = [c for c in _existing
                         if isinstance(c, dict) and c.get("from") and c.get("to")]
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="daily_rebuild.effects_cards.read_old", level="debug")
    _cards = list(_existing)
    for _organ, _v in _ANATOMY_FACTS.items():
        _cards.append({
            "organ": _organ,
            "system": _v.get("system"),
            "location": _v.get("location"),
            "function": _v.get("function"),
            "state": _v.get("state"),
        })
    _d = {
        "generated_at": _now_str(),
        "version": getattr(config, "SELF_INDEX_VERSION", ""),
        "card_count": len(_cards),
        "cards": _cards,
    }
    _dir = os.path.dirname(out_path)
    if _dir:
        os.makedirs(_dir, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as _f:
        json.dump(_d, _f, ensure_ascii=False, indent=2)
    return out_path


def run_daily_rebuild() -> dict:
    """跑一轮三份文件重建 + A/B 真值每日扩容。单项失败不影响其它项（兜底 silent_exc）。"""
    # ★曈曈自主补丁自动收口：先收口曈曈未提交改动，再跑数据重建（best-effort）。
    # 防止长期运行后工作区堆积曈曈补丁改动（见 tools/evolution/auto_commit_own_patches.py）。
    try:
        import subprocess as _sp
        _sp.run(
            [sys.executable,
             os.path.join(_ROOT, "tools", "evolution", "auto_commit_own_patches.py")],
            cwd=_ROOT, capture_output=True, text=True,
            encoding="utf-8", errors="replace",
        )
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="daily_rebuild.own_patch_commit", level="warning")
    _a = _b = _c = None
    try:
        _a = build_self_index()
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="daily_rebuild.self_index", level="warning")
    try:
        _b = build_intent_map()
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="daily_rebuild.intent_map", level="warning")
    try:
        _c = build_effects_cards()
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="daily_rebuild.effects_cards", level="warning")
    # ★493.35 刀5：统一每日重建真触发——A/B 真值随非 gold 样本增长而每日增量扩容。
    _ab = 0
    try:
        from tools.m49335_ab_rebuild import expand_daily
        _ab = expand_daily(limit=5)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="daily_rebuild.ab_expand", level="warning")
    # ★493.37 刀1：每日复核文件生成（每日自动化做真；活体 DailyScheduler 每日钩子调用）。
    #   幂等：create_daily 按 id 去重、只增不改历史日；_log_daily_review 留痕可追溯。
    _review = None
    try:
        from tools.m49331_daily_review import create_daily as _create_daily
        _review = _create_daily()
        _log_daily_review(_review)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="daily_rebuild.daily_review", level="warning")
    return {
        "self_index": _a,
        "intent_map": _b,
        "effects_cards": _c,
        "ab_expand": _ab,
        "daily_review": _review,
        "generated_at": _now_str(),
    }


def register_daily_rebuild_schedule(scheduler=None):
    """把每日重建挂进 DailyScheduler（与 493.33 的 daily job 同挂点）。

    返回挂载后的调度器实例；总线 / 调度器不可用时返回 None（不影响启动）。
    """
    try:
        from nucleus.self_awareness.DailyScheduler import get_daily_scheduler
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="daily_rebuild.register:import", level="debug")
        return None
    _sched = scheduler or get_daily_scheduler()
    if _sched is None:
        return None
    try:
        if hasattr(_sched, "add_daily_hook"):
            _sched.add_daily_hook(DAILY_REBUILD_HOOK, run_daily_rebuild)
        else:
            _sched._m49334_rebuild_attached = True  # 兜底：仅记归属
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="daily_rebuild.register.hook", level="warning")
        return None
    return _sched


def main() -> int:
    _r = run_daily_rebuild()
    print("493.34 刀4 每日重建完成:", json.dumps(_r, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
