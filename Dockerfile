FROM python:3.11-slim

WORKDIR /app

ENV PYTHONUNBUFFERED=1
ENV UV_CACHE_DIR=/tmp/uv-cache

RUN pip install --no-cache-dir uv

COPY pyproject.toml uv.lock README.md scope.toml ./
COPY panoptibot ./panoptibot
COPY scripts ./scripts

RUN uv sync --frozen --no-dev && rm -rf "$UV_CACHE_DIR" \
    && useradd --uid 10001 --create-home app \
    && mkdir -p /data \
    && chown -R app:app /data /app

USER app

CMD ["uv", "run", "--frozen", "--no-dev", "panoptibot"]
