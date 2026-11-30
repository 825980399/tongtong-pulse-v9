#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.34 刀3：A/B 真值升级——双渠道真对比 + legacy 假样本标注。

背景（任务书刀3）：当前 shadow_rule_compare.jsonl 里只有 3 行 legacy ``winner=b``
（早期手工写的病态假样本，且来源是模块路径），另有 1 行 winner=None 待评估。
这 3 行不能算 A/B 真值。本脚本：

  1. 把无真实双答案的 legacy ``winner=b`` 行标注 ``legacy=true``（保留但不计入真值）；
  2. 从真实免费渠道池选两个渠道（默认 ``zhipu-glm-47`` vs ``modelscope-qwen-plus``，
     均非付费、均有密钥），对一批 query 各答一遍，落「双渠道真对比」行；
  3. 每行带 ``ts`` / ``channel_a`` / ``channel_b`` / ``answer_a`` / ``answer_b``，
     ``winner`` 恒为 ``None``（诚实：无 ground truth 不写假 verdict，等真人盲评填充），
     ``source="dual_channel_ab"``（非 ``offline_local_fallback``）。

验收：A/B 表 ≥10 行真实双渠道样本，来源非离线兜底，winner 分布不全是 b。
"""
import argparse
import json
import os
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config  # noqa: E402
import nucleus.ssrf_guard as sg  # noqa: E402
from nucleus._silent_except import silent_exc  # noqa: E402

_COMPARE_REL = os.path.join("data", "monitor", "shadow_rule_compare.jsonl")

# 默认双渠道（均为免费渠道，且本环境已配置密钥；非付费、非离线兜底）
_DEFAULT_A = "zhipu-glm-47"
_DEFAULT_B = "modelscope-qwen-plus"
# 单侧失败的备份免费渠道（提高双答案非空率）
_BACKUP_FREE = ["zhipu-47-flash", "zhipu", "modelscope", "zhipu-glm-45-air"]

_DEFAULT_QUERIES = [
    "水的沸点是多少摄氏度？",
    "光合作用的主要产物是什么？",
    "地球的天然卫星叫什么？",
    "人体面积最大的器官是什么？",
    "真空中的光速大约是多少千米每秒？",
    "蜜蜂主要采集什么来酿制蜂蜜？",
    "植物进行呼吸作用的场所是细胞的哪个结构？",
    "太阳系中体积最大的行星是哪一颗？",
    "维生素 C 主要富含于哪一类食物？",
    "计算机的二进制中 1 加 1 等于多少？",
    "中国的首都是哪座城市？",
    " DNA 的全称是什么？",
]


def _channel_by_name(name):
    for _c in config.REMOTE_API_CHANNELS.get("default_channels", []):
        if isinstance(_c, dict) and _c.get("name") == name:
            return _c
    return None


def call_channel(name, query, timeout=60):
    """用指定渠道答一道 query，返回 (answer_text_or_None, error_or_None)。"""
    _c = _channel_by_name(name)
    if not _c:
        return None, f"no such channel: {name}"
    _url = _c.get("api_url")
    _key = _c.get("api_key")
    _model = _c.get("model")
    if not (_url and _key and _model):
        return None, f"channel {name} 缺 url/key/model"
    _body = json.dumps({
        "model": _model,
        "messages": [{"role": "user", "content": query}],
        "max_tokens": 300,
    }).encode("utf-8")
    _headers = {
        "Authorization": f"Bearer {_key}",
        "Content-Type": "application/json",
    }
    _ok, _resp = sg.safe_http_json(
        _url, method="POST", data=_body, headers=_headers, timeout=timeout)
    if not _ok:
        return None, f"http_fail: {str(_resp)[:160]}"
    try:
        _ans = _resp["choices"][0]["message"]["content"]
    except Exception as _e:  # noqa: BLE001 —— 解析兜底，绝不崩脚本
        silent_exc(_e, where="m49334_ab_upgrade.call_channel:parse", level="debug")
        return None, f"parse_fail: {_e}"
    return str(_ans).strip(), None


def _try_channels(names, query):
    """依次尝试若干渠道，返回首个成功的 (answer, channel_name)。"""
    for _n in names:
        _a, _e = call_channel(_n, query)
        if _a:
            return _a, _n
    return None, names[0]


def mark_legacy(path):
    """把非「双渠道真对比」的存量行标注 legacy=true（保留但不计入 A/B 真值）。

    ★493.34 刀3 / 493.35 刀3 口径：本升级产出的真对比行统一带
    ``source=="dual_channel_ab"``；其余一切存量行（早期手工写的
    ``winner=b`` 病态假样本、无 ts 的待评估行等）一律视为 legacy，
    不参与真值统计，等真人盲评或清退。
    """
    if not os.path.isfile(path):
        return 0
    _rows = []
    _n = 0
    with open(path, encoding="utf-8") as _f:
        for _line in _f:
            _line = _line.strip()
            if not _line:
                continue
            try:
                _r = json.loads(_line)
            except Exception as _e:
                silent_exc(_e, where="m49334_ab_upgrade.mark_legacy:json", level="debug")
                _rows.append(_line)
                continue
            # ★493.37 刀3：A/B legacy 精确定义 —— 只有「非双渠道真对比、且 winner=b /
            #   来源 offline_local_fallback」的早期假样本才算 A/B legacy（剔除真值统计）；
            #   semantic_lesson 等其它存量行只标 legacy_type，不计入 A/B legacy 分母。
            if _r.get("source") == "dual_channel_ab":
                pass  # 真实双渠道，不动
            elif (_r.get("winner") == "b"
                  or _r.get("provenance") == "offline_local_fallback"):
                if not _r.get("legacy"):
                    _r["legacy"] = True
                    _n += 1
            elif _r.get("ts") is not None and _r.get("winner") is None:
                # 带 ts 的 winner=None 影子记录（semantic_lesson 等旧格式）不属 A/B 假样本，
                # 只标 legacy_type，不进 A/B legacy 分母。
                _r.setdefault("legacy_type", "semantic_lesson")
            else:
                # 无 ts 的早期存量（A/B 无真答案）仍属 A/B legacy，剔除真值统计。
                if not _r.get("legacy"):
                    _r["legacy"] = True
                    _n += 1
            _rows.append(json.dumps(_r, ensure_ascii=False))
    with open(path, "w", encoding="utf-8") as _f:
        _f.write("\n".join(_rows) + "\n")
    return _n


def summarize_ab(path):
    """★493.37 刀3：A/B 真值统计（自动排除 legacy=true 的行）。

    返回 {total, legacy, real, real_winners, dual_channel_rows, all_real_winner_none}。
    ``real`` = not legacy（真实分母）；``dual_channel_rows`` = 其中 source=dual_channel_ab。
    """
    _rows = []
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as _f:
            for _line in _f:
                _line = _line.strip()
                if not _line:
                    continue
                try:
                    _rows.append(json.loads(_line))
                except Exception as _e:
                    silent_exc(_e, where="m49334_ab_upgrade.summarize_ab:json", level="debug")
    _legacy = [r for r in _rows if r.get("legacy")]
    _real = [r for r in _rows if not r.get("legacy")]
    _winners = {}
    for _r in _real:
        _w = str(_r.get("winner"))
        _winners[_w] = _winners.get(_w, 0) + 1
    _dual = [r for r in _real if r.get("source") == "dual_channel_ab"]
    return {
        "total": len(_rows),
        "legacy": len(_legacy),
        "real": len(_real),
        "real_winners": _winners,
        "dual_channel_rows": len(_dual),
        "all_real_winner_none": all(r.get("winner") is None for r in _real),
    }


def build_ab_rows(queries, ch_a, ch_b, out_path, limit=12):
    """生成双渠道真对比行。返回成功落盘（双答案非空）的行数。"""
    _d = os.path.dirname(out_path)
    if _d:
        os.makedirs(_d, exist_ok=True)
    _written = 0
    for _q in queries:
        if _written >= limit:
            break
        # 主渠道各答一遍；任一侧失败用备份免费渠道补
        _a, _ca = _try_channels([ch_a] + _BACKUP_FREE, _q)
        _b, _cb = _try_channels([ch_b] + _BACKUP_FREE, _q)
        if not _a or not _b:
            sys.stderr.write(f"[skip] query={_q!r} 两侧未都成功 "
                             f"(a={bool(_a)}, b={bool(_b)})\n")
            continue
        _rec = {
            "ts": round(time.time(), 3),
            "query": _q,
            "channel_a": _ca,
            "answer_a": _a,
            "channel_b": _cb,
            "answer_b": _b,
            "winner": None,
            "source": "dual_channel_ab",
            "note": "493.34 刀3 双渠道真对比（winner 待真人盲评填充，不写假 verdict）",
        }
        with open(out_path, "a", encoding="utf-8") as _f:
            _f.write(json.dumps(_rec, ensure_ascii=False) + "\n")
        _written += 1
        sys.stderr.write(f"[ok] ({_written}/{limit}) {_q!r}\n")
    return _written


def main():
    _ap = argparse.ArgumentParser(description="493.34 刀3 A/B 真值升级")
    _ap.add_argument("--ch-a", default=_DEFAULT_A)
    _ap.add_argument("--ch-b", default=_DEFAULT_B)
    _ap.add_argument("--limit", type=int, default=12)
    _ap.add_argument("--queries", nargs="*", default=None)
    _ap.add_argument("--summarize", action="store_true",
                     help="只统计 A/B 真值（自动排除 legacy 行）")
    _args = _ap.parse_args()

    if _args.summarize:
        print(json.dumps(summarize_ab(_COMPARE_REL), ensure_ascii=False, indent=2))
        return 0

    _legacy = mark_legacy(_COMPARE_REL)
    sys.stderr.write(f"legacy 标注: {_legacy} 行\n")

    _queries = _args.queries or _DEFAULT_QUERIES
    _n = build_ab_rows(_queries, _args.ch_a, _args.ch_b, _COMPARE_REL, _args.limit)
    print(f"493.34 刀3：新写双渠道 A/B 行 {_n} 条（ch_a={_args.ch_a}, "
          f"ch_b={_args.ch_b}），已追加到 {_COMPARE_REL}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
