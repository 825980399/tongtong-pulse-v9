# 状态 manifest v2 schema 定稿（493.53 刀6，只文档不实现）

> 依据：烛微 493.53 E12 —— 当前 `state_manifest/1` 是**单对象**结构（`nucleus/state_committer.py:_write_manifest`），
> 一个文件只描述一个状态（`object` 字段固定 `life_state`）。扩 `emotion_state` 时会互相覆盖。
> 本批**只定稿 schema 与迁移步骤，不实现代码**（仍写 v1，不影响现有单测）。

---

## 一、v1 现状（`state_manifest/1`）

```json
{
  "schema": "state_manifest/1",
  "object": "life_state",
  "version": 7,
  "last_seq": 7,
  "sha256": "4062edaf750fb807",
  "ts": 1794843897.684
}
```

- 一个 manifest 文件 = 一个状态对象；
- `version` / `last_seq` / `sha256` 都是**该对象**的；
- 第二个状态接入时必须换文件或换 schema，否则会覆盖彼此。

---

## 二、v2 schema（`state_manifest/2`）

```json
{
  "schema": "state_manifest/2",
  "ts": 1794843897.684,
  "states": {
    "life_state": {
      "version": 7,
      "last_seq": 7,
      "sha256": "4062edaf750fb807",
      "updated_at": 1794843897.684
    },
    "emotion_state": {
      "version": 3,
      "last_seq": 3,
      "sha256": "9fbc2ee0f8bd929f",
      "updated_at": 1794845100.120
    }
  }
}
```

字段语义：

| 字段 | 含义 |
|---|---|
| `schema` | 固定 `"state_manifest/2"` |
| `ts` | manifest 自身最后写入时间 |
| `states.<name>.version` | 该状态最新版本号（单调递增） |
| `states.<name>.last_seq` | 该状态 WAL 最后序号（与 version 同源，保留兼容字段） |
| `states.<name>.sha256` | 该状态 `state` 的稳定摘要（`_checksum`，与 v1 同算法） |
| `states.<name>.updated_at` | 该状态最后提交时间 |

**约束**：
1. 每个状态**只写自己那个键**，不读改写别人的键（避免 A 状态提交时把 B 状态覆盖）；
2. manifest 整体仍用 `tempfile + fsync + os.replace` 原子写，`.bak` 保留上一版；
3. 版本护栏（D4）按 `states.<name>.version` 逐状态判，不再用顶层 version。

---

## 三、v1 → v2 迁移步骤

1. **读取兼容（先做）**：
   - 读到 `schema == "state_manifest/1"` → 归一化为
     `{"states": {"life_state": {version, last_seq, sha256, updated_at: ts}}}`；
   - 读到 `schema == "state_manifest/2"` → 直接按 `states` 取。
   - 该归一化只在内存，供 `recover()` 判护栏，不落盘。

2. **写入切换（后做）**：
   - 当且仅当**第二个状态首次接入**时，写 v2：
     `states = {旧 v1 归一化结果, 新状态: {...}}`；
   - 单状态阶段继续写 v1（等价 v2 的 `life_state` 单键），避免无谓变更；
   - 切换时 `.bak` 保留最后一次 v1，可回滚。

3. **回滚**：
   - 若 v2 读写异常，删除/忽略 `states` 里非 `life_state` 的键即可退化为 v1 语义；
   - 不改 WAL / 状态文件格式（WAL 行仍是单状态 `{object, version, state, checksum}`）。

4. **验收（未来批次）**：
   - 单状态时 `v1 → 归一化 → v2` 往返 sha 不变；
   - 双状态并发提交，两个 `states.<name>.version` 各自单调、互不覆盖；
   - v1 文件被 v2 代码读到时不报错、不丢 `life_state`。

---

## 四、本批边界（明确不做）

- **不实现** `states` 多键读写（`_write_manifest` 仍写 `state_manifest/1`）；
- **不扩** `emotion_state`（仍在 `extra_state` 快照里，未进 StateCommitter）；
- 触发条件：接 `emotion_state` 到 StateCommitter 时才启用 v2（烛微 D2）。
