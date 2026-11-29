# -*- coding: utf-8 -*-
"""493.50/493.51：StateCommitter —— `life_state` 单写口 + WAL + manifest。

493.50 刀4（K3）基础能力：
  * **单写口**：所有 life_state 持久化写只经 ``commit()``；
  * **单调递增版本号**：每次提交 version +1；跨进程用锁文件串行，杜绝「最后写者赢」；
  * **原子写**：临时文件 + fsync + ``os.replace``。

493.51 刀2（WAL）：写序 **WAL append+flush+fsync → 内存 → 原子写状态 → manifest → 截断**；
  * 每条 WAL 行带 ``checksum``（state 的 sha256 前 16 位），坏行/截断行可识别并跳过；
  * ``recover()`` 启动对账：WAL 版本高于状态文件时回放（幂等：已是最新则跳过）。

493.51 刀3（manifest + 截断/滚动）：
  * ``data/state/manifest.json``（schema/version/last_seq/sha256），自身原子写并保留 ``.bak``；
  * sha 不匹配 → 从 WAL 回放；manifest 缺失/损坏 → ``.bak`` → 全量重建；
  * 截断：保留最近 100 条；单文件 10MB 滚动，保留 2 代。

能力边界：只扩 ``life_state``，**不扩 emotion_state**（烛微50 明确不建议）。

manifest 多状态 schema（``state_manifest/2``）已定稿见
``docs/路灯与星轨对话/设计/状态manifest_v2_schema定稿_20261117.md``
（493.53 刀6 **只定稿不实现**，当前 `_write_manifest` 仍写 v1）。
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import threading
import time

from nucleus._silent_except import silent_exc

_DEFAULT_PATH = os.path.join("data", "monitor", "life_state.json")
_DEFAULT_WAL = os.path.join("data", "state", "life_state.wal")
_DEFAULT_MANIFEST = os.path.join("data", "state", "manifest.json")
_LOCK_TIMEOUT = 2.0
_STALE_LOCK_SEC = 30.0
_WAL_KEEP_ROWS = 100
_WAL_MAX_BYTES = 10 * 1024 * 1024
_WAL_KEEP_GENS = 2


def _checksum(obj) -> str:
    """state 的稳定摘要（排序键 + 紧凑 JSON），用于 WAL/manifest 一致性校验。"""
    _s = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(_s.encode("utf-8")).hexdigest()[:16]


def _fsync_dir(dirpath: str) -> None:
    """493.52 刀6（D7）：`os.replace` 后 fsync 父目录。

    Windows 对目录 fsync 支持弱（`os.open(dir, O_RDONLY)` 常 PermissionError），
    这里「尽力而为」：失败只记 debug，不影响主流程（POSIX 上则真正落盘目录项）。
    """
    # ★493.65 刀3（烛微 493.63 P2）：Windows 对目录 `os.fsync` 等价无效且必抛
    #   PermissionError（38 分钟 6 次噪音）。文件 fsync 已在 `_write_state` 先执行，
    #   目录项持久性由 NTFS 元数据日志保证，这里直接跳过。
    if os.name == "nt":
        return
    try:
        _fd = os.open(dirpath or ".", os.O_RDONLY)
        try:
            os.fsync(_fd)
        finally:
            os.close(_fd)
    except OSError as _e:  # noqa: BLE001
        silent_exc(_e, where="state_committer.fsync_dir", level="debug")


@contextlib.contextmanager
def _file_lock(lock_path: str, timeout: float = _LOCK_TIMEOUT):
    """跨进程独占锁：O_CREAT|O_EXCL 原子创建，超时/陈旧锁自动清理。"""
    _deadline = time.time() + timeout
    _fd = None
    while True:
        try:
            _fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_RDWR)
            break
        except FileExistsError:
            try:
                if time.time() - os.path.getmtime(lock_path) > _STALE_LOCK_SEC:
                    os.remove(lock_path)      # 进程崩溃遗留锁
                    continue
            except OSError as _e_clr:
                # ★493.161 刀2 批1-C：清残留锁失败（残留锁会阻塞后续提交）⇒ warning
                silent_exc(_e_clr, where="state_committer::_file_lock.clear_stale",
                           level="warning")
            if time.time() > _deadline:
                raise TimeoutError(f"StateCommitter 锁超时: {lock_path}")
            time.sleep(0.005)
        except OSError:
            if time.time() > _deadline:
                raise
            time.sleep(0.005)
    try:
        yield
    finally:
        try:
            os.close(_fd)
        except OSError as _e_cls:
            # ★493.161 刀2 批1-C：fd 关闭失败（可能泄漏句柄）⇒ warning
            silent_exc(_e_cls, where="state_committer::_file_lock.close_fd",
                       level="warning")
        try:
            os.remove(lock_path)
        except OSError as _e_rm:
            # ★493.161 刀2 批1-C：锁文件删除失败（残留锁）⇒ warning
            silent_exc(_e_rm, where="state_committer::_file_lock.remove_lock",
                       level="warning")


class StateCommitter:
    """`life_state` 单写口：WAL 先行 + 版本号单调递增 + 原子写 + manifest 对账。"""

    def __init__(self, path: str = _DEFAULT_PATH, object_name: str = "life_state",
                 wal_path: str | None = None, manifest_path: str | None = None):
        self._path = path
        self._object = object_name
        # ★493.51 修正：自定义 path（测试/多实例）时 WAL/manifest 默认派生到同目录，
        #   避免多个实例共用 data/state/ 全局 WAL 互相污染（单测曾互相累加到 v25）；
        #   只有默认 path 才用任务书指定的 data/state/manifest.json。
        _is_default = (os.path.normpath(os.path.abspath(path))
                       == os.path.normpath(os.path.abspath(_DEFAULT_PATH)))
        _dir = os.path.dirname(path) or "."
        self._wal_path = wal_path or (_DEFAULT_WAL if _is_default else path + ".wal")
        self._manifest_path = manifest_path or (
            _DEFAULT_MANIFEST if _is_default else os.path.join(_dir, "manifest.json"))
        self._lock = threading.RLock()
        self._loaded = self._read_file()
        # 493.52 刀6（D8）：缓存 WAL 最大版本，避免每次 commit 全量重扫
        self._wal_max_cached = 0
        self._wal_scanned = False
        # ★493.53 刀1（E8）：进程级只读闸——recover 判 readonly 后由 RecoveryManager 置位，
        #   置位后 commit 一律拒绝（只打日志不拦写＝假保护）。
        self._readonly = False
        self._readonly_reason = "global_readonly"

    # ── 读状态 / 读 manifest ──
    def _read_json(self, path: str) -> dict:
        try:
            if not os.path.isfile(path):
                return {}
            with open(path, encoding="utf-8") as _f:
                _d = json.load(_f)
            return _d if isinstance(_d, dict) else {}
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where=f"state_committer.read_json:{os.path.basename(path)}",
                       level="debug")
            return {}

    def _read_file(self) -> dict:
        return self._read_json(self._path)

    def read(self) -> dict:
        """读最近一致版本（os.replace 原子性保证不会读到半截文件）。"""
        with self._lock:
            _d = self._read_file()
            if _d:
                self._loaded = _d
            return dict(self._loaded)

    def read_manifest(self) -> dict:
        """读 manifest；`state_manifest/2` 归一化成本对象的 v1 视图。"""
        _m = self._read_json(self._manifest_path) or {}
        if str(_m.get("schema")) == "state_manifest/2":
            _st = (_m.get("states") or {}).get(self._object) or {}
            return {**_m, "object": self._object,
                    "version": _st.get("version"),
                    "last_seq": _st.get("last_seq"),
                    "sha256": _st.get("sha256"),
                    "ts": _st.get("ts")}
        # ★493.62 热修：v1 账本是**单对象**（`object` 字段标识归属）。
        #   当前 committer 的 object 与账本 object 不一致时（典型：`emotion_state`
        #   读到 `life_state` 的 v1 账本），必须返回「无版本」视图——否则会把
        #   别人的 version=13 当成自己的，触发 `manifest_ahead` 误判只读。
        #   一致时（life_state 自己读）行为完全不变，仍返回 v1 原值。
        if _m.get("object") and str(_m.get("object")) != self._object:
            return {"schema": _m.get("schema"), "object": self._object,
                    "version": None, "last_seq": None, "sha256": None, "ts": None}
        return _m

    # ── 只读闸（493.53 刀1） ──
    def mark_readonly(self, reason: str = "global_readonly") -> None:
        """置进程级只读闸：此后 `commit()` 一律拒绝，不写 WAL/状态/manifest。"""
        self._readonly = True
        self._readonly_reason = str(reason or "global_readonly")

    @property
    def readonly(self) -> bool:
        return bool(self._readonly)

    # ── 原子写状态 ──
    def _write_state(self, payload: dict) -> None:
        os.makedirs(os.path.dirname(self._path) or ".", exist_ok=True)
        _tmp = f"{self._path}.tmp.{os.getpid()}.{threading.get_ident()}"
        try:
            with open(_tmp, "w", encoding="utf-8") as _f:
                json.dump(payload, _f, ensure_ascii=False)
                _f.flush()
                os.fsync(_f.fileno())
            os.replace(_tmp, self._path)
            _fsync_dir(os.path.dirname(self._path) or ".")
        finally:
            try:
                if os.path.isfile(_tmp):
                    os.remove(_tmp)
            except OSError as _e:  # noqa: BLE001
                silent_exc(_e, where="state_committer.write_state.cleanup", level="debug")

    # ── WAL ──
    def _wal_paths(self) -> list[str]:
        """493.52 刀4（D5）：当前代 + 滚动代 `.1`/`.2`（新→旧，去重时当前代优先）。"""
        return [self._wal_path, self._wal_path + ".1", self._wal_path + ".2"]

    def _read_wal_file(self, path: str) -> tuple[list[dict], list[str]]:
        """读单个 WAL 文件 → (有效行, 坏行原文)。"""
        _rows: list[dict] = []
        _bad: list[str] = []
        if not os.path.isfile(path):
            return _rows, _bad
        try:
            with open(path, encoding="utf-8", errors="replace") as _f:
                for _line in _f:
                    _line = _line.strip()
                    if not _line:
                        continue
                    try:
                        _row = json.loads(_line)
                    except Exception as _e:  # noqa: BLE001
                        silent_exc(_e, where="state_committer.wal.parse",
                                   level="warning")
                        _bad.append(_line)
                        continue
                    if (not isinstance(_row, dict)
                            or _row.get("checksum") != _checksum(_row.get("state"))):
                        silent_exc(ValueError("wal checksum mismatch"),
                                   where="state_committer.wal.checksum",
                                   level="warning")
                        _bad.append(_line)
                        continue
                    _rows.append(_row)
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="state_committer.wal.read", level="warning")
        return _rows, _bad

    def _wal_scan(self) -> dict:
        """扫描 WAL 三代：返回 {rows, bad_lines, last, bad_rows}。

        493.52 刀4（D5）：`.1`/`.2` 滚动代也扫，按 version 去重（current 代优先）。
        493.52 刀6（D6）：坏行原文收集进 `bad_rows`，由 `_flush_bad_rows` 落 `.bad`。
        """
        _rows: list[dict] = []
        _bad: list[str] = []
        for _p in self._wal_paths():
            _r, _b = self._read_wal_file(_p)
            _rows.extend(_r)
            _bad.extend(_b)
        # 按 version 去重：current 代先读，冲突时保留先读到的（更新的文件）
        _dedup: dict[int, dict] = {}
        for _r in _rows:
            _v = int(_r.get("version") or 0)
            if _v not in _dedup:
                _dedup[_v] = _r
        _rows = list(_dedup.values())
        _last = (max(_rows, key=lambda r: int(r.get("version") or 0))
                 if _rows else None)
        return {"rows": _rows, "bad_lines": len(_bad), "last": _last,
                "bad_rows": _bad}

    def _bad_wal_path(self) -> str:
        return self._wal_path + ".bad"

    def _dead_letter_path(self) -> str:
        return os.path.join(os.path.dirname(self._wal_path) or ".", "dead_letter.jsonl")

    def _flush_bad_rows(self, bad_rows: list[str]) -> int:
        """493.52 刀6（D6）：坏行移 `.bad` 文件 + dead_letter 摘要（按内容去重）。

        只追加不覆盖：WAL 截断后坏行仍可在 `.bad` 里追查；重复扫描不重复写。
        """
        if not bad_rows:
            return 0
        _seen: set[str] = set()
        try:
            if os.path.isfile(self._bad_wal_path()):
                with open(self._bad_wal_path(), encoding="utf-8", errors="replace") as _f:
                    _seen = {_l.rstrip("\n") for _l in _f if _l.strip()}
        except OSError as _e:  # noqa: BLE001
            silent_exc(_e, where="state_committer.bad_wal.read", level="debug")
        _new = [_r for _r in bad_rows if _r not in _seen]
        if not _new:
            return 0
        os.makedirs(os.path.dirname(self._bad_wal_path()) or ".", exist_ok=True)
        try:
            with open(self._bad_wal_path(), "a", encoding="utf-8") as _f:
                _f.write("\n".join(_new) + "\n")
                _f.flush()
                os.fsync(_f.fileno())
        except OSError as _e:  # noqa: BLE001
            silent_exc(_e, where="state_committer.bad_wal.write", level="warning")
            return 0
        try:
            with open(self._dead_letter_path(), "a", encoding="utf-8") as _f:
                _f.write(json.dumps({
                    "ts": round(time.time(), 3),
                    "wal": self._wal_path,
                    "bad_count": len(_new),
                    "sample": _new[:3],
                }, ensure_ascii=False) + "\n")
                _f.flush()
                os.fsync(_f.fileno())
        except OSError as _e:  # noqa: BLE001
            silent_exc(_e, where="state_committer.dead_letter.write", level="debug")
        return len(_new)

    def _wal_append(self, row: dict) -> None:
        os.makedirs(os.path.dirname(self._wal_path) or ".", exist_ok=True)
        with open(self._wal_path, "a", encoding="utf-8") as _f:
            _f.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
            _f.flush()
            os.fsync(_f.fileno())

    def _truncate_wal(self) -> dict:
        """截断/滚动：保留最近 100 条；单文件 >10MB 滚动保留 2 代。

        493.52 刀4：只对**当前代**做截断（`.1`/`.2` 不参与），避免把滚动代的行
        重复写回 current。
        """
        _rows, _ = self._read_wal_file(self._wal_path)
        _size = 0
        try:
            _size = os.path.getsize(self._wal_path) if os.path.isfile(self._wal_path) else 0
        except OSError as _e:  # noqa: BLE001
            silent_exc(_e, where="state_committer.wal.size", level="debug")
        if _size > _WAL_MAX_BYTES:
            try:
                _gen1 = self._wal_path + ".1"
                if os.path.isfile(_gen1):
                    os.replace(_gen1, self._wal_path + ".2")
                os.replace(self._wal_path, _gen1)
                _fsync_dir(os.path.dirname(self._wal_path) or ".")
            except OSError as _e:  # noqa: BLE001
                silent_exc(_e, where="state_committer.wal.roll", level="warning")
        elif len(_rows) <= _WAL_KEEP_ROWS:
            return {"truncated": 0, "kept": len(_rows), "rolled": False}
        _keep = _rows[-_WAL_KEEP_ROWS:]
        _tmp = f"{self._wal_path}.tmp.{os.getpid()}"
        try:
            with open(_tmp, "w", encoding="utf-8") as _f:
                for _r in _keep:
                    _f.write(json.dumps(_r, ensure_ascii=False, sort_keys=True) + "\n")
                _f.flush()
                os.fsync(_f.fileno())
            os.replace(_tmp, self._wal_path)
            _fsync_dir(os.path.dirname(self._wal_path) or ".")
        finally:
            try:
                if os.path.isfile(_tmp):
                    os.remove(_tmp)
            except OSError as _e:  # noqa: BLE001
                silent_exc(_e, where="state_committer.wal.truncate.cleanup", level="debug")
        return {"truncated": max(0, len(_rows) - len(_keep)), "kept": len(_keep),
                "rolled": _size > _WAL_MAX_BYTES}

    # ── manifest ──
    def _write_manifest(self, row: dict) -> dict:
        """★493.60 刀5：`state_manifest/2` 多对象（life_state + emotion_state）。

        结构：`{"schema":"state_manifest/2","states":{<object>:{version,last_seq,sha256,ts}}}`；
        **保留 v1 顶层字段**（object/version/last_seq/sha256/ts）供旧读者，
        且**不改 WAL 段格式**（每个 object 用独立 WAL，manifest 只做汇总）。
        """
        _v = int(row.get("version") or 0)
        _sha = _checksum(row.get("state"))
        _ts = round(time.time(), 3)
        _entry = {"version": _v,
                  "last_seq": int(row.get("seq") or _v),
                  "sha256": _sha, "ts": _ts}
        # 读旧 manifest 合并（v1 → v2 首次迁移：把 v1 单对象塞进 states）
        _old = self._read_json(self._manifest_path) or {}
        _states = dict(_old.get("states") or {})
        if not _states and _old.get("object") and _old.get("version") is not None:
            _states[str(_old["object"])] = {
                "version": int(_old.get("version") or 0),
                "last_seq": int(_old.get("last_seq") or 0),
                "sha256": _old.get("sha256"), "ts": _old.get("ts"),
            }
        _states[self._object] = _entry
        _m = {
            "schema": "state_manifest/2",
            "states": _states,
            "updated_at": _ts,
            # v1 兼容字段（旧读者仍能读到本对象）
            "object": self._object,
            "version": _v,
            "last_seq": _entry["last_seq"],
            "sha256": _sha,
            "ts": _ts,
        }
        os.makedirs(os.path.dirname(self._manifest_path) or ".", exist_ok=True)
        _tmp = f"{self._manifest_path}.tmp.{os.getpid()}"
        try:
            with open(_tmp, "w", encoding="utf-8") as _f:
                json.dump(_m, _f, ensure_ascii=False)
                _f.flush()
                os.fsync(_f.fileno())
            if os.path.isfile(self._manifest_path):
                try:
                    os.replace(self._manifest_path, self._manifest_path + ".bak")
                except OSError as _e:  # noqa: BLE001
                    silent_exc(_e, where="state_committer.manifest.bak", level="debug")
            os.replace(_tmp, self._manifest_path)
            _fsync_dir(os.path.dirname(self._manifest_path) or ".")
        finally:
            try:
                if os.path.isfile(_tmp):
                    os.remove(_tmp)
            except OSError as _e:  # noqa: BLE001
                silent_exc(_e, where="state_committer.manifest.cleanup", level="debug")
        return _m

    def _next_version(self) -> int:
        """下一个版本号 = max(状态文件, WAL 最大) + 1。

        493.52 刀6（D8）：WAL 最大版本只全量扫一次，之后用缓存（提交/回放时更新），
        避免每次 commit 都重扫 WAL（扩 emotion_state 前必须完成）。
        """
        _cv = 0
        try:
            _cv = int(self._read_file().get("version") or 0)
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="state_committer.next_version.file", level="debug")
        _lv = int(self._wal_max_cached or 0)
        if not self._wal_scanned:
            _scan = self._wal_scan()
            _lv = max(_lv, int(_scan["last"].get("version") or 0) if _scan["last"] else 0)
            self._wal_scanned = True
        self._wal_max_cached = max(_lv, int(self._wal_max_cached or 0))
        return max(_cv, _lv) + 1

    # ── 启动对账（刀3 + 493.52 刀3/刀6） ──
    def recover(self) -> dict:
        """启动对账：WAL 回放 / manifest 护栏 / 坏行落盘 / 只读决策。

        顺序（不可换）：
          1. 扫 WAL（三代）并把坏行落 `.bad`；
          2. **manifest 版本护栏**：manifest > 实际 → 只读告警，不重建（D4）；
          3. WAL 领先 → 回放；否则 manifest 缺失/坏 → `.bak` → 重建。
        幂等：状态文件已是最新版则直接跳过（不重复回放）。
        """
        with self._lock:
            _scan = self._wal_scan()
            # 493.52 刀6（D6）：坏行移 `.bad` + dead_letter 摘要
            self._flush_bad_rows(_scan["bad_rows"])
            _last = _scan["last"]
            _cur = self._read_file()
            _cv = int(_cur.get("version") or 0) if _cur else 0
            _lv = int(_last.get("version") or 0) if _last else 0
            _actual_v = max(_cv, _lv)
            _cur_sha = _checksum(_cur.get("state")) if _cur else None
            _mf = self.read_manifest()
            _mf_sha = _mf.get("sha256") if isinstance(_mf, dict) else None
            _mf_v = int(_mf.get("version") or 0) if isinstance(_mf, dict) else 0
            # 493.52 刀3（D4）：manifest 指向的状态比实际更新 → 可能已丢数据。
            #   只读 + 告警，**不重建 manifest**（重建会把「丢数据」掩盖成「已恢复」）。
            if _mf_v > _actual_v:
                silent_exc(RuntimeError(f"manifest v{_mf_v} > 实际 v{_actual_v}"),
                           where="state_committer.recover.manifest_ahead",
                           level="error")
                self._wal_max_cached = max(int(self._wal_max_cached or 0), _actual_v)
                self._wal_scanned = True
                # ★493.53 刀1：自身也置只读闸（RecoveryManager 会对汇总 readonly 再置一次）
                self._readonly = True
                self._readonly_reason = "manifest_ahead_readonly"
                return {"recovered": False, "version": _actual_v,
                        "reason": "manifest_ahead_readonly", "readonly": True,
                        "bad_wal_lines": _scan["bad_lines"],
                        "manifest_ok": False, "manifest_version": _mf_v}
            _manifest_ok = bool(_mf_sha and _cur_sha and _mf_sha == _cur_sha)
            _recovered = False
            _reason = "already_current"
            if _lv > _cv:
                # WAL 领先 → 回放最近一致版本（落状态 + manifest）
                self._write_state(_last)
                self._write_manifest(_last)
                _cur = _last
                _recovered = True
                _reason = "wal_replay"
            elif not _manifest_ok:
                # manifest 缺失/损坏/sha 不匹配 → .bak → 全量重建
                _bak = self._read_json(self._manifest_path + ".bak")
                _bak_sha = _bak.get("sha256") if isinstance(_bak, dict) else None
                if _bak_sha and _cur_sha and _bak_sha == _cur_sha:
                    self._write_manifest({**_cur, "seq": _cur.get("version")})
                    _reason = "manifest_from_bak"
                else:
                    _base = _cur or {"object": self._object, "version": 0, "state": {}}
                    self._write_manifest({**_base, "seq": _base.get("version")})
                    _reason = "manifest_rebuilt"
            if _cur:
                self._loaded = _cur
            self._wal_max_cached = max(int(self._wal_max_cached or 0), _actual_v)
            self._wal_scanned = True
            return {"recovered": _recovered,
                    "version": _actual_v,
                    "reason": _reason,
                    "readonly": False,
                    "bad_wal_lines": _scan["bad_lines"],
                    "manifest_ok": _manifest_ok}

    # ── 写（唯一入口） ──
    def commit(self, state: dict, source: str = "unknown") -> dict:
        """提交一版 life_state。返回 {object, version, state, source, ts, degraded}。

        493.52 刀5（D3）：跨进程锁不可得时**只读拒绝**（version=None + readonly=True），
        不再降级直写 —— 降级直写会让两个进程同时写同一 version（最后写者赢），
        破坏「版本号严格递增、无丢失更新」的契约。
        """
        with self._lock:
            # ★493.53 刀1（E8）：readonly 硬闸——置位后不写 WAL/状态/manifest，
            #   避免旧快照以更高版本抹掉「manifest 领先（可能丢数据）」的证据。
            if self._readonly:
                return {"object": self._object, "version": None, "state": {},
                        "source": str(source or "unknown"),
                        "ts": round(time.time(), 3), "readonly": True,
                        "reason": self._readonly_reason}
            os.makedirs(os.path.dirname(self._path) or ".", exist_ok=True)
            # 锁获取失败 → 只读拒绝；写失败（WAL/状态/manifest IO 错）→ 向上抛，
            # 由调用方决定（不把「写失败」伪装成「锁不可得」）。
            _cm = None
            try:
                _cm = _file_lock(self._path + ".lock")
                _cm.__enter__()
            except Exception as _e:  # noqa: BLE001
                silent_exc(_e, where="state_committer.commit.lock", level="warning")
                return {"object": self._object, "version": None, "state": {},
                        "source": str(source or "unknown"),
                        "ts": round(time.time(), 3), "degraded": True,
                        "readonly": True,
                        "reason": "lock_unavailable_readonly"}
            try:
                return self._commit_locked(state, source, degraded=False)
            finally:
                if _cm is not None:
                    _cm.__exit__(None, None, None)

    def _commit_locked(self, state: dict, source: str, degraded: bool) -> dict:
        _v = self._next_version()
        _payload = {
            "object": self._object,
            "version": _v,
            "state": dict(state or {}),
            "source": str(source or "unknown"),
            "ts": round(time.time(), 3),
        }
        _row = dict(_payload)
        _row["seq"] = _v
        _row["checksum"] = _checksum(_payload["state"])
        # 1) WAL 先行（append + flush + fsync）
        self._wal_append(_row)
        # 2) 应用内存
        self._loaded = _payload
        # 3) 原子写状态文件
        self._write_state(_payload)
        # 4) manifest
        self._write_manifest(_row)
        # 5) 截断/滚动（失败不影响本次提交）
        try:
            self._truncate_wal()
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="state_committer.truncate", level="warning")
        # 493.52 刀6（D8）：提交后更新 WAL 最大版本缓存
        self._wal_max_cached = max(int(self._wal_max_cached or 0), _v)
        self._wal_scanned = True
        _out = dict(_payload)
        if degraded:
            _out["degraded"] = True
        return _out


_COMMITTER = None
_COMMITTER_LOCK = threading.Lock()


def get_state_committer() -> StateCommitter:
    """进程级单例（同进程内所有 life_state 写共用同一写口）。"""
    global _COMMITTER
    with _COMMITTER_LOCK:
        if _COMMITTER is None:
            _COMMITTER = StateCommitter()
        return _COMMITTER


_EMOTION_COMMITTER = None
_EMOTION_LOCK = threading.Lock()


def get_emotion_committer() -> StateCommitter:
    """★493.60 刀5：`emotion_state` 的独立 StateCommitter。

    纪律：
      * **独立 WAL**（`data/state/emotion_state.wal`），不改 life_state 的 WAL 段格式；
      * **共用 v2 manifest**（`data/state/manifest.json` 的 `states.emotion_state`）；
      * 独立状态文件 `data/monitor/emotion_state.json`。
    """
    global _EMOTION_COMMITTER
    with _EMOTION_LOCK:
        if _EMOTION_COMMITTER is None:
            _root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            _EMOTION_COMMITTER = StateCommitter(
                path=os.path.join(_root, "data", "monitor", "emotion_state.json"),
                object_name="emotion_state",
                wal_path=os.path.join(_root, "data", "state", "emotion_state.wal"),
                manifest_path=os.path.join(_root, "data", "state", "manifest.json"))
        return _EMOTION_COMMITTER
