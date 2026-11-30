from django.contrib import admin

from .models import CV


@admin.register(CV)
class CVAdmin(admin.ModelAdmin):
    list_display = ("title", "owner", "structure", "language", "updated_at")
    list_filter = ("structure", "language")
    search_fields = ("title", "owner__username")
