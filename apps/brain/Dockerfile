# Oracle Company Map brain service.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

RUN pip install --no-cache-dir uv

# Codex CLI: grades evals on the ChatGPT subscription when the grade seat is
# codex-cli/<model> (sign-in lives in the CODEX_HOME volume).
RUN apt-get update && apt-get install -y --no-install-recommends nodejs npm tesseract-ocr tesseract-ocr-chi-sim \
    && npm install -g @openai/codex && npm cache clean --force \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY brain ./brain
COPY eval ./eval
RUN uv sync --frozen --no-dev

EXPOSE 8000

CMD ["python", "-m", "brain"]
