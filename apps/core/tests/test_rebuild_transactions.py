"""Repair projections in real command transactions, not a test-wide transaction."""

import pytest
from django.core.management import call_command
from django.db import connection

from apps.core.models.link_binding import LinkBinding
from apps.core.services.pages import delete_page, restore_page
from apps.core.services.rebuild import rebuild_page
from tests.factories import make_page


@pytest.mark.django_db(transaction=True)
def test_rebuild_commands_work_in_autocommit(user):
    """PostgreSQL requires the command to open its own transaction for row locks."""
    page = make_page(title="Repair", main="[[Target]]", author=user)
    page.title_bindings.all().delete()
    LinkBinding.objects.filter(source_page=page).delete()
    assert connection.get_autocommit()
    call_command("rebuild_title_bindings")
    call_command("rebuild_link_bindings")
    assert page.title_bindings.filter(released_at__isnull=True).count() == 1
    assert LinkBinding.objects.filter(source_page=page, released_at__isnull=True).count() == 1


@pytest.mark.django_db(transaction=True)
def test_repair_reloads_state_after_page_scan(page, user):
    """A delete or restore after scanning must override the snapshot."""
    delete_page(page_id=page.pk, author=user, base_revid=page.current_revision_id)
    with rebuild_page(page, check_only=False) as deleted:
        assert connection.in_atomic_block
        assert deleted is not None and deleted.is_deleted
    restore_page(page_id=page.pk, author=user, base_revid=page.current_revision_id)
    with rebuild_page(deleted, check_only=False) as restored:
        assert restored is not None and not restored.is_deleted
