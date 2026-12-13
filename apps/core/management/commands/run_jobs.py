"""Run due background jobs from cron or a worker loop (ADR 0060)."""

from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError

from apps.core.services.jobs import run_pending_jobs


class Command(BaseCommand):
    """Claim and execute one bounded batch of due background jobs."""

    help = "Run pending background jobs and report processed/failed counts."

    def add_arguments(self, parser) -> None:
        """Add the batch size and single-job options."""
        parser.add_argument(
            "--limit",
            type=int,
            default=100,
            help="Maximum jobs to claim in this pass (default 100).",
        )
        parser.add_argument(
            "--once",
            action="store_true",
            help="Process at most one job, ignoring --limit.",
        )

    def handle(self, *args, **options) -> None:
        """Run one pass and print the processed/failed/retried summary."""
        limit = 1 if options["once"] else options["limit"]
        if limit < 1:
            raise CommandError("--limit must be at least 1")
        counts = run_pending_jobs(limit=limit)
        self.stdout.write(
            self.style.SUCCESS(
                f"processed={counts['processed']} failed={counts['failed']} "
                f"retried={counts['retried']}"
            )
        )
