"""Authentication classes that record a user's most recently observed IP."""

import json
import uuid
from base64 import b64encode
from datetime import timedelta
from urllib.error import HTTPError, URLError
from urllib.parse import quote_plus, urlencode
from urllib.request import HTTPRedirectHandler, Request as UrlRequest, build_opener

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.utils import timezone

from rest_framework.authentication import BaseAuthentication, TokenAuthentication
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.request import Request
from rest_framework.authentication import get_authorization_header

from apps.user.models import ApiToken, BotCredential, WikiUser
from apps.user.services.rights import sync_expired_grants

_DUMMY_PASSWORD_HASH = make_password("not-a-real-bot-password")


class _NoRedirectHandler(HTTPRedirectHandler):
    """Prevent forwarding OAuth credentials or bearer tokens to redirects."""

    def redirect_request(self, request, file, code, message, headers, new_url):
        """Reject provider redirects instead of following them."""
        return None


class ApiTokenAuthentication(TokenAuthentication):
    """Token authentication with expiry, revocation and last-use tracking."""

    keyword = "Token"
    model = ApiToken

    def authenticate_credentials(self, key: str) -> tuple[WikiUser, ApiToken]:
        """Return ``(user, token)`` or reject missing, expired and revoked tokens."""
        try:
            token = self.model.objects.select_related("user").get(key=key)
        except self.model.DoesNotExist:
            raise AuthenticationFailed("Invalid token.") from None
        now = timezone.now()
        user = token.user
        if (
            token.revoked_at is not None
            or token.expires_at <= now
            or not user.is_active
            or user.is_deleted
        ):
            raise AuthenticationFailed("Token expired or revoked.")
        if token.last_used_at is None or now - token.last_used_at >= timedelta(seconds=60):
            self.model.objects.filter(pk=token.pk).update(last_used_at=now)
            token.last_used_at = now
        sync_expired_grants(user)
        return user, token

    def authenticate(self, request: Request):
        """Authenticate a token and record the user's last-used IP."""
        authenticated = super().authenticate(request)
        if authenticated is None:
            return None
        user, token = authenticated
        if isinstance(user, WikiUser):
            user.record_last_used_ip(request.META.get("REMOTE_ADDR"))
        return user, token


class BotPasswordAuthentication(BaseAuthentication):
    """Authenticate ``Authorization: Bot <credential-uuid>:<secret>`` requests."""

    def authenticate(self, request: Request):
        """Validate a hashed, active bot credential and record its last-use time."""
        parts = get_authorization_header(request).split()
        if not parts or parts[0].lower() != b"bot":
            return None
        if len(parts) != 2:
            raise AuthenticationFailed("Invalid bot credentials")
        try:
            credential_value = parts[1].decode("ascii")
            credential_id, separator, secret = credential_value.partition(":")
            parsed_id = uuid.UUID(credential_id)
        except (UnicodeDecodeError, ValueError) as exc:
            raise AuthenticationFailed("Invalid bot credentials") from exc
        if not separator or not secret:
            raise AuthenticationFailed("Invalid bot credentials")

        credential = (
            BotCredential.objects.select_related("user").filter(credential_id=parsed_id).first()
        )
        if credential is not None:
            sync_expired_grants(credential.user)
        password_hash = credential.password_hash if credential else _DUMMY_PASSWORD_HASH
        secret_matches = check_password(secret, password_hash)
        if (
            credential is None
            or not secret_matches
            or not credential.is_active
            or not credential.user.is_active
            or credential.user.is_deleted
            or not credential.user.has_perm("user.bot")
        ):
            raise AuthenticationFailed("Invalid bot credentials")

        credential.last_used_at = timezone.now()
        credential.save(update_fields=["last_used_at"])
        credential.user.record_last_used_ip(request.META.get("REMOTE_ADDR"))
        return credential.user, credential

    def authenticate_header(self, request: Request) -> str:
        """Return the authentication challenge scheme."""
        return "Bot"


class OAuth2IntrospectionAuthentication(BaseAuthentication):
    """Authenticate OAuth2 bearer tokens through a configured HTTPS introspection API."""

    timeout_seconds = 5
    max_response_bytes = 65536

    def authenticate(self, request: Request):
        """Introspect a bearer token and map its username to an active wiki user."""
        parts = get_authorization_header(request).split()
        if not parts or parts[0].lower() != b"bearer":
            return None
        if len(parts) != 2:
            raise AuthenticationFailed("Invalid bearer token")
        try:
            token = parts[1].decode("ascii")
        except UnicodeDecodeError as exc:
            raise AuthenticationFailed("Invalid bearer token") from exc

        endpoint = getattr(settings, "OAUTH2_INTROSPECTION_URL", "")
        client_id = getattr(settings, "OAUTH2_CLIENT_ID", "")
        client_secret = getattr(settings, "OAUTH2_CLIENT_SECRET", "")
        if not endpoint or not client_id or not client_secret:
            raise AuthenticationFailed("OAuth2 introspection is not configured")

        encoded_credentials = b64encode(
            f"{quote_plus(client_id)}:{quote_plus(client_secret)}".encode("utf-8")
        ).decode("ascii")
        oauth_request = UrlRequest(
            endpoint,
            data=urlencode({"token": token}).encode("ascii"),
            headers={
                "Authorization": f"Basic {encoded_credentials}",
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
            },
            method="POST",
        )
        try:
            opener = build_opener(_NoRedirectHandler())
            with opener.open(oauth_request, timeout=self.timeout_seconds) as response:
                body = response.read(self.max_response_bytes + 1)
        except (HTTPError, URLError, TimeoutError, OSError) as exc:
            raise AuthenticationFailed("OAuth2 provider is unavailable") from exc
        if len(body) > self.max_response_bytes:
            raise AuthenticationFailed("OAuth2 introspection response is too large")
        try:
            payload = json.loads(body)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise AuthenticationFailed("Invalid OAuth2 introspection response") from exc
        if not isinstance(payload, dict) or payload.get("active") is not True:
            raise AuthenticationFailed("Invalid bearer token")

        username = payload.get("username") or payload.get("preferred_username")
        if not isinstance(username, str) or not username:
            raise AuthenticationFailed("OAuth2 token has no mapped username")
        user = WikiUser.objects.filter(
            username=username,
            is_active=True,
            is_deleted=False,
        ).first()
        if user is None:
            raise AuthenticationFailed("OAuth2 token user is not registered")
        sync_expired_grants(user)
        user.record_last_used_ip(request.META.get("REMOTE_ADDR"))
        return user, {"provider": "oauth2"}

    def authenticate_header(self, request: Request) -> str:
        """Return the standard bearer-token challenge."""
        return "Bearer"
