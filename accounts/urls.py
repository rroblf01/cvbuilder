from django.urls import path

from . import views

app_name = "accounts"

urlpatterns = [
    path("login/", views.login_view, name="login"),
    path("registro/", views.signup_view, name="signup"),
    path("logout/", views.logout_view, name="logout"),
    path("", views.account_view, name="account"),
    path("exportar/", views.export_view, name="export"),
    path("borrar/", views.delete_account_view, name="delete"),
]
