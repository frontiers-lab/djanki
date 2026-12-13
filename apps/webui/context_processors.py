"""Template context shared by every server-rendered page."""

from __future__ import annotations

from django.conf import settings
from django.http import HttpRequest
from django.utils.translation import get_language

from common.text_direction import direction_for_request
from common.zh_variant import language_options, variant_for_request, variant_label

FRAGMENT_HEADER = "X-Djanki-Fragment"
"""Request header asking for the content region alone.

The browser client sends it on client-side navigations so the same URL serves a
whole page for a link, a reload or a read by a crawler, and a fragment for a
History API transition. No route changes, no second view layer.
"""


def fragment_base(request: HttpRequest) -> dict[str, str]:
    """Choose the base template: fragment shell for History API requests.

    Ordinary navigations get an empty mapping, so page templates extend
    ``webui/base.html`` through the ``default`` filter.
    """
    if request.headers.get(FRAGMENT_HEADER) == "1":
        return {"base_template": "webui/_fragment.html"}
    return {}


def page_meta(request: HttpRequest) -> dict[str, object]:
    """Provide the head defaults every page needs.

    The canonical URL drops the query string: ``?page=2`` and ``?diff=…`` are
    views of the same document, not documents of their own. ``page_language``
    keeps the regional Chinese variant (``zh-tw``) even though Django's active
    catalogue is the script form (``zh-hant``); the footer and preferences use
    the same value so the selected option is the reader's choice.
    ``text_direction`` is the resolved ``ltr``/``rtl`` value for the ``<html>``
    element: a reader's explicit preference wins, then the language.
    """
    variant = variant_for_request(request)
    active_language = variant or get_language() or settings.LANGUAGE_CODE
    return {
        "canonical_url": request.build_absolute_uri(request.path),
        "page_language": active_language,
        "text_direction": direction_for_request(request, active_language),
        "content_variant": variant or "",
        "content_variant_label": variant_label(variant) if variant else "",
        "language_options": language_options(active_language),
    }
