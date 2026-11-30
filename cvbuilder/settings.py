"""
Django settings for cvbuilder project.

Every value that depends on the deployment is read from environment
variables so that no secret has to live in the repository.
"""

import os
from pathlib import Path
from urllib.parse import unquote, urlparse

from django.utils.csp import CSP

BASE_DIR = Path(__file__).resolve().parent.parent


def env_bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def env_list(name: str, default: str = "") -> list[str]:
    return [item.strip() for item in os.environ.get(name, default).split(",") if item.strip()]


DEBUG = env_bool("DJANGO_DEBUG", True)

# A throwaway key is used only for local development. In production
# DJANGO_SECRET_KEY must be set.
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY") or ("django-insecure-local-development-only" if DEBUG else "")
if not SECRET_KEY:
    raise RuntimeError("DJANGO_SECRET_KEY must be set when DJANGO_DEBUG is off.")

ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,[::1]")
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS")

# AI model (any Ollama server exposing the OpenAI compatible API).
os.environ.setdefault("OLLAMA_BASE_URL", "https://ollama.ricardorobles.es/v1")
os.environ.setdefault("OLLAMA_MODEL", "ollama:granite4:350m")
os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")
AI_ENABLED = env_bool("CV_AI_ENABLED", True)
AI_MODEL = os.environ["OLLAMA_MODEL"]
AI_TIMEOUT = float(os.environ.get("CV_AI_TIMEOUT", "45"))
AI_CONCURRENCY = int(os.environ.get("CV_AI_CONCURRENCY", "4"))

# Allow visitors to create an account from the login page.
ALLOW_SIGNUP = env_bool("CV_ALLOW_SIGNUP", True)

# --- Abuse protection (see cvbuilder/limits.py) ---
CV_MAX_CVS_PER_USER = int(os.environ.get("CV_MAX_CVS_PER_USER", "3"))
CV_MAX_CV_BYTES = int(os.environ.get("CV_MAX_CV_BYTES", str(150 * 1024)))  # JSON content of one CV
CV_MAX_PHOTO_BYTES = int(os.environ.get("CV_MAX_PHOTO_BYTES", str(1536 * 1024)))
CV_MAX_PHOTO_SIDE = int(os.environ.get("CV_MAX_PHOTO_SIDE", "2000"))  # pixels
CV_MAX_PDF_BYTES = int(os.environ.get("CV_MAX_PDF_BYTES", str(5 * 1024 * 1024)))
CV_MAX_REQUEST_BYTES = int(os.environ.get("CV_MAX_REQUEST_BYTES", str(256 * 1024)))  # any other request
CV_RATE_LIMITS = env_bool("CV_RATE_LIMITS", True)
CV_AI_MAX_JOBS = int(os.environ.get("CV_AI_MAX_JOBS", "3"))  # AI requests running at once (whole server)

# Bodies are capped before Django (BodySizeLimit), so they can stay in memory: nothing is written to disk.
DATA_UPLOAD_MAX_MEMORY_SIZE = CV_MAX_REQUEST_BYTES
FILE_UPLOAD_MAX_MEMORY_SIZE = CV_MAX_PDF_BYTES + 256 * 1024
DATA_UPLOAD_MAX_NUMBER_FIELDS = 200
DATA_UPLOAD_MAX_NUMBER_FILES = 1

CACHES = {
    # Rate limit counters. Use a shared cache (Redis, Memcached) when running several worker processes.
    "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "cvbuilder"},
}


INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "accounts",
    "cvs",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.csp.ContentSecurityPolicyMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "cvbuilder.limits.RateLimitMiddleware",
    "cvbuilder.errors.NotFoundMiddleware",
]

ROOT_URLCONF = "cvbuilder.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "cvbuilder.context_processors.app_settings",
            ],
        },
    },
]

ASGI_APPLICATION = "cvbuilder.asgi.application"


database_uri = os.environ.get("CVBUILDER_DATABASE_URI")
if database_uri:
    _url = urlparse(database_uri)
    if _url.scheme not in ("postgres", "postgresql"):
        raise ValueError(
            f"CVBUILDER_DATABASE_URI must use postgres:// or postgresql:// scheme, got: {_url.scheme}"
        )
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": (_url.path or "/").lstrip("/") or "jirrabit",
            "USER": unquote(_url.username) if _url.username else "",
            "PASSWORD": unquote(_url.password) if _url.password else "",
            "HOST": _url.hostname or "127.0.0.1",
            "PORT": str(_url.port) if _url.port else "5432",
            "CONN_MAX_AGE": int(os.environ.get("CVBUILDER_DB_CONN_MAX_AGE", "20")),
            "OPTIONS": {
                "application_name": "jirrabit",
            },
        }
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": os.environ.get("DJANGO_DB_PATH", BASE_DIR / "db.sqlite3"),
        }
    }

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"


AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LOGIN_URL = "accounts:login"
LOGIN_REDIRECT_URL = "cvs:list"
LOGOUT_REDIRECT_URL = "accounts:login"


LANGUAGE_CODE = "es"
TIME_ZONE = os.environ.get("DJANGO_TIME_ZONE", "Europe/Madrid")
USE_I18N = True
USE_TZ = True


STATIC_URL = "static/"
# WhiteSnout resolves the full URL path ("/static/...") against its root
# directory, so collected files live in staticfiles/static/ and only that
# folder is exposed.
STATIC_ROOT = BASE_DIR / "staticfiles" / "static"
STATICFILES_DIRS = [BASE_DIR / "static"]
# In production file names carry a content hash, so browsers can cache them
# forever and still get new versions right after a deploy.
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
        if DEBUG
        else "django.contrib.staticfiles.storage.ManifestStaticFilesStorage",
    },
}


# Security
X_FRAME_OPTIONS = "SAMEORIGIN"  # the editor previews the CV in a same-origin iframe
SECURE_CSP = {
    "default-src": [CSP.SELF],
    "script-src": [CSP.SELF],
    "style-src": [CSP.SELF],
    "img-src": [CSP.SELF, "data:"],
    "frame-ancestors": [CSP.SELF],
    "form-action": [CSP.SELF],
    "base-uri": [CSP.NONE],
    "object-src": [CSP.NONE],
}
CSRF_FAILURE_VIEW = "cvbuilder.errors.csrf_failure"
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG


MAILERS = {
    "default": {
        "BACKEND": "django.core.mail.backends.console.EmailBackend",
    },
}

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "loggers": {
        "cvs": {"handlers": ["console"], "level": "INFO"},
        # Unhandled exceptions (500): without this they would only be e-mailed to ADMINS.
        "django.request": {"handlers": ["console"], "level": "ERROR", "propagate": False},
    },
}
