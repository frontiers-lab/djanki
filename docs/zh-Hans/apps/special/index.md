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
`services/visibility.py` 应用与 `visible_pages` 相同的已删除/已隐藏过滤器（调用方仍需
过滤 `is_deleted`）。删除/恢复的日志行需要 `can_view_deleted`。迁移 0009 为现有 wiki
回填链接投影；`manage.py rebuild_link_bindings` 仍是修复命令。通用 Web 视图每页 50 条，
需要 `core.read`，并遵循列表的 `required_action`（封禁列表需要 `user.block_user`）。

目录涵盖新页面、损坏/双重重定向、孤立页面、重定向、所有页面、受保护页面/标题、
保护日志、短/长页面、修订最多/分类最多、未分类页面、分类、文件
（全部/最新/未使用/重复/媒体/MIME）、被链接最多的文件、未使用/被嵌入最多的模板、
未使用分类、活跃的用户/IP/段封禁
（ADR 0012）、活跃用户、用户贡献、用户、用户组和操作日志。链接报告涵盖待创建页面/
模板/分类/文件、链入页面、被链接最多的页面、相关更改、外部链接搜索和孤立讨论页。
`/special/page-info/`、`/special/category-tree/`、`/special/statistics/`、
`/special/version/` 和 `/special/namespaces/` 是基于相同投影构建的定制视图；
`/special/random/` 重定向到一个随机的可见页面。

### 保护日志

`/special/protection-log/` 按时间倒序渲染 `core.ProtectionLog`，包含页面、操作、
旧 → 新级别、级联、过期、执行者、原因和时间。筛选为 `page`（规范化部分标题）、
`action`、`level`（新级别）、`expiry`（`indefinite`、`expired`、`active` 或
`soon`）和 `performer`。`soon` 使用 `DJANKI_PROTECTION_EXPIRY_WARNING_DAYS`；
`active` 表示任何未过期行，因此包含 `soon` 选中的行。数据源应用
`apply_visibility(..., lookup="page")` 并排除软删除页面，因此已隐藏和已删除的
历史不会泄露给没有审核权限的读者。没有专用视图：通用列表渲染器提供分页和筛选表单。

## 用户与权限页面

| 路由 | 权限 | 行为 |
| --- | --- | --- |
| `/special/user-rights/` | `user.change_user_rights` | 载入账户，带原因与可选过期添加/移除用户组，并显示授权历史 |
| `/special/group-rights/` | `core.read` | 带标签、描述与成员数的组 × 权限矩阵 |
| `/special/block/` | `user.block_user` | 封禁用户名、IP 或 CIDR 范围，支持原因、过期、自动封禁、禁止创建与软封禁 |
| `/special/unblock/` | `user.unblock_user` | 解除用户名、IP 或 CIDR 范围的生效封禁 |

这些页面调用 `apps.user.services.rights` 与 `apps.user.services.blocks`，不增加新的写
路径。`users` 列表接受 `prefix` 与 `group` 参数，`active-users`/`users` 行链接到
`/contributions/<name>`。

## 维护操作

`GET /special/maintenance/` 列出七项操作：重建标题绑定、分类绑定、链接绑定、文件使用、
模板绑定和界面消息，外加内容垃圾回收。每项操作都是一个受 CSRF 保护的
`POST /special/maintenance/<slug>/`，需要 `core.import_data`；`mode=check` 为只读，
`mode=run` 会写入并记录一行 `maintenance.*` 操作日志。GC 执行运行时还额外要求
`confirm=yes`。

## 非目标

- 不新增写入路径——特殊页面只编排现有服务。
- 账户自助属于 user 应用和 `/preferences/`。唯一的例外是 `Special:BotPasswords`，
  它是对同一 bot 凭据服务和同一共享卡片、仅限所有者的专用视图；更广泛的资料、
  密码、邮件和会话管理仍留在偏好设置中。
