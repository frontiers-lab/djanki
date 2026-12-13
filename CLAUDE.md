# CLAUDE.md

Djanki：MediaWiki 的 Django 重写（Python ≥3.12、Django ≥6.0.3、GPL-3.0）。原生 Markdown 内容模型 + wikitext 兼容、user/权限、REST API、MediaWiki 兼容适配器、服务端 UI、revision 同步搜索、文件、操作日志、接口消息、插件、模板/Lua，以及 Rust parse/render/search 服务均已实现。文档入口 `docs/index.md`；未来目标见 `docs/todo.md`。

## 命令

```bash
uv sync --extra dev                 # 运行时 + dev 依赖（含 lupa）
uv sync --extra lua                 # 只要 Lua 运行时

uv run python manage.py runserver   # 默认 config.settings.dev
uv run python manage.py migrate
uv run python manage.py makemigrations
uv run python manage.py seed_groups            # 幂等组/权限播种
uv run python manage.py seed_change_tags       # 幂等内置变更标签播种
uv run python manage.py rebuild_title_bindings --check
uv run python manage.py rebuild_category_bindings --check
uv run python manage.py rebuild_link_bindings --check
uv run python manage.py rebuild_file_usage --check
uv run python manage.py rebuild_interface_messages --check
uv run python manage.py extract_interface_messages --check   # {% ui %} key 注册表
uv run python manage.py plugins [--hooks] [--json] [--check]
uv run python manage.py relay_outbox           # 投递待发 outbox 事件
uv run python manage.py notify_protection_expiry [--days N]  # 保护到期提醒邮件
uv run python manage.py notify_watchlist [--limit N]         # 监视页面变更邮件
uv run python manage.py push_search_index      # 重置并推送 Rust 搜索索引
uv run python manage.py run_jobs [--limit N] [--once]   # 消费后台作业队列
uv run python manage.py purge_checkuser [--days N]      # 清理 CheckUser 审计记录

cargo test --manifest-path services/parser/Cargo.toml   # Rust parse-v1/render-v1
cargo test --manifest-path services/search/Cargo.toml   # Rust search-v1
cargo run --release --manifest-path services/parser/Cargo.toml
cargo run --release --manifest-path services/search/Cargo.toml

uv run pytest
uv run pytest apps/core/tests -q
uv run pytest apps/core/tests/test_pages.py -q
uv run pytest apps/core/tests/test_pages.py::test_create_page_creates_two_slots_and_primary_binding -q
uv run pytest -k "title" -q

uv run ruff check .                 # lint（line-length 100）
uv run black .                      # format（line-length 100）
uv run mypy apps config             # 类型检查
uv run pre-commit run --all-files
```

新库验证（用临时路径，别碰开发库）：

```bash
rm -f /tmp/djanki-fresh.sqlite3
DJANGO_DB_PATH=/tmp/djanki-fresh.sqlite3 uv run python manage.py migrate --noinput
DJANGO_DB_PATH=/tmp/djanki-fresh.sqlite3 uv run python manage.py shell -c \
  "from django.contrib.auth.models import Group; print({g.name: g.permissions.count() for g in Group.objects.all()})"
```

期望组权限数：`user: 4`、`autoconfirmed: 6`、`sysop: 15`、`interface-admin: 5`、`bot: 5`、`suppress: 3`、`bureaucrat: 2`。

## 设置

- `config/settings/base.py`：SQLite（`DJANGO_DB_PATH` 可覆盖）、`AUTH_USER_MODEL='user.WikiUser'`、`DEFAULT_AUTO_FIELD`、DRF + drf-spectacular。
- `dev.py`：`DEBUG=True`；`manage.py` 与 pytest 默认加载。
- `test.py`：CI 的 PostgreSQL（`DB_*` 环境变量，无 SSL redirect）。
- `prod.py`：PostgreSQL；必需 `DJANGO_SECRET_KEY`、`DB_NAME`、`DB_USER`、`DB_PASSWORD`，可选 `DB_HOST`/`DB_PORT`；用 `os.environ[...]` 快速失败，强制 HTTPS/安全 cookie、`X_FRAME_OPTIONS="DENY"`。
- 临时用别的 settings：`DJANGO_SETTINGS_MODULE=config.settings.prod ...`。
- 模板渲染预算：`DJANKI_TEMPLATE_CPU_SECONDS`（默认 2.0；<=0 关闭墙钟上限）。
- 中文字词转换：`common/zh_variant.py` 归一化全部 `zh-*` 代码并转换显示文本；区域代码映射到 `locale/zh_Hans`/`zh_Hant`。绝不转换存储内容、API 源字段或链接目标。
- 保护到期提醒：`DJANKI_PROTECTION_EXPIRY_WARNING_DAYS`（默认 7）。
- 防滥用：`DJANKI_CAPTCHA`（`off` 默认 / `simple` 算术验证）；`DJANKI_TITLE_BLACKLIST`、`DJANKI_USERNAME_BLACKLIST`、`DJANKI_SPAM_BLACKLIST` 为换行分隔、大小写不敏感的正则，空默认不生效。
- 跨 wiki 与监视过期：`InterwikiPrefix`（`$1` URL 模板，渲染期解析）；`Watch.expires_at` 为空表示永不过期，所有读路径过滤已过期监视。
- 资源与限流：`DJANKI_RATE_LIMITS`（JSON/分号规则）；`DJANKI_AUTOBLOCK_LOOKBACK_HOURS`、`DJANKI_AUTOBLOCK_MAX_IPS`；`DJANKI_RC_MAX_AGE_DAYS`；`DJANKI_SEARCH_SUGGEST_SCAN_LIMIT`；`DJANKI_CHECKUSER_RETENTION_DAYS`。
- 内容模型：主槽支持 markdown/wikitext/text/json/css/js；创建 css/js/json 需 `core.edit_content_model`（interface-admin）。后台作业、通知（Echo）、CheckUser、AbuseFilter、Gadgets、可编辑 Sidebar 分别见 ADR 0060/0065/0063/0062/0075/0076。

## 必须遵守的约定

- **架构文档是强制项**：任何代码都要在 `docs/` 对应文件记录（架构 `docs/arch/`、按 app `docs/apps/<app>/index.md`、路由 `docs/routes/index.md`），每个函数都要 docstring。重大架构变更写 `docs/arch/decisions/` 的 ADR。
- `docs/arch/apps.md` 是 app 职责权威表，保持更新；`README.md` 只指向 `docs/`。
- 格式化/lint：ruff + black，line-length 100；迁移也格式化。
- **类型安全强制**：`mypy apps config` 必须过（django-stubs + DRF stubs）。公共 service 要注解；可空指针先用局部变量收窄；`# type: ignore[code]` 必须带理由。见 `docs/development/type-safety.md`。
- CI（`.github/workflows/ci.yml`）跑 ruff、black、Django checks、迁移漂移、mypy、pytest（pytest-cov 85%，SQLite 3.12/3.13 + PostgreSQL job）。
- 测试工厂在 `tests/factories.py`（`make_user`/`make_page`/`make_revision`）；查询数预算在 `tests/test_performance.py`，只能有意重校准，不得用来压 N+1。
- 时区 `Asia/Shanghai`、`USE_TZ=True`；注释/verbose name 中英混用。

## 核心写路径与不变量

- 所有写入走 `apps/core/services/` 且包在 `transaction.atomic()`；signal 不写领域状态。
- 编辑 = 一个完整页面快照：`Content`（不可变，`(content_model, sha1)` 唯一）+ `Revision`（`id` 是 MediaWiki revid，`page_rev_number` 是页内序号，`slug` 为 `p{page_id}-r{number}`）+ 每 revision 恰好一个 `main` 与一个 `properties` slot（service 强制）。
- `Page` 没有 `current_title`/`current_property_revision`/protection JSON；标题在 `properties` slot，由 `TitleBinding` 投影；分类由 `property.CategoryBinding` 投影。投影保留发布历史，行不删，active = `released_at IS NULL`。标题读路径：title → normalized key → active `TitleBinding` → page → redirect/alias。
- 编辑、移动、删除、恢复、保护变更都要求 `base_revid`；不匹配抛 `EditConflict` 并回滚。未变 slot 复用现有 `Content`，属性编辑不复制正文。
- 普通编辑不得抢占 active 标题；重命名/交换用 `move_page`。标题规范化在 `apps/core/titles.py`：NFC、下划线/空格折叠、空白压缩、首字母大小写、`casefold()` 唯一 key、255 字符/字节上限。
- `PageProtection` 每个 `(page, action)` 一行，`expires_at=None` 表示永久；`ProtectionLog` append-only。`protect_page()` 校验 action/level、要求 `core.protect_page`、检查 `base_revid`、原子更新并写日志。
- `user.Block` 是 append-only 历史（target/issuer/reason/start/expiry/解除字段/autoblock/no-create）；`Block.active_for(user)` 推导当前状态。`block_user()`/`unblock_user()` 要求 `user.block_user`/`user.unblock_user`，自封、已删除用户、过去 expiry 抛 `InvalidBlock`。API：`POST /api/v1/users/{id}/block`、`/unblock`、`GET /api/v1/users/{id}/blocks/`。
- 权限挂在被治理模型上（`core.Page`: edit_page/move_page/protect_page/suppress_page/patrol_revision/autopatrol_revision；`file.File`: upload_file/move_file；`user.WikiUser`: block_user/unblock_user/change_user_rights/send_email/bot）。组由 `apps/user/groups.py` 在 `post_migrate` + `seed_groups` 播种；**绝不在 migration 里 seed groups**。
- 对象级检查在 `apps/core/permissions.py`（`can()`/`require()`），综合全局权限、账号状态、block、页面保护、`SiteConfig.anonymous_read`。Service 调 `require()`，DRF 权限类调 `can()` 做早拒。`MediaWiki` 命名空间的所有修改还需 `core.edit_interface`；`create_page` 在行存在前就检查。
- REST API 在 `/api/v1/`，schema `/api/schema/`，docs `/api/docs/`；会话 + 一次性 token（`Authorization: Token`），token 有过期/最后使用/轮换/撤销（`/api/v1/tokens/`），匿名读受 `SiteConfig.anonymous_read` 控制。错误封装 `{"error":{"code","message","details"}}`；变更必须带 `base_revid`，冲突返回 `409`。
- 接口消息用 `{% ui "key" %}`；key 默认就是英文源串，`MediaWiki:<key>` 覆盖站点默认、`MediaWiki:<key>/<lang>` 覆盖单语言。`rebuild_interface_messages --check` 与 `extract_interface_messages --check` 必须保持同步。
- 插件：`common/hooks.py` 声明 action/filter/first 契约；`apps.extension.plugins` 提供入口发现与 `DJANKI_PLUGINS`/`DJANKI_PLUGIN_DISABLED`/`DJANKI_PLUGIN_ENTRY_POINTS`/`DJANKI_PLUGIN_STRICT`。插件是进程内受信代码，无沙箱、无运行时安装。
- 组件边界：解析与搜索是 Rust-first 服务，通过版本化契约通信；Django 用 `DJANKI_PARSER_SERVICE_URL` 切到 Rust parser。

## 非显然的坑

- **Session 是投影，不只是存储**：`UserSession` 按设备投影；`SessionSecurityMiddleware` 管空闲/绝对寿命、接管旧 session，`revoke_*` 删 Django session 行。私有 `AuthEvent` 驱动限流与偏好活动列表，绝不经 `/api/v1/operations/` 暴露。API token 是 `user.ApiToken`，不是 `rest_framework.authtoken`；升级库可能残留 legacy 表，验证迁移后可手动 drop。见 ADR 0024。
- **迁移已重置**：旧 `core` 与 user group-seeding 迁移已删除重建。本地旧 `db.sqlite3` 不兼容，删掉重跑 `migrate`；**不要 `--fake`**。
- `db.sqlite3` 已 gitignore；`DJANGO_DB_PATH` 供测试/CI 指向临时 SQLite。
- SQLite 的 `select_for_update()` 是 no-op；唯一约束是正确性兜底，PostgreSQL CI job 才验证真实行锁。
- 内容存 canonical text，不是 `JSONField`。不要依赖 ORM JSON key 查询，用投影（`TitleBinding`/`CategoryBinding`）。
- Lua 模板 `{{#invoke:Module|fn}}` 依赖可选 extra `lupa`（ADR 0025）；未安装时模块渲染空文本，且 `manage.py check` 告警。
- 改标题历史后跑 `rebuild_link_bindings --check`（`LinkBinding`/`ExternalLinkBinding` 在 revision 事务内写，按 active `TitleBinding` 解析）。
- `/special/` 套件是声明式目录（`apps/special/services/catalog/`），用 `visible_pages` 过滤 + 可选 `required_action` 权限。
- Autoblock 已实现；soft edit-only IP blocks 仍是后续项（ADR 0012）。`/special/` block 列表要求 `user.block_user`。
- 历史缺陷与后续项见 `docs/todo.md`；开发指南在 `docs/development/`。
