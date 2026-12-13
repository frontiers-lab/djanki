"""Tests for MediaWiki-namespace interface messages and site assets."""

from __future__ import annotations

import pytest
from django.contrib.auth.models import Group
from django.template import Context, Template
from django.urls import reverse
from django.utils import translation

from apps.core.exceptions import PermissionDenied
from apps.core.namespaces import MEDIAWIKI
from apps.core.permissions import can
from apps.core.services.moves import move_page
from apps.core.services.pages import delete_page, edit_page, restore_page, suppress_revision
from apps.interface.models import InterfaceMessage
from apps.interface.services.catalog import message_catalog
from apps.interface.services.messages import (
    clear_interface_cache,
    resolve_interface_text,
    site_asset,
)
from apps.interface.services.projection import (
    rebuild_interface_messages,
    split_message_title,
)
from apps.search.services.index import search_documents
from common.hooks import hook_registry
from tests.factories import make_page, make_user

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _fresh_message_cache():
    """Isolate the process-wide interface cache between tests."""
    clear_interface_cache()
    yield
    clear_interface_cache()


def _member(group_name: str, username: str):
    """Create a user and add them to a seeded group."""
    user = make_user(username=username)
    user.groups.add(Group.objects.get(name=group_name))
    return user


def _interface_admin(username: str = "interface-admin-user"):
    """Return a user holding the interface-admin group."""
    return _member("interface-admin", username)


def _base_revid(page) -> int:
    """Return a page's current revid, asserting the factory invariants."""
    revid = page.current_revision_id
    assert revid is not None
    return revid


def test_default_resolution_uses_the_registry_then_the_key():
    """An un-overridden key falls back to its English default and then itself."""
    assert resolve_interface_text("Edit") == "Edit"
    assert resolve_interface_text("no.such.key") == "no.such.key"


def test_mediawiki_page_overrides_and_language_fallback():
    """Site-default and language pages resolve in specificity order."""
    admin = _interface_admin()
    make_page(title="Edit", namespace=MEDIAWIKI, main="Bearbeiten", author=admin)
    make_page(title="Edit/zh-hans", namespace=MEDIAWIKI, main="编辑", author=admin)

    assert resolve_interface_text("Edit", language="en") == "Bearbeiten"
    assert resolve_interface_text("Edit", language="zh-hans") == "编辑"
    assert resolve_interface_text("Edit", language="zh") == "编辑"


def test_override_edit_invalidates_the_cache():
    """A new revision becomes visible without restarting the process."""
    admin = _interface_admin()
    page = make_page(title="History", namespace=MEDIAWIKI, main="Old", author=admin)
    assert resolve_interface_text("History", language="en") == "Old"

    edit_page(
        page_id=page.pk,
        author=admin,
        base_revid=_base_revid(page),
        main="New",
    )
    assert resolve_interface_text("History", language="en") == "New"


def test_parameter_interpolation_supports_both_placeholder_styles():
    """Django-style and MediaWiki-style placeholders both work."""
    admin = _interface_admin()
    make_page(
        title="Revision %(rev)s",
        namespace=MEDIAWIKI,
        main="修订 %(rev)s",
        author=admin,
    )
    make_page(title="Hello $1", namespace=MEDIAWIKI, main="你好 $1", author=admin)

    assert resolve_interface_text("Revision %(rev)s", params={"rev": 5}) == "修订 5"
    assert resolve_interface_text("Hello $1", params={"name": "世界"}) == "你好 世界"


def test_interface_pages_require_the_interface_right():
    """Editing and creating interface pages needs edit_interface, not just edit."""
    editor = _member("user", "ordinary-editor")
    admin = _interface_admin("trusted-interface-admin")
    page = make_page(title="Search", namespace=MEDIAWIKI, main="Search", author=admin)

    assert can(editor, "edit", page) is False
    with pytest.raises(PermissionDenied):
        edit_page(page_id=page.pk, author=editor, base_revid=_base_revid(page), main="x")
    with pytest.raises(PermissionDenied):
        make_page(title="Blocked", namespace=MEDIAWIKI, main="x", author=editor)

    assert can(admin, "edit", page) is True


def test_projection_tracks_create_edit_delete_and_restore():
    """The InterfaceMessage projection follows the page lifecycle."""
    admin = make_user(username="lifecycle-admin", superuser=True, is_staff=True)
    page = make_page(title="Watch", namespace=MEDIAWIKI, main="Watch", author=admin)
    row = InterfaceMessage.objects.get(key="Watch", language="")
    assert row.text == "Watch"

    revision = edit_page(
        page_id=page.pk,
        author=admin,
        base_revid=_base_revid(page),
        main="Keep an eye",
    ).value
    row.refresh_from_db()
    assert row.text == "Keep an eye"
    assert row.source_revision_id == revision.pk

    delete_page(page_id=page.pk, author=admin, base_revid=revision.pk)
    assert not InterfaceMessage.objects.filter(key="Watch").exists()

    page.refresh_from_db()
    current = page.current_revision_id
    assert current is not None
    restore_page(page_id=page.pk, author=admin, base_revid=current)
    assert InterfaceMessage.objects.get(key="Watch").text == "Keep an eye"


def test_split_message_title_only_treats_configured_languages_as_languages():
    """A slash in a key is preserved unless the suffix is a real language."""
    assert split_message_title("Edit/zh-hans") == ("Edit", "zh-hans")
    assert split_message_title("Edit/zh") == ("Edit", "zh")
    assert split_message_title("Foo/bar") == ("Foo/bar", "")


def test_template_tag_escapes_values_and_supports_assignment():
    """The tag interpolates, escapes and can assign to a context variable."""
    admin = _interface_admin()
    make_page(
        title="Greeting %(name)s",
        namespace=MEDIAWIKI,
        main="Hello %(name)s",
        author=admin,
    )
    template = Template(
        "{% load interface_tags %}"
        "{% ui 'Greeting %(name)s' name=who %}|"
        "{% ui 'Edit' as label %}[{{ label }}]"
    )
    rendered = template.render(Context({"who": "<b>world</b>"}))

    assert "Hello &lt;b&gt;world&lt;/b&gt;" in rendered
    assert "[Edit]" in rendered


def test_mediawiki_special_alias_redirects(client):
    """``/wiki/Special:AllMessages`` reaches the catalogue like MediaWiki's page."""
    response = client.get("/wiki/Special:AllMessages")
    assert response.status_code == 302
    assert response.url == reverse("wiki-special-all-messages")


def test_all_messages_page_lists_override_and_edits(client):
    """Special:AllMessages shows overrides and links to the source page."""
    admin = _interface_admin()
    client.force_login(admin)
    make_page(title="Edit", namespace=MEDIAWIKI, main="Bearbeiten", author=admin)

    response = client.get(reverse("wiki-special-all-messages"), {"q": "Edit"})

    assert response.status_code == 200
    assert b"Bearbeiten" in response.content
    # The source chip names the canonical namespace, not the legacy alias.
    assert b'<span class="chip">Djanki:Edit</span>' in response.content


def test_djanki_prefix_creates_an_interface_override():
    """A ``Djanki:<key>`` page parses to namespace 8 and resolves the key."""
    admin = _interface_admin("djanki-prefix-admin")
    page = make_page(title="Djanki:Djanki label", main="Start", author=admin)

    assert page.namespace == MEDIAWIKI
    assert resolve_interface_text("Djanki label") == "Start"


def test_legacy_mediawiki_prefix_still_overrides_without_migration():
    """A page stored under the legacy prefix keeps projecting to the same key."""
    admin = _interface_admin("legacy-prefix-admin")
    page = make_page(title="MediaWiki:Legacy label", main="Alt", author=admin)

    assert page.namespace == MEDIAWIKI
    assert page.primary_title == "Legacy label"
    assert resolve_interface_text("Legacy label") == "Alt"


def test_site_assets_are_injected_into_the_page_shell(client, user):
    """MediaWiki:Common.css and Common.js become style and script blocks."""
    make_page(title="Common.css", namespace=MEDIAWIKI, main="body{color:red}", author=user)
    make_page(title="Common.js", namespace=MEDIAWIKI, main="window.siteReady=true;", author=user)
    make_page(title="Home", main="Welcome", author=user)

    response = client.get(reverse("wiki-page", kwargs={"title": "Home"}))

    assert response.status_code == 200
    assert b"<style>body{color:red}</style>" in response.content
    assert b"<script>window.siteReady=true;</script>" in response.content
    assert site_asset("Common.css") == "body{color:red}"


def test_site_assets_resolve_through_djanki_titles(client, user):
    """``Djanki:Common.css``/``Common.js`` pages drive the injected assets."""
    make_page(title="Djanki:Common.css", main="body{background:blue}", author=user)
    make_page(title="Djanki:Common.js", main="window.djanki=true;", author=user)
    make_page(title="Home", main="Welcome", author=user)

    response = client.get(reverse("wiki-page", kwargs={"title": "Home"}))

    assert response.status_code == 200
    assert b"<style>body{background:blue}</style>" in response.content
    assert b"<script>window.djanki=true;</script>" in response.content
    assert site_asset("Common.css") == "body{background:blue}"


def test_form_labels_use_the_same_overrides():
    """``ui_lazy`` makes form labels customizable without import-time lookups."""
    admin = _interface_admin()
    make_page(title="Page content", namespace=MEDIAWIKI, main="Body", author=admin)

    from apps.webui.forms import EditPageForm

    assert str(EditPageForm().fields["main"].label) == "Body"


def test_search_excludes_interface_pages(user):
    """Interface configuration does not leak into content search."""
    make_page(
        title="Search note", namespace=MEDIAWIKI, main="needle-only-in-interface", author=user
    )

    assert not search_documents(query="needle-only-in-interface", user=user).exists()


def test_site_assets_ignore_language_subpages():
    """Site CSS/JS stay language-neutral even if a language subpage exists."""
    admin = _interface_admin("asset-admin")
    make_page(title="Common.css", namespace=MEDIAWIKI, main="base{}", author=admin)
    make_page(title="Common.css/zh-hans", namespace=MEDIAWIKI, main="zh{}", author=admin)

    with translation.override("zh-hans"):
        assert site_asset("Common.css") == "base{}"
    with translation.override("en"):
        assert site_asset("Common.css") == "base{}"


def test_catalog_uses_the_same_language_fallback_chain():
    """The catalogue shows the text a reader actually resolves, including base tags."""
    admin = _interface_admin("catalog-admin")
    make_page(title="Edit", namespace=MEDIAWIKI, main="site-edit", author=admin)
    make_page(title="Edit/zh", namespace=MEDIAWIKI, main="zh-edit", author=admin)

    row = next(row for row in message_catalog(language="zh-hans") if row["key"] == "Edit")

    assert resolve_interface_text("Edit", language="zh-hans") == "zh-edit"
    assert row["text"] == "zh-edit"
    assert row["source_language"] == "zh"


def test_suppressing_the_current_revision_removes_the_override():
    """A suppressed interface revision stops supplying labels and site assets."""
    admin = make_user(username="suppression-admin", superuser=True, is_staff=True)
    page = make_page(title="Common.js", namespace=MEDIAWIKI, main="alert(1)", author=admin)
    assert site_asset("Common.js") == "alert(1)"

    suppress_revision(revision_id=_base_revid(page), author=admin, suppressed=True)

    assert site_asset("Common.js") == ""
    assert not InterfaceMessage.objects.filter(page=page).exists()

    page.refresh_from_db()
    suppress_revision(revision_id=_base_revid(page), author=admin, suppressed=False)

    assert site_asset("Common.js") == "alert(1)"


def test_moving_an_interface_page_does_not_project_redirect_markup():
    """The redirect left at the old title is not treated as message text."""
    admin = _interface_admin("move-admin")
    page = make_page(title="Edit", namespace=MEDIAWIKI, main="Bearbeiten", author=admin)

    move_page(
        page_id=page.pk,
        new_title="Edit label",
        author=admin,
        base_revid=_base_revid(page),
    )

    assert not InterfaceMessage.objects.filter(key="Edit").exists()
    assert InterfaceMessage.objects.get(key="Edit label").text == "Bearbeiten"
    assert resolve_interface_text("Edit") == "Edit"


def test_rebuild_reports_and_repairs_projection_drift():
    """``rebuild_interface_messages`` detects and repairs a missing row."""
    admin = _interface_admin("rebuild-admin")
    make_page(title="Home label", namespace=MEDIAWIKI, main="Start", author=admin)
    make_page(title="Search label", namespace=MEDIAWIKI, main="Find", author=admin)

    assert rebuild_interface_messages(check_only=True) == 0
    InterfaceMessage.objects.filter(key="Home label").delete()
    assert rebuild_interface_messages(check_only=True) == 1

    assert rebuild_interface_messages() == 1
    assert rebuild_interface_messages(check_only=True) == 0
    assert InterfaceMessage.objects.get(key="Home label").text == "Start"


def test_generated_registry_is_fresh():
    """A template or form key change must regenerate the checked-in registry."""
    from apps.interface.management.commands.extract_interface_messages import (
        extract_messages,
    )
    from apps.interface.services.messages import message_defaults

    assert extract_messages() == message_defaults()


def test_interface_text_filter_runs_after_resolution():
    """Plugins can transform resolved messages through the filter contract."""

    def shout(value, **_):
        """Uppercase the resolved message."""
        return str(value).upper()

    hook_registry.register("interface.text", "test.shout", shout, plugin="test")
    try:
        assert resolve_interface_text("Edit") == "EDIT"
    finally:
        hook_registry.unregister("interface.text", "test.shout")
