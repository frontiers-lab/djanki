"""Tests for TOTP primitives, enrollment and replay protection."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone

import pytest
from django.utils import timezone as django_timezone

from apps.user.exceptions import (
    InvalidTOTPCode,
    InvalidTOTPPassword,
    TOTPAlreadyEnabled,
    TOTPNotEnabled,
)
from apps.user.models import UserTOTP
from apps.user.services.totp import (
    confirm_enrollment,
    disable_totp,
    enrollment_uri,
    generate_recovery_codes,
    generate_secret,
    hash_recovery_code,
    has_confirmed_totp,
    hotp,
    normalize_recovery_code,
    provisioning_uri,
    regenerate_recovery_codes,
    start_enrollment,
    totp_code,
    verify_code,
    verify_recovery_code,
    verify_totp_for_user,
)

pytestmark = pytest.mark.django_db

RFC_SECRET = base64.b32encode(b"12345678901234567890").decode("ascii").rstrip("=")
"""The SHA-1 test secret from RFC 6238, base32-encoded as the service stores it."""


@pytest.mark.parametrize(
    ("timestamp", "expected"),
    [
        (59, "94287082"),
        (1111111109, "07081804"),
        (1111111111, "14050471"),
        (1234567890, "89005924"),
        (2000000000, "69279037"),
        (20000000000, "65353130"),
    ],
)
def test_rfc6238_reference_vectors(timestamp, expected):
    """The implementation reproduces the RFC 6238 SHA-1 vectors at eight digits."""
    moment = datetime.fromtimestamp(timestamp, tz=timezone.utc)
    assert totp_code(RFC_SECRET, at=moment, digits=8) == expected


def test_hotp_rejects_invalid_inputs():
    """Negative counters, wrong digit counts and malformed secrets fail loudly."""
    with pytest.raises(ValueError):
        hotp(RFC_SECRET, -1)
    with pytest.raises(ValueError):
        hotp(RFC_SECRET, 0, digits=5)
    with pytest.raises(ValueError):
        hotp("", 0)


def test_verify_code_accepts_the_window_and_rejects_far_codes():
    """A code is accepted one step before or after its own step, and nowhere else."""
    secret = generate_secret()
    moment = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    step = int(moment.timestamp() // 30)
    code = totp_code(secret, at=moment)
    assert verify_code(secret, code, at=moment) == step
    assert verify_code(secret, code, at=moment + timedelta(seconds=30)) == step
    assert verify_code(secret, code, at=moment - timedelta(seconds=30)) == step
    assert verify_code(secret, code, at=moment + timedelta(seconds=90)) is None


def test_verify_code_rejects_non_numeric_and_wrong_codes():
    """Non-numeric, wrong-length and different codes never match."""
    secret = generate_secret()
    moment = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    actual = totp_code(secret, at=moment)
    wrong = "000000" if actual != "000000" else "111111"
    assert verify_code(secret, "abcdef", at=moment) is None
    assert verify_code(secret, "12345", at=moment) is None
    assert verify_code(secret, wrong, at=moment) is None


def test_totp_code_is_six_digits_by_default():
    """The default code is exactly six decimal digits."""
    code = totp_code(generate_secret())
    assert len(code) == 6
    assert code.isdigit()


def test_provisioning_uri_contains_secret_and_issuer():
    """The otpauth URI carries the secret, issuer, algorithm, digits and period."""
    secret = generate_secret()
    uri = provisioning_uri(secret, account_name="alice", issuer="Test Wiki")
    assert uri.startswith("otpauth://totp/Test%20Wiki:alice?")
    assert f"secret={secret}" in uri
    assert "issuer=Test+Wiki" in uri
    assert "algorithm=SHA1" in uri
    assert "digits=6" in uri
    assert "period=30" in uri


def test_enrollment_uri_uses_the_site_name(plain_user):
    """Enrollment labels the account with the configured site name."""
    secret = generate_secret()
    uri = enrollment_uri(plain_user, secret)
    assert uri.startswith("otpauth://totp/")
    assert plain_user.username in uri


def test_recovery_codes_are_hashed_and_normalized():
    """Recovery code digests never equal the plaintext and accept display variants."""
    codes = generate_recovery_codes()
    assert len(codes) == 10
    first = codes[0]
    assert hash_recovery_code(first) != first
    assert normalize_recovery_code(first.lower()) == first.replace("-", "")


def test_recovery_code_is_single_use(plain_user):
    """A consumed recovery code cannot be used again; other codes still work."""
    codes = generate_recovery_codes()
    UserTOTP.objects.create(
        user=plain_user,
        secret=generate_secret(),
        confirmed_at=django_timezone.now(),
        recovery_code_hashes=[hash_recovery_code(code) for code in codes],
    )
    assert verify_recovery_code(plain_user, codes[0].lower())
    assert not verify_recovery_code(plain_user, codes[0])
    assert verify_recovery_code(plain_user, codes[1].replace("-", " "))
    totp = UserTOTP.objects.get(user=plain_user)
    assert totp.recovery_codes_remaining == 8


def test_totp_replay_is_rejected_and_the_next_step_is_accepted(plain_user):
    """The same step cannot be replayed, but the next step can authenticate."""
    moment = django_timezone.now().replace(microsecond=0)
    secret = generate_secret()
    UserTOTP.objects.create(user=plain_user, secret=secret, confirmed_at=moment)
    code = totp_code(secret, at=moment)
    assert verify_totp_for_user(plain_user, code, at=moment)
    assert not verify_totp_for_user(plain_user, code, at=moment)
    assert not verify_totp_for_user(plain_user, code, at=moment + timedelta(seconds=30))
    assert verify_totp_for_user(
        plain_user,
        totp_code(secret, at=moment + timedelta(seconds=30)),
        at=moment + timedelta(seconds=30),
    )


def test_unconfirmed_row_never_authenticates(plain_user):
    """An in-progress enrollment is not a second factor."""
    totp = start_enrollment(plain_user)
    assert not has_confirmed_totp(plain_user)
    assert not verify_totp_for_user(plain_user, totp_code(totp.secret))
    assert not verify_recovery_code(plain_user, generate_recovery_codes()[0])


def test_start_enrollment_reuses_the_same_secret(plain_user):
    """Opening the enrollment page twice does not rotate the pending secret."""
    first = start_enrollment(plain_user)
    second = start_enrollment(plain_user)
    assert first.pk == second.pk
    assert first.secret == second.secret
    assert first.is_confirmed is False


def test_confirm_enrollment_returns_codes_and_spends_the_step(plain_user):
    """Confirmation stores hashes, consumes the proof step and returns plaintext once."""
    moment = django_timezone.now().replace(microsecond=0)
    totp = start_enrollment(plain_user)
    with pytest.raises(InvalidTOTPCode):
        confirm_enrollment(plain_user, "000000", at=moment)
    code = totp_code(totp.secret, at=moment)
    codes = confirm_enrollment(plain_user, code, at=moment)
    assert len(codes) == 10
    totp.refresh_from_db()
    assert totp.is_confirmed
    assert totp.last_used_step == int(moment.timestamp() // 30)
    assert totp.recovery_codes_remaining == 10
    stored = totp.recovery_code_hashes[0]
    assert stored == hash_recovery_code(codes[0])
    assert stored != codes[0]
    with pytest.raises(TOTPAlreadyEnabled):
        start_enrollment(plain_user)
    with pytest.raises(TOTPAlreadyEnabled):
        confirm_enrollment(plain_user, code, at=moment)


def test_disable_requires_the_password_and_a_code(plain_user):
    """Disabling checks the password first and accepts a one-time recovery code."""
    moment = django_timezone.now().replace(microsecond=0)
    totp = start_enrollment(plain_user)
    codes = confirm_enrollment(plain_user, totp_code(totp.secret, at=moment), at=moment)
    with pytest.raises(InvalidTOTPPassword):
        disable_totp(plain_user, password="wrong", code=codes[0], at=moment)
    assert UserTOTP.objects.filter(user=plain_user).exists()
    with pytest.raises(InvalidTOTPCode):
        disable_totp(plain_user, password="factory-password", code="not-a-code", at=moment)
    disable_totp(plain_user, password="factory-password", code=codes[0], at=moment)
    assert not UserTOTP.objects.filter(user=plain_user).exists()
    with pytest.raises(TOTPNotEnabled):
        disable_totp(plain_user, password="factory-password", code=codes[1], at=moment)


def test_regenerate_replaces_every_recovery_code(plain_user):
    """Regeneration needs a current TOTP code and invalidates the old list."""
    moment = django_timezone.now().replace(microsecond=0)
    totp = start_enrollment(plain_user)
    old_codes = confirm_enrollment(plain_user, totp_code(totp.secret, at=moment), at=moment)
    with pytest.raises(InvalidTOTPPassword):
        regenerate_recovery_codes(
            plain_user,
            password="wrong",
            code=totp_code(totp.secret, at=moment + timedelta(seconds=30)),
            at=moment + timedelta(seconds=30),
        )
    new_codes = regenerate_recovery_codes(
        plain_user,
        password="factory-password",
        code=totp_code(totp.secret, at=moment + timedelta(seconds=30)),
        at=moment + timedelta(seconds=30),
    )
    assert len(new_codes) == 10
    assert set(new_codes) != set(old_codes)
    assert not verify_recovery_code(plain_user, old_codes[0])
    assert verify_recovery_code(plain_user, new_codes[0])
