#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★493.110 刀2（G-36-N1）自测：DNS 熔断**冷却 / half-open / 指数退避**。

跑法：``python tools/m493110_check_dns_circuit_recovery.py``

三个场景（任务书验收①）：
1. **死锁复现**：同 host 连续 3 次解析失败 ⇒ 第 4 次返回 `dns_circuit_open`；
2. **冷却恢复**：把 `opened_at` 回拨超过 `cooldown_s` ⇒ 同 host **能重新进入解析**；
3. **退避**：half-open 再失败 ⇒ `cooldown_s` 翻倍且 **≤ MAX_S(600)**。

做法：把 `socket.getaddrinfo` 临时替换为「必抛 `gaierror`」，直接驱动真实
`ssrf_guard._m49398_dns_resolve()` 状态机；每次调用后清负缓存（否则 60s TTL 内
会直接命中缓存、不进入计数/熔断判据）。

只读生产数据；**不改**任何 DNS/私网判据，只观察 `_M49398_DNS_FAIL` 三元组。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from nucleus._silent_except import silent_exc  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
except (AttributeError, ValueError, OSError) as _e_out:  # noqa: BLE001
    silent_exc(_e_out, where="m493110_check_dns_circuit_recovery:stdout", level="debug")

import nucleus.ssrf_guard as G  # noqa: E402

HOST = "m493110.fake.test"
_out: dict = {}


def _drop_cache() -> None:
    with G._m49398_dns_lock():
        G._M49398_DNS_CACHE.pop(HOST, None)


def _reset() -> None:
    with G._m49398_dns_lock():
        G._M49398_DNS_CACHE.pop(HOST, None)
        G._M49398_DNS_FAIL.pop(HOST, None)


def _snap() -> list:
    with G._m49398_dns_lock():
        return list(G._M49398_DNS_FAIL.get(HOST) or ())


def _rollback_opened(seconds: float = None) -> None:
    """把 opened_at 回拨 `cooldown + 1s`（模拟冷却到期）。"""
    _f = _snap()
    if not _f:
        return
    _back = float(_f[2] if len(_f) > 2 else 0.0) + 1.0
    with G._m49398_dns_lock():
        G._M49398_DNS_FAIL[HOST] = (int(_f[0]), float(_f[1]) - _back, float(_f[2]))


def main() -> int:
    _orig = G.socket.getaddrinfo

    def _boom(*_a, **_k):
        raise G.socket.gaierror("m493110 fake dns failure")

    G.socket.getaddrinfo = _boom
    try:
        # ① 死锁复现：连续 3 次失败（每次清负缓存）⇒ 第 4 次 dns_circuit_open
        _reset()
        for _ in range(3):
            G._m49398_dns_resolve(HOST)
            _drop_cache()
        _out["after_3_fail"] = _snap()
        _r4 = G._m49398_dns_resolve(HOST)
        _out["fourth"] = list(_r4[:2])
        _out["fourth_is_circuit_open"] = (_r4[1] == "dns_circuit_open")

        # ② 冷却恢复：opened_at 回拨 > cooldown ⇒ 不再直接拒，而是重新进入解析
        _rollback_opened()
        _out["before_half_open"] = _snap()
        _r5 = G._m49398_dns_resolve(HOST)
        _out["half_open"] = list(_r5[:2])
        _out["half_open_not_circuit"] = (_r5[1] != "dns_circuit_open")
        _out["after_half_open_fail"] = _snap()

        # ③ 退避：half-open 再失败 ⇒ cooldown 翻倍（30→60→120→240→480→600→600）
        _seq = [_snap()[2]]
        for _ in range(6):
            _drop_cache()
            _rollback_opened()
            G._m49398_dns_resolve(HOST)
            _seq.append(_snap()[2])
        _out["cooldown_seq"] = _seq
        _out["capped_le_600"] = all(float(_c) <= 600.0 for _c in _seq)
        _out["monotonic_after_first"] = all(
            _seq[_i] <= _seq[_i + 1] for _i in range(1, len(_seq) - 1))
    finally:
        G.socket.getaddrinfo = _orig
        _reset()

    _ok = (
        _out["after_3_fail"][:1] == [3]
        and _out["fourth_is_circuit_open"]
        and _out["half_open_not_circuit"]
        and float(_out["after_half_open_fail"][2]) > float(_out["after_3_fail"][2])
        and _out["capped_le_600"]
        and _out["monotonic_after_first"]
    )
    _out["ok"] = bool(_ok)
    print(json.dumps(_out, ensure_ascii=False, indent=1))
    return 0 if _ok else 1


if __name__ == "__main__":
    sys.exit(main())
