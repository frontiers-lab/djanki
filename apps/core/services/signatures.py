"""Save-time signature expansion (``~~~`` / ``~~~~`` / ``~~~~~``).

MediaWiki expands tildes when a revision is saved, so the stored text carries
the signature and timestamp rather than re-rendering them for every reader.
Expansion skips ``<nowiki>``, ``<pre>`` and fenced/inline code spans so examples
of the syntax itself survive.
"""

from __future__ import annotations

import re

from django.utils import timezone

_PROTECTED = re.compile(
    r"(<nowiki>.*?</nowiki>|<pre\b[^>]*>.*?</pre>|```.*?```|`[^`\n]*`)",
    re.IGNORECASE | re.DOTALL,
)
"""Spans whose tildes are literal text, not a signature request."""

_TILDES = re.compile(r"(?<!~)~{3,5}(?!~)")
"""Three, four or five tildes not part of a longer run."""


def _signature_text(author) -> str:
    """Return the author's custom signature or a default user/talk link pair."""
    username = author.get_username()
    try:
        from apps.user.models import UserPreferences

        row = UserPreferences.objects.filter(user=author).only("signature").first()
    except Exception:  # noqa: BLE001 - a missing preference row must not block edits
        row = None
    custom = (row.signature or "").strip() if row is not None else ""
    if custom:
        return custom
    return f"[[User:{username}|{username}]] ([[User talk:{username}|talk]])"


def expand_signatures(text: str, author) -> str:
    """Expand signature tildes in ``text`` for an authenticated ``author``.

    ``~~~`` becomes the signature, ``~~~~`` the signature plus a timestamp and
    ``~~~~~`` the timestamp alone. Anonymous or missing authors and text
    without tildes are returned unchanged.
    """
    if not text or "~" not in text:
        return text
    if author is None or not getattr(author, "is_authenticated", False):
        return text
    signature = _signature_text(author)
    stamp = timezone.now().strftime("%H:%M, %d %B %Y (UTC)")

    def replace(match: re.Match[str]) -> str:
        """Map one tilde run to its expansion."""
        run = match.group(0)
        if len(run) == 3:
            return signature
        if len(run) == 5:
            return stamp
        return f"{signature} {stamp}"

    parts = _PROTECTED.split(text)
    return "".join(
        part if index % 2 else _TILDES.sub(replace, part) for index, part in enumerate(parts)
    )
