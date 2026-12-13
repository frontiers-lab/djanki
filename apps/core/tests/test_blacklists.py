"""Title and spam blacklist enforcement in the core write services."""

import pytest
from django.test import override_settings

from apps.core.exceptions import SpamDetected, TitleBlacklisted
from apps.core.services.content import copy_properties, default_properties
from apps.core.services.moves import move_page
from apps.core.services.pages import create_page, edit_page

pytestmark = pytest.mark.django_db


def _properties(title: str, aliases: list[str] | None = None) -> dict:
    """Return a standard properties object with optional aliases."""
    properties = copy_properties(default_properties(title))
    properties["titles"]["aliases"] = aliases or []
    return properties


@override_settings(DJANKI_TITLE_BLACKLIST=r"^spam")
def test_allowed_title_is_created(user):
    """A title outside every pattern is created normally."""
    page = create_page(title="Good Page", main_content="Body", author=user).value

    assert page.primary_title == "Good Page"


@override_settings(DJANKI_TITLE_BLACKLIST=r"^spam")
def test_blocked_title_rejected_on_create(user):
    """A matching title raises the dedicated domain error with a stable code."""
    with pytest.raises(TitleBlacklisted) as excinfo:
        create_page(title="Spam Page", main_content="Body", author=user)

    assert excinfo.value.code == "title_blacklisted"
    assert excinfo.value.details == {"title": "Spam Page"}


@override_settings(DJANKI_TITLE_BLACKLIST=r"^spam")
def test_title_matching_is_case_insensitive(user):
    """Patterns are compiled with ``re.IGNORECASE``."""
    with pytest.raises(TitleBlacklisted):
        create_page(title="SPAM PAGE", main_content="Body", author=user)


@override_settings(DJANKI_TITLE_BLACKLIST=r"^user:bad")
def test_namespace_prefix_is_matched(user):
    """The checked value is the namespace-prefixed full title."""
    with pytest.raises(TitleBlacklisted):
        create_page(title="BadActor", namespace=2, main_content="Body", author=user)

    page = create_page(title="BadActor", main_content="Body", author=user).value
    assert page.primary_title == "BadActor"


@override_settings(DJANKI_TITLE_BLACKLIST=r"^blocked-alias$")
def test_blocked_alias_rejected(user):
    """Aliases are validated with the same patterns as the primary title."""
    with pytest.raises(TitleBlacklisted):
        create_page(
            title="Harmless",
            main_content="Body",
            properties=_properties("Harmless", aliases=["Blocked-Alias"]),
            author=user,
        )


@override_settings(DJANKI_TITLE_BLACKLIST=r"^spam")
def test_blocked_title_rejected_on_move(user):
    """A move to a blacklisted title leaves the page untouched."""
    page = create_page(title="Original", main_content="Body", author=user).value
    base_revid = page.current_revision_id
    assert base_revid is not None

    with pytest.raises(TitleBlacklisted):
        move_page(
            page_id=page.pk,
            new_title="Spam Moved",
            author=user,
            base_revid=base_revid,
        )

    page.refresh_from_db()
    assert page.primary_title == "Original"


@override_settings(DJANKI_SPAM_BLACKLIST=r"evil\.example")
def test_markdown_link_to_blocked_url_rejected_on_create(user):
    """A Markdown link target is scanned before the page is written."""
    with pytest.raises(SpamDetected) as excinfo:
        create_page(
            title="Spam Link",
            main_content="See [offer](https://evil.example/offer).",
            author=user,
        )

    assert excinfo.value.code == "spam_detected"
    assert excinfo.value.details == {"url": "https://evil.example/offer"}


@override_settings(DJANKI_SPAM_BLACKLIST=r"evil\.example")
def test_bare_url_rejected_on_create(user):
    """Bare http(s) URLs are scanned, not only link syntax."""
    with pytest.raises(SpamDetected):
        create_page(
            title="Bare Link",
            main_content="Visit https://evil.example now.",
            author=user,
        )


@override_settings(DJANKI_SPAM_BLACKLIST=r"evil\.example")
def test_wikitext_external_link_rejected(user):
    """Wikitext ``[url label]`` targets are scanned."""
    with pytest.raises(SpamDetected):
        create_page(
            title="Wiki Spam",
            main_content="[https://evil.example offer]",
            author=user,
            content_model="wikitext",
        )


@override_settings(DJANKI_SPAM_BLACKLIST=r"evil\.example")
def test_allowed_urls_and_internal_links_pass(user):
    """Unrelated external URLs and internal links are not blocked."""
    page = create_page(
        title="Fine Links",
        main_content="[docs](https://good.example/docs) and [[Some Page]]",
        author=user,
    ).value

    assert page.primary_title == "Fine Links"


@override_settings(DJANKI_SPAM_BLACKLIST=r"evil\.example")
def test_blocked_url_rejected_on_edit_without_writing(user):
    """An edit carrying a blocked URL fails before a revision is written."""
    page = create_page(title="Editable", main_content="Clean", author=user).value
    base_revid = page.current_revision_id
    assert base_revid is not None
    revisions_before = page.revisions.count()

    with pytest.raises(SpamDetected):
        edit_page(
            page_id=page.pk,
            author=user,
            base_revid=base_revid,
            main="[bad](https://evil.example/path)",
        )

    page.refresh_from_db()
    assert page.current_revision_id == base_revid
    assert page.revisions.count() == revisions_before


@override_settings(
    DJANKI_TITLE_BLACKLIST="",
    DJANKI_USERNAME_BLACKLIST="",
    DJANKI_SPAM_BLACKLIST="",
)
def test_empty_configuration_is_a_no_op(user):
    """Empty settings accept the same titles and URLs that patterns would block."""
    page = create_page(
        title="Spam Page",
        main_content="[bad](https://evil.example/path)",
        author=user,
    ).value

    assert page.primary_title == "Spam Page"
