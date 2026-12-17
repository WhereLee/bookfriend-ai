FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    BOOKFRIEND_LIBRARY_ROOT=/data/library

WORKDIR /app

RUN groupadd --system bookfriend \
    && useradd --system --gid bookfriend --home-dir /app --shell /usr/sbin/nologin bookfriend

COPY pyproject.toml README.md ./
COPY src ./src

RUN pip install --no-cache-dir . \
    && mkdir -p /data/library /data/harness /data/backups /app/dist-web \
    && chown -R bookfriend:bookfriend /app /data

USER bookfriend

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=5 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=3)"

CMD ["python", "-m", "bookfriend", "--host", "0.0.0.0", "--port", "8000"]
