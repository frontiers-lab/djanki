"""Unit coverage for the safe abuse-filter rule language."""

from __future__ import annotations

import pytest

from apps.abuse.exceptions import AbuseRuleSyntaxError
from apps.abuse.rules import MAX_RULE_LENGTH, RuleContext, compile_rule


def _context(**overrides: object) -> RuleContext:
    """Return a rule context with sensible defaults and the requested changes."""
    values: dict[str, object] = {
        "title": "Example page",
        "namespace": 0,
        "added_text": "new text",
        "removed_text": "old text",
        "summary": "fixed a typo",
        "user_groups": frozenset({"user"}),
        "page_size_delta": 10,
        "user_edit_count": 3,
    }
    values.update(overrides)
    return RuleContext(**values)  # type: ignore[arg-type]


def test_text_contains_is_case_insensitive():
    """A contains condition folds case on both sides."""
    rule = compile_rule('title contains "EXAMPLE"')
    assert rule.matches(_context(title="An example page")) is True
    assert rule.matches(_context(title="Other")) is False


def test_text_equals_and_regex():
    """Equals and matches use the documented text semantics."""
    equals = compile_rule('summary equals "FIXED A TYPO"')
    assert equals.matches(_context(summary="fixed a typo")) is True
    regex = compile_rule('added_text matches "^\\s*spam\\b"')
    assert regex.matches(_context(added_text="  Spam and eggs")) is True
    assert regex.matches(_context(added_text="ham and eggs")) is False


def test_added_and_removed_text_fields():
    """Both sides of the line diff are addressable."""
    added = compile_rule('added_text contains "new"')
    removed = compile_rule('removed_text contains "old"')
    context = _context()
    assert added.matches(context) is True
    assert removed.matches(context) is True
    assert added.matches(_context(added_text="")) is False


def test_boolean_precedence_and_parentheses():
    """``and`` binds tighter than ``or``; parentheses override it."""
    rule = compile_rule('title contains "a" or title contains "b" and namespace = 1')
    assert rule.matches(_context(title="a", namespace=0)) is True
    assert rule.matches(_context(title="b", namespace=1)) is True
    assert rule.matches(_context(title="b", namespace=0)) is False
    grouped = compile_rule('(title contains "a" or title contains "b") and namespace = 0')
    assert grouped.matches(_context(title="b", namespace=0)) is True
    assert grouped.matches(_context(title="b", namespace=1)) is False


def test_not_operator():
    """``not`` negates one unary expression."""
    rule = compile_rule('not title contains "spam"')
    assert rule.matches(_context(title="good")) is True
    assert rule.matches(_context(title="spam")) is False


def test_number_comparisons_and_in_list():
    """Numeric fields accept comparisons and an ``in`` tuple."""
    assert compile_rule("namespace = 0").matches(_context(namespace=0)) is True
    assert compile_rule("namespace != 0").matches(_context(namespace=4)) is True
    assert compile_rule("page_size_delta > 5").matches(_context(page_size_delta=10)) is True
    assert compile_rule("page_size_delta >= 10").matches(_context(page_size_delta=10)) is True
    assert compile_rule("user_edit_count <= 3").matches(_context(user_edit_count=3)) is True
    assert compile_rule("namespace in (0, 4, 10)").matches(_context(namespace=4)) is True
    assert compile_rule("namespace in (0, 4, 10)").matches(_context(namespace=1)) is False


def test_user_in_group_condition():
    """The author's group names are compared case-insensitively."""
    rule = compile_rule('user_in_group "SYSOP"')
    assert rule.matches(_context(user_groups=frozenset({"sysop"}))) is True
    assert rule.matches(_context(user_groups=frozenset({"user"}))) is False
    assert (
        compile_rule('user_in_group == "bot"').matches(_context(user_groups=frozenset({"bot"})))
        is True
    )


@pytest.mark.parametrize(
    "source",
    [
        "",
        "   ",
        "unknown_field contains 'x'",
        "title",
        "title contains",
        "title contains 42",
        "namespace contains 'x'",
        "namespace ~ 1",
        "title contains 'x' and",
        "(title contains 'x'",
        "title contains 'unterminated",
        "__import__('os').system('rm -rf /')",
        "system('rm -rf /')",
        "title matches '['",
        "title matches '(a)\\\\1'",
    ],
)
def test_invalid_rules_are_rejected(source: str) -> None:
    """Syntax errors, unknown fields and code-shaped input never parse."""
    with pytest.raises(AbuseRuleSyntaxError):
        compile_rule(source)


def test_rule_length_is_bounded():
    """A very long expression is rejected before tokenizing."""
    with pytest.raises(AbuseRuleSyntaxError):
        compile_rule("x" * (MAX_RULE_LENGTH + 1))


def test_excessive_nesting_is_rejected():
    """Deeply nested parentheses cannot exhaust the parser or evaluator stack."""
    with pytest.raises(AbuseRuleSyntaxError):
        compile_rule("(" * 70 + 'title contains "x"' + ")" * 70)
