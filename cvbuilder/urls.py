from django.contrib import admin
from django.http import HttpResponseRedirect
from django.templatetags.static import static
from django.urls import include, path, re_path

from cvbuilder import errors
from cvs import views as cv_views


async def favicon(request):
    # Resolved per request: with hashed static names the manifest only exists after collectstatic.
    return HttpResponseRedirect(static("img/favicon.jpg"))


urlpatterns = [
    path("admin/", admin.site.urls),
    # Browsers ask for /favicon.ico on their own; point them to the (hashed) static logo.
    path("favicon.ico", favicon),
    path("cuenta/", include("accounts.urls")),
    # Public share links (outside the "cvs" namespace: no login required).
    path("preview/<slug:slug>/", cv_views.public_preview, name="public_preview"),
    path("preview/<slug:slug>/foto/", cv_views.public_photo, name="public_photo"),
    path("preview/<slug:slug>/logo/<slug:item_id>/", cv_views.public_logo, name="public_logo"),
    re_path(r"^preview/", errors.public_not_found, name="public_not_found"),
    path("", include("cvs.urls")),
    # Must stay last: unknown URLs follow the 404 policy in cvbuilder/errors.py.
    re_path(r"^", errors.fallback, name="fallback"),
]

handler400 = "cvbuilder.errors.bad_request"
handler403 = "cvbuilder.errors.permission_denied"
handler404 = "cvbuilder.errors.page_not_found"
handler500 = "cvbuilder.errors.server_error"
