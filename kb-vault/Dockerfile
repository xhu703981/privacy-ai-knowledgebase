FROM python:3.12-slim-bookworm

RUN apt-get update \
  && apt-get install -y --no-install-recommends build-essential libsqlcipher-dev \
  && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY kb-vault/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY kb-vault/src /app/src
ENV PYTHONPATH=/app/src
ENV VAULT_DIR=/data/vault
ENV PORT=8642
EXPOSE 8642

CMD ["python", "-m", "uvicorn", "kb_vault.main:app", "--host", "0.0.0.0", "--port", "8642"]
