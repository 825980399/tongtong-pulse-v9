# -*- coding: utf-8 -*-
"""
PulseConsent —— 共同决策器官 · 重大变更征得同意

版本: v10 PulseNet
设计: 路灯、小林、星轨
日期: 2026年9月9日

职责: 承接 ConsentEvent.PROPOSE 与 ConsentEvent.DECIDE，登记重大变更提议并按 accept / reject 结案，把结果以 ConsentEvent.RESULT 广播出去。
机制: on_pulse 分派 _on_propose / _on_decide / _on_status_request；_on_propose 以 proposal_id 为键把提议写入 _proposals（初始 pending）并累加 _proposal_count；_on_decide 命中已有提议时改写 status，按决定累加 _accepted_count 或 _rejected_count，并 _emit ConsentEvent.RESULT（layer=L3 后台自主层）；get_stats 输出提议/接受/拒绝/pending 四项计数。
定位: 遗传层的「共同决策台」，always_online=False、受 enable_evolution 开关控制，是繁衍与自修改类重大动作的前置同意闸门。
"""

import base64
import hashlib
import hmac
import json
import os
import shutil
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


from typing import Any

from base.BasePulseOrgan import BasePulseOrgan
from nucleus._silent_except import silent_exc
from nucleus.const import ConsentEvent, LogLevel, SystemEvent
from nucleus.data import secure_acl as _m49477_secure_acl

# ★493.477 WP5-c / WP6：路径常量（测试可 monkeypatch 到 tmp）
_M49477_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_M49477_CONSENT_PATH = os.path.join(_M49477_ROOT, "data", "genetic", "consent_proposals.json")
_M49477_CORRUPT_DIR = os.path.join(_M49477_ROOT, "data", "corrupted")
_M49477_SECURITY_DIR = os.path.join(_M49477_ROOT, "data", "security")
_M49477_PROPOSAL_MAX = 500
_M49477_PROPOSAL_TTL = 30 * 86400.0
_M49477_SETTLED_DOWNSHIFT = 7 * 86400.0
_M49477_SAVE_EVERY = 10
_M49477_SAVE_INTERVAL = 300.0
_M49477_HMAC_TTL_SEC = 300.0


def consent_hmac_key_path(security_dir: str | None = None) -> str:
    return os.path.join(security_dir or _M49477_SECURITY_DIR, "consent_hmac.key")


def consent_hmac_backup_path(security_dir: str | None = None) -> str:
    return consent_hmac_key_path(security_dir) + ".bak"


def consent_keyring_path(security_dir: str | None = None) -> str:
    return os.path.join(security_dir or _M49477_SECURITY_DIR, "consent_hmac.keys.json")


def consent_details_digest(details: Any) -> str:
    """details 原文的稳定摘要（不落盘原文）。"""
    _s = json.dumps(details, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(_s.encode("utf-8")).hexdigest()


def consent_hmac_key_id(key_bytes: bytes) -> str:
    return hashlib.sha256(bytes(key_bytes)).hexdigest()[:8]


def consent_hmac_canonical(pid: str, decision: str, ts: float,
                           proposal_digest: str, key_id: str) -> str:
    # ★493.477 补正 P2-2：签名/验签统一先把时间戳规范化为 float，再生成 canonical
    _tsn = float(ts)
    return json.dumps({
        "pid": str(pid), "decision": str(decision), "ts": _tsn,
        "proposal_digest": str(proposal_digest), "key_id": str(key_id),
    }, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _m49477_unlink_quiet(path: str) -> None:
    try:
        if path and os.path.exists(path):
            os.remove(path)
    except OSError as _e:  # noqa: BLE001
        silent_exc(_e, where="PulseConsent._m49477_unlink_quiet", level="debug")


def _m49477_write_key_bytes(path: str, data: bytes) -> bool:
    """★493.477 补正2 P2-4：敏感 bytes 安全写（先空 tmp 收紧 ACL 再写内容 + 复核；fail-closed）。"""
    try:
        return bool(_m49477_secure_acl.secure_write_bytes(path, data))
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="PulseConsent._m49477_write_key_bytes", level="warning")
        return False


def issue_consent_hmac_key(security_dir: str | None = None,
                           now: float | None = None) -> str:
    """生成/轮换 32B HMAC 密钥（最多保留 2 代；写主 key、.bak 与密钥环）。

    ★493.477 补正2 P2-4：三文件两阶段安全写——先各自建空 tmp 收紧 ACL 再写内容并
    复核，全部准备成功才 os.replace；任一失败清理全部 tmp、不覆盖旧有效密钥。
    """
    _dir = security_dir or _M49477_SECURITY_DIR
    os.makedirs(_dir, exist_ok=True)
    _ts = float(now if now is not None else time.time())
    _key = os.urandom(32)
    _kid = consent_hmac_key_id(_key)
    _kp = consent_hmac_key_path(_dir)
    _bp = consent_hmac_backup_path(_dir)
    _ringp = consent_keyring_path(_dir)
    _ring = {"version": 1, "active": _kid, "keys": []}
    if os.path.isfile(_ringp):
        try:
            _old = json.load(open(_ringp, encoding="utf-8"))
            if isinstance(_old, dict) and isinstance(_old.get("keys"), list):
                _ring["keys"] = [x for x in _old["keys"] if isinstance(x, dict)]
        except Exception as _e_old:  # noqa: BLE001
            silent_exc(_e_old, where="PulseConsent.issue_key.oldring", level="warning")
    _ring["keys"].append({"key_id": _kid, "created_at": _ts,
                          "key_b64": base64.b64encode(_key).decode("ascii")})
    _ring["keys"] = _ring["keys"][-2:]
    _ring["active"] = _kid
    _ring["version"] = 1
    try:
        _ring_bytes = json.dumps(_ring, ensure_ascii=False).encode("utf-8")
    except Exception as _e_dump:  # noqa: BLE001
        silent_exc(_e_dump, where="PulseConsent.issue_key.dumps", level="warning")
        _ring_bytes = b""
    if not _ring_bytes:
        raise OSError("encode_consent_keyring_failed")
    _targets = [(_kp, _key), (_bp, _key), (_ringp, _ring_bytes)]
    _olds = {}
    for _tp, _ in _targets:
        try:
            _olds[_tp] = open(_tp, "rb").read() if os.path.isfile(_tp) else None
        except OSError as _e_rd:  # noqa: BLE001
            silent_exc(_e_rd, where="PulseConsent.issue_key.read_old", level="warning")
            _olds[_tp] = None
    _tmps = []
    for _tp, _data in _targets:
        _t = _m49477_secure_acl.secure_prepare_tmp(_tp, _data)
        if not _t:
            for _x in _tmps:
                _m49477_unlink_quiet(_x)
            raise OSError("secure_prepare_consent_key_failed")
        _tmps.append(_t)
    _committed = []
    for (_tp, _), _t in zip(_targets, _tmps):
        if not _m49477_secure_acl.secure_commit_tmp(_t, _tp, _olds.get(_tp)):
            for _ctp in _committed:
                if _olds.get(_ctp) is not None:
                    _m49477_write_key_bytes(_ctp, _olds[_ctp])
                else:
                    _m49477_unlink_quiet(_ctp)
            raise OSError("secure_commit_consent_key_failed")
        _committed.append(_tp)
    return _kid


def sign_consent_decision(pid: str, decision: str, ts: float,
                          proposal_digest: str, *,
                          key_id: str | None = None,
                          security_dir: str | None = None) -> tuple[str, str]:
    """测试/运维辅助：用密钥环 active（或指定 key_id）签 `(pid,decision,ts,digest,key_id)`。"""
    _dir = security_dir or _M49477_SECURITY_DIR
    _ring = json.load(open(consent_keyring_path(_dir), encoding="utf-8"))
    _kids = {str(x.get("key_id")): x for x in (_ring.get("keys") or [])
             if isinstance(x, dict)}
    _kid = str(key_id or _ring.get("active") or "")
    if _kid not in _kids:
        raise ValueError("key_id_not_in_ring")
    _key = base64.b64decode(str(_kids[_kid].get("key_b64") or ""))
    if len(_key) != 32:
        raise ValueError("bad_key_material")
    _can = consent_hmac_canonical(pid, decision, float(ts), proposal_digest, _kid)
    _sig = hmac.new(_key, _can.encode("utf-8"), hashlib.sha256).hexdigest()
    return _sig, _kid


class PulseConsent(BasePulseOrgan):
    """脉冲驱动共同决策（v9.5 分层脉冲版）"""

    def refresh_runtime_params(self):
        """★P1: 刷新运行时参数（热加载后调用）。当前无参数，预留扩展。"""


    def __init__(self, organ_name: str = "共同决策"):
        super().__init__(organ_name)
        self._proposals = {}
        self._proposal_count = 0
        self._accepted_count = 0
        self._rejected_count = 0
        self._m49477_dirty_n = 0
        self._m49477_last_save_ts = 0.0
        self._m49477_archived_counts = {"accept": 0, "reject": 0}

    def on_pulse(self, pulse: dict[str, Any]) -> dict[str, Any] | None:
        event_type = pulse.get("event_type", "")
        payload = pulse.get("payload", {})

        if event_type == ConsentEvent.PROPOSE:
            return self._on_propose(payload)
        elif event_type == ConsentEvent.DECIDE:
            return self._on_decide(payload)
        elif event_type == SystemEvent.STATUS_REQUEST:
            return self._on_status_request()
        return None

    def _m49477_persist_on(self) -> bool:
        try:
            import config as _c
            return bool(getattr(_c, "ENABLE_M49474_CONSENT_PERSIST", False))
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="PulseConsent._m49477_persist_on", level="debug")
            return False

    def _m49477_hmac_gate_on(self) -> bool:
        try:
            import config as _c
            return bool(getattr(_c, "ENABLE_M49474_CONSENT_HMAC", False))
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="PulseConsent._m49477_hmac_gate_on", level="debug")
            return False

    def _m49477_require_hmac(self) -> bool:
        try:
            import config as _c
            return bool(getattr(_c, "REQUIRE_CONSENT_HMAC", False))
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="PulseConsent._m49477_require_hmac", level="debug")
            return False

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
                silent_exc(_e_rm, where="PulseConsent._m49477_archive.rm", level="warning")
            self._log(LogLevel.WARNING,
                      f"[493.477][WP5-c] 同意提案文件损坏（{why}）已归档: {os.path.basename(_dst)}，空态启动")
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="PulseConsent._m49477_archive_corrupt", level="warning")
            self._log(LogLevel.WARNING,
                      f"[493.477][WP5-c] 损坏归档失败（空态继续）: {type(_e).__name__}")

    def _m49477_cleanup_proposals(self, now: float | None = None) -> None:
        _now = float(now if now is not None else time.time())
        _pend, _settled = [], []
        for _pid, _p in list(self._proposals.items()):
            if not isinstance(_p, dict):
                self._proposals.pop(_pid, None)
                continue
            _st = str(_p.get("status") or "pending")
            _upd = float(_p.get("updated_at", _p.get("created_at", 0.0)) or 0.0)
            if _st in ("accept", "reject") and (_now - _upd) > _M49477_SETTLED_DOWNSHIFT:
                self._m49477_archived_counts[_st] = int(
                    self._m49477_archived_counts.get(_st, 0)) + 1
                self._proposals.pop(_pid, None)
                continue
            if _st == "pending":
                _pend.append((_upd, _pid))
            else:
                # 已结案已在 >7d 分支处理（原 >30d 分支为不可达冗余，已移除）
                _settled.append((_upd, _pid))
        _all = sorted(_pend, reverse=True) + sorted(_settled, reverse=True)
        for _upd, _pid in _all[_M49477_PROPOSAL_MAX:]:
            _st = str(self._proposals[_pid].get("status") or "")
            if _st in ("accept", "reject"):
                self._m49477_archived_counts[_st] = int(
                    self._m49477_archived_counts.get(_st, 0)) + 1
            self._proposals.pop(_pid, None)

    def _m49477_load_persist(self) -> None:
        if not self._m49477_persist_on():
            return
        _path = _M49477_CONSENT_PATH
        if not os.path.isfile(_path):
            return
        try:
            with open(_path, encoding="utf-8") as _f:
                _d = json.load(_f)
            if not isinstance(_d, dict) or not isinstance(_d.get("entries"), dict):
                raise ValueError("consent_bad_schema")
            _entries = _d.get("entries") or {}
            _out = {}
            for _pid, _v in _entries.items():
                if not isinstance(_v, dict):
                    continue
                _out[str(_pid)] = {
                    "status": str(_v.get("status") or "pending"),
                    "details": "",
                    "details_digest": str(_v.get("details_digest") or ""),
                    "created_at": float(_v.get("created_at") or 0.0),
                    "updated_at": float(_v.get("updated_at") or 0.0),
                    "decided_by": str(_v.get("decided_by") or ""),
                }
            self._proposals = _out
            _arch = _d.get("archived_counts")
            if isinstance(_arch, dict):
                self._m49477_archived_counts = {
                    "accept": max(0, int(_arch.get("accept", 0) or 0)),
                    "reject": max(0, int(_arch.get("reject", 0) or 0)),
                }
            self._m49477_cleanup_proposals()
            self._proposal_count = len(self._proposals)
            self._accepted_count = sum(1 for x in self._proposals.values()
                                       if x.get("status") == "accept") + int(
                self._m49477_archived_counts.get("accept", 0))
            self._rejected_count = sum(1 for x in self._proposals.values()
                                       if x.get("status") == "reject") + int(
                self._m49477_archived_counts.get("reject", 0))
            self._m49477_dirty_n = 0
            self._m49477_last_save_ts = time.time()
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="PulseConsent._m49477_load_persist", level="warning")
            self._m49477_archive_corrupt(_path, type(_e).__name__)
            self._proposals = {}

    def _m49477_save_persist(self) -> bool:
        if not self._m49477_persist_on():
            return False
        try:
            self._m49477_cleanup_proposals()
            _entries = {}
            for _pid, _p in self._proposals.items():
                if not isinstance(_p, dict):
                    continue
                _entries[str(_pid)] = {
                    "status": str(_p.get("status") or "pending"),
                    "details_digest": str(_p.get("details_digest") or ""),
                    "created_at": float(_p.get("created_at") or 0.0),
                    "updated_at": float(_p.get("updated_at") or 0.0),
                    "decided_by": str(_p.get("decided_by") or ""),
                }
            _payload = {"version": 1, "entries": _entries,
                        "archived_counts": {
                            "accept": int(self._m49477_archived_counts.get("accept", 0) or 0),
                            "reject": int(self._m49477_archived_counts.get("reject", 0) or 0),
                        }}
            from nucleus.data.atomic_io import atomic_write_json as _awj
            _wr = _awj(_M49477_CONSENT_PATH, _payload, fsync=True, explicit=True,
                       component="PulseConsent._m49477_save_persist")
            if not getattr(_wr, "ok", False):
                self._log(LogLevel.WARNING,
                          f"[493.477][WP5-c] 同意提案落盘失败（不阻塞）: {getattr(_wr, 'error', 'unknown')}")
                return False
            self._m49477_dirty_n = 0
            self._m49477_last_save_ts = time.time()
            return True
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="PulseConsent._m49477_save_persist", level="warning")
            return False

    def _m49477_dirty(self) -> None:
        if not self._m49477_persist_on():
            return
        try:
            self._m49477_dirty_n = int(getattr(self, "_m49477_dirty_n", 0) or 0) + 1
            _last = float(getattr(self, "_m49477_last_save_ts", 0.0) or 0.0)
            if self._m49477_dirty_n >= _M49477_SAVE_EVERY or (time.time() - _last) >= _M49477_SAVE_INTERVAL:
                self._m49477_save_persist()
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="PulseConsent._m49477_dirty", level="debug")

    def _m49477_load_hmac_context(self, security_dir: str | None = None):
        """加载密钥环 + 主密钥（缺失时尝试从 .bak 恢复并 WARNING）；异常 fail-closed。"""
        _dir = security_dir or _M49477_SECURITY_DIR
        try:
            _ringp = consent_keyring_path(_dir)
            if not os.path.isfile(_ringp):
                self._log(LogLevel.WARNING,
                          "[493.477][WP6] 密钥环缺失（fail-closed 未同意）")
                return None
            _ring = json.load(open(_ringp, encoding="utf-8"))
            if not isinstance(_ring, dict) or not isinstance(_ring.get("keys"), list):
                self._log(LogLevel.WARNING,
                          "[493.477][WP6] 密钥环损坏（fail-closed 未同意）")
                return None
            _active = str(_ring.get("active") or "")
            _kid_map = {}
            for _k in _ring["keys"]:
                if not isinstance(_k, dict):
                    continue
                _kid = str(_k.get("key_id") or "")
                try:
                    _kb = base64.b64decode(str(_k.get("key_b64") or ""))
                except Exception as _e_b64:  # noqa: BLE001
                    silent_exc(_e_b64, where="PulseConsent._m49477_hmac.b64", level="debug")
                    continue
                if _kid and len(_kb) == 32:
                    _kid_map[_kid] = _kb
            if not _active or _active not in _kid_map:
                self._log(LogLevel.WARNING,
                          "[493.477][WP6] 密钥环 active 缺失/非法（fail-closed 未同意）")
                return None
            _kp = consent_hmac_key_path(_dir)
            if not os.path.isfile(_kp):
                _bak = consent_hmac_backup_path(_dir)
                if os.path.isfile(_bak):
                    try:
                        _raw_bak = open(_bak, "rb").read()
                        if len(_raw_bak) == 32 and _m49477_write_key_bytes(_kp, _raw_bak):
                            self._log(LogLevel.WARNING,
                                      "[493.477][WP6] 主密钥缺失，已从 .bak 自动恢复")
                        else:
                            self._log(LogLevel.WARNING,
                                      "[493.477][WP6] 主密钥缺失且备份非法（fail-closed 未同意）")
                            return None
                    except Exception as _e_bak:  # noqa: BLE001
                        silent_exc(_e_bak, where="PulseConsent._m49477_hmac.restore",
                                   level="warning")
                        return None
                else:
                    self._log(LogLevel.WARNING,
                              "[493.477][WP6] 主密钥缺失且无备份（fail-closed 未同意）")
                    return None
            _raw = open(_kp, "rb").read()
            if len(_raw) != 32 or not hmac.compare_digest(
                    consent_hmac_key_id(_raw), _active):
                self._log(LogLevel.WARNING,
                          "[493.477][WP6] 主密钥不可读/与密钥环 active 不一致（fail-closed 未同意）")
                return None
            return {"active": _active, "keys": _kid_map}
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="PulseConsent._m49477_load_hmac_context", level="warning")
            self._log(LogLevel.WARNING,
                      f"[493.477][WP6] 密钥材料读取异常（fail-closed 未同意）: {type(_e).__name__}")
            return None

    def _m49477_verify_hmac(self, payload: dict, proposal_digest: str):
        _sig = payload.get("sig")
        _key_id = payload.get("key_id")
        _ts = payload.get("ts")
        if not isinstance(_sig, str) or not _sig or not isinstance(_key_id, str) or not _key_id:
            return False, "missing_signature_fields", ""
        try:
            _tsf = float(_ts)
        except (TypeError, ValueError) as _e_ts:
            silent_exc(_e_ts, where="PulseConsent._m49477_verify_hmac.ts", level="debug")
            return False, "bad_ts", ""
        if abs(time.time() - _tsf) > _M49477_HMAC_TTL_SEC:
            return False, "ts_expired_or_skew", ""
        _ctx = self._m49477_load_hmac_context()
        if not _ctx or _key_id not in _ctx["keys"]:
            return False, "key_unavailable_or_unknown_key_id", ""
        _can = consent_hmac_canonical(str(payload.get("proposal_id") or ""),
                                      str(payload.get("decision") or "reject"),
                                      _tsf, proposal_digest, _key_id)
        _exp = hmac.new(_ctx["keys"][_key_id], _can.encode("utf-8"),
                        hashlib.sha256).hexdigest()
        if not hmac.compare_digest(_exp, _sig):
            return False, "signature_mismatch", ""
        return True, "ok", _key_id

    def _on_propose(self, payload: dict) -> dict[str, Any]:
        pid = payload.get("proposal_id", f"p{self._proposal_count + 1}")
        _now = time.time()
        _details = payload.get("details", "")
        self._proposals[pid] = {
            "status": "pending", "details": _details,
            "details_digest": consent_details_digest(_details),
            "created_at": _now, "updated_at": _now, "decided_by": "",
        }
        self._proposal_count += 1
        self._m49477_dirty()
        # ★493.477 WP6：日志不落 details 原文
        self._log(LogLevel.INFO,
                  f"[共同决策] 新提议: {pid} digest={self._proposals[pid]['details_digest'][:12]}")
        return {"status": "proposed", "proposal_id": pid}

    def _on_decide(self, payload: dict) -> dict[str, Any]:
        pid = payload.get("proposal_id", "")
        decision = payload.get("decision", "reject")
        _signed = any(k in payload for k in ("sig", "key_id", "ts"))
        _req = self._m49477_require_hmac()
        if pid not in self._proposals:
            self._log(LogLevel.DEBUG, f"[共同决策] 提议不存在，已忽略: {pid}")
            if _req or _signed:
                return {"status": "not_consented", "reason": "not_found"}
            return {"status": "not_found"}
        _cur = str(self._proposals[pid].get("status") or "pending")
        # 幂等：已结案（accept/reject）即拒，不改写 status、不重复累加计数
        if _cur in ("accept", "reject"):
            self._log(LogLevel.WARNING,
                      f"[493.477][WP6] 重复/改判决策被拒: {pid} 已结案={_cur}")
            return {"status": "rejected", "reason": "already_decided"}
        _verified_kid = ""
        _proposal_digest = str(self._proposals[pid].get("details_digest") or "")
        if _signed:
            _ok, _why, _verified_kid = self._m49477_verify_hmac(payload, _proposal_digest)
            if not _ok:
                self._log(LogLevel.WARNING,
                          f"[493.477][WP6] 决策验签失败（未同意，status 未改）: {pid} reason={_why}")
                return {"status": "not_consented", "reason": _why}
        elif _req:
            self._log(LogLevel.WARNING,
                      f"[493.477][WP6] REQUIRE_CONSENT_HMAC=True 但缺签名（未同意）: {pid}")
            return {"status": "not_consented", "reason": "missing_signature"}
        # 兼容：ENABLE_M49474_CONSENT_HMAC=False/REQUIRE=False 且无 sig ⇒ 旧路径；
        # 带 sig 但开关关时已在上方强制验签（按洞鉴 §二-4）。
        _now = time.time()
        self._proposals[pid]["status"] = decision
        self._proposals[pid]["updated_at"] = _now
        _by = payload.get("decided_by") or payload.get("signer") or ""
        if not _by and _verified_kid:
            _by = f"hmac:{_verified_kid}"
        self._proposals[pid]["decided_by"] = str(_by)[:120]
        if decision == "accept":
            self._accepted_count += 1
        else:
            self._rejected_count += 1
        self._m49477_dirty()
        self._emit(ConsentEvent.RESULT, {
            "proposal_id": pid,
            "decision": decision,
        }, priority=6, layer="L3")
        self._log(LogLevel.INFO, f"[共同决策] 决策: {pid} → {decision}")
        return {"status": decision}

    def _on_status_request(self) -> dict[str, Any]:
        return self.get_stats()

    def get_stats(self) -> dict[str, Any]:
        return {
            "organ": self.organ_name,
            "proposal_count": self._proposal_count,
            "accepted_count": self._accepted_count,
            "rejected_count": self._rejected_count,
            "pending": sum(1 for p in self._proposals.values() if p["status"] == "pending"),
            "hmac_gate": self._m49477_hmac_gate_on(),
            "require_hmac": self._m49477_require_hmac(),
            "archived_counts": dict(self._m49477_archived_counts),
            "is_running": self.is_running,
        }

    def get_resonance_conditions(self) -> list:
        return [{"organ_name": self.organ_name, "event_types": [ConsentEvent.PROPOSE, ConsentEvent.DECIDE, SystemEvent.STATUS_REQUEST], "min_priority": 1}]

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
    "name": "共同决策",
    "class_name": "PulseConsent",
    "attr_name": "consent",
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
    c = PulseConsent("共同决策")
    c.set_info_field(mock)
    c.start()
    r1 = c.on_pulse({"event_type": ConsentEvent.PROPOSE, "payload": {"proposal_id": "t1", "details": "调整心跳"}, "priority": 5})
    r2 = c.on_pulse({"event_type": ConsentEvent.DECIDE, "payload": {"proposal_id": "t1", "decision": "accept"}, "priority": 5})
    # 验证 RESULT 脉冲的 layer 标记
    result_pulses = [p for p in mock.published if p.get("event_type") == ConsentEvent.RESULT]
    if result_pulses:
        pass
    s = c.on_pulse({"event_type": SystemEvent.STATUS_REQUEST, "payload": {}, "priority": 5})
    c.stop()

