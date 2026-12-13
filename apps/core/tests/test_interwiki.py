"""Interwiki registry model, service and renderer lookup tests (ADR 0048)."""

import pytest
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from apps.core.exceptions import ContentValidationError, PermissionDenied
from apps.core.models.interwiki import InterwikiPrefix
from apps.core.services.interwiki import (
    INTERWIKI_CACHE_KEY,
    add_interwiki_prefix,
    delete_interwiki_prefix,
    get_interwiki_prefix,
    get_interwiki_template,
    interwiki_render_map,
    resolve_interwiki_url,
    update_interwiki_prefix,
    validate_interwiki_prefix,
    validate_interwiki_url_template,
)
from apps.special.models import OperationLog

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _clear_interwiki_cache():
    """Drop the cached renderer map between tests."""
    cache.delete(INTERWIKI_CACHE_KEY)
    yield
    cache.delete(INTERWIKI_CACHE_KEY)


def test_model_validation_rejects_bad_prefix_and_template():
    """``full_clean()`` rejects unsafe prefixes and non-http templates."""
    with pytest.raises(ValidationError) as bad_prefix:
        InterwikiPrefix(prefix="not a prefix", url_template="https://x/$1").full_clean()
    assert "prefix" in bad_prefix.value.message_dict

    with pytest.raises(ValidationError) as missing_placeholder:
        InterwikiPrefix(prefix="w", url_template="https://example.org/wiki/").full_clean()
    assert "url_template" in missing_placeholder.value.message_dict

    with pytest.raises(ValidationError) as bad_scheme:
        InterwikiPrefix(prefix="w", url_template="ftp://example.org/$1").full_clean()
    assert "url_template" in bad_scheme.value.message_dict

    row = InterwikiPrefix(prefix=" w ", url_template=" https://example.org/$1 ")
    row.full_clean()
    assert row.prefix == "w"
    assert row.url_template == "https://example.org/$1"


def test_model_constraint_makes_prefix_unique_case_insensitively():
    """The functional unique constraint treats ``W`` and ``w`` as one prefix."""
    InterwikiPrefix.objects.create(prefix="Wiki", url_template="https://example.org/$1")
    with pytest.raises(IntegrityError), transaction.atomic():
        InterwikiPrefix.objects.create(prefix="wiki", url_template="https://other.example/$1")


def test_service_validators_reject_invalid_values():
    """Shared validators give the same messages to forms, models and services."""
    assert validate_interwiki_prefix(" w_1-x ") == "w_1-x"
    with pytest.raises(ContentValidationError):
        validate_interwiki_prefix("bad prefix")
    with pytest.raises(ContentValidationError):
        validate_interwiki_url_template("https://example.org/wiki")
    with pytest.raises(ContentValidationError):
        validate_interwiki_url_template("/relative/$1")


def test_add_update_delete_require_edit_interface(user, plain_user):
    """Every registry write is gated by ``core.edit_interface``."""
    with pytest.raises(PermissionDenied):
        add_interwiki_prefix(
            prefix="w",
            url_template="https://example.org/$1",
            actor=plain_user,
        )
    row = add_interwiki_prefix(
        prefix="Wiki",
        url_template="https://example.org/$1",
        actor=user,
    )
    assert row.prefix == "Wiki"

    with pytest.raises(PermissionDenied):
        update_interwiki_prefix("wiki", url_template="https://other.example/$1", actor=plain_user)
    with pytest.raises(PermissionDenied):
        delete_interwiki_prefix("wiki", actor=plain_user)


def test_service_adds_updates_deletes_and_audits(user):
    """Writes change the registry, invalidate the cache and record operations."""
    row = add_interwiki_prefix(
        prefix="w",
        url_template="https://en.wikipedia.org/wiki/$1",
        actor=user,
        language="en",
        is_local=False,
    )
    assert get_interwiki_prefix("W") == row
    assert get_interwiki_template("W") == "https://en.wikipedia.org/wiki/$1"
    assert interwiki_render_map()["w"] == "https://en.wikipedia.org/wiki/$1"

    updated = update_interwiki_prefix(
        "W",
        url_template="https://en.wikipedia.org/w/index.php?title=$1",
        actor=user,
        language="en-gb",
        is_local=True,
    )
    assert updated.url_template == "https://en.wikipedia.org/w/index.php?title=$1"
    assert updated.language == "en-gb"
    assert updated.is_local is True
    assert interwiki_render_map()["w"] == "https://en.wikipedia.org/w/index.php?title=$1"

    delete_interwiki_prefix("w", actor=user)
    assert get_interwiki_prefix("w") is None
    assert "w" not in interwiki_render_map()

    events = list(
        OperationLog.objects.filter(target_type="interwiki")
        .order_by("pk")
        .values_list("event", flat=True)
    )
    assert events == ["interwiki.added", "interwiki.updated", "interwiki.deleted"]
    deleted = OperationLog.objects.get(event="interwiki.deleted")
    assert deleted.target_title == "w"
    assert deleted.details["url_template"].startswith("https://en.wikipedia.org/")


def test_duplicate_prefix_is_a_validation_error(user):
    """Adding a case variant of an existing prefix is rejected, not duplicated."""
    add_interwiki_prefix(prefix="w", url_template="https://example.org/$1", actor=user)
    with pytest.raises(ContentValidationError):
        add_interwiki_prefix(prefix="W", url_template="https://other.example/$1", actor=user)
    assert InterwikiPrefix.objects.count() == 1


def test_resolve_url_quotes_target_and_keeps_fragments(user):
    """Spaces become underscores, reserved characters are quoted and ``/`` survives."""
    add_interwiki_prefix(
        prefix="w",
        url_template="https://en.wikipedia.org/wiki/$1",
        actor=user,
    )
    assert resolve_interwiki_url("w", "Main Page") == ("https://en.wikipedia.org/wiki/Main_Page")
    assert resolve_interwiki_url("W", "A&B") == "https://en.wikipedia.org/wiki/A%26B"
    assert resolve_interwiki_url("w", "Help:Contents") == (
        "https://en.wikipedia.org/wiki/Help%3AContents"
    )
    assert resolve_interwiki_url("w", "Path/Sub") == ("https://en.wikipedia.org/wiki/Path/Sub")
    assert resolve_interwiki_url("w", "Foo#Section 1") == (
        "https://en.wikipedia.org/wiki/Foo#Section%201"
    )
    assert resolve_interwiki_url("unknown", "Foo") is None
    assert resolve_interwiki_url("w", "  ") is None


def test_unknown_prefix_is_not_cached(user):
    """An unknown prefix resolves to ``None`` and leaves the renderer map empty."""
    assert get_interwiki_template("w") is None
    assert interwiki_render_map() == {}


def test_plain_user_cannot_write_but_can_read(user, plain_user):
    """Reads have no extra permission beyond the special page's read check."""
    add_interwiki_prefix(prefix="w", url_template="https://example.org/$1", actor=user)
    assert get_interwiki_template("w") is not None
    with pytest.raises(PermissionDenied):
        add_interwiki_prefix(
            prefix="other",
            url_template="https://example.org/$1",
            actor=plain_user,
        )
