# 0028 — 机器人密码管理、保护日志与过期通知

- 状态：已接受
- 日期：2026-12-13
- 规格：`docs/superpowers/plans/2026-12-13-followups.md`（Workstream D）

## 背景

在凭据、保护和特殊页面工作之后，仍存在三个相关缺口：

1. 机器人密码只能在偏好设置的令牌标签页内管理。没有专用页面，没有 MediaWiki
   风格的 `Special:BotPasswords` 入口点，而且机器人卡片是重复的而非共享的。标签页
   已经只显示一次生成的密钥，但更深的页面需要同样的保证和显式的不可缓存响应。
2. 保护变更被写入 `core.ProtectionLog`，但读者只能看到当前保护行
   （`Special:ProtectedPages`）。没有按时序显示旧→新级别、过期状态、执行者和原因
   的日志。
3. 保护者和页面监视者从未被告知有时限的保护即将过期或已经过期。通知需要去重记录，
   以便 cron 清扫可以反复运行而不轰炸收件人。

现有约束继续有效：写入通过服务；页面可见性不得泄露已隐藏/已删除材料；密钥只显示
一次；user 应用拥有账户自助服务，而特殊页面编排现有服务。

## 决定

1. **专用、仅限所有者的机器人密码页面。** `GET/POST /special/bot-passwords/`
   （`wiki-special-bot-passwords`）仅列出、创建和撤销已登录用户的凭据。没有目标
   参数。创建需要 `user.bot`；列出和撤销在权限被移除后仍可用，以便所有者总能清理
   自动化凭据。规范的 MediaWiki 别名 `/wiki/Special:BotPasswords` 重定向到它，与
   `Special:AllMessages` 别名一致。
2. **一张机器人卡片，两个宿主。** 机器人密码卡片是一个共享模板
   （`webui/_bot_credentials.html`），由偏好设置（`section=tokens`）和特殊页面共同
   包含。该 partial 从宿主视图接收其创建/撤销 URL 和隐藏表单字段。偏好设置链接到
   完整页面；完整页面链接回 API 令牌管理。
3. **密钥处理。** 创建时在直接 POST 响应中渲染生成的密钥，并带有
   `Cache-Control: no-store`。它永远不会被重定向、存储在会话中、写入消息或放入
   日志；只持久化密码哈希。每个变更表单都携带 CSRF 令牌，且一个强制 CSRF 测试
   证明未认证的变更会在服务运行之前被拒绝。
4. **声明式保护日志。** 在 `apps.special.services.catalog.pages` 中注册一个新的
   `protection-log` 列表；不需要新 URL 或专用视图。它渲染页面、操作、旧级别 →
   新级别、级联、过期、执行者、原因和时间。筛选覆盖页面标题（规范化部分匹配）、
   操作、新级别、过期状态（`indefinite`、`expired`、`active`、`soon`）和执行者。
   查询应用 `apply_visibility(..., lookup="page")` 并排除软删除页面，因此已隐藏和
   已删除的保护历史不会泄露。`soon` 使用
   `DJANKI_PROTECTION_EXPIRY_WARNING_DAYS`。
5. **`user.ProtectionExpiryNotice` 去重行。** 每个
   `(protection, kind, expires_at, user)` 一行记录一次成功发送。保护与用户外键
   级联。将 `expires_at` 纳入键意味着把保护改为新日期会产生新通知，而不是被静默
   抑制。
6. **清扫服务与命令。** `apps.user.services.protection_notifications.
   notify_protection_expiry()` 扫描非空保护过期时间，将其分类为 `expired`
   （`expires_at <= now`）或 `soon`（`now < expires_at <= now + warning_days`），
   并向保护者及页面监视者发送消息。收件人必须活跃、未删除、拥有已确认地址，且未
   设置 `UserPreferences.email_allow=False`；缺失偏好行使用模型默认值（允许）。
   清扫跳过软删除或已隐藏页面（包括已隐藏的当前修订），因此隐藏标题无法通过邮件
   泄露；邮件禁用时它是 no-op。投递错误会被记录并计为 `failed`，且不写去重行，
   因此后续运行会重试。命令 `manage.py notify_protection_expiry [--days N]` 打印
   `sent/skipped/failed`。
7. **配置与链接。** `DJANKI_PROTECTION_EXPIRY_WARNING_DAYS` 默认为 7。邮件通过
   `DJANKI_SITE_URL` 链接到页面和保护日志列表；邮件辅助函数遵循新设备通知模式
   （调用方显式去重，失败抛给清扫并在此记录）。
8. **迁移。** `user.0011_protection_expiry_notice` 创建去重模型，并依赖
   `user.0010_tokens_from_authtoken` 与 `core.0011`。不创建 core 迁移。

## 后果

- 用户获得稳定的 `Special:BotPasswords` 地址，符合 MediaWiki 习惯，而偏好设置保留
  紧凑卡片。一次显示和 no-store 保证现在由两个宿主共享。
- 保护历史无需新端点或自定义视图即可读取，且适用与其他列表相同的可见性规则。
- Cron 操作者在 `sync_user_rights` 旁获得幂等通知命令。重复运行便宜且产生准确
  计数。
- `soon`/`active` 筛选按设计重叠：`active` 表示“未过期”，而 `soon` 将该集合缩小
  到配置的警告窗口。
- 邮件为纯文本和站点默认语言，与现有账户消息一致，而不是为 cron 增加逐收件人语言
  渲染。

## 被否决的方案

- **通用凭据表。** 机器人密码在认证方案、生命周期和 bot 权限门控上与 API 令牌
  不同；一个页面加一个共享 partial 使这些差异保持可见。
- **重定向后通过会话/消息显示密钥。** 这会把明文密钥放入服务端会话存储和日志；
  带 `no-store` 的直接响应避免了这一点。
- **从保护写入路径发送通知。** 在 `protect_page()` 内发邮件会把写事务耦合到外部
  邮件后端，并在每次过期编辑时触发。专用清扫对 cron 友好且可测试。
- **不使用 `expires_at` 作为键一部分的独立通知表。** 将页面重新保护到新过期时间时
  会复用旧去重行并抑制新警告。

## 后续工作

- 共享文档索引行（`docs/routes/index.md`、`docs/arch/decisions/index.md`、
  `docs/todo.md`、`docs/zh-Hans/**`、`CLAUDE.md`）由协调者拥有，并单独报告以供
  合并。
- 警告窗口与 `soon` 筛选共享一个设置；未来变更可以通过 `SiteConfig` 暴露逐 wiki
  配置。
