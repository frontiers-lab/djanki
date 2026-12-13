"""Tests for per-action write rate limits (ADR 0061)."""

from __future__ import annotations

import pytest
from django.contrib.auth.models import AnonymousUser, Group
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile

from apps.core.exceptions import RateLimited
from apps.core.models.page import Page
from apps.core.models.site import SiteConfig
from apps.core.services.moves import move_page
from apps.core.services.pages import create_page, edit_page
from apps.core.services.rate_limits import (
    check_rate_limit,
    load_rate_limits,
    rate_limits_exempt,
)
from apps.file.services.files import upload_file
from apps.user.services.accounts import register_user
from tests.factories import make_user

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _clear_rate_limit_cache(monkeypatch):
    """Keep counters isolated and pin the fixed window away from a boundary."""
    cache.clear()
    monkeypatch.setattr("apps.core.services.rate_limits._now", lambda: 1_000_000.0)
    yield
    cache.clear()


def _reload(page: Page) -> Page:
    """Return a fresh copy of ``page`` after a write."""
    return Page.objects.get(pk=page.pk)


def test_disabled_config_is_a_noop(user):
    """An empty configuration never counts or blocks."""
    assert check_rate_limit("edit", user) is None
    assert check_rate_limit("edit", user, now=1.0) is None


def test_compact_and_json_config_syntax():
    """Both documented configuration forms parse to the same rules."""
    compact = load_rate_limits("edit:user=10/60;edit:newbie=5/60;register:ip=5/3600")
    assert compact["edit"] == {"user": (10, 60), "newbie": (5, 60)}
    assert compact["register"] == {"ip": (5, 3600)}

    as_json = load_rate_limits(
        '{"edit": {"user": [10, 60], "newbie": [5, 60]}, "register": {"ip": [5, 3600]}}'
    )
    assert as_json == compact
    assert load_rate_limits("not a rule") == {}


def test_edit_service_allows_then_blocks(user, settings):
    """The edit limit permits the configured count and rejects the next write."""
    settings.DJANKI_RATE_LIMITS = {"edit": {"user": [2, 60]}}
    page = create_page(title="Rate Limited", main_content="one", author=user).value
    assert page.current_revision_id is not None
    edited = edit_page(
        page_id=page.pk,
        author=user,
        base_revid=page.current_revision_id,
        main="two",
    ).value

    with pytest.raises(RateLimited) as excinfo:
        edit_page(
            page_id=page.pk,
            author=user,
            base_revid=edited.pk,
            main="three",
        )

    assert excinfo.value.code == "ratelimited"
    assert excinfo.value.http_status == 429
    assert excinfo.value.details["action"] == "edit"
    assert excinfo.value.details["actor"] == "user"
    assert excinfo.value.details["limit"] == 2
    assert excinfo.value.details["retry_after"] >= 1
    assert _reload(page).current_revision_id == edited.pk


def test_window_boundary_starts_a_new_counter(user, settings):
    """A later fixed window allows the same actor again."""
    settings.DJANKI_RATE_LIMITS = {"edit": {"user": [1, 60]}}

    assert check_rate_limit("edit", user, now=1000.0) == 1
    with pytest.raises(RateLimited):
        check_rate_limit("edit", user, now=1000.0)
    assert check_rate_limit("edit", user, now=1061.0) == 1


def test_logged_in_limits_are_per_user(settings):
    """One account's counter does not consume another account's allowance."""
    settings.DJANKI_RATE_LIMITS = {"edit": {"user": [1, 60]}}
    first = make_user(username="limit-one")
    second = make_user(username="limit-two")

    assert check_rate_limit("edit", first) == 1
    assert check_rate_limit("edit", second) == 1
    with pytest.raises(RateLimited):
        check_rate_limit("edit", first)


def test_anonymous_limits_are_keyed_by_ip(settings):
    """Anonymous writers are separated by IP rather than sharing one counter."""
    settings.DJANKI_RATE_LIMITS = {"edit": {"anon": [1, 60]}}
    anonymous = AnonymousUser()

    assert check_rate_limit("edit", anonymous, request_ip="198.51.100.10") == 1
    with pytest.raises(RateLimited):
        check_rate_limit("edit", anonymous, request_ip="198.51.100.10")
    assert check_rate_limit("edit", anonymous, request_ip="198.51.100.11") == 1


def test_anonymous_without_ip_is_not_limited(settings):
    """Without a usable identity the limiter stays out of the way."""
    settings.DJANKI_RATE_LIMITS = {"edit": {"anon": [1, 60]}}
    assert check_rate_limit("edit", AnonymousUser()) is None


def test_newbie_uses_the_newbie_bucket(settings):
    """An account below the autoconfirm thresholds counts as a newbie."""
    settings.DJANKI_RATE_LIMITS = {"edit": {"newbie": [1, 60], "user": [10, 60]}}
    newbie = make_user(username="fresh-account")

    assert check_rate_limit("edit", newbie) == 1
    with pytest.raises(RateLimited):
        check_rate_limit("edit", newbie)

    promoted = make_user(username="trusted-account")
    promoted.groups.add(Group.objects.get(name="autoconfirmed"))
    assert check_rate_limit("edit", promoted) == 1


def test_newbie_falls_back_to_the_user_rule(settings):
    """A rule set without ``newbie`` applies the ordinary user allowance."""
    settings.DJANKI_RATE_LIMITS = {"edit": {"user": [2, 60]}}
    newbie = make_user(username="fallback-newbie")

    assert check_rate_limit("edit", newbie) == 1
    assert check_rate_limit("edit", newbie) == 2
    with pytest.raises(RateLimited):
        check_rate_limit("edit", newbie)


def test_move_consumes_move_limit_not_edit_limit(user, settings):
    """The redirect and title revisions written by a move are not extra edits."""
    settings.DJANKI_RATE_LIMITS = {"move": {"user": [1, 60]}, "edit": {"user": [2, 60]}}
    first = create_page(title="Move One", main_content="one", author=user).value
    second = create_page(title="Move Two", main_content="two", author=user).value
    assert first.current_revision_id is not None
    assert second.current_revision_id is not None

    moved = move_page(
        page_id=first.pk,
        new_title="Move One Renamed",
        author=user,
        base_revid=first.current_revision_id,
    ).value
    assert moved.new_primary == "Move One Renamed"

    with pytest.raises(RateLimited) as excinfo:
        move_page(
            page_id=second.pk,
            new_title="Move Two Renamed",
            author=user,
            base_revid=second.current_revision_id,
        )
    assert excinfo.value.details["action"] == "move"


def test_upload_consumes_upload_limit_not_edit_limit(user, settings, tmp_path):
    """Creating the description page belongs to the upload, not a separate edit."""
    settings.MEDIA_ROOT = str(tmp_path)
    settings.DJANKI_RATE_LIMITS = {
        "upload": {"user": [1, 60]},
        "edit": {"user": [1, 60]},
    }

    record = upload_file(
        uploaded_file=SimpleUploadedFile("Rate.txt", b"body"),
        author=user,
        title="Rate.txt",
    ).value
    assert record.title == "Rate.txt"

    # The description page was created inside the upload, so the edit bucket is
    # still empty and one explicit page creation is allowed.
    create_page(title="After Upload", main_content="ok", author=user)

    with pytest.raises(RateLimited) as excinfo:
        upload_file(
            uploaded_file=SimpleUploadedFile("Rate2.txt", b"body"),
            author=user,
            title="Rate2.txt",
        )
    assert excinfo.value.details["action"] == "upload"


def test_registration_consumes_ip_limit(settings):
    """Registration is keyed by IP and blocks further attempts from that address."""
    site = SiteConfig.get_solo()
    site.open_registration = True
    site.save(update_fields=["open_registration"])
    settings.DJANKI_RATE_LIMITS = {"register": {"ip": [1, 3600]}}

    register_user(
        username="first-registration",
        password="long-enough-password",
        ip="203.0.113.50",
    )
    with pytest.raises(RateLimited) as excinfo:
        register_user(
            username="second-registration",
            password="long-enough-password",
            ip="203.0.113.50",
        )
    assert excinfo.value.details["action"] == "register"
    assert excinfo.value.details["actor"] == "ip"

    register_user(
        username="third-registration",
        password="long-enough-password",
        ip="203.0.113.51",
    )


def test_exempt_context_skips_nested_checks(user, settings):
    """The exemption used by moves and uploads suppresses nested counting."""
    settings.DJANKI_RATE_LIMITS = {"edit": {"user": [1, 60]}}
    assert check_rate_limit("edit", user) == 1

    with rate_limits_exempt():
        assert check_rate_limit("edit", user) is None

    with pytest.raises(RateLimited):
        check_rate_limit("edit", user)
