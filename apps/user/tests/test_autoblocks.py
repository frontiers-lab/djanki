"""Subsequent-IP autoblocks derived from private auth and session projections."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from django.db.models import Q
from django.test import Client
from django.utils import timezone

from apps.user.models import AuthEvent, Block, UserSession
from apps.user.services.blocks import (
    block_user,
    recent_ips_for_user,
    unblock_user,
)
from tests.factories import make_user

pytestmark = pytest.mark.django_db


def _auth_event(user, ip: str, *, age_minutes: int = 0) -> AuthEvent:
    """Create one auth event, optionally moving it outside the lookback window."""
    event = AuthEvent.objects.create(event="auth.login", user=user, ip_address=ip)
    if age_minutes:
        AuthEvent.objects.filter(pk=event.pk).update(
            created_at=timezone.now() - timedelta(minutes=age_minutes)
        )
    return event


def _session(user, ip: str, *, age_minutes: int = 0) -> UserSession:
    """Create one session projection row with a unique key and recent activity."""
    now = timezone.now()
    return UserSession.objects.create(
        session_key=uuid.uuid4().hex,
        user=user,
        device="Test",
        ip_address=ip,
        last_seen_at=now - timedelta(minutes=age_minutes),
        expires_at=now + timedelta(hours=1),
    )


def _derived_ips(source: Block) -> set[str | None]:
    """Return the IPs of every derived row for ``source``."""
    return set(Block.objects.filter(autoblock_source=source).values_list("target_ip", flat=True))


def test_autoblock_covers_recent_events_sessions_and_last_ip(user):
    """Every recently observed address is covered, not only last_used_ip."""
    target = make_user(username="autoblock-history")
    target.last_used_ip = "203.0.113.10"
    target.save(update_fields=["last_used_ip"])
    _auth_event(target, "203.0.113.11")
    _auth_event(target, "203.0.113.12")
    _session(target, "203.0.113.13")

    source = block_user(target=target, blocked_by=user, autoblock=True, reason="abuse")

    assert _derived_ips(source) == {
        "203.0.113.10",
        "203.0.113.11",
        "203.0.113.12",
        "203.0.113.13",
    }


def test_autoblock_ignores_old_and_unrelated_ips(user):
    """The lookback bounds history, and another account's address never leaks in."""
    target = make_user(username="autoblock-bounded")
    _auth_event(target, "203.0.113.20", age_minutes=60 * 48)
    _auth_event(target, "203.0.113.21")
    other = make_user(username="autoblock-other")
    _auth_event(other, "203.0.113.22")

    source = block_user(target=target, blocked_by=user, autoblock=True)

    ips = _derived_ips(source)
    assert "203.0.113.21" in ips
    assert "203.0.113.20" not in ips
    assert "203.0.113.22" not in ips


def test_autoblock_respects_the_configured_count(user, settings):
    """The number of derived rows is bounded even when more addresses exist."""
    settings.DJANKI_AUTOBLOCK_MAX_IPS = 2
    target = make_user(username="autoblock-count")
    for index in range(4):
        _auth_event(target, f"203.0.113.{30 + index}")

    source = block_user(target=target, blocked_by=user, autoblock=True)

    assert len(_derived_ips(source)) == 2


def test_autoblock_requires_an_explicit_source_request(user):
    """A normal block never creates IP rows, even when history is available."""
    target = make_user(username="autoblock-explicit")
    _auth_event(target, "203.0.113.35")

    source = block_user(target=target, blocked_by=user, autoblock=False)

    assert _derived_ips(source) == set()


def test_recent_ips_are_deduplicated_and_ordered(user):
    """The helper returns distinct addresses, newest first, without invalid values."""
    target = make_user(username="autoblock-dedupe")
    target.last_used_ip = "203.0.113.50"
    target.save(update_fields=["last_used_ip"])
    _auth_event(target, "203.0.113.50")
    _auth_event(target, "203.0.113.51")
    _session(target, "203.0.113.51")

    assert recent_ips_for_user(target) == ["203.0.113.50", "203.0.113.51"]


def test_autoblock_expiry_matches_the_source_and_deactivates(user):
    """Derived rows inherit the source expiry and stop matching when it passes."""
    target = make_user(username="autoblock-expiry")
    _auth_event(target, "203.0.113.40")
    expires_at = timezone.now() + timedelta(hours=1)

    source = block_user(
        target=target,
        blocked_by=user,
        autoblock=True,
        expires_at=expires_at,
    )
    derived = list(Block.objects.filter(autoblock_source=source))

    assert derived
    assert all(block.expires_at == expires_at for block in derived)
    Block.objects.filter(Q(pk=source.pk) | Q(autoblock_source=source)).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )
    assert Block.active_blocks_for_ip("203.0.113.40") == []


def test_unblocking_the_source_lifts_every_historical_ip(user):
    """Lifting the user block also lifts each derived address row."""
    target = make_user(username="autoblock-unblock")
    _auth_event(target, "203.0.113.41")
    _auth_event(target, "203.0.113.42")
    source = block_user(target=target, blocked_by=user, autoblock=True)

    assert len(_derived_ips(source)) == 2
    assert unblock_user(target=target, unblocked_by=user) == 3
    assert Block.active_blocks_for_ip("203.0.113.41") == []
    assert Block.active_blocks_for_ip("203.0.113.42") == []


def test_subsequent_ip_is_autoblocked_after_an_address_change(user):
    """A blocked account's next address becomes a derived soft block on first use."""
    target = make_user(username="autoblock-subsequent")
    target.last_used_ip = "203.0.113.60"
    target.save(update_fields=["last_used_ip"])
    source = block_user(target=target, blocked_by=user, autoblock=True)
    assert not Block.objects.filter(
        autoblock_source=source,
        target_ip="203.0.113.61",
    ).exists()

    client = Client()
    client.force_login(target)
    response = client.get("/preferences/", REMOTE_ADDR="203.0.113.61")

    assert response.status_code == 200
    assert Block.objects.filter(
        autoblock_source=source,
        target_ip="203.0.113.61",
    ).exists()


def test_source_user_sees_its_user_block_not_an_ip_error(user):
    """The derived row never replaces the specific explanation for its own account."""
    target = make_user(username="autoblock-source")
    target.last_used_ip = "203.0.113.70"
    target.save(update_fields=["last_used_ip"])
    block_user(target=target, blocked_by=user, autoblock=True, reason="source block")
    client = Client()
    client.force_login(target)

    response = client.post(
        "/edit/Blocked%20Target",
        {"main": "text", "base_revid": 0, "comment": ""},
        REMOTE_ADDR="203.0.113.70",
    )

    assert response.status_code == 403
    assert b"ip_blocked" not in response.content
    assert "You are blocked from making this change" in response.content.decode()
