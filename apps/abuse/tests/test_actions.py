"""Integration coverage for filter actions and the revision hook (ADR 0062)."""

from __future__ import annotations

import pytest
from django.contrib.auth.models import Group

from apps.abuse.context import collect_abuse_warnings, queue_tags
from apps.abuse.exceptions import AbuseActionError, AbuseFilterBlocked, AbuseRuleSyntaxError
from apps.abuse.models import AbuseFilter, AbuseFilterLog
from apps.abuse.services.filters import (
    create_abuse_filter,
    filter_cache,
    set_abuse_filter_enabled,
    update_abuse_filter,
)
from apps.core.models.revision import Revision
from apps.core.services.pages import create_page, edit_page
from apps.core.services.tags import (
    define_change_tag,
    revision_tag_names,
    set_change_tag_active,
)
from tests.factories import make_page, make_user

pytestmark = pytest.mark.django_db


def _edit(page, user, main: str, *, comment: str = ""):
    """Edit ``page`` as ``user`` with the page's current revision as base."""
    page.refresh_from_db(fields=["current_revision", "revision_count"])
    base_revid = page.current_revision_id
    assert base_revid is not None
    return edit_page(
        page_id=page.pk,
        author=user,
        base_revid=base_revid,
        main=main,
        comment=comment,
    ).value


def _filter(user, *, rule: str, actions: str = "log", message: str = "", name: str = "Test"):
    """Create one enabled filter owned by the test."""
    return create_abuse_filter(
        name=name,
        rule=rule,
        actions=actions,
        warning_message=message,
        actor=user,
    )


def test_block_action_vetoes_the_edit(user):
    """A blocking filter raises a domain error and writes no revision."""
    page = make_page(title="Blocked Page", main="original", author=user)
    _filter(user, rule='added_text contains "spam"', actions="block", message="No spam here")
    before = Revision.objects.filter(page=page).count()

    with pytest.raises(AbuseFilterBlocked, match="No spam here"):
        _edit(page, user, "this is spam")

    assert Revision.objects.filter(page=page).count() == before
    page.refresh_from_db()
    assert page.current_revision is not None
    assert page.current_revision.slots.get(role="main").content.text == "original"


def test_warn_action_allows_the_edit_and_collects_a_message(user):
    """A warning filter does not stop the revision."""
    page = make_page(title="Warned Page", main="original", author=user)
    definition = _filter(
        user,
        rule='added_text contains "spam"',
        actions="warn",
        message="That looks like spam.",
    )

    with collect_abuse_warnings() as warnings:
        revision = _edit(page, user, "this is spam")

    assert warnings == ["That looks like spam."]
    assert revision.slots.get(role="main").content.text == "this is spam"
    definition.refresh_from_db()
    assert definition.hit_count == 1


def test_log_action_appends_an_audit_row(user):
    """A log filter records the match with snapshots of the definition and page."""
    page = make_page(title="Logged Page", main="original", author=user)
    definition = _filter(user, rule='added_text contains "spam"', actions="log")

    _edit(page, user, "this is spam", comment="my summary")

    entry = AbuseFilterLog.objects.get(filter=definition)
    assert entry.filter_name == definition.name
    assert entry.action == "log"
    assert entry.user == user
    assert entry.user_name == user.username
    assert entry.page_id == page.pk
    assert entry.page_title == "Logged Page"
    assert entry.matched_rule == definition.rule
    assert entry.hidden is False
    assert entry.details["summary"] == "my summary"
    definition.refresh_from_db()
    assert definition.hit_count == 1


def test_hidden_log_action_marks_the_row(user):
    """``log:hidden`` writes the same row with the hidden flag set."""
    page = make_page(title="Hidden Log Page", main="original", author=user)
    definition = _filter(user, rule='added_text contains "spam"', actions="log:hidden")

    _edit(page, user, "this is spam")

    assert AbuseFilterLog.objects.get(filter=definition).hidden is True


def test_tag_action_applies_an_existing_change_tag(user):
    """The after-create listener applies a configured tag to the new revision."""
    define_change_tag(name="abuse-tag", actor=user)
    page = make_page(title="Tagged Filter Page", main="original", author=user)
    _filter(user, rule='added_text contains "spam"', actions="tag:abuse-tag")

    revision = _edit(page, user, "this is spam")

    assert revision_tag_names(revision) == ["abuse-tag"]


def test_disabled_filter_is_inert(user):
    """An existing but disabled definition has no effect."""
    page = make_page(title="Disabled Filter Page", main="original", author=user)
    definition = _filter(user, rule='added_text contains "spam"', actions="log")
    set_abuse_filter_enabled(filter_id=definition.pk, enabled=False, actor=user)

    _edit(page, user, "this is spam")

    assert AbuseFilterLog.objects.count() == 0
    definition.refresh_from_db()
    assert definition.hit_count == 0

    set_abuse_filter_enabled(filter_id=definition.pk, enabled=True, actor=user)
    _edit(page, user, "this is spam again")
    assert AbuseFilterLog.objects.filter(filter=definition).count() == 1


def test_filters_run_on_page_creation(user):
    """The first revision is filtered too; the title comes from the draft properties."""
    definition = _filter(user, rule='title contains "Created"', actions="log")

    page = create_page(title="Created Page", main_content="body", author=user).value

    entry = AbuseFilterLog.objects.get(filter=definition)
    assert entry.page_id == page.pk
    assert entry.page_title == "Created Page"


def test_stale_queued_tags_are_discarded(user):
    """A queue left by an aborted revision is not applied to the next edit."""
    page = make_page(title="Stale Tag Page", main="original", author=user)
    queue_tags(page.pk, ["rollback"])

    revision = _edit(page, user, "changed")

    assert revision_tag_names(revision) == []


def test_existing_edits_are_unchanged_without_filters(user):
    """With no enabled definitions the hook leaves the ordinary edit path alone."""
    page = make_page(title="Ordinary Page", main="one", author=user)

    revision = _edit(page, user, "two")

    assert revision.slots.get(role="main").content.text == "two"
    assert AbuseFilterLog.objects.count() == 0


def test_title_regex_matches(user):
    """A title regular expression runs against the draft primary title."""
    page = make_page(title="Spam Page", main="original", author=user)
    definition = _filter(user, rule='title matches "^spam"', actions="log")

    _edit(page, user, "changed")

    assert AbuseFilterLog.objects.filter(filter=definition).count() == 1


def test_summary_condition_matches(user):
    """The edit summary is part of the rule context."""
    page = make_page(title="Summary Page", main="original", author=user)
    definition = _filter(user, rule='summary matches "bad"', actions="log")

    _edit(page, user, "changed", comment="a bad summary")

    assert AbuseFilterLog.objects.filter(filter=definition).count() == 1


def test_removed_text_condition_matches(user):
    """Removed lines from the current revision are available to a rule."""
    page = make_page(title="Removed Page", main="old line", author=user)
    definition = _filter(user, rule='removed_text contains "old"', actions="log")

    _edit(page, user, "new line")

    assert AbuseFilterLog.objects.filter(filter=definition).count() == 1


def test_page_size_delta_condition_matches(user):
    """The byte-size difference between the new and current text is available."""
    page = make_page(title="Size Page", main="x", author=user)
    definition = _filter(user, rule="page_size_delta > 100", actions="log")

    _edit(page, user, "x" * 200)

    assert AbuseFilterLog.objects.filter(filter=definition).count() == 1


def test_namespace_condition_matches(user):
    """The numeric namespace comes from the page row."""
    page = make_page(title="Policy", namespace=4, main="original", author=user)
    definition = _filter(user, rule="namespace = 4", actions="log")

    _edit(page, user, "changed")

    assert AbuseFilterLog.objects.filter(filter=definition).count() == 1


def test_user_group_condition_matches(user):
    """Group membership comes from the authenticated author."""
    user.groups.add(Group.objects.get(name="sysop"))
    page = make_page(title="Group Page", main="original", author=user)
    definition = _filter(user, rule='user_in_group "sysop"', actions="log")

    _edit(page, user, "changed")

    assert AbuseFilterLog.objects.filter(filter=definition).count() == 1


def test_user_edit_count_condition_matches(user):
    """The author's prior revision count is available before the new revision."""
    page = make_page(title="Count Page", main="original", author=user)
    definition = _filter(user, rule="user_edit_count >= 1", actions="log")

    _edit(page, user, "changed")

    assert AbuseFilterLog.objects.filter(filter=definition).count() == 1


def test_multiple_filters_all_apply(user):
    """Each match contributes its own actions in primary-key order."""
    page = make_page(title="Multi Page", main="original", author=user)
    warn = _filter(
        user,
        name="Warn filter",
        rule='added_text contains "spam"',
        actions="warn",
        message="Careful",
    )
    log = _filter(
        user,
        name="Log filter",
        rule='added_text contains "spam"',
        actions="log",
    )

    with collect_abuse_warnings() as warnings:
        _edit(page, user, "spam")

    assert warnings == ["Careful"]
    assert AbuseFilterLog.objects.filter(filter=log).count() == 1
    warn.refresh_from_db()
    log.refresh_from_db()
    assert warn.hit_count == 1
    assert log.hit_count == 1


def test_invalid_rule_and_action_are_rejected_before_saving(user):
    """Service validation prevents an invalid definition row."""
    with pytest.raises(AbuseRuleSyntaxError):
        _filter(user, rule="unknown_function(1)", actions="log")
    with pytest.raises(AbuseActionError):
        _filter(user, rule='title contains "x"', actions="explode")
    assert AbuseFilter.objects.count() == 0


def test_unknown_or_inactive_tag_is_rejected_at_save_time(user):
    """A tag action must reference an existing, active registry row."""
    with pytest.raises(AbuseActionError):
        _filter(user, rule='title contains "x"', actions="tag:missing-tag")

    define_change_tag(name="abuse-off", actor=user)
    set_change_tag_active(name="abuse-off", active=False, actor=user)
    with pytest.raises(AbuseActionError):
        _filter(user, rule='title contains "x"', actions="tag:abuse-off")


def test_cache_is_invalidated_when_a_definition_changes(user):
    """A saved rule is recompiled instead of serving the old program."""
    page = make_page(title="Cache Page", main="original", author=user)
    definition = _filter(user, rule='title contains "Cache"', actions="log")

    _edit(page, user, "first")
    assert filter_cache.is_cached(definition.pk) is True
    assert AbuseFilterLog.objects.filter(filter=definition).count() == 1

    update_abuse_filter(
        definition.pk,
        name=definition.name,
        rule='title contains "Other"',
        actions="log",
        actor=user,
    )
    assert filter_cache.is_cached(definition.pk) is False

    _edit(page, user, "second")
    assert AbuseFilterLog.objects.filter(filter=definition).count() == 1

    update_abuse_filter(
        definition.pk,
        name=definition.name,
        rule='title contains "Cache"',
        actions="log",
        actor=user,
    )
    _edit(page, user, "third")
    assert AbuseFilterLog.objects.filter(filter=definition).count() == 2


def test_model_save_signal_invalidates_cache(user):
    """A direct ORM save also drops the compiled program."""
    definition = _filter(user, rule='title contains "Signal"', actions="log")
    filter_cache.get(definition)
    assert filter_cache.is_cached(definition.pk) is True

    definition.rule = 'title contains "Changed"'
    definition.save(update_fields=["rule"])

    assert filter_cache.is_cached(definition.pk) is False


def test_definition_writes_require_edit_interface(plain_user):
    """A regular account cannot create or toggle a filter."""
    from apps.core.exceptions import PermissionDenied

    with pytest.raises(PermissionDenied):
        _filter(plain_user, rule='title contains "x"', actions="log")


def test_plain_user_is_filtered_like_anyone_else(plain_user):
    """Rules apply to ordinary accounts, not only administrators."""
    plain_user.groups.add(Group.objects.get(name="user"))
    page = make_page(title="Plain Page", main="original", author=plain_user)
    definition = create_abuse_filter(
        name="Plain filter",
        rule='added_text contains "spam"',
        actions="log",
        actor=make_user(username="filter-manager", superuser=True),
    )

    _edit(page, plain_user, "spam")

    assert AbuseFilterLog.objects.filter(filter=definition, user=plain_user).count() == 1
