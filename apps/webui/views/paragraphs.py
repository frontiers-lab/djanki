"""Browser-facing paragraph locks and merge-proposal review."""

from __future__ import annotations

from django.http import (
    Http404,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseForbidden,
    HttpResponseNotAllowed,
    HttpResponseRedirect,
)
from django.shortcuts import render
from django.urls import reverse

from apps.interface.services.messages import ui
from apps.core.constants import MergeDecision
from apps.core.exceptions import DomainError, InvalidTitle, PageNotFound, RedirectLoop
from apps.core.models.page import Page
from apps.core.namespaces import namespace_name
from apps.core.permissions import can
from apps.core.services.locks import (
    active_paragraph_locks,
    claim_paragraph_lock,
    release_paragraph_lock,
)
from apps.core.services.paragraphs import ParagraphOp, paragraph_sha1, split_paragraph_segments
from apps.core.services.proposals import (
    apply_merge_proposal,
    decide_merge_proposal,
    get_page_merge_proposals,
    submit_paragraph_edit,
    withdraw_merge_proposal,
)
from apps.core.services.revisions import get_revision_state
from apps.core.services.titles import TitleResolution, resolve_title


def _full_title(page: Page) -> str:
    """Return the page's URL title with its namespace prefix."""
    title = page.primary_title or f"Page {page.pk}"
    name = namespace_name(page.namespace)
    return f"{name}:{title}" if name else title


def _paragraphs_url(page: Page) -> str:
    """Return the paragraph review URL for a page."""
    return reverse("wiki-paragraphs", kwargs={"title": _full_title(page)})


def _resolve_page(request, title: str) -> tuple[TitleResolution, Page]:
    """Resolve a readable page or raise ``Http404``."""
    try:
        resolution = resolve_title(title)
    except (InvalidTitle, PageNotFound, RedirectLoop) as exc:
        raise Http404 from exc
    page = resolution.page
    if not can(request.user, "read", page):
        raise Http404
    return resolution, page


def _current_revision_id(page: Page) -> int:
    """Return the page's current revision id or raise ``Http404``."""
    if page.current_revision_id is None:
        raise Http404
    return page.current_revision_id


def _submitted_base_revid(request, page: Page) -> int | None:
    """Parse the form-submitted ``base_revid``, falling back to current when omitted."""
    raw = request.POST.get("base_revid")
    if raw is None or raw == "":
        return _current_revision_id(page)
    try:
        parsed = int(raw)
    except ValueError:
        return None
    return parsed if parsed > 0 else None


def _service_error(exc: DomainError) -> HttpResponse:
    """Render a domain error with its HTTP status."""
    return HttpResponse(str(exc), status=getattr(exc, "http_status", 400))


def paragraphs_view(request, title: str) -> HttpResponse:
    """Render the paragraph list, locks and pending proposals for a page."""
    _resolution, page = _resolve_page(request, title)
    revision_id = _current_revision_id(page)
    revision = page.current_revision
    if revision is None:
        raise Http404
    main = get_revision_state(revision)["main"]
    locks = {lock.paragraph_index: lock for lock in active_paragraph_locks(page)}
    paragraphs = []
    for segment in split_paragraph_segments(main.text):
        lock = locks.get(segment.index)
        paragraphs.append(
            {
                "index": segment.index,
                "text": segment.text,
                "sha1": paragraph_sha1(segment.text),
                "lock": lock,
                "locked_by_me": lock is not None and lock.holder_id == request.user.pk,
            }
        )
    proposals = []
    for proposal in get_page_merge_proposals(page, status="pending"):
        proposals.append({"proposal": proposal, "items": list(proposal.items.all())})
    proposal_history = [
        {"proposal": proposal, "items": list(proposal.items.all())}
        for proposal in get_page_merge_proposals(page)
        if proposal.status != "pending"
    ][:50]
    return render(
        request,
        "webui/paragraphs.html",
        {
            "title": _full_title(page),
            "page": page,
            "base_revid": revision_id,
            "paragraphs": paragraphs,
            "proposals": proposals,
            "proposal_history": proposal_history,
            "paragraph_count": len(paragraphs),
            "can_edit": can(request.user, "edit", page),
            "page_url": reverse("wiki-page", kwargs={"title": _full_title(page)}),
        },
    )


def paragraph_lock_view(request, title: str) -> HttpResponse:
    """Claim or release one paragraph lock."""
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    _resolution, page = _resolve_page(request, title)
    if not can(request.user, "edit", page):
        return HttpResponseForbidden(ui("You may not edit this page."))
    try:
        index = int(request.POST.get("paragraph_index", "-1"))
    except ValueError:
        index = -1
    if index < 0:
        return HttpResponseBadRequest(ui("paragraph_index is required."))
    action = request.POST.get("action", "claim")
    try:
        if action == "claim":
            base_revid = _submitted_base_revid(request, page)
            if base_revid is None:
                return HttpResponseBadRequest(ui("base_revid must be a positive integer."))
            claim_paragraph_lock(
                page_id=page.pk,
                holder=request.user,
                paragraph_index=index,
                base_revid=base_revid,
                ip=request.META.get("REMOTE_ADDR"),
            )
        elif action == "release":
            release_paragraph_lock(
                page_id=page.pk,
                holder=request.user,
                paragraph_index=index,
            )
        else:
            return HttpResponseBadRequest(ui("action must be claim or release."))
    except DomainError as exc:
        return _service_error(exc)
    return HttpResponseRedirect(_paragraphs_url(page))


def paragraph_edit_view(request, title: str) -> HttpResponse:
    """Submit one paragraph modification or deletion."""
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    _resolution, page = _resolve_page(request, title)
    if not can(request.user, "edit", page):
        return HttpResponseForbidden(ui("You may not edit this page."))
    try:
        index = int(request.POST.get("paragraph_index", "-1"))
    except ValueError:
        index = -1
    if index < 0:
        return HttpResponseBadRequest(ui("paragraph_index is required."))
    if request.POST.get("delete") == "1":
        operation = ParagraphOp(index=index, deleted=True)
    elif request.POST.get("insert") == "1":
        operation = ParagraphOp(index=index, text=request.POST.get("text", ""), insert=True)
    else:
        operation = ParagraphOp(index=index, text=request.POST.get("text", ""))
    base_revid = _submitted_base_revid(request, page)
    if base_revid is None:
        return HttpResponseBadRequest(ui("base_revid must be a positive integer."))
    try:
        submit_paragraph_edit(
            page_id=page.pk,
            author=request.user,
            base_revid=base_revid,
            paragraphs=[operation],
            comment=request.POST.get("comment", "")[:255],
            apply=request.POST.get("apply") == "yes",
            ip=request.META.get("REMOTE_ADDR"),
        )
    except DomainError as exc:
        return _service_error(exc)
    return HttpResponseRedirect(_paragraphs_url(page))


def proposal_decide_view(request, title: str, proposal_id: int) -> HttpResponse:
    """Record an adopt/reject decision for one proposal item."""
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    _resolution, page = _resolve_page(request, title)
    if not can(request.user, "edit", page):
        return HttpResponseForbidden(ui("You may not review this proposal."))
    decision = request.POST.get("decision", "")
    if decision not in {MergeDecision.ADOPTED, MergeDecision.REJECTED}:
        return HttpResponseBadRequest(ui("decision must be adopted or rejected."))
    try:
        item_id = int(request.POST.get("item_id", ""))
    except ValueError:
        return HttpResponseBadRequest(ui("item_id is required."))
    try:
        decide_merge_proposal(
            proposal_id=proposal_id,
            page_id=page.pk,
            reviewer=request.user,
            decisions=[{"item_id": item_id, "decision": decision}],
        )
    except DomainError as exc:
        return _service_error(exc)
    return HttpResponseRedirect(_paragraphs_url(page))


def proposal_apply_view(request, title: str, proposal_id: int) -> HttpResponse:
    """Apply the adopted paragraphs of a proposal."""
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    _resolution, page = _resolve_page(request, title)
    if not can(request.user, "edit", page):
        return HttpResponseForbidden(ui("You may not apply this proposal."))
    try:
        apply_merge_proposal(
            proposal_id=proposal_id,
            page_id=page.pk,
            applier=request.user,
            comment=request.POST.get("comment", ""),
            ip=request.META.get("REMOTE_ADDR"),
        )
    except DomainError as exc:
        return _service_error(exc)
    return HttpResponseRedirect(_paragraphs_url(page))


def proposal_withdraw_view(request, title: str, proposal_id: int) -> HttpResponse:
    """Withdraw a pending proposal."""
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    _resolution, page = _resolve_page(request, title)
    if not can(request.user, "edit", page):
        return HttpResponseForbidden(ui("You may not withdraw this proposal."))
    try:
        withdraw_merge_proposal(
            proposal_id=proposal_id,
            page_id=page.pk,
            actor=request.user,
        )
    except DomainError as exc:
        return _service_error(exc)
    return HttpResponseRedirect(_paragraphs_url(page))
