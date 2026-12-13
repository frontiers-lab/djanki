# Interface 应用

`apps/interface` 让站点界面文本成为可在 wiki 中编辑的内容。设计见
[ADR 0019](../../arch/decisions/0019-mediawiki-namespace-interface-messages.md)：
`MediaWiki` 命名空间（命名空间 8）中的页面覆盖消息键，
`MediaWiki:<key>/<language>` 覆盖单一语言，`MediaWiki:<key>` 是站点默认值。

## 解析顺序

`{% ui "key" %}`（以及 Python 的 `ui(key, **params)`）依次解析：

1. 精确语言页面，然后是其基础语言与配置中的变体；
2. 与语言无关的站点页面；
3. 显式默认值或生成的注册表默认值；
4. 键本身；
5. 该英文默认值对应的 Django gettext 翻译。

原有 `{% translate "..." %}` 已逐一转换。键就是英文源字符串，也是 gettext
msgid，因此现有 `locale/zh_Hans` 和生成的 `locale/zh_Hant` 目录无需重新生成即可
继续工作。区域中文代码（`zh-tw`、`zh-hk` 等）通过共享脚本目录解析界面文本；
内容变体由 `common.zh_variant` 单独管理。新代码可以用点分稳定键并显式给出默认值：

```django
{% ui "page.edit" "Edit" %}
{% ui "revision.label" "Revision %(rev)s" rev=revision.pk %}
```

参数同时支持 `%(name)s` 与 MediaWiki 风格的 `$1`/`$name`；模板标签负责 HTML
转义。`apps/interface/contracts/messages.json` 是生成的键目录，供
`Special:AllMessages` 和 CI 新鲜度检查使用。

## 模型

| 模型 | 用途 |
| --- | --- |
| `InterfaceMessage` | 可重建的 `(key, language) -> text` 投影，带 `page` 与 `source_revision` |

页面修订仍是唯一事实来源。`sync_interface_messages` 通过核心投影注册表在修订事务
内运行；删除释放行，恢复时重新同步。被隐藏的当前修订不会进入投影，改变其隐藏状态会
立即重新同步投影行，因此被隐藏的 `Common.js` 会停止注入。重建命令：

```bash
uv run python manage.py rebuild_interface_messages --check
uv run python manage.py rebuild_interface_messages
```

同一操作也以 `rebuild-interface-messages` 维护动作暴露在 `/special/maintenance/`。

## 权限

命名空间 8 的页面属于代码式内容。除动作权限外，还需要 `core.edit_interface`；
`create_page` 在页面行创建前检查该权限。`interface-admin` 组包含
`core.read`、`core.edit_page`、`core.move_page`、`core.edit_interface` 与
`core.edit_content_model`。

## 站点资源

`MediaWiki:Common.css` 与 `MediaWiki:Common.js` 由
`context_processors.interface_assets` 暴露，并由 `webui/base.html` 注入为
`<style>` 与 `<script>`。它们是受信任的界面管理员内容，与语言无关且不做转义。
站点资源只读取语言中立的 `MediaWiki:<key>` 页面，`<key>/<language>` 子页面不会
改变资源内容。共享的键名定义在 `apps/interface/constants.py`，避免投影、上下文
处理器与 `Special:AllMessages` 之间出现漂移。
`MediaWiki:Sidebar` 解析与小工具注册尚未实现。

## 对外界面

- `GET /special/all-messages/`：可搜索的键目录、默认值、当前覆盖、编辑/创建链接
  与站点资源区。
- `{% ui %}`：`apps.interface.templatetags.interface_tags` 中的模板标签。
- `ui`、`ui_lazy`、`resolve_interface_text`、`site_asset`：Python 服务。
  `ui_lazy` 供表单标签在渲染时解析语言。
- `interface.text`：解析完成后运行的过滤钩子。

搜索在建立索引与查询时都排除命名空间 8，配置不会作为文章内容出现。

## 缓存

`overrides_for(language)` 一次查询加载语言链并写入进程级 Django 缓存。写入会递增
代际计数器，同一进程立即生效；其他进程最迟在 60 秒 TTL 后看到变化。
`clear_interface_cache()` 跳到新代际（供测试与维护使用）。

## 非目标 / 限制

- 尚未提供复数或语法性别的覆盖语法；5 个复数
  `{% blocktranslate %}` 字符串仍只走 gettext。
- 尚未实现 `MediaWiki:Sidebar`、逐消息保护默认值或小工具注册表。
- 界面页面不是内容：它们不出现在搜索中，但仍会出现在最近更改与监视列表中
  （MediaWiki 同样如此）。
