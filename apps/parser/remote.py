"""Remote parser adapter for the Rust parse-v1 service.

The service is the production target (ADR 0014, phase 1); this adapter keeps the
in-process ``WikitextParser`` boundary unchanged. Facts come from the service over
``POST /internal/v1/parse``; HTML rendering still uses the local render-v1
implementation until the Rust renderer lands.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Set
from urllib import error, request

from apps.core.exceptions import ParserServiceError
from apps.core.services.parser import (
    MARKDOWN_CONTRACT_NAME,
    MARKDOWN_CONTRACT_VERSION,
    MARKDOWN_PARSE_CONTRACT_NAME,
    MARKDOWN_PARSE_CONTRACT_VERSION,
    PARSER_CONTRACT_NAME,
    PARSER_CONTRACT_VERSION,
    RENDER_CONTRACT_NAME,
    RENDER_CONTRACT_VERSION,
    ParsedMarkdown,
    ParsedWikitext,
)
from common.utils import internal_urlopen


class RemoteWikitextParser:
    """A ``WikitextParser`` backed by the Rust service."""

    def __init__(self, base_url: str, *, token: str = "", timeout: float = 2.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout

    def parse(self, wikitext: str) -> ParsedWikitext:
        """Fetch parse-v1 facts from the service.

        Raises:
            ParserServiceError: If the service is unreachable, returns a non-200
                status, or reports a different contract version.
        """
        data = self._post(
            "/internal/v1/parse",
            {"wikitext": wikitext},
            f"{PARSER_CONTRACT_NAME}/{PARSER_CONTRACT_VERSION}",
        )
        return ParsedWikitext(
            redirect_target=_optional_string(data.get("redirect_target")),
            link_targets=_string_list(data.get("link_targets")),
            template_targets=_string_list(data.get("template_targets")),
            sections=_string_list(data.get("sections")),
            categories=_string_list(data.get("categories")),
            images=_string_list(data.get("images")),
            external_links=_string_list(data.get("external_links")),
        )

    def parse_markdown(self, markdown: str) -> ParsedMarkdown:
        """Fetch Markdown fact v1 from the service.

        Raises:
            ParserServiceError: If the service is unreachable, returns a non-200
                status, or reports a different contract version.
        """
        data = self._post(
            "/internal/v1/parse-markdown",
            {"markdown": markdown},
            f"{MARKDOWN_PARSE_CONTRACT_NAME}/{MARKDOWN_PARSE_CONTRACT_VERSION}",
        )
        return ParsedMarkdown(
            link_targets=_string_list(data.get("link_targets")),
            template_targets=_string_list(data.get("template_targets")),
            external_links=_string_list(data.get("external_links")),
            images=_string_list(data.get("images")),
        )

    def render_html(
        self,
        wikitext: str,
        *,
        link_prefix: str = "/wiki/",
        image_map: Mapping[str, str] | None = None,
        interwiki_map: Mapping[str, str] | None = None,
        existing_titles: Set[str] | None = None,
        thumbnail_map: Mapping[str, Mapping[str, str]] | None = None,
        media_map: Mapping[str, str] | None = None,
    ) -> str:
        """Render through the service's render-v1 endpoint.

        ``existing_titles`` is sent only when the caller supplies it, so the
        service can distinguish "no red links" (absent) from "no titles exist"
        (an empty array).

        Thumbnail URLs and audio/video MIME hints are forwarded as the
        ``thumbnails`` and ``media`` objects when supplied.

        Raises:
            ParserServiceError: If the service is unreachable or drifts from the
                render-v1 contract.
        """
        payload: dict[str, object] = {
            "wikitext": wikitext,
            "link_prefix": link_prefix,
        }
        if image_map:
            payload["images"] = dict(image_map)
        if thumbnail_map:
            payload["thumbnails"] = {name: dict(widths) for name, widths in thumbnail_map.items()}
        if media_map:
            payload["media"] = dict(media_map)
        if interwiki_map:
            payload["interwiki"] = dict(interwiki_map)
        if existing_titles is not None:
            payload["existing_titles"] = sorted(existing_titles)
        data = self._post(
            "/internal/v1/render",
            payload,
            f"{RENDER_CONTRACT_NAME}/{RENDER_CONTRACT_VERSION}",
        )
        html = data.get("html")
        if not isinstance(html, str):
            raise ParserServiceError("Parser service returned a non-string html field")
        return html

    def render_markdown(
        self,
        text: str,
        *,
        link_prefix: str = "/wiki/",
        image_map: Mapping[str, str] | None = None,
        interwiki_map: Mapping[str, str] | None = None,
        existing_titles: Set[str] | None = None,
        thumbnail_map: Mapping[str, Mapping[str, str]] | None = None,
        media_map: Mapping[str, str] | None = None,
    ) -> str:
        """Render Markdown through the service's markdown-v1 endpoint.

        ``existing_titles``/``interwiki_map``/``thumbnail_map``/``media_map``
        are forwarded like render-v1; older services ignore unknown fields and
        simply skip red links, thumbnails and media markup.
        """
        payload: dict[str, object] = {"markdown": text, "link_prefix": link_prefix}
        if image_map:
            payload["images"] = dict(image_map)
        if thumbnail_map:
            payload["thumbnails"] = {name: dict(widths) for name, widths in thumbnail_map.items()}
        if media_map:
            payload["media"] = dict(media_map)
        if interwiki_map:
            payload["interwiki"] = dict(interwiki_map)
        if existing_titles is not None:
            payload["existing_titles"] = sorted(existing_titles)
        data = self._post(
            "/internal/v1/render-markdown",
            payload,
            f"{MARKDOWN_CONTRACT_NAME}/{MARKDOWN_CONTRACT_VERSION}",
        )
        html = data.get("html")
        if not isinstance(html, str):
            raise ParserServiceError("Parser service returned a non-string html field")
        return html

    def _post(self, path: str, payload: dict, expected_contract: str) -> dict:
        """POST one JSON payload and validate the contract header."""
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        http_request = request.Request(
            f"{self.base_url}{path}",
            data=body,
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        if self.token:
            http_request.add_header("X-Djanki-Internal-Token", self.token)
        try:
            with internal_urlopen(http_request, timeout=self.timeout) as response:
                contract = response.headers.get("X-Djanki-Contract")
                raw = response.read()
        except error.HTTPError as exc:
            raise ParserServiceError(f"Parser service returned HTTP {exc.code}") from exc
        except (error.URLError, TimeoutError) as exc:
            raise ParserServiceError(f"Parser service is unavailable: {exc}") from exc
        if contract != expected_contract:
            raise ParserServiceError(
                f"Parser service contract {contract!r} does not match {expected_contract!r}"
            )
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ParserServiceError("Parser service returned invalid JSON") from exc
        if not isinstance(data, dict):
            raise ParserServiceError("Parser service returned a non-object response")
        return data


def _optional_string(value: object) -> str | None:
    """Return ``value`` when it is a string or ``None``, else fail the contract."""
    if value is None or isinstance(value, str):
        return value
    raise ParserServiceError("Parser service returned a non-string redirect_target")


def _string_list(value: object) -> list[str]:
    """Return a list of strings, failing the contract on any other shape."""
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ParserServiceError("Parser service returned a non-string list")
    return value
