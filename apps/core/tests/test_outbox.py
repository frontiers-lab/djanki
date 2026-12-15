"""Tests for transactional outbox recording and relay."""

import logging

import pytest
from django.core.management import call_command

from apps.core.exceptions import EditConflict
from apps.core.models.outbox import OutboxEvent
from apps.core.services.outbox import relay_outbox
from apps.core.services.pages import (
    create_page,
    edit_page,
    suppress_revision,
)
from tests import outbox_sinks

pytestmark = pytest.mark.django_db


def test_create_page_records_a_revision_created_event(user):
    """The outbox event commits with the first revision and carries its facts."""
    page = create_page(title="Outbox Page", main_content="Hello", author=user).value
    revision = page.current_revision
    assert revision is not None

    event = OutboxEvent.objects.get(
        event_type="revision.created",
        aggregate_type="revision",
        aggregate_id=str(revision.pk),
    )
    assert event.delivered_at is None
    assert event.attempts == 0
    assert event.payload.startswith('{"actor":')

    envelope = event.envelope()
    assert envelope["id"] == str(event.event_id)
    assert envelope["type"] == "revision.created"
    assert envelope["version"] == 1
    assert envelope["aggregate"] == {"type": "revision", "id": str(revision.pk)}
    assert envelope["occurred_at"]

    data = envelope["data"]
    assert isinstance(data, dict)
    assert data["page_id"] == page.pk
    assert data["revision_id"] == revision.pk
    assert data["page_rev_number"] == 1
    assert data["parent_revision_id"] is None
    assert data["namespace"] == 0
    assert data["title"] == "Outbox Page"
    assert data["actor"]
    assert data["minor"] is False
    assert data["bot"] is False


def test_edit_records_parent_and_rolls_back_with_conflicts(user):
    """A successful edit links its parent; a rejected stale edit writes no event."""
    page = create_page(title="Outbox Edit", main_content="One", author=user).value
    first_revid = page.current_revision_id
    assert first_revid is not None
    before = OutboxEvent.objects.count()

    edited = edit_page(
        page_id=page.pk,
        author=user,
        base_revid=first_revid,
        main="Two",
    ).value

    created = OutboxEvent.objects.get(aggregate_id=str(edited.pk))
    data = created.envelope()["data"]
    assert isinstance(data, dict)
    assert data["parent_revision_id"] == first_revid
    assert data["page_rev_number"] == 2
    assert OutboxEvent.objects.count() == before + 1

    with pytest.raises(EditConflict):
        edit_page(page_id=page.pk, author=user, base_revid=first_revid, main="Stale")

    assert OutboxEvent.objects.count() == before + 1


def test_suppression_and_restoration_record_visibility_events(user):
    """Suppressing and unsuppressing a revision emit distinct events."""
    page = create_page(title="Outbox Visibility", main_content="Text", author=user).value
    revision_id = page.current_revision_id
    assert revision_id is not None

    suppress_revision(revision_id=revision_id, author=user, suppressed=True)
    deleted = OutboxEvent.objects.filter(event_type="revision.deleted").get()
    deleted_data = deleted.envelope()["data"]
    assert isinstance(deleted_data, dict)
    assert deleted_data == {
        "page_id": page.pk,
        "revision_id": revision_id,
        "suppressed": True,
    }

    suppress_revision(revision_id=revision_id, author=user, suppressed=False)
    restored = OutboxEvent.objects.filter(event_type="revision.restored").get()
    restored_data = restored.envelope()["data"]
    assert isinstance(restored_data, dict)
    assert restored_data["suppressed"] is False


def test_relay_delivers_once_and_marks_events(user):
    """A relay pass delivers pending events and a second pass is a no-op."""
    create_page(title="Outbox Relay", main_content="Text", author=user)
    received: list[dict[str, object]] = []

    assert relay_outbox(sink=received.append) == 1

    event = OutboxEvent.objects.get()
    assert event.delivered_at is not None
    assert event.attempts == 1
    assert received[0]["id"] == str(event.event_id)

    assert relay_outbox(sink=received.append) == 0
    assert len(received) == 1


def test_relay_records_failures_and_retries_later(user):
    """A failing sink leaves the event pending with its error and attempt count."""
    create_page(title="Outbox Retry", main_content="Text", author=user)

    def failing_sink(envelope: dict[str, object]) -> None:
        raise RuntimeError("sink down")

    assert relay_outbox(sink=failing_sink) == 0
    event = OutboxEvent.objects.get()
    assert event.delivered_at is None
    assert event.attempts == 1
    assert "RuntimeError: sink down" in event.last_error

    assert event.next_attempt_at is not None
    assert relay_outbox(limit=1, sink=failing_sink) == 0
    create_page(title="Outbox Later", main_content="Text", author=user)
    assert relay_outbox(limit=1, sink=lambda envelope: None) == 1
    event.refresh_from_db()
    assert event.attempts == 1
    assert event.delivered_at is None

    OutboxEvent.objects.filter(pk=event.pk).update(next_attempt_at=None)
    received: list[dict[str, object]] = []
    assert relay_outbox(sink=received.append) == 1
    event.refresh_from_db()
    assert event.delivered_at is not None
    assert event.attempts == 2
    assert event.last_error == ""


def test_relay_honours_the_limit(user):
    """A relay pass delivers at most ``limit`` events and leaves the rest pending."""
    create_page(title="Outbox One", main_content="One", author=user)
    create_page(title="Outbox Two", main_content="Two", author=user)

    assert relay_outbox(limit=1, sink=lambda envelope: None) == 1
    assert OutboxEvent.objects.filter(delivered_at__isnull=True).count() == 1


def test_default_sink_does_not_log_user_content(user, caplog):
    """The default sink logs routing metadata; payload text stays out of info logs."""
    create_page(
        title="Outbox Privacy",
        main_content="Text",
        author=user,
        comment="secret edit summary",
    )

    with caplog.at_level(logging.INFO):
        assert relay_outbox() == 1

    assert "revision.created" in caplog.text
    assert "secret edit summary" not in caplog.text
    assert "Outbox Privacy" not in caplog.text
    assert '"aggregate"' in caplog.text


def test_relay_command_uses_the_configured_sink(user, settings):
    """The management command resolves DJANKI_OUTBOX_SINK and reports the count."""
    settings.DJANKI_OUTBOX_SINK = "tests.outbox_sinks.collect"
    outbox_sinks.CAPTURED.clear()
    create_page(title="Outbox Command", main_content="Text", author=user)

    call_command("relay_outbox", verbosity=0)

    assert len(outbox_sinks.CAPTURED) == 1
    assert OutboxEvent.objects.get().delivered_at is not None
