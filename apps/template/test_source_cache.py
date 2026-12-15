"""Query and isolation regressions for per-expansion template source reuse."""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.core.services.pages import create_page
from apps.template.services import transclusion

pytestmark = pytest.mark.django_db


def test_repeated_inclusions_reuse_source_not_parameter_values(user):
    """A repeated title costs one lookup while each invocation gets its own arguments."""
    create_page(title="Row", namespace=10, main_content="[{{{1}}}]", author=user)
    with CaptureQueriesContext(connection) as single:
        assert transclusion.expand_templates("{{Row|a}}", user=user) == "[a]"
    with CaptureQueriesContext(connection) as repeated:
        assert transclusion.expand_templates("{{Row|a}}{{Row|b}}" * 10, user=user) == "[a][b]" * 10
    assert 0 < len(repeated) <= len(single)


def test_template_source_does_not_outlive_expansion(user, monkeypatch):
    """A new rendering must check access again, including after a warm lookup."""
    create_page(title="Row", namespace=10, main_content="visible", author=user)
    assert transclusion.expand_templates("{{Row}}", user=user) == "visible"
    monkeypatch.setattr(transclusion, "can", lambda *_: False)
    assert transclusion.expand_templates("{{Row}}", user=user) == ""
