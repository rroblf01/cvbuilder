from django.urls import path

from . import views

app_name = "cvs"

urlpatterns = [
    path("", views.cv_list, name="list"),
    path("nuevo/", views.cv_create, name="create"),
    path("importar/", views.cv_import, name="import"),
    path("<int:pk>/", views.cv_edit, name="edit"),
    path("<int:pk>/guardar/", views.cv_save, name="save"),
    path("<int:pk>/duplicar/", views.cv_duplicate, name="duplicate"),
    path("<int:pk>/eliminar/", views.cv_delete, name="delete"),
    path("<int:pk>/vista/", views.cv_preview, name="preview"),
    path("<int:pk>/compartir/", views.cv_share, name="share"),
    path("<int:pk>/version/guardar/", views.cv_version_save, name="version_save"),
    path("<int:pk>/version/restaurar/", views.cv_version_restore, name="version_restore"),
    path("<int:pk>/version/vista/", views.cv_version_preview, name="version_preview"),
    path("<int:pk>/foto/", views.cv_photo, name="photo"),
    path("<int:pk>/logo/<slug:item_id>/", views.cv_logo, name="logo"),
    path("<int:pk>/logo/<slug:item_id>/subir/", views.cv_logo_upload, name="logo_upload"),
    path("<int:pk>/logo/<slug:item_id>/quitar/", views.cv_logo_delete, name="logo_delete"),
    path("<int:pk>/foto/subir/", views.cv_photo_upload, name="photo_upload"),
    path("<int:pk>/foto/quitar/", views.cv_photo_delete, name="photo_delete"),
    path("<int:pk>/texto/", views.cv_text, name="text"),
    path("<int:pk>/exportar/", views.cv_export, name="export"),
    path("<int:pk>/ia/revisar/", views.ai_review, name="ai_review"),
    path("<int:pk>/ia/oferta/", views.ai_offer, name="ai_offer"),
    path("<int:pk>/ia/arreglar/", views.ai_fix, name="ai_fix"),
    path("<int:pk>/ia/carta/", views.ai_letter, name="ai_letter"),
    path("<int:pk>/ia/adaptar/", views.ai_tailor, name="ai_tailor"),
]
