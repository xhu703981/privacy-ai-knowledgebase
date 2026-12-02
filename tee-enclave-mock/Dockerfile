FROM python:3.12-slim-bookworm
WORKDIR /app
RUN printf 'Acquire::Retries "5";\nAcquire::http::Timeout "30";\nAcquire::https::Timeout "30";\nAcquire::ForceIPv4 "true";\n' > /etc/apt/apt.conf.d/99timeout \
  && apt-get update \
  && apt-get install -y --no-install-recommends ca-certificates \
  && rm -rf /var/lib/apt/lists/* \
  && useradd --create-home --uid 1000 app
COPY tee-enclave-mock/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt
COPY tee-enclave-mock/src ./tee-enclave-mock/src
COPY trust ./trust
ENV PYTHONUNBUFFERED=1
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONPATH=/app/tee-enclave-mock/src
ENV PORT=8641
ENV PIN_FILE=/app/trust/pinned-public.json
USER app
EXPOSE 8641
CMD ["python", "-m", "uvicorn", "tee_enclave.app:app", "--host", "0.0.0.0", "--port", "8641", "--log-level", "warning"]
