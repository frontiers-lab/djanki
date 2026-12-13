"""Input validation for the supported MediaWiki action API subset."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime

from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework import serializers

from apps.core.exceptions import InvalidTitle
from apps.core.namespaces import is_known_namespace, namespace_registry
from apps.core.titles import normalize_title
from apps.user.models.block import BLOCKABLE_ACTIONS


def _split_restriction_values(raw: str) -> list[str]:
    """Split a MediaWiki pipe/comma-separated restriction list."""
    return [item.strip() for item in raw.replace(",", "|").split("|") if item.strip()]


def _validate_namespace_restriction(value: str) -> None:
    """Raise ``ValueError`` unless ``value`` names a known namespace.

    Numeric ids and configured namespace names are accepted, mirroring the block
    service. The canonical value is produced later by the service.
    """
    if value.lstrip("-").isdigit():
        if not is_known_namespace(int(value)):
            raise ValueError(f"Unknown namespace: {value}")
        return
    folded = value.casefold().replace("_", " ")
    known = {
        definition["name"].casefold()
        for definition in namespace_registry().values()
        if definition["name"]
    }
    if folded not in known:
        raise ValueError(f"Unknown namespace: {value}")


class MediaWikiActionSerializer(serializers.Serializer):
    """Validate query, parse, edit, move, lifecycle, protection and upload parameters."""

    action = serializers.ChoiceField(
        choices=[
            "query",
            "parse",
            "opensearch",
            "edit",
            "move",
            "delete",
            "undelete",
            "protect",
            "upload",
            "watch",
            "options",
            "userrights",
            "block",
            "unblock",
            "patrol",
            "maniptags",
            "rollback",
            "compare",
            "expandtemplates",
            "purge",
            "paraminfo",
            "help",
            "emailuser",
            "thank",
        ]
    )
    format = serializers.ChoiceField(choices=["json", "xml"], required=False)
    formatversion = serializers.ChoiceField(choices=[1, 2], required=False, default=1)
    maxlag = serializers.IntegerField(required=False, min_value=0)
    assertion = serializers.ChoiceField(choices=["user", "bot", "anon"], required=False)
    assertuser = serializers.CharField(required=False, allow_blank=False, max_length=255)
    requestid = serializers.RegexField(r"^[\x20-\x7E]{0,255}$", required=False, allow_blank=True)
    curtimestamp = serializers.BooleanField(required=False, default=False)
    title = serializers.CharField(required=False)
    titles = serializers.CharField(required=False, allow_blank=True, default="")
    page = serializers.CharField(required=False)
    pageid = serializers.IntegerField(required=False, min_value=1)
    pageids = serializers.CharField(required=False, allow_blank=True, default="")
    revids = serializers.CharField(required=False, allow_blank=True, default="")
    generator = serializers.CharField(required=False, allow_blank=True, default="")
    gaplimit = serializers.IntegerField(required=False, default=10, min_value=1, max_value=500)
    gapnamespace = serializers.IntegerField(required=False, default=0)
    gapfrom = serializers.CharField(required=False, allow_blank=True, default="")
    gapcontinue = serializers.CharField(required=False, allow_blank=True, default="")
    gcmlimit = serializers.IntegerField(required=False, default=10, min_value=1, max_value=500)
    gcmtitle = serializers.CharField(required=False, allow_blank=True, default="")
    gcmnamespace = serializers.CharField(required=False, allow_blank=True, default="")
    gcmcontinue = serializers.IntegerField(required=False, default=0, min_value=0)
    cmlimit = serializers.IntegerField(required=False, default=10, min_value=1, max_value=500)
    cmtitle = serializers.CharField(required=False, allow_blank=True, default="")
    cmnamespace = serializers.CharField(required=False, allow_blank=True, default="")
    cmcontinue = serializers.IntegerField(required=False, default=0, min_value=0)
    summary = serializers.CharField(required=False, allow_blank=True, default="")
    token = serializers.CharField(required=False, allow_blank=True, default="")
    namespace = serializers.IntegerField(required=False, default=0)
    text = serializers.CharField(required=False, allow_blank=True)
    baserevid = serializers.IntegerField(required=False, min_value=1)
    comment = serializers.CharField(required=False, allow_blank=True, default="")
    minor = serializers.BooleanField(required=False, default=False)
    bot = serializers.BooleanField(required=False, default=False)
    from_title = serializers.CharField(required=False)
    to_title = serializers.CharField(required=False)
    noredirect = serializers.BooleanField(required=False, default=False)
    reason = serializers.CharField(required=False, allow_blank=True, default="")
    tags = serializers.CharField(required=False, allow_blank=True, default="")
    addtags = serializers.CharField(required=False, allow_blank=True, default="")
    removetags = serializers.CharField(required=False, allow_blank=True, default="")
    rctag = serializers.CharField(required=False, allow_blank=True, default="")
    tagfilter = serializers.CharField(required=False, allow_blank=True, default="")
    tgtag = serializers.CharField(required=False, allow_blank=True, default="")
    tglimit = serializers.IntegerField(required=False, default=10, min_value=1, max_value=500)
    tgcontinue = serializers.IntegerField(required=False, default=0, min_value=0)
    tgprop = serializers.CharField(required=False, allow_blank=True, default="name")
    protections = serializers.CharField(required=False, allow_blank=True, default="")
    expiry = serializers.CharField(required=False, allow_blank=True, default="")
    filename = serializers.CharField(required=False, allow_blank=False, max_length=255)
    fromrev = serializers.CharField(required=False, allow_blank=True, default="")
    torev = serializers.CharField(required=False, allow_blank=True, default="")
    fromtitle = serializers.CharField(required=False, allow_blank=True, default="")
    totitle = serializers.CharField(required=False, allow_blank=True, default="")
    target = serializers.CharField(required=False, allow_blank=True, default="")
    subject = serializers.CharField(required=False, allow_blank=True, default="")
    ccme = serializers.BooleanField(required=False, default=False)
    modules = serializers.CharField(required=False, allow_blank=True, default="")
    unwatch = serializers.BooleanField(required=False, default=False)
    user = serializers.CharField(required=False, allow_blank=True, default="")
    add = serializers.CharField(required=False, allow_blank=True, default="")
    remove = serializers.CharField(required=False, allow_blank=True, default="")
    revid = serializers.IntegerField(required=False, min_value=1)
    rev = serializers.IntegerField(required=False, min_value=1)
    id = serializers.IntegerField(required=False, min_value=1)
    nocreate = serializers.BooleanField(required=False, default=False)
    autoblock = serializers.BooleanField(required=False, default=False)
    softblock = serializers.BooleanField(required=False, default=False)
    noemail = serializers.BooleanField(required=False, default=True)
    allowusertalk = serializers.BooleanField(required=False, default=False)
    hideuser = serializers.BooleanField(required=False, default=False)
    pagerestrictions = serializers.CharField(required=False, allow_blank=True, default="")
    namespacerestrictions = serializers.CharField(required=False, allow_blank=True, default="")
    actionrestrictions = serializers.CharField(required=False, allow_blank=True, default="")
    patrolled = serializers.BooleanField(required=False, default=True)
    language = serializers.CharField(required=False, allow_blank=True)
    timezone = serializers.CharField(required=False, allow_blank=True)
    signature = serializers.CharField(required=False, allow_blank=True)
    rc_days = serializers.IntegerField(required=False, min_value=1, max_value=3650)
    rc_limit = serializers.IntegerField(required=False, min_value=1, max_value=500)
    hideminor = serializers.BooleanField(required=False)
    hidebots = serializers.BooleanField(required=False)
    hideanons = serializers.BooleanField(required=False)
    hidepatrolled = serializers.BooleanField(required=False)
    hidemyself = serializers.BooleanField(required=False)
    ucuser = serializers.CharField(required=False, allow_blank=True, default="")
    uclimit = serializers.IntegerField(required=False, default=10, min_value=1, max_value=500)
    ucnamespace = serializers.CharField(required=False, allow_blank=True, default="")
    ucstart = serializers.CharField(required=False, allow_blank=True, default="")
    ucend = serializers.CharField(required=False, allow_blank=True, default="")
    uctag = serializers.CharField(required=False, allow_blank=True, default="")
    ucshow = serializers.CharField(required=False, allow_blank=True, default="")
    ucyear = serializers.CharField(required=False, allow_blank=True, default="")
    ucmonth = serializers.CharField(required=False, allow_blank=True, default="")
    bkusers = serializers.CharField(required=False, allow_blank=True, default="")
    bkip = serializers.CharField(required=False, allow_blank=True, default="")
    bklimit = serializers.IntegerField(required=False, default=10, min_value=1, max_value=500)
    augroup = serializers.CharField(required=False, allow_blank=True, default="")
    auprefix = serializers.CharField(required=False, allow_blank=True, default="")
    auprop = serializers.CharField(required=False, allow_blank=True, default="")
    rctype = serializers.ChoiceField(
        choices=["all", "revision", "log"], required=False, default="all"
    )
    rclogtype = serializers.CharField(required=False, allow_blank=True, default="")
    rchide = serializers.CharField(required=False, allow_blank=True, default="")
    rcshow = serializers.CharField(required=False, allow_blank=True, default="")
    rcnamespace = serializers.CharField(required=False, allow_blank=True, default="")
    rcuser = serializers.CharField(required=False, allow_blank=True, default="")
    rcstart = serializers.CharField(required=False, allow_blank=True, default="")
    rcend = serializers.CharField(required=False, allow_blank=True, default="")
    wllimit = serializers.IntegerField(required=False, default=10, min_value=1, max_value=500)
    aulimit = serializers.IntegerField(required=False, default=10, min_value=1, max_value=500)
    aufrom = serializers.CharField(required=False, allow_blank=True, default="")
    aucontinue = serializers.CharField(required=False, allow_blank=True, default="")
    aclimit = serializers.IntegerField(required=False, default=10, min_value=1, max_value=500)
    acfrom = serializers.CharField(required=False, allow_blank=True, default="")
    accontinue = serializers.CharField(required=False, allow_blank=True, default="")
    prop = serializers.CharField(required=False, default="info")
    rvlimit = serializers.IntegerField(required=False, default=10, min_value=1, max_value=500)
    rvprop = serializers.CharField(
        required=False,
        default="ids|timestamp|user|comment|size|flags",
    )
    rvstart = serializers.CharField(required=False, allow_blank=True, default="")
    rvend = serializers.CharField(required=False, allow_blank=True, default="")
    rvdir = serializers.ChoiceField(choices=["older", "newer"], required=False, default="older")
    rvcontinue = serializers.CharField(required=False, allow_blank=True, default="")
    inprop = serializers.CharField(required=False, allow_blank=True, default="")
    clshow = serializers.CharField(required=False, allow_blank=True, default="")
    cllimit = serializers.IntegerField(required=False, default=10, min_value=1, max_value=500)
    clcontinue = serializers.IntegerField(required=False, default=0, min_value=0)
    pllimit = serializers.IntegerField(required=False, default=10, min_value=1, max_value=500)
    plcontinue = serializers.IntegerField(required=False, default=0, min_value=0)
    imlimit = serializers.IntegerField(required=False, default=10, min_value=1, max_value=500)
    imcontinue = serializers.IntegerField(required=False, default=0, min_value=0)
    iilimit = serializers.IntegerField(required=False, default=1, min_value=1, max_value=500)
    iicontinue = serializers.IntegerField(required=False, default=0, min_value=0)
    piprop = serializers.CharField(required=False, allow_blank=True, default="")
    meta = serializers.CharField(required=False, allow_blank=True, default="")
    list = serializers.CharField(required=False, default="")
    search = serializers.CharField(required=False, allow_blank=True, default="", max_length=255)
    limit = serializers.IntegerField(required=False, default=10, min_value=1, max_value=20)
    aplimit = serializers.IntegerField(required=False, default=10, min_value=1, max_value=500)
    srlimit = serializers.IntegerField(required=False, default=10, min_value=1, max_value=500)
    srsearch = serializers.CharField(required=False, allow_blank=True, default="")
    srnamespace = serializers.CharField(required=False, allow_blank=True, default="")
    rclimit = serializers.IntegerField(required=False, default=10, min_value=1, max_value=500)
    pssearch = serializers.CharField(required=False, allow_blank=True, default="")
    pslimit = serializers.IntegerField(required=False, default=10, min_value=1, max_value=500)
    letype = serializers.CharField(required=False, allow_blank=True, default="")
    lelimit = serializers.IntegerField(required=False, default=10, min_value=1, max_value=500)
    apcontinue = serializers.CharField(required=False, allow_blank=True, default="")
    pscontinue = serializers.CharField(required=False, allow_blank=True, default="")
    srcontinue = serializers.IntegerField(required=False, default=0, min_value=0)
    rccontinue = serializers.IntegerField(required=False, default=0, min_value=0)
    lecontinue = serializers.IntegerField(required=False, default=0, min_value=0)
    ailimit = serializers.IntegerField(required=False, default=10, min_value=1, max_value=500)
    aifrom = serializers.CharField(required=False, allow_blank=True, default="")
    aicontinue = serializers.CharField(required=False, allow_blank=True, default="")

    def to_internal_value(self, data):
        """Map the MediaWiki ``from``/``to``/``assert`` keys and drop ``continue``.

        ``from``, ``to``, ``assert`` and ``continue`` cannot be field names,
        and ``Field.get_value`` reads only ``field_name`` from input — ``source``
        remaps serialization output, not deserialization input.
        """
        if isinstance(data, Mapping) and (
            "from" in data or "to" in data or "continue" in data or "assert" in data
        ):
            # Index (not dict()) so QueryDict inputs keep their single-value form.
            remapped = {key: data[key] for key in data}
            if "from" in remapped:
                remapped.setdefault("from_title", remapped.pop("from"))
            if "to" in remapped:
                remapped.setdefault("to_title", remapped.pop("to"))
            if "assert" in remapped:
                remapped.setdefault("assertion", remapped.pop("assert"))
            # The generic continuation marker is metadata, not a field.
            remapped.pop("continue", None)
            data = remapped
        return super().to_internal_value(data)

    SUPPORTED_PROPS = frozenset(
        {
            "info",
            "revisions",
            "categories",
            "links",
            "images",
            "imageinfo",
            "fileusage",
            "pageimages",
        }
    )
    SUPPORTED_RVPROPS = frozenset(
        {"ids", "timestamp", "user", "comment", "size", "flags", "content", "tags"}
    )
    SUPPORTED_INPROPS = frozenset({"url", "protection", "watchers"})
    SUPPORTED_PIPROPS = frozenset({"name", "original", "thumbnail"})
    SUPPORTED_METAS = frozenset({"siteinfo", "userinfo", "tokens"})
    SUPPORTED_GENERATORS = frozenset({"allpages", "categorymembers"})
    SUPPORTED_LISTS = frozenset(
        {
            "allpages",
            "allimages",
            "allusers",
            "allcategories",
            "categorymembers",
            "search",
            "recentchanges",
            "prefixsearch",
            "logevents",
            "watchlist",
            "usercontribs",
            "blocks",
            "tags",
        }
    )
    SUPPORTED_TGPROPS = frozenset(
        {"name", "displayname", "description", "active", "defined", "count"}
    )

    def _csv_set(self, raw: str) -> set[str]:
        """Split a pipe- or comma-separated MediaWiki parameter value."""
        tokens = raw.replace("|", ",").split(",")
        return {token.strip() for token in tokens if token.strip()}

    def _parse_protections(self, raw: str) -> dict[str, str]:
        """Parse ``edit=sysop|move=autoconfirmed`` into a protection mapping.

        Raises:
            serializers.ValidationError: If no pair or a malformed pair is present.
        """
        protections: dict[str, str] = {}
        for pair in raw.split("|"):
            pair = pair.strip()
            if not pair:
                continue
            action, separator, level = pair.partition("=")
            if not separator or not action.strip() or not level.strip():
                raise serializers.ValidationError({"protections": "Use action=level pairs."})
            protections[action.strip()] = level.strip()
        if not protections:
            raise serializers.ValidationError(
                {"protections": "At least one protection is required."}
            )
        return protections

    def _parse_expiry(self, raw: str) -> datetime | None:
        """Parse a MediaWiki expiry value into an aware datetime or ``None``.

        Raises:
            serializers.ValidationError: If the value is not ISO-8601.
        """
        value = raw.strip()
        if value in ("", "infinite", "never"):
            return None
        parsed = parse_datetime(value)
        if parsed is None:
            raise serializers.ValidationError(
                {"expiry": "Use an ISO-8601 timestamp or 'infinite'."}
            )
        if timezone.is_naive(parsed):
            parsed = timezone.make_aware(parsed)
        return parsed

    def _parse_search_namespaces(self, raw: str) -> Sequence[int]:
        """Parse a pipe- or comma-separated ``srnamespace`` id list.

        Raises:
            serializers.ValidationError: If any value is not a known namespace id.
        """
        namespaces: list[int] = []
        invalid: list[str] = []
        for token in _split_restriction_values(raw):
            if token.isdigit() and is_known_namespace(int(token)):
                namespaces.append(int(token))
            else:
                invalid.append(token)
        if invalid:
            raise serializers.ValidationError(
                {"srnamespace": f"Unknown namespaces: {', '.join(sorted(set(invalid)))}"}
            )
        return sorted(set(namespaces))

    def _parse_title_list(self, raw: str) -> Sequence[str]:
        """Split a pipe-separated ``titles`` selector, dropping empty entries."""
        return [token.strip() for token in raw.split("|") if token.strip()]

    def _parse_id_list(self, raw: str, field: str) -> Sequence[int]:
        """Parse a pipe/comma-separated list of positive integer ids.

        The original order is kept and duplicates are dropped.

        Raises:
            serializers.ValidationError: If a token is not a positive integer.
        """
        seen: set[int] = set()
        values: list[int] = []
        for token in raw.replace(",", "|").split("|"):
            token = token.strip()
            if not token:
                continue
            if not token.isdigit() or int(token) < 1:
                raise serializers.ValidationError({field: f"Invalid id: {token}"})
            value = int(token)
            if value not in seen:
                seen.add(value)
                values.append(value)
        return values

    def _parse_timestamp(self, raw: str, field: str) -> datetime | None:
        """Parse an optional ISO-8601 revision boundary.

        Raises:
            serializers.ValidationError: If the value is not ISO-8601.
        """
        value = raw.strip()
        if not value:
            return None
        parsed = parse_datetime(value)
        if parsed is None:
            raise serializers.ValidationError({field: "Use an ISO-8601 timestamp."})
        if timezone.is_naive(parsed):
            parsed = timezone.make_aware(parsed)
        return parsed

    def validate(self, attrs):
        """Require the parameters appropriate to the selected action."""
        allowed_parameters = {*self.fields, "from", "to", "continue", "file", "assert"}
        unsupported = set(self.initial_data) - allowed_parameters
        if unsupported:
            raise serializers.ValidationError({"unsupported_parameters": sorted(unsupported)})
        list_modules: set[str] = set()
        if attrs["action"] == "query":
            list_modules = self._csv_set(attrs["list"])
            unknown_lists = list_modules - self.SUPPORTED_LISTS
            if unknown_lists:
                raise serializers.ValidationError({"list": sorted(unknown_lists)})
            if "search" in list_modules and not attrs["srsearch"].strip():
                raise serializers.ValidationError({"srsearch": "Search requires a query."})
            if "prefixsearch" in list_modules and not attrs["pssearch"].strip():
                raise serializers.ValidationError({"pssearch": "Prefix search requires a query."})
            if "usercontribs" in list_modules and not attrs["ucuser"].strip():
                raise serializers.ValidationError({"ucuser": "User contributions require a user."})
            if "blocks" in list_modules and not (attrs["bkusers"].strip() or attrs["bkip"].strip()):
                raise serializers.ValidationError(
                    {"bkusers": "Block lists require bkusers or bkip."}
                )
            if "tags" in list_modules:
                tgprops = self._csv_set(attrs["tgprop"]) or {"name"}
                unknown_tgprops = tgprops - self.SUPPORTED_TGPROPS
                if unknown_tgprops:
                    raise serializers.ValidationError({"tgprop": sorted(unknown_tgprops)})
                attrs["tgprop_set"] = tgprops
            props = self._csv_set(attrs["prop"])
            unknown_props = props - self.SUPPORTED_PROPS
            if unknown_props:
                raise serializers.ValidationError({"prop": sorted(unknown_props)})
            rvprops = self._csv_set(attrs["rvprop"])
            unknown_rvprops = rvprops - self.SUPPORTED_RVPROPS
            if unknown_rvprops:
                raise serializers.ValidationError({"rvprop": sorted(unknown_rvprops)})
            inprops = self._csv_set(attrs["inprop"])
            unknown_inprops = inprops - self.SUPPORTED_INPROPS
            if unknown_inprops:
                raise serializers.ValidationError({"inprop": sorted(unknown_inprops)})
            # MediaWiki defaults ``piprop`` to ``thumbnail|original``. Djanki has
            # no server-side scaling, so thumbnail URLs point at the original.
            piprops = self._csv_set(attrs["piprop"]) or {"thumbnail", "original"}
            unknown_piprops = piprops - self.SUPPORTED_PIPROPS
            if unknown_piprops:
                raise serializers.ValidationError({"piprop": sorted(unknown_piprops)})
            metas = self._csv_set(attrs["meta"])
            unknown_metas = metas - self.SUPPORTED_METAS
            if unknown_metas:
                raise serializers.ValidationError({"meta": sorted(unknown_metas)})
            if "categorymembers" in list_modules and not attrs["cmtitle"].strip():
                raise serializers.ValidationError(
                    {"cmtitle": "categorymembers requires a category title."}
                )
            generator = attrs["generator"].strip()
            if generator:
                if generator not in self.SUPPORTED_GENERATORS:
                    raise serializers.ValidationError({"generator": [generator]})
                if generator == "categorymembers" and not attrs["gcmtitle"].strip():
                    raise serializers.ValidationError(
                        {"gcmtitle": "generator=categorymembers requires a category title."}
                    )
            attrs["titles_set"] = self._parse_title_list(attrs["titles"])
            attrs["pageids_set"] = self._parse_id_list(attrs["pageids"], "pageids")
            attrs["revids_set"] = self._parse_id_list(attrs["revids"], "revids")
            attrs["rvstart_at"] = self._parse_timestamp(attrs["rvstart"], "rvstart")
            attrs["rvend_at"] = self._parse_timestamp(attrs["rvend"], "rvend")
            attrs["prop_set"] = props
            attrs["rvprop_set"] = rvprops
            attrs["inprop_set"] = inprops
            attrs["piprop_set"] = piprops
            attrs["meta_set"] = metas
            attrs["list_set"] = list_modules
            attrs["generator_name"] = generator
            attrs["srnamespace_set"] = self._parse_search_namespaces(attrs["srnamespace"])
            attrs["gcmnamespace_set"] = self._parse_search_namespaces(attrs["gcmnamespace"])
            attrs["cmnamespace_set"] = self._parse_search_namespaces(attrs["cmnamespace"])
        elif attrs["list"]:
            raise serializers.ValidationError({"list": "List modules are query-only."})
        if attrs["action"] == "opensearch":
            if not attrs["search"].strip():
                raise serializers.ValidationError({"search": "OpenSearch requires a query."})
            if "namespace" in self.initial_data:
                namespace = attrs["namespace"]
                if not is_known_namespace(namespace):
                    raise serializers.ValidationError(
                        {"namespace": f"Unknown namespace: {namespace}"}
                    )
                attrs["opensearch_namespaces"] = [namespace]
            else:
                attrs["opensearch_namespaces"] = None
        if attrs["action"] == "parse" and "page" not in attrs and "title" not in attrs:
            raise serializers.ValidationError({"page": "Parse requires a page or title."})
        if attrs["action"] == "upload" and "file" not in self.initial_data:
            raise serializers.ValidationError({"file": "This field is required."})
        if attrs["action"] == "protect":
            attrs["protection_set"] = self._parse_protections(attrs["protections"])
        if attrs["action"] == "maniptags" and not (
            attrs["tags"].strip() or attrs["addtags"].strip() or attrs["removetags"].strip()
        ):
            raise serializers.ValidationError(
                {"tags": "maniptags requires tags, addtags or removetags."}
            )
        if attrs["action"] == "rollback":
            if not attrs["user"].strip():
                raise serializers.ValidationError(
                    {"user": "Rollback requires the user whose edits to revert."}
                )
            if not attrs.get("title") and attrs.get("pageid") is None:
                raise serializers.ValidationError({"title": "Rollback requires title or pageid."})
        if attrs["action"] == "thank" and attrs.get("revid") is None and attrs.get("rev") is None:
            raise serializers.ValidationError({"revid": "Thank requires rev or revid."})
        if attrs["action"] in {"protect", "userrights", "block", "watch"}:
            attrs["expiry_at"] = self._parse_expiry(attrs["expiry"])
        if attrs["action"] == "compare":
            if not (
                attrs["fromrev"].strip() or attrs["fromtitle"].strip() or attrs.get("from_title")
            ):
                raise serializers.ValidationError(
                    {"fromrev": "compare requires fromrev or fromtitle."}
                )
            if not (attrs["torev"].strip() or attrs["totitle"].strip() or attrs.get("to_title")):
                raise serializers.ValidationError({"torev": "compare requires torev or totitle."})
        if attrs["action"] == "expandtemplates" and "text" not in attrs:
            raise serializers.ValidationError({"text": "expandtemplates requires text."})
        if attrs["action"] == "purge":
            if not (attrs["titles"].strip() or attrs["title"] or attrs["pageids"].strip()):
                raise serializers.ValidationError({"titles": "purge requires a title or pageid."})
            attrs["pageids_set"] = self._parse_id_list(attrs["pageids"], "pageids")
        if attrs["action"] == "paraminfo" and not attrs["modules"].strip():
            raise serializers.ValidationError({"modules": "paraminfo requires modules."})
        if attrs["action"] == "emailuser":
            if not attrs["target"].strip():
                raise serializers.ValidationError({"target": "emailuser requires a target user."})
            if not attrs["subject"].strip():
                raise serializers.ValidationError({"subject": "emailuser requires a subject."})
            if not attrs["text"].strip():
                raise serializers.ValidationError({"text": "emailuser requires a message."})
        has_selector = bool(
            attrs.get("titles_set")
            or attrs.get("pageids_set")
            or attrs.get("revids_set")
            or attrs.get("pageid") is not None
        )
        required_fields = {
            "query": (
                ()
                if list_modules
                or attrs.get("meta_set")
                or attrs.get("generator_name")
                or has_selector
                else ("title",)
            ),
            "parse": (),
            "opensearch": (),
            "edit": ("title", "text"),
            "move": ("from_title", "to_title", "baserevid"),
            "delete": ("title",),
            "undelete": ("title",),
            "protect": ("title",),
            "upload": (),
            "watch": ("title",),
            "options": (),
            "userrights": ("user",),
            "block": ("user",),
            "unblock": (),
            "patrol": ("revid",),
            "maniptags": ("revid",),
            "rollback": (),
            "compare": (),
            "expandtemplates": (),
            "purge": (),
            "paraminfo": (),
            "help": (),
            "emailuser": (),
            "thank": (),
        }[attrs["action"]]
        missing = [field for field in required_fields if field not in attrs]
        if missing:
            raise serializers.ValidationError(
                {field: "This field is required for this action." for field in missing}
            )
        if attrs["action"] == "unblock" and not (attrs.get("id") or attrs.get("user", "").strip()):
            raise serializers.ValidationError({"user": "Provide id or user for action=unblock."})
        if attrs["action"] != "block" and attrs.get("hideuser"):
            raise serializers.ValidationError(
                {"hideuser": "hideuser is only supported for action=block."}
            )
        if attrs["action"] == "block":
            target = attrs.get("user", "").strip()
            if attrs.get("hideuser") and not target:
                raise serializers.ValidationError({"hideuser": "hideuser requires a user target."})
            self._validate_block_restrictions(attrs)
        elif any(
            attrs.get(name)
            for name in ("pagerestrictions", "namespacerestrictions", "actionrestrictions")
        ):
            raise serializers.ValidationError(
                {
                    "actionrestrictions": (
                        "pagerestrictions, namespacerestrictions and actionrestrictions "
                        "are only supported for action=block."
                    )
                }
            )
        return attrs

    def _validate_block_restrictions(self, attrs: dict) -> None:
        """Validate the pipe-separated partial-block restriction parameters."""
        actions = _split_restriction_values(attrs.get("actionrestrictions", ""))
        pages = _split_restriction_values(attrs.get("pagerestrictions", ""))
        namespaces = _split_restriction_values(attrs.get("namespacerestrictions", ""))
        invalid_actions = sorted(
            {value for value in actions if value.casefold() not in BLOCKABLE_ACTIONS}
        )
        if invalid_actions:
            raise serializers.ValidationError(
                {
                    "actionrestrictions": (
                        f"Unknown block actions: {', '.join(invalid_actions)}. "
                        f"Expected one of {', '.join(sorted(BLOCKABLE_ACTIONS))}."
                    )
                }
            )
        for value in namespaces:
            try:
                _validate_namespace_restriction(value)
            except ValueError as exc:
                raise serializers.ValidationError({"namespacerestrictions": str(exc)}) from exc
        for value in pages:
            try:
                normalize_title(value)
            except InvalidTitle as exc:
                raise serializers.ValidationError(
                    {"pagerestrictions": f"Invalid page title {value!r}: {exc.message}"}
                ) from exc
        if attrs.get("hideuser") and (actions or pages or namespaces):
            raise serializers.ValidationError(
                {"hideuser": "hideuser cannot be combined with partial block restrictions"}
            )
