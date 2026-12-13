"""Request middleware for Chinese content-variant selection."""

from __future__ import annotations

from django.http import HttpRequest, HttpResponse
from django.utils import translation

from common.zh_variant import script_language_for, variant_for_request


class ChineseVariantMiddleware:
    """Record the requested Chinese variant and activate its script catalogue.

    ``LocaleMiddleware`` activates the configured regional code (for example
    ``zh-tw``). Django looks for a catalogue under that exact locale name, so this
    middleware records the regional code on ``request.zh_variant`` for content
    conversion, then activates the shared ``zh-hans``/``zh-hant`` script
    catalogue. Non-Chinese requests stay on the language Django selected.
    """

    def __init__(self, get_response):
        """Store the next middleware/view in the chain."""
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        """Store the variant, activate the right catalogue and restore afterwards."""
        variant = variant_for_request(request)
        setattr(request, "zh_variant", variant)
        previous = translation.get_language()
        catalogue = script_language_for(variant)
        if catalogue is not None and catalogue != previous:
            translation.activate(catalogue)
        try:
            return self.get_response(request)
        finally:
            if previous is None:
                translation.deactivate()
            else:
                translation.activate(previous)
