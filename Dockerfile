# One image for all Python services; docker-compose picks the app per service.
FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONUTF8=1 PYTHONPATH=/app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY common common
COPY llm llm
COPY mock_tbc mock_tbc
COPY merchants merchants
COPY control control
COPY agent agent
COPY notifier notifier
COPY seed seed
COPY scripts scripts
ENV PATH="/app/.venv/bin:$PATH"
