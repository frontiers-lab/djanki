"""RFC 6238 TOTP primitives, enrollment and sign-in verification (ADR 0064).

The module uses only the standard library. Codes are HMAC-SHA1 one-time
passwords over 30-second steps with six digits and a +/- one-step acceptance
window, which is what common authenticator apps implement. Recovery codes are
one-time, keyed HMAC-SHA256 digests so the database never stores a usable code.

The TOTP secret itself must stay readable by the server, so it is stored as a
base32 string rather than a hash. Protect the database and backups accordingly;
see ``docs/arch/decisions/0064-totp-two-factor.md``.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import secrets
import struct
from datetime import datetime
from urllib.parse import quote, urlencode

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.core.models import SiteConfig
from apps.user.exceptions import (
    InvalidTOTPCode,
    InvalidTOTPPassword,
    TOTPAlreadyEnabled,
    TOTPNotEnabled,
    TOTPNotStarted,
)
from apps.user.models import UserTOTP, WikiUser

STEP_SECONDS = 30
"""Length of one TOTP time step in seconds."""

DIGITS = 6
"""Number of decimal digits in a code."""

WINDOW = 1
"""Accepted steps on either side of the current step."""

SECRET_BYTES = 20
"""Entropy of a generated secret; RFC 4226 recommends at least 128 bits."""

RECOVERY_CODE_COUNT = 10
"""Number of one-time recovery codes issued per enrollment."""

RECOVERY_CODE_LENGTH = 10
"""Characters per recovery code, excluding the display separator."""

RECOVERY_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
"""Unambiguous uppercase alphabet for recovery codes (no I, O, 0 or 1)."""

_RECOVERY_HASH_PREFIX = b"djanki-totp-recovery:"
"""Domain separator so the digest cannot collide with another HMAC use."""


def generate_secret() -> str:
    """Return a new random base32 secret without padding."""
    return base64.b32encode(secrets.token_bytes(SECRET_BYTES)).decode("ascii").rstrip("=")


def _decode_secret(secret: str) -> bytes:
    """Decode a base32 TOTP secret, restoring the padding the storage omits.

    Raises:
        ValueError: If the secret is empty or is not valid base32.
    """
    normalized = (secret or "").strip().upper().replace(" ", "")
    if not normalized:
        raise ValueError("TOTP secret is empty")
    padding = "=" * (-len(normalized) % 8)
    try:
        return base64.b32decode(normalized + padding, casefold=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("TOTP secret is not valid base32") from exc


def hotp(secret: str, counter: int, *, digits: int = DIGITS) -> str:
    """Return the RFC 4226 HOTP value for ``counter`` as a zero-padded string.

    Raises:
        ValueError: If ``counter`` is negative, ``digits`` is outside 6..10, or
            the secret is not valid base32.
    """
    if counter < 0:
        raise ValueError("HOTP counter must not be negative")
    if not 6 <= digits <= 10:
        raise ValueError("HOTP digits must be between 6 and 10")
    digest = hmac.new(
        _decode_secret(secret),
        struct.pack(">Q", counter),
        hashlib.sha1,
    ).digest()
    offset = digest[-1] & 0x0F
    binary = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(binary % (10**digits)).zfill(digits)


def totp_code(
    secret: str,
    *,
    at: datetime | None = None,
    step: int = STEP_SECONDS,
    digits: int = DIGITS,
) -> str:
    """Return the TOTP value for ``at`` (default now) and the configured step."""
    moment = at or timezone.now()
    return hotp(secret, int(moment.timestamp() // step), digits=digits)


def verify_code(
    secret: str,
    code: str,
    *,
    at: datetime | None = None,
    step: int = STEP_SECONDS,
    digits: int = DIGITS,
    window: int = WINDOW,
) -> int | None:
    """Return the accepted time step for ``code``, or ``None`` when it does not match.

    The comparison is constant-time. A non-numeric or wrong-length code is
    rejected without computing any candidate. A matched step is returned so the
    caller can persist it and reject a replay.
    """
    normalized = (code or "").strip().replace(" ", "")
    if len(normalized) != digits or not normalized.isdigit():
        return None
    moment = at or timezone.now()
    current = int(moment.timestamp() // step)
    for offset in range(-window, window + 1):
        candidate = current + offset
        if candidate < 0:
            continue
        expected = hotp(secret, candidate, digits=digits)
        if secrets.compare_digest(normalized, expected):
            return candidate
    return None


def provisioning_uri(secret: str, *, account_name: str, issuer: str) -> str:
    """Return an ``otpauth://totp/...`` URI for manual or QR enrollment.

    ``issuer`` labels the site in authenticator apps and may be empty, in which
    case it defaults to ``Djanki``. The account name is the wiki username.
    """
    label_issuer = (issuer or "").strip() or "Djanki"
    label = f"{label_issuer}:{account_name}"
    query = {
        "secret": secret,
        "issuer": label_issuer,
        "algorithm": "SHA1",
        "digits": str(DIGITS),
        "period": str(STEP_SECONDS),
    }
    return f"otpauth://totp/{_quote_label(label)}?{_query_string(query)}"


def _quote_label(label: str) -> str:
    """Percent-encode an otpauth label while keeping its issuer colon readable."""
    return quote(label, safe=":")


def _query_string(values: dict[str, str]) -> str:
    """Encode provisioning query parameters in a stable order."""
    return urlencode(values)


def enrollment_uri(user: WikiUser, secret: str) -> str:
    """Return the provisioning URI for ``user`` using the configured site name."""
    issuer = SiteConfig.get_solo().site_name or "Djanki"
    return provisioning_uri(secret, account_name=user.get_username(), issuer=issuer)


def generate_recovery_codes(count: int = RECOVERY_CODE_COUNT) -> list[str]:
    """Return ``count`` new recovery codes formatted as ``XXXXX-XXXXX``."""
    half = RECOVERY_CODE_LENGTH // 2
    codes: list[str] = []
    for _ in range(count):
        raw = "".join(secrets.choice(RECOVERY_ALPHABET) for _ in range(RECOVERY_CODE_LENGTH))
        codes.append(f"{raw[:half]}-{raw[half:]}")
    return codes


def normalize_recovery_code(code: str) -> str:
    """Return an uppercase recovery code with display separators removed."""
    return "".join(
        character
        for character in (code or "").upper()
        if not character.isspace() and character != "-"
    )


def hash_recovery_code(code: str) -> str:
    """Return the keyed HMAC-SHA256 digest stored for one recovery code.

    ``SECRET_KEY`` is the key, so a database leak alone does not expose usable
    recovery codes. Rotating ``SECRET_KEY`` invalidates outstanding codes; the
    owner can regenerate them with a current authenticator code.
    """
    normalized = normalize_recovery_code(code)
    digest = hmac.new(
        settings.SECRET_KEY.encode("utf-8"),
        _RECOVERY_HASH_PREFIX + normalized.encode("utf-8"),
        hashlib.sha256,
    )
    return digest.hexdigest()


def has_confirmed_totp(user: WikiUser) -> bool:
    """Return whether ``user`` has a confirmed second factor."""
    if not getattr(user, "pk", None):
        return False
    return UserTOTP.objects.filter(user=user, confirmed_at__isnull=False).exists()


def start_enrollment(user: WikiUser) -> UserTOTP:
    """Create or reuse an unconfirmed enrollment row for ``user``.

    A refreshed enrollment page keeps the same secret, so opening the page twice
    does not invalidate the first authenticator entry. A confirmed enrollment is
    never replaced implicitly.

    Raises:
        TOTPAlreadyEnabled: If the account already has a confirmed factor.
    """
    with transaction.atomic():
        totp = UserTOTP.objects.select_for_update().filter(user=user).first()
        if totp is None:
            totp = UserTOTP.objects.create(user=user, secret=generate_secret())
        elif totp.confirmed_at is not None:
            raise TOTPAlreadyEnabled()
        elif not totp.secret:
            totp.secret = generate_secret()
            totp.save(update_fields=["secret", "updated_at"])
        return totp


def confirm_enrollment(
    user: WikiUser,
    code: str,
    *,
    at: datetime | None = None,
) -> list[str]:
    """Confirm an in-progress enrollment and return the plaintext recovery codes.

    The submitted TOTP code proves the authenticator holds the same secret. Its
    time step becomes ``last_used_step``, so the same code cannot immediately be
    replayed at sign-in. Recovery code digests are stored; the plaintext list is
    returned exactly once and is never persisted.

    Raises:
        TOTPNotStarted: If no enrollment row exists.
        TOTPAlreadyEnabled: If the factor is already confirmed.
        InvalidTOTPCode: If the code does not match the enrollment secret.
    """
    with transaction.atomic():
        totp = UserTOTP.objects.select_for_update().filter(user=user).first()
        if totp is None:
            raise TOTPNotStarted()
        if totp.confirmed_at is not None:
            raise TOTPAlreadyEnabled()
        step = verify_code(totp.secret, code, at=at)
        if step is None:
            raise InvalidTOTPCode()
        codes = generate_recovery_codes()
        totp.confirmed_at = timezone.now()
        totp.recovery_code_hashes = [hash_recovery_code(value) for value in codes]
        totp.last_used_step = step
        totp.save(
            update_fields=[
                "confirmed_at",
                "recovery_code_hashes",
                "last_used_step",
                "updated_at",
            ]
        )
        return codes


def verify_totp_for_user(
    user: WikiUser,
    code: str,
    *,
    at: datetime | None = None,
) -> bool:
    """Accept a TOTP code once, updating ``last_used_step`` to reject replays.

    The conditional update is the replay guard: it succeeds only when the matched
    step is newer than the stored one, and it works without relying on row locks
    (SQLite's ``select_for_update`` is a no-op).
    """
    with transaction.atomic():
        totp = (
            UserTOTP.objects.select_for_update()
            .filter(user=user, confirmed_at__isnull=False)
            .first()
        )
        if totp is None:
            return False
        step = verify_code(totp.secret, code, at=at)
        if step is None:
            return False
        updated = (
            UserTOTP.objects.filter(pk=totp.pk)
            .filter(Q(last_used_step__isnull=True) | Q(last_used_step__lt=step))
            .update(last_used_step=step, updated_at=timezone.now())
        )
        return updated == 1


def verify_recovery_code(user: WikiUser, code: str) -> bool:
    """Consume one matching recovery code and return whether it was accepted.

    Every stored digest is compared in constant time. A match removes only that
    digest, so the code can never be used twice. Codes are never compared or
    stored in plaintext.
    """
    normalized = normalize_recovery_code(code)
    if not normalized:
        return False
    digest = hash_recovery_code(normalized)
    with transaction.atomic():
        totp = (
            UserTOTP.objects.select_for_update()
            .filter(user=user, confirmed_at__isnull=False)
            .first()
        )
        if totp is None:
            return False
        hashes = list(totp.recovery_code_hashes or [])
        matched: int | None = None
        for index, stored in enumerate(hashes):
            if secrets.compare_digest(digest, str(stored)):
                matched = index
        if matched is None:
            return False
        del hashes[matched]
        totp.recovery_code_hashes = hashes
        totp.save(update_fields=["recovery_code_hashes", "updated_at"])
        return True


def verify_second_factor(
    user: WikiUser,
    code: str,
    *,
    at: datetime | None = None,
) -> bool:
    """Accept either a TOTP code or a one-time recovery code for sign-in."""
    if verify_totp_for_user(user, code, at=at):
        return True
    return verify_recovery_code(user, code)


def disable_totp(
    user: WikiUser,
    *,
    password: str,
    code: str,
    at: datetime | None = None,
) -> None:
    """Remove ``user``'s second factor after password and code re-entry.

    Either a current TOTP code or an unused recovery code is accepted, so a
    lost authenticator does not lock the owner out of disabling the factor.

    Raises:
        TOTPNotEnabled: If no confirmed factor exists.
        InvalidTOTPPassword: If ``password`` does not match the account.
        InvalidTOTPCode: If neither a TOTP nor a recovery code matches.
    """
    with transaction.atomic():
        totp = (
            UserTOTP.objects.select_for_update()
            .filter(user=user, confirmed_at__isnull=False)
            .first()
        )
        if totp is None:
            raise TOTPNotEnabled()
        if not user.check_password(password):
            raise InvalidTOTPPassword()
        if not verify_second_factor(user, code, at=at):
            raise InvalidTOTPCode()
        totp.delete()


def regenerate_recovery_codes(
    user: WikiUser,
    *,
    password: str,
    code: str,
    at: datetime | None = None,
) -> list[str]:
    """Replace every recovery code and return the new plaintext list once.

    The caller must re-enter the password and prove possession of the
    authenticator with a TOTP code; a recovery code is not accepted here because
    it is the credential being replaced.

    Raises:
        TOTPNotEnabled: If no confirmed factor exists.
        InvalidTOTPPassword: If ``password`` does not match the account.
        InvalidTOTPCode: If ``code`` is not a current TOTP code.
    """
    with transaction.atomic():
        totp = (
            UserTOTP.objects.select_for_update()
            .filter(user=user, confirmed_at__isnull=False)
            .first()
        )
        if totp is None:
            raise TOTPNotEnabled()
        if not user.check_password(password):
            raise InvalidTOTPPassword()
        if not verify_totp_for_user(user, code, at=at):
            raise InvalidTOTPCode()
        codes = generate_recovery_codes()
        UserTOTP.objects.filter(pk=totp.pk).update(
            recovery_code_hashes=[hash_recovery_code(value) for value in codes],
            updated_at=timezone.now(),
        )
        return codes


def recovery_codes_remaining(user: WikiUser) -> int:
    """Return the number of unused recovery codes for ``user``."""
    totp = UserTOTP.objects.filter(user=user, confirmed_at__isnull=False).first()
    if totp is None:
        return 0
    return totp.recovery_codes_remaining
