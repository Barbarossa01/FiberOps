# FiberOps API - FastAPI + boto3 (DynamoDB)
# Build:  docker build -t fiberops-api FastAPI
# Run:    docker run -p 8002:8000 -e DYNAMODB_ENDPOINT=http://host.docker.internal:8001 fiberops-api
FROM python:3.13-slim

# uv installs the exact versions pinned in uv.lock
COPY --from=ghcr.io/astral-sh/uv:latest /uv /bin/uv

WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

COPY main.py ./

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1

# don't run as root
RUN useradd --create-home --uid 10001 app
USER app

EXPOSE 8000
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
