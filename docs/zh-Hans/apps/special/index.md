# Special 应用

`apps.special` 负责 wiki 管理页面的运维读模型和查询视图。最初的操作历史端点是
`GET /api/v1/operations/`。

## 范围

- `OperationLog` 是一个仅追加的统一日志，记录页面创建/编辑/移动/删除/恢复、保护、
  封禁/解封以及文件事件。
- 可按事件、目标类型/ID/标题以及包含端点的 `since`/`until` 时间戳筛选历史；结果
  分页返回，且需要 `core.read`。

## 接口

- `OperationLog` 订阅核心的 `operation` 钩子。领域事件与日志行在同一事务中写入。
- 所有视图都要求经过权限服务的检查；匿名访问遵循 `SiteConfig.anonymous_read`。

## 列表框架

`services/listings.py` 定义了 `Column`、`Param` 和 `Listing`，以及 `LISTINGS` 注册表、
`get_listing`、`listing_sections` 和 `resolve_params`。每个列表提供
`source(request, params)`（返回 `QuerySet` 或一个序列）和 `row(obj)`（返回预格式化的
单元格）。`services/cells.py` 为页面、标题、修订和普通值构建 `{"text", "url"}` 单元格。
`services/visibility.py` 应用与 `visible_pages` 相同的已隐藏过滤器。已删除页面仅对
没有 `can_view_deleted` 的调用者由数据源过滤，因此具备删除能力的管理员仍可审计
删除历史。删除/恢复的日志行需要 `can_view_deleted`。迁移 0009 为现有 wiki
回填链接投影；`manage.py rebuild_link_bindings` 仍是修复命令。列表还可以提供可选的
`decorate` 钩子；渲染器会用页面的对象调用它一次，以便批量解析关联值而不产生 N+1
查询（专用日志用它解析页面命名空间）。通用 Web 视图每页 50 条，需要 `core.read`，
并遵循列表的 `required_action`（封禁列表需要 `user.block_user`）。

目录涵盖新页面、损坏/双重重定向、孤立页面、重定向、所有页面、受保护页面/标题、
保护日志、短/长页面、修订最多/分类最多、未分类页面、分类、文件
（全部/最新/未使用/重复/媒体/MIME）、被链接最多的文件、未使用/被嵌入最多的模板、
未使用分类、活跃的用户/IP/段封禁
（ADR 0012）、活跃用户、用户贡献、用户、用户组和操作日志。链接报告涵盖待创建页面/
模板/分类/文件、链入页面、被链接最多的页面、相关更改、外部链接搜索和孤立讨论页。
`/special/page-info/`、`/special/category-tree/`、`/special/statistics/`、
`/special/version/` 和 `/special/namespaces/` 是基于相同投影构建的定制视图；
`/special/random/` 重定向到一个随机的可见页面。

### 专用日志

`/special/log/<log_type>/` 从统一 `OperationLog` 渲染一种 MediaWiki 风格日志类型：
`delete`、`block`、`rights`、`upload`、`move` 和 `patrol`。未知类型返回 404，统一的
`/special/log/` 列表保持不变。目录位于 `services/catalog/logs.py`；
`get_log_listing()` 选择一个声明式 `Listing`，共享的 Web 渲染器提供筛选和 50 行分页。
每个页面显示时间戳、动作、目标、执行者、原因和类型特定详情（封禁过期/标志、新增/
移除的组、上传大小、旧 → 新标题、巡查状态）。目标链接到页面、文件、修订或贡献视图，
页面命名空间通过列表的 `decorate` 钩子在一次查询中解析。

筛选为 `target`（部分标题）、`performer` 和 `days`（1–3650，留空表示全部时间）。
`services/operations.py` 暴露 `LOG_TYPE_EVENTS` / `EVENT_LOG_TYPES` 和
`visible_log_history()`：删除/恢复行需要 `core.delete_page` 或
`core.suppress_page`；已删除目标需要 `can_view_deleted`；已隐藏页面和修订需要
`core.suppress_page`；IP 形状的封禁行需要 `user.block_user`。封禁日志页面本身要求
`user.block_user`，而权限、上传、移动和巡查页面只要求 `core.read`。统一日志的事件
单元格链接到匹配的专用页面，每个日志页面携带 tab 条，封禁、权限、上传和移动界面
链接到各自的日志。特殊页面索引增加 Logs 分区。参见 ADR 0032。

### 保护日志

`/special/protection-log/` 按时间倒序渲染 `core.ProtectionLog`，包含页面、操作、
旧 → 新级别、级联、过期、执行者、原因和时间。筛选为 `page`（规范化部分标题）、
`action`、`level`（新级别）、`expiry`（`indefinite`、`expired`、`active` 或
`soon`）和 `performer`。`soon` 使用 `DJANKI_PROTECTION_EXPIRY_WARNING_DAYS`；
`active` 表示任何未过期行，因此包含 `soon` 选中的行。数据源应用
`apply_visibility(..., lookup="page")`，并对没有 `can_view_deleted` 的调用者隐藏
软删除页面；具备删除能力的管理员可以审计它们，而已隐藏历史绝不会泄露给没有审核
权限的读者。没有专用视图：通用列表渲染器提供分页和筛选表单。

## 用户与权限页面

| 路由 | 权限 | 行为 |
| --- | --- | --- |
| `/special/user-rights/` | `user.change_user_rights` | 载入账户，带原因与可选过期添加/移除用户组，并显示授权历史 |
| `/special/group-rights/` | `core.read` | 带标签、描述与成员数的组 × 权限矩阵 |
| `/special/block/` | `user.block_user` | 封禁用户名、IP 或 CIDR 范围，支持原因、过期、自动封禁、禁止创建、禁止邮件、讨论页与隐藏用户选项 |
| `/special/unblock/` | `user.unblock_user` | 解除用户名、IP 或 CIDR 范围的生效封禁，或按 `#123` 封禁 ID 解除一行 |

这些页面调用 `apps.user.services.rights` 与 `apps.user.services.blocks`，不增加新的写
路径。`users` 列表接受 `prefix` 与 `group` 参数，`active-users`/`users` 行链接到
`/contributions/<name>`。

`blocks` 列表增加 `Restrictions` 列（`hidden`、`no email`、`talk allowed`、`soft`）
以及基于 ID 的 `Unblock` 链接。其行渲染器接收请求用户并调用
`Block.display_target_for(user)`，因此 `hide_user` 目标会对没有 `user.hide_user` 的
调用者显示为 `(hidden)`（包括持有 `user.block_user` 但没有隐藏权限的调用者）。该列
还会为部分封禁渲染 `action: …`、`page: …`、`namespace: …` 限制徽章（参见
[ADR 0035](../../arch/decisions/0035-partial-blocks.md)）。

## 标签管理

`GET/POST /special/tags/`（`wiki-special-tags`，别名 `/wiki/Special:Tags`）是
ADR 0026 所述变更标签注册表的浏览器界面。它列出 `core.ChangeTag` 行，含名称、
显示名、描述、活跃状态、使用次数、定义者和定义时间，按 `q` 和 `active` 筛选，
每页 50 条。列表需要 `core.read`；定义表单和逐行激活/停用按钮需要
`core.manage_change_tags`，并受 CSRF 保护。所有写入都调用 `define_change_tag` /
`set_change_tag_active`，因此页面不新增领域路径，停用也绝不会移除历史
`RevisionTag` 行。特殊页面索引在管理权限之后链接该页面。参见 ADR 0034。

## 维护操作

`GET /special/maintenance/` 列出七项操作：重建标题绑定、分类绑定、链接绑定、文件使用、
模板绑定和界面消息，外加内容垃圾回收。每项操作都是一个受 CSRF 保护的
`POST /special/maintenance/<slug>/`，需要 `core.run_maintenance`；`mode=check` 为只读，
`mode=run` 会写入并记录一行 `maintenance.*` 操作日志。GC 执行运行时还额外要求
`confirm=yes`。

## 非目标

- 不新增写入路径——特殊页面只编排现有服务。
- 账户自助属于 user 应用和 `/preferences/`。唯一的例外是 `Special:BotPasswords`，
  它是对同一 bot 凭据服务和同一共享卡片、仅限所有者的专用视图；更广泛的资料、
  密码、邮件和会话管理仍留在偏好设置中。
