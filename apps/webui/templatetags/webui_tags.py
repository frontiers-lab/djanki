"""Template filters and tags used by the server-rendered wiki pages."""

from __future__ import annotations

from django import template
from django.urls import reverse
from django.utils.html import format_html

register = template.Library()

DIRECTIONAL_ICONS = frozenset(
    {"arrow-left", "arrow-right", "external-link", "list", "log-out", "random", "undo"}
)
"""Icons whose meaning depends on the reading direction.

Right-to-left CSS mirrors this class, so a "next" arrow still points forward and
an exit arrow still points out of the page. Non-directional symbols (search,
user, close, the theme icons) keep their orientation.
"""


@register.simple_tag
def icon(name: str, css_class: str = "") -> str:
    """Render one sprite icon as an inline SVG.

    Symbols live in ``webui/_icons.html``; the markup is a single ``<use>``
    reference so an icon costs one small element per use. Icons are decorative
    by default — the surrounding link or button supplies the accessible name.
    Directional icons also carry ``icon--directional`` so ``djanki.css`` can
    mirror them under ``dir="rtl"`` without changing the symbol itself.
    """
    classes = "icon icon--directional" if name in DIRECTIONAL_ICONS else "icon"
    if css_class:
        classes = f"{classes} {css_class}"
    return format_html(
        '<svg class="{}" aria-hidden="true" focusable="false"><use href="#i-{}"></use></svg>',
        classes,
        name,
    )


@register.simple_tag
def user_contributions_url(username: str) -> str:
    """Return the contributions URL for a username or IP address."""
    return reverse("wiki-contributions", kwargs={"username": username})


@register.simple_tag
def user_page_url(username: str) -> str:
    """Return the canonical ``User:`` page URL for a username."""
    return reverse("wiki-page", kwargs={"title": f"User:{username}"})


@register.simple_tag
def user_talk_url(username: str) -> str:
    """Return the canonical ``User talk:`` page URL for a username."""
    return reverse("wiki-page", kwargs={"title": f"User_talk:{username}"})


@register.simple_tag
def user_email_url(username: str) -> str:
    """Return the wiki-mediated email form URL for a username."""
    return reverse("wiki-email-user", kwargs={"username": username})


@register.simple_tag
def block_target(block, user) -> str:
    """Return a block's target, redacting a hidden username when required."""
    return block.display_target_for(user)


@register.simple_tag
def block_unblock_url(block) -> str:
    """Return the block-ID unblock URL so hidden usernames never enter the link."""
    return f"{reverse('wiki-special-unblock')}?id={block.pk}"


@register.filter
def signed_bytes(value) -> str:
    """Format a byte delta with a leading sign for recent-changes rows."""
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = 0
    return f"+{number}" if number >= 0 else str(number)


@register.filter
def diff_rows(unified: str) -> list[dict[str, str]]:
    """Split a unified diff into rows the template can style by kind.

    The first two lines of a unified diff are the file headers (``---``/``+++``);
    every later line is classified by its first character so additions, removals
    and context are distinguishable without parsing the diff twice in the template.
    """
    rows: list[dict[str, str]] = []
    for index, line in enumerate((unified or "").splitlines()):
        if index < 2 and line.startswith(("---", "+++")):
            kind = "meta"
        elif line.startswith("@@"):
            kind = "hunk"
        elif line.startswith("+"):
            kind = "add"
        elif line.startswith("-"):
            kind = "del"
        else:
            kind = "context"
        # The leading sign stays in the text so that copying a diff reproduces
        # it exactly as it was produced.
        rows.append({"kind": kind, "text": line})
    return rows
