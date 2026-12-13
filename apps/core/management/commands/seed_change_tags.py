"""Seed the built-in change tag registry entries."""

from django.core.management.base import BaseCommand

from apps.core.services.tags import BUILTIN_CHANGE_TAGS, seed_builtin_change_tags


class Command(BaseCommand):
    """Create the MediaWiki-compatible built-in change tags when missing."""

    help = "Idempotently seed the built-in change tags (rollback, mw-undo, ...)."

    def handle(self, *args, **options) -> None:
        """Run the shared seed helper and report the result."""
        result = seed_builtin_change_tags()
        self.stdout.write(
            f"change tags: created={result['created']} total={result['total']} "
            f"({', '.join(sorted(BUILTIN_CHANGE_TAGS))})"
        )
