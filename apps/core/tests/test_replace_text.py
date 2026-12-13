"""Tests for bulk literal and regular-expression replacement (ADR 0066)."""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission

from apps.core.exceptions import PermissionDenied
from apps.core.models.revision import Revision
from apps.core.models.tag import RevisionTag
from apps.core.services.pages import edit_page, protect_page
from apps.core.services.replace_text import (
    SKIP_PERMISSION,
    SKIP_TOO_MANY,
    STATUS_FAILED,
    STATUS_SKIPPED,
    STATUS_UPDATED,
    apply_replacements,
    preview_text,
    replace_text,
)
from apps.special.models import OperationLog
from tests.factories import make_page, make_user

pytestmark = pytest.mark.django_db
User = get_user_model()


def _editor(username: str = "replace-editor"):
    """Return an account that may edit pages but is not a sysop."""
    account = make_user(username=username)
    account.user_permissions.add(
        Permission.objects.get(content_type__app_label="core", codename="edit_page")
    )
    return User.objects.get(pk=account.pk)


def test_literal_replacement_updates_text_summary_and_tags(user):
    """A literal search rewrites every occurrence and records the edit summary/tag."""
    page = make_page(title="Replace Literal", main="hello world hello", author=user)

    result = replace_text(
        search="hello",
        replacement="hi",
        performer=user,
        summary="replace hello",
        tags=["mw-replace"],
    )

    assert result.updated_count == 1
    assert result.failed_count == 0
    assert result.match_count == 2
    page.refresh_from_db()
    assert page.latest_slots["main"].text == "hi world hi"
    revision = page.current_revision
    assert revision is not None
    assert revision.comment == "replace hello"
    assert RevisionTag.objects.filter(revision=revision, tag__name="mw-replace").exists()


def test_literal_search_does_not_interpret_regex_metacharacters(user):
    """Literal mode matches the exact string, not a regular expression."""
    page = make_page(title="Replace Literal Meta", main="a.b axb", author=user)

    replace_text(search="a.b", replacement="Z", performer=user)

    page.refresh_from_db()
    assert page.latest_slots["main"].text == "Z axb"


def test_regex_replacement_supports_backreferences(user):
    """Regex mode expands backreferences in the replacement template."""
    page = make_page(title="Replace Regex", main="foo1 foo2", author=user)

    replace_text(
        search=r"foo(\d)",
        replacement=r"bar\1",
        performer=user,
        regex=True,
    )

    page.refresh_from_db()
    assert page.latest_slots["main"].text == "bar1 bar2"


def test_case_sensitivity_changes_which_occurrences_match(user):
    """The same search matches more text when case sensitivity is off."""
    make_page(title="Replace Case", main="Foo foo FOO", author=user)

    insensitive = preview_text(search="foo", performer=user)
    sensitive = preview_text(search="foo", performer=user, case_sensitive=True)

    assert insensitive.match_count == 3
    assert sensitive.match_count == 1


def test_case_sensitive_replacement_only_rewrites_exact_case(user):
    """A case-sensitive run leaves differently cased occurrences alone."""
    page = make_page(title="Replace Case Apply", main="Foo foo FOO", author=user)

    replace_text(
        search="foo",
        replacement="bar",
        performer=user,
        case_sensitive=True,
    )

    page.refresh_from_db()
    assert page.latest_slots["main"].text == "Foo bar FOO"


def test_namespace_filter_limits_the_scan(user):
    """Only pages in the requested namespace are previewed."""
    main_page = make_page(title="Replace Namespace", main="token", author=user)
    talk_page = make_page(title="Replace Namespace", main="token", namespace=1, author=user)

    preview = preview_text(search="token", performer=user, namespace=0)

    matched = {item.page_id for item in preview.matches}
    assert main_page.pk in matched
    assert talk_page.pk not in matched


def test_category_filter_limits_the_scan(user):
    """Only active members of the requested category are previewed."""
    member = make_page(
        title="Replace Category Member",
        main="token",
        author=user,
        categories=["ReplaceTarget"],
    )
    other = make_page(title="Replace Category Other", main="token", author=user)

    preview = preview_text(search="token", performer=user, category="Category:ReplaceTarget")

    matched = {item.page_id for item in preview.matches}
    assert member.pk in matched
    assert other.pk not in matched


def test_dry_run_preview_writes_nothing(user):
    """A preview never creates a revision or an edit operation-log row."""
    page = make_page(title="Replace Dry Run", main="token", author=user)
    revisions_before = Revision.objects.count()

    preview = preview_text(search="token", replacement="new", performer=user)

    assert len(preview.matches) == 1
    page.refresh_from_db()
    assert page.revision_count == 1
    assert Revision.objects.count() == revisions_before
    assert OperationLog.objects.filter(event="page.edited").count() == 0
    assert page.latest_slots["main"].text == "token"


def test_permission_denial_happens_up_front(plain_user):
    """A caller without core.edit_page cannot preview or replace."""
    make_page(title="Replace Denied", main="token")

    with pytest.raises(PermissionDenied):
        preview_text(search="token", performer=plain_user)
    with pytest.raises(PermissionDenied):
        replace_text(search="token", replacement="new", performer=plain_user)


def test_protected_page_is_skipped_without_blocking_other_pages(user):
    """Partial failure isolation: a protected page is skipped, the rest are updated."""
    editor = _editor()
    normal = make_page(title="Replace Normal", main="old token", author=user)
    protected = make_page(title="Replace Protected", main="old token", author=user)
    protected_revid = protected.current_revision_id
    assert protected_revid is not None
    protect_page(
        page_id=protected.pk,
        author=user,
        protection={"edit": "sysop"},
        base_revid=protected_revid,
    )

    result = replace_text(search="token", replacement="new", performer=editor)

    assert result.updated_count == 1
    assert result.skipped_count == 1
    assert result.failed_count == 0
    skipped = [outcome for outcome in result.outcomes if outcome.status == STATUS_SKIPPED]
    assert skipped[0].page_id == protected.pk
    assert skipped[0].message == SKIP_PERMISSION
    normal.refresh_from_db()
    protected.refresh_from_db()
    assert normal.latest_slots["main"].text == "old new"
    assert protected.latest_slots["main"].text == "old token"


def test_stale_base_revid_is_reported_as_a_conflict(user):
    """Applying a preview after the page moved on fails instead of overwriting it."""
    page = make_page(title="Replace Conflict", main="token", author=user)
    preview = preview_text(search="token", replacement="new", performer=user)
    assert len(preview.matches) == 1
    base_revid = preview.matches[0].base_revid

    edit_page(page_id=page.pk, author=user, base_revid=base_revid, main="token changed")

    result = apply_replacements(preview=preview, performer=user)

    assert result.updated_count == 0
    assert result.failed_count == 1
    outcome = result.outcomes[0]
    assert outcome.status == STATUS_FAILED
    assert "changed since base_revid" in outcome.message
    page.refresh_from_db()
    assert page.latest_slots["main"].text == "token changed"


def test_page_with_too_many_matches_is_skipped(user, monkeypatch):
    """A page above the per-page match ceiling is never rewritten."""
    import apps.core.services.replace_text as replace_text_module

    page = make_page(title="Replace Too Many", main="x x x x", author=user)
    monkeypatch.setattr(replace_text_module, "MAX_MATCHES_PER_PAGE", 2)

    preview = preview_text(search="x", replacement="y", performer=user)

    assert len(preview.matches) == 1
    item = preview.matches[0]
    assert item.replaceable is False
    assert item.skip_reason == SKIP_TOO_MANY

    result = apply_replacements(preview=preview, performer=user)

    assert result.updated_count == 0
    assert result.skipped_count == 1
    assert result.outcomes[0].status == STATUS_SKIPPED
    page.refresh_from_db()
    assert page.latest_slots["main"].text == "x x x x"


def test_page_limit_bounds_the_scan_and_reports_truncation(user):
    """The page limit caps how many pages are inspected in one preview."""
    for index in range(3):
        make_page(title=f"Replace Limit {index}", main="token", author=user)

    preview = preview_text(search="token", performer=user, limit=2)

    assert len(preview.matches) == 2
    assert preview.limit == 2
    assert preview.truncated is True


def test_apply_returns_updated_status_and_revision_id(user):
    """An applied replacement reports the new revision id per page."""
    page = make_page(title="Replace Outcome", main="token", author=user)

    result = replace_text(search="token", replacement="new", performer=user)

    assert result.outcomes[0].status == STATUS_UPDATED
    page.refresh_from_db()
    assert result.outcomes[0].revision_id == page.current_revision_id
