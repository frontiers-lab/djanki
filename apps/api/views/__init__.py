"""API views."""

from .categories import CategoryBindingsView, CategoryListView, CategoryMembersView
from .credentials import BotCredentialCreateView, BotCredentialRevokeView
from .echo import RevisionThanksView
from .files import (
    FileDownloadView,
    FileInlineMediaView,
    FileMoveView,
    FileRevisionDownloadView,
    FileRevisionHistoryView,
    FileUploadView,
)
from .namespaces import NamespacesView
from .pages import (
    PageDetailView,
    PageEditView,
    PageListCreateView,
    PageMoveView,
    PageNukeView,
    PageProtectView,
    PageRestoreView,
    PageRevisionsView,
    PageRollbackView,
    PageWatchView,
    WatchlistView,
)
from .paragraphs import (
    PageEditParagraphsView,
    PageMergeProposalApplyView,
    PageMergeProposalDecideView,
    PageMergeProposalDetailView,
    PageMergeProposalListView,
    PageMergeProposalWithdrawView,
    PageParagraphLockReleaseView,
    PageParagraphLockView,
    PageParagraphsView,
)
from .recent_changes import RecentChangesView
from .revisions import (
    RevisionDetailView,
    RevisionDiffView,
    RevisionSlotsView,
    RevisionSuppressView,
)
from .tags import TagDetailView, TagListCreateView, TagRevisionsView
from .templatedata import TemplateDataView
from .titles import TitleBindingsView, TitleResolveView
from .tokens import TokenListCreateView, TokenRevokeView, TokenRotateView
from .user_rights import (
    GroupsView,
    PreferencesView,
    RevisionPatrolView,
    UserContributionsView,
    UserDetailView,
    UserRightsView,
)
from .users import (
    IpBlocksView,
    LiftBlockByIdView,
    LiftBlockView,
    PlaceBlockView,
    UserBlockView,
    UserBlocksView,
    UserRenameView,
    UserUnblockView,
)

__all__ = [
    "CategoryBindingsView",
    "CategoryListView",
    "CategoryMembersView",
    "BotCredentialCreateView",
    "BotCredentialRevokeView",
    "FileDownloadView",
    "FileInlineMediaView",
    "FileMoveView",
    "FileRevisionDownloadView",
    "FileRevisionHistoryView",
    "FileUploadView",
    "GroupsView",
    "IpBlocksView",
    "LiftBlockByIdView",
    "LiftBlockView",
    "NamespacesView",
    "PageDetailView",
    "PageEditParagraphsView",
    "PageEditView",
    "PageListCreateView",
    "PageMergeProposalApplyView",
    "PageMergeProposalDecideView",
    "PageMergeProposalDetailView",
    "PageMergeProposalListView",
    "PageMergeProposalWithdrawView",
    "PageMoveView",
    "PageNukeView",
    "PageParagraphLockReleaseView",
    "PageParagraphLockView",
    "PageParagraphsView",
    "PageProtectView",
    "PageRestoreView",
    "PageRevisionsView",
    "PageRollbackView",
    "PageWatchView",
    "WatchlistView",
    "PlaceBlockView",
    "PreferencesView",
    "RecentChangesView",
    "RevisionDetailView",
    "RevisionDiffView",
    "RevisionPatrolView",
    "RevisionSlotsView",
    "RevisionSuppressView",
    "RevisionThanksView",
    "TagDetailView",
    "TagListCreateView",
    "TagRevisionsView",
    "TemplateDataView",
    "TitleBindingsView",
    "TitleResolveView",
    "TokenListCreateView",
    "TokenRevokeView",
    "TokenRotateView",
    "UserBlockView",
    "UserBlocksView",
    "UserContributionsView",
    "UserDetailView",
    "UserRenameView",
    "UserRightsView",
    "UserUnblockView",
]
