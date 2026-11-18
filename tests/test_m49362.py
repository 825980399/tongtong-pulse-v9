"""493.62 紧急热修 · read_manifest v1 分支按 object 区分（防 emotion 误读 life 版本）。"""
import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus.state_committer import StateCommitter, _checksum  # noqa: E402


def _v1_manifest(tmp_path, version=13, obj="life_state"):
    _st = {"state": "静默", "ts": 1.0}
    _mf = str(tmp_path / "manifest.json")
    with open(_mf, "w", encoding="utf-8") as _f:
        json.dump({"schema": "state_manifest/1", "object": obj,
                   "version": version, "last_seq": version,
                   "sha256": _checksum(_st), "ts": 1794921971.19}, _f)
    return _mf, _st


def _mk(tmp_path, name, mf, obj="life_state", seed=None):
    _p = str(tmp_path / name)
    if seed is not None:
        with open(_p, "w", encoding="utf-8") as _f:
            json.dump(seed, _f, ensure_ascii=False)
    return StateCommitter(_p, object_name=obj,
                          wal_path=str(tmp_path / (name + ".wal")),
                          manifest_path=mf)


# ── 核心：v1 账本按 object 区分 ──

def test_m49362_life_reads_v1_own_version(tmp_path):
    _mf, _st = _v1_manifest(tmp_path, 13, "life_state")
    _c = _mk(tmp_path, "life.json", _mf, seed={"object": "life_state",
                                              "version": 13, "state": _st})
    assert _c.read_manifest().get("version") == 13, "object 一致必须读到自己的 13"


def test_m49362_emotion_does_not_read_life_version(tmp_path):
    _mf, _ = _v1_manifest(tmp_path, 13, "life_state")
    _c = _mk(tmp_path, "emo.json", _mf, obj="emotion_state")
    _m = _c.read_manifest()
    assert _m.get("version") is None, f"不得误读 life 的 13：{_m}"
    assert _m.get("object") == "emotion_state"
    assert _m.get("schema") == "state_manifest/1"


def test_m49362_real_scenario_no_readonly(tmp_path):
    """真实场景：v1 账本 v13 + life state v13 + emotion 无状态 → 两者都不得 readonly。"""
    _mf, _st = _v1_manifest(tmp_path, 13, "life_state")
    _life = _mk(tmp_path, "life.json", _mf,
                seed={"object": "life_state", "version": 13, "state": _st})
    _emo = _mk(tmp_path, "emo.json", _mf, obj="emotion_state")
    _rl = _life.recover()
    _re = _emo.recover()
    assert _rl.get("readonly") is False, _rl
    assert _rl.get("version") == 13, _rl
    assert _re.get("readonly") is False, _re
    assert _re.get("version") == 0, _re
    # 迁移后 manifest 必须是 v2 双对象，且 life 的 13 不丢
    _mf2 = json.load(open(_mf, encoding="utf-8"))
    assert _mf2["schema"] == "state_manifest/2", _mf2
    assert _mf2["states"]["life_state"]["version"] == 13, _mf2["states"]
    assert _mf2["states"]["emotion_state"]["version"] == 0, _mf2["states"]


def test_m49362_v1_without_object_passthrough(tmp_path):
    """v1 账本没有 object 字段时不误伤（原样返回，兼容老账本）。"""
    _mf = str(tmp_path / "manifest.json")
    with open(_mf, "w", encoding="utf-8") as _f:
        json.dump({"schema": "state_manifest/1", "version": 5,
                   "last_seq": 5, "sha256": "abc"}, _f)
    _c = _mk(tmp_path, "x.json", _mf, obj="emotion_state")
    assert _c.read_manifest().get("version") == 5


# ── 不回归 493.60 刀5：v2 双对象归一化 ──

def test_m49362_v2_multi_object_still_ok(tmp_path):
    _mf = str(tmp_path / "manifest.json")
    _life = StateCommitter(str(tmp_path / "life.json"),
                           wal_path=str(tmp_path / "life.wal"),
                           manifest_path=_mf)
    _life.commit({"a": 1})
    _emo = StateCommitter(str(tmp_path / "emo.json"), object_name="emotion_state",
                          wal_path=str(tmp_path / "emo.wal"), manifest_path=_mf)
    _emo.commit({"emotion": "满足"})
    assert _life.read_manifest()["version"] == 1
    assert _emo.read_manifest()["version"] == 1
    _mf2 = json.load(open(_mf, encoding="utf-8"))
    assert set(_mf2["states"]) == {"life_state", "emotion_state"}
