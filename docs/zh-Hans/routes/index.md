# 路由

## 已实现的路由

请求/响应详情见 [API 应用](../apps/api/index.md)。

| 方法 | 路径 |
| --- | --- |
| GET/POST | `/api/v1/pages/` |
| GET/POST | `/api/v1/tokens/` |
| DELETE | `/api/v1/tokens/{id}/` |
| POST | `/api/v1/tokens/{id}/rotate/` |
| GET | `/api/v1/operations/` |
| GET | `/api/v1/search/?q=...` |
| POST | `/api/v1/bot-credentials/` |
| DELETE | `/api/v1/bot-credentials/{uuid}/` |
| POST | `/api/v1/files/` |
| GET | `/api/v1/files/{id}/` |
| GET | `/api/v1/files/{id}/revisions/` |
| POST | `/api/v1/files/{id}/move` |
| GET | `/api/v1/recent-changes/` |
| GET/DELETE | `/api/v1/pages/{id}/` |
| POST | `/api/v1/pages/{id}/edit` |
| GET | `/api/v1/pages/{id}/revisions/` |
| POST | `/api/v1/pages/{id}/restore` |
| POST | `/api/v1/pages/{id}/move` |
| POST | `/api/v1/pages/{id}/protect` |
| POST | `/api/v1/pages/{id}/rollback` |
| POST/DELETE | `/api/v1/pages/{id}/watch` |
| GET | `/api/v1/watchlist/` |
| GET | `/api/v1/revisions/{revid-or-slug}/` |
| GET | `/api/v1/revisions/{revid-or-slug}/slots/` |
| GET | `/api/v1/titles/?title=...&namespace=0` |
| GET | `/api/v1/titles/bindings/?title=...` |
| GET | `/api/v1/categories/members/?title=...&namespace=14` |
| GET | `/api/v1/categories/bindings/?title=...&namespace=14` |
| GET | `/api/v1/users/{id}/` |
| POST | `/api/v1/users/{id}/block` |
| POST | `/api/v1/users/{id}/unblock` |
| GET | `/api/v1/users/{id}/blocks/` |
| GET/POST | `/api/v1/users/{id}/rights/` |
| GET/PATCH | `/api/v1/users/me/preferences/` |
| GET | `/api/v1/users/{id}/contributions/` |
| GET | `/api/v1/groups/` |
| POST | `/api/v1/revisions/{lookup}/patrol` |
| POST | `/api/v1/blocks/` |
| POST | `/api/v1/blocks/lift` |
| GET | `/api/v1/blocks/ip/?ip=...` |
| GET | `/api/v1/revisions/{revid-or-slug}/diff/?against=...` |
| GET | `/api/v1/pages/{id}/paragraphs/?revid=...` |
| POST | `/api/v1/pages/{id}/paragraphs/lock/` |
| DELETE | `/api/v1/pages/{id}/paragraphs/lock/{index}/` |
| POST | `/api/v1/pages/{id}/edit-paragraphs/` |
| GET | `/api/v1/pages/{id}/merge-proposals/?status=...` |
| GET | `/api/v1/pages/{id}/merge-proposals/{pid}/` |
| POST | `/api/v1/pages/{id}/merge-proposals/{pid}/decide/` |
| POST | `/api/v1/pages/{id}/merge-proposals/{pid}/apply/` |
| POST | `/api/v1/pages/{id}/merge-proposals/{pid}/withdraw/` |
| GET | `/api/v1/namespaces/` |
| POST | `/internal/v1/parse`（共享内部令牌） |
| GET | `/internal/v1/search`（共享内部令牌） |
| GET/POST | `/api.php` |
| GET | `/`（重定向到 `MediaWiki:Mainpage` 指定的主页面） |
| GET/POST | `/login/` |
| POST | `/logout/` |
| GET/POST | `/register/` |
| GET/POST | `/preferences/`（`?section=profile|recent-changes|watchlist|email|password|sessions|tokens`） |
| GET/POST | `/password-reset/` |
| GET/POST | `/password-reset/{uidb64}/{token}/` |
| GET | `/confirm-email/{token}` |
| GET | `/contributions/{username}` |
| GET | `/user/{name}` |
| GET | `/user/{name}/talk` |
| GET/POST | `/user/{name}/email` |
| POST | `/i18n/setlang/`（语言偏好端点） |
| GET | `/wiki/{title}`（`?oldid=`、`?diff=prev&oldid=`、`?diff=N&oldid=M`） |
| GET | `/wiki/File:{name}`（文件描述页面） |
| GET | `/wiki/Special:AllMessages`（重定向到消息目录） |
| GET | `/history/{title}` |
| GET/POST | `/wiki/{title}?action=edit\|history\|watch`（MediaWiki 兼容） |
| GET/POST | `/edit/{title}`（缺失时创建） |
| POST | `/watch/{title}` |
| GET | `/paragraphs/{title}` |
| POST | `/paragraphs/{title}/lock` |
| POST | `/paragraphs/{title}/edit` |
| POST | `/paragraphs/{title}/proposals/{id}/decide` |
| POST | `/paragraphs/{title}/proposals/{id}/apply` |
| POST | `/paragraphs/{title}/proposals/{id}/withdraw` |
| GET | `/r/{revid-or-slug}` |
| GET | `/recent-changes/?days=&limit=&namespace=&user=&hideminor=&hidebots=&hideanons=&hideliu=&hidemyself=&hidepatrolled=&since=last` |
| GET | `/recent-changes/feed/` |
| POST | `/patrol/{revision_id}` |
| POST | `/rollback/{title}` |
| GET | `/watchlist/` |
| GET | `/watchlist/pages/` |
| GET/POST | `/upload/` |
| GET | `/wiki/Category:{name}` |
| GET | `/search/?q=...` |
| GET | `/special/` |
| GET | `/special/<slug>/` |
| GET | `/special/random/` |
| GET | `/special/page-info/?title=...` |
| GET | `/special/category-tree/` |
| GET | `/special/statistics/` |
| GET | `/special/version/` |
| GET | `/special/namespaces/` |
| GET | `/special/all-messages/?q=...`（MediaWiki 命名空间界面目录） |
| GET | `/special/maintenance/` |
| POST | `/special/maintenance/<slug>/` |
| GET/POST | `/special/user-rights/` |
| GET | `/special/group-rights/` |
| GET/POST | `/special/block/` |
| GET/POST | `/special/unblock/` |
| GET/POST | `/special/tags/`（别名 `/wiki/Special:Tags`） |
| GET/POST | `/api/v1/tags/` |
| PATCH | `/api/v1/tags/{name}/` |
| GET | `/api/v1/tags/{name}/revisions/` |
| GET | `/special/protection-log/?page=...&action=...&level=...&expiry=...&performer=...` |
| GET | `/special/log/<log_type>/?target=...&performer=...&days=...`（`delete`、`block`、`rights`、`upload`、`move`、`patrol`） |
| GET | `/api/schema/`, `/api/docs/` |

`{revid-or-slug}` 接受十进制全局 revid 或 `p{page_id}-r{page_rev_number}`。

## Web UI

服务端渲染 UI 覆盖页面渲染、规范化重定向、main 槽位编辑、
修订历史、修订永久链接与差异、最近更改、浏览器搜索、一个主页、
登录、登出和自助注册、分类和文件描述
页面、监视列表和上传。Wikitext 和 Markdown 通过
render-v1/markdown-v1 契约渲染，包括链接图片的 `<img>` 渲染和
缩略图，且上述 MediaWiki 兼容路由镜像相同的操作。
段落锁、段落编辑和合并提议审查可在
`/paragraphs/{title}` 使用（ADR 0013），REST API 仍然是编程接口。

`/` 重定向到 `MediaWiki:Mainpage` 指定的 wiki 主页面（默认 `Main Page`），
因此首页是普通文档，带有历史与编辑操作。完整页面列表位于 `/special/all-pages/`。

每条路由都渲染完整文档。带有 `X-Djanki-Fragment: 1` 的请求
会收到带片段基础的同一页面模板，因此 `djanki.js` 可以在
History API 导航期间替换内容区域（ADR 0017）。没有路由是仅片段的，
也没有任何东西要求 JavaScript。

界面通过 Django 的 `gettext` 目录（`en`、`zh-hans`、`zh-hant`）翻译。区域中文代码
（`zh-cn`、`zh-tw` 等）会启用对应字形目录，同时保留区域代码用于渲染期的字词转换。
`/i18n/setlang/` 由页脚语言切换、登录卡片和“偏好设置”中的语言字段使用；
偏好保存在 `UserPreferences.language`，页脚切换则通过 session/cookie 覆盖匿名读者。
设计令牌、组件理由和断点记录在
[Web UI 设计](../apps/webui/design/index.md)中。
