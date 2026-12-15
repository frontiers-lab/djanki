"""Backfill current links without querying the runtime Revision model."""

from django.db import migrations
from django.db.models import F


def _target(raw, namespace):
    from apps.core.exceptions import InvalidTitle
    from apps.core.namespaces import FILE, namespace_name
    from apps.core.titles import normalize_title

    value = raw.strip()
    if value.startswith(":"):
        namespace = 0
        value = value[1:].strip()
    value = value.partition("#")[0].strip()
    prefix, separator, remainder = value.partition(":")
    if separator and prefix.strip().replace("_", " ").casefold() == "image":
        value = f"{namespace_name(FILE)}:{remainder}"
    try:
        return normalize_title(value, namespace)
    except InvalidTitle:
        return None


def backfill_link_bindings(apps, schema_editor):
    """Use historical slot/content rows and the local parser, never a remote service."""
    from apps.parser.engine import RegexWikitextParser

    alias = schema_editor.connection.alias
    Slot = apps.get_model("core", "RevisionSlot")
    Link = apps.get_model("core", "LinkBinding")
    External = apps.get_model("core", "ExternalLinkBinding")
    parser = RegexWikitextParser()
    slots = (
        Slot.objects.using(alias)
        .filter(
            role="main",
            revision__page__is_deleted=False,
            revision_id=F("revision__page__current_revision_id"),
            content__content_model__in=("wikitext", "markdown"),
        )
        .values_list("revision__page_id", "revision_id", "content__content_model", "content__data")
        .order_by("pk")
    )
    for page_id, revision_id, model, text in slots.iterator(chunk_size=200):
        facts = parser.parse_markdown(text) if model == "markdown" else parser.parse(text)
        seen = set()
        for kind, targets, namespace in (
            ("link", facts.link_targets, 0),
            ("transclusion", facts.template_targets, 10),
        ):
            for raw in targets:
                target = _target(raw, namespace)
                if target is None or (kind, target.namespace, target.key) in seen:
                    continue
                seen.add((kind, target.namespace, target.key))
                Link.objects.using(alias).get_or_create(
                    source_page_id=page_id,
                    kind=kind,
                    namespace=target.namespace,
                    normalized_title=target.key,
                    released_at__isnull=True,
                    defaults={"created_revision_id": revision_id, "display_title": target.display},
                )
        for url in set(facts.external_links):
            if url and len(url.encode("utf-8")) <= 2048:
                External.objects.using(alias).get_or_create(
                    source_page_id=page_id,
                    url=url,
                    released_at__isnull=True,
                    defaults={"created_revision_id": revision_id},
                )


class Migration(migrations.Migration):
    replaces = [("core", "0009_backfill_link_bindings")]
    dependencies = [("core", "0008_linkbinding_externallinkbinding")]
    operations = [migrations.RunPython(backfill_link_bindings, migrations.RunPython.noop)]
