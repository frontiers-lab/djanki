from django.apps import AppConfig


class SearchConfig(AppConfig):
    name = "apps.search"

    def ready(self):
        """Register the search projection synchronizer and reindex job."""
        from apps.core.hooks import register_hook
        from apps.core.projections import register_projection_sync
        from apps.search.jobs import enqueue_search_reindex, register_search_jobs
        from apps.search.services.index import sync_search_document

        register_projection_sync("search_documents", sync_search_document)
        register_search_jobs()
        register_hook("revision.after_create", "search.reindex", enqueue_search_reindex)
