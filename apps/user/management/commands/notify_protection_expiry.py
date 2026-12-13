"""Send page-protection expiry notices from cron."""

from __future__ import annotations

from django.core.management.base import BaseCommand

from apps.user.services.protection_notifications import notify_protection_expiry


class Command(BaseCommand):
    """Email protectors and watchers about expiring or expired protections."""

    help = "Send soon/expired page-protection notices and report sent/skipped/failed."

    def add_arguments(self, parser) -> None:
        """Allow overriding the warning window for a single run."""
        parser.add_argument(
            "--days",
            type=int,
            default=None,
            help="Override DJANKI_PROTECTION_EXPIRY_WARNING_DAYS for this run.",
        )

    def handle(self, *args, **options):
        """Run the sweep and print one summary line."""
        counts = notify_protection_expiry(warning_days=options["days"])
        self.stdout.write(
            self.style.SUCCESS(
                f"sent={counts['sent']} skipped={counts['skipped']} failed={counts['failed']}"
            )
        )
