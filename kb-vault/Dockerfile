FROM python:3.12-slim-bookworm

RUN printf 'Acquire::Retries "5";\nAcquire::http::Timeout "30";\nAcquire::https::Timeout "30";\nAcquire::ForceIPv4 "true";\n' > /etc/apt/apt.conf.d/99timeout \
  && apt-get update \
  && apt-get install -y --no-install-recommends build-essential libsqlcipher-dev \
  && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY kb-vault/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

ENV FASTEMBED_CACHE_PATH=/app/models \
    HF_HUB_DISABLE_TELEMETRY=1 \
    HF_HUB_DISABLE_PROGRESS_BARS=1 \
    LOCAL_EMBEDDING_MODEL=BAAI/bge-small-en-v1.5 \
    LOGURU_LEVEL=ERROR
RUN python -c "from fastembed import TextEmbedding; TextEmbedding(model_name='BAAI/bge-small-en-v1.5', cache_dir='/app/models')"

COPY kb-vault/src /app/src
ENV PYTHONPATH=/app/src \
    VAULT_DIR=/data/vault \
    PORT=8642 \
    ENABLE_LOCAL_EMBEDDINGS=true \
    HF_HUB_OFFLINE=1
EXPOSE 8642

CMD ["python", "-m", "uvicorn", "kb_vault.main:app", "--host", "0.0.0.0", "--port", "8642"]
