"""Site-wide interface assets published as ``Djanki:`` pages."""

from __future__ import annotations

from django.http import HttpRequest

from apps.interface.constants import SITE_CSS_KEY, SITE_JS_KEY
from apps.interface.services.gadgets import gadget_payloads, request_targets
from apps.interface.services.messages import site_asset


def interface_assets(request: HttpRequest) -> dict[str, str]:
    """Expose the site assets and the enabled gadget payloads to templates.

    ``Common.css`` and ``Common.js`` are trusted interface-admin content, keyed
    by namespace ID 8 so a legacy page stored under the ``MediaWiki:`` alias is
    still injected. They are language-neutral and not escaped; the base template
    decides where they are injected.

    Gadget styles and scripts are concatenated from the definitions enabled for
    the request user: defaults for a reader without a preference row, otherwise
    the stored selection. ``request_targets`` chooses the desktop or mobile
    bucket from the user agent. Invalid definitions and missing assets are
    skipped, so one broken gadget cannot break the page shell.
    """
    gadget_css, gadget_js = gadget_payloads(
        request.user,
        targets=request_targets(request),
    )
    return {
        "site_css": site_asset(SITE_CSS_KEY),
        "site_js": site_asset(SITE_JS_KEY),
        "gadget_css": gadget_css,
        "gadget_js": gadget_js,
    }
