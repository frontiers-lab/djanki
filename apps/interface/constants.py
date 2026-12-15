"""Stable interface-message vocabulary shared by the projection and web UI."""

from __future__ import annotations

SITE_CSS_KEY = "Common.css"
SITE_JS_KEY = "Common.js"
SIDEBAR_KEY = "Sidebar"

SITE_ASSET_KEYS = (SITE_CSS_KEY, SITE_JS_KEY)
"""Assets injected untranslated into every page shell."""

GADGET_PREFIX = "Gadget-"
"""Namespace-8 page prefix for gadget definitions and their asset pages."""

GADGET_ASSET_SUFFIXES = (".js", ".css")
"""Suffixes that mark an interface page as a gadget payload, not a definition."""

RESERVED_MESSAGE_KEYS = frozenset({SITE_CSS_KEY, SITE_JS_KEY, SIDEBAR_KEY})
"""Site-asset and navigation pages that are not ordinary interface messages.

``Common.json`` is deliberately absent: nothing consumes it, so listing it as
an injected site asset would promise an effect editing it does not have.
"""
