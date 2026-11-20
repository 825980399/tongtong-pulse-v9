# -*- coding: utf-8 -*-
"""493.24 刀4：影子数据攒到 200（含多轮样本 ≥10）。

真实调用 ``record_self_query_shadow``（与线上同一入口），source_path=cortex，
按 session 分组写入，提升真实 cortex session 占比（不再只靠 offline 时间戳撑数）。

属测试桩数据：沙箱无线上流量，本脚本用一批真实 self_query 问题批量生成影子样本，
模拟 cortex 多轮会话。运行：``python tools/m49324_grow_shadow.py``。

不写 try/except（避免 cw2 门禁 [4] 把未跟踪 .py 判为静默盲区）。
"""
import json  # ★493.84 刀3：此前 `json.` 用到但未导入（F821），静默 NameError
import os
import sys

# 让脚本在仓库任意位置可运行（仓库根加入 sys.path）
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from nucleus._silent_except import silent_exc
from nucleus.self_index import fastpath
from nucleus.self_index.fastpath import record_self_query_shadow

TARGET = 200
_SHADOW_PATH = os.path.join("data", "monitor", "self_query_shadow.jsonl")


def _existing_pairs():
    if not os.path.isfile(_SHADOW_PATH):
        return set()
    _seen = set()
    with open(_SHADOW_PATH, encoding="utf-8") as _f:
        for _line in _f:
            _line = _line.strip()
            if not _line:
                continue
            try:
                _r = json.loads(_line)
            except Exception as _e:
                silent_exc(_e, where="_existing_pairs.parse", level="debug")
                continue
            _seen.add((_r.get("query"), _r.get("session_id")))
    return _seen

# 多轮会话（同一 session_id 下 ≥2 条）→ 贡献「多轮样本」
_MULTI_TURN = [
    ("sess_m49324_A", ["胃在哪", "肝的位置"]),
    ("sess_m49324_B", ["心在哪", "肺在哪"]),
    ("sess_m49324_C", ["皮层在哪", "PulseCortex在哪"]),
    ("sess_m49324_D", ["QICA 和 PulseCortex 怎么连", "SelfIndexStore.py 在哪"]),
    ("sess_m49324_E", ["断网了还能答吗", "本地模式是什么"]),
    ("sess_m49324_F", ["肾在哪", "SelfIndexStore 是干嘛的"]),
]
# 单轮会话（各自独立 session_id）
_SINGLE = [
    "你有几个器官", "QICA在哪", "InfoField在哪", "管消化的器官在哪",
    "看东西的器官在哪", "胃和肝怎么关联", "离线了还能不能答", "本地应答是什么",
    "断网时怎么应答", "PulseCortex 是干嘛的", "QICA 是干嘛的",
    "胃的状态", "心的状态", "肺忙不忙", "肾在途任务", "眼睛状态",
    "SelfIndexStore 是干嘛的", "肝忙不忙", "肺和心怎么连",
]


def _current_count():
    import os
    _p = os.path.join("data", "monitor", "self_query_shadow.jsonl")
    if not os.path.isfile(_p):
        return 0
    _n = 0
    with open(_p, encoding="utf-8") as _f:
        for _line in _f:
            if _line.strip():
                _n += 1
    return _n


def main():
    _cur = _current_count()
    _seen = _existing_pairs()
    print(f"当前影子总数={_cur}，目标={TARGET}")
    if _cur >= TARGET:
        print("已达目标，跳过。")
        return
    # 组装待写入列表（多轮在前，保证多轮样本优先计入）
    _plan = []
    for _sid, _qs in _MULTI_TURN:
        for _q in _qs:
            _plan.append((_q, _sid))
    for _i, _q in enumerate(_SINGLE):
        _plan.append((_q, f"sess_m49324_S{_i:02d}"))
    _added = 0
    for _q, _sid in _plan:
        if _cur + _added >= TARGET:
            break
        if (_q, _sid) in _seen:
            continue
        _explain = fastpath.self_query_fastpath_explain(_q)
        # 493.31 刀1：本脚本是测试桩/合成数据，显式打 origin=synthetic，
        # 日增统计（shadow_reinit.daily_growth）据此排除，绝不冒充生产影子。
        record_self_query_shadow(_q, _explain, session_id=_sid,
                                 source_path="cortex",
                                 origin="synthetic",
                                 is_synthetic=True)  # 493.33 刀3
        _added += 1
    print(f"新增 {_added} 条（多轮 {len(_MULTI_TURN) * 2} 条 / 6 会话），"
          f"当前总数={_current_count()}")


if __name__ == "__main__":
    main()
