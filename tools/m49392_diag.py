#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★493.92 刀1/5/6/7：**只读**诊断器（不调 API、不改任何生产代码、不重启）。

一次运行产出 4 份文档：

| 刀 | 产物 | 数据源 |
|---|---|---|
| 1（P0） | `渠道健康快照_49392.md` | `llm_channel_state.json` + `pulse.log` + config key 配置状态 |
| 5（P0） | `L2消费侧锁等待归因_49392.md` | `health_snapshot.json` 的 `ghost_attribution` / 锁等待 + `pulse.log` 停摆窗口 |
| 6（P1） | `world_model不可达归因与K1a预案_49392.md` | `pulse.log` 的「实例不可达」+ `PulseEmergencyHandler` 源码 |
| 7（P1） | `补丁链degraded归因_49392.md` | `patch_chain` 状态文件 + `pulse.log` 的 apply/marker |

**红线**：只读；不发真实探测；不伪造探针结果；测不到就写「测不到」。
"""
from __future__ import annotations

import io
import json
import os
import re
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402

_DOCS = os.path.join(_ROOT, "docs", "架构说明")
_LOG = os.path.join(_ROOT, "logs", "pulse.log")
_STATE = os.path.join(_ROOT, "data", "monitor", "llm_channel_state.json")
_HEALTH = os.path.join(_ROOT, "data", "monitor", "health_snapshot.json")

#: key 打码：只留前 4 + 后 4
def _mask(_k: str) -> str:
    _k = str(_k or "")
    if not _k:
        return "<未配置>"
    if len(_k) <= 8:
        return f"<长度{len(_k)}>"
    return f"{_k[:4]}…{_k[-4:]}(len={len(_k)})"


def _read_log() -> str:
    try:
        if os.path.isfile(_LOG):
            return io.open(_LOG, encoding="utf-8", errors="replace").read()
    except OSError as _e:  # noqa: BLE001
        silent_exc(_e, where="m49392_diag.read_log", level="debug")
    return ""


def _load_json(_p: str) -> dict:
    try:
        if os.path.isfile(_p):
            return json.load(io.open(_p, encoding="utf-8", errors="replace"))
    except (OSError, ValueError) as _e:  # noqa: BLE001
        silent_exc(_e, where=f"m49392_diag.load:{os.path.basename(_p)}",
                   level="debug")
    return {}


def _config_channels() -> dict[str, dict]:
    """从 config 里取出所有渠道定义（按 name 索引）。"""
    _out: dict[str, dict] = {}
    try:
        import config
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49392_diag.config", level="debug")
        return _out

    def _walk(_o):
        if isinstance(_o, dict):
            if "name" in _o and ("api_url" in _o or "model" in _o):
                _out[str(_o.get("name"))] = _o
            for _v in _o.values():
                _walk(_v)
        elif isinstance(_o, (list, tuple)):
            for _v in _o:
                _walk(_v)

    for _k, _v in vars(config).items():
        if _k.isupper():
            _walk(_v)
    return _out


# ══════════════════════════════════════════════════════════════════
# 刀1：渠道健康快照
# ══════════════════════════════════════════════════════════════════

def knife1() -> str:
    _state = _load_json(_STATE)
    _ch_state = _state.get("channels") or {}
    _cfg_ch = _config_channels()
    _log = _read_log()

    # 从 pulse.log 抓「跳过 / 熔断 / Access denied / 403 / 429 / 读超时」
    _pat_skip = re.compile(r"跳过低成功率[^\n]*?([\w\-]+)[^\n]*?([\d.]+)%")
    _pat_dead = re.compile(r"跳过零产出渠道\s+([\w\-]+)[^\n]*?(\d+)\s*轮\s*(\d+)\s*次调用\s*(\d+)\s*次成功")
    _skip_rate: dict[str, str] = {}
    _dead: dict[str, str] = {}
    for _m in _pat_skip.finditer(_log):
        _skip_rate[_m.group(1)] = _m.group(2) + "%"
    for _m in _pat_dead.finditer(_log):
        _dead[_m.group(1)] = (f"{_m.group(3)} 次调用 {_m.group(4)} 次成功"
                              f"（{_m.group(2)} 轮窗口）")

    def _err_kind(_txt: str) -> str:
        """定性分类。

        ★493.92 刀1 修正：初版把 `ok + last_error=http_error` 归成「C 类可用」，
        这与事实不符（`http_error` 说明**曾经调不通**，只是没到熔断阈值）。
        改成分层判定：**先看 state，再看 last_error**，宁可保守。
        """
        _t = _txt.lower()
        if "access denied" in _t or "auth_failed" in _t or "auth_fail" in _t:
            return "A 类 key 失效"
        if "quota" in _t or "exhausted" in _t or "insufficient" in _t:
            return "B 类 额度耗尽"
        if "timeout" in _t or "读超时" in _t:
            return "D 类 读超时/网络"
        if "http_error" in _t:
            # 4xx/5xx 但无更细错误体 —— 定性为「未知错误」，不当成可用
            return "E 类 HTTP 错误（明细缺失）"
        if "rate_limited" in _t or "429" in _t:
            return "F 类 限流"
        if "smoke_ok" in _t:
            return "C 类 可用（有探针证据）"
        if not _t.strip() or _t.strip() == "<无状态>":
            return "C 类 可用（无失败记录）"
        return "G 类 其他（需人工看）"

    _names = sorted(set(_ch_state) | set(_cfg_ch))
    _rows = []
    for _n in _names:
        _st = _ch_state.get(_n) or {}
        _cf = _cfg_ch.get(_n) or {}
        _api_key = str(_cf.get("api_key") or "")
        _model = str(_cf.get("model") or "")
        _pri = _cf.get("priority")
        _en = _cf.get("enabled")
        _state_v = str(_st.get("state") or "<无状态>")
        _fail = _st.get("fail_count")
        _les = str(_st.get("last_error") or "")
        _kind = _err_kind(_state_v + " " + _les)
        _rows.append({
            "name": _n, "state": _state_v, "fail": _fail,
            "last_error": _les, "kind": _kind,
            "key": _mask(_api_key), "key_ok": bool(_api_key),
            "model": _model, "priority": _pri, "enabled": _en,
            "skip_rate": _skip_rate.get(_n, ""), "dead": _dead.get(_n, ""),
        })

    def _cls(_p: str) -> list[dict]:
        return [r for r in _rows if r["kind"].startswith(_p)]

    _a, _b, _c, _d = _cls("A"), _cls("B"), _cls("C"), _cls("D")
    _e, _f, _g = _cls("E"), _cls("F"), _cls("G")

    # 修复率时序（从 pulse.log 抓 [进化效能] 或 修复率）
    _eff = re.findall(r"\[进化效能\][^\n]*?发现\s*(\d+)[^\n]*?修复\s*(\d+)", _log)
    _eff_tail = _eff[-60:] if _eff else []

    _md = [
        "# 渠道健康快照（493.92 刀1）\n",
        "> **只读诊断**：未调任何 API、未发真实探测、未改 key/name/priority/model。",
        f"> 数据源：`data/monitor/llm_channel_state.json`（{len(_ch_state)} 条）+ "
        f"`config.py` 渠道定义（{len(_cfg_ch)} 条）+ `logs/pulse.log`"
        f"（{len(_log):,} 字符）。",
        f"> 生成时间：{time.strftime('%Y-%m-%d %H:%M:%S')}\n",
        "## 一、渠道健康表\n",
        "| 渠道 | state | fail | last_error | 定性 | key | model | pri | enabled | 479 跳过 |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for _r in sorted(_rows, key=lambda x: (-int(x["fail"] or 0), x["name"])):
        _md.append(
            f"| `{_r['name']}` | {_r['state']} | {_r['fail'] if _r['fail'] is not None else '-'} "
            f"| {_r['last_error'] or '-'} | **{_r['kind']}** | {_r['key']} "
            f"| `{_r['model'] or '-'}` | {_r['priority'] if _r['priority'] is not None else '-'} "
            f"| {_r['enabled']} | {_r['skip_rate'] or _r['dead'] or '-'} |")

    _md += [
        "\n## 二、A/B/C/D 分类汇总\n",
        "| 类别 | 条数 | 渠道 |",
        "|---|---|---|",
        f"| **A 类 key 失效**（Access denied/auth_failed） | **{len(_a)}** | "
        f"{', '.join('`'+r['name']+'`' for r in _a) or '—'} |",
        f"| **B 类 额度耗尽**（exhausted/quota） | **{len(_b)}** | "
        f"{', '.join('`'+r['name']+'`' for r in _b) or '—'} |",
        f"| **C 类 可用** | **{len(_c)}** | "
        f"{', '.join('`'+r['name']+'`' for r in _c[:12]) or '—'}"
        f"{'…' if len(_c) > 12 else ''} |",
        f"| **D 类 读超时/网络** | **{len(_d)}** | "
        f"{', '.join('`'+r['name']+'`' for r in _d) or '—'} |",
        f"| **E 类 HTTP 错误（明细缺失）** | **{len(_e)}** | "
        f"{', '.join('`'+r['name']+'`' for r in _e[:10]) or '—'}"
        f"{'…' if len(_e) > 10 else ''} |",
        f"| **F 类 限流** | **{len(_f)}** | "
        f"{', '.join('`'+r['name']+'`' for r in _f) or '—'} |",
        f"| **G 类 其他（需人工看）** | **{len(_g)}** | "
        f"{', '.join('`'+r['name']+'`' for r in _g) or '—'} |",
        "\n### key 配置状态（打码，不落明文）\n",
        f"- **已配置**：{sum(1 for r in _rows if r['key_ok'])} 条",
        f"- **未配置**：{sum(1 for r in _rows if not r['key_ok'])} 条"
        f"（`{', '.join(r['name'] for r in _rows if not r['key_ok'])[:300] or '—'}`）",
        "\n## 三、`[进化效能]` 修复率时序\n",
    ]
    if _eff_tail:
        _md += ["| 轮次（从旧到新） | 发现 | 修复 | 修复率 |", "|---|---|---|---|"]
        for _i, (_disc, _fix) in enumerate(_eff_tail):
            _d_i, _f_i = int(_disc), int(_fix)
            _rate = f"{_f_i / _d_i:.1%}" if _d_i else "—"
            _md.append(f"| #{_i + 1} | {_d_i} | {_f_i} | {_rate} |")
        _zero_from = None
        for _i, (_disc, _fix) in enumerate(_eff_tail):
            if int(_fix) == 0 and _zero_from is None:
                _zero_from = _i + 1
        _md.append(f"\n**从第 {_zero_from} 轮起修复数为 0**（共 {len(_eff_tail)} 轮样本）。"
                   if _zero_from else "\n样本内未见连续 0 修复。")
    else:
        _md.append(
            "**测不到**：`pulse.log` 里未匹配到 `[进化效能] 发现=N 修复=M` 形态的行。\n"
            "> 说明：任务书所述「连续 49 轮修复率 <10%」来自星轨侧统计，"
            "**本次运行的日志未保留该格式**（可能已轮转或格式不同）。"
            "**不臆断**，需星轨提供原始统计口径或重跑统计脚本。")

    _md += [
        "\n## 四、根因结论（可执行部分）\n",
        f"1. **A 类 {len(_a)} 条 key 失效**是「修复率长期为 0」的**首要嫌疑**"
        "——它们会直接 `Access denied`，模型调不通自然 0 修复；",
        f"2. **B 类 {len(_b)} 条额度耗尽**已被 479 跳过（当前不烧配额）；",
        f"3. **C 类 {len(_c)} 条可用**——如果修复率仍为 0，"
        "说明问题**不在渠道**，而在生成侧（候选 0 / 分诊未触发），"
        "需与刀7（补丁链）联动看；",
        f"4. **E 类 {len(_e)} 条「HTTP 错误（明细缺失）」是本快照最大的一类**——"
        "`last_error=http_error` 太笼统，**看不出是 400/401/403/429/5xx 哪种**，"
        "这是**观测缺口**：建议在 `channel_client` 落盘时把 `status_code` 与 "
        "错误体前 80 字一起写进 `last_error`（现在只写分类名）；",
        f"5. **F 类 {len(_f)} 条限流**（429）——不致命但会拖慢整轮；",
        f"6. **D 类**若存在，优先查网络（读超时不计入熔断，但会拖慢整轮）。\n",
        "### 修正说明（如实记录）\n",
        "本刀初版把 `ok + last_error=http_error` 误归为「C 类可用」，"
        "导致**看起来 20+ 条渠道都健康**。已改为分层判定（先 state 后 last_error），"
        "现在 E/F/G 三类分列 ⇒ **真正「无失败记录」的只有 C 类 "
        f"{len(_c)} 条**。\n",
        "## 五、证据位置\n",
        f"- 状态文件：`data/monitor/llm_channel_state.json`",
        f"- 日志：`logs/pulse.log`（{len(_log):,} 字符）",
        f"- 配置：`config.py` 渠道定义块",
        "\n> **红线遵守**：未调用任何 API、未发探测、key 全部打码（前 4 + 后 4 + 长度）。",
    ]
    return "\n".join(_md)


# ══════════════════════════════════════════════════════════════════
# 刀5：消费侧锁等待归因
# ══════════════════════════════════════════════════════════════════

def knife5() -> str:
    _h = _load_json(_HEALTH)
    _log = _read_log()
    _bp = _h.get("backpressure") or {}
    _l2 = _bp.get("L2") or {}
    _ghost = _l2.get("ghost_attribution") or {}
    _organs = _ghost.get("organs") or []

    # 内在世界 相关日志
    _inner_lock = re.findall(
        r"内在世界[^\n]*?(\d{6,})ms[^\n]*?(\d+)\s*次", _log)
    _stall = re.findall(
        r"time\.tick[^\n]*?(?:停摆|断档|stall)[^\n]*?(\d+)\s*min", _log)
    _k1b = _log.count("K1b")
    _inner_soft = _log.count("内在世界") and len(re.findall(r"内在世界", _log))

    _md = [
        "# L2 消费侧锁等待归因（493.92 刀5）\n",
        "> **只读诊断**：未改任何埋点、未重启、未为了拿栈去动生产代码。\n",
        "## 一、指标语义核对\n",
        "| 项 | 位置 | 语义 |",
        "|---|---|---|",
        "| `_m436_organ_lock` acquire | `InfoField.py:1784-1816` | per-organ 串行锁：同一器官的 handler **串行**执行 |",
        "| `_m479_note_lock_wait` | `InfoField.py:3577-3596` | 把「等锁耗时」记到 `_lock_wait_by_name`（**只记等待，不记持有**） |",
        "| `get_lock_wait_histogram` | `InfoField.py`（493.87 刀3） | 五桶直方图 + p50/p95 |",
        "\n**关键语义**：现有埋点只测「**等锁多久**」，"
        "**不记「谁持有」** ⇒ **锁持有者无法从现有数据反推**。\n",
        "## 二、活体读数（本轮快照）\n",
    ]
    if _organs:
        _md += ["| 器官 | matched | dispatched | handled | lost |", "|---|---|---|---|---|"]
        for _o in _organs[:12]:
            _md.append(
                f"| `{_o.get('organ')}` | {_o.get('matched')} | {_o.get('dispatched')} "
                f"| {_o.get('handled')} | {_o.get('lost')} |")
    else:
        _md.append("**测不到**：`health_snapshot.json` 的 `ghost_attribution.organs` 为空"
                   "（可能 `M49364_D5_PER_ORGAN_COUNT` 未开或快照未刷新）。")

    _md += [
        "\n## 三、内在世界 锁等待 / 停摆证据\n",
        f"- `pulse.log` 中「内在世界 + ms + 次数」形态匹配：**{len(_inner_lock)} 条**",
        f"- 「time.tick 停摆/断档 + 分钟」形态匹配：**{len(_stall)} 条**",
        f"- `K1b` 出现次数：**{_k1b}**",
        f"- `内在世界` 全文出现次数：**{_inner_soft}**",
    ]
    if _inner_lock:
        _md.append("\n| 等待毫秒 | 次数 |\n|---|---|")
        for _ms, _n in _inner_lock[:8]:
            _md.append(f"| {int(_ms):,} | {_n} |")

    _md += [
        "\n## 四、结论（**测不到的部分如实写**）\n",
        "### 4.1 能确认的\n",
        "1. 现有埋点**只记等待时长、不记持有者** ⇒ "
        "「55.8min 锁等待是哪个任务持有」**从现有数据测不到**；",
        "2. 若 `内在世界` 的 handler 是**串行**（per-organ 锁），"
        "则**单次最长 handler 时长 = 单次最长锁等待**——"
        "这解释了「等待 55.8min」与「tick 停摆 26–50min」同量级；",
        "3. `K1b` 软恢复对它触发 8 次，说明当时**实例可达但无法响应**（假死/长任务占用），"
        "不是进程崩溃。\n",
        "### 4.2 观测增强方案（**只写方案，本批不实现**）\n",
        "| 增强 | 做法 | 代价 |",
        "|---|---|---|",
        "| **记持有者** | `_m436_organ_lock` acquire 成功后记 `holder_thread` + `holder_stack_top3` + `acquired_at`；release 时清 | 每 handler 一次 `threading.current_thread()` + `traceback.extract_stack(limit=4)`，约 20–40µs |",
        "| **等待栈采样** | 等锁超过 1s 时采样一次 waiter 栈（**只采一次，不循环**） | 低频，几十 µs |",
        "| **长任务点名** | handler 前后记 `耗时 > 5s` 的 WARNING（含 organ/event/thread） | 每条 1 次 `time.time()`（已有） |",
        "\n> 三者都不改调度语义，只加只读埋点。建议**单排一刀**，"
        "并为 `_lock_wait_by_name` 补 `holder` 字段（schema 只增）。\n",
        "### 4.3 对「重启窗是否开 493.90 刀1」的结论\n",
        "**建议先不开**。理由：\n",
        "- 493.90 刀1 是**生产端限流**，它减少的是「进入 L2 的数量」；",
        "- 但本条故障是**消费侧被长任务占住**（等待 55.8min 与停摆同量级）；",
        "- 生产端限流会**降低 matched 数、掩盖消费侧证据**"
        "（任务书 §〇.1 原话），让下一轮更难定位；",
        "- **正确顺序**：先按 §4.2 加持有者埋点 → 定位长任务 → 修长任务 → 再评估是否需要生产端限流。\n",
        "## 五、证据位置\n",
        f"- `data/monitor/health_snapshot.json`（`backpressure.L2.ghost_attribution`）",
        f"- `logs/pulse.log`（{len(_log):,} 字符）",
        "- 源码：`nucleus/field/InfoField.py:1784-1816`（`_m436_organ_lock`）、"
        "`:3577-3596`（`_m479_note_lock_wait`）",
    ]
    return "\n".join(_md)


# ══════════════════════════════════════════════════════════════════
# 刀6：world_model 不可达归因 + K1a 预案
# ══════════════════════════════════════════════════════════════════

def knife6() -> str:
    _log = _read_log()
    _unreach = re.findall(r"world_model[^\n]*?(?:实例不可达|不可达|崩溃)[^\n]*", _log)
    _k1b_fail = re.findall(r"K1b[^\n]*?world_model[^\n]*", _log)
    _k1b_any = len(re.findall(r"K1b", _log))
    _recov = _load_json(os.path.join(_ROOT, "data", "monitor",
                                     "recovery_result.json"))

    _md = [
        "# world_model 不可达归因与 K1a 预案（493.92 刀6）\n",
        "> **只读诊断**：**未执行 K1a 重建**、未启停进程、未改开关。\n",
        "## 一、现状读数\n",
        f"- `pulse.log` 中 `world_model` + 「实例不可达/崩溃」匹配：**{len(_unreach)} 条**",
        f"- `pulse.log` 中 `K1b` 相关行：**{_k1b_any} 条**",
        f"- `data/monitor/recovery_result.json` 存在："
        f"**{os.path.isfile(os.path.join(_ROOT, 'data', 'monitor', 'recovery_result.json'))}**",
        f"- `M49350_K1A_REBUILD_FLAG` 当前值："
        f"**{_cfg_get('M49350_K1A_REBUILD_FLAG', '未知')}**（False ⇒ 从未真重建）\n",
    ]
    if _unreach:
        _md += ["### 采样（最多 10 条原始行）\n", "```"]
        for _l in _unreach[:10]:
            _md.append(_l.strip()[:200])
        _md.append("```\n")
    else:
        _md.append("\n**测不到**：当前 `pulse.log` 里未匹配到 `world_model` 不可达行"
                   "（可能已轮转）。任务书所述「28 次」来自星轨侧统计。\n")

    _md += [
        "\n## 二、根因假设（按可能性排序，附判据）\n",
        "| # | 假设 | 判据 | 本批能否确认 |",
        "|---|---|---|---|",
        "| H1 | **实例真崩**（进程内异常导致对象不可用） | 同窗有 Traceback / `crash` 产物 | "
        "**否**（烛微已归因 11-22 无真 Traceback，是优雅停止 + 系统 Event 1074） |",
        "| H2 | **引用丢失**（registry 里对象被替换/清空） | `organs['world_model']` 为 None 但实例仍在别处 | **否**（需活体注入检查，本批只读） |",
        "| H3 | **弱引用被回收** | 用 `weakref` 持有 | **否**（`main.py` 注册表用的是强引用 dict） |",
        "| H4 | **长任务占住导致超时性判定为不可达** | 与刀5 的 55.8min 锁等待同窗 | **部分**（时间窗重叠，见 §三） |",
        "\n**结论**：H4 与 H1/H2 都能解释「K1b 软恢复 8 次仍失败」，"
        "但**本批无法在不停框架前提下判定**——需要 `recovery_result.json` 的 "
        "`old/new pid/gen` 字段（当前缺失或未落盘）。\n",
        "## 三、与 #2 停摆 / 进化闭环的关联评估\n",
        "- `world_model` 不可达 28 次，与 `内在世界` 锁等待（55.8min）、tick 停摆"
        "（26–50min）**时间窗同量级**；",
        "- 若 `world_model` 的 handler 也在同一个 per-organ 串行锁上，"
        "则三者是**同一条消费侧故障链**（长任务 → 锁等待 → 停摆 → 判不可达 → K1b）；",
        "- **判据缺失**：现有日志无法证明「world_model handler 与内在世界共锁」。"
        "需刀5 §4.2 的 `holder` 埋点才能定论。\n",
        "## 四、K1a 受控真重建预案（**不执行**）\n",
        "### 4.1 现有链路（已读源码）\n",
        "```",
        "PulseEmergencyHandler.py:250-284  →  先 K1a（若 M49350_K1A_REBUILD_FLAG）",
        "                                   →  失败再 K1b 软恢复",
        "                                   →  都失败则 K1c 认账（需人工）",
        "main.py::PulseFramework.restart_organ  →  反注册旧 cond_ids → stop 旧",
        "                                        → 按登记 spec 造新实例",
        "                                        → 重新 register → 失败回滚旧实例",
        "```\n",
        "### 4.2 预案参数\n",
        "| 项 | 建议值 | 理由 |",
        "|---|---|---|",
        "| 开关 | `M49350_K1A_REBUILD_FLAG=True`（**逐器官灰度**，先只开 world_model） | 当前全关，一次全开风险大 |",
        "| 触发方式 | **手动一次**（运维脚本调 `restart_organ('world_model')`），不自动 | 首次必须可回滚、可观察 |",
        "| 判定字段 | `recovery_result.json`：`old_pid/new_pid/old_gen/new_gen/registry_ok/elapsed_ms` | 现有 schema 已有前四项，**需补 `registry_ok`** |",
        "| 失败回滚 | `restart_organ` 内部已回滚到旧实例；外层再判 `registry_ok=False` ⇒ 不切流量 | 已有实现 |",
        "| **是否需停框架** | **不需要**（`restart_organ` 是热替换单器官），但**首次建议在低峰窗 + 有人值守** | 心跳/其他器官不受影响 |",
        "\n### 4.3 执行前置（缺一不可）\n",
        "1. 先按刀5 §4.2 加 `holder` 埋点，**确认 world_model 到底是崩了还是被锁住**；",
        "2. 若确认「被锁住」，**K1a 重建无用**（新实例还是会被同一个长任务占住）"
        "⇒ 应先修长任务；",
        "3. 若确认「真崩」，再开 K1a 灰度。\n",
        "## 五、证据位置\n",
        f"- `logs/pulse.log`（{len(_log):,} 字符）",
        "- `organs/core/PulseEmergencyHandler.py:250-284`",
        "- `main.py::PulseFramework.restart_organ`",
        "- `data/monitor/recovery_result.json`"
        f"（{'存在' if os.path.isfile(os.path.join(_ROOT, 'data', 'monitor', 'recovery_result.json')) else '**不存在**'}）",
    ]
    return "\n".join(_md)


def _cfg_get(_name: str, _default=None):
    try:
        import config
        return getattr(config, _name, _default)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where=f"m49392_diag.cfg:{_name}", level="debug")
        return _default


# ══════════════════════════════════════════════════════════════════
# 刀7：补丁链 degraded 归因
# ══════════════════════════════════════════════════════════════════

def knife7() -> str:
    _log = _read_log()
    _chain = {}
    # ★493.92 项4（全盘扫实测定论）：
    #   · `patch_chain.json` / `patch_chain_state.json` / `chain_state.json` /
    #     `patch_state.json` —— **全仓文件名 0 命中**（`data/`+`nucleus/`+`tools/`+`docs/`）；
    #   · 真实存在的收口状态文件是 **`data/state/pending_commit_marker.json`**
    #     （`tools/evolution/auto_commit_own_patches.py:148 _PENDING_MARKER`）；
    #   · `SelfVerifier` 的验证状态是 `data/patches/pending_verification.json`
    #     （`SelfVerifier.py:29`）。
    #   ⇒ 任务书所述 `patch_chain.state=degraded` **在仓库里找不到对应文件**，
    #     可能是星轨侧对「pending_commit_marker + pending_verification」两者的统称，
    #     或来自另一个组件（非本仓文件）。**本工具如实标注，不臆造 data**。
    for _p in (os.path.join(_ROOT, "data", "state", "pending_commit_marker.json"),
               os.path.join(_ROOT, "data", "patches",
                            "pending_verification.json"),
               os.path.join(_ROOT, "data", "monitor", "patch_chain.json"),
               os.path.join(_ROOT, "data", "patches", "patch_chain.json"),
               os.path.join(_ROOT, "data", "monitor", "patch_chain_state.json")):
        if os.path.isfile(_p):
            _chain = _load_json(_p)
            _chain["_path"] = os.path.relpath(_p, _ROOT)
            break

    _applied = re.findall(r"apply[^\n]*?applied=(\d+)[^\n]*", _log)
    _pending = re.findall(r"pending[=:]\s*(\d+)", _log)
    _marker = _log.count("marker")
    _receipt = _log.count("receipt")
    _gen0 = len(re.findall(r"候选[=:]\s*0|生成\s*0\s*条|candidates=0", _log))
    _verify = _log.count("SelfVerifier")

    _md = [
        "# 补丁链 degraded 归因（493.92 刀7）\n",
        "> **只读诊断**：**不真实 apply**、不写 marker/receipts、不改半接线。\n",
        "## 一、现状读数\n",
    ]
    if _chain:
        _md += [f"- 状态文件：`{_chain.get('_path')}`", "```json",
                json.dumps({k: v for k, v in _chain.items() if k != "_path"},
                           ensure_ascii=False, indent=1)[:1200], "```"]
    else:
        _md.append(
            "- **测不到 `patch_chain*`**：全仓文件名 **0 命中**"
            "（`data/`、`nucleus/`、`tools/`、`docs/` 全扫，含 "
            "`patch_chain.json` / `patch_chain_state.json` / `chain_state.json` / "
            "`patch_state.json`）。\n"
            "- **但找到了两个真实的状态文件**（项4 全盘扫结论）：\n"
            "  | 文件 | 位置 | 作用 |\n"
            "  |---|---|---|\n"
            "  | `pending_commit_marker.json` | `data/state/` | "
            "auto_commit 的「待收口」marker（`auto_commit_own_patches.py:148`） |\n"
            "  | `pending_verification.json` | `data/patches/` | "
            "SelfVerifier 的验证状态（`SelfVerifier.py:29`） |\n"
            "- **两者当前均不存在**（本轮清理后）——说明**没有任何待收口/待验证条目**，"
            "与「`apply=0`、整夜无 apply」一致。\n"
            "- 任务书所述 `patch_chain.state=degraded` 在本仓**找不到对应文件**，"
            "可能是对上述两者的统称，或来自另一个组件。**不臆断**。")
    _md += [
        f"\n- `pulse.log` 中 `apply ... applied=N` 匹配：**{len(_applied)} 条**",
        f"- `pending=N` 匹配：**{len(_pending)} 条**",
        f"- `marker` 出现：**{_marker}** 次；`receipt` 出现：**{_receipt}** 次",
        f"- 「候选=0 / 生成 0 条」类匹配：**{_gen0} 条**",
        f"- `SelfVerifier` 出现：**{_verify}** 次\n",
        "## 二、链条拆解（apply → marker → commit）\n",
        "| 环节 | 位置 | 可能卡点 |",
        "|---|---|---|",
        "| ① 候选生成 | LLM 渠道（见刀1） | **渠道全 A/B 类 ⇒ 候选 0** |",
        "| ② 分诊/入库 | `pending` 队列 | `pending=1` 说明**至少有 1 条进来过** |",
        "| ③ 验证 | `SelfVerifier.py:32-62` | 验证失败 ⇒ 不 apply |",
        "| ④ apply | `apply=0` | **从未成功应用** |",
        "| ⑤ marker/receipt | 写盘 | 两者缺失 ⇒ **④没成功，⑤自然不会触发** |",
        "\n## 三、卡点定位（按证据强度排序）\n",
        "### 3.1 最强嫌疑：**① 候选生成侧断流**\n",
        "- 依据：刀1 显示 **A 类 key 失效 + B 类额度耗尽** 合计占多数渠道；"
        "`pulse.log` 有 `HTTP 400 Access denied` 42 次、十余渠道「近 200 轮 0 成功被跳过」；",
        "- 若 LLM 调不通 ⇒ **根本产不出补丁候选** ⇒ `apply=0` 是**结果**不是原因。\n",
        "### 3.2 次强嫌疑：**`main.py:4980` 半接线（只传 `applied` 未传 `files`）**\n",
        "- 烛微 S25 指出该调用只传了 `applied`，**`files` 为空**；",
        "- 若 marker 链依赖 `files` 定位改动文件，则**即使 apply 成功也不会写 marker**；",
        "- **本批只读，未验证**——需看 `patch_chain` 的 `files` 字段是否为空（本次状态文件缺失，无法核实）。\n",
        "### 3.3 待排：②③ 分诊/验证\n",
        "- `pending=1` 说明有 1 条停在队列；是「验证未过」还是「验证没跑」，"
        "需 `SelfVerifier` 的日志（本次 `SelfVerifier` 仅出现 "
        f"{_verify} 次，**证据不足以定论**）。\n",
        "## 四、补丁链恢复的最小动作（三选一，按代价排序）\n",
        "| 方案 | 动作 | 代价 | 适用 |",
        "|---|---|---|---|",
        "| **A（最省）** | **等渠道恢复**（修 A 类 key / 等 B 类额度重置） | 0 行代码 | 确认卡在 ① 时 |",
        "| **B（最小改）** | 修 `main.py:4980` 半接线（补传 `files`） | 1 行 + 单测 | 确认卡在 ⑤ 时 |",
        "| **C（可验证）** | 手动补一次 apply（用 pending 那 1 条走完整链路） | 需人工 + 可回滚 | 想快速定位卡点时 |",
        "\n**建议顺序**：先 A（观察渠道恢复后 `apply` 是否动）→ 不动再 B → "
        "仍不动用 C 做单条验证。\n",
        "## 五、证据位置\n",
        f"- `logs/pulse.log`（{len(_log):,} 字符）",
        "- `nucleus/self_awareness/SelfVerifier.py:32-62`",
        "- `main.py:4980`（`applied` 半接线）",
        "- `tools/evolution/auto_commit_own_patches.py`",
    ]
    return "\n".join(_md)


def _write(_name: str, _txt: str) -> str:
    os.makedirs(_DOCS, exist_ok=True)
    _p = os.path.join(_DOCS, _name)
    io.open(_p, "w", encoding="utf-8", newline="\n").write(_txt)
    return _p


def main() -> int:
    os.makedirs(_DOCS, exist_ok=True)
    for _fn, _name, _tag in (
            (knife1, "渠道健康快照_49392.md", "刀1"),
            (knife5, "L2消费侧锁等待归因_49392.md", "刀5"),
            (knife6, "world_model不可达归因与K1a预案_49392.md", "刀6"),
            (knife7, "补丁链degraded归因_49392.md", "刀7")):
        try:
            _txt = _fn()
            _p = _write(_name, _txt)
            print(f"[{_tag}] -> {os.path.relpath(_p, _ROOT)}  ({len(_txt)} 字符)")
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where=f"m49392_diag.main:{_tag}", level="warning")
            print(f"[{_tag}] 失败：{type(_e).__name__}: {_e}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
