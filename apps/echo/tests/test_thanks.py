"""Tests for giving thanks through the service, REST, browser and MediaWiki."""

from __future__ import annotations

import pytest
from django.contrib.auth.models import AnonymousUser, Group
from django.test import Client
from rest_framework.test import APIClient

from apps.core.exceptions import PermissionDenied

from apps.echo.exceptions import (
    AlreadyThanked,
    AnonymousRevision,
    CannotThankSelf,
    ThanksTargetHidden,
)
from apps.echo.models import Notification, Thanks
from apps.echo.services.thanks import give_thanks, thanked_revision_ids
from apps.special.models import OperationLog
from tests.factories import make_page, make_revision, make_user

pytestmark = pytest.mark.django_db


def _editor(username: str):
    """Create a regular account with the standard editor group."""
    user = make_user(username=username)
    user.groups.add(Group.objects.get(name="user"))
    return user


def _thanks_fixture():
    """Return ``(author, actor, page, revision)`` with a separate editor."""
    author = _editor("thanks-author")
    actor = _editor("thanks-actor")
    page = make_page(title="Thanks Page", author=author)
    return author, actor, page, page.current_revision


def test_thanks_creates_one_row_notification_and_log():
    """A valid thanks records the row, the author's notification and the log."""
    author, actor, page, revision = _thanks_fixture()

    thanks = give_thanks(revision_id=revision.pk, actor=actor)

    assert Thanks.objects.filter(revision=revision, actor=actor).count() == 1
    notification = Notification.objects.get(recipient=author)
    assert notification.notification_type == "thanks"
    assert notification.target_revision_id == revision.pk
    assert notification.actor_id == actor.pk
    assert notification.read_at is None
    assert OperationLog.objects.filter(
        event="revision.thanked",
        target_type="revision",
        target_id=revision.pk,
        actor=actor,
    ).exists()
    assert thanks.pk is not None


def test_thanks_cannot_target_yourself():
    """An author cannot thank their own revision."""
    author, _actor, _page, revision = _thanks_fixture()

    with pytest.raises(CannotThankSelf):
        give_thanks(revision_id=revision.pk, actor=author)


def test_thanks_is_unique_per_actor_and_revision():
    """A repeated thanks by the same actor is rejected and writes nothing new."""
    _author, actor, _page, revision = _thanks_fixture()
    give_thanks(revision_id=revision.pk, actor=actor)

    with pytest.raises(AlreadyThanked):
        give_thanks(revision_id=revision.pk, actor=actor)

    assert Thanks.objects.filter(revision=revision, actor=actor).count() == 1


def test_different_actors_may_thank_the_same_revision():
    """The uniqueness grain is the actor, not the revision."""
    author, first, _page, revision = _thanks_fixture()
    second = _editor("thanks-second")

    give_thanks(revision_id=revision.pk, actor=first)
    give_thanks(revision_id=revision.pk, actor=second)

    assert Thanks.objects.filter(revision=revision).count() == 2
    assert Notification.objects.filter(recipient=author, notification_type="thanks").count() == 2


def test_thanks_requires_a_signed_in_actor():
    """Anonymous callers are rejected even when anonymous reads are enabled."""
    _author, _actor, _page, revision = _thanks_fixture()

    with pytest.raises(PermissionDenied):
        give_thanks(revision_id=revision.pk, actor=AnonymousUser())


def test_thanks_rejects_anonymous_revisions():
    """A revision with no account author has nobody to notify."""
    author, actor, _page, revision = _thanks_fixture()
    revision.author = None
    revision.save(update_fields=["author"])

    with pytest.raises(AnonymousRevision):
        give_thanks(revision_id=revision.pk, actor=actor)


def test_thanks_hides_suppressed_revisions():
    """A non-reviewer cannot thank a suppressed non-current revision."""
    author, actor, page, revision = _thanks_fixture()
    make_revision(page, author=author, main="Current revision")
    revision.suppressed = True
    revision.save(update_fields=["suppressed"])

    with pytest.raises(ThanksTargetHidden):
        give_thanks(revision_id=revision.pk, actor=actor)


def test_thanked_revision_ids_is_owner_scoped():
    """The UI helper only reports thanks given by the supplied account."""
    _author, actor, page, revision = _thanks_fixture()
    other = _editor("thanks-other")
    give_thanks(revision_id=revision.pk, actor=actor)

    assert thanked_revision_ids(actor, [revision.pk]) == {revision.pk}
    assert thanked_revision_ids(other, [revision.pk]) == set()


def test_thanks_rest_endpoint():
    """The REST endpoint returns the recorded thanks and rejects duplicates."""
    _author, actor, _page, revision = _thanks_fixture()
    client = APIClient()
    client.force_authenticate(user=actor)

    response = client.post(f"/api/v1/revisions/{revision.pk}/thanks")
    assert response.status_code == 201
    assert response.data["revision_id"] == revision.pk
    assert response.data["actor"] == "thanks-actor"
    assert response.data["recipient"] == "thanks-author"

    duplicate = client.post(f"/api/v1/revisions/{revision.pk}/thanks")
    assert duplicate.status_code == 409
    assert duplicate.data["error"]["code"] == "already_thanked"


def test_thanks_rest_rejects_self():
    """The REST endpoint returns a 400 for a self-thanks."""
    author, _actor, _page, revision = _thanks_fixture()
    client = APIClient()
    client.force_authenticate(user=author)

    response = client.post(f"/api/v1/revisions/{revision.pk}/thanks")

    assert response.status_code == 400
    assert response.data["error"]["code"] == "cannot_thank_self"


def test_thanks_browser_action():
    """The browser action records a thanks and redirects back to the revision."""
    author, actor, _page, revision = _thanks_fixture()
    client = Client()
    client.force_login(actor)

    response = client.post(
        f"/thanks/{revision.pk}",
        {"next": f"/r/{revision.pk}"},
    )

    assert response.status_code == 302
    assert response["Location"] == f"/r/{revision.pk}"
    assert Thanks.objects.filter(revision=revision, actor=actor).exists()
    assert Notification.objects.filter(recipient=author, notification_type="thanks").exists()


def test_thanks_browser_redirects_anonymous():
    """An anonymous browser POST is sent to sign-in."""
    _author, _actor, _page, revision = _thanks_fixture()
    response = Client().post(f"/thanks/{revision.pk}")
    assert response.status_code == 302
    assert "/login/" in response["Location"]


def test_mediawiki_thank_action():
    """``action=thank`` accepts MediaWiki's ``rev`` parameter."""
    _author, actor, _page, revision = _thanks_fixture()
    client = APIClient()
    client.force_authenticate(user=actor)

    response = client.post(
        "/api.php",
        {"action": "thank", "rev": revision.pk},
    )

    assert response.status_code == 200
    assert response.data["thank"]["result"] == "success"
    assert response.data["thank"]["revid"] == revision.pk

    duplicate = client.post(
        "/api.php",
        {"action": "thank", "revid": revision.pk},
    )
    assert duplicate.status_code == 200
    assert duplicate.data["error"]["djanki_code"] == "already_thanked"
