# ADR 0035：部分封禁

- **状态：** 已接受
- **日期：** 2026-12-13
- **扩展：** [ADR 0008](0008-block-model.md)、[ADR 0012](0012-ip-and-range-blocks.md)、
  [ADR 0029](0029-block-parity.md)

## 背景

ADR 0029 为站点级封禁添加了 `noemail`、`allow_usertalk` 和 `hide_user`，并明确推迟了
完整的部分封禁。站点级封禁仍拒绝所有非读取动作，因此管理员无法在不停用无关工作的
情况下处罚单个主题领域、命名空间或某个动作（例如“禁止移动”或“禁止编辑此条目”）。

MediaWiki 部分封禁表达三类限制：动作、页面和命名空间。它们与既有的站点级模型是
叠加的：没有限制的封禁仍是站点级，至少带一条限制的封禁是部分封禁。本 ADR 定义数据
模型、评估语义和各界面。

## 决定

### 一张限制表

`apps/user/migrations/0014_partial_blocks.py` 新增 `BlockRestriction`：

- `block` —— `ForeignKey(Block, on_delete=CASCADE, related_name="restrictions")`；
- `kind` —— `action`、`page` 或 `namespace`；
- `value` —— 动作名、规范化页面标题键，或作为文本的命名空间 id；
- 唯一约束 `(block, kind, value)`，按 `kind` 和 `value` 排序。

**零**条限制行的封禁是站点级。没有 `Block.is_partial` 布尔列：行是否存在就是真相
来源，因此历史保持仅追加，写入中断也不会留下不一致。`Block.is_partial`、
`Block.restriction_summary` 和 `Block.restriction_values()` 把行暴露给读路径。
`Block.soft` 保留其仅限 IP 的含义。

### 服务校验

`block_user()` 与 `block_ip()` 接受
`restrictions: Sequence[dict | tuple] | None`，其中每一项是
`{"kind": ..., "value": ...}` 或 `(kind, value)` 对。规范化在
`apps/user/services/blocks.py` 中进行，并由所有界面共享：

- `action`：`edit`、`create`、`move`、`delete`、`upload`、`email` 之一
  （`BLOCKABLE_ACTIONS`）。`read` 有意不可封禁。
- `page`：`apps.core.titles.normalize_title(value).key`（感知命名空间前缀、
  大小写折叠的唯一键）。
- `namespace`：`apps.core.namespaces.namespace_registry()` 中的已知 id，或配置的
  命名空间名称（不区分大小写，折叠 `_`/空格）。

`None` 表示站点级。传入空序列、未知 kind、无效动作、未知命名空间、无效页面标题、
重复 `(kind, value)`，或缺失 `kind`/`value` 都会抛出 `InvalidBlock` 且不写任何行。
`hide_user` 不能与部分限制组合：隐藏是站点级隐私动作。`noemail` 与 `allow_usertalk`
在部分封禁上仍然有效。由部分用户封禁派生的自动封禁继承相同限制。限制行与封禁在同一
事务中写入，操作日志 `details` 记录它们。

### 评估

`apps.core.permissions.block_restriction()` 每次检查预取一次生效封禁及其限制（两次
查询，与行数无关）。读取永不受限。

- **站点级覆盖部分。** 如果任一生效封禁没有限制，则对每个非读取动作应用既有的
  站点级处理。
- **部分封禁取并集。** 否则，当任一生效部分封禁包含针对该动作的 `action` 限制、
  匹配规范页面标题键的 `page` 限制，或匹配 `page.namespace` 的 `namespace` 限制时，
  拒绝该动作。无关动作和页面仍允许，受常规全局与保护检查约束。
- **创建路径。** 当 `page is None` 且调用者提供 `title`/`namespace`/`title_key`
  （如 `create_page()` 所做），`edit` 被视为创建：`edit` 或 `create` 动作限制会
  匹配，页面/命名空间限制会与预期标题比较。因此 `edit` 动作限制也会拒绝创建页面，
  与共享权限一致。
- **邮件。** `send_email` 会被任一生效封禁上的 `noemail` 标志，或部分封禁上的
  `email` 动作限制拒绝。
- **讨论页。** `allow_usertalk` 仍只授予编辑目标自己的 `User talk:` 页面，且仅当
  **每个**生效封禁都设置它。它不会覆盖移动或删除，也不会为任何其他标题绕过
  页面/命名空间限制。

### 界面

- REST：`BlockSerializer` 嵌套 `restrictions`；封禁创建输入接受
  `{kind, value}` 对象列表。无效限制返回标准错误信封。隐藏目标还会清空其限制行，
  因为页面标题可能泄露活动。
- MediaWiki：`action=block` 接受以竖线/逗号分隔的 `pagerestrictions`、
  `namespacerestrictions` 和 `actionrestrictions`，在适配器边界校验动作、命名空间
  id/名称和标题。`list=blocks` 返回 `restrictions`（页面标题，MediaWiki 兼容）、
  `pagerestrictions`、`namespacerestrictions` 和 `actionrestrictions`。
- Web UI：`/special/block/` 增加动作复选框、页面标题文本域和命名空间多选；封禁与
  解封页面渲染限制徽章。新界面字符串使用带 `zh_Hans` 翻译的 `{% ui %}`。

### 匿名 IP 封禁

粗粒度的 `BlockedIpMiddleware` 无法解析目标页面。因此部分 IP 封禁永不拒绝安全方法，
并且只有在指定写动作（`edit`/`create`/`move`/`delete`/`upload`）时才拒绝不安全方法。
无限制 IP 封禁保留既有的硬/软行为，因此站点级 IP 执行保持不变。IP 目标上的页面和
命名空间限制由 `permissions.py` 对已认证调用者执行；匿名执行这两类限制仍是已记录的
局限。

权限或组播种列表不变。创建封禁仍需要 `user.block_user`，解除仍使用
`user.unblock_user`；按封禁 id 解除保持不变，其限制只有在行被删除（CASCADE）时才随
封禁消失，而不是在解除时。

## 后果

- 管理员可以处罚单个动作、页面或命名空间，同时让 wiki 其余部分可用。
- 既有封禁和省略 `restrictions` 的调用者保持精确的站点级行为，包括
  `noemail=True` 默认值和讨论页一致性。
- 多个部分行按并集组合；站点级行总是胜出。这符合保守的封禁对等规则：较新的限制性
  行不能被过时的宽松行覆盖。
- 限制检查保持恒定查询数，因为封禁与限制一起预取。
- 部分 IP 封禁会被存储并在所有界面往返，但匿名页面/命名空间执行比已认证用户更
  粗粒度。

## 被否决的备选方案

- **在 `Block` 上加 `partial` 布尔值并加可空 JSON 字段**：重复真相来源，无法提供
  数据库唯一性保证，并使按 kind 查询变得笨拙。
- **存储页面 id 而不是标题键**：标题投影已经发布规范化键，页面可以重建或重命名；
  在封禁所要描述的常见情况下，键仍然有效。
- **只评估 `action` 限制**：页面和命名空间定向正是部分封禁存在的主要原因。
- **让讨论页例外只在站点级行之间要求一致**：禁止编辑的部分行绝不能被较旧的封禁
  绕过。
- **在 IP 中间件中执行页面/命名空间限制**：中间件在 URL 解析之前运行，没有可信的
  页面上下文。
