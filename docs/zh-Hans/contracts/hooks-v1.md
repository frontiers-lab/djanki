# Hooks v1

- **状态：** 稳定
- **版本：** 1.1（v1 契约保持不变；v1.1 增加类型化服务边界契约与诊断）
- **所有者：** `common/hooks.py`（注册表）、`apps/extension`（插件宿主）
- **一致性测试：** `apps/extension/tests.py`、
  `apps/extension/test_hooks_completion.py`

Hooks v1 是领域、Web UI 与插件之间的进程内扩展契约。它刻意不是 HTTP 契约，也不是
持久事件总线：处理程序在调用者的事务或渲染路径中同步运行。跨进程持久投递使用 outbox
契约（[events-v1](events-v1.md)）。

## 钩子规格

契约是 `HookSpec`：

| 字段 | 含义 |
| --- | --- |
| `name` | 稳定的点分标识，例如 `page.edited` |
| `kind` | `action`、`filter` 或 `first` |
| `parameters` | 每个处理程序必须接受的关键字名（filter 还要按位置接收第一个名称） |
| `parameter_docs` | 每个参数的人类可读说明 |
| `return_type` | 非 `None` filter/first 结果的运行时强制类型 |
| `return_description` | 人类可读的返回契约 |
| `error_policy` | `propagate`（默认）或 `isolate` |
| `requires_provider` | 没有注册监听器时 `plugins --check` 失败 |
| `since` | 引入该 spec 的契约版本 |
| `description` | 供 `manage.py plugins --hooks` 显示的人类可读说明 |

应用可以在导入时添加规格。v1 action 规格为 `operation`、`page.*`、`user.*`、
`file.*` 与 `interface.message_saved`；v1 filter 为 `interface.text`、
`render.html` 与 `search.query`。v1.1 服务边界契约如下。

## 调用语义

### Action

```python
hook_registry.emit("page.edited", event="page.edited", ...)
```

处理程序接收声明的关键字且不返回值。它们按优先级升序运行；相同优先级保持注册顺序。
抛异常的处理程序默认向外传播，从而回滚周围领域事务；`isolate` 规格记录日志并继续。
before-action 监听器抛出 `HookVeto` 以有意中止操作；服务会将其转换为自己的领域
错误。

### Filter

```python
new_value = hook_registry.apply_filters(
    "interface.text", value, key="Edit", language="en", params={}
)
```

第一个文档参数是当前值，并按位置传入；其余每个文档参数都按关键字传入。处理程序
返回替换值，或返回 `None` 表示不变。非 `None` 结果必须匹配 `return_type`；
`propagate` 下抛出 `HookResultError`，`isolate` 下监听器会被记录并跳过。最终值返回
给调用者。

### First result

```python
answer = hook_registry.first_result("extension.lookup", key="x", context={})
```

First-result 处理程序完全以关键字参数调用。处理程序返回值或 `None`；第一个非
`None` 结果胜出，后续处理程序被跳过。结果类型会像 filter 结果一样检查。

## 服务边界契约

v1.1 在功能需要转换或否决单个操作的位置添加逐事件载荷。名称与现有生命周期注册表
一致，旧的事后 action 为兼容性保留。

| 钩子 | 类型 | 参数 | 返回 |
| --- | --- | --- | --- |
| `revision.before_create` | filter | `value`、`page_id`、`actor`、`base_revid`、`content_model` | 草稿映射 |
| `revision.after_create` | action | `page_id`、`revision_id`、`revision_number`、`actor`、`summary`、`content_model`、`slots` | 无 |
| `page.delete` | action | `page_id`、`actor`、`reason`、`base_revid`、`revision_id` | 无；抛出 `HookVeto` 中止 |
| `page.restore` | action | `page_id`、`actor`、`reason`、`base_revid`、`revision_id` | 无；抛出 `HookVeto` 中止 |
| `block.create` | action | `actor`、`target`、`target_type`、`reason`、`expires_at`、`autoblock` | 无；抛出 `HookVeto` 中止 |
| `block.lift` | action | `actor`、`target`、`target_type`、`reason` | 无；抛出 `HookVeto` 中止 |
| `protection.change` | action | `page_id`、`actor`、`action`、`level`、`expires_at`、`cascade`、`reason` | 无；抛出 `HookVeto` 中止 |
| `tag.apply` | action | `revision_id`、`tags`、`actor`、`reason` | 无 |
| `tag.remove` | action | `revision_id`、`tags`、`actor`、`reason` | 无 |
| `email.send` | filter | `value`、`actor`、`kind` | 信封映射；抛出 `HookVeto` 阻止 |
| `rollback.perform` | action | `page_id`、`actor`、`target_user`、`revision_id`、`reverted_revision_ids`、`summary` | 无 |
| `parser.before_parse` | filter | `value`、`content_model`、`page`、`context_title`、`user` | 源字符串 |
| `renderer.before_render` | filter | `value`、`content_model`、`page`、`context_title`、`user` | 源字符串 |
| `extension.lookup` | first | `key`、`context` | 第一个非 `None` 值 |

`apps/core/services/hooks_helpers.py` 是这些载荷的规范发出器。

### 发出状态与否决语义（phase E2）

| 钩子 | 触发位置 | 载荷 | 否决 / 失败 |
| --- | --- | --- | --- |
| `revision.before_create` | `create_revision` 在页面锁和 `base_revid` 检查之后、写入任何行之前 | 草稿加 `page_id`、`actor`、`base_revid`、`content_model` | `HookVeto` → `HookVetoed`；不写入任何修订、槽位或标签行 |
| `revision.after_create` | `create_revision` 在槽位、页面指针、标签和投影之后 | 类型化槽位映射（`role` → 规范文本） | 抛出异常会回滚修订 |
| `page.delete` | `delete_page` 在释放投影和设置 `is_deleted` 之前 | 类型化载荷 | `HookVeto` → `HookVetoed` |
| `page.restore` | `restore_page` 在重建投影和清除 `is_deleted` 之前 | 类型化载荷 | `HookVeto` → `HookVetoed` |
| `block.create`、`block.lift` | `block_user`、`unblock_user`、`unblock_ip` 在行变更之前 | 类型化载荷 | `HookVeto` → `InvalidBlock` |
| `protection.change` | `protect_page` 对每个请求的操作在其变更之前各触发一次 | 类型化载荷 | `HookVeto` → `HookVetoed`；同一请求中较早的操作会回滚 |
| `tag.apply`、`tag.remove` | `apply_revision_tags` / `remove_revision_tags` 在行变更之后 | 新写入 / 实际移除的名称 | 抛出异常会中止调用方的事务 |
| `email.send` | `apps/user/services/email.py` 中的每条出站消息 | 含 `to`、`subject`、`body`、`from_email`、`reply_to`、`headers` 以及 `actor` 和 `kind` 的信封 | `HookVeto` → `EmailUnavailable`；空的 `to` 会抑制投递 |
| `rollback.perform` | `rollback_page` 在恢复修订持久化之后 | 类型化载荷 | 抛出异常会回滚 |
| `parser.before_parse`、`renderer.before_render` | 已声明；由 parser/render 工作流接线 | 源字符串 | `HookVeto` 会中止解析/渲染 |

`revision.before_create` 和 `email.send` 是这一组中的转换型 filter。`create_revision`
在草稿未改变时复用调用方的 `Content` 行，对变更后的槽位文本重新规范化，并对变更后
的 properties 对象运行 `validate_properties`，因此转换后的草稿仍会通过常规校验。
`email.send` 可以重写收件人、主题、正文、发送者、`reply_to` 和 headers（后两者会把
投递切换为 `EmailMessage`），用空收件人列表抑制消息，或否决它。

旧的事后生命周期 action（`page.created`、`page.deleted`、`page.protected`、
`user.blocked` 等）仍通过 `emit_operation` 触发，因此服务可能同时发出类型化的
before/after 契约和通用信封。

## 注册规则

- 注册名在规格内稳定且唯一。替换相同的 callable、插件、优先级和 kind 是幂等的，
  并保持其在同优先级中的位置；用不同 callable、插件或优先级替换会记录 `duplicate`
  诊断。
- 注册时校验可调用对象签名与规格的 `parameters`。filter 必须按位置接受第一个参数
  （或声明 `*args`），并按关键字接受其余每个参数；action 或 first-result 处理程序
  必须按关键字接受每个参数。`**kwargs` 接受未知关键字，但不会使仅限位置参数可以
  按名称调用。
- 注册可以声明 `kind`；与 spec 不一致的声明会被拒绝。
- 未知规格名抛出 `UnknownHookError`。
- 失败的注册以及标记为 `requires_provider` 但没有监听器的契约会作为
  `HookDiagnostic` 条目出现，`manage.py plugins --check` 会以非零退出状态报告它们。
- 注册表是进程内的，在启动时填充，不持久化，也不在 worker 之间共享。

## 插件清单

插件实现清单形状：

```python
class Plugin:
    name: str
    version: str
    description: str
    requires: tuple[str, ...]
    def setup(self, api: PluginAPI) -> None: ...
```

`PluginAPI.register(spec, callback, name=None, priority=0, kind=None)` 是唯一必需的
注册接口；`PluginAPI.implementing(obj)` 注册带 `@hookimpl` 的方法（方法也可声明
`kind`）。`requires` 是插件名列表，setup 按拓扑序执行。

## 加载路径

1. Django `AppConfig.ready()` 直接调用 API。
2. `DJANKI_PLUGINS` 列出 `module:PluginClass` 或 `module:setup`。
3. 已安装包发布 `djanki.plugins` entry point 组。

`DJANKI_PLUGIN_DISABLED` 按清单名跳过，`DJANKI_PLUGIN_ENTRY_POINTS` 开关发现，
`DJANKI_PLUGIN_STRICT`（默认开启）使导入、排序或 setup 失败成为致命错误。

## 兼容性

`apps.core.hooks.register_hook`、`dispatch_hook`、`registered_hooks`、
`unregister_hook` 与 `emit_operation` 是版本 1 兼容 API。它们以 `legacy` 插件标签和
默认优先级委托给同一注册表。v1.1 只添加 spec、字段和诊断；现有 v1 注册与发出不变。

## 一致性

`apps/extension/tests.py` 覆盖：

- 优先级顺序、替换位置与 `@hookimpl` 注册；
- 依赖顺序、缺失依赖与严格 setup 失败；
- 签名校验与隔离失败；
- filter 的 `None` 语义、搜索查询改写与 HTML 后处理；
- entry point 发现、`plugins` 命令与 JSON 诊断。

`apps/extension/test_hooks_completion.py` 覆盖：

- v1.1 契约表（kind、参数、返回类型）；
- `--hooks` 与 `--json` 中的参数/返回文档；
- 未知名称、错误签名、错误 kind、重复身份和 `requires_provider` 诊断及
  `--check` 退出码；
- 两种错误策略下的 filter 和 first-result 返回类型强制；
- 参考插件的 filter/action 顺序、first-result 短路和 `HookVeto` 中止路径；
- 旧 `register_hook`/`dispatch_hook` 委托。

`apps/extension/test_hooks_service_boundaries.py` 覆盖通过服务进行的 phase E2
接线：参考插件观察每个类型化载荷；修订草稿转换会持久化；修订、页面删除、页面恢复
和保护否决会回滚；标签钩子只在真实写入时触发；每种邮件 `kind` 都会经过信封过滤
器；优先级穿线和传播式错误策略仍然成立。

生成的界面消息注册表由 `apps/interface/tests/test_messages.py` 与
`extract_interface_messages --check` 单独检查。
