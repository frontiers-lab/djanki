"""Email confirmation, password reset and user-to-user email."""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.mail import EmailMessage, send_mail
from django.core.signing import BadSignature, SignatureExpired, TimestampSigner
from django.core.validators import validate_email
from django.utils import timezone

from apps.core.models.site import SiteConfig
from apps.core.permissions import require
from apps.core.services.hooks_helpers import filter_email_envelope
from apps.user.exceptions import EmailUnavailable, InvalidEmailToken
from apps.user.models import UserPreferences, WikiUser
from common.hooks import HookVeto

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


def _envelope(
    *,
    to: Iterable[str],
    subject: str,
    body: str,
) -> dict[str, object]:
    """Build the canonical mapping passed to the ``email.send`` filter."""
    return {
        "to": [address for address in to],
        "subject": subject,
        "body": body,
        "from_email": settings.DEFAULT_FROM_EMAIL,
        "reply_to": None,
        "headers": {},
    }


def _normalize_addresses(value: object) -> list[str]:
    """Coerce a plugin-supplied recipient value into a clean address list."""
    if value is None:
        return []
    if isinstance(value, str):
        values = [value]
    elif isinstance(value, (list, tuple)):
        values = list(value)
    else:
        raise EmailUnavailable("A plugin returned an invalid email recipient list")
    return [str(item).strip() for item in values if str(item).strip()]


def _send_envelope(
    envelope: Mapping[str, object],
    *,
    actor,
    kind: str,
) -> int:
    """Run the ``email.send`` filter and deliver the resulting envelope.

    A listener may rewrite recipients, subject, body, sender, ``reply_to`` or
    headers, return an empty recipient list to suppress delivery, or raise
    ``HookVeto`` to refuse it. A veto is translated into ``EmailUnavailable`` so
    the web and API layers surface a normal domain error.
    """
    try:
        effective = filter_email_envelope(envelope, actor=actor, kind=kind)
    except HookVeto as exc:
        raise EmailUnavailable(str(exc) or "The message was refused by a plugin") from exc

    recipients = _normalize_addresses(effective.get("to"))
    subject = effective.get("subject")
    body = effective.get("body")
    if not isinstance(subject, str) or not isinstance(body, str):
        raise EmailUnavailable("A plugin returned an invalid email envelope")
    if not recipients:
        return 0

    from_email = effective.get("from_email") or settings.DEFAULT_FROM_EMAIL
    reply_to = effective.get("reply_to")
    headers = effective.get("headers") or {}
    if not isinstance(headers, Mapping):
        raise EmailUnavailable("A plugin returned invalid email headers")
    reply_addresses = _normalize_addresses(reply_to)

    if reply_addresses or headers:
        message = EmailMessage(
            subject=subject,
            body=body,
            from_email=str(from_email),
            to=recipients,
            reply_to=reply_addresses,
            headers={str(key): str(value) for key, value in headers.items()},
        )
        return message.send(fail_silently=False)
    return send_mail(
        subject=subject,
        message=body,
        from_email=str(from_email),
        recipient_list=recipients,
        fail_silently=False,
    )


def send_email_confirmation(*, user, new_email: str, confirm_url: str) -> None:
    """Send a signed confirmation link for ``new_email``.

    The address is not changed until the link is used, so a mistyped address cannot
    replace a working one.
    """
    _require_email()
    address = _clean_address(new_email)
    token = TimestampSigner(salt=CONFIRMATION_SALT).sign(f"{user.pk}:{address}")
    url = f"{confirm_url}{token}"
    _send_envelope(
        _envelope(
            to=[address],
            subject="Confirm your Djanki email address",
            body=(
                f"Hello {user.get_username()},\n\n"
                f"Open this link to confirm {address} for your wiki account:\n\n{url}\n\n"
                "If you did not request this change, you can ignore this message."
            ),
        ),
        actor=user,
        kind="confirmation",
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
    _send_envelope(
        _envelope(
            to=[user.email],
            subject="Reset your Djanki password",
            body=(
                f"Hello {user.get_username()},\n\n"
                f"Open this link to choose a new password:\n\n{reset_url}\n\n"
                "If you did not request a reset, you can ignore this message."
            ),
        ),
        actor=user,
        kind="password_reset",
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
    _send_envelope(
        _envelope(
            to=[user.email],
            subject="New sign-in to your wiki account",
            body=(
                f"Hello {user.get_username()},\n\n"
                f"A new sign-in to your account was recorded.\n\n"
                f"Device: {device}\n"
                f"IP address: {ip_address or 'unknown'}\n"
                f"Time: {when}\n\n"
                f"If this was you, no action is needed. To review or sign out devices:\n\n"
                f"{sessions_url}\n\n"
                "If this was not you, change your password and sign out all other sessions."
            ),
        ),
        actor=user,
        kind="new_device",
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
    _send_envelope(
        _envelope(
            to=[address],
            subject=f"[Djanki] {subject}",
            body=(
                f"Hello {user.get_username()},\n\n"
                f"{lead}\n\n"
                f"Review the page: {page_url}\n"
                f"Protection log: {log_url}\n\n"
                "You received this message because you set the protection or watch the "
                "page. Change your email options in preferences to stop these notices."
            ),
        ),
        actor=user,
        kind="protection_expiry",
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

    _send_envelope(
        _envelope(
            to=[target.email],
            subject=f"[Djanki] {clean_subject}",
            body=(
                f"{clean_body}\n\n"
                f"— sent through the wiki by {sender.get_username()}.\n"
                "Reply through the wiki; this message does not reveal either address."
            ),
        ),
        actor=sender,
        kind="user",
    )


def send_watchlist_change_email(
    *,
    user: WikiUser,
    page_title: str,
    editor: str,
    comment: str,
    revision_url: str,
    page_url: str,
    minor: bool = False,
    bot: bool = False,
) -> None:
    """Tell ``user`` that a watched page received a new revision.

    The caller owns eligibility (confirmed address, both email opt-ins) and
    deduplication; this helper only formats and sends one plain-text message. The
    caller passes already absolute links. Delivery failures are raised so the sweep
    can count them and leave the notice unrecorded for a retry.
    """
    _require_email()
    address = _clean_address(user.email)
    flags = [label for label, enabled in (("minor", minor), ("bot", bot)) if enabled]
    suffix = f" ({', '.join(flags)} edit)" if flags else ""
    summary = comment.strip() or "(no edit summary)"
    _send_envelope(
        _envelope(
            to=[address],
            subject=f"[Djanki] {page_title} was changed",
            body=(
                f"Hello {user.get_username()},\n\n"
                f"{editor} changed the wiki page {page_title}{suffix}.\n\n"
                f"Summary: {summary}\n"
                f"Revision: {revision_url}\n"
                f"Page: {page_url}\n\n"
                "You received this message because you watch this page and enabled email "
                "notifications for watched pages. Change your watchlist email option in "
                "preferences to stop these notices."
            ),
        ),
        actor=user,
        kind="watchlist_change",
    )
