"""CheckUser recording, lookup, privacy and UI coverage (ADR 0063)."""

from __future__ import annotations

from datetime import timedelta
from io import StringIO

import pytest
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.checkuser.context import (
    RequestContext,
    activate_request_context,
    reset_request_context,
)
from apps.checkuser.models import CheckUserEvent
from apps.checkuser.services import (
    EVENT_LOGIN,
    lookup_ip,
    lookup_ua,
    lookup_user,
    record_event,
    record_operation_event,
    set_hidden,
)
from apps.core.services.moves import move_page
from apps.core.services.pages import delete_page
from apps.core.services.protection import protect_page
from apps.special.models import OperationLog
from apps.user.services.blocks import block_user, unblock_user
from apps.user.services.rights import change_user_groups
from tests.factories import make_page, make_revision, make_user

pytestmark = pytest.mark.django_db
CHECKUSER_URL = "/special/checkuser/"


def _events(**filters):
    """Return CheckUser rows ordered newest first with optional filters."""
    return CheckUserEvent.objects.filter(**filters).order_by("pk")


def test_page_boundaries_record_checkuser_events(user):
    """Create, edit, protect, move and delete each append one event row."""
    created = make_page(title="CheckUser Created", author=user)
    assert _events(event="page.created", actor=user, target_id=created.pk).exists()

    edited = make_page(title="CheckUser Edited", author=user)
    make_revision(edited, author=user, main="Changed")
    assert _events(event="page.edited", actor=user, target_id=edited.pk).exists()

    protected = make_page(title="CheckUser Protected", author=user)
    assert protected.current_revision_id is not None
    protect_page(
        page_id=protected.pk,
        author=user,
        protection={"edit": "sysop"},
        base_revid=protected.current_revision_id,
    )
    assert _events(event="page.protected", actor=user, target_id=protected.pk).exists()

    moved = make_page(title="CheckUser Move Source", author=user)
    assert moved.current_revision_id is not None
    move_page(
        page_id=moved.pk,
        new_title="CheckUser Move Target",
        author=user,
        base_revid=moved.current_revision_id,
    )
    assert _events(event="page.moved", actor=user, target_id=moved.pk).exists()

    deleted = make_page(title="CheckUser Deleted", author=user)
    assert deleted.current_revision_id is not None
    delete_page(
        page_id=deleted.pk,
        author=user,
        base_revid=deleted.current_revision_id,
    )
    assert _events(event="page.deleted", actor=user, target_id=deleted.pk).exists()


def test_block_unblock_and_rights_record_checkuser_events(user, plain_user):
    """Block, unblock and rights changes are recorded at the service boundary."""
    block = block_user(target=plain_user, blocked_by=user, reason="investigation")
    assert _events(
        event="user.blocked", actor=user, target_title=plain_user.get_username()
    ).exists()

    unblock_user(target=plain_user, unblocked_by=user)
    assert _events(
        event="user.unblocked", actor=user, target_title=plain_user.get_username()
    ).exists()

    change_user_groups(
        target=plain_user,
        actor=user,
        add={"bot"},
        reason="rights check",
    )
    assert _events(
        event="user.rights_changed", actor=user, target_title=plain_user.get_username()
    ).exists()
    assert block.pk is not None


def test_successful_login_records_ip_and_user_agent(plain_user):
    """The login signal stores the client IP, user agent and request id."""
    client = Client()
    response = client.post(
        reverse("wiki-login"),
        {"username": plain_user.username, "password": "factory-password"},
        REMOTE_ADDR="203.0.113.42",
        HTTP_USER_AGENT="CheckUserTest/1.0",
        HTTP_X_REQUEST_ID="req-abc-123",
    )

    assert response.status_code in {302, 303}
    event = CheckUserEvent.objects.get(event=EVENT_LOGIN, actor=plain_user)
    assert event.ip_address == "203.0.113.42"
    assert event.user_agent == "CheckUserTest/1.0"
    assert event.request_id == "req-abc-123"


def test_operation_hook_records_request_context(user):
    """The operation-hook listener copies the active request attribution."""
    token = activate_request_context(
        RequestContext(
            ip_address="198.51.100.7",
            user_agent="HookAgent/2.0",
            request_id="hook-request",
        )
    )
    try:
        record_operation_event(
            event="page.edited",
            target_type="page",
            target_id=99,
            actor=user,
            target_title="Context Page",
            reason="context test",
            details={"revision_id": 123},
        )
        record_operation_event(
            event="authorization.checked",
            target_type="page",
            target_id=99,
            actor=user,
        )
    finally:
        reset_request_context(token)

    event = CheckUserEvent.objects.get(event="page.edited", target_id=99)
    assert event.ip_address == "198.51.100.7"
    assert event.user_agent == "HookAgent/2.0"
    assert event.request_id == "hook-request"
    assert event.extra["reason"] == "context test"
    assert event.extra["details"] == {"revision_id": 123}
    assert not CheckUserEvent.objects.filter(event="authorization.checked").exists()


def test_lookup_user_aggregates_ips_agents_and_related_accounts(user):
    """A user lookup returns events, IP/agent counts and shared-account matches."""
    alpha = make_user(username="cu-alpha")
    beta = make_user(username="cu-beta")
    record_event(
        event="page.edited",
        actor=alpha,
        ip_address="203.0.113.7",
        user_agent="SharedAgent/1.0",
        target_type="page",
        target_title="Alpha Edit",
    )
    record_event(
        event="page.edited",
        actor=beta,
        ip_address="203.0.113.7",
        user_agent="SharedAgent/1.0",
        target_type="page",
        target_title="Beta Edit",
    )
    record_event(
        event="auth.login",
        actor=alpha,
        ip_address="203.0.113.8",
        user_agent="OtherAgent/2.0",
    )

    result = lookup_user(alpha, viewer=user)

    assert result.mode == "user"
    assert result.total_events == 2
    assert [item.value for item in result.ips] == [
        "203.0.113.7",
        "203.0.113.8",
    ]
    assert {item.value for item in result.user_agents} == {
        "SharedAgent/1.0",
        "OtherAgent/2.0",
    }
    assert [item.value for item in result.accounts] == ["cu-beta"]


def test_lookup_ip_and_user_agent_return_their_subjects(user):
    """IP and user-agent lookups aggregate accounts and the other dimension."""
    alpha = make_user(username="cu-ip-alpha")
    beta = make_user(username="cu-ip-beta")
    record_event(
        event="page.edited",
        actor=alpha,
        ip_address="198.51.100.5",
        user_agent="Browser/1.0",
    )
    record_event(
        event="page.edited",
        actor=beta,
        ip_address="198.51.100.5",
        user_agent="Browser/1.0",
    )
    record_event(
        event="auth.login",
        actor=beta,
        ip_address="198.51.100.6",
        user_agent="Other/2.0",
    )

    by_ip = lookup_ip("198.51.100.5", viewer=user)
    assert by_ip.total_events == 2
    assert by_ip.ips[0].value == "198.51.100.5"
    assert by_ip.ips[0].count == 2
    assert {item.value for item in by_ip.accounts} == {"cu-ip-alpha", "cu-ip-beta"}
    assert [item.value for item in by_ip.user_agents] == ["Browser/1.0"]

    by_agent = lookup_ua("Browser/1.0", viewer=user)
    assert by_agent.total_events == 2
    assert [item.value for item in by_agent.ips] == ["198.51.100.5"]
    assert {item.value for item in by_agent.accounts} == {
        "cu-ip-alpha",
        "cu-ip-beta",
    }


def test_lookup_results_are_bounded(user):
    """The event list reports truncation once it exceeds the requested bound."""
    alpha = make_user(username="cu-bound-alpha")
    for index in range(6):
        record_event(event="page.edited", actor=alpha, target_title=f"Page {index}")

    result = lookup_user(alpha, viewer=user, max_events=5)

    assert result.total_events == 6
    assert len(result.events) == 5
    assert result.truncated is True


def test_hidden_rows_are_redacted_for_non_superusers(user, plain_user):
    """Hidden events and their IP/agent values never reach a non-superuser."""
    alpha = make_user(username="cu-hidden-alpha")
    visible = record_event(
        event="page.edited",
        actor=alpha,
        ip_address="203.0.113.20",
        user_agent="Visible/1.0",
    )
    hidden = record_event(
        event="page.edited",
        actor=alpha,
        ip_address="192.0.2.99",
        user_agent="Hidden/9.9",
        hidden=True,
    )
    assert visible is not None
    assert hidden is not None

    redacted = lookup_user(alpha, viewer=plain_user)
    assert [event.pk for event in redacted.events] == [visible.pk]
    assert "192.0.2.99" not in [item.value for item in redacted.ips]
    assert "Hidden/9.9" not in [item.value for item in redacted.user_agents]
    assert lookup_ip("192.0.2.99", viewer=plain_user).total_events == 0
    assert lookup_ua("Hidden/9.9", viewer=plain_user).total_events == 0

    audited = lookup_user(alpha, viewer=user)
    assert {event.pk for event in audited.events} == {visible.pk, hidden.pk}
    assert "192.0.2.99" in [item.value for item in audited.ips]
    assert lookup_ip("192.0.2.99", viewer=user).total_events == 1

    assert set_hidden(hidden.pk, hidden=False) == 1
    assert lookup_ip("192.0.2.99", viewer=plain_user).total_events == 1


def test_purge_checkuser_uses_default_and_explicit_windows(user):
    """The command deletes only rows outside the retention window."""
    old = record_event(event="page.edited", actor=user, target_title="Old")
    recent = record_event(event="page.edited", actor=user, target_title="Recent")
    assert old is not None and recent is not None
    CheckUserEvent.objects.filter(pk=old.pk).update(timestamp=timezone.now() - timedelta(days=100))

    output = StringIO()
    call_command("purge_checkuser", stdout=output)
    assert not CheckUserEvent.objects.filter(pk=old.pk).exists()
    assert CheckUserEvent.objects.filter(pk=recent.pk).exists()
    assert "90 day(s)" in output.getvalue()

    near = record_event(event="page.edited", actor=user, target_title="Near")
    assert near is not None
    CheckUserEvent.objects.filter(pk=near.pk).update(timestamp=timezone.now() - timedelta(days=10))
    call_command("purge_checkuser", "--days", "5", stdout=StringIO())
    assert not CheckUserEvent.objects.filter(pk=near.pk).exists()


def test_recording_fails_open_when_the_table_is_unavailable(user, monkeypatch):
    """A failing audit insert does not abort the surrounding domain write."""

    def broken_save(self, *args, **kwargs):
        """Simulate a missing or broken CheckUser table."""
        raise RuntimeError("checkuser table unavailable")

    monkeypatch.setattr(CheckUserEvent, "save", broken_save)

    assert record_event(event="page.edited", actor=user) is None
    page = make_page(title="CheckUser Fail Open", author=user)
    assert page.pk is not None


def test_special_page_is_superuser_only(user, plain_user):
    """Anonymous and ordinary users get 403; superusers see the lookup form."""
    assert Client().get(CHECKUSER_URL).status_code == 403

    plain_client = Client()
    plain_client.force_login(plain_user)
    assert plain_client.get(CHECKUSER_URL).status_code == 403

    admin_client = Client()
    admin_client.force_login(user)
    response = admin_client.get(CHECKUSER_URL)
    assert response.status_code == 200
    body = response.content.decode()
    assert "CheckUser" in body
    assert 'name="user"' in body
    assert 'name="ip"' in body
    assert 'name="ua"' in body


def test_every_lookup_is_written_to_the_operation_log(user, plain_user):
    """A user lookup records one checkuser.lookup operation row."""
    admin_client = Client()
    admin_client.force_login(user)

    response = admin_client.get(CHECKUSER_URL, {"mode": "user", "user": plain_user.username})

    assert response.status_code == 200
    row = OperationLog.objects.get(event="checkuser.lookup")
    assert row.actor == user
    assert row.target_id == plain_user.pk
    assert row.target_title == plain_user.username
    assert row.details["mode"] == "user"
    assert row.details["events"] >= 0


@pytest.mark.parametrize(
    ("mode", "subject", "extra"),
    [
        ("ip", "192.0.2.1", {}),
        ("ip", "2001:db8::1", {}),
        ("ip", "invalid address", {"error": "invalid_ip"}),
        ("ua", "ExampleBrowser/1.0", {}),
        ("user", "UnknownExampleAccount", {}),
    ],
)
def test_lookup_audit_omits_free_form_subjects(user, mode, subject, extra):
    """Audit the lookup without copying request text into the operation log."""
    client = Client()
    client.force_login(user)
    response = client.get(CHECKUSER_URL, {"mode": mode, mode: subject})

    assert response.status_code == 200
    row = OperationLog.objects.get(event="checkuser.lookup")
    assert row.actor == user
    assert row.target_type == "checkuser"
    assert row.target_id is None
    assert row.target_title == ""
    assert row.reason == ""
    assert row.details == {"mode": mode, "events": 0, **extra}


def test_special_index_links_checkuser_only_for_superusers(user, plain_user):
    """The Tools entry is visible only to a superuser."""
    admin_client = Client()
    admin_client.force_login(user)
    assert (
        reverse("wiki-special-checkuser")
        in admin_client.get(reverse("wiki-special-index")).content.decode()
    )

    plain_user.groups.add(Group.objects.get(name="user"))
    plain_client = Client()
    plain_client.force_login(plain_user)
    response = plain_client.get(reverse("wiki-special-index"))
    assert response.status_code == 200
    assert reverse("wiki-special-checkuser") not in response.content.decode()
