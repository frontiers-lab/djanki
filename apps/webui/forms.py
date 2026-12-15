"""Forms for server-rendered wiki page actions and account management."""

from __future__ import annotations

import json
import re
from typing import Any, cast

from django import forms
from django.conf import settings
from django.utils import timezone
from django.utils.translation import gettext_lazy as _django
from django.utils.translation import gettext_lazy as ui_text
from apps.interface.services.messages import ui_lazy as _
from apps.core.constants import CODE_CONTENT_MODELS, TEXTUAL_CONTENT_MODELS, ContentModel
from apps.core.exceptions import ContentValidationError
from apps.core.namespaces import namespace_registry
from apps.core.services.interwiki import (
    validate_interwiki_language,
    validate_interwiki_prefix,
    validate_interwiki_url_template,
)
from apps.core.services.replace_text import (
    DEFAULT_REPLACE_LIMIT,
    MAX_PATTERN_LENGTH,
    MAX_REPLACE_LIMIT,
    MAX_REPLACEMENT_LENGTH,
)
from apps.core.services.xml_export import DEFAULT_EXPORT_LIMIT, MAX_EXPORT_LIMIT
from apps.core.services.xml_import import (
    CONFLICT_NO_OVERWRITE,
    CONFLICT_OVERWRITE,
    MAX_IMPORT_BYTES,
)
from apps.template.services.templatedata import FORMATS, PARAM_TYPE_SET
from apps.user.services.accounts import MIN_PASSWORD_LENGTH
from apps.user.services.rights import assignable_group_options


class CaptchaFormMixin:
    """Add the arithmetic CAPTCHA field when the caller marks the route as gated.

    The view decides whether a request needs a challenge (registration, password
    reset and anonymous writes) and passes ``captcha_required``. Signed-in edits
    pass ``False``, so their form keeps its original fields and posted data.
    """

    fields: dict[str, forms.Field]
    captcha_required: bool = False

    def __init__(self, *args: Any, captcha_required: bool = False, **kwargs: Any) -> None:
        """Bind the form and append the challenge field only when required."""
        super().__init__(*args, **kwargs)
        self.captcha_required = captcha_required
        if not captcha_required:
            return
        self.fields["captcha"] = forms.CharField(
            label=_("Anti-abuse check"),
            required=True,
            max_length=16,
            widget=forms.TextInput(
                attrs={
                    "class": "input",
                    "inputmode": "numeric",
                    "autocomplete": "off",
                    "autocapitalize": "off",
                    "spellcheck": "false",
                    "aria-describedby": "captcha-question captcha-help",
                }
            ),
        )


class EditPageForm(CaptchaFormMixin, forms.Form):
    """Validate the main-slot text and optimistic revision marker."""

    main = forms.CharField(
        label=_("Page content"),
        required=False,
        strip=False,
        widget=forms.Textarea(
            attrs={
                "rows": 24,
                "class": "textarea textarea--source",
                "spellcheck": "true",
                "autocomplete": "off",
                "data-editor-input": "",
            }
        ),
    )
    base_revid = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    minor = forms.BooleanField(
        label=_("This is a minor edit"),
        required=False,
        widget=forms.CheckboxInput(),
    )
    comment = forms.CharField(
        label=_("Edit summary"),
        required=False,
        max_length=255,
        widget=forms.TextInput(
            attrs={
                "class": "input",
                "placeholder": _("What did you change?"),
                "maxlength": 500,
            }
        ),
    )
    tags = forms.CharField(
        label=_("Change tags"),
        required=False,
        max_length=255,
        help_text=_("Comma-separated tag names; unknown or inactive tags are rejected."),
        widget=forms.TextInput(
            attrs={
                "class": "input",
                "placeholder": _("For example: mw-undo, rollback"),
                "autocomplete": "off",
                "list": "available-tags",
            }
        ),
    )


def content_model_choices(allow_code_models: bool) -> list[tuple[str, str]]:
    """Return the main content models a caller may select at creation.

    Markdown, wikitext and text stay available to every editor. CSS, JavaScript
    and JSON require ``core.edit_content_model`` and are omitted otherwise.
    """
    models = list(TEXTUAL_CONTENT_MODELS)
    if allow_code_models:
        models.extend(CODE_CONTENT_MODELS)
    return [(str(model), str(ContentModel(model).label)) for model in models]


class CreatePageForm(CaptchaFormMixin, forms.Form):
    """Ask for the title and content model of a page that does not exist yet.

    The editor itself owns validation of the content and the title; this form
    exists so a reader can start a new page without composing a URL by hand.
    """

    title = forms.CharField(
        label=_("Page title"),
        max_length=255,
        widget=forms.TextInput(
            attrs={
                "class": "input",
                "placeholder": _("For example: Project notes"),
                "autocomplete": "off",
                "autofocus": True,
            }
        ),
    )
    content_model = forms.ChoiceField(
        label=_("Content model"),
        choices=content_model_choices(False),
        required=False,
        initial=str(ContentModel.MARKDOWN),
        widget=forms.Select(attrs={"class": "input"}),
        help_text=_("CSS, JavaScript and JSON pages need the edit-content-model right."),
    )

    def __init__(self, *args: Any, allow_code_models: bool = False, **kwargs: Any) -> None:
        """Offer code models only when the caller may choose them."""
        super().__init__(*args, **kwargs)
        cast(forms.ChoiceField, self.fields["content_model"]).choices = content_model_choices(
            allow_code_models
        )


class PropertiesForm(forms.Form):
    """Validate the property editor's rows and the optimistic revision marker.

    Categories, aliases and infobox entries are repeated inputs rather than a
    serialized string. Each row can be edited in place or removed with its checkbox;
    blank rows are how new values are added.
    """

    base_revid = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    description = forms.CharField(
        label=_("Description"),
        required=False,
        max_length=500,
        widget=forms.TextInput(attrs={"class": "input"}),
    )
    license = forms.CharField(
        label=_("License"),
        required=False,
        max_length=100,
        widget=forms.TextInput(attrs={"class": "input", "list": "license-options"}),
    )
    author = forms.CharField(
        label=_("Author"),
        required=False,
        max_length=255,
        widget=forms.TextInput(attrs={"class": "input"}),
    )
    body = forms.CharField(
        label=_("Description page text"),
        required=False,
        widget=forms.Textarea(attrs={"class": "textarea", "rows": 6}),
        help_text=_("Written to the description page body; defaults to the description."),
    )
    source = forms.CharField(
        label=_("Source"),
        required=False,
        max_length=255,
        widget=forms.TextInput(attrs={"class": "input"}),
    )
    default_sort_key = forms.CharField(
        label=_("Default sort key"),
        required=False,
        max_length=255,
        widget=forms.TextInput(attrs={"class": "input"}),
    )
    minor = forms.BooleanField(
        label=_("This is a minor edit"),
        required=False,
        widget=forms.CheckboxInput(),
    )
    comment = forms.CharField(
        label=_("Edit summary"),
        required=False,
        max_length=255,
        widget=forms.TextInput(
            attrs={
                "class": "input",
                "placeholder": _("What did you change?"),
                "maxlength": 500,
            }
        ),
    )

    def _posted_list(self, name: str) -> list[str]:
        """Return every submitted value for a repeated input."""
        getlist = getattr(self.data, "getlist", None)
        if getlist is None:
            value = self.data.get(name)
            return [value] if value else []
        return list(getlist(name))

    def _text_rows(self, field: str, remove_field: str) -> list[str]:
        """Return the non-removed, non-blank values from repeated text rows."""
        values = self._posted_list(field)
        removed = set(self._posted_list(remove_field))
        return [
            value.strip()
            for index, value in enumerate(values)
            if str(index) not in removed and value.strip()
        ]

    def _category_entries(self) -> list[object]:
        """Return category rows as strings or ``{title, sort_key}`` objects.

        A blank sort key keeps the compact string form, so editing a page without
        sort keys does not rewrite its properties JSON shape.
        """
        titles = self._posted_list("category")
        sort_keys = self._posted_list("category_sort_key")
        removed = set(self._posted_list("remove_category"))
        entries: list[object] = []
        for index, raw_title in enumerate(titles):
            if str(index) in removed:
                continue
            title = raw_title.strip()
            if not title:
                continue
            sort_key = sort_keys[index].strip() if index < len(sort_keys) else ""
            if sort_key:
                entries.append({"title": title, "sort_key": sort_key})
            else:
                entries.append(title)
        return entries

    def _infobox_rows(self) -> dict[str, str]:
        """Return key/value rows as an object, rejecting blank or duplicate keys."""
        keys = self._posted_list("infobox_key")
        values = self._posted_list("infobox_value")
        removed = set(self._posted_list("remove_infobox"))
        if len(keys) != len(values):
            raise forms.ValidationError(_("Every infobox row needs a key and a value."))
        result: dict[str, str] = {}
        for index, (raw_key, raw_value) in enumerate(zip(keys, values)):
            if str(index) in removed:
                continue
            key = raw_key.strip()
            value = raw_value.strip()
            if not key and not value:
                continue
            if not key:
                raise forms.ValidationError(_("Every infobox row needs a key."))
            if key in result:
                raise forms.ValidationError(_("Infobox keys must be unique."))
            result[key] = value
        return result

    def clean(self):
        """Collect the repeated rows into the property values the service expects."""
        cleaned = super().clean() or {}
        try:
            cleaned["aliases"] = self._text_rows("alias", "remove_alias")
            cleaned["categories"] = self._category_entries()
            cleaned["infobox"] = self._infobox_rows()
        except forms.ValidationError as exc:
            self.add_error(None, exc)
        return cleaned


class TemplateDataForm(forms.Form):
    """Validate the structured TemplateData editor's description and parameter rows.

    Parameter rows are repeated inputs because the number of parameters is
    unbounded. Removed rows carry a ``remove_param`` checkbox whose value is the
    row index; required parameters carry a ``param_required`` checkbox with the
    same index.
    """

    base_revid = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    format = forms.ChoiceField(
        label=_("Format"),
        required=False,
        choices=[("", _("Not specified")), ("inline", "inline"), ("block", "block")],
        widget=forms.Select(attrs={"class": "input"}),
    )
    maps = forms.CharField(
        label=_("Maps (JSON)"),
        required=False,
        widget=forms.Textarea(attrs={"class": "textarea", "rows": 4}),
        help_text=_("Optional JSON object mapping parameter names for other tools."),
    )
    description = forms.CharField(
        label=_("Template description"),
        required=False,
        max_length=2000,
        widget=forms.Textarea(attrs={"class": "textarea", "rows": 3}),
    )
    minor = forms.BooleanField(
        label=_("This is a minor edit"),
        required=False,
        widget=forms.CheckboxInput(),
    )
    comment = forms.CharField(
        label=_("Edit summary"),
        required=False,
        max_length=255,
        widget=forms.TextInput(
            attrs={
                "class": "input",
                "placeholder": _("What did you change?"),
                "maxlength": 500,
            }
        ),
    )

    def _posted_list(self, name: str) -> list[str]:
        """Return every submitted value for a repeated input."""
        getlist = getattr(self.data, "getlist", None)
        if getlist is None:
            value = self.data.get(name)
            return [value] if value else []
        return list(getlist(name))

    def _parameter_rows(self) -> list[dict[str, Any]]:
        """Collect the submitted parameter rows into validated row dictionaries."""
        values = {
            field: self._posted_list(f"param_{field}")
            for field in (
                "name",
                "label",
                "description",
                "type",
                "default",
                "default_type",
                "example",
                "aliases",
                "suggestedvalues",
            )
        }
        removed = set(self._posted_list("remove_param"))
        required = set(self._posted_list("param_required"))
        rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        for index, raw_name in enumerate(values["name"]):
            if str(index) in removed:
                continue

            def value(field: str) -> str:
                """Return the submitted value for one field at ``index``."""
                field_values = values[field]
                return field_values[index] if index < len(field_values) else ""

            raw_type = value("type").strip()
            aliases = [
                alias.strip() for alias in re.split(r"[,\n]", value("aliases")) if alias.strip()
            ]
            default_text = value("default").strip()
            default_type = value("default_type").strip() or "string"
            suggested_text = value("suggestedvalues").strip()
            row: dict[str, Any] = {
                "name": raw_name.strip(),
                "label": value("label").strip(),
                "description": value("description").strip(),
                "type": raw_type or "unknown",
                "default": default_text,
                "default_type": default_type,
                "example": value("example").strip(),
                "aliases": aliases,
                "suggestedvalues_text": suggested_text,
                "required": str(index) in required,
            }
            if not any(
                row[field]
                for field in (
                    "name",
                    "label",
                    "description",
                    "default",
                    "example",
                    "aliases",
                    "suggestedvalues_text",
                )
            ):
                # A wholly blank row is the editor's add-row placeholder.
                continue
            if not row["name"]:
                raise forms.ValidationError(_("Every TemplateData parameter needs a name."))
            if row["name"] in seen:
                raise forms.ValidationError(
                    _("TemplateData parameter names must be unique: %(name)s")
                    % {"name": row["name"]}
                )
            if row["type"] not in PARAM_TYPE_SET:
                raise forms.ValidationError(
                    _("Unknown TemplateData parameter type: %(type)s") % {"type": row["type"]}
                )
            row["default_value"] = self._typed_default(row)
            row["suggestedvalues"] = self._suggested_values(row)
            seen.add(row["name"])
            rows.append(row)
        return rows

    def _typed_default(self, row: dict[str, Any]) -> object:
        """Return the row's default with its declared JSON type, or ``None``.

        ``None`` means no default was entered. A number/boolean default is
        parsed back to that JSON type instead of being stored as a string.
        """
        text = str(row["default"])
        if not text:
            return None
        kind = str(row["default_type"])
        if kind == "string":
            return text
        if kind == "boolean":
            if text.casefold() in ("true", "1", "yes"):
                return True
            if text.casefold() in ("false", "0", "no"):
                return False
            raise forms.ValidationError(
                _("The default for %(name)s must be true or false.") % {"name": row["name"]}
            )
        if kind == "number":
            try:
                number = json.loads(text)
            except json.JSONDecodeError as exc:
                raise forms.ValidationError(
                    _("The default for %(name)s must be a number.") % {"name": row["name"]}
                ) from exc
            if isinstance(number, bool) or not isinstance(number, (int, float)):
                raise forms.ValidationError(
                    _("The default for %(name)s must be a number.") % {"name": row["name"]}
                )
            return number
        raise forms.ValidationError(
            _("Unknown default type for %(name)s: %(type)s") % {"name": row["name"], "type": kind}
        )

    def _suggested_values(self, row: dict[str, Any]) -> list[object]:
        """Parse the row's suggested values: one per line, or a JSON list.

        Plain lines become string values. Text starting with ``[`` is parsed
        as JSON so ``{"value": ..., "label": ...}`` entries round-trip.
        """
        text = str(row["suggestedvalues_text"])
        if not text:
            return []
        if text.startswith("["):
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError as exc:
                raise forms.ValidationError(
                    _("Suggested values for %(name)s are not valid JSON.") % {"name": row["name"]}
                ) from exc
            if not isinstance(parsed, list):
                raise forms.ValidationError(
                    _("Suggested values for %(name)s must be a list.") % {"name": row["name"]}
                )
            return parsed
        return [line.strip() for line in text.splitlines() if line.strip()]

    def clean(self):
        """Collect parameter rows, format and maps for the view that writes."""
        cleaned = super().clean() or {}
        try:
            cleaned["parameter_rows"] = self._parameter_rows()
        except forms.ValidationError as exc:
            self.add_error(None, exc)
        fmt = str(cleaned.get("format") or "").strip()
        if fmt and fmt not in FORMATS:
            self.add_error("format", _("Format must be inline or block."))
        maps_text = str(cleaned.get("maps") or "").strip()
        if maps_text:
            try:
                maps = json.loads(maps_text)
            except json.JSONDecodeError:
                self.add_error("maps", _("Maps must be a JSON object."))
                maps = None
            if maps is not None and not isinstance(maps, dict):
                self.add_error("maps", _("Maps must be a JSON object."))
                maps = None
            cleaned["maps_value"] = maps
        else:
            cleaned["maps_value"] = None
        return cleaned


class MovePageForm(forms.Form):
    """Rename a page and optionally leave a redirect at the old title."""

    new_title = forms.CharField(
        label=_("New title"),
        max_length=255,
        widget=forms.TextInput(attrs={"class": "input", "autocomplete": "off"}),
    )
    reason = forms.CharField(
        label=_("Reason"),
        required=False,
        max_length=255,
        widget=forms.TextInput(attrs={"class": "input"}),
    )
    create_redirect = forms.BooleanField(
        label=_("Leave a redirect at the old title"),
        required=False,
        initial=True,
    )
    conflict_policy = forms.ChoiceField(
        label=_("If the new title is taken"),
        required=False,
        initial="fail",
        choices=[
            ("fail", _("Stop and report the conflict")),
            ("swap", _("Swap titles with the page that holds it")),
        ],
        widget=forms.Select(attrs={"class": "input"}),
        help_text=_("Swapping exchanges the two primary titles and leaves no redirect."),
    )


class DeletePageForm(forms.Form):
    """Confirm a soft deletion with a reason and the displayed revision."""

    reason = forms.CharField(
        label=_("Reason"),
        required=False,
        max_length=500,
        widget=forms.TextInput(attrs={"class": "input"}),
    )
    base_revid = forms.IntegerField(min_value=0, widget=forms.HiddenInput)


class UndeletePageForm(forms.Form):
    """Restore a soft-deleted page, recording the reason and a base revision."""

    reason = forms.CharField(
        label=_("Reason"),
        required=False,
        max_length=500,
        widget=forms.TextInput(attrs={"class": "input"}),
    )
    base_revid = forms.IntegerField(min_value=0, widget=forms.HiddenInput)


def _protection_level_choices() -> list[tuple[str, str]]:
    """Return the protection levels a browser caller may choose.

    ``open`` removes the row, and the two restricted levels match the service's
    ``ProtectionLevel`` values.
    """
    return [
        ("open", _("None")),
        ("autoconfirmed", _("Autoconfirmed")),
        ("sysop", _("Sysop")),
    ]


PROTECTION_FORM_ACTIONS = ("edit", "move", "delete", "create")
"""Protection actions the browser form edits, in display order."""


def _expiry_field() -> forms.DateTimeField:
    """Return one optional per-action protection expiry field."""
    return forms.DateTimeField(
        label=_("Expiry (optional)"),
        required=False,
        help_text=_("Leave blank for indefinite protection."),
        widget=forms.DateTimeInput(attrs={"class": "input", "type": "datetime-local"}),
    )


class ProtectPageForm(forms.Form):
    """Set edit, move, delete and create protection, each with its own expiry.

    Every action carries its own level, expiry and cascade flag so saving the
    form cannot silently clear a cascading row, a delete row, or an expiry that
    differs from the other actions. The legacy shared ``expires`` field is still
    accepted (hidden) and fills any per-action expiry left blank, for callers
    that post the old shape.
    """

    edit_level = forms.ChoiceField(label=_("Edit"), choices=_protection_level_choices)
    edit_expires = _expiry_field()
    edit_cascade = forms.BooleanField(
        label=_("Cascading protection"), required=False, widget=forms.CheckboxInput()
    )
    move_level = forms.ChoiceField(label=_("Move"), choices=_protection_level_choices)
    move_expires = _expiry_field()
    move_cascade = forms.BooleanField(
        label=_("Cascading protection"), required=False, widget=forms.CheckboxInput()
    )
    delete_level = forms.ChoiceField(
        label=_("Delete"), choices=_protection_level_choices, required=False
    )
    delete_expires = _expiry_field()
    delete_cascade = forms.BooleanField(
        label=_("Cascading protection"), required=False, widget=forms.CheckboxInput()
    )
    create_level = forms.ChoiceField(label=_("Create"), choices=_protection_level_choices)
    create_expires = _expiry_field()
    create_cascade = forms.BooleanField(
        label=_("Cascading protection"), required=False, widget=forms.CheckboxInput()
    )
    apply_expiry_to_retained = forms.BooleanField(
        label=_("Apply this expiry to groups the account already has"),
        required=False,
        help_text=_("Use this to change or clear the expiry of an existing grant."),
    )
    expires = forms.DateTimeField(
        label=_("Expiry (optional)"),
        required=False,
        widget=forms.HiddenInput,
    )
    protection_form_version = forms.CharField(required=False, widget=forms.HiddenInput)
    reason = forms.CharField(
        label=_("Reason"),
        required=False,
        max_length=500,
        widget=forms.TextInput(attrs={"class": "input"}),
    )
    base_revid = forms.IntegerField(min_value=0, widget=forms.HiddenInput)

    def clean(self):
        """Validate expiries and collect per-action expiry/cascade maps.

        A past expiry on any action is rejected, matching the protection
        service. ``expiries``/``cascades`` in the cleaned data are keyed by
        action and are what the view passes to the service.
        """
        cleaned = super().clean() or {}
        shared = cleaned.get("expires")
        expiries: dict[str, object] = {}
        cascades: dict[str, bool] = {}
        for action in PROTECTION_FORM_ACTIONS:
            expiry = cleaned.get(f"{action}_expires")
            if expiry is None and shared is not None and f"{action}_expires" not in self.data:
                expiry = shared
            if expiry is not None and expiry <= timezone.now():
                self.add_error(f"{action}_expires", _("The expiry must be in the future."))
            expiries[action] = expiry
            cascades[action] = bool(cleaned.get(f"{action}_cascade"))
        if shared is not None and shared <= timezone.now() and not self.errors:
            self.add_error("expires", _("The expiry must be in the future."))
        cleaned["expiries"] = expiries
        cleaned["cascades"] = cascades
        return cleaned


class UploadFileForm(forms.Form):
    """Upload one file and optionally choose its File-namespace title.

    ``base_revision`` is the displayed file revision for a new-version upload. It
    stays empty for a brand-new file; when it is stale the service rejects the
    upload with a conflict instead of replacing a version the editor never saw.
    """

    file = forms.FileField(
        label=_("File"),
        widget=forms.ClearableFileInput(attrs={"class": "input"}),
    )
    base_revision = forms.IntegerField(
        required=False,
        min_value=0,
        widget=forms.HiddenInput,
    )
    title = forms.CharField(
        label=_("File name"),
        required=False,
        max_length=255,
        widget=forms.TextInput(attrs={"class": "input"}),
    )
    license = forms.CharField(
        label=_("License"),
        required=False,
        max_length=100,
        widget=forms.TextInput(attrs={"class": "input", "list": "license-options"}),
    )
    description = forms.CharField(
        label=_("Description"),
        required=False,
        max_length=500,
        widget=forms.TextInput(attrs={"class": "input"}),
    )
    author = forms.CharField(
        label=_("Author"),
        required=False,
        max_length=255,
        widget=forms.TextInput(attrs={"class": "input"}),
    )
    source = forms.CharField(
        label=_("Source"),
        required=False,
        max_length=255,
        widget=forms.TextInput(attrs={"class": "input"}),
    )
    comment = forms.CharField(
        label=_("Comment"),
        required=False,
        max_length=500,
        widget=forms.TextInput(attrs={"class": "input"}),
    )
    tags = forms.CharField(
        label=_("Change tags"),
        required=False,
        max_length=255,
        help_text=_("Comma-separated tag names; unknown or inactive tags are rejected."),
        widget=forms.TextInput(
            attrs={
                "class": "input",
                "placeholder": _("For example: upload, mw-replace"),
                "autocomplete": "off",
            }
        ),
    )


class LoginForm(forms.Form):
    """Collect the credentials for the browser sign-in page."""

    username = forms.CharField(
        label=_("Username"),
        max_length=150,
        widget=forms.TextInput(attrs={"class": "input", "autocomplete": "username"}),
    )
    password = forms.CharField(
        label=_("Password"),
        strip=False,
        widget=forms.PasswordInput(attrs={"class": "input", "autocomplete": "current-password"}),
    )
    remember = forms.BooleanField(
        label=_("Keep me signed in on this device"),
        required=False,
        widget=forms.CheckboxInput(attrs={"class": "checkbox"}),
    )
    next = forms.CharField(required=False, widget=forms.HiddenInput)


def token_day_choices() -> list[tuple[str, str]]:
    """Return the token-lifetime choices allowed by the configured maximum."""
    maximum = settings.DJANKI_API_TOKEN_MAX_DAYS
    options = [days for days in (30, 90, 180, 365) if days <= maximum]
    if not options:
        options = [maximum]
    return [(str(days), _("%(days)d days") % {"days": days}) for days in options]


class ApiTokenCreateForm(forms.Form):
    """Collect a label and lifetime for a new API token."""

    label = forms.CharField(
        label=_("Label"),
        max_length=80,
        widget=forms.TextInput(attrs={"class": "input"}),
    )
    days = forms.ChoiceField(label=_("Expires in"), choices=token_day_choices())


class BotCredentialCreateForm(forms.Form):
    """Collect a name and lifetime for a new bot password."""

    name = forms.CharField(
        label=_("Name"),
        max_length=80,
        widget=forms.TextInput(attrs={"class": "input"}),
    )
    days = forms.ChoiceField(
        label=_("Expires in"),
        choices=[("0", _("Never"))] + token_day_choices(),
    )


class RegisterForm(CaptchaFormMixin, forms.Form):
    """Collect the fields needed to create an account."""

    username = forms.CharField(
        label=_("Username"),
        max_length=150,
        widget=forms.TextInput(attrs={"class": "input", "autocomplete": "username"}),
    )
    email = forms.EmailField(
        label=_("Email (optional)"),
        required=False,
        widget=forms.EmailInput(attrs={"class": "input", "autocomplete": "email"}),
    )
    password = forms.CharField(
        label=_("Password"),
        strip=False,
        widget=forms.PasswordInput(attrs={"class": "input", "autocomplete": "new-password"}),
    )


def language_choices() -> list[tuple[str, str]]:
    """Return the interface-language choices plus a site-default entry."""
    return [("", str(_("Site default")))] + [
        (code, str(label)) for code, label in settings.LANGUAGES
    ]


class PreferencesProfileForm(forms.Form):
    """Collect the public profile, language and timezone."""

    real_name = forms.CharField(
        label=_("Real name (optional)"),
        required=False,
        max_length=100,
        widget=forms.TextInput(attrs={"class": "input", "autocomplete": "name"}),
    )
    signature = forms.CharField(
        label=_("Signature"),
        required=False,
        max_length=255,
        help_text=_("Shown when you sign a talk-page message; leave blank for your username."),
        widget=forms.TextInput(attrs={"class": "input"}),
    )
    language = forms.ChoiceField(
        label=_("Interface language"),
        required=False,
        widget=forms.Select(attrs={"class": "input"}),
    )
    text_direction = forms.ChoiceField(
        label=ui_text("Text direction"),
        required=False,
        choices=(
            ("", ui_text("Automatic (follow the language)")),
            ("ltr", ui_text("Left to right")),
            ("rtl", ui_text("Right to left")),
        ),
        help_text=ui_text(
            "Automatic mirrors the layout only for a right-to-left interface language."
        ),
        widget=forms.Select(attrs={"class": "input"}),
    )
    timezone = forms.CharField(
        label=_("Timezone"),
        required=False,
        max_length=64,
        help_text=_("An IANA name such as Asia/Shanghai or Europe/Berlin."),
        widget=forms.TextInput(
            attrs={"class": "input", "placeholder": "Asia/Shanghai", "list": "timezone-list"}
        ),
    )

    def __init__(self, *args, **kwargs):
        """Populate the language choices at request time."""
        super().__init__(*args, **kwargs)
        cast(forms.ChoiceField, self.fields["language"]).choices = language_choices()


class PreferencesRecentChangesForm(forms.Form):
    """Default filters for Special:RecentChanges."""

    days = forms.IntegerField(
        label=_("Days to show"),
        min_value=1,
        max_value=3650,
        widget=forms.NumberInput(attrs={"class": "input", "min": 1, "max": 3650}),
    )
    limit = forms.IntegerField(
        label=_("Rows to show"),
        min_value=1,
        max_value=500,
        widget=forms.NumberInput(attrs={"class": "input", "min": 1, "max": 500}),
    )
    hide_minor = forms.BooleanField(label=_("Hide minor edits"), required=False)
    hide_bots = forms.BooleanField(label=_("Hide bot edits"), required=False)
    hide_anons = forms.BooleanField(label=_("Hide anonymous edits"), required=False)
    hide_patrolled = forms.BooleanField(label=_("Hide patrolled edits"), required=False)
    hide_myself = forms.BooleanField(label=_("Hide my own edits"), required=False)


class PreferencesWatchlistForm(forms.Form):
    """Display and watch-on-change defaults for the watchlist."""

    days = forms.IntegerField(
        label=_("Days to show"),
        min_value=1,
        max_value=3650,
        widget=forms.NumberInput(attrs={"class": "input", "min": 1, "max": 3650}),
    )
    limit = forms.IntegerField(
        label=_("Rows to show"),
        min_value=1,
        max_value=500,
        widget=forms.NumberInput(attrs={"class": "input", "min": 1, "max": 500}),
    )
    hide_minor = forms.BooleanField(label=_("Hide minor edits"), required=False)
    hide_bots = forms.BooleanField(label=_("Hide bot edits"), required=False)
    watch_on_edit = forms.BooleanField(label=_("Watch pages I edit"), required=False)
    watch_on_create = forms.BooleanField(label=_("Watch pages I create"), required=False)
    watchlist_email = forms.BooleanField(
        label=_("Email me when a watched page changes"),
        required=False,
    )


class PreferencesNotificationsForm(forms.Form):
    """In-app notification delivery switch."""

    in_app = forms.BooleanField(
        label=_django("Show in-app notifications"),
        help_text=_django("Watchlist, patrol, rollback, block and thanks messages in this wiki."),
        required=False,
    )


class PreferencesEmailForm(forms.Form):
    """Email opt-in switches."""

    email_allow = forms.BooleanField(
        label=_("Allow other users to email me"),
        required=False,
    )
    email_allow_new_users = forms.BooleanField(
        label=_("Allow email from brand-new users"),
        required=False,
    )


class PreferencesGadgetsForm(forms.Form):
    """Choose which site gadgets run for this account.

    The choices are the currently valid gadget page titles. A checkbox list
    stores the complete selection, so unchecking a default gadget disables it.
    """

    gadgets = forms.MultipleChoiceField(
        label="Gadgets",
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )

    def __init__(self, *args, available=(), **kwargs):
        """Fill the choices from the validated gadget registry."""
        super().__init__(*args, **kwargs)
        self.fields["gadgets"].choices = [  # type: ignore[attr-defined]
            (str(gadget["name"]), str(gadget["title"])) for gadget in available
        ]


class EmailAddressForm(forms.Form):
    """Set a new email address; the change needs confirmation by email."""

    email = forms.EmailField(
        label=_("Email address"),
        required=False,
        widget=forms.EmailInput(attrs={"class": "input", "autocomplete": "email"}),
    )


class ChangePasswordForm(forms.Form):
    """Change the signed-in user's password with the current one as proof."""

    current_password = forms.CharField(
        label=_("Current password"),
        strip=False,
        widget=forms.PasswordInput(attrs={"class": "input", "autocomplete": "current-password"}),
    )
    new_password = forms.CharField(
        label=_("New password"),
        strip=False,
        min_length=MIN_PASSWORD_LENGTH,
        widget=forms.PasswordInput(attrs={"class": "input", "autocomplete": "new-password"}),
    )
    confirm_password = forms.CharField(
        label=_("Repeat new password"),
        strip=False,
        widget=forms.PasswordInput(attrs={"class": "input", "autocomplete": "new-password"}),
    )

    def clean(self):
        """Reject mismatched passwords."""
        cleaned = super().clean() or {}
        if cleaned.get("new_password") != cleaned.get("confirm_password"):
            raise forms.ValidationError(_("The two new passwords do not match."))
        return cleaned


class TOTPCodeForm(forms.Form):
    """Collect a six-digit authenticator code or a recovery code.

    The labels stay plain English rather than ``ui_lazy`` strings so this change
    does not require regenerating the interface-message registry in the same
    commit. The coordinator can translate them when the registry is next rebuilt.
    """

    code = forms.CharField(
        label="Authentication code",
        max_length=32,
        strip=True,
        widget=forms.TextInput(
            attrs={
                "class": "input",
                "autocomplete": "one-time-code",
                "inputmode": "text",
                "autocapitalize": "characters",
                "spellcheck": "false",
            }
        ),
    )


class TOTPPasswordCodeForm(forms.Form):
    """Require the current password and a code before changing the factor."""

    password = forms.CharField(
        label="Current password",
        strip=False,
        widget=forms.PasswordInput(attrs={"class": "input", "autocomplete": "current-password"}),
    )
    code = forms.CharField(
        label="Authentication or recovery code",
        max_length=32,
        strip=True,
        widget=forms.TextInput(
            attrs={
                "class": "input",
                "autocomplete": "one-time-code",
                "autocapitalize": "characters",
                "spellcheck": "false",
            }
        ),
    )


class TOTPDisableForm(TOTPPasswordCodeForm):
    """Confirm disabling two-factor authentication."""


class TOTPRegenerateForm(TOTPPasswordCodeForm):
    """Confirm replacing every recovery code."""


class PasswordResetRequestForm(CaptchaFormMixin, forms.Form):
    """Ask for a reset link by username or address."""

    identifier = forms.CharField(
        label=_("Username or email address"),
        max_length=254,
        widget=forms.TextInput(attrs={"class": "input", "autocomplete": "username"}),
    )


class SetPasswordForm(forms.Form):
    """Choose a new password from a reset link."""

    new_password = forms.CharField(
        label=_("New password"),
        strip=False,
        min_length=MIN_PASSWORD_LENGTH,
        widget=forms.PasswordInput(attrs={"class": "input", "autocomplete": "new-password"}),
    )
    confirm_password = forms.CharField(
        label=_("Repeat new password"),
        strip=False,
        widget=forms.PasswordInput(attrs={"class": "input", "autocomplete": "new-password"}),
    )

    def clean(self):
        """Reject mismatched passwords."""
        cleaned = super().clean() or {}
        if cleaned.get("new_password") != cleaned.get("confirm_password"):
            raise forms.ValidationError(_("The two new passwords do not match."))
        return cleaned


class EmailUserForm(forms.Form):
    """Compose a wiki-mediated email."""

    subject = forms.CharField(
        label=_("Subject"),
        max_length=200,
        widget=forms.TextInput(attrs={"class": "input"}),
    )
    body = forms.CharField(
        label=_("Message"),
        max_length=5000,
        widget=forms.Textarea(attrs={"class": "textarea", "rows": 8}),
    )


class UserRightsForm(forms.Form):
    """Set the groups for one account."""

    user = forms.CharField(
        label=_("Username"),
        max_length=150,
        widget=forms.TextInput(attrs={"class": "input", "autocomplete": "off"}),
    )
    groups = forms.MultipleChoiceField(
        label=_("Groups"),
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )
    reason = forms.CharField(
        label=_("Reason"),
        required=False,
        max_length=255,
        widget=forms.TextInput(attrs={"class": "input"}),
    )
    expires = forms.DateTimeField(
        label=_("Expiry (optional)"),
        required=False,
        help_text=_("Leave blank for an indefinite grant."),
        widget=forms.DateTimeInput(attrs={"class": "input", "type": "datetime-local"}),
    )

    def __init__(self, *args, actor=None, **kwargs):
        """Populate the group choices the acting account may change."""
        super().__init__(*args, **kwargs)
        choices = [(option["name"], option["label"]) for option in assignable_group_options(actor)]
        cast(forms.MultipleChoiceField, self.fields["groups"]).choices = choices

    def clean_expires(self):
        """Reject an expiry in the past."""
        expires = self.cleaned_data.get("expires")
        if expires is not None and expires <= timezone.now():
            raise forms.ValidationError(_("The expiry must be in the future."))
        return expires


class RenameUserForm(forms.Form):
    """Rename one account and optionally move its user and user-talk pages."""

    user = forms.CharField(
        label=_("Current username"),
        max_length=150,
        widget=forms.TextInput(attrs={"class": "input", "autocomplete": "off"}),
    )
    new_username = forms.CharField(
        label=_("New username"),
        max_length=150,
        widget=forms.TextInput(attrs={"class": "input", "autocomplete": "off"}),
    )
    reason = forms.CharField(
        label=_("Reason"),
        required=False,
        max_length=500,
        widget=forms.TextInput(attrs={"class": "input"}),
    )
    move_pages = forms.BooleanField(
        label=_("Move the User: and User talk: pages"),
        required=False,
        initial=True,
        help_text=_("Leaves no redirect at the old user-page titles."),
    )


def _block_action_choices() -> list[tuple[str, str]]:
    """Return the partial-block action whitelist with display labels."""
    return [
        ("edit", _("Edit pages")),
        ("create", _("Create pages")),
        ("move", _("Move pages")),
        ("delete", _("Delete pages")),
        ("upload", _("Upload files")),
        ("email", _("Send email")),
    ]


def _namespace_choices() -> list[tuple[str, str]]:
    """Return selectable namespace restrictions from the registry."""
    return [
        (str(number), definition["name"] or _("(Main)"))
        for number, definition in sorted(namespace_registry().items())
    ]


class NukeForm(forms.Form):
    """Collect a case-insensitive title prefix and scope for mass deletion."""

    pattern = forms.CharField(
        label=_("Title prefix"),
        max_length=255,
        widget=forms.TextInput(attrs={"class": "input", "autocomplete": "off"}),
    )
    namespace = forms.ChoiceField(
        label=_("Namespace"),
        choices=_namespace_choices,
        initial="0",
        widget=forms.Select(attrs={"class": "input"}),
    )
    limit = forms.IntegerField(
        label=_("Limit"),
        min_value=1,
        max_value=500,
        required=False,
        initial=100,
        help_text=_("Maximum number of pages to show or delete (1–500)."),
        widget=forms.NumberInput(attrs={"class": "input", "min": 1, "max": 500}),
    )
    reason = forms.CharField(
        label=_("Reason"),
        required=False,
        max_length=500,
        widget=forms.TextInput(attrs={"class": "input"}),
    )


def _replace_namespace_choices() -> list[tuple[str, str]]:
    """Return namespace options for replace-text, with an "all" entry."""
    return [("", _("All namespaces")), *_namespace_choices()]


class ReplaceTextForm(forms.Form):
    """Collect a literal or regular-expression search and replacement.

    ``dry_run`` defaults to checked so a submitted form previews matches without
    writing; unchecking it applies the replacement to every matched page the
    performer may edit. The service enforces the same bounds again.
    """

    search = forms.CharField(
        label=_("Search"),
        max_length=MAX_PATTERN_LENGTH,
        strip=False,
        widget=forms.TextInput(attrs={"class": "input", "autocomplete": "off"}),
    )
    replacement = forms.CharField(
        label=_("Replace with"),
        required=False,
        max_length=MAX_REPLACEMENT_LENGTH,
        strip=False,
        widget=forms.Textarea(attrs={"class": "textarea", "rows": 2}),
    )
    namespace = forms.ChoiceField(
        label=_("Namespace"),
        choices=_replace_namespace_choices,
        required=False,
        initial="",
        widget=forms.Select(attrs={"class": "input"}),
    )
    category = forms.CharField(
        label=_("Category"),
        required=False,
        max_length=255,
        widget=forms.TextInput(attrs={"class": "input", "autocomplete": "off"}),
        help_text=_("Only replace text in pages in this category."),
    )
    regex = forms.BooleanField(
        label=_("Regular expression"),
        required=False,
        help_text=_("Treat the search as a regular expression and the replacement as a template."),
    )
    case_sensitive = forms.BooleanField(
        label=_("Match case"),
        required=False,
    )
    minor = forms.BooleanField(
        label=_("This is a minor edit"),
        required=False,
    )
    summary = forms.CharField(
        label=_("Edit summary"),
        required=False,
        max_length=255,
        widget=forms.TextInput(attrs={"class": "input", "maxlength": 500}),
    )
    tags = forms.CharField(
        label=_("Change tags"),
        required=False,
        max_length=255,
        help_text=_("Comma-separated tag names; unknown or inactive tags are rejected."),
        widget=forms.TextInput(attrs={"class": "input", "autocomplete": "off"}),
    )
    dry_run = forms.BooleanField(
        label=_("Preview only (dry run)"),
        required=False,
        initial=True,
        help_text=_("Report matches without writing any page or revision."),
    )
    limit = forms.IntegerField(
        label=_("Page limit"),
        min_value=1,
        max_value=MAX_REPLACE_LIMIT,
        required=False,
        initial=DEFAULT_REPLACE_LIMIT,
        help_text=_("Maximum number of pages to inspect (1–500)."),
        widget=forms.NumberInput(attrs={"class": "input", "min": 1, "max": MAX_REPLACE_LIMIT}),
    )

    def clean_search(self) -> str:
        """Reject a whitespace-only search term."""
        value = self.cleaned_data.get("search", "")
        if not value.strip():
            raise forms.ValidationError(_("A search string is required."))
        return value

    def clean_namespace(self) -> str:
        """Default an omitted namespace to the "all namespaces" sentinel."""
        return self.cleaned_data.get("namespace") or ""


class BlockForm(forms.Form):
    """Place a block on a user, IP address or CIDR range."""

    target = forms.CharField(
        label=_("User, IP address or range"),
        max_length=150,
        widget=forms.TextInput(attrs={"class": "input", "autocomplete": "off"}),
    )
    reason = forms.CharField(
        label=_("Reason"),
        required=False,
        max_length=500,
        widget=forms.TextInput(attrs={"class": "input"}),
    )
    expires = forms.DateTimeField(
        label=_("Expiry (optional)"),
        required=False,
        widget=forms.DateTimeInput(attrs={"class": "input", "type": "datetime-local"}),
    )
    autoblock = forms.BooleanField(label=_("Autoblock the last used IP"), required=False)
    no_create = forms.BooleanField(label=_("Prevent account creation"), required=False)
    noemail = forms.BooleanField(
        label=_("Prevent email"),
        required=False,
        initial=True,
        help_text=_("The blocked account cannot use wiki-mediated email."),
    )
    allow_usertalk = forms.BooleanField(
        label=_("Allow editing their own talk page"),
        required=False,
        help_text=_("Only the target's own User talk: page is exempted."),
    )
    hide_user = forms.BooleanField(
        label=_("Hide username from block logs and listings"),
        required=False,
        help_text=_("Requires the hide-user right. The block itself remains visible."),
    )
    soft = forms.BooleanField(
        label=_("Soft block (reject writes, allow reads)"),
        required=False,
        help_text=_("Only applies to IP and range targets."),
    )
    action_restrictions = forms.MultipleChoiceField(
        label=_("Restrict actions"),
        choices=_block_action_choices,
        required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text=_("A partial block restricts only the checked actions."),
    )
    page_restrictions = forms.CharField(
        label=_("Restrict pages"),
        required=False,
        widget=forms.Textarea(attrs={"class": "textarea", "rows": 2}),
        help_text=_("One page title per line. Adds a partial page restriction."),
    )
    namespace_restrictions = forms.MultipleChoiceField(
        label=_("Restrict namespaces"),
        choices=_namespace_choices,
        required=False,
        widget=forms.SelectMultiple(attrs={"class": "input"}),
        help_text=_("A partial block restricts only the selected namespaces."),
    )

    def clean_expires(self):
        """Reject an expiry in the past."""
        expires = self.cleaned_data.get("expires")
        if expires is not None and expires <= timezone.now():
            raise forms.ValidationError(_("The expiry must be in the future."))
        return expires

    def clean(self):
        """Reject hide-user combined with any partial restriction."""
        cleaned = super().clean() or {}
        has_restrictions = bool(
            cleaned.get("action_restrictions")
            or cleaned.get("page_restrictions", "").strip()
            or cleaned.get("namespace_restrictions")
        )
        if has_restrictions and cleaned.get("hide_user"):
            self.add_error(
                "hide_user",
                _("Hiding a username cannot be combined with partial restrictions."),
            )
        return cleaned


class ExportForm(forms.Form):
    """Collect pages, prefix and revision scope for a MediaWiki XML export."""

    titles = forms.CharField(
        label=_("Titles"),
        required=False,
        strip=False,
        widget=forms.Textarea(attrs={"class": "textarea", "rows": 8}),
        help_text=_("One page title per line. Missing or unreadable titles are skipped."),
    )
    title_prefix = forms.CharField(
        label=_("Title prefix"),
        required=False,
        max_length=255,
        widget=forms.TextInput(attrs={"class": "input", "autocomplete": "off"}),
        help_text=_("Adds every page in the namespace whose title starts with this prefix."),
    )
    namespace = forms.ChoiceField(
        label=_("Namespace"),
        choices=_namespace_choices,
        required=False,
        initial="0",
        widget=forms.Select(attrs={"class": "input"}),
    )
    history = forms.BooleanField(
        label=_("Include all revisions"),
        required=False,
        help_text=_("Exports every revision the caller may read, oldest first."),
    )
    limit = forms.IntegerField(
        label=_("Limit"),
        min_value=1,
        max_value=MAX_EXPORT_LIMIT,
        required=False,
        initial=DEFAULT_EXPORT_LIMIT,
        help_text=_("Maximum number of pages (1–1000)."),
        widget=forms.NumberInput(attrs={"class": "input", "min": 1, "max": MAX_EXPORT_LIMIT}),
    )

    def clean_titles(self) -> list[str]:
        """Split the textarea into one stripped title per line."""
        raw = self.cleaned_data.get("titles", "")
        return [line.strip() for line in raw.splitlines() if line.strip()]

    def clean_namespace(self) -> str:
        """Default an omitted namespace to the main namespace."""
        return self.cleaned_data.get("namespace") or "0"


class ImportForm(forms.Form):
    """Collect an XML upload, conflict policy and dry-run choice for import."""

    file = forms.FileField(
        label=_("XML file"),
        widget=forms.ClearableFileInput(attrs={"class": "input", "accept": ".xml,text/xml"}),
        help_text=_("A MediaWiki XML export, up to 10 MiB."),
    )
    conflict = forms.ChoiceField(
        label=_("When the title already exists"),
        choices=[
            (CONFLICT_NO_OVERWRITE, _("Skip the imported page")),
            (CONFLICT_OVERWRITE, _("Add the imported revision to the existing page")),
        ],
        initial=CONFLICT_NO_OVERWRITE,
        widget=forms.Select(attrs={"class": "input"}),
    )
    assign_free_titles = forms.BooleanField(
        label=_("Assign a free title when the imported title is taken"),
        required=False,
        help_text=_("Creates 'Title (imported)' instead of skipping the page."),
    )
    dry_run = forms.BooleanField(
        label=_("Preview only (dry run)"),
        required=False,
        initial=True,
        help_text=_("Report what would happen without writing any page or revision."),
    )

    def clean_file(self):
        """Reject a file larger than the service's import ceiling."""
        uploaded = self.cleaned_data["file"]
        if uploaded.size is not None and uploaded.size > MAX_IMPORT_BYTES:
            raise forms.ValidationError(_("The XML file exceeds the 10 MiB import limit."))
        return uploaded


class UnblockForm(forms.Form):
    """Lift every active block for a user, IP address or range, or one block id."""

    target = forms.CharField(
        label=_("User, IP address, range or #block ID"),
        max_length=150,
        help_text=_("Use #123 to lift exactly one block from the list."),
        widget=forms.TextInput(attrs={"class": "input", "autocomplete": "off"}),
    )
    reason = forms.CharField(
        label=_("Reason"),
        required=False,
        max_length=500,
        widget=forms.TextInput(attrs={"class": "input"}),
    )


MAX_EXPAND_TEMPLATES_INPUT = 200_000
"""Largest wikitext body Special:ExpandTemplates accepts.

The transclusion service already bounds template count, output size and wall
clock time; this cap stops a single request from uploading an unreasonable body
before expansion starts.
"""


class MergeHistoryLookupForm(forms.Form):
    """Ask for the source and destination pages whose histories to inspect."""

    source = forms.CharField(
        label=_("Source page"),
        max_length=255,
        widget=forms.TextInput(attrs={"class": "input", "autocomplete": "off"}),
        help_text=_("The page whose older revisions will move."),
    )
    destination = forms.CharField(
        label=_("Destination page"),
        max_length=255,
        widget=forms.TextInput(attrs={"class": "input", "autocomplete": "off"}),
        help_text=_("The page that keeps its current content and receives the history."),
    )


class MergeHistoryForm(forms.Form):
    """Confirm a history merge and the source revision that ends it."""

    source = forms.CharField(
        label=_("Source page"),
        max_length=255,
        widget=forms.HiddenInput,
    )
    destination = forms.CharField(
        label=_("Destination page"),
        max_length=255,
        widget=forms.HiddenInput,
    )
    cutoff_revid = forms.IntegerField(
        label=_("Move revisions up to"),
        min_value=1,
        widget=forms.HiddenInput,
    )
    base_revid = forms.IntegerField(
        label=_("Destination revision"),
        min_value=1,
        widget=forms.HiddenInput,
    )
    reason = forms.CharField(
        label=_("Reason"),
        required=False,
        max_length=500,
        widget=forms.TextInput(attrs={"class": "input"}),
    )


class ComparePagesForm(forms.Form):
    """Ask for two pages or revisions to compare side by side."""

    page1 = forms.CharField(
        label=_("First page"),
        required=False,
        max_length=255,
        widget=forms.TextInput(attrs={"class": "input", "autocomplete": "off"}),
    )
    page2 = forms.CharField(
        label=_("Second page"),
        required=False,
        max_length=255,
        widget=forms.TextInput(attrs={"class": "input", "autocomplete": "off"}),
    )
    rev1 = forms.CharField(
        label=_("First revision"),
        required=False,
        max_length=255,
        widget=forms.TextInput(attrs={"class": "input", "autocomplete": "off"}),
        help_text=_("A revid or p{page_id}-r{number} slug; overrides the first page."),
    )
    rev2 = forms.CharField(
        label=_("Second revision"),
        required=False,
        max_length=255,
        widget=forms.TextInput(attrs={"class": "input", "autocomplete": "off"}),
        help_text=_("A revid or p{page_id}-r{number} slug; overrides the second page."),
    )

    def clean(self):
        """Require one page or revision on each side when either side is supplied."""
        cleaned = super().clean() or {}
        if not any(cleaned.get(field) for field in ("page1", "page2", "rev1", "rev2")):
            return cleaned
        if not (cleaned.get("page1") or cleaned.get("rev1")):
            raise forms.ValidationError(_("Provide the first page or revision."))
        if not (cleaned.get("page2") or cleaned.get("rev2")):
            raise forms.ValidationError(_("Provide the second page or revision."))
        return cleaned


class ExpandTemplatesForm(forms.Form):
    """Collect wikitext and an optional context title for expansion."""

    text = forms.CharField(
        label=_("Wikitext"),
        required=False,
        strip=False,
        widget=forms.Textarea(
            attrs={
                "class": "textarea textarea--source",
                "rows": 14,
                "spellcheck": "false",
                "autocomplete": "off",
            }
        ),
        help_text=_("Templates are expanded for display only; nothing is saved."),
    )
    title = forms.CharField(
        label=_("Context title (optional)"),
        required=False,
        max_length=255,
        widget=forms.TextInput(attrs={"class": "input", "autocomplete": "off"}),
        help_text=_("Used by page-dependent magic words such as PAGENAME."),
    )

    def clean_text(self) -> str:
        """Reject bodies larger than the expansion tool's input cap."""
        text = self.cleaned_data.get("text", "")
        if len(text) > MAX_EXPAND_TEMPLATES_INPUT:
            raise forms.ValidationError(
                _("The wikitext exceeds the %(limit)d-character expansion limit.")
                % {"limit": MAX_EXPAND_TEMPLATES_INPUT}
            )
        return text


class PurgeForm(forms.Form):
    """Ask which page's rendered output should be rebuilt."""

    title = forms.CharField(
        label=_("Page title"),
        max_length=255,
        widget=forms.TextInput(attrs={"class": "input", "autocomplete": "off"}),
    )


class InterwikiPrefixForm(forms.Form):
    """Add or update one interwiki prefix and its URL template."""

    interwiki_prefix = forms.CharField(
        label=_("Prefix"),
        max_length=64,
        widget=forms.TextInput(attrs={"class": "input", "autocomplete": "off"}),
        help_text=_("Letters, digits, underscores and hyphens; matching is case-insensitive."),
    )
    url_template = forms.CharField(
        label=_("URL template"),
        max_length=512,
        widget=forms.TextInput(attrs={"class": "input", "autocomplete": "off"}),
        help_text=_(
            "An absolute http(s) URL containing $1, for example https://example.org/wiki/$1."
        ),
    )
    language = forms.CharField(
        label=_("Language (optional)"),
        required=False,
        max_length=16,
        widget=forms.TextInput(attrs={"class": "input", "autocomplete": "off"}),
    )
    is_local = forms.BooleanField(
        label=_("Points at this wiki"),
        required=False,
        help_text=_("Registry metadata only; interwiki links still render as external links."),
    )

    def clean_interwiki_prefix(self):
        """Validate the prefix with the shared service rule."""
        try:
            return validate_interwiki_prefix(self.cleaned_data.get("interwiki_prefix", ""))
        except ContentValidationError as exc:
            raise forms.ValidationError(str(exc)) from exc

    def clean_url_template(self):
        """Validate the URL template with the shared service rule."""
        try:
            return validate_interwiki_url_template(self.cleaned_data.get("url_template", ""))
        except ContentValidationError as exc:
            raise forms.ValidationError(str(exc)) from exc

    def clean_language(self):
        """Validate the optional language tag with the shared service rule."""
        try:
            return validate_interwiki_language(self.cleaned_data.get("language", ""))
        except ContentValidationError as exc:
            raise forms.ValidationError(str(exc)) from exc


class SiteConfigForm(forms.Form):
    """Edit the singleton site configuration and DB blacklists (issue #27)."""

    site_name = forms.CharField(
        label=_("Site name"),
        max_length=255,
        widget=forms.TextInput(attrs={"class": "input", "autocomplete": "off"}),
    )
    anonymous_read = forms.BooleanField(label=_("Allow anonymous reading"), required=False)
    open_registration = forms.BooleanField(label=_("Open registration"), required=False)
    email_enabled = forms.BooleanField(label=_("Enable email"), required=False)
    autoconfirm_age_days = forms.IntegerField(
        label=_("Autoconfirm age (days)"),
        min_value=0,
        widget=forms.NumberInput(attrs={"class": "input", "min": "0"}),
    )
    autoconfirm_edit_count = forms.IntegerField(
        label=_("Autoconfirm edit count"),
        min_value=0,
        widget=forms.NumberInput(attrs={"class": "input", "min": "0"}),
    )
    title_blacklist = forms.CharField(
        label=_("Title blacklist"),
        required=False,
        help_text=_("One case-insensitive regular expression per line."),
        widget=forms.Textarea(attrs={"class": "textarea", "rows": 5, "spellcheck": "false"}),
    )
    username_blacklist = forms.CharField(
        label=_("Username blacklist"),
        required=False,
        help_text=_("One case-insensitive regular expression per line."),
        widget=forms.Textarea(attrs={"class": "textarea", "rows": 5, "spellcheck": "false"}),
    )
    spam_blacklist = forms.CharField(
        label=_("Spam blacklist"),
        required=False,
        help_text=_("One case-insensitive regular expression per line, matched against URLs."),
        widget=forms.Textarea(attrs={"class": "textarea", "rows": 5, "spellcheck": "false"}),
    )


class AdminCreateAccountForm(forms.Form):
    """Create an account on behalf of another person (issue #27)."""

    username = forms.CharField(
        label=_("Username"),
        max_length=150,
        widget=forms.TextInput(attrs={"class": "input", "autocomplete": "off"}),
    )
    password = forms.CharField(
        label=_("Temporary password"),
        min_length=MIN_PASSWORD_LENGTH,
        widget=forms.PasswordInput(attrs={"class": "input", "autocomplete": "new-password"}),
        help_text=_("Share it with the account owner through a safe channel."),
    )
    email = forms.EmailField(
        label=_("Email (optional)"),
        required=False,
        widget=forms.EmailInput(attrs={"class": "input", "autocomplete": "off"}),
    )


class RedirectForm(forms.Form):
    """Create or retarget a manual redirect page (issue #27)."""

    source_title = forms.CharField(
        label=_("Redirect title"),
        max_length=255,
        widget=forms.TextInput(attrs={"class": "input", "autocomplete": "off"}),
    )
    target_title = forms.CharField(
        label=_("Target title"),
        max_length=255,
        widget=forms.TextInput(attrs={"class": "input", "autocomplete": "off"}),
    )
    reason = forms.CharField(
        label=_("Reason"),
        required=False,
        max_length=255,
        widget=forms.TextInput(attrs={"class": "input"}),
    )


class SlotEditForm(forms.Form):
    """Add or edit one additional named revision slot (issue #27)."""

    role = forms.CharField(
        label=_("Slot role"),
        max_length=32,
        widget=forms.TextInput(attrs={"class": "input", "autocomplete": "off"}),
        help_text=_("A short identifier; main and properties are edited elsewhere."),
    )
    content_model = forms.ChoiceField(
        label=_("Content model"),
        choices=[(str(model), str(model.label)) for model in ContentModel],
        widget=forms.Select(attrs={"class": "input"}),
    )
    value = forms.CharField(
        label=_("Slot content"),
        required=False,
        strip=False,
        widget=forms.Textarea(attrs={"class": "textarea", "rows": 10, "spellcheck": "false"}),
        help_text=_("JSON slots must contain valid JSON."),
    )
    base_revid = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    comment = forms.CharField(
        label=_("Edit summary"),
        required=False,
        max_length=255,
        widget=forms.TextInput(attrs={"class": "input"}),
    )
