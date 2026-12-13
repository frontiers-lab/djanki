"""Stable interface-message vocabulary shared by the projection and web UI."""

from __future__ import annotations

SITE_CSS_KEY = "Common.css"
SITE_JS_KEY = "Common.js"
SIDEBAR_KEY = "Sidebar"

SITE_ASSET_KEYS = (SITE_CSS_KEY, SITE_JS_KEY)
"""Assets injected untranslated into every page shell."""

RESERVED_MESSAGE_KEYS = frozenset({SITE_CSS_KEY, SITE_JS_KEY, "Common.json", SIDEBAR_KEY})
"""Site-asset and navigation pages that are not ordinary interface messages."""
