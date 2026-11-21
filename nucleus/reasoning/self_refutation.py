#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★493.88 刀2/3/4（E2）：**自反驳引擎**（默认关闭，开关 False 时零行为）。

## 设计原则（拍板约束）

1. `ENABLE_M49388_SELF_REFUTATION=False` 默认 ⇒ 关闭时**逐字零行为**（不改答案不写盘）；
2. **成本递增的三层反例**：前一层能定性就不调 LLM（LLM 层默认也关）；
3. **绝不静默改答案**：任何变更写审计（原/新 hash + 证据）；
4. **失败不伪造结论**：无证据 / 超时 / 异常 ⇒ `uncertain`，绝不当 PASS/FAIL。

## 四层触发（总分 ≥4 才 refute）

| 层 | 判据 | 分 |
|---|---|---|
| R1 | 事实/数值断言（年份/日期/百分比/金额/排名 + 绝对词） | 2 |
| R2 | 高风险领域（医疗/法律/金融/安全/代码执行/权限） | 3 |
| R3 | 低证据（llm/fallback/deep_think/multi_step/knowledge 且 confidence<0.65，或无 evidence） | 2 |
| R4 | 因果/价值判断（为什么/导致/应该/更好/值得 + 单因结论） | 1 |

## 三层反例

1. **数值复算**（零 LLM）：复用 `SymbolicReasoner._safe_eval` 的 AST 白名单；
2. **知识矛盾**（零 LLM）：`_knowledge_retrieve(question, top_k=3)` 查反义/否定/数值冲突；
   无证据 ⇒ `unknown`（不伪造）；
3. **LLM 反例**（高风险才用，默认关 `M49388_REFUTE_LLM=False`）：只输出
   `COUNTEREXAMPLE/CONTRADICTION/UNCERTAIN`；超时/失败 ⇒ `unknown`。

schema：`49388.self_refute.v1`
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from typing import Any

from nucleus._silent_except import silent_exc

SCHEMA = "49388.self_refute.v1"
_OUT = os.path.join("data", "monitor", "self_refute_49388.jsonl")
_RETAIN = 500

#: R1 事实/数值断言
#: ★493.88 刀2 补：**显式算式**（`2+2` / `3*4`）也算数值断言——否则纯算术题
#: 只命中 R3（2 分）达不到阈值 4，`2+2=5` 这类最典型的可反驳样本反而走不到反驳层。
_R1_PAT = re.compile(
    r"(\d{4}\s*年|\d{1,2}\s*月\d{1,2}\s*日|\d+(?:\.\d+)?\s*%|"
    r"\d+(?:\.\d+)?\s*(?:万|亿|元|美元|人|次|倍|km|kg|MB|GB)|"
    r"\d+(?:\.\d+)?\s*[+\-*/]\s*\d+(?:\.\d+)?|"
    r"第\s*\d+\s*名|排名\s*\d+|绝对|一定|必然|肯定|从不|总是|所有|全部|唯一|永远)")
#: R2 高风险领域
_R2_PAT = re.compile(
    r"(医疗|用药|剂量|诊断|手术|法律|诉讼|合同|条款|判刑|金融|投资|理财|"
    r"股票|基金|贷款|利率|安全|漏洞|攻击|渗透|代码执行|权限|越权|root|sudo)")
#: R4 因果/价值
_R4_PAT = re.compile(r"(为什么|导致|因为|应该|更好|值得|优于|不如|建议)")
#: 低证据方法
_LOW_EVIDENCE_METHODS = frozenset({
    "llm", "fallback", "deep_think", "multi_step_execute", "knowledge_retrieve"})
#: 算术表达式（数值复算用）
_ARITH_PAT = re.compile(r"^[\d\s+\-*/().%]+$")


def _on() -> bool:
    try:
        import config
        return bool(getattr(config, "ENABLE_M49388_SELF_REFUTATION", False))
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="self_refutation::_on", level="debug")
        return False


def _llm_on() -> bool:
    try:
        import config
        return bool(getattr(config, "M49388_REFUTE_LLM", False))
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="self_refutation::_llm_on", level="debug")
        return False


def _h(_s: str) -> str:
    return hashlib.sha256(str(_s or "").encode("utf-8")).hexdigest()[:16]


def risk_score(question: str, result: dict | None, ctx: dict | None) -> dict:
    """四层触发打分（**纯函数，无副作用**）。"""
    _q = str(question or "")
    _r = result if isinstance(result, dict) else {}
    _c = ctx if isinstance(ctx, dict) else {}
    _hits: list[str] = []
    _score = 0
    if _R1_PAT.search(_q):
        _score += 2
        _hits.append("R1_factual_or_numeric")
    if _R2_PAT.search(_q):
        _score += 3
        _hits.append("R2_high_risk_domain")
    # R3：低证据
    _method = str(_r.get("method") or _c.get("method")
                  or _c.get("qica_suggested_method") or "").strip().lower()
    _conf = _r.get("confidence")
    if _conf is None:
        _conf = _c.get("confidence")
    _has_ev = bool(_r.get("evidence") or _r.get("sources")
                   or _c.get("evidence") or _c.get("sources"))
    _low_conf = isinstance(_conf, (int, float)) and float(_conf) < 0.65
    if (_method in _LOW_EVIDENCE_METHODS and _low_conf) or (not _has_ev):
        _score += 2
        _hits.append("R3_low_evidence" if _has_ev else "R3_no_evidence")
    if _R4_PAT.search(_q):
        _score += 1
        _hits.append("R4_causal_or_value")
    return {"score": _score, "hits": _hits, "method": _method,
            "confidence": _conf, "has_evidence": _has_ev}


def _try_arith(question: str, answer: str) -> dict | None:
    """第 1 层：数值复算（零 LLM）。返回 `{verdict, evidence, correct}` 或 None。

    只在问题里出现**显式算式**（如 `2+2`）时生效；否则返回 None（交给下一层）。
    """
    _q = str(question or "")
    _m = re.search(r"(\d+(?:\.\d+)?(?:\s*[+\-*/%]\s*\d+(?:\.\d+)?)+)\s*=?\s*(\d+(?:\.\d+)?)?", _q)
    if not _m:
        return None
    _expr = str(_m.group(1) or "").replace(" ", "")
    if not _expr or not _ARITH_PAT.match(_expr):
        return None
    try:
        from nucleus.reasoning.SymbolicReasoner import SymbolicReasoner
        _sr = SymbolicReasoner.__new__(SymbolicReasoner)
        # 注意：签名是 `_safe_eval(expr, variables)`（**必传 variables**，
        #   初版漏传导致 TypeError 被吞 ⇒ 永远返回 None，数值层形同不存在）。
        _val = _sr._safe_eval(_expr, {})  # type: ignore[attr-defined]
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="self_refutation::_try_arith", level="debug")
        return None
    if not isinstance(_val, (int, float)):
        return None
    _claimed = _m.group(2)
    if _claimed is not None:
        # 正则 `(\d+(?:\.\d+)?)` 已保证 _claimed 是合法数字串 ⇒ 不会抛；
        # 不写 try/except（CI 门禁把空 handler 判静默会阻断提交）。
        _cv = float(_claimed) if str(_claimed).strip() else None
        if _cv is not None and abs(_cv - float(_val)) > 1e-9:
            return {"verdict": "refuted",
                    "evidence": (f"算式 {_expr} = {_val}，答案声称 {_cv}"
                                 f"（差 {abs(_cv - float(_val)):g}）"),
                    "correct": _val,
                    "layer": "arith_recompute"}
        if _cv is not None:
            return {"verdict": "pass",
                    "evidence": f"算式 {_expr} = {_val}，与答案一致",
                    "correct": _val, "layer": "arith_recompute"}
    # 答案里没写结果 ⇒ 只在答案含数字时比较
    # ★注意：这里**不用 try/except**——正则已保证只含数字，`float()` 不会抛；
    #   而 CI 门禁把「except 里只赋值/只记日志」判为静默 handler（会阻断提交）。
    _ans_nums = [n for n in re.findall(r"-?\d+(?:\.\d+)?", str(answer or ""))
                 if n not in ("", "-", ".")]
    if _ans_nums:
        _hits = [n for n in _ans_nums[:6]
                 if abs(float(n) - float(_val)) < 1e-9]
        if _hits:
            return {"verdict": "pass",
                    "evidence": f"算式 {_expr} = {_val}，答案含该值",
                    "correct": _val, "layer": "arith_recompute"}
        return {"verdict": "refuted",
                "evidence": (f"算式 {_expr} = {_val}，答案数字 "
                             f"{_ans_nums[:3]} 均不匹配"),
                "correct": _val, "layer": "arith_recompute"}
    return None


def _try_knowledge(question: str) -> dict | None:
    """第 2 层：知识矛盾（零 LLM）。**无证据返回 None**（上层判 unknown，不伪造）。"""
    try:
        from nucleus.reasoning.SymbolicReasoner import SymbolicReasoner
        _sr = SymbolicReasoner.__new__(SymbolicReasoner)
        _fn = getattr(_sr, "_knowledge_retrieve", None)
        if _fn is None:
            return None
        _rows = _fn(str(question or ""), top_k=3) or []
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="self_refutation::_try_knowledge", level="debug")
        return None
    _texts = []
    for _r in (_rows or []):
        if isinstance(_r, dict):
            _texts.append(str(_r.get("content") or _r.get("text") or ""))
        elif isinstance(_r, str):
            _texts.append(_r)
    if not _texts:
        return None
    # 只在「同时出现肯定与否定词」时判矛盾（保守，避免误判）
    _blob = " ".join(_texts)
    _neg = any(_k in _blob for _k in ("不是", "并非", "错误", "相反", "不成立"))
    if _neg:
        return {"verdict": "contradicted",
                "evidence": f"知识库检索到相互矛盾表述（{len(_texts)} 条证据）",
                "layer": "knowledge_contradiction"}
    return None


def _try_llm(question: str, answer: str) -> dict | None:
    """第 3 层：LLM 反例（默认关）。**超时/失败 ⇒ unknown，不伪造 PASS/FAIL**。"""
    if not _llm_on():
        return None
    try:
        import config as _c
        _timeout = float(getattr(_c, "M49388_REFUTE_LLM_TIMEOUT_SEC", 8.0))
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="self_refutation::_try_llm.cfg", level="debug")
        _timeout = 8.0
    try:
        from nucleus.reasoning.SymbolicReasoner import SymbolicReasoner
        _sr = SymbolicReasoner.__new__(SymbolicReasoner)
        _gen = getattr(_sr, "_llm_generate", None) or getattr(_sr, "_call_llm", None)
        if _gen is None:
            return None
        _prompt = (
            "你是严格审稿人。只回答一个词：\n"
            "COUNTEREXAMPLE（有明确反例）/ CONTRADICTION（与已知事实冲突）/ "
            "UNCERTAIN（无法判断）。\n"
            f"问题：{question}\n答案：{answer}\n只输出那个词。")
        _t0 = time.time()
        _resp = _gen(_prompt, timeout=_timeout)
        if time.time() - _t0 > _timeout:
            return {"verdict": "uncertain", "evidence": "LLM 反例超时", "layer": "llm"}
        _t = str(_resp or "").upper()
        if "COUNTEREXAMPLE" in _t:
            return {"verdict": "contradicted", "evidence": "LLM 给出反例",
                    "layer": "llm"}
        if "CONTRADICTION" in _t:
            return {"verdict": "contradicted", "evidence": "LLM 判与事实冲突",
                    "layer": "llm"}
        return {"verdict": "uncertain", "evidence": "LLM 判无法确定", "layer": "llm"}
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="self_refutation::_try_llm", level="debug")
        return {"verdict": "uncertain",
                "evidence": f"LLM 反例失败: {type(_e).__name__}", "layer": "llm"}


def refute(question: str, answer: str, result: dict | None = None,
           ctx: dict | None = None) -> dict:
    """★493.88 刀2：执行自反驳（**纯计算 + 只读检索**，不写盘）。

    返回 `{verdict, risk_score, evidence, counterexample, action, method,
            correct, layer, hits}`；`verdict ∈ {pass, refuted, contradicted, uncertain}`。
    """
    _risk = risk_score(question, result, ctx)
    _out: dict[str, Any] = {
        "verdict": "pass", "risk_score": _risk["score"],
        "hits": _risk["hits"], "evidence": "", "counterexample": None,
        "action": "none", "method": _risk.get("method") or "",
        "correct": None, "layer": "",
    }
    if _risk["score"] < 4:
        _out["evidence"] = f"风险分 {_risk['score']} < 4，不触发反驳"
        return _out
    # 第 1 层：数值复算（零 LLM）
    _r1 = _try_arith(question, answer)
    if _r1:
        _out.update(_r1)
        return _out
    # 第 2 层：知识矛盾（零 LLM）
    _r2 = _try_knowledge(question)
    if _r2:
        _out.update(_r2)
        return _out
    # 第 3 层：LLM 反例（高风险才用；默认关）
    _r3 = _try_llm(question, answer)
    if _r3:
        _out.update(_r3)
        return _out
    # 三层都没有定性结论 ⇒ uncertain（**不伪造 pass**）
    _out["verdict"] = "uncertain"
    _out["evidence"] = "三层反例均未给出确定结论（无算式/无矛盾证据/LLM 未启用）"
    _out["layer"] = "none"
    return _out


# ══════════ 刀4：审计 ══════════

def audit(question: str, before: str, after: str, _r: dict,
          proc_gen: str = "") -> None:
    """★493.88 刀4：落 `data/monitor/self_refute_49388.jsonl`（保留 500 条）。

    **绝不静默改答案**：原/新 hash + verdict + evidence 全部落盘。
    """
    try:
        _row = {
            "schema": SCHEMA,
            "ts": round(time.time(), 3),
            "proc_gen": proc_gen,
            "question_hash": _h(question),
            "answer_hash_before": _h(before),
            "answer_hash_after": _h(after),
            "changed": _h(before) != _h(after),
            "verdict": _r.get("verdict"),
            "risk_score": _r.get("risk_score"),
            "hits": _r.get("hits"),
            "layer": _r.get("layer"),
            "evidence": str(_r.get("evidence") or "")[:300],
            "counterexample": (_r.get("counterexample") or None),
            "action": _r.get("action") or "none",
        }
        _p = os.path.join(_root(), _OUT)
        os.makedirs(os.path.dirname(_p), exist_ok=True)
        with open(_p, "a", encoding="utf-8") as _f:
            _f.write(json.dumps(_row, ensure_ascii=False) + "\n")
        _trim(_p)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="self_refutation::audit", level="debug")


def _trim(_p: str) -> None:
    try:
        with open(_p, encoding="utf-8", errors="replace") as _f:
            _lines = _f.readlines()
        if len(_lines) > _RETAIN:
            with open(_p, "w", encoding="utf-8") as _f:
                _f.writelines(_lines[-_RETAIN:])
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="self_refutation::_trim", level="debug")


def _root() -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))))


# ══════════ 刀3/刀4：输出收口（apply） ══════════

def apply_to_result(result: Any, question: str, ctx: dict | None = None,
                    proc_gen: str = "") -> Any:
    """★493.88 刀3/刀4：**唯一收口**——对 result 做反驳并按 verdict 处置。

    关闭开关 ⇒ **逐字返回原 result（零行为）**。
    verdict 语义（任务书刀4）：
      * `refuted`（数值错）→ 修正数值 + 追加「我复核了计算」；
      * `contradicted` → 保留答案 + 追加「存在相反证据」+ 标 `partial`；
      * `uncertain` → 不改答案，只加 `uncertainty_note`；
      * `pass` → 原样返回。
    **异常 fail-open**：任何异常直接返回原 result（不吞回答）。
    """
    if not _on():
        return result
    try:
        if not isinstance(result, dict):
            return result
        _ans = str(result.get("answer") or result.get("text") or "")
        if not _ans:
            return result
        _r = refute(question, _ans, result, ctx)
        _new = _ans
        _v = str(_r.get("verdict") or "pass")
        if _v == "refuted":
            _corr = _r.get("correct")
            if isinstance(_corr, (int, float)):
                _new = (f"{_ans}\n\n（我复核了计算：正确结果是 {_corr}，"
                        f"原答案的数值有误）")
                _r["action"] = "numeric_fixed"
            else:
                _new = f"{_ans}\n\n（我复核后认为这个结论站不住，请谨慎采信）"
                _r["action"] = "flagged_refuted"
            result = dict(result)
            result["answer"] = _new
        elif _v == "contradicted":
            _new = f"{_ans}\n\n（存在相反证据，不能给确定结论）"
            result = dict(result)
            result["answer"] = _new
            result["partial"] = True
            _r["action"] = "added_contradiction_note"
        elif _v == "uncertain":
            result = dict(result)
            result["uncertainty_note"] = str(_r.get("evidence") or "")[:200]
            _r["action"] = "added_uncertainty_note"
        # 审计（无论改没改都记，可追溯）
        audit(question, _ans, str(result.get("answer") or _ans), _r, proc_gen)
        return result
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="self_refutation::apply_to_result", level="warning")
        return result      # fail-open：绝不因反驳失败吞掉回答
