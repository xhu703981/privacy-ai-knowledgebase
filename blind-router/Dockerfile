FROM python:3.12-slim-bookworm
WORKDIR /app
RUN useradd --create-home --uid 1000 app \
  && mkdir -p /data && chown app:app /data
COPY blind-router/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt
COPY blind-router/src ./blind-router/src
ENV PYTHONUNBUFFERED=1
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONPATH=/app/blind-router/src
ENV PORT=8640
ENV USAGE_FILE=/data/usage.json
ENV ANCHOR_LEDGER=/data/anchor-ledger.json
USER app
EXPOSE 8640
CMD ["python", "-m", "uvicorn", "blind_router.main:app", "--host", "0.0.0.0", "--port", "8640", "--log-level", "warning"]
