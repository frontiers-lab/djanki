# Parser 应用

Djanki 的原生内容语言是 Markdown（ADR 0015）。Wikitext 仍是 MediaWiki 兼容内容模型。渲染会按槽位的 `content_model` 分派。

`apps.parser` 负责 wikitext 解析。core 不导入此应用；它只依赖 `apps.core.services.parser` 中的边界（`WikitextParser` 协议、`ParsedWikitext`、`parse_wikitext`）。此应用在启动时注册其引擎。参见 [ADR 0011](../../arch/decisions/0011-projection-registry-and-parser-boundary.md)。

## 引擎

`engine.RegexWikitextParser` 是第一个实现：

- 首行的重定向指令：`#REDIRECT`、`#redirect`、`#重定向`，冒号可选。链接目标按原样返回；调用方用 `apps.core.titles.normalize_title` 进行规范化。
- 将 `[[Link]]` 和 `[[Link|caption]]` 提取到 `link_targets`（去除 caption 和周边空白）。
- 将基本的 `{{Template}}` 和 `{{Template|argument}}` 目标提取到 `template_targets`；展开由 `apps.template` 实现。
- 使用配置的分类和文件命名空间，将标题提取到 `sections`（仅文本）、分类链接提取到 `categories`、文件链接提取到 `images`（移除前缀和 caption）。
- 将绝对 `[https://… label]` URL 提取到 `external_links`（去重，仅 http(s)）。

尚未实现（在 `docs/todo.md` 中跟踪）：完整模板语法和完整的 MediaWiki 链接/标题语法。它们会扩展 `ParsedWikitext` 而不改变调用点。

## 原生 Markdown

`apps.parser.markdown.render_markdown` 渲染 CommonMark，禁用原始 HTML，支持 wiki 链接（`[[Target|caption]]`）、由调用方执行的模板/解析器函数展开，以及 CJK 安全强调（`**粗体**` 紧邻中文文本/标点时不要求空格）。契约为 [markdown-v1](../../contracts/markdown-v1.md)；`apps.parser.conformance` 运行其 fixture；Rust 服务以同一契约提供 `POST /internal/v1/render-markdown`。`core.render_markdown_text()` 是 Web UI 和 MediaWiki `action=parse` 使用的边界。

`RegexWikitextParser.parse_markdown` 和 Rust 的 `markdown::parse_markdown` 会为链接、文件使用和模板投影提取 `[[...]]`、`{{...}}`、绝对 http(s) 内联/自动链接 URL 以及 `[[File:...]]` 图像目标。此事实契约为 [markdown-parser v1](../../contracts/parse-markdown-v1.md)，以 `POST /internal/v1/parse-markdown` 提供；`core.parse_markdown_facts()` 是 Django 边界。

## Wikitext 兼容性



[ADR 0014](../../arch/decisions/0014-replaceable-components-and-language-neutrality.md)
使解析器成为可替换组件。两个实现满足 parse-v1：

- **Rust 服务** —— `services/parser`（`cargo test` 运行签入的 parse-v1 和 Markdown 事实 fixture）。它在 `DJANKI_PARSER_BIND`（默认 `127.0.0.1:8787`）上提供 `POST /internal/v1/parse`、`/internal/v1/parse-markdown` 以及渲染路由，并由 `DJANKI_INTERNAL_TOKEN` 门控。
- **Python 引擎** —— `engine.RegexWikitextParser`，作为开发、测试和离线回退保留。

Django 在启动时选择实现：当设置了 `DJANKI_PARSER_SERVICE_URL` 时，边界会注册 `remote.RemoteWikitextParser`，它通过 HTTP 调用 Rust 服务以完成 parse-v1 和 render-v1（`/internal/v1/parse` 和 `/internal/v1/render`）；否则注册进程内引擎和渲染器。远程客户端通过 `common.utils.internal_urlopen` 打开内部 URL，该函数忽略系统与环境 HTTP 代理：共享的 `X-Djanki-Internal-Token` 绝不能转发给环境代理，且桌面配置代理时 localhost sidecar 仍须可达。

```bash
cargo test --manifest-path services/parser/Cargo.toml   # contract tests
cargo run --release --manifest-path services/parser/Cargo.toml

DJANKI_INTERNAL_TOKEN=dev-token \
DJANKI_PARSER_SERVICE_URL=http://127.0.0.1:8787 \
uv run python manage.py runserver
```

Rust 服务返回带 `X-Djanki-Contract` 头的 parse-v1/render-v1 结构；客户端会拒绝不同的契约版本，而不是信任它。服务故障会表现为 `parser_service_error` 领域错误（HTTP 502）。

## 渲染

渲染之前，调用方通过 `apps.template.services.transclusion` 展开模板。
`expand_templates_with_tracking()` 返回展开后的文本以及模板循环和脚本错误的追踪
分类键；预算中止返回空文本。渲染器本身只转义和格式化展开后的文本，因此模块输出
仍无法注入原始 HTML。`mw.html` 未暴露（ADR 0027）。

`render.RegexWikitextParser.render_html`（通过 `apps.core.services.parser.render_wikitext` 访问）将标题、内部链接和 `[https://…]` 外部链接、嵌套 `ul`/`ol` 列表、`{| ... |}` 表格、`;`/`:` 定义列表以及 `'''bold'''`/`''italic''` 渲染为转义后的 HTML。原始 HTML 始终会被转义，包括链接 caption 中的 HTML。模板在渲染前由 `apps.template` 展开。浏览器 UI 使用此输出。契约为 [render-v1](../../contracts/render-v1.md)，规范用例位于 `apps/parser/contracts/render-v1.json`。分类链接会被隐藏，文件链接指向其 File 页面，除非调用者传入从文件名到下载 URL 的 `image_map`（Web UI 会传入），且已映射的图像会遵循 `thumb`、`NNpx` 宽度和 caption。仅含分类的空段落会被省略。非 class/id 表格属性、非数字图像尺寸和 Scribunto/Lua 语义不会被渲染；对于签入的契约，所支持的语法是完整的。

## 契约与一致性

版本化、与引擎无关的事实契约为：wikitext 使用 [parse-v1](../../contracts/parse-v1.md)，Markdown 使用 [markdown-parser v1](../../contracts/parse-markdown-v1.md)。它们的规范用例是 `apps/parser/contracts/parse-v1.json` 和 `parse-markdown-v1.json`；`apps.parser.conformance` 同时运行两者。`check_parser_conformance()` / `check_markdown_conformance()` 返回失败行（空列表表示通过），`assert_*` 辅助函数会抛出异常。测试会让套件针对正则引擎、桩替换和故意破坏的实现运行，因此它们不可能空泛通过。只有当两个套件仍然通过时，新引擎才可替换（ADR 0014）。

## 用法

```python
from apps.core.services.parser import parse_wikitext

parsed = parse_wikitext("#REDIRECT [[Foo]]")
parsed.redirect_target  # "Foo"
```

没有注册解析器时，`parse_wikitext()` 会抛出 `parser_not_configured` 领域错误（HTTP 500）。

## 测试

```bash
uv run pytest apps/parser/tests.py -q                     # boundary + remote client
cargo test --manifest-path services/parser/Cargo.toml     # Python/Rust fact + render contracts
```
