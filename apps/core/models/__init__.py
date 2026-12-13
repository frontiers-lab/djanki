"""Core domain models."""

from .content import Content
from .interwiki import InterwikiPrefix
from .job import Job, JobStatus
from .link_binding import ExternalLinkBinding, LinkBinding
from .merge_proposal import MergeProposal, MergeProposalItem
from .outbox import OutboxEvent
from .page import Page
from .paragraph_lock import ParagraphLock
from .protection import PageProtection, ProtectionLog
from .revision import Revision
from .site import SiteConfig
from .slot import RevisionSlot
from .tag import ChangeTag, RevisionTag
from .title_binding import TitleBinding

__all__ = [
    "ChangeTag",
    "Content",
    "ExternalLinkBinding",
    "InterwikiPrefix",
    "Job",
    "JobStatus",
    "LinkBinding",
    "MergeProposal",
    "MergeProposalItem",
    "OutboxEvent",
    "Page",
    "PageProtection",
    "ParagraphLock",
    "ProtectionLog",
    "Revision",
    "RevisionSlot",
    "RevisionTag",
    "SiteConfig",
    "TitleBinding",
]
