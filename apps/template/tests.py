"""Tests for template expansion."""

import time
from datetime import timedelta

import pytest
from django.contrib.auth.models import Permission
from django.utils import timezone

from apps.core.constants import SlotRole
from apps.core.exceptions import EditConflict, PermissionDenied
from apps.core.models.protection import PageProtection
from apps.core.permissions import can
from apps.core.services.pages import create_page, edit_page
from apps.core.services.protection import protect_page
from apps.core.services.parser import render_wikitext
from apps.core.services.revisions import get_revision_state
from apps.template.models import TemplateBinding
from apps.template.services.projections import rebuild_template_bindings
from apps.template.services.templatedata import (
    InvalidTemplateData,
    find_templatedata_block,
    format_templatedata_block,
    parse_templatedata,
    replace_templatedata,
    set_templatedata,
    strip_templatedata,
    summarize_templatedata,
    validate_templatedata,
)
from apps.template.services.transclusion import (
    expand_templates,
    expand_templates_with_tracking,
)
from tests.factories import make_user

pytestmark = pytest.mark.django_db


def test_template_expansion_supports_arguments_and_nested_templates(user):
    """Templates expand positionals, defaults and nested invocations."""
    create_page(
        title="Greeting",
        namespace=10,
        main_content="Hello {{{1|world}}}!",
        author=user,
    )
    create_page(
        title="Wrapper",
        namespace=10,
        main_content="Start {{Greeting|{{{name|friend}}}}} End",
        author=user,
    )

    expanded = expand_templates(
        "Before {{Wrapper|name=Ada}} after",
        user=user,
    )

    assert expanded == "Before Start Hello Ada! End after"


def test_template_cycles_are_omitted(user):
    """Circular template references terminate without recursive expansion."""
    create_page(
        title="Cycle A",
        namespace=10,
        main_content="A{{Cycle B}}",
        author=user,
    )
    create_page(
        title="Cycle B",
        namespace=10,
        main_content="B{{Cycle A}}",
        author=user,
    )

    assert expand_templates("{{Cycle A}}", user=user) == "AB"


def test_template_bindings_follow_source_revisions_and_rebuild(user):
    """Current bindings track distinct resolved templates and rebuild cleanly."""
    template = create_page(
        title="Bound template",
        namespace=10,
        main_content="Content",
        author=user,
    ).value
    source = create_page(
        title="Bound source",
        main_content="{{Bound template}} {{Bound template}}",
        author=user,
    ).value

    binding = TemplateBinding.objects.get(source_page=source)
    assert binding.template_page_id == template.pk
    assert binding.source_revision_id == source.current_revision_id
    assert rebuild_template_bindings(check_only=True) == 0

    edit_page(
        page_id=source.pk,
        author=user,
        base_revid=source.current_revision_id,
        main="No template here",
    )
    assert not TemplateBinding.objects.filter(source_page=source).exists()
    assert rebuild_template_bindings(check_only=True) == 0


def test_markdown_pages_use_markdown_template_facts(user):
    """Markdown content models project transclusions through their own facts."""
    template = create_page(
        title="Markdown template",
        namespace=10,
        main_content="Content",
        author=user,
    ).value
    source = create_page(
        title="Markdown template source",
        main_content="{{Markdown template}}",
        author=user,
        content_model="markdown",
    ).value
    assert TemplateBinding.objects.filter(source_page=source, template_page=template).exists()


def test_module_invocations_create_dependency_bindings(user):
    """#invoke records a binding to the Module page and rebuilds cleanly."""
    module = create_page(
        title="Bound Module",
        namespace=828,
        main_content=MODULE_GREETER,
        author=user,
    ).value
    source = create_page(
        title="Module Source",
        main_content="{{#invoke:Bound Module|hello|world}}",
        author=user,
    ).value

    binding = TemplateBinding.objects.get(source_page=source, template_page=module)
    assert binding.source_revision_id == source.current_revision_id
    assert rebuild_template_bindings(check_only=True) == 0


def test_markdown_sources_bind_invoked_modules(user):
    """Markdown content records module dependencies too."""
    module = create_page(
        title="Markdown Module",
        namespace=828,
        main_content=MODULE_GREETER,
        author=user,
    ).value
    source = create_page(
        title="Markdown Module Source",
        main_content="{{#invoke:Markdown Module|hello|world}}",
        author=user,
        content_model="markdown",
    ).value

    assert TemplateBinding.objects.filter(source_page=source, template_page=module).exists()


def test_cascading_protection_traverses_module_bindings(user, plain_user):
    """A cascading source protects the Module pages it invokes."""
    module = create_page(
        title="Protected Module",
        namespace=828,
        main_content=MODULE_GREETER,
        author=user,
    ).value
    protected = create_page(
        title="Invoking Source",
        main_content="{{#invoke:Protected Module|hello|world}}",
        author=user,
    ).value
    permission = Permission.objects.get(content_type__app_label="core", codename="edit_page")
    plain_user.user_permissions.add(permission)
    protect_page(
        page_id=protected.pk,
        author=user,
        base_revid=protected.current_revision_id,
        protection={"edit": "sysop"},
        cascade=True,
    )

    assert not can(plain_user, "edit", module)


def test_cascading_protection_applies_through_nested_templates_and_lifts_on_edit(user, plain_user):
    """Cascade enforcement traverses nested template references and updates on edit."""
    leaf = create_page(
        title="Cascade leaf",
        namespace=10,
        main_content="Leaf",
        author=user,
    ).value
    create_page(
        title="Cascade middle",
        namespace=10,
        main_content="{{Cascade leaf}}",
        author=user,
    )
    protected = create_page(
        title="Protected source",
        main_content="{{Cascade middle}}",
        author=user,
    ).value
    permission = Permission.objects.get(content_type__app_label="core", codename="edit_page")
    plain_user.user_permissions.add(permission)

    protect_page(
        page_id=protected.pk,
        author=user,
        base_revid=protected.current_revision_id,
        protection={"edit": "sysop"},
        cascade=True,
    )
    assert not can(plain_user, "edit", leaf)

    base_revid = protected.current_revision_id
    assert base_revid is not None
    edit_page(
        page_id=protected.pk,
        author=user,
        base_revid=base_revid,
        main="No transclusions",
    )
    assert can(plain_user, "edit", leaf)


def test_expired_cascading_protection_does_not_apply(user, plain_user):
    """An expired cascading protection is ignored by inherited permission checks."""
    template = create_page(
        title="Expiring template",
        namespace=10,
        main_content="Template",
        author=user,
    ).value
    protected = create_page(
        title="Expiring source", main_content="{{Expiring template}}", author=user
    ).value
    permission = Permission.objects.get(content_type__app_label="core", codename="edit_page")
    plain_user.user_permissions.add(permission)
    protect_page(
        page_id=protected.pk,
        author=user,
        base_revid=protected.current_revision_id,
        protection={"edit": "sysop"},
        cascade=True,
        expires_at=timezone.now() + timedelta(minutes=5),
    )
    assert not can(plain_user, "edit", template)

    PageProtection.objects.filter(page=protected, action="edit").update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )
    assert can(plain_user, "edit", template)


def test_parser_functions_and_magic_words(user):
    """Common parser functions and magic words expand without page lookups."""
    assert expand_templates("{{#if:yes|A|B}}", user=user) == "A"
    assert expand_templates("{{#if:|A|B}}", user=user) == "B"
    assert expand_templates("{{#ifeq:1|1.0|same|different}}", user=user) == "same"
    assert expand_templates("{{#ifeq:a|b|same|different}}", user=user) == "different"
    assert expand_templates("{{#switch:b|a=A|b=B|#default=D}}", user=user) == "B"
    assert expand_templates("{{#switch:z|a=A|#default=D}}", user=user) == "D"
    assert expand_templates("{{#expr:1+2*3}}", user=user) == "7"
    assert expand_templates("{{#expr:(8-2)/4}}", user=user) == "1.5"
    assert expand_templates("{{#expr:1/0}}", user=user) == ""
    assert expand_templates("{{!}}", user=user) == "|"
    assert (
        expand_templates(
            "{{PAGENAME}}/{{FULLPAGENAME}}/{{NAMESPACE}}/{{BASEPAGENAME}}",
            user=user,
            context_title="User:Alice/Notes",
        )
        == "Alice/Notes/User:Alice/Notes/User/Alice"
    )
    assert expand_templates("{{SITENAME}}", user=user) == "Djanki"


def test_include_directives_shape_transcluded_content(user):
    """noinclude is dropped and includeonly is unwrapped during transclusion."""
    create_page(
        title="Documented",
        namespace=10,
        main_content=(
            "Visible"
            "<noinclude>Documentation {{Missing}}</noinclude>"
            "<includeonly>Only here</includeonly>"
        ),
        author=user,
    )

    assert expand_templates("{{Documented}}", user=user) == "VisibleOnly here"


def test_onlyinclude_restricts_transclusion_to_marked_blocks(user):
    """When onlyinclude blocks exist, only their contents are transcluded."""
    create_page(
        title="Only Parts",
        namespace=10,
        main_content="Before<onlyinclude>Keep</onlyinclude>After<onlyinclude>More</onlyinclude>",
        author=user,
    )

    assert expand_templates("{{Only Parts}}", user=user) == "KeepMore"


def test_comments_are_stripped_before_expansion(user):
    """Comments never contribute text or expand template syntax."""
    create_page(
        title="Commented",
        namespace=10,
        main_content="X<!-- {{Missing}} -->Y",
        author=user,
    )

    assert expand_templates("A<!-- {{Missing}} -->B", user=user) == "AB"
    assert expand_templates("{{Commented}}", user=user) == "XY"


def test_transcluded_refs_survive_expansion_for_the_renderer(user):
    """Template expansion leaves ref tags intact so the renderer collects them."""
    create_page(
        title="Citation template",
        namespace=10,
        main_content='<ref name="t">From template</ref>',
        author=user,
    )

    expanded = expand_templates(
        "Page<ref>Local</ref>{{Citation template}}\n\n<references/>",
        user=user,
    )

    assert expanded == ('Page<ref>Local</ref><ref name="t">From template</ref>\n\n<references/>')
    html = render_wikitext(expanded)
    assert '<sup class="reference"><a href="#cite_note-1">[1]</a></sup>' in html
    assert '<sup class="reference"><a href="#cite_note-2">[2]</a></sup>' in html
    assert (
        '<li id="cite_note-1"><span class="reference-text">Local</span></li>'
        '<li id="cite_note-2"><span class="reference-text">From template</span></li>'
    ) in html


def test_nested_parameter_defaults_resolve(user):
    """A parameter default may reference another parameter."""
    create_page(
        title="Nested Default",
        namespace=10,
        main_content="[{{{1|{{{2|fallback}}}}}}]",
        author=user,
    )

    assert expand_templates("{{Nested Default}}", user=user) == "[fallback]"
    assert expand_templates("{{Nested Default|2=second}}", user=user) == "[second]"
    assert expand_templates("{{Nested Default|first}}", user=user) == "[first]"


def test_extended_parser_functions(user):
    """ifexpr, titleparts, time and defaultsort follow their documented shapes."""
    assert expand_templates("{{#ifexpr:1+1|yes|no}}", user=user) == "yes"
    assert expand_templates("{{#ifexpr:0|yes|no}}", user=user) == "no"
    assert expand_templates("{{#titleparts:A/B/C|2}}", user=user) == "A/B"
    assert expand_templates("{{#titleparts:A/B/C|2|2}}", user=user) == "B/C"
    assert expand_templates("{{#time:Y|2020-05-06}}", user=user) == "2020"
    assert expand_templates("{{#time:m/d/Y|2020-05-06}}", user=user) == "05/06/2020"
    assert expand_templates("{{#time:Y-m-d|2020-05-06|+1 day}}", user=user) == "2020-05-07"
    assert expand_templates("{{#time:Y|not a date}}", user=user) != ""
    assert expand_templates("{{DEFAULTSORT:Key}}Text", user=user) == "Text"
    assert expand_templates("{{DISPLAYTITLE:Name}}Text", user=user) == "Text"


MODULE_GREETER = """
local p = {}
function p.hello(frame)
  return "Hello " .. frame.args[1] .. "!"
end
function p.named(frame)
  return frame.args["name"] .. "/" .. frame.args["missing"]
end
return p
"""


def test_invoke_runs_lua_modules_with_arguments(user):
    """#invoke loads a Module page and passes positional and named arguments."""
    create_page(
        title="Greeter",
        namespace=828,
        main_content=MODULE_GREETER,
        author=user,
    )

    assert expand_templates("{{#invoke:Greeter|hello|world}}", user=user) == "Hello world!"
    assert expand_templates("{{#invoke:Greeter|named|name=Ada}}", user=user) == "Ada/"


def test_invoke_module_can_expand_templates(user):
    """frame:expandTemplate transcludes a template with supplied arguments."""
    create_page(title="Box", namespace=10, main_content="[{{{1|}}}]]", author=user)
    create_page(
        title="Boxer",
        namespace=828,
        main_content=(
            "local p = {}\n"
            "function p.render(frame)\n"
            '  return frame:expandTemplate{title="Box", args={"inside"}}\n'
            "end\n"
            "return p\n"
        ),
        author=user,
    )

    assert expand_templates("{{#invoke:Boxer|render}}", user=user) == "[inside]]"


def test_invoke_result_is_parsed_as_wikitext(user):
    """Text returned by a module is expanded like ordinary wikitext."""
    create_page(title="Box", namespace=10, main_content="[{{{1|}}}]]", author=user)
    create_page(
        title="Wikitext Returner",
        namespace=828,
        main_content=(
            "local p = {}\n"
            "function p.render(frame)\n"
            '  return "Prefix {{Box|via module}} suffix"\n'
            "end\n"
            "return p\n"
        ),
        author=user,
    )

    assert expand_templates("{{#invoke:Wikitext Returner|render}}", user=user) == (
        "Prefix [via module]] suffix"
    )


def test_invoke_frame_exposes_the_parent_template(user):
    """frame:getParent() returns the template frame with its arguments."""
    create_page(
        title="Caller",
        namespace=10,
        main_content="{{#invoke:Parent|echo}}",
        author=user,
    )
    create_page(
        title="Parent",
        namespace=828,
        main_content=(
            "local p = {}\n"
            "function p.echo(frame)\n"
            '  return frame:getParent().args["who"]\n'
            "end\n"
            "return p\n"
        ),
        author=user,
    )

    assert expand_templates("{{Caller|who=Ada}}", user=user) == "Ada"


def test_invoke_module_errors_degrade_to_empty_text(user):
    """Syntax errors, missing functions and runtime errors never break rendering."""
    create_page(title="Broken", namespace=828, main_content="this is not lua", author=user)
    create_page(
        title="Partial",
        namespace=828,
        main_content="local p = {}\nfunction p.fine() return 'ok' end\nreturn p\n",
        author=user,
    )
    create_page(
        title="Exploding",
        namespace=828,
        main_content="local p = {}\nfunction p.boom() error('nope') end\nreturn p\n",
        author=user,
    )

    assert expand_templates("{{#invoke:Broken|run}}", user=user) == ""
    assert expand_templates("{{#invoke:Partial|missing}}", user=user) == ""
    assert expand_templates("{{#invoke:Exploding|boom}}", user=user) == ""
    assert expand_templates("{{#invoke:Partial|fine}}", user=user) == "ok"


def test_invoke_module_cycles_terminate(user):
    """A module that transcludes a template invoking it again is bounded."""
    create_page(
        title="Loop",
        namespace=10,
        main_content="{{#invoke:Loop|run}}",
        author=user,
    )
    create_page(
        title="Loop",
        namespace=828,
        main_content=(
            "local p = {}\n"
            "function p.run(frame)\n"
            '  return frame:expandTemplate{title="Loop"}\n'
            "end\n"
            "return p\n"
        ),
        author=user,
    )

    assert expand_templates("{{#invoke:Loop|run}}", user=user) == ""


def test_invoke_exposes_a_documented_mw_subset(user):
    """mw.text, mw.ustring, mw.title and mw.site cover the common module needs."""
    create_page(title="Target Page", main_content="Target body", author=user)
    create_page(
        title="Surface",
        namespace=828,
        main_content=(
            "local p = {}\n"
            "function p.helpers(frame)\n"
            '  local word = mw.text.trim("  hi  ")\n'
            '  local length = mw.ustring.len("汉字")\n'
            '  return word .. ":" .. length .. ":" .. mw.site.siteName\n'
            "end\n"
            "function p.lookup(frame)\n"
            '  local title = mw.title.new("Target Page")\n'
            '  return title.text .. "/" .. tostring(title.exists) .. "/" .. title:getContent()\n'
            "end\n"
            "return p\n"
        ),
        author=user,
    )

    assert expand_templates("{{#invoke:Surface|helpers}}", user=user) == "hi:2:Djanki"
    assert (
        expand_templates("{{#invoke:Surface|lookup}}", user=user) == "Target Page/true/Target body"
    )


def test_invoke_lua_sandbox_removes_io_and_os(user):
    """Modules cannot reach the filesystem, process or module loader."""
    create_page(
        title="Sandboxed",
        namespace=828,
        main_content=(
            "local p = {}\n"
            "function p.check(frame)\n"
            "  if io == nil and os == nil and package == nil and require == nil then\n"
            '    return "sandboxed"\n'
            "  end\n"
            '  return "unsafe"\n'
            "end\n"
            "return p\n"
        ),
        author=user,
    )

    assert expand_templates("{{#invoke:Sandboxed|check}}", user=user) == "sandboxed"


def test_invoke_without_lupa_degrades_to_empty(user, monkeypatch):
    """When the optional Lua dependency is absent, #invoke renders as empty text."""
    create_page(title="Greeter", namespace=828, main_content=MODULE_GREETER, author=user)
    monkeypatch.setattr("apps.template.services.lua.LuaRuntime", None)

    assert expand_templates("{{#invoke:Greeter|hello|world}}", user=user) == ""


def test_ifexist_uses_page_visibility(user):
    """#ifexist branches on a readable page."""
    create_page(title="Existing target", main_content="Text", author=user)

    assert expand_templates("{{#ifexist:Existing target|yes|no}}", user=user) == "yes"
    assert expand_templates("{{#ifexist:Missing target|yes|no}}", user=user) == "no"


def test_mw_language_subset(user):
    """mw.language exposes content language, RTL, formatting, plurals and casing."""
    create_page(
        title="Language Surface",
        namespace=828,
        main_content=(
            "local p = {}\n"
            "function p.run(frame)\n"
            "  local lang = mw.language.getContentLanguage()\n"
            '  local zh = mw.language.new("zh-hans")\n'
            '  return lang.code .. "|" .. lang:getDir()\n'
            '    .. "|" .. lang:formatNum(1234567)\n'
            '    .. "|" .. lang:formatNum(1234567, true)\n'
            '    .. "|" .. lang:plural(1, "one", "other")\n'
            '    .. "|" .. lang:plural(2, "one", "other")\n'
            '    .. "|" .. zh:plural(2, "one", "other")\n'
            '    .. "|" .. lang:ucfirst("abc")\n'
            '    .. "|" .. lang:lcfirst("ABC")\n'
            '    .. "|" .. mw.language.getDir("ar")\n'
            "end\n"
            "return p\n"
        ),
        author=user,
    )

    assert expand_templates("{{#invoke:Language Surface|run}}", user=user) == (
        "en-us|ltr|1,234,567|1234567|one|other|one|Abc|aBC|rtl"
    )


def test_mw_site_stats(user):
    """mw.site.stats reports cheap aggregate counts matching the database."""
    from apps.core.models.page import Page
    from apps.core.models.revision import Revision
    from apps.user.models import WikiUser

    create_page(
        title="Stats Surface",
        namespace=828,
        main_content=(
            "local p = {}\n"
            "function p.run(frame)\n"
            "  local stats = mw.site.stats\n"
            '  return stats.pages .. "|" .. stats.articles .. "|" .. stats.edits\n'
            '    .. "|" .. stats.files .. "|" .. stats.users\n'
            "end\n"
            "return p\n"
        ),
        author=user,
    )

    result = expand_templates("{{#invoke:Stats Surface|run}}", user=user).split("|")

    assert [int(value) for value in result] == [
        Page.objects.filter(is_deleted=False).count(),
        Page.objects.filter(
            namespace=0,
            is_deleted=False,
            is_suppressed=False,
            redirect_target__isnull=True,
        ).count(),
        Revision.objects.filter(deleted=False).count(),
        0,
        WikiUser.objects.filter(is_active=True, is_deleted=False).count(),
    ]


def test_instruction_budget_aborts_and_tracks_script_error(user, monkeypatch):
    """The instruction cap stops a runaway module and marks the script error."""
    import apps.template.services.lua as lua_module

    monkeypatch.setattr(lua_module, "MAX_LUA_INSTRUCTIONS", 20_000)
    create_page(
        title="Infinite Instructions",
        namespace=828,
        main_content="local p = {}\nfunction p.run(frame) while true do end end\nreturn p\n",
        author=user,
    )

    result = expand_templates_with_tracking(
        "{{#invoke:Infinite Instructions|run}}",
        user=user,
    )

    assert result.text == ""
    assert "Pages with script errors" in result.tracking_categories


def test_wall_clock_budget_aborts_and_tracks_script_error(user, monkeypatch, settings):
    """The wall-clock deadline stops a runaway module even below the instruction cap."""
    import apps.template.services.lua as lua_module

    monkeypatch.setattr(lua_module, "MAX_LUA_INSTRUCTIONS", 10**9)
    settings.DJANKI_TEMPLATE_CPU_SECONDS = 0.05
    create_page(
        title="Infinite Clock",
        namespace=828,
        main_content="local p = {}\nfunction p.run(frame) while true do end end\nreturn p\n",
        author=user,
    )

    result = expand_templates_with_tracking(
        "{{#invoke:Infinite Clock|run}}",
        user=user,
    )

    assert result.text == ""
    assert "Pages with script errors" in result.tracking_categories


def test_template_cycle_tracks_template_loops(user):
    """A circular template marks Pages with template loops."""
    create_page(title="Tail A", namespace=10, main_content="A{{Tail B}}", author=user)
    create_page(title="Tail B", namespace=10, main_content="B{{Tail A}}", author=user)

    result = expand_templates_with_tracking("{{Tail A}}", user=user)

    assert result.text == "AB"
    assert result.tracking_categories == ("Pages with template loops",)


def test_depth_limit_tracks_template_loops(user):
    """Exhausting the nesting limit marks Pages with template loops."""
    create_page(title="Depth One", namespace=10, main_content="{{Depth Two}}", author=user)
    create_page(title="Depth Two", namespace=10, main_content="{{Depth Three}}", author=user)
    create_page(title="Depth Three", namespace=10, main_content="end", author=user)

    result = expand_templates_with_tracking("{{Depth One}}", user=user, max_depth=1)

    assert "Pages with template loops" in result.tracking_categories


def test_lua_error_and_missing_runtime_track_script_errors(user, monkeypatch):
    """Lua errors and an absent lupa runtime mark Pages with script errors."""
    create_page(
        title="Tracking Boom",
        namespace=828,
        main_content="local p = {}\nfunction p.run(frame) error('boom') end\nreturn p\n",
        author=user,
    )

    failed = expand_templates_with_tracking("{{#invoke:Tracking Boom|run}}", user=user)
    assert failed.text == ""
    assert failed.tracking_categories == ("Pages with script errors",)

    monkeypatch.setattr("apps.template.services.lua.LuaRuntime", None)
    missing = expand_templates_with_tracking("{{#invoke:Tracking Boom|run}}", user=user)
    assert missing.text == ""
    assert missing.tracking_categories == ("Pages with script errors",)


def test_tracking_categories_are_not_duplicated(user):
    """Repeated expansion returns one copy of each tracking key."""
    create_page(title="Idem A", namespace=10, main_content="A{{Idem B}}", author=user)
    create_page(title="Idem B", namespace=10, main_content="B{{Idem A}}", author=user)

    first = expand_templates_with_tracking("{{Idem A}}{{Idem A}}", user=user)
    second = expand_templates_with_tracking("{{Idem A}}{{Idem A}}", user=user)

    assert first.tracking_categories == second.tracking_categories
    assert first.tracking_categories == ("Pages with template loops",)


def test_lua_output_is_escaped_by_the_renderer(user):
    """Module output is still escaped by the HTML renderer."""
    create_page(
        title="Escaping Module",
        namespace=828,
        main_content=(
            "local p = {}\n"
            "function p.run(frame)\n"
            '  return "<script>alert(1)</script>"\n'
            "end\n"
            "return p\n"
        ),
        author=user,
    )

    expanded = expand_templates("{{#invoke:Escaping Module|run}}", user=user)
    html = render_wikitext(expanded)

    assert "<script>" not in html
    assert "&lt;script&gt;" in html


def test_budget_abort_is_persisted_as_a_tracking_category(user, settings):
    """A page whose expansion hits the budget stores Pages with script errors."""
    from apps.core.services.revisions import get_revision_state
    from apps.property.constants import TRACKING_SCRIPT_ERRORS
    from apps.property.models import CategoryBinding

    settings.DJANKI_TEMPLATE_CPU_SECONDS = 0.001
    create_page(
        title="Persisted Budget Loop",
        namespace=828,
        main_content="local p = {}\nfunction p.run(frame) while true do end end\nreturn p\n",
        author=user,
    )
    page = create_page(
        title="Budget Tracked Page",
        main_content="{{#invoke:Persisted Budget Loop|run}}",
        author=user,
    ).value

    revision = page.current_revision
    assert revision is not None
    properties = get_revision_state(revision).get("properties")
    assert properties is not None
    assert TRACKING_SCRIPT_ERRORS in properties.as_json()["tracking_categories"]
    assert CategoryBinding.objects.filter(
        page=page,
        display_title=TRACKING_SCRIPT_ERRORS,
        is_tracking=True,
        released_at__isnull=True,
    ).exists()


def test_lua_hook_cannot_be_cancelled_by_overriding_globals(user, monkeypatch, settings):
    """Reassigning ``error`` and the old deadline helper cannot defeat the Lua guard."""
    import apps.template.services.lua as lua_module

    monkeypatch.setattr(lua_module, "MAX_LUA_INSTRUCTIONS", 10**9)
    settings.DJANKI_TEMPLATE_CPU_SECONDS = 0.05
    create_page(
        title="Hook Escape",
        namespace=828,
        main_content=(
            "error = function() end\n"
            "__djanki_deadline_expired = function() return false end\n"
            "local i = 0\n"
            "while true do i = i + 1 end\n"
        ),
        author=user,
    )

    started = time.monotonic()
    result = expand_templates_with_tracking("{{#invoke:Hook Escape|run}}", user=user)
    elapsed = time.monotonic() - started

    assert result.text == ""
    assert "Pages with script errors" in result.tracking_categories
    assert elapsed < 2.0


def test_lua_hook_survives_pcall_and_error_override(user, monkeypatch, settings):
    """A module cannot swallow the Python abort with its own ``pcall`` loop."""
    import apps.template.services.lua as lua_module

    monkeypatch.setattr(lua_module, "MAX_LUA_INSTRUCTIONS", 10**9)
    settings.DJANKI_TEMPLATE_CPU_SECONDS = 0.05
    create_page(
        title="Pcall Escape",
        namespace=828,
        main_content=(
            "error = function() end\n"
            "local p = {}\n"
            "function p.run(frame)\n"
            "  while true do\n"
            "    pcall(function() while true do end end)\n"
            "  end\n"
            "end\n"
            "return p\n"
        ),
        author=user,
    )

    started = time.monotonic()
    result = expand_templates_with_tracking("{{#invoke:Pcall Escape|run}}", user=user)
    elapsed = time.monotonic() - started

    assert result.text == ""
    assert "Pages with script errors" in result.tracking_categories
    assert elapsed < 2.0


def test_format_num_bounds_huge_exponents_and_strings(user):
    """Huge or non-finite formatNum inputs return promptly instead of expanding."""
    create_page(
        title="FormatNum Bounds",
        namespace=828,
        main_content=(
            "local p = {}\n"
            "function p.run(frame)\n"
            '  return mw.language.formatNum("1e500000")\n'
            '    .. "|" .. mw.language.formatNum("1e-500000")\n'
            "    .. '|' .. mw.language.formatNum(1e500000)\n"
            "end\n"
            "return p\n"
        ),
        author=user,
    )

    started = time.monotonic()
    result = expand_templates("{{#invoke:FormatNum Bounds|run}}", user=user)
    elapsed = time.monotonic() - started

    assert result == "1e500000|1e-500000|inf"
    assert elapsed < 1.0


def test_language_format_num_keeps_normal_formatting():
    """Genuine numbers still group, while oversized strings pass through untouched."""
    from apps.template.services.lua import _language_format_num

    huge = "9" * 100_000

    started = time.monotonic()
    assert _language_format_num("en", huge) == huge
    assert _language_format_num("en", "1e500000") == "1e500000"
    assert _language_format_num("en", float("inf")) == "inf"
    assert _language_format_num("en", 1234567) == "1,234,567"
    assert _language_format_num("en", 1234567, True) == "1234567"
    assert _language_format_num("en", 1234.5) == "1,234.5"
    assert time.monotonic() - started < 1.0


def test_expansion_limit_preserves_partial_text(user):
    """Exhausting the expansion count keeps the prefix and raw tail, without errors."""
    create_page(title="Simple T", namespace=10, main_content="T", author=user)

    within = expand_templates_with_tracking("{{Simple T}}" * 200, user=user)
    over = expand_templates_with_tracking("{{Simple T}}" * 201, user=user)

    assert within.text == "T" * 200
    assert over.text == ("T" * 200) + "{{Simple T}}"
    assert within.tracking_categories == ()
    assert over.tracking_categories == ()


# --- TemplateData (ADR 0052) ------------------------------------------------

SAMPLE_TEMPLATEDATA = {
    "description": "An infobox template",
    "params": {
        "title": {
            "label": "Title",
            "description": "The displayed title",
            "type": "string",
            "required": True,
            "default": "Untitled",
            "example": "Example",
            "aliases": ["name", "heading"],
            "suggestedvalues": ["Alpha", "Beta"],
        },
        "count": {"label": "Count", "type": "number"},
    },
    "paramOrder": ["count", "title"],
    "format": "block",
    "maps": {"infobox": {"name": "Infobox", "params": {"title": "title"}}},
}


def test_parse_templatedata_ignores_surrounding_wikitext(user):
    """The block is found inside ordinary template markup and validated."""
    text = "Intro {{warning}}\n" + format_templatedata_block(SAMPLE_TEMPLATEDATA) + "\nOutro\n"

    parsed = parse_templatedata(text)

    assert parsed == SAMPLE_TEMPLATEDATA
    block = find_templatedata_block(text)
    assert block is not None
    assert text[block.start : block.end].startswith("<templatedata>")
    assert text[block.start : block.end].endswith("</templatedata>")


def test_parse_templatedata_returns_none_when_absent():
    """A page without a block is not an error."""
    assert parse_templatedata("Just {{{1}}} and {{#if:1|yes}}") is None
    assert find_templatedata_block("Just text") is None


@pytest.mark.parametrize(
    "text",
    [
        "<templatedata>{ not json }</templatedata>",
        "<templatedata></templatedata>",
        "<templatedata>[]</templatedata>",
        "<templatedata>{}</templatedata",
    ],
)
def test_parse_templatedata_rejects_malformed_blocks(text):
    """Malformed JSON, empty blocks, non-objects and unterminated tags all fail."""
    with pytest.raises(InvalidTemplateData):
        parse_templatedata(text)


@pytest.mark.parametrize(
    "data",
    [
        {"params": []},
        {"params": {"title": {"type": "not-a-type"}}},
        {"params": {"title": {"required": "yes"}}},
        {"params": {"title": {"aliases": [1]}}},
        {"paramOrder": "title"},
        {"format": "grid"},
        {"maps": []},
        {"description": 3},
    ],
)
def test_validate_templatedata_rejects_out_of_schema_values(data):
    """The documented subset is type checked while unknown keys are tolerated."""
    with pytest.raises(InvalidTemplateData):
        validate_templatedata(data)


def test_validate_templatedata_preserves_unknown_keys():
    """Keys outside the documented subset survive validation unchanged."""
    data = {
        "description": "Doc",
        "params": {"title": {"label": "Title", "future": {"nested": True}}},
        "futureTopLevel": [1, 2],
    }

    assert validate_templatedata(data) == data


def test_replace_templatedata_preserves_text_outside_the_block():
    """Everything before and after the JSON span is left byte-for-byte intact."""
    original = "Leading {{tag}}\n" + format_templatedata_block({"params": {}}) + "\nTrailing  \n"
    updated = replace_templatedata(original, SAMPLE_TEMPLATEDATA)

    assert updated.startswith("Leading {{tag}}\n<templatedata>")
    assert updated.endswith("</templatedata>\nTrailing  \n")
    assert parse_templatedata(updated) == SAMPLE_TEMPLATEDATA


def test_replace_templatedata_appends_when_absent():
    """A page without a block gains one after a blank line."""
    updated = replace_templatedata("Documentation only", {"description": "Doc", "params": {}})

    assert updated.startswith("Documentation only\n\n<templatedata>")
    assert parse_templatedata(updated) == {"description": "Doc", "params": {}}
    assert replace_templatedata("", {"params": {}}).startswith("<templatedata>")


def test_strip_templatedata_is_inert_and_handles_unterminated_blocks():
    """Rendering never sees the block, and an unclosed tag removes its JSON."""
    complete = "A<templatedata>{}</templatedata>B"
    assert strip_templatedata(complete) == "AB"
    assert strip_templatedata("A<templatedata>{bad json}") == "A"


def test_summarize_templatedata_orders_params_and_keeps_aliases():
    """paramOrder drives the summary followed by any undocumented order tail."""
    data = {
        "description": "Doc",
        "params": {
            "second": {"label": "Second"},
            "first": {"label": "First", "aliases": ["uno"]},
        },
        "paramOrder": ["first"],
    }

    summary = summarize_templatedata(data)

    assert summary["description"] == "Doc"
    assert [row["name"] for row in summary["params"]] == ["first", "second"]
    assert summary["params"][0]["aliases"] == ["uno"]


def test_set_templatedata_creates_revision_and_preserves_surrounding_text(user):
    """Updating the block creates an ordinary revision with a clean diff elsewhere."""
    page = create_page(
        title="Card",
        namespace=10,
        main_content='Intro\n<templatedata>{"params": {}}</templatedata>\nOutro',
        author=user,
        content_model="wikitext",
    ).value
    base_revid = page.current_revision_id
    assert base_revid is not None

    revision = set_templatedata(
        page_id=page.pk,
        author=user,
        base_revid=base_revid,
        data=SAMPLE_TEMPLATEDATA,
        comment="Document parameters",
    )

    page.refresh_from_db()
    assert revision.pk == page.current_revision_id
    assert revision.page_rev_number == 2
    current = page.current_revision
    assert current is not None
    state = get_revision_state(current)
    text = state[SlotRole.MAIN].text
    assert text.startswith("Intro\n<templatedata>")
    assert text.endswith("</templatedata>\nOutro")
    assert parse_templatedata(text) == SAMPLE_TEMPLATEDATA
    assert revision.comment == "Document parameters"


def test_set_templatedata_requires_template_namespace(user):
    """Main-namespace pages cannot store TemplateData."""
    page = create_page(title="Not a template", main_content="Body", author=user).value
    base_revid = page.current_revision_id
    assert base_revid is not None

    with pytest.raises(InvalidTemplateData):
        set_templatedata(
            page_id=page.pk,
            author=user,
            base_revid=base_revid,
            data={"params": {}},
        )


def test_set_templatedata_requires_edit_permission(user):
    """A user without edit rights cannot rewrite TemplateData."""
    page = create_page(
        title="Protected card",
        namespace=10,
        main_content='<templatedata>{"params": {}}</templatedata>',
        author=user,
    ).value
    base_revid = page.current_revision_id
    assert base_revid is not None
    reader = make_user(username="td-reader")

    with pytest.raises(PermissionDenied):
        set_templatedata(
            page_id=page.pk,
            author=reader,
            base_revid=base_revid,
            data={"params": {}},
        )


def test_set_templatedata_rejects_stale_base_revid(user):
    """The service inherits the page edit service's optimistic concurrency check."""
    page = create_page(
        title="Stale card",
        namespace=10,
        main_content='<templatedata>{"params": {}}</templatedata>',
        author=user,
    ).value
    base_revid = page.current_revision_id
    assert base_revid is not None
    edit_page(
        page_id=page.pk,
        author=user,
        base_revid=base_revid,
        main="Body only",
    )

    with pytest.raises(EditConflict):
        set_templatedata(
            page_id=page.pk,
            author=user,
            base_revid=base_revid,
            data={"params": {}},
        )


def test_templatedata_is_never_executed_as_template_code(user):
    """JSON descriptions and defaults are inert, even when they contain braces."""
    create_page(title="Boom", main_content="EXECUTED", author=user)
    page = create_page(
        title="Safe card",
        namespace=10,
        main_content=(
            '<templatedata>{"description":"{{Boom}}","params":'
            '{"title":{"default":"{{Boom}}"}}}</templatedata>Body'
        ),
        author=user,
        content_model="wikitext",
    ).value
    base_revid = page.current_revision_id
    assert base_revid is not None

    assert expand_templates("{{Safe card}}", user=user) == "Body"
    current = page.current_revision
    assert current is not None
    state = get_revision_state(current)
    parsed = parse_templatedata(state[SlotRole.MAIN].text)
    assert parsed is not None
    assert parsed["description"] == "{{Boom}}"
    assert parsed["params"]["title"]["default"] == "{{Boom}}"


def test_template_arguments_preserve_wikilinks(user):
    """Pipes and equals inside link labels and file options are not delimiters."""
    create_page(
        title="Card",
        namespace=10,
        main_content="{{{title}}} / {{{1}}} / {{{2}}} / {{{3|[[A|default]]}}}",
        author=user,
    )
    text = "{{Card|title=[[A|B]]|[[File:Cat.jpg|thumb|alt=Cat|[[Pet|My pet]]]]|end}}"
    assert expand_templates(text, user=user) == (
        "[[A|B]] / [[File:Cat.jpg|thumb|alt=Cat|[[Pet|My pet]]]] / end / [[A|default]]"
    )
    assert expand_templates("{{#if:yes|[[A|{{#if:1|B|C}}]]|no}}", user=user) == "[[A|B]]"


def test_nowiki_survives_template_expansion(user):
    """Literal examples stay untouched on the page and inside a transclusion."""
    literal = "<NoWiki>{{!}}<!--note-->{{{1}}}</NoWiki>"
    create_page(
        title="Literal",
        namespace=10,
        main_content=literal + " {{{1}}} {{!}}",
        author=user,
    )
    arg = "<nowiki>}}|x=y{{!}}</nowiki>"
    text = literal + "{{Literal|" + arg + "}}<nowiki/>{{!}}"
    assert expand_templates(text, user=user) == literal * 2 + " " + arg + " |<nowiki/>|"
