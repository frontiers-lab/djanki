"""Exercise the populated 0008 upgrade, not just a fresh schema."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor


@pytest.mark.django_db(transaction=True)
def test_link_backfill_on_populated_database():
    executor = MigrationExecutor(connection)
    latest = executor.loader.graph.leaf_nodes()
    try:
        state = executor.migrate([("core", "0008_linkbinding_externallinkbinding")])
        Page = state.apps.get_model("core", "Page")
        Revision = state.apps.get_model("core", "Revision")
        Slot = state.apps.get_model("core", "RevisionSlot")
        Content = state.apps.get_model("core", "Content")
        page = Page.objects.create()
        for number, text in enumerate(
            ("[[Old]]", "[[Target]] [[Target#Part]] {{Box}} [https://example.org/path label]"),
            start=1,
        ):
            revision = Revision.objects.create(page=page, page_rev_number=number)
            content = Content.objects.create(
                content_model="wikitext", data=text, size=len(text), sha1=str(number) * 40
            )
            Slot.objects.create(revision=revision, role="main", content=content)
            page.current_revision = revision
            page.save(update_fields=["current_revision"])

        executor = MigrationExecutor(connection)
        target = ("core", "0009_historical_link_backfill")
        upgraded = executor.migrate([target])
        Link = upgraded.apps.get_model("core", "LinkBinding")
        External = upgraded.apps.get_model("core", "ExternalLinkBinding")
        assert set(Link.objects.values_list("kind", "namespace", "normalized_title")) == {
            ("link", 0, "target"),
            ("transclusion", 10, "box"),
        }
        assert External.objects.get().url == "https://example.org/path"
        with connection.schema_editor() as editor:
            executor.loader.get_migration(*target).operations[0].code(upgraded.apps, editor)
        assert Link.objects.count() == 2
        assert External.objects.count() == 1
    finally:
        MigrationExecutor(connection).migrate(latest)
