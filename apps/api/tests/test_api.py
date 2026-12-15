"""End-to-end API tests."""

import hashlib
from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.services.pages import create_page
from apps.user.models import Watch

pytestmark = pytest.mark.django_db


def test_page_detail_watcher_count_is_additive_and_read_gated(user, plain_user):
    """Detail responses add a watcher count; lists skip it and reads gate it."""
    from apps.user.services.watchlist import watch_page

    page = create_page(title="Watched API Page", main_content="x", author=user).value
    empty = create_page(title="Unwatched API Page", main_content="x", author=user).value
    # Page creation auto-watches for a user whose preference allows it.
    Watch.objects.filter(user=user).delete()
    watch_page(user=user, page=page)
    client = APIClient()
    client.force_authenticate(user=user)

    detail = client.get(f"/api/v1/pages/{page.pk}/")
    empty_detail = client.get(f"/api/v1/pages/{empty.pk}/")
    listing = client.get("/api/v1/pages/")

    assert detail.status_code == 200
    assert detail.data["watchers"] == 1
    assert empty_detail.data["watchers"] == 0
    assert all(row["watchers"] is None for row in listing.data["results"])

    reader = APIClient()
    reader.force_authenticate(user=plain_user)
    denied = reader.get(f"/api/v1/pages/{page.pk}/")
    assert denied.status_code == 403


def test_create_get_edit_and_conflict(api_client):
    """The basic write path round-trips and rejects stale edits."""
    created = api_client.post(
        "/api/v1/pages/",
        {"title": "API Page", "main": "Hello"},
        format="json",
    )
    assert created.status_code == 201
    data = created.data
    assert data["title"] == "API Page"
    page_id = data["id"]
    first_revid = data["current_revision"]["revid"]

    fetched = api_client.get(f"/api/v1/pages/{page_id}/")
    assert fetched.status_code == 200
    assert fetched.data["title"] == "API Page"

    edited = api_client.post(
        f"/api/v1/pages/{page_id}/edit",
        {"base_revid": first_revid, "main": "Hello again"},
        format="json",
    )
    assert edited.status_code == 200
    assert edited.data["revid"] != first_revid
    assert set(edited.data["slots"]) == {"main", "properties"}

    stale = api_client.post(
        f"/api/v1/pages/{page_id}/edit",
        {"base_revid": first_revid, "main": "Stale"},
        format="json",
    )
    assert stale.status_code == 409
    assert stale.data["error"]["code"] == "edit_conflict"


def test_title_and_slug_lookup(api_client):
    """Aliases resolve and readable slugs fetch the same revision."""
    created = api_client.post(
        "/api/v1/pages/",
        {
            "title": "Slug Page",
            "main": "Hello",
            "properties": {
                "schema": 1,
                "titles": {"primary": "Slug Page", "aliases": ["Slug"]},
            },
        },
        format="json",
    )
    page_id = created.data["id"]
    revid = created.data["current_revision"]["revid"]
    slug = created.data["current_revision"]["slug"]

    title = api_client.get("/api/v1/titles/?title=Slug")
    assert title.status_code == 200
    assert title.data["page_id"] == page_id
    assert title.data["is_alias"] is True

    by_slug = api_client.get(f"/api/v1/revisions/{slug}/")
    assert by_slug.status_code == 200
    assert by_slug.data["revid"] == revid
    assert by_slug.data["size"] == len(b"Hello")
    assert by_slug.data["sha1"] == hashlib.sha1(b"Hello").hexdigest()


def test_recent_changes_lists_brief_revisions_newest_first(api_client):
    """The feed exposes the latest visible revisions without their slot content."""
    created = api_client.post(
        "/api/v1/pages/",
        {"title": "Recent Changes Page", "main": "First"},
        format="json",
    )
    page_id = created.data["id"]
    first_revid = created.data["current_revision"]["revid"]
    edited = api_client.post(
        f"/api/v1/pages/{page_id}/edit",
        {"base_revid": first_revid, "main": "Second"},
        format="json",
    )
    assert edited.status_code == 200

    response = api_client.get("/api/v1/recent-changes/")

    assert response.status_code == 200
    results = response.data["results"]
    assert [item["revid"] for item in results[:2]] == [
        edited.data["revid"],
        first_revid,
    ]
    assert "slots" not in results[0]


def test_mediawiki_query_and_edit_actions_use_core_services(api_client):
    """The compatibility adapter queries and edits through the domain services."""
    created = api_client.post(
        "/api/v1/pages/",
        {"title": "Compat Page", "main": "Before", "content_model": "wikitext"},
        format="json",
    )
    page_id = created.data["id"]
    first_revid = created.data["current_revision"]["revid"]

    query = api_client.get("/api.php", {"action": "query", "title": "Compat Page"})
    assert query.status_code == 200
    assert query.data["query"]["pages"][str(page_id)]["lastrevid"] == first_revid

    edited = api_client.post(
        "/api.php",
        {
            "action": "edit",
            "title": "Compat Page",
            "text": "After",
            "baserevid": first_revid,
        },
        format="json",
    )
    assert edited.status_code == 200
    assert edited.data["edit"]["result"] == "Success"
    assert edited.data["edit"]["oldrevid"] == first_revid


def test_mediawiki_move_action_uses_core_move_service(api_client):
    """The compatibility move action preserves the normal revision contract."""
    created = api_client.post(
        "/api/v1/pages/",
        {"title": "Compat Move Source", "main": "Contents"},
        format="json",
    )
    page_id = created.data["id"]
    first_revid = created.data["current_revision"]["revid"]

    moved = api_client.post(
        "/api.php",
        {
            "action": "move",
            "from": "Compat Move Source",
            "to": "Compat Move Target",
            "baserevid": first_revid,
        },
        format="json",
    )

    assert moved.status_code == 200
    assert moved.data["move"]["pageid"] == page_id
    assert moved.data["move"]["to"] == "Compat Move Target"


def test_mediawiki_title_prefix_resolves_registered_namespace(api_client):
    """MediaWiki-style namespace prefixes resolve to the matching page namespace."""
    created = api_client.post(
        "/api/v1/pages/",
        {"title": "Compat User Page", "namespace": 2, "main": "Profile"},
        format="json",
    )
    page_id = created.data["id"]

    response = api_client.get(
        "/api.php",
        {"action": "query", "title": "User:Compat_User_Page"},
    )

    assert response.status_code == 200
    page = response.data["query"]["pages"][str(page_id)]
    assert page["ns"] == 2
    assert page["title"] == "User:Compat User Page"


def test_mediawiki_alias_title_canonicalizes_to_djanki(api_client):
    """The legacy MediaWiki prefix resolves to namespace 8 and displays as Djanki."""
    created = api_client.post(
        "/api/v1/pages/",
        {"title": "Djanki:Compat Alias", "namespace": 8, "main": "Text"},
        format="json",
    )
    assert created.status_code == 201
    page_id = created.data["id"]

    response = api_client.get(
        "/api.php",
        {"action": "query", "title": "MediaWiki:Compat_Alias"},
    )

    assert response.status_code == 200
    page = response.data["query"]["pages"][str(page_id)]
    assert page["ns"] == 8
    assert page["title"] == "Djanki:Compat Alias"


def test_mediawiki_query_revisions_returns_history(api_client):
    """``prop=revisions`` returns the requested revision properties, newest first."""
    created = api_client.post(
        "/api/v1/pages/",
        {"title": "Compat History", "main": "One", "content_model": "wikitext"},
        format="json",
    )
    first_revid = created.data["current_revision"]["revid"]
    edited = api_client.post(
        "/api.php",
        {
            "action": "edit",
            "title": "Compat History",
            "text": "Two",
            "baserevid": first_revid,
            "comment": "second edit",
        },
        format="json",
    )
    second_revid = edited.data["edit"]["newrevid"]

    response = api_client.get(
        "/api.php",
        {
            "action": "query",
            "title": "Compat History",
            "prop": "info|revisions",
            "rvlimit": 2,
            "rvprop": "ids|timestamp|user|comment|size|flags|content",
        },
    )

    assert response.status_code == 200
    page = response.data["query"]["pages"][str(created.data["id"])]
    revisions = page["revisions"]
    assert [row["revid"] for row in revisions] == [second_revid, first_revid]
    assert revisions[0]["parentid"] == first_revid
    assert revisions[0]["comment"] == "second edit"
    assert revisions[0]["*"] == "Two"
    assert revisions[0]["size"] == len("Two")
    assert revisions[0]["timestamp"]
    assert "user" in revisions[0]


def test_mediawiki_query_revisions_honours_rvprop_selection(api_client):
    """A narrow ``rvprop`` returns only the requested fields."""
    api_client.post(
        "/api/v1/pages/",
        {"title": "Compat Narrow", "main": "Text"},
        format="json",
    )

    response = api_client.get(
        "/api.php",
        {
            "action": "query",
            "title": "Compat Narrow",
            "prop": "revisions",
            "rvprop": "ids",
        },
    )

    assert response.status_code == 200
    row = response.data["query"]["pages"][list(response.data["query"]["pages"])[0]]["revisions"][0]
    assert set(row) == {"revid", "parentid"}


def test_mediawiki_parse_action_renders_html(api_client):
    """``action=parse`` returns the rendered current revision with metadata."""
    created = api_client.post(
        "/api/v1/pages/",
        {
            "title": "Compat Parse",
            "main": "== History ==\nSee [[Other]]",
            "content_model": "wikitext",
        },
        format="json",
    )

    response = api_client.get(
        "/api.php",
        {"action": "parse", "page": "Compat_Parse"},
    )

    assert response.status_code == 200
    parsed = response.data["parse"]
    assert parsed["pageid"] == created.data["id"]
    assert parsed["revid"] == created.data["current_revision"]["revid"]
    assert parsed["title"] == "Compat Parse"
    assert "<h2" in parsed["text"]["*"] and ">History</h2>" in parsed["text"]["*"]
    assert 'href="/wiki/Other"' in parsed["text"]["*"] and ">Other</a>" in parsed["text"]["*"]


def test_mediawiki_parse_markdown_carries_render_maps(api_client, user):
    """Markdown ``action=parse`` gets red links and interwiki like the web UI."""
    from apps.core.services.interwiki import add_interwiki_prefix

    add_interwiki_prefix(
        prefix="w",
        url_template="https://en.wikipedia.org/wiki/$1",
        actor=user,
    )
    api_client.post(
        "/api/v1/pages/",
        {
            "title": "Compat Parse Markdown",
            "main": "See [[Missing Page]] and [[w:Foo|Wikipedia]].",
            "content_model": "markdown",
        },
        format="json",
    )

    response = api_client.get(
        "/api.php",
        {"action": "parse", "page": "Compat_Parse_Markdown"},
    )

    assert response.status_code == 200
    html = response.data["parse"]["text"]["*"]
    assert '<a class="new" href="/wiki/Missing_Page">Missing Page</a>' in html
    assert (
        '<a class="external" rel="nofollow" '
        'href="https://en.wikipedia.org/wiki/Foo">Wikipedia</a>'
    ) in html


def test_mediawiki_parse_requires_a_page(api_client):
    """Parsing without page or title is an explicit MediaWiki badvalue error."""
    response = api_client.get("/api.php", {"action": "parse"})

    assert response.status_code == 200
    error = response.data["error"]
    assert error["code"] == "badvalue"
    assert error["djanki_code"] == "validation_error"
    assert "page" in error["details"]


def test_mediawiki_parse_enforces_read_permission(user):
    """An anonymous parse follows the site's read policy."""
    from apps.core.models.site import SiteConfig
    from tests.factories import make_page

    make_page(title="Private Parse", main="Secret", author=user)
    config = SiteConfig.get_solo()
    config.anonymous_read = False
    config.save(update_fields=["anonymous_read"])

    response = APIClient().get("/api.php", {"action": "parse", "page": "Private Parse"})

    assert response.status_code == 200
    assert response.data["error"]["code"] == "permissiondenied"
    assert response.data["error"]["djanki_code"] == "permission_denied"


def test_mediawiki_upload_action(api_client, settings, tmp_path):
    """Multipart uploads go through the file service."""
    settings.MEDIA_ROOT = str(tmp_path)
    from django.core.files.uploadedfile import SimpleUploadedFile

    upload = SimpleUploadedFile("compat.txt", b"hello world", content_type="text/plain")

    response = api_client.post(
        "/api.php",
        {
            "action": "upload",
            "filename": "Compat File.txt",
            "file": upload,
            "comment": "first upload",
        },
        format="multipart",
    )

    assert response.status_code == 200
    assert response.data["upload"]["result"] == "Success"
    assert response.data["upload"]["filename"] == "Compat File.txt"
    assert response.data["upload"]["size"] == len(b"hello world")


def test_mediawiki_upload_requires_a_file_and_post(api_client):
    """Upload without a file, or over GET, is rejected with HTTP 200 errors."""
    missing = api_client.post(
        "/api.php", {"action": "upload", "filename": "Missing.txt"}, format="json"
    )
    get_request = api_client.get("/api.php", {"action": "upload", "filename": "Missing.txt"})

    assert missing.status_code == 200
    assert missing.data["error"]["code"] == "badvalue"
    assert "file" in missing.data["error"]["details"]
    assert get_request.status_code == 200
    assert get_request.data["error"]["code"] == "badvalue"


def test_mediawiki_protect_action(api_client):
    """Protect parses MediaWiki protection pairs and calls the core service."""
    created = api_client.post(
        "/api/v1/pages/", {"title": "Compat Protect", "main": "Text"}, format="json"
    )

    response = api_client.post(
        "/api.php",
        {
            "action": "protect",
            "title": "Compat Protect",
            "protections": "edit=sysop|move=autoconfirmed",
            "expiry": "infinite",
            "reason": "vandalism",
        },
        format="json",
    )

    assert response.status_code == 200
    assert response.data["protect"]["title"] == "Compat Protect"
    assert response.data["protect"]["expiry"] == "infinite"

    from apps.core.models.page import Page

    page = Page.objects.get(pk=created.data["id"])
    assert page.protection_level("edit") == "sysop"
    assert page.protection_level("move") == "autoconfirmed"


def test_mediawiki_protect_validation_is_explicit(api_client):
    """Malformed protections, bad levels and bad expiry are 400s."""
    api_client.post("/api/v1/pages/", {"title": "Compat Protect Bad", "main": "T"}, format="json")
    common = {"action": "protect", "title": "Compat Protect Bad"}

    malformed = api_client.post("/api.php", {**common, "protections": "edit"}, format="json")
    bad_level = api_client.post("/api.php", {**common, "protections": "edit=admin"}, format="json")
    bad_expiry = api_client.post(
        "/api.php",
        {**common, "protections": "edit=sysop", "expiry": "tomorrow"},
        format="json",
    )
    get_request = api_client.get("/api.php", common)

    assert malformed.status_code == 200
    assert malformed.data["error"]["code"] == "badvalue"
    assert "protections" in malformed.data["error"]["details"]
    assert bad_level.status_code == 200
    assert bad_expiry.status_code == 200
    assert "expiry" in bad_expiry.data["error"]["details"]
    assert get_request.status_code == 200


def test_mediawiki_delete_and_undelete_actions(api_client):
    """Delete and undelete translate to the core lifecycle services."""
    created = api_client.post(
        "/api/v1/pages/", {"title": "Compat Delete", "main": "Text"}, format="json"
    )
    page_id = created.data["id"]

    deleted = api_client.post(
        "/api.php",
        {"action": "delete", "title": "Compat Delete", "reason": "cleanup"},
        format="json",
    )
    assert deleted.status_code == 200
    assert deleted.data["delete"]["title"] == "Compat Delete"
    assert deleted.data["delete"]["reason"] == "cleanup"

    from apps.core.models.page import Page

    assert Page.objects.get(pk=page_id).is_deleted is True

    undeleted = api_client.post(
        "/api.php",
        {"action": "undelete", "title": "Compat Delete", "reason": "restore"},
        format="json",
    )
    assert undeleted.status_code == 200
    assert undeleted.data["undelete"]["title"] == "Compat Delete"
    assert Page.objects.get(pk=page_id).is_deleted is False


def test_mediawiki_delete_requires_post_and_permission(plain_user, user, api_client):
    """Destructive actions are POST-only and permission-checked by the service."""
    create_page(title="Compat Protected Delete", main_content="Text", author=user)
    get_response = api_client.get(
        "/api.php", {"action": "delete", "title": "Compat Protected Delete"}
    )

    reader = APIClient()
    reader.force_authenticate(user=plain_user)
    post_response = reader.post(
        "/api.php",
        {"action": "delete", "title": "Compat Protected Delete"},
        format="json",
    )

    assert get_response.status_code == 200
    assert get_response.data["error"]["code"] == "badvalue"
    assert post_response.status_code == 200
    assert post_response.data["error"]["code"] == "permissiondenied"
    assert post_response.data["error"]["djanki_code"] == "permission_denied"


def test_mediawiki_query_categories_and_links(api_client):
    """``prop=categories|links`` projects properties and parsed link targets."""
    created = api_client.post(
        "/api/v1/pages/",
        {
            "title": "Compat Projection",
            "main": "See [[Other Page]] and [[User:Alice#top]] and [[Other Page|again]]",
            "properties": {
                "schema": 1,
                "titles": {"primary": "Compat Projection", "aliases": []},
                "categories": ["Science", "Category:History"],
                "infobox": {},
            },
        },
        format="json",
    )

    response = api_client.get(
        "/api.php",
        {
            "action": "query",
            "title": "Compat Projection",
            "prop": "categories|links",
        },
    )

    assert response.status_code == 200
    page = response.data["query"]["pages"][str(created.data["id"])]
    assert page["categories"] == [
        {"ns": 14, "title": "Category:Science", "sortkey": "Compat Projection"},
        {"ns": 14, "title": "Category:History", "sortkey": "Compat Projection"},
    ]
    assert page["links"] == [
        {"ns": 0, "title": "Other Page"},
        {"ns": 2, "title": "User:Alice"},
    ]


def test_mediawiki_prop_imageinfo(user, api_client, settings, tmp_path):
    """``prop=imageinfo`` returns File metadata and a missing marker."""
    settings.MEDIA_ROOT = str(tmp_path)
    from django.core.files.uploadedfile import SimpleUploadedFile

    from apps.file.services.files import upload_file

    upload_file(
        uploaded_file=SimpleUploadedFile("Info.txt", b"metadata"),
        author=user,
    )

    response = api_client.get(
        "/api.php",
        {"action": "query", "title": "File:Info.txt", "prop": "imageinfo"},
    )
    missing = api_client.get(
        "/api.php",
        {"action": "query", "title": "File:Missing.png", "prop": "imageinfo"},
    )

    assert response.status_code == 200
    page = next(iter(response.data["query"]["pages"].values()))
    assert page["title"] == "File:Info.txt"
    assert page["imagerepository"] == "local"
    info = page["imageinfo"][0]
    assert info["size"] == len(b"metadata")
    assert info["mime"] == "text/plain"
    assert info["sha1"]
    assert info["url"].startswith("/api/v1/files/")

    assert missing.status_code == 200
    missing_page = missing.data["query"]["pages"]["-1"]
    assert missing_page["missing"] == ""


def test_mediawiki_list_allimages(user, api_client, settings, tmp_path):
    """``list=allimages`` lists file records with continuation."""
    settings.MEDIA_ROOT = str(tmp_path)
    from django.core.files.uploadedfile import SimpleUploadedFile

    from apps.file.services.files import upload_file

    for name in ("A.txt", "B.txt", "C.txt"):
        upload_file(
            uploaded_file=SimpleUploadedFile(name, b"content"),
            author=user,
        )

    first = api_client.get("/api.php", {"action": "query", "list": "allimages", "ailimit": 2})
    token = first.data["continue"]["aicontinue"]
    second = api_client.get(
        "/api.php",
        {
            "action": "query",
            "list": "allimages",
            "ailimit": 2,
            "aicontinue": token,
        },
    )

    assert [row["name"] for row in first.data["query"]["allimages"]] == ["A.txt", "B.txt"]
    assert first.data["query"]["allimages"][0]["url"].startswith("/api/v1/files/")
    assert first.data["query"]["allimages"][0]["title"] == "File:A.txt"
    assert [row["name"] for row in second.data["query"]["allimages"]] == ["C.txt"]
    assert "continue" not in second.data


def test_mediawiki_prop_info_inprop(user, api_client):
    """``inprop`` adds URLs, protection rows and the watcher count."""
    from apps.core.services.protection import protect_page
    from apps.user.services.watchlist import watch_page

    created = api_client.post(
        "/api/v1/pages/", {"title": "Compat Info", "main": "Text"}, format="json"
    )
    page_id = created.data["id"]
    revision_id = created.data["current_revision"]["revid"]
    protect_page(
        page_id=page_id,
        author=user,
        protection={"edit": "sysop"},
        base_revid=revision_id,
        reason="test",
    )
    from apps.core.models.page import Page

    watch_page(user=user, page=Page.objects.get(pk=page_id))

    response = api_client.get(
        "/api.php",
        {
            "action": "query",
            "title": "Compat Info",
            "prop": "info",
            "inprop": "url|protection|watchers",
        },
    )
    unknown = api_client.get(
        "/api.php",
        {"action": "query", "title": "Compat Info", "inprop": "notarealprop"},
    )

    assert response.status_code == 200
    page = response.data["query"]["pages"][str(page_id)]
    assert page["fullurl"] == "/wiki/Compat%20Info"
    assert page["editurl"] == "/wiki/Compat%20Info?action=edit"
    assert page["protection"] == [{"type": "edit", "level": "sysop", "expiry": "infinite"}]
    assert page["watchers"] == 1
    assert unknown.status_code == 200
    assert unknown.data["error"]["code"] == "badvalue"
    assert "inprop" in unknown.data["error"]["details"]


def test_mediawiki_prop_fileusage(user, api_client, settings, tmp_path):
    """``prop=fileusage`` lists visible pages whose current revision uses a file."""
    settings.MEDIA_ROOT = str(tmp_path)
    from django.core.files.uploadedfile import SimpleUploadedFile

    from apps.core.services.pages import suppress_revision
    from apps.file.services.files import upload_file

    upload_file(uploaded_file=SimpleUploadedFile("Used.txt", b"content"), author=user)
    created = api_client.post(
        "/api/v1/pages/",
        {"title": "File User", "main": "[[File:Used.txt]]"},
        format="json",
    )

    response = api_client.get(
        "/api.php",
        {"action": "query", "title": "File:Used.txt", "prop": "fileusage"},
    )
    assert response.status_code == 200
    payload = next(iter(response.data["query"]["pages"].values()))
    assert payload["fileusage"] == [{"pageid": created.data["id"], "ns": 0, "title": "File User"}]

    from apps.core.models.page import Page

    page = Page.objects.get(pk=created.data["id"])
    revision_id = page.current_revision_id
    assert revision_id is not None
    suppress_revision(revision_id=revision_id, author=user, suppressed=True)

    anonymous = APIClient().get(
        "/api.php",
        {"action": "query", "title": "File:Used.txt", "prop": "fileusage"},
    )
    anonymous_payload = next(iter(anonymous.data["query"]["pages"].values()))
    assert anonymous_payload["fileusage"] == []


def test_mediawiki_query_prop_images(api_client):
    """``prop=images`` returns unique file links as File-namespace titles."""
    created = api_client.post(
        "/api/v1/pages/",
        {
            "title": "Compat Images",
            "main": "[[File:Photo.jpg|thumb]] [[Image:Other.png]] [[File:Photo.jpg]]",
        },
        format="json",
    )

    response = api_client.get(
        "/api.php",
        {"action": "query", "title": "Compat Images", "prop": "images"},
    )

    assert response.status_code == 200
    page = response.data["query"]["pages"][str(created.data["id"])]
    assert page["images"] == [
        {"ns": 6, "title": "File:Photo.jpg"},
        {"ns": 6, "title": "File:Other.png"},
    ]


def test_mediawiki_query_list_allpages_orders_titles(api_client):
    """``list=allpages`` returns active primary titles in title order."""
    api_client.post("/api/v1/pages/", {"title": "Zeta Page", "main": "Z"}, format="json")
    api_client.post("/api/v1/pages/", {"title": "Alpha Page", "main": "A"}, format="json")

    response = api_client.get("/api.php", {"action": "query", "list": "allpages"})

    assert response.status_code == 200
    titles = [row["title"] for row in response.data["query"]["allpages"]]
    assert titles == ["Alpha Page", "Zeta Page"]


def test_category_and_title_listings_hide_suppressed_current_revisions(user, api_client):
    """Category and title-binding listings mirror the read suppression gate."""
    from apps.core.services.pages import suppress_revision

    page = create_page(
        title="Suppressed Member",
        main_content="Text",
        author=user,
        properties={
            "schema": 1,
            "titles": {"primary": "Suppressed Member", "aliases": []},
            "categories": ["Test Category"],
            "infobox": {},
        },
    ).value
    revision_id = page.current_revision_id
    assert revision_id is not None
    suppress_revision(revision_id=revision_id, author=user, suppressed=True)

    anonymous = APIClient()
    members = anonymous.get("/api/v1/categories/members/", {"title": "Category:Test Category"})
    bindings = anonymous.get("/api/v1/titles/bindings/", {"title": "Suppressed Member"})
    reviewer_members = api_client.get(
        "/api/v1/categories/members/", {"title": "Category:Test Category"}
    )

    assert page.pk not in [row["page_id"] for row in members.data["results"]]
    assert page.pk not in [row["page_id"] for row in bindings.data["results"]]
    assert page.pk in [row["page_id"] for row in reviewer_members.data["results"]]


def test_page_list_hides_pages_with_suppressed_current_revisions(user, api_client):
    """Listing visibility mirrors the read check for revision suppression."""
    from apps.core.services.pages import suppress_revision

    page = create_page(title="Hidden Listing", main_content="Secret", author=user).value
    revision_id = page.current_revision_id
    assert revision_id is not None
    suppress_revision(revision_id=revision_id, author=user, suppressed=True)

    anonymous = APIClient().get("/api/v1/pages/")
    reviewer = api_client.get("/api/v1/pages/")

    anonymous_ids = [row["id"] for row in anonymous.data["results"]]
    reviewer_ids = [row["id"] for row in reviewer.data["results"]]
    assert page.pk not in anonymous_ids
    assert page.pk in reviewer_ids


def test_mediawiki_allpages_hides_suppressed_current_revisions(user, api_client):
    """Revision suppression is not leaked through the allpages module."""
    from apps.core.services.pages import suppress_revision

    page = create_page(title="Suppressed Allpages", main_content="Secret", author=user).value
    revision_id = page.current_revision_id
    assert revision_id is not None
    suppress_revision(revision_id=revision_id, author=user, suppressed=True)

    anonymous = APIClient().get("/api.php", {"action": "query", "list": "allpages"})
    reviewer = api_client.get("/api.php", {"action": "query", "list": "allpages"})

    anonymous_titles = [row["title"] for row in anonymous.data["query"]["allpages"]]
    reviewer_titles = [row["title"] for row in reviewer.data["query"]["allpages"]]
    assert "Suppressed Allpages" not in anonymous_titles
    assert "Suppressed Allpages" in reviewer_titles


def test_mediawiki_query_list_logevents(user, api_client):
    """``list=logevents`` exposes operation-log entries by MediaWiki type."""
    from apps.core.services.pages import create_page, delete_page

    page = create_page(title="Log Page", main_content="Text", author=user).value
    revision_id = page.current_revision_id
    assert revision_id is not None
    delete_page(page_id=page.pk, author=user, base_revid=revision_id)

    response = api_client.get(
        "/api.php",
        {"action": "query", "list": "logevents", "letype": "delete"},
    )

    assert response.status_code == 200
    rows = response.data["query"]["logevents"]
    row = next(entry for entry in rows if entry["title"] == "Log Page")
    assert row["type"] == "delete"
    assert row["action"] == "delete"
    assert row["user"] == user.username
    assert row["logid"] > 0
    assert row["timestamp"]


def test_mediawiki_query_list_logevents_rejects_unknown_types(api_client):
    """Unknown log types are explicit validation errors."""
    response = api_client.get(
        "/api.php",
        {"action": "query", "list": "logevents", "letype": "nonsense"},
    )

    assert response.status_code == 200
    assert response.data["error"]["code"] == "badvalue"
    assert "letype" in response.data["error"]["details"]


def test_mediawiki_query_list_prefixsearch(api_client):
    """``list=prefixsearch`` matches active titles by normalized prefix."""
    for title in ("Alpha Two", "Alpha One", "Beta Page"):
        api_client.post("/api/v1/pages/", {"title": title, "main": "Text"}, format="json")

    response = api_client.get(
        "/api.php",
        {"action": "query", "list": "prefixsearch", "pssearch": "alpha"},
    )

    assert response.status_code == 200
    assert [row["title"] for row in response.data["query"]["prefixsearch"]] == [
        "Alpha One",
        "Alpha Two",
    ]


def test_mediawiki_query_list_prefixsearch_requires_a_term(api_client):
    """Prefix search without a term is an explicit validation error."""
    response = api_client.get("/api.php", {"action": "query", "list": "prefixsearch"})

    assert response.status_code == 200
    assert response.data["error"]["code"] == "badvalue"
    assert "pssearch" in response.data["error"]["details"]


def test_mediawiki_query_list_recentchanges(api_client):
    """``list=recentchanges`` returns newest-first edit rows."""
    created = api_client.post(
        "/api/v1/pages/",
        {"title": "Recent Compat", "main": "One", "content_model": "wikitext"},
        format="json",
    )
    first_revid = created.data["current_revision"]["revid"]
    edited = api_client.post(
        "/api.php",
        {
            "action": "edit",
            "title": "Recent Compat",
            "text": "Two",
            "baserevid": first_revid,
            "comment": "second",
        },
        format="json",
    )
    second_revid = edited.data["edit"]["newrevid"]

    response = api_client.get(
        "/api.php",
        {"action": "query", "list": "recentchanges", "rclimit": 2},
    )

    assert response.status_code == 200
    rows = response.data["query"]["recentchanges"]
    assert [row["revid"] for row in rows] == [second_revid, first_revid]
    assert rows[0]["type"] == "edit"
    assert rows[0]["pageid"] == created.data["id"]
    assert rows[0]["title"] == "Recent Compat"
    assert rows[0]["old_revid"] == first_revid
    assert rows[0]["comment"] == "second"
    assert rows[0]["timestamp"]
    assert rows[0]["minor"] is False


def test_mediawiki_allpages_continuation_round_trips(api_client):
    """``apcontinue`` returns the next page of titles and stops when exhausted."""
    for title in ("Alpha Page", "Bravo Page", "Charlie Page"):
        api_client.post("/api/v1/pages/", {"title": title, "main": "Text"}, format="json")

    first = api_client.get("/api.php", {"action": "query", "list": "allpages", "aplimit": 2})
    token = first.data["continue"]["apcontinue"]
    assert first.data["continue"]["continue"] == "||"
    assert len(first.data["query"]["allpages"]) == 2

    second = api_client.get(
        "/api.php",
        {
            "action": "query",
            "list": "allpages",
            "aplimit": 2,
            "apcontinue": token,
            "continue": "||",
        },
    )

    assert second.status_code == 200
    assert [row["title"] for row in second.data["query"]["allpages"]] == ["Charlie Page"]
    assert "continue" not in second.data


def test_mediawiki_search_continuation_round_trips(api_client):
    """``srcontinue`` pages through search hits by offset."""
    for title in ("Search One", "Search Two", "Search Three"):
        api_client.post(
            "/api/v1/pages/",
            {"title": title, "main": "shared lighthouse text"},
            format="json",
        )

    first = api_client.get(
        "/api.php",
        {"action": "query", "list": "search", "srsearch": "lighthouse", "srlimit": 2},
    )
    second = api_client.get(
        "/api.php",
        {
            "action": "query",
            "list": "search",
            "srsearch": "lighthouse",
            "srlimit": 2,
            "srcontinue": first.data["continue"]["srcontinue"],
        },
    )

    assert len(first.data["query"]["search"]) == 2
    assert len(second.data["query"]["search"]) == 1
    assert "continue" not in second.data


def test_mediawiki_query_list_search_uses_the_search_service(api_client):
    """``list=search`` returns page hits with snippets."""
    created = api_client.post(
        "/api/v1/pages/",
        {"title": "Searchable Compat", "main": "A lighthouse stands here"},
        format="json",
    )

    response = api_client.get(
        "/api.php",
        {"action": "query", "list": "search", "srsearch": "lighthouse"},
    )

    assert response.status_code == 200
    hit = response.data["query"]["search"][0]
    assert hit["pageid"] == created.data["id"]
    assert hit["title"] == "Searchable Compat"
    assert "lighthouse" in hit["snippet"]


def test_search_api_filters_by_namespace_and_validates(api_client):
    """REST search accepts comma-separated namespace ids and rejects unknown ones."""
    main = api_client.post(
        "/api/v1/pages/",
        {"title": "Namespace API main", "main": "namespace api token"},
        format="json",
    ).data["id"]
    template = api_client.post(
        "/api/v1/pages/",
        {"title": "Template:Namespace API template", "main": "namespace api token"},
        format="json",
    ).data["id"]

    unfiltered = api_client.get("/api/v1/search/", {"q": "namespace api token"})
    filtered = api_client.get(
        "/api/v1/search/",
        {"q": "namespace api token", "namespace": "10"},
    )
    invalid = api_client.get("/api/v1/search/", {"q": "token", "namespace": "abc"})
    unknown = api_client.get("/api/v1/search/", {"q": "token", "namespace": "999"})

    assert {row["page_id"] for row in unfiltered.data["results"]} == {main, template}
    assert [row["page_id"] for row in filtered.data["results"]] == [template]
    assert invalid.status_code == 400
    assert "namespace" in invalid.data["error"]["details"]
    assert unknown.status_code == 400
    assert "namespace" in unknown.data["error"]["details"]


def test_search_suggestions_api_returns_close_titles(api_client):
    """The suggestions endpoint returns close titles with page URLs."""
    api_client.post(
        "/api/v1/pages/",
        {"title": "Lighthouse keeper", "main": "A title page"},
        format="json",
    )

    response = api_client.get(
        "/api/v1/search/suggestions/",
        {"q": "Lighthous keeper"},
    )

    assert response.status_code == 200
    assert response.data["query"] == "Lighthous keeper"
    suggestion = response.data["suggestions"][0]
    assert suggestion["title"] == "Lighthouse keeper"
    assert suggestion["url"].endswith("/wiki/Lighthouse%20keeper")


def test_mediawiki_search_filters_by_namespace(api_client):
    """``srnamespace`` restricts hits and rejects unknown namespace ids."""
    api_client.post(
        "/api/v1/pages/",
        {"title": "Namespace search main", "main": "namespace search token"},
        format="json",
    )
    template = api_client.post(
        "/api/v1/pages/",
        {"title": "Template:Namespace search template", "main": "namespace search token"},
        format="json",
    ).data["id"]

    filtered = api_client.get(
        "/api.php",
        {
            "action": "query",
            "list": "search",
            "srsearch": "namespace search token",
            "srnamespace": "10",
        },
    )
    invalid = api_client.get(
        "/api.php",
        {
            "action": "query",
            "list": "search",
            "srsearch": "token",
            "srnamespace": "abc",
        },
    )
    unknown = api_client.get(
        "/api.php",
        {
            "action": "query",
            "list": "search",
            "srsearch": "token",
            "srnamespace": "999",
        },
    )

    rows = filtered.data["query"]["search"]
    assert [row["pageid"] for row in rows] == [template]
    assert rows[0]["ns"] == 10
    assert invalid.status_code == 200
    assert invalid.data["error"]["code"] == "badvalue"
    assert "srnamespace" in invalid.data["error"]["details"]
    assert unknown.status_code == 200
    assert unknown.data["error"]["code"] == "badvalue"
    assert "srnamespace" in unknown.data["error"]["details"]


def test_mediawiki_search_continuation_keeps_namespace(api_client):
    """Each continuation page reapplies the validated ``srnamespace`` filter."""
    for title in ("Template:Ns One", "Template:Ns Two", "Template:Ns Three"):
        api_client.post(
            "/api/v1/pages/",
            {"title": title, "main": "namespace continuation token"},
            format="json",
        )
    api_client.post(
        "/api/v1/pages/",
        {"title": "Namespace continuation main", "main": "namespace continuation token"},
        format="json",
    )

    first = api_client.get(
        "/api.php",
        {
            "action": "query",
            "list": "search",
            "srsearch": "namespace continuation token",
            "srnamespace": "10",
            "srlimit": 2,
        },
    )
    second = api_client.get(
        "/api.php",
        {
            "action": "query",
            "list": "search",
            "srsearch": "namespace continuation token",
            "srnamespace": "10",
            "srlimit": 2,
            "srcontinue": first.data["continue"]["srcontinue"],
        },
    )

    rows = first.data["query"]["search"] + second.data["query"]["search"]
    assert len(rows) == 3
    assert {row["ns"] for row in rows} == {10}
    assert "continue" not in second.data


def test_mediawiki_opensearch_returns_mediawiki_shape(api_client):
    """``action=opensearch`` returns ``[query, titles, descriptions, urls]``."""
    api_client.post(
        "/api/v1/pages/",
        {
            "title": "Open Search Lighthouse",
            "main": "An opensearch lighthouse body",
        },
        format="json",
    )
    api_client.post(
        "/api/v1/pages/",
        {
            "title": "Template:Open Search Template",
            "main": "An opensearch body",
        },
        format="json",
    )

    response = api_client.get("/api.php", {"action": "opensearch", "search": "Open Search"})
    body_match = api_client.get("/api.php", {"action": "opensearch", "search": "lighthouse"})

    assert response.status_code == 200
    assert isinstance(response.data, list)
    assert len(response.data) == 4
    query, titles, descriptions, urls = response.data
    assert query == "Open Search"
    assert "Open Search Lighthouse" in titles
    assert "Template:Open Search Template" in titles
    assert len(titles) == len(descriptions) == len(urls)
    main_url = urls[titles.index("Open Search Lighthouse")]
    assert main_url.endswith("/wiki/Open%20Search%20Lighthouse")
    template_url = urls[titles.index("Template:Open Search Template")]
    assert "Open%20Search%20Template" in template_url
    assert "lighthouse" in body_match.data[2][0]


def test_mediawiki_opensearch_limit_bound_and_validation(api_client):
    """``limit`` defaults to 10, accepts at most 20 and rejects other values."""
    for index in range(25):
        api_client.post(
            "/api/v1/pages/",
            {"title": f"Limit Page {index}", "main": "limit token"},
            format="json",
        )

    default = api_client.get("/api.php", {"action": "opensearch", "search": "Limit"})
    maximum = api_client.get("/api.php", {"action": "opensearch", "search": "Limit", "limit": 20})
    too_many = api_client.get("/api.php", {"action": "opensearch", "search": "Limit", "limit": 21})
    missing = api_client.get("/api.php", {"action": "opensearch"})

    assert len(default.data[1]) == 10
    assert len(maximum.data[1]) == 20
    assert too_many.status_code == 200
    assert too_many.data["error"]["code"] == "badvalue"
    assert "limit" in too_many.data["error"]["details"]
    assert missing.status_code == 200
    assert missing.data["error"]["code"] == "badvalue"
    assert "search" in missing.data["error"]["details"]


def test_mediawiki_opensearch_filters_namespace(api_client):
    """``namespace`` narrows opensearch and rejects unknown ids."""
    api_client.post(
        "/api/v1/pages/",
        {"title": "OpenSearch Namespace main", "main": "opensearch namespace token"},
        format="json",
    )
    api_client.post(
        "/api/v1/pages/",
        {
            "title": "Template:OpenSearch Namespace template",
            "main": "opensearch namespace token",
        },
        format="json",
    )

    filtered = api_client.get(
        "/api.php",
        {"action": "opensearch", "search": "OpenSearch Namespace", "namespace": 10},
    )
    unknown = api_client.get(
        "/api.php",
        {"action": "opensearch", "search": "OpenSearch Namespace", "namespace": 999},
    )

    assert filtered.status_code == 200
    assert filtered.data[1] == ["Template:OpenSearch Namespace template"]
    assert unknown.status_code == 200
    assert unknown.data["error"]["code"] == "badvalue"
    assert "namespace" in unknown.data["error"]["details"]


def test_mediawiki_opensearch_hides_hidden_content_and_enforces_read(user, api_client):
    """Deleted, suppressed and unreadable pages never reach opensearch."""
    from apps.core.models.site import SiteConfig
    from apps.core.services.pages import delete_page

    create_page(title="Visible OpenSearch", main_content="opensearch token", author=user)
    suppressed = create_page(
        title="Suppressed OpenSearch", main_content="opensearch token", author=user
    ).value
    suppressed.is_suppressed = True
    suppressed.save(update_fields=["is_suppressed"])
    deleted = create_page(
        title="Deleted OpenSearch", main_content="opensearch token", author=user
    ).value
    revision_id = deleted.current_revision_id
    assert revision_id is not None
    delete_page(page_id=deleted.pk, author=user, base_revid=revision_id)

    response = api_client.get("/api.php", {"action": "opensearch", "search": "OpenSearch"})

    titles = response.data[1]
    assert "Visible OpenSearch" in titles
    assert "Suppressed OpenSearch" not in titles
    assert "Deleted OpenSearch" not in titles

    config = SiteConfig.get_solo()
    config.anonymous_read = False
    config.save(update_fields=["anonymous_read"])
    anonymous = APIClient().get("/api.php", {"action": "opensearch", "search": "OpenSearch"})
    assert anonymous.status_code == 200
    assert anonymous.data["error"]["code"] == "permissiondenied"


def test_mediawiki_opensearch_is_get_only(api_client):
    """The read-only action rejects POST like other query actions."""
    response = api_client.post(
        "/api.php", {"action": "opensearch", "search": "anything"}, format="json"
    )

    assert response.status_code == 200
    assert response.data["error"]["code"] == "badvalue"


def test_mediawiki_query_list_validation_is_explicit(api_client):
    """Unknown list modules and missing search terms fail with field errors."""
    unknown = api_client.get("/api.php", {"action": "query", "list": "random"})
    missing_term = api_client.get("/api.php", {"action": "query", "list": "search"})

    assert unknown.status_code == 200
    assert unknown.data["error"]["code"] == "badvalue"
    assert "list" in unknown.data["error"]["details"]
    assert missing_term.status_code == 200
    assert missing_term.data["error"]["code"] == "badvalue"
    assert "srsearch" in missing_term.data["error"]["details"]


def test_mediawiki_adapter_rejects_unimplemented_query_properties(api_client):
    """Unsupported MediaWiki properties fail explicitly instead of being ignored."""
    bad_prop = api_client.get(
        "/api.php",
        {"action": "query", "title": "Main Page", "prop": "coordinates"},
    )
    bad_parameter = api_client.get(
        "/api.php",
        {"action": "query", "title": "Main Page", "rvfoo": "older"},
    )

    assert bad_prop.status_code == 200
    assert bad_prop.data["error"]["code"] == "badvalue"
    assert "prop" in bad_prop.data["error"]["details"]
    assert bad_parameter.status_code == 200
    assert bad_parameter.data["error"]["code"] == "badvalue"
    assert "unsupported_parameters" in bad_parameter.data["error"]["details"]


def test_rest_api_accepts_additional_revision_slots(api_client):
    """REST page writes expose extensible slot roles and content models."""
    created = api_client.post(
        "/api/v1/pages/",
        {
            "title": "Extra Slot Page",
            "main": "Main content",
            "additional_slots": {
                "footer": {"content_model": "text", "content": "Footer"},
            },
        },
        format="json",
    )
    assert created.status_code == 201
    page_id = created.data["id"]
    revid = created.data["current_revision"]["revid"]

    edited = api_client.post(
        f"/api/v1/pages/{page_id}/edit",
        {
            "base_revid": revid,
            "additional_slots": {
                "footer": {"content_model": "custom-text", "content": "Changed"},
                "audit": {"content_model": "json", "content": {"source": "test"}},
            },
        },
        format="json",
    )
    assert edited.status_code == 200
    assert edited.data["slots"]["footer"] == {
        "content_model": "custom-text",
        "content": "Changed",
    }
    assert edited.data["slots"]["audit"]["content"] == {"source": "test"}


def test_anonymous_read_and_write():
    """Anonymous users can read but not write."""
    client = APIClient()
    created = client.post(
        "/api/v1/pages/",
        {"title": "Anonymous Page", "main": "Hello"},
        format="json",
    )
    assert created.status_code == 403


def test_schema_endpoint(api_client):
    """The OpenAPI schema endpoint responds."""
    response = api_client.get("/api/schema/")
    assert response.status_code == 200


def test_protection_and_categories_in_page_response(api_client):
    """Page responses expose structured protection and categories."""
    created = api_client.post(
        "/api/v1/pages/",
        {
            "title": "Protected Page",
            "main": "Hello",
            "properties": {
                "schema": 1,
                "titles": {"primary": "Protected Page", "aliases": []},
                "categories": ["Category:People"],
            },
        },
        format="json",
    )
    page_id = created.data["id"]
    revid = created.data["current_revision"]["revid"]

    protected = api_client.post(
        f"/api/v1/pages/{page_id}/protect",
        {"base_revid": revid, "protection": {"edit": "sysop"}},
        format="json",
    )
    assert protected.status_code == 200
    assert protected.data["protection"]["edit"] == "sysop"
    assert len(protected.data["protections"]) == 1
    assert protected.data["categories"] == ["Category:People"]


def test_watchlist_api_toggles_and_lists(user, api_client):
    """Watching and unwatching round-trips through the REST endpoints."""
    created = api_client.post(
        "/api/v1/pages/", {"title": "Watched Page", "main": "Text"}, format="json"
    )
    page_id = created.data["id"]

    watched = api_client.post(f"/api/v1/pages/{page_id}/watch", {}, format="json")
    listed = api_client.get("/api/v1/watchlist/")
    unwatched = api_client.delete(f"/api/v1/pages/{page_id}/watch")
    empty = api_client.get("/api/v1/watchlist/")

    assert watched.status_code == 200
    assert watched.data["watching"] is True
    assert [row["id"] for row in listed.data["results"]] == [page_id]
    assert unwatched.status_code == 200
    assert unwatched.data["watching"] is False
    assert empty.data["results"] == []


def test_watchlist_requires_authentication(user):
    """Anonymous callers cannot manage a watchlist."""
    page = create_page(title="Watch Auth Page", main_content="Text", author=user).value
    anonymous = APIClient()

    post = anonymous.post(f"/api/v1/pages/{page.pk}/watch", {}, format="json")
    listing = anonymous.get("/api/v1/watchlist/")

    assert post.status_code == 403
    assert listing.status_code == 403


def test_mediawiki_watch_action_and_watchlist(api_client):
    """The compatibility adapter supports watch and list=watchlist."""
    created = api_client.post(
        "/api/v1/pages/", {"title": "Compat Watch", "main": "Text"}, format="json"
    )

    watched = api_client.post(
        "/api.php", {"action": "watch", "title": "Compat Watch"}, format="json"
    )
    listing = api_client.get("/api.php", {"action": "query", "list": "watchlist"})
    unwatched = api_client.post(
        "/api.php",
        {"action": "watch", "title": "Compat Watch", "unwatch": True},
        format="json",
    )

    assert watched.status_code == 200
    assert watched.data["watch"]["watched"] is True
    assert watched.data["watch"]["expiry"] == "infinite"
    assert listing.data["query"]["watchlist"][0]["pageid"] == created.data["id"]
    assert listing.data["query"]["watchlist"][0]["expiry"] == "infinite"
    assert unwatched.data["watch"]["watched"] is False


def test_watchlist_api_expiry_and_expired_hiding(api_client, user):
    """REST writes and lists expiry, and expired watches disappear."""
    created = api_client.post(
        "/api/v1/pages/", {"title": "Timed Watch", "main": "Text"}, format="json"
    )
    page_id = created.data["id"]
    Watch.objects.filter(user=user, page_id=page_id).delete()
    expires_at = timezone.now() + timedelta(days=5)

    watched = api_client.post(
        f"/api/v1/pages/{page_id}/watch",
        {"expires_at": expires_at.isoformat()},
        format="json",
    )
    listing = api_client.get("/api/v1/watchlist/")

    assert watched.status_code == 200
    assert watched.data["watching"] is True
    assert watched.data["expires_at"] is not None
    assert listing.data["results"][0]["expires_at"] is not None

    Watch.objects.filter(user=user, page_id=page_id).update(
        expires_at=timezone.now() - timedelta(minutes=1)
    )
    hidden = api_client.get("/api/v1/watchlist/")

    assert hidden.data["results"] == []


def test_mediawiki_watch_action_expiry(api_client, user):
    """action=watch stores an ISO expiry and list=watchlist exposes it."""
    created = api_client.post(
        "/api/v1/pages/", {"title": "Compat Expiry", "main": "Text"}, format="json"
    )
    page_id = created.data["id"]
    Watch.objects.filter(user=user, page_id=page_id).delete()
    expires_at = timezone.now() + timedelta(days=2)

    watched = api_client.post(
        "/api.php",
        {
            "action": "watch",
            "title": "Compat Expiry",
            "expiry": expires_at.isoformat(),
        },
        format="json",
    )
    listing = api_client.get("/api.php", {"action": "query", "list": "watchlist"})

    assert watched.status_code == 200
    assert watched.data["watch"]["expiry"] is not None
    assert listing.data["query"]["watchlist"][0]["expiry"] is not None

    invalid = api_client.post(
        "/api.php",
        {"action": "watch", "title": "Compat Expiry", "expiry": "not-a-date"},
        format="json",
    )
    assert invalid.status_code == 200
    assert invalid.data["error"]["code"] == "badvalue"


def test_mediawiki_meta_siteinfo_and_userinfo(api_client):
    """Meta queries expose site data without requiring a title."""
    response = api_client.get("/api.php", {"action": "query", "meta": "siteinfo|userinfo"})
    anonymous = APIClient().get("/api.php", {"action": "query", "meta": "userinfo"})

    assert response.status_code == 200
    query = response.data["query"]
    assert query["general"]["sitename"]
    assert query["namespaces"]["14"]["*"] == "Category"
    assert query["namespaces"]["8"]["*"] == "Djanki"
    assert query["namespaces"]["8"]["aliases"] == ["MediaWiki"]
    assert query["statistics"]["pages"] >= 0
    assert query["userinfo"]["name"] == "alice"
    assert "anon" in anonymous.data["query"]["userinfo"]


def test_mediawiki_meta_rejects_unknown_modules(api_client):
    """Unknown meta modules are explicit validation errors."""
    response = api_client.get("/api.php", {"action": "query", "meta": "nonsense"})

    assert response.status_code == 200
    assert response.data["error"]["code"] == "badvalue"
    assert "meta" in response.data["error"]["details"]


def test_mediawiki_list_allusers_and_allcategories(user, api_client):
    """allusers and allcategories expose enumeration modules."""
    api_client.post(
        "/api/v1/pages/",
        {
            "title": "Category Host",
            "main": "Text",
            "properties": {
                "schema": 1,
                "titles": {"primary": "Category Host", "aliases": []},
                "categories": ["Alpha Category"],
                "infobox": {},
            },
        },
        format="json",
    )

    users = api_client.get("/api.php", {"action": "query", "list": "allusers"})
    categories = api_client.get("/api.php", {"action": "query", "list": "allcategories"})

    assert users.status_code == 200
    assert any(row["name"] == "alice" for row in users.data["query"]["allusers"])
    assert categories.status_code == 200
    assert {"*": "Alpha Category"} in categories.data["query"]["allcategories"]


def test_create_page_defaults_to_markdown_and_mediawiki_creates_wikitext(api_client):
    """REST creation is Markdown by default; action=edit creates wikitext pages."""
    created = api_client.post(
        "/api/v1/pages/", {"title": "Markdown Default", "main": "# Title"}, format="json"
    )
    assert created.status_code == 201
    from apps.core.models.page import Page

    page_record = Page.objects.get(pk=created.data["id"])
    assert page_record.current_revision is not None
    assert page_record.current_revision.slots.get(role="main").content.content_model == "markdown"

    compat = api_client.post(
        "/api.php",
        {"action": "edit", "title": "Compat New Page", "text": "== H ==\nBody"},
        format="json",
    )
    assert compat.status_code == 200
    assert compat.data["edit"]["oldrevid"] is None
    page = api_client.get(
        "/api.php",
        {"action": "query", "title": "Compat New Page", "prop": "revisions", "rvprop": "content"},
    )
    page_payload = page.data["query"]["pages"][str(compat.data["edit"]["pageid"])]
    assert "== H ==" in page_payload["revisions"][0]["*"]


def test_mediawiki_tracking_categories_are_hidden_from_readers(user, api_client):
    """prop=categories hides server tracking rows from readers but flags them for staff."""
    from django.contrib.auth.models import Group
    from rest_framework.test import APIClient

    from tests.factories import make_user

    create_page(
        title="API Tracking Boom",
        namespace=828,
        main_content="local p = {}\nfunction p.run(frame) error('boom') end\nreturn p\n",
        author=user,
    )
    tracked = create_page(
        title="Tracked API Page",
        main_content="{{#invoke:API Tracking Boom|run}}",
        author=user,
    ).value

    reader = make_user(username="tracking-reader")
    reader.groups.add(Group.objects.get(name="user"))
    reader_client = APIClient()
    reader_client.force_authenticate(reader)
    params = {"action": "query", "title": "Tracked API Page", "prop": "categories"}

    hidden = reader_client.get("/api.php", params)
    assert hidden.status_code == 200
    assert hidden.data["query"]["pages"][str(tracked.pk)]["categories"] == []

    requested = reader_client.get("/api.php", {**params, "clshow": "hidden"})
    assert requested.status_code == 200
    assert requested.data["query"]["pages"][str(tracked.pk)]["categories"] == [
        {
            "ns": 14,
            "title": "Category:Pages with script errors",
            "sortkey": "Tracked API Page",
            "hidden": "",
        }
    ]

    privileged = api_client.get("/api.php", params)
    assert privileged.status_code == 200
    assert privileged.data["query"]["pages"][str(tracked.pk)]["categories"] == [
        {
            "ns": 14,
            "title": "Category:Pages with script errors",
            "sortkey": "Tracked API Page",
            "hidden": "",
        }
    ]


def test_mediawiki_prop_categories_hides_tracking_rows_in_ordinary_output(user, api_client):
    """An ordinary, non-tracking category listing is unchanged by tracking support."""
    page = create_page(
        title="Ordinary Categorized",
        main_content="Clean",
        author=user,
        properties={
            "schema": 1,
            "titles": {"primary": "Ordinary Categorized", "aliases": []},
            "categories": ["Category:Ordinary"],
        },
    ).value

    response = api_client.get(
        "/api.php",
        {"action": "query", "title": "Ordinary Categorized", "prop": "categories"},
    )

    assert response.status_code == 200
    assert response.data["query"]["pages"][str(page.pk)]["categories"] == [
        {"ns": 14, "title": "Category:Ordinary", "sortkey": "Ordinary Categorized"}
    ]


def test_mediawiki_explicit_tracking_category_is_hidden_from_readers(user):
    """An editor-supplied tracking title is still treated as system-hidden."""
    from django.contrib.auth.models import Group
    from rest_framework.test import APIClient

    from tests.factories import make_user

    create_page(
        title="Explicit Tracking API",
        main_content="Clean",
        author=user,
        properties={
            "schema": 1,
            "titles": {"primary": "Explicit Tracking API", "aliases": []},
            "categories": ["Category:Pages with template loops"],
        },
    )

    reader = make_user(username="explicit-tracking-reader")
    reader.groups.add(Group.objects.get(name="user"))
    reader_client = APIClient()
    reader_client.force_authenticate(reader)
    params = {
        "action": "query",
        "title": "Explicit Tracking API",
        "prop": "categories",
    }

    hidden = reader_client.get("/api.php", params)
    assert hidden.status_code == 200
    hidden_rows = next(iter(hidden.data["query"]["pages"].values()))
    assert hidden_rows["categories"] == []

    requested = reader_client.get("/api.php", {**params, "clshow": "hidden"})
    assert requested.status_code == 200
    rows = next(iter(requested.data["query"]["pages"].values()))["categories"]
    assert rows == [
        {
            "ns": 14,
            "title": "Category:Pages with template loops",
            "sortkey": "Explicit Tracking API",
            "hidden": "",
        }
    ]
