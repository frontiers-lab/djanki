"""Browser-facing wiki routes."""

from django.urls import path
from django.views.generic import RedirectView

from apps.webui.feeds import RecentChangesFeed
from apps.webui.views.accounts import login_view, logout_view, register_view
from apps.webui.views.navigation import (
    history_view,
    home_view,
    patrol_revision_view,
    recent_changes_view,
    revision_view,
    rollback_view,
    search_view,
    suppress_revision_view,
    watchlist_pages_view,
    watchlist_view,
)
from apps.webui.views.interface import all_messages_view
from apps.webui.views.pages import (
    create_view,
    delete_view,
    edit_preview_view,
    edit_view,
    move_view,
    page_view,
    properties_view,
    protect_view,
    undelete_view,
    watch_view,
    upload_view,
)
from apps.webui.views.paragraphs import (
    paragraph_edit_view,
    paragraph_lock_view,
    paragraphs_view,
    proposal_apply_view,
    proposal_decide_view,
    proposal_withdraw_view,
)
from apps.webui.views.special import (
    special_action_view,
    special_category_tree_view,
    special_cite_this_page_view,
    special_index_view,
    special_listing_view,
    special_log_view,
    special_maintenance_view,
    special_namespaces_view,
    special_nuke_view,
    special_page_info_view,
    special_random_view,
    special_statistics_view,
    special_version_view,
)
from apps.webui.views.tags import tags_view
from apps.webui.views.special_users import (
    block_view,
    group_rights_view,
    rename_user_view,
    unblock_view,
    user_rights_view,
)
from apps.webui.views.users import (
    bot_passwords_view,
    confirm_email_view,
    contributions_view,
    email_user_view,
    password_reset_confirm_view,
    password_reset_request_view,
    preferences_view,
    user_page_view,
    user_talk_view,
)

urlpatterns = [
    path("", home_view, name="wiki-home"),
    path("new/", create_view, name="wiki-create"),
    path("login/", login_view, name="wiki-login"),
    path("logout/", logout_view, name="wiki-logout"),
    path("register/", register_view, name="wiki-register"),
    path("preferences/", preferences_view, name="wiki-preferences"),
    path("password-reset/", password_reset_request_view, name="wiki-password-reset"),
    path(
        "password-reset/<str:uidb64>/<str:token>/",
        password_reset_confirm_view,
        name="wiki-password-reset-confirm",
    ),
    path("confirm-email/<str:token>", confirm_email_view, name="wiki-confirm-email"),
    path("contributions/<str:username>", contributions_view, name="wiki-contributions"),
    path("user/<str:username>/email", email_user_view, name="wiki-email-user"),
    path("user/<str:username>/talk", user_talk_view, name="wiki-user-talk"),
    path("user/<str:username>", user_page_view, name="wiki-user-page"),
    path("recent-changes/", recent_changes_view, name="wiki-recent-changes"),
    path("recent-changes/feed/", RecentChangesFeed(), name="wiki-recent-changes-feed"),
    path("watchlist/", watchlist_view, name="wiki-watchlist"),
    path("watchlist/pages/", watchlist_pages_view, name="wiki-watchlist-pages"),
    path("patrol/<int:revision_id>", patrol_revision_view, name="wiki-patrol-revision"),
    path(
        "suppress/<int:revision_id>",
        suppress_revision_view,
        name="wiki-suppress-revision",
    ),
    path("rollback/<path:title>", rollback_view, name="wiki-rollback"),
    path("upload/", upload_view, name="wiki-upload"),
    path("search/", search_view, name="wiki-search"),
    path("special/", special_index_view, name="wiki-special-index"),
    path("special/all-messages/", all_messages_view, name="wiki-special-all-messages"),
    path(
        "special/bot-passwords/",
        bot_passwords_view,
        name="wiki-special-bot-passwords",
    ),
    path("special/tags/", tags_view, name="wiki-special-tags"),
    path("special/user-rights/", user_rights_view, name="wiki-special-user-rights"),
    path("special/rename-user/", rename_user_view, name="wiki-special-rename-user"),
    path("special/group-rights/", group_rights_view, name="wiki-special-group-rights"),
    path("special/block/", block_view, name="wiki-special-block"),
    path("special/unblock/", unblock_view, name="wiki-special-unblock"),
    path(
        "special/maintenance/",
        special_maintenance_view,
        name="wiki-special-maintenance",
    ),
    path(
        "special/maintenance/<slug:action>/",
        special_action_view,
        name="wiki-special-action",
    ),
    path("special/log/<slug:log_type>/", special_log_view, name="wiki-special-log"),
    path("special/random/", special_random_view, name="wiki-special-random"),
    path("special/page-info/", special_page_info_view, name="wiki-special-page-info"),
    path(
        "special/cite-this-page/",
        special_cite_this_page_view,
        name="wiki-special-cite-this-page",
    ),
    path(
        "special/category-tree/",
        special_category_tree_view,
        name="wiki-special-category-tree",
    ),
    path("special/statistics/", special_statistics_view, name="wiki-special-statistics"),
    path("special/nuke/", special_nuke_view, name="wiki-special-nuke"),
    path("special/version/", special_version_view, name="wiki-special-version"),
    path(
        "special/namespaces/",
        special_namespaces_view,
        name="wiki-special-namespaces",
    ),
    path("special/<slug:listing>/", special_listing_view, name="wiki-special-listing"),
    path("r/<str:lookup>", revision_view, name="wiki-revision"),
    path(
        "paragraphs/<path:title>/proposals/<int:proposal_id>/decide",
        proposal_decide_view,
        name="wiki-paragraph-proposal-decide",
    ),
    path(
        "paragraphs/<path:title>/proposals/<int:proposal_id>/apply",
        proposal_apply_view,
        name="wiki-paragraph-proposal-apply",
    ),
    path(
        "paragraphs/<path:title>/proposals/<int:proposal_id>/withdraw",
        proposal_withdraw_view,
        name="wiki-paragraph-proposal-withdraw",
    ),
    path("paragraphs/<path:title>/lock", paragraph_lock_view, name="wiki-paragraph-lock"),
    path("paragraphs/<path:title>/edit", paragraph_edit_view, name="wiki-paragraph-edit"),
    path("paragraphs/<path:title>", paragraphs_view, name="wiki-paragraphs"),
    path("edit/<path:title>/preview", edit_preview_view, name="wiki-edit-preview"),
    path("edit/<path:title>", edit_view, name="wiki-edit"),
    path("properties/<path:title>", properties_view, name="wiki-properties"),
    path("move/<path:title>", move_view, name="wiki-move"),
    path("delete/<path:title>", delete_view, name="wiki-delete"),
    path("undelete/<path:title>", undelete_view, name="wiki-undelete"),
    path("protect/<path:title>", protect_view, name="wiki-protect"),
    path("history/<path:title>", history_view, name="wiki-history"),
    path("watch/<path:title>", watch_view, name="wiki-watch"),
    path(
        "wiki/Special:AllMessages",
        RedirectView.as_view(pattern_name="wiki-special-all-messages", permanent=False),
    ),
    path(
        "wiki/Special:BotPasswords",
        RedirectView.as_view(pattern_name="wiki-special-bot-passwords", permanent=False),
    ),
    path(
        "wiki/Special:Tags",
        RedirectView.as_view(pattern_name="wiki-special-tags", permanent=False),
    ),
    path("wiki/<path:title>", page_view, name="wiki-page"),
]
