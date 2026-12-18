# -*- coding: utf-8 -*-
"""补丁验证语义拆分（主线第47批 T1，P0-2 / P2-309）

背景（第46批根因分析 R4）
--------------------------
当前系统把两种**不同语义**合成一个布尔值 ``verified``：

* ``verification.passed=true`` 的语义是 **No-Regression**
  （"改完没弄坏" —— syntax / import / regression 通过）
* ``baseline_errors → post_apply_errors`` 想表达的是 **Problem-Fixed**
  （"问题真的消失了"）

结果："没弄坏"被当成"修好了"上报，60 条补丁中 ``baseline_errors=0`` 占绝大多数，
而 ``claimed_effectiveness`` 仍高达 0.97 —— 这是**自欺欺人**，不是验证。

``nucleus/reasoning/PatchManager.py`` 里更直接：::

    problem_gone=bool(_verify_result.get("passed")),   # ← 复用 No-Regression
    function_ok=bool(_verify_result.get("passed")),

同一个 ``passed`` 同时喂给"问题消失"与"功能正常"，语义合流的**确切位置**在此。

本模块做什么
------------
提供**纯函数**语义拆分，供三处复用：
  1. ``PatchManager`` 应用补丁后写入字段
  2. 历史补丁回填工具
  3. 展示层 / 健康诊断读取真实修复率

设计原则
--------
* **不可判定就是不可判定**：``problem_fixed`` 在无法验证时为 ``None``，
  **绝不默认 True**，也**绝不退化成 0/1**。
* **向后兼容**：原 ``verified`` 保留（= ``no_regression``），标注 deprecated。
* **纯函数、无副作用、无 IO**：便于单测与回填。
"""

from __future__ import annotations

from typing import Any

from nucleus._silent_except import silent_exc

#: 语义拆分后的字段名（统一在此定义，避免各处硬编码）
F_NO_REGRESSION = "no_regression"
F_PROBLEM_FIXED = "problem_fixed"
F_GRANULARITY = "verification_granularity"
F_EFFECTIVENESS = "effectiveness"
F_VERIFIED = "verified"              # deprecated，保留向后兼容
F_SPLIT_VERSION = "verification_split_version"
# ★第51批 T1（P0-2）：主动复现字段（见 nucleus/evolution/patch_active_reprobe.py）
F_REPROBE_VERDICT = "reprobe_verdict"
# ★第306批 刀2：problem_fixed 的**派生原因码**（唯一派生源的可审计落点）
F_PF_REASON = "problem_fixed_reason"
F_PF_PARTIAL = "problem_fixed_partial"

#: 派生原因码 —— 每个 problem_fixed 取值都必须能追到其中之一
PF_TRUE_PASS = "reprobe_true_pass"        # 探针确证目标问题完全消失
PF_FALSE_PASS = "reprobe_false_pass"      # 探针无法复现目标问题（假通过）
PF_INEFFECTIVE = "reprobe_ineffective"    # 探针复现了，但问题没减少
PF_PARTIAL = "reprobe_partial_fix"        # 部分修复（减少未清零）⇒ 不可判定 + partial 标
PF_VERIFY_FAILED = "verification_failed"  # 片段无法解析，探针未跑成
PF_NO_PROBE = "no_probe"                  # 无探针结论（含 not_applicable）⇒ 不可判定
PF_LEGACY = "legacy_unverifiable"         # 探针与文件级基线都不可用（历史遗留）
PF_BASELINE = "baseline_compare"          # 无探针，但文件级基线可对比（legacy 兜底）

#: 验证粒度取值
GRAN_STATIC_ONLY = "static_only"      # 只有静态检查（语法/导入/回归）
GRAN_REPRODUCTION = "reproduction"    # 有基线复现，但无法判定效果
GRAN_EFFECTIVENESS = "effectiveness"  # 可计算真实修复效果
GRAN_ACTIVE_REPROBE = "active_reproduction"  # ★第51批 T1：代码级主动复现（不依赖日志）

SPLIT_VERSION = 1


def _as_int(value: Any) -> int | None:
    """安全转 int；None / 空 / 非法一律返回 None（★不退化成 0）。"""
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    try:
        return int(value)
    except (TypeError, ValueError) as e:
        silent_exc(e, where="nucleus.evolution.patch_verification_split::_as_int L69", level="debug")
        return None


_GRAN_OF_CODE = {
    PF_TRUE_PASS: GRAN_ACTIVE_REPROBE,
    PF_FALSE_PASS: GRAN_ACTIVE_REPROBE,
    PF_INEFFECTIVE: GRAN_ACTIVE_REPROBE,
    PF_PARTIAL: GRAN_REPRODUCTION,
    PF_VERIFY_FAILED: GRAN_STATIC_ONLY,
    PF_NO_PROBE: GRAN_STATIC_ONLY,
    PF_LEGACY: GRAN_STATIC_ONLY,
    PF_BASELINE: GRAN_EFFECTIVENESS,
}


def _baseline_pair(patch: dict[str, Any]) -> tuple[int | None, int | None]:
    """取（修复前, 修复后）错误计数；顶层优先，回退 runtime_verify_result。"""
    _baseline = _as_int(patch.get("baseline_errors"))
    _after = _as_int(patch.get("post_apply_errors"))
    _rvr = patch.get("runtime_verify_result")
    if isinstance(_rvr, dict):
        if _baseline is None:
            _baseline = _as_int(_rvr.get("baseline"))
        if _after is None:
            _after = _as_int(_rvr.get("after_fix"))
    return _baseline, _after


def derive_problem_fixed(patch: dict[str, Any]) -> tuple[bool | None, str]:
    """★第306批 刀2：``problem_fixed`` 的**唯一派生源**。

    全仓唯一真值是 ``reprobe_verdict``（T4 方法级复现探针）；文件级
    ``baseline/post`` 只在**完全没有探针结论**时兜底（历史遗留记录）。

    规则（与烛微 306 前置分析逐条对齐）：

    ==========================  ==================  =========================
    reprobe_verdict             派生值              原因码
    ==========================  ==================  =========================
    true_pass（基线命中 > 0）    True                reprobe_true_pass
    true_pass（基线未命中）      None                no_probe
    false_pass                   False               reprobe_false_pass
    ineffective                  False               reprobe_ineffective
    partial_fix                  **None**（+partial） reprobe_partial_fix
    verification_failed          None                verification_failed
    not_applicable / 缺失        None                no_probe
    无探针 + 基线可对比          bool(after<base)    baseline_compare
    无探针 + 基线不可用          None                legacy_unverifiable
    ==========================  ==================  =========================

    ★不可判定**永远保留 None**，绝不为凑布尔值折叠成 False。
    Returns: ``(value, reason_code)``
    """
    _rp = patch.get(F_REPROBE_VERDICT)
    _hits = _as_int(patch.get("reprobe_baseline_hits"))
    _after_hits = _as_int(patch.get("reprobe_after_hits"))
    if _rp == "true_pass":
        if _hits is not None and _hits > 0 and (_after_hits is None or _after_hits == 0):
            return True, PF_TRUE_PASS
        # ★165批B1 + ★493.384：基线未命中或修复后仍有命中 ⇒ 不得判 True
        if _after_hits is not None and _after_hits > 0:
            return False, PF_INEFFECTIVE
        return None, PF_NO_PROBE
    if _rp == "false_pass":
        return False, PF_FALSE_PASS
    if _rp == "ineffective":
        return False, PF_INEFFECTIVE
    if _rp == "partial_fix":
        return None, PF_PARTIAL
    if _rp == "verification_failed":
        return None, PF_VERIFY_FAILED
    if _rp is not None:
        # "not_applicable" 及未来新增取值：一律按「无探针证据」处理
        return None, PF_NO_PROBE
    # ---- 探针缺失：文件级基线兜底（legacy 记录） ----
    _baseline, _after = _baseline_pair(patch)
    if _baseline is None or not _baseline or _after is None:
        return None, PF_LEGACY
    return bool(_after < _baseline), PF_BASELINE


def _pf_note(code: str, patch: dict[str, Any]) -> str:
    """原因码 → 人读理由（供 verification_split_reason 与报表复用）。"""
    if code == PF_TRUE_PASS:
        return "主动复现：目标问题**完全消失**（复现基线命中）"
    if code == PF_FALSE_PASS:
        return "主动复现：**无法复现**目标问题（假通过）"
    if code == PF_INEFFECTIVE:
        return "主动复现：问题**未减少**（修复无效）"
    if code == PF_PARTIAL:
        return ("主动复现：问题**减少但未清零**（部分修复，按 strict 口径不判已修复，"
                "计为不可判定）")
    if code == PF_VERIFY_FAILED:
        return "主动复现：代码片段无法解析，不可判定"
    if code == PF_BASELINE:
        _b, _a = _baseline_pair(patch)
        return "文件级基线对比：%s → %s（无探针结论，退 legacy 口径）" % (_b, _a)
    if code == PF_LEGACY:
        # 三种「基线不可用」的区别保留原文表述，便于历史报告逐字对照
        _b, _a = _baseline_pair(patch)
        if _b is None:
            return "无修复前基线，无法判定问题是否消失（legacy_unverifiable）"
        if not _b:
            return "修复前基线为 0（未采到真实基线），不可判定（legacy_unverifiable）"
        return "有基线但缺修复后计数，不可判定（legacy_unverifiable）"
    return "无探针结论（not_applicable），不可判定"


def split_verification(patch: dict[str, Any]) -> dict[str, Any]:
    """把一条补丁的验证结果拆成「没弄坏」与「修好了」两件事。

    Args:
        patch: 补丁字典（可含 ``verification`` / ``baseline_errors``
               / ``post_apply_errors`` / ``runtime_verify_result``）。

    Returns:
        ``{no_regression, problem_fixed, verification_granularity,
           effectiveness, verified, verification_split_version, reason}``

        其中：
        * ``no_regression: bool | None`` —— 语法/导入/回归是否通过（"没弄坏"）
        * ``problem_fixed: bool | None`` —— 目标问题是否真消失（"修好了"）；
          **无法验证时为 None**
        * ``verification_granularity: str`` —— 验证粒度
        * ``effectiveness: float | None`` —— 真实修复效果；
          **不可计算时为 None，不再默认 0.97**
    """
    _v = patch.get("verification")
    _v = _v if isinstance(_v, dict) else {}

    # ---------- ① No-Regression（"没弄坏"） ----------
    _passed = _v.get("passed")
    if _passed is None:
        # 没有 verification 结构时，退回旧的 verified 字段
        _passed = patch.get(F_VERIFIED)
    if _passed is None:
        _no_regression = None
        _nr_note = "无静态/回归验证结果"
    else:
        _no_regression = bool(_passed)
        _nr_note = ("静态与回归验证通过" if _no_regression
                    else "静态或回归验证未通过")

    # ---------- ② Problem-Fixed（"修好了"） ----------
    # 基线优先取顶层，回退 runtime_verify_result.baseline
    _baseline, _after = _baseline_pair(patch)

    # ★第306批 刀2：**唯一派生源** —— 本函数不再自带分支，值/原因码全从
    #   `derive_problem_fixed()` 取（评估器与台账层调的是同一个函数）。
    _problem_fixed, _pf_code = derive_problem_fixed(patch)
    _gran = _GRAN_OF_CODE.get(_pf_code, GRAN_STATIC_ONLY)
    _pf_text = _pf_note(_pf_code, patch)

    _LEGACY_PF_BRANCH = False

    # ---------- ③ effectiveness ----------
    if _baseline and _after is not None:
        _eff = (_baseline - _after) / float(_baseline)
        # 允许负值（越修越坏）；上限 1.0
        _eff = max(-1.0, min(1.0, _eff))
    else:
        _eff = None

    return {
        F_NO_REGRESSION: _no_regression,
        F_PROBLEM_FIXED: _problem_fixed,
        F_PF_REASON: _pf_code,
        F_PF_PARTIAL: _pf_code == PF_PARTIAL,
        F_GRANULARITY: _gran,
        F_EFFECTIVENESS: _eff,
        F_VERIFIED: _no_regression,      # deprecated：等于 no_regression
        F_SPLIT_VERSION: SPLIT_VERSION,
        "reason": f"{_nr_note}；{_pf_text}",
    }


def apply_split(patch: dict[str, Any]) -> dict[str, Any]:
    """把拆分结果**原地写入**补丁字典（并返回拆分结果）。

    ★不删除任何既有字段 —— 向后兼容优先。
    """
    _r = split_verification(patch)
    for _k in (F_NO_REGRESSION, F_PROBLEM_FIXED, F_PF_REASON, F_PF_PARTIAL,
               F_GRANULARITY, F_EFFECTIVENESS, F_VERIFIED, F_SPLIT_VERSION):
        patch[_k] = _r[_k]
    patch["verification_split_reason"] = _r["reason"]
    return _r


def is_deprecated_verified(patch: dict[str, Any]) -> bool:
    """该补丁的 ``verified`` 是否为「deprecated 语义」（即应改用 no_regression）。"""
    return F_SPLIT_VERSION in patch


def backfill(patches: list[dict[str, Any]],
             apply: bool = True) -> dict[str, Any]:
    """对一批补丁执行语义拆分回填，返回统计报告。

    Args:
        patches: 补丁列表（就地修改）。
        apply:   True 写入字段；False 只统计（dry-run）。

    Returns:
        ``{total, no_regression_true/false/none,
            problem_fixed_true/false/none,
            granularity_dist, real_fix_rate, fixable_rate,
            old_claimed_rate, effectiveness_values}``

        ★ ``real_fix_rate`` = ``problem_fixed=True`` / **可判定补丁数**
          （第85批 相关任务 改口径：不可判定的 None **移出分母**，
           否则指标会被永久压低到接近 0）
        ★ ``old_claimed_rate`` = 旧口径（verified=true）/ 总数 —— 用于对比虚高幅度
    """
    _n = len(patches)
    _nr = {True: 0, False: 0, None: 0}
    _pf = {True: 0, False: 0, None: 0}
    _gran: dict[str, int] = {}
    _effs: list[float] = []

    for _p in patches:
        if not isinstance(_p, dict):
            continue
        # 旧口径（回填前先记）
        _old = bool(((_p.get("verification") or {}) if isinstance(
            _p.get("verification"), dict) else {}).get("passed")) \
            or bool(_p.get(F_VERIFIED))
        _r = split_verification(_p)
        if apply:
            for _k in (F_NO_REGRESSION, F_PROBLEM_FIXED, F_PF_REASON,
                       F_PF_PARTIAL, F_GRANULARITY, F_EFFECTIVENESS,
                       F_VERIFIED, F_SPLIT_VERSION):
                _p[_k] = _r[_k]
            _p["verification_split_reason"] = _r["reason"]
        _nr[_r[F_NO_REGRESSION]] = _nr.get(_r[F_NO_REGRESSION], 0) + 1
        _pf[_r[F_PROBLEM_FIXED]] = _pf.get(_r[F_PROBLEM_FIXED], 0) + 1
        _g = _r[F_GRANULARITY]
        _gran[_g] = _gran.get(_g, 0) + 1
        if _r[F_EFFECTIVENESS] is not None:
            _effs.append(_r[F_EFFECTIVENESS])
        if _old:
            pass  # 统计在下方 old_claimed 累加
    _old_claimed = sum(1 for _p in patches
                       if isinstance(_p, dict)
                       and (bool((_p.get("verification") or {}).get("passed"))
                            if isinstance(_p.get("verification"), dict)
                            else bool(_p.get(F_VERIFIED))))

    # ★M85-3（第85批 相关任务 / D84-2）：不可判定（None）的补丁**移出分母**。
    #   它们既不证明"修好了"也不证明"没修好"，留在分母只会把指标永久压低
    #   （实测 64 条里 62 条 problem_fixed=None → 旧口径恒 ≈0%）。
    #   同时用 verifiable_rate / verifiable_count 单独展示"有多少是可判定的"。
    _verifiable = _pf.get(True, 0) + _pf.get(False, 0)
    return {
        "total": _n,
        "no_regression": {"true": _nr.get(True, 0), "false": _nr.get(False, 0),
                          "none": _nr.get(None, 0)},
        "problem_fixed": {"true": _pf.get(True, 0), "false": _pf.get(False, 0),
                          "none": _pf.get(None, 0)},
        "granularity_dist": _gran,
        "real_fix_rate": (round(_pf.get(True, 0) / _verifiable, 4)
                          if _verifiable
                          else (None if not patches else 0.0)),
        "verifiable_rate": round(_verifiable / _n, 4) if _n else 0.0,
        "verifiable_count": _verifiable,
        "old_claimed_rate": round(_old_claimed / _n, 4) if _n else 0.0,
        "effectiveness_mean": (round(sum(_effs) / len(_effs), 4)
                               if _effs else None),
        "effectiveness_count": len(_effs),
    }


def real_fix_rate(patches: list[dict[str, Any]]) -> float | None:
    """**真实**修复率 = ``problem_fixed is True`` / **可判定补丁数**。

    ★取代旧的「基于 verified 的修复率」。
    ★第85批 相关任务（D84-2）：不可判定（``None``）的补丁**分子分母都不计**——
    留在分母只会让指标永久接近 0，无助于判断本地修复能力的真实水平。
    """
    if not patches:
        return None
    _n = sum(1 for _p in patches if isinstance(_p, dict))
    if not _n:
        return None
    _ok = 0
    _known = 0
    for _p in patches:
        if not isinstance(_p, dict):
            continue
        # ★第306批 刀2：与评估器**同源**——一律重派生，不读存储值。
        #   唯一例外是人工修正锁定（problem_fixed_corrected），那是显式裁决。
        if _p.get("problem_fixed_corrected") or _p.get(F_PF_REASON):
            # 已带原因码 ⇒ 本派生源已算过（评估器输出层就是这种形态）；
            # 直接采信，避免对「已剥离探针字段的投影 dict」重算出另一套数。
            _pf = _p.get(F_PROBLEM_FIXED)
        else:
            _pf = derive_problem_fixed(_p)[0]
        if _pf is True:
            _ok += 1
            _known += 1
        elif _pf is False:
            _known += 1
    # ★M85-3（第85批 相关任务 / D84-2）：分母 = 可判定补丁数（True + False）；
    #   无可判定样本时返回 0.0（不返回 0/0 的 NaN，也不虚报满分）。
    # ★180刀5（星轨裁定 #1）：非空但全 None（_known==0）的"无可判定样本"统一返回 0.0 而非 None，
    #   与 backfill() 同口径契约一致（契约 0.0）。
    return round(_ok / _known, 4) if _known else 0.0


def is_genuine_reverify(patch: dict[str, Any]) -> bool:
    """★B2（164批 T-补丁真修复率回填未改值-1）：延迟复验是否具备 genuine 判定依据。

    延迟复验以「修复时间戳 ``fixed_at`` 之后重采的错误数」作为问题是否消失的证据。
    若补丁**没有 genuine 修复时间戳** (``fixed_at`` 为空/0)，则
    ``_count_errors_for_location(since=0)`` 恒为 0 —— 会伪造"已修复"并把真修复率
    虚标到 100%（实测 8/54=14.81%），且同秒被反复改写（F-3 的 20:27:46 现象）。

    此类「零验证样本」**不应进入修复判定**：本函数返回 ``False`` 时，调用方须
    将其标为 undecidable 并 parked，而非写入 ``runtime_verified=True`` /
    ``problem_fixed=True``。

    纯函数、无副作用、无 IO；不新增 try/except（异常上抛给调用方既有边界）。
    """
    return bool(patch.get("fixed_at"))


def display_label(patch: dict[str, Any]) -> str:
    """展示层标签：区分「无回归」与「修复效果未验证」。

    返回形如：
      * ``"✅ 无回归 · ✅ 问题已修复"``
      * ``"✅ 无回归 · ❓ 修复效果未验证"``
      * ``"❌ 存在回归"``
    """
    _nr = patch.get(F_NO_REGRESSION)
    _pf = patch.get(F_PROBLEM_FIXED)
    if _nr is None and _pf is None and F_SPLIT_VERSION not in patch:
        _r = split_verification(patch)
        _nr, _pf = _r[F_NO_REGRESSION], _r[F_PROBLEM_FIXED]

    _head = ("✅ 无回归" if _nr is True
             else "❌ 存在回归" if _nr is False
             else "⚪ 未做回归验证")
    if _nr is False:
        return _head
    _tail = ("· ✅ 问题已修复" if _pf is True
             else "· ❌ 问题仍在" if _pf is False
             else "· ❓ 修复效果未验证")
    return _head + " " + _tail

# _m51_t1_wire
def is_split_override_locked(patch: dict[str, Any]) -> bool:
    """★165批B1：幂等保护判定。

    当补丁带 ``problem_fixed_corrected`` 修正标记为真时，应用闭环
    （``PatchManager.apply_all_pending``）不得覆写其 ``problem_fixed``
    判定（防止回填 / 人工修正后被自动复算覆写回错误值）。

    Returns:
        bool: 为真表示**跳过** ``apply_split`` 写回。
    """
    return bool(patch.get("problem_fixed_corrected"))


def audit_verdict_consistency(history) -> tuple[int, list[str]]:
    """★165批B1：同-verdict 一致性校验。

    遍历 history，若补丁存储的 ``problem_fixed`` 与按当前 split 规则重算的
    结果不一致，计入不一致（暴露此前「同 true_pass 落 True(43)/None(11) 两值」
    的静默问题）。

    Returns:
        tuple: ``(inconsistent_count, sample_ids)`` —— 不一致条数 + 示例
        补丁 id（最多 10 条）。
    """
    _inc = 0
    _samples = []
    for _p in (history or []):
        if not isinstance(_p, dict):
            continue
        _stored = _p.get(F_PROBLEM_FIXED)
        _expected = split_verification(_p).get(F_PROBLEM_FIXED)
        if _stored != _expected:
            _inc += 1
            if len(_samples) < 10:
                _samples.append(str(_p.get("id", ""))[:12])
    return _inc, _samples
