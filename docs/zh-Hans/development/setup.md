# 本地配置

## 要求

- Python >= 3.12（Django 6 要求如此）
- 用于依赖管理的 [uv](https://docs.astral.sh/uv/)
- PostgreSQL 仅用于生产环境或 PostgreSQL CI 任务；默认使用 SQLite

## 安装

```bash
git clone <repository>
cd djanki
uv sync --extra dev
```

如果所在环境使用带有未知证书的私有软件包镜像：

```bash
uv sync --extra dev --system-certs
```

## 设置模块

| 模块 | 用途 |
| --- | --- |
| `config.settings.dev` | `manage.py` 的默认设置；SQLite，`DEBUG=True` |
| `config.settings.test` | PostgreSQL CI 设置；无 SSL 重定向 |
| `config.settings.prod` | PostgreSQL，快速失败的环境变量，安全 Cookie/HTTPS |

`manage.py` 默认使用 `config.settings.dev`。pytest 也配置为使用它。

生产环境将静态资源收集到 `STATIC_ROOT`，从 `MEDIA_ROOT` 读取媒体文件，
并向标准输出每行输出一个 JSON 日志对象。配置反向代理时，只有在它移除客户端
提供的不可信副本后，才提供 `X-Forwarded-Proto`；生产环境使用该首部判断请求
是否安全。

## 环境变量

开发环境：

- `DJANGO_DB_PATH` — 可选的 SQLite 路径；适用于一次性测试数据库。

生产环境（`config.settings.prod`）：

- `DJANGO_SECRET_KEY` — 必需；缺失时启动失败
- `DJANGO_ALLOWED_HOSTS` — 必需，以逗号分隔的主机名，如 `wiki.example.org`，
  不含协议和端口；列表为空时启动失败。
- 默认禁用发信。设置 `DJANKI_EMAIL_HOST` 启用 SMTP，或用 `DJANKI_EMAIL_BACKEND`
  显式指定其他后端。生产环境不要用控制台后端，它会把确认和重置链接写入日志。
- `DB_NAME`、`DB_USER`、`DB_PASSWORD` — 必需
- `DB_HOST`（默认 `127.0.0.1`）、`DB_PORT`（默认 `5432`）
- `CSRF_TRUSTED_ORIGINS` — 以逗号分隔的 HTTPS 源，供会话认证的
  admin/API 请求信任

PostgreSQL CI（`config.settings.test`）：相同的 `DB_*` 变量；默认值为
`djanki/djanki/djanki`，位于 `127.0.0.1:5432`。

### 密钥轮换

将 `DJANGO_SECRET_KEY` 保存在部署密钥管理器中；绝不要提交它或将其写入日志。
更改它会使现有的 Django 会话和签名值失效，因此需在每个应用实例上协调新值，
并预期用户需要重新登录。轮换时先暂存新密钥，在部署环境中验证它，然后一起更新
所有生产实例并重启；旧密钥只保留在密钥管理器的受保护回滚历史中。基于数据库的
DRF API 令牌与 Django 的签名密钥相互独立。

## 数据库

项目有意重置了核心迁移，且尚无生产数据。重置之前创建的数据库是不兼容的。

```bash
# Fresh development database
rm -f db.sqlite3
uv run python manage.py migrate
uv run python manage.py seed_groups   # idempotent, usually unnecessary after migrate
```

实验时使用临时路径：

```bash
rm -f /tmp/djanki-dev.sqlite3
DJANGO_DB_PATH=/tmp/djanki-dev.sqlite3 uv run python manage.py migrate
```

不要使用 `migrate --fake` 来桥接旧模式。

## 运行

```bash
uv run python manage.py runserver
```

常用 URL：

- `/admin/` — Django admin（先创建超级用户）
- `/api/v1/` — REST API
- `/api/schema/` — OpenAPI 文档
- `/api/docs/` — Swagger UI

创建超级用户：

```bash
uv run python manage.py createsuperuser
```

## 日常命令

```bash
uv run python manage.py check
uv run python manage.py makemigrations --check --dry-run
uv run pytest -q
uv run ruff check .
uv run black --check .
uv run mypy apps config
```

## 故障排查

- **`uv sync` 期间出现 `UnknownIssuer`** — 镜像证书不被 uv 内置的根证书信任。
  在本地使用 `--system-certs`；CI 使用公共证书。
- **`ValueError: Dependency on app with no migrations`** — 为该应用运行
  `makemigrations`，或检查 `apps.<name>.models` 是否从 `models/__init__.py` 导入。
- **用户组权限为零** — 用户组种子数据在 `post_migrate` 中运行。运行
  `uv run python manage.py seed_groups` 并重新检查。
