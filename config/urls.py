"""
URL configuration for djanki project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.0/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""

from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView

from apps.api.mediawiki.views import MediaWikiActionView
from apps.file.views.thumbnail import thumbnail_view

urlpatterns = [
    path("i18n/", include("django.conf.urls.i18n")),
    path("api.php", MediaWikiActionView.as_view(), name="mediawiki-api"),
    path("media/thumb/<int:file_id>/<int:width>/", thumbnail_view, name="file-thumbnail"),
    path("api/v1/", include("apps.api.urls")),
    path("internal/v1/", include("apps.api.internal_urls")),
    path("", include("apps.webui.urls")),
    path("api/schema/", SpectacularAPIView.as_view(), name="api-schema"),
    path(
        "api/docs/",
        SpectacularSwaggerView.as_view(url_name="api-schema"),
        name="api-docs",
    ),
]
