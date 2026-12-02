# syntax=docker/dockerfile:1.7
FROM python:3.11-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy

COPY --from=ghcr.io/astral-sh/uv:0.6.6 /uv /uvx /bin/

RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt,sharing=locked \
    apt-get update && apt-get install -y --no-install-recommends \
    git \
    gcc \
    g++ \
    libgl1 \
    libglib2.0-0 \
    libsm6 \
    libxext6 \
    libxrender-dev \
    libgomp1 \
    curl

WORKDIR /app

# 1. Pre-cache heavy ML foundation layer so edits to requirements.txt do not rebuild PyTorch/FlagEmbedding
RUN --mount=type=cache,target=/root/.cache/uv \
    uv pip install --system \
    "numpy<2.0.0" \
    "torch==2.13.0" \
    "transformers==4.51.3" \
    "sentence-transformers<6.0.0" \
    "flagembedding==1.3.4" \
    "onnxruntime==1.29.0"

# 2. Install remaining project requirements using BuildKit uv cache
COPY requirements.txt ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv pip install --system -r requirements.txt

COPY . .

CMD ["uvicorn", "src.main:app", "--host", "0.0.0.0", "--port", "8000"]
