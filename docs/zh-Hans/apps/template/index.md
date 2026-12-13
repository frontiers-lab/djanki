# Template 应用

`apps.template.services.transclusion.expand_templates()` 为浏览器页面渲染器提供有界的
模板嵌入。模板名称在命名空间 10 中解析；支持位置/命名参数以及
`{{{name|default}}}` 参数，默认值可以引用其它参数（`{{{1|{{{2|fallback}}}}}}`）。

展开有深度限制、避免循环，并省略无法解析或不可读的模板。展开前会移除 HTML 注释；
被嵌入的模板正文遵循 `<noinclude>`、`<includeonly>` 与 `<onlyinclude>`：存在
onlyinclude 块时只嵌入这些块的内容。源修订永远不会被修改。

## Lua 模块

`Module:`（828）与 `Module talk:`（829）是内置命名空间。模块页在主槽保存 Lua 源码，
通过以下语法调用：

```wikitext
{{#invoke:Module name|function|positional|name=value}}
```

`apps.template.services.lua.LuaModuleRuntime` 通过可选的 `lupa` 依赖（`uv sync --extra
lua`）嵌入 Lua。一次页面展开中的所有模块共用一个运行时。模块可用的 Scribunto 子集：

- `frame.args`（位置参数同时支持 `frame.args[1]` 与 `frame.args["1"]`；缺失键返回 `""`）
- `frame:getParent()`、`frame:getTitle()`
- `frame:expandTemplate{title=..., args={...}}`
- `frame:callParserFunction{name=..., args={...}}` 与
  `frame:callParserFunction(name, {args...})`
- `mw.text`（`trim`、`lower`、`upper`、`len`、`sub`、`ucfirst`、`lcfirst`、`split`）
- `mw.ustring`（`len`、`sub`、`lower`、`upper`，按 Unicode 语义）
- `mw.title.new`，含 `text`、`prefixedText`、`fullText`、`namespace`、`nsText`、
  `exists`、`id`、`isRedirect`、`getContent()`
- `mw.site.siteName`、`mw.site.stats`（`pages`、`articles`、`edits`、`files`、
  `users`）、`mw.log` 与 `mw.logObject`
- `mw.language`：`getContentLanguage()`、`new(code)`/`getLanguage(code)`、
  `isRTL(code)`、`getDir(code)`、`formatNum(value, nocommafy)`、
  `plural(n, ...)` 以及 `ucfirst`/`lcfirst`。语言对象以方法形式暴露相同操作。
  内容语言为 `settings.LANGUAGE_CODE`；英语使用 `n == 1` 表示第一种复数形式，
  `zh` 系语言对任何计数都使用第一种形式。`formatNum` 只格式化有限的 Lua 数字；
  字符串及其他值原样返回，超出指数、整数大小或输出长度上限的值回退为纯字符串
  形式。

模块返回值会作为 wikitext 再次解析，因此模块可以返回模板调用。

沙箱移除 `io`、`os`、`package`、`debug`、`require`、`dofile`、`loadfile`、`load`、
`loadstring`、`collectgarbage`、`coroutine` 与 `arg`，内存上限 64 MiB，并在五百万条指令后中止
模块。任何 Lua/Python 错误都会记录日志并渲染为空文本。未安装 `lupa` 时 `#invoke`
同样渲染为空，`manage.py check` 报告 `template.W001`；安装该 extra 即可启用。

模块是受信代码：沙箱用于约束 bug 而非恶意编辑者，因此只应把 Module 命名空间的编辑权
授予可信用户。

### 渲染预算

每次页面展开还有一个墙钟截止时间，由模板嵌入、解析器函数和 Lua 模块调用共享。
UTF-8 设置 `DJANKI_TEMPLATE_CPU_SECONDS`（默认 `2.0`；`0` 或更小禁用墙钟上限）
从环境读取。Lua 调试钩子每 1000 条指令调用一次 Python 回调；该回调持有指令计数
与截止时间并抛出专用异常，因此模块重写 `error` 或截止标志无法取消防护。`error`、
`select`、`table.unpack`、`pcall` 与 `xpcall` 在任何模块运行前被捕获为局部变量，
`pcall`/`xpcall` 包装器在捕获到中止后重新抛出，因此即使模块在自己的 `pcall`
循环中，`while true do end` 也无法让请求一直挂起。超过墙钟或指令预算会记录一条
警告，将整个展开渲染为空文本，并用 `Pages with script errors` 标记页面。

展开次数上限与大小上限是普通的大页面限制，而非错误：它们停止继续展开模板，保留已
累积的文本加上剩余的原始 wikitext，并且不添加追踪分类。

`mw.site.stats` 每次页面展开用仅聚合查询计算一次。当追踪在修订写入期间计算时，
计数是尽力而为的快照，包含该事务自己未提交的行；渲染路径会独立重新计算它们。

`mw.html` 被有意不暴露。渲染器会转义所有非生成的标记，而原始 HTML 通道需要
净化器、render-v2 契约和 Rust 对等；参见 ADR 0027。

### 追踪分类

`expand_templates_with_tracking()` 返回一个 `TemplateExpansion`，其中包含展开后的
文本以及展开所隐含的追踪分类。`expand_templates()` 是纯文本包装器。模板循环和
嵌套上限会添加 `Pages with template loops`；Lua 错误、缺失的 `lupa` 运行时和
CPU/指令中止会添加 `Pages with script errors`。展开次数与大小耗尽可能保留部分
输出且不添加分类。

template 应用注册一个 properties 富化器，因此这些键会在每个新修订创建之前写入
`properties.tracking_categories`。客户端输入无法设置该键，而 main 文本编辑会
重新计算它，因此不再报错的页面会在下一次修订时失去追踪分类。这些键作为
`CategoryBinding.is_tracking` 行合并到分类投影，并从普通分类页脚和
`prop=categories` 输出中隐藏；参见
[ADR 0027](../../arch/decisions/0027-scribunto-libraries-and-tracking-categories.md)。

参见 [ADR 0025](../../arch/decisions/0025-template-modules-and-category-sort-keys.md)。

## 模板绑定

`TemplateBinding` 是每个源页面所嵌入模板**与模块**页面的可重建投影。新修订在修订事务
中同步绑定，wikitext 使用 parse-v1 事实，Markdown 使用 markdown-parser 事实，并额外
扫描 `{{#invoke:...}}` 目标；删除源页面会移除其绑定，恢复则会重新同步。已注册的解析器
使用这些绑定，通过嵌套嵌入施加生效中的级联保护，最多追溯十个源页面跳。已删除/已隐藏
的源页面和已过期的保护不参与计算。使用以下命令重建或检查该投影：

```bash
uv run python manage.py rebuild_template_bindings
uv run python manage.py rebuild_template_bindings --check
```

核心拥有投影注册表和级联解析器注册表。template 应用在 `AppConfig.ready()` 中注册
二者，以避免 core 到 template 的导入依赖。

```bash
uv run pytest apps/template/tests.py apps/parser/tests.py -q
```

## 解析器函数与魔术字

`expand_templates` 会先求值常见解析器函数，再回退到页面嵌入：

- `#if`、`#ifeq`、`#switch`、`#expr`（数值运算）、`#ifexist`
- `#ifexpr`、`#iferror`、`#titleparts`、`#time`（常用单字母格式码）
- `DEFAULTSORT` 与 `DISPLAYTITLE` 展开为空文本；分类排序键来自 properties 槽
- 魔术字 `PAGENAME`、`FULLPAGENAME`、`NAMESPACE`、`BASEPAGENAME`、
  `SUBPAGENAME`、`SITENAME`、`NUMBEROFPAGES`、`NUMBEROFFILES`、`CURRENTYEAR`、
  `CURRENTMONTH`、`CURRENTMONTHNAME`、`CURRENTDAY`、`CURRENTTIME`，以及表示
  字面竖线的 `{{!}}`。

依赖页面的魔术字使用可选的 `context_title` 参数；Web UI 和 MediaWiki 的
`action=parse` 会传入页面标题。不支持的功能会展开为空字符串。
