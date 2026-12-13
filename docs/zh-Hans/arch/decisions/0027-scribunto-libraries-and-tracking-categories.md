# 0027 — Scribunto 库、CPU 预算与追踪分类

- 状态：已接受
- 日期：2026-12-13

## 背景

ADR 0025 引入了 Lua 沙箱、`mw.text`、`mw.ustring`、`mw.title`、`mw.log`、部分
`mw.site`、解析器函数和分类排序键。它记录了三个缺口，这些缺口会让真实的
Scribunto 模块失败或让请求一直挂起：

- 没有墙钟预算。像 `while true do end` 这样的模块只有在执行五百万条指令后才会
  停止，这仍可能在一个请求上消耗数秒 CPU，而且桩 `mw.site.stats` 缺失。
- `mw.language` 缺失，因此模块无法通过真实模块使用的 API 格式化数字、选择复数
  形式、检查书写方向或对首字母做大小写折叠。
- 脚本失败和模板循环会被记录日志，但编辑者看不到。没有追踪分类，因此没人能
  找到需要修复的页面。

`mw.html` 也被要求。渲染器会转义所有非生成的标记，而 render-v1 没有原始 HTML
通道。添加它需要净化器、render-v2 契约以及匹配的 Rust 输出；那是一个独立项目，
而不是一个库子集。

## 决定

1. **墙钟预算。** `_ExpansionBudget` 在指令数、展开次数和大小上限之外携带绝对的
   `time.monotonic()` 截止时间。它在每个展开循环、模板嵌入、解析器函数和模块调用
   中检查。Lua 运行时接收同一个截止时间，调试钩子每 1000 条指令调用一次 Python。
   钩子虽是 Lua 闭包，但通过捕获的 upvalue 调用 Python 回调；指令计数与截止时间
   由该回调持有，并抛出专用异常，因此模块重写 `error` 或 Lua 可见的截止标志也无法
   禁用防护。`error`、`select`、`table.unpack`、`pcall` 与 `xpcall` 在任何模块运行
   前被捕获为局部变量，且 `pcall`/`xpcall` 包装器在 Python 报告中止后重新抛出，
   因此被捕获的钩子错误无法让模块继续循环。CPU 或指令中止会使整个展开失败关闭为
   空文本，并记录一条警告。预算由
   `DJANKI_TEMPLATE_CPU_SECONDS` 配置（默认 2 秒；`<= 0` 禁用墙钟上限，但指令
   上限仍然有效）。
2. **`mw.language` 子集。** `getContentLanguage()`、`new(code)`/`getLanguage(code)`、
   `isRTL(code)`、`getDir(code)`、`formatNum(value, nocommafy)`、`plural(n, ...)`
   以及 `ucfirst`/`lcfirst` 同时暴露在模块表和语言对象上（`:isRTL()`、
   `:formatNum()` 等）。内容语言来自 `settings.LANGUAGE_CODE`。表与对象由一个
   纯 Lua 前奏构建；Python 辅助函数实现 RTL 检测、逗号分组、大小写和复数规则。
   `formatNum` 只转换有限的 Lua 数字：字符串及其他值原样返回，超出十进制指数、
   整数大小或输出长度上限的值回退为纯字符串形式，因此巨大的数字字符串无法在不可
   中断的 Python 回调中触发无界的 `Decimal` → `int` → `str` 运算。英语使用
   `n == 1` → 第一种形式，否则第二种；`zh` 及其他单形式语言始终使用第一种形式。
3. **`mw.site.stats`。** 运行时接收一个请求/页面作用域的统计映射，包含 `pages`、
   `articles`（主命名空间、活跃、未隐藏、非重定向）、`edits`、`files` 和 `users`。
   预算在每次页面展开时用仅聚合查询计算一次，并为该页面上的每个模块缓存。当展开
   发生在写事务内（追踪在修订创建之前计算）时，计数包含该事务未提交的行，并且是
   尽力而为的快照，而不是一致性读视图。查询保持仅聚合，因此渲染永远不会物化页面
   行。
4. **`expand_templates_with_tracking()`。** 它返回 `TemplateExpansion`（`text`、
   `tracking_categories`）；`expand_templates()` 是现有渲染器使用的纯文本包装器。
   循环与嵌套上限标记 `Pages with template loops`；Lua 错误、缺失的 `lupa` 运行时
   以及 CPU/指令中止标记 `Pages with script errors`。分类保存在集合中，因此重复
   失败不会使它们重复。展开次数或大小上限耗尽属于合法的大页面而非错误：这些路径
   返回已累积的文本加上剩余的原始 wikitext，与大小上限的回退语义一致，不会清空
   页面，也不会添加追踪分类。
5. **服务端管理的属性。** 由 template 应用注册的修订时 properties 富化器会根据
   新的 main 文本重新计算 `properties.tracking_categories`，并在修订创建之前运行。
   客户端输入中的该键会被 `validate_properties` 剥离，因此编辑者无法伪造或移除它。
   main 文本编辑会重新计算该键，即使编辑者没有提交 properties 槽位；仅 properties
   编辑会保留当前键。因此，不再报错的页面会在下一次修订时失去其追踪分类。
6. **分类投影与隐藏集合。** `sync_category_bindings` 将
   `properties.tracking_categories` 与普通分类合并，并记录
   `CategoryBinding.is_tracking`；重建会比较并修复该标志。追踪分类是真实的成员
   关系，因此其分类页可以列出受影响的页面，但内置的规范化隐藏集合会将其从页面
   页脚和 MediaWiki `prop=categories` 中隐藏，对普通读者而言与分类页是否存在无关。
   隐藏内容审核者默认接收它们，其他调用者可通过 `clshow=hidden` 请求它们；行
   携带 `"hidden": ""`。
7. **`mw.html` 推迟。** 本决策不实现它。原始 HTML 通道需要净化器、新的渲染契约和
   Rust 对等；暴露未净化的模块输出会破坏当前渲染器所依赖的转义保证。

## 后果

- 失控 Lua 现在每次页面渲染都有有界的墙钟成本，而指令上限仍能捕获在截止时间内完成
  的紧循环。
- 针对常见 `mw.language` 和 `mw.site.stats` 表面编写的模块可以工作，但这仍是一个
  有文档记录的子集：没有完整 CLDR 复数规则、没有数字本地化、没有语言转换。
- 追踪分类让模板和模块失败可被发现，而无需更改主内容或要求编辑者手动添加分类。
- 追踪成员关系在修订保存时派生。在此决策之前写入的页面会在下一次 main 文本编辑时
  获得它；`rebuild_category_bindings` 只根据每个修订中已存储的 properties 核对
  绑定。
- 隐藏集合是内置的，而非由 wiki 页面驱动，因此追踪分类无法通过编辑其分类页来
  取消隐藏。
- `mw.html` 仍不可用；返回 HTML 形状 wikitext 的模块仍会得到转义输出。

## 被否决的方案

- **只提高指令上限。** 指令计数不是时间：慢操作或负载高的主机可能在达到计数前很久
  就超出请求预算。
- **从单独线程杀死运行时。** Lupa 不提供安全的跨线程中止，而 Python GIL 使计时器
  线程无法可靠中断正在运行的 Lua 状态。钩子回调是协作式的，但对有文档记录的沙箱
  有效。
- **只在 `CategoryBinding` 上存储追踪分类。** Properties 是分类成员关系的唯一写入
  来源（ADR 0010/0022）；直接写绑定会制造第二个事实来源并破坏重建。
- **像普通隐藏分类一样显示追踪分类。** `__HIDDENCAT__` 依赖分类页存在且可编辑。
  追踪分类必须在没有页面存在时也隐藏，且不能被编辑者禁用。
- **随附禁用转义的 `mw.html`。** 这会把每个 Module 编辑者变成 XSS 载体，并与
  render-v1 矛盾。
