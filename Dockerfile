FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app/src \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install .

COPY apps ./apps
COPY locales ./locales
COPY migrations ./migrations
COPY scripts ./scripts
COPY alembic.ini ./alembic.ini

RUN mkdir -p /app/data/storage \
    && useradd --create-home appuser \
    && chown -R appuser:appuser /app

USER appuser

CMD ["python", "apps/bot/main.py"]
