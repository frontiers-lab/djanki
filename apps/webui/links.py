"""URL helpers for browser actions that must not collide with page titles."""

from django.urls import reverse


def wiki_action_url(action: str, title: str) -> str:
    """Return the action-prefixed URL (``/edit/{title}``, ``/history/...``)."""
    return reverse(f"wiki-{action}", kwargs={"title": title})


def wiki_edit_url(title: str) -> str:
    """Return the edit URL for a title."""
    return wiki_action_url("edit", title)


def wiki_history_url(title: str) -> str:
    """Return the history URL for a title."""
    return wiki_action_url("history", title)


def wiki_move_url(title: str) -> str:
    """Return the move/rename URL for a title."""
    return wiki_action_url("move", title)


def wiki_properties_url(title: str) -> str:
    """Return the property-editor URL for a title."""
    return wiki_action_url("properties", title)


def wiki_watch_url(title: str) -> str:
    """Return the watch-toggle URL for a title."""
    return wiki_action_url("watch", title)


def wiki_templatedata_url(title: str) -> str:
    """Return the TemplateData editor URL for a template title."""
    return wiki_action_url("templatedata", title)
