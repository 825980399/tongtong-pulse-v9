#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""framework_ledger.py —— 曈曈框架总台账 / GSB-1 机器账四表生成器（只读，不改任何代码/数据）

目标：把"曈曈有哪些功能、哪些代码调用、逻辑闭环"落成可实时更新的机器账，
防止分析漏项 / 施工漏项 / 功能漏项。

用法（默认同时输出 JSON 与四张 MD 机器账）：
    python tools\\framework_ledger.py --root . 
    python tools\\framework_ledger.py --root . --out data\\reports\\framework_ledger\\ledger.json --md-dir docs\\00_总索引

输出 JSON（默认 data/reports/framework_ledger/ledger.json）含五张客观表：
  organs   器官文件 vs main.py 装配机制（_create_organ + load_organs_from_dir + 离线黑名单 + 未映射）
           + 493.447 补齐：main 注册名/锚点、docstring 职责一句话、emit/订阅事件、未注册判定
  switches config.py ENABLE_* 开关 + 全仓读取点（0 读取 = 死开关候选）
           + 493.447 补齐：D2 死标记注释解析、关联批次、0 读取候选
  events   nucleus/const.py Event 常量 + 全仓 _emit 发射点
           + 493.447 补齐：emit × 订阅引用矩阵、零发射/零订阅/死事件清单
  data     data/ 各子目录文件数/大小 + 全仓字符串引用计数
           + 493.447 补齐：生产写入方/读取方代码点 + 每目录用途一句话
  modules  核心目录（organs/nucleus/functions）import 图 + 行数

输出 MD（默认 docs/00_总索引/）：
  机器账_器官表_v1.md / 机器账_事件表_v1.md / 机器账_开关表_v1.md / 机器账_数据表_v1.md

只读：脚本自身不 import 生产模块、不写业务代码/生产 data 内容，输出仅落 --out 与 --md-dir。
"""
from __future__ import annotations

import argparse
import ast
import io
import json
import os
import re
import sys
import time
import tokenize
from collections import Counter, defaultdict

EXCLUDE_DIRS = {
    "tmp", "_archive", "docs", ".git", "__pycache__", "logs", "data",
    "models", "backups", ".aionclaw-tmp", "venv", ".venv", ".temp", "temp",
}
CORE_DIRS = ("organs", "nucleus", "functions")

_SW_RE = re.compile(r"^(\s*)(ENABLE_[A-Z0-9_]+)\s*=\s*(True|False)", re.M)
_SW_LINE_RE = re.compile(r"^\s*(ENABLE_[A-Z0-9_]+)\s*=\s*(True|False)\b(.*)$")
_CONST_LINE_RE = re.compile(r"^([A-Z][A-Z0-9_]*)\s*=\s*([^#\n]*)(#.*)?$")
_EV_CLS_RE = re.compile(r"^class\s+(\w*Event)\s*[:\(]", re.M)
_EV_CONST_RE = re.compile(r"^(\s{4})([A-Z][A-Z0-9_]*)\s*=", re.M)
_EMIT_RE = re.compile(r"_emit\(\s*([A-Za-z][A-Za-z0-9_]*\.[A-Z][A-Z0-9_]*)")
_ALIAS_RE = re.compile(r"from\s+(?:nucleus\.)?const\s+import\s+((?:[A-Z][A-Za-z0-9_]*Event)|Event)\s+as\s+([A-Za-z_]\w*)")
_REF_RE = re.compile(r"\b([A-Z][A-Za-z0-9_]*)\s*\.\s*([A-Z][A-Z0-9_]*)\b")
_CREATE_RE = re.compile(r"self\.(\w+)\s*=\s*self\._create_organ\(\s*(\w+)\s*,\s*[\"']([^\"']+)[\"']")
_DIR_LOAD_RE = re.compile(r"load_organs_from_dir\(\s*[\"']([\w]+)[\"']\s*\)")

# ★organ_loader.py::load_organs_from_dir 内的「已下线器官黑名单」：功能被 PulseInnerWorld
# 推理链路替代，_simulate_inference 为假实现；跳过自动加载以消除幽灵监听。按**文件名**判。
# 来源锚点：nucleus/organ_loader.py `_OFFLINE_ORGANS = {"PulseInferenceEngine", "PulseInferenceCache"}`。
_OFFLINE_ORGANS = {"PulseInferenceEngine", "PulseInferenceCache"}

# 支持组件（不独立装配，被已注册器官/主程序内部调用或作为契约数据类）——人工锚点见
# docs/00_总索引/曈曈框架总台账_v1.md §二 2.2 ③；机器账只做归类判定，不冒充自动发现。
_SUPPORT_COMPONENTS = {
    "PulseAllAssistanceContract": "契约 dataclass（ALLAssistanceProposal，493.395/410 通道消费）",
    "PulseCognitiveReflector": "PulseInnerWorld 内部实例化的认知反思器",
    "PulseExpression": "main.py 直接实例化的表达器",
    "PulseKnowledgeRetriever": "PulseInnerWorld 内部实例化的知识检索器",
    "PulseMultiStepReasoner": "PulseInnerWorld 内部实例化的多步推理器",
    "PulseReasoningFormatter": "PulseInnerWorld 静态调用的推理格式化器",
    "PulseSelfReport": "只读自审报告器（供自省通道/契约数据类消费）",
}
_VISUAL_ENGINE_FILES = {"haar_engine", "mediapipe_engine", "ocr_engine", "pdf_engine"}

# 数据目录用途一句话（54 个 data 子目录；据目录名 + 代码引用 + 手工台账 §六，逐目录唯一）。
_DATA_PURPOSES = {
    ".bak_49361": "493.61 重启检查清单临时备份（tools/m49361_restart_checklist.py 写 7 类状态文件）",
    ".t_face_roster": "测试夹具沙箱面（tests/conftest.py m366 人脸名册隔离写入，git-ignored）",
    "_archive": "历史归档与旧备份（知识库备份/补丁归档等，非在线主数据）",
    "_quarantine": "隔离区（损坏/不合规数据逻辑隔离样本，如 _quarantine/corrupted/）",
    "archive": "旧业务数据归档（历史动作审计/样本已归档）",
    "audit": "失败补丁与审计留痕（audit/failed_patches/ 等）",
    "autonomy": "自主演化/协作台账（experience.jsonl、all_collab.jsonl、patch_draft_shadow.jsonl）",
    "browser_profile": "浏览器用户数据目录（自动化浏览登录态/配置）",
    "cache": "通用/语义缓存（semantic_cache.jsonl 等）",
    "call_graph": "调用图快照与 pass2 缓存（graph_<ts>.json、pass2_cache.json）",
    "code_backups": "代码备份（补丁/回滚前的文件副本，扫描排除）",
    "context": "经验库与对话上下文（reasoning_experience.json、code_progress.json、对话数据等）",
    "contracts": "数据契约（event_dictionary.json 事件字典等）",
    "corrupted": "损坏文件归档（<name>.<ts>.corrupted 历史快照）",
    "data": "遗留嵌套数据目录（data/data/reasoning 等历史兜底）",
    "decisions": "决策台账（decisions/dec_<epoch>.jsonl，append-only）",
    "eval": "评测/证据数据（evidence_trace.jsonl、human_seed_evidence.json、KAL 种子）",
    "evolution": "进化台账与蓝图（experience_transfer/effect_verify/test_runs 等）",
    "experience": "对话中间过程留痕（dialogue_process_YYYYMMDD.jsonl 等）",
    "experiments": "实验影子数据（lif_shadow_YYYYMMDD.jsonl 等）",
    "graphs": "事件图谱快照（event_graph.json，滚动保留）",
    "identity": "身份与人脸名册（personas.json、face_roster.json）",
    "insights": "洞察板落盘（InsightBoard 数据）",
    "keys": "本地密钥（face_key.key 等，不进 git）",
    "knowledge": "知识节点库（pulse_l1_snapshot.json、vectors.npz、cold/tombstone、L1/L2/L3 分层）",
    "learning": "学习产物/学习素材数据目录",
    "llm_traces": "LLM 调用留痕（calls_YYYYMMDD.jsonl、质量报告）",
    "logs": "运行日志（paid_api_trace.jsonl 等）",
    "metrics": "指标快照（llm_dependency.json 等依赖度量）",
    "mnemosyne": "记忆心跳/状态（l3_heartbeat.timestamp 等）",
    "models": "本地模型/编码器缓存（bge/fast-bge/分类器 pkl 等）",
    "monitor": "监控观测留痕（llm_channel_state、controller_audit.log、action_audit 等，体量最大）",
    "narrative": "叙事自我台账（narrative_YYYYMMDD.jsonl、flush_history.jsonl）",
    "observations": "观测数据（intent_evolution/experience_hits/channel_choices 日报 JSONL）",
    "organ_states": "器官状态持久化（PulseSystemManager 落盘）",
    "param_tuning": "参数调优审计记录（param_tuning/*.jsonl）",
    "patches": "补丁台账（pending_patches/archive、wrap_trace.jsonl 等）",
    "phase18": "PHASE18 快照落盘（DailyScheduler 每日写入）",
    "probe": "探查/策略探针数据与探针路由读取",
    "qica": "QICA 意图原型/分类反馈/层级表（intent_prototypes.json、classification_feedback.json、intent_hierarchy.json）",
    "reasoning": "推理校准证据（self_calibration_evidence.json 等）",
    "reports": "各类报告输出（memory/code_review/audit/optimize/cleanup/framework_ledger 等）",
    "rss_cache": "RSS 已见哈希缓存（seen_hashes.json）",
    "runtime": "运行时状态（alive.json 存活标记、重启标记等）",
    "sandbox": "沙箱语料与实验样本（corpus_60.json 等）",
    "self_awareness": "自省产出（分析器缓存 analyzer_cache.json 等，持续增长）",
    "self_index": "自索引与自检索引（self_index.json、module_graph.json、absorb_trace.jsonl 等）",
    "semantic": "语义编码旁路（sidecar_port.json、模型缓存）",
    "state": "状态提交（life_state.wal、manifest.json 及 .bak）",
    "stream": "事件流数据落盘目录",
    "stream_miner": "流挖掘模式持久化（patterns.json 等）",
    "uploads": "Web 上传文件（functions/web_chat.py 上传口写入）",
    "wiki_cache": "Wiki 文件缓存（TTL 24 小时，config.py 配置）",
    "world_model": "世界模型画像/命中率（periodic_profile.json、hit_rate 等）",
}

_DATA_LIT_RE = re.compile(r"data[/\\]([A-Za-z0-9_.\-]+)")
_DATA_JOIN_RE = re.compile(r"[\"']data[\"']\s*,\s*[\"']([A-Za-z0-9_.\-]+)[\"']")

_DATA_WRITE_RE = re.compile(
    r"\b(?:write|writes|write_text|write_bytes|save|saves|dump|dumps|makedirs|mkdir|"
    r"append|rename|replace|unlink|remove|shutil|copy|persist|flush|to_json|"
    r"tofile|to_parquet|rmtree)\b"
)
_DATA_READ_RE = re.compile(
    r"\b(?:read|reads|read_text|read_bytes|load|loads|listdir|glob|exists|"
    r"isfile|isdir|getsize|iterdir|walk|parquet|scan)\b"
)


def _log(msg: str) -> None:
    sys.stderr.write(msg.rstrip() + "\n")


def _clip(text: str, limit: int = 100) -> str:
    s = " ".join((text or "").split())
    return s if len(s) <= limit else s[:limit - 1] + "…"


def _iter_py(root: str):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in EXCLUDE_DIRS]
        for fn in filenames:
            if fn.endswith(".py"):
                yield os.path.join(dirpath, fn)


def _read(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as fh:
            return fh.read()
    except OSError as _e:
        _log(f"[ledger] 读取失败 {path}: {_e}")
        return ""


def _line_count(path: str) -> int:
    try:
        with open(path, "rb") as fh:
            return sum(1 for _ in fh)
    except OSError as _e:
        _log(f"[ledger] 行数失败 {path}: {_e}")
        return 0


def _load_sources(root: str) -> list:
    """一次性读取全仓 .py（排除 EXCLUDE_DIRS），供各扫描器复用避免重复读盘。"""
    out = []
    for path in _iter_py(root):
        rel = os.path.relpath(path, root).replace(os.sep, "/")
        out.append((rel, path, _read(path)))
    return out


def _code_tokens(src: str):
    """tokenize 仅取 NAME/OP（跳过注释/字符串），失败返回 None 由调用方回退。"""
    try:
        return [
            (t.type, t.string, t.start[0])
            for t in tokenize.generate_tokens(io.StringIO(src).readline)
            if t.type in (tokenize.NAME, tokenize.OP)
        ]
    except (tokenize.TokenError, IndentationError, SyntaxError) as _e:
        _log(f"[ledger] tokenize 失败，回退行正则: {_e}")
        return None


def _string_literal_content(tok_text: str) -> str:
    t = re.sub(r"^[rRbBuUfF]{0,2}", "", tok_text or "")
    if len(t) >= 2 and t[0] in ("'", '"') and t[-1] == t[0]:
        return t[1:-1]
    return ""


def _scan_name_reads(src: str, wanted: set):
    """返回 [(name, line)]：NAME token 命中 + 字符串字面量精确等于开关名（getattr/setattr 动态读取）。
    tokenize 失败返回 None 由调用方回退行正则。"""
    try:
        hits = []
        for tok in tokenize.generate_tokens(io.StringIO(src).readline):
            if tok.type == tokenize.NAME and tok.string in wanted:
                hits.append((tok.string, tok.start[0]))
            elif tok.type == tokenize.STRING:
                val = _string_literal_content(tok.string)
                if val in wanted:
                    hits.append((val, tok.start[0]))
        return hits
    except (tokenize.TokenError, IndentationError, SyntaxError) as _e:
        _log(f"[ledger] tokenize 失败，回退行正则: {_e}")
        return None


def _parse_event_consts(root: str):
    const = _read(os.path.join(root, "nucleus", "const.py"))
    classes = []
    consts = {}
    cur_cls = None
    for line in const.splitlines():
        cm = _EV_CLS_RE.match(line)
        if cm:
            cur_cls = cm.group(1)
            classes.append(cur_cls)
            continue
        if cur_cls:
            mm = _EV_CONST_RE.match(line)
            if mm:
                consts[f"{cur_cls}.{mm.group(2)}"] = cur_cls
    return classes, consts


def _event_key(name: str, const: str, known: set, aliases: dict):
    key = f"{name}.{const}"
    if key in known:
        return key
    real = aliases.get(name)
    if real:
        key2 = f"{real}.{const}"
        if key2 in known:
            return key2
    return None


def _event_refs_from_tokens(tokens: list, known: set, aliases: dict | None = None):
    """从 NAME/OP token 提取 (emits, refs) 列表 [(key, line)]；支持 const 类 import as 别名。"""
    aliases = aliases or {}
    emits = []
    refs = []
    emit_const_idx = set()
    n = len(tokens)
    for i in range(n - 4):
        if (tokens[i][0] == tokenize.NAME and tokens[i][1] == "_emit"
                and tokens[i + 1][1] == "("
                and tokens[i + 2][0] == tokenize.NAME
                and tokens[i + 3][1] == "."
                and tokens[i + 4][0] == tokenize.NAME):
            key = _event_key(tokens[i + 2][1], tokens[i + 4][1], known, aliases)
            if key:
                emits.append((key, tokens[i][2]))
                emit_const_idx.add(i + 4)
    for i in range(n - 2):
        if (tokens[i][0] == tokenize.NAME
                and tokens[i + 1][1] == "."
                and tokens[i + 2][0] == tokenize.NAME):
            key = _event_key(tokens[i][1], tokens[i + 2][1], known, aliases)
            if key and (i + 2) not in emit_const_idx:
                refs.append((key, tokens[i][2]))
    return emits, refs


def _event_refs_fallback(src: str, known: set, aliases: dict | None = None):
    """tokenize 失败的兜底：按行正则（跳过注释行）。"""
    aliases = aliases or {}
    emits = []
    refs = []
    for lineno, line in enumerate(src.splitlines(), 1):
        if line.lstrip().startswith("#"):
            continue
        for m in _EMIT_RE.finditer(line):
            cls, const = m.group(1).split(".", 1)
            key = _event_key(cls, const, known, aliases)
            if key:
                emits.append((key, lineno))
        stripped = _EMIT_RE.sub("", line)
        for m in _REF_RE.finditer(stripped):
            key = _event_key(m.group(1), m.group(2), known, aliases)
            if key:
                refs.append((key, lineno))
    return emits, refs


def _extract_event_refs(src: str, known: set):
    if not known:
        return [], []
    aliases = {alias: cls for cls, alias in _ALIAS_RE.findall(src)}
    tokens = _code_tokens(src)
    if tokens is None:
        return _event_refs_fallback(src, known, aliases)
    return _event_refs_from_tokens(tokens, known, aliases)


def _module_doc_one_line(src: str) -> str:
    """模块/类 docstring 的职责一句话：优先「职责:」行，其次首个非空行。"""
    try:
        tree = ast.parse(src)
        doc = ast.get_docstring(tree) or ""
        if not doc:
            for node in tree.body:
                if isinstance(node, ast.ClassDef):
                    doc = ast.get_docstring(node) or ""
                    if doc:
                        break
    except (SyntaxError, ValueError, RecursionError) as _e:
        _log(f"[ledger] docstring 解析失败: {_e}")
        return ""
    for line in doc.splitlines():
        s = line.strip()
        if s.startswith("职责"):
            part = s.split(":", 1)[-1] if ":" in s else s
            part = part.split("：", 1)[-1] if "：" in part else part
            if part.strip():
                return _clip(part, 100)
    for line in doc.splitlines():
        s = line.strip()
        if not s:
            continue
        if "——" in s:
            tail = s.split("——", 1)[-1].strip()
            if tail:
                return _clip(tail, 100)
        return _clip(s, 100)
    return ""


def _unregistered_reason(base: str, rel: str):
    """未独立注册器官文件判定（类别, 一句话理由）。每个未注册文件必有非空判定。"""
    if base in _OFFLINE_ORGANS:
        return ("offline_blacklist",
                "离线黑名单：organ_loader._OFFLINE_ORGANS 跳过（功能被 PulseInnerWorld 推理链路替代，"
                "_simulate_inference 为假实现，有意下线）")
    if base.startswith("pulse_inner_world_"):
        return ("support_component_mixin",
                "支持组件（InnerWorld Mixin）：被 PulseInnerWorld 多继承混入，不独立装配")
    if rel.startswith("organs/senses/visual_engines/") or base in _VISUAL_ENGINE_FILES:
        return ("visual_engine",
                "视觉引擎底层实现：被 PulseVisualCortex 实例化/动态 import 调用，不独立装配")
    if base in _SUPPORT_COMPONENTS:
        return ("support_component", f"支持组件：{_SUPPORT_COMPONENTS[base]}")
    return ("pending_wiring",
            "待接线/待人工判定：未命中 create_organ、load_organs_from_dir、已知支持组件或视觉引擎")


def scan_organs(root: str, sources=None) -> dict:
    """organs/ 下器官文件 vs main.py 装配机制 + 职责/事件/未注册判定（493.447 补齐）。"""
    _, event_consts = _parse_event_consts(root)
    known_events = set(event_consts)
    organ_dir = os.path.join(root, "organs")
    files = []
    if os.path.isdir(organ_dir):
        for dp, _dn, fns in os.walk(organ_dir):
            for fn in fns:
                if fn.endswith(".py") and not fn.startswith("__"):
                    p = os.path.join(dp, fn)
                    files.append({
                        "rel": os.path.relpath(p, root).replace(os.sep, "/"),
                        "lines": _line_count(p),
                        "_src": _read(p),
                    })
    main_src = _read(os.path.join(root, "main.py"))
    instances = []
    by_class = defaultdict(list)
    for m in _CREATE_RE.finditer(main_src):
        var, cls, name = m.group(1), m.group(2), m.group(3)
        line = main_src.count("\n", 0, m.start()) + 1
        rec = {"var": var, "class": cls, "name": name, "line": line}
        instances.append(rec)
        by_class[cls].append(rec)

    # 目录动态装配：解析 load_organs_from_dir("xxx") 调用到的子目录名 + 行号
    dir_load_sites = {}
    for m in _DIR_LOAD_RE.finditer(main_src):
        line = main_src.count("\n", 0, m.start()) + 1
        dir_load_sites.setdefault(m.group(1), []).append(line)
    dir_loaded = sorted(dir_load_sites)

    created_classes = set(by_class.keys())
    for f in files:
        rel = f["rel"]
        base = os.path.basename(rel)[:-3]  # 文件名去掉 .py = 装配时用的键/类名
        parts = rel.split("/")
        subdir = parts[1] if len(parts) >= 3 and parts[0] == "organs" else ""
        system = "/".join(parts[1:-1]) if len(parts) >= 2 and parts[0] == "organs" else ""
        f["system"] = system
        f["file_key"] = base
        cls_m = re.search(r"^class\s+(\w+)", f.get("_src", ""), re.M)
        f["class_name"] = cls_m.group(1) if cls_m else ""
        f["docstring"] = _module_doc_one_line(f.get("_src", ""))

        if base in created_classes:
            f["register"] = "create_organ"
        elif subdir in dir_loaded:
            f["register"] = "offline" if (base in _OFFLINE_ORGANS or f["class_name"] in _OFFLINE_ORGANS) else f"dir:{subdir}"
        else:
            f["register"] = "unmapped"

        if f["register"] == "create_organ":
            recs = by_class.get(base, []) or by_class.get(f["class_name"], [])
            f["main_register"] = {
                "via": "create_organ",
                "instances": [{"var": r["var"], "name": r["name"], "class": r["class"], "line": r["line"]} for r in recs],
            }
        elif f["register"].startswith("dir:"):
            sub = f["register"].split(":", 1)[1]
            f["main_register"] = {
                "via": f"load_organs_from_dir({sub})",
                "lines": dir_load_sites.get(sub, []),
            }
        elif f["register"] == "offline":
            sub = subdir
            f["main_register"] = {
                "via": f"load_organs_from_dir({sub}) 黑名单跳过",
                "lines": dir_load_sites.get(sub, []),
            }
        else:
            f["main_register"] = None

        emits, refs = _extract_event_refs(f.get("_src", ""), known_events)
        emit_counter = Counter(k for k, _ln in emits)
        ref_counter = Counter(k for k, _ln in refs)
        f["emits"] = sorted(emit_counter)
        f["emit_counts"] = dict(sorted(emit_counter.items()))
        f["emit_count"] = sum(emit_counter.values())
        f["subscribes"] = sorted(ref_counter)
        f["subscribe_counts"] = dict(sorted(ref_counter.items()))
        f["subscribe_count"] = sum(ref_counter.values())

        reason = None
        cat = None
        if f["register"] in ("unmapped", "offline"):
            cat, reason = _unregistered_reason(base, rel)
        f["unregistered_reason"] = reason
        f["unregistered_category"] = cat

        f.pop("_src", None)

    counts = Counter(f["register"] for f in files)
    unregistered = [
        {
            "rel": f["rel"],
            "file_key": f["file_key"],
            "register": f["register"],
            "category": f["unregistered_category"],
            "reason": f["unregistered_reason"],
            "docstring": f["docstring"],
        }
        for f in files if f["register"] in ("unmapped", "offline")
    ]
    direct = counts.get("create_organ", 0)
    dynamic = sum(v for k, v in counts.items() if k.startswith("dir:"))
    offline = counts.get("offline", 0)
    unmapped = counts.get("unmapped", 0)
    n_files = len(files)
    legacy = {
        "claim_source": "烛微 GSB 2.0：器官 72 文件仅 41 注册（31 个未注册/无账）",
        "claim": {"files": 72, "registered": 41, "unregistered": 31},
        "machine_snapshot": {
            "files": n_files,
            "create_organ_files": direct,
            "dir_loaded_files": dynamic,
            "registered_by_assembly": direct + dynamic,
            "offline_blacklist": offline,
            "unmapped_support_or_engine": unmapped,
            "unregistered_total": offline + unmapped,
        },
        "reconciliation": (
            f"当前实测 {n_files} 文件 = create_organ {direct} + load_organs_from_dir {dynamic}"
            f" + 离线黑名单 {offline} + 未映射支持组件/视觉引擎 {unmapped}；"
            f"烛微 41/31 为按单一『main.py 显式注册』口径的历史统计（且 QICA 等非 organs 文件计入 41），"
            f"与当前全量装配机制口径不可直接相减；本表对全部 {offline + unmapped} 个未独立注册文件逐项给出判定，无空判定。"
        ),
    }
    return {
        "organ_files": [{k: v for k, v in f.items()} for f in sorted(files, key=lambda x: x["rel"])],
        "instances": instances,
        "instance_count": len(instances),
        "unique_class_count": len(by_class),
        "file_count": n_files,
        "dir_loaded": dir_loaded,
        "offline_organs": sorted(_OFFLINE_ORGANS),
        "counts_by_register": dict(sorted(counts.items())),
        "registered_direct": direct,
        "registered_dynamic": dynamic,
        "registered_total": direct + dynamic,
        "unregistered_total": offline + unmapped,
        "unregistered_files": unregistered,
        "legacy_claim_reconciliation": legacy,
    }


def _related_batch(cfg_lines: list, idx: int, comment: str, name: str) -> str | None:
    """从定义行注释/最近上方注释块/开关名提取最近验收批次（如 493.446）。"""
    window = [comment or ""]
    for j in range(idx - 1, max(-1, idx - 6), -1):
        line = cfg_lines[j].strip()
        if line.startswith("#"):
            window.append(line)
            continue
        if not line:
            continue
        break
    window.append(name)
    for text in window:
        m = re.search(r"(49\d\.\d{3})", text)
        if m:
            return m.group(1)
    return None


def scan_switches(root: str, sources=None) -> dict:
    """config.py ENABLE_* 开关 + 全仓读取点 + D2 死标记（493.447 补齐）。"""
    cfg = _read(os.path.join(root, "config.py"))
    cfg_lines = cfg.splitlines()
    sw = {}
    sw_meta = {}
    for lineno, line in enumerate(cfg_lines, 1):
        m = _SW_LINE_RE.match(line)
        if m:
            name = m.group(1)
            sw[name] = m.group(2)
            comment = (m.group(3) or "").strip()
            sw_meta[name] = {
                "line": lineno,
                "comment": _clip(comment, 160),
                "related_batch": _related_batch(cfg_lines, lineno - 1, comment, name),
            }

    # D2 死标记注释解析（含非 ENABLE_* 的普通常量：config 内 生产 0 引用 ⇒ 死开关/待实装）
    d2_marks = []
    d2_by_name = {}
    for idx, line in enumerate(cfg_lines):
        m = _CONST_LINE_RE.match(line)
        if not m:
            continue
        name, comment = m.group(1), (m.group(3) or "")
        if not comment:
            continue
        has_d2 = ("D2" in comment or "生产 0 引用" in comment or "0 读取点" in comment)
        has_flag = ("死开关" in comment or "待实装" in comment or "未实装" in comment
                    or "0 引用" in comment or "0 读取" in comment)
        if not (has_d2 and has_flag):
            continue
        if "死开关" in comment:
            cat = "dead_switch"
        elif "待实装" in comment or "未实装" in comment:
            cat = "pending_implement"
        else:
            cat = "d2_marked"
        rec = {
            "name": name,
            "line": idx + 1,
            "category": cat,
            "comment": _clip(comment.lstrip("#").strip(), 180),
            "related_batch": _related_batch(cfg_lines, idx, comment, name),
        }
        d2_marks.append(rec)
        d2_by_name[name] = rec

    wanted = set(sw) | set(d2_by_name)
    reads = defaultdict(set)
    read_counts = Counter()
    raw_counts = Counter()
    read_sites = defaultdict(list)
    prod_reads = defaultdict(set)
    tool_reads = defaultdict(set)
    if sources is None:
        sources = _load_sources(root)
    prod_prefixes = ("organs/", "nucleus/", "functions/")
    for rel, _path, src in sources:
        if rel == "config.py":
            continue
        for _nm in re.findall(r"\bENABLE_[A-Z0-9_]+\b", src):
            if _nm in sw:
                raw_counts[_nm] += 1
        hits = _scan_name_reads(src, wanted)
        if hits is None:
            hits = []
            for lineno, line in enumerate(src.splitlines(), 1):
                code = line.split("#", 1)[0]
                for _q in re.findall(r"[\"']([^\"']+)[\"']", code):
                    if _q in wanted:
                        hits.append((_q, lineno))
                for nm in re.findall(r"\b[A-Za-z_][A-Za-z0-9_]*\b", code):
                    if nm in wanted:
                        hits.append((nm, lineno))
        for nm, ln in hits:
            reads[nm].add(rel)
            read_counts[nm] += 1
            if len(read_sites[nm]) < 12:
                read_sites[nm].append(f"{rel}:{ln}")
            if rel.startswith(prod_prefixes) or rel == "main.py":
                prod_reads[nm].add(rel)
            else:
                tool_reads[nm].add(rel)

    dead = sorted([k for k in sw if read_counts.get(k, 0) == 0])
    switches_out = {}
    for k, v in sorted(sw.items()):
        meta = sw_meta.get(k, {})
        d2m = d2_by_name.get(k)
        switches_out[k] = {
            "default": v,
            "line": meta.get("line"),
            "comment": meta.get("comment", ""),
            "related_batch": meta.get("related_batch"),
            "read_by": sorted(reads.get(k, set()))[:50],
            "read_count": read_counts.get(k, 0),
            "read_sites": read_sites.get(k, []),
            "zero_read": read_counts.get(k, 0) == 0,
            "d2_mark": (
                {"category": d2m["category"], "line": d2m["line"], "comment": d2m["comment"]}
                if d2m else None
            ),
        }
    for rec in d2_marks:
        nm = rec["name"]
        rec["read_by"] = sorted(reads.get(nm, set()))[:30]
        rec["read_count"] = read_counts.get(nm, 0)
        rec["prod_read_by"] = sorted(prod_reads.get(nm, set()))[:30]
        rec["tool_read_by"] = sorted(tool_reads.get(nm, set()))[:30]
        rec["zero_read"] = read_counts.get(nm, 0) == 0
        rec["prod_zero_read"] = len(prod_reads.get(nm, set())) == 0

    # 兼容旧口径（正则扫描含注释/字符串）0 读取清单，便于与历史台账 4 个对照
    legacy_dead = sorted([k for k in sw if raw_counts.get(k, 0) == 0])

    return {
        "total": len(sw),
        "true": sum(1 for v in sw.values() if v == "True"),
        "false": sum(1 for v in sw.values() if v == "False"),
        "dead_candidates": dead,
        "legacy_regex_zero_read": legacy_dead,
        "switches": switches_out,
        "d2_marks": sorted(d2_marks, key=lambda r: r["line"]),
        "d2_dead_switches": sorted(r["name"] for r in d2_marks if r["category"] == "dead_switch"),
        "d2_pending_implement": sorted(r["name"] for r in d2_marks if r["category"] == "pending_implement"),
        "read_method": "tokenize NAME + 精确字符串字面量读取计数（跳过注释/文档串；排除 config.py 自身）",
    }


def scan_events(root: str, sources=None) -> dict:
    """nucleus/const.py Event 常量 + emit×订阅引用矩阵（493.447 补齐）。"""
    classes, consts = _parse_event_consts(root)
    known = set(consts)
    if sources is None:
        sources = _load_sources(root)
    emit_counts = Counter()
    ref_counts = Counter()
    emit_sites = defaultdict(list)
    ref_sites = defaultdict(list)
    emit_site_total = Counter()
    ref_site_total = Counter()
    for rel, _path, src in sources:
        if not known:
            continue
        emits, refs = _extract_event_refs(src, known)
        for key, ln in emits:
            emit_counts[key] += 1
            emit_site_total[key] += 1
            if len(emit_sites[key]) < 15:
                emit_sites[key].append(f"{rel}:{ln}")
        for key, ln in refs:
            ref_counts[key] += 1
            ref_site_total[key] += 1
            if len(ref_sites[key]) < 15:
                ref_sites[key].append(f"{rel}:{ln}")

    zero_emit = sorted([k for k in consts if emit_counts.get(k, 0) == 0])
    zero_ref = sorted([k for k in consts if ref_counts.get(k, 0) == 0])
    dead = sorted([k for k in consts if emit_counts.get(k, 0) == 0 and ref_counts.get(k, 0) == 0])
    emit_no_ref = sorted([k for k in consts if emit_counts.get(k, 0) > 0 and ref_counts.get(k, 0) == 0])
    ref_no_emit = sorted([k for k in consts if emit_counts.get(k, 0) == 0 and ref_counts.get(k, 0) > 0])
    zero_emit_by_class = Counter(consts[k] for k in zero_emit)
    zero_ref_by_class = Counter(consts[k] for k in zero_ref)
    dead_by_class = Counter(consts[k] for k in dead)
    matrix = {}
    for key in sorted(consts):
        matrix[key] = {
            "class": consts[key],
            "emit_count": emit_counts.get(key, 0),
            "ref_count": ref_counts.get(key, 0),
            "emit_sites": emit_sites.get(key, []),
            "ref_sites": ref_sites.get(key, []),
        }
    return {
        "event_classes": len(classes),
        "event_consts": len(consts),
        "emit_zero_candidates": zero_emit,
        "ref_zero_candidates": zero_ref,
        "dead_events": dead,
        "emit_no_ref_events": emit_no_ref,
        "ref_no_emit_events": ref_no_emit,
        "zero_emit_by_class": dict(sorted(zero_emit_by_class.items(), key=lambda kv: (-kv[1], kv[0]))),
        "zero_ref_by_class": dict(sorted(zero_ref_by_class.items(), key=lambda kv: (-kv[1], kv[0]))),
        "dead_by_class": dict(sorted(dead_by_class.items(), key=lambda kv: (-kv[1], kv[0]))),
        "emit_counts": dict(sorted(emit_counts.items(), key=lambda kv: (-kv[1], kv[0]))),
        "ref_counts": dict(sorted(ref_counts.items(), key=lambda kv: (-kv[1], kv[0]))),
        "matrix": matrix,
        "emit_site_total": sum(emit_site_total.values()),
        "ref_site_total": sum(ref_site_total.values()),
        "method": "emit=_emit(Class.CONST) NAME token；ref=非 emit 的 Class.CONST NAME token（跳过注释/字符串）",
    }


def _classify_data_line(line: str) -> str:
    s = line.strip()
    if not s or s.startswith("#"):
        return "comment"
    low = s.lower()
    has_open = "open(" in low
    mode_w = bool(re.search(r"open\([^)]*[\"'][wax]", low))
    mode_r = bool(re.search(r"open\([^)]*[\"']r", low)) or (has_open and not mode_w)
    has_write = mode_w or bool(_DATA_WRITE_RE.search(low)) or ("写入" in low) or ("落盘" in low)
    has_read = mode_r or bool(_DATA_READ_RE.search(low)) or ("读取" in low)
    if has_write and not has_read:
        return "write"
    if has_read and not has_write:
        return "read"
    if has_write and has_read:
        return "both"
    return "ref"


def scan_data(root: str, sources=None) -> dict:
    """data/ 子目录文件数/大小 + 写入方/读取方代码点 + 用途一句话（493.447 补齐）。"""
    data_dir = os.path.join(root, "data")
    dirs = []
    if os.path.isdir(data_dir):
        for d in sorted(os.listdir(data_dir)):
            p = os.path.join(data_dir, d)
            if os.path.isdir(p):
                fc = sum(len(f) for _r, _d, f in os.walk(p))
                sz = sum(os.path.getsize(os.path.join(r, f)) for r, _d, f in os.walk(p) for f in f)
                dirs.append({"name": d, "files": fc, "bytes": sz})
    dir_names = {d["name"] for d in dirs}
    stats = {
        d["name"]: {
            "writers": [], "readers": [], "refs": [],
            "writer_sites": [], "reader_sites": [], "ref_sites": [],
            "write_total": 0, "read_total": 0, "both_total": 0,
            "ref_total": 0, "comment_total": 0,
            "writer_files": set(), "reader_files": set(), "ref_files": set(),
        }
        for d in dirs
    }
    if sources is None:
        sources = _load_sources(root)
    for rel, _path, src in sources:
        if rel == "tools/framework_ledger.py":
            continue
        for lineno, line in enumerate(src.splitlines(), 1):
            found = set(_DATA_LIT_RE.findall(line))
            found.update(_DATA_JOIN_RE.findall(line))
            if not found:
                continue
            kind = _classify_data_line(line)
            snippet = _clip(line, 140)
            for name in found:
                if name not in dir_names:
                    continue
                st = stats[name]
                site = f"{rel}:{lineno}"
                if kind == "write":
                    st["write_total"] += 1
                    st["writer_files"].add(rel)
                    if len(st["writer_sites"]) < 15:
                        st["writer_sites"].append({"site": site, "code": snippet})
                elif kind == "read":
                    st["read_total"] += 1
                    st["reader_files"].add(rel)
                    if len(st["reader_sites"]) < 15:
                        st["reader_sites"].append({"site": site, "code": snippet})
                elif kind == "both":
                    st["both_total"] += 1
                    st["writer_files"].add(rel)
                    st["reader_files"].add(rel)
                    if len(st["writer_sites"]) < 15:
                        st["writer_sites"].append({"site": site, "code": snippet})
                    if len(st["reader_sites"]) < 15:
                        st["reader_sites"].append({"site": site, "code": snippet})
                elif kind == "comment":
                    st["comment_total"] += 1
                    continue
                else:
                    st["ref_total"] += 1
                    st["ref_files"].add(rel)
                    if len(st["ref_sites"]) < 8:
                        st["ref_sites"].append({"site": site, "code": snippet})
    by_name = {d["name"]: d for d in dirs}
    for name, d in by_name.items():
        st = stats[name]
        d["purpose"] = _DATA_PURPOSES.get(name, "未登记用途（待补一句话说明）")
        d["purpose_source"] = "curated_map" if name in _DATA_PURPOSES else "fallback_unmapped"
        d["writers"] = sorted(st["writer_files"])
        d["readers"] = sorted(st["reader_files"])
        d["ref_files"] = sorted(st["ref_files"])
        d["write_count"] = st["write_total"]
        d["read_count"] = st["read_total"]
        d["both_count"] = st["both_total"]
        d["ref_count"] = st["ref_total"]
        d["comment_count"] = st["comment_total"]
        d["writer_sites"] = st["writer_sites"]
        d["reader_sites"] = st["reader_sites"]
        d["ref_sites"] = st["ref_sites"]
    # 兼容旧字段：全仓 bare-name 引用计数（沿用原口径）
    ref = Counter()
    for d in dirs:
        needle = d["name"]
        cnt = 0
        for _rel, _path, src in sources:
            cnt += src.count(needle)
        ref[d["name"]] = cnt
    return {
        "dirs": dirs,
        "ref_counts": dict(ref),
        "dir_count": len(dirs),
        "purpose_covered": sum(1 for d in dirs if d["purpose"] and not d["purpose"].startswith("未登记")),
        "write_read_classified_dirs": sum(1 for d in dirs if d["writers"] or d["readers"]),
        "referenced_dirs": sum(1 for d in dirs if d["writers"] or d["readers"] or d["ref_files"]),
        "no_direct_ref_dirs": sorted(
            d["name"] for d in dirs if not d["writers"] and not d["readers"] and not d["ref_files"]
        ),
        "method": "路径字面量 data/<dir> 或 (\"data\", \"<dir>\") 行级关键词启发式；注释行/本脚本自引用不计入写读",
    }


def scan_modules(root: str, sources=None) -> dict:
    """核心目录模块 import 图（简版，复用 framework_map 思路）。"""
    mods = []
    if sources is None:
        sources = _load_sources(root)
    for rel, path, src in sources:
        top = rel.split("/")[0]
        if top not in CORE_DIRS:
            continue
        imports = sorted(set(re.findall(r"^\s*(?:from|import)\s+([a-zA-Z_][\w\.]*)", src, re.M)))
        mods.append({
            "rel": rel,
            "lines": _line_count(path),
            "imports_local": [i for i in imports if i.split(".")[0] in CORE_DIRS],
        })
    return {"modules": mods, "count": len(mods)}


def build(root: str) -> dict:
    t0 = time.time()
    sources = _load_sources(root)
    data = {
        "meta": {
            "root": os.path.basename(root),
            "generated": time.strftime("%Y-%m-%d %H:%M:%S"),
            "schema_version": "493.447-gsb1-four-ledgers",
        },
        "organs": scan_organs(root, sources=sources),
        "switches": scan_switches(root, sources=sources),
        "events": scan_events(root, sources=sources),
        "data": scan_data(root, sources=sources),
        "modules": scan_modules(root, sources=sources),
    }
    data["meta"]["elapsed_sec"] = round(time.time() - t0, 1)
    return data


def _fmt_list(items, limit: int = 5) -> str:
    items = list(items or [])
    if not items:
        return "-"
    if len(items) <= limit:
        return ", ".join(items)
    return ", ".join(items[:limit]) + f" …(+{len(items) - limit})"


def _md_header(title: str, data: dict) -> list:
    m = data.get("meta", {})
    return [
        f"# 机器账 · {title} v1（493.447 GSB-1）",
        "",
        f"> 生成：{m.get('generated', '')} ｜ 扫描根：{m.get('root', '')} ｜ 耗时：{m.get('elapsed_sec', '')}s "
        f"｜ 生成器：`tools/framework_ledger.py`（只读）",
        "",
    ]


def render_organs_md(data: dict) -> str:
    o = data["organs"]
    lines = _md_header("器官表", data)
    lines += [
        "## 一、规模与口径",
        "",
        "| 维度 | 数量 |",
        "|---|---|",
        f"| 器官文件 | {o['file_count']} |",
        f"| create_organ 硬编码装配文件 | {o['registered_direct']}（{o['instance_count']} 实例 / {o['unique_class_count']} 唯一类） |",
        f"| load_organs_from_dir 目录动态装配文件 | {o['registered_dynamic']}（{', '.join(o['dir_loaded']) or '-'}） |",
        f"| 已注册（装配路径内） | {o['registered_total']} |",
        f"| 未独立注册（离线黑名单+未映射） | {o['unregistered_total']} |",
        f"| 装配分布 | {', '.join(f'{k}={v}' for k, v in o['counts_by_register'].items())} |",
        "",
        f"> {o['legacy_claim_reconciliation']['reconciliation']}",
        "",
        f"## 二、未独立注册文件判定（{o['unregistered_total']} 个，逐个有判定）",
        "",
        "| 文件 | 判定类 | 判定理由 | 职责一句话 |",
        "|---|---|---|---|",
    ]
    for u in o["unregistered_files"]:
        lines.append(f"| `{u['rel']}` | {u['category']} | {u['reason']} | {u['docstring'] or '-'} |")
    lines += [
        "",
        f"## 三、全量器官表（{o['file_count']} 文件）",
        "",
        "| 文件 | 装配 | main 注册名/锚点 | 职责一句话 | emit 事件 | 订阅引用事件 |",
        "|---|---|---|---|---|---|",
    ]
    for f in o["organ_files"]:
        reg = f["register"]
        mr = f.get("main_register")
        if reg == "create_organ" and mr:
            anchor = "; ".join(f"{x['var']}={x['name']}(main.py:{x['line']})" for x in mr.get("instances", [])) or "-"
        elif mr:
            anchor = f"{mr.get('via')}(main.py:{','.join(str(x) for x in mr.get('lines', [])) or '-'})"
        else:
            anchor = "-"
        lines.append(
            f"| `{f['rel']}` | {reg} | {anchor} | {f.get('docstring') or '-'} | "
            f"{_fmt_list(f.get('emits'), 5)} | {_fmt_list(f.get('subscribes'), 5)} |"
        )
    lines += ["", "> emit/订阅事件完整计数见 JSON `organs.organ_files[*].emit_counts/subscribe_counts`。", ""]
    return "\n".join(lines)


def render_events_md(data: dict) -> str:
    e = data["events"]
    lines = _md_header("事件表", data)
    lines += [
        "## 一、规模与死链",
        "",
        "| 维度 | 数量 |",
        "|---|---|",
        f"| 事件类 | {e['event_classes']} |",
        f"| 事件常量 | {e['event_consts']} |",
        f"| 零发射（无 `_emit` 发射点） | {len(e['emit_zero_candidates'])} |",
        f"| 零订阅引用（非 emit 引用点=0） | {len(e['ref_zero_candidates'])} |",
        f"| **死事件（零发射且零订阅引用）** | **{len(e['dead_events'])}** |",
        f"| 已发射但零订阅引用 | {len(e['emit_no_ref_events'])} |",
        f"| 有订阅引用但零发射 | {len(e['ref_no_emit_events'])} |",
        f"| emit 点总数 / 订阅引用点总数 | {e['emit_site_total']} / {e['ref_site_total']} |",
        "",
        f"> 口径：{e['method']}；逐事件完整矩阵（emit_sites/ref_sites）见 JSON `events.matrix`。",
        "",
        f"## 二、死事件清单（零发射且零订阅引用，{len(e['dead_events'])} 个）",
        "",
    ]
    if e["dead_events"]:
        for k, v in e["dead_by_class"].items():
            names = [x.split(".", 1)[1] for x in e["dead_events"] if x.startswith(k + ".")]
            lines.append(f"- **{k}**（{v}）：{', '.join(names)}")
    else:
        lines.append("- （无）")
    lines += ["", f"## 三、零发射清单（{len(e['emit_zero_candidates'])} 个，按类）", ""]
    for k, v in e["zero_emit_by_class"].items():
        names = [x.split(".", 1)[1] for x in e["emit_zero_candidates"] if x.startswith(k + ".")]
        lines.append(f"- **{k}**（{v}）：{', '.join(names)}")
    lines += ["", f"## 四、零订阅引用清单（{len(e['ref_zero_candidates'])} 个）", ""]
    if e["ref_zero_candidates"]:
        lines.append("- " + ", ".join(e["ref_zero_candidates"]))
    else:
        lines.append("- （无）")
    lines += ["", f"## 五、已发射但零订阅引用（{len(e['emit_no_ref_events'])} 个）", ""]
    lines.append("- " + (", ".join(e["emit_no_ref_events"]) if e["emit_no_ref_events"] else "（无）"))
    lines += ["", f"## 六、有订阅引用但零发射（{len(e['ref_no_emit_events'])} 个）", ""]
    lines.append("- " + (", ".join(e["ref_no_emit_events"]) if e["ref_no_emit_events"] else "（无）"))
    lines += ["", "## 七、emit 热点 Top 10", "", "| 事件 | emit 次数 | 订阅引用次数 |", "|---|---|---|"]
    top = list(e["emit_counts"].items())[:10]
    for k, cnt in top:
        lines.append(f"| {k} | {cnt} | {e['ref_counts'].get(k, 0)} |")
    lines.append("")
    return "\n".join(lines)


def render_switches_md(data: dict) -> str:
    s = data["switches"]
    lines = _md_header("开关表", data)
    lines += [
        "## 一、规模与 0 读取候选",
        "",
        "| 维度 | 数量 |",
        "|---|---|",
        f"| ENABLE_* 开关总数 | {s['total']}（True {s['true']} / False {s['false']}） |",
        f"| **0 读取候选（tokenize 代码读取=0）** | **{len(s['dead_candidates'])}** |",
        f"| 旧口径（正则含注释/字符串）0 读取 | {len(s['legacy_regex_zero_read'])} |",
        f"| D2 死标记常量（config 注释） | {len(s['d2_marks'])}（死开关 {len(s['d2_dead_switches'])} / 待实装 {len(s['d2_pending_implement'])}） |",
        "",
        f"> 读取口径：{s['read_method']}（含字符串字面量精确命中，覆盖 getattr/setattr 动态读取）；"
        f"完整 {s['total']} 项开关（默认值/行号/读取点样本/关联批次）见 JSON `switches.switches`。",
        "",
        f"## 二、0 读取候选清单（{len(s['dead_candidates'])} 个）",
        "",
        "| 开关 | 默认 | config 行 | 关联批次 | D2 标记 |",
        "|---|---|---|---|---|",
    ]
    for k in s["dead_candidates"]:
        rec = s["switches"][k]
        d2 = rec.get("d2_mark")
        lines.append(
            f"| `{k}` | {rec['default']} | {rec.get('line')} | {rec.get('related_batch') or '-'} | "
            f"{(d2 or {}).get('category', '-')} |"
        )
    if s["legacy_regex_zero_read"]:
        lines += ["", f"旧口径（含注释/字符串引用）0 读取：{', '.join(f'`{x}`' for x in s['legacy_regex_zero_read'])}"]
    lines += [
        "",
        f"## 三、D2 死标记（config 注释自动解析，{len(s['d2_marks'])} 个）",
        "",
        "| 常量 | config 行 | 分类 | 注释摘要 | 生产读取文件数 | 工具/测试读取文件数 | 0 读取 |",
        "|---|---|---|---|---|---|---|",
    ]
    for rec in s["d2_marks"]:
        lines.append(
            f"| `{rec['name']}` | {rec['line']} | {rec['category']} | {rec['comment']} | "
            f"{len(rec['prod_read_by'])} | {len(rec['tool_read_by'])} | {'是' if rec['read_count'] == 0 else '否'} |"
        )
    lines += ["", f"- D2 死开关：{', '.join(f'`{x}`' for x in s['d2_dead_switches']) or '（无）'}",
              f"- D2 待实装：{', '.join(f'`{x}`' for x in s['d2_pending_implement']) or '（无）'}", ""]
    return "\n".join(lines)


def _fmt_files(files, limit: int = 3) -> str:
    files = list(files or [])
    if not files:
        return "-"
    if len(files) <= limit:
        return ", ".join(f"`{x}`" for x in files)
    return ", ".join(f"`{x}`" for x in files[:limit]) + f" …(+{len(files) - limit})"


def _human_size(n: int) -> str:
    v = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if v < 1024 or unit == "GB":
            return f"{v:.1f}{unit}" if unit != "B" else f"{int(v)}B"
        v /= 1024
    return f"{n}B"


def render_data_md(data: dict) -> str:
    d = data["data"]
    dirs = d["dirs"]
    lines = _md_header("数据表", data)
    lines += [
        "## 一、规模",
        "",
        "| 维度 | 数量 |",
        "|---|---|",
        f"| data 子目录 | {d['dir_count']} |",
        f"| 用途已登记 | {d['purpose_covered']} |",
        f"| 写/读已分类目录 | {d.get('write_read_classified_dirs', 0)} |",
        f"| 有代码引用目录（写读+引用） | {d.get('referenced_dirs', 0)} |",
        f"| 无任何直接代码引用目录 | {len(d['no_direct_ref_dirs'])} |",
        "",
        f"> 写读口径：{d['method']}；逐目录完整写读代码点样本（site+code）见 JSON `data.dirs[*].writer_sites/reader_sites`。",
        "",
        "## 二、逐目录总表（谁写谁读、干什么用）",
        "",
        "| 目录 | 文件数 | 大小 | 用途一句话 | 写入方（代码文件） | 读取方（代码文件） | 引用方（写读未分类） | 写/读/引用代码点 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for rec in sorted(dirs, key=lambda x: -x["bytes"]):
        lines.append(
            f"| `{rec['name']}` | {rec['files']} | {_human_size(rec['bytes'])} | {rec['purpose']} | "
            f"{_fmt_files(rec.get('writers'))} | {_fmt_files(rec.get('readers'))} | "
            f"{_fmt_files(rec.get('ref_files'))} | "
            f"{rec.get('write_count', 0)}/{rec.get('read_count', 0)}/{rec.get('ref_count', 0)} |"
        )
    if d["no_direct_ref_dirs"]:
        lines += ["", f"无任何直接代码引用的目录（可能由配置/外部路径拼接或历史残留）：{', '.join(f'`{x}`' for x in d['no_direct_ref_dirs'])}"]
    lines.append("")
    return "\n".join(lines)


def write_md_files(data: dict, md_dir: str) -> list:
    os.makedirs(md_dir, exist_ok=True)
    outputs = {
        "机器账_器官表_v1.md": render_organs_md(data),
        "机器账_事件表_v1.md": render_events_md(data),
        "机器账_开关表_v1.md": render_switches_md(data),
        "机器账_数据表_v1.md": render_data_md(data),
    }
    written = []
    for fn, content in outputs.items():
        path = os.path.join(md_dir, fn)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        written.append(path)
    return written


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=os.getcwd())
    ap.add_argument("--out", default=None, help="JSON 输出路径（默认 <root>/data/reports/framework_ledger/ledger.json）")
    ap.add_argument("--md-dir", default=None, help="四张 MD 输出目录（默认 <root>/docs/00_总索引）")
    args = ap.parse_args()
    root = os.path.abspath(args.root)
    if not os.path.isdir(root):
        _log(f"[ledger] --root 不存在: {root}")
        return 2
    data = build(root)
    out = os.path.abspath(args.out) if args.out else os.path.join(root, "data", "reports", "framework_ledger", "ledger.json")
    md_dir = os.path.abspath(args.md_dir) if args.md_dir else os.path.join(root, "docs", "00_总索引")
    try:
        os.makedirs(os.path.dirname(out), exist_ok=True)
        with open(out, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(data, fh, ensure_ascii=False)
        md_written = write_md_files(data, md_dir)
    except OSError as _e:
        _log(f"[ledger] 写出失败: {_e}")
        return 1
    m = data["meta"]
    o = data["organs"]
    s = data["switches"]
    e = data["events"]
    d = data["data"]
    unmapped = sum(1 for f in o["organ_files"] if f["register"] == "unmapped")
    offline = sum(1 for f in o["organ_files"] if f["register"] == "offline")
    sys.stdout.write(
        f"[ledger] organs={o['file_count']}files/{o['instance_count']}create_instances/{o['unique_class_count']}classes/"
        f"dir_loaded{o['dir_loaded']}/unmapped{unmapped}/offline{offline}/unregistered{o['unregistered_total']} | "
        f"switches={s['total']}(True{s['true']}/False{s['false']}/dead{len(s['dead_candidates'])}/"
        f"d2marks{len(s['d2_marks'])}) | "
        f"events={e['event_consts']}consts/{e['event_classes']}classes/zeroemit{len(e['emit_zero_candidates'])}/"
        f"zeroref{len(e['ref_zero_candidates'])}/dead{len(e['dead_events'])} | "
        f"data_dirs={len(d['dirs'])} | modules={data['modules']['count']} | {m['elapsed_sec']}s\n"
    )
    sys.stdout.write(f"[ledger] out={out}\n")
    for p in md_written:
        sys.stdout.write(f"[ledger] md={p}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
