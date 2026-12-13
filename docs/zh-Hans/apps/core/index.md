# Core 应用

`apps/core` 负责页面、修订、内容槽位、标题绑定、重定向、站点配置以及写入服务。参见[项目架构](../../arch/project.md)和 [ADR 索引](../../arch/decisions/index.md)。

## 内容语言

主槽位的 `content_model` 默认为 `markdown`（ADR 0015）。为兼容 MediaWiki 仍保留 `wikitext`；`edit_page` 会保留当前模型，`create_page` 接受显式的文本模型。渲染会根据该字段分派。

## 模型

| 模型 | 用途 |
| --- | --- |
| `Content` | 不可变的规范内容，以 `(content_model, sha1)` 去重 |
| `Revision` | 一次编辑；全局 `id` 即 revid，`(page, page_rev_number)` 唯一 |
| `RevisionSlot` | 修订中的命名内容角色：`main` 或 `properties` |
| `Page` | 命名空间、当前修订、修订计数器、重定向目标、标志 |
| `PageProtection` | 每个页面/操作的当前结构化保护及其过期时间 |
| `ProtectionLog` | 仅追加的保护级别变更历史 |
| `TitleBinding` | 带释放历史、可重建的标题投影 |
| `LinkBinding` | 针对活跃标题解析、可重建的 `[[...]]`/`{{...}}` 引用投影 |
| `ExternalLinkBinding` | 带释放历史、可重建的绝对 URL 投影 |
| `SiteConfig` | 站点名称、匿名读取、开放注册、邮件开关、自动确认阈值与站点级权限的单例 |
| `ParagraphLock` | 锚定段落内容的独占段落编辑锁 |
| `MergeProposal` | 自动生成、等待编辑审核的段落合并结果 |
| `MergeProposalItem` | 提议中的单个段落变更及其审核决定 |
| `ChangeTag` | 站点管理的标签定义：唯一 slug、显示名、描述、活跃标志 |
| `RevisionTag` | 应用到一个修订的一个标签，含应用操作者和时间 |
| `OutboxEvent` | 带版本化投递包络的事务性发件箱行 |

每个修订始终恰好有两个槽位。未变更的槽位会复用先前的 `Content` 行，因此属性编辑不会重复文本，文本编辑也不会重复 properties JSON。

## 服务

| 模块 | 公共函数 |
| --- | --- |
| `services/content.py` | `canonicalize`, `get_or_create_content`, `validate_properties`, `default_properties` |
| `services/revisions.py` | `create_revision`, `get_revision_state`, `resolve_revision`, `edit_conflict` |
| `services/pages.py` | `create_page`, `edit_page`, `delete_page`, `restore_page`, `suppress_revision` |
| `services/protection.py` | `protect_page`（为兼容性从 `services.pages` 重新导出） |
| `services/titles.py` | `sync_title_bindings`, `resolve_title`, `rebuild_title_bindings` |
| `services/links.py` | `sync_link_bindings`, `rebuild_link_bindings` |
| `services/gc.py` | `gc_unreferenced_content` |
| `services/moves.py` | `move_page`（重命名、重定向、交换） |
| `services/paragraphs.py` | `split_paragraph_segments`, `join_segments`, `apply_paragraph_ops`, `three_way_merge`, `hunks_from_ops` |
| `services/locks.py` | `claim_paragraph_lock`, `release_paragraph_lock`, `active_paragraph_locks`, `locked_paragraph_conflicts` |
| `services/proposals.py` | `submit_paragraph_edit`, `decide_merge_proposal`, `apply_merge_proposal`, `withdraw_merge_proposal` |
| `services/patrol.py` | `patrol_revision`, `author_is_autopatrolled` —— 修订巡查 |
| `services/rollback.py` | `rollback_page` —— 回退一个用户连续编辑（ADR 0031） |
| `services/tags.py` | `resolve_tags`, `define_change_tag`, `set_change_tag_active`, `apply_revision_tags`, `remove_revision_tags`, `seed_builtin_change_tags` —— 变更标签（ADR 0026） |
| `services/parser.py` | `parse_wikitext`, `parse_markdown_facts`, `parse_cache`, `render_wikitext`, `WikitextParser` 协议 —— 解析器边界 |
| `services/events.py` | `record_event`、载荷构建器 —— 事务性发件箱记录 |
| `services/outbox.py` | `relay_outbox`, `resolve_sink`, `log_sink` —— 发件箱投递 |
| `projections.py` | `register_projection_sync`, `register_projection_release`, `sync_projections`, `release_projections` —— 投影注册表 |
| `hooks.py` | `register_hook`, `dispatch_hook`, `emit_operation`, `apply_filters` —— `common.hooks` 的领域门面（ADR 0020） |

每个公共服务都是原子的并会做权限检查。编辑、移动、删除、恢复和保护变更都必须提供 `base_revid`；过期的值在所有地方都会抛出相同的 `edit_conflict` 载荷结构（由 `edit_conflict()` 构建）。成功的核心写入命令返回 `WriteResult[T]`；预期内的失败仍会抛出类型化的领域异常，调用方会显式解包命令值。修订始终包含 `main` 和 `properties` 槽位，也可以包含具有任意非空内容模型标识符的命名附加槽位。未变更的附加槽位会自动携带；写入可通过 REST 的 `additional_slots` 映射创建或替换它们。

被隐藏的当前修订对普通读者不可见。所有会复用它内容的写入路径——`edit_page`、段落提交与应用、段落锁获取以及标题互换——都额外要求 `core.suppress_page`，否则编辑者可以把隐藏文本复制进新的可见修订。改变当前修订的隐藏状态会重新同步内容投影，搜索与界面消息因此停止提供隐藏文本，并在恢复后重新提供。

`create_revision()` 会调用投影注册表（`projections.py`），因此标题以及所有已注册投影（分类、文件使用、模板、链接和搜索）都在同一个事务中从同一个 properties 对象派生。参见 [ADR 0011](../../arch/decisions/0011-projection-registry-and-parser-boundary.md)。删除页面会释放标题绑定和分类绑定；恢复会重新同步它们，如果标题已被占用则会以 `TitleConflict` 失败。生命周期钩子是 `common/hooks.py` 中的类型化 action 契约；它们在领域事务内按优先级同步运行，失败会回滚写入。`apps.special` 订阅规范化的 `operation` 事件以持久化统一操作日志。读取/渲染边界还暴露 `interface.text`、`render.html` 与 `search.query` 过滤点（ADR 0020）。

Phase E2 接好了类型化服务边界（hooks v1.1）。`create_revision` 在页面锁和 `base_revid` 检查之后、写入任何行之前运行 `revision.before_create`：监听器可以转换 main 文本、properties 或注释；变更后的值会重新规范化并重新校验 properties，未变更的值会复用调用方的 `Content` 行。`revision.after_create` 在槽位、页面指针、标签和投影之后触发。`delete_page`/`restore_page` 在变更之前立即发出 `page.delete`/`page.restore`，`protect_page` 对每个请求的操作各发出一次 `protection.change`，标签服务仅在行确实写入或移除时发出 `tag.apply`/`tag.remove`。before-action 的 `HookVeto` 在回滚事务后变为 `HookVetoed`（一种普通领域错误）。参见 [hooks-v1](../../contracts/hooks-v1.md) 和 [ADR 0030](../../arch/decisions/0030-typed-hook-completion.md)。

## 变更标签

`ChangeTag` 是站点管理的注册表（唯一 slug `name`、可选的
`display_name`/`description`、`active` 以及定义操作者）。`RevisionTag`
将一个标签应用到一个修订，具有 `(revision, tag)` 唯一约束和应用操作者快照。
内置标签（`rollback`、`mw-undo`、`mw-manual-revert`、`mw-replace`、`mw-blank`）
由迁移 `0012` 播种；反向该迁移是 no-op，因为同一迁移会删除 `ChangeTag`/`RevisionTag`
表，之后的向前运行会重新播种。`manage.py seed_change_tags` 重新运行同一个幂等
辅助函数。

`services/tags.py` 拥有写入路径。`resolve_tags(names, actor=...)` 校验注册表
存在性以及（应用时）活跃状态和 `core.apply_change_tags` 权限，抛出
`unknown_tag` / `inactive_tag`。`define_change_tag` 与 `set_change_tag_active`
要求 `core.manage_change_tags`。页面创建/编辑/移动接受可选的 `tags`，并在与
槽位相同的事务内写入 `RevisionTag` 行；无效标签会回滚整个修订。删除、恢复和
保护变更不写修订，因此它们校验标签并把名称记录到操作日志的 `details.tags` 下；
上传也是如此。`revision.created` 携带追加式 `tags` 数组。因此内置的
`rollback`、撤销和手动回退实现无需第二次写入即可为其创建的修订打标签。带现有
应用的标签删除被有意推迟（`RevisionTag.tag` 为 `PROTECT`）。

标签定义通过 [ADR 0034](../../arch/decisions/0034-tag-administration.md) 新增的三个
前端管理：`/special/tags/` 的 `Special:Tags`、REST `/api/v1/tags/` 端点，以及
MediaWiki `action=query&list=tags`。三者都调用 `define_change_tag` 和
`set_change_tag_active`；没有第二条写入路径。注册表列出使用次数、定义者快照和
定义时间，停用会保留每一条历史 `RevisionTag` 行。读取需要 `core.read`；定义和
状态变更需要 `core.manage_change_tags`。

## 修订巡查

`Revision` 增加 `patrolled`、`patrolled_by`/名称和 `patrolled_at`。`Page` 拥有
`core.patrol_revision`（标记已审核）和 `core.autopatrol_revision`（作者的编辑直接
预标记为已巡查）两个权限。`services/patrol.py` 提供 `patrol_revision(...)` 与
`author_is_autopatrolled(author)`；`create_revision()` 在作者拥有自动巡查权时设置巡查
字段。巡查写入 `page.patrolled` 操作日志，并通过
`POST /api/v1/revisions/{lookup}/patrol`、MediaWiki `action=patrol` 和最近更改中的
“标记为已巡查”按钮暴露。

`SiteConfig.autoconfirm_age_days` 与 `autoconfirm_edit_count` 设置
`apps.user.services.autoconfirm` 使用的阈值；`SiteConfig.email_enabled` 可在不修改
邮件后端的情况下关闭确认、重置和用户间邮件。

## 回退

`services/rollback.py::rollback_page(page_id, actor, target_user, base_revid,
summary="")` 实现 MediaWiki 风格回退（ADR 0031）。它要求 `core.rollback`
（Page 权限，播种给 `sysop`，映射到 MediaWiki `rollback` 权限）以及常规 `edit`
检查，因此封禁、删除、界面命名空间规则和编辑保护的行为与保存完全一致。

当前修订必须由目标账户撰写。服务会向后走过目标最新的连续修订，并创建一个新修订，
复用该连续编辑紧前一个修订的 `main`、`properties` 及附加槽位 `Content` 行。如果
另一位编辑者在目标的连续编辑之后保存过，或连续编辑到达第一个修订，它会抛出
`rollback_error` 而不是猜测。过期的 `base_revid` 会抛出标准 `edit_conflict`。

新修订携带 `rollback` 变更标签；当执行者持有 `user.bot` 时带机器人标志；并在统一
操作日志中记录为 `page.rolled_back`（新 revid、目标账户、被回退的 revid、标签）。
类型化 `rollback.perform` action 在同一事务中通过 `emit_rollback_performed()` 运行。
REST `POST /api/v1/pages/{id}/rollback`、MediaWiki `action=rollback` 以及历史/最近
更改表单都调用该服务。

## 封禁评估

`permissions.py` 暴露 `block_restriction(user, action, page, *, title, namespace,
title_key)`，并在常规全局、对象级和保护检查之前由 `can()`/`require()` 咨询。读取
不受封禁限制。

没有 `BlockRestriction` 行的封禁是站点级，并保留 ADR 0029 行为：拒绝每个非读取
动作，`send_email` 由 `noemail` 管理，且当每个生效封禁都设置 `allow_usertalk` 时
适用自己的 `User talk:` 编辑例外。站点级封禁覆盖部分封禁。否则，生效的部分限制取
并集：匹配权限动作的 `action` 限制、匹配规范标题键的 `page` 限制，或匹配
`page.namespace` 的 `namespace` 限制会拒绝该动作。在创建路径上（`page=None` 加
提供的 title/namespace/key），`edit` 也会匹配 `edit` 和 `create` 限制，页面/命名
空间限制会与预期标题比较。`send_email` 会被 `noemail` 或 `email` 动作限制拒绝。
`allow_usertalk` 仍要求所有生效封禁一致。生效封禁及其限制每次检查预取一次。
`can_view_hidden_users(user)` 与 `can_view_hidden_block(user, block)` 门控
`hide_user` 遮蔽，目标始终能看到自己的封禁。参见
[ADR 0035](../../arch/decisions/0035-partial-blocks.md)。

## 结构化保护

`PageProtection` 每个 `(page, action)` 一行，`expires_at` 可为空，并带一个 `cascade` 标志。级联保护通过 template 应用的 `TemplateBinding` 投影传播，包括嵌套嵌入（最多十跳）。`Page.protection_level(action)` 返回活跃级别或 `open`。`ProtectionLog` 记录每次级别/过期时间变更，含操作者、原因和当前修订。`services/protection.py::protect_page()` 校验操作和级别，要求 `core.protect_page`，并以原子方式更新行和日志。不再有自由形式的 `Page.protection` JSON 字段。每个级别需要哪个用户组是数据（`permissions.LEVEL_REQUIREMENTS`），而不是内联分支。

## 标题与 URL

`properties.titles` 是事实来源：

```json
{"schema": 1, "titles": {"primary": "Main Page", "aliases": ["Home"]}}
```

- 主标题决定规范 URL 和页面标题。
- 别名可解析到页面；Web 层应 301 到主标题。
- 重定向页面是带 `redirect_target` 的普通 `Page`；其标题按常规绑定。`create_page` 和 `edit_page` 会在写入事务内将指针与 `properties.redirect` 同步，因此移除的重定向会被清除。
- 移除或更改标题会释放绑定；绑定永远不会被删除。查询 `TitleBinding` 可获得完整历史。
- 标题规范化在 Python 侧完成：NFC、下划线/空格、空白折叠、命名空间的首字母或大小写敏感规则，以及限制为 255 个字符和 255 个 UTF-8 字节的 `casefold()` 唯一键。字节限制独立于字符限制进行检查。

### 命名空间注册表

可以通过设置中的 `DJANKI_NAMESPACES` 扩展或覆盖内置命名空间，以非负命名空间 ID 为键。每个条目必须定义唯一的 `name` 和 `case` 规则（`first-letter` 或 `case-sensitive`）；当偶数命名空间 ID 和下一个奇数 ID 都注册时，它们会配对为讨论命名空间。例如：

```python
DJANKI_NAMESPACES = {
    100: {"name": "Portal", "case": "first-letter"},
    101: {"name": "Portal talk", "case": "case-sensitive"},
}
```

注册表为标题前缀解析、大小写规范化、命名空间校验以及 `GET /api/v1/namespaces/` 提供数据。

## 修订标识

- `Revision.id` — 全局 revid，兼容 MediaWiki。
- `Revision.slug` — `p{page_id}-r{page_rev_number}`，用于可读的固定链接。
- `Revision.parse_slug()` 解析 slug；查找时会校验两个字段。

## 段落编辑、锁与合并提议

段落级编辑是对整页通道的补充（参见 [ADR 0013](../../arch/decisions/0013-paragraph-locks-and-merge-proposals.md)）：

- `services/paragraphs.py` 是纯文本机制：无损段落切分（连续空行和标题行会切分块）、从操作重建，以及段落级 diff3（`three_way_merge`），它直接接受提交者声明的 hunk（`hunks_from_ops`），因此独立的相邻变更永远不会被合并。
- `services/locks.py` 管理 `ParagraphLock` 行：内容锚定（base revid + 段落 SHA-1）、TTL 上限、在过期或段落文本变化时惰性失效。`submit_paragraph_edit` 和 `apply_merge_proposal` 会拒绝修改/删除被他人活跃锁覆盖的目标；插入永远不会被阻止。
- `services/proposals.py` 提交段落编辑：base 为当前值时立即落为修订，base 过期时会对当前文本进行三方合并，并——默认情况下——将逐段落结果保存为待处理的 `MergeProposal`，供后续编辑者逐段采纳/拒绝。在零冲突时 `apply=True` 会直接自动合并。应用时会按内容把已采纳段落重新锚定到当前文本上，并报告覆盖（原地重写）和跳过（段落已删除）。
- 段落操作仅适用于文本型 `main` 槽位；整页 `edit_page` 通道不受段落锁约束。

新增领域错误：`paragraph_locked`（409）、`merge_proposal_not_found`（404）、`invalid_merge_proposal_state`（409）。

## 管理命令

- `rebuild_title_bindings [--check]` — 从当前修订重建标题投影。
- `rebuild_link_bindings [--check]` — 从每个当前修订重建 `LinkBinding` 和 `ExternalLinkBinding` 行并报告漂移。
- `seed_change_tags` — 幂等创建内置变更标签。同一辅助函数在迁移 `0012_change_tags` 中运行。
- `gc_content [--check] [--batch-size N]` — 删除没有任何修订槽位引用的 `Content` 行，并报告回收的字节数。有引用的行永远不会被触碰（`RevisionSlot.content` 为 `on_delete=PROTECT`）。
- `relay_outbox [--limit N] [--sink dotted.path]` — 将待处理的 `OutboxEvent` 行投递到 sink（默认 `DJANKI_OUTBOX_SINK`，会记录 JSON），标记为已投递，并记录失败以供重试。包络为 [events-v1](../../contracts/events-v1.md)；投递至少一次，并以事件 UUID 为键。

## 测试

```bash
uv run pytest apps/core/tests -q
```

测试覆盖槽位不变量、内容去重、过期 `base_revid` 回滚、标题/别名及释放历史、移动/重定向/交换、删除/恢复、结构化保护与过期、被封禁的编辑者、重建的幂等性、变更标签（应用、权限拒绝、非活跃/未知回滚和操作日志详情），以及 MediaWiki 风格回退（单次/连续运行、保护、封禁、已删除页面、机器人标志、标签/日志/钩子输出和查询预算）。段落机制由 `test_paragraph_merge.py`（切分 + diff3）、`test_paragraph_locks.py`（锁生命周期）和 `test_merge_edits.py`（提交、审核、应用）覆盖。
