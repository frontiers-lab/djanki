"""Forms for the ``Special:Tags`` administration page."""

from __future__ import annotations

from django import forms

from apps.core.exceptions import ContentValidationError
from apps.core.services.tags import validate_tag_name
from apps.interface.services.messages import ui_lazy as _


class TagDefinitionForm(forms.Form):
    """Define a new change tag or update an existing one's presentation text.

    The slug is validated with the same helper the service uses, so the browser
    rejects an invalid name before the write path runs. The service still enforces
    permissions and validates again because forms are only one caller.
    """

    name = forms.CharField(
        label=_("Tag name"),
        max_length=64,
        help_text=_("A stable slug of 1–64 ASCII letters, digits, dots, underscores or hyphens."),
        widget=forms.TextInput(attrs={"class": "input", "autocomplete": "off"}),
    )
    display_name = forms.CharField(
        label=_("Display name"),
        required=False,
        max_length=255,
        help_text=_("Shown instead of the slug when set."),
        widget=forms.TextInput(attrs={"class": "input", "autocomplete": "off"}),
    )
    description = forms.CharField(
        label=_("Description"),
        required=False,
        widget=forms.Textarea(attrs={"class": "textarea", "rows": 3}),
    )

    def clean_name(self) -> str:
        """Return a valid tag slug, translating the service error for the form."""
        name = self.cleaned_data["name"].strip()
        try:
            return validate_tag_name(name)
        except ContentValidationError as exc:
            raise forms.ValidationError(
                _("Use 1–64 ASCII letters, digits, dots, underscores or hyphens.")
            ) from exc


class TagActivationForm(forms.Form):
    """Activate or deactivate one existing tag.

    ``active`` is a hidden boolean supplied by the per-row button, so the same form
    covers both directions and the service receives an explicit target state.
    """

    name = forms.CharField(max_length=64, widget=forms.HiddenInput)
    active = forms.BooleanField(required=False, widget=forms.HiddenInput)

    def clean_name(self) -> str:
        """Return the trimmed tag name."""
        return self.cleaned_data["name"].strip()
