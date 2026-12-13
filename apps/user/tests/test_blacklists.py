"""Username blacklist enforcement at self-service registration."""

import pytest
from django.test import override_settings

from apps.user.exceptions import UsernameBlacklisted
from apps.user.services.accounts import register_user

pytestmark = pytest.mark.django_db


@override_settings(DJANKI_USERNAME_BLACKLIST=r"^banned")
def test_blocked_username_registration_rejected():
    """A matching username raises the registration error before any row is written."""
    with pytest.raises(UsernameBlacklisted) as excinfo:
        register_user(username="BannedUser", password="long-enough-password")

    assert excinfo.value.code == "username_blacklisted"


@override_settings(DJANKI_USERNAME_BLACKLIST=r"^banned")
def test_username_matching_is_case_insensitive():
    """A different case still matches the case-insensitive pattern."""
    with pytest.raises(UsernameBlacklisted):
        register_user(username="BaNnEdUser", password="long-enough-password")


@override_settings(DJANKI_USERNAME_BLACKLIST=r"^banned")
def test_allowed_username_registers():
    """A username outside every pattern is accepted."""
    user = register_user(username="allowed-user", password="long-enough-password")

    assert user.username == "allowed-user"


@override_settings(DJANKI_USERNAME_BLACKLIST="")
def test_empty_username_blacklist_is_a_no_op():
    """The default empty setting accepts any otherwise-valid username."""
    user = register_user(username="banned-user", password="long-enough-password")

    assert user.username == "banned-user"
