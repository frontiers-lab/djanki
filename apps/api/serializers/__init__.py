"""API serializers."""

from .echo import ThanksSerializer
from .pages import (
    CreatePageSerializer,
    DeletePageSerializer,
    EditPageSerializer,
    MovePageSerializer,
    NukePageSerializer,
    PageSerializer,
    ProtectPageSerializer,
    RestorePageSerializer,
    RollbackPageSerializer,
    WatchedPageSerializer,
    WatchPageSerializer,
)
from .paragraphs import (
    ApplyProposalSerializer,
    ClaimParagraphLockSerializer,
    DecideProposalItemSerializer,
    DecideProposalSerializer,
    EditParagraphsSerializer,
    MergeProposalItemSerializer,
    MergeProposalSerializer,
    ParagraphLockSerializer,
    ParagraphOpSerializer,
    ParagraphSerializer,
)
from .revisions import (
    RevisionBriefSerializer,
    RevisionSerializer,
    SuppressRevisionSerializer,
)
from .tags import (
    ChangeTagSerializer,
    DefineChangeTagSerializer,
    SetTagActiveSerializer,
    TagRevisionApplicationSerializer,
)
from .templatedata import TemplateDataWriteSerializer
from .titles import TitleBindingSerializer, TitleResolutionSerializer
from .users import BlockSerializer, BlockUserSerializer, UnblockUserSerializer

__all__ = [
    "ApplyProposalSerializer",
    "BlockSerializer",
    "BlockUserSerializer",
    "ClaimParagraphLockSerializer",
    "CreatePageSerializer",
    "DecideProposalItemSerializer",
    "DecideProposalSerializer",
    "DeletePageSerializer",
    "EditPageSerializer",
    "EditParagraphsSerializer",
    "MergeProposalItemSerializer",
    "MergeProposalSerializer",
    "MovePageSerializer",
    "NukePageSerializer",
    "PageSerializer",
    "ParagraphLockSerializer",
    "ParagraphOpSerializer",
    "ParagraphSerializer",
    "ProtectPageSerializer",
    "RestorePageSerializer",
    "RevisionBriefSerializer",
    "RollbackPageSerializer",
    "RevisionSerializer",
    "SuppressRevisionSerializer",
    "ChangeTagSerializer",
    "DefineChangeTagSerializer",
    "SetTagActiveSerializer",
    "TagRevisionApplicationSerializer",
    "TemplateDataWriteSerializer",
    "ThanksSerializer",
    "TitleBindingSerializer",
    "TitleResolutionSerializer",
    "UnblockUserSerializer",
    "WatchedPageSerializer",
    "WatchPageSerializer",
]
