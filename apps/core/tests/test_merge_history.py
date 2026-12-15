"""History-merge service coverage (ADR 0058)."""

from __future__ import annotations

import pytest

from apps.core.constants import SlotRole
from apps.core.exceptions import ContentValidationError, EditConflict, PermissionDenied
from apps.core.models.revision import Revision
from apps.core.services.moves import merge_history
from apps.core.services.pages import restore_page
from apps.core.services.revisions import get_revision_state
from apps.special.models import OperationLog
from tests.factories import make_page, make_revision

pytestmark = pytest.mark.django_db


def _page_with_revisions(title: str, texts: list[str], author):
    """Create a page and one revision per text, returning both."""
    page = make_page(title=title, main=texts[0], author=author)
    current = page.current_revision
    assert current is not None
    revisions = [current]
    for text in texts[1:]:
        revisions.append(make_revision(page, main=text, author=author))
    page.refresh_from_db()
    return page, revisions


def _main_text(revision: Revision) -> str:
    """Return a revision's main-slot text."""
    return get_revision_state(revision)[SlotRole.MAIN].text


def test_merge_history_moves_prefix_and_deletes_source(user):
    """A prefix moves to the front of the destination history and the source is deleted."""
    source, source_revisions = _page_with_revisions(
        "Merge Source", ["source one", "source two", "source current"], user
    )
    destination, destination_revisions = _page_with_revisions(
        "Merge Destination", ["dest one", "dest current"], user
    )
    destination_current = destination.current_revision_id
    cutoff = source_revisions[1]

    result = merge_history(
        source_page_id=source.pk,
        destination_page_id=destination.pk,
        cutoff_revid=cutoff.pk,
        author=user,
        base_revid=destination_current,
        reason="merge old history",
    ).value

    assert result.revisions_moved == 2

    source.refresh_from_db()
    destination.refresh_from_db()
    assert source.is_deleted is True
    assert source.revisions.count() == 1
    assert destination.current_revision_id == destination_current
    assert _main_text(destination.current_revision) == "dest current"

    merged = list(destination.revisions.order_by("page_rev_number"))
    assert [revision.pk for revision in merged] == [
        source_revisions[0].pk,
        source_revisions[1].pk,
        destination_revisions[0].pk,
        destination_revisions[1].pk,
    ]
    assert [revision.page_rev_number for revision in merged] == [1, 2, 3, 4]
    # The merged chain is continuous: the destination's oldest revision now
    # follows the last moved source revision.
    assert merged[2].parent_revision_id == source_revisions[1].pk
    assert merged[3].parent_revision_id == destination_revisions[0].pk
    assert merged[0].parent_revision_id is None

    log = OperationLog.objects.get(event="page.merge_history")
    assert log.target_id == destination.pk
    assert log.details["source_page_id"] == source.pk
    assert log.details["source_title"] == "Merge Source"
    assert log.details["revisions_moved"] == 2
    assert log.details["cutoff_revid"] == cutoff.pk
    assert log.details["source_deleted"] is True


def test_merged_source_can_be_restored_and_edited(user):
    """The deleted source keeps a usable revision number after a later restore."""
    source, source_revisions = _page_with_revisions(
        "Restore Source", ["one", "two", "current"], user
    )
    destination, _ = _page_with_revisions("Restore Destination", ["newer"], user)

    merge_history(
        source_page_id=source.pk,
        destination_page_id=destination.pk,
        cutoff_revid=source_revisions[1].pk,
        author=user,
        base_revid=destination.current_revision_id,
    )
    source.refresh_from_db()
    assert source.is_deleted is True
    retained = source.current_revision
    assert retained is not None
    assert retained.page_rev_number == source_revisions[-1].page_rev_number

    restored = restore_page(
        page_id=source.pk,
        author=user,
        base_revid=retained.pk,
    ).value
    new_revision = make_revision(restored, main="restored edit", author=user)
    assert new_revision.page_rev_number == retained.page_rev_number + 1


def test_merge_history_rejects_the_current_cutoff(user):
    """The source's current revision can never move because the source stays deletable."""
    source, source_revisions = _page_with_revisions("Cutoff Source", ["one", "current"], user)
    destination, _ = _page_with_revisions("Cutoff Destination", ["newer"], user)

    with pytest.raises(ContentValidationError):
        merge_history(
            source_page_id=source.pk,
            destination_page_id=destination.pk,
            cutoff_revid=source_revisions[-1].pk,
            author=user,
            base_revid=destination.current_revision_id,
        )


def test_merge_history_rejects_revisions_newer_than_the_destination(user):
    """The destination's current revision must remain the newest in its history."""
    destination, _ = _page_with_revisions("Older Destination", ["dest"], user)
    source, source_revisions = _page_with_revisions(
        "Newer Source", ["source old", "source current"], user
    )

    with pytest.raises(ContentValidationError):
        merge_history(
            source_page_id=source.pk,
            destination_page_id=destination.pk,
            cutoff_revid=source_revisions[0].pk,
            author=user,
            base_revid=destination.current_revision_id,
        )


def test_merge_history_requires_the_delete_right(user, plain_user):
    """A caller without ``core.delete_page`` cannot move any history."""
    source, source_revisions = _page_with_revisions(
        "Permission Source", ["one", "two", "current"], user
    )
    destination, _ = _page_with_revisions("Permission Destination", ["dest"], user)

    with pytest.raises(PermissionDenied):
        merge_history(
            source_page_id=source.pk,
            destination_page_id=destination.pk,
            cutoff_revid=source_revisions[1].pk,
            author=plain_user,
            base_revid=destination.current_revision_id,
        )


def test_merge_history_rejects_a_stale_base_revision(user):
    """``base_revid`` must match the destination's displayed current revision."""
    source, source_revisions = _page_with_revisions("Stale Source", ["one", "two", "current"], user)
    destination, _ = _page_with_revisions("Stale Destination", ["dest one"], user)
    stale = destination.current_revision_id
    make_revision(destination, main="dest two", author=user)

    with pytest.raises(EditConflict):
        merge_history(
            source_page_id=source.pk,
            destination_page_id=destination.pk,
            cutoff_revid=source_revisions[1].pk,
            author=user,
            base_revid=stale,
        )


def test_merge_history_rejects_the_same_page(user):
    """Source and destination must be different pages."""
    source, source_revisions = _page_with_revisions("Same Page", ["one", "two", "current"], user)

    with pytest.raises(ContentValidationError):
        merge_history(
            source_page_id=source.pk,
            destination_page_id=source.pk,
            cutoff_revid=source_revisions[1].pk,
            author=user,
            base_revid=source.current_revision_id,
        )


def test_merge_history_rejects_a_cutoff_from_another_page(user):
    """The cutoff revision must belong to the source page."""
    source, _ = _page_with_revisions("Wrong Cutoff Source", ["one", "current"], user)
    destination, destination_revisions = _page_with_revisions(
        "Wrong Cutoff Destination", ["dest"], user
    )

    with pytest.raises(ContentValidationError):
        merge_history(
            source_page_id=source.pk,
            destination_page_id=destination.pk,
            cutoff_revid=destination_revisions[0].pk,
            author=user,
            base_revid=destination.current_revision_id,
        )


def test_restored_source_can_receive_history_then_be_edited(user):
    """Merging into a restored page must not reuse its highest revision number."""
    earlier, prefix = _page_with_revisions("Earlier", ["old", "new"], user)
    middle, history = _page_with_revisions("Middle", ["moved", "kept"], user)
    later, _ = _page_with_revisions("Later", ["last"], user)
    merge_history(
        source_page_id=middle.pk,
        destination_page_id=later.pk,
        cutoff_revid=history[0].pk,
        author=user,
        base_revid=later.current_revision_id,
    )
    restore_page(page_id=middle.pk, author=user, base_revid=history[1].pk)
    merge_history(
        source_page_id=earlier.pk,
        destination_page_id=middle.pk,
        cutoff_revid=prefix[0].pk,
        author=user,
        base_revid=history[1].pk,
    )
    middle.refresh_from_db()
    assert middle.revision_count == middle.current_revision.page_rev_number == 3
    assert make_revision(middle, main="after merge", author=user).page_rev_number == 4
