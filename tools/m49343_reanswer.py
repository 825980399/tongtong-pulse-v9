#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.43 刀1：测评答案改由生产链路产生（重采 1115 的 10 条）。

口径（每条写 `answer_source ∈ {local, llm, offline, none}`）：
  1. **local**：`nucleus.self_index.fastpath.self_query_fastpath_explain`（生产 fastpath，零副作用）
  2. **llm**：fastpath 未命中时，走**生产渠道**（`config.REMOTE_API_CHANNELS`）+ **中性 system prompt**
     （绝不再用 493.35 的「医学/人体解剖助手」prompt）
  3. **offline**：生产离线兜底（`offline_local`）——仅当 fastpath/LLM 都不可用
  4. **none**：以上皆无答案（如实标注，不编造）

回写 `data/monitor/eval_review_20261115.jsonl` 的 `actual_answer` / `answer_source`；
旧 `human_label`（针对医学答案的判定）作废，置 pending。

用法：`python tools/m49343_reanswer.py [--limit 10]`
"""
import argparse
import json
import os
import sys
from collections import Counter

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config  # noqa: E402
import nucleus.ssrf_guard as sg  # noqa: E402
from nucleus._silent_except import silent_exc  # noqa: E402
from nucleus.self_index.fastpath import self_query_fastpath_explain  # noqa: E402

_REVIEW = os.path.join(_ROOT, "data", "monitor", "eval_review_20261115.jsonl")
#: ★493.43：中性 prompt（**非**医学助手），避免重演 493.35 的口径污染。
_SYSTEM_BASE = (
    "【身份与边界】你是曈曈，一个数字生命体（框架 PulseNet）。"
    "能答：自身器官结构/状态、模块关系/位置、事件订阅、离线本地能力。"
    "不能答：没有的运行效果/因果推理/实时健康数值。\n"
    "【自我快照】{snapshot}\n"
    "【答题规则】问位置给代码路径；问状态给运行态；问关系给模块图边；"
    "找不到就说「没有这个模块」；不确定就说不知道，不编造。"
)


def _build_snapshot():
    """★493.45 刀4：从 self_index/organs_runtime 结构化生成自我快照（不手写）。"""
    try:
        from nucleus.self_index.store import SelfIndexStore
        _o = SelfIndexStore().organs_runtime() or {}
        _orgs = [str(x.get("name")) for x in (_o.get("organs") or []) if x.get("name")]
        return f"器官数 {len(_orgs)}；前10：{'、'.join(_orgs[:10])}。"
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49343_reanswer.snapshot", level="debug")
        return "器官数据暂不可用。"


def _system() -> str:
    return _SYSTEM_BASE.format(snapshot=_build_snapshot())
_CH = "zhipu"
_BACKUP = ["zhipu-glm-47", "modelscope-qwen-plus", "zhipu-47-flash", "modelscope"]


def _channel_by_name(name):
    for _c in config.REMOTE_API_CHANNELS.get("default_channels", []):
        if isinstance(_c, dict) and _c.get("name") == name:
            return _c
    return None


def _call_llm(query: str, name: str):
    _c = _channel_by_name(name)
    if not _c:
        return None, f"no channel {name}"
    _url, _key, _model = _c.get("api_url"), _c.get("api_key"), _c.get("model")
    if not (_url and _key and _model):
        return None, f"channel {name} 缺 url/key/model"
    _body = json.dumps({
        "model": _model,
        "messages": [
            {"role": "system", "content": _system()},
            {"role": "user", "content": query},
        ],
        "max_tokens": 200,
    }).encode("utf-8")
    _ok, _resp = sg.safe_http_json(
        _url, method="POST", data=_body,
        headers={"Authorization": f"Bearer {_key}", "Content-Type": "application/json"},
        timeout=60,
    )
    if not _ok:
        return None, f"http_fail: {str(_resp)[:120]}"
    try:
        return str(_resp["choices"][0]["message"]["content"]).strip(), None
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49343_reanswer.parse", level="debug")
        return None, f"parse_fail: {_e}"


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.43 刀1 生产链路重采")
    _ap.add_argument("--limit", type=int, default=0)
    _ns = _ap.parse_args()
    _rows = [json.loads(l) for l in open(_REVIEW, encoding="utf-8") if l.strip()]
    if _ns.limit:
        _rows = _rows[:_ns.limit]
    _out = []
    for _r in _rows:
        _q = str(_r.get("query") or "")
        _ex = {}
        try:
            _ex = self_query_fastpath_explain(_q)
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="m49343_reanswer.fastpath", level="debug")
        _ans = _ex.get("answer")
        _src = "local"
        if not _ans:
            for _n in [_CH] + _BACKUP:
                _a, _e2 = _call_llm(_q, _n)
                if _a:
                    _ans, _src = _a, "llm"
                    break
            if not _ans:
                try:
                    from nucleus.self_index import offline_local as _ol
                    _a3, _c3 = _ol.local_basic_template(_q)
                    if _a3:
                        _ans, _src = _a3, "offline"
                except Exception as _e:  # noqa: BLE001
                    silent_exc(_e, where="m49343_reanswer.offline", level="debug")
            if not _ans:
                _ans, _src = "", "none"
        _r["actual_answer"] = _ans
        _r["answer_source"] = _src
        # 旧 human_label 针对医学答案，作废置 pending（新答案待重评）
        _r["human_label"] = ""
        _r["reviewed"] = False
        _r["review_state"] = "pending"
        _r["note"] = f"493.43 生产链路重采({_src})；旧医学答案判定作废"
        _out.append({"id": _r.get("id"), "query": _q, "source": _src,
                     "action": _ex.get("action_id"), "answer": str(_ans)[:120]})
    _tmp = _REVIEW + ".tmp"
    with open(_tmp, "w", encoding="utf-8") as _f:
        for _r in _rows:
            _f.write(json.dumps(_r, ensure_ascii=False) + "\n")
    os.replace(_tmp, _REVIEW)
    _cnt = Counter(x["source"] for x in _out)
    print(f"[m49343] sources={dict(_cnt)}")
    for _x in _out:
        _preview = str(_x["answer"])[:80].encode("gbk", errors="replace").decode("gbk")
        print(f"  {_x['id']} | {_x['source']} | {_x['action']} | {_preview}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
