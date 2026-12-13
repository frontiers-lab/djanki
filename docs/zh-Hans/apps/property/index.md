# Property 应用

property 应用负责分类投影。标题存放在 core 的 `properties` 槽位中，由 `core.TitleBinding` 投影；分类遵循相同模式。

## 事实来源

`properties.categories` 接受字符串分类标题，或带可选排序键的对象，另有可选的页面级
`default_sort_key`：

```json
{
  "schema": 1,
  "titles": {"primary": "Main Page", "aliases": []},
  "categories": [
    "Category:Stubs",
    {"title": "Category:People", "sort_key": "Main, Page"}
  ],
  "default_sort_key": "Main Page"
}
```

标题可以带或不带 `Category:` 前缀书写。规范化使用命名空间 14 的 core 标题规范化器，因此
下划线、空白、Unicode 和大小写行为与页面标题一致。其他命名空间中的分类会被拒绝。字符串
条目等价于 `sort_key` 为空的对象。

**有效排序键**依次取：显式 `sort_key` → `default_sort_key` → 成员页面的主标题。同步时
写入绑定，使分类列表可以在 SQL 中排序；MediaWiki `prop=categories` 以 `sortkey` 返回它。

## 追踪分类

`properties.tracking_categories` 是服务端管理的列表，由模板展开富化器在修订创建
之前写入。其规范值为 `Pages with script errors` 与 `Pages with template loops`
（`apps/property/constants.py`）。客户端提供的 properties 会被
`validate_properties` 剥离该键，因此编辑者无法伪造或移除它；main 文本编辑会
重新计算它，仅 properties 编辑会保留它。`sync_category_bindings` 将这些标题与
`properties.categories` 合并，并记录 `CategoryBinding.is_tracking`。

服务端管理的追踪分类会标记 `is_tracking`，并从普通页面页脚、REST 页面载荷和
MediaWiki `prop=categories` 输出中隐藏。`apps/property/constants.py` 中的内置规范
化集合会隐藏这些标题，与是否存在 `Category:` 页面或其中是否包含 `__HIDDENCAT__`
无关。隐藏内容审核者默认看到它们；其他调用者可通过 `clshow=hidden` 请求它们，行
携带 `"hidden": ""` 标记。

## `CategoryBinding`

- `page` 外键，`namespace`（默认 14），`display_title`，`normalized_title`
- `sort_key`（有效排序键；早于排序键功能的旧行为空，重建后刷新）
- `is_tracking`（服务端管理的追踪成员关系为 true）
- `created_revision`，`released_revision`，`created_at`，`released_at`
- 对活跃行 `(page, namespace, normalized_title)` 的部分唯一约束
- `(namespace, normalized_title, released_at)` 和 `(page, released_at)` 上的索引

行永远不会被物理删除。移除分类会释放其绑定；先前的页面关联仍可查询。多个页面可以属于同一分类，因此唯一性是按页面/分类的，而不是全局的。

## 服务与选择器

- `sync_category_bindings(page, revision, properties)` —— 在启动时注册到 core 投影注册表（`apps.core.projections`），因此每个修订都会同步分类，而无需 `core` 导入此应用。参见 [ADR 0011](../../arch/decisions/0011-projection-registry-and-parser-boundary.md)。
- 移动或交换分类页面标题会通过分类重命名处理器修订成员属性；分类绑定释放历史会与这些修订保持一致。整个操作与分类页面移动一起原子完成。
- `rebuild_category_bindings(check_only=False)` —— 从每个活跃页面的当前修订进行核对，
  包括 `is_tracking` 和追踪成员关系漂移。在追踪支持之前写入的页面会在下一次 main
  文本编辑时获得该键。
- `selectors.category_members(normalized_title, namespace=14, include_deleted_pages=False)` —— 分类的活跃成员，按有效排序键再按页面 id 排序；成员页面标题通过预取解析（每次列表查询 O(1) 次查询）。旧行的空排序键在 SQL 中回退到成员的活跃主标题。
- `selectors.category_binding_history(normalized_title, namespace=14)` —— 完整的绑定区间，最新在前。
- `selectors.hidden_category_keys(keys)` —— 批量检测分类页当前主槽中的 `__HIDDENCAT__`（无论分类数量都只需两次查询）。

## 隐藏分类

分类页当前主槽包含 `__HIDDENCAT__` 时，该分类为隐藏分类：成员页面的分类栏不显示它，
分类页显示提示，属性编辑器仍列出该行，API 仍返回数据。

管理命令：

```bash
uv run python manage.py rebuild_category_bindings --check
uv run python manage.py rebuild_category_bindings
```

软删除页面会释放其分类绑定；恢复会重新同步它们。

## 已移除的遗留模型

旧的 `Category` 和 `CategoryLog` 表（原始整数 ID，无外键）已被移除，其迁移也已重置。不要重新引入第二个分类事实来源。

## 测试

```bash
uv run pytest apps/property/tests -q
```
