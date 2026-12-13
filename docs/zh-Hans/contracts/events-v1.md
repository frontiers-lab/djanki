# 事务性发件箱事件契约 v1

状态：当前。信封版本 `1`。

核心写入路径在与领域变更相同的事务中追加 `core.OutboxEvent` 行。中继将它们
投递到组件特定的接收端。下面的信封与传输无关：Redis Streams、NATS、Kafka
或一个测试列表都携带相同的 JSON（ADR 0014，第 2 阶段）。传输方式是运维
选择；信封才是契约。

## 信封

```json
{
  "id": "3f6c1a52-2f43-4d0a-9a3e-2b8f1c7d0e11",
  "type": "revision.created",
  "version": 1,
  "occurred_at": "2026-12-05T09:33:00+08:00",
  "aggregate": {"type": "revision", "id": "123"},
  "data": {"page_id": 7, "revision_id": 123, "...": "..."}
}
```

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `id` | `string` (UUID) | 事件 id，也是消费者的幂等键。 |
| `type` | `string` | 事件类型，例如 `revision.created`。 |
| `version` | `integer` | 该类型的载荷版本。新增字段保持版本不变。 |
| `occurred_at` | ISO 8601 字符串 | 事件行创建的时间。 |
| `aggregate.type` | `string` | 所属聚合，当前为 `revision`。 |
| `aggregate.id` | `string` | 聚合 id，以文本表示（修订 id 为整数）。 |
| `data` | `object` | 类型特定的载荷，以键排序的规范 JSON 存储。 |

## 事件类型

### `revision.created`（版本 1）

由 `create_revision` 发出，每次页面创建、编辑、段落合并、移动、恢复和
段落提议应用都要经过它。由 `create_revision` 应用的变更标签在同一事务中写入，
并出现在 `tags` 中。

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `page_id` | `integer` | 页面 id。 |
| `revision_id` | `integer` | 全局 revid。 |
| `page_rev_number` | `integer` | 每页序号。 |
| `parent_revision_id` | `integer \| null` | 上一个修订，首个修订为 `null`。 |
| `namespace` | `integer` | 页面命名空间。 |
| `title` | `string` | 该修订时的主标题。 |
| `main_sha1` | `string` | main 槽位规范文本的 SHA-1。 |
| `properties_sha1` | `string` | properties 槽位规范 JSON 的 SHA-1。 |
| `actor` | `string` | 作者显示名或 IP。 |
| `comment` | `string` | 编辑摘要。 |
| `minor` | `boolean` | 小编辑标记。 |
| `bot` | `boolean` | 机器人编辑标记。 |
| `tags` | `array<string>` | 已应用的变更标签名，按应用顺序。在版本 1 内为追加式；始终存在，未应用标签时为空。 |

### `page.deleted` / `page.restored`（版本 1）

由 `delete_page` 和 `restore_page` 发出。

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `page_id` | `integer` | 页面 id。 |

### `revision.deleted` / `revision.restored`（版本 1）

由 `suppress_revision` 在修订可见性变化时发出。

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `page_id` | `integer` | 页面 id。 |
| `revision_id` | `integer` | 全局 revid。 |
| `suppressed` | `boolean` | `revision.deleted` 为 `true`，`revision.restored` 为 `false`。 |

## 投递语义

- **至少一次。** 中继调用接收端，然后标记 `delivered_at`。两者之间崩溃会
  重新投递相同的 `id`；消费者必须按 `id` 去重。
- **按插入顺序。** 待处理事件按行 id 升序投递；需要按页顺序的消费者以
  `aggregate.id` 为键。
- **重试。** 接收端失败会记录 `attempts` 和 `last_error` 并让事件保持待处理；
  下一轮中继会重试。一次失败不会中断整轮。
- **原子性。** 事件与领域变更一起提交或回滚；被拒绝的编辑不会留下事件。

## 不标记投递的消费者

监视列表邮件清扫（`manage.py notify_watchlist`）直接读取 `revision.created` 事件，
并有意不触碰 `delivered_at`，以便 relay 和其他每个消费者仍能收到它们。它使用
`user.WatchlistNotice` 在 `(user, revision)` 粒度上去重；因此重复轮次、relay 重试
或第二次 cron 调用都不会发送两次。事件载荷的 `title`、`actor`、`comment`、
`minor` 和 `bot` 字段是消息来源；已删除/已隐藏页面和已隐藏修订会在任何消息组合
之前被丢弃。消息仍会以 `kind="watchlist_change"` 经过 `email.send` 过滤器。参见
ADR 0036。

## 中继

```bash
uv run python manage.py relay_outbox --limit 100
```

接收端默认为 `DJANKI_OUTBOX_SINK`，即一个接受单个信封的可调用对象的点分
路径。内置默认实现仅在 info 级别记录路由元数据（`id`、`type`、`version`、
`occurred_at`、`aggregate`），在 debug 级别记录完整信封，因此用户标题、评论
和作者名不会进入常规日志。将该设置指向真实的接收端以消费载荷；每次运行时
可用 `--sink dotted.path.callable` 覆盖。

## 版本规则

[parse-v1](parse-v1.md#versioning-rules) 中的规则原样适用：新增的 `data`
字段在某个类型版本内向后兼容；删除字段或改变字段含义需要新的 `version`
和一个迁移窗口。
