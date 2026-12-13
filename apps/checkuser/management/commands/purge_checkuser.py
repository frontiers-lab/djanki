"""Delete CheckUser events outside the configured retention window."""

from __future__ import annotations

from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.checkuser.models import CheckUserEvent


class Command(BaseCommand):
    """Purge CheckUser events older than the retention window."""

    help = (
        "Delete CheckUser events older than the retention window "
        "(default: DJANKI_CHECKUSER_RETENTION_DAYS, 90 days)."
    )

    def add_arguments(self, parser) -> None:
        """Allow an explicit retention window in days."""
        parser.add_argument(
            "--days",
            type=int,
            default=None,
            help="Retention window in days; defaults to the site setting.",
        )

    def handle(self, *args, **options) -> None:
        """Delete old rows and report how many were removed."""
        days = options["days"]
        if days is None:
            days = int(getattr(settings, "DJANKI_CHECKUSER_RETENTION_DAYS", 90))
        if days < 0:
            raise CommandError("--days must be zero or greater")
        cutoff = timezone.now() - timedelta(days=days)
        deleted, _ = CheckUserEvent.objects.filter(timestamp__lt=cutoff).delete()
        self.stdout.write(f"Purged {deleted} CheckUser event(s) older than {days} day(s).")
