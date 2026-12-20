FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY pyproject.toml uv.lock README.md ./
RUN pip install uv && uv sync --no-dev

COPY bot ./bot
RUN mkdir -p /app/data

EXPOSE 8080

CMD ["uv", "run", "python", "-m", "bot"]
