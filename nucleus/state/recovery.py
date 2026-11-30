# -*- coding: utf-8 -*-
"""493.52 刀1：薄 RecoveryManager —— 多状态恢复编排。

**不做第二套回放实现**：`StateCommitter.recover()` 已是单状态原语，本模块只做薄编排。

分工铁律（不得越界）：
  * `StateCommitter`：写 + 单状态 WAL 回放（唯一回放实现）；
  * `RecoveryManager`：多状态编排、启动顺序、只读决策、告警；
  * `RecoveryManager` 只读 manifest 做决策，**不自己写 WAL/manifest**。

只读决策：任一状态 recover 返回 `readonly=True` → 全局只读 + 告警（silent_exc error 级）。
"""
from __future__ import annotations

from nucleus._silent_except import silent_exc


class RecoveryManager:
    """多状态恢复编排器。

    用法::

        mgr = RecoveryManager({"life_state": get_state_committer()})
        result = mgr.recover_all()
        # result = {status, states, readonly, global_readonly, errors}
    """

    def __init__(self, committers: dict):
        self._committers = dict(committers or {})

    # ── 只读属性（便于测试/上层读取） ──
    @property
    def committers(self) -> dict:
        return dict(self._committers)

    def recover_all(self) -> dict:
        """逐状态回放 + 汇总；任一 readonly → 全局只读 + 告警。"""
        _states: dict[str, dict] = {}
        _errors: dict[str, str] = {}
        _readonly: list[str] = []
        for _name, _c in self._committers.items():
            try:
                _r = _c.recover()
                if not isinstance(_r, dict):
                    _r = {"recovered": False, "reason": "bad_result"}
                _states[_name] = _r
                if _r.get("readonly"):
                    _readonly.append(_name)
            except Exception as _e:  # noqa: BLE001
                silent_exc(_e, where=f"RecoveryManager::recover_all:{_name}",
                           level="warning")
                _errors[_name] = f"{type(_e).__name__}: {_e}"
        _global_readonly = bool(_readonly)
        if _global_readonly:
            # ★493.53 刀1（E8）：把只读闸落到 committer 自身——此前只汇总成返回值，
            #   调用方仍可继续 commit（假保护）。置位后 commit 一律拒绝。
            for _name in _readonly:
                _c = self._committers.get(_name)
                _mk = getattr(_c, "mark_readonly", None)
                if callable(_mk):
                    _mk("recover_readonly")
                else:
                    silent_exc(RuntimeError(f"{_name} 无 mark_readonly"),
                               where="RecoveryManager::recover_all:no_marker",
                               level="warning")
            # 只读必须显式告警（error 级），不静默降级
            silent_exc(RuntimeError(f"状态只读: {_readonly}"),
                       where="RecoveryManager::recover_all:readonly", level="error")
        _status = ("readonly" if _global_readonly
                   else ("degraded" if _errors else "ok"))
        return {
            "status": _status,
            "states": _states,
            "readonly": _readonly,
            "global_readonly": _global_readonly,
            "errors": _errors,
        }
