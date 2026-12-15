"""Content canonicalization, validation and deduplication."""

from __future__ import annotations

import copy
import hashlib
import json

from django.db import IntegrityError, transaction

from apps.core.constants import ContentModel
from apps.core.exceptions import ContentHashCollision, ContentValidationError
from apps.core.models.content import Content
from apps.core.titles import normalize_title


def canonicalize(value, content_model: str) -> str:
    """Serialize content into its canonical text form.

    JSON is serialized with sorted keys and compact separators so identical objects
    hash identically on SQLite and PostgreSQL.
    """
    if content_model == ContentModel.JSON:
        try:
            return json.dumps(
                value,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            )
        except (TypeError, ValueError) as exc:
            raise ContentValidationError("Properties must be valid JSON") from exc
    if not isinstance(value, str):
        raise ContentValidationError("Text content must be a string")
    return value


def canonicalize_main(value, content_model: str) -> str:
    """Return canonical text for a main-slot value.

    Text models store the string verbatim. A JSON main slot accepts either a
    Python value or the editor's JSON source string, validates it by parsing, and
    then re-serializes it canonically so identical documents hash identically.
    """
    if content_model == ContentModel.JSON:
        parsed = value
        if isinstance(value, str):
            try:
                parsed = json.loads(value)
            except (TypeError, ValueError) as exc:
                raise ContentValidationError("Page content must be valid JSON") from exc
        return canonicalize(parsed, ContentModel.JSON)
    if not isinstance(value, str):
        raise ContentValidationError("Text content must be a string")
    return value


def content_sha1(serialized: str) -> str:
    """Return the SHA-1 hex digest of UTF-8 encoded canonical text."""
    return hashlib.sha1(serialized.encode("utf-8")).hexdigest()


def _get_or_create_serialized(content_model: str, serialized: str) -> tuple[Content, bool]:
    """Return an existing or newly created ``Content`` row for canonical text."""
    digest = content_sha1(serialized)
    size = len(serialized.encode("utf-8"))

    existing = Content.objects.filter(content_model=content_model, sha1=digest).first()
    if existing is not None:
        if existing.data != serialized:
            raise ContentHashCollision(details={"content_model": content_model, "sha1": digest})
        return existing, False

    try:
        with transaction.atomic():
            content = Content.objects.create(
                content_model=content_model,
                data=serialized,
                sha1=digest,
                size=size,
            )
        return content, True
    except IntegrityError:
        existing = Content.objects.get(content_model=content_model, sha1=digest)
        if existing.data != serialized:
            raise ContentHashCollision(details={"content_model": content_model, "sha1": digest})
        return existing, False


def get_or_create_content(content_model: str, value) -> tuple[Content, bool]:
    """Return an existing or newly created ``Content`` row.

    Returns:
        A ``(content, created)`` tuple. ``created`` is true when a new row was
        inserted.

    Raises:
        ContentHashCollision: If an existing row with the same hash has different data.
    """
    if not isinstance(content_model, str) or not content_model.strip() or len(content_model) > 32:
        raise ContentValidationError(
            "content_model must be a non-empty identifier of 32 characters"
        )
    return _get_or_create_serialized(content_model, canonicalize(value, content_model))


def get_or_create_main_content(content_model: str, value) -> tuple[Content, bool]:
    """Return the ``Content`` row for a main-slot value.

    Unlike :func:`get_or_create_content`, this entry point understands the editor
    contract: a JSON main slot receives its JSON source as a string, which is
    validated and canonicalized before hashing. CSS and JavaScript are stored
    verbatim.

    Raises:
        ContentValidationError: If the model is invalid or JSON input does not parse.
        ContentHashCollision: If an existing row with the same hash has different data.
    """
    if not isinstance(content_model, str) or not content_model.strip() or len(content_model) > 32:
        raise ContentValidationError(
            "content_model must be a non-empty identifier of 32 characters"
        )
    return _get_or_create_serialized(content_model, canonicalize_main(value, content_model))


def validate_properties(value) -> dict:
    """Validate and return a properties object.

    The full object is validated on every property edit; titles are not merged
    partially. Unknown top-level keys are preserved for forward compatibility.
    """
    if not isinstance(value, dict):
        raise ContentValidationError("Properties must be a JSON object")
    if value.get("schema") != 1:
        raise ContentValidationError("Unsupported properties schema")

    # Server-managed: template expansion writes these after client validation, so a
    # client can neither add nor remove tracking categories by editing properties.
    value.pop("tracking_categories", None)

    titles = value.get("titles")
    if not isinstance(titles, dict):
        raise ContentValidationError("properties.titles must be an object")

    primary = titles.get("primary")
    if not isinstance(primary, str) or not primary.strip():
        raise ContentValidationError("properties.titles.primary is required")

    aliases = titles.get("aliases", [])
    if not isinstance(aliases, list) or any(not isinstance(item, str) for item in aliases):
        raise ContentValidationError("properties.titles.aliases must be a list of strings")

    primary_norm = normalize_title(primary)
    seen = {primary_norm.key}
    for alias in aliases:
        alias_norm = normalize_title(alias)
        if alias_norm.key == primary_norm.key:
            raise ContentValidationError("An alias cannot equal the primary title")
        if alias_norm.key in seen:
            raise ContentValidationError("Duplicate alias after title normalization")
        seen.add(alias_norm.key)

    redirect = value.get("redirect")
    if redirect is not None:
        if not isinstance(redirect, dict):
            raise ContentValidationError("properties.redirect must be an object or null")
        target = redirect.get("target_page_id")
        if not isinstance(target, int) or target <= 0:
            raise ContentValidationError("properties.redirect.target_page_id is required")

    categories = value.get("categories", [])
    if not isinstance(categories, list):
        raise ContentValidationError("properties.categories must be a list")
    for item in categories:
        if isinstance(item, str):
            if not item.strip():
                raise ContentValidationError("Category titles must be non-empty strings")
            continue
        if not isinstance(item, dict):
            raise ContentValidationError("Category entries must be strings or objects")
        unknown = set(item) - {"title", "sort_key"}
        if unknown:
            raise ContentValidationError("Category entries only accept title and sort_key")
        title = item.get("title")
        if not isinstance(title, str) or not title.strip():
            raise ContentValidationError("Category entries require a non-empty title")
        sort_key = item.get("sort_key", "")
        if not isinstance(sort_key, str) or len(sort_key) > 255:
            raise ContentValidationError("Category sort keys must be strings up to 255 characters")

    default_sort_key = value.get("default_sort_key", "")
    if not isinstance(default_sort_key, str) or len(default_sort_key) > 255:
        raise ContentValidationError(
            "properties.default_sort_key must be a string up to 255 characters"
        )

    infobox = value.get("infobox", {})
    if not isinstance(infobox, dict):
        raise ContentValidationError("properties.infobox must be an object")

    file_metadata = value.get("file")
    if file_metadata is not None:
        if not isinstance(file_metadata, dict):
            raise ContentValidationError("properties.file must be an object")
        # The four edited fields are strings; extra keys are preserved verbatim
        # for forward compatibility, like unknown top-level keys.
        for key in ("description", "license", "author", "source"):
            if key in file_metadata and not isinstance(file_metadata[key], str):
                raise ContentValidationError(f"properties.file.{key} must be a string")

    return value


def default_properties(primary_title: str) -> dict:
    """Return the standard properties object for a new page."""
    return {
        "schema": 1,
        "titles": {"primary": primary_title, "aliases": []},
        "redirect": None,
        "categories": [],
        "default_sort_key": "",
        "infobox": {},
    }


def copy_properties(value: dict) -> dict:
    """Return a deep copy of a properties object."""
    return copy.deepcopy(value)
