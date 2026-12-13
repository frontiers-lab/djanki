# ADR 0012：IP 与网段封禁

状态：已接受（2026-11-29）

## 背景

`Block` 之前只以 `WikiUser` 行为目标。匿名破坏者无法
通过用户封禁受到制裁，而共享地址滥用（学校、NAT、代理）需要
网段封禁——P1 待办列表上剩下的第一项。匿名
请求的执法也存在缺口：`apps.core.permissions` 只评估以用户为目标的封禁，
因此被封禁用户通过新 IP 的流量模式在匿名
读取路径上未受检查。

## 决策

- **一个 `Block` 模型，三种目标类型。** `target`（用户外键，现在可为空）、
  `target_ip`（`GenericIPAddressField`）和 `target_range`（规范化 CIDR 文本），
  并通过数据库 `CheckConstraint` 强制恰好有一个非空目标。历史、
  过期、解除字段和 `no_create` 语义对所有类型都保持不变。
- **网段边界。** IPv4 网段必须为 `/16` 或更窄，IPv6 为 `/64` 或更窄
  （MediaWiki 兼容）。存储的值通过
  `Block.normalize_range()`（`ipaddress.ip_network(strict=False)`）规范化。
- **匹配在 Python 侧进行。** CIDR 包含关系无法在 SQLite 与
  PostgreSQL 之间移植，因此 `Block.active_blocks_for_ip(ip)` 获取带索引的候选项
  （精确 IP + 非空网段）并用 `ipaddress` 测试包含关系。候选项
  查询带索引；Python 遍历为 O(候选封禁数)。
- **通过中间件执法。** `apps.user.middleware.BlockedIpMiddleware` 用标准错误信封
  （`403 ip_blocked`）拒绝来自被封禁 IP/网段的未认证请求。它识别尚无法解析的
  凭据——`Authorization` 头（令牌认证在 DRF 内部解析）以及会话认证 ID——并
  放行它们；以用户为目标的检查继续管理已认证流量。
- **写入服务。** `block_ip(ip=…|range=…)` 和 `unblock_ip(...)` 加入
  `block_user`/`unblock_user`，全部委托给共享的 `_place_block`。API：
  `POST /api/v1/blocks/`（多态目标）、`POST /api/v1/blocks/lift`、
  `GET /api/v1/blocks/ip/?ip=…`；按用户的端点保留以保持兼容性。

## 后果

- 匿名滥用现在可以在没有账户的情况下受到制裁；一旦注册功能存在，`no_create` 也适用于
  从被封禁地址创建账户。
- 中间件在设计上是粗粒度的：硬封禁也会阻止匿名读取。软性（仅编辑）IP 封禁已实现：
  `soft=True` 行允许安全读取，并对匿名和已认证客户端拒绝不安全方法。
- `WikiUser.is_currently_blocked` 仍然只反映用户封禁——IP 封禁不会
  归属到账户；派生的自动封禁仅在显式
  `autoblock=True` 时放置。
- SQLite 测试执行与 PostgreSQL 相同的 Python 包含路径，因此行为
  在各 CI 任务间完全一致。

## 被否决的方案

- **单独的 `IpBlock` 模型**：重复过期/解除/历史逻辑，并在每个查询点
  强制联合。
- **数据库 CIDR 匹配**（PostgreSQL `<<`）：破坏 SQLite 对等性，且仓库
  规则是跨后端确定性采用 Python 侧规范化。
- **用 DRF 权限类代替中间件**：会遗漏非 DRF 表面（admin、未来的 webui），
  并且无法在视图分发之前触发。

## 后续工作

- 自动封禁触发器（已实现）：当用户封禁带有 `autoblock=True` 时，会捕获
  最后使用的 IP，并放置一个派生封禁，且随其来源一并解除。
- 软性（仅编辑）封禁（已实现）：`block_ip(soft=True)` 写入该标志，且
  `BlockedIpMiddleware` 区分安全读取与不安全方法。
- `noemail`、`allow_usertalk`、`hide_user`、按封禁 ID 解除以及类型化
  `block.create`/`block.lift` 钩子由 [ADR 0029](0029-block-parity.md) 覆盖。
