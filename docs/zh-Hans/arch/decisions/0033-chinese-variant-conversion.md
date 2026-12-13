# ADR 0033 — 中文变体转换

- **状态：** 已接受
- **日期：** 2026-12-13
- **契约：** [render-v1](../contracts/render-v1.md)（不变；转换属于适配层步骤）

## 背景

Djanki 保存一份规范修订文本，并通过可替换的解析器边界渲染为 HTML。站点已提供
英语和简体中文界面目录，但中文读者期望 MediaWiki 风格的字词转换：同一页面可用
简体、繁体或区域变体阅读，编辑者可用 `-{...}-` 标记按变体选择词语。

三条约束决定设计：

- 存储的修订、搜索索引文本、API `content` 字段和编辑框必须保持逐字节规范；
  转换是显示关注点；
- 链接目标、模板名、文件名和 HTML 属性是标识符而非正文，转换绝不能改写它们；
- 解析/渲染组件可替换且带版本。Rust render-v1 实现不得增加语言参数或按语言
  改变输出。

`zhconv` 包（已是运行时依赖）提供字符和区域词表。它认识 `zh-hans`、`zh-hant`、
`zh-cn`、`zh-sg`、`zh-tw` 和 `zh-hk`；不认识马来西亚、澳门，以及 MediaWiki 也
接受的带脚本限定标签 `zh-hant-hk`/`zh-hant-mo`/`zh-hant-tw`。

## 决定

### 在一个辅助模块中规范化所有中文代码

`common/zh_variant.py` 是与语言无关的辅助层（不导入 Django 模型）。它导出：

| 辅助函数 | 含义 |
| --- | --- |
| `ZH_VARIANTS` | `zh`、`zh-hans`、`zh-hant`、`zh-cn`、`zh-sg`、`zh-my`、`zh-tw`、`zh-hk`、`zh-mo`、`zh-hant-hk`、`zh-hant-mo`、`zh-hant-tw` |
| `normalize_variant(code)` | 小写并将 `_` 转为 `-`；显式 `hans`/`hant` 优先于地区；否则 `cn`/`sg`/`my` 表示简体、`tw`/`hk`/`mo` 表示繁体；其他 `zh-*` 默认简体；非中文返回 `None` |
| `script_language_for(code)` | `zh-hans` 或 `zh-hant`，或 `None` |
| `zhconv_code_for(code)` | 最接近的 `zhconv` 表（`zh-my` → `zh-sg`、`zh-mo`/`zh-hant-hk`/`zh-hant-mo` → `zh-hk`、`zh-hant-tw` → `zh-tw`） |
| `variant_for_request(request)` | 中间件缓存、会话 `_language`、语言 Cookie、当前翻译语言 |
| `convert_text`、`convert_markup`、`convert_html` | 纯文本、页面源文本、渲染后的 HTML |

非中文配置语言在所有辅助函数中都是空操作。

### 目录将区域代码映射到脚本目录

`settings.LANGUAGES` 提供英语加八个面向读者的中文选项：简体中文（`zh-hans`）、
繁體中文（`zh-hant`）、大陆简体（`zh-cn`）、新加坡简体（`zh-sg`）、
马来西亚简体（`zh-my`）、台灣正體（`zh-tw`）、香港繁體（`zh-hk`）、
澳門繁體（`zh-mo`）。

如果直接激活这些代码，Django 会寻找 `locale/zh_CN`、`locale/zh_TW` 等目录；
维护七份几乎相同的目录既浪费又容易漂移。
`apps.webui.middleware.ChineseVariantMiddleware` 改为把区域代码记录到
`request.zh_variant` 供内容转换使用，然后激活共享的 `zh-hans`/`zh-hant` 目录。
`variant_for_request` 优先使用记录下来的代码，因此 `zh-tw` 仍是内容变体与
页脚/`<html lang>` 选择，而 Django 读取 `locale/zh_Hant`。

`locale/zh_Hant/LC_MESSAGES/django.po` 由 `locale/zh_Hans` 生成：保留英语 msgid，
用 `zhconv.convert(..., "zh-hant")` 转换非空 `msgstr`。它作为源目录提交；
`.mo` 仍是构建产物。

### `-{...}-` 转换标记

`convert_markup` 理解 MediaWiki 构造：

- **裸转换** `-{text}-`。
- **变体选择**
  `-{zh-hans:简体;zh-hant:繁體;zh-cn:大陆;zh-tw:台灣;zh-hk:香港;}-`。
  精确代码优先，然后是脚本/区域族（`zh-tw` → `zh-hant`，`zh-hant-hk` →
  `zh-hk` → `zh-hant`），然后是 `zh`，然后是无键默认值，最后是第一个值。
- **规则标记。** MediaWiki 在规则块前加一个字母。`H`（隐藏）和 `A`（应用）都
  定义页面级替换规则且不输出；本实现按文档顺序在整页应用两者。`T` 是 MediaWiki
  的标题转换指令；Djanki 不转换标题，因此抑制该块而不是显示它。其他标记和任何
  格式错误或未闭合的块都原样复制，绝不抛异常。
- **规则语义。** 例如 `-{H|zh-hans:软件;zh-hant:軟體;}-` 将组内其他词映射到目标
  变体的词。澳门/马来西亚与脚本限定标签使用上述族回退。规则应用于可见正文、
  链接说明和变体选择体。源词的第一条定义生效；应用在有限固定点内运行并带循环
  检测，因此第二次转换是空操作，循环规则也会终止。

### 渲染集成

Web UI 页面视图、修订永久链接与编辑预览、浏览器差异以及 MediaWiki
`action=parse` 路径按以下顺序转换：

1. 从存储源文本展开模板；
2. 构建图像映射；
3. `convert_markup(expanded_source, variant)`——解析 `-{...}-` 并转换可见源文本，
   同时保护链接目标、模板调用、URL、HTML 标签、表格属性和代码；
4. 通过不变的 parse/render-v1 边界渲染；
5. 运行 `render.html` 过滤器；
6. `convert_html(rendered_html, variant)`——只转换文本节点，跳过
   `script`、`style`、`pre`、`code`、`kbd`、`samp`、`textarea`、
   `translate="no"` 和 `class="… no-convert …"`。标签、属性、实体和空白原样复制。

Rust render-v1 服务不变：转换是调用方适配步骤，渲染器无需知道语言变体。

### 绝不转换的内容

存储的 `Content`/`Revision` 文本、搜索索引文档、REST/MediaWiki 源字段
（`action=query&rvprop=content`）、页面标题、分类、链接目标、图像/文件名、
HTML 属性和编辑框保持规范文本。编辑预览会被转换，因为它是显示表面；它旁边的
文本框不会。

## 后果

- 读者无需 JavaScript 即可在页脚选择脚本或地区，已登录偏好会持久化相同代码。
- `zh_Hant` 作为派生目录维护；修改文案后需从 `zh_Hans` 重新生成并编译两者。
- 转换在构造上保护标识符，而不是在渲染后的 HTML 上做后置正则：目标和属性永远
  不会被转换。
- 插件通过 `renderer.before_render`/`render.html` 看到的页面源已经过变体转换；
  存储修订仍是所有非显示消费者的真相来源。
- 区域词汇保真度受 `zhconv` 词表限制。台湾/香港词条较好；马来西亚和澳门映射到
  最接近的受支持邻居。
- 标题转换（`-{T|...}-`、MediaWiki 的逐页标题覆盖）属于显示标题项目，不属于
  本适配层。

## 被拒绝的替代方案

- **直接激活区域代码并为每个地区提供一份目录。** 会复制六到七份目录并让翻译
  漂移；Django 的 locale 查找无法把一份目录别名到多个代码。
- **在编辑时转换存储修订。** 破坏规范文本、差异/修订历史，并让编辑结果依赖读者
  的变体。
- **给 render-v1 增加 `variant` 参数。** 让可替换渲染器耦合站点语言策略，并为一个
  显示关注点改变带版本契约。
- **对渲染后的 HTML 全局正则替换文本。** 会改写 `href`/`src`/`alt`、代码示例和
  脚本体；节点感知的转换正是为了避免这一点。

## 后续工作

- MediaWiki `MediaWiki:Conversiontable` / 按命名空间的 `-{H|...}-` 表。
- 显示标题转换和 `-{T|...}-` 支持。
- `Special:Variant` 预览或逐页变体提示。
- 如果出现可维护的词表，扩展 `zhconv` 对马来西亚/澳门词汇的覆盖。
