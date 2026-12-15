"""Validate production defaults without starting a server or sending mail."""

from runpy import run_module

import pytest
from django.core.exceptions import ImproperlyConfigured


@pytest.fixture(autouse=True)
def production_env(monkeypatch):
    for key in ("DJANGO_SECRET_KEY", "DB_NAME", "DB_USER", "DB_PASSWORD"):
        monkeypatch.setenv(key, "test-only")
    for key in ("DJANKI_EMAIL_HOST", "DJANKI_EMAIL_BACKEND", "DJANGO_ALLOWED_HOSTS"):
        monkeypatch.delenv(key, raising=False)


@pytest.mark.parametrize("hosts", [None, " , "])
def test_production_requires_hosts(monkeypatch, hosts):
    if hosts is not None:
        monkeypatch.setenv("DJANGO_ALLOWED_HOSTS", hosts)
    with pytest.raises(ImproperlyConfigured, match="DJANGO_ALLOWED_HOSTS"):
        run_module("config.settings.prod")


@pytest.mark.parametrize(
    ("host", "backend", "expected"),
    [
        ("", "", "django.core.mail.backends.dummy.EmailBackend"),
        ("   ", " ", "django.core.mail.backends.dummy.EmailBackend"),
        ("smtp.example.org", "", "django.core.mail.backends.smtp.EmailBackend"),
        ("smtp.example.org", "custom.Backend", "custom.Backend"),
        ("", "custom.Backend", "custom.Backend"),
    ],
)
def test_production_mail_defaults(monkeypatch, host, backend, expected):
    monkeypatch.setenv("DJANGO_ALLOWED_HOSTS", " wiki.example.org, ,example.org ")
    if host:
        monkeypatch.setenv("DJANKI_EMAIL_HOST", host)
    if backend:
        monkeypatch.setenv("DJANKI_EMAIL_BACKEND", backend)
    settings = run_module("config.settings.prod")
    assert settings["ALLOWED_HOSTS"] == ["wiki.example.org", "example.org"]
    assert settings["EMAIL_BACKEND"] == expected
