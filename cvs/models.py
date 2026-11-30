from datetime import datetime

from django.conf import settings
from django.db import models

from .structures import STRUCTURES, initial_data


class CVManager(models.Manager):
    def get_queryset(self):
        # The photo blob is only loaded where it is needed (``.only("photo", ...)``).
        return super().get_queryset().defer("photo")


class CV(models.Model):
    # The annotations give the value type seen on instances. ty does not understand Django field descriptors
    # yet, hence the ignore comments on the field definitions.
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="cvs")
    owner_id: int
    title: str = models.CharField("Nombre interno", max_length=120)  # ty: ignore[invalid-assignment]
    structure: str = models.CharField(  # ty: ignore[invalid-assignment]
        max_length=30, choices=[(k, v["label"]) for k, v in STRUCTURES.items()], default="chronological"
    )
    language: str = models.CharField(max_length=5, choices=[("es", "Español"), ("en", "English")], default="es")  # ty: ignore[invalid-assignment]
    data: dict = models.JSONField(default=dict)  # ty: ignore[invalid-assignment]
    # Incremented on every save; used to detect edits from another tab.
    version: int = models.PositiveIntegerField(default=1)  # ty: ignore[invalid-assignment]
    # Stored in the database (not in a public media folder): it is personal data
    # and is only served to its owner.
    photo: bytes | None = models.BinaryField(null=True, blank=True, editable=False)  # ty: ignore[invalid-assignment]
    photo_type: str = models.CharField(max_length=20, blank=True)  # ty: ignore[invalid-assignment]
    # Version history: exactly one previous version (see views.cv_save / cv_version_*).
    previous_data: dict | None = models.JSONField(null=True, blank=True, editable=False)  # ty: ignore[invalid-assignment]
    previous_saved_at: datetime | None = models.DateTimeField(null=True, blank=True, editable=False)  # ty: ignore[invalid-assignment]
    # Public share link: /preview/<public_slug>/ (only while is_public is on).
    public_slug: str | None = models.SlugField(max_length=50, unique=True, null=True, blank=True)  # ty: ignore[invalid-assignment]
    is_public: bool = models.BooleanField(default=False)  # ty: ignore[invalid-assignment]
    created_at: datetime = models.DateTimeField(auto_now_add=True)  # ty: ignore[invalid-assignment]
    updated_at: datetime = models.DateTimeField(auto_now=True)  # ty: ignore[invalid-assignment]

    objects = CVManager()

    class Meta:
        ordering = ["-updated_at"]  # noqa: RUF012 (Django Meta convention)
        verbose_name = "CV"
        verbose_name_plural = "CVs"

    def __str__(self) -> str:
        return self.title

    @property
    def has_photo(self) -> bool:
        return bool(self.photo_type)

    @classmethod
    def build(cls, owner, title: str, structure: str, language: str = "es") -> CV:
        return cls(owner=owner, title=title, structure=structure, language=language, data=initial_data(structure))


class CompanyLogo(models.Model):
    """Logo shown next to the organization of one CV entry (stored apart so autosaves stay small)."""

    cv = models.ForeignKey(CV, on_delete=models.CASCADE, related_name="logos")
    cv_id: int
    item_id: str = models.CharField(max_length=32)  # ty: ignore[invalid-assignment]
    image: bytes = models.BinaryField()  # ty: ignore[invalid-assignment]
    content_type: str = models.CharField(max_length=20)  # ty: ignore[invalid-assignment]
    updated_at: datetime = models.DateTimeField(auto_now=True)  # ty: ignore[invalid-assignment]

    objects = models.Manager()  # explicit so the type checker knows it

    class Meta:
        constraints = [models.UniqueConstraint(fields=["cv", "item_id"], name="unique_logo_per_item")]  # noqa: RUF012

    def __str__(self) -> str:
        return f"Logo {self.item_id} ({self.cv_id})"
