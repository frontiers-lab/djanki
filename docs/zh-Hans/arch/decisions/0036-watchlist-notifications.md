# 0036 — 监视列表变更通知

- 状态：已接受
- 日期：2026-12-13
- 规格：`docs/superpowers/plans/2026-12-13-followups.md`（Wave 3，watchlist
  notifications）

## 背景

监视列表在浏览器中显示被监视页面的最近更改，但当被监视页面收到新修订时，没有
任何东西通过邮件通知监视者。MediaWiki 的“当监视页面更改时给我发邮件”选项是
选择性加入且支持通知的。Djanki 已经具备：

- 一个不可变的 `core.OutboxEvent` 日志，每次 `create_revision` 都在写事务内写入
  一个 `revision.created` 事件（ADR 0014）；
- `user.Watch` 行以及编辑时监视/创建时监视偏好；
- `apps.user.services.email` 辅助函数以及账户邮件选择性加入
  `UserPreferences.email_allow`；
- 带去重表的 cron 风格清扫模式（`ProtectionExpiryNotice` +
  `notify_protection_expiry`）。

通知不得拖慢编辑事务，必须在 relay 重试后仍然存活而不重复发送，绝不能泄露已删除
或已隐藏材料，并且必须让 `OutboxEvent` 行可供所有其他消费者使用。

## 决定

1. **选择性加入偏好。** `UserPreferences.watchlist_email` 是类型化
   `BooleanField`，默认 `False`。因此缺失偏好行意味着“关闭”；用户必须在监视
   列表偏好标签页中显式启用。`update_preferences` 接受该字段，浏览器表单以复选
   框形式提交它。
2. **去重模型。** `user.WatchlistNotice` 存储 `user`、`revision`、`page` 和
   `sent_at`，具有唯一 `(user, revision)` 约束，并在 `revision` 和
   `(user, -sent_at)` 上建立索引。它是消费端的幂等键；outbox 不会被消费。
3. **从 outbox 进行 cron 清扫。**
   `apps.user.services.watchlist_notifications.notify_watchlist_changes(limit=None)`
   从最旧开始读取 `revision.created` 事件，每次最多检查 `limit` 个事件（`None`
   检查整个日志）。它从事件载荷解析 `revision_id`、`page_id`、`title`、
   `namespace`、`actor` 和 `comment`，加载修订和页面，并查找监视者，排除作者
   （`revision.author_id`）。它不设置 `delivered_at`；relay 和其他每个消费者仍然
   收到该事件。
4. **收件人门控。** 仅当监视者活跃、未软删除、有地址、已确认地址，且
   `email_allow=True` 和 `watchlist_email=True` 时才收到消息。缺失偏好行不符合
   条件，因为 `watchlist_email` 默认为 false。当 `email_available()` 为 false
   时，每个候选人都计为跳过，且不记录通知（因此禁用/重新启用会在之后发送）。
5. **可见性。** 已删除或已隐藏页面，或已隐藏（或修订已删除）的修订，完全不产生
   消息——甚至不计“跳过”——因此标题、编辑者和摘要无法通过邮件泄露。当修订没有
   标题时，页面 URL 还会回退到 `Special:PageInfo`。
6. **逐监视者原子去重和发送。** 对每个符合条件的监视者，清扫打开
   `transaction.atomic()`，调用 `WatchlistNotice.objects.get_or_create`，并在该
   块内发送。发送成功会提交通知；投递异常会回滚插入，以便后续轮次重新发送。唯一
   约束使并发清扫协作：失败者观察到现有行（或 `IntegrityError`）并跳过而不发送。
   这是唯一跨越外部发送的事务；编辑路径保持不受影响。
7. **消息和链接。** `send_watchlist_change_email()` 格式化一条纯文本消息，含
   页面标题、编辑者、编辑摘要、小编辑/机器人标志、修订永久链接和页面链接。链接
   使用 `reverse()` 构建，并以 `DJANKI_SITE_URL` 为前缀，遵循保护过期辅助函数的
   做法。它通过 `_send_envelope()` 发送，`kind="watchlist_change"`，因此
   `email.send` 过滤器（ADR 0030/E2）可以像其他所有消息一样重写或否决它。发送
   失败会抛给清扫，被记录并计为 `failed`。
8. **命令。** `manage.py notify_watchlist [--limit N]` 镜像
   `notify_protection_expiry` 并打印 `sent=… skipped=… failed=…`。
9. **迁移。** `user.0013_watchlist_notifications` 添加偏好字段并创建
   `WatchlistNotice`；它依赖 `user.0012_block_parity_flags`。不创建 core 迁移。

## 后果

- 监视者选择加入一次，每个监视者每个修订收到一封邮件；重复的 relay 轮次、重试
  和 cron 调用都是幂等的。
- 投递失败会被重试，而不会重新发送给已成功的监视者，因为去重粒度是
  `(user, revision)`。
- outbox 仍是变更事实的单一来源，其他消费者不受影响；清扫对它只读。
- 邮件路径为纯文本并使用站点默认语言，与现有账户和保护消息一致，而不是为 cron
  添加逐收件人渲染。
- 重复的本地扫描是安全的，但与 `revision.created` 事件数量成线性关系；
  `--limit` 让运维人员在排空积压时限制单轮处理量。

## 被否决的方案

- **在 `create_revision` 内通知。** 在写事务中发送邮件会让编辑与邮件后端耦合，
  延长锁时间，并使后端故障回滚内容。
- **将 outbox 事件标记为已投递。** `delivered_at` 属于 relay 和其他消费者；消费
  该行的通知消费者会使他们饥饿。去重行才是正确的消费者本地状态。
- **一个发送邮件的 relay sink。** Sink 是至少一次语义，可能被重试或重放；逐监视
  者去重和内容可见性无论如何都必须移入 sink，relay 也会因此绑定到邮件后端。
- **按 `(page, user)` 去重。** 监视者可能在一轮中合法收到多个修订；按页面去重会
  丢弃除一个以外的所有消息。修订才是有意义的投递单位。
- **先写通知再发送，失败时删除。** 如果进程在发送和删除之间崩溃，消息会被永久
  抑制。在发送失败时回滚插入没有这种窗口。
- **仅当监视者只有 `email_allow=True` 时发送。** `email_allow` 管理用户间邮件；
  监视列表通知是单独的选择性加入，默认关闭，以避免意外向现有账户发送邮件。

## 后续工作

- 共享索引行（`docs/todo.md`、`docs/routes/index.md`、
  `docs/arch/decisions/index.md`、`docs/zh-Hans/**`、`CLAUDE.md`）由协调者负责
  并报告合并。
- 摘要/批处理模式（每监视者每轮一封消息）会是单独的变更；本 ADR 有意每个修订
  发送一条消息。
