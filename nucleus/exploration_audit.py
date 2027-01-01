# -*- coding: utf-8 -*-
"""
exploration_audit.py —— 探索审计器

版本: v10 PulseNet
设计: 路灯、小林、星轨
日期: 2026年9月11日

职责: 审计框架自主探索行为的安全性与有效性
机制: 函数式模块，包含9个工具函数
定位: 安全治理层
"""

from concurrent.futures import ThreadPoolExecutor
import os
import time
from typing import Any

from config import TIMEOUT_CONFIG
from nucleus._silent_except import silent_exc
from nucleus.truth_foundation import m49482_flag
from nucleus.logger import get_module_logger
from nucleus.probe_types import ProbeIssue

_logger = get_module_logger(__name__)
_M49482_TOOLS = ("compileall", "ruff", "mypy", "bandit")
_M49482_CHANNEL_ERROR: dict = {"tool": "", "rule": "", "llm": ""}

# 严重级别归一映射：三通道可能产出不同大小写/粒度的级别，统一到 high/medium/low
_SEVERITY_ALIASES = {
    "high": "high", "HIGH": "high", "critical": "high", "error": "high",
    "medium": "medium", "MEDIUM": "medium", "warning": "medium",
    "low": "low", "LOW": "low", "info": "low",
}


def register_default_probes() -> None:
    """★P2 探查器注册表：把三条内置通道预注册为默认探查器（幂等，重复注册自动忽略）。

    保持向后兼容——不注册也等价于原三通道；注册后 run_parallel_audit 从注册表驱动，
    允许第三方模块 register 自定义探查器、unregister 默认探查器。
    """
    try:
        from nucleus.probe_registry import get_probe_registry
    except Exception as e:
        silent_exc(e, "exploration_audit.py:42:register_default_probes", level="warning")
        return
    _reg = get_probe_registry()
    _reg.register("tool_channel", "tool", _tool_channel, priority=10, takes_inspector=True)
    _reg.register("rule_channel", "rule", _rule_channel, priority=20, takes_inspector=True)
    _reg.register("llm_channel", "llm", _llm_channel, priority=30, takes_inspector=True)


def _normalize_issue(raw: Any) -> ProbeIssue | None:
    """归一化层（★P1 契约）：把工具/规则两通道产出的 issue 统一映射到 ProbeIssue。

    修复点:
    - 规则通道用 `description` 描述问题，工具通道用 `message`；统一为
      `message`（缺失时回退到 description），避免聚合层读空描述。
    - severity 做别名归一（HIGH→high、warning→medium 等）。
    - line 强制 int（工具通道可能给出 str）。
    """
    if not isinstance(raw, dict):
        return None

    _file = str(raw.get("file", "") or "")
    _type = str(raw.get("type", "") or "unknown")

    # 行号归一：容忍 str / None，统一为 int（非负）
    _line_raw = raw.get("line", 0)
    try:
        _line = max(0, int(_line_raw))
    except (TypeError, ValueError) as _e177:
        silent_exc(_e177, where="nucleus/exploration_audit.py::_normalize_issue.70", level="debug")
        _line = 0

    # severity 归一
    _sev_raw = str(raw.get("severity", "low") or "low")
    _severity = _SEVERITY_ALIASES.get(_sev_raw, _SEVERITY_ALIASES.get(_sev_raw.lower(), "low"))

    # 描述字段统一：message 优先，description 回退，都无则用 suggestion 兜底
    _message = str(raw.get("message", "") or raw.get("description", "") or raw.get("suggestion", "") or "")

    # 用 dict[str, Any] 中间态收集（避免 TypedDict 动态 key 赋值的 literal-required 报错），
    # 最后显式逐字段构造 ProbeIssue 返回（契约强类型化，字段名静态可查）。
    _issue: dict[str, Any] = {
        "file": _file,
        "line": _line,
        "type": _type,
        "severity": _severity,
        "message": _message,
    }

    # 溯源/扩展字段：仅在原始 dict 中存在时透传，保持契约 total=False 语义
    for _src_key in (
        "tool", "organ", "method", "description", "suggestion",
        "lifecycle", "learned_fix_strategy", "confidence",
    ):
        if _src_key in raw and raw[_src_key] not in (None, ""):
            _issue[_src_key] = raw[_src_key]

    # 规则通道无 tool 字段时，补标记以追溯来源（区分于工具通道）
    if "tool" not in _issue and raw.get("description"):
        _issue["tool"] = "rule"

    # 显式构造契约对象，字段缺失/多余由 mypy 静态拦截
    _result: ProbeIssue = {
        "file": _issue["file"],
        "line": _issue["line"],
        "type": _issue["type"],
        "severity": _issue["severity"],
        "message": _issue["message"],
    }
    for _opt_key in (
        "tool", "organ", "method", "description", "suggestion",
        "lifecycle", "learned_fix_strategy", "confidence",
    ):
        if _opt_key in _issue:
            _result[_opt_key] = _issue[_opt_key]  # type: ignore[typeddict-item]

    return _result


def _tool_channel(self_inspector=None) -> list[dict[str, Any]]:
    """通道1：工具初筛（ruff/bandit/mypy/compileall）。"""
    try:
        if self_inspector is not None and hasattr(self_inspector, 'run_tool_checks'):
            return self_inspector.run_tool_checks()
        return []
    except Exception as _e174:
        silent_exc(_e174, where="nucleus/exploration_audit.py::_tool_channel.126", level="debug")
        _M49482_CHANNEL_ERROR["tool"] = f"{type(_e174).__name__}: {_e174}"
        return []


#: ★363刀D2：最近一次子进程扫描的状态（供观测；不写盘）
_M363_RULE_SCAN_LAST: dict = {}


def m363_rule_scan_last() -> dict:
    """★363刀D2：读最近一次规则通道子进程扫描状态（只读拷贝）。"""
    return dict(_M363_RULE_SCAN_LAST)


def _m363_rule_subprocess_on() -> bool:
    """规则通道子进程化开关（`ENABLE_RULE_CHANNEL_SUBPROCESS`，**默认 False**）。

    ★为什么默认关：这是**隔离试点**。规则通道一轮约 10.6min、产出 687 问题，
    在没拿到「子进程 vs 主进程产出一致」的对照结论前，不能让生产主链路改道。
    读不到配置 ⇒ 关（保持既有行为）。
    """
    try:
        import config as _cfg
        return bool(getattr(_cfg, "ENABLE_RULE_CHANNEL_SUBPROCESS", False))
    except Exception as e:
        silent_exc(e, where="exploration_audit::_m363_rule_subprocess_on", level="debug")
        return False


def _m363_rule_channel_subprocess(self_inspector=None, organs: list | None = None,
                                  skip_detectors: list | None = None,
                                  min_severity: str | None = None,
                                  timeout: float | None = None) -> list | None:
    """★363刀D2：规则通道的子进程执行（**返回 None 表示不可用，调用方须回退**）。

    只在开关打开时使用；任何一步失败（超时 / 非零退出 / JSON 不可读 / 结构不符）
    都返回 None ⇒ 主侧回退到进程内 `detect_code_issues()`，保证零回归。
    """
    if not _m363_rule_subprocess_on():
        return None
    import json as _json
    import subprocess as _sp
    import sys as _sys
    import tempfile as _tf
    _t0 = time.time()
    _fd_out = None
    _out_path = ""
    try:
        _worker = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               "tools", "probe_scan_worker.py")
        if not os.path.isfile(_worker):
            _M363_RULE_SCAN_LAST.update({"state": "no_worker", "ts": _t0})
            return None
        _fd_out, _out_path = _tf.mkstemp(prefix="m363_rule_", suffix=".json")
        os.close(_fd_out)
        _fd_out = None
        _cmd = [_sys.executable, _worker,
                "--root", os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                "--out", _out_path,
                "--rules-version", "363.d2.v1"]
        if organs:
            _cmd += ["--organs", _json.dumps(list(organs), ensure_ascii=False)]
        if skip_detectors:
            _cmd += ["--skip-detectors", _json.dumps(list(skip_detectors), ensure_ascii=False)]
        if min_severity:
            _cmd += ["--min-severity", str(min_severity)]
        _sec = float(timeout if timeout is not None else
                     TIMEOUT_CONFIG.get("code_review", 600))
        _r = _sp.run(_cmd, timeout=_sec, capture_output=True, text=True,  # noqa: PLW1510  # 调用方依赖非零退出码做降级判断，补 check=True 会抛异常打断降级
                     encoding="utf-8", errors="replace")
        if _r.returncode != 0:
            _M363_RULE_SCAN_LAST.update(
                {"state": "rc_nonzero", "rc": _r.returncode,
                 "stderr": (_r.stderr or "")[:200], "ts": _t0,
                 "duration": round(time.time() - _t0, 3)})
            _logger.warning("[363D2] 规则通道子进程失败(rc=%s) ⇒ 回退进程内", _r.returncode)
            return None
        with open(_out_path, encoding="utf-8") as _f:
            _doc = _json.load(_f)
        if not isinstance(_doc, dict) or _doc.get("status") != "ok":
            _M363_RULE_SCAN_LAST.update({"state": "bad_payload", "ts": _t0})
            return None
        _issues = _doc.get("issues")
        if not isinstance(_issues, list):
            _M363_RULE_SCAN_LAST.update({"state": "bad_issues", "ts": _t0})
            return None
        _M363_RULE_SCAN_LAST.update({
            "state": "ok", "count": len(_issues), "duration": _doc.get("duration"),
            "pid": _doc.get("pid"), "rules_version": _doc.get("rules_version"),
            "ts": _t0})
        _logger.info("[363D2] 规则通道子进程完成：%d 条 / %.2fs（pid=%s）",
                     len(_issues), float(_doc.get("duration") or 0.0), _doc.get("pid"))
        return _issues
    except Exception as e:
        silent_exc(e, where="exploration_audit::_m363_rule_channel_subprocess",
                   level="warning")
        _M363_RULE_SCAN_LAST.update({"state": "exception",
                                     "err": type(e).__name__, "ts": _t0})
        return None
    finally:
        if _fd_out is not None:
            try:
                os.close(_fd_out)
            except OSError as _ce:
                # ★不得纯 pass：fd 关不掉是句柄泄漏信号，必须留痕
                silent_exc(_ce, where="exploration_audit::D2 close(tmp_fd)",
                           level="warning")
        if _out_path and os.path.exists(_out_path):
            try:
                os.remove(_out_path)
            except OSError as _re:
                # ★不得纯 pass：临时文件残留会污染下一轮扫描的输入目录
                silent_exc(_re, where="exploration_audit::D2 rm(tmp_out)",
                           level="warning")


def _rule_channel(self_inspector=None) -> list[dict[str, Any]]:
    """通道2：工程质量规则检查（self_inspector 12 种检测器）。

    ★363刀D2：开关打开时先走子进程（隔离 GIL）；子进程不可用 ⇒ **回退进程内**，
    返回结构与原实现完全一致（零回归）。
    """
    try:
        _sub = _m363_rule_channel_subprocess(self_inspector)
        if _sub is not None:
            return _sub
        if self_inspector is not None and hasattr(self_inspector, 'detect_code_issues'):
            return self_inspector.detect_code_issues()
        return []
    except Exception as _e174:
        silent_exc(_e174, where="nucleus/exploration_audit.py::_rule_channel.254", level="debug")
        _M49482_CHANNEL_ERROR["rule"] = f"{type(_e174).__name__}: {_e174}"
        return []


def _llm_channel(self_inspector=None) -> dict[str, Any]:
    """通道3：LLM 深度审查（运行时引导的定向审查）。

    P1(2026-09-03)：改为子进程执行，完成后销毁，内存完全释放。
    子进程失败时自动回退到主进程直接调用，保证零回归。
    """
    try:
        from nucleus.reasoning.SafeEvolutionExecutor import SafeEvolutionExecutor
        _executor = SafeEvolutionExecutor()
        # 子进程执行（review模式，超时10分钟）
        _result = _executor.run_in_subprocess(
            issues=[], mode="review", timeout=TIMEOUT_CONFIG['code_review'], max_issues=10
        )
        if _result.get("status") == "success":
            _stats = _result.get("stats", {})
            if isinstance(_stats, dict) and _stats:
                return _stats
        # 子进程失败，回退到主进程直接调用
        return _executor.run_runtime_guided_review(self_inspector)
    except Exception as _e174:
        silent_exc(_e174, where="nucleus/exploration_audit.py::_llm_channel.277", level="debug")
        _M49482_CHANNEL_ERROR["llm"] = f"{type(_e174).__name__}: {_e174}"
        return {"status": "error", "reviewed": 0, "distilled": 0, "report": []}


def _m312_rel_file(file_path, root: str) -> str:
    """★第312批 刀2：落盘前把 `file` 归一为**项目相对路径**（PII 外泄面收口）。

    检测器内部两种口径并存：规则通道给相对路径，工具通道给 `os.path.abspath`。
    312 前置分析实测：一份 70 条的真实 per-item 里 **59 条是完整盘符路径** ⇒
    产物一旦对外，本机目录结构就跟着出去了。

    规则：项目根内 ⇒ 相对路径；根外（临时目录 / 别的盘）⇒ 只留文件名；
    统一 `/` 分隔。**只改落盘表示，不改检测器内部口径**（`dedup_key` 同步用归一值，
    否则同一问题会因「路径写法不同」在去重表里变成两条）。
    """
    _p = str(file_path or "").replace("\\", "/").strip()
    if not _p:
        return ""
    _is_abs = (len(_p) > 1 and _p[1] == ":") or _p.startswith("/")
    if not _is_abs:
        return _p
    try:
        from nucleus.data.path_utils import safe_relpath
        _rel = str(safe_relpath(_p, root)).replace("\\", "/")
    except Exception as e:
        silent_exc(e, where="nucleus.exploration_audit::_m312_rel_file", level="debug")
        _rel = _p
    # safe_relpath 跨盘时**降级为绝对路径** ⇒ 这里再兜一层，绝不让盘符落盘；
    # 越过项目根的 ../ 链同样不收（它暴露的是根的绝对深度，一样是外泄面）。
    if (_rel.startswith("/") or _rel.startswith("..")
            or (len(_rel) > 1 and _rel[1] == ":")):
        return _rel.rsplit("/", 1)[-1]
    return _rel


def _m312_build_items(issues: list, llm_issues: list, root: str) -> list:
    """★第312批 刀2：把逐条明细**建成落盘结构**（纯函数，不写盘）。

    抽出来的唯一目的：让「产物里有没有盘符路径」能在隔离环境里被断言，
    不必往 `data/reports/` 真写一份。
    """
    _items = []
    for _i in list(issues or []) + list(llm_issues or []):
        if not isinstance(_i, dict):
            continue
        _rel_file = _m312_rel_file(_i.get("file", ""), root)
        _items.append({
            "type": _i.get("type", "unknown"),
            "severity": _i.get("severity", "low"),
            "file": _rel_file,
            "line": _i.get("line", 0),
            "method": _i.get("method", ""),
            "desc": str(_i.get("description") or _i.get("message") or "")[:300],
            "dedup_key": "{}:{}:{}".format(
                _rel_file, _i.get("line", 0), _i.get("type", "unknown")),
        })
    return _items


def _m338_version_stamps():
    """★338批刀5-F：留样版本戳（criteria_version / code_version）。

    为何要在**头部**留这两个：`run_*.json` 是 per-item 回算的唯一底稿，
    没版本戳就不知道“这批 item 是哪把尺子量的”——与 A-6（跨 code_version
    禁比）同理。取不到就记 `None`，**不填占位符串也不编造值**。
    """
    _out = {"criteria_version": None, "code_version": None, "source": None}
    try:
        from nucleus.self_awareness.CallGraphAnalyzer import CallGraphAnalyzer

        _out["code_version"] = getattr(CallGraphAnalyzer, "CODE_VERSION", None)
    except Exception as _e:
        silent_exc(_e, where="exploration_audit::_m338_version_stamps code_version", level="debug")
    try:
        # ★铁律156：_DEAD_CODE_CRITERIA_VERSION 是**类属性**，必须按类取；
        #   按模块名 import 会 ImportError ⇒ 退成 unknown ⇒ 门槛永远关。
        from nucleus.self_inspector import SelfInspector

        _out["criteria_version"] = getattr(
            SelfInspector, "_DEAD_CODE_CRITERIA_VERSION", None)
    except Exception as _e:
        silent_exc(_e, where="exploration_audit::_m338_version_stamps criteria_version", level="debug")
    if _out["code_version"] or _out["criteria_version"]:
        _out["source"] = "class_attr"
    return _out


def _m313_has_drive_path(value) -> bool:
    """字符串里是否含 **Windows 盘符路径**（`D:/x` / `D:\\x`，出现在串中任意位置也算）。"""
    _s = str(value or "")
    _n = len(_s)
    for _i in range(_n - 2):
        if _s[_i + 1] == ":" and _s[_i].isalpha() and _s[_i + 2] in ("\\", "/"):
            # 排除 `http://` 这类 scheme（`p:` 前面紧跟字母且再前面是字母时多半是协议名）
            _prev = _s[_i - 1] if _i > 0 else ""
            if _prev.isalpha():
                continue
            return True
    return False


def _m313_scan_drive_paths(obj, where: str = "items") -> list:
    """★第313批 刀3：递归扫描落盘结构里的盘符路径（自检用，纯函数）。"""
    _hits: list = []
    if isinstance(obj, dict):
        for _k, _v in obj.items():
            _hits.extend(_m313_scan_drive_paths(_v, "%s.%s" % (where, _k)))
    elif isinstance(obj, list):
        for _i, _v in enumerate(obj):
            _hits.extend(_m313_scan_drive_paths(_v, "%s[%d]" % (where, _i)))
    elif isinstance(obj, str):
        if _m313_has_drive_path(obj):
            _hits.append({"where": where, "value": obj[:120]})
    return _hits


def _m313_selfcheck_items(items: list, root: str) -> tuple:
    """★第313批 刀3：per-item **落盘前**一次性归一并自检（不写盘，纯函数）。

    312 批只归一了 `file`，但 `dedup_key` 是从**原始** `file` 拼的（含盘符）
    ⇒ 同一份产物里 `file` 相对、`dedup_key` 绝对，混存比统一更危险：
    任何按前缀 / 相对性匹配的下游都会静默漏。这里把两件事**一次做完**：

      ① `file` 再归一一遍（幂等，防上游字段绕过 `_m312_build_items` 的口径）；
      ② `dedup_key` **一律从归一后的 `file` 重建** —— 两者不可能再分叉。

    Returns:
        `(items, leaks)`；`leaks` 是**修后仍残留**的盘符位置（交由调用方告警）。
    """
    for _it in items or []:
        if not isinstance(_it, dict):
            continue
        _fixed = _m312_rel_file(_it.get("file", ""), root)
        _it["file"] = _fixed
        _it["dedup_key"] = "{}:{}:{}".format(
            _fixed, _it.get("line", 0), _it.get("type", "unknown"))
    return items, _m313_scan_drive_paths(items, "items")


def _m303_dump_per_item(issues: list, llm_issues: list,
                        strategy: dict | None = None) -> str:
    """★第303批 刀6：per-item 清单落盘（审查的「出口记录仪」）。

    烛微 302 最重要的发现：801 条**不是一个待修清单，是一台没有出口记录仪的读数**——
    per-item 清单从未落盘 ⇒ 任何一轮的「高 N」事后都无法逐条打开核对，
    只能看到一个聚合数字。本函数把每轮审查的逐条明细写
    `data/reports/code_review/run_<ts>.json`（原子写 + 滚动保留 7 份），
    字段：run_id／生成时间／并行度／每通道超时标记／type·severity·file·line·method·desc·dedup_key。

    Returns: 落盘绝对路径；失败返回空串（绝不阻断审查主流程）。
    """
    try:
        import json as _json
        import os as _os
        import time as _time
        _root = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
        _dir = _os.path.join(_root, "data", "reports", "code_review")
        _os.makedirs(_dir, exist_ok=True)
        _ts = _time.strftime("%Y%m%d_%H%M%S")
        _items = _m312_build_items(issues, llm_issues, _root)
        # ★第313批 刀3：落盘前**一次性**归一 + 自检（含盘符即告警）。
        #   312 只归一 file；dedup_key 仍用原始 file 拼 ⇒ 「file 相对 + dedup_key 绝对」
        #   在同一份产物里混存（实测 82 绝对 / 22 相对，最坏的一条同时占两种写法）。
        #   这里把 file 与 dedup_key 一次对齐，并把「修后仍残留」的盘符位置记进 payload。
        _items, _m313_leaks = _m313_selfcheck_items(_items, _root)
        # ★338批刀5-F：每条 item 显式带 `verdict`。
        #   现存产物里根本没有这个字段（不是 None，是**缺失**），
        #   回算时无法区分“判了且无异常”与“没判”。这里统一写成
        #   `verdict=None` + `verdict_status="UNSET"`，把“没判”变成**显式事实**。
        for _it in _items:
            if isinstance(_it, dict) and "verdict" not in _it:
                _it["verdict"] = None
                _it["verdict_status"] = "UNSET"
        _stamps = _m338_version_stamps()
        _payload = {
            "run_id": _ts,
            # ★338批刀5-F：回算有锚的地基（取不到则 None，不编）
            "criteria_version": _stamps.get("criteria_version"),
            "code_version": _stamps.get("code_version"),
            "version_stamps_source": _stamps.get("source"),
            "generated_at": _time.time(),
            "parallelism": 3,
            "timeout_flags": (strategy or {}).get("timeout_flags", {}),
            "item_count": len(_items),
            "path_selfcheck": {
                "drive_letter_leak": len(_m313_leaks),
                "checked_items": len(_items),
                "sample": [str(_x.get("where", "")) for _x in _m313_leaks[:3]],
            },
            "items": _items,
        }
        if _m313_leaks:
            _logger.warning(
                "[313刀3] per-item 落盘自检：仍有盘符路径 %d 处（示例: %s）",
                len(_m313_leaks),
                "; ".join("%s=%s" % (str(_x.get("where", "")), str(_x.get("value", "")))
                          for _x in _m313_leaks[:3]))
        _path = _os.path.join(_dir, "run_{}.json".format(_ts))
        _tmp = _path + ".tmp"
        with open(_tmp, "w", encoding="utf-8") as _f:
            _json.dump(_payload, _f, ensure_ascii=False, indent=2)
        _os.replace(_tmp, _path)
        try:
            _old_files = sorted(_f for _f in _os.listdir(_dir)
                                if _f.startswith("run_") and _f.endswith(".json"))
            for _old in _old_files[:-7]:
                _os.remove(_os.path.join(_dir, _old))
        except Exception as _e:
            _logger.warning(f"[303刀6] 滚动清理失败（不影响本次落盘）: {type(_e).__name__}: {_e}")
        return _path
    except Exception as e:
        _logger.warning(f"[303刀6] per-item 落盘失败: {type(e).__name__}: {e}")
        return ""


def aggregate_audit_results(tool_issues: list, rule_issues: list,
                            llm_report: dict, strategy: dict | None = None) -> dict[str, Any]:
    """聚合层：按文件+类型+行号去重，分类汇总，输出统一报告。

    ★P1 契约：先对所有 issue 做归一化（`_normalize_issue`），统一字段名后再去重，
    修复工具通道 `message` / 规则通道 `description` 字段不一致导致的描述丢失。

    ★P3-L1：可选 `strategy` 参数（`probe_strategy.compute_strategy()` 的返回值）。
    传入时对命中重点文件/类型的 issue 追加 `strategy_focus=True` 标记，并按
    「重点 + 严重级别」重排序（重点靠前）；传 None 时行为与改造前完全一致（零回归）。
    注意：只做标记 + 排序，绝不裁剪 issue 列表，全量兜底不漏新问题。
    """
    _merged: dict[str, ProbeIssue] = {}
    for _raw_issue in list(tool_issues) + list(rule_issues):
        _issue = _normalize_issue(_raw_issue)
        if _issue is None:
            continue
        _key = f"{_issue.get('file','')}:{_issue.get('line',0)}:{_issue.get('type','unknown')}"
        if _key not in _merged:
            _merged[_key] = _issue
        else:
            # 合并：保留更严重的 severity；同级别时保留有描述信息的那条
            _sev_order = {"high": 3, "medium": 2, "low": 1}
            _old = _merged[_key]
            _old_sev = _sev_order.get(_old.get("severity", "low"), 1)
            _new_sev = _sev_order.get(_issue.get("severity", "low"), 1)
            if _new_sev > _old_sev or _new_sev == _old_sev and _issue.get("message") and not _old.get("message"):
                _merged[_key] = _issue

    _issues = list(_merged.values())
    _severity_counts = {"high": 0, "medium": 0, "low": 0}
    _type_counts: dict[str, int] = {}
    for _i in _issues:
        _sev = _i.get("severity", "low")
        if _sev in _severity_counts:
            _severity_counts[_sev] += 1
        _t = _i.get("type", "unknown")
        _type_counts[_t] = _type_counts.get(_t, 0) + 1

    # ★P3-L1：策略自反馈——对命中重点文件/类型的 issue 标记 + 排序（不裁剪）
    if isinstance(strategy, dict) and (strategy.get("focus_files") or strategy.get("focus_types")):
        _focus_files = set(strategy.get("focus_files") or set())
        _focus_types = set(strategy.get("focus_types") or set())
        for _i in _issues:
            _is_focus = (_i.get("file", "") in _focus_files) or (_i.get("type", "unknown") in _focus_types)
            if _is_focus:
                _i["strategy_focus"] = True
        # 排序：重点靠前（strategy_focus），同组内 severity 高者靠前；稳定排序不改变同等项相对顺序
        _sev_order = {"high": 0, "medium": 1, "low": 2}
        _issues.sort(key=lambda _x: (
            0 if _x.get("strategy_focus") else 1,
            _sev_order.get(_x.get("severity", "low"), 2),
        ))

    _llm_issues = llm_report.get("report", []) if isinstance(llm_report, dict) else []
    # ★第303批 刀6：per-item 落盘（「高 N」从此可逐条打开；失败只告警，不影响聚合结果）
    _m303_dump_per_item(_issues, _llm_issues, strategy)
    return {
        "total_issues": len(_issues),
        "severity_counts": _severity_counts,
        "type_counts": _type_counts,
        "issues": _issues,
        "llm_review": {
            "reviewed": llm_report.get("reviewed", 0) if isinstance(llm_report, dict) else 0,
            "distilled": llm_report.get("distilled", 0) if isinstance(llm_report, dict) else 0,
            "report": _llm_issues,
        },
    }


def _m49482_tool_result(self_inspector, cov_state: dict) -> list:
    """D2 开关开：调用原 _tool_channel 并记录 channel_coverage.tool 状态。"""
    if self_inspector is None or not hasattr(self_inspector, "run_tool_checks"):
        cov_state["tool"] = {
            "status": "skipped", "count": 0, "degraded_tools": [],
            "reason": "no_inspector", "scan_domain": "unknown",
            "ruff_scope": {"domain": "unavailable", "targets_count": 0}}
        return []
    _M49482_CHANNEL_ERROR["tool"] = ""
    try:
        _issues = _tool_channel(self_inspector)
        if not isinstance(_issues, list):
            _issues = []
    except Exception as _e:
        silent_exc(_e, where="exploration_audit._m49482_tool_result", level="debug")
        cov_state["tool"] = {
            "status": "error", "count": 0,
            "degraded_tools": list(_M49482_TOOLS),
            "reason": f"{type(_e).__name__}: {_e}",
            "scan_domain": "fixed",
            "ruff_scope": {"domain": "unavailable", "targets_count": 0}}
        return []
    _meta = getattr(self_inspector, "_m49482_tool_meta", None)
    if not isinstance(_meta, dict):
        _meta = {"state": "ok", "degraded_tools": [], "scan_domain": "unknown",
                 "ruff_scope": {"domain": "unavailable", "targets_count": 0}}
    _deg = list(_meta.get("degraded_tools") or [])
    _err = str(_meta.get("error") or _M49482_CHANNEL_ERROR.get("tool") or "")
    _count = len(_issues)
    if _meta.get("state") == "error" or _err:
        _status, _reason = "error", _err or "error"
    elif all(_t in _deg for _t in _M49482_TOOLS):
        _status, _reason = "degraded", str(_meta.get("reason") or "all_tools_degraded")
    elif _deg:
        _status, _reason = "partial", str(_meta.get("reason") or
                                         ("degraded:" + ",".join(str(x) for x in _deg)))
    elif _count > 0:
        _status, _reason = "ok", ""
    else:
        _status, _reason = "empty", ""
    _rs = _meta.get("ruff_scope")
    if not isinstance(_rs, dict):
        _rs = {"domain": "unavailable", "targets_count": 0}
    cov_state["tool"] = {
        "status": _status, "count": _count, "degraded_tools": _deg,
        "reason": _reason, "scan_domain": str(_meta.get("scan_domain") or "unknown"),
        "ruff_scope": {"domain": str(_rs.get("domain") or "unavailable"),
                       "targets_count": int(_rs.get("targets_count") or 0)}}
    return _issues


def _m49482_rule_result(self_inspector, cov_state: dict) -> list:
    if self_inspector is None or not hasattr(self_inspector, "detect_code_issues"):
        cov_state["rule"] = {"status": "skipped", "count": 0,
                             "reason": "no_inspector"}
        return []
    _M49482_CHANNEL_ERROR["rule"] = ""
    try:
        _issues = _rule_channel(self_inspector)
        if not isinstance(_issues, list):
            _issues = []
    except Exception as _e:
        silent_exc(_e, where="exploration_audit._m49482_rule_result", level="debug")
        cov_state["rule"] = {"status": "error", "count": 0,
                             "reason": f"{type(_e).__name__}: {_e}"}
        return []
    _err = str(_M49482_CHANNEL_ERROR.get("rule") or "")
    if _err:
        cov_state["rule"] = {"status": "error", "count": len(_issues),
                             "reason": _err}
    else:
        cov_state["rule"] = {
            "status": ("ok" if len(_issues) > 0 else "empty"),
            "count": len(_issues), "reason": ""}
    return _issues


def _m49482_llm_result(self_inspector, cov_state: dict) -> dict:
    _M49482_CHANNEL_ERROR["llm"] = ""
    try:
        _rep = _llm_channel(self_inspector)
    except Exception as _e:
        silent_exc(_e, where="exploration_audit._m49482_llm_result", level="debug")
        cov_state["llm"] = {"status": "error", "reviewed": 0, "distilled": 0,
                            "report_count": 0,
                            "reason": f"{type(_e).__name__}: {_e}"}
        return {"status": "error", "reviewed": 0, "distilled": 0, "report": []}
    if not isinstance(_rep, dict):
        cov_state["llm"] = {"status": "error", "reviewed": 0, "distilled": 0,
                            "report_count": 0, "reason": "non_dict_report"}
        return {"status": "error", "reviewed": 0, "distilled": 0, "report": []}
    _reviewed = int(_rep.get("reviewed", 0) or 0)
    _distilled = int(_rep.get("distilled", 0) or 0)
    _rep_list = _rep.get("report")
    _rep_count = len(_rep_list) if isinstance(_rep_list, list) else 0
    _err = str(_M49482_CHANNEL_ERROR.get("llm") or "")
    if str(_rep.get("status") or "") == "error" or _err:
        _status, _reason = "error", (_err or "status_error")
    elif _rep_count > 0 or _reviewed > 0:
        _status, _reason = "ok", ""
    else:
        _status, _reason = "empty", ""
    cov_state["llm"] = {"status": _status, "reviewed": _reviewed,
                        "distilled": _distilled, "report_count": _rep_count,
                        "reason": _reason}
    return _rep


def _m49482_top_coverage_status(tool_st: str, rule_st: str, llm_st: str) -> str:
    if (all(s in ("ok", "empty") for s in (tool_st, rule_st, llm_st))
            and tool_st not in ("partial", "degraded")):
        return "ok"
    if all(s in ("error", "skipped", "degraded") for s in (tool_st, rule_st, llm_st)):
        return "degraded"
    return "partial"


def _m49482_build_coverage(tool_issues, rule_issues, llm_report,
                           cov_state: dict) -> dict:
    _tool = dict(cov_state.get("tool") or {})
    _rule = dict(cov_state.get("rule") or {})
    _llm = dict(cov_state.get("llm") or {})
    _tool.update({"count": len(tool_issues or [])})
    _tool.setdefault("status", "empty")
    _tool.setdefault("degraded_tools", [])
    _tool.setdefault("reason", "")
    _tool.setdefault("scan_domain", "unknown")
    _tool.setdefault("ruff_scope", {"domain": "unavailable", "targets_count": 0})
    _rule.update({"count": len(rule_issues or [])})
    _rule.setdefault("status", "empty")
    _rule.setdefault("reason", "")
    _ll = llm_report if isinstance(llm_report, dict) else {}
    _rl = _ll.get("report")
    _llm_count = len(_rl) if isinstance(_rl, list) else 0
    _llm["report_count"] = _llm_count
    _llm["reviewed"] = int(_ll.get("reviewed", _llm.get("reviewed", 0)) or 0)
    _llm["distilled"] = int(_ll.get("distilled", _llm.get("distilled", 0)) or 0)
    _llm.setdefault("status", "ok" if (_llm_count > 0 or _llm["reviewed"] > 0)
                    else "empty")
    _llm.setdefault("reason", "")
    _cc = {"tool": len(tool_issues or []), "rule": len(rule_issues or []),
           "llm": _llm_count}
    return {"tool": _tool, "rule": _rule, "llm": _llm,
            "channel_counts": _cc,
            "status": _m49482_top_coverage_status(
                str(_tool.get("status") or "empty"),
                str(_rule.get("status") or "empty"),
                str(_llm.get("status") or "empty"))}


def _m49482_registry_coverage(results: list) -> dict:
    _by: dict = {"tool": [], "rule": [], "llm": [], "other": []}
    _channels: list = []
    for _item in (results or []):
        try:
            _name, _channel, _res = _item
        except Exception as _e_item:
            silent_exc(_e_item,
                       where="exploration_audit._m49482_registry_coverage",
                       level="debug")
            continue
        _ch = str(_channel or "other")
        if _ch == "llm":
            _cnt = len((_res.get("report") or [])) if isinstance(_res, dict) else 0
            _by["llm"].append(_res)
        elif isinstance(_res, list):
            _cnt = len(_res)
            if _ch in _by:
                _by[_ch].append(_res)
            else:
                _by["other"].append(_res)
        elif isinstance(_res, dict):
            _cnt = len(_res.get("issues") or [])
            if _ch in _by:
                _by[_ch].append(_res)
            else:
                _by["other"].append(_res)
        else:
            _cnt = 0
        _channels.append({"name": str(_name), "channel": _ch,
                          "status": ("ok" if _cnt > 0 else "empty"),
                          "count": int(_cnt)})
    _tool_count = sum(len(x) for x in _by["tool"] if isinstance(x, list))
    _rule_count = sum(len(x) for x in _by["rule"] if isinstance(x, list))
    _llm_reports = _by["llm"]
    _llm_reported = sum(int(r.get("reviewed", 0) or 0)
                        for r in _llm_reports if isinstance(r, dict))
    _llm_distilled = sum(int(r.get("distilled", 0) or 0)
                         for r in _llm_reports if isinstance(r, dict))
    _llm_count = sum(len(r.get("report") or []) for r in _llm_reports
                     if isinstance(r, dict))
    _tool = {"status": ("ok" if _tool_count > 0 else ("skipped" if not _by["tool"] else "empty")),
             "count": _tool_count, "degraded_tools": [], "reason": "",
             "scan_domain": "unknown",
             "ruff_scope": {"domain": "unavailable", "targets_count": 0}}
    _rule = {"status": ("ok" if _rule_count > 0 else ("skipped" if not _by["rule"] else "empty")),
             "count": _rule_count, "reason": ""}
    _llm = {"status": ("ok" if (_llm_count > 0 or _llm_reported > 0)
                       else ("skipped" if not _llm_reports else "empty")),
            "reviewed": _llm_reported, "distilled": _llm_distilled,
            "report_count": _llm_count, "reason": ""}
    return {"mode": "registry", "tool": _tool, "rule": _rule, "llm": _llm,
            "channel_counts": {"tool": _tool_count, "rule": _rule_count,
                               "llm": _llm_count},
            "channels": _channels,
            "status": _m49482_top_coverage_status(
                _tool["status"], _rule["status"], _llm["status"])}


def format_audit_summary(report: dict, parallelism: int) -> str:
    """并行审查日志摘要：关=逐字旧串；开=旧串+扫描域/ruff范围/通道计数/覆盖。"""
    _rep = report if isinstance(report, dict) else {}
    _sev = _rep.get("severity_counts", {}) or {}
    _base = (
        f"并行审查完成: 共{_rep.get('total_issues', 0)}个问题 "
        f"(高{_sev.get('high', 0)}/中{_sev.get('medium', 0)}/低{_sev.get('low', 0)}) "
        f"并行度={parallelism}"
    )
    if not m49482_flag("M49482_POOL_COUNTS_LEDGER"):
        return _base
    _cov = _rep.get("channel_coverage") or {}
    _tool = _cov.get("tool") if isinstance(_cov.get("tool"), dict) else {}
    _rs = _tool.get("ruff_scope") if isinstance(_tool.get("ruff_scope"), dict) else {}
    _cc = _cov.get("channel_counts") if isinstance(_cov.get("channel_counts"), dict) else {}
    return (
        _base
        + f" 扫描域={_tool.get('scan_domain') or 'unknown'}"
        + f" ruff范围={_rs.get('domain') or 'unavailable'}"
        + f"(targets={int(_rs.get('targets_count') or 0)})"
        + f" 通道计数=tool={int(_cc.get('tool') or 0)}"
        + f"/rule={int(_cc.get('rule') or 0)}/llm={int(_cc.get('llm') or 0)}"
        + f" 覆盖={_cov.get('status') or 'unknown'}"
    )


def _m345_persist_after_audit(report: dict[str, Any], persist: bool | None = None) -> dict[str, Any]:
    """★345刀1/刀2：审查收口后把问题池落盘 + 按 issue_type 三类分流。

    **不改审查结果**：report 原样返回；落盘/分流失败只告警，绝不阻断审查主流程。

    落盘目标 `data/reports/audit/audit_<YYYYMMDD>.json`（池累积态），与既有的
    `data/reports/code_review/run_<ts>.json`（每拍明细）正交，不是两套真值。

    `persist=False` 可显式关闭（隔离测试用）；`None` 时读
    `config.ENABLE_AUDIT_POOL_PERSIST`（默认 True，一键回滚）。
    """
    if not isinstance(report, dict):
        return report
    _on = persist
    if _on is None:
        try:
            import config as _cfg
            _on = bool(getattr(_cfg, "ENABLE_AUDIT_POOL_PERSIST", True))
        except Exception as _ce:
            silent_exc(_ce, "exploration_audit._m345_persist_after_audit 读开关", level="debug")
            _on = True
    if not _on:
        return report
    try:
        from nucleus import audit_problem_pool as _pool
        _issues = report.get("issues")
        if not isinstance(_issues, list):
            return report
        # 刀2：先给每条打 route（三类出口），再落盘（route 随条目一并持久化）
        _bucket = _pool.split_routes([_i for _i in _issues if isinstance(_i, dict)])
        _stats = _pool.persist_pool(report)
        # 刀2：三类出口落成可 grep 的实体（下游实现待烛微345待核2裁定，不预设）
        try:
            _pool_doc = _pool.load_pool()
            if _pool_doc.get("state") == "ok":
                report["problem_pool_routes"] = _pool.export_routes(_pool_doc["entries"])
        except Exception as _re:
            silent_exc(_re, "exploration_audit._m345_persist_after_audit 出口导出", level="warning")
        _logger.info(
            "[345池] 三分流: 补丁池=%d 优化清单=%d 清洗队列=%d | 落盘 state=%s total=%s",
            len(_bucket.get(_pool.ROUTE_PATCH_POOL, [])),
            len(_bucket.get(_pool.ROUTE_OPTIMIZE_LIST, [])),
            len(_bucket.get(_pool.ROUTE_CLEANUP_QUEUE, [])),
            _stats.get("state", "?"), _stats.get("total", "-"))
        report["problem_pool"] = {
            "state": _stats.get("state"),
            "path": os.path.basename(str(_stats.get("path", "") or "")),
            "total": _stats.get("total"),
            "added": _stats.get("added"),
            "updated": _stats.get("updated"),
            "pruned": _stats.get("pruned"),
            "routes": {
                _pool.ROUTE_PATCH_POOL: len(_bucket.get(_pool.ROUTE_PATCH_POOL, [])),
                _pool.ROUTE_OPTIMIZE_LIST: len(_bucket.get(_pool.ROUTE_OPTIMIZE_LIST, [])),
                _pool.ROUTE_CLEANUP_QUEUE: len(_bucket.get(_pool.ROUTE_CLEANUP_QUEUE, [])),
            },
        }
        if m49482_flag("M49482_POOL_EVIDENCE_HASH"):
            report["problem_pool"]["evidence_coverage"] = _stats.get(
                "evidence_coverage")
        if m49482_flag("M49482_POOL_COUNTS_LEDGER"):
            report["problem_pool"]["counts_ledger"] = _stats.get("counts_ledger")
    except Exception as _e:
        silent_exc(_e, "exploration_audit._m345_persist_after_audit 落盘/分流", level="warning")
    return report


def run_parallel_audit(self_inspector=None, strategy: dict | None = None,
                       persist: bool | None = None) -> dict[str, Any]:
    """探查编排（★P1: 并行调度 + 回灌链；★P2: 注册表驱动动态探查器）。

    优先从探查器注册表取启用的探查器执行；若注册表不可用或未注册任何探查器，
    回退到内置三通道（工具初筛/规则检查/LLM 深度审查），保证审查能力不中断。

    ★P3-L1: 可选 `strategy` 参数（`probe_strategy.compute_strategy()` 返回值），
    传入后聚合层对命中重点的 issue 标记 + 排序；传 None 时零回归。
    """
    # ★P2: 注册表驱动
    _m49482_cov_on = m49482_flag("M49482_POOL_COUNTS_LEDGER")
    try:
        from nucleus.probe_registry import get_probe_registry
        _reg = get_probe_registry()
        _probes = _reg.list_probes()
        if _probes:
            # 有注册的探查器：并行执行（复用全局并行调度器，失败降级本地线程池）
            _results = _reg.run_all(self_inspector)
            _reg_report = _aggregate_registry_results(_results, strategy)
            if _m49482_cov_on:
                _reg_report["channel_coverage"] = _m49482_registry_coverage(_results)
            return _m345_persist_after_audit(_reg_report, persist)
    except Exception as e:
        _logger.warning(f"异常已忽略（需关注）: {type(e).__name__}: {e}")

    # 回退：内置三通道并行审查
    _cov_state = {"tool": None, "rule": None, "llm": None} if _m49482_cov_on else None
    if _m49482_cov_on:
        _t_call = (lambda: _m49482_tool_result(self_inspector, _cov_state))
        _r_call = (lambda: _m49482_rule_result(self_inspector, _cov_state))
        _l_call = (lambda: _m49482_llm_result(self_inspector, _cov_state))
    else:
        _t_call = (lambda: _tool_channel(self_inspector))
        _r_call = (lambda: _rule_channel(self_inspector))
        _l_call = (lambda: _llm_channel(self_inspector))
    try:
        from nucleus.parallel_scheduler import get_parallel_scheduler
        _tasks = [_t_call, _r_call, _l_call]
        _tool_issues, _rule_issues, _llm_report = get_parallel_scheduler().submit_parallel(_tasks)
    except Exception as _e174:
        silent_exc(_e174, where="nucleus/exploration_audit.py::run_parallel_audit.656", level="debug")
        # 降级：调度器不可用时退回本地线程池，保证审查能力不中断
        with ThreadPoolExecutor(max_workers=3, thread_name_prefix="audit") as _pool:
            _f_tool = _pool.submit(_t_call)
            _f_rule = _pool.submit(_r_call)
            _f_llm = _pool.submit(_l_call)
            _tool_issues = _f_tool.result()
            _rule_issues = _f_rule.result()
            _llm_report = _f_llm.result()

    _rep = aggregate_audit_results(_tool_issues, _rule_issues, _llm_report, strategy)
    if _m49482_cov_on:
        _rep["channel_coverage"] = _m49482_build_coverage(
            _tool_issues, _rule_issues, _llm_report, _cov_state)
    return _m345_persist_after_audit(_rep, persist)


def _aggregate_registry_results(results: list[tuple[str, str, Any]],
                                strategy: dict | None = None) -> dict[str, Any]:
    """★P2: 把注册表执行结果归并到统一报告（区分 issue 列表通道与 llm 报告通道）。"""
    _issue_lists: list[list] = []
    _llm_reports: list[dict] = []
    for _name, _channel, _result in results:
        if _channel == "llm":
            if isinstance(_result, dict):
                _llm_reports.append(_result)
        elif isinstance(_result, list):
            _issue_lists.append(_result)
        elif isinstance(_result, dict):
            # 兼容：部分自定义探查器直接返回 dict 报告
            _issue_lists.append(_result.get("issues", []))
    _all_issues: list = []
    for _lst in _issue_lists:
        _all_issues.extend(_lst)
    # 复用聚合层：规则通道字段已由 aggregate 内的 _normalize_issue 归一
    _merged_report = aggregate_audit_results(_all_issues, [], {"report": []}, strategy)
    # 合并 llm 报告
    _llm_merged: dict[str, Any] = {"reviewed": 0, "distilled": 0, "report": []}
    for _rep in _llm_reports:
        _llm_merged["reviewed"] += int(_rep.get("reviewed", 0) or 0)
        _llm_merged["distilled"] += int(_rep.get("distilled", 0) or 0)
        _llm_merged["report"].extend(_rep.get("report", []) or [])
    _merged_report["llm_review"] = _llm_merged
    return _merged_report


def record_audit_findings_to_hub(report: dict[str, Any], max_entries: int = 15) -> int:
    """★P1: 将三通道审查结果回流到终身学习枢纽，闭合 exploration → learning 链路。

    仅回流高/中危样本（上限 max_entries），避免冲刷枢纽；回流条目随其他对比事件一并
    参与蒸馏，最终经已注册的 applier 回灌到 QICA（与 SafeEvolutionExecutor 共用回灌通道）。
    """
    if not isinstance(report, dict):
        return 0
    try:
        from nucleus.mnemosyne.verification_learning_hub import (
            get_verification_learning_hub,
        )
    except Exception as e:
        silent_exc(e, where="nucleus.exploration_audit::record_audit_findings_to_hub L316", level="debug")
        return 0
    _hub = get_verification_learning_hub()
    _issues = report.get("issues", []) or []
    if not isinstance(_issues, list):
        _issues = []
    _sev_rank = {"high": 0, "medium": 1, "low": 2}
    _issues = sorted(_issues, key=lambda i: _sev_rank.get(i.get("severity", "low"), 2))
    _recorded = 0
    for _issue in _issues[:max(0, int(max_entries))]:
        if not isinstance(_issue, dict):
            continue
        _sev = _issue.get("severity", "low")
        _conf = {"high": 0.9, "medium": 0.7, "low": 0.5}.get(_sev, 0.5)
        _summary = f"{_issue.get('file', '')}:{_issue.get('line', 0)}:{_issue.get('type', 'unknown')}"
        _message = str(_issue.get("message", ""))[:300]
        _issue_type = str(_issue.get("type", "unknown"))
        _fix_hint = _issue.get("fix", "") or _issue.get("suggestion", "") or _message[:200]
        try:
            _hub.record(
                organ="code_learner",
                task_type="exploration_audit",
                input_summary=_summary,
                local_result={"severity": _sev, "message": _message, "issue_type": _issue_type},
                confidence=_conf,
                relevance_score=0.7,
                needs_verification=True,
                verification_result={
                    "llm_suggestion": f"修复{_issue_type}问题: {_fix_hint}",
                    "issue_type": _issue_type,
                    "severity": _sev,
                    "file": _issue.get("file", ""),
                    "line": _issue.get("line", 0),
                },
                api_better=True,
                    lesson=_message,
                    origin="code_review",
            )
            _recorded += 1
        except Exception as e:
            silent_exc(e, where="nucleus.exploration_audit::record_audit_findings_to_hub L354", level="debug")
    return _recorded
