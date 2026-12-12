FROM ghcr.io/astral-sh/uv:0.7.19@sha256:2dcbc74e60ed6d842122ed538f5267c80e7cde4ff1b6e66a199b89972496f033 AS uv
FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS runtime
WORKDIR /opt/chronos
ENV DAGSTER_HOME=/opt/chronos PATH="/opt/chronos/.venv/bin:$PATH"
COPY pyproject.toml uv.lock ./
RUN --mount=from=uv,source=/uv,target=/bin/uv uv sync --locked --no-dev --no-cache --no-install-project
COPY dagster/dagster.yaml dagster/workspace.yaml ./

FROM runtime AS sample
COPY dagster/sample.py ./
CMD ["dagster", "api", "grpc", "-h", "0.0.0.0", "-p", "4000", "-f", "sample.py"]

FROM runtime AS infrastructure
