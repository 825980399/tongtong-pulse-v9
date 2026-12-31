# -*- coding: utf-8 -*-
"""
PulseBonding —— 情感羁绊器官 · 关系档案册

版本: v10 PulseNet
设计: 路灯、小林、星轨
日期: 2026年9月9日

职责: 承接 BondingEvent.RECORD，把与小林、路灯等人的关键互动事件记入 _bonds 档案，维护羁绊等级 bond_level、好感 affection、阶段 stage 与事件流水。
机制: on_pulse 分派 _on_record / _on_status_request；_on_record 校验 target 已登记后把事件追加进 events 并累加 _event_count，未登记目标返回 skipped；get_stats 折叠出 stage / affection / events_count 摘要；refresh_runtime_params 供热加载同步参数（当前无参数，预留扩展）；get_resonance_conditions 声明 BondingEvent.RECORD 与 SystemEvent.STATUS_REQUEST 的订阅。
定位: 遗传层的「情感羁绊档案册」，always_online=False、受 enable_evolution 开关控制。注：UPDATED 广播已按 P3-5 作为孤儿脉冲移除（详见 nucleus/const.py 删除记录），本器官只回状态、不再发脉冲。
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


import hashlib
import json
import shutil
import time
from typing import Any

from nucleus._silent_except import silent_exc

from base.BasePulseOrgan import BasePulseOrgan
from nucleus.const import BondingEvent, LogLevel, SystemEvent


# ★493.477 WP5-b：羁绊关系脱敏持久化（测试可 monkeypatch 下列路径常量到 tmp）
_M49477_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_M49477_BOND_PATH = os.path.join(_M49477_ROOT, "data", "genetic", "bonds.json")
_M49477_BOND_SALT_PATH = os.path.join(_M49477_ROOT, "data", "security", "bond_salt.key")
_M49477_CORRUPT_DIR = os.path.join(_M49477_ROOT, "data", "corrupted")
_M49477_MAX_EVENTS_PER_TARGET = 200
_M49477_MAX_TARGETS = 2000
_M49477_SAVE_EVERY = 10
_M49477_SAVE_INTERVAL = 300.0


def _m49477_write_salt_secure(path: str, salt_bytes: bytes) -> bool:
    """★493.477 补正2 P2-4：创建 bond_salt.key 时复用统一权限收紧 helper（本批不自动新建生产盐）。"""
    try:
        if not isinstance(salt_bytes, (bytes, bytearray)) or len(salt_bytes) != 32:
            return False
        from nucleus.data import secure_acl as _secure_acl
        return bool(_secure_acl.secure_write_bytes(path, bytes(salt_bytes)))
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="PulseBonding._m49477_write_salt_secure", level="warning")
        return False


class PulseBonding(BasePulseOrgan):
    """脉冲驱动情感羁绊（v9.5 分层脉冲版）"""

    def refresh_runtime_params(self):
        """★P1: 刷新运行时参数（热加载后调用）。当前无参数，预留扩展。"""


    def __init__(self, organ_name: str = "情感羁绊"):
        super().__init__(organ_name)
        self._bonds = {
            "小林": {"bond_level": 5, "affection": 100, "stage": "父女", "events": []},
            "路灯": {"bond_level": 5, "affection": 100, "stage": "兄妹", "events": []},
        }
        self._event_count = 0

    def on_pulse(self, pulse: dict[str, Any]) -> dict[str, Any] | None:
        event_type = pulse.get("event_type", "")
        payload = pulse.get("payload", {})

        if event_type == BondingEvent.RECORD:
            return self._on_record(payload)
        elif event_type == SystemEvent.STATUS_REQUEST:
            return self._on_status_request()
        return None

    def _on_record(self, payload: dict) -> dict[str, Any]:
        target = payload.get("target", "")
        event = payload.get("event", "")
        if target in self._bonds:
            _ts = time.time()
            _evs = self._bonds[target].setdefault("events", [])
            _evs.append({"event": event, "time": _ts})
            if len(_evs) > _M49477_MAX_EVENTS_PER_TARGET:
                del _evs[:len(_evs) - _M49477_MAX_EVENTS_PER_TARGET]
            # GIL-dependent atomic increment (safe on CPython 3.11/3.12, review before free-threaded migration)
            self._event_count += 1
            # ★P3-5修复：删除孤儿脉冲 bonding.updated（纯状态广播，全库无订阅方）
            # ★493.477 WP5-b：日志不写明文姓名/事件正文，仅写不可逆短标识与长度
            _rid = hashlib.sha256(str(target).encode("utf-8")).hexdigest()[:8]
            self._log(LogLevel.INFO,
                      f"[情感羁绊] 记录互动: 目标哈希={_rid} event_len={len(str(event))}")
            self._m49477_dirty()
            return {"status": "recorded", "target": target}
        self._log(LogLevel.DEBUG, "[情感羁绊] 未登记目标，已跳过")
        return {"status": "skipped", "reason": "未知目标"}

    # ===== ★493.477 WP5-b：脱敏落盘/恢复（默认关=纯内存旧行为） =====
    def _m49477_bond_on(self) -> bool:
        try:
            import config as _c
            return bool(getattr(_c, "ENABLE_M49474_BOND_PERSIST", False))
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="PulseBonding._m49477_bond_on", level="debug")
            return False

    def _m49477_load_salt(self) -> bytes | None:
        try:
            _p = _M49477_BOND_SALT_PATH
            if not os.path.isfile(_p):
                return None
            with open(_p, "rb") as _f:
                _b = _f.read(33)
            if len(_b) != 32:
                return None
            return _b
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="PulseBonding._m49477_load_salt", level="debug")
            return None

    @staticmethod
    def _m49477_hash_target(name: str, salt: bytes) -> str:
        return hashlib.sha256(salt + str(name).encode("utf-8")).hexdigest()[:16]

    def _m49477_archive_corrupt(self, path: str, why: str) -> None:
        try:
            os.makedirs(_M49477_CORRUPT_DIR, exist_ok=True)
            _base = os.path.basename(path)
            _ts = time.strftime("%Y%m%d_%H%M%S")
            _dst = os.path.join(_M49477_CORRUPT_DIR, f"{_base}.{_ts}.corrupted")
            _i = 1
            while os.path.exists(_dst):
                _dst = os.path.join(_M49477_CORRUPT_DIR, f"{_base}.{_ts}_{_i}.corrupted")
                _i += 1
            shutil.copy2(path, _dst)
            try:
                os.remove(path)
            except OSError as _e_rm:  # noqa: BLE001
                silent_exc(_e_rm, where="PulseBonding._m49477_archive.rm", level="warning")
            self._log(LogLevel.WARNING,
                      f"[493.477][WP5-b] 羁绊文件损坏（{why}）已归档: {os.path.basename(_dst)}，空态启动")
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="PulseBonding._m49477_archive_corrupt", level="warning")
            self._log(LogLevel.WARNING,
                      f"[493.477][WP5-b] 羁绊损坏归档失败（空态继续）: {type(_e).__name__}")

    def _m49477_load_persist(self) -> None:
        if not self._m49477_bond_on():
            return
        _salt = self._m49477_load_salt()
        if _salt is None:
            self._m49477_salt_ok = False
            self._log(LogLevel.WARNING,
                      "[493.477][WP5-b] bond_salt 缺失/非法：旧 hash 全部按新目标处理（不误配、不覆盖旧文件）")
            return
        self._m49477_salt_ok = True
        _path = _M49477_BOND_PATH
        if not os.path.isfile(_path):
            return
        try:
            with open(_path, encoding="utf-8") as _f:
                _d = json.load(_f)
            if not isinstance(_d, dict) or not isinstance(_d.get("entries"), dict):
                raise ValueError("bonds_bad_schema")
            _entries = _d.get("entries") or {}
            _items = []
            for _h, _v in _entries.items():
                if not isinstance(_v, dict):
                    continue
                _ev = _v.get("events") if isinstance(_v.get("events"), list) else []
                _norm = []
                for _e in _ev:
                    if isinstance(_e, dict):
                        _norm.append({"event_code": _e.get("event_code", _e.get("event", "")),
                                      "ts": float(_e.get("ts", _e.get("time", 0.0)) or 0.0)})
                if len(_norm) > _M49477_MAX_EVENTS_PER_TARGET:
                    _norm = sorted(_norm, key=lambda x: x["ts"])[-_M49477_MAX_EVENTS_PER_TARGET:]
                _ls = float(_v.get("last_seen", 0.0) or 0.0)
                _items.append((str(_h), _norm, _ls))
            # 全局上限：按 last_seen 最新保留 2000（最旧淘汰）
            _items.sort(key=lambda x: x[2], reverse=True)
            _keep = {h: (ev, ls) for h, ev, ls in _items[:_M49477_MAX_TARGETS]}
            for _name, _bond in self._bonds.items():
                _h = self._m49477_hash_target(_name, _salt)
                if _h in _keep:
                    _ev, _ls = _keep[_h]
                    _bond["events"] = [{"event": x["event_code"], "time": x["ts"]} for x in _ev]
            self._m49477_dirty_n = 0
            self._m49477_last_save_ts = time.time()
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="PulseBonding._m49477_load_persist", level="warning")
            self._m49477_archive_corrupt(_path, type(_e).__name__)
            for _name, _bond in self._bonds.items():
                _bond["events"] = []

    def _m49477_save_persist(self) -> bool:
        if not self._m49477_bond_on():
            return False
        _salt = self._m49477_load_salt()
        if _salt is None:
            self._m49477_salt_ok = False
            return False
        self._m49477_salt_ok = True
        try:
            _items = []
            for _name, _bond in self._bonds.items():
                _h = self._m49477_hash_target(_name, _salt)
                _evs = _bond.get("events") or []
                _norm = []
                for _e in _evs:
                    if isinstance(_e, dict):
                        _ts = float(_e.get("time", _e.get("ts", 0.0)) or 0.0)
                        _norm.append({"event_code": _e.get("event", _e.get("event_code", "")),
                                      "ts": _ts})
                if len(_norm) > _M49477_MAX_EVENTS_PER_TARGET:
                    _norm = sorted(_norm, key=lambda x: x["ts"])[-_M49477_MAX_EVENTS_PER_TARGET:]
                _ls = max((float(x["ts"]) for x in _norm), default=0.0)
                _items.append((_h, {"events": _norm, "last_seen": _ls}))
            _items.sort(key=lambda x: float(x[1].get("last_seen") or 0.0), reverse=True)
            _entries = {h: v for h, v in _items[:_M49477_MAX_TARGETS]}
            _salt_key_id = hashlib.sha256(_salt).hexdigest()[:8]
            _payload = {"version": 1, "salt_key_id": _salt_key_id,
                        "entries": _entries}
            from nucleus.data.atomic_io import atomic_write_json as _awj
            _wr = _awj(_M49477_BOND_PATH, _payload, fsync=True, explicit=True,
                       component="PulseBonding._m49477_save_persist")
            if not getattr(_wr, "ok", False):
                self._log(LogLevel.WARNING,
                          f"[493.477][WP5-b] 羁绊落盘失败（不阻塞）: {getattr(_wr, 'error', 'unknown')}")
                return False
            self._m49477_dirty_n = 0
            self._m49477_last_save_ts = time.time()
            return True
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="PulseBonding._m49477_save_persist", level="warning")
            return False

    def _m49477_dirty(self) -> None:
        if not self._m49477_bond_on():
            return
        try:
            self._m49477_dirty_n = int(getattr(self, "_m49477_dirty_n", 0) or 0) + 1
            _last = float(getattr(self, "_m49477_last_save_ts", 0.0) or 0.0)
            if self._m49477_dirty_n >= _M49477_SAVE_EVERY or (time.time() - _last) >= _M49477_SAVE_INTERVAL:
                self._m49477_save_persist()
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="PulseBonding._m49477_dirty", level="debug")

    def _on_status_request(self) -> dict[str, Any]:
        return self.get_stats()

    def get_stats(self) -> dict[str, Any]:
        return {
            "organ": self.organ_name,
            "event_count": self._event_count,
            "bonds": {
                k: {"stage": v["stage"], "affection": v["affection"], "events_count": len(v["events"])}
                for k, v in self._bonds.items()
            },
            "is_running": self.is_running,
        }

    def get_resonance_conditions(self) -> list:
        return [{"organ_name": self.organ_name, "event_types": [BondingEvent.RECORD, SystemEvent.STATUS_REQUEST], "min_priority": 1}]

    # ========== 未来演化预留（v10.0 振荡场） ==========
    # ★398刀4：预埋未接 —— 全仓 0 调用点（398 实测 64 def / 0 引用）。
    #   场共振阶段（PHASE19+）再接线；在那之前不要当它是已生效的场感知能力。
    def on_field_oscillation(self, frequency: float, amplitude: float,
                              phase: float, field_strength: float) -> dict[str, Any] | None:
        """【预留 v10.0】"""
        return None


# ========== 自测 ==========

# ★插件化阶段1：器官注册表声明（供 organ_loader.scan_organs_directory 扫描发现）
ORGAN_META = {
    "name": "情感羁绊",
    "class_name": "PulseBonding",
    "attr_name": "bonding",
    "system": "genetic",
    "always_online": False,
    "feature_flag": "enable_evolution",
    "extra_deps": {},
    "post_wiring": [],
}

if __name__ == "__main__":
    # ★主线第37批 T5（P2-229）：本块是**开发自测**（手动 `python 本文件` 运行），
    #   用 print 输出到控制台是正确形态 —— 框架运行时**不会执行**本块（__main__ 守卫）。
    #   器官的运行时日志统一走 `self._log`（见业务方法）；自测块不改为 _log 的原因：
    #   ① 自测需要控制台可见输出；② 本块无 `self`（用的是局部实例变量）。
    class MockInfoField:
        def __init__(self): self.published = []
        def publish(self, pulse): self.published.append(pulse)
    mock = MockInfoField()
    b = PulseBonding("情感羁绊")
    b.set_info_field(mock)
    b.start()
    r1 = b.on_pulse({"event_type": BondingEvent.RECORD, "payload": {"target": "小林", "event": "小林夸奖了曈曈"}, "priority": 4})
    # ★P2-37：BondingEvent.UPDATED 已按 P3-5 作为孤儿脉冲移除，常量同步摘除。
    #   原为死代码——脉冲已不再发射，updated_pulses 恒为空、if 分支永不执行。
    r2 = b.on_pulse({"event_type": SystemEvent.STATUS_REQUEST, "payload": {}, "priority": 5})
    b.stop()

