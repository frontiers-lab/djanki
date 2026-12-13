# 0031 — MediaWiki 风格回退

- 状态：已接受
- 日期：2026-12-13
- 建立在：[ADR 0026](0026-change-tags.md)、[ADR 0030](0030-typed-hook-completion.md)

## 背景

编辑者和反破坏工具需要一键撤销单个账户最近一连串编辑的方法。MediaWiki 的
`action=rollback` 不接收目标修订：它从当前修订开始回退该具名用户的每一次连续编辑，
并把页面留在该连续编辑之前的状态。该功能属于与巡查、删除和保护相同的审核面，并且
必须通过 REST API、MediaWiki 适配器和浏览器 UI 可见。

变更标签工作（ADR 0026）已经预留了 `rollback` 标签，类型化钩子工作（ADR 0030）已经
声明了 `rollback.perform` action，因此回退只需要服务、传输端点和 UI。

## 决定

1. **服务。** `apps/core/services/rollback.py::rollback_page()` 接收页面、执行者、
   目标账户和强制的 `base_revid`。它要求 `core.rollback` 以及常规 `edit` 检查
   （认证、封禁、命名空间、删除与编辑保护），然后从当前修订开始向后走过目标的连续
   编辑。新修订恢复该连续编辑紧前一个修订的 `main`、`properties` 以及任何附加槽位，
   并复用不可变的 `Content` 行。
2. **不做猜测。** 当前修订必须由目标撰写。如果另一位编辑者在目标的连续编辑之后保存
   过，服务抛出 `rollback_error`，而不是回退交错的历史。连续编辑一直到达页面第一个
   修订时也会失败：没有更早的状态可恢复。
3. **原子写入。** 修订、`rollback` 变更标签、标题/分类/文件/链接投影、操作日志行与
   类型化钩子一起提交或回滚。修订作者是执行者；拥有 `user.bot` 权限的执行者会得到
   带机器人标志的修订。默认注释为
   `Reverted edits by <target> to last revision by <author>`。
4. **权限。** `core.rollback` 是新的 `core.Page` 权限，在 `PERMISSION_MAP` 和
   `MW_RIGHTS` 中由 `rollback` 映射而来，并播种给 `sysop` 组。由于回退通过常规写入
   路径构建修订，执行者实际上还需要 `core.edit_page` 和 `core.apply_change_tags`
   （sysop 和普通用户都已持有两者）。
5. **REST。** `POST /api/v1/pages/{id}/rollback` 接受 `base_revid` 以及
   `user_id` 或 `user`（用户名）中的恰好一个，可选的 `summary`，并使用现有修订
   序列化器返回新修订。冲突保持标准 `409 edit_conflict` 信封；领域失败使用
   `{"error": {"code": "rollback_error", ...}}`。
6. **MediaWiki 适配器。** `action=rollback` 接受 `title` 或 `pageid`、`user`、
   `summary` 以及 MediaWiki `token` 参数（为客户端兼容而接受，与适配器的其他写入
   动作一样，因为认证由会话/API 凭据类处理）。它返回 `rollback` 对象，含 `title`、
   `pageid`、`old_revid`、`new_revid` 和 `summary`，以及历史拼写
   `oldrevid`/`newrevid`。
7. **Web UI。** 历史与最近更改会为拥有回退权限的调用者渲染受 CSRF 保护的 POST 表单；
   它只出现在页面的当前修订上，并提交 `base_revid`、目标用户名和安全的 `next`
   目标。成功与领域失败显示为 flash 消息。页面级保护由服务重新检查，因此即使受保护
   页面的最近更改链接可见，若调用者缺少相应级别仍会被拒绝。
8. **可观测性。** 服务派发规范化的 `operation` 事件，`event="page.rolled_back"`
   （详情：新修订、目标账户、被回退的 revid 与标签），并在同一事务中通过
   `emit_rollback_performed()` 派发类型化 `rollback.perform` action。

## 后果

- 回退从不重写或删除历史；它追加一个修订，其槽位指向更早的 `Content` 行。
- 当前修订不是目标所作的页面会被拒绝，而不是被静默解释为部分回退。
- 该功能继承每一条现有编辑规则（封禁、级联保护、界面命名空间、隐藏），因为它调用
  同一个权限辅助函数。
- `RevisionTag` 与新修订在同一事务中记录，因此失败的回退既不会留下修订，也不会留下
  标签。
- `sysop` 的组权限数因 `core.rollback` 增加一。不需要新表；唯一的迁移是权限的
  `AlterModelOptions`。

## 被否决的方案

- **只回退最后一个修订。** MediaWiki 用户期望整个连续编辑；只停在一个编辑上需要重复
  点击，且与撤销没有区别。
- **在历史任意位置查找目标的修订。** 那会回退目标编辑之间其他编辑者的工作，而该功能
  明确避免这一点。
- **原地重写当前修订。** 修订不可变，且项目的审计/搜索投影假定仅追加历史。
- **用较早文本复用 `edit_page`。** 那会复制规范文本并创建新的 `Content` 行；使用现有
  槽位内容的 `create_revision` 保留了内容寻址去重。
- **在保护模型中要求单独的 `rollback` 动作。** 回退是编辑形状的动作；复用 `edit`
  保护与 MediaWiki 一致，并避免第五个受保护动作。

## 后续工作

- 撤销（`mw-undo`）共享标签词汇，但以特定修订为目标，是独立的编辑工作流。
- 最近更改日志行混排（ADR 0034）可能添加回退日志行。
- 批量回退工具需要显式的多页面选择和节流。
