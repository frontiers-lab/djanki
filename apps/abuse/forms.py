"""Forms for abuse-filter administration."""

from __future__ import annotations

from django import forms
from django.utils.translation import gettext_lazy as _


class AbuseFilterForm(forms.Form):
    """Collect one filter definition; the service validates rule and actions."""

    name = forms.CharField(
        label=_("Name"),
        max_length=255,
        widget=forms.TextInput(attrs={"class": "input", "autocomplete": "off"}),
    )
    description = forms.CharField(
        label=_("Description"),
        required=False,
        widget=forms.Textarea(attrs={"class": "textarea", "rows": 3}),
    )
    rule = forms.CharField(
        label=_("Rule"),
        widget=forms.Textarea(
            attrs={
                "class": "textarea",
                "rows": 6,
                "spellcheck": "false",
                "autocomplete": "off",
            }
        ),
        help_text=_(
            "Conditions over title, namespace, added_text, removed_text, summary, "
            "user_in_group, page_size_delta and user_edit_count, combined with "
            "and, or, not and parentheses."
        ),
    )
    actions = forms.CharField(
        label=_("Actions"),
        max_length=255,
        initial="log",
        widget=forms.TextInput(attrs={"class": "input", "autocomplete": "off"}),
        help_text=_("Comma-separated: warn, block, log, log:hidden or tag:<change-tag-name>."),
    )
    warning_message = forms.CharField(
        label=_("Warning or block message"),
        required=False,
        widget=forms.Textarea(attrs={"class": "textarea", "rows": 2}),
        help_text=_("Shown to the editor for warn, and returned when block refuses the edit."),
    )
    enabled = forms.BooleanField(
        label=_("Enabled"),
        required=False,
        initial=True,
        widget=forms.CheckboxInput(),
    )
