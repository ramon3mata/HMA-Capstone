FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        git \
        curl \
        ca-certificates \
        iproute2 \
        procps \
        sqlite3 \
        openssh-client \
    && rm -rf /var/lib/apt/lists/*

RUN groupadd --gid 1000 developer \
    && useradd \
        --uid 1000 \
        --gid 1000 \
        --create-home \
        --shell /bin/bash \
        developer

COPY requirements.txt /tmp/requirements.txt

RUN python -m pip install --no-cache-dir \
    -r /tmp/requirements.txt

WORKDIR /workspace/outlook-ai

USER 1000:1000

CMD ["python", "backend/rag_api.py"]
