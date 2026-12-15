"""Tests for file storage and revision metadata."""

import hashlib

import pytest
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings

from apps.file.exceptions import FileConflict
from apps.file.models import File, FileRevision
from apps.file.services.files import upload_file

pytestmark = pytest.mark.django_db


def test_upload_stores_content_and_versions_existing_titles(user, tmp_path):
    """Uploads create immutable metadata revisions and retain prior content."""
    with override_settings(MEDIA_ROOT=tmp_path):
        first = upload_file(
            uploaded_file=SimpleUploadedFile("photo.png", b"first bytes", content_type="image/png"),
            title="Photo.png",
            author=user,
        ).value
        first_revision_id = first.current_revision_id
        first_key = first.storage_key

        updated = upload_file(
            uploaded_file=SimpleUploadedFile(
                "photo.png", b"second bytes", content_type="image/png"
            ),
            title="Photo.png",
            author=user,
            base_revision=first_revision_id,
            comment="Replace image",
        ).value

        assert updated.pk == first.pk
        assert updated.revision_count == 2
        assert updated.sha1 == hashlib.sha1(b"second bytes").hexdigest()
        assert FileRevision.objects.filter(file=updated).count() == 2
        assert default_storage.exists(first_key)
        assert default_storage.exists(updated.storage_key)


def test_upload_rejects_stale_base_revision_without_leaving_orphaned_content(user, tmp_path):
    """Conflicting replacements delete their temporary stored object."""
    with override_settings(MEDIA_ROOT=tmp_path):
        file_record = upload_file(
            uploaded_file=SimpleUploadedFile("conflict.txt", b"initial"),
            author=user,
        ).value
        stale_revision_id = file_record.current_revision_id
        file_record = upload_file(
            uploaded_file=SimpleUploadedFile("conflict.txt", b"updated"),
            title=file_record.title,
            author=user,
            base_revision=stale_revision_id,
        ).value
        stored_keys = set(FileRevision.objects.values_list("storage_key", flat=True))

        with pytest.raises(FileConflict):
            upload_file(
                uploaded_file=SimpleUploadedFile("conflict.txt", b"stale"),
                title=file_record.title,
                author=user,
                base_revision=stale_revision_id,
            )

        assert set(FileRevision.objects.values_list("storage_key", flat=True)) == stored_keys
        assert file_record.current_revision_id != stale_revision_id


def test_file_api_upload_download_and_revision_history(api_client, tmp_path):
    """The API stores uploads and serves them only as attachments."""
    with override_settings(MEDIA_ROOT=tmp_path):
        response = api_client.post(
            "/api/v1/files/",
            {
                "file": SimpleUploadedFile("served.txt", b"download me"),
                "title": "Served.txt",
            },
            format="multipart",
        )

        assert response.status_code == 201
        file_id = response.data["id"]
        download = api_client.get(f"/api/v1/files/{file_id}/")
        history = api_client.get(f"/api/v1/files/{file_id}/revisions/")

        assert download.status_code == 200
        assert download["Content-Type"] == "application/octet-stream"
        assert download["Content-Disposition"].startswith("attachment;")
        assert b"".join(download.streaming_content) == b"download me"
        assert history.status_code == 200
        assert history.data["results"][0]["revision_number"] == 1


def test_file_usage_projection_tracks_revision_links(user):
    """Parsed file links create, release and recreate usage bindings."""
    from apps.core.services.pages import create_page, edit_page
    from apps.file.models import FileUsageBinding
    from apps.file.services.usage import rebuild_file_usage_bindings

    page = create_page(
        title="Usage Page",
        main_content="A [[File:Photo.png|thumb]] and [[Image:Other.png]]",
        author=user,
    ).value
    active = FileUsageBinding.objects.filter(page=page, released_at__isnull=True)
    assert {binding.display_title for binding in active} == {"Photo.png", "Other.png"}

    first_revid = page.current_revision_id
    assert first_revid is not None
    second_revid = edit_page(
        page_id=page.pk,
        author=user,
        base_revid=first_revid,
        main="No files here",
    ).value.pk
    assert not FileUsageBinding.objects.filter(page=page, released_at__isnull=True).exists()

    edit_page(
        page_id=page.pk,
        author=user,
        base_revid=second_revid,
        main="[[File:Photo.png]] is back",
    )
    active = FileUsageBinding.objects.filter(page=page, released_at__isnull=True)
    assert [binding.display_title for binding in active] == ["Photo.png"]
    assert rebuild_file_usage_bindings(check_only=True).created == 0


def test_markdown_pages_use_markdown_file_facts(user):
    """Markdown content models project file links through their own fact contract."""
    from apps.core.services.pages import create_page
    from apps.file.models import FileUsageBinding

    page = create_page(
        title="Markdown Usage Page",
        main_content="A [[File:Markdown Photo.png]]",
        author=user,
        content_model="markdown",
    ).value
    assert FileUsageBinding.objects.filter(
        page=page, released_at__isnull=True, display_title="Markdown Photo.png"
    ).exists()


def test_page_delete_releases_and_restore_recreates_file_usage(user):
    """Deleting a page releases usage; restoring the page recreates it."""
    from apps.core.services.pages import create_page, delete_page, restore_page
    from apps.file.models import FileUsageBinding

    page = create_page(
        title="Usage Lifecycle",
        main_content="[[File:Lifecycle.png]]",
        author=user,
    ).value
    revision_id = page.current_revision_id
    assert revision_id is not None
    assert FileUsageBinding.objects.filter(page=page, released_at__isnull=True).exists()

    delete_page(page_id=page.pk, author=user, base_revid=revision_id)
    assert not FileUsageBinding.objects.filter(page=page, released_at__isnull=True).exists()

    restore_page(page_id=page.pk, author=user, base_revid=revision_id)
    active = FileUsageBinding.objects.filter(page=page, released_at__isnull=True)
    assert [binding.display_title for binding in active] == ["Lifecycle.png"]


@pytest.mark.django_db(transaction=True)
def test_rebuild_file_usage_reports_and_repairs_drift(user):
    """The rebuild command reports missing bindings and can repair them."""
    from apps.core.services.pages import create_page
    from apps.file.models import FileUsageBinding
    from apps.file.services.usage import rebuild_file_usage_bindings

    page = create_page(
        title="Usage Rebuild",
        main_content="[[File:Rebuild.png]]",
        author=user,
    ).value
    FileUsageBinding.objects.filter(page=page).delete()

    report = rebuild_file_usage_bindings(check_only=True)
    assert report.created == 1
    assert FileUsageBinding.objects.filter(page=page).count() == 0

    rebuild_file_usage_bindings()
    assert FileUsageBinding.objects.filter(page=page, released_at__isnull=True).count() == 1
    assert rebuild_file_usage_bindings(check_only=True).created == 0


def _make_file(title: str) -> File:
    """Create a File row without stored bytes for title-sync tests."""
    from apps.file.models import File

    return File.objects.create(
        title=title,
        namespace=6,
        storage_key=f"uploads/{title}",
        original_name=title,
        mime_type="text/plain",
        size=1,
        sha1="0" * 40,
    )


def _make_description_page(file_record, author):
    """Create the namespace-6 description page for a File row."""
    from apps.core.services.content import default_properties
    from apps.core.services.pages import create_page

    return create_page(
        title=file_record.title,
        namespace=6,
        main_content="",
        author=author,
        properties=default_properties(file_record.title),
    ).value


def test_property_edit_renames_file_title(user):
    """Changing a description page's primary title renames the File row."""
    from apps.core.services.content import copy_properties
    from apps.core.services.pages import edit_page
    from apps.core.services.revisions import get_revision_state

    record = _make_file("Doc.txt")
    page = _make_description_page(record, user)
    assert page.current_revision is not None
    state = get_revision_state(page.current_revision)
    properties = copy_properties(state["properties"].as_json())
    properties["titles"]["primary"] = "Renamed.txt"

    assert page.current_revision_id is not None
    edit_page(
        page_id=page.pk,
        author=user,
        base_revid=page.current_revision_id,
        properties=properties,
    )

    record.refresh_from_db()
    assert record.title == "Renamed.txt"


def test_conflicting_file_title_rolls_back_rename(user):
    """Renaming onto another active file's title fails and changes nothing."""
    from apps.core.exceptions import TitleConflict
    from apps.core.services.content import copy_properties
    from apps.core.services.pages import edit_page
    from apps.core.services.revisions import get_revision_state

    first = _make_file("First.txt")
    _make_file("Second.txt")
    page = _make_description_page(first, user)
    assert page.current_revision is not None
    state = get_revision_state(page.current_revision)
    properties = copy_properties(state["properties"].as_json())
    properties["titles"]["primary"] = "Second.txt"

    assert page.current_revision_id is not None
    with pytest.raises(TitleConflict):
        edit_page(
            page_id=page.pk,
            author=user,
            base_revid=page.current_revision_id,
            properties=properties,
        )

    first.refresh_from_db()
    assert first.title == "First.txt"
    assert File.objects.filter(title="Second.txt").count() == 1


def test_move_file_moves_description_page_and_leaves_redirect(user):
    """Moving a file moves its description page and leaves a redirect."""
    from apps.core.services.titles import resolve_title
    from apps.file.services.description import description_page
    from apps.file.services.files import move_file

    record = _make_file("Old.txt")
    _make_description_page(record, user)

    moved = move_file(file_id=record.pk, new_title="New.txt", author=user).value

    assert moved.title == "New.txt"
    assert description_page("New.txt") is not None
    assert resolve_title("File:Old.txt").is_redirect


def test_ordinary_user_can_move_file(user):
    """A member of the standard user group can rename a file."""
    from django.contrib.auth.models import Group

    from apps.file.services.files import move_file
    from tests.factories import make_user

    member = make_user(username="file-mover")
    member.groups.add(Group.objects.get(name="user"))
    record = _make_file("Crowd.txt")
    _make_description_page(record, user)

    moved = move_file(file_id=record.pk, new_title="Crowd Renamed.txt", author=member).value

    assert moved.title == "Crowd Renamed.txt"


def test_move_file_without_description_page_renames_row(user):
    """A legacy file with no description page still renames its File row."""
    from apps.file.services.files import move_file

    record = _make_file("Bare.txt")

    moved = move_file(file_id=record.pk, new_title="Bare Renamed.txt", author=user).value

    assert moved.title == "Bare Renamed.txt"


def test_move_page_on_file_page_updates_file_title(user):
    """A direct page move also renames the File row."""
    from apps.core.services.moves import move_page

    record = _make_file("Direct.txt")
    page = _make_description_page(record, user)

    assert page.current_revision_id is not None
    move_page(
        page_id=page.pk,
        new_title="Direct Renamed.txt",
        author=user,
        base_revid=page.current_revision_id,
    )

    record.refresh_from_db()
    assert record.title == "Direct Renamed.txt"


def test_move_page_swap_rejected_for_file_pages(user):
    """File title swaps are not supported in this release."""
    from apps.core.exceptions import InvalidTitle
    from apps.core.services.moves import move_page

    first = _make_file("Swap A.txt")
    second = _make_file("Swap B.txt")
    _make_description_page(first, user)
    second_page = _make_description_page(second, user)

    with pytest.raises(InvalidTitle):
        move_page(
            page_id=second_page.pk,
            new_title="Swap A.txt",
            author=user,
            base_revid=second_page.current_revision_id,
            conflict_policy="swap",
        )


def test_upload_with_metadata_creates_description_page(user, tmp_path):
    """Upload metadata becomes the file's description page."""
    from apps.core.services.revisions import get_revision_state
    from apps.file.services.description import description_page

    with override_settings(MEDIA_ROOT=tmp_path):
        record = upload_file(
            uploaded_file=SimpleUploadedFile("Guide.txt", b"body"),
            author=user,
            description="A guide",
            license="CC-BY-4.0",
            categories=["Manuals"],
        ).value

    page = description_page(record.title)
    assert page is not None
    assert page.current_revision is not None
    properties = get_revision_state(page.current_revision)["properties"].as_json()
    assert properties["file"]["license"] == "CC-BY-4.0"
    assert properties["categories"] == ["Manuals"]


def test_upload_without_edit_permission_and_metadata_leaves_nothing(plain_user, tmp_path):
    """An uploader who cannot edit gets no File row or stored object."""
    from pathlib import Path

    from django.contrib.auth.models import Permission

    from apps.core.exceptions import PermissionDenied

    plain_user.user_permissions.add(Permission.objects.get(codename="upload_file"))
    with override_settings(MEDIA_ROOT=tmp_path):
        with pytest.raises(PermissionDenied):
            upload_file(
                uploaded_file=SimpleUploadedFile("Denied.txt", b"x"),
                author=plain_user,
                description="nope",
            )

    assert not File.objects.exists()
    assert not any(path.is_file() for path in Path(tmp_path).rglob("*"))


def test_version_upload_with_metadata_creates_missing_description_page(user, tmp_path):
    """A later version upload can add the description page a legacy file lacks."""
    from django.contrib.auth.models import Permission

    from apps.core.services.revisions import get_revision_state
    from apps.file.services.description import description_page
    from tests.factories import make_user

    uploader = make_user(username="legacy-uploader")
    uploader.user_permissions.add(Permission.objects.get(codename="upload_file"))
    with override_settings(MEDIA_ROOT=tmp_path):
        record = upload_file(
            uploaded_file=SimpleUploadedFile("Legacy.txt", b"one"),
            author=uploader,
        ).value
        assert description_page(record.title) is None

        updated = upload_file(
            uploaded_file=SimpleUploadedFile("Legacy.txt", b"two"),
            author=user,
            base_revision=record.current_revision_id,
            description="Now described",
        ).value

    page = description_page(updated.title)
    assert page is not None
    assert page.current_revision is not None
    properties = get_revision_state(page.current_revision)["properties"].as_json()
    assert properties["file"]["description"] == "Now described"
    assert updated.revision_count == 2


def test_version_upload_metadata_updates_existing_description_page(user, tmp_path):
    """Version-upload metadata updates the description page; none leaves it alone."""
    from apps.core.services.revisions import get_revision_state
    from apps.file.services.description import description_page

    with override_settings(MEDIA_ROOT=tmp_path):
        record = upload_file(
            uploaded_file=SimpleUploadedFile("Kept.txt", b"one"),
            author=user,
            description="First description",
        ).value
        page = description_page(record.title)
        assert page is not None
        first_revision_id = page.current_revision_id

        record = upload_file(
            uploaded_file=SimpleUploadedFile("Kept.txt", b"two"),
            author=user,
            base_revision=record.current_revision_id,
            description="Updated description",
        ).value
        page.refresh_from_db()
        assert page.current_revision_id != first_revision_id
        updated_revision_id = page.current_revision_id

        # A version upload without metadata leaves the page untouched.
        upload_file(
            uploaded_file=SimpleUploadedFile("Kept.txt", b"three"),
            author=user,
            base_revision=record.current_revision_id,
        )

    page.refresh_from_db()
    assert page.current_revision_id == updated_revision_id
    assert page.current_revision is not None
    properties = get_revision_state(page.current_revision)["properties"].as_json()
    assert properties["file"]["description"] == "Updated description"


def test_alias_resolves_for_inclusion_and_usage(user, tmp_path):
    """An alias renders the image and usage is attributed to the primary file."""
    from django.test import Client

    from apps.core.namespaces import FILE
    from apps.core.services.content import copy_properties
    from apps.core.services.pages import create_page, edit_page
    from apps.core.services.revisions import get_revision_state
    from apps.core.titles import normalize_title
    from apps.file.models import FileUsageBinding
    from apps.file.services.description import description_page
    from apps.file.services.files import upload_file

    with override_settings(MEDIA_ROOT=tmp_path):
        record = upload_file(
            uploaded_file=SimpleUploadedFile("Primary.png", b"png"), author=user
        ).value
    page = description_page(record.title)
    assert page is not None
    assert page.current_revision is not None
    properties = copy_properties(get_revision_state(page.current_revision)["properties"].as_json())
    properties["titles"]["aliases"] = ["Alias.png"]
    assert page.current_revision_id is not None
    edit_page(
        page_id=page.pk,
        author=user,
        base_revid=page.current_revision_id,
        properties=properties,
    )

    host = create_page(title="Alias Host", main_content="[[File:Alias.png]]", author=user).value
    client = Client()
    client.force_login(user)

    response = client.get("/wiki/Alias_Host")

    assert b'<img src="/api/v1/files/' in response.content
    binding = FileUsageBinding.objects.get(page=host, released_at__isnull=True)
    assert binding.normalized_title == normalize_title("Primary.png", FILE).key


def test_redirect_resolves_for_inclusion(user, tmp_path):
    """A renamed file's old title still renders through its redirect page."""
    from django.test import Client

    from apps.core.services.pages import create_page
    from apps.file.services.files import move_file, upload_file

    with override_settings(MEDIA_ROOT=tmp_path):
        record = upload_file(
            uploaded_file=SimpleUploadedFile("Moved.png", b"png"), author=user
        ).value
        move_file(file_id=record.pk, new_title="New.png", author=user)

    create_page(title="Redirect Host", main_content="[[File:Moved.png]]", author=user)
    client = Client()
    client.force_login(user)

    response = client.get("/wiki/Redirect_Host")

    assert b'<img src="/api/v1/files/' in response.content


def test_backfill_file_pages_creates_missing_pages(user):
    """The command creates missing description pages and is idempotent."""
    from django.core.management import call_command

    from apps.file.services.description import description_page

    _make_file("Backfill A.txt")
    _make_file("Backfill B.txt")

    call_command("backfill_file_pages", user="alice")

    assert description_page("Backfill A.txt") is not None
    assert description_page("Backfill B.txt") is not None
    count = File.objects.count()
    call_command("backfill_file_pages", user="alice")
    assert File.objects.count() == count


def test_backfill_file_pages_dry_run_writes_nothing(user):
    """``--dry-run`` reports without creating pages."""
    from django.core.management import call_command

    from apps.file.services.description import description_page

    _make_file("Dry Run.txt")

    call_command("backfill_file_pages", user="alice", dry_run=True)

    assert description_page("Dry Run.txt") is None


def test_backfill_file_pages_check_reports_orphans(user):
    """``--check`` reports drift and exits non-zero without writing."""
    from django.core.management import call_command
    from django.core.management.base import CommandError

    from apps.file.services.description import description_page
    from tests.factories import make_page

    _make_file("Check Missing.txt")
    make_page(title="Orphan Description.png", author=user, namespace=6)

    with pytest.raises(CommandError):
        call_command("backfill_file_pages", check=True)

    assert description_page("Check Missing.txt") is None


def test_redirect_page_rename_does_not_rename_file(user):
    """Changing a redirect page's title never renames the File at the same title."""
    from apps.core.services.content import copy_properties, default_properties
    from apps.core.services.pages import create_page, edit_page
    from apps.core.services.revisions import get_revision_state

    record = _make_file("Shared.txt")
    target = create_page(
        title="Redirect Target.txt", namespace=6, main_content="", author=user
    ).value
    properties = default_properties("Shared.txt")
    properties["redirect"] = {"target_page_id": target.pk}
    redirect_page = create_page(
        title="Shared.txt",
        namespace=6,
        main_content="#REDIRECT [[File:Redirect Target.txt]]",
        author=user,
        properties=properties,
    ).value
    assert redirect_page.current_revision is not None
    state = get_revision_state(redirect_page.current_revision)
    updated = copy_properties(state["properties"].as_json())
    updated["titles"]["primary"] = "Shared Renamed.txt"
    assert redirect_page.current_revision_id is not None

    edit_page(
        page_id=redirect_page.pk,
        author=user,
        base_revid=redirect_page.current_revision_id,
        properties=updated,
    )

    record.refresh_from_db()
    assert record.title == "Shared.txt"


def test_move_file_requires_page_move_permission(plain_user):
    """A user with no move/edit rights cannot rename a file."""
    from apps.core.exceptions import PermissionDenied
    from apps.file.services.files import move_file

    record = _make_file("No Perm.txt")

    with pytest.raises(PermissionDenied):
        move_file(file_id=record.pk, new_title="No Perm Renamed.txt", author=plain_user)


def test_move_file_conflict_raises(user):
    """Renaming onto another active file's title is a conflict."""
    from apps.file.exceptions import FileConflict
    from apps.file.services.files import move_file

    first = _make_file("Move Conflict A.txt")
    _make_file("Move Conflict B.txt")

    with pytest.raises(FileConflict):
        move_file(file_id=first.pk, new_title="Move Conflict B.txt", author=user)


def test_delete_file_soft_deletes_file_and_description_page(user, tmp_path):
    """Deleting a file keeps its stored bytes and history but hides both records."""
    from apps.file.services.description import description_page
    from apps.file.services.files import delete_file
    from apps.special.models import OperationLog

    with override_settings(MEDIA_ROOT=tmp_path):
        record = upload_file(
            uploaded_file=SimpleUploadedFile("Delete Me.txt", b"retained"),
            author=user,
            description="Keep the bytes",
        ).value
        page = description_page(record.title)
        assert page is not None
        assert page.current_revision_id is not None
        base_revid = page.current_revision_id
        storage_key = record.storage_key
        revision_ids = set(record.revisions.values_list("pk", flat=True))

        delete_file(
            file_id=record.pk,
            performer=user,
            reason="cleanup",
            base_revid=base_revid,
        )

        record.refresh_from_db()
        page.refresh_from_db()
        assert record.is_deleted is True
        assert page.is_deleted is True
        assert set(record.revisions.values_list("pk", flat=True)) == revision_ids
        assert default_storage.exists(storage_key)
        assert OperationLog.objects.filter(
            event="file.deleted", target_type="file", target_id=record.pk
        ).exists()


def test_restore_file_restores_description_page_and_revisions(user, tmp_path):
    """Restoring a file re-binds its title and keeps every upload version."""
    from apps.core.services.titles import resolve_title
    from apps.file.services.description import description_page
    from apps.file.services.files import delete_file, restore_file
    from apps.special.models import OperationLog

    with override_settings(MEDIA_ROOT=tmp_path):
        record = upload_file(
            uploaded_file=SimpleUploadedFile("Restore Me.txt", b"v1"),
            author=user,
            description="Restored",
        ).value
        page = description_page(record.title)
        assert page is not None
        assert page.current_revision_id is not None
        base_revid = page.current_revision_id
        record = upload_file(
            uploaded_file=SimpleUploadedFile("Restore Me.txt", b"v2"),
            author=user,
            title=record.title,
            base_revision=record.current_revision_id,
            comment="second",
        ).value
        revision_count = record.revisions.count()

        delete_file(file_id=record.pk, performer=user, base_revid=base_revid)
        restored = restore_file(
            file_id=record.pk,
            performer=user,
            reason="back",
            base_revid=base_revid,
        ).value

        record.refresh_from_db()
        page.refresh_from_db()
        assert restored.pk == record.pk
        assert record.is_deleted is False
        assert page.is_deleted is False
        assert record.revisions.count() == revision_count
        resolved = resolve_title(f"File:{record.title}")
        assert resolved.page.pk == page.pk
        assert OperationLog.objects.filter(
            event="file.restored", target_type="file", target_id=record.pk
        ).exists()


def test_delete_file_without_description_page_needs_no_base_revision(user):
    """A legacy file with no page is deletable and restorable from the file row."""
    from apps.file.services.files import delete_file, restore_file

    record = _make_file("Bare Delete.txt")

    delete_file(file_id=record.pk, performer=user, reason="cleanup")
    record.refresh_from_db()
    assert record.is_deleted is True

    restored = restore_file(file_id=record.pk, performer=user, reason="back").value
    record.refresh_from_db()
    assert restored.pk == record.pk
    assert record.is_deleted is False


def test_delete_file_with_stale_base_revision_changes_nothing(user, tmp_path):
    """A stale description-page base id rejects the deletion."""
    from apps.file.services.description import description_page
    from apps.file.services.files import delete_file

    with override_settings(MEDIA_ROOT=tmp_path):
        record = upload_file(
            uploaded_file=SimpleUploadedFile("Stale Delete.txt", b"x"),
            author=user,
            description="protected",
        ).value
        page = description_page(record.title)
        assert page is not None
        assert page.current_revision_id is not None

        with pytest.raises(FileConflict):
            delete_file(
                file_id=record.pk,
                performer=user,
                base_revid=page.current_revision_id + 1000,
            )

        record.refresh_from_db()
        page.refresh_from_db()
        assert record.is_deleted is False
        assert page.is_deleted is False


def test_delete_file_requires_delete_permission(plain_user):
    """An account without ``core.delete_page`` cannot delete a file."""
    from apps.core.exceptions import PermissionDenied
    from apps.file.services.files import delete_file

    record = _make_file("Denied Delete.txt")

    with pytest.raises(PermissionDenied):
        delete_file(file_id=record.pk, performer=plain_user)


def test_deleted_file_stops_resolving_until_restored(user, tmp_path):
    """File links resolve while live, stop after delete and resume after restore."""
    from apps.core.services.pages import create_page
    from apps.file.models import FileUsageBinding
    from apps.file.services.description import description_page
    from apps.file.services.files import delete_file, image_url_map, restore_file

    with override_settings(MEDIA_ROOT=tmp_path):
        record = upload_file(
            uploaded_file=SimpleUploadedFile("Resolve.png", b"png"),
            author=user,
        ).value
        page = description_page(record.title)
        assert page is not None
        assert page.current_revision_id is not None
        base_revid = page.current_revision_id
        host = create_page(
            title="File Resolve Host",
            main_content="[[File:Resolve.png]]",
            author=user,
        ).value
        assert image_url_map("[[File:Resolve.png]]")

        delete_file(file_id=record.pk, performer=user, base_revid=base_revid)
        assert image_url_map("[[File:Resolve.png]]") == {}
        assert FileUsageBinding.objects.filter(page=host, released_at__isnull=True).exists()

        restore_file(file_id=record.pk, performer=user, base_revid=base_revid)
        assert image_url_map("[[File:Resolve.png]]")


def test_file_revision_download_is_hidden_when_file_is_deleted(user, tmp_path):
    """Only callers who may review deleted content can download a deleted version."""
    from django.contrib.auth.models import Group

    from apps.file.exceptions import FileNotFound
    from apps.file.services.description import description_page
    from apps.file.services.files import (
        delete_file,
        file_revision_for_read,
        file_revision_history,
    )
    from tests.factories import make_user

    reader = make_user(username="history-reader")
    reader.groups.add(Group.objects.get(name="user"))

    with override_settings(MEDIA_ROOT=tmp_path):
        record = upload_file(
            uploaded_file=SimpleUploadedFile("Hidden.txt", b"secret"),
            author=user,
            description="hidden",
        ).value
        revision = file_revision_history(record).first()
        assert revision is not None
        page = description_page(record.title)
        assert page is not None
        assert page.current_revision_id is not None
        delete_file(
            file_id=record.pk,
            performer=user,
            base_revid=page.current_revision_id,
        )

        with pytest.raises(FileNotFound):
            file_revision_for_read(
                file_id=record.pk,
                revision_id=revision.pk,
                user=reader,
            )

        assert (
            file_revision_for_read(
                file_id=record.pk,
                revision_id=revision.pk,
                user=user,
            ).pk
            == revision.pk
        )
