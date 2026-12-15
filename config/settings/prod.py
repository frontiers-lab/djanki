import os
from urllib.parse import urlparse

from django.core.exceptions import ImproperlyConfigured

from .base import *  # noqa: F403

DEBUG = False

SECRET_KEY = os.environ["DJANGO_SECRET_KEY"]

oauth_configuration = (
    OAUTH2_INTROSPECTION_URL,  # noqa: F405
    OAUTH2_CLIENT_ID,  # noqa: F405
    OAUTH2_CLIENT_SECRET,  # noqa: F405
)
if any(oauth_configuration) and not all(oauth_configuration):
    raise ImproperlyConfigured(
        "DJANKI_OAUTH2_INTROSPECTION_URL, DJANKI_OAUTH2_CLIENT_ID and "
        "DJANKI_OAUTH2_CLIENT_SECRET must be configured together"
    )
if oauth_configuration[0] and urlparse(oauth_configuration[0]).scheme != "https":
    raise ImproperlyConfigured("The OAuth2 introspection URL must use HTTPS")

ALLOWED_HOSTS = [
    host.strip() for host in os.environ.get("DJANGO_ALLOWED_HOSTS", "").split(",") if host.strip()
]

if not ALLOWED_HOSTS:
    raise ImproperlyConfigured("DJANGO_ALLOWED_HOSTS must contain at least one host")

SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"

# An unconfigured production site must not write confirmation or reset links to logs.
EMAIL_BACKEND = os.environ.get("DJANKI_EMAIL_BACKEND", "").strip() or (
    "django.core.mail.backends.smtp.EmailBackend"
    if os.environ.get("DJANKI_EMAIL_HOST", "").strip()
    else "django.core.mail.backends.dummy.EmailBackend"
)

SECURE_SSL_REDIRECT = True
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SECURE_REFERRER_POLICY = "same-origin"

# HSTS: one year, subdomains, preload-eligible. Only enable preload once the
# deployment is confident every subdomain is HTTPS-only.
SECURE_HSTS_SECONDS = 31536000
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True

# Trust the proxy chain for the scheme; required behind a TLS-terminating reverse
# proxy so request.is_secure() and SECURE_SSL_REDIRECT see the real scheme.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ["DB_NAME"],
        "USER": os.environ["DB_USER"],
        "PASSWORD": os.environ["DB_PASSWORD"],
        "HOST": os.environ.get("DB_HOST", "127.0.0.1"),
        "PORT": os.environ.get("DB_PORT", "5432"),
    }
}

# Rate limiting: anonymous traffic is the abuse surface; authenticated clients get
# a larger budget. Applies to DRF endpoints only (prod), keeping dev/test runs
# unthrottled.
REST_FRAMEWORK = {  # noqa: F405  (extends the base REST_FRAMEWORK)
    **REST_FRAMEWORK,  # noqa: F405
    "DEFAULT_THROTTLE_CLASSES": [
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
    ],
    "DEFAULT_THROTTLE_RATES": {
        "anon": "60/min",
        "user": "240/min",
    },
}

# CSRF origins for the admin and session-authenticated API clients, e.g.
# CSRF_TRUSTED_ORIGINS=https://wiki.example.com (scheme required by Django).
CSRF_TRUSTED_ORIGINS = [
    origin for origin in os.environ.get("CSRF_TRUSTED_ORIGINS", "").split(",") if origin.strip()
]

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "json": {
            "()": "config.logging.JsonFormatter",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "json",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": "INFO",
    },
    "loggers": {
        "django.request": {
            "level": "WARNING",
            "propagate": True,
        },
    },
}
