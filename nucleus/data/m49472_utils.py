# -*- coding: utf-8 -*-
"""★493.472 A196 WP1–WP8：原子写/锁/路径迁移共用小工具（纯函数，不写生产默认路径）。"""
from __future__ import annotations

import json
import os
import shutil
import sys
import time

from nucleus._silent_except import silent_exc


def cfg(name: str, default):
    try:
        _c = sys.modules.get("config")
        if _c is None:
            return default
        return getattr(_c, name, default)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where=f"m49472_utils.cfg:{name}", level="debug")
        return default


def switch_on(name: str, default: bool = False) -> bool:
    return bool(cfg(name, default))


def telemetry_fsync_on() -> bool:
    """P7：遥测类是否强制 fsync（默认 False → 遥测不强制 fsync）。"""
    return bool(cfg("M49470_FSYNC_TELEMETRY", False))


def project_root_default() -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))))


def archive_corrupted(path: str, root: str | None = None) -> str:
    """把损坏 JSON 原样复制到 `<root>/data/corrupted/`，返回归档路径或 ""。"""
    try:
        if not path or not os.path.isfile(path):
            return ""
        _root = root
        if not _root:
            try:
                _pp = os.path.abspath(str(path))
                _par = os.path.dirname(_pp)
                _root = (os.path.dirname(_par)
                         if os.path.basename(_par).lower() == "data"
                         else project_root_default())
            except Exception as _e_der:
                silent_exc(_e_der, where="m49472_utils.archive_corrupted.derive_root",
                           level="debug")
                _root = project_root_default()
        _d = os.path.join(_root, "data", "corrupted")
        os.makedirs(_d, exist_ok=True)
        _ts = time.strftime("%Y%m%d_%H%M%S", time.localtime())
        _base = os.path.basename(str(path))
        _dst = os.path.join(_d, f"{_base}.{_ts}.corrupt")
        _i = 1
        while os.path.exists(_dst):
            _dst = os.path.join(_d, f"{_base}.{_ts}_{_i}.corrupt")
            _i += 1
        shutil.copy2(path, _dst)
        try:
            from nucleus.logger import get_module_logger
            get_module_logger("AtomicIO").warning(
                "[493.472] JSON 损坏已归档: src=%s -> %s", path, _dst)
        except Exception as _e:
            silent_exc(_e, where="m49472_utils.archive_corrupted.log", level="debug")
        return _dst
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49472_utils.archive_corrupted", level="warning")
        return ""


def load_json_for_update(path: str, root: str | None = None,
                         default=None) -> tuple[bool, object, str]:
    """读 JSON（给原子更新前置检查）。

    Returns: (ok, data_or_None, error)
      * 文件不存在 ⇒ (True, default, "")
      * 合法 JSON ⇒ (True, data, "")
      * 损坏 ⇒ 归档到 data/corrupted/ + WARNING + (False, None, error)
        调用方不得把 {} 当正常覆盖写回。
    """
    try:
        if not os.path.isfile(path):
            return True, (default if default is not None else {}), ""
        try:
            with open(path, encoding="utf-8") as _f:
                _raw = _f.read()
            if not str(_raw).strip():
                return True, (default if default is not None else {}), ""
            _d = json.loads(_raw)
        except (OSError, ValueError) as _e:
            archive_corrupted(path, root=root)
            return False, None, f"{type(_e).__name__}: {_e}"
        if not isinstance(_d, dict):
            archive_corrupted(path, root=root)
            return False, None, "corrupt_root_not_dict"
        return True, _d, ""
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49472_utils.load_json_for_update", level="warning")
        return False, None, f"{type(_e).__name__}: {_e}"


_WARNED_LEGACY: set = set()


def abs_path_if_enabled(rel_or_abs: str, root: str | None = None) -> str:
    """★493.472 WP5：ENABLE_M49470_ABS_PATH 开时相对路径按项目根绝对化；关时原样返回。"""
    if not switch_on("ENABLE_M49470_ABS_PATH", False):
        return rel_or_abs
    if os.path.isabs(rel_or_abs):
        return rel_or_abs
    return os.path.join(root or project_root_default(), rel_or_abs)


def read_path_with_legacy(rel_or_abs: str, root: str | None = None,
                          label: str = "") -> tuple[str, bool]:
    """★493.472 WP5：ABS 开且新位置不存在而旧相对位置存在 ⇒ 优先读旧文件并 WARNING 一次。

    Returns: (choose_path, legacy_used)
    """
    if not switch_on("ENABLE_M49470_ABS_PATH", False):
        return rel_or_abs, False
    if os.path.isabs(rel_or_abs):
        return rel_or_abs, False
    _new = os.path.join(root or project_root_default(), rel_or_abs)
    _legacy = rel_or_abs
    if (not os.path.isfile(_new)) and os.path.isfile(_legacy):
        _key = f"{label}:{rel_or_abs}"
        if _key not in _WARNED_LEGACY:
            _WARNED_LEGACY.add(_key)
            try:
                from nucleus.logger import get_module_logger
                get_module_logger("AtomicIO").warning(
                    "[493.472][WP5] 旧相对路径存在、新绝对路径不存在，优先读旧文件（不自动删除/不双写）: %s -> %s",
                    _legacy, _new)
            except Exception as _e:
                silent_exc(_e, where="m49472_utils.read_path_with_legacy.log", level="debug")
        return _legacy, True
    return _new, False


def atomic_write_json_if_enabled(path: str, obj, *, indent: int | None = 2,
                                 fsync: bool | None = None,
                                 component: str = "") -> bool:
    """既有 ENABLE_M49470_ATOMIC_IO 控制；开时走 atomic_io，关时调用方走旧写。"""
    if not switch_on("ENABLE_M49470_ATOMIC_IO", True):
        return False
    from nucleus.data.atomic_io import atomic_write_json
    if fsync is None:
        fsync = telemetry_fsync_on()
    _wr = atomic_write_json(path, obj, indent=indent, ensure_ascii=False,
                            fsync=fsync, explicit=True, component=component)
    return bool(_wr.ok)
