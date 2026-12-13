# MediaWiki 功能调研与 Djanki 差距分析

日期：2026-12-06
状态：持续更新
来源：MediaWiki.org 帮助页（`Help:Recent_changes`、`Help:Preferences`、
`Help:User_rights`、`Help:Blocking_users`、`Help:Watchlist`、`Help:Reset_password`、
`Help:Email_confirmation`、`Manual:Autoconfirmed`）、MediaWiki API 文档，以及本仓库
在 `b38f5e8` 时的代码审计。

本文是用户与用户权限模块的输入。它记录完整的 MediaWiki 功能面、标注 Djanki 已有
的部分，并说明仍缺什么。最后一节把差距转化为优先级。

图例：

- **已实现** —— 存在且有测试覆盖。
- **部分** —— 有可用子集，缺口已注明。
- **缺口** —— 不存在。
- **不在范围** —— 需要 Djanki 有意不引入的子系统。

## 1. 阅读、编辑与内容

| 领域 | MediaWiki 行为 | Djanki 状态 |
| --- | --- | --- |
| 页面视图 | 命名空间、讨论页、重定向、段落锚点、可打印版 | 读取/渲染/重定向**已实现**；可打印版为**缺口** |
| 编辑 | 维基文本、编辑摘要、小编辑、预览、显示差异、段落编辑 | 主内容槽编辑、摘要和小编辑**已实现**；预览/显示差异和段落编辑为**缺口** |
| Markdown | MediaWiki 无原生支持 | 作为 Djanki 默认内容模型**已实现**（ADR 0015） |
| 编辑冲突 | 三方合并界面、段落级冲突 | **部分**：`base_revid` 冲突和段落合并提议已有；维基文本三方合并界面为**缺口** |
| 历史 | 页面历史、字节数、标签、巡查标记、修订删除 | **部分**：历史、差异和隐藏已有；巡查标记和逐行字节数为**缺口**（模块后已补巡查标记/字节数） |
| 差异 | 维基文本差异、渲染差异、移动端差异 | **部分**：统一文本差异和语义属性差异；渲染差异为**缺口** |
| 类别 | 分类页、排序键、隐藏分类、追踪分类 | **部分**：类别投影和成员列表；排序键、隐藏分类和追踪分类已实现 |
| 模板 | 嵌入、参数、解析器函数、Lua | **部分**：有界嵌入、核心解析器函数和 Scribunto 子集已实现；`mw.html` 仍为**缺口**（ADR 0027） |
| 文件 | 上传、描述页、图像映射、缩略图、文件历史、使用情况 | 存储、元数据、修订、使用和缩略图**已实现**；文件分类和非数字图像尺寸为**缺口** |
| 搜索 | 全文搜索、命名空间筛选、拼写建议、前缀搜索 | **部分**：修订同步搜索、前缀搜索和命名空间结果；建议为**缺口** |
| 语言链接 | 跨语言链接和语言选择器 | **缺口**（界面语言切换已有） |
| 界面消息 | `MediaWiki:` 命名空间、`editinterface`、语言子页面、`Common.css`/`Common.js` | **已实现**（ADR 0019）；Sidebar/小工具与复数覆盖语法仍是**缺口** |
| 扩展与钩子 | `$wgHooks`/HookContainer、扩展注册 | **已实现**为进程内类型化 action/filter 契约与插件宿主（ADR 0020）；进程外扩展**不在范围** |
| 页面评估/稳定版本 | 待审修订、稳定版本 | **不在范围**（需要审核队列子系统） |

## 2. 页面管理

| 功能 | MediaWiki | Djanki |
| --- | --- | --- |
| 移动/重命名 | 移动并留重定向、抑制重定向、交换 | **已实现**（`move_page`） |
| 删除/恢复 | 软删除、修订恢复、原因 | **已实现** |
| 保护/解除 | 编辑/移动/创建级联保护、过期、日志 | **已实现**；过期通知为**缺口** |
| 修订隐藏 | 对读者隐藏修订和日志 | **已实现**（`suppress_revision`） |
| 待审修订 | 发布前审核 | **不在范围** |
| 页面信息 | `action=info`、保护、监视人数、页面属性 | **部分**：特殊页面信息和 API info；监视人数为**缺口** |

## 3. 最近更改完整清单

MediaWiki 的 `Special:RecentChanges` 远不止按时间排列的修订列表。完整实现包含以下
部分；“模块后”表示本次用户与权限模块完成后的状态。

### 3.1 查询参数与筛选

| 参数/筛选 | 含义 | Djanki 模块前 | 模块后 |
| --- | --- | --- | --- |
| `days` | 最大天数 | **缺口** | 已实现 |
| `limit` | 最大行数（默认上限 500） | 固定分页 50 | 已实现（有界） |
| `namespace` | 一个或多个命名空间 | **缺口** | 已实现 |
| `hidebots` / `bots` | 隐藏/显示机器人编辑 | **缺口** | 已实现 |
| `hideminor` / `minor` | 隐藏/显示小编辑 | **缺口** | 已实现 |
| `hideanons` | 隐藏匿名编辑 | **缺口** | 已实现 |
| `hideliu` | 隐藏已登录编辑 | **缺口** | 已实现 |
| `hidemyself` | 隐藏自己的编辑 | **缺口** | 已实现 |
| `hidepatrolled` | 仅未巡查编辑 | **缺口**（无巡查模型） | 已实现 |
| `tagfilter` | 按变更标签筛选 | **缺口**（无标签） | 已实现 |
| `hidecategorization` | 隐藏分类变更 | **缺口** | **缺口**（分类在属性槽，不是独立 RC 行） |
| `hidelog` | 隐藏日志动作 | **缺口** | **缺口** |
| `subpageof` | 仅某页面的子页面 | **缺口** | **缺口** |
| `from`/`to` | 时间窗口 | **缺口** | 未暴露；`days` 覆盖常见需求 |
| 自上次访问以来的更改 | 每用户水位线 | **缺口** | 已实现 |

### 3.2 行内内容

| 行元素 | MediaWiki | Djanki 模块前 | 模块后 |
| --- | --- | --- | --- |
| `diff` 链接 | 与上一修订的差异 | RC 中**缺口** | 已实现 |
| `hist` 链接 | 页面历史 | **缺口** | 已实现 |
| 页面链接 | 当前标题 | 已实现 | 已实现 |
| 时间戳 | 用户时区 | 已实现（服务器时区） | 偏好时区 |
| 字节变化 | 绿/红 `(+N)`/`(-N)`，超过 500 加粗 | **缺口** | 已实现 |
| 新页面标记 | `N` | **缺口** | 已实现 |
| 小编辑/机器人标记 | `m` / `b` | 以 chip 显示 | 已实现 |
| 未巡查标记 | `!` | **缺口** | 已实现 |
| 用户页链接 | 注册编辑者 | **缺口**（纯文本） | 已实现 |
| 讨论页链接 | 用户讨论页 | **缺口** | 已实现 |
| 贡献链接 | 匿名编辑者 | **缺口** | 已实现 |
| 监视强调 | 监视标题加粗 | **缺口** | 已实现 |
| 编辑摘要 | 注释 | 已实现 | 已实现 |
| 标签 | 变更标签、回退标签 | **缺口**（无标签注册表） | 已实现（注册表、应用、API、RC 筛选和 `action=rollback`） |
| 日志行 | 封禁/删除/保护/上传/移动行混排 | **缺口** | **缺口**（已有统一操作日志，见 §9） |
| 感谢/回退链接 | 扩展级动作 | 不在范围 | 不在范围 |
| ORES/质量筛选 | 机器学习预测 | 不在范围 | 不在范围 |

### 3.3 呈现与投递

| 功能 | Djanki 模块前 | 模块后 |
| --- | --- | --- |
| 增强/按页面分组视图 | **缺口** | **缺口**（仍是平表） |
| 实时更新 | **缺口** | **缺口** |
| 筛选书签 | **缺口** | **缺口** |
| 高亮规则 | **缺口** | **缺口** |
| RSS/Atom 订阅 | **缺口** | 已实现（基础 feed） |
| 嵌入（`{{Special:RecentChanges}}`） | **缺口** | **缺口** |
| 移动布局 | 设计系统响应式表格 | 相同 |

### 3.4 行为规则

- 已删除页面和被隐藏修订永不出现；隐藏内容对无审核权的读者不可见。**已实现。**
- 机器人编辑默认包含，可隐藏。模块后**已实现**。
- 移动和删除会改变旧行的解析方式。**部分**：链接通过标题绑定解析；日志行未混排。
- 列表受最大时间范围约束。**缺口**；本模块把 `days` 限制到 3650、`limit` 限制到 500。

## 4. 监视列表

| 功能 | Djanki 模块前 | 模块后 |
| --- | --- | --- |
| 从页面监视/取消监视 | 已实现 | 已实现 |
| 监视列表页 | 已实现 | 已实现（显示变更） |
| 原始监视列表编辑/清空 | **缺口** | **缺口** |
| 自上次访问以来的更改 | **缺口** | **缺口** |
| 隐藏小编辑/机器人、天数、行数 | **缺口** | 偏好和页面筛选中已实现 |
| 变更邮件通知 | **缺口** | **缺口**（无通知子系统） |
| 编辑时/创建时自动监视 | **缺口** | 已实现（偏好） |
| 监视过期 | **缺口** | **缺口** |

## 5. 用户与账户

| 功能 | MediaWiki | Djanki 模块前 | 模块后 |
| --- | --- | --- | --- |
| 账户创建 | `Special:CreateAccount`，可选邮件 | 已实现 `/register/` | 已实现；遵守 `no-create` 封禁 |
| 登录/登出 | 会话、记住我、机器人密码 | 已实现；机器人密码走 API | 已实现 |
| 修改密码 | 当前密码 + 新密码 | **缺口** | 已实现 |
| 重置密码 | 邮件令牌、限流 | **缺口** | 已实现 |
| 邮件确认 | 向地址发送令牌 | **缺口** | 已实现 |
| 邮件联系用户 | `Special:EmailUser`，可退出 | **缺口** | 已实现 |
| 偏好 | 资料、国际化、签名、邮件、外观、编辑、RC、监视、搜索、小工具、通知 | **缺口** | 资料、国际化、签名、邮件、RC、监视和密码已实现；外观/小工具/通知仍为缺口 |
| 用户页/讨论页 | 标准命名空间 | 命名空间存在；无链接或资料页 | 链接和贡献/资料页已实现 |
| 贡献 | 每用户列表、命名空间/月份筛选、最高编辑 | 列表存在但未链接 | 每用户页和命名空间筛选；月份/最高编辑为缺口 |
| 用户资料页 | 非核心（SocialProfile 扩展） | **缺口** | 基础资料页已实现 |
| 机器人密码 | `Special:BotPasswords` | 仅 API | API 保留；UI 为**缺口** |
| 2FA | 扩展 | 不在范围 | 不在范围 |
| 中央/全局账户 | CentralAuth | 不在范围 | 不在范围 |
| 感谢/Echo 通知 | 扩展 | 不在范围 | 不在范围 |
| 用户重命名 | `Special:RenameUser` | **缺口** | **缺口**（需重写标题/用户历史，独立子系统） |

## 6. 用户权限与用户组

| 功能 | MediaWiki | Djanki 模块前 | 模块后 |
| --- | --- | --- | --- |
| 权限捆绑为用户组 | 是 | 已实现（`GROUP_PERMISSIONS`） | 已实现 |
| 隐式用户组 | `*`、user、autoconfirmed | 注册时加入 `user`；`autoconfirmed` 从未授予 | 自动晋升已实现 |
| 可手动分配的组 | bot、sysop、bureaucrat、suppress、interface-admin | 已初始化，无管理 UI | `Special:UserRights` + API |
| `Special:ListGroupRights` | 组 × 权限矩阵 | **缺口**（仅有组列表） | 已实现 |
| `Special:ListUsers` 筛选 | 组、前缀、创建时间 | 列表存在但无筛选 | 组/前缀筛选已实现 |
| `Special:UserRights` | 载入用户、勾选组、原因、过期、日志 | **缺口** | 已实现 |
| 用户组过期 | 相对/绝对时间、自动过期 | **缺口** | 已实现（`GroupGrant.expires_at`，登录/命令同步） |
| 限制谁可添加/移除组 | `addgroups`/`removegroups` | **缺口** | 已实现：管理员管理普通组；行政员管理特权组 |
| 自我权限限制 | 默认不能修改自己的权限 | **缺口** | 拒绝自我变更 |
| 用户权限日志 | `Special:Log/rights` | **缺口** | 操作日志事件 `user.rights_changed` |
| 自动确认阈值 | 账户年龄 + 编辑数 | **缺口** | 已实现（站点可配置） |
| 自动巡查 | `autopatrol` 权限 | **缺口** | 已实现（`core.autopatrol_revision`） |
| 巡查编辑 | `patrol` 权限、`!` 标记 | **缺口** | 已实现（`core.patrol_revision`） |
| 新用户限流 | `$wgRateLimits` | 仅 DRF 限流 | **缺口** |
| 权限错误提示 | 友好的封禁/保护提示 | JSON/403 | 基本 HTML 提示；更丰富提示为**缺口** |

## 7. 封禁

| 功能 | MediaWiki | Djanki 模块前 | 模块后 |
| --- | --- | --- | --- |
| 封禁用户/IP/范围 | 全站、部分、按 ID | 服务 + API；无 UI | `Special:Block` + `Special:Unblock` |
| 过期 | 预设和自由输入 | 服务接受时间 | 表单支持时间 + 预设入口 |
| 原因 | 必填/可选 | 已实现 | 已实现 |
| 自动封禁 | 最近 IP + 后续 IP | 已实现（仅最近 IP） | 已实现；后续 IP 自动封禁仍为**缺口** |
| 禁止创建账户 | `nocreate` | 模型字段；注册未执行 | 注册已执行 |
| 禁止发邮件 | `noemail` | **缺口** | 已实现（`Block.noemail`，默认开启） |
| 讨论页例外 | `allowusertalk` | **缺口** | 已实现（仅自己的 `User talk:` 页面） |
| 部分封禁 | 页面/命名空间/动作 | **缺口**（仅软 IP 封禁） | 软 IP 封禁已实现；页面/命名空间/动作部分封禁仍为**缺口** |
| 隐藏用户 | `hideuser` | **缺口** | 已实现（`user.hide_user`，遮蔽列表/日志） |
| 封禁列表 | `Special:BlockList`、筛选 | 列表 | 列表 + 限制徽章 + 解封链接 |
| 封禁日志 | `Special:Log/block` | 操作日志筛选 | 操作日志筛选（隐藏目标已遮蔽） |
| 解除封禁 | `Special:Unblock` | 服务 + API | 表单，目标或 `#id` |
| 按封禁 ID 查找 | `#123` | **缺口** | 已实现（REST、MediaWiki、浏览器） |

## 8. 日志与审核

| 功能 | Djanki 模块前 | 模块后 |
| --- | --- | --- |
| 统一操作日志 | 已实现 | 已实现 |
| 专用日志类型（`delete`、`protect`、`block`、`rights`、`upload`、`move`） | 仅按事件筛选 | 已实现：`/special/log/<type>/`，带目标/执行者/天数筛选，外加保护日志 |
| 按操作者/目标/时间搜索日志 | 目标/时间筛选 | 目标/时间/事件筛选 |
| 修订巡查日志 | **缺口** | 已在 `/special/log/patrol/` 实现 |
| 滥用过滤器/垃圾黑名单 | 不在范围 | 不在范围 |
| CheckUser | 不在范围（隐私子系统） | 不在范围 |

## 9. API 与兼容性

| 接口 | Djanki |
| --- | --- |
| REST `/api/v1/` | 页面、修订、文件、类别、封禁、监视、操作日志和搜索已实现 |
| 用户权限 REST | **缺口** → 已实现 |
| 偏好 REST | **缺口** → 已实现 |
| 贡献 REST | **缺口** → 已实现 |
| MediaWiki `meta=userinfo` | 仅有 id/name/groups；权限和选项为缺口 → 已实现 |
| MediaWiki `action=options` | **缺口** → 已实现 |
| MediaWiki `action=userrights` | **缺口** → 已实现 |
| MediaWiki `list=usercontribs` | **缺口** → 已实现 |
| MediaWiki `list=blocks` | **缺口** → 已实现 |
| MediaWiki `list=allusers` | 已实现；新增组/前缀筛选 |
| MediaWiki `action=block` / `unblock` | **缺口**（仅有 REST）→ 已实现 |
| MediaWiki `action=patrol` | **缺口** → 已实现 |
| OpenAPI schema | 已实现 |

## 10. 特殊页面

| MediaWiki 页面 | Djanki |
| --- | --- |
| `Special:RecentChanges` | `/recent-changes/`（现支持筛选） |
| `Special:RecentChangesLinked` | 相关更改列表 |
| `Special:Watchlist` | `/watchlist/` |
| `Special:Preferences` | `/preferences/` |
| `Special:CreateAccount` / `UserLogin` / `UserLogout` | `/register/`、`/login/`、`/logout/` |
| `Special:PasswordReset` | `/password-reset/` |
| `Special:ChangePassword` | 偏好设置分区 |
| `Special:ConfirmEmail` | `/confirm-email/<token>/` |
| `Special:EmailUser` | `/user/<name>/email` |
| `Special:Contributions` | `/contributions/<name>` |
| `Special:UserRights` | `/special/user-rights/` |
| `Special:ListGroupRights` | `/special/group-rights/` |
| `Special:ListUsers` | `/special/users/` |
| `Special:ActiveUsers` | `/special/active-users/` |
| `Special:Block` / `Unblock` / `BlockList` | `/special/block/`、`/special/unblock/`、`/special/blocks/` |
| `Special:Log` | `/special/log/` 和 `/special/log/<type>/` |
| 文件特殊页面 | `/special/files/`、`/special/new-files/` 等 |
| 链接特殊页面 | `/special/what-links-here/` 等 |
| `Special:Random`、`Statistics`、`Version`、`AllPages` 等 | 已实现 |
| `Special:Upload` | `/upload/` |
| `Special:BotPasswords` | 仅 API |
| 中央认证、全局封禁、OAuth、2FA、小工具 | 不在范围 |

## 11. 优先级建议

本次模块按以下优先级实现：

1. **用户与权限管理** —— `Special:UserRights`、组元数据、过期、审计日志、API、
   自动确认晋升、自动巡查/巡查。
2. **账户自助** —— 偏好、修改/重置密码、邮件确认、邮件联系用户、注册遵守
   `no-create`。
3. **封禁 UI** —— 封禁、解封和封禁列表操作，含过期与原因。
4. **身份链接** —— 用户页、贡献/资料页，以及最近更改和历史中的用户链接。
5. **最近更改补全** —— 筛选、字节变化、差异/历史、标记、监视强调、用户/贡献链接、
   feed、“自上次访问”。
6. **API 兼容** —— 权限、偏好、贡献、userinfo 选项、封禁和巡查。

仍然延后、并明确记录而非半成品的内容：

- 把日志行并入最近更改。
- 分组/增强最近更改、实时更新和保存的筛选。
- 监视列表邮件通知与通知子系统。
- 部分封禁（页面/命名空间/动作限制）。
- 用户重命名、2FA、CentralAuth、Echo、小工具、AbuseFilter、CheckUser。
- `mw.html`、完整解析器兼容和文件分类仍记录在 `docs/todo.md`；Scribunto/Lua
  子集已实现（ADR 0027）。

## 12. 来源

- <https://www.mediawiki.org/wiki/Help:Recent_changes>
- <https://www.mediawiki.org/wiki/Help:Preferences>
- <https://www.mediawiki.org/wiki/Help:User_rights>
- <https://www.mediawiki.org/wiki/Help:Blocking_users>
- <https://www.mediawiki.org/wiki/Help:Watchlist>
- <https://www.mediawiki.org/wiki/Help:Reset_password>
- <https://www.mediawiki.org/wiki/Help:Email_confirmation>
- <https://www.mediawiki.org/wiki/Manual:Autoconfirmed>
