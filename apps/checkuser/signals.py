"""Authentication signals that feed the CheckUser audit trail."""

from __future__ import annotations

import logging

from django.contrib.auth.signals import user_logged_in
from django.dispatch import receiver

from apps.checkuser.services import record_login

logger = logging.getLogger(__name__)


@receiver(user_logged_in, dispatch_uid="checkuser.record_login")
def record_login_event(sender, request, user, **kwargs) -> None:
    """Record a successful sign-in without ever failing the login itself.

    ``request`` is present for every Django ``login()`` call, including the
    browser sign-in view and the test client. The recorder catches database
    errors on its own; this guard also covers unexpected attribution errors.
    """
    try:
        record_login(request, user)
    except Exception:  # noqa: BLE001 - auditing must never block authentication
        logger.exception("Failed to record CheckUser login event")
