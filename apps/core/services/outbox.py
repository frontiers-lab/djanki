"""Outbox relay: deliver pending events to a configurable sink.

The write path only appends :class:`~apps.core.models.outbox.OutboxEvent` rows.
This module drains them in id order and marks ``delivered_at`` after the sink
returns. Delivery is at least once: a crash after the sink call but before the
mark re-delivers the same ``id``, which consumers must treat as an idempotency key
(ADR 0014).
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import timedelta

from django.conf import settings
from django.db.models import F, Q
from django.utils import timezone
from django.utils.module_loading import import_string

from apps.core.models.outbox import OutboxEvent

logger = logging.getLogger(__name__)

OutboxSink = Callable[[dict[str, object]], None]


def log_sink(envelope: dict[str, object]) -> None:
    """Default sink: log envelope metadata without user content.

    Payloads can contain titles, comments and actor names, so the info log carries
    only routing metadata; the full envelope is available at debug level. Point
    ``DJANKI_OUTBOX_SINK`` at a real sink to consume the payload.
    """
    metadata = {key: envelope[key] for key in ("id", "type", "version", "occurred_at", "aggregate")}
    logger.info("outbox event %s", json.dumps(metadata, ensure_ascii=False, sort_keys=True))
    logger.debug("outbox payload %s", json.dumps(envelope, ensure_ascii=False, sort_keys=True))


def resolve_sink(path: str | None = None) -> OutboxSink:
    """Resolve the sink from ``path`` or ``DJANKI_OUTBOX_SINK``.

    Raises:
        TypeError: If the resolved object is not callable.
    """
    configured = getattr(settings, "DJANKI_OUTBOX_SINK", "apps.core.services.outbox.log_sink")
    dotted: str = path or configured
    sink = import_string(dotted)
    if not callable(sink):
        raise TypeError(f"Outbox sink {dotted!r} is not callable")
    return sink


def relay_outbox(*, limit: int = 100, sink: OutboxSink | None = None) -> int:
    """Deliver up to ``limit`` pending events in id order.

    A failing sink records the attempt and error, leaves the event pending and
    does not stop later events. Returns the number of events delivered.
    """
    resolved_sink = sink if sink is not None else resolve_sink()
    delivered = 0
    pending = (
        OutboxEvent.objects.filter(delivered_at__isnull=True)
        .filter(Q(next_attempt_at__isnull=True) | Q(next_attempt_at__lte=timezone.now()))
        .order_by("id")[:limit]
    )
    for event in pending:
        row = OutboxEvent.objects.filter(pk=event.pk, delivered_at__isnull=True)
        try:
            resolved_sink(event.envelope())
        except Exception as exc:  # noqa: BLE001 - a bad event must not stop the relay
            seconds = min(3600, 30 * 2 ** min(event.attempts, 7))
            row.filter(attempts=event.attempts).update(
                attempts=F("attempts") + 1,
                last_error=f"{type(exc).__name__}: {exc}"[:2000],
                next_attempt_at=timezone.now() + timedelta(seconds=seconds),
            )
            logger.exception("outbox delivery failed for %s", event.event_id)
            continue
        delivered += row.update(
            delivered_at=timezone.now(),
            attempts=F("attempts") + 1,
            last_error="",
            next_attempt_at=None,
        )
    return delivered
