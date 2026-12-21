# -*- coding: utf-8 -*-
import pytest

from nucleus import knowledge_paths as KP
from nucleus import semantic_frame_v2 as SF
from organs.brain import PulseAllAssistanceContract as C
from nucleus.qica.IntentChannels import ALL_INTENTS, INTENT_DEFAULT_PATHS, INTENT_TO_METHOD


def _cls(paths, method="knowledge_retrieve"):
    return {"intent_type": "知识查询", "suggested_method": method,
            "knowledge_paths": paths, "confidence": 0.8,
            "semantic_mapping_version": "v1_20261219"}


def _method_enum():
    return tuple(dict.fromkeys(INTENT_TO_METHOD.values()))


def _contract_arbitrate(paths):
    p = C.build_semantic_proposal(
        correlation_id="cid-path", local_value_before={"intent": "知识查询",
            "method": "knowledge_retrieve", "paths": ["/知识"], "confidence": 0.2},
        llm_result={"intent": "概念解释", "confidence": 0.8,
                    "method": "knowledge_retrieve", "paths": paths}, now=1.0)
    return C.arbitrate_semantic_proposal(p, intent_enum=list(ALL_INTENTS),
                                         method_enum=_method_enum())


def _frame(paths):
    return SF.build_semantic_frame(raw_text="分析你的推理逻辑缺陷", cid="cid-path",
                                   classification=_cls(paths), now=1.0)


def test_paths_legal_intent_defaults():
    # T01-T13：INTENT_DEFAULT_PATHS 全部路径展开（真实26意图/12路径）
    assert set(INTENT_DEFAULT_PATHS) == set(ALL_INTENTS) and len(ALL_INTENTS) == 26
    _all = []
    for it in ALL_INTENTS:
        _ps = list(INTENT_DEFAULT_PATHS[it])
        _orig = list(_ps)
        f = SF.build_semantic_frame(raw_text="你最近在学习什么", cid=f"c-{it}",
                                    classification=_cls(_ps), now=1.0)
        assert f and "would_reject_reason" not in f, it
        assert _ps == _orig  # 旧 knowledge_paths 输入/原值不被改写
        assert set(f["compat"]) == {"qica_intent", "route_key_8", "suggested_method",
                                    "confidence", "semantic_mapping_version"}
        _all.extend(_ps)
    _uniq = list(dict.fromkeys(_all))
    assert len(_uniq) >= 12
    for p in _uniq:
        assert KP.valid_path(p) is True, p
        assert _contract_arbitrate([p]) == (True, ""), p


def test_paths_legal_new_roots():
    # T14-T20：新规范根与代表叶路径
    for p in ("/综合", "/自我理解/代码", "/自我理解/器官别名/肝", "/社会",
              "/时间", "/推导/自主推导/", "/反思/认知反思/"):
        assert KP.valid_path(p) is True, p
        f = _frame([p])
        assert f and "would_reject_reason" not in f, p
        assert _contract_arbitrate([p]) == (True, ""), p


def test_paths_illegal_boundaries():
    # N01-N12 + 超长合法前缀：帧层/共享层/契约层全拒
    bads = ["/不存在", "/知识x", "/知识/../自我", "/知识//创新", "",
            ["/知识", 1], ["/知识", "/技术", "/自我", "/综合"], "/" + "x" * 130,
            "/对话管理", "/自我认知", "知识", "/Knowledge", "/知识/" + "x" * 130]
    for b in bads:
        _p = b if isinstance(b, list) else [b]
        assert not all(KP.valid_path(x) for x in _p) or len(_p) > KP.MAX_PATHS or (
            isinstance(b, list) and any(not isinstance(x, str) for x in b)), b
        _orig_in = list(_p)
        _cls_orig = _cls(_p)
        f = SF.build_semantic_frame(raw_text="分析你的推理逻辑缺陷", cid="c-bad",
                                    classification=_cls_orig, now=1.0)
        assert f and f.get("would_reject_reason") == "paths_not_whitelisted", b
        assert "paths" not in f["compat"]
        assert set(f["compat"]) == {"qica_intent", "route_key_8", "suggested_method",
                                    "confidence", "semantic_mapping_version"}
        assert _cls_orig["knowledge_paths"] == _orig_in  # 旧字段不动
        llm_paths = b if isinstance(b, list) else (b if b != "知识" else "知识")
        assert _contract_arbitrate(llm_paths)[0] is False, b
    # 代表边界逐一显式断言（N01-N12 口径）
    for p in ("/不存在", "/知识x", "/知识/../自我", "/知识//创新", "", "/" + "x" * 130,
              "/对话管理", "/自我认知", "知识", "/Knowledge", "/知识/" + "x" * 130):
        assert KP.valid_path(p) is False, p
    assert _frame(["/知识", 1]).get("would_reject_reason") == "paths_not_whitelisted"
    assert _frame(["/知识", "/技术", "/自我", "/综合"]).get("would_reject_reason") == "paths_not_whitelisted"
    assert _frame("知识").get("would_reject_reason") == "paths_not_whitelisted"
    # 超长合法前缀（旧截断漏洞）必须拒，不靠截断放行
    _long = "/知识/" + "x" * 130
    assert len(_long) > KP.MAX_PATH_LEN
    assert KP.valid_path(_long) is False
    assert _frame([_long])["would_reject_reason"] == "paths_not_whitelisted"
    assert _contract_arbitrate([_long]) == (False, "paths_not_whitelisted")


def test_c2_llm_overflow_rejected_and_rollback():
    # LLM 枚举外 paths：契约拒绝并留痕，compat 仍 5 键，旧 knowledge_paths 保持本地原值
    _local_paths = ["/知识", "/技术"]
    _cls_d = _cls(_local_paths)
    f = SF.build_semantic_frame(raw_text="分析你的推理逻辑缺陷", cid="c2",
                                classification=_cls_d, now=1.0)
    assert f and "would_reject_reason" not in f
    assert _cls_d["knowledge_paths"] == _local_paths
    llm = {"intent": "概念解释", "confidence": 0.9, "method": "knowledge_retrieve",
           "paths": ["/不存在"]}
    p = C.build_semantic_proposal(
        correlation_id="c2", local_value_before={"intent": "知识查询",
            "method": "knowledge_retrieve", "paths": list(_local_paths), "confidence": 0.2},
        llm_result=llm, now=1.0)
    ok, why = C.arbitrate_semantic_proposal(p, intent_enum=list(ALL_INTENTS),
                                            method_enum=_method_enum())
    assert ok is False and why == "paths_not_whitelisted" and why in C.REJECT_REASONS
    assert p["proposal"]["path_suggestion"]["paths"] == ["/不存在"]  # 帧/提案级留痕
    assert p["reject_reason"] == ""  # 契约 builder 原样，原因由仲裁返回
    # C2 帧级：LLM 越界路径若用于构建帧同样留 would_reject_reason 不改 compat
    f_llm = SF.build_semantic_frame(raw_text="分析你的推理逻辑缺陷", cid="c2-llm",
                                    classification=_cls(["/不存在"]), now=1.0)
    assert f_llm.get("would_reject_reason") == "paths_not_whitelisted"
    assert set(f_llm["compat"]) == {"qica_intent", "route_key_8", "suggested_method",
                                    "confidence", "semantic_mapping_version"}


def test_v8_legal_paths_not_miskilled_and_cross_consistency():
    # V8：合法 11 根代表在共享层/帧层/契约层一致放行；非法保留根两层都拒
    reps = ("/身份/自我", "/知识", "/知识/创新", "/技术", "/技术/架构", "/自我",
            "/自我/架构", "/本能", "/社会", "/自我理解/代码", "/综合", "/时间",
            "/反思/认知反思/", "/推导/自主推导/")
    for p in reps:
        assert KP.valid_path(p) is True
        f = _frame([p])
        assert f and "would_reject_reason" not in f, p
        assert _contract_arbitrate([p]) == (True, ""), p
    for rp in KP.DESIGN_RESERVED_PATH_ROOTS:
        assert KP.valid_path(rp) is False
        assert _frame([rp])["would_reject_reason"] == "paths_not_whitelisted"
        assert _contract_arbitrate([rp]) == (False, "paths_not_whitelisted")
    # normalize_path 纯函数/不改入参/尾斜杠与 "/" 口径
    _list = ["/知识/创新/"]; _dict = {"p": "/知识/创新/"}
    assert KP.normalize_path(_list) is None and _list == ["/知识/创新/"]
    assert KP.normalize_path(_dict) is None and _dict == {"p": "/知识/创新/"}
    assert KP.normalize_path("/知识/创新/") == "/知识/创新"
    assert KP.normalize_path("/") == "/" and KP.valid_path("/") is False
    assert KP.normalize_path("  /技术/  ") == "/技术"
    assert KP.normalize_path("/知识//创新/") == "/知识//创新"  # 不折叠双斜杠
    assert KP.normalize_path("/知识/../自我/") == "/知识/../自我"  # 不解析 ..
    assert KP.valid_path("/知识//创新") is False and KP.valid_path("/知识/../自我") is False
    # 两处校验已导入同一真源（无本地第二实现）
    import inspect
    assert "def _valid_path" not in inspect.getsource(SF)
    assert "def _valid_path" not in inspect.getsource(C)
    assert not hasattr(SF, "ALLOWED_PATH_PREFIXES")
    assert KP.CANONICAL_PATH_ROOTS == ("/身份", "/知识", "/技术", "/自我", "/本能",
                                       "/社会", "/自我理解", "/综合", "/时间", "/反思", "/推导")
    assert KP.DESIGN_RESERVED_PATH_ROOTS == ("/对话管理", "/自我认知")
    assert KP.MAX_PATHS == 3 and KP.MAX_PATH_LEN == 120
