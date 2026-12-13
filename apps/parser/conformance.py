"""Engine-neutral conformance suite for the v1 wikitext parser contract.

The canonical cases live in ``contracts/parse-v1.json`` instead of in Python, so
the future Rust service (and any other implementation) can run exactly the same
suite. This module only adapts the checked-in fixture to the
:class:`apps.core.services.parser.WikitextParser` protocol.

The contract is behavioral: implementations may use regexes, a lexer, or an
external process, but they must return the same :class:`ParsedWikitext` values.
A component counts as replaceable only when a different implementation passes
these cases (ADR 0014).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Protocol

from apps.core.services.parser import (
    PARSER_CONTRACT_NAME,
    PARSER_CONTRACT_VERSION,
    MARKDOWN_CONTRACT_NAME,
    MARKDOWN_CONTRACT_VERSION,
    MARKDOWN_PARSE_CONTRACT_NAME,
    MARKDOWN_PARSE_CONTRACT_VERSION,
    RENDER_CONTRACT_NAME,
    RENDER_CONTRACT_VERSION,
    ParsedMarkdown,
    ParsedWikitext,
)

CONTRACT_NAME = PARSER_CONTRACT_NAME
"""Name of the parser contract (owned by the core boundary)."""

CONTRACT_VERSION = PARSER_CONTRACT_VERSION
"""Version of the checked-in parser contract. Bump it for breaking changes."""

CASES_PATH = Path(__file__).parent / "contracts" / "parse-v1.json"
"""Path to the canonical v1 parse conformance cases."""

RENDER_CASES_PATH = Path(__file__).parent / "contracts" / "render-v1.json"
"""Path to the canonical v1 HTML rendering cases."""

MARKDOWN_CASES_PATH = Path(__file__).parent / "contracts" / "markdown-v1.json"
"""Path to the canonical v1 Markdown rendering cases."""

MARKDOWN_PARSE_CASES_PATH = Path(__file__).parent / "contracts" / "parse-markdown-v1.json"
"""Path to the canonical v1 Markdown fact cases."""


class FactsParser(Protocol):
    """The subset of the parser boundary needed by the facts conformance suite."""

    def parse(self, wikitext: str) -> ParsedWikitext:
        """Parse one wikitext document into structured facts."""
        ...


@dataclass(frozen=True)
class ConformanceCase:
    """One input document and the exact result every implementation must return."""

    name: str
    wikitext: str
    expected: ParsedWikitext


def load_conformance_cases(path: Path = CASES_PATH) -> list[ConformanceCase]:
    """Load and validate the checked-in conformance cases.

    Raises:
        ValueError: If the file names another contract, another version, or a
            case is missing a required field.
    """
    payload: Any = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("contract") != CONTRACT_NAME:
        raise ValueError(f"expected contract {CONTRACT_NAME!r}, got {payload.get('contract')!r}")
    if payload.get("version") != CONTRACT_VERSION:
        raise ValueError(
            f"expected contract version {CONTRACT_VERSION}, got {payload.get('version')!r}"
        )

    cases: list[ConformanceCase] = []
    for raw in payload["cases"]:
        cases.append(
            ConformanceCase(
                name=raw["name"],
                wikitext=raw["wikitext"],
                expected=ParsedWikitext(
                    redirect_target=raw["expected"]["redirect_target"],
                    link_targets=list(raw["expected"]["link_targets"]),
                    template_targets=list(raw["expected"]["template_targets"]),
                    sections=list(raw["expected"]["sections"]),
                    categories=list(raw["expected"]["categories"]),
                    images=list(raw["expected"]["images"]),
                    external_links=list(raw["expected"]["external_links"]),
                ),
            )
        )
    return cases


def check_parser_conformance(
    parser: FactsParser, cases: Iterable[ConformanceCase] | None = None
) -> list[str]:
    """Run the conformance cases against ``parser``.

    Returns:
        Human-readable failure lines, one per differing field. An empty list
        means the implementation satisfies the v1 contract.
    """
    failures: list[str] = []
    for case in load_conformance_cases() if cases is None else cases:
        try:
            actual = parser.parse(case.wikitext)
        except Exception as exc:  # noqa: BLE001 - one bad case must not hide the rest
            failures.append(f"{case.name}: raised {type(exc).__name__}: {exc}")
            continue
        if actual.redirect_target != case.expected.redirect_target:
            failures.append(
                f"{case.name}: redirect_target {actual.redirect_target!r} != "
                f"{case.expected.redirect_target!r}"
            )
        if actual.link_targets != case.expected.link_targets:
            failures.append(
                f"{case.name}: link_targets {actual.link_targets!r} != "
                f"{case.expected.link_targets!r}"
            )
        if actual.template_targets != case.expected.template_targets:
            failures.append(
                f"{case.name}: template_targets {actual.template_targets!r} != "
                f"{case.expected.template_targets!r}"
            )
        if actual.sections != case.expected.sections:
            failures.append(
                f"{case.name}: sections {actual.sections!r} != {case.expected.sections!r}"
            )
        if actual.categories != case.expected.categories:
            failures.append(
                f"{case.name}: categories {actual.categories!r} != " f"{case.expected.categories!r}"
            )
        if actual.images != case.expected.images:
            failures.append(f"{case.name}: images {actual.images!r} != {case.expected.images!r}")
        if actual.external_links != case.expected.external_links:
            failures.append(
                f"{case.name}: external_links {actual.external_links!r} != "
                f"{case.expected.external_links!r}"
            )
    return failures


class MarkdownFactsParser(Protocol):
    """The subset of the parser boundary needed by the Markdown facts suite."""

    def parse_markdown(self, markdown: str) -> ParsedMarkdown:
        """Parse one Markdown document into structured facts."""
        ...


@dataclass(frozen=True)
class MarkdownFactsCase:
    """One Markdown document and the exact facts every implementation must return."""

    name: str
    markdown: str
    expected: ParsedMarkdown


def load_markdown_fact_cases(path: Path = MARKDOWN_PARSE_CASES_PATH) -> list[MarkdownFactsCase]:
    """Load and validate the checked-in Markdown fact cases.

    Raises:
        ValueError: If the file names another contract or version.
    """
    payload: Any = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("contract") != MARKDOWN_PARSE_CONTRACT_NAME:
        raise ValueError(
            f"expected contract {MARKDOWN_PARSE_CONTRACT_NAME!r}, "
            f"got {payload.get('contract')!r}"
        )
    if payload.get("version") != MARKDOWN_PARSE_CONTRACT_VERSION:
        raise ValueError(
            f"expected contract version {MARKDOWN_PARSE_CONTRACT_VERSION}, "
            f"got {payload.get('version')!r}"
        )
    return [
        MarkdownFactsCase(
            name=raw["name"],
            markdown=raw["markdown"],
            expected=ParsedMarkdown(
                link_targets=list(raw["expected"]["link_targets"]),
                template_targets=list(raw["expected"]["template_targets"]),
                external_links=list(raw["expected"]["external_links"]),
                images=list(raw["expected"]["images"]),
            ),
        )
        for raw in payload["cases"]
    ]


def check_markdown_conformance(
    parser: MarkdownFactsParser,
    cases: Iterable[MarkdownFactsCase] | None = None,
) -> list[str]:
    """Run the Markdown fact cases against ``parser``.

    Returns:
        Human-readable failure lines. An empty list means the implementation
        satisfies the v1 Markdown fact contract.
    """
    failures: list[str] = []
    for case in load_markdown_fact_cases() if cases is None else cases:
        try:
            actual = parser.parse_markdown(case.markdown)
        except Exception as exc:  # noqa: BLE001 - one bad case must not hide the rest
            failures.append(f"{case.name}: raised {type(exc).__name__}: {exc}")
            continue
        if actual.link_targets != case.expected.link_targets:
            failures.append(
                f"{case.name}: link_targets {actual.link_targets!r} != "
                f"{case.expected.link_targets!r}"
            )
        if actual.template_targets != case.expected.template_targets:
            failures.append(
                f"{case.name}: template_targets {actual.template_targets!r} != "
                f"{case.expected.template_targets!r}"
            )
        if actual.external_links != case.expected.external_links:
            failures.append(
                f"{case.name}: external_links {actual.external_links!r} != "
                f"{case.expected.external_links!r}"
            )
        if actual.images != case.expected.images:
            failures.append(f"{case.name}: images {actual.images!r} != {case.expected.images!r}")
    return failures


def assert_markdown_conformance(
    parser: MarkdownFactsParser,
    cases: Iterable[MarkdownFactsCase] | None = None,
) -> None:
    """Assert that ``parser`` satisfies every Markdown fact case.

    Raises:
        AssertionError: Listing every failure when the implementation does not
            satisfy the contract.
    """
    failures = check_markdown_conformance(parser, cases)
    if failures:
        raise AssertionError("markdown conformance failures:\n" + "\n".join(failures))


def assert_parser_conformance(
    parser: FactsParser, cases: Iterable[ConformanceCase] | None = None
) -> None:
    """Assert that ``parser`` satisfies every conformance case.

    Raises:
        AssertionError: Listing every failure when the implementation does not
            satisfy the contract.
    """
    failures = check_parser_conformance(parser, cases)
    if failures:
        raise AssertionError("parser conformance failures:\n" + "\n".join(failures))


@dataclass(frozen=True)
class RenderCase:
    """One wikitext document and the exact escaped HTML every renderer must return.

    ``images`` and ``existing_titles`` are optional caller-supplied inputs for the
    image-map and red-link cases; ``existing_titles`` is ``None`` when the case
    does not test red links.
    """

    name: str
    wikitext: str
    html: str
    images: Mapping[str, str] = field(default_factory=dict)
    existing_titles: tuple[str, ...] | None = None


def load_render_cases(path: Path = RENDER_CASES_PATH) -> list[RenderCase]:
    """Load and validate the checked-in HTML rendering cases.

    Raises:
        ValueError: If the file names another contract or version.
    """
    payload: Any = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("contract") != RENDER_CONTRACT_NAME:
        raise ValueError(
            f"expected contract {RENDER_CONTRACT_NAME!r}, got {payload.get('contract')!r}"
        )
    if payload.get("version") != RENDER_CONTRACT_VERSION:
        raise ValueError(
            f"expected contract version {RENDER_CONTRACT_VERSION}, got {payload.get('version')!r}"
        )
    return [
        RenderCase(
            name=raw["name"],
            wikitext=raw["wikitext"],
            html=raw["html"],
            images=dict(raw.get("images", {})),
            existing_titles=(tuple(raw["existing_titles"]) if "existing_titles" in raw else None),
        )
        for raw in payload["cases"]
    ]


def check_renderer_conformance(
    renderer: Callable[..., str], cases: Iterable[RenderCase] | None = None
) -> list[str]:
    """Run the rendering cases against ``renderer``.

    A case that supplies ``images`` or ``existing_titles`` passes them as keyword
    arguments; other cases call the renderer with the wikitext alone, so a simple
    ``Callable[[str], str]`` still works.

    Returns:
        Human-readable failure lines. An empty list means the implementation
        satisfies the v1 rendering contract.
    """
    failures: list[str] = []
    for case in load_render_cases() if cases is None else cases:
        options: dict[str, object] = {}
        if case.images:
            options["image_map"] = case.images
        if case.existing_titles is not None:
            options["existing_titles"] = set(case.existing_titles)
        try:
            actual = renderer(case.wikitext, **options)
        except Exception as exc:  # noqa: BLE001 - one bad case must not hide the rest
            failures.append(f"{case.name}: raised {type(exc).__name__}: {exc}")
            continue
        if actual != case.html:
            failures.append(f"{case.name}: {actual!r} != {case.html!r}")
    return failures


def assert_renderer_conformance(
    renderer: Callable[..., str], cases: Iterable[RenderCase] | None = None
) -> None:
    """Assert that ``renderer`` satisfies every rendering case.

    Raises:
        AssertionError: Listing every failure when the implementation does not
            satisfy the contract.
    """
    failures = check_renderer_conformance(renderer, cases)
    if failures:
        raise AssertionError("renderer conformance failures:\n" + "\n".join(failures))


@dataclass(frozen=True)
class MarkdownCase:
    """One Markdown document and the exact HTML every renderer must return."""

    name: str
    markdown: str
    html: str


def load_markdown_cases(path: Path = MARKDOWN_CASES_PATH) -> list[MarkdownCase]:
    """Load and validate the checked-in Markdown rendering cases."""
    payload: Any = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("contract") != MARKDOWN_CONTRACT_NAME:
        raise ValueError(
            f"expected contract {MARKDOWN_CONTRACT_NAME!r}, got {payload.get('contract')!r}"
        )
    if payload.get("version") != MARKDOWN_CONTRACT_VERSION:
        raise ValueError(
            f"expected contract version {MARKDOWN_CONTRACT_VERSION}, got {payload.get('version')!r}"
        )
    return [
        MarkdownCase(name=raw["name"], markdown=raw["markdown"], html=raw["html"])
        for raw in payload["cases"]
    ]


def check_markdown_render_conformance(
    renderer: Callable[[str], str], cases: Iterable[MarkdownCase] | None = None
) -> list[str]:
    """Run the Markdown rendering cases against ``renderer``; return failure lines."""
    failures: list[str] = []
    for case in load_markdown_cases() if cases is None else cases:
        try:
            actual = renderer(case.markdown)
        except Exception as exc:  # noqa: BLE001 - one bad case must not hide the rest
            failures.append(f"{case.name}: raised {type(exc).__name__}: {exc}")
            continue
        if actual != case.html:
            failures.append(f"{case.name}: {actual!r} != {case.html!r}")
    return failures


def assert_markdown_render_conformance(
    renderer: Callable[[str], str], cases: Iterable[MarkdownCase] | None = None
) -> None:
    """Assert that ``renderer`` satisfies every Markdown rendering case."""
    failures = check_markdown_render_conformance(renderer, cases)
    if failures:
        raise AssertionError("markdown conformance failures:\n" + "\n".join(failures))
