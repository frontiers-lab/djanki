"""Site-wide interface assets published as ``Djanki:`` pages."""

from __future__ import annotations

from django.http import HttpRequest

from apps.interface.constants import SITE_CSS_KEY, SITE_JS_KEY
from apps.interface.services.messages import site_asset


def interface_assets(request: HttpRequest) -> dict[str, str]:
    """Expose ``Djanki:Common.css`` and ``Djanki:Common.js`` to templates.

    Both are trusted interface-admin content, keyed by namespace ID 8 so a legacy
    page stored under the ``MediaWiki:`` alias is still injected. They are
    language-neutral and not escaped; the base template decides where they are
    injected.
    """
    return {
        "site_css": site_asset(SITE_CSS_KEY),
        "site_js": site_asset(SITE_JS_KEY),
    }
