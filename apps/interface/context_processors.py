"""Site-wide interface assets and navigation published as ``Djanki:`` pages."""

from __future__ import annotations

from django.http import HttpRequest

from apps.interface.constants import SITE_CSS_KEY, SITE_JS_KEY
from apps.interface.services.gadgets import gadget_payloads, request_targets
from apps.interface.services.messages import site_asset
from apps.interface.services.sidebar import active_sidebar_navigation


def interface_assets(request: HttpRequest) -> dict[str, object]:
    """Expose site assets and the parsed ``Djanki:Sidebar`` tree to templates.

    ``Common.css`` and ``Common.js`` are trusted interface-admin content, keyed by
    namespace ID 8 so a legacy page stored under the ``MediaWiki:`` alias is still
    injected. They are language-neutral and not escaped; the base template decides
    where they are injected.

    ``sidebar_nav`` is the resolved navigation tree when ``Djanki:Sidebar`` is
    present and valid, and ``None`` when the static navigation in
    ``webui/_site_nav.html`` should be used instead.

    Gadget styles and scripts follow the same trusted-content rule; they are
    concatenated from the definitions enabled for the request user.
    """
    gadget_css, gadget_js = gadget_payloads(
        request.user,
        targets=request_targets(request),
    )
    return {
        "site_css": site_asset(SITE_CSS_KEY),
        "site_js": site_asset(SITE_JS_KEY),
        "sidebar_nav": active_sidebar_navigation(request),
        "gadget_css": gadget_css,
        "gadget_js": gadget_js,
    }
