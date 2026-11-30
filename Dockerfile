FROM python:3.15.2-alpine3.23

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    JIRRABIT_STATIC_ROOT=/opt/staticfiles

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/


WORKDIR /app

COPY --chown=app:app pyproject.toml uv.lock ./
USER app
RUN uv sync --frozen --no-dev

COPY --chown=app:app . .

USER app

CMD ["saltare", "cvbuilder.asgi:application", "--host", "0.0.0.0", "--port", "8000"]