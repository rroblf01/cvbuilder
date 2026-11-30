from django.contrib import admin
from django.urls import include, path

from cvs import views as cv_views

urlpatterns = [
    path("admin/", admin.site.urls),
    path("cuenta/", include("accounts.urls")),
    # Public share links (outside the "cvs" namespace: no login required).
    path("preview/<slug:slug>/", cv_views.public_preview, name="public_preview"),
    path("preview/<slug:slug>/foto/", cv_views.public_photo, name="public_photo"),
    path("", include("cvs.urls")),
]

handler400 = "cvbuilder.errors.bad_request"
handler403 = "cvbuilder.errors.permission_denied"
handler404 = "cvbuilder.errors.page_not_found"
handler500 = "cvbuilder.errors.server_error"
