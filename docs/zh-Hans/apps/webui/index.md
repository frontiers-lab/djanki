# Web UI 应用

浏览器路由包括：`/`（重定向到主页面）；用于阅读的 `/wiki/{title}`；以及位于独立顶层前缀下的
编辑/历史/监视操作（`/edit/{title}`、`/history/{title}`、`/watch/{title}`），因此
页面标题本身可以是 `edit/sth` 或 `sth/edit` 而不会冲突。为了兼容 MediaWiki，
`/wiki/{title}` 还接受 `?action=edit`、`?action=history` 和 `?action=watch`；两种
风格解析同一标题，并且永远不会与包含 `/edit` 的标题冲突，`/r/{revid-or-slug}`
用于修订永久链接，还有 `/recent-changes/` 和 `/search/`。读取路由通过
`apps.core.services.titles.resolve_title` 解析标题，将别名和重定向页面永久重定向到
规范标题，并通过 `render_markdown_text()`（Markdown 页面）或 `render_wikitext()`
（wikitext 页面）渲染主槽位：标题、内部链接、列表和强调会转为 HTML，所有其他源文本
则进行转义。编辑表单使用所显示的修订 ID 调用 `edit_page()`，或对缺失的标题以
`base_revid=0` 调用 `create_page()`，并在编辑冲突时保留草稿。渲染前会应用模板嵌入。
已链接的上传文件通过图像映射渲染，包括 `thumb` 图、`NNpx` 宽度和图注；更广泛的导航和
非数字图像尺寸仍待完成。

中文读者可在页脚或偏好设置中选择脚本或区域变体。
`apps.webui.middleware.ChineseVariantMiddleware` 为内容转换保留区域代码（`zh-tw`），
并激活共享的 `locale/zh_Hans`/`locale/zh_Hant` 目录。读取路径在渲染前对展开后的
源文本调用 `common.zh_variant.convert_markup()`（因此 `-{...}-` 规则可用），并在
`render.html` 过滤器之后对渲染文本节点调用 `convert_html()`。链接目标、属性、
存储修订、编辑框和 API 源字段永不转换；编辑预览和浏览器差异属于显示表面，会被
转换。见 [ADR 0033](../../arch/decisions/0033-chinese-variant-conversion.md)。

## 路由

| 路由 | 视图 | 用途 |
| --- | --- | --- |
| `/` | `navigation.home_view` | 重定向到 `MediaWiki:Mainpage` 指定的主页面（默认 `Main Page`） |
| `/login/` | `accounts.login_view` | 登录表单；启动会话并遵循安全的 `next` |
| `/logout/` | `accounts.logout_view` | 仅 POST 的退出登录 |
| `/register/` | `accounts.register_view` | 自助创建账户，由 `SiteConfig.open_registration` 控制 |
| `/wiki/{title}` | `pages.page_view` | 阅读页面、规范化标题、`?oldid=` 永久链接、`?diff=` 统一差异 |
| `/wiki/File:{name}` | `pages.page_view` (`_file_view`) | 带元数据和下载链接的文件描述页 |
| `/history/{title}` | `navigation.history_view` | 带永久链接和变更标签 chip 的分页修订历史 |
| `/new/` | `pages.create_view` | 输入标题后跳转到编辑器；标题已存在则跳转到该页面 |
| `/edit/{title}` | `pages.edit_view` | 编辑主槽位，带摘要、小编辑标志和逗号分隔的变更标签；标题缺失时创建新的 Markdown 页面 |
| POST `/edit/{title}/preview` | `pages.edit_preview_view` | 用阅读路径的渲染器渲染编辑框文本并返回 `{"html": …}`；不写入数据库 |
| `/paragraphs/{title}` | `paragraphs.paragraphs_view` | 段落列表、锁状态和待处理的合并提议 |
| `/paragraphs/{title}/lock` | `paragraphs.paragraph_lock_view` | 获取或释放段落锁 |
| `/paragraphs/{title}/edit` | `paragraphs.paragraph_edit_view` | 提交段落修改或删除 |
| `/paragraphs/{title}/proposals/{id}/…` | `paragraphs.proposal_*` | 决定、应用或撤回合并提议 |
| `/r/{revid-or-slug}` | `navigation.revision_view` | 渲染单个修订及其元数据 |
| `/recent-changes/` | `navigation.recent_changes_view` | 最新可见修订与操作日志行，支持 MediaWiki 风格筛选、字节变化、日志类型 chip 与巡查状态 |
| `/recent-changes/feed/` | `feeds.RecentChangesFeed` | 最新合并的修订与日志行的 RSS |
| `/patrol/{revision_id}` | `navigation.patrol_revision_view` | POST：标记修订为已巡查 |
| `/rollback/{title}` | `navigation.rollback_view` | POST：回退一个编辑者最新的连续编辑（ADR 0031） |
| `/preferences/` | `users.preferences_view` | 资料、最近更改、监视列表、邮件、密码、会话与令牌分区 |
| `/password-reset/` 等 | `users.password_reset_*` | 申请与完成密码重置 |
| `/confirm-email/{token}` | `users.confirm_email_view` | 确认待定邮件地址 |
| `/contributions/{username}` | `users.contributions_view` | 资料与分页贡献；也接受 IP |
| `/user/{name}` / `/user/{name}/talk` | `users.user_page_view` / `user_talk_view` | 重定向到用户页/讨论页 |
| `/user/{name}/email` | `users.email_user_view` | wiki 中介邮件 |
| `/special/user-rights/` 等 | `special_users.*` | 用户权限、组权限、封禁与解封；封禁支持禁止邮件、自己的讨论页、隐藏用户以及部分动作/页面/命名空间限制，解封接受 `#123` |
| `/special/tags/` | `tags.tags_view` | 列出带使用情况的变更标签注册表，定义/更新标签，并在不删除历史的情况下激活/停用；`/wiki/Special:Tags` 重定向到这里 |
| `/special/bot-passwords/` | `users.bot_passwords_view` | 仅限所有者的机器人密码列表/创建/撤销；生成的密钥以 `no-store` 显示一次；`/wiki/Special:BotPasswords` 重定向到这里 |
| `/special/log/{type}/` | `special.special_log_view` | 一种专用 MediaWiki 日志（`delete`、`block`、`rights`、`upload`、`move`、`patrol`）；未知类型 404 |
| `/search/` | `navigation.search_view` | 搜索表单和分页的当前修订结果 |
| `/watchlist/` | `navigation.watchlist_view` | 已登录用户监视页面的最近更改 |
| `/watchlist/pages/` | `navigation.watchlist_pages_view` | 监视页面的纯列表 |
| `/upload/` | `pages.upload_view` | 上传文件并打开其描述页；表单接受逗号分隔的变更标签 |
| `/wiki/Category:{name}` | `navigation.category_view` | 分类描述和可见成员页面 |
| `/watch/{title}` | `pages.watch_view` | POST：在监视列表中添加/移除页面 |

已隐藏的修订会对没有 `core.suppress_page` 的读者隐藏；已删除和已隐藏页面遵循与
REST API 相同的读取权限规则。

## 范围

- 读取路径使用 `apps.core.selectors` 和权限服务；该应用仅负责呈现。
- 历史和最近更改列表每页 50 行；搜索最多返回 50 条纯文本片段结果。
- 特殊操作日志位于 `/special/log/`；专用的 `/special/log/{type}/` 页面用
  `target`、`performer` 和 `days` 过滤同一 `OperationLog` 历史，每页 50 行，带共享
  tab 条以及来自统一日志的事件单元格链接。可见性遵循共享的
  `visible_log_history()` 规则；封禁日志要求 `user.block_user`。
- `Special:Block` 渲染动作复选框、每行一个标题的页面文本域和命名空间多选。将它们
  留空会创建站点级封禁；填写任意一项会通过共享封禁服务创建部分 `BlockRestriction`
  行，因此无效标题/动作会在表单上报告，且不写入任何内容。封禁与解封页面在既有标志
  旁渲染限制徽章（`action: …`、`page: …`、`namespace: …`）。`hide_user` 不能与
  限制组合。参见 [ADR 0035](../../arch/decisions/0035-partial-blocks.md)。
- 对于拥有 `core.rollback` 的调用者，历史与最近更改会在页面的当前修订上渲染受 CSRF
  保护的回退表单。它把 `base_revid`、目标用户名和安全的 `next` 目标 POST 到
  `/rollback/{title}`；成功与领域失败显示为 flash 消息，服务会在写入前重新检查页面
  保护、封禁和历史。
- 最近更改将 `Revision` 行与删除/恢复、封禁/解封、权限、上传、移动和巡查的操作日志
  行混排。它理解 `days`、`limit`、`namespace`、`user`、`tag`、`hideminor`、
  `hidebots`、`hideanons`、`hideliu`、`hidemyself`、`hidepatrolled`、`hidelog`、
  `logtype=<delete|block|rights|upload|move|patrol>` 和 `since=last`。合并按从新到
  旧，在完全相同的时间戳并列时修订排在日志行之前。修订行携带差异/历史链接、字节
  变化、新/小编辑/机器人/已巡查标志、变更标签 chip、用户/讨论/贡献链接和监视强调；
  日志行携带链接到 `/special/log/{type}/` 的日志类型 chip、动作标签、共享操作详情
  摘要，以及针对页面、文件、修订或用户目标的目标链接。历史行也显示标签 chip。参见
  [ADR 0037](../../arch/decisions/0037-recent-changes-log-rows.md)。
- 最近更改的日志可见性遵循专用日志：删除/恢复行需要已删除内容权限，已删除/已隐藏
  目标遵循共享日志选择器，每个封禁行需要 `user.block_user`，隐藏的封禁目标渲染为
  `(hidden)`。变更标签筛选应用于修订应用，因此省略日志行。RSS feed 使用同一合并与
  匿名可见性。
- 编辑、创建和上传表单接受逗号分隔的变更标签。未知或非活跃标签会重新渲染表单
  并显示领域错误，且不写入任何内容。
- `Special:Tags` 列出标签注册表，含名称、显示名、描述、活跃状态、使用次数、定义者
  和定义时间，并可按 `q` 和 `active` 筛选。列表使用 `core.read` 即可读取。对于
  持有 `core.manage_change_tags` 的调用者，页面还会渲染受 CSRF 保护的定义表单和
  逐行激活/停用按钮；服务会再次强制该权限。停用会保留每一条历史应用。参见
  [ADR 0034](../../arch/decisions/0034-tag-administration.md)。
- 偏好存储在 `apps.user.models.UserPreferences`；时区由
  `apps.user.middleware.UserTimezoneMiddleware` 从会话激活。监视列表分区还提供
  选择性加入的 `watchlist_email` 复选框；邮件仍受邮件分区的 `email_allow`、已
  确认地址和站点邮件开关门控。语言字段接受 `settings.LANGUAGES` 中的每个代码；
  中文区域代码按原样保存，激活其字形目录，并在后续请求中驱动内容转换。

## 呈现

所有模板通过 `{% extends base_template|default:"webui/base.html" %}` 继承
`webui/base.html`；当请求携带 `X-Djanki-Fragment: 1` 时，`fragment_base` 上下文
处理器会替换为 `webui/_fragment.html`，History API 导航正是通过这种方式只获取内容
区域（ADR 0017）。

- `static/webui/djanki.css` 承载设计系统：令牌、布局和组件，按级联层（`reset`、
  `tokens`、`base`、`layout`、`components`、`utilities`）组织，因此没有选择器会与
  其他选择器冲突。外壳由粘性搜索页头、分组导航侧栏（64rem 以下为抽屉）、
  带可选页边大纲的阅读列，以及带语言切换的页脚组成。
- `static/webui/djanki.js` 添加可记忆的亮/暗主题、移动抽屉与披露控件、标题锚点与
  页边大纲、编辑器工具栏与预览、上传拖放、可移除属性行，以及同源 History API 转场。
  每项功能都是可选的。
- `static/webui/fonts/` 自托管 Literata 和 Schibsted Grotesk（OFL，latin 与
  latin-ext woff2）。CJK 回退到平台的衬线/无衬线字体栈。
- `templatetags/webui_tags.py` 还提供 `{% icon "name" %}`；图标符号集中在
  `webui/_icons.html` 的内联 SVG sprite 中，不需要网络请求或图标字体。
- 页脚语言表单携带 `next` POST 到 Django 的 `set_language`；已登录读者的
  `UserPreferences.language` 仍会在下次保存偏好时优先生效。选择器列出英文和
  八个中文选项（原生标签），`page_language` 在 `<html lang>` 上保留区域代码
  （例如 `zh-tw`），即使 Django 读取的是 `zh_Hant` 目录。
- 读取视图在渲染前调用 `convert_markup()`，并在 `render.html` 过滤器之后调用
  `convert_html()`；`common.zh_variant` 保护链接目标、模板、URL、HTML 标签/属性
  和代码。Module 命名空间页面仍是转义的 Lua 源文本，绝不转换。
- `seo.py` 从渲染后的页面推导元描述、规范 URL 和 `Article` JSON-LD；
  `context_processors.page_meta` 提供规范 URL 和语言。
- `templatetags/webui_tags.py` 提供 `diff_rows`，为差异视图对统一差异行进行分类。
- 界面文本通过 `apps.interface` 的 `{% ui %}` 渲染；英文源字符串是默认值与
  gettext msgid，`MediaWiki:<key>` 页面可覆盖它。表单标签使用 `ui_lazy` 获得相同行为。
  每个新增 `{% ui %}` 字符串都必须同时加入 `locale/zh_Hans/LC_MESSAGES/django.po`
  （并由其生成 `locale/zh_Hant/LC_MESSAGES/django.po`）；
  提取器会维护 `apps/interface/contracts/messages.json`。
- `base.html` 通过 `{% block site_styles %}`/`{% block site_scripts %}` 注入
  `MediaWiki:Common.css` 与 `MediaWiki:Common.js`；`{% block head_extra %}` 仍是自由
  插入点。导航位于 `webui/_site_nav.html`，因此等价的 `MediaWiki:Sidebar` 可以在
  不改动布局的情况下替换其内容。
- `/preferences/?section=tokens` 创建、轮换和吊销 API 令牌。机器人卡片是共享
  partial（`webui/_bot_credentials.html`），由偏好设置和 `/special/bot-passwords/`
  渲染：创建需要 `user.bot`，而列出和撤销在该权限被移除后仍可用。每个携带生成的
  令牌或密钥的偏好设置或 bot-passwords 响应（创建、轮换和创建机器人）都会以
  `Cache-Control: no-store` 渲染；值永远不会被重定向、存储在会话中、写入消息或
  放入日志。

完整的设计理由——令牌、断点以及每个组件为何存在——见 [design/index.md](design/index.md)。

## 接口

- 使用：`resolve_title`、`resolve_revision`、`get_revision_state`、`page_history`、
  `visible_pages`、`search_documents`、`search_snippet`、`render_wikitext`、
  `permissions.can`、`register_user` 和 `SiteConfig.get_solo`。
- 通过 `apps/webui/templates/webui/` 下的 Django 模板渲染。
- 变体显示使用
  `common.zh_variant.convert_markup`/`convert_html`/`variant_for_request`；
  `apps.webui.middleware.ChineseVariantMiddleware` 在 `LocaleMiddleware` 之后记录
  请求变体并激活 `zh_Hans`/`zh_Hant`。

## 非目标

- 该应用不拥有任何领域写入逻辑；编辑提交调用核心服务。
- 不使用客户端框架；服务端渲染 HTML 优先。
