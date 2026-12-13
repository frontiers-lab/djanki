"""Phase E2 service-boundary hook wiring tests.

These tests exercise the typed contracts through the domain services rather than
the helpers directly. A reference plugin observes each boundary; focused
listeners prove transform, veto and error-policy behaviour.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.contrib.auth.models import Group
from django.utils import timezone

from apps.core.exceptions import HookVetoed
from apps.core.models.page import Page
from apps.core.models.protection import PageProtection, ProtectionLog
from apps.core.models.revision import Revision
from apps.core.services.pages import (
    create_page,
    delete_page,
    edit_page,
    restore_page,
)
from apps.core.services.protection import protect_page
from apps.core.services.revisions import get_revision_state
from apps.core.services.tags import apply_revision_tags, remove_revision_tags
from apps.extension.plugins import (
    Plugin,
    load_plugins,
    register_plugin,
    registered_plugins,
    reset_plugins,
)
from apps.user.exceptions import EmailUnavailable
from apps.user.models import UserPreferences
from apps.user.services.email import (
    send_email_confirmation,
    send_new_device_email,
    send_password_reset,
    send_protection_expiry_email,
    send_user_email,
)
from common.hooks import HookVeto, hook_registry
from tests.factories import make_user

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _isolate_hook_registry():
    """Restore the process-wide registry after every test in this module."""
    reset_plugins()
    hook_registry.clear_diagnostics()
    specs_before = set(hook_registry.spec_names())
    implementations_before = {
        (implementation.spec, implementation.name)
        for implementation in hook_registry.implementations()
    }
    yield
    reset_plugins()
    for implementation in list(hook_registry.implementations()):
        if (implementation.spec, implementation.name) not in implementations_before:
            hook_registry.unregister(implementation.spec, implementation.name)
    for name in set(hook_registry.spec_names()) - specs_before:
        hook_registry.remove_spec(name)
    hook_registry.clear_diagnostics()


def _load(plugin: Plugin) -> Plugin:
    """Register an already constructed plugin and run its setup."""
    register_plugin(plugin, source="test")
    load_plugins(targets=[])
    return plugin


def _registered_plugin(name: str) -> Plugin:
    """Return the constructed plugin instance registered under ``name``."""
    for entry in registered_plugins():
        if entry.name == name:
            return entry.plugin
    raise AssertionError(f"plugin {name!r} is not loaded")


class ServiceReferencePlugin(Plugin):
    """Reference listeners that record every service-boundary hook payload."""

    name = "reference.service-boundaries"
    version = "1.0.0"
    description = "Observe the typed service-boundary contracts."

    def __init__(self) -> None:
        """Initialize the observable call log."""
        self.calls: list[tuple[str, dict[str, object]]] = []

    def setup(self, api) -> None:
        """Register one recorder per service-boundary contract."""
        api.register(
            "revision.before_create",
            self.before_create,
            name="reference.before-create",
            priority=10,
            kind="filter",
        )
        api.register(
            "email.send",
            self.email,
            name="reference.email",
            priority=10,
            kind="filter",
        )
        for spec_name, callback in (
            ("revision.after_create", self.after_create),
            ("page.delete", self.page_delete),
            ("page.restore", self.page_restore),
            ("protection.change", self.protection_change),
            ("tag.apply", self.tag_apply),
            ("tag.remove", self.tag_remove),
        ):
            api.register(
                spec_name,
                callback,
                name=f"reference.{spec_name}",
                priority=10,
                kind="action",
            )

    def before_create(self, value, **context):
        """Record the draft and its filter context without changing either."""
        self.calls.append(("revision.before_create", {**value, **context}))

    def after_create(self, **context):
        """Record a revision.after_create payload."""
        self.calls.append(("revision.after_create", dict(context)))

    def page_delete(self, **context):
        """Record a page.delete payload."""
        self.calls.append(("page.delete", dict(context)))

    def page_restore(self, **context):
        """Record a page.restore payload."""
        self.calls.append(("page.restore", dict(context)))

    def protection_change(self, **context):
        """Record a protection.change payload."""
        self.calls.append(("protection.change", dict(context)))

    def tag_apply(self, **context):
        """Record a tag.apply payload."""
        self.calls.append(("tag.apply", dict(context)))

    def tag_remove(self, **context):
        """Record a tag.remove payload."""
        self.calls.append(("tag.remove", dict(context)))

    def email(self, value, **context):
        """Record the outbound envelope without changing it."""
        self.calls.append(
            (
                "email.send",
                {
                    "value": dict(value),
                    "actor": context.get("actor"),
                    "kind": context.get("kind"),
                },
            )
        )


def _load_recorder() -> ServiceReferencePlugin:
    """Load the recorder plugin and return its instance (typed)."""
    _load(ServiceReferencePlugin())
    plugin = _registered_plugin("reference.service-boundaries")
    assert isinstance(plugin, ServiceReferencePlugin)
    return plugin


def _payload(plugin: ServiceReferencePlugin, spec_name: str) -> dict[str, object]:
    """Return the first recorded payload for ``spec_name``."""
    for spec, payload in plugin.calls:
        if spec == spec_name:
            return payload
    raise AssertionError(f"{spec_name} was not observed; saw {[spec for spec, _ in plugin.calls]}")


def _specs(plugin: ServiceReferencePlugin) -> list[str]:
    """Return the observed spec names in call order."""
    return [spec for spec, _ in plugin.calls]


def test_reference_plugin_observes_every_service_boundary(user, mailoutbox):
    """Revision, page, protection, tag and email hooks fire with typed payloads."""
    plugin = _load_recorder()

    page = create_page(
        title="Boundary Page",
        main_content="Body",
        author=user,
        comment="create",
        tags=["rollback"],
    ).value
    revision = page.current_revision
    assert revision is not None
    remove_revision_tags(revision, ["rollback"], user)
    base_revid = page.current_revision_id
    assert base_revid is not None

    delete_page(page_id=page.pk, author=user, base_revid=base_revid, reason="spam")
    restore_page(page_id=page.pk, author=user, base_revid=base_revid, reason="appeal")
    protect_page(
        page_id=page.pk,
        author=user,
        protection={"edit": "autoconfirmed"},
        base_revid=base_revid,
        reason="protect",
    )

    user.email = "observer@example.com"
    user.save(update_fields=["email"])
    send_password_reset(user=user, reset_url="http://testserver/reset/")

    before_create = _payload(plugin, "revision.before_create")
    assert before_create["page_id"] == page.pk
    assert before_create["actor"] == user
    assert before_create["base_revid"] is None
    assert before_create["content_model"] == "markdown"
    assert before_create["main"] == "Body"
    assert before_create["comment"] == "create"

    after_create = _payload(plugin, "revision.after_create")
    assert after_create["page_id"] == page.pk
    assert after_create["revision_id"] == revision.pk
    assert after_create["revision_number"] == 1
    assert after_create["summary"] == "create"
    assert after_create["content_model"] == "markdown"
    slots = after_create["slots"]
    assert isinstance(slots, dict)
    assert slots["main"] == "Body"
    assert "properties" in slots

    applied = _payload(plugin, "tag.apply")
    assert applied["revision_id"] == revision.pk
    assert applied["tags"] == ("rollback",)
    assert applied["actor"] == user

    removed = _payload(plugin, "tag.remove")
    assert removed["revision_id"] == revision.pk
    assert removed["tags"] == ("rollback",)

    deleted = _payload(plugin, "page.delete")
    assert deleted == {
        "page_id": page.pk,
        "actor": user,
        "reason": "spam",
        "base_revid": base_revid,
        "revision_id": revision.pk,
    }

    restored = _payload(plugin, "page.restore")
    assert restored["page_id"] == page.pk
    assert restored["reason"] == "appeal"
    assert restored["revision_id"] == revision.pk

    protection = _payload(plugin, "protection.change")
    assert protection["page_id"] == page.pk
    assert protection["action"] == "edit"
    assert protection["level"] == "autoconfirmed"
    assert protection["reason"] == "protect"

    email = _payload(plugin, "email.send")
    assert email["kind"] == "password_reset"
    assert email["actor"] == user
    envelope = email["value"]
    assert isinstance(envelope, dict)
    assert envelope["to"] == ["observer@example.com"]

    specs = _specs(plugin)
    assert specs[0] == "revision.before_create"
    assert specs.index("tag.apply") < specs.index("revision.after_create")
    assert specs.index("page.delete") < specs.index("page.restore")


def test_revision_before_create_transforms_draft_and_persists(user):
    """A filter can rewrite main, properties and comment before validation."""
    page = create_page(title="Transform Page", main_content="Start", author=user).value
    base_revid = page.current_revision_id
    assert base_revid is not None

    def transform(value, **_):
        """Rewrite all mutable draft keys."""
        value["main"] = f"{value['main']} transformed"
        value["comment"] = "hook comment"
        value["properties"]["categories"] = ["Plugin"]
        return value

    hook_registry.register("revision.before_create", "test.transform", transform)
    try:
        revision = edit_page(
            page_id=page.pk,
            author=user,
            base_revid=base_revid,
            main="Original",
            comment="human",
        ).value
    finally:
        hook_registry.unregister("revision.before_create", "test.transform")

    revision.refresh_from_db()
    assert revision.comment == "hook comment"
    state = get_revision_state(revision)
    assert state["main"].text == "Original transformed"
    assert state["properties"].as_json()["categories"] == ["Plugin"]


def test_revision_before_create_veto_aborts_without_writing(user):
    """A veto is translated to a domain error and leaves history untouched."""
    page = create_page(title="Veto Revision", main_content="Start", author=user).value
    base_revid = page.current_revision_id
    assert base_revid is not None
    revisions_before = Revision.objects.count()

    def veto(value, **_):
        """Refuse the edit."""
        raise HookVeto("revision policy")

    hook_registry.register("revision.before_create", "test.veto", veto)
    try:
        with pytest.raises(HookVetoed, match="revision policy"):
            edit_page(
                page_id=page.pk,
                author=user,
                base_revid=base_revid,
                main="Changed",
            )
    finally:
        hook_registry.unregister("revision.before_create", "test.veto")

    assert Revision.objects.count() == revisions_before
    page.refresh_from_db()
    assert page.current_revision_id == base_revid


def test_page_delete_and_restore_vetoes_roll_back(user):
    """Before-actions abort the soft-delete and restore mutations."""
    page = create_page(title="Veto Lifecycle", main_content="Body", author=user).value
    base_revid = page.current_revision_id
    assert base_revid is not None

    def veto(**_):
        """Refuse the lifecycle change."""
        raise HookVeto("lifecycle policy")

    hook_registry.register("page.delete", "test.delete-veto", veto)
    try:
        with pytest.raises(HookVetoed, match="lifecycle policy"):
            delete_page(page_id=page.pk, author=user, base_revid=base_revid)
    finally:
        hook_registry.unregister("page.delete", "test.delete-veto")

    page.refresh_from_db()
    assert page.is_deleted is False
    assert page.title_bindings.filter(released_at__isnull=True).exists()

    delete_page(page_id=page.pk, author=user, base_revid=base_revid)
    hook_registry.register("page.restore", "test.restore-veto", veto)
    try:
        with pytest.raises(HookVetoed, match="lifecycle policy"):
            restore_page(page_id=page.pk, author=user, base_revid=base_revid)
    finally:
        hook_registry.unregister("page.restore", "test.restore-veto")

    page.refresh_from_db()
    assert page.is_deleted is True


def test_protection_change_veto_leaves_rows_unchanged(user):
    """A protection veto leaves the previous level and log untouched."""
    page = create_page(title="Veto Protection", main_content="Body", author=user).value
    base_revid = page.current_revision_id
    assert base_revid is not None
    protect_page(
        page_id=page.pk,
        author=user,
        protection={"edit": "autoconfirmed"},
        base_revid=base_revid,
    )

    def veto(**_):
        """Refuse the new level."""
        raise HookVeto("protection policy")

    hook_registry.register("protection.change", "test.protection-veto", veto)
    try:
        with pytest.raises(HookVetoed, match="protection policy"):
            protect_page(
                page_id=page.pk,
                author=user,
                protection={"edit": "sysop"},
                base_revid=base_revid,
            )
    finally:
        hook_registry.unregister("protection.change", "test.protection-veto")

    protection = PageProtection.objects.get(page=page, action="edit")
    assert protection.level == "autoconfirmed"
    assert ProtectionLog.objects.filter(page=page).count() == 1


def test_tag_hooks_fire_only_for_actual_writes(user):
    """Idempotent applies and removals do not emit duplicate tag events."""
    plugin = _load_recorder()
    page = create_page(title="Tag Hooks", main_content="Body", author=user).value
    revision = page.current_revision
    assert revision is not None

    apply_revision_tags(revision, ["rollback"], user)
    apply_revision_tags(revision, ["rollback"], user)
    remove_revision_tags(revision, ["rollback"], user)
    remove_revision_tags(revision, ["rollback"], user)

    assert _specs(plugin).count("tag.apply") == 1
    assert _specs(plugin).count("tag.remove") == 1
    assert _payload(plugin, "tag.apply")["tags"] == ("rollback",)
    assert _payload(plugin, "tag.remove")["tags"] == ("rollback",)


def test_email_filter_covers_every_outbound_message(user, plain_user, mailoutbox):
    """Confirmation, reset, device, protection and user mail all pass the filter."""
    plugin = _load_recorder()

    user.email = "user@example.com"
    user.email_confirmed_at = timezone.now()
    user.save(update_fields=["email", "email_confirmed_at"])
    UserPreferences.objects.update_or_create(user=user, defaults={"email_allow": True})
    plain_user.email = "sender@example.com"
    plain_user.email_confirmed_at = timezone.now()
    plain_user.save(update_fields=["email", "email_confirmed_at"])
    plain_user.groups.add(Group.objects.get(name="autoconfirmed"))
    target = make_user(username="mail-target")
    target.email = "target@example.com"
    target.save(update_fields=["email"])

    send_email_confirmation(
        user=plain_user,
        new_email="new@example.com",
        confirm_url="http://testserver/confirm-email/",
    )
    send_password_reset(user=user, reset_url="http://testserver/reset/")
    send_new_device_email(
        user=user,
        device="Laptop",
        ip_address="203.0.113.9",
        sessions_url="http://testserver/sessions/",
    )
    send_protection_expiry_email(
        user=user,
        page_title="Boundary Page",
        protection_action="edit",
        kind="soon",
        expires_at=timezone.now() + timedelta(days=1),
        page_url="http://testserver/wiki/Boundary_Page",
        log_url="http://testserver/special/protection-log/",
    )
    send_user_email(sender=plain_user, target=target, subject="Hello", body="Body")

    kinds = [payload["kind"] for spec, payload in plugin.calls if spec == "email.send"]
    assert kinds == [
        "confirmation",
        "password_reset",
        "new_device",
        "protection_expiry",
        "user",
    ]
    assert len(mailoutbox) == 5


def test_email_filter_transforms_envelope_and_can_veto(user, mailoutbox):
    """A filter rewrites recipients/subject; a veto becomes a domain error."""

    def transform(value, **_):
        """Redirect and tag the message."""
        value["to"] = ["audit@example.com"]
        value["subject"] = f"[filtered] {value['subject']}"
        return value

    hook_registry.register("email.send", "test.transform", transform)
    try:
        send_email_confirmation(
            user=user,
            new_email="alice@example.com",
            confirm_url="http://testserver/confirm-email/",
        )
    finally:
        hook_registry.unregister("email.send", "test.transform")

    assert len(mailoutbox) == 1
    assert mailoutbox[0].to == ["audit@example.com"]
    assert mailoutbox[0].subject == "[filtered] Confirm your Djanki email address"

    def veto(value, **_):
        """Refuse delivery."""
        raise HookVeto("mail policy")

    hook_registry.register("email.send", "test.veto", veto)
    try:
        with pytest.raises(EmailUnavailable, match="mail policy"):
            send_email_confirmation(
                user=user,
                new_email="bob@example.com",
                confirm_url="http://testserver/confirm-email/",
            )
    finally:
        hook_registry.unregister("email.send", "test.veto")

    assert len(mailoutbox) == 1


def test_email_filter_priority_threads_the_envelope_in_order(user, mailoutbox):
    """Lower-priority email filters see and replace the previous result."""
    user.email = "reset@example.com"
    user.save(update_fields=["email"])
    hook_registry.register(
        "email.send",
        "test.early",
        lambda value, **_: {**value, "subject": f"{value['subject']}-early"},
        priority=1,
    )
    hook_registry.register(
        "email.send",
        "test.late",
        lambda value, **_: {**value, "subject": f"{value['subject']}-late"},
        priority=20,
    )
    try:
        send_password_reset(user=user, reset_url="http://testserver/reset/")
    finally:
        hook_registry.unregister("email.send", "test.early")
        hook_registry.unregister("email.send", "test.late")

    assert len(mailoutbox) == 1
    assert mailoutbox[0].subject == "Reset your Djanki password-early-late"


def test_action_failure_propagates_and_rolls_back_the_write(user):
    """The default error policy lets an observer abort the whole transaction."""
    pages_before = Page.objects.count()

    def boom(**_):
        """Fail after the revision row was written."""
        raise RuntimeError("observer failed")

    hook_registry.register("revision.after_create", "test.boom", boom)
    try:
        with pytest.raises(RuntimeError, match="observer failed"):
            create_page(title="Propagating Failure", main_content="Body", author=user)
    finally:
        hook_registry.unregister("revision.after_create", "test.boom")

    assert Page.objects.count() == pages_before
