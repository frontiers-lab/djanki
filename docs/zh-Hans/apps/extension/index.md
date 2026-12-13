# Extension 应用

`apps.extension` 是插件宿主。它建立在 `common/hooks.py` 的语言中立钩子契约之上；
版本化契约见 [hooks-v1](../../contracts/hooks-v1.md)，设计见
[ADR 0020](../../arch/decisions/0020-typed-hooks-and-plugin-host.md) 与
[ADR 0030](../../arch/decisions/0030-typed-hook-completion.md)。

## 钩子契约

`HookSpec` 声明名称、类型、处理程序接受的关键字参数、逐参数文档、文档所述返回
类型、错误策略与说明。共有三类：

- **action**：副作用；`hook_registry.emit(name, **context)` 按优先级（数字小者先）
  执行。默认异常向外传播，因此在写入事务内运行的钩子会使写入回滚。before-action
  监听器抛出 `HookVeto` 以中止变更。
- **filter**：值转换；`apply_filters(name, value, **context)` 串联处理程序，返回
  `None` 表示保持原值；非 `None` 结果必须匹配文档所述的 `return_type`。
- **first**：第一个非 `None` 结果胜出，后续监听器被跳过。

### 类型化服务边界契约（hooks v1.1）

最初的生命周期 action 在变更后触发，并共享一个通用 `operation` 信封。Hooks
v1.1 在功能需要转换、否决或观察特定操作的位置添加逐事件载荷。

| 钩子 | 类型 | 参数 | 返回 | 触发阶段 |
| --- | --- | --- | --- | --- |
| `revision.before_create` | filter | `value` 草稿、`page_id`、`actor`、`base_revid`、`content_model` | 草稿映射 | E2（修订服务） |
| `revision.after_create` | action | `page_id`、`revision_id`、`revision_number`、`actor`、`summary`、`content_model`、`slots` | 无 | E2（修订服务） |
| `page.delete` | action | `page_id`、`actor`、`reason`、`base_revid`、`revision_id` | 无；抛出 `HookVeto` 中止 | E2（页面服务） |
| `page.restore` | action | `page_id`、`actor`、`reason`、`base_revid`、`revision_id` | 无；抛出 `HookVeto` 中止 | E2（页面服务） |
| `block.create` | action | `actor`、`target`、`target_type`、`reason`、`expires_at`、`autoblock` | 无；抛出 `HookVeto` 中止 | E2（封禁服务） |
| `block.lift` | action | `actor`、`target`、`target_type`、`reason` | 无；抛出 `HookVeto` 中止 | E2（封禁服务） |
| `protection.change` | action | `page_id`、`actor`、`action`、`level`、`expires_at`、`cascade`、`reason` | 无；抛出 `HookVeto` 中止 | E2（保护服务） |
| `tag.apply` | action | `revision_id`、`tags`、`actor`、`reason` | 无 | E2（标签服务） |
| `tag.remove` | action | `revision_id`、`tags`、`actor`、`reason` | 无 | E2（标签服务） |
| `email.send` | filter | `value` 信封、`actor`、`kind` | 信封映射；抛出 `HookVeto` 阻止 | E2（邮件服务） |
| `rollback.perform` | action | `page_id`、`actor`、`target_user`、`revision_id`、`reverted_revision_ids`、`summary` | 无 | E2（回退服务） |
| `parser.before_parse` | filter | `value` 源文本、`content_model`、`page`、`context_title`、`user` | 源字符串 | E2（渲染调用点） |
| `renderer.before_render` | filter | `value` 展开后源文本、`content_model`、`page`、`context_title`、`user` | 源字符串 | E2（渲染调用点） |
| `extension.lookup` | first | `key`、`context` | 第一个非 `None` 值 | 任何功能可用 |

`apps/core/services/hooks_helpers.py` 构建规范载荷并保护每个契约，因此阶段 E2 只需
在服务边界添加一行调用。它不导入任何模型，也不执行权限检查。

现有生命周期 action（`page.created`、`page.edited`、`page.moved`、`page.deleted`、
`page.restored`、`page.protected`、`page.patrolled`、`user.blocked`、
`user.unblocked`、`user.rights_changed`、`file.uploaded`、`file.moved`、
`interface.message_saved` 以及规范化的 `operation`）为向后兼容保持不变。Before
钩子和 after 钩子是追加式的：服务可以同时发出 `page.delete`（之前）和
`page.deleted`（之后）。

Phase E2 接好了每个核心服务边界。before-action 的否决会在服务边缘转换，因此调用方
看到的是领域错误：`HookVetoed`（修订、页面和保护服务）、`InvalidBlock`（封禁服务）
或 `EmailUnavailable`（邮件）。事后监听器仍会传播自己的异常，从而回滚外层事务。
parser/render 过滤器留给拥有这些调用点的工作流。

## 审计：已声明与已触发

每个已声明契约、它当前在哪里触发，以及其载荷是否特定于事件。

### Action

| 规范 | 触发位置 | 载荷 |
| --- | --- | --- |
| `operation` | 每次 `emit_operation` 调用 | 通用信封 |
| `page.created` | `apps/core/services/pages.py:create_page` | 通用信封 |
| `page.edited` | `apps/core/services/pages.py:edit_page` | 通用信封 |
| `page.moved` | `apps/core/services/moves.py`（移动和交换路径） | 通用信封 |
| `page.deleted` | `apps/core/services/pages.py:delete_page` | 通用信封 |
| `page.restored` | `apps/core/services/pages.py:restore_page` | 通用信封 |
| `page.protected` | `apps/core/services/protection.py:protect_page` | 通用信封 |
| `page.patrolled` | `apps/core/services/patrol.py:patrol_revision` | 通用信封 |
| `user.blocked` | `apps/user/services/blocks.py:block_user` | 通用信封 |
| `user.unblocked` | `apps/user/services/blocks.py:unblock_user`、`unblock_ip` | 通用信封 |
| `user.rights_changed` | `apps/user/services/rights.py:change_user_rights` | 通用信封 |
| `file.uploaded` | `apps/file/services/files.py:upload_file` | 通用信封 |
| `file.moved` | `apps/file/services/files.py:move_file` | 通用信封 |
| `interface.message_saved` | `apps/interface/services/projection.py`（直接 `emit`） | 通用信封，无操作日志行 |
| `revision.after_create` | `apps/core/services/revisions.py:create_revision` | 类型化载荷 |
| `page.delete`、`page.restore` | `apps/core/services/pages.py:delete_page` / `restore_page` | 类型化载荷 |
| `block.create`、`block.lift` | `apps/user/services/blocks.py`（封禁/解除路径） | 类型化载荷 |
| `protection.change` | `apps/core/services/protection.py:protect_page`（每个操作一次） | 类型化载荷 |
| `tag.apply`、`tag.remove` | `apps/core/services/tags.py:apply_revision_tags` / `remove_revision_tags` | 类型化载荷 |
| `rollback.perform` | `apps/core/services/rollback.py:rollback_page` | 类型化载荷 |

### Filter 与 first 结果钩子

| 规范 | 触发位置 | 返回 |
| --- | --- | --- |
| `interface.text` | `apps/interface/services/messages.py:resolve_interface_text` | `str` |
| `render.html` | `apps/webui/views/{pages,navigation}.py`、`apps/api/mediawiki/views.py:parse` | `str` |
| `search.query` | `apps/search/services/index.py:search_documents` | `str` |
| `revision.before_create` | `apps/core/services/revisions.py:create_revision` | `dict` |
| `email.send` | `apps/user/services/email.py`（每条出站消息） | `dict` |
| `parser.before_parse` | 尚未触发（parser/render 工作流） | `str` |
| `renderer.before_render` | 尚未触发（parser/render 工作流） | `str` |
| `extension.lookup`（`first`） | 尚未触发；仅参考插件和测试 | 任意非 `None` 值 |

### 未类型化或通用契约

- 十四个 v1.1 之前的生命周期 action 都共享一个 `_OPERATION_PARAMETERS` 信封
  （`event`、`target_type`、`target_id`、`actor`、`target_title`、`reason`、
  `details`）。它们按名称和错误策略类型化，而不是按逐事件载荷；插件应将该信封
  视为仅文档用途。
- `interface.message_saved` 是直接发出、而非通过 `emit_operation` 发出的面向插件
  事件，因此它有意不创建第二条操作日志行。
- 没有任何代码路径会触发 `BUILTIN_SPECS` 未声明的钩子名；注册表在注册时拒绝未知
  名称。

### 监听器注册路径

1. `apps/user/apps.py` —— 在 `page.created`/`page.edited` 上为
   `user.autoconfirm` 和 `user.watch` 使用旧 `register_hook`。
2. `apps/special/apps.py` —— 在 `operation` 上为 `special.operation_log` 使用旧
   `register_hook`。
3. 从 Django `ready()`、`DJANKI_PLUGINS` 或 `djanki.plugins` entry point 到达的
   `Plugin.setup` 中调用 `PluginAPI.register`。
4. 对带 `@hookimpl` 标记的方法使用 `PluginAPI.implementing`。
5. 树内代码和测试直接调用 `hook_registry.register`。

## 校验与诊断

注册会以清晰的错误拒绝：

- 未知钩子名（`UnknownHookError`）；
- 无法接受 spec 参数的回调（`HookRegistrationError`）：filter 处理程序必须按位置
  接受第一个参数，并按关键字接受其余每个文档参数；action 和 first-result 处理程序
  必须按关键字接受每个文档参数；
- 带有契约从不传递的必需参数的 action 回调；
- 与 spec 不一致的已声明 `kind`（`HookRegistrationError`）；
- 类型错误的非 `None` filter/first 结果（`HookResultError`，或在 `isolate` 下
  记录并跳过）。

注册表会为每个被拒绝的注册以及每个没有监听器的 `requires_provider` 契约累积
`HookDiagnostic`。重新注册相同的 callable、插件、优先级和 kind 是幂等的；用不同
回调、插件或优先级替换同一身份会记录 `duplicate` 诊断。

## 编写插件

```python
from apps.extension.plugins import Plugin, hookimpl


class AuditPlugin(Plugin):
    name = "acme.audit"
    version = "1.0.0"
    description = "把编辑写入外部审计日志。"
    requires = ("acme.core",)

    def setup(self, api):
        api.register(
            "page.edited", self.record, name="audit.edit", priority=50,
            kind="action",
        )

    @hookimpl("interface.text", priority=10, kind="filter")
    def decorate(self, value, **_):
        return value

    def record(self, **event):
        ...
```

`PluginAPI.register` 默认以插件名标记实现；`api.implementing(self)` 会注册所有带
`@hookimpl` 的方法。两者都接受可选的 `kind` 声明，且必须与 spec 匹配。

### 参考插件

`apps/extension/test_hooks_completion.py` 包含 `ReferencePlugin`，一个可运行的测试
夹具，注册一个 action、一个 filter 和一个 first-result 监听器。补全测试用它证明：

- 升序优先级顺序和稳定的替换位置；
- filter 串联和文档所述的返回类型；
- first-result 短路与回退；
- action 监听器用 `HookVeto` 否决 before-action 钩子；
- `isolate` 与 `propagate` 错误策略；
- `plugins --check` 与 `--hooks --json` 行为；
- 旧 `register_hook`/`dispatch_hook` 委托。

## 加载

三种路径汇聚到同一个注册表：

1. Django 应用在自己的 `AppConfig.ready()` 中调用 `api.register(...)`；
2. `DJANKI_PLUGINS` 列出 `module:PluginClass` 或 `module:setup` 目标；
3. 已安装的包发布 `djanki.plugins` entry point 组。

设置：

| 设置 | 默认值 | 含义 |
| --- | --- | --- |
| `DJANKI_PLUGINS` | 空 | 启动时加载的逗号分隔点分目标 |
| `DJANKI_PLUGIN_DISABLED` | 空 | 按清单名跳过 |
| `DJANKI_PLUGIN_ENTRY_POINTS` | 开 | 发现 `djanki.plugins` entry point 组 |
| `DJANKI_PLUGIN_STRICT` | 开 | 导入、排序或 setup 失败时启动失败 |

`requires` 列出其他插件；setup 顺序为拓扑序，缺失、被禁用或循环依赖都是错误。

## 内省

```bash
uv run python manage.py plugins
uv run python manage.py plugins --hooks
uv run python manage.py plugins --json
uv run python manage.py plugins --check
```

`--hooks` 显示每个 spec 的类型、参数、文档所述返回类型、错误策略和按优先级排序的
监听器。`--json` 以数据形式暴露相同字段。`--check` 在任意插件被禁用或失败，或
注册表报告未知 spec、错误签名、错误 kind、重复身份或缺失必需提供者时，以非零状态
退出。

## 兼容性

`apps.extension.hooks` 重新导出 `apps.core.hooks` 的旧 API（`register_hook`、
`dispatch_hook`、`registered_hooks`、`unregister_hook`、`emit_operation`），以
`legacy` 插件标签委托给类型化注册表。现有 `user.autoconfirm`、`user.watch` 与
`special.operation_log` 观察者无需修改。新代码应使用插件 API。

## 范围与非目标

- 插件是受信任的部署代码。没有沙箱、运行时安装或动态加载用户提供的 Python。
- 钩子是进程内同步的。跨进程持久投递仍由事务性 outbox 负责
  （[events-v1](../../contracts/events-v1.md)）。
- 钩子不改变访问控制；权限仍在 `apps.core.permissions`。
