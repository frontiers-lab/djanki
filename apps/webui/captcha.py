"""Session-based CAPTCHA gate for account and anonymous write paths.

This is the ConfirmEdit-equivalent "simple" mode: a small arithmetic question
issued server-side and stored in the request session. Nothing is persisted in the
database, so the setting can be switched on without a migration and a challenge
disappears when the session ends.

Every function is a no-op when the mode is ``off``; callers decide which routes
are gated so signed-in edits stay exempt.
"""

from __future__ import annotations

import secrets
import time
from typing import Any

from django.conf import settings
from django.http import HttpRequest
from django.utils.translation import gettext

CAPTCHA_SESSION_KEY = "djanki_captcha"
"""Session key holding the pending challenge object."""

CAPTCHA_EXPIRY_SECONDS = 10 * 60
"""A challenge may be answered for ten minutes after it is issued."""

_SIMPLE_MODE = "simple"


def captcha_enabled() -> bool:
    """Return whether ``DJANKI_CAPTCHA`` selects the simple challenge."""
    mode = getattr(settings, "DJANKI_CAPTCHA", "off")
    return str(mode).strip().lower() == _SIMPLE_MODE


def _new_sum() -> tuple[int, int]:
    """Return two operands in ``1..9`` so the answer is always a small positive sum."""
    return 1 + secrets.randbelow(9), 1 + secrets.randbelow(9)


def issue_captcha(request: HttpRequest) -> str:
    """Store a fresh challenge in the session and return its visible question.

    Issuing overwrites any previous challenge, which is what makes a failed
    submission present a new question instead of replaying the same one.
    """
    left, right = _new_sum()
    question = str(gettext("What is %(left)d + %(right)d?") % {"left": left, "right": right})
    request.session[CAPTCHA_SESSION_KEY] = {
        "question": question,
        "answer": str(left + right),
        "issued_at": time.time(),
    }
    return question


def captcha_question(request: HttpRequest, *, required: bool) -> str:
    """Issue and return a challenge question, or ``""`` when the route is exempt."""
    return issue_captcha(request) if required else ""


def verify_captcha(request: HttpRequest, answer: str) -> bool:
    """Consume the pending challenge and report whether ``answer`` is correct.

    The challenge is removed before the comparison, so every submission is
    one-time use. Missing, malformed and expired challenges fail closed. The
    answer comparison uses :func:`secrets.compare_digest` so a wrong response
    cannot be distinguished from a right one by timing.
    """
    stored: Any = request.session.pop(CAPTCHA_SESSION_KEY, None)
    if not isinstance(stored, dict):
        return False
    expected = stored.get("answer")
    issued_at = stored.get("issued_at")
    if not isinstance(expected, str) or not isinstance(issued_at, (int, float)):
        return False
    if time.time() - float(issued_at) > CAPTCHA_EXPIRY_SECONDS:
        return False
    return secrets.compare_digest(expected, str(answer).strip())


def validate_captcha_form(request: HttpRequest, form: Any, *, required: bool) -> bool:
    """Validate a bound form's CAPTCHA answer, adding a field error when it fails.

    ``form`` must be a Django form that carries the ``captcha`` field when
    ``required`` is true. The answer is always consumed when the gate applies;
    the caller issues a fresh question before re-rendering.
    """
    if not required:
        return True
    if verify_captcha(request, request.POST.get("captcha", "")):
        return True
    if not form.has_error("captcha"):
        form.add_error(
            "captcha",
            gettext("That answer is not correct. Try the new question."),
        )
    return False
