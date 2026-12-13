# 公共工具

`common/` 存放不导入任何 `apps.*` 的跨包辅助工具：

- `hooks` —— 语言中立的类型化钩子注册表、契约（`HookSpec`、`HookKind`、
  `ErrorPolicy`、`HookVeto`）以及进程级 `hook_registry`。领域应用和插件通过
  `apps.extension` 注册实现；注册表本身不导入任何 Django 模型。
- `utils.actor_name` —— 用于修订和操作作者的显示名或 IP。
- `zh_variant` —— 中文变体规范化、`zhconv` 文本转换、MediaWiki `-{...}-`
  标记/规则处理，以及仅转换文本节点的 HTML 转换。它不导入 Django 模型；
  请求/目录辅助函数惰性读取 Django。
- `admin` —— 由各应用 admin 注册共享的只读 admin 基类。

领域特定的辅助工具留在其所属应用中：

- 标题规范化：`apps/core/titles.py`
- 权限：`apps/core/permissions.py`
- 读取选择器：`apps/core/selectors.py`
- 内容规范化：`apps/core/services/content.py`
- 钩子发出载荷：`apps/core/services/hooks_helpers.py`

`common/hooks.py` 是契约层，不是事件总线：钩子在调用者的事务中同步运行，跨进程
持久投递属于 outbox（`docs/contracts/events-v1.md`）。版本化契约为
`docs/contracts/hooks-v1.md`；插件宿主位于 `apps/extension`。

仓库根目录下的 `infrastructure/` 仍是一个空占位符，用于
部署和提取工作（例如 Go 读/网关层）。只有当辅助工具确实被多个应用共享且没有领域
依赖时，才将其移入 `common/`；只有当代码属于部署
而非领域时，才将其移入 `infrastructure/`。
