"""Syndication feeds for recent changes (RSS and Atom) and private watchlists."""

from __future__ import annotations

from datetime import timedelta

from django.contrib.auth.models import AnonymousUser
from django.contrib.syndication.views import Feed
from django.http import Http404
from django.urls import reverse
from django.utils import timezone
from django.utils.feedgenerator import Atom1Feed, Rss201rev2Feed

from apps.core.models.revision import Revision
from apps.core.namespaces import namespace_name
from apps.core.selectors import active_primary_bindings_prefetch
from apps.special.services.recent_changes import (
    REVISION_KIND,
    RecentChangeRow,
    RecentChangesFilters,
    merge_recent_changes,
)
from apps.user.services.preferences import watchlist_defaults
from apps.user.services.watchlist import watchlist_feed_user, watchlist_pages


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


class WatchlistFeed(Feed):
    """RSS feed of one account's watched-page changes, authenticated by token.

    The token is a bearer secret carried in the URL path so a feed reader can
    poll it without a session. Both the owner's read visibility and their stored
    watchlist display preferences are applied, so the feed never shows a page the
    owner could not open in the browser.
    """

    title = "Djanki watchlist"
    link = "/watchlist/"
    description = "Recent changes to the pages on a private watchlist."

    def get_object(self, request, token: str):
        """Resolve ``token`` to its active owner, or raise ``Http404``."""
        user = watchlist_feed_user(token)
        if user is None:
            raise Http404
        return user

    def items(self, obj):
        """Return the newest visible revisions on the owner's watched pages."""
        preferences = watchlist_defaults(obj)
        queryset = Revision.objects.filter(
            page_id__in=watchlist_pages(obj).values("pk"),
            deleted=False,
            suppressed=False,
            created_at__gte=timezone.now() - timedelta(days=preferences["days"]),
        )
        if preferences["hide_minor"]:
            queryset = queryset.filter(minor=False)
        if preferences["hide_bots"]:
            queryset = queryset.filter(bot=False)
        limit = max(1, min(int(preferences["limit"]), 50))
        return (
            queryset.select_related("page", "author")
            .prefetch_related(active_primary_bindings_prefetch("page__title_bindings"))
            .order_by("-created_at", "-pk")[:limit]
        )

    def item_title(self, item: Revision):
        """Return the page title for one watched revision."""
        return item.page.primary_title or f"Page {item.page_id}"

    def item_description(self, item: Revision):
        """Return the edit summary, or an empty string when there is none."""
        return item.comment

    def item_link(self, item: Revision):
        """Link the item to its revision permalink."""
        return reverse("wiki-revision", kwargs={"lookup": item.pk})

    def item_pubdate(self, item: Revision):
        """Return the revision timestamp."""
        return item.created_at

    def item_author_name(self, item: Revision):
        """Return the editor's displayed name or IP address."""
        return item.author_name or item.author_ip or ""
