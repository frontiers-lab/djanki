# ADR 0030：类型化钩子补全与插件宿主加固

- **状态：** 已接受
- **日期：** 2026-12-13
- **扩展：** [ADR 0020](0020-typed-hooks-and-plugin-host.md)
- **契约：** [hooks-v1](../../contracts/hooks-v1.md)

## 背景

ADR 0020 引入了带有 `action`、`filter` 和 `first` 类型的类型化注册表、优先级排序
以及基于清单的插件宿主。实践中，注册表的大部分仍然很薄：

- 十四个生命周期 action 共享一个通用 `operation` 信封（`event`、`target_type`、
  `target_id`、`actor`、`target_title`、`reason`、`details`），因此监听器无法看到
  修订草稿、邮件信封或回退所还原的修订；
- 生产中没有任何 `first` 契约，`first_result` 也没有一致性测试；
- 注册会检查关键字名称，但不检查 filter 监听器能否按位置接收值、声明的 kind 是否
  与 spec 匹配，或监听器是否返回文档所述类型；
- `manage.py plugins --check` 只查看插件清单，因此在非严格设置期间发现的钩子名
  拼写错误或错误监听器签名不可见；
- 用不同回调替换注册身份会静默改变管线。

后续计划增加变更标签、封禁对等、保护变更、邮件规则、回退以及解析器/渲染扩展。
这些功能需要 before/after 边界和否决点，而不仅是事后操作日志。

## 决定

### 添加逐事件的服务边界契约

Hooks v1.1 向 `common/hooks.py` 添加以下契约：

| 契约 | 类型 |
| --- | --- |
| `revision.before_create` | filter |
| `revision.after_create` | action |
| `page.delete` / `page.restore` | action |
| `block.create` / `block.lift` | action |
| `protection.change` | action |
| `tag.apply` / `tag.remove` | action |
| `email.send` | filter |
| `rollback.perform` | action |
| `parser.before_parse` / `renderer.before_render` | filter |
| `extension.lookup` | first |

名称遵循现有点分、小写注册表风格。旧生命周期 action 保持不变：服务可以在变更前
发出 `page.delete`，在变更后发出 `page.deleted`。before-action 通过抛出
`HookVeto` 中止，该异常会逃逸 `emit`，从而回滚调用方的 `transaction.atomic()`
块。Filter 也通过抛异常否决，因为返回 `None` 已经表示“保持值不变”。

每个 spec 现在携带 `parameter_docs`、`return_type`、`return_description`、
`requires_provider` 和 `since`。`apps/core/services/hooks_helpers.py` 构建规范
载荷，因此功能服务只需添加一次调用，而不是重复字典形状。

### 加固注册与校验

- `HookSpec.return_type` 在运行时对非 `None` 的 filter 和 first 结果值强制执行
  （`propagate` 下抛 `HookResultError`，`isolate` 下记录并跳过）。
- Filter 和 first-result 钩子必须按位置接受其第一个文档参数；action 不得要求契约
  从不传递的参数。
- 注册可以声明其 `kind`；不匹配会被拒绝。
- 重新注册相同的 callable/plugin/priority/kind 是幂等的，从而保留
  `AppConfig.ready()` 行为。用不同内容替换同一身份会记录 `duplicate` 诊断。
- 被拒绝的注册以及没有监听器的 `requires_provider` 契约会累积为 `HookDiagnostic`
  值。
- `manage.py plugins --check` 会在插件被禁用/失败以及任何诊断时失败；`--hooks` 和
  `--json` 按优先级顺序暴露 kind、参数、返回类型和监听器。

### 保持信任模型

插件仍是受信的进程内部署代码。不引入沙箱、运行时安装或动态加载用户提供的 Python。
钩子是同步的；持久投递仍是 outbox 的职责。

## 后果

- 功能服务可以暴露类型化的 before/after 边界和有文档记录的否决路径，而无需更改
  访问控制或 outbox。
- 钩子名拼写错误、签名不匹配、错误 kind、重复身份或缺失必需提供者现在会让
  `manage.py plugins --check` 以清晰消息失败，而不是静默什么都不做。
- Filter 类型强制是运行时检查，而非静态分析；返回错误类型的插件会在调用点失败，
  并指出钩子和监听器名称。
- 现有 v1 插件和旧 `register_hook` 表面继续工作。
- 注册表仍是进程本地的，诊断不会持久化；新的 worker 必须在其自身启动或检查运行时
  失败。

## Phase E2 接线

契约在此交付；拥有每个变更的服务会在功能分支合并后接线。
`apps/core/services/hooks_helpers.py` 中的辅助函数是预期的调用点：

- `create_revision` —— 在槽位规范化之前调用 `apply_revision_before_create`，在投影
  之后调用 `emit_revision_after_create`。
- `delete_page` / `restore_page` —— 在事务内调用 `emit_page_before_delete` /
  `emit_page_before_restore`。
- `block_user` / `unblock_user` / `unblock_ip` —— `emit_block_before_create` /
  `emit_block_before_lift`。
- `protect_page` —— `emit_protection_before_change`。
- 变更标签服务 —— `emit_tags_applied` / `emit_tags_removed`。
- 邮件服务 —— 在 `send_mail` 之前调用 `filter_email_envelope`。
- 回退服务 —— `emit_rollback_performed`。
- 页面渲染/预览/API 解析路径 —— 在模板展开之前调用 `apply_parser_before_parse`，
  在 HTML 渲染之前调用 `apply_renderer_before_render`。

## 被否决的方案

- **把每个新钩子都做成 action。** Action 无法转换草稿或邮件信封，也没有地方表达
  有文档记录的返回类型。
- **Filter 返回 `False` 表示否决。** `None` 已经表示“不变”；重载它会破坏每个现有
  filter。显式的 `HookVeto` 异常无歧义，并能与 Django 事务组合。
- **在注册时做静态签名/类型分析。** 插件是普通 Python 对象，经常被装饰或包装；
  运行时检查是唯一可靠的契约强制方式。
- **把诊断持久化到数据库。** 钩子按设计是进程本地的；持久化注册失败会暗示一个本
  项目刻意不拥有的持久事件总线。
- **沙箱或运行时插件安装。** 不受信代码执行是本项目不承担的安全边界。

## 后续工作

- 在 phase E2 接好发出辅助函数，并添加服务级测试证明否决时回滚。
- 添加一个树外示例插件包和 entry point 集成测试。
- 考虑为界面管理员提供只读诊断端点。
