"""Tests for typed user preferences."""

import pytest

from apps.user.exceptions import InvalidPreferences
from apps.user.services.preferences import (
    get_preferences,
    recent_changes_defaults,
    update_preferences,
    watchlist_defaults,
)

pytestmark = pytest.mark.django_db


def test_preferences_are_created_lazily_with_defaults(plain_user):
    """A user without a row receives the model defaults."""
    preferences = get_preferences(plain_user)

    assert preferences.rc_days == 7
    assert preferences.rc_limit == 50
    assert preferences.email_allow is True
    assert recent_changes_defaults(plain_user)["days"] == 7
    assert watchlist_defaults(plain_user)["limit"] == 50


def test_update_preferences_validates_language_timezone_and_bounds(plain_user):
    """Unknown languages, bad zones and out-of-range numbers are rejected."""
    with pytest.raises(InvalidPreferences):
        update_preferences(plain_user, language="tlh")
    with pytest.raises(InvalidPreferences):
        update_preferences(plain_user, timezone="Mars/Olympus")
    with pytest.raises(InvalidPreferences):
        update_preferences(plain_user, rc_days=0)
    with pytest.raises(InvalidPreferences):
        update_preferences(plain_user, rc_limit=1000)


def test_update_preferences_validates_text_direction(plain_user):
    """Only ``ltr``, ``rtl`` and the automatic empty value are accepted."""
    with pytest.raises(InvalidPreferences):
        update_preferences(plain_user, text_direction="sideways")

    update_preferences(plain_user, text_direction="rtl")
    assert get_preferences(plain_user).text_direction == "rtl"

    update_preferences(plain_user, text_direction="")
    assert get_preferences(plain_user).text_direction == ""


def test_update_preferences_persists_valid_values(plain_user):
    """Valid values are stored and reflected in the view defaults."""
    update_preferences(
        plain_user,
        language="zh-hans",
        timezone="Asia/Shanghai",
        signature="— Alice",
        rc_days=30,
        rc_limit=100,
        rc_hide_minor=True,
        watchlist_hide_bots=True,
    )

    preferences = get_preferences(plain_user)
    assert preferences.language == "zh-hans"
    assert preferences.timezone == "Asia/Shanghai"
    assert preferences.signature == "— Alice"
    assert recent_changes_defaults(plain_user)["hide_minor"] is True
    assert watchlist_defaults(plain_user)["hide_bots"] is True
