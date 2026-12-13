# User 应用

`apps/user` 负责自定义用户模型、用户组和权限初始化。参见
[ADR 0005](../../arch/decisions/0005-permission-ownership-and-object-checks.md)。

## WikiUser

`WikiUser(AbstractUser)` 增加了：

- `phone`、`real_name`
- `is_deleted`、`last_used_ip`
- `is_currently_blocked` 属性
- `BotCredential` 记录、哈希密码、过期/吊销状态及最后使用时间
- `UserPreferences`（一对一）、`GroupGrant` 与 `ProtectionExpiryNotice` 记录

封禁状态不存储在用户上。它位于仅追加的 `Block` 模型中，并通过
`Block.active_for(user)` 推导。

软删除账号（`is_deleted=True`）在所有位置都被禁用：`apps.user.backends.WikiUserBackend`
拒绝新的登录并丢弃已有会话，`ApiTokenAuthentication` 拒绝已存储的 API 令牌，
所有权限检查都会拒绝该账号。因此停用账号不需要同时翻转 `is_active`。

## 封禁

`Block` 存储：

- `target`、`blocked_by` / `blocked_by_name`、`reason`
- 用于 IP/段封禁的可选 `target_ip` 或 `target_range`
- `start_at`、`expires_at`（`None` = 无限期）
- 解除字段：`unblocked_at`、`unblocked_by` / 名称、`unblock_reason`
- `autoblock`、`autoblock_source`、`soft`、`no_create`、`is_deleted`、`created_at`
- `noemail`（默认 `True`）、`allow_usertalk`（默认 `False`）、
  `hide_user`（默认 `False`）
- 反向关系 `restrictions`（`BlockRestriction`）

`BlockRestriction` 含 `block`（CASCADE）、`kind`（`action`/`page`/`namespace`）和
`value`（动作名、规范化页面标题键，或作为文本的命名空间 id），在
`(block, kind, value)` 上唯一，并按 `kind`/`value` 排序。**零**行的封禁是站点级；
一行或多行使之成为部分封禁。没有布尔部分标志，因此这些行仍是唯一真相来源。
`Block.is_partial`、`Block.restriction_summary` 和 `Block.restriction_values()` 将
它们暴露给读路径（参见 [ADR 0035](../../arch/decisions/0035-partial-blocks.md)）。

当封禁未解除/未删除、已开始且未过期时，即为生效。`block_user()` 与 `block_ip()`
创建新的历史行；`unblock_user()` 解除所有生效中的封禁并返回数量；
`unblock_block(block_id=...)` 精确解除一行及其派生自动封禁。三者分别需要对应的
`user.block_user` / `user.unblock_user` 权限。封禁自己、封禁已删除用户或设置过去的
过期时间会抛出 `InvalidBlock`；缺失的封禁 ID 会抛出 `BlockNotFound`。

`block_user()`/`block_ip()` 接受
`restrictions: Sequence[dict | tuple] | None`。每一项是 `{"kind", "value"}` 或
`(kind, value)` 对。规范化由所有界面共享：

- `action`：`edit`、`create`、`move`、`delete`、`upload` 或 `email`
  （`BLOCKABLE_ACTIONS`）；`read` 不可受限。
- `page`：`normalize_title(value).key`，感知命名空间前缀。
- `namespace`：已知注册表 id，或配置的命名空间名称。

`None` 表示站点级。传入空序列、未知 kind/action/namespace、无效标题、重复对或缺失
成员会抛出 `InvalidBlock`，且不写入任何内容。`hide_user` 不能与部分限制组合；
`noemail` 与 `allow_usertalk` 可以。由部分用户封禁派生的自动封禁继承相同限制，操作
日志 `details` 记录它们。

评估是动作感知的（`apps.core.permissions.block_restriction`），并每次检查预取一次
生效封禁及限制。读取始终允许。站点级封禁（旧有路径）拒绝每个非读取动作；部分封禁
只拒绝匹配的 `action` 限制、针对页面规范标题键的 `page` 限制，以及针对
`page.namespace` 的 `namespace` 限制。多个部分封禁的限制取并集，任何站点级行都覆盖
部分行。在创建路径上（`page=None`，由 `create_page()` 提供
`title`/`namespace`/`title_key`），`edit` 被视为创建，因此 `edit` 或 `create`
动作限制以及页面/命名空间限制会应用于预期标题。`send_email` 会被 `noemail` 或
`email` 动作限制拒绝。当**每个**生效封禁都设置 `allow_usertalk` 时，编辑目标自己的
`User talk:` 页面仍获豁免；该豁免绝不授予创建/移动/删除其他页面或编辑其他用户讨论页
的能力。讨论页匹配使用页面的规范绑定键（命名空间 `3` 加上规范化标题），而不是重新
解析的显示标题。

`hide_user=True` 需要 `user.hide_user`（播种给 `suppress`），并通过
`Block.display_target_for(user)` 从操作日志行和所有封禁读路径中遮蔽用户名。目标本身
以及 `user.hide_user` 持有者仍能看到用户名。`allow_usertalk` 与 `hide_user` 仅适用于
账户；IP/网段封禁为对等性记录 `noemail`，但拒绝仅限账户的标志。

已认证的会话和令牌请求会根据 `REMOTE_ADDR` 更新 `WikiUser.last_used_ip`。
`autoblock=True` 的用户封禁会为该地址创建一个关联的软 IP 封禁；它允许安全的读取并
拒绝写入方法。解除用户封禁也会解除其派生封禁。无限制的 IP/网段封禁继续在所有方法上
拒绝匿名流量。部分 IP 封禁永不拒绝安全方法，并且只有在指定写动作时才拒绝不安全
方法；匿名页面/命名空间执行仍是 ADR 0035 中记录的中间件局限。

API：

- `POST /api/v1/users/{id}/block`
- `POST /api/v1/users/{id}/unblock`
- `GET /api/v1/users/{id}/blocks/`
- `POST /api/v1/blocks/{id}/lift/`
- `POST /api/v1/bot-credentials/` 向启用机器人的用户签发一个生成的密钥
- `DELETE /api/v1/bot-credentials/{credential_uuid}/` 吊销一个密钥

封禁创建/列表响应会暴露 `noemail`、`allow_usertalk` 和 `hide_user`。隐藏目标会以
`(hidden)`/`null` 返回，除非调用者是目标或持有 `user.hide_user`。
`POST /blocks/{id}/lift/` 返回 `{"unblocked": N, "block_id": id}`；缺失 ID 为
`404 block_not_found`，非生效行为 `400 invalid_block`，调用者需要
`user.unblock_user`。

机器人密码以 `Authorization: Bot <credential-uuid>:<secret>` 形式发送。密钥在服务端
生成，仅在创建响应中显示，并且仅以 Django 密码哈希形式存储。凭据管理需要
`user.change_user_rights`；目标用户必须持有 `user.bot`。

`Special:UserRights` 展示一组可勾选的可分配用户组。保存时把勾选集合与当前成员关系
比较，把差异发送给 `change_user_groups`；不再有独立的添加/移除列表。

OAuth2 访问令牌使用 RFC 7662 风格的 introspection。需同时配置
`DJANKI_OAUTH2_INTROSPECTION_URL`、`DJANKI_OAUTH2_CLIENT_ID` 和
`DJANKI_OAUTH2_CLIENT_SECRET`。生产设置要求 HTTPS 的 introspection URL；只有通过
`username` 或 `preferred_username` 映射到现有且活跃的 Djanki 账户的生效令牌才能通过
认证。认证之后，本地 Djanki 权限仍是权威。

旧的内联字段（`is_blocked`、`block_page`、`block_date_start`、`block_date_end`）
已被移除。

## 权限归属

| 模型 | 权限 |
| --- | --- |
| `core.SiteConfig` | `read`, `edit_interface`, `edit_content_model`, `import_data`, `export_data` |
| `core.Page` | `edit_page`, `move_page`, `protect_page`, `suppress_page`, `patrol_revision`, `autopatrol_revision` |
| `file.File` | `upload_file`, `move_file`，外加 Django 内置的 `delete_file` |
| `user.WikiUser` | `block_user`, `unblock_user`, `hide_user`, `change_user_rights`, `send_email`, `bot` |
| `core.ChangeTag` | `manage_change_tags`, `apply_change_tags` |

Django 还会创建标准的 `add_*`、`change_*`、`delete_*`、`view_*` 权限。页面删除使用
内置的 `core.delete_page`。`core.ChangeTag` 拥有 `manage_change_tags`（定义/激活
标签）和 `apply_change_tags`（为修订或操作打标签）；sysop 持有两者，而 `user`、
`autoconfirmed` 和 `bot` 只持有应用权限。

## 用户组

`apps/user/groups.py` 定义了：

| 用户组 | 权限 |
| --- | --- |
| `user` | 读取、编辑、移动、apply_change_tags |
| `autoconfirmed` | user + send_email、upload_file |
| `sysop` | 读取、编辑、移动、删除、保护、巡查、自动巡查、导入、导出、封禁、解除封禁、change_user_rights、rollback、manage_change_tags、apply_change_tags |
| `interface-admin` | 读取、编辑、移动、edit_interface、edit_content_model |
| `bot` | 读取、编辑、自动巡查、apply_change_tags、bot |
| `suppress` | 读取、suppress_page、hide_user |
| `bureaucrat` | 读取、change_user_rights |

用户组由 `post_migrate` 接收器初始化，并可通过以下命令重新运行：

```bash
uv run python manage.py seed_groups
```

### 谁可以修改哪些用户组

- **管理员**（`sysop`）可以授予和撤销普通用户组（目前是 `bot`）。
- **行政员**可以授予和撤销所有可分配用户组，包括 `sysop`、`bureaucrat`、
  `interface-admin` 和 `suppress`。
- 空 wiki 的第一个有效账号会自动成为行政员，所以新 wiki 不会陷入无人可授权的状态。
  已有用户但没有行政员的 wiki 用 `manage.py bootstrap_bureaucrat` 修复。
- 维护操作的授权归属于非活动的 `Maintenance script` 账号；默认内容归属于
  `MediaWiki default`。用 `manage.py ensure_system_users` 创建两者。

命令行等价物（MediaWiki 的 `createAndPromote.php` 与引导命令）见
[维护脚本](../../development/maintenance.md)。

初始化是幂等的，并会替换每个用户组的权限集，因此过时的分配会被移除。

自助注册（`register_user`）会在同一事务中将每个新账户加入 `user` 组，因此它可以立即
读取和编辑。通过 admin、shell 或其他服务创建的账户默认不属于任何用户组，除非显式
分配。

## 对象级检查

`apps/core/permissions.py` 提供 `can(user, action, page=None)` 和 `require(...)`。
它们组合了：

- 全局 Django 权限；
- 账户状态（匿名、未激活、已删除、当前被封禁）；
- 页面保护级别（`open`、`autoconfirmed`、`sysop`）；
- 已删除/已隐藏页面的可见性；
- 匿名读取时的 `SiteConfig.anonymous_read`。

写入服务调用 `require()`。API 权限类调用 `can()` 以便尽早拒绝；服务层检查仍是权威。

## 测试

```bash
uv run pytest apps/user/tests -q
```

测试覆盖用户组初始化/幂等性、封禁/解封、过期、自我封禁拒绝、权限检查，以及保护
过期通知（soon/expired 窗口、收件人门控、去重、级联、禁用邮件和投递失败）。监视
列表通知在上文对应章节中覆盖。


## 监视列表

`user.Watch` 为每个 `(user, page)` 存储一行。`apps.user.services.watchlist` 提供
`watch_page`、`unwatch_page`、`is_watching` 和 `watchlist_pages`；后者会按核心可见性
规则过滤，因此已删除/已隐藏页面永远不会出现。

- REST：`POST/DELETE /api/v1/pages/{id}/watch`、`GET /api/v1/watchlist/`。
- MediaWiki：`action=watch`（配合 `unwatch=true`）和 `list=watchlist`。
- Web UI：页面上的监视/取消监视按钮以及 `/watchlist/`。

## 监视列表变更通知

`UserPreferences.watchlist_email`（默认 `False`）是通知的选择性加入开关；它与其他
监视列表默认值一起在 `/preferences/?section=watchlist` 编辑。`email_allow` 仍会
门控所有 wiki 邮件，因此两个开关都必须打开。

`user.WatchlistNotice` 为每个 `(user, revision)` 记录一次成功发送，含页面和
`sent_at`。唯一约束是消费端的幂等键，两个外键都会级联。

`apps.user.services.watchlist_notifications.notify_watchlist_changes(limit=None)`
从最旧开始读取 `revision.created` outbox 事件（每次最多 `limit` 个事件；`None`
读取整个日志），并为每个监视者发送一条纯文本消息。它**不会**把 outbox 事件标记
为已投递，因此 relay 和其他消费者仍能收到它们。对每个事件，它加载修订和页面，
排除作者，并要求监视者活跃、未删除、拥有已确认地址、`email_allow=True` 且
`watchlist_email=True`；缺失偏好行不符合条件。已删除/已隐藏页面和已隐藏修订会被
完全跳过，因此不会泄露标题、编辑者或摘要。邮件不可用时，每个候选人都计为跳过，
且不记录通知。

去重和投递按监视者各一个事务：通知插入和消息发送都在 `transaction.atomic()` 内
完成，因此投递错误会回滚插入并在后续轮次重试，而唯一约束会阻止两个并发清扫重复
发送。清扫返回 `sent`/`skipped`/`failed` 并记录失败。消息携带页面标题、编辑者、
摘要、小编辑/机器人标志、修订永久链接和页面链接，并以 `DJANKI_SITE_URL` 为前缀。
`send_watchlist_change_email()` 只格式化一条消息；清扫拥有资格判断和去重。

`manage.py notify_watchlist [--limit N]` 是 cron 入口点，并打印
`sent=… skipped=… failed=…`。可在 `relay_outbox` 之后或独立运行；两种方式下它都
读取相同的事件行。


## 注册与登录

`apps.user.services.accounts.register_user` 在 `transaction.atomic()` 内创建账户，并在
以下情况拒绝：

- `SiteConfig.open_registration` 为 false（站点已关闭注册）；
- 用户名为空、超过 150 个字符或已被占用（不区分大小写）；
- 密码短于 `MIN_PASSWORD_LENGTH`（8）。

该服务从不启动会话。`apps.webui.views.accounts` 中的浏览器视图随后进行认证：

| 路由 | 行为 |
| --- | --- |
| `GET/POST /login/` | 渲染 `LoginForm`，进行认证，并重定向到安全的 `next`（忽略站外目标）或 `/`。 |
| `POST /logout/` | 结束会话；GET 返回 405，因此链接无法让读者退出登录。 |
| `GET/POST /register/` | 渲染 `RegisterForm`，调用 `register_user`，然后让新账户登录。已关闭的站点会渲染带有说明的页面，并且不创建任何内容。 |

注册现在还会拒绝来自带有 `no_create` 生效封禁的 IP 地址的请求（硬封禁和软封禁都
算）。发送邮件是可选功能；即使没有 SMTP，注册、登录、编辑和权限管理仍然可用。

## 会话与设备

`UserSession` 是设备投影，Django 会话存储仍是权威。`apps.user.services.sessions`
负责会话生命周期：`begin_session` 写入登录层级、过期时间、`_us_*` 会话键和投影行；
`enforce_session_lifecycle` 由 `SessionSecurityMiddleware` 调用，负责收养旧会话、
强制空闲/绝对时限并按间隔触碰 `last_seen_at`；`end_session` 在登出时吊销当前行；
`revoke_session`/`revoke_all_sessions` 删除 Django 会话行并标记投影；
`on_password_changed` 在 `cycle_key()` 后重键当前行并吊销其他设备；
`enforce_device_limit` 在配置上限时淘汰最久未用的会话；`prune_sessions` 与
`manage.py prune_user_sessions` 清理旧行。

未勾选登录使用浏览器会话 cookie，空闲 12 小时、绝对 24 小时；勾选后空闲 30 天、
绝对 90 天。部署前的会话没有 `_us_*` 键，会在下次请求时按默认层级收养，因此部署
不会强制所有人退出。`/preferences/?section=sessions` 展示设备列表、逐设备吊销、
“退出其他所有会话”（可选同时吊销令牌与 bot 密码）以及最近 20 条私有认证事件。

## API 令牌、bot 密码与节流

`ApiToken` 保存 64 位十六进制密钥、标签、过期时间、最后使用、创建 IP 与吊销状态；
`apps.user.services.tokens` 提供创建、吊销、轮换与批量吊销。自己的令牌无需额外权限，
为他人创建需要 `user.change_user_rights`；明文密钥只在创建响应中出现一次。
`ApiTokenAuthentication` 接受 `Authorization: Token <key>`，拒绝过期、已吊销和
已删除用户的令牌。持有 `user.bot` 的用户可在偏好页或 `Special:BotPasswords` 创建
bot 密码；创建需要 `user.bot`，而列出和撤销在该权限被移除后仍可用。为他人创建仍
需要 `user.change_user_rights`。生成的密钥仅在直接 POST 响应中显示一次，并带
`Cache-Control: no-store`。bot 密码有意在账户密码更改后继续有效。

`user.AuthEvent` 是私有审计表（没有公开 API），`identifier_hash` 是节流键。
登录失败在 15 分钟内达到 10 次即返回通用错误；重置请求对未知标识也会记录，每小时
超过 5 次只停止发信并保持同一页面。未见过的设备/IP 组合可发送一次新设备邮件，
失败不会阻塞登录。`soft_delete_user` 要求 `user.change_user_rights`、拒绝自删、
幂等，并在一个事务中吊销会话、API 令牌与 bot 密码。

## 用户偏好

`UserPreferences` 使用类型化列保存：签名、界面语言、时区、邮件选项、监视列表默认值
（天数、行数、隐藏小编辑/机器人、编辑/创建时自动监视、`watchlist_email` 邮件通知）、
最近更改默认值（天数、行数、隐藏小编辑/机器人/匿名/已巡查/自己）以及
`rc_last_visit` 水位线。

`apps.user.services.preferences` 提供 `get_preferences`（按需创建）、
`update_preferences`、`recent_changes_defaults`、`watchlist_defaults` 和
`touch_recent_changes_visit`。未知字段被忽略；非法语言、时区或越界数值抛出
`InvalidPreferences`。登录和保存时把语言/时区写入 session，由
`LocaleMiddleware` 和 `UserTimezoneMiddleware` 读取。

## 用户权限与授权

`GroupGrant` 是仅追加的授权历史（授权人、时间、过期、原因、吊销字段）。生效 = 未吊销
且未过期。`apps.user.services.rights` 提供：

| 函数 | 行为 |
| --- | --- |
| `grant_group` | 创建或更新生效授权并加入成员关系 |
| `revoke_group` | 吊销生效授权并移除成员关系 |
| `change_user_groups` | 带审计的添加/移除（原因、可选过期）；需要 `user.change_user_rights`；拒绝修改自己和移除最后一位行政员 |
| `sync_user_groups` | 添加生效授权组，移除过期/吊销组，保留服务外分配的组 |
| `expire_group_grants` | 重新同步所有刚过期的用户 |
| `user_rights_state` | 用户组、隐式组、生效授权和权限 |

每次变更写入 `user.rights_changed` 操作日志。`manage.py sync_user_rights` 执行过期
清扫，可放入 cron。`GROUP_METADATA` 描述每个组；`*`、`user`、`autoconfirmed` 是隐式
组，不能通过服务分配。

## 自动确认

`maybe_autoconfirm(user)` 在 `SiteConfig.autoconfirm_age_days` 与
`autoconfirm_edit_count` 同时满足时把账户加入 `autoconfirmed`。它幂等、永不降级。
`page.created`/`page.edited` 钩子在修订写入后调用；登录信号也会检查仅满足年龄条件的
账户。

## 邮件

`apps.user.services.email` 提供邮件确认（三天签名令牌，确认前不改地址）、密码重置
（视图生成 `default_token_generator` 链接）、用户间邮件（需要 `user.send_email`、
发送者地址已确认、接收者未退出）以及 `email_available`。默认使用控制台后端；生产在
设置 `DJANKI_EMAIL_HOST` 后使用 SMTP。测试使用 locmem 后端。

## 保护过期通知

`user.ProtectionExpiryNotice` 为每个 `(protection, kind, expires_at, user)`
记录一次成功通知。`kind` 为 `soon` 或 `expired`；`expires_at` 在发送时快照
保护过期时间，因此更改日期会产生新通知；`sent_at` 记录投递。两个外键都会级联。

`apps.user.services.protection_notifications.notify_protection_expiry()` 扫描
非空 `PageProtection.expires_at` 行，并将其分类为 `expired`
（`expires_at <= now`）或 `soon`（`now < expires_at <= now + warning_days`）。
它跳过软删除或已隐藏页面（包括已隐藏的当前修订）和 `open` 级别。收件人是
保护者（`set_by`）加上页面的监视者；每个人都必须活跃、未删除、拥有已确认地址，
且未设置 `UserPreferences.email_allow=False`（缺失行表示允许）。邮件不可用时，
每个候选人都计为跳过。投递失败会被记录并计为失败，且不写去重行，因此后续运行
会重试。去重插入在自己的 savepoint 中运行；如果并发清扫已经记录了同一通知，重放
会计为跳过而不是已发送。

`manage.py notify_protection_expiry [--days N]` 是 cron 入口点，并打印
`sent=… skipped=… failed=…`。`DJANKI_PROTECTION_EXPIRY_WARNING_DAYS`（默认 7）
设置警告窗口，也驱动保护日志的 `soon` 筛选。消息通过 `DJANKI_SITE_URL` 链接到
页面和 `/special/protection-log/`。`send_protection_expiry_email()` 格式化一条
消息；清扫拥有资格判断和去重。

## 浏览器路由

| 路由 | 行为 |
| --- | --- |
| `GET/POST /preferences/` | 资料、最近更改、监视列表、邮件、密码分区 |
| `GET/POST /password-reset/` | 申请重置链接；始终报告成功 |
| `GET/POST /password-reset/<uidb64>/<token>/` | 设置新密码 |
| `GET /confirm-email/<token>` | 确认待定地址 |
| `GET /contributions/<username>` | 资料与分页贡献；也接受 IP |
| `GET /user/<name>` / `/user/<name>/talk` | 重定向到 `User:`/`User talk:` 页面 |
| `GET/POST /user/<name>/email` | wiki 中介邮件（`user.send_email`） |
| `GET/POST /special/user-rights/` | 载入账户并修改用户组（`user.change_user_rights`） |
| `GET /special/group-rights/` | 组 × 权限矩阵 |
| `GET/POST /special/block/` | 放置封禁（`user.block_user`），支持邮件/讨论页/隐藏选项 |
| `GET/POST /special/unblock/` | 按目标或 `#123` 封禁 ID 解除封禁（`user.unblock_user`） |
| `GET/POST /special/bot-passwords/` | 仅限所有者的机器人密码管理；创建需要 `user.bot`，列出/撤销不需要 |

## API

| 方法 | 路由 |
| --- | --- |
| GET | `/api/v1/users/{id}/` |
| GET/POST | `/api/v1/users/{id}/rights/` |
| GET/PATCH | `/api/v1/users/me/preferences/` |
| GET | `/api/v1/users/{id}/contributions/` |
| GET | `/api/v1/groups/` |
| POST | `/api/v1/revisions/{lookup}/patrol` |

MediaWiki 适配器提供 `meta=userinfo`（权限、选项、编辑数、注册时间、邮件）、
`action=options`、`action=userrights`、`action=block`、`action=unblock`、
`action=patrol`、`list=usercontribs` 和 `list=blocks`；`list=allusers` 接受
`augroup`/`auprefix`/`auprop`，`list=recentchanges` 接受
`rchide`/`rcshow`/`rcnamespace`/`rcuser`。部分封禁在 `action=block` 上使用以
竖线/逗号分隔的 `actionrestrictions`、`pagerestrictions` 和
`namespacerestrictions` 参数；`list=blocks` 返回分组后的数组。
