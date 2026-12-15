"""Browser views for the notification centre and the thanks action."""

from __future__ import annotations

from django.contrib import messages
from django.core.paginator import Paginator
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseNotAllowed,
    HttpResponseRedirect,
)
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext

from apps.core.exceptions import DomainError, RevisionNotFound
from apps.core.models.revision import Revision
from apps.core.namespaces import namespace_name
from apps.echo.models import Notification
from apps.echo.services.notifications import (
    mark_all_read,
    mark_read,
    notifications_for,
    unread_notification_count,
)
from apps.echo.services.thanks import give_thanks


def _login_redirect(request: HttpRequest) -> HttpResponse:
    """Send an anonymous reader to sign-in with a safe return target."""
    target = reverse("wiki-login")
    return HttpResponseRedirect(f"{target}?next={request.get_full_path()}")


def _page_url(notification: Notification) -> str | None:
    """Return the canonical URL of a notification's target page, if any."""
    page = notification.target_page
    if page is None:
        return None
    title = page.primary_title or notification.target_page_title
    if not title:
        return None
    name = namespace_name(page.namespace)
    full_title = f"{name}:{title}" if name else title
    return reverse("wiki-page", kwargs={"title": full_title})


def _notification_url(notification: Notification) -> str | None:
    """Return the permalink of a notification's target revision, if any."""
    if notification.target_revision_id is None:
        return None
    return reverse(
        "wiki-revision",
        kwargs={"lookup": notification.target_revision_id},
    )


def _notification_rows(notifications) -> list[dict[str, object]]:
    """Render notification objects into template dictionaries."""
    return [
        {
            "notification": notification,
            "page_url": _page_url(notification),
            "revision_url": _notification_url(notification),
            "is_unread": notification.is_unread,
        }
        for notification in notifications
    ]


def notifications_view(request: HttpRequest) -> HttpResponse:
    """List the signed-in reader's notifications with read-state actions.

    ``?unread=1`` limits the list to unread rows. POST actions are ``mark_read``
    with a ``notification_id`` and ``mark_all_read``; both are scoped to the
    signed-in recipient, so a guessed id cannot change another account's rows.
    """
    if not request.user.is_authenticated:
        return _login_redirect(request)
    if request.method not in ("GET", "POST"):
        return HttpResponseNotAllowed(["GET", "POST"])

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "mark_read":
            raw_id = (request.POST.get("notification_id") or "").strip()
            if raw_id.isdigit():
                mark_read(request.user, int(raw_id))
        elif action == "open":
            raw_id = (request.POST.get("notification_id") or "").strip()
            if raw_id.isdigit():
                notification = (
                    Notification.objects.filter(pk=int(raw_id), recipient=request.user)
                    .select_related("target_page")
                    .first()
                )
                if notification is not None:
                    mark_read(request.user, notification.pk)
                    target = _notification_url(notification) or _page_url(notification)
                    if target:
                        return HttpResponseRedirect(target)
            return redirect(reverse("wiki-notifications"))
        elif action == "mark_all_read":
            mark_all_read(request.user)
        else:
            return HttpResponseRedirect(reverse("wiki-notifications"))
        return redirect(reverse("wiki-notifications"))

    unread_only = (request.GET.get("unread") or "").strip().lower() in {"1", "true", "yes"}
    from apps.echo.models import NotificationType

    type_filter = (request.GET.get("type") or "").strip()
    if type_filter not in NotificationType.values:
        type_filter = ""
    rows = _notification_rows(
        notifications_for(request.user, unread_only=unread_only, notification_type=type_filter)
    )
    page_obj = Paginator(rows, 50).get_page(request.GET.get("page"))
    params = request.GET.copy()
    params.pop("page", None)
    return render(
        request,
        "echo/notifications.html",
        {
            "rows": page_obj,
            "page_obj": page_obj,
            "unread_only": unread_only,
            "type_filter": type_filter,
            "notification_types": [
                {"value": value, "label": label} for value, label in NotificationType.choices
            ],
            "unread_count": unread_notification_count(request.user),
            "query_prefix": f"{params.urlencode()}&" if params else "",
        },
    )


def thank_revision_view(request: HttpRequest, revision_id: int) -> HttpResponse:
    """Record a thanks for one revision from the browser.

    Only POST changes state. The service enforces authentication, read access,
    self-thanks and the per-actor uniqueness rule; failures are flashed and leave
    the revision untouched.
    """
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    if not request.user.is_authenticated:
        return _login_redirect(request)

    default_target = reverse("wiki-revision", kwargs={"lookup": revision_id})
    try:
        revision = Revision.objects.select_related("page", "author").get(pk=revision_id)
    except Revision.DoesNotExist as exc:
        raise Http404 from exc
    default_target = reverse("wiki-revision", kwargs={"lookup": revision.pk})
    try:
        thanks = give_thanks(revision_id=revision.pk, actor=request.user)
    except RevisionNotFound as exc:
        raise Http404 from exc
    except DomainError as exc:
        messages.error(request, str(exc.message))
    else:
        author = thanks.revision.author
        name = author.get_username() if author is not None else ""
        messages.success(request, gettext("You thanked %(user)s.") % {"user": name})

    target = request.POST.get("next") or default_target
    if not url_has_allowed_host_and_scheme(
        target,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        target = default_target
    return HttpResponseRedirect(target)
