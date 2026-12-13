# 0026 — 变更标签 v1

- 状态：已接受
- 日期：2026-12-13

## 背景

MediaWiki 允许编辑者和软件为修订附加命名变更标签（例如 `mw-undo`、`mw-blank`
或 `rollback`），并通过最近更改、修订历史与 action API 暴露它们。Djanki 没有
标签存储，因此即将到来的回退（rollback）与撤销（undo）工作无处记录修订存在的
原因，MediaWiki 适配器也无法接受或过滤 `tags`。

标签词表由站点管理：标签必须先存在才能应用，停用一个标签不得重写历史。标签以
修订为作用域；它们不是页面分类、保护级别或自由形式的修订注释。

## 决定

1. **两个模型。** `core.ChangeTag` 是注册表：唯一的 1–64 字符 slug `name`、可选的
   `display_name`/`description`、`active` 标志以及定义操作者快照。`core.RevisionTag`
   将一个标签应用到一个修订，具有唯一的 `(revision, tag)` 约束和 `(tag, revision)`
   索引。标签外键为 `PROTECT`，因此带历史的标签在逻辑上不可能删除；只支持停用。
   应用操作者会被快照（`applied_by` / `applied_by_name` / `applied_at`）。
2. **迁移与播种。** 一个 core 迁移创建表并播种 MediaWiki 兼容的内置标签
   （`rollback`、`mw-undo`、`mw-manual-revert`、`mw-replace`、`mw-blank`）。反向
   操作只移除这些名称。`manage.py seed_change_tags` 重新运行同一个幂等辅助函数。
3. **服务边界。** `apps/core/services/tags.py` 拥有解析与写入。`resolve_tags` 拒绝
   未知名称（`unknown_tag`），在应用时也拒绝非活跃标签（`inactive_tag`），并要求
   `core.apply_change_tags`。`define_change_tag` 与 `set_change_tag_active` 要求
   `core.manage_change_tags`。
4. **原子写入路径。** `create_revision` 接受可选的 `tags` 序列，并在修订事务内、
   槽位之后写入 `RevisionTag` 行。页面创建、编辑、移动、交换、删除和恢复都会传递
   标签。删除、恢复、保护和上传不写修订，因此它们校验标签并把名称记录到
   `OperationLog.details["tags"]`。无效或未授权的标签会回滚整个操作。
5. **事件契约。** `revision.created` 在信封版本 1 内获得追加式 `tags` 数组。
6. **权限。** `core.manage_change_tags` 播种给 sysop。`core.apply_change_tags` 播种
   给 `user`、`autoconfirmed`、`sysop` 和 `bot`。`MW_RIGHTS` 映射
   `managechangetags`、`applychangetags` 和 `changetags`。
7. **REST。** 修订序列化器暴露 `tags`；页面创建/编辑（以及其他页面写入序列化器）
   接受 `tags`；`/api/v1/recent-changes/?tag=NAME` 过滤；列表端点使用单查询预取，
   因此标签永远不会造成 N+1。
8. **MediaWiki 适配器。** `action=edit/delete/undelete/protect/upload/move` 接受
   竖线分隔的 `tags`；`prop=revisions` 支持 `rvprop=tags`；`list=recentchanges`
   输出 `tags`，并在 `rcshow`/`rchide` 与 `rctag`/`tagfilter` 中识别标签名；
   `action=maniptags` 通过服务添加/移除标签。
9. **Web UI。** 编辑/创建/上传表单接受逗号分隔的标签，历史与最近更改行渲染标签
   chip，最近更改接受 `?tag=`。

## 后果

- 标签是一等修订元数据，无需更改修订或槽位模型。忽略追加式事件字段的消费者继续
  工作。
- 停用是唯一的退役路径。未来的“带使用情况删除”策略需要解绑应用或将外键改为可空，
  这正是当前外键为 `PROTECT` 的原因。
- 修订上的标签列表遵循应用顺序（`RevisionTag.id`），而非字母顺序，因此 UI 可以
  显示动作提供它们的顺序。
- 最近更改的标签过滤会连接应用表；`distinct()` 与 `(tag, revision)` 索引保持分页
  正确且廉价。
- 自动标签（例如 bot 或新页面标签）以及日志行混排被有意排除在 v1 之外。

## 被否决的方案

- **将标签存为 `Revision` 上的 JSON 字段。** 这会使过滤和逐标签索引变得别扭，并
  绕过注册表的权限模型。
- **把标签放进 properties 槽位。** Properties 驱动标题/分类投影且客户端可编辑；
  标签是服务端校验的站点元数据。
- **删除带使用情况的标签。** MediaWiki 保留标签定义并隐藏它们；级联删除要么丢失
  审计数据，要么强制应用行为可空。
- **在修订之后用第二个事务应用标签。** 失败会留下未打标签或部分打标签的修订，
  而这正是原子写入路径要防止的不一致。

## 后续工作

- 回退/撤销实现使用 `rollback` 与 `mw-undo` 标签（ADR 0031）。
- 分组最近更改与日志行混排（ADR 0034）。
- 标签管理特殊页面；v1 仅通过服务和 shell 暴露定义。
