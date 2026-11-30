from django.conf import settings
from django.db import models

from .structures import STRUCTURES, initial_data


class CV(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="cvs")
    title = models.CharField("Nombre interno", max_length=120)
    structure = models.CharField(max_length=30, choices=[(k, v["label"]) for k, v in STRUCTURES.items()],
                                 default="chronological")
    language = models.CharField(max_length=5, choices=[("es", "Español"), ("en", "English")], default="es")
    data = models.JSONField(default=dict)
    # Incremented on every save; used to detect edits from another tab.
    version = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]
        verbose_name = "CV"
        verbose_name_plural = "CVs"

    def __str__(self) -> str:
        return self.title

    @classmethod
    def build(cls, owner, title: str, structure: str, language: str = "es") -> "CV":
        return cls(owner=owner, title=title, structure=structure, language=language,
                   data=initial_data(structure))
