"""Send watchlist-change notices from cron."""

from __future__ import annotations

from django.core.management.base import BaseCommand

from apps.user.services.watchlist_notifications import notify_watchlist_changes


class Command(BaseCommand):
    """Email opted-in watchers about new revisions."""

    help = "Send pending watchlist change notices and report sent/skipped/failed."

    def add_arguments(self, parser) -> None:
        """Allow capping one pass, for example while draining a large backlog."""
        parser.add_argument(
            "--limit",
            type=int,
            default=None,
            help="Examine at most N revision.created events in this run.",
        )

    def handle(self, *args, **options):
        """Run the sweep and print one summary line."""
        counts = notify_watchlist_changes(limit=options["limit"])
        self.stdout.write(
            self.style.SUCCESS(
                f"sent={counts['sent']} skipped={counts['skipped']} failed={counts['failed']}"
            )
        )
