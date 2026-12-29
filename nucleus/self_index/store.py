# -*- coding: utf-8 -*-
"""493批：Self-Index 存储（TTL 缓存 + 落盘 data/self_index/*.json）。

设计（任务书 §纪律 + 493-2/3/4「每小时 / 每分钟刷新」诉求）：
  * 三个导出器各自独立 TTL（事件:1h / 运行态:1min / 意图:1h），**不注入任何定时器**、
    不影响现有链路；查询驱动刷新，满足「不要每个事件都实时查」；
  * 落盘路径相对 `data/self_index`（不写死绝对路径，纪律 §2），文件内含 generated_at
    时间戳（纪律 §2「加时间戳」）；固定文件名 + 内容时间戳，不累积历史文件；
  * 开关 ENABLE_M493_SELF_INDEX 关闭时，refresh 直接返回 None（不读源、不落盘）。
"""
from __future__ import annotations

import json
import os
import time

from nucleus._silent_except import silent_exc
from nucleus.self_index import exporters
from nucleus.self_index.schema import build_self_index

#: 各 kind 的刷新间隔（秒）
_TTL = {
    "event_subscribers": 3600,   # 493-2：每小时刷新
    "organs_runtime": 60,        # 493-3：每分钟刷新
    "intent_map": 3600,          # 493-4：每小时刷新
    "module_graph": 3600,        # 493.5-1：模块图每小时刷新（构建一次约 <10s，落盘缓存）
}

#: 493.31 刀2：默认落盘根单一常量。生产 = ``data/self_index``；pytest 会话期由
#: conftest 的 autouse 重定向指到 tmp 沙箱，使「生产观测面」只由活体写。
#: 显式传 ``root=`` 的调用方不受影响（尊重调用方注入）。
DEFAULT_ROOT = "data/self_index"


class SelfIndexStore:
    """Self-Index 进程内缓存 + 落盘。线程不安全（单线程查询场景足够）。"""

    def __init__(self, root: str | None = None):
        self._root = root if root is not None else DEFAULT_ROOT
        self._cache: dict = {}
        self._cache_at: dict = {}

    # ---- 内部：刷新 + 落盘 ----
    def _refresh(self, kind: str):
        import config as _cfg
        # 493.5 各刀独立开关；493 三导出走总开关
        if kind == "module_graph":
            if not bool(getattr(_cfg, "ENABLE_M4935_MODULE_GRAPH", True)):
                return None
        elif kind == "organ_aliases":
            if not bool(getattr(_cfg, "ENABLE_M4935_ORGAN_ALIASES", True)):
                return None
        elif kind == "actions":
            if not bool(getattr(_cfg, "ENABLE_M4935_ACTION_LIBRARY", True)):
                return None
        else:
            if not exporters._self_index_on():
                return None
        _now = time.time()
        _at = self._cache_at.get(kind, 0)
        if kind in self._cache and (_now - _at) < _TTL.get(kind, 3600):
            return self._cache[kind]
        if kind == "event_subscribers":
            _data = exporters.export_event_subscribers()
        elif kind == "organs_runtime":
            _data = exporters.export_organs_runtime()
        elif kind == "intent_map":
            _data = exporters.export_intent_map()
        elif kind == "module_graph":
            from nucleus.self_index import module_graph as _mg
            _data = _mg.build_module_graph()
        elif kind == "organ_aliases":
            _data = exporters.export_organ_aliases()
        elif kind == "actions":
            _data = exporters.export_actions()
        else:
            return None
        self._cache[kind] = _data
        self._cache_at[kind] = _now
        self._dump(kind, _data)
        return _data

    @staticmethod
    def _m49472_atomic_on() -> bool:
        try:
            from nucleus.data.m49472_utils import switch_on as _so
            return bool(_so("ENABLE_M49470_SELF_INDEX_ATOMIC", True))
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="SelfIndexStore._m49472_atomic_on", level="debug")
            return False

    def _dump(self, kind: str, data: dict) -> None:
        """落盘 data/self_index/{kind}.json（含 generated_at 时间戳，不累积历史文件名）。

        493.101 刀4（G-14）：原子写；★493.472 WP4 收口到 atomic_io（唯一 tmp+replace 重试）。
        """
        try:
            os.makedirs(self._root, exist_ok=True)
            _p = os.path.join(self._root, f"{kind}.json")
            if self._m49472_atomic_on():
                from nucleus.data.atomic_io import atomic_write_json
                _wr = atomic_write_json(_p, data, indent=2, ensure_ascii=False,
                                        explicit=True,
                                        component="SelfIndexStore._dump")
                if not _wr.ok:
                    silent_exc(OSError(str(_wr.error or "atomic_write_failed")),
                               where="SelfIndexStore._dump.atomic", level="debug")
                return
            _tmp = _p + ".tmp"
            with open(_tmp, "w", encoding="utf-8") as _f:
                json.dump(data, _f, ensure_ascii=False, indent=2)
                _f.flush()
                os.fsync(_f.fileno())
            os.replace(_tmp, _p)
        except (OSError, TypeError) as _e:
            silent_exc(_e, where="SelfIndexStore._dump", level="debug")

    # ---- 访问器 ----
    def events(self) -> dict | None:
        return self._refresh("event_subscribers")

    def organs_runtime(self) -> dict | None:
        return self._refresh("organs_runtime")

    def intent_map(self) -> dict | None:
        return self._refresh("intent_map")

    # ---- 493.5 新增访问器 ----
    def module_graph(self) -> dict | None:
        return self._refresh("module_graph")

    def organ_aliases(self) -> dict | None:
        return self._refresh("organ_aliases")

    def actions(self) -> dict | None:
        return self._refresh("actions")

    def build(self) -> dict:
        """组装顶层 Self-Index（含 body_relations 推导 + 构件导出）。"""
        _ev = self.events() or {"events": {}}
        _or = self.organs_runtime() or {"organs": []}
        _im = self.intent_map() or {"intents": []}
        _br = exporters.derive_body_relations(_ev)
        _comp = exporters.export_components()  # 493.30 刀4：架构构件（module_graph.json）
        return build_self_index(
            _or.get("organs", []),
            _ev.get("events", {}),
            _im.get("intents", []),
            _br,
            components=_comp,
        )

    # ───────────────── 493.29 刀1：顶层索引落盘 / 启动加载 ─────────────────
    def save(self, index: dict | None = None) -> str:
        """将组装好的顶层索引落盘到 ``data/self_index/self_index.json``。

        493.28 只跑了 build 但没落盘 → 重启即丢、每次重建。这里把 build 结果写盘，
        使重启能从文件加载（见 ``load`` / ``load_or_build``）。``build`` 已写入
        ``generated_at``，文件自带时间戳。
        """
        _idx = index if index is not None else self.build()
        _path = os.path.join(self._root, "self_index.json")
        if self._m49472_atomic_on():
            os.makedirs(self._root, exist_ok=True)
            from nucleus.data.atomic_io import atomic_write_json
            _wr = atomic_write_json(_path, _idx, indent=2, ensure_ascii=False,
                                    explicit=True,
                                    component="SelfIndexStore.save")
            if not _wr.ok:
                raise OSError(f"SelfIndexStore.save atomic failed: {_wr.error}")
            return _path
        with open(_path, "w", encoding="utf-8") as _f:
            json.dump(_idx, _f, ensure_ascii=False, indent=2)
        return _path

    def load(self) -> dict | None:
        """从 ``data/self_index/self_index.json`` 加载已落盘的顶层索引。

        文件缺失 / 损坏 / 版本字段缺失 / 关键字段为空时返回 ``None``，交由调用方
        重新 build（满足任务书『文件不存在或损坏时才重新 build』）。
        """
        _path = os.path.join(self._root, "self_index.json")
        if not os.path.isfile(_path):
            return None
        try:
            with open(_path, encoding="utf-8") as _f:
                _d = json.load(_f)
        except Exception as _e:
            from nucleus.self_index.exporters import silent_exc
            silent_exc(_e, where="SelfIndexStore.load", level="debug")
            return None
        if not isinstance(_d, dict):
            return None
        if not _d.get("version"):
            return None
        # 493.30 刀4：components 字段为新增必填；旧版落盘文件缺 components 时视为
        # 失效、返回 None 触发重建（避免启动加载到缺构件的旧索引）。
        if not (_d.get("organs") and _d.get("events") and _d.get("intents")
                and _d.get("components")):
            return None
        return _d

    def load_or_build(self) -> dict:
        """493.29 刀1：优先从落盘文件加载；缺失/损坏/版本不符时重新 build 并落盘。

        返回索引本身；调用方可通过 ``generated_at`` 判断来源（磁盘加载 vs 重建）。
        构建失败不影响返回。
        """
        _idx = self.load()
        if _idx is not None:
            return _idx
        _idx = self.build()
        try:
            self.save(_idx)
        except Exception as _e:
            from nucleus.self_index.exporters import silent_exc
            silent_exc(_e, where="SelfIndexStore.load_or_build", level="debug")
        return _idx
