# The API and its worker (stage 4): one image, two commands; see compose.yaml.
FROM python:3.12.16-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.1 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1 \
    HF_HOME=/home/app/.cache/huggingface \
    HF_HUB_DISABLE_IMPLICIT_TOKEN=1 \
    HF_HUB_DISABLE_TELEMETRY=1 \
    TOKENIZERS_PARALLELISM=false

RUN useradd --create-home app
WORKDIR /app

# The dependencies first, so that a change of the code does not reinstall them.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project

COPY src ./src
COPY configs ./configs
COPY prompts ./prompts
COPY data/corpus ./data/corpus
COPY data/processed/rerank ./data/processed/rerank
RUN uv sync --locked --no-dev

# What the processes write; compose mounts volumes here, which take this owner.
RUN mkdir -p data/agent data/processed/embeddings data/processed/rerank_local \
        /home/app/.cache/huggingface \
    && chown -R app:app data /home/app/.cache

USER app
ENV PATH=/app/.venv/bin:$PATH \
    API_HOST=0.0.0.0
EXPOSE 8000
CMD ["python", "-m", "lease_redflag_detector.api.app"]
