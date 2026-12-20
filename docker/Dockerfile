# syntax=docker/dockerfile:1
FROM python:3.12.16-slim-bookworm AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1 \
    ANONYMIZED_TELEMETRY=False \
    MEMKEEP_IN_CONTAINER=1 \
    MEMKEEP_DATA_DIR=/data

COPY --from=ghcr.io/astral-sh/uv:0.13.17 /uv /usr/local/bin/uv

WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE NOTICE ./
COPY configs ./configs
COPY src ./src
# Locked, no dev tools. `ml` brings the local embedder; models are mounted/cached, never fetched at run time.
RUN uv sync --locked --no-dev --extra ml \
 # the locked Linux torch pulls ~4 GB of CUDA libraries; the demo and CPU use need none of them
 && uv pip uninstall --python /app/.venv/bin/python $(uv pip list --python /app/.venv/bin/python | awk '/^nvidia-|^triton/ {print $1}') 2>/dev/null || true \
 && uv pip install --python /app/.venv/bin/python --reinstall torch --index-url https://download.pytorch.org/whl/cpu

RUN useradd --create-home --uid 10001 memkeep && mkdir -p /data && chown memkeep /data
USER memkeep
ENV PATH="/app/.venv/bin:${PATH}"
VOLUME ["/data"]
EXPOSE 8765

HEALTHCHECK --interval=15s --timeout=5s --start-period=60s --retries=5 \
  CMD python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8765/api/health', timeout=3)"

ENTRYPOINT ["memkeep"]
CMD ["serve", "--no-watch"]
