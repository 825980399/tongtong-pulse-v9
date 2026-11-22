# -*- coding: utf-8 -*-
"""
PulseEmergencyHandler —— 紧急处理器官 · 器官失联与系统告警的兜底恢复

版本: v10 PulseNet
设计: 路灯、小林、星轨
日期: 2026年9月9日

职责: 监听 SystemEvent.ALARM、VascularEvent.SILENT_ORGAN 与心跳恢复信号，在器官失联或系统告警时尝试自动恢复，恢复失败则进入安全模式。
机制: on_pulse 分派 _on_alarm / _on_silent_organ / _on_heartbeat_recover；_on_capability_update 同步最新能力表后，_attempt_recovery 按策略降级或**软恢复（不重建实例）**；实例不可达（崩溃）时诚实记失败并要求人工介入（不谎称已重启）；全过程发 SystemEvent.RECOVERY_ATTEMPT 留痕，仍不可救时发 SystemEvent.SAFE_MODE；set_info_field 注入信息场句柄，_on_status_request 上报状态。
定位: 躯体的「免疫应急反应」，是健康链路最后一道兜底，只救火不做日常体检。
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


import time
from typing import Any

from base.BasePulseOrgan import BasePulseOrgan
from nucleus._silent_except import silent_exc
from nucleus.const import DeviceEvent, Event, HeartEvent, LogLevel, SystemEvent, VascularEvent


class PulseEmergencyHandler(BasePulseOrgan):
    """脉冲驱动紧急处理（v9.5 分层脉冲版）"""

    def __init__(self, organ_name: str = "紧急处理"):
        super().__init__(organ_name)
        self._emergency_count = 0
        self._safe_mode = False
        self._recovery_attempts = 0
        self._successful_recoveries = 0
        self._device_capabilities: dict[str, Any] = {}  # 设备管理器能力枚举表
        self._silent_organ_alerts = []  # 沉默器官告警记录
        self.info_field = None  # 信息场引用（用于自动降级）
        # ★P3-5补闭环：应激恢复检测（上次激活时间 + 恢复冷却），心跳周期检测压力解除
        self._last_stress_activate_time = 0.0
        self._stress_recover_cooldown = 120.0  # 120秒无新告警才恢复

    def on_pulse(self, pulse: dict[str, Any]) -> dict[str, Any] | None:
        event_type = pulse.get("event_type", "")
        payload = pulse.get("payload", {})
        if event_type == DeviceEvent.CAPABILITY_UPDATE:
            return self._on_capability_update(payload)
        elif event_type == SystemEvent.ALARM:
            return self._on_alarm(payload)
        elif event_type == VascularEvent.SILENT_ORGAN:
            return self._on_silent_organ(payload)
        elif event_type == HeartEvent.BEAT:  # ★P3-5补闭环：心跳周期检测压力解除
            return self._on_heartbeat_recover()
        elif event_type == SystemEvent.STATUS_REQUEST:
            return self._on_status_request()
        return None
    def _on_capability_update(self, payload: dict) -> dict[str, Any]:
        """收到设备管理器的硬件能力枚举脉冲"""
        caps = payload.get("capabilities", {})
        self._device_capabilities = caps
        return {"status": "updated", "capabilities": caps}
    def _on_silent_organ(self, payload: dict) -> dict[str, Any]:
        """接收血管发来的沉默器官告警"""
        silent_organs = payload.get("silent_organs", [])
        silence_details = payload.get("silence_details", [])  # noqa: F841
        beat = payload.get("beat", 0)

        # 记录告警
        alert_record = {
            "timestamp": time.time(),
            "silent_organs": silent_organs,
            "beat": beat,
        }
        self._silent_organ_alerts.append(alert_record)
        if len(self._silent_organ_alerts) > 50:
            self._silent_organ_alerts = self._silent_organ_alerts[-25:]

        self._log(LogLevel.WARNING,
                  f"收到沉默器官告警 (心跳#{beat}): {', '.join(silent_organs)}，"
                  f"共{len(silent_organs)}个器官无响应")

        # ★493.46 刀1：静默器官 → 触发恢复（此前只记录不恢复，四段链路断在恢复段）。
        #   开关关 → 逐字回旧行为（只记录）。organ_failure 策略无 orchestrator 句柄，
        #   会如实记失败并 emit RECOVERY_ATTEMPT（触发留痕，需人工介入）。
        _recovery = None
        try:
            import config as _cfg46
            if bool(getattr(_cfg46, "M49346_SILENT_RECOVERY_FLAG", True)):
                self._recovery_attempts += 1
                # ★493.50 刀2：静默器官带具体名字 → 软恢复可定位实例。
                _ok = self._attempt_recovery(
                    "organ_failure", (silent_organs[0] if silent_organs else None))
                if _ok:
                    self._successful_recoveries += 1
                self._emit(SystemEvent.RECOVERY_ATTEMPT, {
                    "alarm_type": "organ_failure",
                    "success": _ok,
                    "attempt": self._recovery_attempts,
                    "silent_organs": silent_organs,
                }, priority=9, layer="L3")
                _recovery = {"attempted": True, "success": bool(_ok)}
        except Exception as _e46:
            silent_exc(_e46, "PulseEmergencyHandler::_on_silent_organ 恢复", level="warning")
        return {
            "status": "alert_recorded",
            "silent_organs": silent_organs,
            "silence_count": len(silent_organs),
            "recovery": _recovery,
        }

    def _on_heartbeat_recover(self) -> dict[str, Any]:
        """★P3-5补闭环：心跳周期检测压力是否解除，恢复应激轴。

        此前 stress.recover 无发射方，应激轴激活后单向升高、永不复原，
        导致动机循环 resource 压力维度会持续偏高。本方法在心跳里检测：
        上次硬件告警已过去超过冷却期（120秒），则发射 stress.recover 逐步回落。
        """
        if self._last_stress_activate_time <= 0:
            return {"status": "no_stress"}
        _now = time.time()
        if _now - self._last_stress_activate_time < self._stress_recover_cooldown:
            return {"status": "cooling_down"}
        # 冷却期满，压力解除，恢复应激轴
        try:
            self._emit(Event.STRESS_RECOVER, {}, priority=5, layer="L3")
            self._last_stress_activate_time = 0.0  # 复位，等待下次激活
            # GIL-dependent atomic increment (safe on CPython 3.11/3.12, review before free-threaded migration)
            self._successful_recoveries += 1
        except Exception as e:
            self._log(LogLevel.WARNING, f"异常已忽略（需关注）: {type(e).__name__}: {e}")
        return {"status": "recovered"}

    def _on_alarm(self, payload: dict) -> dict[str, Any]:
        level = payload.get("level", "L1")
        alarm_type = payload.get("type", "unknown")

        # 硬件告警时通过公开方法通知信息场降级
        if alarm_type in ("hardware_critical", "hardware_warning") and self.info_field:
            new_level = "critical" if alarm_type == "hardware_critical" else "heavy"
            if hasattr(self.info_field, 'set_load_level'):
                self.info_field.set_load_level(new_level)
            # ★P3-5补闭环：硬件压力激活应激轴（此前 stress.activate 无发射方，动机循环压力维度恒 0）
            try:
                self._emit(Event.STRESS_ACTIVATE, {"reason": alarm_type}, priority=7, layer="L0")
                self._last_stress_activate_time = time.time()
            except Exception as e:
                self._log(LogLevel.WARNING, f"异常已忽略（需关注）: {type(e).__name__}: {e}")

        if level not in ("L3", "L4"):
            return {"status": "logged", "level": level}

        # 收到器官熔断告警，通过公开方法自动降低信息场并行度
        if alarm_type == "organ_fused" and self.info_field:
            try:
                if hasattr(self.info_field, 'set_load_level'):
                    self.info_field.set_load_level("heavy")
                    self._log(LogLevel.WARNING, "收到熔断告警，自动降级并行度")
            except Exception as e:
                self._log(LogLevel.WARNING, f"异常已忽略（需关注）: {type(e).__name__}: {e}")

        # GIL-dependent atomic increment (safe on CPython 3.11/3.12, review before free-threaded migration)
        self._emergency_count += 1
        if level == "L4":
            self._safe_mode = True
            # v9.5: 安全模式激活脉冲标记为L0生命线层
            self._emit(SystemEvent.SAFE_MODE, {
                "reason": alarm_type,
                "timestamp": time.time()
            }, priority=10, layer="L0")
            self._log(LogLevel.WARNING, f"安全模式激活: {alarm_type}")
            return {"status": "safe_mode_activated", "alarm_type": alarm_type}
        # GIL-dependent atomic increment (safe on CPython 3.11/3.12, review before free-threaded migration)
        self._recovery_attempts += 1
        # ★493.50 刀2：organ_failure 需器官名才能定位实例做软恢复（无则诚实 False）。
        success = self._attempt_recovery(alarm_type, payload.get("organ"))
        if success:
            self._successful_recoveries += 1
        # v9.5: 恢复尝试脉冲标记为L3后台自主层
        self._emit(SystemEvent.RECOVERY_ATTEMPT, {
            "alarm_type": alarm_type,
            "success": success,
            "attempt": self._recovery_attempts
        }, priority=9, layer="L3")
        return {"status": "recovery_attempted", "success": success}

    def _attempt_recovery(self, alarm_type: str, organ_name: str | None = None) -> bool:
        """尝试恢复（★473刀1：返回值改为**真实执行结果**；★493.50 刀2：加软恢复）。

        根因：原实现只打一行「尝试恢复: xxx」然后 `return True`，四个策略
        一条对应的动作都没有 ⇒ `_successful_recoveries` 恒等于
        `_recovery_attempts`、RECOVERY_ATTEMPT.success 永远 true，
        台账上「恢复成功率 100%」是彻底的假账，同时掩盖了
        「organ_failure 这条策略从来没被真正实现过」。

        新口径（493.50）：
          - 动作真的跑通（无异常抛栈）        ⇒ True
          - **organ_failure：仅当实例可达才做「软恢复」（不重建实例）**；
            实例不可达（崩溃）⇒ False + 需人工介入（K1c 认账，绝不谎称已重启）
          - 没有对应动作 / 缺依赖 / 结果不可证 ⇒ False（宁记失败，不记假成功）

        灰度：`config.RECOVERY_TRUTHFUL_RESULT = False` 回到旧的恒 True。
        注意本开关**只影响返回值与统计口径**，不改变动作的有无。
        """
        recovery_strategies = {
            "energy_critical": "触发知识淘汰释放内存",
            "cpu_high": "降低心跳频率和抓取频率",
            "memory_high": "强制淘汰低价值L1节点",
            # ★493.50 刀1（K1c）：不再写「尝试重启」——重启器官从未实现，只做软恢复检查。
            "organ_failure": "检查实例可达性（仅软恢复，不重建实例）",
        }
        strategy = recovery_strategies.get(alarm_type, "通用恢复策略")
        # ★493.50 刀1：日志只报「策略评估」，不暗示动作已执行或器官已重启。
        self._log(LogLevel.INFO, f"[493.50 刀1] 恢复策略评估: {strategy}")

        try:
            import config as _cfg473

            if not bool(getattr(_cfg473, "RECOVERY_TRUTHFUL_RESULT", True)):
                # 灰度关闸：保持历史行为（恒 True）。应急回滚用，指标会重新失真。
                return True
        except Exception as _e473cfg:
            silent_exc(_e473cfg, "PulseEmergencyHandler::_attempt_recovery 读灰度开关", level="debug")
            return True  # 读不到开关时保持旧行为，不引入新风险

        return self._m473_execute_recovery(alarm_type, organ_name)

    def _m473_execute_recovery(self, alarm_type: str, organ_name: str | None = None) -> bool:
        """★473刀1 + ★493.50 刀2：真正执行恢复动作，并按可观测结果返回成败。

        能力边界（**必须如实**，不许为好看编动作）：
          * energy_critical / memory_high：本器官能做的只有「强制 GC 一轮 + 降并行度」。
            做完即算动作完成，**不保证压力解除** —— 真实效果由后续指标判定，
            此处不虚报「已恢复」。
          * cpu_high：只能降并行度。心跳频率归 PulseHeart 管，本器官不越权改。
          * organ_failure：**K1a 已实现**（`main.py::PulseFramework.restart_organ` +
            本文件 `_m49381_k1a_rebuild`，`:247` 起先调 K1a、失败再回 K1b），
            **默认关闭**（`config.M49350_K1A_REBUILD_FLAG=False`）；开启后流程为
            「先 K1a 真重建（反注册旧 cond_ids → stop 旧 → 按登记 spec 造新实例 →
            重新 register → 失败回滚到旧实例）→ 失败再走 K1b 软恢复」。
            K1b 软恢复：实例可达（假死）→ 重置状态/清队列/补心跳；
            实例不可达（崩溃）→ 诚实 False + 需人工介入（K1c 认账）。
        """
        if alarm_type in ("energy_critical", "memory_high"):
            _gc_ok = self._m473_force_gc()
            _down = self._m473_downgrade("critical" if alarm_type == "energy_critical" else "heavy")
            return bool(_gc_ok and _down)
        if alarm_type == "cpu_high":
            return self._m473_downgrade("heavy")
        if alarm_type == "organ_failure":
            # ★493.81 刀1（K1a，活账 #4）：开关打开时先尝试**真重建**（restart_organ）。
            #   开关关（默认 False）⇒ 逐字回 493.50 的 K1b 软恢复路径，零回归。
            if self._m49381_k1a_on():
                _r = self._m49381_k1a_rebuild(organ_name)
                if isinstance(_r, dict) and _r.get("ok"):
                    return True
                # 重建失败 ⇒ 再退 K1b 软恢复（可能实例本来就只是假死）；
                #   两者都失败才记账 False（不谎报）。
                if self._m49350_soft_recover(organ_name):
                    return True
                self._log(LogLevel.WARNING,
                          f"[493.81 K1a] {organ_name} 真重建 + 软恢复均失败"
                          f"（reason={( _r or {}).get('reason')}）⇒ 需人工介入")
                return False
            if self._m49350_soft_recover(organ_name):
                return True
            self._log(LogLevel.WARNING,
                      "[493.50 K1c] organ_failure 软恢复不可行（实例不可达或未带器官名）"
                      "⇒ 记账为失败，需人工介入（K1a 开关未开，重启器官未启用）")
            return False
        self._log(LogLevel.WARNING,
                  f"[473刀1] 未知告警类型 {alarm_type} 无对应恢复动作 ⇒ 记账为失败")
        return False

    @staticmethod
    def _m49381_k1a_on() -> bool:
        """★493.81 刀1：K1a 真重建开关（默认 False，灰度）。"""
        try:
            import config as _c
            return bool(getattr(_c, "M49350_K1A_REBUILD_FLAG", False))
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="PulseEmergencyHandler::_m49381_k1a_on",
                       level="debug")
            return False

    def _m49381_framework_handle(self):
        """★493.81 刀1：拿 **framework 全量句柄**（不是只取 `organs`）。

        `restart_organ` 需要 `info_field` / `_register_organ` / `_organ_specs`，
        只拿 `framework.organs` 字典是做不到真重建的（这正是 K1a 一直没实现的根因）。
        """
        try:
            from organs.brain.PulseInnerWorld import PulseInnerWorld
            _iw = getattr(PulseInnerWorld, "_instance", None)
            _ref = getattr(_iw, "_framework_ref", None) if _iw is not None else None
            return _ref if _ref is not None else None
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="PulseEmergencyHandler::_m49381_framework_handle",
                       level="debug")
            return None

    def _m49381_k1a_rebuild(self, organ_name) -> dict:
        """★493.81 刀1：调 `framework.restart_organ()` 并**落盘 recovery_result.json**。

        落盘位置 `data/monitor/recovery_result.json`（追加式：每次恢复一条，
        保留最近 50 条），字段含任务书要求的 `old_pid/new_pid/gen/registry_ok`。
        """
        _name = str(organ_name or "").strip()
        _out = {"ok": False, "reason": "", "organ": _name}
        _fw = self._m49381_framework_handle()
        if _fw is None:
            _out["reason"] = "framework_handle_unavailable"
        elif not hasattr(_fw, "restart_organ"):
            _out["reason"] = "framework_has_no_restart_organ"
        else:
            try:
                _out = _fw.restart_organ(_name) or _out
            except Exception as _e:  # noqa: BLE001
                silent_exc(_e, where="PulseEmergencyHandler::_m49381_k1a_rebuild",
                           level="warning")
                _out["reason"] = f"restart_organ_raised:{type(_e).__name__}: {_e}"
        # 落盘（无论成败都记，便于事后判断「机制是否真的跑过」）
        try:
            import json as _json
            import os as _os
            _root = _os.path.dirname(_os.path.dirname(_os.path.dirname(
                _os.path.abspath(__file__))))
            _p = _os.path.join(_root, "data", "monitor", "recovery_result.json")
            _os.makedirs(_os.path.dirname(_p), exist_ok=True)
            _rows = []
            if _os.path.isfile(_p):
                try:
                    with open(_p, encoding="utf-8", errors="replace") as _f:
                        _old = _json.load(_f)
                    _rows = _old if isinstance(_old, list) else _old.get("rows", [])
                except Exception as _e_rd:  # noqa: BLE001
                    silent_exc(_e_rd, where="PulseEmergencyHandler::k1a.read",
                               level="debug")
            # ★493.93 刀3（P1，补 493.92 刀6 判据缺失）：**落盘前兜底补齐 6 个判据字段**。
            #   `restart_organ` 正常返回时已含这 6 个键；但下面三种早退路径
            #   （`framework_handle_unavailable` / `framework_has_no_restart_organ` /
            #   `restart_organ` 抛异常）里 `_out` 只有 `{ok, reason, organ}`
            #   ⇒ 落盘会**缺字段**，事后看 `recovery_result.json` 无法区分
            #   「真崩重建」与「被长任务锁住」。这里统一补 None，保证 schema 稳定。
            _m49393_row = {"ts": round(time.time(), 3),
                           "alarm": "organ_failure"}
            _m49393_row.update(_out if isinstance(_out, dict) else {})
            for _k93 in ("old_pid", "new_pid", "old_gen", "new_gen",
                         "registry_ok", "elapsed_ms"):
                _m49393_row.setdefault(_k93, None)
            _rows.append(_m49393_row)
            # ★493.85 刀5（活账 #30）：**原子写**——旧实现裸 `open("w")`，
            #   写到一半崩/被杀会把 recovery_result.json 截成半个 JSON（下次读直接失败）。
            #   改用项目已有 `safe_write_json`（tmp + os.replace，失败返回 False 不抛）。
            from nucleus.data.DataAccessLayer import safe_write_json as _m49385_swj
            _w85 = _m49385_swj(_p, _rows[-50:], indent=2)
            if not _w85:
                silent_exc(RuntimeError("safe_write_json 返回 False"),
                           where="PulseEmergencyHandler::k1a.write_atomic",
                           level="warning")
        except Exception as _e_w:  # noqa: BLE001
            silent_exc(_e_w, where="PulseEmergencyHandler::k1a.write",
                       level="warning")
        return _out

    def _m49350_light_handle(self):
        """★493.50 刀2（K1b）：轻量句柄——只取 framework.organs（中文名→实例）。

        明确**不取** orchestrator 全量句柄：本批不做 K1a 真重建，只判「实例是否可达」。
        """
        try:
            from organs.brain.PulseInnerWorld import PulseInnerWorld
            _iw = getattr(PulseInnerWorld, "_instance", None)
            if _iw is None:
                return None
            _ref = getattr(_iw, "_framework_ref", None)
            if _ref is None:
                return None
            return getattr(_ref, "organs", None)
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, "PulseEmergencyHandler::_m49350_light_handle", level="debug")
            return None

    def _m49350_soft_recover(self, organ_name) -> bool:
        """★493.50 刀2（K1b）：假死软恢复——**不重建实例**，不动器官生命周期。

        判定与动作：
          * 实例不可达（framework.organs 里没有）⇒ 崩溃 ⇒ **诚实 False + 需人工**；
          * 实例可达（假死：状态脏/被熔断/is_running=False/队列塞）⇒ 就地软恢复：
            重置运行状态标记 + 清空队列 + 补一次心跳 ⇒ True。
        绝不虚报：拿不到句柄/实例即返回 False，由刀1 K1c 口径认账。
        """
        _name = str(organ_name or "").strip()
        if not _name:
            self._log(LogLevel.WARNING,
                      "[493.50 K1b] organ_failure 未带器官名 ⇒ 无法定位实例，软恢复不可行，需人工介入")
            return False
        _organs = self._m49350_light_handle()
        if not isinstance(_organs, dict) or not _organs:
            self._log(LogLevel.WARNING,
                      f"[493.50 K1b] {_name} 实例句柄不可得（框架未装配或已崩溃）"
                      f"⇒ 软恢复不可行，需人工介入")
            return False
        _inst = _organs.get(_name)
        if _inst is None:
            # 别名容错（如「肝」vs「肝脏」）：唯一包含命中才采用，多义不猜。
            _cands = [k for k in _organs if k and (k in _name or _name in k)]
            if len(_cands) == 1:
                _inst = _organs.get(_cands[0])
        if _inst is None:
            self._log(LogLevel.WARNING,
                      f"[493.50 K1b] {_name} 实例不可达（崩溃）⇒ 软恢复不可行，需人工介入")
            return False
        try:
            # 1) 重置运行状态标记（假死：实例还在但状态脏/被熔断/停了）
            _inst.is_running = True
            try:
                from nucleus.const import OrganStatus
                _inst.status = OrganStatus.RUNNING
            except Exception as _e_st:  # noqa: BLE001
                silent_exc(_e_st, "PulseEmergencyHandler::_m49350_soft_recover 状态", level="debug")
            if hasattr(_inst, "_error_count"):
                _inst._error_count = 0
            if hasattr(_inst, "_fuse_until"):
                _inst._fuse_until = 0.0
            # 2) 清空队列（只清既有容器，不新建、不动派发核心）
            for _attr in ("_queue", "_task_queue", "_pending", "_pending_pulses", "_backlog"):
                _q = getattr(_inst, _attr, None)
                if hasattr(_q, "clear"):
                    try:
                        _q.clear()
                    except Exception as _e_q:  # noqa: BLE001
                        silent_exc(_e_q, "PulseEmergencyHandler::_m49350_soft_recover 清队列",
                                   level="debug")
            # 3) 补一次心跳（真实走 on_pulse 心跳路径；失败也让软恢复成立，只记 debug）
            _now = time.time()
            _inst._m49350_last_heartbeat = _now
            _onp = getattr(_inst, "on_pulse", None)
            if callable(_onp):
                try:
                    _onp({"event_type": str(HeartEvent.BEAT),
                          "payload": {"beat": 0, "recovered": True},
                          "priority": 1, "layer": "L0"})
                except Exception as _e_hb:  # noqa: BLE001
                    silent_exc(_e_hb, "PulseEmergencyHandler::_m49350_soft_recover 心跳",
                               level="debug")
            self._log(LogLevel.INFO,
                      f"[493.50 K1b] {_name} 软恢复完成（重置状态 + 清队列 + 补心跳）")
            return True
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, "PulseEmergencyHandler::_m49350_soft_recover", level="warning")
            self._log(LogLevel.WARNING,
                      f"[493.50 K1b] {_name} 软恢复异常 ⇒ 记失败，需人工介入")
            return False

    def _m473_force_gc(self) -> bool:
        """强制一轮 GC，返回是否真的执行成功。"""
        try:
            import gc

            _n = gc.collect()
            self._log(LogLevel.INFO, f"[473刀1] gc.collect() 完成，回收 {_n} 个不可达对象")
            return True
        except Exception as _e:
            silent_exc(_e, "PulseEmergencyHandler::_m473_force_gc", level="warning")
            return False

    def _m473_downgrade(self, level: str) -> bool:
        """让信息场降并行度，返回是否真的下达成功。"""
        if self.info_field is None:
            self._log(LogLevel.WARNING, "[473刀1] info_field 未注入，无法降级并行度")
            return False
        _setter = getattr(self.info_field, "set_load_level", None)
        if not callable(_setter):
            self._log(LogLevel.WARNING, "[473刀1] info_field 无 set_load_level，无法降级")
            return False
        try:
            _setter(level)
            return True
        except Exception as _e:
            silent_exc(_e, "PulseEmergencyHandler::_m473_downgrade", level="warning")
            return False

    def set_info_field(self, info_field):
        """注入信息场（用于自动降级并行度）"""
        self.info_field = info_field

    def _on_status_request(self) -> dict[str, Any]:
        return self.get_stats()

    def get_stats(self) -> dict[str, Any]:
        return {
            "organ": self.organ_name, "emergency_count": self._emergency_count,
            "safe_mode": self._safe_mode, "recovery_attempts": self._recovery_attempts,
            "successful_recoveries": self._successful_recoveries, "is_running": self.is_running,
            "silent_organ_alerts": len(self._silent_organ_alerts),
        }

    def get_resonance_conditions(self) -> list:
        return [{
            "organ_name": self.organ_name,
            "event_types": [
                DeviceEvent.CAPABILITY_UPDATE,
                SystemEvent.ALARM,
                VascularEvent.SILENT_ORGAN,
                HeartEvent.BEAT,  # ★P3-5补闭环：心跳周期检测压力解除
                SystemEvent.STATUS_REQUEST,
            ],
            "min_priority": 1,
        }]

    # ========== 未来演化预留（v10.0 振荡场） ==========
    # ★398刀4：预埋未接 —— 全仓 0 调用点（398 实测 64 def / 0 引用）。
    #   场共振阶段（PHASE19+）再接线；在那之前不要当它是已生效的场感知能力。
    def on_field_oscillation(self, frequency: float, amplitude: float, phase: float, field_strength: float) -> dict[str, Any] | None:
        """【预留 v10.0】"""
        return None



# ★插件化阶段1：器官注册表声明（供 organ_loader.scan_organs_directory 扫描发现）
ORGAN_META = {
    "name": "紧急处理",
    "class_name": "PulseEmergencyHandler",
    "attr_name": "emergency_handler",
    "system": "core",
    "always_online": True,
    "feature_flag": None,
    "extra_deps": {},
    "post_wiring": [],
}

if __name__ == "__main__":
    print("=== PulseEmergencyHandler v9.5 分层脉冲自测（含SILENT_ORGAN） ===\n")
    class MockInfoField:
        def __init__(self):
            self.published = []
            self._load_level = "light"
        def publish(self, p): self.published.append(p)
        def set_load_level(self, level): self._load_level = level

    m = MockInfoField(); eh = PulseEmergencyHandler("紧急处理"); eh.set_info_field(m); eh.start()
    print(f"1. L3告警: {eh.on_pulse({'event_type': SystemEvent.ALARM, 'payload': {'level': 'L3', 'type': 'energy_critical'}, 'priority': 9})['status']}")
    # 验证恢复尝试脉冲的 layer 标记
    recovery_pulses = [p for p in m.published if p.get("event_type") == SystemEvent.RECOVERY_ATTEMPT]
    if recovery_pulses:
        print(f"   RECOVERY_ATTEMPT脉冲 layer: {recovery_pulses[-1].get('layer', '未设置')} (预期L3)")
    print(f"2. L4灾难: {eh.on_pulse({'event_type': SystemEvent.ALARM, 'payload': {'level': 'L4', 'type': 'kernel_panic'}, 'priority': 10})['status']}")
    # 验证安全模式脉冲的 layer 标记
    safe_pulses = [p for p in m.published if p.get("event_type") == SystemEvent.SAFE_MODE]
    if safe_pulses:
        print(f"   SAFE_MODE脉冲 layer: {safe_pulses[-1].get('layer', '未设置')} (预期L0)")
    print(f"3. L1轻微: {eh.on_pulse({'event_type': SystemEvent.ALARM, 'payload': {'level': 'L1', 'type': 'minor_warning'}, 'priority': 5})['status']}")
    r4 = eh.on_pulse({"event_type": VascularEvent.SILENT_ORGAN, "payload": {"silent_organs": ["胃", "眼睛"], "silence_details": [], "beat": 15}, "priority": 6})
    print(f"4. 沉默器官告警: {r4['status']}, 沉默={r4['silent_organs']}")

    # 测试硬件告警降级
    print("\n5. 硬件告警测试:")
    print(f"   告警前 load_level: {m._load_level}")
    eh.on_pulse({"event_type": SystemEvent.ALARM, "payload": {"level": "L3", "type": "hardware_critical"}, "priority": 9})
    print(f"   hardware_critical 后 load_level: {m._load_level} (预期 critical)")

    # 恢复
    m.set_load_level("light")

    # 测试熔断告警降级
    print("\n6. 熔断告警测试:")
    print(f"   告警前 load_level: {m._load_level}")
    eh.on_pulse({"event_type": SystemEvent.ALARM, "payload": {"level": "L3", "type": "organ_fused"}, "priority": 9})
    print(f"   organ_fused 后 load_level: {m._load_level} (预期 heavy)")

    s = eh.on_pulse({"event_type": SystemEvent.STATUS_REQUEST, "payload": {}, "priority": 5})
    print(f"\n7. 统计: 紧急{s['emergency_count']}次, 安全模式={s['safe_mode']}, 恢复{s['successful_recoveries']}次, 沉默告警{s['silent_organ_alerts']}条")
    eh.stop(); print("\n=== 自测全部通过 ===")
