# syntax=docker/dockerfile:1
# PharmaOps agent image. Secrets are never baked in: pass them at run time (docker compose reads .env).

FROM python:3.12-slim AS base
COPY --from=ghcr.io/astral-sh/uv:0.8.22 /uv /uvx /bin/
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0 \
    PYTHONUNBUFFERED=1 \
    PHARMAOPS_ROOT=/app \
    PATH="/app/.venv/bin:$PATH"
WORKDIR /app

# Dependencies first (cached unless pyproject.toml / uv.lock change)
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

# Application code and the supplied fixtures
COPY src ./src
COPY data ./data
COPY ontology ./ontology
COPY sql ./sql
COPY evaluation ./evaluation
COPY docs ./docs
COPY app.py ./
RUN uv sync --frozen --no-dev \
    && python -m pharmaops.storage.importer \
    && useradd --create-home --uid 10001 pharmaops \
    && mkdir -p build/logs evaluation/results \
    && chown -R pharmaops:pharmaops build evaluation/results

# ---------------------------------------------------------------- runtime (default target)
FROM base AS runtime
USER pharmaops
EXPOSE 8501
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8501/_stcore/health', timeout=4)"
ENTRYPOINT ["streamlit", "run", "app.py", "--server.address=0.0.0.0", "--server.port=8501", \
            "--server.headless=true", "--browser.gatherUsageStats=false"]
# Extra app arguments go after "--", e.g. `docker run ... image -- --provider litellm`
CMD []

# ---------------------------------------------------------------- test (adds pytest and the test suite)
FROM base AS test
RUN uv sync --frozen
COPY tests ./tests
RUN chown -R pharmaops:pharmaops /app/tests
USER pharmaops
CMD ["pytest", "-p", "no:cacheprovider"]
