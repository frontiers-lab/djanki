"""Bounded wikitext template expansion."""

from __future__ import annotations

import ast
import logging
import operator
import re
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Literal

from django.conf import settings
from django.db import connection

from apps.core.constants import SlotRole
from apps.core.exceptions import InvalidTitle, PageNotFound, RedirectLoop
from apps.core.namespaces import MAIN, MODULE, TEMPLATE, namespace_name
from apps.core.permissions import can
from apps.core.services.revisions import get_revision_state
from apps.core.services.titles import resolve_title
from apps.core.titles import normalize_title
from apps.property.constants import (
    TRACKING_SCRIPT_ERRORS,
    TRACKING_TEMPLATE_LOOPS,
)
from apps.template.services.lua import (
    LuaFrame,
    LuaModuleError,
    LuaModuleRuntime,
)
from apps.template.services.templatedata import strip_templatedata

if TYPE_CHECKING:
    from apps.core.models.page import Page

logger = logging.getLogger(__name__)

MAX_TEMPLATE_NESTING = 10
MAX_TEMPLATE_EXPANSIONS = 200
MAX_EXPANDED_CHARS = 500_000
DEFAULT_CPU_SECONDS = 2.0


@dataclass(frozen=True)
class TemplateExpansion:
    """Expanded text plus the tracking categories the expansion implies."""

    text: str
    tracking_categories: tuple[str, ...] = ()


def _configured_cpu_seconds() -> float:
    """Return the configured per-page expansion budget in seconds."""
    value = getattr(settings, "DJANKI_TEMPLATE_CPU_SECONDS", DEFAULT_CPU_SECONDS)
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return DEFAULT_CPU_SECONDS
    return seconds


@dataclass(frozen=True)
class _TemplateSource:
    """Resolved source only: arguments, frames and output belong to each call."""

    page: Page
    title: str
    text: str


@dataclass
class _ExpansionBudget:
    """Mutable counters, deadline and tracking state for one page expansion.

    The instruction/size caps bound output; ``deadline`` bounds wall-clock time so a
    Lua module such as ``while true do end`` cannot hold a request open. An abort
    (CPU or instruction limit) marks the page with ``Pages with script errors`` and
    makes the whole expansion fail closed to empty text. Reaching the expansion or
    size cap is not an abort: those paths preserve the partial output.
    """

    max_expansions: int = MAX_TEMPLATE_EXPANSIONS
    max_chars: int = MAX_EXPANDED_CHARS
    cpu_seconds: float = field(default_factory=_configured_cpu_seconds)
    expansions: int = 0
    lua: LuaModuleRuntime | None = field(default=None)
    deadline: float = field(init=False)
    tracking: set[str] = field(default_factory=set)
    aborted: bool = False
    _stats: dict[str, int] | None = field(default=None, repr=False)

    # One expansion, never shared between renders. Bound retained text independently
    # of the output cap: a large template may produce only a short string.
    sources: dict[str, _TemplateSource] = field(default_factory=dict, repr=False)
    source_chars: int = 0

    def __post_init__(self) -> None:
        """Record the absolute wall-clock deadline for this expansion."""
        self.deadline = (
            time.monotonic() + self.cpu_seconds if self.cpu_seconds > 0 else float("inf")
        )

    def expired(self) -> bool:
        """Return whether the CPU budget has been exceeded or the expansion aborted."""
        return self.aborted or time.monotonic() >= self.deadline

    def consume_expansion(self) -> bool:
        """Consume one expansion slot, returning ``False`` once exhausted or expired.

        Wall-clock expiry is a runaway render and aborts the expansion. Exhausting
        the expansion count is a legitimate large page, so it returns ``False``
        without aborting; callers keep the text accumulated so far and pass the
        remaining raw wikitext through instead of blanking the page.
        """
        if self.expired():
            self.abort("CPU budget exceeded", TRACKING_SCRIPT_ERRORS)
            return False
        if self.expansions >= self.max_expansions:
            return False
        self.expansions += 1
        return True

    def abort(self, reason: str, category: str) -> None:
        """Fail the expansion closed and mark ``category`` once."""
        self.tracking.add(category)
        if not self.aborted:
            self.aborted = True
            logger.warning("Template expansion aborted: %s", reason)

    def note(self, category: str) -> None:
        """Record a tracking category without aborting the expansion."""
        self.tracking.add(category)

    def stats(self) -> dict[str, int]:
        """Return the request/page-scoped site statistics, computed once."""
        if self._stats is None:
            try:
                self._stats = _site_stats()
            except Exception:  # noqa: BLE001 - stats must never break a render
                logger.exception("Could not compute mw.site.stats")
                self._stats = {
                    "pages": 0,
                    "articles": 0,
                    "edits": 0,
                    "files": 0,
                    "users": 0,
                }
        return self._stats


def expand_templates(
    wikitext: str,
    *,
    user,
    max_depth: int = 10,
    context_title: str | None = None,
) -> str:
    """Expand readable templates and parser functions in ``wikitext``.

    A text-only wrapper around :func:`expand_templates_with_tracking` for renderers
    that do not persist tracking categories. Unknown, unreadable and cyclic template
    invocations are omitted. Parameters support positional values, named values and
    defaults. Common parser functions and magic words are evaluated;
    ``context_title`` supplies the page title for page-dependent magic words.
    """
    return expand_templates_with_tracking(
        wikitext,
        user=user,
        max_depth=max_depth,
        context_title=context_title,
    ).text


def expand_templates_with_tracking(
    wikitext: str,
    *,
    user,
    max_depth: int = 10,
    context_title: str | None = None,
) -> TemplateExpansion:
    """Expand ``wikitext`` and report the tracking categories the result implies.

    Template cycles and depth exhaustion mark ``Pages with template loops``; Lua
    errors, a missing ``lupa`` runtime and CPU/instruction budget aborts mark
    ``Pages with script errors``. A runaway-module abort returns empty text so it
    cannot emit partial output, while the expansion-count and size caps keep the
    text accumulated so far (plus the raw remaining wikitext) and are not treated
    as errors.
    """
    if max_depth < 1:
        return TemplateExpansion(wikitext)
    budget = _ExpansionBudget()
    text = _expand(
        _strip_comments(wikitext),
        user=user,
        stack=frozenset(),
        depth=0,
        max_depth=min(max_depth, MAX_TEMPLATE_NESTING),
        context_title=context_title,
        budget=budget,
    )
    if budget.aborted:
        text = ""
    return TemplateExpansion(text=text, tracking_categories=tuple(sorted(budget.tracking)))


_NOWIKI_OPEN = re.compile(r"<nowiki(?=[\s/>])[^>]*>", re.IGNORECASE)
_NOWIKI_CLOSE = re.compile(r"</nowiki\s*>", re.IGNORECASE)


def _nowiki_end(text: str, index: int) -> int | None:
    """Skip a literal region without replacing it or changing source offsets."""
    opening = _NOWIKI_OPEN.match(text, index)
    if not opening:
        return None
    if opening.group().rstrip(">").rstrip().endswith("/"):
        return opening.end()
    closing = _NOWIKI_CLOSE.search(text, opening.end())
    return closing.end() if closing else None


def _strip_comments(text: str) -> str:
    """Remove comments outside literal nowiki regions."""
    if "<!--" not in text:
        return text
    output: list[str] = []
    cursor = 0
    index = text.find("<")
    while index >= 0:
        if text.startswith("<!--", index):
            output.append(text[cursor:index])
            end = text.find("-->", index + 4)
            if end < 0:
                return "".join(output)
            cursor = end + 3
            index = text.find("<", cursor)
        else:
            index = text.find("<", _nowiki_end(text, index) or index + 1)
    output.append(text[cursor:])
    return "".join(output)


_ONLYINCLUDE_RE = re.compile(
    r"<onlyinclude\b[^>]*>(.*?)</onlyinclude\s*>", re.IGNORECASE | re.DOTALL
)
_NOINCLUDE_RE = re.compile(r"<noinclude\b[^>]*>.*?</noinclude\s*>", re.IGNORECASE | re.DOTALL)
_INCLUDEONLY_TAG_RE = re.compile(r"</?includeonly\b[^>]*>", re.IGNORECASE)


def _apply_include_directives(text: str) -> str:
    """Apply MediaWiki's noinclude/includeonly/onlyinclude rules to template text.

    If any ``<onlyinclude>`` block exists only those blocks are transcluded.
    Otherwise ``<noinclude>`` blocks are dropped and ``<includeonly>`` tags are
    unwrapped. Unterminated tags stay as ordinary text.
    """
    only = _ONLYINCLUDE_RE.findall(text)
    if only:
        return "".join(only)
    text = _NOINCLUDE_RE.sub("", text)
    return _INCLUDEONLY_TAG_RE.sub("", text)


def module_targets(wikitext: str) -> list[str]:
    """Return the distinct module names used by ``{{#invoke:...}}`` in ``wikitext``.

    Used by the template-binding projection so a page depends on the module pages
    it invokes, including for cascading protection.
    """
    targets: list[str] = []
    seen: set[str] = set()
    index = 0
    while index < len(wikitext) - 1:
        if wikitext[index] == "<" and (end_literal := _nowiki_end(wikitext, index)):
            index = end_literal
            continue
        if wikitext.startswith("{{{", index):
            index += 3
            continue
        if not wikitext.startswith("{{", index):
            index += 1
            continue
        end = _find_construct_end(wikitext, index, "template")
        if end is None:
            index += 2
            continue
        body = wikitext[index + 2 : end - 2]
        name = _split_top_level(body, "|")[0].strip()
        if name.casefold().startswith("#invoke"):
            _, separator, module = name.partition(":")
            module = module.strip()
            if separator and module and module not in seen:
                seen.add(module)
                targets.append(module)
        index += 2
    return targets


def _expand(
    wikitext: str,
    *,
    user,
    stack: frozenset[int],
    depth: int,
    max_depth: int,
    context_title: str | None,
    budget: _ExpansionBudget,
    frame: LuaFrame | None = None,
) -> str:
    """Expand one level, recursively resolving nested template invocations."""
    if depth >= max_depth:
        budget.note(TRACKING_TEMPLATE_LOOPS)
        return wikitext

    output: list[str] = []
    output_len = 0
    cursor = 0
    index = 0
    while index < len(wikitext) - 1:
        if budget.expired():
            budget.abort("CPU budget exceeded", TRACKING_SCRIPT_ERRORS)
            return ""
        if wikitext[index] == "<" and (end_literal := _nowiki_end(wikitext, index)):
            index = end_literal
            continue
        if wikitext.startswith("{{{", index):
            parameter_end = _find_construct_end(wikitext, index, "parameter")
            if parameter_end is None:
                index += 3
            else:
                index = parameter_end
            continue
        if not wikitext.startswith("{{", index):
            index += 1
            continue

        invocation_end = _find_construct_end(wikitext, index, "template")
        if invocation_end is None:
            index += 2
            continue
        chunk = wikitext[cursor:index]
        output.append(chunk)
        output_len += len(chunk)
        if output_len >= budget.max_chars:
            output.append(wikitext[index:])
            return "".join(output)[: budget.max_chars]
        if not budget.consume_expansion():
            if budget.aborted:
                return ""
            # Expansion-count exhaustion mirrors the size cap: keep the expanded
            # prefix and pass the remaining raw wikitext through unchanged.
            tail = wikitext[index:]
            remaining = max(0, budget.max_chars - output_len)
            output.append(tail[:remaining])
            return "".join(output)
        body = wikitext[index + 2 : invocation_end - 2]
        expanded_piece = _expand_invocation(
            body,
            user=user,
            stack=stack,
            depth=depth,
            max_depth=max_depth,
            context_title=context_title,
            budget=budget,
            frame=frame,
        )
        remaining = budget.max_chars - output_len
        if len(expanded_piece) > remaining:
            output.append(expanded_piece[:remaining])
            return "".join(output)
        output.append(expanded_piece)
        output_len += len(expanded_piece)
        cursor = invocation_end
        index = invocation_end
    if budget.aborted:
        return ""
    tail = wikitext[cursor:]
    remaining = max(0, budget.max_chars - output_len)
    output.append(tail[:remaining])
    return "".join(output)


def _expand_invocation(
    body: str,
    *,
    user,
    stack: frozenset[int],
    depth: int,
    max_depth: int,
    context_title: str | None,
    budget: _ExpansionBudget,
    frame: LuaFrame | None = None,
) -> str:
    """Resolve and expand one balanced invocation."""
    name, *arguments = _split_top_level(body, "|")
    name = name.strip()
    lowered = name.casefold()
    if lowered.startswith("defaultsort") or lowered.startswith("displaytitle"):
        return ""
    if lowered.startswith("#invoke"):
        return _invoke_module(
            name,
            arguments,
            user=user,
            stack=stack,
            depth=depth,
            max_depth=max_depth,
            context_title=context_title,
            budget=budget,
            frame=frame,
        )
    if lowered.startswith("#"):
        function_name, separator, first_argument = name.partition(":")
        function_arguments = ([first_argument] if separator else []) + arguments
        return _expand_function(
            function_name.casefold(),
            function_arguments,
            user=user,
            stack=stack,
            depth=depth,
            max_depth=max_depth,
            context_title=context_title,
            budget=budget,
            frame=frame,
        )
    if lowered in _MAGIC_WORDS:
        return _MAGIC_WORDS[lowered](context_title)
    return _transclude_template(
        title=name,
        parameters=_parse_parameters(arguments),
        user=user,
        stack=stack,
        depth=depth,
        max_depth=max_depth,
        context_title=context_title,
        budget=budget,
        parent_frame=frame,
    )


def _full_title(page, fallback: str) -> str:
    """Return a namespace-prefixed title for the given page."""
    prefix = namespace_name(page.namespace)
    return f"{prefix}:{fallback}" if prefix else fallback


def _make_frame(
    *,
    args: dict[str, str],
    title: str,
    parent: LuaFrame | None,
    user,
    stack: frozenset[int],
    depth: int,
    max_depth: int,
    context_title: str | None,
    budget: _ExpansionBudget,
) -> LuaFrame:
    """Build a Lua frame with transclusion and parser-function callbacks."""

    def expand(value_title: str, value_args: dict[str, str], value_parent: LuaFrame | None) -> str:
        return _transclude_template(
            title=value_title,
            parameters=value_args,
            user=user,
            stack=stack,
            depth=depth + 1,
            max_depth=max_depth,
            context_title=context_title,
            budget=budget,
            parent_frame=value_parent,
        )

    def call_function(name: str, value_args: list[str], value_parent: LuaFrame | None) -> str:
        return _expand_function(
            name.casefold(),
            value_args,
            user=user,
            stack=stack,
            depth=depth + 1,
            max_depth=max_depth,
            context_title=context_title,
            budget=budget,
            frame=value_parent,
        )

    return LuaFrame(
        args=args,
        title=title,
        parent=parent,
        expand=expand,
        call_function=call_function,
    )


def _transclude_template(
    *,
    title: str,
    parameters: dict[str, str],
    user,
    stack: frozenset[int],
    depth: int,
    max_depth: int,
    context_title: str | None,
    budget: _ExpansionBudget,
    parent_frame: LuaFrame | None,
) -> str:
    """Resolve, substitute and expand one template by title."""
    if budget.expired():
        budget.abort("CPU budget exceeded", TRACKING_SCRIPT_ERRORS)
        return ""
    key = title.strip()
    source = budget.sources.get(key)
    if source is None:
        try:
            resolution = resolve_title(key, TEMPLATE)
        except (InvalidTitle, PageNotFound, RedirectLoop):
            return ""
        page = resolution.page
        full_title = _full_title(page, resolution.canonical_binding.display_title)
    else:
        page = source.page
        full_title = source.title
    if page.pk in stack:
        budget.note(TRACKING_TEMPLATE_LOOPS)
        return ""
    if not can(user, "read", page):
        return ""
    if source is None:
        revision = page.current_revision
        if revision is None:
            return ""
        text = strip_templatedata(get_revision_state(revision)[SlotRole.MAIN].text)
        text = _apply_include_directives(_strip_comments(text))
        source = _TemplateSource(page, full_title, text)
        if budget.source_chars + len(text) <= budget.max_chars:
            budget.sources[key] = source
            budget.source_chars += len(text)
    substituted = _substitute_parameters(source.text, parameters)
    template_frame = _make_frame(
        args=parameters,
        title=full_title,
        parent=parent_frame,
        user=user,
        stack=stack | {page.pk},
        depth=depth,
        max_depth=max_depth,
        context_title=context_title,
        budget=budget,
    )
    return _expand(
        substituted,
        user=user,
        stack=stack | {page.pk},
        depth=depth + 1,
        max_depth=max_depth,
        context_title=context_title,
        budget=budget,
        frame=template_frame,
    )


def _lua_title_api(user, text: str, namespace: int | None) -> dict | None:
    """Back ``mw.title.new`` with normalized, permission-checked page lookups."""
    try:
        normalized = normalize_title(text, namespace if namespace is not None else MAIN)
    except InvalidTitle:
        return None
    display = normalized.full_title
    info: dict = {
        "text": display,
        "prefixedText": display,
        "fullText": display,
        "namespace": normalized.namespace,
        "nsText": namespace_name(normalized.namespace),
        "exists": False,
        "id": 0,
        "isRedirect": False,
        "getContent": lambda: None,
    }
    try:
        resolved = resolve_title(display)
    except (InvalidTitle, PageNotFound, RedirectLoop):
        return info
    page = resolved.page
    if not can(user, "read", page):
        return info

    def content(*_args: object) -> str | None:
        revision = page.current_revision
        if revision is None:
            return None
        return get_revision_state(revision)[SlotRole.MAIN].text

    info.update(
        {
            "text": _full_title(page, resolved.canonical_binding.display_title),
            "prefixedText": _full_title(page, resolved.canonical_binding.display_title),
            "fullText": _full_title(page, resolved.canonical_binding.display_title),
            "exists": True,
            "id": page.pk,
            "isRedirect": page.redirect_target_id is not None,
            "getContent": content,
        }
    )
    return info


def _invoke_module(
    name: str,
    arguments: list[str],
    *,
    user,
    stack: frozenset[int],
    depth: int,
    max_depth: int,
    context_title: str | None,
    budget: _ExpansionBudget,
    frame: LuaFrame | None,
) -> str:
    """Execute ``#invoke`` through the sandboxed Lua runtime."""
    if budget.expired():
        budget.abort("CPU budget exceeded", TRACKING_SCRIPT_ERRORS)
        return ""
    _, separator, module_title = name.partition(":")
    module_title = module_title.strip()
    if not separator or not module_title or not arguments:
        return ""
    function_name = arguments[0].strip()
    if not function_name:
        return ""
    try:
        resolution = resolve_title(module_title, MODULE)
    except (InvalidTitle, PageNotFound, RedirectLoop):
        return ""
    page = resolution.page
    if page.pk in stack:
        budget.note(TRACKING_TEMPLATE_LOOPS)
        return ""
    if not can(user, "read", page):
        return ""
    revision = page.current_revision
    if revision is None:
        return ""
    if not budget.consume_expansion():
        return ""

    parameters = _parse_parameters(arguments[1:])
    expanded_args = {
        key: _expand(
            value,
            user=user,
            stack=stack | {page.pk},
            depth=depth + 1,
            max_depth=max_depth,
            context_title=context_title,
            budget=budget,
            frame=frame,
        )
        for key, value in parameters.items()
    }
    if budget.lua is None:
        try:
            budget.lua = LuaModuleRuntime(
                title_api=lambda text, namespace: _lua_title_api(user, text, namespace),
                site_name=_sitename(),
                stats=budget.stats(),
                deadline=budget.deadline,
            )
        except LuaModuleError as exc:
            logger.warning("Lua runtime unavailable: %s", exc)
            budget.note(TRACKING_SCRIPT_ERRORS)
            return ""
    runtime = budget.lua
    parent = frame
    while parent is not None:
        parent.args = runtime.args_table(parent.args)
        parent = parent.parent
    module_frame = _make_frame(
        args=expanded_args,
        title=_full_title(page, resolution.canonical_binding.display_title),
        parent=frame,
        user=user,
        stack=stack | {page.pk},
        depth=depth,
        max_depth=max_depth,
        context_title=context_title,
        budget=budget,
    )
    module_frame.args = runtime.args_table(expanded_args)
    source = get_revision_state(revision)[SlotRole.MAIN].text
    try:
        result = runtime.call(
            module_name=module_frame.title,
            source=source,
            function_name=function_name,
            frame=module_frame,
        )
    except LuaModuleError as exc:
        logger.warning("Lua module failed: %s", exc)
        if budget.expired():
            budget.abort("CPU budget exceeded", TRACKING_SCRIPT_ERRORS)
        else:
            budget.note(TRACKING_SCRIPT_ERRORS)
        return ""
    except Exception:  # noqa: BLE001 - never let a module break a page render
        logger.exception("Unexpected Lua module failure")
        if budget.expired():
            budget.abort("CPU budget exceeded", TRACKING_SCRIPT_ERRORS)
        else:
            budget.note(TRACKING_SCRIPT_ERRORS)
        return ""
    if budget.expired():
        budget.abort("CPU budget exceeded", TRACKING_SCRIPT_ERRORS)
        return ""
    if budget.expansions >= budget.max_expansions:
        return result[: budget.max_chars]
    return _expand(
        result,
        user=user,
        stack=stack | {page.pk},
        depth=depth + 1,
        max_depth=max_depth,
        context_title=context_title,
        budget=budget,
    )


def _find_construct_end(
    wikitext: str,
    start: int,
    kind: Literal["template", "parameter"],
) -> int | None:
    """Return the offset after a balanced template or parameter construct."""
    stack = [kind]
    index = start + (3 if kind == "parameter" else 2)
    while index < len(wikitext):
        if wikitext[index] == "<" and (end_literal := _nowiki_end(wikitext, index)):
            index = end_literal
            continue
        if wikitext.startswith("{{{", index):
            stack.append("parameter")
            index += 3
        elif wikitext.startswith("{{", index):
            stack.append("template")
            index += 2
        elif wikitext.startswith("}}}", index):
            if stack[-1] == "parameter":
                stack.pop()
                index += 3
            else:
                stack.pop()
                index += 2
        elif wikitext.startswith("}}", index):
            if stack[-1] == "template":
                stack.pop()
                index += 2
            else:
                index += 1
        else:
            index += 1
        if not stack:
            return index
    return None


def _split_top_level(value: str, separator: str) -> list[str]:
    """Split outside nested invocations, wikilinks and literal regions."""
    parts: list[str] = []
    link_depth = 0
    start = 0
    index = 0
    while index < len(value):
        if value[index] == "<" and (end_literal := _nowiki_end(value, index)):
            index = end_literal
        elif value.startswith("{{", index):
            kind: Literal["parameter", "template"] = (
                "parameter" if value.startswith("{{{", index) else "template"
            )
            end = _find_construct_end(value, index, kind)
            if end is None:
                break
            index = end
        elif value.startswith("[[", index):
            link_depth += 1
            index += 2
        elif link_depth and value.startswith("]]", index):
            link_depth -= 1
            index += 2
        elif value[index] == separator and not link_depth:
            parts.append(value[start:index])
            index += 1
            start = index
        else:
            index += 1
    parts.append(value[start:])
    return parts


def _substitute_parameters(
    wikitext: str,
    parameters: dict[str, str],
    *,
    depth: int = 0,
) -> str:
    """Replace positional and named parameter constructs, resolving nested defaults.

    ``{{{1|{{{2|fallback}}}}}}`` falls back to the second parameter and then to the
    literal fallback. Defaults are resolved recursively up to the template nesting
    limit.
    """
    if depth > MAX_TEMPLATE_NESTING:
        return ""
    output: list[str] = []
    cursor = 0
    index = 0
    while index < len(wikitext) - 2:
        if wikitext[index] == "<" and (end_literal := _nowiki_end(wikitext, index)):
            index = end_literal
            continue
        if not wikitext.startswith("{{{", index):
            index += 1
            continue
        end = _find_construct_end(wikitext, index, "parameter")
        if end is None:
            index += 3
            continue
        output.append(wikitext[cursor:index])
        body = wikitext[index + 3 : end - 3]
        name, *default = _split_top_level(body, "|")
        name = name.strip()
        if name in parameters:
            replacement = parameters[name]
        elif default:
            replacement = _substitute_parameters(default[0], parameters, depth=depth + 1)
        else:
            replacement = ""
        output.append(replacement)
        cursor = end
        index = end
    output.append(wikitext[cursor:])
    return "".join(output)


def _parse_parameters(arguments: list[str]) -> dict[str, str]:
    """Parse positional and named template argument values."""
    parameters: dict[str, str] = {}
    positional = 1
    for argument in arguments:
        name_and_value = _split_top_level(argument, "=")
        if len(name_and_value) > 1:
            name, value = name_and_value[0], "=".join(name_and_value[1:])
            parameters[name.strip()] = value.strip()
        else:
            parameters[str(positional)] = argument.strip()
            positional += 1
    return parameters


_BINOPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg}


def _expand_function(
    name: str,
    arguments: list[str],
    *,
    user,
    stack: frozenset[int],
    depth: int,
    max_depth: int,
    context_title: str | None,
    budget: _ExpansionBudget,
    frame: LuaFrame | None = None,
) -> str:
    """Evaluate one parser function invocation lazily with bounded recursion depth."""
    if budget.expired():
        budget.abort("CPU budget exceeded", TRACKING_SCRIPT_ERRORS)
        return ""

    def eval_text(raw: str) -> str:
        return _expand(
            raw,
            user=user,
            stack=stack,
            depth=depth + 1,
            max_depth=max_depth,
            context_title=context_title,
            budget=budget,
            frame=frame,
        )

    def eval_arg(index: int) -> str:
        if index >= len(arguments):
            return ""
        return eval_text(arguments[index])

    if name == "#if":
        condition = eval_arg(0).strip()
        return eval_arg(1) if condition else eval_arg(2)
    if name == "#ifeq":
        if len(arguments) < 3:
            return ""
        left, right = eval_arg(0).strip(), eval_arg(1).strip()
        try:
            equal = float(left) == float(right)
        except ValueError:
            equal = left == right
        return eval_arg(2) if equal else eval_arg(3)
    if name == "#switch":
        if not arguments:
            return ""
        target = eval_arg(0).strip()
        default_raw = ""
        for argument in arguments[1:]:
            parts = _split_top_level(argument, "=")
            if len(parts) > 1:
                case = eval_text(parts[0]).strip()
                value_raw = "=".join(parts[1:])
                if case.casefold() == "#default":
                    default_raw = value_raw
                elif case == target:
                    return eval_text(value_raw)
            else:
                default_raw = argument
        return eval_text(default_raw) if default_raw else ""
    if name == "#expr":
        return _evaluate_expression(eval_arg(0))
    if name == "#ifexpr":
        value = _evaluate_number(eval_arg(0))
        return eval_arg(1) if value else eval_arg(2)
    if name == "#iferror":
        iferror_value = eval_arg(0)
        failed = 'class="error"' in iferror_value or "class='error'" in iferror_value
        if failed:
            return eval_arg(1) if len(arguments) > 1 else ""
        return eval_arg(2) if len(arguments) > 2 else iferror_value
    if name == "#titleparts":
        return _titleparts(eval_arg(0), arguments[1:])
    if name == "#time":
        return _format_time(eval_arg(0), eval_arg(1) if len(arguments) > 1 else "", eval_arg(2))
    if name == "#ifexist":
        if len(arguments) < 2:
            return ""
        title = eval_arg(0).strip()
        try:
            resolution = resolve_title(title, 0)
        except (InvalidTitle, PageNotFound, RedirectLoop):
            exists = False
        else:
            exists = can(user, "read", resolution.page)
        return eval_arg(1) if exists else eval_arg(2)
    return ""


def _evaluate_number(text: str) -> float | None:
    """Evaluate a small arithmetic expression safely, returning ``None`` on error."""
    try:
        tree = ast.parse(text.strip(), mode="eval")
    except SyntaxError:
        return None

    def walk(node) -> float:
        if isinstance(node, ast.Expression):
            return walk(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return float(node.value)
        if isinstance(node, ast.BinOp) and type(node.op) in _BINOPS:
            # The allowed operator nodes all follow the same binary numeric signature.
            return _BINOPS[type(node.op)](walk(node.left), walk(node.right))
        if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
            return _UNARY[type(node.op)](walk(node.operand))  # type: ignore[operator]
        raise ValueError("unsupported expression")

    try:
        return walk(tree)
    except (ValueError, ZeroDivisionError, TypeError, OverflowError):
        return None


def _evaluate_expression(text: str) -> str:
    """Evaluate a small arithmetic expression safely, or return an empty string."""
    value = _evaluate_number(text)
    if value is None:
        return ""
    if value.is_integer():
        return str(int(value))
    return f"{value:.10g}"


def _titleparts(title: str, arguments: list[str]) -> str:
    """Return a slice of a ``/``-separated title, following ``#titleparts``."""
    parts = title.split("/")
    total = len(parts)

    def parse_int(raw: str, default: int) -> int:
        try:
            return int(raw.strip())
        except (AttributeError, ValueError):
            return default

    count = parse_int(arguments[0], total) if arguments else total
    first = parse_int(arguments[1], 1) if len(arguments) > 1 else 1
    start = total + first if first < 0 else first - 1
    start = max(0, min(start, total))
    end = total + count if count < 0 else start + count
    end = max(start, min(end, total))
    return "/".join(parts[start:end])


_TIME_FORMAT_CODES = "YymndjHGisFMDlUcr"
_TIME_TOKEN_RE = re.compile("|".join(sorted(_TIME_FORMAT_CODES, key=len, reverse=True)))


def _parse_time_argument(raw: str) -> datetime:
    """Parse ``#time``'s date argument, defaulting to the current UTC time."""
    text = raw.strip()
    if not text or text.casefold() in {"now", "today"}:
        return datetime.now(UTC)
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        moment = None
    if moment is None:
        for pattern in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d", "%Y%m%d%H%M%S"):
            try:
                moment = datetime.strptime(text, pattern)
                break
            except ValueError:
                continue
    if moment is None:
        return datetime.now(UTC)
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


_OFFSET_RE = re.compile(r"^\s*([+-]?\d+(?:\.\d+)?)\s*([a-z]*)\s*$", re.IGNORECASE)
_OFFSET_UNITS = {
    "": 3600.0,
    "s": 1.0,
    "sec": 1.0,
    "secs": 1.0,
    "second": 1.0,
    "seconds": 1.0,
    "m": 60.0,
    "min": 60.0,
    "mins": 60.0,
    "minute": 60.0,
    "minutes": 60.0,
    "h": 3600.0,
    "hour": 3600.0,
    "hours": 3600.0,
    "d": 86400.0,
    "day": 86400.0,
    "days": 86400.0,
}


def _apply_time_offset(moment: datetime, offset: str) -> datetime:
    """Apply a ``#time`` timezone/relative offset such as ``+2`` or ``-30 minutes``."""
    match = _OFFSET_RE.match(offset or "")
    if match is None:
        return moment
    unit = match.group(2).casefold()
    seconds = _OFFSET_UNITS.get(unit)
    if seconds is None:
        return moment
    return moment + timedelta(seconds=float(match.group(1)) * seconds)


def _format_timestamp(fmt: str, moment: datetime) -> str:
    """Format a UTC datetime using the common MediaWiki ``#time`` codes."""
    codes = {
        "Y": f"{moment.year:04d}",
        "y": f"{moment.year % 100:02d}",
        "m": f"{moment.month:02d}",
        "n": str(moment.month),
        "d": f"{moment.day:02d}",
        "j": str(moment.day),
        "H": f"{moment.hour:02d}",
        "G": str(moment.hour),
        "i": f"{moment.minute:02d}",
        "s": f"{moment.second:02d}",
        "F": moment.strftime("%B"),
        "M": moment.strftime("%b"),
        "D": moment.strftime("%a"),
        "l": moment.strftime("%A"),
        "U": str(int(moment.timestamp())),
        "c": moment.isoformat(),
        "r": moment.strftime("%a, %d %b %Y %H:%M:%S +0000"),
    }
    return _TIME_TOKEN_RE.sub(lambda match: codes[match.group(0)], fmt)


def _format_time(fmt: str, when: str, offset: str) -> str:
    """Evaluate ``#time`` with a bounded set of format codes."""
    moment = _apply_time_offset(_parse_time_argument(when), offset)
    return _format_timestamp(fmt or "Y-m-d H:i:s", moment)


def _sitename() -> str:
    """Return the configured site name."""
    from apps.core.models.site import SiteConfig

    return SiteConfig.get_solo().site_name


def _page_count() -> str:
    """Return the live page count."""
    from apps.core.models.page import Page

    return str(Page.objects.filter(is_deleted=False).count())


def _file_count() -> str:
    """Return the live file count."""
    from apps.file.models import File

    return str(File.objects.filter(is_deleted=False).count())


def _site_stats() -> dict[str, int]:
    """Return the cheap aggregate counts backing ``mw.site.stats``.

    Computed at most once per page expansion. When this runs inside a write
    transaction (for example while a revision is being saved), the aggregates
    include that transaction's uncommitted rows and are a best-effort snapshot
    rather than a consistent read view; keep the queries aggregate-only so a render
    never materializes page rows.
    """
    if connection.in_atomic_block:
        logger.debug(
            "Computing mw.site.stats inside a transaction; counts are a best-effort snapshot"
        )
    from apps.core.models.page import Page
    from apps.core.models.revision import Revision
    from apps.file.models import File
    from apps.user.models import WikiUser

    return {
        "pages": Page.objects.filter(is_deleted=False).count(),
        "articles": Page.objects.filter(
            namespace=MAIN,
            is_deleted=False,
            is_suppressed=False,
            redirect_target__isnull=True,
        ).count(),
        "edits": Revision.objects.filter(deleted=False).count(),
        "files": File.objects.filter(is_deleted=False).count(),
        "users": WikiUser.objects.filter(is_active=True, is_deleted=False).count(),
    }


def _split_magic_title(title: str | None) -> tuple[str, str]:
    """Return ``(namespace, page)`` for a full title."""
    if not title:
        return "", ""
    namespace, separator, page = title.partition(":")
    return (namespace, page) if separator else ("", title)


def _pagename(title: str | None) -> str:
    """Return the page part of a title."""
    return _split_magic_title(title)[1]


def _namespace(title: str | None) -> str:
    """Return the namespace prefix of a title."""
    return _split_magic_title(title)[0]


def _basepagename(title: str | None) -> str:
    """Return the page name without its last subpage component."""
    return _pagename(title).rsplit("/", 1)[0]


def _subpagename(title: str | None) -> str:
    """Return the last subpage component."""
    return _pagename(title).rsplit("/", 1)[-1]


_MAGIC_WORDS = {
    "!": lambda title: "|",
    "pagename": _pagename,
    "fullpagename": lambda title: title or "",
    "namespace": _namespace,
    "basepagename": _basepagename,
    "subpagename": _subpagename,
    "sitename": lambda title: _sitename(),
    "numberofpages": lambda title: _page_count(),
    "numberoffiles": lambda title: _file_count(),
    "currentyear": lambda title: f"{datetime.now(UTC).year:04d}",
    "currentmonth": lambda title: f"{datetime.now(UTC).month:02d}",
    "currentmonthname": lambda title: datetime.now(UTC).strftime("%B"),
    "currentday": lambda title: f"{datetime.now(UTC).day:02d}",
    "currenttime": lambda title: datetime.now(UTC).strftime("%H:%M"),
}
