"""Email confirmation, password reset and user-to-user email."""

from __future__ import annotations

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.core.signing import BadSignature, SignatureExpired, TimestampSigner
from django.core.validators import validate_email
from django.utils import timezone

from apps.core.models.site import SiteConfig
from apps.core.permissions import require
from apps.user.exceptions import EmailUnavailable, InvalidEmailToken
from apps.user.models import UserPreferences, WikiUser

CONFIRMATION_SALT = "djanki.email.confirm"
CONFIRMATION_MAX_AGE_SECONDS = 3 * 24 * 60 * 60
"""Confirmation links stay valid for three days."""


def email_available() -> bool:
    """Return whether the site permits outgoing email."""
    backend = getattr(settings, "EMAIL_BACKEND", "")
    return bool(
        SiteConfig.get_solo().email_enabled
        and backend
        and not backend.endswith("dummy.EmailBackend")
    )


def _require_email() -> None:
    """Raise ``EmailUnavailable`` when mail is switched off or unconfigured."""
    if not email_available():
        raise EmailUnavailable("Email is not enabled on this wiki.")


def _clean_address(value: str) -> str:
    """Validate and normalize an email address."""
    address = (value or "").strip()
    if not address:
        raise EmailUnavailable("Enter an email address first.")
    try:
        validate_email(address)
    except ValidationError as exc:
        raise EmailUnavailable("That email address is not valid.") from exc
    return address


def send_email_confirmation(*, user, new_email: str, confirm_url: str) -> None:
    """Send a signed confirmation link for ``new_email``.

    The address is not changed until the link is used, so a mistyped address cannot
    replace a working one.
    """
    _require_email()
    address = _clean_address(new_email)
    token = TimestampSigner(salt=CONFIRMATION_SALT).sign(f"{user.pk}:{address}")
    url = f"{confirm_url}{token}"
    send_mail(
        subject="Confirm your Djanki email address",
        message=(
            f"Hello {user.get_username()},\n\n"
            f"Open this link to confirm {address} for your wiki account:\n\n{url}\n\n"
            "If you did not request this change, you can ignore this message."
        ),
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[address],
        fail_silently=False,
    )


def confirm_email(token: str) -> WikiUser:
    """Consume a confirmation token and store the address it carries.

    Raises:
        InvalidEmailToken: If the token is malformed, expired or belongs to an
            unusable account.
    """
    try:
        value = TimestampSigner(salt=CONFIRMATION_SALT).unsign(
            token,
            max_age=CONFIRMATION_MAX_AGE_SECONDS,
        )
    except (BadSignature, SignatureExpired) as exc:
        raise InvalidEmailToken() from exc

    raw_user_id, separator, address = value.partition(":")
    if not separator or not raw_user_id.isdigit():
        raise InvalidEmailToken()
    try:
        user = WikiUser.objects.get(pk=int(raw_user_id))
    except WikiUser.DoesNotExist as exc:
        raise InvalidEmailToken() from exc
    if user.is_deleted or not user.is_active:
        raise InvalidEmailToken()

    user.email = _clean_address(address)
    user.email_confirmed_at = timezone.now()
    user.save(update_fields=["email", "email_confirmed_at"])
    return user


def send_password_reset(*, user, reset_url: str) -> None:
    """Send a password-reset link to ``user`` when an address is present."""
    _require_email()
    if not user.email or user.is_deleted or not user.is_active:
        return
    send_mail(
        subject="Reset your Djanki password",
        message=(
            f"Hello {user.get_username()},\n\n"
            f"Open this link to choose a new password:\n\n{reset_url}\n\n"
            "If you did not request a reset, you can ignore this message."
        ),
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[user.email],
        fail_silently=False,
    )


def send_new_device_email(
    *,
    user: WikiUser,
    device: str,
    ip_address: str | None,
    sessions_url: str,
) -> None:
    """Notify ``user`` about a sign-in from an unseen device.

    Silent when the address is unconfirmed, email is disabled, or the user
    opted out of email. The caller is responsible for rate limiting.
    """
    _require_email()
    if not user.email or user.email_confirmed_at is None:
        return
    preferences = UserPreferences.objects.filter(user=user).first()
    if preferences is not None and not preferences.email_allow:
        return
    when = timezone.now().strftime("%Y-%m-%d %H:%M UTC")
    send_mail(
        subject="New sign-in to your wiki account",
        message=(
            f"Hello {user.get_username()},\n\n"
            f"A new sign-in to your account was recorded.\n\n"
            f"Device: {device}\n"
            f"IP address: {ip_address or 'unknown'}\n"
            f"Time: {when}\n\n"
            f"If this was you, no action is needed. To review or sign out devices:\n\n"
            f"{sessions_url}\n\n"
            "If this was not you, change your password and sign out all other sessions."
        ),
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[user.email],
        fail_silently=False,
    )


def send_protection_expiry_email(
    *,
    user: WikiUser,
    page_title: str,
    protection_action: str,
    kind: str,
    expires_at,
    page_url: str,
    log_url: str,
) -> None:
    """Tell ``user`` that a page protection has expired or is about to.

    The caller owns eligibility (confirmed address, opt-in) and deduplication; this
    helper only formats and sends the message. ``kind`` is ``"soon"`` or
    ``"expired"``. Send failures are raised so the sweep can count and log them.
    """
    _require_email()
    address = _clean_address(user.email)
    when = expires_at.strftime("%Y-%m-%d %H:%M UTC")
    if kind == "expired":
        subject = f"Protection expired on {page_title}"
        lead = f"The {protection_action} protection on {page_title} expired on {when}."
    else:
        subject = f"Protection expiring soon on {page_title}"
        lead = f"The {protection_action} protection on {page_title} expires on {when}."
    send_mail(
        subject=f"[Djanki] {subject}",
        message=(
            f"Hello {user.get_username()},\n\n"
            f"{lead}\n\n"
            f"Review the page: {page_url}\n"
            f"Protection log: {log_url}\n\n"
            "You received this message because you set the protection or watch the "
            "page. Change your email options in preferences to stop these notices."
        ),
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[address],
        fail_silently=False,
    )


def send_user_email(*, sender, target, subject: str, body: str) -> None:
    """Send one wiki-mediated email from ``sender`` to ``target``.

    Both addresses stay private: the message is sent from the site address and only
    names the sender. Requires ``user.send_email`` and a confirmed sender address;
    the recipient can opt out in preferences.
    """
    require(sender, "send_email")
    _require_email()
    if not sender.email or sender.email_confirmed_at is None:
        raise EmailUnavailable("Confirm your own email address before emailing others.")
    if target.is_deleted or not target.is_active or not target.email:
        raise EmailUnavailable("That user cannot receive email.")

    preferences = UserPreferences.objects.filter(user=target).first()
    if preferences is not None and not preferences.email_allow:
        raise EmailUnavailable("That user does not accept email.")
    if preferences is not None and not preferences.email_allow_new_users:
        if not sender.groups.filter(name="autoconfirmed").exists():
            raise EmailUnavailable("That user only accepts email from autoconfirmed users.")

    clean_subject = (subject or "").strip()
    clean_body = (body or "").strip()
    if not clean_subject or not clean_body:
        raise EmailUnavailable("A subject and a message are required.")
    if len(clean_subject) > 200 or len(clean_body) > 5000:
        raise EmailUnavailable("That message is too long.")

    send_mail(
        subject=f"[Djanki] {clean_subject}",
        message=(
            f"{clean_body}\n\n"
            f"— sent through the wiki by {sender.get_username()}.\n"
            "Reply through the wiki; this message does not reveal either address."
        ),
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[target.email],
        fail_silently=False,
    )
