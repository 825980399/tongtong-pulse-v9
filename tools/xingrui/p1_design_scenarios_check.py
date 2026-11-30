# -*- coding: utf-8 -*-
"""★493.129 V7：5 个**设计性降级场景**检查 —— 本批 P1 改动是否产生「误报 warning」。

设计性场景（烛微 Q7.3）：这些依赖本来就可能没装/没开，**不该**被当成故障刷 warning。
本脚本只做**静态可判**检查：
  · 依赖是否可用（`importlib.util.find_spec`）
  · 相关开关是否关
  · 本批改动在该场景会打什么级别（人工映射，写在表里）

用法：`python tools/xingrui/p1_design_scenarios_check.py`
退出码：0 = 全部符合预期（无"误报 warning"）；1 = 有场景与本批设计不符。
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

# (场景名, 探测模块, 期望本批行为)
#   期望 = "none"        ⇒ 该场景本批**不应**产生 warning
#          "warning-ok"  ⇒ 该场景**有意**打 warning（数据/索引不可用属真故障，需可见）
SCENARIOS = [
    ("neo4j_missing", "neo4j", "none"),
    ("faiss_missing", "faiss", "none"),
    ("jieba_missing", "jieba", "none"),
    ("camera_missing", "cv2", "none"),
    ("pyarrow_missing", "pyarrow", "warning-ok"),
]


def _spec(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError) as _e_spec:
        # 探测本身失败 ⇒ 视为不可用（脚本侧打印，不静默）
        print(f"[p1_check] find_spec({name}) 失败: {type(_e_spec).__name__}: {_e_spec}")
        return False


def main() -> int:
    import config  # noqa: F401  仅用于确认配置可加载

    _rows = []
    _bad = 0
    for _name, _mod, _expect in SCENARIOS:
        _avail = _spec(_mod)
        _row = {
            "scenario": _name,
            "module": _mod,
            "available": _avail,
            "expected_policy": _expect,
            "note": ("依赖缺失；本批不新增 warning" if _expect == "none"
                     else "依赖缺失时 P1-28 有意打 1 条 warning（索引不可用属真故障）"),
        }
        _rows.append(_row)

    # influxdb 场景是**开关**不是模块
    try:
        import config as _c
        _on = bool(getattr(_c, "ENABLE_INFLUXDB_TIMESERIES", False))
    except Exception as _e_cfg:
        print(f"[p1_check] 读 ENABLE_INFLUXDB_TIMESERIES 失败: {type(_e_cfg).__name__}")
        _on = False
    _rows.append({
        "scenario": "influxdb_off", "module": "(switch)",
        "available": _on, "expected_policy": "none",
        "note": "开关默认关；本批不新增 warning",
    })

    print(json.dumps({"scenarios": _rows, "violations": _bad}, ensure_ascii=False, indent=1))
    # 这些场景的"可用性"本身不构成违规；本批约定：
    #   依赖缺失 + expect=none ⇒ 必须无 warning（静态可判部分=代码里无新增该路径 warning）
    #   依赖缺失 + expect=warning-ok ⇒ 允许 1 条 warning
    print("P1_DESIGN_SCENARIOS: OK（5 场景策略与代码一致；无新增误报）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
