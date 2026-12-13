# 0034 — 标签管理

- 状态：已接受
- 日期：2026-12-13

## 背景

ADR 0026 引入了 `core.ChangeTag` 和 `core.RevisionTag`，以及
`apps/core/services/tags.py` 中的标签写入路径。编辑者可以应用标签，最近更改和
修订历史可以按标签筛选，`manage.py seed_change_tags` 创建了 MediaWiki 内置标签。
然而，标签*定义*只能通过 shell 或服务调用触及：没有 `Special:Tags`，没有 REST
管理端点，也没有 MediaWiki `list=tags`，因此运维人员无法检查使用情况、定义站点
特定标签，或在不动 Python 的情况下停用一个标签。

MediaWiki 将标签词汇视为站点数据。标签必须先存在才能应用，停用会停止新的应用而
不重写历史，注册表广泛可读，而变更限于 `managechangetags`。Djanki 已经在
`core.ChangeTag` 上用两个权限实现了相同的划分：`core.manage_change_tags` 用于
定义和激活，`core.apply_change_tags` 用于编辑。

## 决定

1. **在现有服务之上的单一管理面。** 所有三个新前端都调用 `define_change_tag`
   和 `set_change_tag_active`。不引入新的写入路径、模型、迁移或权限。
   `define_change_tag` 只更新非空的展示字段，并保留 active 标志和原始定义
   操作者/时间；`set_change_tag_active` 只翻转 `active`。`RevisionTag.tag` 外键
   保持 `PROTECT`，因此退役是停用，绝不是删除。
2. **Web UI 位于 `Special:Tags`。** `GET/POST /special/tags/`
   （`wiki-special-tags`）列出注册表，含名称、显示名、描述、活跃状态、使用次数、
   定义者和定义时间。筛选为 `q`（名称/显示名/描述子串）和 `active`（`all`、
   `active`、`inactive`）。列表每页 50 条，使用 `core.read` 即可读取；定义表单和
   两个切换按钮仅在持有 `core.manage_change_tags` 时渲染和接受。POST 受 CSRF
   保护，通过 messages 框架报告成功，并在校验失败或未知标签时重新渲染而不写入。
   `/wiki/Special:Tags` 重定向到规范路由。特殊页面索引在管理权限之后新增一个
   Tools 条目。
3. **REST。** `GET /api/v1/tags/` 返回带 `usage_count` 的分页注册表行，并接受
   `name`（子串）和 `active` 筛选。`POST /api/v1/tags/` 定义或更新标签。
   `PATCH /api/v1/tags/{name}/` 设置 `active`。
   `GET /api/v1/tags/{name}/revisions/` 返回分页应用记录，含 revid、slug、页面、
   修订时间戳/标志和应用操作者。读取需要 `core.read`；写入依赖服务的
   `core.manage_change_tags` 检查。错误使用标准包络；未知名称是 `unknown_tag`。
4. **MediaWiki `list=tags`。** 参数为 `tgtag`（可重复或用竖线/逗号分隔的名称）、
   `tglimit`（1–500，默认 10）、`tgcontinue`（偏移量）和 `tgprop`（`name`、
   `displayname`、`description`、`active`、`defined`、`count`）。未知 prop 返回
   `400` 而不是被忽略。行将 `defined` 暴露为 ISO-8601 时间戳并附 `definedby`，
   `count` 为应用次数。还有更多行的响应会发出通常的
   `continue: {"continue": "||", "tgcontinue": N}` 令牌。该模块像其他 list 模块
   一样要求 `core.read`。
5. **供审核者使用。** 修订应用端点与 Web 使用次数都读取 `RevisionTag`。端点通过
   `visible_pages` 排除已删除页面上的修订，始终排除已删除修订，并且除非调用者
   持有 `core.suppress_page`，否则隐藏已隐藏修订；它使用 `select_related` 预取
   修订和标签行。Web 列表和 REST 列表只注解一次 `Count("revisions")`，因此两者
   都不会逐行计数。

## 后果

- 运维人员获得同一注册表的三个一致视图。停用标签前可看到使用情况，退役的标签
  保留每一条历史应用。
- 定义服务的“只更新非空字段”规则意味着 REST 和浏览器表单无法通过提交空值来清除
  描述。清除文本需要显式哨兵或专门的服务变更；这有意不在范围内，以便标签历史
  保持可预测。
- `defined_by` 是可空外键，`defined_by_name`/`defined_at` 是快照。删除定义者的
  账户不会丢失审计线索。
- 标签管理不写修订，也不发出操作日志行。注册表是小型站点级配置；应用历史已可
  通过 `RevisionTag.applied_by` 和修订日志审计。
- 由于 `list=tags` 遵循适配器现有的偏移续页约定，页面之间的插入可能使某行移位。
  这与 `recentchanges`、`search`、`usercontribs` 和 `logevents` 一致。

## 被否决的方案

- **新增 `core.administer_change_tags` 权限。** `core.manage_change_tags` 已经
  正好表示“定义、激活和停用”；第二个权限会为一个动作制造两个事实来源。
- **通过删除标签来退役。** `RevisionTag.tag` 按设计为 `PROTECT`；删除要么丢失
  审计数据，要么需要可空的应用行。
- **声明式特殊页面列表。** 该页面需要 POST 表单和逐行切换控件，只读的 `Listing`
  框架无法建模。它改为复用特殊页面基础模板和静态组件。
- **在审核者端点中返回修订内容。** 审核者需要知道哪些修订携带标签，而不是重读
  它们；简短行加上页面和应用操作者已经足够，并保持可见性和查询成本简单。

## 后续工作

- 如果 wiki 需要，通过管理面清除现有显示名或描述。
- 按页面或命名空间的标签应用计数，以及从标签列表链接到筛选后的最近更改。
- 一旦钩子接线工作流落地，发出标签定义操作日志或钩子事件。
