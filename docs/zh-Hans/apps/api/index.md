# API 应用

REST API 使用 Django REST Framework，OpenAPI 由 `drf-spectacular` 生成。参见 [ADR 0006](../../arch/decisions/0006-drf-api-and-versioning.md)。

## 基础 URL

- `/api/v1/` — REST 端点
- `/internal/v1/` — 服务间端点，从公共 schema 中排除，并受共享的 `DJANKI_INTERNAL_TOKEN` 门控（`POST parse`、`GET search`）
- `/api/schema/` — OpenAPI 文档
- `/api/docs/` — Swagger UI

## 认证

- 面向浏览器客户端的会话认证。
- 面向工具的第一方 API 令牌（`apps.user.authentication.ApiTokenAuthentication`）：
  `Authorization: Token <key>`，带过期时间、最后使用记录与吊销；令牌在
  `/api/v1/tokens/` 创建、轮换和吊销，明文只返回一次。
- 机器人凭证使用 `Authorization: Bot <credential-uuid>:<secret>`；密钥由 `/api/v1/bot-credentials/` 一次性签发，并且只以密码哈希形式存储。
- OAuth2 bearer 令牌通过配置的 HTTPS 内省端点校验，并映射到已有的 Djanki 用户名。
- 匿名读取遵循 `SiteConfig.anonymous_read`；匿名写入会被拒绝。

## 端点

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET/POST | `/api/v1/pages/` | 列出或创建页面（`content_model` 默认为 `markdown`） |
| GET/POST | `/api/v1/tokens/` | 列出调用者的 API 令牌或签发一个（明文密钥只返回一次） |
| DELETE | `/api/v1/tokens/{id}/` | 吊销调用者的一个令牌 |
| POST | `/api/v1/tokens/{id}/rotate/` | 吊销并重新签发，只返回一次新密钥 |

页面创建接受 `content_model`（默认为 `markdown`，为兼容性可使用 `wikitext`/`text`）。编辑会保留槽位现有的内容模型；MediaWiki `action=edit` 只能编辑 wikitext 页面，并以 wikitext 创建新页面。
| GET | `/api/v1/operations/` | 按事件、目标和时间过滤的分页操作 |
| GET | `/api/v1/search/?q=...` | 搜索当前页面标题、文本和属性 |
| POST | `/api/v1/bot-credentials/` | 签发一次性机器人密钥（需要用户权限管理权限） |
| DELETE | `/api/v1/bot-credentials/{uuid}/` | 撤销机器人密钥 |
| POST | `/api/v1/files/` | 上传文件或创建新版本（multipart） |
| GET | `/api/v1/files/{id}/` | 以附件形式下载文件 |
| GET | `/api/v1/files/{id}/revisions/` | 文件上传历史 |
| POST | `/api/v1/files/{id}/move` | 移动文件标题 |
| GET | `/api/v1/recent-changes/?tag=NAME` | 可见页面修订的按时间倒序分页摘要，可选按变更标签过滤 |
| GET/POST | `/api/v1/tags/` | 列出变更标签注册表（`name`/`active` 筛选）或定义/更新标签 |
| PATCH | `/api/v1/tags/{name}/` | 激活或停用标签（`active`） |
| GET | `/api/v1/tags/{name}/revisions/` | 供审核者使用的分页修订应用记录 |
| GET | `/api/v1/pages/{id}/` | 页面元数据 |
| DELETE | `/api/v1/pages/{id}/` | 软删除 |
| POST | `/api/v1/pages/{id}/edit` | 创建修订 |
| GET | `/api/v1/pages/{id}/revisions/` | 分页历史 |
| POST | `/api/v1/pages/{id}/restore` | 恢复软删除的页面 |
| POST | `/api/v1/pages/{id}/move` | 重命名、重定向或交换 |
| POST | `/api/v1/pages/{id}/protect` |
| POST | `/api/v1/pages/{id}/rollback` | 回退一个用户最新的连续编辑（`base_revid`，`user_id`/`user` 之一，可选 `summary`） |
| POST/DELETE | `/api/v1/pages/{id}/watch` |
| GET | `/api/v1/watchlist/` | 设置保护 |
| GET | `/api/v1/revisions/{lookup}/` | 按 revid 或 `p42-r7` 获取修订，含主槽位大小和 SHA-1 |
| GET | `/api/v1/revisions/{lookup}/slots/` | 仅槽位映射 |
| GET | `/api/v1/titles/?title=...&namespace=0` | 解析标题/别名/重定向 |
| GET | `/api/v1/titles/bindings/?title=...` | 绑定历史 |
| GET | `/api/v1/categories/members/?title=...&namespace=14` | 分类的活跃成员 |
| GET | `/api/v1/categories/bindings/?title=...&namespace=14` | 成员区间历史 |
| POST | `/api/v1/users/{id}/block` | 创建用户封禁 |
| POST | `/api/v1/users/{id}/unblock` | 解除活跃的用户封禁 |
| GET | `/api/v1/users/{id}/blocks/` | 封禁历史 |
| GET | `/api/v1/users/{id}/` | 公开资料：用户组、编辑数、注册时间、封禁状态 |
| GET/POST | `/api/v1/users/{id}/rights/` | 读取组/授权/权限；用 `add`、`remove`、`reason`、`expires_at` 修改 |
| GET/PATCH | `/api/v1/users/me/preferences/` | 读取或部分更新调用者偏好 |
| GET | `/api/v1/users/{id}/contributions/` | 分页贡献（`namespace`、`before`、`limit`） |
| GET | `/api/v1/groups/` | 用户组元数据与权限 |
| POST | `/api/v1/revisions/{lookup}/patrol` | 标记/取消标记修订为已巡查 |
| POST | `/api/v1/blocks/` | 封禁用户、IP 或 CIDR 范围（恰好一个 `target_*` 字段） |
| POST | `/api/v1/blocks/lift` | 解除任意目标类型的封禁 |
| POST | `/api/v1/blocks/{id}/lift/` | 精确解除一个封禁及其派生自动封禁 |
| GET | `/api/v1/blocks/ip/?ip=...` | 覆盖某 IP 的活跃封禁 |
| GET | `/api/v1/revisions/{lookup}/diff/?against=...` | 槽位级比较（默认：父修订） |
| GET | `/api/v1/namespaces/` | 命名空间注册表：ID、名称、大小写规则 |
| GET | `/api/v1/pages/{id}/paragraphs/?revid=...` | 段落列表，含逐段落锁 |
| POST | `/api/v1/pages/{id}/paragraphs/lock/` | 申请独占段落锁 |
| DELETE | `/api/v1/pages/{id}/paragraphs/lock/{index}/` | 释放调用者的锁 |
| POST | `/api/v1/pages/{id}/edit-paragraphs/` | 段落级编辑：修订或待处理提议 |
| GET | `/api/v1/pages/{id}/merge-proposals/?status=...` | 供审核的合并提议 |
| GET | `/api/v1/pages/{id}/merge-proposals/{pid}/` | 含逐段落状态的提议详情 |
| POST | `/api/v1/pages/{id}/merge-proposals/{pid}/decide/` | 采纳/拒绝段落 |
| POST | `/api/v1/pages/{id}/merge-proposals/{pid}/apply/` | 将已采纳段落落为修订 |
| POST | `/api/v1/pages/{id}/merge-proposals/{pid}/withdraw/` | 撤回待处理提议 |
| GET/POST | `/api.php` | MediaWiki 兼容的 `query`/`parse` 和写入操作 |

`/api/v1/operations/` 接受可选的 `event`、`target_type`、`target_id`、`target_title`、`since` 和 `until` 过滤器；`since` 与 `until` 是包含端点的 ISO-8601 时间戳。除非调用者拥有已删除内容审核权限（`core.delete_page` 或 `core.suppress_page`），否则删除/恢复事件会被隐藏；没有 `user.block_user` 时，`ip` 和 `ip_range` 目标会被隐藏。

贡献端点在没有 `core.suppress_page` 时隐藏已隐藏修订，把行限制为调用者可见的页面，并预取每一行的标签关系，因此 `tags` 字段不会为每个修订发出一次查询。

读取端点需要 `read` 权限：`/api/v1/categories/members/`、`/api/v1/categories/bindings/`、`/api/v1/titles/bindings/`、`/api/v1/users/{id}/blocks/`、`/api/v1/blocks/ip/` 以及 MediaWiki `meta=siteinfo`。页面级隐藏由 `core.suppress_page` 门控，删除由 `core.delete_page`（或 `core.suppress_page`）门控；没有这些权限的调用者，标题与分类绑定历史会隐藏已隐藏/已删除的页面标题。

页面响应包含：

- `protection` — 活跃的 `action → level` 映射
- `protections` — 完整的结构化保护行（级别、过期时间、设置者、原因）
- `categories` — 活跃且读者可见的分类标题；服务端管理的
  `CategoryBinding.is_tracking` 行会被省略，以匹配 Web 页脚和 MediaWiki 默认的
  `prop=categories` 输出

修订响应（`current_revision`、历史行和修订详情）包含 `tags`，即已应用的变更标签名。
最近更改会预取标签关系并接受 `?tag=NAME`；未知标签只会返回空 feed。

### 标签管理

`GET /api/v1/tags/` 返回分页注册表行（`name`、`display_name`、`description`、
`active`、`usage_count`、`defined_by`、`defined_by_name`、`defined_at`）。它接受
`name`（不区分大小写的子串）和 `active`（类布尔值）筛选。`POST /api/v1/tags/`
接受 `name`、可选的 `display_name` 和 `description`，并通过 `define_change_tag`
创建或更新定义；只有非空展示字段会更新，活跃状态不受影响。
`PATCH /api/v1/tags/{name}/` 接受 `active` 并调用 `set_change_tag_active`。读取
需要 `core.read`，写入需要 `core.manage_change_tags`，未知名称返回
`400 unknown_tag`。无效 slug 为 `400 validation_error`，且注册表保持不变。

`GET /api/v1/tags/{name}/revisions/` 为审核者列出应用行：`tag`、`revid`、`slug`、
`page_id`、`page_rev_number`、`revision_created_at`、`revision_deleted`、
`revision_suppressed`、`applied_by`、`applied_by_name` 和 `applied_at`。已删除
页面上的修订和已删除修订会被排除；已隐藏修订需要 `core.suppress_page`。参见
[ADR 0034](../../arch/decisions/0034-tag-administration.md)。

## 写入契约

每次编辑、移动、删除、恢复、保护和回退变更都需要 `base_revid`。不匹配会返回
`409 edit_conflict`，且数据库保持不变。非冲突的回退失败（顶部修订由其他用户所作，或
连续编辑到达第一个修订）使用 `400 rollback_error` 信封。

```json
{
  "base_revid": 12,
  "comment": "Update title",
  "properties": {
    "schema": 1,
    "titles": {"primary": "Main Page", "aliases": ["Home"]}
  },
  "additional_slots": {
    "footer": {"content_model": "text", "content": "Page footer"}
  },
  "tags": ["rollback"]
}
```

页面创建、编辑、移动、删除、恢复和保护接受可选的 `tags` 数组。标签会在与修订
相同的事务中校验并写入（动作不写修订时则记录到操作日志详情）；未知或非活跃标签
返回 `400 unknown_tag` / `inactive_tag` 且数据库保持不变。应用标签需要
`core.apply_change_tags`。

页面创建和编辑接受 `additional_slots`。每个附加槽位把角色名映射到 `{"content_model": "...", "content": ...}`；未变更的槽位会被复用或自动携带。

## 错误包络

```json
{
  "error": {
    "code": "edit_conflict",
    "message": "The page changed since base_revid",
    "details": {"base_revid": 10, "current_revid": 11, "current_slug": "p7-r5"}
  }
}
```

领域错误映射为：400 校验/标题/内容/封禁错误，403 权限，404 页面/修订/用户/封禁未找到，
409 编辑/标题冲突或重定向循环。`BlockNotFound` 使用 `block_not_found`；按封禁 ID
解除非生效行返回 `400 invalid_block`。

## 封禁请求

```json
{
  "reason": "vandalism",
  "expires_at": "2026-12-01T00:00:00Z",
  "autoblock": false,
  "no_create": false,
  "noemail": true,
  "allow_usertalk": false,
  "hide_user": false,
  "restrictions": [
    {"kind": "action", "value": "edit"},
    {"kind": "page", "value": "Protected Article"},
    {"kind": "namespace", "value": "1"}
  ]
}
```

`expires_at` 可为 `null` 表示无限期封禁。`noemail` 默认为 `true`，因此新封禁保留
历史的“被封禁用户不能发邮件”规则；传入 `false` 可允许邮件。`allow_usertalk` 与
`hide_user` 仅对用户目标接受。`hide_user` 需要 `user.hide_user`，否则返回
`400 invalid_block`。过去的过期时间、自我封禁以及针对已删除用户的封禁会返回
`400 invalid_block`。

`restrictions` 可选。省略或为 `null` 表示站点级封禁。非空的 `{kind, value}` 对象
列表创建部分封禁：`action` 值在白名单中（`edit`、`create`、`move`、`delete`、
`upload`、`email`），`page` 值是规范化标题键，`namespace` 值是注册表 id（或命名
空间名称）。空列表、重复对、未知 kind/action/namespace 或无效标题会返回 `400`，
既可能是 `invalid_block`，也可能在序列化器先拒绝形状时返回 `validation_error`
信封。`hide_user` 不能与限制组合。

封禁创建/列表响应会暴露这些标志以及嵌套的 `restrictions` 数组。隐藏目标序列化为
`target: null`、`target_username: null` 和 `target_label: "(hidden)"`，且除非
调用者是目标或持有 `user.hide_user`，其限制会被清空。
`POST /blocks/{id}/lift/` 返回 `{"unblocked": N, "block_id": id}`
并解除该行及其派生自动封禁。

## 保护请求

```json
{
  "base_revid": 12,
  "protection": {"edit": "sysop", "move": "autoconfirmed"},
  "expires_at": "2026-12-01T00:00:00Z",
  "reason": "edit war",
  "cascade": true
}
```

`expires_at` 作用于请求中的每个操作。使用级别 `open` 可移除保护。`cascade` 会把配置的级别应用到受保护页面直接或间接嵌入的页面。每次变更都会追加一行保护日志。

## 段落编辑

参见 [ADR 0013](../../arch/decisions/0013-paragraph-locks-and-merge-proposals.md)。

```json
{
  "base_revid": 12,
  "paragraphs": [{"index": 1, "text": "Rewritten paragraph"},
                 {"index": 3, "text": "New paragraph", "insert": true},
                 {"index": 4, "deleted": true}],
  "comment": "Copy edit",
  "apply": false
}
```

- 当 `base_revid` 为当前值时，响应为 `{"result": "revision", ...}`。
- 当 base 已过期时，服务会进行三方合并：在没有段落冲突时，`apply: true` 会将合并后的文本落库（`"auto_merged": true`）；否则默认返回 `{"result": "proposal", ...}` —— 一个待审核的产物。后续编辑者可以列出提议，逐项决定 `adopted`/`rejected`，然后 `apply` 会将已采纳的段落落为新修订（响应会报告 `overridden_indices` 和 `skipped_indices`）。
- 段落锁：通过 `POST .../paragraphs/lock/`（`{"paragraph_index": 1, "base_revid": 12, "ttl_seconds": 900}`）申请，通过 `DELETE .../paragraphs/lock/1/` 释放。对已被他人锁定段落的提交修改会返回 `409 paragraph_locked`；当段落文本发生变化时，锁锚点会自动失效。

领域错误：409 `paragraph_locked`、404 `merge_proposal_not_found`、409 `invalid_merge_proposal_state`。

## MediaWiki 兼容性

`/api.php` 支持一个刻意保持精简的 `action=query/parse/edit/move/delete/undelete/protect/upload/watch/options/userrights/block/unblock/patrol/maniptags/rollback` 子集。查询使用 GET；编辑、移动和用户管理动作使用 POST，并在适用处需要 `baserevid`。可识别来自当前命名空间注册表的命名空间前缀。请求会转换为与 REST 相同的核心服务；不支持的操作和属性不会被模拟。成功时使用 MediaWiki 风格的响应对象，而错误仍保留 Djanki 的标准错误包络。领域模型保持独立于 MediaWiki 的响应结构。

`action=edit`、`move`、`delete`、`undelete`、`protect` 和 `upload` 接受竖线分隔的
`tags` 参数。适配器调用相同的标签感知服务，因此未知/非活跃标签会使动作失败。
`action=maniptags`（POST）接受 `revid` 以及 `tags`/`addtags` 和/或 `removetags`，
调用 `apply_revision_tags` / `remove_revision_tags`，要求
`core.apply_change_tags`，并返回修订的有效标签名。

`action=rollback` 仅支持 POST，接受 `title` 或 `pageid`、目标 `user`（用户名）、
可选的 `summary` 以及 MediaWiki `token` 参数。它调用 `rollback_page()`，该服务要求
`core.rollback`（以及常规编辑检查），回退目标最新的连续编辑，应用 `rollback` 标签，
并返回 `rollback: {title, pageid, old_revid, new_revid, summary}`（含历史拼写
`oldrevid`/`newrevid`）。顶部修订由其他用户所作、连续编辑到达第一个修订，或基础修订
过期时会显式失败；`token` 为客户端兼容而接受，与适配器的其他写入动作一样，因为认证
由会话/API 凭据类处理。

`action=delete` 与 `action=undelete` 仅支持 POST，接受 `title` 以及可选的 `baserevid`/`reason`，并调用 `delete_page` / `restore_page`；服务会强制删除权限。Undelete 通过其已释放的标题绑定历史找到软删除的页面。

`action=upload` 仅支持 POST multipart，接受 `file` 以及可选的 `filename` 和 `comment`，并通过文件服务存储文件（文件服务会强制上传权限）。

`action=protect` 仅支持 POST，接受 `title`、MediaWiki `edit=sysop|move=autoconfirmed` 形式的 `protections`、可选的 ISO-8601 或 `infinite` 的 `expiry`，以及 `reason`，然后使用解析后的映射调用 `protect_page`。

`action=watch`（POST）将页面加入或移出调用者的监视列表；传入 `unwatch=true` 可移除。

`action=options`（POST）用 MediaWiki 风格名称（`language`、`timezone`、`signature`、
`rc_days`、`rc_limit`、`hideminor`、`hidebots`、`hideanons`、`hidepatrolled`、
`hidemyself`）修改调用者偏好。`action=userrights`（POST）接受 `user` 以及竖线分隔的
`add`/`remove`、可选的 `expiry` 和 `reason`，并调用带审计的权限服务。`action=block`
接受 `user`（用户名、IP 或 CIDR 网段）以及适用时的 `expiry`、`reason`、`autoblock`、
`nocreate`、`softblock`、`noemail`、`allowusertalk` 和 `hideuser`；仅限账户的标志
对 IP 目标会被拒绝，`hideuser` 需要 `user.hide_user`。`action=unblock` 接受 `user`
或 `id`（单个封禁行）以及可选的 `reason`。`action=patrol` 接受 `revid` 并标记其
为已巡查。`list=blocks` 报告 `noemail`/`allowusertalk`/`hideuser`，并把隐藏用户名
渲染为 `(hidden)`；`list=logevents` 会对没有 `hideuser` 的调用者遮蔽隐藏封禁目标。

`action=parse`（GET 或 POST）接受 `page`（或 `title`）以及命名空间，返回 `parse: {title, pageid, revid, text: {"*": html}}`，其中 HTML 由 `expand_templates` + `render_wikitext` 在调用者的读取权限下生成。

`action=query` 支持 `list=allpages|allimages|allusers|allcategories|search|recentchanges|prefixsearch|logevents|watchlist|usercontribs|blocks|tags` 作为 `title` 的替代。`allpages` 返回按命名空间和标题排序的活跃主标题（使用 `aplimit`）；`search` 使用搜索服务，接受 `srsearch`/`srlimit`，返回页面 ID、标题和摘要；`recentchanges` 返回按从新到旧混排的编辑行与操作日志行（`rclimit`）。`rctype=all|revision|log` 默认为 `all`；`revision` 复现历史仅编辑行。编辑行携带 `type=edit`、revid、old_revid、用户、时间戳、注释、标志、巡查状态和 `tags`。日志行携带 `type=log`、`logid`、`logtype`、`logaction`、`details`、`revid: null`，当目标是页面或修订时还携带 `pageid`。`rclogtype` 把日志行收窄到 `delete`、`block`、`rights`、`upload`、`move` 或 `patrol`，未知值是 `400`。该模块接受 `rchide`/`rcshow`（`minor`、`bot`、`anons`、`liu`、`patrolled`、`myself`、`hidelog`，以及变更标签名）、`rctag` / `tagfilter`、`rcnamespace` 和 `rcuser`。删除/恢复行需要已删除内容审核权限，每个封禁行需要 `user.block_user`，隐藏的封禁目标渲染为 `(hidden)`。变更标签筛选应用于修订应用并省略日志行。续页仍基于偏移量：`rccontinue` 是已返回的合并行数。参见 [ADR 0037](../../arch/decisions/0037-recent-changes-log-rows.md)。`prefixsearch` 按规范化前缀匹配活跃标题（`pssearch`/`pslimit`）；`watchlist` 列出已登录调用者监视的页面（`wllimit`）；`allusers` 接受 `augroup`、`auprefix` 和 `auprop=groups|editcount|registration`；`allcategories` 枚举分类标题（`aclimit`/`acfrom`）；`allimages` 列出活跃文件记录，含 `ailimit`/`aifrom` 和下载 URL；`usercontribs` 返回一个账户或 IP 的编辑（`ucuser`、`uclimit`、`ucnamespace`、`ucstart`、`ucend`）；`blocks` 按 `bkusers` 或 `bkip` 列出活跃封禁（`bklimit`）；`logevents` 将操作日志条目映射为 MediaWiki 日志类型/操作（`letype`/`lelimit`），并在没有删除审核权限时隐藏删除日志，同时对没有 `hideuser` 的调用者遮蔽隐藏封禁目标；`tags` 列出变更标签注册表（`tgtag`/`tglimit`/`tgcontinue`/`tgprop`）。没有审核权限时，已删除和已隐藏页面会被隐藏；未知的 list 模块或日志类型会返回 `400`。

`list=tags` 接受 `tgtag`（可重复或用竖线/逗号分隔的名称）、`tglimit`（1–500，默认 10）、`tgcontinue`（偏移量）和 `tgprop`（`name`、`displayname`、`description`、`active`、`defined`、`count`；默认 `name`）。`defined` 发出 ISO-8601 定义时间戳，`definedby` 发出定义操作者快照；`count` 是修订应用次数。未知 `tgprop` 值为 `400`，扫描耗尽时省略 `continue`。该模块要求 `core.read`。

列表模块支持 MediaWiki 续页：还有更多行时，响应会包含 `continue: {"continue": "||", "<module>continue": token}`；把每个续页键都回传（包括 `continue`）以获取下一页。`allpages`/`prefixsearch` 的令牌是标题键，而 `search`/`recentchanges`/`logevents` 的令牌是偏移量。模块耗尽时会省略 `continue`。

`action=query` 支持不带标题的 `meta=siteinfo|userinfo`：`siteinfo` 返回站点名称、命名空间注册表以及页面/文件计数；`userinfo` 返回调用者的 id/name/groups 或匿名标记。未知的 meta 会返回 `400`。

`action=query` 支持 `prop=info|revisions|categories|links|images|imageinfo|fileusage`。`inprop=url|protection` 会向 `prop=info` 添加 `fullurl` 和 MediaWiki 风格的 `editurl`（`/wiki/{title}?action=edit`），以及活跃保护行；未知的 inprop 会返回 `400`。`categories` 读取 properties 槽位并输出已注册的分类命名空间标题；`links` 使用解析器的链接提取，去除片段、去重并解析命名空间前缀；`images` 将唯一文件链接列为 File 命名空间标题；对 File 标题使用 `imageinfo` 会返回本地元数据（`url`、`size`、`sha1`、`mime`、`timestamp`、`user`）或 MediaWiki 的 `missing` 标记；`fileusage` 列出使用该文件的可见页面。使用 `prop=revisions` 时，`rvlimit`（1–500，默认 10）和 `rvprop=ids|timestamp|user|comment|size|flags|content|tags` 选择返回字段；修订按时间倒序，没有删除/隐藏审核权限时已隐藏修订会被隐藏，`content` 以经典的 `"*"` 键返回。未知的 prop 或 rvprop 会返回 `400`，而不是被忽略。

## 测试

```bash
uv run pytest apps/api/tests -q
```
