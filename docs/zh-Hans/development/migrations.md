# 迁移

## 当前策略

项目处于发布前阶段，且没有生产数据。核心模式曾被重置一次，以移除旧的文本/属性
修订拆分和循环的 `Page` 外键。在宣布发布之前，进一步的破坏性更改可能会再次重置
迁移。

## 首个生产版本

首个版本受支持的起点是由当前迁移集创建的数据库。针对重置前模式创建的数据库没有
就地迁移路径：保留备份，使其保持隔离，如果必须保留其中内容，请使用单独审查过的
导入器。不要将旧迁移标记为已应用，也不要对旧模式运行当前迁移集。

对于由当前模式创建的数据库：

1. 备份数据库，并验证备份可以恢复到暂存实例。
2. 将发布代码部署到暂存环境，检查 `migrate --plan`，并针对生产数据库的副本应用迁移。
3. 使用 `rebuild_title_bindings --check` 和
   `rebuild_category_bindings --check` 检查标题和分类投影；运行 `seed_groups` 和发布冒烟测试。
4. 对于生产环境，进入维护模式，进行最终备份，部署相同代码，应用迁移，重建/检查投影，
   并在重新开放写入之前验证登录、页面读取、编辑和 API。
5. 如需回滚，请将数据库备份与先前的代码版本一起恢复。不要假设反向迁移可以恢复生产数据。

在发布定义经过测试的旧数据导入器之前，从重置前数据库迁移是一项数据恢复工程，
而不是常规的模式升级。

规则：

- 生成的迁移会被提交。
- 绝不要编辑已在共享环境中应用过的历史迁移，除非是添加数据迁移。
- 新升级使用 `0009_historical_link_backfill` 替代 `0009_backfill_link_bindings`，
  读取当时的表结构并使用本地解析器。已应用的迁移不会重新执行；请用
  `manage.py rebuild_link_bindings --check` 检查，如旧迁移漏填则执行
  `manage.py rebuild_link_bindings`。
- 不要使用 `migrate --fake` 来桥接不兼容的重置。
- 拥有旧 `db.sqlite3` 的本地开发者必须删除它并重新运行 `migrate`。

## 命令

```bash
uv run python manage.py makemigrations
uv run python manage.py makemigrations --check --dry-run
uv run python manage.py migrate
uv run python manage.py migrate --plan
```

CI 运行 `makemigrations --check --dry-run`，因此未生成的模型变更会导致构建失败。

## 数据迁移

仅将数据迁移用于必须在 migrate 期间运行的确定性种子数据：

- `core/0002_seed_site_config.py` 创建 `SiteConfig` 单例。

**不要**在迁移中播种用户组或权限。`Permission` 行在 `post_migrate` 中创建；
在全新数据库上查询它们的迁移会看到空表。用户组由 `apps/user/groups.py` 通过
`post_migrate` 接收器和 `seed_groups` 命令播种。

## 添加模型或字段

1. 添加/更新模型和 `apps/<app>/models/__init__.py` 的导出。
2. 运行 `makemigrations <app>`。
3. 检查生成的迁移：依赖项（尤其是 `settings.AUTH_USER_MODEL`）、
   `on_delete`、约束和索引。
4. 在全新的临时数据库上运行 `migrate`，而不仅仅是开发数据库。
5. 运行 `pytest`；如果种子数据或单例数据发生变化，更新 `tests/test_fresh_migrate.py`。
6. 更新 `docs/apps/<app>/index.md` 中的应用文档，对于重大决策，添加 ADR。

## 迁移审查清单

- [ ] 没有循环的非空外键。
- [ ] `on_delete` 是有意为之的（历史记录使用 `PROTECT`，可选归属使用 `SET_NULL`，
      `CASCADE` 仅用于槽位等纯子项）。
- [ ] 约束强制重要不变量（活动标题/分类唯一，
      `(page, page_rev_number)` 唯一）。
- [ ] 索引覆盖文档中记录的查找路径。
- [ ] 迁移中没有用户组/权限播种。
- [ ] 全新数据库迁移和测试通过。
- [ ] 文档和类型检查已更新。
