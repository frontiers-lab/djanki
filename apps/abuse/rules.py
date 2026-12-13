"""A small, safe expression language for abuse-filter rules.

The language is deliberately not Python. It has no names, callables, imports or
attribute access: a rule can only read the edit context documented below and
combine conditions with ``and``, ``or``, ``not`` and parentheses. Parsing builds
an immutable syntax tree, so evaluation never executes administrator-supplied
code.

Grammar::

    expression  := or_expr
    or_expr     := and_expr ( "or" and_expr )*
    and_expr    := unary ( "and" unary )*
    unary       := "not" unary | "(" expression ")" | condition
    condition   := text_condition | number_condition | group_condition

    text_condition   := text_field text_operator STRING
    number_condition := number_field number_operator INTEGER
                     |  number_field "in" "(" INTEGER ("," INTEGER)* ")"
    group_condition  := "user_in_group" [ "==" | "=" ] STRING

Text fields are ``title``, ``summary``, ``added_text`` and ``removed_text`` and
accept ``contains``, ``matches`` or ``equals`` (``=``/``==`` also mean equals).
Number fields are ``namespace``, ``page_size_delta`` and ``user_edit_count`` and
accept ``=``/``==``, ``!=``, ``<``, ``<=``, ``>``, ``>=`` or ``in``. Keywords and
field names are case-insensitive; string values keep their case. Text matching
is case-insensitive and ``matches`` compiles a Python regular expression with
:data:`re.IGNORECASE`.

The parser bounds rule length, token count and pattern length so a definition
cannot turn into an unbounded parse. Regular expressions are still regular
expressions: they run in-process against the submitted text, so operators should
keep patterns simple. Backreferences are rejected because they are the easiest
way to build a catastrophic pattern.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

from .exceptions import AbuseRuleSyntaxError

MAX_RULE_LENGTH: Final = 8_000
"""Maximum number of characters accepted in one rule expression."""

MAX_PATTERN_LENGTH: Final = 500
"""Maximum number of characters accepted in a ``matches`` regular expression."""

MAX_TOKENS: Final = 2_000
"""Maximum token count accepted in one rule expression."""

MAX_NESTING: Final = 64
"""Maximum parentheses/``not`` nesting depth accepted in one rule expression."""

TEXT_FIELDS: Final[frozenset[str]] = frozenset({"title", "summary", "added_text", "removed_text"})
"""Condition fields that read a piece of text from the edit context."""

NUMBER_FIELDS: Final[frozenset[str]] = frozenset(
    {"namespace", "page_size_delta", "user_edit_count"}
)
"""Condition fields that read an integer from the edit context."""

TEXT_OPERATORS: Final[frozenset[str]] = frozenset({"contains", "matches", "equals"})
"""Named operators accepted by a text field."""

NUMBER_OPERATORS: Final[frozenset[str]] = frozenset({"=", "==", "!=", "<", "<=", ">", ">="})
"""Symbolic comparison operators accepted by a number field."""

_BACKREFERENCE = re.compile(r"\\(?:[1-9]|g<|k<)|\(\?P=")
"""Constructs that can make a regular expression backtrack catastrophically."""


@dataclass(frozen=True)
class RuleContext:
    """The edit facts a rule may inspect.

    ``title`` is the primary title without its namespace prefix; ``namespace`` is
    the numeric namespace. ``added_text`` and ``removed_text`` are the changed
    lines of the main slot, joined with newlines. ``page_size_delta`` is the UTF-8
    byte difference between the new and current main-slot text.
    """

    title: str
    namespace: int
    added_text: str
    removed_text: str
    summary: str
    user_groups: frozenset[str]
    page_size_delta: int
    user_edit_count: int


@dataclass(frozen=True)
class _Token:
    """One lexical token with its source position for error messages."""

    kind: str
    value: str
    position: int


class _Node:
    """Base class for a parsed rule expression node."""

    __slots__ = ()


@dataclass(frozen=True)
class _TextCondition(_Node):
    """A case-insensitive text comparison."""

    field: str
    operator: str
    value: str
    pattern: re.Pattern[str] | None = None


@dataclass(frozen=True)
class _NumberCondition(_Node):
    """An integer comparison, including membership in a tuple."""

    field: str
    operator: str
    value: int | None = None
    values: tuple[int, ...] = ()


@dataclass(frozen=True)
class _GroupCondition(_Node):
    """A membership test against the author's group names."""

    group: str


@dataclass(frozen=True)
class _Not(_Node):
    """Logical negation."""

    operand: _Node


@dataclass(frozen=True)
class _And(_Node):
    """Logical conjunction."""

    left: _Node
    right: _Node


@dataclass(frozen=True)
class _Or(_Node):
    """Logical disjunction."""

    left: _Node
    right: _Node


@dataclass(frozen=True)
class CompiledRule:
    """A validated rule that can be evaluated against :class:`RuleContext`."""

    source: str
    root: _Node

    def matches(self, context: RuleContext) -> bool:
        """Return whether the rule accepts ``context``."""
        return _evaluate(self.root, context)


def compile_rule(source: str) -> CompiledRule:
    """Parse ``source`` and return a compiled rule.

    Raises:
        AbuseRuleSyntaxError: If the expression is empty, too long, uses an
            unknown field or operator, has unbalanced parentheses, contains an
            invalid regular expression, or uses backreferences.
    """
    if not isinstance(source, str) or not source.strip():
        raise AbuseRuleSyntaxError("An abuse rule cannot be empty")
    if len(source) > MAX_RULE_LENGTH:
        raise AbuseRuleSyntaxError(
            f"An abuse rule may be at most {MAX_RULE_LENGTH} characters long"
        )
    tokens = _tokenize(source)
    if len(tokens) > MAX_TOKENS:
        raise AbuseRuleSyntaxError(f"An abuse rule may contain at most {MAX_TOKENS} tokens")
    parser = _Parser(tokens)
    try:
        root = parser.parse()
    except RecursionError as exc:  # pragma: no cover - depth guard fires first
        raise AbuseRuleSyntaxError("The abuse rule is nested too deeply") from exc
    return CompiledRule(source=source, root=root)


def _tokenize(source: str) -> list[_Token]:
    """Split ``source`` into tokens, raising on an unterminated string."""
    tokens: list[_Token] = []
    index = 0
    length = len(source)
    while index < length:
        char = source[index]
        if char.isspace():
            index += 1
            continue
        if char == "(":
            tokens.append(_Token("LPAREN", char, index))
            index += 1
            continue
        if char == ")":
            tokens.append(_Token("RPAREN", char, index))
            index += 1
            continue
        if char == ",":
            tokens.append(_Token("COMMA", char, index))
            index += 1
            continue
        if char in "=!<>":
            two = source[index : index + 2]
            if two in {"==", "!=", "<=", ">="}:
                tokens.append(_Token("OP", two, index))
                index += 2
            else:
                tokens.append(_Token("OP", char, index))
                index += 1
            continue
        if char in {'"', "'"}:
            token, index = _read_string(source, index)
            tokens.append(token)
            continue
        if char.isdigit() or (char == "-" and index + 1 < length and source[index + 1].isdigit()):
            start = index
            index += 1
            while index < length and source[index].isdigit():
                index += 1
            tokens.append(_Token("INT", source[start:index], start))
            continue
        if char.isalpha() or char == "_":
            start = index
            index += 1
            while index < length and (source[index].isalnum() or source[index] == "_"):
                index += 1
            tokens.append(_Token("IDENT", source[start:index], start))
            continue
        raise AbuseRuleSyntaxError(
            f"Unexpected character {char!r} at position {index} in the abuse rule"
        )
    tokens.append(_Token("EOF", "", length))
    return tokens


def _read_string(source: str, start: int) -> tuple[_Token, int]:
    """Read one quoted string, returning the token and the next index."""
    quote = source[start]
    index = start + 1
    pieces: list[str] = []
    escapes = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"', "'": "'"}
    while index < len(source):
        char = source[index]
        if char == quote:
            return _Token("STRING", "".join(pieces), start), index + 1
        if char == "\\":
            if index + 1 >= len(source):
                break
            escaped = source[index + 1]
            pieces.append(escapes.get(escaped, "\\" + escaped))
            index += 2
            continue
        pieces.append(char)
        index += 1
    raise AbuseRuleSyntaxError(
        f"Unterminated string starting at position {start} in the abuse rule"
    )


class _Parser:
    """Recursive-descent parser for one already-tokenized rule."""

    def __init__(self, tokens: list[_Token]) -> None:
        """Store the token stream and start at the first token."""
        self._tokens = tokens
        self._index = 0
        self._depth = 0

    def parse(self) -> _Node:
        """Return the root node, rejecting trailing tokens."""
        node = self._parse_or()
        token = self._current
        if token.kind != "EOF":
            raise AbuseRuleSyntaxError(
                f"Unexpected {token.value!r} at position {token.position} in the abuse rule"
            )
        return node

    @property
    def _current(self) -> _Token:
        """Return the token under the cursor."""
        return self._tokens[self._index]

    def _advance(self) -> _Token:
        """Return the current token and move past it."""
        token = self._current
        if token.kind != "EOF":
            self._index += 1
        return token

    def _accept_keyword(self, keyword: str) -> bool:
        """Consume a case-insensitive keyword when present."""
        token = self._current
        if token.kind == "IDENT" and token.value.lower() == keyword:
            self._index += 1
            return True
        return False

    def _expect(self, kind: str, description: str) -> _Token:
        """Return the current token of ``kind``, or raise a syntax error."""
        token = self._current
        if token.kind != kind:
            raise AbuseRuleSyntaxError(
                f"Expected {description} at position {token.position} in the abuse rule"
            )
        return self._advance()

    def _parse_or(self) -> _Node:
        """Parse ``and_expr (or and_expr)*``."""
        node = self._parse_and()
        while self._accept_keyword("or"):
            node = _Or(left=node, right=self._parse_and())
        return node

    def _parse_and(self) -> _Node:
        """Parse ``unary (and unary)*``."""
        node = self._parse_unary()
        while self._accept_keyword("and"):
            node = _And(left=node, right=self._parse_unary())
        return node

    def _parse_unary(self) -> _Node:
        """Parse negation, a parenthesized expression or one condition."""
        if self._accept_keyword("not"):
            self._descend()
            try:
                operand = self._parse_unary()
            finally:
                self._ascend()
            return _Not(operand)
        if self._current.kind == "LPAREN":
            self._index += 1
            self._descend()
            try:
                node = self._parse_or()
            finally:
                self._ascend()
            self._expect("RPAREN", "')'")
            return node
        return self._parse_condition()

    def _descend(self) -> None:
        """Enter one nesting level, rejecting excessive depth."""
        self._depth += 1
        if self._depth > MAX_NESTING:
            raise AbuseRuleSyntaxError(
                f"An abuse rule may be nested at most {MAX_NESTING} levels deep"
            )

    def _ascend(self) -> None:
        """Leave one nesting level."""
        self._depth -= 1

    def _parse_condition(self) -> _Node:
        """Parse one field/operator/operand condition."""
        field_token = self._expect("IDENT", "a condition field")
        field = field_token.value.lower()
        if field == "user_in_group":
            return self._parse_group_condition()
        if field in TEXT_FIELDS:
            return self._parse_text_condition(field)
        if field in NUMBER_FIELDS:
            return self._parse_number_condition(field)
        raise AbuseRuleSyntaxError(
            f"Unknown abuse rule field {field_token.value!r}; expected one of "
            + ", ".join(sorted(TEXT_FIELDS | NUMBER_FIELDS | {"user_in_group"}))
        )

    def _parse_group_condition(self) -> _Node:
        """Parse ``user_in_group [==|=] "group"``."""
        operator = self._current
        if operator.kind == "OP" and operator.value in {"=", "=="}:
            self._index += 1
        value = self._expect("STRING", "a quoted group name")
        if not value.value.strip():
            raise AbuseRuleSyntaxError("user_in_group needs a non-empty group name")
        return _GroupCondition(group=value.value.casefold())

    def _parse_text_condition(self, field: str) -> _Node:
        """Parse ``field (contains|matches|equals|=|==) "text"``."""
        token = self._current
        if token.kind == "OP" and token.value in {"=", "=="}:
            self._index += 1
            operator = "equals"
        elif token.kind == "IDENT" and token.value.lower() in TEXT_OPERATORS:
            self._index += 1
            operator = token.value.lower()
        else:
            raise AbuseRuleSyntaxError(
                f"Field {field!r} needs 'contains', 'matches', 'equals', '=' or '==' at "
                f"position {token.position} in the abuse rule"
            )
        value = self._expect("STRING", "a quoted text value")
        pattern = None
        if operator == "matches":
            pattern = _compile_pattern(value.value)
        return _TextCondition(
            field=field,
            operator=operator,
            value=value.value if operator == "matches" else value.value.casefold(),
            pattern=pattern,
        )

    def _parse_number_condition(self, field: str) -> _Node:
        """Parse a numeric comparison or ``in`` list."""
        token = self._current
        if token.kind == "IDENT" and token.value.lower() == "in":
            self._index += 1
            self._expect("LPAREN", "'('")
            values = [self._expect_int()]
            while self._current.kind == "COMMA":
                self._index += 1
                values.append(self._expect_int())
            self._expect("RPAREN", "')'")
            if not values:
                raise AbuseRuleSyntaxError("An 'in' list needs at least one integer")
            return _NumberCondition(field=field, operator="in", values=tuple(values))
        if token.kind != "OP" or token.value not in NUMBER_OPERATORS:
            raise AbuseRuleSyntaxError(
                f"Field {field!r} needs one of =, ==, !=, <, <=, >, >= or 'in' at "
                f"position {token.position} in the abuse rule"
            )
        self._index += 1
        return _NumberCondition(field=field, operator=token.value, value=self._expect_int())

    def _expect_int(self) -> int:
        """Return the current integer token as an ``int``."""
        token = self._expect("INT", "an integer")
        try:
            return int(token.value)
        except ValueError as exc:  # pragma: no cover - tokenizer guarantees digits
            raise AbuseRuleSyntaxError(
                f"Invalid integer {token.value!r} at position {token.position}"
            ) from exc


def _compile_pattern(pattern: str) -> re.Pattern[str]:
    """Compile a ``matches`` pattern with the documented safety limits.

    Raises:
        AbuseRuleSyntaxError: If the pattern is too long, contains a
            backreference, or is not a valid Python regular expression.
    """
    if len(pattern) > MAX_PATTERN_LENGTH:
        raise AbuseRuleSyntaxError(
            f"A matches pattern may be at most {MAX_PATTERN_LENGTH} characters long"
        )
    if _BACKREFERENCE.search(pattern):
        raise AbuseRuleSyntaxError("Backreferences are not allowed in an abuse rule pattern")
    try:
        return re.compile(pattern, re.IGNORECASE)
    except re.error as exc:
        raise AbuseRuleSyntaxError(f"Invalid regular expression: {exc}") from exc


def _evaluate(node: _Node, context: RuleContext) -> bool:
    """Evaluate one syntax-tree node against ``context``."""
    if isinstance(node, _And):
        return _evaluate(node.left, context) and _evaluate(node.right, context)
    if isinstance(node, _Or):
        return _evaluate(node.left, context) or _evaluate(node.right, context)
    if isinstance(node, _Not):
        return not _evaluate(node.operand, context)
    if isinstance(node, _TextCondition):
        haystack = str(getattr(context, node.field))
        if node.operator == "contains":
            return node.value in haystack.casefold()
        if node.operator == "equals":
            return haystack.casefold() == node.value
        if node.pattern is None:  # pragma: no cover - parser always compiles matches
            return False
        return node.pattern.search(haystack) is not None
    if isinstance(node, _NumberCondition):
        actual = int(getattr(context, node.field))
        if node.operator == "in":
            return actual in node.values
        expected = node.value if node.value is not None else 0
        if node.operator in {"=", "=="}:
            return actual == expected
        if node.operator == "!=":
            return actual != expected
        if node.operator == "<":
            return actual < expected
        if node.operator == "<=":
            return actual <= expected
        if node.operator == ">":
            return actual > expected
        if node.operator == ">=":
            return actual >= expected
        return False
    if isinstance(node, _GroupCondition):
        return node.group in context.user_groups
    raise AbuseRuleSyntaxError("Unknown abuse rule node")  # pragma: no cover - closed AST


__all__ = [
    "CompiledRule",
    "MAX_NESTING",
    "MAX_PATTERN_LENGTH",
    "MAX_RULE_LENGTH",
    "NUMBER_FIELDS",
    "RuleContext",
    "TEXT_FIELDS",
    "compile_rule",
]
