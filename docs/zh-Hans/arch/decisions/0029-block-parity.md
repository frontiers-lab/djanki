# ADR 0029：封禁对等标志、讨论页例外与隐藏用户

- **状态：** 已接受
- **日期：** 2026-12-13
- **扩展：** [ADR 0008](0008-block-model.md)、[ADR 0012](0012-ip-and-range-blocks.md)
- **计划：** `docs/superpowers/plans/2026-12-13-followups.md`（Workstream B）

## 背景

封禁模型已经覆盖带历史、过期、自动封禁和软性（仅编辑）IP 模式的站点级用户、IP 与
网段封禁。仍有三个 MediaWiki 封禁选项缺失：

- `noemail` —— 被封禁账户此前无法使用 wiki 中介邮件，但封禁行没有办法表达这一决定，
  因此无法按封禁放宽；
- `allowusertalk` —— 每个被封禁账户都失去了在自己的讨论页上申诉的能力；
- `hideuser` —— 封禁日志和列表总是暴露被封禁的用户名。

解除封禁也要求指定目标；当同一目标有多个生效封禁时，检查封禁行的管理员无法精确解除
那一行，也没有基于数字封禁 ID 的路由。`Block` 行没有用于隐藏操作的权限门控，而
before-action 钩子契约（`block.create`/`block.lift`）虽已声明却没有接线。

## 决定

### 一次迁移，三个标志

`apps/user/migrations/0012_block_parity_flags.py` 新增：

- `noemail`（`BooleanField`，默认 **True**）。该默认值保留了历史规则：对已有行以及
  未显式决定的新行，站点级封禁禁止邮件。希望保留邮件可用的调用方传入
  `noemail=False`。
- `allow_usertalk`（`BooleanField`，默认 **False**）。
- `hide_user`（`BooleanField`，默认 **False**）。

`soft`、`no_create`、历史、过期与自动封禁语义保持不变。站点级封禁仍是默认；没有部分
动作/命名空间限制模型。

### `apps/core/permissions.py` 中的动作感知评估

`block_restriction(user, action, page, *, title, namespace, title_key)` 返回一个简短的
限制代码或 `None`。`can()` 保留现有读取路径，然后在常规全局/对象权限与保护检查之前
咨询该辅助函数：

- 读取永不受限制；
- 仅当生效封禁具有 `noemail=True` 时拒绝 `send_email`；
- 其余所有动作在被封禁时都拒绝，例外是在用户自己的 `User talk:` 页面上编辑，且
  **每个**生效封禁都设置了 `allow_usertalk`。要求一致同意可防止一条过时的宽松行覆盖
  更新的严格行。该例外不授予其他任何东西：创建其他页面、移动、删除以及其他用户的
  讨论页仍被封禁。

页面所有权测试使用页面的规范绑定键（`namespace == USER_TALK` 与
`normalized_title`），而不是重新解析显示标题。创建路径通过 `title_key` 传入已经
规范化的键，而解析出的命名空间不是 `USER_TALK` 的合成标题会被拒绝。这堵住了冒号/
前缀把戏，例如以 `USER_TALK` 默认值提交带 `User:` 前缀的值。

### 隐藏用户与遮蔽

`hide_user=True` 需要新的 `user.hide_user` 权限；否则服务抛出 `InvalidBlock`。该
权限由 `user.WikiUser` 拥有，并且只播种给 `suppress` 组（不是 `sysop`），与
MediaWiki 的 oversight 一致。`MW_RIGHTS` 将 `hideuser` 映射到它。

`Block.display_target_for(user)` 是唯一的读路径辅助函数。除非调用者是目标、超级用户
或持有 `user.hide_user`，否则它返回 `"(hidden)"`。REST 序列化器、MediaWiki
`list=blocks`、Web UI 的封禁/解封页面以及特殊页面封禁列表都会调用它（列表行渲染器
现在会接收请求用户）。隐藏封禁的写入时操作日志行存储 `target_title="(hidden)"` 与
`target_id=None`；封禁 ID、标志和发放者仍保留在 `details` 中，以便有权限的审核者
检查 `Block` 行。

`hide_user` 与 `allow_usertalk` 仅适用于账户。`block_ip()` 为对等性记录 `noemail`，
但在 API/MediaWiki/Web 表单边界拒绝仅限账户的标志。

### 按封禁 ID 解除

`unblock_block(block_id=..., unblocked_by=..., reason="")` 精确解除一条生效行及其
派生自动封禁，写入相同的 `user.unblocked` 操作事件形状
（`details.blocks_lifted`，外加 `block_id`），并要求 `user.unblock_user`。缺失行抛出
`BlockNotFound`（404）；非生效行抛出 `InvalidBlock`（400）。REST 新增
`POST /api/v1/blocks/{id}/lift/`，MediaWiki 新增 `action=unblock&id=`，
`Special:Unblock` 接受 `#123`/`123` 和 `?id=`。UI 中所有封禁链接都使用 ID，因此隐藏
用户名永远不会进入解封 URL。

### 类型化 before-action 钩子

`block_user`、`block_ip`、`unblock_user`、`unblock_ip` 和 `unblock_block` 在服务
事务内通过 `apps/core/services/hooks_helpers.py` 发出 `block.create`/`block.lift`
（仅当行确实会改变时才发出解除钩子）。`HookVeto` 在面向用户的服务边界被转换为
`InvalidBlock`，因此事务回滚，API 返回领域错误而不是 500。现有的
`emit_operation` after 事件保持不变。

## 后果

- 现有站点无需做出数据迁移决定即可继续“被封禁用户不能发邮件”。
- 可以按封禁启用讨论页申诉，而不会削弱其他限制。
- 隐藏用户名在 REST、MediaWiki、操作日志和两个浏览器表面中一致遮蔽；目标与
  oversight 持有者仍能看到它们。
- 管理员可以按 ID 解除一行，而不会解除目标的所有生效封禁。
- 新钩子允许插件在任何行改变之前否决封禁或解除。

## 延后

完整的部分封禁——限制具名动作、页面或命名空间，而不仅是站点级读取/写入/邮件/讨论
页——仍然延后（Wave 3 候选，ADR 0035）。当前标志有意不建模逐页面或逐动作限制，仅
保留自己的讨论页例外。

## 被否决的方案

- **默认 `noemail=False`**：会静默改变历史行和普通新封禁的现有行为。
- **只要任一封禁允许就授予讨论页例外**：当旧封禁与更新的严格封禁共存时会失败开放。
- **重新解析页面显示标题**：会让带前缀的标题冒充用户讨论页。
- **只在封禁列表中隐藏用户名**：其他读路径仍会泄露；单一
  `display_target_for(user)` 辅助函数更难绕过。
