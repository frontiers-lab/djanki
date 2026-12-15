"""Per-page transaction boundary for projection repair commands."""

from collections.abc import Iterator
from contextlib import contextmanager

from django.db import transaction

from apps.core.models.page import Page


@contextmanager
def rebuild_page(snapshot: Page, *, check_only: bool) -> Iterator[Page | None]:
    """Reload the current state under the writer's page lock, except in dry runs."""
    if check_only:
        yield snapshot
        return

    with transaction.atomic():
        # Do not join the nullable current_revision FK in a PostgreSQL FOR UPDATE.
        yield Page.objects.select_for_update().filter(pk=snapshot.pk).first()
