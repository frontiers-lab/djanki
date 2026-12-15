# 测试

## 配置

`pyproject.toml` 配置 pytest-django：

- `DJANGO_SETTINGS_MODULE = "config.settings.dev"`（SQLite，`DEBUG=True`）
- `python_files = ["tests.py", "test_*.py"]`
- `testpaths = ["apps", "tests"]`
- `addopts = "-ra"`

测试模块位于各应用的包中：

```
apps/core/tests/
apps/user/tests/
apps/property/tests/
apps/api/tests/
tests/ test_fresh_migrate.py
conftest.py
```

## 命令

```bash
uv run pytest -q
uv run pytest apps/core/tests -q
uv run pytest apps/core/tests/test_pages.py -q
uv run pytest apps/core/tests/test_pages.py::test_create_page_creates_two_slots_and_primary_binding -q
uv run pytest -k "title" -q
```

当有可用数据库时，在本地运行 PostgreSQL 路径：

```bash
DB_NAME=djanki DB_USER=djanki DB_PASSWORD=djanki \
uv run pytest -q --ds=config.settings.test
```

## Fixtures

`conftest.py` 提供：

- `user` — 用于服务层测试的超级用户
- `page` — 通过 `create_page` 创建、带主标题的页面
- `api_client` — 已认证的 DRF `APIClient`

仅在 fixtures 跨应用共享时才添加它们。应用专属的辅助函数保留在该应用的
`tests/` 包中。

## 编写测试

优先使用公共服务层：

```python
from apps.core.services.pages import create_page, edit_page

page = create_page(title="Main Page", main_content="Hello", author=user)
revision = edit_page(
    page_id=page.pk,
    author=user,
    base_revid=page.current_revision_id,
    main="Hello again",
)
```

仅当测试模型约束、无效状态或通常由服务维护的投影时，才直接创建行。

断言不变量，而不仅仅是状态码：

- 每个修订都有 `main` 和 `properties` 槽位；
- 每个页面恰好有一个活动的 `TitleBinding` 主绑定；
- 被移除的标题/分类行是已释放的，而非已删除；
- 过期的 `base_revid` 会抛出 `EditConflict` 并保持页面不变；
- 被封禁的用户不能写入但可以读取；
- 已过期的保护不再生效。

对领域异常（`EditConflict`、`TitleConflict`、`PermissionDenied`、`InvalidBlock`）
使用 `pytest.raises`。API 测试应断言错误信封：

```python
assert response.status_code == 409
assert response.data["error"]["code"] == "edit_conflict"
```

## 全新数据库测试

`tests/test_fresh_migrate.py` 验证迁移创建 `SiteConfig` 单例，以及
`post_migrate` 为每个用户组播种配置的权限数量。当迁移或种子数据变更可能破坏
全新安装时，请在此处添加测试。

手动检查一次性数据库：

```bash
rm -f /tmp/djanki-fresh.sqlite3
DJANGO_DB_PATH=/tmp/djanki-fresh.sqlite3 uv run python manage.py migrate
DJANGO_DB_PATH=/tmp/djanki-fresh.sqlite3 uv run python manage.py shell -c \
  "from django.contrib.auth.models import Group; print({g.name: g.permissions.count() for g in Group.objects.all()})"
```

预期：`user: 5`、`autoconfirmed: 7`、`sysop: 18`、`interface-admin: 6`、`bot: 5`、
`suppress: 3`、`bureaucrat: 3`。

## 性能检查

历史和绑定端点均已分页。添加列表端点时，使用带有 `select_related` /
`prefetch_related` 的 selectors，并考虑使用 `django_assert_num_queries`
以防止 N+1 回归。
