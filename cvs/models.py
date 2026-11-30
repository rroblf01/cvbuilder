from django.conf import settings
from django.db import models

from .structures import STRUCTURES, initial_data


class CVManager(models.Manager):
    def get_queryset(self):
        # The photo blob is only loaded where it is needed (``.only("photo", ...)``).
        return super().get_queryset().defer("photo")


class CV(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="cvs")
    title = models.CharField("Nombre interno", max_length=120)
    structure = models.CharField(max_length=30, choices=[(k, v["label"]) for k, v in STRUCTURES.items()],
                                 default="chronological")
    language = models.CharField(max_length=5, choices=[("es", "Español"), ("en", "English")], default="es")
    data = models.JSONField(default=dict)
    # Incremented on every save; used to detect edits from another tab.
    version = models.PositiveIntegerField(default=1)
    # Stored in the database (not in a public media folder): it is personal data
    # and is only served to its owner.
    photo = models.BinaryField(null=True, blank=True, editable=False)
    photo_type = models.CharField(max_length=20, blank=True)
    # Version history: exactly one previous version (see views.cv_save / cv_version_*).
    previous_data = models.JSONField(null=True, blank=True, editable=False)
    previous_saved_at = models.DateTimeField(null=True, blank=True, editable=False)
    # Public share link: /preview/<public_slug>/ (only while is_public is on).
    public_slug = models.SlugField(max_length=50, unique=True, null=True, blank=True)
    is_public = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = CVManager()

    class Meta:
        ordering = ["-updated_at"]
        verbose_name = "CV"
        verbose_name_plural = "CVs"

    def __str__(self) -> str:
        return self.title

    @property
    def has_photo(self) -> bool:
        return bool(self.photo_type)

    @classmethod
    def build(cls, owner, title: str, structure: str, language: str = "es") -> "CV":
        return cls(owner=owner, title=title, structure=structure, language=language,
                   data=initial_data(structure))
