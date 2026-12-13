"""Browser coverage for TemplateData editing and the read-only summary (ADR 0052)."""

import pytest
from django.test import Client
from django.urls import reverse

from apps.core.constants import SlotRole
from apps.core.services.revisions import get_revision_state
from apps.template.services.templatedata import parse_templatedata
from tests.factories import make_page, make_user

pytestmark = pytest.mark.django_db


BLOCK = (
    '<templatedata>{"description":"An infobox",'
    '"params":{"title":{"label":"Title","type":"line","required":true,'
    '"aliases":["name"],"description":"Displayed title"}}}</templatedata>\nBody'
)


def _login(user):
    """Return a browser client signed in as ``user``."""
    client = Client()
    client.force_login(user)
    return client


def _template(user, *, title="Card"):
    """Create a Template-namespace page with a sample TemplateData block."""
    return make_page(title=title, namespace=10, main=BLOCK, author=user)


def _form_data(base_revid: int, **overrides) -> dict:
    """Return a complete editor form payload with one parameter row."""
    data = {
        "base_revid": str(base_revid),
        "description": "Updated infobox",
        "param_name": ["title"],
        "param_label": ["Title"],
        "param_type": ["line"],
        "param_description": ["Displayed title"],
        "param_default": [""],
        "param_example": ["Example"],
        "param_aliases": ["name, heading"],
        "param_required": ["0"],
        "comment": "Update TemplateData",
        "minor": "",
    }
    data.update(overrides)
    return data


def test_editor_renders_existing_description_and_parameter_rows(user):
    """GET shows the description, parameter values and type selector."""
    page = _template(user)

    response = _login(user).get(reverse("wiki-templatedata", kwargs={"title": "Template:Card"}))

    body = response.content.decode()
    assert response.status_code == 200
    assert "An infobox" in body
    assert 'name="param_name"' in body
    assert 'value="title"' in body
    assert 'value="Title"' in body
    assert 'value="name, heading"' in body or 'value="name"' in body
    assert page.current_revision_id is not None


def test_post_updates_block_as_an_ordinary_revision(user):
    """Saving rewrites the JSON block, preserves the body and redirects."""
    page = _template(user)
    base_revid = page.current_revision_id
    assert base_revid is not None

    response = _login(user).post(
        reverse("wiki-templatedata", kwargs={"title": "Template:Card"}),
        _form_data(base_revid),
    )

    assert response.status_code == 302
    assert response.url == reverse("wiki-page", kwargs={"title": "Template:Card"})

    page.refresh_from_db()
    assert page.current_revision_id != base_revid
    current = page.current_revision
    assert current is not None
    text = get_revision_state(current)[SlotRole.MAIN].text
    assert text.endswith("Body")
    parsed = parse_templatedata(text)
    assert parsed is not None
    assert parsed["description"] == "Updated infobox"
    assert parsed["paramOrder"] == ["title"]
    assert parsed["params"]["title"]["aliases"] == ["name", "heading"]
    assert parsed["params"]["title"]["required"] is True
    assert parsed["params"]["title"]["example"] == "Example"


def test_editor_reports_stale_base_revid_with_409(user):
    """A stale hidden revision re-renders the form with a conflict notice."""
    page = _template(user)
    stale = page.current_revision_id
    assert stale is not None
    other = Client()
    other.force_login(user)
    other.post(
        reverse("wiki-templatedata", kwargs={"title": "Template:Card"}),
        _form_data(stale),
    )

    response = _login(user).post(
        reverse("wiki-templatedata", kwargs={"title": "Template:Card"}),
        _form_data(stale),
    )

    assert response.status_code == 409
    assert "changed while you were editing" in response.content.decode()


def test_editor_requires_edit_permission(user):
    """Readers without edit rights get a 403 instead of the form."""
    _template(user, title="Guarded")
    reader = make_user(username="td-ui-reader")

    response = _login(reader).get(
        reverse("wiki-templatedata", kwargs={"title": "Template:Guarded"})
    )

    assert response.status_code == 403


def test_editor_rejects_duplicate_parameter_names(user):
    """Form validation explains duplicate names before the service is called."""
    page = _template(user)
    base_revid = page.current_revision_id
    assert base_revid is not None
    data = _form_data(base_revid)
    data["param_name"] = ["title", "title"]

    response = _login(user).post(
        reverse("wiki-templatedata", kwargs={"title": "Template:Card"}),
        data,
    )

    assert response.status_code == 400
    assert "must be unique" in response.content.decode()


def test_non_template_page_has_no_editor(user):
    """The editor route rejects main-namespace pages."""
    make_page(title="Article", main="Body", author=user)

    response = _login(user).get(reverse("wiki-templatedata", kwargs={"title": "Article"}))

    assert response.status_code == 404


def test_template_page_renders_read_only_summary(user):
    """The reader view shows the description and parameter table, not the JSON."""
    _template(user, title="Summary")

    response = _login(user).get(reverse("wiki-page", kwargs={"title": "Template:Summary"}))

    body = response.content.decode()
    assert response.status_code == 200
    assert "An infobox" in body
    assert "Displayed title" in body
    assert "<code>title</code>" in body
    assert 'id="templatedata"' in body
    assert "&lt;templatedata&gt;" not in body
    assert '"params"' not in body
