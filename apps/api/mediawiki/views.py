"""Thin MediaWiki action API compatibility views."""

import ipaddress

from django.db import transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.api.mediawiki.errors import MediaWikiError
from apps.api.mediawiki.serializers import MediaWikiActionSerializer
from apps.core.constants import ContentModel
from apps.core.models.page import Page
from apps.core.models.revision import Revision
from apps.core.models.tag import ChangeTag
from apps.core.models.title_binding import TitleBinding
from apps.core.namespaces import CATEGORY, MODULE, NAMESPACE_NAMES, namespace_name
from apps.core.permissions import (
    MW_RIGHTS,
    can,
    can_review_suppressed,
    can_view_deleted,
    can_view_hidden_users,
    require,
)
from apps.core.selectors import (
    public_tag_usage_count,
    revision_tags_prefetch,
    title_binding_history,
    visible_pages,
)
from apps.core.titles import normalize_title
from apps.core.services.moves import move_page
from apps.core.exceptions import PageNotFound, RevisionNotFound
from apps.core.services.interwiki import interwiki_render_map
from apps.core.services.pages import create_page, delete_page, edit_page, restore_page
from apps.core.services.parser import (
    parse_wikitext,
    render_markdown_text,
    render_wikitext,
)
from apps.core.services.patrol import patrol_revision
from apps.core.services.protection import protect_page
from apps.core.services.rollback import rollback_page
from apps.file.services.files import upload_file
from apps.file.services.page_images import representative_image
from apps.property.constants import is_system_hidden_category
from apps.core.services.revisions import get_revision_state
from apps.core.services.tags import (
    apply_revision_tags,
    parse_tag_names,
    remove_revision_tags,
    revision_tag_names,
)
from apps.core.services.titles import resolve_title
from apps.echo.services.thanks import give_thanks
from apps.search.services.index import (
    search_documents,
    search_opensearch,
    search_snippet,
)
from apps.special.models import OperationLog
from apps.special.services.operations import DELETE_EVENTS
from apps.special.services.operations import LOG_TYPE_EVENTS as RECENT_LOG_TYPE_EVENTS
from apps.special.services.recent_changes import (
    REVISION_KIND,
    RecentChangeRow,
    RecentChangesFilters,
    log_rows,
    revision_rows,
)
from apps.template.services.transclusion import expand_templates
from common.hooks import apply_filters
from common.zh_variant import convert_html, convert_markup, variant_for_request
from apps.user.models import Block, WikiUser
from apps.user.services.blocks import (
    block_ip,
    block_user,
    unblock_block,
    unblock_ip,
    unblock_user,
)
from apps.user.services.preferences import get_preferences, update_preferences
from apps.user.services.rights import change_user_groups
from apps.user.services.watchlist import (
    unwatch_page,
    watch_expiry_for,
    watch_page,
    watchlist_pages,
)

NAMESPACE_IDS_BY_NAME = {
    name.casefold(): namespace_id for namespace_id, name in NAMESPACE_NAMES.items() if name
}

LOG_TYPE_EVENTS = {
    "delete": {"page.deleted", "page.restored", "file.deleted", "file.restored"},
    "move": {"page.moved", "file.moved"},
    "protect": {"page.protected"},
    "create": {"page.created"},
    "upload": {"file.uploaded"},
    "block": {"user.blocked", "user.unblocked"},
}
"""MediaWiki log types mapped to the operation-log events they contain."""

LOG_EVENT_MAP = {
    "page.deleted": ("delete", "delete"),
    "page.restored": ("delete", "restore"),
    "file.deleted": ("delete", "delete"),
    "file.restored": ("delete", "restore"),
    "page.moved": ("move", "move"),
    "file.moved": ("move", "move"),
    "page.protected": ("protect", "protect"),
    "page.created": ("create", "create"),
    "file.uploaded": ("upload", "upload"),
    "user.blocked": ("block", "block"),
    "user.unblocked": ("block", "unblock"),
}
"""Operation-log events mapped to ``(log type, action)``."""


def _split_title(raw_title: str, default_namespace: int) -> tuple[str, int]:
    """Separate a registered namespace prefix from a MediaWiki-style title."""
    prefix, separator, title = raw_title.partition(":")
    normalized_prefix = prefix.replace("_", " ").casefold()
    if separator and normalized_prefix in NAMESPACE_IDS_BY_NAME:
        return title, NAMESPACE_IDS_BY_NAME[normalized_prefix]
    return raw_title, default_namespace


def _full_title(display_title: str | None, namespace: int) -> str:
    """Return a display title with its registered namespace prefix."""
    if display_title is None:
        raise serializers.ValidationError("The page has no active primary title.")
    prefix = namespace_name(namespace)
    return f"{prefix}:{display_title}" if prefix else display_title


class MediaWikiActionView(APIView):
    """Expose the supported query, parse, edit, move, delete, undelete, protect and upload actions."""

    serializer_class = MediaWikiActionSerializer

    def get(self, request):
        """Handle read-only query actions over GET."""
        return self._dispatch(request, request.query_params, is_get=True)

    def post(self, request):
        """Handle action requests submitted over POST."""
        return self._dispatch(request, request.data, is_get=False)

    def finalize_response(self, request, response, *args, **kwargs):
        """Echo the ``requestid`` and ``curtimestamp`` global parameters."""
        response = super().finalize_response(request, response, *args, **kwargs)
        values = getattr(request, "mediawiki_values", None)
        if isinstance(values, dict) and isinstance(response.data, dict):
            requestid = values.get("requestid")
            if isinstance(requestid, str) and requestid:
                response.data.setdefault("requestid", requestid)
            if values.get("curtimestamp") and "error" not in response.data:
                response.data.setdefault(
                    "curtimestamp",
                    timezone.now().strftime("%Y-%m-%dT%H:%M:%SZ"),
                )
        return response

    def _dispatch(self, request, data, *, is_get: bool) -> Response:
        """Validate an action and route it to the corresponding core service."""
        serializer = MediaWikiActionSerializer(data=data)
        serializer.is_valid(raise_exception=True)
        values = serializer.validated_data
        setattr(request, "mediawiki_values", values)
        self._enforce_assertions(request, values)
        action = values["action"]
        if is_get and action not in ("query", "parse", "opensearch"):
            raise serializers.ValidationError("Write actions require POST.")
        if action == "opensearch" and not is_get:
            raise serializers.ValidationError("action=opensearch requires GET.")
        if action == "query":
            if values.get("list_set"):
                return self._list_query(request, values)
            if values.get("meta_set"):
                return self._meta_query(request, values)
            return self._query(request, values)
        if action == "parse":
            return self._parse(request, values)
        if action == "opensearch":
            return self._opensearch(request, values)
        if action == "edit":
            return self._edit(request, values)
        if action == "delete":
            return self._delete(request, values)
        if action == "undelete":
            return self._undelete(request, values)
        if action == "protect":
            return self._protect(request, values)
        if action == "upload":
            return self._upload(request, values)
        if action == "watch":
            return self._watch(request, values)
        if action == "options":
            return self._options(request, values)
        if action == "userrights":
            return self._user_rights(request, values)
        if action == "block":
            return self._block(request, values)
        if action == "unblock":
            return self._unblock(request, values)
        if action == "patrol":
            return self._patrol(request, values)
        if action == "maniptags":
            return self._maniptags(request, values)
        if action == "rollback":
            return self._rollback(request, values)
        if action == "thank":
            return self._thank(request, values)
        return self._move(request, values)

    def _enforce_assertions(self, request, values: dict) -> None:
        """Enforce the MediaWiki ``assert`` and ``assertuser`` global parameters.

        ``assertuser`` implies ``assert=user`` when no ``assert`` was supplied.
        The bot assertion checks Djanki's ``user.bot`` right, which is the
        MediaWiki-compatible bot group grant.

        Raises:
            MediaWikiError: With ``assertuserfailed``, ``assertbotfailed``,
                ``assertanonfailed`` or ``assertnameduserfailed`` when the
                authenticated request user does not satisfy the assertion.
        """
        assertion = values.get("assertion")
        assertuser = values.get("assertuser")
        if assertion is None and assertuser:
            assertion = "user"
        user = request.user
        authenticated = bool(getattr(user, "is_authenticated", False))
        if assertion == "anon":
            if authenticated:
                raise MediaWikiError(
                    "assertanonfailed",
                    "Assertion that the user is anonymous failed.",
                )
            return
        if assertion in {"user", "bot"} and not authenticated:
            raise MediaWikiError(
                "assertuserfailed",
                "Assertion that the user is logged in failed.",
            )
        if assertion == "bot" and not user.has_perm("user.bot"):
            raise MediaWikiError(
                "assertbotfailed",
                "Assertion that the user has the bot right failed.",
            )
        if assertuser and (
            not authenticated or user.get_username().casefold() != assertuser.strip().casefold()
        ):
            raise MediaWikiError(
                "assertnameduserfailed",
                f'Assertion that the user is "{assertuser}" failed.',
                details={"assertuser": assertuser},
            )

    def _query(self, request, values: dict) -> Response:
        """Return page metadata and, when requested, revision history."""
        title, namespace = _split_title(values["title"], values["namespace"])
        props = values.get("prop_set", set())
        file_namespace = NAMESPACE_IDS_BY_NAME.get("file", 6)
        if namespace == file_namespace and ("imageinfo" in props or "fileusage" in props):
            return self._file_query(request, title, file_namespace, props, values)
        try:
            resolution = resolve_title(title, namespace)
        except PageNotFound:
            if namespace == file_namespace:
                normalized = normalize_title(title, file_namespace)
                return Response(
                    {
                        "query": {
                            "pages": {
                                "-1": {
                                    "ns": file_namespace,
                                    "title": _full_title(normalized.display, file_namespace),
                                    "missing": "",
                                }
                            }
                        }
                    }
                )
            raise
        page = resolution.page
        require(request.user, "read", page)
        revision = page.current_revision
        if revision is None:
            raise serializers.ValidationError("The page has no current revision.")
        slots = get_revision_state(revision)
        main_content = slots["main"]
        page_payload: dict = {
            "pageid": page.pk,
            "ns": page.namespace,
            "title": _full_title(page.primary_title, page.namespace),
            "lastrevid": revision.pk,
            "length": main_content.size,
        }
        props = values.get("prop_set", set())
        if "revisions" in props:
            page_payload["revisions"] = self._revisions(request, page, values)
        if "categories" in props:
            page_payload["categories"] = self._category_rows(
                slots["properties"].as_json(),
                include_tracking=self._show_hidden_categories(request, values),
            )
        if "links" in props:
            page_payload["links"] = self._link_rows(main_content.text)
        if "images" in props:
            page_payload["images"] = self._image_rows(main_content.text)
        if "pageimages" in props:
            page_payload.update(self._page_image_payload(request, page, values))
        if "info" in props:
            inprops = values.get("inprop_set", set())
            if "url" in inprops:
                full_title = _full_title(page.primary_title, page.namespace)
                page_payload["fullurl"] = reverse("wiki-page", kwargs={"title": full_title})
                page_payload["editurl"] = (
                    f"{reverse('wiki-page', kwargs={'title': full_title})}?action=edit"
                )
            if "protection" in inprops:
                page_payload["protection"] = self._protection_rows(page)
        return Response({"query": {"pages": {str(page.pk): page_payload}}})

    def _protection_rows(self, page) -> list[dict]:
        """Return active protection rows in the MediaWiki info shape."""
        return [
            {
                "type": protection.action,
                "level": protection.level,
                "expiry": (
                    protection.expires_at.isoformat()
                    if protection.expires_at is not None
                    else "infinite"
                ),
            }
            for protection in page.protections.order_by("action")
            if protection.is_active
        ]

    def _file_query(
        self,
        request,
        title: str,
        file_namespace: int,
        props: set[str],
        values: dict,
    ) -> Response:
        """Return file facts merged with page props for a File-namespace title."""
        from apps.file.models import File
        from apps.file.services.names import resolve_file_names

        require(request.user, "read")
        normalized = normalize_title(title, file_namespace)
        full_title = _full_title(normalized.display, file_namespace)
        file_record = resolve_file_names([title]).get(normalized.key)
        if file_record is None:
            file_record = File.objects.filter(
                namespace=file_namespace,
                title=normalized.display,
                is_deleted=False,
            ).first()
        try:
            page = resolve_title(full_title, file_namespace).page
        except PageNotFound:
            page = None
        if page is not None and not can(request.user, "read", page):
            page = None

        payload: dict = {"ns": file_namespace, "title": full_title}
        if "imageinfo" in props:
            if file_record is None:
                payload["missing"] = ""
            else:
                payload["imagerepository"] = "local"
                payload["imageinfo"] = [
                    {
                        "url": reverse(
                            "api-file-download",
                            kwargs={"file_id": file_record.pk},
                        ),
                        "size": file_record.size,
                        "sha1": file_record.sha1,
                        "mime": file_record.mime_type,
                        "timestamp": file_record.created_at.isoformat(),
                        "user": (
                            file_record.uploaded_by.username if file_record.uploaded_by else ""
                        ),
                    }
                ]
        if "fileusage" in props:
            usage_key = (
                normalize_title(file_record.title, file_namespace).key
                if file_record is not None
                else normalized.key
            )
            payload["fileusage"] = self._file_usage_rows(request, usage_key)
        if "categories" in props:
            if page is None or page.current_revision is None:
                payload["missing"] = ""
            else:
                payload["categories"] = self._category_rows(
                    get_revision_state(page.current_revision)["properties"].as_json(),
                    include_tracking=self._show_hidden_categories(request, values),
                )
        if "revisions" in props and page is not None:
            payload["revisions"] = self._revisions(request, page, values)
        if "info" in props and page is not None:
            inprops = values.get("inprop_set", set())
            if "url" in inprops:
                page_title = _full_title(page.primary_title, page.namespace)
                payload["fullurl"] = reverse("wiki-page", kwargs={"title": page_title})
                payload["editurl"] = (
                    f"{reverse('wiki-page', kwargs={'title': page_title})}?action=edit"
                )
            if "protection" in inprops:
                payload["protection"] = self._protection_rows(page)
        key = str(file_record.pk) if file_record is not None else "-1"
        return Response({"query": {"pages": {key: payload}}})

    def _file_usage_rows(self, request, normalized_title: str) -> list[dict]:
        """Return visible pages whose current revision uses the file."""
        from apps.file.models import FileUsageBinding

        file_namespace = NAMESPACE_IDS_BY_NAME.get("file", 6)
        queryset = FileUsageBinding.objects.filter(
            namespace=file_namespace,
            normalized_title=normalized_title,
            released_at__isnull=True,
        ).select_related("page")
        if not can_view_deleted(request.user):
            queryset = queryset.filter(page__is_deleted=False, page__is_suppressed=False)
        if not can_review_suppressed(request.user):
            queryset = queryset.filter(
                Q(page__current_revision__isnull=True) | Q(page__current_revision__suppressed=False)
            )
        rows: list[dict] = []
        for binding in queryset.order_by("page_id"):
            page = binding.page
            rows.append(
                {
                    "pageid": page.pk,
                    "ns": page.namespace,
                    "title": (
                        _full_title(page.primary_title, page.namespace)
                        if page.primary_title
                        else f"Page {page.pk}"
                    ),
                }
            )
        return rows

    def _watch(self, request, values: dict) -> Response:
        """Add or remove a page from the caller's watchlist."""
        if not request.user.is_authenticated:
            raise serializers.ValidationError("Sign in to manage your watchlist.")
        title, namespace = _split_title(values["title"], values["namespace"])
        resolution = resolve_title(title, namespace)
        page = resolution.page
        require(request.user, "read", page)
        if values["unwatch"]:
            unwatch_page(user=request.user, page=page)
            watched = False
            expiry = None
        else:
            watch_page(
                user=request.user,
                page=page,
                expires_at=values.get("expiry_at"),
            )
            watched = True
            expiry = values.get("expiry_at")
        return Response(
            {
                "watch": {
                    "title": _full_title(page.primary_title, page.namespace),
                    "watched": watched,
                    "expiry": expiry.isoformat() if expiry is not None else "infinite",
                }
            }
        )

    def _all_users(
        self,
        limit: int,
        start: str,
        token: str,
        *,
        group: str = "",
        prefix: str = "",
        props: str = "",
    ) -> tuple[list[dict], str | None]:
        """Return active users ordered by username, optionally filtered."""
        queryset = WikiUser.objects.filter(is_active=True, is_deleted=False).prefetch_related(
            "groups"
        )
        if start:
            queryset = queryset.filter(username__gte=start)
        if token:
            queryset = queryset.filter(username__gt=token)
        if group:
            queryset = queryset.filter(groups__name=group)
        if prefix:
            queryset = queryset.filter(username__istartswith=prefix)
        requested = {item.strip() for item in props.replace(",", "|").split("|") if item.strip()}
        users = list(queryset.distinct().order_by("username")[: limit + 1])
        has_more = len(users) > limit
        rows: list[dict] = []
        for user in users[:limit]:
            row: dict = {"userid": user.pk, "name": user.username}
            if "groups" in requested:
                row["groups"] = list(user.groups.values_list("name", flat=True))
            if "editcount" in requested:
                row["editcount"] = Revision.objects.filter(author=user, deleted=False).count()
            if "registration" in requested:
                row["registration"] = user.date_joined.isoformat()
            rows.append(row)
        next_token = users[limit - 1].username if has_more and limit else None
        return rows, next_token

    def _all_categories(
        self, request, limit: int, start: str, token: str
    ) -> tuple[list[dict[str, object]], str | None]:
        """Return visible active category titles, ordered by normalized title."""
        from apps.core.namespaces import CATEGORY
        from apps.property.models import CategoryBinding

        queryset = CategoryBinding.objects.filter(
            released_at__isnull=True,
            namespace=CATEGORY,
            page__is_deleted=False,
        )
        if not can_view_deleted(request.user):
            queryset = queryset.filter(page__is_suppressed=False)
        if not can_review_suppressed(request.user):
            queryset = queryset.filter(
                Q(page__current_revision__isnull=True) | Q(page__current_revision__suppressed=False)
            )
        if start:
            queryset = queryset.filter(normalized_title__gte=start)
        if token:
            queryset = queryset.filter(normalized_title__gt=token)
        bindings = list(
            queryset.values("normalized_title", "display_title")
            .distinct()
            .order_by("normalized_title")[: limit + 1]
        )
        has_more = len(bindings) > limit
        rows: list[dict[str, object]] = [
            {"*": binding["display_title"]} for binding in bindings[:limit]
        ]
        next_value = bindings[limit - 1]["normalized_title"] if has_more and limit else None
        next_token = next_value if isinstance(next_value, str) else None
        return rows, next_token

    def _watchlist(self, request, limit: int) -> list[dict]:
        """Return the caller's watched pages in the MediaWiki shape."""
        if not request.user.is_authenticated:
            raise serializers.ValidationError("Sign in to view your watchlist.")
        pages = list(watchlist_pages(request.user)[:limit])
        expiries = watch_expiry_for(user=request.user, page_ids=[page.pk for page in pages])
        rows = []
        for page in pages:
            expires_at = expiries.get(page.pk)
            rows.append(
                {
                    "pageid": page.pk,
                    "ns": page.namespace,
                    "title": (
                        _full_title(page.primary_title, page.namespace)
                        if page.primary_title
                        else f"Page {page.pk}"
                    ),
                    "revid": page.current_revision_id,
                    "expiry": expires_at.isoformat() if expires_at is not None else "infinite",
                }
            )
        return rows

    def _image_rows(self, text: str) -> list[dict]:
        """Return unique file links as File-namespace titles."""
        file_namespace = NAMESPACE_IDS_BY_NAME.get("file", 6)
        rows: list[dict] = []
        seen: set[str] = set()
        for target in parse_wikitext(text).images:
            title = _full_title(target, file_namespace)
            if title in seen:
                continue
            seen.add(title)
            rows.append({"ns": file_namespace, "title": title})
        return rows

    def _page_image_payload(self, request, page, values: dict) -> dict:
        """Return ``prop=pageimages`` fields for ``page`` in the MediaWiki shape.

        ``pageimage`` is always the representative file title. ``original`` and
        ``thumbnail`` are added only when requested through ``piprop`` (the
        default is ``thumbnail|original``). Djanki has no server-side scaling, so
        both URLs point at the original inline media endpoint and carry no
        ``width``/``height`` because file records store no pixel dimensions.
        """
        image = representative_image(page, request.user)
        if image is None:
            return {}
        payload: dict = {"pageimage": image.title}
        source = request.build_absolute_uri(image.url)
        piprops = values.get("piprop_set", set())
        if "original" in piprops:
            payload["original"] = {"source": source}
        if "thumbnail" in piprops:
            payload["thumbnail"] = {"source": source}
        return payload

    def _show_hidden_categories(self, request, values: dict) -> bool:
        """Return whether tracking categories should appear in ``prop=categories``.

        Ordinary readers do not see server-managed tracking categories. Privileged
        callers (suppression reviewers) and callers that explicitly request hidden
        categories with ``clshow=hidden`` receive them with a ``hidden`` marker.
        """
        if can_review_suppressed(request.user):
            return True
        clshow = str(values.get("clshow", "") or "")
        tokens = {token.strip() for token in clshow.replace("|", ",").split(",")}
        return "hidden" in tokens

    def _category_rows(self, properties: object, *, include_tracking: bool = False) -> list[dict]:
        """Return the page's property categories as MediaWiki category links.

        Rows include the effective ``sortkey``: the entry's explicit key, else
        ``default_sort_key``, else the page's primary title. Server-managed tracking
        categories are appended, marked hidden, only when ``include_tracking`` is set.
        """
        if not isinstance(properties, dict):
            return []
        raw_categories = properties.get("categories")
        if not isinstance(raw_categories, list):
            return []
        titles = properties.get("titles")
        titles = titles if isinstance(titles, dict) else {}
        primary = titles.get("primary")
        primary_title = primary.strip() if isinstance(primary, str) else ""
        default_key = properties.get("default_sort_key", "")
        default_sort_key = default_key if isinstance(default_key, str) else ""
        default_namespace = NAMESPACE_IDS_BY_NAME.get("category", 14)
        rows: list[dict] = []
        for raw in raw_categories:
            if isinstance(raw, str):
                raw_title, explicit_key = raw, ""
            elif isinstance(raw, dict):
                candidate = raw.get("title")
                if not isinstance(candidate, str):
                    continue
                raw_title = candidate
                explicit_key = raw.get("sort_key", "")
                if not isinstance(explicit_key, str):
                    explicit_key = ""
            else:
                continue
            if not raw_title.strip():
                continue
            target, namespace = _split_title(raw_title.strip(), default_namespace)
            rows.append(
                {
                    "ns": namespace,
                    "title": _full_title(target, namespace),
                    "sortkey": explicit_key or default_sort_key or primary_title,
                }
            )
        system_hidden = {
            row["title"]
            for row in rows
            if is_system_hidden_category(normalize_title(row["title"], CATEGORY).key)
        }
        if not include_tracking:
            rows = [row for row in rows if row["title"] not in system_hidden]
        else:
            for row in rows:
                if row["title"] in system_hidden:
                    row["hidden"] = ""
        if include_tracking:
            existing = {row["title"] for row in rows}
            raw_tracking = properties.get("tracking_categories")
            if isinstance(raw_tracking, list):
                for raw_title in raw_tracking:
                    if not isinstance(raw_title, str) or not raw_title.strip():
                        continue
                    target, namespace = _split_title(raw_title.strip(), default_namespace)
                    full_title = _full_title(target, namespace)
                    if full_title in existing:
                        continue
                    existing.add(full_title)
                    rows.append(
                        {
                            "ns": namespace,
                            "title": full_title,
                            "sortkey": default_sort_key or primary_title,
                            "hidden": "",
                        }
                    )
        return rows

    def _link_rows(self, text: str) -> list[dict]:
        """Return unique internal link targets with fragments removed."""
        rows: list[dict] = []
        seen: set[tuple[int, str]] = set()
        for raw in parse_wikitext(text).link_targets:
            target, namespace = _split_title(raw.split("#", 1)[0].strip(), 0)
            if not target:
                continue
            title = _full_title(target, namespace)
            key = (namespace, title)
            if key in seen:
                continue
            seen.add(key)
            rows.append({"ns": namespace, "title": title})
        return rows

    def _parse(self, request, values: dict) -> Response:
        """Render a page's current revision to HTML through the parser boundary."""
        raw_title = values.get("page") or values["title"]
        title, namespace = _split_title(raw_title, values["namespace"])
        resolution = resolve_title(title, namespace)
        page = resolution.page
        require(request.user, "read", page)
        revision = page.current_revision
        if revision is None:
            raise serializers.ValidationError("The page has no current revision.")
        main_slot = get_revision_state(revision)["main"]
        full_title = _full_title(page.primary_title, page.namespace)
        variant = variant_for_request(request)
        if page.namespace == MODULE:
            # Module pages expose Lua source; never convert it as prose.
            html = f"<pre><code>{escape(main_slot.text)}</code></pre>"
        else:
            expanded = expand_templates(
                main_slot.text,
                user=request.user,
                context_title=full_title,
            )
            expanded = convert_markup(expanded, variant)
            html = (
                render_markdown_text(expanded)
                if main_slot.content_model == ContentModel.MARKDOWN
                else render_wikitext(expanded, interwiki_map=interwiki_render_map())
            )
            html = str(
                apply_filters(
                    "render.html",
                    html,
                    page=page,
                    content_model=main_slot.content_model,
                )
            )
            html = convert_html(html, variant)
        text: object = html if values["formatversion"] == 2 else {"*": html}
        return Response(
            {
                "parse": {
                    "title": _full_title(page.primary_title, page.namespace),
                    "pageid": page.pk,
                    "revid": revision.pk,
                    "text": text,
                }
            }
        )

    def _opensearch(self, request, values: dict) -> Response:
        """Return MediaWiki's positional opensearch array for a title query.

        ``search`` is required, ``limit`` defaults to 10 and is capped at 20, and
        an omitted ``namespace`` searches every searchable namespace. Hits use
        the same read and visibility predicates as search, so deleted,
        suppressed, ``MediaWiki``-namespace and unreadable pages never appear.
        The shape is ``[query, titles, descriptions, urls]`` with site-relative
        page URLs.
        """
        query = values["search"].strip()
        hits = search_opensearch(
            query=query,
            user=request.user,
            limit=values["limit"],
            namespaces=values["opensearch_namespaces"],
        )
        titles = [_full_title(hit.title, hit.namespace) for hit in hits]
        urls = [reverse("wiki-page", kwargs={"title": title}) for title in titles]
        return Response([query, titles, [hit.description for hit in hits], urls])

    def _meta_query(self, request, values: dict) -> Response:
        """Return siteinfo and/or userinfo metadata."""
        metas = values["meta_set"]
        payload: dict = {}
        if "siteinfo" in metas:
            require(request.user, "read")
            from django.conf import settings as django_settings

            from apps.core.models.page import Page
            from apps.core.models.site import SiteConfig
            from apps.core.namespaces import FIRST_LETTER_CASE_NAMESPACES
            from apps.file.models import File

            config = SiteConfig.get_solo()
            payload["general"] = {
                "sitename": config.site_name,
                "generator": "Djanki",
                "lang": django_settings.LANGUAGE_CODE,
                "case": "first-letter",
            }
            payload["namespaces"] = {
                str(namespace_id): {
                    "id": namespace_id,
                    "case": (
                        "first-letter"
                        if namespace_id in FIRST_LETTER_CASE_NAMESPACES
                        else "case-sensitive"
                    ),
                    "*": name,
                }
                for namespace_id, name in NAMESPACE_NAMES.items()
            }
            countable_pages = Page.objects.filter(is_deleted=False)
            if not can_review_suppressed(request.user):
                countable_pages = countable_pages.filter(is_suppressed=False).filter(
                    Q(current_revision__isnull=True) | Q(current_revision__suppressed=False)
                )
            payload["statistics"] = {
                "pages": countable_pages.count(),
                "files": File.objects.filter(is_deleted=False).count(),
            }
        if "userinfo" in metas:
            user = request.user
            if user.is_authenticated:
                preferences = get_preferences(user)
                rights = [
                    mw_right
                    for mw_right, django_permission in MW_RIGHTS.items()
                    if user.has_perm(django_permission)
                ]
                payload["userinfo"] = {
                    "id": user.pk,
                    "name": user.username,
                    "groups": list(user.groups.values_list("name", flat=True)),
                    "rights": rights,
                    "editcount": Revision.objects.filter(author=user, deleted=False).count(),
                    "registration": user.date_joined.isoformat(),
                    "email": user.email,
                    "options": {
                        "language": preferences.language,
                        "timezone": preferences.timezone,
                        "rc_days": preferences.rc_days,
                        "rc_limit": preferences.rc_limit,
                        "hideminor": preferences.rc_hide_minor,
                        "hidebots": preferences.rc_hide_bots,
                        "hideanons": preferences.rc_hide_anons,
                        "hidepatrolled": preferences.rc_hide_patrolled,
                        "hidemyself": preferences.rc_hide_myself,
                    },
                }
            else:
                payload["userinfo"] = {"id": 0, "name": "", "anon": ""}
        return Response({"query": payload})

    def _list_query(self, request, values: dict) -> Response:
        """Return the requested ``list`` modules and continuation tokens."""
        require(request.user, "read")
        modules = values["list_set"]
        payload: dict = {}
        continuation: dict[str, object] = {}
        if "allpages" in modules:
            rows, token = self._allpages(request, values["aplimit"], values["apcontinue"])
            payload["allpages"] = rows
            if token:
                continuation["apcontinue"] = token
        if "search" in modules:
            rows, next_offset = self._search_list(
                request,
                values["srsearch"],
                values["srlimit"],
                values["srcontinue"],
                values["srnamespace_set"],
            )
            payload["search"] = rows
            if next_offset is not None:
                continuation["srcontinue"] = next_offset
        if "recentchanges" in modules:
            rows, next_offset = self._recent_changes(
                request,
                values["rclimit"],
                values["rccontinue"],
                hide=values["rchide"],
                show=values["rcshow"],
                namespace=values["rcnamespace"],
                user=values["rcuser"],
                tag=values["rctag"] or values["tagfilter"],
                rctype=values["rctype"],
                log_type=values["rclogtype"],
            )
            payload["recentchanges"] = rows
            if next_offset is not None:
                continuation["rccontinue"] = next_offset
        if "prefixsearch" in modules:
            rows, token = self._prefix_search(
                request,
                values["pssearch"],
                values["namespace"],
                values["pslimit"],
                values["pscontinue"],
            )
            payload["prefixsearch"] = rows
            if token:
                continuation["pscontinue"] = token
        if "logevents" in modules:
            rows, next_offset = self._log_events(
                request, values["letype"], values["lelimit"], values["lecontinue"]
            )
            payload["logevents"] = rows
            if next_offset is not None:
                continuation["lecontinue"] = next_offset
        if "allusers" in modules:
            rows, token = self._all_users(
                values["aulimit"],
                values["aufrom"],
                values["aucontinue"],
                group=values["augroup"],
                prefix=values["auprefix"],
                props=values["auprop"],
            )
            payload["allusers"] = rows
            if token:
                continuation["aucontinue"] = token
        if "usercontribs" in modules:
            payload["usercontribs"] = self._user_contributions(
                request,
                values["ucuser"],
                values["uclimit"],
                values["ucnamespace"],
                values["ucstart"],
                values["ucend"],
            )
        if "blocks" in modules:
            payload["blocks"] = self._blocks(
                request,
                values["bkusers"],
                values["bkip"],
                values["bklimit"],
            )
        if "allcategories" in modules:
            rows, token = self._all_categories(
                request,
                values["aclimit"],
                values["acfrom"],
                values["accontinue"],
            )
            payload["allcategories"] = rows
            if token:
                continuation["accontinue"] = token
        if "watchlist" in modules:
            payload["watchlist"] = self._watchlist(request, values["wllimit"])
        if "allimages" in modules:
            rows, token = self._all_images(
                values["ailimit"], values["aifrom"], values["aicontinue"]
            )
            payload["allimages"] = rows
            if token:
                continuation["aicontinue"] = token
        if "tags" in modules:
            rows, next_offset = self._tags(request, values)
            payload["tags"] = rows
            if next_offset is not None:
                continuation["tgcontinue"] = next_offset
        response: dict = {"query": payload}
        if continuation:
            continuation["continue"] = "||"
            response["continue"] = continuation
        return Response(response)

    def _all_images(self, limit: int, start: str, token: str) -> tuple[list[dict], str | None]:
        """Return active file records ordered by title."""
        from apps.file.models import File

        queryset = File.objects.filter(is_deleted=False)
        if start:
            queryset = queryset.filter(title__gte=start)
        if token:
            queryset = queryset.filter(title__gt=token)
        files = list(queryset.order_by("title")[: limit + 1])
        has_more = len(files) > limit
        rows = [
            {
                "name": file_record.title,
                "title": f"File:{file_record.title}",
                "url": reverse("api-file-download", kwargs={"file_id": file_record.pk}),
                "size": file_record.size,
                "sha1": file_record.sha1,
                "mime": file_record.mime_type,
                "timestamp": file_record.created_at.isoformat(),
                "user": file_record.uploaded_by.username if file_record.uploaded_by else "",
            }
            for file_record in files[:limit]
        ]
        next_token = files[limit - 1].title if has_more and limit else None
        return rows, next_token

    def _tag_filter_values(self, request, fallback: str) -> set[str]:
        """Return every requested ``tgtag`` value, including repeated parameters.

        MediaWiki clients repeat ``tgtag``; browsers and some tools pipe- or
        comma-separate it. Both forms collapse into one name set, and an empty
        filter means "all tags".
        """
        raw_values: list[str] = []
        for source in (request.query_params, getattr(request, "data", None)):
            getlist = getattr(source, "getlist", None)
            if getlist is None:
                continue
            raw_values.extend(value for value in getlist("tgtag") if isinstance(value, str))
        if not raw_values and fallback:
            raw_values = [fallback]
        names: set[str] = set()
        for raw in raw_values:
            names.update(parse_tag_names(raw))
        return names

    def _tags(self, request, values: dict) -> tuple[list[dict], int | None]:
        """Return registry rows in the MediaWiki ``list=tags`` shape.

        ``tgprop`` selects the fields; ``name`` is not implied when other props are
        requested. ``count`` is the number of revision applications, annotated in
        the query so pagination stays at one row query plus one count query.
        """
        names = self._tag_filter_values(request, values["tgtag"])
        queryset = ChangeTag.objects.annotate(usage_count=public_tag_usage_count())
        if names:
            queryset = queryset.filter(name__in=names)
        offset = values["tgcontinue"]
        limit = values["tglimit"]
        found = list(queryset.order_by("name")[offset : offset + limit + 1])
        has_more = len(found) > limit
        props = values["tgprop_set"]
        rows: list[dict] = []
        for tag in found[:limit]:
            row: dict = {}
            if "name" in props:
                row["name"] = tag.name
            if "displayname" in props:
                row["displayname"] = tag.display_name
            if "description" in props:
                row["description"] = tag.description
            if "active" in props:
                row["active"] = tag.active
            if "defined" in props:
                row["defined"] = tag.defined_at.isoformat()
                row["definedby"] = tag.defined_by_name
            if "count" in props:
                row["count"] = tag.usage_count
            rows.append(row)
        return rows, offset + limit if has_more else None

    def _log_events(
        self, request, log_type: str, limit: int, offset: int
    ) -> tuple[list[dict], int | None]:
        """Return operation-log entries in the MediaWiki logevents shape."""
        queryset = OperationLog.objects.select_related("actor").exclude(event="page.edited")
        if log_type:
            events = LOG_TYPE_EVENTS.get(log_type)
            if events is None:
                raise serializers.ValidationError({"letype": "Unsupported log type."})
            queryset = queryset.filter(event__in=events)
        if not can_view_deleted(request.user):
            queryset = queryset.exclude(event__in=DELETE_EVENTS)
        logs = list(queryset.order_by("-created_at", "-pk")[offset : offset + limit + 1])
        has_more = len(logs) > limit
        rows: list[dict] = []
        for log in logs[:limit]:
            mapped = LOG_EVENT_MAP[log.event]
            title = log.target_title or log.actor_name
            if log.details.get("hide_user") and not can_view_hidden_users(request.user):
                title = "(hidden)"
            rows.append(
                {
                    "logid": log.pk,
                    "ns": 0,
                    "title": title,
                    "type": mapped[0],
                    "action": mapped[1],
                    "user": log.actor_name,
                    "timestamp": log.created_at.isoformat(),
                    "comment": log.reason,
                    "params": log.details,
                }
            )
        return rows, offset + limit if has_more else None

    def _prefix_search(
        self, request, search: str, namespace: int, limit: int, token: str
    ) -> tuple[list[dict], str | None]:
        """Return active primary titles whose normalized title starts with ``search``."""
        from apps.core.exceptions import InvalidTitle
        from apps.core.titles import normalize_title

        target, resolved_namespace = _split_title(search, namespace)
        try:
            key = normalize_title(target, resolved_namespace).key
        except InvalidTitle:
            return [], None
        bindings = TitleBinding.objects.filter(
            is_primary=True,
            released_at__isnull=True,
            namespace=resolved_namespace,
            normalized_title__startswith=key,
            page__is_deleted=False,
        ).select_related("page")
        if token:
            bindings = bindings.filter(normalized_title__gt=token)
        if not can_view_deleted(request.user):
            bindings = bindings.filter(page__is_suppressed=False)
        if not can_review_suppressed(request.user):
            bindings = bindings.filter(page__current_revision__suppressed=False)
        found = list(bindings.order_by("normalized_title")[: limit + 1])
        has_more = len(found) > limit
        rows = [
            {
                "ns": binding.namespace,
                "title": _full_title(binding.display_title, binding.namespace),
                "pageid": binding.page_id,
            }
            for binding in found[:limit]
        ]
        next_token = found[limit - 1].normalized_title if has_more and limit else None
        return rows, next_token

    def _split_flags(self, raw: str) -> set[str]:
        """Split a MediaWiki pipe/comma-separated flag set."""
        return {item.strip() for item in raw.replace(",", "|").split("|") if item.strip()}

    def _namespace_filter(self, raw: str) -> list[int]:
        """Parse a MediaWiki namespace list."""
        return [int(item) for item in self._split_flags(raw) if item.isdigit()]

    RC_FLAGS = frozenset(
        {
            "minor",
            "bot",
            "anons",
            "anon",
            "liu",
            "patrolled",
            "myself",
            "hidelog",
            "log",
        }
    )

    def _recent_change_payload(self, row: RecentChangeRow) -> dict:
        """Render one shared recent-changes row in the MediaWiki module shape."""
        payload: dict = {
            "ns": row.namespace,
            "title": row.title,
            "user": row.actor_name,
            "timestamp": row.timestamp.isoformat(),
            "comment": row.comment,
        }
        if row.kind == REVISION_KIND:
            payload.update(
                {
                    "type": "edit",
                    "pageid": row.page_id,
                    "revid": row.revision_id,
                    "old_revid": row.parent_revision_id,
                    "minor": row.minor,
                    "bot": row.bot,
                    "new": row.is_new,
                    "patrolled": row.patrolled,
                    "tags": list(row.tags),
                }
            )
        else:
            payload.update(
                {
                    "type": "log",
                    "revid": None,
                    "logid": row.log_id,
                    "logtype": row.log_type,
                    "logaction": row.log_action,
                    "details": dict(row.details),
                }
            )
            if row.page_id is not None:
                payload["pageid"] = row.page_id
        return payload

    def _recent_changes(
        self,
        request,
        limit: int,
        offset: int,
        *,
        hide: str = "",
        show: str = "",
        namespace: str = "",
        user: str = "",
        tag: str = "",
        rctype: str = "all",
        log_type: str = "",
    ) -> tuple[list[dict], int | None]:
        """Return newest visible revisions and log rows in the MediaWiki shape.

        ``rctype`` selects ``revision``, ``log`` or the default ``all`` interleaved
        stream. ``rclogtype`` narrows log rows to one dedicated log and rejects an
        unknown type. ``rcshow``/``rchide`` accept the standard flags plus change-tag
        names; ``hidelog``/``log`` in the hidden set removes log rows. A shown tag
        limits rows to entries carrying one of those tags; a hidden tag drops
        matching rows. ``rctag``/``tagfilter`` is an additional required tag name.

        Continuation is offset based: ``rccontinue`` is the number of rows already
        returned. Each source is read up to ``offset + limit + 1`` rows, then the
        merged list is sliced at the requested offset, so the union prefix is exact
        and the continuation token is deterministic.
        """
        hidden = self._split_flags(hide)
        shown = self._split_flags(show)
        if log_type and log_type not in RECENT_LOG_TYPE_EVENTS:
            raise serializers.ValidationError({"rclogtype": "Unsupported log type."})
        include_revisions = rctype in {"all", "revision"}
        hide_log = ("hidelog" in hidden or "log" in hidden) and "hidelog" not in shown
        include_logs = rctype in {"all", "log"} and not hide_log
        filters = RecentChangesFilters(
            namespaces=tuple(self._namespace_filter(namespace)),
            user=user,
            required_tags=tuple(parse_tag_names(tag)),
            shown_tags=tuple(shown - self.RC_FLAGS),
            hidden_tags=tuple(hidden - self.RC_FLAGS),
            hide_minor="minor" in hidden and "minor" not in shown,
            hide_bots="bot" in hidden and "bot" not in shown,
            hide_anons="anons" in hidden or "anon" in hidden,
            hide_logged_in="liu" in hidden,
            hide_myself="myself" in hidden,
            hide_patrolled="patrolled" in hidden,
            log_type=log_type,
        )
        offset = max(0, int(offset))
        need = offset + limit + 1
        merged: list[RecentChangeRow] = []
        if include_revisions:
            merged.extend(revision_rows(request.user, filters, limit=need))
        if include_logs:
            merged.extend(log_rows(request.user, filters, limit=need))
        merged.sort(key=lambda row: row.sort_key, reverse=True)
        window = merged[offset : offset + limit + 1]
        has_more = len(window) > limit
        rows = [self._recent_change_payload(row) for row in window[:limit]]
        return rows, offset + limit if has_more else None

    def _user_contributions(
        self,
        request,
        username: str,
        limit: int,
        namespace: str,
        start: str,
        end: str,
    ) -> list[dict]:
        """Return one account's (or IP's) visible revisions."""
        from django.utils.dateparse import parse_datetime

        target = WikiUser.objects.filter(username__iexact=username).first()
        revisions = Revision.objects.filter(
            deleted=False,
            page_id__in=visible_pages(request.user).values("pk"),
        ).select_related("page", "author")
        if target is not None:
            revisions = revisions.filter(author=target)
        else:
            try:
                address = str(ipaddress.ip_address(username))
            except ValueError as exc:
                raise serializers.ValidationError({"ucuser": "No such user."}) from exc
            revisions = revisions.filter(author__isnull=True, author_ip=address)
        namespaces = self._namespace_filter(namespace)
        if namespaces:
            revisions = revisions.filter(page__namespace__in=namespaces)
        if start:
            parsed_start = parse_datetime(start)
            if parsed_start is None:
                raise serializers.ValidationError({"ucstart": "Use an ISO-8601 timestamp."})
            revisions = revisions.filter(created_at__gte=parsed_start)
        if end:
            parsed_end = parse_datetime(end)
            if parsed_end is None:
                raise serializers.ValidationError({"ucend": "Use an ISO-8601 timestamp."})
            revisions = revisions.filter(created_at__lte=parsed_end)
        if not can_review_suppressed(request.user):
            revisions = revisions.filter(suppressed=False)

        rows = []
        for revision in revisions.order_by("-created_at", "-pk")[:limit]:
            page = revision.page
            rows.append(
                {
                    "revid": revision.pk,
                    "pageid": page.pk,
                    "ns": page.namespace,
                    "title": (
                        _full_title(page.primary_title, page.namespace)
                        if page.primary_title
                        else f"Page {page.pk}"
                    ),
                    "timestamp": revision.created_at.isoformat(),
                    "comment": revision.comment,
                    "user": revision.author_name or username,
                    "userid": revision.author_id,
                    "minor": revision.minor,
                    "bot": revision.bot,
                    "patrolled": revision.patrolled,
                }
            )
        return rows

    def _blocks(self, request, users: str, ip: str, limit: int) -> list[dict]:
        """Return active blocks matching usernames or an IP address."""
        require(request.user, "block")
        if users:
            names = self._split_flags(users)
            blocks = list(
                Block.active()
                .filter(target__username__in=names)
                .select_related("target", "blocked_by")
                .prefetch_related("restrictions")[:limit]
            )
        else:
            try:
                address = str(ipaddress.ip_address(ip))
            except ValueError as exc:
                raise serializers.ValidationError({"bkip": "Enter a valid IP address."}) from exc
            blocks = Block.active_blocks_for_ip(address)[:limit]
        rows = []
        for block in blocks:
            summary = block.restriction_summary
            pages = [row["value"] for row in summary if row["kind"] == "page"]
            namespaces = [row["value"] for row in summary if row["kind"] == "namespace"]
            actions = [row["value"] for row in summary if row["kind"] == "action"]
            rows.append(
                {
                    "id": block.pk,
                    "user": block.display_target_for(request.user),
                    "by": block.blocked_by_name,
                    "timestamp": block.start_at.isoformat(),
                    "expiry": block.expires_at.isoformat() if block.expires_at else "infinite",
                    "reason": block.reason,
                    "nocreate": block.no_create,
                    "autoblock": block.autoblock,
                    "soft": block.soft,
                    "noemail": block.noemail,
                    "allowusertalk": block.allow_usertalk,
                    "hideuser": block.hide_user,
                    "restrictions": pages,
                    "pagerestrictions": pages,
                    "namespacerestrictions": [int(value) for value in namespaces],
                    "actionrestrictions": actions,
                }
            )
        return rows

    def _allpages(self, request, limit: int, token: str) -> tuple[list[dict], str | None]:
        """Return active primary titles ordered by namespace and title."""
        bindings = TitleBinding.objects.filter(
            is_primary=True,
            released_at__isnull=True,
            page__is_deleted=False,
        ).select_related("page")
        if token:
            namespace_text, separator, title = token.partition("|")
            if separator and namespace_text.isdigit():
                namespace_id = int(namespace_text)
                bindings = bindings.filter(
                    Q(namespace__gt=namespace_id)
                    | Q(namespace=namespace_id, normalized_title__gt=title)
                )
            else:
                bindings = bindings.filter(normalized_title__gt=token)
        if not can_view_deleted(request.user):
            bindings = bindings.filter(page__is_suppressed=False)
        if not can_review_suppressed(request.user):
            bindings = bindings.filter(page__current_revision__suppressed=False)
        found = list(bindings.order_by("namespace", "normalized_title")[: limit + 1])
        has_more = len(found) > limit
        rows = [
            {
                "pageid": binding.page_id,
                "ns": binding.namespace,
                "title": _full_title(binding.display_title, binding.namespace),
            }
            for binding in found[:limit]
        ]
        next_token = (
            f"{found[limit - 1].namespace}|{found[limit - 1].normalized_title}"
            if has_more and limit
            else None
        )
        return rows, next_token

    def _search_list(
        self, request, query: str, limit: int, offset: int, namespaces: list[int]
    ) -> tuple[list[dict], int | None]:
        """Return search hits in the MediaWiki ``list=search`` shape.

        ``namespaces`` is the validated ``srnamespace`` filter and is applied on
        every page of an offset continuation, so clients must resend it alongside
        ``srcontinue``.
        """
        documents = list(
            search_documents(
                query=query,
                user=request.user,
                namespaces=namespaces or None,
            )[offset : offset + limit + 1]
        )
        has_more = len(documents) > limit
        rows = [
            {
                "pageid": document.page_id,
                "ns": document.page.namespace,
                "title": document.title,
                "snippet": search_snippet(document, query),
            }
            for document in documents[:limit]
        ]
        return rows, offset + limit if has_more else None

    def _revisions(self, request, page, values: dict) -> list[dict]:
        """Return the requested revision properties, newest first."""
        rvprops = values.get("rvprop_set", set())
        revisions = page.revisions.filter(deleted=False).select_related("author")
        if not can_review_suppressed(request.user):
            revisions = revisions.exclude(suppressed=True)
        revisions = revisions.prefetch_related("slots__content", revision_tags_prefetch()).order_by(
            "-page_rev_number"
        )[: values["rvlimit"]]
        rows: list[dict] = []
        for revision in revisions:
            main = next((slot for slot in revision.slots.all() if slot.role == "main"), None)
            row: dict = {}
            if "ids" in rvprops:
                row["revid"] = revision.pk
                row["parentid"] = revision.parent_revision_id
            if "timestamp" in rvprops:
                row["timestamp"] = revision.created_at.isoformat()
            if "user" in rvprops:
                row["user"] = revision.author_name
            if "comment" in rvprops:
                row["comment"] = revision.comment
            if "size" in rvprops:
                row["size"] = main.content.size if main is not None else 0
            if "flags" in rvprops:
                if revision.minor:
                    row["minor"] = ""
                if revision.bot:
                    row["bot"] = ""
            if "content" in rvprops:
                if values.get("formatversion") == 2:
                    row["content"] = main.content.data if main is not None else ""
                    row["contentmodel"] = (
                        main.content.content_model if main is not None else ContentModel.WIKITEXT
                    )
                else:
                    row["*"] = main.content.data if main is not None else ""
            if "tags" in rvprops:
                row["tags"] = revision_tag_names(revision)
            rows.append(row)
        return rows

    def _edit(self, request, values: dict) -> Response:
        """Create or edit a wikitext page using the core services."""
        title, namespace = _split_title(values["title"], values["namespace"])
        try:
            resolution = resolve_title(title, namespace)
        except PageNotFound:
            if values.get("baserevid") is not None:
                raise serializers.ValidationError(
                    "baserevid must be omitted when creating a page."
                ) from None
            page = create_page(
                title=title,
                namespace=namespace,
                main_content=values["text"],
                author=request.user,
                content_model=ContentModel.WIKITEXT,
                comment=values["comment"],
                tags=parse_tag_names(values["tags"]),
            ).value
            revision = page.current_revision
            if revision is None:
                raise serializers.ValidationError("The page has no current revision.")
            return Response(
                {
                    "edit": {
                        "result": "Success",
                        "pageid": page.pk,
                        "title": _full_title(page.primary_title, page.namespace),
                        "oldrevid": None,
                        "newrevid": revision.pk,
                    }
                }
            )

        page = resolution.binding.page
        current = page.current_revision
        if current is not None:
            current_main = get_revision_state(current)["main"]
            if current_main.content_model != ContentModel.WIKITEXT:
                raise serializers.ValidationError(
                    "MediaWiki edit is only supported for wikitext pages."
                )
        if values.get("baserevid") is None:
            raise serializers.ValidationError(
                {"baserevid": "This field is required when editing an existing page."}
            )
        revision = edit_page(
            page_id=page.pk,
            author=request.user,
            base_revid=values["baserevid"],
            main=values["text"],
            comment=values["comment"],
            minor=values["minor"],
            bot=values["bot"],
            tags=parse_tag_names(values["tags"]),
        ).value
        return Response(
            {
                "edit": {
                    "result": "Success",
                    "pageid": revision.page_id,
                    "title": _full_title(
                        revision.page.primary_title,
                        revision.page.namespace,
                    ),
                    "oldrevid": revision.parent_revision_id,
                    "newrevid": revision.pk,
                }
            }
        )

    def _delete(self, request, values: dict) -> Response:
        """Soft-delete a page through the core service."""
        title, namespace = _split_title(values["title"], values["namespace"])
        resolution = resolve_title(title, namespace)
        page = resolution.page
        display_title = _full_title(page.primary_title, page.namespace)
        base_revid = values.get("baserevid") or page.current_revision_id
        if base_revid is None:
            raise serializers.ValidationError("The page has no current revision.")
        delete_page(
            page_id=page.pk,
            author=request.user,
            base_revid=base_revid,
            reason=values["reason"],
            tags=parse_tag_names(values["tags"]),
        )
        return Response({"delete": {"title": display_title, "reason": values["reason"]}})

    def _undelete(self, request, values: dict) -> Response:
        """Restore a soft-deleted page through the core service."""
        title, namespace = _split_title(values["title"], values["namespace"])
        normalized = normalize_title(title, namespace)
        binding = title_binding_history(
            normalized.key,
            namespace=normalized.namespace,
            hide_suppressed_revisions=False,
        ).first()
        if binding is None:
            raise PageNotFound(details={"title": values["title"]})
        page = binding.page
        display_title = _full_title(binding.display_title, binding.namespace)
        base_revid = values.get("baserevid") or page.current_revision_id
        if base_revid is None:
            raise serializers.ValidationError("The page has no current revision.")
        restore_page(
            page_id=page.pk,
            author=request.user,
            base_revid=base_revid,
            reason=values["reason"],
            tags=parse_tag_names(values["tags"]),
        )
        return Response({"undelete": {"title": display_title, "reason": values["reason"]}})

    def _protect(self, request, values: dict) -> Response:
        """Update structured page protection through the core service."""
        title, namespace = _split_title(values["title"], values["namespace"])
        resolution = resolve_title(title, namespace)
        page = resolution.page
        display_title = _full_title(page.primary_title, page.namespace)
        base_revid = values.get("baserevid") or page.current_revision_id
        if base_revid is None:
            raise serializers.ValidationError("The page has no current revision.")
        protect_page(
            page_id=page.pk,
            author=request.user,
            protection=values["protection_set"],
            base_revid=base_revid,
            reason=values["reason"],
            expires_at=values["expiry_at"],
            tags=parse_tag_names(values["tags"]),
        )
        return Response(
            {
                "protect": {
                    "title": display_title,
                    "protections": [
                        {action: level} for action, level in values["protection_set"].items()
                    ],
                    "expiry": values["expiry"] or "infinite",
                }
            }
        )

    def _upload(self, request, values: dict) -> Response:
        """Store a multipart file through the file service."""
        uploaded = request.FILES.get("file")
        if uploaded is None:
            raise serializers.ValidationError({"file": "This field is required."})
        file_record = upload_file(
            uploaded_file=uploaded,
            author=request.user,
            title=values.get("filename"),
            comment=values["comment"],
            tags=parse_tag_names(values["tags"]),
        ).value
        return Response(
            {
                "upload": {
                    "result": "Success",
                    "filename": file_record.title,
                    "size": file_record.size,
                }
            }
        )

    def _options(self, request, values: dict) -> Response:
        """Change the caller's preferences with MediaWiki option names."""
        if not request.user.is_authenticated:
            raise serializers.ValidationError("Sign in to change options.")
        mapping = {
            "language": "language",
            "timezone": "timezone",
            "signature": "signature",
            "rc_days": "rc_days",
            "rc_limit": "rc_limit",
            "hideminor": "rc_hide_minor",
            "hidebots": "rc_hide_bots",
            "hideanons": "rc_hide_anons",
            "hidepatrolled": "rc_hide_patrolled",
            "hidemyself": "rc_hide_myself",
        }
        updates = {target: values[source] for source, target in mapping.items() if source in values}
        if updates:
            update_preferences(request.user, **updates)
        return Response({"options": "success"})

    def _user_rights(self, request, values: dict) -> Response:
        """Add and remove groups for one account."""
        target = WikiUser.objects.filter(
            username__iexact=values["user"].strip(), is_deleted=False
        ).first()
        if target is None:
            raise serializers.ValidationError({"user": "No such account."})
        change_user_groups(
            target=target,
            actor=request.user,
            add=self._split_flags(values.get("add", "")),
            remove=self._split_flags(values.get("remove", "")),
            reason=values.get("reason", ""),
            expires_at=values.get("expiry_at"),
        )
        return Response(
            {
                "userrights": {
                    "user": target.username,
                    "added": sorted(self._split_flags(values.get("add", ""))),
                    "removed": sorted(self._split_flags(values.get("remove", ""))),
                }
            }
        )

    def _resolve_block_target(self, value: str):
        """Resolve a username, IP address or CIDR range for block actions."""
        user = WikiUser.objects.filter(username__iexact=value, is_deleted=False).first()
        if user is not None:
            return "user", user
        try:
            return "ip", str(ipaddress.ip_address(value))
        except ValueError:
            pass
        try:
            return "range", Block.normalize_range(value)
        except ValueError as exc:
            raise serializers.ValidationError(
                {"user": "Enter a username, an IP address or a CIDR range."}
            ) from exc

    def _block_restrictions(self, values: dict) -> list[dict]:
        """Translate MediaWiki pipe-separated block restrictions to service input."""
        restrictions: list[dict] = []
        for kind, field_name in (
            ("action", "actionrestrictions"),
            ("page", "pagerestrictions"),
            ("namespace", "namespacerestrictions"),
        ):
            for value in sorted(self._split_flags(values.get(field_name, ""))):
                restrictions.append({"kind": kind, "value": value})
        return restrictions

    def _block(self, request, values: dict) -> Response:
        """Place a block through the user block services."""
        kind, target = self._resolve_block_target(values["user"].strip())
        hide_user = values.get("hideuser", False)
        allow_usertalk = values.get("allowusertalk", False)
        if kind != "user" and (hide_user or allow_usertalk):
            raise serializers.ValidationError(
                {"user": "hideuser and allowusertalk require a username target."}
            )
        restrictions = self._block_restrictions(values)
        kwargs = {
            "blocked_by": request.user,
            "reason": values.get("reason", ""),
            "expires_at": values.get("expiry_at"),
            "autoblock": values.get("autoblock", False),
            "no_create": values.get("nocreate", False),
            "noemail": values.get("noemail", True),
            "restrictions": restrictions or None,
        }
        if kind == "user":
            block = block_user(
                target=target,
                allow_usertalk=allow_usertalk,
                hide_user=hide_user,
                **kwargs,
            )
        elif kind == "ip":
            block = block_ip(ip=target, soft=values.get("softblock", False), **kwargs)
        else:
            block = block_ip(range=target, soft=values.get("softblock", False), **kwargs)
        return Response(
            {
                "block": {
                    "user": values["user"],
                    "expiry": values.get("expiry"),
                    "noemail": values.get("noemail", True),
                    "allowusertalk": allow_usertalk,
                    "hideuser": hide_user,
                    "restrictions": block.restriction_summary,
                }
            }
        )

    def _unblock(self, request, values: dict) -> Response:
        """Lift one block by id, or every active block for a target."""
        reason = values.get("reason", "")
        block_id = values.get("id")
        if block_id is not None:
            lifted = unblock_block(
                block_id=block_id,
                unblocked_by=request.user,
                reason=reason,
            )
            return Response({"unblock": {"id": block_id, "unblocked": lifted}})
        kind, target = self._resolve_block_target(values["user"].strip())
        if kind == "user":
            lifted = unblock_user(target=target, unblocked_by=request.user, reason=reason)
        elif kind == "ip":
            lifted = unblock_ip(unblocked_by=request.user, reason=reason, ip=target)
        else:
            lifted = unblock_ip(unblocked_by=request.user, reason=reason, range=target)
        return Response({"unblock": {"user": values["user"], "unblocked": lifted}})

    def _patrol(self, request, values: dict) -> Response:
        """Mark one revision patrolled."""
        revision = patrol_revision(
            revision_id=values["revid"],
            actor=request.user,
            patrolled=values.get("patrolled", True),
        )
        return Response({"patrol": {"revid": revision.pk, "patrolled": revision.patrolled}})

    def _maniptags(self, request, values: dict) -> Response:
        """Add or remove change tags on one revision through the tag service.

        ``tags`` and ``addtags`` add applications; ``removetags`` removes them.
        The service requires ``core.apply_change_tags`` and rejects unknown tags.
        """
        try:
            revision = Revision.objects.select_related("page").get(pk=values["revid"])
        except Revision.DoesNotExist as exc:
            raise RevisionNotFound(details={"revid": values["revid"]}) from exc
        require(request.user, "read", revision.page)
        add = parse_tag_names(f"{values['tags']},{values['addtags']}")
        remove = parse_tag_names(values["removetags"])
        with transaction.atomic():
            if add:
                apply_revision_tags(revision, add, request.user)
            if remove:
                remove_revision_tags(revision, remove, request.user)
        revision.refresh_from_db()
        return Response(
            {
                "maniptags": {
                    "revid": revision.pk,
                    "tags": revision_tag_names(revision),
                }
            }
        )

    def _rollback(self, request, values: dict) -> Response:
        """Revert one user's newest consecutive edits through the core service.

        ``title`` or ``pageid`` selects the page and ``user`` names the editor whose
        edits are reverted. The adapter authenticates through the normal session or
        API credential classes; MediaWiki clients may send their ``token`` parameter
        for compatibility but it is not consulted here, matching the other write
        actions.
        """
        page_id = values.get("pageid")
        if page_id is not None:
            try:
                page = Page.objects.get(pk=page_id)
            except Page.DoesNotExist as exc:
                raise PageNotFound(details={"pageid": page_id}) from exc
        else:
            title, namespace = _split_title(values["title"], values["namespace"])
            page = resolve_title(title, namespace).page
        require(request.user, "read", page)

        target = WikiUser.objects.filter(username__iexact=values["user"].strip()).first()
        if target is None:
            raise serializers.ValidationError({"user": "No account has that username."})
        old_revid = page.current_revision_id
        if old_revid is None:
            raise serializers.ValidationError("The page has no current revision.")

        revision = rollback_page(
            page_id=page.pk,
            actor=request.user,
            target_user=target,
            base_revid=old_revid,
            summary=values["summary"],
        ).value
        display_title = _full_title(revision.page.primary_title, revision.page.namespace)
        return Response(
            {
                "rollback": {
                    "title": display_title,
                    "pageid": revision.page_id,
                    "old_revid": old_revid,
                    "new_revid": revision.pk,
                    "summary": revision.comment,
                    # MediaWiki's own spelling, kept for client compatibility.
                    "oldrevid": old_revid,
                    "newrevid": revision.pk,
                }
            }
        )

    def _thank(self, request, values: dict) -> Response:
        """Thank a revision's author through the shared thanks service.

        MediaWiki clients send ``rev``; Djanki's own endpoints use ``revid``.
        Either is accepted. Authentication, read access, self-thanks and the
        per-actor uniqueness rule are enforced by :func:`give_thanks`.
        """
        revision_id = values.get("revid") or values.get("rev")
        if not isinstance(revision_id, int):
            raise serializers.ValidationError({"revid": "Thank requires rev or revid."})
        thanks = give_thanks(revision_id=revision_id, actor=request.user)
        author = thanks.revision.author
        return Response(
            {
                "thank": {
                    "result": "success",
                    "revid": thanks.revision_id,
                    "recipient": author.get_username() if author is not None else "",
                }
            }
        )

    def _move(self, request, values: dict) -> Response:
        """Move a page using the core move service."""
        source_title, namespace = _split_title(values["from_title"], values["namespace"])
        destination_title, destination_namespace = _split_title(values["to_title"], namespace)
        if destination_namespace != namespace:
            raise serializers.ValidationError("Namespace moves are not supported.")
        resolution = resolve_title(source_title, namespace)
        result = move_page(
            page_id=resolution.binding.page_id,
            new_title=destination_title,
            author=request.user,
            base_revid=values["baserevid"],
            reason=values["comment"],
            create_redirect=not values["noredirect"],
            tags=parse_tag_names(values["tags"]),
        ).value
        return Response(
            {
                "move": {
                    "from": _full_title(result.old_primary, namespace),
                    "to": _full_title(result.new_primary, namespace),
                    "redirectcreated": result.redirect_page is not None,
                    "pageid": result.page.pk,
                    "newrevid": result.revision.pk,
                }
            }
        )
