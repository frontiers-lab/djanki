"""Syndication feeds for recent changes (RSS and Atom)."""

from __future__ import annotations

from django.contrib.auth.models import AnonymousUser
from django.contrib.syndication.views import Feed
from django.urls import reverse
from django.utils.feedgenerator import Atom1Feed, Rss201rev2Feed

from apps.core.namespaces import namespace_name
from apps.special.services.recent_changes import (
    REVISION_KIND,
    RecentChangeRow,
    RecentChangesFilters,
    merge_recent_changes,
)


class _RecentChangesFeedBase(Feed):
    """Shared item rendering for the RSS and Atom recent-changes feeds."""

    title = "Djanki recent changes"
    link = "/recent-changes/"
    description = "Newest page saves and logged actions across the wiki."

    def items(self):
        """Return the newest 50 merged revision and log rows."""
        result = merge_recent_changes(AnonymousUser(), RecentChangesFilters(), 50, 1)
        return result.rows

    def item_title(self, item: RecentChangeRow):
        """Return the page or target title for one feed item."""
        return item.title or f"Page {item.page_id or ''}".strip()

    def item_description(self, item: RecentChangeRow):
        """Return the edit summary or log action for one feed item."""
        if item.comment:
            return item.comment
        return item.log_action if item.kind != REVISION_KIND else ""

    def item_link(self, item: RecentChangeRow):
        """Link a revision to its permalink and a log row to its target page."""
        if item.kind == REVISION_KIND and item.revision_id is not None:
            return reverse("wiki-revision", kwargs={"lookup": item.revision_id})
        if item.title:
            name = namespace_name(item.namespace)
            title = item.title
            if name and not title.casefold().startswith(f"{name}:".casefold()):
                title = f"{name}:{title}"
            return reverse("wiki-page", kwargs={"title": title})
        return self.link

    def item_pubdate(self, item: RecentChangeRow):
        """Return the row timestamp."""
        return item.timestamp


class RecentChangesFeed(_RecentChangesFeedBase):
    """RSS 2.0 feed; ``?format=atom`` serves the same items as Atom."""

    feed_type = Rss201rev2Feed

    def __call__(self, request, *args, **kwargs):
        """Serve the Atom variant when ``format=atom`` is requested."""
        if request.GET.get("format") == "atom":
            return RecentChangesAtomFeed()(request, *args, **kwargs)
        return super().__call__(request, *args, **kwargs)


class RecentChangesAtomFeed(_RecentChangesFeedBase):
    """Atom 1.0 feed of the newest visible recent changes."""

    feed_type = Atom1Feed
