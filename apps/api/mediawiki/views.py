"""Thin MediaWiki action API compatibility views."""

import ipaddress
from typing import Any, cast

from django.db import transaction
from django.db.models import Q
from django.http import HttpResponse
from django.middleware.csrf import get_token
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.html import escape
from rest_framework import serializers
from rest_framework.renderers import BrowsableAPIRenderer, JSONRenderer
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.api.mediawiki.errors import MediaWikiError
from apps.api.mediawiki.serializers import MediaWikiActionSerializer
from apps.api.mediawiki.xml import (
    MediaWikiContentNegotiation,
    MediaWikiXMLRenderer,
    serialize_response,
)
from apps.core.constants import ContentModel
from apps.core.models.page import Page
from apps.core.models.revision import Revision
from apps.core.models.tag import ChangeTag
from apps.core.models.title_binding import TitleBinding
from apps.core.namespaces import (
    CATEGORY,
    MODULE,
    NAMESPACE_ALIASES,
    NAMESPACE_NAMES,
    namespace_name,
    namespace_registry,
)
from apps.core.permissions import (
    MW_RIGHTS,
    can,
    can_review_suppressed,
    can_view_deleted,
    can_view_hidden_users,
    require,
)
from apps.core.selectors import (
    active_primary_bindings_prefetch,
    public_tag_usage_count,
    revision_tags_prefetch,
    title_binding_history,
    watcher_count,
)
from apps.core.titles import normalize_title
from apps.core.services.moves import move_page
from apps.core.exceptions import InvalidTitle, PageNotFound, RevisionNotFound
from apps.core.services.interwiki import interwiki_render_map
from apps.core.services.links import existing_render_titles
from apps.core.services.pages import create_page, delete_page, edit_page, restore_page
from apps.core.services.diff import diff_revisions
from apps.core.services.parser import (
    parse_wikitext,
    render_markdown_text,
    render_wikitext,
)
from apps.core.services.patrol import patrol_revision
from apps.core.services.protection import protect_page
from apps.core.services.rollback import rollback_page
from apps.file.services.files import file_revision_history, render_file_maps, upload_file
from apps.file.services.page_images import representative_image
from apps.property.constants import is_system_hidden_category
from apps.core.services.revisions import get_revision_state, resolve_revision
from apps.core.services.tags import (
    apply_revision_tags,
    parse_tag_names,
    remove_revision_tags,
    revision_tag_names,
)
from apps.core.services.titles import resolve_title
from apps.echo.services.thanks import give_thanks
from apps.search.services.index import (
    remote_search_documents,
    search_documents,
    search_opensearch,
    search_snippet,
)
from apps.special.models import OperationLog
from apps.special.services.operations import DELETE_EVENTS
from apps.special.services.operations import LOG_TYPE_EVENTS as RECENT_LOG_TYPE_EVENTS
from apps.special.services.recent_changes import (
    REVISION_KIND,
    InvalidRecentChangesFilter,
    RecentChangeRow,
    RecentChangesFilters,
    log_rows,
    parse_recent_changes_timestamp,
    revision_rows,
)
from apps.template.services.transclusion import expand_templates
from common.hooks import apply_filters
from common.zh_variant import convert_html, convert_markup, variant_for_request
from apps.user.models import Block, WikiUser
from apps.user.network import client_ip
from apps.user.services.blocks import (
    block_ip,
    block_user,
    unblock_block,
    unblock_ip,
    unblock_user,
)
from apps.user.services.contributions import (
    ContributionFilters,
    contributions_queryset,
    resolve_contribution_bounds,
)
from apps.user.services.email import send_user_email
from apps.user.services.preferences import get_preferences, update_preferences
from apps.user.services.rights import change_user_groups
from apps.user.services.watchlist import (
    unwatch_page,
    watch_expiry_for,
    watch_page,
    watchlist_pages,
)

NAMESPACE_IDS_BY_NAME = {
    label.casefold(): namespace_id
    for namespace_id, name in NAMESPACE_NAMES.items()
    if name
    for label in (name, *NAMESPACE_ALIASES.get(namespace_id, ()))
}
"""Canonical namespace names and compatibility aliases, folded to their IDs."""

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

PARAMINFO_MODULES: dict[str, dict] = {
    "query": {
        "class": "ApiQuery",
        "description": "Fetch page metadata, revisions, lists and metadata modules.",
        "parameters": {
            "titles": {"type": "string", "description": "Pipe-separated page titles."},
            "pageids": {"type": "string", "description": "Pipe-separated page ids."},
            "revids": {"type": "string", "description": "Pipe-separated revision ids."},
            "prop": {"type": "string", "default": "info"},
            "list": {"type": "string"},
            "meta": {"type": "string"},
            "generator": {"type": "string"},
        },
    },
    "parse": {
        "class": "ApiParse",
        "description": "Render one page to HTML.",
        "parameters": {
            "page": {"type": "string"},
            "title": {"type": "string"},
        },
    },
    "opensearch": {
        "class": "ApiOpenSearch",
        "description": "Return a positional title suggestion array.",
        "parameters": {"search": {"type": "string", "required": True}},
    },
    "edit": {
        "class": "ApiEditPage",
        "description": "Create or edit a wikitext page.",
        "parameters": {
            "title": {"type": "string", "required": True},
            "text": {"type": "string", "required": True},
            "baserevid": {"type": "integer"},
        },
    },
    "move": {
        "class": "ApiMove",
        "description": "Rename a page.",
        "parameters": {
            "from": {"type": "string", "required": True},
            "to": {"type": "string", "required": True},
            "baserevid": {"type": "integer", "required": True},
        },
    },
    "delete": {"class": "ApiDelete", "description": "Soft-delete a page.", "parameters": {}},
    "undelete": {"class": "ApiUndelete", "description": "Restore a page.", "parameters": {}},
    "protect": {"class": "ApiProtect", "description": "Change page protection.", "parameters": {}},
    "upload": {"class": "ApiUpload", "description": "Upload a file.", "parameters": {}},
    "compare": {
        "class": "ApiComparePages",
        "description": "Compare two revisions.",
        "parameters": {
            "fromrev": {"type": "string"},
            "torev": {"type": "string"},
            "fromtitle": {"type": "string"},
            "totitle": {"type": "string"},
        },
    },
    "expandtemplates": {
        "class": "ApiExpandTemplates",
        "description": "Expand templates in supplied wikitext.",
        "parameters": {"text": {"type": "string", "required": True}},
    },
    "purge": {
        "class": "ApiPurge",
        "description": "Purge page caches (validated compatibility no-op).",
        "parameters": {"titles": {"type": "string"}, "pageids": {"type": "string"}},
    },
    "paraminfo": {
        "class": "ApiParamInfo",
        "description": "Return static module metadata.",
        "parameters": {"modules": {"type": "string", "required": True}},
    },
    "help": {"class": "ApiHelp", "description": "Return static help text.", "parameters": {}},
    "watch": {
        "class": "ApiWatch",
        "description": "Watch or unwatch a page.",
        "parameters": {
            "title": {"type": "string", "required": True},
            "unwatch": {"type": "boolean"},
            "expiry": {"type": "string"},
        },
    },
    "options": {
        "class": "ApiOptions",
        "description": "Change the signed-in user's preferences.",
        "parameters": {"change": {"type": "string"}, "reset": {"type": "boolean"}},
    },
    "userrights": {
        "class": "ApiUserrights",
        "description": "Add or remove user groups, optionally with an expiry.",
        "parameters": {
            "user": {"type": "string", "required": True},
            "add": {"type": "string"},
            "remove": {"type": "string"},
            "expiry": {"type": "string"},
            "reason": {"type": "string"},
        },
    },
    "block": {
        "class": "ApiBlock",
        "description": "Block a user, IP address or range.",
        "parameters": {
            "user": {"type": "string", "required": True},
            "expiry": {"type": "string"},
            "reason": {"type": "string"},
            "autoblock": {"type": "boolean"},
            "nocreate": {"type": "boolean"},
            "noemail": {"type": "boolean"},
            "allowusertalk": {"type": "boolean"},
            "hideuser": {"type": "boolean"},
            "softblock": {"type": "boolean"},
        },
    },
    "unblock": {
        "class": "ApiUnblock",
        "description": "Lift a block by id or target.",
        "parameters": {
            "id": {"type": "integer"},
            "user": {"type": "string"},
            "reason": {"type": "string"},
        },
    },
    "patrol": {
        "class": "ApiPatrol",
        "description": "Mark a revision patrolled or unpatrolled.",
        "parameters": {
            "revid": {"type": "integer", "required": True},
            "patrolled": {"type": "boolean", "default": True},
        },
    },
    "maniptags": {
        "class": "ApiManipulateTags",
        "description": "Add or remove change tags on a revision.",
        "parameters": {
            "revid": {"type": "integer", "required": True},
            "addtags": {"type": "string"},
            "removetags": {"type": "string"},
            "reason": {"type": "string"},
        },
    },
    "rollback": {
        "class": "ApiRollback",
        "description": "Revert one editor's newest consecutive edits.",
        "parameters": {
            "title": {"type": "string", "required": True},
            "user": {"type": "string", "required": True},
            "summary": {"type": "string"},
            "markbot": {"type": "boolean"},
        },
    },
    "thank": {
        "class": "ApiThank",
        "description": "Thank a revision's author.",
        "parameters": {"revid": {"type": "integer", "required": True}},
    },
    "emailuser": {
        "class": "ApiEmailUser",
        "description": "Send a wiki-mediated email.",
        "parameters": {
            "target": {"type": "string", "required": True},
            "subject": {"type": "string"},
            "text": {"type": "string", "required": True},
        },
    },
}
"""Static ``action=paraminfo`` metadata for the supported modules."""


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
    renderer_classes = [JSONRenderer, BrowsableAPIRenderer, MediaWikiXMLRenderer]
    content_negotiation_class = MediaWikiContentNegotiation

    def get(self, request):
        """Handle read-only query actions over GET."""
        return self._dispatch(request, request.query_params, is_get=True)

    def post(self, request):
        """Handle action requests submitted over POST."""
        return self._dispatch(request, request.data, is_get=False)

    def finalize_response(self, request, response, *args, **kwargs):
        """Echo globals and render XML when the caller requested ``format=xml``."""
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
        response_format = self._requested_format(request)
        renderer_format = getattr(getattr(response, "accepted_renderer", None), "format", None)
        if (
            response_format == "xml"
            and renderer_format != "xml"
            and isinstance(response.data, (dict, list))
        ):
            # POST bodies cannot select a renderer through DRF's ``format``
            # query override, so render them here instead.
            rendered = HttpResponse(
                serialize_response(response.data),
                content_type="text/xml; charset=utf-8",
                status=response.status_code,
            )
            for key, value in response.items():
                if key.lower() not in {"content-type", "content-length"}:
                    rendered[key] = value
            return rendered
        return response

    def _requested_format(self, request) -> str:
        """Return the validated or raw ``format`` parameter for a request.

        The serializer records the validated value only after validation
        succeeds; error responses raised before that still honour a raw
        ``format=xml`` from the query string or POST body.
        """
        values = getattr(request, "mediawiki_values", None)
        if isinstance(values, dict) and values.get("format"):
            return str(values["format"])
        raw = ""
        query_params = getattr(request, "query_params", None)
        if query_params is not None:
            raw = query_params.get("format") or ""
        if not raw:
            data = getattr(request, "data", None)
            if isinstance(data, dict):
                value = data.get("format")
                raw = value if isinstance(value, str) else ""
        return raw or "json"

    def _dispatch(self, request, data, *, is_get: bool) -> Response:
        """Validate an action and route it to the corresponding core service."""
        serializer = MediaWikiActionSerializer(data=data)
        serializer.is_valid(raise_exception=True)
        values = serializer.validated_data
        setattr(request, "mediawiki_values", values)
        self._enforce_assertions(request, values)
        action = values["action"]
        read_only_actions = (
            "query",
            "parse",
            "opensearch",
            "compare",
            "expandtemplates",
            "paraminfo",
            "help",
        )
        if is_get and action not in read_only_actions:
            raise serializers.ValidationError("Write actions require POST.")
        if action == "opensearch" and not is_get:
            raise serializers.ValidationError("action=opensearch requires GET.")
        if action == "query":
            return self._query_dispatch(request, values)
        if action == "parse":
            return self._parse(request, values)
        if action == "compare":
            return self._compare(request, values)
        if action == "expandtemplates":
            return self._expandtemplates(request, values)
        if action == "purge":
            return self._purge(request, values)
        if action == "paraminfo":
            return self._paraminfo(values)
        if action == "help":
            return self._help()
        if action == "emailuser":
            return self._email_user(request, values)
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

    def _query_dispatch(self, request, values: dict) -> Response:
        """Compose page props, list modules and meta modules into one response.

        ``prop``, ``list`` and ``meta`` are independent modules in MediaWiki and
        may be combined in one request. Each contributes its section to
        ``query`` and its own continuation key to the shared ``continue`` object.
        """
        payload: dict = {}
        continuation: dict[str, object] = {}
        wants_pages = bool(
            values.get("title")
            or values.get("titles_set")
            or values.get("pageids_set")
            or values.get("revids_set")
            or values.get("pageid") is not None
            or values.get("generator_name")
        )
        if wants_pages:
            pages, page_continuation = self._page_query_payload(request, values)
            payload.update(pages)
            continuation.update(page_continuation)
        if values.get("list_set"):
            lists, list_continuation = self._list_payload(request, values)
            payload.update(lists)
            continuation.update(list_continuation)
        if values.get("meta_set"):
            payload.update(self._meta_payload(request, values))
        response: dict = {"query": payload}
        if continuation:
            continuation["continue"] = "||"
            response["continue"] = continuation
        return Response(response)

    def _page_query_payload(self, request, values: dict) -> tuple[dict, dict[str, object]]:
        """Build the ``query.pages`` section from selectors or a generator.

        Prop-level continuation is only emitted for a single page target. When
        several pages or a generator are queried, each page is bounded by its
        module limit instead, because MediaWiki's prop continuation token does
        not name a page.
        """
        props = values.get("prop_set", set())
        continuation: dict[str, object] = {}
        generator = values.get("generator_name")
        if generator:
            pages, token = self._generator_pages(request, values)
            targets: list[tuple[str, object]] = [("page", page) for page in pages]
            if token:
                key = "gapcontinue" if generator == "allpages" else "gcmcontinue"
                continuation[key] = token
            allow_continuation = False
        else:
            targets = self._query_targets(request, values)
            allow_continuation = len([target for target in targets if target[0] != "missing"]) <= 1
        pages_payload: dict[str, dict] = {}
        missing_index = -1
        for kind, payload_object in targets:
            if kind == "missing" and isinstance(payload_object, dict):
                if "pageid" in payload_object:
                    missing_key = str(payload_object["pageid"])
                else:
                    missing_key = str(missing_index)
                    missing_index -= 1
                pages_payload[missing_key] = payload_object
                continue
            if kind == "file" and isinstance(payload_object, tuple):
                title, namespace = payload_object
                file_key, file_payload, file_continuation = self._file_page_payload(
                    request, title, namespace, props, values
                )
                if file_key is None:
                    pages_payload[str(missing_index)] = file_payload
                    missing_index -= 1
                else:
                    pages_payload[file_key] = file_payload
                if allow_continuation:
                    continuation.update(file_continuation)
                continue
            page = cast(Any, payload_object)
            require(request.user, "read", page)
            page_payload, page_continuation = self._page_payload(
                request, page, values, props, allow_continuation=allow_continuation
            )
            pages_payload[str(page.pk)] = page_payload
            if allow_continuation:
                continuation.update(page_continuation)
        return {"pages": pages_payload}, continuation

    def _query_targets(self, request, values: dict) -> list[tuple[str, object]]:
        """Resolve ``titles``/``pageids``/``revids``/``title`` into ordered targets.

        Targets are ``("page", Page)``, ``("file", (title, namespace))`` or
        ``("missing", payload)``. A singular ``title`` keeps the historical
        ``PageNotFound`` error; entries of a plural ``titles`` selector become
        MediaWiki ``missing`` pages. Unknown ``pageids`` also become missing
        entries, while an unknown ``revid`` is a ``nosuchrevid`` error.
        """
        props = values.get("prop_set", set())
        file_namespace = NAMESPACE_IDS_BY_NAME.get("file", 6)
        file_props = {"imageinfo", "fileusage"} & props
        targets: list[tuple[str, object]] = []
        seen_pages: set[int] = set()

        def add_page(page) -> None:
            """Append one page target unless its id was already selected."""
            if page.pk in seen_pages:
                return
            seen_pages.add(page.pk)
            targets.append(("page", page))

        if values.get("titles_set"):
            for raw in values["titles_set"]:
                title, namespace = _split_title(raw, values["namespace"])
                if namespace == file_namespace and file_props:
                    targets.append(("file", (title, namespace)))
                    continue
                normalized = normalize_title(title, namespace)
                try:
                    add_page(resolve_title(title, namespace).page)
                except PageNotFound:
                    targets.append(
                        (
                            "missing",
                            {
                                "ns": namespace,
                                "title": _full_title(normalized.display, namespace),
                                "missing": "",
                            },
                        )
                    )
            return targets

        if values.get("pageids_set"):
            for page_id in values["pageids_set"]:
                page = Page.objects.filter(pk=page_id).first()
                if page is None:
                    targets.append(("missing", {"pageid": page_id, "missing": ""}))
                else:
                    add_page(page)
            return targets

        if values.get("revids_set"):
            for revision_id in values["revids_set"]:
                try:
                    revision = Revision.objects.select_related("page").get(pk=revision_id)
                except Revision.DoesNotExist as exc:
                    raise RevisionNotFound(details={"revid": revision_id}) from exc
                if revision.suppressed and not can_review_suppressed(request.user):
                    raise RevisionNotFound(details={"revid": revision_id})
                add_page(revision.page)
            return targets

        if values.get("pageid") is not None and "title" not in values:
            page = Page.objects.filter(pk=values["pageid"]).first()
            if page is None:
                raise PageNotFound(details={"pageid": values["pageid"]})
            add_page(page)
            return targets

        title, namespace = _split_title(values["title"], values["namespace"])
        if namespace == file_namespace and file_props:
            targets.append(("file", (title, namespace)))
            return targets
        try:
            add_page(resolve_title(title, namespace).page)
        except PageNotFound:
            if namespace != file_namespace:
                raise
            normalized = normalize_title(title, file_namespace)
            targets.append(
                (
                    "missing",
                    {
                        "ns": file_namespace,
                        "title": _full_title(normalized.display, file_namespace),
                        "missing": "",
                    },
                )
            )
        return targets

    def _page_payload(
        self,
        request,
        page,
        values: dict,
        props: set[str],
        *,
        allow_continuation: bool,
    ) -> tuple[dict, dict[str, object]]:
        """Return one page's prop payload and its continuation keys."""
        revision = page.current_revision
        if revision is None:
            raise serializers.ValidationError("The page has no current revision.")
        slots = get_revision_state(revision)
        main_content = slots["main"]
        payload: dict = {
            "pageid": page.pk,
            "ns": page.namespace,
            "title": _full_title(page.primary_title, page.namespace),
            "lastrevid": revision.pk,
            "length": main_content.size,
        }
        continuation: dict[str, object] = {}
        if "revisions" in props:
            revisions, revision_token = self._revisions(
                request, page, values, allow_continuation=allow_continuation
            )
            payload["revisions"] = revisions
            if revision_token:
                continuation["rvcontinue"] = revision_token
        if "categories" in props:
            categories, category_token = self._paginate(
                self._category_rows(
                    slots["properties"].as_json(),
                    include_tracking=self._show_hidden_categories(request, values),
                ),
                values["cllimit"],
                values["clcontinue"],
            )
            payload["categories"] = categories
            if category_token is not None:
                continuation["clcontinue"] = category_token
        if "links" in props:
            links, link_token = self._paginate(
                self._link_rows(main_content.text),
                values["pllimit"],
                values["plcontinue"],
            )
            payload["links"] = links
            if link_token is not None:
                continuation["plcontinue"] = link_token
        if "images" in props:
            images, image_token = self._paginate(
                self._image_rows(main_content.text),
                values["imlimit"],
                values["imcontinue"],
            )
            payload["images"] = images
            if image_token is not None:
                continuation["imcontinue"] = image_token
        if "pageimages" in props:
            payload.update(self._page_image_payload(request, page, values))
        if "info" in props:
            inprops = values.get("inprop_set", set())
            if "url" in inprops:
                full_title = _full_title(page.primary_title, page.namespace)
                page_path = reverse("wiki-page", kwargs={"title": full_title})
                payload["fullurl"] = page_path
                payload["editurl"] = f"{page_path}?action=edit"
            if "protection" in inprops:
                payload["protection"] = self._protection_rows(page)
            if "watchers" in inprops:
                payload["watchers"] = watcher_count(page)
        return payload, continuation

    @staticmethod
    def _paginate(rows: list[dict], limit: int, offset: int) -> tuple[list[dict], int | None]:
        """Slice ``rows`` at an offset and report the next offset when more remain."""
        window = rows[offset : offset + limit]
        next_offset = offset + limit if len(rows) > offset + limit else None
        return window, next_offset

    def _generator_pages(self, request, values: dict) -> tuple[list[Any], str | None]:
        """Resolve a generator into visible pages, preserving generator order."""
        generator = values["generator_name"]
        if generator == "allpages":
            rows, token = self._allpages(
                request,
                values["gaplimit"],
                values["gapcontinue"],
                namespace=values["gapnamespace"],
                start=values["gapfrom"],
            )
        else:
            rows, offset = self._category_members(
                request,
                values["gcmtitle"],
                values["gcmnamespace_set"],
                values["gcmlimit"],
                values["gcmcontinue"],
            )
            token = str(offset) if offset is not None else None
        page_ids = [int(row["pageid"]) for row in rows if row.get("pageid") is not None]
        pages_by_id = {
            page.pk: page
            for page in Page.objects.filter(pk__in=page_ids)
            .select_related("current_revision")
            .prefetch_related(active_primary_bindings_prefetch())
        }
        return [pages_by_id[page_id] for page_id in page_ids if page_id in pages_by_id], token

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

    def _file_page_payload(
        self,
        request,
        title: str,
        file_namespace: int,
        props: set[str],
        values: dict,
    ) -> tuple[str | None, dict, dict[str, object]]:
        """Return the page key, payload and continuation for a File title.

        ``key`` is ``None`` for a missing file so the caller can assign a unique
        negative placeholder when several File titles are selected at once.

        File titles resolve through the file-name machinery so aliases and
        redirects point at the primary file, and the page half still reads the
        description page's current revision when one exists.
        """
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

        continuation: dict[str, object] = {}
        payload: dict = {"ns": file_namespace, "title": full_title}
        if "imageinfo" in props:
            if file_record is None:
                payload["missing"] = ""
            else:
                payload["imagerepository"] = "local"
                rows, token = self._image_info_rows(file_record, values)
                payload["imageinfo"] = rows
                if token is not None:
                    continuation["iicontinue"] = token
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
            revisions, _token = self._revisions(request, page, values, allow_continuation=False)
            payload["revisions"] = revisions
        if "info" in props and page is not None:
            inprops = values.get("inprop_set", set())
            if "url" in inprops:
                page_title = _full_title(page.primary_title, page.namespace)
                page_path = reverse("wiki-page", kwargs={"title": page_title})
                payload["fullurl"] = page_path
                payload["editurl"] = f"{page_path}?action=edit"
            if "protection" in inprops:
                payload["protection"] = self._protection_rows(page)
            if "watchers" in inprops:
                payload["watchers"] = watcher_count(page)
        key = str(file_record.pk) if file_record is not None else None
        return key, payload, continuation

    def _image_info_rows(self, file_record, values: dict) -> tuple[list[dict], int | None]:
        """Return file upload versions in the MediaWiki ``imageinfo`` shape.

        ``iilimit`` defaults to 1 (the current version) and ``iicontinue`` is an
        offset into the newest-first version list. Each row's URL points at the
        matching revision download endpoint; the current row keeps the stable
        file-download URL.
        """
        limit = values["iilimit"]
        offset = values["iicontinue"]
        revisions = list(file_revision_history(file_record)[offset : offset + limit + 1])
        has_more = len(revisions) > limit
        rows: list[dict] = []
        for revision in revisions[:limit]:
            if revision.pk == file_record.current_revision_id:
                url = reverse("api-file-download", kwargs={"file_id": file_record.pk})
            else:
                url = reverse(
                    "api-file-revision-download",
                    kwargs={"file_id": file_record.pk, "revision_id": revision.pk},
                )
            rows.append(
                {
                    "url": url,
                    "size": revision.size,
                    "sha1": revision.sha1,
                    "mime": revision.mime_type,
                    "timestamp": revision.uploaded_at.isoformat(),
                    "user": revision.uploaded_by.username if revision.uploaded_by else "",
                    "revision": revision.pk,
                }
            )
        next_offset = offset + limit if has_more else None
        return rows, next_offset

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
            file_maps = render_file_maps(expanded)
            expanded = convert_markup(expanded, variant)
            # Both content models get the same render maps as the web UI:
            # file/thumbnail/media resolution, interwiki and red links.
            if main_slot.content_model == ContentModel.MARKDOWN:
                html = render_markdown_text(
                    expanded,
                    image_map=file_maps.images,
                    thumbnail_map=file_maps.thumbnails,
                    media_map=file_maps.media,
                    interwiki_map=interwiki_render_map(),
                    existing_titles=existing_render_titles(expanded),
                )
            else:
                html = render_wikitext(
                    expanded,
                    image_map=file_maps.images,
                    thumbnail_map=file_maps.thumbnails,
                    media_map=file_maps.media,
                    interwiki_map=interwiki_render_map(),
                    existing_titles=existing_render_titles(expanded),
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

    def _compare(self, request, values: dict) -> Response:
        """Compare two revisions and return a MediaWiki ``compare`` object.

        Each side accepts a revision id/slug (``fromrev``/``torev``) or a title
        whose current revision is used (``fromtitle``/``totitle``). The body is
        escaped HTML built from the shared slot-level diff service, so text
        content can never become markup.
        """
        from_revision = self._compare_side(request, values, "from")
        to_revision = self._compare_side(request, values, "to")
        diff = diff_revisions(from_revision, to_revision)
        body_parts: list[str] = []
        for role, slot in diff["slots"].items():
            body_parts.append(f"<h2>{escape(str(role))}</h2>")
            if slot.get("kind") == "text":
                body_parts.append(f"<pre>{escape(str(slot.get('unified', '')))}</pre>")
            elif slot.get("kind") == "semantic":
                body_parts.append(f"<pre>{escape(str(slot.get('diff', {})))}</pre>")
            else:
                body_parts.append(f"<p>{escape(str(slot.get('kind', 'changed')))}</p>")
        return Response(
            {
                "compare": {
                    "title": _full_title(
                        to_revision.page.primary_title, to_revision.page.namespace
                    ),
                    "fromtitle": _full_title(
                        from_revision.page.primary_title, from_revision.page.namespace
                    ),
                    "totitle": _full_title(
                        to_revision.page.primary_title, to_revision.page.namespace
                    ),
                    "fromrevid": from_revision.pk,
                    "torevid": to_revision.pk,
                    "body": "".join(body_parts) or "<p>No differences.</p>",
                }
            }
        )

    def _compare_side(self, request, values: dict, side: str):
        """Resolve and authorise one ``action=compare`` side."""
        revision_value = values.get(f"{side}rev", "").strip()
        revision: Revision | None
        if revision_value:
            revision = resolve_revision(revision_value)
        else:
            raw_title = values.get(f"{side}title") or values.get(f"{side}_title")
            if not raw_title:
                raise serializers.ValidationError(
                    {f"{side}rev": f"compare requires {side}rev or {side}title."}
                )
            title, namespace = _split_title(raw_title, values["namespace"])
            page = resolve_title(title, namespace).page
            revision = page.current_revision
            if revision is None:
                raise serializers.ValidationError("The page has no current revision.")
        assert revision is not None
        require(request.user, "read", revision.page)
        if revision.suppressed and not can_review_suppressed(request.user):
            raise RevisionNotFound(details={"revid": revision.pk})
        return revision

    def _expandtemplates(self, request, values: dict) -> Response:
        """Expand templates and parser functions in supplied wikitext."""
        require(request.user, "read")
        context_title = values.get("title") or values.get("page") or None
        expanded = expand_templates(
            values["text"],
            user=request.user,
            context_title=context_title,
        )
        return Response({"expandtemplates": {"wikitext": expanded}})

    def _purge(self, request, values: dict) -> Response:
        """Validate purge targets and return MediaWiki's success rows.

        Djanki has no server-side page render cache, so there is nothing to
        evict. The action still resolves and authorises each target and returns
        the standard ``purged`` marker, which keeps cache-purging clients working.
        """
        require(request.user, "read")
        rows: list[dict] = []
        raw_titles = [*values["titles"].split("|"), values.get("title") or ""]
        for raw_title in raw_titles:
            raw_title = raw_title.strip()
            if not raw_title:
                continue
            title, namespace = _split_title(raw_title, values["namespace"])
            try:
                page = resolve_title(title, namespace).page
            except PageNotFound:
                normalized = normalize_title(title, namespace)
                rows.append(
                    {
                        "ns": namespace,
                        "title": _full_title(normalized.display, namespace),
                        "missing": "",
                    }
                )
                continue
            require(request.user, "read", page)
            rows.append(
                {
                    "ns": page.namespace,
                    "title": _full_title(page.primary_title, page.namespace),
                    "purged": "",
                }
            )
        for page_id in values.get("pageids_set", []):
            page_record = Page.objects.filter(pk=page_id).first()
            if page_record is None:
                rows.append({"pageid": page_id, "missing": ""})
                continue
            require(request.user, "read", page_record)
            rows.append(
                {
                    "ns": page_record.namespace,
                    "title": _full_title(page_record.primary_title, page_record.namespace),
                    "purged": "",
                }
            )
        return Response({"purge": rows})

    def _paraminfo(self, values: dict) -> Response:
        """Return static metadata for the requested modules."""
        requested: list[str] = []
        for token in values["modules"].replace("|", ",").split(","):
            name = token.strip()
            if name and name not in requested:
                requested.append(name)
        unknown = [name for name in requested if name not in PARAMINFO_MODULES]
        if unknown:
            raise serializers.ValidationError({"modules": unknown})
        modules = [{"name": name, **PARAMINFO_MODULES[name]} for name in requested]
        return Response({"paraminfo": {"modules": modules}})

    def _help(self) -> Response:
        """Return static help text for the supported Action API subset."""
        return Response(
            {
                "help": {
                    "help": {
                        "root": "Djanki Action API compatibility endpoint.",
                        "modules": ("Use action=paraminfo&modules=<name> for module metadata."),
                        "authentication": (
                            "Send a session cookie, or an API token / bot password as "
                            "'Authorization: Token <key>'. Write actions require POST "
                            "and a CSRF token for session authentication."
                        ),
                        "description": (
                            "This endpoint implements a documented MediaWiki Action API "
                            "subset. Unknown actions, parameters and module names are "
                            "rejected rather than ignored."
                        ),
                    }
                }
            }
        )

    def _email_user(self, request, values: dict) -> Response:
        """Send one wiki-mediated email through the user email service."""
        if not request.user.is_authenticated:
            raise serializers.ValidationError("Sign in to send email.")
        target = WikiUser.objects.filter(
            username__iexact=values["target"].strip(), is_deleted=False
        ).first()
        if target is None:
            raise serializers.ValidationError({"target": "No such user."})
        send_user_email(
            sender=request.user,
            target=target,
            subject=values.get("subject", ""),
            body=values["text"],
        )
        return Response({"emailuser": {"result": "Success"}})

    def _meta_payload(self, request, values: dict) -> dict:
        """Return siteinfo, userinfo and/or session tokens metadata."""
        metas = values["meta_set"]
        payload: dict = {}
        if "siteinfo" in metas:
            require(request.user, "read")
            from django.conf import settings as django_settings

            from apps.core.models.page import Page
            from apps.core.models.site import SiteConfig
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
                    "case": definition["case"],
                    "*": definition["name"],
                    "aliases": list(definition["aliases"]),
                }
                for namespace_id, definition in namespace_registry().items()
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
        if "tokens" in metas:
            token = self._session_token(request)
            payload["tokens"] = {
                "csrf": token,
                "edit": token,
                "move": token,
                "delete": token,
                "undelete": token,
                "protect": token,
                "block": token,
                "unblock": token,
                "userrights": token,
                "watch": token,
                "patrol": token,
                "maniptags": token,
                "rollback": token,
                "emailuser": token,
                "options": token,
            }
        return payload

    def _session_token(self, request) -> str:
        """Return the session-bound CSRF token used for all token types.

        Djanki authenticates the request through its session or API credential
        classes and does not currently reject a missing ``token`` parameter, so
        these values are informational compatibility tokens tied to the caller's
        session rather than write authorisation.
        """
        http_request = getattr(request, "_request", request)
        return get_token(http_request)

    def _list_payload(self, request, values: dict) -> tuple[dict, dict[str, object]]:
        """Return the requested ``list`` modules and continuation tokens."""
        require(request.user, "read")
        modules = values["list_set"]
        payload: dict = {}
        continuation: dict[str, object] = {}
        if "categorymembers" in modules:
            rows, offset = self._category_members(
                request,
                values["cmtitle"],
                values["cmnamespace_set"],
                values["cmlimit"],
                values["cmcontinue"],
            )
            payload["categorymembers"] = rows
            if offset is not None:
                continuation["cmcontinue"] = offset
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
                start=values["rcstart"],
                end=values["rcend"],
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
                tag=values["uctag"],
                show=values["ucshow"],
                year=values["ucyear"],
                month=values["ucmonth"],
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
        return payload, continuation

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
            "categorization",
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
        start: str = "",
        end: str = "",
    ) -> tuple[list[dict], int | None]:
        """Return newest visible revisions and log rows in the MediaWiki shape.

        ``rctype`` selects ``revision``, ``log`` or the default ``all`` interleaved
        stream. ``rclogtype`` narrows log rows to one dedicated log and rejects an
        unknown type. ``rcshow``/``rchide`` accept the standard flags plus change-tag
        names; ``hidelog``/``log`` in the hidden set removes log rows, and
        ``categorization`` hides revisions whose main slot is unchanged.
        ``rcstart`` is the inclusive newer bound and ``rcend`` the inclusive older
        bound; either accepts an ISO-8601 timestamp or ``YYYY-MM-DD``. A shown tag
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
        try:
            upper_bound = parse_recent_changes_timestamp(start, end_of_day=True)
        except InvalidRecentChangesFilter as exc:
            raise serializers.ValidationError({"rcstart": str(exc)}) from exc
        try:
            lower_bound = parse_recent_changes_timestamp(end)
        except InvalidRecentChangesFilter as exc:
            raise serializers.ValidationError({"rcend": str(exc)}) from exc
        include_revisions = rctype in {"all", "revision"}
        hide_log = ("hidelog" in hidden or "log" in hidden) and "hidelog" not in shown
        include_logs = rctype in {"all", "log"} and not hide_log
        filters = RecentChangesFilters(
            since=lower_bound,
            until=upper_bound,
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
            hide_categorization="categorization" in hidden and "categorization" not in shown,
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
        *,
        tag: str = "",
        show: str = "",
        year: str = "",
        month: str = "",
    ) -> list[dict]:
        """Return one account's (or IP's) visible revisions.

        ``ucshow`` accepts the MediaWiki subset ``top`` (current revision of
        each page), ``minor`` (minor edits only) and ``!minor`` (hide minor
        edits). ``uctag`` filters by change tag, ``ucyear``/``ucmonth`` narrow
        to a calendar month and ``ucstart``/``ucend`` to an inclusive range.
        All rules come from the shared contribution service.
        """
        target = WikiUser.objects.filter(username__iexact=username).first()
        author_ip: str | None = None
        if target is None:
            try:
                author_ip = str(ipaddress.ip_address(username))
            except ValueError as exc:
                raise serializers.ValidationError({"ucuser": "No such user."}) from exc

        namespaces = self._namespace_filter(namespace)
        shows = self._split_flags(show)
        try:
            bounds_start, bounds_end = resolve_contribution_bounds(
                year=year,
                month=month,
                start=start,
                end=end,
            )
        except ValueError as exc:
            raise serializers.ValidationError({"ucstart": str(exc)}) from exc

        filters = ContributionFilters(
            namespace=namespaces[0] if len(namespaces) == 1 else None,
            tag=tag.strip(),
            hide_minor="!minor" in shows,
            minor_only="minor" in shows,
            top_only="top" in shows,
            start=bounds_start,
            end=bounds_end,
        )
        revisions = contributions_queryset(
            viewer=request.user,
            author=target,
            author_ip=author_ip,
            filters=filters,
        )
        if len(namespaces) > 1:
            revisions = revisions.filter(page__namespace__in=namespaces)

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

    def _allpages(
        self,
        request,
        limit: int,
        token: str,
        *,
        namespace: int | None = None,
        start: str = "",
    ) -> tuple[list[dict], str | None]:
        """Return active primary titles ordered by namespace and title.

        ``namespace`` and ``start`` support the generator's ``gapnamespace`` and
        ``gapfrom`` parameters; the list module leaves both unset and therefore
        spans every namespace.
        """
        bindings = TitleBinding.objects.filter(
            is_primary=True,
            released_at__isnull=True,
            page__is_deleted=False,
        ).select_related("page")
        if namespace is not None:
            bindings = bindings.filter(namespace=namespace)
        if start and not token:
            try:
                start_key = normalize_title(start, namespace).key
            except InvalidTitle as exc:
                raise serializers.ValidationError({"gapfrom": exc.message}) from exc
            bindings = bindings.filter(normalized_title__gte=start_key)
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

    def _category_members(
        self,
        request,
        category_title: str,
        namespaces: list[int],
        limit: int,
        offset: int,
    ) -> tuple[list[dict], int | None]:
        """Return active category members in the MediaWiki ``categorymembers`` shape.

        Membership is read from active ``property.CategoryBinding`` rows, so a
        move or rename is reflected without a rebuild. Rows are ordered by the
        effective sort key then page id; ``offset`` is an integer continuation
        into that stable order.
        """
        from apps.property.models import CategoryBinding

        raw_title, raw_namespace = _split_title(category_title, CATEGORY)
        namespace = raw_namespace if raw_namespace == CATEGORY else CATEGORY
        normalized = normalize_title(raw_title, namespace)
        queryset = (
            CategoryBinding.objects.filter(
                released_at__isnull=True,
                namespace=CATEGORY,
                normalized_title=normalized.key,
                page__is_deleted=False,
            )
            .select_related("page")
            .prefetch_related(active_primary_bindings_prefetch("page__title_bindings"))
        )
        if namespaces:
            queryset = queryset.filter(page__namespace__in=namespaces)
        if not can_view_deleted(request.user):
            queryset = queryset.filter(page__is_suppressed=False)
        if not can_review_suppressed(request.user):
            queryset = queryset.filter(
                Q(page__current_revision__isnull=True) | Q(page__current_revision__suppressed=False)
            )
        offset = max(0, offset)
        bindings = list(queryset.order_by("sort_key", "page_id")[offset : offset + limit + 1])
        has_more = len(bindings) > limit
        rows: list[dict] = []
        for binding in bindings[:limit]:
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
                    "sortkey": binding.sort_key,
                }
            )
        return rows, offset + limit if has_more else None

    def _search_list(
        self, request, query: str, limit: int, offset: int, namespaces: list[int]
    ) -> tuple[list[dict], int | None]:
        """Return search hits in the MediaWiki ``list=search`` shape.

        ``namespaces`` is the validated ``srnamespace`` filter and is applied on
        every page of an offset continuation, so clients must resend it alongside
        ``srcontinue``.
        """
        # The maintained Rust index answers when configured; otherwise, and
        # on service failure, the database projection does.
        remote = remote_search_documents(
            query=query,
            user=request.user,
            namespaces=namespaces or None,
            limit=limit + 1,
            offset=offset,
        )
        documents = (
            remote
            if remote is not None
            else list(
                search_documents(
                    query=query,
                    user=request.user,
                    namespaces=namespaces or None,
                )[offset : offset + limit + 1]
            )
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

    def _revisions(
        self, request, page, values: dict, *, allow_continuation: bool = True
    ) -> tuple[list[dict], str | None]:
        """Return requested revision properties with timestamp/direction paging.

        ``rvdir=older`` (default) walks newest first and ``newer`` walks oldest
        first. ``rvstart``/``rvend`` bound the walk by creation time. The
        ``rvcontinue`` token encodes the last row's timestamp and global revid so
        the next page is exact even when timestamps collide.
        """
        rvprops = values.get("rvprop_set", set())
        direction = values.get("rvdir", "older")
        revisions = page.revisions.filter(deleted=False).select_related("author")
        if not can_review_suppressed(request.user):
            revisions = revisions.exclude(suppressed=True)
        start = values.get("rvstart_at")
        end = values.get("rvend_at")
        if start is not None:
            revisions = revisions.filter(
                **{f"created_at__{'lte' if direction == 'older' else 'gte'}": start}
            )
        if end is not None:
            revisions = revisions.filter(
                **{f"created_at__{'gte' if direction == 'older' else 'lte'}": end}
            )
        token = values.get("rvcontinue", "") if allow_continuation else ""
        if token:
            timestamp_text, separator, revision_text = token.partition("|")
            parsed = parse_datetime(timestamp_text)
            if not separator or parsed is None or not revision_text.isdigit():
                raise serializers.ValidationError({"rvcontinue": "Invalid continuation token."})
            if timezone.is_naive(parsed):
                parsed = timezone.make_aware(parsed)
            if direction == "older":
                revisions = revisions.filter(
                    Q(created_at__lt=parsed) | Q(created_at=parsed, pk__lt=int(revision_text))
                )
            else:
                revisions = revisions.filter(
                    Q(created_at__gt=parsed) | Q(created_at=parsed, pk__gt=int(revision_text))
                )
        order = ("-created_at", "-pk") if direction == "older" else ("created_at", "pk")
        limit = values["rvlimit"]
        found = list(
            revisions.prefetch_related("slots__content", revision_tags_prefetch()).order_by(*order)[
                : limit + 1
            ]
        )
        has_more = len(found) > limit
        selected = found[:limit]
        rows: list[dict] = []
        for revision in selected:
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
                # ``contentmodel`` is reported in both format versions so a client
                # can see that a page's main slot is CSS, JS, JSON or text. Only
                # formatversion=2 moves the body from ``*`` to ``content``.
                row["contentmodel"] = (
                    main.content.content_model if main is not None else ContentModel.WIKITEXT
                )
                if values.get("formatversion") == 2:
                    row["content"] = main.content.data if main is not None else ""
                else:
                    row["*"] = main.content.data if main is not None else ""
            if "tags" in rvprops:
                row["tags"] = revision_tag_names(revision)
            rows.append(row)
        next_token = None
        if has_more and allow_continuation and selected:
            last = selected[-1]
            next_token = f"{last.created_at.isoformat()}|{last.pk}"
        return rows, next_token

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
                request_ip=client_ip(request._request),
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
            request_ip=client_ip(request._request),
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
            request_ip=client_ip(request._request),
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
            request_ip=client_ip(request._request),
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
