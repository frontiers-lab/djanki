# MediaWiki 功能调研与 Djanki 差距分析

日期：2026-12-13
状态：持续更新
基线：`2bf3281`（`main`）
来源：MediaWiki.org 手册与 API 文档，以及本仓库的代码审计。审计环境无法抓取
MediaWiki.org 页面；其内容依据此前记录的调研与手册中稳定的功能集。

本文记录 MediaWiki 的功能面、Djanki 已实现的部分以及仍然缺少的部分。此前的版本
按"模块前/模块后"追踪交付，那段历史现在记录在 [ADR](decisions/index.md)（0019–0037）
中；下表的每一行描述的都是当前代码树。

图例：

- **已实现** —— 存在且有测试覆盖。
- **部分** —— 有可用子集，缺口已注明。
- **缺口** —— 不存在。
- **不在范围** —— 需要 Djanki 有意不引入的子系统。

## 0. 摘要：还缺什么

按大致优先级排列的高价值缺口，详细证据见后文各节。

1. **浏览器端管理操作。** 删除、恢复、保护、修订隐藏/删除和历史合并已有 service
   和（大部分）API 路由，但没有浏览器 UI。文件页也缺少版本历史、"上传新版本"、
   删除/保护和用途列表。
2. **Action API 保真度。** 适配器实现 16 个 action 和很小的 query 子集，缺少
   `formatversion`、`maxlag`、`assert`、`meta=tokens`、`generator`、
   `titles=`/`pageids=`/`revids=`、多模块组合、XML/PHP 格式和 MediaWiki 错误封装，
   以及若干完整模块（`compare`、`expandtemplates`、`purge`、`opensearch`、
   `feedwatchlist`、`revisiondelete`、`import`、`mergehistory`、`filerevert`、
   `imagerotate` 和登录系列）。
3. **解析器与渲染器覆盖。** 没有 `<ref>`/脚注、`<nowiki>`/`<pre>`、数学、画廊、
   `<hr>`、引用块、原始 HTML、标题锚点/目录、段落嵌入或表格
   `rowspan`/`colspan`/`style`；图片尺寸只支持 `NNpx`；红链和管道技巧缺失。
4. **搜索。** 没有拼写建议、短语/布尔/模糊/通配符搜索、搜索 UI 的命名空间筛选、
   高亮标记、排序权重配置、`opensearch`，也不索引历史修订和文件元数据。
5. **文件与媒体。** 没有服务端缩略图生成/缩放、EXIF 或尺寸、画廊、音视频播放、
   分块/stash 上传、按 URL 上传、文件回退/图片旋转或文件删除 UI。
6. **最近更改与监视列表。** 没有按页面分组视图、实时更新、筛选书签、高亮规则、
   `from`/`to`、`subpageof`、`hidecategorization`、`$wgRCMaxAge`、原始监视列表
   编辑、监视过期、监视列表 feed 或监视列表的"自上次访问以来的更改"。
7. **缺失的特殊页面。** 约 30 个核心页面没有 Djanki 对应物，包括
   Export/Import、MergeHistory、PrefixIndex、RandomInCategory、
   TrackingCategories、UnpatrolledPages、UploadStash、ApiHelp 和 DeadendPages。
8. **平台服务。** 没有作业队列、解析缓存、对象缓存、跨 wiki 映射、CAPTCHA、
   按动作限流、AbuseFilter、CheckUser、2FA、OAuth 提供方、CentralAuth、
   Echo/感谢、小工具、VisualEditor/Parsoid、Wikidata 或 Translate。
9. **基础包扩展与皮肤。** MediaWiki 官方 tarball 附带约 30 个扩展和 4 个皮肤。
   Djanki 没有扩展加载器，只原生重实现少数（CategoryTree）或部分实现
   （ParserFunctions、Scribunto、LoginNotify、TextExtracts、WikiEditor），其余
   全部缺失，包括 Cite、ConfirmEdit、Math、VisualEditor、SyntaxHighlight、
   TemplateData 和所有备用皮肤。
10. **较小的对齐项。** 用户改名、监视人数、历史逐行字节数、贡献的月份/最多编辑
   筛选、`$wgRateLimits`、更友好的权限错误、后续 IP 自动封禁、跨语言链接、
   可编辑侧栏、复数覆盖语法、RTL 和备用皮肤。

## 1. 阅读、编辑与内容

| 领域 | MediaWiki 行为 | Djanki 状态 |
| --- | --- | --- |
| 命名空间 | 标准命名空间、讨论命名空间、别名、自定义命名空间 | 18 个内置命名空间（含 Module 828）与 `DJANKI_NAMESPACES` 覆盖**已实现**；命名空间**别名**是**缺口**（本地化名称只能通过配置覆盖实现） |
| 讨论页 | 条目/用户/项目讨论页、签名、讨论流 | 讨论命名空间是可编辑的普通页面，用户讨论页链接存在；Flow/StructuredDiscussions **不在范围** |
| 重定向 | 重定向页、重定向到段落、分类重定向、双重重定向/损坏重定向 | 重定向、规范别名、移动时创建重定向、双重/损坏列表和文件页重定向链**已实现**；重定向到段落和分类重定向是**缺口** |
| 页面视图 | 命名空间、段落锚点、可打印版、`action=render` | 读取/渲染/重定向/永久链接/`?oldid=`**已实现**；标题锚点、目录和专用可打印版是**缺口**（有打印样式表） |
| 编辑 | 维基文本、摘要、小编辑、预览、显示差异、段落编辑、编辑提示 | 主内容槽编辑器（摘要、小编辑、标签、服务端渲染预览）**已实现**；显示差异、段落编辑和编辑提示/预载是**缺口** |
| 编辑冲突 | 三方合并界面、段落级冲突 | `base_revid` 冲突与草稿保留**已实现**；整页维基文本 diff3 界面是**缺口**；按段落的 diff3 与逐段合并提议作为 Djanki 特有替代**已实现** |
| 历史 | 页面历史、字节数、标签、巡查标记、修订删除 | 带永久链接、标签、巡查/隐藏标签和回退的历史**已实现**；逐行字节数、`cur`/`prev` 对、日期分组和批量比较是**缺口**；修订隐藏只有 service 标志（见下） |
| 差异 | 维基文本差异、渲染差异、移动端差异 | 统一文本差异和语义属性差异**已实现**；渲染差异和移动端差异是**缺口** |
| 修订删除 | 按字段删除修订（内容/摘要/用户）、恢复、日志 | 有修订级 `suppressed` 标志和 `suppress_revision()` service，但没有按字段删除、没有 REST/MediaWiki/UI 入口，页面级 `is_suppressed` 从未被写入——**部分/缺口** |
| 页面属性 | `__NOINDEX__`、`__NOTOC__`、显示标题、默认排序、page props API | `DISPLAYTITLE`/`DEFAULTSORT` 被吞掉且不投影，没有 page props 表/API——**缺口** |
| 内容模型 | 维基文本、CSS、JS、JSON、Scribunto 模块 | 主槽支持 markdown/wikitext/text；额外命名槽接受任意模型，但 CSS/JS/JSON 不是可编辑页面模型，Lua 模块是普通文本页面而不是独立的 `Scribunto` 模型——**部分** |
| Markdown | MediaWiki 无原生支持 | 作为 Djanki 默认内容模型**已实现**（ADR 0015） |
| 分类页 | 分类页、隐藏/追踪分类、排序键、交集 | 投影、排序键、隐藏/追踪分类、成员编辑、子分类列表和移动**已实现**；分类重定向、交集和 RC 分类变更行是**缺口** |
| 文件 | 上传、描述页、缩略图、历史、用途 | **部分**；见 §5 |
| 搜索 | 全文、建议、命名空间筛选、前缀搜索 | **部分**；见 §6 |
| 跨语言链接 | 语言链接和语言选择器 | **缺口**（界面语言切换已有） |
| 跨 wiki 链接 | 跨 wiki 前缀与映射 | **缺口** |
| 界面消息 | `MediaWiki:` 命名空间、`editinterface`、语言子页面、Common CSS/JS | **已实现**（ADR 0019）；`MediaWiki:Sidebar`、小工具和复数覆盖语法是**缺口** |
| 魔术字/行为开关 | 完整魔术字与 `__TOC__`/`__NOEDITSECTION__` 集合 | 14 个词的子集**已实现**；其余为**缺口**（见 §4） |
| 扩展与钩子 | `$wgHooks`/HookContainer、扩展注册 | 进程内类型化 action/filter 契约与插件宿主**已实现**（ADR 0020）；进程外扩展**不在范围** |
| 页面评估/稳定版本 | 待审修订、稳定版本 | **不在范围**（需要审核队列） |
| 可视化编辑器 | VisualEditor/Parsoid | **不在范围** |
| 结构化讨论 | Flow | **不在范围** |

## 2. 页面管理

| 功能 | MediaWiki | Djanki |
| --- | --- | --- |
| 移动/重命名 | 移动并留重定向、抑制重定向、交换、连同讨论/子页面移动 | 重命名、可选重定向、抑制重定向和交换在 service/API 层**已实现**；浏览器未暴露交换，连同讨论/子页面移动是**缺口** |
| 删除/恢复 | 软删除、选择性恢复修订、批量删除、原因 | 带原因、`base_revid` 和标题绑定历史的软删除/恢复**已实现**；仅整页、无浏览器 UI、无选择性修订恢复、无批量删除——**部分** |
| 保护/解除 | 编辑/移动/创建保护、级联、过期、日志 | service、REST、action API、保护日志和到期提醒**已实现**；级联保护限于模板绑定，且没有浏览器保护表单——**部分** |
| 修订隐藏 | 隐藏修订和日志条目、按字段 | 只有 service 标志；无 UI/API——**部分** |
| 历史合并 | 合并页面历史 | **缺口** |
| 导入/导出 | XML dump、Special:Import/Export | **缺口** |
| 页面语言/显示标题 | `setpagelanguage`、`DISPLAYTITLE` | **缺口** |
| 子页面 | 子页面链接、子页面保护/列表、`subpageof` | 子页面形式的标题可作普通标题使用；子页面链接、子页面保护和 `subpageof` 筛选是**缺口** |
| 页面信息 | `action=info`、保护、监视人数、page props | 特殊页面和 API info **已实现**；监视人数和 page props 是**缺口** |
| 待审修订 | 发布前审核 | **不在范围** |
| 页面评估 | 评估徽章 | **不在范围** |

## 3. 解析器与渲染器

### 3.1 解析事实

`parse-v1` 输出重定向目标、内链目标、模板目标、段落标题、分类链接、文件链接和
外部链接。它**不**输出模板参数、分类排序键、文件说明/选项、链接片段（片段保留在
目标中）、段落级别或信息框数据。

### 3.2 维基文本构造

| 构造 | Djanki 状态 |
| --- | --- |
| 标题 `==…==`、列表、定义列表、表格、表题 | **已实现**；标题没有 `id` 锚点，也没有目录 |
| 内链、外部 `[http(s)…]` 链接、分类/文件语义 | **已实现**；红链样式、管道技巧、链接尾随文本和坏链追踪是**缺口** |
| 粗体/斜体撇号 | **已实现** |
| 嵌套表格与 `class`/`id` 属性 | **已实现**；`rowspan`、`colspan`、`style`、`scope` 和其他属性是**缺口** |
| 模板、参数、解析器函数、`#invoke` | **部分**；见 §4 |
| `<ref>`、`<references/>`、脚注 | **缺口** |
| `<nowiki>`、`<pre>`、`<code>`、`<math>`、`<gallery>`、`<br>`、`<hr>`、`<sup>`/`<sub>` | **缺口**（所有源 HTML 都被转义） |
| 引用块、水平线、签名/时间戳 | **缺口** |
| 图片 | 映射的上传文件渲染为 `<img>`；`thumb`/说明和数字 `NNpx` **已实现**；`frame`、`frameless`、`upright`、边框和对齐会被解析但忽略，非数字尺寸是**缺口** |
| 段落嵌入（`#lst`、带标签的段落嵌入） | **缺口** |
| 原始 HTML / 净化 HTML 通道 | **缺口**（需要 render-v2；`mw.html` 已推迟） |

### 3.3 渲染器与契约

渲染器转义所有源 HTML，并输出固定元素集。Python 与 Rust 渲染器都通过签入的
render-v1 用例，但共享上述构造缺口。Markdown 渲染是禁用原始 HTML 的 CommonMark，
外加 wiki 链接和 CJK 安全强调；GFM 表格、删除线和任务列表未启用。没有解析缓存；
每次页面渲染都会重新解析和展开模板。

## 4. 模板、解析器函数与 Lua

**嵌入限制：** 嵌套 10 层、200 次展开、500 000 展开字符和墙钟预算
（`DJANKI_TEMPLATE_CPU_SECONDS`，默认 2 秒）。循环、深度耗尽、Lua 错误和预算
中止会产生追踪分类；展开/大小耗尽保留部分输出但不产生追踪分类。

**已实现的解析器函数：** `#if`、`#ifeq`、`#switch`、`#expr`、`#ifexpr`、
`#iferror`、`#titleparts`、`#time`、`#ifexist`，以及 `#invoke`。
`DEFAULTSORT` 和 `DISPLAYTITLE` 被吞成空文本，其他 `#function` 渲染为空。

**缺失的解析器函数与构造：** `#tag`、`#rel2abs`、`#language`、`#formatnum`、
`#dateformat`、`#plural`、`#grammar`、`#gender`、`#int`、`#msg`、`#raw`、
`#subst`/`safesubst`、`#section`/`#lst`、`#babel`、`#widget`、`#loop` 和扩展函数。

**已实现的魔术字：** `!`、`PAGENAME`、`FULLPAGENAME`、`NAMESPACE`、
`BASEPAGENAME`、`SUBPAGENAME`、`SITENAME`、`NUMBEROFPAGES`、`NUMBEROFFILES`、
`CURRENTYEAR`、`CURRENTMONTH`、`CURRENTMONTHNAME`、`CURRENTDAY`、`CURRENTTIME`。
缺失包括 `NUMBEROFARTICLES`、`NUMBEROFEDITS`、`NUMBEROFUSERS`、
`CURRENTDAYNAME`、`CURRENTTIMESTAMP`、所有 `LOCAL*`、`REVISIONID`、
`SUBJECTPAGENAME`、`TALKPAGENAME`，以及 `__NOTOC__`/`__NOEDITSECTION__`
等行为开关。

**已实现的 Lua 库：** `mw.text`（trim/lower/upper/len/sub/ucfirst/lcfirst/
split）、小型 `mw.ustring`、字段有限的 `mw.title.new`、`mw.site`
（siteName/currentVersion/stats）、`mw.log`、`mw.language`（内容语言、
`new`/`getLanguage`、RTL/方向、`formatNum`、`plural`、`ucfirst`/`lcfirst`）
以及 frame API（`args`、`getParent`、`getTitle`、`expandTemplate`、
`callParserFunction`）。`mw.html` 已推迟。缺失：`mw.uri`、`mw.base64`、
`mw.loadData`、`mw.getCurrentFrame`、`mw.incrementExpensiveFunctionCount`、
`mw.clone`、大部分 `mw.ustring`（模式函数）、
`mw.title.makeTitle`/`getCurrentTitle`、`mw.site.namespaces` 和跨 wiki 映射，
以及 `require`/`libraryUtil`。

模板的 `/doc`、`/sandbox` 和 `/testcases` 子页面没有特殊处理；模板替换
（`{{subst:…}}`）未实现；缺失模板被静默省略，不产生红链或追踪投影。

## 5. 文件与媒体

| 功能 | Djanki 状态 |
| --- | --- |
| 上传 | 任意文件类型、MIME 猜测、默认 20 MiB 上限、SHA-1、不透明存储键；**已实现** |
| 下载 | 默认附件；仅 PNG/JPEG/GIF/WebP/AVIF 内联——**已实现** |
| 缩略图与缩放 | **缺口**：没有服务端缩略图生成；渲染器输出原始 URL 加 `width` 属性 |
| EXIF、尺寸、媒体元数据 | **缺口** |
| 文件历史 | 不可变修订和 API 元数据列表；没有浏览器版本列表或"上传新版本"（浏览器视图未传必需的 base revision）——**部分** |
| 文件重定向 | 描述页重定向链会跟随（5 跳）；文件标题交换不支持——**部分** |
| 许可 | 自由文本 description/license/author/source 与许可预设；没有许可模板、校验或机器可读许可 URL——**部分** |
| 画廊 | **缺口** |
| 音视频播放、TimedText | **不在范围** |
| 分块/stash 上传、按 URL 上传 | **缺口** |
| 文件回退/图片旋转 | **缺口** |
| 文件删除/保护 UI | **缺口** |
| 文件用途 | `FileUsageBinding`、`prop=fileusage`、特殊列表——**已实现**；浏览器用途列表是**缺口** |
| 图像映射 | 已链接文件通过文件名映射渲染为图片；MediaWiki ImageMap 扩展**不在范围** |

## 6. 搜索

| 功能 | Djanki 状态 |
| --- | --- |
| 索引同步 | 在修订写入时事务同步，排除 MediaWiki 命名空间和隐藏内容；**已实现** |
| 查询语义 | 对标题、正文和属性做大小写不敏感的子串匹配；**已实现**（有限） |
| 排序 | 标题匹配优先，然后按时间；契约不固定顺序——**已实现** |
| 重建/检查、远程 Rust 搜索服务 | **已实现** |
| 前缀、短语、布尔、模糊、通配符搜索 | **缺口** |
| 搜索 UI/API 的命名空间筛选 | **缺口**（仅排除 MediaWiki 命名空间） |
| 拼写建议 / `opensearch` | **缺口** |
| 高亮、带 `<mark>` 的摘要 | 只有纯文本摘要——**缺口** |
| 相关性评分（TF-IDF/BM25）、权重配置、分面 | **缺口** |
| 历史修订与文件元数据索引 | **缺口** |
| 跨 wiki 搜索 | **缺口** |

## 7. 分类

| 功能 | Djanki 状态 |
| --- | --- |
| 分类页与成员列表 | **已实现**，包括缺失分类页展示成员 |
| 排序键与默认排序键 | **已实现**（反规范化在 `CategoryBinding`） |
| 隐藏/追踪分类 | **已实现**（`__HIDDENCAT__`、脚本错误/模板循环追踪） |
| 子分类与分类树 | **已实现**（树深度 5） |
| 成员计数与分类 API | **已实现** |
| 分类重定向 | **缺口** |
| 分类交集 | **缺口** |
| 最近更改中的分类变更行（`hidecategorization`） | **缺口**（分类在属性槽，不是独立 RC 行） |

## 8. 最近更改

| 领域 | Djanki 状态 |
| --- | --- |
| 筛选 | `days`、`limit`、命名空间、用户、标签、隐藏小编辑/机器人/匿名/登录用户/自己/已巡查/日志、自上次访问、日志类型——**已实现** |
| 行内容 | 差异/历史链接、字节变化、新页/小编辑/机器人/未巡查标记、标签、用户/讨论/贡献链接、监视强调、日志行——**已实现**；不显示逐行字节**大小** |
| 呈现 | 扁平表格、响应式；RSS feed——**已实现** |
| 按页面分组/增强视图 | **缺口** |
| 实时更新 | **缺口** |
| 筛选书签 | **缺口** |
| 高亮规则 | **缺口** |
| Atom feed | **缺口**（只有 RSS） |
| `from`/`to` 时间窗 | **缺口**（`days` 覆盖常见需求） |
| `subpageof` | **缺口** |
| `hidecategorization` | **缺口** |
| `$wgRCMaxAge` 上限 | **缺口**；`days` 限制到 3650、`limit` 限制到 500 |
| `{{Special:RecentChanges}}` 嵌入 | **缺口** |
| ORES/质量筛选 | **不在范围** |
| 感谢/回退链接 | 回退**已实现**；感谢**不在范围** |

## 9. 监视列表与通知

| 功能 | Djanki 状态 |
| --- | --- |
| 从页面监视/取消监视 | **已实现** |
| 带变更行的监视列表页 | **已实现**（`days`、`limit`、隐藏小编辑/机器人） |
| 编辑时/创建时自动监视偏好 | **已实现** |
| 监视页面变更邮件 | **部分**：opt-in 的 `notify_watchlist` cron 扫描与去重（ADR 0036），不是 Echo 式即时通知 |
| 原始监视列表编辑/清空 | **缺口** |
| 监视列表"自上次访问以来的更改" | **缺口**（最近更改有） |
| 监视过期 | **缺口** |
| 监视列表 feed / feed token | **缺口** |
| 监视页面移除控件 | **缺口**（只有纯列表） |
| 逐行监视列表操作（巡查/回退） | **缺口** |
| Echo/跨 wiki 通知 | **不在范围** |

## 10. 用户与账户

| 功能 | Djanki 状态 |
| --- | --- |
| 账户创建 | **已实现**，受 `SiteConfig.open_registration` 和 `no-create` 封禁约束；**没有 CAPTCHA**，也没有用户名策略/黑名单——**缺口** |
| 登录/登出 | 两档会话、设备列表/吊销、一次性 token、机器人密码——**已实现** |
| 修改/重置密码 | **已实现**（重置限流） |
| 邮件确认 / 邮件联系用户 | **已实现** |
| 偏好 | 资料、语言、时区、签名、RC、监视、邮件、密码、会话、token——**已实现**；外观/皮肤、编辑、搜索、小工具和通知分区是**缺口** |
| 用户页/讨论页 | 链接与重定向**已实现**；用户 CSS/JS 和子页面是**缺口** |
| 贡献 | 按用户/IP 的列表与命名空间筛选**已实现**；月份/年份、最多编辑、标签、隐藏小编辑和已删除贡献筛选是**缺口** |
| 用户资料 | 基本资料、组、编辑数**已实现** |
| 用户改名 | **缺口** |
| 2FA | **不在范围** |
| 中央/全局账户 | **不在范围** |
| 感谢 / Echo | **不在范围** |
| 群发邮件/新闻报 | **不在范围** |
| OAuth 提供方/客户端注册 | **不在范围**（API 可通过内省校验 OAuth2 bearer token，但不是 OAuth 提供方） |

## 11. 用户权限与组

| 功能 | Djanki 状态 |
| --- | --- |
| 组与权限捆绑 | **已实现**（`GROUP_PERMISSIONS`，`post_migrate` 播种） |
| 隐式组、自动确认晋升 | **已实现**（阈值可站点配置） |
| 用户权限 UI/API/MediaWiki action | **已实现**，带原因、过期和授予历史 |
| 组过期 | **已实现**；cron/`sync_user_rights` 仍是跟踪项，以便到期精确停止而非登录时 |
| `addgroups`/`removegroups`、自改权限限制 | **已实现** |
| 权限日志 | **已实现** |
| 巡查/自动巡查 | **已实现** |
| `$wgRateLimits` / 新用户动作限流 | **缺口**（DRF 限流只覆盖 API） |
| 命名空间限定权限（`$wgNamespaceProtection`） | **缺口** |
| 年龄/编辑数之外的自动晋升条件 | **缺口** |
| 更友好的权限/封禁/保护错误页 | **部分**：有 HTML 消息但仍简略 |
| 全局组/中央认证 | **不在范围** |

## 12. 封禁

| 功能 | Djanki 状态 |
| --- | --- |
| 对用户、IP、CIDR 的站点级/部分封禁 | **已实现** |
| 过期、原因、封禁日志、`#id` 查找 | **已实现** |
| `nocreate`、`noemail`、`allowusertalk`、`hideuser`、软 IP 封禁 | **已实现** |
| 部分动作/页面/命名空间限制 | 用户目标**已实现**；匿名请求的 IP 部分封禁是方法级执行 |
| 自动封禁 | 只用最后使用的 IP**已实现**；后续 IP 自动封禁和 cookie 封禁是**缺口** |
| 封禁列表筛选与解除 UI | **已实现** |
| 封禁申诉/解除请求 | **缺口** |
| 全局封禁、IP 信息、CheckUser | **不在范围** |

## 13. 日志与审核

| 功能 | Djanki 状态 |
| --- | --- |
| 统一操作日志与 API | **已实现** |
| 专用日志 | delete、block、rights、upload、move、patrol、protect——**已实现**，带目标/执行者/日期筛选 |
| 缺失日志类型 | 新用户/账户创建、改名、合并、导入、标签管理和隐藏日志是**缺口** |
| 日志搜索 | 目标/时间/事件筛选——**已实现** |
| 隐藏日志条目/逐条隐藏 | **部分**（有可见性规则；无逐条隐藏） |
| AbuseFilter / SpamBlacklist | **不在范围** |
| CheckUser | **不在范围** |
| Nuke / 批量删除 | **不在范围** |

## 14. 特殊页面

### 已有对应物

AllMessages、AllPages、ActiveUsers、Block、BlockList、BotPasswords、
BrokenRedirects、Categories、CategoryTree（扩展式）、ChangePassword（偏好）、
ChangeEmail（偏好）、ConfirmEmail、Contributions、Diff（页面视图）、
DoubleRedirects、EmailUser、FileDuplicateSearch、FileList、LinkSearch、
ListFiles、ListGroupRights、ListRedirects、ListUsers、Log、LonelyPages、
LongPages、MediaStatistics、MIMESearch、MostCategories、MostLinkedFiles、
MostLinkedPages、MostLinkedTemplates、MostRevisions、MovePage、MyContributions、
MyPage、MyTalk、NewFiles、NewPages、PageInfo、PasswordReset、PermanentLink、
Preferences、ProtectedPages、ProtectedTitles、Random、RecentChanges、
RecentChangesLinked、RelatedChanges、Search、ShortPages、SpecialPages、
Statistics、Tags、Unblock、UncategorizedFiles、UncategorizedPages、
UnusedCategories、UnusedFiles、UnusedImages、UnusedTemplates、Upload、UserLogin、
UserLogout、UserRights、Version、WantedCategories、WantedFiles、WantedPages、
WantedTemplates、Watchlist、WhatLinksHere。

### 已有但不完整

- **DeletePage、Protect、Undelete、RevisionDelete** —— service 和大部分 API
  路由存在，但没有浏览器页面。
- **Upload** —— 可上传新文件；浏览器不能上传新版本。
- **MovePage** —— 重命名与重定向；浏览器未暴露交换。
- **Search** —— 没有命名空间筛选或建议功能。
- **BlockList/Log** —— 有筛选；没有逐条隐藏和全局视图。

### 缺失的核心特殊页面

AncientPages、ApiHelp、AutoblockList、BookSources、ComparePages、DeadendPages、
Export、FewestRevisions、Import、Interwiki、ListAdmins、ListBots、MergeHistory、
MostImages、MostInterwikis、MostLinkedCategories、NewSection、PagesWithProp、
PrefixIndex、Purge、RandomInCategory、RandomInNamespace、RandomRedirect、RunJobs、
TrackingCategories、UncategorizedCategories、UncategorizedImages、
UncategorizedTemplates、UnpatrolledPages、UploadStash、WithoutInterwiki。

### 不在范围

CentralAuth/全局页面、CheckUser、AbuseFilter、Gadgets、TimedText、Lint、
MassMessage、Wikidata、Translate 以及类似扩展页面。

## 15. Web UI、皮肤与本地化

| 领域 | Djanki 状态 |
| --- | --- |
| 皮肤 | 一个内置响应式皮肤；没有皮肤选择器或 `skin` 偏好——**缺口** |
| 深色模式 | 跟随系统 + 每浏览器浅/深色切换——**已实现** |
| 响应式布局 | 侧栏抽屉、卡片式表格——**已实现**；没有独立移动端皮肤/域名——**缺口** |
| 可打印版 | 只有打印 CSS；没有可打印路由——**部分** |
| 侧栏 | 静态 partial；`MediaWiki:Sidebar` 解析——**缺口** |
| Common CSS/JS | 注入 `MediaWiki:Common.css`/`Common.js`——**已实现** |
| 小工具 | **缺口** |
| 用户 CSS/JS | **缺口** |
| RTL 布局 | 没有 `dir` 处理或 RTL 样式——**缺口** |
| 界面语言 | 英文加九种中文变体，带脚本目录和渲染期变体转换——**已实现** |
| 内容跨语言链接 | **缺口** |
| 复数覆盖/逐消息保护 | **缺口** |
| `Special:` 别名 | 只有 AllMessages、BotPasswords 和 Tags；其他 `/wiki/Special:*` 标题没有别名——**缺口** |
| `?action=` 兼容 | 只有 `edit`、`history`、`watch`；`info`、`raw`、`delete`、`protect`、`purge` 返回 404——**缺口** |

## 16. MediaWiki Action API 兼容性

`/api.php` 适配器把请求翻译到核心 service。它刻意只做子集，但这个子集比 MediaWiki
客户端预期的更窄。

**已实现 action（16 个）：** `query`、`parse`、`edit`、`move`、`delete`、
`undelete`、`protect`、`upload`、`watch`、`options`、`userrights`、`block`、
`unblock`、`patrol`、`maniptags`（Djanki 特有）和 `rollback`。

**Query 模块：** prop 为 `info|categories|links|images|imageinfo|fileusage`
（`revisions` 无 continuation，无 slots 封装）；list 为
`allpages|allimages|allusers|allcategories|search|recentchanges|prefixsearch|logevents|watchlist|usercontribs|blocks|tags`；
meta 只有 `siteinfo|userinfo`。

**缺失模块：** action 的 `login`/`clientlogin`/`createaccount`/`logout`、
`compare`、`expandtemplates`、`purge`、`opensearch`、`revisiondelete`、`import`、
`mergehistory`、`filerevert`、`imagerotate`、`setpagelanguage`、`tag`、
`managetags`、`emailuser`、`feedwatchlist`、`feedcontributions`、`paraminfo`、
`help`；prop 的 `categoryinfo`、`contributors`、`deletedrevisions`、
`duplicatefiles`、`extlinks`、`linkshere`、`pageprops`、`redirectedfrom`、
`templates`、`transcludedin`、`coordinates`；list 的 `alllinks`、`allmessages`、
`allrevisions`、`backlinks`、`categorymembers`、`embeddedin`、`exturlusage`、
`filearchive`、`imageusage`、`logtypes`、`pageswithprop`、`protectedtitles`、
`random`、`trackingcategories`、`users`、`watchlistraw`；meta 的 `allmessages`、
`filerepoinfo`、`tokens`。

**通用参数缺口：** `formatversion`、`maxlag`、`assert`/`assertuser`、
`uselang`、`variant`、`origin`、`curtimestamp`、`requestid`、
`errorformat`/`erroruselang`、`s-maxage`/`maxage`、`generator`、`titles=`、
`pageids=`、`revids=`、`redirects=`、`converttitles=`、`export`，以及跨模块的
`continue` 组合。只接受 `format=json`；XML、PHP、JSONP、YAML、txt 和 raw 格式
都会被拒绝。

**写操作缺口：** `edit` 没有 section/`appendtext`/`prependtext`/`createonly`/
`nocreate`/`md5`/`contentmodel`/`watchlist`/`basetimestamp`/`starttimestamp`/
captcha 参数；`summary` 被接受但忽略（实际用 `comment`）；`baserevid` 在
MediaWiki 视为可选的地方被强制要求；`token` 被接受但从不校验；编辑不会触发
监视页面变更；`action=delete`/`undelete`/`protect` 只接受标题；`action=query`
忽略 `pageid`；`action=parse` 不接受 `text`、`oldid`、`section`、`prop` 或
`contentmodel`。

**协议缺口：** 没有复现 MediaWiki 的 `{"error":{"code","info","*"}}` 错误封装和
HTTP 200 错误约定（Djanki 返回自己的
`{"error":{"code","message","details"}}` 封装和真实 HTTP 状态码）；许多无害的
MediaWiki 参数会被当作不支持而拒绝，而不是忽略。

**响应形状缺口：** `rollback` 用 `old_revid`/`new_revid` 而非 `revid`；
`protect` 返回简化的保护列表；`upload` 不返回 `imageinfo`、`filekey` 或警告；
`delete`/`undelete` 只返回 title/reason；`edit` 省略 `newtimestamp`、`watched`
和 `nochange`。

## 17. REST API

第一方 `/api/v1/` API 比 MediaWiki 适配器更完整，记录在
[API 应用文档](../apps/api/index.md)。它覆盖页面、修订、槽、差异、标题、
命名空间、分类、文件、标签、操作、监视列表、用户、权限、封禁、偏好、token、
机器人凭据、段落和合并提议。约定与 MediaWiki 有意不同（`base_revid` 冲突检测、
Djanki 错误封装、`PageNumberPagination`）；各写端点的尾斜杠约定不一致。

## 18. 平台与部署

| 能力 | Djanki 状态 |
| --- | --- |
| 事务性 outbox 与 `relay_outbox` | 修订事件**已实现**；不是通用作业队列 |
| 后台作业队列（`$wgJobQueue`） | **缺口**；工作只在请求、命令或 cron 扫描中执行 |
| 解析缓存 / 页面缓存 / 对象缓存 | **缺口**；每次渲染都重新解析和展开 |
| 跨 wiki 映射 | **缺口** |
| 外部存储（S3/Swift） | **缺口**；只有本地 `MEDIA_ROOT` |
| 服务端图片缩放（thumbor/ImageMagick） | **缺口** |
| 搜索后端 | 可插拔数据库后端和远程 Rust 服务——**已实现** |
| 解析/渲染服务 | 通过 `DJANKI_PARSER_SERVICE_URL` 使用远程 Rust 服务——**已实现** |
| 会话与凭据安全 | 两档会话、设备投影、API/机器人 token、OAuth2 内省——**已实现** |
| CAPTCHA | **缺口** |
| AbuseFilter / 垃圾黑名单 | **不在范围** |
| 2FA | **不在范围** |
| OAuth 提供方 | **不在范围** |
| CentralAuth / 全局封禁 / 全局组 | **不在范围** |
| Echo 通知 | **不在范围**（有邮件扫描） |
| 小工具 / 用户脚本 | **不在范围** |
| VisualEditor / Parsoid | **不在范围** |
| Wikidata / Translate / ContentTranslation | **不在范围** |
| XML dump / 导入 / 导出 | **缺口** |
| Web 安装器 / update.php | **不在范围**（Django 管理命令与迁移） |
| 多数据中心 / 负载均衡读层 | **缺口**（Go 读层是推迟的未来目标） |

## 19. 基础包扩展与皮肤

MediaWiki 官方发布 tarball 附带一组大多数 wiki 都会启用的扩展。Djanki 没有扩展
加载器：凡未原生实现的功能都不存在。下表基于近期的 1.4x 版本；具体成员随版本
略有差异。

| 基础包扩展 | 用途 | Djanki 状态 |
| --- | --- | --- |
| CategoryTree | 分类树导航 | **原生已实现**（`/special/category-tree/` 与分类页） |
| Cite | `<ref>` 与 `<references/>` 脚注 | **缺口** |
| CiteThisPage | 页面引用导出 | **缺口** |
| CodeEditor | JS/CSS/JSON 页面的语法高亮编辑 | **缺口**（这些不是可编辑页面模型） |
| CodeMirror | 编辑器语法高亮 | **缺口** |
| ConfirmEdit | 编辑/注册 CAPTCHA | **缺口** |
| Gadgets | 站点定义的小工具脚本/样式 | **缺口**（不在范围） |
| ImageMap | `<imagemap>` 可点击图片 | **缺口**（Djanki 的"图像映射"是内部文件名→URL 渲染映射，不是该扩展） |
| InputBox | `<inputbox>` 表单 | **缺口** |
| Interwiki | 跨 wiki 前缀表与 `Special:Interwiki` | **缺口** |
| LocalisationUpdate | 拉取更新的界面翻译 | **缺口/不适用**：gettext 目录在部署时更新 |
| LoginNotify | 新设备与失败登录提醒 | **部分**：新设备邮件已实现；失败登录提醒缺失 |
| Math | `<math>` 渲染 | **缺口** |
| MultimediaViewer | 媒体灯箱查看器 | **缺口** |
| Nuke | 批量删除页面 | **缺口**（不在范围） |
| OATHAuth | 双因素认证 | **缺口**（不在范围） |
| PageImages | 供预览/API 使用的页面图片提取 | **缺口** |
| ParserFunctions | 解析器函数库 | **部分**：`#if`、`#ifeq`、`#switch`、`#expr`、`#ifexpr`、`#iferror`、`#ifexist`、`#titleparts`、`#time`；字符串函数、`#rel2abs` 和 `#language` 缺失 |
| PdfHandler | PDF 页面渲染/缩略图 | **缺口** |
| Poem | `<poem>` 格式化 | **缺口** |
| Renameuser | 账户改名 | **缺口** |
| ReplaceText | 批量文本替换 | **缺口** |
| Scribunto | Lua 模块 | **部分**：沙箱化 Lua 与 `mw.*` 子集；`mw.html` 和大部分库缺失（ADR 0027） |
| SecureLinkFixer | 将外部链接改写为 HTTPS | **缺口** |
| SpamBlacklist | 垃圾 URL 黑名单 | **缺口**（不在范围） |
| SyntaxHighlight_GeSHi | `<syntaxhighlight>` 高亮 | **缺口**（Markdown 代码块不带高亮） |
| TemplateData | 模板参数文档/编辑器 | **缺口** |
| TextExtracts | 纯文本/HTML 摘要 API | **部分**：只有搜索摘要；没有 extracts API |
| Thanks | 感谢通知 | **缺口**（不在范围） |
| TimedMediaHandler | 音视频播放与转码 | **缺口**（不在范围） |
| TitleBlacklist | 标题与用户名黑名单 | **缺口** |
| VisualEditor | 可视化编辑 | **缺口**（不在范围） |
| WikiEditor | 增强的维基文本工具栏 | **部分**：Djanki 有自己的工具栏（粗体/斜体/链接/代码/标题/列表/引用）、预览和字符计数；模板插入、查找替换和高亮缺失 |

**基础包皮肤：** Vector、MonoBook、Timeless 和 MinervaNeue（移动端）。Djanki 只有
一个内置响应式皮肤，没有皮肤选择器——四个全部是**缺口**。

## 20. 优先级

如果目标是 MediaWiki 客户端与编辑者体验的对齐，而不是完整克隆：

1. **浏览器审核界面** —— 删除/恢复/保护/修订删除、文件版本历史与上传新版本、
   文件删除/保护。
2. **Action API 规范化** —— `formatversion`、`maxlag`、`assert`、`meta=tokens`、
   `generator`、`titles/pageids/revids`、多模块组合、处处可用的 `continue`、
   MediaWiki 错误封装，以及客户端最常调用的缺失模块（`compare`、`opensearch`、
   `expandtemplates`、`purge`、`revisiondelete`、`import`/`export`）。
3. **解析器/渲染器深度** —— 引用、`<nowiki>`/`<pre>`、标题锚点/目录、画廊、
   `rowspan`/`colspan`、图片选项、净化 HTML 通道（render-v2）与 Rust 对齐。
4. **搜索质量** —— 拼写建议、操作符、命名空间筛选、高亮和排序权重配置。
5. **媒体管线** —— 缩略图/缩放、EXIF/尺寸、分块上传、文件回退/旋转、画廊与播放。
6. **最近更改/监视列表收尾** —— 分组视图、实时更新、书签、`from`/`to`、
   原始监视列表、过期和 feed。
7. **其余特殊页面与平台服务** —— §14 列出的页面；若规模需要，再考虑作业队列/
   解析缓存。

本列表不是对当前发布的承诺。`docs/todo.md` 仍是进行中和推迟工作的权威记录。
