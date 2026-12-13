"""API coverage for TemplateData (ADR 0052)."""

import pytest
from rest_framework.test import APIClient

from tests.factories import make_page, make_user

pytestmark = pytest.mark.django_db


SAMPLE = {
    "description": "An infobox template",
    "params": {
        "title": {
            "label": "Title",
            "type": "string",
            "required": True,
            "aliases": ["name"],
        }
    },
    "paramOrder": ["title"],
    "format": "block",
}


def _url(lookup: str) -> str:
    """Return the TemplateData API URL for a template lookup."""
    return f"/api/v1/templates/{lookup}/templatedata"


def _template(user, *, title="Card", main=None):
    """Create a Template-namespace page, optionally with a TemplateData block."""
    content = main
    if content is None:
        content = (
            '<templatedata>{"description":"Doc","params":{"name":'
            '{"label":"Name","type":"line"}}}</templatedata>\nBody text'
        )
    return make_page(title=title, namespace=10, main=content, author=user)


def test_get_returns_parsed_structure_and_base_revision(api_client, user):
    """GET exposes the wrapper, parsed JSON and current revision id."""
    page = _template(user)

    response = api_client.get(_url("Card"))

    assert response.status_code == 200
    assert response.data["title"] == "Card"
    assert response.data["page_id"] == page.pk
    assert response.data["base_revid"] == page.current_revision_id
    assert response.data["templatedata"]["description"] == "Doc"
    assert response.data["templatedata"]["params"]["name"]["label"] == "Name"


def test_get_accepts_subpage_lookups(api_client, user):
    """Slash-containing template titles resolve through the path converter."""
    _template(user, title="Card/Sub")

    response = api_client.get(_url("Card/Sub"))

    assert response.status_code == 200
    assert response.data["title"] == "Card/Sub"


def test_get_absent_or_missing_returns_404_envelope(api_client, user):
    """A page without a block and a missing template both use the error envelope."""
    _template(user, title="No Data", main="Just body")

    absent = api_client.get(_url("No Data"))
    assert absent.status_code == 404
    assert absent.data["error"]["code"] == "templatedata_not_found"

    missing = api_client.get(_url("Does not exist"))
    assert missing.status_code == 404
    assert missing.data["error"]["code"] == "page_not_found"


def test_get_malformed_block_returns_validation_error(api_client, user):
    """Malformed JSON is reported as invalid_templatedata rather than crashing."""
    _template(user, title="Broken", main="<templatedata>{oops}</templatedata>")

    response = api_client.get(_url("Broken"))

    assert response.status_code == 400
    assert response.data["error"]["code"] == "invalid_templatedata"
    assert "JSON" in response.data["error"]["message"]


def test_put_updates_block_and_creates_revision(api_client, user):
    """PUT replaces the block, keeps surrounding text and bumps the revision."""
    page = _template(user, title="Editable")
    base_revid = page.current_revision_id

    response = api_client.put(
        _url("Editable"),
        {"base_revid": base_revid, "templatedata": SAMPLE},
        format="json",
    )

    assert response.status_code == 200
    assert response.data["base_revid"] != base_revid
    assert response.data["templatedata"] == SAMPLE

    fetched = api_client.get(_url("Editable"))
    assert fetched.status_code == 200
    assert fetched.data["base_revid"] == response.data["base_revid"]
    assert fetched.data["templatedata"] == SAMPLE

    page.refresh_from_db()
    from apps.core.constants import SlotRole
    from apps.core.services.revisions import get_revision_state

    text = get_revision_state(page.current_revision)[SlotRole.MAIN].text
    assert "Body text" in text
    assert text.count("<templatedata>") == 1


def test_post_accepts_flattened_payload(api_client, user):
    """A bare description/params payload is normalized like the nested form."""
    page = _template(user, title="Flattened")
    base_revid = page.current_revision_id

    response = api_client.post(
        _url("Flattened"),
        {"base_revid": base_revid, "description": "Flat", "params": {"x": {"type": "line"}}},
        format="json",
    )

    assert response.status_code == 200
    assert response.data["templatedata"]["description"] == "Flat"
    assert response.data["templatedata"]["params"]["x"]["type"] == "line"


def test_stale_base_revid_returns_409(api_client, user):
    """The standard edit conflict envelope applies to TemplateData writes."""
    page = _template(user, title="Stale")
    stale = page.current_revision_id

    first = api_client.put(
        _url("Stale"),
        {"base_revid": stale, "templatedata": SAMPLE},
        format="json",
    )
    assert first.status_code == 200

    second = api_client.put(
        _url("Stale"),
        {"base_revid": stale, "templatedata": {"params": {}}},
        format="json",
    )

    assert second.status_code == 409
    assert second.data["error"]["code"] == "edit_conflict"


def test_update_requires_edit_permission(user):
    """A reader without edit rights is rejected with permission_denied."""
    page = _template(user, title="Guarded")
    reader = make_user(username="td-api-reader")
    client = APIClient()
    client.force_authenticate(user=reader)

    response = client.put(
        _url("Guarded"),
        {"base_revid": page.current_revision_id, "templatedata": SAMPLE},
        format="json",
    )

    assert response.status_code == 403
    assert response.data["error"]["code"] == "permission_denied"


def test_invalid_payload_shape_is_a_validation_error(api_client, user):
    """A payload without either form, or with both, is rejected before writing."""
    page = _template(user, title="Shapes")
    base_revid = page.current_revision_id

    empty = api_client.put(_url("Shapes"), {"base_revid": base_revid}, format="json")
    assert empty.status_code == 400
    assert empty.data["error"]["code"] == "validation_error"

    both = api_client.put(
        _url("Shapes"),
        {
            "base_revid": base_revid,
            "templatedata": {"params": {}},
            "description": "duplicated",
        },
        format="json",
    )
    assert both.status_code == 400
    assert both.data["error"]["code"] == "validation_error"
