# Wikitext 渲染器契约 v1

状态：当前。契约名称 `wikitext-renderer`，版本 `1`。

解析器边界暴露两个契约：用于结构化事实的 [parse-v1](parse-v1.md)，以及用于
转义 HTML 的本契约。两者都属于可替换解析器组件（ADR 0014）；一个实现可以分别
或同时满足它们。

## 请求

```json
{"wikitext": "== History ==\nSee [[Foo|the foo]]."}
```

HTML 链接前缀是调用的一部分（`link_prefix`，默认 `/wiki/`），而不是文档的
一部分。模板由调用方在渲染前展开；渲染器从不求值它们。

## 响应

以字符串形式返回的转义 HTML：

```html
<h2>History</h2>
<p>See <a href="/wiki/Foo">the foo</a>.</p>
```

### v1 固定的标签与转义规则

- 渲染器只生成 `p`、`h1`–`h6`、`ul`、`ol`、`li`、`a`、`strong`、`em`、
  `table`、`tr`、`th`、`td`、`caption`、`dl`、`dt` 和 `dd`。源码中的其他所有
  字符都会被 HTML 转义；原始 HTML 从不原样透传，包括链接标题说明和标题文本
  内部。
- `== heading ==` 到 `====== heading ======` 变成 `h2`–`h6`；前导或尾随空格
  会被去除。`= heading =` 变成 `h1`。
- 块之间以空行分隔，并包裹在 `p` 中。块内的单个换行在同一个段落内仍为换行。
- 以 `*` 开头的连续行构成 `ul`；以 `#` 开头的行构成 `ol`。额外的标记会嵌套：
  `**` 在上一个条目内嵌套一个 `ul`，`#*` 在有序条目下嵌套一个 `ul`，依此类推；
  最后一个标记决定嵌套类型。
- `[[Target]]` 变成 `<a href="{link_prefix}{target}">Target</a>`；
  `[[Target|caption]]` 使用标题说明。href 中的空格变成下划线；`#fragment`
  会从 href 中去掉，若无标题说明，也会从标签中去掉。
- `[[Category:...]]` 链接会从渲染正文中隐藏；仅包含分类的段落会被省略。
- `[[File:...]]` 和 `[[Image:...]]` 通常变成指向 File 命名空间标题的
  `<a class="file" href="...">` 链接，标签为文件名；v1 中诸如 `thumb` 之类的
  参数和标题说明会被忽略。当调用方提供图片映射
  （`{"Photo.jpg": "/api/v1/files/1/"}`）时，已映射的文件渲染为
  `<img src="{url}" alt="{filename or caption}">`。`thumb`/`thumbnail`
  参数会将其包裹在带可选 `<figcaption>` 的 `<figure>` 中，数值 `NNpx` 参数
  会变成 `width` 属性。
- `[https://url label]` 变成 `<a href="url" rel="nofollow">label</a>`；
  没有标签时 URL 即为标签。只有 `http` 和 `https` URL 会被链接；任何其他
  方括号文本都保持为转义后的纯文本。
- 连续的 `;`/`:` 行构成 `dl`；`; term : definition` 拆分为 `dt`/`dd`，
  单独的 `:` 行变成 `dd`。
- `'''text'''` 变成 `strong`；`''text''` 变成 `em`，包括在链接标题说明内部。
- `{| ... |}` 变成 `table`。`|-` 开始一行，`!` 单元格（按 `!!` 拆分）变成
  `th`，`|` 单元格（按 `||` 拆分）变成 `td`，`|+` 变成 `caption`。表格上的
  `class`/`id` 属性和单元格上的 `class` 会被保留；其他属性被忽略。表格可在
  单元格内嵌套。行内标记在单元格内渲染。

### v1 未固定的内容

非 class/id 的表格属性、非数值图片尺寸、章节嵌入和 Scribunto/Lua 语义不会
被渲染。每一项都是在相同标签/转义规则下的新增工作，并且需要新的一致性用例或
新版本。

## 中文变体转换（适配层步骤）

Render-v1 与语言无关，输出不变。中文变体转换是渲染器外部的调用方适配步骤，不属于
本契约：

- 调用方在调用渲染器前对展开后的源文本应用
  `common.zh_variant.convert_markup()`，解析 MediaWiki `-{...}-` 规则和可见文本；
- 渲染器返回 HTML（并经过 `render.html` 过滤器）后，调用方应用
  `common.zh_variant.convert_html()`，只转换文本节点，标签、属性、实体和空白
  保持逐字节一致；
- 链接 `href`、图像 `src`/`alt`、模板名和代码区域永不转换。

因此渲染器实现永远不接收变体参数，也不得按语言改变输出。`services/parser` 中的
Rust 服务及其 `render-v1.json` 一致性用例保持不变。

## 服务端点

`services/parser` 中的 Rust 服务在 `POST /internal/v1/render` 实现本契约：

```bash
curl -X POST http://127.0.0.1:8787/internal/v1/render \
  -H 'Content-Type: application/json' \
  -H "X-Djanki-Internal-Token: $DJANKI_INTERNAL_TOKEN" \
  -d '{"wikitext": "== History ==", "link_prefix": "/wiki/"}'
```

它返回 `{"html": "..."}`，并带有 `X-Djanki-Contract: wikitext-renderer/1`，
令牌/请求体大小规则与 parse 端点相同。可选的 `images` 对象将文件名映射到
用于 `<img>` 渲染的下载 URL。设置 `DJANKI_PARSER_SERVICE_URL` 后，Django 的
`RemoteWikitextParser.render_html` 会调用它；不同的契约版本或传输失败会
抛出 `parser_service_error`（HTTP 502）。

## 一致性测试套件

规范用例签入于
[`apps/parser/contracts/render-v1.json`](../../apps/parser/contracts/render-v1.json)。
每个用例为 `{"name", "wikitext", "html"}`，且必须完全匹配。

Python 使用 `apps.parser.conformance`：

```python
from apps.parser.render import render_wikitext_html

check_renderer_conformance(render_wikitext_html)   # [] means pass
assert_renderer_conformance(render_wikitext_html)  # raises on failure
```

测试套件对以下实现运行这些用例：

- `RegexWikitextParser.render_html`，参考渲染器；
- `FixtureRenderer`，一个证明契约与引擎无关的桩；
- 一个始终返回空的渲染器，它必须失败，证明该套件不是形同虚设。

运行：

```bash
uv run pytest apps/parser/tests.py -q
```

## 版本规则

[parse-v1](parse-v1.md#versioning-rules) 中的规则原样适用。新增标签或将先前
转义的文本变为标记会改变输出，因此需要新的夹具版本。
