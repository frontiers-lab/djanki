# 架构决策记录

本索引列出了塑造 Djanki 核心模型与 API 的架构决策。

| ADR | 标题 | 状态 |
| --- | --- | --- |
| [0001](0001-unified-revision-model.md) | 带内容槽位的统一修订模型 | 已接受 |
| [0002](0002-global-revid-and-page-revision-number.md) | 全局 revid 与每页修订号 | 已接受 |
| [0003](0003-titles-as-properties-and-bindings.md) | 标题作为属性与标题绑定 | 已接受 |
| [0004](0004-title-normalization-and-conflicts.md) | 标题规范化、URL 与冲突 | 已接受 |
| [0005](0005-permission-ownership-and-object-checks.md) | 权限所有权与对象级检查 | 已接受 |
| [0006](0006-drf-api-and-versioning.md) | DRF API、版本化与乐观并发 | 已接受 |
| [0007](0007-content-storage-and-migration-reset.md) | 内容存储与迁移重置 | 已接受 |
| [0008](0008-block-model.md) | 带历史与过期时间的封禁模型 | 已接受 |
| [0009](0009-structured-protection.md) | 结构化页面保护与保护日志 | 已接受 |
| [0010](0010-category-binding-projection.md) | 类别绑定投影 | 已接受 |
| [0011](0011-projection-registry-and-parser-boundary.md) | 投影注册表与解析器边界 | 已接受 |
| [0012](0012-ip-and-range-blocks.md) | IP 与网段封禁 | 已接受 |
| [0013](0013-paragraph-locks-and-merge-proposals.md) | 段落锁与合并提议 | 已接受 |
| [0014](0014-replaceable-components-and-language-neutrality.md) | 可替换组件与语言中立 | 已接受 |

每个 ADR 都遵循相同结构：状态、背景、决策、后果、被否决的备选方案与后续工作。

- [0015：Markdown 作为原生内容语言](0015-markdown-native-content-language.md)
- [0016：链接图投影与特殊页面](0016-link-graph-projections.md)
- [0017：服务端渲染页面上的 History API 导航](0017-history-api-navigation.md)
- [0018：用户偏好、授权历史与修订巡查](0018-user-preferences-grants-and-patrol.md)
- [0019：MediaWiki 命名空间中的界面消息](0019-mediawiki-namespace-interface-messages.md)
- [0020：类型化钩子契约与插件宿主](0020-typed-hooks-and-plugin-host.md)
- [0023：围绕 wiki 习惯重设计界面](0023-interface-redesign.md)
- [0024：会话与凭据生命周期](0024-session-and-credential-lifecycle.md)
- [0025：模板模块与分类排序键](0025-template-modules-and-category-sort-keys.md)
- [0026：变更标签 v1](0026-change-tags.md)
- [0027：Scribunto 库、CPU 预算与追踪分类](0027-scribunto-libraries-and-tracking-categories.md)
- [0028：机器人密码管理、保护日志与过期通知](0028-bot-passwords-protection-log-and-notifications.md)
- [0029：封禁对等标志、讨论页例外与隐藏用户](0029-block-parity.md)
- [0030：类型化钩子补全与插件宿主加固](0030-typed-hook-completion.md)
- [0031：回退](0031-rollback.md)
- [0032：专用操作日志页面](0032-dedicated-log-pages.md)
- [0033：中文变体转换](0033-chinese-variant-conversion.md)
- [0034：标签管理](0034-tag-administration.md)
- [0035：部分封禁](0035-partial-blocks.md)
- [0036：监视列表变更通知](0036-watchlist-notifications.md)
- [0037：最近更改日志行](0037-recent-changes-log-rows.md)
