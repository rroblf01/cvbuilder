FROM python:3.15.2-slim-trixie

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH"

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

WORKDIR /app

COPY pyproject.toml uv.lock ./
# autobahn (a Daphne dependency) has no prebuilt wheel for this Python: build its pure-Python variant (its
# optional C speedups only matter for WebSockets, which this app does not use) so no compiler is needed.
RUN AUTOBAHN_USE_NVX=0 uv sync --frozen --no-dev --no-install-project

COPY . .

# Static files are collected at build time (hashed names, served by WhiteSnout).
# The secret is a placeholder: collectstatic only needs the settings to load.
RUN DJANGO_DEBUG=0 DJANGO_SECRET_KEY=build-only python manage.py collectstatic --noinput \
    && useradd --system --uid 1000 --home /app app \
    && chown -R app:app /app

USER app
EXPOSE 8000

# /healthz is answered in cvbuilder/asgi.py before Django (no ALLOWED_HOSTS or database involved).
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4)"

# Apply migrations, then start Daphne. --proxy-headers: behind Dokploy's proxy the client IP comes from
# X-Forwarded-For (needed for the per-IP rate limits).
CMD ["sh", "-c", "python manage.py migrate --noinput && exec daphne --bind 0.0.0.0 --port 8000 --proxy-headers cvbuilder.asgi:application"]
